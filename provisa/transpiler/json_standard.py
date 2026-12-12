# Copyright (c) 2026 Kenneth Stott
# Canary: 7178f27c-37f7-4b30-b9d4-69df5c114a2f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SQL standard's JSON query functions -- JSON_VALUE, JSON_QUERY, JSON_EXISTS -- read, and
written for each backend from one table (REQ-2320).

sqlglot reads them without PASSING, wrappers or behaviours and writes them as they stand, and each
engine means something of its own by the name: DuckDB's ``json_value`` answers the JSON text of a
string, quotes and all, and Trino's takes the JSON as text. :data:`RULES` holds each function's
form on each backend that answers as PostgreSQL 17 does:

* PostgreSQL and DuckDB run the path through PostgreSQL's ``jsonb_path_*`` functions (DuckDB's are
  provisa.federation.duckdb_pg_jsonpath's), so a PostgreSQL before 17 answers them too;
* Trino has the standard's functions, over the JSON's text.

A backend with no row, or a clause a row has no form of, is refused by name. PostgreSQL's
operators and ``jsonb_*`` functions are the same operations by other names: their forms are
``pg_forms_json``'s and the polyfill grid's."""

# Requirements: REQ-2320, REQ-1965

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.trino import Trino

from provisa.transpiler.form_templates import fill
from provisa.transpiler.sqlglot_nodes import (
    SqlJsonCall,
    SqlJsonExists,
    SqlJsonQuery,
    SqlJsonValue,
)

# ---- read ------------------------------------------------------------------------------------

#: The words of each clause, as PostgreSQL's grammar spells them, the longest first.
_WRAPPERS = (
    "WITHOUT ARRAY WRAPPER",
    "WITHOUT WRAPPER",
    "WITH CONDITIONAL ARRAY WRAPPER",
    "WITH CONDITIONAL WRAPPER",
    "WITH UNCONDITIONAL ARRAY WRAPPER",
    "WITH UNCONDITIONAL WRAPPER",
    "WITH ARRAY WRAPPER",
    "WITH WRAPPER",
)
_QUOTES = tuple(
    f"{kept} QUOTES{on}" for kept in ("KEEP", "OMIT") for on in (" ON SCALAR STRING", "")
)
_BEHAVIOURS = ("ERROR", "NULL", "TRUE", "FALSE", "UNKNOWN", "EMPTY ARRAY", "EMPTY OBJECT", "EMPTY")


def _words(self: Any, spellings: tuple[str, ...], after: tuple[str, ...] = ()) -> exp.Var | None:
    """The first of ``spellings`` the statement writes here (followed by ``after``), consumed."""
    for spelling in spellings:
        if self._match_text_seq(*spelling.split(), *after):
            return exp.Var(this=spelling)
    return None


def _behaviour(self: Any, when: str) -> exp.Expr | None:
    """``<behaviour> ON EMPTY`` or ``ON ERROR``, or None where the statement says none here."""
    said = _words(self, _BEHAVIOURS, ("ON", when))
    if said is not None:
        return said
    start = self._index
    if not self._match_text_seq("DEFAULT"):
        return None
    value = self._parse_bitwise()
    if self._match_text_seq("ON", when):
        return value
    self._retreat(start)
    return None


def _passed(self: Any) -> exp.Expr:
    value = self._parse_bitwise()
    if not self._match_text_seq("AS"):
        self.raise_error("PASSING: expected AS and the variable's name")
    return self.expression(exp.Alias(this=value, alias=self._parse_id_var()))


def _parser(kind: type[SqlJsonCall]) -> Callable[[Any], exp.Expr]:
    def parse(self: Any) -> exp.Expr:
        value = self._parse_bitwise()
        self._match_text_seq("FORMAT", "JSON")
        if not self._match_text_seq(","):
            self.raise_error(f"{kind.sql_name()}: expected a path")
        path = self._parse_bitwise()
        passing = self._parse_csv(lambda: _passed(self)) if self._match_text_seq("PASSING") else []
        to = self._parse_types() if self._match_text_seq("RETURNING") else None
        wrapper = _words(self, _WRAPPERS)
        quotes = _words(self, _QUOTES)
        return self.expression(
            kind(
                this=value,
                path=path,
                passing=passing,
                to=to,
                wrapper=wrapper,
                quotes=quotes,
                on_empty=_behaviour(self, "EMPTY"),
                on_error=_behaviour(self, "ERROR"),
            )
        )

    return parse


# ---- written, as the standard writes them ------------------------------------------------------


def _said_behaviour(self: Any, behaviour: exp.Expr | None, when: str) -> str:
    if behaviour is None:
        return ""
    said = behaviour.name if isinstance(behaviour, exp.Var) else f"DEFAULT {self.sql(behaviour)}"
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f" {said} ON {when}"


def _call_sql(self: Any, e: SqlJsonCall) -> str:
    # Quoted: the standard folds a bare name, and the path names the variable in its own case.
    passing = ", ".join(
        # REQ-913: writer a dialect generator writes this node once at final emission
        f"{self.sql(p, 'this')} AS {self.sql(exp.to_identifier(p.alias, quoted=True))}"
        for p in e.args.get("passing") or []
    )
    clauses = [
        # REQ-913: writer a dialect generator writes this node once at final emission
        f" PASSING {passing}" if passing else "",
        # REQ-913: writer a dialect generator writes this node once at final emission
        f" RETURNING {self.sql(e, 'to')}" if e.args.get("to") else "",
        *(f" {e.args[clause].name}" for clause in ("wrapper", "quotes") if e.args.get(clause)),
        _said_behaviour(self, e.args.get("on_empty"), "EMPTY"),
        _said_behaviour(self, e.args.get("on_error"), "ERROR"),
    ]
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"{e.sql_name()}({self.sql(e, 'this')}, {self.sql(e, 'path')}{''.join(clauses)})"


_KINDS: tuple[type[SqlJsonCall], ...] = (SqlJsonValue, SqlJsonQuery, SqlJsonExists)


def install() -> None:
    """Teach PostgreSQL's dialect the syntax, and Trino's, whose own it is, to write it. The
    FUNCTION_PARSERS table is replaced rather than changed (``xml_syntax.install``)."""
    Postgres.Parser.FUNCTION_PARSERS = {
        **Postgres.Parser.FUNCTION_PARSERS,
        **{kind.sql_name(): _parser(kind) for kind in _KINDS},
    }
    for dialect in (Postgres, Trino):
        for kind in _KINDS:
            dialect.Generator.TRANSFORMS[kind] = _call_sql


# ---- each backend's form -----------------------------------------------------------------------


class NoForm(ValueError):
    """The backend's row has no form of the call, or there is no row."""


def _behaviour_value(call: SqlJsonCall, when: str) -> exp.Expr:
    """What the call answers ``when`` (on_empty, on_error): NULL unless it says a DEFAULT."""
    behaviour = call.args.get(when)
    if behaviour is None or (isinstance(behaviour, exp.Var) and behaviour.name == "NULL"):
        return exp.null()
    if isinstance(behaviour, exp.Var):
        raise NoForm(behaviour.name)  # ERROR, or an empty container
    return behaviour.copy()


def _variables(call: SqlJsonCall) -> exp.Expr:
    """The PASSING variables as jsonb_path_*'s object of them."""
    passing = call.args.get("passing") or []
    if not passing:
        return exp.Literal.string("{}")
    pairs: list[exp.Expr] = []
    for variable in passing:
        pairs += [exp.Literal.string(variable.alias), variable.this.copy()]
    return exp.Anonymous(this="jsonb_build_object", expressions=pairs)


def _path(call: SqlJsonCall) -> exp.Expr:
    path = call.args["path"]
    literal = isinstance(path, exp.Literal)
    # A path computed by the statement is text, which jsonb_path_* does not take uncast.
    return path.copy() if literal else exp.cast(path.copy(), "jsonpath", dialect="postgres")


def _context(call: SqlJsonCall) -> exp.Expr:
    return exp.cast(call.this.copy(), "JSONB", dialect="postgres")


def _items(call: SqlJsonCall) -> exp.Expr:
    """What the path reads, as a JSON array; nothing where the path fails on the value, as the
    standard's NULL ON ERROR reads it."""
    return exp.Anonymous(
        this="jsonb_path_query_array",
        expressions=[_context(call), _path(call), _variables(call), exp.true()],
    )


@dataclass(frozen=True)
class _Items:
    """How a backend reads the array ``__items`` of what a path reads: whether it holds none and
    whether several, the first one's kind as ``jsonb_typeof`` names it, the first as text and as
    JSON."""

    none: str
    several: str
    kind: str
    text: str
    json: str


_ITEMS = {
    "postgres": _Items(
        "jsonb_array_length(__items) = 0",
        "jsonb_array_length(__items) > 1",
        "jsonb_typeof((__items -> 0))",
        "__items ->> 0",
        "__items -> 0",
    ),
    "duckdb": _Items(
        "(__items IS NOT NULL AND json_type(__items, '$[0]') IS NULL)",
        "json_type(__items, '$[1]') IS NOT NULL",
        "lower(json_type(__items, '$[0]'))",
        "json_extract_string(__items, '$[0]')",
        "json_extract(__items, '$[0]')",
    ),
}
_INTEGERS = tuple(exp.DataType.INTEGER_TYPES)
_IS_TEXT = (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)


def _digits_alone(scalar: exp.Expr, to: exp.DataType, dialect: str) -> exp.Expr:
    """``scalar`` where an integer ``to`` reads it: PostgreSQL reads the text of one, so a number
    with a fraction is none, where DuckDB's cast of a text rounds it."""
    if dialect == "postgres" or not to.is_type(*_INTEGERS):
        return scalar
    return fill(
        "CASE WHEN regexp_full_match(__scalar, '\\s*[-+]?[0-9]+\\s*') THEN __scalar END",
        scalar=scalar,
        dialect=dialect,
    )


def _value_by_path(call: SqlJsonCall, dialect: str) -> exp.Expr:
    """JSON_VALUE: the one item, a scalar, cast to its type; ON EMPTY's value where the path reads
    nothing, ON ERROR's where it reads several items or a container, or the cast fails."""
    empty, error = _behaviour_value(call, "on_empty"), _behaviour_value(call, "on_error")
    items, read = _items(call), _ITEMS[dialect]
    to = call.args.get("to")
    scalar = fill(read.text, items=items, dialect=dialect)
    if to is not None and not (to.this in _IS_TEXT and not to.expressions):
        scalar = exp.TryCast(this=_digits_alone(scalar, to, dialect), to=to.copy())
    if isinstance(empty, exp.Null) and isinstance(error, exp.Null):
        # REQ-913: template a form of this module's constants, its holes taking nodes
        form = (
            f"CASE WHEN NOT {read.several} AND {read.kind} NOT IN ('object', 'array') "
            "THEN __scalar END"
        )
    else:
        # REQ-913: template a form of this module's constants, its holes taking nodes
        form = (
            f"CASE WHEN {read.none} THEN __empty "
            f"WHEN {read.several} OR {read.kind} IN ('object', 'array') THEN __error "
            f"WHEN {read.kind} <> 'null' THEN COALESCE(__scalar, __error) END"
        )
    return fill(form, items=items, scalar=scalar, empty=empty, error=error, dialect=dialect)


def _query_by_path(call: SqlJsonCall, dialect: str) -> exp.Expr:
    """JSON_QUERY: the one item as JSON; every item in an array WITH WRAPPER; NULL for nothing."""
    for when in ("on_empty", "on_error"):
        if not isinstance(_behaviour_value(call, when), exp.Null):
            raise NoForm("DEFAULT")
    quotes, wrapper = call.args.get("quotes"), call.args.get("wrapper")
    if quotes is not None and quotes.name.startswith("OMIT"):
        raise NoForm(quotes.name)
    if wrapper is not None and "CONDITIONAL" in wrapper.name.split():
        raise NoForm(wrapper.name)
    wrapped = wrapper is not None and wrapper.name.startswith("WITH ")
    read = _ITEMS[dialect]
    # REQ-913: template a form of this module's constants, its holes taking nodes
    form = (
        f"CASE WHEN NOT {read.none} THEN __items END"
        if wrapped
        else f"CASE WHEN NOT {read.several} THEN {read.json} END"
    )
    answer = fill(form, items=_items(call), dialect=dialect)
    to = call.args.get("to")
    if to is None or to.is_type("json", "jsonb"):
        return answer
    if to.this in _IS_TEXT and not to.expressions:
        return exp.cast(answer, "TEXT")
    raise NoForm("RETURNING")


def _exists_by_path(call: SqlJsonCall, dialect: str) -> exp.Expr:
    """JSON_EXISTS: FALSE where the path fails on the value, unless ON ERROR says otherwise."""
    behaviour = call.args.get("on_error")
    said = "FALSE" if behaviour is None else behaviour.name
    if said not in ("TRUE", "FALSE", "UNKNOWN"):
        raise NoForm(said)
    found = exp.Anonymous(
        this="jsonb_path_exists",
        expressions=[_context(call), _path(call), _variables(call), exp.true()],
    )
    if said == "UNKNOWN":
        return found
    return fill(
        "CASE WHEN NOT __value IS NULL THEN COALESCE(__found, __said) END",
        value=call.this,
        found=found,
        said=exp.Boolean(this=said == "TRUE"),
    )


#: A function's form on a backend: the call and the backend's dialect to the expression.
Form = Callable[[SqlJsonCall, str], exp.Expr]


def _by_postgres(form: Form) -> Form:
    """``form``, or the call as it stands where it has none: PostgreSQL 17 has the functions."""

    def written(call: SqlJsonCall, dialect: str) -> exp.Expr:
        try:
            return form(call, dialect)
        except NoForm:
            return call

    return written


def _trino_integer(call: SqlJsonCall, to: exp.DataType) -> exp.Expr:
    """JSON_VALUE as an integer, of the scalar's text as PostgreSQL reads it: Trino's own rounds a
    number with a fraction."""
    if not isinstance(_behaviour_value(call, "on_error"), exp.Null):
        raise NoForm("DEFAULT ... ON ERROR")  # what the text's cast refuses is not Trino's error
    empty = _behaviour_value(call, "on_empty")
    if not isinstance(empty, exp.Null):
        call.set("on_empty", exp.cast(empty, "TEXT"))
    call.set("to", None)
    return exp.TryCast(this=call, to=to.copy())


_MODE = re.compile(r"\s*(?:lax|strict)\b")


def _by_trino(call: SqlJsonCall, dialect: str) -> exp.Expr:
    """Trino's own function, over the JSON's text; its JSON_QUERY answers text, read back as
    JSON. Trino takes a path only as a literal, and only one that states its mode: one that states
    none is ``lax``, as PostgreSQL reads it."""
    del dialect
    if not isinstance(call.args["path"], exp.Literal):
        raise NoForm("a path that is no literal")
    if isinstance(call, SqlJsonQuery) and not isinstance(
        call.args.get("on_empty") or call.args.get("on_error") or exp.Var(this="NULL"), exp.Var
    ):
        raise NoForm("DEFAULT")
    written = call.copy()
    path = written.args["path"].name
    if not _MODE.match(path):
        # REQ-913: literal the text of a path, which is a value of the statement
        written.set("path", exp.Literal.string(f"lax {path}"))
    value = written.this.unnest()
    inner = value.this if isinstance(value, exp.Cast) and value.is_type("json", "jsonb") else value
    if isinstance(inner, exp.Literal):
        written.set("this", inner)
    else:
        written.set("this", exp.Anonymous(this="json_format", expressions=[written.this]))
    to = written.args.get("to")
    if isinstance(call, SqlJsonValue) and to is not None and to.is_type(*_INTEGERS):
        return _trino_integer(written, to)
    if not isinstance(call, SqlJsonQuery):
        return written
    if to is not None and to.this in _IS_TEXT:
        return written
    if to is not None and not to.is_type("json", "jsonb"):
        raise NoForm("RETURNING")
    written.set("to", None)
    return exp.ParseJSON(this=written)


_BY_PATH: Mapping[type[SqlJsonCall], Form] = {
    SqlJsonValue: _value_by_path,
    SqlJsonQuery: _query_by_path,
    SqlJsonExists: _exists_by_path,
}

#: (function, backend) -> its form there. A backend with no row has no verified form: the call is
#: refused by name.
RULES: Mapping[tuple[type[SqlJsonCall], str], Form] = {
    **{(kind, "postgres"): _by_postgres(form) for kind, form in _BY_PATH.items()},
    **{(kind, "duckdb"): form for kind, form in _BY_PATH.items()},
    **{(kind, "trino"): _by_trino for kind in _KINDS},
}


def resolved(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text) with each standard JSON query function in ``dialect``'s form,
    in place; refused by name where it has none."""
    if "json_" not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    # The innermost first: a call's value may hold another.
    for call in reversed(list(tree.find_all(SqlJsonCall, bfs=False))):
        rule = RULES.get((type(call), dialect))
        name = call.sql_name().lower()
        try:
            if rule is None:
                raise NoForm(name)
            written = rule(call, dialect)
        except NoForm:
            from provisa.transpiler.function_macros import FunctionRefused

            raise FunctionRefused(name, dialect) from None
        if written is call:
            continue
        if isinstance(call.parent, exp.Select) and call.arg_key == "expressions":
            written = exp.alias_(written, name)  # PostgreSQL names the column for the function
        if call is tree:
            return written
        call.replace(written)
    return tree


install()
