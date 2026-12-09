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
from sqlalchemy import insert, select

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
from provisa.core.schema_org import domains, sources, tag_assignments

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

    async def hook(conn, table):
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


@pytest.mark.asyncio
async def test_a_code_sources_table_tags_are_applied_at_first_registration(
    control_plane, monkeypatch
):
    """The code source's hook reads its code; here the read code is given."""
    from provisa.codesource import table as code_table

    manifest = Manifest(
        exports=(Export("scan_results", "table", "", (), None, tags=("deprecated",)),),
        types={},
    )

    async def read(conn, table):
        return supplied_by(manifest, table)

    monkeypatch.setattr(code_table, "supplied_tags", read)
    async with _conn(control_plane, "python") as conn:
        table_id = await table_repo.upsert(conn, _tbl())
        assert await _tags(conn, table_id) == {("table", None, "deprecated"): SOURCE}


def test_the_code_sources_supply_through_their_descriptors():
    for source_type in ("python", "go", "node", "rust", "spark"):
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
