# Copyright (c) 2026 Kenneth Stott
# Canary: 0edc63db-15ba-472d-96f0-209c763c24d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The size a replica's decimal column is held at in each store (REQ-826, A COPY KEEPS A DECIMAL'S
SIZE).

A column registered ``numeric(p,s)`` is created, staged and landed with that precision and scale.
A store with a smaller decimal never rounds one: the column keeps its scale and gives up leading
digits it has no room for, so every value that fits is exact and one that does not is refused by
the store as an overflow; a scale the store cannot hold at all is refused by name
(:class:`DecimalNotHeld`) before anything is created.

A column registered ``numeric`` with no size lands as a double on every engine but PostgreSQL
(``ir_types.landing_type``), so a decimal standing where a double is declared is drift too.

A replica standing with another size was built before this rule, or under another registration:
:func:`resized` names such columns, and every reconcile re-creates the table, whose build record
is then cleared and a build requested."""

# Requirements: REQ-826, REQ-2171

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pyarrow as pa

from provisa.core.numeric_type import numeric_arrow_type, numeric_size, numeric_type

#: A decimal's (precision, scale); None is one the store says has no declared size.
Size = tuple[int, int]


@dataclass(frozen=True)
class DecimalLimit:
    """The largest decimal a store's column holds."""

    precision: int
    scale: int
    #: Digits before the point, where the store limits them apart from the precision.
    whole: int | None = None

    def precision_for(self, size: Size) -> int:
        """The precision a decimal of ``size`` gets, its scale kept."""
        precision, scale = size
        most = self.precision if self.whole is None else min(self.precision, self.whole + scale)
        return min(precision, most)


_TSQL = DecimalLimit(38, 38)

#: Each store's limit, by the name its DDL is written for (a SQLAlchemy dialect name, or the
#: store's own). A store not named here holds every size the model records (PostgreSQL and the
#: stores of its family, ClickHouse), or refuses the DDL itself.
LIMITS: dict[str, DecimalLimit] = {
    "duckdb": DecimalLimit(38, 38),
    "snowflake": DecimalLimit(38, 37),
    "databricks": DecimalLimit(38, 38),
    "bigquery": DecimalLimit(76, 38, whole=38),
    "mssql": _TSQL,
    "fabric": _TSQL,
    "redshift": DecimalLimit(38, 37),
    "oracle": DecimalLimit(38, 38),
    "mysql": DecimalLimit(65, 30),
    "singlestoredb": DecimalLimit(65, 30),
    "mariadb": DecimalLimit(65, 38),
    "exasol": DecimalLimit(36, 36),
    "exa": DecimalLimit(36, 36),
    "db2": DecimalLimit(31, 31),
    "ibm_db_sa": DecimalLimit(31, 31),
    "hana": DecimalLimit(38, 38),
    "firebird": DecimalLimit(38, 38),
}


class DecimalNotHeld(ValueError):
    """A declared decimal with more digits after the point than the store's decimal holds."""

    def __init__(self, size: Size, store: str) -> None:
        self.size, self.store = size, store
        super().__init__(
            f"{numeric_type(*size)} cannot be replicated into {store}: its decimal holds at most "
            f"{LIMITS[store].scale} digits after the point, and a replica never rounds a value"
        )


def held_size(size: Size, store: str) -> Size:
    """The (precision, scale) ``store`` holds a decimal declared ``size`` at: its scale always,
    its precision as far as the store's goes. Raises :class:`DecimalNotHeld` for a scale the
    store has no room for."""
    limit = LIMITS.get(store)
    if limit is None:
        return size
    if size[1] > limit.scale:
        raise DecimalNotHeld(size, store)
    return limit.precision_for(size), size[1]


def declared_size(ir_type: str, store: str) -> Size | None:
    """:func:`held_size` of a landing column's type; None for a type that declares no size (a
    numeric with none, or no numeric)."""
    size = numeric_size(ir_type)
    return None if size is None else held_size(size, store)


def staged_decimal(store: str, unsized: pa.DataType) -> Any:
    """The Arrow type of a numeric landing column staged into ``store``, as a function of its
    type: the size the store holds it at, ``unsized`` for one that declares none."""

    def decimal_of(ir_type: str) -> pa.DataType:
        size = declared_size(ir_type, store)
        return unsized if size is None else numeric_arrow_type(numeric_type(*size))

    return decimal_of


def size_checked(ir_type: str) -> bool:
    """Whether a landing column of ``ir_type`` is compared with the decimal a standing table may
    hold it as: one with a declared size, and a double, which a decimal with no declared size
    lands as."""
    return ir_type == "double" or numeric_size(ir_type) is not None


def sizes_checked(columns: list[tuple[str, str]]) -> bool:
    """Whether any of the landing ``columns`` is :func:`size_checked`."""
    return any(size_checked(ir_type) for _name, ir_type in columns)


def resized(
    standing: Mapping[str, Size | None], columns: list[tuple[str, str]], store: str
) -> list[str]:
    """The ``columns`` that a standing table holds as a decimal of another size than ``store``
    gives them, or as a decimal where a double is declared. ``standing`` is the size the store reports for each of its decimal columns, None
    for one with no size; a column it does not name is one the store reports no size for, and is
    not taken for drift."""
    changed = []
    for name, ir_type in columns:
        if name not in standing or not size_checked(ir_type):
            continue
        # A double declares no size, and a store names only its decimals in ``standing``.
        if ir_type == "double" or standing[name] != declared_size(ir_type, store):
            changed.append(name)
    return changed


def reflected_resized(
    conn: Any, schema: str | None, table: str, columns: list[tuple[str, str]]
) -> list[str]:
    """:func:`resized` of the table a SQLAlchemy connection's inspector reports. The store is
    asked only when a column's size is checked (:func:`sizes_checked`)."""
    from sqlalchemy import Float, Integer, Numeric, inspect

    if not sizes_checked(columns):
        return []
    types = {c["name"]: c["type"] for c in inspect(conn).get_columns(table, schema=schema)}
    standing: dict[str, Size | None] = {}
    for name, ir_type in columns:
        if not size_checked(ir_type):
            continue
        size, kind = numeric_size(ir_type), types.get(name)
        # Numeric first: Oracle's NUMBER is both a Numeric and an Integer to SQLAlchemy.
        if isinstance(kind, Numeric) and not isinstance(kind, Float):
            if kind.precision is not None:
                standing[name] = (kind.precision, kind.scale or 0)
            elif size is None or conn.dialect.name == "postgresql":
                standing[name] = None  # a numeric with no size, as PostgreSQL has one
        elif isinstance(kind, Integer) and (size is None or size[1] > 0):
            # Oracle reports a decimal created with no size, which it rounds to whole numbers,
            # as an integer; a dialect may report any decimal of scale 0 as one.
            standing[name] = None
    return resized(standing, columns, conn.dialect.name)
