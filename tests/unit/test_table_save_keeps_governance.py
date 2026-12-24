# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2a7f83-9c41-4e60-b8f5-1a6e3d0c9b27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table save never overwrites grant lists and masks its caller is not shown (REQ-1958).

A caller without ``view_governance`` is answered null for a column's grant lists and mask
(REQ-1134), and a table save replaces each column's definition whole. Left alone, such a caller's
save would write "granted to nobody, unmasked" over what it could not see. The save keeps them
as stored; one that tries to set any is refused by name.
"""

# Requirements: REQ-1958, REQ-1134, REQ-1944

from __future__ import annotations

import copy
import types

import pytest

from provisa.api.admin import _hiding_guard
from provisa.api.admin.catalog_scope import CatalogScope
from provisa.api.admin._hiding_guard import (
    GOVERNANCE_FIELDS,
    governance_sets,
    keep_governance,
    refuse_governance_sets,
    require_table_save,
)
from tests.unit.gate_identity import grant


def _column(name: str, **governance):
    fields = {
        "visible_to": [],
        "masks": [],
    }
    fields.update(governance)
    return types.SimpleNamespace(
        name=name, description=None, scope="domain", native_filter_type=None, **fields
    )


# The table as stored: one granted and masked column, one open column.
def _stored_columns():
    return [
        _column(
            "email",
            visible_to=["analyst", "auditor"],
            masks=[
                {"to": ["auditor"], "mask": None},
                {"mask": {"type": "regex", "pattern": ".+@", "replace": "***@"}},
            ],
        ),
        _column("id"),
    ]


# The stored table as read_table returns it.
_STORED = types.SimpleNamespace(id=7, domain_id="sales")


def _governance(columns) -> dict[str, dict]:
    return {c.name: {f: getattr(c, f) for f in GOVERNANCE_FIELDS} for c in columns}


@pytest.fixture(autouse=True)
def _stored(monkeypatch):
    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    class _Pool:
        def acquire(self):
            return _Conn()

    async def _pool():
        return _Pool()

    async def _stored_table(conn, model):  # noqa: ARG001
        return {"id": 7, "domain_id": "sales"} if model.table_name == "customers" else None

    async def _read_table(table_id):  # noqa: ARG001
        return _STORED

    monkeypatch.setattr("provisa.api.admin.schema_helpers._get_pool", _pool)
    monkeypatch.setattr(_hiding_guard, "stored_table", _stored_table)
    monkeypatch.setattr("provisa.api.mcp.table_edit.read_table", _read_table)
    monkeypatch.setattr(
        "provisa.api.mcp.table_edit.table_input",
        lambda stored: types.SimpleNamespace(columns=_stored_columns()),
    )
    # Every column is served here: what a caller may not read is test_table_save_keeps_unserved.
    monkeypatch.setattr(
        "provisa.api.admin.catalog_scope.catalog_scope",
        lambda info: CatalogScope(whole=True, reach=None, served={}, governance=True, role=None),
    )


def _save(*columns, table="customers"):
    """A table save as a client sends it."""
    return types.SimpleNamespace(table_name=table, domain_id="sales", columns=list(columns))


async def test_a_save_without_view_governance_leaves_every_stored_grant_and_mask_intact(
    monkeypatch,
):
    info, _ = grant(monkeypatch, "table_registration")
    # What a caller shown nothing sends: no grants, no mask — and a new description.
    email = _column("email")
    email.description = "contact address"
    saved = await keep_governance(info, _save(email, _column("id")))
    assert _governance(saved.columns) == _governance(_stored_columns())
    assert saved.columns[0].description == "contact address", "what it may change is saved"


@pytest.mark.parametrize(
    "field, value",
    [
        ("visible_to", ["analyst"]),
        ("visible_to", ["analyst", "auditor"]),  # the stored value itself: no oracle
        ("masks", [{"to": ["analyst"], "mask": None}]),
        ("masks", [{"mask": {"type": "constant", "value": "***"}}]),
    ],
)
async def test_an_attempt_to_set_one_is_refused_by_name(monkeypatch, field, value):
    info, _ = grant(monkeypatch, "table_registration")
    sets = governance_sets(info, _save(_column("email", **{field: value}), _column("id")))
    assert sets == [f"email.{field}"]
    with pytest.raises(PermissionError, match="view_governance") as refused:
        refuse_governance_sets(sets)
    assert f"email.{field}" in str(refused.value)


async def test_a_save_that_sets_nothing_is_not_refused(monkeypatch):
    info, _ = grant(monkeypatch, "table_registration")
    sets = governance_sets(info, _save(_column("email"), _column("id")))
    assert sets == []
    refuse_governance_sets(sets)


async def test_a_caller_holding_view_governance_saves_what_it_sends(monkeypatch):
    info, _ = grant(monkeypatch, "table_registration", "view_governance")
    sent = _save(_column("email", visible_to=["analyst"], masks=[]), _column("id"))
    before = copy.deepcopy(_governance(sent.columns))
    saved = await keep_governance(info, sent)
    assert _governance(saved.columns) == before
    assert saved.columns[0].visible_to == ["analyst"] and saved.columns[0].masks == []


async def test_a_column_the_table_does_not_have_yet_is_saved_open(monkeypatch):
    info, _ = grant(monkeypatch, "table_registration")
    saved = await keep_governance(info, _save(_column("email"), _column("id"), _column("phone")))
    by_name = _governance(saved.columns)
    assert by_name["email"] == _governance(_stored_columns())["email"]
    assert by_name["phone"]["visible_to"] == [] and by_name["phone"]["masks"] == []
    assert governance_sets(info, _save(_column("phone", visible_to=["analyst"]))) == [
        "phone.visible_to"
    ]


async def test_the_update_gate_hands_on_the_stored_grants(monkeypatch):
    """update_table's gate hands on the input with the stored grants, for the table's editor."""
    info, _ = grant(monkeypatch, "table_registration")
    editor, saved = await require_table_save(info, _save(_column("email"), _column("id")))
    assert editor is True
    assert _governance(saved.columns) == _governance(_stored_columns())


async def test_update_table_refuses_a_set_after_the_hiding_rights_are_checked():
    """The order in the mutation: a caller that lacks the right to mask or grant at all is told
    that (REQ-1944); one that holds it but is not shown the grants is told this."""
    import inspect

    from provisa.api.admin.schema_mutation import Mutation

    source = inspect.getsource(Mutation.update_table)
    sent = source.index("governance_sets(info, input)")
    gate = source.index("require_table_save(info, input)")
    hiding = source.index("table_hiding_refusal(")
    refuse = source.index("refuse_governance_sets(_governance_sets)")
    write = source.index("table_repo.upsert(")
    assert sent < gate < hiding < refuse < write


async def test_a_caller_holding_view_governance_sets_nothing_refusable(monkeypatch):
    info, _ = grant(monkeypatch, "table_registration", "view_governance")
    assert governance_sets(info, _save(_column("email", visible_to=["analyst"]))) == []


async def test_with_no_auth_provider_a_save_is_what_it_sends():
    anonymous = types.SimpleNamespace(
        context={
            "request": types.SimpleNamespace(
                state=types.SimpleNamespace(
                    identity=types.SimpleNamespace(user_id="anonymous", roles=[])
                )
            )
        }
    )
    sent = _save(_column("email", visible_to=["analyst"]), _column("id"))
    saved = await keep_governance(anonymous, sent)
    assert saved.columns[0].visible_to == ["analyst"]


# --- an editor tool's save (the MCP model tools) ---------------------------------------------------


async def test_a_tool_that_writes_the_stored_table_back_is_what_the_guard_refuses(monkeypatch):
    """The defect: set_column_fake read the stored table, changed one attribute and submitted
    the whole of it — every grant list included — for a caller who is not shown them."""
    from provisa.api.mcp import table_edit

    info, _request = grant(monkeypatch, "table_registration")
    written_back = _save(*table_edit.table_input(_STORED).columns)
    assert governance_sets(info, written_back) == [
        "email.visible_to",
        "email.masks",
    ]


async def test_an_editor_tool_builds_its_save_from_what_its_caller_is_shown(monkeypatch):
    """One helper for every tool: without view_governance the input names no grant list or
    mask, so the save is admitted and carries the stored ones forward untouched."""
    from provisa.api.mcp import table_edit

    info, request = grant(monkeypatch, "table_registration")
    edited = table_edit.editor_input(request, _STORED)
    for column in edited.columns:
        for field in GOVERNANCE_FIELDS:
            assert getattr(column, field) in (None, []), (column.name, field)
    payload = _save(*edited.columns)
    assert governance_sets(info, payload) == []
    refuse_governance_sets(governance_sets(info, payload))
    saved = await keep_governance(info, payload)
    assert _governance(saved.columns) == _governance(_stored_columns())


async def test_an_editor_tool_of_a_governance_viewer_starts_from_the_stored_grants(monkeypatch):
    from provisa.api.mcp import table_edit

    _info, request = grant(monkeypatch, "table_registration", "view_governance")
    edited = table_edit.editor_input(request, _STORED)
    assert _governance(edited.columns) == _governance(_stored_columns())


def test_no_editor_tool_builds_its_save_from_the_stored_table_directly():
    """Every MCP model tool that saves a table starts from editor_input; table_input, which
    carries the stored grants, is for reading the store (the guard's own use of it)."""
    from pathlib import Path

    import provisa.api.mcp as mcp

    for source in sorted(Path(mcp.__file__).parent.glob("*.py")):
        text = source.read_text(encoding="utf-8")
        if source.name == "table_edit.py":
            assert text.count("table_input(t)") == 1, "only editor_input wraps it"
            continue
        assert "table_edit.table_input(" not in text, source.name
