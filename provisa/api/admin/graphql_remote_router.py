# Copyright (c) 2026 Kenneth Stott
# Canary: dbd213fd-531e-44d6-941b-179405293d2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routes for GraphQL Remote Schema Connector (Phase AP).

Endpoints:
  POST /admin/sources/graphql-remote          — register source (introspect + auto-register),
                                                or add a branded source (registers no tables)
  POST /admin/sources/graphql-remote/{id}/refresh — re-introspect, update registrations
  GET  /admin/sources/graphql-remote/brands   — the branded sources this build carries
"""

# Requirements: REQ-307, REQ-308, REQ-310, REQ-311, REQ-312, REQ-313, REQ-597, REQ-598, REQ-599, REQ-600, REQ-602, REQ-1503, REQ-1539, REQ-1560, REQ-1923

from __future__ import annotations

from provisa.security import sandbox_egress  # REQ-2006
import logging
import re
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import and_, select

from provisa.api.errors import ApiError
from provisa.api.org_runtime import count_source_moves, saved_to_its_end
from provisa.core.schema_org import registered_tables, sources, table_columns
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.admin.schema_common import remote_source_counts
from provisa.api.admin.read_rights import (
    readable_columns_report,
    readable_dependents,
    reader_for_request,
)

if TYPE_CHECKING:
    from provisa.api.admin.read_rights import DependentsReader
    from provisa.core.models import Column

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/sources/graphql-remote", tags=["admin", "graphql-remote"])


class GraphQLRemoteSourceRequest(BaseModel):
    source_id: str
    # REQ-1923: a branded source names its brand and supplies only a credential; the endpoint
    # is the brand's, and the namespace is the brand's unless one is given.
    brand: str | None = None
    # What a brand reached at a per-customer address asks for besides the credential (Shopify:
    # the store and the API version), by its setup field names.
    setup: dict[str, str] = {}
    url: str = ""
    namespace: str = ""
    domain_id: str = ""
    auth: dict | None = None
    cache_ttl: int = 300
    description: str = ""
    field_overrides: dict[str, str] = {}  # {"fieldName": "query" | "mutation"}
    relationships: list[dict] = []


class GraphQLRemoteRegistration(BaseModel):
    source_id: str
    url: str
    namespace: str
    domain_id: str = ""
    auth: dict | None = None
    cache_ttl: int = 300
    tables: list[dict] = []
    functions: list[dict] = []
    relationships: list[dict] = []


async def _verify_live_auth(url: str, auth: dict | None, verify_query: str) -> None:
    """Confirm the credential works against ``url`` with a minimal query. A branded source's
    schema ships with Provisa, so this is the only thing its registration asks of the remote."""
    import httpx

    from provisa.graphql_remote.introspect import _build_headers

    headers = {"Content-Type": "application/json", **_build_headers(auth)}
    async with httpx.AsyncClient(
        timeout=10.0, event_hooks=sandbox_egress.http_event_hooks()
    ) as client:
        resp = await client.post(url, json={"query": verify_query}, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if "errors" in data:
        raise ValueError(f"{data['errors']}")
    answered = (data.get("data") or {}).values()
    if not answered or any(value is None for value in answered):
        # A remote that also serves anonymous callers answers a who-am-I query with null
        # rather than an error when it does not recognize the credential.
        raise ValueError("the remote did not recognize the credential")


async def _resolved_credential(value: str) -> str:
    """A credential as entered: itself, or what its ``${env:...}``/``${secret:...}`` reference
    names (a vault reference resolves in the requesting org's vault)."""
    from provisa.core.secrets_store import resolved_credential

    return await resolved_credential(value)


def _credential_field(auth: dict | None) -> str | None:
    """The field of ``auth`` its credential is in; None for an auth that carries none."""
    from provisa.graphql_remote.discovered import AUTH_CREDENTIAL

    return None if not auth else AUTH_CREDENTIAL.get(auth.get("type", "none"))


async def _auth_resolved(auth: dict | None) -> dict | None:
    """``auth`` as a call is made with it: its credential what its reference names, read now."""
    field = _credential_field(auth)
    if auth is None or field is None or not auth.get(field):
        return auth
    return {**auth, field: await _resolved_credential(auth[field])}


def _vault_name(source_id: str) -> str:
    """The org vault name a source's credential entered as a value is kept under."""
    return "SOURCE_" + re.sub(r"[^A-Za-z0-9]", "_", source_id).upper() + "_CREDENTIAL"


def _entered_as_value(auth: dict | None) -> str | None:
    """The credential of ``auth`` where it was entered as a value: None for a reference, for an
    auth that carries no credential, and for anything a code's write refuses by name."""
    field = _credential_field(auth)
    value = None if auth is None or field is None else auth.get(field)
    return value if isinstance(value, str) and value and "${" not in value else None


async def _vault_writer(request: Request, auth: dict | None) -> str | None:
    """Who keeps the credential of ``auth`` in the org's vault. A credential entered as a value
    goes there (:func:`_auth_held`), and every environment shares that vault, so keeping it asks
    what the vault's own page asks: org_settings in prod (REQ-1539, REQ-1560), and no token issued
    for another environment (REQ-1503). A reference, or no credential, writes nothing there and
    asks nothing."""
    if _entered_as_value(auth) is None:
        return None
    from provisa.api.admin.secrets_router import _org_guard
    from provisa.core.secrets_store import request_org

    _, org_id = request_org()
    return await _org_guard(request, org_id)


async def _auth_held(source_id: str, auth: dict | None, *, actor: str | None) -> dict | None:
    """REQ-2267 (amended 2026-12-09, CODE AT SAVE WITH ITS CREDENTIAL): ``auth`` as the source
    holds it. A credential entered as a value is moved into the org's vault and the auth holds
    only its reference (``${secret:NAME}``); a reference entered stays as entered. Anything else
    in the field (an empty value, a reference of another kind) is left as entered, and the code's
    write refuses it by name (codesource.credentials.held_as_reference). ``actor``: who
    :func:`_vault_writer` answered may write there."""
    from provisa.core.secrets_store import put_in_request_org

    field = _credential_field(auth)
    value = _entered_as_value(auth)
    if auth is None or field is None or value is None:
        return auth
    reference = await put_in_request_org(
        _vault_name(source_id),
        value,
        description=f"The credential of source {source_id}",
        actor=actor,
    )
    return {**auth, field: reference}


_AUTH_SECRET_KEYS = frozenset({"token", "password"})


def _auth_without_secret(auth: dict | None) -> dict | None:
    """A source's auth as it may leave the server: its scheme and user name, never the
    credential. A caller that changes the source supplies the credential again."""
    if not auth:
        return None
    return {k: v for k, v in auth.items() if k not in _AUTH_SECRET_KEYS}


def _auth_hints(auth: dict | None) -> dict[str, str]:
    """What of a source's auth is kept on its row beside the vault reference, so a process that
    did not take the registration can rebuild it (app_loaders._graphql_remote_auth)."""
    if not auth or auth.get("type", "none") == "none":
        return {}
    if auth["type"] == "header":
        return {"auth_type": "header", "auth_header": auth["header"]}
    return {"auth_type": auth["type"]}


def _declared_cache_ttl(body: "GraphQLRemoteSourceRequest") -> int | None:
    """The cache TTL the caller sent, or None when it sent none: the request model's default
    (300) is the remote-call cache, not a landing TTL anyone declared (REQ-1907)."""
    return body.cache_ttl if "cache_ttl" in body.model_fields_set else None


async def _persist_source(  # REQ-307, REQ-1923
    request: Request,
    source_id: str,
    url: str,
    description: str,
    namespace: str,
    auth: dict | None,
    brand_id: str | None,
    conn,
    *,
    cache_ttl: int | None,
    setup: dict[str, str] | None = None,
    mapping: dict,
) -> None:
    """Write the ``sources`` row. ``auth`` is the source's as it holds it (:func:`_auth_held`):
    its credential a reference, resolved where it is used; the namespace, the auth scheme and the
    brand ride in ``federation_hints``. ``cache_ttl`` is the source's cache TTL when the caller declared one: the
    clock its landed tables refresh on (REQ-1907); None leaves the row's as it is. ``setup``:
    the values a brand's setup was given, kept in ``brand_setup`` (Source.brand_setup) so the
    source's form shows them again. ``mapping``: the source's mapping with its built-in code
    recorded (:func:`_recorded_mapping`)."""
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories.source import owned_if_reconnected
    from provisa.graphql_remote.brands import BRAND_HINT, NAMESPACE_HINT

    secret = (auth or {}).get("token") or (auth or {}).get("password") or ""
    hints: dict[str, object] = {NAMESPACE_HINT: namespace, **_auth_hints(auth)}
    if brand_id:
        hints[BRAND_HINT] = brand_id
    row = {
        "id": source_id,
        "type": "graphql_remote",
        "host": "",
        "port": 0,
        "database": "",
        "username": (auth or {}).get("username", ""),
        "dialect": "",
        "path": url,
        "description": description,
        "federation_hints": hints,
        "brand_setup": setup or {},
        "password_ref": secret,  # REQ-2267: a reference, never the value
        "mapping": mapping,
    }
    if cache_ttl is not None:
        row["cache_ttl"] = cache_ttl
    values = await owned_if_reconnected(conn, row)
    await source_repo.save_row(
        conn,
        values,
        update_columns=[
            c for c in values if c not in ("id", "type", "host", "port", "database", "dialect")
        ],
    )


async def _recorded_mapping(
    model_db: Any, source_id: str, url: str, auth: dict | None, brand_id: str | None
) -> dict:
    """REQ-2267, REQ-1914: the source's mapping -- its stored one, {} for a new source -- with its
    built-in code written and recorded, as every save of a built-in source records it
    (``record_code``). Recorded here, the save stores it: the schema build that follows finds the
    code recorded and writes nothing to the model, so the ``model`` stamp it loads at is the one
    the control plane holds. Refused by name (422) when the code cannot be written.

    ``auth``: the source's as it holds it (:func:`_auth_held`), recorded in the mapping so the
    code declares its credential's reference and reads it at each call. ``brand_id``: a branded
    source's brand (REQ-1923), recorded so its code is written from the brand's shipped schema,
    never by introspecting the endpoint (REQ-2267, amended 2026-12-09)."""
    from provisa.api.admin._code_source_registration import record_code
    from provisa.graphql_remote.brands import BRAND_HINT

    async with model_db.acquire() as conn:
        row = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == source_id))
        ).fetchone()
    mapping = dict(row.mapping or {}) if row is not None else {}
    # The mapping says what the source is as saved now: its auth and its brand, or neither.
    for key, value in (("auth", auth), (BRAND_HINT, brand_id)):
        if value is None:
            mapping.pop(key, None)
        else:
            mapping[key] = value
    refusal = await record_code(source_id, "graphql_remote", mapping, url, base_url=None)
    if refusal is not None:
        raise ApiError(
            422,
            refusal.code or "graphql_remote.code_refused",
            refusal.message,
            source=source_id,
        )
    return mapping


async def _register_branded_source(request: Request, body: "GraphQLRemoteSourceRequest") -> dict:
    """Add a branded source (REQ-1923): check the credential, record the source, register no
    tables. Its tables are available to the Register Table picker from the shipped schema."""
    from provisa.api.app import _rebuild_schemas, state
    from provisa.graphql_remote.brands import (
        BRANDS,
        SetupInvalid,
        available_tables,
        offered_mutation_count,
    )

    brand = BRANDS.get(body.brand or "")
    if brand is None:
        raise ApiError(
            422,
            "graphql_remote.unknown_brand",
            f"Unknown branded source {body.brand!r}",
            brand=body.brand,
        )
    token = (body.auth or {}).get("token")
    if not token:
        raise ApiError(
            422,
            "graphql_remote.credential_required",
            f"{brand.label} needs an access token",
            brand=brand.id,
        )
    try:
        setup = brand.setup(body.setup)
    except SetupInvalid as bad:
        raise ApiError(
            422,
            "graphql_remote.setup_invalid",
            str(bad),
            brand=brand.id,
            field=bad.field,
        ) from bad
    url = brand.endpoint(setup)
    actor = await _vault_writer(request, brand.auth(token))  # before the remote is called
    auth = brand.auth(await _resolved_credential(token))
    try:
        await _verify_live_auth(url, auth, brand.verify_query)
    except Exception as exc:
        raise ApiError(
            422,
            "graphql_remote.credential_rejected",
            f"{brand.label} did not accept the access token: {exc}",
            brand=brand.id,
            error=str(exc),
        ) from exc
    namespace = body.namespace or brand.namespace
    if state.model_db is None:
        raise ApiError(503, "graphql_remote.database_not_connected", "Database not connected")
    # REQ-2267: a credential entered as a value goes to the org's vault, and the source holds its
    # reference; the code is written from the brand's shipped schema, with no call to the remote.
    held = await _auth_held(body.source_id, brand.auth(token), actor=actor)
    mapping = await _recorded_mapping(state.model_db, body.source_id, url, held, brand.id)

    db = state.model_db

    async def _save() -> dict:
        """Store the source, and have this worker follow it."""
        async with db.acquire() as conn:
            await _persist_source(
                request,
                body.source_id,
                url,
                body.description,
                namespace,
                held,
                brand.id,
                conn,
                cache_ttl=_declared_cache_ttl(body),
                setup=setup,
                mapping=mapping,
            )
        versions = await count_source_moves(state, db)  # REQ-1914: before its address follows
        state.graphql_remote_sources.hold(
            body.source_id,
            {
                "source_id": body.source_id,
                "url": url,
                "namespace": namespace,
                "domain_id": body.domain_id,
                "auth": auth,
                "cache_ttl": body.cache_ttl,
                "brand": brand.id,
                "setup": setup,
                "error_policy": brand.error_policy,
                "tables": [],
                "functions": [],
                "relationships": [],
            },
            version=versions[body.source_id],
        )
        await _rebuild_schemas()
        log.info("Added %s source %s", brand.label, body.source_id)
        return {
            "source_id": body.source_id,
            "brand": brand.id,
            **remote_source_counts(
                0, len(available_tables(brand, namespace)), offered_mutation_count(brand.schema())
            ),
            "relationships": 0,
            "table_names": [],
        }

    return await saved_to_its_end(_save())


async def _introspect_and_map(  # REQ-307, REQ-308, REQ-312, REQ-597, REQ-600
    source_id: str,
    url: str,
    namespace: str,
    domain_id: str,
    auth: dict | None,
    field_overrides: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    from provisa.api.app import state
    from provisa.graphql_remote.introspect import introspect_schema
    from provisa.graphql_remote.mapper import map_schema

    max_depth = state.config.graphql_remote.max_object_depth
    max_list_depth = state.config.graphql_remote.max_list_depth
    max_list_items = state.config.graphql_remote.max_list_items
    schema = await introspect_schema(url, auth)
    tables, functions, relationships = map_schema(
        schema,
        namespace,
        source_id,
        domain_id,
        max_depth,
        max_list_depth,
        max_list_items,
        field_overrides=field_overrides,
    )
    return tables, functions, relationships


def _build_object_fields(raw_fields: list) -> list:
    """Recursively build ObjectField instances from structured gql_object_fields dicts."""
    from provisa.core.models import ObjectField

    result = []
    for f in raw_fields or []:
        if isinstance(f, str):
            result.append(ObjectField(name=f, type="string"))
        else:
            result.append(
                ObjectField(
                    name=f["name"],
                    type=f.get("type", "string"),
                    fields=_build_object_fields(f.get("fields") or []),
                )
            )
    return result


# Mapper provisa type → the engine type. Stored as table_columns.data_type so the type
# is valid for BOTH the graphql synth path (introspect._GQL_TYPE_MAP keys on these
# the engine names) and the SQL-catalog path used when a view references these columns.
_PROVISA_TO_PHYSICAL_TYPE = {
    "text": "varchar",
    "integer": "integer",
    "numeric": "double",
    "boolean": "boolean",
    "jsonb": "json",
}


# REQ-308: what the endpoint owns of a column it lists -- its name and its type (the scalar type,
# and an object field's shape: its sub-fields, GraphQL type and list-ness; a parameter's kind and
# whether the schema requires it). A subtype or nested attribute is the type's too: the store
# keeps the held one while the type is unchanged (table_repo._stored_subtype,
# _nested_attributes).
_ENDPOINT_OWNED = (
    "name",
    "data_type",
    "object_fields",
    "gql_object_type",
    "gql_is_list",
    "native_filter_type",
    "native_filter_required",
    "subtype",
    "array_depth",
    "element_type",
    "native_type",
    "native_platform",
)


def _endpoint_column_over_held(held: "dict[str, Column]", **listed: Any) -> "Column":
    """The column the endpoint lists, laid over the one the model holds by that name: the
    endpoint's name and type, and every other property the model holds. What the model leaves
    unset (no description, no selection) the endpoint's listing gives. An object field's
    selection is the read of the shape the endpoint lists, so the endpoint's selection, when it
    gives one, goes with that shape."""
    from provisa.core.models import Column

    endpoint = Column(visible_to=[], **listed)
    stored = held.get(endpoint.name)
    if stored is None:
        return endpoint
    update = {f: getattr(endpoint, f) for f in _ENDPOINT_OWNED}
    if stored.description is None:
        update["description"] = endpoint.description
    if endpoint.gql_selection is not None:
        update["gql_selection"] = endpoint.gql_selection
    return Column.model_validate({**stored.model_dump(), **update})


def _field_read(selection: str) -> str:
    """The endpoint field a column's ``gql_selection`` reads: ``employee`` of
    ``employee_id: employee { id }``."""
    from graphql import FieldNode, OperationDefinitionNode, parse

    (operation,) = parse(f"{{ {selection} }}").definitions
    assert isinstance(operation, OperationDefinitionNode)
    (field,) = operation.selection_set.selections
    assert isinstance(field, FieldNode)
    return field.name.value


async def _upsert_tables_to_semantic_layer(  # REQ-308, REQ-599, REQ-602
    source_id: str,
    domain_id: str,
    tables: list[dict],
    model_db,
    reader: "DependentsReader",
) -> list[dict]:
    """Write discovered GraphQL tables into registered_tables with descriptions.

    Each table is upserted by its identity (source, schema, name), so one that is still in the
    remote schema keeps its id and what refers to it. REQ-1387 (amended 2026-11-14, A SOURCE LOSS
    IS A FINDING): a table or column the remote no longer has is kept with its links and recorded
    as missing at its source, until a later refresh finds it again. A missing table that
    something refers to is also returned here with what does (REQ-1918) -- only what ``reader``
    may read (REQ-2152)."""
    from provisa.api.admin._graphql_table_registration import arguments
    from provisa.core.models import Column, Table
    from provisa.core.repositories import source_loss
    from provisa.core.repositories import table as table_repo

    from provisa.compiler.naming import apply_sql_name

    async with model_db.acquire() as conn:
        # REQ-308: the endpoint owns a column's existence, its name and its type; every other
        # property the model holds of the column (grants, masks, alias, scope, description, a
        # steward's requirement, tags, fakes ...) is the config's or an admin's, and the upsert
        # below replaces a table's columns wholesale. So each registered column is read whole
        # here, to be laid under what the endpoint lists.
        _existing_rows = await conn.execute_core(
            select(registered_tables.c.table_name, table_columns)
            .select_from(
                registered_tables.join(
                    table_columns, table_columns.c.table_id == registered_tables.c.id
                )
            )
            .where(
                and_(
                    registered_tables.c.source_id == source_id,
                    registered_tables.c.schema_name == "graphql",
                    table_columns.c.retired.is_(False),
                )
            )
        )
        _held: dict[str, dict[str, Column]] = {}
        for r in _existing_rows.fetchall():
            row = r._mapping
            _held.setdefault(row["table_name"], {})[row["column_name"]] = Column.model_validate(
                {
                    **{k: v for k, v in row.items() if k in Column.model_fields and v is not None},
                    "name": row["column_name"],
                }
            )
        losses: dict[source_loss.Place, frozenset[str]] = {}
        unchanged: list[dict] = []
        for t in tables:
            # A table already registered keeps the name it is registered under.
            _sql_name = t.get("registered_name") or apply_sql_name(t["name"])
            _listed = {apply_sql_name(c["name"]) for c in t.get("columns", [])}
            # REQ-308: a column the endpoint does not list stays when the model reads it with its
            # own selection (``employee_id: employee { id }`` reads the id of the one
            # ``employee`` the remote type holds): the endpoint's schema has no field of that
            # name, and every read of the column is the model's.
            _model_read = [
                c
                for name, c in _held.get(_sql_name, {}).items()
                if name not in _listed and c.gql_selection and c.native_filter_type is None
            ]
            # REQ-1387: a column whose field the remote type no longer has is missing at its
            # source. A field that is there and is no column (a relationship, a connection) is not.
            _has = {apply_sql_name(f) for f in t["type_fields"]}
            _lost = {
                name: c
                for name, c in _held.get(_sql_name, {}).items()
                if c.native_filter_type is None
                and apply_sql_name(_field_read(c.gql_selection) if c.gql_selection else name)
                not in _has
            }
            losses[(source_id, "graphql", _sql_name)] = frozenset(_lost)
            # REQ-1929: the endpoint field such a column reads is the model's to read. The model
            # keys on it (the demo's schedules -> employees joins on employee_id and is the
            # field ``employee``) and does not land the object itself, so a listed field the
            # model neither holds nor lands is not made a column beside its key: the
            # relationship would hide it (RelationshipHidesColumn), as the mapper never offers a
            # field as both (mapper._detect_relationships).
            _read_through = {
                apply_sql_name(_field_read(c.gql_selection))
                for c in _model_read
                if c.gql_selection is not None
            } - set(_held.get(_sql_name, {}))
            tbl = Table(
                source_id=source_id,
                # A table registered on its own keeps the domain it was registered into.
                domain_id=t.get("domain_id") or domain_id or "",
                schema_name="graphql",
                table_name=_sql_name,
                description=t.get("description"),
                columns=[
                    _endpoint_column_over_held(
                        _held.get(_sql_name, {}),
                        name=apply_sql_name(c["name"]),
                        description=c.get("description"),
                        data_type=_PROVISA_TO_PHYSICAL_TYPE.get(c.get("type") or "text", "varchar"),
                        object_fields=_build_object_fields(c.get("gql_object_fields") or []),
                        # The selection carries arguments (a list's row limit, a connection's
                        # page bound) that the object-field shape alone cannot rebuild.
                        gql_selection=c.get("gql_selection"),
                        gql_object_type=c.get("gql_object_type"),
                        gql_is_list=c.get("gql_is_list", False),
                    )
                    for c in t.get("columns", [])
                    if apply_sql_name(c["name"]) not in _read_through
                ]
                + _model_read
                + [c for c in _lost.values() if not c.gql_selection]
                + [
                    _endpoint_column_over_held(
                        _held.get(_sql_name, {}),
                        name=f"_nf_{apply_sql_name(a['name'])}",
                        native_filter_type="graphql_arg",
                        # REQ-1986: required where the schema requires it (non-null, no default).
                        native_filter_required=required,
                        # REQ-1426: a native-filter column is a column — it carries the argument's
                        # resolved type like any other. Omitting it wrote NULL data_type rows the
                        # catalog then rendered as "unknown". _gql_to_provisa_type always yields a
                        # key of this map, so an unmapped type is a defect and must raise.
                        data_type=_PROVISA_TO_PHYSICAL_TYPE[a["provisa_type"]],
                    )
                    for a, required in arguments(t)
                ],
            )
            try:
                await table_repo.upsert(conn, await table_repo.keep_unstated(conn, tbl))
            except table_repo.ColumnDropRefused as refused:
                # The remote dropped a field something here still refers to: the table is left
                # as it was and reported.
                held = await table_repo.get_by_name(conn, source_id, "graphql", _sql_name)
                unchanged.append(
                    {
                        "id": held["id"] if held else None,
                        "name": refused.table_name,
                        "columns": await readable_columns_report(conn, reader, refused.columns),
                    }
                )

        missing = await table_repo.missing_generated(
            conn,
            source_id,
            "graphql",
            {t.get("registered_name") or apply_sql_name(t["name"]) for t in tables},
        )
        for name in missing:
            losses[(source_id, "graphql", name)] = frozenset({source_loss.WHOLE_TABLE})
        await source_loss.settle(conn, losses)
        return [
            *[
                {
                    "id": table_id,
                    "name": name,
                    "dependents": [
                        d.as_dict() for d in await readable_dependents(conn, reader, dependents)
                    ],
                }
                for name, (table_id, dependents) in missing.items()
                if dependents
            ],
            *unchanged,
        ]


async def _upsert_relationships_to_semantic_layer(  # REQ-313, REQ-598
    relationships: list[dict],
    model_db,
    state=None,
) -> None:
    """Upsert detected intra-source relationships, then retry any config relationships deferred at startup."""
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as rel_repo

    async with model_db.acquire() as conn:
        for r in relationships or []:
            # No per-relationship catch: a generated relationship that names a table/column the
            # registry does not hold is a mapper bug, not a tolerable miss -- let it fail the
            # registration by name (rel_repo.upsert raises ValueError) rather than warn and leave
            # the relationship silently absent. The deferred-config retry below is the one place a
            # not-yet-registered table is expected, and it alone leaves one waiting for it.
            await rel_repo.upsert(
                conn,
                Relationship(
                    id=r["id"],
                    source_table_id=r["source_table_id"],
                    target_table_id=r["target_table_id"],
                    source_column=r["source_column"],
                    target_column=r["target_column"],
                    cardinality=Cardinality(r.get("cardinality", "many-to-one")),
                    source_json_key=r.get("source_json_key") or None,
                ),
            )
        # Retry config relationships deferred at startup (tables may now exist). One still
        # waiting for a table another remote source registers stays deferred; one on a column its
        # table was registered without is named in the log with its source (REQ-2400); anything
        # else fails, naming the relationship (config_loader.register_waiting_relationships).
        cfg = getattr(state, "config", None) if state is not None else None
        if cfg is not None:
            from provisa.core.config_loader import register_waiting_relationships

            await register_waiting_relationships(conn, cfg)


@router.post("")
async def register_graphql_remote_source(
    request: Request,  # REQ-307, REQ-308, REQ-311, REQ-312, REQ-597, REQ-598, REQ-599
    body: GraphQLRemoteSourceRequest,
):
    """Add a remote GraphQL source. Its schema is read to confirm the endpoint and the
    credential, and no table is registered: every table the schema offers is listed by the
    Register Table picker, and the steward registers the ones wanted (REQ-308)."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import _rebuild_schemas, state
    from provisa.graphql_remote.brands import offered_mutation_count
    from provisa.graphql_remote.introspect import introspect_schema
    from provisa.graphql_remote.mapper import map_schema

    if body.brand:
        return await _register_branded_source(request, body)
    if not body.url:
        raise ApiError(422, "graphql_remote.url_required", "A GraphQL endpoint URL is required")

    actor = await _vault_writer(request, body.auth)  # before the remote is called

    # The row keeps the endpoint as written; a ``${env:...}`` reference is read at what it names,
    # as boot resolves a config-declared path (app_loaders).
    url = await _resolved_credential(body.url)
    # Introspected with the credential as entered: its value, or what its reference names.
    called = await _auth_resolved(body.auth)
    try:
        schema = await introspect_schema(url, called)
        offered, _, _ = map_schema(
            schema, body.namespace, body.source_id, body.domain_id, only=set()
        )
    except Exception as exc:
        raise ApiError(
            422,
            "graphql_remote.introspection_failed",
            f"Introspection failed: {exc}",
            error=str(exc),
        ) from exc

    if state.model_db is None:
        raise ApiError(503, "graphql_remote.database_not_connected", "Database not connected")
    # REQ-2267: a credential entered as a value goes to the org's vault, and the source holds its
    # reference. The row keeps the endpoint as written, and the code is written from it as the
    # build reads it, introspected with the credential the reference names.
    held = await _auth_held(body.source_id, body.auth, actor=actor)
    mapping = await _recorded_mapping(state.model_db, body.source_id, body.url, held, None)

    db = state.model_db

    async def _save() -> dict:
        """Store the source, and have this worker follow it."""
        async with db.acquire() as _conn:
            await _persist_source(
                request,
                body.source_id,
                body.url,
                body.description,
                body.namespace,
                held,
                None,
                _conn,
                cache_ttl=_declared_cache_ttl(body),
                mapping=mapping,
            )
            if body.domain_id:
                from provisa.core.repositories import domain as domain_repo

                # REQ-1919: written when created; "" is the column's own default.
                await domain_repo.ensure(_conn, body.domain_id, "")
        versions = await count_source_moves(state, db)  # REQ-1914: before its address follows
        state.graphql_remote_sources.hold(
            body.source_id,
            {
                "source_id": body.source_id,
                "url": url,
                "namespace": body.namespace,
                "domain_id": body.domain_id,
                "auth": called,
                "cache_ttl": body.cache_ttl,
                "field_overrides": body.field_overrides or {},
                # Kept so the picker and each table registration read it without asking the remote again.
                "schema": schema,
                "tables": [],
                "functions": [],
                "relationships": body.relationships or [],
            },
            version=versions[body.source_id],
        )
        await _rebuild_schemas()
        log.info(
            "Added GraphQL remote source %s (%d tables on offer)", body.source_id, len(offered)
        )
        return {
            "source_id": body.source_id,
            **remote_source_counts(0, len(offered), offered_mutation_count(schema)),
            "relationships": 0,
            "table_names": [],
        }

    return await saved_to_its_end(_save())


@router.post("/{source_id}/refresh")
async def refresh_graphql_remote_source(request: Request, source_id: str):  # REQ-311, REQ-598
    """Read a remote source's schema again and bring its REGISTERED tables up to date with it.
    Nothing new is registered: a table the schema has gained is on offer, and a table or column it
    has lost is kept and raised as a finding (REQ-1387)."""
    require_capability_request(request, "source_registration")
    from provisa.api.admin._graphql_table_registration import (
        refreshed_registered_tables,
        remember_table,
        source_offer,
    )
    from provisa.graphql_remote.brands import offered_mutation_count
    from provisa.api.app import _rebuild_schemas, state

    sources = state.graphql_remote_sources
    if source_id not in sources:
        raise ApiError(
            404,
            "graphql_remote.source_not_found",
            f"GraphQL remote source {source_id!r} not found",
            source_id=source_id,
        )

    from provisa.api.org_runtime import sources_of

    # REQ-1914: what is stored again is the registration of the source as the model in force has
    # it: refused while it moves, never one of the place it was.
    reg = state.graphql_remote_sources.of(sources_of(state)).get(source_id)
    if reg.get("brand"):
        # REQ-1923: a branded source's schema ships with Provisa and its tables are registered
        # one at a time; there is nothing here to re-introspect.
        raise ApiError(
            409,
            "graphql_remote.branded_source_not_refreshed",
            f"Source {source_id!r} uses a schema that ships with Provisa",
            source_id=source_id,
        )
    if state.model_db is None:
        raise ApiError(503, "graphql_remote.database_not_connected", "Database not connected")
    try:
        reg["schema"] = None  # read again, not answered from what is kept
        offered = await source_offer(state, source_id)
        assert offered is not None
        offer, _ = offered
        tables = await refreshed_registered_tables(state, offer, reg)
    except Exception as exc:
        raise ApiError(
            422,
            "graphql_remote.reintrospection_failed",
            f"Re-introspection failed: {exc}",
            error=str(exc),
        ) from exc

    # REQ-1918: tables the remote schema no longer has that something still refers to.
    kept_tables = await _upsert_tables_to_semantic_layer(
        source_id, reg.get("domain_id", ""), tables, state.model_db, reader_for_request(request)
    )
    reg["tables"] = []
    for table in tables:
        await remember_table(state, reg, table["sql_name"], table)
    await _rebuild_schemas()

    log.info("Refreshed GraphQL remote source %s (%d tables)", source_id, len(tables))
    return {
        "source_id": source_id,
        **remote_source_counts(
            len(tables),
            len(offer.table_index(reg.get("namespace", ""))),
            offered_mutation_count(offer.schema()),
        ),
        "relationships": len(reg.get("relationships", [])),
        "table_names": [t["name"] for t in tables],
        "kept_tables": kept_tables,
    }


@router.get("/brands")
async def list_graphql_remote_brands(request: Request):  # REQ-1923
    """The branded sources this build carries, for the source picker."""
    require_capability_request(request, "source_registration")
    from provisa.graphql_remote.brands import BRANDS

    return [{"id": b.id, "label": b.label, "namespace": b.namespace} for b in BRANDS.values()]


@router.get("")
async def list_graphql_remote_sources(request: Request):  # REQ-598
    """List all registered GraphQL remote sources."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state

    sources = getattr(state, "graphql_remote_sources", {})
    return [{**reg, "auth": _auth_without_secret(reg.get("auth"))} for reg in sources.values()]
