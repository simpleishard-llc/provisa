# Copyright (c) 2026 Kenneth Stott
# Canary: bb8abeda-ce51-4005-91ad-09e8e7e5aa4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The consequences gate: what a save of a model object does to the objects built on it (REQ-1969).

A save proposes a :class:`Change`. :func:`assess` asks the object kind's judgement
(``JUDGEMENTS``) what becomes of each object the change touches and answers an
:class:`Assessment`, whose verdict is one of three:

* HARMLESS -- nothing is touched: saved at once;
* CONSEQUENTIAL -- feasible, and each affected object is listed with its outcome: saved only with
  the confirmation of exactly that list (:attr:`Assessment.confirmation`);
* NOT_FEASIBLE -- something blocks it, and is named: refused.

The judgement is each kind's own. The verdict, the list, its confirmation and the marking of the
affected objects (:func:`settle`) are this module's, the same for every kind. A kind with no
judgement is refused by name, never passed as harmless.

A caller that cannot answer a question (a configuration load, a remote re-introspection) passes no
confirmation, so a consequential save of its is refused with the list.

A judgement reads the model store. It cannot see a client outside the product that names an object
in its own text; the API says so beside the list."""

# Requirements: REQ-1969, REQ-1918, REQ-020

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from provisa.core.repositories.integrity import Dependent, ObjectRef, column_dependents, guard

if TYPE_CHECKING:
    from provisa.core.database import Connection


class Verdict(Enum):
    HARMLESS = "harmless"
    CONSEQUENTIAL = "consequential"
    NOT_FEASIBLE = "not_feasible"


class Outcome(Enum):
    """What becomes of an affected object."""

    BLOCKS = "blocks"  # nothing becomes of it: the change is not made while it stands
    NEEDS_REVIEW = "needs_review"  # kept, flagged for its steward


@dataclass(frozen=True)
class Change:
    """A proposed save of ``ref``: its deletion, or the columns an update takes out of it."""

    ref: ObjectRef
    deletes: bool = False
    drops_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class Affected:
    dependent: Dependent
    outcome: Outcome
    column: str | None = None  # the dropped column it refers to


@dataclass(frozen=True)
class Assessment:
    change: Change
    affected: tuple[Affected, ...]

    @property
    def verdict(self) -> Verdict:
        if any(a.outcome is Outcome.BLOCKS for a in self.affected):
            return Verdict.NOT_FEASIBLE
        return Verdict.CONSEQUENTIAL if self.affected else Verdict.HARMLESS

    @property
    def confirmation(self) -> str:
        """What confirms exactly this list for exactly this change: a digest of both, so a list
        that has changed since it was shown is not confirmed by the earlier answer."""
        listed = sorted(
            [a.column or "", a.dependent.ref.kind, str(a.dependent.ref.id), a.outcome.value]
            for a in self.affected
        )
        change = [
            self.change.ref.kind,
            str(self.change.ref.id),
            self.change.deletes,
            sorted(self.change.drops_columns),
        ]
        return hashlib.sha256(json.dumps([change, listed]).encode()).hexdigest()

    def passes(self, confirmed: str | None) -> bool:
        """Whether the save proceeds, given what the caller confirmed."""
        verdict = self.verdict
        if verdict is Verdict.CONSEQUENTIAL:
            return confirmed == self.confirmation
        return verdict is Verdict.HARMLESS

    def by_column(self) -> dict[str, list[Dependent]]:
        """By dropped column, the objects the answer is about: those that block the change where
        it is not feasible, else every affected one."""
        blocked = self.verdict is Verdict.NOT_FEASIBLE
        columns: dict[str, list[Dependent]] = {}
        for a in self.affected:
            if blocked and a.outcome is not Outcome.BLOCKS:
                continue
            assert a.column is not None
            columns.setdefault(a.column, []).append(a.dependent)
        return columns


Judgement = Callable[["Connection", Change], Awaitable[list[Affected]]]


async def _deletion(conn: "Connection", change: Change) -> list[Affected]:
    """REQ-1918: whatever refers to an object blocks its deletion. The judgement of every kind
    whose only judged save is its deletion."""
    if not change.deletes or change.drops_columns:
        raise NotImplementedError(f"no judgement of this change of a {change.ref.kind}")
    return [Affected(d, Outcome.BLOCKS) for d in await guard(conn, change.ref)]


async def _table(conn: "Connection", change: Change) -> list[Affected]:
    """A table or view. Its deletion is judged as every kind's. A column taken out of it leaves a
    relationship keyed on the column standing, served no longer and flagged for review (REQ-020);
    anything whose text names the column -- a view, a metric, a row filter (REQ-1918) -- would
    fail or answer wrongly, and blocks it."""
    if change.deletes:
        return await _deletion(conn, change)
    return [
        Affected(
            d,
            Outcome.NEEDS_REVIEW if d.ref.kind == "relationship" else Outcome.BLOCKS,
            column,
        )
        for column in change.drops_columns
        for d in await column_dependents(conn, int(change.ref.id), column)
    ]


async def _columnless(conn: "Connection", change: Change) -> list[Affected]:
    """An object with no columns to drop, whose save is judged too. Its deletion is judged as
    every kind's. Any other save takes nothing out of it that another object refers to, so none is
    affected: a glossary term kept in service, clearing the deprecation the model set when it lost
    its last column (REQ-2147); an agent, which is referred to by its name alone (REQ-2465); a role,
    referred to by its id alone, whose default lists change (REQ-2219); a data product, whose
    questions no other object refers to (REQ-2180)."""
    if change.deletes:
        return await _deletion(conn, change)
    if change.drops_columns:
        raise NotImplementedError(f"no judgement of this change of a {change.ref.kind}")
    return []


JUDGEMENTS: dict[str, Judgement] = {
    "calendar": _deletion,
    "channel": _deletion,  # REQ-2411: its members, invitations and posts go with it
    "command": _deletion,
    "creation_request": _deletion,  # REQ-2340: the requests held on it go with it
    "data_product": _columnless,  # REQ-2180: its questions change with nothing taken out
    "domain": _deletion,
    "glossary_term": _columnless,  # REQ-2147: kept in service with nothing taken out
    "metric": _deletion,
    "property_graph": _deletion,  # REQ-2515
    "agent": _columnless,  # REQ-2465
    "reference_collection": _deletion,  # REQ-2389: its documents go with it
    "region": _deletion,
    "relationship": _deletion,
    "role": _columnless,  # REQ-2219: its default lists change with nothing taken out
    "source": _deletion,
    "store": _deletion,
    "table": _table,
    "tag": _deletion,
    "webhook": _deletion,
}


async def assess(conn: "Connection", change: Change) -> Assessment:
    """The gate's answer to ``change``. ``LookupError`` for a kind that has no judgement."""
    judgement = JUDGEMENTS.get(change.ref.kind)
    if judgement is None:
        raise LookupError(f"object kind {change.ref.kind!r} has no judgement of its changes")
    return Assessment(change, tuple(await judgement(conn, change)))


async def admit_delete(
    conn: "Connection", ref: ObjectRef, refused: Callable[[list[Dependent]], Exception]
) -> None:
    """Pass the deletion of ``ref`` through the gate, or raise what ``refused`` makes of the
    objects that block it: each kind refuses in its own words."""
    assessment = await assess(conn, Change(ref, deletes=True))
    if not assessment.passes(None):
        raise refused([a.dependent for a in assessment.affected])


async def settle(conn: "Connection", assessment: Assessment) -> None:
    """Mark what a confirmed save affects, in the save's own transaction."""
    from provisa.core.repositories import relationship as rel_repo  # noqa: PLC0415 — it deletes
    # through this module

    flagged = [a.dependent for a in assessment.affected if a.outcome is Outcome.NEEDS_REVIEW]
    unmarked = {d.ref.kind for d in flagged} - {"relationship"}
    if unmarked:
        raise NotImplementedError(f"no review flag is kept on: {sorted(unmarked)}")
    if flagged:
        await rel_repo.flag_stale(conn, sorted({str(d.ref.id) for d in flagged}))
