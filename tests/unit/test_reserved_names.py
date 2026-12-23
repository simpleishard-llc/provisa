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
import sqlglot
from pydantic import ValidationError

from provisa.api import stats_commands
from provisa.api.admin.schema_helpers import table_domain_refusal
from provisa.api.data import mutations
from provisa.compiler import temp_tables
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.core import domain_policy
from provisa.core.models import (
    Column,
    ComputedColumn,
    DatasetColumn,
    Metric,
    RLSRule,
    Table,
    ViewMetricsSpec,
    WriteGrant,
)
from provisa.transpiler import transpile
from tests.unit import test_governed_relation_source_name as source
from tests.unit.rule_naming_fixture import PLAIN_NAMING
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
    "_provißa_source",  # and reads ß as s
    "_PROVI\u1e9eA_SOURCE",
]
# An engine passes over a control character; a registered name holds none, whatever it says.
_WITH_A_CONTROL_CHARACTER = ["_provisa\x01_source", "\x00_provisa_source"]


@pytest.mark.parametrize("name", [*_SPELLINGS, *_WITH_A_CONTROL_CHARACTER])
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
    *(
        f'SELECT t.a FROM s.trips AS t(a, b, "{name}")'
        for name in (*_SPELLINGS, _WITH_A_CONTROL_CHARACTER[0])
    ),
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
    for given in ({"name": name}, {"name": "fare", "alias": name}, {"name": name, "alias": name}):
        with pytest.raises(ValidationError, match="names beginning with _provisa_"):
            Column(visible_to=["analyst"], **given)
        with pytest.raises(ValidationError, match="names beginning with _provisa_"):
            DatasetColumn(type="integer", **given)


_OWN_RELATIONS = sorted(domain_policy.OWN_RELATIONS)


def test_a_source_column_of_a_reserved_name_is_registered_under_an_alias():
    """Provisa's own Neo4j export writes ``_provisa_id``; the refusal says how to register it."""
    for model, given in ((Column, {"visible_to": ["analyst"]}), (DatasetColumn, {"type": "text"})):
        with pytest.raises(ValidationError, match="set its alias"):
            model(name="_provisa_id", **given)
        for alias in ("_provisa_other", "_PROVISA_ID"):
            with pytest.raises(ValidationError, match="names beginning with _provisa_"):
                model(name="_provisa_id", alias=alias, **given)
        model(name="_provisa_id", alias="node_id", **given)
        # An engine that reads a qualifier as a column first would take it for governance's relation.
        for own in (*_OWN_RELATIONS, "_PROVISA_SOURCE", "_provisa_source_0"):
            with pytest.raises(ValidationError, match="names beginning with _provisa_"):
                model(name=own, alias="node_id", **given)


@pytest.mark.parametrize("name", ["__rule_input_s__region", "__RULE_INPUT_s__region"])
def test_a_view_output_is_not_named_as_an_input_column_a_build_keeps(name):
    """REQ-2131: a stored view's rows are filtered over the input columns its build keeps; an
    output of that name would be read for one, whether the view's SQL gives it or it comes of a
    column of a table the view reads whole."""
    view = _fields(columns=[], materialize=True)
    for sql in (
        f"SELECT s.id, 'east' AS \"{name}\" FROM s.trips s",
        f"SELECT id AS {name} FROM s.trips",
    ):
        with pytest.raises(ValidationError, match="names beginning with __rule_input_ are Provisa"):
            Table(**view, view_sql=sql)
    for given in ({"name": name}, {"name": name, "alias": "fine"}, {"name": "id", "alias": name}):
        with pytest.raises(ValidationError, match="names beginning with __rule_input_ are Provisa"):
            Column(visible_to=["analyst"], **given)


# Reserved names the code writes that a source's column never stands beside: a name that is no SQL
# identifier of a statement, and the relations of the catalog's forms, which read Provisa's own tables.
_BESIDE_NO_SOURCE_COLUMN = {
    "_provisa_attach",  # an engine connection's database
    "_provisa_comments",
    "_provisa_describe",  # around a whole statement, whose outputs are the published names
    "_provisa_index_columns",
    "_provisa_index_definitions",
    "_provisa_join_keys",  # a GraphQL variable
    "_provisa_key_definitions",
    "_provisa_listed_indexes",
    "_provisa_listed_relations",
    "_provisa_object_comments",
    "_provisa_preflight",  # a module
    "_provisa_privileges",
    "_provisa_pt_",  # a landed table's name
    "_provisa_role_privileges",
    "_provisa_role_unserved_columns",
    "_provisa_rows_",  # a nested read's parents, read under an alias: it qualifies no column
    "_provisa_sni_host",  # an attribute
    "_provisa_unserved_columns",
    "_provisa_words",  # a function of the shell completion script
}


def test_every_name_provisa_reads_a_relation_by_over_a_sources_columns_is_held():
    """A name the code comes to write is either one no source column is registered under, or is
    said here to stand beside none."""
    import re
    from pathlib import Path

    import provisa

    written: set[str] = set()
    for module in Path(provisa.__file__).parent.rglob("*.py"):
        written |= set(re.findall(r'"(_provisa_[a-z_]+)', module.read_text()))
    assert written - _BESIDE_NO_SOURCE_COLUMN == domain_policy.OWN_RELATIONS


@pytest.mark.asyncio
async def test_an_aliased_source_column_of_a_reserved_name_is_read_by_its_alias(
    monkeypatch,
    clickhouse,  # noqa: F811
):
    state = source._served("fare > 10", None)
    trips = next(t for t in state.tables if t["table_name"] == "trips")
    trips["columns"][0] |= {"column_name": "_provisa_id", "alias": "node_id"}
    state.contexts["analyst"].physical_to_sql[(1, "_provisa_id")] = "node_id"
    monkeypatch.setattr(source.app_mod, "state", state, raising=False)
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        con.execute("ALTER TABLE s.trips RENAME COLUMN id TO _provisa_id")
        for made in (
            "DROP TABLE s.trips",
            "CREATE TABLE s.trips(_provisa_id Int32, fare Int32) ENGINE = Memory",
            "INSERT INTO s.trips VALUES (1, 10), (2, 20)",
        ):
            clickhouse.query(made)
        for sql in (
            "SELECT t.node_id FROM s.trips t WHERE t.node_id > 1",
            "SELECT node_id FROM s.trips",
            "SELECT part.node_id FROM (SELECT * FROM s.trips) part",
        ):
            governed = await source._pipeline.govern_statement(sql, "analyst")
            physical = source.lowered_to_physical(governed.tree.copy(), governed.ctx)
            text = transpile.transpile(physical.copy(), "duckdb", generated=False)
            assert con.execute(text).fetchall() == [(2,)], sql
            assert _on_clickhouse(clickhouse, physical) == ["2"], sql
    with pytest.raises(GovernanceRefused, match="reserved"):
        await source._pipeline.govern_statement("SELECT t._provisa_id FROM s.trips t", "analyst")


def test_the_admin_api_answers_the_refusal_with_its_code():
    plain = SimpleNamespace(name="id", alias=None)
    own = SimpleNamespace(name="_provisa_source", alias=None)
    node = SimpleNamespace(name="_provisa_id", alias=None)
    refused = table_domain_refusal("d", "trips", None, [plain, node])
    assert refused is not None and "alias" in refused.message
    assert (refused.code, refused.params) == (
        domain_policy.ReservedSourceColumn.code,
        {"table": "_provisa_id"},
    )
    node.alias = "node_id"
    assert table_domain_refusal("d", "trips", None, [plain, node]) is None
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


# -- a predicate an administrator writes -------------------------------------------------------------

#: The correct rule admits only trip 2; under governance's own name its column would be read as the
#: row's, and every row admitted.
_RULE = (
    "EXISTS (SELECT 1 FROM s.zones _provisa_source"
    " WHERE _provisa_source.id = trips.id AND _provisa_source.name = 'b')"
)
_RESERVED = "is reserved: names beginning with _provisa_"


@pytest.mark.parametrize("spelled", ["_provisa_source", "_PROVISA_SOURCE", '"_Provißa_x"'])
def test_a_predicate_of_a_reserved_name_is_refused_when_a_configuration_is_loaded(spelled):
    predicate = f"{spelled}.fare > 10"
    with pytest.raises(ValidationError, match=_RESERVED):
        RLSRule(table_id="trips", role_id="analyst", filter=predicate, description="d")
    with pytest.raises(ValidationError, match=_RESERVED):
        RLSRule(tag="pii", role_id="analyst", filter=predicate, description="d")
    for given in ({"rows": predicate}, {"check": predicate}):
        with pytest.raises(ValidationError, match=_RESERVED):
            WriteGrant(role="analyst", operation="update", columns=["fare"], **given)
    with pytest.raises(ValidationError, match=_RESERVED):
        ComputedColumn(name="double", expression=f"{spelled} * 2")
    with pytest.raises(ValidationError, match=_RESERVED):
        Metric(name="fares", expression=f"SUM({spelled}.fare)")
    with pytest.raises(ValidationError, match=_RESERVED):
        ViewMetricsSpec(metrics=["fares"], dimensions=["trips.id"], filters=[predicate])
    with pytest.raises(ValidationError, match=_RESERVED):
        Table(**_fields(landing_filter=f"{spelled} > 10"))


def test_a_reserved_name_in_a_predicates_value_is_no_name():
    rule = "name = '_provisa_source'"
    assert RLSRule(table_id="t", role_id="a", filter=rule, description="d").filter == rule
    assert as_rule(rule).sql() == rule


def test_a_predicate_of_a_reserved_name_is_refused_when_it_is_saved():
    from provisa.compiler.rls_validate import validate_rls_predicate

    tables = source._served(None, None).tables
    assert (
        validate_rls_predicate(
            _RULE.replace("_provisa_source", "z"), tables[:1], tables, naming=PLAIN_NAMING
        )
        is None
    )
    refused = validate_rls_predicate(_RULE, tables[:1], tables, naming=PLAIN_NAMING)
    assert refused is not None and _RESERVED in refused


def test_a_checks_condition_of_a_reserved_name_is_refused():
    from provisa.dq.regulation import condition_refusal

    assert condition_refusal("fare > 10", "fare", lambda _c: True) is None
    refused = condition_refusal("_provisa_source.fare > 10", "fare", lambda _c: True)
    assert refused is not None and _RESERVED in refused


def test_a_predicate_of_a_reserved_name_is_refused_where_it_is_applied():
    """A stored rule, whatever put it there: a row rule, a tag's, an action's, a write grant's and
    an approval hook's filter are each read here."""
    from provisa.compiler.rls import _inject_where, read_rule_row
    from provisa.core import computed_columns, landing_filter

    with pytest.raises(domain_policy.ReservedPrefixName):
        as_rule(_RULE)
    with pytest.raises(domain_policy.ReservedPrefixName):
        read_rule_row({"filter_expr": _RULE, "table_id": 1})
    with pytest.raises(domain_policy.ReservedPrefixName):
        _inject_where(sqlglot.parse_one("SELECT 1 FROM s.trips"), _RULE)
    with pytest.raises(domain_policy.ReservedPrefixName):
        landing_filter.predicate(SimpleNamespace(table_name="t", landing_filter="_provisa_v > 1"))
    with pytest.raises(domain_policy.ReservedPrefixName):
        computed_columns.parsed("t", "double", "_provisa_v * 2")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql", ["SELECT t.id, t.fare FROM s.trips t", "SELECT id, fare FROM s.trips"]
)
async def test_the_same_rule_under_a_name_of_its_own_admits_its_rows(
    monkeypatch,
    clickhouse,  # noqa: F811
    sql,
):
    with pytest.raises(domain_policy.ReservedPrefixName):
        await _physical(monkeypatch, sql, _RULE)
    physical = await _physical(monkeypatch, sql, _RULE.replace("_provisa_source", "z"))
    assert _on_clickhouse(clickhouse, physical.copy()) == ["2\t20"]
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(transpile.transpile(physical, "duckdb", generated=False)).fetchall() == [
            (2, 20)
        ]


@pytest.mark.parametrize("sql", ["SELECT 'abc", 'SELECT "x', "SELECT $a$ x"])
def test_a_view_whose_sql_cannot_be_read_is_a_validation_error(sql):
    view = {**_fields(), "source_id": "__provisa__", "materialize": True}
    with pytest.raises(ValidationError, match="does not parse"):
        Table(**view, view_sql=sql)
    with pytest.raises(ValidationError, match="does not parse"):
        RLSRule(table_id="t", role_id="a", filter=sql, description="d")
