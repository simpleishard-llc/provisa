# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e19c3-82da-4f05-a6b1-93c5d07e2f48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each column a statement or a view's body names is bound once (REQ-039): a column published under
the name of another table's column, one read beside a relation of the same alias, and a field of a
structured column each answer the column the statement names. Read by rows on DuckDB and
PostgreSQL, and through a registered view as a SQL client reads it."""

# Requirements: REQ-039, REQ-040, REQ-2204

from __future__ import annotations

import uuid

import duckdb
import psycopg
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler import stage2
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.name_binding import NameNotBound
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import PLAIN, MemberReads, RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_validator import validate_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.cypher.parser import parse_cypher
from provisa.fakes import digest
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.security.masking import MaskingRule, MaskType
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import (
    Grounding,
    build_vocabulary,
    column_iri,
    column_types_of,
    edge_iri,
)
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_cte_shadows_table import _col, _meta, _routed, _table
from tests.unit.test_governed_sql_engine_internals import _state
from tests.unit.test_sparql_open_pattern_rights import public_url  # noqa: F401

pytestmark = pytest.mark.unit

#: ``dept.title`` is published as ``region`` and ``dept.region`` as ``label``: names ``emp`` has too.
_DDL = """
CREATE SCHEMA s;
CREATE TABLE s.dept(id INT, title VARCHAR, region VARCHAR, addr {addr});
CREATE TABLE s.emp(id INT, region VARCHAR, label VARCHAR, addr {addr});
INSERT INTO s.dept VALUES (1, 'D-title', 'D-region', {dept});
INSERT INTO s.emp VALUES (1, 'E-region', 'E-label', {emp});
CREATE TABLE s.place(id INT, title VARCHAR, region VARCHAR, code VARCHAR);
CREATE TABLE s.trip(id INT, region VARCHAR);
INSERT INTO s.place VALUES (1, 'west', 'east', 'c1'), (2, 'east', 'west', 'c2');
INSERT INTO s.trip VALUES (1, 'east'), (2, 'west');
CREATE TABLE s.person(id INT, town VARCHAR, home_city VARCHAR);
INSERT INTO s.person VALUES (1, 'P-town', 'P-city');
"""


def _gov() -> GovernanceContext:
    gov = GovernanceContext(role_id="analyst")
    gov.table_map = {"s.emp": 1, "s.dept": 2}
    gov.all_columns = {
        1: [("id", "integer"), ("region", "varchar"), ("label", "varchar"), ("addr", "json")],
        2: [("id", "integer"), ("title", "varchar"), ("region", "varchar"), ("addr", "json")],
    }
    gov.visible_columns = {1: None, 2: None}
    gov.published = {2: {"label": "region"}}
    gov.published_name = {(2, "title"): "region", (2, "region"): "label"}
    return gov


@pytest.fixture(scope="module")
def on_duckdb():
    con = duckdb.connect()
    con.execute(
        _DDL.format(
            addr="STRUCT(city VARCHAR)", dept="{'city': 'D-city'}", emp="{'city': 'E-city'}"
        )
    )
    yield lambda sql: con.execute(
        sqlglot.transpile(sql, read="postgres", write="duckdb")[0]
    ).fetchall()
    con.close()


@pytest.fixture(scope="module")
def on_postgres(embedded_postgres):
    name = f"bound_{uuid.uuid4().hex[:8]}"
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
    with psycopg.connect(f"{at} dbname={name}", autocommit=True) as con:
        con.execute("CREATE TYPE place AS (city VARCHAR)")
        con.execute(  # pyright: ignore[reportCallIssue]
            _DDL.format(addr="place", dept="ROW('D-city')", emp="ROW('E-city')")  # pyright: ignore[reportArgumentType]
        )
        yield lambda sql: con.execute(sql).fetchall()


@pytest.fixture(params=["on_duckdb", "on_postgres"])
def rows(request):
    return request.getfixturevalue(request.param)


_ANSWERS = [
    # a column renamed to its published name, read inside a table with a column of that name
    (
        "SELECT (SELECT title FROM s.emp e WHERE e.region IS NOT NULL LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    ("SELECT x.id FROM s.dept x WHERE EXISTS (SELECT 1 FROM s.emp e WHERE title = e.region)", []),
    ("SELECT title FROM s.dept, s.emp WHERE emp.region IS NOT NULL", [("D-title",)]),
    # the nearer relation goes by the same alias
    (
        "SELECT (SELECT title FROM s.emp x WHERE x.region IS NOT NULL LIMIT 1) AS a, x.label "
        "FROM s.dept x",
        [("D-title", "D-region")],
    ),
    # a derived table sees the query around it, not the items beside it
    (
        "SELECT (SELECT q.a FROM s.emp x, (SELECT x.region AS a) q LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    (
        "SELECT (SELECT q.a FROM s.emp e, (SELECT region AS a) q LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    # a nearer derived table's or CTE's own column
    ("SELECT (SELECT title FROM (SELECT 'own' AS title) q) AS a FROM s.dept x", [("own",)]),
    (
        "WITH c AS (SELECT 'own' AS title) SELECT (SELECT title FROM c) AS a FROM s.dept x",
        [("own",)],
    ),
    (
        "SELECT (SELECT title FROM (SELECT 1 AS title) q(k)) AS a FROM s.dept x",
        [("D-title",)],
    ),
    (
        "SELECT (SELECT title FROM unnest(ARRAY['own']) AS title) AS a FROM s.dept x",
        [("own",)],
    ),
    # an ORDER BY key names an output first
    ("SELECT -id AS title FROM (SELECT 1 AS id) q ORDER BY title", [(-1,)]),
    # the column merged by an outer join is neither side's own
    (
        "SELECT region FROM s.emp e FULL JOIN s.dept x USING (region) ORDER BY region",
        [("D-title",), ("E-region",)],
    ),
    ("SELECT title FROM s.emp e FULL JOIN s.dept x USING (region)", [("D-title",), (None,)]),
]

_FIELDS = [
    ("SELECT x.addr.city FROM s.emp x", [("E-city",)]),
    ("SELECT x.addr.city FROM s.emp x WHERE x.addr IS NOT NULL", [("E-city",)]),
    ("SELECT (x.addr).city FROM s.emp x", [("E-city",)]),
    ("SELECT addr.city FROM s.emp x", [("E-city",)]),
    ("SELECT emp.addr.city FROM s.emp", [("E-city",)]),
    ("SELECT s.emp.addr.city FROM s.emp", [("E-city",)]),
    ("SELECT x.id FROM s.emp x WHERE x.addr.city = 'E-city'", [(1,)]),
    (
        "SELECT x.addr.city AS a, y.addr.city AS b FROM s.emp x JOIN s.dept y ON x.id = y.id",
        [("E-city", "D-city")],
    ),
    ("SELECT x.d.city FROM s.emp x(a, b, c, d)", [("E-city",)]),
    # a table's name is read before a column's
    (
        "SELECT (SELECT addr.region FROM s.emp x LIMIT 1) AS a FROM s.dept addr",
        [("D-title",)],
    ),
]


@pytest.mark.parametrize("sql, expected", _ANSWERS + _FIELDS)
@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
def test_each_name_answers_the_column_it_names(rows, sql, expected, in_a_view):
    said = f'SELECT * FROM ({sql}) AS "{VIEW_MARK}v"' if in_a_view else sql
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="postgres"), _gov())
    assert sorted(rows(governed), key=repr) == sorted(expected, key=repr)


def _faked(gov: GovernanceContext) -> None:
    gov.masking_rules[(1, "region")] = (
        MaskingRule(MaskType.fake, fake="categories((a, b))"),
        "varchar",
    )
    stage2._bind_fakes(gov)


def _read_by_two_members(gov: GovernanceContext) -> None:
    gov.rls_rules = {1: as_rule("id = 1 OR id = 2")}
    gov.member_reads = {
        1: MemberReads(
            flags=(as_rule("id = 1"), as_rule("id = 2")),
            columns={name: ((PLAIN, None, kind),) * 2 for name, kind in gov.all_columns[1]},
        )
    }


@pytest.mark.parametrize("rule", [_faked, _read_by_two_members])
@pytest.mark.parametrize("engine", ["on_duckdb", "on_postgres"])
def test_a_field_is_read_through_a_table_with_its_own_rules(engine, rule, request, monkeypatch):
    monkeypatch.setattr(digest, "_key", b"k" * 32)
    gov = _gov()
    rule(gov)
    governed = stage2.apply_governance(
        sqlglot.parse_one("SELECT x.addr.city FROM s.emp x", read="postgres"), gov
    )
    assert request.getfixturevalue(engine)(governed) == [("E-city",)]


def test_two_items_of_one_name_in_one_from_are_refused():
    """As PostgreSQL refuses them (REQ-2204), whichever of them has the column."""
    with pytest.raises(NameNotBound, match=r"\[V006\] 'x' names more than one relation"):
        stage2.apply_governance(
            sqlglot.parse_one(
                "SELECT x.id, x.title FROM (SELECT 1 AS k) x, s.dept x", read="postgres"
            ),
            _gov(),
        )


def test_a_field_keeps_its_name_in_the_answer():
    governed = stage2.governed_tree(
        sqlglot.parse_one("SELECT x.addr.city FROM s.emp x", read="postgres"), _gov()
    )
    assert governed.named_selects == ["city"]


# --- every name a relation exposes is its own ----------------------------------------------------------

_ROLE = {
    "id": "analyst",
    "capabilities": ["query_development", "full_results"],
    "domain_access": ["*"],
}
_BASE = "https://example.test"
_IDS = {"place": 1, "trip": 2, "person": 3}
_COLUMNS = {
    "place": ("id", "title", "region", "code"),
    "trip": ("id", "region"),
    "person": ("id", "town", "home_city"),
}
#: ``place.title`` is published as ``region``, and ``place.region`` as ``label``.
_SWAPPED = {("place", "title"): "region", ("place", "region"): "label"}
_TRIP_PLACE = {
    "id": 1,
    "source_table_id": 2,
    "target_table_id": 1,
    "source_column": "region",
    "target_column": "region",
    "cardinality": "many-to-one",
    "alias": "IN_PLACE",
}


class _Served:
    """``place``, ``trip`` and ``person`` as a role is served them: every column but the
    ``withheld`` ones, published under ``aliases``."""

    def __init__(self, aliases, withheld=()):
        self.tables = [
            {
                "id": tid,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "s",
                "table_name": name,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
                "enable_aggregates": True,
                "columns": [
                    {
                        "column_name": c,
                        "visible_to": ["owner" if (name, c) in withheld else "analyst"],
                        "is_primary_key": c == "id",
                        **({"alias": aliases[(name, c)]} if (name, c) in aliases else {}),
                    }
                    for c in _COLUMNS[name]
                ],
            }
            for name, tid in _IDS.items()
        ]
        si = SchemaInput(
            tables=self.tables,
            relationships=[_TRIP_PLACE],
            column_types={
                tid: [
                    ColumnMetadata(
                        column_name=c,
                        data_type="integer" if c == "id" else "varchar",
                        is_nullable=True,
                    )
                    for c in _COLUMNS[name]
                ]
                for name, tid in _IDS.items()
            },
            naming_rules=[],
            role=_ROLE,
            domains=[{"id": "d", "description": "D"}],
        )
        self.schema = generate_schema(si)
        self.ctx = build_context(si)
        self.gov = stage2.build_governance_context(
            "analyst", RLSContext(rules={}), {}, self.ctx, self.tables, _ROLE, [_TRIP_PLACE]
        )

    def governed(self, tree):
        for table in tree.find_all(sqlglot.exp.Table):
            table.set("catalog", None)  # the engines here hold one catalog
        return stage2.apply_governance(tree, self.gov)

    def graphql(self, query):
        (compiled,) = compile_query(parse_query(self.schema, query, ctx=self.ctx), self.ctx)
        tree = sqlglot.parse_one(compiled.sql, read="postgres")
        return self.governed(
            tree.transform(
                lambda n: (
                    sqlglot.exp.convert(compiled.params[int(n.name) - 1])
                    if isinstance(n, sqlglot.exp.Parameter)
                    else n
                )
            )
        )

    @property
    def graph(self):
        return CypherLabelMap.from_schema(self.ctx, ["*"], all_tables=self.tables)

    def _of_graph(self, statement):
        text = cypher_to_sql(statement, self.graph, {})[0].sql(dialect="postgres")
        tree = sqlglot.parse_one(text, read="postgres")
        refused = validate_sql(tree, self.ctx, self.gov, _ROLE, self.tables)
        assert [v.message for v in refused] == []
        return self.governed(tree)

    def cypher(self, query):
        return self._of_graph(parse_cypher(query))

    def sparql(self, query):
        graph = self.graph
        vocab = build_vocabulary(graph, _BASE, column_types_of(graph, self.ctx), Grounding())
        return self._of_graph(compile_sparql(query, vocab, graph).ast)


@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
@pytest.mark.parametrize("withheld", [(), (("person", "town"),)], ids=["both served", "one served"])
@pytest.mark.parametrize("alias", ["home_city", "HOME_CITY"])
def test_a_column_stored_under_a_name_keeps_it(rows, alias, withheld, in_a_view):
    """``town`` is published under the name ``home_city`` is stored by, in either letter case."""
    said = "SELECT p.home_city AS a FROM s.person p"
    if in_a_view:
        said = f'SELECT * FROM ({said}) AS "{VIEW_MARK}v"'
    served = _Served({("person", "town"): alias}, withheld)
    assert rows(served.governed(sqlglot.parse_one(said, read="postgres"))) == [("P-city",)]


@pytest.mark.parametrize("withheld", [(), (("person", "town"),)], ids=["both served", "one served"])
def test_two_columns_published_alike_are_two_names(rows, withheld):
    served = _Served({("person", "town"): "place", ("person", "home_city"): "Place"}, withheld)
    names = stage2.exposed_names(served.gov, _IDS["person"])
    assert len({name.lower() for name in names.values()}) == len(names)
    said = f'SELECT p."{names["home_city"]}" AS a FROM s.person p'
    assert rows(served.governed(sqlglot.parse_one(said, read="postgres"))) == [("P-city",)]


@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
def test_a_computed_column_keeps_its_name(rows, in_a_view):
    """``dept.title``, not served, is published under the name of a computed column."""
    gov = _gov()
    gov.visible_columns = {1: None, 2: frozenset({"id", "region", "addr"})}
    gov.published = {}
    gov.published_name = {}
    gov.withheld_name = {(2, "title"): "Total"}
    gov.computed_columns = {2: [("total", sqlglot.parse_one("region || '!'", read="postgres"))]}
    said = "SELECT d.total AS a FROM s.dept d"
    if in_a_view:
        said = f'SELECT * FROM ({said}) AS "{VIEW_MARK}v"'
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="postgres"), gov)
    assert rows(governed) == [("D-region!",)]


# --- a write whose target goes by the name of one of its columns ---------------------------------------


def _writing() -> GovernanceContext:
    gov = _gov()
    operations = ("update", "delete", "insert")
    gov.can_write = True
    gov.pk_columns = {1: ["id"], 2: ["id"]}
    gov.write_ops = {t: frozenset(operations) for t in (1, 2)}
    gov.write_returns_rows = {1: True, 2: True}
    gov.write_refused_forms = {1: frozenset(), 2: frozenset()}
    gov.write_grants = {
        t: {
            o: {
                "operation": o,
                "role": "analyst",
                "columns": [c for c, _ in gov.all_columns[t]],
                "filter": None,
                "check": None,
                "presets": {},
            }
            for o in operations
        }
        for t in (1, 2)
    }
    return gov


@pytest.mark.parametrize(
    "write, left",
    [
        (
            "DELETE FROM s.emp region "
            "WHERE EXISTS (SELECT 1 FROM s.dept d WHERE d.id = region.id AND d.id = 1)",
            [],
        ),
        (
            "DELETE FROM s.emp label WHERE label.id IN (SELECT d.id FROM s.dept d WHERE d.id = 1)",
            [],
        ),
        (
            "UPDATE s.emp region SET label = 'q' "
            "WHERE region.id IN (SELECT d.id FROM s.dept d WHERE d.id = 1)",
            [(1, "q")],
        ),
        (
            "UPDATE s.emp region SET label = 'q' FROM s.dept d WHERE region.id = d.id AND d.id = 1",
            [(1, "q")],
        ),
    ],
)
@pytest.mark.parametrize("engine", ["duckdb", "postgres"])
def test_a_target_named_as_its_column_is_written(engine, write, left, embedded_postgres):
    governed = stage2.apply_governance(sqlglot.parse_one(write, read="postgres"), _writing())
    read = "SELECT id, label FROM s.emp ORDER BY id"
    if engine == "duckdb":
        con = duckdb.connect()
        con.execute(
            _DDL.format(
                addr="STRUCT(city VARCHAR)", dept="{'city': 'D-city'}", emp="{'city': 'E-city'}"
            )
        )
        con.execute(sqlglot.transpile(governed, read="postgres", write="duckdb")[0])
        assert con.execute(read).fetchall() == left
        return
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    with psycopg.connect(f"{at} dbname=postgres") as con:  # rolled back: nothing is kept
        con.execute("CREATE TYPE place AS (city VARCHAR)")
        con.execute(  # pyright: ignore[reportCallIssue]
            _DDL.format(addr="place", dept="ROW('D-city')", emp="ROW('E-city')")  # pyright: ignore[reportArgumentType]
        )
        con.execute(governed)  # pyright: ignore[reportArgumentType]
        assert con.execute(read).fetchall() == left
        con.rollback()


# --- a compiled statement names each column as it is published -----------------------------------------

_WITHHELD = [(), (("place", "title"),)]
_BY = pytest.mark.parametrize("withheld", _WITHHELD, ids=["all served", "title not served"])


@_BY
@pytest.mark.parametrize(
    "query, expected",
    [
        ('{ place(where: {label: {eq: "east"}}) { id } }', [(1,)]),
        ('{ place(where: {_not: {label: {eq: "east"}}}) { id } }', [(2,)]),
        ("{ place(order_by: {label: desc}) { id } }", [(2,), (1,)]),
        ("{ place(distinct_on: [label], order_by: {label: asc}) { id } }", [(1,), (2,)]),
        ('{ trip(where: {place: {label: {eq: "west"}}}) { id } }', [(2,)]),
        ('{ trip(where: {place: {code: {eq: "c1"}}}) { id } }', [(1,)]),
    ],
)
def test_a_compiled_clause_reads_the_published_column(rows, query, expected, withheld):
    assert rows(_Served(_SWAPPED, withheld).graphql(query)) == expected


@pytest.mark.parametrize(
    "withheld",
    [*_WITHHELD, (("place", "region"),), (("place", "title"), ("place", "region"))],
    ids=["all served", "title not served", "region not served", "neither served"],
)
def test_a_compiled_relationship_joins_on_its_own_columns(rows, withheld):
    found = rows(_Served(_SWAPPED, withheld).graphql("{ trip { id place { code } } }"))
    assert [(i, "c1" in str(p), "c2" in str(p)) for i, p in sorted(found, key=str)] == [
        (1, True, False),
        (2, False, True),
    ]


@_BY
def test_a_compiled_aggregate_reads_the_published_column(rows, withheld):
    served = _Served(_SWAPPED, withheld)
    found = rows(served.graphql("{ placeAggregate { aggregate { max { label } } } }"))
    assert "west" in str(found)
    found = rows(
        served.graphql(
            '{ placeAggregate(where: {label: {eq: "east"}}) { aggregate { max { code } } } }'
        )
    )
    assert "c1" in str(found) and "c2" not in str(found)


@_BY
@pytest.mark.parametrize(
    "query, expected",
    [
        ("MATCH (p:Place) WHERE p.label = 'east' RETURN p.code", [("c1",)]),
        ("MATCH (p:Place) RETURN p.label ORDER BY p.label", [("east",), ("west",)]),
        (
            "MATCH (t:Trip)-[:IN_PLACE]->(p:Place) RETURN t.id, p.code ORDER BY t.id",
            [(1, "c1"), (2, "c2")],
        ),
        (
            "MATCH (t:Trip)-[:IN_PLACE]->(p:Place) WHERE p.label = 'west' RETURN t.id",
            [(2,)],
        ),
        (
            "MATCH (t:Trip)-[:IN_PLACE]->(p) WITH t, p RETURN t.id, p.label ORDER BY t.id",
            [(1, "east"), (2, "west")],
        ),
        (
            "MATCH q = shortestPath((t:Trip)-[:IN_PLACE*1..2]->(p:Place)) "
            "RETURN t.id, p.code ORDER BY t.id",
            [(1, "c1"), (2, "c2")],
        ),
    ],
)
def test_a_graph_pattern_reads_the_published_column(rows, query, expected, withheld):
    assert rows(_Served(_SWAPPED, withheld).cypher(query)) == expected


@_BY
def test_a_node_holds_each_value_under_its_published_name(rows, withheld):
    found = str(rows(_Served(_SWAPPED, withheld).cypher("MATCH (n) WHERE n.code = 'c1' RETURN n")))
    assert "'label'" in found.replace('"', "'") and "east" in found
    assert ("west" in found) is (not withheld)


@_BY
@pytest.mark.usefixtures("public_url")
def test_a_triple_pattern_reads_the_published_column(rows, withheld):
    served = _Served(_SWAPPED, withheld)
    code, label = (f"<{column_iri(_BASE, 'd', 'place', c)}>" for c in ("code", "label"))
    found = rows(
        served.sparql(f"SELECT ?c WHERE {{ ?p {code} ?c ; {label} ?l FILTER(?l = 'east') }}")
    )
    assert "c1" in str(found) and "c2" not in str(found)
    key = f"<{column_iri(_BASE, 'd', 'trip', 'id')}>"
    found = rows(
        served.sparql(
            f"SELECT ?c WHERE {{ ?t {key} ?i ; <{edge_iri(_BASE, 'IN_PLACE')}> ?p . "
            f"?p {code} ?c FILTER(?i = 1) }}"
        )
    )
    assert "c1" in str(found) and "c2" not in str(found)


# --- through a registered view -------------------------------------------------------------------------

_DEPT, _EMP, _VIEW, _PERSON = 1, 2, 3, 4
_TYPES = {"id": "integer", "addr": "json"}


@pytest.fixture
def model(monkeypatch):
    """``s.dept`` and ``s.emp`` as above, a view ``s.said`` whose body a test gives, and
    ``s.person``, whose ``town``, published as ``home_city``, this role is not served."""
    st = _state(["*"])
    ctx = st.contexts["analyst"]
    tables = {_DEPT: "dept", _EMP: "emp", _VIEW: "said", _PERSON: "person"}
    ctx.tables = {n: _meta(i, n, n) for i, n in tables.items()}
    columns = {
        _DEPT: {"id": "id", "title": "region", "region": "label", "addr": "addr"},
        _EMP: {"id": "id", "region": "region", "label": "label", "addr": "addr"},
        _VIEW: {"a": "a"},
        _PERSON: {"id": "id", "home_city": "home_city"},
    }
    ctx.physical_to_sql = {(t, c): out for t, cs in columns.items() for c, out in cs.items()}
    st.tables = [
        _table(t, name, [_col(c, _TYPES.get(c, "varchar")) for c in columns[t]])
        for t, name in tables.items()
    ]
    st.tables[-1]["columns"].append(
        {**_col("town", "varchar", visible="owner"), "alias": "home_city"}
    )
    st.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    st.role_build_inputs = {"withdrawn_tables": []}
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, expected",
    [
        (
            "SELECT (SELECT title FROM s.emp e WHERE e.region IS NOT NULL LIMIT 1) AS a "
            "FROM s.dept x",
            [("D-title",)],
        ),
        (
            "SELECT (SELECT title FROM s.emp x WHERE x.region IS NOT NULL LIMIT 1) AS a "
            "FROM s.dept x",
            [("D-title",)],
        ),
        ("SELECT x.addr.city AS a FROM s.emp x", [("E-city",)]),
        ("SELECT p.home_city AS a FROM s.person p", [("P-city",)]),
    ],
)
async def test_a_registered_view_answers_the_column_its_body_names(model, body, expected):
    from provisa.transpiler import transpile as T

    model.view_sql_map = {"s.said": body}
    tree = await _routed("SELECT v.a FROM s.said AS v")
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("USE pg")
    con.execute(
        _DDL.format(
            addr="STRUCT(city VARCHAR)", dept="{'city': 'D-city'}", emp="{'city': 'E-city'}"
        )
    )
    con.execute("USE memory")
    written = T.written(T.duckdb_lowered(tree, generated=False), "duckdb")
    assert con.execute(written).fetchall() == expected
