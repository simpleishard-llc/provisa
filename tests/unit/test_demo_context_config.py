# Copyright (c) 2026 Kenneth Stott
# Canary: 3bf4d2e4-a8c2-434b-b36b-38331d03764b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the default demo (config/provisa-install.yaml, the pet store) declares what its Context
pages show from a fresh start: the columns searched by meaning and by word. Loaded as a deployment loads it, into a real control plane (embedded PostgreSQL), twice,
as a restart reloads it."""

# Requirements: REQ-2282

from __future__ import annotations

import pytest

from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from tests.unit.test_demo_class_grounding import _REPO, launched, plane  # noqa: F401 - fixtures

_CONFIG = _REPO / "config" / "provisa-install.yaml"


@pytest.fixture
async def loaded(plane):  # noqa: F811
    for _boot in range(2):
        async with plane.acquire() as conn:
            await apply_config(parse_config_dict(read_config_with_includes(_CONFIG)), conn)
    return plane


async def test_sentence_columns_are_searched_in_two_domains_each_by_a_declared_key(loaded):
    from provisa.entities.text.scope import load_targets
    from provisa.vector.text_runtime import declared_keys

    async with loaded.acquire() as conn:
        targets = await load_targets(conn)
        keys = await declared_keys(conn, [t.table_id for t in targets])
    found = {(t.domain_id, t.table_name, t.column_name): keys.get(t.table_id) for t in targets}
    assert found == {
        ("shelter", "animalBreeds", "description"): ["name"],
        ("pet-store", "inquiries", "message"): ["id"],
    }
