# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0f2b4e-5c1a-4b7e-9a3d-2f8e1c7b9a40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Registering a source of a seeded type is refused by name (REQ-2251).

A type whose descriptor says ``seeded`` has one source Provisa seeds itself (the derived source,
REQ-1328). createSource and config validation refuse another, naming the type; the seeded row
itself is written by the seed, not by either path.
"""

# Requirements: REQ-2251, REQ-1328

from __future__ import annotations

import pytest

from provisa.api.admin.types import SourceInput
from provisa.core.config_loader import _validate_seeded_sources
from provisa.core.models import ProvisaConfig, Source, SourceType


def _granted(monkeypatch):
    import provisa.api.app as app_mod
    from tests.unit.gate_identity import grant

    return grant(monkeypatch, "source_registration", state=app_mod.state)[0]


async def test_create_source_refuses_a_seeded_type_by_name(monkeypatch):
    from provisa.api.admin.schema_mutation import Mutation

    result = await Mutation().create_source(
        _granted(monkeypatch), SourceInput(id="my-views", type="derived")
    )

    assert result.success is False
    assert "derived" in result.message
    assert result.code == "schema.source_type_seeded"
    assert result.params == {"type": "derived"}


def test_config_validation_refuses_a_seeded_type_by_name():
    config = ProvisaConfig(
        sources=[Source(id="my-views", type=SourceType.derived, host="", port=0, database="")],
        domains=[],
        tables=[],
        roles=[],
    )

    with pytest.raises(ValueError, match="derived"):
        _validate_seeded_sources(config)


def test_config_validation_passes_a_type_that_is_not_seeded():
    config = ProvisaConfig(
        sources=[Source(id="pg", type=SourceType.postgresql, host="h", port=5432, database="d")],
        domains=[],
        tables=[],
        roles=[],
    )

    _validate_seeded_sources(config)
