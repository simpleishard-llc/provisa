# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3512c7-cd87-4271-a9ef-0834f78209a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320 (amended 2026-12-21, EVERY COLUMN): a column of any type whose type at its source has
changed is found after a build and on a schedule, and refused by name, as is every view and metric
that reads it; every other read is answered, and no build waits on a source."""

# Requirements: REQ-2320

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.api import app_rebuild, column_drift
from provisa.api.column_drift import Drift
from provisa.compiler.metric_expand import (
    compile_metrics,
    expand_metric_query,
    metric_semantic_statement,
)
from provisa.compiler.prepared import metric_tables_from_state
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.models import Metric
from provisa.core.listed_types import Listed, differs
from tests.unit.test_json_column_drift import _column, _listed, _lister, _table, drifts, kinds
from tests.unit.test_redefined_view_refused import _model_built, _store_alone
from tests.unit.test_stored_view_readers import model as readers  # noqa: F401 -- the fixture

pytestmark = pytest.mark.unit

CODE = "model.json_column_drift"
LIVE = [(7,), (8,)]


async def test_a_plain_columns_changed_type_is_found() -> None:
    tables = [_table("orders", _column("id", "integer"), _column("amount", "integer"))]
    listing = _lister(
        {"orders": _listed(id=("integer", "postgresql"), amount=("text", "postgresql"))}
    )
    found = await drifts(tables, listing, {})
    assert found == {("shop", "public", "orders", "amount"): Drift("integer", "text")}
    column_drift.apply(tables, found)
    assert [c.get("drifted_to") for c in tables[0]["columns"]] == [None, "text"]


@pytest.mark.parametrize(
    ("was", "now"),
    [
        (Listed("varchar", "duckdb"), Listed("VARCHAR", "duckdb")),
        (Listed("int4"), Listed("integer")),
        (Listed("timestamptz"), Listed("timestamp with time zone")),
        (Listed("int4[]"), Listed("integer[]")),
        (Listed("numeric"), Listed("numeric")),  # its measured size is not its source's (REQ-826)
    ],
)
def test_a_type_said_another_way_is_no_drift(was, now) -> None:
    assert differs(was, now) is False


@pytest.mark.parametrize(
    ("was", "now"),
    [
        ("numeric(10,2)", "numeric(12,4)"),
        ("numeric", "numeric(12,4)"),
        ("character varying(20)", "character varying(40)"),
        ("bigint", "integer"),
        ("text", "inet"),
        ("inet", "cidr"),
        ("integer", "integer[]"),
        ("struct(a integer)", "struct(a varchar)"),
    ],
)
def test_another_type_or_size_is_drift(was, now) -> None:
    assert differs(Listed(was), Listed(now)) is True


@pytest.mark.parametrize(
    ("was", "now"),
    [
        ("numeric", "double"),
        ("character varying(20)", "varchar"),
        ("address", "struct(a integer)"),
        ("numeric[]", "double[]"),
    ],
)
def test_two_listers_views_of_one_type_are_not_told_apart(was, now) -> None:
    """A source's driver not up yet, its columns are listed by the engine that attaches it."""
    assert differs(Listed(was), Listed(now, "duckdb")) is None


async def test_a_listing_that_cannot_tell_keeps_what_was_found() -> None:
    tables = [_table("orders", _column("amount", "numeric"))]
    by_the_engine = _lister({"orders": _listed(amount=("double", "duckdb"))})
    held = {("shop", "public", "orders", "amount"): Drift("numeric", "text")}
    assert await drifts(tables, by_the_engine, held) == held
    assert await drifts(tables, by_the_engine, {}) == {}


async def test_a_declared_type_other_than_the_sources_is_no_drift() -> None:
    column = _column("visited", "text", data_type="date")
    listing = _lister({"visits": _listed(visited=("text", "postgresql"))})
    assert await drifts([_table("visits", column)], listing, {}) == {}


async def test_a_type_not_recorded_is_recorded_and_refuses_nothing() -> None:
    column = _column("id", "integer", listed_type=None, listed_by=None)
    listing = _lister({"orders": _listed(id=("bigint", "postgresql"))})
    tables = [_table("orders", column)]
    drifted, first = await column_drift.found(tables, listing, {}, {}, kinds(tables))
    assert drifted == {}
    assert first == {("shop", "public", "orders", "id"): Listed("bigint")}


@pytest.mark.parametrize(
    "over",
    [
        {"epoch_unit": "s", "data_type": "timestamp"},
        {"embedding": True},
    ],
)
async def test_a_column_the_model_reads_as_another_type_is_checked_too(over) -> None:
    """What is compared is the source's own type, so what the model makes of it is no matter."""
    listing = _lister({"orders": _listed(c=("text", "postgresql"))})
    [found] = (
        await drifts([_table("orders", _column("c", "bigint", **over))], listing, {})
    ).values()
    assert found == Drift("bigint", "text")


async def test_a_parameter_is_no_column_of_its_source() -> None:
    column = _column("c", "text", native_filter_type="column_value")
    listing = _lister({"orders": _listed(c=("integer", "postgresql"))})
    assert await drifts([_table("orders", column)], listing, {}) == {}


async def test_an_empty_listing_is_no_answer() -> None:
    """An engine lists nothing of a source it cannot reach."""
    held = {("shop", "public", "orders", "amount"): Drift("integer", "text")}
    tables = [_table("orders", _column("amount", "integer"))]
    assert await drifts(tables, _lister({"orders": []}), held) == held


async def test_a_source_that_is_down_delays_no_other() -> None:
    down = {**_table("slow", _column("a", "integer")), "source_id": "down"}
    tables = [down, _table("orders", _column("amount", "integer"))]
    answered, never = asyncio.Event(), asyncio.Event()

    async def listing(source_id, _schema, _table_name):
        if source_id == "down":
            await never.wait()
        answered.set()
        return _listed(amount=("text", "postgresql"))

    check = asyncio.create_task(drifts(tables, listing, {}))
    await asyncio.wait_for(answered.wait(), 5)
    assert not check.done()
    never.set()
    assert ("shop", "public", "orders", "amount") in await check


@pytest.fixture
def attached(tmp_path, monkeypatch):
    """A file database the bound engine lists by attaching it: a lister of its tables, and what
    became of each engine instance opened to list them."""
    import sqlite3

    from provisa.core.models import SourceType
    from provisa.federation import duckdb_runtime
    from provisa.federation.backend import EngineBackend
    from provisa.federation.engine import build_engine

    path = tmp_path / "shop.sqlite"
    db = sqlite3.connect(path)
    for name in ("orders", "items", "customers"):
        db.execute(f"CREATE TABLE {name} (id INTEGER, amount TEXT)")
    db.commit()
    db.close()
    source = SimpleNamespace(
        id="shop",
        type=SourceType.sqlite,
        path=str(path),
        max_live_concurrency=None,
        pool_max=10,
        download_from=None,
    )
    instances = []

    class Counted(duckdb_runtime.DuckDBFederationRuntime):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            instances.append("open")
            self._nth = len(instances) - 1

        def close(self) -> None:
            super().close()
            instances[self._nth] = "closed"

    monkeypatch.setattr(duckdb_runtime, "DuckDBFederationRuntime", Counted)
    backend = EngineBackend(build_engine())

    async def listing(_source_id, schema, table):
        described = await asyncio.to_thread(backend.introspect_columns, None, source, schema, table)
        return _listed(**{name: (kind, "duckdb") for name, kind in described.items()})

    return SimpleNamespace(listing=listing, instances=instances)


async def test_a_sources_tables_are_listed_through_one_attach_of_it(attached) -> None:
    """An engine instance opened for each table made a check of 300 tables after every save tens
    of seconds of every core, beside the requests (run 51752690473)."""
    tables = [
        _table(name, _column("id", "BIGINT", "duckdb"), _column("amount", "BIGINT", "duckdb"))
        for name in ("orders", "gone", "items", "customers")
    ]
    found = await drifts(tables, attached.listing, {})
    # A table the source holds no more says nothing, and the ones after it are listed.
    assert {key[2] for key in found} == {"orders", "items", "customers"}
    assert attached.instances == ["closed"]


async def test_each_check_attaches_its_sources_again(attached) -> None:
    """An attach kept between checks would list the columns it first saw."""
    tables = [_table("orders", _column("id", "BIGINT", "duckdb"))]
    await drifts(tables, attached.listing, {})
    await drifts(tables, attached.listing, {})
    assert attached.instances == ["closed", "closed"]


async def test_an_attach_is_let_go_when_the_check_is_ended(attached) -> None:
    listed, never = asyncio.Event(), asyncio.Event()

    async def listing(source_id, schema, table):
        if table == "items":
            listed.set()
            await never.wait()
        return await attached.listing(source_id, schema, table)

    tables = [_table(name, _column("id", "BIGINT", "duckdb")) for name in ("orders", "items")]
    check = asyncio.create_task(drifts(tables, listing, {}))
    await asyncio.wait_for(listed.wait(), 30)
    check.cancel()
    with pytest.raises(asyncio.CancelledError):
        await check
    assert attached.instances == ["closed"]


def test_a_build_starts_the_check_and_waits_for_nothing(monkeypatch) -> None:
    from provisa.core import connection_loop

    spawned = []

    def spawn(work, *, name):
        spawned.append(name)
        work.close()  # never run here: the build has its answer already

    monkeypatch.setattr(connection_loop, "spawn_background", spawn)
    runtime = SimpleNamespace(tables=[_table("orders", _column("amount", "integer"))])
    state = SimpleNamespace(_active_runtime=lambda: runtime, source_types={"shop": "postgresql"})
    column_drift.start(state)
    assert spawned == ["column-drift"]


async def test_builds_published_while_a_check_runs_are_followed_by_one_more(monkeypatch) -> None:
    runtime = SimpleNamespace(tables=[])
    state = SimpleNamespace(_active_runtime=lambda: runtime)
    began, release = asyncio.Event(), asyncio.Event()
    checks = []

    async def check(_state) -> None:
        checks.append(len(checks))
        began.set()
        await release.wait()

    monkeypatch.setattr(column_drift, "_check_logged", check)
    first = asyncio.create_task(column_drift._check_one_at_a_time(state))
    await asyncio.wait_for(began.wait(), 5)
    for _build in range(3):
        await asyncio.wait_for(column_drift._check_one_at_a_time(state), 5)
    assert checks == [0]
    release.set()
    await asyncio.wait_for(first, 5)
    assert checks == [0, 1]
    await asyncio.wait_for(column_drift._check_one_at_a_time(state), 5)
    assert checks == [0, 1, 2]


async def test_the_check_starts_once_the_builds_pass_has_warmed_the_roles(monkeypatch) -> None:
    """Started with the build, it ran beside the save that made it, which was answered in twice
    its time (UI e2e run 51580639898)."""
    from provisa.api import app, app_loaders, rebuild_trace

    order = []

    async def warm(*_args, **_kwargs) -> None:
        order.append("warmed")

    monkeypatch.setattr(app_loaders, "warm_role_surfaces", warm)
    monkeypatch.setattr(column_drift, "start", lambda _state: order.append("check"))
    steps = app._after_answer_steps(
        runtime=SimpleNamespace(role_build_inputs=None, org_id="org-column-check"),
        env="prod",
        announce=False,
        checked={},
        names=None,
        build=None,
    )
    assert list(steps)[-1] == rebuild_trace.WARM_UP
    await steps[rebuild_trace.WARM_UP]()
    assert order == ["warmed", "check"]


@pytest.mark.parametrize(
    ("source_id", "source_type"),
    [
        ("shop", "websocket"),  # a fixed listing the registration form offers
        (
            "shop",
            "graphql_remote",
        ),  # the model's own columns read back, a steward's type among them
        ("provisa-admin", "postgresql"),  # Provisa's own tables, registered with each release
    ],
)
def test_a_listing_that_is_not_the_sources_is_not_asked_for(source_id, source_type) -> None:
    table = _table("events", _column("value", "integer"), source_id=source_id)
    runtime = SimpleNamespace(tables=[table])
    state = SimpleNamespace(_active_runtime=lambda: runtime, source_types={source_id: source_type})
    assert column_drift._asked(state) == []


def test_the_check_runs_on_a_schedule_in_every_worker() -> None:
    from provisa.scheduler.executor import PER_WORKER_JOB_IDS

    jobs = []
    column_drift.schedule(SimpleNamespace(add_job=lambda run, **job: jobs.append((run, job))))
    [(run, job)] = jobs
    assert run is column_drift.check_every_runtime
    assert job["id"] in PER_WORKER_JOB_IDS
    assert job["trigger"].interval.total_seconds() == column_drift.MINUTES * 60


@pytest.fixture
def drifted(readers, monkeypatch):  # noqa: F811
    """The model of ``sales.people`` and the views over it, its ``name`` now an integer."""
    state = readers.state
    [people] = [t for t in state.tables if t["table_name"] == "people"]
    [name] = [c for c in people["columns"] if c["column_name"] == "name"]
    monkeypatch.setitem(name, "listed_type", "varchar")
    monkeypatch.setitem(name, "drifted_to", "integer")
    columns = {("public", "people"): {"name": ("people", "name", "varchar", "integer")}}
    for ctx in (state.view_context, *state.contexts.values()):
        monkeypatch.setattr(ctx, "drifted_columns", columns, raising=False)
    return readers


async def _refusal(readers, sql: str) -> dict:  # noqa: F811
    with pytest.raises(ValueError) as refused:
        await readers.sql("analyst", sql)
    assert getattr(refused.value, "code", None) == CODE, refused.value
    return refused.value.params


async def test_the_column_is_refused_and_the_tables_others_are_read(drifted) -> None:
    said = await _refusal(drifted, "SELECT name FROM sales.people")
    assert (said["table"], said["column"]) == ("people", "name")
    assert (said["recorded_type"], said["current_type"]) == ("varchar", "integer")
    assert await drifted.sql("analyst", "SELECT id FROM sales.people") == LIVE


@pytest.mark.parametrize("returned", ["n.name AS name", "count(n.name) AS names"])
async def test_the_column_is_refused_over_cypher(drifted, returned) -> None:
    with pytest.raises(ValueError) as refused:
        await drifted.cypher("analyst", "people", returned)
    assert getattr(refused.value, "code", None) == CODE, refused.value
    assert refused.value.params["column"] == "name"


async def test_the_tables_others_are_read_over_cypher(drifted) -> None:
    assert await drifted.cypher("analyst", "people", "n.id AS id") == LIVE


@pytest.mark.parametrize("kind", ["plain", "stored", "bitemporal"])
async def test_a_view_over_it_is_refused_by_name_and_another_is_read(
    drifted, monkeypatch, kind
) -> None:
    state = drifted.state
    over = "SELECT id, name AS customer_name FROM sales.people"
    if kind == "plain":
        state.view_sql_map = {**state.view_sql_map, "sales.top": over}
    else:
        _store_alone(drifted, monkeypatch, "sales.top", over, kind)
    state.view_sql_map = {
        **state.view_sql_map,
        "sales.customer": "SELECT id, 'x' AS customer_name FROM sales.people",
    }
    app_rebuild.compile_registry_mvs_to_physical(state.mv_registry, state.view_context)
    _model_built(drifted)  # the build itself is made
    said = await _refusal(drifted, "SELECT id FROM sales.top")
    assert (said["view"], said["table"], said["column"]) == ("top", "people", "name")
    assert await drifted.sql("analyst", "SELECT id FROM sales.customer") == LIVE


async def test_a_metric_over_it_is_refused_by_name_and_another_is_read(
    drifted, monkeypatch
) -> None:
    metrics = {
        "names": Metric(name="names", expression="COUNT(DISTINCT people.name)"),
        "through": Metric(name="through", expression="metric('names') * 2"),
        "people_count": Metric(name="people_count", expression="COUNT(people.id)"),
    }
    monkeypatch.setattr(drifted.state, "metrics", metrics, raising=False)
    for name in ("names", "through"):
        said = await _refusal(drifted, f"SELECT value FROM metrics.{name}")
        assert (said["metric"], said["table"], said["column"]) == (name, "people", "name")
    assert await drifted.sql("analyst", "SELECT value FROM metrics.people_count") == [(2,)]


#: ``people`` as a steward names it over: the table ``staff``, its column ``name`` ``full_name``.
_RENAMED = {
    **_table(
        "people",
        _column("id", "integer"),
        _column("name", "varchar", alias="full_name", drifted_to="integer"),
    ),
    "id": 4,
    "alias": "staff",
}


@pytest.mark.parametrize(
    "read", ["people.name", "staff.name", "people.full_name", "staff.full_name", "staff.NAME"]
)
def test_a_metric_over_it_is_refused_under_an_alias_too(read) -> None:
    metrics = {
        "names": Metric(name="names", expression=f"COUNT(DISTINCT {read})"),
        "staff_count": Metric(name="staff_count", expression="COUNT(staff.id)"),
    }
    tables = metric_tables_from_state(SimpleNamespace(tables=[_RENAMED]))
    with pytest.raises(JsonColumnDrift) as refused:
        expand_metric_query(metric_semantic_statement("names", []), metrics, tables, [])
    assert refused.value.params == {
        "metric": "names",
        "table": "people",
        "column": "name",
        "recorded_type": "varchar",
        "current_type": "integer",
    }
    assert expand_metric_query(metric_semantic_statement("staff_count", []), metrics, tables, [])


def test_a_metric_over_it_does_not_fail_the_build() -> None:
    """A metric that does not compile fails the build (REQ-2438); one over a drifted column
    compiles, and is refused where it is read."""
    metrics = {"names": Metric(name="names", expression="COUNT(DISTINCT staff.name)")}
    compile_metrics(metrics, [_RENAMED], [])


_METRICS = [
    {"name": "revenue", "expression": "SUM(orders.amount)", "visible_to": ["admin"]},
    {"name": "orders_count", "expression": "COUNT(orders.id)", "visible_to": ["admin"]},
]


@pytest.fixture
def graphql():
    """GraphQL over a build of ``orders`` whose ``amount`` a check marked: a query to the physical
    SQL it is sent as."""
    from graphql import parse, validate

    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput, generate_schema
    from provisa.compiler.sql_gen import compile_query
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from tests.sql_text import lower_to_catalog_physical

    table = _table(
        "orders",
        _column("id", "integer", visible_to=["admin"]),
        _column("amount", "integer", visible_to=["admin"]),
        id=1,
        domain_id="shop",
        enable_aggregates=True,
        enable_group_by=True,
        write_ops=[],
        write_returns_rows=False,
        write_refused_forms=[],
    )
    key = ("shop", "public", "orders", "amount")
    column_drift.apply([table], {key: Drift("integer", "numeric(12,4)")})
    built = SchemaInput(
        tables=[table],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=n, data_type="integer", is_nullable=True)
                for n in ("id", "amount")
            ]
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["admin"], "domain_access": ["*"]},
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"shop": "postgresql"},
        metrics=_METRICS,
    )
    schema, ctx = generate_schema(built), build_context(built)

    def sent(query: str) -> list[str]:
        document = parse(query)
        assert not validate(schema, document)
        return [
            lower_to_catalog_physical(
                make_semantic_sql(root.statement_tree.copy(), ctx).sql(dialect="postgres"), ctx
            )
            for root in compile_query(document, ctx)
        ]

    sent.schema = schema
    return sent


def _aggregate(graphql, asked: str) -> str:
    [field] = [f for f in graphql.schema.query_type.fields if f.endswith("ggregate")]
    return f"{{ {field} {{ aggregate {{ {asked} }} }} }}"


@pytest.mark.parametrize("function", ["sum", "min", "max", "avg"])
def test_an_aggregate_of_it_is_refused_over_graphql(graphql, function) -> None:
    with pytest.raises(JsonColumnDrift) as refused:
        graphql(_aggregate(graphql, f"{function} {{ amount }}"))
    assert refused.value.params == {
        "table": "orders",
        "column": "amount",
        "recorded_type": "integer",
        "current_type": "numeric(12,4)",
    }


def test_a_metric_over_it_is_refused_by_name_over_graphql(graphql) -> None:
    with pytest.raises(JsonColumnDrift) as refused:
        graphql(_aggregate(graphql, "metrics { revenue }"))
    assert refused.value.params["metric"] == "revenue"
    assert refused.value.params["column"] == "amount"


def test_the_tables_other_columns_and_metrics_are_answered_over_graphql(graphql) -> None:
    assert graphql(_aggregate(graphql, "count sum { id } metrics { orders_count }"))
