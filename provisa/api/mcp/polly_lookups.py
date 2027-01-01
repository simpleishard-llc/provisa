# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f0c7e-3d92-4a68-9c45-e07a61d2f8b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tools one reply of Polly's model asks for, run (REQ-2470, part 1): those that only read run
at the same time, up to :data:`AT_ONCE`; any other runs alone, in its order. The results go back in
the order asked, and the browser is told as each tool starts and ends.

``ONLY_READS`` states once, for every tool she has, which these are; ``check`` refuses a build in
which a tool has no entry.

Lookups that run together each have a thread and connection loop of their own (REQ-1882,
``run_on_own_thread``): a statement blocks the thread that runs it, so sibling tasks on the
request's loop would run one after another. Each acts in a copy of the request's context -- its
org, environment and identity -- and takes its own connections from the shared pools. It is held to
the MCP request timeout, as the same tool is when an MCP client calls it (REQ-1905); that deadline
is also what ends its statement when the answer is stopped.
"""

# Requirements: REQ-2470, REQ-1882, REQ-1905

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from itertools import groupby
from typing import Any, NamedTuple

from provisa.agents import chat_page
from provisa.core import request_deadline
from provisa.core.connection_loop import run_on_own_thread
from provisa.core.limits import request_timeout_for, request_timeout_setting

#: How many lookups of one reply run at the same time: under the control-plane pool's five
#: connections, so one turn never takes them all.
AT_ONCE = 4

#: Every tool Polly can be given, and whether it only reads.
ONLY_READS: dict[str, bool] = {
    # The catalog, the docs and the files attached.
    "describe_role": True,
    "list_schemas": True,
    "list_tables": True,
    "describe_table": True,
    "list_commands": True,
    "graphql_field_names": True,
    "cypher_field_names": True,
    "search_catalog": True,
    "search_text": True,
    "search_reference_library": True,
    "search_docs": True,
    "read_doc": True,
    "read_attachment": True,
    "source_types": True,
    "search_govdata_subjects": True,
    "search_kaggle_datasets": True,
    "list_native_tables": True,
    "describe_native_table": True,
    # Queries: a statement that changes something is refused before it runs (statement_changes).
    "generate_explore_queries": True,
    "run_sql": True,
    "explain_sql": True,
    "offer_download": True,
    # A command may change the person's own graph session with no confirmation (caller_scoped).
    "call_command": False,
    # Runs in the person's one graph session, where a statement may call such a command, and which
    # is begun anew when their rights changed: two beginning it at once would lock each other out.
    "render_graph": False,
    # The admin API.
    "admin_schema": True,
    "admin_query": True,
    "admin_rest_routes": True,
    "admin_mutation": False,
    "admin_request": False,
    "discover_relationships": False,  # stores the run and its proposals
    "refresh_mv": False,
    "upload_code": False,
    "request_improvement": False,
    # An agent's own (agents.chat_page).
    **chat_page.ONLY_READS,
    # The person's screen, and what is put to them.
    "read_screen": True,
    "navigate": False,
    "present_choice": False,
    "show_plan": False,
    "run_helpers": False,  # its helpers only read, and run beside each other, not beside others
    # The open web, read by the model's vendor.
    "web_search": True,
    "web_fetch": True,
    # Glossary.
    "list_glossary_terms": True,
    "list_glossary_findings": True,
    "create_glossary_term": False,
    "update_glossary_term": False,
    "approve_glossary_term": False,
    "deprecate_glossary_term": False,
    "retire_glossary_term": False,
    "restore_glossary_term": False,
    "delete_glossary_term": False,
    "add_glossary_term_edge": False,
    "remove_glossary_term_edge": False,
    "ground_glossary_term_to_table": False,
    "unground_glossary_term_from_table": False,
    "tag_glossary_term": False,
    "untag_glossary_term": False,
    # Data products and metrics.
    "list_data_products": True,
    "list_data_product_findings": True,
    "create_data_product": False,
    "set_data_product_members": False,
    "delete_data_product": False,
    "publish_data_product": False,
    "deprecate_data_product": False,
    "retire_data_product": False,
    "restore_data_product": False,
    "upsert_metric": False,
    "delete_metric": False,
    # Tags.
    "assign_tag": False,
    "unassign_tag": False,
    "cite_tag_assignment": False,
    "uncite_tag_assignment": False,
    "cite_tag_definition": False,
    "uncite_tag_definition": False,
    # Profiling, fakes, synthetic data and environments.
    "find_table_id": True,
    "list_profilers": True,
    "get_profile_run_as_declared": True,
    "list_profile_runs": True,
    "get_table_profile": True,
    "list_profile_constraints": True,
    "list_profile_checks": True,
    "list_fake_kinds": True,
    "list_classification_kinds": True,
    "get_table_fakes": True,
    "propose_fakes": True,  # saves nothing
    "list_synthetic_datasets": True,
    "list_synthetic_profile_runs": True,
    "get_synthetic_report": True,
    "get_environment_detail": True,
    "get_environment_synthetic_plan": True,
    "export_model_config": True,
    "set_table_profiler": False,
    "run_profiler": False,
    "run_table_profile": False,
    "declare_table_profile": False,
    "decide_profile_constraint": False,
    "forget_profile_constraint": False,
    "export_profile_constraint": False,
    "create_drift_check": False,
    "create_expectation_check": False,
    "create_classification_kind": False,
    "change_classification_kind": False,
    "delete_classification_kind": False,
    "set_column_fake": False,
    "define_synthetic_dataset": False,
    "generate_synthetic_dataset": False,
    "drop_synthetic_dataset": False,
    "set_environment_data": False,
    "set_source_binding": False,
    "recopy_environment_sources": False,
    "generate_environment_model": False,
    "reset_environment_mutations": False,
}


def check(tools: set[str]) -> None:
    """Refuse a build in which Polly's tools, with an agent's own, and ``ONLY_READS`` differ."""
    tools = tools | chat_page.ONLY_READS.keys()
    missing = sorted(tools - ONLY_READS.keys())
    if missing:
        raise RuntimeError(
            f"Polly's tools not said to only read or not (polly_lookups.ONLY_READS): {missing}"
        )
    stale = sorted(ONLY_READS.keys() - tools)
    if stale:
        raise RuntimeError(f"polly_lookups.ONLY_READS names tools Polly does not have: {stale}")


class Outcome(NamedTuple):
    """What one call came to: what the model is told, and what the browser alone is shown.
    ``rows`` is a row answer's count summary (row_count, total_rows, truncated), carried on the
    call's end so the chat panel can offer the next step for that result (REQ-2434); None for any
    other call."""

    content: str
    is_error: bool
    artifact: dict | None
    rows: dict | None = None


#: Runs one call within the block it is given, a failure told in its outcome.
Execute = Callable[[dict, contextlib.AbstractContextManager[Any]], Awaitable[Outcome]]


class OnOwnThread:
    """Work on a thread and connection loop of its own (REQ-1882), which :meth:`stop` ends."""

    def __init__(self, work: Callable[[], Coroutine[Any, Any, Any]], name: str) -> None:
        self._work = work
        self._lock = threading.Lock()
        self._stopped = False
        self._task: tuple[asyncio.AbstractEventLoop, asyncio.Task[Any]] | None = None
        self.ended = asyncio.wrap_future(run_on_own_thread(self._run, name=name))

    async def _run(self) -> Any:
        task = asyncio.current_task()
        assert task is not None  # run_on_own_thread runs it as its loop's task
        with self._lock:
            if self._stopped:
                raise asyncio.CancelledError
            self._task = asyncio.get_running_loop(), task
        try:
            return await self._work()
        finally:
            with self._lock:
                self._task = None

    def stop(self) -> bool:
        """End it: a wait of its own is cancelled. Whether it was at work."""
        self.ended.cancel()  # nobody reads its outcome
        with self._lock:
            self._stopped = True
            if self._task is None:  # not begun, or over
                return False
            loop, task = self._task
            loop.call_soon_threadsafe(task.cancel)
            return True


class _Lookup(OnOwnThread):
    """One lookup on a thread of its own."""

    def __init__(self, call: dict, execute: Execute) -> None:
        self._call = call
        self._execute = execute
        # REQ-2478: no later than the deadline it is made under -- an agent called by another
        # keeps what is left of the start's time.
        self._deadline = request_deadline.no_later(
            request_timeout_for("mcp"),
            transport="mcp",
            setting=request_timeout_setting("mcp"),
        )
        super().__init__(self._look, name="polly-lookup")

    async def _look(self) -> Outcome:
        try:
            return await self._execute(self._call, request_deadline.bound(self._deadline))
        finally:
            self._deadline.stop()

    def stop(self) -> bool:
        """End it: its statement is cancelled through its driver and it is refused another. The
        driver's cancel may be a call to its server, so it is made on a thread of its own and
        nobody waits for it."""
        at_work = super().stop()
        if at_work:
            threading.Thread(
                target=self._deadline.expire,
                args=("the answer was stopped",),
                name="polly-lookup-stop",
                daemon=True,
            ).start()
        else:
            self._deadline.stop()
        return at_work


def _started(call: dict) -> dict:
    return {"type": "tool_use", "id": call["id"], "name": call["name"], "input": call["input"]}


def _ended(call: dict, outcome: Outcome) -> list[dict]:
    """The browser's events of a call that ended: what it is shown, then the end itself."""
    end = {
        "type": "tool_result",
        "id": call["id"],
        "name": call["name"],
        "is_error": outcome.is_error,
    }
    if outcome.rows is not None:
        end.update(outcome.rows)
    return [end] if outcome.artifact is None else [outcome.artifact, end]


async def _together(
    calls: list[dict], execute: Execute, outcomes: dict[int, Outcome], at_once: int
) -> AsyncGenerator[dict]:
    """``calls``, lookups all, at the same time, each outcome kept by its place among them. Closing
    this, or cancelling who reads it, stops those still running and starts no other."""
    waiting = list(enumerate(calls))
    running: dict[asyncio.Future[Outcome], tuple[int, _Lookup]] = {}
    try:
        while waiting or running:
            while waiting and len(running) < at_once:
                place, call = waiting.pop(0)
                lookup = _Lookup(call, execute)
                running[lookup.ended] = place, lookup
                yield _started(call)
            await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for ended in [f for f in running if f.done()]:
                place, _ = running.pop(ended)
                outcomes[place] = ended.result()
                for event in _ended(calls[place], outcomes[place]):
                    yield event
    finally:
        for _, lookup in running.values():
            lookup.stop()


def only_reads(call: dict) -> bool:
    """Whether ``call`` only reads. A name the model made up is no tool of hers: it runs alone, and
    the chat's dispatch refuses it by name."""
    return call["name"] in ONLY_READS and ONLY_READS[call["name"]]


async def run(
    calls: list[dict], execute: Execute, results: list[dict], *, at_once: int = AT_ONCE
) -> AsyncGenerator[dict]:
    """Run one reply's ``calls`` ({id, name, input}), yielding the browser's events and adding each
    call's ``tool_result`` to ``results`` in the order asked. No lookup crosses a call that is not
    one: what was asked before it has ended when it begins, and what follows sees what it did.
    ``at_once``: a helper (polly_helpers) runs one, since its siblings run theirs beside it; its
    one is on a thread of its own too, so that stopping the answer ends its statement."""
    for reads, asked in groupby(calls, key=only_reads):
        group = list(asked)
        outcomes: dict[int, Outcome] = {}
        if reads and (len(group) > 1 or at_once == 1):
            together = _together(group, execute, outcomes, at_once)
            async with contextlib.aclosing(together) as events:
                async for event in events:
                    yield event
        else:
            for place, call in enumerate(group):
                yield _started(call)
                outcomes[place] = await execute(call, contextlib.nullcontext())
                for event in _ended(call, outcomes[place]):
                    yield event
        results.extend(
            {
                "type": "tool_result",
                "tool_use_id": call["id"],
                "content": outcomes[place].content,
                "is_error": outcomes[place].is_error,
            }
            for place, call in enumerate(group)
        )
