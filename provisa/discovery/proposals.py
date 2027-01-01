# Copyright (c) 2026 Kenneth Stott
# Canary: 2d7c5b9e-4a13-4f68-8e0b-6c1f9a3d7e42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every proposal a discovery run read, kept with the run (REQ-413).

A run discards nothing: its rows hold every foreign key it found and every element of every
answer, with the confidence and reasoning given. A proposal that is not among the run's
suggestions carries why (:data:`REASONS`). The run's result lists them in one table, leaving out
only a pair already registered and one marked not to be recommended again (:data:`NOT_LISTED`,
amended 2026-11-18); a reviewer accepts those he ticks and marks those he does not want
recommended again (:func:`apply`), and what he leaves alone stays undecided: nothing is recorded
against it. One that names no two compared columns (:data:`ACCEPTABLE`) is listed with its reason
and cannot be decided.
"""

# Requirements: REQ-413, REQ-1586, REQ-2192

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, insert, select, update

from provisa.core.join_through import VIA_CARDINALITY, Hop, Through, existing, qualify
from provisa.core.schema_org import discovery_run_proposals as rows_t
from provisa.core.schema_org import relationship_candidates as candidates_t
from provisa.discovery import candidates as candidates_repo
from provisa.discovery.analyzer import RelationshipCandidate, UnpairedCandidate
from provisa.discovery.context import hybrid, likely_coincidence
from provisa.discovery.direction import ColumnRef, Kind, Proposal, stored_pairs

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.discovery.measure import Measure

#: Why an element of an answer made no proposal: it lacks a field, or a field is not of its
#: type, or its cardinality is neither many-to-one nor one-to-many.
INVALID_SHAPE = "invalid_shape"
#: It names a table or column the request did not compare.
UNKNOWN_COLUMN = "unknown_column"
#: Its two columns are not compared: not both of the request's type group, or their classes do
#: not meet.
NOT_COMPARABLE = "not_comparable"
#: The model's own confidence is under the threshold.
BELOW_THRESHOLD = "below_threshold"

#: Every reason a proposal is left out for: those of an answer's reading, then the removals of
#: :class:`provisa.discovery.direction.Removed`.
REASONS: tuple[str, ...] = (
    INVALID_SHAPE,
    UNKNOWN_COLUMN,
    NOT_COMPARABLE,
    BELOW_THRESHOLD,
    "same_column",
    "existing",
    "rejected",
    "out_of_scope",
)

#: The reasons a proposal is not listed for (REQ-413, amended 2026-11-18): its pair is already
#: registered, or marked not to be recommended again.
NOT_LISTED: frozenset[str] = frozenset({"existing", "rejected"})

#: The reasons a proposal left out for can still be decided by a reviewer. Not these: one that
#: names no two compared columns; two columns that are not compared; a column to itself; one
#: already registered; one already decided (rejected: a decided pair keeps its decision).
ACCEPTABLE: frozenset[str] = frozenset({BELOW_THRESHOLD, "out_of_scope"})

#: The reason a proposal marked not to be recommended again is rejected with.
NOT_AGAIN = "Not to be recommended again"


@dataclass(frozen=True)
class Recorded:
    """One proposal as a run read it. ``left_out`` None: it is among the run's suggestions.
    ``proposal`` None: the element named no two compared columns, and ``answer`` is the element
    as the model wrote it. A second scorer's confidence is the proposal's ``scored``. ``through``
    set: the suggestion joins two ends through a junction (:func:`junctions`)."""

    kind: Kind
    left_out: str | None
    proposal: Proposal | None = None
    answer: str | None = None
    #: A junction suggestion (REQ-1586): the relationship two of the run's suggestions make
    #: through the table both refer from, as confident as the less confident leg. ``proposal``
    #: is then None.
    through: Through | None = None
    confidence: float | None = None
    #: A junction suggestion's legs as measured (REQ-413, amended 2026-12-23); None for a leg that
    #: was not, a relationship already registered among them.
    legs: tuple[Measure | None, ...] = ()
    #: REQ-2192: two tables the source's code declares related on no columns; ``proposal`` is
    #: then None, and the reviewer supplies the columns on accepting it.
    unpaired: UnpairedCandidate | None = None


def _values(run_id: int, r: Recorded) -> dict[str, Any]:
    if r.through is not None:
        return _junction_values(run_id, r)
    if r.unpaired is not None:
        return _unpaired_values(run_id, r)
    p = r.proposal
    return {
        "run_id": run_id,
        "kind": r.kind,
        "source_table_id": None if p is None else p.start[0],
        "source_column": None if p is None else p.start[1],
        "target_table_id": None if p is None else p.end[0],
        "target_column": None if p is None else p.end[1],
        "confidence": None if p is None else p.stated,
        "scored": None if p is None else p.scored,
        "score": None if p is None else p.score,
        "cardinality": None if p is None else p.cardinality,
        "measure": None if p is None or p.measure is None else json.dumps(p.measure.as_dict()),
        "reasoning": None if p is None else p.reasoning,
        "suggested_name": None if p is None else (p.suggested_name or None),
        "left_out": r.left_out,
        "answer": r.answer,
        "via_table_id": None,
        "via_source_column": None,
        "via_target_column": None,
    }


def _junction_values(run_id: int, r: Recorded) -> dict[str, Any]:
    t = r.through
    assert t is not None
    return {
        "run_id": run_id,
        "kind": r.kind,
        "source_table_id": t.source_table_id,
        "source_column": t.source_column,
        "target_table_id": t.target_table_id,
        "target_column": t.target_column,
        "confidence": r.confidence,
        "scored": None,
        "score": None,
        "cardinality": VIA_CARDINALITY,
        "measure": json.dumps({"legs": [None if m is None else m.as_dict() for m in r.legs]}),
        "reasoning": None,
        "suggested_name": None,
        "left_out": r.left_out,
        "answer": None,
        "via_table_id": t.via_table_id,
        "via_source_column": t.via_source_column,
        "via_target_column": t.via_target_column,
    }


def _unpaired_values(run_id: int, r: Recorded) -> dict[str, Any]:
    u = r.unpaired
    assert u is not None
    return {
        "run_id": run_id,
        "kind": r.kind,
        "source_table_id": u.source_table_id,
        "source_column": None,
        "target_table_id": u.target_table_id,
        "target_column": None,
        "confidence": 1.0,  # declared by the source, as a foreign key is
        "scored": None,
        "score": None,
        "cardinality": u.cardinality,
        "measure": None,
        "reasoning": u.reasoning,
        "suggested_name": u.suggested_name or None,
        "left_out": r.left_out,
        "answer": None,
        "via_table_id": None,
        "via_source_column": None,
        "via_target_column": None,
    }


def needs_columns(row: Any) -> bool:
    """REQ-2192: the proposal names two tables and no columns: the reviewer supplies them."""
    return row.source_table_id is not None and row.source_column is None


async def rejected_unpaired(conn: "Connection") -> set[frozenset[int]]:
    """REQ-2192: the pairs of tables a proposal naming no columns was marked not to be
    recommended again for: later runs leave such a proposal of theirs out."""
    rows = (
        await conn.execute_core(
            select(rows_t.c.source_table_id, rows_t.c.target_table_id).where(
                rows_t.c.decision == "rejected",
                rows_t.c.source_table_id.is_not(None),
                rows_t.c.source_column.is_(None),
            )
        )
    ).fetchall()
    return {frozenset((int(r[0]), int(r[1]))) for r in rows}


def _hop(p: Proposal) -> Hop:
    return Hop(
        rel_id="",
        source_table_id=p.start[0],
        source_column=p.start[1],
        target_table_id=p.end[0],
        target_column=p.end[1],
        cardinality=p.cardinality,
    )


#: The proposals a junction's legs are: the run's suggestions, and those left out only because
#: they are suggested by an earlier run or registered already. The junction is found either way.
_LEGS: frozenset[str | None] = frozenset({None, "pending", "existing"})

#: A column pair to the hop registered between its two columns.
Registered = dict[frozenset[ColumnRef], Hop]

#: The confidence a registered hop is a leg at: it is a relationship already, not a guess.
_REGISTERED = 1.0


async def registered_hops(conn: "Connection") -> Registered:
    """Every single column pair a registered relationship joins directly, as it was registered:
    a relationship between two tables, and each leg of a junction relationship (the junction's
    key referring to the end's key). A junction relationship's own two ends are joined through
    their junction, not by a hop between them, so that pair is no hop (REQ-1586)."""
    from provisa.core.schema_org import relationships as r

    rows = (
        await conn.execute_core(
            select(
                r.c.id,
                r.c.source_table_id,
                r.c.source_column,
                r.c.target_table_id,
                r.c.target_column,
                r.c.cardinality,
                r.c.via_table_id,
                r.c.via_source_column,
                r.c.via_target_column,
            ).where(r.c.retired.is_(False))
        )
    ).fetchall()
    out: Registered = {}
    for row in rows:
        if row.target_table_id is None or not row.target_column:
            continue
        if row.via_table_id is None:
            hops = [
                (int(row.source_table_id), a, int(row.target_table_id), b, row.cardinality)
                for a, b in stored_pairs(row.source_column, row.target_column)
            ]
        else:
            hops = [
                (int(row.via_table_id), via_col, int(end_id), end_col, "many-to-one")
                for via_cols, end_id, end_cols in (
                    (row.via_source_column, row.source_table_id, row.source_column),
                    (row.via_target_column, row.target_table_id, row.target_column),
                )
                for via_col, end_col in stored_pairs(via_cols, end_cols)
            ]
        for start_t, start_c, end_t, end_c, cardinality in hops:
            out[frozenset({(start_t, start_c), (end_t, end_c)})] = Hop(
                rel_id=str(row.id),
                source_table_id=start_t,
                source_column=start_c,
                target_table_id=end_t,
                target_column=end_c,
                cardinality=cardinality or "",
            )
    return out


def _leg(r: Recorded, registered: Registered) -> tuple[Hop, float, Kind, Measure | None] | None:
    """The hop a proposal is as a junction's leg, how confident, and its measure: a suggestion (of
    this run or an earlier one) as proposed, at its score; one left out as registered, as the relationship
    registered between its columns, which is certain. A declared foreign key refers the way it is
    declared: its relationship is registered both ways round (REQ-2400), and a one-to-one does not
    say which side refers. A pair registered only as a junction relationship's two ends is no
    leg: they are joined through their junction (REQ-1586)."""
    p = r.proposal
    if p is None or r.left_out not in _LEGS:
        return None
    if r.left_out != "existing":
        return _hop(p), p.rank, r.kind, p.measure
    hops = [registered.get(frozenset({e[:2], e[2:]})) for e in p.column_pairs]
    hop = hops[0]
    if hop is None or None in hops:
        return None
    # A registered pair is not measured again (REQ-413, amended 2026-11-16).
    return _hop(p) if r.kind == "foreign_keys" else hop, _REGISTERED, r.kind, None


def junctions(read: list[Recorded], registered: Registered) -> list[Recorded]:
    """Each relationship two of the run's legs (:func:`_leg`) make through a junction both refer
    from (REQ-1586): J.a -> A and J.b -> B make A -> J -> B, proposed once for its two ends, as
    confident as its less confident leg, beside its two legs. A shared dimension is proposed as a many-to-many
    pair instead (REQ-413)."""
    legs = [leg for leg in (_leg(r, registered) for r in read) if leg is not None]
    # One per pair of ends: a pair is decided once, whichever junction it is joined through
    # (REQ-413, amended 2026-11-16), so the most confident junction is proposed, and of those
    # alike, the first junction table registered.
    best: dict[frozenset[ColumnRef], tuple[float, int, Recorded]] = {}
    for i, (first, first_rank, kind, first_measure) in enumerate(legs):
        for second, second_rank, _, second_measure in legs[i + 1 :]:
            through = qualify(first, second)
            if through is None or through.shape != "junction":
                continue
            confidence = min(first_rank, second_rank)
            ends = frozenset(
                {
                    (through.source_table_id, through.source_column),
                    (through.target_table_id, through.target_column),
                }
            )
            held = best.get(ends)
            if held is None or (-confidence, through.via_table_id) < (-held[0], held[1]):
                proposed = Recorded(
                    kind,
                    None,
                    through=through,
                    confidence=confidence,
                    legs=(first_measure, second_measure),
                )
                best[ends] = (confidence, through.via_table_id, proposed)
    return [proposed for _, _, proposed in best.values()]


async def _junction_left_out(conn: "Connection", through: Through) -> str | None:
    """Why a junction suggestion is left out: its two ends are joined through the junction already,
    or its pair was accepted or marked not to be recommended again."""
    if await existing(conn, through) is not None:
        return "existing"
    rc = candidates_t
    held = (
        await conn.execute_core(
            select(rc.c.status).where(
                rc.c.source_table_id == through.source_table_id,
                rc.c.source_column == through.source_column,
                rc.c.target_table_id == through.target_table_id,
                rc.c.target_column == through.target_column,
            )
        )
    ).scalar_one_or_none()
    return "rejected" if held == "rejected" else "existing" if held == "accepted" else None


async def record(conn: "Connection", run_id: int, read: list[Recorded]) -> None:
    """The run's rows made equal to ``read``: every proposal it has read so far. A row a reviewer
    decided is kept as it is. A junction both of whose legs are among its suggestions is proposed
    as one suggestion besides (:func:`junctions`)."""
    registered = await registered_hops(conn)
    joined = [
        replace(j, left_out=await _junction_left_out(conn, j.through))
        for j in junctions(read, registered)
        if j.through is not None
    ]
    async with conn.transaction():
        await conn.execute_core(
            delete(rows_t).where(rows_t.c.run_id == run_id, rows_t.c.decision.is_(None))
        )
        await conn.execute_core_many(insert(rows_t), [_values(run_id, r) for r in (*read, *joined)])


def decidable(left_out: str | None) -> bool:
    """Whether a reviewer may accept the proposal or mark it not to be recommended again."""
    return left_out is None or left_out in ACCEPTABLE


#: The measured cardinality no relationship has: neither column's values are distinct, so none
#: starts at one and ends at the other's key. Such a pair is accepted as a shared dimension
#: (:mod:`provisa.discovery.dimension`): a table holding each value once, which each side joins.
MANY_TO_MANY = "many-to-many"


@dataclass(frozen=True)
class Shared:
    """The shared dimension a many-to-many proposal joins on accepting it. ``name`` None: its
    two sides already join two different dimensions, so it cannot be accepted."""

    name: str | None
    reused: bool


def acceptable(left_out: str | None, shared: Shared | None) -> bool:
    """Whether a reviewer may accept the proposal: it can be decided, and a many-to-many pair
    (``shared``) names the dimension it joins."""
    return decidable(left_out) and (shared is None or shared.name is not None)


def score_of(row: Any) -> float | None:
    """A stored proposal's Score (REQ-413, amended 2026-11-28): the hybrid of its key match, its
    stated confidence and Jev's (:func:`provisa.discovery.context.hybrid`). None for an element
    that named no two compared columns: it is no pair to score."""
    if row.source_table_id is None:
        return None
    return hybrid(row.score, row.confidence, row.scored)


def _likely_coincidence(row: Any, measure: dict[str, Any] | None) -> bool:
    """A stored proposal's values likely only coincide (REQ-413, amended 2026-11-28): its
    measure found two surrogate ids and no confidence was stated (the model did not name it)."""
    if measure is None:
        return False
    return likely_coincidence(
        bool(measure.get("surrogate_keys")),
        measure["source"]["distinct"],
        measure["target"]["distinct"],
        row.confidence is not None,
    )


#: What the data said of a proposal (REQ-413, amended 2026-12-23): only one that passed starts
#: selected.
PASSED, FAILED, NOT_CHECKED = "passed", "failed", "not_checked"


def check_of(measures: list[dict[str, Any] | None]) -> str:
    """The check of a proposal resting on ``measures`` (its own, or a junction's two legs'): not
    checked when one of them compared no values, failed when one did not pass
    (:attr:`provisa.discovery.measure.Measure.passed`), else passed."""
    # A measure stored before a measure said whether it passed was not judged: not checked.
    passed = [None if m is None else m.get("passed") for m in measures]
    if any(p is None for p in passed):
        return NOT_CHECKED
    return PASSED if all(passed) else FAILED


def _legs(row: Any) -> list[dict[str, Any] | None]:
    """A stored junction suggestion's legs as measured, None for one that was not."""
    # One stored before its legs were kept has none measured.
    return [None] if row.measure is None else json.loads(row.measure)["legs"]


def _leg_views(row: Any, legs: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    """Each leg of a junction suggestion with its own result, so a row whose check failed says
    which leg failed: the junction's column, the end it refers to, its check and key match. The
    first leg is the source end's (``via_source_column``), the second the target end's."""
    # A suggestion stored before its legs were kept holds one None for both (:func:`_legs`): neither
    # leg was measured.
    measured = legs if len(legs) == 2 else [None, None]
    ends = (
        (row.via_source_column, row.source_table_id, row.source_column),
        (row.via_target_column, row.target_table_id, row.target_column),
    )
    return [
        {
            "via_column": via_column,
            "table_id": table_id,
            "column": column,
            "check": check_of([m]),
            "key_match": None if m is None else m["score"],
        }
        for (via_column, table_id, column), m in zip(ends, measured, strict=True)
    ]


def _view(row: Any, never_read: set[int], shared: Shared | None) -> dict[str, Any]:
    ends = {row.source_table_id, row.target_table_id} - {None}
    junction = row.via_table_id is not None
    legs = _legs(row) if junction else []
    measure = None if junction or row.measure is None else json.loads(row.measure)
    check = check_of(legs if junction else [measure])
    # A junction's key match is its weaker leg's.
    key_match = (
        row.score
        if not junction or check == NOT_CHECKED
        else min(m["score"] for m in legs if m is not None)
    )
    return {
        "id": int(row.id),
        "run_id": int(row.run_id),
        "kind": row.kind,
        "source_table_id": row.source_table_id,
        "source_column": row.source_column,
        "target_table_id": row.target_table_id,
        "target_column": row.target_column,
        "cardinality": row.cardinality,
        # REQ-413 (amended 2026-11-28): the Score the row is judged by, the hybrid of the three
        # numbers beside it; Key match is the measured value overlap; Confidence the model's, None
        # where it stated none; Jev's (``scored``) None where Jev gave none.
        "score": score_of(row),
        "key_match": key_match,
        "measured": key_match is not None,
        "measure": measure,
        "check": check,
        "confidence": row.confidence,
        "scored": row.scored,
        # Two surrogate ids whose values only coincide: marked, and never ticked to start.
        "likely_coincidence": _likely_coincidence(row, measure),
        "reasoning": row.reasoning,
        "suggested_name": row.suggested_name,
        "reason": row.left_out,
        "answer": row.answer,
        "decidable": decidable(row.left_out),
        # REQ-2192: it names no columns; accepting it takes the two the reviewer supplies.
        "needs_columns": needs_columns(row),
        "acceptable": acceptable(row.left_out, shared),
        # REQ-1986: one of its tables is never read, so no values were compared.
        "reduced_information": bool(ends & never_read),
        # REQ-413 (amended 2026-12-10): a suggestion whose values were compared is kept on a Score
        # that counts its key match.
        "admitted_on_key_values": row.left_out is None and row.score is not None,
        # A many-to-many pair: the shared dimension accepting it joins, and whether it is one
        # already registered (a second pair on the same values reuses it).
        "dimension": None
        if shared is None or shared.name is None
        else {"name": shared.name, "reused": shared.reused},
        # REQ-1586: a junction suggestion, the junction its two ends are joined through.
        "via": None
        if row.via_table_id is None
        else {
            "table_id": int(row.via_table_id),
            "source_column": row.via_source_column,
            "target_column": row.via_target_column,
        },
        # A junction suggestion's legs, each with its own result: which one failed a failed check.
        "legs": _leg_views(row, legs) if junction else None,
    }


async def listed(conn: "Connection", state: Any, run_id: int) -> list[dict[str, Any]]:
    """Every proposal of the run no reviewer has decided, but those already registered or marked
    not to be recommended again (:data:`NOT_LISTED`), the highest Score first (:func:`score_of`,
    REQ-413 amended 2026-11-28), those with none last."""
    from provisa.discovery.gather import tables_never_read

    found = (
        await conn.execute_core(
            select(rows_t)
            .where(
                rows_t.c.run_id == run_id,
                rows_t.c.decision.is_(None),
                rows_t.c.left_out.is_(None) | rows_t.c.left_out.notin_(sorted(NOT_LISTED)),
            )
            .order_by(rows_t.c.id)
        )
    ).fetchall()
    ends = {r.source_table_id for r in found} | {r.target_table_id for r in found}
    ends.discard(None)
    never_read = await tables_never_read(state, conn, sorted(ends)) if ends else set()

    rows = [_view(r, never_read, await _shared(conn, r)) for r in found]
    return sorted(rows, key=lambda r: (r["score"] is None, -(r["score"] or 0.0)))


async def _shared(conn: "Connection", row: Any) -> Shared | None:
    """The shared dimension a decidable many-to-many proposal joins; None for any other."""
    from provisa.discovery import dimension

    if row.cardinality != MANY_TO_MANY or not decidable(row.left_out):
        return None
    try:
        name, reused = await dimension.named(
            conn,
            (int(row.source_table_id), str(row.source_column)),
            (int(row.target_table_id), str(row.target_column)),
            row.suggested_name,
        )
    except dimension.TwoDimensions:
        return Shared(None, False)
    return Shared(name, reused)


class NotDecidable(ValueError):
    """A proposal that cannot be accepted or marked, and why."""


#: REQ-2192: the columns a reviewer supplies for a proposal that names none: (source, target).
Columns = tuple[str, str]


async def undecided(
    conn: "Connection", run_id: int, proposal_id: int, columns: Columns | None = None
) -> Any:
    """The proposal's row, refused by name when it cannot be decided: not among the run's
    undecided proposals, left out for a reason no reviewer decides, or its pair already decided.
    REQ-2192: ``columns`` are those a reviewer supplies for a proposal naming none, the row then
    carrying them; refused for one that names its own, and each must be a registered column of
    its table."""
    row = (
        await conn.execute_core(
            select(rows_t).where(rows_t.c.id == proposal_id, rows_t.c.run_id == run_id)
        )
    ).fetchone()
    if row is None or row.decision is not None:
        raise NotDecidable(f"Proposal {proposal_id} is not among the run's undecided proposals")
    if not decidable(row.left_out):
        raise NotDecidable(f"Proposal {proposal_id} cannot be decided: it is {row.left_out}")
    if columns is not None:
        if not needs_columns(row):
            raise NotDecidable(
                f"Proposal {proposal_id} names its own columns; none are supplied for it"
            )
        await _registered_columns(conn, proposal_id, row, columns)
        row = SimpleNamespace(
            **{**row._mapping, "source_column": columns[0], "target_column": columns[1]}
        )
    # REQ-413 (amended 2026-11-16): a pair once accepted or marked not to be recommended again
    # keeps that decision; storing the proposal would reopen it as pending.
    rc = candidates_t
    held = (
        await conn.execute_core(
            select(rc.c.status).where(
                rc.c.source_table_id == row.source_table_id,
                rc.c.source_column == row.source_column,
                rc.c.target_table_id == row.target_table_id,
                rc.c.target_column == row.target_column,
            )
        )
    ).scalar_one_or_none()
    if held is not None and held != "suggested":
        raise NotDecidable(f"Proposal {proposal_id} cannot be decided: its pair is already {held}")
    return row


async def _registered_columns(conn: "Connection", proposal_id: int, row: Any, columns: Columns):
    """REQ-2192: each supplied column a registered column of its end's table, refused by name."""
    from provisa.core.schema_org import table_columns

    for table_id, column in ((row.source_table_id, columns[0]), (row.target_table_id, columns[1])):
        found = (
            await conn.execute_core(
                select(table_columns.c.id).where(
                    table_columns.c.table_id == table_id, table_columns.c.column_name == column
                )
            )
        ).first()
        if found is None:
            raise NotDecidable(
                f"Proposal {proposal_id}: {column!r} is no registered column of table {table_id}"
            )


async def _candidate_of(
    conn: "Connection", run_id: int, proposal_id: int, columns: Columns | None = None
) -> int:
    """The proposal as a suggestion of its run: the stored suggestion it already is, or one
    stored now, with its measured cardinality and score. REQ-2192: one naming no columns is
    stored on the ``columns`` its reviewer supplied, refused by name without them."""
    row = await undecided(conn, run_id, proposal_id, columns)
    if row.source_column is None:
        raise NotDecidable(
            f"Proposal {proposal_id} names no columns: supply its source and target columns "
            "to accept it"
        )
    (candidate_id,) = await candidates_repo.store_candidates(
        conn,
        [
            RelationshipCandidate(
                source_table_id=int(row.source_table_id),
                source_column=str(row.source_column),
                target_table_id=int(row.target_table_id),
                target_column=str(row.target_column),
                cardinality=str(row.cardinality),
                confidence=hybrid(row.score, row.confidence, row.scored),
                reasoning=row.reasoning or "",
                suggested_name=row.suggested_name or "",
            )
        ],
        f"run:{run_id}",
    )
    return candidate_id


async def accept(
    conn: "Connection",
    run_id: int,
    proposal_id: int,
    name: str | None,
    cardinality: str | None = None,
    columns: Columns | None = None,
) -> str:
    """Accept one proposal of the run as a suggestion is accepted
    (:func:`provisa.discovery.candidates.accept`); the relationship it became. ``columns``
    (REQ-2192): those the reviewer supplied for a proposal naming none."""
    async with conn.transaction():
        candidate_id = await _candidate_of(conn, run_id, proposal_id, columns)
        accepted = await candidates_repo.accept(conn, candidate_id, name, cardinality)
        await conn.execute_core(
            update(rows_t)
            .where(rows_t.c.id == proposal_id)
            .values(decision="accepted", accepted_as=accepted["relationship_id"])
        )
    return str(accepted["relationship_id"])


async def shared_pair(conn: "Connection", run_id: int, proposal_id: int) -> bool:
    """Whether the run's proposal is a many-to-many pair, accepted as a shared dimension."""
    cardinality = (
        await conn.execute_core(
            select(rows_t.c.cardinality).where(
                rows_t.c.id == proposal_id, rows_t.c.run_id == run_id
            )
        )
    ).scalar_one_or_none()
    return cardinality == MANY_TO_MANY


async def junction_of(conn: "Connection", run_id: int, proposal_id: int) -> Through | None:
    """The relationship a junction suggestion of the run joins through its junction (REQ-1586);
    None for any other proposal."""
    row = (
        await conn.execute_core(
            select(rows_t).where(rows_t.c.id == proposal_id, rows_t.c.run_id == run_id)
        )
    ).fetchone()
    if row is None or row.via_table_id is None:
        return None
    return Through(
        shape="junction",
        via_table_id=int(row.via_table_id),
        source_table_id=int(row.source_table_id),
        source_column=str(row.source_column),
        target_table_id=int(row.target_table_id),
        target_column=str(row.target_column),
        via_source_column=str(row.via_source_column),
        via_target_column=str(row.via_target_column),
    )


async def accepted_as(conn: "Connection", run_id: int, proposal_id: int, made: str) -> None:
    """Record a proposal accepted as what accepting it made, ``made``: the shared dimension a
    many-to-many pair made or joined (:mod:`provisa.discovery.dimension`), or the relationship a
    junction suggestion made (REQ-1586). Its pair is accepted, so a later run never reopens it,
    and the run's row is decided."""
    async with conn.transaction():
        candidate_id = await _candidate_of(conn, run_id, proposal_id)
        await candidates_repo.mark_accepted(conn, candidate_id)
        await conn.execute_core(
            update(rows_t)
            .where(rows_t.c.id == proposal_id)
            .values(decision="accepted", accepted_as=made)
        )


async def not_again(conn: "Connection", run_id: int, proposal_id: int) -> None:
    """Mark one proposal of the run not to be recommended again: it is rejected, as a suggestion
    is (:func:`provisa.discovery.candidates.reject`), so later runs leave it out."""
    async with conn.transaction():
        row = await undecided(conn, run_id, proposal_id)
        if not needs_columns(row):
            candidate_id = await _candidate_of(conn, run_id, proposal_id)
            await candidates_repo.reject(conn, candidate_id, NOT_AGAIN)
        # REQ-2192: one naming no columns is no pair to store; its decided row is what later
        # runs leave its two tables out by (:func:`rejected_unpaired`).
        await conn.execute_core(
            update(rows_t).where(rows_t.c.id == proposal_id).values(decision="rejected")
        )
