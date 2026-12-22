#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: bbf73e55-4fb0-4708-997e-2f9e22820005
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Print the steps each failed Playwright test was in when it stopped (lane.yml `after`).

A test that times out is reported only as "Test timeout of N ms exceeded"; the step it waited on
is in its trace, and an error its cleanup raised after the timeout (a request on the closed
context) replaces the one the step threw. This reads each failed test's ``trace.zip`` in
``test-results`` (a failed test is one with an ``error-context.md`` beside it) and prints, from the
trace's own step record (``test.trace``):

- every step still open when the trace ended, outermost first, with where the spec called it;
- the last steps that ended, with any error they ended with.

So a failure is read in the log without downloading the report artifact.

    playwright_trace_steps.py <test-results dir>

Exits 0: the listing is a report, not a verdict (the lane's own result stands). A failed test
with no trace, or one whose trace cannot be read, is named as such.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

#: The ended steps printed before the open ones: enough to see what led up to the stop.
LAST_ENDED = 12
#: The browser calls that did not end well whose own log is printed, latest last, and the log
#: lines of each (Playwright's call log: what an action waited on, such as an element that
#: intercepts its pointer events).
LAST_STUCK_CALLS = 3
LAST_LOG_LINES = 8


def _where(stack: list[dict] | None) -> str:
    """Each frame in a spec or helper of the e2e suite as file:line, innermost first: the helper
    a spec line called, and the spec line that called it."""
    frames = [
        f"{str(frame['file']).rsplit('/e2e/', 1)[1]}:{frame.get('line')}"
        for frame in stack or []
        if "/e2e/" in str(frame.get("file", "")) and "node_modules" not in str(frame["file"])
    ]
    return " < ".join(frames) or "?"


def _title(step: dict) -> str:
    """The step's title, its subtitle and its parameters (the locator a click is waiting on)."""
    parts = [str(step.get("title") or step.get("method") or "?")]
    if step.get("subtitle"):
        parts.append(str(step["subtitle"]))
    if step.get("params"):
        parts.append(json.dumps(step["params"], sort_keys=True)[:300])
    return " ".join(parts)


def steps_of(trace: bytes) -> tuple[list[dict], list[tuple[dict, dict]]]:
    """The open steps (in start order) and the ended ones that started before the last open one
    (with their end), of one test.trace: the teardown after a timeout is left out."""
    started: dict[str, dict] = {}
    ended: list[tuple[dict, dict]] = []
    for line in trace.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("type") == "before":
            started[event["callId"]] = event
        elif event.get("type") == "after" and event.get("callId") in started:
            ended.append((started.pop(event["callId"]), event))
    open_steps = list(started.values())
    if open_steps:
        last = max(step.get("startTime", 0) for step in open_steps)
        ended = [(begun, end) for begun, end in ended if begun.get("startTime", 0) <= last]
        ended.sort(key=lambda pair: pair[0].get("startTime", 0))
    return open_steps, ended


def stuck_calls(trace: bytes) -> list[tuple[dict, list[str]]]:
    """The browser calls of one context trace that never ended or ended in an error, in start
    order, each with its call log."""
    started: dict[str, dict] = {}
    logs: dict[str, list[str]] = {}
    stuck: list[str] = []
    for line in trace.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        kind, call = event.get("type"), event.get("callId")
        if kind == "before":
            started[call] = event
            stuck.append(call)
        elif kind == "log" and call in started:
            logs.setdefault(call, []).append(str(event.get("message", "")))
        elif kind == "after" and call in stuck and not event.get("error"):
            stuck.remove(call)
    return [(started[call], logs.get(call, [])) for call in stuck]


def report(test_dir: Path) -> None:
    print(f"=== steps of {test_dir.name}")
    trace = test_dir / "trace.zip"
    if not trace.is_file():
        print("  no trace.zip")
        return
    with zipfile.ZipFile(trace) as archive:
        if "test.trace" not in archive.namelist():
            print("  the trace holds no test.trace")
            return
        open_steps, ended = steps_of(archive.read("test.trace"))
        calls = [
            call
            for name in archive.namelist()
            if name.endswith(".trace") and name != "test.trace"
            for call in stuck_calls(archive.read(name))
        ]
    for begun, end in ended[-LAST_ENDED:]:
        error = (end.get("error") or {}).get("message", "")
        tail = f"  ERROR: {error.splitlines()[0]}" if error else ""
        print(f"  ended  {_title(begun)}  @ {_where(begun.get('stack'))}{tail}")
    for step in open_steps:
        print(f"  OPEN   {_title(step)}  @ {_where(step.get('stack'))}")
    for call, log in calls[-LAST_STUCK_CALLS:]:
        print(f"  call   {_title(call)}")
        for message in log[-LAST_LOG_LINES:]:
            print(f"           {message}")


def main(argv: list[str]) -> int:
    results = Path(argv[1] if len(argv) > 1 else "test-results")
    for context in sorted(results.glob("*/error-context.md")):
        # One unreadable trace is named in the listing; it neither stops the others nor fails
        # the lane's After step, whose verdict is not this listing's.
        try:
            report(context.parent)
        except (zipfile.BadZipFile, json.JSONDecodeError, KeyError, OSError) as error:
            print(f"  the trace could not be read: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
