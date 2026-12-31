# Copyright (c) 2026 Kenneth Stott
# Canary: 2f6d9a41-8c37-4e15-b0a2-6e94c1d7f358
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the entity store's last text statements are trees. The runner's reads of the link,
veto, weights, blocks and column alias tables, the text patterns' hub reads, the MCP tools'
system reads, the mentions' writes, the broker's schema and the control plane's normalization of a
value are each built as SQLGlot trees; the store's protocol takes trees only (``run``/``read``/
``write``). Each tree is the one the statement's former text read as: each engine renders the same
SQL from it. ``req_913_fixtures/entity_runner_former.json`` holds that text, captured from the
text builders before they became trees."""

# Requirements: REQ-913, REQ-2281, REQ-2282

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

import provisa.api._entity_tables as entity_tables
from provisa.api import _entity_text
from provisa.api.mcp import entity_tools
from provisa.entities import runner
from provisa.entities.normalize import normalized_select
from provisa.entities.runner import BrokerStore, EngineStore, EntityStore
from provisa.entities.text.mentions import store_statements
from provisa.entities.text.scope import ScanTarget
from tests.unit.test_req_913_store_trees import _refuse_parse, _runtime, _same_sql

FORMER: dict[str, list[str]] = json.loads(
    (Path(__file__).with_name("req_913_fixtures") / "entity_runner_former.json").read_text(
        encoding="utf-8"
    )
)
DOMAINS = ["crm", "gle'if"]
TARGET = ScanTarget(3, "pg", "public", "notes", "crm", "body")
ROWS = [
    (
        "text:entity:company",
        "h1",
        "notes.body",
        "notes",
        "body",
        "Acme's note",
        "acme",
        "mention",
        None,
        None,
        0.75,
        "mention",
        "mention",
        None,
        "2026-12-05 12:00:00",
    ),
    (
        "text:term",
        "t'2",
        "notes.body",
        "notes",
        "body",
        "x",
        "x",
        "mention",
        None,
        None,
        1.0,
        "mention",
        "mention",
        None,
        "2026-12-05 12:00:00",
    ),
]
NORMALIZE = {
    "normalize_name": ("trim", "fold_name"),
    "normalize_lei": ("strip_punctuation", "uppercase"),
    "normalize_email": ("trim", "lowercase"),
    "normalize_phone": ("collapse_whitespace", "digits_only", "e164"),
    "normalize_none": (),
}


class _Recorder:
    """An entity store recording the trees it is handed; each table is ``"s"."<table>"``."""

    matches_fuzzy = True

    def __init__(self, rows: list[tuple] | None = None) -> None:
        self.sent: list[exp.Expr] = []
        self.rows = rows or []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db="s", quoted=True)

    def node(self, table: Any) -> exp.Table:
        """``table`` by the name the former text gave it: an entity view (REQ-2281, amended
        2026-12-01: registered under a stored name of its own) by its entity's name, or its
        domain's link or edge table's name, as the build served it before it was registered."""
        from provisa.entities.served import EDGE_TABLE, EDGES, LINK_TABLE, LINKS, ServedTable

        if isinstance(table, ServedTable):
            named = {LINKS: LINK_TABLE, EDGES: EDGE_TABLE}.get(table.kind, table.alias)
            return self.table(table.schema_name, named)
        return self.table(table.schema_name, table.table_name)

    async def exists(self, table: Any) -> bool:
        return True

    async def columns(self, table: Any) -> list[str]:
        # Every table stands as the current build writes it (here: a link table's columns).
        from provisa.entities.build import LINK_COLUMNS

        return [n for n, _ in LINK_COLUMNS]

    async def read(self, statement: exp.Expr) -> list[tuple]:
        self.sent.append(statement)
        return self.rows

    async def run(self, statement: exp.Expr) -> None:
        self.sent.append(statement)


def _read(read: Any, rows: list[tuple] | None = None) -> list[exp.Expr]:
    store = _Recorder(rows)
    asyncio.run(read(store))
    return store.sent


def _through_entity_store(
    monkeypatch: pytest.MonkeyPatch, read: Any, rows: list[tuple]
) -> list[exp.Expr]:
    store = _Recorder(rows)
    monkeypatch.setattr(entity_tables, "entity_store", lambda _state, _reason: store)
    asyncio.run(read())
    return store.sent


def _built(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[exp.Expr]]:
    many = [ROWS[0][:5] + (f"t{i}",) + ROWS[0][6:] for i in range(201)]
    link = exp.table_("link_crm", db="s", quoted=True)
    return {
        "links": _read(lambda s: runner.read_links(s, "comp'any", DOMAINS)),
        "unmatched": _read(lambda s: runner.read_unmatched(s, "comp'any", DOMAINS)),
        "vetoes": _read(lambda s: runner.read_vetoes(s, "comp'any", DOMAINS)),
        "weights": _read(
            lambda s: runner.read_weights(s, "comp'any", DOMAINS, ["o'neil", "acme", "acme"])
        ),
        "blocks": _read(lambda s: runner.read_blocks(s, "comp'any", DOMAINS)),
        "held": _read(lambda s: runner.read_held(s, "comp'any", DOMAINS)),
        "column_aliases": _read(lambda s: runner.read_column_aliases(s, "comp'any", DOMAINS)),
        "hub_rows": _through_entity_store(
            monkeypatch, lambda: _entity_text._hub_rows(None, "comp'any"), []
        ),
        "hidden_links": _through_entity_store(
            monkeypatch,
            lambda: entity_tools._hidden_links(None, "comp'any", "h'1", DOMAINS),
            [(0,)],
        ),
        "hidden_edges": _through_entity_store(
            monkeypatch,
            lambda: entity_tools._hidden_edges(None, DOMAINS, ["k1", "k'2"], ["PARENT_OF", "O'S"]),
            [],
        ),
        "mentions_store": store_statements(link, TARGET, ROWS),
        "mentions_store_empty": store_statements(link, TARGET, []),
        "mentions_store_batched": store_statements(link, TARGET, many),
    }


_ENGINE_CASES = sorted(set(FORMER) - set(NORMALIZE) - {"broker_prepare_duckdb"})


def test_every_former_statement_has_its_tree(monkeypatch):
    assert sorted(_built(monkeypatch)) == _ENGINE_CASES


@pytest.mark.parametrize("case", _ENGINE_CASES)
def test_each_store_statement_renders_as_its_former_text(monkeypatch, case):
    _same_sql(FORMER[case], _built(monkeypatch)[case])


@pytest.mark.parametrize("case", sorted(NORMALIZE))
def test_the_control_planes_normalization_renders_as_its_former_text(case):
    # The control plane is PostgreSQL (REQ-2014): the one dialect the statement is written in.
    [text] = FORMER[case]
    was = sqlglot.parse_one(text, read="postgres").sql(dialect="postgres")
    assert normalized_select(NORMALIZE[case]).sql(dialect="postgres") == was


class _Broker:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: list | None = None, *, written=None) -> list[tuple]:
        self.sent.append(sql)
        return []


def test_the_broker_prepares_its_schema_as_its_former_duckdb_text(monkeypatch):
    runtime = SimpleNamespace(
        replica_address=lambda **kw: SimpleNamespace(
            schema="org_acme_entities", table=kw["table_name"]
        )
    )
    broker = _Broker()
    asyncio.run(BrokerStore(runtime, broker, reason="test").prepare())
    assert broker.sent == FORMER["broker_prepare_duckdb"]


# -- the store's protocol takes trees only --------------------------------------------------------


def test_the_entity_store_protocol_has_no_text_entry():
    for store in (EntityStore, EngineStore, BrokerStore):
        for gone in ("run_tree", "read_tree", "write_tree", "write_links", "ref", "_physical"):
            assert not hasattr(store, gone), (store.__name__, gone)


def test_the_engine_runtime_reads_no_statement_text():
    from provisa.federation.runtime import EngineRuntime

    assert not hasattr(EngineRuntime, "statement")
    assert not hasattr(EngineRuntime, "read_ref")


def _seam(runtime: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def execute_engine(statement: Any, **_kw: object) -> Any:
        from provisa.entities.build import LINK_COLUMNS

        statement = runtime._statement(statement).text
        sent.append(statement)
        # A link table stands with the columns a build writes now (runner.missing_link_columns).
        return SimpleNamespace(rows=[], column_names=[n for n, _ in LINK_COLUMNS])

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    async def landed_table_exists(**_kw: object) -> bool:
        return True

    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    monkeypatch.setattr(runtime, "landed_table_exists", landed_table_exists)
    return sent


async def _every_read(store: EngineStore) -> None:
    await runner.read_links(store, "company", DOMAINS)
    await runner.read_unmatched(store, "company", DOMAINS)
    await runner.read_vetoes(store, "company", DOMAINS)
    await runner.read_weights(store, "company", DOMAINS, ["acme"])
    await runner.read_blocks(store, "company", DOMAINS)
    await runner.read_held(store, "company", DOMAINS)
    await runner.read_column_aliases(store, "company", DOMAINS)


@pytest.mark.parametrize("engine_name", ["duckdb", "pg", "clickhouse"])
def test_the_runners_reads_read_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    asyncio.run(_every_read(store))  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    asyncio.run(_every_read(store))
    # Six reads, and the column probe of each link table read_links and read_unmatched read.
    assert len(sent) == 8 * len(DOMAINS)
