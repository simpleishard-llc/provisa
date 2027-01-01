# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1e4d92-3a6c-4f08-b5d7-c2e9a0f41b36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: an entity's observation statements (:func:`provisa.entities.build.observation_select`
and :func:`~provisa.entities.build.observation_store_statements`) and the runner's observation
path are built as SQLGlot trees and handed to ``EntityStore.read``/``run``/
``write``, so no text is read at the engine seam. Each tree is the one the statement's former
text read as: each engine renders the same SQL from it.
``req_913_fixtures/entity_observations_former.json`` holds that text, captured from the text
builders before they became trees."""

# Requirements: REQ-913, REQ-2281

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlglot import exp

from provisa.entities.build import (
    KEY_ROLE,
    Grounding,
    observation_select,
    observation_store_statements,
)
from provisa.entities.model import Entity
from provisa.entities.plans import EntityPlan, GroundedColumn
from provisa.entities.runner import BrokerStore, EngineStore, ScanBook, refresh_plan
from provisa.federation.runtime import EngineRuntime
from tests.unit.test_req_913_entity_resolution_trees import NOTHING_ASKED, _counted
from tests.unit.test_req_913_store_trees import _refuse_parse, _runtime, _same_sql
from tests.helpers import KEYRING

FIXTURE = Path(__file__).with_name("req_913_fixtures") / "entity_observations_former.json"


def _t(name: str, db: str = "src", catalog: str | None = None) -> exp.Table:
    return exp.table_(name, db=db, catalog=catalog, quoted=True)


COMPANY = Entity(
    name="company",
    aliases={"goog": "google", "o'neil": "oneil"},
    negative_aliases=frozenset({"n/a", "o'k"}),
)
PERSON = Entity(name="person", identifier_rules={"phone": ("e164",)})
SHOP = Entity(name="shop", kind="keyed")

COMPANIES = _t("companies", "src", "cat")
#: A name with formatting rules, an identifier, an attribute, a dating column, a row locator and a
#: two-column key.
COMPANY_GROUNDINGS = [
    Grounding(
        "crm",
        "companies",
        COMPANIES,
        "Company Name",
        "name",
        column_rules=("collapse_whitespace",),
        dating_column="updated at",
        key_columns=("region", "id"),
        locators=(("crm_id", "xwalk.crm_id"),),
    ),
    Grounding(
        "crm",
        "companies",
        COMPANIES,
        "lei",
        "identifier",
        "lei",
        dating_column="updated at",
        key_columns=("region", "id"),
        locators=(("crm_id", "xwalk.crm_id"),),
    ),
    Grounding(
        "crm",
        "companies",
        COMPANIES,
        "city",
        "attribute",
        "city",
        survivorship="most_recent",
        dating_column="updated at",
        key_columns=("region", "id"),
        locators=(("crm_id", "xwalk.crm_id"),),
    ),
    # Alias columns: one alias per value, the text split on a separator, an array's elements.
    Grounding("crm", "aliases", _t("aliases"), "aka", "alias", key_columns=("id",)),
    Grounding(
        "crm",
        "aliases",
        _t("aliases"),
        "aka_list",
        "alias",
        separator=";",
        column_rules=("trim",),
        key_columns=("id",),
    ),
    Grounding(
        "crm", "aliases", _t("aliases"), "aka_array", "alias", array=True, key_columns=("id",)
    ),
    # Another domain's grounding: never this domain's observation.
    Grounding("gleif", "level1", _t("level1"), "lei", "identifier", "lei", key_columns=("lei",)),
]
#: Identifier kinds the entity normalizes (E.164) and the requirement does (an email address).
PERSON_GROUNDINGS = [
    Grounding("hr", "staff", _t("staff"), "phone", "identifier", "phone", key_columns=("sid",)),
    Grounding(
        "hr",
        "staff",
        _t("staff"),
        "mail",
        "identifier",
        "email_address",
        column_rules=("strip_punctuation",),
        key_columns=("sid",),
    ),
]
#: A keyed entity's authoritative key.
SHOP_GROUNDINGS = [
    Grounding("ops", "shops", _t("shops", "public"), "code", KEY_ROLE, key_columns=("code",)),
    Grounding("ops", "shops", _t("shops", "public"), "title", "name", key_columns=("code",)),
]

#: Each observation SELECT case: its entity, groundings and domain.
SELECTS: dict[str, tuple[Entity, list[Grounding], str]] = {
    "obs_crm": (COMPANY, COMPANY_GROUNDINGS, "crm"),
    "obs_gleif": (COMPANY, COMPANY_GROUNDINGS, "gleif"),
    "obs_hr": (PERSON, PERSON_GROUNDINGS, "hr"),
    "obs_ops": (SHOP, SHOP_GROUNDINGS, "ops"),
}
#: The store table the store statements write.
OBS_TABLE = exp.table_("obs_crm", db="entities", catalog="store", quoted=True)
#: The SELECT a broker store's statements read the streamed rows from.
STREAMED = "SELECT * FROM _mv_fresh"

FORMER: dict[str, list[str]] = json.loads(FIXTURE.read_text(encoding="utf-8"))


def _streamed() -> exp.Select:
    return exp.Select(
        expressions=[exp.Star()],
        from_=exp.From(this=exp.Table(this=exp.to_identifier("_mv_fresh"))),
    )


def _built() -> dict[str, list[exp.Expr]]:
    out: dict[str, list[exp.Expr]] = {}
    for case, (entity, groundings, domain) in SELECTS.items():
        built = observation_select(entity, groundings, domain)
        assert built is not None, case
        out[case] = [built]
    engine_select = observation_select(*SELECTS["obs_crm"])
    out["store_none"] = observation_store_statements(COMPANY, OBS_TABLE, None)
    out["store_streamed"] = observation_store_statements(COMPANY, OBS_TABLE, _streamed())
    out["store_engine"] = observation_store_statements(COMPANY, OBS_TABLE, engine_select)
    return out


def test_every_former_statement_has_its_tree():
    assert sorted(_built()) == sorted(FORMER)


@pytest.mark.parametrize("case", sorted(FORMER))
def test_each_observation_statement_renders_as_its_former_text(case):
    _same_sql(FORMER[case], _built()[case])


def test_a_domain_grounding_none_of_the_entity_selects_nothing():
    assert observation_select(COMPANY, COMPANY_GROUNDINGS, "billing") is None


# -- the runner's observation path reads no text -------------------------------------------------


def _plan() -> EntityPlan:
    grounded = [GroundedColumn(3, "pg", "src", g) for g in COMPANY_GROUNDINGS]
    return EntityPlan(5, COMPANY, grounded, [])


async def _no_signal(_domain_id: str, _grounded: Any) -> None:
    return None


def _seam(runtime: EngineRuntime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``runtime`` with its engine terminal recording what it is sent; every store table stands."""
    sent: list[str] = []

    async def execute_engine(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        sent.append(statement)
        # A link table standing probed by its columns: one built before its columns were added,
        # as the broker's (REQ-2281: it is replaced).
        return SimpleNamespace(rows=_counted(statement), column_names=["entity"])

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    def execute_engine_stream(statement: Any, **_kw: object) -> Any:
        sent.append(runtime._statement(statement).text)
        return NOTHING_ASKED.schema, iter(())

    async def landed_table_exists(**_kw: object) -> bool:
        return True

    async def place_rows(placed: Any, *, reason: str) -> None:
        """The resolution's own (tests/unit/test_placed_rows.py), after the observation path."""

    monkeypatch.setattr(runtime, "place_rows", place_rows)
    # Asked of the store's own connection, which this seam stands in for.
    monkeypatch.setattr(EngineRuntime, "takes_arrow", True)
    monkeypatch.setattr(runtime, "execute_engine_stream", execute_engine_stream)
    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    monkeypatch.setattr(runtime, "landed_table_exists", landed_table_exists)
    return sent


def _book() -> ScanBook:
    book = ScanBook()
    book.fed = {"company": {"old"}}
    return book


def _refresh(store: Any) -> None:
    asyncio.run(
        refresh_plan(
            _plan(),
            store,
            book=_book(),
            now="2026-12-05 12:00:00",
            signals=_no_signal,
            keys=KEYRING,
        )
    )


#: What one refresh's observation path sends: the schema; each domain's link table built before
#: its columns were added, dropped (REQ-2281: replaced), after an engine store probes its columns
#: (a broker store reads them from its broker); each feeding domain's observations (create, the two
#: alias list columns and the table's served name added where absent -- REQ-2281 amended 2026-12-08
#: and 2026-12-28 --, delete, insert); the withdrawn domain's observations (create, the three
#: columns, delete) and its rows of the veto,
#: weights, blocks, held (REQ-2375) and aliases tables; its links go with the step that places the new ones; and, a
#: process's first refresh, each feeding domain's mentions under a key of an earlier release (its
#: mentions, its edges and its links: REQ-2394). The resolution's statements follow.
DOMAINS = 3


def _refresh_statements(*, probed: bool) -> int:
    return 1 + DOMAINS * (2 if probed else 1) + 2 * 6 + 5 + 5 + 2 * 3


def _observation_path(sent: list[str], *, probed: bool) -> list[str]:
    """The statements of the observation path, then the resolution's first (a stage table
    dropped)."""
    n = _refresh_statements(probed=probed)
    assert sent[n].startswith("DROP TABLE IF EXISTS"), sent[n]
    return sent[:n]


@pytest.mark.parametrize("engine_name", ["duckdb", "pg", "clickhouse"])
def test_an_observation_refresh_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    _refresh(store)  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    _refresh(store)
    observed = _observation_path(sent, probed=True)
    assert sum(s.startswith("INSERT") for s in observed) == 2


class _Broker:
    """A store broker recording the DuckDB SQL it is sent and the statements a write runs."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: list | None = None, *, written=None) -> list[tuple]:
        self.sent.append(sql)
        return _counted(sql)

    def read_arrow(self, sql: str) -> Any:
        self.sent.append(sql)
        return NOTHING_ASKED

    def execute_all(self, sqls: list[str], *, written=None) -> None:
        self.sent.extend(sqls)

    def table_columns(self, schema: str, table: str) -> list[str]:
        return ["entity"]

    def write_mv(self, schema: str, table: str, reader: Any, statements: Any) -> None:
        self.sent.extend(statements(None))


def test_a_broker_store_observation_refresh_reads_no_text(monkeypatch):
    import pyarrow as pa

    runtime = _runtime("duckdb")
    engine_sent = _seam(runtime, monkeypatch)

    def execute_engine_stream(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        engine_sent.append(statement)
        return pa.schema([("entity", pa.string())]), iter(())

    monkeypatch.setattr(runtime, "execute_engine_stream", execute_engine_stream)
    broker = _Broker()
    store = BrokerStore(runtime, broker, reason="test")
    _refresh(store)
    broker.sent.clear()
    engine_sent.clear()
    _refuse_parse(monkeypatch)
    _refresh(store)
    # Each domain's observation SELECT runs on the engine; every store statement on the broker.
    assert len(engine_sent) == 2
    assert sum(s.startswith("INSERT") for s in _observation_path(broker.sent, probed=False)) == 2
