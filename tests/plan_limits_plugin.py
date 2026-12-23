# Copyright (c) 2026 Kenneth Stott
# Canary: 720573e3-f24d-4f0c-8c0c-f566cab1135c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A commercial plugin of a test's own (``provisa.core.commerce``'s contract, REQ-1044): a trial
plan that answers at most two rows, a Pro plan that limits nothing, and the ops it was asked to
meter. It stands in for ``provisa_commercial``, which no test imports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_GB = 1024**3


@dataclass(frozen=True)
class Caps:
    """One plan's limits, as the plugin's ``TierCaps`` holds them; None limits nothing."""

    max_output_rows: int | None
    max_scan_bytes: int | None
    max_memory_bytes: int | None
    max_execution_seconds: int | None


PLANS = {
    "trial": Caps(2, 10 * _GB, 8 * _GB, 120),
    "pro": Caps(None, None, None, None),
}


class Plugin:
    """Every org is on ``plan``."""

    def __init__(self, plan: str) -> None:
        self.plan = plan
        self.ops = 0

    async def caps_for_org(self, _state: Any, org_id: str | None) -> tuple[Caps, str] | None:
        return None if org_id is None else (PLANS[self.plan], self.plan)

    def tier_session_hints(self, caps: Caps) -> dict[str, str]:
        hints: dict[str, str] = {}
        if caps.max_scan_bytes is not None:
            hints["query_max_scan_physical_bytes"] = f"{caps.max_scan_bytes}B"
        if caps.max_memory_bytes is not None:
            hints["query_max_memory"] = f"{caps.max_memory_bytes}B"
        if caps.max_execution_seconds is not None:
            hints["query_max_execution_time"] = f"{caps.max_execution_seconds}s"
        return hints

    def translate_engine_error(self, _exc: BaseException, _caps: Caps, _plan: str) -> None:
        return None

    def enforce_output_cap(self, result: Any, caps: Caps, plan: str) -> Any:
        from provisa.executor.result import QueryResult, StreamingQueryResult

        ceiling = caps.max_output_rows
        if ceiling is None:
            return result
        if isinstance(result, QueryResult):
            if len(result.rows) > ceiling:
                raise _refused(len(result.rows), ceiling, plan)
            return result

        def _capped() -> Any:
            seen = 0
            for batch in result.batches():
                seen += len(batch)
                if seen > ceiling:
                    result.close()
                    raise _refused(seen, ceiling, plan)
                yield batch

        return StreamingQueryResult(_capped(), result.column_names, result.column_types)

    async def record_op(self, _pool: Any, _org_id: str) -> None:
        self.ops += 1

    async def record_egress(self, _pool: Any, _org_id: str, _n_bytes: int) -> None:
        return None

    async def record_storage(self, _pool: Any, _org_id: str, _n_bytes: int) -> None:
        return None

    async def storage_cap_for_org(self, _state: Any, _org_id: str | None) -> None:
        return None

    async def source_limit_for_org(self, _state: Any, _org_id: str | None) -> None:
        return None

    async def environment_limit_for_org(self, _state: Any, _org_id: str | None) -> None:
        return None

    async def engine_size_for_org(self, _state: Any, _org_id: str | None) -> None:
        return None

    async def require_lane(self, _state: Any, _org_id: str | None, _mode: str) -> None:
        return None

    async def lane_entitled(self, _state: Any, _org_id: str | None, _mode: str) -> bool:
        return True


def _refused(rows: int, ceiling: int, plan: str) -> Exception:
    from provisa.api.errors import ApiError

    return ApiError(
        402,
        "billing.tier_cap_exceeded",
        f"The {plan} plan answers at most {ceiling} rows (this query: {rows})",
        plan=plan,
    )
