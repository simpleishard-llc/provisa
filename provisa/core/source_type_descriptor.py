# Copyright (c) 2026 Kenneth Stott
# Canary: e0fc127a-b8ae-4031-a21e-706da7536a92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One descriptor per source type, declared by the source's own package (REQ-2251).

Each package that implements a source type declares its descriptor in a module named
``source_descriptor`` holding ``DESCRIPTORS``, a tuple of :class:`SourceDescriptor`. A type with
no package of its own is declared by the package that reaches it (the direct drivers, the
federation connectors, the file sources, the subscriptions); the Supabase ``wrappers`` stubs,
reached by nothing yet, by :mod:`provisa.sources`. Core code asks a descriptor
(:func:`descriptor`) and never names a type, so adding a type needs no edit to core code.

Behaviour that depends on the table is a hook on the descriptor
(:attr:`SourceDescriptor.read_once_per_statement`, :attr:`SourceDescriptor.supplied_tags`,
:attr:`SourceDescriptor.brand_tags`).

tests/unit/test_source_type_descriptors.py holds the two checks: every source type has a
descriptor, and the compiler, the transpiler and the query pipeline compare against no type's
name.
"""

# Requirements: REQ-2251
from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from functools import cache
from pathlib import Path
from typing import Any

#: The module name each declaring package gives its descriptors.
MODULE = "source_descriptor"


@dataclass(frozen=True)
class SourceDescriptor:
    """What one source type is: the facts core code asks about it, and its hooks."""

    name: str
    #: The SQLGlot dialect its statements are written in; None for a type that has none (a lake
    #: the engine scans, an API, a document store) or whose dialect is each source's own (JDBC).
    dialect: str | None
    #: Its tables are lake tables (Delta Lake, Iceberg, Hive).
    lake: bool = False
    #: The engine reads it as of a time or version (``FOR TIMESTAMP/VERSION AS OF``).
    time_travel: bool = False
    #: Its defining query capability cannot be reproduced over a replica: no replica, no keyed
    #: fetch (REQ-2000).
    live_only: bool = False
    #: Its tables are backed by an API call.
    api: bool = False
    #: A statement on it routes through the API caller, its access path (transpiler.router).
    api_caller: bool = False
    #: A statement on it always routes through the engine: it has no direct SQL driver the router
    #: sends a statement to (transpiler.router).
    engine_only: bool = False
    #: A file or object type a ``file_native`` engine scans in place; any other engine lands it
    #: first (REQ-897).
    scanned_in_place: bool = False
    #: Its connector's splits are not replayable, so a plan touching it runs with the engine's
    #: fault-tolerant retries off.
    no_fault_tolerant_retry: bool = False
    #: Its tables are fetched from a remote API against a rate budget every reader shares.
    rate_budgeted: bool = False
    #: Its remote schema owns its relationship model: two of its tables join with no
    #: relationship registered here.
    owns_relationships: bool = False
    #: It feeds its own changes, so its tables subscribe with no watermark column.
    change_feed: bool = False
    #: An undeclared object field of its table is read from the remote by its selection.
    forwards_nested_selection: bool = False
    #: Its columns are the registered ones: no engine catalog describes its tables.
    columns_from_registration: bool = False
    #: On the engine's live catalog its table holds the document, each path column read from it.
    document_paths_on_engine: bool = False
    #: It answers ``DISTINCT ON`` itself.
    distinct_on: bool = False
    #: Registrable, reached by no connector, dialect or driver yet (the ``wrappers`` stubs).
    stub: bool = False
    #: Provisa seeds the one source of this type itself (the derived source, REQ-1328): no user
    #: registers one, so no picker entry offers it.
    seeded: bool = False

    # --- How it is reached: its own driver, an API call, the engine only, or landed ---------
    #: The serving engine computes its relations itself, in its own SQL, from the relations their
    #: definitions read (the derived source, REQ-1328): every engine reaches it, in place.
    computed_by_engine: bool = False
    #: Its own direct driver: ``module:callable``, the callable taking no argument and returning
    #: a ``DirectDriver`` (executor.drivers.registry, REQ-229, REQ-550).
    driver: str | None = None
    #: The SQLAlchemy URL drivername the generic SQLAlchemy driver reaches it by, when it has no
    #: driver of its own (REQ-229).
    sqlalchemy_driver: str | None = None
    #: On a direct route it holds any value in any column, so the types its file declares decide
    #: which reads it answers as the engine does (REQ-1660, transpiler.sqlite_direct).
    direct_by_declared_types: bool = False
    #: On a direct route, a ``TABLESAMPLE SYSTEM`` reads a share of its blocks (REQ-1934).
    direct_block_sample: bool = False
    #: On a direct route, it answers a primary-key range from its index (REQ-1934).
    direct_key_range: bool = False
    #: Its source adapter module (source_adapters.registry, REQ-250, REQ-252).
    adapter: str | None = None
    #: Its current rows are fetched by its adapter or loader, never by an engine scan
    #: (events.source_loader).
    adapter_fetch: bool = False

    # --- How it lands ----------------------------------------------------------------------
    #: No engine reads it live or scans it: it federates only by being landed in the
    #: materialization store (federation.strategy, REQ-826).
    materialize_only: bool = False
    #: Reached through its connector's bundled Calcite pgwire server and landed as a replica
    #: (federation.strategy, REQ-947).
    pgwire_replica: bool = False
    #: How a column registered at a path in a document is served (REQ-151, REQ-152):
    #: ``"resolved"`` (its connector reads the path), ``"extracted"`` (the governed relation
    #: extracts it from a stored JSON column), or None (it serves no path column).
    path_columns: str | None = None
    #: Its row fetch by primary keys, ``module:attribute`` (REQ-1865). None: row_materialize on
    #: its tables is refused.
    row_fetch_by_keys: str | None = None
    #: Its fetch by keys is each table's own: a table has one only where its source offers it.
    row_fetch_by_keys_per_table: bool = False
    #: Why row_materialize is refused for it, said before a missing fetch by keys is.
    row_materialize_refused: str | None = None

    # --- What it can write -----------------------------------------------------------------
    #: Written through its own bundled pgwire server (REQ-1946).
    pgwire_server_written: bool = False
    #: Its pgwire server returns the rows a write wrote (REQ-1954).
    pgwire_server_returns_rows: bool = False
    #: Written through the provider's API (REQ-1994).
    api_written: bool = False
    #: Its own SQL returns no rows from a write (REQ-1981, REQ-2000).
    write_returns_no_rows: bool = False
    #: Its own SQL runs a WITH-led write on a direct route (REQ-039).
    runs_with_write: bool = False
    #: The write statement forms its own SQL refuses, beside its route's (REQ-1981, REQ-2000).
    write_refused_forms: frozenset[str] = frozenset()
    #: Which of ``order`` (ORDER BY) and ``limit`` its own UPDATE and DELETE take (REQ-2074).
    write_row_bounds: frozenset[str] = frozenset()
    #: How each column of a table Provisa creates in it is spelled, by the column's IR type, in its
    #: own dialect (REQ-1926, CREATE TABLE ... AS SELECT). None: Provisa creates no table in it. A
    #: type left out has no column there that holds its values whole; ``numeric`` left out is a
    #: decimal it takes only with a size.
    new_table_types: Mapping[str, str] | None = None

    # --- What its configuration takes ------------------------------------------------------
    #: Each table carries the query that produces its rows (REQ-1668, REQ-1683).
    query_template_required: bool = False
    #: Its tables take arguments by name, which a table may fix (REQ-2061, REQ-2069).
    takes_arguments: bool = False
    #: The live strategies it can use (REQ-814); any pollable source may poll.
    live_strategies: frozenset[str] = frozenset({"poll"})

    #: Whether Provisa reads a table of it itself, once per statement, under the statement's
    #: arguments: ``(table, state) -> bool`` for a ``state.tables`` row. None: never.
    read_once_per_statement: Callable[[dict, Any], bool] | None = None
    #: REQ-2267 (amended 2026-12-04, A QUERY IS NOT ATTACHED): whether its code serves a
    #: registered table as a table, which the engine may attach live through its sidecar:
    #: ``(state, source_id, table_name) -> bool``. A built-in's parameterised read, generated as
    #: a query, is not one: it is read through its endpoint path. None: its code serves every
    #: registered table of it as a table (a code source in a language, REQ-2100).
    serves_as_table: Callable[[Any, str, str], bool] | None = None
    #: REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags its connector supplies for a
    #: table it registers and that table's columns, applied at the table's first registration
    #: with origin source: ``(table, manifest) -> SuppliedTags | None`` for the Table being
    #: registered (:class:`provisa.core.registration_tags.SuppliedTags`). ``manifest`` is a code
    #: source's code as the registration read it, None when it read none (amended 2026-12-09: the
    #: seed and a rebuild never prepare code); a code type then answers None, and its table's
    #: tags wait for the first read of its code (``provisa.codesource.table``). None: it supplies
    #: none.
    supplied_tags: Callable[[Any, Any], Any] | None = None
    #: REQ-2282, REQ-1923: ``supplied_tags`` of a type that carries brands, whose tags are the
    #: brand's: ``(table, source) -> SuppliedTags``, ``source`` the source's row (its ``path`` and
    #: ``federation_hints``, which say its brand), no tags for a source of no brand. None: the
    #: type carries no brand that supplies any.
    brand_tags: Callable[[Any, Any], Any] | None = None
    #: REQ-2495: the models of a BI tool it reads, for discovery to propose from:
    #: ``module:callable``, the callable ``async (state, source_id) -> tuple[BIModel, ...]``
    #: (provisa/discovery/bi_model.py). None: it reads no BI model.
    bi_models: str | None = None


def _declaring_modules() -> list[str]:
    root = Path(__file__).resolve().parents[1]
    return sorted(
        ".".join(("provisa", *path.relative_to(root).with_suffix("").parts))
        for path in root.rglob(f"{MODULE}.py")
    )


@cache
def descriptors() -> Mapping[str, SourceDescriptor]:
    """Every declared descriptor by its type's name. Two declarations of one type are refused."""
    found: dict[str, SourceDescriptor] = {}
    where: dict[str, str] = {}
    for module_name in _declaring_modules():
        for d in importlib.import_module(module_name).DESCRIPTORS:
            if d.name in found:
                raise ValueError(
                    f"source type {d.name!r} is declared twice: by {where[d.name]} and by "
                    f"{module_name}"
                )
            found[d.name] = d
            where[d.name] = module_name
    return found


def descriptor(source_type: str) -> SourceDescriptor:
    """The descriptor of ``source_type``. A type with none is refused: every type declares one."""
    try:
        return descriptors()[source_type]
    except KeyError:
        raise KeyError(f"source type {source_type!r} has no descriptor") from None


@cache
def types_with(fact: str) -> frozenset[str]:
    """The types whose descriptor has the boolean ``fact`` (a field of :class:`SourceDescriptor`).
    A name that is no such field is refused."""
    if fact not in _BOOLEAN_FACTS:
        raise ValueError(f"{fact!r} is not a boolean fact of a source descriptor")
    return frozenset(name for name, d in descriptors().items() if getattr(d, fact))


def seeded_type_refusal(source_type: str) -> str | None:
    """The refusal of registering a source of ``source_type``, naming it, when its descriptor is
    ``seeded`` (Provisa seeds its one source itself, REQ-2251); None otherwise."""
    if source_type not in types_with("seeded"):
        return None
    return (
        f"source type {source_type!r} is seeded: Provisa seeds its one source itself, "
        "so a source of this type is not registered"
    )


@cache
def declared(fact: str) -> Mapping[str, Any]:
    """Each type that declares the valued ``fact`` (a field of :class:`SourceDescriptor` that is
    no boolean), by name, to its value: a type whose value is None or empty declares none. A name
    that is no such field is refused."""
    if fact not in _VALUED_FACTS:
        raise ValueError(f"{fact!r} is not a valued fact of a source descriptor")
    return {name: v for name, d in descriptors().items() if (v := getattr(d, fact))}


def dialects() -> Mapping[str, str]:
    """Each type's SQLGlot dialect, by name; a type with none is absent."""
    return declared("dialect")


def resolve(spec: str) -> Any:
    """The object a ``module:attribute`` fact names (``attribute`` may be dotted)."""
    module_name, _, attribute = spec.partition(":")
    found: Any = importlib.import_module(module_name)
    for part in attribute.split("."):
        found = getattr(found, part)
    return found


_BOOLEAN_FACTS = frozenset(f.name for f in fields(SourceDescriptor) if f.type == "bool")
_VALUED_FACTS = frozenset(
    f.name
    for f in fields(SourceDescriptor)
    if f.type != "bool"
    and f.name
    not in ("name", "read_once_per_statement", "serves_as_table", "supplied_tags", "brand_tags")
)
