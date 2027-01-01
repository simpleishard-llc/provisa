# Copyright (c) 2026 Kenneth Stott
# Canary: 7d0b6e14-3f5a-4c8e-9b21-e6a47c90d5f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the approval hook adds is held on a table read under governance's own name (REQ-203,
REQ-039). The hook's filter, the role's row rule and its masks name a table as it is registered,
and find it whatever the statement calls it and whatever columns it has; a statement Provisa wrote
itself is narrowed as a client's is; a nested list is of the rows they leave. Rows are read on
DuckDB, ClickHouse and PostgreSQL."""

# Requirements: REQ-039, REQ-203, REQ-266, REQ-1942, REQ-1986, REQ-2404

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.api.governed_model import governed_on
from provisa.cache.store import NoopCacheStore
from provisa.compiler.approval_filter import filter_rules, narrowed
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.compiler.stage2 import governed_tree
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.executor import json_encoders as je
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.pgwire.own_statement import govern_own_statement
from provisa.transpiler import transpile
from tests import city_rows
from tests.nested_forms import compiled
from tests.unit import test_governed_relation_source_name as source
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.live_engine_doubles import ORG
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, _Hook, _install
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_governed_relation_source_name import _MASK, clickhouse  # noqa: F401
from tests.unit.test_nested_read_beside_aggregate import _IDS, _role
from tests.unit.test_nested_read_by_index import held  # noqa: F401
from tests.unit.test_own_statements import _DELETE, _grant_delete, _keys
from tests.unit.test_reserved_names import _with_view

_VIEW = "SELECT id, fare FROM pg.s.trips"


def _tree(sql: str) -> exp.Expr:
    """A governed statement, with its tables named by their schema, as the engines here hold them."""
    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        table.set("catalog", None)
    return tree


def _on_duckdb(sql: str) -> list[tuple]:
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        return con.execute(transpile.transpile(_tree(sql), "duckdb", generated=False)).fetchall()


@pytest.fixture
def trips(pipeline, monkeypatch):  # noqa: F811
    """The one pipeline over ``s.trips(id, fare)``, (1, 10) and (2, 20), whose source has struct
    columns nobody registered: ``part``, ``held`` and ``trips``, each with an ``id`` and a
    ``fare`` of its own. ``given`` says the role's row rule and mask, or its view's own rule."""

    def given(rule=None, mask=None, view=None):
        if view is not None:
            _with_view(monkeypatch, _VIEW, view)
        else:
            monkeypatch.setattr(app_mod, "state", source._served(rule, mask), raising=False)
        state = app_mod.state
        state.source_dialects = {"pg": "postgres"}
        state.response_cache_store = NoopCacheStore()
        state.view_context = state.contexts["analyst"]
        state.org_id = "root"
        return SimpleNamespace(state=state, mod=pipeline.mod)

    return given


_FILTERS = [
    "fare < 15",
    "trips.fare < 15",
    "s.trips.fare < 15",
    '"trips"."fare" < 15 AND trips.id < 9',
    "id IN (SELECT t.id FROM s.trips AS t WHERE t.fare < 15)",
    "trips.id IN (SELECT zones.id FROM zones WHERE zones.name = 'a')",
]
# Each reads the ids of ``s.trips``, under the name of a column of it, of another table, or its own.
_READS = [
    "SELECT part.id FROM s.trips part",
    "SELECT held.id FROM s.trips held",
    "SELECT trips.id FROM s.trips",
    "SELECT id FROM s.trips",
    "SELECT zones.id FROM s.trips zones",
    "SELECT fare.id FROM s.trips fare",
    "WITH zones AS (SELECT part.id FROM s.trips part) SELECT zones.id FROM zones",
    "SELECT x.id FROM (SELECT part.id FROM s.trips part) x",
]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("predicate", _FILTERS)
async def test_a_filter_holds_on_the_registered_columns_whatever_the_alias(
    trips,
    clickhouse,  # noqa: F811
    path,
    predicate,
):
    p = trips()
    hook = _install(p.state, _Hook(additional_filter=predicate), (1,))
    read = {}
    for sql in _READS:
        governed = await _PATHS[path](p, sql)
        rows = [str(row[0]) for row in _on_duckdb(governed)]
        read[sql] = (rows, source._on_clickhouse(clickhouse, _tree(governed)))
    assert read == {sql: (["1"], ["1"]) for sql in _READS}
    assert [(a.tables, a.columns) for a in hook.asked] == [(["1"], ["id"])] * len(_READS)


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    ("rule", "predicate", "ids"),
    [
        ("trips.id < 9", "trips.fare < 15", [1]),
        ("trips.fare > 15", "trips.id < 9", [2]),
        ("s.trips.fare > 15", "fare < 15", []),
        (
            "EXISTS (SELECT 1 FROM s.zones WHERE zones.id = trips.id AND zones.name = 'b')",
            "id IN (SELECT trips.id FROM s.trips)",
            [2],
        ),
    ],
)
async def test_a_filter_is_added_to_the_roles_row_rule(trips, path, rule, predicate, ids):
    p = trips(rule)
    _install(p.state, _Hook(additional_filter=predicate), (1,))
    for sql in _READS:
        assert [r[0] for r in _on_duckdb(await _PATHS[path](p, sql))] == ids, sql


@pytest.mark.asyncio
@_every_path
async def test_a_filter_is_judged_on_the_value_a_mask_hides(trips, clickhouse, path):  # noqa: F811
    p = trips(mask=_MASK)
    hook = _install(p.state, _Hook(additional_filter="trips.fare < 15"), (1,))
    governed = await _PATHS[path](p, "SELECT part.id, part.fare FROM s.trips part")
    assert _on_duckdb(governed) == [(1, None)]
    assert source._on_clickhouse(clickhouse, _tree(governed)) == ["1\t\\N"]
    assert hook.asked[0].columns == ["id", "fare"]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "predicate",
    [
        f"{SOURCE_NAME}.fare < 15",
        f"id IN (SELECT {SOURCE_NAME}.id FROM s.zones {SOURCE_NAME})",
        "id IN (SELECT zones.fare FROM s.zones)",
        "id IN (SELECT trips.fare FROM s.zones AS trips)",
    ],
)
async def test_a_filter_governance_would_not_put_on_the_row_is_a_denial(
    trips, path, predicate, monkeypatch
):
    """One of governance's own names, or a column its subquery's relation does not have: the
    request is refused as the hook's answer and recorded, as any filter a table cannot hold."""
    denied = []

    async def _denial(sql, *_args, named=(), approval_remembered=False):
        denied.append((sql, approval_remembered))

    monkeypatch.setattr("provisa.audit.pipeline.write_denial", _denial)
    p = trips()
    _install(p.state, _Hook(additional_filter=predicate), (1,))
    with pytest.raises(p.mod.ApprovalDenied, match="its filter is no row rule"):
        await _PATHS[path](p, "SELECT id FROM s.trips")
    # The hook was asked, not answered from what it remembers (REQ-203).
    assert denied == [("SELECT id FROM s.trips", False)]


# --- a statement Provisa wrote --------------------------------------------------------------------

_OWN = "SELECT _provisa_v.id FROM s.trips _provisa_v"


@pytest.mark.asyncio
async def test_a_statement_provisa_wrote_is_narrowed_as_a_clients_is(trips):
    """Governed again with the filter, it still says which of its names are Provisa's; whether it
    was kept or is new."""
    p = trips()
    hook = _install(p.state, _Hook(additional_filter="trips.fare < 15"), (1,))
    for _ in range(2):
        plan = await govern_own_statement(sqlglot.parse_one(_OWN, read="postgres"), "analyst")
        assert _on_duckdb(plan.sql) == [(1,)]
    assert [a.tables for a in hook.asked] == [["1"], ["1"]]
    with pytest.raises(GovernanceRefused) as refused:  # a client's same words
        await p.mod._govern_and_route(_OWN, "analyst")
    assert [v.code for v in refused.value.violations] == ["V008"]


@pytest.fixture
def run(monkeypatch):
    """The pipeline's terminal: the statement run on DuckDB, a mutation kept."""

    async def _run(plan, state=None):
        if plan.kept is not None:
            from provisa.pgwire.kept_mutations import keep

            return await keep(plan.kept, app_mod.state)
        return QueryResult(rows=_on_duckdb(plan.sql), column_names=["id"])

    monkeypatch.setattr(_pipeline, "_execute_plan", _run)
    return _run


async def _routed_step(governed):
    """``governed`` as the approval hook lets it run, its filter applied, as ``_route_bounded``
    asks it; and the key read's step routed as ``route_governed`` routes it (its ``_key_reader``),
    so the ``run`` terminal is handed a plan."""
    with governed_on(app_mod.state, governed.surface, governed.role_id, governed.sql):
        approved, _remembered, asked = await _pipeline._approved(governed, app_mod.state, None)

    async def step(key, table_ids):
        with governed_on(app_mod.state, approved.surface, approved.role_id, approved.sql):
            return await _pipeline.route_governed(
                _pipeline._step(
                    approved,
                    key,
                    sql=key.sql(dialect="postgres"),
                    parsed=key.copy(),
                    comment_params=None,
                    memo={},
                    table_ids=table_ids,
                ),
                approval_asked=asked,
            )

    return approved, step


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "predicate", "keys"),
    [
        ("fare < 99", "trips.id = 2", [2]),
        ("fare < 15", "trips.id = 2", []),
        ("fare < 15", None, [1]),
    ],
)
async def test_a_parameters_values_are_read_under_the_filter(trips, run, rule, predicate, keys):
    """Over a view with a row rule of its own, which stands in the read under governance's names."""
    p = trips(view=rule)
    hook = _install(p.state, _Hook(additional_filter=predicate), (1,))
    assert await _keys("id", _routed_step) == keys
    assert [a.operation for a in hook.asked] == ["query"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "predicate", "keys"),
    [
        ("fare < 99", None, [1, 2]),
        ("fare < 99", "trips.id = 2", [2]),
        ("fare < 99", "trips.fare < 15", [1]),
        ("fare < 15", "trips.id = 2", []),
    ],
)
async def test_a_kept_mutation_reads_under_its_filter_and_is_asked_for_once(
    trips, run, monkeypatch, rule, predicate, keys
):
    """Its read is cut from the governed mutation, whose tables stand under governance's name."""
    from provisa.core import env_changes, environments, request_context

    p = trips(view=rule)
    _grant_delete(p.state)
    hook = _install(p.state, _Hook(additional_filter=predicate), (1,))
    p.state._active_runtime = lambda: SimpleNamespace(mutation_handling="reversible", kept={1})
    p.state.pg_source_enums = {}
    kept = []

    async def _keep(_conn, _schema, _table_id, _types, op, rows, *, by):
        kept.append((op, rows))
        return len(rows)

    async def _rebuilt() -> None:
        return None

    @asynccontextmanager
    async def _acquire():
        yield object()

    p.state.tenant_db = SimpleNamespace(
        acquire=_acquire, capabilities=SimpleNamespace(dialect="postgresql")
    )
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(app_mod, "_rebuild_schemas", _rebuilt)
    monkeypatch.setattr(environments, "org_schema", lambda _org, _env: "org_env")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")
    token = set_current_org(ORG)
    try:
        plan = await p.mod._govern_and_route(_DELETE, "analyst")
        await run(plan)
    finally:
        reset_current_org(token)
    assert kept == [("delete", [{"id": key} for key in keys])]
    assert [a.operation for a in hook.asked] == ["mutation"]


# --- nested lists ---------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize(
    ("kept", "predicate"),
    [
        (lambda t: t["fare"] is not None and t["fare"] < 4, "trips.fare < 4"),
        (lambda t: t["driver_id"] == 1, "trips.driver_id IN (SELECT trips.id FROM drivers AS trips WHERE trips.id = 1)"),
    ],
    ids=["its own column", "a subquery"],
)  # fmt: skip
@pytest.mark.parametrize("indexes", [city_rows.INDEXED, {}], ids=["per row", "grouped"])
@pytest.mark.parametrize("engine", ["postgres", "duckdb"])
@pytest.mark.parametrize("limit", [2, 1001])
def test_a_nested_list_is_the_first_of_the_rows_the_filter_the_rule_and_the_mask_leave(
    held,  # noqa: F811
    role,
    kept,
    predicate,
    indexes,
    engine,
    limit,
):
    """A short list's limit is written in the statement and a longer one's bound (REQ-2404): each
    is of the rows governance leaves, whichever form the read takes."""
    import psycopg

    gov = _role(role)
    if role == "narrowed":  # a rule that names its table, whose rows stand under another name
        gov.rls_rules[_IDS["trips"]] = as_rule("trips.fare >= 1")
    ids = {_IDS["trips"]}
    gov = narrowed(gov, filter_rules(predicate, gov, covered=ids, read=ids))
    root, tree = compiled(
        "{ zones(order_by: [{id: asc}]) { id kind"
        f" trips(order_by: [{{id: desc}}], limit: {limit}) {{ id fare }} }} }}"
    )
    governed = governed_tree(tree, gov, params=root.params)
    assert (f'"_row" <= {limit}' in governed.sql("postgres")) == (limit == 2)

    tables = {
        name: [
            dict(zip(columns, row, strict=True))
            for row in held.execute(f"SELECT {', '.join(columns)} FROM city.{name}").fetchall()  # noqa: S608
        ]
        for name, columns in city_rows.TABLES.items()
    }
    if engine == "postgres":
        cur = psycopg.RawCursor(held)
        cur.execute(city_rows.on_postgres(governed, indexes), root.params)
        rows = cur.fetchall()
    else:
        with duckdb.connect() as con:
            con.execute("CREATE SCHEMA city")
            for name, columns in city_rows.TABLES.items():
                con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INT' for c in columns)})")
                if tables[name]:
                    con.executemany(
                        f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})",  # noqa: S608
                        [tuple(row.values()) for row in tables[name]],
                    )
            rows = con.execute(city_rows.on_duckdb(governed), root.params).fetchall()
    batches = je._encoders().RowBatches([rows], None)
    answer = json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)

    ruled = [
        t
        for t in sorted(tables["trips"], key=lambda t: -t["id"])
        if kept(t) and (role == "open" or (t["fare"] or 0) >= 1)
    ]
    assert any(t["zone_id"] for t in ruled)
    assert answer == [
        {
            "id": zone["id"],
            "kind": zone["kind"] if role == "open" else None,
            "trips": [
                {"id": t["id"], "fare": t["fare"]} for t in ruled if t["zone_id"] == zone["id"]
            ][:limit],
        }
        for zone in sorted(tables["zones"], key=lambda z: z["id"])
    ]


def test_a_rule_and_a_filter_of_one_role_stand_on_the_same_row():
    """Both are put under governance's name; neither keeps the name it was written with."""
    gov = _role("open")
    gov.rls_rules = RLSContext(rules={_IDS["trips"]: as_rule("trips.fare >= 1")}).rules
    ids = {_IDS["trips"]}
    rules = filter_rules("city.trips.driver_id = 1", gov, covered=ids, read=ids)
    tree = governed_tree(
        sqlglot.parse_one("SELECT driver_id.id FROM city.trips driver_id", read="postgres"),
        narrowed(gov, rules),
    )
    where = tree.args["from_"].this.this.args["where"]
    assert {c.table for c in where.find_all(exp.Column)} == {SOURCE_NAME}
    assert {c.name for c in where.find_all(exp.Column)} == {"fare", "driver_id"}
