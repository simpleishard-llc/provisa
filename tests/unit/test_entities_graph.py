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

from provisa.entities.build import Exclusion, Grounding, hub_key_sql
from provisa.entities.graph import (
    KEY_END,
    ROW_SEPARATOR,
    EdgeCycle,
    EdgeEnd,
    EdgeExclusion,
    EdgeSource,
    EdgeType,
    check_type,
    edge_observation_select,
    find_cycle,
    typings,
)
from provisa.entities.governance import EdgeInput, edge_inputs, with_link_masks, with_link_rules
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.plans import DeclaredEdges, EdgePlan, EntityPlan, GroundedColumn
from provisa.entities.runner import ScanBook, refresh_edges, refresh_plan
from provisa.entities.served import (
    EDGE_TABLE,
    edge_build_rows,
    edge_table,
    edge_table_id,
    hub_table,
)
from provisa.security.masking import MaskingRule, MaskType

PARENT = EdgeType("PARENT_OF", "lei", "lei", "CHILD_OF", hierarchical=True, transitive=True)
EMPLOYS = EdgeType("EMPLOYS", "company", "person", "EMPLOYED_BY")
SUBSIDIARY = EdgeType("SUBSIDIARY_OF", "company", "company", "PARENT_COMPANY_OF")
LEI = Entity(name="lei")
COMPANY = Entity(name="company")
ENTITIES = {"lei": LEI}


# -- the type rules ------------------------------------------------------------------------------


def _refusal(new, listed=(), entities=("lei", "company", "person")) -> str:
    with pytest.raises(EntityRefused) as caught:
        check_type(new, list(listed), list(entities))
    return caught.value.code


def test_a_type_joins_the_list_when_its_rules_hold():
    check_type(PARENT, [EMPLOYS], ["lei", "company", "person"])


def test_a_type_name_and_its_inverse_are_upper_snake_case():
    # REQ-2371 (amended 2026-12-02): names follow the Cypher convention for relationship types.
    for name, inverse in (
        ("ParentOf", "CHILD_OF"),
        ("PARENT_OF", "Child"),
        ("parent_of", "CHILD_OF"),
        ("PARENT_OF", "child_of"),
        ("PARENT OF", "CHILD_OF"),
        ("_PARENT_OF", "CHILD_OF"),
        ("PARENT_OF", "1CHILD"),
    ):
        assert _refusal(EdgeType(name, "lei", "lei", inverse)) == "entity.edge_type_bad_name"
    check_type(EdgeType("HAS_SUBSIDIARY_2", "lei", "lei", "SUBSIDIARY_OF"), [], ["lei"])


def test_a_type_is_served_to_cypher_under_its_own_name():
    assert (PARENT.cypher_type, PARENT.inverse_cypher_type) == ("PARENT_OF", "CHILD_OF")


def test_a_type_needs_an_inverse_name_of_its_own():
    assert _refusal(EdgeType("PEER_OF", "lei", "lei", "PEER_OF")) == "entity.edge_type_inverse_same"


def test_a_type_names_entities_that_exist():
    assert _refusal(EdgeType("OWNS", "lei", "asset", "OWNED_BY")) == "entity.not_found"


def test_a_hierarchical_or_transitive_type_relates_an_entity_to_itself():
    for flags in ({"hierarchical": True}, {"transitive": True}):
        new = EdgeType("EMPLOYS", "company", "person", "EMPLOYED_BY", **flags)
        assert _refusal(new) == "entity.edge_type_not_self"


def test_a_name_or_inverse_name_already_on_the_list_is_refused():
    assert _refusal(EdgeType("CHILD_OF", "lei", "lei", "X_OF"), [PARENT]) == (
        "entity.edge_type_name_taken"
    )
    assert _refusal(EdgeType("X_OF", "lei", "lei", "PARENT_OF"), [PARENT]) == (
        "entity.edge_type_name_taken"
    )


def test_a_name_an_entitys_hub_relationship_is_served_under_is_refused():
    assert _refusal(EdgeType("IS_LEI", "lei", "lei", "LEI_OF")) == "entity.edge_type_name_taken"


# -- declarations --------------------------------------------------------------------------------


def test_a_declaration_of_one_type_states_it_from_its_from_column_to_its_to_column():
    [t] = typings(edge_type="PARENT_OF", kind_column=None, kind_map=None, types=[PARENT])
    assert (t.type.name, t.inverted, t.kinds) == ("PARENT_OF", False, None)


def test_a_kind_columns_values_map_to_types_or_their_inverses():
    found = typings(
        edge_type=None,
        kind_column="kind",
        kind_map={
            "IS_DIRECTLY_CONSOLIDATED_BY": "CHILD_OF",
            "IS_ULTIMATELY_CONSOLIDATED_BY": "CHILD_OF",
            "CONSOLIDATES": "PARENT_OF",
        },
        types=[PARENT],
    )
    assert [(t.type.name, t.inverted, t.kinds) for t in found] == [
        ("PARENT_OF", False, ("CONSOLIDATES",)),
        (
            "PARENT_OF",
            True,
            ("IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY"),
        ),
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
    def __init__(self, rows):
        self.rows = rows


class FakeRuntime:
    def __init__(self, con) -> None:
        self.con = con
        self.executed: list[str] = []

    def engine_physical(self, pg_sql: str) -> str:
        return _duck(pg_sql)

    async def execute_engine(self, sql, params=None, *, authorization=None):
        assert authorization is not None
        self.executed.append(sql)
        cur = self.con.execute(sql)
        return _Result(cur.fetchall() if cur.description else [])

    def replica_address(self, *, source_id, schema_name, table_name):
        from provisa.federation.replica_address import ReplicaAddress

        return ReplicaAddress("store", f"{source_id}__{schema_name}__{table_name}")

    async def landed_table_exists(self, *, schema, table):
        return bool(
            self.con.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )


class Signals:
    def __init__(self) -> None:
        self.by_domain: dict[str, str | None] = {}

    async def __call__(self, domain_id, declared):
        return self.by_domain.get(domain_id)


def _duck(sql: str) -> str:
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
            f'"src"."{table}"',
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
        table_ref='"src"."level2"',
        fk_column="parent",
        end=EdgeEnd("level1", "lei", "identifier", "lei"),
        kind_column="kind",
        row_columns=("child",),
        typings=tuple(
            typings(
                edge_type=None,
                kind_column="kind",
                kind_map={
                    "IS_DIRECTLY_CONSOLIDATED_BY": "CHILD_OF",
                    "IS_ULTIMATELY_CONSOLIDATED_BY": "CHILD_OF",
                },
                types=[PARENT],
            )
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
            f"SELECT from_key, type, to_key FROM {store.ref(edge_table(domain))}"
        ).fetchall()
    )


def _key(con, lei: str) -> str:
    return con.execute(_duck(f"SELECT {hub_key_sql('lei', repr('i|lei|' + lei))}")).fetchone()[0]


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
        f"FROM {built.ref(edge_table('gleif'))} WHERE source_row LIKE 'C3%'"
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
        table_ref='"src"."customers"',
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
            f"SELECT display_name, hub_key FROM {store.ref(hub_table('company', 5))}"
        ).fetchall()
    )
    rows = con.execute(
        f"SELECT from_key, type, to_key, score FROM {store.ref(edge_table('crm'))}"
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
    "kind_column": "kind",
}
_INPUT = edge_inputs([_DECL], ["gleif"])[0]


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
        edge_table_id("gleif"), 21, "gleif", "level2", "level2#4", ("parent", "kind")
    )


def _rule_sql(resolved: list[dict], role: str) -> str | None:
    found = [r for r in resolved if r["role_id"] == role and r["table_id"] == _INPUT.link_table_id]
    return found[0]["filter_expr"].sql() if found else None


def test_a_role_not_served_an_input_column_reads_none_of_its_edges():
    out = with_link_rules([], _tables(["r"], hidden="kind"), [_INPUT], ["r"])
    assert _rule_sql(out, "r") == "source_ref <> 'level2#4'"


def test_a_row_rule_on_the_input_table_is_a_semi_join_on_the_source_row():
    rule = sqlglot.parse_one("parent <> 'C3'")
    resolved = [{"role_id": "r", "table_id": 21, "filter_expr": rule, "right": "R"}]
    out = with_link_rules(resolved, _tables(["r"]), [_INPUT], ["r"])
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


def _decl_row(domain: str, **typing) -> dict:
    return {
        "id": 1,
        "domain_id": domain,
        "edge_type": None,
        "kind_map": None,
        **typing,
    }


def test_each_domain_and_type_it_states_generates_a_relationship_through_its_edge_table():
    entities = [{"name": "lei", "term_id": 5}]
    decls = [
        _decl_row("gleif", kind_map={"IS_DIRECTLY_CONSOLIDATED_BY": "CHILD_OF"}),
        _decl_row("treasury", edge_type="PARENT_OF"),
    ]
    tables, rels = edge_build_rows(
        entities, [PARENT], decls, naming_rules=[], role_ids=["r"], built=lambda t: True
    )
    assert sorted(t["table_name"] for t in tables) == [EDGE_TABLE, EDGE_TABLE]
    assert [(r["id"], r["via_table_id"], r["cypher_type"]) for r in rels] == [
        ("entity-edge:PARENT_OF:gleif", edge_table_id("gleif"), "PARENT_OF"),
        ("entity-edge:CHILD_OF:gleif", edge_table_id("gleif"), "CHILD_OF"),
        ("entity-edge:PARENT_OF:treasury", edge_table_id("treasury"), "PARENT_OF"),
        ("entity-edge:CHILD_OF:treasury", edge_table_id("treasury"), "CHILD_OF"),
    ]
    rel = rels[0]
    assert rel["source_table_id"] == rel["target_table_id"]
    assert (rel["via_source_column"], rel["via_target_column"]) == ("from_key", "to_key")
    assert (rel["via_type_column"], rel["via_type_value"]) == ("type", "PARENT_OF")
    assert rel["generated"] is True


def test_a_type_and_its_inverse_are_one_type_read_two_ways():
    # REQ-2371 (amended 2026-12-02): the inverse reads the type's own edges the other way round:
    # from its to entity's hub to its from entity's, discriminated by the type's name, so the two
    # names never hold different edges.
    entities = [{"name": "company", "term_id": 5}, {"name": "person", "term_id": 6}]
    tables, rels = edge_build_rows(
        entities,
        [EMPLOYS],
        [_decl_row("hr", edge_type="EMPLOYED_BY")],
        naming_rules=[],
        role_ids=["r"],
        built=lambda t: True,
    )
    by_type = {r["cypher_type"]: r for r in rels}
    assert sorted(by_type) == ["EMPLOYED_BY", "EMPLOYS"]
    company, person = hub_table("company", 5).id, hub_table("person", 6).id
    forward, inverse = by_type["EMPLOYS"], by_type["EMPLOYED_BY"]
    assert (forward["source_table_id"], forward["target_table_id"]) == (company, person)
    assert (inverse["source_table_id"], inverse["target_table_id"]) == (person, company)
    assert (forward["via_source_column"], forward["via_target_column"]) == ("from_key", "to_key")
    assert (inverse["via_source_column"], inverse["via_target_column"]) == ("to_key", "from_key")
    assert forward["via_type_value"] == inverse["via_type_value"] == "EMPLOYS"
    assert forward["via_table_id"] == inverse["via_table_id"] == edge_table_id("hr")
    assert forward["graphql_field"] != inverse["graphql_field"]


def _lei_label_map(rels: list[dict]):
    """A Cypher label map of the lei hub and the relationships ``rels`` (edge_build_rows rows)
    through the gleif edge table, built as the schema build's cross-domain path builds a
    junction-backed relationship from its row (``label_map._junction_from_rel_dict``)."""
    from provisa.gql.label_map import (
        CypherLabelMap,
        NodeMapping,
        RelationshipMapping,
        _junction_from_rel_dict,
        junction_rel_type,
    )

    hub = hub_table("lei", 5)
    node = NodeMapping(
        label="Lei",
        type_name="Lei",
        domain_label=None,
        table_label="Lei",
        table_id=hub.id,
        source_id="derived",
        id_column="hub_key",
        pk_columns=["hub_key"],
        catalog_name="store",
        schema_name="entities",
        table_name="lei",
        properties={"hub_key": "hub_key"},
    )
    edges = edge_table("gleif")
    tables = {
        edges.id: {
            "source_id": "derived",
            "schema_name": "gleif",
            "table_name": EDGE_TABLE,
            "domain_id": None,
        }
    }
    mapped: dict[str, RelationshipMapping] = {}
    for r in rels:
        via = _junction_from_rel_dict(r, tables, {}, {"derived": "store"})
        assert via is not None
        rel_type = junction_rel_type(via)
        mapped[rel_type] = RelationshipMapping(
            rel_type=rel_type,
            source_label="Lei",
            target_label="Lei",
            join_source_column="hub_key",
            join_target_column="hub_key",
            field_name=r["graphql_field"],
            many=True,
            via=via,
        )
    return CypherLabelMap(nodes={"Lei": node}, relationships=mapped, domains={})


def _cypher_sql(cypher: str, rels: list[dict]) -> str:
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    sql_ast, _, _ = cypher_to_sql(parse_cypher(cypher), _lei_label_map(rels), {})
    return sql_ast.sql(dialect="trino")


def test_cypher_matches_a_types_edges_by_its_name_and_by_its_inverse_the_other_way():
    _, rels = edge_build_rows(
        [{"name": "lei", "term_id": 5}],
        [PARENT],
        [_decl_row("gleif", edge_type="PARENT_OF")],
        naming_rules=[],
        role_ids=["r"],
        built=lambda t: True,
    )
    by_name = _cypher_sql("MATCH (p:Lei)-[:PARENT_OF]->(c:Lei) RETURN p.hub_key, c.hub_key", rels)
    by_inverse = _cypher_sql("MATCH (c:Lei)-[:CHILD_OF]->(p:Lei) RETURN p.hub_key, c.hub_key", rels)
    for sql in (by_name, by_inverse):
        assert "'PARENT_OF'" in sql, sql
        assert "CHILD_OF'" not in sql, sql
    # The parent p is the edge's from end both ways: PARENT_OF reads p from from_key; CHILD_OF,
    # starting at the child c, reaches p through from_key too.
    assert re.search(r"p\.\"?hub_key\"? = \S+\.\"?from_key", by_name) or re.search(
        r"\S+\.\"?from_key\"? = p\.\"?hub_key", by_name
    ), by_name
    assert re.search(r"c\.\"?hub_key\"? = \S+\.\"?to_key", by_inverse) or re.search(
        r"\S+\.\"?to_key\"? = c\.\"?hub_key", by_inverse
    ), by_inverse


def test_no_relationship_is_generated_until_its_hubs_and_edge_table_are_built():
    entities = [{"name": "lei", "term_id": 5}]
    decls = [_decl_row("gleif", edge_type="PARENT_OF")]
    tables, rels = edge_build_rows(
        entities,
        [PARENT],
        decls,
        naming_rules=[],
        role_ids=["r"],
        built=lambda t: t.table_name == EDGE_TABLE,
    )
    assert len(tables) == 1 and rels == []


def test_a_decision_without_options_stores_them_as_sql_null():
    # REQ-2281 (amended 2026-12-01): a relationship's edge decision with no guess yet scored binds
    # its absent options and signals as SQL NULL, never the JSON value null.
    from sqlalchemy.dialects import postgresql

    from provisa.core.schema_org import entity_relationship_edges

    dialect = postgresql.psycopg.dialect()
    for column in (entity_relationship_edges.c.options, entity_relationship_edges.c.signals):
        bind = column.type.dialect_impl(dialect).bind_processor(dialect)
        assert (None if bind is None else bind(None)) is None
