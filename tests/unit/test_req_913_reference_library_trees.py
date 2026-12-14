# Copyright (c) 2026 Kenneth Stott
# Canary: 08178c2b-8405-4fc0-b580-392b783abee2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the reference library builds its statements as SQLGlot trees.

Each tree is the one the statement's former text read as. ``req_913_fixtures/
reference_library_former.json`` holds that text, captured from the code before the change, each
bound value written in as the test binds it. A domain table's definition is read by the engines
its view is built on, so each engine renders the same SQL from its tree as from its former text;
the control-plane statements (a document's rows, the term vectors' indexes, the nearest terms) run
on PostgreSQL alone (REQ-2014), and the caller's read of sections enters the governed pipeline as
PostgreSQL text: each renders the same PostgreSQL as its former text."""

# Requirements: REQ-913, REQ-2185, REQ-2282

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from provisa.reference_library import domain_tables, retrieve, store, terms
from provisa.transpiler.transpile import transpile
from provisa.vector.text_embedding import Companion
from provisa.vector.text_search import SearchColumn

FORMER = json.loads(
    (Path(__file__).with_name("req_913_fixtures") / "reference_library_former.json").read_text(
        encoding="utf-8"
    )
)
#: The engines a domain table's view is built on in the unit lanes.
VIEW_ENGINES = ("postgres", "duckdb", "clickhouse", "trino")


def _postgres(text: str) -> str:
    return sqlglot.parse_one(text, read="postgres").sql(dialect="postgres")


def _same_postgres(text: str, tree: exp.Expr) -> None:
    assert tree.sql(dialect="postgres") == _postgres(text)


@pytest.mark.parametrize("case", sorted(FORMER["view_sql"]))
def test_each_domain_tables_definition_renders_as_its_former_text_on_each_engine(case):
    kind, domain_id = case.split("|", 1)
    text = FORMER["view_sql"][case]
    tree = domain_tables.view_tree(kind, domain_id)
    for engine in VIEW_ENGINES:
        was = transpile(sqlglot.parse_one(text, read="postgres"), engine, generated=False)
        assert transpile(tree.copy(), engine, generated=False) == was, engine
    assert domain_tables.view_sql(kind, domain_id) == _postgres(text)


def test_a_registered_definition_is_recognized_as_its_domains_owned_table():
    for kind in (domain_tables.DOCUMENTS, domain_tables.SECTIONS):
        row = {
            "source_id": domain_tables.DERIVED_SOURCE_ID,
            "schema_name": domain_tables.VIEW_SCHEMA,
            "domain_id": "it's",
            "table_name": domain_tables.table_name(kind, "it's"),
            "view_sql": domain_tables.view_sql(kind, "it's") + ";\n",
        }
        assert domain_tables.owned_kind(row) == kind


def test_a_documents_rows_are_read_as_their_former_text():
    rows = FORMER["rows"]
    document, sections = domain_tables._rows_trees(rows["document_id"])
    _same_postgres(rows["document"], document)
    _same_postgres(rows["sections"], sections)


@pytest.mark.parametrize("schema", [None, "s"])
def test_the_term_vector_index_statements_render_as_their_former_text(schema):
    held = FORMER["store"]
    at = schema or ""
    table = store.TERM_VECTORS
    _same_postgres(held[f"indexed|{at}"], store.indexed_tree(schema, table))
    _same_postgres(held[f"held|{at}"], store.held_dimensions_tree(schema, table))
    dimensions = 3 if schema is None else 3072
    _same_postgres(held[f"index|{dimensions}|{at}"], store.index_tree(dimensions, schema, table))
    _same_postgres(
        held[f"drop|{dimensions}|{at}"], store.drop_index_tree(dimensions, schema, table)
    )


def test_a_control_plane_statement_is_its_tree_rendered_once_in_postgres():
    tree = store.index_tree(3, "s", store.TERM_VECTORS)
    assert store.control_plane_statement(tree).text == tree.sql(dialect="postgres")
    assert store.control_plane_statement(tree)._bindparams == {}


def test_the_nearest_terms_search_renders_as_its_former_text():
    held = FORMER["nearest_terms"]
    tree = terms.nearest_terms_tree(held["query"], held["ids"], held["k"])
    _same_postgres(held["text"], tree)


def _sections_table(
    heading: str | None, page: str | None, path: str | None, parent: str | None
) -> retrieve.SectionTable:
    return retrieve.SectionTable(
        column=SearchColumn(
            companion=Companion(1, "d", "library_sections", "body"),
            domain="d",
            table="library_sections",
            column="body",
            table_ref='"d"."library_sections"',
            column_sql='"body"',
            key_sql=('"id"',),
            state="plain",
            source=None,
        ),
        table=exp.table_("library_sections", db="d", quoted=True),
        key="id",
        body="body",
        heading=heading,
        page=page,
        heading_path=path,
        parent=parent,
    )


def test_the_callers_read_of_sections_renders_as_its_former_text():
    held = FORMER["sections"]
    read = _sections_table("heading", "page", "heading_path", "parent_id").read_tree(held["keys"])
    assert read.sql(dialect="postgres") == held["read"]
    unread = _sections_table(None, None, None, None).read_tree(held["keys"])
    assert unread.sql(dialect="postgres") == held["read_unread"]
