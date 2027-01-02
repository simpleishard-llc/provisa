# Copyright (c) 2026 Kenneth Stott
# Canary: 7d90b663-8756-45eb-a658-4b210f7c1141
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A projection's arrays (REQ-2448) as Python reads them: what an algorithm runs over
(:class:`View`), and the columns a projection's properties go into and come out of the compiled
graph in (``provisa._encoders.graph``, rust/ops/graph).
"""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator, Sequence
from functools import cached_property
from typing import Any, NamedTuple

import numpy as np

from provisa._encoders import graph as compiled


class Column(NamedTuple):
    """A value for each of some nodes, as the compiled graph takes and gives it."""

    #: ``whole``, ``real``, ``wholes``, ``reals`` (lists of them) or ``json`` (any other value).
    kind: str
    #: ``ABSENT``, ``NULL`` or ``VALUE`` for each, a byte; None where each holds a value.
    held: Any
    #: The values, 64 bits each; of lists, their items; of ``json``, their text.
    values: Any
    #: Where each list, or text, ends among them.
    ends: Any = None


#: What a node that does not hold a property has for it: it is neither null nor a value.
MISSING: Any = object()


def _of_one_type(values: Sequence[Any], kind: type) -> bool:
    return all(type(v) is kind for v in values)


def _ends(lengths: Sequence[int]) -> np.ndarray:
    return np.cumsum(np.array(lengths, dtype=np.int64), dtype=np.int64)


def column_of(values: Sequence[Any]) -> Column:
    """``values``, each JSON holds, as a column: None is a null, :data:`MISSING` no value."""
    there = [v for v in values if v is not None and v is not MISSING]
    held = None
    if len(there) != len(values):
        held = bytes(
            compiled.NULL if v is None else compiled.ABSENT if v is MISSING else compiled.VALUE
            for v in values
        )

    def filled(nothing: Any) -> Sequence[Any]:
        if held is None:
            return values
        return [nothing if v is None or v is MISSING else v for v in values]

    if _of_one_type(there, int):
        try:
            return Column("whole", held, np.array(filled(0), dtype=np.int64))
        except OverflowError:
            pass  # larger than 64 bits: kept as its text
    elif _of_one_type(there, float):
        return Column("real", held, np.array(filled(0.0), dtype=np.float64))
    elif _of_one_type(there, list):
        items = [item for v in there for item in v]
        for kind, of, dtype in (("wholes", int, np.int64), ("reals", float, np.float64)):
            if _of_one_type(items, of):
                try:
                    numbers = np.array(items, dtype=dtype)
                except OverflowError:
                    break
                return Column(kind, held, numbers, _ends([len(v) for v in filled(())]))
    texts = [b"" if v is None or v is MISSING else json.dumps(v).encode() for v in values]
    return Column("json", held, b"".join(texts), _ends([len(t) for t in texts]))


def numbers(values: np.ndarray) -> Column:
    """``values``, whole numbers or floats of 64 bits, one for each, as a column."""
    return Column("whole" if values.dtype == np.int64 else "real", None, values)


async def off_the_loop[T](work: Callable[[], T], runs: View | compiled.Steps) -> T:
    """What ``work``, which runs an algorithm over ``runs``, answers, on a thread of its own. A
    call that is cancelled or outlives its deadline no longer waits for the thread, and its
    algorithm is told to stop."""
    try:
        return await asyncio.to_thread(work)
    except BaseException:
        runs.stop()
        raise


def values_of(column: Column) -> list[Any]:
    """The values :func:`column_of` was given."""
    kind, held, values, ends = column
    out: Any
    if kind in ("whole", "wholes"):
        out = np.frombuffer(values, dtype=np.int64).tolist()
    elif kind in ("real", "reals"):
        out = np.frombuffer(values, dtype=np.float64).tolist()
    else:
        out = values
    if ends is not None:
        last = np.frombuffer(ends, dtype=np.int64).tolist()
        parts = [out[first:end] for first, end in zip([0, *last], last)]
        # A null's text, or a missing value's, is empty.
        out = parts if kind != "json" else [json.loads(p) if p else None for p in parts]
    if held is None:
        return out
    nothing = {compiled.ABSENT: MISSING, compiled.NULL: None}
    return [nothing.get(state, v) for state, v in zip(held, out, strict=True)]


class View:
    """What an algorithm runs over: some nodes of a projection, each known by its id and in the
    projection's order, and some of the relationships between them. The projection's own arrays:
    what is worked out of them is worked out when it is asked for, once."""

    def __init__(self, view: compiled.View) -> None:
        self._view = view

    @cached_property
    def ids(self) -> np.ndarray:
        return np.frombuffer(self._view.ids(), dtype=np.int64)

    @cached_property
    def nodes(self) -> list[int]:
        return self.ids.tolist()

    def __len__(self) -> int:
        return len(self.ids)

    def __iter__(self) -> Iterator[int]:
        return iter(self.nodes)

    def position(self, node: int) -> int | None:
        """Where ``node`` is among the nodes; None where it is none of them."""
        found = np.flatnonzero(self.ids == node)
        return int(found[0]) if len(found) else None

    @property
    def compiled(self) -> compiled.View:
        """What the algorithms in Rust are methods of (rust/ops/graph): each answers by position."""
        return self._view

    def stop(self) -> None:
        """End the algorithm that runs over it, and any begun after."""
        self._view.stop()

    def _joined(self, *, by_position: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Where the relationships of each node begin, the position of each node it leads to and
        how many lead there: in the order of those positions, or in the order it first led to
        them."""
        starts, targets, counts = self._view.joined(by_position)
        return (
            np.frombuffer(starts, dtype=np.int32),
            np.frombuffer(targets, dtype=np.int32),
            np.frombuffer(counts, dtype=np.float64),
        )

    def degrees(self, orientation: str = "NATURAL") -> np.ndarray:
        """Each node's relationships: the outgoing (``NATURAL``), the incoming (``REVERSE``) or
        both (``UNDIRECTED``)."""
        leaving, leading = orientation != "REVERSE", orientation != "NATURAL"
        return np.frombuffer(self._view.degrees(leaving, leading), dtype=np.float64)

    def counted(self) -> list[dict[int, int]]:
        """Of each node, the position of each node it leads to, in the order it first led to them,
        and how many relationships lead there."""
        starts, targets, counts = self._joined(by_position=False)
        ends, to, times = starts.tolist(), targets.tolist(), counts.astype(np.int64).tolist()
        return [dict(zip(to[a:b], times[a:b])) for a, b in zip(ends, ends[1:])]

    def led_to(self) -> dict[int, list[int]]:
        """The nodes each node leads to, each once, in the projection's order."""
        starts, targets, _counts = self._joined(by_position=True)
        ends, to = starts.tolist(), self.ids[targets].tolist()
        return {node: to[a:b] for node, a, b in zip(self.nodes, ends, ends[1:])}

    @cached_property
    def labels(self) -> list[tuple[str, ...]]:
        """The labels each node carries."""
        sets, of = self._view.label_sets()
        named = [tuple(held) for held in sets]
        return [named[i] for i in np.frombuffer(of, dtype=np.uint32).tolist()]

    def column(self, name: str) -> Column | None:
        """What each node holds as property ``name``; None where no node of the projection holds
        one."""
        column = self._view.property(name)
        return None if column is None else Column(*column)

    def property(self, name: str) -> list[Any]:
        """:meth:`column` as values, :data:`MISSING` where a node holds none."""
        column = self.column(name)
        return [MISSING] * len(self) if column is None else values_of(column)
