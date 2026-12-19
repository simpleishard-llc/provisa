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

from collections.abc import Callable, Sequence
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


def engine_args(statement: BoundStatement) -> tuple[str, Any]:
    """What an engine terminal is handed (``EngineRuntime.execute_engine``: a statement written
    from its tree, with or without values) as a native runtime runs it: its text and its values
    (None for none)."""
    from provisa.federation.native_backend import runtime_args

    return runtime_args(statement)


def trino_bound(sql: str, values: Sequence[Any]) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ...) as the Trino engine writes it with ``values``
    from its tree (``TrinoBackend.bound_physical``: EXECUTE IMMEDIATE, the values its literals)."""
    import sqlglot

    from provisa.federation.engine import build_trino_engine

    tree = sqlglot.parse_one(sql, read="postgres")
    return build_trino_engine().backend.bound_physical(tree, values)


def authored(sql: str, dialect: str = "postgres", style: BindStyle | None = None) -> BoundStatement:
    """``sql``, a statement with no values its author wrote in ``dialect`` (the driver's own SQL:
    a catalog listing, SHOW, a test's fixture DDL), read once and written from its tree for a
    driver of ``style`` (the dialect's own when not given), as every statement reaches a driver
    (REQ-913)."""
    import sqlglot

    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    tree = sqlglot.parse_one(sql, read=dialect)
    return Lowered(tree, dialect).bound(DIALECT if style is None else style, ())


def duck(sql: str, values: Sequence[Any] = ()) -> BoundStatement:
    """``sql``, a statement written in DuckDB's own SQL with its values ``$1`` ... ``$N``, as the
    DuckDB engine's runtime takes it (``NativeEngineBackend.runtime_reads_tree``, REQ-913): read
    once, its tree kept, and written from it with ``values``."""
    import sqlglot

    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    return Lowered(sqlglot.parse_one(sql, read="duckdb"), "duckdb").bound(DIALECT, values)


def pg(sql: str, values: Sequence[Any] = ()) -> BoundStatement:
    """``sql``, a statement written in PostgreSQL with its values ``$1`` ... ``$N``, as the
    PostgreSQL engine's runtime takes it (``NativeEngineBackend.runtime_reads_tree``, REQ-913):
    read once, its tree kept, and written from it with ``values``."""
    import sqlglot

    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    return Lowered(sqlglot.parse_one(sql, read="postgres"), "postgres").bound(DIALECT, values)


def malformed(sql: str, dialect: str = "postgres") -> BoundStatement:
    """``sql``, text no parser reads (a test of the server's own syntax error), carried as the
    ``Command`` node SQLGlot keeps an unparsed statement in and written from it unchanged."""
    import sqlglot.expressions as exp

    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    head, _, rest = sql.partition(" ")
    tree = (
        exp.Command(this=head, expression=exp.Literal.string(rest))
        if rest
        else exp.Command(this=head)
    )
    return Lowered(tree, dialect).bound(DIALECT, ())


def style_of(source_type: str) -> BindStyle:
    """The bind style of the driver a source of ``source_type`` runs on (its class attribute)."""
    from provisa.executor.drivers.registry import create_driver

    return create_driver(source_type).bind_style


def dialect_of(source_type: str) -> str:
    """The SQLGlot dialect a source of ``source_type`` is written in, as ``SourcePool.add`` reads
    it: its descriptor's, else the type's own name (trino)."""
    from provisa.core.source_type_descriptor import dialects

    return dialects().get(source_type, source_type)


class Handed:
    """A stand-in ``SourcePool`` that hands out itself (``SourcePool.of``, ``now``), and holds no
    driver older than its source (``behind``)."""

    def of(self, _versions: Any) -> Any:  # noqa: ANN401
        return self

    def now(self, _reason: str) -> Any:  # noqa: ANN401
        return self

    def behind(self, _versions: Any) -> set[str]:  # noqa: ANN401
        return set()


def handed(pool: Any) -> Any:  # noqa: ANN401 -- a SimpleNamespace or a Mock
    """``pool``, a stand-in ``SourcePool``, answering as :class:`Handed` does."""
    pool.of = pool.now = lambda _of: pool
    pool.behind = lambda _versions: set()
    return pool


def held_remote(entries: dict[str, Any], version: int = 0) -> Any:  # noqa: ANN401
    """``entries``, each a remote's registration by its source's id, held as a runtime holds them
    (``pool.RemoteEntries``) at ``version`` of its source."""
    from provisa.executor.pool import RemoteEntries

    registrations = RemoteEntries()
    for source_id, entry in entries.items():
        registrations.hold(source_id, entry, version=version)
    return registrations


def remote_state(**kinds: dict[str, Any]) -> Any:  # noqa: ANN401
    """A state holding each kind of remote registration given (``graphql_remote_sources=...``), as
    a runtime holds them (:func:`held_remote`)."""
    from types import SimpleNamespace

    return SimpleNamespace(**{kind: held_remote(entries) for kind, entries in kinds.items()})


def mock_pool() -> Any:  # noqa: ANN401
    """A mock of a ``SourcePool`` and of what it hands out, in one."""
    from unittest.mock import MagicMock

    from provisa.executor.pool import SourceHandles, SourcePool

    return handed(MagicMock(spec=sorted({*dir(SourcePool), *dir(SourceHandles)})))


class Binds(Handed):
    """What a stand-in ``SourcePool`` answers of how its source's driver takes a statement
    (``SourcePool.bind_style``, ``lowered``, ``bound``): the driver of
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


def ch(
    sql: str,
    values: Sequence[Any] = (),
    *,
    generated: bool = False,
    engine_kind: str | None = None,
    wrap: Callable[[Any], Any] | None = None,
) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ... ``$N``) lowered for ClickHouse and written in
    its typed server-side parameters, inside ``wrap`` when given, as the ClickHouse engine's
    runtime takes it (``NativeEngineBackend.runtime_reads_tree``, REQ-913)."""
    from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS

    lowered = lowered_statement(sql, "clickhouse", generated=generated, engine_kind=engine_kind)
    return lowered.bound(TYPED_PARAMETERS, values, wrap=wrap)


def ch_type_of(sql: str) -> BoundStatement:
    """``SELECT toTypeName(v) FROM (<sql>)``: the type ClickHouse serves ``sql``'s column ``v``
    as, its statement lowered for ClickHouse and wrapped as a tree."""
    import sqlglot.expressions as exp

    from provisa.transpiler.bind_style import Statement

    def typed(tree: Any) -> Any:  # noqa: ANN401 -- a sqlglot tree
        named = exp.Anonymous(this="toTypeName", expressions=[exp.column("v")])
        return exp.select(named).from_(exp.Subquery(this=Statement(this=tree)), copy=False)

    return ch(sql, wrap=typed)


def ch_authored(sql: str) -> BoundStatement:
    """``sql``, a statement with no values written in ClickHouse's own SQL (a test's fixture DDL,
    a system table read), read once and written from its tree for the ClickHouse runtime."""
    from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS

    return authored(sql, "clickhouse", TYPED_PARAMETERS)
