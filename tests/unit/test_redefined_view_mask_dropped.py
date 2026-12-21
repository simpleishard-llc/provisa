# Copyright (c) 2026 Kenneth Stott
# Canary: c7aed300-ea70-4ca3-85bc-ecdec4945a43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""A stored view whose SQL and masks change in one save: the mask goes because the new SQL no
longer reads what it hid. The rows stored before are the old definition's, unmasked, and no
reader is answered from them -- not between the build and its model being put in force, nor after
it, until the view is built again. The view is then computed from its new SQL where it can be, and
a view read from its stored rows alone is refused by name."""

# Requirements: REQ-1914, REQ-1922, REQ-2131

from __future__ import annotations

import pytest

from provisa.core.read_refusal import ReadRefused
from provisa.mv.models import MVDefinition, MVStatus
from provisa.security.masking import MaskingRule, MaskType
from tests.unit.test_redefined_view_refused import (  # noqa: F401 -- the fixture
    CUSTOMER_SQL,
    _store_alone,
    record,
)
from tests.unit.test_stored_view_readers import (  # noqa: F401 -- the fixture
    VIEW,
    _Model,
    model as readers,
)

pytestmark = pytest.mark.unit

#: The view as saved again: its name no longer read from the people it was before.
NOT_SENSITIVE = "SELECT id, 'public' AS customer_name FROM sales.people"
READ = "SELECT customer_name FROM sales.customer"
MASKED = [("XXX",), ("XXX",)]


def _masked(readers: _Model, monkeypatch) -> None:
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    monkeypatch.setattr(
        readers.state, "masking_rules", {(VIEW, "masked"): {"customer_name": (mask, "varchar")}}
    )


def _built(readers: _Model) -> None:
    """The model build's view steps: the view registered as saved, then every view lowered and its
    build's definition restated, all before its model is in force."""
    from provisa.api import app_rebuild

    app_rebuild.lower_view_sql(readers.state)


def _redefined(readers: _Model, mv: MVDefinition) -> None:
    """The save's build, up to its model being in force."""
    mv.semantic_sql = mv.sql = NOT_SENSITIVE
    _built(readers)


def _in_force(readers: _Model, monkeypatch, *, stored_alone: bool) -> None:
    """The new model put in force: no mask on the name, and the view's new SQL (a view read from
    its stored rows alone keeps reading them)."""
    from tests.sql_text import lower_to_catalog_physical

    state = readers.state
    monkeypatch.setattr(state, "masking_rules", {})
    if not stored_alone:
        body = lower_to_catalog_physical(NOT_SENSITIVE, state.view_context)
        state.view_sql_map = {**state.view_sql_map, "sales.customer": body}


async def test_a_view_computed_for_its_reader_is_not_answered_from_its_old_rows(
    readers, monkeypatch
) -> None:
    _masked(readers, monkeypatch)
    mv = readers.store("sales.customer", definition=CUSTOMER_SQL)
    _built(readers)
    assert await readers.sql("masked", READ) == MASKED

    _redefined(readers, mv)
    assert mv.status == MVStatus.STALE
    assert await readers.sql("masked", READ) == MASKED

    _in_force(readers, monkeypatch, stored_alone=False)
    assert await readers.sql("masked", READ) == [("public",), ("public",)]
    assert await readers.sql("analyst", READ) == [("public",), ("public",)]


async def test_a_view_read_from_its_stored_rows_alone_is_refused_until_built_again(
    readers, record, monkeypatch
) -> None:
    _masked(readers, monkeypatch)
    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, "stored")
    _built(readers)
    assert await readers.sql("masked", READ) == MASKED

    _redefined(readers, mv)
    for role in ("masked", "analyst"):
        with pytest.raises(ReadRefused) as refused:
            await readers.sql(role, READ)
        assert refused.value.code == "data.view_being_rebuilt"

    _in_force(readers, monkeypatch, stored_alone=True)
    for role in ("masked", "analyst"):
        with pytest.raises(ReadRefused) as refused:
            await readers.sql(role, READ)
        assert refused.value.code == "data.view_being_rebuilt"
