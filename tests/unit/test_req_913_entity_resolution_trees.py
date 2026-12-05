# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a52c1-6d0e-4b97-a1c4-e27b95d08f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: an entity's resolution (:class:`provisa.entities.build.Resolution`: the matching
ladder's setup, rounds, stages and finish) is built as SQLGlot trees and handed to
``EntityStore.run_tree``/``read_tree``, so no text is read at the engine seam. Each tree is the one
the statement's former text read as: each engine renders the same SQL from it, or refuses it as it
refused the text. ``req_913_fixtures/entity_resolution_former.json`` holds that text, captured from
the text builders before they became trees, for each case below at each stage.

The hub's, the values', the weights' and the blocks' statements are still text (their own job):
they are compared as text, and the runs that refuse the parser stand them aside."""

# Requirements: REQ-913, REQ-2281, REQ-2372, REQ-2373, REQ-2374

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from provisa.entities.build import KEY_ROLE, BuildTargets, Exclusion, Grounding, Resolution
from provisa.entities.model import Entity
from provisa.entities.runner import BrokerStore, EngineStore, _resolve, targets_of
from provisa.federation.runtime import EngineRuntime
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile
from tests.unit.test_req_913_store_trees import ENGINES, _refuse_parse, _runtime

FIXTURE = Path(__file__).with_name("req_913_fixtures") / "entity_resolution_former.json"
FORMER: dict[str, list[str]] = json.loads(FIXTURE.read_text(encoding="utf-8"))
NOW = "2026-12-05 12:00:00"


def _t(name: str, db: str | None = None) -> exp.Table:
    return exp.table_(name, db=db, quoted=True)


#: Where the statements name each table: the text the former statements named it by.
TARGETS = BuildTargets(
    hub_ref=lambda e: f'"hub_{e}"',
    link_ref=lambda d: f'"links_{d}"',
    stage_ref=lambda n: f'"stage_{n}"',
    obs_ref=lambda d: _t(f"obs_{d}"),
    values_ref=lambda e: f'"values_{e}"',
    veto_ref=lambda d: _t(f"vetoes_{d}"),
    weights_ref=lambda d: f'"weights_{d}"',
    blocks_ref=lambda d: f'"blocks_{d}"',
    aliases_ref=lambda d: _t(f"aliases_{d}"),
    hub_table=lambda e: _t(f"hub_{e}"),
    link_table=lambda d: _t(f"links_{d}"),
    stage_table=lambda n: _t(f"stage_{n}"),
)

G = Grounding
Case = tuple[Entity, list[Grounding], list[Exclusion], list[str], list[tuple[str, str]]]

#: A resolved entity with a name and an identifier, one domain.
PLAIN: Case = (
    Entity(name="party"),
    [
        G("crm", "clients", _t("clients", "src"), "cname", "name", key_columns=("cname",)),
        G(
            "crm",
            "clients",
            _t("clients", "src"),
            "lei",
            "identifier",
            "lei",
            key_columns=("cname",),
        ),
    ],
    [],
    ["crm"],
    [],
)
#: A closed entity with steward aliases (one quoted), canonical sources, a name frequency and a
#: fuzzy threshold, two domains, a row locator, an alias column, two attributes by their own
#: rules, found values and both kinds of exclusion (one quoted).
FULL: Case = (
    Entity(
        name="company",
        aliases={"goog": "google", "o'neil": "oneil"},
        fuzzy_threshold=0.8,
        name_frequency_threshold=0.25,
        canonical=("registry.name", "crm.cname"),
        closed=True,
    ),
    [
        G("gleif", "registry", _t("registry", "src"), "name", "name", key_columns=("lei",)),
        G(
            "gleif",
            "registry",
            _t("registry", "src"),
            "lei",
            "identifier",
            "lei",
            key_columns=("lei",),
        ),
        G(
            "crm",
            "crm",
            _t("crm", "src"),
            "cname",
            "name",
            key_columns=("cname",),
            locators=(("rid", "xwalk.rid"),),
        ),
        G("crm", "crm", _t("crm", "src"), "aka", "alias", separator=";", key_columns=("cname",)),
        G(
            "crm",
            "crm",
            _t("crm", "src"),
            "city",
            "attribute",
            "city",
            survivorship="most_recent",
            key_columns=("cname",),
        ),
        G(
            "crm",
            "crm",
            _t("crm", "src"),
            "size",
            "attribute",
            "size",
            survivorship="most_complete",
            key_columns=("cname",),
        ),
    ],
    [Exclusion("hk1"), Exclusion("hk2", "crm", "crm", "cname", "O'Brien")],
    ["crm", "gleif"],
    [("acme", "Acme"), ("goog", "Goog")],
)
#: An open entity with fuzzy matching, declared blocking keys and a link exclusion.
OPEN: Case = (
    Entity(name="vendor", fuzzy_threshold=0.85, blocking_keys=("prefix:3", "phonetic")),
    [G("ap", "vendors", _t("vendors", "src"), "vname", "name", key_columns=("vname",))],
    [Exclusion("hk9", "ap", "vendors", "vname", "x")],
    ["ap"],
    [],
)
#: A keyed entity: its authoritative key, and another domain's names.
KEYED: Case = (
    Entity(name="shop", kind="keyed"),
    [
        G("ops", "shops", _t("shops", "src"), "code", KEY_ROLE, key_columns=("code",)),
        G("ops", "shops", _t("shops", "src"), "title", "name", key_columns=("code",)),
        G("web", "listings", _t("listings", "src"), "title", "name", key_columns=("id",)),
    ],
    [],
    ["ops", "web"],
    [],
)
#: No domain and no found value: the observations select no rows.
EMPTY: Case = (Entity(name="party"), [], [], [], [])
CASES: dict[str, Case] = {
    "plain": PLAIN,
    "full": FULL,
    "open": OPEN,
    "keyed": KEYED,
    "empty": EMPTY,
}


def _resolution(case: Case, targets: BuildTargets) -> Resolution:
    entity, groundings, exclusions, domains, found = case
    return Resolution(entity, groundings, exclusions, targets, domains, now=NOW, found=found)


def _built() -> dict[str, list[exp.Expr | str]]:
    """Each case's statements at each stage: the setup, a round, each next stage, the finish."""
    out: dict[str, list[exp.Expr | str]] = {}
    for name, case in CASES.items():
        r = _resolution(case, TARGETS)
        out[f"{name}/setup"] = list(r.setup())
        out[f"{name}/step"] = list(r.step())
        out[f"{name}/changed"] = [r.changed()]
        out[f"{name}/advance"] = list(r.advance())
        stage = 0
        while (statements := r.next_stage()) is not None:
            stage += 1
            out[f"{name}/next_{stage}"] = list(statements)
        out[f"{name}/finish"] = r.finish()
    return out


BUILT = _built()


def _answer(render: Any) -> str:
    """What an engine answers: its SQL, or its refusal (a refusal the text met too)."""
    try:
        return render()
    except FunctionRefused as refused:
        return f"refused: {refused}"


def test_every_former_statement_has_its_tree():
    assert sorted(BUILT) == sorted(FORMER)
    assert [len(BUILT[k]) for k in sorted(BUILT)] == [len(FORMER[k]) for k in sorted(FORMER)]


@pytest.mark.parametrize("key", sorted(FORMER))
def test_each_resolution_statement_renders_as_its_former_text(key):
    runtimes = {name: _runtime(name) for name in ENGINES}
    for text, built in zip(FORMER[key], BUILT[key], strict=True):
        if isinstance(built, str):
            # The hub's, the values', the weights' and the blocks' statements (their own job).
            assert built == text
            continue
        for name, runtime in runtimes.items():
            was = _answer(
                lambda r=runtime: r.engine_physical(sqlglot.parse_one(text, read="postgres"))
            )
            assert _answer(lambda r=runtime: r.engine_physical(built.copy())) == was, (name, text)
        was = transpile(text, "duckdb", generated=False)
        assert transpile(built.copy(), "duckdb", generated=False) == was, text


def test_the_tree_statements_are_the_trees_the_texts_read_as():
    for key, texts in FORMER.items():
        for text, built in zip(texts, BUILT[key], strict=True):
            if not isinstance(built, str):
                assert built == sqlglot.parse_one(text, read="postgres"), (key, text)


def test_only_the_finish_holds_text_statements():
    for key, statements in BUILT.items():
        texts = [s for s in statements if isinstance(s, str)]
        assert (texts != []) == key.endswith("/finish"), key


# -- the runner's resolution reads no text --------------------------------------------------------


def _stand_text_aside(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's, the values', the weights' and the blocks' statements (text, their own job) are
    stood aside, so a run refusing the parser runs every statement built as a tree."""
    for method in ("_hub", "_values", "_weights", "_blocking"):
        monkeypatch.setattr(Resolution, method, lambda self: [])


def _counted(statement: str) -> list[tuple]:
    """A label count reads no label moved; every other statement answers no rows."""
    return [(0,)] if statement.startswith("SELECT COUNT(*)") else []


def _seam(runtime: EngineRuntime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def execute_engine(statement: str, **_kw: object) -> Any:
        sent.append(statement)
        return SimpleNamespace(rows=_counted(statement))

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    return sent


def _resolve_all(store: Any) -> None:
    """Every case's resolution, as the runner runs it."""
    for case in CASES.values():
        targets = targets_of(store, {case[0].name: 7})
        asyncio.run(_resolve(_resolution(case, targets), store))


#: The tree statements every case's resolution sends.
TREE_STATEMENTS = sum(
    len([s for s in BUILT[k] if not isinstance(s, str)])
    for k in BUILT
    if not k.endswith(("/step", "/changed", "/advance"))
) + len(CASES) * 6 * len(BUILT["plain/step"] + BUILT["plain/changed"] + BUILT["plain/advance"])


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_a_resolution_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    _stand_text_aside(monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    _resolve_all(store)  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    _resolve_all(store)
    # Each stage settles in one round: two passes of three rungs, each a step, a count and an
    # advance.
    assert len(sent) == TREE_STATEMENTS
    assert sum(s.startswith("SELECT COUNT(*)") for s in sent) == len(CASES) * 6


def test_a_clickhouse_resolution_reads_no_text_until_the_weights_refusal(monkeypatch):
    """ClickHouse refuses ``LN(2.0)`` (a numeric logarithm) in the name weights, as it refused the
    statement's former text: the run reads no text up to that refusal."""
    runtime = _runtime("clickhouse")
    sent = _seam(runtime, monkeypatch)
    _stand_text_aside(monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    with pytest.raises(FunctionRefused, match=r"ln\(\)"):
        _resolve_all(store)
    before = len(sent)
    sent.clear()
    _refuse_parse(monkeypatch)
    with pytest.raises(FunctionRefused, match=r"ln\(\)"):
        _resolve_all(store)
    assert len(sent) == before > 0


class _Broker:
    """A store broker recording the DuckDB SQL it is sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: list | None = None) -> list[tuple]:
        self.sent.append(sql)
        return _counted(sql)


def test_a_broker_store_resolution_reads_no_text(monkeypatch):
    runtime = _runtime("duckdb")
    engine_sent = _seam(runtime, monkeypatch)
    _stand_text_aside(monkeypatch)
    broker = _Broker()
    store = BrokerStore(runtime, broker, reason="test")
    _resolve_all(store)
    broker.sent.clear()
    _refuse_parse(monkeypatch)
    _resolve_all(store)
    # Every resolution statement runs on the broker, none on the engine.
    assert engine_sent == []
    assert len(broker.sent) == TREE_STATEMENTS
