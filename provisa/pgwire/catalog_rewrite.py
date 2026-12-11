# Copyright (c) 2026 Kenneth Stott
# Canary: 375261a6-e2fe-46f0-8d09-794f4f8f9c6f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB SQL rewriting for the pg_catalog proxy (REQ-127, REQ-532).

Rewrites intercepted information_schema / pg_catalog queries to run against the
in-memory DuckDB catalog tables. Extracted from catalog.py; leaf module.
"""

# complexity-gate: allow-cc=89 allow-ble=2 reason="_rewrite_for_duckdb relocated verbatim from catalog.py (REQ-127); the high CC is the single pg_catalog->DuckDB rewrite dispatch (incl. pg_is_in_recovery/txid_current), and the two broad excepts fail-open to the raw SQL so a catalog query never crashes the pgwire session"

from __future__ import annotations

import functools
import itertools
import re

from typing import cast

import sqlglot
import sqlglot.expressions as exp
from provisa.transpiler.node_names import pg_type_name

from provisa.core.pg_error import PostgresError
from provisa.pgwire.catalog_data import (
    _KNOWN_SETTINGS,
    _TABLE_MAP,
)
from provisa.pgcatalog_core.statements import CATALOG_NAMES as _CATALOG_TABLE_NAMES
from provisa.pgcatalog_core.statements import CATALOG_SCHEMAS as _INTERCEPT_SCHEMAS
from provisa.pgcatalog_core.pg17 import FUNCTION_RETURNS, RELATIONS
from provisa.pgwire.catalog_server_answers import ANSWERED as SERVER_ANSWERED
from provisa.pgwire.catalog_types import one_column_function
from provisa.core.pg_error import from_engine
from provisa.transpiler import function_macros
from provisa.pgcatalog_core.types import INFORMATION_SCHEMA_OID, PG_CATALOG_OID
from provisa.transpiler.pg_functions import readable_tree, typed_calls_tree
from provisa.transpiler.pg_literals import postgres_literals_tree
from provisa.transpiler.pg_money import lowered_tree
from provisa.transpiler.to_char import to_char_tree
from provisa.transpiler.transpile import DuckDBInput, said_again

# Monotonic process-lifetime transaction-id counter. Provisa has no real MVCC
# transaction ids; txid_current() clients only require a stable increasing bigint.
#: PostgreSQL's FirstNormalTransactionId: xids 1 and 2 are the bootstrap's, always past.
_TXID_COUNTER = itertools.count(3)


def next_txid() -> int:
    """Return the next monotonic bigint transaction id for txid_current()."""
    return next(_TXID_COUNTER)


# REQ-2167: what an emulated pg_catalog function answers, in the DuckDB type that is sent as the
# type PostgreSQL 17 says it returns (catalog_types names the column that type): a count is 0, as
# where nothing has happened; anything else is NULL, as for a time that never was.
_DUCKDB_TYPES = {
    "bigint": "BIGINT",
    "integer": "INTEGER",
    "smallint": "SMALLINT",
    "oid": "UINTEGER",
    "xid": "UINTEGER",
    "double precision": "DOUBLE",
    "real": "FLOAT",
    "boolean": "BOOLEAN",
    "timestamp with time zone": "TIMESTAMPTZ",
    "text": "VARCHAR",
    "name": "VARCHAR",
    "inet": "VARCHAR",
    # A record-returning statistics function (pg_stat_get_activity, ..._archiver, ..._wal):
    # Provisa has nothing to report, so its answer is a NULL record.
    "record": "VARCHAR",
}
#: A call of a function of the tid type (function_macros).
_TID_FUNCTION = re.compile(r"\btid\w*\"?\s*\(")
_COUNTS = frozenset({"BIGINT", "INTEGER", "SMALLINT", "UINTEGER", "DOUBLE", "FLOAT"})


# REQ-2167: PostgreSQL subscripts an int2vector or oidvector (pg_index.indkey, indclass, ...) from
# 0 and any other array from 1; DuckDB's lists are subscripted from 1. A subscript of one of
# these columns is moved up by one, and array_lower / array_upper (which DuckDB lacks) and
# generate_subscripts answer as PostgreSQL does for each.
_VECTOR_COLUMNS = frozenset(
    name
    for columns in RELATIONS.values()
    for name, pg_type, _ in columns
    if pg_type in ("int2vector", "oidvector")
)


def _is_vector(node: exp.Expr, vectors: frozenset[str] = _VECTOR_COLUMNS) -> bool:
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Column) and node.name.lower() in vectors


def _vector_names(tree: exp.Expr) -> frozenset[str]:
    """The vector columns, and the names the statement gives them (pgjdbc reads pg_index.indoption
    as tmp.I_INDOPTION), however many times renamed."""
    names = _VECTOR_COLUMNS
    while True:
        renamed = names | {
            alias.alias.lower()
            for alias in tree.find_all(exp.Alias)
            if _is_vector(alias.this, names)
        }
        if renamed == names:
            return names
        names = renamed


def _plus_one(node: exp.Expression) -> exp.Expression:
    return exp.Add(this=exp.Paren(this=node), expression=exp.Literal.number(1))


def _from_zero(subscript: exp.Expression) -> exp.Expression:
    """A vector's subscript (or slice bounds), counted from 0, as the list subscript from 1."""
    if isinstance(subscript, exp.Slice):
        return exp.Slice(
            this=_plus_one(subscript.this) if subscript.this else None,
            expression=_plus_one(subscript.expression) if subscript.expression else None,
        )
    return _plus_one(subscript)


def _array_bound(fn: str, array: exp.Expression, vectors: frozenset[str]) -> exp.Expression:
    """array_lower / array_upper of a one-dimensional array: NULL for an empty one, as in
    PostgreSQL; else its first or last subscript."""
    length = exp.Anonymous(this="len", expressions=[array])
    first = 0 if _is_vector(array, vectors) else 1
    bound = (
        exp.Literal.number(first)
        if fn == "array_lower"
        else exp.Sub(this=length, expression=exp.Literal.number(1 - first))
    )
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.EQ(this=length.copy(), expression=exp.Literal.number(0)), true=exp.null()
            )
        ],
        default=bound,
    )


def _expandarray_call(node: exp.Expression) -> exp.Anonymous | None:
    """``information_schema._pg_expandarray(a)`` (a setof (x, n): each element and its ordinal from
    1), when ``node`` is that call."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Dot):
        node = node.expression
    if isinstance(node, exp.Anonymous) and node.name.lower() == "_pg_expandarray":
        return node
    return None


def _expanded(array: exp.Expression, field: str) -> exp.Expression:
    """A field of _pg_expandarray(array): x, each element (unnest), or n, its ordinal from 1
    (generate_subscripts of the list, which DuckDB counts from 1 for any list)."""
    if field == "x":
        return exp.Anonymous(this="unnest", expressions=[array])
    return exp.Anonymous(this="generate_subscripts", expressions=[array, exp.Literal.number(1)])


def _index_column_name(index_oid: exp.Expression, column: exp.Expression) -> exp.Expression:
    """pg_get_indexdef(index, column, pretty) for a column from 1: that key column's name; for 0,
    the whole definition, which the catalog does not keep (NULL)."""
    name = (
        exp.select(exp.column("attname", table="a"))
        .from_("_pg_index AS ix")
        .join(
            "_pg_attribute AS a",
            on="a.attrelid = ix.indrelid",
            join_type="inner",
        )
        .where(
            exp.EQ(
                this=exp.column("attnum", table="a"),
                expression=exp.Anonymous(
                    this="list_extract", expressions=[exp.column("indkey", table="ix"), column]
                ),
            )
        )
        .where(exp.EQ(this=exp.column("indexrelid", table="ix"), expression=index_oid))
    )
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.EQ(this=column.copy(), expression=exp.Literal.number(0)), true=exp.null()
            )
        ],
        default=exp.Subquery(this=name),
    )


def _emulated(fn: str, untyped: exp.Expression) -> exp.Expression:
    """The answer of a pg_catalog function Provisa has nothing to report for; ``untyped`` where
    PostgreSQL's return type has no DuckDB counterpart (a record, or overloads that differ)."""
    duckdb_type = _DUCKDB_TYPES.get(FUNCTION_RETURNS.get(fn, ""))
    if duckdb_type is None:
        return untyped
    value = exp.Literal.number(0) if duckdb_type in _COUNTS else exp.null()
    return exp.cast(value, exp.DataType.build(duckdb_type, dialect="duckdb"))


# _pg_type.typname stores PG's internal type names (int4, bool, varchar, ...).
# Real format_type() returns the SQL display name (integer, boolean, character
# varying, ...); SQLAlchemy's PG dialect parses that display name against
# ischema_names and falls back to NullType — breaking DDL generation — for any
# name it doesn't recognize, so internal names must be mapped before they reach it.
_PG_TYPE_DISPLAY_NAMES: dict[str, str] = {
    "_xml": "xml[]",
    "bool": "boolean",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
    "varchar": "character varying",
    "bpchar": "character",
    "timestamptz": "timestamp with time zone",
    "timetz": "time with time zone",
}

# Real PG relation oids for catalog classes. `'pg_extension'::regclass::oid`
# must land as a number — _pg_depend.refclassid is INTEGER — so the reg-cast
# name literal is mapped through this table instead of CAST('name' AS BIGINT).
_CATALOG_CLASS_OIDS: dict[str, int] = {
    "pg_default_acl": 826,
    "pg_tablespace": 1213,
    "pg_type": 1247,
    "pg_proc": 1255,
    "pg_class": 1259,
    "pg_authid": 1260,
    "pg_database": 1262,
    "pg_foreign_server": 1417,
    "pg_user_mapping": 1418,
    "pg_foreign_data_wrapper": 2328,
    "pg_am": 2601,
    "pg_attrdef": 2604,
    "pg_constraint": 2606,
    "pg_conversion": 2607,
    "pg_language": 2612,
    "pg_largeobject": 2613,
    "pg_namespace": 2615,
    "pg_opclass": 2616,
    "pg_operator": 2617,
    "pg_rewrite": 2618,
    "pg_trigger": 2620,
    "pg_opfamily": 2753,
    "pg_extension": 3079,
    "pg_policy": 3256,
    "pg_statistic_ext": 3381,
    "pg_collation": 3456,
    "pg_event_trigger": 3466,
    "pg_ts_dict": 3600,
    "pg_ts_config": 3602,
}

_REG_CAST_TYPES = frozenset(
    {
        "regclass",
        "regtype",
        "regproc",
        "regprocedure",
        "regoper",
        "regoperator",
        "regconfig",
        "regdictionary",
        "regrole",
        "regnamespace",
    }
)


def _rewrite_pg_cast(node, _transform):
    """Rewrite a PG-catalog-only cast into a DuckDB-compatible expression.

    Returns the replacement node, or None when the cast needs no rewrite.
    ``_transform`` is the enclosing ``_rewrite_for_duckdb`` walk, needed to
    recursively rewrite operands (e.g. a ``pg_get_serial_sequence(...)`` call)
    that this function splices into a brand-new subtree instead of returning
    unchanged for the top-down `.transform()` walk to revisit.
    """
    import sqlglot.expressions as exp

    from provisa.pgwire.catalog_regs import reg_name, reg_oid, reg_type_of

    dtype = node.args.get("to")
    dtype_str = str(dtype).lower() if dtype else ""
    # A type named in pg_catalog (psql writes ::pg_catalog.regclass) is that type.
    dtype_str = dtype_str.removeprefix("pg_catalog.")
    inner_reg = reg_type_of(node.this.to) if isinstance(node.this, exp.Cast) else None
    if inner_reg is not None and dtype_str in _TEXT_CAST_TYPES:
        # REQ-2167: a reg* value as text is the name of the object it names.
        return reg_name(inner_reg, _reg_operand(node.this.this, _transform))
    if dtype_str in ("regtype", "regnamespace"):
        # REQ-2167: the oid of the type or schema a name names.
        return reg_oid(dtype_str, _reg_operand(node.this, _transform))
    if dtype_str in _REG_CAST_TYPES:
        # `'[schema.]name'::regclass` is the relation's oid: DataGrip's comment queries filter
        # `classoid = 'pg_catalog.pg_class'::regclass`, and an oid column compares with an oid.
        # Another reg type's name literal → unqualified `'name'`. Non-literal operands (a real
        # oid column, or a call like pg_get_serial_sequence(...)) pass through untouched by the
        # top-down walk that got us here — transform explicitly so a rewrite inside the operand
        # (e.g. pg_get_serial_sequence → NULL) is not lost.
        inner = node.this
        if isinstance(inner, exp.Literal) and inner.is_string:
            if dtype_str == "regclass":
                return reg_oid("regclass", inner)
            return exp.Literal.string(inner.this.rsplit(".", 1)[-1])
        return inner.transform(_transform)
    if dtype_str in ("oidvector", "int2vector"):
        # A vector is an integer list in the catalog DB (REQ-2167).
        return exp.cast(node.this.transform(_transform), "INTEGER[]")
    if dtype_str in ("oid", "xid", "tid", "cid"):
        # DuckDB has no oid/xid/tid/cid types. Preserve the operand's value by
        # re-casting to BIGINT instead of dropping it — e.g. DataGrip emits
        # `relnamespace = 2215::oid`, and collapsing to a literal 0 would silently
        # break the predicate. UBIGINT would match PG's unsigned oid domain, but
        # BIGINT covers every real catalog oid (< 2^31) and interops with signed
        # columns.
        inner = node.this
        if (
            inner_reg is not None
            and isinstance(inner.this, exp.Literal)
            and inner.this.is_string
            and _CATALOG_CLASS_OIDS.get(inner.this.name.rsplit(".", 1)[-1]) is None
        ):
            # REQ-2167: the oid of the object a name names, read from the catalog.
            return reg_oid(inner_reg, inner.this)
        if isinstance(inner, exp.Cast):
            # Chained cast (e.g. 'pg_extension'::regclass::oid): the transform
            # visits this outer cast before the inner one, and sqlglot's
            # exp.cast() builder raises on the not-yet-rewritten reg type.
            # Rewrite the inner cast first; _rewrite_pg_cast's own return paths
            # are already fully transformed, so no further transform is needed.
            inner = _rewrite_pg_cast(inner, _transform) or inner.transform(_transform)
        elif isinstance(inner, exp.Literal) and inner.is_string:
            class_oid = _CATALOG_CLASS_OIDS.get(inner.name.rsplit(".", 1)[-1])
            if class_oid is not None:
                return exp.Literal.number(class_oid)
        else:
            inner = inner.transform(_transform)
        if isinstance(inner, exp.Literal) and inner.is_string:
            class_oid = _CATALOG_CLASS_OIDS.get(inner.name.rsplit(".", 1)[-1])
            if class_oid is not None:
                return exp.Literal.number(class_oid)
        return exp.cast(inner, "BIGINT")
    if dtype_str == "name":
        return exp.cast(node.this.transform(_transform), "VARCHAR")
    return None


#: The text types a reg* value is cast to for its name.
_TEXT_CAST_TYPES = frozenset({"text", "varchar", "character varying", "name"})


def _reg_operand(operand, _transform):
    """A reg* cast's operand for the catalog: a name as it is written, anything else rewritten."""
    import sqlglot.expressions as exp

    if isinstance(operand, exp.Literal):
        return operand
    return operand.transform(_transform)


#: format_type's modifier for a type whose typmod is a length or a precision: the typmod's SQL
#: (``m``) gives the text after the type's name. A length or a precision and scale is held with
#: VARHDRSZ (4) added; a time's or a bit string's typmod is the number itself.
_TYPMOD_TEXT: dict[str, tuple[str, str]] = {
    "varchar": ("character varying", "'(' || ({m} - 4) || ')'"),
    "bpchar": ("character", "'(' || ({m} - 4) || ')'"),
    "numeric": ("numeric", "'(' || (({m} - 4) >> 16) || ',' || (({m} - 4) & 65535) || ')'"),
    "bit": ("bit", "'(' || {m} || ')'"),
    "varbit": ("bit varying", "'(' || {m} || ')'"),
}
_TIME_TYPMOD_TEXT: dict[str, str] = {
    "time": "'time(' || {m} || ') without time zone'",
    "timetz": "'time(' || {m} || ') with time zone'",
    "timestamp": "'timestamp(' || {m} || ') without time zone'",
    "timestamptz": "'timestamp(' || {m} || ') with time zone'",
}


@functools.cache
def _typmod_form() -> exp.Expr:
    """format_type's name of a type with its typmod ``:m``, its name without one ``:shown``,
    authored once from the tables above and parsed once."""
    # REQ-913: template -- format_type's form, authored once, its holes take argument nodes
    cases = [
        f"WHEN '{internal}' THEN '{name}' || {suffix.replace('{m}', '(:m)')}"
        for internal, (name, suffix) in _TYPMOD_TEXT.items()
    ] + [
        f"WHEN '{internal}' THEN {text.replace('{m}', '(:m)')}"
        for internal, text in _TIME_TYPMOD_TEXT.items()
    ]
    # REQ-913: template -- format_type's form, authored once, its holes take argument nodes
    form = (
        f"CASE WHEN (:m) >= 0 THEN CASE typname {' '.join(cases)} ELSE :shown END "
        "WHEN typname = 'bpchar' THEN 'bpchar' ELSE :shown END"
    )
    # REQ-913: template -- format_type's form, authored once, its holes take argument nodes
    return sqlglot.parse_one(form, read="duckdb")


def _with_typmod(display_name, typmod):
    """format_type(type, typmod): the type's name with the modifier its typmod gives (REQ-2167);
    a negative typmod gives none, except that bpchar is then named bpchar, as PostgreSQL names
    a character string of no declared length."""
    holes = {"m": typmod, "shown": display_name}

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Placeholder) and node.name in holes:
            return holes[node.name].copy()
        return node

    return _typmod_form().transform(put)


# REQ-2167: the sizes a client asks for, each its PostgreSQL type.
_SIZES = {
    "pg_relation_size": "BIGINT",
    "pg_total_relation_size": "BIGINT",
    "pg_indexes_size": "BIGINT",
    "pg_table_size": "BIGINT",
    "pg_database_size": "BIGINT",
    "pg_tablespace_size": "BIGINT",
    "pg_column_size": "INTEGER",
}

# REQ-2167: the pg_get_ functions the catalog's macros answer (catalog_macros).
_ANSWERED_BY_MACRO = frozenset(
    {"pg_get_keywords", "pg_get_replica_identity_index", "pg_get_statisticsobjdef_expressions"}
)


#: The array element types whose literals are strings.
_TEXT_ELEMENTS = frozenset({"text", "varchar", "name", "bpchar", "aclitem"})


#: Whether a statement may hold a literal ``_literal_held`` reads: a cast of a string or an ARRAY.
_LITERAL_CAST = re.compile(r"'\s*::|'\s+AS\b|\bARRAY\s*\[", re.IGNORECASE)


def _element_type(to: exp.DataType) -> str | None:
    """The name of the element type of array type ``to``: ``int[]``, or PostgreSQL's ``_int``."""
    if to.is_type(exp.DataType.Type.ARRAY) and to.expressions:
        element = to.expressions[0]
        while element.is_type(exp.DataType.Type.ARRAY) and element.expressions:
            element = element.expressions[0]
        return pg_type_name(element, sized=True)
    kind = to.args.get("kind") if to.this == exp.DataType.Type.USERDEFINED else None
    name = kind.name.lower() if isinstance(kind, exp.Identifier) else ""
    return name[1:] if name.startswith("_") else None


#: An array literal's number element, as PostgreSQL's numeric input reads one.
_NUMBER_ELEMENT = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
#: The words PostgreSQL's boolean input reads, for a bool[] literal's elements.
_BOOLEAN_ELEMENTS = {
    **dict.fromkeys(("t", "true", "y", "yes", "on"), True),
    **dict.fromkeys(("f", "false", "n", "no", "off"), False),
}


def _array_element(text: str, element: str) -> exp.Expr:
    """An element of a '{...}'::type[] literal of a type whose elements are not strings, as the
    literal node it reads as: NULL, a number, or a boolean."""
    if text.upper() == "NULL":
        return exp.Null()
    if _NUMBER_ELEMENT.fullmatch(text):
        return exp.Literal.number(text.lstrip("+"))
    said = text.lower()
    if said in ("true", "false") or (element == "bool" and said in _BOOLEAN_ELEMENTS):
        return exp.Boolean(this=_BOOLEAN_ELEMENTS[said])
    raise PostgresError("22P02", f'invalid input syntax for type {element}: "{text}"')


def _array_literal(text: str, element: str) -> exp.Expr:
    """A '{...}'::type[] literal as a list: its elements strings where the type's are."""
    elements = [e.strip() for e in text[1:-1].split(",") if e.strip()]
    if element not in _TEXT_ELEMENTS:
        return exp.Array(expressions=[_array_element(e, element) for e in elements])
    written = [
        exp.Null() if e.strip('"').upper() == "NULL" else exp.Literal.string(e.strip('"'))
        for e in elements
    ]
    return exp.cast(exp.Array(expressions=written), "TEXT[]", dialect="postgres")


def _literal_held(node: exp.Expr, tid_read: bool) -> exp.Expr:
    """``node`` where it is a literal the catalog DB holds otherwise: '{...}'::type[] as a list,
    '1 2'::oidvector as its list, '(0,1)'::tid as the integer the catalog holds a tid as (unless
    a function of the tid type reads its text, ``tid_read``), and ARRAY[...]::type[] the ARRAY."""
    if not isinstance(node, exp.Cast):
        return node
    value, to = node.this, node.to
    element = _element_type(to)
    if isinstance(value, exp.Literal) and value.is_string:
        text = value.this
        if (
            element is not None
            and text.startswith("{")
            and text.endswith("}")
            and "}" not in text[1:-1]
        ):
            return _array_literal(text, element)
        if pg_type_name(to, sized=True) == "oidvector" and re.fullmatch(r"[\d ]*", text):
            numbers = [exp.Literal.number(n) for n in text.split()]
            return exp.cast(exp.Array(expressions=numbers), to.copy())
        if pg_type_name(to, sized=True) == "tid" and not tid_read:
            if re.fullmatch(r"\(\d+,\d+\)", text):
                return exp.cast(exp.Literal.number(0), to.copy())
    if isinstance(value, exp.Array) and element is not None:
        return value
    return node


def _resolved_regs(node, args: list):
    """A call of a macro with each 'name'::regclass argument the oid it names: the catalog's
    own cast keeps a name, for a comparison with a name, and a macro reads an oid."""
    import sqlglot.expressions as exp

    from provisa.pgwire.catalog_regs import reg_oid, reg_type_of

    def resolved(arg):
        if not isinstance(arg, exp.Cast):
            return None
        reg = reg_type_of(arg.to)
        if reg is None or not (isinstance(arg.this, exp.Literal) and arg.this.is_string):
            return None
        return reg_oid(reg, arg.this)

    oids = [resolved(a) for a in args]
    if not any(o is not None for o in oids):
        return node
    out = node.copy()
    out.set("expressions", [a if o is None else o for a, o in zip(out.expressions, oids)])
    return out


def _input_answer(fn: str, args: list) -> exp.Expr:
    """pg_input_is_valid(value, type) or pg_input_error_info(value, type): strict, and the type's
    input function's verdict; the message is that of a value that does not read as the type."""
    import sqlglot.expressions as exp

    from provisa.pgwire.catalog_server_answers import input_check, input_failure

    value, type_name = args
    is_null = isinstance(value, exp.Null) or (
        isinstance(value, exp.Cast) and isinstance(value.this, exp.Null)
    )
    if (
        is_null
        or isinstance(type_name, exp.Null)
        or (isinstance(type_name, exp.Cast) and isinstance(type_name.this, exp.Null))
    ):
        return (
            exp.cast(exp.null(), "BOOLEAN")
            if fn == "pg_input_is_valid"
            else sqlglot.parse_one(
                "CAST(NULL AS STRUCT(message VARCHAR, detail VARCHAR, hint VARCHAR, "
                "sql_error_code VARCHAR))",
                read="duckdb",
            )
        )
    check = input_check(value, type_name)
    if fn == "pg_input_is_valid":
        return check
    message, code = input_failure(value, type_name) if isinstance(value, exp.Literal) else ("", "")
    holes = {
        "verdict": check,
        "said": exp.Literal.string(message),
        "code": exp.Literal.string(code),
    }

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Placeholder) and node.name in holes:
            return holes[node.name].copy()
        return node

    return _INPUT_ERROR_INFO.transform(put)


# REQ-913: template -- pg_input_error_info's row, parsed once, its holes take argument nodes
_INPUT_ERROR_INFO = sqlglot.parse_one(
    "struct_pack(message := CASE WHEN :verdict THEN NULL ELSE :said END, "
    "detail := CAST(NULL AS VARCHAR), hint := CAST(NULL AS VARCHAR), "
    "sql_error_code := CASE WHEN :verdict THEN NULL ELSE :code END)",
    read="duckdb",
)


def _oid_then_star(selected: list[exp.Expr]) -> None:
    """Each ``x.*`` straight after ``x.oid`` in ``selected``, EXCLUDE (oid)."""
    for before, star in zip(selected, selected[1:]):
        if not (isinstance(star, exp.Column) and isinstance(star.this, exp.Star)):
            continue
        if isinstance(before, exp.Column) and before.name.lower() == "oid" and before.table:
            if before.table == star.table and not star.this.args.get("except_"):
                star.this.set("except_", [exp.column("oid")])


def _catalog_tree(sql: str) -> exp.Expr:
    """The catalog statement ``sql`` as the tree the catalog DB's rewrite reads: its literals,
    to_char, money and the calls DuckDB's functions do not take written as the catalog DB holds
    them (REQ-2167, REQ-2171)."""
    # REQ-913: client-statement -- the catalog statement, read once (to_char and to_hex the calls
    # they are); every step after this reads and writes the tree.
    tree = sqlglot.parse_one(sql, read=DuckDBInput)
    said = sql
    # REQ-2167: PostgreSQL's array, oidvector and tid literals as the catalog DB holds each, on the
    # tree: an array literal is its list, and an ARRAY[...] its cast is redundant to.
    if _LITERAL_CAST.search(said) is not None:  # REQ-913: walk-test, decides only the walk
        tid_read = _TID_FUNCTION.search(said) is not None  # REQ-913: walk-test, decides the form
        tree = tree.transform(lambda node: _literal_held(node, tid_read))
    steps = (
        lambda said, tree: to_char_tree(tree) if "to_char" in said.lower() else tree,  # REQ-2167
        # REQ-2171: the catalog DB holds money as the engine does
        lambda said, tree: lowered_tree(said, tree, "duckdb"),
        readable_tree,  # REQ-2167
        typed_calls_tree,  # REQ-2167
        # REQ-2167: a bytea literal is PostgreSQL's input of it
        lambda said, tree: postgres_literals_tree(tree) if "::bytea" in said else tree,
    )
    for step in steps:  # each reads the text of what the one before wrote (REQ-913: walk-test)
        before = hash(tree)
        tree = step(said, tree)
        said = said_again(tree, said, before)
    return tree


def _rewrite_for_duckdb(sql: str, role_id: str, database: str) -> str:
    """Rewrite catalog table refs for DuckDB and transpile from postgres dialect."""
    import sqlglot.expressions as exp

    try:
        tree = _catalog_tree(sql)
    except Exception as exc:
        if from_engine(exc) is not None:
            raise  # REQ-2167: PostgreSQL's own refusal of the statement, not a failure to rewrite
        return sql
    vectors = _vector_names(tree)

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.Dot) and node.expression.name.lower() in ("x", "n"):
            call = _expandarray_call(node.this)
            if call is not None:
                return _expanded(
                    call.expressions[0].transform(_transform), node.expression.name.lower()
                )
        if isinstance(node, exp.Table) and _expandarray_call(node.this) is not None:
            # information_schema._pg_expandarray(a) [AS e[(x, n)]] in FROM: a lateral derived table.
            array = node.this.expressions[0].transform(_transform)
            alias = node.args.get("alias")
            names = [c.name for c in alias.columns] if alias and alias.columns else ["x", "n"]
            return exp.Subquery(
                this=exp.select(
                    exp.alias_(_expanded(array, "x"), names[0]),
                    exp.alias_(_expanded(array.copy(), "n"), names[1]),
                ),
                alias=exp.TableAlias(
                    this=exp.Identifier(this=alias.name if alias else "_pg_expandarray")
                ),
            )
        if (
            isinstance(node, exp.Table)
            and isinstance(node.this, exp.Func)
            and not isinstance(node.this, exp.Anonymous)
            and (node.db or "").lower() in (*_INTERCEPT_SCHEMAS, "")
        ):
            # A pg_catalog set-returning function in FROM (psql: FROM pg_catalog.unnest(a) s(n)) is
            # DuckDB's own function of that name. Aliased without column names, a one-column
            # function's alias names its column, as in PostgreSQL (DuckDB's names the row).
            named = one_column_function(node)
            alias = (named or node).args.get("alias")
            return exp.Table(this=node.this.transform(_transform), alias=alias)
        if isinstance(node, exp.Table):
            # Schema-qualified scalar function used as a TVF (e.g. pg_catalog.pg_indexam_has_property(...) amcanorder).
            # Rewrite to a lateral subquery so DuckDB can parse it.
            if isinstance(node.this, exp.Anonymous):
                if node.this.name.lower() == "pg_available_extension_versions":
                    # No DuckDB counterpart. DataGrip's RetrieveExtensions joins
                    # it for (name, version) rows; serve the installed surface
                    # versions from _pg_extension.
                    inner = exp.select(
                        exp.alias_(exp.column("extname"), "name"),
                        exp.alias_(exp.column("extversion"), "version"),
                    ).from_("_pg_extension")
                    return exp.Subquery(
                        this=inner,
                        alias=exp.TableAlias(
                            this=exp.Identifier(
                                this=node.alias or "pg_available_extension_versions",
                                quoted=False,
                            )
                        ),
                    )
                fn_result = _transform(node.this)
                col_name = node.alias if node.alias else node.this.name.lower()
                if fn_result is node.this:
                    # Function not rewritten to a scalar — strip schema qualifier so
                    # DuckDB can call its own TABLE macro (e.g. pg_available_extensions).
                    new_tbl = exp.Table(this=node.this)
                    if node.alias:
                        new_tbl.set("alias", node.args.get("alias"))
                    return new_tbl
                # Function rewritten to a scalar — wrap in a derived table so it is
                # valid in FROM/JOIN position (e.g. pg_indexam_has_property → false).
                inner = exp.select(exp.alias_(fn_result, col_name))
                return exp.Subquery(
                    this=inner,
                    alias=exp.TableAlias(
                        this=exp.Identifier(this=f"_tvf_{col_name}", quoted=False)
                    ),
                )
            db = node.db.lower() if node.db else ""
            name = node.name.lower() if node.name else ""
            mapped = _TABLE_MAP.get((db, name)) or (
                _TABLE_MAP.get(("pg_catalog", name))
                if not db and name in _CATALOG_TABLE_NAMES
                else None
            )
            if mapped:
                new_tbl = exp.Table(this=exp.Identifier(this=mapped, quoted=False))
                if node.alias:
                    new_tbl.set("alias", node.args.get("alias"))
                else:
                    # Preserve original name as alias so unqualified column refs
                    # like `pg_opclass.oid` continue to resolve after rename.
                    new_tbl.set(
                        "alias", exp.TableAlias(this=exp.Identifier(this=name, quoted=False))
                    )
                return new_tbl
        if isinstance(node, exp.Bracket) and _is_vector(node.this, vectors):
            return node.__class__(
                **{
                    **node.args,
                    "this": node.this.transform(_transform),
                    "expressions": [_from_zero(e.transform(_transform)) for e in node.expressions],
                }
            )
        if isinstance(node, exp.Anonymous):
            fn = node.name.lower()
            args = node.args.get("expressions", [])
            if fn in SERVER_ANSWERED or (fn.startswith("reg") and fn.endswith("send")):
                # REQ-2167: a macro of its own (catalog_server_answers, function_macros).
                return cast("exp.Expression", _resolved_regs(node, args))
            if fn == "getpgusername":
                return exp.Literal.string(role_id)
            if fn == "system_user":
                return exp.cast(exp.null(), "VARCHAR")  # no authenticated identity to name
            if fn in ("pg_input_is_valid", "pg_input_error_info") and len(args) == 2:
                return cast("exp.Expression", _input_answer(fn, args))
            first_dimension = len(args) == 2 and args[1] == exp.Literal.number(1)
            if fn in ("array_lower", "array_upper") and first_dimension:
                return _array_bound(fn, args[0].transform(_transform), vectors)
            if fn == "generate_subscripts" and first_dimension and _is_vector(args[0], vectors):
                return exp.Sub(
                    this=exp.Anonymous(
                        this="generate_subscripts",
                        expressions=[args[0].transform(_transform), exp.Literal.number(1)],
                    ),
                    expression=exp.Literal.number(1),
                )
            if fn == "json_build_object":
                # DuckDB has no json_build_object; json_object takes the same
                # alternating key/value argument list.
                args = node.args.get("expressions", [])
                return exp.Anonymous(
                    this="json_object", expressions=[a.transform(_transform) for a in args]
                )
            if fn == "array_length":
                args = node.args.get("expressions", [])
                return exp.Anonymous(this="len", expressions=[args[0]] if args else [exp.null()])
            if fn == "current_schemas":
                # The search path's schemas, pg_catalog first where implicit ones are asked for.
                args = node.args.get("expressions", [])
                if not (args and isinstance(args[0], exp.Boolean)):
                    return exp.cast(exp.null(), "VARCHAR[]")  # strict: a NULL argument
                schemas = ("pg_catalog", "public") if args[0].this else ("public",)
                return exp.cast(
                    exp.Array(expressions=[exp.Literal.string(s) for s in schemas]), "VARCHAR[]"
                )
            if "pg_get_userbyid" in fn or "pg_get_role_name" in fn:
                return exp.Literal.string("provisa")
            if fn == "pg_relation_is_publishable" and len(args) == 1:
                # REQ-2167: as PostgreSQL answers it: an ordinary or partitioned table outside
                # pg_catalog and information_schema (psql \d's "Publications" footer).
                return exp.Exists(
                    this=exp.select("1")
                    .from_("_pg_class")
                    .where(
                        exp.EQ(
                            this=exp.column("oid"),
                            expression=exp.cast(args[0].transform(_transform), "BIGINT"),
                        )
                    )
                    .where(
                        exp.column("relkind").isin(exp.Literal.string("r"), exp.Literal.string("p"))
                    )
                    .where(
                        exp.not_(
                            exp.column("relnamespace").isin(
                                exp.Literal.number(PG_CATALOG_OID),
                                exp.Literal.number(INFORMATION_SCHEMA_OID),
                            )
                        )
                    )
                )
            if fn == "pg_get_indexdef" and len(args) >= 2:
                return _index_column_name(
                    args[0].transform(_transform), args[1].transform(_transform)
                )
            if "pg_get_constraintdef" in fn:
                # The definition catalog_constraints recorded for the constraint, as PostgreSQL
                # writes it; the pretty flag changes nothing for a key or a foreign key.
                args = node.args.get("expressions", [])
                oid_expr = args[0].transform(_transform) if args else exp.null()
                subq = (
                    exp.select(exp.column("definition"))
                    .from_("_pg_constraintdef")
                    .where(exp.EQ(this=exp.column("oid"), expression=oid_expr))
                )
                return exp.Subquery(this=subq)
            if fn == "pg_get_expr" and len(args) >= 2:
                # The expression catalog_privileges recorded in adbin, as text; NULL where the
                # column has none (and for the node trees this catalog never holds).
                expr = args[0]
                if (
                    isinstance(expr, exp.Cast)
                    and pg_type_name(expr.to, sized=True) == "pg_node_tree"
                ):
                    expr = expr.this  # the cast names the argument's type; adbin is held as text
                return exp.cast(expr.transform(_transform), "VARCHAR")
            if (fn.startswith("pg_get_") and fn not in _ANSWERED_BY_MACRO) or (
                "pg_tablespace_location" in fn
            ):
                return _emulated(fn, exp.null())
            if "pg_encoding_to_char" in fn:
                return exp.Literal.string("UTF8")
            if "format_type" in fn:
                # sqlglot visits parents before children, so args[0] here is still
                # the untransformed original expr (e.g. a schema-qualified column
                # like pg_catalog.pg_attribute.atttypid) — embedding it as-is into
                # the replacement subquery skips the db-qualifier strip below and
                # DuckDB then fails to bind it. Transform it explicitly first.
                args = node.args.get("expressions", [])
                typid_expr = args[0].transform(_transform) if args else exp.null()
                display_name = exp.Case(
                    this=exp.column("typname"),
                    ifs=[
                        exp.If(
                            this=exp.Literal.string(internal),
                            true=exp.Literal.string(display),
                        )
                        for internal, display in _PG_TYPE_DISPLAY_NAMES.items()
                    ],
                    default=exp.column("typname"),
                )
                if len(args) > 1 and not isinstance(args[1], exp.Null):
                    display_name = _with_typmod(display_name, args[1].transform(_transform))
                subq = (
                    exp.select(display_name)
                    .from_("_pg_type")
                    .where(exp.EQ(this=exp.column("oid"), expression=typid_expr))
                )
                return exp.Subquery(this=subq)
            if "obj_description" in fn or "shobj_description" in fn:
                args = node.args.get("expressions", [])
                oid_expr = args[0].transform(_transform) if args else exp.null()
                subq = (
                    exp.select(exp.column("description"))
                    .from_("_pg_description")
                    .where(exp.EQ(this=exp.column("objoid"), expression=oid_expr))
                    .where(exp.EQ(this=exp.column("objsubid"), expression=exp.Literal.number(0)))
                )
                return exp.Subquery(this=subq)
            if "col_description" in fn:
                args = node.args.get("expressions", [])
                oid_expr = args[0].transform(_transform) if args else exp.null()
                attnum_expr = args[1].transform(_transform) if len(args) > 1 else exp.null()
                subq = (
                    exp.select(exp.column("description"))
                    .from_("_pg_description")
                    .where(exp.EQ(this=exp.column("objoid"), expression=oid_expr))
                    .where(exp.EQ(this=exp.column("objsubid"), expression=attnum_expr))
                )
                return exp.Subquery(this=subq)
            if any(
                p in fn
                for p in (
                    "pg_get_indexdef",
                    "pg_get_partkeydef",
                    "pg_get_partition",
                    "pg_get_serial_sequence",
                    "pg_get_userbyid",
                    "pg_get_ruledef",
                    "pg_get_triggerdef",
                    "pg_get_viewdef",
                )
            ):
                return exp.null()
            if "pg_postmaster_start_time" in fn or "pg_conf_load_time" in fn:
                return exp.null()
            if "pg_is_in_recovery" in fn:
                return exp.false()
            if "txid_current" in fn:
                return exp.Literal.number(next_txid())
            if "pg_is_other_temp_schema" in fn:
                return exp.false()
            if (
                "pg_function_is_visible" in fn
                or "pg_opclass_is_visible" in fn
                or "pg_type_is_visible" in fn
                or "pg_ts_config_is_visible" in fn
                or "pg_ts_dict_is_visible" in fn
                or "pg_ts_parser_is_visible" in fn
                or "pg_ts_template_is_visible" in fn
                or "pg_operator_is_visible" in fn
            ):
                return exp.true()
            if fn == "pg_size_pretty" and len(args) == 1:
                # DuckDB's pg_size_pretty takes a BIGINT; a sum of sizes is wider (psql's dP+).
                return exp.Anonymous(
                    this="pg_size_pretty",
                    expressions=[exp.cast(args[0].transform(_transform), "BIGINT")],
                )
            if fn in _SIZES:
                # REQ-2167: Provisa reports no storage; a size is unknown, never a made-up 0.
                return exp.cast(exp.null(), _SIZES[fn])
            if "pg_stat_get" in fn:
                return _emulated(fn, exp.Literal.number(0))
            if "pg_table_is_visible" in fn and len(args) == 1:
                # REQ-2167: every relation the catalog holds is visible; an oid naming none is
                # NULL, as PostgreSQL answers it.
                return exp.Subquery(
                    this=exp.select(exp.true())
                    .from_("_pg_class")
                    .where(
                        exp.EQ(
                            this=exp.column("oid"),
                            expression=exp.cast(args[0].transform(_transform), "BIGINT"),
                        )
                    )
                )
            if "pg_has_role" in fn:
                return exp.true()
            if fn == "encode":
                # PG encode(bytea, format) → return NULL; our catalog columns are VARCHAR not bytea
                return exp.null()
            if fn == "pg_indexam_has_property" and len(args) == 2:
                # REQ-2167: what each built-in access method declares (src/backend/access/*).
                from provisa.pgwire.catalog_server_answers import indexam_property

                return cast("exp.Expression", indexam_property(*args))
            if fn in (
                "pg_am_has_property",
                "pg_index_has_property",
                "pg_index_column_has_property",
            ):
                return exp.false()
            if fn in ("current_user", "session_user"):
                return exp.Literal.string(role_id)
            if fn in ("current_database",):
                return exp.Literal.string(database)
            if fn == "version":
                return exp.Literal.string("PostgreSQL 14.0 on Provisa")
            if "set_config" in fn:
                # set_config answers the value it set.
                args = node.args.get("expressions", [])
                return args[1].transform(_transform) if len(args) > 1 else exp.null()
            if "current_setting" in fn:
                args = node.args.get("expressions", [])
                key = args[0].name.lower() if args and isinstance(args[0], exp.Literal) else ""
                return exp.Literal.string(_KNOWN_SETTINGS.get(key, ""))
        if type(node).__name__ in ("CurrentUser", "SessionUser"):
            return exp.Literal.string(role_id)
        if type(node).__name__ == "CurrentDatabase":
            return exp.Literal.string(database)
        if type(node).__name__ == "CurrentSchema":
            return exp.Literal.string("public")
        if isinstance(node, exp.Dot):
            # Strip schema qualifier from schema-qualified expressions: pg_catalog.TRUE → TRUE
            left = node.this
            if isinstance(left, exp.Identifier) and left.name.lower() in _INTERCEPT_SCHEMAS:
                # Re-apply transform to inner node so schema-qualified function calls
                # like pg_catalog.pg_encoding_to_char(...) are fully handled, their arguments
                # too (psql: pg_catalog.string_agg(pg_catalog.quote_ident(attname), ', ')).
                return node.expression.transform(_transform)
        if isinstance(node, exp.EQ):
            # Rewrite `val = ANY(arr)` → `list_contains(arr, val)` so DuckDB
            # does not expand ANY into an internal subquery, which it rejects
            # on the outer side of non-inner JOINs.
            lhs, rhs = node.this, node.expression
            if isinstance(rhs, exp.Any):
                arr = rhs.this
                return exp.Anonymous(
                    this="list_contains",
                    expressions=[arr.transform(_transform), lhs.transform(_transform)],
                )
            if isinstance(lhs, exp.Any):
                arr = lhs.this
                return exp.Anonymous(
                    this="list_contains",
                    expressions=[arr.transform(_transform), rhs.transform(_transform)],
                )
        if isinstance(node, exp.Cast):
            rewritten_cast = _rewrite_pg_cast(node, _transform)
            if rewritten_cast is not None:
                return cast("exp.Expression", rewritten_cast)
        if isinstance(node, exp.Column):
            if node.name.lower() in ("xmin", "xmax", "cmin", "cmax", "ctid"):
                return exp.cast(exp.Literal.number(0), "INTEGER")
            if node.name.lower() in ("current_user", "session_user"):
                return exp.Literal.string(role_id)
            # Rewrite schema-qualified column refs: pg_catalog.pg_class.col → _pg_class.col
            db_node = node.args.get("db") or node.args.get("catalog")
            db = db_node.name.lower() if db_node and hasattr(db_node, "name") else ""
            tbl = node.args.get("table")
            tname = tbl.name.lower() if tbl and hasattr(tbl, "name") else ""
            if db in _INTERCEPT_SCHEMAS and tname:
                return exp.column(node.name, table=tname)
        return node

    from provisa.pgwire.catalog_regs import coerce_reg_comparisons, project_reg_values

    coerce_reg_comparisons(tree)  # REQ-2167: 'pg_class'::regclass = 'pg_class'
    project_reg_values(tree)  # REQ-2167: a result column that is a reg* value
    try:
        rewritten = function_macros.inline(tree.transform(_transform), "duckdb", generated=False)
        # Move INNER JOINs before LEFT/RIGHT/FULL JOINs so DuckDB does not reject
        # forward alias references (e.g. `LEFT JOIN dsc ON c.oid=...` before
        # `INNER JOIN pg_class c` — c is not yet in scope).
        _outer_sides = {"LEFT", "RIGHT", "FULL"}
        for _sel in rewritten.find_all(exp.Select):
            _joins = _sel.args.get("joins") or []
            if len(_joins) > 1:
                _inner = [
                    j for j in _joins if (j.args.get("side") or "").upper() not in _outer_sides
                ]
                _outer = [j for j in _joins if (j.args.get("side") or "").upper() in _outer_sides]
                if _inner and _outer:
                    _sel.set("joins", _inner + _outer)
        # In real PG, oid is a hidden system column excluded from *. In our DuckDB tables,
        # oid is an explicit regular column, so "x.oid, x.*" returns oid twice. Remove the
        # duplicate by adding EXCLUDE on the star expression.
        for _sel in rewritten.find_all(exp.Select):
            _oid_then_star(_sel.expressions)
        return rewritten.sql(dialect="duckdb")
    except (PostgresError, NotImplementedError):
        raise  # REQ-2167: the answer to the call, not a statement left unrewritten
    except Exception:
        return sql
