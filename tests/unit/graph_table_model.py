# Copyright (c) 2026 Kenneth Stott
# Canary: 8a1f3d62-5b7e-4c90-a2d4-0e6c9b7f2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The model the GRAPH_TABLE tests read (REQ-2515): tables of three domains and two sources, a
relationship along a foreign key, one of a table to itself, one through a junction with columns of
its own, one of a table to itself through a junction, two of one name between different tables, two domains' tables of one name, and an ontology
Class two tables are grounded in. The state is built as the schema build makes it."""

# Requirements: REQ-2515

from __future__ import annotations

from typing import Any

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.ontology_classes import (
    class_table_id,
    class_tables,
    class_view_key,
    whole_body,
)
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_types import SchemaInput
from provisa.federation.replica_address import ReplicaRoutes
from provisa.gql.pgq.declared import DeclaredGraphs, declared_graph
from provisa.gql.pgq.declaring import whole
from provisa.gql.pgq.tables import ModelTables
from tests.role_state import RoleState
from tests.sql_text import lower_to_catalog_physical, statement_tree

ROLE = "analyst"
CUSTOMERS, PRODUCTS, ORDERS, PURCHASES, PEOPLE, CONTACTS, FRIENDSHIPS = 1, 2, 3, 4, 5, 6, 7
_PARTY, _PARTY_NAME = 50, 51
#: The tables grounded in the ontology Class ``party``, and the id a rule on it is held under.
PARTY_TABLES = (CUSTOMERS, PEOPLE)
PARTY = class_table_id(_PARTY)

#: Table id -> (source, domain, name, its columns (name, type, alias), its rows).
TABLES: dict[int, tuple[str, str, str, list[tuple[str, str, str | None]], list[tuple]]] = {
    CUSTOMERS: (
        "pg",
        "sales",
        "customers",
        [("id", "integer", None), ("name", "varchar", None), ("region", "varchar", None)],
        [(1, "Ada", "EU"), (2, "Bo", "US"), (3, "Cy", "EU")],
    ),
    PRODUCTS: (
        "lake",
        "sales",
        "products",
        [("id", "integer", None), ("name", "varchar", None), ("price", "integer", None)],
        [(10, "tea", 5), (11, "jam", 7), (12, "oil", 9)],
    ),
    ORDERS: (
        "pg",
        "sales",
        "orders",
        [
            ("id", "integer", None),
            ("cust_no", "integer", "customer_id"),
            ("taken_by", "integer", None),
            ("total", "integer", None),
        ],
        [(100, 1, 7, 40), (101, 1, 8, 60), (102, 2, 8, 15), (103, None, 9, 5)],
    ),
    PURCHASES: (
        "pg",
        "sales",
        "purchases",
        [
            ("customer_id", "integer", None),
            ("product_id", "integer", None),
            ("qty", "integer", None),
            ("note", "varchar", None),
        ],
        [(1, 10, 2, "gift"), (1, 11, 1, None), (2, 10, 4, "bulk"), (3, 10, 1, None)],
    ),
    PEOPLE: (
        "pg",
        "hr",
        "people",
        [
            ("id", "integer", None),
            ("name", "varchar", None),
            ("manager_id", "integer", None),
            ("salary", "integer", None),
        ],
        [(7, "Di", 9, 70), (8, "Ed", 7, 80), (9, "Fay", 9, 90)],
    ),
    CONTACTS: (
        "pg",
        "crm",
        "customers",
        [("id", "integer", None), ("name", "varchar", None), ("email", "varchar", None)],
        [(1, "Gus", "g@x"), (2, "Hal", "h@x")],
    ),
    FRIENDSHIPS: (
        "pg",
        "hr",
        "friendships",
        [
            ("person_id", "integer", None),
            ("friend_id", "integer", None),
            ("since", "integer", None),
        ],
        [(7, 8, 2001), (8, 9, 2002), (9, 9, 2003)],
    ),
}


def _relationship(
    rel_id: str, source: int, source_column: str, target: int, target_column: str, **more: Any
) -> dict:
    return {
        "id": rel_id,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": source_column,
        "target_column": target_column,
        "cardinality": "many-to-one",
        "alias": rel_id.split(".")[0].upper(),
        "computed_cypher_alias": rel_id.split(".")[0].upper(),
        "graphql_alias": None,
        "hide_target_meta": False,
        **more,
    }


RELATIONSHIPS = [
    _relationship("placed_by", ORDERS, "cust_no", CUSTOMERS, "id"),
    _relationship("taken_by", ORDERS, "taken_by", PEOPLE, "id"),
    _relationship("reports_to", PEOPLE, "manager_id", PEOPLE, "id"),
    # The same join declared from its other end.
    _relationship("manages", PEOPLE, "id", PEOPLE, "manager_id", cardinality="one-to-many"),
    # One name between two pairs of tables.
    _relationship("same_id.sales", CUSTOMERS, "id", CONTACTS, "id"),
    _relationship("same_id.hr", ORDERS, "taken_by", PEOPLE, "id", graphql_alias="alike"),
    _relationship(
        "purchased",
        CUSTOMERS,
        "id",
        PRODUCTS,
        "id",
        cardinality="one-to-many",
        via_table_id=PURCHASES,
        via_source_column="customer_id",
        via_target_column="product_id",
        via_label_source="fixed",
        via_type_column=None,
        via_type_value=None,
    ),
    _relationship(
        "friend_of",
        PEOPLE,
        "id",
        PEOPLE,
        "id",
        cardinality="one-to-many",
        via_table_id=FRIENDSHIPS,
        via_source_column="person_id",
        via_target_column="friend_id",
        via_label_source="fixed",
        via_type_column=None,
        via_type_value=None,
    ),
]


def rows_of(table_id: int) -> list[dict]:
    """The rows of ``TABLES[table_id]``, by the names SQL serves its columns under."""
    columns, rows = TABLES[table_id][3:]
    return [{(a or n): v for (n, _t, a), v in zip(columns, row, strict=True)} for row in rows]


def tables(
    hidden: dict[int, set[str]] | None = None, keys: dict[int, set[str]] | None = None
) -> list[dict]:
    """The registry's rows; a column of ``hidden`` is served to nobody the tests act as. ``keys``:
    the primary key of a table whose key is not its ``id``."""
    made = []
    for table_id, (source, domain, name, columns, _rows) in TABLES.items():
        made.append(
            {
                "id": table_id,
                "source_id": source,
                "domain_id": domain,
                "schema_name": domain,
                "table_name": name,
                "governance": "pre-approved",
                "write_ops": ["insert"] if table_id == ORDERS else [],
                "write_grants": [
                    {"role": ROLE, "operation": "insert", "columns": ["id"], "row_check": None}
                ],
                "write_returns_rows": False,
                "write_refused_forms": [],
                "columns": [
                    {
                        "column_name": column,
                        "data_type": kind,
                        "alias": alias,
                        "visible_to": ["owner"]
                        if column in (hidden or {}).get(table_id, ())
                        else [ROLE],
                        "writable_by": [ROLE] if (table_id, column) == (ORDERS, "id") else [],
                        "scope": "domain",
                        "native_filter_type": None,
                        "is_primary_key": column in (keys or {}).get(table_id, {"id"}),
                    }
                    for column, kind, alias in columns
                ],
            }
        )
    return made


def state(
    *,
    domain_access: tuple[str, ...] = ("sales", "hr", "crm", "ontology"),
    hidden: dict[int, set[str]] | None = None,
    rules: dict[int, str] | None = None,
    masks: dict[tuple[int, str], dict] | None = None,
    capabilities: tuple[str, ...] = ("full_results",),
    relationships: list[dict] | None = None,
    keys: dict[int, set[str]] | None = None,
    properties: dict[str, list[tuple[int, str]]] | None = None,
    grounded: tuple[int, ...] = PARTY_TABLES,
    graphs: tuple[str, ...] = (),
) -> RoleState:
    """``graphs``: each CREATE PROPERTY GRAPH made over the whole model; ``properties``: those of the
    Class ``party``, each with the columns bound to it; ``grounded``: the tables grounded in it."""
    held = tables(hidden, keys)
    bound = properties or {"name": [(CUSTOMERS, "name"), (PEOPLE, "name")]}
    terms = {_PARTY_NAME + i: name for i, name in enumerate(bound)}
    classes, refused = class_tables(
        held,
        dict.fromkeys(grounded, _PARTY),
        {_PARTY: "party", **terms},
        [(term, *column) for term, name in terms.items() for column in bound[name]],
    )
    assert refused == {}
    for row in classes:
        row.update(governance="pre-approved", write_ops=[], write_returns_rows=False)
        row["write_refused_forms"] = []
    held = [*held, *classes]
    role = {
        "id": ROLE,
        "description": "",
        "capabilities": list(capabilities),
        "domain_access": list(domain_access),
    }
    related = RELATIONSHIPS if relationships is None else relationships
    column_types = {
        t["id"]: [ColumnMetadata(c["column_name"], c["data_type"], True) for c in t["columns"]]
        for t in held
    }

    def context(reader: dict, read: list[dict]) -> Any:
        return build_context(
            SchemaInput(
                tables=read,
                relationships=related,
                column_types=column_types,
                naming_rules=[],
                role=reader,
                domains=[{"id": d} for d in ("sales", "hr", "crm", "ontology")],
                domain_prefix=True,
                source_catalogs={"pg": "pg", "lake": "lake"},
            )
        )

    ctx = context(role, held)
    # As app_loaders.whole_model_context makes it: every column of every table, for no role.
    whole = context(
        {**role, "id": "__model__", "domain_access": ["*", "ontology"]},
        [
            {**t, "columns": [{**c, "visible_to": ["__model__"]} for c in t["columns"]]}
            for t in held
        ],
    )
    return RoleState(
        contexts={ROLE: ctx},
        view_context=whole,
        property_graphs=declared(graphs, whole, held, related),
        rls_contexts={ROLE: RLSContext(rules=rules) if rules else RLSContext.empty()},
        roles={ROLE: role},
        masking_rules=masks or {},
        tables=held,
        relationships=related,
        source_types={"pg": "postgresql", "lake": "duckdb", "__derived__": "postgresql"},
        source_catalogs={"pg": "pg", "lake": "lake"},
        metrics={},
        federation_engine=None,
        class_tables={class_view_key(r): r for r in classes},
        class_bodies={},
        view_sql_map={
            class_view_key(r): lower_to_catalog_physical(whole_body(r), ctx) for r in classes
        },
        role_build_inputs={"withdrawn_tables": []},
        cypher_label_maps={},
        schema_build_cache={
            "tables": held,
            "relationships": related,
            "column_types": column_types,
        },
        security_high=False,
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        replica_routes=ReplicaRoutes(),
        model_stamp=1,
    )


def declared(
    statements: tuple[str, ...], ctx: Any, registry: list[dict], relationships: list[dict]
) -> DeclaredGraphs:
    """The graphs ``statements`` make over the model ``ctx``, each kept as the store keeps it."""
    kept = []
    for statement in statements:
        said = statement_tree(statement)
        made = whole(said, said.this, ModelTables(ctx, registry), relationships)
        kept.append(
            declared_graph(
                {"domain_id": said.this.text("db"), "definition": made.tree.sql("postgres")}
            )
        )
    return DeclaredGraphs(kept, ctx, registry)


def load(connection: Any, attach: Any) -> None:
    """Every table with its rows, each under the catalog of its source (``attach`` makes one)."""
    for source in ("pg", "lake"):
        attach(source)
    for source, domain, name, columns, rows in TABLES.values():
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {source}.{domain}")
        listed = ", ".join(f"{column} {kind}" for column, kind, _alias in columns)
        connection.execute(f"CREATE TABLE {source}.{domain}.{name} ({listed})")
        connection.executemany(
            f"INSERT INTO {source}.{domain}.{name} VALUES ({', '.join('?' * len(columns))})", rows
        )
