# Copyright (c) 2026 Kenneth Stott
# Canary: f44c4f72-a8e5-4f4e-a326-1f5eb12cc716
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL identifier/type helpers and semantic<->physical rewrites (REQ-641).

Extracted from sql_gen.py: identifier quoting, join-column expression builders,
type-compatibility helpers, and semantic-name <-> physical/catalog SQL rewriting.
Leaf module: depends only on sql_types and sqlglot, never on sql_gen.
"""

from __future__ import annotations

from provisa.compiler.sql_literals import sql_literal

import functools
import re as _re
from dataclasses import dataclass
from datetime import datetime, timezone
from collections.abc import Callable, Container, Iterator
from typing import TYPE_CHECKING, Any, cast

import sqlglot
import sqlglot.expressions as exp
from sqlglot.helper import find_new_name

from provisa.compiler.cte_utils import (
    RULE_NAME_AS_JUDGED,
    is_write_target,
    lead_with,
    names_a_cte_in_scope,
)
from provisa.compiler.governed_relation import (
    RULE_NAME,
    SOURCE_NAME,
    ReadThrough,
    read_name,
    read_through,
)
from provisa.compiler.ontology_classes import is_class_table_id
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.core.domain_policy import trusted_mark
from provisa.core.ir_types import EPOCH_UNITS

if TYPE_CHECKING:
    from provisa.compiler.stage2 import RelationNames


def split_sql_statements(sql: str) -> list[str]:
    """Split a batch into statements on TOP-LEVEL semicolons ONLY, statement-aware.

    Uses sqlglot's tokenizer so a ``;`` inside a string literal, quoted identifier, comment, or a
    dollar-quoted block does NOT mis-split (a naive ``str.split(';')`` turns ``SELECT 'a;b'`` into two
    malformed fragments). Original statement text is preserved (sliced between top-level semicolon
    tokens, not re-rendered), so COPY/CTAS regex matching and governance see EXACTLY what executes —
    closing the parser-differential where the batch was tokenized one way for governance and another
    at execution. A segment holding no token but comments (a trailing ``;``, ``-- ping``) is dropped."""
    # REQ-2403: a client repeats its statements, and every execution splits its text first.
    if len(sql) <= _SPLIT_KEPT_LEN:
        return list(_split_kept(sql))
    return list(_split(sql))


# The longest text whose split is kept: a client's own statements, not a bulk payload's.
_SPLIT_KEPT_LEN = 16384


@functools.lru_cache(maxsize=1024)
def _split_kept(sql: str) -> tuple[str, ...]:
    return _split(sql)


def _split(sql: str) -> tuple[str, ...]:
    tokens = sqlglot.tokenize(sql, read="postgres")
    stmts: list[str] = []
    start = 0
    held = False  # the segment since the last ';' holds a token: comments are not tokens
    for tok in tokens:
        if tok.token_type == sqlglot.TokenType.SEMICOLON:
            if held:
                stmts.append(sql[start : tok.start].strip())
            held = False
            start = tok.end + 1
        else:
            held = True
    if held:
        stmts.append(sql[start:].strip())
    return tuple(stmts)


def holds_no_statement(sql: str) -> bool:
    """True when ``sql`` holds nothing but whitespace, comments and ``;``: PostgreSQL answers it
    with EmptyQueryResponse on both protocols (REQ-2167)."""
    return not split_sql_statements(sql)


# --- Type coercion for cross-source JOINs ---

_NUMERIC_TYPES = {
    "tinyint",
    "smallint",
    "integer",
    "int",
    "bigint",
    "real",
    "double",
    "decimal",
    "numeric",
}
_STRING_TYPES = {"varchar", "char", "text", "varbinary", "bytea", "uuid"}
_TEMPORAL_TYPES = {
    "date",
    "time",
    "timestamp",
    "time with time zone",
    "timestamp with time zone",
    "timestamptz",  # REQ-2050
}


@functools.lru_cache(maxsize=4096)
def _q(name: str) -> str:
    """``name`` as one double-quoted SQL identifier: a quote inside it is doubled, so a name a
    request gives (a where or order_by key, a distinct_on column) never ends the identifier.
    Memoized: a statement quotes the same few names many times."""
    return exp.to_identifier(name, quoted=True).sql(dialect="postgres")


def _base_type(column_type: str) -> str:
    """Normalize parameterized types: varchar(100) → varchar, decimal(10,2) → decimal."""
    return column_type.lower().split("(")[0].strip()


def _types_compatible(type_a: str, type_b: str) -> bool:
    """Check if two the engine types are implicitly coercible (no CAST needed)."""
    a, b = _base_type(type_a), _base_type(type_b)
    if a == b:
        return True
    for group in (_NUMERIC_TYPES, _STRING_TYPES, _TEMPORAL_TYPES):
        if a in group and b in group:
            return True
    return False


def _common_cast_type(type_a: str, type_b: str) -> str:
    """Pick a common type to CAST both sides to when types are incompatible."""
    a, b = _base_type(type_a), _base_type(type_b)
    # If one side is string, cast the other to VARCHAR
    if a in _STRING_TYPES:
        return "VARCHAR"
    if b in _STRING_TYPES:
        return "VARCHAR"
    # Numeric vs temporal — use VARCHAR as safe fallback
    return "VARCHAR"


def _sql_str_literal(val: str) -> str:
    """Escape and quote a string as a SQL VARCHAR literal (Trino)."""
    return "VARCHAR " + sql_literal(val, "trino")


def join_operand(value: exp.Expr, my_type: str, other_type: str) -> exp.Expr:
    """One side of a join equality, ``value`` (of ``my_type``) compared with a value of
    ``other_type``: CAST to their common type only when the two are not implicitly coercible.
    The one rule every join of two columns takes: a foreign-key join and each pair of a junction's
    joins (REQ-1586), on the GraphQL and the Cypher path alike."""
    if _types_compatible(my_type, other_type):
        return value
    return exp.cast(value, _common_cast_type(my_type, other_type))


def join_equality(
    left: exp.Expr, left_type: str, right: exp.Expr, right_type: str
) -> exp.EQ:  # REQ-1586
    """``left = right``, each side cast by :func:`join_operand` against the other's type."""
    return exp.EQ(
        this=join_operand(left, left_type, right_type),
        expression=join_operand(right, right_type, left_type),
    )


def _join_column_expr_for(alias: str | None, column: str, my_type: str, other_type: str) -> str:
    """Build a column expression, adding CAST only when types are incompatible."""
    col: exp.Expr = exp.column(column, table=alias, quoted=True)
    return join_operand(col, my_type, other_type).sql(dialect="postgres")


def _join_column_expr(alias: str, column: str, my_type: str, other_type: str) -> str:
    return _join_column_expr_for(alias, column, my_type, other_type)


# --- Table reference helpers ---


def _table_ref(meta: TableMeta, use_catalog: bool) -> str:
    """Build a fully qualified table reference."""
    if use_catalog:
        return f"{_q(meta.catalog_name)}.{_q(meta.schema_name)}.{_q(meta.table_name)}"
    return f"{_q(meta.schema_name)}.{_q(meta.table_name)}"


def travel_arguments(  # REQ-1163, REQ-913
    field_node: Any,  # noqa: ANN401 -- a GraphQL FieldNode
    variables: dict | None,
) -> list[exp.Kwarg]:
    """The time a GraphQL field's ``as_of`` / ``as_recorded`` arguments read its relation at, as
    the named arguments of the SQL call form a relation's time travel is written in
    (``"s"."t"(as_of => '…')``, provisa.mv.time_travel); none when the field says none. Each
    value is validated before it is put in the statement."""
    from provisa.compiler.sql_where import _extract_value
    from provisa.mv.bitemporal import parse_as_of, parse_as_recorded

    said = {
        a.name.value: _extract_value(a.value, variables)
        for a in (field_node.arguments or ())
        if a.name.value in ("as_of", "as_recorded")
    }
    arguments: list[exp.Kwarg] = []
    for name, parse in (("as_of", parse_as_of), ("as_recorded", parse_as_recorded)):
        value = said.get(name)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"{name} takes an ISO 8601 time, not {value!r}")
        parse(value)
        arguments.append(exp.Kwarg(this=exp.Var(this=name), expression=exp.Literal.string(value)))
    return arguments


def semantic_table_name(meta: TableMeta) -> str:  # REQ-641
    """Bare (unquoted) semantic table name — central naming authority always."""
    from provisa.compiler.naming import apply_sql_name, bare_field_name

    raw = meta.display_name or bare_field_name(meta.field_name, meta.domain_id)
    return apply_sql_name(raw)


def semantic_ref(meta: TableMeta) -> str:
    """Semantic table reference: domain_schema.table_name (as JDBC clients see it) — a
    registered table's quoted name in the model's SQL."""
    from provisa.compiler.naming import domain_to_sql_name

    return f"{_q(domain_to_sql_name(meta.domain_id))}.{_q(semantic_table_name(meta))}"


TableKey = tuple[str | None, str, str]
"""A table's name as SQL addresses it: (catalog or None, schema, table), each part the name the
identifier denotes (PostgreSQL's folding applied), never its spelling."""

TableRenames = dict[TableKey, TableKey]


def _ident_name(ident: Any) -> str | None:
    """The name an identifier denotes: as written when quoted, folded to lower case when not
    (PostgreSQL's rule, the dialect every statement here is parsed in)."""
    if not isinstance(ident, exp.Identifier):
        return None
    return ident.name if ident.quoted else ident.name.lower()


def _table_name_ident(table: exp.Table) -> exp.Identifier | None:
    """The identifier naming ``table``: its own, or the call's for a relation read in the call form
    time travel writes (``"s"."t"(as_of => ...)``, :func:`travel_arguments`). None for a function in FROM."""
    this = table.this
    if isinstance(this, exp.Anonymous):
        this = this.this
    return this if isinstance(this, exp.Identifier) else None


def _relation_key(catalog: Any, db: Any, name: Any) -> TableKey | None:
    schema, table = _ident_name(db), _ident_name(name)
    if schema is None or table is None:
        return None
    return (_ident_name(catalog), schema, table)


def _takes_alias(table: exp.Table) -> bool:
    """Whether ``table`` stands where SQL lets it be aliased: never an INSERT's target (its column
    list follows it, REQ-670) or a TRUNCATE's (REQ-1942)."""
    return not isinstance(table.parent, (exp.Schema, exp.Insert, exp.TruncateTable))


TableAddress = Callable[[TableKey], "exp.Table | None"]
# A naming function: a table's logical name to the address SQL reads (or writes) it at, as a
# table node whose identifiers the dialect quotes, or None for a name it does not address. Today's
# callers pass their mapping (:func:`_address_by`); REQ-913 makes this the one logical-to-store
# mapping, so housekeeping writes authored in logical names are later addressed by the same step.


def _address_by(renames: TableRenames) -> TableAddress:
    """The naming function of a fixed mapping."""

    def address(key: TableKey) -> exp.Table | None:
        new = renames.get(key)
        if new is None:
            return None
        catalog, schema, table = new
        return exp.table_(table, db=schema, catalog=catalog, quoted=True)

    return address


def _set_relation(node: exp.Expr, name_arg: str, address: exp.Table) -> None:
    """``node``'s (a table's or a column's) qualifier parts set to ``address``'s."""
    for arg, part in ((name_arg, address.this), ("db", address.args.get("db"))):
        node.set(arg, part.copy() if part is not None else None)
    catalog = address.args.get("catalog")
    node.set("catalog", catalog.copy() if catalog is not None else None)


def rename_tables(  # REQ-913
    tree: exp.Expr, address: TableAddress, *, keep: Container[TableKey]
) -> None:
    """Rename, in place, every table reference of ``tree`` that ``address`` addresses, and every
    column qualified by that reference's full name (``"s"."t"."c"``). A name in ``keep`` is left
    as written: a table already named physically (staging, temp, manifest) is never addressed.

    Only a schema-qualified name is looked up. A CTE's name and a derived table's alias are never
    schema-qualified, so no reference to one is renamed, nor is a column qualified by a bare table
    or alias name. A reference whose bare name changes keeps the name its columns bind to: an
    unaliased one that a column qualifies by that bare name is aliased by it, and a column
    qualifying it by its full name is bound to that alias.

    SQLGlot mechanisms considered: ``exp.replace_tables`` takes a fixed ``{str: str}`` mapping, not
    a naming function; it marks each replacement with a ``/* original */`` comment that reaches the
    emitted SQL, keys tables by a dot-joined string (a quoted name holding a dot collides with a
    qualified one) and leaves column qualifiers naming the old table. ``optimizer.scope``
    (``traverse_scope``) builds no scope for an UPDATE, DELETE or INSERT target, which the write
    side needs, and the CTE/derived-table exclusion it would give follows already from looking up
    schema-qualified names only. So this walks ``find_all(exp.Table)`` itself."""
    bare_qualifiers = {
        _ident_name(col.args.get("table"))
        for col in tree.find_all(exp.Column)
        if col.args.get("db") is None
    }
    renamed: dict[TableKey, exp.Table] = {}
    pinned: dict[TableKey, str] = {}
    for table in list(tree.find_all(exp.Table)):
        name = _table_name_ident(table)
        key = _relation_key(table.args.get("catalog"), table.args.get("db"), name)
        if key is None or name is None or key in keep:
            continue
        new = renamed[key] if key in renamed else address(key)
        if new is None:
            continue
        renamed[key] = new
        if (
            _ident_name(new.this) != key[2]
            and not table.alias
            and key[2] in bare_qualifiers
            and _takes_alias(table)
        ):
            table.set("alias", exp.TableAlias(this=exp.to_identifier(key[2], quoted=True)))
            pinned[key] = key[2]
        name.replace(new.this.copy())
        table.set("db", new.args["db"].copy())
        catalog = new.args.get("catalog")
        table.set("catalog", catalog.copy() if catalog is not None else None)
    for col in tree.find_all(exp.Column):
        key = _relation_key(col.args.get("catalog"), col.args.get("db"), col.args.get("table"))
        if key is None or key in keep:
            continue
        if key in pinned:
            col.set("table", exp.to_identifier(pinned[key], quoted=True))
            col.set("db", None)
            col.set("catalog", None)
            continue
        new = renamed[key] if key in renamed else address(key)
        if new is not None:
            renamed[key] = new
            _set_relation(col, "table", new)


def _renamed(tree: exp.Expr, renames: TableRenames) -> exp.Expr:
    """``tree`` with :func:`rename_tables` applied by ``renames``, in place; the statement
    returned is ``tree``. No caller names a physically named table to keep yet (REQ-913)."""
    if renames:
        rename_tables(tree, _address_by(renames), keep=frozenset())
    return tree


def _key(meta: TableMeta, use_catalog: bool) -> TableKey:
    return (meta.catalog_name if use_catalog else None, meta.schema_name, meta.table_name)


def _semantic_key(meta: TableMeta) -> TableKey:
    """The key of :func:`semantic_ref`."""
    from provisa.compiler.naming import domain_to_sql_name

    return (None, domain_to_sql_name(meta.domain_id), semantic_table_name(meta))


def _context_stamp(ctx: CompilationContext) -> tuple[Any, ...]:
    """What a lookup derived from ``ctx`` was derived from. A context is built once
    (compiler/context.py) and only read afterwards, so this is a guard, not the design's
    invalidation: each map compared by object and size, so the stamp costs the same whatever the
    model's size (a statement reads it once per derived lookup; tests/unit/test_lowering_memo.py)."""
    return (
        id(ctx.tables),
        len(ctx.tables),
        id(ctx.joins),
        len(ctx.joins),
        id(ctx.physical_to_sql),
        len(ctx.physical_to_sql),
        id(ctx.virtual_columns),
        len(ctx.virtual_columns),
        id(ctx.row_virtual_columns),
        len(ctx.row_virtual_columns),
        id(ctx.registry),
    )


def context_derived(ctx: CompilationContext, kind: Any, build: Any) -> Any:
    """``build(ctx)``, kept on the context (``CompilationContext.lowering_memo``) for every later
    statement of it: keyed by the SQL naming convention in force (an org's own convention names
    its tables otherwise, REQ-1327) and rebuilt when the context's stamp differs from the one it
    was built under. Two connections deriving one at once both build it; either answer is the
    same."""
    from provisa.compiler.naming import active_sql_convention

    key = (kind, active_sql_convention())
    stamp = _context_stamp(ctx)
    held = ctx.lowering_memo.get(key)
    if held is not None and held[0] == stamp:
        return held[1]
    value = build(ctx)
    ctx.lowering_memo[key] = (stamp, value)
    return value


def _physical_to_semantic(ctx: CompilationContext) -> TableRenames:
    """Each registered table's physical name, with and without its catalog, to its semantic
    (domain.field_name) name: :func:`make_semantic_sql`'s renames."""
    renames: TableRenames = {}
    seen: set[tuple[str, str]] = set()
    for meta in ctx.tables.values():
        key = (meta.schema_name, meta.table_name)
        if key in seen:
            continue
        seen.add(key)
        renames[_key(meta, use_catalog=False)] = _semantic_key(meta)
        renames[_key(meta, use_catalog=True)] = _semantic_key(meta)
    return renames


def make_semantic_sql(tree: exp.Expr, ctx: CompilationContext) -> exp.Expr:  # REQ-641, REQ-913
    """``tree`` with its physical table refs replaced by semantic (domain.field_name) refs, in
    place; the statement returned is ``tree``, so the caller hands over a tree it owns (a copy of
    one it keeps). What the tree carries besides its SQL -- a Cypher statement's comments as node
    comments, the provisa-params directive as metadata (compiler/params.py) -- is left on it."""
    return _renamed(tree, context_derived(ctx, "physical_to_semantic", _physical_to_semantic))


def _from_sources(node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """What ``node`` (a SELECT, UPDATE or DELETE) reads in its own FROM, JOINs (those hung on a
    joined relation too), target and USING -- never a nested query's."""
    entries = [node.this] if isinstance(node, (exp.Update, exp.Delete)) else []
    from_ = node.args.get("from_")
    if from_ is not None:
        entries.append(from_.this)
    entries.extend(j.this for j in node.args.get("joins") or [])
    entries.extend(node.args.get("using") or [])
    for entry in entries:  # read as it grows: a joined relation may carry JOINs of its own
        entries.extend(j.this for j in entry.args.get("joins") or [])
    return entries


def _from_entries(node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The tables and derived tables of :func:`_from_sources`."""
    return [e for e in _from_sources(node) if isinstance(e, (exp.Table, exp.Subquery))]


def _scopes_naming(col: exp.Column) -> Iterator[list[exp.Expr]]:  # REQ-2204
    """The relations of ``col``'s table name in each scope with one, nearest first, compared
    without letter case: DuckDB reads every name so, quoted or not, hence a reference is never
    bound past a scope an engine could read it at. Which of them the reference names, by the
    statement's own rule, is :func:`_names`'s to say."""
    said = col.table.lower()
    scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
    while scope is not None:
        named = [e for e in _from_entries(scope) if e.alias_or_name.lower() == said]
        if named:
            yield named
        scope = scope.find_ancestor(exp.Select, exp.Update, exp.Delete)


def _entries_named(col: exp.Column) -> list[exp.Expr]:  # REQ-2204
    """The relations of ``col``'s table name in the nearest scope with one."""
    return next(_scopes_naming(col), [])


def _exposed_ident(entry: exp.Expr) -> exp.Identifier | None:
    """The identifier a FROM entry is read by: its alias, or an unaliased table's own name."""
    alias = entry.args.get("alias")
    ident = alias.this if isinstance(alias, exp.TableAlias) else entry.this
    return ident if isinstance(ident, exp.Identifier) else None


def _names(col: exp.Column, entry: exp.Expr) -> bool:  # REQ-2204
    """Whether ``col``'s table name is ``entry``'s as PostgreSQL compares them
    (:func:`_ident_name`): unquoted without letter case, quoted as written."""
    name = _ident_name(_exposed_ident(entry))
    return name is not None and name == _ident_name(col.args.get("table"))


def _spell_as(col: exp.Column, entry: exp.Expr) -> None:  # REQ-2204
    """``col``'s table name spelled as ``entry``'s: a later step quotes each as it is spelled
    (:func:`normalized_tables`), and quoted, two spellings of one name are two names."""
    ident = _exposed_ident(entry)
    if ident is not None and ident.name != col.table:
        col.set("table", ident.copy())


def _reads_an_unquoted_name(col: exp.Column) -> bool:  # REQ-2204
    """Whether what ``col``'s table name reads, in the nearest scope with that name, is read by an
    unquoted one that :func:`normalized_tables` leaves so: a CTE's, a VALUES', a function's. (A
    derived table's it quotes with its references.)"""
    said = col.table.lower()
    scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
    while scope is not None:
        for source in _from_sources(scope):
            ident = _exposed_ident(source)
            if ident is not None and ident.name.lower() == said:
                return not (ident.quoted or isinstance(source, exp.Subquery))
        scope = scope.find_ancestor(exp.Select, exp.Update, exp.Delete)
    return False


def _same_named_tables(  # REQ-2204
    tree: exp.Expr, columns: list[exp.Column], tables: list[exp.Table]
) -> dict[int, str]:
    """The name to read each table by (by node id) where one FROM reads several unaliased tables
    of one name, told apart by schema (``sales.customer JOIN hr.customer``): its schema and name
    (``sales_customer``, which a refusal of its column then says), numbered where the statement
    uses that already; but a write's target keeps its own. PostgreSQL reads such a FROM; under one
    name every engine refuses it. One PostgreSQL refuses is left as written, to be refused:
    the same table twice, a CTE, derived table or alias of that name beside it, or a column
    qualified by the bare name, which is either table's. Names are compared without letter case, as
    the model and DuckDB read them."""
    schemas: dict[str, set[tuple[str, str]]] = {}
    for table in tables:
        if not table.alias:
            schemas.setdefault(table.name.lower(), set()).add(
                (table.catalog.lower(), table.db.lower())
            )
    if all(len(of_name) < 2 for of_name in schemas.values()):
        return {}
    groups: list[list[exp.Expr]] = []
    for scope in tree.find_all(exp.Select, exp.Update, exp.Delete):
        by_name: dict[str, list[exp.Expr]] = {}
        for entry in _from_entries(scope):
            by_name.setdefault(entry.alias_or_name.lower(), []).append(entry)
        for named in by_name.values():
            plain = [
                (e.catalog.lower(), e.db.lower())
                for e in named
                if isinstance(e, exp.Table)
                and isinstance(e.this, exp.Identifier)
                and not e.alias
                and not names_a_cte_in_scope(e)
            ]
            if len(named) > 1 and len(set(plain)) == len(named):
                groups.append(named)
    if not groups:
        return {}
    either = {
        id(entry)
        for col in columns
        if col.table and col.args.get("db") is None
        for entry in _entries_named(col)
    }
    taken = {identifier.name.lower() for identifier in tree.find_all(exp.Identifier)}
    names: dict[int, str] = {}
    for group in groups:
        if any(id(entry) in either for entry in group):
            continue
        for entry in group:
            if isinstance(entry.parent, (exp.Update, exp.Delete)) and entry.arg_key == "this":
                names[id(entry)] = entry.name
                continue
            said = "_".join(entry.text(k) for k in ("catalog", "db", "this") if entry.text(k))
            # Short of the 63 bytes PostgreSQL cuts a name at, so no two are cut to one.
            said = said.lower().encode()[:50].decode(errors="ignore")
            names[id(entry)] = find_new_name(taken, said)
            taken.add(names[id(entry)])
    return names


def bind_schema_qualified_columns(tree: exp.Expr) -> None:  # REQ-2204
    """Each column reference qualified by its table's schema -- ``"s"."t"."c"``, as Metabase
    writes every data query -- rebound to the name the table has in FROM: ``"t"."c"``. While the
    table is unaliased the two are one reference to PostgreSQL; once a later step aliases it
    (normalize_table_refs pins its own name) or puts a governed projection in its place (stage2),
    the schema-qualified form names nothing and PostgreSQL refuses it (42P01 "invalid reference
    to FROM-clause entry"). Bound before those steps, the reference reads the name they keep.
    Tables of one name in one FROM are first given a name each (:func:`_same_named_tables`).

    The nearest scope with a relation of the reference's table name decides: an unaliased table
    of that schema (and catalog, when the reference names one) binds it; anything else -- an
    alias, another schema's table, a derived relation, a name that differs from it by quoted
    letter case -- leaves it as written.

    A reference bound so takes its relation's spelling of the name (``FROM s.Orders WHERE
    s.orders.id = 1`` reads ``Orders.id``: :func:`_spell_as`). So does one with no schema where an
    outer query has a relation of that name too, which it would be read at once each is quoted;
    with none, it is left as written, for the validator to judge (REQ-039)."""
    columns: list[exp.Column] = []
    tables: list[exp.Table] = []
    folded: set[str] = set()  # the names relations are read by that are unquoted, not lower case
    for node in tree.find_all(exp.Column, exp.Table, exp.Subquery):
        if isinstance(node, exp.Column):
            columns.append(node)
            continue
        if isinstance(node, exp.Table):
            tables.append(node)
        ident = _exposed_ident(node)
        if ident is not None and _ident_name(ident) != ident.name:
            folded.add(ident.name.lower())
    names = _same_named_tables(tree, columns, tables)
    for col in columns:
        db = col.args.get("db")
        if db is None:
            said = col.args.get("table")
            if said is None or not (col.table.lower() in folded or _ident_name(said) != said.name):
                continue  # spelled as its relation is
            named, *outer = [*_scopes_naming(col)] or [[]]
            # A CTE's name is left as written, so a reference to it is too.
            if (
                outer
                and len(named) == 1
                and _names(col, named[0])
                and not (isinstance(named[0], exp.Table) and names_a_cte_in_scope(named[0]))
            ):
                _spell_as(col, named[0])
            continue
        catalog = col.args.get("catalog")
        named = _entries_named(col)
        read = [
            e
            for e in named
            if isinstance(e, exp.Table)
            and not e.alias
            and _names(col, e)
            and _ident_name(e.args.get("db")) == _ident_name(db)
            and (catalog is None or _ident_name(e.args.get("catalog")) == _ident_name(catalog))
        ]
        if len(read) != 1 or (len(named) > 1 and id(read[0]) not in names):
            continue
        name = names.get(id(read[0]))
        if name is not None and name != read[0].name:
            col.set("table", exp.to_identifier(name, quoted=True))
        else:
            _spell_as(col, read[0])
        col.set("db", None)
        col.set("catalog", None)
    for table in tables:
        name = names.get(id(table))
        if name is not None and name != table.name:
            table.set("alias", exp.TableAlias(this=exp.to_identifier(name, quoted=True)))


TableLookups = tuple[
    dict[str, list[tuple[str, str]]],
    dict[tuple[str, str], tuple[str, str, str]],
    dict[str, tuple[str, str]],
    dict[tuple[str, str, str], tuple[str, str, str]],
]


def _table_lookups(ctx: CompilationContext) -> TableLookups:
    """The names :func:`normalize_table_refs` resolves a table reference by."""
    # Build lookup structures from ctx
    # table_name (lower) → list of (schema_name, table_name) physical pairs
    by_name: dict[str, list[tuple[str, str]]] = {}
    # (schema_lower, name_lower) → (catalog_name, schema_name, table_name) canonical triple
    by_schema_name: dict[tuple[str, str], tuple[str, str, str]] = {}
    # field name (lower) → its table's physical pair, for an unqualified ref no table is named by
    by_field: dict[str, tuple[str, str]] = {}
    # (catalog_lower, schema_lower, name_lower) → canonical triple: two sources may hold tables of
    # one schema.table, and a reference that names its catalog is the table under that catalog
    # (naming.table_id_of), never the other's
    by_catalog_name: dict[tuple[str, str, str], tuple[str, str, str]] = {}

    from provisa.compiler.names_table import context_names

    names = context_names(ctx)
    seen: set[tuple[str, str]] = set()
    for meta in ctx.tables.values():
        key = (meta.schema_name, meta.table_name)
        by_catalog_name[
            (meta.catalog_name.lower(), meta.schema_name.lower(), meta.table_name.lower())
        ] = (meta.catalog_name, meta.schema_name, meta.table_name)
        if key in seen:
            continue
        seen.add(key)
        nl = meta.table_name.lower()
        sl = meta.schema_name.lower()
        # REQ-2163: a Class is named only under the ontology schema. A keyed table is grounded in
        # a Class named for it (REQ-2141), so the bare name stays the table's: counted as the
        # Class's too, it read as ambiguous and was left unlowered.
        if not is_class_table_id(meta.table_id):
            by_name.setdefault(nl, []).append((meta.schema_name, meta.table_name))
            # Its field name, unqualified (the domain-prefixed ``sa__orders``): read when no
            # table is named so (governance resolves it the same way, stage2).
            by_field.setdefault(meta.field_name.lower(), (meta.schema_name, meta.table_name))
        by_schema_name[(sl, nl)] = (meta.catalog_name, meta.schema_name, meta.table_name)
        # Also map pre-alias name → physical name (e.g. "registered_tables" → "registered_tables_meta")
        orig_nl: str | None = meta.original_table_name.lower() if meta.original_table_name else None
        if orig_nl is not None:
            by_name.setdefault(orig_nl, []).append((meta.schema_name, meta.table_name))
            by_schema_name[(sl, orig_nl)] = (meta.catalog_name, meta.schema_name, meta.table_name)
        # Map domain-name schema variant → physical (e.g. "shelter"."shelter__animal_breeds" → "graphql_remote"."shelter__animal_breeds")
        if meta.domain_id:
            # REQ-467: the name the model serves it under, and the schema it is served in, read
            # from the names table (its SQL row is scoped to its domain's SQL schema). An alias
            # makes it another than its physical one: left unresolved, its published columns are
            # not lowered (_lower_column_aliases).
            sql_row = names.table_row(meta.table_id, "sql")
            domain_sl = sql_row.scope[1].lower()
            # REQ-641: a physical schema entry (line 373, direct assignment) for the same key
            # takes precedence — e.g. bank.screening stays bank.screening even when
            # watch_list__screening (domain bank, alias screening) is processed later and would
            # otherwise override it.  setdefault leaves an already-set physical entry intact.
            by_schema_name.setdefault(
                (domain_sl, sql_row.name.lower()),
                (meta.catalog_name, meta.schema_name, meta.table_name),
            )
            if domain_sl != sl:
                by_schema_name.setdefault(
                    (domain_sl, nl),
                    (meta.catalog_name, meta.schema_name, meta.table_name),
                )
                if orig_nl is not None:
                    by_schema_name.setdefault(
                        (domain_sl, orig_nl),
                        (meta.catalog_name, meta.schema_name, meta.table_name),
                    )

    return by_name, by_schema_name, by_field, by_catalog_name


def tables_named(ctx: CompilationContext, table: exp.Table) -> list[tuple[str, str, str]]:
    """Each registered table the name ``table`` may mean in the model ``ctx``, as its physical
    ``(catalog, schema, table)``: the names :func:`normalized_tables` resolves by, in any letter
    case, whatever the session running holds, and after them every name governance reads a
    statement by (``stage2.context_table_map``). One for a name that names a table; several for an
    unqualified name tables of several schemas share; none for a name the model has not."""
    by_name, by_schema_name, by_field, by_catalog_name = context_derived(
        ctx, "table_lookups", _table_lookups
    )
    name = table.name.lower()
    if table.db:
        schema = table.db.lower()
        found = by_catalog_name.get((table.catalog.lower(), schema, name)) or by_schema_name.get(
            (schema, name)
        )
        if found is not None:
            return [found]
        name = f"{schema}.{name}"
    elif pairs := by_name.get(name) or ([by_field[name]] if name in by_field else []):
        return sorted({by_schema_name[(schema.lower(), held.lower())] for schema, held in pairs})
    return sorted(context_derived(ctx, "governed_names", _governed_names).get(name, ()))


def _governed_names(ctx: CompilationContext) -> dict[str, set[tuple[str, str, str]]]:
    """Each name governance reads a table of ``ctx`` by, in lower case, with the physical
    ``(catalog, schema, table)`` of each table it is one of."""
    from provisa.compiler.stage2 import context_table_map

    physical = physical_relations(ctx)
    names: dict[str, set[tuple[str, str, str]]] = {}
    for said, table_id in context_table_map(ctx).items():
        names.setdefault(said.lower(), set()).add(physical[table_id])
    return names


def _ranked_names(
    ctx: CompilationContext,
) -> tuple[RelationNames, dict[int, tuple[str, str, str]]]:  # REQ-1366
    """The names governance reads a table of ``ctx`` by, ranked as it ranks them
    (stage2.context_relation_names), and each table's physical ``(catalog, schema, table)``."""
    from provisa.compiler.stage2 import context_relation_names

    return context_relation_names(ctx), physical_relations(ctx)


def physical_relations(ctx: CompilationContext) -> dict[int, tuple[str, str, str]]:  # REQ-1366
    """Each table a name of ``ctx`` is ranked to (stage2.context_relation_names) by id, as the
    physical ``(catalog, schema, relation)`` the engine reads it at: a table of the role's surface
    as its ``TableMeta`` places it, every other registered table as ``ctx.registry`` does -- a
    rule may read a table the role is not served, and it is read there, never as written."""
    physical = {held.table_id: (held.catalog, held.schema, held.physical) for held in ctx.registry}
    physical.update(
        (meta.table_id, (meta.catalog_name, meta.schema_name, meta.table_name))
        for meta in ctx.tables.values()
    )
    return physical


def _renamed_elsewhere(ctx: CompilationContext, physical: TableKey) -> bool:  # REQ-1366
    """Whether ``physical``'s schema-only name ``(None, schema, table)`` is a key either lowering's
    rename (:func:`_semantic_to_physical`, :func:`_semantic_to_catalog_physical`) addresses as
    another table: another table's domain-qualified field or semantic name."""
    _, schema, table = physical
    schema_only: TableKey = (None, schema, table)
    to_physical = context_derived(ctx, "semantic_to_physical", _semantic_to_physical)
    to_catalog = context_derived(ctx, "semantic_to_catalog_physical", _semantic_to_catalog_physical)
    return (schema_only in to_physical and to_physical[schema_only] != schema_only) or (
        schema_only in to_catalog and to_catalog[schema_only] != physical
    )


def normalized_tables(tree: exp.Expr, ctx: CompilationContext) -> exp.Expr:  # REQ-641, REQ-913
    """Qualify and quote all table references using CompilationContext, in place; the statement
    returned is ``tree``.

    For each exp.Table node in the parsed SQL:
    - A name a CTE in scope defines (cte_utils.cte_in_scope) → the CTE: leave unchanged (REQ-039).
    - Already schema-qualified (schema.table or "schema"."table") → re-emit quoted.
    - Unqualified (table only) + unique match in ctx → add schema + quote.
    - Unqualified + ambiguous (multiple schemas) → leave unchanged.
    - Unqualified + no match → leave unchanged (governance will reject).
    """
    import sqlglot.expressions as exp

    by_name, by_schema_name, by_field, by_catalog_name = context_derived(
        ctx, "table_lookups", _table_lookups
    )
    ranked, ranked_physical = context_derived(ctx, "ranked_names", _ranked_names)

    from provisa.compiler import temp_tables
    from provisa.compiler.naming import registered_name, relation_key

    # The alias pinned below hides the table's schema-qualified name from its column references.
    bind_schema_qualified_columns(tree)
    quoted_aliases: set[str] = set()

    def _rewrite(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier):
            # REQ-2167: a function in FROM (pg_catalog.json_to_recordset(...) AS t(v int)) is
            # no table reference: it has no name to qualify, and its definition list is its own.
            return node
        if names_a_cte_in_scope(node):
            return node
        name = node.name
        db = node.db  # schema
        catalog = node.catalog
        alias = node.alias

        said = relation_key(node)
        if said is not None and said.lower() in ranked.claimed:
            # REQ-1366: a name governance reads is the table governance reads it as -- the one
            # ranking (stage2.relation_names) -- never another table whose physical name it also
            # is. One it names no table by (two claim it at one rank) governance refuses; it is
            # left as written.
            table_id = registered_name(said, ranked.table_map)
            if table_id is None:
                return node
            catalog_q, schema_q, table_q = ranked_physical[table_id]
            if (
                not db
                and registered_name(f"{schema_q}.{table_q}", ranked.table_map) == table_id
                and by_schema_name.get((schema_q.lower(), table_q.lower()))
                == (catalog_q, schema_q, table_q)
                and not _renamed_elsewhere(ctx, (catalog_q, schema_q, table_q))
            ):
                # An unqualified name gains its schema only (REQ-641) where its (schema, table)
                # is read as this table again: by governance's ranking, and by the catalog
                # stages, which place a table by its (schema, table). One whose (schema, table)
                # names another table there -- another domain's semantic name, another catalog's
                # table -- or one outside the role's surface keeps the catalog it is read at.
                # So does one either lowering's rename reads as another table: schema-only,
                # "s"."t" is also another table's domain-qualified field name there.
                catalog_q = None
        elif db:
            # Already schema-qualified — just ensure quoting
            canonical = (
                by_catalog_name.get((catalog.lower(), db.lower(), name.lower()))
                if catalog
                else None
            ) or by_schema_name.get((db.lower(), name.lower()))
            if canonical:
                catalog_q, schema_q, table_q = canonical
            else:
                # No canonical match — preserve whatever catalog the input already carried
                # (e.g. hand-authored view_sql already written as "catalog"."schema"."table")
                # rather than silently dropping it.
                catalog_q, schema_q, table_q = catalog, db, name
        elif name in temp_tables.names():
            # REQ-615: the session's own temporary table keeps its own name, ahead of a model
            # table of the same name; temp_address names it at its store address.
            return node
        else:
            # Unqualified — try unique match
            matches = by_name.get(name.lower(), [])
            if not matches and name.lower() in by_field:
                matches = [by_field[name.lower()]]
            if len(matches) == 1:
                schema_q, table_q = matches[0]
                catalog_q = None
            else:
                return node  # ambiguous or unknown — leave unchanged

        # An unaliased ref's own name is what column qualifiers in the surrounding query bind
        # to (e.g. `"inventory"."count"` with no explicit `AS`): pinned as its alias, it stays the
        # name they bind to whatever later steps do to the ref (governance's relation in its
        # place, stage2; the lowering's rename, rename_tables).
        alias_q = alias if alias else name
        quoted_aliases.add(alias_q)
        quoted_aliases.add(read_name(node))  # and the governed relation's it stands in
        # REQ-1942: a TRUNCATE's target takes no alias -- its grammar has no place for one, and
        # it has no column qualifiers to keep bound. Nor does an INSERT's (REQ-670): its column
        # list follows the target, and read back `INSERT INTO t AS t (a, b)` is an alias that
        # names columns, so the INSERT ran with no column list ("table users has 5 columns but 3
        # values were supplied").
        target = node.parent.parent if isinstance(node.parent, exp.Schema) else node.parent
        truncated = isinstance(node.parent, exp.TruncateTable) or (
            isinstance(target, exp.Insert) and target.this in (node, node.parent)
        )
        new_tbl = exp.Table(
            this=exp.Identifier(this=table_q, quoted=True),
            db=exp.Identifier(this=schema_q, quoted=True),
            catalog=exp.Identifier(this=catalog_q, quoted=True) if catalog_q else None,
            # Quoted like the table/schema/catalog identifiers beside it: the alias carries a
            # SEMANTIC name, which is free to be a reserved word ("order", "user", "table") and
            # to differ in case from the physical one. Unquoted, `FROM "public"."orders" AS order`
            # is a syntax error. Column qualifiers referencing this alias are quoted separately
            # below (they're built unquoted upstream, e.g. graph_rewriter._build_row_cast) —
            # Postgres folds an unquoted qualifier to lowercase, which stops matching a quoted
            # mixed-case alias like "mRegisteredTa".
            alias=None
            if truncated
            else exp.TableAlias(this=exp.Identifier(this=alias_q, quoted=True)),
            # REQ-1934: a TABLESAMPLE on the ref is part of what it reads; rebuilt without it, a
            # block-sampled profile statement became a whole-table read.
            sample=node.args.get("sample"),
        )
        if isinstance(node.parent, exp.Join):
            # The JOINs written on a joined ref: ``a JOIN b JOIN c ON .. ON ..`` hangs ``c`` on
            # ``b``. Those of a parenthesised group (a row rule's: a statement's is flattened or
            # refused, stage2.parenthesised_join_tables) are not carried: ClickHouse reads a name
            # of the group as the row's, and serves rows the rule excludes.
            new_tbl.set("joins", node.args.get("joins"))
        if node.meta.get(RULE_FREE):
            new_tbl.meta[RULE_FREE] = True
        return new_tbl

    # The caller's tree, changed in place; a ref hung on another, or in its clauses, before it.
    for ref in reversed(list(tree.find_all(exp.Table))):
        named = _rewrite(ref)
        if ref is tree:
            tree = named
        elif named is not ref:
            ref.replace(named)
    _lower_column_aliases(cast(exp.Expression, tree), ctx)
    _lower_virtual_columns(cast(exp.Expression, tree), ctx)

    for col in tree.find_all(exp.Column):
        tbl_id = col.args.get("table")
        if (
            isinstance(tbl_id, exp.Identifier)
            and tbl_id.this in quoted_aliases
            # Quoted, a name not in lower case no longer reads a CTE's unquoted one but an outer
            # table's. In lower case the two are one name.
            and (_ident_name(tbl_id) == tbl_id.name or not _reads_an_unquoted_name(col))
        ):
            tbl_id.set("quoted", True)
    # A derived table under one of those names -- governance's relation in a table's place keeps
    # the statement's alias (stage2, governed_relation.read_name) -- is bound by the
    # qualifiers just quoted, so its alias is quoted with them: unquoted, PostgreSQL folds a
    # mixed-case `AS mRegisteredTa` and `"mRegisteredTa"."id"` names nothing.
    for sub in tree.find_all(exp.Subquery):
        sub_alias = sub.args.get("alias")
        ident = sub_alias.this if isinstance(sub_alias, exp.TableAlias) else None
        if isinstance(ident, exp.Identifier) and ident.this in quoted_aliases:
            ident.set("quoted", True)

    return tree


#: The meta key governance marks the statement it governed with, at its root (``stage2.govern``):
#: that statement's lowering checks every table it reads (:func:`refuse_ungoverned_reads`).
GOVERNED_STATEMENT = trusted_mark("provisa_governed_statement")  # REQ-039: keyed
#: The meta key of a table reference left standing in the governed statement as it is: governance
#: ruled it has no rule to apply, or its rules are in the statement itself
#: (:func:`answered_reads_stand`; a write's target, read for the rows the write writes). Of a
#: view's derived table, that the reference it replaced was one.
RULE_FREE = trusted_mark("provisa_rule_free")  # REQ-039: keyed


def _registered_relations(ctx: CompilationContext) -> frozenset[tuple[str, str]]:
    """Each registered table's ``(schema, name)``, physical and semantic, in lower case: every
    table of the role's surface, and every table of ``ctx.registry`` -- served to the role or not
    -- at its physical relation and its stored names. The lowering lowers a table outside the
    surface to its own physical relation (:func:`physical_relations`), so one a later stage brings
    in bare is judged as a served one is, never read there with no rule (REQ-1366)."""
    from provisa.compiler.naming import domain_to_sql_name

    keys = [
        k for m in _all_table_metas(ctx) for k in (_key(m, use_catalog=False), _semantic_key(m))
    ]
    pairs = {(schema, name) for _, schema, name in keys}
    for held in ctx.registry:
        pairs.add((held.schema, held.physical))
        pairs.add((held.schema, held.table))
        if held.domain_id:
            pairs.add((domain_to_sql_name(held.domain_id), held.table))
    return frozenset((schema.lower(), name.lower()) for schema, name in pairs)


def refuse_ungoverned_reads(tree: exp.Expr, ctx: CompilationContext) -> None:  # REQ-039, REQ-203
    """Refuse (V006) a governed statement, its tables resolved, that reads a registered table
    outside every governed relation: governance puts each table the role's statement reads behind
    the role's relation (``stage2._govern_relations``), so a table that stands bare was brought in
    by a later rewrite, and no row filter, mask or hidden column was applied to it. Not refused:
    the table a write writes (its admission governs it) and one governance ruled rule-free
    (:data:`RULE_FREE`). An unqualified name is refused alike, whatever it names: each table the
    model knows is named in full by now, so one that is no CTE's in scope and no temporary
    table's lost what it read there, and a source would read its own table of that name. A
    statement is judged once, as governance left it and before optimization answers its relations
    from elsewhere: the mark is taken off. What a later stage brings in is judged there
    (:func:`refuse_brought_in`)."""
    if tree.meta.pop(GOVERNED_STATEMENT, None):
        refuse_brought_in(tree, ctx)


def refuse_brought_in(tree: exp.Expr, ctx: CompilationContext) -> None:  # REQ-039, REQ-203
    """The rule of :func:`refuse_ungoverned_reads` on a governed statement a later stage changed:
    a view answered from its own SQL (``mv.view_read.answered_views``) brings in the tables that
    SQL reads, each in the place of a reference the statement was judged with."""
    for tbl in _ungoverned_reads(tree, ctx):
        raise PermissionError(
            f"[V006] Relation {tbl.name!r} is read outside the role's governed relations"
        )


def governed_step(tree: exp.Expr) -> exp.Expr:  # REQ-039, REQ-203
    """``tree``, marked in place as a governed statement: a statement the pipeline made of a
    governed one and routes on its own (the read of a two-step write, a keyed write's key read and
    writes, a staged statement's reads). Its lowering checks every table it reads, as it checks
    the statement it was made of (:func:`refuse_ungoverned_reads`)."""
    tree.meta[GOVERNED_STATEMENT] = True
    return tree


def split_read(write: exp.Expr, query: exp.Expr) -> exp.Expr:  # REQ-039
    """``query``, a query standing in the governed write ``write``, as a statement of its own: a
    copy, led by the CTEs the write is led by, which it may read. A query that is the inside of
    a governed relation (a MERGE's USING table) is governance's own there and stays so."""
    from provisa.compiler.stage2 import as_governed_inside

    read = as_governed_inside(query)
    lead_with(read, write.args.get("with_"))
    return read


def answered_reads_stand(tree: exp.Expr, ctx: CompilationContext) -> None:  # REQ-849, REQ-039
    """Mark, in place, each registered table a statement answered from a materialized view
    (``mv.view_reinject``) still reads bare: the rules of its governed relation were folded into
    the statement's own clauses, where the view's columns carry them."""
    for tbl in _ungoverned_reads(tree, ctx):
        tbl.meta[RULE_FREE] = True


def _stands_free(tbl: exp.Table) -> bool:
    """Whether ``tbl`` is left standing (:data:`RULE_FREE`), itself or the reference whose
    derived table it is in; what is joined to that reference is not in it."""
    if tbl.meta.get(RULE_FREE):
        return True
    below: exp.Expr = tbl
    node = tbl.parent
    while node is not None:
        if node.meta.get(RULE_FREE) and isinstance(node, exp.Subquery) and node.this is below:
            return True
        below, node = node, node.parent
    return False


def _put_in_by_governance(tbl: exp.Table) -> bool:
    """Whether ``tbl`` is a relation governance itself reads: in the query of a governed relation
    (its base table, or a table its row rule or projections read), or in an expression or a query
    marked as governance's. Reached any other way -- joined to a governed relation, or hung on the
    base table inside one -- it is read under no rule. This is the lowering's own test,
    deliberately not the one governance passes a table over by
    (``stage2._inside_governed``): a mistake in either is caught by the other."""
    from provisa.compiler.stage2 import _GOVERNED

    below: exp.Expr = tbl
    node = tbl.parent
    while node is not None:
        if isinstance(node, exp.Table) and node.alias == SOURCE_NAME:
            return False
        if node.meta.get(_GOVERNED):
            if isinstance(node, exp.Subquery):
                if node.this is below:
                    return True
            elif node.args.get("with_") is not below:  # the CTEs it is led by (split_read)
                return True
        below, node = node, node.parent
    return False


def _ungoverned_reads(tree: exp.Expr, ctx: CompilationContext) -> Iterator[exp.Table]:
    """Each registered table, and each bare name no CTE in scope and no temporary table answers,
    that ``tree`` reads outside every governed relation, and not left standing there
    (:data:`RULE_FREE`); and each name of a rule's own (:data:`RULE_NAME`) the role defines."""
    from provisa.compiler import temp_tables

    registered = context_derived(ctx, "registered_relations", _registered_relations)
    for tbl in tree.find_all(exp.Table):
        if not isinstance(tbl.this, exp.Identifier):
            continue
        if tbl.meta.get(RULE_NAME):
            # An administrator's rule names it: the source's own, never what the role calls so.
            if names_a_cte_in_scope(tbl) or tbl.name in temp_tables.names():
                yield tbl
            continue
        if tbl.db:
            judged = (tbl.db.lower(), tbl.name.lower()) in registered
        else:
            judged = tbl.name not in temp_tables.names()
        if not judged or _stands_free(tbl) or _put_in_by_governance(tbl):
            continue
        if not is_write_target(tbl) and not names_a_cte_in_scope(tbl):
            yield tbl


def published_columns(ctx: CompilationContext) -> dict[int, dict[str, str]]:
    """:func:`_published_columns`, derived once per context: read, never changed, by its
    callers."""
    return context_derived(ctx, "published_columns", _published_columns)


def _published_columns(ctx: CompilationContext) -> dict[int, dict[str, str]]:
    """Per table id, each published column name that is not the column's physical name,
    lowercased, to that physical name -- an ``alias``, or a SQL naming convention's rename
    (``CompilationContext.physical_to_sql``). A published name that is another physical column of
    the same physical table is left out: it names that column. The one record of what a published
    name reads: lowering renames by it (``_column_renames``) and governance decides by it
    (``stage2.GovernanceContext.published``)."""
    by_id: dict[int, tuple[str, str]] = {
        m.table_id: (m.schema_name.lower(), m.table_name.lower()) for m in _all_table_metas(ctx)
    }
    physical: dict[tuple[str, str], set[str]] = {}
    for (table_id, phys), _ in ctx.physical_to_sql.items():
        if table_id in by_id:
            physical.setdefault(by_id[table_id], set()).add(phys.lower())
    out: dict[int, dict[str, str]] = {}
    for (table_id, phys), exposed in ctx.physical_to_sql.items():
        key = by_id.get(table_id)
        # A published name that differs from its own physical name only in case IS renamed: a
        # source that keeps case (Snowflake's ID) refuses the quoted published name ("id").
        if (
            key is None
            or exposed == phys
            or (exposed.lower() in physical[key] and exposed.lower() != phys.lower())
        ):
            continue
        out.setdefault(table_id, {})[exposed.lower()] = phys
    return out


def _column_renames(ctx: CompilationContext) -> dict[tuple[str, str], dict[str, str]]:
    """:func:`_derived_column_renames`, derived once per context."""
    return context_derived(ctx, "column_renames", _derived_column_renames)


def _derived_column_renames(ctx: CompilationContext) -> dict[tuple[str, str], dict[str, str]]:
    """Per physical ``(schema, table)`` (lowercased), each published column name to its physical
    name (``published_columns``). Lowering never renames a physical name, so it is idempotent and
    safe on SQL that is already physical. An API-backed table has no physical spelling to lower
    to: it is read from what it was materialized as (a hot VALUES CTE, an engine-cache table),
    whose columns are the SQL names (REQ-301)."""
    from provisa.compiler.complexity import api_source_types

    api_backed = api_source_types()
    by_id: dict[int, tuple[str, str]] = {}
    materialized: set[int] = set()
    for m in _all_table_metas(ctx):
        by_id[m.table_id] = (m.schema_name.lower(), m.table_name.lower())
        if m.source_type in api_backed:
            materialized.add(m.table_id)
    out: dict[tuple[str, str], dict[str, str]] = {}
    for table_id, names in published_columns(ctx).items():
        if table_id not in materialized:
            out.setdefault(by_id[table_id], {}).update(names)
    return out


# A derived source whose column names are unknown.
_ANY_NAME: set[str] = set()


def _lower_column_aliases(tree: exp.Expression, ctx: CompilationContext) -> None:
    """Rename, IN PLACE, every reference to a registered table's published column name to its
    physical name (issue #140): select lists, WHERE, GROUP/ORDER BY, function arguments, joins,
    subqueries and CTEs, qualified or not. Runs after the table refs are resolved to physical
    ``(schema, table)``. A renamed column selected bare keeps its published name as its output
    name, so the result -- and an outer query reading a derived table -- sees the published name.
    An unqualified name is renamed only where exactly one source of its scope publishes it."""
    from sqlglot.optimizer.scope import traverse_scope

    renames = _column_renames(ctx)
    if not renames:
        return
    if isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
        _lower_write_target_columns(tree, renames)
        # INSERT ... SELECT: the query it inserts is lowered as any query is.
        inserted = tree.expression
        if isinstance(inserted, exp.Query):
            _lower_column_aliases(cast(exp.Expression, inserted), ctx)
        # REQ-039: a governed write reads what the role wrote in a leading CTE, lowered as any
        # query is.
        with_ = tree.args.get("with_")
        for cte in with_.expressions if with_ is not None else []:
            if isinstance(cte.this, exp.Query):
                _lower_column_aliases(cast(exp.Expression, cte.this), ctx)
        return
    if not isinstance(tree, exp.Query):
        return
    # REQ-039: WITH w AS (<write> RETURNING ...) SELECT ... FROM w -- the write is lowered as a
    # write is; scopes below never enter a data-modifying CTE.
    with_ = tree.args.get("with_")
    for cte in with_.expressions if with_ is not None else []:
        if isinstance(cte.this, (exp.Insert, exp.Update, exp.Delete)):
            _lower_column_aliases(cast(exp.Expression, cte.this), ctx)
    for scope in traverse_scope(tree):
        tables: dict[str, dict[str, str]] = {}
        derived: list[set[str]] = []
        for name, source in scope.sources.items():
            if isinstance(source, exp.Table):
                found = renames.get((source.db.lower(), source.name.lower()))
                if found:
                    tables[name] = found
            elif isinstance(source.expression, exp.Query):
                derived.append({n.lower() for n in source.expression.named_selects})
            else:
                # A source whose columns are not a query's named selects (VALUES, a table
                # function): it may hold any name, so no unqualified name is resolved past it.
                derived.append(_ANY_NAME)
        if not tables:
            continue
        renamed: dict[int, str] = {}
        for col in scope.columns:
            if col.meta.get(RULE_NAME_AS_JUDGED):
                # REQ-263: a row rule's subquery is read as its guard judged it, by the names
                # it writes (rls.qualified_filter).
                continue
            published = col.name
            key = published.lower()
            if col.table:
                mapping = tables.get(col.table)
                physical = None if mapping is None else mapping.get(key)
            else:
                owners = [m[key] for m in tables.values() if key in m]
                plain = [
                    s
                    for n, s in scope.sources.items()
                    if isinstance(s, exp.Table) and n not in tables
                ]
                ambiguous = (
                    len(owners) != 1
                    or any(d is _ANY_NAME or key in d for d in derived)
                    or bool(plain)
                )
                physical = None if ambiguous else owners[0]
            if physical is None:
                continue
            col.set("this", exp.Identifier(this=physical, quoted=True))
            renamed[id(col)] = published
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        for projection in list(select.expressions):
            if isinstance(projection, exp.Column) and id(projection) in renamed:
                published = renamed[id(projection)]
                projection.replace(exp.alias_(projection.copy(), published, quoted=True))


def _lower_write_target_columns(
    tree: exp.Insert | exp.Update | exp.Delete, renames: dict[tuple[str, str], dict[str, str]]
) -> None:
    target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
    if isinstance(target, exp.Table):
        rename_write_columns(tree, renames.get((target.db.lower(), target.name.lower())) or {})


def rename_write_columns(
    tree: exp.Insert | exp.Update | exp.Delete, mapping: dict[str, str]
) -> None:
    """Rename, in place, the target table's columns a write names by their published name: an
    INSERT's column list and ON CONFLICT targets (its EXCLUDED row too), an UPDATE's SET targets,
    and the WHERE and RETURNING of all three -- a column there is the target's unless qualified by
    another name; a renamed RETURNING column keeps its published name as its output name. Columns
    inside a subquery belong to its own scope and are left to it."""
    target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
    if not isinstance(target, exp.Table) or not mapping:
        return
    names = {target.name.lower(), (target.alias or target.name).lower()}
    if isinstance(tree, exp.Insert):
        names.add("excluded")  # ON CONFLICT DO UPDATE's row as it was proposed
    if isinstance(tree.this, exp.Schema):
        for ident in tree.this.expressions:
            physical = mapping.get(ident.name.lower())
            if physical is not None:
                ident.set("this", physical)
                ident.set("quoted", True)
    for col in tree.find_all(exp.Column):
        # The column's own scope: the write's, or a query inside it. Searched only up to the
        # write -- a write inside a CTE (WITH d AS (DELETE ... RETURNING ...) SELECT ...) sits
        # under the outer query, which is not the column's scope (REQ-039, REQ-263).
        scope = col.find_ancestor(exp.Subquery, exp.Select, exp.Insert, exp.Update, exp.Delete)
        if scope is not tree:
            continue
        if col.table and col.table.lower() not in names:
            continue
        physical = mapping.get(col.name.lower())
        if physical is None:
            continue
        published = col.name
        col.set("this", exp.Identifier(this=physical, quoted=True))
        if isinstance(col.parent, exp.Returning):
            col.replace(exp.alias_(col.copy(), published, quoted=True))


def _virtual_tables(ctx: CompilationContext) -> dict[tuple[str, str], int]:
    """Each name a table with virtual columns is read by, lowercased, to its table id. A source is
    named here physically, or still semantically when its rename is textual
    (rewrite_semantic_to_physical's replacements run after :func:`_lower_virtual_columns`)."""
    from provisa.compiler.naming import domain_to_sql_name

    by_physical: dict[tuple[str, str], int] = {}
    for m in _all_table_metas(ctx):
        if m.table_id in ctx.virtual_columns or m.table_id in ctx.row_virtual_columns:
            by_physical[(m.schema_name.lower(), m.table_name.lower())] = m.table_id
            semantic = (domain_to_sql_name(m.domain_id).lower(), semantic_table_name(m).lower())
            by_physical[semantic] = m.table_id
    return by_physical


def _lower_virtual_columns(tree: exp.Expression, ctx: CompilationContext) -> None:
    """Answer, IN PLACE, every reference to a registered table's virtual column with what GraphQL
    answers it with: ``_name_``/``_domain_`` with the table's literal (``ctx.virtual_columns``),
    and a per-row one (``ctx.row_virtual_columns``: meta.registered_tables' table_query_name)
    with its value by the row's key. The source holds no such column, though the catalog lists
    them. A selected one keeps its name. An unqualified one is answered only where exactly one
    source of its scope is a registered table; otherwise it is left for the engine to refuse, as
    PostgreSQL does."""
    from sqlglot.optimizer.scope import traverse_scope

    by_physical: dict[tuple[str, str], int] = context_derived(
        ctx, "virtual_tables", _virtual_tables
    )
    if not by_physical or not isinstance(tree, exp.Query):
        return
    for scope in traverse_scope(tree):
        tables: dict[str, int] = {}
        others = False
        for name, source in scope.sources.items():
            found = None
            if isinstance(source, exp.Table):
                found = by_physical.get((source.db.lower(), source.name.lower()))
            if found is None:
                others = True
            else:
                tables[name] = found
        if not tables:
            continue
        for col in list(scope.columns):
            key = col.name.lower()
            if col.table:
                qualifier = col.table
            elif len(tables) == 1 and not others:
                qualifier = next(iter(tables))
            else:
                continue
            table_id = tables.get(qualifier)
            if table_id is None:
                continue
            literal = (ctx.virtual_columns.get(table_id) or {}).get(key)
            row = (ctx.row_virtual_columns.get(table_id) or {}).get(key)
            if literal is not None:
                value: exp.Expression = exp.Literal.string(literal)
            elif row is not None:
                key_column, values = row
                value = _row_value(qualifier, key_column, values)
            else:
                continue
            parent = col.parent
            if isinstance(parent, exp.Select) and col in parent.expressions:
                col.replace(exp.alias_(value, key, quoted=True))
            else:
                col.replace(value)


def _row_value(qualifier: str, key_column: str, values: dict[int, str]) -> exp.Expression:
    """``CASE <qualifier>.<key> WHEN <key> THEN '<value>' ... END``: a per-row virtual column."""
    key = exp.column(key_column, table=qualifier, quoted=True)
    if not values:
        return exp.cast(exp.null(), "varchar")
    case = exp.Case(this=key)
    for k, v in sorted(values.items()):
        case = case.when(exp.Literal.number(k), exp.Literal.string(v))
    return case


def _semantic_to_physical(ctx: CompilationContext) -> TableRenames:
    """The renames :func:`rewrite_semantic_to_physical` applies."""
    from provisa.compiler.naming import bare_field_name, domain_to_sql_name

    renames: TableRenames = {}
    seen: set[tuple[str, str, str]] = set()
    for meta in ctx.tables.values():
        # One table of one source, however many field names reach it. Two sources' tables can
        # share schema and name (two DuckDB files' main.widgets): each keeps its own semantic
        # name to lower, or the second's reaches its source unlowered.
        key = (meta.catalog_name, meta.schema_name, meta.table_name)
        if key in seen:
            continue
        seen.add(key)
        physical = _key(meta, use_catalog=False)
        renames[_semantic_key(meta)] = physical
        ref = (
            None,
            domain_to_sql_name(meta.domain_id),
            bare_field_name(meta.field_name, meta.domain_id),
        )
        if ref not in renames:
            renames[ref] = physical
    return renames


def lowered_to_physical(tree: exp.Expr, ctx: CompilationContext) -> exp.Expr:  # REQ-641, REQ-913
    """The statement ``tree`` with its semantic (domain.field_name) refs replaced by physical
    (schema.table) refs, in place; the statement returned is ``tree``. Its refs are normalized
    first -- the same order the ENGINE lowering uses: each unqualified ref is qualified, so the
    rename finds it by its schema-qualified name -- and the catalog a qualified ref carries is
    dropped after: on the DIRECT route a native driver addresses schema.table (REQ-641/REQ-863)."""
    tree = normalized_tables(tree, ctx)
    rename_tables(
        tree,
        _address_by(context_derived(ctx, "semantic_to_physical", _semantic_to_physical)),
        keep=frozenset(),
    )
    strip_catalog_tree(tree)
    refuse_ungoverned_reads(tree, ctx)
    return _physical_reads_marked(tree, ctx)


def _physical_reads_marked(tree: exp.Expr, ctx: CompilationContext) -> exp.Expr:  # REQ-913
    """``tree``, in physical table names, with the reads its context types by the model marked,
    in place: an epoch-stored temporal (REQ-1908), a subtyped column's operations and reads and an
    instant in JSON (REQ-2171), a natively nested column (REQ-1965)."""
    from provisa.compiler.json_instants import state_json_instants_tree
    from provisa.compiler.native_nested import mark_native_nested_reads_tree
    from provisa.compiler.native_subtype import (
        mark_subtype_comparisons_tree,
        mark_subtype_operations_tree,
        mark_subtype_reads_tree,
    )

    translate_epoch_temporal_columns_tree(tree, ctx.epoch_columns)
    mark_subtype_operations_tree(tree, ctx.subtype_columns)
    mark_subtype_comparisons_tree(tree, ctx.read_columns)
    mark_subtype_reads_tree(tree, ctx.read_columns)
    state_json_instants_tree(tree, ctx.instant_columns)
    mark_native_nested_reads_tree(tree, ctx.nested_columns)
    return tree


def _all_table_metas(ctx: CompilationContext) -> list[TableMeta]:
    """Return all TableMeta instances from ctx: root tables plus all join targets."""
    metas: list[TableMeta] = list(ctx.tables.values())
    for jm in ctx.joins.values():
        metas.append(jm.target)
    return metas


def lowered_to_catalog_physical(  # REQ-641, REQ-913
    tree: exp.Expr, ctx: CompilationContext
) -> exp.Expr:
    """A governed semantic statement lowered to catalog-physical, in place, the one way every
    surface lowers one; the statement returned is ``tree``. Its table refs are normalized first --
    an unaliased ref pinned to its own name as an alias, which the statement's column qualifiers
    bind to (:func:`normalized_tables`) -- then renamed to their physical names. Lowered without
    the first step, a ref the statement reads unaliased (a Cypher node's star projection,
    ``SELECT "pets"."id" ... FROM "pet_store"."pets"``) was renamed under its qualifiers, which then
    named a table the statement no longer had."""
    return renamed_to_catalog_physical(normalized_tables(tree, ctx), ctx)


def renamed_to_catalog_physical(  # REQ-641, REQ-913
    tree: exp.Expr, ctx: CompilationContext
) -> exp.Expr:
    """The statement ``tree`` with its semantic and physical table refs replaced by
    catalog-qualified physical refs, in place; the statement returned is ``tree``.

    Handles both semantic refs (domain.field_name, produced by make_semantic_sql for root
    tables) and physical refs without catalog (schema.table, left by make_semantic_sql for
    join targets that are not in ctx.tables). Distinct from :func:`lowered_to_physical`,
    which only rewrites semantic → uncatalogued schema.table.
    """
    rename_tables(
        tree,
        _address_by(
            context_derived(ctx, "semantic_to_catalog_physical", _semantic_to_catalog_physical)
        ),
        keep=frozenset(),
    )
    refuse_ungoverned_reads(tree, ctx)
    return _physical_reads_marked(tree, ctx)


def _semantic_to_catalog_physical(ctx: CompilationContext) -> TableRenames:
    """The renames :func:`renamed_to_catalog_physical` applies."""
    from provisa.compiler.naming import source_to_catalog

    renames: TableRenames = {}
    seen: set[tuple[str, str, str]] = set()
    for meta in _all_table_metas(ctx):
        key = (meta.catalog_name, meta.schema_name, meta.table_name)
        if key in seen:
            continue
        seen.add(key)
        physical_with_catalog = _key(meta, use_catalog=True)
        renames[_semantic_key(meta)] = physical_with_catalog
        # Also rename bare physical refs (e.g. "signals"."queries") that make_semantic_sql
        # did not convert because join targets are not in ctx.tables.
        renames.setdefault(_key(meta, use_catalog=False), physical_with_catalog)
        # Hand-authored SQL (a view_sql / MV body in config) addresses a source by its BASE
        # catalog name — the org-prefixed name is a runtime fact of REQ-1266, not something an
        # author writes.
        renames.setdefault(
            (source_to_catalog(meta.source_id), meta.schema_name, meta.table_name),
            physical_with_catalog,
        )
    return renames


def catalogs_qualified(tree: exp.Expr, ctx: CompilationContext) -> exp.Expr:  # REQ-641, REQ-913
    """The statement ``tree`` with a catalog prefix added to its physical table refs, in place:
    "schema"."table" → "catalog"."schema"."table"; the statement returned is ``tree``."""
    renames: TableRenames = {}
    seen: set[tuple[str, str]] = set()
    for meta in _all_table_metas(ctx):
        key = (meta.schema_name, meta.table_name)
        if key in seen:
            continue
        seen.add(key)
        renames[_key(meta, use_catalog=False)] = _key(meta, use_catalog=True)
    rename_tables(tree, _address_by(renames), keep=frozenset())
    return tree


def strip_catalog_tree(tree: exp.Expr) -> exp.Expr:  # REQ-863, REQ-913
    """``tree`` with the catalog segment dropped from every table ref, in place:
    "cat"."schema"."table" → "schema"."table"; the statement returned is ``tree``.

    Used to lower a post-governance-optimized catalog-physical query onto the DIRECT route, where
    a native driver addresses schema.table (no catalog). VALUES-CTE relations left by inlining
    carry no catalog and are untouched."""
    for tbl in tree.find_all(exp.Table):
        if tbl.args.get("catalog") is not None:
            tbl.set("catalog", None)
    return tree


def write_target_unaliased(tree: exp.Expr) -> exp.Expr:  # REQ-910, REQ-913
    """``tree`` with its write target's self-alias dropped, in place: ``INSERT INTO "c"."s"."t" AS
    "t" (...)`` -> ``INSERT INTO "c"."s"."t" (...)``.

    PostgreSQL takes a target alias, so the DIRECT route keeps it. An engine's write grammar
    (Trino's INSERT) has none, and a statement routed to the engine is refused as a syntax error
    with it. Dropping an alias equal to the table name leaves every reference valid, since a
    column qualified by the table name still names the target. A read is returned unchanged."""
    if not isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
        return tree
    target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
    if not isinstance(target, exp.Table) or target.alias != target.name:
        return tree
    alias = target.args["alias"]
    # PostgreSQL's ``t AS t (a, b)`` parses as an alias that carries the column list; the list is
    # the INSERT's own, so it stays on the target.
    columns = list(alias.args.get("columns") or [])
    target.set("alias", None)
    if isinstance(tree, exp.Update):
        # Trino/Athena's UPDATE binds a column by its bare name; the self-alias qualifier goes too.
        # A column inside a nested SELECT keeps its qualifier: it belongs to that query's scope.
        for col in list(tree.find_all(exp.Column)):
            if col.table == target.name and col.find_ancestor(exp.Select) is None:
                col.set("table", None)
    if columns and isinstance(tree, exp.Insert) and not isinstance(tree.this, exp.Schema):
        tree.set("this", exp.Schema(this=target, expressions=columns))
    return tree


def catalog_folded_into_schema(tree: exp.Expr) -> exp.Expr:  # REQ-1730, REQ-913
    """Merge the catalog segment into the schema name: "cat"."schema"."table" -> "cat_schema".
    "table" — for an engine whose SQL dialect cannot express a catalog-qualified reference at all
    (verified live: real PostgreSQL has no cross-database queries, so ``pg`` declares
    ``catalog_qualified=False``, FederationEngine's own doc has the reproduction) but where the
    catalog still carries REAL per-source disambiguating information a plain drop
    (``strip_catalog_tree``) would lose — two different sources whose registered tables happen to share
    a native ``schema_name`` (e.g. two elasticsearch-type sources both reporting "default") would
    otherwise collide once the catalog segment vanished. ``strip_catalog_tree`` stays safe for its own
    callers (the DIRECT route's single live-attached source, where the catalog is genuinely
    redundant, not disambiguating); this is for the ENGINE route on a catalog-INCAPABLE engine,
    where the information must be preserved, just relocated to the one addressable dimension left.
    A table ref with no catalog (already source-less, e.g. a VALUES-CTE relation) is untouched.
    Changes the statement ``tree`` in place; the statement returned is ``tree``
    (:func:`provisa.compiler.naming.fold_catalogs`, the one fold)."""
    from provisa.compiler.naming import fold_catalogs

    return fold_catalogs(tree)


# Source types with no real schema namespace: the DIRECT connection is already scoped to one
# specific physical file/database, so a schema qualifier is purely Provisa's own catalog
# convention and has nothing to resolve against on the wire (REQ-1361).
FLAT_NAMESPACE_SOURCES: frozenset[str] = frozenset({"sqlite"})
_SQLITE_MAIN = "main"

# REQ-1671: source types with no SQLGlot dialect of their own (their statements are written as
# PostgreSQL) whose database folds an unquoted name to UPPER CASE. A statement's own unquoted
# column reference reads the governed relation's quoted lowercase output, so every identifier is
# sent quoted: unquoted, SAP HANA reads ``id`` as ``ID`` ("invalid column name: ID").
UPPER_FOLDING_SOURCES: frozenset[str] = frozenset({"saphana"})


def strip_schema_tree(tree: exp.Expr) -> exp.Expr:  # REQ-1361, REQ-913
    """Drop the schema segment from every table ref of the statement ``tree``, in place:
    "schema"."table" → "table"; the statement returned is ``tree``.

    Structural, mirroring strip_catalog_tree: used to lower a DIRECT-routed mutation/query onto a
    FLAT_NAMESPACE_SOURCES driver (sqlite via the generic SQLAlchemy fallback), whose connection
    is already scoped to the one physical file -- the schema segment is unresolvable there.

    A table whose bare name is also a CTE's of the statement is put in ``main``, SQLite's own name
    for that file: bare, SQLite reads the CTE for it, so what the caller names a CTE would stand in
    for the table a row rule reads. SQLite compares names without regard to case, quoted or not."""
    ctes = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    for tbl in tree.find_all(exp.Table):
        if tbl.args.get("db") is not None:
            taken = tbl.name.lower() in ctes
            tbl.set("db", exp.to_identifier(_SQLITE_MAIN) if taken else None)
    return tree


# --- Literal predicate propagation across equi-joins (REQ-1880) ---


def _is_literal(node: exp.Expr | None, allow_params: bool = False) -> bool:
    """A true constant: a literal, or a negated literal (``-1``) -- never a function/subquery/column.
    With ``allow_params``, a numbered bind parameter (``$1``) too: it is one fixed value for the
    whole execution, so copying it is as safe as copying a literal -- but only on an engine that
    binds parameters BY NUMBER, where a reused ``$1`` still means the same value (a positional
    ``?`` binder would shift every later parameter). The postgres reader parses ``$1`` as a
    Parameter, the duckdb reader as a numbered Placeholder (REQ-899 reads DuckDB SQL); a bare
    ``?`` Placeholder has no number and is never a literal."""
    if allow_params and isinstance(node, exp.Parameter):
        return True
    if allow_params and isinstance(node, exp.Placeholder) and str(node.this or "").isdigit():
        return True
    return isinstance(node, exp.Literal) or (
        isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal)
    )


def _split_and(node: exp.Expr) -> list[exp.Expr]:
    """Top-level AND conjuncts only -- a predicate reached only via an OR is never returned, since
    an OR does not guarantee the predicate holds for every row a propagated copy would rely on."""
    if isinstance(node, exp.Paren):
        return _split_and(node.this)
    if isinstance(node, exp.And):
        return _split_and(node.left) + _split_and(node.right)
    return [node]


def _literal_predicate_target(node: exp.Expr, allow_params: bool = False) -> tuple[str, str] | None:
    """(alias, column) for a WHERE conjunct of the form ``alias.col <op> <literal(s)>`` for
    ``=``/``IN``/``BETWEEN``/``<``/``<=``/``>``/``>=`` -- ``None`` for anything else (a function
    call, a subquery, a second column, an unqualified column). Never guessed: a shape this doesn't
    recognize is simply not propagated, same posture as ``query_residency._join_key_column``. A
    range comparison is as safe to carry across an equality as ``=`` is: ``a = b`` and ``a >= 1``
    imply ``b >= 1`` (the GraphQL compiler emits a range as separate ``>=``/``<=`` conjuncts)."""
    if isinstance(node, (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        left, right = node.left, node.right
        if isinstance(left, exp.Column) and left.table and _is_literal(right, allow_params):
            return left.table, left.name
        if isinstance(right, exp.Column) and right.table and _is_literal(left, allow_params):
            return right.table, right.name
        return None
    if isinstance(node, exp.In):
        col = node.this
        if not (isinstance(col, exp.Column) and col.table):
            return None
        if node.args.get("query") is not None:  # IN (SELECT ...) is not a literal set
            return None
        exprs = node.args.get("expressions") or []
        if not exprs or not all(_is_literal(e, allow_params) for e in exprs):
            return None
        return col.table, col.name
    if isinstance(node, exp.Between):
        col = node.this
        if not (isinstance(col, exp.Column) and col.table):
            return None
        if _is_literal(node.args.get("low"), allow_params) and _is_literal(
            node.args.get("high"), allow_params
        ):
            return col.table, col.name
        return None
    return None


def _equi_join_columns(join: exp.Join) -> tuple[tuple[str, str], tuple[str, str]] | None:
    """The two ``alias.column`` sides of a genuine INNER equi-join's ON clause, or ``None`` for
    anything else -- a LEFT/RIGHT/FULL OUTER join (``join.side`` set) is excluded categorically:
    that join kind preserves a row from the non-matching side with the far column NULL-extended, so
    pinning the same literal onto the far column would filter those preserved rows out and change
    the result set. An INNER join already drops any row where the two join columns don't match
    (including NULL-vs-NULL, standard SQL join semantics), so propagating changes zero result rows.
    A CROSS/USING/composite-ON/non-equality join is also excluded -- not guessed."""
    if join.side:
        return None
    kind = (join.kind or "").upper()
    if kind not in ("", "INNER"):
        return None
    on = join.args.get("on")
    if not isinstance(on, exp.EQ):
        return None
    left, right = on.left, on.right
    if not (
        isinstance(left, exp.Column)
        and isinstance(right, exp.Column)
        and left.table
        and right.table
    ):
        return None
    return (left.table, left.name), (right.table, right.name)


def _collect_table_aliases(select: exp.Select) -> dict[str, tuple[str, str]]:
    """alias (lowercased) -> (schema, table) lowercased, for this SELECT's own FROM + JOIN tables
    only -- never descends into a nested subquery's own FROM/JOIN (each is its own scope, visited
    separately by the caller's own ``find_all(exp.Select)``)."""
    aliases: dict[str, tuple[str, str]] = {}
    from_ = select.args.get("from_") or select.args.get("from")
    tables: list[exp.Table] = []
    if from_ is not None and isinstance(from_.this, exp.Table):
        tables.append(from_.this)
    for j in select.args.get("joins") or []:
        if isinstance(j.this, exp.Table):
            tables.append(j.this)
    for tbl in tables:
        if tbl.db:
            aliases[tbl.alias_or_name.lower()] = (tbl.db.lower(), tbl.name.lower())
    return aliases


@dataclass(frozen=True)
class _Read:
    """A FROM or JOIN item of one SELECT, read as the registered table it reads: ``table`` is its
    lowercased (schema, table), ``through`` the governed relation it stands as (REQ-039), None
    when it is the table itself."""

    table: tuple[str, str]
    through: ReadThrough | None = None

    def column(self, name: str) -> str | None:
        """The table's column, lowercased, the item exposes as ``name`` unchanged. None when a
        governed relation exposes no such column, or exposes it masked or computed: a predicate
        on that value is not one on the table's column."""
        if self.through is None:
            return name.lower()
        physical = self.through.column(name)
        return None if physical is None else physical.lower()


def _read_aliases(select: exp.Select) -> dict[str, _Read]:
    """alias (lowercased) -> the table it reads, for this SELECT's own FROM + JOIN items only --
    never descends into a nested subquery's own FROM/JOIN (each is its own scope, visited
    separately by the caller's own ``find_all(exp.Select)``). Stage 2 puts the role's governed
    relation in the place of every registered table (REQ-039): such an item is read as its
    table, under the relation's alias."""
    aliases: dict[str, _Read] = {}
    from_ = select.args.get("from_") or select.args.get("from")
    items: list[exp.Expr] = [from_.this] if from_ is not None else []
    items += [j.this for j in select.args.get("joins") or []]
    for item in items:
        through = read_through(item)
        tbl = item if through is None else through.table
        if isinstance(tbl, exp.Table) and tbl.db:
            aliases[item.alias_or_name.lower()] = _Read((tbl.db.lower(), tbl.name.lower()), through)
    return aliases


def propagate_literal_join_predicates(  # REQ-1880, REQ-913
    tree: exp.Expr,
    eligible_targets: set[tuple[str, str]],
    column_types: dict[tuple[str, str, str], str] | None = None,
    *,
    allow_params: bool = False,
) -> bool:
    """Propagate a literal WHERE predicate across an INNER equi-join onto the far table's own join
    column, so a connector whose pushdown is limited to literal predicates (no join-pushdown --
    e.g. ``PgWrappersMongoDbConnector``, ``predicate_pushdown=True, join_pushdown=False``,
    connector_duckdb.py) gets a chance to push the copy down too (REQ-1880, originating context
    REQ-1871: live-verified, a join-derived predicate never reaches that connector's FDW quals,
    while a literal one directly on its own table does).

    ``eligible_targets`` is the set of lowercased ``(schema, table)`` pairs allowed to receive a
    propagated predicate -- the caller computes this from each join target's OWN connector
    capability before calling in; this function never touches FederationEngine/Connector (leaf
    module rule, see module docstring). ``column_types`` is ``(schema, table, column) -> engine
    type`` for the driving and target sides of a candidate join column; a pair missing from it, or
    incompatible per ``_types_compatible``, is skipped -- conservative by design (a missed
    propagation is always safe; an incorrect one is not), not a swallowed error.

    Only ``=``/``IN (...)``/``BETWEEN`` conjuncts reached by splitting the WHERE clause on
    top-level AND are propagated (never one embedded in an OR, which doesn't hold for every row);
    only when the non-column side(s) are literal constants (a function call, a subquery, or another
    column is left alone). Only a genuine INNER (or unqualified, same thing) equi-join on exactly
    two plain columns is propagated across -- see ``_equi_join_columns`` for why LEFT/RIGHT/FULL
    OUTER must not be.

    A relationship field's grouped read (``sql_selection.grouped_read``), LEFT JOINed by key, takes
    the outer literal conjunct on its key too, see ``_propagate_into_reads``.

    Changes the statement ``tree`` in place; whether it changed.
    """
    if not eligible_targets:
        return False
    column_types = column_types or {}
    changed = False
    for select in tree.find_all(exp.Select):
        where = select.args.get("where")
        joins = select.args.get("joins") or []
        if where is None or not joins:
            continue
        alias_to_phys = _read_aliases(select)
        if not alias_to_phys:
            continue
        literal_preds: dict[tuple[str, str], list[exp.Expr]] = {}
        for conjunct in _split_and(where.this):
            target = _literal_predicate_target(conjunct, allow_params)
            if target is not None:
                key = (target[0].lower(), target[1].lower())
                literal_preds.setdefault(key, []).append(conjunct)
        if not literal_preds:
            continue
        new_preds: list[exp.Expr] = []
        for join in joins:
            kc = _equi_join_columns(join)
            if kc is None:
                continue
            (a_alias, a_col), (b_alias, b_col) = kc
            for (drv_alias, drv_col), (tgt_alias, tgt_col) in (
                ((a_alias, a_col), (b_alias, b_col)),
                ((b_alias, b_col), (a_alias, a_col)),
            ):
                preds = literal_preds.get((drv_alias.lower(), drv_col.lower()))
                if not preds:
                    continue
                tgt = alias_to_phys.get(tgt_alias.lower())
                drv = alias_to_phys.get(drv_alias.lower())
                if tgt is None or drv is None or tgt.table not in eligible_targets:
                    continue
                drv_physical, tgt_physical = drv.column(drv_col), tgt.column(tgt_col)
                if drv_physical is None or tgt_physical is None:
                    continue
                drv_type = column_types.get((*drv.table, drv_physical))
                tgt_type = column_types.get((*tgt.table, tgt_physical))
                if (
                    drv_type is None
                    or tgt_type is None
                    or not _types_compatible(drv_type, tgt_type)
                ):
                    continue
                # The far side's own identifiers, quoting kept: its column need not share the
                # driving column's name.
                far = next(
                    c
                    for c in (join.args["on"].left, join.args["on"].right)
                    if c.table == tgt_alias and c.name == tgt_col
                )
                for pred in preds:
                    propagated = pred.copy()
                    for col in propagated.find_all(exp.Column):
                        if (
                            col.table.lower() == drv_alias.lower()
                            and col.name.lower() == drv_col.lower()
                        ):
                            col.set("table", far.args["table"].copy())
                            col.set("this", far.args["this"].copy())
                    new_preds.append(propagated)
        if new_preds:
            combined = where.this
            for pred in new_preds:
                combined = exp.and_(combined, pred, copy=False)
            where.set("this", combined)
            changed = True
    if _propagate_into_correlated_subqueries(tree, eligible_targets, column_types, allow_params):
        changed = True
    if _propagate_into_reads(tree, eligible_targets, column_types, allow_params):
        changed = True
    return changed


def _propagate_into_correlated_subqueries(
    tree: exp.Expr,
    eligible_targets: set[tuple[str, str]],
    column_types: dict[tuple[str, str, str], str],
    allow_params: bool,
) -> bool:
    """REQ-1880 (amended): the same literal propagation into a CORRELATED scalar subquery in a
    SELECT list -- the shape a GraphQL nested relationship compiles to (``(SELECT ... FROM docs t2
    WHERE t2.order_id = t0.order_id)``), which has no JOIN for the join rule above to see.

    Safe for the same reason as the join rule: a select-list subquery is evaluated only for outer
    rows that already passed the outer WHERE, so an outer literal conjunct on ``t0.k`` plus a
    top-level inner ``t2.k = t0.k`` conjunct pins ``t2.k`` to the same literal set for every
    evaluation -- adding it to the subquery's own WHERE changes zero results. Only top-level AND
    conjuncts on both sides, only plain ``alias.col = alias.col`` correlation, only a subquery
    whose FROM names an eligible target (a connector that pushes literal predicates but not join/
    parameterized paths), only type-compatible columns. Returns whether anything was added."""
    changed = False
    for outer in list(tree.find_all(exp.Select)):
        where = outer.args.get("where")
        if where is None:
            continue
        outer_aliases = _read_aliases(outer)
        if not outer_aliases:
            continue
        literal_preds: dict[tuple[str, str], list[exp.Expr]] = {}
        for conjunct in _split_and(where.this):
            target = _literal_predicate_target(conjunct, allow_params)
            if target is not None and target[0].lower() in outer_aliases:
                literal_preds.setdefault((target[0].lower(), target[1].lower()), []).append(
                    conjunct
                )
        if not literal_preds:
            continue
        for projection in outer.expressions:
            for sub in list(projection.find_all(exp.Select)):
                sub_where = sub.args.get("where")
                if sub_where is None:
                    continue
                sub_aliases = _read_aliases(sub)
                additions: list[exp.Expr] = []
                for conjunct in _split_and(sub_where.this):
                    if not isinstance(conjunct, exp.EQ):
                        continue
                    left, right = conjunct.left, conjunct.right
                    if not (
                        isinstance(left, exp.Column)
                        and isinstance(right, exp.Column)
                        and left.table
                        and right.table
                    ):
                        continue
                    for inner_col, outer_col in ((left, right), (right, left)):
                        inner_alias = inner_col.table.lower()
                        outer_alias = outer_col.table.lower()
                        if inner_alias not in sub_aliases or outer_alias in sub_aliases:
                            continue
                        if outer_alias not in outer_aliases:
                            continue
                        preds = literal_preds.get((outer_alias, outer_col.name.lower()))
                        if not preds:
                            continue
                        tgt, drv = sub_aliases[inner_alias], outer_aliases[outer_alias]
                        if tgt.table not in eligible_targets:
                            continue
                        drv_physical = drv.column(outer_col.name)
                        tgt_physical = tgt.column(inner_col.name)
                        if drv_physical is None or tgt_physical is None:
                            continue
                        drv_type = column_types.get((*drv.table, drv_physical))
                        tgt_type = column_types.get((*tgt.table, tgt_physical))
                        if (
                            drv_type is None
                            or tgt_type is None
                            or not _types_compatible(drv_type, tgt_type)
                        ):
                            continue
                        for pred in preds:
                            propagated = pred.copy()
                            for col in propagated.find_all(exp.Column):
                                if (
                                    col.table.lower() == outer_alias
                                    and col.name.lower() == outer_col.name.lower()
                                ):
                                    # Copy the inner column's own identifier nodes so its
                                    # quoting is preserved.
                                    col.set("table", inner_col.args["table"].copy())
                                    col.set("this", inner_col.args["this"].copy())
                            additions.append(propagated)
                if additions:
                    combined = sub_where.this
                    for pred in additions:
                        combined = exp.and_(combined, pred, copy=False)
                    sub_where.set("this", combined)
                    changed = True
    return changed


def read_keys(join: exp.Join) -> list[tuple[exp.Column, exp.Column]] | None:
    """(the read's key column, the outer column it equals) for each conjunct of a grouped read's
    LEFT JOIN (``sql_selection.grouped_read``: ``ON r._key0 = t0.k AND ...``); None for any other
    join."""
    from provisa.compiler.sql_selection import READ_KEY

    if join.side.upper() != "LEFT" or not isinstance(join.this, exp.Subquery):
        return None
    alias = join.this.alias.lower()
    on = join.args.get("on")
    if not alias or on is None:
        return None
    pairs = []
    for conjunct in _split_and(on):
        if not isinstance(conjunct, exp.EQ):
            return None
        sides = [
            c for c in (conjunct.left, conjunct.right) if isinstance(c, exp.Column) and c.table
        ]
        if len(sides) != 2:
            return None
        mine = [c for c in sides if c.table.lower() == alias and c.name.startswith(READ_KEY)]
        if len(mine) != 1:
            return None
        pairs.append((mine[0], next(c for c in sides if c is not mine[0])))
    return pairs


def keyed_select(read: exp.Select, key: str) -> tuple[exp.Select, exp.Expr] | None:
    """The SELECT of ``read`` (a grouped read) that names ``key`` of a column of its own rows,
    and that column: the read itself, or the numbered rows it reads (READ_ROWS)."""
    for select in read.find_all(exp.Select):
        for projection in select.expressions:
            if projection.alias == key and not (
                isinstance(projection.this, exp.Column) and projection.this.name == key
            ):
                return select, projection.this
    return None


def _rows_under(select: exp.Select, alias: str) -> exp.Select:
    """The SELECT that reads ``alias``'s table, from ``select`` down through each derived table
    of that alias that reads the one table under it (the list cap's numbering,
    ``SELECT *, ROW_NUMBER() ... FROM (...) AS t1``): a predicate there filters the table's rows."""
    while True:
        items = _from_items(select)
        item = next((i for i in items if i.alias_or_name.lower() == alias), None)
        if not isinstance(item, exp.Subquery) or not isinstance(item.this, exp.Select):
            return select
        inner = item.this
        if read_through(item) is not None or [
            i.alias_or_name.lower() for i in _from_items(inner)
        ] != [alias]:
            return select
        select = inner


def _from_items(select: exp.Select) -> list[exp.Expr]:
    from_ = select.args.get("from_") or select.args.get("from")
    items: list[exp.Expr] = [from_.this] if from_ is not None else []
    return items + [j.this for j in select.args.get("joins") or []]


def _propagate_into_reads(
    tree: exp.Expr,
    eligible_targets: set[tuple[str, str]],
    column_types: dict[tuple[str, str, str], str],
    allow_params: bool,
) -> bool:
    """REQ-1880 (amended, #362): the literal propagation into a relationship field's grouped read
    (``sql_selection.grouped_read``), the form every nested relationship compiles to: a derived table
    of the target's rows keyed by the join column, LEFT JOINed on ``r._key0 = t0.k``.

    Safe for the same reason as the join rule: only outer rows that pass the outer WHERE are
    joined, so an outer literal conjunct on ``t0.k`` holds of every read row a row joins; the rows
    it drops are whole keys (the read numbers and groups by its key), none of which an outer row
    joins. The copy goes on the read's own rows, before they are grouped or numbered, so a
    connector that pushes literal predicates reads only those keys. Only top-level AND conjuncts,
    only a key that is a plain column of an eligible target, only type-compatible columns.
    Returns whether anything was added."""
    changed = False
    for outer in list(tree.find_all(exp.Select)):
        where = outer.args.get("where")
        if where is None:
            continue
        outer_aliases = _read_aliases(outer)
        literal_preds: dict[tuple[str, str], list[exp.Expr]] = {}
        for conjunct in _split_and(where.this):
            target = _literal_predicate_target(conjunct, allow_params)
            if target is not None and target[0].lower() in outer_aliases:
                key = (target[0].lower(), target[1].lower())
                literal_preds.setdefault(key, []).append(conjunct)
        if not literal_preds:
            continue
        for join in outer.args.get("joins") or []:
            pairs = read_keys(join)
            read = join.this.this if pairs is not None else None
            if pairs is None or not isinstance(read, exp.Select):
                continue
            for read_key, outer_col in pairs:
                outer_alias = outer_col.table.lower()
                preds = literal_preds.get((outer_alias, outer_col.name.lower()))
                if not preds:
                    continue
                keyed = keyed_select(read, read_key.name)
                if keyed is None:
                    continue
                rows, inner_col = keyed
                if not (isinstance(inner_col, exp.Column) and inner_col.table):
                    continue
                rows = _rows_under(rows, inner_col.table.lower())
                tgt = _read_aliases(rows).get(inner_col.table.lower())
                drv = outer_aliases[outer_alias]
                if tgt is None or tgt.table not in eligible_targets:
                    continue
                drv_physical, tgt_physical = drv.column(outer_col.name), tgt.column(inner_col.name)
                if drv_physical is None or tgt_physical is None:
                    continue
                drv_type = column_types.get((*drv.table, drv_physical))
                tgt_type = column_types.get((*tgt.table, tgt_physical))
                if (
                    drv_type is None
                    or tgt_type is None
                    or not _types_compatible(drv_type, tgt_type)
                ):
                    continue
                for pred in preds:
                    propagated = pred.copy()
                    for col in propagated.find_all(exp.Column):
                        if (
                            col.table.lower() == outer_alias
                            and col.name.lower() == outer_col.name.lower()
                        ):
                            col.set("table", inner_col.args["table"].copy())
                            col.set("this", inner_col.args["this"].copy())
                    rows.where(propagated, copy=False)
                changed = True
    return changed


# --- ClickHouse LowCardinality(String) decode wrapping (REQ-1881) ---


def is_clickhouse_lowcardinality_string(data_type: str | None) -> bool:
    """True for ClickHouse's ``LowCardinality(String)`` or ``LowCardinality(Nullable(String))``
    (REQ-1881) -- Trino's ClickHouse JDBC connector/driver reports these columns as raw
    dictionary-encoded VARBINARY bytes with zero type-mapping for the LowCardinality wrapper
    (verified live by inspecting the connector's own bytecode: zero "LowCardinality" references);
    ``CAST(col AS varchar)`` does not work either (Trino: "Cannot cast varbinary to varchar" --
    the two types aren't cast-compatible). The only verified decode is ``from_utf8(col)``.

    Whitespace/case-insensitive (ClickHouse's ``system.columns.type`` renders the wrapper text
    verbatim, but exact casing/spacing isn't a documented contract). Anything else --
    ``LowCardinality(UInt64)``, plain ``String``, a bare ``LowCardinality`` with no inner type,
    ``None``/empty -- is not this bug and returns False. Never guessed True: a missed wrap
    surfaces as visible, debuggable garbage bytes; a wrong wrap on an unaffected column risks an
    error or silently corrupting correct data, the worse failure mode.
    """
    if not data_type:
        return False
    normalized = _re.sub(r"\s+", "", data_type.lower())
    return normalized in ("lowcardinality(string)", "lowcardinality(nullable(string))")


def wrap_lowcardinality_columns(  # REQ-1881, REQ-913
    tree: exp.Expr,
    affected_columns: dict[tuple[str, str], set[str]],
) -> bool:
    """Wrap every read-context reference to a ClickHouse ``LowCardinality(String)``-family column
    in ``from_utf8(...)`` (REQ-1881), so a query reading such a column through Trino's ClickHouse
    catalog gets decoded text back instead of raw dictionary-encoded bytes -- see
    ``is_clickhouse_lowcardinality_string`` for why. ``affected_columns`` is lowercased
    ``(schema, table) -> {column_name, ...}``; the caller computes this from each referenced
    table's OWN registered source (Trino target + clickhouse-type source, REQ-1881 gating) and
    each column's ``data_type`` before calling in -- this function never touches
    FederationEngine/Connector/Column (leaf module rule, see module docstring).

    Every ``exp.Column`` reference is resolved to its nearest enclosing ``SELECT`` (so a nested
    subquery's own table aliases are never confused with an outer query's), covering the SELECT
    list, WHERE/HAVING comparisons, ORDER BY, GROUP BY, and function arguments alike -- anywhere a
    column appears as a VALUE expression. A column reference with no table qualifier (e.g. an
    output-alias reference in ORDER BY) is left alone: it cannot be resolved to a physical table,
    so wrapping it would be a guess, not a decision this function is allowed to make.

    Idempotent: a reference already wrapped in ``from_utf8(...)`` -- by this pass on a prior run,
    or already written that way in the caller's own SQL -- is left alone, never double-wrapped.

    Changes the statement ``tree`` in place; whether it changed.
    """
    if not affected_columns:
        return False
    changed = False
    alias_cache: dict[int, dict[str, tuple[str, str]]] = {}
    for col in list(tree.find_all(exp.Column)):
        if not col.table:
            continue
        select = col.find_ancestor(exp.Select)
        if select is None:
            continue
        cache_key = id(select)
        alias_to_phys = alias_cache.get(cache_key)
        if alias_to_phys is None:
            alias_to_phys = _collect_table_aliases(select)
            alias_cache[cache_key] = alias_to_phys
        phys = alias_to_phys.get(col.table.lower())
        if phys is None:
            continue
        cols_for_table = affected_columns.get(phys)
        if not cols_for_table or col.name.lower() not in cols_for_table:
            continue
        parent = col.parent
        if (
            isinstance(parent, exp.Anonymous)
            and isinstance(parent.this, str)
            and parent.this.lower() == "from_utf8"
            and len(parent.expressions) == 1
        ):
            continue  # already wrapped -- idempotency
        col.replace(exp.Anonymous(this="from_utf8", expressions=[col.copy()]))
        changed = True
    return changed


# --- Document paths on Trino's MongoDB catalog (REQ-039) ---

# (catalog, schema, table) lowercased -> {column lowercased: its registered path in the document}
DocumentPaths = dict[tuple[str, str, str], dict[str, str]]


def _scope_physical_tables(select: exp.Select) -> dict[str, tuple[str, str, str]]:
    """alias (lowercased) -> (catalog, schema, table) lowercased, for this SELECT's own FROM and
    JOIN tables only (each nested SELECT is its own scope)."""
    from_ = select.args.get("from_")
    items = [from_.this] if from_ is not None else []
    items += [j.this for j in select.args.get("joins") or []]
    return {
        t.alias_or_name.lower(): (t.catalog.lower(), t.db.lower(), t.name.lower())
        for t in items
        if isinstance(t, exp.Table) and t.db
    }


def _scope_relation_names(select: exp.Select) -> frozenset[str]:
    """Each name (lowercased) a relation of this SELECT's own FROM and JOIN goes by, of any kind."""
    from_ = select.args.get("from_")
    items = [from_.this] if from_ is not None else []
    items += [j.this for j in select.args.get("joins") or []]
    return frozenset(item.alias_or_name.lower() for item in items if item.alias_or_name)


def _qualifier_scope(col: exp.Column, select: exp.Select) -> exp.Select:
    """The SELECT whose own relation ``col``'s qualifier names: ``select``, the nearest, or the
    nearest enclosing one where a subquery reads the row correlated (a row rule's EXISTS, REQ-039)
    and no nearer relation goes by that name; ``select`` where none does."""
    name = col.table.lower()
    scope: exp.Select | None = select
    while scope is not None:
        if name in _scope_relation_names(scope):
            return scope
        scope = scope.parent.find_ancestor(exp.Select) if scope.parent is not None else None
    return select


def _document_path(qualifier: str, path: str) -> exp.Expr:
    """The value at ``path`` (``field.key...``) of the document read under ``qualifier``: its
    top-level field, then each key's field of the ROW it holds."""
    first, *keys = path.split(".")
    value: exp.Expr = exp.column(first, table=qualifier, quoted=True)
    for key in keys:
        value = exp.Dot(this=value, expression=exp.to_identifier(key, quoted=True))
    return value


def read_document_paths(tree: exp.Expr, paths: DocumentPaths) -> bool:  # REQ-039, REQ-913
    """The statement ``tree``, in place, with each read of a column registered at a path in its MongoDB document read as
    that path, off a table Trino reads live through its MongoDB catalog.

    Every other engine's relation of a MongoDB table exposes such a column under its own name
    (DuckDB's attach names each nested field's column apart, #266; a replica lands it by name), so
    the governed statement reads it by name (stage2). Trino's MongoDB connector reads the document
    as it is, a nested document as a ROW column: ``customer_tier`` at ``customer_profile.tier`` is
    ``"d"."customer_profile"."tier"`` there. ``paths`` holds, per such table, each path column;
    the caller computes it from each referenced table's registered source (a MongoDB source read
    live on Trino) and columns. A column read off a derived table is left as it is: only a read off
    the table itself is the document's. In a select list the value keeps the column's name.
    Whether it changed."""
    if not paths:
        return False
    changed = False
    scopes: dict[int, dict[str, tuple[str, str, str]]] = {}
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star):
            continue
        select = col.find_ancestor(exp.Select)
        if select is None:
            continue
        if col.table:
            # A row's column read correlated inside a subquery is the row's document too.
            owner = _qualifier_scope(col, select)
            physical = scopes.setdefault(id(owner), _scope_physical_tables(owner)).get(
                col.table.lower()
            )
            qualifier = col.table
        else:
            tables = scopes.setdefault(id(select), _scope_physical_tables(select))
            if len(tables) != 1:
                continue
            ((qualifier, physical),) = tables.items()
        path = (paths.get(physical) or {}).get(col.name.lower()) if physical else None
        if path is None:
            continue
        value = _document_path(qualifier, path)
        if col.parent is select and col.arg_key == "expressions":
            value = exp.alias_(value, col.name, quoted=True)
        col.replace(value)
        changed = True
    return changed


# --- Epoch-stored temporal columns (REQ-1908) ---

_EPOCH_SCALE = {"s": None, "ms": exp.UnixToTime.MILLIS, "us": exp.UnixToTime.MICROS}
_EPOCH_POWER = {"s": 0, "ms": 3, "us": 6}
_EPOCH_ORIGIN = datetime(1970, 1, 1, tzinfo=timezone.utc)
_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)

# (schema, table) lowercased -> {column lowercased: (unit, registered data_type)}
EpochColumns = dict[tuple[str, str], dict[str, tuple[str, str]]]


def iso_to_epoch(text: str, unit: str) -> int:
    """An ISO 8601 date/time as an exact epoch count in ``unit``. Epoch storage is a UTC instant by
    definition, so text without an offset is read as UTC — the same zone a read renders it in. A
    value finer than the unit is refused, never truncated: truncating would silently move a bound."""
    # The GraphQL filter compiler (sql_where._timestamp_literal_or_param) renders an ISO operand as
    # TIMESTAMP '<date> <time> UTC' / '<date> <time> +05:30' — its zone after a space.
    canonical = _re.sub(r"\s+UTC$", "+00:00", text.strip())
    canonical = _re.sub(r"\s+([+-]\d{2}:?\d{2})$", r"\1", canonical)
    try:
        moment = datetime.fromisoformat(canonical)
    except ValueError as exc:
        raise ValueError(f"{text!r} is not an ISO 8601 date/time") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    count, rest = divmod(moment - _EPOCH_ORIGIN, EPOCH_UNITS[unit])
    if rest:
        raise ValueError(f"{text!r} is finer than the column's epoch unit {unit!r}")
    return count


def _epoch_read(col: exp.Expr, unit: str, data_type: str) -> exp.Expr:
    """The stored number as the registered temporal type."""
    scale = _EPOCH_SCALE[unit]
    instant = (
        exp.UnixToTime(this=col, scale=scale) if scale is not None else exp.UnixToTime(this=col)
    )
    kind = data_type.lower()
    if kind in ("timestamptz", "timestamp with time zone"):
        return instant
    utc = exp.AtTimeZone(this=instant, zone=exp.Literal.string("UTC"))
    if kind == "date":
        return exp.Cast(this=utc, to=exp.DataType.build("DATE"))
    return utc


def _epoch_operand(value: exp.Expr, unit: str) -> exp.Expr | None:
    """A value compared with (or written to) the stored number, as that number: a string literal
    becomes its exact epoch count now; a written parameter (or any temporal expression) is
    converted in SQL. None when the value is already a number — including one this pass produced."""
    if isinstance(value, exp.Literal):
        return exp.Literal.number(iso_to_epoch(value.this, unit)) if value.is_string else None
    if isinstance(value, exp.Null) or _is_epoch_operand(value):
        return None
    # Built as EXTRACT(EPOCH ...) — the form its rendered SQL parses back to, so a second pass
    # recognizes it. Only writes reach here, and a write always routes DIRECT to the source.
    seconds = exp.Extract(
        this=exp.var("EPOCH"),
        expression=exp.Cast(this=value.copy(), to=exp.DataType.build("TIMESTAMPTZ")),
    )
    power = _EPOCH_POWER[unit]
    if power == 0:
        return seconds
    return exp.Mul(this=seconds, expression=exp.Literal.number(10**power))


def _temporal_type(data_type: str) -> str:
    kind = data_type.lower()
    if kind in ("timestamptz", "timestamp with time zone"):
        return "TIMESTAMPTZ"
    return "DATE" if kind == "date" else "TIMESTAMP"


def _comparison_operands(col: exp.Column, parent: exp.Expr | None) -> list[exp.Expr] | None:
    """The value operands ``col`` is compared with, when ``parent`` is a comparison, ``IN`` or
    ``BETWEEN`` whose other side(s) are all literals or bound values; None otherwise (the column
    is then read as the temporal)."""
    if isinstance(parent, _COMPARISONS):
        operands = [parent.expression if col.arg_key == "this" else parent.this]
    elif isinstance(parent, exp.In) and col.arg_key == "this" and not parent.args.get("query"):
        operands = list(parent.expressions)
    elif isinstance(parent, exp.Between) and col.arg_key == "this":
        operands = [parent.args["low"], parent.args["high"]]
    else:
        return None
    # A cast of a literal or bound value (the GraphQL filter emits CAST('<iso>' AS TIMESTAMP)) is
    # that value: the cast is dropped here and the value converted like a bare one.
    operands = [_uncast_value(o) for o in operands]
    bound = (exp.Literal, exp.Parameter, exp.Placeholder)
    return operands if operands and all(isinstance(o, bound) for o in operands) else None


def _uncast_value(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.Cast) and isinstance(
        node.this, (exp.Literal, exp.Parameter, exp.Placeholder)
    ):
        inner = node.this.copy()
        node.replace(inner)
        return inner
    return node


def _is_epoch_operand(node: exp.Expr) -> bool:
    """True for a value ``_epoch_operand`` already converted in SQL (idempotency)."""
    if isinstance(node, exp.Mul):
        node = node.this
    return isinstance(node, exp.Extract) and node.name.lower() == "epoch"


def _scope_tables(scope: exp.Expr) -> dict[str, tuple[str, str]]:
    if isinstance(scope, exp.Select):
        return _collect_table_aliases(scope)
    target = scope.this
    if isinstance(target, exp.Schema):
        target = target.this
    if isinstance(target, exp.Table) and target.db:
        return {target.alias_or_name.lower(): (target.db.lower(), target.name.lower())}
    return {}


def _resolve_epoch_column(
    col: exp.Column, tables: dict[str, tuple[str, str]], epoch_columns: EpochColumns
) -> tuple[str, str] | None:
    name = col.name.lower()
    if col.table:
        phys = tables.get(col.table.lower())
        return (epoch_columns.get(phys) or {}).get(name) if phys else None
    # Unqualified: SQL binds it to the one in-scope table that has it.
    owners = [
        epoch_columns[phys][name]
        for phys in set(tables.values())
        if name in epoch_columns.get(phys, {})
    ]
    return owners[0] if len(owners) == 1 else None


def _translate_writes(stmt: exp.Expr, epoch_columns: EpochColumns) -> None:
    """A written ISO 8601 value is stored as the column's epoch number."""
    tables = _scope_tables(stmt)
    if not tables:
        return
    cols = epoch_columns.get(next(iter(tables.values())), {})
    if isinstance(stmt, exp.Update):
        for assign in stmt.expressions:
            spec = cols.get(assign.this.name.lower()) if isinstance(assign, exp.EQ) else None
            if spec:
                converted = _epoch_operand(assign.expression, spec[0])
                if converted is not None:
                    assign.set("expression", converted)
        return
    schema = stmt.this
    values = stmt.expression
    if not isinstance(schema, exp.Schema) or not isinstance(values, exp.Values):
        return
    positions = {
        i: cols[ident.name.lower()]
        for i, ident in enumerate(schema.expressions)
        if ident.name.lower() in cols
    }
    for row in values.expressions:
        for i, spec in positions.items():
            converted = _epoch_operand(row.expressions[i], spec[0])
            if converted is not None:
                row.expressions[i].replace(converted)


def translate_epoch_temporal_columns_tree(  # REQ-913, REQ-1908
    tree: exp.Expr, epoch_columns: EpochColumns
) -> bool:
    """The statement ``tree``, in place, with every reference to an epoch-stored temporal column
    (REQ-1908) translated so the statement sees the registered temporal type — on every surface,
    since both physical rewrites call this.

    * A read yields the temporal (``TO_TIMESTAMP`` & co., transpiled per engine later), aliased to
      the column's own name in a select list so the output column keeps its name.
    * A comparison (``=``/``<>``/``<``/``<=``/``>``/``>=``, ``IN``, ``BETWEEN``) against ISO 8601
      text or a parameter converts the OPERAND to the epoch number and leaves the column bare, so a
      source index on the stored number still applies.
    * ``ORDER BY``/``GROUP BY``/``IS NULL`` keep the bare column: the translation is monotonic and
      one-to-one, so the result is the same without converting every row.
    * An ``INSERT``/``UPDATE`` stores an ISO 8601 value as its epoch number, and its ``RETURNING``
      reads the temporal back under the column's own name.

    Idempotent — every call site may see already-translated SQL. Whether the statement reads an
    epoch-stored table (and so was translated)."""
    if not epoch_columns or not any(
        (t.db.lower(), t.name.lower()) in epoch_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    for stmt in tree.find_all(exp.Update, exp.Insert):
        _translate_writes(stmt, epoch_columns)
    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star):
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete, exp.Insert)
        if scope is None:
            continue
        if isinstance(scope, exp.Insert) and col.find_ancestor(exp.Returning) is None:
            continue  # an INSERT's own target list / ON CONFLICT: written, not read
        if (
            isinstance(scope, exp.Update)
            and col.parent in scope.expressions
            and col.arg_key == "this"
        ):
            continue  # an assignment target, not a value
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        spec = _resolve_epoch_column(col, tables, epoch_columns)
        if spec is None:
            continue
        unit, data_type = spec
        parent = col.parent
        # Already read as the temporal — as built, or as its rendered SQL parses back.
        converted_read = col.find_ancestor(
            exp.UnixToTime, exp.Select, exp.Update, exp.Delete, exp.Insert
        )
        if isinstance(converted_read, exp.UnixToTime) or col.find_ancestor(exp.Order, exp.Group):
            continue
        if isinstance(parent, exp.Is):
            continue
        operands = _comparison_operands(col, parent)
        if operands is not None:
            if all(isinstance(o, exp.Literal) for o in operands):
                # ISO 8601 text becomes its exact epoch number at compile time; the column stays
                # bare, so a source index on the stored number applies. A number is left as is.
                for o in operands:
                    converted = _epoch_operand(o, unit)
                    if converted is not None:
                        o.replace(converted)
                continue
            # A bound value is typed as the registered temporal and compared with the column read
            # as that temporal. Converting the value to a number in SQL instead would not survive
            # the per-engine transpile (EXTRACT(EPOCH ...) drops the offset on Trino).
            temporal = _temporal_type(data_type)
            for o in operands:
                if isinstance(o, (exp.Parameter, exp.Placeholder)):
                    o.replace(exp.Cast(this=o.copy(), to=exp.DataType.build(temporal)))
        read = _epoch_read(col.copy(), unit, data_type)
        if isinstance(parent, (exp.Select, exp.Returning)):
            col.replace(exp.alias_(read, col.name))
        else:
            col.replace(read)
    return True


def _push_nf_into_select(select: "exp.Select") -> None:  # REQ-2267
    """Mutate *select* in place: copy each ``alias._nf_col = value`` from its outer WHERE into the
    matching aliased subquery's inner WHERE, so ClickHouse's PostgreSQL DATABASE engine forwards
    the condition to the sidecar on its COPY (see :func:`push_nf_into_subqueries`)."""
    import sqlglot.expressions as exp

    outer_where = select.args.get("where")
    if outer_where is None:
        return

    def _and_parts(
        node: exp.Expression,
    ) -> list[exp.Expression]:  # allow-complex: recursive AND-walk
        if isinstance(node, exp.And):
            left: exp.Expression = node.left  # type: ignore[assignment]
            right: exp.Expression = node.right  # type: ignore[assignment]
            return _and_parts(left) + _and_parts(right)
        return [node]

    def _alias_name(node: exp.Expression) -> str | None:
        alias = node.args.get("alias")
        if alias is None:
            return None
        name = alias.this
        return name.name if hasattr(name, "name") else str(name)

    subqueries: dict[str, exp.Subquery] = {}
    from_clause = select.args.get("from_")
    if from_clause is not None:
        sub = from_clause.this
        if isinstance(sub, exp.Subquery):
            name = _alias_name(sub)
            if name:
                subqueries[name] = sub
    joins = select.args.get("joins") or []
    for join in joins:
        sub = join.this
        if isinstance(sub, exp.Subquery):
            name = _alias_name(sub)
            if name:
                subqueries[name] = sub
    sole = next(iter(subqueries)) if not joins and len(subqueries) == 1 else None

    nf_conditions: dict[str, list[exp.EQ]] = {}  # alias -> conditions
    for cond in _and_parts(outer_where.this):
        if not isinstance(cond, exp.EQ):
            continue
        col = cond.left
        if not isinstance(col, exp.Column):
            continue
        col_name = col.name
        if not col_name.startswith("_nf_"):
            continue
        # Unqualified, the column is the one relation's: a SELECT reading a single governed
        # subquery (a GraphQL root read) names it bare.
        alias = col.table or sole
        if not alias:
            continue
        nf_conditions.setdefault(alias, []).append(cond)

    if not nf_conditions:
        return

    for alias, conds in nf_conditions.items():
        sub = subqueries.get(alias)
        if sub is None:
            continue
        inner_select = sub.this
        inner_where = inner_select.args.get("where")
        for cond in conds:
            bare_col = exp.Column(this=exp.Identifier(this=cond.left.name, quoted=True))
            pushed = exp.EQ(this=bare_col, expression=cond.right.copy())
            if inner_where is None:
                inner_select.set("where", exp.Where(this=pushed))
                inner_where = inner_select.args["where"]
            else:
                inner_where.set("this", exp.And(this=inner_where.this, expression=pushed))


def push_nf_into_subqueries(tree: exp.Expr) -> exp.Expr:  # REQ-2267, REQ-913
    """Copy outer ``alias._nf_col = value`` conditions into the governed inner subquery for each
    alias, so ClickHouse's PostgreSQL DATABASE engine forwards them to the sidecar on its COPY.

    ClickHouse materialises a governed subquery ``(SELECT … _nf_tag FROM sidecar_db.t) AS r``
    without the outer ``WHERE r._nf_tag = 'joined'`` condition, because the materialisation happens
    before the outer filter is applied.  The sidecar therefore receives no ``_nf_*`` constraint,
    calls the function with no arguments, and every row gets ``_nf_tag = NULL``; the outer filter
    then drops everything.  Pushing the condition into the inner SELECT's WHERE sends it on the
    PostgreSQL COPY that ClickHouse issues to the sidecar, so ``nf_given`` finds it and the
    function is called with the right argument.

    Handles three forms:

    * Flat SELECT — the outer WHERE contains the ``_nf_*`` conditions directly.
    * CTE-wrapped SELECT — the SQL is ``WITH __cte AS (SELECT … WHERE …) SELECT * FROM __cte``;
      the outer SELECT has no WHERE so the conditions are in each CTE body.
    * INSERT INTO FUNCTION wrapper (delivery) — the SELECT is the ``expression`` of an INSERT;
      the INSERT node has no WHERE of its own.

    Changes the statement ``tree`` in place; the statement returned is ``tree``."""
    # INSERT INTO FUNCTION (delivery wrapper): push into the inner SELECT.
    if isinstance(tree, exp.Insert):
        inner = tree.args.get("expression")
        if isinstance(inner, exp.Select):
            _push_nf_into_select(inner)
        return tree

    # CTE-wrapped: outer SELECT has no WHERE but each CTE body may.
    with_ = tree.args.get("with_")
    if with_ is not None and tree.args.get("where") is None:
        for cte in with_.expressions:
            if isinstance(cte.this, exp.Select):
                _push_nf_into_select(cte.this)
        return tree

    # Flat SELECT.
    if isinstance(tree, exp.Select):
        _push_nf_into_select(tree)
    return tree


# --- Main compilation ---
