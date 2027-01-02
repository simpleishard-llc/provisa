# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 524a63b1-d7dc-44d2-8ed9-4776fbb8088a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): an
admin's configuration import is answered the text proposal of each table it registers for the
first time, and tags only what the file states.

The import runs whole against a real control plane and a real DuckDB file read through its own
driver. Stood in for: the engine's catalogs, the schema build and the embedding
after an apply, and a second source's server, which is gone.
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio
import contextlib
import types
from typing import Any

import duckdb
import pytest
import yaml
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api import app_loaders, startup_seed
from provisa.api.admin import import_router, schema_query
from provisa.core import config_loader, domain_policy
from provisa.core.config_loader import parse_config_dict, seed_config
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.core.models import Table
from provisa.core.schema_org import registered_tables, sources, tag_assignments
from provisa.discovery import text_sample
from tests.unit.gate_identity import grant

NOTES = [f"The customer asked about order {n} and wants a call back soon." for n in range(30)]


async def _nothing(*_a: Any, **_k: Any) -> None:
    return None


@pytest.fixture
async def org(monkeypatch, control_plane, tmp_path):
    """An org whose DuckDB file holds two tables, and the tables its samples were read of."""
    from provisa.executor.pool import SourcePool
    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.runtime import EngineRuntime

    path = str(tmp_path / "d.duckdb")
    with duckdb.connect(path) as con:
        for table in ("tickets", "calls"):
            con.execute(f"CREATE TABLE {table} (id BIGINT PRIMARY KEY, notes TEXT, status TEXT)")
            con.executemany(f"INSERT INTO {table} VALUES (?, ?, 'open')", list(enumerate(NOTES)))
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
    pools = SourcePool()
    await pools.add("src", "duckdb", "", 0, path, "", "", made_at=0)
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"src": "duckdb", "docs": "mongodb"},
        "source_pools": pools,
        "federation_engine": EngineRuntime(build_duckdb_engine(), appmod.state),
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(config_loader, "register_sources", lambda *_a, **_k: [])
    monkeypatch.setattr(app_loaders, "_populate_source_catalog_names", lambda _config: None)
    monkeypatch.setattr(app_loaders, "_build_source_pools_and_enums", _nothing)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.vector.text_runtime.configuration_applied", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    monkeypatch.setattr("provisa.core.secrets_store.bound_to_request_org", contextlib.nullcontext)
    grant(monkeypatch, *STANDARD_ROLE_RIGHTS["org_admin"])
    monkeypatch.setattr(import_router, "has_capability_request", lambda *_a: True)
    monkeypatch.setattr(import_router, "platform_rights", lambda _identity: set())
    monkeypatch.setattr(import_router, "require_roles_definable", _nothing)

    sampled: list[str] = []
    read = text_sample.read_sample

    async def counted(state, source, schema_name, table_name, columns):
        sampled.append(table_name)
        return await read(state, source, schema_name, table_name, columns)

    monkeypatch.setattr(text_sample, "read_sample", counted)
    listed = schema_query.resolve_available_columns_metadata

    async def reached(source_id, *named):
        if source_id == "docs":
            raise OSError("the server is gone")
        return await listed(source_id, *named)

    monkeypatch.setattr(schema_query, "resolve_available_columns_metadata", reached)
    yield types.SimpleNamespace(db=db, path=path, sampled=sampled)
    await pools.close_all()
    domain_policy.reset_all()


def _table(name: str, source: str = "src", **extra: Any) -> dict:
    typed = {"id": "bigint", "notes": "text", "status": "text"}
    return {
        "source_id": source,
        "domain_id": "support",
        "schema": "main",
        "table": name,
        "columns": [
            {"name": c, "data_type": t, "visible_to": ["agent"], "is_primary_key": c == "id"}
            for c, t in typed.items()
        ],
        **extra,
    }


def _file(org, *tables: dict, **extra: Any) -> dict:
    return {
        "sources": [
            {"id": "src", "type": "duckdb", "path": org.path},
            {"id": "docs", "type": "mongodb", "host": "h", "port": 27017, "database": "d"},
        ],
        "domains": [{"id": "support"}],
        "roles": [
            {
                "id": "agent",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["support"],
            }
        ],
        "tables": list(tables),
        **extra,
    }


async def _import(raw: dict, *, dry_run: bool = False) -> Any:
    # The organization's administrator, whose role the ``org`` fixture installs.
    held = ["test_role"]
    request: Any = types.SimpleNamespace(
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="ada", roles=held, acting_roles=held),
            role="test_role",
        )
    )
    return await import_router.apply_import(
        import_router.ImportApplyRequest(config_yaml=yaml.safe_dump(raw), dry_run=dry_run), request
    )


async def _prose_tags(db) -> set[str]:
    t = tag_assignments.c
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(t.column_name).where(t.base_tag_id == "natural_language")
        )
        return {r.column_name for r in rows.fetchall()}


async def test_an_import_is_answered_the_proposal_of_each_table_it_registers_first(org):
    answer = await _import(_file(org, _table("tickets")))
    (got,) = answer.model_dump(mode="json")["text_proposals"]
    assert (got["source_id"], got["schema_name"], got["table_name"]) == ("src", "main", "tickets")
    said = got["proposal"]
    assert (said["status"], said["key"]) == ("sampled", ["id"])
    assert {c["name"]: c["ticked"] for c in said["columns"]} == {"notes": True, "status": False}
    assert await _prose_tags(org.db) == set()

    # Applied again beside a new table: only the new one is registered for the first time.
    again = await _import(_file(org, _table("tickets"), _table("calls")))
    assert [p.table_name for p in again.text_proposals] == ["calls"]
    assert org.sampled == ["tickets", "calls"]


async def test_the_import_tags_only_what_the_file_states(org):
    stated = {
        "tag_id": "natural_language",
        "object_type": "column",
        "table_ref": "src.main.tickets",
        "column_name": "status",
    }
    answer = await _import(_file(org, _table("tickets"), tag_assignments=[stated]))
    (got,) = answer.text_proposals
    assert [c["name"] for c in got.proposal["columns"] if c["ticked"]] == ["notes"]
    assert await _prose_tags(org.db) == {"status"}


async def test_a_sample_that_fails_is_said_beside_the_others_and_the_import_stands(org):
    """The table is named as it was registered (REQ-471), so a second import holds it already."""
    raw = _file(org, _table("CallLog", "docs"), _table("tickets"))
    answer = await _import(raw)
    failed, sampled = answer.text_proposals
    assert (failed.proposal["status"], failed.proposal["error"]) == (
        "failed",
        "the server is gone",
    )
    assert sampled.proposal["status"] == "sampled"
    async with org.db.acquire() as conn:
        rows = await conn.execute_core(select(registered_tables.c.table_name))
        assert {r.table_name for r in rows.fetchall()} == {failed.table_name, "tickets"}
    assert (await _import(raw)).text_proposals == []


async def test_a_withdrawn_table_is_not_read(org):
    answer = await _import(_file(org, _table("tickets", withdrawn=True)))
    assert [p.proposal["status"] for p in answer.text_proposals] == ["not_read"]
    assert org.sampled == []


async def test_a_dry_run_registers_nothing_and_samples_nothing(org, monkeypatch):
    async def report(_config, _contract_right):
        return import_router.ImportDryRunReport(
            changes=True,
            unchanged=0,
            sections={},
            unreachable_change_feeds=[],
            agents=[],
            not_run=[],
        )

    monkeypatch.setattr(import_router, "_dry_run_report", report)
    answer = await _import(_file(org, _table("tickets")), dry_run=True)
    assert answer.text_proposals == [] and org.sampled == []


async def test_a_first_start_reads_no_sample(org):
    async with org.db.acquire() as conn:
        assert await seed_config(parse_config_dict(_file(org, _table("tickets"))), conn)
    assert org.sampled == []


async def _upload(monkeypatch, tmp_path, raw: dict) -> dict:
    """PUT /admin/config with ``raw``, the deployment's reload stood in for."""
    from provisa.api.admin import capabilities, settings_router

    monkeypatch.setenv("PROVISA_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(settings_router, "require_deployment_settings", lambda _request: None)
    monkeypatch.setattr(capabilities, "has_capability_request", lambda *_a: True)
    monkeypatch.setattr(appmod, "_load_and_build", _nothing)
    body = yaml.safe_dump(raw).encode()

    async def _body() -> bytes:
        return body

    request: Any = types.SimpleNamespace(
        body=_body,
        state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="ada", roles=[])),
    )
    return await settings_router.upload_config(request)


async def test_a_config_upload_is_answered_the_proposals_as_an_import_is(
    org, monkeypatch, tmp_path
):
    answer = await _upload(monkeypatch, tmp_path, _file(org, _table("tickets")))
    assert answer["success"] is True, answer
    (got,) = answer["text_proposals"]
    assert (got["source_id"], got["schema_name"], got["table_name"]) == ("src", "main", "tickets")
    assert {c["name"]: c["ticked"] for c in got["proposal"]["columns"]} == {
        "notes": True,
        "status": False,
    }
    assert await _prose_tags(org.db) == set()

    again = await _upload(monkeypatch, tmp_path, _file(org, _table("tickets"), _table("calls")))
    assert [p["table_name"] for p in again["text_proposals"]] == ["calls"]
    assert org.sampled == ["tickets", "calls"]


async def test_the_samples_of_one_apply_run_together_within_the_bound(monkeypatch):
    """A large import is answered after its slowest few samples, not after the sum of them all."""
    from provisa.api.admin import _text_proposal
    from provisa.api.admin.types import TextProposalType

    running = 0
    most = 0

    async def proposal(input: Any) -> TextProposalType:
        nonlocal running, most
        running += 1
        most = max(most, running)
        for _ in range(3):
            await asyncio.sleep(0)
        running -= 1
        return TextProposalType(status="sampled", key=[input.table_name])

    monkeypatch.setattr(_text_proposal, "registered_proposal", proposal)
    bound = import_router.SAMPLES_AT_ONCE
    tables = [Table.model_validate(_table(f"t{n}")) for n in range(bound * 2 + 1)]
    answered = await import_router.text_proposals_of(tables)
    assert most == bound
    assert [p.table_name for p in answered] == [t.table_name for t in tables]
    assert [p.proposal["key"] for p in answered] == [[t.table_name] for t in tables]
