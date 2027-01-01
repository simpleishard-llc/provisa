# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1d7c52-8a0e-4b96-9d43-c27e5b81f60a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A materialized view is judged as the table it is: by its own domain, column visibility, masks
and row rules. What it is built from is not its readers' to be judged by, and it is read from its
stored rows whatever their age. A plain view stores nothing, so its inputs' rules hold."""

# Requirements: REQ-086, REQ-603, REQ-1922, REQ-2224, REQ-2253

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.sql_types import JoinMeta
from provisa.core.models import READ_WAIT_NO_ROWS
from provisa.mv.models import MVStatus
from provisa.security import selected_domains
from provisa.security.masking import MaskingRule, MaskType
from tests.unit.test_stored_view_readers import (  # noqa: F401
    _CUSTOMER_SQL,
    _TOP_SQL,
    EVERY,
    PEOPLE,
    STORED,
    TOP,
    VIEW,
    model,
)

pytestmark = pytest.mark.unit

_VIEW = "sales.customer"
_READ = "SELECT id, customer_name FROM sales.customer"
_MASK = MaskingRule(mask_type=MaskType.constant, value="XXX")
languages = pytest.mark.parametrize("language", ["sql", "cypher"])


def _publish(model, monkeypatch, view: str = _VIEW, definition: str = _CUSTOMER_SQL):  # noqa: F811
    """``view`` declared materialized, as the model build registers one."""
    state = model.state
    mv = model.store(view, definition=definition)
    stored = mv.stored_table().sql(dialect="postgres")
    state.view_sql_map = {**state.view_sql_map, view: f"SELECT * FROM {stored}"}
    for name in ("stored_view_reads", "own_rules_views"):
        monkeypatch.setattr(state, name, {*getattr(state, name), view})
    return mv


def _mask_input(model, monkeypatch, role: str = "analyst") -> None:  # noqa: F811
    monkeypatch.setattr(
        model.state, "masking_rules", {(PEOPLE, role): {"name": (_MASK, "varchar")}}, raising=False
    )


async def _names(model, language: str, role: str, label: str = "customer"):  # noqa: F811
    if language == "cypher":
        return await model.cypher(role, label, "n.customerName AS name")
    return await model.sql(role, f"SELECT customer_name FROM sales.{label}")


@languages
async def test_a_mask_on_its_input_does_not_reach_its_reader(
    model,  # noqa: F811
    monkeypatch,
    language,
):
    _mask_input(model, monkeypatch)
    _publish(model, monkeypatch)
    assert await _names(model, language, "analyst") == [("Ada (stored)",), ("Bo (stored)",)]
    # The input itself is masked for the reader as ever.
    assert await model.sql("analyst", "SELECT name FROM sales.people") == [("XXX",), ("XXX",)]


async def test_a_plain_view_is_still_held_to_its_input(model, monkeypatch):  # noqa: F811
    _mask_input(model, monkeypatch)
    assert await model.sql("analyst", _READ) == [(7, "XXX"), (8, "XXX")]


@languages
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("status", list(MVStatus))
async def test_no_state_of_its_build_sends_a_read_to_its_inputs(
    model,  # noqa: F811
    monkeypatch,
    status,
    enabled,
    language,
):
    """Out of date, being rebuilt, held back or switched off: it answers from its stored rows."""
    mv = _publish(model, monkeypatch)
    mv.status, mv.enabled = status, enabled
    assert await _names(model, language, "analyst") == [("Ada (stored)",), ("Bo (stored)",)]


async def test_its_own_rules_hold(model, monkeypatch):  # noqa: F811
    _publish(model, monkeypatch)
    assert await model.sql("ruled", _READ) == [(7, "Ada (stored)")]
    assert await model.sql("masked", _READ) == [(7, "XXX"), (8, "XXX")]
    with pytest.raises(PermissionError, match="customer_name"):
        await model.sql("hidden", _READ)


@languages
async def test_a_plain_view_over_it_reads_its_stored_rows_under_its_rules(
    model,  # noqa: F811
    monkeypatch,
    language,
):
    _mask_input(model, monkeypatch)
    _publish(model, monkeypatch)
    assert await _names(model, language, "analyst", "top") == [("Ada (stored)",), ("Bo (stored)",)]


def _move_people(model, monkeypatch) -> None:  # noqa: F811
    """The input in a domain the readers do not reach, and whose columns they are not served."""
    from provisa.api.app import state

    tables = [
        {**t, "domain_id": "entities", "columns": [{**c, "visible_to": []} for c in t["columns"]]}
        if t["id"] == PEOPLE
        else t
        for t in state.tables
    ]
    monkeypatch.setattr(state, "tables", tables, raising=False)
    monkeypatch.setattr(state, "schema_build_cache", {"tables": tables}, raising=False)


@languages
async def test_a_reader_without_its_inputs_domain_reads_it(
    model,  # noqa: F811
    monkeypatch,
    language,
):
    _move_people(model, monkeypatch)
    _publish(model, monkeypatch)
    assert await _names(model, language, "analyst") == [("Ada (stored)",), ("Bo (stored)",)]
    with pytest.raises(PermissionError):
        await model.sql("analyst", "SELECT name FROM sales.people")


@languages
async def test_the_domain_filter_judges_it_and_not_its_inputs(
    model,  # noqa: F811
    monkeypatch,
    language,
):
    """REQ-2253: with its own domain selected and its input's not."""
    _publish(model, monkeypatch)
    tables = [{**t, "domain_id": "hr"} if t["id"] == PEOPLE else t for t in model.state.tables]
    monkeypatch.setattr(model.state, "tables", tables, raising=False)
    with selected_domains.within(frozenset({"sales"})):
        assert await _names(model, language, "analyst") == [("Ada (stored)",), ("Bo (stored)",)]
        with pytest.raises(PermissionError, match="outside the domains selected"):
            await model.sql("analyst", "SELECT name FROM sales.people")
    with selected_domains.within(frozenset({"hr"})):
        with pytest.raises(PermissionError, match="outside the domains selected"):
            await _names(model, language, "analyst")


def _relate(model, monkeypatch, source: int, target: int) -> None:  # noqa: F811
    """Register, for the analyst, the one relationship ``source``.id = ``target``.id."""
    ctx = model.state.contexts["analyst"]
    by_id = {meta.table_id: meta for meta in ctx.tables.values()}
    join = JoinMeta(
        source_column="id",
        target_column="id",
        source_column_type="integer",
        target_column_type="integer",
        target=by_id[target],
        cardinality="many-to-one",
    )
    monkeypatch.setattr(ctx, "joins", {(by_id[source].type_name, "related"): join})


async def test_it_is_joined_along_its_own_relationships(model, monkeypatch):  # noqa: F811
    """REQ-603: a registered view is its own table. A relationship of the table its key comes from
    is that table's; one registered on the view is the view's."""
    _publish(model, monkeypatch)
    _publish(model, monkeypatch, "sales.top", _TOP_SQL)
    joined = "SELECT c.id, t.customer_name FROM sales.customer c JOIN sales.top t ON t.id = c.id"
    _relate(model, monkeypatch, PEOPLE, TOP)
    with pytest.raises(PermissionError, match="no approved relationship"):
        await model.sql("analyst", joined)
    _relate(model, monkeypatch, VIEW, TOP)
    assert await model.sql("analyst", joined) == STORED


async def test_one_never_built_says_so(model, monkeypatch):  # noqa: F811
    from provisa.mv import view_rebuild

    mv = _publish(model, monkeypatch)
    mv.settled = mv.built = mv.recorded = None

    async def unrecorded(_state, mvs):
        return list(mvs)

    monkeypatch.setattr(view_rebuild, "settle", unrecorded)
    with pytest.raises(view_rebuild.ViewNotBuilt, match="has not been built yet"):
        await model.sql("analyst", _READ)


@pytest.mark.parametrize("read_wait", [READ_WAIT_NO_ROWS, None, 30])
async def test_one_never_built_is_let_through_only_to_answer_no_rows(
    model,  # noqa: F811
    monkeypatch,
    read_wait,
):
    """REQ-2224: its own setting, as any table's; the read then finds no rows (note_stored_views)."""
    from provisa.mv import view_rebuild
    from provisa.pgwire import _pipeline

    mv = _publish(model, monkeypatch)
    mv.settled = mv.built = mv.recorded = None

    async def unrecorded(_state, mvs):
        return list(mvs)

    async def tables(_state):
        return [SimpleNamespace(schema_name="sales", table_name="customer", read_wait=read_wait)]

    monkeypatch.setattr(view_rebuild, "settle", unrecorded)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", tables)
    if read_wait == READ_WAIT_NO_ROWS:
        plan = await _pipeline._govern_and_route(_READ, "analyst")
        assert plan.stored_views == (mv.id,)
    else:
        with pytest.raises(view_rebuild.ViewNotBuilt):
            await _pipeline._govern_and_route(_READ, "analyst")


async def test_nothing_of_a_plain_view_is_answered_as_stored(model):  # noqa: F811
    assert await model.sql("analyst", "SELECT id, customer_name FROM sales.top") == EVERY
    assert _TOP_SQL  # the view over the view, as the fixture registers it


async def test_a_right_on_it_alone_is_enough_to_read_it(model, monkeypatch):  # noqa: F811
    """What a reader is entitled to is asked of the view, and of nothing it is built from."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.mv.view_read import statement_as_read
    from provisa.pgwire import _pipeline

    asked = []
    real = _pipeline._entitlement_statement

    def kept(tree, gov, state):
        asked.append(gov)
        return real(tree, gov, state)

    monkeypatch.setattr(_pipeline, "_entitlement_statement", kept)
    _publish(model, monkeypatch)
    await model.sql("analyst", _READ)
    tree = sqlglot.parse_one(_READ, read="postgres")
    read = statement_as_read(tree, model.state.view_sql_map, model.state, asked[0])
    assert [t.name for t in read.find_all(exp.Table)] == ["customer"]


async def test_what_a_test_environment_builds_it_of_is_faked(model, monkeypatch):  # noqa: F811
    """REQ-1494: there every role reads its input's fake, the one its build reads as among them,
    so the stored rows it answers from hold no real value."""
    from provisa.core import region_admin
    from provisa.fakes import digest
    from provisa.fakes.read_sql import reads_fakes
    from provisa.mv.governed_build import _governed_plan

    fake = MaskingRule(mask_type=MaskType.fake, fake="hash()")
    faked = {(PEOPLE, role): {"name": (fake, "varchar")} for role in model.state.roles}
    monkeypatch.setattr(model.state, "masking_rules", faked, raising=False)
    monkeypatch.setattr(digest, "platform_key", lambda: b"k" * 32)
    monkeypatch.setattr(region_admin, "ROLE", "analyst")
    built = SimpleNamespace(
        semantic_sql=_CUSTOMER_SQL,
        join_pattern=None,
        id="v",
        view_table=None,
        view=None,
        bitemporal=None,
    )
    plan = await _governed_plan(model.state, built)
    assert reads_fakes(plan.physical_tree.sql(dialect="duckdb"))
