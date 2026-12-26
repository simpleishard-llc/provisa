# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ccc88dfa-3c66-4bcf-ab88-825801a57515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): a source connector supplies tags for the
tables and columns it registers, through its descriptor's ``supplied_tags`` hook. The table's first
registration applies them with origin source; a person's removal sticks, since a later sync neither
re-applies nor removes them; an unknown tag is refused naming the source and the tag. The checker
(REQ-1443) and Data Profiler (REQ-1934) connectors supply technical for their tables and columns;
a code source supplies the tags its ``@table tags=a,b,c`` metadata names.

A real tenant DB through the table repository (the single registration write path).
"""

# Requirements: REQ-1375, REQ-1443, REQ-1934, REQ-1993, REQ-2200

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import textwrap
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select, update

from provisa.codesource.manifest import (
    PYTHON_RULES,
    Export,
    Manifest,
    ManifestRefused,
    manifest_from_json,
    manifest_json,
    read_manifest,
)
from provisa.codesource.table import supplied_by
from provisa.core import source_type_descriptor as std
from provisa.core.models import Column, Table, TagAssignment
from provisa.core.ontology_exclusion import EXCLUDING_TAG
from provisa.core.registration_tags import (
    SOURCE,
    SuppliedTagRefused,
    SuppliedTags,
)
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, registered_tables, sources, tag_assignments

pytestmark = pytest.mark.unit


@asynccontextmanager
async def _conn(control_plane, source_type: str):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="src", type=source_type))
    async with control_plane.org().acquire() as conn:
        yield conn


def _tbl(name: str = "scan_results") -> Table:
    return Table(
        source_id="src",
        domain_id="d",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="rows_scanned", data_type="integer", visible_to=[]),
            Column(name="outcome", data_type="text", visible_to=[]),
            Column(
                name="_nf_since",
                data_type="text",
                visible_to=[],
                native_filter_type="query_arg",
                native_filter_required=False,
            ),
        ],
        view_sql="SELECT 1",
    )


async def _tags(conn, table_id: int) -> dict[tuple[str, str | None, str], str]:
    """Each assignment on the table or its columns: (object type, column, tag) -> origin."""
    rows = (
        await conn.execute_core(
            select(
                tag_assignments.c.object_type,
                tag_assignments.c.column_name,
                tag_assignments.c.base_tag_id,
                tag_assignments.c.tag_origin,
            ).where(tag_assignments.c.table_id == table_id)
        )
    ).fetchall()
    return {(r.object_type, r.column_name, r.base_tag_id): r.tag_origin for r in rows}


_TECHNICAL = {
    ("table", None, EXCLUDING_TAG): SOURCE,
    ("column", "rows_scanned", EXCLUDING_TAG): SOURCE,
    ("column", "outcome", EXCLUDING_TAG): SOURCE,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type", ["soda", "great_expectations", "data_profiler"])
async def test_checker_and_profiler_tables_arrive_technical(control_plane, source_type):
    async with _conn(control_plane, source_type) as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        assert await _tags(conn, table_id) == _TECHNICAL


@pytest.mark.asyncio
async def test_a_column_the_source_tags_technical_takes_no_model_identifier(control_plane):
    """``check_name`` is a soft identifier by its name (REQ-2141); the checker supplies technical
    for it, and a technical column identifies nothing."""
    table = _tbl()
    table.columns[0] = Column(name="check_name", data_type="text", visible_to=[])
    async with _conn(control_plane, "soda") as conn:
        table_id = await table_repo.upsert(conn, table)
        assert await _tags(conn, table_id) == {
            ("table", None, EXCLUDING_TAG): SOURCE,
            ("column", "check_name", EXCLUDING_TAG): SOURCE,
            ("column", "outcome", EXCLUDING_TAG): SOURCE,
        }


@pytest.mark.asyncio
async def test_a_source_that_supplies_nothing_tags_nothing(control_plane):
    async with _conn(control_plane, "postgresql") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        assert await _tags(conn, table_id) == {}


@pytest.mark.asyncio
async def test_a_removed_source_tag_stays_removed_across_a_resync(control_plane):
    async with _conn(control_plane, "soda") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        table_key = TagAssignment(
            tag_id=EXCLUDING_TAG, object_type="table", table_id=table_id
        ).object_key()
        column_key = TagAssignment(
            tag_id=EXCLUDING_TAG, object_type="column", table_id=table_id, column_name="outcome"
        ).object_key()
        assert await tag_repo.unassign(conn, EXCLUDING_TAG, table_key, "table")
        assert await tag_repo.unassign(conn, EXCLUDING_TAG, column_key, "column")
        await table_repo.upsert(conn, _tbl())
        assert await _tags(conn, table_id) == {
            ("column", "rows_scanned", EXCLUDING_TAG): SOURCE,
        }


def _supplying(monkeypatch, supplied: SuppliedTags) -> None:
    """The postgresql type's descriptor, its hook supplying ``supplied``."""
    real = std.descriptor

    def hook(table, manifest):
        return supplied

    def patched(source_type: str):
        found = real(source_type)
        if source_type == "postgresql":
            return dataclasses.replace(found, supplied_tags=hook)
        return found

    monkeypatch.setattr(std, "descriptor", patched)


@pytest.mark.asyncio
async def test_an_unknown_supplied_tag_is_refused_naming_the_source_and_the_tag(
    control_plane, monkeypatch
):
    _supplying(monkeypatch, SuppliedTags(table=("no_such_tag",)))
    async with _conn(control_plane, "postgresql") as conn:
        with pytest.raises(SuppliedTagRefused) as refused:
            await table_repo.upsert(conn, _tbl())
    assert "'src'" in str(refused.value) and "'no_such_tag'" in str(refused.value)
    assert refused.value.params == {"source": "src", "tag": "no_such_tag"}


@pytest.mark.asyncio
async def test_a_supplied_tag_for_another_object_kind_is_refused(control_plane, monkeypatch):
    """``identifier`` applies to a column, never to a table."""
    from provisa.core.class_identifiers import IDENTIFIER_TAG

    _supplying(monkeypatch, SuppliedTags(table=(IDENTIFIER_TAG,)))
    async with _conn(control_plane, "postgresql") as conn:
        with pytest.raises(SuppliedTagRefused) as refused:
            await table_repo.upsert(conn, _tbl())
    assert refused.value.params == {"source": "src", "tag": IDENTIFIER_TAG}


_CODE = Manifest(
    exports=(Export("scan_results", "table", "", (), None, tags=("deprecated",)),),
    types={},
)


async def _applied(conn, table_id: int) -> bool:
    return (
        await conn.execute_core(
            select(registered_tables.c.source_tags_applied).where(
                registered_tables.c.id == table_id
            )
        )
    ).scalar_one()


def _no_prepare(monkeypatch) -> None:
    """Preparing code (installing and reading it) refused: the seed and a rebuild never do."""
    from provisa.codesource import source as code_source

    async def refused(*args, **kwargs):
        raise AssertionError("code was prepared")

    monkeypatch.setattr(code_source, "prepare", refused)
    monkeypatch.setattr(code_source, "_prepare", refused)


@pytest.mark.asyncio
async def test_admin_registration_applies_a_code_tables_tags_with_the_code_it_read(
    control_plane, monkeypatch
):
    """Admin registration prepares the code to check the table; the manifest it read is the
    tags' source, applied at the first registration with origin source."""
    _no_prepare(monkeypatch)
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl(), manifest=_CODE)
        assert await _tags(conn, table_id) == {("table", None, "deprecated"): SOURCE}
        assert await _applied(conn, table_id)


@pytest.mark.asyncio
async def test_admin_registration_refuses_an_unknown_code_tag(control_plane, monkeypatch):
    _no_prepare(monkeypatch)
    code = Manifest(
        exports=(Export("scan_results", "table", "", (), None, tags=("no_such_tag",)),),
        types={},
    )
    async with _conn(control_plane, "python") as conn:
        with pytest.raises(SuppliedTagRefused) as refused:
            await table_repo.upsert(conn, _tbl(), manifest=code)
    assert refused.value.params == {"source": "src", "tag": "no_such_tag"}


@pytest.mark.asyncio
async def test_admin_registration_reads_the_code_it_checked_the_table_against(
    control_plane, monkeypatch
):
    """registration_manifest: the code source's prepared manifest; None for any other type."""
    from types import SimpleNamespace

    from provisa.api.admin import _query_api_registration as registration
    from provisa.codesource import source as code_source
    from provisa.core.models import Source

    async def registered(state, conn=None):
        return [Source(id="src", type="python", mapping={})]

    async def prepare(source_id, source_type, mapping, ctx):
        return SimpleNamespace(manifest=_CODE)

    async def context(state):
        return None

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", registered)
    monkeypatch.setattr(code_source, "prepare", prepare)
    monkeypatch.setattr(code_source, "context_for", context)
    async with _conn(control_plane, "python") as conn:
        assert await registration.registration_manifest(conn, _tbl()) is _CODE
        await conn.execute_core(update(sources).values(type="postgresql"))
        assert await registration.registration_manifest(conn, _tbl()) is None


@pytest.mark.asyncio
async def test_a_seeded_code_table_prepares_no_code_and_waits_for_its_first_read(
    control_plane, monkeypatch
):
    """The seed and a rebuild register a code table with no code read: no tags, not marked."""
    _no_prepare(monkeypatch)
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        assert await _tags(conn, table_id) == {}
        assert not await _applied(conn, table_id)


@pytest.mark.asyncio
async def test_a_seeded_code_table_takes_its_tags_once_at_its_codes_first_read(control_plane):
    from provisa.codesource.table import apply_at_first_read, forget_settled

    db = control_plane.org()
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
    await apply_at_first_read(db, "default", "src", _CODE)
    async with db.acquire() as conn:
        assert await _tags(conn, table_id) == {("table", None, "deprecated"): SOURCE}
        assert await _applied(conn, table_id)
        key = TagAssignment(tag_id="deprecated", object_type="table", table_id=table_id)
        assert await tag_repo.unassign(conn, "deprecated", key.object_key(), "table")
    # A later prepare (the process restarted, the source edited) applies nothing again.
    forget_settled("src")
    await apply_at_first_read(db, "default", "src", _CODE)
    async with db.acquire() as conn:
        assert await _tags(conn, table_id) == {}


async def _stated_removed(conn) -> tuple[list[str], dict[str, list[str]]]:
    """What a configuration export says was removed: the table's tags, and each column's."""
    from provisa.core.store_config import store_model

    [table] = (await store_model(conn))["tables"]
    return table.get("removed_source_tags", []), {
        c["name"]: c["removed_source_tags"] for c in table["columns"] if "removed_source_tags" in c
    }


@pytest.mark.asyncio
async def test_an_export_states_a_tables_and_a_columns_removed_source_tags(
    control_plane, monkeypatch
):
    _supplying(
        monkeypatch,
        SuppliedTags(
            table=(EXCLUDING_TAG,),
            columns={"rows_scanned": (EXCLUDING_TAG,), "outcome": (EXCLUDING_TAG,)},
        ),
    )
    async with _conn(control_plane, "postgresql") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        assert await _stated_removed(conn) == ([], {})
        for column in (None, "outcome"):
            kind = "table" if column is None else "column"
            key = TagAssignment(
                tag_id=EXCLUDING_TAG, object_type=kind, table_id=table_id, column_name=column
            )
            assert await tag_repo.unassign(conn, EXCLUDING_TAG, key.object_key(), kind)
        assert await _stated_removed(conn) == ([EXCLUDING_TAG], {"outcome": [EXCLUDING_TAG]})


@pytest.mark.asyncio
async def test_a_first_registration_leaves_off_what_its_configuration_says_was_removed(
    control_plane,
):
    """A column whose technical was removed takes no tag of the model's in its place, as it has
    none in the store the removal was made in."""
    table = _tbl()
    table.removed_source_tags = [EXCLUDING_TAG]
    table.columns[0] = Column(
        name="check_name", data_type="text", visible_to=[], removed_source_tags=[EXCLUDING_TAG]
    )
    async with _conn(control_plane, "soda") as conn:
        table_id = await table_repo.upsert(conn, table)
        assert await _tags(conn, table_id) == {("column", "outcome", EXCLUDING_TAG): SOURCE}


@pytest.mark.asyncio
async def test_a_waiting_code_table_keeps_what_its_configuration_says_was_removed(control_plane):
    """Loaded from a configuration a code table waits for its code's first read: the removal is
    held until then, stated by an export meanwhile and after it."""
    from provisa.codesource.table import apply_at_first_read, forget_settled

    code = Manifest(
        exports=(
            Export("scan_results", "table", "", (), None, tags=("deprecated", EXCLUDING_TAG)),
        ),
        types={},
    )
    table = _tbl()
    table.removed_source_tags = ["deprecated"]
    db = control_plane.org()
    forget_settled("src")
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, table)
        assert await _stated_removed(conn) == (["deprecated"], {})
    await apply_at_first_read(db, "default", "src", code)
    async with db.acquire() as conn:
        assert await _tags(conn, table_id) == {("table", None, EXCLUDING_TAG): SOURCE}
        assert await _stated_removed(conn) == (["deprecated"], {})


@pytest.mark.asyncio
async def test_preparing_a_code_source_applies_its_waiting_tables_tags(
    control_plane, monkeypatch, tmp_path
):
    """The real path: ``source.prepare`` (an attach or a read prepares the source this way), the
    language's install and read stood in for by the manifest they would give."""
    from provisa.codesource import source as code_source
    from provisa.codesource.table import forget_settled
    from provisa.codesource.worker import HostCommand
    from provisa.python import prepare as python_prepare

    def build(source_id, config, code, lock, ctx):
        # A host given no services grant: it declares no secrets (code_source.granted).
        host = HostCommand(argv=lambda _a: [], env={}, cwd=tmp_path)
        return code_source.Prepared(source_id, "hash-1", _CODE, host, ctx.org_id)

    async def no_code(config, ctx):
        return None

    monkeypatch.setattr(python_prepare, "prepare", build)
    monkeypatch.setattr(code_source, "_code_reference", no_code)
    forget_settled("src")
    db = control_plane.org()
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
    ctx = code_source.Context(None, [], [], None, "default", db, tmp_path / "code-bundles")  # type: ignore[arg-type]
    mapping = {"code": {"kind": "upload", "upload": "u1"}}
    await code_source.prepare("src", "python", mapping, ctx)
    async with db.acquire() as conn:
        assert await _tags(conn, table_id) == {("table", None, "deprecated"): SOURCE}
        assert await _applied(conn, table_id)


@pytest.mark.asyncio
async def test_the_tags_of_a_codes_first_read_are_a_model_change_of_their_own(control_plane):
    """Image run 49051809612: a declared source's code, prepared in the background to be pinned,
    tagged its waiting tables outside any model change and was refused, so it was never pinned. A
    read that prepares the code first (over a protocol, which opens no change) writes the same."""
    from provisa.codesource.table import apply_at_first_read, forget_settled
    from provisa.core import model_change
    from provisa.core.env_deploy import PROJECTED

    committed: list[str] = []

    async def _commit(conn, admin_db, org_id, env, schema, message, actor):
        committed.append(message)
        return "sha"

    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
    forget_settled("src")
    db = control_plane.org()
    db.model = model_change.ModelPlane("default", "prod")
    model_change.attach(
        object(),  # type: ignore[arg-type]
        commit=_commit,
        projected=PROJECTED,
        uri_org=lambda org_id: org_id,
    )
    try:
        await apply_at_first_read(db, "default", "src", _CODE)
    finally:
        model_change.detach()
    async with db.acquire() as conn:
        assert await _tags(conn, table_id) == {("table", None, "deprecated"): SOURCE}
    assert len(committed) == 1


def test_the_code_sources_supply_through_their_descriptors():
    for source_type in ("python", "go", "node", "rust"):
        assert std.descriptor(source_type).supplied_tags is not None, source_type
    for source_type in ("soda", "great_expectations", "data_profiler"):
        assert std.descriptor(source_type).supplied_tags is not None, source_type


# -- @table tags=a,b,c --------------------------------------------------------------------------


def _python_entry(name: str, *tag_lines: str) -> dict:
    """A function as Python's reader reports it (provisa/python/reader.py): a bare ``@name`` line
    under tags, an ``@name argument`` line under tag_arguments."""
    tags, arguments = [], []
    for line in tag_lines:
        tag, _, text = line.partition(" ")
        if text:
            arguments.append({"tag": tag, "text": text})
        else:
            tags.append(tag)
    return {
        "name": name,
        "tags": tags,
        "tag_arguments": arguments,
        "description": "",
        "signatures": [
            {
                "parameters": [],
                "returns": {"kind": "array", "element": {"kind": "ref", "name": "Row"}},
            }
        ],
    }


def _read(*entries: dict) -> Manifest:
    return read_manifest(
        {
            "exports": list(entries),
            "types": {
                "Row": {
                    "name": "Row",
                    "fields": [
                        {
                            "name": "id",
                            "optional": False,
                            "type": {"kind": "string"},
                            "description": "",
                        }
                    ],
                }
            },
        },
        PYTHON_RULES,
    )


def test_table_metadata_names_the_tables_tags():
    manifest = _read(_python_entry("loads", "table tags=technical,pii"))
    (export,) = manifest.exports
    assert export.kind == "table" and export.tags == ("technical", "pii")


def test_a_bare_table_names_no_tags():
    (export,) = _read(_python_entry("loads", "table")).exports
    assert export.kind == "table" and export.tags == ()


def test_nodes_bare_table_argument_names_no_tags():
    """Node's reader lists every tag under tag_arguments, a bare one with empty text."""
    entry = _python_entry("loads", "table")
    entry["tag_arguments"] = [{"tag": "table", "text": ""}]
    (export,) = _read(entry).exports
    assert export.tags == ()


@pytest.mark.parametrize(
    "line,problem",
    [
        ("table loader=3", "a @table's metadata is tags=a,b,c"),
        ("table tags=", "a tag is named, never empty"),
        ("table tags=a,,b", "a tag is named, never empty"),
        ("table tags=a,a", "each tag is named once"),
    ],
)
def test_bad_table_metadata_is_refused_by_name(line, problem):
    with pytest.raises(ManifestRefused) as refused:
        _read(_python_entry("loads", line))
    assert any(p.startswith("loads: ") and problem in p for p in refused.value.problems)


def test_table_tags_survive_the_kept_manifest():
    manifest = _read(_python_entry("loads", "table tags=technical"))
    assert manifest_from_json(manifest_json(manifest)) == manifest


def test_supplied_by_gives_the_functions_tags_on_the_table_alone():
    manifest = _read(_python_entry("scan_results", "table tags=technical"))
    assert supplied_by(manifest, _tbl()) == SuppliedTags(table=("technical",))


def test_pythons_reader_carries_table_metadata_to_the_manifest(tmp_path):
    """Python's own reader, run as Provisa runs it (``python reader.py <code> <entry>``)."""
    from provisa.python.source import READER

    (tmp_path / "source.py").write_text(
        textwrap.dedent(
            '''
            from dataclasses import dataclass


            @dataclass
            class Load:
                id: str


            def loads() -> list[Load]:
                """Each load the pipeline ran.

                @table tags=technical,deprecated
                """
                return []
            '''
        )
    )
    done = subprocess.run(
        [sys.executable, "-s", str(READER), str(tmp_path), "source"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"]},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    (export,) = read_manifest(json.loads(done.stdout), PYTHON_RULES).exports
    assert (export.name, export.kind, export.tags) == (
        "loads",
        "table",
        ("technical", "deprecated"),
    )
