# Copyright (c) 2026 Kenneth Stott
# Canary: c12e127e-72ca-4f43-9d6c-c68c9edad6e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What Register Table offers for a code source (REQ-1984, REQ-1993): its ``@table`` functions as
tables, and for each, the columns its row type declares and one ``query_arg`` parameter per
function parameter -- required by the source exactly when the function gives it no default
(REQ-1986). Nothing is registered until a steward registers it.
"""

# Requirements: REQ-1984, REQ-1993, REQ-1986, REQ-2267
from __future__ import annotations

from typing import Any

from provisa.codesource.manifest import (
    Anonymous,
    EnumOf,
    Export,
    Field,
    ListOf,
    Manifest,
    Named,
    Relationship,
    Scalar,
    Shape,
)
from provisa.codesource.table import QUERY_ARG


def data_type(shape: Shape) -> str:
    """The IR type a column of ``shape`` is registered with: a scalar's own, an enum's text, and
    a list or an object as json (named object types for every source are REQ-1987's)."""
    if isinstance(shape, Scalar):
        return shape.ir
    if isinstance(shape, EnumOf):
        return "text"
    if isinstance(shape, (ListOf, Named, Anonymous)):
        return "json"
    raise TypeError(f"no column type for {shape!r}")


def _row_fields(manifest: Manifest, export: Export) -> tuple[Field, ...]:
    shape = export.returns
    if isinstance(shape, Named):
        return manifest.types[shape.name].fields
    if isinstance(shape, Anonymous):
        return shape.fields
    return ()


def _parameter_columns(export: Export) -> list[dict]:
    return [
        {
            "name": f"_nf_{p.name}",
            "data_type": data_type(p.shape),
            "path": None,
            "native_filter_type": QUERY_ARG,
            "native_filter_required": p.required,
            "is_primary_key": False,
            # REQ-2100: an input's own documentation (its field's), as its column's.
            "comment": p.description or None,
        }
        for p in export.parameters
    ]


def declared_columns(manifest: Manifest, export: Export) -> list[dict]:
    """The columns ``export``'s row type declares, each described as its field is documented and
    marked when it is of the key the code declares, its parameters after them."""
    data = [
        {
            "name": f.name,
            "data_type": data_type(f.shape),
            "path": None,
            "native_filter_type": None,
            "native_filter_required": None,
            "comment": f.description or None,
            # REQ-2192: the primary key the code declares (``@key``).
            "is_primary_key": f.name in export.key,
        }
        for f in _row_fields(manifest, export)
    ]
    return data + _parameter_columns(export)


async def _source(state: Any, source_id: str) -> Any:  # the app state; a registered Source
    from provisa.federation.registry_view import registered_sources

    found = [s for s in await registered_sources(state) if s.id == source_id]
    return found[0] if found else None


async def tables(state: Any, source_id: str) -> list[tuple[str, str, list[str]]] | None:
    """The source's ``@table`` functions, ``(name, description, required parameters)``; None
    when it is not there."""
    from provisa.codesource.source import context_for, prepare
    from provisa.core.parameters import required_parameters

    source = await _source(state, source_id)
    if source is None:
        return None
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    return [
        (e.name, e.description, required_parameters(_parameter_columns(e)))
        for e in prepared.manifest.exports
        if e.kind == "table"
    ]


async def relationships(state: Any, source_id: str) -> tuple[Relationship, ...] | None:
    """REQ-2267: the relationships the source's ``@discover`` declares between its tables; None
    when the source is not there."""
    from provisa.codesource.source import context_for, prepare

    source = await _source(state, source_id)
    if source is None:
        return None
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    return prepared.manifest.relationships


async def exports(state: Any, source_id: str) -> list[tuple[str, str]] | None:
    """Every function the source's code exports, ``(name, kind)``: its tables, commands and
    streams, as its manifest reads them; None when the source is not there (REQ-2098, its form)."""
    from provisa.codesource.source import context_for, prepare

    source = await _source(state, source_id)
    if source is None:
        return None
    from provisa.codesource.manifest import DISCOVER, LIFECYCLE_TAGS

    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    # REQ-2267: the @discover function is offered as what it generates, never itself.
    hidden = LIFECYCLE_TAGS | {DISCOVER}
    return [(e.name, e.kind) for e in prepared.manifest.exports if e.kind not in hidden]


async def columns(state: Any, source_id: str, function: str) -> list[dict] | None:
    """The suggested columns of the table ``function`` reads: ``{name, data_type, path,
    native_filter_type, native_filter_required, comment}``, its parameters last."""
    from provisa.codesource.source import context_for, prepare

    source = await _source(state, source_id)
    if source is None:
        return None
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    export = next(
        (e for e in prepared.manifest.exports if e.name == function and e.kind == "table"), None
    )
    if export is None:
        return None
    return declared_columns(prepared.manifest, export)
