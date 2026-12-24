# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3e9b05-2c84-4d1a-96e7-e0b4a8d5c217
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship discovery run (REQ-413): the kinds asked, the model chosen, a source set and a
target set; its request count before it runs; its work, reported as each request returns.

The count before Run (:func:`count`) reads no table and asks no source: it is computed from the
model store alone and is an upper bound on the requests the run makes
(:func:`provisa.discovery.windows.bound`).

The run's model defaults to the model assigned to relationship inference and may be any model of a
vendor with a key, for that run only (the assignment is never changed). Its limits (REQ-464) size
the windows. Foreign keys are read from the source tables' own constraints; semantics are asked of
the model. Suggestions are settled (:func:`provisa.discovery.direction.settle`) and stored as each
request returns, so they appear while the run goes on.
"""

# Requirements: REQ-413, REQ-464, REQ-1789

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar, cast

from provisa.codesource import discovery as code_discovery
from provisa.discovery import candidates as candidates_repo
from provisa.discovery import gather
from provisa.discovery.analyzer import RelationshipCandidate, UnpairedCandidate
from provisa.discovery.collector import collect_fk_for_tables, same_source_ids
from provisa.discovery.columns import TableFacts
from provisa.discovery.context import Scoring
from provisa.discovery.key_names import key_name_proposals
from provisa.discovery.direction import (
    ColumnRef,
    Edge,
    Kind,
    Known,
    Outcome,
    Proposal,
    Sampled,
    from_answer,
    reduced_tables,
    settle,
)
from provisa.discovery.measure import Measurer, governed_reader
from provisa.discovery.proposals import BELOW_THRESHOLD, Recorded, rejected_unpaired
from provisa.discovery.runner import (
    Control,
    KeyValues,
    Rescore,
    Tally,
    execute,
    judged,
    unnamed,
)
from provisa.discovery.windows import Plan, bound, plan, table_pairs
from provisa.profiler.classifications import org_kinds_on

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The operation whose assigned model a run uses unless it names another.
OPERATION = "relationship_inference"
SYSTEM_PROMPT = "You are a data analyst."

#: While a request is in flight the run says this often that it is still going: a request may take
#: longer (provisa.llm.client, ``call_timeout_s``) than a run may go without moving on
#: (provisa.discovery.runs.STALLED_AFTER).
STILL_GOING_EVERY_S = 60.0

_T = TypeVar("_T")


async def while_saying_still_going(
    work: Awaitable[_T], still_going: Callable[[], Awaitable[None]]
) -> _T:
    """``work``'s result; ``still_going`` is told every :data:`STILL_GOING_EVERY_S` until it ends.
    When ``still_going`` raises (the run has ended), ``work`` is left and the error is raised."""
    task = asyncio.ensure_future(work)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=STILL_GOING_EVERY_S)
            if done:
                return task.result()
            await still_going()
    finally:
        task.cancel()


@dataclass(frozen=True)
class KeyValueOverlap:
    """How a run measures its pairs (REQ-413, amended 2026-11-16 and 2026-11-18, each set in the
    discover dialog). ``cutoff`` None: Key value overlap is not chosen, and only the pairs that
    would start selected are measured (amended 2026-12-23); chosen, every semantic pair scored at
    ``cutoff`` or more is. Each column is read for at most ``sample_size`` non-null values; a pair whose source has ``contained_at`` of its values in a key target is a key
    relationship, and one where neither side is a key scores at most ``shared_ceiling``."""

    cutoff: float | None
    sample_size: int
    contained_at: float
    shared_ceiling: float

    @property
    def chosen(self) -> bool:
        return self.cutoff is not None

    @property
    def scoring(self) -> Scoring:
        return Scoring(self.contained_at, self.shared_ceiling)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cutoff": self.cutoff,
            "sample_size": self.sample_size,
            "contained_at": self.contained_at,
            "shared_ceiling": self.shared_ceiling,
        }


@dataclass(frozen=True, kw_only=True)
class RunSpec:
    """What a run is asked for. ``*_tables`` None: every table of the chosen domains. With
    ``same_as_source`` the target set is the source set."""

    kinds: frozenset[Kind]
    source_domains: tuple[str, ...]
    source_tables: tuple[int, ...] | None
    target_domains: tuple[str, ...] = ()
    target_tables: tuple[int, ...] | None = None
    same_as_source: bool = True
    #: (vendor, model) for this run only; None: the model assigned to relationship inference.
    model: tuple[str, str] | None = None
    #: The role of the person who started the run: each proposed pair's values are read as it
    #: (:mod:`provisa.discovery.measure`).
    role: str
    #: How its pairs are measured, and whether Key value overlap is chosen.
    key_values: KeyValueOverlap
    #: The tick threshold of the person who started the run, taken when it started and recorded
    #: with it (REQ-413, amended 2026-11-18): the model is told it, and a proposal at it or above
    #: is measured before it can start selected (amended 2026-12-23).
    threshold: float
    #: The distinct sample values read and shown to the model of each compared column (REQ-413,
    #: amended 2026-11-18: set in the discover dialog).
    samples_per_column: int
    #: The domains selected in the domain filter, as the person who started the run may reach them
    #: (REQ-2253): no table outside them is read or proposed, named or not. None: no narrowing.
    within: frozenset[str] | None
    #: REQ-2262: a relationship between the sets counts in either direction (the review after
    #: registration: the tables just registered against every table, each way round).
    either_way: bool = False


@dataclass
class ChosenModel:
    vendor: str
    model: str
    #: Why it cannot run (its vendor has no key); None when it can.
    problem: str | None
    input_tokens: int
    output_tokens: int
    limits_source: str
    client: Any

    @property
    def label(self) -> str:
        return f"{self.vendor}:{self.model}"

    def describe(self) -> dict[str, Any]:
        return {
            "vendor": self.vendor,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "limits_source": self.limits_source,
        }


def choose_model(
    config: dict[str, Any], api_keys: dict[str, str], choice: tuple[str, str] | None
) -> ChosenModel:
    """The run's model: the one assigned to relationship inference, or ``choice`` for this run
    only, in a copy of the resolved config so the assignment is never changed."""
    from provisa.llm.client import ProvisaLLMClient

    cfg = config
    if choice is not None:
        cfg = copy.deepcopy(config)
        cfg.setdefault("ai_models", {})[OPERATION] = {"vendor": choice[0], "model": choice[1]}
    client = ProvisaLLMClient(OPERATION, config=cfg, api_keys=api_keys)
    limits = client.limits()
    return ChosenModel(
        client.vendor,
        client.model,
        client.key_problem(),
        limits.input_tokens,
        limits.output_tokens,
        limits.source,
        client,
    )


@dataclass
class Prepared:
    source: list[TableFacts]
    #: None: the target set is the source set.
    target: list[TableFacts] | None
    #: The semantic calls; None when semantics is not asked.
    plan: Plan | None
    #: The tables of the sets whose read failed: left out of the run, each named with why.
    unread: list[gather.Unread]

    @property
    def tables(self) -> dict[int, TableFacts]:
        out = {t.table_id: t for t in self.source}
        out.update({t.table_id: t for t in self.target or []})
        return out

    @property
    def source_ids(self) -> set[int]:
        return {t.table_id for t in self.source}

    @property
    def target_ids(self) -> set[int]:
        return self.source_ids if self.target is None else {t.table_id for t in self.target}

    def sizes(self) -> dict[str, int]:
        return sizes(self.source, self.target)


def sizes(source: list[TableFacts], target: list[TableFacts] | None) -> dict[str, int]:
    """A run's sets as the count and the result give them: the tables of each, and how many of
    the run's tables are never read (REQ-1986: each requires a parameter and is not kept for
    good, so it takes part on its registration alone)."""
    tables = {t.table_id: t for t in [*source, *(target or [])]}
    return {
        "source_tables": len(source),
        "target_tables": len(source if target is None else target),
        "tables_not_read": sum(1 for t in tables.values() if t.reduced),
    }


def _left_out(
    named: tuple[int, ...] | None, kept: list[TableFacts], unread: list[gather.Unread]
) -> int:
    """How many of the tables chosen by name a set left out for being outside it (a system
    domain's, one out of service); none were when none were named. A table whose read failed is
    named in ``tables_unread`` instead."""
    if named is None:
        return 0
    return len(set(named) - {t.table_id for t in kept} - {u.table_id for u in unread})


async def table_sets(conn: "Connection", spec: RunSpec) -> tuple[list[int], list[int] | None]:
    """The ids of the source set and of the target set (None: the same as the source)."""
    source = await gather.scope_table_ids(
        conn, spec.source_domains, spec.source_tables, spec.within
    )
    if spec.same_as_source:
        return source, None
    target = await gather.scope_table_ids(
        conn, spec.target_domains, spec.target_tables, spec.within
    )
    return source, target


async def prepare(
    state: Any,
    spec: RunSpec,
    model: ChosenModel | None,
    on_table: Callable[[int, int], Awaitable[None]] | None = None,
) -> Prepared:
    """The run's tables with their facts, and, when semantics is asked, its requests;
    ``on_table(read, total)`` is told after each table is read."""
    async with state.model_db.acquire() as _conn:
        conn = cast("Connection", _conn)
        source_ids, target_ids = await table_sets(conn, spec)
        ids = set(source_ids) | set(target_ids or [])
        read, unread = await gather.table_facts(
            state, conn, sorted(ids), spec.samples_per_column, on_table
        )
    facts = {t.table_id: t for t in read}
    # A table whose read failed takes no part in the run; the result names it (REQ-413).
    source = [facts[i] for i in source_ids if i in facts]
    target = None if target_ids is None else [facts[i] for i in target_ids if i in facts]
    if model is None:
        return Prepared(source, target, None, unread)
    return Prepared(
        source, target, plan(source, target, model.input_tokens, model.output_tokens), unread
    )


#: What the count's ``requests`` are (REQ-413): the most a run of the scope makes, never fewer
#: than it makes. The count reads no table, so what a run reads can only take requests away.
UPPER_BOUND = "upper_bound"


async def count(state: Any, spec: RunSpec, model: ChosenModel | None) -> dict[str, Any]:
    """The request count before Run (REQ-413), for the chosen model: an upper bound on the calls
    of the run's first pass, from the model store alone, with the table pairs they list. No table is read, classified or sampled and no source is asked;
    with no model (foreign keys alone) there is no request to count."""
    async with state.model_db.acquire() as _conn:
        conn = cast("Connection", _conn)
        source_ids, target_ids = await table_sets(conn, spec)
        ids = set(source_ids) | set(target_ids or [])
        facts = {t.table_id: t for t in await gather.registered_facts(state, conn, sorted(ids))}
        kinds = tuple((await org_kinds_on(conn)).values())
    source = [facts[i] for i in source_ids]
    target = None if target_ids is None else [facts[i] for i in target_ids]
    k, calls, pairs = (
        (0, 0, 0)
        if model is None
        else bound(
            source,
            target,
            model.input_tokens,
            model.output_tokens,
            spec.samples_per_column,
            kinds,
        )
    )
    return {
        "requests": calls,
        "requests_are": UPPER_BOUND,
        # REQ-413 (amended 2026-11-18): calls list table pairs, not type groups.
        "by_group": {},
        "table_pairs": pairs,
        "table_pairs_per_request": k,
        "model": None if model is None else model.describe(),
        **sizes(source, target),
    }


def _candidate(p: Proposal) -> RelationshipCandidate:
    return RelationshipCandidate(
        source_table_id=p.start[0],
        source_column=p.start[1],
        target_table_id=p.end[0],
        target_column=p.end[1],
        cardinality=p.cardinality,
        confidence=p.rank,
        reasoning=p.reasoning,
        suggested_name=p.suggested_name,
    )


@dataclass
class Publisher:
    """Keeps the stored suggestions of one run equal to what it shows."""

    pool: Any
    scope: str
    stored: dict[Edge, int] = field(default_factory=dict)

    async def publish(self, shown: list[Proposal]) -> None:
        wanted = {p.edge: p for p in shown}
        fresh = [p for e, p in wanted.items() if e not in self.stored]
        gone = [e for e in self.stored if e not in wanted]
        async with self.pool.acquire() as _conn:
            conn = cast("Connection", _conn)
            if gone:
                await candidates_repo.withdraw(conn, [self.stored.pop(e) for e in gone])
            if fresh:
                ids = await candidates_repo.store_candidates(
                    conn, [_candidate(p) for p in fresh], self.scope
                )
                self.stored.update({p.edge: i for p, i in zip(fresh, ids, strict=True)})


ProgressSink = Callable[[dict[str, Any]], Awaitable[None]]
StopCheck = Callable[[], Awaitable[bool]]


def _fk_proposals(found: list[RelationshipCandidate]) -> list[Proposal]:
    return [
        from_answer(
            "foreign_keys",
            (c.source_table_id, c.source_column),
            (c.target_table_id, c.target_column),
            "many-to-one",
            1.0,
            c.reasoning,
            c.suggested_name,
        )
        for c in found
    ]


def _unpaired_records(
    found: list[UnpairedCandidate],
    source_ids: set[int],
    target_ids: set[int],
    not_again: set[frozenset[int]],
    *,
    either_way: bool,
) -> list[Recorded]:
    """REQ-2192: each unpaired candidate as the run keeps it, never settled (it has no columns to
    measure or turn): a suggestion when it starts in the source set and ends in the target set
    (or, ``either_way``, the reverse), else left out of scope; left out as rejected where a
    reviewer marked its two tables not again."""
    out = []
    for c in found:
        forward = c.source_table_id in source_ids and c.target_table_id in target_ids
        backward = (
            either_way and c.target_table_id in source_ids and c.source_table_id in target_ids
        )
        if frozenset((c.source_table_id, c.target_table_id)) in not_again:
            left_out: str | None = "rejected"
        elif not (forward or backward):
            left_out = "out_of_scope"
        else:
            left_out = None
        out.append(Recorded("foreign_keys", left_out, unpaired=c))
    return out


def _caching(read: Callable[[TableFacts, str], Awaitable[Sampled]]):
    cache: dict[tuple[int, str], Sampled] = {}

    async def cached(table: TableFacts, column: str) -> Sampled:
        key = (table.table_id, column)
        if key not in cache:
            cache[key] = await read(table, column)
        return cache[key]

    return cached


def _semantics_report(tally: Tally, outcome: Outcome) -> dict[str, Any]:
    """What semantics did, and when it suggests none, why. Every request failing is not the model
    proposing none: it is ``requests_failed`` (``unreadable`` when each answer was unreadable)."""
    shown = sum(1 for p in outcome.kept if p.kind == "semantics")
    if shown:
        empty = None
    elif tally.done and len(tally.failed) == tally.done and tally.unreadable < tally.done:
        empty = "requests_failed"
    elif tally.proposed == 0 and tally.unreadable:
        empty = "unreadable"
    elif tally.proposed == 0:
        empty = "none_proposed"
    elif (
        tally.below_threshold
        and tally.below_threshold + tally.invalid == tally.proposed + tally.zero_scored
    ):
        empty = BELOW_THRESHOLD
    else:
        empty = "filtered"
    return {"suggested": shown, "empty_reason": empty, **tally.as_dict()}


async def _refiner(state: Any, tables: dict[int, TableFacts]) -> Rescore | None:
    """REQ-1789: with a Jev key configured, each proposal is also scored by Jev, on what the run
    knows of its tables and columns; Jev's score is shown beside the model's. With Key value
    overlap chosen, the measured band pairs are asked once more with their measured overlap, and
    that informed score decides them (amended 2026-11-30, :func:`provisa.discovery.runner.informed`)."""
    from provisa.core.org_secrets import JEV, org_ai_key_or_none

    jev_key = await org_ai_key_or_none(state.model_db, JEV)
    if not jev_key:
        return None
    from provisa.discovery.rescoring import jev_scores

    async def refine(found: list[Proposal]) -> list[float | None] | None:
        return await jev_scores(found, tables, jev_key)

    return refine


def _measurer(state: Any, spec: RunSpec, tables: dict[int, TableFacts], known: Known) -> Measurer:
    """The run's one measurer, so no pair is read twice: each measured pair's values read as the
    person who started the run, at most the sample size of them per column. A pair already
    registered or decided is never measured as a new one (REQ-413)."""
    return Measurer(
        governed_reader(state, spec.role),
        tables,
        decided=known.existing | known.rejected,
        bound=spec.key_values.sample_size,
        scoring=spec.key_values.scoring,
    )


@dataclass(frozen=True)
class Checked:
    """A run's declared foreign keys and key name matches after their check: how many were
    measured, and whether Stop ended it."""

    proposals: list[Proposal]
    measured: int
    stopped: bool


async def checked(
    found: list[Proposal],
    shown: set[frozenset[ColumnRef]],
    floor: float,
    measurer: Measurer,
    still_going: Callable[[], Awaitable[None]],
    stop_asked: StopCheck,
) -> Checked:
    """``found``, the proposals no model made (a declared foreign key, which many engines do not
    enforce, and a key name match), each measured on its data before it can start selected
    (REQ-413, amended 2026-12-23). Only a pair the run shows (``shown``) and scored at ``floor`` or
    more is read. Its measure removes none. ``still_going`` is told after each, and Stop is read
    before each: a pair left is said to be unmeasured for it."""
    out: list[Proposal] = []
    measured, stopped = 0, False
    for p in found:
        if p.pair not in shown or p.rank < floor:
            out.append(p)
            continue
        stopped = stopped or await stop_asked()
        if stopped:
            out.append(measurer.stopped(p))
            continue
        out.append(await while_saying_still_going(measurer.measured(p), still_going))
        measured += 1
        await still_going()
    return Checked(out, measured, stopped)


#: Why a pair of a run whose only test is the key match is listed: no model names a pair there,
#: so every candidate pair is one (REQ-413, amended 2026-12-10).
KEY_MATCH_ONLY = "a candidate pair of a run whose only test is the key match"


async def key_match_only(
    source: list[TableFacts],
    target: list[TableFacts] | None,
    key_values: KeyValues,
    threshold: float,
    returned: Callable[[Tally, list[Proposal]], Awaitable[None]],
    stop_asked: StopCheck,
) -> tuple[Tally, list[Proposal]]:
    """A run where the key match is the only test (REQ-413, amended 2026-12-10, KEY VALUE OVERLAP
    ONLY PAST THE THRESHOLD): no model or Jev scores a pair, so every candidate pair (each two
    compared columns of each table pair, :func:`provisa.discovery.windows.table_pairs`) is
    measured, and its key match is its Score; a pair whose key match falls under the cutoff is
    ruled out. No model names a pair, so two surrogate ids whose values only coincide are marked
    a likely coincidence. ``returned`` is told after each table pair is measured; Stop is read
    before each, so the pair being measured finishes and what was found is kept."""
    assert key_values.only and key_values.cutoff is not None
    pairs = table_pairs(source, target)
    tally = Tally(total=0, threshold=threshold, table_pairs=len(pairs))
    proposals: list[Proposal] = []
    for pair in pairs:
        if await stop_asked():
            tally.stopped = True
            break
        candidates = [
            unnamed((pair.source.table_id, a.name), (pair.target.table_id, b.name), KEY_MATCH_ONLY)
            for a, b in pair.column_pairs()
        ]
        proposals.extend(await judged([], [], key_values, None, tally, candidates))
        await returned(tally, proposals)
    return tally, proposals


#: Every proposal a run has read so far, to be kept with it.
RecordSink = Callable[[list[Recorded]], Awaitable[None]]


async def perform(
    state: Any,
    spec: RunSpec,
    model: ChosenModel | None,
    prepared: Prepared,
    *,
    scope: str,
    progress: ProgressSink,
    stop_asked: StopCheck,
    record: RecordSink,
) -> dict[str, Any]:
    """Run the kinds asked over ``prepared``; ``progress`` is told after every step, and the run
    stops after the request in flight, or the table pair being measured where the key match is the
    only test, once ``stop_asked`` says so. The result says what each kind found and what was
    removed. ``record`` is given every proposal read so far, shown or left out with why, each time
    the suggestions are settled."""
    pool = state.model_db
    async with pool.acquire() as _conn:
        conn = cast("Connection", _conn)
        known: Known = await gather.known(conn)
        fk_found: list[RelationshipCandidate | UnpairedCandidate] = []
        # REQ-2192: the pairs of tables a reviewer marked an unpaired candidate of not again.
        not_again_unpaired = await rejected_unpaired(conn)
        if "foreign_keys" in spec.kinds:
            # REQ-2262: either way, a target table of a source table's own source may declare a
            # key into it; a foreign key never crosses sources, so no other table is asked.
            declaring = (
                prepared.source_ids
                | await same_source_ids(conn, prepared.source_ids, prepared.target_ids)
                if spec.either_way
                else prepared.source_ids
            )
            fk_found = await collect_fk_for_tables(
                state.source_pools.now("relationship discovery"),
                state.source_types,
                conn,
                declaring,
                code_relationships=partial(code_discovery.relationships, state),  # REQ-2267
            )
    tables = prepared.tables
    # Declared foreign keys are the first check, and are themselves checked against the data
    # below (REQ-413, amended 2026-12-23).
    fk = _fk_proposals([c for c in fk_found if isinstance(c, RelationshipCandidate)])
    unpaired = _unpaired_records(
        [c for c in fk_found if isinstance(c, UnpairedCandidate)],
        prepared.source_ids,
        prepared.target_ids,
        not_again_unpaired,
        either_way=spec.either_way,
    )
    # REQ-2262: matching key names and types, from the registered columns alone.
    named = (
        key_name_proposals(prepared.source, prepared.target, either_way=spec.either_way)
        if "key_names" in spec.kinds
        else []
    )
    publisher = Publisher(pool, scope)
    read_sample = _caching(gather.uniqueness_reader(state))

    def registered(read: Recorded) -> Recorded:
        """``read``, said to be already registered or rejected where it is: a proposal left out
        as an answer was read (the model rated it low, say) may be one of a relationship that
        exists or a pair a reviewer rejected, and is then not one a reviewer can still decide."""
        p = read.proposal
        if p is None:
            return read
        reverse = (p.end[0], p.end[1], p.start[0], p.start[1])
        if p.edge in known.existing or reverse in known.existing:
            return replace(read, left_out="existing")
        # REQ-413 (amended 2026-11-16): a pair marked not to be recommended again keeps that
        # decision, whatever this run's answer rated it.
        if p.edge in known.rejected or reverse in known.rejected:
            return replace(read, left_out="rejected")
        return read

    #: The proposals no model made: as found, then as checked against the data.
    ruled = Checked([*fk, *named], 0, False)

    async def settling(semantic: list[Proposal]) -> Outcome:
        return await settle(
            [*ruled.proposals, *semantic],
            tables,
            prepared.source_ids,
            prepared.target_ids,
            known,
            read_sample,
            either_way=spec.either_way,
        )

    async def settled(semantic: list[Proposal], unread: list[Recorded]) -> Outcome:
        outcome = await settling(semantic)
        await publisher.publish(outcome.kept)
        await record(
            [
                *(Recorded(p.kind, None, p) for p in outcome.kept),
                *unpaired,
                *(registered(r) for r in unread),
                *(Recorded(o.proposal.kind, o.reason, o.proposal) for o in outcome.left_out),
            ]
        )
        return outcome

    def report(
        tally: Tally | None, outcome: Outcome, key_match: Tally | None = None
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "suggestions": len(outcome.kept),
            "removed": outcome.removed.as_dict(),
            # The run's sets: what it compared, so what it did not is plain.
            **prepared.sizes(),
            "target_same_as_source": prepared.target is None,
            "source_domains": sorted({t.domain_id for t in prepared.source}),
            "target_domains": sorted({t.domain_id for t in prepared.target or prepared.source}),
            # Tables chosen by name that the run left out (a system domain's, one out of service).
            "source_left_out": _left_out(spec.source_tables, prepared.source, prepared.unread),
            "target_left_out": (
                0
                if spec.same_as_source
                else _left_out(spec.target_tables, prepared.target or [], prepared.unread)
            ),
            "decided_by": dict(outcome.decided_by),
            "stored_ids": sorted(publisher.stored.values()),
            # REQ-1986: suggestions with a table that is never read, so no values were compared.
            "on_reduced_information": sum(1 for p in outcome.kept if reduced_tables(p, tables)),
            # Tables whose read failed: left out of the run, each named with why.
            "tables_unread": [u.as_dict() for u in prepared.unread],
        }
        if "foreign_keys" in spec.kinds:
            out["foreign_keys"] = {
                "found": len(fk_found),
                "suggested": sum(1 for p in outcome.kept if p.kind == "foreign_keys"),
            }
        if "key_names" in spec.kinds:
            out["key_names"] = {
                "found": len(named),
                "suggested": sum(1 for p in outcome.kept if p.kind == "key_names"),
            }
        if ruled.proposals:
            # REQ-413 (amended 2026-12-23): the check of the pairs no model proposed.
            out["check"] = {"measured": ruled.measured, "stopped": ruled.stopped}
        if tally is not None:
            out["semantics"] = _semantics_report(tally, outcome)
        if spec.key_values.chosen:
            # REQ-413 (amended 2026-11-16): the run's summary states Key value overlap's settings.
            out["key_values"] = spec.key_values.as_dict()
        if key_match is not None:
            # REQ-413 (amended 2026-12-10): a key-match-only run's pairs, each measured.
            out["key_values"].update(
                table_pairs=key_match.table_pairs,
                measured=key_match.measured,
                admitted=key_match.admitted,
                stopped=key_match.stopped,
            )
        if model is not None:
            out["model"] = model.describe()
        return out

    first = (
        Tally(
            total=len(prepared.plan.calls),
            threshold=spec.threshold,
            table_pairs=prepared.plan.table_pairs,
        )
        if prepared.plan is not None
        else None
    )
    measurer = _measurer(state, spec, tables, known)
    # REQ-413 (amended 2026-12-10): with no model asked, the key match is the only test.
    key_values = KeyValues(measurer.all, spec.key_values.cutoff, only="semantics" not in spec.kinds)
    # Nothing is stored before it is checked: a suggestion is stored once, with its Score.
    outcome = await settling([])
    latest = report(first, outcome)
    await progress(latest)
    ruled = await checked(
        ruled.proposals,
        {p.pair for p in outcome.kept},
        spec.threshold if spec.key_values.cutoff is None else spec.key_values.cutoff,
        measurer,
        lambda: progress(latest),
        stop_asked,
    )
    outcome = await settled([], [])
    latest = report(first, outcome)
    await progress(latest)
    if model is None:
        if not spec.key_values.chosen:
            return report(None, outcome)

        async def measured(tally: Tally, proposals: list[Proposal]) -> None:
            nonlocal outcome
            outcome = await settled(proposals, tally.left_out)
            await progress(report(None, outcome, tally))

        tally, _ = await key_match_only(
            prepared.source,
            prepared.target,
            key_values,
            spec.threshold,
            measured,
            stop_asked,
        )
        # ``measured`` settled every pair measured; with none, the outcome above stands.
        return report(None, outcome, tally)

    class _Control(Control):
        async def stop_asked(self) -> bool:
            return await stop_asked()

        async def returned(self, tally: Tally, proposals: list[Proposal]) -> None:
            nonlocal outcome, latest
            outcome = await settled(proposals, tally.left_out)
            latest = report(tally, outcome)
            await progress(latest)

    def ask(prompt: str, max_tokens: int) -> Any:
        return model.client.complete_sync_detailed(prompt, SYSTEM_PROMPT, max_tokens)

    async def in_flight(call: Callable[..., Any], *args: Any) -> Any:
        return await while_saying_still_going(
            asyncio.to_thread(call, *args), lambda: progress(latest)
        )

    assert prepared.plan is not None
    tally, proposals = await execute(
        prepared.plan,
        model.output_tokens,
        ask,
        _Control(),
        threshold=spec.threshold,
        key_values=key_values,
        refine=await _refiner(state, tables),
        to_thread=in_flight,
    )
    outcome = await settled(proposals, tally.left_out)
    return report(tally, outcome)
