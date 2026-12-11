# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1c8e47-93a2-4f6b-b0e7-2a9f4c61d835
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the governing stage's entitlement, similarity, embed() and column-transform stages
take the governed tree and hand it on, never text.

Each stage is given the statement as a tree and changes it in place, or, for the entitlement
statement, gives a new tree beside it: none writes the statement as text and reads it again. A
client's statement that embeds a literal or applies a column transform is parsed once, where it
enters ``_govern_and_route``.
"""

# Requirements: REQ-913, REQ-2002, REQ-2131, REQ-2219, REQ-430

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.stage2 import GovernanceContext
from provisa.vector.registry import VectorModel, VectorModelRegistry
from tests.unit.test_req_913_pipeline_view_trees import (  # noqa: F401  # the reader fixture
    _govern_raw,
    _statement_parses,
    reader,
)

_MINI = VectorModel(id="mini", provider="openai", dimensions=3, version="2024-01")
_ENRICH = {
    "name": "enrich",
    "arguments": [{"name": "v", "type": "integer"}],
    "output_columns": [{"name": "score", "type": "integer"}],
}


class _Provider:
    async def embed(self, texts, model):
        del model
        return [[float(len(t)), 1.0, 0.0] for t in texts]

    async def reported_version(self, model):
        del model
        return None


def _tree(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


# -- each stage takes the tree and hands it on ----------------------------------------------------


@pytest.mark.asyncio
async def test_embed_folds_the_tree_it_is_given_in_place():  # REQ-2002
    from provisa.vector.embed_fn import fold_tree

    tree = _tree("SELECT embed('mini', 'red') AS v, embed('mini', t.title) AS e FROM t")
    folded = await fold_tree(tree, VectorModelRegistry([_MINI]), lambda _m: _Provider())
    assert folded.tree is tree
    assert not [n for n in tree.find_all(exp.Anonymous) if n.name.lower() == "embed"]
    assert [(r.position, r.name) for r in folded.rows] == [(1, "e")]
    assert "CAST(ARRAY[3.0, 1.0, 0.0] AS REAL[]) AS v" in tree.sql(dialect="postgres")


def test_a_column_transform_folds_the_tree_it_is_given_in_place():  # REQ-2131
    from provisa.codesource.columns_fold import fold_tree

    tree = _tree("SELECT id, enrich(id) FROM t")
    folded = fold_tree(tree, {"enrich": _ENRICH}, lambda command, name: None)
    assert folded.tree is tree
    assert tree.sql(dialect="postgres") == "SELECT id, id AS __provisa_columns_0_0 FROM t"
    assert [c.inputs for c in folded.calls] == [("__provisa_columns_0_0",)]


def test_a_staged_statement_is_read_from_its_tree_never_changed():  # REQ-2131
    from provisa.codesource.columns_stage import holds, stage

    sql = "WITH c AS (SELECT id, enrich(id) FROM t) SELECT * FROM c"
    tree = _tree(sql)
    before = tree.copy()
    assert holds(tree, {"enrich": _ENRICH})
    staged = stage(tree, {"enrich": _ENRICH}, lambda command, name: None)
    assert staged is not None and len(staged.stages) == 1
    assert tree == before


@pytest.mark.asyncio
async def test_a_searched_text_is_embedded_in_the_tree_it_is_given():  # REQ-430
    from provisa.vector import similarity

    tree = _tree("SELECT id FROM docs ORDER BY cosine_similarity(vec, 'red shoes', 'mini', 3)")
    provider = SimpleNamespace(embed=AsyncMock(return_value=[[0.0, 1.0, 0.0]]))
    out = await similarity.embed_text_queries(tree, VectorModelRegistry([_MINI]), provider)
    assert out is tree
    assert "'[0.0, 1.0, 0.0]'" in tree.sql(dialect="postgres")


def test_a_staged_statement_hands_on_trees_and_has_no_text_forms():  # REQ-2131
    """Each stage's read, its key read and the statement as it then runs are trees, restricted,
    renumbered and typed as trees; the text forms are gone."""
    from provisa.codesource import columns_fold, columns_stage
    from provisa.vector import embed_fn, similarity

    tree = _tree(
        "WITH c AS (SELECT id, enrich(id) FROM t WHERE t.k = $2) "
        "SELECT c.id FROM c JOIN o ON c.id = o.cid WHERE c.score > $1"
    )
    staged = columns_stage.stage(tree, {"enrich": _ENRICH}, lambda command, name: None)
    assert staged is not None
    (step,) = staged.stages
    assert isinstance(staged.outer_tree, exp.Select)
    assert isinstance(step.key_read_tree, exp.Select)
    restricted = step.restricted([1, 2])
    assert isinstance(restricted, exp.Select) and restricted is not step.body_tree
    assert columns_stage.stage_columns(
        step.body_tree, lambda _ref: {"id": "integer"}, {"enrich": _ENRICH}
    ) == [("id", "integer"), ("score", "integer")]
    body, given = columns_stage.own_params(step.body_tree.copy(), ["x", "y"])
    assert given == ["y"] and "$1" in body.sql(dialect="postgres")
    for gone in (
        (columns_fold, "fold"),
        (columns_fold.Folded, "sql"),
        (embed_fn, "fold"),
        (embed_fn.Folded, "sql"),
        (similarity, "bind_query_vectors"),
        (columns_stage.Stage, "body"),
        (columns_stage.Stage, "key_read"),
    ):
        assert not hasattr(*gone), gone


_BODY = 'SELECT "secret" AS v FROM "vault"."notes"'
_VIEWS = {"views.v1": _BODY}
_STATE = SimpleNamespace(mv_registry=SimpleNamespace(get=lambda _id: None))


def test_the_entitlement_statement_is_a_tree_beside_the_one_given():  # REQ-2219
    from provisa.mv.view_read import statement_as_read

    tree = _tree("SELECT * FROM views.v1")
    gov = GovernanceContext(table_map={})
    expanded = statement_as_read(tree, _VIEWS, _STATE, gov)
    assert isinstance(expanded, exp.Expr) and expanded is not tree
    assert "vault" in expanded.sql(dialect="postgres")
    assert tree.sql(dialect="postgres") == "SELECT * FROM views.v1"
    plain = _tree("SELECT * FROM other.t")
    assert statement_as_read(plain, _VIEWS, _STATE, gov) is plain


def test_the_pipeline_hands_the_entitlement_stage_its_tree():  # REQ-2219
    from provisa.pgwire import _pipeline

    tree = _tree("SELECT * FROM views.v1")
    state = SimpleNamespace(view_sql_map=_VIEWS, mv_registry=_STATE.mv_registry)
    gov = GovernanceContext(table_map={})
    gov.entitlement_mask = frozenset()
    expanded = _pipeline._entitlement_statement(tree, gov, state)
    assert "vault" in expanded.sql(dialect="postgres")
    gov.entitlement_mask = None
    assert _pipeline._entitlement_statement(tree, gov, state) is tree


# -- end to end: the client's statement is parsed once --------------------------------------------


@pytest.fixture
def transforms_and_models(reader, monkeypatch):  # noqa: F811
    """The reader's state with the column transform ``enrich`` and the model ``mini``."""
    from provisa.pgwire import _pipeline

    monkeypatch.setattr(reader, "column_transforms", {"enrich": _ENRICH}, raising=False)
    monkeypatch.setattr(
        "provisa.api.data.action_exec.admit_command", lambda command, state, role, name: None
    )
    monkeypatch.setattr(
        _pipeline, "vector_registry", AsyncMock(return_value=VectorModelRegistry([_MINI]))
    )
    monkeypatch.setattr(_pipeline, "embedding_provider", lambda _model: _Provider())
    return reader


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        'SELECT o.id, enrich(o.id) FROM "sales"."orders" AS o LIMIT 5',
        "SELECT o.id, embed('mini', 'red') AS v FROM \"sales\".\"orders\" AS o LIMIT 5",
    ],
    ids=["a column transform", "an embedded literal"],
)
async def test_a_statement_the_text_stages_change_is_parsed_once(transforms_and_models, sql):
    await _govern_raw(sql)  # the modules' templates, read
    with _statement_parses() as counts:
        governed = await _govern_raw(sql)
    assert "enrich(" not in governed.lower() and "embed(" not in governed.lower()
    assert counts[sql] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)
