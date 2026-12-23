# Copyright (c) 2026 Kenneth Stott
# Canary: 0d1f6c52-7f7a-4c0e-9b53-2a4e6b1c8d97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows a role reads of a stored view (REQ-2131, REQ-2249) and of a table whose rule reads one,
answered by DuckDB: the stored tables are built by the build's own statement, and the read passes
the governed stages in the order both pipeline routes run them. A rule selects the same rows over
the view as over the table it is written on, and reads its own tables as they are defined and as
they are now (REQ-1366, REQ-2109)."""

# Requirements: REQ-2131, REQ-2249, REQ-1366, REQ-2109, REQ-1163, REQ-263, REQ-266

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import read_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.mv import transform_view_rules as rules_of_views
from provisa.mv.bitemporal_tables import read_versions
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.time_travel import Travel
from provisa.mv.view_read import read_stored_view_tree
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import apply_governance
from tests.unit import test_transform_view_read as stored

pytestmark = pytest.mark.unit

SUPPLIERS, CLEAN, OTHER, GRANTS, IDS = 1, 2, 4, 8, 9

_COLUMNS = {
    SUPPLIERS: ("suppliers", {"id": "integer", "raw_address": "varchar", "region": "varchar"}),
    OTHER: ("other", {"id": "integer", "x": "varchar"}),
    GRANTS: (
        "grants",
        {
            "g": "integer",
            "region": "varchar",
            "on_date": "date",
            "rec": "timestamp",
            "ok": "boolean",
        },
    ),
}
_ROWS = {
    "suppliers": [(1, "a1", "east"), (2, "a2", "west"), (3, "a3", "north"), (4, "a4", "east")],
    "other": [(1, "a"), (2, "b"), (9, "z")],
    # The west was granted in January and is not since February.
    "grants": [
        (1, "west", "2026-01-01", "2026-01-01", True),
        (1, "west", "2026-01-01", "2026-02-01", False),
        (2, "east", "2026-01-01", "2026-01-01", True),
    ],
}
_VIEWS = {
    CLEAN: (
        "clean_suppliers",
        "SELECT s.id, s.raw_address AS city FROM fx.suppliers s",
        {"id": "integer", "city": "varchar"},
    ),
    IDS: ("supplier_ids", "SELECT s.id FROM fx.suppliers s", {"id": "integer"}),
}


@dataclass
class _World:
    """The model, its tables and its built views, as one role's rules read them."""

    rules: dict[int, str]
    views: dict = field(default_factory=lambda: dict(_VIEWS))
    #: The views that keep their history (REQ-1163): stored with no input column beside their own.
    histories: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        named = {i: (n, c) for i, (n, c) in _COLUMNS.items()}
        named |= {i: (n, c) for i, (n, _, c) in self.views.items()}
        filters = {table_id: read_rule(rule) for table_id, rule in self.rules.items()}
        self.gov = GovernanceContext()
        self.gov.table_map = {
            name: i for i, (table, _) in named.items() for name in (f"fx.{table}", table)
        }
        self.gov.all_columns = {i: list(columns.items()) for i, (_, columns) in named.items()}
        self.gov.rls_rules = dict(filters)
        self.state = stored._state(MVStatus.FRESH)
        self.state.role_build_inputs |= {
            "rls_rules": [
                {"role_id": "reader", "table_id": i, "filter_expr": f} for i, f in filters.items()
            ],
            "tables": [stored.registered_table(i, *columns) for i, (_, columns) in named.items()],
        }
        self.state.tables = [
            {
                "id": GRANTS,
                "business_key": ["g"],
                "valid_time": "on_date",
                "recorded_time": "rec",
                "columns": [
                    {"column_name": c, "is_primary_key": c in ("g", "rec")}
                    for c in _COLUMNS[GRANTS][1]
                ],
            }
        ]
        self.con = duckdb.connect()
        self.con.execute("CREATE SCHEMA fx")
        for table, columns in _COLUMNS.values():
            shape = ", ".join(f'"{c}" {t}' for c, t in columns.items())
            self.con.execute(f"CREATE TABLE fx.{table} ({shape})")
            marks = ", ".join("?" * len(columns))
            self.con.executemany(f"INSERT INTO fx.{table} VALUES ({marks})", _ROWS[table])
        self._build()

    def _build(self) -> None:
        self.state.mv_registry = MVRegistry()
        self.state.stored_view_reads, self.state.bitemporal_view_reads = set(), {}
        self.state.view_sql_map = {}
        built: dict[str, list[str]] = {}
        for i, (view, definition, _) in self.views.items():
            key = f"fx.{view}"
            self.state.view_sql_map[key] = f"SELECT * FROM {key}"
            self.state.mv_registry.register(
                MVDefinition(
                    id=f"view-{key}",
                    source_tables=[],
                    target_catalog="c",
                    target_schema="s",
                    target_table=view,
                    sql=definition,
                    semantic_sql=definition,
                    status=MVStatus.FRESH,
                    view_schema="fx",
                    view_table=view,
                )
            )
            sql = definition
            if i in self.histories:
                self.state.bitemporal_view_reads[key] = ("log", "spec")
            else:
                self.state.stored_view_reads.add(key)
                kept = rules_of_views.kept_inputs(
                    definition, self.gov.table_map, rules_of_views.roles_rules(self.state)
                )
                sql = rules_of_views.with_rule_inputs(definition, kept)
            self.con.execute(f"CREATE TABLE {key} AS {_duckdb(sql)}")
            built[view] = [r[0] for r in self.con.execute(f"DESCRIBE {key}").fetchall()]

        async def execute_engine(statement, *, authorization):
            (view,) = [v for v in built if f'"{v}"' in authorization.expected_sql]
            return SimpleNamespace(column_names=built[view])

        self.state.federation_engine.execute_engine = execute_engine

    def rows(self, statement: str, travel: Travel | None = None) -> list[tuple]:
        """``statement``'s rows for the role: governed, then read at its versions, then its stored
        views under the role's rules, in place on one tree, as both routes do."""
        governed = apply_governance(statement, self.gov, session_vars={})
        tree = sqlglot.parse_one(governed, read="postgres")
        read_versions(tree, self.state, self.gov, travel)
        asyncio.run(read_stored_view_tree(tree, self.state, self.gov))
        return sorted(self.con.execute(tree.sql(dialect="duckdb")).fetchall())


def _duckdb(sql: str) -> str:
    return sqlglot.transpile(sql, "postgres", "duckdb")[0]


_EAST = "region = 'east'"
_FROM_ANY = pytest.mark.parametrize("relation", ["fx.suppliers", "fx.clean_suppliers"])

# --- a table of versions a rule reads -------------------------------------------------------------

_GRANTED = {
    "in": "region IN (SELECT g.region FROM fx.grants g WHERE g.ok)",
    "bare in": "region IN (SELECT region FROM fx.grants WHERE ok)",
    "correlated": "EXISTS (SELECT 1 FROM fx.grants g WHERE g.region = suppliers.region AND g.ok)",
}


@_FROM_ANY
@pytest.mark.parametrize("form", _GRANTED)
def test_a_rule_reads_the_current_version_of_a_table(relation, form):
    world = _World({SUPPLIERS: _GRANTED[form]})
    assert world.rows(f"SELECT id FROM {relation}") == [(1,), (4,)]


@_FROM_ANY
@pytest.mark.parametrize("form", _GRANTED)
@pytest.mark.parametrize("hidden", ["region", "ok"])
def test_a_rule_reads_a_column_of_versions_its_reader_does_not_see(relation, form, hidden):
    world = _World({SUPPLIERS: _GRANTED[form]})
    world.gov.visible_columns[GRANTS] = frozenset(set(_COLUMNS[GRANTS][1]) - {hidden})
    assert world.rows(f"SELECT id FROM {relation}") == [(1,), (4,)]


def test_a_rule_over_a_kept_history_reads_the_current_version_of_a_table():
    view = ("clean_suppliers", "SELECT s.id, s.region FROM fx.suppliers s", {"id": "integer"})
    view[2]["region"] = "varchar"
    for rule in _GRANTED.values():
        world = _World({SUPPLIERS: rule}, {CLEAN: view}, frozenset({CLEAN}))
        assert world.rows("SELECT g.id FROM fx.clean_suppliers g") == [(1,), (4,)], rule


@pytest.mark.parametrize("form", _GRANTED)
def test_a_rule_held_through_a_relationship_reads_the_current_version_of_a_table(form):
    world = _World({SUPPLIERS: _GRANTED[form]})
    build = world.state.mv_registry.get("view-fx.clean_suppliers")
    build.sql = build.semantic_sql = stored.CALLED_ONLY
    world.state.relationships = [stored.SUPPLIER_TO_VIEW]
    assert world.rows("SELECT id FROM fx.clean_suppliers") == [(1,), (4,)]


# --- a stored view a rule reads -------------------------------------------------------------------

_RULES_OVER_SUPPLIERS = {
    "id IN (SELECT c.id FROM {} c)": [(1,), (2,)],
    "EXISTS (SELECT 1 FROM {} c WHERE c.id = other.id)": [(1,), (2,)],
    "id NOT IN (SELECT c.id FROM {} c)": [(9,)],
    "NOT EXISTS (SELECT 1 FROM {} c WHERE c.id = other.id)": [(9,)],
}


@_FROM_ANY
@pytest.mark.parametrize("rule", _RULES_OVER_SUPPLIERS)
def test_a_rule_reads_a_stored_view_as_it_is_defined(relation, rule):
    """REQ-1366 (amended 2026-12-18): not through the reader's own row rules."""
    world = _World({OTHER: rule.format(relation), SUPPLIERS: _EAST})
    assert world.rows("SELECT id FROM fx.other") == _RULES_OVER_SUPPLIERS[rule]
    # The view the reader names itself is read under its rules.
    assert world.rows("SELECT id FROM fx.clean_suppliers") == [(1,), (4,)]


@pytest.mark.parametrize(
    ("relation", "column"), [("fx.suppliers", "raw_address"), ("fx.clean_suppliers", "city")]
)
def test_a_rule_reads_a_stored_view_in_clear(relation, column):
    """REQ-1366 (amended 2026-12-18): not through the reader's own masks."""
    world = _World(
        {
            OTHER: f"NOT EXISTS (SELECT 1 FROM {relation} c WHERE c.id = other.id AND c.{column} = 'a2')"
        }
    )
    world.gov.masking_rules[(SUPPLIERS, "raw_address")] = (
        MaskingRule(MaskType.constant, value="***"),
        "varchar",
    )
    assert world.rows("SELECT id FROM fx.other") == [(1,), (9,)]
    assert {city for (city,) in world.rows("SELECT city FROM fx.clean_suppliers")} == {"***"}


def test_a_rule_that_reads_every_column_of_a_stored_view_reads_its_own_columns():
    world = _World({OTHER: "id IN (SELECT * FROM fx.supplier_ids)", SUPPLIERS: _EAST})
    assert world.rows("SELECT id FROM fx.other") == [(1,), (2,)]


def test_a_stored_view_the_rule_on_a_stored_views_input_reads_is_read_as_it_is_defined():
    world = _World({SUPPLIERS: f"id IN (SELECT * FROM fx.supplier_ids) AND {_EAST}"})
    assert world.rows("SELECT id FROM fx.clean_suppliers") == [(1,), (4,)]


# --- the row, inside a rule's subquery and by its kept columns ------------------------------------


@_FROM_ANY
def test_a_bare_column_of_the_row_inside_a_rules_subquery_reads(relation):
    world = _World(
        {SUPPLIERS: "EXISTS (SELECT 1 FROM fx.other o WHERE raw_address = 'a2' AND o.x = 'a')"}
    )
    assert world.rows(f"SELECT id FROM {relation}") == [(2,)]


_HISTORY = (
    "clean_suppliers",
    "SELECT s.id, s.region FROM fx.suppliers s",
    {"id": "integer", "region": "varchar"},
)


@pytest.mark.parametrize("alias", ["o", "suppliers", "other", "clean_suppliers"])
def test_a_rule_over_a_kept_history_reads_its_own_relations_whatever_the_reader_names(alias):
    rule = (
        "EXISTS (SELECT 1 FROM fx.other o WHERE o.id = suppliers.id AND suppliers.region = 'east')"
    )
    world = _World({SUPPLIERS: rule}, {CLEAN: _HISTORY}, frozenset({CLEAN}))
    assert world.rows(f"SELECT {alias}.id FROM fx.clean_suppliers AS {alias}") == [(1,)]


@pytest.mark.parametrize("rule", ["REGION = 'east'", "Region = 'east'", "\"region\" = 'east'"])
def test_a_rule_over_a_kept_history_reads_a_column_as_the_tables_rule_does(rule):
    world = _World({SUPPLIERS: rule}, {CLEAN: _HISTORY}, frozenset({CLEAN}))
    assert world.rows("SELECT id FROM fx.clean_suppliers") == [(1,), (4,)]


@pytest.mark.parametrize(
    "pairs",
    [
        [("s", "region"), ("s", "Region"), ("s", "REGION")],  # DuckDB compares names without case
        [("s", "region"), ("S", "region")],
        [("a__b", "c"), ("a", "b__c")],
        [("a_", "b"), ("a", "_b")],
    ],
)
def test_each_kept_input_is_stored_under_a_name_of_its_own(pairs):
    names = [rules_of_views.rule_input(alias, column) for alias, column in pairs]
    with duckdb.connect() as con:
        items = ", ".join(f'{i} AS "{name}"' for i, name in enumerate(names))
        con.execute(f"CREATE TABLE t AS SELECT {items}")
        held = [r[0] for r in con.execute("DESCRIBE t").fetchall()]
        assert held == names
        for i, name in enumerate(names):
            assert con.execute(f'SELECT "{name}" FROM t').fetchall() == [(i,)]
