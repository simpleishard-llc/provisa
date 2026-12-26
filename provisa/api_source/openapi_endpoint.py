# Copyright (c) 2026 Kenneth Stott
# Canary: 7572a59e-4598-4775-90d1-31f4b1a7f27d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The endpoint a registered OpenAPI table is served from (REQ-316, REQ-318).

Every OpenAPI table is read through ``api_source.caller`` — paging, max_pages, the answer cut —
from its ``api_endpoints`` row. That row is derived from the table's registration by
:func:`register_openapi_endpoint`, whichever way the table was registered (the config, or the
admin's one-at-a-time registration): one function, one row, so the two origins cannot drift.
"""

# Requirements: REQ-316, REQ-318, REQ-320, REQ-2100

from __future__ import annotations

from provisa.openapi.address import joined
import json
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update

from provisa.core.paging import PaginationConfig, paging_row
from provisa.core.schema_org import api_endpoints, api_sources, registered_tables

if TYPE_CHECKING:
    from provisa.api_source.models import ApiEndpoint
    from provisa.core.database import Connection
    from provisa.core.models import Table
    from provisa.openapi.mapper import OpenAPIQuery


class NoOperation(LookupError):
    """A registered OpenAPI table whose spec has no GET operation of its name: it has nothing to
    be read from."""

    def __init__(self, source_id: str, table_name: str) -> None:
        super().__init__(
            f"OpenAPI source {source_id!r} has no GET operation for table {table_name!r}"
        )


def normalize_op_id(s: str) -> str:
    return re.sub(r"[_-]", "", s).lower()


def _operation(queries: list[OpenAPIQuery], source_id: str, table_name: str) -> OpenAPIQuery:
    wanted = normalize_op_id(table_name)
    for query in queries:
        if normalize_op_id(query.operation_id) == wanted:
            return query
    raise NoOperation(source_id, table_name)


def openapi_operation(
    spec: dict, source_id: str, table_name: str, pagination: PaginationConfig | None
) -> OpenAPIQuery:
    """The GET operation ``table_name`` is read from (matched on its operation id), its rows
    read where the table's ``pagination`` says they are (REQ-316): the property it names, or the
    answer itself when it names none."""
    from provisa.openapi.mapper import parse_spec

    query = _operation(parse_spec(spec)[0], source_id, table_name)
    rows_field = None if pagination is None else pagination.rows_field
    if rows_field == query.rows_field:
        return query
    queries, _ = parse_spec(spec, rows_fields={query.operation_id: rows_field})
    return _operation(queries, source_id, table_name)


def default_params_from_spec(spec: dict, path: str) -> dict:
    """The query parameters a read of the whole collection at ``path`` is called with: every
    value of a list parameter whose items are an enum (one call then covers each of them), else
    the parameter's declared default. A single-valued enum parameter takes one value a call, so
    it is sent only where it declares a default; without one the read is not filtered by it."""
    from provisa.openapi.mapper import operation_parameters

    defaults: dict = {}
    for p in operation_parameters(spec, path):
        if p.get("in") != "query":
            continue
        name = p.get("name", "")
        if not name:
            continue
        schema = p.get("schema") or p  # Swagger 2.0 declares the type on the parameter itself
        items = schema.get("items") or {}
        if schema.get("type") == "array" and "enum" in items:
            defaults[name] = items["enum"]
        elif "default" in schema:
            defaults[name] = schema["default"]
    return defaults


class NoDeclaredColumns(Exception):
    """A table whose operation declares no response schema, registered with no column of its
    own: nothing says what its rows hold (REQ-1924)."""

    def __init__(self, table_name: str) -> None:
        super().__init__(
            f"table {table_name!r}: its operation declares no response schema, so its columns "
            "are declared when it is registered, and none was"
        )
        self.table_name = table_name


# A declared column's registered (IR) type as the type its value is read as from the answer.
_API_TYPE_OF_IR = {
    "smallint": "integer",
    "integer": "integer",
    "bigint": "integer",
    "float": "number",
    "double": "number",
    "numeric": "number",
    "boolean": "boolean",
    "json": "jsonb",
}


def _declared_fields(table_name: str, columns: list[Any]) -> list[dict]:
    """The response fields of a table whose columns its steward declared (REQ-1924): each column
    of the registration that is not one of the operation's parameters, read as its type says."""
    from provisa.core.ir_types import to_ir

    fields = [
        {"name": c.name, "type": _API_TYPE_OF_IR.get(to_ir(c.data_type), "string")}
        for c in columns
        if not c.native_filter_type and c.data_type
    ]
    if not fields:
        raise NoDeclaredColumns(table_name)
    return fields


def endpoint_columns(
    match: OpenAPIQuery, declared: tuple[str, list[Any]] | None = None
) -> list[dict]:
    """The endpoint's columns: the response's fields, then a param-only column for each path
    parameter and each query parameter that is not also a response field. An operation that
    declares no response schema takes its fields from ``declared``: the table's name and its
    registered columns (REQ-1924)."""
    from provisa.openapi.register import _openapi_to_provisa_type, _schema_to_columns

    if match.columns_declared:
        if declared is None:
            raise NoDeclaredColumns(match.operation_id)
        response = _declared_fields(*declared)
    else:
        response = _schema_to_columns(match.response_schema)
    resp_col_names: set[str] = {c["name"] for c in response}
    api_columns: list[dict] = [
        {
            "name": c["name"],
            "type": c["type"],
            "filterable": True,
            **({"object_fields": c["object_fields"]} if c.get("object_fields") else {}),
        }
        for c in response
    ]
    for p in match.path_params:
        api_columns.append(
            {
                "name": p["name"],
                "type": _openapi_to_provisa_type(p.get("type")),
                "filterable": False,
                "param_type": "path",
                "param_name": p["name"],
                "param_only": True,
            }
        )
    for p in match.query_params:
        if p["name"] in resp_col_names:
            for col in api_columns:
                if col["name"] == p["name"]:
                    col["param_type"] = "query"
                    col["param_name"] = p["name"]
                    break
        else:
            api_columns.append(
                {
                    "name": p["name"],
                    "type": _openapi_to_provisa_type(p.get("type")),
                    "filterable": False,
                    "param_type": "query",
                    "param_name": p["name"],
                    "param_only": True,
                }
            )
    return api_columns


def api_auth(auth_config: dict | None) -> dict | None:
    """An OpenAPI source's auth (``{type, token | username+password | header_name+api_key |
    client_id+client_secret+token_url[+scope]}``)
    as the typed auth the caller applies (core.auth_models.ApiAuth). Secret references are kept
    as written; the caller resolves them at each call."""
    if not auth_config or auth_config.get("type", "none") == "none":
        return None
    kind = auth_config["type"]
    if kind == "bearer":
        return {"type": "bearer", "token": auth_config["token"]}
    if kind == "basic":
        return {
            "type": "basic",
            "username": auth_config["username"],
            "password": auth_config["password"],
        }
    if kind == "api_key":
        return {
            "type": "api_key",
            "key": auth_config["api_key"],
            "name": auth_config["header_name"],
            "location": "header",
        }
    if kind == "oauth2_client_credentials":  # REQ-2265: the caller fetches and holds the token
        auth = {
            "type": "oauth2_client_credentials",
            "client_id": auth_config["client_id"],
            "client_secret": auth_config["client_secret"],
            "token_url": auth_config["token_url"],
        }
        if auth_config.get("scope"):
            auth["scope"] = auth_config["scope"]
        if auth_config.get("token_params"):  # REQ-1874
            auth["token_params"] = auth_config["token_params"]
        return auth
    raise ValueError(f"OpenAPI auth type {kind!r} is not one the caller applies")


#: The credential of each auth type, as the registration states it (:func:`api_auth`).
AUTH_SECRET = {
    "bearer": "token",
    "basic": "password",
    "api_key": "api_key",
    "oauth2_client_credentials": "client_secret",
}


def auth_without_secret(auth: Any) -> dict | None:
    """A source's stored auth (core.auth_models.ApiAuth) as it may leave the server, in the
    shape a registration states it: its type, user name or header name, never the credential.
    A caller that changes the source supplies the credential again."""
    from provisa.core.auth_models import (
        ApiAuthApiKey,
        ApiAuthBasic,
        ApiAuthBearer,
        ApiAuthOAuth2ClientCredentials,
    )

    match auth:
        case None:
            return None
        case ApiAuthBearer():
            return {"type": "bearer"}
        case ApiAuthBasic(username=username):
            return {"type": "basic", "username": username}
        case ApiAuthApiKey(name=name):
            return {"type": "api_key", "header_name": name}
        case ApiAuthOAuth2ClientCredentials(
            client_id=client_id, token_url=token_url, scope=scope, token_params=token_params
        ):
            stated: dict[str, Any] = {
                "type": "oauth2_client_credentials",
                "client_id": client_id,
                "token_url": token_url,
            }
            if scope:
                stated["scope"] = scope
            if token_params:  # REQ-1874
                stated["token_params"] = dict(token_params)
            return stated
    raise ValueError(f"OpenAPI auth {type(auth).__name__} is not one a registration states")


async def register_openapi_source(conn: Connection, source_id: str, base_url: str) -> None:
    """The ``api_sources`` row an OpenAPI source's tables are called through: its base URL. The
    row's auth is the source registration's (:func:`store_openapi_auth`) and is not touched."""
    await conn.upsert(
        api_sources,
        {"id": source_id, "type": "openapi", "base_url": base_url, "auth": None},
        index_elements=["id"],
        update_columns=["base_url"],
    )


async def store_openapi_auth(conn: Connection, source_id: str, auth: dict | None) -> None:
    """Store the typed auth (:func:`api_auth`) the caller applies to ``source_id``'s calls,
    encrypted at rest (REQ-686); None clears it."""
    from provisa.encryption import encryption_service

    # REQ-1557: a ${secret:...} in it is checked before it is encrypted, where the write seam
    # cannot read it.
    from provisa.core.secrets_providers import check_stored

    check_stored(auth)
    stored = None if auth is None else encryption_service().encrypt(json.dumps(auth).encode())
    await conn.execute_core(
        update(api_sources).where(api_sources.c.id == source_id).values(auth=stored)
    )


async def stored_openapi_auth(conn: Connection, source_id: str) -> dict | None:  # REQ-2265
    """The auth stored for ``source_id``'s calls (:func:`store_openapi_auth`), decrypted, in
    the shape :func:`api_auth` writes. None where none is stored: the source's calls then carry
    no credential either, so neither does a re-read of its spec."""
    from provisa.core.secrets import note_entered
    from provisa.encryption import encryption_service

    row = (
        await conn.execute_core(select(api_sources.c.auth).where(api_sources.c.id == source_id))
    ).fetchone()
    if row is None or row.auth is None:
        return None
    auth = json.loads(encryption_service().decrypt(bytes(row.auth)).decode("utf-8"))
    note_entered(auth, stored=True)  # REQ-2087
    return auth


#: Where an OpenAPI source's row keeps what each registered table is read by: its mapping's
#: ``tables``, by table name, each table's key fetches under ``by_keys`` (graphql_remote.by_keys's
#: layout). A process holds them with the source's spec (``state.openapi_specs[source]``).
TABLE_SPECS_KEY = "tables"
BY_KEYS = "by_keys"


def table_key_fetches(spec: dict, match: OpenAPIQuery, columns: list[dict]) -> dict[str, dict]:
    """REQ-2100: each column a registered table read from ``match`` (its endpoint ``columns``)
    fetches its rows by, a list of values in one call, as it is kept (openapi.by_keys.stored):
    the table's own operation, another GET answering a list of its row type that requires the
    list, a batch POST, then another collection of its row type taking the list as an option.
    A table joined on its parameter is read one call per key; these batch them."""
    from provisa.openapi.by_keys import key_fetches, stored
    from provisa.openapi.mapper import parse_spec

    queries, mutations = parse_spec(spec)
    rows = [{"name": c["name"], "type": c["type"]} for c in columns if not c.get("param_only")]
    same = [
        q
        for q in queries
        if match.returns_type is not None
        and q.returns_type == match.returns_type
        and q.is_list
        and not q.path_params
        and q.operation_id != match.operation_id
    ]
    lookups = [q for q in same if any(p.get("required") for p in q.query_params)]
    found = key_fetches(spec, match, rows, lookups, mutations, inputs_are_keys=True)
    for q in same:
        if q in lookups:
            continue
        for column, fetch in key_fetches(spec, q, rows, [], [], inputs_are_keys=True).items():
            found.setdefault(column, fetch)
    return {column: stored(fetch, match, spec) for column, fetch in found.items()}


async def store_key_fetches(
    conn: Connection, source_id: str, table_name: str, by_keys: dict[str, dict]
) -> None:
    """Keep ``table_name``'s key fetches (:func:`table_key_fetches`) on its source's row."""
    from provisa.core.schema_org import sources

    row = (
        await conn.execute_core(select(sources.c.mapping).where(sources.c.id == source_id))
    ).fetchone()
    if row is None:
        raise LookupError(f"OpenAPI source {source_id!r} is not registered")
    mapping = dict(row.mapping or {})  # a source registered with no mapping has none
    specs = dict(mapping.get(TABLE_SPECS_KEY) or {})
    specs[table_name] = {**(specs.get(table_name) or {}), BY_KEYS: by_keys}
    mapping[TABLE_SPECS_KEY] = specs
    from provisa.core.repositories import source as source_repo

    await source_repo.update_values(conn, source_id, {"mapping": mapping})


async def registered_key_fetches(conn: Connection, source_id: str, spec: dict) -> dict[str, dict]:
    """REQ-2100: the key fetches each table already registered of OpenAPI source ``source_id``
    is read by under ``spec``, the source's spec as it is registered again, in its row's layout
    (``mapping["tables"]``, by table name). Each is computed as its registration computes it
    (:func:`register_openapi_endpoint`): from the operation of the table's name and the table's
    paging, over the response's fields, or the columns its steward declared for an operation that
    declares none. A table whose operation ``spec`` no longer has raises :class:`NoOperation`: it
    would have nothing to be read from."""
    from provisa.core.paging import stored_paging

    rows = (
        await conn.execute_core(
            select(api_endpoints.c.table_name, api_endpoints.c.columns, api_endpoints.c.pagination)
            .where(api_endpoints.c.source_id == source_id)
            .order_by(api_endpoints.c.table_name)
        )
    ).fetchall()
    tables: dict[str, dict] = {}
    for row in rows:
        match = openapi_operation(spec, source_id, row.table_name, stored_paging(row.pagination))
        # A declared table's response fields are the stored endpoint's (endpoint_columns wrote
        # them from its registration); table_key_fetches reads only the non-parameter columns.
        columns = list(row.columns) if match.columns_declared else endpoint_columns(match)
        tables[row.table_name] = {BY_KEYS: table_key_fetches(spec, match, columns)}
    return tables


def held_key_fetches(state: Any, source_id: str, table_name: str) -> dict[str, dict]:
    """The key fetches registered ``table_name`` of OpenAPI source ``source_id`` is read by, as
    this process holds them with the source's spec; none for a table registered with none."""
    entry = state.openapi_specs[source_id]
    return ((entry.get(TABLE_SPECS_KEY) or {}).get(table_name) or {}).get(BY_KEYS) or {}


def spec_key_fetches(state: Any, table: Table) -> dict[str, dict]:
    """The key fetches ``table`` will be read by, computed off its source's held spec as its
    registration computes them (:func:`register_openapi_endpoint`), so a table not yet registered
    is judged by what its registration will keep. Raises what that registration raises
    (:class:`NoOperation`, :class:`NoDeclaredColumns`) for a table it would refuse."""
    spec = state.openapi_specs[table.source_id]["spec"]
    match = openapi_operation(spec, table.source_id, table.table_name, table.pagination)
    columns = endpoint_columns(match, (table.table_name, list(table.columns)))
    return table_key_fetches(spec, match, columns)


def hold_key_fetches(state: Any, source_id: str, table_name: str, by_keys: dict) -> None:
    """This process reads ``table_name`` by ``by_keys`` from now on."""
    entry = state.openapi_specs[source_id]
    specs = dict(entry.get(TABLE_SPECS_KEY) or {})
    specs[table_name] = {**(specs.get(table_name) or {}), BY_KEYS: by_keys}
    entry[TABLE_SPECS_KEY] = specs


def batch_endpoint(endpoint: ApiEndpoint, fetch: dict) -> ApiEndpoint:
    """The endpoint a kept key fetch (:func:`table_key_fetches`) of ``endpoint``'s table is called
    through: the table's response columns and the parameter its keys are sent in. The table's
    own operation is its endpoint, without the parameter a join gave one key at a time."""
    from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint, ParamType
    from provisa.core.paging import stored_paging
    from provisa.openapi.by_keys import BODY

    rows = [c for c in endpoint.columns if not c.param_only]
    if fetch["own"]:
        sent = {fetch["parameter"]}
        if not any((c.param_name or c.name) in sent for c in endpoint.columns):
            raise ValueError(
                f"table {endpoint.table_name!r}: its endpoint takes no parameter "
                f"{fetch['parameter']!r} its key fetch sends"
            )
        defaults = {k: v for k, v in endpoint.default_params.items() if k != fetch["input"]}
        return endpoint.model_copy(update={"default_params": defaults})
    body = fetch["style"] == BODY
    keys = ApiColumn(
        name=fetch["parameter"] or _KEYS_BODY,
        type=ApiColumnType.jsonb,
        filterable=False,
        param_type=ParamType.body if body else ParamType.query,
        param_name=fetch["parameter"] or _KEYS_BODY,
        param_only=True,
    )
    return ApiEndpoint(
        source_id=endpoint.source_id,
        path=fetch["path"],
        method=fetch["method"],
        table_name=endpoint.table_name,
        columns=[*rows, keys],
        ttl=endpoint.ttl,
        response_root=fetch["rows_field"],
        error_path=endpoint.error_path,
        pagination=stored_paging(fetch["pagination"]),
        default_params=fetch["default_params"] or {},
        body_encoding="json_value" if body and fetch["parameter"] is None else None,
    )


def keys_given(fetch: dict, values: list) -> dict:
    """What a call of :func:`batch_endpoint` for the rows keyed ``values`` is given: the keys in
    the fetch's parameter as its style says; a body that is the list itself, under the one
    parameter whose value is the whole body."""
    from provisa.openapi.by_keys import keys_sent

    query, body = keys_sent(fetch["style"], fetch["parameter"], values)
    if body is None:
        return query
    return body if fetch["parameter"] is not None else {_KEYS_BODY: body}


#: The body parameter a batch POST whose body is the list of keys itself is given under.
_KEYS_BODY = "keys"


async def register_openapi_endpoint(
    conn: Connection, table: Table, *, spec: dict, ttl: int
) -> dict[str, dict]:
    """Write the ``api_endpoints`` row ``table`` (a registered table of an OpenAPI source) is
    served from, derived from its registration: the operation of its name, its columns and
    default params, and a copy of the table's own paging. The source's ``api_sources`` row
    (:func:`register_openapi_source`) is written before it. Its key fetches (REQ-2100) are kept
    on the source's row and returned."""
    match = openapi_operation(spec, table.source_id, table.table_name, table.pagination)
    columns = endpoint_columns(match, (table.table_name, list(table.columns)))
    # REQ-2061: the table's fixed arguments are sent on every call, over the spec's defaults; each
    # must be one of the operation's parameters, or it would be sent as nothing.
    taken = {p["name"] for p in [*match.path_params, *match.query_params]}
    unknown = sorted(set(table.arguments) - taken)
    if unknown:
        raise ValueError(
            f"table {table.table_name!r}: argument(s) {', '.join(unknown)} are not parameters of "
            f"its operation {match.operation_id!r} (it takes {', '.join(sorted(taken)) or 'none'})"
        )
    defaults = {**default_params_from_spec(spec, match.path), **table.arguments}
    # REQ-2100: how its rows are fetched by a list of keys, kept with the table's spec.
    by_keys = table_key_fetches(spec, match, columns)
    await store_key_fetches(conn, table.source_id, table.table_name, by_keys)
    await conn.upsert(
        api_endpoints,
        {
            "source_id": table.source_id,
            # An operation that declares an address of its own is called there: the caller takes
            # an absolute path as it is and puts the source's address before any other.
            "path": match.path if match.server is None else joined(match.server, match.path),
            "method": "GET",
            "table_name": table.table_name,
            "columns": columns,
            "ttl": ttl,
            "default_params": defaults or None,
            "promotions": table.promotions,
            # REQ-318: a copy of the table's own paging, the one place it is authored.
            "pagination": paging_row(table.pagination),
            "response_root": match.rows_field,  # REQ-316: where the table's paging says its rows are
        },
        index_elements=["source_id", "table_name"],
        update_columns=[
            "path",
            "columns",
            "ttl",
            "default_params",
            "promotions",
            "pagination",
            "response_root",
        ],
    )
    from provisa.core.repositories import table as table_repo

    for col in columns:
        if col.get("object_fields"):
            await table_repo.update_column_values(
                conn,
                select(registered_tables.c.id)
                .where(
                    registered_tables.c.source_id == table.source_id,
                    registered_tables.c.table_name == table.table_name,
                )
                .scalar_subquery(),
                col["name"],
                {"object_fields": col["object_fields"]},
            )
    return by_keys
