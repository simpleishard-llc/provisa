# Copyright (c) 2026 Kenneth Stott
# Canary: 24c4eebc-7bf1-43f8-9a87-e8404b2ecad1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: BigQuery as a federation engine through the REAL query pipeline + a zero-copy GCS external link.

Drives the actual Provisa primitives (compile → govern → catalog-physical → transpile(bigquery)),
MATERIALIZES demo rows into a BigQuery dataset via ``land_table`` (columnar load
job), reads them back via the Arrow path (Storage Read API), and asserts RLS filters on the live
warehouse. A second test seeds a Parquet file on GCS and drives the ATTACH connector's
``attach_source`` — a BigQuery EXTERNAL TABLE over the GCS object (``table_type = EXTERNAL``), read
zero-copy. Skipped without GCP creds (GOOGLE_CLOUD_PROJECT + GOOGLE_APPLICATION_CREDENTIALS)."""

from __future__ import annotations

import asyncio
import os
from datetime import date
from types import SimpleNamespace

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("google.cloud.bigquery", reason="google-cloud-bigquery required")

_HAVE = bool(
    os.environ.get("GOOGLE_CLOUD_PROJECT") and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
)
pytestmark.append(
    pytest.mark.skipif(
        not _HAVE,
        reason=f"not set: {unset('GOOGLE_CLOUD_PROJECT', 'GOOGLE_APPLICATION_CREDENTIALS')}",
    )
)

from provisa.compiler.context import build_context  # noqa: E402
from provisa.compiler.introspect import ColumnMetadata  # noqa: E402
from provisa.compiler.parser import parse_query  # noqa: E402
from provisa.compiler.rls import RLSContext  # noqa: E402
from provisa.compiler.schema_gen import SchemaInput, generate_schema  # noqa: E402
from provisa.compiler.sql_gen import compile_query  # noqa: E402
from tests.sql_text import rewrite_semantic_to_catalog_physical  # noqa: E402
from provisa.compiler.stage2 import build_governance_context  # noqa: E402
from tests.sql_text import apply_governance  # noqa: E402
from provisa.federation.bigquery_runtime import BigQueryFederationRuntime  # noqa: E402
from provisa.transpiler.transpile import transpile  # noqa: E402
from tests.integration.live_teardown import none_remain, run_every, run_name  # noqa: E402
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows  # noqa: E402

_PROJ = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
_ADMIN = {
    "description": "Test role.",
    "id": "admin",
    "capabilities": ALL_DATA_CAPABILITIES,
    "domain_access": ["*"],
}
_SRC = "bq-e2e"
# The run's own datasets and GCS prefix (REQ-254): teardown removes exactly these.
_DS = run_name("provisa_e2e_it")
_EXT_DS = run_name("provisa_ext_it_ds")
_GCS_PREFIX = run_name("provisa_ext_it") + "/"


def _col(n, d="varchar", nl=True):
    return ColumnMetadata(column_name=n, data_type=d, is_nullable=nl)


def _si():
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": _SRC,
                "domain_id": "s",
                "schema_name": _DS,
                "table_name": "orders",
                "write_ops": registry_write_ops("bigquery"),
                "write_returns_rows": registry_write_returns_rows("bigquery"),
                "write_refused_forms": [],
                "columns": [
                    {"column_name": c, "visible_to": ["admin"]} for c in ("id", "region", "amount")
                ],
            }
        ],
        relationships=[],
        column_types={1: [_col("id", "integer", False), _col("region"), _col("amount", "double")]},
        naming_rules=[],
        role=_ADMIN,
        domains=[{"id": "s", "description": "S"}],
        source_types={_SRC: "bigquery"},
        source_catalogs={_SRC: _PROJ},  # BigQuery: catalog is the project (project.dataset.table)
    )


def _compile(rls=None):
    s = _si()
    ctx = build_context(s)
    compiled = compile_query(
        parse_query(generate_schema(s), "{ orders { id region amount } }", {}, ctx=ctx), ctx
    )[0]
    sql = compiled.sql
    if rls is not None:
        sql = apply_governance(
            sql, build_governance_context("admin", rls, {}, ctx, s.tables, role=_ADMIN)
        )
    return transpile(rewrite_semantic_to_catalog_physical(sql, ctx), "bigquery", generated=True)


@pytest.fixture(scope="module")
def runtime():
    rt = BigQueryFederationRuntime(url=f"bigquery://{_PROJ}?location=US")
    try:
        yield rt
    finally:
        # Drop the whole per-source datasets (CASCADE takes their tables) — dropping only the
        # table would leak the dataset land_table auto-created. Covers both the landed
        # dataset and the external-link dataset; each read back gone, every step attempted.
        run_every(
            [(f"drop dataset {ds}", lambda ds=ds: _drop_dataset(rt, ds)) for ds in (_DS, _EXT_DS)]
            + [("close the runtime", rt.close)]
        )


def _drop_dataset(rt, ds: str) -> None:
    rt.connection.query(f"DROP SCHEMA IF EXISTS `{_PROJ}`.`{ds}` CASCADE").result()
    left = [d.dataset_id for d in rt.connection.list_datasets(_PROJ) if d.dataset_id == ds]
    none_remain("BigQuery datasets", left)


@pytest.mark.asyncio
async def test_bigquery_engine_land_govern_read_and_rls(runtime):
    await runtime.land_table(
        schema=_DS,
        table="orders",
        columns=[("id", "bigint"), ("region", "text"), ("amount", "double")],
        rows=[
            {"id": 1, "region": "west", "amount": 100.0},
            {"id": 2, "region": "east", "amount": 200.0},
            {"id": 3, "region": "west", "amount": 300.0},
        ],
        change_signal="ttl",
    )
    sql = _compile()
    assert f"`{_PROJ}`.`{_DS}`.`orders`" in sql  # governed name == where the runtime landed
    table = runtime.run_arrow(sql)
    assert table.num_rows == 3

    rls = runtime.run_arrow(_compile(RLSContext(rules={1: "region = 'west'"}, domain_rules={})))
    assert rls.num_rows == 2  # RLS removed the 'east' row on the live warehouse
    assert set(rls.column("region").to_pylist()) == {"west"}


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["arrow", "arrow stream", "rows", "async rows"])
async def test_bigquery_engine_binds_a_statements_values(runtime, terminal):
    """REQ-913: a statement with two values over a registered table, run as the engine runs it
    (``bound_physical``, then the backend's own terminal). Each value is bound where its ``$N``
    stood; a ``$2``, a ``%`` or an ``@p1`` inside a string is that string's, never a value."""
    from provisa.federation.engine import build_bigquery_engine

    await runtime.land_table(
        schema=_DS,
        table="orders",
        columns=[("id", "bigint"), ("region", "text"), ("amount", "double")],
        rows=[
            {"id": 1, "region": "west", "amount": 100.0},
            {"id": 2, "region": "east", "amount": 200.0},
            {"id": 3, "region": "east", "amount": 50.0},
        ],
    )
    si = _si()
    gql = '{ orders(where: { region: { eq: "east" }, amount: { gt: 150 } }) { id region amount } }'
    ctx = build_context(si)
    compiled = compile_query(parse_query(generate_schema(si), gql, {}, ctx=ctx), ctx)[0]
    assert sorted(compiled.params, key=str) == [150, "east"]
    rls = RLSContext(
        rules={1: "region <> '$2' AND region NOT LIKE '%w%' AND region <> '@p1'"},
        domain_rules={},
    )
    gov_ctx = build_governance_context("admin", rls, {}, ctx, si.tables, role=_ADMIN)
    physical_pg = rewrite_semantic_to_catalog_physical(apply_governance(compiled.sql, gov_ctx), ctx)

    backend = build_bigquery_engine().backend
    backend._runtime = runtime  # the fixture's project, which holds the registered table
    tree = backend.lower_physical(backend.statement(physical_pg), generated=True)
    state = SimpleNamespace(config=None)
    statement = backend.bound_physical(tree, compiled.params)
    assert "'$2'" in statement.text and "'%w%'" in statement.text
    if terminal == "arrow":
        rows = backend.execute_arrow(state, statement).to_pylist()
    elif terminal == "arrow stream":
        _schema, batches = backend.execute_stream(state, statement)
        rows = [row for batch in batches for row in batch.to_pylist()]
    elif terminal == "rows":
        result = backend.execute_sync(state, statement)
        rows = [dict(zip(result.column_names, row)) for row in result.iter_rows()]
    else:
        result = await backend.execute(state, statement)
        rows = [dict(zip(result.column_names, row)) for row in result.rows]
    assert [(int(r["id"]), r["region"], float(r["amount"])) for r in rows] == [(2, "east", 200.0)]


@pytest.mark.asyncio
async def test_bigquery_types_a_null_and_an_empty_list_by_the_statement(runtime):
    """REQ-913: a null or an empty list says no type of its own, and is sent with the type its
    column gives it in the statement, beside values that do say theirs. One the statement gives
    no type is refused, its parameter named."""
    from google.api_core.exceptions import BadRequest

    await runtime.land_table(
        schema=_DS,
        table="typed",
        columns=[("id", "bigint"), ("region", "text"), ("placed", "date")],
        rows=[
            {"id": 1, "region": "west", "placed": "2026-01-01"},
            {"id": 2, "region": None, "placed": "2026-01-02"},
            {"id": 3, "region": "east", "placed": None},
        ],
    )

    def ids(where: str, params: dict) -> list[int]:
        sql = f"SELECT id FROM `{_PROJ}`.`{_DS}`.`typed` WHERE {where} ORDER BY id"
        return runtime.run_arrow(sql, params).column("id").to_pylist()

    assert ids("region IS NOT DISTINCT FROM @p1", {"p1": None}) == [2]
    assert ids("placed IS NOT DISTINCT FROM @p1 AND id > @p2", {"p1": None, "p2": 1}) == [3]
    assert ids("region = @p1", {"p1": None}) == []
    assert ids("region IN UNNEST(@p1)", {"p1": []}) == []
    assert ids("id NOT IN UNNEST(@p1) AND id < @p2", {"p1": [], "p2": 3}) == [1, 2]
    with pytest.raises(BadRequest, match="parameter p1"):
        runtime.run_arrow("SELECT x FROM UNNEST(@p1) AS x", {"p1": []})
    # A null list is sent as one, which UNNEST reads as an empty one.
    assert ids("region IN UNNEST(@p1)", {"p1": None}) == []
    assert ids("CAST(@p1 AS ARRAY<STRING>) IS NULL", {"p1": None}) == [1, 2, 3]
    # BigQuery reads an empty list sent to it as a null one (bigquery_lists.without_values tells
    # the two apart before it is sent).
    assert ids("CAST(@p1 AS ARRAY<STRING>) IS NULL", {"p1": []}) == [1, 2, 3]
    assert ids("id IN UNNEST(@p1)", {"p1": [None, 3]}) == [3]
    with pytest.raises(BadRequest, match="parameter p1"):
        ids("region = @p1", {"p1": []})


#: A bound list, what it holds, and PostgreSQL's answer over ``_listed``'s rows (1 west, 2 a null,
#: 3 east): the ids ``= ANY`` keeps, the ids ``<> ALL`` keeps, and what each says of every row.
_LISTS = [
    pytest.param(["west", "north"], [1], [3], [True, None, False], id="a list"),
    pytest.param([], [], [1, 2, 3], [False, False, False], id="an empty list"),
    pytest.param(["west", None], [1], [], [True, None, None], id="a list holding a null"),
    pytest.param([None, "west"], [1], [], [True, None, None], id="a list whose first is null"),
]


async def _listed(runtime):
    """The engine's and the source driver's own read of a PostgreSQL statement over one landed
    table (``{t}``), each as a function of the statement and its values, answering rows."""
    from provisa.executor.drivers.bigquery import BigQueryDriver
    from provisa.federation.engine import build_bigquery_engine
    from provisa.transpiler.bind_style import BIGQUERY
    from provisa.transpiler.transpile import transpile_bound

    await runtime.land_table(
        schema=_DS,
        table="listed",
        columns=[("id", "bigint"), ("region", "text"), ("placed", "date")],
        rows=[
            {"id": 1, "region": "west", "placed": "2026-01-01"},
            {"id": 2, "region": None, "placed": "2026-01-02"},
            {"id": 3, "region": "east", "placed": None},
        ],
    )
    backend = build_bigquery_engine().backend
    backend._runtime = runtime
    driver = BigQueryDriver()
    await driver.connect("", 0, _PROJ, "", "")

    def said(sql: str) -> str:
        return sql.format(t=f'"{_PROJ}"."{_DS}"."listed"')

    async def engine(sql: str, values: list) -> list[tuple]:
        tree = backend.lower_physical(backend.statement(said(sql)), generated=False)
        table = backend.execute_arrow(
            SimpleNamespace(config=None), backend.bound_physical(tree, values)
        )
        return [tuple(row.values()) for row in table.to_pylist()]

    def bound(sql: str, values: list):
        return transpile_bound(said(sql), "bigquery", BIGQUERY, values, generated=False)

    async def source(sql: str, values: list) -> list[tuple]:
        return [tuple(row) for row in (await driver.execute(bound(sql, values))).rows]

    async def streamed(sql: str, values: list) -> list[tuple]:
        stream = await driver.open_stream(bound(sql, values))
        try:
            return [tuple(row) for row in await stream.fetch(100)]
        finally:
            await stream.close()

    return driver, {"engine": engine, "source": source, "source stream": streamed}


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["engine", "source", "source stream"])
@pytest.mark.parametrize(("values", "any_ids", "all_ids", "said_any"), _LISTS)
async def test_bigquery_reads_a_bound_list_as_postgresql_does(
    runtime, reader, values, any_ids, all_ids, said_any
):
    """REQ-913: ``= ANY($1)`` and ``<> ALL($1)`` with a bound list keep the rows PostgreSQL keeps,
    and say of each row what it says, read by the engine and by the source's own driver."""
    driver, readers = await _listed(runtime)
    read = readers[reader]
    try:
        for listed in ("$1", "$1::text[]"):
            kept = await read(
                f"SELECT id FROM {{t}} WHERE region = ANY({listed}) ORDER BY id", [values]
            )
            assert [row[0] for row in kept] == any_ids, listed
            left = await read(
                f"SELECT id FROM {{t}} WHERE region <> ALL({listed}) ORDER BY id", [values]
            )
            assert [row[0] for row in left] == all_ids, listed
        rows = await read(
            "SELECT id, region = ANY($1) AS a, region <> ALL($1) AS b, "
            "region <> ALL($1) IS NULL AS n FROM {t} ORDER BY id",
            [values],
        )
        said_all = [None if a is None else not a for a in said_any]
        assert [row[1] for row in rows] == said_any
        assert [row[2] for row in rows] == said_all
        assert [row[3] for row in rows] == [a is None for a in said_all]
    finally:
        await driver.close()


#: The rows the quantified comparisons are asked of, in BigQuery and in PostgreSQL alike: ``t``
#: compared with lists and with the rows of ``p``, each holding nulls.
_COMPARED = {
    "t": (
        [("id", "bigint"), ("region", "text"), ("n", "bigint"), ("placed", "date")],
        [
            (1, "west", 1, date(2026, 1, 1)),
            (2, None, None, None),
            (3, "east", 3, date(2026, 1, 3)),
            (4, "north", 5, date(2026, 1, 5)),
        ],
    ),
    "p": (
        [("k", "bigint"), ("n", "bigint"), ("region", "text")],
        [(1, 0, "west"), (1, 1, "a"), (2, 2, None), (3, None, "east"), (3, 3, "east"), (9, 5, "z")],
    ),
}
_EVERY_COMPARISON = [
    f"{{x}} {op} {quantifier}({{held}})"
    for quantifier in ("ANY", "ALL")
    for op in ("=", "<>", ">", ">=", "<", "<=")
]


def _over(held: str, x: str = "n") -> list[str]:
    """Every comparison of ``x`` with ANY and ALL of ``held``."""
    return [said.format(x=x, held=held) for said in _EVERY_COMPARISON]


#: What each is compared with, the predicates, and the values bound.
_QUANTIFIED = [
    pytest.param(_over("SELECT n FROM {p}"), [], id="rows holding a null"),
    pytest.param(_over("SELECT n FROM {p} WHERE n IS NOT NULL"), [], id="rows"),
    pytest.param(_over("SELECT n FROM {p} WHERE n = 3 OR n = 3"), [], id="one row"),
    pytest.param(_over("SELECT n FROM {p} WHERE k = 77"), [], id="no rows"),
    pytest.param(_over("SELECT u.n FROM {p} AS u WHERE u.k = t.id"), [], id="rows of the row"),
    pytest.param(_over("SELECT region FROM {p}", "region"), [], id="rows of text"),
    pytest.param(_over("VALUES (1), (NULL), (3)"), [], id="values"),
    pytest.param(_over("ARRAY[1, 3]::bigint[]"), [], id="a written list"),
    pytest.param(_over("ARRAY[3, NULL]::bigint[]"), [], id="a written list holding a null"),
    pytest.param(_over("ARRAY[]::bigint[]"), [], id="a written empty list"),
    pytest.param(_over("NULL::bigint[]"), [], id="a written null list"),
    pytest.param(
        _over("CASE WHEN id = 1 THEN NULL ELSE ARRAY[3, 4]::bigint[] END"),
        [],
        id="a computed list null on one row",
    ),
    pytest.param(_over("$1"), [[1, 3]], id="a bound list"),
    pytest.param(_over("$1"), [[3, None]], id="a bound list holding a null"),
    pytest.param(_over("$1"), [[None, 3]], id="a bound list whose first is null"),
    pytest.param(_over("$1"), [[None]], id="a bound list of a null"),
    pytest.param(_over("$1"), [[]], id="a bound empty list"),
    pytest.param(_over("$1::bigint[]"), [[]], id="a bound empty list cast"),
    pytest.param(_over("$1"), [None], id="a bound null list"),
    pytest.param(_over("$1::text[]", "region"), [None], id="a bound null list cast"),
    pytest.param(
        ["$1::text[] IS NULL OR region > ANY($1::text[])"],
        [None],
        id="a null list asked after",
    ),
    pytest.param(
        ["n > ANY($1::bigint[]) AND region = $2", "n < ALL($1::bigint[]) OR region = $2"],
        [[1, 3], None],
        id="a bound list cast beside a null",
    ),
    pytest.param(_over("$1::text[]", "region"), [["west", "north"]], id="a bound list cast"),
    pytest.param(_over("'{west,north}'", "region"), [], id="text of a list"),
    pytest.param(_over("'{west,north}'::text[]", "region"), [], id="text of a list cast"),
    pytest.param(_over("'{west,NULL}'", "region"), [], id="text of a list holding a null"),
    pytest.param(_over("'{west,NULL}'::text[]", "region"), [], id="text of one with a null cast"),
    pytest.param(_over('\'{"a,b","NULL"}\'', "region"), [], id="text of a quoted list"),
    pytest.param(_over("'{}'", "region"), [], id="text of an empty list"),
    pytest.param(_over("'{}'::text[]", "region"), [], id="text of an empty list cast"),
    pytest.param(
        _over("$1", "(SELECT max(u.n) FROM {p} AS u WHERE u.k < 3)"),
        [[0, 1]],
        id="a query compared with a bound list",
    ),
    pytest.param(_over("'{1,3}'::bigint[]"), [], id="text of numbers cast"),
    pytest.param(_over("'{1,3}'", "n::bigint"), [], id="text of numbers beside a cast"),
    pytest.param(_over("'{2026-01-01,2026-01-03}'", "placed"), [], id="text of dates"),
    pytest.param(_over("'{2026-01-01,NULL}'::date[]", "placed"), [], id="text of dates cast"),
]


def _named(statement: str, named: str) -> str:
    """``statement`` with each table of ``_COMPARED`` under its name in the database asked."""
    for table in _COMPARED:
        statement = statement.replace(f"{{{table}}}", named.format(table))
    return statement


async def _in_postgresql(statements: list[str], values: list) -> list[list[tuple]]:
    """What a real PostgreSQL, the suite's own, answers each statement over ``_COMPARED``."""
    import asyncpg

    from tests.integration.conftest import _pgw_connect, _pgw_params

    conn = await _pgw_connect(asyncpg, _pgw_params())
    try:
        for table, (columns, rows) in _COMPARED.items():
            # BigQuery orders text by its bytes.
            said = ", ".join(
                f'{name} {kind} COLLATE "C"' if kind == "text" else f"{name} {kind}"
                for name, kind in columns
            )
            await conn.execute(f"CREATE TEMP TABLE quantified_{table} ({said})")
            await conn.copy_records_to_table(f"quantified_{table}", records=rows)
        return [
            [tuple(row) for row in await conn.fetch(_named(s, "quantified_{}"), *values)]
            for s in statements
        ]
    finally:
        await conn.close()


async def _in_bigquery(runtime, reader: str, statements: list[str], values: list) -> list:
    """What BigQuery answers each statement over ``_COMPARED``, run as the engine runs it or as
    the source's own driver does; a refusal is its message."""
    from provisa.executor.drivers.bigquery import BigQueryDriver
    from provisa.federation.engine import build_bigquery_engine
    from provisa.transpiler.bind_style import BIGQUERY
    from provisa.transpiler.transpile import transpile_bound

    backend = build_bigquery_engine().backend
    backend._runtime = runtime
    driver = BigQueryDriver()
    await driver.connect("", 0, _PROJ, "", "")

    async def run(statement: str) -> list[tuple] | str:
        said = _named(statement, f'"{_PROJ}"."{_DS}"."quantified_{{}}"')
        try:
            if reader == "source":
                bound = transpile_bound(said, "bigquery", BIGQUERY, values, generated=False)
                return [tuple(row) for row in (await driver.execute(bound)).rows]
            tree = backend.lower_physical(backend.statement(said), generated=False)
            bound = backend.bound_physical(tree, values)
            table = await asyncio.to_thread(
                backend.execute_arrow, SimpleNamespace(config=None), bound
            )
            return [tuple(row.values()) for row in table.to_pylist()]
        except Exception as refused:  # noqa: BLE001 -- shown beside the answer it was to give
            return f"{type(refused).__name__}: {str(refused).split('Location:')[0]}"

    try:
        return list(await asyncio.gather(*map(run, statements)))
    finally:
        await driver.close()


@pytest.fixture(scope="module")
def compared(runtime):
    """The runtime, ``_COMPARED``'s tables landed in it."""
    asyncio.run(_land_compared(runtime))
    return runtime


async def _land_compared(runtime) -> None:
    for table, (columns, rows) in _COMPARED.items():
        names = [name for name, _ in columns]
        await runtime.land_table(
            schema=_DS,
            table=f"quantified_{table}",
            columns=columns,
            rows=[dict(zip(names, row)) for row in rows],
        )


async def _answers_alike(runtime, reader: str, statements: list[str], values: list) -> None:
    expected = await _in_postgresql(statements, values)
    answered = await _in_bigquery(runtime, reader, statements, values)
    wrong = [
        f"{said}\n  PostgreSQL: {told}\n  BigQuery:   {got}"
        for said, told, got in zip(statements, expected, answered)
        if told != got
    ]
    assert not wrong, "\n".join(wrong)


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["engine", "source"])
@pytest.mark.parametrize(("predicates", "values"), _QUANTIFIED)
async def test_bigquery_answers_a_quantified_comparison_as_postgresql_does(
    compared, predicates, values, reader
):
    """REQ-913: each comparison with ANY and ALL of a list or of a query's rows says of every row,
    and keeps as a filter and as its negation, what PostgreSQL does of the same rows."""
    said = ", ".join(f"{p} AS a{i}" for i, p in enumerate(predicates))
    statements = [f"SELECT id, {said} FROM {{t}} AS t ORDER BY id"]
    if reader == "engine":
        for predicate in predicates:
            statements.append(f"SELECT id FROM {{t}} AS t WHERE {predicate} ORDER BY id")
            statements.append(f"SELECT id FROM {{t}} AS t WHERE NOT ({predicate}) ORDER BY id")
    await _answers_alike(compared, reader, statements, values)


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["engine", "source"])
async def test_bigquery_compares_an_aggregate_with_a_list_as_postgresql_does(compared, reader):
    """REQ-913: an aggregate is compared with the elements of a written list, and is a member of a
    bound one, as PostgreSQL says."""
    statements = [
        "SELECT k, max(n) > ANY(ARRAY[2, 3]) AS a, max(n) <= ALL(ARRAY[2, NULL]::bigint[]) AS b, "
        "max(n) = ANY($1) AS c FROM {p} AS p GROUP BY k ORDER BY k",
        "SELECT k FROM {p} AS p GROUP BY k HAVING max(n) >= ALL(ARRAY[1, 3]) ORDER BY k",
    ]
    await _answers_alike(compared, reader, statements[:1], [[1, 5]])
    await _answers_alike(compared, reader, statements[1:], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["source", "source stream"])
async def test_the_bigquery_source_driver_sends_a_null_typed_by_the_statement(runtime, reader):
    """REQ-913: the direct driver sends a null with the type its column gives it, as the engine
    does, beside a value that says its own."""
    driver, readers = await _listed(runtime)
    read = readers[reader]
    try:
        sql = "SELECT id FROM {t} WHERE placed IS NOT DISTINCT FROM $1 AND id > $2"
        assert await read(sql, [None, 1]) == [(3,)]
        assert await read("SELECT id FROM {t} WHERE region = $1", [None]) == []
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_a_bulk_load_of_the_bigquery_source_is_whole_or_not_at_all(runtime):  # REQ-586
    from provisa.executor.pool import SourcePool

    await runtime.land_table(
        schema=_DS,
        table="bulk",
        columns=[("id", "text"), ("region", "text")],
        rows=[{"id": "1", "region": "west"}],
    )
    pool = SourcePool()
    await pool.add("bq", "bigquery", "", 0, _PROJ, "", "")
    rows = [[str(n), f"r{n}"] for n in range(1500)]
    try:
        # A date where the column is text: BigQuery refuses the statement that holds it.
        refused = [[date(2026, 1, 1), "x"]] * 1000
        with pytest.raises(Exception) as failed:
            await pool.load("bq", _DS, "bulk", ["id", "region"], [*rows[:1000], *refused])
        assert "may remain" not in str(failed.value)
        counted = pool.bound("bq", f'SELECT COUNT(*) AS n FROM "{_DS}"."bulk"', ())
        assert [tuple(r) for r in (await pool.execute("bq", counted)).rows] == [(1,)]
        await pool.load("bq", _DS, "bulk", ["id", "region"], rows)
        assert [tuple(r) for r in (await pool.execute("bq", counted)).rows] == [(1501,)]
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_bigquery_gcs_external_link_is_zero_copy(runtime):
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    from google.cloud import storage
    from provisa.core.models import SourceType

    bucket = os.environ.get("BIGQUERY_TEST_GCS_BUCKET")
    if not bucket:
        pytest.skip("BIGQUERY_TEST_GCS_BUCKET not set")
    buf = io.BytesIO()
    pq.write_table(
        pa.table(
            {"id": [1, 2, 3], "region": ["west", "east", "west"], "amount": [10.0, 20.0, 30.0]}
        ),
        buf,
    )
    gcs = storage.Client(project=_PROJ).bucket(bucket)
    uri = f"gs://{bucket}/{_GCS_PREFIX}orders.parquet"
    ext_ds = _EXT_DS
    try:
        gcs.blob(f"{_GCS_PREFIX}orders.parquet").upload_from_string(buf.getvalue())
        src = SimpleNamespace(
            id="bq-ext",
            type=SourceType.parquet,
            schema_name=ext_ds,
            table_name="orders",
            path=uri,
            federation_hints={},
        )
        runtime.attach_source(src)  # creates a BigQuery EXTERNAL TABLE over the GCS parquet
        table = runtime.run_arrow(
            f"SELECT id, region, amount FROM `{_PROJ}`.`{ext_ds}`.`orders` ORDER BY id"
        )
        assert table.num_rows == 3
        rows = list(
            runtime.connection.query(
                f"SELECT table_type FROM `{_PROJ}`.`{ext_ds}`.INFORMATION_SCHEMA.TABLES WHERE table_name='orders'"
            ).result()
        )
        assert rows and rows[0][0] == "EXTERNAL"  # a link, not a copy
    finally:
        # The external table goes with the run's dataset in the fixture; the run's objects here.
        run_every([(f"delete gs://{bucket}/{_GCS_PREFIX}", lambda: _remove_prefix(gcs))])


def _remove_prefix(gcs) -> None:
    for blob in gcs.list_blobs(prefix=_GCS_PREFIX):
        blob.delete()
    none_remain(
        f"GCS objects under {_GCS_PREFIX}", [b.name for b in gcs.list_blobs(prefix=_GCS_PREFIX)]
    )


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_whether_a_table_is_landed_is_read_from_the_regions_listing(runtime):
    """REQ-318: absent is False -- a dataset that does not exist as well as a table -- landed is
    True, and a listing that cannot be read raises. The fixture drops the dataset after."""
    await runtime.land_table(
        schema=_DS, table="lte_landed", columns=[("id", "bigint")], rows=[{"id": 1}]
    )
    assert await runtime.landed_table_exists(schema=_DS, table="lte_landed") is True
    assert await runtime.landed_table_exists(schema=_DS, table="lte_never") is False
    assert await runtime.landed_table_exists(schema="provisa_no_such_ds", table="x") is False
    # A project the credentials cannot read: its listing is refused, never read as empty.
    broken = BigQueryFederationRuntime(url="bigquery://provisa-no-such-project-0?location=US")
    try:
        with pytest.raises(Exception):  # noqa: B017 -- the client's own error, whatever its class
            await broken.landed_table_exists(schema=_DS, table="lte_landed")
    finally:
        broken.close()
