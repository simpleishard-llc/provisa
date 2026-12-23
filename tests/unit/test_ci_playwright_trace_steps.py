# Copyright (c) 2026 Kenneth Stott
# Canary: fa01d23c-4f2b-4dc7-8eb5-b5e1c8c2f287
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The core UI lane prints the steps a failed test was in when it stopped (ui-core-after.sh).

A timed-out test names no step, and an error its cleanup raises on the closed context replaces
the one its step threw (run 51126095508, syncing-admin.spec.ts:74): the open step is read from
the test's own trace, in the log.
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ci" / "lanes" / "playwright_trace_steps.py"


def _module():
    spec = importlib.util.spec_from_file_location("playwright_trace_steps", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frame(*lines: int) -> list[dict]:
    return [{"file": "/w/provisa-ui/node_modules/playwright/lib/x.js", "line": 1}] + [
        {"file": "/w/provisa-ui/e2e/syncing-admin.spec.ts", "line": line} for line in lines
    ]


def _trace(events: list[dict]) -> str:
    return "\n".join(json.dumps(e) for e in events) + "\n"


def _failed_test(
    results: Path, name: str, events: list[dict] | None, browser: list[dict] | None = None
) -> None:
    test_dir = results / name
    test_dir.mkdir(parents=True)
    (test_dir / "error-context.md").write_text("# page snapshot\n")
    if events is not None:
        with zipfile.ZipFile(test_dir / "trace.zip", "w") as archive:
            archive.writestr("test.trace", _trace(events))
            if browser is not None:
                archive.writestr("0-trace.trace", _trace(browser))


def test_the_open_step_and_the_ended_ones_before_it_are_printed_with_where_the_spec_called_them(
    tmp_path: Path, capsys
):
    events = [
        {"type": "before", "callId": "1", "startTime": 1, "title": 'Fill "x"', "stack": _frame(80)},
        {"type": "after", "callId": "1"},
        {
            "type": "before",
            "callId": "2",
            "startTime": 2,
            "title": "Click",
            "stack": _frame(70, 87),
        },
        {"type": "after", "callId": "2", "error": {"message": "strict mode violation\nmore"}},
        {
            "type": "before",
            "callId": "3",
            "startTime": 3,
            "title": "Click",
            "params": {"selector": "internal:role=option"},
            "stack": _frame(70, 88),
        },
        # The teardown after the timeout is not what the test was doing.
        {"type": "before", "callId": "4", "startTime": 4, "title": "Close context"},
        {"type": "after", "callId": "4"},
    ]
    _failed_test(tmp_path, "syncing-admin-a-data-catal-core", events)
    # A passed test (no error-context.md) is not read.
    (tmp_path / "passed-core").mkdir()

    assert _module().main(["x", str(tmp_path)]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out == [
        "=== steps of syncing-admin-a-data-catal-core",
        '  ended  Fill "x"  @ syncing-admin.spec.ts:80',
        "  ended  Click  @ syncing-admin.spec.ts:70 < syncing-admin.spec.ts:87"
        "  ERROR: strict mode violation",
        '  OPEN   Click {"selector": "internal:role=option"}'
        "  @ syncing-admin.spec.ts:70 < syncing-admin.spec.ts:88",
    ]


def test_the_call_log_of_each_browser_call_that_did_not_end_well_is_printed(tmp_path: Path, capsys):
    step = {"type": "before", "callId": "s1", "startTime": 1, "title": "Click", "stack": _frame(70)}
    browser = [
        {"type": "before", "callId": "c1", "title": "Fill", "method": "fill"},
        {"type": "log", "callId": "c1", "message": "filled"},
        {"type": "after", "callId": "c1"},
        {"type": "before", "callId": "c2", "title": "Click", "method": "click"},
        *[{"type": "log", "callId": "c2", "message": f"attempt #{n}"} for n in range(1, 11)],
        {"type": "log", "callId": "c2", "message": "<div> intercepts pointer events"},
        {"type": "after", "callId": "c2", "error": {"message": "Target closed"}},
    ]
    _failed_test(tmp_path, "t-core", [step], browser)

    assert _module().main(["x", str(tmp_path)]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[:3] == [
        "=== steps of t-core",
        "  OPEN   Click  @ syncing-admin.spec.ts:70",
        "  call   Click",
    ]
    # The last lines of the stuck call's log only; the call that ended well is not printed.
    assert [line.strip() for line in out[3:]] == [
        *[f"attempt #{n}" for n in range(4, 11)],
        "<div> intercepts pointer events",
    ]


def test_a_failed_test_with_no_trace_is_named(tmp_path: Path, capsys):
    _failed_test(tmp_path, "openapi-core-provisioning", None)

    assert _module().main(["x", str(tmp_path)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "=== steps of openapi-core-provisioning",
        "  no trace.zip",
    ]


def test_the_core_ui_lane_prints_the_steps_after_the_error_contexts():
    after = (REPO / "scripts" / "ci" / "lanes" / "ui-core-after.sh").read_text()
    contexts = after.index("error-context.md; do")
    steps = after.index('playwright_trace_steps.py" test-results')
    assert contexts < steps


def test_an_unreadable_trace_is_named_and_the_next_test_is_still_read(tmp_path: Path, capsys):
    broken = tmp_path / "a-core"
    broken.mkdir()
    (broken / "error-context.md").write_text("# page snapshot\n")
    (broken / "trace.zip").write_bytes(b"not a zip")
    _failed_test(tmp_path, "b-core", [{"type": "before", "callId": "1", "title": "Click"}])

    assert _module().main(["x", str(tmp_path)]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "=== steps of a-core"
    assert out[1].startswith("  the trace could not be read: BadZipFile")
    assert out[2:] == ["=== steps of b-core", "  OPEN   Click  @ ?"]
