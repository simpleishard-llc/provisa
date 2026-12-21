# Copyright (c) 2026 Kenneth Stott
# Canary: 06927718-66a9-4879-a497-c81292b3fed5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1161 (amended 2026-12-20, A BAD QUERY SHOWS NO LINEAGE): Statement Lineage refuses a
statement it cannot trace, naming what could not be resolved, and never answers with a result box
that has no edges."""

from __future__ import annotations

import pytest

from provisa.api.admin.lineage_router import statement_graph
from provisa.lineage.statement import UntraceableStatement

RELATIONS = ["pet_store.pets", "pet_store.users"]
COLUMNS = {"pet_store.pets": ["id", "name", "region"], "pet_store.users": ["id", "name"]}
ENRICH = {
    "enrich": {
        "name": "enrich",
        "arguments": [
            {
                "name": "input",
                "arg_kind": "result_set",
                "columns": [{"name": "id"}, {"name": "region"}],
            }
        ],
        "output_columns": [{"name": "id"}, {"name": "embedding"}],
    }
}


def _graph(sql: str, commands: dict | None = None, views: list | None = None):
    return statement_graph(
        sql, commands or {}, views=views or [], relations=RELATIONS, columns=COLUMNS
    )


def test_the_old_lineage_page_default_is_refused_naming_both_unknown_relations() -> None:
    # The page's former opening query: orders is not in the model, nor is the relation the
    # command is asked to read. It used to draw a result box with no edges.
    sql = (
        "SELECT o.id, e.embedding, upper(e.geo) AS geo_u\n"
        "FROM orders o JOIN enrich('main.public.orders') e ON o.id = e.id"
    )
    with pytest.raises(UntraceableStatement) as refused:
        _graph(sql, ENRICH)
    assert str(refused.value) == (
        "Statement Lineage cannot trace this statement: "
        "the model holds no relation orders, no relation main.public.orders"
    )


def test_a_table_function_the_model_does_not_hold_is_refused_as_a_command() -> None:
    with pytest.raises(UntraceableStatement, match="the model holds no command nope"):
        _graph("SELECT x FROM nope(1) AS n")


def test_a_statement_with_no_result_column_from_a_source_is_refused() -> None:
    with pytest.raises(UntraceableStatement, match="no result column derives from a source"):
        _graph("SELECT 1 AS x")


def test_an_unparseable_statement_is_refused() -> None:
    with pytest.raises(UntraceableStatement, match="could not parse SQL for lineage"):
        _graph("NOT ((( valid")


def test_a_cte_of_the_statement_is_its_own_not_an_unknown_relation() -> None:
    g = _graph("WITH a AS (SELECT name FROM pet_store.pets) SELECT name FROM a")
    assert g.outputs == ["name"]


def test_a_registered_command_over_a_registered_relation_traces() -> None:
    g = _graph("SELECT e.embedding FROM enrich('pet_store.pets') e", ENRICH)
    assert {e.source for e in g.edges} >= {"pet_store.pets.id", "pet_store.pets.region"}


def test_a_star_stands_for_the_registered_columns_of_what_it_reads() -> None:
    g = _graph("SELECT * FROM pet_store.pets")
    assert g.outputs == ["id", "name", "region"]
    assert ("pet_store.pets.name", "name") in {(e.source, e.target) for e in g.edges}


def test_a_qualified_star_stands_for_its_own_relation_only() -> None:
    g = _graph("SELECT u.* FROM pet_store.users u JOIN pet_store.pets p ON p.id = u.id")
    assert g.outputs == ["id", "name"]
    assert {e.source for e in g.edges} == {"pet_store.users.id", "pet_store.users.name"}


def test_a_bare_name_two_relations_share_is_not_resolved() -> None:
    with pytest.raises(UntraceableStatement, match="relation pets"):
        statement_graph(
            "SELECT name FROM pets",
            {},
            relations=["pet_store.pets", "shelter.pets"],
            columns={},
        )
