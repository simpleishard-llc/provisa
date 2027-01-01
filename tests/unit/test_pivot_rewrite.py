# Copyright (c) 2026 Kenneth Stott
# Canary: 0f1d6f0a-2f0e-4c7b-9a55-6d2b8f0c2474
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2474: PIVOT and UNPIVOT, in the form T-SQL has them, are a shorter way of writing what plain
SQL already does. Each is governed and run as the GROUP BY or the read of each column it stands
for, so a role reads the same rows through either spelling, and none is ever dropped in silence.

Every statement here goes through the pipeline from the text a role sends to the tree routing is
handed, which is run on DuckDB."""

# Requirements: REQ-2474

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import duckdb
import pytest
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.introspect import ColumnMetadata
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from tests.unit.test_governed_sql_engine_internals import _state

VALUES, PEOPLE, BOOK, SALES, VISITS = 1, 2, 3, 4, 5

#: Each table with its columns (name, type) and rows. ``ssn`` is served to nobody here.
_TABLES = {
    (VALUES, "customer__values"): (
        [("hub_key", "integer"), ("key_space", "varchar"), ("value", "varchar"), ("yr", "integer")],
        [
            (1, "email", "a@x", 2024),
            (1, "phone", "111", 2025),
            (2, "email", "b@x", 2024),
            (2, "email", "c@x", 2025),
            (3, "fax", "999", 2024),
        ],
    ),
    (PEOPLE, "people"): (
        [
            ("id", "integer"),
            ("email", "varchar"),
            ("phone", "varchar"),
            ("age", "integer"),
            ("ssn", "varchar"),
        ],
        [(1, "a@x", "111", 30, "S1"), (2, "b@x", None, 40, "S2"), (3, None, None, 50, "S3")],
    ),
    (SALES, "sales"): (
        [("cust_no", "integer"), ("prod", "varchar"), ("amt", "integer"), ("fee", "integer")],
        [(1, "tea", 5, 1), (1, "tea", 7, 1), (1, "jam", 2, None), (2, "jam", 3, 4)],
    ),
    (VISITS, "visits"): (
        [("userId", "integer"), ("user_id", "integer"), ("kind", "varchar"), ("n", "integer")],
        [(1, 10, "web", 5), (1, 20, "web", 7), (1, 10, "app", 2), (2, 10, "app", 3)],
    ),
}
_HIDDEN = {"ssn"}
#: The names the columns of ``sales`` are served by, which are not the source's.
_ALIASES = {"cust_no": "customer", "prod": "product", "amt": "amount", "fee": "charge"}


def _columns(columns: list[tuple[str, str]]) -> list[dict]:
    return [
        {
            "column_name": name,
            "data_type": kind,
            "alias": _ALIASES.get(name),
            "visible_to": ["owner"] if name in _HIDDEN else ["analyst"],
        }
        for name, kind in columns
    ]


def _add(st, table_id: int, name: str, columns: list[tuple[str, str]]) -> None:
    st.contexts["analyst"].tables[name] = TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.title(),
        source_id="pg",
        catalog_name="pg",
        schema_name="entities",
        table_name=name,
        domain_id="entities",
    )
    st.tables.append(
        {
            "id": table_id,
            "source_id": "pg",
            "schema_name": "entities",
            "table_name": name,
            "domain_id": "entities",
            "columns": _columns(columns),
        }
    )


def _masked(value: str | None = "***") -> tuple[MaskingRule, str]:
    return MaskingRule(mask_type=MaskType.constant, value=value), "varchar"


@pytest.fixture(params=["unrestricted", "row-ruled", "masked", "masked to null"])
def rights(request) -> str:
    return request.param


@pytest.fixture
def model(monkeypatch):
    return _model(monkeypatch, "unrestricted")


@pytest.fixture
def ruled(monkeypatch, rights):
    return _model(monkeypatch, rights)


def _model(monkeypatch, rights: str):
    st = _state(["*"])
    st.contexts["analyst"].tables = {}
    st.tables = []
    for (table_id, name), (columns, _rows) in _TABLES.items():
        _add(st, table_id, name, columns)
    _add(st, BOOK, "book", _TABLES[(VALUES, "customer__values")][0][:3])
    st.view_sql_map = {
        "entities.book": "SELECT hub_key, key_space, value FROM entities.customer__values"
    }
    st.contexts["analyst"].physical_to_sql = {
        (table_id, column): _ALIASES.get(column, column)
        for (table_id, _name), (columns, _rows) in _TABLES.items()
        for column, _kind in columns
        # The two columns of ``visits`` that ask for one name are given theirs by governance.
        if column not in _HIDDEN and table_id != VISITS
    }
    st.contexts["analyst"].physical_to_sql |= {
        (BOOK, column): column for column in ("hub_key", "key_space", "value")
    }
    st.role_build_inputs = {"withdrawn_tables": []}
    # Held to the relationships of the model, as any role is.
    st.roles["analyst"]["capabilities"] = ["full_results"]
    if rights == "row-ruled":
        rules = {VALUES: "hub_key < 3 AND value <> 'b@x'", PEOPLE: "id = 1"}
        st.rls_contexts = {"analyst": RLSContext(rules=rules)}
    if rights.startswith("masked"):
        masked = _masked(None if "null" in rights else "***")
        st.masking_rules = {
            (VALUES, "analyst"): {"value": masked},
            (PEOPLE, "analyst"): {"email": masked},
        }
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


def _engine() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.entities")
    for (_id, name), (columns, rows) in _TABLES.items():
        listed = ", ".join(f'"{column}" {kind}' for column, kind in columns)
        con.execute(f"CREATE TABLE pg.entities.{name} ({listed})")
        con.executemany(
            f"INSERT INTO pg.entities.{name} VALUES ({', '.join('?' * len(columns))})", rows
        )
    return con


class _Routed(Exception):
    pass


async def _routed(sql: str) -> exp.Expr:
    """The statement the pipeline hands to routing."""
    got: list[exp.Expr] = []

    async def routing(tree, *_args, **_kwargs):
        got.append(tree.copy())
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)):
        with pytest.raises(_Routed):
            await _pipeline._govern_and_route(sql, "analyst")
    return got[0]


async def _answer(sql: str) -> tuple[list[str], list[tuple]]:
    """The names and the rows ``sql`` answers, the rows in one order."""
    tree = await _routed(sql)
    ran = _engine().execute(T.written(T.duckdb_lowered(tree, generated=False), "duckdb"))
    return [d[0] for d in ran.description], sorted(ran.fetchall(), key=repr)


_SCENARIO = (
    "SELECT * FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v "
    'PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g'
)

#: Each spelling with the plain SQL a person could write for it.
_SAME = {
    "the scenario": (
        _SCENARIO,
        "SELECT hub_key, MAX(CASE WHEN key_space = 'email' THEN value END) AS email, "
        "MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone "
        "FROM entities.customer__values GROUP BY hub_key",
    ),
    "a pivot of a table groups by every column it does not name": (
        "SELECT * FROM entities.customer__values "
        'PIVOT (COUNT(value) FOR key_space IN ("email", "fax")) AS g',
        "SELECT hub_key, yr, COUNT(CASE WHEN key_space = 'email' THEN value END) AS email, "
        "COUNT(CASE WHEN key_space = 'fax' THEN value END) AS fax "
        "FROM entities.customer__values GROUP BY hub_key, yr",
    ),
    "a pivot of a view": (
        'SELECT g.phone, g.hub_key FROM entities.book PIVOT (MIN(value) FOR key_space IN ("phone")) '
        "AS g WHERE g.phone IS NOT NULL",
        "SELECT MIN(CASE WHEN key_space = 'phone' THEN value END) AS phone, hub_key "
        "FROM entities.book GROUP BY hub_key HAVING "
        "MIN(CASE WHEN key_space = 'phone' THEN value END) IS NOT NULL",
    ),
    "a listed name takes the type of the column": (
        "SELECT * FROM (SELECT hub_key, yr, value FROM entities.customer__values) AS v "
        'PIVOT (COUNT(*) FOR yr IN ("2024", "2025")) AS g',
        'SELECT hub_key, value, COUNT(CASE WHEN yr = 2024 THEN 1 END) AS "2024", '
        'COUNT(CASE WHEN yr = 2025 THEN 1 END) AS "2025" '
        "FROM entities.customer__values GROUP BY hub_key, value",
    ),
    "a pivot beside another relation, its columns named by its alias": (
        "SELECT p.id, g.mail FROM (VALUES (1), (2)) AS p(id) CROSS JOIN "
        "(SELECT key_space, value FROM entities.customer__values) AS v "
        'PIVOT (COUNT(DISTINCT value) FOR key_space IN ("email")) AS g(mail)',
        "SELECT p.id, g.mail FROM (VALUES (1), (2)) AS p(id) CROSS JOIN (SELECT COUNT(DISTINCT CASE "
        "WHEN key_space = 'email' THEN value END) AS mail FROM entities.customer__values) AS g",
    ),
    "an aggregate that keeps NULL is given only the rows of its name": (
        "SELECT hub_key, len(email) AS n FROM (SELECT hub_key, key_space, value "
        "FROM entities.customer__values) AS v "
        'PIVOT (ARRAY_AGG(value) FOR key_space IN ("email")) AS g',
        "SELECT hub_key, len(ARRAY_AGG(value) FILTER (WHERE key_space = 'email')) AS n "
        "FROM entities.customer__values GROUP BY hub_key",
    ),
    "a pivot in a CTE that a deeper query pivots again": (
        "WITH w AS (SELECT * FROM (SELECT hub_key, yr, key_space, value "
        "FROM entities.customer__values) AS v "
        'PIVOT (MAX(value) FOR key_space IN ("email")) AS g) '
        'SELECT * FROM (SELECT * FROM w PIVOT (MAX(email) FOR yr IN ("2024")) AS h) AS deep',
        "WITH w AS (SELECT hub_key, yr, MAX(CASE WHEN key_space = 'email' THEN value END) AS email "
        "FROM entities.customer__values GROUP BY hub_key, yr) "
        'SELECT hub_key, MAX(CASE WHEN yr = 2024 THEN email END) AS "2024" FROM w GROUP BY hub_key',
    ),
    "an unpivot of a table": (
        "SELECT id, value, kind FROM entities.people "
        'UNPIVOT (value FOR kind IN ("email", "phone")) AS u',
        "SELECT * FROM (SELECT id, email AS value, 'email' AS kind FROM entities.people "
        "UNION ALL SELECT id, phone, 'phone' FROM entities.people) AS u WHERE value IS NOT NULL",
    ),
    "a star over an unpivot is the columns it does not name, the value and the name": (
        "SELECT * FROM (SELECT id, age, email, phone FROM entities.people) AS p "
        'UNPIVOT (value FOR kind IN ("email", "phone")) AS u',
        "SELECT * FROM (SELECT id, age, email AS value, 'email' AS kind FROM entities.people UNION "
        "ALL SELECT id, age, phone, 'phone' FROM entities.people) AS u WHERE value IS NOT NULL",
    ),
    "a pivot of columns served by other names than the source's": (
        'SELECT * FROM entities.sales PIVOT (SUM(amount) FOR product IN ("tea", "jam")) AS g',
        "SELECT customer, charge, SUM(CASE WHEN product = 'tea' THEN amount END) AS tea, "
        "SUM(CASE WHEN product = 'jam' THEN amount END) AS jam "
        "FROM entities.sales GROUP BY customer, charge",
    ),
    "an unpivot of columns served by other names than the source's": (
        'SELECT * FROM entities.sales UNPIVOT (n FOR what IN ("amount", "charge")) AS u',
        "SELECT * FROM (SELECT customer, product, amount AS n, 'amount' AS what FROM entities.sales "
        "UNION ALL SELECT customer, product, charge, 'charge' FROM entities.sales) AS u "
        "WHERE n IS NOT NULL",
    ),
    "a table whose columns its alias names": (
        "SELECT * FROM entities.sales AS s(who, what, n, extra) "
        'PIVOT (SUM(extra) FOR n IN ("5", "7")) AS g',
        'SELECT customer AS who, product AS what, SUM(CASE WHEN amount = 5 THEN charge END) AS "5", '
        'SUM(CASE WHEN amount = 7 THEN charge END) AS "7" '
        "FROM entities.sales GROUP BY customer, product",
    ),
    "a pivot of a table two of whose columns ask for one name": (
        'SELECT * FROM entities.visits PIVOT (SUM(n) FOR kind IN ("web", "app")) AS g',
        "SELECT \"userId\", user_id, SUM(CASE WHEN kind = 'web' THEN n END) AS web, "
        "SUM(CASE WHEN kind = 'app' THEN n END) AS app "
        'FROM entities.visits GROUP BY "userId", user_id',
    ),
    "a pivot turned back": (
        "SELECT * FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v "
        'PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g '
        'UNPIVOT (value FOR key_space IN ("email", "phone")) AS u',
        "SELECT * FROM (SELECT hub_key, MAX(value) AS value, key_space FROM "
        "entities.customer__values WHERE key_space IN ('email', 'phone') "
        "GROUP BY hub_key, key_space) AS u WHERE value IS NOT NULL",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_SAME))
async def test_either_spelling_answers_the_same_for_every_role(ruled, form):
    short, plain = _SAME[form]
    assert await _answer(short) == await _answer(plain)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    # A statement that computes over a table with aliased columns, or columns the model publishes
    # no name for (``visits``), has no description, either way.
    "form",
    [
        form
        for form, (_short, plain) in _SAME.items()
        if "entities.sales" not in plain and "entities.visits" not in plain
    ],
)
async def test_either_spelling_is_described_the_same(model, form):
    """What a pgwire and a Flight SQL client are told of the columns before the statement runs."""
    from provisa.pgwire._pipeline import describe_pgwire_statement
    from provisa.pgwire.client_statement import ClientStatement

    types = {
        table_id: [
            ColumnMetadata(column_name=column, data_type=kind, is_nullable=True)
            for column, kind in columns
        ]
        for (table_id, _name), (columns, _rows) in _TABLES.items()
    }
    types[BOOK] = types[VALUES][:3]
    model.schema_build_cache = {"column_types": types}
    short, plain = [
        [
            (name, exp.DataType.build(kind, dialect="postgres"))
            for name, kind in (
                await describe_pgwire_statement(ClientStatement(sql), "analyst")
            ).shape
        ]
        for sql in _SAME[form]
    ]
    assert short and short == plain


@pytest.mark.asyncio
async def test_the_scenario_has_one_row_per_hub_key(model):
    assert await _answer(_SCENARIO) == (
        ["hub_key", "email", "phone"],
        [(1, "a@x", "111"), (2, "c@x", None), (3, None, None)],
    )


@pytest.mark.asyncio
async def test_the_pivoted_columns_hold_the_masked_values(monkeypatch):
    _model(monkeypatch, "masked")
    assert (await _answer(_SCENARIO))[1] == [(1, "***", "***"), (2, "***", None), (3, None, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_SAME))
@pytest.mark.parametrize("dialect", ["postgres", "trino", "clickhouse", "duckdb", "snowflake"])
async def test_no_engine_is_sent_a_pivot(model, form, dialect):
    tree = await _routed(_SAME[form][0])
    written = T.transpile(tree, dialect, generated=False)
    assert "PIVOT" not in written.upper()
    assert any(k in written for k in (" WHEN ", "FILTER", "IFF(")), written  # nor is it left out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape",
    [
        "SELECT * FROM (SELECT hub_key, yr FROM entities.customer__values) AS v "
        'PIVOT (COUNT(*) FOR yr IN ("2024", "2025")) AS g WHERE g.hub_key = {0} LIMIT 5',
        "SELECT * FROM (SELECT hub_key, yr, value FROM entities.customer__values WHERE yr = {1}) "
        'AS v PIVOT (MAX(value) FOR yr IN ("2024", "2025")) AS g',
    ],
)
async def test_one_statement_with_other_values_answers_for_its_own(model, shape):
    """Its values are bound to a kept plan, never those the rewrite wrote."""
    for hub, year in ((1, 2024), (2, 2025), (3, 2024), (1, 1), (1, 2025)):
        names, rows = await _answer(shape.format(hub, year))
        fresh = _engine()
        fresh.execute("USE pg.entities")
        native = fresh.execute(
            shape.format(hub, year)
            .replace("entities.", "pg.entities.")
            .replace('"2024", "2025"', "2024, 2025")
        )
        assert names == [d[0] for d in native.description]
        assert rows == sorted(native.fetchall(), key=repr)


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
async def test_a_statement_with_a_pivot_and_the_one_without_it_are_two(model, order):
    """What is kept of one is never the other's."""
    said = (_SCENARIO, _SCENARIO[: _SCENARIO.index("PIVOT")])
    names = {i: (await _answer(said[i]))[0] for i in order}
    assert names == {0: ["hub_key", "email", "phone"], 1: ["hub_key", "key_space", "value"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM entities.people PIVOT (MAX(ssn) FOR phone IN ("111")) AS g',
        'SELECT * FROM entities.people PIVOT (MAX(phone) FOR ssn IN ("S1")) AS g',
        'SELECT * FROM entities.people UNPIVOT (v FOR k IN ("email", "ssn")) AS g',
    ],
)
async def test_a_column_the_role_cannot_read_is_refused(model, sql):
    with pytest.raises(PermissionError, match="ssn"):
        await _routed(sql)


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["the scenario", "an unpivot of a table"])
async def test_a_join_no_relationship_relates_is_refused_through_either_spelling(model, form):
    for spelling in _SAME[form]:
        with pytest.raises(PermissionError, match="V002"):
            await _routed(
                f"SELECT 1 AS one FROM entities.book AS b JOIN ({spelling}) AS s ON s.{'hub_key' if form == 'the scenario' else 'id'} = b.hub_key"
            )


@pytest.mark.asyncio
async def test_a_star_over_a_pivot_leaves_a_hidden_column_out(model):
    names, _rows = await _answer(
        'SELECT * FROM entities.people PIVOT (MAX(phone) FOR email IN ("a@x")) AS g'
    )
    assert names == ["id", "age", "a@x"]


_V = "SELECT * FROM (SELECT hub_key, key_space, value, yr FROM entities.customer__values) AS v "
_P = "SELECT * FROM entities.people "

_REFUSED = {
    "ANY": (_V + "PIVOT (MAX(value) FOR key_space IN (ANY)) AS g", "values must be listed"),
    "a subquery": (
        _V + "PIVOT (MAX(value) FOR key_space IN (SELECT k FROM x)) AS g",
        "values must be listed",
    ),
    "no name": (_V + 'PIVOT (MAX(value) FOR key_space IN ("a"))', "name its result"),
    "a value named": (_V + 'PIVOT (MAX(value) FOR key_space IN ("a" AS b)) AS g', "takes no AS"),
    "an aggregate named": (
        _V + 'PIVOT (MAX(value) AS m FOR key_space IN ("a")) AS g',
        "aggregate takes no AS",
    ),
    "two aggregates": (
        _V + 'PIVOT (MAX(value), MIN(value) FOR key_space IN ("a")) AS g',
        "one aggregate",
    ),
    "no aggregate": (_V + 'PIVOT (UPPER(value) FOR key_space IN ("a")) AS g', "one aggregate"),
    "a value in single quotes": (
        _V + "PIVOT (MAX(value) FOR key_space IN ('a')) AS g",
        "double quotes",
    ),
    "a name twice": (
        _V + 'PIVOT (MAX(value) FOR key_space IN ("a", "a")) AS g',
        'two columns named "a"',
    ),
    "a name that is a column's": (
        _V + 'PIVOT (MAX(value) FOR key_space IN ("yr")) AS g',
        'two columns named "yr"',
    ),
    "a name of another type": (_V + 'PIVOT (MAX(value) FOR yr IN ("soon")) AS g', '"soon" is no'),
    "no such column": (_V + 'PIVOT (MAX(value) FOR space IN ("a")) AS g', 'no column "space"'),
    "a pivot after a join": (
        "SELECT * FROM entities.people AS p JOIN entities.book AS b ON b.hub_key = p.id "
        'PIVOT (MAX(value) FOR key_space IN ("a")) AS g',
        "stands on a join",
    ),
    "a source whose columns are not known": (
        'SELECT * FROM entities.nothing PIVOT (MAX(value) FOR k IN ("a")) AS g',
        "are not known here",
    ),
    "INCLUDE NULLS": (
        _P + 'UNPIVOT INCLUDE NULLS (v FOR k IN ("email", "phone")) AS u',
        "leaves NULL out",
    ),
    "an unpivoted column named": (
        _P + 'UNPIVOT (v FOR k IN ("email" AS e, "phone")) AS u',
        "takes no AS",
    ),
    "columns of no one type": (_P + 'UNPIVOT (v FOR k IN ("email", "age")) AS u', "common type"),
    "a value column that is the source's": (
        _P + 'UNPIVOT (id FOR k IN ("email", "phone")) AS u',
        'two columns named "id"',
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_REFUSED))
async def test_what_cannot_be_written_out_is_refused_naming_it(model, form):
    sql, said = _REFUSED[form]
    with pytest.raises((ValueError, PermissionError)) as refused:
        await _routed(sql)
    assert "PIVOT" in str(refused.value) and said in str(refused.value), refused.value


@pytest.mark.asyncio
async def test_a_pivot_statement_of_its_own_is_refused_as_no_served_statement(model):
    """``PIVOT t ON c USING ...`` is no item of FROM (REQ-2474 rule 1): it is a statement that is
    neither a query nor a write, refused with the one message of REQ-264."""
    from provisa.compiler.served_statements import NOT_SERVED, StatementNotServed

    with pytest.raises(StatementNotServed) as refused:
        await _routed("PIVOT entities.book ON key_space USING MAX(value)")
    assert str(refused.value) == NOT_SERVED


def test_governance_refuses_one_it_is_handed(model):
    """The last place that could drop one: a tree that came past the rewrite."""
    from provisa.compiler.pivot import PivotRefused
    from provisa.compiler.stage2 import GovernanceContext, govern
    from tests.sql_text import statement_tree

    with pytest.raises(PivotRefused, match="PIVOT"):
        govern(statement_tree(_SCENARIO), GovernanceContext())


def test_the_text_of_a_statement_keeps_its_pivot():
    from tests.sql_text import statement_tree

    tree = statement_tree(_SCENARIO)
    assert statement_tree(tree.sql(dialect="postgres")) == tree


# --- what else reads a statement -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_metric_is_pivoted_through_a_subquery_and_refused_without_one(model):
    from provisa.core.models import Metric

    model.metrics = {
        "sold": Metric(name="sold", expression="SUM(sales.amt)", visible_to=["analyst"])
    }
    clause = 'PIVOT (MAX(value) FOR prod IN ("tea", "jam")) AS g'
    short = f"SELECT * FROM (SELECT prod, value FROM metrics.sold) AS s {clause}"
    assert await _answer(short) == (["tea", "jam"], [(12, 5)])
    with pytest.raises(ValueError, match="metrics.sold: a PIVOT"):
        await _routed(f"SELECT * FROM metrics.sold {clause}")


@pytest.mark.parametrize(
    "clause", ['PIVOT (MAX(value) FOR k IN ("a")) AS g', 'UNPIVOT (v FOR k IN ("a")) AS g']
)
def test_a_root_field_and_cypher_have_no_form_for_one(clause):
    from provisa.compiler.sql_to_api import NoEquivalent, _refuse_shape
    from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher
    from tests.sql_text import statement_tree
    from tests.unit.test_sql_to_cypher import _make_simple_ctx_and_label_map

    sql = f"SELECT * FROM entities.people {clause}"
    with pytest.raises(NoEquivalent) as refused:
        _refuse_shape(statement_tree(sql))
    assert refused.value.clause == clause.split()[0]
    ctx, label_map = _make_simple_ctx_and_label_map()
    plain = 'SELECT "g"."name" FROM "public"."persons" "g"'
    assert semantic_sql_to_cypher(plain, label_map, ctx) is not None
    pivoted = f'SELECT "g"."name" FROM "public"."persons" {clause}'
    assert semantic_sql_to_cypher(pivoted, label_map, ctx) is None


def test_a_generated_pivot_is_judged_as_the_sql_it_stands_for(model):
    """The SQL assistant's checks read the columns a PIVOT makes as columns."""
    from provisa.api.data.endpoint_dev import _check_columns_exist, _check_qualifier_binding
    from provisa.compiler.pivot import rewrite, served_columns
    from provisa.nl.sql_group_by import check_group_by_semantics
    from provisa.api.role_surface import role_surface
    from provisa.pgwire.governed_plan import role_governance
    from tests.sql_text import statement_tree

    tree = statement_tree(
        "SELECT g.email FROM entities.customer__values "
        'PIVOT (MAX(value) FOR key_space IN ("email")) AS g LIMIT 100'
    )
    assert rewrite(
        tree, served_columns(role_governance(model, role_surface(model, "analyst"), "analyst"))
    )
    assert _check_qualifier_binding(tree) is None
    columns = {"hub_key", "key_space", "value", "yr"}
    assert _check_columns_exist(tree, {"customer__values": columns}) is None
    assert check_group_by_semantics(tree) is None


# --- a view's definition --------------------------------------------------------------------------

_DEFINED = 'SELECT hub_key, email FROM entities.customer__values PIVOT (MAX(value) FOR key_space IN ("email")) AS g'


def _config(view_sql: str):
    from provisa.core.config_loader import parse_config_dict

    def table(name: str, columns: list[tuple[str, str]], **more) -> dict:
        return {
            "source_id": "pg",
            "domain_id": "entities",
            "schema": "entities",
            "table": name,
            "columns": [
                {"name": c, "data_type": kind, "visible_to": ["analyst"]} for c, kind in columns
            ],
            **more,
        }

    return parse_config_dict(
        {
            "sources": [
                {"id": "pg", "type": "postgresql", "host": "h", "database": "d", "username": "u"}
            ],
            "domains": [{"id": "entities"}],
            "roles": [
                {
                    "id": "analyst",
                    "description": "Reads the model",
                    "capabilities": [],
                    "domain_access": ["entities"],
                }
            ],
            "tables": [
                table("customer__values", _TABLES[(VALUES, "customer__values")][0]),
                table(
                    "contacts", [("hub_key", "integer"), ("email", "varchar")], view_sql=view_sql
                ),
            ],
        }
    )


def test_a_configured_view_is_loaded_as_the_sql_its_pivot_stands_for():
    from provisa.core.config_loader import _expand_view_metrics

    config = _config(_DEFINED)
    _expand_view_metrics(config)
    stored = config.tables[1].view_sql
    assert stored is not None and "PIVOT" not in stored
    assert "GROUP BY" in stored and "THEN" in stored
    plain = _config("SELECT hub_key FROM entities.customer__values")
    _expand_view_metrics(plain)
    assert plain.tables[1].view_sql == "SELECT hub_key FROM entities.customer__values"


def test_a_configured_view_whose_pivot_lists_no_values_is_refused():
    from provisa.compiler.pivot import PivotRefused
    from provisa.core.config_loader import _expand_view_metrics

    with pytest.raises(PivotRefused, match="values must be listed"):
        _expand_view_metrics(_config(_DEFINED.replace('"email")', "ANY)")))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "defined",
    [
        _DEFINED,
        'SELECT * FROM entities.sales PIVOT (SUM(amount) FOR product IN ("tea", "jam")) AS g',
        'SELECT * FROM entities.visits PIVOT (SUM(n) FOR kind IN ("web", "app")) AS g',
        'SELECT * FROM entities.visits PIVOT (SUM(n) FOR user_id IN ("10", "20")) AS g',
    ],
)
async def test_a_saved_view_holds_the_sql_its_pivot_stands_for(monkeypatch, defined):
    """The step both a registration and an edit take before any other reads the definition."""
    from types import SimpleNamespace

    from provisa.api.admin._table_ops import write_out_pivots
    from provisa.core.repositories import table as table_repo

    rows = _model(monkeypatch, "unrestricted").tables
    monkeypatch.setattr(table_repo, "list_all", AsyncMock(return_value=rows))

    class _Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_exc):
            return None

    saved = SimpleNamespace(view_sql=defined, table_name="contacts")
    assert await write_out_pivots(_Pool(), saved) is None
    assert "PIVOT" not in saved.view_sql
    assert await _answer(saved.view_sql) == await _answer(defined)

    refused = SimpleNamespace(view_sql=_DEFINED.replace('"email")', "ANY)"), table_name="contacts")
    result = await write_out_pivots(_Pool(), refused)
    assert result is not None and not result.success
    assert result.code == "schema.view_pivot_refused"
    assert "values must be listed" in result.message
