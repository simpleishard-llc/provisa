# Copyright (c) 2026 Kenneth Stott
# Canary: 6f2d8a41-3e7b-4c95-a1d0-8b4e7f2c9a63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, ESTIMATE): the registration form shows, for a table with a ticked
or tagged prose column, how many texts would be embedded, about how long the first run takes, the
cost when the model's price is set, and the embedding service the text goes to."""

# Requirements: REQ-2282

from __future__ import annotations

import contextlib
import math
import types
from datetime import UTC, datetime, timedelta
from typing import Any

import duckdb
import pytest
from sqlglot import exp

import provisa.api.app as appmod
from provisa.api.admin import _embedding_estimate as estimate
from provisa.discovery import text_sample
from provisa.vector import text_runtime
from provisa.vector.text_embedding import Companion, Progress

ROWS = 1500
#: Every third note is empty or null: a refresh embeds only a text that holds a character.
NOTE = "the customer asked about the late delivery again"


def _source(kind: str, **kw: Any) -> Any:
    from provisa.core.models import Source

    return Source(id="src", type=kind, **kw)


def _runtime(state: Any) -> Any:
    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.runtime import EngineRuntime

    return EngineRuntime(build_duckdb_engine(), state)


def _tickets(con: Any) -> None:
    con.execute("CREATE TABLE tickets (id BIGINT, notes TEXT, subject TEXT)")
    con.execute(
        f"INSERT INTO tickets SELECT i, CASE i % 3 WHEN 0 THEN NULL WHEN 1 THEN '{NOTE}' "
        f"ELSE '' END, 'subject ' || i FROM range({ROWS}) t(i)"
    )


#: Of the 1,500 rows, the notes that hold a text and the subjects (all of them), with their
#: characters.
NOTES_HELD = ROWS // 3
SUBJECT_CHARS = sum(len(f"subject {i}") for i in range(ROWS))


def _model(**kw: Any) -> Any:
    from provisa.vector.registry import VectorModel

    return VectorModel(
        **{"id": "text-embedding-3-small", "provider": "openai", "dimensions": 8, **kw}
    )


@pytest.fixture
async def duck(monkeypatch, tmp_path):
    """The org's one source, a DuckDB file read through its own driver, and its model."""
    from provisa.executor.pool import SourcePool

    path = str(tmp_path / "d.duckdb")
    with duckdb.connect(path) as con:
        _tickets(con)
    pools = SourcePool()
    await pools.add("src", "duckdb", "", 0, path, "", "", made_at=0)
    source = _source("duckdb", path=path)
    _serve(monkeypatch, pools, source, _model(price_per_million_tokens=0.02))
    yield source
    await pools.close_all()


def _serve(monkeypatch, pools: Any, source: Any, model: Any) -> None:
    async def sources(_state):
        return [source]

    async def embedding_model(_state):
        return model

    async def measured(_state, model_id):
        return text_runtime.EmbeddingRate(model_id, 250.0, measured=True)

    monkeypatch.setattr(appmod.state, "source_types", {"src": source.type.value}, raising=False)
    monkeypatch.setattr(appmod.state, "source_pools", pools, raising=False)
    monkeypatch.setattr(appmod.state, "federation_engine", _runtime(appmod.state), raising=False)
    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", sources)
    monkeypatch.setattr("provisa.api.mcp.tools.enabled_embedding_model", embedding_model)
    monkeypatch.setattr(text_runtime, "embedding_rate", measured)
    monkeypatch.setattr("provisa.core.secrets_store.bound_to_request_org", contextlib.nullcontext)


async def test_a_table_under_the_bound_is_counted_text_by_text(duck):
    got = await estimate.embedding_estimate("src", "main", "tickets", ["notes", "subject"])
    assert got.status == estimate.COUNTED
    by_name = {c.name: (c.texts, c.tokens) for c in got.columns}
    assert by_name == {
        "notes": (NOTES_HELD, math.ceil(NOTES_HELD * len(NOTE) / 4)),
        "subject": (ROWS, math.ceil(SUBJECT_CHARS / 4)),
    }
    assert (got.per_second, got.rate_measured) == (250.0, True)
    assert got.price_per_million_tokens == 0.02
    assert (got.model, got.service, got.service_host) == ("text-embedding-3-small", "openai", None)


async def test_the_count_is_one_statement_bounded_at_the_source(duck, monkeypatch):
    from provisa.executor.pool import SourceHandles

    sent: list[Any] = []
    execute = SourceHandles.execute

    async def counted(self, source_id, bound):
        sent.append(bound)
        return await execute(self, source_id, bound)

    monkeypatch.setattr(SourceHandles, "execute", counted)
    await estimate.embedding_estimate("src", "main", "tickets", ["notes", "subject"])
    (only,) = sent
    assert f"LIMIT {text_sample.COUNT_BOUND + 1}" in only.text


async def test_a_table_past_the_bound_is_sized_by_its_sources_own_estimate(duck, monkeypatch):
    """Counting every row of a large table would itself be slow: DuckDB's own estimate of the
    table's rows stands in, at the share of the rows counted that hold a text, and says so."""
    monkeypatch.setattr(text_sample, "COUNT_BOUND", 299)
    got = await estimate.embedding_estimate("src", "main", "tickets", ["notes"])
    assert got.status == estimate.ESTIMATED
    ((notes,),) = [[c for c in got.columns if c.name == "notes"]]
    # The first 300 rows counted hold 100 notes: a third of the 1,500 the estimate says.
    assert notes.texts == NOTES_HELD
    assert notes.tokens == math.ceil(NOTES_HELD * len(NOTE) / 4)


async def test_a_stale_estimate_is_not_taken_over_the_rows_just_counted(duck, monkeypatch):
    async def stale(*_a):
        return 200

    monkeypatch.setattr(text_sample, "COUNT_BOUND", 299)
    monkeypatch.setattr(text_sample, "row_statistic", stale)
    got = await estimate.embedding_estimate("src", "main", "tickets", ["notes"])
    assert (got.status, got.bound) == (estimate.MORE_THAN, 299)


async def test_a_file_past_the_bound_with_no_estimate_says_it_holds_more(monkeypatch, tmp_path):
    from provisa.executor.pool import SourcePool

    path = tmp_path / "tickets.csv"
    with duckdb.connect() as con:
        _tickets(con)
        con.execute(f"COPY tickets TO '{path}' (HEADER)")
    source = _source("csv", path=str(path))
    _serve(monkeypatch, SourcePool(), source, _model())
    got = await estimate.embedding_estimate("src", "main", "tickets", ["subject"])
    assert got.status == estimate.COUNTED
    assert [(c.name, c.texts) for c in got.columns] == [("subject", ROWS)]
    monkeypatch.setattr(text_sample, "COUNT_BOUND", 999)
    got = await estimate.embedding_estimate("src", "main", "tickets", ["subject"])
    assert (got.status, got.bound) == (estimate.MORE_THAN, 999)
    assert got.price_per_million_tokens is None


async def test_a_source_only_its_own_reader_lands_is_not_counted(monkeypatch):
    from provisa.executor.pool import SourcePool

    source = _source("websocket")
    _serve(monkeypatch, SourcePool(), source, _model(base_url="http://embed.internal:8080/v1"))
    got = await estimate.embedding_estimate("src", "default", "events", ["body"])
    assert got.status == estimate.NOT_READ and got.columns == []
    # The service the text would go to is said all the same.
    assert (got.service, got.service_host) == ("openai", "embed.internal")


async def test_an_application_is_not_counted_through_its_service(monkeypatch):
    """An application is read a page at a time through its service: counting 100,001 of its rows
    would itself be slow, and it keeps no estimate registration can read."""
    from provisa.executor.pool import SourcePool
    from provisa.sources.applications import APPLICATION_TYPES

    assert "salesforce" in APPLICATION_TYPES
    _serve(monkeypatch, SourcePool(), _source("salesforce"), _model())

    async def never(*_a, **_k):
        raise AssertionError("an application's rows are not read to count them")

    monkeypatch.setattr(text_sample, "count_texts", never)
    got = await estimate.embedding_estimate("src", "default", "Case", ["Description"])
    assert (got.status, got.columns, got.service) == (estimate.NOT_READ, [], "openai")


async def test_an_org_with_no_embedding_model_embeds_nothing(duck, monkeypatch):
    async def none(_state):
        return None

    monkeypatch.setattr("provisa.api.mcp.tools.enabled_embedding_model", none)
    got = await estimate.embedding_estimate("src", "main", "tickets", ["notes"])
    assert (got.status, got.columns, got.service) == (estimate.NO_MODEL, [], None)


async def test_the_query_is_refused_a_caller_who_may_not_register_tables(monkeypatch):
    from provisa.api.admin.schema_query import Query

    def refused(_info, capability, *_a):
        raise PermissionError(f"Missing capability: {capability!r}")

    monkeypatch.setattr("provisa.api.admin.schema_query.require_capability", refused)
    with pytest.raises(PermissionError, match="table_registration"):
        await Query().embedding_estimate(None, "src", "main", "tickets", ["notes"])  # type: ignore[arg-type]


# -- the rate -----------------------------------------------------------------------------------

T0 = datetime(2026, 12, 1, 12, 0, 0)


def _ran(model: str, made: int, seconds: float | None, column: str = "notes") -> Progress:
    return Progress(
        companion=Companion(1, "support", "tickets", column),
        texts=made,
        embedded=made,
        made=made,
        refused=0,
        model=model,
        started_at=T0,
        finished_at=None if seconds is None else T0 + timedelta(seconds=seconds),
        following=None,
    )


async def _rate(monkeypatch, recorded: list[tuple[Progress, str]]) -> Any:
    from provisa.vector import text_runs

    async def status(_state, *, table_id=None):
        return [types.SimpleNamespace(progress=p, state=state) for p, state in recorded]

    monkeypatch.setattr(text_runs, "status", status)
    return await text_runtime.embedding_rate(object(), "m")


async def test_the_rate_is_the_one_the_models_refreshes_measured(monkeypatch):
    from provisa.vector.text_runs import FAILED, FINISHED, PAUSED

    got = await _rate(
        monkeypatch,
        [
            (_ran("m", 1000, 10, "notes"), FINISHED),
            (_ran("m", 3000, 10, "body"), FINISHED),
            (_ran("other", 100_000, 1, "subject"), FINISHED),  # another model's is not this one's
            (_ran("m", 3, 30, "title"), FINISHED),  # three texts measure the reads, not the service
            # A refresh that stopped short records no end: it measured nothing.
            (_ran("m", 5000, None, "comment"), PAUSED),
            (_ran("m", 5000, None, "remark"), FAILED),
        ],
    )
    assert (got.per_second, got.measured) == (200.0, True)


async def test_a_refresh_under_way_is_measured_to_now(monkeypatch):
    from provisa.vector.text_runs import RUNNING

    ran = _ran("m", 1000, None)
    got = await _rate(monkeypatch, [(ran, RUNNING)])
    elapsed = (datetime.now(UTC).replace(tzinfo=None) - T0).total_seconds()
    assert got.measured and got.per_second == pytest.approx(1000 / elapsed, rel=0.01)


async def test_before_any_refresh_the_rate_is_a_stated_assumption(monkeypatch):
    from provisa.vector.text_runs import FINISHED

    got = await _rate(
        monkeypatch, [(_ran("other", 5000, 5), FINISHED), (_ran("m", 10, 1), FINISHED)]
    )
    assert got.per_second == text_runtime.ASSUMED_TEXTS_PER_SECOND
    assert got.measured is False


# -- the statements, as each kind of server is sent them ---------------------------------------

#: Each kind's statistic, rendered for its driver: its bind style and dialect.
_STATISTICS = {
    "postgresql": ("numeric", "postgres", "pg_class"),
    "mysql": ("pyformat", "mysql", "table_rows"),
    "sqlserver": ("qmark", "tsql", "sys.partitions"),
    "oracle": ("named", "oracle", "num_rows"),
    "snowflake": ("pyformat", "snowflake", "row_count"),
}


@pytest.mark.parametrize("kind", sorted(_STATISTICS))
async def test_each_kind_is_asked_its_own_estimate_of_a_tables_rows(kind):
    from provisa.executor.result import QueryResult
    from provisa.transpiler import bind_style

    style, dialect, names = _STATISTICS[kind]
    sent: list[Any] = []

    async def execute(_source_id, bound):
        sent.append(bound)
        return QueryResult(rows=[(1500,)], column_names=["n"])

    pools = types.SimpleNamespace(
        has=lambda _source_id: True,
        execute=execute,
        bind_style=lambda _source_id: getattr(bind_style, style.upper()),
        dialect_for=lambda _source_id: dialect,
    )
    state = types.SimpleNamespace(source_pools=types.SimpleNamespace(now=lambda _why: pools))
    got = await text_sample.row_statistic(state, _source(kind), "sales", "tickets")
    (bound,) = sent
    assert got == 1500 and names in bound.text and bound.values == ("sales", "tickets")


@pytest.mark.parametrize("unrecorded", [None, -1.0])
async def test_a_table_with_no_estimate_recorded_has_none(unrecorded):
    from provisa.executor.result import QueryResult
    from provisa.transpiler import bind_style

    async def execute(_source_id, _bound):
        return QueryResult(rows=[(unrecorded,)], column_names=["n"])

    pools = types.SimpleNamespace(
        has=lambda _source_id: True,
        execute=execute,
        bind_style=lambda _source_id: bind_style.NUMERIC,
        dialect_for=lambda _source_id: "postgres",
    )
    state = types.SimpleNamespace(source_pools=types.SimpleNamespace(now=lambda _why: pools))
    assert await text_sample.row_statistic(state, _source("postgresql"), "s", "t") is None


@pytest.mark.parametrize(
    ("dialect", "bounded"),
    [
        ("postgres", "LIMIT 100001"),
        ("mysql", "LIMIT 100001"),
        ("tsql", "TOP 100001"),
        ("oracle", "FETCH FIRST 100001 ROWS ONLY"),
        ("snowflake", "LIMIT 100001"),
    ],
)
def test_the_count_is_bounded_in_each_dialect(dialect, bounded):
    read = text_sample.counting(["notes"], text_sample.COUNT_BOUND)(
        exp.table_("tickets", db="sales", quoted=True)
    )
    sql = read.sql(dialect)
    assert bounded in sql
    assert ("LEN(" if dialect == "tsql" else "LENGTH(") in sql.upper()


def _ui_document(name: str) -> str:
    """The operation ``name`` as the UI sends it, from its own document."""
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "hooks" / "admin.graphql"
    ).read_text()
    start = text.index(f"query {name}(")
    depth, i = 0, text.index("{", start)
    while True:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
        if depth == 0:
            return text[start:i]


async def test_the_forms_own_query_is_answered_by_the_admin_api(duck, monkeypatch):
    from provisa.api.admin.schema import admin_schema

    monkeypatch.setattr(appmod.state, "source_allowed_domains", {}, raising=False)
    answered = await admin_schema.execute(
        _ui_document("EmbeddingEstimate"),
        variable_values={
            "sourceId": "src",
            "schemaName": "main",
            "tableName": "tickets",
            "columns": ["notes"],
        },
        context_value={},
    )
    assert answered.errors is None, answered.errors
    assert answered.data == {
        "embeddingEstimate": {
            "status": "counted",
            "columns": [
                {
                    "name": "notes",
                    "texts": NOTES_HELD,
                    "tokens": math.ceil(NOTES_HELD * len(NOTE) / 4),
                }
            ],
            "bound": None,
            "perSecond": 250.0,
            "rateMeasured": True,
            "pricePerMillionTokens": 0.02,
            "model": "text-embedding-3-small",
            "service": "openai",
            "serviceHost": None,
        }
    }
