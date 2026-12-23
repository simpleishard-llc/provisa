# Copyright (c) 2026 Kenneth Stott
# Canary: b8c2d7e4-1f63-4a90-9d5b-3e7a60c4f182
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement does when its audit record cannot be saved (REQ-2410): the setting
``audit.failure_level``.

Best effort, the default: the record is handed over in memory and nothing waits for it. One the
queue has no room for is dropped and counted, and the log holds a gap entry for the period.

Guaranteed: the record that the statement started is committed before it runs; a statement whose
start cannot be committed is refused.
"""

# Requirements: REQ-2410

from __future__ import annotations

LEVEL_SETTING = "audit.failure_level"
BEST_EFFORT = "best_effort"
GUARANTEED = "guaranteed"


_MODE_SETTING = "security.mode"
_QUERY_LOG_SETTING = "audit.query_log"


def guaranteed() -> bool:
    """Whether statements begun now are recorded before they run: at that level, and in high
    security mode whatever the level says. The mode is this process's own, in force until it
    restarts; another server that has restarted on another mode may have accepted another level."""
    from provisa.core import settings_registry

    return (
        settings_registry.value(LEVEL_SETTING) == GUARANTEED
        or settings_registry.value(_MODE_SETTING) == "high"
    )


def query_log_on() -> bool:
    """Whether statements are recorded in the query audit log (REQ-596): as the setting says, and
    always while they are recorded before they run."""
    from provisa.core import settings_registry

    return bool(settings_registry.value(_QUERY_LOG_SETTING)) or guaranteed()
