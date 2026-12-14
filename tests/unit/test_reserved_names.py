# Copyright (c) 2026 Kenneth Stott
# Canary: f1c32b80-ef03-4fcf-8833-9651489bb039
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Names beginning with ``_provisa_`` are Provisa's own (REQ-266): a statement a role sends that
gives a relation, a column, a CTE or an output one is refused naming it, and so is the registration
of a table or a column under one. A name a role may give -- the relation's own alias, a name its
row rule uses -- never moves a row rule or a column off the table's, on DuckDB or ClickHouse."""

# Requirements: REQ-266, REQ-039, REQ-040

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest
from pydantic import ValidationError

from provisa.api import stats_commands
from provisa.api.admin.schema_helpers import table_domain_refusal
from provisa.api.data import mutations
from provisa.compiler import temp_tables
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.core import domain_policy
from provisa.core.models import Column, DatasetColumn, Table
from provisa.transpiler import transpile
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_governed_relation_source_name import (
    _DUCKDB,
    _MASK,
    _on_clickhouse,
    _physical,
    clickhouse,  # noqa: F401 -- the fixture
)

_SPELLINGS = [
    "_provisa_source",
    "_PROVISA_SOURCE",
    "_Provisa_Source",
    "_provisa_anything",
    "_provısa_source",  # an upper-case fold takes the dotless i for I
    "_proviſa_source",  # and the long s for S
    "＿provisa_source",  # SQL Server tells no width apart
    "_provisá_source",  # MySQL tells no accent apart
]


@pytest.mark.parametrize("name", _SPELLINGS)
def test_the_prefix_is_reserved_in_every_spelling_an_engine_reads_alike(name):
    assert domain_policy.reserved_name(name)


@pytest.mark.parametrize("name", ["provisa_source", "__provisa_row", "_provisa", "x_provisa_", ""])
def test_another_name_is_not_reserved(name):
    assert not domain_policy.reserved_name(name)


# -- a role's statement ---------------------------------------------------------------------------

_REFUSED = [
    # the column alias list that moved the row rule to a struct's field
    "SELECT * FROM s.trips AS t(a, b, _provisa_source)",
    "SELECT t.a, t.b FROM s.trips AS t(a, b, _provisa_source)",
    "SELECT t._provisa_source, t.b FROM s.trips AS t(_provisa_source, b)",
    *(f'SELECT t.a FROM s.trips AS t(a, b, "{name}")' for name in _SPELLINGS),
    "SELECT t.a FROM s.trips AS t(a, b, _PROVISA_SOURCE)",
    # a relation's alias
    "SELECT _provisa_source.id, _provisa_source.fare FROM s.trips _provisa_source",
    'SELECT "_Provisa_Source".id FROM s.trips "_Provisa_Source"',
    "SELECT q.id FROM (SELECT _provisa_v.id FROM s.trips _provisa_v) q",
    "SELECT x.id FROM s.trips x JOIN s.zones _provisa_source ON x.id = _provisa_source.id"
    " WHERE _provisa_source.id = 5",
    "SELECT _provisa_source.id, (SELECT count(*) FROM s.trips x) AS n FROM s.zones _provisa_source",
    "SELECT z.name FROM s.zones z WHERE EXISTS"
    " (SELECT 1 FROM s.trips _provisa_source WHERE _provisa_source.id = z.id)",
    # a qualifier and a column that name nothing of the statement's
    "SELECT _provisa_source.id FROM s.trips x",
    "SELECT x._provisa_source FROM s.trips x",
    # a CTE, an output, a nested output, a relation
    "WITH _provisa_source AS (SELECT 99 AS fare, 7 AS id) SELECT t.id FROM s.trips t, _provisa_source",
    "SELECT t.id AS _provisa_source FROM s.trips t",
    "SELECT q.id FROM (SELECT t.fare AS _provisa_source, t.id FROM s.trips t) q",
    "SELECT * FROM _provisa_log",
    "SELECT w.id FROM (VALUES (1)) AS w(id) UNION ALL SELECT v._provisa_x FROM (VALUES (1)) AS v(_provisa_x)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", _REFUSED)
async def test_a_statement_giving_a_reserved_name_is_refused_naming_it(monkeypatch, sql):
    with pytest.raises(GovernanceRefused) as refused:
        await _physical(monkeypatch, sql, rule="fare > 10")
    said = [v.message for v in refused.value.violations if v.code == "V008"]
    assert said and all("names beginning with _provisa_ are Provisa's own" in m for m in said)


@pytest.mark.asyncio
async def test_a_reserved_name_in_a_value_is_no_name(monkeypatch):
    await _physical(monkeypatch, "SELECT t.id, '_provisa_source' AS note FROM s.trips t")


def test_the_names_provisa_gives_around_a_statement_it_sends_the_pipeline_are_not_reserved():
    for name in (stats_commands._STATS_ALIAS, mutations._JOIN_KEY):
        assert not domain_policy.reserved_name(name)


# -- a name a role may give -------------------------------------------------------------------------

_ZONE_B = "EXISTS (SELECT 1 FROM s.zones WHERE zones.id = trips.id AND zones.name = 'b')"
_TRIPS_ALIAS = "EXISTS (SELECT 1 FROM s.zones Trips WHERE trips.name = 'b' AND trips.id = 2)"
_CORRELATED = "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = trips.id AND z.name = 'b')"
# (statement, row rule, the first two columns of its rows); the third column is a struct of the
# table's the role reads.
_GIVEN = [
    ("SELECT * FROM s.trips AS t(a, b, t)", "fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS t(a, b, T)", "fare > 10", [(2, 20)]),
    ('SELECT * FROM s.trips AS t(a, b, "T")', "fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS part(a, b, part)", "fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS t(a, b, trips)", "trips.fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS t(a, b, s)", "s.trips.fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS t(fare, id, x)", "fare > 10", [(2, 20)]),
    ("SELECT * FROM s.trips AS t(a, b, zones)", _ZONE_B, [(2, 20)]),
    ("SELECT * FROM s.trips AS t(a, b, z)", _CORRELATED, [(2, 20)]),
    ("SELECT * FROM s.trips t ORDER BY 1", _TRIPS_ALIAS, [(1, 10), (2, 20)]),
]


@pytest.fixture
def struct_read(monkeypatch):
    """``part``, a struct whose fields are named as the table's columns, is the role's to read."""
    monkeypatch.setitem(
        source._REGISTERED,
        "trips",
        [("id", "integer"), ("fare", "integer"), ("part", "json"), ("held", "json")],
    )


@pytest.mark.asyncio
async def test_clickhouse_tests_the_row_rule_on_the_tables_columns(
    monkeypatch,
    struct_read,
    clickhouse,  # noqa: F811
):
    read = {}
    for sql, rule, _rows in _GIVEN:
        lines = _on_clickhouse(clickhouse, await _physical(monkeypatch, sql, rule))
        read[sql] = [tuple(int(v) for v in line.split("\t")[:2]) for line in lines]
    assert read == {sql: rows for sql, _rule, rows in _GIVEN}
    masked = await _physical(
        monkeypatch, "SELECT * FROM s.trips AS t(a, b, t) ORDER BY 1", mask=_MASK
    )
    lines = _on_clickhouse(clickhouse, masked)
    assert [line.split("\t")[:2] for line in lines] == [["1", "\\N"], ["2", "\\N"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "rule", "rows"), _GIVEN)
async def test_duckdb_tests_the_row_rule_on_the_tables_columns(
    monkeypatch, struct_read, sql, rule, rows
):
    physical = await _physical(monkeypatch, sql, rule)
    text = transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert [row[:2] for row in con.execute(text).fetchall()] == rows


# -- registration -----------------------------------------------------------------------------------

_CODE = domain_policy.ReservedPrefixName.code


@pytest.fixture(autouse=True)
def _inert_policy():
    domain_policy.reset()
    yield
    domain_policy.reset()


def _fields(**given) -> dict:
    return {
        "source_id": "s",
        "domain_id": "d",
        "schema_name": "public",
        "table_name": "trips",
        "columns": [Column(name="id", visible_to=["analyst"])],
        **given,
    }


@pytest.mark.parametrize("name", [*_SPELLINGS, "_provisaSource"])
def test_a_table_or_column_is_not_registered_under_a_reserved_name(name):
    for given in ({"table_name": name}, {"alias": name}):
        with pytest.raises(ValidationError, match="names beginning with _provisa_"):
            Table(**_fields(**given))
    for given in ({"name": name}, {"name": "fare", "alias": name}):
        with pytest.raises(ValidationError, match="names beginning with _provisa_"):
            Column(visible_to=["analyst"], **given)
        with pytest.raises(ValidationError, match="names beginning with _provisa_"):
            DatasetColumn(type="integer", **given)


def test_the_admin_api_answers_the_refusal_with_its_code():
    plain = SimpleNamespace(name="id", alias=None)
    own = SimpleNamespace(name="_provisa_source", alias=None)
    for refused in (
        table_domain_refusal("d", "_provisa_source"),
        table_domain_refusal("d", "trips", "_provisa_source"),
        table_domain_refusal("d", "trips", None, [plain, own]),
        table_domain_refusal(
            "d", "trips", None, [SimpleNamespace(name="x", alias="_provisa_source")]
        ),
    ):
        assert refused is not None
        assert (refused.code, refused.params) == (_CODE, {"table": "_provisa_source"})
    assert table_domain_refusal("d", "trips", None, [plain]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "given",
    [
        {"table_name": "_provisa_source"},
        {"alias": "_provisa_source"},
        {"columns": [Column.model_construct(name="_provisa_source", alias=None)]},
        {"columns": [Column.model_construct(name="x", alias="_provisa_source")]},
    ],
)
async def test_the_repository_write_refuses_it(given):
    from provisa.core.repositories import table as table_repo

    with pytest.raises(domain_policy.ReservedPrefixName):
        await table_repo.upsert(MagicMock(), Table.model_construct(**_fields(**given)))


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TEMPORARY TABLE _provisa_source (id int)",
        'CREATE TEMP TABLE "_PROVISA_SOURCE" AS SELECT 1 AS id',
        "CREATE TEMPORARY TABLE t (id int, _provisa_source int)",
    ],
)
def test_a_temporary_table_is_not_made_under_a_reserved_name(sql):
    token = temp_tables.bind(temp_tables.TempSession())
    try:
        with pytest.raises(domain_policy.ReservedPrefixName):
            temp_tables.action_of(sql)
    finally:
        temp_tables.unbind(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(("table", "column"), [("_provisa_source", "id"), ("t", "_provisa_source")])
async def test_a_clients_ingest_or_graph_lands_no_table_under_a_reserved_name(table, column):
    """A Flight SQL ingest and a session's graph land the tables the client names this way."""
    from provisa.pgwire import temp_exec

    session = temp_tables.TempSession()
    with pytest.raises(domain_policy.ReservedPrefixName):
        await temp_exec.reland(MagicMock(), session, table, [(column, "integer")], [])
    with pytest.raises(domain_policy.ReservedPrefixName):
        await temp_exec.alter(
            session, "t", [("add", "_provisa_source", "integer")], [], MagicMock()
        )
    assert not session.tables


def _with_view(monkeypatch, body: str, rule: str | None):
    """The state with a view, ``s.cheap``, that has a row rule of its own."""
    state = source._served(None, None)
    analyst = state.contexts["analyst"]
    analyst.tables["cheap"] = TableMeta(
        table_id=3,
        field_name="cheap",
        type_name="Cheap",
        source_id="pg",
        catalog_name="pg",
        schema_name="s",
        table_name="cheap",
        domain_id="s",
    )
    state.tables.append(
        {
            "id": 3,
            "source_id": "pg",
            "schema_name": "s",
            "table_name": "cheap",
            "domain_id": "s",
            "columns": [
                {"column_name": c, "data_type": "integer", "visible_to": ["analyst"]}
                for c in ("id", "fare")
            ],
        }
    )
    state.view_sql_map = {"pg.s.cheap": body}
    state.role_build_inputs = {"withdrawn_tables": []}
    if rule is not None:
        state.rls_contexts["analyst"] = RLSContext(rules={3: as_rule(rule)})
    monkeypatch.setattr(source.app_mod, "state", state, raising=False)


@pytest.mark.asyncio
async def test_a_view_under_its_own_row_rule_is_read(monkeypatch):
    """Its rules stand in the statement, under governance's names, before it is validated."""
    _with_view(monkeypatch, "SELECT id, fare FROM pg.s.trips", "fare < 15")
    governed = await source._pipeline.govern_statement("SELECT c.id FROM s.cheap c", "analyst")
    physical = source.lowered_to_physical(governed.tree.copy(), governed.ctx)
    db = duckdb.connect()
    db.execute("ATTACH ':memory:' AS pg")
    db.execute("USE pg")
    db.execute(source._DUCKDB)
    assert db.execute(transpile.transpile(physical, "duckdb", generated=False)).fetchall() == [(1,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [None, "fare < 15"])
async def test_a_view_whose_own_sql_gives_a_reserved_name_is_refused(monkeypatch, rule):
    _with_view(
        monkeypatch,
        "SELECT _provisa_source.id, _provisa_source.fare FROM pg.s.trips _provisa_source",
        rule,
    )
    with pytest.raises(GovernanceRefused) as refused:
        await source._pipeline.govern_statement("SELECT c.id FROM s.cheap c", "analyst")
    assert any(v.code == "V008" for v in refused.value.violations)


def test_a_view_is_not_registered_whose_sql_gives_a_reserved_name():
    view = {**_fields(), "source_id": "__provisa__", "materialize": True}
    for sql in (
        "SELECT _provisa_source.id FROM s.trips _provisa_source",
        'SELECT t.id FROM s.trips AS t(a, "_PROVISA_SOURCE")',
    ):
        with pytest.raises(ValidationError, match="is reserved"):
            Table(**view, view_sql=sql)
    Table(**view, view_sql="SELECT t.id FROM s.trips t WHERE t.name = '_provisa_source'")


@pytest.mark.asyncio
async def test_a_comment_does_not_make_a_name_provisas_own(monkeypatch):
    """A parse takes node metadata from a comment."""
    monkeypatch.setattr(source.app_mod, "state", source._served(None, None), raising=False)
    with pytest.raises(GovernanceRefused):
        await source._pipeline.govern_statement(
            "SELECT t.id AS _provisa_x /* sqlglot.meta provisa_own */ FROM s.trips t", "analyst"
        )
