# Copyright (c) 2026 Kenneth Stott
# Canary: a5eb0f31-221a-42a6-803b-0ee459d5ef86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-120: the look at whether sign-in is still off, which ends the kept reads of a deployment
with none, waits for no source's cancel."""

# Requirements: REQ-120, REQ-2404

from __future__ import annotations

import asyncio
import threading
import types
from typing import Any

from provisa._encoders.token import BOUND_S
from provisa.api import http_graphql
from provisa.auth import sign_in_turned_on


class _SlowCancel:
    """A statement whose source answers its cancel only once ``answered`` is set."""

    def __init__(self) -> None:
        self.asked, self.answered = threading.Event(), threading.Event()

    def expire(self, _why: str) -> None:
        self.asked.set()
        self.answered.wait()


class _Adapter:
    def __init__(self, cancelled: list[Any]) -> None:
        self._cancelled = cancelled

    def take_cancelled(self, wait_s: float) -> list[Any]:
        if not self._cancelled:
            threading.Event().wait(wait_s)
        taken, self._cancelled = self._cancelled, []
        return taken

    def take_untaken(self) -> list[Any]:
        return []

    def take_openings(self) -> list[Any]:
        return []

    def under(self, _number: int) -> None:
        return None

    def publish(self, _front: Any) -> None:
        return None


class _KeptReads:
    """An org's, of which there is one: it ends when a new epoch is published."""

    def __init__(self) -> None:
        self.ended = threading.Event()

    def __len__(self) -> int:
        return 1

    def publish(self, _epochs: Any) -> None:
        self.ended.set()


def test_a_cancel_its_source_is_slow_to_answer_holds_up_no_look(monkeypatch):
    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    cancel, reads = _SlowCancel(), _KeptReads()
    off = {"is": True}

    async def _nothing(_state: Any) -> None:
        return None

    monkeypatch.setattr(serving, "adapter", _Adapter([cancel]))
    monkeypatch.setattr(serving, "_tend", _nothing)
    monkeypatch.setattr(serving, "_orgs", {"acme": reads})
    monkeypatch.setattr(serving, "_front", http_graphql._Front(0, "acme", secured=False))
    monkeypatch.setattr(sign_in_turned_on, "still_off", lambda _state: off["is"])
    serving.start(types.SimpleNamespace(admin_db=object()))
    try:
        assert cancel.asked.wait(10)
        assert not reads.ended.is_set()
        off["is"] = False
        # What setup's wait allows it beyond the age of the oldest reading.
        assert reads.ended.wait(sign_in_turned_on.KNOWN_WITHIN_S - BOUND_S)
    finally:
        cancel.answered.set()
        asyncio.run(serving.stop())
