# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c8e27-9a3d-4b6e-8c05-d27a6b91e3f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131 (amended 2026-12-13, VIEWS THAT KEEP THEIR HISTORY): a bitemporal view is read from
its kept history, whose rows were written before any reader's rules on the view's inputs applied.
A role a rule on any input narrows, at any depth, reads it as a stored transform view is read: the
history is filtered by that rule where the rule's columns are in it, and the read is refused by
name where they are not; an output computed from a masked input is masked. This holds for the
current rows and for a read as of an earlier time. A role nothing narrows reads the history as
before. A region the view names changes none of this for a reader in that region.

(Amended 2026-12-24, A HISTORY GROUPED BY WHAT A RULE READS): a history that groups one registered
table read directly is filtered by a row rule whose every column is a group key the view outputs
unchanged; any other row rule on it is refused by name.

Rows from DuckDB, through the one pipeline: each view's history is a log of two recordings, so a
current read and a read as of the first recording answer different rows.

A narrowed reader is answered only from what the view's definition of now recorded: a time before its
first build is refused, naming the view and the time it can be read from."""

# Requirements: REQ-2131, REQ-1163, REQ-1921, REQ-2107

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.federation.connector import Capability
from provisa.mv.bitemporal import BitemporalSpec, parse_as_of
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from provisa.mv.coordination import log_since as _log_since
from tests.helpers import RendersTrees, build_through_a_stand_in_pipeline
from tests.region_launch import kept_launch

pytestmark = pytest.mark.unit

HIST, PEOPLE, CUSTOMER, TOP, REGIONAL, TOTALS, HOMED = 2, 4, 1, 5, 6, 7, 8
_READERS = ("analyst", "ruled", "region_ruled", "masked", "hidden")

#: A bitemporal view straight over the input table.
_HIST_SQL = "SELECT id, name AS customer_name FROM sales.people"
#: A plain view over the input table, and a bitemporal view over that view.
_CUSTOMER_SQL = "SELECT id, name AS customer_name FROM sales.people"
_TOP_SQL = "SELECT id, customer_name FROM sales.customer"
#: A bitemporal view that keeps the input's region beside its name.
_REGIONAL_SQL = "SELECT id, name AS customer_name, region FROM sales.people"
#: A bitemporal view of totals, whose rows fold the input's together.
_TOTALS_SQL = "SELECT region, COUNT(*) AS n FROM sales.people GROUP BY region"

#: The two recordings each log holds: the first, then the current one.
FIRST, NOW = "2026-01-01 00:00:00", "2026-02-01 00:00:00"
BETWEEN = parse_as_of("2026-01-15T00:00:00").key()
OLD = [(7, "Ada v1"), (8, "Bo v1")]
CURRENT = [(7, "Ada"), (8, "Bo")]
OLD_TOTALS = [("east", 1), ("west", 1)]
CURRENT_TOTALS = [("east", 2), ("west", 2)]


def _table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
    hidden_name = name == "people"
    return {
        "id": table_id,
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema_name": "sales",
        "table_name": name,
        "computed_columns": [],
        "governance": "pre-approved",
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c in ("id", "n") else "varchar",
                # The role "hidden" is served no name of the people.
                "visible_to": [
                    r for r in _READERS if not (hidden_name and c == "name" and r == "hidden")
                ],
            }
            for c in columns
        ],
        **more,
    }


class _Engine(RendersTrees):
    """DuckDB, holding the input table and each bitemporal view's log of two recordings."""

    dialect = "duckdb"

    def __init__(self) -> None:
        import duckdb

        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS pg")
        for schema in ("public", "mv"):
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS pg.{schema}")
        self.con.execute("CREATE TABLE pg.public.people (id INT, name VARCHAR, region VARCHAR)")
        self.con.execute(
            "INSERT INTO pg.public.people VALUES (7, 'Ada', 'east'), (8, 'Bo', 'west')"
        )
        for log, extra in (("bt_hist", ""), ("bt_top", ""), ("bt_regional", ", region VARCHAR")):
            self.con.execute(
                f"CREATE TABLE pg.mv.{log} (id INT, customer_name VARCHAR{extra},"
                " sys_recorded_at TIMESTAMP)"
            )
            for at, suffix in ((FIRST, " v1"), (NOW, "")):
                regions = ", 'east'" if extra else "", ", 'west'" if extra else ""
                self.con.execute(
                    f"INSERT INTO pg.mv.{log} VALUES (7, 'Ada{suffix}'{regions[0]}, '{at}'),"
                    f" (8, 'Bo{suffix}'{regions[1]}, '{at}')"
                )
        for log in ("bt_totals", "bt_homed"):
            self.con.execute(
                f"CREATE TABLE pg.mv.{log} (region VARCHAR, n INT, sys_recorded_at TIMESTAMP)"
            )
            for at, n in ((FIRST, 1), (NOW, 2)):
                self.con.execute(
                    f"INSERT INTO pg.mv.{log} VALUES ('east', {n}, '{at}'), ('west', {n}, '{at}')"
                )
        self.engine = SimpleNamespace(catalog_qualified=True, backend=self, name="duckdb")

    def connector_pushdown(self, _source):
        return Capability()

    async def read(self, plan, _state=None):
        from provisa.executor.result import QueryResult

        cur = self.con.execute(plan.physical_sql)
        names = [d[0] for d in cur.description]
        return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)

    def engine_physical(self, tree):
        return tree

    def address_replicas(self, sql):
        return sql

    async def execute_engine(self, statement, *_args, **_kwargs):
        """What a refresh runs."""
        from provisa.executor.result import QueryResult

        cur = self.con.execute(self.ran(statement))
        if cur.description is None:
            return QueryResult(rows=[], column_names=[])
        return QueryResult(rows=cur.fetchall(), column_names=[d[0] for d in cur.description])


class _Model:
    def __init__(self, state: Any, engine: _Engine) -> None:
        self.state, self.engine = state, engine

    async def sql(self, role: str, statement: str, as_of: str | None = None) -> list[tuple]:
        from provisa.pgwire import _pipeline

        plan = await _pipeline._govern_and_route(statement, role, as_of=as_of)
        return sorted((await self.engine.read(plan)).rows)


def _bitemporal(
    view: str,
    log: str,
    definition: str,
    columns: tuple[str, ...],
    key: str = "id",
    region: str | None = None,
) -> tuple:
    """The view's build (its definition, its log) and its read over that log, as app_rebuild
    registers a bitemporal view."""
    from sqlglot import exp

    from provisa.mv.bitemporal import view_read

    schema, name = view.split(".")
    spec = BitemporalSpec(key=(key,), columns=columns)
    mv = MVDefinition(
        id=f"view-{view}",
        source_tables=[],
        target_catalog="pg",
        target_schema="mv",
        target_table=log,
        sql=definition,
        semantic_sql=definition,
        view_schema=schema,
        view_table=name,
        bitemporal=spec,
        region=region,
    )
    mv.status = MVStatus.FRESH
    mv.settled = mv.definition
    table = exp.to_table(f"pg.mv.{log}", dialect="postgres")
    return mv, spec, table, view_read(table, spec).sql(dialect="postgres")


@pytest.fixture
def model(monkeypatch):
    import sqlglot

    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy, process_region
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route, RouteDecision
    from tests.sql_text import lower_to_catalog_physical

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "__derived__": "duckdb"})
    put("source_catalogs", {"pg": "pg"})
    people = _table(
        PEOPLE, "people", ["id", "name", "region"], source_id="pg", schema_name="public"
    )
    tables = [
        people,
        _table(HIST, "hist", ["id", "customer_name"]),
        _table(CUSTOMER, "customer", ["id", "customer_name"]),
        _table(TOP, "top", ["id", "customer_name"]),
        _table(REGIONAL, "regional", ["id", "customer_name", "region"]),
        _table(TOTALS, "totals", ["region", "n"]),
        _table(HOMED, "homed", ["region", "n"], region="us"),
    ]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": ["sales"],
                "own_domain_access": ["sales"],
            }
            for r in _READERS
        ],
        tables=tables,
        relationships=[],
        col_types_converted={
            t["id"]: [
                ColumnMetadata(c["column_name"], data_type=c["data_type"], is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": "sales"}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            # Rules on the INPUT the views read, never on the views themselves.
            {
                "table_id": PEOPLE,
                "domain_id": None,
                "role_id": "ruled",
                "filter_expr": sqlglot.parse_one("id = 7"),
            },
            {
                "table_id": PEOPLE,
                "domain_id": None,
                "role_id": "region_ruled",
                "filter_expr": sqlglot.parse_one("region = 'east'"),
            },
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    put("masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}})
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put("class_tables", {})
    put("class_bodies", {})
    registry = MVRegistry()
    reads: dict = {}
    view_map = {"sales.customer": lower_to_catalog_physical(_CUSTOMER_SQL, state.view_context)}
    for view, log, definition, columns, *more in (
        ("sales.hist", "bt_hist", _HIST_SQL, ("id", "customer_name")),
        ("sales.top", "bt_top", _TOP_SQL, ("id", "customer_name")),
        ("sales.regional", "bt_regional", _REGIONAL_SQL, ("id", "customer_name", "region")),
        ("sales.totals", "bt_totals", _TOTALS_SQL, ("region", "n"), "region"),
        ("sales.homed", "bt_homed", _TOTALS_SQL, ("region", "n"), "region", "us"),
    ):
        mv, spec, table, read = _bitemporal(view, log, definition, columns, *more)
        registry.register(mv)
        mv.status = MVStatus.FRESH
        reads[view] = (table, spec)
        view_map[view] = read
    put("view_sql_map", view_map)
    put("bitemporal_view_reads", reads)
    put("mv_registry", registry)
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    engine = _Engine()
    put("federation_engine", engine)
    decision = RouteDecision(route=Route.ENGINE, source_id=None, dialect="duckdb", reason="t")

    async def _route(exec_tree, *_args, **_kwargs):
        return exec_tree, decision, False, {"pg"}, (), {}

    # Each log here is of its view's definition; what the region's record says of one that is not
    # is read from a control plane (``refreshed``).
    monkeypatch.setattr("provisa.mv.coordination.log_since", AsyncMock(return_value="whole"))
    monkeypatch.setattr(_pipeline, "_optimize_and_route", _route)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with kept_launch():
        process_region.bind_launch(
            {"regions": [{"id": "us", "description": "us", "purposes": ["residency"]}]},
            requested="us",
        )
        yield _Model(state, engine)


when = pytest.mark.parametrize("as_of", [None, BETWEEN], ids=["current", "as of before"])


def _at(as_of: str | None) -> list[tuple]:
    return CURRENT if as_of is None else OLD


@when
async def test_a_role_nothing_narrows_reads_the_history_as_before(model, as_of) -> None:
    for view in ("hist", "top"):
        read = f"SELECT id, customer_name FROM sales.{view}"
        assert await model.sql("analyst", read, as_of) == _at(as_of)


@when
async def test_a_row_rule_on_the_input_filters_the_history(model, as_of) -> None:
    """id is in the history: the reader's rule on the input filters it."""
    read = "SELECT id, customer_name FROM sales.hist"
    assert await model.sql("ruled", read, as_of) == [r for r in _at(as_of) if r[0] == 7]


@when
async def test_a_row_rule_on_a_column_the_history_keeps_filters_it(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.regional"
    assert await model.sql("region_ruled", read, as_of) == [r for r in _at(as_of) if r[0] == 7]


@when
async def test_a_row_rule_on_a_column_the_history_lacks_is_refused_by_name(model, as_of) -> None:
    """region is no column of sales.hist's history: its rows cannot be filtered by the rule."""
    with pytest.raises(PermissionError, match="region"):
        await model.sql("region_ruled", "SELECT id, customer_name FROM sales.hist", as_of)


@when
async def test_a_masked_input_masks_the_history_computed_from_it(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.hist"
    assert await model.sql("masked", read, as_of) == [(7, "XXX"), (8, "XXX")]


@when
async def test_a_hidden_input_column_is_not_read_from_the_history(model, as_of) -> None:
    with pytest.raises(PermissionError, match="name"):
        await model.sql("hidden", "SELECT id, customer_name FROM sales.hist", as_of)


@when
async def test_a_mask_on_the_input_of_a_view_below_masks_the_history(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.top"
    assert await model.sql("masked", read, as_of) == [(7, "XXX"), (8, "XXX")]


@when
async def test_a_row_rule_below_a_view_the_history_reads_is_refused_by_name(model, as_of) -> None:
    """The rule is on the table the plain view below reads: the history above holds rows of
    that view, never the input's own, so the read is refused naming the table."""
    with pytest.raises(PermissionError, match="people"):
        await model.sql("ruled", "SELECT id, customer_name FROM sales.top", as_of)


_READS = {
    "hist": "SELECT id, customer_name FROM sales.hist",
    "regional": "SELECT id, customer_name, region FROM sales.regional",
    "top": "SELECT id, customer_name FROM sales.top",
    "homed": "SELECT region, n FROM sales.homed",
    "totals": "SELECT region, n FROM sales.totals",
}
_REFUSED = None
#: What each reader is answered of each view: its rows' ids or regions, and whether its names are
#: masked. ``analyst`` reads every row in clear.
_ANSWERS: dict[tuple[str, str], tuple[tuple, bool] | None] = {
    ("hist", "analyst"): ((7, 8), False),
    ("hist", "ruled"): ((7,), False),
    ("hist", "region_ruled"): _REFUSED,
    ("hist", "masked"): ((7, 8), True),
    ("hist", "hidden"): _REFUSED,
    ("regional", "analyst"): ((7, 8), False),
    ("regional", "ruled"): ((7,), False),
    ("regional", "region_ruled"): ((7,), False),
    ("regional", "masked"): ((7, 8), True),
    ("regional", "hidden"): _REFUSED,
    ("top", "analyst"): ((7, 8), False),
    ("top", "ruled"): _REFUSED,
    ("top", "region_ruled"): _REFUSED,
    ("top", "masked"): ((7, 8), True),
    ("top", "hidden"): _REFUSED,
    **{
        (view, role): answer
        for view in ("homed", "totals")
        for role, answer in {
            "analyst": (("east", "west"), False),
            "ruled": _REFUSED,
            "region_ruled": (("east",), False),
            "masked": (("east", "west"), False),
            "hidden": (("east", "west"), False),
        }.items()
    },
}


def _expected(view: str, keys: tuple, masked: bool, as_of: str | None) -> list[tuple]:
    if view in ("homed", "totals"):
        rows = CURRENT_TOTALS if as_of is None else OLD_TOTALS
    else:
        rows = [(i, "XXX" if masked else name) for i, name in _at(as_of)]
        if view == "regional":
            rows = [(*row, region) for row, region in zip(rows, ("east", "west"))]
    return [row for row in rows if row[0] in keys]


@when
@pytest.mark.parametrize("region", [None, "us"], ids=["no region", "its own region"])
@pytest.mark.parametrize(("view", "role"), list(_ANSWERS))
async def test_a_region_a_view_names_changes_no_answer_in_it(
    model, view, role, region, as_of
) -> None:
    """The process runs in ``us``: a view naming it is answered as one naming none."""
    from provisa.mv.view_read import build_of

    build = build_of(f"sales.{view}", model.state)
    assert build is not None
    build.region = region
    answer = _ANSWERS[view, role]
    if answer is None:
        with pytest.raises(PermissionError, match="V003"):
            await model.sql(role, _READS[view], as_of)
    else:
        assert await model.sql(role, _READS[view], as_of) == _expected(view, *answer, as_of)


@pytest.fixture
def hidden_below(monkeypatch):
    """The role "hidden" is served no customer_name of the plain view sales.customer, and is
    served the name it is computed from."""
    made = _table

    def table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
        row = made(table_id, name, columns, **more)
        for column in row["columns"]:
            hidden = name == "customer" and column["column_name"] == "customer_name"
            column["visible_to"] = [r for r in _READERS if not (hidden and r == "hidden")]
        return row

    monkeypatch.setitem(globals(), "_table", table)


@when
async def test_a_column_a_view_below_hides_is_refused_in_the_views_region(
    hidden_below, model, as_of
) -> None:
    from provisa.mv.view_read import build_of

    build = build_of("sales.top", model.state)
    assert build is not None
    build.region = "us"
    with pytest.raises(PermissionError, match="customer_name"):
        await model.sql("hidden", _READS["top"], as_of)


@when
async def test_a_row_rule_on_no_group_key_is_refused_by_name(model, as_of) -> None:
    with pytest.raises(PermissionError, match="people.*totals"):
        await model.sql("ruled", _READS["totals"], as_of)


def _define(model: _Model, view: str, sql: str) -> None:
    from provisa.mv.view_read import build_of

    build = build_of(f"sales.{view}", model.state)
    assert build is not None
    build.sql = build.semantic_sql = sql
    build.settled = build.definition


_TOTALS = "SELECT region, COUNT(*) AS n FROM sales.people"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p.region, COUNT(*) AS n FROM sales.people p GROUP BY p.region",
        f"{_TOTALS} WHERE id > 0 GROUP BY region",
        "SELECT region, SUM(CASE WHEN name = 'Ada' THEN id ELSE 0 END) AS n FROM sales.people"
        " GROUP BY region",
    ],
)
async def test_a_history_grouped_by_the_rules_column_is_filtered(model, sql) -> None:
    _define(model, "totals", sql)
    assert await model.sql("region_ruled", _READS["totals"]) == [("east", 2)]


@pytest.mark.parametrize(
    "sql",
    [
        f"{_TOTALS} GROUP BY region HAVING COUNT(*) > 1",
        "SELECT DISTINCT region, COUNT(*) AS n FROM sales.people GROUP BY region",
        f"{_TOTALS} GROUP BY region LIMIT 5",
        f"{_TOTALS} GROUP BY region OFFSET 1",
        "SELECT region, SUM(COUNT(*)) OVER () AS n FROM sales.people GROUP BY region",
        f"{_TOTALS} GROUP BY ROLLUP (region)",
        f"{_TOTALS} GROUP BY GROUPING SETS ((region), ())",
        f"{_TOTALS} GROUP BY 1",
        f"{_TOTALS} GROUP BY upper(region), region",
        "SELECT upper(region) AS region, COUNT(*) AS n FROM sales.people GROUP BY region",
        "SELECT MAX(region) AS region, COUNT(*) AS n FROM sales.people GROUP BY name",
        "SELECT name AS region, COUNT(*) AS n FROM sales.people GROUP BY name, region",
        "SELECT region, (SELECT COUNT(*) FROM sales.people) AS n FROM sales.people GROUP BY region",
        f"{_TOTALS} WHERE id IN (SELECT id FROM sales.people) GROUP BY region",
        "SELECT d.region, COUNT(*) AS n FROM (SELECT region FROM sales.people) d GROUP BY d.region",
        "WITH d AS (SELECT region FROM sales.people) SELECT region, COUNT(*) AS n FROM d"
        " GROUP BY region",
        "SELECT p.region, COUNT(*) AS n FROM sales.people AS p(id, region, name) GROUP BY p.region",
        f"{_TOTALS} TABLESAMPLE SYSTEM (10) GROUP BY region",
        # A key no output shows splits a group's rows.
        "SELECT region, COUNT(DISTINCT name) AS n FROM sales.people GROUP BY region, name",
        # A call that may read any table.
        "SELECT region, total_people() AS n FROM sales.people GROUP BY region",
        "SELECT region, ops.total_people() AS n FROM sales.people GROUP BY region",
        "SELECT region, total_people(region) AS n FROM sales.people GROUP BY region",
        "SELECT region, CAST('people' AS regclass) AS n FROM sales.people GROUP BY region",
        "SELECT region, COUNT(people) AS n FROM sales.people GROUP BY region",
    ],
)
async def test_a_history_of_any_other_shape_is_refused_under_the_rule(model, sql) -> None:
    _define(model, "totals", sql)
    with pytest.raises(PermissionError, match="people.*cannot filter view 'totals'"):
        await model.sql("region_ruled", _READS["totals"])


@pytest.mark.parametrize(
    "rule",
    [
        "region = 'east' AND id = 7",
        "region = name",
        "EXISTS (SELECT 1 FROM sales.people AS g WHERE g.id = n)",
        "region IN (SELECT g.region FROM sales.people AS g)",
    ],
)
async def test_a_rule_reading_more_than_the_group_keys_is_refused(model, rule) -> None:
    from sqlglot import parse_one

    model.state.rls_contexts["region_ruled"].rules[PEOPLE] = parse_one(rule, read="postgres")
    with pytest.raises(PermissionError, match="people.*totals"):
        await model.sql("region_ruled", _READS["totals"])


_DEMO_KEY = ("business_date", "branch", "product", "currency")


def _demo_read(
    rule: str, *, key: tuple[str, ...] | None = _DEMO_KEY, joined: str = "", **typed: str
) -> tuple[list[tuple], list[tuple], int]:
    """The banking demo's totals as a role under ``rule`` on its postings reads them, the totals of
    the postings the rule keeps, and how many totals there are."""
    import duckdb
    import yaml
    from sqlglot import exp, parse_one

    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.transform_view_rules import reader_rows

    demo = Path(__file__).resolve().parents[2] / "demo" / "named" / "banking" / "config.yaml"
    [view] = [v for v in yaml.safe_load(demo.read_text())["views"] if v["id"] == "eod_totals"]
    view["sql"] = view["sql"].replace("GROUP BY", f"{joined} GROUP BY")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA banking")
    con.execute(
        "CREATE TABLE banking.transactions AS SELECT DATE '2026-10-01' + (i % 3)::INT AS"
        " business_date, ['London', 'Leeds'][1 + i % 2] AS branch,"
        " ['staff', 'current', 'corporate'][1 + (i // 6) % 3] AS product, 'GBP' AS currency,"
        " (i * 7 % 23 - 11)::DECIMAL(10, 2) AS amount, i AS transaction_id FROM range(200) x(i)"
    )
    con.execute(f"CREATE TABLE banking.view_eod_totals AS {view['sql']}")
    types = {"business_date": "date", "amount": "numeric(14,2)", "transaction_id": "integer"}
    columns = [*_DEMO_KEY, "amount", "transaction_id"]
    postings = _table(1, "transactions", columns, source_id="ledger-db")
    for column in postings["columns"]:
        name = column["column_name"]
        column["data_type"] = types.get(name, "varchar")
        column["listed_type"] = typed.get(name)
    gov = GovernanceContext(
        rls_rules={1: parse_one(rule, read="postgres")},
        table_map={"banking.transactions": 1, "banking.view_eod_totals": 2},
        all_columns={
            1: [(c["column_name"], c["data_type"]) for c in postings["columns"]],
            2: [(c["name"], c["data_type"]) for c in view["columns"]],
        },
        role_id="ops_analyst",
    )
    state = SimpleNamespace(
        entity_held_whole=(),
        entity_held_inputs=(),
        relationships=[],
        column_transforms={},
        roles={"ops_analyst": {"id": "ops_analyst"}},
        source_types={"ledger-db": "postgresql"},
        role_build_inputs={"rls_rules": [], "tables": [postings]},
    )
    reference = exp.to_table("banking.view_eod_totals")
    read = reader_rows(
        "view_eod_totals",
        2,
        reference,
        view["sql"],
        gov,
        state,
        {},
        {},
        None,
        history=key is not None,
        key=key or (),
    )
    names = ", ".join(c["name"] for c in view["columns"])
    kept = f"(SELECT * FROM banking.transactions WHERE {rule})"
    of_kept = view["sql"].replace('"banking"."transactions"', kept)
    assert of_kept != view["sql"]
    [(count,)] = con.execute("SELECT count(*) FROM banking.view_eod_totals").fetchall()
    return (
        sorted(con.execute(read.sql(dialect="duckdb")).fetchall()),
        sorted(con.execute(f"SELECT {names} FROM ({of_kept})").fetchall()),
        count,
    )


def test_the_demos_totals_are_those_of_the_postings_operations_may_read() -> None:
    import yaml

    demo = Path(__file__).resolve().parents[2] / "demo" / "named" / "banking" / "config.yaml"
    [rule] = [
        r
        for r in yaml.safe_load(demo.read_text())["rls_rules"]
        if (r["role_id"], r["table_id"]) == ("ops_analyst", "transactions")
    ]
    read, of_kept, count = _demo_read(rule["filter"])
    assert read == of_kept
    assert 0 < len(read) < count


def test_the_demos_totals_are_refused_under_a_rule_on_no_key() -> None:
    with pytest.raises(PermissionError, match="transactions.*view_eod_totals"):
        _demo_read("transaction_id > 100")


def test_totals_over_a_join_are_refused_under_the_rule() -> None:
    join = 'JOIN "banking"."transactions" AS o ON o.transaction_id = t.transaction_id'
    with pytest.raises(PermissionError, match="transactions.*view_eod_totals"):
        _demo_read("product <> 'staff'", joined=join)


@pytest.mark.parametrize("key", [_DEMO_KEY[:3], ("group_key",), (*_DEMO_KEY, "postings")])
def test_totals_keyed_on_other_columns_than_their_groups_are_refused(key) -> None:
    """A history keyed on fewer holds another group's row as the next version of this one's."""
    with pytest.raises(PermissionError, match="transactions.*view_eod_totals.*keyed"):
        _demo_read("product <> 'staff'", key=key)


def test_a_group_key_its_source_gives_as_another_type_is_refused() -> None:
    """The model may call a column text its source compares otherwise."""
    with pytest.raises(PermissionError, match="view_eod_totals.*product"):
        _demo_read("product <> 'staff'", product="citext")


def test_grouped_rows_that_are_no_history_are_refused_as_before() -> None:
    with pytest.raises(PermissionError, match="transactions.*view_eod_totals"):
        _demo_read("product <> 'staff'", key=None)


async def test_each_reference_read_at_its_own_time_is_filtered(model) -> None:
    """REQ-1163: two references at two times, each under the reader's rule."""
    read = (
        "SELECT a.id, a.customer_name FROM sales.hist(as_of => '2026-01-15T00:00:00') a"
        " UNION ALL SELECT id, customer_name FROM sales.hist"
    )
    assert await model.sql("ruled", read) == [(7, "Ada"), (7, "Ada v1")]
    assert await model.sql("analyst", read) == sorted([*OLD, *CURRENT])


# --- a group's key is one value -------------------------------------------------------------------


def _typed(model: _Model, column: str, **types: str) -> None:
    [people] = [t for t in model.state.role_build_inputs["tables"] if t["id"] == PEOPLE]
    [held] = [c for c in people["columns"] if c["column_name"] == column]
    held.update(types)


@pytest.mark.parametrize(
    "types",
    [
        {"data_type": "interval"},
        {"data_type": "double"},
        {"data_type": "real"},
        {"data_type": "numeric(10,2)"},
        {"data_type": "char(4)"},
        {"data_type": "varchar", "listed_type": "citext"},
        {"data_type": "varchar", "native_type": "interval"},
        {"data_type": "varchar", "listed_type": "USER-DEFINED"},
    ],
    ids=str,
)
async def test_a_key_whose_equal_values_differ_is_refused_under_the_rule(model, types) -> None:
    """'1 month' and '30 days' are one group, of which the rule sees one."""
    _typed(model, "region", **types)
    with pytest.raises(PermissionError, match="people.*cannot filter view 'totals'.*region"):
        await model.sql("region_ruled", _READS["totals"])


@pytest.mark.parametrize("source", ["mysql", "sqlserver", "duckdb"])
async def test_a_text_key_of_a_source_that_may_ignore_case_is_refused(model, source) -> None:
    model.state.source_types["pg"] = source
    with pytest.raises(PermissionError, match="people.*cannot filter view 'totals'.*region"):
        await model.sql("region_ruled", _READS["totals"])


# --- what a reader masked, or ruled on no column of it, is told -----------------------------------

_BY_NAME = "SELECT region, COUNT(*) AS n FROM sales.people GROUP BY region, name"


async def test_a_masked_key_no_output_shows_is_refused(model) -> None:
    """The stored rows, one per hidden name, would tell the names apart."""
    _define(model, "totals", _BY_NAME)
    with pytest.raises(PermissionError, match="totals.*name.*masked"):
        await model.sql("masked", _READS["totals"])
    assert await model.sql("analyst", _READS["totals"]) == CURRENT_TOTALS


async def test_a_masked_reader_of_a_call_no_one_can_trace_is_refused(model) -> None:
    _define(model, "regional", f"{_REGIONAL_SQL}".replace("region FROM", "f(id) AS region FROM"))
    with pytest.raises(PermissionError, match="V003.*regional.*calls f\\(id\\)"):
        await model.sql("masked", _READS["regional"])


_OWN_CALL = "SELECT id, name AS customer_name, pg_catalog.md5({}) AS region FROM sales.people"


async def test_a_masked_reader_of_postgresqls_own_functions_is_answered(model) -> None:
    _define(model, "regional", _OWN_CALL.format("region"))
    assert [r[1] for r in await model.sql("masked", _READS["regional"])] == ["XXX", "XXX"]


@pytest.mark.parametrize("given", ["f(region)", "ops.upper(region)"])
async def test_a_call_given_to_postgresqls_own_function_is_told_too(model, given) -> None:
    _define(model, "regional", _OWN_CALL.format(given))
    with pytest.raises(PermissionError, match="V003.*regional.*none of the functions listed"):
        await model.sql("masked", _READS["regional"])


# --- the rules a role is given otherwise ----------------------------------------------------------


@pytest.fixture
def rebuilt_with(model):
    """The roles' surfaces built again as the model build does, under other rules."""

    def build(rules: list[dict]) -> None:
        from provisa.api import app_loaders
        from provisa.security.row_filters import resolve_table_rules

        inputs = model.state.role_build_inputs
        keep = {
            "relationships": inputs["relationships"],
            "naming_rules": inputs["naming_rules"],
            "domains": inputs["domains"],
        }
        roles = [
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": ["sales"],
                "own_domain_access": ["sales"],
            }
            for r in _READERS
        ]
        app_loaders._build_and_register_schemas(
            roles=roles,
            tables=inputs["tables"],
            col_types_converted=inputs["column_types"],
            domain_prefix=False,
            kafka_physical={},
            tracked_functions=[],
            tracked_webhooks=[],
            gql_object_cols={},
            rls_rules=resolve_table_rules(
                rules, inputs["tables"], {r: [r] for r in _READERS}, [], {"sales": None}
            ),
            metrics=[],
            withdrawn_tables=[],
            withdrawn_relationships=[],
            **keep,
        )

    return build


def _rule(role: str, sql: str, *, table: int | None = PEOPLE, domain: str | None = None) -> dict:
    from sqlglot import parse_one

    return {
        "id": 1,
        "action_name": None,
        "tag_id": None,
        "table_id": table,
        "domain_id": domain,
        "role_id": role,
        "filter_expr": parse_one(sql, read="postgres"),
    }


async def test_a_domain_wide_rule_filters_a_grouped_history(model, rebuilt_with) -> None:
    """The rule is on every table of the domain, the history's own table among them."""
    rebuilt_with([_rule("region_ruled", "region = 'east'", table=None, domain="sales")])
    # The rule narrows the table itself: the history's answer below is not one no rule gave.
    assert await model.sql("region_ruled", "SELECT region FROM sales.people") == [("east",)]
    assert await model.sql("region_ruled", _READS["totals"]) == [("east", 2)]
    assert await model.sql("analyst", _READS["totals"]) == CURRENT_TOTALS


def _north(model: _Model) -> None:
    con = model.engine.con
    con.execute("INSERT INTO pg.public.people VALUES (9, 'Cy', 'north')")
    con.execute(f"INSERT INTO pg.mv.bt_totals VALUES ('north', 1, '{NOW}')")


def _as_both(model: _Model, *members: str) -> str:
    from provisa.security.meta_role import ensure_meta_role

    return ensure_meta_role(model.state, list(members))


async def test_a_grouped_history_is_filtered_by_two_roles_rules_together(
    model, rebuilt_with
) -> None:
    """A caller acting as two roles reads what either may, of the groups as of the rows."""
    _north(model)
    rebuilt_with([_rule("region_ruled", "region = 'east'"), _rule("ruled", "region = 'west'")])
    both = _as_both(model, "region_ruled", "ruled")
    assert await model.sql(both, "SELECT region FROM sales.people") == [("east",), ("west",)]
    assert await model.sql(both, _READS["totals"]) == CURRENT_TOTALS
    assert await model.sql("analyst", _READS["totals"]) == [("east", 2), ("north", 1), ("west", 2)]


async def test_a_grouped_history_is_refused_when_one_of_two_rules_reads_no_key(model) -> None:
    both = _as_both(model, "region_ruled", "ruled")
    assert await model.sql(both, "SELECT region FROM sales.people WHERE id = 8") == []
    with pytest.raises(PermissionError, match="people.*totals"):
        await model.sql(both, _READS["totals"])


@pytest.mark.parametrize("said", ["region = 'east'", "id = 7"], ids=["a key", "no key"])
async def test_an_approval_hooks_filter_is_not_held_by_a_grouped_history(
    model, monkeypatch, said
) -> None:
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse
    from provisa.pgwire._pipeline import ApprovalDenied

    hook = SimpleNamespace(evaluate=AsyncMock(return_value=ApprovalResponse(True, "ok", said)))
    for name, value in {
        "approval_hook": hook,
        "approval_hook_config": ApprovalHookConfig(scope=""),
        "table_approval_hooks": {PEOPLE: True},
        "source_approval_hooks": {},
    }.items():
        monkeypatch.setattr(model.state, name, value, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_denial", AsyncMock(return_value=None))
    with audit_identity_scope("dana@x", "http"):
        with pytest.raises(ApprovalDenied, match="stored rows"):
            await model.sql("analyst", _READS["totals"])
    assert hook.evaluate.await_count == 1


# --- a history of two definitions -----------------------------------------------------------------

#: Definitions of one shape: the columns of the log are the same, what they hold is not.
_COUNTS = "SELECT region, CAST(COUNT(*) AS INT) AS n FROM sales.people GROUP BY region"
_OVER_ALL = (
    "SELECT region, CAST(SUM(COUNT(*)) OVER () AS INT) AS n FROM sales.people GROUP BY region"
)
_OTHERS = {
    "over all": _OVER_ALL,
    "of one name": "SELECT 'east' AS region, CAST(COUNT(*) AS INT) AS n FROM sales.people",
    "of another": "SELECT CASE WHEN region = 'west' THEN 'east' ELSE 'other' END AS region,"
    " CAST(SUM(id) AS INT) AS n FROM sales.people GROUP BY region",
}
_PLAIN = "SELECT id, name AS customer_name, region FROM sales.people"


class _Refreshed:
    """The views of ``model`` built by the real refresh, each as its region's record keeps it."""

    def __init__(self, model: _Model, db: Any, monkeypatch, path: str) -> None:
        self.model, self.db, self.monkeypatch, self.path = model, db, monkeypatch, path

    def _mv(self, view: str) -> MVDefinition:
        from provisa.mv.view_read import build_of

        build = build_of(f"sales.{view}", self.model.state)
        assert build is not None
        return build

    def define(self, view: str, sql: str) -> None:
        """A save: the view is redefined, and is built again only when it is refreshed."""
        mv = self._mv(view)
        mv.sql = mv.semantic_sql = sql

    async def build(self, view: str, at: str) -> str | None:
        """The view built now, its versions recorded ``at``; why it was not, when it failed."""
        from datetime import datetime

        from provisa.mv import refresh
        from provisa.mv.coordination import ensure_mv_row, record_build

        mv, state = self._mv(view), self.model.state
        stamp = datetime.fromisoformat(at)
        if self.path == "refresh":
            self.monkeypatch.setattr(refresh, "_now", lambda: stamp)
            await refresh.refresh_mv(
                self.model.engine, mv, state.mv_registry, self.db, "here", self.db
            )
            return mv.last_error
        started = refresh.started_definition(mv)
        await ensure_mv_row(self.db, self.db, mv)
        try:
            await refresh.apply_bitemporal_append(
                self.model.engine,
                mv,
                state.mv_registry,
                system_ts=stamp,
                whole=mv.holds_another(started),
                ledger=self.db,
            )
        except RuntimeError as failed:
            return str(failed)
        await record_build(self.db, mv.id, definition_version=started.version)
        state.mv_registry.mark_refreshed(mv.id, None, started)
        return None

    async def first(self, view: str, sql: str, at: str) -> None:
        mv = self._mv(view)
        self.model.engine.con.execute(f"DROP TABLE pg.mv.{mv.target_table}")
        mv.settled = mv.built = None
        self.define(view, sql)
        assert await self.build(view, at) is None


@pytest.fixture(params=["refresh", "event loop"])
def refreshed(model, control_plane, monkeypatch, request):
    from provisa.mv import coordination

    db = control_plane.org()
    monkeypatch.setattr(coordination, "log_since", _log_since)
    monkeypatch.setattr(coordination, "model_current", AsyncMock(return_value=True))
    monkeypatch.setattr(model.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(model.state, "model_db", db, raising=False)
    monkeypatch.setattr("provisa.mv.view_indexes.plan_view_indexes", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "provisa.mv.readable_inputs.require_readable_inputs", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("provisa.mv.input_signals.gather_input_signals", AsyncMock(return_value=[]))
    build_through_a_stand_in_pipeline(
        monkeypatch, lambda mv: mv.sql.replace("sales.people", "pg.public.people")
    )
    return _Refreshed(model, db, monkeypatch, request.param)


JAN, FEB, MAR, APR = (f"2026-0{m}-01T00:00:00" for m in (1, 2, 3, 4))


def _as_of(at: str) -> str:
    return parse_as_of(at).key()


def _as_recorded(at: str) -> str:
    from provisa.mv.bitemporal import request_as_of

    key = request_as_of(None, at)
    assert key is not None
    return key


@pytest.mark.parametrize("old", list(_OTHERS))
@pytest.mark.parametrize("asked", [_as_of, _as_recorded], ids=["as of", "as recorded"])
async def test_a_time_before_the_definition_of_now_was_built_is_refused(
    refreshed, old, asked
) -> None:
    """The older rows are another definition's, their region no value the rule was written for."""
    model, read = refreshed.model, _READS["totals"]
    await refreshed.first("totals", _OTHERS[old], JAN)
    refreshed.define("totals", _COUNTS)
    assert await refreshed.build("totals", MAR) is None

    for at in (JAN, FEB):
        with pytest.raises(PermissionError, match=f"totals.*as recorded from {MAR}"):
            await model.sql("region_ruled", read, asked(at))
        assert await model.sql("analyst", read, asked(at))  # nothing narrows it
    assert await model.sql("region_ruled", read) == [("east", 1)]
    for at in (MAR, APR):
        assert await model.sql("region_ruled", read, asked(at)) == [("east", 1)]


async def test_a_history_of_one_definition_is_read_at_any_time(refreshed) -> None:
    model, read = refreshed.model, _READS["totals"]
    await refreshed.first("totals", _COUNTS, JAN)
    model.engine.con.execute("INSERT INTO pg.public.people VALUES (9, 'Cy', 'east')")
    assert await refreshed.build("totals", MAR) is None
    assert await model.sql("region_ruled", read) == [("east", 2)]
    assert await model.sql("region_ruled", read, _as_of(FEB)) == [("east", 1)]
    assert await model.sql("region_ruled", read, _as_recorded(FEB)) == [("east", 1)]


@pytest.mark.parametrize("role", ["ruled", "region_ruled", "masked"])
async def test_a_redefined_history_of_plain_rows_is_refused_before_it_too(refreshed, role) -> None:
    """A mask is read over the definition of now as a row rule is."""
    model, read = refreshed.model, _READS["regional"]
    old = "SELECT id, region AS customer_name, 'east' AS region FROM sales.people"
    await refreshed.first("regional", old, JAN)
    refreshed.define("regional", _PLAIN)
    assert await refreshed.build("regional", MAR) is None
    with pytest.raises(PermissionError, match=f"regional.*as recorded from {MAR}"):
        await model.sql(role, read, _as_of(FEB))
    name = "XXX" if role == "masked" else "Ada"
    assert (7, name, "east") in await model.sql(role, read)


async def test_a_reference_at_its_own_earlier_time_is_refused(refreshed) -> None:
    """REQ-1163: the statement's other reference is read now."""
    await refreshed.first("totals", _OVER_ALL, JAN)
    refreshed.define("totals", _COUNTS)
    assert await refreshed.build("totals", MAR) is None
    earlier = f"SELECT e.region, e.n FROM sales.totals(as_of => '{FEB}') AS e"
    both = f"{earlier} UNION ALL SELECT region, n FROM sales.totals"
    for read in (earlier, both):
        with pytest.raises(PermissionError, match=f"totals.*as recorded from {MAR}"):
            await refreshed.model.sql("region_ruled", read)
    since = earlier.replace(FEB, APR)
    assert await refreshed.model.sql("region_ruled", since) == [("east", 1)]


async def test_a_definition_put_back_is_not_read_through_the_one_between(refreshed) -> None:
    model, read = refreshed.model, _READS["totals"]
    await refreshed.first("totals", _COUNTS, JAN)
    refreshed.define("totals", _OVER_ALL)
    assert await refreshed.build("totals", FEB) is None
    refreshed.define("totals", _COUNTS)
    assert await refreshed.build("totals", MAR) is None
    for at in (JAN, FEB):
        with pytest.raises(PermissionError, match=f"totals.*as recorded from {MAR}"):
            await model.sql("region_ruled", read, _as_of(at))
    assert await model.sql("region_ruled", read, _as_of(MAR)) == [("east", 1)]


async def test_a_build_recorded_before_the_definition_it_replaces_is_refused(refreshed) -> None:
    """Its versions would lie under the old definition's, which a current read answers."""
    await refreshed.first("totals", _OVER_ALL, FEB)
    refreshed.define("totals", _COUNTS)
    assert "definition has changed" in (await refreshed.build("totals", JAN) or "")
    [(count,)] = refreshed.model.engine.con.execute(
        "SELECT count(*) FROM pg.mv.bt_totals"
    ).fetchall()
    assert count == 2
    assert await refreshed.build("totals", MAR) is None
    assert await refreshed.model.sql("region_ruled", _READS["totals"]) == [("east", 1)]


def _keeps_deltas(refreshed, view: str, columns: tuple[str, ...]) -> None:
    """The view's log as every configured one is: what changed, by key."""
    from provisa.mv.bitemporal import view_read

    state = refreshed.model.state
    spec = BitemporalSpec(key=(columns[0],), mode="delta", columns=columns)
    refreshed._mv(view).bitemporal = spec
    log, _ = state.bitemporal_view_reads[f"sales.{view}"]
    state.bitemporal_view_reads[f"sales.{view}"] = (log, spec)
    state.view_sql_map[f"sales.{view}"] = view_read(log, spec).sql(dialect="postgres")


def _held(refreshed) -> list[tuple]:
    return refreshed.model.engine.con.execute("SELECT * FROM pg.mv.bt_totals").fetchall()


@pytest.fixture(params=["snapshot", "delta"])
def kept(refreshed, request):
    if request.param == "delta":
        _keeps_deltas(refreshed, "totals", ("region", "n"))
    refreshed.mode = request.param
    return refreshed


async def _refused_until_built(refreshed) -> None:
    from provisa.mv.view_rebuild import ViewBeingRebuilt

    with pytest.raises(ViewBeingRebuilt):
        await refreshed.model.sql("region_ruled", _READS["totals"])


async def test_a_build_within_the_stores_second_of_the_one_it_replaces_is_refused(kept) -> None:
    """The store keeps one time for both, and nothing says which versions are the later."""
    con = kept.model.engine.con
    await kept.first("totals", _OVER_ALL, "2026-01-01T00:00:00")
    con.execute("ALTER TABLE pg.mv.bt_totals ALTER sys_recorded_at TYPE TIMESTAMP_S")
    con.execute("INSERT INTO pg.public.people VALUES (9, 'Cy', 'west')")
    assert await kept.build("totals", "2026-01-02T00:00:00.100000") is None
    before = _held(kept)
    kept.define("totals", _COUNTS)
    failed = await kept.build("totals", "2026-01-02T00:00:00.400000")
    assert "definition has changed" in (failed or "")
    assert _held(kept) == before
    await _refused_until_built(kept)
    assert await kept.build("totals", "2026-01-02T00:00:01.100000") is None
    assert await kept.model.sql("region_ruled", _READS["totals"]) == [("east", 1)]


async def test_a_build_a_coarser_store_does_not_tell_from_the_last_fails(kept) -> None:
    con = kept.model.engine.con
    await kept.first("totals", _OVER_ALL, "2026-01-01T00:00:00")
    con.execute("ALTER TABLE pg.mv.bt_totals ALTER sys_recorded_at TYPE DATE")
    kept.define("totals", _COUNTS)
    failed = await kept.build("totals", "2026-01-01T09:00:00")
    assert "left the last version" in (failed or "")
    await _refused_until_built(kept)


_NO_ROW = "SELECT region, CAST(COUNT(*) AS INT) AS n FROM sales.people WHERE id < 0 GROUP BY region"


async def test_a_new_definition_that_gives_no_row_ends_the_rows_before_it(kept) -> None:
    """A snapshot of no row leaves no batch, so its build fails each time and none is read."""
    await kept.first("totals", _OVER_ALL, JAN)
    kept.define("totals", _NO_ROW)
    if kept.mode == "snapshot":
        for at in (FEB, MAR):
            assert "left the last version" in (await kept.build("totals", at) or "")
            await _refused_until_built(kept)
        return
    assert await kept.build("totals", MAR) is None
    for at in (None, _as_of(APR)):
        assert await kept.model.sql("region_ruled", _READS["totals"], at) == []


async def test_a_new_definition_that_gives_the_rows_held_is_built(kept) -> None:
    """A delta of it appends nothing: the rows held are its own."""
    await kept.first("totals", _COUNTS, JAN)
    kept.define("totals", _COUNTS + " ORDER BY region")
    assert await kept.build("totals", MAR) is None
    assert await kept.build("totals", APR) is None
    assert await kept.model.sql("region_ruled", _READS["totals"]) == [("east", 1)]
    assert len(_held(kept)) == (6 if kept.mode == "snapshot" else 2)


async def test_a_log_nothing_is_recorded_of_is_read_as_it_is_now_alone(refreshed) -> None:
    """A log built before the record said when: a build since tells from when it is known."""
    from sqlalchemy import update

    from provisa.core.schema_org import mv_build_state

    model, read = refreshed.model, _READS["totals"]
    await refreshed.first("totals", _COUNTS, JAN)
    async with refreshed.db.acquire() as conn:
        await conn.execute_core(update(mv_build_state).values(log_since=None))
    with pytest.raises(PermissionError, match="totals.*as it is now"):
        await model.sql("region_ruled", read, _as_of(FEB))
    assert await model.sql("region_ruled", read) == [("east", 1)]
    assert await refreshed.build("totals", MAR) is None
    assert await model.sql("region_ruled", read, _as_of(MAR)) == [("east", 1)]


async def test_a_definition_saved_while_one_is_built_is_not_the_one_recorded(
    refreshed, monkeypatch
) -> None:
    """The rows are of the definition the build started with, whatever the view is by its end."""
    from provisa.mv import refresh
    from provisa.mv.coordination import log_since

    await refreshed.first("totals", _OVER_ALL, JAN)
    real = refresh._build_refresh_sql

    async def saved_meanwhile(mv, *args):
        select = await real(mv, *args)
        refreshed.define("totals", _COUNTS)
        return select

    monkeypatch.setattr(refresh, "_build_refresh_sql", saved_meanwhile)
    assert await refreshed.build("totals", FEB) is None
    mv = refreshed._mv("totals")
    assert await log_since(refreshed.db, mv.id, mv.definition.version) is None


async def test_a_log_copied_with_its_record_is_read_at_any_time(refreshed) -> None:
    """REQ-2006: a demo's seed or a sandbox's template copies the row and names no definition; the
    first model there gives it, and the builds after keep what is known of the log."""
    from sqlalchemy import update

    from provisa.core.schema_org import mv_build_state
    from provisa.mv.view_rebuild import settle

    model, read = refreshed.model, _READS["totals"]
    await refreshed.first("totals", _COUNTS, JAN)
    async with refreshed.db.acquire() as conn:
        await conn.execute_core(update(mv_build_state).values(materialized_definition_version=None))
    mv = refreshed._mv("totals")
    mv.built = mv.settled = mv.recorded = None  # as a process that built nothing
    monkeypatch = refreshed.monkeypatch
    monkeypatch.setattr("provisa.federation.replica_converge.builds_here", lambda _region: True)
    assert await settle(model.state, [mv]) == []
    assert await model.sql("region_ruled", read, _as_of(FEB)) == [("east", 1)]
    assert await refreshed.build("totals", MAR) is None
    assert await model.sql("region_ruled", read, _as_of(FEB)) == [("east", 1)]


_HIST_COLUMNS = ("id", "customer_name", "source_from", "source_to", "recorded_at")


@pytest.fixture
def timed(monkeypatch):
    """The view sales.hist registered with the columns every bitemporal read answers beside its
    own (REQ-2064)."""
    made = _table

    def table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
        return made(table_id, name, list(_HIST_COLUMNS) if name == "hist" else columns, **more)

    monkeypatch.setitem(globals(), "_table", table)


async def test_when_the_next_version_took_effect_is_withheld_of_two_definitions(
    timed, model, monkeypatch
) -> None:
    """The valid time is no part of the key: the next version may be the earlier definition's."""
    log, _ = model.state.bitemporal_view_reads["sales.hist"]
    spec = BitemporalSpec(
        key=("id",), valid_column="taken_at", columns=("id", "customer_name", "taken_at")
    )
    model.engine.con.execute("ALTER TABLE pg.mv.bt_hist ADD COLUMN taken_at TIMESTAMP")
    model.engine.con.execute("UPDATE pg.mv.bt_hist SET taken_at = sys_recorded_at")
    monkeypatch.setitem(model.state.bitemporal_view_reads, "sales.hist", (log, spec))
    from provisa.mv.bitemporal import view_read

    body = view_read(log, spec).sql(dialect="postgres")
    monkeypatch.setitem(model.state.view_sql_map, "sales.hist", body)
    since = AsyncMock(return_value=JAN)
    monkeypatch.setattr("provisa.mv.coordination.log_since", since)
    assert await model.sql("ruled", _READS["hist"]) == [(7, "Ada")]
    for read in ("SELECT id, source_to FROM sales.hist", "SELECT * FROM sales.hist"):
        with pytest.raises(PermissionError, match="source_to.*hist"):
            await model.sql("ruled", read)
        assert await model.sql("analyst", read)

    since.return_value = "whole"
    assert await model.sql("ruled", "SELECT source_to, id FROM sales.hist") == [(None, 7)]


def _spec(**more: Any) -> BitemporalSpec:
    return BitemporalSpec(key=more.pop("key", ("k", "d")), mode="delta", **more)


@pytest.mark.parametrize(
    ("spec", "as_of", "as_recorded", "answered"),
    [
        # Valid time in the key: a point chooses keys of the state now, a range older versions.
        ({"valid_column": "d"}, JAN, None, True),
        ({"valid_column": "d"}, f"{JAN}/{APR}", None, False),
        ({"valid_column": "d"}, JAN, APR, True),
        ({"valid_column": "d"}, JAN, FEB, False),
        # Not in it: a point answers the version of a key valid then.
        ({"valid_column": "d", "key": ("k",)}, APR, None, False),
        # Travelled on when it was recorded.
        ({}, f"{MAR}/{APR}", None, True),
        ({}, f"{JAN}/{APR}", None, False),
        # A recorded time that is the source's says nothing of when a version was built.
        ({"valid_column": "d", "source_column": "r"}, None, APR, False),
    ],
)
def test_the_times_a_history_of_two_definitions_is_read_at(
    spec, as_of, as_recorded, answered
) -> None:
    from provisa.mv.bitemporal import AsOf, request_as_of
    from provisa.mv.transform_view_rules import RowRuleUnheld, refuse_earlier_definition

    key = request_as_of(as_of, as_recorded)
    assert key is not None
    at, history = AsOf.from_key(key), _spec(**spec)
    refuse_earlier_definition("v", history, at, "whole")
    refuse_earlier_definition("v", history, None, None)
    if answered:
        refuse_earlier_definition("v", history, at, MAR)
    else:
        # No time as recorded can be named where that is the source's.
        readable = "as it is now" if "source_column" in spec else MAR
        with pytest.raises(RowRuleUnheld, match=f"'v'.*{readable}"):
            refuse_earlier_definition("v", history, at, MAR)


# --- outputs of one name --------------------------------------------------------------------------

_TWINS = {
    "grouped": (
        "totals",
        "SELECT 'east' AS \"Region\", region, COUNT(*) AS n FROM sales.people GROUP BY region",
    ),
    "plain rows": (
        "regional",
        "SELECT id, name AS customer_name, 'east' AS \"Region\", region FROM sales.people",
    ),
    "written alike": (
        "regional",
        "SELECT id, name AS customer_name, 'x' AS customer_name, region FROM sales.people",
    ),
    "plain columns": (
        "regional",
        'SELECT id, name AS customer_name, name AS "Region", region FROM sales.people',
    ),
    "a star's": (
        "regional",
        "SELECT p.*, 'east' AS \"REGION\", p.name AS customer_name FROM sales.people p",
    ),
    "a derived relation's": (
        "regional",
        "SELECT * FROM (SELECT id, name AS customer_name, 'x' AS customer_name, region"
        " FROM sales.people) d",
    ),
}


@when
@pytest.mark.parametrize("role", ["region_ruled", "masked"])
@pytest.mark.parametrize("form", list(_TWINS))
async def test_a_history_of_two_outputs_of_one_name_is_refused(model, form, role, as_of) -> None:
    """A store that tells no letter case apart names one of them otherwise. One that is not grouped
    is refused where its form is not plain before its names are told."""
    view, definition = _TWINS[form]
    _define(model, view, definition)
    why = "one name" if form == "grouped" else "Under such rules only a plain definition is read"
    with pytest.raises(PermissionError, match=f"V003.*{view}.*{why}"):
        await model.sql(role, _READS[view], as_of)
    assert await model.sql("analyst", _READS[view], as_of)  # nothing narrows it


@pytest.mark.parametrize(
    ("joined", "names"),
    [
        ("p JOIN sales.people q ON p.id = q.id", ["id", "name", "region", "id", "name", "region"]),
        ("p JOIN sales.people q USING (ID, region)", ["id", "name", "region", "name"]),
        ("p NATURAL JOIN (SELECT id, 1 AS n FROM sales.people) q", ["id", "name", "region", "n"]),
        (
            "p, sales.people r NATURAL JOIN (SELECT id, 1 AS n FROM sales.people) q",
            ["id", "name", "region", "id", "name", "region", "n"],
        ),
    ],
)
def test_a_star_outputs_once_the_columns_a_join_shares(joined, names) -> None:
    from provisa.compiler.view_expand import parsed_view
    from provisa.mv.transform_view_rules import _Lineage

    lineage = _Lineage(
        {"sales.people": PEOPLE},
        lambda _table: {c: c for c in ("id", "name", "region")},
        lambda _table, column: column.name.lower(),
        {},
        {},
        {},
        given=True,
    )
    found = lineage.of_query(parsed_view(f"SELECT * FROM sales.people {joined}"), {})
    assert [o.name for o in found.outputs] == names


async def test_outputs_given_no_name_are_not_one_name(model) -> None:
    _define(model, "totals", "SELECT region, COUNT(*) AS n, SUM(id), COUNT(id) FROM sales.people"
            " GROUP BY region")  # fmt: skip
    assert await model.sql("masked", _READS["totals"]) == CURRENT_TOTALS


@pytest.fixture(params=["concat_ws('', 'east')", "'east'"])
def by_its_text(monkeypatch, request):
    """An expression the totals output under no name, and their key named by its text."""
    made, text = _table, request.param

    def table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
        return made(table_id, name, [text, "n"] if name == "totals" else columns, **more)

    monkeypatch.setitem(globals(), "_table", table)
    return text


@pytest.mark.parametrize("mode", ["snapshot", "delta"])
async def test_a_grouped_history_with_an_output_given_no_name_is_filtered_by_its_key(
    by_its_text, refreshed, mode
) -> None:
    """An engine names the output by its text; the store has it under the name the build gives it,
    and the key under the author's, that text (REQ-2131)."""
    from provisa.mv.bitemporal import view_read

    state = refreshed.model.state
    refreshed.model.engine.con.execute(
        "INSERT INTO pg.public.people VALUES (9, 'Cy', 'west'), (10, 'Cy', 'west')"
    )
    given = "concat_ws" if by_its_text.startswith("concat_ws") else "?column?"
    spec = BitemporalSpec(key=(by_its_text,), mode=mode, columns=(given, by_its_text, "n"))
    refreshed._mv("totals").bitemporal = spec
    log, _ = state.bitemporal_view_reads["sales.totals"]
    state.bitemporal_view_reads["sales.totals"] = (log, spec)
    state.view_sql_map["sales.totals"] = view_read(log, spec).sql(dialect="postgres")
    definition = (
        f'SELECT {by_its_text}, region AS "{by_its_text}", COUNT(*) AS n'
        " FROM sales.people GROUP BY region"
    )
    build_through_a_stand_in_pipeline(  # which names the output as the pipeline does
        refreshed.monkeypatch,
        lambda mv: mv.sql.replace("sales.people", "pg.public.people").replace(
            by_its_text, f'{by_its_text} AS "{given}"', 1
        ),
    )
    await refreshed.first("totals", definition, JAN)
    read = f'SELECT "{by_its_text}", n FROM sales.totals'
    assert await refreshed.model.sql("region_ruled", read) == [("east", 1)]
