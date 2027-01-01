# Copyright (c) 2026 Kenneth Stott
# Canary: ad7cb300-5a7f-4937-a662-ec8ac7f97d54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Register Table on a query-API source (REQ-1670 neo4j, REQ-1683 sparql): the per-type preview
behind the form and the endpoint persistence the ``registerTable``/``updateTable`` mutations run.

A query-API source has no tables to list — its table IS a query projection — so the form previews
the query (rows + inferred column types), the operator names the table, and registration writes
the same ``api_sources``/``api_endpoints`` rows config load writes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.http_failure import describe_http_failure
from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.core.schema_org import sources

if TYPE_CHECKING:
    from provisa.api.admin.types import MutationResult, QueryPreviewType
    from provisa.codesource.manifest import Manifest
    from provisa.core.auth_models import ApiAuth
    from provisa.core.database import Connection
    from provisa.core.models import Source, Table

QUERY_API_TYPES = frozenset({"neo4j", "sparql"})


async def source_row(conn: "Connection", source_id: str) -> dict[str, Any] | None:
    res = await conn.execute_core(
        select(
            sources.c.id,
            sources.c.type,
            sources.c.host,
            sources.c.port,
            sources.c.database,
            sources.c.mapping,
            sources.c.base_url,
            sources.c.federation_hints,
            sources.c.username,  # REQ-2138, REQ-295: the source's credential, as held
            sources.c.password_ref,
        ).where(sources.c.id == source_id)
    )
    row = res.fetchone()
    return dict(row._mapping) if row is not None else None


def sparql_source_refusal(
    source_id: str, source_type: str, mapping: dict, endpoint_url: str, username: str, password: str
) -> "MutationResult | None":  # REQ-2138
    """The refusal for a sparql source whose credential is not one there is, or that reads
    Provisa's own endpoint with no credential; None for a source that may be saved (and for
    every other type)."""
    from provisa.api.admin.types import MutationResult
    from provisa.sparql.source import (
        OwnEndpointNeedsCredential,
        SparqlCredentialInvalid,
        require_credential,
        sparql_auth,
    )

    if source_type != "sparql":
        return None
    try:
        require_credential(
            source_id, endpoint_url, sparql_auth(source_id, mapping, username, password)
        )
    except (OwnEndpointNeedsCredential, SparqlCredentialInvalid) as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


def refresh_sparql_api_source(
    source_id: str, mapping: dict, endpoint_url: str, username: str, password: str
) -> None:  # REQ-2138
    """After a sparql source's save: its live api source (once a table has made one) reads the
    endpoint under the credential just saved, as a restart would load it."""
    from provisa.api.app import state
    from provisa.sparql.persist import sparql_config_from_source

    if source_id not in state.api_sources:
        return
    _, api_source = sparql_config_from_source(
        source_id=source_id,
        endpoint_url=endpoint_url,
        options=mapping,
        username=username,
        password=password,
    )
    state.api_sources[source_id] = api_source


async def follow_source_edit(conn: "Connection", source: "Source") -> None:
    """After an edited source's row is written, in its transaction: every table registered on it is
    read at the address just saved. A type whose tables are called through an ``api_sources`` row
    built from its ``sources`` row; an OpenAPI source's is written by its own registration."""
    from provisa.api_source.persist import move_api_source

    kind = source.type.value
    if kind == "neo4j":
        from provisa.neo4j.persist import neo4j_config_from_source
        from provisa.neo4j.source import tx_path

        _, api_source = neo4j_config_from_source(
            source_id=source.id,
            host=source.host,
            port=source.port,
            database=source.database,
            base_url=source.base_url,
            hints=source.federation_hints,
            username=source.username,
            password=source.password,
        )
        await move_api_source(conn, source.id, api_source.base_url, tx_path(source.database))
    elif kind == "sparql":
        from provisa.sparql.persist import sparql_config_from_source
        from provisa.sparql.source import endpoint_path

        _, api_source = sparql_config_from_source(
            source_id=source.id,
            endpoint_url=source.host,
            options=source.mapping,
            username=source.username,
            password=source.password,
        )
        await move_api_source(conn, source.id, api_source.base_url, endpoint_path(source.host))
    elif kind == "quickbooks":
        await _move_quickbooks(conn, source)


async def _move_quickbooks(conn: "Connection", source: "Source") -> None:  # REQ-2197
    """The company's address, and the app's credential, which its api source keeps a copy of."""
    from provisa.api_source.openapi_endpoint import store_openapi_auth, stored_openapi_auth
    from provisa.api_source.persist import move_api_source
    from provisa.core.schema_org import api_sources
    from provisa.quickbooks.settings import parse

    held = await conn.execute_core(select(api_sources.c.id).where(api_sources.c.id == source.id))
    if held.fetchone() is None:  # no table registered on it yet: its settings are read then
        return
    settings = parse(
        source.id,
        username=source.username,
        password=source.password,
        database=source.database,
        mapping=source.mapping,
    )
    await move_api_source(conn, source.id, settings.base_url, None)
    auth = settings.auth().model_dump()
    if await stored_openapi_auth(conn, source.id) != auth:
        await store_openapi_auth(conn, source.id, auth)


async def is_quickbooks_source(conn: "Connection", source_id: str) -> bool:
    """REQ-2197: whether ``source_id`` is a QuickBooks source, whose tables carry no query."""
    row = await source_row(conn, source_id)
    return row is not None and row["type"] == "quickbooks"


async def preview_sparql(conn: "Connection", source_id: str, query: str) -> "QueryPreviewType":
    """Run the SPARQL SELECT (LIMIT 5) against the source's endpoint and infer the columns: one per
    variable the answer's head names, typed by its bindings' XSD datatypes (text otherwise)."""
    import httpx

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.api_source.normalizers import sparql_bindings
    from provisa.api_source.persist import data_type_for_api_column
    from provisa.sparql.persist import sparql_config_from_source
    from provisa.sparql.reasoning import inferred_iri
    from provisa.sparql.source import infer_columns, probe_endpoint

    row = await source_row(conn, source_id)
    if row is None or row["type"] != "sparql":
        return QueryPreviewType(error=f"{source_id!r} is not a registered sparql source")
    try:
        # REQ-2138: the preview reads the endpoint under the source's own credential, as its
        # slice and its tables do; one reading Provisa's own endpoint with none is refused.
        cfg, _ = sparql_config_from_source(
            source_id=source_id,
            endpoint_url=row["host"],
            options=row["mapping"] or {},
            username=row["username"],
            password=row["password_ref"],
        )
    except ValueError as exc:
        return QueryPreviewType(error=str(exc))
    if inferred_iri(query) is not None:
        return await _preview_inferred(row, cfg.auth, query)
    try:
        results = await probe_endpoint(cfg, query)
    except httpx.HTTPError as exc:
        return QueryPreviewType(error=describe_http_failure(exc))
    except ValueError as exc:
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    columns = infer_columns(results)
    if not columns:
        return QueryPreviewType(
            error="The answer names no SELECT variables; columns cannot be inferred."
        )
    return QueryPreviewType(
        rows=sparql_bindings(results),
        columns=[
            QueryPreviewColumnType(name=c.name, data_type=data_type_for_api_column(c.type))
            for c in columns
        ],
    )


async def _preview_inferred(
    row: dict[str, Any], auth: "ApiAuth | None", query: str
) -> "QueryPreviewType":
    """REQ-2138: preview an inferred class or property of the source's reasoner: the source's
    classification, reasoned now from the slice its endpoint answers under the source's own
    credential (``auth``), and the first rows of the IRI the query names -- a class's members
    (``member``), a property's pairs (``subject``, ``value``)."""
    import httpx

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.core.secrets import resolve_secrets
    from provisa.sparql import reasoning
    from provisa.sparql.source import credential_headers, sparql_headers

    try:
        reasoner = reasoning.source_reasoner(row["id"], row["mapping"] or {})
    except ValueError as exc:
        return QueryPreviewType(error=str(exc))
    if reasoner is None:
        return QueryPreviewType(
            error=f"{row['id']!r} names no reasoner; a query of one IRI reads an inferred class "
            "or property"
        )
    iri = reasoning.inferred_iri(query)
    assert iri is not None
    try:
        found = await reasoning.classification(
            row["id"],
            reasoner[1],
            resolve_secrets(row["host"]),
            {**sparql_headers(), **credential_headers(auth)},
            ttl=0,
        )
    except (reasoning.ReasonerFailed, httpx.HTTPError) as exc:
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    kind = found.signature.kind(iri)
    if kind is None:
        return QueryPreviewType(error=f"<{iri}> is not a class or property the axioms name")
    names = ["member"] if kind == "class" else ["subject", "value"]
    facts = found.facts.get(iri, [])[:PREVIEW_ROWS]
    return QueryPreviewType(
        rows=[dict(zip(names, fact)) for fact in facts],
        columns=[QueryPreviewColumnType(name=n, data_type="text") for n in names],
    )


# Documents a pipeline preview returns.
PREVIEW_ROWS = 5


async def preview_pipeline(
    conn: "Connection", source_id: str, native_query: str, arguments: list[dict]
) -> "QueryPreviewType":
    """REQ-1980: run a native query on a MongoDB source with sample ``arguments`` (each
    ``{name, dataType, value}``) and return up to five documents and the columns they suggest.
    Failures come back as ``error``: a half-written pipeline is the normal state of the editor."""
    import asyncio
    import json

    from bson import json_util

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.core.parameter_values import convert
    from provisa.federation.registry_view import registered_sources
    from provisa.mongodb.fetch import MongoConnection, aggregate_row_batches
    from provisa.mongodb.native_query import bind, check
    from provisa.mongodb.pipeline_rows import infer_columns

    from provisa.api.app import state

    row = await source_row(conn, source_id)
    if row is None or row["type"] != "mongodb":
        return QueryPreviewType(error=f"{source_id!r} is not a registered mongodb source")
    try:
        values = {
            a["name"]: (
                convert(a.get("value"), a["dataType"], table="preview", parameter=a["name"]),
                a["dataType"],
            )
            for a in arguments
        }
        query = check("preview", native_query, set(values))
        pipeline = [*bind(query, values), {"$limit": PREVIEW_ROWS}]
        source = next(s for s in await registered_sources(state, conn) if s.id == source_id)
        mongo = MongoConnection.from_source(source)
        database = source.database

        def _run() -> list[dict]:
            return [
                doc
                for batch in aggregate_row_batches(
                    mongo, database, query.input_collection, pipeline, PREVIEW_ROWS
                )
                for doc in batch
            ]

        docs = await asyncio.to_thread(_run)
    except Exception as exc:  # allow-blind-except: a preview reports every failure as its error
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    return QueryPreviewType(
        rows=[
            json.loads(json_util.dumps(d, json_options=json_util.RELAXED_JSON_OPTIONS))
            for d in docs
        ],
        columns=[
            QueryPreviewColumnType(name=c.name, data_type=c.data_type, path=c.path)
            for c in infer_columns(docs)
        ],
    )


async def preview_qdrant_search(
    conn: "Connection", source_id: str, native_query: str, arguments: list[dict]
) -> "QueryPreviewType":
    """REQ-1983: run a Qdrant search template with sample ``arguments`` (each ``{name, dataType,
    value}``, placed into the request as JSON values) and return up to five points and the columns
    they suggest. Failures come back as ``error``."""
    import json

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.federation.registry_view import registered_sources
    from provisa.qdrant.table import preview_search

    from provisa.api.app import state

    row = await source_row(conn, source_id)
    if row is None or row["type"] != "qdrant":
        return QueryPreviewType(error=f"{source_id!r} is not a registered qdrant source")
    try:
        source = next(s for s in await registered_sources(state, conn) if s.id == source_id)
        docs, columns = await preview_search(state, source, native_query, arguments, PREVIEW_ROWS)
    except Exception as exc:  # allow-blind-except: a preview reports every failure as its error
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    return QueryPreviewType(
        rows=[json.loads(json.dumps(d, default=str)) for d in docs],
        columns=[
            QueryPreviewColumnType(name=c.name, data_type=c.data_type, path=c.path) for c in columns
        ],
    )


async def preview_cosmos_query(
    conn: "Connection", source_id: str, native_query: str, arguments: list[dict]
) -> "QueryPreviewType":
    """REQ-1982: run a Cosmos DB query table's query ({"container", "query"}) with sample
    ``arguments`` (each ``{name, dataType, value}``, sent as the query's @parameters) and return
    up to five documents and the columns they suggest. Failures come back as ``error``."""
    import asyncio
    import json

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.cosmosdb.fetch import CosmosConnection, iter_query_batches
    from provisa.cosmosdb.table import json_value, parse
    from provisa.core.parameter_values import convert
    from provisa.federation.registry_view import registered_sources
    from provisa.mongodb.pipeline_rows import infer_columns

    from provisa.api.app import state

    row = await source_row(conn, source_id)
    if row is None or row["type"] != "cosmosdb":
        return QueryPreviewType(error=f"{source_id!r} is not a registered cosmosdb source")
    try:
        query = parse("preview", native_query)
        parameters = [
            {
                "name": f"@{a['name']}",
                "value": json_value(
                    convert(a.get("value"), a["dataType"], table="preview", parameter=a["name"])
                ),
            }
            for a in arguments
        ]
        source = next(s for s in await registered_sources(state, conn) if s.id == source_id)
        cosmos = CosmosConnection.from_source(source)
        docs = await asyncio.to_thread(
            lambda: next(
                iter_query_batches(cosmos, query.container, query.query, parameters, PREVIEW_ROWS),
                [],
            )[:PREVIEW_ROWS]
        )
    except Exception as exc:  # allow-blind-except: a preview reports every failure as its error
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    return QueryPreviewType(
        rows=[json.loads(json.dumps(d, default=str)) for d in docs],
        columns=[
            QueryPreviewColumnType(name=c.name, data_type=c.data_type, path=c.path)
            for c in infer_columns(docs)
        ],
    )


async def preview_es_search(
    conn: "Connection", source_id: str, native_query: str, arguments: list[dict]
) -> "QueryPreviewType":
    """REQ-2017: run a native search on an Elasticsearch source with sample ``arguments`` (each
    ``{name, dataType, value}``) and return up to five rows and the columns they suggest: the
    buckets' keys and metrics for a search with aggregations, else the mapping's fields the hits
    hold. Failures come back as ``error``."""
    import asyncio
    import itertools
    import json

    from provisa.api.admin.types import QueryPreviewColumnType, QueryPreviewType
    from provisa.core.parameter_values import convert
    from provisa.elasticsearch.fetch import ESConnection
    from provisa.elasticsearch.native_query import parse
    from provisa.elasticsearch.native_table import preview_columns, row_batches
    from provisa.federation.registry_view import registered_sources

    from provisa.api.app import state

    row = await source_row(conn, source_id)
    if row is None or row["type"] != "elasticsearch":
        return QueryPreviewType(error=f"{source_id!r} is not a registered elasticsearch source")
    try:
        values = {
            a["name"]: convert(a.get("value"), a["dataType"], table="preview", parameter=a["name"])
            for a in arguments
        }
        search = parse("preview", native_query)
        source = next(s for s in await registered_sources(state, conn) if s.id == source_id)
        es = ESConnection.from_source(source)

        def _run() -> tuple[list[dict], list]:
            docs = list(
                itertools.islice(
                    (
                        doc
                        for batch in row_batches(es, "preview", native_query, values, PREVIEW_ROWS)
                        for doc in batch
                    ),
                    PREVIEW_ROWS,
                )
            )
            return docs, preview_columns(es, search.index, docs, search.buckets)

        docs, columns = await asyncio.to_thread(_run)
    except Exception as exc:  # allow-blind-except: a preview reports every failure as its error
        return QueryPreviewType(error=f"{type(exc).__name__}: {exc}")
    return QueryPreviewType(
        rows=[json.loads(json.dumps(d, default=str)) for d in docs],
        columns=[
            QueryPreviewColumnType(name=c.name, data_type=c.data_type, path=c.path) for c in columns
        ],
    )


async def pipeline_table_refusal(conn: "Connection", model: "Table") -> "MutationResult | None":
    """REQ-1980: a MongoDB table registered with a native query is a pipeline table, checked
    before its row lands: the query parses, names only its declared arguments and uses each, and
    only reads. None for every other table."""
    from provisa.api.admin.types import MutationResult
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.table import CodeTableRefused
    from provisa.cosmosdb.table import CosmosTableRefused
    from provisa.cosmosdb.table import check_table as check_cosmos_table
    from provisa.elasticsearch.native_query import NativeSearchRefused
    from provisa.elasticsearch.native_query import check_table as check_search_table
    from provisa.mongodb.native_query import NativeQueryRefused, check_table
    from provisa.qdrant.table import QdrantTableRefused
    from provisa.qdrant.table import check_table as check_qdrant_table

    row = await source_row(conn, model.source_id)
    try:
        if row is not None and row["type"] == "cosmosdb":
            # REQ-1982: a container or a query table; its parameters are checked either way.
            check_cosmos_table(model)
        elif row is not None and row["type"] == "qdrant":
            # REQ-1983: a collection table or a search; its arguments are checked either way.
            check_qdrant_table(model)
        elif model.query_template and row is not None and row["type"] == "mongodb":
            check_table(model)
        elif model.query_template and row is not None and row["type"] == "elasticsearch":
            # REQ-2017: an index table, or a native search; a search is checked here.
            check_search_table(model)
        elif row is not None and row["type"] in CODE_SOURCE_TYPES:
            # REQ-1984, REQ-1993: checked against the function it names, in the code as read.
            await _check_code_table(model)
    except (
        NativeQueryRefused,
        NativeSearchRefused,
        CosmosTableRefused,
        QdrantTableRefused,
        CodeTableRefused,
    ) as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    except BundleRefused as refused:  # the source's code could not be installed or read
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


async def _check_code_table(model: "Table") -> None:
    """``model`` against the functions its code source offers, the source prepared (installed and
    read) as it is for a read."""
    from provisa.codesource.table import check_table as check_code_table

    check_code_table(model)
    check_code_table(model, await _code_manifest(model))


async def _code_manifest(model: "Table") -> "Manifest":
    """The code of ``model``'s code source, prepared (installed and read) as it is for a read:
    from the process's cache once a registration has prepared it."""
    from provisa.api.app import state
    from provisa.codesource.source import context_for, prepare
    from provisa.federation.registry_view import registered_sources

    (source,) = [s for s in await registered_sources(state) if s.id == model.source_id]
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    return prepared.manifest


async def registration_manifest(conn: "Connection", model: "Table") -> "Manifest | None":
    """REQ-1375 (amended 2026-12-09): a code table's code as its admin registration read it (the
    read :func:`pipeline_table_refusal` checked the table against), for ``table_repo.upsert`` to
    apply its ``@table tags=`` at the first registration. None: not a code source's table."""
    row = await source_row(conn, model.source_id)
    if row is None or row["type"] not in CODE_SOURCE_TYPES:
        return None
    return await _code_manifest(model)


async def persist_query_api_registration(
    conn: "Connection", model: "Table"
) -> "MutationResult | None":
    """After the registered_tables row lands: refuse a query-API table with no query, else persist
    its endpoint and mirror it into the live endpoint map the schema builder and event loop read.
    No-op for every other source type."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state

    row = await source_row(conn, model.source_id)
    if row is not None and row["type"] == "quickbooks":
        return await _persist_quickbooks_table(conn, model)
    if row is None or row["type"] not in QUERY_API_TYPES:
        return None
    if not model.query_template:
        return MutationResult(
            success=False,
            message=f"A table on a {row['type']} source requires the query that produces its rows.",
            code="schema.query_template_required",
            params={"table": model.table_name, "source_type": row["type"]},
        )
    if row["type"] == "neo4j":
        from provisa.neo4j.persist import persist_neo4j_table

        api_source, endpoint = await persist_neo4j_table(
            conn,
            source_id=model.source_id,
            host=row["host"],
            port=row["port"],
            database=row["database"],
            base_url=row["base_url"],
            hints=row["federation_hints"],
            username=row["username"],
            password=row["password_ref"],
            table_name=model.table_name,
            query_template=model.query_template,
            columns=model.columns,
            ttl=model.cache_ttl or 300,
        )
    else:
        from provisa.sparql.persist import persist_sparql_table
        from provisa.sparql.source import OwnEndpointNeedsCredential, SparqlCredentialInvalid

        try:
            api_source, endpoint = await persist_sparql_table(
                conn,
                source_id=model.source_id,
                endpoint_url=row["host"],
                table_name=model.table_name,
                query_template=model.query_template,
                columns=model.columns,
                ttl=model.cache_ttl or 300,
                options=row["mapping"] or {},  # REQ-2138: its reasoner, its credential's kind
                username=row["username"],
                password=row["password_ref"],
            )
        except (OwnEndpointNeedsCredential, SparqlCredentialInvalid) as refused:
            return MutationResult(
                success=False, message=str(refused), code=refused.code, params=refused.params
            )
    if not isinstance(getattr(state, "api_sources", None), dict):
        state.api_sources = {}
    # REQ-1914: what the model in force reads the source's other tables by stays until the model
    # read with this table is.
    state.api_sources.setdefault(api_source.id, api_source)
    from provisa.api_source.endpoints import put_endpoint

    put_endpoint(state, endpoint)
    return None


async def _persist_quickbooks_table(conn: "Connection", model: "Table") -> "MutationResult | None":
    """REQ-2197: a QuickBooks table is an entity of the company; its endpoint is the entity's
    query, written from the source's settings, and mirrored into live state."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.api_source.endpoints import put_endpoint
    from provisa.federation.registry_view import registered_sources
    from provisa.quickbooks.persist import QuickBooksTableRefused, persist_quickbooks_table
    from provisa.quickbooks.settings import InvalidQuickBooksSource, parse

    (source,) = [s for s in await registered_sources(state, conn) if s.id == model.source_id]
    try:
        settings = parse(
            source.id,
            username=source.username,
            password=source.password,
            database=source.database,
            mapping=source.mapping,
        )
        api_source, endpoint = await persist_quickbooks_table(conn, settings, model)
    except InvalidQuickBooksSource as invalid:
        return MutationResult(
            success=False,
            message=str(invalid),
            code="quickbooks.source_invalid",
            params={"source": model.source_id},
        )
    except QuickBooksTableRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    if not isinstance(getattr(state, "api_sources", None), dict):
        state.api_sources = {}
    # REQ-1914: what the model in force reads the source's other tables by stays until the model
    # read with this table is.
    state.api_sources.setdefault(api_source.id, api_source)
    put_endpoint(state, endpoint)
    return None
