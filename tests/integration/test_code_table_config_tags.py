# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e3535b86-1e29-4a51-8494-f19fe7f319b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1375 (amended 2026-12-09): a code table first registered by a configuration load keeps its
``@table tags=`` for its code's first read.

The configuration is a YAML file with one Python source (a directory of code) and one table of it.
Its load registers the table inside the apply's transaction and prepares no code, so the table
waits, untagged and unclaimed. The source's first prepare -- the real install and read of its code,
as an attach or a read prepares it -- applies the tags the function's ``@table`` metadata names,
of origin source. A later load of the same file neither removes them nor applies them again.

The control plane is the session's PostgreSQL (tests/conftest.py ``control_plane``)."""

# Requirements: REQ-1375, REQ-1993, REQ-1919

from __future__ import annotations

import contextlib
import textwrap

import pytest
import yaml
from sqlalchemy import insert, select

from provisa.codesource import source as code_source
from provisa.codesource.table import forget_settled
from provisa.core import secrets_store
from provisa.core.config_loader import apply_config, parse_config, seed_config
from provisa.core.registration_tags import SOURCE
from provisa.core.schema_org import registered_tables, sources, tag_assignments

pytestmark = [pytest.mark.integration]

_SOURCE = "tagged-code"
_CODE = '''
from dataclasses import dataclass


@dataclass
class Row:
    id: int
    name: str


def rows() -> list[Row]:
    """Every row.

    @table tags=technical,deprecated
    """
    return [Row(1, "one")]
'''
_TAGS = {("table", None, "technical"): SOURCE, ("table", None, "deprecated"): SOURCE}


@pytest.fixture
def code_dir(tmp_path, monkeypatch):
    """The source's code, a directory under the operator's allowed ones (REQ-2121)."""
    allowed = tmp_path / "allowed"
    (allowed / "tagged").mkdir(parents=True)
    (allowed / "tagged" / "tagged.py").write_text(textwrap.dedent(_CODE))
    monkeypatch.setattr(
        "provisa.core.source_downloads.download_roots", lambda: [str(allowed.resolve())]
    )
    monkeypatch.setattr("provisa.core.secrets_providers.many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():  # the source carries no secret reference
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setattr(code_source, "_prepared", {})
    forget_settled(_SOURCE)
    return allowed / "tagged"


def _config_file(tmp_path, code_dir) -> str:
    mapping = {"runtime": "python", "code": {"kind": "directory", "path": str(code_dir)}}
    raw = {
        "sources": [{"id": _SOURCE, "type": "python", "mapping": mapping}],
        "domains": [{"id": "warehouse"}],
        "roles": [
            {
                "id": "steward",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["warehouse"],
            }
        ],
        "tables": [
            {
                "source_id": _SOURCE,
                "domain_id": "warehouse",
                "schema": "default",
                "table": "rows",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": ["steward"]},
                    {"name": "name", "data_type": "varchar", "visible_to": ["steward"]},
                ],
            }
        ],
        "relationships": [],
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw))
    return str(path)


async def _state(db) -> tuple[dict, bool]:
    """The table's source-supplied tag assignments ((object type, column, tag) -> origin) and its
    claim mark. Model-origin first-registration tags (REQ-2141, e.g. identifier on ``name``) are
    another origin's and are not under test here."""
    async with db.acquire() as conn:
        table_id, applied = (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.source_tags_applied).where(
                    registered_tables.c.source_id == _SOURCE,
                    registered_tables.c.table_name == "rows",
                )
            )
        ).one()
        rows = (
            await conn.execute_core(
                select(
                    tag_assignments.c.object_type,
                    tag_assignments.c.column_name,
                    tag_assignments.c.base_tag_id,
                    tag_assignments.c.tag_origin,
                ).where(
                    tag_assignments.c.table_id == table_id,
                    tag_assignments.c.tag_origin == SOURCE,
                )
            )
        ).fetchall()
    return {(r.object_type, r.column_name, r.base_tag_id): r.tag_origin for r in rows}, applied


async def _prepare(db, tmp_path) -> None:
    """The source's first read prepares it: its code installed and read for real."""
    async with db.acquire() as conn:
        (mapping,) = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == _SOURCE))
        ).one()
    ctx = code_source.Context(
        cache_root=tmp_path / "runtime-deps",
        registries=[],
        egress=[],
        admin_db=None,  # type: ignore[arg-type]  # a directory's code reads no upload
        org_id="default",
        model_db=db,
        bundles=tmp_path / "code-bundles",
    )
    ready = await code_source.prepare(_SOURCE, "python", dict(mapping), ctx)
    assert [e.tags for e in ready.manifest.exports if e.name == "rows"] == [
        ("technical", "deprecated")
    ]


@pytest.mark.asyncio
async def test_a_config_loaded_code_table_takes_its_tags_at_its_codes_first_read_and_keeps_them(
    control_plane, code_dir, tmp_path
):
    db = control_plane.org()
    async with db.acquire() as conn:
        # The built-in source views are registered on, which the startup seed creates first.
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
    config = parse_config(_config_file(tmp_path, code_dir))

    async with db.acquire() as conn:
        assert await seed_config(config, conn)
    # Registered inside the load's transaction with no code read: it waits for its code.
    assert await _state(db) == ({}, False)

    await _prepare(db, tmp_path)
    assert await _state(db) == (_TAGS, True)

    # A later load of the same file keeps them; the next prepare applies nothing again.
    async with db.acquire() as conn:
        await apply_config(parse_config(_config_file(tmp_path, code_dir)), conn)
    assert await _state(db) == (_TAGS, True)
    code_source._prepared.clear()
    forget_settled(_SOURCE)
    await _prepare(db, tmp_path)
    assert await _state(db) == (_TAGS, True)
