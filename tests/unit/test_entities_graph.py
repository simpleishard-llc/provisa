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
declarations that a table states edges (of one type, or by a kind column's values), each source
domain's edge table refreshed incrementally on the serving engine, a hierarchical type refusing a
cycle by name, exclusions applied to edges, the edge table governed by its inputs, and the
relationships between hubs generated through each domain's edge table."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio

import duckdb
import pytest
import sqlglot

from provisa.entities.build import Exclusion, hub_key_sql
from provisa.entities.graph import (
    ROW_SEPARATOR,
    EdgeCycle,
    EdgeExclusion,
    EdgeSource,
    EdgeType,
    check_type,
    edge_select,
    find_cycle,
    typings,
)
from provisa.entities.governance import EdgeInput, edge_inputs, with_link_masks, with_link_rules
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.plans import DeclaredEdges, EdgePlan
from provisa.entities.runner import ScanBook, refresh_edges
from provisa.entities.served import EDGE_TABLE, edge_build_rows, edge_table, edge_table_id
from provisa.security.masking import MaskingRule, MaskType

PARENT = EdgeType("parent_of", "lei", "lei", "child_of", hierarchical=True, transitive=True)
EMPLOYS = EdgeType("employs", "company", "person", "employed_by")
LEI = Entity(name="lei", rules=("trim", "lowercase"))
ENTITIES = {"lei": LEI}


# -- the type rules ------------------------------------------------------------------------------


def _refusal(new, listed=(), entities=("lei", "company", "person")) -> str:
    with pytest.raises(EntityRefused) as caught:
        check_type(new, list(listed), list(entities))
    return caught.value.code


def test_a_type_joins_the_list_when_its_rules_hold():
    check_type(PARENT, [EMPLOYS], ["lei", "company", "person"])


def test_a_type_name_is_lower_snake_case():
    assert _refusal(EdgeType("ParentOf", "lei", "lei", "child_of")) == "entity.edge_type_bad_name"
    assert _refusal(EdgeType("parent_of", "lei", "lei", "Child")) == "entity.edge_type_bad_name"


def test_a_type_needs_an_inverse_name_of_its_own():
    assert _refusal(EdgeType("peer", "lei", "lei", "peer")) == "entity.edge_type_inverse_same"


def test_a_type_names_entities_that_exist():
    assert _refusal(EdgeType("owns", "lei", "asset", "owned_by")) == "entity.not_found"


def test_a_hierarchical_or_transitive_type_relates_an_entity_to_itself():
    for flags in ({"hierarchical": True}, {"transitive": True}):
        new = EdgeType("employs", "company", "person", "employed_by", **flags)
        assert _refusal(new) == "entity.edge_type_not_self"


def test_a_name_or_inverse_name_already_on_the_list_is_refused():
    assert _refusal(EdgeType("child_of", "lei", "lei", "x_of"), [PARENT]) == (
        "entity.edge_type_name_taken"
    )
    assert _refusal(EdgeType("x_of", "lei", "lei", "parent_of"), [PARENT]) == (
        "entity.edge_type_name_taken"
    )


def test_a_name_an_entitys_hub_relationship_is_served_under_is_refused():
    assert _refusal(EdgeType("is_lei", "lei", "lei", "lei_of")) == "entity.edge_type_name_taken"


# -- declarations --------------------------------------------------------------------------------


def test_a_declaration_of_one_type_states_it_from_its_from_column_to_its_to_column():
    [t] = typings(edge_type="parent_of", kind_column=None, kind_map=None, types=[PARENT])
    assert (t.type.name, t.inverted, t.kinds) == ("parent_of", False, None)


def test_a_kind_columns_values_map_to_types_or_their_inverses():
    found = typings(
        edge_type=None,
        kind_column="kind",
        kind_map={
            "IS_DIRECTLY_CONSOLIDATED_BY": "child_of",
            "IS_ULTIMATELY_CONSOLIDATED_BY": "child_of",
            "CONSOLIDATES": "parent_of",
        },
        types=[PARENT],
    )
    assert [(t.type.name, t.inverted, t.kinds) for t in found] == [
        ("parent_of", False, ("CONSOLIDATES",)),
        (
            "parent_of",
            True,
            ("IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY"),
        ),
    ]


@pytest.mark.parametrize(
    "declaration, code",
    [
        ({"edge_type": "sibling_of"}, "entity.edge_type_not_found"),
        ({"edge_type": None}, "entity.edge_declaration_typing"),
        (
            {"edge_type": "parent_of", "kind_column": "k", "kind_map": {"a": "parent_of"}},
            "entity.edge_declaration_typing",
        ),
        ({"kind_column": "k", "kind_map": {}}, "entity.edge_declaration_typing"),
        ({"kind_column": "k", "kind_map": {"a": "nope"}}, "entity.edge_type_not_found"),
        (
            {"kind_column": "k", "kind_map": {"a": "parent_of", "b": "employs"}},
            "entity.edge_declaration_mixed_entities",
        ),
    ],
)
def test_a_declaration_the_list_does_not_type_is_refused_by_name(declaration, code):
    args = {"edge_type": None, "kind_column": None, "kind_map": None, **declaration}
    with pytest.raises(EntityRefused) as caught:
        typings(**args, types=[PARENT, EMPLOYS])
    assert caught.value.code == code


# -- the edge build, on DuckDB -------------------------------------------------------------------


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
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


def _gleif(decl_id: int = 4, domain: str = "gleif") -> EdgeSource:
    return EdgeSource(
        id=decl_id,
        domain_id=domain,
        table_name="level2",
        table_ref='"src"."level2"',
        from_column="child",
        to_column="parent",
        kind_column="kind",
        typings=tuple(
            typings(
                edge_type=None,
                kind_column="kind",
                kind_map={
                    "IS_DIRECTLY_CONSOLIDATED_BY": "child_of",
                    "IS_ULTIMATELY_CONSOLIDATED_BY": "child_of",
                },
                types=[PARENT],
            )
        ),
    )


def _duck(sql: str) -> str:
    from provisa.transpiler.transpile import transpile

    return transpile(sql, "duckdb", generated=False)


def _key(con, value: str) -> str:
    return con.execute(f"SELECT {_duck(hub_key_sql('lei', repr(value)))}").fetchone()[0]


def _edges(con, select: str) -> set[tuple[str, str, str]]:
    rows = con.execute(f"SELECT from_key, type, to_key FROM ({_duck(select)}) e").fetchall()
    return set(rows)


def test_a_mapped_kind_states_its_edge_between_the_hub_keys_of_the_normalized_values(con):
    select = edge_select([_gleif()], ENTITIES, "gleif")
    assert select is not None
    k = {v: _key(con, v) for v in ("a1", "b2", "c3")}
    # "child IS_DIRECTLY_CONSOLIDATED_BY parent" is mapped to child_of: parent parent_of child.
    assert _edges(con, select) == {
        (k["b2"], "parent_of", k["a1"]),
        (k["c3"], "parent_of", k["b2"]),
        (k["c3"], "parent_of", k["a1"]),
    }


def test_an_edge_carries_its_origin_source_and_row(con):
    select = edge_select([_gleif()], ENTITIES, "gleif")
    assert select is not None
    rows = con.execute(
        f"SELECT score, origin, source_domain, source_table, source_ref, source_row "
        f"FROM ({_duck(select)}) e WHERE source_row LIKE 'B2%'"
    ).fetchall()
    assert rows == [
        (
            1.0,
            "declared",
            "gleif",
            "level2",
            "level2#4",
            ROW_SEPARATOR.join(["B2", "C3", "IS_DIRECTLY_CONSOLIDATED_BY"]),
        )
    ]


def test_a_domain_that_declares_nothing_has_no_edges():
    assert edge_select([_gleif()], ENTITIES, "crm") is None


def test_an_excluded_edge_is_never_written(con):
    a1, b2 = _key(con, "a1"), _key(con, "b2")
    select = edge_select(
        [_gleif()],
        ENTITIES,
        "gleif",
        exclusions=[EdgeExclusion("parent_of", b2, a1, "gleif")],
    )
    assert select is not None
    assert (b2, "parent_of", a1) not in _edges(con, select)
    other_domain = edge_select(
        [_gleif()], ENTITIES, "gleif", exclusions=[EdgeExclusion("parent_of", b2, a1, "crm")]
    )
    assert other_domain is not None
    assert (b2, "parent_of", a1) in _edges(con, other_domain)


def test_every_edge_of_an_excluded_hub_entity_is_withheld(con):
    c3 = _key(con, "c3")
    select = edge_select([_gleif()], ENTITIES, "gleif", hub_exclusions=[Exclusion(hub_key=c3)])
    assert select is not None
    assert all(c3 not in (f, t) for f, _, t in _edges(con, select))


def test_a_negative_alias_never_matches_an_edge_end(con):
    entities = {"lei": Entity(name="lei", rules=("trim", "lowercase"), negative_aliases={"b2"})}
    select = edge_select([_gleif()], entities, "gleif")
    assert select is not None
    b2 = _key(con, "b2")
    assert all(b2 not in (f, t) for f, _, t in _edges(con, select))


# -- cycles --------------------------------------------------------------------------------------


def test_find_cycle_names_the_keys_a_cycle_walks():
    assert find_cycle([("a", "b"), ("b", "c")]) is None
    assert find_cycle([("a", "b"), ("b", "c"), ("c", "a")]) == ["a", "b", "c", "a"]
    assert find_cycle([("x", "x")]) == ["x", "x"]


# -- the refresh, incremental, on the engine store -----------------------------------------------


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


def _store(con):
    from provisa.entities.runner import EngineStore

    return EngineStore(FakeRuntime(con), catalog=None, reason="test")


def _plan(sources, exclusions=()) -> EdgePlan:
    return EdgePlan(
        declared=[DeclaredEdges(3, "pg", "src", s) for s in sources],
        types=[PARENT],
        entities=ENTITIES,
        exclusions=list(exclusions),
        hub_exclusions=[],
    )


def _refresh(plan, store, book, signals):
    return asyncio.run(
        refresh_edges(plan, store, book=book, now="2026-11-30 12:00:00", signals=signals)
    )


def _table_edges(con, store, domain="gleif"):
    return set(
        con.execute(
            f"SELECT from_key, type, to_key FROM {store.ref(edge_table(domain))}"
        ).fetchall()
    )


def test_a_refresh_builds_the_domains_edge_table(con):
    store, book = _store(con), ScanBook()
    result = _refresh(_plan([_gleif()]), store, book, Signals())
    assert result.newly_built is True
    assert len(_table_edges(con, store)) == 3
    assert book.edges.state == "built" and book.edges.domains == ("gleif",)


def test_a_domain_is_rebuilt_only_when_its_signal_moved(con):
    store, book, signals = _store(con), ScanBook(), Signals()
    signals.by_domain["gleif"] = "snap-1"
    _refresh(_plan([_gleif()]), store, book, signals)
    con.execute("INSERT INTO src.level2 VALUES ('D4', 'C3', 'IS_DIRECTLY_CONSOLIDATED_BY')")
    _refresh(_plan([_gleif()]), store, book, signals)
    assert book.edges.domains == ()
    assert len(_table_edges(con, store)) == 3
    signals.by_domain["gleif"] = "snap-2"
    _refresh(_plan([_gleif()]), store, book, signals)
    assert book.edges.domains == ("gleif",)
    assert len(_table_edges(con, store)) == 4


def test_an_exclusion_rebuilds_the_domain_though_its_signal_did_not_move(con):
    store, book, signals = _store(con), ScanBook(), Signals()
    signals.by_domain["gleif"] = "snap-1"
    _refresh(_plan([_gleif()]), store, book, signals)
    b2, a1 = _key(con, "b2"), _key(con, "a1")
    _refresh(_plan([_gleif()], [EdgeExclusion("parent_of", b2, a1)]), store, book, signals)
    assert (b2, "parent_of", a1) not in _table_edges(con, store)


def test_a_withdrawn_last_declaration_removes_the_domains_declared_edges(con):
    store, book = _store(con), ScanBook()
    _refresh(_plan([_gleif()]), store, book, Signals())
    _refresh(_plan([]), store, book, Signals())
    assert _table_edges(con, store) == set()


def test_a_hierarchical_type_refuses_a_cycle_by_name(con):
    con.execute("INSERT INTO src.level2 VALUES ('C3', 'A1', 'IS_DIRECTLY_CONSOLIDATED_BY')")
    store, book = _store(con), ScanBook()
    with pytest.raises(EdgeCycle) as caught:
        _refresh(_plan([_gleif()]), store, book, Signals())
    assert caught.value.code == "entity.edge_cycle"
    assert "'parent_of'" in str(caught.value)
    assert book.edges.state == "failed" and "parent_of" in (book.edges.error or "")
    # The cyclic type's edges the refresh wrote are not served.
    assert _table_edges(con, store) == set()


# -- governance ----------------------------------------------------------------------------------


_DECL = {
    "id": 4,
    "table_id": 21,
    "domain_id": "gleif",
    "table_name": "level2",
    "from_column": "child",
    "to_column": "parent",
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
        edge_table_id("gleif"), 21, "gleif", "level2", "level2#4", ("child", "parent", "kind")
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
    assert '"child"' in sql and '"parent"' in sql and '"kind"' in sql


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
        _decl_row("gleif", kind_map={"IS_DIRECTLY_CONSOLIDATED_BY": "child_of"}),
        _decl_row("treasury", edge_type="parent_of"),
    ]
    tables, rels = edge_build_rows(
        entities, [PARENT], decls, naming_rules=[], role_ids=["r"], built=lambda t: True
    )
    assert sorted(t["table_name"] for t in tables) == [EDGE_TABLE, EDGE_TABLE]
    assert [(r["id"], r["via_table_id"], r["cypher_type"]) for r in rels] == [
        ("entity-edge:parent_of:gleif", edge_table_id("gleif"), "PARENT_OF"),
        ("entity-edge:parent_of:treasury", edge_table_id("treasury"), "PARENT_OF"),
    ]
    rel = rels[0]
    assert rel["source_table_id"] == rel["target_table_id"]
    assert (rel["via_source_column"], rel["via_target_column"]) == ("from_key", "to_key")
    assert (rel["via_type_column"], rel["via_type_value"]) == ("type", "parent_of")
    assert rel["generated"] is True


def test_no_relationship_is_generated_until_its_hubs_and_edge_table_are_built():
    entities = [{"name": "lei", "term_id": 5}]
    decls = [_decl_row("gleif", edge_type="parent_of")]
    tables, rels = edge_build_rows(
        entities,
        [PARENT],
        decls,
        naming_rules=[],
        role_ids=["r"],
        built=lambda t: t.table_name == EDGE_TABLE,
    )
    assert len(tables) == 1 and rels == []
