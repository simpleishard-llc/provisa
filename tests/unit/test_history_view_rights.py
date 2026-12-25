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
current read and a read as of the first recording answer different rows."""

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
from tests.helpers import RendersTrees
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
        "SELECT region, COUNT(DISTINCT name) AS n FROM sales.people GROUP BY region, name",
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


def _demo_read(
    rule: str, *, history: bool = True, joined: str = ""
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
    gov = GovernanceContext(
        rls_rules={1: parse_one(rule, read="postgres")},
        table_map={"banking.transactions": 1, "banking.view_eod_totals": 2},
        all_columns={
            1: [(c, "varchar") for c in ("branch", "product", "currency", "transaction_id")],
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
        role_build_inputs={"rls_rules": [], "tables": [_table(1, "transactions", [])]},
    )
    reference = exp.to_table("banking.view_eod_totals")
    read = reader_rows(
        "view_eod_totals", 2, reference, view["sql"], gov, state, {}, {}, None, history=history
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
        r for r in yaml.safe_load(demo.read_text())["rls_rules"] if r["role_id"] == "ops_analyst"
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


def test_grouped_rows_that_are_no_history_are_refused_as_before() -> None:
    with pytest.raises(PermissionError, match="transactions.*view_eod_totals"):
        _demo_read("product <> 'staff'", history=False)


async def test_each_reference_read_at_its_own_time_is_filtered(model) -> None:
    """REQ-1163: two references at two times, each under the reader's rule."""
    read = (
        "SELECT a.id, a.customer_name FROM sales.hist(as_of => '2026-01-15T00:00:00') a"
        " UNION ALL SELECT id, customer_name FROM sales.hist"
    )
    assert await model.sql("ruled", read) == [(7, "Ada"), (7, "Ada v1")]
    assert await model.sql("analyst", read) == sorted([*OLD, *CURRENT])
