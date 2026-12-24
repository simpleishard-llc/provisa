# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d4e92-1a6c-4f38-8e25-d3f6a9c1b748
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which way a suggested relationship runs, and which pairs are left out of a run's list (REQ-413).

A relationship starts at the referring column and ends at the one side, many-to-one. When both
directions are suggested one is kept, by the first rule that decides (:data:`RULES` in order): a
foreign key constraint; a primary key is the one side; roles (it starts at the fact-like table and
ends at the dimension-like table, a recorded role used where there is one, else inferred per pair);
the model's statement of many-to-one; the higher confidence; only then a bounded sample of each
column read for repeated values, the side with none being the one side, reported as unique in a
sample of N rows; last, the table whose domain and name sort first.

A run lists every pair it found (amended 2026-11-18). Left out, each kind counted
(:class:`Removed`), are only: a column to that same column (not a pair; two different columns of
one table are kept); a pair already registered, in either direction (a junction's legs and
accepted pairs among them); a pair marked not to be recommended again, in either direction; a
pair with an end outside the run's source or target tables. Two directions of one pair are one
row, and a semantic proposal of a foreign key's pair is shown once, as the foreign key, its note
joining the key's. Any other rule only sets a pair's cardinality, score and note: primary key to
primary key, both sides repeating in the sample (many-to-many), neither column's values distinct,
a pair still waiting from an earlier run.

A foreign key of several columns is one pair, each end its columns listed in order as a relationship
stores them (REQ-1586, ``key_list``). A proposal by any other kind of one of its column pairs is
part of that key and is shown once, with it: on its own it is no relationship.

Each pair left out is given back with why (:class:`LeftOut`), so a run can keep it and a reviewer
can read it.
"""

# Requirements: REQ-413

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from provisa.discovery.columns import TableFacts
from provisa.discovery.context import hybrid

if TYPE_CHECKING:
    from provisa.discovery.measure import Measure

Kind = Literal["foreign_keys", "semantics", "key_names"]
ColumnRef = tuple[int, str]  # (table id, column name, or a key's columns separated by commas)
Edge = tuple[int, str, int, str]  # (start table, start column, end table, end column)


#: The rules that choose a direction, in the order they are tried.
RULES: tuple[str, ...] = (
    "foreign_key",
    "primary_key",
    "roles",
    "model_statement",
    "confidence",
    "uniqueness_sample",
    "fixed_order",
)


@dataclass(frozen=True)
class Proposal:
    """A relationship as proposed: ``start`` the referring column as the proposal states it
    (a one-to-many answer is read the other way round), ``written`` the direction it was written
    in."""

    kind: Kind
    start: ColumnRef
    end: ColumnRef
    written: tuple[ColumnRef, ColumnRef]
    confidence: float
    reasoning: str
    suggested_name: str = ""
    #: The confidence a second scorer gave it (REQ-1789): shown beside the model's.
    scored: float | None = None
    #: Its values measured against each other (:mod:`provisa.discovery.measure`), and the score
    #: that gives it; None where no values were compared, and the model's confidence stands.
    measure: Measure | None = None
    score: float | None = None
    #: Both columns repeated their values in a sample (:func:`decide`): many-to-many unless a
    #: measure says otherwise.
    repeating: bool = False
    #: Whether its proposer stated its confidence. False: a column pair the model was asked about
    #: and did not name, which scores zero (REQ-413, amended 2026-11-18) and whose Confidence is
    #: shown empty, never 0 (amended 2026-11-28).
    named: bool = True
    #: A declared key of several columns: each column of ``start`` with the one of ``end`` it
    #: references, in order. Empty: it joins one column to one.
    key: tuple[tuple[str, str], ...] = ()

    @property
    def stated(self) -> float | None:
        """Its confidence as its proposer stated it; None where it stated none."""
        return self.confidence if self.named else None

    @property
    def rank(self) -> float:
        """The score it is judged by (REQ-413, amended 2026-11-28): the hybrid of its key match
        (the measure's score), its stated confidence and Jev's re-score
        (:func:`provisa.discovery.context.hybrid`). Where it was measured its key match may raise
        or lower it (amended 2026-12-10, KEY VALUE OVERLAP ONLY PAST THE THRESHOLD)."""
        return hybrid(self.score, self.stated, self.scored)

    @property
    def likely_coincidence(self) -> bool:
        """Its values likely only coincide: two surrogate ids the model did not name (REQ-413,
        amended 2026-11-28). It never starts ticked."""
        return self.measure is not None and self.measure.likely_coincidence(self.named)

    @property
    def cardinality(self) -> str:
        """The measure's cardinality where it says one, else many-to-many where both columns
        repeated in a sample, else many-to-one as it was proposed. A key of several columns is
        declared, and a shared dimension holds one column (:mod:`provisa.discovery.dimension`):
        one whose values repeat on both sides stays the many-to-one it is declared, and its
        measure fails its check."""
        found = self._measured_cardinality or ("many-to-many" if self.repeating else "many-to-one")
        return "many-to-one" if found == "many-to-many" and self.composite else found

    @property
    def _measured_cardinality(self) -> str | None:
        return None if self.measure is None else self.measure.cardinality()

    @property
    def repeats_on_both_sides(self) -> bool:
        """Its measure found neither side's values distinct."""
        return self._measured_cardinality == "many-to-many"

    @property
    def composite(self) -> bool:
        """Whether it joins several columns together."""
        return bool(self.key)

    @property
    def column_pairs(self) -> tuple[Edge, ...]:
        """The column pairs it joins: its own, or a key of several columns' one by one."""
        if not self.key:
            return (self.edge,)
        return tuple((self.start[0], a, self.end[0], b) for a, b in self.key)

    @property
    def edge(self) -> Edge:
        return (self.start[0], self.start[1], self.end[0], self.end[1])

    @property
    def pair(self) -> frozenset[ColumnRef]:
        return frozenset({self.start, self.end})


def from_answer(
    kind: Kind,
    source: ColumnRef,
    target: ColumnRef,
    cardinality: str,
    confidence: float,
    reasoning: str,
    suggested_name: str = "",
    key: tuple[tuple[str, str], ...] = (),
) -> Proposal:
    """A proposal from an element of a model's answer (or a foreign key: many-to-one)."""
    start, end = (source, target) if cardinality == "many-to-one" else (target, source)
    return Proposal(
        kind, start, end, (source, target), confidence, reasoning, suggested_name, key=key
    )


@dataclass
class Removed:
    """How many proposals each reason left out of the run's list."""

    same_column: int = 0
    existing: int = 0
    rejected: int = 0
    out_of_scope: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class Sampled:
    """A column's bounded sample: how many rows were read and whether a value repeated."""

    rows: int
    repeats: bool


SampleReader = Callable[[TableFacts, str], Awaitable[Sampled]]


@dataclass
class Known:
    """What a run's suggestions are checked against."""

    existing: set[Edge] = field(default_factory=set)
    pending: set[Edge] = field(default_factory=set)
    rejected: set[Edge] = field(default_factory=set)
    #: Keys of the tables of the run, and relationships already ending at each table: what a
    #: role is inferred from.
    relationships_ending: set[int] = field(default_factory=set)

    def registered(self, p: Proposal) -> bool:
        """Whether ``p``'s pair is registered already, in either direction: each column pair of
        it is, whether by one relationship or by one a column (REQ-1094)."""
        return all(_either_way(e, self.existing) for e in p.column_pairs)

    def not_again(self, p: Proposal) -> bool:
        """Whether ``p``'s pair is marked not to be recommended again, in either direction."""
        return _either_way(p.edge, self.rejected)


def stored_pairs(start: str, end: str) -> tuple[tuple[str, str], ...]:
    """The column pairs two ends of a stored relationship join: a key of several columns lists as
    many on each end (REQ-1586). Ends that list different numbers are no such key but one column
    each, one whose own name holds a comma: registration stores a declared key's column by name."""
    from provisa.compiler.sql_types import key_list

    starts, ends = key_list(start), key_list(end)
    return tuple(zip(starts, ends, strict=True)) if len(starts) == len(ends) else ((start, end),)


def _either_way(edge: Edge, among: set[Edge]) -> bool:
    return edge in among or (edge[2], edge[3], edge[0], edge[1]) in among


def _is_pk(tables: dict[int, TableFacts], ref: ColumnRef) -> bool:
    col = tables[ref[0]].column(ref[1])
    return col is not None and col.is_primary_key


def inferred_role(table: TableFacts, others: Sequence[TableFacts], known: Known) -> str | None:
    """A table's role inferred per pair (REQ-413): fact-like holds two or more columns matching
    other tables' keys; dimension-like has a single-column key whose name recurs elsewhere or
    relationships already ending there. Neither, or both: None."""
    elsewhere = [t for t in others if t.table_id != table.table_id]
    other_keys = {k for t in elsewhere for k in t.primary_key}
    fact = sum(1 for c in table.columns if c.name in other_keys) >= 2
    key = table.primary_key
    dimension = len(key) == 1 and (
        any(t.column(key[0]) is not None for t in elsewhere)
        or table.table_id in known.relationships_ending
    )
    if fact == dimension:
        return None
    return "fact" if fact else "dimension"


def role_of(table: TableFacts, others: Sequence[TableFacts], known: Known) -> str | None:
    """The recorded role where there is one, else the inferred one."""
    if table.role in ("fact", "dimension"):
        return table.role
    return inferred_role(table, others, known)


@dataclass(frozen=True)
class Decision:
    start: ColumnRef
    rule: str
    evidence: str = ""


async def decide(
    proposals: Sequence[Proposal],
    tables: dict[int, TableFacts],
    known: Known,
    read_sample: SampleReader,
) -> Decision | None:
    """The direction of one pair of columns proposed both ways, by the first rule that decides
    (:data:`RULES`). None: both columns repeat in their samples, so neither is the one side
    (:func:`settle` lists the pair as many-to-many)."""
    a, b = sorted(proposals[0].pair)
    starts = {p.start for p in proposals}

    fk_starts = {p.start for p in proposals if p.kind == "foreign_keys"}
    if len(fk_starts) == 1:
        return Decision(next(iter(fk_starts)), "foreign_key")

    a_pk, b_pk = _is_pk(tables, a), _is_pk(tables, b)
    if a_pk != b_pk:
        return Decision(b if a_pk else a, "primary_key")

    if a[0] != b[0]:
        universe = list(tables.values())
        ra = role_of(tables[a[0]], universe, known)
        rb = role_of(tables[b[0]], universe, known)
        if {ra, rb} == {"fact", "dimension"}:
            return Decision(a if ra == "fact" else b, "roles")

    if len(starts) == 1:
        return Decision(next(iter(starts)), "model_statement")

    best: dict[ColumnRef, float] = {}
    for p in proposals:
        best[p.start] = max(best.get(p.start, 0.0), p.rank)
    if best.get(a, 0.0) != best.get(b, 0.0):
        return Decision(a if best.get(a, 0.0) > best.get(b, 0.0) else b, "confidence")

    if proposals[0].composite:
        # Two tables that each declare the same key of several columns to the other: each side is
        # a unique key, as a foreign key requires, so no sample tells them apart.
        return _fixed_order(tables, a, b)

    if tables[a[0]].reduced or tables[b[0]].reduced:
        # REQ-1986: a table that requires a parameter is never read, so no sample of either
        # column decides; the pair goes to the last rule.
        return _fixed_order(tables, a, b)

    sa = await read_sample(tables[a[0]], a[1])
    sb = await read_sample(tables[b[0]], b[1])
    if sa.repeats and sb.repeats:
        return None
    if sa.repeats != sb.repeats:
        one, sample = (b, sb) if sa.repeats else (a, sa)
        start = a if one == b else b
        evidence = f"{one[1]} unique in a sample of {sample.rows} rows"
        return Decision(start, "uniqueness_sample", evidence)

    return _fixed_order(tables, a, b)


def _fixed_order(tables: dict[int, TableFacts], a: ColumnRef, b: ColumnRef) -> Decision:
    ta, tb = tables[a[0]], tables[b[0]]
    first = a if (ta.domain_id, ta.table_name, a[1]) <= (tb.domain_id, tb.table_name, b[1]) else b
    return Decision(first, "fixed_order")


def reduced_tables(p: Proposal, tables: dict[int, TableFacts]) -> list[str]:
    """The tables of a suggestion that were never read (each requires a parameter): it was found
    on reduced information, their registration alone, and no value of theirs was compared."""
    ids = dict.fromkeys((p.start[0], p.end[0]))
    return [tables[i].table_name for i in ids if tables[i].reduced]


def _marked(p: Proposal, tables: dict[int, TableFacts]) -> Proposal:
    """``p`` saying so when it was found on reduced information, for whoever reviews it."""
    unread = reduced_tables(p, tables)
    if not unread:
        return p
    note = (
        f"no values were compared: {', '.join(unread)} "
        f"{'requires a parameter and is' if len(unread) == 1 else 'require parameters and are'} "
        "never read"
    )
    return _noted(p, note)


def turned(p: Proposal) -> Proposal:
    """``p`` read the other way round: its measure turned with it, and scored that way."""
    p = replace(p, start=p.end, end=p.start, key=tuple((b, a) for a, b in p.key))
    if p.measure is None:
        return p
    measure = p.measure.turned()
    return replace(p, measure=measure, score=measure.score())


def _kept(proposals: Sequence[Proposal], decision: Decision) -> tuple[Proposal, Proposal]:
    """The proposal kept for a decided pair, and how it is shown: the most confident one in the
    decided direction, or the most confident one turned that way; the decision's evidence joins
    its reasoning."""
    ranked = sorted(proposals, key=lambda p: (p.kind != "foreign_keys", -p.rank))
    same = [p for p in ranked if p.start == decision.start]
    chosen = same[0] if same else ranked[0]
    shown = chosen if same else turned(chosen)
    if decision.evidence:
        reasoning = (
            f"{shown.reasoning}; {decision.evidence}" if shown.reasoning else decision.evidence
        )
        shown = replace(shown, reasoning=reasoning)
    return chosen, shown


def _needs_decision(proposals: Sequence[Proposal]) -> bool:
    """Both directions suggested: written both ways, or read both ways."""
    return len({p.written for p in proposals}) > 1 or len({p.start for p in proposals}) > 1


@dataclass(frozen=True)
class LeftOut:
    """A proposal that is not shown, and why: a field of :class:`Removed`, or a reason an answer's
    element was not kept for (:mod:`provisa.discovery.runner`)."""

    proposal: Proposal
    reason: str


@dataclass
class Outcome:
    kept: list[Proposal]
    removed: Removed
    #: How many pairs each rule decided.
    decided_by: dict[str, int]
    #: Every proposal removed, each with the field of :class:`Removed` that counts it.
    left_out: list[LeftOut] = field(default_factory=list)


async def settle(
    proposals: Sequence[Proposal],
    tables: dict[int, TableFacts],
    source_ids: set[int],
    target_ids: set[int],
    known: Known,
    read_sample: SampleReader,
    *,
    either_way: bool = False,
) -> Outcome:
    """The suggestions to show, from every proposal of a run: removals applied, one direction
    kept per pair of columns, only relationships starting in the source set and ending in the
    target set; ``either_way`` (REQ-2262), also those starting in the target set and ending in
    the source set."""
    removed = Removed()
    left_out: list[LeftOut] = []

    def leave_out(p: Proposal, reason: str) -> None:
        setattr(removed, reason, getattr(removed, reason) + 1)
        left_out.append(LeftOut(p, reason))

    decided_by: dict[str, int] = {}
    by_pair: dict[frozenset[ColumnRef], list[Proposal]] = {}
    # Each column pair of a declared key of several columns, to that key's pair.
    key_of: dict[frozenset[ColumnRef], frozenset[ColumnRef]] = {
        frozenset({(a, a_col), (b, b_col)}): p.pair
        for p in proposals
        if p.kind == "foreign_keys" and p.composite
        for a, a_col, b, b_col in p.column_pairs
    }
    parts: dict[frozenset[ColumnRef], list[Proposal]] = {}
    for p in proposals:
        if p.start == p.end:
            leave_out(p, "same_column")
        elif p.kind != "foreign_keys" and p.pair in key_of:
            parts.setdefault(key_of[p.pair], []).append(p)
        else:
            by_pair.setdefault(p.pair, []).append(p)

    kept: list[Proposal] = []
    for pair, group in by_pair.items():
        if not _needs_decision(group):
            chosen = min(group, key=lambda p: (p.kind != "foreign_keys", -p.rank))
            shown_as = chosen
        else:
            decision = await decide(group, tables, known, read_sample)
            repeating = decision is None
            if decision is None:
                a, b = sorted(group[0].pair)
                decision = _fixed_order(tables, a, b)
            decided_by[decision.rule] = decided_by.get(decision.rule, 0) + 1
            chosen, shown_as = _kept(group, decision)
            if repeating:
                shown_as = _noted(replace(shown_as, repeating=True), _BOTH_REPEATING)
        # Two directions of one pair are one row; a semantic proposal of a foreign key's pair
        # is shown once, as the foreign key, its note joining the key's.
        if chosen.kind == "foreign_keys":
            for p in (*group, *parts.get(pair, ())):
                # A pair the model did not name was not proposed by it.
                if p.kind == "semantics" and p.named:
                    shown_as = _noted(shown_as, _also_proposed(p))
        kept.append(shown_as)

    shown: list[Proposal] = []
    for p in kept:
        forward = p.start[0] in source_ids and p.end[0] in target_ids
        backward = either_way and p.end[0] in source_ids and p.start[0] in target_ids
        if not (forward or backward):
            leave_out(p, "out_of_scope")
        elif known.registered(p):
            leave_out(p, "existing")
        elif known.not_again(p):
            leave_out(p, "rejected")
        else:
            shown.append(_marked(_judged(p, tables, known), tables))
    return Outcome(shown, removed, decided_by, left_out)


_BOTH_REPEATING = "values repeat on both sides in a sample, so neither column is the one side"


def _noted(p: Proposal, note: str) -> Proposal:
    return replace(p, reasoning=f"{p.reasoning}; {note}" if p.reasoning else note)


def _also_proposed(p: Proposal) -> str:
    said = f": {p.reasoning}" if p.reasoning else ""
    return f"also proposed by the model at {round(p.confidence * 100)}%{said}"


def _judged(p: Proposal, tables: dict[int, TableFacts], known: Known) -> Proposal:
    """``p`` with the notes of the rules that once left such a pair out and now only describe
    it (REQ-413, amended 2026-11-18)."""
    if p.composite:
        ends = [(p.start[0], {a for a, _ in p.key}), (p.end[0], {b for _, b in p.key})]
        if all(set(tables[t].primary_key) == columns for t, columns in ends):
            p = _noted(p, "both keys are primary keys")
    elif _is_pk(tables, p.start) and _is_pk(tables, p.end):
        p = _noted(p, "both columns are primary keys")
    if p.repeats_on_both_sides and not p.repeating:
        p = _noted(p, f"neither {'key' if p.composite else 'column'}'s values are distinct")
    if _either_way(p.edge, known.pending):
        p = _noted(p, "suggested by an earlier run and not yet decided")
    return p
