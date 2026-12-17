# Copyright (c) 2026 Kenneth Stott
# Canary: 8a2e61d4-0b9c-4f3e-a7d5-61c9e04b2f37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A copy another region keeps is judged here by the definition version that region recorded
(``query_residency.read_home_view``): both regions compute it alike from one model, down through
every view it reads, and it changes when any of them is redefined."""

# Requirements: REQ-1921, REQ-1922, REQ-862

from __future__ import annotations

import pytest

from tests.unit.test_stored_view_readers import _CUSTOMER_SQL, _REGIONS, _TOP_SQL, model  # noqa: F401 -- fixture

pytestmark = pytest.mark.unit


async def test_both_regions_compute_one_version_of_a_view_and_the_views_it_reads(model) -> None:  # noqa: F811
    from provisa.api.app_rebuild import _restate_definitions
    from provisa.core import process_region
    from tests.sql_text import lower_to_catalog_physical

    state = model.state
    customer = model.store("sales.customer", region="eu", definition="SELECT 1")
    top = model.store("sales.top", region="eu", definition=_TOP_SQL)
    held = dict(state.view_sql_map)

    def versions(region: str, below: str | None = None) -> tuple[str, str]:
        """Each view's version as a process launched in ``region`` builds the model."""
        process_region.bind_launch(_REGIONS, requested=region)
        semantic = {"sales.customer": below or _CUSTOMER_SQL, "sales.top": _TOP_SQL}
        state.view_sql_map = {
            **held,
            **{
                v: lower_to_catalog_physical(sql, state.view_context) for v, sql in semantic.items()
            },
        }
        for mv in (customer, top):
            mv.through = None
        _restate_definitions(state)
        return customer.definition.version, top.definition.version

    in_us = versions("us")
    assert in_us == versions("eu")
    redefined = "SELECT 7 AS id, 'public' AS customer_name"
    below_us = versions("us", redefined)
    assert below_us == versions("eu", redefined)
    assert below_us[1] != in_us[1]  # the view above is of another definition once one below is
