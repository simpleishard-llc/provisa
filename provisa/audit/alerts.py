# Copyright (c) 2026 Kenneth Stott
# Canary: e09a4c5d-7b38-4e21-8f6c-15d2b7a3096e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How an operator is told that the audit log is missing records, or that statements are refused
because it can take none (REQ-2410): an error in the log, a metric, and a standing warning in the
health report, which the admin overview shows."""

# Requirements: REQ-2410

from __future__ import annotations

from provisa.otel_compat import get_meter

_meter = get_meter(__name__)
_dropped = _meter.create_counter(
    "provisa.audit.records_dropped",
    unit="1",
    description="Audit records dropped because their store could not take them",
)
_outcomes = _meter.create_counter(
    "provisa.audit.outcomes_dropped",
    unit="1",
    description="Outcomes of recorded statements dropped because their store could not take them",
)
_refused = _meter.create_counter(
    "provisa.audit.statements_refused",
    unit="1",
    description="Statements refused because the record of their start could not be saved",
)

RECORDS_MISSING = "audit_records_missing"
KEPT_RECORDS = "audit_kept_records"
STORE_DOWN = "audit_store_down"


def count_dropped(records: int, outcomes: int) -> None:
    if records:
        _dropped.add(records)
    if outcomes:
        _outcomes.add(outcomes)


def count_refused() -> None:
    _refused.add(1)


def audit_warnings() -> list[dict[str, str]]:
    """What this worker has to say of the audit log now; empty while it takes every record."""
    from provisa.audit.start import store_down
    from provisa.audit.writer import kept_error, records_missing

    warnings: list[dict[str, str]] = []
    if store_down():
        warnings.append(
            {
                "code": STORE_DOWN,
                "message": "The audit store takes no record: statements are refused until it does",
            }
        )
    if records_missing():
        warnings.append(
            {
                "code": RECORDS_MISSING,
                "message": "The audit store does not keep up or takes no record: statements have run "
                "without one. The log will hold a gap entry with their number once the store is "
                "back",
            }
        )
    if kept_error() is not None:
        # What it is names paths and schemas: the server's log says it.
        warnings.append(
            {
                "code": KEPT_RECORDS,
                "message": "Audit records that a stopping server could not write are at risk: the "
                "folder they are kept in cannot be used, or files there cannot be entered in the "
                "log. The server's log says why",
            }
        )
    return warnings
