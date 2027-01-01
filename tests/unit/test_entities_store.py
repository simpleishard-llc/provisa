# Copyright (c) 2026 Kenneth Stott
# Canary: 0dfd3840-2089-47a4-b97e-c5dc53f2bfd3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 ENTITIES DOMAIN and the entity model: the Entities domain exists in every org and is
an ordinary domain held by ordinary rights; an entity is created from a glossary term with a name
or identifier grounding and shares its name and definition; its sources are its term's groundings
(and those of every term that is a kind of it), each with a confirmed role; the last name or
identifier grounding of an entity's term cannot be removed; its normalization rules, canonical
sources, aliases, exclusions and disclosure setting are its own. A real control plane (embedded
PostgreSQL) through the entities store."""

# Requirements: REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlglot import exp
from sqlalchemy import select

from provisa.core import domain_policy
from provisa.core.db import SEEDED_DOMAIN_IDS
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import domains
from provisa.entities import groundings, store
from provisa.entities.model import (
    DEFAULT_BLOCK_SIZE_LIMIT,
    DEFAULT_HUB_SIZE_LIMIT,
    ENTITIES_DOMAIN_ID,
    EntityRefused,
)
from provisa.entities.normalize import UnknownRule
from provisa.entities.plans import load_plans
from provisa.security.rights import SYSTEM_DOMAINS


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


async def _term(conn, name: str, definition: str | None = "A party to a contract") -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition=definition, domains={ENTITIES_DOMAIN_ID}
    )


async def _table(conn, table: str = "customers", columns=(("email", "varchar"),), **keys) -> int:
    """A registered table of domain crm with ``columns`` (name, type)."""
    from sqlalchemy import insert

    from provisa.core.schema_org import registered_tables, sources, table_columns

    if (await conn.execute_core(select(sources.c.id).where(sources.c.id == "pg"))).first() is None:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    if (await conn.execute_core(select(domains.c.id).where(domains.c.id == "crm"))).first() is None:
        await conn.execute_core(insert(domains).values(id="crm"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "crm", "schema_name": "public", "table_name": table},
        returning="id",
    )
    for name, data_type in columns:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                column_name=name,
                data_type=data_type,
                is_primary_key=keys.get(name) == "primary",
            )
        )
    return table_id


async def _ground(conn, term_id: int, table_id: int, column: str) -> None:
    from sqlalchemy import insert

    from provisa.core.schema_org import glossary_term_refs

    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )


async def _entity_term(conn, name: str = "party", role: str = "name", key_space=None) -> int:
    """A term grounded to customers.email in ``role``: what an entity is created from. The table
    declares its key, which locates its rows (REQ-2281 amended 2026-12-02)."""
    term_id = await _term(conn, name)
    table_id = await _table(
        conn, f"{name}_customers", (("id", "integer"), ("email", "varchar")), id="primary"
    )
    await _ground(conn, term_id, table_id, "email")
    await groundings.confirm_role(
        conn,
        table_id,
        "email",
        role=role,
        key_space=key_space,
        by="steward",
    )
    return term_id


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
        term_id = await _entity_term(conn)
        await store.create_entity(
            conn,
            term_id,
            normalization={
                "name": ["fold_name", "trim"],
                "identifier": {"tax_id": ["digits_only"]},
            },
            disclosure="count",
            by="steward",
        )
        entity = await store.get_entity(conn, "party")
    assert entity is not None
    assert entity["name"] == "party"
    assert entity["term_id"] == term_id
    assert entity["definition"] == "A party to a contract"
    assert entity["normalization"] == {
        "name": ["trim", "fold_name"],
        "identifier": {"tax_id": ["digits_only"]},
    }
    assert (entity["canonical"], entity["closed"]) == ([], False)
    assert entity["disclosure"] == "count"
    assert entity["created_by"] == "steward"


@pytest.mark.asyncio
async def test_a_term_with_no_name_or_identifier_grounding_is_refused_by_name(control_plane):
    async with _conn(control_plane) as conn:
        bare = await _term(conn, "vessel")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, bare, by="steward")
        assert refused.value.code == "entity.term_without_name_or_identifier"
        assert refused.value.params["term"] == "vessel"
        # There is no surrogate role (REQ-2281 amended 2026-12-02), and no grounding is an
        # attribute (amended 2026-12-07, ATTRIBUTES FROM THE TERM): confirming one is refused by
        # name.
        with pytest.raises(EntityRefused) as refused:
            await _entity_term(conn, "cargo", role="surrogate")
        assert refused.value.code == "entity.no_surrogate"
        with pytest.raises(EntityRefused) as refused:
            await _entity_term(conn, "freight", role="attribute", key_space="email")
        assert refused.value.code == "entity.attribute_role_superseded"
        # An unconfirmed grounding is no source either.
        unconfirmed = await _term(conn, "port")
        await _ground(conn, unconfirmed, await _table(conn, "ports"), "email")
        with pytest.raises(EntityRefused):
            await store.create_entity(conn, unconfirmed, by="steward")


@pytest.mark.asyncio
async def test_creating_an_entity_adds_no_tag_value(control_plane):
    # REQ-2281 (amended 2026-12-01): the entity:<name> column tag no longer declares sources, so
    # an entity adds nothing to its closed value list.
    from provisa.core.repositories import tag as tag_repo

    async with _conn(control_plane) as conn:
        before = {p["value"] for p in await tag_repo.list_param_values(conn, "entity")}
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        after = {p["value"] for p in await tag_repo.list_param_values(conn, "entity")}
    assert after == before


@pytest.mark.asyncio
async def test_entity_names_are_org_wide(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        other = await glossary_repo.create_abstract_term(
            conn, "party", definition="A celebration", domains={"meta"}
        )
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, other, by="steward")
    assert refused.value.code == "entity.name_taken"


@pytest.mark.asyncio
async def test_a_term_is_one_entity_at_most(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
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
        term_id = await _entity_term(conn)
        with pytest.raises(UnknownRule):
            await store.create_entity(
                conn, term_id, normalization={"name": ["soundex"]}, by="steward"
            )
        with pytest.raises(UnknownRule) as conflicting:
            await store.create_entity(
                conn, term_id, normalization={"name": ["lowercase", "uppercase"]}, by="steward"
            )
        assert conflicting.value.code == "entity.conflicting_rules"
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, disclosure="sometimes", by="steward")
    assert refused.value.code == "entity.bad_disclosure"


@pytest.mark.asyncio
async def test_settings_change_after_creation(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        await store.update_entity(
            conn, "party", normalization={"name": ["lowercase"]}, disclosure="hidden"
        )
        entity = await store.get_entity(conn, "party")
    assert entity is not None
    assert entity["normalization"] == {"name": ["lowercase"], "identifier": {}}
    assert entity["disclosure"] == "hidden"


@pytest.mark.asyncio
async def test_aliases_are_kept_as_written_and_folded_as_names_when_read(control_plane):
    """REQ-2281 (amended 2026-12-04, AN ALIAS KEEPS ITS OWN TEXT)."""
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        await store.add_alias(conn, "party", " Alphabet Inc.", canonical="GOOGLE LLC", by="s")
        await store.add_negative_alias(conn, "party", "Unknown, Ltd", reason="placeholder", by="s")
        aliases = await store.aliases(conn, "party")
        built = await store.entity_for_build(conn, "party")
    assert {(a["alias"], a["canonical"], a["negative"]) for a in aliases} == {
        (" Alphabet Inc.", "GOOGLE LLC", False),
        ("Unknown, Ltd", None, True),
    }
    assert built.aliases == {"alphabet": "google"}
    assert built.negative_aliases == frozenset({"unknown"})


@pytest.mark.asyncio
async def test_a_name_rule_change_refolds_every_alias_without_re_entry(control_plane):
    """REQ-2281 (amended 2026-12-04): an alias written under one fold reads under the entity's
    current name rules, so the accented canonical name folds as the new rules fold it."""
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn, await _entity_term(conn), normalization={"name": ["trim", "lowercase"]}, by="s"
        )
        await store.add_alias(
            conn, "party", "SG", canonical="Soci\u00e9t\u00e9 G\u00e9n\u00e9rale", by="s"
        )
        await store.add_negative_alias(conn, "party", "N/A", reason="placeholder", by="s")
        before = await store.entity_for_build(conn, "party")
        await store.update_entity(conn, "party", normalization={"name": ["trim", "fold_name"]})
        after = await store.entity_for_build(conn, "party")
    assert before.aliases == {"sg": "soci\u00e9t\u00e9 g\u00e9n\u00e9rale"}
    assert before.negative_aliases == frozenset({"n/a"})
    assert after.aliases == {"sg": "societe generale"}
    assert after.negative_aliases == frozenset({"na"})


@pytest.mark.asyncio
async def test_writing_an_alias_again_replaces_it_under_the_current_fold(control_plane):
    """An alias written again after a rule change replaces the row of its old fold: one alias."""
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn, await _entity_term(conn), normalization={"name": ["lowercase"]}, by="s"
        )
        await store.add_alias(conn, "party", "Soci\u00e9t\u00e9", canonical="SG Group", by="s")
        await store.update_entity(conn, "party", normalization={"name": ["trim", "fold_name"]})
        await store.add_alias(conn, "party", "Societe", canonical="SG Holdings", by="s")
        listed = await store.aliases(conn, "party")
        built = await store.entity_for_build(conn, "party")
        assert await store.remove_alias(conn, "party", "Societe")
        assert await store.aliases(conn, "party") == []
    assert [(a["alias"], a["canonical"]) for a in listed] == [("Societe", "SG Holdings")]
    assert built.aliases == {"societe": "sg holdings"}


@pytest.mark.asyncio
async def test_aliases_written_apart_that_now_fold_together_must_agree(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn, await _entity_term(conn), normalization={"name": ["lowercase"]}, by="s"
        )
        await store.add_alias(conn, "party", "Acme, Inc", canonical="Acme", by="s")
        await store.add_alias(conn, "party", "acme inc", canonical="Zenith", by="s")
        await store.update_entity(conn, "party", normalization={"name": ["trim", "fold_name"]})
        with pytest.raises(EntityRefused) as refused:
            await store.entity_for_build(conn, "party")
    assert refused.value.code == "entity.aliases_fold_together"
    told = refused.value.told.params  # type: ignore[attr-defined]
    assert {told["alias"], told["other"]} == {"Acme, Inc", "acme inc"}
    assert "acme" not in f"{refused.value} {refused.value.params}".lower()


@pytest.mark.asyncio
async def test_an_alias_stored_without_its_own_text_is_refused_by_name(control_plane):
    """A row stored before aliases kept their own text has nothing to fold: refused by name, and
    removed by the name the refusal gives it."""
    from sqlalchemy import insert

    from provisa.core.schema_org import entity_aliases

    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        await conn.execute_core(
            insert(entity_aliases).values(
                entity="party", alias="bobby", canonical="robert", negative=False
            )
        )
        with pytest.raises(EntityRefused) as refused:
            await store.entity_for_build(conn, "party")
        with pytest.raises(EntityRefused):
            await store.aliases(conn, "party")
        assert await store.remove_alias(conn, "party", "bobby")
        assert (await store.entity_for_build(conn, "party")).aliases == {}
    assert refused.value.code == "entity.alias_without_text"
    assert refused.value.told.params["aliases"] == "bobby"  # type: ignore[attr-defined]
    assert "bobby" not in f"{refused.value} {refused.value.params}"


@pytest.mark.asyncio
async def test_exclusions_need_a_reason_are_reversible_and_never_deleted(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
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
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        with pytest.raises(UnknownRule):
            await store.set_column_rules(conn, "customers", "email", ["lowercase"])
        await store.set_column_rules(conn, "customers", "email", ["strip_punctuation"])
        assert await store.column_rules(conn) == {("customers", "email"): ["strip_punctuation"]}


@pytest.mark.asyncio
async def test_a_build_reads_each_entity_with_its_groundings_rules_and_active_exclusions(
    control_plane,
):
    from provisa.entities.build import Exclusion, Grounding
    from provisa.entities.plans import load_plans

    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn, role="identifier", key_space="email_address")
        await store.create_entity(conn, term_id, by="steward")
        await store.set_column_rules(conn, "party_customers", "email", ["trim"])
        kept = await store.exclude(conn, "party", "k1", reason="wrong", by="s")
        gone = await store.exclude(conn, "party", "k2", reason="wrong", by="s")
        await store.reverse_exclusion(conn, gone, reason="right after all", by="s")
        assert kept != gone

        async def _ref(c: dict) -> exp.Table:
            return exp.table_(c["table_name"], db=c["schema_name"], catalog="pg")

        [plan] = await load_plans(conn, _ref)
    assert plan.entity.name == "party"
    assert plan.groundings == [
        Grounding(
            "crm",
            "party_customers",
            exp.table_("party_customers", db="public", catalog="pg"),
            "email",
            "identifier",
            "email_address",
            ("trim",),
            key_columns=("id",),
        )
    ]
    assert [(g.source_id, g.schema_name) for g in plan.grounded] == [("pg", "public")]
    assert plan.exclusions == [Exclusion(hub_key="k1")]
    assert plan.domains == {"crm"}
    assert plan.broader == ()


@pytest.mark.asyncio
async def test_fuzzy_matching_and_most_recent_survivorship_are_stored(control_plane):
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn,
            await _entity_term(conn),
            survivorship="most_recent",
            fuzzy_threshold=0.85,
            by="steward",
        )
        built = await store.entity_for_build(conn, "party")
        assert (built.survivorship, built.fuzzy_threshold) == ("most_recent", 0.85)
        await store.update_entity(conn, "party", no_fuzzy=True)
        assert (await store.entity_for_build(conn, "party")).fuzzy_threshold is None


@pytest.mark.asyncio
async def test_the_name_frequency_threshold_is_stored_and_cleared(control_plane):
    # REQ-2372: the entity's threshold, read by the build.
    async with _conn(control_plane) as conn:
        await store.create_entity(
            conn, await _entity_term(conn), name_frequency_threshold=0.02, by="steward"
        )
        assert (await store.entity_for_build(conn, "party")).name_frequency_threshold == 0.02
        await store.update_entity(conn, "party", name_frequency_threshold=0.05)
        assert (await store.entity_for_build(conn, "party")).name_frequency_threshold == 0.05
        await store.update_entity(conn, "party", no_name_frequency=True)
        assert (await store.entity_for_build(conn, "party")).name_frequency_threshold is None


@pytest.mark.asyncio
async def test_a_name_frequency_threshold_outside_zero_and_one_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        for bad in (0.0, 1.0, 1.5):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, name_frequency_threshold=bad, by="steward")
            assert refused.value.code == "entity.bad_name_frequency_threshold"


@pytest.mark.asyncio
async def test_the_blocking_keys_and_block_size_limit_are_stored_and_reset(control_plane):
    # REQ-2374: none declared is the roles' defaults; the limit is the design's until set.
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        built = await store.entity_for_build(conn, "party")
        assert (built.blocking_keys, built.block_size_limit) == (None, DEFAULT_BLOCK_SIZE_LIMIT)
        await store.update_entity(
            conn, "party", blocking_keys=["first_token", "prefix:4"], block_size_limit=250
        )
        built = await store.entity_for_build(conn, "party")
        assert (built.blocking_keys, built.block_size_limit) == (("first_token", "prefix:4"), 250)
        await store.update_entity(conn, "party", default_blocking=True)
        built = await store.entity_for_build(conn, "party")
        assert (built.blocking_keys, built.block_size_limit) == (None, 250)


@pytest.mark.asyncio
async def test_an_unknown_blocking_key_or_a_bad_limit_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        for keys, code in (
            (["soundex"], "entity.bad_blocking_key"),
            ([], "entity.no_blocking_keys"),
        ):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, blocking_keys=keys, by="steward")
            assert refused.value.code == code
        for bad in (0, 1, True):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, block_size_limit=bad, by="steward")
            assert refused.value.code == "entity.bad_block_size_limit"


@pytest.mark.asyncio
async def test_the_hub_size_limit_is_stored_and_a_bad_one_refused(control_plane):
    # REQ-2375: the design's until set.
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        for bad in (0, 1, True):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, hub_size_limit=bad, by="steward")
            assert refused.value.code == "entity.bad_hub_size_limit"
        await store.create_entity(conn, term_id, by="steward")
        built = await store.entity_for_build(conn, "party")
        assert built.hub_size_limit == DEFAULT_HUB_SIZE_LIMIT
        await store.update_entity(conn, "party", hub_size_limit=25)
        assert (await store.entity_for_build(conn, "party")).hub_size_limit == 25


async def _table_node(row: dict) -> exp.Table:
    return exp.table_(row["table_name"], db="src")


@pytest.mark.asyncio
async def test_a_held_hub_row_is_decided_and_the_choice_changed(control_plane):
    # REQ-2375: a build is given the released ones; one kept apart is held as an undecided one is.
    async with _conn(control_plane) as conn:
        await store.create_entity(conn, await _entity_term(conn), by="steward")
        assert await store.released(conn, "party") == ()
        await store.decide_held(conn, "party", "k2", "release", by="ann")
        await store.decide_held(conn, "party", "k1", "apart", by="ann")
        assert await store.released(conn, "party") == ("k2",)
        await store.decide_held(conn, "party", "k1", "release", by="bo")
        await store.decide_held(conn, "party", "k2", "apart", by="bo")
        assert await store.released(conn, "party") == ("k1",)
        [plan] = await load_plans(conn, _table_node)
        assert plan.released == ("k1",)
        assert await store.held_decisions(conn) == {
            ("party", "k1"): {"decision": "release", "decided_by": "bo"},
            ("party", "k2"): {"decision": "apart", "decided_by": "bo"},
        }
        for name, decision, code in (
            ("party", "merge", "entity.bad_held_decision"),
            ("nobody", "release", "entity.not_found"),
        ):
            with pytest.raises(EntityRefused) as refused:
                await store.decide_held(conn, name, "k1", decision, by="ann")
            assert refused.value.code == code


@pytest.mark.asyncio
async def test_a_fuzzy_threshold_outside_zero_and_one_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        for bad in (0.0, 1.0, 1.5):
            with pytest.raises(EntityRefused) as refused:
                await store.create_entity(conn, term_id, fuzzy_threshold=bad, by="steward")
            assert refused.value.code == "entity.bad_fuzzy_threshold"


@pytest.mark.asyncio
async def test_a_term_that_is_an_entity_cannot_be_renamed(control_plane):
    # REQ-2281 (amended 2026-11-30): the refusal names the entity.
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        with pytest.raises(glossary_repo.TermIsEntity) as refused:
            await glossary_repo.rename_term(conn, term_id, "counterparty")
        assert refused.value.code == "glossary.term_is_entity"
        assert refused.value.entity == "party"
        assert "party" in str(refused.value)
        other = await _term(conn, "vessel")
        assert await glossary_repo.rename_term(conn, other, "ship") is True


# -- groundings and their roles (REQ-2281, amended 2026-12-01) -------------------------------------


@pytest.mark.asyncio
async def test_the_last_name_or_identifier_grounding_cannot_be_removed_while_an_entity(
    control_plane,
):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        [only] = await groundings.term_groundings(conn, [term_id])
        for attempt in (
            groundings.remove_role(conn, only["table_id"], "email", by="s"),
            groundings.refuse_last_grounding(conn, only["table_id"], "email"),
            groundings.confirm_role(
                conn,
                only["table_id"],
                "email",
                role="alias",
                key_space=None,
                by="s",
            ),
        ):
            with pytest.raises(EntityRefused) as refused:
                await attempt
            assert refused.value.code == "entity.last_grounding"
            assert refused.value.params["entity"] == "party"
        # A second name grounding: the first may go.
        other = await _table(conn, "vendors", (("vname", "varchar"),))
        await _ground(conn, term_id, other, "vname")
        await groundings.confirm_role(conn, other, "vname", role="name", key_space=None, by="s")
        assert await groundings.remove_role(conn, only["table_id"], "email", by="s") is True


@pytest.mark.asyncio
async def test_a_role_is_checked_and_there_is_no_surrogate_role(control_plane):
    # REQ-2281 (amended 2026-12-02, supersedes the surrogate grounding role): the roles are name,
    # identifier, alias and authoritative key; the attribute role is superseded (amended
    # 2026-12-07). The surrogate role is refused by name, and an integer key column
    # is never a grounding in any of them (amended 2026-12-03: only as a keyed entity's
    # authoritative key, test_entities_keyed_store); an identifier names its kind, normalized.
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        table_id = await _table(
            conn, "customers", (("id", "integer"), ("tier", "varchar")), id="primary"
        )
        await _ground(conn, term_id, table_id, "id")
        await _ground(conn, term_id, table_id, "tier")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "id", role="surrogate", key_space=None, by="s"
            )
        assert refused.value.code == "entity.no_surrogate"
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn,
                table_id,
                "id",
                role="identifier",
                key_space="id_code",
                by="s",
            )
        assert (refused.value.code, refused.value.params) == (
            "entity.integer_key",
            {"column": "id"},
        )
        for bad, code in (
            ({"role": "label", "key_space": None}, "entity.bad_role"),
            ({"role": "surrogate", "key_space": None}, "entity.no_surrogate"),
            ({"role": "name", "key_space": "x"}, "entity.bad_key_space"),
            ({"role": "identifier", "key_space": None}, "entity.identifier_without_kind"),
            ({"role": "identifier", "key_space": "Tax ID"}, "entity.bad_identifier_kind"),
            ({"role": "attribute", "key_space": "tier"}, "entity.attribute_role_superseded"),
        ):
            with pytest.raises(EntityRefused) as refused:
                await groundings.confirm_role(conn, table_id, "tier", **bad, by="s")
            assert refused.value.code == code
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "nope", role="name", key_space=None, by="s"
            )
        assert refused.value.code == "entity.not_grounded"
        rows = {g["column_name"]: g for g in await groundings.term_groundings(conn, [term_id])}
    assert rows["id"]["role"] is None
    assert rows["tier"]["role"] is None


@pytest.mark.asyncio
async def test_a_stored_surrogate_grounding_is_read_as_unconfirmed_and_feeds_no_build(
    control_plane,
):
    # REQ-2281 (amended 2026-12-02): V1 adds no migration, so a grounding stored with the retired
    # surrogate role before the amendment stays in the store; it is read as unconfirmed, so it is
    # no source and no build reads it.
    from sqlalchemy import insert

    from provisa.core.schema_org import entity_groundings

    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        table_id = await _table(
            conn, "ledger", (("id", "integer"), ("party_ref", "varchar")), id="primary"
        )
        await _ground(conn, term_id, table_id, "party_ref")
        await conn.execute_core(
            insert(entity_groundings).values(
                table_id=table_id,
                column_name="party_ref",
                term_id=term_id,
                role="surrogate",
                key_space=None,
            )
        )
        rows = {g["column_name"]: g for g in await groundings.term_groundings(conn, [term_id])}
        sources = {
            (s["table_name"], s["column_name"]) for s in await groundings.entity_sources(conn)
        }
    assert (rows["party_ref"]["role"], rows["party_ref"]["key_space"]) == (None, None)
    assert sources == {("party_customers", "email")}


@pytest.mark.asyncio
async def test_a_text_grounding_of_a_narrower_term_makes_the_broader_term_an_entity(control_plane):
    # REQ-2281 (amended 2026-12-01): an entity's sources are its term's groundings and those of
    # every term that is a kind of it, so a name grounded on its narrower Class is its text
    # grounding.
    from sqlalchemy import insert

    from provisa.core.schema_org import glossary_term_edges

    async with _conn(control_plane) as conn:
        party = await _term(conn, "party")
        customer = await _entity_term(conn, "customer")
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=customer, to_term_id=party, rel_type="KIND_OF"
            )
        )
        assert await store.create_entity(conn, party, by="steward") == "party"


@pytest.mark.asyncio
async def test_an_integer_column_is_an_attribute_or_numeric_kind_identifier(control_plane):
    # REQ-2281 (amended 2026-12-02): an integer column that is not its table's key grounds as an
    # attribute, and as an identifier only of a declared numeric code kind (us_ssn: families text
    # and numeric); never as a name.
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        table_id = await _table(conn, "people", (("ssn", "integer"), ("mail", "varchar")))
        await _ground(conn, term_id, table_id, "ssn")
        await _ground(conn, term_id, table_id, "mail")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "ssn", role="name", key_space=None, by="s"
            )
        assert refused.value.code == "entity.integer_name"
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "ssn", role="identifier", key_space="email_address", by="s"
            )
        assert refused.value.code == "entity.integer_identifier_kind"
        await groundings.confirm_role(
            conn, table_id, "ssn", role="identifier", key_space="us_ssn", by="s"
        )
        # An identifier on an integer column is no text grounding: the term is no entity yet.
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, by="steward")
        assert refused.value.code == "entity.term_without_name_or_identifier"
        await groundings.confirm_role(
            conn, table_id, "mail", role="identifier", key_space="email_address", by="s"
        )
        assert await store.create_entity(conn, term_id, by="steward") == "party"
        # The text identifier is now the entity's last text grounding.
        with pytest.raises(EntityRefused) as refused:
            await groundings.remove_role(conn, table_id, "mail", by="s")
        assert refused.value.code == "entity.last_grounding"


async def _relationship(conn, rid, source, target, kind, confirmed=True) -> None:
    from sqlalchemy import insert

    from provisa.core.schema_org import relationships

    await conn.execute_core(
        insert(relationships).values(
            id=rid,
            source_table_id=source[0],
            source_column=source[1],
            target_table_id=target[0],
            target_column=target[1],
            cardinality="many-to-one",
            relation_kind=kind,
            relation_kind_confirmed=confirmed,
        )
    )


@pytest.mark.asyncio
async def test_an_identity_relationship_no_steward_confirmed_is_a_suggestion_with_a_confidence(
    control_plane,
):
    # REQ-2281 (amended 2026-12-01): a suggested identity relationship is no row locator: it joins
    # its rows as candidates, with the confidence its accepted discovery candidate states, else a
    # declared relationship's.
    from sqlalchemy import insert

    from provisa.core.schema_org import relationship_candidates
    from provisa.entities.plans import load_plans

    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        tables = {
            name: await _table(conn, name, (("id", "integer"), ("name", "varchar")), id="primary")
            for name in ("crm_customers", "erp_customers", "web_users")
        }
        for table_id in tables.values():
            await _ground(conn, term_id, table_id, "name")
            await groundings.confirm_role(
                conn, table_id, "name", role="name", key_space=None, by="s"
            )
        crm, erp, web = tables.values()
        await _relationship(conn, "erp-crm", (erp, "id"), (crm, "id"), "identity", confirmed=False)
        await _relationship(conn, "web-crm", (web, "id"), (crm, "id"), "identity", confirmed=False)
        # Proposed by discovery from the other end, and accepted.
        await conn.execute_core(
            insert(relationship_candidates).values(
                source_table_id=crm,
                source_column="id",
                target_table_id=erp,
                target_column="id",
                cardinality="one-to-one",
                confidence=0.75,
                status="accepted",
                scope="table",
            )
        )
        await store.create_entity(conn, term_id, by="steward")
        read = {
            s["table_name"]: (s["locators"], s["suggested"])
            for s in await groundings.entity_sources(conn, "party")
        }

        async def _ref(c: dict) -> exp.Table:
            return exp.table_(c["table_name"])

        [plan] = await load_plans(conn, _ref)
    assert read == {
        "crm_customers": ((), (("id", "erp-crm", 0.75), ("id", "web-crm", 1.0))),
        "erp_customers": ((), (("id", "erp-crm", 0.75),)),
        "web_users": ((), (("id", "web-crm", 1.0),)),
    }
    assert {g.table_name: g.suggested for g in plan.groundings} == {
        name: suggested for name, (_, suggested) in read.items()
    }


@pytest.mark.asyncio
async def test_rows_are_located_by_their_tables_key_and_joined_by_identity_relationships(
    control_plane,
):
    # REQ-2281 (amended 2026-12-02): each source row is located by its table's key, declared or
    # inferred; an identity relationship joins two source tables' rows (a row locator, in the
    # space of the least column it joins), and a table no identity relationship joins to another
    # source has none.
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        crm = await _table(
            conn, "crm_customers", (("id", "integer"), ("name", "varchar")), id="primary"
        )
        erp = await _table(
            conn, "erp_customers", (("cust_id", "integer"), ("name", "varchar")), cust_id="primary"
        )
        web = await _table(
            conn, "web_users", (("uid", "integer"), ("name", "varchar")), uid="primary"
        )
        for table_id in (crm, erp, web):
            await _ground(conn, term_id, table_id, "name")
            await groundings.confirm_role(
                conn, table_id, "name", role="name", key_space=None, by="s"
            )
        await _relationship(conn, "erp-crm", (erp, "cust_id"), (crm, "id"), "identity")
        await store.create_entity(conn, term_id, by="steward")
        located = {
            s["table_name"]: (s["key_columns"], s["locators"])
            for s in await groundings.entity_sources(conn, "party")
        }
    assert located == {
        "crm_customers": (("id",), (("id", "crm_customers.id"),)),
        "erp_customers": (("cust_id",), (("cust_id", "crm_customers.id"),)),
        "web_users": (("uid",), ()),
    }


@pytest.mark.asyncio
async def test_a_table_with_no_key_is_unresolvable_and_no_source(control_plane):
    # REQ-2281 (amended 2026-12-02): a table with no key, declared or inferred, is reported as
    # unresolvable (Context Health) and feeds no build.
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        loose = await _table(conn, "contacts", (("full_name", "varchar"),))
        await _ground(conn, term_id, loose, "full_name")
        await groundings.confirm_role(conn, loose, "full_name", role="name", key_space=None, by="s")
        sources = {
            (s["table_name"], s["column_name"]) for s in await groundings.entity_sources(conn)
        }
        unresolvable = await groundings.unresolvable_tables(conn)
    assert sources == {("party_customers", "email")}
    assert unresolvable == [
        {
            "entity": "party",
            "table_id": loose,
            "table_name": "contacts",
            "domain_id": "crm",
            "columns": ["full_name"],
        }
    ]


@pytest.mark.asyncio
async def test_a_row_with_only_a_foreign_key_references_the_hub_row_through_its_relationship(
    control_plane,
):
    # REQ-2281 (amended 2026-12-02): an order row holds no name or identifier of the party, only
    # customer_id; the related relationship orders.customer_id -> customers.id (customers' key, no
    # grounding) makes it reference the party's hub row, never merge. The foreign-key column is
    # no source and takes no role.
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "party")
        customers = await _table(
            conn, "customers", (("id", "integer"), ("name", "varchar")), id="primary"
        )
        orders = await _table(
            conn,
            "orders",
            (("order_id", "integer"), ("customer_id", "integer")),
            order_id="primary",
        )
        await _ground(conn, term_id, customers, "name")
        await _ground(conn, term_id, orders, "customer_id")
        await groundings.confirm_role(conn, customers, "name", role="name", key_space=None, by="s")
        await _relationship(
            conn, "orders-customers", (orders, "customer_id"), (customers, "id"), "related"
        )
        await store.create_entity(conn, term_id, by="steward")
        sources = {
            (s["table_name"], s["column_name"]) for s in await groundings.entity_sources(conn)
        }
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn,
                orders,
                "customer_id",
                role="identifier",
                key_space="customer_id",
                by="s",
            )
        rows = await groundings.term_groundings(conn, [term_id])
        fks = await groundings.foreign_keys(conn, rows)
    assert sources == {("customers", "name")}
    assert refused.value.code == "entity.foreign_key"
    assert refused.value.params["relationship"] == "orders-customers"
    assert fks == {
        (orders, "customer_id"): {
            "relationship": "orders-customers",
            "table_id": customers,
            "table_name": "customers",
            "column_name": "id",
        }
    }


@pytest.mark.asyncio
async def test_a_junction_column_is_a_foreign_key_to_the_table_on_its_side(control_plane):
    # REQ-2281 (amended 2026-12-10): pets-in-playgroups routes pets.id -> playgroups.id through
    # playgroup_members (pet_id, playgroup_id). playgroup_members.pet_id, grounded to the pet term,
    # references pets through that relationship: a foreign key, no source, taking no role.
    from sqlalchemy import insert

    from provisa.core.schema_org import relationships

    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "pet")
        pets = await _table(conn, "pets", (("id", "integer"), ("name", "varchar")), id="primary")
        playgroups = await _table(
            conn, "playgroups", (("id", "integer"), ("title", "varchar")), id="primary"
        )
        members = await _table(
            conn,
            "playgroup_members",
            (("id", "integer"), ("pet_id", "integer"), ("playgroup_id", "integer")),
            id="primary",
        )
        await _ground(conn, term_id, pets, "name")
        await _ground(conn, term_id, members, "pet_id")
        await groundings.confirm_role(conn, pets, "name", role="name", key_space=None, by="s")
        await conn.execute_core(
            insert(relationships).values(
                id="pets-in-playgroups",
                source_table_id=pets,
                source_column="id",
                target_table_id=playgroups,
                target_column="id",
                cardinality="one-to-many",
                relation_kind="related",
                relation_kind_confirmed=True,
                via_table_id=members,
                via_source_column="pet_id",
                via_target_column="playgroup_id",
                via_label_source="table",
            )
        )
        rows = await groundings.term_groundings(conn, [term_id])
        fks = await groundings.foreign_keys(conn, rows)
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, members, "pet_id", role="identifier", key_space="pet_id", by="s"
            )
    assert fks == {
        (members, "pet_id"): {
            "relationship": "pets-in-playgroups",
            "table_id": pets,
            "table_name": "pets",
            "column_name": "id",
        }
    }
    assert refused.value.code == "entity.foreign_key"


@pytest.mark.asyncio
async def test_an_identifier_kind_an_entity_has_no_rules_for_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        table_id = await _table(conn, "filings", (("tax", "varchar"),))
        await _ground(conn, term_id, table_id, "tax")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "tax", role="identifier", key_space="tax_id", by="s"
            )
        assert refused.value.code == "entity.identifier_kind_without_rules"
        await store.update_entity(
            conn, "party", normalization={"identifier": {"tax_id": ["digits_only"]}}
        )
        await groundings.confirm_role(
            conn, table_id, "tax", role="identifier", key_space="tax_id", by="s"
        )


def test_a_role_is_suggested_from_the_column():
    row = {"table_name": "customers", "column_name": "id", "data_type": "integer"}
    # REQ-2281 (amended 2026-12-02): an integer key column -- declared, inferred, unique or named
    # an id -- is suggested nothing: it only locates its table's rows.
    assert groundings.suggest({**row, "is_primary_key": True}, None) is None
    assert groundings.suggest(row, None, key=True) is None
    assert groundings.suggest(row, None, key_rank=1) is None
    assert groundings.suggest({**row, "column_name": "customer_id"}, None) is None
    # A unique text name is a name: uniqueness makes no surrogate.
    assert groundings.suggest(
        {**row, "column_name": "legal_name", "data_type": "varchar", "is_alternate_key": True},
        None,
    ) == {"role": "name", "key_space": None}
    assert groundings.suggest(
        {**row, "column_name": "name", "data_type": "varchar"}, None, key_rank=7, key=True
    ) == {"role": "name", "key_space": None}
    # An integer code is no identifier of an unnamed kind, and no grounding is an attribute
    # (REQ-2281 amended 2026-12-07, ATTRIBUTES FROM THE TERM): it is suggested nothing.
    assert groundings.suggest({**row, "column_name": "customer_code"}, None) is None
    assert groundings.suggest(
        {**row, "column_name": "customer_code", "data_type": "varchar"}, None
    ) == {"role": "identifier", "key_space": None}
    email = {**row, "column_name": "email", "data_type": "varchar"}
    assert groundings.suggest(email, "email_address") == {
        "role": "identifier",
        "key_space": "email_address",
    }
    assert groundings.suggest(email, None) == {"role": "name", "key_space": None}
    assert (
        groundings.suggest({**row, "column_name": "revenue", "data_type": "numeric"}, None) is None
    )
    # REQ-2281 (amended 2026-12-05): a varchar column whose name reads as a value kind
    # (date, time, _at, _on, amount, count, etc.) is never suggested a name; nor an attribute
    # (amended 2026-12-07): it is suggested nothing.
    for name in (
        "start_date",
        "end_date",
        "birth_date",
        "created_at",
        "updated_at",
        "created_on",
        "start_time",
        "end_time",
        "total_amount",
        "row_count",
        "unit_price",
        "order_total",
    ):
        result = groundings.suggest({**row, "column_name": name, "data_type": "varchar"}, None)
        assert result is None, f"expected no role for varchar {name!r}, got {result!r}"
    # A proper name column still suggests name.
    for name in ("legal_name", "display_name", "full_name", "label", "title"):
        result = groundings.suggest({**row, "column_name": name, "data_type": "varchar"}, None)
        assert result is not None and result["role"] == "name", (
            f"expected name for varchar {name!r}, got {result!r}"
        )
    # A DATE-typed column is suggested nothing, not name.
    assert (
        groundings.suggest({**row, "column_name": "start_date", "data_type": "date"}, None) is None
    )
    # A NUMERIC-typed column whose name has no special pattern is suggested nothing.
    assert groundings.suggest({**row, "column_name": "score", "data_type": "numeric"}, None) is None


def test_value_kind_column_is_flagged_in_with_suggestions():
    """REQ-2281 (amended 2026-12-05): value_kind is True for a column typed or named as a
    value kind (date, time, timestamp, numeric, etc.); Name and Alias are not offered for it."""
    from provisa.entities.groundings import _value_kind_column

    # Typed value kinds.
    assert _value_kind_column("start_date", "date") is True
    assert _value_kind_column("score", "numeric") is True
    assert _value_kind_column("price", "decimal") is True
    assert _value_kind_column("ts", "timestamp") is True
    assert _value_kind_column("col", "timestamptz") is True
    assert _value_kind_column("col", "interval") is True
    assert _value_kind_column("col", "money") is True
    # Named value kinds (varchar).
    assert _value_kind_column("start_date", "varchar") is True
    assert _value_kind_column("end_date", "varchar") is True
    assert _value_kind_column("created_at", "varchar") is True
    assert _value_kind_column("updated_on", "varchar") is True
    assert _value_kind_column("start_time", "varchar") is True
    assert _value_kind_column("total_amount", "varchar") is True
    assert _value_kind_column("row_count", "varchar") is True
    assert _value_kind_column("unit_price", "varchar") is True
    assert _value_kind_column("order_total", "varchar") is True
    # A proper name column is NOT a value kind.
    assert _value_kind_column("legal_name", "varchar") is False
    assert _value_kind_column("display_name", "varchar") is False
    assert _value_kind_column("email", "varchar") is False
    # An integer column is not a value_kind (handled separately by the integer path).
    assert _value_kind_column("score", "integer") is False


@pytest.mark.asyncio
async def test_a_narrower_terms_groundings_are_sources_of_the_broader_entity(control_plane):
    from sqlalchemy import insert

    from provisa.core.schema_org import glossary_term_edges
    from provisa.entities.plans import load_plans

    async with _conn(control_plane) as conn:
        party = await _entity_term(conn, "party")
        customer = await _entity_term(conn, "customer")
        # customer is a kind of party.
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=customer, to_term_id=party, rel_type="KIND_OF"
            )
        )
        await store.create_entity(conn, party, by="steward")
        await store.create_entity(conn, customer, by="steward")
        fed = {s["entity"]: set() for s in await groundings.entity_sources(conn)}
        for s in await groundings.entity_sources(conn):
            fed[s["entity"]].add((s["table_name"], s["term_id"]))
        assert await groundings.entities_fed_by_term(conn, customer) == ["customer", "party"]

        async def _ref(c: dict) -> exp.Table:
            return exp.table_(c["table_name"])

        plans = {p.entity.name: p for p in await load_plans(conn, _ref)}

        # The narrower term's column is a canonical source of the broader entity, kept on every read.
        [theirs] = await groundings.term_groundings(conn, [customer])
        listed = [{"table_id": theirs["table_id"], "column_name": "email"}]
        await store.update_entity(conn, "party", canonical=listed)
        held = await store.get_entity(conn, "party")
        assert held is not None and held["canonical"] == listed
        assert (await store.entity_for_build(conn, "party")).canonical == (
            "customer_customers.email",
        )
    # Each grounding keeps its role and names the term it grounds.
    assert fed == {
        "party": {("party_customers", party), ("customer_customers", customer)},
        "customer": {("customer_customers", customer)},
    }
    assert plans["customer"].broader == ("party",)
    assert plans["party"].broader == ()


@pytest.mark.asyncio
async def test_canonical_sources_are_name_or_identifier_sources_in_precedence(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        await store.create_entity(conn, term_id, by="steward")
        [g] = await groundings.term_groundings(conn, [term_id])
        with pytest.raises(EntityRefused) as refused:
            await store.update_entity(conn, "party", closed=True)
        assert refused.value.code == "entity.closed_without_canonical"
        with pytest.raises(EntityRefused) as refused:
            await store.update_entity(
                conn, "party", canonical=[{"table_id": g["table_id"], "column_name": "nope"}]
            )
        assert refused.value.code == "entity.canonical_not_source"
        listed = [{"table_id": g["table_id"], "column_name": "email"}]
        await store.update_entity(conn, "party", canonical=listed, closed=True)
        built = await store.entity_for_build(conn, "party")
    assert built.canonical == ("party_customers.email",)
    assert built.closed is True


@pytest.mark.asyncio
async def test_a_canonical_source_lapses_with_its_role_and_returns_with_it(control_plane):
    """REQ-2281: a column grounded to another term no longer feeds the entity, so it is none of its
    canonical sources: the settings read without it are saved as they were read."""
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn)
        staff = await _table(
            conn, "staff", (("id", "integer"), ("full_name", "varchar")), id="primary"
        )
        await _ground(conn, term_id, staff, "full_name")
        await groundings.confirm_role(
            conn, staff, "full_name", role="name", key_space=None, by="steward"
        )
        await store.create_entity(conn, term_id, by="steward")
        [email] = [
            {"table_id": g["table_id"], "column_name": "email"}
            for g in await groundings.term_groundings(conn, [term_id])
            if g["column_name"] == "email"
        ]
        listed = [{"table_id": staff, "column_name": "full_name"}, email]
        await store.update_entity(conn, "party", canonical=listed, closed=True)

        elsewhere = await _term(conn, "staff name")
        await groundings.move_grounding(conn, staff, "full_name", elsewhere)
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["canonical"] == [email]
        assert [e["canonical"] for e in await store.list_entities(conn)] == [[email]]
        assert (await store.entity_for_build(conn, "party")).canonical == ("party_customers.email",)

        await groundings.move_grounding(conn, staff, "full_name", term_id)
        back = await store.get_entity(conn, "party")
        assert back is not None and back["canonical"] == listed

        await groundings.move_grounding(conn, staff, "full_name", elsewhere)
        held = await store.get_entity(conn, "party")
        assert held is not None
        await store.update_entity(conn, "party", canonical=held["canonical"], closed=True)
