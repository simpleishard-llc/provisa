# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.freshness (rust/ops/freshness), the replica facts of one org
# environment in one worker and the verdict on a read of each replica. Python publishes the facts
# (provisa/federation/replica_state_view.py); every instant is Python's time.time().

from typing import Any, final

#: Table.judge's verdicts: fresh; the old copy; the old copy, said to be past its freshness
#: because its refresh failed (REQ-860); Python's to decide.
FRESH: int
OLD: int
OLD_WARNED: int
PYTHON: int

@final
class Rule:
    """How a reader's tolerance of age applies to a replica."""

    @staticmethod
    def python() -> Rule:
        """Python judges every read: the table says nothing."""
    @staticmethod
    def timed(ttl: float) -> Rule:
        """Fresh while the copy is no older than ``ttl`` seconds."""
    @staticmethod
    def standing() -> Rule:
        """Fresh at any age while the copy is usable."""
    def allows(self, current_at: float | None, *, now: float) -> bool:
        """Whether a usable copy current as of ``current_at`` is within the tolerance at
        ``now``."""

@final
class Table:
    """One org environment's replica facts, keyed by replica key."""

    def __new__(cls) -> Table: ...
    def publish(
        self,
        key: tuple[str, ...],
        record: Any,
        *,
        completed_at: float | None,
        current_at: float | None,
        built_store: str | None,
        fits: bool,
        failed: bool,
        read_at: float,
        judged_at: float | None,
        old: bool | None,
        if_seq: int | None,
    ) -> tuple[Any, float] | None:
        """Replace ``key``'s entry (only that numbered ``if_seq`` when it is given), with the
        permission to answer from it once it is past its freshness: ``old`` says whether with the
        warning that its last refresh failed; None gives none. The record replaced and when it was
        read, or None when none was replaced."""
    def judge(
        self, key: tuple[str, ...], rule: Rule, *, protected: bool, store: str, now: float
    ) -> tuple[int, Any]:
        """The verdict on a read of ``key`` at ``now`` by an engine reading the store ``store``,
        and the record it was judged on."""
    def known(self, key: tuple[str, ...]) -> tuple[Any, float, int] | None:
        """The record held for ``key``, when it was read, and the number of the publish that
        put it in place."""
    def old(self, key: tuple[str, ...]) -> bool | None:
        """The permission held for ``key``, as :meth:`publish` takes it."""
    def take_past(self) -> list[tuple[list[str], Rule]]:
        """The replicas a read was answered the old copy of since this was last asked, each with
        the tightest rule among those reads."""
    def forget(self, key: tuple[str, ...]) -> bool:
        """Drop ``key``'s entry."""
    def clear(self) -> None:
        """Drop every entry."""
    def retire(self) -> None:
        """Nobody re-reads this table's records from now on: a read kept without Python that
        holds it is Python's, whatever is published here later."""
    @property
    def retired(self) -> bool: ...
    def recent(self, since: float) -> list[list[str]]:
        """The keys a read asked about at or after ``since``."""
    def __len__(self) -> int: ...
