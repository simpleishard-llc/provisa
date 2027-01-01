# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2268cb-fced-4cf2-a019-78235bda29a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Statement-text forms of the compiler's tree steps, for tests that state a statement and its
expected rewrite as SQL text.

REQ-913: the pipeline hands each step the statement's tree, so the compiler keeps no text form of
these steps. A test reads its statement here, runs the tree step, and writes the result back; a
step that changed nothing hands the statement back as it was written, as the text forms did."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import json_instants, native_nested, native_subtype, sql_rewrite


def _read(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _written(tree: exp.Expr) -> str:
    return tree.sql(dialect="postgres")


def parse_marked(sql: str, read: Any = "postgres") -> exp.Expr:
    """``sqlglot.parse_one`` of a statement whose views may be expanded marked, as a test states
    one. An error parsing it is the error the statement raises read without its marks, so no
    error a test reports holds a mark (REQ-039)."""
    from sqlglot.errors import ParseError, SqlglotError

    from provisa.compiler.view_expand import VIEW_MARK, without_marks

    try:
        return sqlglot.parse_one(sql, read=read)
    except SqlglotError:
        if VIEW_MARK not in sql:
            raise
    sqlglot.parse_one(without_marks(sql), read=read)
    raise ParseError("a statement whose views were expanded could not be read") from None


def statement_tree(sql: str | exp.Expr, read: Any = "postgres") -> exp.Expr:
    """The statement a test states as text, read once (:func:`parse_marked`); a tree is taken as
    it is. REQ-913: the compiler's view stages and governance take only trees."""
    return sql if isinstance(sql, exp.Expr) else parse_marked(sql, read=read)


def apply_governance(sql: str | exp.Expr, *args: Any, **kwargs: Any) -> str:
    """``stage2.apply_governance`` of a statement a test states as text, read once
    (:func:`statement_tree`); a tree is handed over as it is."""
    from provisa.compiler import stage2

    return stage2.apply_governance(statement_tree(sql), *args, **kwargs)


def normalize_table_refs(sql: str, ctx: Any) -> str:
    return _written(sql_rewrite.normalized_tables(_read(sql), ctx))


def rewrite_semantic_to_physical(sql: str, ctx: Any) -> str:
    return _written(sql_rewrite.lowered_to_physical(_read(sql), ctx))


def lower_to_catalog_physical(sql: str, ctx: Any) -> str:
    return _written(sql_rewrite.lowered_to_catalog_physical(_read(sql), ctx))


def rewrite_semantic_to_catalog_physical(sql: str, ctx: Any) -> str:
    return _written(sql_rewrite.renamed_to_catalog_physical(_read(sql), ctx))


def qualify_with_catalogs(sql: str, ctx: Any) -> str:
    return _written(sql_rewrite.catalogs_qualified(_read(sql), ctx))


def derive_result_shape(sql: str, *args: Any, **kwargs: Any) -> Any:
    from provisa.compiler import result_shape

    return result_shape.derive_result_shape(_read(sql), *args, **kwargs)


def parameter_types(sql: str, *args: Any) -> Any:
    from provisa.compiler import parameter_types as module

    return module.parameter_types(_read(sql), *args)


def _changed(sql: str, step: Any, *args: Any) -> str:
    tree = _read(sql)
    return _written(tree) if step(tree, *args) else sql


def translate_epoch_temporal_columns(sql: str, epoch_columns: Any) -> str:
    return _changed(sql, sql_rewrite.translate_epoch_temporal_columns_tree, epoch_columns)


def state_json_instants(sql: str, instant_columns: Any) -> str:
    return _changed(sql, json_instants.state_json_instants_tree, instant_columns)


def mark_native_nested_reads(sql: str, nested_columns: Any) -> str:
    return _changed(sql, native_nested.mark_native_nested_reads_tree, nested_columns)


def mark_subtype_operations(sql: str, subtype_columns: Any) -> str:
    return _changed(sql, native_subtype.mark_subtype_operations_tree, subtype_columns)


def mark_subtype_reads(sql: str, read_columns: Any) -> str:
    return _changed(sql, native_subtype.mark_subtype_reads_tree, read_columns)


# REQ-913: the optimize stage's steps take the statement's tree (pgwire._pipeline
# _optimize_and_route and the steps it calls). A step that changed nothing hands the statement
# back as it was written.


def _in_place(sql: str, step: Any, *args: Any, **kwargs: Any) -> str:
    tree = _read(sql)
    written = _written(step(tree, *args, **kwargs))
    return sql if written == _written(_read(sql)) else written


@dataclass(frozen=True)
class TextReinjected:
    """A view's answer (``mv.view_reinject.Reinjected``) with its statement written."""

    sql: str
    mv: Any
    match: str


def reinject(sql: str, *args: Any, **kwargs: Any) -> TextReinjected | None:
    """``held``: how the engine holds each table's columns; every one exactly when not given."""
    from provisa.mv import view_reinject
    from provisa.mv.exactness import ColumnsHeld

    kwargs.setdefault("held", lambda _relation: ColumnsHeld())
    hit = view_reinject.reinject(_read(sql), *args, **kwargs)
    return None if hit is None else TextReinjected(_written(hit.tree), hit.mv, hit.match)


def rewrite_over(sql: str, *args: Any) -> str | None:
    from provisa.mv import aggregate_catalog

    rewritten = aggregate_catalog.rewrite_over(_read(sql), *args)
    return None if rewritten is None else _written(rewritten)


def rewrite_aggregate_query(sql: str, *args: Any) -> tuple[str, Any] | None:
    from provisa.mv import aggregate_catalog

    hit = aggregate_catalog.rewrite_aggregate_query(_read(sql), *args)
    return None if hit is None else (_written(hit[0]), hit[1])


@dataclass(frozen=True)
class TextBound:
    """``nf_extractor.Bound`` with its statement written."""

    sql: str
    params: list[Any]
    nf_args: dict[str, Any]
    reads: dict[str, tuple[str, dict[str, Any]]]


class TextBinding:
    """``nf_extractor.bind_parameters``'s binding of a statement given as text."""

    def __init__(self, binding: Any) -> None:
        self._binding = binding

    @property
    def joins(self) -> Any:
        return self._binding.joins

    @property
    def assigned(self) -> Any:
        return self._binding.assigned

    def bound(self, keys: Any = None) -> TextBound:
        bound = self._binding.bound(keys)
        return TextBound(_written(bound.tree), bound.params, bound.nf_args, bound.reads)


def bind_parameters(sql: str, *args: Any, **kwargs: Any) -> TextBinding:
    from provisa.compiler import nf_extractor

    return TextBinding(nf_extractor.bind_parameters(_read(sql), *args, **kwargs))


def extract_nf_args(sql: str, *args: Any) -> tuple[str, list[Any], dict[str, Any]]:
    from provisa.compiler import nf_extractor

    tree, params, nf_args = nf_extractor.extract_nf_args(_read(sql), *args)
    return _written(tree), params, nf_args


def find_api_table_names(sql: str) -> list[str]:
    from provisa.compiler import nf_extractor

    return nf_extractor.find_api_table_names(_read(sql))


def drop_union_branches_for_table(sql: str, table_name: str) -> str:
    from provisa.compiler import nf_extractor

    return _in_place(sql, nf_extractor.drop_union_branches_for_table, table_name)


def apply_dropped_tables(sql: str, dropped: Any) -> str:
    from provisa.compiler import nf_extractor

    return _in_place(sql, nf_extractor.apply_dropped_tables, dropped)


def read_logs(sql: str, *args: Any) -> str:
    from provisa.mv import bitemporal_capture

    return _in_place(sql, bitemporal_capture.read_logs, *args)


def lift(sql: str, *args: Any, **kwargs: Any) -> tuple[str, Any]:
    """``time_travel.lift`` of a statement given as text: ``(sql, travel)``, the statement handed
    back as written when no reference carried arguments."""
    from provisa.mv import time_travel

    tree = _read(sql)
    travel = time_travel.lift(tree, *args, **kwargs)
    return (_written(tree) if travel.by_alias else sql), travel


def read_versions(sql: str, *args: Any) -> str:
    from provisa.mv import bitemporal_tables

    tree = _read(sql)
    return _written(tree) if bitemporal_tables.read_versions(tree, *args) else sql


def read_snapshots(sql: str, *args: Any) -> str:
    from provisa.mv import time_travel

    return _in_place(sql, time_travel.read_snapshots, *args)


def read_views_at(sql: str, *args: Any) -> str:
    from provisa.mv import view_read

    return _in_place(sql, view_read.read_views_at, *args)


def unnarrowed_view_bodies(sql: str, *args: Any, **kwargs: Any) -> Any:
    from provisa.mv import view_read

    return view_read.unnarrowed_view_bodies(_read(sql), *args, **kwargs)


def would_materialize_optimize(sql: str, *args: Any, **kwargs: Any) -> bool:
    from provisa.api.data import materialization

    return materialization.would_materialize_optimize(_read(sql), *args, **kwargs)


def direct_tables(state: Any, table_ids: Any, sql: str) -> list[dict]:
    from provisa.codesource import direct

    return direct.direct_tables(state, table_ids, _read(sql))


def direct_parameters(state: Any, table_ids: Any, sql: str) -> set[str]:
    from provisa.codesource import direct

    return direct.parameters(state, table_ids, _read(sql))


def sparql_pushed_arguments(endpoint: Any, sql: str, table: str) -> dict[str, str]:
    from provisa.sparql import pushdown

    return pushdown.pushed_arguments(endpoint, _read(sql), table)


def narrowed_query(query_template: str, sql: str, *args: Any) -> str | None:
    from provisa.sparql import pushdown

    return pushdown.narrowed_query(query_template, _read(sql), *args)


def quickbooks_pushed_arguments(endpoint: Any, sql: str, table: str) -> dict[str, Any]:
    from provisa.quickbooks import pushdown

    return pushdown.pushed_arguments(endpoint, _read(sql), table)


async def materialize_api_to_engine_cache(sql: str, *args: Any, **kwargs: Any) -> Any:
    from provisa.api.data import materialization

    return await materialization._materialize_api_to_engine_cache(_read(sql), *args, **kwargs)


_KEPT: dict[str, tuple[exp.Expr, str]] = {}


def entry_statement(sql: str, params: list | None = None) -> Any:
    """``sql`` as the compiled pipeline entry takes a statement (REQ-913,
    ``compiler.params.EntryStatement``): its tree, its rendering and ``params``. Read once per
    text and the tree shared by every call, as a surface keeps its translated statement and hands
    each request the same tree, so a test counting the pipeline's parses counts none of its own
    after the first."""
    from provisa.compiler.params import EntryStatement

    if sql not in _KEPT:
        tree = _read(sql)
        _KEPT[sql] = (tree, _written(tree))
    tree, text = _KEPT[sql]
    return EntryStatement(tree, text, tuple(params or ()))


def entry_parts(statement: Any) -> tuple[str, list | None]:
    """``(sql, exec_params)`` of a statement the compiled pipeline entry was given: its text and
    its bound values (None for none), as a stand-in for the entry records them."""
    return statement.text, statement.exec_params


def compiled_query(sql: str, **fields: Any) -> Any:
    """A ``CompiledQuery`` of ``sql`` carrying its tree, as the compiler builds one
    (``sql_gen.compiled_statement``, REQ-913), for a test that states its statement as text. A
    field the test does not state is empty (no values, no columns, no sources)."""
    from provisa.compiler.sql_types import CompiledQuery

    stated: dict[str, Any] = {
        "params": [],
        "root_field": "",
        "columns": [],
        "sources": set(),
        **fields,
    }
    return CompiledQuery(sql=sql, built=(sql, _read(sql)), **stated)


def validate_sql(sql: str | exp.Expr, *args: Any, **kwargs: Any) -> Any:
    """``sql_validator.validate_sql`` of a statement read as a client's statement is read where
    it is received (``sql_validator.READ``); a tree is handed over as it is."""
    from provisa.compiler import sql_validator

    tree = sql if isinstance(sql, exp.Expr) else parse_marked(sql, read=sql_validator.READ)
    return sql_validator.validate_sql(tree, *args, **kwargs)


def expand_view_refs(sql: str, view_sql_map: Any, *, mark: bool = False, **kwargs: Any) -> str:
    """``view_expand.expanded_statement`` of a statement read once -- as the validator reads it
    when ``mark`` (``sql_validator.READ``), else as PostgreSQL; the statement as it was written
    when it reads no view."""
    from provisa.compiler.sql_validator import READ
    from provisa.compiler.view_expand import expanded_statement

    tree = parse_marked(sql, read=READ if mark else "postgres")
    expanded = expanded_statement(tree, view_sql_map, mark=mark, **kwargs)
    return sql if expanded is None else _written(expanded)


def read_stored_views(sql: str, state: Any, gov: Any, travel: Any = None) -> Any:
    """``view_read.read_stored_view_tree`` of a governed statement read once: awaitable, the
    statement as it was written when no stored view is read."""
    from provisa.mv import view_read

    async def _read_stored() -> str:
        tree = _read(sql)
        changed = await view_read.read_stored_view_tree(tree, state, gov, travel)
        return _written(tree) if changed else sql

    return _read_stored()


def fold_catalog_into_schema(sql: str) -> str:
    return _written(sql_rewrite.catalog_folded_into_schema(_read(sql)))


def semantic_statement(sql: str, view_sql_map: Any, state: Any, gov: Any) -> tuple[str, str]:
    """``view_read.semantic_trees`` of ``sql`` read once, as the validator reads it
    (``sql_validator.READ``), written as ``(governed, validated)``; a statement that reads no view
    is handed back as it came, both."""
    from provisa.compiler.sql_validator import READ
    from provisa.mv import view_read

    trees = view_read.semantic_trees(statement_tree(sql, READ), view_sql_map, state, gov)
    if trees is None:
        return sql, sql
    marked, validated = trees
    return _written(marked), _written(validated)


def clickhouse_rewrite(sql: str, *args: Any, **kwargs: Any) -> str | None:
    """``clickhouse_http_scan.rewrite`` over DuckDB text: ``sql`` with each registered
    ClickHouse relation replaced by its live HTTP read, written again; None when it names none."""
    from provisa.federation.clickhouse_http_scan import rewrite

    tree = sqlglot.parse_one(sql, read="duckdb")
    return tree.sql(dialect="duckdb") if rewrite(tree, *args, **kwargs) else None
