# Copyright (c) 2026 Kenneth Stott
# Canary: 8f3a2d1e-9b4c-4f7e-a1d2-3c5e7f9b2d4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SSE handler for GraphQL subscription operations over POST /data/graphql."""

# Requirements: REQ-176, REQ-177, REQ-219, REQ-258, REQ-260, REQ-261, REQ-282, REQ-286

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, AsyncGenerator, cast

if TYPE_CHECKING:
    from provisa.subscriptions.owner import Owner, ReadsAs
    from provisa.subscriptions.pg_provider import PgNotificationProvider
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from graphql import OperationType
from graphql.language.ast import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    OperationDefinitionNode,
    SelectionSetNode,
)
from graphql.language import print_ast

from provisa.api.data.stream_end import graphql_stream_error, new_subscription_id
from provisa.core.operator_floor import OperatorFloorError
from provisa.api.engine_error_names import client_text, client_value
from provisa.api.json_response import dumps, loads
from provisa.api.org_runtime import sources_of
from provisa.audit.context import current_answer
from provisa.usage.delivery import by_frame

log = logging.getLogger(__name__)


class SubscriptionFloorViolation(OperatorFloorError):
    """A subscription request would move a setting the operator owns (REQ-030)."""


def sink_broker_within_floor(requested: str | None) -> str:  # REQ-030, REQ-176
    """The Kafka cluster a sink writes to: the operator's ``KAFKA_BOOTSTRAP_SERVERS``. A request may
    repeat it; any other broker — or a sink when the operator configured no cluster — is refused."""
    operator = os.environ.get("KAFKA_BOOTSTRAP_SERVERS")
    if not operator:
        raise SubscriptionFloorViolation(
            "a Kafka sink needs the operator's broker: KAFKA_BOOTSTRAP_SERVERS is not configured"
        )
    if requested and requested != operator:
        raise SubscriptionFloorViolation(
            f"sink broker {requested!r} is outside the operator's floor: the operator set "
            f"KAFKA_BOOTSTRAP_SERVERS={operator!r}. Omit the broker or use that one."
        )
    return operator


def watermark_within_floor(  # REQ-030, REQ-260
    requested: str | None, registered: str | None, table_name: str
) -> str | None:
    """The column ``table_name`` is polled by: the operator's registered watermark. Whether and how
    a table is polled sets its upstream load, so a request may only repeat it — a different column,
    or one on a table the operator gave none, is refused."""
    if requested is None or requested == registered:
        return registered
    raise SubscriptionFloorViolation(
        f"@watermark({requested}) on {table_name!r} is outside the operator's floor: the operator "
        + (f"polls it by {registered!r}." if registered else "registered no watermark for it.")
        + " Remove the @watermark directive."
    )


def _collect_related_tables(selection_set: SelectionSetNode, type_name: str, ctx) -> set[str]:
    """Recursively collect physical table names referenced via joins in the selection."""
    tables: set[str] = set()
    for sel in selection_set.selections:
        if not isinstance(sel, FieldNode):
            continue
        join_key = (type_name, sel.name.value)
        if join_key in ctx.joins:
            join_meta = ctx.joins[join_key]
            tables.add(join_meta.target.table_name)
            if sel.selection_set:
                tables |= _collect_related_tables(
                    sel.selection_set, join_meta.target.type_name, ctx
                )
    return tables


async def handle_subscription_sse(  # REQ-219, REQ-258, REQ-260, REQ-282
    document,
    ctx,
    rls,
    state,
    variables: dict | None,
    role,
    role_id: str,
    raw_request: Request,
    directives=None,
) -> StreamingResponse | JSONResponse:
    """Execute a GraphQL subscription and stream results as SSE.

    The client sends POST /data/graphql with Accept: text/event-stream.
    Each table change triggers a re-execution of the equivalent query and
    streams the result as `data: {json}\\n\\n`.

    If the request includes ``X-Provisa-Sink: kafka://[broker:port]/topic``,
    results are published to the named Kafka topic instead of streamed back.
    The response is ``202 Accepted`` and the sink runs as a background task
    for the lifetime of the server process.
    """
    # Extract subscription field names and selection set
    sub_fields: list[str] = []
    sub_selection = None
    for defn in document.definitions:
        if isinstance(defn, OperationDefinitionNode):
            sub_selection = defn.selection_set
            for sel in defn.selection_set.selections:
                if isinstance(sel, FieldNode):
                    sub_fields.append(sel.name.value)

    if not sub_fields or not sub_selection:
        return _error_stream(["No subscription fields"])

    # REQ-194: a Hasura-preset table's stream (``<table>_stream``) reads batches past a cursor.
    if sub_fields[0] not in ctx.tables:
        from provisa.compiler.names_table import root_field

        resolved = root_field(ctx, sub_fields[0])
        if resolved is not None and resolved[0] == "graphql_stream":
            return _hasura_stream_sse(
                document, resolved[1], state, variables, role, role_id, raw_request, directives
            )

    # Find table metadata for the first subscription field
    table_meta = ctx.tables.get(sub_fields[0])
    if table_meta is None:
        return _error_stream([f"Unknown subscription field: {sub_fields[0]!r}"])

    table_name = table_meta.table_name
    source_id = table_meta.source_id
    if not state.source_types or source_id not in state.source_types:
        raise KeyError(f"Unknown source_id {source_id!r} in source_types")
    source_type = state.source_types[source_id]

    # Collect all tables referenced in the selection (root + related via joins)
    from provisa.api.role_surface import built_surface

    surface = built_surface(state.surfaces[role_id])  # one snapshot: the parts are of one build
    ctx = surface.context
    related_tables = (
        _collect_related_tables(
            sub_selection.selections[0].selection_set,  # type: ignore[union-attr]
            table_meta.type_name,
            ctx,
        )
        if (
            sub_selection.selections
            and isinstance(sub_selection.selections[0], FieldNode)
            and sub_selection.selections[0].selection_set
        )
        else set()
    )
    all_watch_tables = [table_name] + sorted(related_tables - {table_name})

    query = _as_query(sub_selection, document)

    # Resolve directives: extract from AST if not passed in (e.g. direct SSE calls)
    if directives is None:
        from provisa.compiler.directives import (
            extract_directives,
            extract_directives_from_sql_comments,
            merge_directives,
        )

        _sql_directives = extract_directives_from_sql_comments(print_ast(document))
        directives = merge_directives(_sql_directives, extract_directives(document))

    # REQ-030: the watermark is the operator's (state.table_watermarks) — a request may only repeat it.
    _watermark = watermark_within_floor(
        directives.watermark_column if directives else None,
        (state.table_watermarks or {}).get(table_name),
        table_name,
    )

    # REQ-812: a sink or a stream ends when the principal that started it no longer holds the role
    # it acts as.
    from provisa.subscriptions.owner import ReadsAs, owner_of

    owner = owner_of(raw_request, state, role_id)
    reads = ReadsAs()

    # Kafka sink redirect — @sink directive or X-Provisa-Sink header
    sink_topic = (directives.sink_topic if directives else None) or None
    sink_broker = (directives.sink_broker if directives else None) or None
    sink_header = raw_request.headers.get("x-provisa-sink", "")
    if not sink_topic and sink_header:
        # Parse header URI into topic/broker for _launch_kafka_sink
        _parsed = urlparse(sink_header)
        sink_topic = _parsed.path.lstrip("/") or None
        sink_broker = _parsed.netloc or None
    if sink_topic:
        _broker = sink_broker_within_floor(sink_broker)  # REQ-030: the operator's cluster only
        return await _launch_kafka_sink(
            sink_header=f"kafka://{_broker}/{sink_topic}",
            table_name=table_name,
            table_meta=table_meta,
            source_id=source_id,
            source_type=source_type,
            all_watch_tables=all_watch_tables,
            query=query,
            ctx=ctx,
            rls=rls,
            state=state,
            variables=variables,
            role=role,
            role_id=role_id,
            owner=owner,
            reads=reads,
        )

    disconnect = asyncio.Event()

    async def _on_disconnect() -> None:
        while True:
            if await raw_request.is_disconnected():
                disconnect.set()
                return
            await asyncio.sleep(1)

    async def _run_query() -> dict:
        with reads.scope():
            return await _answer(query, ctx, state, variables, role, role_id)

    subscription_id = new_subscription_id()

    async def generate() -> AsyncGenerator[str, None]:
        task = asyncio.create_task(_on_disconnect())
        try:
            # Initial result
            try:
                data = await _run_query()
                yield f"data: {dumps(data).decode()}\n\n"
            except Exception as exc:
                yield graphql_stream_error(exc, subscription_id, f"initial query of {table_name}")
                return

            effective_watermark = _watermark

            # A table a push listener lands (Kafka, WebSocket) changes when a batch lands in it:
            # its subscription waits for that, never reading the source's feed itself.
            from provisa.core.change_signal import PUSH_SOURCE_TYPES

            use_landed = source_type in PUSH_SOURCE_TYPES and source_type != "ingest"
            # Watch for table changes — pg_notify triggers preferred; poll as fallback
            use_polling_fallback = (
                source_type == "postgresql"
                and table_name not in (state.pg_notify_tables or set())
                and effective_watermark is not None
            )
            use_engine_polling = (
                not use_polling_fallback
                and not use_landed
                and source_type != "postgresql"
                and effective_watermark is not None
            )

            provider_config: dict = {}
            if use_polling_fallback:
                from provisa.subscriptions.polling_provider import DatabaseRowSource

                provider_config["row_source"] = DatabaseRowSource(state.tenant_db)
                provider_config["watermark_column"] = effective_watermark
            elif use_engine_polling:
                pass
            elif source_type == "postgresql" and state.tenant_db:
                provider_config["pool"] = state.tenant_db
            elif source_type == "mongodb":
                source_pool = state.source_pools.of(sources_of(state)).get(source_id)
                provider_config["database"] = source_pool

            try:
                if use_landed:
                    from provisa.subscriptions.landed import LandedNotificationProvider

                    provider = LandedNotificationProvider(source_id, table_meta.schema_name)
                elif use_polling_fallback:
                    from provisa.subscriptions.polling_provider import PollingNotificationProvider

                    watermark_col: str = cast(str, provider_config["watermark_column"])
                    provider = PollingNotificationProvider(
                        row_source=provider_config["row_source"],
                        watermark_column=watermark_col,
                    )
                elif use_engine_polling:
                    assert effective_watermark is not None
                    # The engine supplies its change-polling provider through the seam; a native
                    # engine with no catalog-polling transport returns None (subscription inactive).
                    provider = state.federation_engine.polling_provider(
                        table_meta.catalog_name or "hive",
                        table_meta.schema_name or "default",
                        table_meta.table_name,
                        effective_watermark,
                    )
                    if provider is None:
                        return
                else:
                    from provisa.subscriptions.registry import get_provider

                    provider = get_provider(source_type, provider_config)
            except Exception as exc:
                # No provider, no changes to report: say so and end (stream_end.py), rather than
                # a stream that stays open in silence or closes without a word.
                yield graphql_stream_error(exc, subscription_id, f"provider for {table_name}")
                return

            try:
                use_many = (
                    not use_polling_fallback
                    and source_type == "postgresql"
                    and len(all_watch_tables) > 1
                    and hasattr(provider, "watch_many")
                )
                watcher = (
                    cast("PgNotificationProvider", provider).watch_many(all_watch_tables)
                    if use_many
                    else provider.watch(table_name)
                )
                from provisa.subscriptions.owner import bounded_by_owner, ensure_held

                # REQ-812: the owner losing its role ends the stream with a last frame saying so.
                async for _ in bounded_by_owner(watcher, lambda: ensure_held(state, owner, reads)):
                    if disconnect.is_set():
                        break
                    try:
                        data = await _run_query()
                        yield f"data: {dumps(data).decode()}\n\n"
                    except Exception as exc:
                        # One change's read failed; the stream goes on to the next change.
                        yield graphql_stream_error(
                            exc, subscription_id, f"re-query of {table_name}"
                        )
            except Exception as exc:
                # The change feed itself failed: the last frame says why, and the stream ends.
                yield graphql_stream_error(exc, subscription_id, f"change feed of {table_name}")
            finally:
                try:
                    await provider.close()
                except Exception:
                    pass

        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    from provisa.api.request_timeout import outlive_deadline

    outlive_deadline()
    return StreamingResponse(
        by_frame(generate()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _as_query(selection: SelectionSetNode, subscription: DocumentNode) -> DocumentNode:
    """``selection``, of the validated ``subscription``, as the equivalent query, with the
    fragments it may spread. It is a document, never text: a field whose every selection was left
    out (@skip, @include) has none."""
    operation = OperationDefinitionNode(
        operation=OperationType.QUERY,
        variable_definitions=(),
        directives=(),
        selection_set=selection,
    )
    fragments = (d for d in subscription.definitions if isinstance(d, FragmentDefinitionNode))
    return DocumentNode(definitions=(operation, *fragments))


async def _answer(q_doc: DocumentNode, ctx, state, variables, role, role_id: str) -> dict:
    """The answer to ``q_doc`` (``_as_query``) through the one query pipeline, governed for the
    role as any query is."""
    from provisa.api.data.endpoint import _handle_query

    result = await _handle_query(
        q_doc,
        ctx,
        state,
        variables,
        role,
        "json",
        role_id,
        cache_ttl=None,
        cache_opt_in=False,  # REQ-544: a subscription poll never reads or writes the cache
        debug_trace=False,  # a poll carries no trace hint of its own
        streamed=False,  # REQ-2399: the answer is read here and sent in a frame, not streamed
    )
    # JSONResponse stores serialized bytes in .body
    if isinstance(result, JSONResponse):
        body = result.body
        if isinstance(body, memoryview):
            return loads(bytes(body))
        return loads(body)
    return result  # type: ignore[return-value]


#: Seconds between a stream's reads after a batch that was not full: Hasura's streaming refetch
#: interval default (1 s), as REQ-194 serves Hasura's streaming subscription.
STREAM_REFETCH_SECONDS = 1.0


def _hasura_stream_sse(  # REQ-194
    document, table_meta, state, variables, role, role_id: str, raw_request: Request, directives
) -> StreamingResponse:
    """A Hasura-preset table's ``<table>_stream``: each batch past the cursor, as an SSE frame,
    read through the query pipeline (``_answer``) so it is governed as a query is."""
    from provisa.api.role_surface import built_surface
    from provisa.compiler.hasura_stream import (
        StreamRefused,
        masked_fields,
        stream_batches,
        stream_request,
    )
    from provisa.subscriptions.owner import ReadsAs, bounded_by_owner, ensure_held, owner_of

    if (directives and directives.sink_topic) or raw_request.headers.get("x-provisa-sink"):
        return _error_stream(["A Hasura stream subscription is answered to its client, not a sink"])
    surface = built_surface(state.surfaces[role_id])
    schema, ctx = surface.schema, surface.context
    operation = next(d for d in document.definitions if isinstance(d, OperationDefinitionNode))
    field = next(s for s in operation.selection_set.selections if isinstance(s, FieldNode))
    try:
        masked = masked_fields(state.masking_rules, ctx, table_meta, role_id)
        req = stream_request(schema, operation, field, table_meta, variables, masked)
    except StreamRefused as exc:
        return _error_stream([str(exc)])
    owner = owner_of(raw_request, state, role_id)
    reads = ReadsAs()
    subscription_id = new_subscription_id()

    answer = current_answer()

    async def run(selection: SelectionSetNode) -> dict:
        if answer is not None:
            answer.part()  # REQ-1174: a batch with no rows is sent in no frame
        with reads.scope():
            query = _as_query(selection, document)
            return await _answer(query, ctx, state, variables, role, role_id)

    async def idle() -> bool:
        await asyncio.sleep(STREAM_REFETCH_SECONDS)
        return not await raw_request.is_disconnected()

    async def generate() -> AsyncGenerator[str, None]:
        try:
            # REQ-812: the owner losing its role ends the stream with a last frame saying so.
            batches = stream_batches(req, run, idle)
            async for frame in bounded_by_owner(batches, lambda: ensure_held(state, owner, reads)):
                yield f"data: {dumps(frame).decode()}\n\n"
        except Exception as exc:
            yield graphql_stream_error(exc, subscription_id, f"stream of {table_meta.table_name}")

    from provisa.api.request_timeout import outlive_deadline

    outlive_deadline()
    return StreamingResponse(
        by_frame(generate()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _error_stream(messages: list[str]) -> StreamingResponse:
    """A stream refused before it starts: one frame of ``errors``, each told as a client is told an
    error's text -- the stream is answered with a 200, past the error-response middleware
    (REQ-2087)."""
    payload = {"errors": client_value([{"message": m} for m in messages])}

    async def _gen() -> AsyncGenerator[str, None]:
        yield f"data: {dumps(payload).decode()}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _parse_sink_uri(sink_header: str) -> tuple[str, str]:
    """Parse ``kafka://broker:port/topic`` → (bootstrap_servers, topic).

    The broker is always present: the caller has already resolved it to the operator's cluster
    (``sink_broker_within_floor``, REQ-030/REQ-812). A URI without one is refused by name.
    """
    parsed = urlparse(sink_header)
    topic = parsed.path.lstrip("/")
    if not topic:
        raise ValueError(f"No topic in sink URI: {sink_header!r}")
    if not parsed.netloc:
        raise ValueError(f"No broker in sink URI: {sink_header!r}")
    return parsed.netloc, topic


async def _launch_kafka_sink(  # REQ-812, REQ-286
    sink_header: str,
    table_name: str,
    table_meta,
    source_id: str,
    source_type: str,
    all_watch_tables: list[str],
    query: DocumentNode,
    ctx,
    rls,
    state,
    variables: dict | None,
    role,
    role_id: str,
    owner: "Owner",
    reads: "ReadsAs",
) -> JSONResponse:
    """Start a background task that publishes subscription results to Kafka.

    Returns ``202 Accepted`` immediately. REQ-812: the sink runs until its owner no longer holds the
    role it was started under (or shutdown), and is refused when that role lacks the write right
    (REQ-868: a sink writes into a topic of the operator's cluster) or its owner already holds the
    operator's cap of running sinks.
    """
    try:
        broker, topic = _parse_sink_uri(sink_header)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": client_text(str(exc))})

    from provisa.api.errors import ApiError
    from provisa.core import settings_registry
    from provisa.core.platform_state import sinks as running
    from provisa.security.rights import Capability, has_capability
    from provisa.subscriptions.owner import bounded_by_owner, ensure_held

    # REQ-812, REQ-868: refused by name before a place is taken or anything is produced.
    if not has_capability(role, Capability.WRITE):
        raise ApiError(
            403,
            "subscribe.sink_needs_write",
            f"Role {role_id!r} lacks the write right a Kafka sink needs",
            role=role_id,
        )

    sink_db = state.platform_state_db
    try:
        sink_id = await running.claim(
            sink_db,
            user_id=owner.user_id,
            org_id=owner.org_id,
            roles=owner.roles,
            topic=topic,
            table_name=table_name,
            cap=settings_registry.value(running.CAP_SETTING),
        )
    except running.SinkCapReached as refused:
        raise ApiError(429, refused.code, str(refused), **refused.params) from refused

    async def _owner_check() -> None:
        await ensure_held(state, owner, reads)
        await running.beat(sink_db, sink_id)

    async def _run_query() -> dict:
        with reads.scope():
            return await _answer(query, ctx, state, variables, role, role_id)

    async def _sink_loop() -> None:
        from provisa.subscriptions.owner import OwnerRightEnded

        try:
            await _publish()
        except OwnerRightEnded as ended:
            log.info("Kafka sink stopped: %s → %s: %s", table_name, topic, ended)
        finally:
            await running.release(sink_db, sink_id)

    async def _publish() -> None:
        from provisa.kafka.sink import KafkaProducer

        producer = KafkaProducer(bootstrap_servers=broker)
        log.info("Kafka sink started: %s → %s", table_name, topic)

        use_polling_fallback = (
            source_type == "postgresql"
            and table_name not in (state.pg_notify_tables or set())
            and table_name in (state.table_watermarks or {})
        )
        use_engine_polling = (
            not use_polling_fallback
            and source_type != "postgresql"
            and table_name in (state.table_watermarks or {})
        )

        try:
            if use_polling_fallback:
                from provisa.subscriptions.polling_provider import (
                    DatabaseRowSource,
                    PollingNotificationProvider,
                )

                provider = PollingNotificationProvider(
                    row_source=DatabaseRowSource(state.tenant_db),
                    watermark_column=state.table_watermarks[table_name],
                )
            elif use_engine_polling:
                # Engine-provided change-polling; a native engine without a catalog-polling
                # transport returns None (subscription inactive for this table).
                provider = state.federation_engine.polling_provider(
                    table_meta.catalog_name or "hive",
                    table_meta.schema_name or "default",
                    table_meta.table_name,
                    state.table_watermarks[table_name],
                )
                if provider is None:
                    return
            else:
                from provisa.subscriptions.registry import get_provider

                provider_config: dict = {}
                if source_type == "postgresql" and state.tenant_db:
                    provider_config["pool"] = state.tenant_db
                elif source_type == "mongodb":
                    source_pool = state.source_pools.of(sources_of(state)).get(source_id)
                    provider_config["database"] = source_pool
                provider = get_provider(source_type, provider_config)
        except Exception as exc:
            log.warning("Kafka sink: provider unavailable: %s", exc)
            return

        try:
            use_many = (
                not use_polling_fallback
                and not use_engine_polling
                and source_type == "postgresql"
                and len(all_watch_tables) > 1
                and hasattr(provider, "watch_many")
            )
            watcher = (
                cast("PgNotificationProvider", provider).watch_many(all_watch_tables)
                if use_many
                else provider.watch(table_name)
            )
            async for _ in bounded_by_owner(
                watcher, _owner_check, running.HEARTBEAT.total_seconds()
            ):
                try:
                    data = await _run_query()
                    rows = data.get("data", data) if isinstance(data, dict) else data
                    payload = rows if isinstance(rows, list) else [rows]
                    await producer.publish_rows(topic, payload, columns=[])
                    log.debug("Kafka sink: published to %s", topic)
                except Exception as exc:
                    log.warning("Kafka sink publish failed: %s", exc)
        finally:
            try:
                await provider.close()
            except Exception:
                pass
            producer.close()
            log.info("Kafka sink stopped: %s → %s", table_name, topic)

    from provisa.core.connection_loop import spawn_long_lived

    # REQ-1882: the sink outlives this request (the response is a 202) and runs until its source
    # disconnects, so it gets its own long-lived thread and loop — never the process loop, and
    # never a pooled worker it would pin indefinitely. Its provider/producer are built inside it.
    spawn_long_lived(_sink_loop(), name=f"kafka-sink:{table_name}")
    return JSONResponse(
        status_code=202,
        content={
            "status": "streaming",
            "sink": sink_header,
            "table": table_name,
        },
    )
