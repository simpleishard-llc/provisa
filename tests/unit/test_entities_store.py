# Copyright (c) 2026 Kenneth Stott
# Canary: 0dfd3840-2089-47a4-b97e-c5dc53f2bfd3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 ENTITIES DOMAIN and the entity model: the Entities domain exists in every org and is
an ordinary domain held by ordinary rights; an entity is created from a glossary term and shares
its name and definition; its normalization rules, aliases, exclusions and disclosure setting are
its own. A real control plane (embedded PostgreSQL) through the entities store."""

# Requirements: REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from provisa.core import domain_policy
from provisa.core.db import SEEDED_DOMAIN_IDS
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains
from provisa.entities import store
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.entities.normalize import UnknownRule
from provisa.security.rights import SYSTEM_DOMAINS


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


async def _term(conn, name: str, definition: str | None = "A party to a contract") -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition=definition, domains={ENTITIES_DOMAIN_ID}
    )


def test_the_entities_domain_is_seeded_and_kept():
    assert ENTITIES_DOMAIN_ID in SEEDED_DOMAIN_IDS
    assert ENTITIES_DOMAIN_ID in domain_policy.kept_domain_ids()
    assert ENTITIES_DOMAIN_ID not in domain_policy.system_domain_ids()


def test_the_entities_domain_is_held_by_ordinary_rights_not_a_capability():
    # Who may see or act in it is ordinary domain access: an org that does not want entities
    # grants nobody rights there.
    assert ENTITIES_DOMAIN_ID not in SYSTEM_DOMAINS


@pytest.mark.asyncio
async def test_a_fresh_org_holds_the_entities_domain(control_plane):
    async with _conn(control_plane) as conn:
        row = (
            await conn.execute_core(select(domains.c.id).where(domains.c.id == ENTITIES_DOMAIN_ID))
        ).fetchone()
    assert row is not None


@pytest.mark.asyncio
async def test_an_entity_shares_its_terms_name_and_definition(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        await store.create_entity(
            conn,
            term_id,
            rules=["lowercase", "trim"],
            disclosure="count",
            by="steward",
        )
        entity = await store.get_entity(conn, "party")
    assert entity is not None
    assert entity["name"] == "party"
    assert entity["term_id"] == term_id
    assert entity["definition"] == "A party to a contract"
    assert entity["rules"] == ["trim", "lowercase"]
    assert entity["disclosure"] == "count"
    assert entity["created_by"] == "steward"


@pytest.mark.asyncio
async def test_creating_an_entity_makes_its_tag_value_assignable(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _term(conn, "party"), by="steward")
        values = {p["value"] for p in await tag_repo.list_param_values(conn, "entity")}
    assert "party" in values


@pytest.mark.asyncio
async def test_entity_names_are_org_wide(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _term(conn, "party"), by="steward")
        other = await glossary_repo.create_abstract_term(
            conn, "party", definition="A celebration", domains={"meta"}
        )
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, other, by="steward")
    assert refused.value.code == "entity.name_taken"


@pytest.mark.asyncio
async def test_a_term_is_one_entity_at_most(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        await store.create_entity(conn, term_id, by="steward")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, by="steward")
    assert refused.value.code == "entity.name_taken"


@pytest.mark.asyncio
async def test_an_entity_needs_a_term_that_exists(control_plane):
    async with _conn(control_plane) as conn:
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, 987654, by="steward")
    assert refused.value.code == "entity.term_not_found"


@pytest.mark.asyncio
async def test_an_unknown_rule_or_disclosure_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        with pytest.raises(UnknownRule):
            await store.create_entity(conn, term_id, rules=["soundex"], by="steward")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, disclosure="sometimes", by="steward")
    assert refused.value.code == "entity.bad_disclosure"


@pytest.mark.asyncio
async def test_settings_change_after_creation(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _term(conn, "party"), by="steward")
        await store.update_entity(conn, "party", rules=["lowercase"], disclosure="hidden")
        entity = await store.get_entity(conn, "party")
    assert entity is not None
    assert entity["rules"] == ["lowercase"]
    assert entity["disclosure"] == "hidden"


@pytest.mark.asyncio
async def test_aliases_and_negative_aliases_are_stored_normalized(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn, await _term(conn, "party"), rules=["trim", "lowercase"], by="steward"
        )
        await store.add_alias(conn, "party", " BOB@x.com", canonical="Robert@X.com", by="s")
        await store.add_negative_alias(conn, "party", "NOREPLY@x.com", reason="system", by="s")
        aliases = await store.aliases(conn, "party")
    assert {(a["alias"], a["canonical"], a["negative"]) for a in aliases} == {
        ("bob@x.com", "robert@x.com", False),
        ("noreply@x.com", None, True),
    }


@pytest.mark.asyncio
async def test_exclusions_need_a_reason_are_reversible_and_never_deleted(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _term(conn, "party"), by="steward")
        with pytest.raises(EntityRefused) as refused:
            await store.exclude(conn, "party", "k1", reason="  ", by="steward")
        assert refused.value.code == "entity.reason_required"
        ex = await store.exclude(
            conn,
            "party",
            "k1",
            domain_id="sales",
            table_name="customers",
            column_name="email",
            raw_value="bob@x.com",
            reason="different Bob",
            by="steward",
        )
        assert [e["id"] for e in await store.active_exclusions(conn, "party")] == [ex]
        await store.reverse_exclusion(conn, ex, reason="same Bob after all", by="steward")
        assert await store.active_exclusions(conn, "party") == []
        kept = await store.exclusions(conn, "party")
    assert len(kept) == 1
    assert kept[0]["reversed"] is True
    assert kept[0]["reversal_reason"] == "same Bob after all"


@pytest.mark.asyncio
async def test_column_rules_add_formatting_only(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _term(conn, "party"), by="steward")
        with pytest.raises(UnknownRule):
            await store.set_column_rules(conn, "customers", "email", ["lowercase"])
        await store.set_column_rules(conn, "customers", "email", ["strip_punctuation"])
        assert await store.column_rules(conn) == {("customers", "email"): ["strip_punctuation"]}


@pytest.mark.asyncio
async def test_a_build_reads_each_entity_with_its_sources_rules_and_active_exclusions(
    control_plane,
):
    from sqlalchemy import insert

    from provisa.core.schema_org import registered_tables, sources, tag_assignments
    from provisa.entities.build import Exclusion, SourceColumn
    from provisa.entities.plans import load_plans

    async with _conn(control_plane) as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="crm"))
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg", domain_id="crm", schema_name="public", table_name="customers"
            )
        )
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "customers")
            )
        ).scalar_one()
        await conn.execute_core(
            insert(tag_assignments).values(
                tag_id="entity:party",
                base_tag_id="entity",
                object_type="column",
                table_id=table_id,
                column_name="email",
                object_key=f"column:{table_id}:email",
            )
        )
        await store.create_entity(
            conn, await _term(conn, "party"), rules=["lowercase"], by="steward"
        )
        await store.set_column_rules(conn, "customers", "email", ["trim"])
        kept = await store.exclude(conn, "party", "k1", reason="wrong", by="s")
        gone = await store.exclude(conn, "party", "k2", reason="wrong", by="s")
        await store.reverse_exclusion(conn, gone, reason="right after all", by="s")
        assert kept != gone

        async def _ref(c: dict) -> str:
            return f"pg.{c['schema_name']}.{c['table_name']}"

        [plan] = await load_plans(conn, _ref)
    assert plan.entity.name == "party"
    assert plan.entity.rules == ("lowercase",)
    assert plan.sources == [
        SourceColumn("crm", "customers", "pg.public.customers", "email", ("trim",))
    ]
    assert [(t.table_id, t.source_id, t.schema_name) for t in plan.tagged] == [
        (table_id, "pg", "public")
    ]
    assert plan.exclusions == [Exclusion(hub_key="k1")]
    assert plan.domains == {"crm"}


@pytest.mark.asyncio
async def test_fuzzy_matching_and_most_recent_survivorship_are_stored(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn,
            await _term(conn, "party"),
            survivorship="most_recent",
            fuzzy_threshold=0.85,
            by="steward",
        )
        built = await store.entity_for_build(conn, "party")
        assert (built.survivorship, built.fuzzy_threshold) == ("most_recent", 0.85)
        await store.update_entity(conn, "party", no_fuzzy=True)
        assert (await store.entity_for_build(conn, "party")).fuzzy_threshold is None


@pytest.mark.asyncio
async def test_a_fuzzy_threshold_outside_zero_and_one_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        for bad in (0.0, 1.0, 1.5):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, fuzzy_threshold=bad, by="steward")
            assert refused.value.code == "entity.bad_fuzzy_threshold"


@pytest.mark.asyncio
async def test_a_term_that_is_an_entity_cannot_be_renamed(control_plane):
    # REQ-2281 (amended 2026-11-30): the refusal names the entity.
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        await store.create_entity(conn, term_id, by="steward")
        with pytest.raises(glossary_repo.TermIsEntity) as refused:
            await glossary_repo.rename_term(conn, term_id, "counterparty")
        assert refused.value.code == "glossary.term_is_entity"
        assert refused.value.entity == "party"
        assert "party" in str(refused.value)
        other = await _term(conn, "vessel")
        assert await glossary_repo.rename_term(conn, other, "ship") is True
