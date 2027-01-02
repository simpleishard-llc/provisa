# Copyright (c) 2026 Kenneth Stott
# Canary: b4432b97-dda6-46bf-8ed8-e3fde9b57b27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships govern how tables are related, however it is written (REQ-603).

Two registered tables are RELATED whenever rows of one are matched or filtered against rows of
the other by comparing their columns: a join of any spelling (ON, USING, NATURAL, a comma or a
CROSS JOIN with the comparison in WHERE), through a CTE or a derived table, ``x IN`` / ``NOT IN
(SELECT ...)``, EXISTS / NOT EXISTS, a correlated scalar subquery, LATERAL. Every such pairing of
columns must be a registered relationship between those two tables on those columns, in either
direction. Matching by anything else -- an inequality, an expression, no condition at all -- is
refused.

Not relating, so needing no relationship: the branches of a UNION / INTERSECT / EXCEPT, and a
subquery that refers to nothing outside itself (a column compared with another table's
aggregate).

The rule is stated over table INSTANCES -- each time a statement reads a registered table, so a
self-join needs a registered self-relationship like any other pair -- and every column reference
is traced to the instance it comes from, through CTE, derived-table and subquery boundaries. A
column that is an expression over a base column is not that column: an equality on it is not a
column equality. The statement checked is the ONE semantic statement: every view it reads is
replaced by its SQL first (provisa.mv.view_read), so every join any view makes is held to the
reader's relationships. A materialized view the reader sees whole keeps its reference through
governance and is answered from its stored rows at optimization; its SQL is checked all the same.

A view's SQL is marked where it is expanded for this check (``view_expand.VIEW_MARK``), and the
marked derived table is also an instance of the view's own registered table, combined with every
instance its SQL reads. A column the view's SQL gives as a constant, computes as an expression, or
takes from a value computed below it (a derived table's aggregate) is a column of that instance:
an equality on it relates the other side to the view along the view's registered relationships,
as an equality on any other column of it does.

A relationship a person added in their own graph session is approved for that session (REQ-665):
a Cypher pattern that walks one reads its rows, and each end is matched on a node's graph identity.
The graph compiler marks what it reads of the session (:func:`as_session_rows`) and each model
node's identity (:func:`as_node_identity`), and only those marks say so: a statement a client
writes carries none, whatever its words. Two tables are related along such a relationship where
one's rows are matched on one of its ends and the other's on the other, by those rows alone.
"""

# Requirements: REQ-603, REQ-665

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Mapping, Set
from dataclasses import dataclass, replace
from functools import partial
from types import MappingProxyType
from typing import Any

import sqlglot.expressions as exp
from sqlglot.optimizer.scope import Scope, build_scope

from provisa.compiler import walk_checks
from provisa.compiler.sql_selection import MOST_TAKEN, WALK
from provisa.core.domain_policy import trusted_mark

#: On a table of a session's own nodes or relationships, as the graph compiler reads it.
_SESSION_ROWS = trusted_mark("provisa_session_rows")  # REQ-039: keyed, as every trusted mark is
#: On the expression of a node's graph identity: its label and its whole key.
_IDENTITY_OF = trusted_mark("provisa_node_identity")  # REQ-039: keyed
#: The column a node's graph identity is traced as, and the one a node read as an object holding
#: its identity (``id``) is: no stored column's names.
_IDENTITY = "\0identity"
_NODE = "\0node"
#: The path to an object's ``id``, as the graph compiler writes it and as a parse reads it.
_ID_PATHS = (
    exp.Literal.string("$.id"),
    exp.JSONPath(expressions=[exp.JSONPathRoot(), exp.JSONPathKey(this="id")]),
)
#: The table of the session's own rows, which is no registered one.
_SESSION_TABLE = -1
#: The most nodes the copies of a statement's CTEs are written out to (:func:`_session_apart`).
_MOST_APART = 20_000
#: What a reading of a CTE holds that is written out with it.
_A_READING = frozenset({"this", "alias", "joins"})


def as_session_rows(table: exp.Table, *ends: str) -> None:  # REQ-665
    """Mark ``table``, in place, as one of a session's own nodes or relationships the graph
    compiler reads, whose columns ``ends`` hold graph identities."""
    table.meta[_SESSION_ROWS] = ends


def as_node_identity(expression: exp.Expr) -> None:  # REQ-665
    """Mark ``expression``, in place, as the graph identity of the row it reads the key of."""
    expression.meta[_IDENTITY_OF] = True


def _object_id(value: exp.Expr) -> exp.Expr | None:
    """The ``id`` the object ``value`` begins with, as a node read whole does
    (select_builder.node_json); None for anything else."""
    if isinstance(value, exp.JSONObject) and value.expressions:
        pair = value.expressions[0]
        key, held = pair.this, pair.expression
    elif isinstance(value, exp.Anonymous) and value.name.upper() == "JSON_OBJECT":
        if len(value.expressions) < 2:
            return None
        key, held = value.expressions[:2]
    else:
        return None
    return held if isinstance(key, exp.Literal) and key.name == "id" else None


def _id_read_of(value: exp.Expr) -> exp.Column | None:
    """The column whose object's ``id`` ``value`` reads, or None."""
    if isinstance(value, exp.JSONExtractScalar):
        of, path = value.this, value.expression
    elif isinstance(value, exp.Anonymous) and value.name.upper() == "JSON_EXTRACT_SCALAR":
        of, path = value.expressions
    else:
        return None
    of = of.unnest()
    return of if isinstance(of, exp.Column) and path in _ID_PATHS else None


@dataclass(frozen=True)
class _Base:
    """A column of one instance of a registered table."""

    instance: int  # where the statement reads it (statement_order)
    table_id: int
    column: str
    #: The same column as each marked view it is read through gives it, outermost last: a column
    #: a view passes through is that view's column too, related along the view's relationships as
    #: well as its table's.
    views: tuple["_Base", ...] = ()
    #: For a row's graph identity, the columns of its table it is made of.
    key: frozenset[str] = frozenset()

    def as_read(self) -> tuple["_Base", ...]:
        """The column, and the same column of each view it is read through."""
        return (self, *self.views)


#: Why two tables are related outside the registered relationships.
UNREGISTERED = "unregistered"  # a column equality that is no registered relationship
NOT_EQUALITY = "not_equality"  # matched by something other than a column equality
NO_CONDITION = "no_condition"  # combined with nothing relating them
NEVER_TRUE = "never_true"  # joined on a condition that is never true: no relationship named
PARTIAL_KEY = "partial_key"  # joined on part of a composite relationship key (REQ-1586)

#: The alias a condition's side is written under when it is compared with a registered one.
_ANY = "__a"


def form_of(side: exp.Expr, stored: Callable[[str], str] | None = None) -> str:
    """``side`` -- one side of a condition, every column of it of ONE table -- in the form a
    registered relationship's own side is compared in: the same expression whatever alias the
    statement reads the table under. ``stored``: the stored name of a column a statement names."""
    shaped = side.copy()
    for column in [shaped] if isinstance(shaped, exp.Column) else shaped.find_all(exp.Column):
        if stored is not None and stored(column.name) != column.name:
            column.set("this", exp.to_identifier(stored(column.name), quoted=True))
        column.set("table", exp.to_identifier(_ANY))
        column.set("db", None)
        column.set("catalog", None)
    return shaped.sql(dialect="postgres", identify=True)


@functools.lru_cache(maxsize=8192)
def registered_form(side: exp.Expr) -> str:
    """A registered relationship's side, a tree whose columns name their table by the alias hole
    (``sql_types.hole_column``), as :func:`form_of` writes a statement's.

    Kept by the side's tree (equal trees hash alike): the form is that tree's alone, so a
    relationship saved with another side is another tree and its own form, and none can be served
    stale. Every statement's guard asks for every registered relationship's
    (``sql_validator.computed_joins``)."""
    return form_of(side)


@dataclass(frozen=True)
class Unrelated:
    """Two tables a statement relates outside the registered relationships, and how
    (``reason``); the columns of the equality relating them, for an UNREGISTERED one."""

    left_table: int
    right_table: int
    reason: str
    left_column: str | None = None
    right_column: str | None = None
    #: For a condition the statement writes: the condition as written, and each side as written
    #: (left with ``left_table``), so a refusal names it as the statement does -- a side read
    #: through a derived table or a CTE is that side, not the base column it resolves to.
    written: str | None = None
    left_written: str | None = None
    right_written: str | None = None


#: A registered relationship's key: (table id, table id, columns, columns).
RelationshipKey = tuple[int, int, tuple[str, ...], tuple[str, ...]]


def statement_order(tree: exp.Expr) -> dict[int, int]:
    """Each table and query of ``tree``, by its node's id(), numbered from 1 in the order the
    statement writes them (a WITH comes before the query it is written ahead of).

    The number is the instance the guard knows a read by. Refusals are named and ordered by
    instance, so the same statement names the same pairs in every process; ids of nodes are
    addresses in memory, and say nothing of the statement."""
    numbers: dict[int, int] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, (exp.Table, exp.Query)):
            numbers.setdefault(id(node), len(numbers) + 1)
        ahead = node.args.get("with_")
        stack.extend(n for n in node.iter_expressions(reverse=True) if n is not ahead)
        if ahead is not None:
            stack.append(ahead)
    return numbers


def _in_order(bases: set[_Base]) -> list[_Base]:
    """``bases`` in the order the statement reads them."""
    return sorted(bases, key=lambda b: (b.instance, b.column))


@dataclass(frozen=True)
class CompositeKeys:  # REQ-1586
    """The registered relationships' keys of more than one column, as the guard asks after them."""

    #: Each column pair only a composite key registers: (table id, table id, column, column).
    parts: frozenset[tuple[int, int, str, str]]
    #: The whole keys between two tables, by their ids: (columns, columns) for each.
    whole: Mapping[tuple[int, int], tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]]


def composite_keys(keys: Collection[RelationshipKey]) -> CompositeKeys:
    """:class:`CompositeKeys` of ``keys`` (``sql_validator.relationship_keys``). It reads every
    key, so it is built once for a role and model version (``sql_validator.registered_joins``),
    never for a statement (REQ-2403)."""
    single = {(a, b, ac[0], bc[0]) for a, b, ac, bc in keys if len(ac) == 1}
    parts: set[tuple[int, int, str, str]] = set()
    whole: dict[tuple[int, int], tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]] = {}
    for a, b, ac, bc in keys:
        if len(ac) > 1:
            parts.update((a, b, x, y) for x, y in zip(ac, bc, strict=True))
            whole[a, b] = (*whole.get((a, b), ()), (ac, bc))
    return CompositeKeys(frozenset(parts - single), MappingProxyType(whole))


NO_COMPOSITE_KEYS = composite_keys(())


def _selects(scope: Scope) -> list[exp.Expr]:
    """What ``scope``'s query projects."""
    query: Any = scope.expression
    # A LATERAL wraps its query; a table function (UNNEST, a row generator) projects no column
    # of any table.
    while not isinstance(query, exp.Query):
        query = query.args.get("this")
        if not isinstance(query, exp.Expr):
            return []
    return query.selects


def _bodies(scope: Scope) -> list[Scope]:
    """``scope`` and every branch of it, at any depth: a UNION of more than two branches is a
    tree of two-branch unions."""
    found = [scope]
    for branch in scope.set_operation_scopes:
        found += _bodies(branch)
    return found


class _Layout:
    """The columns of ``scope`` and of each of its branches, read once: a statement reading a
    union of many tables asks of every column of it (a Cypher ``MATCH (n)`` over every label, its
    star expanded), and reading the branches again for each made the check cubic in the labels."""

    def __init__(self, scope: Scope) -> None:
        self.leaves = [b for b in _bodies(scope) if not b.set_operation_scopes]
        first = _selects(self.leaves[0])
        self.first_star = any(s.is_star for s in first)
        self.at: dict[str, int] = {}
        for i, select in enumerate(first):
            self.at.setdefault(select.alias_or_name, i)
        # Each branch: its selects, whether one is a star, and its selects by the name each gives.
        self.branches: list[tuple[list[exp.Expr], bool, dict[str, list[exp.Expr]]]] = []
        # Each branch's stars and its selects by name, in the order it gives them.
        self.picked: list[tuple[list[exp.Expr], dict[str, list[exp.Expr]]]] = []
        for branch in self.leaves:
            selects = _selects(branch)
            named: dict[str, list[exp.Expr]] = {}
            stars: list[exp.Expr] = []
            for select in selects:
                named.setdefault(select.alias_or_name, []).append(select)
                if select.is_star:
                    stars.append(select)
            self.branches.append((selects, bool(stars), named))
            self.picked.append((stars, named))

    def gives(self, name: str) -> bool:
        """Whether the scope gives a column ``name``: its first branch names it, or reads a star."""
        return self.first_star or name in self.at

    def reading(self, index: int, name: str) -> list[exp.Expr]:
        """The selects of branch ``index`` that can give ``name``: its stars and those naming it,
        in the order the branch lists them."""
        stars, named = self.picked[index]
        found = [*stars, *named.get(name, [])]
        if stars and named.get(name):
            order = {id(s): i for i, s in enumerate(self.branches[index][0])}
            found.sort(key=lambda s: order[id(s)])
        return found

    def by_position(self, name: str) -> list[tuple[Scope, str]]:
        """Each branch with the name its own column gives the column ``name``: in a UNION /
        INTERSECT / EXCEPT the first branch names the columns and every branch fills them by
        position (``SELECT winners AS name ... UNION ALL SELECT team ...``). A scope with no set
        operation is itself, with ``name``."""
        at = self.at.get(name)
        if at is None or self.first_star:
            return [(b, name) for b in self.leaves]
        out: list[tuple[Scope, str]] = []
        for branch, (selects, star, _named) in zip(self.leaves, self.branches, strict=True):
            if at < len(selects) and not star:
                out.append((branch, selects[at].alias_or_name))
            else:
                out.append((branch, name))
        return out

    def named(self, index: int, name: str) -> list[exp.Expr]:
        """The selects of branch ``index`` giving the name ``name``."""
        return self.branches[index][2].get(name, [])


_ONE, _ANY_OF, _ALL_OF = "one", "any_of", "all_of"


@dataclass(frozen=True, eq=False)
class _Choice:
    """The sets of instances a scope may combine, unexpanded: ONE set (``instances``), each set of
    ANY OF ``parts`` (a union's branches), or one set of each of ALL OF ``parts`` combined (the
    sources of one FROM). ``reach``: every instance any of its sets holds."""

    kind: str
    instances: frozenset[int]
    parts: tuple["_Choice", ...]
    reach: frozenset[int]


def project(
    choice: _Choice, among: frozenset[int] | set[int] | None, memo: dict | None = None
) -> list[frozenset[int]]:
    """Each set ``choice`` may combine, cut to the instances ``among`` (all of each, for None) --
    as a list of the sets expanded and then cut would hold them, each once, in the order it first
    comes. Each combination is cut and made distinct as it is built, so cut to a few instances it
    never holds more than the sets of those few."""
    memo = {} if memo is None else memo
    key = id(choice)
    if key in memo:
        return memo[key]
    found: list[frozenset[int]]
    if among is not None and not choice.reach & among:
        found = [frozenset()]
    elif choice.kind == _ONE:
        found = [choice.instances if among is None else choice.instances & among]
    elif choice.kind == _ANY_OF:
        found = list(dict.fromkeys(s for p in choice.parts for s in project(p, among, memo)))
    else:
        found = [frozenset()]
        for part in choice.parts:
            sets = project(part, among, memo)
            found = list(dict.fromkeys(a | b for a in found for b in sets))
    memo[key] = found
    return found


@dataclass(frozen=True)
class _Piece:
    """One connected piece of a set of instances, as what lies beyond the choice it is drawn
    from sees it: all that decides whether, combined with more, it is connected, and how a
    refusal names it."""

    least: int  # its least instance: the one a refusal names the piece by
    named: bool  # ``least`` has a never-true partner among what it is combined with
    seen: frozenset[int]  # its instances something beyond can be, or be related to
    reaches: frozenset[int]  # instances beyond it it is related to
    partners: frozenset[int]  # ``least``'s never-true partners beyond it, while not ``named``
    held: bool = True  # it holds a registered table's instance, and not a session's rows alone


def _kept(pieces: list[_Piece]) -> tuple[_Piece, ...]:
    """``pieces`` by least instance, all that can decide a refusal kept: a piece nothing beyond
    can be or be related to is final, and of those only the two least can be the two a refusal
    names -- the first piece of a set and the least apart from it. Kept whole, each disconnected
    choice was its own pieces, and a refused statement multiplied them as before. A final piece of
    a session's rows alone is no table's: it relates nothing and is refused for nothing."""
    ordered = sorted((p for p in pieces if p.held or p.seen or p.reaches), key=lambda p: p.least)
    final = [p for p in ordered if not p.seen and not p.reaches][:2]
    return tuple(p for p in ordered if p.seen or p.reaches or any(p is f for f in final))


class _Pieces:
    """Each set a group combines, as the connected pieces the registered pairings make of it.

    A group's sets are a product of its unions' branches: reading the same unions again and again
    (a view reading a view of a UNION, read three times), far too many to list (#329). Two sets
    of one choice that look the same from beyond it -- the same pieces, by least instance, each
    sharing and related to the same instances beyond -- are combined with anything else to the
    same pieces, so each choice is kept as its distinct pieces, and a combination never holds
    more of them than look different from beyond it. Nothing of the check is approximated: a
    group's pieces are those its instances make, by the registered pairings among them alone.

    ``views``, the marked views' own instances, asks only whether a set is one piece
    (:meth:`connected`), and so keeps less of each piece. Its least instance only names it in a
    refusal. And a relation between two pieces need be found from one end alone, the other piece
    having it in ``reaches``: the end kept is a view's, which every branch of a union it reads
    shares, so a union's branches are one way of looking from beyond rather than one each, and
    views read side by side do not multiply them. Nor need a set that is one piece say which
    instance of several alike it holds (:meth:`_stand_ins`): a path search's steps each read a
    union of the relationship's two ways, and told apart they were 2 ** steps ways of looking.

    ``links``, a session's own rows (REQ-665), connect the instances related to them in a set that
    holds them, and need be connected to nothing themselves. An instance stands for another by
    what it is related to alone, so a session's row may stand for a table's: whether a piece holds
    a table's is kept beside them (``_Piece.held``), never read from the one standing in."""

    def __init__(
        self,
        members: set[int],
        edges: set[frozenset[int]],
        never_true: set[frozenset[int]],
        shared: set[int],
        *,
        views: frozenset[int] | None = None,
        links: Set[int] = frozenset(),
    ) -> None:
        self._views = views
        self._links = links
        members = members | links
        self._members = members
        self._shared = frozenset(shared)
        self._related: dict[int, set[int]] = {m: set() for m in members}
        self._partners: dict[int, set[int]] = {m: set() for m in members}
        for edge, into in [(e, self._related) for e in edges] + [
            (e, self._partners) for e in never_true if not e & links
        ]:
            if len(edge) == 2 and edge <= members:
                a, b = tuple(edge)
                into[a].add(b)
                into[b].add(a)
        self._near = {m: self._related[m] | self._partners[m] for m in members}
        self._memo: dict[int, list[tuple[_Piece, ...]]] = {}
        # (a choice's own instances, what one of them is related to beyond them) -> that one
        self._alike: dict[tuple[frozenset[int], frozenset[int]], int] = {}

    def _stand_ins(self, seen: frozenset[int], private: frozenset[int]) -> frozenset[int]:
        """``seen``, each instance of ``private`` as one that stands for all of ``private`` related
        to exactly the same instances beyond it: whatever a set is combined with, it connects to
        the one just where it connects to the other. Only for a set that is one piece: two pieces
        each holding one of several alike would be told as holding the same instance, which
        connects them, and a product would be let through."""
        return frozenset(
            self._alike.setdefault((private, frozenset(self._near[i] - private)), i)
            if i in private
            else i
            for i in seen
        )

    def _beyond_seen(self, instance: int, private: frozenset[int]) -> bool:
        """Whether something beyond the choice (outside ``private``) can be ``instance`` or be
        related to it, where the relation is found from this end."""
        return instance not in private or any(
            o not in private and self._found_from(instance, o) for o in self._near[instance]
        )

    def _found_from(self, instance: int, other: int) -> bool:
        """Whether a relation of ``instance`` to ``other`` is found from ``instance``'s end."""
        views = self._views
        return views is None or (instance in views, instance) > (other in views, other)

    def _least(self, least: int, seen: frozenset[int], reaches: frozenset[int]) -> int:
        """What a piece is ordered by: the instance a refusal names it by, or, asked only whether
        a set is connected, what beyond it can find of it (0 for a piece nothing can)."""
        return least if self._views is None else min(seen | reaches, default=0)

    def _split(self, instances: frozenset[int], private: frozenset[int]) -> tuple[_Piece, ...]:
        held = {i for i in instances if i in self._members}
        pieces: list[_Piece] = []
        left = set(held)
        while left:
            start = left.pop()
            piece, frontier = {start}, [start]
            while frontier:
                for other in self._related[frontier.pop()] & left:
                    left.discard(other)
                    piece.add(other)
                    frontier.append(other)
            tables = piece - self._links
            least = min(tables or piece)
            named = bool(self._partners[least] & held)
            seen = frozenset(i for i in piece if self._beyond_seen(i, private))
            reaches = frozenset(o for i in piece for o in self._related[i] if o not in private)
            pieces.append(
                _Piece(
                    self._least(least, seen, reaches),
                    named,
                    seen,
                    reaches,
                    frozenset()
                    if named
                    else frozenset(p for p in self._partners[least] if p not in private),
                    bool(tables),
                )
            )
        return _kept(pieces)

    def _join(self, pieces: tuple[_Piece, ...], private: frozenset[int]) -> tuple[_Piece, ...]:
        """``pieces`` of sets combined, connected where they share or are related to an
        instance, as seen from beyond ``private``."""
        top = list(range(len(pieces)))

        def root(i: int) -> int:
            while top[i] != i:
                top[i] = top[top[i]]
                i = top[i]
            return i

        # Each instance something beyond can see, to the piece holding it: two pieces holding
        # the same one, or one related to an instance the other holds, are connected.
        holder: dict[int, int] = {}
        for i, piece in enumerate(pieces):
            for instance in piece.seen:
                other = holder.setdefault(instance, i)
                if other != i:
                    top[root(i)] = root(other)
        for i, piece in enumerate(pieces):
            for instance in piece.reaches:
                other = holder.get(instance)
                if other is not None:
                    top[root(i)] = root(other)
        grouped: dict[int, list[_Piece]] = {}
        for i, piece in enumerate(pieces):
            grouped.setdefault(root(i), []).append(piece)
        out: list[_Piece] = []
        for together in grouped.values():
            lead = min(together, key=lambda p: (not p.held, p.least))
            if len(together) == 1 and not lead.seen and not lead.reaches:
                out.append(lead)  # final: nothing beyond it can change it
                continue
            named = lead.named or any(p in holder for p in lead.partners)
            seen = frozenset().union(*(p.seen for p in together))
            reaches = frozenset().union(*(p.reaches for p in together)) - seen
            if self._views is not None and len(grouped) == 1:
                seen = self._stand_ins(seen, private)
            still_seen = frozenset(i for i in seen if self._beyond_seen(i, private))
            still_reaches = frozenset(o for o in reaches if o not in private)
            out.append(
                _Piece(
                    self._least(lead.least, still_seen, still_reaches),
                    named,
                    still_seen,
                    still_reaches,
                    frozenset()
                    if named
                    else frozenset(p for p in lead.partners if p not in private),
                    lead.held,
                )
            )
        return _kept(out)

    def of(self, choice: _Choice) -> list[tuple[_Piece, ...]]:
        """Each distinct way ``choice``'s sets look from beyond it, in the order each first
        comes. Beyond it: every instance outside its reach, and those another part of a
        combination can read as well (``shared``)."""
        key = id(choice)
        if key in self._memo:
            return self._memo[key]
        private = choice.reach - self._shared
        if choice.kind == _ONE:
            found = [self._split(choice.instances, private)]
        elif choice.kind == _ANY_OF:
            found = list(
                dict.fromkeys(self._join(s, private) for p in choice.parts for s in self.of(p))
            )
        else:
            parts = choice.parts
            after = [frozenset()] * (len(parts) + 1)  # what the parts after each can read
            for i in range(len(parts) - 1, -1, -1):
                after[i] = after[i + 1] | parts[i].reach
            done = parts[0].reach
            mine = done - after[1] - self._shared
            found = list(dict.fromkeys(self._join(s, mine) for s in self.of(parts[0])))
            for i in range(1, len(parts)):
                done = done | parts[i].reach
                mine = done - after[i + 1] - self._shared
                more = self.of(parts[i])
                found = list(dict.fromkeys(self._join(a + b, mine) for a in found for b in more))
        self._memo[key] = found
        return found

    def connected(self, choice: _Choice) -> bool:
        """Whether every set ``choice`` may be is one connected piece, a session's rows aside."""
        return all(sum(p.held for p in self._join(s, choice.reach)) < 2 for s in self.of(choice))

    def whole(self, choice: _Choice) -> list[tuple[tuple[int, bool], ...]]:
        """Each distinct set of pieces ``choice``'s sets make, nothing beyond them: each piece by
        its least instance, and whether that has a never-true partner in the set. A session's rows
        alone are none: they relate what holds them, and are refused for nothing (REQ-665)."""
        return list(
            dict.fromkeys(
                tuple((p.least, p.named) for p in self._join(s, choice.reach) if p.held)
                for s in self.of(choice)
            )
        )


class _Resolver:
    def __init__(
        self,
        root: exp.Expr,
        resolve_table_id: Any,
        columns_of: Any,
        stored_name: Callable[[int, str], str] | None = None,
        session: bool = False,
    ) -> None:
        self._stored_name = stored_name
        # REQ-665: whether a session's rows relate the tables they are matched with, and the
        # instances that are such rows.
        self._session = session
        self.links: set[int] = set()
        self._number = statement_order(root)
        self._table_id = resolve_table_id
        self._columns_of = columns_of
        self._choices: dict[int, _Choice] = {}
        # A scope that is no union -> the choice each of its sources is, by the name it has there.
        self._sources: dict[int, dict[str, _Choice]] = {}
        # Instances two parts of one combination can both read (_Choice.private).
        self.shared: set[int] = set()
        # first branch's query -> (that branch's scope, the union's scope), for every union
        self._unions: dict[int, tuple[Scope, Scope]] = {}
        self.table_of: dict[int, int] = {}  # instance -> table id
        # a marked view's derived table, and each branch of its SQL -> (its instance, view id)
        self._view_scopes: dict[int, tuple[int, int]] = {}
        self._view_sources: set[int] = set()  # the marked derived tables themselves
        self.view_instances: set[int] = set()  # each marked view's own instance
        self.view_edges: set[frozenset[int]] = set()  # a view's instance and its SQL's instances
        self._layouts: dict[int, _Layout] = {}  # a scope -> its columns, read once (_Layout)
        # (scope, table, column) -> what resolve() and touched() trace it to. A statement whose
        # CTEs each read those before them (a path search's steps) has twice as many ways back
        # through them for each, all to the same answer. Kept only where the trace met no column
        # it was already tracing: what a column of a recursive CTE is there depends on where the
        # trace began. One that met none is on no such loop, so it is the same from anywhere.
        self._resolved: dict[tuple[int, str, str], set[_Base]] = {}
        self._touched: dict[tuple[int, str, str], set[int]] = {}
        self._resolve_met = 0  # the times each has met a column it was already tracing
        self._touched_met = 0

    def _layout(self, scope: Scope) -> _Layout:
        layout = self._layouts.get(id(scope))
        if layout is None:
            layout = self._layouts[id(scope)] = _Layout(scope)
        return layout

    def unions_of(self, scopes: list[Scope]) -> None:
        """Note the statement's unions, so a recursive CTE's reading of itself is known, and its
        marked views, each an instance of the view's registered table."""
        from provisa.compiler.view_expand import marked_view

        for scope in scopes:
            if scope.set_operation_scopes:
                first = scope.set_operation_scopes[0]
                self._unions[id(first.expression)] = (first, scope)
            for name, (_node, source) in scope.selected_sources.items():
                view = marked_view(name)
                if view is None or not isinstance(source, Scope):
                    continue
                # A view keyed schema.name (an ontology Class, REQ-2163) is its schema's table.
                schema, _, name = view.rpartition(".")
                view_id = self._table_id(
                    exp.Table(
                        this=exp.to_identifier(name),
                        db=exp.to_identifier(schema) if schema else None,
                    )
                )
                if view_id is None:
                    continue
                instance = self._number[id(source.expression)]
                self.table_of[instance] = view_id
                self.view_instances.add(instance)
                self._view_sources.add(id(source))
                for body in _bodies(source):
                    self._view_scopes[id(body)] = (instance, view_id)

    def _rows_of(self, source: Any) -> Any:
        """``source`` as the scope whose instances a reader of it combines with. A recursive CTE
        read from inside itself is a scope of its own over the CTE's first branch: the rows it
        goes on from start there, so that branch's instances are the ones combined with."""
        if isinstance(source, Scope):
            known = self._unions.get(id(source.expression))
            if known is not None and source is not known[0]:
                return known[0]
        return source

    def _columns_from(self, source: Any) -> Any:
        """``source`` as the scope its columns are computed in: for a recursive CTE read from
        inside itself, the whole CTE -- a column of it is any branch's."""
        if isinstance(source, Scope):
            known = self._unions.get(id(source.expression))
            if known is not None and source is not known[0]:
                return known[1]
        return source

    def _base(self, table: exp.Table) -> _Base | None:
        if self._session and _SESSION_ROWS in table.meta:
            instance = self.instance(table)
            self.links.add(instance)
            return _Base(instance, _SESSION_TABLE, "")
        table_id = self._table_id(table)
        if table_id is None:
            return None
        instance = self.instance(table)
        self.table_of[instance] = table_id
        return _Base(instance, table_id, "")

    def stored(self, table_id: int, name: str) -> str:
        """The stored name of the column of ``table_id`` the statement names ``name``."""
        return name if self._stored_name is None else self._stored_name(table_id, name)

    def instance(self, table: exp.Table) -> int:
        """The instance ``table``, a node of the statement, is."""
        return self._number[id(table)]

    def one(self, instances: frozenset[int]) -> _Choice:
        """The one set ``instances``."""
        return _Choice(_ONE, instances, (), instances)

    def any_of(self, parts: list[_Choice]) -> _Choice:
        """Each set of any of ``parts``: the branches of a union."""
        if len(parts) == 1:
            return parts[0]
        return _Choice(
            _ANY_OF, frozenset(), tuple(parts), frozenset().union(*(p.reach for p in parts))
        )

    def all_of(self, parts: list[_Choice]) -> _Choice:
        """One set of each of ``parts``, combined: the sources of one FROM."""
        if not parts:
            return self.one(frozenset())
        if len(parts) == 1:
            return parts[0]
        seen: set[int] = set()
        for part in parts:
            # An instance two parts can both read (a CTE read twice) is not either part's own.
            self.shared |= seen & part.reach
            seen |= part.reach
        return _Choice(_ALL_OF, frozenset(), tuple(parts), frozenset(seen))

    def choices(self, scope: Scope) -> _Choice:
        """The sets of instances ``scope`` combines: one set, or one per choice of branch where it
        reads a UNION (the branches of a union are alternatives, never combined with each other),
        unexpanded -- a statement reading the same unions again and again has a product of them
        far too many to list (#329: 4 ** 12)."""
        key = id(scope)
        if key in self._choices:
            return self._choices[key]
        # A recursive CTE reads itself: nothing more.
        self._choices[key] = self.one(frozenset())
        if scope.set_operation_scopes:
            found = self.any_of([self.choices(branch) for branch in scope.set_operation_scopes])
        else:
            per_source: dict[str, _Choice] = {}
            for name, (_node, source) in scope.selected_sources.items():
                if isinstance(source, exp.Table):
                    base = self._base(source)
                    per_source[name] = self.one(frozenset({base.instance}) if base else frozenset())
                elif isinstance(source, Scope):
                    alts = self.choices(self._rows_of(source))
                    if self._session and isinstance(source.expression, exp.Lateral):
                        # REQ-665: the rows it is joined to are combined with what its query reads.
                        alts = self.all_of([self.choices(s) for s in source.subquery_scopes])
                    if id(source) in self._view_sources:
                        # Read as the view: its own instance beside what its SQL reads. Only
                        # here, where it is read -- inside, its SQL is checked as written.
                        instance, _view_id = self._view_scopes[id(source)]
                        self.view_edges.update(frozenset({instance, i}) for i in alts.reach)
                        alts = self.all_of([alts, self.one(frozenset({instance}))])
                    per_source[name] = alts
            self._sources[key] = per_source
            found = self.all_of(list(per_source.values()))
        self._choices[key] = found
        return found

    def source(self, scope: Scope, item: exp.Expr) -> _Choice:
        """The sets of instances ``item``, of ``scope``'s FROM or a join of it, combines."""
        self.choices(scope)
        held = self._sources[id(scope)]
        return self.all_of([held[name] for name in _names_in(item) if name in held])

    def around(self, scope: Scope, inside: set[int]) -> _Choice:
        """The sets of instances ``scope`` combines but for those of the sources ``inside``, by
        the id() of each's scope."""
        self.choices(scope)
        held = self._sources[id(scope)]
        reads = scope.selected_sources.items()
        return self.all_of([held[n] for n, (_, source) in reads if id(source) not in inside])

    def alternatives(self, scope: Scope) -> list[frozenset[int]]:
        """Each set of instances ``scope`` combines, listed (:meth:`choices`, expanded)."""
        return project(self.choices(scope), None)

    def _has_column(self, source: Any, name: str) -> bool:
        source = self._columns_from(source)
        if isinstance(source, exp.Table):
            table_id = self._table_id(source)
            return table_id is not None and name in self._columns_of(table_id)
        if isinstance(source, Scope):
            branches = source.set_operation_scopes or [source]
            return any(self._layout(b).gives(name) for b in branches)
        return False

    def resolve(
        self, scope: Scope, column: exp.Column, seen: frozenset = frozenset()
    ) -> set[_Base]:
        """The base columns ``column`` of ``scope`` names; empty for a computed value, a column of
        no registered table, and a name nothing in reach holds."""
        marker = (id(scope), column.table, column.name)
        if marker in seen:
            self._resolve_met += 1
            return set()
        kept = self._resolved.get(marker)
        if kept is None:
            met = self._resolve_met
            kept = self._resolve(scope, column, seen | {marker})
            if self._resolve_met == met:
                self._resolved[marker] = kept
        return kept

    def _resolve(self, scope: Scope, column: exp.Column, seen: frozenset) -> set[_Base]:
        if column.table:
            # A CTE the statement names without reading it in this FROM still relates its rows
            # to the rows around the reference: it is resolved as the CTE it names.
            sources = [scope.sources.get(column.table) or scope.cte_sources.get(column.table)]
        else:
            sources = [
                source
                for _node, source in scope.selected_sources.values()
                if self._has_column(source, column.name)
            ]
        sources = [self._columns_from(s) for s in sources if s is not None]
        if not sources:
            # Not of this scope: a column of the statement around it (a correlated reference).
            return self.resolve(scope.parent, column, seen) if scope.parent is not None else set()
        out: set[_Base] = set()
        for source in sources:
            if isinstance(source, exp.Table):
                base = self._base(source)
                if base is not None and base.instance in self.links:
                    if column.name in source.meta[_SESSION_ROWS]:
                        out.add(replace(base, column=column.name))
                elif base is not None:
                    named = self.stored(base.table_id, column.name)
                    out.add(_Base(base.instance, base.table_id, named))
            elif isinstance(source, Scope):
                out |= self._projection(source, column.name, seen)
        return out

    def touched(self, scope: Scope, column: exp.Column, seen: frozenset = frozenset()) -> set[int]:
        """Every instance ``column`` of ``scope`` draws on: the one it names, or, where it names a
        value a CTE or a derived table computes, each instance that value is computed from."""
        marker = (id(scope), column.table, column.name)
        if marker in seen:
            self._touched_met += 1
            return set()
        kept = self._touched.get(marker)
        if kept is None:
            met = self._touched_met
            kept = self._touch(scope, column, seen | {marker})
            if self._touched_met == met:
                self._touched[marker] = kept
        return kept

    def _touch(self, scope: Scope, column: exp.Column, seen: frozenset) -> set[int]:
        plain = self.resolve(scope, column)
        if plain and not any(b.column == _NODE for b in plain):
            return {b.instance for b in plain}
        if column.table:
            sources = [scope.sources.get(column.table) or scope.cte_sources.get(column.table)]
        else:
            sources = [
                source
                for _node, source in scope.selected_sources.values()
                if self._has_column(source, column.name)
            ]
        sources = [self._columns_from(s) for s in sources if s is not None]
        if not sources:
            return self.touched(scope.parent, column, seen) if scope.parent is not None else set()
        out: set[int] = set()
        for source in sources:
            if not isinstance(source, Scope):
                continue
            layout = self._layout(source)
            for index, (branch, name) in enumerate(layout.by_position(column.name)):
                for select in layout.named(index, name):
                    for inner in select.find_all(exp.Column):
                        if not _orders_a_window(inner, select):
                            out |= self.touched(branch, inner, seen)
        return out

    def identity(self, scope: Scope, side: exp.Expr) -> set[_Base]:
        """The rows whose graph identity ``side`` of ``scope`` is, where that is what it is: a
        column tracing to one or to an end of a session's relationship, an identity as the graph
        compiler writes it (:func:`as_node_identity`), or the ``id`` of a node read whole."""
        whole = _id_read_of(side)
        if whole is not None:
            nodes = self.resolve(scope, whole)
            if any(b.column != _NODE for b in nodes):
                return set()
            return {replace(b, column=_IDENTITY) for b in nodes}
        if isinstance(side, exp.Column):
            found = self.resolve(scope, side)
            ends = all(b.column == _IDENTITY or b.instance in self.links for b in found)
            return found if ends else set()
        if _IDENTITY_OF not in side.meta:
            return set()
        read: dict[tuple[int, int], set[str]] = {}
        for column in side.find_all(exp.Column):
            for b in self.resolve(scope, column):
                # Read through a view, the row is the view's own.
                of = b.views[-1] if b.views else b
                read.setdefault((of.instance, of.table_id), set()).add(of.column)
        if len(read) != 1:
            return set()
        [((instance, table_id), key)] = read.items()
        return {_Base(instance, table_id, _IDENTITY, key=frozenset(key))}

    def _held(self, scope: Scope, value: exp.Expr) -> set[_Base]:
        """The rows ``value``, computed in ``scope``, is the identity of, or the whole of."""
        node = _object_id(value)
        if node is None:
            return self.identity(scope, value)
        return {replace(b, column=_NODE) for b in self.identity(scope, node.unnest())}

    def _projection(self, scope: Scope, name: str, seen: frozenset) -> set[_Base]:
        if scope.set_operation_scopes:
            return set().union(
                *(self._projection(b, n, seen) for b, n in self._layout(scope).by_position(name))
            )
        out: set[_Base] = set()
        named = False  # the scope projects a column of this name
        for select in self._layout(scope).reading(0, name):
            inner = select.unalias()
            if select.is_star:
                table = inner.table if isinstance(inner, exp.Column) else ""
                out |= self.resolve(scope, exp.column(name, table=table or None), seen)
            elif select.alias_or_name == name and isinstance(inner, exp.Column):
                named = True
                passed = self.resolve(scope, inner, seen)
                if id(scope) in self._view_scopes:
                    # A column a view passes through is also a column of the view.
                    instance, view_id = self._view_scopes[id(scope)]
                    own = _Base(instance, view_id, name)
                    passed = {replace(b, views=(*b.views, own)) for b in passed}
                out |= passed
            elif (
                select.alias_or_name == name
                and self._session
                and not isinstance(inner, exp.Column)
                and (held := self._held(scope, inner))
            ):
                out |= held
            elif select.alias_or_name == name and id(scope) in self._view_scopes:
                # A constant or an expression a view gives: a column of the view itself.
                instance, view_id = self._view_scopes[id(scope)]
                out.add(_Base(instance, view_id, name))
        if not out and named and id(scope) in self._view_scopes:
            # A column a view takes from a value computed below it (a derived table's aggregate
            # or expression) is no base column: it is a column of the view itself (#270).
            instance, view_id = self._view_scopes[id(scope)]
            return {_Base(instance, view_id, name)}
        if (
            out
            and id(scope) in self._view_scopes
            and all(b.instance in self.view_instances for b in out)
        ):
            # A constant a view reads from a view it reads is a constant it gives: a column of
            # the outermost view that gives it.
            instance, view_id = self._view_scopes[id(scope)]
            return {_Base(instance, view_id, name)}
        return out


#: How many of the hops of a walk that is one recursion over too many are judged first.
_JUDGED_FIRST = 8


def _of_few_hops(tree: exp.Expr) -> exp.Expr | None:
    """``tree`` with each Cypher walk that is one recursion over more relationships than a walk is
    written out over (``sql_selection.MOST_TAKEN``) taking a few of them, one for each set of tables
    its hops read; None where it holds none. What those few combine outside the relationships the
    whole walk does, at a cost that does not grow with the rest."""
    wide = [
        n
        for n, cte in enumerate(tree.find_all(exp.CTE))
        if cte.alias.startswith(WALK) and sum(1 for _ in cte.find_all(exp.Union)) >= MOST_TAKEN
    ]
    if not wide:
        return None
    tree = tree.copy()
    walks = list(tree.find_all(exp.CTE))
    for walk in (walks[n] for n in wide):
        unions = [u for u in walk.find_all(exp.Union) if not isinstance(u.parent, exp.Union)]
        for union in reversed(unions):  # one inside another's arm before that arm is taken
            arms: dict[tuple[str, ...], exp.Expr] = {}
            pending: list[exp.Expr] = [union]
            while pending:
                arm = pending.pop()
                if isinstance(arm, exp.Union):
                    pending += [arm.expression, arm.this]
                    continue
                tables = [t for item in _read_by(arm) for t in item.find_all(exp.Table)]
                arms.setdefault(tuple(t.name for t in tables), arm)
            *others, last = arms.values()  # the recursive term is the last
            whole: exp.Expr | None = None
            for arm in [*others[: _JUDGED_FIRST - 1], last]:
                kept = arm.copy()
                whole = (
                    kept
                    if whole is None
                    else exp.Union(this=whole, expression=kept, distinct=False)
                )
            union.replace(whole)
    return tree


def _query_of(scope: Scope) -> exp.Expr | None:
    """The SELECT or set operation ``scope`` is of, inside whatever wraps it; None for none."""
    query: Any = scope.expression
    while not isinstance(query, (exp.Select, exp.SetOperation)):
        query = query.args.get("this")
        if not isinstance(query, exp.Expr):
            return None
    return query


def _read_by(select: exp.Expr) -> list[exp.Expr]:
    """What ``select`` reads: its FROM and its joins."""
    from_ = select.args.get("from_")
    return [*([from_] if from_ is not None else []), *(select.args.get("joins") or [])]


def _names_in(item: exp.Expr) -> list[str]:
    """The name of each source ``item``, of a FROM or a join, reads: one, or each of those it
    joins in brackets."""
    names: list[str] = []
    pending = [item.this]
    while pending:
        node = pending.pop()
        pending += [join.this for join in node.args.get("joins") or []]
        if (
            isinstance(node, exp.Subquery)
            and not node.alias
            and isinstance(node.this, (exp.Table, exp.Subquery))
        ):
            pending.append(node.this)
        else:
            names.append(node.alias_or_name)
    return names


def _is_outer(read: exp.Expr) -> bool:
    """Whether ``read`` is a join whose rows may come out as nulls: a LEFT or a FULL one."""
    return isinstance(read, exp.Join) and read.side in ("LEFT", "FULL")


def _session_apart(tree: exp.Expr) -> exp.Expr | None:  # REQ-665
    """``tree`` with each reading of a CTE written out where it is read, or None where it walks no
    relationship of a session, or cannot be written out (a CTE reading itself, or too many).

    The graph compiler reads two patterns of one label from one CTE, one instance to the guard.
    Related along a session's relationship, every other pattern of the two labels would be related
    with it, which nothing approves: so here each reading has instances of its own."""
    if not any(len(t.meta.get(_SESSION_ROWS, ())) > 1 for t in tree.find_all(exp.Table)):
        return None
    tree = tree.copy()
    left = _MOST_APART
    while (around := tree.find(exp.With)) is not None:
        # The first of its WITH, which reads none beside it but itself.
        cte = around.expressions[0]
        readings = [t for t in tree.find_all(exp.Table) if not t.db and t.name == cte.alias]
        itself = any(not t.db and t.name == cte.alias for t in cte.this.find_all(exp.Table))
        named = sum(1 for c in tree.find_all(exp.CTE) if c.alias == cte.alias)
        # Read once, it is moved; each reading more is a copy of it.
        left -= max(0, len(readings) - 1) * sum(1 for _ in cte.this.walk())
        if itself or named > 1 or left < 0:
            return None
        if any(v for t in readings for k, v in t.args.items() if k not in _A_READING):
            return None  # a sample or a pivot of it, say: not its rows as they are
        for table in readings:
            alias = exp.TableAlias(
                this=exp.to_identifier(table.alias_or_name, quoted=True),
                columns=[c.copy() for c in cte.args["alias"].columns],
            )
            # What it is joined to in brackets is moved, a reading of the same CTE there with it.
            joins = table.args.get("joins")
            table.replace(exp.Subquery(this=cte.this.copy(), alias=alias, joins=joins))
        cte.pop()
        if not around.expressions:
            around.pop()
    return tree


def unrelated_tables(
    tree: exp.Expr,
    *,
    resolve_table_id: Any,
    columns_of: Any,
    registered: Set[tuple[int, int, str, str]],
    exempt_table: Any,
    same_remote_source: Any,
    computed: Set[tuple[int, int, str, str]] = frozenset(),
    constants: Set[tuple[int, int, str, str]] = frozenset(),
    primary_keys: Mapping[int, frozenset[str]] | None = None,
    composite: CompositeKeys = NO_COMPOSITE_KEYS,
    stored_name: Callable[[int, str], str] | None = None,
) -> list[Unrelated]:
    """The pairs of registered tables ``tree`` combines outside the ``registered`` relationships
    -- (table id, table id, column, column), both directions -- the conditions it writes, then
    the tables it combines with nothing, each in the order it reads them. ``computed``: the relationships
    registered with a computed side, as (table id, table id, form, form), both directions, each
    form as :func:`registered_form` writes it. ``constants``: those whose source side is a
    constant, as (source table id, target table id, the constant, the target side's form) -- the
    target's rows matching the constant are related to every row of the source. ``exempt_table(table_id)``: a table
    any table may be read beside (the meta and ops domains). ``same_remote_source(a, b)``: two
    tables of one remote source, whose own model relates them, with no relationship registered
    between them here.

    A table paired with ITSELF needs no relationship in exactly two cases (REQ-603). The same
    row: equality on the table's whole registered primary key (``primary_keys``) re-reads the
    row and reaches no other; a table with no registered key has no such case. A filter only:
    IN / NOT IN / EXISTS / NOT EXISTS over the same table decides which rows appear and brings
    no second copy's columns out. Anything else that brings out a second copy of the table is a
    pairing like any other, and needs a relationship registered from the table to itself.

    ``composite``: the registered relationships' keys of more than one column, both directions
    (:func:`composite_keys`). A pair of columns registered only as part of such a key relates two
    instances only when the statement equates every column pair of that key between them
    (REQ-1586); on part of it, it relates rows the relationship does not, and is refused as
    PARTIAL_KEY.

    ``columns_of(table_id)``: every name a statement reads a column of the table by;
    ``stored_name(table_id, name)``: the stored name of the one it reads by ``name``, which the
    relationships are registered by -- itself where none is given.

    A Cypher walk that is one recursion over too many relationships to write out is judged on a few
    of them first (:func:`_of_few_hops`): what refuses those refuses it.

    REQ-665: a statement so refused that walks a relationship of the caller's own session is
    judged with each such relationship approved, for the rows it relates
    (:func:`_session_apart`)."""

    def judged(statement: exp.Expr, session: bool = False) -> list[Unrelated]:
        return _unrelated_tables(
            statement,
            resolve_table_id,
            columns_of,
            registered,
            exempt_table,
            same_remote_source,
            computed,
            constants,
            primary_keys or {},
            composite,
            stored_name,
            session,
        )

    few = _of_few_hops(tree)
    found = (judged(few) if few is not None else []) or judged(tree)
    apart = _session_apart(tree) if found else None
    return found if apart is None else judged(apart, session=True)


def _unrelated_tables(tree: exp.Expr, *rules: Any) -> list[Unrelated]:
    """:func:`unrelated_tables` of each query of ``tree``, by ``rules``."""
    queries = [tree] if isinstance(tree, exp.Query) else []
    if not queries:
        queries = [q for q in tree.find_all(exp.Query) if q.find_ancestor(exp.Query) is None]
    found: list[Unrelated] = []
    for query in queries:
        root = build_scope(query)
        if root is not None:
            found += _unrelated_in(root, *rules)
    return found


def _orders_a_window(column: exp.Column, select: exp.Expr) -> bool:
    """Whether ``column`` only partitions or orders a window function of ``select`` (REQ-603,
    amended 2026-11-07). A filter on such a result -- ROW_NUMBER() ... = 1, the latest row per
    group -- reads a rank of rows the window's own query already combined, where its joins are
    held to the rule; it matches no rows of one table with another. A column the window function
    takes as its argument (LAG(v.id)) is a value it gives, and still touches its table."""
    node: exp.Expr = column
    while node is not select and node.parent is not None:
        parent = node.parent
        if isinstance(parent, exp.Window) and node is not parent.this:
            return True
        node = parent
    return False


def _yields_no_row(query: exp.Expr) -> bool:
    """Whether ``query`` is a SELECT whose WHERE is FALSE: no row of what it reads comes out."""
    where = query.args.get("where") if isinstance(query, exp.Select) else None
    return where is not None and isinstance(where.this, exp.Boolean) and where.this.this is False


def _is_filter(query: exp.Expr) -> bool:
    """Whether ``query`` is the subquery of an IN / NOT IN / EXISTS / NOT EXISTS: one that
    decides which rows of the statement around it appear, and gives it none of its own."""
    node, parent = query, query.parent
    while isinstance(parent, (exp.Subquery, exp.Paren)):
        node, parent = parent, parent.parent
    if isinstance(parent, exp.Exists):
        return True
    return isinstance(parent, exp.In) and parent.args.get("query") is node


def _own_columns(scope: Scope) -> list[exp.Column]:
    """The columns written in ``scope``'s own query. sqlglot's ``Scope.columns`` also lists a
    nested scope's columns it cannot place there (a derived table's GROUP BY column, say), as
    candidates for a correlated reference; each is judged in the scope it is written in, which
    resolves it outward when it is one."""
    query = scope.expression
    if not isinstance(query, exp.Query):
        return list(scope.columns)
    return [c for c in scope.columns if c.find_ancestor(exp.Query) is query]


def _query_around(scope: Scope, column: exp.Column) -> Scope | None:
    """The query around ``scope`` whose FROM holds the relation ``column``, written in ``scope``,
    names; None where that relation is one of ``scope``'s own, or is in no FROM around it."""
    if column.table in scope.selected_sources:
        return None
    at = scope.parent
    while at is not None and column.table not in at.selected_sources:
        at = at.parent
    return at


def _derived_side(scope: Scope, column: exp.Column) -> str | None:
    """``column`` as written when it is read through a derived table or a CTE of the scope it is
    named in (or one around it) -- not a plain table's alias, which names its table -- else None."""
    at: Scope | None = scope
    while at is not None and column.table:
        source = at.sources.get(column.table) or at.cte_sources.get(column.table)
        if source is not None:
            return None if isinstance(source, exp.Table) else column.sql(dialect="postgres")
        at = at.parent
    return None


def _cast_column(side: exp.Expr) -> exp.Expr:
    """``side``, or the column it casts: a join of two columns whose types are not implicitly
    coercible casts each side (sql_rewrite.join_equality, REQ-1586), and that equality is the
    relationship's own. Only a plain CAST of a plain column; anything else is ``side`` as it is."""
    if type(side) is exp.Cast:
        inner = side.this.unnest()
        if isinstance(inner, exp.Column):
            return inner
    return side


def _conjuncts(condition: exp.Expr | None) -> list[exp.Expr]:
    """``condition`` as the conditions it ANDs together."""
    if condition is None:
        return []
    node = condition.unnest()
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _joined(instances: list[int], edges: set[frozenset[int]]) -> bool:
    """Whether ``edges`` connect every one of ``instances``."""
    reached, frontier = {instances[0]}, [instances[0]]
    while frontier:
        at = frontier.pop()
        for edge in edges:
            if at in edge:
                for other in edge - reached:
                    reached.add(other)
                    frontier.append(other)
    return set(instances) <= reached


def _unrelated_in(
    root: Scope,
    resolve_table_id: Any,
    columns_of: Any,
    registered: Set[tuple[int, int, str, str]],
    exempt_table: Any,
    same_remote_source: Any,
    computed: Set[tuple[int, int, str, str]],
    constants: Set[tuple[int, int, str, str]],
    primary_keys: Mapping[int, frozenset[str]],
    composite: CompositeKeys,
    stored_name: Callable[[int, str], str] | None,
    session: bool,
) -> list[Unrelated]:
    resolver = _Resolver(root.expression, resolve_table_id, columns_of, stored_name, session)
    # (instance, instance) -> the composite-key column pairs the statement equates between them,
    # each in both directions as (table id, table id, column, column)
    part_of_key: dict[frozenset[int], set[tuple[int, int, str, str]]] = {}
    # (instance, instance) of one table -> the key columns the statement equates between them
    same_row: dict[frozenset[int], set[str]] = {}
    # instance -> the IN / EXISTS subquery it is read in, innermost (absent: in none)
    filter_of: dict[int, int] = {}
    # instance -> the (side's form, constant) equalities the statement holds it to
    held_to: dict[int, set[tuple[str, str]]] = {}
    never_true: set[frozenset[int]] = set()
    scopes = list(root.traverse())
    resolver.unions_of(scopes)
    for scope in scopes:  # outermost last in traverse(): an inner filter's instances keep theirs
        if _is_filter(scope.expression):
            for instance in resolver.choices(scope).reach:
                filter_of.setdefault(instance, id(scope))
    # REQ-603 (amended 2026-12-07): an instance read where no row comes out -- a query whose
    # WHERE is FALSE, as a Cypher walk no relationship reaches reads its far end -- gives the
    # statement none of its rows, so it is matched with nothing and combined with nothing.
    unread = {
        instance
        for scope in scopes
        if _yields_no_row(scope.expression)
        for instance in resolver.choices(scope).reach
    }
    by_query = {id(s.expression): s for s in scopes}
    edges: set[frozenset[int]] = set()  # registered pairings, by instance pair
    # Each set of instances combined, by the choice of union branches it may be (_Choice).
    groups: list[_Choice] = []
    # Each refusal -> where it is named: a condition the statement writes before the tables left
    # combined with nothing, often for want of it; then by the two instances it is first made of.
    found: dict[Unrelated, tuple[bool, int, int]] = {}
    table_of = resolver.table_of

    def refuse(item: Unrelated, a: int, b: int) -> None:
        at = (item.reason in (NO_CONDITION, NEVER_TRUE), min(a, b), max(a, b))
        found[item] = min(at, found.get(item, at))

    def exempt(instance: int) -> bool:
        return instance in unread or instance in resolver.links or exempt_table(table_of[instance])

    def pair(
        left: set[_Base],
        right: set[_Base],
        written: exp.Expr | None = None,
        sides: tuple[str | None, str | None] = (None, None),
    ) -> None:
        """A pairing of columns the statement makes: registered, or refused -- naming the
        condition as written, and each side of it read through a derived table or a CTE
        (``sides``), when the statement writes one."""
        if any(b.column in (_IDENTITY, _NODE) for b in left | right):
            # A node's identity, or the node whole, is no column of its table, and equals none.
            other_matching({b.instance for b in left | right})
            return
        rights = _in_order(right)
        for a in _in_order(left):
            for b in rights:
                if a.instance == b.instance or exempt(a.instance) or exempt(b.instance):
                    continue
                through = next(
                    (
                        (x, y)
                        for x in a.as_read()
                        for y in b.as_read()
                        if (a.views or b.views)
                        and x.instance != y.instance
                        and (x.table_id, y.table_id, x.column, y.column) in registered
                    ),
                    None,
                )
                if through is not None:
                    # Related along a relationship of a view one side is read through.
                    edges.add(frozenset({through[0].instance, through[1].instance}))
                    continue
                if a.table_id == b.table_id and filters_only(a.instance, b.instance):
                    edges.add(frozenset({a.instance, b.instance}))
                    continue
                if (
                    a.table_id == b.table_id
                    and a.column == b.column
                    and a.column in primary_keys.get(a.table_id, ())
                    and (a.table_id, b.table_id, a.column, b.column) not in registered
                ):
                    # Settled once every condition is read: the same row only on the whole key.
                    same_row.setdefault(frozenset({a.instance, b.instance}), set()).add(a.column)
                    continue
                if (a.table_id, b.table_id, a.column, b.column) in composite.parts:
                    # Settled once every condition is read: related only on the whole key.
                    part_of_key.setdefault(frozenset({a.instance, b.instance}), set()).update(
                        {
                            (a.table_id, b.table_id, a.column, b.column),
                            (b.table_id, a.table_id, b.column, a.column),
                        }
                    )
                    continue
                if (a.table_id, b.table_id, a.column, b.column) in registered or same_remote_source(
                    a.table_id, b.table_id
                ):
                    edges.add(frozenset({a.instance, b.instance}))
                else:
                    (x, x_said), (y, y_said) = sorted(
                        ((a, sides[0]), (b, sides[1])), key=lambda c: (c[0].table_id, c[0].column)
                    )
                    refuse(
                        Unrelated(
                            x.table_id,
                            y.table_id,
                            UNREGISTERED,
                            x.column,
                            y.column,
                            written=None if written is None else written.sql(dialect="postgres"),
                            left_written=x_said,
                            right_written=y_said,
                        ),
                        a.instance,
                        b.instance,
                    )

    def filters_only(a: int, b: int) -> bool:
        """Whether one of two instances is read in an IN / EXISTS subquery the other is outside
        of: the subquery filters the other's rows and none of its own come out."""
        return filter_of.get(a) != filter_of.get(b)

    def other_matching(instances: set[int]) -> None:
        """Instances matched by something other than a column equality."""
        held = sorted(i for i in instances if not exempt(i))
        tables = sorted({table_of[i] for i in held})
        if len(held) >= 2 and _joined(held, resolver.view_edges):
            # A view's instance and what its SQL reads: one row of the view, nothing related.
            return
        if len(tables) == 1 and all(filters_only(a, b) for a in held for b in held if a < b):
            # One table filtered by its own rows, on whatever condition.
            edges.update(frozenset({a, b}) for a in held for b in held if a < b)
        elif len(held) >= 2:
            refuse(Unrelated(tables[0], tables[-1], NOT_EQUALITY), held[0], held[1])

    def session_matched(
        scope: Scope, filtered: frozenset[int], left: exp.Expr, right: exp.Expr
    ) -> bool:  # REQ-665
        """Whether a condition of ``scope`` equates two graph identities -- a node's, or an end of
        a session's relationship -- and so matches one node with itself: the rows a session's
        relationship relates to the node at its end, and a node's row with the same row again.
        ``filtered``: the instances whose rows come out only where the condition holds."""
        ends = [resolver.identity(scope, side) for side in (left, right)]
        pairs = [(a, b) for a in ends[0] for b in ends[1] if a.instance != b.instance]
        for a, b in pairs:
            if a.instance not in filtered and b.instance not in filtered:
                # Of two rows that come out where it does not hold too -- a filter of the statement
                # around it (NOT EXISTS), an outer join's -- it relates neither to the other.
                return False
            if (
                a.table_id == b.table_id != _SESSION_TABLE
                and not a.key == b.key == primary_keys.get(a.table_id)
            ):
                return False  # the same row only on its table's whole registered key
        # Identities of two tables are never equal: where they are equated, no row comes out.
        edges.update(frozenset({a.instance, b.instance}) for a, b in pairs)
        return all(ends)

    def columns_paired(scope: Scope, condition: exp.Expr, left: exp.Expr, right: exp.Expr) -> bool:
        """Whether ``condition`` equates two columns, ``left`` and ``right``, which pair() then
        judges."""
        if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
            return False
        left_bases = resolver.resolve(scope, left)
        right_bases = resolver.resolve(scope, right)
        if not (left_bases and right_bases):
            return False
        sides = (_derived_side(scope, left), _derived_side(scope, right))
        pair(left_bases, right_bases, condition if sides != (None, None) else None, sides)
        return True

    def unmatched(scope: Scope) -> list[_Choice]:  # REQ-665
        """For each outer join of ``scope``, what comes out where it and those after it match
        nothing: what ``scope`` reads but for what they bring, and for each join after them whose
        condition reads of that."""
        query = _query_of(scope)
        if not isinstance(query, exp.Select):
            return []
        read = _read_by(query)
        own = {id(c) for c in _own_columns(scope)}
        found: list[_Choice] = []
        for first in (n for n, r in enumerate(read) if _is_outer(r)):
            kept = [resolver.source(scope, r) for r in read[:first]]
            missing: set[int] = set()
            for after in read[first:]:
                on = after.args.get("on")
                columns = [] if on is None else [c for c in on.find_all(exp.Column) if id(c) in own]
                drawn = set().union(*(resolver.touched(scope, c) for c in columns))
                if _is_outer(after) or drawn & missing:
                    missing |= resolver.source(scope, after).reach
                else:
                    kept.append(resolver.source(scope, after))
            found.append(resolver.all_of(kept))
        return found

    def beside_outer_joins(scope: Scope, instance: int) -> None:  # REQ-665
        """Combine the rows around ``scope`` that it reads ``instance`` of with what it gives where
        an outer join matches nothing, and with each query between: those come out for every row
        around them, whatever the join's own condition relates."""
        inside: list[Scope] = []
        at: Scope | None = scope
        while at is not None and instance not in resolver.choices(at).reach:
            inside.append(at)
            at = at.parent
        if at is None:  # of no query around it: that row alone, with what ``scope`` gives
            inside, around = [scope], resolver.one(frozenset({instance}))
        else:
            around = resolver.around(at, {id(s) for s in inside})
        for between in inside:
            if isinstance(between.expression, exp.Select):
                given = unmatched(between)
                if between is not scope:
                    given.append(resolver.choices(between))
                groups.extend(resolver.all_of([g, around]) for g in given)

    for scope in scopes:
        own = resolver.choices(scope)
        groups.append(own)
        reach = own.reach
        mine = {id(c) for c in _own_columns(scope)}
        query = _query_of(scope)
        conditions: list[exp.Expr] = []
        # REQ-665: an outer join's own condition -> the instances it joins: it filters those alone.
        joins_only: dict[int, frozenset[int]] = {}
        if isinstance(query, exp.Select):
            read_before = _read_by(query)[:1]
            for join in query.args.get("joins") or []:
                on = join.args.get("on")
                if session and _is_outer(join):
                    # Every row of what is read before it comes out, matched or not: they are
                    # related by themselves, never by what the join brings.
                    groups.append(resolver.all_of([resolver.source(scope, r) for r in read_before]))
                if session and join.side:
                    # A RIGHT or FULL join keeps what it joins too, so it filters nothing here.
                    left_joined = join.side == "LEFT"
                    only = resolver.source(scope, join).reach if left_joined else frozenset()
                    joins_only.update((id(c), only) for c in _conjuncts(on))
                read_before.append(join)
                conditions += _conjuncts(on)
                if isinstance(on, exp.Boolean) and on.this is False:
                    # Joined on FALSE: what a pattern naming a relationship that does not
                    # connect its two tables lowers to.
                    joined_source = scope.sources.get(join.this.alias_or_name)
                    if isinstance(joined_source, exp.Table):
                        false_of = resolver.instance(joined_source)
                        if false_of in table_of:
                            for other in reach - {false_of}:
                                never_true.add(frozenset({false_of, other}))
                named = [u.name for u in join.args.get("using") or []]
                joined = join.this
                source = scope.sources.get(joined.alias_or_name)
                if join.args.get("method") == "NATURAL" and source is not None:
                    named = sorted(
                        self_columns(resolver, source) & others_columns(resolver, scope, source)
                    )
                for name in named:
                    # USING (c) and NATURAL pair the joined table's c with every other c in reach.
                    inside = resolver.resolve(scope, exp.column(name, table=joined.alias_or_name))
                    around = resolver.resolve(scope, exp.column(name)) - inside
                    pair(inside, around)
            where = query.args.get("where")
            conditions += _conjuncts(where.this if where is not None else None)
            having = query.args.get("having")
            # A HAVING condition over aggregates compares totals, not rows of two tables; one
            # with no aggregate in it compares group keys, and is held to the rule.
            conditions += [
                c
                for c in _conjuncts(having.this if having is not None else None)
                if c.find(exp.AggFunc) is None
            ]
        # A walk's own check that it takes no relationship twice, as the graph compiler wrote it
        # (provisa.compiler.walk_checks): the maintainer's one exemption from this rule.
        checks: list[exp.Expr] = []
        others: list[exp.Expr] = []
        for c in conditions:  # each written out once: a walk's check is known by its whole text
            (checks if walk_checks.compiled(c) else others).append(c)
        conditions = others

        def one_instance(side: exp.Expr, scope: Scope = scope, mine: set[int] = mine) -> int | None:
            """The one instance every column of ``side`` is a plain column of, else None. A
            session's rows are none: no relationship registered is of a column of theirs."""
            columns = [side] if isinstance(side, exp.Column) else list(side.find_all(exp.Column))
            drawn: set[int] = set()
            for column in columns:
                if id(column) not in mine:
                    return None  # a column of another scope: not a side of one table
                bases = resolver.resolve(scope, column)
                if len(bases) != 1:
                    return None
                drawn |= {b.instance for b in bases}
            return next(iter(drawn)) if len(drawn) == 1 and not drawn & resolver.links else None

        for condition in conditions:
            tested = condition.this.unnest() if isinstance(condition, exp.Not) else condition
            if isinstance(tested, exp.In) and tested.args.get("query") is not None:
                inner = by_query.get(id(tested.args["query"].this))
                if inner is not None:
                    left = tested.this.unnest()
                    given: set[_Base] = set()
                    drawn: set[int] = set()
                    # What the subquery's selected column reads, where it reads it through a
                    # derived table or a CTE of its own scope (the first branch that does).
                    given_said: str | None = None
                    for branch in inner.set_operation_scopes or [inner]:
                        selects = _selects(branch)
                        only = selects[0].unalias() if len(selects) == 1 else None
                        if isinstance(only, exp.Column):
                            given |= resolver.resolve(branch, only)
                            given_said = given_said or _derived_side(branch, only)
                        drawn |= resolver.choices(branch).reach
                    mine_plain = (
                        resolver.resolve(scope, left) if isinstance(left, exp.Column) else set()
                    )
                    touching: set[int] = set()
                    in_views: set[int] = set()
                    for column in left.find_all(exp.Column):
                        touching |= resolver.touched(scope, column)
                        # A column a marked view passes through is that view's column too.
                        in_views |= {
                            v.instance for b in resolver.resolve(scope, column) for v in b.views
                        }
                    # x IN (SELECT y ...) matches the rows around it with the rows selected, and
                    # with the view each side is read through, along whose relationship pair()
                    # relates them.
                    for outer_part in project(own, touching):
                        if outer_part:
                            groups.append(
                                resolver.all_of(
                                    [resolver.one(outer_part | in_views), resolver.choices(inner)]
                                )
                            )
                    if mine_plain and given:
                        sides = (
                            _derived_side(scope, left) if isinstance(left, exp.Column) else None,
                            given_said,
                        )
                        pair(
                            mine_plain,
                            given,
                            tested if sides != (None, None) else None,
                            sides,
                        )
                    elif touching and drawn:
                        other_matching(touching | drawn)
                    continue
            if (
                session
                and isinstance(condition, exp.EQ)
                and session_matched(
                    scope,
                    joins_only.get(id(condition), reach),
                    condition.left.unnest(),
                    condition.right.unnest(),
                )
            ):
                continue
            columns = [c for c in condition.find_all(exp.Column) if id(c) in mine]
            touching = set()
            for column in columns:
                touching |= resolver.touched(scope, column)
            if len({i for i in touching if not exempt(i)}) < 2:
                # A condition on one table relates it to no other -- unless it is the constant
                # side of a registered relationship, which the connecting below reads.
                if isinstance(condition, exp.EQ) and len(touching) == 1:
                    sides = (condition.left.unnest(), condition.right.unnest())
                    for value, other in (sides, sides[::-1]):
                        one = one_instance(other) if isinstance(value, exp.Literal) else None
                        if one is not None:
                            form = form_of(other, partial(resolver.stored, table_of[one]))
                            held_to.setdefault(next(iter(touching)), set()).add(
                                (form, value.sql(dialect="postgres"))
                            )
                continue
            if isinstance(condition, exp.EQ):
                left_side, right_side = condition.left.unnest(), condition.right.unnest()
                if columns_paired(scope, condition, left_side, right_side):
                    continue
                # A registered relationship's own condition, where one side of it is computed.
                left_one = one_instance(left_side)
                right_one = one_instance(right_side)
                if left_one is not None and right_one is not None:
                    key = (
                        table_of[left_one],
                        table_of[right_one],
                        form_of(left_side, partial(resolver.stored, table_of[left_one])),
                        form_of(right_side, partial(resolver.stored, table_of[right_one])),
                    )
                    if key in computed:
                        edges.add(frozenset({left_one, right_one}))
                        continue
                # Two columns, a side cast as a join of mismatched types casts it (REQ-1586).
                left_column, right_column = _cast_column(left_side), _cast_column(right_side)
                if columns_paired(scope, condition, left_column, right_column):
                    continue
            # Judged within each choice of union branch: a condition on a union's output touches
            # one instance per branch, and the branches are alternatives, never matched together.
            beyond = touching - reach
            for part in project(own, touching):
                other_matching(set(part) | beyond)
        # A column of the statement around it: a correlated subquery is combined with the
        # instance it reaches out to.
        # What a walk's check reads of the walk is every row the walk met, each related where the
        # walk is read: in the FROM the subquery's other columns tie it to, which relates its own
        # tables. What the check reads of any other query is combined with the subquery by the
        # check alone, and is held to the rule: a check stands in for no relationship. So is what
        # it reads beside a table the rule exempts, which relates nothing it is read beside.
        reading = _own_columns(scope)
        of_checks = {id(c) for check in checks for c in check.find_all(exp.Column)}
        tied = {
            _query_around(scope, c)
            for c in reading
            if of_checks
            and id(c) not in of_checks
            and any(not exempt(i) for i in resolver.touched(scope, c) - reach)
        } - {None}
        for column in reading:
            if id(column) in of_checks and _query_around(scope, column) in tied:
                continue
            # A column a marked view passes through is that view's column too: the subquery is
            # combined with the view's own instance as well, which is what its condition relates
            # it to along the view's relationships (pair's ``through``).
            through_views = {v.instance for b in resolver.resolve(scope, column) for v in b.views}
            for instance in sorted(resolver.touched(scope, column)):
                if instance in reach:
                    continue  # one of its own, whichever branch of a union it reads it from
                if own.reach:
                    outer = frozenset({instance} | (through_views - reach))
                    groups.append(resolver.all_of([own, resolver.one(outer)]))
                    if session:
                        beside_outer_joins(scope, instance)

    # A view is combined with the instances its own SQL reads (that SQL is checked as written).
    edges |= resolver.view_edges
    # A table joined to itself on its whole registered primary key is the same row read again;
    # on part of the key it is a pairing of different rows, and no relationship registers it.
    for instances, columns in same_row.items():
        table_id = table_of[next(iter(instances))]
        if columns == primary_keys[table_id]:
            edges.add(instances)
        else:
            for column in sorted(columns):
                refuse(Unrelated(table_id, table_id, UNREGISTERED, column, column), *instances)
    # Two instances joined on a composite key's columns are related when some such key has every
    # one of its column pairs equated between them; on part of it, the part is refused.
    for instances, equated in part_of_key.items():
        whole = any(
            all((a, b, x, y) in equated for x, y in zip(ac, bc, strict=True))
            for a, b in {(a, b) for a, b, _, _ in equated}
            for ac, bc in composite.whole.get((a, b), ())
        )
        if whole:
            edges.add(instances)
            continue
        for a, b, x, y in sorted(equated):
            if (a, x) <= (b, y):
                refuse(Unrelated(a, b, PARTIAL_KEY, x, y), *instances)

    # Tables a statement combines must be connected by its registered pairings: one combined
    # with nothing relating it to the rest is a product of the two.
    members = {i for i in table_of if not exempt(i)}
    related = set(edges)
    # A relationship registered with a constant source: the target's rows held to that
    # constant are related to every row of the source it is combined with.
    for target, held in held_to.items():
        if target not in members:
            continue
        for form, constant in held:
            for source in members:
                if source != target and (
                    (table_of[source], table_of[target], constant, form) in constants
                ):
                    related.add(frozenset({source, target}))
    links = frozenset(resolver.links)
    pieces = _Pieces(members, related, never_true, resolver.shared, links=links)
    # Never-true partners connect nothing and name a refusal, which this one makes none of.
    connection = _Pieces(
        members,
        related,
        set(),
        resolver.shared,
        views=frozenset(resolver.view_instances),
        links=links,
    )
    for group in groups:
        if connection.connected(group):
            continue  # one piece, whichever set it is: nothing to refuse, nothing to name
        # Each set the group may be, as its connected pieces, the first holding its least
        # instance; a second piece is apart from it, named by its own least instance.
        for parts in pieces.whole(group):
            if len(parts) < 2:
                continue
            (first, _), (apart, said) = parts[0], parts[1]
            tables = sorted((table_of[first], table_of[apart]))
            # Already refused for how it relates them: said once, as that.
            if not any({f.left_table, f.right_table} == set(tables) for f in found):
                refuse(
                    Unrelated(tables[0], tables[1], NEVER_TRUE if said else NO_CONDITION),
                    first,
                    apart,
                )
    return sorted(found, key=found.__getitem__)


def self_columns(resolver: _Resolver, source: Any) -> set[str]:
    """The column names ``source`` (a table or a derived scope) offers."""
    if isinstance(source, exp.Table):
        table_id = resolver._table_id(source)
        return set(resolver._columns_of(table_id)) if table_id is not None else set()
    if isinstance(source, Scope):
        return {
            s.alias_or_name for b in (source.set_operation_scopes or [source]) for s in _selects(b)
        } - {"*"}
    return set()


def others_columns(resolver: _Resolver, scope: Scope, source: Any) -> set[str]:
    """The column names every other source of ``scope`` offers."""
    out: set[str] = set()
    for _node, other in scope.selected_sources.values():
        if other is not source:
            out |= self_columns(resolver, other)
    return out
