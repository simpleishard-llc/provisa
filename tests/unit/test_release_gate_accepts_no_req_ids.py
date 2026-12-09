# Copyright (c) 2026 Kenneth Stott
# Canary: 1bb9eacd-495f-48f4-af96-f2ad12fbfe76
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each accepts entry's reason is pasted into the published release notes, and a published page
never names a requirement id. The release gate refuses, when it loads
.github/release-gate-accepts.json, any entry whose reason names one, naming that entry."""

# Requirements: REQ-1989
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SHA = "a" * 40


def _gate():
    spec = importlib.util.spec_from_file_location(
        "release_gate_accepts_under_test", _ROOT / "scripts" / "release_gate.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(repo: Path, reason: str) -> None:
    path = repo / ".github" / "release-gate-accepts.json"
    path.parent.mkdir(parents=True)
    entry = {"tested_sha": _SHA, "runs": [7], "reason": reason}
    path.write_text(json.dumps({"about": "a", "commits": {_SHA: entry}}))


def test_a_reason_naming_a_requirement_id_is_refused_by_entry(tmp_path):
    _write(tmp_path, "the gate's own tests (fix/x, REQ-1989)")
    with pytest.raises(ValueError, match=_SHA) as raised:
        _gate().load_accepts(tmp_path)
    assert "REQ-1989" in str(raised.value)


def test_a_plain_reason_loads(tmp_path):
    _write(tmp_path, "the gate's own tests (fix/x)")
    assert _gate().load_accepts(tmp_path)[_SHA]["reason"] == "the gate's own tests (fix/x)"


def test_the_committed_accepts_record_loads():
    assert _gate().load_accepts(_ROOT)
