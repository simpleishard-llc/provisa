# Copyright (c) 2026 Kenneth Stott
# Canary: 6caedf46-2638-43da-bb19-a1b156e4735a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1375, REQ-1377: a tag of the organization's own on a domain, as technical is: created for
domains, offered on one, assigned, listed, read in meta.tag_assignments, and removed."""

# Requirements: REQ-1375, REQ-1377

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

import provisa.api.app as appmod
from provisa.api._meta_seed import META_RELATIONSHIPS
from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api.admin import schema_mutation
from provisa.api.admin.context_views_router import tags_in_context
from provisa.api.admin.read_rights import DependentsReader, tag_assignment_readable
from provisa.api.admin.schema_query import Query
from provisa.api.admin.types import TagAssignmentInput, TagInput, TagTargetInput
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_technical_tag_assignment_api import _info, governed  # noqa: F401

ON_SALES = {"tag_id": "restricted", "object_type": "domain", "domain_id": "sales"}


def _reader(domains: list[str]) -> dict:
    return {
        "id": "reader",
        "capabilities": ["glossary_read"],
        "domain_access": domains,
        "own_domain_access": domains,
    }


async def _where_applied(monkeypatch, domains: list[str]) -> dict:
    """The Context Tags page's answer for the restricted tag, to a reader of ``domains``."""
    monkeypatch.setitem(appmod.state.roles, "reader", _reader(domains))
    answer = await tags_in_context(_info("reader").context["request"])
    [use] = [t for t in answer["tags"] if t["id"] == "restricted"]
    return use


async def _meta_rows(db) -> list[tuple]:
    async with db.acquire() as conn:
        for name in ("tag_objects", "tag_assignments"):
            await conn.execute_core(text(_META_TABLE_VIEWS[name]))
        rows = await conn.execute_core(
            text("SELECT tag_id, object_type, object_key, domain_id FROM tag_assignments_meta")
        )
        return [tuple(r) for r in rows.fetchall()]


async def test_a_custom_tag_on_a_domain_from_creation_to_removal(governed, monkeypatch):  # noqa: F811
    db, _orders = governed
    mutation = schema_mutation.Mutation()
    admin = _info("domain_admin")

    created = await mutation.create_tag(
        admin, TagInput(id="restricted", description="Restricted", applies_to=["domain"])
    )
    assert created.success, created.message
    [tag] = [t for t in await Query().tags(admin) if t.id == "restricted"]
    assert tag.applies_to == ["domain"]
    async with db.acquire() as conn:
        await conn.execute_core(text(_META_TABLE_VIEWS["tags"]))
        applies_to = await conn.execute_core(
            text("SELECT applies_to FROM tags_meta WHERE id = 'restricted'")
        )
        assert json.loads(applies_to.scalar_one()) == ["domain"]

    target = TagTargetInput(object_type="domain", domain_id="sales")
    assert "restricted" in await Query().offered_tags(admin, target)

    result = await mutation.assign_tag(admin, TagAssignmentInput(**ON_SALES))
    assert result.success, result.message
    listed = await Query().tag_assignments(admin)
    assert [(a.tag_id, a.object_type, a.domain_id) for a in listed] == [
        ("restricted", "domain", "sales")
    ]
    # A caller reaching no domain of it is not told of it.
    assert await Query().tag_assignments(_info("outsider")) == []
    assert await _meta_rows(db) == [("restricted", "domain", "domain:sales", "sales")]
    # Where applied names the domain to a reader who reaches it, and counts it to one who does not.
    named = await _where_applied(monkeypatch, ["sales"])
    assert (named["domains"], named["hiddenUsages"]) == (["sales"], 0)
    counted = await _where_applied(monkeypatch, ["elsewhere"])
    assert (counted["domains"], counted["hiddenUsages"]) == ([], 1)

    result = await mutation.unassign_tag(admin, TagAssignmentInput(**ON_SALES))
    assert result.success, result.message
    assert await Query().tag_assignments(admin) == []
    assert await _meta_rows(db) == []


@pytest.mark.parametrize(("domain", "readable"), [("sales", True), ("hr", False)])
async def test_a_refusal_names_a_domain_tag_only_to_a_reader_of_the_domain(domain, readable):
    reads_sales = DependentsReader(
        column=lambda table_id, column: True,
        metric=lambda row: True,
        term=lambda domains: "sales" in domains,
        command=lambda name: True,
        agent=lambda row: True,
    )
    row = {"object_type": "domain", "domain_id": domain, "table_id": None}
    assert await tag_assignment_readable(None, reads_sales, row) is readable  # type: ignore[arg-type]


def test_a_domain_and_the_tags_on_it_are_joined_both_ways_in_meta():
    edges = {r[0]: (r[2], r[3], r[4], r[7]) for r in META_RELATIONSHIPS}
    assert edges["meta:domains:tag_assignments"] == (
        "domains",
        "id",
        "domain_id",
        "tag_assignments",
    )
    assert edges["meta:tag_assignments:domains"] == (
        "tag_assignments",
        "domain_id",
        "id",
        "domains",
    )
