# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9d6c42-7e1f-4a85-b3d0-92c65ea8f714
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2153: outside its domain a table does not exist but for its listed and public columns, so SQL
naming one is answered as SQL naming a table nobody made, in every statement it stands in. The
audit still records which table was named (REQ-1386)."""

# Requirements: REQ-2153, REQ-1386, REQ-444

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.test_far_end_refusal_surfaces import recorded
from tests.unit.test_far_end_served import _DEPOTS, _PRODUCTS, _ROLE, _TO_PRODUCT, _surfaces

pytestmark = pytest.mark.unit

#: catalog.depots: no column of it is granted to the role, and no relationship reaches it.
_TOLD_OF, _MADE_UP = "depots", "nosuch"

_STATEMENTS = [
    "SELECT * FROM catalog.depots",
    "SELECT id FROM catalog.depots",
    "SELECT depots.id FROM catalog.depots",
    "SELECT catalog.depots.id FROM catalog.depots",
    "SELECT d.id FROM catalog.depots AS d WHERE d.id = 1",
    "SELECT count(*) FROM catalog.depots",
    'SELECT * FROM "catalog"."depots"',
    "SELECT * FROM CATALOG.DEPOTS",
    "SELECT * FROM provisa.catalog.depots",
    "SELECT o.id FROM sales.orders o JOIN catalog.depots d ON o.product_id = d.id",
    "SELECT id FROM sales.orders WHERE id IN (SELECT id FROM catalog.depots)",
    "WITH d AS (SELECT * FROM catalog.depots) SELECT * FROM d",
    "SELECT id FROM sales.orders UNION SELECT id FROM catalog.depots",
    "INSERT INTO catalog.depots (id) VALUES (1)",
    "UPDATE catalog.depots SET id = 2 WHERE id = 1",
    "DELETE FROM catalog.depots WHERE id = 1",
    "SELECT * FROM catalog.depots(as_recorded => '2026-01-01')",
    "SELECT d.nothing FROM catalog.depots d",
    "SELECT upper(d) FROM catalog.depots d",
    "SELECT (d).id FROM catalog.depots d",
    "SELECT d.id.nothing FROM catalog.depots d",
    "SELECT d.* FROM catalog.depots d",
    "SELECT row_to_json(d) FROM catalog.depots d",
    "SELECT * FROM depots",
    "SELECT * FROM public.depots",
    "SELECT * FROM provisa.public.depots",
]


async def _refusal(statement: str) -> str:
    from provisa.pgwire._pipeline import _govern_and_route

    with pytest.raises(Exception) as refused:
        await _govern_and_route(statement, _ROLE)
    assert "__view_" not in repr(vars(refused.value))
    return f"{type(refused.value).__name__}: {refused.value}"


def _renamed(text: str) -> str:
    return text.replace(_TOLD_OF, _MADE_UP).replace(_TOLD_OF.upper(), _MADE_UP.upper())


@pytest.fixture
def role(monkeypatch, bind_org) -> Any:
    bind_org("org_a")
    with recorded(_surfaces(), monkeypatch) as held:
        yield held


@pytest.mark.parametrize("statement", _STATEMENTS)
async def test_a_table_outside_the_roles_domains_is_answered_as_one_nobody_made(role, statement):
    named = await _refusal(statement)
    assert _renamed(named) == await _refusal(_renamed(statement))
    assert "__view_" not in named


async def test_the_refusal_says_the_name_is_no_tables(role):
    assert "V006" in await _refusal("SELECT * FROM catalog.depots")


async def test_a_view_outside_the_roles_domains_is_answered_as_one_nobody_made(role):
    role.state.view_sql_map = {"public.depots": "SELECT id FROM catalog.products"}
    for statement in ("SELECT * FROM catalog.depots", "INSERT INTO catalog.depots VALUES (1)"):
        assert _renamed(await _refusal(statement)) == await _refusal(_renamed(statement))


async def test_the_audit_records_the_table_named(role):
    await _refusal("SELECT * FROM catalog.depots")
    (record,) = role.records
    assert record[0] == 403
    assert record[-1].table_ids == [_DEPOTS]


async def test_a_neighbour_is_still_said_to_serve_the_role_no_column(role):
    """REQ-444: its relationship tells the role of it, and the refusal says why."""
    assert "V003" in await _refusal("SELECT * FROM catalog.products")
    assert role.records[0][-1].table_ids == [_PRODUCTS]


def test_what_is_untold_is_what_nothing_tells_the_role_of():
    assert _surfaces().gov.untold == {_DEPOTS}
    hidden = _surfaces(relationships=({**_TO_PRODUCT, "hide_target_meta": True},))
    assert hidden.gov.untold == {_DEPOTS, _PRODUCTS}
    assert _surfaces("public", (_ROLE,)).gov.untold == {_DEPOTS}
    assert _surfaces("listed").gov.untold == {_DEPOTS}
