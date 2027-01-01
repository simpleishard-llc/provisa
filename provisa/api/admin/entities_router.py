# Copyright (c) 2026 Kenneth Stott
# Canary: 4373d8f2-687c-4903-92a3-9d42894f720d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 Entities admin surface: the Context > Entities page's data, and an entity's creation
from its term.

Who may see or act in the Entities domain is ordinary rights. Reading the page is reaching the
Entities domain; creating an entity, and editing its rules, canonical sources, aliases, exclusions
and disclosure, is the right that registers its hub there (``table_registration`` in the Entities
domain): a steward of the entity. A feeding table in a domain the caller cannot reach is counted,
never named.

An entity's value sources are its term's groundings (amended 2026-12-01). Confirming a grounding's
role is the right to create relationships in the column's own domain; a caller without it raises
an ordinary ``entity_grounding`` request to that domain's stewards.
"""

# Requirements: REQ-2281, REQ-2375, REQ-2459

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right
from provisa.api.admin.catalog_scope import catalog_scope
from provisa.api.admin.view_domains import in_view, selection
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    require_domain_request,
    require_right_in_domains_request,
    right_domain_refusal,
    selected_domains_request,
)
from provisa.api.engine_error_names import client_value
from provisa.api.errors import ApiError
from provisa.compiler.context import ModelNotServable
from provisa.compiler.naming import model_column_name
from provisa.compiler.sql_types import is_integer_type
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories.glossary import table_label
from provisa.entities import groundings, store
from provisa.entities.model import (
    ATTRIBUTE_ROLE,
    DEFAULT_BLOCK_SIZE_LIMIT,
    DEFAULT_HUB_SIZE_LIMIT,
    ENTITIES_DOMAIN_ID,
    EntityRefused,
)
from provisa.entities.normalize import UnknownRule
from provisa.entities.runner import EntityLinksNotBuilt, EntityRefreshFailed
from provisa.entities.weights import explain
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from provisa.core.database import Connection, Database

#: The right of an entity's steward, in the Entities domain: its hub is a table registered there.
ENTITY_RIGHT = Capability.TABLE_REGISTRATION.value

router = APIRouter(prefix="/admin/entities", tags=["admin", "entities"])

_STATUS = {
    "entity.not_found": 404,
    "entity.term_not_found": 404,
    "entity.not_grounded": 404,
    "entity.name_taken": 409,
    "entity.last_grounding": 409,
}


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _refused(exc: Exception) -> ApiError:
    if isinstance(exc, EntityRefused):
        error = ApiError(_STATUS.get(exc.code, 400), exc.code, str(exc))
        error.params = dict(exc.params)
        return error
    assert isinstance(exc, UnknownRule)
    return ApiError(400, exc.code, str(exc), rule=exc.rule)


async def _refused_to(request: Request, conn: "Connection", exc: Exception) -> ApiError:
    """:func:`_refused`, naming an entity's aliases only to a caller shown them."""
    from provisa.api._entity_admission import refusal_told

    if isinstance(exc, EntityRefused):
        exc = await refusal_told(conn, request.state.role, exc)
    return _refused(exc)


async def _servable(conn: "Connection") -> None:
    """REQ-2281: judge the model as ``conn``'s transaction holds it by the schema build's own
    refusals (``apply_dry_run.check_model_build``) before the change is committed. A change that
    would leave the model unservable raises the build's ``ModelNotServable`` inside the
    transaction, so nothing of it is stored."""
    from provisa.api.apply_dry_run import check_model_build

    await check_model_build(conn, None)


def _unservable(exc: ModelNotServable) -> ApiError:
    """The build's refusal of a change, answered 409 with its code and params."""
    error = ApiError(409, exc.code, str(exc))
    error.params = dict(exc.params)
    return error


def _require_reader(request: Request) -> None:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)


def _require_steward(request: Request) -> None:
    require_active_org_id(request)
    require_right_in_domains_request(request, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID})


def _is_steward(request: Request) -> bool:
    return stewards(getattr(request.state, "identity", None))


def stewards(identity: Any) -> bool:
    """Whether ``identity`` may decide what the Entities domain holds."""
    from provisa.api.app import state

    return right_domain_refusal(identity, state, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID}) is None


def _feeding(columns: list[dict], allowed: frozenset[str] | None) -> dict[str, Any]:
    """The groundings feeding the entity the caller may name, and how many others there are."""
    named = [c for c in columns if allowed is None or c["domain_id"] in allowed]
    return {
        "sources": [
            {
                "domain_id": c["domain_id"],
                "table_id": c["table_id"],
                "table_name": c["table_name"],
                "column_name": c["column_name"],
                "term_id": c["term_id"],
                "role": c["role"],
                "key_space": c["key_space"],
                "survivorship": c["survivorship"],
                "separator": c["separator"],
            }
            for c in named
        ],
        "hidden_sources": len(columns) - len(named),
    }


def _threshold(value: Any, kind: str = "fuzzy") -> float | None:
    """A request's fuzzy-matching (``kind`` fuzzy) or name frequency (``kind`` name_frequency,
    REQ-2372) threshold: a number, or null for none."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        what = "fuzzy-matching" if kind == "fuzzy" else "name frequency"
        raise ApiError(
            400,
            f"entity.bad_{kind}_threshold",
            f"A {what} threshold is a number, not {value!r}",
            threshold=str(value),
        )
    return float(value)


@router.get("")
async def list_entities(request: Request) -> dict:
    """Every entity in service, each with its domains -- REQ-2281 (amended 2026-12-04): an entity
    belongs to the domain of its class term, which the navbar Domains filter narrows by."""
    from provisa.core.repositories.glossary import term_domains

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entities = await store.list_entities(c)
        columns = await groundings.entity_sources(c)
        scopes = await term_domains(c)
    by_entity: dict[str, list[dict]] = {}
    for col in columns:
        by_entity.setdefault(col["entity"], []).append(col)
    return {
        "can_create": _is_steward(request),
        "entities": [
            {
                **_public(e),
                "domains": sorted(scopes.get(e["term_id"], set())),
                **_feeding(by_entity.get(e["name"], []), allowed),
            }
            for e in entities
        ],
    }


@router.get("/terms")
async def list_entity_terms(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE): the
    glossary terms of the ``domains`` in view that + Entity picks from, for the people Make an
    entity is shown to: each with its definition and the tables it is grounded in, those that can
    become an entity first, then the others, each with Make an entity's refusal of it and the
    entity in service that holds its name, if one does. A retired term is not listed. A table the
    caller is not served is counted, never named."""
    from provisa.api.admin.read_rights import reader_for_request

    _require_steward(request)
    _require_right(request, Capability.GLOSSARY_READ.value)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        terms = [
            t
            for t in await glossary_repo.list_terms(
                c, domains=selected_domains_request(request, domains)
            )
            if not t["retired"]
        ]
        refusals = await store.term_refusals(c, [(t["id"], t["name"]) for t in terms])
        in_service = {e["name"] for e in await store.list_entities(c)}
        bindings = await glossary_repo.named_bindings(c)
    reader = reader_for_request(request)
    tables: dict[int, dict[int, str | None]] = {}
    for b in bindings:
        held = tables.setdefault(b["term_id"], {})
        if reader.column(b["table_id"], b["column_name"]):
            held[b["table_id"]] = table_label(b["domain_id"], b["table_name"], b["alias"])
        else:
            held.setdefault(b["table_id"], None)

    def listed(term: dict) -> dict[str, Any]:
        refusal = refusals[term["id"]]
        held = tables.get(term["id"], {})
        taken = (
            refusal.params["name"]
            if refusal is not None and refusal.code == "entity.name_taken"
            else None
        )
        return {
            "term_id": term["id"],
            "name": term["name"],
            "definition": term["definition"],
            "domains": term["domains"],
            "tables": [
                {"table_id": table_id, "name": label}
                for label, table_id in sorted((v, k) for k, v in held.items() if v is not None)
            ],
            "hidden_tables": sum(label is None for label in held.values()),
            "entity": taken if taken in in_service else None,
            "refusal": None
            if refusal is None
            else {
                "code": refusal.code,
                "params": dict(refusal.params),
                "message": client_value(str(refusal)),
            },
        }

    rows = [listed(t) for t in terms]
    return {"terms": sorted(rows, key=lambda r: (r["refusal"] is not None, r["name"]))}


def _scan(name: str) -> dict:
    """The entity's last refresh, as the page's scan status column shows it."""
    from provisa.api import _entity_tables

    status = _entity_tables.scan_book().status(name)
    return {
        "state": status.state,
        "refreshed_at": status.refreshed_at,
        "built_at": status.built_at,
        "domains": list(status.domains),
        "error": client_value(status.error),
    }


def _links_not_built(exc: EntityLinksNotBuilt) -> ApiError:
    """REQ-2281: a link table an earlier build wrote, which no build has replaced since, answered
    by name with the entity's scan status: its links are read once the entity is built again."""
    return ApiError(
        409,
        "entity.links_not_built",
        str(exc),
        entity=exc.entity_name,
        domain=exc.domain_id,
        missing=", ".join(exc.missing),
        scan=_scan(exc.entity_name),
    )


def _blocking_keys(value: Any) -> list[str] | None:
    """REQ-2374: a request's blocking keys: a list of key names, or null for the roles'
    defaults."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
        raise ApiError(
            400,
            "entity.bad_blocking_key",
            f"Blocking keys are a list of key names, not {value!r}",
            key=str(value),
        )
    return value


def _block_size_limit(value: Any) -> int:
    """REQ-2374: a request's block size limit: a whole number of rows (checked by the store)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(
            400,
            "entity.bad_block_size_limit",
            f"A block size limit is a whole number of rows, not {value!r}",
            limit=str(value),
        )
    return value


def _hub_size_limit(value: Any) -> int:
    """REQ-2375: a request's hub size limit: a whole number of rows (checked by the store)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(
            400,
            "entity.bad_hub_size_limit",
            f"A hub size limit is a whole number of rows, not {value!r}",
            limit=str(value),
        )
    return value


def _attribute_survivorship(value: Any) -> dict[str, str] | None:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): a request's survivorship rule per
    attribute, {attribute name: rule} (checked by the store); absent changes none."""
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ApiError(
            400,
            "entity.bad_attribute_survivorship",
            f"Attribute survivorship is an object of attribute name to rule, not {value!r}",
            value=str(value),
        )
    return value


async def _attributes(
    conn: "Connection", columns: list[dict], allowed: frozenset[str] | None
) -> dict[str, Any]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the entity's attributes, derived
    from its term, each with its survivorship rule and the columns holding it the caller may name,
    and how many columns of each it may not."""
    by_name: dict[str, dict[str, Any]] = {}
    for c in columns:
        if c["role"] != ATTRIBUTE_ROLE:
            continue
        held = by_name.setdefault(
            c["key_space"],
            {
                "attribute": c["key_space"],
                "survivorship": c["survivorship"],
                "columns": [],
                "hidden_columns": 0,
            },
        )
        # A looked up attribute's column is the lookup table's, reached through the referencing one.
        at = c if c["lookup"] is None else c["lookup"]
        if allowed is None or {c["domain_id"], at["domain_id"]} <= allowed:
            held["columns"].append(
                {
                    "domain_id": at["domain_id"],
                    "table_id": at["table_id"],
                    "table_name": at["table_name"],
                    "column_name": at["column_name"],
                    "term_id": c["term_id"],
                }
            )
        else:
            held["hidden_columns"] += 1
    named = [c for held in by_name.values() for c in held["columns"]]
    aliases = await groundings.served_aliases(
        conn, [(c["table_id"], c["column_name"]) for c in named]
    )
    for c in named:
        c.update(aliases[(c["table_id"], c["column_name"])])
    return {"attributes": [by_name[k] for k in sorted(by_name)]}


async def _alias_lists(
    conn: "Connection", entity: dict, allowed: frozenset[str] | None
) -> list[dict]:
    """REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): the entity's alias lists
    as stored, each with its columns' addresses (``domain.table.column``) where the caller reads
    its table's domain; one it cannot read is kept in its place, unnamed (``hidden``), so an edit
    sends it back unchanged."""
    places = await store.alias_list_places(conn, entity["alias_lists"])
    aliases = await groundings.served_aliases(
        conn,
        [
            (int(a["table_id"]), column)
            for a in entity["alias_lists"]
            if int(a["table_id"]) in places
            for column in (a["canonical_column"], a["alias_column"], a["score_column"])
            if column is not None
        ],
    )
    out: list[dict] = []
    for a in entity["alias_lists"]:
        place = places.get(int(a["table_id"]))
        shown = place is not None and (allowed is None or place.domain_id in allowed)
        held = dict(a)
        if not shown:
            out.append({**held, "hidden": True})
            continue
        assert place is not None  # shown only when it is registered
        table = f"{place.domain_id}.{place.table_name}"

        def address(column: str | None, table: str = table) -> str | None:
            return None if column is None else f"{table}.{column}"

        def shown_as(column: str | None, place: Any = place) -> str | None:
            if column is None:
                return None
            named = aliases[(place.id, column)]
            label = table_label(place.domain_id, place.table_name, named["alias"])
            return f"{label}.{model_column_name(column, named['column_alias'])}"

        out.append(
            {
                **held,
                "hidden": False,
                "domain_id": place.domain_id,
                "table_name": place.table_name,
                "canonical": address(a["canonical_column"]),
                "alias": address(a["alias_column"]),
                "score": address(a["score_column"]),
                # As a person reads them: each by the name SQL serves it by. An address, which an
                # edit sends back, names the registered table and column.
                "shown": {
                    "canonical": shown_as(a["canonical_column"]),
                    "alias": shown_as(a["alias_column"]),
                    "score": shown_as(a["score_column"]),
                },
            }
        )
    return out


def _hub_table_id(name: str) -> int | None:
    """The registered id of entity ``name``'s hub view in the bound runtime's build."""
    from provisa.api.app import state
    from provisa.entities.served import HUB, served_ids

    return served_ids(state.tables).get((HUB, name))


def _public(entity: dict) -> dict:
    from provisa.entities.text.builtin import definition_generated

    return {
        "name": entity["name"],
        "term_id": entity["term_id"],
        # The id its hub is served under: what names its label on the graph (/data/graph-schema);
        # None while its view is not registered (REQ-2281, amended 2026-12-01).
        "hub_table_id": _hub_table_id(entity["name"]),
        # REQ-2281 (amended 2026-12-03): the kind in the term's entity block.
        "kind": entity["kind"],
        "definition": entity["definition"],
        # REQ-2282 (amended 2026-12-27): the type of name found in text whose names are its rows,
        # and whether its term's definition is still the one generated for that type.
        "text_type": entity["text_type"],
        "definition_generated": definition_generated(entity),
        "normalization": entity["normalization"],
        "canonical": entity["canonical"],
        "closed": entity["closed"],
        "disclosure": entity["disclosure"],
        "survivorship": entity["survivorship"],
        "fuzzy_threshold": entity["fuzzy_threshold"],
        "name_frequency_threshold": entity["name_frequency_threshold"],
        # REQ-2374: null blocks by the roles' defaults.
        "blocking_keys": entity["blocking_keys"],
        "block_size_limit": entity["block_size_limit"],
        "hub_size_limit": entity["hub_size_limit"],
        "owner": entity["created_by"],
        "created_at": entity["created_at"].isoformat() if entity["created_at"] else None,
        "scan": _scan(entity["name"]),
    }


@router.get("/columns")
async def grounded_columns(request: Request) -> dict:
    """The entities each grounded column the caller reaches feeds, by table id and column: what
    the tables page shows beside a column."""
    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        columns = await groundings.entity_sources(cast("Connection", conn))
    out: dict[str, dict[str, list[str]]] = {}
    for c in columns:
        if allowed is None or c["domain_id"] in allowed:
            out.setdefault(str(c["table_id"]), {}).setdefault(c["column_name"], []).append(
                c["entity"]
            )
    return out


@router.get("/tables")
async def entity_tables(request: Request) -> dict:
    """REQ-2459: what each table the caller reads is to the entities in service, as the ERD's
    Entities view draws it: per entity the ids of the tables whose rows are it, and of those that
    only refer to it, with its hub's id; and the ids of the entity views, which are drawn as no
    table there. A table the caller does not read is left out and not counted, and so is an entity
    none of whose tables, its hub included, the caller reads. The ERD is drawn for people with no
    access to the Entities domain too: they are answered no entity, so theirs has none to show."""
    from provisa.api.app import state
    from provisa.entities.diagram import entity_tables as tables_of
    from provisa.entities.served import served_ids

    require_active_org_id(request)
    allowed = allowed_domains_request(request)
    if allowed is not None and ENTITIES_DOMAIN_ID not in allowed:
        return {"entities": [], "views": []}
    reads = catalog_scope(types.SimpleNamespace(context={"request": request})).lists_table
    pool = await _pool()
    async with pool.acquire() as conn:
        found = await tables_of(cast("Connection", conn))
    entities = []
    for e in found:
        hub = _hub_table_id(e.name)
        shown = {
            "name": e.name,
            "definition": e.definition,
            "hub_table_id": hub if hub is not None and reads(hub) else None,
            "tables": [t for t in e.tables if reads(t)],
            "references": [t for t in e.references if reads(t)],
        }
        if shown["hub_table_id"] is not None or shown["tables"]:
            entities.append(shown)
    return {
        "entities": entities,
        "views": sorted(t for t in served_ids(state.tables).values() if reads(t)),
    }


@router.get("/unresolvable")
async def unresolvable_tables(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2281 (amended 2026-12-02, Context Health): each table feeding an entity whose rows
    cannot be located, having no key, declared or inferred, in the domains the caller reaches;
    the others are counted. REQ-2259 (amended 2026-12-04): only those of the navbar's selected
    ``domains``. REQ-1387 (amended 2026-12-15): never a table of a system domain or a derived or
    internal table (provisa.core.health_scope)."""
    from provisa.core.health_scope import health_table_ids

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        held = await health_table_ids(_conn)
        rows = [r for r in await groundings.unresolvable_tables(_conn) if r["table_id"] in held]
    return _reached(rows, allowed, selection(domains), "tables")


async def _health_fed_by(conn: "Connection") -> dict[str, set[str]]:
    """Each entity's domains, as Context Health reads them: those of the tables feeding it, none
    of a system domain or a derived or internal table (REQ-1387, amended 2026-12-15:
    provisa.core.health_scope)."""
    from provisa.core.health_scope import health_table

    fed_by: dict[str, set[str]] = {}
    for s in await groundings.entity_sources(conn):
        if health_table(s["domain_id"], s["source_id"]):
            fed_by.setdefault(s["entity"], set()).add(s["domain_id"])
    return fed_by


def _reached(
    rows: list[dict],
    allowed: frozenset[str] | None,
    selected: frozenset[str] | None,
    key: str,
    admits: Callable[[dict], bool] = lambda _row: True,
) -> dict:
    """Context Health's per-domain rows of the selected domains: those in a domain the caller
    reaches that ``admits`` the caller (one of a data value, which it must read as it is) listed
    under ``key``; the others counted in ``hidden_count``."""
    viewed = [r for r in rows if in_view(selected, {r["domain_id"]})]
    shown = [r for r in viewed if (allowed is None or r["domain_id"] in allowed) and admits(r)]
    return {key: shown, "hidden_count": len(viewed) - len(shown)}


@router.get("/vetoes")
async def vetoed_pairs(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2373 (Context Health): every entity's vetoed pairs -- two rows of one domain holding
    different values of one identifier kind, which no refresh merges -- each with both rows and
    both identifiers, in the domains the caller reaches and from columns it reads as they are; the
    others are counted. REQ-2259 (amended 2026-12-04): only those of the navbar's selected
    ``domains``. REQ-1387 (amended 2026-12-15): none of a system domain or a derived or internal
    table (:func:`_health_fed_by`)."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import BLOCKED, VETOED, kept_reads

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        fed_by = await _health_fed_by(cast("Connection", conn))
        reads = await kept_reads(cast("Connection", conn), request.state.role)
    rows: list[dict] = []
    for name, fed in sorted(fed_by.items()):
        rows.extend(await _entity_tables.vetoes(name, sorted(fed)))

    def admits(pair: dict) -> bool:
        place = (pair["entity"], pair["domain_id"])
        return all(reads.table(*place, row["source_table"], VETOED) for row in pair["rows"])

    out = _reached(rows, allowed, selection(domains), "vetoes", admits)
    # The node a pair would have joined by is the least of its whole merged group, which may be
    # another domain's value or a name matched as an alias: shown only to a reader of every value
    # of the entity, its alias lists among them.
    for pair in out["vetoes"]:
        if not reads.entity(pair["entity"], BLOCKED):
            pair["joined_by"] = None
    await reads.approved("ENTITY VETOES")
    return out


@router.get("/blocks")
async def oversized_blocks(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2374 (Context Health): every entity's blocks past its block size limit -- never
    compared, so no fuzzy candidate comes of them -- each with its key, value and size, in the
    domains the caller reaches whose values it reads as they are; the others are counted. REQ-2259
    (amended 2026-12-04): only those of the navbar's selected ``domains``. REQ-1387 (amended
    2026-12-15): none of a system domain or a derived or internal table (:func:`_health_fed_by`)."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import BLOCKED, kept_reads

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        fed_by = await _health_fed_by(cast("Connection", conn))
        reads = await kept_reads(cast("Connection", conn), request.state.role)
    rows: list[dict] = []
    for name, fed in sorted(fed_by.items()):
        rows.extend(await _entity_tables.blocks(name, sorted(fed)))

    def admits(block: dict) -> bool:
        # A block's size is counted over every domain feeding the entity.
        return reads.entity(block["entity"], BLOCKED)

    out = _reached(rows, allowed, selection(domains), "blocks", admits)
    await reads.approved("ENTITY BLOCKS")
    return out


async def _held_shown(request: Request, only: str | None = None) -> tuple[list[dict], list[dict]]:
    """REQ-2375: every held hub row (of entity ``only``, where given) of the tables Context Health
    reads, and those of them the caller is shown: one gathers rows of every domain feeding its
    entity, so it is shown only to a caller reaching each domain it gathers from and reading every
    value of the entity as it is."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import BLOCKED, kept_reads

    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        fed_by = await _health_fed_by(cast("Connection", conn))
        reads = await kept_reads(cast("Connection", conn), request.state.role)
    rows: list[dict] = []
    for name, fed in sorted(fed_by.items()):
        if only in (None, name):
            rows.extend(await _entity_tables.held_hub_rows(name, sorted(fed)))
    shown = [
        row
        for row in rows
        if (allowed is None or {d["domain_id"] for d in row["domains"]} <= allowed)
        and reads.entity(row["entity"], BLOCKED)
    ]
    await reads.approved("ENTITY HELD HUB ROWS")
    return rows, shown


@router.get("/held")
async def held_hub_rows(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2375 (Context Health): every hub row held for a steward in place of being merged, as it
    gathers more rows than its entity's limit or identifiers of one kind from one domain that no
    row there holds together. Each has its size, the limit, the names and the identifiers it
    gathers, and what a steward decided (None: it waits). Those waiting that the caller may not be
    shown are counted (:func:`_held_shown`). REQ-2259: only those gathering from one of the navbar's selected
    ``domains``. REQ-1387: none of a system domain or a derived or internal table."""
    _require_steward(request)
    every, shown = await _held_shown(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        decided = await store.held_decisions(cast("Connection", conn))
    selected = selection(domains)

    def viewed(rows: list[dict]) -> list[dict]:
        return [r for r in rows if in_view(selected, {d["domain_id"] for d in r["domains"]})]

    waiting = {"decision": None, "decided_by": None}
    listed = [
        {**row, **decided.get((row["entity"], row["hub_key"]), waiting)} for row in viewed(shown)
    ]
    undecided = sum((row["entity"], row["hub_key"]) not in decided for row in viewed(every))
    return {
        "held": listed,
        "hidden_count": undecided - sum(row["decision"] is None for row in listed),
    }


@router.put("/{name}/held/{hub_key}")
async def decide_held_hub_row(request: Request, name: str, hub_key: str) -> dict:
    """REQ-2375: release a held hub row (``release``: it merges) or keep it apart (``apart``), from
    the next refresh on and at every one after. The choice may be changed. Only a hub row the
    caller is shown is decided."""
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    _every, shown = await _held_shown(request, name)
    if hub_key not in {row["hub_key"] for row in shown}:
        raise ApiError(
            404,
            "entity.held_not_found",
            f"No held hub row {hub_key!r} of entity {name!r}",
            entity=name,
            key=hub_key,
        )
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            await store.decide_held(
                cast("Connection", conn), name, hub_key, str(body.get("decision")), by=by
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"entity": name, "hub_key": hub_key, "decision": body["decision"]}


@router.get("/alias-conflicts")
async def alias_conflicts(request: Request) -> dict:
    """REQ-2281 (amended 2026-12-03, Context Health): every entity's column aliases the column
    data maps to two different names -- each resolving to neither until a steward's alias decides
    it -- with each name, column and spelling, in the domains the caller reaches and from columns
    it reads as they are; the others are counted."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import ALIASED, kept_reads

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        sources = await groundings.entity_sources(cast("Connection", conn))
        reads = await kept_reads(cast("Connection", conn), request.state.role)
    domains: dict[str, set[str]] = {}
    for s in sources:
        domains.setdefault(s["entity"], set()).add(s["domain_id"])
    rows: list[dict] = []
    for name, fed in sorted(domains.items()):
        rows.extend(
            r for r in await _entity_tables.column_aliases(name, sorted(fed)) if r["conflict"]
        )

    def admits(row: dict) -> bool:
        # Whether an alias maps to two names is judged over every domain and alias list feeding
        # the entity: shown only to a reader of every one of them; and a name a steward's alias
        # alone gives, where the entity's aliases are.
        return (
            reads.table(row["entity"], row["domain_id"], row["table_name"], ALIASED)
            and reads.entity(row["entity"], ALIASED)
            and (not row["stewards"] or reads.aliases(row["entity"]))
        )

    out = _reached(rows, allowed, None, "conflicts", admits)
    await reads.approved("ENTITY CONFLICTS")
    return out


@router.get("/crosswalk-refusals")
async def crosswalk_refusals(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE; Context Health): every row of a table
    marked as an MDM mapping that is not applied (``crosswalk.REFUSALS``), each with the entity it
    names (None for none; one naming no entity in service is listed too, as unknown_entity), its
    table, why, the record it names and its master id, in the domains the caller reaches
    and from tables whose canonical columns it reads as they are; the others are counted. Only
    those of the navbar's selected ``domains`` (REQ-2259). REQ-1387 (amended 2026-12-15): none of a
    table of a system domain. A marked view is listed, though a derived table is not in Context
    Health: an external MDM is mapped by a view, and its unapplied rows are told nowhere else."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import kept_reads
    from provisa.entities.crosswalk_store import marked_tables
    from provisa.security.rights import SYSTEM_DOMAINS

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            marked = [t for t in await marked_tables(c) if t.domain_id not in SYSTEM_DOMAINS]
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
        names = sorted(e["name"] for e in await store.list_entities(c)) if marked else []
        reads = await kept_reads(c, request.state.role)
    held = sorted({t.domain_id for t in marked})
    rows: list[dict] = []
    for name in names:
        rows.extend(await _entity_tables.crosswalk_refusals(name, held))

    def admits(row: dict) -> bool:
        read = [
            t
            for t in marked
            if (t.domain_id, t.table_name) == (row["domain_id"], row["table_name"])
        ]
        return bool(read) and all(reads.columns(t.table_id, t.columns) for t in read)

    out = _reached(rows, allowed, selection(domains), "refusals", admits)
    await reads.approved("ENTITY CROSSWALK REFUSALS")
    return out


def _grounding_row(g: dict, entity: str | None, reference: dict | None, *, attribute: bool) -> dict:
    """A grounding as the entity panel and the Make an entity action list it: its role when
    confirmed, its suggestion, and why it is not a source when it is not one. A foreign key
    (REQ-2281 amended 2026-12-02) takes no role: ``references`` names the entity it references,
    the relationship and the column it references through, and it is never a source. ``attribute``
    (amended 2026-12-27, ATTRIBUTE IS A CHOICE): the entity's Classes hold the column as an
    attribute, so it is one until a person decides otherwise, and Attribute is offered for it."""
    if reference is not None:
        return {
            **_grounding_row(g, entity, None, attribute=False),
            "role": None,
            "key_space": None,
            "separator": None,
            "source": False,
            "not_a_source": "foreign_key",
            "references": reference,
        }
    return {
        "term_id": g["term_id"],
        "term_name": g["term_name"],
        "domain_id": g["domain_id"],
        "table_id": g["table_id"],
        "table_name": g["table_name"],
        "column_name": g["column_name"],
        "data_type": g["data_type"],
        # REQ-2281 (amended 2026-12-02): an integer column takes no name, and an identifier only
        # of a declared numeric code kind; an integer key column takes no role but the
        # authoritative key of a keyed entity (amended 2026-12-03).
        "integer": is_integer_type(g["data_type"]),
        # REQ-2281 (amended 2026-12-10): a column that holds text (or arrays of text); any other
        # column but an integer one takes no role but its table's authoritative key.
        "text": groundings.is_text(g["data_type"]) or g["text_array"],
        # REQ-2281 (amended 2026-12-05): a value-kind column (date, time, timestamp, numeric, etc.)
        # takes no name or alias; Name and Alias are not offered for it in the dialog.
        "value_kind": g.get("value_kind", False),
        "key": g["key"],
        "role": g["role"],
        "key_space": g["key_space"],
        # REQ-2281 (amended 2026-12-03): an alias column's separator, and whether the column holds
        # arrays of text (an alias column read as a list, which states no separator).
        "separator": g["separator"],
        "text_array": g["text_array"],
        "suggested": g["suggested"],
        "source": entity is not None and g["role"] is not None,
        # REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): a column a person set Not a source
        # is listed as withdrawn, apart from one whose role nobody has decided.
        "not_a_source": (
            None if g["role"] is not None else "withdrawn" if g["withdrawn"] else "role_unconfirmed"
        ),
        "attribute": attribute,
        "references": None,
    }


async def _term_listing(
    conn: "Connection", term_id: int, allowed: frozenset[str] | None
) -> dict[str, Any]:
    entity = await groundings.entity_of_term(conn, term_id)
    attributes = await groundings.attribute_columns(conn, term_id)
    rows = await groundings.with_suggestions(
        conn,
        await groundings.entity_groundings_of(conn, term_id),
        attributes,
    )
    fks = await groundings.foreign_keys(conn, rows)
    # The entity a foreign key references: the term's, named after it (store.create_entity).
    referenced = entity or await groundings.term_name(conn, term_id)
    shown = [r for r in rows if allowed is None or r["domain_id"] in allowed]
    aliases = await groundings.served_aliases(
        conn, [(r["table_id"], r["column_name"]) for r in (*shown, *fks.values())]
    )

    def reference(r: dict) -> dict | None:
        fk = fks.get((r["table_id"], r["column_name"]))
        if fk is None:
            return None
        return {"entity": referenced, **fk, **aliases[(fk["table_id"], fk["column_name"])]}

    return {
        "term_id": term_id,
        "entity": entity,
        "groundings": [
            {
                **_grounding_row(
                    r,
                    entity,
                    reference(r),
                    attribute=(r["table_id"], r["column_name"]) in attributes,
                ),
                # The names SQL serves its table and column by, which the pages show.
                **aliases[(r["table_id"], r["column_name"])],
            }
            for r in shown
        ],
        "kinds": await groundings.known_kinds(conn),
        "hidden_groundings": len(rows) - len(shown),
    }


@router.get("/terms/{term_id}/groundings")
async def term_groundings(request: Request, term_id: int) -> dict:
    """REQ-2281 (amended 2026-12-01): a term's groundings (and those of every term that is a kind
    of it) with their confirmed or suggested roles: what Make an entity shows to confirm, and
    whether the term is an entity already (Open entity)."""
    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        listing = await _term_listing(cast("Connection", conn), term_id, allowed)
    return {**listing, "can_create": _is_steward(request)}


def _holds_grounding_right(request: Request, domain_id: str) -> bool:
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    return right_domain_refusal(identity, state, groundings.GROUNDING_RIGHT, {domain_id}) is None


def _role_payload(body: dict) -> dict:
    return {
        "role": str(body["role"]),
        "key_space": body.get("key_space"),
        "separator": body.get("separator"),
    }


async def _confirm(
    conn: "Connection", table_id: int, column_name: str, payload: dict, by: str | None
) -> list[str]:
    """Confirm a grounding's role; the entities it feeds, refreshed after."""
    term_id = await groundings.choose_role(
        conn,
        table_id,
        column_name,
        role=payload["role"],
        key_space=payload["key_space"],
        separator=payload["separator"],
        by=by,
    )
    return await groundings.entities_fed_by_term(conn, term_id)


@router.put("/groundings/{table_id}/{column_name}")
async def confirm_grounding(request: Request, table_id: int, column_name: str) -> dict:
    """Confirm the role of a column's grounding: as a steward of the column's domain, or as a
    request to them."""
    from provisa.api import _entity_tables
    from provisa.api.admin.domain_guard import table_domain
    from provisa.api.admin.request_queue import raise_request
    from provisa.api.app import state

    require_active_org_id(request)
    payload = _role_payload(await request.json())
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        domain = await table_domain(c, table_id)
        try:
            if not groundings.chooses_attribute(**payload):
                groundings.check_role(**payload)
        except EntityRefused as exc:
            raise _refused(exc) from exc
        if not _holds_grounding_right(request, domain):
            require_domain_request(request, domain)
            rid = await raise_request(
                c,
                groundings.REQUEST_TYPE,
                {"table_id": table_id, "column_name": column_name, **payload},
                by,
                state=state,
            )
            return {"requested": rid}
        try:
            async with c.transaction():
                fed = await _confirm(c, table_id, column_name, payload, by)
                await _servable(c)
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    await _entity_tables.after_grounding_change(set(fed))
    return {"table_id": table_id, "column_name": column_name, "entities": fed}


@router.delete("/groundings/{table_id}/{column_name}")
async def withdraw_grounding_role(request: Request, table_id: int, column_name: str) -> dict:
    """Set a grounding Not a source: the column stays grounded and feeds nothing. REQ-2281
    (amended 2026-12-08, NOT A SOURCE IS KEPT): recorded as a withdrawn grounding, so the column is
    no attribute of the entity and feeds no build until a role is confirmed again (PUT). Refused,
    naming the entity, for the last name or identifier grounding of an entity's term."""
    from provisa.api import _entity_tables
    from provisa.api.admin.domain_guard import table_domain

    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        require_right_in_domains_request(
            request, groundings.GROUNDING_RIGHT, {await table_domain(c, table_id)}
        )
        term_id = await groundings._grounded_term(c, table_id, column_name)
        fed = [] if term_id is None else await groundings.entities_fed_by_term(c, term_id)
        try:
            async with c.transaction():
                removed = await groundings.remove_role(
                    c,
                    table_id,
                    column_name,
                    by=getattr(getattr(request.state, "identity", None), "user_id", None),
                )
                await _servable(c)
        except EntityRefused as exc:
            raise _refused(exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    if not removed:
        raise ApiError(
            404,
            "entity.not_grounded",
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            tableId=table_id,
            column=column_name,
        )
    await _entity_tables.after_grounding_change(set(fed))
    return {"table_id": table_id, "column_name": column_name, "entities": fed}


async def carry_out_request(info: Any, payload: dict) -> Any:
    """Carry out what an approved ``entity_grounding`` request asks for: the column grounded to the
    term it names (``to_term_id``), and its role confirmed (``role``). The decider holds the right
    in the column's domain, or nothing is done."""
    from provisa.api import _entity_tables
    from provisa.api.admin.capabilities import _identity_from_info, holds_right_in_domains
    from provisa.api.admin.domain_guard import table_domain
    from provisa.api.admin.types import MutationResult

    table_id, column_name = int(payload["table_id"]), str(payload["column_name"])
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        domain = await table_domain(c, table_id)
        if not holds_right_in_domains(info, groundings.GROUNDING_RIGHT, {domain}):
            return MutationResult(
                success=False,
                message=(
                    f"Grounding a column to an entity's term needs "
                    f"{groundings.GROUNDING_RIGHT!r} in domain {domain!r}"
                ),
                code="auth.domain_denied",
                params={"domain": domain, "right": groundings.GROUNDING_RIGHT},
            )
        by = getattr(_identity_from_info(info), "user_id", None)
        fed: set[str] = set()
        try:
            async with c.transaction():
                if payload.get("to_term_id") is not None:
                    fed |= set(
                        await groundings.move_grounding(
                            c, table_id, column_name, int(payload["to_term_id"])
                        )
                    )
                if payload.get("role") is not None:
                    fed |= set(await _confirm(c, table_id, column_name, _role_payload(payload), by))
                await _servable(c)
        except EntityRefused as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params=dict(exc.params)
            )
        except ModelNotServable as exc:
            return MutationResult(
                success=False,
                message=str(exc),
                code=exc.code,
                params=dict(exc.params),
            )
    await _entity_tables.after_grounding_change(fed)
    return MutationResult(
        success=True,
        message=f"Grounded column {column_name!r} of table {table_id}",
        code="entity.grounded",
        params={"tableId": table_id, "column": column_name},
    )


def _exclusion_row(e: dict, allowed: frozenset[str] | None, reads: Any) -> dict:
    """An exclusion as the entity's page shows it: a link's place only to a caller reaching its
    domain, and its raw value only where the caller reads the column it came from whole
    (REQ-2281, amended 2026-12-14); otherwise it is counted as hidden."""
    named = (
        e["domain_id"] is None
        or (allowed is None or e["domain_id"] in allowed)
        and (
            e["raw_value"] is None
            or reads.named(e["domain_id"], e["table_name"], [e["column_name"]])
        )
    )
    return {
        **{k: e[k] for k in ("id", "hub_key", "reason", "excluded_by", "reversed")},
        "reversal_reason": e["reversal_reason"],
        **(
            {k: e[k] for k in ("domain_id", "table_name", "column_name", "raw_value")}
            if named
            else {"domain_id": None, "hidden": True}
        ),
    }


async def _place_aliases(
    conn: "Connection", places: "Iterable[tuple[str | None, str | None, str | None]]"
) -> dict[tuple[str | None, str | None, str | None], dict[str, int | str | None]]:
    """Each place's table id and the names SQL serves its table and column by, by the place (domain, table, column).
    A link or an exclusion keeps the place it came from after the table is gone, which then has no
    id and no alias, as the place of a whole key's exclusion, which names none, has none."""
    from provisa.core.schema_org import registered_tables

    wanted = set(places)
    ids = {
        (r.domain_id, r.table_name): r.id
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                ).where(registered_tables.c.table_name.in_({p[1] for p in wanted}))
            )
        ).fetchall()
    }
    held = {p: (ids[p[:2]], cast(str, p[2])) for p in wanted if p[:2] in ids}
    aliases = await groundings.served_aliases(conn, held.values())
    return {
        p: {"table_id": held[p][0], **aliases[held[p]]}
        if p in held
        else {"table_id": None, "alias": None, "column_alias": None}
        for p in wanted
    }


@router.get("/{name}")
async def get_entity(request: Request, name: str) -> dict:
    from provisa.api._entity_admission import kept_reads

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entity = await store.get_entity(c, name)
        if entity is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
        try:
            aliases = await store.aliases(c, name)
        except EntityRefused as exc:
            # REQ-2281 (amended 2026-12-04): an alias stored before aliases kept their own text
            # is refused by name, answered with its code and the aliases to remove.
            raise await _refused_to(request, c, exc) from exc
        exclusions = await store.exclusions(c, name)
        columns = await groundings.entity_sources(c, name)
        attributes = await _attributes(c, columns, allowed)
        listing = await _term_listing(c, entity["term_id"], allowed)
        alias_lists = await _alias_lists(c, entity, allowed)
        reads = await kept_reads(c, request.state.role)
        placed = await _place_aliases(
            c, [(e["domain_id"], e["table_name"], e["column_name"]) for e in exclusions]
        )
    excluded = [
        {
            **row,
            **(
                placed[(e["domain_id"], e["table_name"], e["column_name"])]
                if "table_name" in row
                else {}
            ),
        }
        for e, row in ((e, _exclusion_row(e, allowed, reads)) for e in exclusions)
    ]
    # REQ-2281 (amended 2026-12-14): an alias may be a value of any of the entity's sources.
    named = aliases if reads.aliases(name) else []
    await reads.approved("ENTITY EXCLUSIONS")
    return {
        **_public(entity),
        **_feeding(columns, allowed),
        **attributes,
        "groundings": listing["groundings"],
        "hidden_groundings": listing["hidden_groundings"],
        "kinds": listing["kinds"],
        "can_edit": _is_steward(request),
        "aliases": [
            {
                "alias": a["alias"],
                "canonical": a["canonical"],
                "negative": a["negative"],
                "reason": a["reason"],
            }
            for a in named
        ],
        # REQ-2281: how many are withheld, unless the entity's disclosure hides even that.
        "hidden_aliases": (len(aliases) - len(named) if entity["disclosure"] == "count" else None),
        "alias_lists": alias_lists,
        "exclusions": excluded,
    }


def _input_judge(request: Request):
    """Whether the caller is shown the links drawn from a column: the column is served to one of
    its acting roles. Masks and row rules on the input apply to its links in the governed read of
    their link table (:func:`_entity_tables.governed_links`), never here."""
    from provisa.api.app import state
    from provisa.security.rights import acting_claims, column_served

    identity = getattr(request.state, "identity", None)
    role_ids = [c.split(":", 1)[0] for c in acting_claims(identity)] if identity else []
    roles = [state.roles[r] for r in role_ids if r in state.roles]
    by_place = {(t["domain_id"], t["table_name"]): t for t in state.tables}

    def sees(domain_id: str, table_name: str, column_name: str) -> bool:
        table = by_place.get((domain_id, table_name))
        if table is None:
            return False
        column = next((c for c in table["columns"] if c["column_name"] == column_name), None)
        return column is not None and any(
            column_served(role, domain_id, column, reaches=True) for role in roles
        )

    return sees


@router.get("/{name}/references")
async def entity_references(request: Request, name: str) -> dict:
    """The entity's references the caller may see, grouped by domain, table and column, each a
    link with its score; references in domains the caller cannot read are a count, unless the
    entity's disclosure hides even that."""
    from provisa.api import _entity_tables
    from provisa.entities.references import references

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entity = await store.get_entity(c, name)
        if entity is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
        columns = await groundings.entity_sources(c, name)
    # Read as the system only to count the links in domains the caller cannot read; a readable
    # domain's links are read as the caller, through its link table's governance.
    try:
        links = await _entity_tables.entity_links(
            name, sorted({col["domain_id"] for col in columns})
        )
    except EntityLinksNotBuilt as exc:
        raise _links_not_built(exc) from exc
    readable = sorted({lk.domain_id for lk in links if allowed is None or lk.domain_id in allowed})
    governed = await _entity_tables.governed_links(name, readable, request.state.role)
    seen = references(
        [*governed, *(lk for lk in links if lk.domain_id not in readable)],
        reads_domain=lambda d: allowed is None or d in allowed,
        sees_column=_input_judge(request),
        disclosure=entity["disclosure"],
    )
    async with pool.acquire() as conn:
        names = await _place_aliases(
            cast("Connection", conn),
            [
                (domain, table, column)
                for domain, by_table in seen.grouped.items()
                for table, by_column in by_table.items()
                for column in by_column
            ],
        )
    return {
        # The names SQL serves the tables and columns of ``references`` by, under the same keys.
        "names": {
            domain: {
                table: {column: names[(domain, table, column)] for column in by_column}
                for table, by_column in by_table.items()
            }
            for domain, by_table in seen.grouped.items()
        },
        "references": {
            domain: {
                table: {
                    column: [
                        {
                            "raw_value": link.raw_value,
                            "hub_key": link.hub_key,
                            "score": link.score,
                            "rung": link.rung,
                            "rung_key_space": link.rung_key_space,
                        }
                        for link in found
                    ]
                    for column, found in by_column.items()
                }
                for table, by_column in by_table.items()
            }
            for domain, by_table in seen.grouped.items()
        },
        "hidden_count": seen.hidden_count,
        # REQ-2281: the state the references were built in (never built, failed, built).
        "scan": _scan(name),
    }


async def _refuse_kinds_without_rules(conn: "Connection", name: str) -> None:
    """REQ-2281: refuse entity ``name`` as its make or edit stores it, inside the caller's
    transaction, when an identifier grounding feeding it is of a kind with no rules: neither the
    entity's own nor the requirement's (normalize.IDENTIFIER_KIND_RULES). The build would refuse
    it the same way (Entity.rules_for), so it is refused here, by name, before anything is kept."""
    built = await store.entity_for_build(conn, name)
    entity = await store.get_entity(conn, name)
    assert entity is not None  # entity_for_build refuses an entity that does not exist
    for g in await groundings.entity_groundings_of(conn, int(entity["term_id"])):
        if g["role"] == "identifier":
            built.rules_for("identifier", g["key_space"])


class EntityColumn(BaseModel):
    """A column of a registered table."""

    table_id: int
    column_name: str


class EntitySource(EntityColumn):
    """A column that feeds the entity, and the role its values have there."""

    role: str
    key_space: str | None = None
    separator: str | None = None


class NewEntity(BaseModel):
    """What an entity is made from. The rules are checked by the store, which names a bad one."""

    term_id: int
    kind: str = "resolved"
    sources: list[EntitySource] | None = None
    not_sources: list[EntityColumn] | None = None
    normalization: dict[str, Any] | None = None
    disclosure: str = "count"
    survivorship: str = "most_complete"
    fuzzy_threshold: Any = None
    name_frequency_threshold: Any = None
    blocking_keys: Any = None
    block_size_limit: Any = None
    hub_size_limit: Any = None
    alias_lists: Any = None


@router.post("")
async def create_entity(request: Request, new: NewEntity) -> dict:
    """REQ-2281 (amended 2026-12-01): make the entity of a term, confirming the roles of the
    groundings the body lists (``sources``: table id, column, role, key space, separator) in
    the same step. Confirming a role is the right in each column's domain. Refused by name when
    the term then has no name or identifier grounding. ``kind`` (amended 2026-12-03) is resolved,
    the design's default, or keyed: an entity whose one authoritative key grounding is its
    identity, which needs no name or identifier grounding. ``not_sources`` (table id, column;
    amended 2026-12-08, NOT A SOURCE IS KEPT) are the groundings set Not a source, recorded as
    withdrawn in the same step with the right in each column's domain; refused by name for a
    column grounded to no term."""
    from provisa.api import _entity_tables
    from provisa.api.admin.domain_guard import table_domain

    _require_steward(request)
    # Only what was sent: a setting left out takes its default where it is read below.
    body = new.model_dump(exclude_unset=True)
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    listed = list(body.get("sources") or [])
    withdrawn = list(body.get("not_sources") or [])
    # The rules stated for each identifier kind, which reach every entity its column feeds.
    stated = (body.get("normalization") or {}).get("identifier") or {}
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        for source in [*listed, *withdrawn]:
            require_right_in_domains_request(
                request,
                groundings.GROUNDING_RIGHT,
                {await table_domain(c, int(source["table_id"]))},
            )
        try:
            async with c.transaction():
                grounded: set[int] = set()
                for source in listed:
                    term_id = await groundings.choose_role(
                        c,
                        int(source["table_id"]),
                        str(source["column_name"]),
                        role=str(source["role"]),
                        key_space=source.get("key_space"),
                        separator=source.get("separator"),
                        rules=stated.get(source.get("key_space")),
                        by=by,
                    )
                    grounded.add(term_id)
                for column in withdrawn:
                    table_id, column_name = int(column["table_id"]), str(column["column_name"])
                    if not await groundings.remove_role(c, table_id, column_name, by=by):
                        raise EntityRefused(
                            f"Column {column_name!r} of table {table_id} is grounded to no term",
                            "entity.not_grounded",
                            tableId=table_id,
                            column=column_name,
                        )
                name = await store.create_entity(
                    c,
                    int(body["term_id"]),
                    normalization=body.get("normalization"),
                    disclosure=str(body.get("disclosure", "count")),
                    survivorship=str(body.get("survivorship", "most_complete")),
                    fuzzy_threshold=_threshold(body.get("fuzzy_threshold")),
                    name_frequency_threshold=_threshold(
                        body.get("name_frequency_threshold"), "name_frequency"
                    ),
                    blocking_keys=_blocking_keys(body.get("blocking_keys")),
                    # REQ-2374: a body stating no limit takes the entity's design default.
                    block_size_limit=(
                        DEFAULT_BLOCK_SIZE_LIMIT
                        if body.get("block_size_limit") is None
                        else _block_size_limit(body["block_size_limit"])
                    ),
                    # REQ-2375: as the block size limit.
                    hub_size_limit=(
                        DEFAULT_HUB_SIZE_LIMIT
                        if body.get("hub_size_limit") is None
                        else _hub_size_limit(body["hub_size_limit"])
                    ),
                    # REQ-2281 (amended 2026-12-03): a body stating no kind makes the design's
                    # default kind, resolved (EntityBlockConfig.kind).
                    kind=str(body.get("kind", "resolved")),
                    by=by,
                )
                if body.get("alias_lists") is not None:
                    await store.update_entity(
                        c,
                        name,
                        alias_lists=await store.check_alias_lists(
                            c, name, body["alias_lists"], allowed_domains_request(request)
                        ),
                    )
                await _refuse_kinds_without_rules(c, name)
                # A column confirmed here feeds the entities of its broader and narrower terms too.
                fed = {name}
                for term_id in grounded:
                    fed.update(await groundings.entities_fed_by_term(c, term_id))
                await _servable(c)
        except (EntityRefused, UnknownRule) as exc:
            raise await _refused_to(request, c, exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    await _entity_tables.after_grounding_change(fed)
    return {"name": name}


@router.patch("/{name}")
async def update_entity(request: Request, name: str) -> dict:
    _require_steward(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            async with c.transaction():
                await store.update_entity(
                    c,
                    name,
                    normalization=body.get("normalization"),
                    disclosure=body.get("disclosure"),
                    survivorship=body.get("survivorship"),
                    fuzzy_threshold=_threshold(body.get("fuzzy_threshold")),
                    no_fuzzy="fuzzy_threshold" in body and body["fuzzy_threshold"] is None,
                    name_frequency_threshold=_threshold(
                        body.get("name_frequency_threshold"), "name_frequency"
                    ),
                    no_name_frequency="name_frequency_threshold" in body
                    and body["name_frequency_threshold"] is None,
                    blocking_keys=_blocking_keys(body.get("blocking_keys")),
                    default_blocking="blocking_keys" in body and body["blocking_keys"] is None,
                    block_size_limit=(
                        None
                        if body.get("block_size_limit") is None
                        else _block_size_limit(body["block_size_limit"])
                    ),
                    hub_size_limit=(
                        None
                        if body.get("hub_size_limit") is None
                        else _hub_size_limit(body["hub_size_limit"])
                    ),
                    canonical=body.get("canonical"),
                    closed=body.get("closed"),
                    attribute_survivorship=_attribute_survivorship(
                        body.get("attribute_survivorship")
                    ),
                    # REQ-2281 (amended 2026-12-08): the alias lists replace the entity's.
                    alias_lists=(
                        None
                        if body.get("alias_lists") is None
                        else await store.check_alias_lists(
                            c, name, body["alias_lists"], allowed_domains_request(request)
                        )
                    ),
                )
                await _refuse_kinds_without_rules(c, name)
                await _servable(c)
        except (EntityRefused, UnknownRule) as exc:
            raise await _refused_to(request, c, exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    return {"name": name}


@router.get("/{name}/unmatched")
async def unmatched_rows(request: Request, name: str) -> dict:
    """REQ-2281 (amended 2026-12-01): a closed entity's rows that link to no canonical hub row,
    each value with its best candidate and score, in the domains the caller reaches, as its own
    read of their link tables answers them; the others are counted."""
    from provisa.api import _entity_tables

    _require_steward(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        if await store.get_entity(c, name) is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
        domains = sorted({s["domain_id"] for s in await groundings.entity_sources(c, name)})
    try:
        rows = await _entity_tables.unmatched(name, domains)
    except EntityLinksNotBuilt as exc:
        raise _links_not_built(exc) from exc
    readable = sorted(
        {r["domain_id"] for r in rows if allowed is None or r["domain_id"] in allowed}
    )
    shown = await _entity_tables.governed_unmatched(name, readable, request.state.role)
    return {"unmatched": shown, "hidden_count": len(rows) - len(shown)}


@router.get("/{name}/explanation")
async def name_explanation(request: Request, name: str, a: str, b: str) -> dict:
    """REQ-2372: why two names score as they do: ``a`` and ``b`` normalized by the entity's name
    rules (an alias as the name it stands for), the band they agree in, the frequency of ``b``
    used as u, m, the band's weight and the pair's score, read from the weights of the domains
    the caller reaches whose names it reads as they are. A name no such domain holds is refused by
    name."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import WEIGHED, built_as_told, kept_reads

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            # REQ-2281 (amended 2026-12-14): as the name it stands for to a role shown the aliases.
            built = await built_as_told(c, request.state.role, name)
            pair = [
                built.aliases.get(n, n)
                for n in [await store._normalized(c, list(built.name_rules), v) for v in (a, b)]
            ]
        except EntityRefused as exc:
            raise _refused(exc) from exc
        reads = await kept_reads(c, request.state.role)
        # A name's weight is counted over every domain feeding the entity.
        domains: list[str] = sorted(
            {
                s["domain_id"]
                for s in await groundings.entity_sources(c, name)
                if (allowed is None or s["domain_id"] in allowed)
            }
            if reads.entity(name, WEIGHED)
            else []
        )
    # Asked before the weights are read: whether a name is among them is an answer too.
    await reads.approved("ENTITY NAME WEIGHTS")
    held = await _entity_tables.name_weights(name, domains, [pair[1]])
    if pair[1] not in held:
        raise ApiError(
            404,
            "entity.name_not_weighted",
            f"No source of entity {name!r} you can read holds the name {b!r}",
            entity=name,
            name=b,
        )
    return explain(pair[0], pair[1], held[pair[1]])


@router.post("/{name}/aliases")
async def add_alias(request: Request, name: str) -> dict:
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            if body.get("negative"):
                await store.add_negative_alias(
                    cast("Connection", conn),
                    name,
                    str(body["alias"]),
                    reason=str(body.get("reason") or ""),
                    by=by,
                )
            else:
                await store.add_alias(
                    cast("Connection", conn),
                    name,
                    str(body["alias"]),
                    canonical=str(body["canonical"]),
                    by=by,
                )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"name": name}


@router.delete("/{name}/aliases/{alias}")
async def remove_alias(request: Request, name: str, alias: str) -> dict:
    _require_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        removed = await store.remove_alias(cast("Connection", conn), name, alias)
    if not removed:
        raise ApiError(404, "entity.alias_not_found", f"No alias {alias!r}", alias=alias)
    return {"removed": alias}


@router.post("/{name}/exclusions")
async def exclude(request: Request, name: str) -> dict:
    """Exclude a link (or, with no domain, a whole hub entity), with a reason; with
    ``negative_alias`` the link's normalized value never matches the entity anywhere."""
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            async with c.transaction():
                exclusion_id = await store.exclude(
                    c,
                    name,
                    str(body["hub_key"]),
                    domain_id=body.get("domain_id"),
                    table_name=body.get("table_name"),
                    column_name=body.get("column_name"),
                    raw_value=body.get("raw_value"),
                    reason=str(body.get("reason") or ""),
                    by=by,
                )
                if body.get("negative_alias"):
                    if body.get("raw_value") is None:
                        raise EntityRefused(
                            "A negative alias is the value of an excluded link",
                            "entity.negative_alias_needs_link",
                        )
                    await store.add_negative_alias(
                        c, name, str(body["raw_value"]), reason=str(body["reason"]), by=by
                    )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"id": exclusion_id}


async def carry_out_exclusion_request(info: Any, payload: dict) -> Any:
    """Record the exclusion an approved ``entity_exclusion`` request asks for (raised by the MCP
    tool ``request_entity_exclusion``). The decider is a steward of the entity, or nothing is
    excluded."""
    from provisa.api.admin.capabilities import _identity_from_info, holds_right_in_domains
    from provisa.api.admin.types import MutationResult

    if not holds_right_in_domains(info, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID}):
        return MutationResult(
            success=False,
            message=f"Excluding an entity link needs {ENTITY_RIGHT!r} in the Entities domain",
            code="auth.domain_denied",
            params={"domain": ENTITIES_DOMAIN_ID, "right": ENTITY_RIGHT},
        )
    by = getattr(_identity_from_info(info), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            exclusion_id = await store.exclude(
                cast("Connection", conn),
                str(payload["entity"]),
                str(payload["hub_key"]),
                domain_id=payload["domain_id"],
                table_name=payload["table_name"],
                column_name=payload["column_name"],
                raw_value=payload["raw_value"],
                reason=str(payload["reason"]),
                by=by,
            )
        except EntityRefused as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params=dict(exc.params)
            )
    return MutationResult(
        success=True,
        message=f"Excluded {payload['hub_key']} of entity {payload['entity']!r}",
        code="entity.excluded",
        params={"id": exclusion_id},
    )


@router.post("/{name}/refresh")
async def refresh_entity(request: Request, name: str) -> dict:
    """Refresh the entity's hub and links now; the schema is rebuilt when the refresh first built
    one of its tables."""
    from provisa.api import _entity_tables

    _require_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        if await store.get_entity(cast("Connection", conn), name) is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
    try:
        rebuilt = await _entity_tables.refresh_entities({name})
    except EntityRefused as exc:
        # The refresh builds each entity from the store, which refuses aliases it cannot fold
        # (entity.alias_without_text, entity.aliases_fold_together): answered by code and name.
        async with pool.acquire() as conn:
            raise await _refused_to(request, cast("Connection", conn), exc) from exc
    except EntityRefreshFailed as exc:
        # REQ-2281: the failure is the entity's scan status (failed, with its error), answered
        # by name with it.
        raise ApiError(
            422,
            "entity.refresh_failed",
            client_value(str(exc)),
            entity=name,
            error=client_value(exc.error),
            scan=_scan(name),
        ) from exc
    return {"name": name, "schema_rebuilt": rebuilt, "scan": _scan(name)}


@router.post("/exclusions/{exclusion_id}/reverse")
async def reverse_exclusion(request: Request, exclusion_id: int) -> dict:
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            reversed_ = await store.reverse_exclusion(
                cast("Connection", conn), exclusion_id, reason=str(body.get("reason") or ""), by=by
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    if not reversed_:
        raise ApiError(
            404,
            "entity.exclusion_not_found",
            f"No active exclusion {exclusion_id}",
            id=exclusion_id,
        )
    return {"id": exclusion_id}
