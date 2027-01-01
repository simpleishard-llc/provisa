# Copyright (c) 2026 Kenneth Stott
# Canary: 0b8e5d34-6c2f-4f17-9d6a-51e7c3a9f820
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The table of a node whose key alone is used is not read (REQ-345): only where a foreign key its
source enforces, over columns that are never null, says the row is there, and the role reads every
row of the table and nothing else of it.

Each statement goes through the compiled stage for a role, over a model of papers and venues; what
is known of the tables is read from a PostgreSQL database that holds them, and the statement is run
there as governed and as sent, and answers the same."""

# Requirements: REQ-345, REQ-2404, REQ-039, REQ-603

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from psycopg.rows import dict_row

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.params import entry_statement
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, RLSContext, as_rule
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.core import source_indexes
from provisa.core.source_indexes import Reference, SourceIndexes, TableValues
from provisa.federation.replica_address import ReplicaRoutes
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.key_only_nodes import without_key_only_nodes
from provisa.transpiler.router import Route
from tests.bound_statements import handed
from tests.role_state import RoleState
from tests.unit.test_cypher_hops_of_one_type import MV, TABLES, VENUES, model_context
from tests.unit.test_cypher_relationship_compared_directly import _translated

pytestmark = pytest.mark.unit

_DDL = """
CREATE TABLE papers (id int PRIMARY KEY, a int REFERENCES venues, b int REFERENCES venues);
CREATE TABLE mv (id int PRIMARY KEY, paper_id int NOT NULL REFERENCES papers,
                 f int NOT NULL REFERENCES venues, g int NOT NULL REFERENCES venues);
INSERT INTO venues VALUES (1, 'x'), (2, 'y'), (3, 'z');
INSERT INTO papers VALUES (10, 1, 2), (11, 1, 2), (12, 3, 3), (13, NULL, NULL);
INSERT INTO mv VALUES (91, 10, 1, 3), (92, 10, 3, 1), (93, 12, 2, 2), (94, 11, 3, 1);
"""
_VENUES = "CREATE TABLE venues (id int PRIMARY KEY, name text);"


@pytest.fixture
def source(embedded_postgres):
    name = f"key_only_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            con.execute(_VENUES + _DDL)  # pyright: ignore[reportArgumentType]
            yield con
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")  # pyright: ignore[reportArgumentType]


def _known(con) -> dict[tuple[str, str], TableValues]:
    """What is known of the tables of ``con``'s database, as the source's facts are read."""

    async def fetch(sql):
        with con.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(sql).fetchall()

    return asyncio.run(source_indexes.read_values(SimpleNamespace(fetch=fetch)))


@pytest.fixture(autouse=True)
def _org(bind_org):
    bind_org("org-a")


_ROLES = ["admin", "ruled"]
#: The tables of the model, each column of them served to both roles.
_FOR_BOTH = [
    {**table, "columns": [{**c, "visible_to": _ROLES} for c in table["columns"]]}
    for table in TABLES
]


def _state(columns: tuple[str, ...], **extra) -> RoleState:
    parts = {"rls": RLSContext.empty(), "masks": {}, **extra}
    role = {"capabilities": ["full_results"], "domain_access": ["*"]}
    context = model_context(columns)
    return RoleState(
        contexts={r: context for r in _ROLES},
        rls_contexts={"admin": parts["rls"], "ruled": parts.get("ruled", RLSContext.empty())},
        roles={r: {"id": r, **role} for r in _ROLES},
        masking_rules=parts["masks"],
        tables=_FOR_BOTH,
        source_types={"pg": "postgresql"},
        source_dialects={"pg": "postgres"},
        source_catalogs={"pg": "pg"},
        relationships=[],
        metrics={},
        federation_engine=None,
        view_sql_map={},
        security_high=False,
        role_build_inputs={"withdrawn_tables": []},
        model_stamp=1,
        tracked_webhooks={},
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        replica_routes=ReplicaRoutes(),
        source_indexes=SourceIndexes(values={"pg": parts.get("known", {})}),
        source_pools=handed(SimpleNamespace(source_ids=("pg",), has=lambda sid: sid == "pg")),
    )


def _sent(monkeypatch, columns: tuple[str, ...], query: str, known, **governance):
    """``query`` governed for the role in its source's own names, and that as it is sent there."""
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline
    from provisa.pgwire.governed_plan import ModelView

    state = _state(columns, **governance)
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    statement = entry_statement(_translated(columns, query), [])
    ran = asyncio.run(
        _pipeline._govern_compiled(
            statement, ModelView(state, "admin", statement.text), {}, sdl_joins=False
        )
    )
    governed = lowered_to_physical(ran.governed_tree.copy(), model_context(columns))
    return governed, without_key_only_nodes(governed.copy(), known)


def _reads(tree: exp.Expr) -> dict[str, int]:
    return dict(Counter(t.name for t in tree.find_all(exp.Table) if t.db))


def _answer(con, tree: exp.Expr) -> tuple[list[str], Counter]:
    cursor = con.execute(tree.sql(dialect="postgres"))
    return [d.name for d in cursor.description], Counter(map(repr, cursor.fetchall()))


# --- What is left out ------------------------------------------------------------------------------

_THREE = "MATCH (p:Papers)-[:MOVES]->(v:Venues)<-[:MOVES]-(q:Papers)-[:MOVES]->(w:Venues) RETURN {}"


@pytest.mark.parametrize(
    ("query", "reads"),
    [
        (_THREE.format("count(*) AS n"), {"mv": 3}),
        (_THREE.format("p.id, v.id, q.id, w.id"), {"mv": 3}),
        # A node something else of is read is read, and the others are not.
        (_THREE.format("p.id, w.name"), {"mv": 3, "venues": 1}),
        ("MATCH (p:Papers {id: 10})-[:MOVES]->(v:Venues) RETURN v.id", {"mv": 1}),
        ("MATCH (p:Papers {id: 10})-[:MOVES]->(v:Venues) RETURN v.id AS id ORDER BY id", {"mv": 1}),
        (
            "MATCH (p:Papers {id: 10})-[:MOVES]->(v:Venues) RETURN v.name",
            {"mv": 1, "venues": 1},
        ),
        ("MATCH (p:Papers)-[r:MOVES]->(v:Venues) RETURN type(r), labels(v)", {"mv": 1}),
        ("MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN DISTINCT v.id ORDER BY v.id", {"mv": 1}),
        ("MATCH (p:Papers)-[:MOVES]->(v:Venues) WHERE v.id > 1 RETURN p.id, count(v)", {"mv": 1}),
        # The paper is read, for one with no venue has a row; its venue is not.
        (
            "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) RETURN p.id, v.id",
            {"papers": 1, "mv": 1},
        ),
        (
            "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) RETURN p.id, v.name",
            {"papers": 1, "mv": 1, "venues": 1},
        ),
        ("MATCH (p:Papers) WHERE (p)-[:MOVES]->(:Venues) RETURN p.id", {"papers": 1, "mv": 1}),
        ("MATCH (p:Papers) WHERE NOT (p)-[:MOVES]->(:Venues) RETURN p.id", {"papers": 1, "mv": 1}),
    ],
)
def test_a_node_used_by_its_key_alone_is_not_read(source, monkeypatch, query, reads):
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source))
    assert _reads(governed) != reads or "name" in query
    assert _reads(sent) == reads, sent.sql()
    assert _answer(source, sent) == _answer(source, governed)


def test_a_hop_by_a_column_of_the_node_before_it(source, monkeypatch):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    # The column may be null: a paper with none has no venue.
    governed, sent = _sent(monkeypatch, ("a",), query, _known(source))
    assert sent == governed and _reads(sent) == {"papers": 1, "venues": 1}
    source.execute("DELETE FROM papers WHERE a IS NULL; ALTER TABLE papers ALTER a SET NOT NULL")
    governed, sent = _sent(monkeypatch, ("a",), query, _known(source))
    assert _reads(sent) == {"papers": 1}
    assert _answer(source, sent) == _answer(source, governed)


# --- What the source must say ----------------------------------------------------------------------

_DROP = "ALTER TABLE mv DROP CONSTRAINT mv_f_fkey;"
_ORPHAN = "INSERT INTO mv VALUES (99, 10, 77, 1);"
_ADD = "ALTER TABLE mv ADD CONSTRAINT mv_f_fkey FOREIGN KEY (f) REFERENCES venues"


@pytest.mark.parametrize(
    "ddl",
    [
        pytest.param(_DROP + _ORPHAN, id="no foreign key, and an orphan"),
        pytest.param(_DROP + _ORPHAN + _ADD + " NOT VALID", id="one not validated, and an orphan"),
        pytest.param("ALTER TABLE mv DISABLE TRIGGER ALL;" + _ORPHAN, id="not enforced"),
        pytest.param(
            "ALTER TABLE venues DISABLE TRIGGER ALL; DELETE FROM venues WHERE id = 3",
            id="not enforced where the venue goes",
        ),
        pytest.param(_DROP + _ADD + " DEFERRABLE", id="enforced only at the commit"),
        pytest.param(
            "ALTER TABLE mv ALTER f DROP NOT NULL; INSERT INTO mv VALUES (99, 10, NULL, 1)",
            id="a key that is null",
        ),
        pytest.param(
            "CREATE TABLE more () INHERITS (mv); INSERT INTO more VALUES (99, 10, 77, 1)",
            id="a table with rows the key does not cover",
        ),
        pytest.param(
            "CREATE TABLE more () INHERITS (venues); INSERT INTO more VALUES (1, 'x')",
            id="a venue twice, by a table that inherits",
        ),
        pytest.param(
            "ALTER TABLE venues ENABLE ROW LEVEL SECURITY", id="the source's own row rules"
        ),
        pytest.param("ALTER TABLE mv ALTER f TYPE bigint", id="a key of another type"),
        pytest.param(
            "INSERT INTO pg_subscription_rel VALUES (1, 'mv'::regclass, 'r', NULL)",
            id="written by a subscription",
        ),
    ],
)
def test_each_thing_the_source_does_not_say_keeps_the_read(source, monkeypatch, ddl):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    # Its paper's key still holds, whichever of the two it is.
    assert _reads(_sent(monkeypatch, ("f",), query, _known(source))[1]) == {"mv": 1}
    source.execute(ddl)
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source))
    assert _reads(sent)["venues"] == 1, sent.sql()
    assert _answer(source, sent) == _answer(source, governed)


def test_a_reader_the_source_does_not_let_read_the_table_is_told_of_no_key(source):
    source.execute(
        "DROP ROLE IF EXISTS key_only_reader; CREATE ROLE key_only_reader;"
        "GRANT SELECT ON mv, papers TO key_only_reader"
    )
    try:
        source.execute("SET ROLE key_only_reader")
        read = _known(source)["public", "mv"].references
    finally:
        source.execute("RESET ROLE; DROP OWNED BY key_only_reader; DROP ROLE key_only_reader")
    assert read == (Reference(("public", "papers"), (("paper_id", "id"),)),)


def test_a_key_of_several_columns_is_one(source):
    source.execute(
        "CREATE TABLE rooms (site int, no int, PRIMARY KEY (site, no));"
        "CREATE TABLE stays (id int, at_no int NOT NULL, at_site int NOT NULL, other int,"
        " FOREIGN KEY (at_site, at_no) REFERENCES rooms,"
        " FOREIGN KEY (at_site, other) REFERENCES rooms)"
    )
    assert _known(source)["public", "stays"].references == (
        Reference(("public", "rooms"), (("at_site", "site"), ("at_no", "no"))),
    )


# --- What the role reads ---------------------------------------------------------------------------


def _masked(table: int, column: str) -> dict:
    rule = MaskingRule(mask_type=MaskType.constant, value=None)
    return {(table, "admin"): {column: (rule, "integer")}}


def _members() -> RLSContext:
    rls = RLSContext.empty()
    integer = (PLAIN, None, "integer")
    rls.member_reads = {
        VENUES: MemberReads(
            flags=(as_rule("name = 'x'"), as_rule("TRUE")),
            columns={"id": (integer, (HIDDEN, None, "integer")), "name": (integer, integer)},
        )
    }
    return rls


@pytest.mark.parametrize("shown", ["name <> 'x'", "id <> 1", "TRUE", "1 = 0"])
def test_a_row_rule_on_the_node_keeps_the_read(source, monkeypatch, shown):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    rls = RLSContext(rules={VENUES: as_rule(shown)})
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source), rls=rls)
    assert _reads(sent) == {"mv": 1, "venues": 1}
    answer = _answer(source, sent)
    assert answer == _answer(source, governed)
    assert sum(answer[1].values()) == {"TRUE": 4, "1 = 0": 0}.get(shown, 3)


def test_a_mask_on_the_node_s_key_keeps_the_read_that_gives_it(source, monkeypatch):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    masks = _masked(VENUES, "id")
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source), masks=masks)
    assert _reads(sent) == {"mv": 1, "venues": 1}
    assert _answer(source, sent)[1] == Counter(
        map(repr, [(10, None), (10, None), (11, None), (12, None)])
    )


def test_a_member_that_reads_the_node_otherwise_keeps_the_read(source, monkeypatch):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source), rls=_members())
    assert _reads(sent)["venues"] >= 1
    assert _answer(source, sent) == _answer(source, governed)


def test_the_rules_of_the_table_that_holds_the_key_stay(source, monkeypatch):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    rls = RLSContext(rules={MV: as_rule("g <> 1")})
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source), rls=rls)
    assert _reads(sent) == {"mv": 1}
    assert _answer(source, sent)[1] == Counter(map(repr, [(10, 1), (12, 2)]))
    # Its key masked, the venue's own id is still what the role is given.
    governed, sent = _sent(monkeypatch, ("f",), query, _known(source), masks=_masked(MV, "f"))
    assert _reads(sent) == {"mv": 1}
    assert _answer(source, sent) == _answer(source, governed)


def _plan(state, role: str, query: str, hint: str | None = None):
    return _plan_of(state, role, entry_statement(_translated(("f",), query), []), hint)


def _plan_of(state, role: str, statement, hint: str | None = None):
    from provisa.pgwire import _pipeline

    extra = {} if hint is None else {"steward_hint": hint}
    return asyncio.run(
        _pipeline._govern_and_route_compiled(
            statement,
            role,
            state=state,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=False,
            **extra,
        )
    )


@pytest.fixture
def served(source, monkeypatch):
    """The model as served to ``admin``, who reads every venue, and to ``ruled``, who does not."""
    import provisa.api.app as app_mod

    state = _state(
        ("f",),
        known=_known(source),
        ruled=RLSContext(rules={VENUES: as_rule("name <> 'x'")}),
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    return state


def _sent_text(plan) -> str:
    """The statement the source is sent, written for its dialect (``_Plan.direct``)."""
    return plan.direct.text()


def _text_reads(text: str) -> dict[str, int]:
    return _reads(sqlglot.parse_one(text, read="postgres"))


@pytest.mark.parametrize("order", [("admin", "ruled"), ("ruled", "admin")])
def test_what_is_kept_for_one_role_never_serves_another(source, served, order):
    """The same statement, of each role in turn, and again as kept."""
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    counted = {"admin": ({"mv": 1}, 4), "ruled": ({"mv": 1, "venues": 1}, 3)}
    for role in order * 3:
        plan = _plan(served, role, query)
        assert plan.route is Route.DIRECT, plan.route_reason
        text = _sent_text(plan)
        assert (_text_reads(text), len(source.execute(text).fetchall())) == counted[role], role
        # The venues are of what the role read, for the audit and for what a change of them ends.
        assert VENUES in plan.table_ids


def test_a_foreign_key_gone_from_the_source_is_read_for_again(source, served):
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    assert _text_reads(_sent_text(_plan(served, "admin", query))) == {"mv": 1}
    source.execute(_DROP + _ORPHAN)
    held = served.source_indexes
    runtime = SimpleNamespace(source_indexes=held, served=False)
    source_indexes._put(runtime, values={"pg": _known(source)})
    served.source_indexes = runtime.source_indexes
    text = _sent_text(_plan(served, "admin", query))
    assert _text_reads(text) == {"mv": 1, "venues": 1}
    assert len(source.execute(text).fetchall()) == 4


def _both_ways(source, state, role: str, statement) -> tuple[exp.Expr, exp.Expr]:
    """``statement`` as sent for ``role`` with nothing known of the source's keys, and as sent with
    ``state``'s own; both answer the same."""
    known = state.source_indexes
    sent = sqlglot.parse_one(_sent_text(_plan_of(state, role, statement)), read="postgres")
    state.source_indexes = SourceIndexes(values={"pg": {}}, turns={"pg": 9})
    every = sqlglot.parse_one(_sent_text(_plan_of(state, role, statement)), read="postgres")
    state.source_indexes = known
    assert _answer(source, sent) == _answer(source, every), sent.sql(dialect="postgres")
    return every, sent


_HOPS = [
    "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id",
    "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN count(*) AS n",
    "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) RETURN p.id, v.id",
]


@pytest.mark.parametrize("query", _HOPS)
@pytest.mark.parametrize("served_to", [_ROLES, ["admin"]])
def test_a_key_to_a_partitioned_table_is_of_none_of_its_partitions(
    source, monkeypatch, query, served_to
):
    """The catalog holds a row per partition beside the key's own; ``venues`` is one of two."""
    import provisa.api.app as app_mod

    source.execute(
        "DROP TABLE venues CASCADE;"
        "CREATE TABLE every_venue (id int PRIMARY KEY, name text) PARTITION BY RANGE (id);"
        "CREATE TABLE venues PARTITION OF every_venue FOR VALUES FROM (0) TO (3);"
        "CREATE TABLE venues_rest PARTITION OF every_venue FOR VALUES FROM (3) TO (100);"
        "INSERT INTO every_venue VALUES (1, 'x'), (2, 'y'), (3, 'z');"
        "ALTER TABLE mv ADD FOREIGN KEY (f) REFERENCES every_venue"
    )
    known = _known(source)
    assert {r.table for r in known["public", "mv"].references} == {("public", "papers")}
    state = _state(("f",), known=known)
    state.tables = [
        {
            **table,
            "columns": [
                {**c, "visible_to": served_to}
                if (table["table_name"], c["column_name"]) == ("mv", "f")
                else c
                for c in table["columns"]
            ],
        }
        for table in _FOR_BOTH
    ]
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    statement = entry_statement(_translated(("f",), query), [])
    every, sent = _both_ways(source, state, "ruled", statement)
    assert _reads(sent)["venues"] == _reads(every)["venues"]


#: A hop within a condition ends at a node of the pattern around it, and its junction there has the
#: name of the one the node is reached by.
_CO = (
    "MATCH (p:Papers)-[:MOVES]->(v:Venues), (p)-[:MOVES]->(w:Venues), (q:Papers)-[:MOVES]->(w) "
    "WHERE {} RETURN q.id, v.id"
)


@pytest.mark.parametrize(
    "asked",
    ["NOT (q)-[:MOVES]->(v)", "(q)-[:MOVES]->(v)", "NOT EXISTS { (q)-[:MOVES]->(v) }"],
)
def test_a_node_read_beside_another_relation_of_its_junction_s_name(source, served, asked):
    statement = entry_statement(_translated(("f",), _CO.format(asked)), [])
    every, sent = _both_ways(source, served, "admin", statement)
    # The other venue, read by no such condition, is still left out.
    assert 1 <= _reads(sent)["venues"] < _reads(every)["venues"]


def test_a_junction_s_masked_key_is_not_read_of_another_junction(source, monkeypatch):
    """The junction read by ``g`` in the condition gives no ``f``."""
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) WHERE (p)-[:MOVES]->(v) RETURN v.id, p.id"
    masks = _masked(MV, "f")
    governed, sent = _sent(monkeypatch, ("f", "g"), query, _known(source), masks=masks)
    assert _answer(source, sent) == _answer(source, governed)


@pytest.mark.parametrize(
    ("within", "reads"),
    [
        ("", {"mv": 1}),
        (
            " WHERE EXISTS (SELECT 1 FROM shop.mv k WHERE k.g = v.id AND k.paper_id = 12)",
            {"mv": 2, "venues": 1},
        ),
    ],
)
def test_a_view_whose_body_holds_the_join(source, served, within, reads):
    from tests.sql_text import entry_statement as of_text

    body = f"SELECT k.id, v.id AS venue FROM shop.mv k JOIN shop.venues v ON k.f = v.id{within}"
    view = TableMeta(
        table_id=4,
        field_name="moved",
        type_name="Moved",
        source_id="__derived__",
        catalog_name="__derived__",
        schema_name="views",
        table_name="moved",
        domain_id="shop",
    )
    for role in _ROLES:
        served.contexts[role].tables["moved"] = view
        served.roles[role]["capabilities"] = ["full_results", "ignore_relationships"]
    served.tables = [
        *served.tables,
        {
            "id": 4,
            "source_id": "__derived__",
            "schema_name": "views",
            "table_name": "moved",
            "domain_id": "shop",
            "view_sql": body,
            "columns": [
                {"column_name": c, "data_type": "integer", "visible_to": _ROLES}
                for c in ("id", "venue")
            ],
        },
    ]
    served.view_sql_map = {"views.moved": body}
    statement = of_text('SELECT "id", "venue" FROM "shop"."moved"')
    every, sent = _both_ways(source, served, "admin", statement)
    assert _reads(every)["venues"] == 1 and _reads(sent) == reads, sent.sql()
    _, sent = _both_ways(source, served, "ruled", statement)  # who does not read every venue
    assert _reads(sent)["venues"] == 1


# --- The statement itself --------------------------------------------------------------------------


def _of(table: str, alias: str, *columns: str, where: str = "") -> str:
    given = ", ".join(f'"_provisa_source"."{c}" AS "{c}"' for c in columns)
    return f'(SELECT {given} FROM "public"."{table}" AS "_provisa_source" {where}) AS "{alias}"'


_K = _of("mv", "k", "id", "paper_id", "f", "g")
_V = _of("venues", "v", "id")
_P = _of("papers", "p", "id")
_ON = '"k"."f" = "v"."id"'


@pytest.mark.parametrize(
    ("sql", "reads"),
    [
        # The node first, last and between, each side of the equality, and in a WHERE.
        (f'SELECT "v"."id" FROM {_V} JOIN {_K} ON {_ON}', {"mv": 1}),
        (f'SELECT "v"."id" FROM {_K} JOIN {_V} ON "v"."id" = "k"."f"', {"mv": 1}),
        (f'SELECT "v"."id" FROM {_K} CROSS JOIN {_V} WHERE {_ON} AND "v"."id" > 1', {"mv": 1}),
        (
            f'SELECT "p"."id" AS a, "v"."id" AS b FROM {_P} JOIN {_V} ON "p"."id" > "v"."id"'
            f' JOIN {_K} ON {_ON} AND "p"."id" = "k"."paper_id" AND "k"."g" < 3',
            {"mv": 1},
        ),
        (f'SELECT count(*) FROM {_K} JOIN {_V} ON {_ON} AND ("v"."id" = 1 OR "k"."g" = 2)', {"mv": 1}),
        # The output keeps its name where a query reads it by it.
        (f'WITH w AS (SELECT "v"."id" FROM {_K} JOIN {_V} ON {_ON}) SELECT w."id" FROM w', {"mv": 1}),
        # An outer join of the node, whose witness may have no row.
        (
            f'SELECT "p"."id" AS a, "v"."id" AS b FROM {_P} LEFT JOIN {_K} ON'
            f' "p"."id" = "k"."paper_id" LEFT JOIN {_V} ON {_ON}',
            {"papers": 1, "mv": 1},
        ),
        # A name read within a subquery that is another relation's there.
        (
            f'SELECT "v"."id" FROM {_K} JOIN {_V} ON {_ON} WHERE EXISTS (SELECT 1 FROM'
            f' {_of("venues", "v", "id", "name")} WHERE "v"."id" = "k"."g" AND "v"."name" = \'x\')',
            {"mv": 1, "venues": 1},
        ),
        # The node read within one.
        (
            f'SELECT "k"."id" FROM {_K} JOIN {_V} ON {_ON} WHERE EXISTS (SELECT 1 FROM'
            f' {_of("papers", "q", "a")} WHERE "q"."a" = "v"."id")',
            {"mv": 1, "papers": 1},
        ),
        # The same, where its witness's name is another relation's: beside it, or in a join of its own.
        (
            f'SELECT "k"."id", "v"."id" AS v FROM {_K} JOIN {_V} ON {_ON} WHERE EXISTS (SELECT 1'
            f' FROM {_K} WHERE "k"."g" = "v"."id" AND "k"."paper_id" = 12)',
            {"mv": 2, "venues": 1},
        ),
        (
            f'SELECT "k"."id", "v"."id" AS v FROM {_K} JOIN {_V} ON {_ON} WHERE EXISTS (SELECT 1'
            f' FROM ({_K} JOIN {_P} ON "k"."paper_id" = "p"."id") WHERE "k"."g" = "v"."id"'
            ' AND "p"."id" = 12)',
            {"mv": 2, "venues": 1, "papers": 1},
        ),
    ],
)  # fmt: skip
def test_the_rows_and_names_are_the_same(source, sql, reads):
    tree = sqlglot.parse_one(sql, read="postgres")
    sent = without_key_only_nodes(tree.copy(), _known(source))
    assert _reads(sent) == reads, sent.sql()
    assert _answer(source, sent) == _answer(source, tree)


@pytest.mark.parametrize(
    "sql",
    [
        # Joined by no equality, by another column, or by a condition an outer join adds.
        f'SELECT "v"."id" FROM {_K} JOIN {_V} ON "k"."f" >= "v"."id"',
        f'SELECT "v"."id" FROM {_K} JOIN {_V} ON "k"."id" = "v"."id"',
        f'SELECT "v"."id" FROM {_K} JOIN {_V} ON {_ON} OR "k"."g" = 1',
        f'SELECT "k"."id", "v"."id" FROM {_K} LEFT JOIN {_V} ON {_ON} AND "v"."id" > 1',
        # The node's row is kept without its witness.
        f'SELECT "v"."id" FROM {_V} LEFT JOIN {_K} ON {_ON}',
        f'SELECT "v"."id" FROM {_K} RIGHT JOIN {_V} ON {_ON}',
        f'SELECT "v"."id" FROM {_K} FULL JOIN {_V} ON {_ON}',
        # Its witness is joined past an outer join.
        f'SELECT "p"."id" FROM {_V} LEFT JOIN {_P} ON "p"."id" > "v"."id" JOIN {_K} ON {_ON}',
        # Read whole, by every column, or by a name that may be its own.
        f'SELECT "v" FROM {_K} JOIN {_V} ON {_ON}',
        f"SELECT * FROM {_K} JOIN {_V} ON {_ON}",
        f'SELECT "v".* FROM {_K} JOIN {_V} ON {_ON}',
        f'SELECT count("v".*) FROM {_K} JOIN {_V} ON {_ON}',
        # Another column of it, or less than every row.
        f'SELECT "v"."name" FROM {_K} JOIN {_of("venues", "v", "id", "name")} ON {_ON}',
        f'SELECT "k"."id" FROM {_K} JOIN {_of("venues", "v", "id", where="WHERE id > 1")} ON {_ON}',
        f'SELECT "k"."id" FROM {_K} JOIN {_of("venues", "v", "id", where="LIMIT 1")} ON {_ON}',
        f'SELECT "k"."id" FROM {_K} JOIN {_of("venues", "v", "id", where="TABLESAMPLE SYSTEM (1)")}'
        f" ON {_ON}",
        # A total's row holds the one key and not the other.
        f'SELECT "v"."id", "k"."f" FROM {_K} JOIN {_V} ON {_ON}'
        ' GROUP BY GROUPING SETS (("v"."id"), ("k"."f"))',
        # An output named by the column within it.
        f'SELECT CAST("v"."id" AS text) FROM {_K} JOIN {_V} ON {_ON}',
        # Its rows are locked.
        f'SELECT "v"."id" FROM {_K} JOIN {_V} ON {_ON} FOR UPDATE',
        # A table of another schema by that name.
        f'SELECT "v"."id" FROM {_K} JOIN {_V.replace("public", "other")} ON {_ON}',
        f'SELECT "v"."id" FROM {_K.replace("public", "other")} JOIN {_V} ON {_ON}',
    ],
)  # fmt: skip
def test_a_statement_that_may_answer_otherwise_is_sent_as_it_is(source, sql):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert without_key_only_nodes(tree.copy(), _known(source)) == tree


def test_a_node_asked_for_is_told_by_its_key_alone(source):
    """``EXISTS`` is never null, as another condition in its place may be: paper 14 has no b."""
    source.execute(
        "DELETE FROM papers WHERE a IS NULL; ALTER TABLE papers ALTER a SET NOT NULL;"
        "INSERT INTO papers VALUES (14, 1, NULL)"
    )
    known, papers = _known(source), _of("papers", "p", "id", "a", "b")
    asked = f'EXISTS(SELECT 1 FROM {_V} WHERE "p"."a" = "v"."id"'
    for other, reads in (("", {"papers": 1}), (' AND "v"."id" > "p"."b"', None)):
        for sql in (
            f'SELECT "p"."id" FROM {papers} WHERE NOT {asked}{other})',
            f'SELECT "p"."id", {asked}{other}) AS there FROM {papers}',
        ):
            tree = sqlglot.parse_one(sql, read="postgres")
            sent = without_key_only_nodes(tree.copy(), known)
            assert _reads(sent) == (reads or _reads(tree)), sent.sql()
            assert _answer(source, sent) == _answer(source, tree)


def test_a_key_of_several_columns_is_joined_by_all_of_them(source):
    source.execute(
        "CREATE TABLE rooms (site int, no int, PRIMARY KEY (site, no));"
        "INSERT INTO rooms VALUES (1, 1), (1, 2), (2, 1);"
        "CREATE TABLE stays (id int, at_no int NOT NULL, at_site int NOT NULL,"
        " FOREIGN KEY (at_site, at_no) REFERENCES rooms);"
        "INSERT INTO stays VALUES (1, 1, 2), (2, 2, 1)"
    )
    stays, rooms = _of("stays", "s", "id", "at_no", "at_site"), _of("rooms", "r", "site", "no")
    known = _known(source)
    joined = f'SELECT "s"."id", "r"."no" FROM {stays} JOIN {rooms} ON "r"."site" = "s"."at_site"'
    part = sqlglot.parse_one(joined, read="postgres")
    assert without_key_only_nodes(part.copy(), known) == part
    whole = sqlglot.parse_one(f'{joined} AND "r"."no" = "s"."at_no"', read="postgres")
    sent = without_key_only_nodes(whole.copy(), known)
    assert _reads(sent) == {"stays": 1}
    assert _answer(source, sent) == _answer(source, whole)


def test_a_write_is_sent_as_it_is(source):
    read = f'SELECT "v"."id" FROM {_K} JOIN {_V} ON {_ON}'
    tree = sqlglot.parse_one(f"INSERT INTO public.venues (id) {read}", read="postgres")
    assert without_key_only_nodes(tree.copy(), _known(source)) == tree


def test_the_engine_s_statement_reads_the_node(served, monkeypatch):
    """The engine may read a copy of either table: the key says nothing of two copies."""
    from tests.helpers import RendersTrees

    class _Engine(SimpleNamespace, RendersTrees):
        """The engine stand-in, with the physical-tree face (REQ-913)."""

    served.federation_engine = _Engine(
        engine=SimpleNamespace(catalog_qualified=True), dialect="trino"
    )
    query = "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id"
    plan = _plan(served, "admin", query, hint="engine")
    assert plan.route is Route.ENGINE
    assert _reads(plan.physical_tree) == {"papers": 1, "mv": 1, "venues": 1}
