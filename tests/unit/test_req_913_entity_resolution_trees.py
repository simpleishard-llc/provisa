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
``EntityStore.run``/``read``, so no text is read at the engine seam. Each tree is the one
the statement's former text read as: each engine renders the same SQL from it, or refuses it as it
refused the text. ``req_913_fixtures/entity_resolution_former.json`` holds that text, captured from
the text builders before they became trees, for each case below at each stage;
``req_913_fixtures/entity_hub_values_former.json`` holds the former text of the hub's, the values',
the weights', the blocks' and the broader mapping's statements for the cases the first does not
reach. Every engine runs a whole resolution with the parser refused (GitHub #381: ClickHouse runs
the name weights since their divisor is the logarithm of a double), except where ClickHouse refuses
the phonetic blocking key (GitHub #382)."""

# Requirements: REQ-913, REQ-2281, REQ-2372, REQ-2373, REQ-2374

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest
import sqlglot
from sqlglot import exp

from provisa.entities.build import (
    KEY_ROLE,
    BuildTargets,
    Exclusion,
    Grounding,
    Resolution,
    _named,
    broader_statements,
)
from provisa.entities.model import Entity
from provisa.entities.runner import (
    BrokerStore,
    EngineStore,
    ScanBook,
    _resolve,
    _run,
    targets_of,
)
from provisa.federation.runtime import EngineRuntime
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile
from tests.unit.test_req_913_store_trees import ENGINES, _refuse_parse, _runtime, laid_out
from tests.helpers import KEYRING, finishing

FIXTURE = Path(__file__).with_name("req_913_fixtures") / "entity_resolution_former.json"
FORMER: dict[str, list[str]] = json.loads(FIXTURE.read_text(encoding="utf-8"))
HUB_VALUES_FIXTURE = Path(__file__).with_name("req_913_fixtures") / "entity_hub_values_former.json"
HUB_VALUES_FORMER: dict[str, list[str]] = json.loads(HUB_VALUES_FIXTURE.read_text(encoding="utf-8"))
NOW = "2026-12-05 12:00:00"


def _physical_text(runtime: Any, tree: Any) -> str:
    """The physical statement ``runtime.engine_physical`` lowers ``tree`` to, written once."""
    return runtime.render(runtime.engine_physical(tree))


def _t(name: str, db: str | None = None) -> exp.Table:
    return exp.table_(name, db=db, quoted=True)


#: Where the statements name each table: the nodes of the names the former statements read.
TARGETS = BuildTargets(
    obs_ref=lambda d: _t(f"obs_{d}"),
    veto_ref=lambda d: _t(f"vetoes_{d}"),
    aliases_ref=lambda d: _t(f"aliases_{d}"),
    hub_table=lambda e: _t(f"hub_{e}"),
    link_table=lambda d: _t(f"links_{d}"),
    stage_table=lambda n: _t(f"stage_{n}"),
    values_table=lambda e: _t(f"values_{e}"),
    weights_table=lambda d: _t(f"weights_{d}"),
    blocks_table=lambda d: _t(f"blocks_{d}"),
    hub_keys_table=lambda e: _t(f"hub_keys_{e}"),
    row_keys_table=lambda e: _t(f"row_keys_{e}"),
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


def _built() -> dict[str, list[exp.Expr]]:
    """Each case's statements at each stage: the setup, a round, each next stage, the finish."""
    out: dict[str, list[exp.Expr]] = {}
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
        out[f"{name}/finish"] = finishing(r)
    return out


BUILT = _built()

G_ = Grounding
#: The hub's, the values', the weights' and the blocks' cases the resolution cases do not reach:
#: declared ``last_token`` and ``identifier_prefix`` keys; a closed entity grounding identifiers
#: alone, whose blocks select no rows.
HUB_VALUES_CASES: dict[str, tuple[Entity, list[Grounding], list[str]]] = {
    "keys": (
        Entity(
            name="item",
            fuzzy_threshold=0.9,
            blocking_keys=("last_token", "identifier_prefix:duns:4"),
        ),
        [
            G_("erp", "items", _t("items", "src"), "title", "name", key_columns=("id",)),
            G_(
                "erp",
                "items",
                _t("items", "src"),
                "duns",
                "identifier",
                "duns",
                key_columns=("id",),
            ),
        ],
        ["erp"],
    ),
    "unkeyed": (
        Entity(name="org", closed=True, canonical=("reg.lei",)),
        [G_("reg", "reg", _t("reg", "src"), "lei", "identifier", "lei", key_columns=("lei",))],
        ["reg"],
    ),
}


def _hub_values_built() -> dict[str, list[exp.Expr]]:
    out: dict[str, list[exp.Expr]] = {}
    for name, (entity, groundings, domains) in HUB_VALUES_CASES.items():
        r = Resolution(entity, groundings, [], TARGETS, domains, now=NOW)
        # Named as Resolution.aside and served name them (``_named``).
        out[f"{name}/hub"] = [_named(x) for x in (r._staged_hub(), *r._hub())]
        out[f"{name}/values"] = [_named(x) for x in r._values()]
        out[f"{name}/weights"] = [_named(x) for x in r._weights()]
        out[f"{name}/blocking"] = [_named(x) for x in (*r._staged_blocks(), *r._blocking())]
    customer, party = Entity(name="customer"), Entity(name="party")
    out["broader/both"] = broader_statements(customer, party, ["crm"], ["crm", "ap"], TARGETS)
    out["broader/none"] = broader_statements(customer, party, ["crm"], [], TARGETS)
    return out


HUB_VALUES_BUILT = _hub_values_built()
#: Every former text with the tree built in its place.
EVERY_FORMER = {**FORMER, **HUB_VALUES_FORMER}
EVERY_BUILT = {**BUILT, **HUB_VALUES_BUILT}


def _answer(render: Any) -> str:
    """What an engine answers: its SQL, or its refusal (a refusal the text met too)."""
    try:
        return render()
    except FunctionRefused as refused:
        return f"refused: {refused}"


def test_every_former_statement_has_its_tree():
    assert sorted(EVERY_BUILT) == sorted(EVERY_FORMER)
    assert [len(EVERY_BUILT[k]) for k in sorted(EVERY_BUILT)] == [
        len(EVERY_FORMER[k]) for k in sorted(EVERY_FORMER)
    ]


@pytest.mark.parametrize("key", sorted(EVERY_FORMER))
def test_each_resolution_statement_renders_as_its_former_text(key):
    runtimes = {name: _runtime(name) for name in ENGINES}
    for text, built in zip(EVERY_FORMER[key], EVERY_BUILT[key], strict=True):
        for name, runtime in runtimes.items():
            was = _answer(
                lambda r=runtime: _physical_text(r, sqlglot.parse_one(text, read="postgres"))
            )
            was += laid_out(name, text)
            assert _answer(lambda r=runtime: _physical_text(r, built.copy())) == was, (name, text)
        was = transpile(text, "duckdb", generated=False)
        assert transpile(built.copy(), "duckdb", generated=False) == was, text


def test_the_statements_are_the_trees_the_texts_read_as():
    for key, texts in EVERY_FORMER.items():
        for text, built in zip(texts, EVERY_BUILT[key], strict=True):
            assert isinstance(built, exp.Expr), (key, built)
            assert built == sqlglot.parse_one(text, read="postgres"), (key, text)


def test_the_name_weights_divide_by_the_logarithm_of_a_double():
    """GitHub #381: ClickHouse has no form of PostgreSQL's ln(numeric), so the weight's divisor
    is ``LN(CAST(2.0 AS DOUBLE PRECISION))``, which every engine lowers."""
    [weights] = [s for s in BUILT["plain/setup"] if "AS weight" in s.sql(dialect="postgres")]
    assert "/ LN(CAST(2.0 AS DOUBLE PRECISION))" in weights.sql(dialect="postgres")
    for name in ENGINES:
        assert "refused" not in _answer(lambda n=name: _physical_text(_runtime(n), weights.copy()))


# -- the runner's resolution reads no text --------------------------------------------------------


#: What a store that holds nothing asks the org the keys of (``Resolution.asking``).
NOTHING_ASKED = pa.table(
    {name: pa.array([], pa.string()) for name in ("place", "of", "held")}
).set_column(0, "place", pa.array([], pa.int64()))
#: The statements that write the keys given for one kind (``Resolution.given``), sent only where
#: some are.
GIVEN = 2


def _counted(statement: str) -> list[tuple]:
    """A label count reads no label moved; every other statement answers no rows."""
    return [(0,)] if statement.startswith("SELECT COUNT(*)") else []


def _seam(runtime: EngineRuntime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def execute_engine(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        sent.append(statement)
        return SimpleNamespace(rows=_counted(statement))

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    def execute_engine_stream(statement: Any, **_kw: object) -> Any:
        # What is read as Arrow is what the org is asked the keys of (REQ-2394): nothing.
        sent.append(runtime._statement(statement).text)
        return NOTHING_ASKED.schema, iter(())

    async def place_rows(placed: Any, *, reason: str) -> None:
        # How each store takes the step is tests/unit/test_placed_rows.py's.
        sent.extend(_physical_text(runtime, s) for rows in placed for s in rows.statements())

    monkeypatch.setattr(runtime, "execute_engine_stream", execute_engine_stream)
    monkeypatch.setattr(runtime, "place_rows", place_rows)
    # Asked of the store's own connection, which this seam stands in for.
    monkeypatch.setattr(EngineRuntime, "takes_arrow", True)
    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    return sent


def _resolve_case(case: Case, store: Any) -> None:
    """``case``'s resolution, as the runner runs it after the process's first refresh of its
    entity: the store's hub keys are settled with the org's (REQ-2394)."""
    book = ScanBook()
    book.keyed.add(case[0].name)
    resolution = _resolution(case, targets_of(store))
    asyncio.run(_resolve(resolution, store, book=book, keys=KEYRING))


def _resolve_all(store: Any) -> None:
    """Every case's resolution, as the runner runs it."""
    for case in CASES.values():
        _resolve_case(case, store)


#: The statements every case's resolution sends: no key is given, and no source row is gone.
TREE_STATEMENTS = (
    sum(len(BUILT[k]) for k in BUILT if not k.endswith(("/step", "/changed", "/advance")))
    - len(CASES) * (2 * GIVEN + 1)
    + len(CASES) * 6 * len(BUILT["plain/step"] + BUILT["plain/changed"] + BUILT["plain/advance"])
)


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_a_resolution_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    _resolve_all(store)  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    _resolve_all(store)
    # Each stage settles in one round: two passes of three rungs, each a step, a count and an
    # advance; one more count a kind of key finds none missing (REQ-2394).
    assert len(sent) == TREE_STATEMENTS
    assert sum(s.startswith("SELECT COUNT(*)") for s in sent) == len(CASES) * 8


def _given_statements(finish: list[exp.Expr]) -> list[exp.Expr]:
    """The statements of ``finish`` that write the keys given, which read their stage table."""
    found = [s for s in finish if "given_" in s.sql() and isinstance(s, (exp.Delete, exp.Insert))]
    assert len(found) == 2 * GIVEN
    return found


def _forgetting(finish: list[exp.Expr]) -> exp.Expr:
    """The statement of ``finish`` that removes the keys of source rows that are gone."""
    [found] = [
        s
        for s in finish
        if isinstance(s, exp.Delete)
        and s.find(exp.Table).name.startswith("row_keys")
        and "given_" not in s.sql()
        and "raw" in s.sql()
    ]
    return found


def _case_statements(name: str, *, until_refused: str | None = None) -> int:
    """How many statements case ``name``'s resolution sends: all of them, or those before the
    first one engine ``until_refused`` refuses."""
    rounds = 6 * len(BUILT["plain/step"] + BUILT["plain/changed"] + BUILT["plain/advance"])
    staged = sum(
        len(BUILT[k])
        for k in BUILT
        if k.startswith(f"{name}/") and not k.endswith(("/step", "/changed", "/advance", "/finish"))
    )
    # No key is asked for and no source row is gone, so none is written and none removed.
    every = BUILT[f"{name}/finish"]
    unsent = {id(s) for s in (*_given_statements(every), _forgetting(every))}
    finish = [s for s in every if id(s) not in unsent]
    if until_refused is not None:
        runtime = _runtime(until_refused)
        refused = [
            i
            for i, s in enumerate(finish)
            if _answer(lambda s=s: _physical_text(runtime, s.copy())).startswith("refused")
        ]
        finish = finish[: refused[0]]
    return staged + rounds + len(finish)


#: The cases blocking by the phonetic key (a name's default key, REQ-2374), which ClickHouse
#: refuses in the finish (GitHub #382); every other case resolves there to completion.
PHONETIC_CASES = ("full", "open", "keyed")


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_clickhouse_resolution_reads_no_text_at_the_engine_seam(monkeypatch, name):
    """GitHub #381: ClickHouse runs the name weights (their divisor is the logarithm of a double),
    so a resolution runs there with the parser refused: to completion, or up to the phonetic
    blocking key ClickHouse refuses (GitHub #382)."""
    runtime = _runtime("clickhouse")
    sent = _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    case = CASES[name]

    def resolve() -> None:
        _resolve_case(case, store)

    if name not in PHONETIC_CASES:
        resolve()  # warm-up: the lowering's modules read their templates
        sent.clear()
        _refuse_parse(monkeypatch)
        resolve()
        assert len(sent) == _case_statements(name)
        assert sum(s.startswith("SELECT COUNT(*)") for s in sent) == 8
        return
    with pytest.raises(FunctionRefused, match="alternatives"):
        resolve()
    sent.clear()
    _refuse_parse(monkeypatch)
    with pytest.raises(FunctionRefused, match="alternatives"):
        resolve()
    assert len(sent) == _case_statements(name, until_refused="clickhouse")


@pytest.mark.parametrize("engine_name", ENGINES)
def test_a_broader_mapping_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog=None, reason="test")
    targets = targets_of(store)
    customer, party = Entity(name="customer"), Entity(name="party")
    statements = broader_statements(customer, party, ["crm"], ["crm", "ap"], targets)
    asyncio.run(_run(store, statements))  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    asyncio.run(_run(store, statements))
    assert len(sent) == 3


class _Broker:
    """A store broker recording the DuckDB SQL it is sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: list | None = None) -> list[tuple]:
        self.sent.append(sql)
        return _counted(sql)

    def read_arrow(self, sql: str) -> pa.Table:
        self.sent.append(sql)
        return NOTHING_ASKED

    def execute_all(self, sqls: list[str]) -> None:
        self.sent.extend(sqls)


def test_a_broker_store_resolution_reads_no_text(monkeypatch):
    runtime = _runtime("duckdb")
    engine_sent = _seam(runtime, monkeypatch)
    broker = _Broker()
    store = BrokerStore(runtime, broker, reason="test")
    _resolve_all(store)
    broker.sent.clear()
    _refuse_parse(monkeypatch)
    _resolve_all(store)
    # Every resolution statement runs on the broker, none on the engine.
    assert engine_sent == []
    assert len(broker.sent) == TREE_STATEMENTS
