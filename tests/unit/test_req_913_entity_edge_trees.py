# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8b2c19-7d43-4a06-9f1e-b3c6a27d0e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the entity graph's edge statements (:mod:`provisa.entities.graph`) and the runner's
edge path are built as SQLGlot trees and handed to ``EntityStore.run``/``read``, so no
text is read at the engine seam. Each tree is the one the statement's former text read as: each
engine renders the same SQL from it. ``req_913_fixtures/entity_edges_former.json`` holds that
text, captured from the text builders before they became trees."""

# Requirements: REQ-913, REQ-2281

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlglot import exp

from provisa.entities.build import Exclusion
from provisa.entities.graph import (
    KEY_END,
    EdgeCycle,
    EdgeEnd,
    EdgeExclusion,
    EdgeSource,
    EdgeType,
    Typing,
    EDGE_COLUMNS,
    declared_edges_delete,
    edge_observation_select,
    edge_observation_store_statements,
    edge_pairs_select,
    edge_statements,
)
from provisa.entities.model import Entity
from provisa.entities.plans import DeclaredEdges, EdgePlan
from provisa.entities.runner import BrokerStore, EngineStore, ScanBook, refresh_edges
from provisa.federation.runtime import EngineRuntime
from tests.unit.test_req_913_store_trees import _refuse_parse, _runtime, _same_sql

FORMER: dict[str, list[str]] = json.loads(
    (Path(__file__).with_name("req_913_fixtures") / "entity_edges_former.json").read_text(
        encoding="utf-8"
    )
)

PARENT = EdgeType("PARENT_OF", "lei", "lei", hierarchical=True)
SUBSIDIARY = EdgeType("SUBSIDIARY_OF", "company", "company")
EMPLOYS = EdgeType("EMPLOYS", "company", "person")
ENTITIES = {
    "lei": Entity(name="lei"),
    "company": Entity(name="company", aliases={"goog": "google", "o'neil": "oneil"}),
    "person": Entity(name="person", identifier_rules={"phone": ("e164",)}),
}


def _t(name: str, db: str = "s", catalog: str | None = None) -> exp.Table:
    return exp.table_(name, db=db, catalog=catalog, quoted=True)


#: An identifier end, a kind column, typed from the referenced end.
GLEIF = EdgeSource(
    id=4,
    domain_id="gleif",
    table_name="level2",
    table_ref=_t("level2", "src"),
    fk_column="parent",
    end=EdgeEnd("level1", "lei", "identifier", "lei"),
    kind_column="kind",
    row_columns=("child",),
    typings=(
        Typing(PARENT, True, ("IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY")),
    ),
)
#: A foreign key to its table's key.
CUSTOMERS = EdgeSource(
    id=7,
    domain_id="crm",
    table_name="customers",
    table_ref=_t("customers", "src"),
    fk_column="sub",
    end=EdgeEnd("customers", "id", KEY_END),
    row_columns=("id",),
    typings=(Typing(SUBSIDIARY, False),),
)
#: A name end with aliases and formatting rules, a two-column row key, validity columns.
PARTNERS = EdgeSource(
    id="p'1",
    domain_id="crm",
    table_name="partners",
    table_ref=_t("partners", "src", "cat"),
    fk_column="Parent Name",
    end=EdgeEnd("companies", "name", "name", None, ("collapse_whitespace", "strip_punctuation")),
    row_columns=("region", "id"),
    valid_from_column="since",
    valid_to_column="until",
    typings=(Typing(SUBSIDIARY, True),),
)
#: An identifier kind normalized to E.164, with kinds holding a quote.
STAFF = EdgeSource(
    id=9,
    domain_id="crm",
    table_name="staff",
    table_ref=_t("staff", "src"),
    fk_column="phone",
    end=EdgeEnd("people", "phone", "identifier", "phone", ("trim", "digits_only")),
    kind_column="role",
    row_columns=("staff_id",),
    typings=(Typing(EMPLOYS, False, ("EMPLOYEE", "O'CONTRACTOR")),),
)
LINKS = {
    "lei": [_t("link_gleif")],
    "company": [_t("link_crm"), _t("link_aaa")],
    "person": [_t("link_crm")],
}
ROW_KEYS = {name: _t(f"row_keys_{name}") for name in LINKS}
ALL = [GLEIF, CUSTOMERS, PARTNERS, STAFF]


def _built() -> dict[str, list[exp.Expr]]:
    def edges(sources, domain, **kw) -> list[exp.Expr]:
        return edge_statements(
            sources,
            domain,
            edge_table=_t(f"edge_{domain}"),
            obs_table=_t(f"eobs_{domain}"),
            **{
                "link_tables": LINKS,
                "row_keys": ROW_KEYS,
                "entities": ENTITIES,
                "alias_tables": {},
                **kw,
            },
        )

    gleif_obs = edge_observation_select([GLEIF, CUSTOMERS], ENTITIES, "gleif")
    crm_obs = edge_observation_select(ALL, ENTITIES, "crm")
    assert gleif_obs is not None and crm_obs is not None
    fresh = exp.Select(
        expressions=[exp.Star()],
        from_=exp.From(this=exp.Table(this=exp.to_identifier("_mv_fresh"))),
    )
    return {
        "obs_gleif": [gleif_obs],
        "obs_crm": [crm_obs],
        "obs_store_none": edge_observation_store_statements(_t("eobs_gleif"), None),
        "obs_store_fresh": edge_observation_store_statements(_t("eobs_gleif"), fresh),
        "edges_gleif": edges([GLEIF], "gleif"),
        "edges_crm_excluded": edges(
            ALL,
            "crm",
            exclusions=[
                EdgeExclusion("SUBSIDIARY_OF", "k1", "k'2", "crm"),
                EdgeExclusion("EMPLOYS", "k3", "k4"),
                EdgeExclusion("EMPLOYS", "k5", "k6", "gleif"),
            ],
            hub_exclusions=[
                Exclusion(hub_key="h2"),
                Exclusion(hub_key="h'1"),
                Exclusion("h3", "crm", "t", "c", "v"),
            ],
        ),
        "edges_hub_only": edges([CUSTOMERS], "crm", hub_exclusions=[Exclusion(hub_key="h9")]),
        "edges_unlinked": edges([CUSTOMERS], "crm", link_tables={"company": []}),
        "pairs": [edge_pairs_select([_t("edge_crm"), _t("edge_gleif")], "PARENT'S")],
        "pairs_one": [edge_pairs_select([_t("edge_crm")], "PARENT_OF")],
        "declared_delete": [declared_edges_delete(_t("edge_old"))],
        "cycle_delete": [declared_edges_delete(_t("edge_gleif"), "PARENT'S")],
    }


def test_every_former_statement_has_its_tree():
    assert sorted(_built()) == sorted(FORMER)


@pytest.mark.parametrize("case", sorted(FORMER))
def test_each_edge_statement_renders_as_its_former_text(case):
    _same_sql(FORMER[case], _built()[case])


# -- the runner's edge path reads no text --------------------------------------------------------


def _plan() -> EdgePlan:
    return EdgePlan(
        declared=[DeclaredEdges(3, "pg", "src", s) for s in (GLEIF, CUSTOMERS)],
        types=[PARENT, SUBSIDIARY],
        entities=ENTITIES,
        feeding={"lei": {"gleif"}, "company": {"crm"}, "person": set()},
        exclusions=[EdgeExclusion("PARENT_OF", "a", "b")],
        hub_exclusions=[Exclusion(hub_key="h")],
    )


async def _no_signal(_domain_id: str, _declared: Any) -> None:
    return None


def _seam(runtime: EngineRuntime, monkeypatch: pytest.MonkeyPatch, pairs: list[tuple]) -> list:
    """``runtime`` with its engine terminal recording what it is sent and answering ``pairs`` to
    a read of edge pairs; every store table stands."""
    sent: list[str] = []

    async def execute_engine(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        sent.append(statement)
        return SimpleNamespace(
            rows=pairs if "to_key FROM" in statement else [],
            column_names=[n for n, _ in EDGE_COLUMNS],
        )

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    async def landed_table_exists(**_kw: object) -> bool:
        return True

    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    monkeypatch.setattr(runtime, "landed_table_exists", landed_table_exists)
    return sent


def _refresh(store: Any, book: ScanBook) -> None:
    asyncio.run(
        refresh_edges(_plan(), store, book=book, now="2026-12-05 12:00:00", signals=_no_signal)
    )


def _book() -> ScanBook:
    book = ScanBook()
    book.edge_fed = {"old"}
    return book


#: What one refresh sends: the schema; each edge table's columns read; per domain its observations
#: (create, delete, insert), its edges (create, delete, insert) and its mentions' delete (no text is
#: an entity's documents'); the withdrawn domain's two deletes; the pairs read.
REFRESH_STATEMENTS = 1 + 3 + 2 * (3 + 3 + 1) + 2 + 1


@pytest.mark.parametrize("engine_name", ["duckdb", "pg", "clickhouse"])
def test_an_edge_refresh_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch, [])
    store = EngineStore(runtime, catalog=None, reason="test")
    _refresh(store, _book())  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    _refresh(store, _book())
    assert len(sent) == REFRESH_STATEMENTS


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_a_refused_cycle_removes_its_edges_with_no_text_read(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch, [("a", "b"), ("b", "a")])
    store = EngineStore(runtime, catalog=None, reason="test")
    with pytest.raises(EdgeCycle):
        _refresh(store, _book())
    sent.clear()
    _refuse_parse(monkeypatch)
    with pytest.raises(EdgeCycle):
        _refresh(store, _book())
    # The gleif domain states the hierarchical type and was rebuilt: its declared edges of the
    # type are removed.
    assert len(sent) == REFRESH_STATEMENTS + 1
    assert "PARENT_OF" in sent[-1] and sent[-1].startswith("DELETE")


class _Broker:
    """A store broker recording the DuckDB SQL it is sent and the statements a write runs."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: list | None = None, *, written=None) -> list[tuple]:
        self.sent.append(sql)
        return []

    def execute_all(self, sqls: list[str], *, written=None) -> None:
        self.sent.extend(sqls)

    def table_columns(self, schema: str, table: str) -> list[str]:
        return ["from_key"]

    def write_mv(self, schema: str, table: str, reader: Any, statements: Any) -> None:
        self.sent.extend(statements(None))


def test_a_broker_store_refresh_reads_no_text(monkeypatch):
    import pyarrow as pa

    runtime = _runtime("duckdb")
    engine_sent = _seam(runtime, monkeypatch, [])

    def execute_engine_stream(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        engine_sent.append(statement)
        return pa.schema([("source_ref", pa.string())]), iter(())

    monkeypatch.setattr(runtime, "execute_engine_stream", execute_engine_stream)
    broker = _Broker()
    store = BrokerStore(runtime, broker, reason="test")
    _refresh(store, _book())
    broker.sent.clear()
    engine_sent.clear()
    _refuse_parse(monkeypatch)
    _refresh(store, _book())
    # Each domain's observation SELECT runs on the engine; every store statement on the broker.
    assert len(engine_sent) == 2
    assert len(broker.sent) == REFRESH_STATEMENTS
