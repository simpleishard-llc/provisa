# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1f0e52-6d3b-4a97-b1c4-5e90a7d2f836
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The names a stored view's computed columns are stored under (REQ-2131).

An engine names a computed select item that says no alias in its own way: by the column it holds, by
the function as the engine calls it, or by the item's text. A view read from its stored rows has each
such item named once, on its definition as parsed and before anything writes that as text
(:func:`stored_names`). The build and the reader's rules both take that one result: the rules read
the definition with the names as aliases (:attr:`StoredNames.text`), and the build runs it with them
(:func:`built_by_name`).

A name an alias would hide a column by -- ClickHouse reads an alias in WHERE and HAVING, PostgreSQL
an output's name in ORDER BY -- is given outside the statement by the build, which so stores the rows
the definition says."""

# Requirements: REQ-039, REQ-2131

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from provisa.compiler.cte_utils import cte_in_scope, relations_of
from provisa.compiler.result_shape import NAMED_AROUND
from provisa.core.domain_policy import trusted_mark
from provisa.mv.item_columns import gives_one_column


def expands_items(read_sources: Collection[str], state: Any) -> bool:
    """Whether a build that reads ``read_sources`` may run on an engine that makes several columns
    of one item: on any but PostgreSQL, the engine and each source it reads (one read whole at its
    source is built there, REQ-2108). So too where what it reads is not known yet."""
    engine = state.federation_engine
    if engine is None or engine.dialect != "postgres" or not read_sources:
        return True
    return any(state.source_dialects.get(source) != "postgres" for source in read_sources)


#: The meta key of an alias :func:`named_items` gave.
_GIVEN = trusted_mark("provisa_name_given")  # REQ-039: keyed, as every trusted mark is

#: What Provisa's own forms name a column on an engine, where PostgreSQL's name is another: a
#: range's constructor is written as a CASE there, a money's arithmetic as a numeric's.
_OF_A_FORM = frozenset(
    {"case", "make_interval_fields", "money_bytes", "money_input", "money_words", "numeric"}
)
_PLAIN = re.compile(r"[^\W\d][\w$]*")


def named_items(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    expands: bool = True,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The definition ``tree``, each computed item of every SELECT in it that says no alias given,
    in place, the name an engine is taken to give it: PostgreSQL's name of it, and, for a later item
    of that name, the name with a number. A name the definition itself gives is never avoided: an
    engine may store either of the two under it. For a view an engine names the items of itself; one
    read from its stored rows is named by :func:`stored_names`.

    Left as they are: a column, a star, an item that may be several columns
    (``item_columns.gives_one_column``), a call of one of the column ``transforms``, which names
    its own, and the whole of a definition built on PostgreSQL alone (not ``expands``), which gives
    each item its name itself and stores no two columns of one."""
    if not expands:
        return tree
    called = {name.lower() for name in transforms}
    for select in list(tree.find_all(exp.Select)):
        said: Counter[str] = Counter()
        for item in list(select.expressions):
            if _named(item) or not gives_one_column(item):
                continue
            if isinstance(item, exp.Anonymous) and item.name.lower() in called:
                continue
            name = _name_of(item)
            before = said[name.casefold()]
            said[name.casefold()] += 1
            alias = exp.Alias(
                alias=exp.to_identifier(f"{name}_{before}" if before else name, quoted=True)
            )
            alias.meta[_GIVEN] = True
            item.replace(alias)
            alias.set("this", item)
    return tree


def name_given(item: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the alias of ``item`` is one :func:`named_items` gave it."""
    return bool(item.meta.get(_GIVEN))


def name_passed_up(item: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the alias of ``item`` is the name of the column whose value the item is, so that it
    names no other value."""
    held = item
    while True:
        if isinstance(held, exp.Subquery) and isinstance(held.this, exp.Select):
            held = held.this.expressions[0]
        elif isinstance(held, (exp.Paren, exp.Cast, exp.Collate, exp.Subquery, exp.Alias)):
            held = held.this
        else:
            break
    return (
        isinstance(item, exp.Alias)
        and isinstance(held, exp.Column)
        and held.name.casefold() == item.alias.casefold()
    )


def may_be_an_engine_s(name: str) -> bool:
    """Whether an engine may call a computed item it is told no name of ``name``, though
    PostgreSQL's name of the item is another: by its text, which is no plain word, or as a form of
    it is called."""
    return _PLAIN.fullmatch(name) is None or name.lower() in _OF_A_FORM


def _named(item: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``item`` says its name: a column, a star, or an item with an alias, which a query in
    parentheses holds itself."""
    if isinstance(item, exp.Subquery):
        return bool(item.args.get("alias"))
    return isinstance(item, (exp.Alias, exp.Aliases, exp.Column, exp.Star))


def _name_of(item: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """PostgreSQL's name of the computed ``item``, an unquoted name in it folded."""
    from provisa.transpiler.function_macros import column_name  # noqa: PLC0415

    folded = item.copy()
    for identifier in folded.find_all(exp.Identifier):
        if not identifier.quoted:
            identifier.set("this", identifier.name.lower())
    return column_name(folded)


# --- a view read from its stored rows ---------------------------------------------------------------

#: The longest name PostgreSQL keeps whole, in bytes.
_LONGEST = 63
#: The name of the definition where its columns are named outside it, and of its column at a place.
_WITHIN, _AT = NAMED_AROUND, "__provisa_at_{}"
#: The meta key of a select's place among those of the definition, while its items are named.
_PLACE = trusted_mark("provisa_place")  # REQ-039: keyed

#: The names a relation of the model has its columns by, published and stored; None: not known.
ColumnsOf = Callable[[exp.Table], Collection[str] | None]


@dataclass(frozen=True)
class _Given:
    """The names given to the items of one select, by their places. ``outside``: they are given
    outside the query whose columns the select names."""

    names: Mapping[int, str]
    outside: bool


@dataclass(frozen=True)
class StoredNames:
    """What :func:`stored_names` finds. ``text``: the definition with each name given as an alias,
    as PostgreSQL's SQL, which the reader's rules read. ``given``: the names, by the place of each
    select among those of the definition (``exp.Expr.find_all``)."""

    text: str
    given: Mapping[int, _Given]

    @property
    def said(self) -> str:
        """The names given, as one text: rows stored under others are of another definition."""
        return repr([(at, sorted(g.names.items())) for at, g in sorted(self.given.items())])


def _key(name: str) -> str:
    """One key for every spelling an engine may take for one name: letter case aside, cut where
    PostgreSQL cuts it."""
    return name.encode()[:_LONGEST].decode(errors="ignore").casefold()


def stored_names(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Mapping[str, Mapping[str, Any]],
    columns_of: ColumnsOf,
) -> StoredNames | None:
    """The names given to the computed items of the definition ``tree`` (read by
    ``sql_validator.READ``, never changed) that say none; None where every item says its own.

    Named are the items of each select whose columns are read by their names: the definition's own,
    a CTE's and a derived table's, the first branch's of a set operation (each branch's, BY NAME). A
    query read as a value has none. A name is PostgreSQL's name of the item, with the first number
    that makes it no name the select already has (``columns_of``: those a star gives): a column the
    author named keeps its name and its value.

    Left unnamed is an item that may be several columns (``item_columns.gives_one_column``) and a
    call of one of the column ``transforms``, which names its own columns."""
    from provisa.compiler.sql_validator import as_postgres  # noqa: PLC0415

    named = tree.copy()
    for at, select in enumerate(named.find_all(exp.Select)):
        select.meta[_PLACE] = at
    named = as_postgres(named)
    outputs = {name.lower(): t["output_columns"] for name, t in transforms.items()}
    transformed = {name: [c["name"] for c in held] for name, held in outputs.items()}
    given: dict[int, _Given] = {}
    for body in _bodies(named):
        firsts = list(_firsts(body.query))
        for select in firsts:
            found = _names_in(
                select, transformed, columns_of, placed=body.placed and len(firsts) == 1
            )
            if found.names:
                given[select.meta[_PLACE]] = found
                for at, name in found.names.items():
                    _alias(select.expressions[at], name)
    if not given:
        return None
    # Function names as written: a column transform is matched by its registered name.
    return StoredNames(named.sql(dialect="postgres", normalize_functions=False), given)


def built_by_name(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    named: StoredNames,
    transforms: Collection[str],
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The definition ``tree`` ``named`` was found in, changed in place to give its items those
    names: the statement a build runs. An item is given its name as an alias, or, where that would
    hide a column, outside the query, which stays as written: by the column list of a CTE, else by
    a select over the query."""
    selects = dict(enumerate(tree.find_all(exp.Select)))
    called = {name.lower() for name in transforms}
    outside: list[tuple[_Body, _Given]] = []
    places = {id(select): at for at, select in selects.items()}
    for body in list(_bodies(tree)):
        for select in _firsts(body.query):
            found = named.given.get(places[id(select)])
            if found is None:
                continue
            if found.outside:
                outside.append((body, found))
                continue
            for at, name in found.names.items():
                _alias(select.expressions[at], name)
    for body, found in outside:
        query = body.query
        items = next(_firsts(query)).expressions
        if isinstance(body.holder, exp.CTE):
            body.holder.args["alias"].set(
                "columns", [_said_or_given(item, found, at) for at, item in enumerate(items)]
            )
            continue
        around = _around(query, found, called)
        if body.holder is None:
            tree = around
        else:
            body.holder.set("this", around)
    return tree


@dataclass(frozen=True)
class _Body:
    """A query whose columns are read by their names. ``holder``: the CTE or the parentheses it is
    the whole of; None for the definition itself. ``placed``: its columns can be named outside."""

    query: exp.Expr  # pyright: ignore[reportPrivateImportUsage]
    holder: exp.Expr | None = None  # pyright: ignore[reportPrivateImportUsage]
    placed: bool = True


def _bodies(tree: exp.Expr) -> Iterator[_Body]:  # pyright: ignore[reportPrivateImportUsage]
    """The definition ``tree``, and each query in it a FROM reads the columns of by their names. One
    whose columns a column list names is none: its items' names are read by nothing. Each comes
    after those it reads, whose names a star of its stands for."""
    for node in _inner_first(tree):
        if node is tree and isinstance(node, exp.Query):
            yield _Body(node)
        elif not isinstance(node, (exp.CTE, exp.Subquery)) or not isinstance(node.this, exp.Query):
            continue
        elif isinstance(node, exp.CTE):
            if not node.args["alias"].args.get("columns"):
                yield _Body(node.this, node)
        elif _is_a_relation(node):
            alias = node.args.get("alias")
            if not (isinstance(alias, exp.TableAlias) and alias.args.get("columns")):
                yield _Body(node.this, node)


def _inner_first(tree: exp.Expr) -> Iterator[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """Each node of ``tree`` after those in it, the named queries of a query first."""
    pending, found = [tree], []
    while pending:
        found.append(node := pending.pop())
        pending += sorted(node.iter_expressions(), key=lambda held: not isinstance(held, exp.With))
    return reversed(found)


def _is_a_relation(query: exp.Subquery) -> bool:
    """Whether the parentheses ``query`` stand in a FROM, and are no value."""
    held: exp.Expr | None = query  # pyright: ignore[reportPrivateImportUsage]
    while isinstance(held, exp.Subquery):
        held = held.parent
    return isinstance(held, (exp.From, exp.Join, exp.Lateral))


def _firsts(query: exp.Expr) -> Iterator[exp.Select]:  # pyright: ignore[reportPrivateImportUsage]
    """The selects whose items name the columns of ``query``: a set operation's first branch, each
    of its branches where it matches them by name."""
    if isinstance(query, exp.Subquery):
        if not _is_a_relation(query):
            yield from _firsts(query.this)
    elif isinstance(query, exp.SetOperation):
        yield from _firsts(query.this)
        if query.args.get("by_name"):
            yield from _firsts(query.expression)
    elif isinstance(query, exp.Select):
        yield query


def _names_in(
    select: exp.Select,  # pyright: ignore[reportPrivateImportUsage]
    transformed: Mapping[str, list[str]],
    columns_of: ColumnsOf,
    *,
    placed: bool,
) -> _Given:
    """The names given to the items of ``select``. ``placed``: they can be given outside its query,
    as they are where each item is known to be one column, or a transform's own."""
    items = select.expressions
    called = [
        transformed.get(i.name.lower()) if isinstance(i, exp.Anonymous) else None for i in items
    ]
    nameless = [
        at
        for at, item in enumerate(items)
        if called[at] is None and not _named(item) and gives_one_column(item)
    ]
    if not nameless:
        return _Given({}, False)
    held = Counter(_key(name) for name in _names_said(select, called, columns_of))
    # An engine numbers the later of two columns of one name.
    taken = set(held) | {f"{name}_{n}" for name, count in held.items() for n in range(1, count)}
    in_a_cte = isinstance(select.parent, exp.CTE)
    placed = placed and all(
        (not in_a_cte and all(gives_one_column(e) for e in item.expressions))
        if called[at] is not None
        else gives_one_column(item)
        for at, item in enumerate(items)
    )
    names: dict[int, str] = {}
    outside = False
    for at in nameless:
        name = _name_of(items[at])
        hidden = _hidden_by_a_name_of(items[at], select, columns_of)
        given = next(
            said
            for said in _numbered(name)
            if _key(said) not in taken and (placed or _key(said) not in hidden)
        )
        taken.add(_key(given))
        names[at] = given
        outside = outside or _key(given) in hidden
    return _Given(names, outside)


def _numbered(name: str) -> Iterator[str]:
    """``name``, then ``name`` with each number, none cut short by PostgreSQL."""
    yield name
    number = 0
    while True:
        number += 1
        end = f"_{number}"
        yield name.encode()[: _LONGEST - len(end)].decode(errors="ignore") + end


def _hidden_by_a_name_of(
    item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    select: exp.Select,
    columns_of: ColumnsOf,
) -> set[str]:
    """The keys of the names that, given to ``item``, may be read for a column ``select`` names
    elsewhere: each it writes with no relation before it, or as one, and, as a name it writes may
    be a published one, each its relations have a column by."""
    written: set[str] = set()
    bare = False
    own = {id(column) for column in item.find_all(exp.Column)}
    for column in select.find_all(exp.Column):
        if id(column) in own:
            continue
        parts = [part for part in column.parts if isinstance(part, exp.Identifier)]
        if parts:
            written.add(_key(parts[0].name))
            bare = bare or not column.table
    if bare:
        for relation in relations_of(select):
            written |= {_key(name) for name in _columns_given(relation, columns_of) or ()}
    return written


def _names_said(
    select: exp.Select,  # pyright: ignore[reportPrivateImportUsage]
    called: list[list[str] | None],
    columns_of: ColumnsOf,
) -> list[str]:
    """The names the items of ``select`` say themselves, a star's where its columns are known."""
    names: list[str] = []
    for item, outputs in zip(select.expressions, called, strict=True):
        if outputs is not None:
            names += outputs
        elif item.is_star:
            star = item.this if isinstance(item, exp.Column) else item
            for relation in relations_of(select):
                if star is item or _key(relation.alias_or_name) == _key(item.table):
                    names += _columns_given(relation, columns_of) or ()
            names += [e.alias for e in star.args.get("rename") or []]
        elif isinstance(item, exp.Aliases):
            names += [alias.name for alias in item.aliases]
        elif _named(item):
            names.append(item.alias_or_name)
    return names


def _columns_given(
    relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    columns_of: ColumnsOf,
) -> Collection[str] | None:
    """The names the FROM item ``relation`` has its columns by; None where they are not known."""
    alias = relation.args.get("alias")
    if isinstance(alias, exp.TableAlias) and (listed := alias.args.get("columns")):
        return [column.name for column in listed]
    query: exp.Expr | None = relation.this  # pyright: ignore[reportPrivateImportUsage]
    if isinstance(relation, exp.Table):
        cte = cte_in_scope(relation)
        if cte is None:
            return columns_of(relation)
        if listed := cte.args["alias"].args.get("columns"):
            return [column.name for column in listed]
        query = cte.this
    while isinstance(query, exp.Subquery) and not (
        query.args.get("alias") or query.args.get("joins")
    ):
        query = query.this
    first = None if query is None else next(_firsts(query), None)
    if first is None:
        return None
    return _names_said(first, [None] * len(first.expressions), columns_of)


def _alias(item: exp.Expr, name: str) -> None:  # pyright: ignore[reportPrivateImportUsage]
    alias = exp.Alias(alias=exp.to_identifier(name, quoted=True))
    item.replace(alias)
    alias.set("this", item)


def _said_or_given(item: exp.Expr, found: _Given, at: int) -> exp.Identifier:  # pyright: ignore[reportPrivateImportUsage]
    """The name of the select item ``item`` at ``at``: the one it is given, else its own."""
    if at in found.names:
        return exp.to_identifier(found.names[at], quoted=True)
    own = item.args["alias"] if item.args.get("alias") else item.this
    return exp.to_identifier(own.name, quoted=own.quoted)


def _around(query: exp.Expr, found: _Given, called: Collection[str]) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]
    """A select over ``query``, as written, that names its columns, each known by its place. A call
    of a column transform is made there, over the columns it is given: it is applied to the rows of
    the statement it is an item of."""
    select = next(_firsts(query))
    inner: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    outer: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]

    def placed(value: exp.Expr) -> exp.Column:  # pyright: ignore[reportPrivateImportUsage]
        inner.append(value)
        return exp.column(_AT.format(len(inner)), table=_WITHIN, quoted=True)

    for at, item in enumerate(list(select.expressions)):
        if isinstance(item, exp.Anonymous) and item.name.lower() in called:
            call = item.copy()
            call.set("expressions", [placed(value.copy()) for value in item.expressions])
            outer.append(call)
        else:
            alias = _said_or_given(item, found, at)
            outer.append(exp.Alias(this=placed(item), alias=alias))
    select.set("expressions", inner)
    # Its named queries are the whole statement's, where a step of its own is run from.
    with_ = query.args.get("with_") or exp.With(expressions=[])
    query.set("with_", None)
    with_.append(
        "expressions",
        exp.CTE(
            this=query,
            alias=exp.TableAlias(
                this=exp.to_identifier(_WITHIN, quoted=True),
                columns=[
                    exp.to_identifier(_AT.format(n + 1), quoted=True) for n in range(len(inner))
                ],
            ),
        ),
    )
    around = exp.Select(expressions=outer).from_(exp.table_(_WITHIN, quoted=True))
    around.set("with_", with_)
    return around
