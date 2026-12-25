# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7d1b5e02-93c4-4f6a-8e27-b04a6c9d18f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the Entity Resolution page's worked example, read off the page, run as a deployment
runs it. The page's entity is built twice on one store, without its cross-reference table and then
with it, and the page's SQL gives the tables the page shows. The tables the page names are the ones
Provisa serves, and the tools it lists are the ones the MCP server offers."""

# Requirements: REQ-2281, REQ-1923

from __future__ import annotations

import contextlib
import copy
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml
from sqlglot import exp

from provisa.core.config_loader import apply_config, parse_config_dict
from tests.helpers import KEYRING

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_PAGE = _DOCS / "entity-resolution.md"

#: The two systems' records and the MDM's crosswalk, as the page describes them.
ROWS: dict[str, tuple[str, list[tuple]]] = {
    "accounts": ("id INTEGER, name VARCHAR", [(1007, "Acme Corp"), (1008, "Globex")]),
    "vendors": (
        "country VARCHAR, vendor_no INTEGER, name VARCHAR",
        [("US", 88, "ACME Holdings"), ("US", 91, "Globex Inc.")],
    ),
    "customer_xref": (
        "master_id VARCHAR, system VARCHAR, record_key VARCHAR",
        [("M-1", "salesforce", "1007"), ("M-1", "netsuite", "US|88")],
    ),
}
_SOURCES = {"crm": "accounts", "erp": "vendors", "mdm": "customer_xref"}
_KEYS = {"accounts": ("id",), "vendors": ("country", "vendor_no"), "customer_xref": ()}


def _blocks(language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```$", _PAGE.read_text(), re.M | re.S)


def _config(*, crosswalk: bool) -> dict[str, Any]:
    """The page's entity over the example's three sources."""
    [block] = _blocks("yaml")
    terms = copy.deepcopy(yaml.safe_load(block)["glossary_terms"])
    if not crosswalk:
        del terms[0]["entity"]["crosswalks"]
    tables = []
    for domain, table in _SOURCES.items():
        columns = [c.split() for c in ROWS[table][0].split(", ")]
        tables.append(
            {
                "source_id": domain,
                "domain_id": domain,
                "schema": "public",
                "table": table,
                **({} if domain == "mdm" else {"class_term": "company"}),
                "columns": [
                    {
                        "name": name,
                        "data_type": kind.lower(),
                        "is_primary_key": name in _KEYS[table],
                        "visible_to": ["org_admin"],
                    }
                    for name, kind in columns
                ],
            }
        )
    return {
        "naming": {"use_domains": True},
        "domains": [{"id": d} for d in (*_SOURCES, "sales")],
        "sources": [
            {
                "id": d,
                "type": "postgresql",
                "host": "db.example.com",
                "port": 5432,
                "database": d,
                "username": "reader",
                "password": "unused",
            }
            for d in _SOURCES
        ],
        "tables": tables,
        "glossary_terms": terms,
        "roles": [],
    }


async def _plan(control_plane, monkeypatch, *, crosswalk: bool):
    """The entity's plan, the names it is served under and its golden record columns."""
    from provisa.core import secrets_providers, secrets_store
    from provisa.entities import golden, groundings, views
    from provisa.entities.plans import load_plans

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    async with control_plane.org().acquire() as conn:
        await apply_config(parse_config_dict(_config(crosswalk=crosswalk)), conn)
        [plan] = await load_plans(conn, table_ref)
        served = [d.view for d in await views.declared(conn)]
        columns = golden.record_columns("company", await groundings.entity_sources(conn, "company"))
    return plan, served, golden.record_sql("company", columns)


def _source_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for name, (columns, rows) in ROWS.items():
        con.execute("CREATE SCHEMA IF NOT EXISTS src")
        con.execute(f"CREATE TABLE src.{name} ({columns})")
        con.executemany(f"INSERT INTO src.{name} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    for domain, table in _SOURCES.items():
        con.execute(f"CREATE SCHEMA {domain}")
        con.execute(f"CREATE VIEW {domain}.{table} AS SELECT * FROM src.{table}")
    con.execute("CREATE SCHEMA sales")
    con.execute("CREATE SCHEMA entities")
    return con


class _Built:
    def __init__(self) -> None:
        from provisa.entities.runner import EngineStore, ScanBook
        from tests.unit.test_entities_runner import FakeRuntime

        self.con = _source_db()
        self.store = EngineStore(FakeRuntime(self.con), catalog=None, reason="test")
        self.book = ScanBook()

    async def refresh(self, plan, served, golden_sql: str, at: str) -> None:
        """One refresh of ``plan``, its tables then read by the names they are served under."""
        from provisa.entities.runner import refresh_plan
        from tests.unit.test_entities_runner import Signals

        await refresh_plan(
            plan, self.store, book=self.book, now=at, signals=Signals(), keys=KEYRING
        )
        for t in served:
            stored = self.store.table(t.schema_name, t.table_name).sql("duckdb")
            self.con.execute(
                f'CREATE OR REPLACE VIEW "{t.domain_id}"."{t.alias}" AS SELECT * FROM {stored}'
            )
        self.con.execute(
            "CREATE OR REPLACE VIEW sales.company_golden AS "
            + sqlglot.transpile(golden_sql, read="postgres", write="duckdb")[0]
        )

    def read(self, sql: str) -> list[tuple]:
        return self.con.execute(sql).fetchall()


def _shown(first: str) -> list[list[tuple[str, ...]]]:
    """The rows of each table on the page whose first column is headed ``first``."""
    out: list[list[tuple[str, ...]]] = []
    for table in re.findall(r"(?:^\|.*\|\n)+", _PAGE.read_text(), re.M):
        rows = [
            tuple(c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)[1:-1])
            for line in table.splitlines()
        ]
        if rows[0][0] == first:
            out.append(rows[2:])
    return out


@pytest.fixture
async def example(control_plane, monkeypatch):
    """The example built without the crosswalk; ``example.join`` builds it again with it."""
    built = _Built()
    without = await _plan(control_plane, monkeypatch, crosswalk=False)
    await built.refresh(*without, "2026-12-24 10:00:00")

    async def join() -> None:
        plan = await _plan(control_plane, monkeypatch, crosswalk=True)
        await built.refresh(*plan, "2026-12-24 11:00:00")

    built.join = join  # type: ignore[attr-defined]
    built.served = without[1]  # type: ignore[attr-defined]
    return built


def _queries() -> tuple[str, str]:
    golden, records = _blocks("sql")
    return golden, records


def _by_shared_key(rows: list[tuple]) -> list[tuple]:
    """``rows`` of the page's query with each ``hub_key``, which is random, replaced by the number
    of the first row that has it: equal for two results whose rows share keys alike."""
    first: dict[str, int] = {}
    out = []
    for number, (source_ref, name, rung, hub_key, display_name) in enumerate(rows):
        assert re.fullmatch(r"[0-9a-f]{8}", hub_key), hub_key
        out.append((source_ref, name, rung, first.setdefault(hub_key, number), display_name))
    return out


async def test_the_pages_query_gives_the_tables_it_shows_before_and_after(example):
    _, records = _queries()
    before, after = _shown("source_ref")
    built_before = example.read(records)
    assert _by_shared_key(built_before) == _by_shared_key(before)
    await example.join()
    # Both tables together: a record that stays in service keeps the key it had before.
    assert _by_shared_key(built_before + example.read(records)) == _by_shared_key(before + after)


def test_the_page_says_its_hub_keys_are_random_examples():
    page = _PAGE.read_text()
    assert "Hub keys are random, so the ones shown below are examples" in page
    assert "derives it from" not in page


async def test_two_hub_rows_become_one_and_the_other_is_retired(example):
    in_service = "SELECT count(*) FROM entities.company WHERE NOT retired"
    sources = {t: example.read(f"SELECT * FROM src.{t}") for t in ROWS}
    assert example.read(in_service) == [(3,)]
    await example.join()
    assert example.read(in_service) == [(2,)]
    assert example.read("SELECT display_name FROM entities.company WHERE retired") == [
        ("ACME Holdings",)
    ]
    assert example.read("SELECT display_name FROM sales.company_golden ORDER BY 1") == [
        ("Acme Corp",),
        ("Globex",),
    ]
    assert example.read("SELECT count(*) FROM entities.company WHERE hub_key = 'M-1'") == [(0,)]
    # No source table changes, and a crosswalk row is no record: its domain's links stay empty.
    assert {t: example.read(f"SELECT * FROM src.{t}") for t in ROWS} == sources
    assert example.read("SELECT count(*) FROM mdm.mdm_entity_links") == [(0,)]


async def test_a_record_reaches_its_golden_record_through_its_link_table(example):
    await example.join()
    golden, _ = _queries()
    assert example.read(golden) == [
        (1007, "Acme Corp", "Acme Corp"),
        (1008, "Globex", "Globex"),
    ]


async def test_the_served_tables_are_the_ones_the_page_names(control_plane, monkeypatch):
    def names(served) -> set[tuple[str, str]]:
        return {(v.domain_id, v.alias) for v in served}

    _, before, _ = await _plan(control_plane, monkeypatch, crosswalk=False)
    _, after, _ = await _plan(control_plane, monkeypatch, crosswalk=True)
    assert names(before) == {
        ("crm", "crm_entity_links"),
        ("erp", "erp_entity_links"),
        ("entities", "company"),
        ("entities", "company__values"),
    }
    assert names(after) - names(before) == {("mdm", "mdm_entity_links")}
    diagram = (_DOCS / "images" / "entity-model.svg").read_text()
    for _, alias in names(before):
        assert f">{alias}<" in diagram, alias


def test_the_page_shows_the_crosswalk_the_example_is_built_from():
    [crosswalk] = _shown("master_id")
    assert crosswalk == ROWS["customer_xref"][1]


def test_the_page_lists_the_mcp_servers_entity_tools():
    from provisa.api.mcp.tool_groups import GROUP_OF

    [listed] = _shown("Tool")
    offered = {name for name, group in GROUP_OF.items() if group == "entities"}
    assert {row[0].strip("`") for row in listed} == offered


def test_the_page_follows_the_ontology_page_and_is_linked_both_ways():
    nav = (_ROOT / "mkdocs.yml").read_text()
    assert f": ontology.md\n      - Entity Resolution: {_PAGE.name}\n" in nav
    page = _PAGE.read_text()
    for other in ("ontology.md", "entities-gleif-wikidata.md"):
        assert f"]({other}" in page
        assert f"]({_PAGE.name}" in (_DOCS / other).read_text()
