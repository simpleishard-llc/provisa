# Copyright (c) 2026 Kenneth Stott
# Canary: 7b3e2a91-4c5d-4f08-a6e1-9d2c0b8f1e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""serve_backend.py registers SIGUSR1 for a thread-stack dump only with PROVISA_FAULTHANDLER=1."""

from __future__ import annotations

import faulthandler
import importlib.util
import signal
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "scripts" / "serve_backend.py"


def _load():
    spec = importlib.util.spec_from_file_location("serve_backend_under_test", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_registers_sigusr1_with_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(faulthandler, "register", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("PROVISA_FAULTHANDLER", "1")
    module = _load()  # module level registers, as an uvicorn reload child's import does
    assert calls == [((signal.SIGUSR1,), {"all_threads": True})]
    assert module.register_faulthandler() is True


def test_does_not_register_without_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(faulthandler, "register", lambda *a, **k: calls.append((a, k)))
    monkeypatch.delenv("PROVISA_FAULTHANDLER", raising=False)
    module = _load()
    assert module.register_faulthandler() is False
    assert calls == []
