# Copyright (c) 2026 Kenneth Stott
# Canary: 571922b5-2ac9-42b1-a539-f1512f3944d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an answer's JSON looks like, declared as settings (REQ-2171, JSON FORM SETTINGS; REQ-1913).

Each is off as shipped: the precise form costs time and bytes, and the operator accepts that by
turning it on."""

# Requirements: REQ-2171, REQ-1913

from __future__ import annotations

from provisa.core.settings_registry import Setting, value

#: Off: a decimal is the JSON number of its digits as PostgreSQL writes it, which a client that
#: reads numbers as doubles rounds past about 15 digits. On: the string of its exact digits.
EXACT_DECIMALS = "responses.exact_decimals"


def exact_decimals() -> bool:
    """Whether a decimal in JSON is the string of its exact digits, not a number (REQ-2171)."""
    return value(EXACT_DECIMALS)


DECLARED: list[Setting] = [
    Setting(
        key=EXACT_DECIMALS,
        card="responses",
        type="bool",
        effect="live",  # every role's schema and context is built again under the new value
        req="REQ-2171",
        env="PROVISA_EXACT_DECIMALS",
        config_path=("server", "responses", "exact_decimals"),
        default=False,
        guard="confirm",  # it changes the type of every decimal a client reads
    ),
]
