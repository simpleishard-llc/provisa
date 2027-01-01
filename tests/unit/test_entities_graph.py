# Copyright (c) 2026 Kenneth Stott
# Canary: 6a2f9d13-c845-4b7e-91d0-3e5b8f0a2c71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): entities form a graph -- a closed list of relationship types,
declarations that a registered relationship states edges (of one type, or by a kind column's
values; amended 2026-12-01), each end resolving through its grounding role (a surrogate foreign
key through the row it locates), each source domain's edge table refreshed incrementally on the
serving engine, a hierarchical type refusing a cycle by name, exclusions applied to edges, the
edge table governed by its inputs, and the relationships between hubs generated through each
domain's edge table."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import re

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.transpiler.bind_style import BoundStatement
from provisa.entities.build import AliasList, Exclusion, Grounding
from provisa.entities.graph import (
    KEY_END,
    ROW_SEPARATOR,
    EdgeCycle,
    EdgeEnd,
    EdgeExclusion,
    EdgeSource,
    EdgeType,
    JunctionEnd,
    Typing,
    edge_observation_select,
    find_cycle,
    typings,
)
from provisa.entities.governance import EdgeInput, edge_inputs, with_link_masks, with_link_rules
from tests.unit.test_entities_governance import _roles
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.plans import DeclaredEdges, EdgePlan, EntityPlan, GroundedColumn, ListedTable
from provisa.entities.runner import ScanBook, refresh_edges, refresh_plan
from provisa.entities.served import (
    EDGES,
    HUB,
    edge_relationships,
    edge_table,
    hub_table,
)
from provisa.federation.backend import EngineBackend
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import KEYRING, hub_key_of, place_in_duckdb, store_ref
from tests.unit._entity_view_rows import view_row

#: The registered ids of the entity views a schema build's tables hold (REQ-2281, amended
#: 2026-12-01: each is a registered view, related by its registration's id).
IDS = {
    (HUB, "lei"): 105,
    (HUB, "company"): 106,
    (HUB, "person"): 107,
    (HUB, "region"): 108,
    (EDGES, "gleif"): 301,
    (EDGES, "treasury"): 302,
    (EDGES, "hr"): 303,
}

PARENT = EdgeType("PARENT_OF", "lei", "lei", hierarchical=True)
EMPLOYS = EdgeType("EMPLOYS", "company", "person")
SUBSIDIARY = EdgeType("SUBSIDIARY_OF", "company", "company")
LEI = Entity(name="lei")
COMPANY = Entity(name="company")
ENTITIES = {"lei": LEI}


# -- the type ---------------------------------------------------------------------------------
# REQ-2281 rule 11 (amended 2026-12-03): the closed list of types and its rules are retired; the
# amendment ENTITY EDGES ARE TERM EDGES WITH AN OPTIONAL ALIAS (06a9b8609d) retires inverse names.


def test_a_type_is_served_to_cypher_under_its_name():
    assert PARENT.cypher_type == "PARENT_OF"


# -- declarations --------------------------------------------------------------------------------


def test_a_declaration_of_one_type_states_it_from_its_from_column_to_its_to_column():
    [t] = typings(edge_type="PARENT_OF", kind_column=None, kind_map=None, types=[PARENT])
    assert (t.type.name, t.inverted, t.kinds) == ("PARENT_OF", False, None)


def test_a_kind_columns_values_map_to_types():
    # A value mapped to an inverse name is retired with the inverse names (06a9b8609d).
    found = typings(
        edge_type=None,
        kind_column="kind",
        kind_map={"CONSOLIDATES": "PARENT_OF", "OWNS": "PARENT_OF"},
        types=[PARENT],
    )
    assert [(t.type.name, t.inverted, t.kinds) for t in found] == [
        ("PARENT_OF", False, ("CONSOLIDATES", "OWNS")),
    ]


@pytest.mark.parametrize(
    "declaration, code",
    [
        ({"edge_type": "SIBLING_OF"}, "entity.edge_type_not_found"),
        ({"edge_type": None}, "entity.edge_declaration_typing"),
        (
            {"edge_type": "PARENT_OF", "kind_column": "k", "kind_map": {"a": "PARENT_OF"}},
            "entity.edge_declaration_typing",
        ),
        ({"kind_column": "k", "kind_map": {}}, "entity.edge_declaration_typing"),
        ({"kind_column": "k", "kind_map": {"a": "nope"}}, "entity.edge_type_not_found"),
        (
            {"kind_column": "k", "kind_map": {"a": "PARENT_OF", "b": "EMPLOYS"}},
            "entity.edge_declaration_mixed_entities",
        ),
    ],
)
def test_a_declaration_the_list_does_not_type_is_refused_by_name(declaration, code):
    args = {"edge_type": None, "kind_column": None, "kind_map": None, **declaration}
    with pytest.raises(EntityRefused) as caught:
        typings(**args, types=[PARENT, EMPLOYS])
    assert caught.value.code == code


# -- the edge build, on DuckDB, through the refresh -----------------------------------------------


class _Result:
    def __init__(self, rows, column_names=()):
        self.rows = rows
        self.column_names = list(column_names)


class FakeRuntime:
    def __init__(self, con) -> None:
        self.con = con
        self.executed: list[str] = []

    def statement(self, pg_sql: str):
        import sqlglot

        return sqlglot.parse_one(pg_sql, read="postgres")

    def engine_physical(self, tree) -> str:
        return _duck(tree)

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *, authorization):
        sql = statement.text
        assert authorization.expected_sql == sql  # REQ-2302: pinned to the one statement
        self.executed.append(sql)
        cur = self.con.execute(sql)
        if not cur.description:
            return _Result([])
        return _Result(cur.fetchall(), [d[0] for d in cur.description])

    def replica_address(self, *, source_id, schema_name, table_name):
        from provisa.federation.replica_address import ReplicaAddress

        return ReplicaAddress("store", f"{source_id}__{schema_name}__{table_name}")

    takes_arrow = False

    async def landed_table_exists(self, *, schema, table):
        return bool(
            self.con.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )

    async def place_rows(self, placed, *, reason) -> None:
        place_in_duckdb(self.con, placed)

    async def write_store(self, statements, placed, *, reason) -> None:
        backend = object.__new__(EngineBackend)
        await backend.write_store(None, self, statements, placed, reason=reason)

    async def lays_out_placed_rows(self, *, schema, table) -> bool:
        return True


class Signals:
    def __init__(self) -> None:
        self.by_domain: dict[str, str | None] = {}

    async def __call__(self, domain_id, declared):
        return self.by_domain.get(domain_id)


def _duck(sql) -> str:
    from provisa.transpiler.transpile import transpile

    return transpile(sql, "duckdb", generated=False)


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute("CREATE TABLE src.level1 (lei VARCHAR, legal_name VARCHAR)")
    c.execute(
        "INSERT INTO src.level1 VALUES ('A1', 'Alpha Ltd'), ('B2', 'Beta Holdings'), "
        "('C3', 'Gamma Group'), ('Z9', 'Zeta Branch')"
    )
    c.execute("CREATE TABLE src.level2 (child VARCHAR, parent VARCHAR, kind VARCHAR)")
    c.execute(
        "INSERT INTO src.level2 VALUES "
        "('A1 ', 'b2', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
        "('B2', 'C3', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
        "('A1', 'C3', 'IS_ULTIMATELY_CONSOLIDATED_BY'), "
        "('A1', 'Z9', 'IS_INTERNATIONAL_BRANCH_OF')"
    )
    yield c
    c.close()


#: Each source table's key: what locates its rows (REQ-2281 amended 2026-12-02).
KEYS = {"level1": ("lei",), "level2": ("child",), "customers": ("id",)}


def _grounded(table: str, column: str, role: str, key_space: str | None, domain="gleif"):
    return GroundedColumn(
        3,
        "pg",
        "src",
        Grounding(
            domain,
            table,
            exp.table_(table, db="src", quoted=True),
            column,
            role,
            key_space,
            key_columns=KEYS[table],
        ),
    )


#: Level 1's LEIs and names, and level 2's child LEI (the row end of its edges).
LEI_SOURCES = [
    _grounded("level1", "lei", "identifier", "lei"),
    _grounded("level1", "legal_name", "name", None),
    _grounded("level2", "child", "identifier", "lei"),
]


def _gleif(decl_id: int = 4, domain: str = "gleif") -> EdgeSource:
    """Level 2's parent column, a foreign key to level 1's LEI, declared to state CHILD_OF by
    its kind column's values."""
    return EdgeSource(
        id=decl_id,
        domain_id=domain,
        table_name="level2",
        table_ref=exp.table_("level2", db="src", quoted=True),
        fk_column="parent",
        end=EdgeEnd("level1", "lei", "identifier", "lei"),
        kind_column="kind",
        row_columns=("child",),
        # PARENT_OF read from the referenced end (the parent) to the row's (the child), for the
        # rows whose kind says the child is consolidated by the parent.
        typings=(
            Typing(PARENT, True, ("IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY")),
        ),
    )


def _store(con):
    from provisa.entities.runner import EngineStore

    return EngineStore(FakeRuntime(con), catalog=None, reason="test")


def _build(store, entity=LEI, sources=LEI_SOURCES, exclusions=()):
    asyncio.run(
        refresh_plan(
            EntityPlan(5, entity, list(sources), list(exclusions)),
            store,
            book=ScanBook(),
            now="2026-11-30 11:00:00",
            signals=Signals(),
            keys=KEYRING,
        )
    )


def _plan(sources, exclusions=(), hub_exclusions=(), entities=None) -> EdgePlan:
    entities = entities or ENTITIES
    return EdgePlan(
        declared=[DeclaredEdges(3, "pg", "src", s) for s in sources],
        types=[PARENT, SUBSIDIARY],
        entities=entities,
        feeding={name: {"gleif"} for name in entities},
        exclusions=list(exclusions),
        hub_exclusions=list(hub_exclusions),
    )


def _refresh(plan, store, book=None, signals=None):
    return asyncio.run(
        refresh_edges(
            plan,
            store,
            book=book or ScanBook(),
            now="2026-11-30 12:00:00",
            signals=signals or Signals(),
        )
    )


def _table_edges(con, store, domain="gleif"):
    return set(
        con.execute(
            f"SELECT from_key, type, to_key FROM {store_ref(store, edge_table(domain))}"
        ).fetchall()
    )


def _key(con, lei: str) -> str:
    del con
    return hub_key_of("lei", "i|lei|" + lei)


@pytest.fixture
def built(con):
    store = _store(con)
    _build(store)
    return store


def test_a_mapped_kind_states_its_edge_between_the_hub_rows_its_ends_resolve_to(con, built):
    _refresh(_plan([_gleif()]), built)
    k = {v: _key(con, v) for v in ("A1", "B2", "C3")}
    # "child IS_DIRECTLY_CONSOLIDATED_BY parent" is mapped to CHILD_OF: parent PARENT_OF child.
    # Each row's child resolves through level 2's identifier grounding, its parent through the
    # referenced column's (level 1's LEI), normalized as an LEI ('b2' is B2).
    assert _table_edges(con, built) == {
        (k["B2"], "PARENT_OF", k["A1"]),
        (k["C3"], "PARENT_OF", k["B2"]),
        (k["C3"], "PARENT_OF", k["A1"]),
    }


def test_an_edge_carries_its_origin_source_and_row(con, built):
    _refresh(_plan([_gleif()]), built)
    rows = con.execute(
        "SELECT score, origin, source_domain, source_table, source_ref, source_row "
        f"FROM {store_ref(built, edge_table('gleif'))} WHERE source_row LIKE 'C3%'"
    ).fetchall()
    assert sorted(rows) == [
        (
            1.0,
            "declared",
            "gleif",
            "level2",
            "level2#4",
            ROW_SEPARATOR.join(["C3", "IS_DIRECTLY_CONSOLIDATED_BY"]),
        ),
        (
            1.0,
            "declared",
            "gleif",
            "level2",
            "level2#4",
            ROW_SEPARATOR.join(["C3", "IS_ULTIMATELY_CONSOLIDATED_BY"]),
        ),
    ]


def test_a_domain_that_declares_nothing_has_no_edge_observations():
    assert edge_observation_select([_gleif()], ENTITIES, "crm") is None


def test_an_excluded_edge_is_never_written(con, built):
    a1, b2 = _key(con, "A1"), _key(con, "B2")
    _refresh(_plan([_gleif()], [EdgeExclusion("PARENT_OF", b2, a1, "gleif")]), built)
    assert (b2, "PARENT_OF", a1) not in _table_edges(con, built)
    _refresh(_plan([_gleif()], [EdgeExclusion("PARENT_OF", b2, a1, "crm")]), built)
    assert (b2, "PARENT_OF", a1) in _table_edges(con, built)


def test_every_edge_of_an_excluded_hub_entity_is_withheld(con, built):
    c3 = _key(con, "C3")
    _refresh(_plan([_gleif()], hub_exclusions=[Exclusion(hub_key=c3)]), built)
    assert all(c3 not in (f, t) for f, _, t in _table_edges(con, built))


def test_a_negative_alias_never_matches_an_edge_end(con):
    store = _store(con)
    entity = Entity(name="lei", negative_aliases=frozenset({"b2"}))
    _build(store, entity)
    _refresh(_plan([_gleif()], entities={"lei": entity}), store)
    b2 = _key(con, "B2")
    assert all(b2 not in (f, t) for f, _, t in _table_edges(con, store))


def test_a_foreign_key_to_a_tables_key_resolves_through_the_row_it_locates(con):
    # REQ-2281 (amended 2026-12-02): customers.sub references customers.id, the table's key,
    # which is no grounding: the end is the hub row of the customer row the key locates, and sub
    # needs no grounding.
    con.execute("CREATE TABLE src.customers (id INTEGER, name VARCHAR, sub INTEGER)")
    con.execute("INSERT INTO src.customers VALUES (1, 'Alphabet Inc.', NULL), (2, 'Google LLC', 1)")
    store = _store(con)
    customers = [_grounded("customers", "name", "name", None, domain="crm")]
    _build(store, COMPANY, customers)
    source = EdgeSource(
        id=7,
        domain_id="crm",
        table_name="customers",
        table_ref=exp.table_("customers", db="src", quoted=True),
        fk_column="sub",
        end=EdgeEnd("customers", "id", KEY_END),
        row_columns=("id",),
        typings=tuple(
            typings(edge_type="SUBSIDIARY_OF", kind_column=None, kind_map=None, types=[SUBSIDIARY])
        ),
    )
    plan = EdgePlan(
        declared=[DeclaredEdges(9, "pg", "src", source)],
        types=[SUBSIDIARY],
        entities={"company": COMPANY},
        feeding={"company": {"crm"}},
        exclusions=[],
        hub_exclusions=[],
    )
    _refresh(plan, store)
    hub = dict(
        con.execute(
            f"SELECT display_name, hub_key FROM {store_ref(store, hub_table('company'))}"
        ).fetchall()
    )
    rows = con.execute(
        f"SELECT from_key, type, to_key, score FROM {store_ref(store, edge_table('crm'))}"
    ).fetchall()
    assert rows == [(hub["Google LLC"], "SUBSIDIARY_OF", hub["Alphabet Inc."], 1.0)]


# -- cycles --------------------------------------------------------------------------------------


def test_find_cycle_names_the_keys_a_cycle_walks():
    assert find_cycle([("a", "b"), ("b", "c")]) is None
    assert find_cycle([("a", "b"), ("b", "c"), ("c", "a")]) == ["a", "b", "c", "a"]
    assert find_cycle([("x", "x")]) == ["x", "x"]


# -- the refresh, incremental, on the engine store -----------------------------------------------


def test_a_refresh_builds_the_domains_edge_table(con, built):
    book = ScanBook()
    result = _refresh(_plan([_gleif()]), built, book)
    assert result.newly_built is True
    assert len(_table_edges(con, built)) == 3
    assert book.edges.state == "built" and book.edges.domains == ("gleif",)


def test_a_rebuild_never_shows_a_reader_the_domain_without_its_edges(con, tmp_path):
    """A reader of an embedded store copies it between two operations of its broker: at none of
    them, during a rebuild, are the edges of the build before gone and the new ones not yet
    written."""
    from provisa.entities.runner import BrokerStore
    from provisa.federation.materialize_broker import get_broker
    from tests.unit.test_entities_runner import FakeRuntime as StreamingRuntime

    broker = get_broker(str(tmp_path / "store.duckdb"))
    # The runner tests' engine: it answers the Arrow stream a broker store is written from.
    store = BrokerStore(StreamingRuntime(con), broker, reason="test")
    _build(store)
    _refresh(_plan([_gleif()]), store)
    read = f"SELECT from_key, type, to_key FROM {store_ref(store, edge_table('gleif'))}"
    built = set(broker.execute(read))
    assert len(built) == 3

    operation = broker._run
    seen: list[set[tuple]] = []

    def observed(fn, **how):
        result = operation(fn, **how)
        seen.append(set(operation(lambda c: c.execute(read).fetchall())))
        return result

    broker._run = observed
    _refresh(_plan([_gleif()]), store)
    assert seen
    assert [s for s in seen if s != built] == []


def test_a_domains_observations_are_rebuilt_only_when_its_signal_moved(con, built):
    book, signals = ScanBook(), Signals()
    signals.by_domain["gleif"] = "snap-1"
    _refresh(_plan([_gleif()]), built, book, signals)
    con.execute("INSERT INTO src.level1 VALUES ('D4', 'Delta')")
    con.execute("INSERT INTO src.level2 VALUES ('D4', 'C3', 'IS_DIRECTLY_CONSOLIDATED_BY')")
    _build(built)
    _refresh(_plan([_gleif()]), built, book, signals)
    assert book.edges.domains == ()
    assert len(_table_edges(con, built)) == 3
    signals.by_domain["gleif"] = "snap-2"
    _refresh(_plan([_gleif()]), built, book, signals)
    assert book.edges.domains == ("gleif",)
    assert len(_table_edges(con, built)) == 4


def test_an_exclusion_applies_though_no_signal_moved(con, built):
    book, signals = ScanBook(), Signals()
    signals.by_domain["gleif"] = "snap-1"
    _refresh(_plan([_gleif()]), built, book, signals)
    b2, a1 = _key(con, "B2"), _key(con, "A1")
    _refresh(_plan([_gleif()], [EdgeExclusion("PARENT_OF", b2, a1)]), built, book, signals)
    assert (b2, "PARENT_OF", a1) not in _table_edges(con, built)


def test_a_withdrawn_last_declaration_removes_the_domains_declared_edges(con, built):
    book = ScanBook()
    _refresh(_plan([_gleif()]), built, book)
    _refresh(_plan([]), built, book)
    assert _table_edges(con, built) == set()


def test_a_hierarchical_type_refuses_a_cycle_by_name(con):
    con.execute("INSERT INTO src.level2 VALUES ('C3', 'A1', 'IS_DIRECTLY_CONSOLIDATED_BY')")
    store, book = _store(con), ScanBook()
    _build(store)
    with pytest.raises(EdgeCycle) as caught:
        _refresh(_plan([_gleif()]), store, book)
    assert caught.value.code == "entity.edge_cycle"
    assert "'PARENT_OF'" in str(caught.value)
    assert book.edges.state == "failed" and "PARENT_OF" in (book.edges.error or "")
    # The cyclic type's edges the refresh wrote are not served.
    assert _table_edges(con, store) == set()


# -- governance ----------------------------------------------------------------------------------


_DECL = {
    "id": 4,
    "table_id": 21,
    "domain_id": "gleif",
    "table_name": "level2",
    "source_column": "parent",
    "stated_columns": ("parent", "kind"),
    "kind_column": "kind",
}
_INPUT = edge_inputs([_DECL], {"gleif": IDS[(EDGES, "gleif")]}, {})[0]


def _tables(readers: list[str], hidden: str | None = None) -> list[dict]:
    return [
        {
            "id": 21,
            "domain_id": "gleif",
            "table_name": "level2",
            "columns": [
                {"column_name": c, "visible_to": [] if c == hidden else readers}
                for c in ("child", "parent", "kind")
            ],
        }
    ]


def test_an_edge_input_names_its_declaration_and_columns():
    assert _INPUT == EdgeInput(
        IDS[(EDGES, "gleif")], 21, "gleif", "level2", "level2#4", ("parent", "kind")
    )


def _rule_sql(resolved: list[dict], role: str) -> str | None:
    found = [r for r in resolved if r["role_id"] == role and r["table_id"] == _INPUT.link_table_id]
    return found[0]["filter_expr"].sql() if found else None


def test_a_role_not_served_an_input_column_reads_none_of_its_edges():
    out = with_link_rules([], _tables(["r"], hidden="kind"), [_INPUT], _roles("r"))
    assert _rule_sql(out, "r") == "(source_ref IN ('level2#4')) AND (source_ref <> 'level2#4')"


def test_a_row_rule_on_the_input_table_is_a_semi_join_on_the_source_row():
    rule = sqlglot.parse_one("parent <> 'C3'")
    resolved = [{"role_id": "r", "table_id": 21, "filter_expr": rule, "right": "R"}]
    out = with_link_rules(resolved, _tables(["r"]), [_INPUT], _roles("r"))
    sql = _rule_sql(out, "r")
    assert sql is not None and "source_row IN (SELECT" in sql and "parent <> 'C3'" in sql
    assert '"parent"' in sql and '"kind"' in sql


def test_a_mask_on_an_input_column_hides_the_source_row_whole():
    rules = {(21, "r"): {"parent": (MaskingRule(mask_type=MaskType.constant, value="x"), "text")}}
    out = with_link_masks(rules, [_INPUT])
    masked, dtype = out[(_INPUT.link_table_id, "r")]["source_row"]
    assert dtype == "varchar" and masked.mask_type == MaskType.by_source
    [(ref, read)] = masked.by_source
    assert ref == "level2#4" and read.mask_type == MaskType.constant and read.value != "x"


# -- the generated relationships ------------------------------------------------------------------


def _decl_row(domain: str, t: EdgeType = PARENT) -> dict:
    """A stating relationship row (``edge_derivation.stating_rows``) of type ``t``."""
    return {
        "id": "1",
        "domain_id": domain,
        "table_id": _DECL["table_id"],
        "stated_columns": _DECL["stated_columns"],
        "edge_type": t.name,
        "from_entity": t.from_entity,
        "to_entity": t.to_entity,
    }


def test_each_domain_and_type_it_states_generates_a_relationship_through_its_edge_table():
    entities = [{"name": "lei", "term_id": 5}]
    decls = [_decl_row("gleif"), _decl_row("treasury")]
    rels = edge_relationships(entities, decls, naming_rules=[], ids=IDS)
    assert [(r["id"], r["via_table_id"], r["cypher_type"]) for r in rels] == [
        ("entity-edge:PARENT_OF:lei:lei:gleif", 301, "PARENT_OF"),
        ("entity-edge:PARENT_OF:lei:lei:treasury", 302, "PARENT_OF"),
    ]
    # Both domains' edges leave the one lei hub: each is its own field of the hub, qualified by its
    # domain as its edge table is, so neither takes the other's name (gRPC ProtoFieldCollision,
    # GraphQL RelationshipFieldTaken); Cypher walks both under PARENT_OF.
    assert [r["graphql_field"] for r in rels] == ["gleifParentOf", "treasuryParentOf"]
    rel = rels[0]
    assert rel["source_table_id"] == rel["target_table_id"]
    assert (rel["via_source_column"], rel["via_target_column"]) == ("from_key", "to_key")
    assert (rel["via_type_column"], rel["via_type_value"]) == ("type", "PARENT_OF")
    assert rel["generated"] is True


def test_one_name_typing_two_pairs_of_entities_generates_one_relationship_each():
    # REQ-2281 rule 3: one relationship name may type edges between several pairs of
    # entities; each pair is its own relationship, from its from hub to its to hub. Inverse names
    # are retired (06a9b8609d): Cypher walks the one name either way.
    entities = [
        {"name": "company", "term_id": 5},
        {"name": "person", "term_id": 6},
        {"name": "region", "term_id": 7},
    ]
    related = [
        EdgeType("RELATED_TO", "company", "person"),
        EdgeType("RELATED_TO", "company", "region"),
    ]
    rels = edge_relationships(
        entities, [_decl_row("hr", t) for t in related], naming_rules=[], ids=IDS
    )
    assert sorted((r["source_table_id"], r["target_table_id"]) for r in rels) == [
        (106, 107),
        (106, 108),
    ]
    assert {(r["cypher_type"], r["via_type_value"]) for r in rels} == {("RELATED_TO", "RELATED_TO")}
    assert len({r["id"] for r in rels}) == 2


def _lei_label_map(rels: list[dict]):
    """The Cypher label map of a role served the lei hub, the gleif edge table and the table that
    states its edges, with the relationships ``rels`` (edge_relationships rows) between them, as
    the schema build compiles it."""
    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_types import SchemaInput
    from provisa.gql.label_map import CypherLabelMap

    built = {"write_ops": [], "write_returns_rows": False, "write_refused_forms": []}
    tables = [
        {**view_row(view, IDS[(view.kind, view.key)], ["r"]), **built}
        for view in (hub_table("lei"), edge_table("gleif"))
    ]
    [stating] = _tables(["r"])
    tables.append(
        {
            **stating,
            **built,
            "source_id": "pg",
            "schema_name": "src",
            "columns": [{**c, "data_type": "varchar"} for c in stating["columns"]],
        }
    )
    role = {
        "id": "r",
        "capabilities": ["usage"],
        "domain_access": sorted({t["domain_id"] for t in tables}),
    }
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=rels,
            column_types={
                t["id"]: [
                    ColumnMetadata(c["column_name"], c["data_type"], True) for c in t["columns"]
                ]
                for t in tables
            },
            naming_rules=[],
            role=role,
            domains=[{"id": d} for d in role["domain_access"]],
        )
    )
    return CypherLabelMap.from_schema(ctx, role["domain_access"], all_tables=tables)


def _cypher_sql(cypher: str, rels: list[dict]) -> str:
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    sql_ast, _, _ = cypher_to_sql(parse_cypher(cypher), _lei_label_map(rels), {})
    return sql_ast.sql(dialect="trino")


def test_cypher_matches_a_types_edges_by_its_name_either_way():
    rels = edge_relationships(
        [{"name": "lei", "term_id": 5}], [_decl_row("gleif")], naming_rules=[], ids=IDS
    )
    forward = _cypher_sql("MATCH (p:Lei)-[:PARENT_OF]->(c:Lei) RETURN p.hub_key, c.hub_key", rels)
    backward = _cypher_sql("MATCH (c:Lei)<-[:PARENT_OF]-(p:Lei) RETURN p.hub_key, c.hub_key", rels)
    for sql in (forward, backward):
        assert "'PARENT_OF'" in sql, sql
        # The parent p is the edge's from end, whichever way the pattern is written.
        assert re.search(r"p\.\"?hub_key\"? = \S+\.\"?from_key", sql) or re.search(
            r"\S+\.\"?from_key\"? = p\.\"?hub_key", sql
        ), sql


def test_no_relationship_is_generated_until_its_hubs_and_edge_table_are_built():
    # REQ-2281 (amended 2026-12-01): until its hub's view is registered, no relationship.
    entities = [{"name": "lei", "term_id": 5}]
    decls = [_decl_row("gleif")]
    edges_only = {k: v for k, v in IDS.items() if k[0] == EDGES}
    assert edge_relationships(entities, decls, naming_rules=[], ids=edges_only) == []
    hubs_only = {k: v for k, v in IDS.items() if k[0] == HUB}
    assert edge_relationships(entities, decls, naming_rules=[], ids=hubs_only) == []


def _stated_by_name(
    entity: Entity, junction: bool = False, listed: tuple = (), domains: tuple[str, ...] = ("crm",)
) -> EdgePlan:
    """crm's customers, each with its parent's name as a foreign key to a customer's name; or a
    junction naming both."""
    table, key = ("owned", ("owner", "owns")) if junction else ("customers", ("id",))
    source = EdgeSource(
        id=7,
        domain_id="crm",
        table_name=table,
        table_ref=exp.table_(table, db="src", quoted=True),
        fk_column="owns" if junction else "parent",
        end=EdgeEnd("customers", "name", "name"),
        row_columns=key,
        junction=JunctionEnd("owner", EdgeEnd("customers", "name", "name"), key)
        if junction
        else None,
        typings=tuple(
            typings(edge_type="SUBSIDIARY_OF", kind_column=None, kind_map=None, types=[SUBSIDIARY])
        ),
    )
    return EdgePlan(
        declared=[DeclaredEdges(9, "pg", "src", source)],
        types=[SUBSIDIARY],
        entities={"company": entity},
        feeding={"company": set(domains)},
        exclusions=[],
        hub_exclusions=[],
    )


def _named_customers(con, rows: list[tuple]) -> None:
    con.execute("CREATE TABLE src.customers (id INTEGER, name VARCHAR, parent VARCHAR)")
    con.executemany("INSERT INTO src.customers VALUES (?, ?, ?)", rows)


def _edges_as_kept(con, store) -> list[tuple]:
    return con.execute(f"SELECT * FROM {store_ref(store, edge_table('crm'))}").fetchall()


@pytest.mark.parametrize(
    ("name", "parent"),
    [
        ("Alphabet", "Abc Holding"),  # the key holds the alias
        ("Abc Holding", "Alphabet"),  # the row does
        ("Abc Holding", "Abc Holding"),
        ("Alphabet", "Alphabet"),
    ],
)
def test_a_foreign_key_to_a_name_finds_its_row_through_a_stewards_alias(con, name, parent):
    # REQ-2281 (amended 2026-12-23): the edge is served, and the other's spelling is never in it.
    _named_customers(con, [(1, name, None), (2, "Google", parent)])
    store = _store(con)
    entity = Entity(name="company", aliases={"abc holding": "alphabet"})
    _build(store, entity, [_grounded("customers", "name", "name", None, domain="crm")])
    _refresh(_stated_by_name(entity), store)
    [edge] = _edges_as_kept(con, store)
    [other] = {"alphabet", "abc holding"} - {parent.lower()}
    assert not any(other in str(value).lower() for value in edge)


def test_a_junction_naming_its_ends_finds_them_through_a_stewards_alias(con):
    _named_customers(con, [(1, "Abc Holding", None), (2, "Google", None)])
    con.execute("CREATE TABLE src.owned (owner VARCHAR, owns VARCHAR)")
    con.execute("INSERT INTO src.owned VALUES ('Google', 'Alphabet'), ('Alphabet', 'Google')")
    store = _store(con)
    entity = Entity(name="company", aliases={"abc holding": "alphabet"})
    _build(store, entity, [_grounded("customers", "name", "name", None, domain="crm")])
    _refresh(_stated_by_name(entity, junction=True), store)
    assert len(_edges_as_kept(con, store)) == 2


def _built_with_nicknames(con, nicknames: list[tuple], domains: tuple[str, ...]):
    con.execute("CREATE TABLE src.nicknames (canon VARCHAR, nick VARCHAR, how DOUBLE)")
    con.executemany("INSERT INTO src.nicknames VALUES (?, ?, ?)", nicknames)
    store, entity = _store(con), Entity(name="company")
    listed = tuple(
        ListedTable(
            4,
            "pg",
            "src",
            AliasList(
                d,
                "nicknames",
                exp.table_("nicknames", db="src", quoted=True),
                "canon",
                "nick",
                score_column="how",
            ),
        )
        for d in domains
    )
    names = _grounded("customers", "name", "name", None, domain="crm")
    asyncio.run(
        refresh_plan(
            EntityPlan(5, entity, [names], [], listed=listed),
            store,
            book=ScanBook(),
            now="2026-11-30 11:00:00",
            signals=Signals(),
            keys=KEYRING,
        )
    )
    _refresh(_stated_by_name(entity, domains=domains), store)
    return store


@pytest.mark.parametrize("domains", [("crm",), ("crm", "ap")])
def test_a_foreign_key_to_a_name_finds_the_row_an_alias_list_names_otherwise(con, domains):
    # One edge however many domains list the alias, scored as the row's match to the name is.
    _named_customers(con, [(1, "IBM", None), (2, "Red Hat", "International Business Machines")])
    store = _built_with_nicknames(con, [("International Business Machines", "IBM", 0.6)], domains)
    [edge] = _edges_as_kept(con, store)
    assert edge[3] == pytest.approx(0.6) and "ibm" not in str(edge).lower().split()


def test_an_alias_listed_for_two_names_finds_neither_row(con):
    _named_customers(con, [(1, "BB", None), (2, "Red Hat", "Big Board"), (3, "Lotus", "BB")])
    store = _built_with_nicknames(
        con, [("Big Board", "BB", 1.0), ("Big Blue", "BB", 1.0)], ("crm",)
    )
    [edge] = _edges_as_kept(con, store)  # Lotus names the row's own value
    assert "BB" in str(edge)
