# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a2c71-6d4e-4b95-a1c7-e05d9b8f2a46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the vector search builds its statements as SQLGlot trees.

* ``cosine_similarity``'s lowered forms (:func:`provisa.vector.similarity.lower`) are built as
  nodes, each dialect's form rendering as the text it was read from before;
* ``search_text``'s reads (:func:`provisa.vector.text_search.search`) are trees, written as
  PostgreSQL text only where the caller's governed read takes a client's statement, and each
  renders on every engine as its former text did;
* the query-vector stages and ``embed()`` take a tree (``embed_text_queries``,
  ``bind_tree_query_vectors``, ``fold_tree``) and read no text; they have no text forms.

``req_913_fixtures/vector_former.json`` holds the former text, captured from the text builders
before they became trees."""

# Requirements: REQ-913, REQ-423, REQ-2002, REQ-2282

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from provisa.vector import embed_fn, similarity, text_search
from provisa.vector.registry import VectorModel, VectorModelRegistry
from provisa.vector.text_embedding import Companion, key_values, row_key
from provisa.vector.text_search import LinkRef, SearchColumn
from tests.unit.test_req_913_store_trees import _refuse_parse, _same_sql

FIXTURE = Path(__file__).with_name("req_913_fixtures") / "vector_former.json"
FORMER: dict[str, list[str]] = json.loads(FIXTURE.read_text(encoding="utf-8"))

# -- cosine_similarity's lowered forms --------------------------------------------------------

GOVERNED = (
    "SELECT d.id, cosine_similarity(d.vec, '[0.5, 0.25, 1.0]', 'mini', 3) AS s, "
    "cosine_similarity(d.vec, d.other, 'mini', 3) AS t FROM docs AS d "
    "ORDER BY provisa_cosine_distance(d.vec, $1, 'mini', 3) LIMIT 4"
)
LOWERINGS = {
    "lower_duckdb": ("duckdb", False),
    "lower_trino": ("trino", False),
    "lower_snowflake": ("snowflake", False),
    "lower_postgres": ("postgres", False),
    "lower_postgres_pgvector": ("postgres", True),
}


@pytest.mark.parametrize("case", sorted(LOWERINGS))
def test_each_lowered_form_renders_as_its_former_text(case, monkeypatch):
    dialect, pgvector = LOWERINGS[case]
    tree = sqlglot.parse_one(GOVERNED, read="postgres")
    _refuse_parse(monkeypatch)
    lowered = similarity.lower(tree, dialect, pgvector=pgvector)
    assert [lowered.sql(dialect=dialect)] == FORMER[case]


def test_every_lowering_case_is_captured():
    assert sorted(k for k in FORMER if k.startswith("lower_")) == sorted(LOWERINGS)


# -- search_text's reads ----------------------------------------------------------------------


def _q(name: str) -> exp.Column:
    return exp.column(exp.to_identifier(name, quoted=True))


def _t(name: str, db: str) -> exp.Table:
    return exp.table_(name, db=db, quoted=True)


LINK = LinkRef(
    ref=_t("entity_links", "dom"),
    source_table=_q("source_table"),
    source_column=_q("source_column"),
    raw_value=_q("raw_value"),
    entity=_q("entity"),
    hub_key=_q("hub_key"),
    norm_value=_q("norm_value"),
    score=_q("score"),
)
COLUMNS = {
    "one_key": SearchColumn(
        companion=Companion(1, "dom", "notes", "body"),
        domain="dom",
        table="notes",
        column="body",
        table_ref=_t("notes", "dom"),
        column_sql=_q("body"),
        key_sql=(_q("id"),),
        state="plain",
        source="s",
        link=LINK,
    ),
    # A quote in a column name, a space in a table name, a two-column key.
    "two_keys": SearchColumn(
        companion=Companion(2, "Dom", "my notes", 'o"k'),
        domain="Dom",
        table="my notes",
        column='o"k',
        table_ref=_t("my notes", "Dom"),
        column_sql=_q('o"k'),
        key_sql=(_q("region"), _q("id")),
        state="plain",
        source="s",
    ),
    # A faked column is searched by keyword only.
    "faked": SearchColumn(
        companion=Companion(3, "dom", "notes", "body"),
        domain="dom",
        table="notes",
        column="body",
        table_ref=_t("notes", "dom"),
        column_sql=_q("body"),
        key_sql=(_q("id"),),
        state="faked",
        source="s",
    ),
}
#: Each case's row keys, nearest the question first; a quote in a key value.
KEYS = {
    "one_key": ["7", "it's 8", "9"],
    "two_keys": [row_key(["eu", "1"]), row_key(["us's", "2"]), row_key(["ap", "3"])],
    "faked": ["7", "8", "9"],
}
QUESTION = "Acme widget O'Neil"


def _sent(case: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The statements ``search`` sends the caller's read for ``case``, no text read on the way."""
    col = COLUMNS[case]
    keys = KEYS[case]
    width = len(col.key_sql)
    sent: list[str] = []

    class Ranked:
        """The store's ranking: ``keys`` nearest first, each with its best chunk's place, its
        text's hash and its distance."""

        def table(self, schema_name: str, table_name: str) -> exp.Table:
            return _t(table_name, schema_name)

        async def read(self, _statement: exp.Expr) -> list[tuple]:
            return [(k, 0, 6, f"h{k}", i / 10) for i, k in enumerate(keys)]

    def keyed(key: str, text: str) -> tuple:
        return (*key_values(key, width), text)

    async def read(sql: str) -> list[tuple]:
        sent.append(sql)
        if len(sent) == 1:
            return [keyed(keys[0], "Acme's widget")]
        if len(sent) == 2 and col.state == "plain":
            return [keyed(keys[1], "O'Neil said"), keyed(keys[2], "widget")]
        return []

    with monkeypatch.context() as refused:
        _refuse_parse(refused)
        asyncio.run(
            text_search.search(
                QUESTION,
                [col],
                [],
                2,
                store=Ranked(),  # pyright: ignore[reportArgumentType]
                model_id="m",
                question_vector=[1.0, 0.0],
                read=read,
                corrected={},
            )
        )
    return sent


@pytest.mark.parametrize("case", sorted(COLUMNS))
def test_each_search_read_is_written_as_its_former_text(case, monkeypatch):
    assert _sent(case, monkeypatch) == FORMER[f"search_{case}"]


@pytest.mark.parametrize("case", sorted(COLUMNS))
def test_each_search_read_renders_on_every_engine_as_its_former_text(case, monkeypatch):
    sent = _sent(case, monkeypatch)
    _same_sql(FORMER[f"search_{case}"], [sqlglot.parse_one(s, read="postgres") for s in sent])


def test_every_search_case_is_captured():
    assert sorted(k for k in FORMER if k.startswith("search_")) == sorted(
        f"search_{c}" for c in COLUMNS
    )


# -- the query-vector stages and embed() take a tree --------------------------------------------

_MODEL = VectorModel("mini", "openai", 3)
_REGISTRY = VectorModelRegistry([_MODEL])


class _Provider:
    async def embed(self, texts: list[str], _model: Any) -> list[list[float]]:
        return [[float(len(t)), 1.0, 0.5] for t in texts]


EMBEDDING = (
    "SELECT id, cosine_similarity(vec, 'acme rockets', 'mini', 3) AS s FROM docs "
    "WHERE cosine_similarity(vec, $1, 'mini', 3) > 0.5"
)


def test_text_queries_are_embedded_in_a_tree_with_no_text_read(monkeypatch):
    tree = sqlglot.parse_one(EMBEDDING, read="postgres")
    _refuse_parse(monkeypatch)
    assert asyncio.run(similarity.embed_text_queries(tree, _REGISTRY, _Provider())) is tree
    written = tree.sql(dialect="postgres")
    assert "COSINE_SIMILARITY(vec, '[12.0, 1.0, 0.5]', 'mini', 3)" in written
    assert "COSINE_SIMILARITY(vec, $1, 'mini', 3)" in written


def test_query_values_are_bound_from_a_tree_with_no_text_read(monkeypatch):
    params = ["rockets"]
    tree = sqlglot.parse_one(EMBEDDING, read="postgres")
    _refuse_parse(monkeypatch)
    got = asyncio.run(similarity.bind_tree_query_vectors(tree, params, _REGISTRY, _Provider()))
    assert got == ["[7.0, 1.0, 0.5]"]


class _Providers:
    async def embed(self, texts: list[str], _model: Any) -> list[list[float]]:
        return [[1.0, 2.0, 3.0] for _ in texts]

    async def reported_version(self, _model: Any) -> str:
        return "v1"


FOLDED = "SELECT embed('mini', 'acme') AS q, embed('mini', title) AS v FROM docs"


def test_embed_calls_are_folded_in_a_tree_with_no_text_read(monkeypatch):
    provider = _Providers()
    tree = sqlglot.parse_one(FOLDED, read="postgres")
    _refuse_parse(monkeypatch)
    folded = asyncio.run(embed_fn.fold_tree(tree, _REGISTRY, lambda _m: provider))
    assert folded.tree is tree
    assert tree.sql(dialect="postgres") == (
        "SELECT CAST(ARRAY[1.0, 2.0, 3.0] AS REAL[]) AS q, title AS v FROM docs"
    )
    assert folded.rows == (embed_fn.RowEmbed(1, "v", "mini"),)
    assert folded.audit == ({"id": "mini", "provider": "openai", "dimensions": 3, "version": "v1"},)


def test_the_text_forms_are_gone():
    """REQ-913: the staged reads take trees, so nothing is left handed text."""
    assert not hasattr(similarity, "bind_query_vectors")
    assert not hasattr(embed_fn, "fold")
    assert not hasattr(embed_fn.Folded, "sql")


def test_a_tree_with_no_embed_call_folds_to_itself_unaudited():
    tree = sqlglot.parse_one("SELECT id FROM docs", read="postgres")
    folded = asyncio.run(embed_fn.fold_tree(tree, _REGISTRY, lambda _m: _Providers()))
    assert (folded.tree, folded.rows, folded.audit) == (tree, (), None)
