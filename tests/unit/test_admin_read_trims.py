# Copyright (c) 2026 Kenneth Stott
# Canary: 3b6d8e14-7f29-4a50-9c83-d1e5a2f70b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Owner contact details and tag assignments follow the caller's rights."""

# Requirements: REQ-609, REQ-1377, REQ-1530, REQ-1634

from __future__ import annotations

import types
from unittest.mock import AsyncMock, patch

import provisa.api.app as appmod
from provisa.api.admin.schema_query import Query
from provisa.core.schema_org import reference_document_tags, tag_assignments
from tests.unit.gate_identity import grant


class _Rows:
    def __init__(self, rows):
        self._rows = [types.SimpleNamespace(**r) for r in rows]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    """Answers each query from the table it selects from; the assignment list comes from the repo."""

    def __init__(self, tables):
        self._tables = tables

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def execute_core(self, stmt):
        name = stmt.get_final_froms()[0].name if hasattr(stmt, "get_final_froms") else ""
        for key, rows in self._tables.items():
            if key in str(stmt):
                return _Rows(rows)
        raise AssertionError(f"unexpected query on {name}: {stmt}")


class _Pool:
    def __init__(self, tables):
        self._tables = tables

    def acquire(self):
        return _Conn(self._tables)


# --- resolveOwners ---------------------------------------------------------------------------


_OWNER_TABLES = {
    "FROM roles": [{"id": "steward"}],
    "user_role_assignments": [
        {"user_id": "u1", "display_name": "Ada Lovelace", "email": "ada@example.com"}
    ],
}


async def _owners(monkeypatch, info, refs):
    # The role lookup selects from roles; the member lookup selects from user_role_assignments.
    class Conn(_Conn):
        async def execute_core(self, stmt):
            text = str(stmt)
            if "user_role_assignments" in text:
                return _Rows(_OWNER_TABLES["user_role_assignments"])
            if "FROM roles" in text:
                return _Rows([{"id": refs[0]}] if refs[0] == "steward" else [])
            return _Rows([])

    class Pool:
        def acquire(self):
            return Conn({})

    monkeypatch.setattr(appmod.state, "model_db", Pool())
    return await Query().resolve_owners(info, refs)


def _bound(request):
    request.state.active_org_id = "acme"


async def test_owner_contact_details_go_to_a_user_management_holder(monkeypatch):
    info, request = grant(monkeypatch, "user_management")
    _bound(request)
    (owner,) = await _owners(monkeypatch, info, ["steward"])
    assert (owner.user_id, owner.display_name, owner.email) == (
        "u1",
        "Ada Lovelace",
        "ada@example.com",
    )


async def test_everyone_else_gets_the_display_name_only(monkeypatch):
    info, request = grant(monkeypatch, "query_development")
    _bound(request)
    (owner,) = await _owners(monkeypatch, info, ["steward"])
    assert (owner.user_id, owner.display_name, owner.email) == (None, "Ada Lovelace", None)
    # An unmatched ref is the caller's own input: shown as the name, not as an id.
    (echo,) = await _owners(monkeypatch, info, ["someone"])
    assert (echo.user_id, echo.display_name, echo.email) == (None, "someone", None)


# --- tagAssignments --------------------------------------------------------------------------

_ASSIGNMENTS = [
    {
        "tag_id": "pii",
        "object_type": "table",
        "table_id": 1,
        "source_id": None,
        "column_name": None,
        "relationship_id": None,
        "command_name": None,
        "table_ref": "s.p.a",
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "pii",
        "object_type": "column",
        "table_id": 2,
        "source_id": None,
        "column_name": "c",
        "relationship_id": None,
        "command_name": None,
        "table_ref": "s.p.b",
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "relationship",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": "r1",
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "relationship",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": "r2",
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "relationship",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": "r3",
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "relationship",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": "r4",
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "command",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": None,
        "command_name": "fn_sales",
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "command",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": None,
        "command_name": "hook_hr",
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "command",
        "table_id": None,
        "source_id": None,
        "column_name": None,
        "relationship_id": None,
        "command_name": "fn_nodomain",
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "source",
        "table_id": None,
        "source_id": "s_sales",
        "column_name": None,
        "relationship_id": None,
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "source",
        "table_id": None,
        "source_id": "s_hr",
        "column_name": None,
        "relationship_id": None,
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
    {
        "tag_id": "t",
        "object_type": "source",
        "table_id": None,
        "source_id": "s_open",
        "column_name": None,
        "relationship_id": None,
        "command_name": None,
        "table_ref": None,
        "reason": None,
        "expires_on": None,
    },
]


# REQ-2208: the library's tags, read alongside the model's: a document in sales, a section of a
# document in hr, and a section of an enterprise-wide ("*") document; the gate reads each as its
# document is read.
_LIBRARY_ASSIGNMENTS = [
    {"tag_id": "t", "object_type": "document", "document_id": 10, "section_heading": None},
    {"tag_id": "t", "object_type": "section", "document_id": 20, "section_heading": "Pay"},
    {"tag_id": "t", "object_type": "section", "document_id": 30, "section_heading": "Scope"},
]
_LIBRARY_DOMAINS = {10: ["sales"], 20: ["hr"], 30: ["*"]}


def _model_row(row):
    """An assignment as list_assignments answers it: every tag_assignments column, then the
    joined table_ref."""
    return {**dict.fromkeys(tag_assignments.c.keys()), "table_ref": None, **row}


def _library_row(row):
    """A library tag as list_library_assignments answers it: every model object's column None."""
    return {
        **dict.fromkeys(tag_assignments.c.keys()),
        **dict.fromkeys(reference_document_tags.c.keys()),
        "table_ref": None,
        **row,
    }


class _TagConn(_Conn):
    async def execute_core(self, stmt):
        text = str(stmt)
        if "FROM registered_tables" in text:
            return _Rows([{"id": 1, "domain_id": "sales"}, {"id": 2, "domain_id": "hr"}])
        if "FROM relationships" in text:
            return _Rows(
                [
                    {"id": "r1", "source_table_id": 1, "target_table_id": 1},
                    {"id": "r2", "source_table_id": 2, "target_table_id": 2},
                    {"id": "r3", "source_table_id": 1, "target_table_id": 2},
                    {"id": "r4", "source_table_id": 1, "target_table_id": None},
                ]
            )
        if "FROM sources" in text:
            return _Rows(
                [
                    {"id": "s_sales", "allowed_domains": ["sales", "x"]},
                    {"id": "s_hr", "allowed_domains": ["hr"]},
                    {"id": "s_open", "allowed_domains": []},
                ]
            )
        if "FROM tracked_functions" in text:
            return _Rows(
                [
                    {"name": "fn_sales", "domain_id": "sales"},
                    {"name": "fn_nodomain", "domain_id": ""},
                ]
            )
        if "FROM tracked_webhooks" in text:
            return _Rows([{"name": "hook_hr", "domain_id": "hr"}])
        raise AssertionError(text)


class _TagPool:
    def acquire(self):
        return _TagConn({})


async def _assignments(monkeypatch, domain_access):
    info, request = grant(monkeypatch, "query_development")
    request.state.active_org_id = "acme"
    monkeypatch.setattr(
        appmod.state,
        "roles",
        {"test_role": {"capabilities": ["query_development"], "domain_access": domain_access}},
        raising=False,
    )
    monkeypatch.setattr(appmod.state, "model_db", _TagPool())
    with (
        patch(
            "provisa.core.repositories.tag.list_assignments",
            new=AsyncMock(return_value=[_model_row(r) for r in _ASSIGNMENTS]),
        ),
        patch(
            "provisa.core.repositories.tag.list_library_assignments",
            new=AsyncMock(return_value=[_library_row(r) for r in _LIBRARY_ASSIGNMENTS]),
        ),
        patch(
            "provisa.reference_library.store.documents",
            new=AsyncMock(
                return_value=[
                    types.SimpleNamespace(id=i, domains=d) for i, d in _LIBRARY_DOMAINS.items()
                ]
            ),
        ),
        patch("provisa.core.domain_policy.single_domain", return_value=False),
        # REQ-2208: the assignments' citations and the tags' citation flags, none here.
        patch("provisa.core.repositories.tag.assignment_citations", new=AsyncMock(return_value={})),
        patch("provisa.core.repositories.tag.list_all", new=AsyncMock(return_value=[])),
    ):
        return await Query().tag_assignments(info)


def _keys(seen):
    return [
        a.table_id or a.relationship_id or a.command_name or a.source_id or a.document_id
        for a in seen
    ]


async def test_an_unrestricted_caller_sees_every_assignment(monkeypatch):
    seen = await _assignments(monkeypatch, ["*"])
    assert len(seen) == len(_ASSIGNMENTS) + len(_LIBRARY_ASSIGNMENTS)


async def test_a_domain_scoped_caller_sees_only_objects_in_their_domains(monkeypatch):
    seen = await _assignments(monkeypatch, ["sales"])
    # sales table and its relationship, the sales command, the command with no domain, the source
    # allowed in sales and the source with no allowed_domains; not hr's table/column/webhook/source.
    # r1 (both ends in sales) and r4 (function target, no second table) are shown; r3 (target in hr)
    # is hidden although its source is in scope, and r2 (both ends in hr) is hidden. Of the
    # library's: the sales document's tag and the enterprise-wide document's section, not hr's.
    assert _keys(seen) == [1, "r1", "r4", "fn_sales", "fn_nodomain", "s_sales", "s_open", 10, 30]
