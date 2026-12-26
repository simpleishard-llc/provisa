# Copyright (c) 2026 Kenneth Stott
# Canary: 0c9f2b7e-5d1a-4c86-9e3f-7a40d6b8215c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read of a local SQLite file sent to the file itself answers as the engine does (REQ-1660,
amended 2026-12-23), or is the engine's.

SQLite keeps any value in any column; an engine reads a column as the type it was declared with. So
which statements SQLite answers alike is decided by the types the file declares
(:class:`Declared`, read by ``core.source_indexes``), and only what is known to answer alike is
sent: :func:`engine_keeps` follows each value of a statement to its columns and names the first
thing that is not. A column of dates, an untyped column compared or grouped by, a number with a
fraction inside a nested object (SQLite writes its digits otherwise), a function: the engine's.

A column the statement answers is written as the engine reads it (:func:`mark_declared`,
:func:`values_written`): an untyped one as its bytes, a NUMERIC one as a double, and a value its
declared type does not hold is refused, as the engine refuses it. SQLite gives JSON built in a
subquery back as text, which would put a string where an object belongs: it is read as JSON again
where it goes into another object or list (REQ-2404)."""

# Requirements: REQ-1660, REQ-2404, REQ-2444

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import sqlglot.expressions as exp

from provisa.transpiler.duckdb_keywords import DUCKDB_KEYWORDS
from provisa.transpiler.quantified_lists import COMPARISONS, compared_with, uncast

INTEGER, REAL, NUMERIC, TEXT, UNTYPED = "integer", "real", "numeric", "text", "untyped"
#: A row's place among others, which no arithmetic on it takes past what an integer holds.
_PLACE = "place"
_JSON, _ANY, _TRUTH = "json", "any", "truth"

#: The kinds that compare with one another, by each: numbers with numbers, text with text.
_CLASS = {INTEGER: "number", REAL: "number", NUMERIC: "number", _PLACE: "number", TEXT: "text"}

#: Ends the kind of a column registered as something of another class than its file declares (a date
#: kept as text). An engine compares it with a bound value as the registered type, SQLite as text.
_OTHERWISE = " registered otherwise"

#: The declared types (their length or precision cut off) an engine reads as each kind.
_DECLARED = {
    **dict.fromkeys(("INTEGER", "INT", "BIGINT", "SMALLINT", "TINYINT", "BOOLEAN"), INTEGER),
    **dict.fromkeys(("REAL", "DOUBLE", "FLOAT", "DOUBLE PRECISION"), REAL),
    **dict.fromkeys(("NUMERIC", "DECIMAL"), NUMERIC),
    **dict.fromkeys(("TEXT", "VARCHAR"), TEXT),
    **dict.fromkeys(("", "BLOB"), UNTYPED),
}

#: What SQLite's ``typeof`` says of a value each kind holds. An untyped column holds any.
_HOLDS = {
    INTEGER: ("integer",),
    REAL: ("real", "integer"),
    NUMERIC: ("real", "integer"),
    TEXT: ("text",),
}

#: SQLite takes ORDER BY inside an aggregate from this version on.
ORDERED_AGGREGATES = (3, 44)

#: What :func:`mark_declared` leaves on a column the statement answers.
_KIND = "sqlite_kind"
#: ... and on the statement: the type of each column it answers, as the engine names it.
_ANSWERS = "sqlite_answers"
_TYPES = {
    INTEGER: "BIGINT",
    _PLACE: "BIGINT",
    REAL: "DOUBLE",
    NUMERIC: "DOUBLE",
    TEXT: "VARCHAR",
    UNTYPED: "BLOB",
    _JSON: "JSON",
}


@dataclass(frozen=True)
class DeclaredTable:
    """What a SQLite file declares of one table."""

    #: Each column's kind, by its name in lower case; None for a type read by no kind here.
    kinds: Mapping[str, str | None]
    #: A column of it compares by a collation of its own.
    collated: bool = False
    #: The SQLite that reads the file takes an ORDER BY inside an aggregate.
    orders_lists: bool = False


#: What a file declares of its tables, by their names in lower case.
Declared = Mapping[str, DeclaredTable]


@dataclass(frozen=True)
class FileDeclared:
    """What a SQLite source's file declares of its tables, as one statement read it (REQ-1660)."""

    tables: Declared
    #: The source's turn it was read at: what is made by it is kept under this.
    turn: int


def collated_relations(definitions: Mapping[str, str]) -> set[str]:
    """The relations, of those a file defines by name, that may compare by a collation of their
    own: one whose definition names a collation, and a view whose definition names such a one."""
    collated = {name for name, said in definitions.items() if "COLLATE" in said.upper()}
    reached = set()
    while reached != collated:
        reached = set(collated)
        collated |= {
            name
            for name, said in definitions.items()
            if any(of.lower() in said.lower() for of in reached)
        }
    return collated


def as_registered(
    declared: Declared, registered: Mapping[str, Mapping[str, exp.DataType]]
) -> dict[str, DeclaredTable]:
    """``declared``, each column registered as something of another class than its file declares
    told apart. ``registered``: the type each registered column has, by its table's name."""
    told = dict(declared)
    for table, columns in registered.items():
        held = declared.get(table.lower())
        if held is None:
            continue
        kinds = dict(held.kinds)
        for name, to in columns.items():
            kind = kinds.get(name.lower())
            if kind in _CLASS and _CLASS[kind] != _registered_class(to):
                kinds[name.lower()] = kind + _OTHERWISE
        told[table.lower()] = replace(held, kinds=kinds)
    return told


def _registered_class(to: exp.DataType) -> str | None:
    # By its kind: ``is_type`` makes a type of every kind it is asked of, each time.
    if to.this in exp.DataType.TEXT_TYPES:
        return "text"
    if to.this in exp.DataType.NUMERIC_TYPES or to.this is exp.DataType.Type.BOOLEAN:
        return "number"
    return None


def kind_of(declared: str) -> str | None:
    """The kind of a column declared as ``declared``; None for a type the engine reads by a rule
    of its own (a date, a time)."""
    return _DECLARED.get(declared.partition("(")[0].strip().upper())


class _Engines(Exception):  # noqa: N818 -- a reason, not an error
    """Why a statement is the engine's."""


_Relation = Mapping[str, str]


class _Statement:
    """One statement read against what its file declares. ``mark``: called with each column it
    answers and the column's kind."""

    def __init__(self, declared: Declared, mark: Callable[[exp.Column, str], None] | None = None):
        self._declared = declared
        self._mark = mark
        #: The type of each column the whole statement answers.
        self.types: list[str] = []

    # -- queries -----------------------------------------------------------------------------

    _PARTS = frozenset(
        {"expressions", "from_", "joins", "where", "group", "order", "limit", "offset"}
        | {"with_", "distinct", "having"}
    )

    def query(
        self,
        query: exp.Expr,
        ctes: Mapping[str, _Relation],
        outer: tuple[dict[str, _Relation], ...] = (),
        *,
        root: bool = False,
    ) -> dict[str, str]:
        """The kind of each column ``query`` answers, by its name."""
        if not isinstance(query, exp.Select):
            raise _Engines(f"a {type(query).__name__.upper()}")
        for part, value in query.args.items():
            if value and part not in self._PARTS:
                raise _Engines(f"a SELECT's {part.strip('_').upper()}")
        with_ = query.args.get("with_")
        if with_ is not None:
            if with_.args.get("recursive"):
                raise _Engines("a recursive common table expression")
            ctes = dict(ctes)
            for cte in with_.expressions:
                if cte.args["alias"].columns:
                    raise _Engines("a common table expression that names its columns")
                if cte.alias.lower() in self._declared:
                    raise _Engines("a common table expression named as a table is")
                ctes[cte.alias.lower()] = self.query(cte.this, ctes, outer)
        relations: dict[str, _Relation] = {}
        source = query.args.get("from_")
        if source is not None:
            # The rows of a statement as they are (a row limit around it): it is what answers.
            passed_on = root and _passed_on(query)
            self._relation(source.this, relations, ctes, outer, root=passed_on)
        joins = query.args.get("joins") or []
        for join in joins:
            if join.side.upper() not in ("", "LEFT") or join.kind.upper() not in (
                "",
                "INNER",
                "CROSS",
                "OUTER",
            ):
                raise _Engines(f"a {join.side or join.kind} JOIN")
            if join.args.get("using") or join.args.get("method"):
                raise _Engines("a join by the columns' names")
            self._relation(join.this, relations, ctes, outer)
        scopes = (relations, *outer)
        for join in joins:
            if join.args.get("on") is not None:
                self._truth(join.args["on"], scopes, ctes)
        if query.args.get("where") is not None:
            self._truth(query.args["where"].this, scopes, ctes)
        distinct = query.args.get("distinct")
        if distinct is not None and distinct.args.get("on") is not None:
            raise _Engines("DISTINCT ON")
        group = query.args.get("group")
        grouped = bool(distinct) or group is not None
        answered: dict[str, str] = {}
        types: list[str] = []
        unnamed: list[tuple[exp.Expr, str]] = []
        within = self.types
        for output in query.expressions:
            if output.is_star:
                if root and not _passed_on(query):
                    raise _Engines("a star")
                types += within
                answered |= _starred(output, relations)
                continue
            value = output.unalias()
            bare = not grouped and isinstance(value, exp.Column)
            kind = self._value(value, scopes, ctes, answers=root)
            if kind == UNTYPED and not bare:
                raise _Engines("an untyped column that is not answered as it is")
            if kind == _TRUTH:
                raise _Engines("a condition read as a value")
            if isinstance(value, exp.Literal) and value.is_string:
                kind = TEXT
            if root and kind == _ANY:
                raise _Engines("a value of no type of its own")
            if root and value is output and not isinstance(value, exp.Column):
                name = _name_of(value)
                if self._mark is not None:
                    unnamed.append((output, name))
            types.append(_TYPES.get(kind.removesuffix(_OTHERWISE), kind))
            answered[output.alias_or_name.lower()] = kind
        if group is not None:
            if set(k for k, v in group.args.items() if v) - {"expressions"}:
                raise _Engines("a GROUP BY of several groupings")
            for key in group.expressions:
                self._key(key, scopes, ctes, answered)
        if query.args.get("having") is not None:
            self._truth(query.args["having"].this, scopes, ctes)
        self._order(query.args.get("order"), scopes, ctes, answered)
        for part in ("limit", "offset"):
            bound = query.args.get(part)
            if bound is not None and not isinstance(
                bound.expression, (exp.Literal, exp.Parameter, exp.Placeholder)
            ):
                raise _Engines(f"a computed {part.upper()}")
        self.types = types  # the outermost query's, read last
        for output, name in unnamed:
            output.replace(exp.alias_(output.copy(), name, quoted=True))
        return answered

    def _relation(
        self,
        relation: exp.Expr,
        relations: dict[str, _Relation],
        ctes: Mapping[str, _Relation],
        outer: tuple[dict[str, _Relation], ...],
        *,
        root: bool = False,
    ) -> None:
        alias = relation.args.get("alias")
        if isinstance(alias, exp.TableAlias) and alias.columns:
            raise _Engines("a relation whose columns are named anew")
        if any(relation.args.get(part) for part in ("joins", "pivots", "sample", "laterals")):
            raise _Engines("a sample, a pivot or a nested join")
        if isinstance(relation, exp.Subquery):
            held: _Relation = self.query(relation.this, ctes, outer, root=root)
        elif isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
            held = self._table(relation, ctes)
        else:
            raise _Engines(f"a {type(relation).__name__.upper()} read as a table")
        name = relation.alias_or_name.lower()
        if name in relations:
            raise _Engines(f"two relations named {name}")
        relations[name] = held

    def _table(self, table: exp.Table, ctes: Mapping[str, _Relation]) -> _Relation:
        name = table.name.lower()
        if not table.db and name in ctes:
            return ctes[name]
        declared = self._declared.get(name)
        if declared is None:
            raise _Engines(f"what its file declares of {table.name} is not known")
        if declared.collated:
            raise _Engines(f"a collation of its own on {table.name}")
        kinds = {
            column: f"{table.name}.{column}" if kind is None else kind
            for column, kind in declared.kinds.items()
        }
        return kinds

    # -- values ------------------------------------------------------------------------------

    def _column(self, column: exp.Column, scopes: tuple[dict[str, _Relation], ...]) -> str:
        name, table = column.name.lower(), column.table.lower()
        for relations in scopes:
            found = [
                held[name]
                for alias, held in relations.items()
                if name in held and table in ("", alias)
            ]
            if len(found) > 1:
                raise _Engines(f"column {column.name} of several relations")
            if found:
                if found[0].removesuffix(_OTHERWISE) not in (*_CLASS, UNTYPED, _JSON, _ANY):
                    raise _Engines(f"the declared type of {found[0]}")
                return found[0]
        raise _Engines(f"column {column.name}, which its file does not declare")

    def _value(
        self,
        value: exp.Expr,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
        *,
        answers: bool = False,
    ) -> str:
        """The kind of ``value``. ``answers``: it is written into the statement's answer, so a
        column in it is marked."""

        def of(inner: exp.Expr, *, answered: bool = answers) -> str:
            return self._value(inner, scopes, ctes, answers=answered)

        if isinstance(value, exp.Column):
            kind = self._column(value, scopes)
            if answers and self._mark is not None:
                stored = kind.removesuffix(_OTHERWISE)
                if stored in (*_HOLDS, UNTYPED):
                    self._mark(value, stored)
            return kind
        if isinstance(value, exp.Paren):
            return of(value.this)
        if isinstance(value, (exp.Literal, exp.Null, exp.Parameter, exp.Placeholder)):
            return _ANY
        if isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal):
            return _ANY
        if isinstance(value, exp.Cast):
            if isinstance(value.this, exp.Literal) and _is_json_cast(value):
                return _JSON
            if isinstance(value.this, (exp.Literal, exp.Null)) and _is_text(value.to):
                return TEXT
            if isinstance(value.this, exp.Null) and value.to.is_type(*exp.DataType.FLOAT_TYPES):
                return REAL
            if isinstance(value.this, exp.Null) and value.to.is_type(*exp.DataType.INTEGER_TYPES):
                return INTEGER
            raise _Engines(f"a cast to {value.to.sql('postgres')}")
        if isinstance(value, exp.Count):
            counted = value.this
            if isinstance(counted, exp.Distinct):
                kinds = [of(e, answered=False) for e in counted.expressions]
                if len(kinds) != 1 or kinds[0].removesuffix(_OTHERWISE) not in _CLASS:
                    raise _Engines("a count of distinct values of no kind it compares")
            elif not isinstance(counted, exp.Star):
                of(counted, answered=False)
            return INTEGER
        if type(value) in (exp.Min, exp.Max) and not value.expressions:
            kind = of(value.this)
            if kind.removesuffix(_OTHERWISE) not in _CLASS:
                raise _Engines("the least or greatest of values of no kind it compares")
            return kind
        if isinstance(value, exp.Window):
            return self._window(value, scopes, ctes)
        if isinstance(value, exp.JSONObject):
            return self._object(value, scopes, ctes)
        if isinstance(value, exp.JSONArrayAgg):
            return self._list(value, scopes, ctes)
        if isinstance(value, exp.Coalesce):
            return _one_kind([of(e) for e in (value.this, *value.expressions)])
        if isinstance(value, exp.Case):
            if value.this is not None:
                raise _Engines("a CASE of a value")
            for branch in value.args["ifs"]:
                self._truth(branch.this, scopes, ctes)
            said = [branch.args["true"] for branch in value.args["ifs"]]
            default = value.args.get("default")
            return _one_kind([of(e) for e in (*said, *((default,) if default else ()))])
        if isinstance(value, exp.Subquery):
            kinds = list(self.query(value.this, ctes, scopes, root=answers).values())
            if len(kinds) != 1:
                raise _Engines("a subquery of several columns read as a value")
            return kinds[0]
        if isinstance(value, exp.Sub) and {of(value.this), of(value.expression)} == {_PLACE, _ANY}:
            return _PLACE
        raise _Engines(f"{_named(value)}, which SQLite may compute otherwise")

    def _window(
        self,
        window: exp.Window,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> str:
        if type(window.this) not in _PLACES or window.args.get("spec"):
            raise _Engines("a window function other than a row's place")
        for key in window.args.get("partition_by") or []:
            self._key(key, scopes, ctes, {})
        self._order(window.args.get("order"), scopes, ctes, {})
        return _PLACE

    def _object(
        self,
        built: exp.JSONObject,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> str:
        if any(v for k, v in built.args.items() if k != "expressions"):
            raise _Engines("a JSON object with terms of its own")
        for pair in built.expressions:
            if not isinstance(pair, exp.JSONKeyValue):
                raise _Engines("a JSON object of no named members")
            self._member(pair.expression, scopes, ctes)
        return _JSON

    def _list(
        self,
        built: exp.JSONArrayAgg,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> str:
        if any(v for k, v in built.args.items() if k not in ("this", "order")):
            raise _Engines("a JSON list with terms of its own")
        listed, order = built.this, built.args.get("order")
        if isinstance(listed, exp.Order):
            listed, order = listed.this, listed
        if order is not None and not all(table.orders_lists for table in self._declared.values()):
            raise _Engines("an ordered list, which this SQLite does not make")
        self._order(order, scopes, ctes, {})
        self._member(listed, scopes, ctes)
        return _JSON

    def _member(
        self,
        value: exp.Expr,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> None:
        kind = self._value(value, scopes, ctes, answers=True).removesuffix(_OTHERWISE)
        if kind not in (INTEGER, _PLACE, TEXT, _JSON, _ANY):
            raise _Engines(f"{_AS_JSON[kind]} inside a nested object")

    # -- conditions --------------------------------------------------------------------------

    def _compared(
        self,
        value: exp.Expr,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> str:
        """What ``value`` compares with: numbers, text, or anything (a bound value)."""
        kind = self._value(value, scopes, ctes)
        if kind == _ANY:
            return _ANY
        if kind not in _CLASS:
            raise _Engines(f"a comparison of a value that is {kind}")
        return _CLASS[kind]

    def _alike(
        self,
        values: list[exp.Expr],
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> None:
        kinds = {self._compared(v, scopes, ctes) for v in values} - {_ANY}
        if len(kinds) > 1:
            raise _Engines("a comparison of text with a number")

    def _truth(
        self,
        said: exp.Expr,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
    ) -> None:
        if isinstance(said, exp.Boolean):
            return
        if isinstance(said, (exp.And, exp.Or)):
            self._truth(said.this, scopes, ctes)
            self._truth(said.expression, scopes, ctes)
        elif isinstance(said, (exp.Not, exp.Paren)):
            self._truth(said.this, scopes, ctes)
        elif isinstance(said, COMPARISONS) and (listed := _bound_list(said)) is not None:
            # Sent as the comparisons with its elements, each a bound value (bound_lists).
            self._alike([_flag(said.this), listed], scopes, ctes)
        elif isinstance(said, COMPARISONS):
            self._alike([_flag(said.this), _flag(said.expression)], scopes, ctes)
        elif isinstance(said, exp.Is) and isinstance(said.expression, exp.Null):
            self._value(said.this, scopes, ctes)
        elif isinstance(said, exp.Between):
            self._alike([said.this, said.args["low"], said.args["high"]], scopes, ctes)
        elif isinstance(said, exp.In) and not said.args.get("unnest"):
            query = said.args.get("query")
            if query is None:
                self._alike([said.this, *said.expressions], scopes, ctes)
                return
            within = query.this if isinstance(query, exp.Subquery) else query
            answered = list(self.query(within, ctes, scopes).values())
            kind = self._compared(said.this, scopes, ctes)
            if len(answered) != 1 or (
                answered[0] != _ANY and _CLASS.get(answered[0]) not in (kind, _ANY)
            ):
                raise _Engines("an IN of values of another kind")
        elif isinstance(said, exp.Exists):
            self.query(said.this, ctes, scopes)
        elif isinstance(said, exp.Coalesce):
            for either in (said.this, *said.expressions):
                self._truth(either, scopes, ctes)
        else:
            raise _Engines(f"{_named(said)}, which SQLite may decide otherwise")

    def _key(
        self,
        key: exp.Expr,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
        answered: Mapping[str, str],
    ) -> None:
        if isinstance(key, exp.Literal):
            return  # an output by its place
        if isinstance(key, exp.Column) and not key.table and key.name.lower() in answered:
            kind = answered[key.name.lower()]
        else:
            kind = self._value(key, scopes, ctes)
        if kind != _ANY and kind.removesuffix(_OTHERWISE) not in _CLASS:
            raise _Engines(f"an order or a grouping by a value that is {kind}")

    def _order(
        self,
        order: exp.Expr | None,
        scopes: tuple[dict[str, _Relation], ...],
        ctes: Mapping[str, _Relation],
        answered: Mapping[str, str],
    ) -> None:
        for ordered in order.expressions if order is not None else ():
            self._key(ordered.this, scopes, ctes, answered)


def _name_of(aggregate: exp.Expr) -> str:
    """The name the engine answers an output of no name by: SQLite would answer its text."""
    called = _NAMED.get(type(aggregate))
    of = aggregate.this
    distinct = isinstance(of, exp.Distinct) and len(of.expressions) == 1
    if distinct:
        of = of.expressions[0]
    if called == "count" and isinstance(of, exp.Star):
        return "count_star()"
    if called is None or not isinstance(of, exp.Column):
        raise _Engines("an expression of no name")
    parts = ".".join(_engine_identifier(part.name) for part in of.parts)
    return f"{called}({'DISTINCT ' if distinct else ''}{parts})"


_NAMED = {exp.Count: "count", exp.Min: "min", exp.Max: "max"}


def _engine_identifier(name: str) -> str:
    plain = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and name.lower() not in DUCKDB_KEYWORDS
    return name if plain else '"' + name.replace('"', '""') + '"'


def _passed_on(query: exp.Select) -> bool:
    """Whether ``query`` answers the rows of the one statement it reads as they are."""
    source = query.args.get("from_")
    return (
        [type(output) for output in query.expressions] == [exp.Star]
        and not query.args.get("joins")
        and not query.args.get("distinct")
        and not query.args.get("group")
        and source is not None
        and isinstance(source.this, exp.Subquery)
    )


def _starred(star: exp.Expr, relations: Mapping[str, _Relation]) -> dict[str, str]:
    """The columns ``star`` (``*``, or ``t.*``) answers of ``relations``."""
    if any(star.args.get(part) for part in ("except_", "replace", "rename")):
        raise _Engines("a star with terms of its own")
    of = star.args.get("table")
    answered: dict[str, str] = {}
    for alias, held in relations.items():
        if of is not None and of.name.lower() != alias:
            continue
        if not answered.keys().isdisjoint(held):
            raise _Engines("a star of two columns of one name")
        answered |= held
    return answered


_PLACES = (exp.RowNumber, exp.Rank, exp.DenseRank)

_AS_JSON = {
    REAL: "a number with a fraction",
    NUMERIC: "a number with a fraction",
    UNTYPED: "an untyped column",
    _TRUTH: "a condition",
}


def _bound_list(comparison: exp.Expr) -> exp.Expr | None:
    """The bound list ``comparison`` is with ANY or ALL of; None for any other comparison."""
    compared = compared_with(comparison)
    if compared is None:
        return None
    held = uncast(compared[1])
    return held if isinstance(held, exp.Parameter) else None


def _flag(value: exp.Expr) -> exp.Expr:
    # TRUE and FALSE are 1 and 0 on both, beside a column that holds them.
    return exp.Literal.number(1) if isinstance(value, exp.Boolean) else value


def _named(node: exp.Expr) -> str:
    if isinstance(node, exp.Anonymous):
        return f"{node.name.lower()}()"
    return node.sql_name().lower() + "()" if isinstance(node, exp.Func) else type(node).__name__


def _one_kind(kinds: list[str]) -> str:
    known = set(kinds) - {_ANY}
    if len(known) > 1:
        raise _Engines("a value of one kind or another")
    return known.pop() if known else _ANY


def _is_json_cast(value: exp.Expr) -> bool:
    return isinstance(value, exp.Cast) and value.to.is_type(
        exp.DataType.Type.JSON, exp.DataType.Type.JSONB
    )


def _is_text(to: exp.DataType) -> bool:
    return to.is_type(exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR) and not to.expressions


def engine_keeps(tree: exp.Expr, declared: Declared) -> str | None:
    """Why the read ``tree`` (PostgreSQL's dialect, in the file's own names) is the engine's; None
    where the file answers it as the engine does. The tree is read, never changed. The reason
    turns on no literal's value: a route is kept for every statement of one shape."""
    try:
        _Statement(declared).query(tree, {}, root=True)
    except _Engines as why:
        return str(why)
    return None


def mark_declared(tree: exp.Expr, declared: Declared) -> exp.Expr:
    """``tree``, one :func:`engine_keeps` keeps nothing of, with each column it answers holding how
    the engine reads it, in place."""
    if not declared:
        return tree

    def mark(column: exp.Column, kind: str) -> None:
        column.meta[_KIND] = kind

    try:
        statement = _Statement(declared, mark)
        statement.query(tree, {}, root=True)
    except _Engines as why:
        raise ValueError(f"a SQLite file was sent a statement of the engine's: {why}") from why
    tree.meta[_ANSWERS] = statement.types
    return tree


def answered_types(lowered: exp.Expr | None) -> list[str] | None:
    """The type of each column a marked statement answers, from the tree it was lowered to; None
    for one that was not marked."""
    return None if lowered is None else lowered.meta.get(_ANSWERS)


# -- the statement SQLite is sent ------------------------------------------------------------------


def values_written(tree: exp.Expr) -> exp.Expr:
    """``tree`` with its JSON kept JSON and its marked columns written as the engine reads them,
    in place."""
    _json_kept(tree)
    for column in [c for c in tree.find_all(exp.Column) if _KIND in c.meta]:
        kind = column.meta.pop(_KIND)
        written = _as_declared(column.copy(), kind)
        parent = column.parent
        output = parent if isinstance(parent, exp.Alias) else column
        if isinstance(output.parent, exp.Select) and output.arg_key == "expressions":
            _ordered_by_column(output.parent, output.alias_or_name, column)
        if isinstance(parent, exp.Select) and column.arg_key == "expressions":
            written = exp.alias_(written, column.name, quoted=True)
        column.replace(written)
    return tree


def _ordered_by_column(select: exp.Select, name: str, column: exp.Column) -> None:
    """``select``'s order by the output ``name`` made one by the ``column`` it answers: SQLite
    walks an index in the order of a column, and sorts by what the output is written as."""
    order = select.args.get("order")
    if order is None:
        return
    by = column.copy()
    by.meta.pop(_KIND, None)
    if not by.table:
        read = _read_by(select)
        if len(read) != 1:
            return
        by.set("table", exp.to_identifier(read[0].alias_or_name, quoted=True))
    for key in [k for k in order.find_all(exp.Column) if not k.table and k.name == name]:
        key.replace(by.copy())


def _as_declared(column: exp.Column, kind: str) -> exp.Expr:
    if kind == UNTYPED:
        return exp.cast(column, exp.DataType.Type.BLOB)
    held = exp.In(
        this=exp.Anonymous(this="typeof", expressions=[column.copy()]),
        expressions=[exp.Literal.string(t) for t in (*_HOLDS[kind], "null")],
    )
    # SQLite raises no error of a statement's own outside a trigger; a path that is none does.
    refused = exp.Anonymous(
        this="json_extract",
        expressions=[
            exp.Literal.string("{}"),
            exp.Literal.string(f"a value in column {column.name} is not {kind}"),
        ],
    )
    value: exp.Expr = column
    if kind == NUMERIC:
        value = exp.Cast(this=column, to=exp.DataType(this=exp.DataType.Type.DOUBLE))
    return exp.Case(ifs=[exp.If(this=held, true=value)], default=refused)


def _json_kept(tree: exp.Expr) -> None:
    """JSON read from a relation goes into an object or a list as JSON, and a JSON literal is
    one: SQLite passes a relation's JSON on as text, and has no JSON type to cast to."""
    members = [pair.expression for pair in tree.find_all(exp.JSONKeyValue)]
    for built in tree.find_all(exp.JSONArrayAgg):
        members.append(built.this.this if isinstance(built.this, exp.Order) else built.this)
    # Found before one is wrapped: what a wrap holds is JSON all the same.
    for member in [m for m in members if _is_json(m) and not _is_built(m)]:
        read = exp.Anonymous(this="json", expressions=[])
        member.replace(read)
        read.append("expressions", member)
    for cast in [c for c in tree.find_all(exp.Cast) if _is_json_cast(c)]:
        if isinstance(cast.this, exp.Literal):
            cast.replace(exp.Anonymous(this="json", expressions=[cast.this.copy()]))


def _is_built(value: exp.Expr) -> bool:
    return isinstance(value, (exp.JSONObject, exp.JSONArrayAgg))


def _is_json(value: exp.Expr) -> bool:
    """Whether ``value`` is JSON the statement built, followed by name to where it was."""
    if _is_built(value) or _is_json_cast(value):
        return True
    if isinstance(value, exp.Paren):
        return _is_json(value.this)
    if isinstance(value, exp.Coalesce):
        return any(_is_json(e) for e in (value.this, *value.expressions))
    if isinstance(value, exp.Subquery):
        query = value.this
        return isinstance(query, exp.Select) and any(
            _is_json(e.unalias()) for e in query.expressions
        )
    if not isinstance(value, exp.Column):
        return False
    select = value.find_ancestor(exp.Select)
    while select is not None:
        for relation in _read_by(select):
            if value.table and relation.alias_or_name != value.table:
                continue
            query = _query_of(relation)
            for output in query.expressions if isinstance(query, exp.Select) else ():
                if output.alias_or_name == value.name:
                    return _is_json(output.unalias())
        select = select.find_ancestor(exp.Select)
    return False


def _read_by(select: exp.Select) -> list[exp.Expr]:
    source = select.args.get("from_")
    joined = [join.this for join in select.args.get("joins") or []]
    return joined if source is None else [source.this, *joined]


def _query_of(relation: exp.Expr) -> exp.Expr | None:
    if isinstance(relation, exp.Subquery):
        return relation.this
    if not isinstance(relation, exp.Table) or relation.db:
        return None
    from provisa.transpiler.null_order import cte_of

    cte = cte_of(relation)
    return None if cte is None else cte.this
