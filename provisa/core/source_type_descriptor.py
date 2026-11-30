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
(:attr:`SourceDescriptor.read_once_per_statement`).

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
    #: Whether Provisa reads a table of it itself, once per statement, under the statement's
    #: arguments: ``(table, state) -> bool`` for a ``state.tables`` row. None: never.
    read_once_per_statement: Callable[[dict, Any], bool] | None = None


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


_BOOLEAN_FACTS = frozenset(f.name for f in fields(SourceDescriptor) if f.type == "bool")
