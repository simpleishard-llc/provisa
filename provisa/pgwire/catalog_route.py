# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d2a94-0c37-4be8-92a1-5d7e3c8b1f60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client's catalog statement, addressed to the meta domain (REQ-2190): routing and nothing else.
A pg_catalog or information_schema relation is its view in meta, by name
(:func:`~provisa.transpiler.metadata_views.catalog_view_name`). A function on a catalog is the
compiler's form (:func:`~provisa.transpiler.metadata_functions.expand`). What a statement would
otherwise ask the control plane about itself -- who is connected, what database this is, what an
object's oid is -- is answered for the session, so the statement that runs is about the model and
governed as any read of it."""

# Requirements: REQ-2190, REQ-127

from __future__ import annotations

import contextvars
import datetime
import functools
import itertools
import re
import zoneinfo
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import sqlglot
import sqlglot.expressions as exp
from provisa.transpiler.node_names import pg_type_name

from provisa.compiler.join_groups import joins_kept, put_in_place
from provisa.compiler.result_shape import _pg_column_name, name_as_postgres
from provisa.core.pg_enum import SourceEnum
from provisa.pgwire.cast_types import record_text
from provisa.pgcatalog_core.pg17 import RELATION_CLASS, RELATIONS, TYPES
from provisa.pgcatalog_core.statements import CATALOG_SCHEMAS, addressed, cte_names, relation_of
from provisa.pgwire.catalog_pin import asked_relations, narrow_kinds
from provisa.pgwire.catalog_server_answers import as_written, input_check, input_failure
from provisa.pgwire.catalog_types import one_column_function, scalar_function_row
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.ext_surfaces import extension_rows, surface_pg_type_rows
from provisa.transpiler.metadata_arguments import read_oid_literals, strict_null
from provisa.transpiler.metadata_facts import CatalogFacts
from provisa.transpiler.metadata_functions import expand
from provisa.transpiler.metadata_server_forms import marked_state
from provisa.transpiler.metadata_views import catalog_view_name

if TYPE_CHECKING:
    from provisa.pgwire._pipeline import _Plan

_META = "meta"
_PG = "pg_catalog"

#: The set-returning functions a client's catalog SQL reads in FROM, each of its arguments alone or
#: of what every PostgreSQL ships. Any other function in FROM is refused as a relation (V006).
CLIENT_TABLE_FUNCTIONS = frozenset(
    {
        "_pg_expandarray",
        "aclexplode",
        "generate_subscripts",
        "json_array_elements",
        "json_array_elements_text",
        "json_each",
        "json_each_text",
        "json_object_keys",
        "json_populate_record",
        "json_populate_recordset",
        "json_to_record",
        "json_to_recordset",
        "jsonb_array_elements",
        "jsonb_array_elements_text",
        "jsonb_each",
        "jsonb_each_text",
        "jsonb_object_keys",
        "jsonb_path_query",
        "jsonb_path_query_tz",
        "jsonb_populate_record",
        "jsonb_populate_recordset",
        "jsonb_to_record",
        "jsonb_to_recordset",
        "pg_get_keywords",
        "pg_options_to_table",
        "pg_timezone_abbrevs",
        "pg_timezone_names",
        "regexp_matches",
        "regexp_split_to_table",
        # REQ-2204: Grafana's query editor reads the search path as
        # ``string_to_array(current_setting('search_path'),',') s`` in FROM; PostgreSQL reads a
        # function in FROM as a one-row relation of its result.
        "string_to_array",
        "string_to_table",
        "ts_token_type",
        "unnest",
    }
)

#: System columns: a view has none, and a catalog keeps no row versions.
_ROW_VERSION_COLUMNS = frozenset({"xmin", "xmax", "cmin", "cmax", "ctid"})

VERSION = "PostgreSQL 14.0 on Provisa"
CURRENT_SCHEMA = "public"
#: The schemas on the search path, as current_schemas(false) lists them.
_SEARCH_PATH = (CURRENT_SCHEMA,)
#: PostgreSQL's FirstNormalTransactionId: xids 1 and 2 are the bootstrap's, always past.
_TXID_COUNTER = itertools.count(3)


def next_txid() -> int:
    """The next monotonic bigint transaction id for txid_current(). Provisa has no real MVCC
    transaction ids; clients only require a stable increasing bigint."""
    return next(_TXID_COUNTER)


@dataclass(frozen=True)
class CatalogRequest:
    """What a catalog statement is answered for: the role, the database it was told it is on, its
    privilege facts, the session settings it reads and the connection that asks."""

    role_id: str
    database: str
    facts: CatalogFacts
    settings: Mapping[str, str]
    pid: int = 0
    session: Mapping[str, str] = field(default_factory=dict)
    #: Each listed table's engine row count, by relation oid, for a statement reading reltuples.
    reltuples: Mapping[int, float] = field(default_factory=dict)
    #: The enums the model's sources declare: types of the catalog as PostgreSQL's are (REQ-2190).
    enums: tuple[SourceEnum, ...] = ()


#: The request of the catalog statement being governed, read by the pipeline's three decisions on
#: it (its guard, its route, and what its terminal tells the views). Unset for every other.
current_request: contextvars.ContextVar[CatalogRequest | None] = contextvars.ContextVar(
    "provisa_catalog_request", default=None
)


# --- PostgreSQL's spelling of what sqlglot reads (pg_syntax) -----------------------------------

#: The array types a statement on the catalog names by PostgreSQL's own name of each (``_oid``).
_ARRAYS_NAMED = frozenset(
    {
        "oid",
        "regtype",
        "regclass",
        "name",
        "aclitem",
        "regproc",
        "xid",
        "cid",
        "int2vector",
        "oidvector",
        "cstring",
        "char",
    }
)
#: Functions sqlglot reads as syntax of its own: pg_catalog's, quoted, which is the same function.
_SYNTAX_CALLS = frozenset({"convert", "json_object"})


def _type_name(kind: exp.DataType) -> str | None:
    """The name of ``kind``, pg_catalog's or bare, where it is one of ``_ARRAYS_NAMED``."""
    named = kind.args.get("kind")
    if isinstance(named, exp.Dot) and named.this.name.lower() == "pg_catalog":
        named = named.expression
    if named is not None:
        name = named.name
        quoted = isinstance(named, exp.Identifier) and named.quoted
        name = name if quoted or name != "char" else ""  # bare char is character, not "char"
    else:
        name = pg_type_name(kind, sized=True)
    return name if name in _ARRAYS_NAMED else None


def _spelled(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.DataType) and node.is_type(exp.DataType.Type.ARRAY):
        elements = node.expressions
        name = _type_name(elements[0]) if len(elements) == 1 else None
        if name is not None:
            return exp.DataType(
                this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier(f"_{name}")
            )
    if isinstance(node, exp.Anonymous) and node.name.lower() in _SYNTAX_CALLS:
        called = exp.Anonymous(
            this=exp.to_identifier(node.name.lower(), quoted=True), expressions=node.expressions
        )
        return exp.Dot(this=exp.to_identifier("pg_catalog"), expression=called)
    return node


def _read(statement: ClientStatement) -> exp.Expr:
    """A copy of ``statement``'s one tree (REQ-913), each array type of ``_ARRAYS_NAMED`` by
    PostgreSQL's own name of it and each call of ``_SYNTAX_CALLS`` pg_catalog's. A statement that
    could not be read raises the error it was read with."""
    tree = statement.required().copy()  # changed in place below: the statement's tree is shared
    for dot in list(tree.find_all(exp.Dot)):
        if isinstance(dot.expression, exp.Anonymous) and dot.this.name.lower() == "pg_catalog":
            if dot.expression.name.lower() in _SYNTAX_CALLS:
                dot.replace(dot.expression)
    return tree.transform(_spelled)


# --- names ---------------------------------------------------------------------------------------


def _surface_rows() -> dict[tuple[str, str], list[dict[str, object]]]:
    """The rows no view can hold: a process's extension surfaces (REQ-892), which its environment
    enables. Empty unless a deployment opts in."""
    extensions = extension_rows()
    types = surface_pg_type_rows()
    if not extensions and not types:
        return {}
    return {
        (_PG, "pg_extension"): [
            dict(zip(("oid", "extname", "extowner", "extnamespace", "extrelocatable", "extversion"), row))
            for row in extensions
        ],
        (_PG, "pg_available_extensions"): [
            {"name": row[1], "default_version": row[5], "installed_version": row[5]}
            for row in extensions
        ],
        (_PG, "pg_available_extension_versions"): [
            {
                "name": row[1],
                "version": row[5],
                "installed": True,
                "superuser": False,
                "relocatable": False,
                "schema": _PG,
            }
            for row in extensions
        ],
        (_PG, "pg_type"): [
            dict(
                zip(
                    (
                        "oid", "typname", "typnamespace", "typlen", "typtype", "typcategory",
                        "typnotnull", "typbasetype", "typbyval", "typalign", "typstorage",
                    ),
                    row,
                )
            )
            for row in types
        ],
    }  # fmt: skip


def _value(value: object, pg_type: str) -> exp.Expr:  # object-ok: a row value of any column type
    written = exp.null() if value is None else exp.Literal.string(str(value))
    return exp.Cast(
        this=written,
        to=exp.DataType.build(_VIEW_TYPES.get(pg_type, pg_type), dialect="postgres", udt=True),
    )


def _with_rows(relation: tuple[str, str], view: str, rows: list[dict[str, object]]) -> exp.Expr:
    """``view`` and ``rows`` together, as the one relation a statement reads."""
    arms: list[exp.Query] = [exp.select("*").from_(exp.table_(view, db=_META))]
    for row in rows:
        arms.append(exp.select(*(_value(row.get(name), t) for name, t, _ in RELATIONS[relation])))
    return arms[0] if len(arms) == 1 else exp.union(*arms, distinct=False)


def _addressed(table: exp.Table, cte_names: frozenset[str], extra: Mapping) -> exp.Expr:
    """``table`` as the view of the relation it names; the table itself when it names none."""

    def place(relation: tuple[str, str], alias: exp.TableAlias) -> exp.Expr:
        view = catalog_view_name(*relation)
        if relation in extra:
            return exp.Subquery(this=_with_rows(relation, view, extra[relation]), alias=alias)
        kept = exp.table_(view, db=_META)
        kept.set("alias", alias)
        return kept

    return addressed(table, cte_names, place)


#: The two a view holds as text (provisa.api._pg_catalog_views).
_VIEW_TYPES = {"anyarray": "text", "pg_node_tree": "text", "oid[]": "_oid", "aclitem[]": "_aclitem"}


# --- object identifiers --------------------------------------------------------------------------

_CATALOG_CLASS_OIDS: dict[str, int] = {
    name: oid for (schema, name), (oid, _) in RELATION_CLASS.items() if schema == _PG
}
_TYPE_BY_NAME: dict[str, int] = {}
for _oid, _entry in TYPES.items():
    if _entry[0] == _PG:
        _TYPE_BY_NAME.setdefault(_entry[1], _oid)
        _TYPE_BY_NAME.setdefault(_entry[-1], _oid)
#: What resolves against the model. Any other object identifier type names what PostgreSQL ships,
#: and reads it from the same place a client's PostgreSQL would.
RESOLVED_REGS = frozenset({"regclass", "regtype", "regnamespace", "regrole"})
_NAMED_IN_RESULT = frozenset({"regclass", "regnamespace"})
_UNDEFINED = {
    "regclass": "42P01",
    "regnamespace": "3F000",
    "regtype": "42704",
    "regrole": "42704",
    "regprocedure": "42883",
}
_KIND = {
    "regclass": "relation",
    "regnamespace": "schema",
    "regtype": "type",
    "regrole": "role",
    "regprocedure": "function",
}
_TEXT_TYPES = frozenset({"text", "varchar", "character varying", "name"})


def _reg_of(data_type: exp.DataType) -> str:
    return pg_type_name(data_type, sized=True).removeprefix("pg_catalog.")


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _parts(written: str) -> list[str]:
    """A possibly qualified name's parts: a quoted part as it is, an unquoted one in lower case."""
    from provisa.pgwire.catalog_regs import name_parts

    return [part for part in name_parts(written) if part]


# Each form below is authored once as text with ``:name`` holes (constants, the configured enums),
# parsed once (``_form``) and filled with argument nodes (``_fill``). exp.replace_placeholders was
# considered: it puts one node at every hole of a name, where a hole repeated here needs its own
# copy, and does not wrap an operand that a hole's place needs in parentheses.
@functools.lru_cache(maxsize=512)
def _form(text: str) -> exp.Expr:
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    return sqlglot.parse_one(text, read="postgres")


def _fill(form: str, /, **holes: exp.Expr) -> exp.Expr:
    """The form ``form`` with each hole a copy of its node, an operand in parentheses."""

    def put(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Placeholder) and node.name in holes):
            return node
        value = holes[node.name].copy()
        if isinstance(value, exp.Query) and not isinstance(value, exp.Subquery):
            return value.subquery()
        if isinstance(value, (exp.Literal, exp.Column, exp.Paren, exp.Subquery, exp.Func)):
            return value
        return exp.Paren(this=value)

    return _form(form).transform(put)


def _string(text: str) -> exp.Literal:
    return exp.Literal.string(text)


def _oid_cast(value: exp.Expr) -> exp.Expr:
    return exp.Cast(this=value, to=exp.DataType.build("OID", dialect="postgres", udt=True))


def _required(lookup: exp.Expr, reg: str, written: str) -> exp.Expr:
    """``lookup``, or PostgreSQL's error when it names nothing."""
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    form = (
        "COALESCE(:lookup, CAST(CASE WHEN TRUE THEN "
        f"provisa_raise({_literal(marked_state(_UNDEFINED[reg]))}, :message) END AS OID))"
    )
    message = _string(f'{_KIND[reg]} "{written}" does not exist')
    return _fill(form, lookup=lookup, message=message)


_CLASSES = (
    "FROM meta.catalog_pg_class _rc JOIN meta.catalog_pg_namespace _rn "
    "ON _rn.oid = _rc.relnamespace"
)
_ON_PATH = f"({_literal(_PG)}, {_literal(CURRENT_SCHEMA)})"
# REQ-913: template -- a catalog form authored once, its holes take argument nodes
_CLASS_IN_SCHEMA = (
    f"SELECT _rc.oid {_CLASSES} WHERE _rc.relname = :relation AND _rn.nspname = :schema"
)
# REQ-913: template -- a catalog form authored once, its holes take argument nodes
_CLASS_ON_PATH = (
    f"SELECT _rc.oid {_CLASSES} WHERE _rc.relname = :relation AND _rn.nspname IN {_ON_PATH} "
    "ORDER BY _rn.nspname = 'pg_catalog' DESC LIMIT 1"
)
_NAMESPACE = "SELECT _rn.oid FROM meta.catalog_pg_namespace _rn WHERE _rn.nspname = :name"
_TYPE = "SELECT _rt.oid FROM meta.catalog_pg_type _rt WHERE _rt.typname = :name"
_ROLE = "SELECT _ro.oid FROM meta.catalog_pg_roles _ro WHERE _ro.rolname = :name"


def _class_oid(written: str) -> exp.Expr:
    parts = _parts(written)
    name = parts[-1]
    if len(parts) > 1:
        if parts[-2] == _PG and name in _CATALOG_CLASS_OIDS:
            return exp.Literal.number(_CATALOG_CLASS_OIDS[name])
        lookup = _fill(_CLASS_IN_SCHEMA, relation=_string(name), schema=_string(parts[-2]))
    else:
        if name in _CATALOG_CLASS_OIDS:
            return exp.Literal.number(_CATALOG_CLASS_OIDS[name])
        lookup = _fill(_CLASS_ON_PATH, relation=_string(name))
    return _required(lookup, "regclass", written)


def _namespace_oid(written: str) -> exp.Expr:
    name = _parts(written)[-1]
    return _required(_fill(_NAMESPACE, name=_string(name)), "regnamespace", written)


#: The source enums of the statement being addressed (CatalogRequest.enums).
_ENUMS: contextvars.ContextVar[tuple[SourceEnum, ...]] = contextvars.ContextVar(
    "provisa_catalog_enums", default=()
)


def _source_enum(written: str) -> SourceEnum | None:
    """The source's enum a type name names: by its schema, or on the search path (public)."""
    parts = _parts(written)
    schema, name = (parts[-2], parts[-1]) if len(parts) > 1 else ("public", parts[-1])
    return next((e for e in _ENUMS.get() if (e.schema, e.name) == (schema, name)), None)


def _type_oid(written: str) -> exp.Expr:
    enum = _source_enum(written)
    if enum is not None:
        return exp.Literal.number(enum.oid)
    name = written.strip().lower().removeprefix("pg_catalog.")
    if name in _TYPE_BY_NAME:
        return exp.Literal.number(_TYPE_BY_NAME[name])
    return _required(_fill(_TYPE, name=_string(name)), "regtype", written)


def _role_oid(written: str) -> exp.Expr:
    return _required(_fill(_ROLE, name=_string(written)), "regrole", written)


def _arguments(written: str) -> list[str]:
    """The argument types a regprocedure's text lists, each with its own typmod's commas."""
    found, depth, start = [], 0, 0
    for i, ch in enumerate(written):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            found.append(written[start:i].strip())
            start = i + 1
    last = written[start:].strip()
    return [*found, last] if last or found else []


# REQ-913: template -- a catalog form authored once, its holes take argument nodes
_PROC = (
    "SELECT _rp.oid FROM meta.catalog_pg_proc _rp JOIN meta.catalog_pg_namespace _rn "
    "ON _rn.oid = _rp.pronamespace WHERE _rp.proname = :name AND _rn.nspname IN {schemas} "
    "AND COALESCE(CAST(_rp.proargtypes AS TEXT), '') = :vector "
    "ORDER BY _rn.nspname = 'pg_catalog' DESC LIMIT 1"
)


def _proc_oid(written: str) -> exp.Expr:
    """The oid of the function a regprocedure's text names, by its name and argument types as
    the model's pg_proc lists them: the control plane's own oid of a function initdb creates
    (plpgsql's) is not the catalog's."""
    head, _, rest = written.partition("(")
    parts = _parts(head)
    oids = [re.sub(r"\s*\(.*\)", "", a) for a in _arguments(rest.rpartition(")")[0])]
    texts = [exp.cast(_type_oid(a), exp.DataType.build("TEXT")) for a in oids]
    vector: exp.Expr = _string("")
    for i, text in enumerate(texts):
        vector = (
            text
            if i == 0
            else exp.DPipe(this=exp.DPipe(this=vector, expression=_string(" ")), expression=text)
        )
    if len(parts) > 1:
        lookup = _fill(
            _PROC.format(schemas="(:schema)"),
            name=_string(parts[-1]),
            schema=_string(parts[-2]),
            vector=vector,
        )
    else:
        lookup = _fill(_PROC.format(schemas=_ON_PATH), name=_string(parts[-1]), vector=vector)
    return _required(lookup, "regprocedure", written)


_OID_OF: dict[str, Callable[[str], exp.Expr]] = {
    "regclass": _class_oid,
    "regnamespace": _namespace_oid,
    "regtype": _type_oid,
    "regrole": _role_oid,
    "regprocedure": _proc_oid,
}


def _input_oid(reg: str, written: str) -> exp.Expr:
    """The oid a reg type's input function reads ``written`` as: a string of digits is the oid it
    spells, whether or not an object has it (regclassin and its kin); any other is a name."""
    if written.isascii() and written.isdigit():
        return exp.Literal.number(written)
    return _OID_OF[reg](written)


def _enum_cases() -> str:
    """``WHEN <spelling> THEN <oid>`` for each configured enum, as the form spells a name."""
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    return " ".join(
        f"WHEN {_literal(spelled)} THEN {e.oid}"
        for e in _ENUMS.get()
        for spelled in ({f"{e.schema}.{e.name}"} | ({e.name} if e.schema == "public" else set()))
    )


def _computed_form(reg: str) -> tuple[str, str]:
    """The lookup of the object the text ``:text`` names when the statement runs, as the
    literal's is written in (``_OID_OF``), and the name its error says."""
    parts = "PARSE_IDENT(:text)"
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    last = f"({parts})[CARDINALITY({parts})]"
    if reg == "regclass":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        lookup = (
            f"SELECT _rc.oid {_CLASSES} WHERE _rc.relname = {last} AND CASE WHEN "
            f"CARDINALITY({parts}) > 1 THEN _rn.nspname = ({parts})[CARDINALITY({parts}) - 1] "
            f"ELSE _rn.nspname IN {_ON_PATH} END "
            "ORDER BY _rn.nspname = 'pg_catalog' DESC LIMIT 1"
        )
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        return lookup, f"ARRAY_TO_STRING({parts}, '.')"
    if reg == "regnamespace":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        return f"SELECT _rn.oid FROM meta.catalog_pg_namespace _rn WHERE _rn.nspname = {last}", last
    if reg == "regrole":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        return f"SELECT _ro.oid FROM meta.catalog_pg_roles _ro WHERE _ro.rolname = {last}", last
    name = "LOWER(REGEXP_REPLACE(:text, '^pg_catalog\\.', ''))"
    enums = _enum_cases()
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    lookup = (
        f"SELECT _rt.oid FROM meta.catalog_pg_type _rt WHERE _rt.typname = {name} "
        f"OR format_type(_rt.oid, NULL) = {name} ORDER BY _rt.typname = {name} DESC LIMIT 1"
    )
    if enums:
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        lookup = f"SELECT CASE {name} {enums} ELSE ({lookup}) END"
    return lookup, ":text"


def _computed_oid(reg: str, operand: exp.Expr) -> exp.Expr:
    """The oid the text ``operand`` names, resolved when the statement runs as a literal's is
    resolved here: a digit string is that oid, a name is looked up in the catalog, and a name of
    nothing is PostgreSQL's error. NULL is NULL (the input function is strict)."""
    lookup, said = _computed_form(reg)
    opening, closing = _literal(f'{_KIND[reg]} "'), _literal('" does not exist')
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    missing = f"provisa_raise({_literal(marked_state(_UNDEFINED[reg]))}, {opening} || {said} || {closing})"
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    form = (
        "CASE WHEN :text ~ '^[0-9]+$' THEN CAST(:text AS OID) "
        f"ELSE COALESCE(({lookup}), CAST(CASE WHEN :text IS NOT NULL THEN {missing} END AS OID)) "
        "END"
    )
    text = exp.cast(exp.Paren(this=operand), exp.DataType.build("TEXT"))
    return _fill(form, text=text)


def _oid_of(reg: str, operand: exp.Expr, rewrite=None) -> exp.Expr:
    """The oid ``operand`` names; ``rewrite`` addresses an operand that is no name, which the
    statement's own transform does not reach once its cast is replaced."""
    # A name cast to text first ('pg_class'::text) is still that name: regclass(text) reads it.
    while (
        isinstance(operand, exp.Cast)
        and _reg_of(operand.to) in _TEXT_TYPES
        and isinstance(operand.this, (exp.Literal, exp.Cast, exp.Null))
    ):
        operand = operand.this
    if isinstance(operand, exp.Null):
        # The input function is strict: NULL names nothing to look up. Looked up as a name, the
        # lookup wrote its operand five times, and each caller wrote that again (run 42527458223:
        # pg_partition_root(NULL::regclass), 70 KB, had no answer in 30s).
        return exp.cast(exp.null(), exp.DataType.build("OID", dialect="postgres"))
    if isinstance(operand, exp.Literal) and operand.is_string:
        return _input_oid(reg, operand.this)
    numbered = _is_number(operand)
    if rewrite is not None:
        operand = operand.transform(rewrite)
    else:
        operand = operand.copy()
    if numbered:
        return _oid_cast(operand)
    # Text, or a value the catalog does not type, is read as its text is: an oid's is its digits.
    return _computed_oid(reg, operand)


#: The catalog's column types a reg cast reads as the oid it is.
_NUMBERS = frozenset(
    {
        "oid",
        "bigint",
        "integer",
        "smallint",
        "regproc",
        "regtype",
        "information_schema.cardinal_number",
    }
)
_VIEW_RELATIONS = {catalog_view_name(*relation): relation for relation in RELATIONS}


def _from_relations(select: exp.Select) -> list[tuple[exp.Table, tuple[str, str]]]:
    """The catalog relations ``select`` reads in its FROM and joins, by its name or its view's."""
    found = []
    joined = select.args.get("from_")
    for source in [
        joined.this if joined else None,
        *(j.this for j in select.args.get("joins") or []),
    ]:
        if not isinstance(source, exp.Table):
            continue
        db, name = (source.db or "").lower(), source.name.lower()
        relation = _VIEW_RELATIONS.get(name) if db == _META else relation_of(db, name)
        if relation is not None:
            found.append((source, relation))
    return found


def _column_type(column: exp.Column) -> str | None:
    """The catalog type of ``column``, by the relation it resolves to here or in an outer query."""
    select = column.find_ancestor(exp.Select)
    while select is not None:
        for table, relation in _from_relations(select):
            if column.table and column.table != table.alias_or_name:
                continue
            typed = next((t for name, t, _ in RELATIONS[relation] if name == column.name), None)
            if typed is not None:
                return typed
        select = select.find_ancestor(exp.Select)
    return None


def _is_number(operand: exp.Expr) -> bool:
    """Whether ``operand`` is a number by what the statement says of it: a catalog column of a
    numeric type, a number, a cast to a type that is not text, or a subquery of one."""
    if isinstance(operand, exp.Paren):
        return _is_number(operand.this)
    if isinstance(operand, exp.Literal):
        return not operand.is_string
    if isinstance(operand, exp.Cast):
        return _reg_of(operand.to) not in _TEXT_TYPES
    if isinstance(operand, exp.Column):
        return _column_type(operand) in _NUMBERS
    if isinstance(operand, exp.Subquery) and isinstance(operand.this, exp.Select):
        selects = operand.this.selects
        return len(selects) == 1 and _is_number(selects[0].unalias())
    called = _call(operand)
    if called is not None:
        # A call answering a relation or a schema: its form answers the oid (metadata_server_forms).
        name = called[0].name.lower()
        return name in _CALLS_OF_REG_TYPE and name != "regclass"
    return False


#: The output functions of an object identifier type the model resolves: the name of the object,
#: from meta. Left to the server, each would name the server's own object of that oid.
_OUTPUTS = {
    "regclassout": "regclass",
    "regnamespaceout": "regnamespace",
    "regroleout": "regrole",
    "regtypeout": "regtype",
}


def _output_call(name: str, args: list[exp.Expr], rewrite) -> exp.Expr | None:
    reg = _OUTPUTS.get(name)
    if reg is None or len(args) != 1:
        return None
    (value,) = args
    if isinstance(value, exp.Cast) and _reg_of(value.to) == reg:
        oid = _oid_of(reg, value.this, rewrite)
    else:
        oid = _oid_cast(value.transform(rewrite))
    cstring = exp.DataType.build("CSTRING", dialect="postgres", udt=True)
    return exp.Cast(this=_name_of(reg, oid), to=cstring)


def _quoted(name: str) -> str:
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    return f"QUOTE_IDENT(CAST({name} AS TEXT))"


def _name_form(reg: str) -> str:
    """The name regclassout, regnamespaceout, regtypeout or regroleout writes for ``:oid``: the
    oid's number when it names no object, as each writes it."""
    if reg == "regclass":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        name = (
            f"(SELECT CASE WHEN _rn.nspname IN {_ON_PATH} "
            f"THEN {_quoted('_rc.relname')} "
            f"ELSE {_quoted('_rn.nspname')} || '.' || {_quoted('_rc.relname')} END "
            f"{_CLASSES} WHERE _rc.oid = :oid)"
        )
    elif reg == "regnamespace":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        name = (
            f"(SELECT {_quoted('_rn.nspname')} FROM meta.catalog_pg_namespace _rn "
            "WHERE _rn.oid = :oid)"
        )
    elif reg == "regrole":
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        name = (
            f"(SELECT {_quoted('_ro.rolname')} FROM meta.catalog_pg_roles _ro WHERE _ro.oid = :oid)"
        )
    else:
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        named = " ".join(f"WHEN {e.oid} THEN {_literal(e.shown)}" for e in _ENUMS.get())
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        name = (
            f"CASE CAST(:oid AS BIGINT) {named} ELSE format_type(:oid, NULL) END"
            if named
            else "format_type(:oid, NULL)"
        )
    # REQ-913: template -- a catalog form authored once, its holes take argument nodes
    return f"COALESCE({name}, CAST(:oid AS TEXT))"


def _name_of(reg: str, oid: exp.Expr) -> exp.Expr:
    return _fill(_name_form(reg), oid=exp.Paren(this=oid))


def _reg_cast(node: exp.Cast, rewrite) -> exp.Expr | None:
    """``node`` where it casts to or from an object identifier type the model resolves: an oid, a
    name where a statement reads one as text, and otherwise left alone."""
    target = _reg_of(node.to)
    inner = node.this
    if isinstance(inner, exp.Cast):
        from_reg = _reg_of(inner.to)
        if from_reg in RESOLVED_REGS and target in _TEXT_TYPES:
            return _name_of(from_reg, _oid_of(from_reg, inner.this, rewrite))
    if target in RESOLVED_REGS:
        return exp.Paren(this=_oid_of(target, inner, rewrite))
    if target == "regprocedure" and isinstance(inner, exp.Literal) and inner.is_string:
        # Computed with, it is the model's oid; a result column is still the server's name of it.
        column = node.parent if isinstance(node.parent, exp.Alias) else node
        if not isinstance(column.parent, exp.Select) or column.arg_key != "expressions":
            return exp.Paren(this=_input_oid(target, inner.this))
    return None


#: Calls answering a relation or a schema: an oid wherever a statement computes with one, and with
#: its name where it is a result column, as a cast to the type is.
_CALLS_OF_REG_TYPE = {
    "pg_filenode_relation": "regclass",
    "pg_get_replica_identity_index": "regclass",
    "pg_partition_root": "regclass",
    "regclass": "regclass",
    "to_regclass": "regclass",
    "to_regnamespace": "regnamespace",
}


def _as_cast(select: exp.Expr) -> None:
    target = select.this if isinstance(select, exp.Alias) else select
    called = _call(target)
    if called is None:
        return
    name = called[0].name.lower()
    if name == "pg_partition_ancestors":
        called[0].set("this", "pg_partition_ancestors_named")
        if select is target:
            select.replace(exp.alias_(called[1].copy(), name))
        return
    reg = _CALLS_OF_REG_TYPE.get(name)
    if reg is None:
        return
    operand = called[0].expressions[0] if name == "regclass" else called[1]
    cast_to = exp.Cast(
        this=operand.copy(), to=exp.DataType.build(reg, dialect="postgres", udt=True)
    )
    if select is target:
        select.replace(exp.alias_(cast_to, name))
    else:
        target.replace(cast_to)


def _result_regs(tree: exp.Expr) -> None:
    """A regclass or regnamespace result column is sent with its oid and its name together: the
    wire's text form is the name, its binary form the oid."""
    if not isinstance(tree, exp.Select):
        return
    for select in list(tree.selects):
        _as_cast(select)
    for select in tree.selects:
        target = select.this if isinstance(select, exp.Alias) else select
        if not isinstance(target, exp.Cast):
            continue
        reg = _reg_of(target.to)
        if reg not in _NAMED_IN_RESULT:
            continue
        # REQ-913: template -- a catalog form authored once, its holes take argument nodes
        form = (
            "CASE WHEN :oid IS NOT NULL THEN "
            f"JSONB_BUILD_OBJECT('oid', CAST(:oid AS BIGINT), 'name', {_name_form(reg)}) END"
        )
        pair = _fill(form, oid=exp.Paren(this=_oid_of(reg, target.this)))
        if select is target:
            # Unaliased, it is named as PostgreSQL names the cast: stxrelid::regclass is stxrelid.
            select.replace(exp.alias_(pair, _pg_column_name(target), quoted=True))
        else:
            target.replace(pair)


#: A string literal compared with an object identifier value is read as a name of that type, as
#: PostgreSQL coerces an unknown-typed literal to the other operand's type.
_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


def _coerce_reg_comparisons(tree: exp.Expr) -> None:
    for comparison in list(tree.find_all(*_COMPARISONS)):
        for own, other in (("this", "expression"), ("expression", "this")):
            side = comparison.args.get(own)
            literal = comparison.args.get(other)
            if (
                isinstance(side, exp.Cast)
                and _reg_of(side.to) in RESOLVED_REGS
                and isinstance(literal, exp.Literal)
                and literal.is_string
            ):
                comparison.set(other, exp.Cast(this=literal.copy(), to=side.to.copy()))


# --- the session ---------------------------------------------------------------------------------


def _typed(value: exp.Expr, pg_type: str) -> exp.Expr:
    return exp.Cast(
        this=value, to=exp.DataType.build(pg_type, dialect="postgres", udt=True, copy=False)
    )


def _name_value(text: str) -> exp.Expr:
    return _typed(exp.Literal.string(text), "name")


def _current_schemas(args: list[exp.Expr]) -> exp.Expr:
    """The search path's schemas, pg_catalog first where implicit ones are asked for."""
    if not (args and isinstance(args[0], exp.Boolean)):
        return _typed(exp.null(), "_name")  # strict: a NULL argument
    schemas = (_PG, *_SEARCH_PATH) if args[0].this else _SEARCH_PATH
    listed = exp.Array(expressions=[exp.Literal.string(schema) for schema in schemas])
    return _typed(listed, "_name")


def _current_setting(args: list[exp.Expr], settings: Mapping[str, str]) -> exp.Expr:
    """A setting of the session, never of the connection this statement runs on: a literal name
    is its value, and any other is looked up among the ones a session has."""
    if not args:
        return exp.null()
    null = strict_null("current_setting", args)  # strict: a NULL name, or a NULL missing_ok
    if null is not None:
        return null
    name = args[0]
    # current_setting(name, missing_ok): a setting no session has is NULL where missing_ok is.
    missing_ok = len(args) > 1 and _is_true(args[1])
    unknown = (
        exp.cast(exp.null(), exp.DataType.build("TEXT")) if missing_ok else exp.Literal.string("")
    )
    while isinstance(name, exp.Cast) and isinstance(name.this, exp.Literal):
        name = name.this
    if isinstance(name, exp.Literal):
        held = settings.get(name.name.lower())
        return exp.Literal.string(held) if held is not None else unknown
    return exp.Case(
        this=exp.Lower(this=name.copy()),
        ifs=[
            exp.If(this=exp.Literal.string(k), true=exp.Literal.string(v))
            for k, v in sorted(settings.items())
        ],
        default=unknown,
    )


def _is_true(value: exp.Expr) -> bool:
    """Whether ``value`` is the constant true, cast or not."""
    while isinstance(value, exp.Cast):
        value = value.this
    return isinstance(value, exp.Boolean) and bool(value.this)


#: When this server's statistics began, which nothing resets: what the two functions of the server's
#: own statistics answer (REQ-2171).
_STARTED = datetime.datetime.now(datetime.timezone.utc).isoformat()
_NEVER_RESET = frozenset(
    {"pg_stat_get_bgwriter_stat_reset_time", "pg_stat_get_checkpointer_stat_reset_time"}
)


def _time_of_day(request: CatalogRequest) -> str:
    """timeofday: the wall clock in the session's zone, which no engine is told."""
    zone = zoneinfo.ZoneInfo(request.session.get("time_zone", "UTC"))
    return datetime.datetime.now(zone).strftime("%a %b %d %H:%M:%S.%f %Y %Z")


def _set_config(args: list[exp.Expr]) -> exp.Expr:
    """set_config answers the value it set. Nothing is set: what a client sets is the session's,
    and what the catalog views read of a statement is the terminal's alone."""
    return exp.cast(args[1].copy(), "TEXT") if len(args) > 1 else exp.null()


def _session_call(name: str, args: list[exp.Expr], request: CatalogRequest) -> exp.Expr | None:
    if name in ("current_user", "session_user", "getpgusername"):
        return _name_value(request.role_id)
    if name == "current_database":
        return _name_value(request.database)
    if name == "current_schema":
        return _name_value(CURRENT_SCHEMA)
    if name == "current_schemas":
        return _current_schemas(args)
    if name == "version":
        return exp.cast(exp.Literal.string(VERSION), "TEXT")
    if name == "current_setting":
        return _current_setting(args, request.settings)
    if name == "set_config":
        return _set_config(args)
    if name == "pg_backend_pid":
        return exp.cast(exp.Literal.number(request.pid), "INTEGER")
    if name == "system_user":
        said = request.session.get("system_user")
        return exp.cast(exp.null() if said is None else exp.Literal.string(said), "TEXT")
    if name == "timeofday":
        return exp.cast(exp.Literal.string(_time_of_day(request)), "TEXT")
    if name == "pg_is_in_recovery":
        return exp.false()
    if name in ("txid_current", "pg_current_xact_id"):
        return exp.cast(exp.Literal.number(next_txid()), "BIGINT")
    if name in ("pg_postmaster_start_time", "pg_conf_load_time"):
        return exp.cast(exp.null(), "TIMESTAMPTZ")
    if name in _NEVER_RESET:
        return exp.cast(exp.Literal.string(_STARTED), "TIMESTAMPTZ")
    return None


#: The type each of the two answers a NULL argument with.
_INPUT_CALLS = {"pg_input_is_valid": "BOOLEAN", "pg_input_error_info": "TEXT"}
_INPUT_ARGUMENTS = 2

_SYNTAX_SESSION: dict[type[exp.Expr], str] = {
    exp.CurrentUser: "current_user",
    exp.SessionUser: "session_user",
    exp.CurrentDatabase: "current_database",
    exp.CurrentSchema: "current_schema",
    exp.CurrentCatalog: "current_database",
}
#: A keyword PostgreSQL reads as a function of the session, which sqlglot reads as a column.
_SESSION_COLUMNS = {"current_user", "session_user", "user", "current_catalog", "current_schema"}
_SESSION_COLUMN_CALLS = {"user": "current_user", "current_catalog": "current_database"}


def _call(node: exp.Expr) -> tuple[exp.Anonymous, exp.Expr] | None:
    """The call ``node`` is, its ``pg_catalog.`` qualifier aside, and the node holding it."""
    if (
        isinstance(node, exp.Dot)
        and isinstance(node.this, exp.Identifier)
        and node.this.name.lower() == _PG
        and isinstance(node.expression, exp.Anonymous)
    ):
        return node.expression, node
    return (node, node) if isinstance(node, exp.Anonymous) else None


def _named(value: exp.Expr, node: exp.Expr, name: str) -> exp.Expr:
    """``value`` in ``node``'s place, a result column being named for the function it was."""
    if isinstance(node.parent, exp.Select) and node.arg_key == "expressions":
        return exp.alias_(value, name)
    return value


def _reltuples(node: exp.Column, counts: Mapping[int, float]) -> exp.Expr:
    """pg_class.reltuples: an engine's statistic, which no view holds, written in where a statement
    reads it, so a statement that does not pays nothing for it."""
    oid = exp.column("oid", table=node.table)
    return exp.Case(
        this=oid,
        ifs=[
            exp.If(this=exp.Literal.number(k), true=exp.Literal.number(v))
            for k, v in sorted(counts.items())
        ],
        default=node.copy(),
    )


def _named_relation_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    """A call taking a regclass, given a name: the name is resolved as the call is read, as
    PostgreSQL reads the argument, and one naming no relation is its error."""
    if not (args and isinstance(args[0], exp.Literal) and args[0].is_string):
        return None
    if name == "setval":
        oid = exp.Paren(this=_input_oid("regclass", args[0].this))
        return exp.Anonymous(this=name, expressions=[oid, *(a.copy() for a in args[1:])])
    return None


def _input_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    """pg_input_is_valid(value, type) or pg_input_error_info(value, type): strict, and the verdict of
    a cast to the type, which is all the statement needs of its input function (REQ-2171)."""
    if name not in _INPUT_CALLS or len(args) != _INPUT_ARGUMENTS:
        return None
    value, type_name = (as_written(a) for a in args)
    if any(isinstance(a.this if isinstance(a, exp.Cast) else a, exp.Null) for a in args):
        return exp.cast(exp.null(), _INPUT_CALLS[name])
    check = input_check(value, type_name)
    if name == "pg_input_is_valid":
        return check
    message, code = input_failure(value, type_name) if isinstance(value, exp.Literal) else ("", "")
    return exp.Case(
        ifs=[exp.If(this=check, true=exp.Literal.string(record_text((None, None, None, None))))],
        default=exp.Literal.string(record_text((message, None, None, code))),
    )


def _rewriter(request: CatalogRequest, cte_names: frozenset[str]):
    extra = _surface_rows()

    @joins_kept
    def rewrite(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Table) and isinstance(node.this, (exp.Identifier, str)):
            return _addressed(node, cte_names, extra)
        if type(node) in _SYNTAX_SESSION:
            answered = _session_call(_SYNTAX_SESSION[type(node)], [], request)
            assert answered is not None
            # Named for the keyword: current_catalog is current_database(), named current_catalog.
            return _named(answered, node, _pg_column_name(node))
        if isinstance(node, exp.CurrentVersion):
            return _named(exp.cast(exp.Literal.string(VERSION), "TEXT"), node, "version")
        called = _call(node)
        if called is not None:
            call, _ = called
            name = call.name.lower()
            args = list(call.expressions)
            answered = _session_call(name, args, request)
            if answered is not None:
                return _named(answered, node, name)
            named_relation = _named_relation_call(name, args)
            if named_relation is not None:
                return named_relation
            output = _output_call(name, args, rewrite)
            if output is not None:
                return _named(output, node, name)
            input_answer = _input_call(name, args)
            return node if input_answer is None else _named(input_answer, node, name)
        if isinstance(node, exp.Cast):
            cast = _reg_cast(node, rewrite)
            return node if cast is None else _named(cast, node, _pg_column_name(node))
        if isinstance(node, exp.Column):
            column = node.name.lower()
            if (
                column == "reltuples"
                and request.reltuples
                and not isinstance(node.parent, exp.Case)
            ):
                return _named(_reltuples(node, request.reltuples), node, column)
            if column in _ROW_VERSION_COLUMNS:
                return _named(_typed(exp.Literal.number(0), "xid"), node, column)
            if not node.table and column in _SESSION_COLUMNS and not node.this.quoted:
                name = _SESSION_COLUMN_CALLS.get(column, column)
                answered = _session_call(name, [], request)
                assert answered is not None
                return _named(answered, node, column)
            qualifier = node.args.get("db")
            if qualifier is not None and qualifier.name.lower() in CATALOG_SCHEMAS:
                return exp.column(node.name, table=node.table)
        return node

    return rewrite


def _server_state(tree: exp.Expr, extra: Mapping) -> exp.Expr:
    """``tree`` with what forms leave to the session: ``provisa_next_xid()``, one id for the
    statement however many times it is named, and a relation's rows no view holds."""
    calls = [n for n in tree.find_all(exp.Anonymous) if n.name.lower() == "provisa_next_xid"]
    if calls:
        xid = next_txid()
        for call in calls:
            call.replace(exp.cast(exp.Literal.number(xid), "BIGINT"))
    views = {catalog_view_name(*r): r for r in extra}
    for table in list(tree.find_all(exp.Table)):
        if (
            (table.db or "").lower() == _META
            and table.name in views
            and table.alias.startswith("_")
        ):
            relation = views[table.name]
            put_in_place(
                table,
                exp.Subquery(
                    this=_with_rows(relation, table.name, extra[relation]),
                    alias=table.args.get("alias"),
                ),
            )
    return tree


def address(
    statement: ClientStatement, request: CatalogRequest
) -> tuple[exp.Expr, frozenset[str] | None]:
    """``statement``, a client's statement on PostgreSQL's catalog, read on its one tree
    (REQ-913), as a statement on the meta domain, and the relations it is about where it says
    (:mod:`provisa.pgwire.catalog_pin`)."""
    token = _ENUMS.set(request.enums)
    try:
        tree = _read(statement)
        if isinstance(tree, exp.Query):
            # REQ-2204: a result column is named from the statement the client wrote, before any
            # rewrite or the engine's own spelling of a call renames it.
            name_as_postgres(tree)
        read_oid_literals(tree)  # REQ-2236: oidin's error, before any function is given the oid
        _coerce_reg_comparisons(tree)
        _result_regs(tree)
        routed = tree.transform(_rewriter(request, cte_names(tree)))
        # REQ-2204: a one-column set-returning function's alias names its column on every engine;
        # a scalar function in FROM is its one row.
        routed = routed.transform(
            joins_kept(lambda node: one_column_function(node) or scalar_function_row(node) or node)
        )
        asked = asked_relations(routed)
        narrow_kinds(routed)
        return _server_state(expand(routed, request.facts), _surface_rows()), asked
    finally:
        _ENUMS.reset(token)


def addressed_statement(statement: ClientStatement, request: CatalogRequest) -> str:
    """``statement`` as :func:`address` writes it, as text."""
    return address(statement, request)[0].sql(dialect="postgres")


async def govern_addressed(tree: exp.Expr, role_id: str, request: CatalogRequest) -> "_Plan":
    """Govern a client's catalog statement, judged and addressed to the meta domain
    (:func:`address`), as any read of it (REQ-2190): row scope and column rules hold, the
    relationship guard does not (a client's join on oids is no registered relationship), and its
    terminal is told who asks."""
    from provisa.pgwire.own_statement import govern_own_statement

    token = current_request.set(request)
    try:
        return await govern_own_statement(tree, role_id)
    finally:
        current_request.reset(token)
