# Copyright (c) 2026 Kenneth Stott
# Canary: 5d3b91a7-42e6-4c08-9a1f-7b6c2e0d38f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Derived tags: computed from a table's registration, never assigned, never stored (REQ-1443).

The rule (provisa.core.derived_tags) and the registry (models.DERIVED_TAGS) have to agree, and the
read path has to present the derivation as a tag while the write path refuses to touch it.
"""

# Requirements: REQ-1320, REQ-1373, REQ-1443

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest


from provisa.core.derived_tags import derived_tags_for_table
from provisa.core.models import (
    DERIVED_TAG_IDS,
    DERIVED_TAGS,
    SYSTEM_TAG_IDS,
    SYSTEM_TAGS,
    Tag,
)
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import registered_tables, tag_assignments, tags

_TABLES = [tags, tag_assignments, registered_tables]


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


def test_a_modeling_role_derives_its_own_tag():
    assert derived_tags_for_table({"modeling_role": "fact"}, "postgresql", []) == ("fact",)
    assert derived_tags_for_table({"modeling_role": "dimension"}, "postgresql", []) == (
        "dimension",
    )


def test_a_role_that_names_no_tag_derives_nothing():
    assert derived_tags_for_table({"modeling_role": "bridge"}, "postgresql", []) == ()
    assert derived_tags_for_table({"modeling_role": None}, "postgresql", []) == ()


def test_data_quality_needs_both_a_checker_source_and_a_contract():
    contract = {"modeling_role": None, "dq_contract": "checks: []"}
    assert derived_tags_for_table(contract, "soda", []) == ("data_quality",)
    assert derived_tags_for_table(contract, "great_expectations", []) == ("data_quality",)
    # A checker source whose table carries no contract is not a results table.
    assert derived_tags_for_table({"modeling_role": None, "dq_contract": None}, "soda", []) == ()
    # A contract on a non-checker source cannot have produced these rows.
    assert derived_tags_for_table(contract, "postgresql", []) == ()


def test_a_results_table_can_also_carry_a_modeling_role():
    assert derived_tags_for_table(
        {"modeling_role": "fact", "dq_contract": "checks: []"}, "soda", []
    ) == ("fact", "data_quality")


def _parameter(required: bool, steward: bool = False) -> dict:
    return {
        "column_name": "_nf_status",
        "native_filter_type": "query_param",
        "native_filter_required": required,
        "required_by_steward": steward,
    }


@pytest.mark.parametrize(
    ("columns", "tags"),
    [
        ([], ()),
        ([{"column_name": "id", "native_filter_type": None}], ()),
        ([_parameter(False)], ()),  # every parameter optional: read whole
        ([_parameter(True)], ("parameterized",)),
        ([_parameter(False, steward=True)], ("parameterized",)),
        ([_parameter(False), _parameter(True)], ("parameterized",)),
    ],
)
def test_a_table_is_parameterized_where_a_read_of_it_is_refused_without_a_value(columns, tags):
    """REQ-1443 (amended 2026-12-24): the tag and the refusal of a read are one rule."""
    from provisa.core.parameters import missing_parameters

    assert derived_tags_for_table({"modeling_role": None}, "openapi", columns) == tags
    assert bool(missing_parameters(columns, None, lambda _column: False)) is bool(tags)


def test_every_derivable_id_is_a_registered_derived_tag():
    """A rule that derives a tag the registry does not carry would publish an unresolvable id."""
    derivable = {"fact", "dimension", "data_quality", "entity_links", "library", "parameterized"}
    assert derivable == set(DERIVED_TAG_IDS)
    assert all(tag.derived for tag in DERIVED_TAGS)
    assert not any(tag.derived for tag in SYSTEM_TAGS)


@pytest.mark.asyncio
async def test_the_registry_synthesizes_derived_tags_in_front_of_the_table(control_plane):
    async with _conn(control_plane) as conn:
        await tag_repo.upsert(conn, Tag(id="pii_reviewed", applies_to=["column"]))
        rows = await tag_repo.list_all(conn)

    by_id = {row["id"]: row for row in rows}
    for tag_id in DERIVED_TAG_IDS:
        assert by_id[tag_id]["derived"] is True
        assert by_id[tag_id]["is_system"] is True
    assert by_id["pii_reviewed"]["derived"] is False
    # Code-defined tags lead, so the picker's reserved vocabulary reads first.
    assert [row["id"] for row in rows][: len(SYSTEM_TAG_IDS + DERIVED_TAG_IDS)] == list(
        SYSTEM_TAG_IDS + DERIVED_TAG_IDS
    )


@pytest.mark.asyncio
async def test_a_stored_row_can_never_shadow_a_derived_tag(control_plane):
    """The mutation layer refuses the id, so a stored row means a hand-edited DB — it is ignored."""
    async with _conn(control_plane) as conn:
        await tag_repo.upsert(conn, Tag(id="data_quality", applies_to=["table"]))
        rows = await tag_repo.list_all(conn)
        fetched = await tag_repo.get(conn, "data_quality")

    assert [row["id"] for row in rows].count("data_quality") == 1
    assert fetched is not None
    assert fetched["derived"] is True


@pytest.mark.asyncio
async def test_get_returns_the_derived_definition_without_touching_the_table(control_plane):
    async with _conn(control_plane) as conn:
        fetched = await tag_repo.get(conn, "fact")
        missing = await tag_repo.get(conn, "not_a_tag")

    assert fetched is not None
    assert fetched["derived"] is True
    assert fetched["reason_policy"] == "hidden"
    assert missing is None
