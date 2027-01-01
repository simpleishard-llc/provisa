# Copyright (c) 2026 Kenneth Stott
# Canary: 4f45b5a0-9b04-496a-9f69-bbbe8f422e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read the source itself answers, as a write is routed (REQ-2471).

The read of the rows an agent's write touches, taken before it runs, is kept as their earlier
values and holds the write to their keys: a copy that differs from the source would list rows the
write does not touch and miss rows it does. Inside :func:`reading_live`, the pipeline answers a
read from no copy: no rows held hot (REQ-232), no materialized view (REQ-849), no replica
(REQ-1915), and no kept route that was decided with one. A read of a table the operator serves
only from its replica is refused (:class:`ReadNotLive`), and so is one whose plan says it was
answered from a copy after all (:func:`refuse_a_copy`).
"""

# Requirements: REQ-2471

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

#: Whether the statements governed now are read live; outside :func:`reading_live`, none is.
_LIVE: ContextVar[bool] = ContextVar("provisa_read_live", default=False)


class ReadNotLive(ValueError):
    """A read that must be the source's own could only be answered from a copy."""


@contextmanager
def reading_live() -> Generator[None]:
    """Every statement governed inside is read from the source itself."""
    token = _LIVE.set(True)
    try:
        yield
    finally:
        _LIVE.reset(token)


def live() -> bool:
    """Whether the statement governed now is read from the source itself."""
    return _LIVE.get()


def refuse_floored(floor: dict[str, str]) -> None:
    """:class:`ReadNotLive` when a read live reads a table its operator serves only from its
    replica (``registry_view.operator_floor``: source -> setting)."""
    if live() and floor:
        named = ", ".join(f"{source} ({setting})" for source, setting in sorted(floor.items()))
        raise ReadNotLive(
            f"it reads a table its operator serves only from a replica, {named}, so it cannot "
            "be read from the source itself"
        )


def refuse_a_copy(plan: Any, _result: Any) -> None:
    """:class:`ReadNotLive` when the statement ``plan`` carried out was answered from a copy:
    rows held hot, a stored view, a replica, another region's copy or the response cache."""
    copies = [
        *(f"rows held hot of {'.'.join(t)}" for t in plan.held_read),
        *(f"the stored view {v}" for v in plan.views_read),
        *(f"the replica of {'.'.join(t)}" for t in plan.replicas_read),
        *([f"the copy held in region {plan.answered_in}"] if plan.answered_in else []),
        *(["the response cache"] if plan.cache_hit is not None else []),
    ]
    if copies:
        raise ReadNotLive(f"it was answered from {', '.join(copies)}, not from the source itself")
