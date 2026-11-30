# Copyright (c) 2026 Kenneth Stott
# Canary: 1b71f16a-3b70-4275-a0eb-0af2194bea78
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The OData source as a built-in Python code source (REQ-2192, amended 2026-11-29; REQ-2267).

Saving an ``odata`` source interprets its URI (provisa/odata_source/uri.py) against the service's
$metadata and writes the code: an entry module whose ``@discover`` declares the tables the URI
offers -- each with its typed columns and its key -- and the relationships its navigation
properties state, beside a configuration holding the service root, each table's definition, its
capability settings and the auth, its credential as the declared secret it is read from at each
call (provisa/codesource/credentials.py).

Capability settings (REQ-2192, as REQ-2191): per table, the columns a filter on is sent as
``$filter``, and whether the service takes ``$top`` and ``$skip``. Their starting values come from
the Capabilities vocabulary a V4 $metadata declares (FilterRestrictions, TopSupported,
SkipSupported), or SAP's annotations on a V2 one (sap:filterable, sap:pageable); where they are
silent, the vocabulary's own default holds (every property filterable, $top and $skip
supported). They are kept in the source's mapping (``mapping["capabilities"]``, by table), where a
steward's value prevails over the starting one on every save.

The page bound: the most pages one read follows (``max_pages``), kept in the source's mapping
beside the capability settings, a steward's value prevailing; a source saved without one starts at
:data:`DEFAULT_MAX_PAGES`. A read that reaches it with more to read is refused by name, never cut
(provisa/odata_source/reader.py). The bound holds a replica's whole-table read too.

Relationships (REQ-2192, as REQ-2170): a navigation property between two offered tables whose
referential constraint states the column pair -- on itself, or on its partner for a collection --
is a relationship of the code. One that states no single column pair is still offered: as a
relationship with no columns, a candidate for the steward to supply them (REQ-2192, amended).

The source is read only: it declares no command, so a write to one of its tables is refused by
name (provisa/codesource/writes.py).

The service's OData version (``version``: V4's 4.0 or 4.01, V2's DataServiceVersion 1.0 or 2.0)
is kept in the configuration: a V2 read writes V2's literals, sends V2's version headers and reads
V2's response shape (provisa/odata_source/reader.py).
"""

# Requirements: REQ-2192, REQ-2267, REQ-2138
from __future__ import annotations

import datetime
import decimal
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from provisa.odata_source.metadata import V4_VERSIONS, Metadata
from provisa.odata_source.reader import FILTERABLE_TYPES, Capability
from provisa.odata_source.uri import Interpreted, TableDef

#: The code source's entry module and the configuration written beside it.
ENTRY = "odata_source"
CONFIG_FILE = "odata_source.json"
_TEMPLATE = Path(__file__).with_name(f"{ENTRY}.py")

#: The fields the configuration must give.
CONFIG_FIELDS = (
    "root",
    "version",
    "auth",
    "tables",
    "capabilities",
    "relationships",
    "max_pages",
)

#: The page bound a source saved without one starts at (the module's docstring): the setting's
#: stated starting value, as the capability settings start at what $metadata declares.
DEFAULT_MAX_PAGES = 100

#: An Edm type as the Python type a generated row's field declares; any other type (a complex,
#: enum or collection value) is a json column.
PYTHON_TYPE: dict[str, Any] = {
    "Edm.String": str,
    "Edm.Guid": str,
    "Edm.TimeOfDay": str,
    "Edm.Duration": str,
    "Edm.Binary": str,
    "Edm.Int16": int,
    "Edm.Int32": int,
    "Edm.Int64": int,
    "Edm.Byte": int,
    "Edm.SByte": int,
    "Edm.Double": float,
    "Edm.Single": float,
    "Edm.Decimal": decimal.Decimal,
    "Edm.Boolean": bool,
    "Edm.DateTimeOffset": datetime.datetime,
    "Edm.DateTime": datetime.datetime,  # V2
    "Edm.Time": str,  # V2: a duration (PT13H20M)
    "Edm.Date": datetime.date,
}


class ConfigRefused(ValueError):
    """The code source's configuration lacks a field it must give."""


# -- configuration ----------------------------------------------------------------------------------


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the OData code source's configuration lacks {', '.join(missing)}")
    return config


def _held_auth(auth: dict | None, source: str) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference
    from provisa.graphql_remote.discovered import AUTH_CREDENTIAL

    field = None if not auth else AUTH_CREDENTIAL.get(auth.get("type", "none"))
    if auth and field is None and auth.get("type", "none") != "none":
        raise ConfigRefused(f"the OData code source's auth type {auth.get('type')!r} is unknown")
    return held_as_reference(auth, field, source)


def declared_secrets(source_id: str, auth: dict | None) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its credential, the reference
    as configured; refused by name when the credential is not a reference."""
    return _held_auth(auth, f"the OData source {source_id}")[1]


def seeded_capability(table: TableDef, meta: Metadata) -> Capability:
    """A table's capability settings as $metadata declares them (see the module's docstring)."""
    declared = meta.entity_sets[table.entity_set].capabilities if table.entity_set else None
    primitive = {c.name for c in table.columns if c.type in FILTERABLE_TYPES}
    if declared is None:
        # A navigation path bound to no set: no annotation targets it; the vocabulary's defaults.
        return Capability(frozenset(primitive), True, True)
    if declared.filterable is False:
        filterable: set[str] = set()
    else:
        filterable = primitive - set(declared.non_filterable or ())
    # The Capabilities vocabulary's default for TopSupported and SkipSupported is true.
    return Capability(
        frozenset(filterable),
        declared.top_supported is not False,
        declared.skip_supported is not False,
    )


def _pair(meta: Metadata, table: TableDef, nav: Any) -> tuple[str, str, str] | None:
    """A navigation property's column pair ``(this table's column, the target's column,
    cardinality)``; None when it states no single pair."""
    if nav.constraint:
        if len(nav.constraint) != 1:
            return None
        here, there = nav.constraint[0]
        return here, there, "one-to-many" if nav.collection else "many-to-one"
    if nav.partner:
        partner = meta.entity_type(nav.target_type).nav(nav.partner)
        if partner is not None and len(partner.constraint) == 1:
            there, here = partner.constraint[0]
            return here, there, "one-to-many" if nav.collection else "one-to-one"
    return None


def relationships_of(interpreted: Interpreted) -> list[dict]:
    """The relationships between the offered tables their navigation properties state. One that
    states no single column pair has no columns (``None``): a candidate for the steward to supply
    them (REQ-2192), its cardinality read from whether the navigation is a collection."""
    meta = interpreted.metadata
    by_set = {t.entity_set: t for t in interpreted.tables if t.entity_set}
    out = []
    for table in interpreted.tables:
        if table.entity_set is None:
            continue
        entity_set = meta.entity_sets[table.entity_set]
        for nav in meta.entity_type(table.entity_type).navigation:
            target_set = meta.nav_target(entity_set, nav)
            target = by_set.get(target_set) if target_set else None
            if target is None:
                continue
            pair = _pair(meta, table, nav)
            here: str | None
            there: str | None
            if pair is None:
                here, there = None, None
                cardinality = "one-to-many" if nav.collection else "many-to-one"
            else:
                here, there, cardinality = pair
                if here not in {c.name for c in table.columns}:
                    continue
                if there not in {c.name for c in target.columns}:
                    continue
            out.append(
                {
                    "name": f"{table.name}_{nav.name}",
                    "source_table": table.name,
                    "source_column": here,
                    "target_table": target.name,
                    "target_column": there,
                    "cardinality": cardinality,
                }
            )
    return out


def _table_json(table: TableDef) -> dict:
    return {
        "name": table.name,
        "entity_set": table.entity_set,
        "entity_type": table.entity_type,
        "path": table.path,
        "columns": [[c.name, c.type, c.nullable] for c in table.columns],
        "key": list(table.key),
        "fixed_filter": table.fixed_filter,
    }


def page_bound(kept: Any) -> int:
    """The source's page bound: the steward's ``kept`` (``mapping["max_pages"]``), a whole number
    of at least 1, refused by name otherwise; :data:`DEFAULT_MAX_PAGES` when the source keeps
    none yet (the module's docstring)."""
    if kept is None:
        return DEFAULT_MAX_PAGES
    if isinstance(kept, bool) or not isinstance(kept, int) or kept < 1:
        raise ConfigRefused(
            f"the OData source's max_pages is {kept!r}: it is the most pages one read follows, "
            "a whole number of at least 1"
        )
    return kept


def configuration(
    source_id: str, interpreted: Interpreted, auth: dict | None, kept: dict, max_pages: Any
) -> dict:
    """The code's configuration: the interpreted tables, their capability settings -- a
    steward's in ``kept`` (``mapping["capabilities"]``) prevailing over the seeded ones -- the
    relationships, the page bound (``max_pages``, the mapping's; :func:`page_bound`), and
    ``auth`` as the source declares it."""
    capabilities = {}
    for table in interpreted.tables:
        setting = kept.get(table.name)
        if setting is None:
            setting = seeded_capability(table, interpreted.metadata).as_setting()
        capabilities[table.name] = Capability.of_setting(setting).as_setting()
    declared_secrets(source_id, auth)  # a literal credential refused before anything is written
    return {
        "root": interpreted.root,
        "version": interpreted.metadata.version,
        "auth": auth,
        "tables": [_table_json(t) for t in interpreted.tables],
        "capabilities": capabilities,
        "relationships": relationships_of(interpreted),
        "max_pages": page_bound(max_pages),
    }


def write_code(code_dir: Path, source_id: str, config: dict) -> Path:
    """The code in ``code_dir``: the entry module and ``config`` beside it, its credential
    written as the declared secret it is read from, never as a value or a reference."""
    _checked(config)
    held, _ = _held_auth(config["auth"], f"the OData source {source_id}")
    code_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_TEMPLATE, code_dir / f"{ENTRY}.py")
    (code_dir / CONFIG_FILE).write_text(json.dumps({**config, "auth": held}, indent=1))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


async def interpret(uri: str, auth: dict | None) -> Interpreted:
    """``uri`` interpreted against its service, ``auth`` (its credential read now) on every
    $metadata request."""
    import httpx

    from provisa.graphql_remote.introspect import _build_headers

    headers = {"Accept": "application/xml", **_build_headers(auth)}
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:

        async def _fetch(url: str) -> tuple[int, str]:
            resp = await client.get(url, headers=headers)
            return resp.status_code, resp.text

        from provisa.odata_source.uri import interpret as interpret_uri

        return await interpret_uri(uri, _fetch)


# -- the plan the code serves -----------------------------------------------------------------------


@dataclass(frozen=True)
class Table:
    name: str
    path: str
    columns: tuple[tuple[str, str], ...]  # (name, Edm type)
    nullable: tuple[bool, ...]
    key: tuple[str, ...]
    fixed_filter: str | None
    capability: Capability


@dataclass(frozen=True)
class Plan:
    config: dict
    tables: dict[str, Table]
    max_pages: int
    v2: bool  # the service speaks OData V2


def plan(config: dict) -> Plan:
    _checked(config)
    tables = {}
    for t in config["tables"]:
        tables[t["name"]] = Table(
            t["name"],
            t["path"],
            tuple((name, edm) for name, edm, _ in t["columns"]),
            tuple(nullable for _, _, nullable in t["columns"]),
            tuple(t["key"]),
            t["fixed_filter"],
            Capability.of_setting(config["capabilities"][t["name"]]),
        )
    return Plan(
        config, tables, page_bound(config["max_pages"]), config["version"] not in V4_VERSIONS
    )


def _headers(plan: Plan) -> dict:
    from provisa.codesource.credentials import resolved
    from provisa.graphql_remote.introspect import _build_headers

    # The version headers each protocol names: V2's DataServiceVersion pair, V4's OData-MaxVersion.
    version = {"MaxDataServiceVersion": "2.0"} if plan.v2 else {"OData-MaxVersion": "4.0"}
    return {
        "Accept": "application/json",
        **version,
        **_build_headers(resolved(plan.config["auth"])),
    }


async def read_table(plan: Plan, name: str, context: Any) -> list[dict]:
    """The table ``name``'s rows for a read with ``context`` (a provisa_services.ReadContext)."""
    from provisa.odata_source.reader import plan_request, read

    table = plan.tables[name]
    request = plan_request(
        plan.config["root"],
        table.path,
        table.columns,
        table.fixed_filter,
        table.capability,
        context,
        v2=plan.v2,
    )
    return await read(
        name,
        request,
        table.columns,
        table.capability,
        _headers(plan),
        plan.max_pages,
        v2=plan.v2,
    )
