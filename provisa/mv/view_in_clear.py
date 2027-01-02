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
group, a DISTINCT) reads in clear where all of them do. Of a CASE or a COALESCE the row reads what
chose its value and the value chosen; a row an outer join found nothing for reads nothing there.

A column that cannot be followed so is read in clear only where every column it derives from, by
the view's lineage (``transform_view_rules``), is read so on every row.

A name is a table's column as governance reads it (``stage2.column_read``). One that is no column
of what it is read of is not followed, and never in clear.

A view answered from its stored rows is not expanded: its inputs' masks are put over its columns
by their lineage (``transform_view_rules.reader_rows``), and the same lineage answers here."""

# Requirements: REQ-259

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlglot import exp

from provisa.compiler.in_clear import body_name, in_clear, own_answer
from provisa.compiler.view_expand import parsed_view, view_of

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

#: Whether a column is read in clear on every row, on none, or by the row.
Answer = bool | None
#: Whether a row reads a value masked: every row, none, or those this condition holds on.
_Masked = bool | exp.Expr
#: The registered columns an output derives from, by table id and physical name.
_Lineage = frozenset[tuple[int, str]]


class _Unfollowed(Exception):
    """A column whose inputs cannot be told from the view's SQL."""


@dataclass(frozen=True)
class _Cte:
    """A common table expression, and those its own query reads."""

    node: exp.CTE
    ctes: Mapping[str, _Cte]


@dataclass
class _Source:
    """One relation a SELECT reads: its own name; the names a star over it gives; the column a name
    reads, None where it has none of that name; how that column is read (:data:`Answer`); and
    whether the relation can carry that answer for a column no row reads in clear."""

    named: exp.Identifier  # as the SELECT names it
    names: list[str]
    column: Callable[[exp.Identifier], str | int | None]
    answer: Callable[[str | int], Answer]
    carries: Callable[[str | int], bool]
    #: The query it is, for a derived table, and the CTE that is, where it is one.
    query: _Query | None = None
    cte: _Cte | None = None
    view: bool = False
    #: On the side of an outer join that a row may find nothing on.
    optional: bool = False

    def read(self, column: str | int) -> Answer:
        """How the SELECT's rows read ``column``: one that found no row here reads no mask."""
        answer = self.answer(column)
        return None if answer is False and self.optional and self.carries(column) else answer


@dataclass
class _Query:
    """A query of a view's SQL as it was written: the CTEs in its sight, its outputs' names, and, of
    a SELECT, each output's item and what it reads."""

    node: exp.Expr  # held, so that no other takes its id
    ctes: Mapping[str, _Cte]
    names: list[str]
    items: list[exp.Expr] = field(default_factory=list)
    sources: dict[str, _Source] = field(default_factory=dict)
    answers: dict[int, Answer] = field(default_factory=dict)
    places: dict[str, list[int]] = field(init=False)

    def __post_init__(self) -> None:
        self.places = {}
        for at, name in enumerate(self.names):
            self.places.setdefault(name.lower(), []).append(at)

    def place(self, name: str) -> int | None:
        """The output ``name`` is, in any letter case; not followed where two are."""
        found = self.places.get(name.lower(), []) if name else []
        if len(found) > 1:
            raise _Unfollowed
        return found[0] if found else None


def _all(answers: Iterable[Answer]) -> Answer:
    """The answer of what is read in clear where each of ``answers`` is."""
    held = set(answers)
    return False if False in held else None if None in held else True


class ThroughViews:
    """The answers for one reader (``gov``) of the views ``definitions`` holds. ``expanded``: the
    views whose SQL is put into the statement. ``lineage``: what each registered column of a view
    derives from, for one of them and for one read from its stored rows under the reader's masks;
    None for any other view, which is read under its own rules alone (another region's copy, an
    owned view, stored rows the reader sees whole). ``behind``: every table a view reads."""

    def __init__(
        self,
        gov: GovernanceContext,
        definitions: Mapping[str, str | exp.Expr],
        names: Mapping[str, str | None],
        expanded: Collection[str],
        lineage: Callable[[str], Mapping[str, _Lineage] | None],
        behind: Callable[[str], set[int]],
    ) -> None:
        from provisa.compiler.stage2 import view_table_ids

        self._gov = gov
        self._definitions = definitions
        self._names = names
        self._expanded = expanded
        self._lineage = lineage
        self._behind = behind
        self._views = {
            table_id: view for view, table_id in view_table_ids(gov.table_map, definitions).items()
        }
        self._bodies: dict[tuple[str, str], Answer] = {}
        self._parsed: dict[str, exp.Expr] = {}
        self._queries: dict[int, _Query] = {}  # by the id of the query's node
        self._flagged_ctes: dict[tuple[int, tuple[int, ...]], str] = {}

    # -- a view's column ---------------------------------------------------------------------------

    def answer(self, view: str, physical: str) -> Answer:
        """How the reader reads the column ``physical`` of ``view``'s registered table."""
        from provisa.compiler.stage2 import view_table_id

        table_id = view_table_id(view, self._gov.table_map)
        assert table_id is not None  # asked of a registered table's column
        return _all((self._column(table_id, physical), self.body(view, physical)))

    def body(self, view: str, physical: str) -> Answer:
        """:meth:`answer` by the rules on what ``view`` reads, its own table's left out."""
        of = (view, physical)
        if of not in self._bodies:
            self._bodies[of] = self._body(view, physical)
        return self._bodies[of]

    def _body(self, view: str, physical: str) -> Answer:
        if view in self._expanded:
            try:
                query = self._of(self._body_of(view), {})
                return self._output(query, _registered_place(query, physical))
            except _Unfollowed:
                pass
        lineage = self._lineage(view)
        if lineage is None:
            return True
        # Every row alike: the lineage tells of columns, not of rows.
        return self._in_clear_throughout(view, lineage.get(physical))

    def _in_clear_throughout(self, view: str, lineage: _Lineage | None) -> bool:
        """Whether what derives from ``lineage`` is read in clear on every row of ``view``; not
        where nothing is known of it. What is not placed may be of anything the view reads."""
        from provisa.mv.transform_view_rules import UNPLACED

        if lineage is None:
            return False
        if UNPLACED not in lineage:
            # An expanded view's lineage ends at the views its SQL reads, a stored one's at tables.
            answer = self._named if view in self._expanded else self._column
            return all(answer(table_id, name) is True for table_id, name in lineage)
        return all(
            self._column(table_id, name) is True
            for table_id in self._behind(view)
            for name, _type in self._gov.all_columns.get(table_id, [])
        )

    def _named(self, table_id: int, physical: str) -> Answer:
        """How the reader reads the column ``physical`` of the table or view ``table_id``."""
        view = self._views.get(table_id)
        return self._column(table_id, physical) if view is None else self.answer(view, physical)

    def _body_of(self, view: str) -> exp.Expr:
        if view not in self._parsed:
            self._parsed[view] = parsed_view(self._definitions[view])
        return self._parsed[view]

    def _column(self, table_id: int, physical: str) -> Answer:
        """How the reader reads the column ``physical`` of table ``table_id`` by its own rules. One
        it is not served is read as NULL, which is no value of it."""
        computed = dict(self._gov.computed_columns.get(table_id, ())).get(physical)
        if computed is not None and not self._hidden(table_id, physical):
            # REQ-2378: computed from the table's columns as the reader reads them.
            return all(
                self._column(table_id, c.name) is True for c in computed.find_all(exp.Column)
            )
        if physical not in {name for name, _type in self._gov.all_columns.get(table_id, [])}:
            return False
        return False if self._hidden(table_id, physical) else self._ruled(table_id, physical)

    def _ruled(self, table_id: int, physical: str) -> Answer:
        return own_answer(self._gov, table_id, physical)

    def _hidden(self, table_id: int, physical: str) -> bool:
        if (table_id, physical) in self._gov.computed_withheld:
            return True
        reads = self._gov.member_reads.get(table_id)
        if reads is not None and physical in reads.columns:
            return False  # by its members, whose reads say so
        served = self._gov.visible_columns.get(table_id)
        return served is not None and physical not in served

    # -- a query's outputs -------------------------------------------------------------------------

    def _of(self, query: exp.Expr, ctes: Mapping[str, _Cte]) -> _Query:
        """``query``, which reads the CTEs ``ctes`` beside its own, read once as it was written."""
        held = self._queries.get(id(query))
        if held is None:
            held = self._queries[id(query)] = self._read(query, _within(query, ctes))
        return held

    def _read(self, query: exp.Expr, ctes: Mapping[str, _Cte]) -> _Query:
        if isinstance(query, exp.Subquery) and not query.args.get("joins"):
            return _Query(query, ctes, self._of(query.this, ctes).names)
        if isinstance(query, exp.SetOperation):
            return _Query(query, ctes, self._of(query.left, ctes).names)
        if not isinstance(query, exp.Select):
            raise _Unfollowed
        sources = self._sources(query, ctes)
        items = self._items(query, sources)
        return _Query(query, ctes, [n for n, _i in items], [i for _n, i in items], sources)

    def _output(self, query: _Query, at: int) -> Answer:
        if at not in query.answers:
            query.answers[at] = self._answer(query, at)
        return query.answers[at]

    def _answer(self, query: _Query, at: int) -> Answer:
        node = query.node
        if isinstance(node, exp.Subquery):
            return self._output(self._of(node.this, query.ctes), at)
        if isinstance(node, exp.SetOperation):
            _require_union(node)
            sides = {
                self._output(self._of(side, query.ctes), at) for side in (node.left, node.right)
            }
            answer = sides.pop() if len(sides) == 1 else None
        else:
            if at >= len(query.items):
                raise _Unfollowed
            masked = self._masked(query.items[at], query, {})
            answer = not masked if isinstance(masked, bool) else None
        if answer is None and _merged(node):
            _require_rows_told_apart(query)
        return answer

    def _items(
        self, select: exp.Select, sources: Mapping[str, _Source]
    ) -> list[tuple[str, exp.Expr]]:
        """Each output of ``select`` with its item, a star as the columns it reads."""
        items: list[tuple[str, exp.Expr]] = []
        for item in select.expressions:
            star = isinstance(item, exp.Star)
            if not star and not (isinstance(item, exp.Column) and isinstance(item.this, exp.Star)):
                items.append((_output_name(item), item))
                continue
            options = item if star else item.this
            if any(options.args.get(k) for k in ("except_", "replace", "rename", "ilike")):
                raise _Unfollowed
            if star and (_merges(select) or not _told(select, sources)):
                raise _Unfollowed
            for alias in sources if star else [_alias(sources, item.table)]:
                if "" in sources[alias].names:
                    raise _Unfollowed
                items += [
                    (name, exp.column(name, table=sources[alias].named.copy(), quoted=True))
                    for name in sources[alias].names
                ]
        return items

    # -- a SELECT's columns ------------------------------------------------------------------------

    def _sources(self, select: exp.Select, ctes: Mapping[str, _Cte]) -> dict[str, _Source]:
        """Each relation ``select`` reads that can be told, by the name it is read under."""
        found: dict[str, _Source] = {}
        for relation, optional in zip(_relations(select), _optional(select), strict=True):
            alias = relation.args.get("alias")
            if alias is not None and alias.args.get("columns"):
                continue
            named = relation.this if alias is None else alias.this
            if not isinstance(named, exp.Identifier):
                continue
            source = self._source(relation, named, ctes)
            if source is not None:
                source.optional = optional
                found[relation.alias_or_name] = source
        return found

    def _source(
        self, relation: exp.Expr, named: exp.Identifier, ctes: Mapping[str, _Cte]
    ) -> _Source | None:
        from provisa.compiler.cte_utils import folded_identifier
        from provisa.compiler.naming import table_id_of
        from provisa.compiler.stage2 import view_table_id

        if any(relation.args.get(k) for k in ("joins", "pivots")):
            return None
        if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Query):
            return self._derived(self._of(relation.this, ctes), named)
        if not isinstance(relation, exp.Table) or not isinstance(relation.this, exp.Identifier):
            return None
        if not relation.db:
            name = folded_identifier(relation.this)
            if name in ctes:
                cte = ctes[name]
                return self._derived(self._of(cte.node.this, cte.ctes), named, cte)
            if name.lower() in (held.lower() for held in ctes):
                return None  # a CTE to an engine that compares names without case, else a table
        view = view_of(relation, self._definitions, self._names)
        if view is None:
            table_id = table_id_of(relation, self._gov.table_map)
            return None if table_id is None else self._registered(table_id, named)
        view_id = view_table_id(view, self._gov.table_map)
        return None if view_id is None else self._registered(view_id, named, view)

    def _registered(self, table_id: int, named: exp.Identifier, view: str | None = None) -> _Source:
        """The registered table ``table_id``, which ``view`` is stored as, if one."""
        from provisa.compiler.stage2 import column_read, exposed_names

        exposed = exposed_names(self._gov, table_id)
        names = list(exposed.values())
        if view is not None:
            # A table's hidden column a star covers is NULL; a view's is none of its columns.
            names = [n for physical, n in exposed.items() if not self._hidden(table_id, physical)]

        def answer(column: str | int) -> Answer:
            return self._named(table_id, str(column))

        def carries(column: str | int) -> bool:
            # By the column's own masks, or by the flag an expanded view's SQL carries.
            physical = str(column)
            if self._hidden(table_id, physical):
                return False
            if view is not None and self.body(view, physical) is not True:
                return view in self._expanded
            return self._ruled(table_id, physical) is not True

        if view is not None and view in self._expanded and not self._gives(view, exposed.values()):
            names = [""]  # its own SQL names them otherwise
        return _Source(
            named,
            names,
            lambda name: column_read(self._gov, table_id, name),
            answer,
            carries,
            view=view is not None,
        )

    def _gives(self, view: str, names: Collection[str]) -> bool:
        """Whether the SQL of ``view`` names its outputs ``names``, as its table is registered."""
        try:
            return set(self._of(self._body_of(view), {}).names) == set(names)
        except _Unfollowed:
            return False

    def _derived(self, query: _Query, named: exp.Identifier, cte: _Cte | None = None) -> _Source:
        from provisa.compiler.cte_utils import folded_identifier

        return _Source(
            named,
            query.names,
            lambda name: query.place(folded_identifier(name)),
            lambda at: self._output(query, int(at)),
            lambda _at: True,
            query=query,
            cte=cte,
        )

    # -- what a value reads ------------------------------------------------------------------------

    def _masked(self, item: exp.Expr, query: _Query, below: dict[str, dict[int, str]]) -> _Masked:
        """Whether a row of the SELECT ``query`` reads ``item`` masked. ``below`` is given, by the
        derived table it is of, each output whose flag the answer reads, with the flag's name."""
        if item.find(exp.Query):
            raise _Unfollowed
        whole = item.find(exp.Window) is not None
        # A value made of several rows is made of all it names.
        chosen = not whole and item.find(exp.AggFunc) is None
        masked = self._masked_in(item, query, below, chosen)
        if whole and not isinstance(masked, bool):
            raise _Unfollowed  # made of other rows than its own
        return masked

    def _masked_in(
        self, node: exp.Expr, query: _Query, below: dict[str, dict[int, str]], chosen: bool
    ) -> _Masked:
        def masked(part: exp.Expr) -> _Masked:
            return self._masked_in(part, query, below, chosen)

        if isinstance(node, exp.Column):
            return _any(self._masked_column(node, query, below))
        if chosen and isinstance(node, exp.Case):
            given = [node.this] if node.this is not None else []
            tests = given + [branch.this for branch in node.args["ifs"]]
            if all(_repeatable(test) for test in tests):
                # What chose the value tells of it as well.
                choosing = _any(masked(test) for test in tests)
                default = node.args.get("default")
                value = _by_branch(
                    [(b.this, masked(b.args["true"])) for b in node.args["ifs"]],
                    False if default is None else masked(default),
                    node.this,
                )
                return _any((choosing, value))
        if chosen and isinstance(node, exp.Coalesce):
            values = [node.this, *node.expressions]
            if all(_repeatable(value) for value in values):
                # A value is chosen for those before it being NULL, which a mask may read as.
                read: list[_Masked] = []
                for value in values:
                    read.append(_any((*read[-1:], masked(value))))
                held = [exp.not_(exp.Is(this=v.copy(), expression=exp.Null())) for v in values]
                return _by_branch(list(zip(held[:-1], read[:-1])), read[-1])
        return _any(masked(part) for part in node.iter_expressions())

    def _masked_column(
        self, column: exp.Column, query: _Query, below: dict[str, dict[int, str]]
    ) -> list[_Masked]:
        """:meth:`_masked` of one column, for each relation it is of: two hold one merged by
        USING."""
        name = column.this
        select, sources = query.node, query.sources
        assert isinstance(select, exp.Select)
        if not isinstance(name, exp.Identifier) or column.args.get("db"):
            raise _Unfollowed
        if column.table:
            aliases = [_alias(sources, column.table)]
        else:
            aliases = list(sources)
            if not _told(select, sources) or any("" in s.names for s in sources.values()):
                raise _Unfollowed
        found = [(a, c) for a in aliases if (c := sources[a].column(name)) is not None]
        if not found:
            raise _Unfollowed
        masked: list[_Masked] = []
        for alias, held in found:
            source = sources[alias]
            answer = source.read(held)
            if answer is not None:
                masked.append(not answer)
            elif source.query is None:
                asked = exp.Column(this=name.copy(), table=source.named.copy())
                masked.append(exp.not_(in_clear(asked)))
            else:
                flag = below.setdefault(alias, {}).setdefault(int(held), _flag_name(int(held)))
                one = exp.Literal.number(1)
                masked.append(
                    exp.not_(exp.EQ(this=_own_column(flag, source.named), expression=one))
                )
        return masked

    # -- the body that carries the flags -----------------------------------------------------------

    def carrying(self, view: str, asked: Collection[str]) -> exp.Expr:
        """The body of ``view`` with, for each column of ``asked`` (physical names), a flag beside it
        under ``in_clear.body_name``: 1 on the rows whose inputs are read in clear, 0 on the
        others."""
        body = parsed_view(self._definitions[view])
        by_row = [p for p in sorted(asked) if self.body(view, p) is None]
        never = [p for p in sorted(asked) if self.body(view, p) is False]
        if by_row:
            query = self._of(body, {})
            flags = {_registered_place(query, p): body_name(p) for p in by_row}
            body = self._flagged(query, flags)
        if never:
            rows = exp.TableAlias(this=exp.to_identifier("__rows", quoted=True))
            body = exp.select(
                "*", *(exp.alias_(exp.Literal.number(0), _own(body_name(p))) for p in never)
            ).from_(exp.Subquery(this=body, alias=rows))
        return body

    def _flagged(self, query: _Query, flags: Mapping[int, str]) -> exp.Expr:
        """The node of ``query``, changed in place and returned, with a flag for each output in
        ``flags`` (its place, the flag's name)."""
        node = query.node
        if isinstance(node, exp.Subquery):
            node.set("this", self._flagged(self._of(node.this, query.ctes), flags))
            return node
        if not _merged(node) or all(self._output(query, at) is not None for at in flags):
            # A flag every row alike has tells no two rows apart.
            return self._flagged_rows(query, flags)
        # Rows alike are one row, in clear where each of them is.
        with_ = node.args.get("with_")
        node.set("with_", None)
        node.set("distinct", False if isinstance(node, exp.SetOperation) else None)
        rows = exp.to_identifier("__rows", quoted=True)
        each = self._flagged_rows(query, flags)
        one = exp.select(
            *(exp.column(n, table=rows.copy(), quoted=True) for n in query.names),
            *(
                exp.alias_(exp.Min(this=_own_column(flag, rows)), _own(flag))
                for flag in flags.values()
            ),
        ).from_(exp.Subquery(this=each, alias=exp.TableAlias(this=rows)), copy=False)
        one.set(
            "group",
            exp.Group(expressions=[exp.Literal.number(i + 1) for i in range(len(query.names))]),
        )
        one.set("with_", with_)
        return one

    def _flagged_rows(self, query: _Query, flags: Mapping[int, str]) -> exp.Expr:
        """:meth:`_flagged` of a query that keeps its rows apart."""
        node = query.node
        if isinstance(node, exp.SetOperation):
            for side in ("this", "expression"):
                node.set(side, self._flagged(self._of(node.args[side], query.ctes), flags))
        else:
            assert isinstance(node, exp.Select)  # _read refuses any other
            self._flag_select(node, query, flags)
        return node

    def _flag_select(self, select: exp.Select, query: _Query, flags: Mapping[int, str]) -> None:
        # The derived tables whose own flags are read here: each with the outputs asked of it.
        below: dict[str, dict[int, str]] = {}
        masked = {at: self._masked(query.items[at], query, below) for at in flags}
        if below or any(s.view for s in query.sources.values()):
            # A star would read the flags of what it covers.
            select.set("expressions", [item.copy() for item in query.items])
        for relation in _relations(select):
            alias = relation.alias_or_name
            if alias not in below:
                continue
            source = query.sources[alias]
            assert source.query is not None
            if source.cte is None:
                relation.set("this", self._flagged(source.query, below[alias]))
                continue
            named = exp.TableAlias(this=source.named.copy())
            relation.set("this", _own(self._flagged_cte(source.cte, below[alias])))
            relation.set("alias", named)
        grouped = _grouped(select)
        for at, name in flags.items():
            read = masked[at]
            if isinstance(read, bool):
                flag: exp.Expr = exp.Literal.number(int(not read))
            else:
                # Not "where it is in clear": a row an outer join found nothing for masks nothing.
                unread = exp.If(this=read, true=exp.Literal.number(0))
                flag = exp.Case(ifs=[unread], default=exp.Literal.number(1))
                flag = exp.Min(this=flag) if grouped else flag
            select.select(exp.alias_(flag, _own(name)), copy=False)

    def _flagged_cte(self, cte: _Cte, flags: Mapping[int, str]) -> str:
        """The name of a CTE beside ``cte`` that is its query with ``flags``, one for all that read
        them: those that do not read ``cte`` itself."""
        of = (id(cte.node), tuple(sorted(flags)))
        if of not in self._flagged_ctes:
            name = self._flagged_ctes[of] = body_name(f"\0cte {len(self._flagged_ctes)}")
            query = self._of(cte.node.this.copy(), cte.ctes)
            made = exp.CTE(this=self._flagged(query, flags), alias=exp.TableAlias(this=_own(name)))
            with_ = cte.node.parent
            assert isinstance(with_, exp.With)
            beside = list(with_.expressions)
            at = next(i for i, held in enumerate(beside) if held is cte.node)
            with_.set("expressions", [*beside[: at + 1], made, *beside[at + 1 :]])
        return self._flagged_ctes[of]


def _registered_place(query: _Query, physical: str) -> int:
    """The output of a view's ``query`` its registered column ``physical`` is: the one of that name,
    else of that name by the SQL convention."""
    from provisa.compiler.naming import apply_sql_name

    for name in (physical, apply_sql_name(physical)):
        at = query.place(name)
        if at is not None:
            return at
    raise _Unfollowed


def _require_rows_told_apart(query: _Query) -> None:
    """Follow no column by the row through rows made one that cannot be made one again beside their
    flags: they are bounded, or two of their columns go by one name or one by none."""
    if _bounded(query.node) or "" in query.names or len(query.places) != len(query.names):
        raise _Unfollowed


def _any(parts: Iterable[_Masked]) -> _Masked:
    """The rows that read any of ``parts`` masked."""
    held: list[exp.Expr] = []
    for part in list(parts):
        if part is True:
            return True
        if not isinstance(part, bool):
            held.append(part)
    return exp.or_(*held) if held else False


def _by_branch(
    branches: list[tuple[exp.Expr, _Masked]], rest: _Masked, given: exp.Expr | None = None
) -> _Masked:
    """The rows whose value is masked, ``branches`` being each test that chooses a value with whether
    that value is, ``rest`` any other row's; ``given``, what a CASE compares its tests with."""
    values = [masked for _test, masked in branches] + [rest]
    if isinstance(rest, bool) and all(value is rest for value in values):
        return rest

    def written(masked: _Masked) -> exp.Expr:
        return exp.Boolean(this=masked) if isinstance(masked, bool) else masked.copy()

    return exp.Case(
        this=None if given is None else given.copy(),
        ifs=[exp.If(this=test.copy(), true=written(masked)) for test, masked in branches],
        default=written(rest),
    )


#: What a test that is written twice may be made of: each reads the same of a row every time.
_REPEATABLE = (
    exp.Column, exp.Identifier, exp.Literal, exp.Boolean, exp.Null, exp.Binary, exp.Not, exp.Neg,
    exp.Paren, exp.Tuple, exp.In, exp.Between, exp.Cast, exp.DataType, exp.DataTypeParam, exp.Case,
    exp.If, exp.Coalesce, exp.Nullif, exp.Lower, exp.Upper, exp.Trim, exp.Length, exp.Substring,
    exp.Abs, exp.Concat,
)  # fmt: skip


def _repeatable(node: exp.Expr) -> bool:
    return all(isinstance(part, _REPEATABLE) for part in node.walk())


def _output_name(item: exp.Expr) -> str:
    """The name of the output ``item``, as the engine folds it; none for one it is given."""
    from provisa.compiler.cte_utils import folded_identifier

    named = item.args.get("alias") if isinstance(item, exp.Alias) else item.this
    if not isinstance(item, (exp.Alias, exp.Column)) or not isinstance(named, exp.Identifier):
        return ""
    return folded_identifier(named)


def _flag_name(at: int) -> str:
    """The name a derived table carries the flag of its output ``at`` under, which no column a view's
    own body answers for is called."""
    return body_name(f"\0output {at}")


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


def _relations(select: exp.Select) -> list[exp.Expr]:
    origin = select.args.get("from_")
    found = [origin.this] if origin is not None else []
    return found + [j.this for j in select.args.get("joins") or []]


def _optional(select: exp.Select) -> list[bool]:
    """Of each of :func:`_relations`, whether a row of ``select`` may have found nothing there."""
    found = [False] if select.args.get("from_") is not None else []
    for join in select.args.get("joins") or []:
        side = (join.args.get("side") or "").upper()
        if side in ("RIGHT", "FULL"):
            found = [True] * len(found)
        found.append(side in ("LEFT", "FULL"))
    return found


def _told(select: exp.Select, sources: Mapping[str, _Source]) -> bool:
    """Whether ``sources`` is everything ``select`` reads: every relation, and none beside its FROM
    and joins."""
    return not select.args.get("laterals") and len(sources) == len(_relations(select))


def _merges(select: exp.Select) -> bool:
    from provisa.compiler.stage2 import _merging_joins

    return bool(_merging_joins(select, _relations(select)))


def _within(query: exp.Expr, ctes: Mapping[str, _Cte]) -> Mapping[str, _Cte]:
    """The CTEs ``query`` reads: its own beside ``ctes``, each reading those before it."""
    from provisa.compiler.cte_utils import folded_identifier

    with_ = query.args.get("with_")
    if with_ is None:
        return ctes
    if with_.args.get("recursive"):
        raise _Unfollowed
    for cte in with_.expressions:
        alias = cte.args["alias"]
        if alias.args.get("columns") or not isinstance(cte.this, exp.Query):
            raise _Unfollowed
        ctes = {**ctes, folded_identifier(alias.this): _Cte(cte, ctes)}
    return ctes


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
