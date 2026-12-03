# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e4a52-3b9d-4f60-a8d2-5e6f1b0c9d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: Entities is listed as a system domain; its access stays the ordinary domain rights."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.api.admin._row_mappers import _domain_from_row
from provisa.core import domain_policy
from provisa.entitlements.owners import Named

_ROOT = Path(__file__).resolve().parents[2] / "provisa"
# The only code that reads the listing rule: listings and counts, never a grant or a gate.
_LISTING_READERS = {
    "core/domain_policy.py",
    "api/admin/_row_mappers.py",
    "api/admin/settings_router.py",
    "api/admin/types.py",  # a comment on DomainType.is_system
}


@pytest.fixture(autouse=True)
def _reset():
    domain_policy.reset()
    yield
    domain_policy.reset()


def _row(domain_id: str) -> dict:
    return {
        "id": domain_id,
        "description": "",
        "graphql_alias": None,
        "parent_domain_id": None,
    }


@pytest.mark.parametrize("domain_id", ["meta", "ops", "ontology", "entities"])
def test_domain_type_marks_system_like_domains(domain_id):
    named = Named(people=(), roles=())
    assert _domain_from_row(_row(domain_id), (), (), named).is_system is True


def test_domain_type_leaves_business_domain_unmarked():
    named = Named(people=(), roles=())
    assert _domain_from_row(_row("sales"), (), (), named).is_system is False


def test_no_grant_path_reads_the_listing_rule():
    readers = set()
    for path in _ROOT.rglob("*.py"):
        if re.search(r"system_like_domain_ids|is_system_like_domain", path.read_text()):
            readers.add(path.relative_to(_ROOT).as_posix())
    assert readers == _LISTING_READERS


def test_system_domain_set_that_exempts_gates_excludes_entities():
    assert "entities" not in domain_policy.system_domain_ids()
    assert "entities" not in domain_policy.INTERNAL_DOMAIN_IDS
