# Copyright (c) 2026 Kenneth Stott
# Canary: eafcc49f-8f81-41ec-b071-9a186ca9a560
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The database the nested comparison is given (REQ-2404: the form of a nested read follows the
indexes it finds), with and without an index on the relationships' child key columns.

Many users may read a database and not change it, so the comparison is played on both. ``drop`` takes
away every index that begins with the key a relationship reads its children by (``CHILD_KEYS``),
and leaves the primary keys and every other index. Nothing tells a product: each finds what is there
as it does at any customer's.

``wide_sql`` makes the second data set: 200 thousand parents with three children each
(nested_forms.WIDE), read by an indexed column of the parent's.

``READER`` is a role of PostgreSQL's that owns nothing and may only read. Provisa connects as it to
show that the index facts need no more (``rights``).
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import competitor_check as cc
import nested_forms as nf
import tlc

# The columns a relationship reads the rows of its many side by, by their table.
CHILD_KEYS = {
    (tlc.TRIPS_TABLE, tlc.TRIP_ZONE),
    (tlc.TRIPS_TABLE, nf.DROPOFF_ZONE),
    (nf.CHILDREN_TABLE, nf.CHILD_PARENT),
}
# Numbers with no factor in common with the number of parents: one walks them in an order of its
# own, so neither a parent's rank nor its children stand beside each other in the table.
_RANKED, _SPREAD = 7_919, 104_729

Rows = Callable[[str], list[dict[str, Any]]]


# --------------------------------------------------------------------------------------------
# The indexes
# --------------------------------------------------------------------------------------------

_INDEXES = """
SELECT c.relname::text AS table_name, x.relname::text AS index_name, a.attname::text AS leads,
       pg_get_indexdef(i.indexrelid) AS definition
FROM pg_index i
JOIN pg_class c ON c.oid = i.indrelid
JOIN pg_class x ON x.oid = i.indexrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = i.indkey[0]
WHERE n.nspname = 'public' AND c.relname = ANY (ARRAY[{tables}])
ORDER BY 1, 2
"""
TABLES = (tlc.ZONES_TABLE, tlc.TRIPS_TABLE, nf.PARENTS_TABLE, nf.CHILDREN_TABLE)


def indexes(rows: Rows) -> list[dict[str, Any]]:
    """Every index of the tables the forms read, with the column each begins with."""
    return rows(_INDEXES.format(tables=", ".join(f"'{t}'" for t in TABLES)))


def on_child_keys(held: Sequence[Mapping[str, Any]]) -> list[str]:
    """The names of the indexes that serve a relationship's child key."""
    return [i["index_name"] for i in held if (i["table_name"], i["leads"]) in CHILD_KEYS]


def drop(rows: Rows, execute: Callable[[str], None]) -> list[str]:
    """Drop the indexes on the child keys: the names of those dropped. None left, or an error."""
    names = on_child_keys(indexes(rows))
    if not names:
        raise RuntimeError("no index is on a child key: there is nothing to take away")
    execute("; ".join(f'DROP INDEX "{name}"' for name in names))
    left = on_child_keys(indexes(rows))
    if left:
        raise RuntimeError(f"still on a child key: {left}")
    return names


# --------------------------------------------------------------------------------------------
# Many parents
# --------------------------------------------------------------------------------------------


def wide_sql() -> str:
    parents, children = nf.PARENTS, nf.PARENTS * nf.CHILDREN
    return (
        f"CREATE TABLE {nf.PARENTS_TABLE} ({nf.PARENT_KEY} integer PRIMARY KEY, "
        f"{nf.PARENT_RANK} integer NOT NULL, name text NOT NULL); "
        f"INSERT INTO {nf.PARENTS_TABLE} SELECT n, (n::bigint * {_RANKED}) % {parents} + 1, "
        f"'parent ' || n FROM generate_series(1, {parents}) n; "
        f"CREATE INDEX ON {nf.PARENTS_TABLE} ({nf.PARENT_RANK}); "
        f"CREATE TABLE {nf.CHILDREN_TABLE} ({nf.CHILD_KEY} integer PRIMARY KEY, "
        f"{nf.CHILD_PARENT} integer NOT NULL, amount numeric(10,2) NOT NULL, label text NOT NULL); "
        f"INSERT INTO {nf.CHILDREN_TABLE} SELECT n, (n::bigint * {_SPREAD}) % {parents} + 1, "
        f"(n % 100000) / 100.0, 'child ' || n FROM generate_series(1, {children}) n; "
        f"CREATE INDEX ON {nf.CHILDREN_TABLE} ({nf.CHILD_PARENT})"
    )


_WIDE_COLUMNS = {
    nf.PARENTS_TABLE: (
        (nf.PARENT_KEY, "integer"),
        (nf.PARENT_RANK, "integer"),
        ("name", "varchar"),
    ),
    nf.CHILDREN_TABLE: (
        (nf.CHILD_KEY, "integer"),
        (nf.CHILD_PARENT, "integer"),
        ("amount", "numeric(10,2)"),
        ("label", "varchar"),
    ),
}


def declare_provisa(config: dict[str, Any]) -> None:
    trips = next(t for t in config["tables"] if t["table"] == tlc.TRIPS_TABLE)
    everyone = trips["columns"][0]["visible_to"]
    for name, columns in _WIDE_COLUMNS.items():
        config["tables"].append(
            {
                "source_id": cc.PROVISA_SOURCE,
                "domain_id": trips["domain_id"],
                "schema": "public",
                "table": name,
                "description": f"The bench's {name.removeprefix('bench_')}",
                "replicate": -1,
                "columns": [
                    {"name": c, "data_type": kind, "visible_to": everyone}
                    | ({"is_primary_key": True} if n == 0 else {})
                    for n, (c, kind) in enumerate(columns)
                ],
            }
        )
    config["relationships"].append(
        {
            "id": "bench-children",
            "alias": "HAS_CHILD",
            "graphql_alias": nf.NAMES["provisa"]["children"],
            "cardinality": "one-to-many",
            "relation_kind": "related",
            "source_table_id": nf.PARENTS_TABLE,
            "source_column": nf.PARENT_KEY,
            "target_table_id": nf.CHILDREN_TABLE,
            "target_column": nf.CHILD_PARENT,
        }
    )


def declare_hasura(metadata: dict[str, Any]) -> None:
    mapped = {
        "remote_table": {"schema": "public", "name": nf.CHILDREN_TABLE},
        "column_mapping": {nf.PARENT_KEY: nf.CHILD_PARENT},
    }
    children = {
        "name": nf.NAMES["hasura"]["children"],
        "using": {"manual_configuration": mapped},
    }
    metadata["sources"][0]["tables"] += [
        {
            "table": {"schema": "public", "name": nf.PARENTS_TABLE},
            "array_relationships": [children],
        },
        {"table": {"schema": "public", "name": nf.CHILDREN_TABLE}},
    ]


# --------------------------------------------------------------------------------------------
# A role that may only read
# --------------------------------------------------------------------------------------------

READER = "bench_reader"
# the bench's own database, on loopback, gone with the run: as its owner's, the name is the password
READER_LOGIN = {"username": READER, "password": READER}


def reader_sql() -> str:
    return (
        f"CREATE ROLE {READER} LOGIN PASSWORD '{READER}'; "
        f"GRANT USAGE ON SCHEMA public TO {READER}; "
        f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {READER}"
    )


def rights(rows: Rows) -> dict[str, Any]:
    """What PostgreSQL says of ``READER``: whether it is a superuser, what it owns, the roles it is
    in, and what it may do to the trips."""
    (said,) = rows(
        f"SELECT r.rolsuper AS superuser, "
        f"(SELECT count(*) FROM pg_class c WHERE c.relowner = r.oid) AS relations_owned, "
        f"(SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) AS member_of, "
        f"has_table_privilege(r.oid, '{tlc.TRIPS_TABLE}', 'SELECT') AS may_select, "
        f"has_table_privilege(r.oid, '{tlc.TRIPS_TABLE}', "
        f"'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') AS may_change "
        f"FROM pg_roles r WHERE r.rolname = '{READER}'"
    )
    return said


def only_reads(said: Mapping[str, Any]) -> bool:
    owns = said["superuser"] or said["relations_owned"] or said["member_of"]
    return bool(said["may_select"]) and not owns and not said["may_change"]
