# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2e9b41-6c3a-4f18-a5d7-3b8e0c62f9a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Snowflake-native materialization store: the landing terminal a self-only Snowflake engine writes
its replicas through (REQ-1637, REQ-1653), and the keys those replicas carry (REQ-1652).

Layout (what the account holds, and what the compiler's physical names resolve to):

* a source's rows are replicated into the landing database's replicas schema, at the one address
  every engine uses (REQ-1912) --
  ``"<landing db>"."org_<org>[_env_<env>]_replicas"."<source>__<schema>__<table>"`` -- and
  Provisa's reads are addressed to it there;
* a SECURE VIEW over that replica is published for the catalog export, which shares and tags it
  (REQ-1070, REQ-1652), in a schema that holds only those views --
  ``"<landing db>"."org_<org>[_env_<env>]_export"."<source>__<schema>__<table>"``
  (``replica_address.export_view_address``). It is not at the table's registered address, and no
  read of Provisa's goes through it.

Keys are part of the replica's shape, not of any catalog publish: the landed table gets its
declared PRIMARY KEY and every relationship between landed tables its FOREIGN KEY (Snowflake keeps
both as informational metadata, which is what Horizon Catalog renders as keys and join paths), and
because a Snowflake view can hold no constraint, the per-source view mirrors them as column TAGs.

Every function here takes a DBAPI cursor and is synchronous; the runtime runs them off the event
loop. Pure DDL builders take no cursor at all so their shape is testable without an account.
"""

# Requirements: REQ-1637, REQ-1651, REQ-1652, REQ-1653, REQ-1654, REQ-1655, REQ-965

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.core.ir_types import to_ir
from provisa.core.modeling_tags import RESERVED_TERM_TAG
from provisa.federation.landed_keys import KeyTarget, Parts
from provisa.federation.replica_decimals import Size, declared_size, resized, sizes_checked
from provisa.federation.sql_nodes import column as column_node
from provisa.federation.sql_nodes import columns as column_nodes
from provisa.federation.sql_nodes import (
    create_schema,
    decimal_type,
    drop_table,
    pyformat_dialect,
    select_all,
)
from provisa.federation.sql_nodes import create_view as create_view_node
from provisa.federation.sql_nodes import schema as schema_node
from provisa.federation.sql_nodes import table as table_node

if TYPE_CHECKING:
    from provisa.federation.landed_keys import ForeignKeyEdge

log = logging.getLogger(__name__)

# IR type -> Snowflake column type. A landed replica carries the source's own values, so integers
# and decimals map to their widest safe Snowflake type. JSON lands as VARIANT.
_IR_TO_SNOWFLAKE: dict[str, str] = {
    "smallint": "NUMBER(38,0)",
    "integer": "NUMBER(38,0)",
    "bigint": "NUMBER(38,0)",
    "text": "VARCHAR",
    "boolean": "BOOLEAN",
    "float": "FLOAT",
    "double": "FLOAT",
    "numeric": "NUMBER(38,9)",
    "date": "DATE",
    "timestamp": "TIMESTAMP_NTZ",
    "timestamptz": "TIMESTAMP_TZ",  # REQ-2050: an instant
    "time": "TIME",
    "uuid": "VARCHAR",
    "bytea": "BINARY",
    "json": "VARIANT",
}

TAGS_SCHEMA = "PROVISA_GOVERNANCE"
TERM_TAG = RESERVED_TERM_TAG.upper()
_TAG_VALUE_LIMIT = 256  # a Snowflake tag value is at most 256 characters
PK_TAG = "PRIMARY_KEY"
FK_TAG = "FOREIGN_KEY"
OWNED_FK_PREFIX = "provisa_fk_"
OWNED_PK_PREFIX = "provisa_pk_"

_VALID_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def identifier(raw: str) -> str:
    """A constraint or tag name Snowflake accepts unquoted: hyphens become underscores; anything
    else outside the identifier alphabet is a caller error, never silently mangled."""
    name = raw.replace("-", "_")
    if not _VALID_IDENTIFIER.match(name):
        raise ValueError(f"invalid Snowflake identifier: {raw!r}")
    return name


def _sf(node: exp.Expr) -> str:
    """``node`` written for Snowflake, where it is executed (REQ-913). A bare placeholder is the
    connector's pyformat ``%s``."""
    return node.sql(dialect=pyformat_dialect("snowflake"), normalize_functions=False)


def _literal(value: str) -> str:
    """``value`` as a Snowflake string literal node, written: Snowflake reads a backslash inside a
    string as an escape, and its generator escapes it as well as the quote."""
    return _sf(exp.Literal.string(value))


def _info_schema(database: str, view: str) -> exp.Table:
    """``database``'s own ``information_schema.view``."""
    return exp.table_(
        view, db="information_schema", catalog=exp.to_identifier(database, quoted=True)
    )


def _where(schema: str, table: str) -> exp.Expr:
    return exp.and_(
        exp.column("table_schema").eq(exp.Literal.string(schema)),
        exp.column("table_name").eq(exp.Literal.string(table)),
    )


def ddl_type(ir_type: str) -> str:
    """Snowflake column type for a canonical IR type name -- raises on an unknown type (never a
    silent widen), mirroring the store-DDL discipline of the other engines. A decimal keeps its
    declared size (REQ-826)."""
    size = declared_size(ir_type, "snowflake")
    if size is not None:
        return _sf(decimal_type(*size))
    canonical = to_ir(ir_type)
    sql_type = _IR_TO_SNOWFLAKE.get(canonical)
    if sql_type is None:
        raise ValueError(
            f"no Snowflake type mapping for IR type {ir_type!r} (canonical {canonical!r})"
        )
    return sql_type


def qualified(parts: Parts) -> str:
    return _sf(table_node(*parts))


# -- replica DDL / DML ---------------------------------------------------------------------------


def ensure_namespace(cur: Any, database: str, schema: str) -> None:
    cur.execute(_sf(exp.Create(this=table_node(database), kind="DATABASE", exists=True)))
    cur.execute(_sf(create_schema(table_node(database, schema))))


def existing_columns(cur: Any, parts: Parts) -> list[str]:
    """The table's current column names in position order, ``[]`` if it does not exist."""
    database, schema, table = parts
    listing = (
        exp.select("column_name")
        .from_(_info_schema(database, "columns"))
        .where(_where(schema, table))
        .order_by(exp.column("ordinal_position"))
    )
    cur.execute(_sf(listing))
    return [str(r[0]) for r in cur.fetchall()]


def existing_decimals(cur: Any, parts: Parts) -> dict[str, Size | None]:
    """The size of each of the table's decimal columns, as its information schema reports it."""
    database, schema, table = parts
    listing = (
        exp.select("column_name", "numeric_precision", "numeric_scale")
        .from_(_info_schema(database, "columns"))
        .where(
            exp.and_(
                _where(schema, table), exp.column("data_type").eq(exp.Literal.string("NUMBER"))
            )
        )
    )
    cur.execute(_sf(listing))
    return {str(name): (int(p), int(s)) for name, p, s in cur.fetchall()}


def _show_keys(kind: str, parts: Parts) -> exp.Show:
    """``SHOW <kind> IN TABLE <parts>``: SQLGlot's Snowflake SHOW node."""
    return exp.Show(this=kind, scope_kind="TABLE", scope=table_node(*parts))


def existing_primary_key(cur: Any, parts: Parts) -> tuple[str, ...]:
    """The table's PRIMARY KEY columns in key order, ``()`` when it has none."""
    cur.execute(_sf(_show_keys("PRIMARY KEYS", parts)))
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r, strict=False)) for r in cur.fetchall()]
    return tuple(str(r["column_name"]) for r in sorted(rows, key=lambda r: int(r["key_sequence"])))


def existing_foreign_keys(cur: Any, parts: Parts) -> frozenset[str]:
    """The names of the table's FOREIGN KEY constraints."""
    cur.execute(_sf(_show_keys("IMPORTED KEYS", parts)))
    cols = [d[0] for d in cur.description]
    return frozenset(str(dict(zip(cols, r, strict=False))["fk_name"]) for r in cur.fetchall())


@dataclass
class ObjectTags:
    """The PROVISA_GOVERNANCE tags currently on one object: ``table`` = tag -> value on the object
    itself, ``columns`` = column -> tag -> value."""

    table: dict[str, str]
    columns: dict[str, dict[str, str]]


def existing_tags(cur: Any, tags_database: str, parts: Parts) -> ObjectTags:
    """Every PROVISA_GOVERNANCE tag set on the object and its columns (one read per object)."""
    references = exp.func(
        "tag_references_all_columns",
        exp.Literal.string(qualified(parts)),
        exp.Literal.string("table"),
    )
    function = exp.Dot(
        this=exp.Dot(
            this=exp.to_identifier(tags_database, quoted=True),
            expression=exp.to_identifier("information_schema"),
        ),
        expression=references,
    )
    query = (
        exp.select("level", "column_name", "tag_name", "tag_value")
        .from_(exp.TableFromRows(this=function))
        .where(
            exp.and_(
                exp.column("tag_database").eq(exp.Literal.string(tags_database)),
                exp.column("tag_schema").eq(exp.Literal.string(TAGS_SCHEMA)),
            )
        )
    )
    cur.execute(_sf(query))
    out = ObjectTags(table={}, columns={})
    for level, column, tag, value in cur.fetchall():
        if str(level).upper() == "COLUMN" and column is not None:
            out.columns.setdefault(str(column), {})[str(tag)] = str(value or "")
        else:
            out.table[str(tag)] = str(value or "")
    return out


def object_exists(cur: Any, parts: Parts) -> bool:
    return bool(existing_columns(cur, parts))


def create_ddl(
    parts: Parts, columns: list[tuple[str, str]], pk_columns: tuple[str, ...] = ()
) -> str:
    defs: list[exp.Expr] = [
        exp.ColumnDef(
            this=exp.to_identifier(name, quoted=True),
            kind=exp.DataType.build(ddl_type(ir_type), dialect="snowflake"),
        )
        for name, ir_type in columns
    ]
    if pk_columns:
        defs.append(_primary_key(parts, pk_columns))
    target = exp.Schema(this=table_node(*parts), expressions=defs)
    return _sf(exp.Create(this=target, kind="TABLE", exists=True))


def _primary_key(parts: Parts, keys: tuple[str, ...]) -> exp.Constraint:
    """``CONSTRAINT "provisa_pk_<table>" PRIMARY KEY (keys)``."""
    return exp.Constraint(
        this=exp.to_identifier(identifier(OWNED_PK_PREFIX + parts[2]), quoted=True),
        expressions=[exp.PrimaryKey(expressions=[exp.to_identifier(k, quoted=True) for k in keys])],
    )


def reconcile_snowflake_native(
    cur: Any,
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
) -> str:
    """Converge the landed replica to ``columns`` + ``pk_columns`` (DDL only, no data). Returns
    ``created`` | ``kept`` | ``recreated``: an existing matching table survives a restart; a drifted
    one (column set/order, primary key (REQ-1651) or a decimal's size (REQ-826)) is recreated and its data re-lands on the next
    refresh. A dropped replica takes its foreign keys with it; the key reconcile restores them."""
    database, schema, _ = parts
    ensure_namespace(cur, database, schema)
    want = [name for name, _ in columns]
    pk = tuple(pk_columns or ())
    have = existing_columns(cur, parts)
    if not have:
        cur.execute(create_ddl(parts, columns, pk))
        return "created"
    if (
        have == want
        and existing_primary_key(cur, parts) == pk
        and not (
            sizes_checked(columns) and resized(existing_decimals(cur, parts), columns, "snowflake")
        )
    ):
        return "kept"
    cur.execute(_sf(drop_table(table_node(*parts))))
    cur.execute(create_ddl(parts, columns, pk))
    return "recreated"


#: Snowflake refuses a statement with more than 16,384 bind values; a chunk stays under it.
_BIND_CAP = 16_000


def _bind_value(value: Any) -> Any:
    import datetime
    import decimal
    import json

    if value is None or isinstance(value, (str, int, float, bool, decimal.Decimal, bytes)):
        return value
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


def _values_of(columns: list[tuple[str, str]], rows: list[dict]) -> tuple[exp.Select, list[Any]]:
    """``rows`` as ``SELECT ... FROM VALUES`` in ``columns``' order, and its binds. The connector's
    ``executemany`` rewrites only an ``INSERT ... VALUES``, while a VALUES clause cannot hold
    PARSE_JSON (confirmed live), so a JSON column is parsed in the projection."""
    names = [name for name, _ in columns]
    projection: list[exp.Expr] = [
        exp.ParseJSON(this=exp.column(f"column{i}"))
        if to_ir(ir_type) == "json"
        else exp.column(f"column{i}")
        for i, (_, ir_type) in enumerate(columns, start=1)
    ]
    marks = [exp.Tuple(expressions=[exp.Placeholder() for _ in names]) for _ in rows]
    values = exp.select(*projection).from_(exp.Values(expressions=marks))
    return values, [_bind_value(r.get(n)) for r in rows for n in names]


@contextmanager
def _gathered(
    cur: Any,
    parts: Parts,
    columns: list[tuple[str, str]],
    rows: list[dict],
    beside: tuple[tuple[str, str], ...] = (),
) -> Iterator[exp.Table]:
    """A temporary table shaped as ``parts``, with the columns ``beside`` it, holding ``rows``,
    however many statements their binds take: the one statement that then changes ``parts`` from it
    is one version (REQ-844)."""
    stage = table_node(*parts[:2], f"{parts[2]}__stage_{uuid.uuid4().hex}")
    like = exp.LikeProperty(this=table_node(*parts))
    kind = exp.Properties(expressions=[exp.TemporaryProperty(), like])
    cur.execute(_sf(exp.Create(this=stage.copy(), kind="TABLE", properties=kind)))
    try:
        for name, ir_type in beside:
            kind_of = exp.DataType.build(ddl_type(ir_type), dialect="snowflake")
            added = exp.ColumnDef(this=exp.to_identifier(name, quoted=True), kind=kind_of)
            cur.execute(_sf(exp.Alter(this=stage.copy(), kind="TABLE", actions=[added])))
        columns = [*columns, *beside]
        names = [name for name, _ in columns]
        per_chunk = max(1, _BIND_CAP // len(names))
        for start in range(0, len(rows), per_chunk):
            values, binds = _values_of(columns, rows[start : start + per_chunk])
            into = schema_node(stage.copy(), names)
            cur.execute(_sf(exp.Insert(this=into, expression=values)), binds)
        yield stage
    except BaseException:
        try:
            cur.execute(_sf(drop_table(stage)))
        except Exception:  # noqa: BLE001 - the landing's own error is the one raised, below
            log.warning("temporary table %s was not dropped", _sf(stage), exc_info=True)
        raise
    cur.execute(_sf(drop_table(stage)))


def land_snowflake_native(
    cur: Any,
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    rows: list[dict],
    shape: str,
    pk_columns: list[str] | None = None,
) -> str:
    """Land ``rows`` into the replica at ``parts``, in one statement, so the table keeps one version
    of a landing (REQ-844): REPLACE is a full refresh of the CONTENTS, never of the table -- its
    DDL, keys and grants are the reconcile's; APPEND only inserts. CDC is not a landing shape this
    store implements: refusing loudly here beats a replica that silently drifts from its source."""
    if shape == "cdc":
        raise NotImplementedError(
            "Snowflake native landing has no CDC shape; use replace or append"
        )
    if shape not in ("replace", "append"):
        raise ValueError(f"unknown landing shape {shape!r}")
    fq = qualified(parts)
    replace = shape == "replace"
    if replace and not rows:
        cur.execute(_sf(exp.Delete(this=table_node(*parts))))
    if rows:
        names = [name for name, _ in columns]
        # A REPLACE is one atomic ``INSERT OVERWRITE`` rather than a DELETE followed by an INSERT:
        # two writers replacing the same replica at once (the event loop's boot land and a first
        # query's residency land) interleaved DELETE, INSERT, DELETE, INSERT and left every row
        # twice, confirmed live. Rows past the bind cap are gathered in a temporary table first.
        whole = schema_node(table_node(*parts), names)
        if len(rows) * len(names) <= _BIND_CAP:
            values, binds = _values_of(columns, rows)
            cur.execute(_sf(exp.Insert(this=whole, expression=values, overwrite=replace)), binds)
        else:
            with _gathered(cur, parts, columns, rows) as stage:
                held = exp.select(*column_nodes(names)).from_(stage.copy())
                cur.execute(_sf(exp.Insert(this=whole, expression=held, overwrite=replace)))
    del pk_columns  # identity is the reconcile's; a batch land needs none
    return fq


def view_reads(cur: Any, view: Parts, replica: Parts) -> bool | None:
    """Whether the view at ``view`` selects from ``replica`` -- ``None`` when there is no view."""
    database, schema, table = view
    definition = (
        exp.select("view_definition")
        .from_(_info_schema(database, "views"))
        .where(_where(schema, table))
    )
    cur.execute(_sf(definition))
    rows = cur.fetchall()
    if not rows:
        return None
    return qualified(replica) in str(rows[0][0] or "")


def expose_view(cur: Any, *, view: Parts, replica: Parts, replace: bool) -> None:
    """The SECURE VIEW ``view`` (in the export schema, REQ-1912) over the replica. Created when
    absent; REPLACED when the replica's shape changed or when the view's own body no longer selects
    from this replica (a view left behind by an earlier layout, pointing at a database that is
    gone, fails every statement issued against it). Left alone otherwise, because CREATE OR REPLACE
    drops the view's column tags and comments (the metadata reconcile re-sets them right after)."""
    database, schema, _ = view
    ensure_namespace(cur, database, schema)
    reads = view_reads(cur, view, replica)
    if reads is None or replace or not reads:
        secure = create_view_node(table_node(*view), select_all(table_node(*replica)), replace=True)
        secure.set("properties", exp.Properties(expressions=[exp.SecureProperty()]))
        cur.execute(_sf(secure))


# -- keys (REQ-1652) -----------------------------------------------------------------------------


# -- descriptions (REQ-1654) ---------------------------------------------------------------------


def existing_comments(cur: Any, parts: Parts) -> tuple[str, dict[str, str]]:
    """The object's current COMMENT and its columns' COMMENTs, from information_schema (a view is
    a row of ``tables`` too)."""
    database, schema, table = parts
    cur.execute(
        _sf(
            exp.select("comment")
            .from_(_info_schema(database, "tables"))
            .where(_where(schema, table))
        )
    )
    rows = cur.fetchall()
    table_comment = str(rows[0][0] or "") if rows else ""
    cur.execute(
        _sf(
            exp.select("column_name", "comment")
            .from_(_info_schema(database, "columns"))
            .where(_where(schema, table))
        )
    )
    return table_comment, {str(c): str(comment or "") for c, comment in cur.fetchall()}


def _alter(kind: str, parts: Parts, *actions: exp.Expr) -> str:
    """``ALTER <kind> <parts> <actions>``, written for Snowflake."""
    return _sf(exp.Alter(this=table_node(*parts), kind=kind, actions=list(actions)))


def comment_statements(
    targets: dict[str, KeyTarget],
    existing: dict[Parts, tuple[str, dict[str, str]]],
) -> list[str]:
    """COMMENT DDL carrying the model's table and column descriptions onto every replica and its
    backing view. A description is written when the object's current comment does not already
    begin with it -- so a comment another writer extended (the catalog export appends governance
    facts to the same comment) is left standing, and an empty description never erases anything."""

    def needs(current: str, description: str) -> bool:
        return bool(description) and not current.startswith(description)

    stmts: list[str] = []
    for identity in sorted(targets):
        target = targets[identity]
        for parts, kind in ((target.replica, "TABLE"), (target.view, "VIEW")):
            if parts is None:
                continue
            current_table, current_columns = existing.get(parts, ("", {}))
            if needs(current_table, target.description):
                comment = exp.SchemaCommentProperty(this=exp.Literal.string(target.description))
                set_comment = exp.AlterSet(expressions=[exp.Properties(expressions=[comment])])
                stmts.append(_alter(kind, parts, set_comment))
            for column, description in sorted((target.column_descriptions or {}).items()):
                if needs(current_columns.get(column, ""), description):
                    column_comment = exp.AlterColumn(
                        this=exp.to_identifier(column, quoted=True),
                        comment=exp.Literal.string(description),
                    )
                    stmts.append(_alter(kind, parts, column_comment))
    return stmts


def constraint_statements(
    targets: dict[str, KeyTarget],
    edges: list[ForeignKeyEdge],
    existing_primary_keys: dict[Parts, tuple[str, ...]],
    existing_foreign_keys: dict[Parts, frozenset[str]],
) -> list[str]:
    """PRIMARY KEY and FOREIGN KEY DDL on the replicas. ``targets`` is keyed by the landed table's
    identity (``source_id.schema.table``); ``edges`` are already validated against it (both ends
    landed, referenced columns = the referenced key). Idempotent: a matching PRIMARY KEY is left
    alone, a differing one replaced (a table holds at most one); a FOREIGN KEY of the same name is
    skipped; a ``provisa_fk_*`` key nothing declares any more is withdrawn -- keys of any other
    origin are never touched."""
    stmts: list[str] = []
    for identity in sorted(targets):
        target = targets[identity]
        if not target.primary_key:
            continue
        current = existing_primary_keys.get(target.replica, ())
        if current == target.primary_key:
            continue
        if current:
            # SQLGlot holds DROP PRIMARY KEY as a constant action of its ALTER node.
            drop_key = exp.Command(this="DROP", expression="PRIMARY KEY")
            stmts.append(_alter("TABLE", target.replica, drop_key))
        add_key = exp.AddConstraint(expressions=[_primary_key(target.replica, target.primary_key)])
        stmts.append(_alter("TABLE", target.replica, add_key))
    wanted: dict[Parts, set[str]] = {}
    for edge in edges:
        holder = targets[edge.holder].replica
        referenced = targets[edge.referenced].replica
        wanted.setdefault(holder, set()).add(edge.name)
        if edge.name in existing_foreign_keys.get(holder, frozenset()):
            continue
        reference = exp.Reference(
            this=exp.Schema(
                this=table_node(*referenced),
                expressions=[exp.to_identifier(c, quoted=True) for c in edge.referenced_columns],
            )
        )
        foreign = exp.ForeignKey(
            expressions=[exp.to_identifier(c, quoted=True) for c in edge.holder_columns],
            reference=reference,
        )
        constraint = exp.Constraint(
            this=exp.to_identifier(edge.name, quoted=True), expressions=[foreign]
        )
        stmts.append(_alter("TABLE", holder, exp.AddConstraint(expressions=[constraint])))
    for holder, names in existing_foreign_keys.items():
        for name in sorted(names):
            if name.startswith(OWNED_FK_PREFIX) and name not in wanted.get(holder, set()):
                drop = exp.Drop(tables=[table_node(name)], kind="CONSTRAINT")
                stmts.append(_alter("TABLE", holder, drop))
    return stmts


def _tag(tags_database: str, name: str) -> exp.Column:
    """The tag ``"<tags db>"."PROVISA_GOVERNANCE"."<name>"`` as a qualified name node."""
    return exp.column(name, table=TAGS_SCHEMA, db=tags_database, quoted=True)


def _set_tag_node(tags_database: str, tag: str, value: str) -> exp.AlterSet:
    """``SET TAG <tag> = 'value'``: SQLGlot's tag assignment of a Snowflake ALTER."""
    return exp.AlterSet(
        tag=[exp.EQ(this=_tag(tags_database, tag), expression=exp.Literal.string(value))]
    )


def _set_tag(tags_database: str, tag: str, value: str) -> str:
    """The ``SET TAG <tag> = 'value'`` clause of a column's tag writer."""
    pair = exp.EQ(this=_tag(tags_database, tag), expression=exp.Literal.string(value))
    # REQ-913: writer, the SET TAG clause of a column ALTER, a command to SQLGlot; nodes written.
    return f"SET TAG {_sf(pair)}"


def _unset_tag(tags_database: str, tag: str) -> str:
    # REQ-913: writer, UNSET TAG is a command to SQLGlot; the tag is a quoted name node.
    return f"UNSET TAG {_sf(_tag(tags_database, tag))}"


def _object_unset_tag(kind: str, parts: Parts, clause: str) -> str:
    # REQ-913: writer, SQLGlot reads ALTER ... UNSET TAG only as a command; the name is a node.
    return f"ALTER {kind} {qualified(parts)} {clause}"


def _column_tag(kind: str, parts: Parts, verb: str, column: str, clause: str) -> str:
    """``ALTER <kind> <parts> <verb> COLUMN <column> <clause>``: ``verb`` is MODIFY or ALTER,
    ``clause`` a SET TAG or UNSET TAG written by :func:`_set_tag` / :func:`_unset_tag`."""
    # REQ-913: writer, SQLGlot reads a column's SET/UNSET TAG only as a command; names are nodes.
    return f"ALTER {kind} {qualified(parts)} {verb} COLUMN {_sf(column_node(column))} {clause}"


def _create_tag(tags_database: str, tag: str) -> str:
    """``CREATE TAG IF NOT EXISTS "<tags db>"."PROVISA_GOVERNANCE"."<tag>"``."""
    target = table_node(tags_database, TAGS_SCHEMA, tag)
    return _sf(exp.Create(this=target, kind="TAG", exists=True))


def key_tag_statements(
    tags_database: str,
    targets: dict[str, KeyTarget],
    edges: list[ForeignKeyEdge],
    existing: dict[Parts, ObjectTags],
) -> list[str]:
    """Key TAGs on the per-source views: ``PRIMARY_KEY`` = the column's 1-based position in the
    key, ``FOREIGN_KEY`` = the referenced physical ``"db"."schema"."table"."column"`` (several,
    ``; ``-joined, when one column holds more than one). A key tag an earlier reconcile set that
    this one does not re-set is unset. Nothing is emitted -- not even the tag objects -- when no
    view carries a key."""

    def col_tag(view: Parts, column: str, tag: str, value: str) -> str:
        return _column_tag("VIEW", view, "MODIFY", column, _set_tag(tags_database, tag, value))

    stmts: list[str] = []
    kept: set[tuple[Parts, str, str]] = set()
    for identity in sorted(targets):
        target = targets[identity]
        if target.view is None:
            continue
        for position, column in enumerate(target.primary_key, start=1):
            stmts.append(col_tag(target.view, column, PK_TAG, str(position)))
            kept.add((target.view, column, PK_TAG))
    references: dict[tuple[Parts, str], list[str]] = {}
    for edge in edges:
        view = targets[edge.holder].view
        if view is None:
            continue
        referenced_view = targets[edge.referenced].view or targets[edge.referenced].replica
        for column, ref_column in zip(edge.holder_columns, edge.referenced_columns, strict=True):
            references.setdefault((view, column), []).append(
                _sf(
                    exp.column(
                        ref_column,
                        table=referenced_view[2],
                        db=referenced_view[1],
                        catalog=referenced_view[0],
                        quoted=True,
                    )
                )
            )
    for (view, column), refs in references.items():
        stmts.append(col_tag(view, column, FK_TAG, "; ".join(refs)))
        kept.add((view, column, FK_TAG))
    for view in sorted(existing):
        for column, tags in sorted(existing[view].columns.items()):
            for tag in sorted(tags):
                if tag in (PK_TAG, FK_TAG) and (view, column, tag) not in kept:
                    unset = _unset_tag(tags_database, tag)
                    stmts.append(_column_tag("VIEW", view, "MODIFY", column, unset))
    if not stmts:
        return []
    return [
        _sf(create_schema(table_node(tags_database, TAGS_SCHEMA))),
        _create_tag(tags_database, PK_TAG),
        _create_tag(tags_database, FK_TAG),
        *stmts,
    ]


def model_tag_statements(
    tags_database: str,
    targets: dict[str, KeyTarget],
    existing: dict[Parts, ObjectTags],
    known_tags: frozenset[str],
) -> list[str]:
    """The stewards' classifications as native TAGs on every replica and its backing view
    (REQ-1655): ``PROVISA_GOVERNANCE.<TAG_ID>`` = the assignment's reason (else the tag id), on the
    object and on each tagged column. A tag the model defines (``known_tags``) that sits on an
    object but is no longer assigned there is unset; a tag of any other origin is never touched.
    The key tags are the key reconcile's, not this one's.

    A column's grounded term (REQ-2238) is ``PROVISA_GOVERNANCE.TERM`` = the term's name, set and
    unset with the steward tags; ``TERM`` is the reconcile's own tag, so one the column no longer
    carries is unset."""

    known = ({identifier(t.upper()) for t in known_tags} - {PK_TAG, FK_TAG}) | {TERM_TAG}
    stmts: list[str] = []
    used: set[str] = set()
    for identity_ in sorted(targets):
        target = targets[identity_]
        wanted_table = {identifier(tag.upper()): value for tag, value in target.tags}
        wanted_columns = {
            column: {identifier(tag.upper()): value for tag, value in tags}
            for column, tags in (target.column_tags or {}).items()
        }
        for column, term in (target.column_terms or {}).items():
            wanted_columns.setdefault(column, {})[TERM_TAG] = term[:_TAG_VALUE_LIMIT]
        for parts, kind in ((target.replica, "TABLE"), (target.view, "VIEW")):
            if parts is None:
                continue
            current = existing.get(parts, ObjectTags(table={}, columns={}))
            for tag, value in sorted(wanted_table.items()):
                used.add(tag)
                if current.table.get(tag) != value:
                    stmts.append(_alter(kind, parts, _set_tag_node(tags_database, tag, value)))
            for tag in sorted((set(current.table) & known) - set(wanted_table)):
                stmts.append(_object_unset_tag(kind, parts, _unset_tag(tags_database, tag)))
            verb = "ALTER" if kind == "VIEW" else "MODIFY"
            for column in sorted(set(wanted_columns) | set(current.columns)):
                wanted = wanted_columns.get(column, {})
                have = current.columns.get(column, {})
                for tag, value in sorted(wanted.items()):
                    used.add(tag)
                    if have.get(tag) != value:
                        set_tag = _set_tag(tags_database, tag, value)
                        stmts.append(_column_tag(kind, parts, verb, column, set_tag))
                for tag in sorted((set(have) & known) - set(wanted)):
                    unset = _unset_tag(tags_database, tag)
                    stmts.append(_column_tag(kind, parts, verb, column, unset))
    if not stmts:
        return []
    return [
        _sf(create_schema(table_node(tags_database, TAGS_SCHEMA))),
        *(_create_tag(tags_database, tag) for tag in sorted(used)),
        *stmts,
    ]


def _aliased(name: str, alias: str) -> exp.Column:
    """``alias."name"``: the quoted column of an unquoted alias (Snowflake folds an unquoted alias
    to upper case, so a quoted ``"t"`` would not name the alias ``t``)."""
    return exp.Column(this=exp.to_identifier(name, quoted=True), table=exp.to_identifier(alias))


def _key_of(row: dict, pk_columns: list[str]) -> tuple[Any, ...]:
    return tuple(_bind_value(row.get(k)) for k in pk_columns)


def _last_by_key(rows: list[dict], pk_columns: list[str]) -> list[int]:
    """The positions of ``rows`` a merge by ``pk_columns`` keeps: of those of one key, the last --
    one MERGE matches a target row once. A key with a NULL equals no other."""
    last: dict[Any, int] = {}
    for position, row in enumerate(rows):
        key = _key_of(row, pk_columns)
        last[position if None in key else key] = position
    return sorted(last.values())


def _on_key(pk_columns: list[str]) -> exp.Expr:
    return exp.and_(*(_aliased(k, "t").eq(_aliased(k, "s")) for k in pk_columns))


#: Beside a gathered change event: whether it removes its key, and its position among the events.
_REMOVED, _POSITION = "__provisa_removed", "__provisa_position"


def _merge(
    parts: Parts,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    stage: exp.Table,
    *,
    removes: bool = False,
) -> exp.Merge:
    """The MERGE into ``parts`` of the rows gathered in ``stage``; ``removes``: each row says
    whether it removes its key (:data:`_REMOVED`)."""
    names = [name for name, _ in columns]
    whens: list[exp.When] = []
    if removes:
        gone = _aliased(_REMOVED, "s")
        whens.append(exp.When(matched=True, condition=gone, then=exp.var("DELETE")))
    update = [_aliased(n, "t").eq(_aliased(n, "s")) for n in names if n not in pk_columns]
    if update:
        whens.append(exp.When(matched=True, then=exp.Update(expressions=update)))
    insert = exp.Insert(
        this=exp.Tuple(expressions=column_nodes(names)),
        expression=exp.Tuple(expressions=[_aliased(n, "s") for n in names]),
    )
    present = exp.Not(this=_aliased(_REMOVED, "s")) if removes else None
    whens.append(exp.When(matched=False, condition=present, then=insert))
    return exp.Merge(
        this=table_node(*parts).as_("t"),
        using=stage.copy().as_("s"),
        on=_on_key(pk_columns),
        whens=exp.Whens(expressions=whens),
    )


def merge_snowflake_native(
    cur: Any,
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    rows: list[dict],
    pk_columns: list[str],
) -> str:
    """UPSERT ``rows`` by ``pk_columns`` (an MV's ``persist: upsert``, REQ-965): one MERGE of them
    all, so the table keeps one version of it (REQ-844)."""
    if not pk_columns:
        raise ValueError(f"upsert into {qualified(parts)} requires primary key columns")
    if rows:
        kept = [rows[i] for i in _last_by_key(rows, pk_columns)]
        with _gathered(cur, parts, columns, kept) as stage:
            cur.execute(_sf(_merge(parts, columns, pk_columns, stage)))
    return qualified(parts)


def apply_cdc_native(
    cur: Any,
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    events: list,
) -> dict[str, Any]:
    """Apply change ``events`` (REQ-1733) to the table at ``parts`` in one MERGE, each key as its
    last event leaves it, so the table keeps one version of the batch (REQ-844). Returns
    ``materialize_exec.apply_cdc``'s counts: an upsert, its key's only event, of the row the table
    already held changed nothing, and is listed by its position under ``unchanged``."""
    if not pk_columns:
        raise ValueError(f"CDC land into {qualified(parts)} requires primary key columns")
    ensure_namespace(cur, parts[0], parts[1])
    cur.execute(create_ddl(parts, columns, tuple(pk_columns)))
    rows = [
        {**e.row, _REMOVED: e.operation.lower() == "delete", _POSITION: position}
        for position, e in enumerate(events)
    ]
    kept = [rows[i] for i in _last_by_key(rows, pk_columns)]
    beside = ((_REMOVED, "boolean"), (_POSITION, "integer"))
    with _gathered(cur, parts, columns, kept, beside) as stage:
        same = exp.and_(
            exp.Not(this=_aliased(_REMOVED, "s")),
            *(
                exp.NullSafeEQ(this=_aliased(name, "t"), expression=_aliased(name, "s"))
                for name, _ in columns
            ),
        )
        held = (
            exp.select(_aliased(_POSITION, "s"))
            .from_(stage.copy().as_("s"))
            .join(table_node(*parts).as_("t"), on=_on_key(pk_columns))
            .where(same)
        )
        cur.execute(_sf(held))
        as_held = {int(position) for (position,) in cur.fetchall()}
        cur.execute(_sf(_merge(parts, columns, pk_columns, stage, removes=True)))
    times = Counter(_key_of(row, pk_columns) for row in rows)
    unchanged = sorted(i for i in as_held if times[_key_of(rows[i], pk_columns)] == 1)
    deletes = sum(row[_REMOVED] for row in rows)
    return {
        "upsert": len(rows) - deletes - len(unchanged),
        "delete": deletes,
        "unchanged": unchanged,
    }


def reconcile_metadata_native(
    cur: Any,
    *,
    tags_database: str,
    targets: dict[str, KeyTarget],
    edges: list[ForeignKeyEdge],
    known_tags: frozenset[str] = frozenset(),
) -> int:
    """Read each object's current keys, tags and comments, then apply exactly the statements that
    change something (REQ-1652, REQ-1654, REQ-1655). An object that does not exist yet (an MV whose
    first refresh has not run) is left for the converge that creates it; the edges touching it wait
    with it. Returns the number of statements run."""
    present = {ident: t for ident, t in targets.items() if object_exists(cur, t.replica)}
    edges = [e for e in edges if e.holder in present and e.referenced in present]
    pks: dict[Parts, tuple[str, ...]] = {}
    fks: dict[Parts, frozenset[str]] = {}
    tags: dict[Parts, ObjectTags] = {}
    comments: dict[Parts, tuple[str, dict[str, str]]] = {}
    for target in present.values():
        if target.replica not in pks:
            pks[target.replica] = existing_primary_key(cur, target.replica)
            fks[target.replica] = existing_foreign_keys(cur, target.replica)
            tags[target.replica] = existing_tags(cur, tags_database, target.replica)
            comments[target.replica] = existing_comments(cur, target.replica)
        if target.view is not None and target.view not in tags and object_exists(cur, target.view):
            tags[target.view] = existing_tags(cur, tags_database, target.view)
            comments[target.view] = existing_comments(cur, target.view)
    statements = (
        constraint_statements(present, edges, pks, fks)
        + key_tag_statements(tags_database, present, edges, tags)
        + model_tag_statements(tags_database, present, tags, known_tags)
        + comment_statements(present, comments)
    )
    applied = 0
    for stmt in statements:
        try:
            cur.execute(stmt)
            applied += 1
        except Exception as exc:  # noqa: BLE001 - the DBAPI's error type is the driver's, not ours
            # One object's refusal (a view whose body Snowflake cannot expand, a column renamed
            # under it) must not withhold every other table's keys, tags and comments. The
            # statement and Snowflake's reason are logged verbatim; nothing is retried or hidden.
            log.warning("landed metadata statement refused: %s -- %s", stmt, exc)
    return applied
