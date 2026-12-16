# Copyright (c) 2026 Kenneth Stott
# Canary: fa31383e-114a-4327-8a2e-018799dd9568
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Materialized view registry — tracks MV definitions and status (REQ-081)."""

# Requirements: REQ-133, REQ-135, REQ-158, REQ-159, REQ-160, REQ-199, REQ-234, REQ-235

from __future__ import annotations

import logging
import time

from provisa.core import model_epochs
from provisa.mv.models import (
    Definition,
    MVDefinition,
    MVStatus,
    definitions_generation,
    next_generation,
)

log = logging.getLogger(__name__)


class MVRegistry:  # REQ-133, REQ-135, REQ-158, REQ-159, REQ-160
    """In-memory registry of materialized view definitions.

    Loaded from config at startup. Status updates are tracked here
    and optionally persisted to PG.

    When tenant_id is set, MV IDs are namespaced as "{tenant_id}:{mv.id}"
    so per-tenant registries can coexist without key collisions.
    Single-tenant mode (tenant_id=None) is unchanged.
    """

    def __init__(self, tenant_id: str | None = None) -> None:
        # Read by every request (the rewriter's get_fresh) while a schema build on another thread
        # registers and unregisters views: every walk is over _snapshot(), never the dict itself.
        self._mvs: dict[str, MVDefinition] = {}
        self._tenant_id = tenant_id
        # REQ-2006: builds carried in with their rows, by view id, until the view is registered.
        self._carried: dict[str, dict] = {}
        self._membership = next_generation()
        self._unsettled: tuple[tuple[int, int], tuple[MVDefinition, ...]] | None = None

    @property
    def generation(self) -> tuple[int, int]:  # REQ-2403
        """What a conclusion drawn from this registry's views is kept under: it moves after a view
        is registered or unregistered and after any field of a view is set, by whoever sets it (a
        refresh sets a view's status on the view itself). Taken BEFORE the views are read, an equal
        generation later says they hold what was read. The clock is not in it: a view past its TTL
        leaves :meth:`get_fresh` with no change to the view."""
        return self._membership, definitions_generation()

    def _snapshot(self) -> list[MVDefinition]:
        """The views registered now, as one list: ``list()`` copies the dict's values in one step
        (under the GIL), so a build changing the registry meanwhile cannot fail the walk."""
        return list(self._mvs.values())

    def _key(self, mv_id: str) -> str:
        if self._tenant_id is not None:
            return f"{self._tenant_id}:{mv_id}"
        return mv_id

    def carry(self, builds: list[dict]) -> None:  # REQ-2006
        """Builds carried in with their stored rows before any view is registered (a demo
        sandbox's, from its template: demo_replicas.copy_built_views_to_sandbox). A view later
        registered under one's id is registered fresh, with its rows, in the same step: no reader
        ever sees it stale and expands its SQL against its sources. Fresh as of the registration:
        the rows are those the template's inputs gave, which are refreshed only on a signal."""
        self._carried.update({build["mv_id"]: build for build in builds})

    def require_carried_registered(self) -> None:  # REQ-2006
        """Refuse by name each carried build no view was registered for: its record would describe
        a build nothing reads."""
        if self._carried:
            raise RuntimeError(
                f"views {', '.join(sorted(self._carried))} were carried and their runtime "
                "registers none"
            )

    def register(self, mv: MVDefinition) -> None:  # REQ-543
        build = self._carried.pop(mv.id, None)
        if build is not None:
            mv.status = MVStatus.FRESH
            mv.last_refresh_at = time.time()
            mv.built_at = build["built_at"].timestamp()
            mv.row_count = build["row_count"]
            mv.last_error = None
        self._mvs[self._key(mv.id)] = mv
        self._moved()

    def restore(self, mv_id: str, build: dict) -> None:  # REQ-2282
        """A registered view whose rows are stored and whose record says they are current, built
        before this runtime was: fresh as of ``build``, its ``mv_build_state`` row."""
        mv = self._mvs[self._key(mv_id)]
        mv.status = MVStatus.FRESH
        mv.last_refresh_at = build["last_refresh_at"].timestamp()
        mv.built_at = build["built_at"].timestamp()
        mv.row_count = build["row_count"]
        mv.last_error = None

    def unregister(self, mv_id: str) -> None:  # REQ-234
        self._mvs.pop(self._key(mv_id), None)
        self._moved()

    def _moved(self) -> None:
        self._membership = next_generation()
        model_epochs.moved()  # REQ-2404

    def get(self, mv_id: str) -> MVDefinition | None:  # REQ-543
        return self._mvs.get(self._key(mv_id))

    @property
    def empty(self) -> bool:  # REQ-2403
        """Whether no view is registered: no statement is answered from one."""
        return not self._mvs

    def unsettled(self) -> tuple[MVDefinition, ...]:
        """The builds of views whose stored rows are not known to be of the view as it is defined
        now (``MVDefinition.holds_its_own``). Found once per :attr:`generation`: every read of a
        model with a view read from its store alone asks."""
        generation = self.generation  # before the views are read, as it is to be taken
        held = self._unsettled
        if held is not None and held[0] == generation:
            return held[1]
        found = tuple(mv for mv in self._snapshot() if mv.view is not None and not mv.holds_its_own)
        self._unsettled = (generation, found)
        return found

    def get_fresh(self) -> list[MVDefinition]:  # REQ-199
        """Return enabled MVs that are fresh and within their TTL (for the rewriter).

        REQ-199: an MV whose TTL has elapsed is excluded here, so the query falls back to
        the live source instead of being rewritten onto stale data.
        """
        now = time.time()
        return [mv for mv in self._snapshot() if mv.enabled and mv.is_fresh_at(now)]

    def get_enabled(self) -> list[MVDefinition]:  # REQ-543
        """Return all enabled MVs (for refresh scheduler)."""
        return [mv for mv in self._snapshot() if mv.enabled]

    def get_due_for_refresh(self) -> list[MVDefinition]:  # REQ-135, REQ-160
        """Return enabled MVs that are due for refresh."""
        now = time.time()
        result = []
        for mv in self._snapshot():
            if not mv.enabled or mv.status == MVStatus.REFRESHING:
                continue
            if mv.last_refresh_at is None:
                result.append(mv)
            elif mv.freshness_mode == "probe":  # REQ-881: probe every loop, ignore TTL
                result.append(mv)
            elif (now - mv.last_refresh_at) >= mv.refresh_interval:
                result.append(mv)
        return result

    def mark_stale(self, table_name: str) -> list[str]:  # REQ-543
        """Mark all MVs referencing a table as stale. Returns list of affected MV IDs."""
        affected = []
        for mv in self._snapshot():
            reads = table_name in mv.source_tables or table_name in mv.read_tables
            if reads and mv.status != MVStatus.DISABLED:
                mv.status = MVStatus.STALE
                affected.append(mv.id)
        return affected

    def mark_refreshing(self, mv_id: str) -> None:  # REQ-543
        mv = self._mvs.get(self._key(mv_id))
        if mv:
            mv.status = MVStatus.REFRESHING

    def mark_refreshed(
        self, mv_id: str, row_count: int | None, built: Definition
    ) -> bool:  # REQ-543
        """Fresh as of now, holding ``row_count`` rows -- None when the refresh that made it current
        does not know its whole count (a delta applied, a bitemporal version sealed) -- built from
        ``built``, the definition the refresh started with. Stale when the view is defined
        otherwise by now: its rows answer it once it is built again. Whether it is fresh."""
        mv = self._mvs.get(self._key(mv_id))
        if mv is None:
            return False
        mv.row_count = row_count
        mv.built_at = time.time()
        return self._mark_built(mv, built)

    @staticmethod
    def _mark_built(mv: MVDefinition, built: Definition) -> bool:
        mv.built = built
        mv.settled = built
        mv.last_refresh_at = time.time()
        mv.last_error = None
        mv.status = MVStatus.FRESH
        # Compared after it is marked: a model build on another thread states the definition and
        # then reads the status (app_rebuild), so one of the two sees the change.
        if mv.built_for_another:
            mv.status = MVStatus.STALE
            return False
        return True

    def mark_refresh_failed(self, mv_id: str, error: str) -> None:  # REQ-543
        mv = self._mvs.get(self._key(mv_id))
        if mv:
            mv.status = MVStatus.STALE
            mv.last_error = error

    def mark_unchanged(self, mv_id: str, built: Definition) -> None:  # REQ-881
        """Probe found sources unchanged: reset the TTL and stay FRESH without rebuilding.
        ``built``: the definition its rows are of, as :meth:`mark_refreshed` is given it.

        Keeps the existing materialized rows/row_count and last_input_token; only the refresh
        clock advances so the next probe waits a full interval (ttl_probe) or continues (probe).
        """
        mv = self._mvs.get(self._key(mv_id))
        if mv:
            if mv.built_at is None:
                mv.built_at = time.time()  # its first build here, which had nothing to write
            self._mark_built(mv, built)

    def all(self) -> list[MVDefinition]:  # REQ-543
        return self._snapshot()
