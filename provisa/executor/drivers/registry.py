# Copyright (c) 2026 Kenneth Stott
# Canary: 707be178-3988-403f-afd9-6057f92280e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Driver registry — builds a source type's DirectDriver from its descriptor (REQ-2251).

A type's own driver is its descriptor's ``driver`` (``module:callable``); a type with none that the
generic SQLAlchemy driver reaches names its drivername (``sqlalchemy_driver``). Drivers are lazily
imported so missing optional dependencies don't break startup, and whether one is installed is
learned without importing it (REQ-2403 cold start: importing every driver to ask cost 0.57 s).
"""

# Requirements: REQ-229, REQ-550, REQ-2251, REQ-2403

from __future__ import annotations

import ast
import importlib
import importlib.machinery
import importlib.util
from collections.abc import Callable
from functools import cache

from provisa.core.source_type_descriptor import declared, resolve, types_with
from provisa.executor.drivers.base import DirectDriver

_SQLALCHEMY_DRIVER_MODULE = "provisa.executor.drivers.sqlalchemy_driver"


@cache
def _top_level_dependencies(module_name: str) -> tuple[str, ...]:
    """The packages outside Provisa that ``module_name``'s body imports unconditionally, read from
    its source: what importing it needs installed (REQ-2403)."""
    spec = importlib.util.find_spec(module_name)
    if spec is None or spec.loader is None:
        raise ModuleNotFoundError(f"driver module {module_name!r} is not part of this install")
    source = spec.loader.get_source(module_name)  # pyright: ignore[reportAttributeAccessIssue]
    if source is None:
        raise ModuleNotFoundError(f"driver module {module_name!r} ships without its source")
    roots: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            roots.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.partition(".")[0])
    return tuple(sorted(roots - {"provisa", "__future__"}))


def _loads(root: str) -> bool:
    """Whether the package ``root`` would import. Asked of the import system's finders
    (``find_spec``), so a Python package is not imported (REQ-2403). A bare C extension module
    (``pyodbc``) is loaded: whether it loads turns on a system library (unixODBC) its spec cannot
    show, and loading one shared object is cheap."""
    spec = importlib.util.find_spec(root)
    if spec is None:
        return False
    if not isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
        return True
    try:
        importlib.import_module(root)
    except ImportError:
        return False
    return True


def _installed(module_name: str) -> bool:
    """Whether ``module_name`` would import: every package its body imports loads (REQ-2403)."""
    return all(_loads(root) for root in _top_level_dependencies(module_name))


def _native(source_type: str) -> Callable[[], DirectDriver] | None:
    """The factory of ``source_type``'s own driver (its descriptor's ``driver``), or None."""
    spec = declared("driver").get(source_type)
    if spec is None:
        return None
    return lambda: resolve(spec)()


def _make_sqlalchemy(drivername: str) -> Callable[[], DirectDriver]:
    def factory() -> DirectDriver:
        from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

        return SQLAlchemyDriver(drivername)

    return factory


def create_driver(source_type: str, **kwargs) -> DirectDriver:  # REQ-550
    """Create a driver instance for a source type.

    Raises KeyError if no driver is registered for the type.
    Raises ImportError if the driver's dependency is not installed.

    Keyword args are forwarded to driver constructors that accept them
    (e.g., use_pgbouncer for PostgreSQL).
    """
    factory = _native(source_type)
    if factory is None:
        # REQ-229: a type with no bespoke async driver is served by the generic SQLAlchemy driver
        # when its descriptor names a drivername; a native driver always wins.
        drivername = declared("sqlalchemy_driver").get(source_type)
        if drivername is None:
            raise KeyError(f"No direct driver for source type: {source_type!r}")
        factory = _make_sqlalchemy(drivername)
    driver = factory()
    # Apply kwargs to driver if it accepts them (e.g., PgBouncer config)
    for key, value in kwargs.items():
        if hasattr(driver, f"_{key}"):
            object.__setattr__(driver, f"_{key}", value)
    return driver


def has_native_driver(source_type: str) -> bool:  # REQ-550
    """Whether a BESPOKE native driver is declared for the type and its dependency is installed."""
    spec = declared("driver").get(source_type)
    if spec is None:
        return False
    return _installed(spec.partition(":")[0])


def has_sqlalchemy_fallback(source_type: str) -> bool:  # REQ-229
    """Whether the generic SQLAlchemy driver covers the type and that driver is installed."""
    if declared("sqlalchemy_driver").get(source_type) is None:
        return False
    return _installed(_SQLALCHEMY_DRIVER_MODULE)


def has_driver(source_type: str) -> bool:  # REQ-550
    """Check if a direct driver (native or SQLAlchemy fallback) exists and its dependency is installed."""
    return has_native_driver(source_type) or has_sqlalchemy_fallback(source_type)


# REQ-1934 (profile sampling) -- what a source type's OWN SQL does with a sample when a statement
# routes DIRECT to it, so the source itself executes the statement: its descriptor's
# ``direct_block_sample`` and ``direct_key_range``.
#
# Block sampling: TABLESAMPLE SYSTEM reads only a share of the table's blocks. Claimed where
# measured: postgresql (a Sample Scan over ~1% of pages, EXPLAIN (ANALYZE, BUFFERS)) and duckdb (the
# sample is pushed into the table scan of a native table, EXPLAIN ANALYZE rows scanned). Not the
# PG-wire types sharing the postgresql driver (cockroachdb, yugabytedb, greenplum): their TABLESAMPLE
# support is unmeasured. Never mysql/mariadb/tidb/singlestore: the transpiler drops the clause.
# Key-range sampling: a range predicate on the primary key is answered from the index every one of
# those engines builds for a PRIMARY KEY (postgresql measured: Bitmap Index Scan on the key).


def direct_block_sample(source_type: str) -> bool:  # REQ-1934
    """Whether a TABLESAMPLE SYSTEM on a DIRECT-routed ``source_type`` reads a share of blocks."""
    return source_type in types_with("direct_block_sample")


def direct_key_range(source_type: str) -> bool:  # REQ-1934
    """Whether a DIRECT-routed ``source_type`` answers a primary-key range from its index."""
    return source_type in types_with("direct_key_range")


def available_drivers() -> list[str]:  # REQ-550
    """List source types with a registered direct driver (native or SQLAlchemy fallback)."""
    available = []
    for stype in list(declared("driver")) + list(declared("sqlalchemy_driver")):
        if has_driver(stype):
            available.append(stype)
    return available
