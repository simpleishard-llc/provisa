# Copyright (c) 2026 Kenneth Stott
# Canary: 0f2c6a91-58d4-4b7e-9a13-6d0e2c74b8af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Unit tests: the glossary and tag graph as queryable meta-domain metadata.

REQ-1584 registers the glossary views and REQ-1585 the tag graph edges; both bind to
the synthesized ``column_key`` (``table_id || ':' || column_name``) rather than to
``table_columns.id``, which the table upsert replaces wholesale. These run the view SQL
against SQLite so the flags, the key and the traversal are exercised, not just read.
"""

from __future__ import annotations

import re
import sqlite3

import pytest

from provisa.api._meta_seed import META_RELATIONSHIPS
from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS

# The base tables the glossary and tag views read, with exactly the columns they select.
_BASE_DDL = """
CREATE TABLE glossary_terms (
    id TEXT PRIMARY KEY, name TEXT, definition TEXT, calculation_method TEXT, is_abstract BOOLEAN,
    deprecated BOOLEAN, retired BOOLEAN, export_excluded BOOLEAN,
    approved BOOLEAN NOT NULL DEFAULT 0,
    deprecation_asserted BOOLEAN NOT NULL DEFAULT 0, status_reason TEXT, retire_on TEXT,
    tenant_id TEXT);
CREATE TABLE glossary_term_refs (
    id TEXT PRIMARY KEY, term_id TEXT, table_id INTEGER, column_name TEXT, tenant_id TEXT);
CREATE TABLE glossary_term_value_refs (
    id INTEGER PRIMARY KEY, term_id TEXT, table_id INTEGER, column_name TEXT, value TEXT,
    tenant_id TEXT);
CREATE TABLE relationships (
    id TEXT PRIMARY KEY, source_table_id INTEGER, target_table_id INTEGER,
    same_entity BOOLEAN NOT NULL DEFAULT 0, tenant_id TEXT, retired BOOLEAN NOT NULL DEFAULT 0,
    source_column TEXT, target_column TEXT, cardinality TEXT, relation_kind TEXT,
    via_table_id INTEGER);
CREATE TABLE glossary_term_edges (
    id TEXT PRIMARY KEY, from_term_id TEXT, to_term_id TEXT, rel_type TEXT, tenant_id TEXT,
    alias TEXT, status TEXT NOT NULL DEFAULT 'confirmed');
CREATE TABLE entities (
    name TEXT PRIMARY KEY, term_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'resolved',
    retired BOOLEAN NOT NULL DEFAULT 0, tenant_id TEXT);
CREATE TABLE glossary_term_domains (
    id INTEGER PRIMARY KEY, term_id TEXT, domain_id TEXT, tenant_id TEXT);
CREATE TABLE glossary_term_experts (
    id TEXT PRIMARY KEY, term_id TEXT, user_id TEXT, kind TEXT, tenant_id TEXT);
CREATE TABLE registered_tables (
    id INTEGER PRIMARY KEY, source_id TEXT, schema_name TEXT, table_name TEXT,
    alias TEXT, domain_id TEXT, tenant_id TEXT, class_term_id TEXT,
    retired BOOLEAN NOT NULL DEFAULT 0, withdrawn BOOLEAN NOT NULL DEFAULT 0);
CREATE TABLE sources (id TEXT PRIMARY KEY, withdrawn BOOLEAN NOT NULL DEFAULT 0);
CREATE TABLE table_columns (
    id INTEGER PRIMARY KEY, table_id INTEGER, domain_id TEXT, column_name TEXT, data_type TEXT,
    is_primary_key BOOLEAN, alias TEXT, description TEXT, path TEXT, scope TEXT,
    masks TEXT, native_filter_type TEXT, is_foreign_key BOOLEAN,
    is_alternate_key BOOLEAN, object_fields TEXT, visible_to TEXT,
    writable_by TEXT, tenant_id TEXT, retired BOOLEAN NOT NULL DEFAULT 0,
    native_filter_required BOOLEAN, required_by_steward BOOLEAN NOT NULL DEFAULT 0);
CREATE TABLE tag_assignments (
    id TEXT PRIMARY KEY, tag_id TEXT, base_tag_id TEXT, object_type TEXT, source_id TEXT,
    table_id INTEGER, column_name TEXT, relationship_id TEXT, command_name TEXT,
    object_key TEXT, reason TEXT, expires_on TEXT, tenant_id TEXT, product_id TEXT,
    term_id INTEGER, domain_id TEXT);
-- A view of the control plane's own functions; no assignment here is read by its object.
CREATE TABLE tag_objects (
    object_key TEXT PRIMARY KEY, object_id TEXT, domain_id TEXT, read_all_domains TEXT,
    read_any_domains TEXT, read_term_domains TEXT, read_roles TEXT);
CREATE TABLE lineage_edges (
    target_table_id INTEGER, target_column_name TEXT,
    passthrough BOOLEAN NOT NULL DEFAULT 0);
"""

_VIEWS = (
    # First: the other glossary views read each term's domains from it (REQ-1593).
    "_domains",
    "_terms",
    "_term_refs",
    "_term_edges",
    "_experts",
    "table_columns",
    "tag_assignments",
)


class _StringAgg:
    def __init__(self) -> None:
        self.values: list[str] = []

    def step(self, value: str, separator: str) -> None:
        self.separator = separator
        self.values.append(value)

    def finalize(self) -> str:
        return self.separator.join(self.values)


@pytest.fixture
def db() -> sqlite3.Connection:
    """A control plane holding one table, two columns, three terms and four tags."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # The control plane is PostgreSQL; this SQLite build has no STRING_AGG, so the test supplies it.
    conn.create_aggregate("STRING_AGG", 2, _StringAgg)
    conn.executescript(_BASE_DDL)
    for name in _VIEWS:
        # SQLite has no CREATE OR REPLACE VIEW — startup_seed adapts the same way.
        conn.executescript(
            re.sub(
                r"CREATE\s+OR\s+REPLACE\s+VIEW",
                "CREATE VIEW",
                {**_META_TABLE_VIEWS, **ONTOLOGY_TABLE_VIEWS}[name],
            )
        )

    conn.execute(
        "INSERT INTO registered_tables VALUES (7, 'crm', 'public', 'users', 'people', 'sales', 'org1', NULL, 0, 0)"
    )
    conn.executemany(
        "INSERT INTO table_columns (id, table_id, column_name, alias, masks, domain_id,"
        " tenant_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 7, "usr_nm", "user name", "[]", "sales", "org1"),
            (
                2,
                7,
                "ssn",
                "social security number",
                '[{"mask": {"type": "regex"}}]',
                "sales",
                "org1",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO glossary_terms (id, name, definition, is_abstract, deprecated, retired,"
        " export_excluded, tenant_id) VALUES (?, ?, ?, 0, ?, ?, ?, 'org1')",
        [
            # bound to a column -> grounded
            ("t-user", "user name", "The name a person signs in with.", 0, 0, 0),
            # reachable only over an edge from a bound term -> grounded, not rooted
            ("t-party", "party", "A person or organisation.", 0, 0, 0),
            # retired, and export-excluded: both are flags, never predicates
            ("t-old", "legacy name", "Superseded.", 0, 1, 1),
        ],
    )
    conn.execute("INSERT INTO glossary_term_refs VALUES ('r1', 't-user', 7, 'usr_nm', 'org1')")
    conn.execute(
        "INSERT INTO glossary_term_edges (id, from_term_id, to_term_id, rel_type, tenant_id)"
        " VALUES ('e1', 't-user', 't-party', 'KIND_OF', 'org1')"
    )
    conn.executemany(
        "INSERT INTO tag_assignments (id, tag_id, object_type, table_id, column_name,"
        " command_name, tenant_id) VALUES (?, ?, ?, ?, ?, ?, 'org1')",
        [
            ("a1", "pii", "column", 7, "usr_nm", None),
            ("a2", "pii", "column", 7, "ssn", None),
            ("a3", "deprecated", "table", 7, None, None),
            ("a4", "reviewed", "command", None, None, "reindex"),
        ],
    )
    conn.commit()
    return conn


class TestGlossaryMetaViews:
    """REQ-1584: the glossary is SQL, and its refs resolve to the column they bind."""

    def test_grounding_and_rooted_are_computed_by_the_grounding_rule(
        self, db: sqlite3.Connection
    ) -> None:
        rows = {
            r["id"]: r
            for r in db.execute(
                "SELECT id, ref_count, is_rooted, grounding, status FROM _terms_ontology"
            )
        }
        assert (rows["t-user"]["ref_count"], rows["t-user"]["is_rooted"]) == (1, 1)
        assert (rows["t-user"]["grounding"], rows["t-user"]["status"]) == ("grounded", "draft")
        # Grounding is transitive over in-service edges: t-party reaches data without a ref.
        assert (rows["t-party"]["ref_count"], rows["t-party"]["is_rooted"]) == (0, 0)
        assert rows["t-party"]["grounding"] == "grounded"

    def test_a_draft_strictly_between_makes_a_term_pending(self, db: sqlite3.Connection) -> None:
        """REQ-1387 (GROUNDING LOOKS DOWN, STRICTLY BETWEEN), the SQL restatement of
        core.glossary.term_grounding: counterparty reaches data only through draft party, a kind
        of counterparty."""
        db.execute(
            "INSERT INTO glossary_terms (id, name, definition, is_abstract, deprecated, retired,"
            " export_excluded, approved, tenant_id)"
            " VALUES ('t-cp', 'counterparty', 'The other side.', 1, 0, 0, 0, 1, 'org1')"
        )
        db.execute(
            "INSERT INTO glossary_term_edges (id, from_term_id, to_term_id, rel_type, tenant_id)"
            " VALUES ('e2', 't-party', 't-cp', 'KIND_OF', 'org1')"
        )
        grounding = lambda: {  # noqa: E731
            r["id"]: r["grounding"] for r in db.execute("SELECT id, grounding FROM _terms_ontology")
        }
        assert grounding()["t-cp"] == "grounded_pending"
        db.execute("UPDATE glossary_terms SET approved = 1 WHERE id = 't-party'")
        assert grounding()["t-cp"] == "grounded"
        db.execute("UPDATE glossary_terms SET deprecation_asserted = 1 WHERE id = 't-party'")
        assert grounding()["t-cp"] == "not_grounded"  # a deprecated term breaks the chain

    def test_a_class_grounded_in_tables_not_all_joined_as_one_entity_is_a_gap(
        self, db: sqlite3.Connection
    ) -> None:
        """REQ-2141/REQ-2130: three tables, one class term; 7 and 8 joined as the same entity,
        9 not yet -- a gap until a same-entity relationship reaches 9 too."""
        db.execute("UPDATE registered_tables SET class_term_id = 't-party' WHERE id = 7")
        db.executemany(
            "INSERT INTO registered_tables VALUES (?, 'crm', 'public', ?, NULL, 'sales', 'org1', ?, 0, 0)",
            [(8, "accounts", "t-party"), (9, "contacts", "t-party"), (6, "people", "t-user")],
        )
        db.execute(
            "INSERT INTO relationships (id, source_table_id, target_table_id,"
            " same_entity, tenant_id, retired) VALUES ('r78', 7, 8, 1, 'org1', 0)"
        )
        # A relationship not marked same entity joins nothing as one.
        db.execute(
            "INSERT INTO relationships (id, source_table_id, target_table_id,"
            " same_entity, tenant_id, retired) VALUES ('r79', 7, 9, 0, 'org1', 0)"
        )
        gap = lambda: {  # noqa: E731
            r["id"]: r["identity_gap"]
            for r in db.execute("SELECT id, identity_gap FROM _terms_ontology")
        }
        assert gap() == {"t-user": 0, "t-party": 1, "t-old": 0}
        db.execute(
            "INSERT INTO relationships (id, source_table_id, target_table_id,"
            " same_entity, tenant_id, retired) VALUES ('r98', 9, 8, 1, 'org1', 0)"
        )
        assert gap()["t-party"] == 0

    def test_a_parameterized_table_is_no_identity_gap(self, db: sqlite3.Connection) -> None:
        """REQ-2130/2141, identity.identity_gap_ids restated: table 9 is a source operation
        exposed as a table (REQ-1986, a parameter column), never joined one row to one row as
        the same entity, so 7 and 8 joined close t-party's gap."""
        db.execute("UPDATE registered_tables SET class_term_id = 't-party' WHERE id = 7")
        db.executemany(
            "INSERT INTO registered_tables VALUES (?, 'crm', 'public', ?, NULL, 'sales', 'org1', ?, 0, 0)",
            [(8, "accounts", "t-party"), (9, "find_parties", "t-party")],
        )
        db.execute(
            "INSERT INTO table_columns (id, table_id, column_name, native_filter_type,"
            " native_filter_required, tenant_id) VALUES (20, 9, '_nf_status', 'query_param', 0, 'org1')"
        )
        db.execute(
            "INSERT INTO relationships (id, source_table_id, target_table_id,"
            " same_entity, tenant_id, retired) VALUES ('r78', 7, 8, 1, 'org1', 0)"
        )
        row = db.execute("SELECT identity_gap FROM _terms_ontology WHERE id = 't-party'").fetchone()
        assert row["identity_gap"] == 0

    def test_a_retired_or_excluded_term_is_returned_with_its_flag_not_withheld(
        self, db: sqlite3.Connection
    ) -> None:
        row = db.execute(
            "SELECT retired, export_excluded, grounding, status FROM _terms_ontology"
            " WHERE id = 't-old'"
        ).fetchone()
        assert (row["retired"], row["export_excluded"]) == (1, 1)
        # Retired means out of service, so it grounds nothing — but it is still returned.
        assert (row["grounding"], row["status"]) == ("not_grounded", "retired")

    def test_entity_kind_is_the_kind_of_the_terms_entity_block(
        self, db: sqlite3.Connection
    ) -> None:
        """REQ-2281 (AN ENTITY IS A PROPERTY OF ITS TERM): a term with an entity carries its kind;
        a term with none, or with a retired one, carries NULL."""
        db.execute(
            "INSERT INTO entities (name, term_id, kind, tenant_id)"
            " VALUES ('user', 't-user', 'keyed', 'org1')"
        )
        db.execute(
            "INSERT INTO entities (name, term_id, kind, retired, tenant_id)"
            " VALUES ('old', 't-old', 'resolved', 1, 'org1')"
        )
        kinds = {
            r["id"]: r["entity_kind"]
            for r in db.execute("SELECT id, entity_kind FROM _terms_ontology")
        }
        assert kinds == {"t-user": "keyed", "t-party": None, "t-old": None}

    def test_a_ref_resolves_to_its_column_over_the_synthesized_key(
        self, db: sqlite3.Connection
    ) -> None:
        row = db.execute(
            "SELECT r.column_key, c.alias, c.masks"
            " FROM _term_refs_ontology r"
            " JOIN table_columns_meta c ON c.column_key = r.column_key"
        ).fetchone()
        assert row["column_key"] == "7:usr_nm"
        assert (row["alias"], row["masks"]) == ("user name", "[]")

    def test_a_ref_carries_the_names_sql_serves_its_table_and_column_by(
        self, db: sqlite3.Connection
    ) -> None:
        """REQ-2174: read with the ref, whether or not its table's and its column's own rows are
        the reader's; None where no alias is set, and where a ref outlived its column."""
        db.execute(
            "INSERT INTO registered_tables VALUES"
            " (8, 'crm', 'public', 'orders', NULL, 'sales', 'org1', NULL, 0, 0)"
        )
        db.execute(
            "INSERT INTO table_columns (id, table_id, column_name, domain_id, tenant_id)"
            " VALUES (3, 8, 'status', 'sales', 'org1')"
        )
        db.executemany(
            "INSERT INTO glossary_term_refs VALUES (?, 't-user', ?, ?, 'org1')",
            [("r2", 8, "status"), ("r3", 7, "gone")],
        )
        rows = db.execute(
            "SELECT column_key, table_name, table_alias, column_name, column_alias"
            " FROM _term_refs_ontology ORDER BY column_key"
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("7:gone", "users", "people", "gone", None),
            ("7:usr_nm", "users", "people", "usr_nm", "user name"),
            ("8:status", "orders", None, "status", None),
        ]

    def test_the_edge_view_names_both_endpoints_beside_their_ids(
        self, db: sqlite3.Connection
    ) -> None:
        row = db.execute("SELECT from_term, to_term, rel_type FROM _term_edges_ontology").fetchone()
        assert (row["from_term"], row["to_term"], row["rel_type"]) == (
            "user name",
            "party",
            "KIND_OF",
        )


class TestTagGraphMetaJoins:
    """REQ-1585: term -> column -> tag closes in one traversal, and only for columns."""

    def test_a_non_column_assignment_has_a_null_column_key(self, db: sqlite3.Connection) -> None:
        keys = {
            r["id"]: r["column_key"]
            for r in db.execute("SELECT id, column_key FROM tag_assignments_meta")
        }
        assert keys == {"a1": "7:usr_nm", "a2": "7:ssn", "a3": None, "a4": None}

    def test_traversing_from_a_term_reaches_only_the_column_level_tags(
        self, db: sqlite3.Connection
    ) -> None:
        rows = db.execute(
            "SELECT a.id, a.tag_id FROM _terms_ontology t"
            " JOIN _term_refs_ontology r ON r.term_id = t.id"
            " JOIN tag_assignments_meta a ON a.column_key = r.column_key"
            " WHERE t.id = 't-user'"
        ).fetchall()
        # a1 alone: a2 is another column, a3/a4 carry no column key at all.
        assert [(r["id"], r["tag_id"]) for r in rows] == [("a1", "pii")]

    @pytest.mark.parametrize(
        "rel_id,source,target",
        [
            ("meta:table_columns:_term_refs", "table_columns", "_term_refs"),
            ("ontology:_term_refs:table_columns", "_term_refs", "table_columns"),
            ("meta:table_columns:tag_assignments", "table_columns", "tag_assignments"),
            ("meta:tag_assignments:table_columns", "tag_assignments", "table_columns"),
        ],
    )
    def test_the_column_level_edges_are_registered_on_the_shared_key(
        self, rel_id: str, source: str, target: str
    ) -> None:
        rel = next(r for r in META_RELATIONSHIPS if r[0] == rel_id)
        assert (rel[2], rel[7]) == (source, target)
        # Both sides join on column_key, never on the surrogate table_columns.id.
        assert (rel[3], rel[4]) == ("column_key", "column_key")

    def test_a_columns_tags_hang_off_the_column_not_its_glossary_ref(self) -> None:
        """_term_refs is a junction (term -> column): nothing hangs off it, so a column's
        tags are reached from table_columns alone."""
        assert not [
            r[0] for r in META_RELATIONSHIPS if {r[2], r[7]} == {"_term_refs", "tag_assignments"}
        ]
