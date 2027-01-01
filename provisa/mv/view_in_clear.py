# Copyright (c) 2026 Kenneth Stott
# Canary: 28c41d15-3d27-44c6-a616-43b668bcabf9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which rows of a view read a column in clear (REQ-259, ``compiler.in_clear``).

A view's column is read under the rules of the view's own table and under those of every column it
is computed from, down to the tables the view reads. So a row reads it in clear where the view's
own rules do and where every input column behind it is read in clear on the input rows behind it.

:class:`ThroughViews` answers that for a view's column: every row, no row, or by the row (None).
Where it depends on the row, the view's body carries a flag beside the column
(:meth:`ThroughViews.carrying`), made of the same condition asked of each input, which governance
answers where it applies that input's rules. Columns are followed through expressions, derived
tables, common table expressions, unions, DISTINCT and other views; a row made of several (a
group, a DISTINCT) reads in clear where all of them do. A column that cannot be followed is read
in clear only where nothing the view reads is read otherwise.

A view answered from its stored rows is not expanded: its inputs' masks are put over its columns
by their lineage (``transform_view_rules.reader_rows``), and the same lineage answers here."""

# Requirements: REQ-259

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from provisa.compiler.in_clear import body_name, in_clear, own_answer
from provisa.compiler.view_expand import parsed_view, view_of

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

#: Whether a column is read in clear on every row, on none, or by the row.
Answer = bool | None


class _Unfollowed(Exception):
    """A column whose inputs cannot be told from the view's SQL."""


@dataclass
class _Source:
    """One relation a SELECT reads: its own name, its columns' names, how each is read (:data:`Answer`), and,
    for a derived table, the query it is."""

    named: exp.Identifier  # as the SELECT names it
    names: list[str]
    answer: Callable[[str], Answer]
    query: exp.Expr | None = None
    view: bool = False


def _all(answers: Iterable[Answer]) -> Answer:
    """The answer of what is read in clear where each of ``answers`` is."""
    held = set(answers)
    return False if False in held else None if None in held else True


class ThroughViews:
    """The answers for one reader (``gov``) of the views ``definitions`` holds. ``expanded``: the
    views whose SQL is put into the statement; ``stored``: each view read from its stored rows
    under the reader's masks, with its columns' lineage. Any other view is read under its own rules
    alone (another region's copy, an owned view, stored rows the reader sees whole)."""

    def __init__(
        self,
        gov: GovernanceContext,
        definitions: Mapping[str, str | exp.Expr],
        names: Mapping[str, str | None],
        expanded: Collection[str],
        stored: Callable[[str], Mapping[str, frozenset[tuple[int, str]]] | None],
        behind: Callable[[str], set[int]],
    ) -> None:
        self._gov = gov
        self._definitions = definitions
        self._names = names
        self._expanded = expanded
        self._stored = stored
        self._behind = behind
        self._bodies: dict[tuple[str, str], Answer] = {}

    # -- a view's column ---------------------------------------------------------------------------

    def answer(self, view: str, physical: str) -> Answer:
        """How the reader reads the column ``physical`` of ``view``'s registered table."""
        from provisa.compiler.stage2 import view_table_id

        table_id = view_table_id(view, self._gov.table_map)
        assert table_id is not None  # asked of a registered table's column
        return _all((own_answer(self._gov, table_id, physical), self.body(view, physical)))

    def body(self, view: str, physical: str) -> Answer:
        """:meth:`answer` by the rules on what ``view`` reads, its own table's left out."""
        of = (view, physical)
        if of not in self._bodies:
            self._bodies[of] = self._body(view, physical)
        return self._bodies[of]

    def _body(self, view: str, physical: str) -> Answer:
        from provisa.compiler.naming import apply_sql_name

        if view not in self._expanded:
            lineage = self._stored(view)
            if lineage is None:
                return True
            read = lineage.get(apply_sql_name(physical), lineage.get(physical, frozenset()))
            # Its masks are put over every stored row alike.
            return all(self._column(tid, name) is True for tid, name in read)
        try:
            body = parsed_view(self._definitions[view])
            return self._query(body, {})(apply_sql_name(physical))
        except _Unfollowed:
            return self._whole(view)

    def _whole(self, view: str) -> bool:
        """Whether everything ``view`` reads is read in clear on every row."""
        return all(
            self._column(table_id, name) is True
            for table_id in self._behind(view)
            for name, _type in self._gov.all_columns.get(table_id, [])
        )

    def _column(self, table_id: int, name: str) -> Answer:
        """How the reader reads the column a statement names ``name`` of table ``table_id``."""
        from provisa.compiler.stage2 import registered_name

        physical = registered_name(self._gov, table_id, name)
        computed = dict(self._gov.computed_columns.get(table_id, ())).get(physical)
        if computed is None:
            return own_answer(self._gov, table_id, physical)
        # REQ-2378: computed from the table's columns as the reader reads them.
        return all(self._column(table_id, c.name) is True for c in computed.find_all(exp.Column))

    def _columns(self, table_id: int) -> list[str]:
        from provisa.compiler.naming import apply_sql_name

        return [
            self._gov.published_name.get((table_id, name), apply_sql_name(name))
            for name, _type in self._gov.all_columns.get(table_id, [])
        ]

    # -- a query's outputs -------------------------------------------------------------------------

    def _query(self, query: exp.Expr, ctes: Mapping[str, exp.Expr]) -> Callable[[str], Answer]:
        """How each output of ``query`` is read, by name."""
        names = [n.lower() for n in self._outputs(query, ctes)]

        def answer(name: str) -> Answer:
            if names.count(name.lower()) != 1:
                raise _Unfollowed
            return self._output(query, names.index(name.lower()), ctes)

        return answer

    def _outputs(self, query: exp.Expr, ctes: Mapping[str, exp.Expr]) -> list[str]:
        if isinstance(query, exp.Subquery) and not query.args.get("joins"):
            return self._outputs(query.this, ctes)
        ctes = _within(query, ctes)
        if isinstance(query, exp.SetOperation):
            return self._outputs(query.left, ctes)
        if not isinstance(query, exp.Select):
            raise _Unfollowed
        return [name for name, _item in self._items(query, ctes)]

    def _output(self, query: exp.Expr, at: int, ctes: Mapping[str, exp.Expr]) -> Answer:
        if isinstance(query, exp.Subquery):
            return self._output(query.this, at, ctes)
        ctes = _within(query, ctes)
        if isinstance(query, exp.SetOperation):
            _require_union(query)
            sides = {self._output(query.left, at, ctes), self._output(query.right, at, ctes)}
            answer = sides.pop() if len(sides) == 1 else None
            if answer is None and _merged(query):
                self._require_rows_told_apart(query, ctes)
            return answer
        assert isinstance(query, exp.Select)  # _outputs refuses any other
        items = self._items(query, ctes)
        if at >= len(items):
            raise _Unfollowed
        item = items[at][1]
        answer = _all(a for _c, _s, a in self._inputs(item, self._sources(query, ctes)))
        if answer is None and item.find(exp.Window):
            raise _Unfollowed  # made of other rows than its own
        if answer is None and _merged(query):
            self._require_rows_told_apart(query, ctes)
        return answer

    def _require_rows_told_apart(self, query: exp.Expr, ctes: Mapping[str, exp.Expr]) -> None:
        """Follow no column by the row through rows made one that cannot be made one again beside
        their flags: they are bounded, or two of their columns go by one name or one by none."""
        names = self._outputs(query, ctes)
        if _bounded(query) or "" in names or len(set(names)) != len(names):
            raise _Unfollowed

    def _items(
        self, select: exp.Select, ctes: Mapping[str, exp.Expr]
    ) -> list[tuple[str, exp.Expr]]:
        """Each output of ``select`` with its item, a star as the columns it reads."""
        items: list[tuple[str, exp.Expr]] = []
        for item in select.expressions:
            star = isinstance(item, exp.Star)
            if not star and not (isinstance(item, exp.Column) and isinstance(item.this, exp.Star)):
                items.append((_output_name(item), item))
                continue
            if star and (_merges(select) or item.args.get("except_") or item.args.get("replace")):
                raise _Unfollowed
            sources = self._sources(select, ctes)
            if star and (_untold(select) or len(sources) != len(_relations(select))):
                raise _Unfollowed
            for alias in sources if star else [_alias(sources, item.table)]:
                items += [
                    (name, exp.column(name, table=sources[alias].named.copy(), quoted=True))
                    for name in sources[alias].names
                ]
        return items

    # -- a SELECT's columns ------------------------------------------------------------------------

    def _sources(self, select: exp.Select, ctes: Mapping[str, exp.Expr]) -> dict[str, _Source]:
        """Each relation ``select`` reads that can be told, by the name it is read under."""
        found: dict[str, _Source] = {}
        for relation in _relations(select):
            alias = relation.args.get("alias")
            if alias is not None and alias.args.get("columns"):
                continue
            named = relation.this if alias is None else alias.this
            if not isinstance(named, exp.Identifier):
                continue
            source = self._source(relation, named, ctes)
            if source is not None:
                found[relation.alias_or_name] = source
        return found

    def _source(
        self, relation: exp.Expr, named: exp.Identifier, ctes: Mapping[str, exp.Expr]
    ) -> _Source | None:
        from provisa.compiler.naming import table_id_of
        from provisa.compiler.stage2 import registered_name, view_table_id

        if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Query):
            return self._derived(relation.this, named, ctes)
        if not isinstance(relation, exp.Table) or not isinstance(relation.this, exp.Identifier):
            return None
        if not relation.db and relation.name in ctes:
            return self._derived(ctes[relation.name], named, ctes)
        view = view_of(relation, self._definitions, self._names)
        if view is None:
            table_id = table_id_of(relation, self._gov.table_map)
            if table_id is None:
                return None
            computed = [name for name, _ in self._gov.computed_columns.get(table_id, ())]
            return _Source(
                named,
                [*self._columns(table_id), *computed],
                lambda name: self._column(table_id, name),
            )
        view_id = view_table_id(view, self._gov.table_map)
        if view_id is None:
            return None
        served = self._gov.visible_columns.get(view_id)
        names = [
            name
            for name in self._columns(view_id)
            if served is None or registered_name(self._gov, view_id, name) in served
        ]
        return _Source(
            named,
            names,
            lambda name: self.answer(view, registered_name(self._gov, view_id, name)),
            view=True,
        )

    def _derived(
        self, query: exp.Expr, named: exp.Identifier, ctes: Mapping[str, exp.Expr]
    ) -> _Source:
        return _Source(named, self._outputs(query, ctes), self._query(query, ctes), query=query)

    def _inputs(
        self, item: exp.Expr, sources: Mapping[str, _Source]
    ) -> list[tuple[exp.Column, str, Answer]]:
        """Each column ``item`` reads, with the relation it is of and how it is read; one two
        relations hold (merged by USING) once for each."""
        if item.find(exp.Query):
            raise _Unfollowed
        inputs: list[tuple[exp.Column, str, Answer]] = []
        for column in item.find_all(exp.Column):
            select = column.find_ancestor(exp.Select)
            holders = [_alias(sources, column.table)] if column.table else list(sources)
            holders = [a for a in holders if _holds(sources[a], column.name)]
            if not holders or (not column.table and select is not None and _untold(select)):
                raise _Unfollowed
            if not column.table and select is not None:
                if len(sources) != len(_relations(select)):
                    raise _Unfollowed
            inputs += [(column, a, sources[a].answer(column.name)) for a in holders]
        return inputs

    # -- the body that carries the flags -----------------------------------------------------------

    def carrying(self, view: str, asked: Collection[str]) -> exp.Expr:
        """The body of ``view`` with, for each column of ``asked`` (physical names, each answered
        by the row), a flag beside it under ``in_clear.body_name``: 1 on the rows whose inputs are
        read in clear, 0 on the others."""
        from provisa.compiler.naming import apply_sql_name

        body = parsed_view(self._definitions[view])
        names = [n.lower() for n in self._outputs(body, {})]
        flags = {names.index(apply_sql_name(p).lower()): body_name(p) for p in sorted(asked)}
        return self._flagged(body, flags, {})

    def _flagged(
        self, query: exp.Expr, flags: Mapping[int, str], ctes: Mapping[str, exp.Expr]
    ) -> exp.Expr:
        """``query``, changed in place and returned, with a flag for each output in ``flags`` (its
        place, the flag's name)."""
        if isinstance(query, exp.Subquery):
            query.set("this", self._flagged(query.this, flags, ctes))
            return query
        if not _merged(query) or all(self._output(query, at, ctes) is not None for at in flags):
            # A flag every row alike has tells no two rows apart.
            return self._flagged_rows(query, flags, _within(query, ctes))
        # Rows alike are one row, in clear where each of them is.
        names = self._outputs(query, ctes)
        with_ = query.args.get("with_")
        query.set("with_", None)
        query.set("distinct", False if isinstance(query, exp.SetOperation) else None)
        rows = exp.to_identifier("__rows", quoted=True)
        each = self._flagged_rows(query, flags, {**ctes, **_ctes(with_)})
        one = exp.select(
            *(exp.column(n, table=rows.copy(), quoted=True) for n in names),
            *(
                exp.alias_(exp.Min(this=_own_column(flag, rows)), _own(flag))
                for flag in flags.values()
            ),
        ).from_(exp.Subquery(this=each, alias=exp.TableAlias(this=rows)))
        one.set(
            "group",
            exp.Group(expressions=[exp.Literal.number(i) for i in range(1, len(names) + 1)]),
        )
        one.set("with_", with_)
        return one

    def _flagged_rows(
        self, query: exp.Expr, flags: Mapping[int, str], ctes: Mapping[str, exp.Expr]
    ) -> exp.Expr:
        """:meth:`_flagged` of a query that keeps its rows apart."""
        if isinstance(query, exp.SetOperation):
            query.set("this", self._flagged(query.this, flags, ctes))
            query.set("expression", self._flagged(query.expression, flags, ctes))
        else:
            assert isinstance(query, exp.Select)  # _outputs refuses any other
            self._flag_select(query, flags, ctes)
        return query

    def _flag_select(
        self, select: exp.Select, flags: Mapping[int, str], ctes: Mapping[str, exp.Expr]
    ) -> None:
        items = self._items(select, ctes)
        sources = self._sources(select, ctes)
        # The derived tables whose own flags are read here: each with the outputs asked of it.
        below: dict[str, dict[str, str]] = {}
        conditions: dict[int, bool | list[exp.Expr]] = {}
        for at in flags:
            inputs = self._inputs(items[at][1], sources)
            answer = _all(a for _c, _s, a in inputs)
            if answer is not None:
                conditions[at] = answer
                continue
            asked: list[exp.Expr] = []
            for column, alias, read in inputs:
                if read is not None:
                    continue
                if sources[alias].query is None:
                    named = sources[alias].named.copy()
                    asked.append(in_clear(exp.Column(this=column.this.copy(), table=named)))
                    continue
                name = below.setdefault(alias, {}).setdefault(
                    column.name.lower(), body_name(f"{alias}.{column.name.lower()}")
                )
                asked.append(
                    exp.EQ(
                        this=_own_column(name, sources[alias].named),
                        expression=exp.Literal.number(1),
                    )
                )
            conditions[at] = asked
        if below or any(s.view for s in sources.values()):
            # A star would read the flags of what it covers.
            select.set("expressions", [item.copy() for _n, item in items])
        for relation in _relations(select):
            alias = relation.alias_or_name
            if alias in below:
                query = sources[alias].query
                assert query is not None
                # A CTE read here is read as its own query, so its other reads are left as they are.
                names = [n.lower() for n in self._outputs(query, ctes)]
                places = {names.index(n): flag for n, flag in below[alias].items()}
                held = exp.Subquery(
                    this=self._flagged(query.copy(), places, ctes),
                    alias=exp.TableAlias(this=sources[alias].named.copy()),
                )
                relation.replace(held)
        grouped = _grouped(select)
        for at, name in flags.items():
            condition = conditions[at]
            flag: exp.Expr = (
                exp.Literal.number(int(condition))
                if isinstance(condition, bool)
                else exp.Case(
                    # Not "where each is": a row an outer join found nothing for masks nothing.
                    ifs=[
                        exp.If(
                            this=exp.or_(*(exp.not_(c) for c in condition)),
                            true=exp.Literal.number(0),
                        )
                    ],
                    default=exp.Literal.number(1),
                )
            )
            if grouped and not isinstance(condition, bool):
                flag = exp.Min(this=flag)
            select.select(exp.alias_(flag, _own(name)), copy=False)


def _output_name(item: exp.Expr) -> str:
    """The name of the output ``item``, as the engine folds it; none for one it is given."""
    from provisa.compiler.cte_utils import folded_identifier

    named = item.args.get("alias") if isinstance(item, exp.Alias) else item.this
    if not isinstance(item, (exp.Alias, exp.Column)) or not isinstance(named, exp.Identifier):
        return ""
    return folded_identifier(named)


def _own(name: str) -> exp.Identifier:
    from provisa.compiler.stage2 import _key_identifier

    return _key_identifier(name)


def _own_column(name: str, table: exp.Identifier) -> exp.Column:
    return exp.Column(this=_own(name), table=table.copy())


def _alias(sources: Mapping[str, _Source], name: str) -> str:
    """The one of ``sources`` a column qualified by ``name`` is of."""
    if name in sources:
        return name
    alike = [a for a in sources if a.lower() == name.lower()]
    if len(alike) != 1:
        raise _Unfollowed
    return alike[0]


def _holds(source: _Source, name: str) -> bool:
    return name.lower() in (n.lower() for n in source.names)


def _relations(select: exp.Select) -> list[exp.Expr]:
    origin = select.args.get("from_")
    found = [origin.this] if origin is not None else []
    return found + [j.this for j in select.args.get("joins") or []]


def _untold(select: exp.Select) -> bool:
    """Whether ``select`` reads a relation beside its FROM and joins, whose columns are not told."""
    return bool(select.args.get("laterals"))


def _merges(select: exp.Select) -> bool:
    from provisa.compiler.stage2 import _merging_joins

    return bool(_merging_joins(select, _relations(select)))


def _ctes(with_: exp.Expr | None) -> dict[str, exp.Expr]:
    if with_ is None:
        return {}
    if with_.args.get("recursive"):
        raise _Unfollowed
    found: dict[str, exp.Expr] = {}
    for cte in with_.expressions:
        if cte.args["alias"].args.get("columns") or not isinstance(cte.this, exp.Query):
            raise _Unfollowed
        found[cte.alias] = cte.this
    return found


def _within(query: exp.Expr, ctes: Mapping[str, exp.Expr]) -> Mapping[str, exp.Expr]:
    return {**ctes, **_ctes(query.args.get("with_"))}


def _require_union(query: exp.SetOperation) -> None:
    if not isinstance(query, exp.Union) or query.args.get("by_name"):
        raise _Unfollowed


def _bounded(query: exp.Expr) -> bool:
    return any(query.args.get(k) for k in ("order", "limit", "offset"))


def _merged(query: exp.Expr) -> bool:
    """Whether ``query`` makes one row of those alike (UNION, DISTINCT)."""
    if isinstance(query, exp.SetOperation):
        return bool(query.args.get("distinct"))
    distinct = query.args.get("distinct")
    return distinct is not None and distinct.args.get("on") is None


def _grouped(select: exp.Select) -> bool:
    return bool(select.args.get("group") or select.args.get("having")) or any(
        not isinstance(a.parent, exp.Window) and a.find_ancestor(exp.Window) is None
        for e in select.expressions
        for a in e.find_all(exp.AggFunc)
    )


__all__ = ["Answer", "ThroughViews"]
