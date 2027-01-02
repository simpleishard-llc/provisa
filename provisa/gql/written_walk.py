# Copyright (c) 2026 Kenneth Stott
# Canary: 4986ef18-718d-447b-bfe2-1b639eac4ce8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A walk over nodes of several types, written out hop by hop (REQ-603, REQ-348).

A walk whose statement gives its greatest number of hops needs no recursion: the walks of ``n`` hops
that stand at a node of one type are one relation, each read from those of ``n - 1`` hops by one
relationship. Every hop is then the relationship's own join, from the row of the node the walk
stands at, so the relationship guard checks each where it is made. The relation carries what a hop
that goes on from it, or the statement, reads of that row. One recursion over nodes of several types
names the node it stands at by its type and its key text together, which is no relationship's
condition, and the guard refuses it.

The statement grows with the relationships its hops take, and every step after this one reads all
of it, so what the hops share is written once (REQ-603): each table they reach, a relation the hops
read (``<name>_at_<type>``, ``<name>_by_<n>`` for a junction); each node's object, once for the
relation of the walks that stand at its type, after the hops that reach it, so of the rows they
reach alone; and each relationship's, beside it.

The relations' columns: ``__s<i>`` the start's key, ``__k<i>`` the key of the node reached, each in
the type its table holds it in; ``__trail`` the relationships taken; for a walk the statement names,
``__nodes`` and ``__rels``, what it took, and ``__node``, the node it stands at. The relation the
statement reads adds ``__hops``.

A walk the statement asks less of is joined by its tables' keys alone, with no trail
(:func:`walk_by_keys`), which an engine reads from their indexes: one between two nodes each given
by its key, as one chain of joins for each length; and one asked for its distinct ends alone, as
such chains or with each node kept once a hop."""

# Requirements: REQ-348, REQ-603

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_selection import (
    EDGE_PROPERTIES,
    MOST_JOINED,
    MOST_TAKEN,
    MOST_WAYS,
    NODE_VALUE,
    NODE_VALUE_FROM,
    WALKED_ROWS,
)
from provisa.compiler.walk_checks import as_key, is_key, record, record_as_named
from provisa.gql.translator_union import key_names

if TYPE_CHECKING:
    from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
    from provisa.gql.path_functions import Trail, _WalkHops

#: What the column a relation carries a node's key under, to join and to name a relationship by,
#: begins with: apart from the column the statement reads, which is as the role reads it (REQ-603).
_KEYED = "__on_"
#: The most hops a walk of no bound of its own is written out for: one that goes on is refused.
MOST_AHEAD = 20
#: The most hops a walk between two nodes each given by its key is written as chains of joins
#: for, each telling its relationships apart two by two; and the most one asked for its distinct
#: ends is, from a node given by its key. A chain meets a node by every path to it, which past
#: that are more than keeping each node once a hop costs.
MOST_BETWEEN = 3
MOST_CHAINED = 4
HOPS, NODES, RELS = "__hops", "__nodes", "__rels"
TRAIL = "__trail"
#: Of a hop's row: whether it takes its relationship against its stored direction, and a member of
#: that relationship's object.
_BACK, _MEMBER = "__back", "__rel_"
#: What the meta of a relation says of how an engine reads it. True: once, held apart, as the rows
#: of a hop that others go on from are; an engine that reads each hop inside the next plans them all
#: as one nested query, at a cost out of proportion to the hops. False: where it is named, as a
#: table's rows are; held apart, a hop from one node would read the whole table (with_walks).
HELD = "held"
#: The column a walk's relation holds the nodes it took in: this module's, and a recursion's.
WALKED_NODES = (NODES, "nodes")


def _col(name: str, table: str) -> exp.Column:
    return exp.Column(this=exp.Identifier(this=name, quoted=True), table=exp.Identifier(this=table))


def _as(value: Any, name: str) -> Any:
    return exp.alias_(value, name, quoted=True)


def _read(nm: "NodeMapping", alias: str) -> Any:
    from provisa.gql.path_functions import _node_table

    return _node_table(nm, alias)


def _of(relation: str, alias: str) -> Any:
    return exp.alias_(exp.Table(this=exp.Identifier(this=relation)), alias=alias, table=True)


def _under(table: exp.Table, alias: str) -> Any:
    """``table``, read under ``alias``."""
    return exp.alias_(table, alias, table=True)


def _member(name: str) -> str:
    return f"{_MEMBER}{name}"


def _apart(name: str) -> str:
    """The name a relation of the walk carries the key column ``name`` under."""
    return f"{_KEYED}{name}"


def _given(name: str, alias: str) -> Any:
    """The column ``name`` of a relation of the walk, read of ``alias``, a row of a table."""
    if not name.startswith(_KEYED):
        return _col(name, alias)
    return _as(as_key(_col(name.removeprefix(_KEYED), alias)), name)


def _keys_of(value: Any) -> Any:
    """``value``, made of a node's key columns alone, each marked as a key."""
    for column in value.find_all(exp.Column):
        as_key(column)
    return value


def on_keys(on: Any) -> None:
    """Mark each column ``on``, a hop's join condition, sets equal to another's as a key, as one an
    approved relationship joins on is (stage2.approved_join_key)."""
    for equal in on.find_all(exp.EQ):
        sides = [side.unnest() for side in (equal.left, equal.right)]
        sides = [s.this if isinstance(s, exp.Cast) else s for s in sides]
        if all(isinstance(side, exp.Column) for side in sides):
            for side in sides:
                as_key(side)


def _joined_by_key(select: exp.Select) -> exp.Select:
    """``select``, each of its joins' keys marked (:func:`on_keys`)."""
    for join in select.args.get("joins") or []:
        on_keys(join.args["on"])
    return select


def _from_the_last_hop(tree: Any) -> Any:
    """``tree``, each key it reads of ``_cur``, the relation of the walks a hop goes on from, read
    by the name that relation carries it under."""
    for column in list(tree.find_all(exp.Column)):
        if column.table == "_cur" and is_key(column):
            column.replace(_col(_apart(column.name), "_cur"))
    return tree


def _read_once(shared: dict[str, Any], hops: list[Any]) -> list[tuple[str, Any]]:
    """``shared``'s tables, each the relation ``hops`` read of it, by its name: the columns they name.
    One read a single time is read where it is instead, in place."""
    reads: dict[str, list[tuple[Any, exp.Table]]] = {n: [] for n in shared}
    for hop in hops:
        for table in hop.find_all(exp.Table):
            if table.name in reads and not table.db:
                reads[table.name].append((table.find_ancestor(exp.Select), table))
    relations = []
    for name, tables in reads.items():
        if len(tables) == 1:
            ((_, table),) = tables
            table.replace(_under(shared[name], table.alias))
            continue
        made = _objects_once(tables)
        columns = set()
        for select, table in tables:
            for column in list(select.find_all(exp.Column)):
                if column.table != table.alias or column.name in made:
                    continue
                if is_key(column):
                    columns.add(_apart(column.name))
                    column.replace(_col(_apart(column.name), table.alias))
                else:
                    columns.add(column.name)
        row = exp.select(*(_given(c, "_row") for c in sorted(columns)))
        row = row.select(*(_as(value, n) for n, value in made.items())).from_(shared[name])
        row.meta[HELD] = False
        relations.append((name, row))
    return relations


def _objects_once(reads: list[tuple[Any, exp.Table]]) -> dict[str, Any]:
    """The objects of a junction's properties the hops of ``reads`` make of the one relation they
    each read, by the column it gives each as, which they then read: a junction has one or two, and
    a walk many hops over it."""
    made: dict[str, Any] = {}
    for select, table in reads:
        for item in select.selects:
            if item.alias != EDGE_PROPERTIES:
                continue
            value = item.this.copy()
            read = list(value.find_all(exp.Column))
            if not read or any(column.table != table.alias for column in read):
                continue
            for column in read:
                column.set("table", exp.Identifier(this="_row"))
            name = next((n for n, held in made.items() if held == value), None)
            if name is None:
                name = f"{EDGE_PROPERTIES}{len(made) or ''}"
                made[name] = value
            item.this.replace(_col(name, table.alias))
    return made


def _seeded_in_place(relations: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """``relations``, the first of them, of the walks of no hop, read where it is named where one
    hop alone reads it: without the key of the node reached, which only an end is read by."""
    (name, starts), *hops = relations
    reads = [t for _, hop in hops for t in hop.find_all(exp.Table) if t.name == name and not t.db]
    if len(reads) != 1:
        return relations
    starts.set("expressions", [e for e in starts.selects if not e.alias.startswith("__k")])
    reads[0].replace(exp.alias_(exp.Subquery(this=starts), reads[0].alias, table=True))
    return hops


def _key_columns(nm: "NodeMapping", alias: str, side: str) -> list[Any]:
    """The key of ``alias``, a row of ``nm``'s table, as the walk's ``side`` (:func:`same_key`)."""
    return [_as(as_key(_col(n, alias)), f"__{side}{i}") for i, n in enumerate(key_names(nm))]


def _together(selects: list[Any], *, distinct: bool = False) -> Any:
    whole = selects[0]
    for select in selects[1:]:
        whole = exp.Union(this=whole, expression=select, distinct=distinct)
    return whole


def same_key(
    nm: "NodeMapping", alias: str, side: str, walk: str, apart: str = ""
) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """That ``alias``, a row of ``nm``'s table, is the node the walk's ``side`` (``s`` its start,
    ``k`` the node reached) names. ``apart``: what its columns' names end in
    (:attr:`WrittenWalk.apart`)."""
    return [
        exp.EQ(this=_col(f"__{side}{i}{apart}", walk), expression=as_key(_col(name, alias)))
        for i, name in enumerate(key_names(nm))
    ]


def with_walks[Q: exp.Query](query: Q, walks: "list[tuple[str, Any]]") -> Q:
    """``query`` with each of ``walks``, a walk's relation by its name, in its WITH: held apart, or
    read where it is named, as the walk says (HELD). ``query`` is copied once, not once for each."""
    if not walks:
        return query
    query = query.copy()
    for name, walk in walks:
        held = walk.meta.get(HELD)
        query = query.with_(name, as_=walk.copy(), materialized=held, copy=False)
    return query


def reads_itself(name: str, walk: Any) -> bool:
    """Whether ``walk``, a walk's relation of that name, is a recursion."""
    return any(table.name == name for table in walk.find_all(exp.Table) if not table.db)


@dataclass(frozen=True)
class WrittenWalk:
    """The relations a walk is written out as."""

    #: Each relation, by its name, in the order one reads another.
    relations: tuple[tuple[str, Any], ...]
    #: The relation of the walks ending at a node of each type.
    ends: dict[str, Any]
    start: "NodeMapping"
    #: Whether it carries the nodes and relationships it took.
    traced: bool
    #: The hops a walk of no bound is written out for, and the relations of those one hop longer:
    #: a row in one says the walk goes on.
    searched: int | None
    past: tuple[str, ...]
    #: What :attr:`carried`'s names end in where a union of types reads them beside the properties
    #: the statement names, one of which may be the same (:meth:`beside_named`).
    apart: str = ""
    #: Whether it carries the names of the relationships it took (walks_apart).
    beside_another: bool = False
    #: Whether it carries how many relationships it took: not one of distinct ends.
    counted: bool = True

    def beside_named(self, properties: "list[str]") -> "WrittenWalk":
        """The walk, its columns named as none of ``properties`` is."""
        apart = ""
        while any(f"{name}{apart}" in properties for name in self.carried):
            apart += "_"
        return replace(self, apart=apart)

    def _carry(self, arm: exp.Select, relation: str) -> exp.Select:
        """``arm`` with the columns the walk carries, read of ``relation``."""
        if not self.apart:
            return arm.select(*(_col(name, relation) for name in self.carried))
        return arm.select(*(_as(_col(n, relation), f"{n}{self.apart}") for n in self.carried))

    @property
    def carried(self) -> list[str]:
        """The columns of an end's relation, but for the key of the node reached."""
        keys = [f"__s{i}" for i in range(len(key_names(self.start)))]
        taken = ((NODES, RELS) if self.traced else ()) + ((TRAIL,) if self.beside_another else ())
        return [*keys, *([HOPS] if self.counted else []), *taken]

    def beside(self, arm: exp.Select, nm: "NodeMapping") -> exp.Select:
        """``arm``, a read of ``nm``'s table, as one row for each walk ending at each node, with
        the columns the walk carries. The row of a table with no registered primary key is the one
        the walk reached, which its relation carries."""
        alias = arm.args["from_"].this.alias
        reached = exp.Subquery(this=self.ends[nm.type_name].copy())
        if not known_by_its_key(nm):
            arm = arm.from_(exp.alias_(reached, alias, table=True))
            return self._carry(arm, alias)
        for column in arm.find_all(exp.Column):
            if not column.table:
                column.set("table", exp.to_identifier(alias))
        return self._carry(arm, "__walk").join(
            exp.alias_(reached, "__walk", table=True),
            on=exp.and_(*same_key(nm, alias, "k", "__walk")),
            join_type="INNER",
        )

    def none(self, select: exp.Select) -> exp.Select:
        """``select``, of no row and no table, with the columns the walk carries, typed as they
        are where there is one."""
        from provisa.gql.path_walk import _json_list

        keys = [_col(name, "_seed") for name in key_names(self.start)]
        taken = [_json_list([]) for _ in ((NODES, RELS) if self.traced else ())]
        names = [exp.Literal.string("|")] if self.beside_another else []
        count = [exp.Literal.number(0)] if self.counted else []
        values = [*keys, *count, *taken, *names]
        return select.select(
            *(_as(v, f"{name}{self.apart}") for v, name in zip(values, self.carried, strict=True))
        ).from_(_read(self.start, "_seed"))


def _standing(
    rels: "list[RelationshipMapping]",
    start: str,
    ends: "set[str]",
    least: int,
    most: int,
    past: "set[str] | None" = None,
) -> list[set[str]]:
    """The types a walk can stand at after each number of hops from none to ``most``, where it goes
    on to an end or is at one. ``past``: the types it is to be followed to after ``most`` hops, in
    place of the ends (:func:`_leading`)."""
    reached = [{start}]
    for _ in range(most):
        reached.append({r.target_label for r in rels if r.source_label in reached[-1]})
    for hops in range(most, -1, -1):
        onward = reached[hops + 1] if hops < most else set()
        stops = past if past is not None and hops == most else ends if hops >= least else set()
        reached[hops] = {
            at
            for at in reached[hops]
            if at in stops or any(r.source_label == at and r.target_label in onward for r in rels)
        }
    return reached


def _leading(rels: "list[RelationshipMapping]", ends: "set[str]") -> set[str]:
    """The types a walk over ``rels`` comes to one of ``ends`` from, in any number of hops."""
    leading = set(ends)
    while more := {r.source_label for r in rels if r.target_label in leading} - leading:
        leading |= more
    return leading


def known_by_its_key(nm: "NodeMapping") -> bool:
    """Whether the key ``nm``'s rows are told apart by is its table's registered primary key: two
    reads of the table equal on it are one row to the relationship guard (REQ-603, V002)."""
    return {nm.read_as(column) for column in nm.pk_columns} == set(key_names(nm))


def _onward(rels: "list[RelationshipMapping]", lm: "CypherLabelMap") -> list[list[int]]:
    """Of each of ``rels``, the places of those a walk can take after it. A walk takes a
    relationship once: come to a row by one a key gives it, a foreign key's row by that foreign
    key, it has no other to go back by."""
    from provisa.gql.path_functions import _known_by, _reversed

    onward: list[list[int]] = []
    for rel in rels:
        back = _reversed(rel)
        onward.append(
            [
                n
                for n, more in enumerate(rels)
                if more.source_label == rel.target_label
                and not (more == back and _known_by(more, lm.nodes, "target"))
            ]
        )
    return onward


def ways_between(
    lm: "CypherLabelMap",
    rels: "list[RelationshipMapping]",
    start: str,
    end: str,
    least: int,
    most: int,
    *,
    by_limit: bool,
) -> "list[list[RelationshipMapping]] | None":
    """Each sequence of ``rels`` that a walk of ``least`` to ``most`` hops from ``start`` to ``end``
    can take, whatever the rows hold; None where they are more than are joined flat, or where no
    bound of the walk's own (``by_limit``) or of the schema's says how long it is."""
    leading = _leading(rels, {end})
    rels = [r for r in rels if r.target_label in leading]
    longest = furthest(rels, start, lm)
    if longest is not None:
        most = min(most, longest)
    elif by_limit:
        return None
    if most > MOST_JOINED:
        return None
    standing = _standing(rels, start, {end}, least, most)
    onward = _onward(rels, lm)
    found: list[list[RelationshipMapping]] = []
    taken = [[n] for n, r in enumerate(rels) if r.source_label == start]
    for hop in range(1, most + 1):
        taken = [way for way in taken if rels[way[-1]].target_label in standing[hop]]
        if hop >= least:
            found += [[rels[n] for n in w] for w in taken if rels[w[-1]].target_label == end]
        if len(taken) > MOST_JOINED or len(found) > MOST_JOINED:
            return None
        taken = [[*way, n] for way in taken for n in onward[way[-1]]]
    return found


def furthest(rels: "list[RelationshipMapping]", start: str, lm: "CypherLabelMap") -> int | None:
    """The most hops a walk from a node of type ``start`` can take over ``rels``, whatever the rows
    hold (:func:`_onward`); None where the rows alone say."""
    onward = _onward(rels, lm)
    first = [n for n, rel in enumerate(rels) if rel.source_label == start]
    met, pending = set(first), list(first)
    while pending:
        for n in onward[pending.pop()]:
            if n not in met:
                met.add(n)
                pending.append(n)
    # Each relationship is put after all that lead to it: one that never is, is on a way round.
    before = {n: 0 for n in met}
    for n in met:
        for more in onward[n]:
            before[more] += 1
    hops = dict.fromkeys(met, 1)
    ready = [n for n in met if not before[n]]
    placed = 0
    while ready:
        n = ready.pop()
        placed += 1
        for more in onward[n]:
            hops[more] = max(hops[more], hops[n] + 1)
            before[more] -= 1
            if not before[more]:
                ready.append(more)
    return max(hops.values(), default=0) if placed == len(met) else None


def _told_apart_by_keys(
    rels: "list[RelationshipMapping]", start: str, lm: "CypherLabelMap"
) -> bool:
    """Whether the one recursion of a walk over ``rels`` passes the relationship guard: it compares
    the key of each type a hop leaves with the key of each type the walk stands at, which a
    relationship on those two keys (a junction's) approves (REQ-603). It goes on as far as the
    depth limit, where a walk written out goes as far as fits."""
    keyed = {
        frozenset((r.source_label, r.target_label))
        for r in lm.relationships.values()
        if r.source_label in lm.nodes
        and r.target_label in lm.nodes
        and not r.constant_source
        and r.source_expr is None
        and r.target_expr is None
        and [r.source_read] == key_names(lm.nodes[r.source_label])
        and [r.target_read] == key_names(lm.nodes[r.target_label])
    }
    stands = {start} | {r.target_label for r in rels}
    return all(
        known_by_its_key(lm.nodes[at]) if at == left else frozenset((left, at)) in keyed
        for left in {r.source_label for r in rels}
        for at in stands
    )


def _ways(rels: "list[RelationshipMapping]", standing: list[set[str]]) -> int:
    """How many sequences of relationships, of any number of hops, stand where ``standing`` says a
    walk can; none where it reaches no end."""
    ways = dict.fromkeys(standing[0], 1)
    whole = sum(ways.values())
    for held in standing[1:]:
        ways = {
            at: sum(ways.get(r.source_label, 0) for r in rels if r.target_label == at)
            for at in held
        }
        whole += sum(ways.values())
    return whole


def _taken(rels: "list[RelationshipMapping]", standing: list[set[str]]) -> int:
    """How many relationships a walk is written out over: each of ``rels``, at every hop where
    ``standing`` says a walk can take it."""
    return sum(
        r.source_label in here and r.target_label in there
        for here, there in zip(standing, standing[1:])
        for r in rels
    )


def _written_for(
    rels: "list[RelationshipMapping]",
    start: str,
    ends: "set[str]",
    leading: "set[str]",
    least: int,
    most: int,
) -> int | None:
    """The most hops, up to ``most``, a walk of no bound of its own is written out for, with one
    more to say whether it goes on past them; None where not even the least are. ``leading``: the
    types it comes to an end from."""
    if start not in leading:
        return least  # it reaches no end
    fits = None
    for hops in range(max(least, 1), min(most, MOST_AHEAD) + 1):
        standing = _standing(rels, start, ends, least, hops + 1, leading)
        if _ways(rels, standing) > MOST_WAYS or _taken(rels, standing) > MOST_TAKEN:
            break
        fits = hops
    return fits


@dataclass(frozen=True)
class WalkEnd:
    """One end of a walk: its type, the statement's conditions on it alone, over ``_seed``
    (path_functions._seed_filter), and whether they give its key."""

    nm: "NodeMapping"
    condition: "exp.Expression | None"  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    given: bool


def walk_by_keys(
    lm: "CypherLabelMap",
    name: str,
    start: WalkEnd,
    end: WalkEnd,
    hops: "_WalkHops",
    least: int,
    most: int,
    *,
    distinct: bool,
) -> WrittenWalk | None:
    """The walk from ``start`` over ``hops``, each in its one direction, to ``end``, of ``least`` to
    ``most`` relationships, read by its tables' keys with no trail; None where it is not written so
    (:func:`written_walk` and the recursion are then).

    - Between two nodes each given by its key, of up to ``MOST_BETWEEN`` hops: a chain of joins for
      each length, both ends fixed in each, its relationships told apart two by two.
    - ``distinct``: the statement asks for the walk's distinct ends alone. A walk that takes a
      relationship twice passes a node twice, and ends where the walk without what lies between
      does; so the ends of one hop or more are those of the walks that take any relationship again.
      (Not of two hops or more: what is left may be of one. Nor of a walk in either direction: back
      over its one relationship, it ends where it started.) Written as chains, made distinct once,
      from a node given by its key to up to ``MOST_CHAINED`` hops; past that, and from many nodes,
      each hop keeps each node once for each start.

    Chains are written where the model has one way of each length, a hop a relationship."""
    rels = [r for r in hops.rels if r.source_label in lm.nodes and r.target_label in lm.nodes]
    met = {start.nm.type_name, end.nm.type_name}
    met |= {t for r in rels for t in (r.source_label, r.target_label)}
    if hops.backward or any(
        lm.nodes[t].table_name in lm.parts or t in lm.read_as or not known_by_its_key(lm.nodes[t])
        for t in met
    ):
        return None
    between = start.given and end.given and least > 0 and most <= MOST_BETWEEN
    distinct = distinct and least == 1
    ends = {end.nm.type_name}
    if between or (distinct and start.given and most <= MOST_CHAINED):
        ways = ways_between(
            lm, rels, start.nm.type_name, end.nm.type_name, least, most, by_limit=False
        )
        if ways and len({len(way) for way in ways}) == len(ways):
            chains = [_chain(lm, way, hops, start, end, distinct=distinct) for way in ways]
            if None not in chains:
                whole = _together(chains, distinct=distinct)
                return WrittenWalk(
                    (), dict.fromkeys(ends, whole), start.nm, False, None, (), counted=not distinct
                )
    # A hop keeps what the next one reads of its node, which for a computed relationship may be a
    # value no engine tells apart (PostgreSQL's json).
    if not distinct or most > MOST_AHEAD or any(r.source_expr is not None for r in rels):
        return None
    return written_walk(
        lm,
        name,
        start.nm,
        ends,
        hops,
        least,
        most,
        None,
        start.condition,
        False,
        free=False,
        by_limit=False,
        tells_short=False,
        distinct=True,
    )


def _chain(
    lm: "CypherLabelMap",
    way: "list[RelationshipMapping]",
    hops: "_WalkHops",
    start: WalkEnd,
    end: WalkEnd,
    *,
    distinct: bool,
) -> exp.Select | None:
    """The walks that take ``way``, as its joins: their ends' keys and, but for ``distinct`` ends,
    how many relationships they take, none of them twice. None where a relationship is told by an
    id of its own."""
    from provisa.gql.path_functions import _apply_hop

    at = ["_seed", *(f"_hop{n}" for n in range(1, len(way) + 1))]
    nodes = [start.nm, *(lm.nodes[rel.target_label] for rel in way)]
    select = exp.select(*_key_columns(nodes[0], at[0], "s"), *_key_columns(nodes[-1], at[-1], "k"))
    if not distinct:
        select = select.select(_as(exp.Literal.number(len(way)), HOPS))
    select = select.from_(_read(nodes[0], at[0]))
    for n, rel in enumerate(way, 1):
        select = _apply_hop(select, rel, at[n - 1], nodes[n], at[n], _read(nodes[n], at[n]))
    _joined_by_key(select)
    if start.condition is not None:
        select = select.where(start.condition.copy())
    if end.condition is not None:
        of_end = end.condition.copy()
        for column in of_end.find_all(exp.Column):
            column.set("table", exp.Identifier(this=at[-1]))
        select = select.where(of_end)
    if distinct:
        return select
    for n, rel in enumerate(way):
        for before in (m for m in range(n) if way[m] is rel):
            if rel.via is not None and rel.via.identity_column is not None:
                return None
            apart = [
                exp.NEQ(
                    this=as_key(_col(key, at[before + side])),
                    expression=as_key(_col(key, at[n + side])),
                )
                for side in (0, 1)
                for key in key_names(nodes[n + side])
            ]
            if id(rel) in hops.types:
                # Two types between the same two nodes are two relationships.
                assert rel.via is not None and rel.via.type_column is not None
                typed = rel.via.read_as(rel.via.type_column)
                apart.append(
                    exp.NEQ(
                        this=_col(typed, f"{at[before + 1]}__via"),
                        expression=_col(typed, f"{at[n + 1]}__via"),
                    )
                )
            select = select.where(exp.paren(record(exp.or_(*apart)), copy=False))
    return select


def written_walk(
    lm: "CypherLabelMap",
    name: str,
    start: "NodeMapping",
    ends: "set[str]",
    hops: "_WalkHops",
    least: int,
    most: int,
    trail: "Trail | None",
    seed_filter: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    one_shape: bool,
    *,
    free: bool,
    by_limit: bool,
    tells_short: bool,
    beside: bool = False,
    distinct: bool = False,
) -> WrittenWalk | None:
    """The walk from ``start`` over ``hops`` to a node of the types ``ends``, of ``least`` to
    ``most`` relationships, as relations named after ``name``; None for one that recurses: of nodes
    of one type to an end its pattern labels (``free``: it does not), or of a label whose nodes a
    graph session holds in parts, or of more ways or relationships than are written out, or from a table with no
    registered primary key: the statement joins the walk to its start's row, which the relationship
    guard has nothing to know as the same. One that reaches no end has
    no relation and no ``ends``. It is written out for no more hops than its rows can hold
    (:func:`furthest`). ``by_limit``: ``most`` is the depth limit, not the pattern's; where the
    rows alone say how far the walk goes, it is written out for as many hops as fit and one more,
    whose rows say it goes on (``past``, REQ-348), if the statement can say so (``tells_short``)
    and the walk's one recursion would be refused (:func:`_told_apart_by_keys`). ``beside``:
    another pattern of its MATCH is held apart from it by the names of what it took
    (walks_apart), which its rows then carry. ``distinct``: the walks' distinct ends alone are
    asked for (:func:`walk_by_keys`): each hop keeps each node once for each start, and takes any
    relationship, whatever came before it."""
    from provisa.gql.path_functions import (
        _apply_hop,
        _edge_key,
        _once_at_itself,
        _trail_with,
        _untaken,
    )
    from provisa.gql.path_walk import _json_list, concat
    from provisa.gql.select_builder import node_json, node_key_text, path_edge_json
    from provisa.gql.walks_apart import key_in_name

    # A start matched by a session's label is of one type here, whose own table the hops read; the
    # statement ties the walk to the rows it holds, by the same key under their own names.
    start = lm.nodes[start.type_name]
    rels = [r for r in hops.rels if r.source_label in lm.nodes and r.target_label in lm.nodes]
    met = {start.type_name} | {t for r in rels for t in (r.source_label, r.target_label)}
    if (len(met) == 1 and not (free or distinct) and start.type_name in ends) or any(
        lm.nodes[t].table_name in lm.parts or t in lm.read_as for t in met
    ):
        return None
    leading = _leading(rels, ends)
    longest = furthest([r for r in rels if r.target_label in leading], start.type_name, lm)
    past: set[str] | None = None
    searched = None
    if longest is not None:
        most = min(most, longest)
    elif by_limit:
        if not tells_short or (not free and _told_apart_by_keys(rels, start.type_name, lm)):
            return None
        searched = _written_for(rels, start.type_name, ends, leading, least, most)
        if searched is None:
            return None
        most, past = searched + 1, leading
    if most > MOST_WAYS:
        return None
    standing = _standing(rels, start.type_name, ends, least, most, past)
    if _ways(rels, standing) > MOST_WAYS or _taken(rels, standing) > MOST_TAKEN:
        return None
    if standing[0] and not known_by_its_key(start):
        return None

    numbered = {at: n for n, at in enumerate(sorted(met))}

    def named(hop: int, at: str) -> str:
        return f"{name}_{hop}_{numbered[at]}"

    def kept(select: exp.Select) -> exp.Select:
        return select if seed_filter is None else select.where(seed_filter.copy())

    #: The tables the hops read: the relation each is read as -> the table.
    shared: dict[str, Any] = {}
    #: Whether each hop reads its tables where it joins them, as the one relationship of a walk of
    #: distinct ends does: a node read for its key alone is then known for one, and left out where
    #: a foreign key says it is there (transpiler.key_only_nodes).
    in_place = distinct and len(rels) == 1

    def at_node(at: str) -> Any:
        """``at``'s table, as the hops read it."""
        if in_place:
            return _read(lm.nodes[at], "_nxt")
        shared.setdefault(f"{name}_at_{numbered[at]}", _read(lm.nodes[at], "_row"))
        return _of(f"{name}_at_{numbered[at]}", "_nxt")

    def by_junction(table: Any) -> Any:
        """A hop's junction, as the hops read it."""
        row = _under(table, "_row")
        read = next((n for n, held in shared.items() if held == row), None)
        if read is None:
            read = f"{name}_by_{len(shared)}"
            shared[read] = row
        return _of(read, table.alias)

    def joined(select: exp.Select, rel: "RelationshipMapping", cur: str) -> exp.Select:
        """``select`` with the hop ``rel`` from ``cur``. One from a type to itself reads the table
        there itself: read as the relation the node it leaves was read from, the two would be one
        row to the relationship guard, and their condition no pairing for it to check."""
        there = lm.nodes[rel.target_label]
        apart = rel.via is None and rel.source_label == rel.target_label
        far = _read(there, "_nxt") if apart else at_node(rel.target_label)
        select = _apply_hop(select, rel, cur, there, "_nxt", far)
        if rel.via is not None:
            by, to = select.args["joins"][-2:]
            if not in_place:
                by.set("this", by_junction(by.this))
            to.set("this", far)
        return _from_the_last_hop(_joined_by_key(select))

    def members(rel: "RelationshipMapping", cur: str) -> tuple[dict[str, Any], bool]:
        """A hop's relationship as its JSON object's members, as stored, and whether the hop takes
        it the other way; its two nodes, which the relation of the hop holds, are named alone."""
        near, far = exp.column("near"), exp.column("far")
        made = path_edge_json(
            hops.type_of(rel),
            cur,
            lm.nodes[rel.source_label],
            "_nxt",
            lm.nodes[rel.target_label],
            id(rel) in hops.against_stored,
            None if rel.via is None else ("_nxt__via", rel.via),
            one_shape,
            ends=(near, far),
        ).expressions
        held = {k.name: v for k, v in zip(made[::2], made[1::2], strict=True)}
        return held, held["startNode"] == far

    def onward(at: str) -> list[str]:
        """The columns a relation carries of its nodes of type ``at``: those a hop from there
        reads, its keys apart, and all the statement does where it reads the row from the walk."""
        nm = lm.nodes[at]
        names: set[str] = set()
        if at in ends and not known_by_its_key(nm):
            names.update(key_names(nm), nm.properties.values())
        for rel in (r for r in rels if r.source_label == at):
            there = lm.nodes[rel.target_label]
            hop = _apply_hop(exp.select(), rel, "_cur", there, "_nxt", _read(there, "_nxt"))
            named = [_joined_by_key(hop), _keys_of(node_key_text("_cur", nm))]
            if trail is not None:
                named += members(rel, "_cur")[0].values()
            for column in (c for e in named for c in _from_the_last_hop(e).find_all(exp.Column)):
                if column.table == "_cur":
                    names.add(column.name)
        return sorted(names)

    carried = {at: onward(at) for at in met}

    def traced(hop: int) -> bool:
        """Whether the walks of ``hop`` hops carry what they took: not those read for whether there
        are any alone."""
        return trail is not None and (searched is None or hop <= searched)

    def row_of(at: str, hop: int) -> list[str]:
        """The columns a hop to ``at`` gives of its row: those carried, and its object's."""
        if not traced(hop):
            return carried[at]
        read = {c.name for c in node_json("_nxt", lm.nodes[at]).find_all(exp.Column)}
        return sorted(read | set(carried[at]))

    starts = [f"__s{i}" for i in range(len(key_names(start)))]

    def in_name(key: Any, nm: "NodeMapping") -> Any:
        return key_in_name(key, nm) if beside else key

    def taking(rel: "RelationshipMapping", hop: int) -> tuple[exp.Select, dict[str, Any], bool]:
        """The walks of ``hop`` hops whose last is ``rel``, with, for a walk the statement names,
        that relationship's members and whether it is taken against its stored direction."""
        here, there = lm.nodes[rel.source_label], lm.nodes[rel.target_label]
        named_by = (
            rel,
            hops.type_of(rel),
            in_name(_from_the_last_hop(_keys_of(node_key_text("_cur", here))), here),
            in_name(_keys_of(node_key_text("_nxt", there)), there),
        )
        edge = _edge_key(*named_by, id(rel) in (hops.against_stored if beside else hops.backward))
        select = exp.select(*(_col(s, "_cur") for s in starts), *_key_columns(there, "_nxt", "k"))
        if not distinct:
            taken = concat(_col(TRAIL, "_cur"), edge.copy(), exp.Literal.string("|"))
            select = select.select(_as(taken, TRAIL))
        select = select.select(*(_given(n, "_nxt") for n in row_of(rel.target_label, hop)))
        select = joined(select.from_(_of(named(hop - 1, here.type_name), "_cur")), rel, "_cur")
        if distinct:
            return select, {}, False
        for once in _once_at_itself(*named_by, id(rel) in hops.backward):
            select = select.where(once)
        if hop > 1:
            # A walk takes no relationship twice (REQ-348).
            select = select.where(_untaken(_col(TRAIL, "_cur"), edge))
        if not traced(hop):
            return select, {}, False
        so_far = (_col(NODES, "_cur"), _col(RELS, "_cur"))
        select = select.select(*so_far, _as(_col(NODE_VALUE, "_cur"), NODE_VALUE_FROM))
        return select, *members(rel, "_cur")

    def standing_at(at: str, whole: Any) -> exp.Select:
        """``whole``, the rows walks reach at ``at``, each with the node's object."""
        passed = [*starts, *(f"__k{i}" for i in range(len(key_names(lm.nodes[at])))), TRAIL]
        select = exp.select(*(_col(n, "_nxt") for n in [*passed, *carried[at]]))
        select = select.select(_as(node_json("_nxt", lm.nodes[at]), NODE_VALUE))
        return select.from_(exp.alias_(exp.Subquery(this=whole), "_nxt", table=True))

    def reached(hop: int, at: str) -> Any:
        """The relation of the walks of ``hop`` hops that stand at a node of type ``at``."""
        ways = [
            taking(r, hop)
            for r in rels
            if r.target_label == at and r.source_label in standing[hop - 1]
        ]
        if trail is None or not traced(hop):
            whole = _together([select for select, _, _ in ways], distinct=distinct)
            return whole.distinct() if distinct and len(ways) == 1 else whole
        same = {
            k: v
            for k, v in ways[0][1].items()
            if all(k in held and held[k] == v and not v.find(exp.Column) for _, held, _ in ways)
        }
        given = list(dict.fromkeys(k for _, held, _ in ways for k in held if k not in same))
        given = [k for k in given if k not in ("startNode", "endNode")]
        turns = {back for _, _, back in ways}
        arms = []
        for select, held, back in ways:
            values = [_as(held[k] if k in held else exp.null(), _member(k)) for k in given]
            if len(turns) > 1:
                values.append(_as(exp.Boolean(this=back), _BACK))
            arms.append(select.select(*values))
        near, far = _col(NODE_VALUE_FROM, WALKED_ROWS), _col(NODE_VALUE, WALKED_ROWS)

        def end(against: Any, along: Any) -> Any:
            if len(turns) == 1:
                return (against if next(iter(turns)) else along).copy()
            return exp.Case(
                ifs=[exp.If(this=_col(_BACK, WALKED_ROWS), true=against.copy())],
                default=along.copy(),
            )

        def edge_of(names: tuple[str, ...]) -> exp.Anonymous:
            value = {"startNode": end(far, near), "endNode": end(near, far)}
            pairs = [
                (
                    exp.Literal.string(k),
                    value.get(k) or same.get(k) or _col(_member(k), WALKED_ROWS),
                )
                for k in names
            ]
            return exp.Anonymous(
                this="JSON_OBJECT", expressions=[e.copy() for p in pairs for e in p]
            )

        # One over a junction names it, beside its properties; one over a foreign key does not.
        shapes = sorted({tuple(held) for _, held, _ in ways}, key=len)
        edge: Any = edge_of(shapes[-1])
        if len(shapes) > 1:
            (more,) = set(shapes[-1]) - set(shapes[0])
            unnamed = exp.Is(this=_col(_member(more), WALKED_ROWS), expression=exp.null())
            edge = exp.Case(ifs=[exp.If(this=unnamed, true=edge_of(shapes[0]))], default=edge)
        brought = [NODES, RELS, NODE_VALUE_FROM, *map(_member, given)]
        brought += [_BACK] if len(turns) > 1 else []
        at_it = standing_at(at, _together(arms)).select(*(_col(n, "_nxt") for n in brought))
        keys = [f"__k{i}" for i in range(len(key_names(lm.nodes[at])))]
        select = exp.select(*(_col(n, WALKED_ROWS) for n in [*starts, *keys, TRAIL, *carried[at]]))
        return select.select(
            _as(_trail_with(_col(NODES, WALKED_ROWS), far, trail), NODES),
            _as(_trail_with(_col(RELS, WALKED_ROWS), edge, trail), RELS),
            _col(NODE_VALUE, WALKED_ROWS),
        ).from_(exp.alias_(exp.Subquery(this=at_it), WALKED_ROWS, table=True))

    def at_start() -> exp.Select:
        """The walks of no hop: each start where it is."""
        select = exp.select(*_key_columns(start, "_seed", "s"), *_key_columns(start, "_seed", "k"))
        if not distinct:
            select = select.select(_as(exp.Literal.string("|"), TRAIL))
        select = select.select(*(_given(n, "_seed") for n in carried[start.type_name]))
        select = kept(select.from_(_read(start, "_seed")))
        if trail is None:
            return select
        stays = node_json("_seed", start)
        return select.select(
            _as(_json_list([stays]), NODES),
            _as(_json_list([]), RELS),
            _as(stays.copy(), NODE_VALUE),
        )

    relations: list[tuple[str, Any]] = []
    if standing[0]:
        relations.append((named(0, start.type_name), at_start()))
    for hop in range(1, most + 1):
        relations += [(named(hop, at), reached(hop, at)) for at in sorted(standing[hop])]
    if relations and not (least == 0 and start.type_name in ends):
        relations = _seeded_in_place(relations)
    gone_on_from = {t.name for _, r in relations for t in r.find_all(exp.Table) if not t.db}
    for relation, rows in relations:
        if relation in gone_on_from:
            rows.meta[HELD] = True
    relations = [*_read_once(shared, [r for _, r in relations]), *relations]
    for _, rows in relations:
        record_as_named(rows)
    held = {n for n, _ in relations}
    reaching: dict[str, Any] = {}

    def row_read(at: str) -> list[str]:
        # The row of a node its table's registered key names is read from the table (beside).
        if at not in carried or known_by_its_key(lm.nodes[at]):
            return []
        return [name for name in carried[at] if not name.startswith(_KEYED)]

    for at in sorted(ends):
        width = range(len(key_names(lm.nodes[at])) if at in lm.nodes else 0)
        whole = [
            exp.select(
                *(_col(f"__s{i}", "t") for i in range(len(key_names(start)))),
                *(_col(f"__k{i}", "t") for i in width),
                *(_col(n, "t") for n in row_read(at)),
                *([] if distinct else [_as(exp.Literal.number(hop), HOPS)]),
                *([_col(NODES, "t"), _col(RELS, "t")] if trail is not None else []),
                *([_col(TRAIL, "t")] if beside else []),
            ).from_(_of(named(hop, at), "t"))
            for hop in range(least, (most if searched is None else searched) + 1)
            if at in standing[hop] and named(hop, at) in held
        ]
        if whole:
            reaching[at] = _together(whole, distinct=distinct)
    ahead = () if searched is None else tuple(named(most, at) for at in sorted(standing[most]))
    return WrittenWalk(
        tuple(relations),
        reaching,
        start,
        trail is not None,
        searched,
        ahead,
        beside_another=beside,
        counted=not distinct,
    )
