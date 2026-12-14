# Copyright (c) 2026 Kenneth Stott
# Canary: 456c7fbf-110d-490c-baa7-ab7c61d059a9
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The OData URI interpreter (REQ-2192): given a URI, the tables it offers.

The service root is the longest prefix of the URI's path whose ``$metadata`` answers with CSDL;
the rest of the path is the resource path. At the service root every entity set is a table; at an
entity set, or a navigation path from one (``Customers('ALFKI')/Orders``), that one table, its
columns the properties of the type the path reaches. Query options define the table further:
``$select`` its columns, ``$filter`` a condition every read of it carries. ``$expand`` and
``$apply`` are not used, and any other option does not define a table: each is refused by name.
A table remains its URI: the resource path and the options are what each read sends.
"""

# Requirements: REQ-2192
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from provisa.odata_source.metadata import (
    EntityType,
    Metadata,
    MetadataRefused,
    VersionRefused,
    parse,
)
from provisa.core.url_redaction import shown_address  # REQ-1575

#: The query options that define a table, and those refused because they are not used.
DEFINING_OPTIONS = ("$select", "$filter")
UNUSED_OPTIONS = ("$expand", "$apply")

#: A path segment: a name, then an optional key predicate in parentheses.
_SEGMENT = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_.]*)(?P<key>\(.*\))?$")


class UriRefused(ValueError):
    """A URI the interpreter cannot offer a table from, by name."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # the property's Edm type (or complex type, or Collection(...))
    nullable: bool


@dataclass(frozen=True)
class TableDef:
    """A table the URI offers: its name, the entity set it reads (None for a navigation path
    whose target the metadata binds to no set), its entity type, its resource path (relative to
    the service root), its columns and key, and the condition each read carries (None: none)."""

    name: str
    entity_set: str | None
    entity_type: str
    path: str
    columns: tuple[Column, ...]
    key: tuple[str, ...]
    fixed_filter: str | None


@dataclass(frozen=True)
class Interpreted:
    root: str  # the service root, with no trailing slash
    metadata_text: str
    metadata: Metadata
    tables: tuple[TableDef, ...]


#: GET a URL: its status and body text.
Fetch = Callable[[str], Awaitable[tuple[int, str]]]


def _columns(et: EntityType, select: tuple[str, ...] | None, uri: str) -> tuple[Column, ...]:
    if select is None:
        return tuple(Column(p.name, p.type, p.nullable) for p in et.properties)
    out = []
    for name in select:
        prop = et.property(name)
        if prop is None:
            raise UriRefused(
                f"{shown_address(uri)}: $select names {name}, which {et.name} does not declare"
            )
        out.append(Column(prop.name, prop.type, prop.nullable))
    return tuple(out)


def _options(query: str, uri: str) -> tuple[tuple[str, ...] | None, str | None]:
    select: tuple[str, ...] | None = None
    fixed: str | None = None
    for name, value in parse_qsl(query, keep_blank_values=True):
        if name in UNUSED_OPTIONS:
            raise UriRefused(f"{shown_address(uri)}: {name} is not used by the OData source")
        if name not in DEFINING_OPTIONS:
            raise UriRefused(
                f"{shown_address(uri)}: {name} does not define a table; a table is defined by "
                f"{' and '.join(DEFINING_OPTIONS)}"
            )
        if name == "$select":
            select = tuple(s.strip() for s in value.split(",") if s.strip())
        else:
            fixed = value
    return select, fixed


def _resource_table(
    meta: Metadata, segments: list[str], select: tuple[str, ...] | None, fixed: str | None, uri: str
) -> TableDef:
    first = _SEGMENT.match(segments[0])
    if first is None or first.group("name") not in meta.entity_sets:
        raise UriRefused(f"{shown_address(uri)}: {segments[0]} is no entity set of the service")
    entity_set = meta.entity_sets[first.group("name")]
    current_set: str | None = entity_set.name
    et = meta.entity_type(entity_set.entity_type)
    name = entity_set.name
    for segment in segments[1:]:
        found = _SEGMENT.match(segment)
        nav = et.nav(found.group("name")) if found else None
        if nav is None:
            raise UriRefused(
                f"{shown_address(uri)}: {segment} is no navigation property of {et.name}"
            )
        set_now = meta.entity_sets.get(current_set) if current_set else None
        current_set = (
            meta.nav_target(set_now, nav) if set_now else meta.set_of_type(nav.target_type)
        )
        et = meta.entity_type(nav.target_type)
        name = nav.name
    columns = _columns(et, select, uri)
    names = {c.name for c in columns}
    key = et.key if set(et.key) <= names else ()
    return TableDef(name, current_set, et.name, "/".join(segments), columns, key, fixed)


def offered(meta: Metadata, resource: list[str], query: str, uri: str) -> tuple[TableDef, ...]:
    """The tables a URI whose resource path is ``resource`` (segments) and query ``query``
    offers from ``meta``."""
    select, fixed = _options(query, uri)
    if not resource:
        if select is not None or fixed is not None:
            raise UriRefused(
                f"{shown_address(uri)}: query options define one table; the service root offers all"
            )
        return tuple(
            TableDef(
                s.name,
                s.name,
                meta.entity_type(s.entity_type).name,
                s.name,
                _columns(meta.entity_type(s.entity_type), None, uri),
                meta.entity_type(s.entity_type).key,
                None,
            )
            for s in meta.entity_sets.values()
        )
    return (_resource_table(meta, resource, select, fixed, uri),)


async def interpret(uri: str, fetch: Fetch) -> Interpreted:
    """The tables ``uri`` offers, its service root found by reading ``$metadata`` (see the
    module's docstring); refused by name when no prefix of it is an OData V2 or V4 service."""
    parts = urlsplit(uri.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise UriRefused(f"{shown_address(uri)}: an OData URI is an http or https URL")
    segments = [s for s in parts.path.split("/") if s]
    if segments and segments[-1] == "$metadata":
        segments = segments[:-1]
    refusals: list[str] = []
    for i in range(len(segments), -1, -1):
        root = urlunsplit((parts.scheme, parts.netloc, "/" + "/".join(segments[:i]), "", ""))
        root = root.rstrip("/")
        status, text = await fetch(f"{root}/$metadata")
        if status != 200:
            refusals.append(f"{shown_address(root)}/$metadata answered {status}")
            continue
        try:
            meta = parse(text)
        except VersionRefused as refused:
            raise UriRefused(f"{shown_address(uri)}: {refused}") from refused
        except MetadataRefused as refused:
            refusals.append(f"{shown_address(root)}/$metadata: {refused}")
            continue
        tables = offered(meta, segments[i:], parts.query, uri)
        return Interpreted(root, text, meta, tables)
    raise UriRefused(
        f"{shown_address(uri)}: no OData service answers there ({'; '.join(refusals)})"
    )
