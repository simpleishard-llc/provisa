# Copyright (c) 2027 Kenneth Stott
# Canary: 6d0b0a0e-5a0f-4a52-9a3c-2f6b7f1f0c31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The metric check at the end of a configuration load reads the tables the load registered
(REQ-2438): it makes the entity views of the next build only for a metric those tables do not
compile, and the tags a source supplies for a table move its glossary refs once (REQ-1375).
Counted in statements, never in time."""

# Requirements: REQ-2438, REQ-1375, REQ-2281

from __future__ import annotations

import contextlib
import re

import pytest
from sqlalchemy import event, insert, select

from provisa.api.admin._metric_compile import MetricCheck
from provisa.compiler.metric_expand import (
    MetricNotCompiled,
    uncompiled_metrics,
    unresolved_metrics,
)
from provisa.core.config_loader import (
    _operators_own,
    apply_config,
    parse_config_dict,
    read_config_with_includes,
)
from provisa.core.models import DERIVED_SOURCE_ID, Metric, TagAssignment
from provisa.core.registration_tags import SuppliedTags, apply_supplied
from provisa.core.repositories import metric as metric_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    table_columns,
    tag_assignments,
)
from provisa.entities.served import VIEW_SCHEMA
from tests.unit.test_demo_class_grounding import (  # noqa: F401 - fixtures
    _REPO,
    demo_environment,
    launched,
    plane,
)

_CHURN = _REPO / "demo" / "named" / "churn"
_WRITES = re.compile(r"\s*(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


@contextlib.contextmanager
def _statements(db):
    """Every statement ``db`` sends while open."""
    sent: list[str] = []

    def seen(_conn, _cursor, statement, *_rest):
        sent.append(statement)

    event.listen(db.engine, "before_cursor_execute", seen)
    try:
        yield sent
    finally:
        event.remove(db.engine, "before_cursor_execute", seen)


async def _load_churn(db, monkeypatch) -> None:
    for name, value in demo_environment(_CHURN / "config.yaml").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_CHURN))
    async with db.acquire() as conn:
        declared = parse_config_dict(read_config_with_includes(_CHURN / "config.yaml"))
        await apply_config(declared, conn, contract_right=_operators_own)


@pytest.mark.parametrize("step", ["begin", "require"])
async def test_the_check_of_a_load_makes_no_entity_view(plane, monkeypatch, step):  # noqa: F811
    """The churn demo declares an entity, and metrics over two tables it registers."""
    await _load_churn(plane, monkeypatch)
    checked: list[list[str]] = []
    real = getattr(MetricCheck, step)

    async def counted(*args, **kwargs):
        with _statements(plane) as sent:
            try:
                return await real(*args, **kwargs)
            finally:
                checked.append(sent)

    monkeypatch.setattr(MetricCheck, step, counted)
    await _load_churn(plane, monkeypatch)
    (sent,) = checked
    assert [s for s in sent if _WRITES.match(s)] == []
    assert len(sent) <= 15


async def test_a_metric_over_an_entity_view_the_model_no_longer_declares_is_refused(plane):  # noqa: F811
    """The next build removes that view, registered though it is now."""
    async with plane.acquire() as conn:
        check = await MetricCheck.begin(conn)
        table_id = (
            await conn.execute_core(
                insert(registered_tables)
                .values(
                    source_id=DERIVED_SOURCE_ID,
                    domain_id="ontology",
                    schema_name=VIEW_SCHEMA,
                    table_name="entity_hub__ghost",
                    alias="ghost",
                )
                .returning(registered_tables.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id, column_name="hub_key", data_type="varchar", visible_to=[]
            )
        )
        await metric_repo.upsert(
            conn, Metric(name="ghosts", expression="COUNT(ghost.hub_key)", visible_to=["r"])
        )
        with pytest.raises(MetricNotCompiled, match="metric 'ghosts'.*ghost"):
            await check.require(conn, saved={"ghosts"})


@pytest.mark.parametrize(
    "expression, left",
    [
        ("SUM(orders.qty)", False),
        ("SUM(orders.missing)", True),
        ("SUM(nowhere.qty)", True),
        ("SUM(orders.qty) / SUM(refunds.amount)", False),
        ("SUM(orders.qty) / SUM(fees.id)", True),
        ("SUM(COALESCE(orders.qty, refunds.amount, parcels.weight))", False),
        ("SUM(COALESCE(refunds.amount, orders.qty, parcels.weight))", True),
        ("metric('sold') / metric('charged')", False),
        ("metric('sold') / metric('unjoined')", True),
        ("2 * metric('nobody')", False),
    ],
    ids=[
        "held",
        "column",
        "table",
        "related",
        "unrelated",
        "each-related-to-the-first",
        "one-not-related-to-the-first",
        "of-unrelated-facts",
        "of-a-fact-that-joins-an-unrelated-table",
        "refused-over-any-model",
    ],
)
def test_a_metric_is_left_to_the_build_only_for_what_the_tables_do_not_hold(expression, left):
    held = {
        "orders": ("id", "qty"),
        "refunds": ("order_id", "amount"),
        "parcels": ("order_id", "weight"),
        "fees": ("id",),
    }
    ids = {name: n for n, name in enumerate(held)}
    tables = [
        {"id": ids[name], "table_name": name, "columns": [{"column_name": c} for c in columns]}
        for name, columns in held.items()
    ]
    related = [
        {
            "source_table_id": ids[name],
            "target_table_id": ids["orders"],
            "source_column": "order_id",
            "target_column": "id",
        }
        for name in ("refunds", "parcels")
    ]
    metrics = {
        name: Metric(name=name, expression=said, visible_to=["r"])
        for name, said in {
            "m": expression,
            "sold": "SUM(orders.qty)",
            "charged": "COUNT(fees.id)",
            "unjoined": "SUM(fees.id - refunds.amount)",
        }.items()
    }
    assert unresolved_metrics(metrics, tables, related, only={"m"}) == ({"m"} if left else set())
    # What is left to the build is what these tables do not compile, but for an expression no
    # model compiles.
    broken = set(uncompiled_metrics(metrics, tables, related, only={"m"}))
    assert broken == ({"m"} if left or "nobody" in expression else set())


# --- the tags a source supplies ------------------------------------------------------------------


class _Undo(Exception):
    pass


async def _customers(conn) -> tuple[int, list[str]]:
    t = registered_tables
    table_id = (
        await conn.execute_core(select(t.c.id).where(t.c.table_name == "customers"))
    ).scalar_one()
    columns = await conn.execute_core(
        select(table_columns.c.column_name)
        .where(table_columns.c.table_id == table_id)
        .order_by(table_columns.c.id)
    )
    return table_id, [r.column_name for r in columns.fetchall()]


async def _ontology(conn) -> dict[str, list]:
    """The glossary and the tags as they stand."""
    g, r, t, a = glossary_terms.c, glossary_term_refs.c, registered_tables.c, tag_assignments.c
    return {
        name: sorted(tuple(row) for row in (await conn.execute_core(read)).fetchall())
        for name, read in {
            "terms": select(g.name, g.retired),
            "refs": select(r.table_id, r.column_name, g.name).join(
                glossary_terms, g.id == r.term_id
            ),
            "classes": select(t.table_name, g.name).join(glossary_terms, g.id == t.class_term_id),
            "tags": select(a.tag_id, a.object_key, a.tag_origin),
        }.items()
    }


async def test_each_supplied_tag_does_not_sync_the_glossary_again(plane, monkeypatch):  # noqa: F811
    await _load_churn(plane, monkeypatch)
    synced = {}
    async with plane.acquire() as conn:
        table_id, columns = await _customers(conn)
        assert len(columns) >= 4
        for count in (1, len(columns)):
            with contextlib.suppress(_Undo):
                async with conn.transaction():
                    with _statements(plane) as sent:
                        await apply_supplied(
                            conn,
                            table_id,
                            "churn",
                            SuppliedTags(columns={c: ("technical",) for c in columns[:count]}),
                            columns,
                        )
                    # What a sync reads once, whatever it moves: the table's own refs.
                    synced[count] = sum(
                        "glossary_term_refs.column_name, glossary_term_refs.term_id" in s
                        for s in sent
                    )
                    raise _Undo
    assert synced[1] > 0
    assert synced[len(columns)] == synced[1]


async def test_tags_supplied_together_leave_what_each_by_itself_leaves(plane, monkeypatch):  # noqa: F811
    await _load_churn(plane, monkeypatch)
    left = []
    async with plane.acquire() as conn:
        before = await _ontology(conn)
        table_id, columns = await _customers(conn)
        tags = {columns[1]: ("identifier",), columns[2]: ("technical",), columns[3]: ("technical",)}
        for together in (True, False):
            with contextlib.suppress(_Undo):
                async with conn.transaction():
                    if together:
                        await apply_supplied(
                            conn, table_id, "churn", SuppliedTags(columns=tags), columns
                        )
                    else:
                        for column, (tag_id,) in tags.items():
                            await tag_repo.assign_supplied_by_source(
                                conn,
                                TagAssignment(
                                    tag_id=tag_id,
                                    object_type="column",
                                    table_id=table_id,
                                    column_name=column,
                                ),
                            )
                    left.append(await _ontology(conn))
                    raise _Undo
    assert left[0] == left[1]
    assert left[0]["refs"] != before["refs"]
