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

from typing import Any

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import json_instants, native_nested, native_subtype, sql_rewrite


def _read(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _written(tree: exp.Expr) -> str:
    return tree.sql(dialect="postgres")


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
