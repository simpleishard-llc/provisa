# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c8e1f52-7a94-4d06-b2e1-95d0c7a4f318
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03): the checks that list a relationship as suspicious.

* RELATIONSHIPS SHARING A NAME AGREE ON KIND. Table relationships served under one Cypher name
  must have one kind; a name whose relationships disagree is listed with each of them
  (:func:`name_kind_disagreements`), read from the control plane alone.
* A THIRD KIND, LOOKUP. A lookup is many-to-one onto the referenced table's key: a key value the
  referenced table holds more than once, or a referencing value it does not hold, has no single
  referenced row, and is listed (:data:`LOOKUP_KEY_REPEATS`, :data:`LOOKUP_KEY_MISSING`).
* REQ-2281 rule 5 and 7: a one-to-one relationship is checked against the data as a lookup is:
  a value either end holds more than once is listed (:data:`ONE_TO_ONE_REPEATS`); a one-to-one
  lookup's referenced end is the lookup's own key check.
* REQ-1652 (amended 2026-11-06): the side any other many-to-one or one-to-many relationship
  declares as its one side holds no value twice; one that does is listed
  (:data:`ONE_SIDE_REPEATS`), as a count and never a value. A relationship's own page shows how
  many values its one side repeats, of whichever kind (:func:`repeat_checks`), so the steward
  corrects the cardinality or relates the two many-to-many.
* IDENTITY ACROSS TERMS (REQ-2281 rule 9). An identity relationship between tables grounding two
  different terms is listed (:data:`IDENTITY_ACROSS_TERMS`,
  :func:`provisa.core.relationship_consistency.identities_across_terms`).
* An identity relationship whose ends' names consistently disagree is a likely wrong kind
  (REQ-2281, amended 2026-12-01), and is listed (:data:`IDENTITY_NAMES_DISAGREE`, planned and read
  by :mod:`provisa.entities.identity_names`).
* CARDINALITY GIVES THE HIERARCHY'S DIRECTION. Every hierarchy is acyclic: a cycle among the rows
  of one table's hierarchy is listed (:data:`HIERARCHY_CYCLE`). A many-to-one hierarchy is also
  single-parent: a parent key value its table holds more than once gives every child referencing
  it two parents, and is listed (:data:`TWO_PARENTS`). A junction-backed (many-to-many) hierarchy
  may give a child several parents.

The data checks are planned here as statements over the published tables (:func:`plan`), run
through the governed pipeline as the asking role (``provisa.api.admin.relationship_checks_router``),
and read back here (:func:`findings`). They run when Context Health is read, as its reader, and on
the org's schedule (``provisa.scheduler.relationship_checks``), whose latest run is recorded here
as counts and each finding's relationships (:func:`record_run`, :func:`latest_run`), never a
value; a reader's domain selection narrows its counts (:func:`narrowed_counts`). A relationship whose ends are a composite key or a
function is not checked against the data: no one value names a row of either end. Nor is one over
a table that requires a parameter, which no statement reads whole (REQ-1986). A cycle can
only close within one table's rows, so hierarchies between two tables are checked for two
parents alone.
"""

# Requirements: REQ-2371, REQ-2281, REQ-1652

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.health_scope import health_relationships
from provisa.core.models import Cardinality, RelationKind, hierarchy_parent_end
from provisa.core.schema_org import relationship_check_runs, relationships

if TYPE_CHECKING:
    from provisa.core.database import Connection

NAME_KINDS_DISAGREE = "name_kinds_disagree"
LOOKUP_KEY_REPEATS = "lookup_key_repeats"
LOOKUP_KEY_MISSING = "lookup_key_missing"
HIERARCHY_CYCLE = "hierarchy_cycle"
TWO_PARENTS = "two_parents"
ONE_TO_ONE_REPEATS = "one_to_one_repeats"
ONE_SIDE_REPEATS = "one_side_repeats"
IDENTITY_ACROSS_TERMS = "identity_across_terms"
IDENTITY_NAMES_DISAGREE = "identity_names_disagree"
#: Every check, in the order a run's counts are given.
CHECKS: tuple[str, ...] = (
    NAME_KINDS_DISAGREE,
    LOOKUP_KEY_REPEATS,
    LOOKUP_KEY_MISSING,
    HIERARCHY_CYCLE,
    TWO_PARENTS,
    ONE_TO_ONE_REPEATS,
    ONE_SIDE_REPEATS,
    IDENTITY_ACROSS_TERMS,
    IDENTITY_NAMES_DISAGREE,
)
#: The checks that the one side of a relationship holds no value twice, each kind's own.
REPEATS: frozenset[str] = frozenset(
    {LOOKUP_KEY_REPEATS, TWO_PARENTS, ONE_TO_ONE_REPEATS, ONE_SIDE_REPEATS}
)

#: How many offending values a listing names; it counts them all.
SAMPLE = 10


@dataclass(frozen=True)
class Suspicious:
    """One listed finding: which check, the relationships it concerns, the Cypher name (the name
    check's), how many offending values or cycles there are, and the first :data:`SAMPLE` of
    them."""

    check: str
    relationships: tuple[str, ...]
    name: str | None = None
    count: int = 0
    sample: tuple[Any, ...] = ()
    kinds: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "relationships": list(self.relationships),
            "name": self.name,
            "count": self.count,
            "sample": [list(s) if isinstance(s, tuple) else s for s in self.sample],
            "kinds": list(self.kinds),
        }


# -- one kind per Cypher name -------------------------------------------------------------------


def name_kind_disagreements(rows: Iterable[Mapping[str, Any]]) -> list[Suspicious]:
    """Each Cypher name whose relationships (``rows``: ``id``, ``cypher_type``,
    ``relation_kind``) have more than one kind, with every relationship served under it."""
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_name.setdefault(r["cypher_type"], []).append(r)
    out: list[Suspicious] = []
    for name in sorted(by_name):
        held = by_name[name]
        kinds = sorted({r["relation_kind"] for r in held})
        if len(kinds) > 1:
            out.append(
                Suspicious(
                    NAME_KINDS_DISAGREE,
                    tuple(sorted(r["id"] for r in held)),
                    name=name,
                    count=len(held),
                    kinds=tuple(kinds),
                )
            )
    return out


async def served_names(conn: "Connection") -> list[dict]:
    """Every relationship in service served under a Cypher name, with its name and kind; none
    joining a table of a system domain or a derived or internal table (REQ-1387, amended
    2026-12-15: :mod:`provisa.core.health_scope`)."""
    rows = await conn.execute_core(
        select(relationships.c.id, relationships.c.cypher_type, relationships.c.relation_kind)
        .where(
            relationships.c.retired.is_(False),
            relationships.c.disable_cypher.is_(False),
            relationships.c.cypher_type.is_not(None),
            health_relationships(),
        )
        .order_by(relationships.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


# -- the data checks --------------------------------------------------------------------------


@dataclass(frozen=True)
class End:
    """A column of a registered table, as a check reads it."""

    table_id: int
    column: str


@dataclass(frozen=True)
class Check:
    """One data check of relationship ``relationship``: ``check`` is what it finds, ``ends`` the
    columns its statement reads (:func:`statement` writes it from their published names)."""

    relationship: str
    check: str
    ends: tuple[End, ...] = field(default_factory=tuple)


def _single(column: str | None) -> bool:
    return bool(column) and "," not in (column or "")


def plan(rel: Mapping[str, Any]) -> list[Check]:
    """The data checks a relationship row asks: a one-to-one's uniqueness of each end, then its
    kind's -- an identity's or related one's uniqueness of its one side, a lookup's two, and a
    hierarchy's (see the module docstring)."""
    kind = RelationKind(rel["relation_kind"])
    rel_id = rel["id"]
    junction = rel["via_table_id"] is not None
    if rel["target_table_id"] is None or not (
        _single(rel["source_column"]) and _single(rel["target_column"])
    ):
        return []
    source = End(rel["source_table_id"], rel["source_column"])
    target = End(rel["target_table_id"], rel["target_column"])
    one_to_one: list[Check] = []
    if not junction and Cardinality(rel["cardinality"]) is Cardinality.one_to_one:
        one_to_one.append(Check(rel_id, ONE_TO_ONE_REPEATS, (source,)))
        if kind is not RelationKind.lookup:
            # A lookup's referenced end is checked by its own key check below.
            one_to_one.append(Check(rel_id, ONE_TO_ONE_REPEATS, (target,)))
    return one_to_one + _kind_checks(rel, kind, junction, source, target)


def _kind_checks(
    rel: Mapping[str, Any], kind: RelationKind, junction: bool, source: End, target: End
) -> list[Check]:
    """The data checks ``rel``'s kind asks (see :func:`plan`)."""
    rel_id = rel["id"]
    cardinality = Cardinality(rel["cardinality"])
    one, many = (source, target) if cardinality is Cardinality.one_to_many else (target, source)
    if kind is RelationKind.lookup and not junction:
        return [
            Check(rel_id, LOOKUP_KEY_REPEATS, (one,)),
            Check(rel_id, LOOKUP_KEY_MISSING, (many, one)),
        ]
    if kind is not RelationKind.hierarchical:
        # A junction's ends are both many; a one-to-one's two ends are checked by :func:`plan`.
        if junction or cardinality is Cardinality.one_to_one:
            return []
        return [Check(rel_id, ONE_SIDE_REPEATS, (one,))]
    if junction:
        if source.table_id != target.table_id or not (
            _single(rel["via_source_column"]) and _single(rel["via_target_column"])
        ):
            return []
        via = rel["via_table_id"]
        # The via source column is the child, the via target column the parent.
        return [
            Check(
                rel_id,
                HIERARCHY_CYCLE,
                (End(via, rel["via_source_column"]), End(via, rel["via_target_column"])),
            )
        ]
    parent, child = (
        (target, source)
        if hierarchy_parent_end(rel["cardinality"], junction=False) == "target"
        else (source, target)
    )
    checks = [Check(rel_id, TWO_PARENTS, (parent,))]
    if parent.table_id == child.table_id:
        # One table: each row's own key (the parent end's column) is the child, the column
        # referencing it (the child end's) its parent.
        checks.append(Check(rel_id, HIERARCHY_CYCLE, (End(child.table_id, parent.column), child)))
    return checks


def repeat_checks(rel: Mapping[str, Any]) -> list[Check]:
    """The checks of :func:`plan` that a side ``rel`` declares as its one side holds no value
    twice: one, or a one-to-one's two."""
    return [c for c in plan(rel) if c.check in REPEATS]


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def statement(check: Check, relations: Mapping[int, str], columns: Mapping[End, str]) -> str:
    """``check``'s statement, ``relations`` each table's quoted published name and ``columns``
    each end's published column name."""
    if check.check == ONE_SIDE_REPEATS:
        return repeats_statement(check, relations, columns)
    if check.check in (LOOKUP_KEY_REPEATS, TWO_PARENTS, ONE_TO_ONE_REPEATS):
        (key,) = check.ends
        col = _q(columns[key])
        return (
            f"SELECT {col} FROM {relations[key.table_id]} WHERE {col} IS NOT NULL "
            f"GROUP BY {col} HAVING COUNT(*) > 1 ORDER BY {col}"
        )
    if check.check == LOOKUP_KEY_MISSING:
        many, one = check.ends
        ref, key = _q(columns[many]), _q(columns[one])
        return (
            f"SELECT DISTINCT m.{ref} FROM {relations[many.table_id]} AS m "
            f"WHERE m.{ref} IS NOT NULL AND NOT EXISTS "
            f"(SELECT 1 FROM {relations[one.table_id]} AS o WHERE o.{key} = m.{ref}) "
            f"ORDER BY m.{ref}"
        )
    if check.check == HIERARCHY_CYCLE:
        child, parent = check.ends
        c, p = _q(columns[child]), _q(columns[parent])
        return (
            f"SELECT {c}, {p} FROM {relations[child.table_id]} "
            f"WHERE {c} IS NOT NULL AND {p} IS NOT NULL"
        )
    raise ValueError(f"no statement for check {check.check!r}")


def repeats_statement(
    check: Check, relations: Mapping[int, str], columns: Mapping[End, str]
) -> str:
    """How many values the one side ``check`` (one of :data:`REPEATS`) reads holds more than
    once: one row, holding no value of the column."""
    (key,) = check.ends
    col = _q(columns[key])
    return (
        f"SELECT COUNT(*) AS repeated FROM (SELECT {col} FROM {relations[key.table_id]} "
        f"WHERE {col} IS NOT NULL GROUP BY {col} HAVING COUNT(*) > 1) AS r"
    )


def cycles(edges: Iterable[tuple[Any, Any]]) -> list[tuple[Any, ...]]:
    """The cycles among ``edges`` (child, parent): each set of nodes every one of which reaches
    every other up its parents (a strongly connected component of more than one node, or a node
    its own parent), once, as its nodes in order."""
    parents: dict[Any, list[Any]] = {}
    nodes: dict[Any, None] = {}
    looped: set[Any] = set()
    for child, parent in edges:
        parents.setdefault(child, []).append(parent)
        nodes.setdefault(child)
        nodes.setdefault(parent)
        if child == parent:
            looped.add(child)
    # Tarjan's algorithm, iteratively: no recursion limit on a deep hierarchy.
    index: dict[Any, int] = {}
    low: dict[Any, int] = {}
    stack: list[Any] = []
    on_stack: set[Any] = set()
    found: list[tuple[Any, ...]] = []
    for root in nodes:
        if root in index:
            continue
        work: list[tuple[Any, int]] = [(root, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = len(index)
                stack.append(node)
                on_stack.add(node)
            ups = parents.get(node, [])
            if i < len(ups):
                work.append((node, i + 1))
                up = ups[i]
                if up not in index:
                    work.append((up, 0))
                elif up in on_stack:
                    low[node] = min(low[node], index[up])
                continue
            if low[node] == index[node]:
                component = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    component.append(top)
                    if top == node:
                        break
                if len(component) > 1 or node in looped:
                    found.append(tuple(sorted(component, key=repr)))
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
    return sorted(found, key=repr)


def findings(check: Check, rows: list[tuple]) -> Suspicious | None:
    """What ``check``'s statement's ``rows`` find, None when nothing is suspicious."""
    if check.check == HIERARCHY_CYCLE:
        found = cycles((r[0], r[1]) for r in rows)
        if not found:
            return None
        return Suspicious(
            check.check, (check.relationship,), count=len(found), sample=tuple(found[:SAMPLE])
        )
    if check.check == ONE_SIDE_REPEATS:
        ((repeated,),) = rows
        if not repeated:
            return None
        return Suspicious(check.check, (check.relationship,), count=repeated)
    if not rows:
        return None
    return Suspicious(
        check.check,
        (check.relationship,),
        count=len(rows),
        sample=tuple(r[0] for r in rows[:SAMPLE]),
    )


async def checked_relationships(
    conn: "Connection", relationship_id: str | None = None
) -> list[dict]:
    """Every relationship in service between two tables, of which :func:`plan` says the data
    checks; none joining a table of a system domain or a derived or internal table (REQ-1387,
    amended 2026-12-15). ``relationship_id`` (None: every one) limits them to that one."""
    asked = select(
        relationships.c.id,
        relationships.c.relation_kind,
        relationships.c.cardinality,
        relationships.c.source_table_id,
        relationships.c.source_column,
        relationships.c.target_table_id,
        relationships.c.target_column,
        relationships.c.via_table_id,
        relationships.c.via_source_column,
        relationships.c.via_target_column,
    ).where(
        relationships.c.retired.is_(False),
        relationships.c.target_table_id.is_not(None),
        health_relationships(),
    )
    if relationship_id is not None:
        asked = asked.where(relationships.c.id == relationship_id)
    rows = await conn.execute_core(asked.order_by(relationships.c.id))
    return [dict(r._mapping) for r in rows.fetchall()]


# -- the scheduled run's record ---------------------------------------------------------------


def counts(found: Iterable[Suspicious]) -> dict[str, int]:
    """How many findings each check listed, every check named."""
    out = dict.fromkeys(CHECKS, 0)
    for f in found:
        out[f.check] += 1
    return out


def relationships_by_check(found: Iterable[Suspicious]) -> dict[str, list[list[str]]]:
    """Each check's findings, each by the relationships it concerns, every check named: what a
    reader's domain selection narrows a run's counts by (:func:`narrowed_counts`)."""
    out: dict[str, list[list[str]]] = {c: [] for c in CHECKS}
    for f in found:
        out[f.check].append(list(f.relationships))
    return out


def narrowed_counts(held: Mapping[str, list[list[str]]], viewed: frozenset[str]) -> dict[str, int]:
    """REQ-2259 (amended 2026-12-04): how many of a run's findings (``held``,
    :func:`relationships_by_check`) each check listed among the ``viewed`` relationships -- a
    finding counts when one of its relationships is viewed, as a Context Health read limits its
    own checks. The checks are the recorded run's own: one this version added is counted from its
    next run."""
    return {
        check: sum(1 for rels in listed if any(r in viewed for r in rels))
        for check, listed in held.items()
    }


async def record_run(
    conn: "Connection", ran_at: datetime, found: Iterable[Suspicious], unread: int
) -> None:
    """Record a scheduled run as the latest: its time, each check's count of findings and each
    finding's relationships, and the checks not run for want of a read right."""
    listed = list(found)
    await conn.upsert(
        relationship_check_runs,
        {
            "id": 1,
            "ran_at": ran_at,
            "counts": counts(listed),
            "findings": relationships_by_check(listed),
            "unread": unread,
        },
        index_elements=["id"],
        update_columns=["ran_at", "counts", "findings", "unread"],
    )


async def latest_run(conn: "Connection") -> dict | None:
    """The latest scheduled run (``ran_at``, ``counts``, ``findings``, ``unread``); None before
    the first."""
    row = (
        await conn.execute_core(
            select(
                relationship_check_runs.c.ran_at,
                relationship_check_runs.c.counts,
                relationship_check_runs.c.findings,
                relationship_check_runs.c.unread,
            ).where(relationship_check_runs.c.id == 1)
        )
    ).fetchone()
    return None if row is None else dict(row._mapping)
