# Copyright (c) 2026 Kenneth Stott
# Canary: e05fa18c-550a-48ab-8c55-822edeeea4d7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The configuration a conversion writes, as the document an administrator reviews and applies."""

# Requirements: REQ-1483, REQ-1919

from __future__ import annotations

from typing import Any

from provisa.core.models import ProvisaConfig


def config_document(config: ProvisaConfig) -> dict[str, Any]:
    """``config`` as a configuration file holds it. An apply writes the naming keys a file
    declares into the org's settings (REQ-1919), so the ``naming`` block holds only what the
    upload decided: a default is the converter's silence, not a declaration, and is left out."""
    data = config.model_dump(by_alias=True, exclude_none=True, mode="json")
    naming = config.naming.model_dump(by_alias=True, exclude_defaults=True, mode="json")
    del data["naming"]
    if naming:
        data["naming"] = naming
    return data
