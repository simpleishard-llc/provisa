# Copyright (c) 2026 Kenneth Stott
# Canary: 2c7e90b5-41fd-4a36-8d02-b95f1e6a70c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""People who know each other and live in cities: a small graph, and statements of the forms a graph
benchmark sends over it (REQ-2404), for the tests of the reads Bolt keeps."""

from __future__ import annotations

import itertools
from typing import Any

ROLES = ["org_admin", "analyst", "masked"]
SETUP = ";".join(
    [
        "CREATE TABLE public.cities (id integer PRIMARY KEY, name text)",
        "INSERT INTO public.cities SELECT n, 'city ' || n FROM generate_series(1, 5) n",
        "CREATE TABLE public.people (id integer PRIMARY KEY, name text, age integer, city_id integer)",
        "INSERT INTO public.people SELECT n, 'person ' || n, 18 + n % 7, 1 + n % 5 "
        "FROM generate_series(1, 40) n",
        "CREATE TABLE public.knows (id integer PRIMARY KEY, src_id integer, dst_id integer, "
        "weight double precision)",
        # Each knows the next, the third after and the seventh after: a graph with cycles.
        "INSERT INTO public.knows SELECT row_number() OVER (ORDER BY n, step), n, "
        "1 + (n + step - 1) % 40, ((n * 13 + step) % 100) / 100.0 "
        "FROM generate_series(1, 40) n, unnest(ARRAY[1, 3, 7]) step",
    ]
)
_COLUMNS = {
    "cities": {"id": "integer", "name": "varchar"},
    "people": {"id": "integer", "name": "varchar", "age": "integer", "city_id": "integer"},
    "knows": {"id": "integer", "src_id": "integer", "dst_id": "integer", "weight": "double"},
}
RELATIONSHIPS: list[dict[str, Any]] = [
    {
        "id": "knows",
        "source_table_id": "people",
        "target_table_id": "people",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "one-to-many",
        "alias": "KNOWS",
        "via_table": "knows",
        "via_source_column": "src_id",
        "via_target_column": "dst_id",
        "via_label_source": "fixed",
    },
    {
        "id": "lives-in",
        "source_table_id": "people",
        "target_table_id": "cities",
        "source_column": "city_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "LIVES_IN",
    },
]


def tables(source_id: str) -> tuple[dict[str, Any], ...]:
    """The graph's tables, of ``source_id``; the masked role reads no name."""
    return tuple(
        {
            "source_id": source_id,
            "domain_id": "sales",
            "schema": "public",
            "table": table,
            "columns": [
                {
                    "name": name,
                    "data_type": kind,
                    "visible_to": ROLES,
                    "is_primary_key": name == "id",
                    **(
                        {
                            "masks": [
                                {"to": ["org_admin", "analyst"], "mask": None},
                                {"mask": {"type": "constant", "value": "***"}},
                            ]
                        }
                        if (table, name) == ("people", "name")
                        else {}
                    ),
                }
                for name, kind in columns.items()
            ],
        }
        for table, columns in _COLUMNS.items()
    )


#: The masked role meets no one older than 22.
RULE = {
    "description": "Test rule.",
    "table_id": "people",
    "role_id": "masked",
    "filter": "age < 23",
}

_P = "(a:People {id: $id})"
_VIA = "-[:KNOWS]->(:People)"
_LAST = "-[:KNOWS]->(z:People) RETURN count(z.id) AS n"
_IDS = [{"id": n} for n in (1, 7, 21)]
_PAIRS = [{"id": 1, "other": 5}, {"id": 7, "other": 9}, {"id": 21, "other": 40}]
#: By name: the statement, and the values each asking of it is sent with.
STATEMENTS: dict[str, tuple[str, list[dict[str, Any]]]] = {
    "node_by_key": (f"MATCH {_P} RETURN a.id AS id, a.name AS name, a.age AS age", _IDS),
    "hop1_rows": (f"MATCH {_P}-[k:KNOWS]->(b:People) RETURN b.id AS id, k.weight AS w", _IDS),
    **{
        f"hop{hops}_count": (f"MATCH {_P}{_VIA * (hops - 1)}{_LAST}", _IDS) for hops in (2, 3, 4, 5)
    },
    "set_hop1_count": (
        "MATCH (a:People)-[:KNOWS]->(b:People) WHERE a.age = $age RETURN count(b.id) AS n",
        [{"age": n} for n in (18, 20, 23)],
    ),
    "rel_filter_node": (
        f"MATCH {_P}-[k:KNOWS]->(b:People) WHERE k.weight > 0.5 RETURN b.id AS id, k.weight AS w",
        _IDS,
    ),
    "rel_filter_all": (
        "MATCH (a:People)-[k:KNOWS]->(b:People) WHERE k.weight > $w "
        "RETURN a.id AS a, b.id AS b, k.weight AS w",
        [{"w": w} for w in (0.25, 0.9, 0.55)],
    ),
    "fk_count": (
        "MATCH (p:People)-[:LIVES_IN]->(c:Cities {id: $city}) RETURN count(p.id) AS n",
        [{"city": n} for n in (1, 2, 5)],
    ),
    "aggregate_2hops": (
        f"MATCH {_P}-[:KNOWS]->(:People)-[:KNOWS]->(c:People)-[:LIVES_IN]->(t:Cities) "
        "RETURN t.name AS city, count(c.id) AS n ORDER BY n DESC, city LIMIT 10",
        _IDS,
    ),
    "variable_1_3": (
        f"MATCH {_P}-[:KNOWS*1..3]->(b:People) RETURN count(DISTINCT b.id) AS n",
        _IDS,
    ),
    "shortest_path": (
        f"MATCH p = shortestPath({_P}-[:KNOWS*..4]->(b:People {{id: $other}})) "
        "RETURN length(p) AS n",
        _PAIRS,
    ),
    "variable_1_3_to_end": (
        "MATCH (a:People)-[:KNOWS*1..3]->(b:People {id: $id}) RETURN count(DISTINCT a.id) AS n",
        _IDS,
    ),
    "variable_1_3_both_ends": (
        f"MATCH {_P}-[:KNOWS*1..3]->(b:People {{id: $other}}) RETURN count(b.id) AS n",
        _PAIRS,
    ),
}


def turns(values: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    """``count`` sets of values, in turn."""
    return list(itertools.islice(itertools.cycle(values), count))
