# Copyright (c) 2026 Kenneth Stott
# Canary: 6b2d8e15-4f7a-4c39-a1e0-9d3c5b7f2a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statements written for a driver as the DIRECT path writes them (REQ-913): a PostgreSQL
statement lowered for the driver's dialect and written in its bind style with its values."""

# Requirements: REQ-913

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.transpile import lowered_statement


def bound(
    sql: str, values: Sequence[Any] = (), *, style: BindStyle, dialect: str = "postgres"
) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ... ``$N``) lowered for ``dialect`` and written from
    its tree for a driver of ``style``, as the DIRECT terminal writes it
    (``_Plan.bound_statement``): a driver can write it again inside a wrapper
    (``BoundStatement.wrapped``)."""
    return lowered_statement(sql, dialect, generated=False).bound(style, values)


def physical_bound(
    physical: Any, values: Sequence[Any], dialect: str = "postgres"
) -> BoundStatement:
    """A physical tree written as a native engine's driver takes it (``EngineRuntime.bound``):
    each parameter as the dialect writes it, the values a list. For a stand-in engine."""
    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    return Lowered(physical, dialect).bound(DIALECT, values)


def engine_args(statement: str | BoundStatement) -> tuple[str, Any]:
    """What an engine terminal is handed (``EngineRuntime.execute_engine``: text with no values, or
    a statement written with them) as a native runtime runs it: its text and its values (None for
    none)."""
    if isinstance(statement, str):
        return statement, None
    from provisa.federation.native_backend import runtime_args

    return runtime_args(statement)


def trino_bound(sql: str, values: Sequence[Any]) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ...) as the Trino engine writes it with ``values``
    from its tree (``TrinoBackend.bound_physical``: EXECUTE IMMEDIATE, the values its literals)."""
    import sqlglot

    from provisa.federation.engine import build_trino_engine

    tree = sqlglot.parse_one(sql, read="postgres")
    return build_trino_engine().backend.bound_physical(tree, values)


def native(sql: str) -> BoundStatement:
    """``sql`` as its author wrote it in the driver's own SQL, with no values."""
    return BoundStatement.native(sql)


def style_of(source_type: str) -> BindStyle:
    """The bind style of the driver a source of ``source_type`` runs on (its class attribute)."""
    from provisa.executor.drivers.registry import create_driver

    return create_driver(source_type).bind_style


def dialect_of(source_type: str) -> str:
    """The SQLGlot dialect a source of ``source_type`` is written in, as ``SourcePool.add`` reads
    it: its descriptor's, else the type's own name (trino)."""
    from provisa.core.source_type_descriptor import dialects

    return dialects().get(source_type, source_type)


class Binds:
    """What a stand-in ``SourcePool`` answers of how its source's driver takes a statement
    (``SourcePool.bind_style``, ``lowered``, ``bound``, ``authored``): the driver of
    ``source_type``, or ``style`` in ``dialect`` when given."""

    def __init__(
        self,
        source_type: str | None = None,
        *,
        style: BindStyle | None = None,
        dialect: str | None = None,
    ) -> None:
        if style is None:
            if source_type is None:
                raise TypeError("a stand-in pool binds as a source type's driver or a given style")
            style = style_of(source_type)
        if dialect is None:
            if source_type is None:
                raise TypeError("a stand-in pool with a given style names its dialect")
            dialect = dialect_of(source_type)
        self._binds_style = style
        self._binds_dialect = dialect

    def bind_style(self, _source_id: str) -> BindStyle:
        return self._binds_style

    def dialect_for(self, _source_id: str) -> str:
        return self._binds_dialect

    def lowered(self, _source_id: str, pg_sql: Any) -> Any:  # noqa: ANN401 -- a Lowered
        return lowered_statement(pg_sql, self._binds_dialect, generated=False)

    def bound(self, source_id: str, pg_sql: Any, values: Sequence[Any]) -> BoundStatement:  # noqa: ANN401
        return self.lowered(source_id, pg_sql).bound(self._binds_style, values)

    def authored(
        self, _source_id: str, pieces: Sequence[str], values: Sequence[Any]
    ) -> BoundStatement:
        return BoundStatement.authored(pieces, values, self._binds_style)
