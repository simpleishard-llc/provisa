# Copyright (c) 2026 Kenneth Stott
# Canary: 7895e614-e0b3-44c1-8f4f-9b2b162ef8bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Databricks materialization-store write face (REQ-987, REQ-990).

Databricks is a self-only warehouse engine: materialized sources LAND into the warehouse itself,
through the engine's OWN connection (it cannot attach an external store). This module is the one place
that write happens — DDL (create schema/table) then a capability-gated columnar ingest.

Ingest path (REQ-990): a LARGE batch lands via the target store's bulk ``COPY INTO`` from a staged
Parquet object (columnar, MPP-parallel); a SMALL batch (or a run with no object stage configured —
the target then lacks bulk) lands as one multi-row ``INSERT … VALUES`` (a single columnar Delta
commit). The choice is explicit and capability-gated on ``COPY_INTO_ROW_THRESHOLD`` + stage presence
— never a silent fallback masking a failure. ``change_signal`` selects replace (truncate) vs append.
"""

# Requirements: REQ-987, REQ-990, REQ-1657

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.core.change_signal import APPEND, select_landing_shape
from provisa.core.ir_types import to_ir
from provisa.federation.databricks_uc import ensure_external_link
from provisa.federation.landed_keys import FK_PREFIX, KeyTarget, Parts
from provisa.federation.replica_decimals import (
    Size,
    declared_size,
    resized,
    sizes_checked,
    staged_decimal,
)
from provisa.federation.sql_nodes import column as column_node
from provisa.federation.sql_nodes import columns as column_nodes
from provisa.federation.sql_nodes import create_schema, decimal_type, drop_table, placeholders
from provisa.federation.sql_nodes import schema as schema_node
from provisa.federation.sql_nodes import table as table_node
from provisa.transpiler.form_templates import fill

if TYPE_CHECKING:
    from provisa.federation.landed_keys import ForeignKeyEdge

log = logging.getLogger(__name__)

# REQ-990: at/above this row count the bulk COPY-INTO (stage a Parquet object + MPP ingest) wins over
# a multi-row INSERT; below it the single INSERT statement is cheaper than staging an object. Explicit
# gate — a batch this size or larger takes COPY INTO whenever a stage is configured, never a fallback.
COPY_INTO_ROW_THRESHOLD = 1000

# Canonical IR name → Databricks/Delta SQL type. Delta has no unsigned/serial spellings; a landed
# replica carries the source's own key values, so integers/decimals map to their widest safe Delta
# type. JSON is stored as STRING (Databricks parses on read via from_json / : path access).
_IR_TO_DATABRICKS: dict[str, str] = {
    "smallint": "SMALLINT",
    "integer": "INT",
    "bigint": "BIGINT",
    "text": "STRING",
    "boolean": "BOOLEAN",
    "float": "FLOAT",
    "double": "DOUBLE",
    "numeric": "DECIMAL(38,9)",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "timestamptz": "TIMESTAMP",  # REQ-2050: Delta's TIMESTAMP is an instant
    "time": "STRING",  # Delta has no bare TIME type
    "uuid": "STRING",
    "bytea": "BINARY",
    "json": "STRING",
}


def _ddl_type(ir_type: str) -> str:
    """Databricks column type for a canonical IR type name — raises on an unknown type (never a
    silent widen), mirroring the store-DDL discipline of the other engines. A decimal keeps its
    declared size (REQ-826)."""
    size = declared_size(ir_type, "databricks")
    if size is not None:
        return _dbx(decimal_type(*size))
    canonical = to_ir(ir_type)  # normalize any native/dialect spelling to the IR vocabulary
    sql_type = _IR_TO_DATABRICKS.get(canonical)
    if sql_type is None:
        raise ValueError(
            f"no Databricks type mapping for IR type {ir_type!r} (canonical {canonical!r})"
        )
    return sql_type


def _dbx(node: exp.Expr) -> str:
    """``node`` written for Databricks, where it is executed (REQ-913)."""
    return node.sql("databricks", normalize_functions=False)


def _qualified(catalog: str, schema: str, table: str) -> str:
    return _dbx(table_node(catalog, schema, table))


def _info_schema(catalog: str, view: str) -> exp.Table:
    """``catalog``'s own ``information_schema.view``."""
    return exp.table_(
        view, db="information_schema", catalog=exp.to_identifier(catalog, quoted=True)
    )


def _ensure_namespace(cur: Any, catalog: str, schema: str) -> None:
    """Create the Unity Catalog + schema that hold the landed replica (idempotent). A self-only
    Databricks engine lands each source into a UC catalog named for the source (matching the
    compiler's physical name ``source_id.schema.table``), so the governed query resolves natively."""
    cur.execute(_dbx(exp.Create(this=table_node(catalog), kind="CATALOG", exists=True)))
    cur.execute(_dbx(create_schema(table_node(catalog, schema))))


def _existing_columns(cur: Any, catalog: str, schema: str, table: str) -> list[str]:
    """The store table's current column names, or ``[]`` if it does not exist."""
    # The catalog's own information_schema: unqualified, it is the session catalog's, which never
    # holds another catalog's tables -- the probe then reports every landed table as absent.
    listing = (
        exp.select("column_name")
        .from_(_info_schema(catalog, "columns"))
        .where(
            exp.and_(
                exp.column("table_catalog").eq(exp.Placeholder()),
                exp.column("table_schema").eq(exp.Placeholder()),
                exp.column("table_name").eq(exp.Placeholder()),
            )
        )
        .order_by(exp.column("ordinal_position"))
    )
    cur.execute(_dbx(listing), [catalog, schema, table])
    return [r[0] for r in cur.fetchall()]


def _existing_decimals(cur: Any, catalog: str, schema: str, table: str) -> dict[str, Size | None]:
    """The size of each of the store table's decimal columns, as its information schema reports
    it."""
    listing = (
        exp.select("column_name", "numeric_precision", "numeric_scale")
        .from_(_info_schema(catalog, "columns"))
        .where(
            exp.and_(
                exp.column("table_catalog").eq(exp.Placeholder()),
                exp.column("table_schema").eq(exp.Placeholder()),
                exp.column("table_name").eq(exp.Placeholder()),
                exp.column("data_type").eq(exp.Literal.string("DECIMAL")),
            )
        )
    )
    cur.execute(_dbx(listing), [catalog, schema, table])
    return {str(name): (int(p), int(s)) for name, p, s in cur.fetchall()}


def _pk_name(table: str) -> str:
    return f"provisa_pk_{_tag_safe(table)}"


def _create_ddl(
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
) -> str:
    """Delta DDL for the landing table. The registration's PRIMARY KEY is declared inline (REQ-1657):
    Unity Catalog holds it as an informational constraint, and refuses one over a nullable column
    ("its child column(s) `id` is nullable", confirmed live), so each key column is NOT NULL."""
    keys = list(pk_columns or [])
    defs: list[exp.Expr] = [
        exp.ColumnDef(
            this=exp.to_identifier(name, quoted=True),
            kind=exp.DataType.build(_ddl_type(ir_type), dialect="databricks"),
            constraints=(
                [exp.ColumnConstraint(kind=exp.NotNullColumnConstraint())] if name in keys else []
            ),
        )
        for name, ir_type in columns
    ]
    if keys:
        defs.append(_primary_key(table, keys))
    # USING DELTA is SQLGlot's file-format property of a Databricks table.
    properties = exp.Properties(expressions=[exp.FileFormatProperty(this=exp.var("DELTA"))])
    target = exp.Schema(this=table_node(catalog, schema, table), expressions=defs)
    return _dbx(exp.Create(this=target, kind="TABLE", exists=True, properties=properties))


def _primary_key(table: str, keys: list[str] | tuple[str, ...]) -> exp.Constraint:
    """``CONSTRAINT `provisa_pk_<table>` PRIMARY KEY (keys)``."""
    return exp.Constraint(
        this=exp.to_identifier(_pk_name(table), quoted=True),
        expressions=[exp.PrimaryKey(expressions=[exp.to_identifier(k, quoted=True) for k in keys])],
    )


def reconcile_databricks_native(
    cur: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
) -> str:
    """Converge the Databricks landing table to ``columns`` + ``pk_columns`` (DDL only, no data).
    Returns ``created`` | ``kept`` | ``recreated`` — an existing matching table survives; a drifted
    one (columns, the key (REQ-1651) or a decimal's size (REQ-826)) is recreated (a
    config/schema change is authoritative; data re-lands on the next refresh)."""
    _ensure_namespace(cur, catalog, schema)
    parts = (catalog, schema, table)
    have = _existing_columns(cur, catalog, schema, table)
    want = [name for name, _ in columns]
    if not have:
        cur.execute(_create_ddl(catalog, schema, table, columns, pk_columns))
        return "created"
    if (
        have == want
        and existing_primary_key(cur, parts) == tuple(pk_columns or ())
        and not (
            sizes_checked(columns)
            and resized(_existing_decimals(cur, *parts), columns, "databricks")
        )
    ):
        return "kept"
    cur.execute(_dbx(drop_table(table_node(catalog, schema, table))))
    cur.execute(_create_ddl(catalog, schema, table, columns, pk_columns))
    return "recreated"


def _coerce(value: Any, ir_type: str) -> Any:
    """JSON columns take the source's serialized text; a dict/list is re-serialized so the STRING
    column holds valid JSON text. Everything else passes through to the driver's bind."""
    if to_ir(ir_type) == "json" and value is not None and not isinstance(value, str):
        return json.dumps(value)
    return value


@dataclass(frozen=True)
class DatabricksStage:
    """Object-storage staging substrate for the bulk COPY-INTO ingest (REQ-987/REQ-990).

    ``root_url`` is the ``r2://…/`` (S3-compatible) prefix each Parquet batch is written under;
    ``credential`` carries the R2 keys Unity Catalog installs to read them; ``uc_host``/``uc_token``
    reach the UC REST API to install the storage credential + external location before the COPY."""

    root_url: str  # r2://bucket@acct.r2.cloudflarestorage.com/prefix/
    endpoint_url: str  # S3-compatible endpoint for the Parquet upload
    credential: dict  # {access_key_id, secret_access_key, account_id}
    uc_host: str
    uc_token: str


# The staged Parquet's column types come from the shared IR → Arrow map; a ``numeric`` column is
# staged as the Delta DECIMAL it lands into. JSON lands as a STRING column (source's serialized
# text).
def _stage_decimal() -> Any:
    import pyarrow as pa

    # A decimal with no declared size: the Delta DECIMAL(38,9) it lands into.
    return staged_decimal("databricks", pa.decimal128(38, 9))


def _arrow_type(ir_type: str) -> Any:
    """pyarrow type for a canonical IR type — raises on an unknown type (never a silent widen)."""
    from provisa.core.ir_arrow import arrow_type

    return arrow_type(ir_type, decimal=_stage_decimal())


def _arrow_value(value: Any, ir_type: str, column: str) -> Any:
    """A row value coerced to what its Arrow column type accepts: JSON → text, numeric → Decimal."""
    from provisa.core.ir_arrow import arrow_value

    return arrow_value(value, ir_type, decimal=_stage_decimal(), column=column)


def _rows_to_arrow(columns: list[tuple[str, str]], rows: list[dict]) -> Any:
    """The batch as a ``pyarrow.Table`` typed by the columns' IR types (for the staged Parquet)."""
    import pyarrow as pa

    arrays = [
        pa.array(
            [_arrow_value(r.get(name), ir_type, name) for r in rows], type=_arrow_type(ir_type)
        )
        for name, ir_type in columns
    ]
    return pa.Table.from_arrays(arrays, names=[name for name, _ in columns])


def _stage_parquet(stage: DatabricksStage, key: str, arrow_table: Any) -> str:
    """Write ``arrow_table`` as Parquet and upload it under the stage root; return the object URL."""
    import io
    from urllib.parse import urlparse

    import boto3
    import pyarrow.parquet as pq

    u = urlparse(stage.root_url)
    bucket = u.netloc.split("@", 1)[0]
    object_key = (u.path.lstrip("/") + key).lstrip("/")  # root path already ends with '/'
    buf = io.BytesIO()
    pq.write_table(arrow_table, buf)
    s3 = boto3.client(
        "s3",
        endpoint_url=stage.endpoint_url,
        aws_access_key_id=stage.credential["access_key_id"],
        aws_secret_access_key=stage.credential["secret_access_key"],
        region_name="auto",
    )
    s3.put_object(Bucket=bucket, Key=object_key, Body=buf.getvalue())
    return f"{u.scheme}://{u.netloc}/{object_key}"


def _unstage(stage: DatabricksStage, object_url: str) -> None:
    """Delete a staged Parquet object after the COPY (it is already ingested into Delta)."""
    from urllib.parse import urlparse

    import boto3

    u = urlparse(stage.root_url)
    bucket = u.netloc.split("@", 1)[0]
    object_key = urlparse(object_url).path.lstrip("/")
    boto3.client(
        "s3",
        endpoint_url=stage.endpoint_url,
        aws_access_key_id=stage.credential["access_key_id"],
        aws_secret_access_key=stage.credential["secret_access_key"],
        region_name="auto",
    ).delete_object(Bucket=bucket, Key=object_key)


def _land_via_copy_into(
    cur: Any,
    stage: DatabricksStage,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    rows: list[dict],
    replace: bool,
) -> None:
    """Bulk COPY-INTO ingest (REQ-990): stage the batch as Parquet, install+validate the UC credential
    that lets Databricks read it, then ``COPY INTO`` the Delta table (columnar, MPP). Replace truncates
    first (same shape as the INSERT path). The staged object is removed after ingest."""
    import uuid

    key = f"{catalog}/{schema}/{table}/{uuid.uuid4().hex}.parquet"
    object_url = _stage_parquet(stage, key, _rows_to_arrow(columns, rows))
    try:
        # Install + VALIDATE the UC storage credential + external location so Databricks can read the
        # staged object — a bad credential / unreachable path raises here (never a silent skip).
        ensure_external_link(
            stage.uc_host, stage.uc_token, location=object_url, credential=stage.credential
        )
        target = table_node(catalog, schema, table)
        if replace:
            cur.execute(_dbx(exp.TruncateTable(expressions=[target.copy()])))
        # The staged object is read by its path, a string literal in the FROM of COPY INTO.
        staged = exp.select(*column_nodes(name for name, _ in columns)).from_(
            exp.Table(this=exp.Literal.string(object_url))
        )
        copy = exp.Copy(
            this=target,
            kind=True,
            files=[staged.subquery()],
            params=[
                exp.CopyParameter(this=exp.var("FILEFORMAT"), expression=exp.var("PARQUET")),
                exp.CopyParameter(
                    this=exp.var("COPY_OPTIONS"),
                    expressions=[
                        exp.Property(
                            this=exp.Literal.string("force"), value=exp.Literal.string("true")
                        )
                    ],
                ),
            ],
        )
        cur.execute(_dbx(copy))
    finally:
        _unstage(stage, object_url)


def land_databricks_native(
    cur: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    rows: list[dict],
    change_signal: str = "ttl",
    watermark_column: str | None = None,
    stage: DatabricksStage | None = None,
    pk_columns: list[str] | None = None,
) -> str:
    """Land ``rows`` into the Databricks table through the engine's own cursor (REQ-987, REQ-990).

    Shape from ``change_signal`` (REQ-932): a poll signal with a watermark APPENDS the delta; every
    other batch REPLACES (``TRUNCATE`` first). Ingest path is capability-gated (REQ-990): a batch of
    ``COPY_INTO_ROW_THRESHOLD`` rows or more lands via the bulk ``COPY INTO`` from a staged Parquet
    object when ``stage`` is configured; a smaller batch (or no stage — the target then lacks bulk)
    lands as one multi-row ``INSERT … VALUES``. Explicit gate, never a silent fallback. Returns the
    qualified name."""
    _ensure_namespace(cur, catalog, schema)
    cur.execute(_create_ddl(catalog, schema, table, columns, pk_columns))
    qualified = _qualified(catalog, schema, table)
    replace = select_landing_shape(change_signal, watermark_column) != APPEND
    # Ingest gate (REQ-990): large batch + a configured object stage → columnar bulk COPY INTO; a
    # small batch or no stage → multi-row INSERT (acceptable per REQ-990 for tiny/no-bulk writes).
    if stage is not None and len(rows) >= COPY_INTO_ROW_THRESHOLD:
        _land_via_copy_into(
            cur,
            stage,
            catalog=catalog,
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            replace=replace,
        )
        return qualified
    target = table_node(catalog, schema, table)
    if replace:
        cur.execute(_dbx(exp.TruncateTable(expressions=[target.copy()])))
    if rows:
        colnames = [name for name, _ in columns]
        params: list[Any] = []
        for r in rows:
            for name, ir_type in columns:
                params.append(_coerce(r.get(name), ir_type))
        values = exp.Values(expressions=[placeholders(len(colnames)) for _ in rows])
        insert = exp.Insert(this=schema_node(target, colnames), expression=values)
        cur.execute(_dbx(insert), params)
    return qualified


# -- landed metadata (REQ-1657: keys REQ-1652, descriptions REQ-1654, tags REQ-1655) -------------
#
# Unity Catalog holds informational PRIMARY/FOREIGN KEY constraints, COMMENTs on tables and
# columns, and key/value TAGs on both. There is no view layer on Databricks (the landed Delta table
# IS the compiler's physical name), so every target is its replica alone. All facts confirmed live:
# a PRIMARY KEY column must be NOT NULL; dropping a PRIMARY KEY with dependent FOREIGN KEYs needs
# CASCADE; a tag key may not contain ``.`` ``=`` ``>`` ``<`` ``%`` ``&`` ``?`` ``\``.

#: Prefix of every tag Provisa sets: ``provisa_governance:<tag id>``.
TAG_PREFIX = "provisa_governance:"

_TAG_RESERVED = re.compile(r"[.=<>%&?\\\s]")


def _tag_safe(raw: str) -> str:
    return _TAG_RESERVED.sub("_", raw.replace("-", "_"))


def tag_key(tag_id: str) -> str:
    """The Unity Catalog tag key for a model tag id."""
    return f"{TAG_PREFIX}{_tag_safe(tag_id.lower())}"


def _where(parts: Parts, alias: str | None = None) -> exp.Expr:
    """``table_schema = '<schema>' AND table_name = '<table>'`` (columns of ``alias`` when
    given)."""
    _, schema, table = parts
    return exp.and_(
        exp.column("table_schema", table=alias).eq(exp.Literal.string(schema)),
        exp.column("table_name", table=alias).eq(exp.Literal.string(table)),
    )


def object_exists(cur: Any, parts: Parts) -> bool:
    catalog = parts[0]
    probe = (
        exp.select(exp.Literal.number(1))
        .from_(_info_schema(catalog, "tables"))
        .where(_where(parts))
    )
    cur.execute(_dbx(probe))
    return bool(cur.fetchall())


def existing_primary_key(cur: Any, parts: Parts) -> tuple[str, ...]:
    catalog = parts[0]
    on = exp.and_(
        *(
            exp.column(key, table="k").eq(exp.column(key, table="c"))
            for key in ("constraint_catalog", "constraint_schema", "constraint_name")
        )
    )
    query = (
        exp.select(exp.column("column_name", table="k"))
        .from_(_info_schema(catalog, "table_constraints").as_("c"))
        .join(_info_schema(catalog, "key_column_usage").as_("k"), on=on)
        .where(
            exp.and_(
                exp.column("constraint_type", table="c").eq(exp.Literal.string("PRIMARY KEY")),
                _where(parts, "c"),
            )
        )
        .order_by(exp.column("ordinal_position", table="k"))
    )
    cur.execute(_dbx(query))
    return tuple(str(r[0]) for r in cur.fetchall())


def existing_foreign_keys(cur: Any, parts: Parts) -> frozenset[str]:
    catalog = parts[0]
    query = (
        exp.select("constraint_name")
        .from_(_info_schema(catalog, "table_constraints"))
        .where(
            exp.and_(
                exp.column("constraint_type").eq(exp.Literal.string("FOREIGN KEY")),
                _where(parts),
            )
        )
    )
    cur.execute(_dbx(query))
    return frozenset(str(r[0]) for r in cur.fetchall())


def existing_comments(cur: Any, parts: Parts) -> tuple[str, dict[str, str]]:
    catalog = parts[0]
    cur.execute(
        _dbx(exp.select("comment").from_(_info_schema(catalog, "tables")).where(_where(parts)))
    )
    rows = cur.fetchall()
    table_comment = str(rows[0][0] or "") if rows else ""
    cur.execute(
        _dbx(
            exp.select("column_name", "comment")
            .from_(_info_schema(catalog, "columns"))
            .where(_where(parts))
        )
    )
    return table_comment, {str(c): str(comment or "") for c, comment in cur.fetchall()}


@dataclass(frozen=True)
class ObjectTags:
    table: dict[str, str]
    columns: dict[str, dict[str, str]]


def existing_tags(cur: Any, parts: Parts) -> ObjectTags:
    """The Provisa-prefixed tags on the table and its columns (a tag of any other origin is not
    read, so it can never be touched)."""
    catalog, schema, table = parts
    where = exp.and_(
        exp.column("schema_name").eq(exp.Literal.string(schema)),
        exp.column("table_name").eq(exp.Literal.string(table)),
    )
    cur.execute(
        _dbx(
            exp.select("tag_name", "tag_value")
            .from_(_info_schema(catalog, "table_tags"))
            .where(where)
        )
    )
    table_tags = {str(k): str(v or "") for k, v in cur.fetchall() if str(k).startswith(TAG_PREFIX)}
    cur.execute(
        _dbx(
            exp.select("column_name", "tag_name", "tag_value")
            .from_(_info_schema(catalog, "column_tags"))
            .where(where.copy())
        )
    )
    columns: dict[str, dict[str, str]] = {}
    for column, k, v in cur.fetchall():
        if str(k).startswith(TAG_PREFIX):
            columns.setdefault(str(column), {})[str(k)] = str(v or "")
    return ObjectTags(table=table_tags, columns=columns)


def _alter(parts: Parts, *actions: exp.Expr) -> str:
    """``ALTER TABLE <parts> <actions>``, written for Databricks."""
    return _dbx(exp.Alter(this=table_node(*parts), kind="TABLE", actions=list(actions)))


def constraint_statements(
    targets: dict[str, KeyTarget],
    edges: list[ForeignKeyEdge],
    existing_primary_keys: dict[Parts, tuple[str, ...]],
    existing_foreign_keys: dict[Parts, frozenset[str]],
) -> list[str]:
    """PRIMARY KEY and FOREIGN KEY DDL. A matching PRIMARY KEY is left alone; a differing one is
    replaced (``DROP ... CASCADE`` takes its dependent FOREIGN KEYs with it, so every edge into a
    replaced key is re-added); a FOREIGN KEY of the same name is skipped; a ``provisa_fk_*`` key
    nothing declares any more is withdrawn -- keys of any other origin are never touched."""
    stmts: list[str] = []
    replaced: set[Parts] = set()
    for identity in sorted(targets):
        target = targets[identity]
        if not target.primary_key:
            continue
        current = existing_primary_keys.get(target.replica, ())
        if current == target.primary_key:
            continue
        if current:
            # SQLGlot holds DROP PRIMARY KEY CASCADE as a constant action of its ALTER node.
            stmts.append(
                _alter(target.replica, exp.Command(this="DROP", expression="PRIMARY KEY CASCADE"))
            )
            replaced.add(target.replica)
        for column in target.primary_key:
            stmts.append(
                _dbx(
                    fill(
                        "ALTER TABLE __t ALTER COLUMN __c SET NOT NULL",
                        t=table_node(*target.replica),
                        c=exp.to_identifier(column, quoted=True),
                        dialect="databricks",
                    )
                )
            )
        stmts.append(
            _alter(
                target.replica,
                exp.AddConstraint(
                    expressions=[_primary_key(target.replica[2], target.primary_key)]
                ),
            )
        )
    wanted: dict[Parts, set[str]] = {}
    for edge in edges:
        holder = targets[edge.holder].replica
        referenced = targets[edge.referenced].replica
        wanted.setdefault(holder, set()).add(edge.name)
        if (
            edge.name in existing_foreign_keys.get(holder, frozenset())
            and referenced not in replaced
        ):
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
        stmts.append(_alter(holder, exp.AddConstraint(expressions=[constraint])))
    for holder, names in existing_foreign_keys.items():
        for name in sorted(names):
            if name.startswith(FK_PREFIX) and name not in wanted.get(holder, set()):
                stmts.append(
                    _alter(
                        holder,
                        exp.Drop(tables=[table_node(name)], kind="CONSTRAINT"),
                    )
                )
    return stmts


def comment_statements(
    targets: dict[str, KeyTarget], existing: dict[Parts, tuple[str, dict[str, str]]]
) -> list[str]:
    """COMMENT DDL for the model's descriptions. Written when the current comment does not already
    begin with the description, so a comment another writer extended stands, and an empty
    description never erases anything."""

    def needs(current: str, description: str) -> bool:
        return bool(description) and not current.startswith(description)

    stmts: list[str] = []
    for identity in sorted(targets):
        target = targets[identity]
        current_table, current_columns = existing.get(target.replica, ("", {}))
        if needs(current_table, target.description):
            comment = exp.Comment(
                this=table_node(*target.replica),
                kind="TABLE",
                expression=exp.Literal.string(target.description),
            )
            stmts.append(_dbx(comment))
        for column, description in sorted((target.column_descriptions or {}).items()):
            if needs(current_columns.get(column, ""), description):
                stmts.append(
                    _alter(
                        target.replica,
                        exp.AlterColumn(
                            this=exp.to_identifier(column, quoted=True),
                            comment=exp.Literal.string(description),
                        ),
                    )
                )
    return stmts


def _set_tags(tag: str, value: str) -> exp.AlterSet:
    """``SET TAGS ('tag' = 'value')``: SQLGlot's tag assignment of an ALTER."""
    pair = exp.EQ(this=exp.Literal.string(tag), expression=exp.Literal.string(value))
    return exp.AlterSet(tag=[exp.Paren(this=pair)])


def _column_tags(parts: Parts, column: str, clause: str) -> str:
    """``ALTER TABLE <parts> ALTER COLUMN <column> <clause>``: the table and column are quoted
    nodes, ``clause`` a SET TAGS or UNSET TAGS of quoted literals."""
    # REQ-913: writer, SQLGlot reads ALTER COLUMN SET/UNSET TAGS only as a command; names are nodes.
    return f"ALTER TABLE {_qualified(*parts)} ALTER COLUMN {_dbx(column_node(column))} {clause}"


def _unset_tags(tag: str) -> str:
    # REQ-913: writer, SQLGlot reads UNSET TAGS only as a command; the tag is a quoted literal.
    return f"UNSET TAGS ({_dbx(exp.Literal.string(tag))})"


def _set_tags_clause(tag: str, value: str) -> str:
    pair = exp.EQ(this=exp.Literal.string(tag), expression=exp.Literal.string(value))
    # REQ-913: writer, the SET TAGS clause of ALTER COLUMN, a command to SQLGlot; a literal pair.
    return f"SET TAGS {_dbx(exp.Paren(this=pair))}"


def tag_statements(
    targets: dict[str, KeyTarget],
    existing: dict[Parts, ObjectTags],
    known_tags: frozenset[str],
) -> list[str]:
    """The stewards' classifications as Unity Catalog tags (REQ-1655): ``provisa_governance:<tag>``
    = the assignment's reason (else the tag id), on the table and each tagged column. A tag the
    model defines that sits on an object but is no longer assigned there is unset."""
    known = {tag_key(t) for t in known_tags}
    stmts: list[str] = []
    for identity in sorted(targets):
        target = targets[identity]
        wanted_table = {tag_key(tag): value for tag, value in target.tags}
        wanted_columns = {
            column: {tag_key(tag): value for tag, value in tags}
            for column, tags in (target.column_tags or {}).items()
        }
        current = existing.get(target.replica, ObjectTags(table={}, columns={}))
        parts = target.replica
        for tag, value in sorted(wanted_table.items()):
            if current.table.get(tag) != value:
                stmts.append(_alter(parts, _set_tags(tag, value)))
        for tag in sorted((set(current.table) & known) - set(wanted_table)):
            # REQ-913: writer, SQLGlot reads UNSET TAGS only as a command; the table is a node.
            stmts.append(f"ALTER TABLE {_qualified(*parts)} {_unset_tags(tag)}")
        for column in sorted(set(wanted_columns) | set(current.columns)):
            wanted = wanted_columns.get(column, {})
            have = current.columns.get(column, {})
            for tag, value in sorted(wanted.items()):
                if have.get(tag) != value:
                    stmts.append(_column_tags(parts, column, _set_tags_clause(tag, value)))
            for tag in sorted((set(have) & known) - set(wanted)):
                stmts.append(_column_tags(parts, column, _unset_tags(tag)))
    return stmts


def reconcile_metadata_native(
    cur: Any,
    *,
    targets: dict[str, KeyTarget],
    edges: list[ForeignKeyEdge],
    known_tags: frozenset[str] = frozenset(),
) -> int:
    """Read each table's current keys, tags and comments, then apply exactly the statements that
    change something. A table that does not exist yet (an MV before its first refresh) is left for
    the converge that creates it, with the edges touching it. Returns the statements run."""
    present = {ident: t for ident, t in targets.items() if object_exists(cur, t.replica)}
    edges = [e for e in edges if e.holder in present and e.referenced in present]
    pks: dict[Parts, tuple[str, ...]] = {}
    fks: dict[Parts, frozenset[str]] = {}
    tags: dict[Parts, ObjectTags] = {}
    comments: dict[Parts, tuple[str, dict[str, str]]] = {}
    for target in present.values():
        if target.replica in pks:
            continue
        pks[target.replica] = existing_primary_key(cur, target.replica)
        fks[target.replica] = existing_foreign_keys(cur, target.replica)
        tags[target.replica] = existing_tags(cur, target.replica)
        comments[target.replica] = existing_comments(cur, target.replica)
    statements = (
        constraint_statements(present, edges, pks, fks)
        + tag_statements(present, tags, known_tags)
        + comment_statements(present, comments)
    )
    applied = 0
    for stmt in statements:
        try:
            cur.execute(stmt)
            applied += 1
        except Exception as exc:  # noqa: BLE001 - the DBAPI's error type is the driver's, not ours
            # One table's refusal (a key column holding NULLs) must not withhold every other
            # table's keys, tags and comments. Logged verbatim; nothing is retried or hidden.
            log.warning("landed metadata statement refused: %s -- %s", stmt, exc)
    return applied
