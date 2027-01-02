# Copyright (c) 2026 Kenneth Stott
# Canary: 4c2b9abc-c7d9-473a-a5b1-29193daaefb7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1375, A TAG SAYS WHETHER IT IS COPIED TO DERIVED COLUMNS: the setting on a tag's definition.

pii is copied to any column computed from one that carries it and identifier to one holding the same
values; no other tag Provisa defines is copied. An organisation's own tag is not until its definer
says so. On a sensitive tag the setting is the sensitive_data right's, as the Sensitive data option
is. A save that leaves either out keeps what the tag has."""

# Requirements: REQ-1375, REQ-1943

from __future__ import annotations

from types import SimpleNamespace

import pytest

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation
from provisa.api.admin.schema_mutation import Mutation
from provisa.api.admin.schema_query import Query
from provisa.api.admin.types import TagInput
from provisa.core.models import DERIVED_TAGS, SYSTEM_TAGS, Tag
from provisa.core.repositories import tag as tag_repo
from provisa.security.sensitive import config_changes
from tests.unit.gate_identity import grant

#: The real one: the fixture puts it out of the saves' way.
_REFRESH = schema_mutation._refresh_config_tags


@pytest.fixture
async def db(control_plane, monkeypatch):
    held = control_plane.org()
    async with held.acquire() as conn:
        await tag_repo.upsert(conn, Tag(id="audited", applies_to=["column"]))
        await tag_repo.upsert(
            conn, Tag(id="secret", applies_to=["column"], sensitive=True, copy_to_derived="any_use")
        )

    async def nothing() -> None:
        return None

    monkeypatch.setattr(appmod.state, "model_db", held, raising=False)
    monkeypatch.setattr("provisa.core.domain_policy.single_domain", lambda: False)
    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", nothing)
    return held


def _caller(monkeypatch, *capabilities: str):
    info, request = grant(monkeypatch, *capabilities)
    for reach in ("domain_access", "own_domain_access"):
        appmod.state.roles["test_role"][reach] = ["*"]
    request.state.active_org_id = "default"
    return info


async def _read(info, tag_id: str):
    [tag] = [t for t in await Query().tags(info) if t.id == tag_id]
    return tag


def test_of_provisas_own_tags_only_pii_and_identifier_are_copied():
    copied = {
        t.id: t.copy_to_derived for t in SYSTEM_TAGS + DERIVED_TAGS if t.copy_to_derived != "never"
    }
    assert copied == {"pii": "any_use", "identifier": "same_values"}


@pytest.mark.asyncio
async def test_a_tag_is_not_copied_until_its_definer_says_so(db, monkeypatch):
    editor = _caller(monkeypatch, "table_registration")
    made = await Mutation().create_tag(editor, TagInput(id="mine", applies_to=["column"]))
    assert made.success, made.message
    assert (await _read(editor, "mine")).copy_to_derived == "never"
    for rule in ("same_values", "any_use"):
        saved = await Mutation().update_tag(
            editor, TagInput(id="mine", applies_to=["column"], copy_to_derived=rule)
        )
        assert saved.success, saved.message
        assert (await _read(editor, "mine")).copy_to_derived == rule
    assert (await _read(editor, "pii")).copy_to_derived == "any_use"


@pytest.mark.asyncio
async def test_any_other_value_is_refused(db, monkeypatch):
    editor = _caller(monkeypatch, "table_registration")
    refused = await Mutation().update_tag(
        editor, TagInput(id="audited", applies_to=["column"], copy_to_derived="sometimes")
    )
    assert (refused.success, refused.code) == (False, "schema.tag_bad_copy_rule")
    assert (await _read(editor, "audited")).copy_to_derived == "never"


@pytest.mark.asyncio
async def test_a_save_that_leaves_them_out_keeps_the_setting_and_the_sensitive_option(
    db, monkeypatch
):
    editor = _caller(monkeypatch, "table_registration", "sensitive_data")
    saved = await Mutation().update_tag(
        editor, TagInput(id="secret", description="Changed", applies_to=["column"])
    )
    assert saved.success, saved.message
    tag = await _read(editor, "secret")
    assert (tag.description, tag.sensitive, tag.copy_to_derived) == ("Changed", True, "any_use")


@pytest.mark.asyncio
async def test_on_a_sensitive_tag_it_is_the_sensitive_data_rights(db, monkeypatch):
    change = TagInput(id="secret", applies_to=["column"], copy_to_derived="never")
    editor = _caller(monkeypatch, "table_registration")
    with pytest.raises(PermissionError):
        await Mutation().update_tag(editor, change)
    assert (await _read(editor, "secret")).copy_to_derived == "any_use"
    steward = _caller(monkeypatch, "table_registration", "sensitive_data")
    saved = await Mutation().update_tag(steward, change)
    assert saved.success, saved.message
    assert (await _read(steward, "secret")).copy_to_derived == "never"


@pytest.mark.asyncio
async def test_a_configuration_changing_it_on_a_sensitive_tag_is_named(db):
    def config(rule: str):
        tag = Tag(id="secret", applies_to=["column"], sensitive=True, copy_to_derived=rule)
        plain = Tag(id="audited", applies_to=["column"], copy_to_derived="any_use")
        return SimpleNamespace(tags=[tag, plain], tag_assignments=[], tables=[])

    async with db.acquire() as conn:
        assert await config_changes(conn, config("never")) == ["tag secret (copy_to_derived)"]
        assert await config_changes(conn, config("any_use")) == []


@pytest.mark.asyncio
async def test_a_configuration_that_leaves_it_out_keeps_it(db):
    from provisa.core.config_loader import apply_config, parse_config_dict

    def config(**stated: str):
        tags = [
            {"id": "secret", "description": "Filed", "applies_to": ["column"], "sensitive": True},
            {"id": "fresh", "description": "New", "applies_to": ["column"]},
        ]
        tags[0].update(stated)
        return parse_config_dict(
            {"sources": [], "domains": [], "tables": [], "roles": [], "tags": tags}
        )

    async def rule(conn, tag_id: str) -> tuple[str, str]:
        tag = await tag_repo.get(conn, tag_id)
        assert tag is not None
        return tag["description"], tag["copy_to_derived"]

    async with db.acquire() as conn:
        assert await config_changes(conn, config()) == []
        await apply_config(config(), conn)
        assert await rule(conn, "secret") == ("Filed", "any_use")
        assert await rule(conn, "fresh") == ("New", "never")
        await apply_config(config(copy_to_derived="same_values"), conn)
        assert await rule(conn, "secret") == ("Filed", "same_values")


def test_a_configuration_naming_another_value_is_refused_by_name():
    with pytest.raises(ValueError, match="copy_to_derived must be one of"):
        Tag(id="mine", applies_to=["column"], copy_to_derived="sometimes")


@pytest.mark.asyncio
async def test_the_configuration_in_memory_holds_every_tag_as_stored(db, monkeypatch):
    held = SimpleNamespace(tags=[], tag_assignments=[])
    monkeypatch.setattr(appmod.state, "config", held, raising=False)
    await _REFRESH()
    [secret] = [t for t in held.tags if t.id == "secret"]
    assert (secret.sensitive, secret.copy_to_derived) == (True, "any_use")


@pytest.mark.asyncio
async def test_an_exported_contract_marks_the_column_an_organisations_own_sensitive_tag_is_on(
    db, monkeypatch
):
    """REQ-1943: after a tag is saved the export still knows which of the tags are sensitive."""
    from provisa.api.metadata_export import build_snapshot
    from provisa.core.models import DataProduct, TagAssignment
    from tests.integration.metadata_export_fixture import ORG_ID, PROD, governed_config
    from tests.unit.test_metadata_export_odps_odcs import _contract, _orders

    config = governed_config()
    config.data_products = [
        DataProduct(id="prod", domain_id="sales", name="Orders", tables=list(PROD.tables))
    ]
    monkeypatch.setattr(appmod.state, "config", config, raising=False)
    await _REFRESH()
    config.tag_assignments = [
        TagAssignment(
            tag_id="secret",
            object_type="column",
            table_ref="wh.public.orders",
            column_name="amount",
        )
    ]
    snapshot = build_snapshot(config, org_id=ORG_ID, dialect="postgres", contexts={})
    [product] = snapshot.data_products
    [schema] = _contract(snapshot, product, _orders(snapshot))["schema"]
    columns = {p["name"]: p for p in schema["properties"]}
    assert columns["amount"]["classification"] == "confidential"
