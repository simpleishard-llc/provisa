# Copyright (c) 2026 Kenneth Stott
# Canary: 1b6c1e07-9965-40cb-a96d-2ed5e83785c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1986, REQ-1877: a kept statement that names no parameter column is not bound per call."""

# Requirements: REQ-1986, REQ-1877

from __future__ import annotations

from types import SimpleNamespace

import sqlglot

from provisa.api.data import materialization
from provisa.pgwire import _pipeline


async def test_a_kept_statement_naming_no_parameter_column_is_returned_as_it_is(monkeypatch):
    """Nothing in it binds (nf_extractor.bind_parameters returns such a statement as it is), so
    none of the binding's inputs -- the context's or code tables' parameters, the frozen and real
    parameter columns -- is derived for the call."""

    async def _never(*args, **kwargs):
        raise AssertionError("bind_statement ran for a statement with nothing to bind")

    def _no_inputs(*args, **kwargs):
        raise AssertionError("a binding input was derived for a statement with nothing to bind")

    monkeypatch.setattr(materialization, "bind_statement", _never)
    monkeypatch.setattr(_pipeline, "_code_parameters", _no_inputs)
    monkeypatch.setattr(_pipeline, "context_parameters", _no_inputs)
    tree = sqlglot.parse_one('SELECT "order_id" FROM "pg"."public"."orders" LIMIT $1')
    bound = await _pipeline._bound_statement(
        tree,
        [1],
        SimpleNamespace(),
        SimpleNamespace(),
        (7,),
        _no_read,
        code_table_ids=(7,),
        kept_unbound=True,
    )
    assert bound.tree is tree
    assert (bound.params, bound.nf_args, bound.reads) == ([1], {}, {})


async def test_any_other_statement_is_bound_with_the_code_tables_parameters_left_out(monkeypatch):
    seen: dict = {}

    async def _bind(tree, params, state, ctx, table_ids, read_keys, parameters):
        seen.update(table_ids=table_ids, parameters=parameters, read_keys=read_keys)
        return "bound"

    monkeypatch.setattr(materialization, "bind_statement", _bind)
    monkeypatch.setattr(_pipeline, "_code_parameters", lambda state, ids, tree: {"_nf_code"})
    ctx = SimpleNamespace(native_filter_columns={"t": {"_nf_a": "int", "_nf_code": "text"}})
    tree = sqlglot.parse_one('SELECT * FROM "t" WHERE "_nf_a" = 1')
    bound = await _pipeline._bound_statement(
        tree,
        None,
        SimpleNamespace(),
        ctx,
        (7, 9),
        _no_read,
        code_table_ids=(7,),
        kept_unbound=False,
    )
    assert bound == "bound"
    assert seen == {"table_ids": (7, 9), "parameters": {"_nf_a"}, "read_keys": _no_read}


async def _no_read(_tree):
    raise AssertionError("a join key was read for a statement binding none")
