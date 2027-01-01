# Copyright (c) 2026 Kenneth Stott
# Canary: 90d055ff-a35f-4d21-9db1-3a72ae04817d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The consequences gate (REQ-1969): one contract, three verdicts, a judgement per kind.

A save that touches nothing else is HARMLESS and saved. One that does is CONSEQUENTIAL, names each
affected object with its outcome, and is saved only on confirmation of exactly that list. One
something blocks is NOT_FEASIBLE and names it."""

# Requirements: REQ-1969, REQ-1918, REQ-020, REQ-2340, REQ-2411, REQ-2147, REQ-2219

from __future__ import annotations

import ast

import pytest
from sqlalchemy import insert, select, update

from provisa.channels import store as channel_store
from provisa.core.database import Database
from provisa.core.models import Column, Table
from provisa.core.repositories import integrity
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import role as role_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.consequences import (
    JUDGEMENTS,
    Change,
    Outcome,
    Verdict,
    assess,
)
from provisa.core.repositories.integrity import KINDS, ObjectRef
from provisa.core.schema_org import (
    creation_requests,
    domains,
    glossary_terms,
    metrics,
    registered_tables,
    relationships,
    roles,
    sources,
    table_columns,
)
from tests.unit.test_model_store_owns_writes import CONVERTED, MODEL_STORE, writes_in


def _table(name: str, *columns: str) -> Table:
    return Table(
        source_id="pg",
        domain_id="sales",
        schema_name="public",
        table_name=name,
        columns=[Column(name=c, visible_to=["analyst"], data_type="integer") for c in columns],
    )


async def _id(conn, name: str) -> int:
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
        )
    ).scalar_one()


async def _relate(conn, rel_id: str, source_column: str, target_column: str = "id") -> None:
    await conn.execute_core(
        insert(relationships).values(
            id=rel_id,
            relation_kind="identity",
            source_table_id=await _id(conn, "orders"),
            target_table_id=await _id(conn, "customers"),
            source_column=source_column,
            target_column=target_column,
            cardinality="many-to-one",
        )
    )


async def _relationship(conn, rel_id: str):
    return (
        await conn.execute_core(select(relationships).where(relationships.c.id == rel_id))
    ).one()


async def _live_columns(conn, name: str) -> list[str]:
    rows = await conn.execute_core(
        select(table_columns.c.column_name).where(
            table_columns.c.table_id == await _id(conn, name), table_columns.c.retired.is_(False)
        )
    )
    return sorted(r[0] for r in rows.fetchall())


@pytest.fixture
async def plane(control_plane) -> Database:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
        await table_repo.upsert(conn, _table("orders", "id", "customer_id", "region", "amount"))
        await table_repo.upsert(conn, _table("customers", "id", "region", "name"))
        await _relate(conn, "orders_customers", "customer_id")
    return db


async def _drop(conn, *columns: str):
    ref = ObjectRef("table", await _id(conn, "orders"))
    return await assess(conn, Change(ref, drops_columns=columns))


# --- the verdicts --------------------------------------------------------------------------------


async def test_dropping_a_column_nothing_refers_to_is_harmless(plane):
    async with plane.acquire() as conn:
        found = await _drop(conn, "amount")
    assert found.verdict is Verdict.HARMLESS
    assert found.passes(None)


async def test_dropping_a_join_column_is_consequential_and_lists_the_relationship(plane):
    async with plane.acquire() as conn:
        found = await _drop(conn, "customer_id")
    assert found.verdict is Verdict.CONSEQUENTIAL
    assert [(a.column, a.dependent.ref.id, a.outcome) for a in found.affected] == [
        ("customer_id", "orders_customers", Outcome.NEEDS_REVIEW)
    ]
    assert not found.passes(None)
    assert not found.passes("yes")
    assert found.passes(found.confirmation)


async def test_a_metric_on_the_column_makes_the_drop_not_feasible_whatever_is_confirmed(plane):
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(metrics).values(name="buyers", expression="COUNT(orders.customer_id)")
        )
        found = await _drop(conn, "customer_id")
    assert found.verdict is Verdict.NOT_FEASIBLE
    assert not found.passes(found.confirmation)
    # What blocks it is named; the relationship, which does not, is not.
    assert [d.ref.kind for d in found.by_column()["customer_id"]] == ["metric"]


async def test_deleting_a_table_a_relationship_joins_is_not_feasible(plane):
    async with plane.acquire() as conn:
        ref = ObjectRef("table", await _id(conn, "orders"))
        found = await assess(conn, Change(ref, deletes=True))
    assert found.verdict is Verdict.NOT_FEASIBLE
    assert [a.dependent.ref.id for a in found.affected] == ["orders_customers"]


async def test_a_request_held_on_another_does_not_block_its_deletion(plane):
    """REQ-2340: a column request held for a new role is part of the request for that role."""
    async with plane.acquire() as conn:
        role, columns = [
            await conn.insert_returning(
                creation_requests,
                {"request_type": kind, "capability": "c", "payload": {}, **more},
                returning="id",
            )
            for kind, more in (("role", {}), ("columns", {"status": "held"}))
        ]
        await conn.execute_core(
            update(creation_requests).where(creation_requests.c.id == columns).values(waits_on=role)
        )
        found = await assess(conn, Change(ObjectRef("creation_request", role), deletes=True))
        assert found.verdict is Verdict.HARMLESS
        with pytest.raises(NotImplementedError, match="creation_request"):
            await assess(conn, Change(ObjectRef("creation_request", role)))


async def test_a_channels_members_invitations_and_posts_do_not_block_its_deletion(plane):
    """REQ-2411: a channel's members, invitations and posts are the channel; they go with it."""
    async with plane.acquire() as conn:
        channel = await channel_store.create(conn, "deals", "ana")
        await channel_store.invite(conn, "deals", "ana", "bo")
        await channel_store.post(
            conn,
            "deals",
            "ana",
            question="open deals?",
            statement="SELECT 1",
            parameters=None,
            model_version=1,
        )
        found = await assess(conn, Change(ObjectRef("channel", channel), deletes=True))
        assert found.verdict is Verdict.HARMLESS
        with pytest.raises(NotImplementedError, match="channel"):
            await assess(conn, Change(ObjectRef("channel", channel)))


async def test_keeping_a_term_in_service_is_harmless_and_its_deletion_still_judged(plane):
    """REQ-2147: reviving a term the model deprecated takes nothing out of it; its deletion is
    judged as every kind's, and a term has no columns to drop."""
    async with plane.acquire() as conn:
        term = await conn.insert_returning(
            glossary_terms, {"name": "buyer", "deprecated": True}, returning="id"
        )
        kept = await assess(conn, Change(ObjectRef("glossary_term", term)))
        assert kept.verdict is Verdict.HARMLESS
        assert await glossary_repo.keep_in_service(conn, term)
        assert not (
            await conn.execute_core(
                select(glossary_terms.c.deprecated).where(glossary_terms.c.id == term)
            )
        ).scalar_one()
        deleted = await assess(conn, Change(ObjectRef("glossary_term", term), deletes=True))
        assert deleted.verdict is Verdict.HARMLESS
        with pytest.raises(NotImplementedError, match="glossary_term"):
            await assess(conn, Change(ObjectRef("glossary_term", term), drops_columns=("x",)))


async def test_setting_a_roles_default_lists_is_harmless_and_its_deletion_still_judged(plane):
    """REQ-2219: a role's default lists change with nothing taken out of it; its deletion is judged
    as every kind's, and a role has no columns to drop."""
    async with plane.acquire() as conn:
        await conn.execute_core(insert(roles).values(id="auditor", capabilities=[]))
        kept = await assess(conn, Change(ObjectRef("role", "auditor")))
        assert kept.verdict is Verdict.HARMLESS
        await role_repo.set_default_entitlements(conn, "auditor", {"agents": ["helper"]})
        assert (
            await conn.execute_core(
                select(roles.c.default_entitlements).where(roles.c.id == "auditor")
            )
        ).scalar_one() == {"agents": ["helper"]}
        deleted = await assess(conn, Change(ObjectRef("role", "auditor"), deletes=True))
        assert deleted.verdict is Verdict.HARMLESS
        with pytest.raises(NotImplementedError, match="role"):
            await assess(conn, Change(ObjectRef("role", "auditor"), drops_columns=("x",)))


async def test_a_kind_with_no_judgement_is_refused_by_name(plane):
    async with plane.acquire() as conn:
        with pytest.raises(LookupError, match="row_filter"):
            await assess(conn, Change(ObjectRef("row_filter", 1), deletes=True))


# --- the save ------------------------------------------------------------------------------------


async def test_a_confirmed_drop_is_saved_and_flags_exactly_the_listed_relationship(plane):
    """The acceptance scenario: a column a relationship is keyed on is deleted."""
    async with plane.acquire() as conn:
        await _relate(conn, "same_region", "region", "region")
        before = await _relationship(conn, "orders_customers")
        without = _table("orders", "id", "region", "amount")
        with pytest.raises(table_repo.ColumnDropRefused) as refused:
            await table_repo.upsert(conn, without)
        assert refused.value.assessment.verdict is Verdict.CONSEQUENTIAL
        assert "customer_id" in await _live_columns(conn, "orders")

        await table_repo.upsert(conn, without, confirmed=refused.value.assessment.confirmation)

        assert await _live_columns(conn, "orders") == ["amount", "id", "region"]
        after = await _relationship(conn, "orders_customers")
        assert (after.needs_review, after.retired) == (True, False)
        assert after.version == before.version + 1
        assert (await _relationship(conn, "same_region")).needs_review is False


async def test_a_list_that_grew_since_it_was_shown_is_not_confirmed_by_the_earlier_answer(plane):
    async with plane.acquire() as conn:
        shown = (await _drop(conn, "customer_id")).confirmation
        await _relate(conn, "orders_customers_again", "customer_id")
        with pytest.raises(table_repo.ColumnDropRefused):
            await table_repo.upsert(
                conn, _table("orders", "id", "region", "amount"), confirmed=shown
            )
        assert "customer_id" in await _live_columns(conn, "orders")
        assert (await _relationship(conn, "orders_customers")).needs_review is False


async def test_a_column_of_a_composite_key_is_a_join_column(plane):
    async with plane.acquire() as conn:
        await _relate(conn, "by_region", "customer_id,region", "id,region")
        found = await _drop(conn, "region")
    assert [a.dependent.ref.id for a in found.affected] == ["by_region"]


async def test_a_retired_relationship_is_not_listed(plane):
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(relationships)
            .where(relationships.c.id == "orders_customers")
            .values(retired=True)
        )
        orders = await _id(conn, "orders")
        assert await integrity.column_dependents(conn, orders, "customer_id") == []


# --- the guard -----------------------------------------------------------------------------------

#: The object kinds with no judgement yet. A ratchet: a kind leaves it when it gets one, and no
#: kind is added.
UNJUDGED = frozenset(KINDS) - frozenset(JUDGEMENTS)
UNJUDGED_EXPECTED: frozenset[str] = frozenset(
    {
        "access_review",
        "api_source",
        "catalog_publish",
        "column",
        "column_rule",
        "data_product_bid",
        "data_product_offer",
        "discovery_run",
        "entity",
        "entity_edge_exclusion",
        "entity_exclusion",
        "erd_layout",
        "event",
        "kafka_source",
        "materialized_view",
        "ontology_import",
        "ontology_item",
        "product_suggestion",
        "reference_document",
        "remote_registration",
        "role_assignment",
        "row_filter",
        "synthetic_dataset",
        "tag_assignment",
        "term_scan",
    }
)

#: The model store's writes of a model table that do not pass the gate yet, as
#: ``module.function``. A ratchet: it only shrinks.
UNGATED_EXPECTED: frozenset[str] = frozenset(
    {
        "calendar.upsert",
        "column_rule.delete",
        "column_rule.upsert",
        "data_product._set_status",
        "data_product.retire_due",
        "data_product.set_members",
        "data_product.upsert",
        "data_product_offer._store",
        "data_product_offer.delete_offer",
        "domain.discard",
        "domain.ensure",
        "domain.restore",
        "domain.upsert",
        "function.remove_all",
        "function.remove_system_grant",
        "function.save_webhook",
        "function.set_system_grant",
        "function.upsert_function",
        "function.upsert_webhook",
        "glossary._derive_class",
        "glossary._find_or_create_term",
        "glossary._ground",
        "glossary._mark_retired",
        "glossary._move_to_successor",
        "glossary._settle_terms",
        "glossary._sync_refs",
        "glossary._touch",
        "glossary.approve_term",
        "glossary.create_abstract_term",
        "glossary.deprecate_term",
        "glossary.draft_term_from_description",
        "glossary.ground_table",
        "glossary.rename_term",
        "glossary.restore_term",
        "glossary.set_calculation_method",
        "glossary.set_definition",
        "glossary.set_export_excluded",
        "glossary.set_iri",
        "glossary.unground_table",
        "glossary.upsert_declared_term",
        "metric._retire",
        "metric.restore",
        "metric.upsert",
        "model_names.freeze_aliases",
        "property_graph.insert",  # REQ-2515: it makes a new one and changes none
        "region.set_source_region",
        "region.set_table_region",
        "relationship._mark_referenced_key",
        "relationship.flag_for_review",
        "relationship.flag_stale",
        "relationship.insert_discovered",
        "relationship.remove_where",
        "relationship.restore",
        "relationship.seed",
        "relationship.set_code_resolver",
        "relationship.store_effective_names",
        "relationship.upsert",
        "relationship_kind.suggest_unstated",
        "retired_roles.drop_retired_role_ids",
        "rls.delete",
        "rls.set_why",
        "rls.upsert",
        "role.create",
        "role.discard",
        "role.update_definition",
        "role.upsert",
        "source.create",
        "source.discard",
        "source.remove_where",
        "source.rename",
        "source.restore",
        "source.save_row",
        "source.set_setup_outcomes",
        "source.set_withdrawn",
        "source.update_values",
        "source.upsert",
        "standard_roles.apply_tenancy_grants",
        "standard_roles.assert_standard_roles",
        "table.claim_source_tags",
        "table.discard",
        "table.register_seeded_tables",
        "table.remove_registrations",
        "table.restore",
        "table.restore_column",
        "table.save_column_row",
        "table.save_table_row",
        "table.set_clusters",
        "table.set_column_readers",
        "table.update_column_values",
        "table.update_values",
        "tag._set_technical_removed",
        "tag.restore",
        "tag.upsert",
    }
)

_GATE = {"admit_delete", "assess"}


def _ungated() -> frozenset[str]:
    """Every function of the model store that writes a model table and never asks the gate."""
    found: set[str] = set()
    for path in sorted(MODEL_STORE.glob("*.py")):
        source = path.read_text()
        for node in ast.parse(source).body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            text = ast.get_source_segment(source, node)
            assert text is not None
            if not any(writes_in(text, table) for table in CONVERTED):
                continue
            called = {
                c.func.id
                for c in ast.walk(node)
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
            }
            if not called & _GATE:
                found.add(f"{path.stem}.{node.name}")
    return frozenset(found)


def test_every_judged_kind_is_a_kind_of_object():
    assert set(JUDGEMENTS) <= set(KINDS)


def test_no_object_kind_is_added_without_a_judgement():
    assert UNJUDGED == UNJUDGED_EXPECTED


def test_no_save_path_is_added_that_does_not_pass_the_gate():
    assert _ungated() == UNGATED_EXPECTED
