# Copyright (c) 2026 Kenneth Stott
# Canary: e468f485-968e-438a-9778-d30b885443f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30: the documentation shows GLEIF and Wikidata set up as ordinary
tables, as worked examples): the page's own configuration, read off the page, loads into a control
plane as a deployment loads it, and builds the company entity and the edges the page shows. The
rows are a few of GLEIF's, Wikidata's and the CRM's. The page's SQL and Cypher are run over, or
compiled against, the same model."""

# Requirements: REQ-2281, REQ-1923

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from sqlglot import exp

from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.models import Source
from provisa.sparql.source import extract_variables
from tests.helpers import KEYRING

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_PAGE = _DOCS / "entities-gleif-wikidata.md"

_LEI_USA, _LEI_HUSI, _LEI_NIKE = (
    "1IE8VN30JCEQV1H4R804",
    "549300LBOHZ4QSIWU288",
    "787RXPR0UX0O0XUXPZ81",
)
ROWS: dict[str, tuple[str, list[tuple]]] = {
    "customers": (
        "customer_id INTEGER, customer_name VARCHAR, lei VARCHAR",
        [
            (1, "Nike, Inc.", _LEI_NIKE),
            (2, "HSBC Bank USA, N.A.", _LEI_USA.lower()),
            (3, "Fourth Coffee", None),
        ],
    ),
    "gleif_entities": (
        "lei VARCHAR, legal_name VARCHAR, headquarters_country VARCHAR, entity_status VARCHAR",
        [
            (_LEI_NIKE, "NIKE, INC.", "US", "ACTIVE"),
            (_LEI_USA, "HSBC BANK USA, NATIONAL ASSOCIATION", "US", "ACTIVE"),
            (_LEI_HUSI, "HSBC USA INC.", "US", "ACTIVE"),
        ],
    ),
    "gleif_parents": (
        "child_lei VARCHAR, parent_lei VARCHAR",
        # The second parent is not among the loaded entities: the page says it draws no edge.
        [(_LEI_USA, _LEI_HUSI), (_LEI_HUSI, "00000000000000000000")],
    ),
    "wikidata_companies": (
        "qid VARCHAR, name VARCHAR, lei VARCHAR, country_qid VARCHAR",
        [("Q483915", "Nike", _LEI_NIKE, "Q30")],
    ),
    "wikidata_countries": (
        "qid VARCHAR, name VARCHAR, iso_alpha2 VARCHAR",
        [("Q30", "United States", "US")],
    ),
}


def _blocks(language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```$", _PAGE.read_text(), re.M | re.S)


def _config() -> dict[str, Any]:
    """The page's YAML blocks as one configuration: each listed section's entries, in order."""
    first, *rest = (yaml.safe_load(b) for b in _blocks("yaml"))
    out: dict[str, Any] = first
    for block in rest:
        for section, entries in block.items():
            out.setdefault(section, []).extend(entries)
    return out


def _source_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    for name, (columns, rows) in ROWS.items():
        con.execute(f"CREATE TABLE src.{name} ({columns})")
        con.executemany(f"INSERT INTO src.{name} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    return con


@contextlib.asynccontextmanager
async def _applied(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setenv("CRM_PASSWORD", "unused")
    async with control_plane.org().acquire() as conn:
        await apply_config(parse_config_dict({**_config(), "roles": []}), conn)
        yield conn


async def _built(control_plane, monkeypatch):
    """The page's model built on DuckDB: the connection, and a served table's stored name."""
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_edges, refresh_plan
    from provisa.entities.served import edge_table, hub_table, link_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    async with _applied(control_plane, monkeypatch) as conn:
        plans = await load_plans(conn, table_ref)
        edge_plan = await load_edge_plan(conn, table_ref)
    con = _source_db()
    store = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    book = ScanBook()
    at = "2026-12-12 10:00:00"
    for plan in plans:
        await refresh_plan(plan, store, book=book, now=at, signals=Signals(), keys=KEYRING)
    await refresh_edges(edge_plan, store, book=book, now=at, signals=Signals())
    served = [hub_table(p.entity.name) for p in plans]
    served += [link_table("crm"), link_table("reference"), edge_table("reference")]
    for t in served:
        stored = store.table(t.schema_name, t.table_name).sql("duckdb")
        con.execute(f'CREATE SCHEMA IF NOT EXISTS "{t.domain_id}"')
        con.execute(
            f'CREATE VIEW "{t.domain_id}"."{t.alias or t.table_name}" AS SELECT * FROM {stored}'
        )
    con.execute("CREATE SCHEMA IF NOT EXISTS crm")
    con.execute("CREATE VIEW crm.customers AS SELECT * FROM src.customers")
    return con


def _page_table() -> list[tuple]:
    """The result table the page shows, an empty cell as NULL."""
    rows = re.findall(r"^\| (.*) \|$", _PAGE.read_text(), re.M)
    cells = [tuple(c.strip() or None for c in r.split("|")) for r in rows]
    start = next(i for i, r in enumerate(cells) if r[0] == "customer_name")
    return cells[start + 2 :]


async def test_the_pages_sql_gives_the_table_the_page_shows(control_plane, monkeypatch):
    con = await _built(control_plane, monkeypatch)
    [query] = [b for b in _blocks("sql") if b.startswith("SELECT")]
    shown = _page_table()
    assert len(shown) == 3
    assert con.execute(query).fetchall() == shown


async def test_the_page_states_gleifs_parents_and_wikidatas_countries_as_edges(
    control_plane, monkeypatch
):
    con = await _built(control_plane, monkeypatch)
    edges = con.execute(
        "SELECT a.display_name, e.type, coalesce(p.display_name, c.display_name) "
        "FROM reference.reference_entity_edges e "
        "JOIN entities.company a ON a.hub_key = e.from_key "
        "LEFT JOIN entities.company p ON p.hub_key = e.to_key "
        "LEFT JOIN entities.country c ON c.hub_key = e.to_key"
    ).fetchall()
    assert set(edges) == {
        ("HSBC BANK USA, NATIONAL ASSOCIATION", "CHILD_OF", "HSBC USA INC."),
        ("NIKE, INC.", "BASED_IN", "United States"),
    }


def test_the_pages_cypher_walks_the_company_hub():
    """Each property the page's Cypher reads is one the hub serves: one it does not is NULL."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from tests.unit.test_named_demo_tour import _surface

    _, _, label_map = _surface(_config())
    [cypher] = _blocks("cypher")
    sql = cypher_to_sql(parse_cypher(cypher, label_map), label_map, {})[0].sql()
    assert "\"display_name\" = 'HSBC BANK USA, NATIONAL ASSOCIATION'" in sql, sql
    assert 'p."display_name" AS parent' in sql, sql


def test_the_gleif_extract_writes_the_columns_the_tables_register(tmp_path):
    """The page's COPY statements, run over a Golden Copy's columns, write what it registers."""
    con = duckdb.connect()
    con.execute(
        f"""COPY (SELECT '{_LEI_NIKE}' AS "LEI", 'NIKE, INC.' AS "Entity.LegalName",
        'US' AS "Entity.HeadquartersAddress.Country", 'ACTIVE' AS "Entity.EntityStatus")
        TO '{tmp_path}/lei2-golden-copy.csv' (HEADER)"""
    )
    con.execute(
        f"""COPY (SELECT '{_LEI_USA}' AS "Relationship.StartNode.NodeID", parent AS
        "Relationship.EndNode.NodeID", kind AS "Relationship.RelationshipType",
        status AS "Relationship.RelationshipStatus" FROM (VALUES
        ('{_LEI_HUSI}', 'IS_DIRECTLY_CONSOLIDATED_BY', 'ACTIVE'),
        ('OLD', 'IS_DIRECTLY_CONSOLIDATED_BY', 'INACTIVE'),
        ('TOP', 'IS_ULTIMATELY_CONSOLIDATED_BY', 'ACTIVE')) AS v (parent, kind, status))
        TO '{tmp_path}/rr-golden-copy.csv' (HEADER)"""
    )
    [script] = [b for b in _blocks("sql") if b.startswith("COPY")]
    script = script.replace("/data/gleif", str(tmp_path))
    for name in ("lei2-golden-copy.csv", "rr-golden-copy.csv"):
        script = script.replace(f"'{name}'", f"'{tmp_path / name}'")
    con.execute(script)
    tables = {t["table"]: [c["name"] for c in t["columns"]] for t in _config()["tables"]}
    for name in ("gleif_entities", "gleif_parents"):
        written = con.sql(f"SELECT * FROM read_csv('{tmp_path / name}.csv', all_varchar = true)")
        assert written.columns == tables[name]
    assert written.fetchall() == [(_LEI_USA, _LEI_HUSI)]


def test_each_wikidata_query_answers_the_columns_its_table_registers():
    queried = [t for t in _config()["tables"] if t["source_id"] == "wikidata"]
    assert len(queried) == 2
    for table in queried:
        columns = [c["name"] for c in table["columns"]]
        assert extract_variables(table["query_template"]) == columns, table["table"]


def test_the_page_is_in_the_site_navigation():
    assert f": {_PAGE.name}\n" in (_ROOT / "mkdocs.yml").read_text()


@pytest.mark.parametrize("page", sorted(_DOCS.glob("**/sources.md")), ids=lambda p: p.parent.name)
def test_the_sources_pages_wikidata_source_is_one_a_configuration_takes(page):
    """The Wikidata section's YAML names a source type the configuration knows (``sparql``, which
    carries the brand)."""
    [block] = [
        b
        for b in re.findall(r"^```yaml\n(.*?)^```$", page.read_text(), re.M | re.S)
        if re.search(r"^- id: wikidata$", b, re.M)
    ]
    [source] = yaml.safe_load(block)["sources"]
    held = Source.model_validate(source)
    assert held.federation_hints["brand"] == "wikidata"
    assert held.host == "https://query.wikidata.org/sparql"
