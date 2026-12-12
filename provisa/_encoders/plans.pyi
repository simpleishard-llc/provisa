# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.plans (rust/ops/plans), the registry of kept plans.

from collections.abc import Callable, Sequence
from typing import Any, final

@final
class Epochs:
    """Every version a kept plan's decisions are made under, as Python publishes them."""

    def __new__(
        cls,
        schema_boot_id: str,
        schema_version: int,
        *,
        governance: int,
        replicas: int,
        hot: int,
        views: int,
        sources: int,
        engine: int,
    ) -> Epochs: ...

@final
class Key:
    """What a plan is found by: its stage and role, and the digests of the statement and of the
    rest of what it is a function of. Raises ValueError for a stage no plan is kept at."""

    def __new__(cls, stage: str, role: str, query: object = None, *rest: object) -> Key: ...
    def __hash__(self) -> int: ...
    def beside(self, values: object) -> Key:
        """The key of the same plan in its form for ``values``."""

@final
class Under:
    """What a plan was made under: equal when every object is the same object and every value is
    equal."""

    def __new__(cls, objects: Sequence[object], values: tuple[object, ...]) -> Under: ...

@final
class Ticket:
    """The right to compile one plan. The first call of any method ends it."""

    def plan(self, plan: object, *, keep: bool) -> None:
        """The compile gave ``plan``, which the requests waiting are given; ``keep``: and later
        ones."""
    def not_kept(self, *, keep: bool) -> None:
        """The compile gave a plan of this request alone; ``keep``: remember that of the
        statement."""
    def close(self) -> None:
        """The compile is over: it failed, unless it was answered."""

@final
class Flight:
    """Another request's compile."""

    @property
    def plan(self) -> Any:
        """The plan it gave; None when it gave none to share, or has not ended."""
    @property
    def ended(self) -> bool: ...
    def on_end(self, wake: Callable[[], object]) -> int | None:
        """Calls ``wake`` once when it ends, on the thread that ends it. None when it has."""
    def forget(self, waiter: int) -> None: ...

@final
class Registry:
    """The plans of one org runtime, or the decisions kept with one plan: at most ``entries``, the
    least recently used going first."""

    def __new__(cls, entries: int) -> Registry: ...
    def find(self, key: Key, under: Under) -> Any:
        """The plan kept under ``key`` and made under the same as ``under``, or None."""
    def claim(self, key: Key, under: Under) -> Ticket | Flight | None:
        """For a request that found none: the ticket to compile it, the compile to wait for, or
        None when the statement is known not to be kept."""
    def keep(self, key: Key, under: Under, plan: object) -> None: ...
    def clear(self) -> None: ...
    def __len__(self) -> int: ...
