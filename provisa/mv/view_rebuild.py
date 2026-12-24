# Copyright (c) 2026 Kenneth Stott
# Canary: dabe8241-b039-4dbb-b643-9ddae170c3da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view read from its stored rows alone, defined otherwise than when they were built.

A view applying a column transform (REQ-2131) or calling a code command (REQ-2249), and a
bitemporal one (REQ-1162), is answered from its stored rows whatever their age. Once it, or any
view or Class it reads, is redefined, those rows are the old definition's and its readers' rules
are judged on the new one. So a read of it is refused by name (:class:`ViewBeingRebuilt`) until a
build of the definition of now has finished, and that build starts at once
(:func:`rebuild_redefined`). One merely due a refresh is answered as ever.

What stored rows are of is known from the build that ended in this process, else from the region's
record (``mv_build_state``), which another worker, or this one before it restarted, wrote
(:func:`settle`). Rows nothing says the definition of -- a table left by a deleted view of the same
name -- are nobody's, and the read is refused."""

# Requirements: REQ-2131, REQ-2249, REQ-1162, REQ-1922

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from sqlglot import exp

    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.database import Database
    from provisa.mv.models import Definition, MVDefinition
    from provisa.mv.registry import MVRegistry


class ViewBeingRebuilt(ReadRefused):
    """A view read from its stored rows alone, whose rows are not of the view as it is defined."""

    code = "data.view_being_rebuilt"

    def __init__(self, view: str) -> None:
        super().__init__(
            f"the view {view!r} is being rebuilt: it, or a view it reads, was defined otherwise "
            "since its rows were built; it can be read once that rebuild has finished"
        )
        self.params = {"view": view}


def _store_alone(mv: "MVDefinition", state: Any) -> bool:
    """Whether the view ``mv`` builds is read from its stored rows alone. A domain's library table
    (REQ-2282) is not judged: its definition is Provisa's, and it is kept a document at a time."""
    from provisa.mv.view_read import (  # noqa: PLC0415
        _bitemporal_reads,
        _owned_reads,
        _stored_reads,
    )

    if mv.view in _bitemporal_reads(state):
        return True
    return mv.view in _stored_reads(state) and mv.view not in _owned_reads(state)


def in_doubt(mv: "MVDefinition", state: Any) -> bool:
    """Whether a build reading ``mv``'s stored rows now may read another definition's."""
    return not mv.holds_its_own if _store_alone(mv, state) else mv.built_for_another


def _awaiting(state: Any) -> list["MVDefinition"]:
    """The views read from their stored rows alone whose rows are not known to be their own."""
    from provisa.mv.view_read import _bitemporal_reads, _stored_reads  # noqa: PLC0415

    if not (_stored_reads(state) or _bitemporal_reads(state)):
        return []
    return [mv for mv in state.mv_registry.unsettled() if _store_alone(mv, state)]


# --- what the stored rows are of ------------------------------------------------------------------


async def settle(state: Any, mvs: Iterable["MVDefinition"]) -> list["MVDefinition"]:
    """Those of ``mvs`` whose stored rows are not of the view as it is defined now, by the record of
    the region that builds each; the others are marked as holding their own."""
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415

    by_region: dict[str | None, list["MVDefinition"]] = {}
    for mv in mvs:
        by_region.setdefault(None if builds_here(mv.region) else mv.region, []).append(mv)
    left: list["MVDefinition"] = []
    for region, of_region in by_region.items():
        if region is None:
            left += await _settle_by(state, state.tenant_db, of_region, ours=True)
        else:
            left += await _settle_elsewhere(state, region, of_region)
    return left


async def _settle_elsewhere(
    state: Any, region: str, mvs: list["MVDefinition"]
) -> list["MVDefinition"]:
    from sqlalchemy.exc import SQLAlchemyError  # noqa: PLC0415

    from provisa.compiler.view_expand import view_table  # noqa: PLC0415
    from provisa.core.region_stores import HomeRegionUnavailable  # noqa: PLC0415

    store = state.foreign_regions[region].state_db  # bound with the org
    try:
        return await _settle_by(state, store, mvs, ours=False)
    except (SQLAlchemyError, OSError) as exc:
        assert mvs[0].view is not None  # only a view's build is settled
        raise HomeRegionUnavailable(
            view_table(mvs[0].view), region, "cannot be reached", kept_as="copy"
        ) from exc


async def _settle_by(
    state: Any, store: "Database", mvs: list["MVDefinition"], *, ours: bool
) -> list["MVDefinition"]:
    from provisa.mv.coordination import record_copied_definition, recorded_builds  # noqa: PLC0415

    versions = await recorded_builds(store, [mv.id for mv in mvs])
    left: list["MVDefinition"] = []
    for mv in mvs:
        now = mv.definition
        if mv.id in versions and versions[mv.id] is None:
            # Copied in with their record: of the definition the first model here gives the view,
            # which a carried view's registration took (app_rebuild._restate_definitions); a later
            # model may define it otherwise.
            first = now if mv.built is None else mv.built
            if ours:
                await record_copied_definition(store, mv.id, first.version)
            versions[mv.id] = first.version
        if versions.get(mv.id) != now.version:
            if mv.id in versions:
                mv.recorded, mv.built = versions[mv.id], None
            left.append(mv)
            continue
        replaced = mv.built_for_another
        mv.built = mv.settled = now
        if replaced:
            await _reload_hot(state, mv)
    return left


async def holds_another(
    state: Any, store: "Database", mv: "MVDefinition", now: "Definition"
) -> bool:
    """Whether the rows stored of ``mv`` are known to be of another definition than ``now``: as the
    build that ended in this process left them, else as its region's record (``store``: the
    region's state store) says. A save registers the view anew, and a process just started built
    nothing: what neither knows is asked of the record (:func:`settle`), never taken for ``now``."""
    if mv.built is None and mv.recorded is None:
        await _settle_by(state, store, [mv], ours=True)
    return mv.holds_another(now)


def left_unfinished(registry: "MVRegistry", mv_id: str, version: str) -> None:
    """The build of ``version`` of the view ``mv_id`` wrote its stored rows and failed: they are
    no definition's, as the region's record says (``coordination.unfinished_build``), and are
    taken for the view's here no more than there."""
    from provisa.mv.coordination import unfinished_build  # noqa: PLC0415

    mv = registry.get(mv_id)
    if mv is not None:
        mv.built = mv.settled = None
        mv.recorded = unfinished_build(version)


async def _reload_hot(state: Any, mv: "MVDefinition") -> None:
    """Rows of the view held hot (REQ-230) are those its store held before."""
    hot = getattr(state, "hot_manager", None)
    if hot is not None and mv.table_id is not None:
        await hot.refresh_after_write(state.federation_engine, mv.table_id)


async def settle_recorded(state: Any) -> None:
    """Settle every view built here by the region's record, as a model build gives its views their
    definitions: a process just started built none of them."""
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415

    unsettled = [mv for mv in state.mv_registry.unsettled() if builds_here(mv.region)]
    if unsettled:
        await settle(state, unsettled)


# --- the read -------------------------------------------------------------------------------------


async def refuse_redefined(
    state: Any, governed: "exp.Expr", gov: "GovernanceContext", *, building: str | None
) -> None:
    """Refuse the statement ``governed`` when it reads the stored rows of a view being rebuilt
    (:class:`ViewBeingRebuilt`). A view's own build (``building``) is not refused: rows built over
    another definition's are marked as such (``view_read.definition_read``)."""
    waiting = _awaiting(state)
    if not waiting:
        return
    from provisa.compiler.view_expand import read_views, view_table  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    by_view = {mv.view: mv for mv in waiting if mv.view is not None}
    keys = dict.fromkeys(by_view, "")
    read = read_views(governed, keys, names=view_names(keys, gov.table_map))
    if not read:
        return
    left = await settle(state, [by_view[view] for view in sorted(read)])
    if left and building is None:
        assert left[0].view is not None
        raise ViewBeingRebuilt(view_table(left[0].view))


# --- the rebuild ----------------------------------------------------------------------------------

#: The rebuilds under way in this process, by registry and view: a second caller waits for the first.
_RUNNING: dict[tuple[int, str], "concurrent.futures.Future[None]"] = {}
_RUNNING_LOCK = threading.Lock()


async def rebuild(state: Any, mv_id: str) -> None:
    """Build the view ``mv_id`` now, and again while it is redefined under the build. Where one is
    under way in this process, that one is waited for, and is enough when it left the view's rows
    its own. A build that fails is recorded on the view (``refresh.refresh_mv``)."""
    key = (id(state.mv_registry), mv_id)
    while True:
        with _RUNNING_LOCK:
            running = _RUNNING.get(key)
            if running is None:
                mine = _RUNNING[key] = concurrent.futures.Future()
                break
        # Shielded: cancelling a wrapped future cancels the one it wraps, the running rebuild's own.
        await asyncio.shield(asyncio.wrap_future(running))
        mv = state.mv_registry.get(mv_id)
        if mv is None or mv.holds_its_own:
            return
    try:
        await _build_until_current(state, mv_id)
    finally:
        with _RUNNING_LOCK:
            del _RUNNING[key]
        mine.set_result(None)


#: The failure of a build whose result was discarded: its lease ran out before it ended.
_CLAIM_LOST = "its build outlived its claim on the view, so its result was discarded"
#: The failure of a rebuild that could not claim the view though no other refresh held it.
_CLAIM_NOT_WON = "its build could not claim the view, though no other refresh of it holds the claim"


async def _build_until_current(state: Any, mv_id: str) -> None:
    """Build the view ``mv_id`` until its rows are its own, or its build failed, which is recorded
    on it, or it was built over a view still being rebuilt. A refresh of it that holds the fleet's
    claim (REQ-879: another worker's, or that of a process that crashed, until its lease runs out)
    is waited for: its rows are taken when they are the view's own, else the view is built."""
    from provisa.mv.coordination import (  # noqa: PLC0415
        INSTANCE_WRITER,
        claim_holder,
        wait_for_claim,
    )
    from provisa.mv.models import MVStatus  # noqa: PLC0415
    from provisa.mv.refresh import refresh_mv  # noqa: PLC0415
    from provisa.mv.view_read import definition_read  # noqa: PLC0415

    ledger = state.tenant_db
    refused = False  # the claim was not won, though no refresh held it by the time it was asked
    while (mv := state.mv_registry.get(mv_id)) is not None:
        tried, replaced, refreshed_at = mv.definition, mv.built_for_another, mv.last_refresh_at
        mv.last_error = None  # answered by the refresh below, whose own outcome is read next
        await refresh_mv(
            state.federation_engine,
            mv,
            state.mv_registry,
            store=state.model_db,
            ledger=ledger,
        )
        if mv.holds_its_own:
            if replaced:
                await _reload_hot(state, mv)
            return
        now = state.mv_registry.get(mv_id)
        if now is None:
            return
        if now.definition != tried:
            continue
        if now.last_error is not None:
            return
        if now.last_refresh_at != refreshed_at:
            # Built, over stored rows of another definition. Where those have been replaced since,
            # what it would read now is its own.
            if definition_read(now, state) != tried:
                return
            continue
        # Nothing was built: the claim was not won, or its lease ran out before the build ended.
        holder = await claim_holder(ledger, mv_id)
        discarded = now.status == MVStatus.REFRESHING and holder != INSTANCE_WRITER
        if holder is not None:
            await wait_for_claim(ledger, mv_id)
            refused = False
        if await _take_recorded(state, now):
            return
        if discarded:  # built again, it would outlive the next claim too
            state.mv_registry.mark_refresh_failed(mv_id, _CLAIM_LOST)
            return
        if holder is None:
            if refused:
                state.mv_registry.mark_refresh_failed(mv_id, _CLAIM_NOT_WON)
                return
            refused = True  # its holder may have ended between the claim and the question


async def _take_recorded(state: Any, mv: "MVDefinition") -> bool:
    """Whether the region's record holds a finished build of ``mv`` as it is defined now, which
    another refresh ran: it is then registered as built."""
    from provisa.mv.coordination import fresh_builds  # noqa: PLC0415

    build = (await fresh_builds(state.tenant_db, [mv.id])).get(mv.id)
    if build is None or build["materialized_definition_version"] != mv.definition.version:
        return False
    if await _settle_by(state, state.tenant_db, [mv], ours=True):
        return False  # defined otherwise, or built again, since
    state.mv_registry.restore(mv.id, build)
    return True


async def rebuild_redefined(state: Any) -> list[str]:
    """Start the rebuild of each view read from its stored rows alone whose rows are of another
    definition, on a background worker: those a view reads before it. The ids of those started.
    A view never built is built as ever, by its save or the event loop."""
    from provisa.core.connection_loop import spawn_background  # noqa: PLC0415
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415

    here = [mv for mv in _awaiting(state) if mv.enabled and builds_here(mv.region)]
    if not here:
        return []
    due = [mv for mv in await settle(state, here) if mv.built_for_another]
    if not due:
        return []
    ids = [mv.id for mv in _inputs_first(due, state)]

    async def in_turn() -> None:
        for mv_id in ids:
            await rebuild(state, mv_id)

    spawn_background(in_turn(), name=f"redefined: build of {', '.join(ids)}")
    return ids


def _inputs_first(mvs: Collection["MVDefinition"], state: Any) -> list["MVDefinition"]:
    """``mvs``, each after those of them it reads: a view reads more views than any it reads."""
    from provisa.mv.view_read import views_below  # noqa: PLC0415

    below = views_below(mvs, state)
    return sorted(mvs, key=lambda mv: (len(below[mv.view]) if mv.view else 0, mv.id))
