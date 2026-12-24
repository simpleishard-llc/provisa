# Copyright (c) 2026 Kenneth Stott
# Canary: 5b9e3d17-2c4a-4f6e-8a1d-9e7c0b3f2a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""APScheduler executor that runs every job on a background worker thread (REQ-1882).

The stock ``AsyncIOExecutor`` runs coroutine jobs as tasks on the scheduler's event loop — the
process (front) loop. Scheduled jobs (MV refresh ticks, poll jobs, reapers, OTEL compaction, egress
drains) read and write the control plane and the engine, which block their calling thread, so on
that loop every job would stall every request's I/O. This executor hands each job to the
background worker pool, where it runs on the worker's own connection loop. The scheduler's own
wakeup timer stays on the process loop: it only computes due times and submits, never blocks.
"""

# Requirements: REQ-1882, REQ-1900

from __future__ import annotations

import sys
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING, Any

from apscheduler.executors.base import (
    BaseExecutor,
    MaxInstancesReachedError,
    run_coroutine_job,
    run_job,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.util import iscoroutinefunction_partial

from provisa.core.connection_loop import spawn_background


if TYPE_CHECKING:
    from provisa.scheduler.holder import Holders

# Jobs that are this PROCESS's own work and so run in every worker (REQ-1900). Every other job is
# the deployment's and runs only in the worker that holds the scheduler lock.
#   egress_drain — drains THIS process's in-memory egress counters into the meter.
#   engine_watch — replaces THIS process's engine connection when it is dead.
#   replica:builds — THIS process's replica build pass (REQ-1915): every node that does
#                    background work builds, so capacity grows with nodes. One job per org
#                    (``replica:builds:org_<id>``); the per-node, per-engine and per-replica locks
#                    are what keep builds single, not the scheduler's holder.
#   source_indexes — reads the indexes THIS process states its nested reads by (REQ-2404).
#   column_drift — finds the columns whose type at their source changed: THIS process refuses the
#                  reads of what it found (REQ-2320).
#   live_<query> — a live poll (REQ-286): it feeds THIS process's SSE subscribers, held on this
#                  worker's connections. One job per org and governance key. A live Kafka
#                  output's poll (``livekafka_<query>``) is the deployment's: it publishes once,
#                  from the holder.
PER_WORKER_JOB_IDS = frozenset(
    {"egress_drain", "engine_watch", "replica:builds", "source_indexes", "column_drift"}
)
LIVE_POLL_PREFIX = "live_"

# Jobs that build into, or serve from, the stores of the node's region (REQ-1922): the event loop's
# view builds and source polls, and the row caches' refresh and reap. Every region runs its own, so
# their holder is the region's (``Holders.region``); every other job's is the deployment's.
REGION_JOB_PREFIXES = ("events:", "poll:", "row_materialize:")


#: REQ-2054 (TRIGGER LOAD): when the firing a job runs for was due -- the latest of its run times
#: -- bound for the job's run, so a trigger's run records how long it waited to start.
_due_at: ContextVar[datetime | None] = ContextVar("provisa_job_due_at", default=None)

#: The name prefix of a scheduled trigger's job (``jobs._add_trigger_jobs``).
TRIGGER_JOB_PREFIX = "trigger:"


def due_at() -> datetime:
    """When the firing the running job serves was due. Bound by the executor for every job it
    runs; asked outside one is a defect."""
    due = _due_at.get()
    if due is None:
        raise RuntimeError("due_at() asked outside a job the scheduler's executor runs")
    return due


def runs_in_every_worker(job_id: str) -> bool:
    """Whether the job ``job_id`` runs in every worker, not only the scheduler's holder. An
    org's copy of a job carries an ``:org_<id>`` suffix."""
    name = job_id.partition(":org_")[0]
    return name in PER_WORKER_JOB_IDS or name.startswith(LIVE_POLL_PREFIX)


def runs_in_each_region(job_id: str) -> bool:
    """Whether the job ``job_id`` is its region's work, run by each region's holder."""
    return job_id.startswith(REGION_JOB_PREFIXES)


def _waits_for_its_stores(job_id: str) -> bool:
    """REQ-2049: a demo template's job, while the node has not started its demo's stores yet: it
    would read databases that are not there, so it fires again once they are up."""
    from provisa.core.demo_bundles import stores_down

    _name, sep, org = job_id.partition(":org_")
    return bool(sep) and stores_down(org.partition(":env_")[0])


class BackgroundJobExecutor(BaseExecutor):
    """Run each APScheduler job on a background worker's connection loop.

    With ``holders`` (the server's own scheduler), a deployment job runs only in the worker that
    holds the deployment's lock, and a region job only in the one that holds its region's — see
    ``provisa.scheduler.holder``. Without them, every job runs:
    a scheduler whose jobs all belong to this process (the live-query engine's polls feed
    subscribers connected to THIS process)."""

    def __init__(self, holders: "Holders | None" = None) -> None:
        super().__init__()
        self._holders = holders

    def _holder_of(self, job_id: str) -> Any:
        """The lock that decides which worker runs ``job_id``; None when every worker runs it."""
        holders = self._holders
        if holders is None or runs_in_every_worker(job_id):
            return None
        return holders.region if runs_in_each_region(job_id) else holders.deployment

    def submit_job(self, job: Any, run_times: list[Any]) -> None:
        """REQ-2054 (TRIGGER LOAD): a trigger never runs on top of itself. A firing while its last
        run is still going is refused by the instance limit (one, APScheduler's default) and the
        skip is recorded, by the worker that runs the trigger's jobs."""
        try:
            super().submit_job(job, run_times)
        except MaxInstancesReachedError:
            if job.name.startswith(TRIGGER_JOB_PREFIX):
                spawn_background(
                    self._record_skip(job, run_times[-1]), name=f"trigger-skipped:{job.id}"
                )
            raise

    async def _record_skip(self, job: Any, due: datetime) -> None:
        from provisa.scheduler.trigger_runs import record_skipped

        holder = self._holder_of(job.id)
        if holder is not None and not holder.holds():
            return  # another worker runs this trigger, and records its skips
        trigger, org_id = job.args
        await record_skipped(trigger, org_id, due_at=due)

    def _do_submit_job(self, job: Any, run_times: list[Any]) -> None:
        logger_name = self._logger.name

        async def _run() -> None:
            from provisa.core.request_context import current_env, current_org

            # REQ-1266: a job serves the org IT binds, never whichever org last re-armed the
            # scheduler's wakeup (add_job from inside a request copies that request's context into
            # the chain). Each firing starts with no org bound; a job that needs one binds it.
            current_org.set(None)  # this task's own context: nothing to reset
            current_env.set(None)
            _due_at.set(run_times[-1])
            # Asked here, on the background worker: the question is a control-plane statement,
            # and the process loop that submitted this job must not wait on one.
            holder = self._holder_of(job.id)
            if holder is not None and not holder.holds():
                # Another worker holds the lock and runs this firing. Reported as a run with no
                # events so the scheduler releases the job's instance slot.
                self._run_job_success(job.id, [])
                return
            if _waits_for_its_stores(job.id):
                self._run_job_success(job.id, [])
                return
            try:
                if iscoroutinefunction_partial(job.func):
                    events = await run_coroutine_job(
                        job, job._jobstore_alias, run_times, logger_name
                    )
                else:
                    events = run_job(job, job._jobstore_alias, run_times, logger_name)
            except BaseException:
                self._run_job_error(job.id, *sys.exc_info()[1:])
                return
            self._run_job_success(job.id, events)

        # Submitted from the scheduler's detached wakeup chain (new_scheduler): no request trace, and
        # _run unbinds the org -- each job binds its own.
        spawn_background(_run(), name=f"scheduled:{job.id}")


def background_scheduler(holders: "Holders | None" = None) -> AsyncIOScheduler:
    """An ``AsyncIOScheduler`` whose jobs run on background worker threads."""
    return AsyncIOScheduler(executors={"default": BackgroundJobExecutor(holders)})
