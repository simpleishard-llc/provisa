# Copyright (c) 2026 Kenneth Stott
# Canary: 9f27e468-893c-47c0-a67c-c2cbff9e0894
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""gRPC server that serves queries over generated proto service.

Each RPC: extract role from metadata -> look up context -> build SQL -> execute -> stream rows.

REQ-1882 (amended 2026-09-29): the synchronous ``grpc.server`` serves each RPC on its own thread
from its pool, and the whole RPC runs on that thread — the handler coroutines below run on the
RPC's own :class:`provisa.core.connection_loop.ConnectionLoop` via
:func:`provisa.grpc.rpc_scope.rpc_scope`, never on the process loop. Two RPCs govern and execute in
parallel.
"""

# Requirements: REQ-045, REQ-051, REQ-143, REQ-145, REQ-266, REQ-1882, REQ-1965

from __future__ import annotations

from provisa.api.role_surface import role_surface

import asyncio
import functools
import importlib.util
import json
import logging
import sys
from decimal import Decimal
from typing import Any

from provisa.federation.execution_auth import plan_authorization

import concurrent.futures

from starlette.exceptions import HTTPException
import grpc
from google.protobuf.message import DecodeError

from provisa.compiler.directives import cache_hint_from_grpc_metadata
from provisa.core import request_deadline
from provisa.core.request_context import reset_serving
from provisa.grpc.auth import org_bound_for_rpc
from provisa.grpc.descriptor import SERVICE_NAME, bound_descriptor, role_descriptor
from provisa.core.read_refusal import ReadRefused
from provisa.executor.result import is_arrow

log = logging.getLogger(__name__)

# REQ-1899: rows per {Type}Batch message for the Query{Type}Batch RPC. Sized to stay comfortably
# under gRPC's default 4MB max message size across arbitrary table widths without needing a
# matching client/server max-message-length bump: live-measured payload for a 17-column table
# averaged ~353 bytes/row (_payload_bytes' json.dumps estimate, run_benchmark.py) — protobuf is
# typically denser than JSON (varint encoding, no repeated field names), so this is a conservative
# upper bound. 5,000 rows/batch is ~1.8MB at that estimate, well under 4MB even for a wider table.
_GRPC_BATCH_ROWS = 5_000


# REQ-1899: server-wide default for grpc.max_{send,receive}_message_length — configurable via
# GRPC_MAX_MESSAGE_BYTES env var / server_cfg["grpc_max_message_bytes"] (start_grpc_server), NOT
# hardcoded, since this is a channel-wide setting (gRPC has no per-RPC-call equivalent) and
# different deployments may want a tighter or looser ceiling without a code change. 32MB comfortably
# covers a batch_rows=65,536 caller (matching _STREAM_BATCH_ROWS' granularity) even for a wider
# table than order_items' measured ~353 bytes/row.
def _max_message_bytes() -> int:
    """REQ-1913: an operator setting; its default is declared in provisa/core/settings_catalog.py."""
    from provisa.core import settings_registry

    return settings_registry.value("grpc.max_message_bytes")


def _allow_unsecured_reflection() -> bool:
    """REQ-1904: the explicit opt-in to reflection on a deployment with no auth (REQ-1913: an
    operator setting)."""
    from provisa.core import settings_registry

    return settings_registry.value("grpc.allow_unsecured_reflection")


def _max_concurrent_rpcs() -> int:
    """REQ-1904: the server-wide ceiling on in-flight RPCs, per worker process (REQ-1913: an
    operator setting)."""
    from provisa.core import settings_registry

    return settings_registry.value("concurrency.grpc_max_concurrent_rpcs")


@functools.lru_cache(maxsize=64)
def _encoder_service(file):
    """The Rust encoder's reading of a compiled service (REQ-2194): ``file``, a message's
    FileDescriptor, with every file it imports, as the FileDescriptorSet it was compiled from.
    Read once per compiled service; a rebuilt service is a new file."""
    from google.protobuf import descriptor_pb2

    from provisa._encoders import grpc as grpc_encoder

    files = descriptor_pb2.FileDescriptorSet()
    seen: set[str] = set()

    def add(f) -> None:
        if f.name in seen:
            return
        seen.add(f.name)
        for dependency in f.dependencies:
            add(dependency)
        f.CopyToProto(files.file.add())

    add(file)
    return grpc_encoder.Service(files.SerializeToString())


def _proto_number(value: object, field) -> object:  # object-ok: an aggregate's value
    """An aggregate's DECIMAL as its proto ``field`` holds it: the string of its exact digits in
    a string field (a sized numeric's min and max, REQ-1961), else the proto number -- an int
    when it is whole and written without a point, else a float. Any other value as it is."""
    if isinstance(value, Decimal):
        if field.type == field.TYPE_STRING:
            return str(value)
        f = float(value)
        return int(f) if f == int(f) and "." not in str(value) else f
    return value


def _row_encoder(msg_cls, out_cols: list[str], restrictions=None, batch_cls=None, batch_rows=0):
    """The encoder of one RPC's result (REQ-2194, REQ-1965, REQ-2195): the result in the form it
    has, the engine's Arrow batches or a row result's rows, in; the serialized ``msg_cls``
    messages out (``batch_cls`` messages of ``batch_rows`` rows for Query{Type}Batch), each column
    written to the field ``out_cols`` names and, under a read mask, restricted to its selection
    (``restrictions``, one per column). provisa._encoders.grpc reads the batches, or each row's
    cells as they are, and writes the wire; a row result is never built into Arrow first."""
    from provisa._encoders import grpc as grpc_encoder

    descriptor = msg_cls.DESCRIPTOR
    return grpc_encoder.Encoder(
        _encoder_service(descriptor.file),
        descriptor.full_name,
        list(out_cols),
        restrictions,
        None if batch_cls is None else batch_cls.DESCRIPTOR.full_name,
        batch_rows,
    )


def _encoded(encoder, result):
    """``(rows, messages)`` for each batch of ``result`` in the form it has (REQ-2195): an Arrow
    result's record batches, any other result's row batches; its row count and the messages it
    completes; last ``(0, ...)``, Query{Type}Batch's partly filled final message."""
    if is_arrow(result):
        for batch in result.arrow_batches():
            yield batch.num_rows, encoder.encode(batch)
    else:
        types = _column_types(result)
        for rows in result.batches():
            yield len(rows), encoder.encode_rows(rows, types)
    yield 0, encoder.finish()


def _column_types(result) -> list[str | None] | None:
    """The engine's type name of each of a row result's columns, as the encoder reads them."""
    if not result.column_types:
        return None
    return [None if t is None else str(t) for t in result.column_types]


def _nodes_field(row_cls, node_cls, nodes: list) -> bytes:
    """A group's ``nodes`` (REQ-1405) as its ``{Type}GroupByRow`` message's repeated ``nodes``
    field, each node a ``{Type}`` message the encoder writes from the node's object: its keys
    that are fields, a relation (``sql_selection.rel_read``) a nested message from an object
    (many-to-one) or one per object of a list (one-to-many), every other value as a column's
    value is written. The nodes come as the JSON a group's nodes column holds."""
    from provisa._encoders import grpc as grpc_encoder

    field = row_cls.DESCRIPTOR.fields_by_name["nodes"]
    return grpc_encoder.encode_nodes(
        _encoder_service(node_cls.DESCRIPTOR.file),
        node_cls.DESCRIPTOR.full_name,
        field.number,
        json.dumps(nodes, ensure_ascii=False, default=str),
    )


def _status_for_exception(exc: BaseException) -> grpc.StatusCode:
    """Map a mid-stream execution failure to a gRPC status code (REQ-1904).

    These catch sites used to bare-``raise`` after finalizing the audit row, which surfaces as an
    opaque ``UNKNOWN`` on the wire — the same information the validation paths elsewhere in this
    file convey via ``context.abort(StatusCode.X, ...)``. Only exception TYPES that unambiguously
    indicate a more specific condition than "the server failed" get a non-INTERNAL code; everything
    else is INTERNAL, matching this repo's fail-closed convention (never guess a more lenient code
    than the evidence supports)."""
    if isinstance(exc, TimeoutError):
        return grpc.StatusCode.DEADLINE_EXCEEDED
    if isinstance(exc, PermissionError):
        return grpc.StatusCode.PERMISSION_DENIED
    if isinstance(exc, (ConnectionError, OSError)):
        return grpc.StatusCode.UNAVAILABLE
    if isinstance(exc, ReadRefused):
        # The deployment cannot answer this read now (core/read_refusal.py); the message names
        # the table and the reason.
        return grpc.StatusCode.UNAVAILABLE
    if isinstance(exc, ValueError):
        return grpc.StatusCode.INVALID_ARGUMENT
    return grpc.StatusCode.INTERNAL


def _audit_status(exc: BaseException) -> int:
    """The status a failed stream's audit row records: a stream ended at its tier ceiling is the
    tier's refusal (402, REQ-1044), a refusal a refusal (403, REQ-1386); any other failure is the
    server's (500)."""
    from provisa.audit.pipeline import failed_status

    return failed_status(exc)


async def _record_closed(plan: Any, rows: int, state: Any) -> None:
    """The audit row of a stream its client closed: served, with the ``rows`` read for it so far, as
    the other surfaces record one (``pgwire._pipeline._AuditedDrain``)."""
    from provisa.pgwire._pipeline import finalize_audit

    plan.row_count = rows
    await finalize_audit(plan, 200, state)


async def _engine_rows(plan: Any, state: Any) -> tuple[Any, Any]:
    """What an ENGINE plan's stream needs before its first row: what it reads landed, its permits
    held and the statement sent. The stream, and the response cache's capture of it (None: the
    result is not cached)."""
    assert plan.physical_sql is not None
    # REQ-1661/REQ-1865: this streaming terminal never reaches _execute_plan (see the audit
    # comment there), so its own residency calls are the ONLY place a MATERIALIZED /
    # row_materialize source this plan reads gets landed before the engine executes —
    # mirrors the identical ENGINE-route bypass fixes in pgwire/server.py,
    # api/flight/server.py, api/rest/cypher_router.py. (Confirmed live 2026-09-27: without
    # ensure_rows_resident/pushdown_row_materialize, a row_materialize table reached only
    # via JOIN — no literal predicate — read its own still-empty replica through here too,
    # same class of bug cypher_cross_engine hit over the HTTP-cypher transport.)
    from provisa.federation.query_residency import (
        ensure_rows_resident,
        make_resident,
        pushdown_row_materialize,
    )

    await ensure_rows_resident(state, plan.pk_bounds, reader_role=plan.role_id)
    await pushdown_row_materialize(
        state,
        plan.physical_tree,
        plan.exec_params,
        reader_role=plan.role_id,
    )
    await make_resident(state, plan)
    # REQ-1897: this streaming terminal bypasses _execute_plan_in_org entirely. A HIT was
    # served above from the plan itself; a plan that reaches here is a MISS (or did not
    # opt in), so the engine runs and an opted-in result is written through.
    from provisa.federation.live_concurrency import acquire_plan_permits
    from provisa.pgwire._pipeline import (
        engine_statement,
        response_cache_tee,
    )

    # REQ-1909: held from execution until the stream drains, fails or closes.
    permits = acquire_plan_permits(state, plan)
    try:
        stream = state.federation_engine.execute_engine_sync(
            engine_statement(plan, state.federation_engine),
            session_hints=plan.session_hints,
            authorization=plan_authorization(plan),
        )
    except BaseException:
        permits.release()
        raise
    # REQ-1897: write-through to the raw-SQL response cache — batches still stream as
    # they arrive; this RPC is already on its loop, so the entry is committed below,
    # after a complete drain. None when the result is not cacheable.
    tee = response_cache_tee(plan, state, run=None)
    if tee is not None:
        stream = tee.rows(stream)
    stream = permits.wrap_stream(stream)
    return stream, tee


def _load_module(path: str, name: str):
    """Dynamically load a Python module from a file path.

    Returns a cached module if the name is already in sys.modules to avoid
    re-executing the module body (which causes protobuf descriptor pool errors
    when the same .proto file is registered more than once).
    """
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        del sys.modules[name]
        raise
    return mod


_COMMAND_STATUS = {
    400: grpc.StatusCode.INVALID_ARGUMENT,
    403: grpc.StatusCode.PERMISSION_DENIED,
    404: grpc.StatusCode.NOT_FOUND,
    503: grpc.StatusCode.UNAVAILABLE,
}


def _command_status(exc: HTTPException) -> grpc.StatusCode:
    """The shared command executor's answer (an HTTP status) as the gRPC status a client reads.
    A status with no gRPC counterpart is the server's own failure."""
    return _COMMAND_STATUS.get(exc.status_code, grpc.StatusCode.INTERNAL)


def _rpc_role(metadata: dict) -> str | None:
    """The role this RPC runs as (REQ-273).

    On a secured deployment the auth interceptor has already validated the caller's credential and
    derived the role from that identity; it is published on the task and is the only value a handler
    may use, so ``x-provisa-role`` here is the client's request and has no authority. On an
    unsecured deployment there is no identity to derive from and the metadata role stands; once
    the RPC's org is bound, a set it names acts as its meta-role (:meth:`ProvisaServicer._acting`).
    """
    from provisa.grpc.auth import authorized_role

    authorized = authorized_role()
    if authorized is not None:
        return authorized
    raw = metadata.get("x-provisa-role")
    return raw.decode() if isinstance(raw, bytes) else raw


class _RpcContext:
    """The handler coroutines' view of the synchronous ``grpc.ServicerContext``.

    The bodies below ``await context.abort(...)``; the synchronous server's ``abort`` raises at
    once, ending the RPC with that status. Everything else is the context itself."""

    def __init__(self, context: grpc.ServicerContext) -> None:
        self._context = context

    async def abort(self, code: grpc.StatusCode, details: str) -> None:
        self._context.abort(code, details)

    def __getattr__(self, name: str):
        return getattr(self._context, name)


async def _unary_within_deadline(call):
    """One unary RPC as a request (REQ-1905): under gRPC's own request deadline, and answered
    with the timeout once that deadline has passed, whatever the call had produced."""
    with request_deadline.request("grpc") as deadline:
        result = await call
        deadline.check()
        return result


def _unary(body):
    """A unary handler: ``body(request, context)`` runs to completion on the RPC's own loop."""
    from provisa.grpc.rpc_scope import rpc_scope

    def handler(request, context):
        shield = request_deadline.shielded()
        try:
            with rpc_scope() as rpc:
                try:
                    return rpc.run(_unary_within_deadline(body(request, _RpcContext(context))))
                except request_deadline.RequestTimedOut as exc:
                    context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, str(exc))
        finally:
            with shield.lock:  # the RPC is over: nothing of its deadline follows this thread
                shield.settle()
                shield.quiesce()

    return handler


def _streaming(body):
    """A response-streaming handler: the async generator ``body(request, context)`` is advanced
    one message at a time on the RPC's own loop, on the RPC's thread.

    REQ-1905: the RPC has one request deadline, gRPC's own, held for the whole stream — every
    step of the generator runs under it (its statements are cancellable, its batches checked),
    and no message is handed to the client once it has passed: the stream ends
    DEADLINE_EXCEEDED, naming the transport and the setting."""
    from provisa.grpc.rpc_scope import rpc_scope

    def handler(request, context):
        shield = request_deadline.shielded()
        with rpc_scope() as rpc:
            deadline = request_deadline.open_request("grpc")
            try:
                with rpc.entered(request_deadline.bound(deadline)):
                    for message in rpc.iterate(body(request, _RpcContext(context))):
                        deadline.check()
                        yield message
            except Exception as exc:
                request_deadline.let_go(exc)  # what the interrupted frames held is released now
                if not deadline.fired or deadline.ended_early:
                    raise
                # Whatever the stream failed with, its deadline has passed: that is the answer.
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, str(deadline.expired_error()))
            finally:
                with shield.lock:  # the RPC is over: nothing of its deadline follows this thread
                    shield.settle()
                    shield.quiesce()
                deadline.stop()

    return handler


# How many method names' handlers a servicer keeps (ProvisaServicer.rpc_handler).
_HANDLERS_KEPT = 4096
# Server reflection under both of its published packages (grpc/grpc doc/server-reflection.md):
# grpc.reflection.v1 and its predecessor v1alpha, whose messages are the same on the wire, so one
# handler answers both. grpcio-reflection ships only v1alpha's generated messages.
_REFLECTION_SERVICES = (
    "grpc.reflection.v1.ServerReflection",
    "grpc.reflection.v1alpha.ServerReflection",
)
_REFLECTION_METHOD = "ServerReflectionInfo"


class _OrgBoundService(grpc.GenericRpcHandler):
    """The Provisa service and its reflection, served to each caller from the service of the
    organisation the call is bound to."""

    def __init__(self, servicer: "ProvisaServicer", state) -> None:
        self._servicer = servicer
        self._state = state

    def service(self, handler_call_details):
        service, _, method = (handler_call_details.method or "").lstrip("/").partition("/")
        if service == SERVICE_NAME:
            return self._servicer.rpc_handler(method)
        if (
            service in _REFLECTION_SERVICES
            and method == _REFLECTION_METHOD
            and _reflection_served(self._state)
        ):
            return self._servicer.reflection_handler()
        return None


def _reflection_served(state) -> bool:
    """REQ-1904: reflection is served on a deployment that authenticates its callers, or on an
    unsecured one that opted in. Read at each call, as the auth interceptor reads it: a
    deployment secured after the server started (first-run setup, REQ-1264) is served it."""
    from provisa.grpc.auth import auth_active

    return auth_active(state) or _allow_unsecured_reflection()


class ProvisaServicer:  # REQ-045, REQ-143
    """Dynamic gRPC servicer that handles query RPCs."""

    def __init__(self, state, messages=None):
        self._state = state
        # One compiled service for every RPC — a servicer of a single known service. None:
        # the service of the organisation each RPC is bound to (grpc/descriptor.py).
        self._messages = messages

    @property
    def _pb2(self):
        """The compiled service this RPC's messages belong to: the bound organisation's own."""
        if self._messages is not None:
            return self._messages
        found = bound_descriptor(self._state)
        if found is None:
            raise RuntimeError("the bound organisation has no gRPC service")
        return found

    async def _bind_org(self, metadata: dict):
        """Resolve+build the RPC's org and bind it (REQ-1266).

        On a secured deployment the interceptor bound it already, from the validated principal
        (``grpc.auth``, REQ-1337). An unsecured deployment has no principal to resolve, so the
        metadata org stands; under multitenancy it is REQUIRED — a missing org raises ``ValueError``
        (the caller aborts) rather than silently binding the default. A single-org deployment binds
        its one org. Returns the reset token, or None when there is nothing for the handler to
        reset. Each RPC runs in its own context (``provisa.grpc.rpc_scope``), so a plain set/reset
        isolates the binding."""
        from provisa.core.environments import PROD
        from provisa.core.request_context import set_serving

        if org_bound_for_rpc.get():
            # Bound before the handler ran, or where the RPC was received, before its request
            # could be decoded (_received): that binding stands for the whole RPC.
            return None
        # REQ-1503, REQ-1596: an unsecured RPC has no principal, so no credential names an
        # environment and no membership pins one: it is served prod, as unsecured HTTP is.
        if not getattr(self._state, "multitenancy", False):
            return set_serving(self._state.org_id, PROD)
        raw = metadata.get("x-provisa-org")
        org_id = raw.decode() if isinstance(raw, bytes) else raw
        if not org_id:
            raise ValueError("Missing x-provisa-org metadata")
        from provisa.api.app import ensure_serving_runtime

        await ensure_serving_runtime(org_id, PROD)
        return set_serving(org_id, PROD)

    async def _acting(self, role_id: str, context) -> str:
        """The role an RPC acts as, once its org is bound (REQ-1952). Secured, the interceptor
        resolved it from the identity. Unsecured, ``x-provisa-role`` naming a set of roles, or a
        declared derived role, acts as its meta-role, built in the bound org -- resolved as the
        HTTP middleware resolves the header (``unsecured_principal``), and its session variables
        bound."""
        from provisa.grpc.auth import authorized_role

        if authorized_role() is not None:
            return role_id
        from provisa.auth.derived_roles import unsecured_principal
        from provisa.core.request_context import set_session_vars

        try:
            role, session_vars = unsecured_principal(self._state, role_id)
        except PermissionError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
            raise  # abort ends the RPC by raising; never proceed as an unresolved role
        # What a row filter reads for this call, as HTTP binds it (a named derived role's
        # attribute); bound in the RPC's own context, as a secured RPC's principal is.
        set_session_vars(session_vars)
        return role

    async def _received(self, method: str, raw: bytes, context):
        """Bind the organisation of an RPC that arrived as bytes and decode its request with THAT
        organisation's service: ``(request, reset)``. The organisation is known only from the
        call (its principal, or its metadata), so nothing is decoded before it is bound; a
        method the organisation's service does not have is unimplemented for this caller,
        whatever another organisation's has. Refused as the handlers refuse: no role, then no
        organisation."""
        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            raise RuntimeError("abort ends the RPC by raising")
        try:
            org_token = await self._bind_org(metadata)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            raise
        bound = org_bound_for_rpc.set(True)

        def reset() -> None:
            org_bound_for_rpc.reset(bound)
            if org_token is not None:
                reset_serving(org_token)

        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            service = self._pb2
            described = service.method(method)
            if described is None or not self._offered(role_id, method):
                await context.abort(grpc.StatusCode.UNIMPLEMENTED, "Method not found!")
            try:
                request = service.request_class(described).FromString(raw)
            except DecodeError:  # answered as grpc answers a request it cannot decode
                await context.abort(grpc.StatusCode.INTERNAL, "Exception deserializing request!")
                raise
        except BaseException:
            reset()
            raise
        return request, reset

    def _offered(self, role_id: str | None, method: str) -> bool:
        """Whether ``method`` is one the service of ``role_id`` has: the service its role is
        described (reflection) and downloads. A method only another role's service has is not
        this caller's to call — it is unimplemented for it, exactly as it is undiscoverable.
        This reads the role's own proto; what a call may read is decided, as ever, by the
        handler from the role's context. A role with no service of its own is answered by the
        handler (it has no schema)."""
        if role_id is None:
            return True
        own = role_descriptor(self._state, role_id)
        return own is None or own.method(method) is not None

    def _unary_rpc(self, method: str, body):
        """The unary handler of ``method``: request bytes in, the bound organisation's message
        out as bytes."""

        async def received(raw, context):
            if not isinstance(raw, bytes):
                # Already a message — the path UNIT TESTS use: a servicer built over one
                # compiled module and called with its messages. The server passes bytes. To be
                # removed with those tests' rewrite to bytes.
                return await body(raw, context)
            request, reset = await self._received(method, raw, context)
            try:
                response = await body(request, context)
                return None if response is None else response.SerializeToString()
            finally:
                reset()

        return _unary(received)

    def _streaming_rpc(self, method: str, body):
        """The response-streaming handler of ``method``, as :meth:`_unary_rpc`."""

        async def received(raw, context):
            if not isinstance(raw, bytes):
                async for message in body(raw, context):
                    yield message
                return
            request, reset = await self._received(method, raw, context)
            try:
                async for message in body(request, context):
                    # a query's rows arrive serialized by the encoder (REQ-2194)
                    yield message if isinstance(message, bytes) else message.SerializeToString()
            finally:
                reset()

        return _streaming(received)

    @functools.lru_cache(maxsize=_HANDLERS_KEPT)  # noqa: B019 -- one servicer, for the server's life
    def rpc_handler(self, method: str) -> grpc.RpcMethodHandler | None:
        """What serves ``method`` of the Provisa service, taking and giving bytes; None for a
        name no organisation's service could have. Whether a method streams is its name's rule
        (:meth:`__getattr__`), since the organisation is not known until the call is read.

        Built once per method name and kept, as a generated registration builds each handler
        once: a handler holds nothing of a call or of an organisation. The names are a caller's
        to send, so only the most recently used are kept."""
        try:
            behaviour = getattr(self, method)
        except AttributeError:
            return None
        if method.startswith("Query") and not method.endswith("Aggregate"):
            return grpc.unary_stream_rpc_method_handler(behaviour)
        return grpc.unary_unary_rpc_method_handler(behaviour)

    def reflection_handler(self) -> grpc.RpcMethodHandler:
        """Server reflection, answered from the service of the ROLE the call runs as, in the
        organisation it is bound to: a caller is described what its role is served — the proto
        its role downloads, the tables and columns its GraphQL schema has — and nothing of
        another role's or another organisation's."""
        from grpc_reflection.v1alpha import reflection, reflection_pb2

        from provisa.core.request_context import reset_serving
        from provisa.grpc.rpc_scope import rpc_scope

        async def described(context):
            metadata = dict(context.invocation_metadata())
            role_id = _rpc_role(metadata)
            if not role_id:
                await context.abort(
                    grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata"
                )
                raise RuntimeError("abort ends the RPC by raising")
            try:
                token = await self._bind_org(metadata)
            except ValueError as exc:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
                raise
            try:
                role_id = await self._acting(role_id, context)  # REQ-1952
                found = role_descriptor(self._state, role_id)
            finally:
                if token is not None:
                    reset_serving(token)
            if found is None:
                await context.abort(
                    grpc.StatusCode.NOT_FOUND, f"role {role_id!r} has no gRPC service"
                )
                raise RuntimeError("abort ends the RPC by raising")
            return found

        def handler(requests, context):
            with rpc_scope() as rpc:
                service = rpc.run(described(_RpcContext(context)))
            yield from reflection.ReflectionServicer(
                (SERVICE_NAME, *_REFLECTION_SERVICES), pool=service.pool
            ).ServerReflectionInfo(requests, context)

        return grpc.stream_stream_rpc_method_handler(
            handler,
            request_deserializer=reflection_pb2.ServerReflectionRequest.FromString,
            response_serializer=reflection_pb2.ServerReflectionResponse.SerializeToString,
        )

    def __getattr__(self, name: str):
        """Dynamically resolve RPC handler methods like QueryOrders, InsertOrders.

        Each returned handler is synchronous (the server calls it on the RPC's pool thread) and runs
        its coroutine body on the RPC's own loop (REQ-1882)."""
        # REQ-1359: Query{Type}Aggregate / Query{Type}GroupBy must resolve BEFORE the generic
        # Query{Type} branch below — both prefixes also start with "Query".
        if name.startswith("Query") and name.endswith("Aggregate"):
            type_name = name[len("Query") : -len("Aggregate")]
            return self._unary_rpc(
                name,
                lambda request, context: self._handle_query_aggregate(request, context, type_name),
            )
        if name.startswith("Query") and name.endswith("GroupBy"):
            type_name = name[len("Query") : -len("GroupBy")]
            return self._streaming_rpc(
                name,
                lambda request, context: self._handle_query_group_by(request, context, type_name),
            )
        # REQ-1899: Query{Type}Batch must resolve before the generic Query{Type} branch below —
        # both prefixes also start with "Query" (same ordering concern as Aggregate/GroupBy above).
        if name.startswith("Query") and name.endswith("Batch"):
            type_name = name[len("Query") : -len("Batch")]
            return self._streaming_rpc(
                name, lambda request, context: self._handle_query_batch(request, context, type_name)
            )
        if name.startswith("Query"):
            type_name = name[len("Query") :]
            return self._streaming_rpc(
                name, lambda request, context: self._handle_query(request, context, type_name)
            )
        if name.startswith("Insert"):
            type_name = name[len("Insert") :]
            return self._unary_rpc(
                name, lambda request, context: self._handle_insert(request, context, type_name)
            )
        if name == "Resolve":  # REQ-1365 -- proto_gen.RESOLVE_RPC
            return self._unary_rpc(
                name, lambda request, context: self._handle_resolve(request, context)
            )
        if name == "CallCommand":  # REQ-1156
            return self._unary_rpc(
                name, lambda request, context: self._handle_call_command(request, context)
            )
        if name.startswith("Call"):  # REQ-1156 — per-command typed RPC Call{Cmd}
            rpc = name[len("Call") :]
            cmd_name = self._resolve_command_rpc(rpc)
            return self._unary_rpc(
                name,
                lambda request, context: self._handle_typed_command(
                    request, context, cmd_name, rpc
                ),
            )
        raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")

    def _meter_msg(self, msg):
        """Meter one outbound proto message as egress and return it (REQ-1452).

        ``ByteSize()`` (a message the encoder wrote: its length) is the serialized payload, not
        the HTTP/2 frame: an approximation missing framing. Must be called inside the handler's
        org binding.
        """
        if msg is None:
            return msg
        from provisa.audit.context import current_answer
        from provisa.core.request_context import current_org
        from provisa.core.egress import report

        n_bytes = len(msg) if isinstance(msg, bytes) else msg.ByteSize()
        report(current_org.get(), n_bytes)
        answer = current_answer()
        if answer is not None:
            answer.sent(n_bytes)
        return msg

    def _emit_trailing_metadata(
        self, context, warnings=(), redirect: dict | None = None
    ) -> list[tuple[str, str]]:
        """Attach the RPC's out-of-band notices to its trailing metadata, in ONE call (a second
        ``set_trailing_metadata`` replaces the first): the REQ-1137 license nag, once per peer,
        what the statement's answer says about itself (REQ-1350) as ``x-provisa-warnings``, and a
        delivered result's handle (REQ-1194) as ``x-provisa-redirect`` -- ASCII-escaped JSON (gRPC
        metadata values are ASCII). The response stream is untouched."""
        from provisa.core.statement_warnings import header_value

        metadata: list[tuple[str, str]] = []
        try:
            from provisa.licensing import emit as _lic_emit

            text = _lic_emit.nag_for_connection(f"grpc:{context.peer()}")
            if text:
                metadata.append(("x-provisa-license-notice", text.replace("\n", " ")))
        except Exception:
            log.debug("gRPC license nag emission skipped", exc_info=True)
        if warnings:
            metadata.append(("x-provisa-warnings", header_value(list(warnings))))
        if redirect is not None:
            metadata.append(("x-provisa-redirect", json.dumps(redirect, default=str)))
        if metadata:
            context.set_trailing_metadata(tuple(metadata))
        return metadata

    @staticmethod
    def _say_late_warnings(context, said: list, plan) -> None:
        """REQ-1949: a stream's trailing metadata is set before its rows are sent; what the rows
        showed -- the answer was cut at a row limit -- is known when they end. The metadata is
        set once more, as it was (a second set replaces the first), with the plan's warnings
        as they now stand."""
        from provisa.core.statement_warnings import header_value

        was = [value for name, value in said if name == "x-provisa-warnings"]
        now = header_value(list(plan.warnings)) if plan.warnings else None
        if now is None or was == [now]:
            return
        kept = [(name, value) for name, value in said if name != "x-provisa-warnings"]
        context.set_trailing_metadata((*kept, ("x-provisa-warnings", now)))

    @staticmethod
    def _asked_delivery(metadata: dict, role_id: str):  # REQ-1194, REQ-137
        """The delivery the call's metadata asks for -- ``x-provisa-redirect: true``,
        ``x-provisa-redirect-format`` and ``x-provisa-redirect-threshold`` as on HTTP -- or None.
        ``ValueError`` names a format or threshold that cannot be read."""
        from provisa.executor.redirect import (
            delivery_from_request,
            parse_redirect_format,
            redirect_forced,
        )

        named = metadata.get("x-provisa-redirect-format")
        threshold = metadata.get("x-provisa-redirect-threshold")
        fmt = parse_redirect_format(named) if named else None
        rows = int(threshold) if threshold is not None else None
        asked = str(metadata.get("x-provisa-redirect", "")).lower() == "true"
        return delivery_from_request(
            force_redirect=redirect_forced(asked, fmt, rows),
            redirect_format=fmt,
            threshold=rows,
            role=role_id,
        )

    async def _delivery_or_abort(self, context, role_id: str):
        """:meth:`_asked_delivery` for this call, aborting it (``(False, None)``)
        INVALID_ARGUMENT when the metadata cannot be read and PERMISSION_DENIED when its
        threshold is above the operator's (REQ-029)."""
        try:
            return True, self._asked_delivery(dict(context.invocation_metadata()), role_id)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid redirect: {exc}")
            return False, None
        except PermissionError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
            return False, None

    def _resolve_command_rpc(self, cmd_pascal: str) -> str | None:
        """Reverse the Call{Cmd} RPC name to the registered command name (REQ-1156).

        proto_gen names each per-command RPC ``Call`` + command_rpc_name(name); match that same
        authority back so ``CallActiveUsers`` resolves to ``active_users``. None if no command matches
        (the handler then aborts NOT_FOUND)."""
        from provisa.core.command_bindings import binding_name
        from provisa.grpc.proto_gen import command_rpc_name

        # REQ-2168: an RPC is named for the command's GraphQL command binding.
        for fn in [
            *getattr(self._state, "tracked_functions", {}).values(),
            *getattr(self._state, "tracked_webhooks", {}).values(),
        ]:
            called = binding_name(fn, "graphql")
            if called is not None and command_rpc_name(called) == cmd_pascal:
                return fn["name"]
        return None

    async def _handle_typed_command(self, request, context, cmd_name: str | None, rpc: str):
        """Invoke a per-command RPC's command via the one governed executor (REQ-1156).

        Reads declared arguments off the typed request message, routes through
        invoke_tracked_function (the command admission and governance are there), and returns the command's
        rows as CommandResponse JSON (query) or an affected-row MutationResponse (mutation)."""
        import json

        from provisa.api.data.action_exec import invoke_tracked_function

        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)  # REQ-1266
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            state = self._state
            fn = (
                getattr(state, "tracked_functions", {}).get(cmd_name)
                or getattr(state, "tracked_webhooks", {}).get(cmd_name)
                if cmd_name
                else None
            )
            if fn is None or cmd_name is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, f"Unknown command: {rpc!r}")
                return
            # REQ-2168: an optional argument the call left out takes its default (the executor's).
            args = {
                a_name: getattr(request, a_name)
                for arg in (fn.get("arguments") or [])
                if (a_name := arg.get("name"))
                and ("default" not in arg or request.HasField(a_name))
            }
            try:
                rows = await invoke_tracked_function(cmd_name, args, state, role_id)
            except HTTPException as exc:
                if exc.status_code == 404:
                    # Named as the RPC was, the same answer as an RPC no command stands behind:
                    # nothing is told of a command the role may not use.
                    await context.abort(grpc.StatusCode.NOT_FOUND, f"Unknown command: {rpc!r}")
                    return
                await context.abort(_command_status(exc), str(exc.detail))
                return
            self._emit_trailing_metadata(context)  # REQ-1137
            if fn.get("kind") == "mutation":
                return self._meter_msg(self._pb2.MutationResponse(affected_rows=len(rows)))
            return self._meter_msg(
                self._pb2.CommandResponse(rows_json=json.dumps(rows, default=str))
            )
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_resolve(self, request, context):
        """Dereference a semantic address through the one resolve function (REQ-1365): the
        GraphQL ``resolve`` field's, answered as JSON."""
        import json

        from provisa.api.data.resolve import AddressError, AddressNotFound, resolve

        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)  # REQ-1266
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            from provisa.core.request_context import require_current_org

            try:
                result = await resolve(
                    self._state,
                    role_id,
                    request.uri,
                    org_id=require_current_org(),
                    # proto3 has no unset string: as_of or as_recorded not given reads "".
                    as_of=request.as_of or None,
                    as_recorded=request.as_recorded or None,
                )
            except AddressNotFound as exc:
                await context.abort(grpc.StatusCode.NOT_FOUND, str(exc))
                return
            except AddressError as exc:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
                return
            except PermissionError as exc:
                await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
                return
            return self._meter_msg(
                self._pb2.ResolveAddressResponse(result_json=json.dumps(result, default=str))
            )
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_call_command(self, request, context):
        """Invoke a registered command (tracked function) via the one governed executor (REQ-1156).

        Request: {name, args_json}; response: {rows_json}. The command admission and governance are inside
        invoke_tracked_function, identical to the GraphQL/SQL/Cypher surfaces."""
        import json

        from provisa.api.data.action_exec import (
            bind_named_args,
            command_named,
            invoke_tracked_function,
        )

        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)  # REQ-1266
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            state = self._state
            try:
                given = json.loads(request.args_json) if request.args_json else {}
            except json.JSONDecodeError as exc:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT, f"args_json not valid JSON: {exc}"
                )
                return
            if not isinstance(given, dict):
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT, "args_json is an object of named arguments"
                )
                return
            # Functions and webhooks alike, through the one executor: the command admitted, its
            # arguments bound in declared order (the order the call binds them), not JSON order.
            try:
                # REQ-2168: named by its GraphQL command binding, as the proto names it.
                name = command_named(state, role_id, "graphql", request.name)
                args = bind_named_args(name, given, state, role_id)
                rows = await invoke_tracked_function(name, args, state, role_id)
            except HTTPException as exc:
                await context.abort(_command_status(exc), str(exc.detail))
                return
            return self._meter_msg(
                self._pb2.CommandResponse(rows_json=json.dumps(rows, default=str))
            )
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_insert(self, request, context, type_name: str):
        """Stub handler for insert RPCs."""
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, f"Insert{type_name} not yet implemented")

    async def _handle_query(self, request, context, type_name: str):
        """Lower a proto query request to GraphQL text and compile it as every GraphQL-shaped
        surface does (``query_ir.grpc_table_to_graphql``), then run the compiled statement through
        the shared governance → routing → physical pipeline. gRPC composes no SQL of its own.

        REQ-1266: resolve+bind the RPC's org (x-provisa-org) before routing; the body runs bound so
        every state.X read resolves the org's runtime. The reset is in finally around the stream."""
        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            async for _m in self._handle_query_bound(request, context, type_name, role_id):
                yield self._meter_msg(_m)
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_query_batch(self, request, context, type_name: str):
        """REQ-1899: batched-rows counterpart to _handle_query — streams {Type}Batch messages
        (repeated {Type} rows) instead of one {Type} message per row. Reuses _handle_query_bound
        unchanged (same governance/routing/execution, same per-row messages) and only changes how
        those messages reach the wire. Additive: the existing per-row Query{Type} RPC and its
        handler are untouched, so no existing client (internal or external) is affected at all.

        Live-measured root cause this fixes (REQ-1898's amendment): a 2,000,000-row DIRECT scan
        via the per-row RPC took ~190s — statistically unchanged whether the row fetch itself was
        buffered or streamed — because each of 2,000,000 individual gRPC stream messages pays full
        per-message framing/serialization/flow-control cost. Batching rows into fewer, larger
        messages (mirroring Flight SQL's ~31 Arrow RecordBatches for the same data) amortizes that
        cost across many rows instead of paying it per row.

        request.batch_rows (client opt-in, REQ-1899 amendment) picks the row count per batch
        message; 0/unset falls back to _GRPC_BATCH_ROWS. The server can't safely pick one large
        default that's safe for every table's width (gRPC's default 4MB max message size; `orders`
        at 26 columns is meaningfully wider than order_items' 16), but a CLIENT querying one
        specific, known table can safely choose a bigger batch when it knows that table is narrow
        — e.g. the perf benchmark opts into a larger batch_rows for order_items specifically."""
        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            batch_cls = getattr(self._pb2, f"{type_name}Batch", None)
            if batch_cls is None:
                await context.abort(
                    grpc.StatusCode.INTERNAL, f"Unknown message type {type_name}Batch"
                )
                return
            batch_rows = getattr(request, "batch_rows", 0) or _GRPC_BATCH_ROWS
            # The encoder writes the {Type}Batch messages itself, batch_rows rows each across
            # the result's Arrow batches (REQ-2194).
            async for _m in self._handle_query_bound(
                request, context, type_name, role_id, batch=(batch_cls, batch_rows)
            ):
                yield self._meter_msg(_m)
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_query_bound(
        self, request, context, type_name: str, role_id: str, batch: tuple | None = None
    ):
        """The routing+execution body of _handle_query, run with the RPC's org already bound:
        the result's messages, serialized by the encoder from its Arrow batches (REQ-2194).
        ``batch`` (``({Type}Batch class, rows per message)``) writes Query{Type}Batch's
        messages instead of one per row."""
        from provisa.grpc.query_ir import (
            FieldArgsError,
            FilterError,
            OrderError,
            ParameterError,
            ReadMaskError,
            check_relation_fields,
            grpc_table_to_graphql,
            resolve_read_mask,
        )
        from provisa.api.generated_plan import compile_generated_graphql
        from provisa.pgwire._pipeline import (
            _execute_plan,
            _govern_and_route_compiled,
            require_governed_plan,
        )
        from provisa.transpiler.router import Route

        state = self._state

        surface = role_surface(state, role_id)  # one snapshot: parts of one build
        if surface is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No schema for role {role_id!r}")
            return
        # A sized numeric is a string field: its exact digits, at every depth (REQ-1961).
        ctx = surface.context.with_exact_decimals()

        msg_cls = getattr(self._pb2, type_name, None)
        if msg_cls is None:
            await context.abort(grpc.StatusCode.INTERNAL, f"Unknown message type {type_name}")
            return
        descriptor = msg_cls.DESCRIPTOR

        # Lower the request to GraphQL (shared with the HTTP gRPC proxy), compile it as every
        # GraphQL-shaped surface does, then govern → route → physical.
        filter_msg = request.filter if request.HasField("filter") else None
        # REQ-1986: a table with parameters has a params field; one without has none.
        has_params = "params" in request.DESCRIPTOR.fields_by_name
        params_msg = request.params if has_params and request.HasField("params") else None
        # REQ-803: the request's read_mask is part of the QUERY — only the masked columns are
        # selected, so the governed pipeline and the source see exactly what the client asked for
        # (and the statement, hence the kept-plan key, differs per mask). Fields outside the mask
        # are never set and stay at their proto defaults.
        # A mask path or a filter field that is not a column this role can read is rejected by
        # name before anything is governed or run.
        try:
            read_mask = resolve_read_mask(ctx, type_name, list(request.read_mask.paths))
            if read_mask is not None:
                check_relation_fields(descriptor, read_mask, type_name)  # REQ-1929
            lowered = grpc_table_to_graphql(
                ctx,
                surface.schema,
                type_name,
                request.limit,
                filter_msg,
                read_mask,
                params_msg,
                offset=request.offset or None,
                where_msg=request.where if request.HasField("where") else None,
                order_by=list(request.order_by),
                field_args=request.field_args if request.HasField("field_args") else None,
            )
        except (ReadMaskError, FilterError, ParameterError, OrderError, FieldArgsError) as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            return
        if lowered is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No table for type {type_name!r}")
            return
        # REQ-1877: one plan is kept per request shape; the filter values and the row limit are
        # bound into it, so a request that differs only in its values reuses the kept plans.
        # The text is built from fields already checked, so the schema accepts it.
        gql_text, variables = lowered
        (compiled,) = compile_generated_graphql(
            state, role_id, surface.schema, ctx, gql_text, variables
        )

        def _norm(s: str) -> str:
            return s.replace("_", "").lower()

        # REQ-1194: a delivery the call asks for, forced or over the threshold it names; a
        # streamed result is never landed on the operator's threshold (REQ-1224).
        ok, delivery = await self._delivery_or_abort(context, role_id)
        if not ok:
            return
        try:
            # REQ-544: the call's own `x-provisa-cache` / `x-provisa-cache-ttl` metadata opt-in.
            # REQ-1897: serve_cached — an opted-in request whose entry exists comes back as a
            # Route.CACHE plan read BEFORE routing, which this handler serves below.
            plan = await _govern_and_route_compiled(
                compiled.pipeline_statement(),
                role_id,
                state=state,
                deliver=delivery,
                cache_hint=cache_hint_from_grpc_metadata(context.invocation_metadata()),
                serve_cached=True,
                sdl_joins=True,
            )
        except PermissionError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
            return
        if plan.materialize is not None:
            # Delivered to the results store by the pipeline's materialize stage: no row is
            # streamed, and the handle rides the trailing metadata.
            delivered = await _execute_plan(plan, state)
            self._emit_trailing_metadata(context, plan.warnings, redirect=delivered.redirect)
            return

        # An object column's fields are columns of their own in the statement, put together again
        # as a relation's are.
        if any(c.nested_in is not None for c in compiled.columns) or (
            read_mask is not None and read_mask.relations
        ):
            async for m in self._nested_rows(context, plan, compiled, msg_cls, read_mask, batch):
                yield m
            return

        restrictions = read_mask.restrictions if read_mask is not None else None

        def _encoder_for(column_names):
            # Result columns are matched to proto fields by the same key (governance may re-case
            # or alias a column); a column with no field is refused at its first value. REQ-1884:
            # resolved once per result set; REQ-803: each column's read_mask JSON sub-path
            # selection (None = whole value) with it.
            proto_by_norm = {_norm(f.name): f.name for f in descriptor.fields}
            out_cols = [proto_by_norm.get(_norm(c), c) for c in column_names]
            batch_cls, batch_rows = batch if batch is not None else (None, 0)
            return _row_encoder(
                msg_cls,
                out_cols,
                None if restrictions is None else restrictions(out_cols),
                batch_cls,
                batch_rows,
            )

        # REQ-1897: answered from the response cache before routing — nothing was lowered,
        # optimized, routed or prepared for residency, and no source is touched. cached_result
        # egress-accounts and audits the HIT.
        if plan.cache_hit is not None:
            from provisa.pgwire._pipeline import cached_result

            hit = await cached_result(plan, state)
            self._emit_trailing_metadata(context, plan.warnings)  # REQ-1137
            try:
                for _rows, messages in _encoded(_encoder_for(hit.column_names), hit):
                    for m in messages:
                        yield m
            except Exception as exc:
                # A value the encoder refuses (J502b) is the client's INVALID_ARGUMENT, as on
                # every streamed route, not an opaque UNKNOWN.
                await context.abort(_status_for_exception(exc), str(exc))
            return

        # ENGINE route streams lazily — the full user result set never materializes (REQ-1215).
        # The engine's streaming terminal is synchronous and is drained right here, on the RPC's
        # own thread (REQ-1882): each batch is pulled only when the previous one's messages have
        # been handed to gRPC, so peak memory is bounded by one batch, not the whole result.
        # A call that names a redirect threshold (REQ-137) is answered by the pipeline's terminal
        # below, which reads at most one row past it before it decides.
        if plan.route == Route.ENGINE and plan.auto_deliver is None:
            require_governed_plan(plan)  # REQ-1176: streaming terminal verifies the stamp too
            from provisa.pgwire._pipeline import finalize_audit

            try:
                stream, tee = await _engine_rows(plan, state)
            except BaseException as exc:
                # REQ-2410: its start is in the log, so a read that fails before its first row has
                # its outcome there too.
                await finalize_audit(plan, _audit_status(exc), state)
                raise
            _said = self._emit_trailing_metadata(
                context, plan.warnings
            )  # REQ-1137: trailing-metadata nag before the row stream
            # REQ-074/REQ-1386: this streaming terminal never reaches _execute_plan, so the audit
            # row is written here — after the last batch, or on the way out of a failed drain.

            _delivered = 0  # query_audit_log.row_count
            try:
                # REQ-2194, REQ-2195: the engine's result, Arrow or rows, straight to the encoder.
                for rows, messages in _encoded(_encoder_for(stream.column_names), stream):
                    _delivered += rows
                    for m in messages:
                        yield m
            except (GeneratorExit, asyncio.CancelledError):
                await _record_closed(plan, _delivered, state)
                raise
            except Exception as exc:
                await finalize_audit(plan, _audit_status(exc), state)
                await context.abort(_status_for_exception(exc), str(exc))
                return
            plan.row_count = _delivered
            # REQ-1949: a stream that filled its row limit says whether it was cut (the cache's
            # capture asked already where there is one), before its audit row is written.
            from provisa.pgwire._pipeline import _stream_answer_whole

            if plan.row_limit is not None:
                _stream_answer_whole(plan, _delivered)
            self._say_late_warnings(context, _said, plan)
            await finalize_audit(plan, 200, state)
            if tee is not None:
                await tee.commit()
            return

        # REQ-1891: DIRECT route (single reachable source, live pooled driver — decide_route never
        # produces DIRECT for a MATERIALIZED/row_materialize read, see router.py's has_driver/
        # VIRTUAL_SOURCES branches) skips _execute_plan's ENGINE-oriented machinery entirely,
        # mirroring Flight SQL's proven fast path (api/flight/server.py:989-1006). Engine-wake
        # already ran in _govern_and_route_compiled above (_wake_before_governing), so nothing here
        # needs it again. _handle_query_bound is a coroutine on the RPC's own loop, so the async
        # execute_native (buffered QueryResult) is the correct terminal here — NOT
        # execute_native_stream, which drives a loop from outside it by submitting to that loop and
        # blocking on the result; called from the loop's own thread it would deadlock.
        if (
            plan.route == Route.DIRECT
            and plan.auto_deliver is None
            and state.source_pools.has(plan.source_id)
        ):
            from provisa.executor.result import QueryResult
            from provisa.pgwire._pipeline import (
                _apply_output_cap,
                _output_capped,
                finalize_audit,
                settle_cut_at_stream_end,
                response_cache_tee,
                store_executed_result,
            )

            from provisa.audit.start import commit_start
            from provisa.federation.live_concurrency import acquire_plan_permits

            commit_start(plan.audit)  # REQ-2410: as the engine's stream above
            _live_permits = None
            try:
                # REQ-1909: the DIRECT source's live-read permit is held until the stream ends.
                _live_permits = acquire_plan_permits(state, plan)
                # REQ-544/REQ-1897: this terminal bypasses _execute_plan too. A HIT was served above
                # from the plan itself; a plan that reaches here is a MISS (or did not opt in), and an
                # opted-in result is written through the pipeline's own write after a complete drain.
                # None when this plan's result is not cacheable (no opt-in, no store, policy TTL 0):
                # nothing is captured.
                tee = response_cache_tee(plan, state, run=None)

                # REQ-1898: execute_native (below) fully materializes every row of the DIRECT read
                # into one Python QueryResult before a single message is sent — fine for a point
                # lookup (REQ-1891's original target), catastrophic for a large scan. Live-measured on
                # the perf-bench VM: large_scan (2,000,000 rows) via grpc took 190.7s for iteration 1
                # alone, ~9.4x flight's ~20.2s for the identical query — a real scaling defect, not the
                # intended behavior. state.source_pools.open_stream/fetch (REQ-1190) is a genuinely
                # ASYNC-NATIVE primitive (plain awaits, no run_coroutine_threadsafe/executor hop needed
                # — safe to drive directly from this loop-resident generator, unlike
                # execute_native_stream, which is documented synchronous-for-a-worker-thread and would
                # deadlock here), so a source whose driver supports streaming (postgresql today) gets
                # the same bounded-batch treatment as the ENGINE route above instead of buffering the
                # whole result. A source without a streaming driver still falls through to
                # execute_native unchanged — no regression for those.
                if state.source_pools.supports_stream(plan.source_id):
                    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

                    assert plan.source_id is not None  # a DIRECT plan names its source
                    ds = await plan.handles(state).open_stream(
                        plan.source_id, plan.bound_statement(state.source_pools)
                    )
                    _said = self._emit_trailing_metadata(context, plan.warnings)
                    encoder = _encoder_for(ds.column_names)
                    types = _column_types(ds)
                    _delivered = 0  # query_audit_log.row_count
                    # The copy an opted-in MISS writes back, held only within the cache's own row
                    # bound: a result past it is still streamed, and is not cached.
                    _kept: list[tuple] | None = [] if tee is not None else None

                    async def _fetched():
                        while True:
                            batch = await ds.fetch(_STREAM_BATCH_ROWS)
                            if not batch:
                                return
                            yield batch

                    try:
                        # REQ-1044: past the plan's output-row ceiling the read ends with the
                        # tier's refusal, as the ENGINE route's stream does.
                        async for fetched in _output_capped(plan, _live_permits, ds, _fetched()):
                            _delivered += len(fetched)
                            if _kept is not None and tee is not None:
                                if _delivered > tee.bound:
                                    _kept = None
                                else:
                                    _kept.extend(fetched)
                            # REQ-2195: the driver's rows, encoded as they are.
                            for m in encoder.encode_rows(fetched, types):
                                yield m
                        for m in encoder.finish():
                            yield m
                    except (GeneratorExit, asyncio.CancelledError):
                        await _record_closed(plan, _delivered, state)
                        raise
                    except Exception as exc:
                        await finalize_audit(plan, _audit_status(exc), state)
                        await context.abort(_status_for_exception(exc), str(exc))
                        return
                    finally:
                        await ds.close()
                    plan.row_count = _delivered
                    # REQ-1949: before the audit row, and before the answer is kept (a warned
                    # answer is not stored).
                    await settle_cut_at_stream_end(plan, _delivered, state)
                    self._say_late_warnings(context, _said, plan)
                    await finalize_audit(plan, 200, state)
                    if _kept is not None:
                        await store_executed_result(
                            plan,
                            state,
                            QueryResult(
                                rows=_kept,
                                column_names=list(ds.column_names),
                                column_types=ds.column_types,
                            ),
                        )
                    return

                result = await state.federation_engine.execute_native(
                    plan.handles(state), plan.source_id, plan.bound_statement(state.source_pools)
                )
                # REQ-1949: the rows are all read here, so the cut is settled before anything
                # is said or sent.
                await settle_cut_at_stream_end(plan, len(result.rows), state)
                # REQ-1137/REQ-1350: trailing metadata (notice, warnings) before the row stream.
                self._emit_trailing_metadata(context, plan.warnings)
                try:
                    # REQ-1044: a result past the plan's output-row ceiling is the tier's refusal.
                    capped = _apply_output_cap(plan, result)
                    for _rows, messages in _encoded(_encoder_for(result.column_names), capped):
                        for m in messages:
                            yield m
                except (GeneratorExit, asyncio.CancelledError):
                    await _record_closed(plan, len(result.rows), state)
                    raise
                except Exception as exc:
                    await finalize_audit(plan, _audit_status(exc), state)
                    await context.abort(_status_for_exception(exc), str(exc))
                    return
                plan.row_count = len(result.rows)
                await finalize_audit(plan, 200, state)
                if tee is not None:
                    await store_executed_result(plan, state, result)
                return
            except BaseException as exc:
                # REQ-2410: a read that fails before its first row, as the engine's above. One whose
                # outcome is recorded already is not written again.
                await finalize_audit(plan, _audit_status(exc), state)
                raise
            finally:
                if _live_permits is not None:
                    _live_permits.release()

        # Bounded routes (CACHE / API) buffer via the materializing terminal — async-native, memory
        # bounded by the route's own contract -- as does a read held to the call's own redirect
        # threshold, bounded by it.
        result = await _execute_plan(plan, state)
        # REQ-1137: trailing-metadata nag before the row stream; REQ-1194: a result over the call's
        # threshold was landed, streams no row and names its handle instead.
        self._emit_trailing_metadata(context, plan.warnings, redirect=result.redirect)
        if result.redirect is not None:
            return
        try:
            for _rows, messages in _encoded(_encoder_for(result.column_names), result):
                for m in messages:
                    yield m
        except Exception as exc:
            # A value the encoder refuses (J502b) is the client's INVALID_ARGUMENT, as on the
            # streamed routes, not an opaque UNKNOWN.
            await context.abort(_status_for_exception(exc), str(exc))

    async def _nested_rows(self, context, plan, compiled, msg_cls, read_mask, batch):
        """A row read whose read mask names relations (REQ-1929), or that reads an object column:
        each row with them nested, as the GraphQL it lowered to answers it. The compiled statement's result is put
        into that GraphQL field's rows by the encoder every GraphQL answer takes (a to-one an
        object, a to-many a list), keyed by proto field (the lowering's aliases); each JSON
        sub-path selection is applied; and the encoder writes each row as a ``{Type}`` message,
        a relation field from its object or one message per object of its list — or, for
        Query{Type}Batch (``batch``), ``{Type}Batch`` messages of ``batch_rows`` rows each."""
        from provisa._encoders import grpc as grpc_encoder
        from provisa.executor.json_encoders import graphql_field, result_batches
        from provisa.executor.serialize import to_one_truncated
        from provisa.pgwire._pipeline import _execute_plan, cached_result

        state = self._state
        if plan.cache_hit is not None:
            result = await cached_result(plan, state)
        else:
            result = await _execute_plan(plan, state)
        if result.redirect is not None:  # REQ-1194: over the call's threshold, landed
            self._emit_trailing_metadata(context, plan.warnings, redirect=result.redirect)
            return
        try:
            answer = graphql_field(result_batches(result), compiled.columns)
            rows = json.loads(answer.body)
            if read_mask is not None:
                rows = [read_mask.restrict_row(row) for row in rows]
        except Exception as exc:
            await context.abort(_status_for_exception(exc), str(exc))
            return
        # A to-one that matched several rows for one parent answers the first, and says so, as
        # the GraphQL answer does.
        warnings = [*plan.warnings, *(to_one_truncated(p) for p in answer.truncated)]
        self._emit_trailing_metadata(context, warnings)  # REQ-1137
        service = _encoder_service(msg_cls.DESCRIPTOR.file)
        try:
            if batch is None:
                for m in grpc_encoder.encode_messages(
                    service, msg_cls.DESCRIPTOR.full_name, json.dumps(rows)
                ):
                    yield m
                return
            batch_cls, batch_rows = batch
            rows_field = batch_cls.DESCRIPTOR.fields_by_name["rows"].number
            for at in range(0, len(rows), batch_rows):
                # A {Type}Batch is its repeated rows field and nothing else.
                yield grpc_encoder.encode_nodes(
                    service,
                    msg_cls.DESCRIPTOR.full_name,
                    rows_field,
                    json.dumps(rows[at : at + batch_rows]),
                )
        except Exception as exc:
            # A value the encoder refuses is the client's INVALID_ARGUMENT, as on every route.
            await context.abort(_status_for_exception(exc), str(exc))

    # --- REQ-1359: aggregate / group-by protocol parity -----------------------------------------
    # gRPC synthesizes GraphQL query text (query_ir.grpc_table_to_aggregate_graphql_text /
    # grpc_table_to_group_by_graphql_text) targeting the same {field}_aggregate/{field}_group_by
    # root fields JSON:API/REST synthesize, then runs it through the identical
    # parse_query/compile_query/govern/route/execute pipeline — no third, divergent aggregate
    # implementation.

    _AGG_FUNC_SUFFIX = {
        "sum": "SumFields",
        "avg": "AvgFields",
        "stddev": "StddevFields",
        "variance": "VarianceFields",
        "min": "MinFields",
        "max": "MaxFields",
    }

    def _split_agg_columns(self, columns, row) -> tuple[dict, dict]:
        from provisa.grpc.query_ir import split_agg_columns

        return split_agg_columns(columns, row)

    def _build_aggregate_result_message(self, type_name: str, top: dict, nested: dict):
        """Construct a {Type}AggregateResult message from split (top, nested) aggregate values,
        reusing the same nested-message shape proto_gen emitted (REQ-1359); each value as the
        field it fills holds it (_proto_number)."""
        agg_cls = getattr(self._pb2, f"{type_name}AggregateResult")
        fields = agg_cls.DESCRIPTOR.fields_by_name
        kwargs = {k: _proto_number(v, fields[k]) for k, v in top.items()}
        for func_name, sub_kwargs in nested.items():
            suffix = self._AGG_FUNC_SUFFIX.get(func_name)
            if suffix is None:
                continue
            sub_cls = getattr(self._pb2, f"{type_name}{suffix}", None)
            if sub_cls is None:
                continue
            sub_fields = sub_cls.DESCRIPTOR.fields_by_name
            kwargs[func_name] = sub_cls(
                **{k: _proto_number(v, sub_fields[k]) for k, v in sub_kwargs.items()}
            )
        return agg_cls(**kwargs)

    async def _handle_query_aggregate(self, request, context, type_name: str):
        """Query{Type}Aggregate (REQ-1359, unary): resolve+bind org, then run the bound aggregate
        query and map its single result row into the generated {Type}AggregateResult message."""
        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return None
        try:
            _org_token = await self._bind_org(metadata)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return None
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            return self._meter_msg(
                await self._handle_query_aggregate_bound(request, context, type_name, role_id)
            )
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_query_aggregate_bound(self, request, context, type_name: str, role_id: str):
        from provisa.compiler.parser import GraphQLValidationError, parse_query
        from provisa.compiler.sql_gen import compile_query
        from provisa.grpc.query_ir import (
            FieldArgsError,
            FilterError,
            grpc_table_to_aggregate_graphql_text,
        )
        from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

        state = self._state
        surface = role_surface(state, role_id)  # one snapshot: parts of one build
        if surface is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No schema for role {role_id!r}")
            return None
        # A sized numeric is a string field: its exact digits, at every depth (REQ-1961).
        ctx = surface.context.with_exact_decimals()
        schema = surface.schema

        msg_cls = getattr(self._pb2, f"{type_name}AggregateResult", None)
        if msg_cls is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No table for type {type_name!r}")
            return None

        funcs = list(getattr(request, "funcs", [])) or None
        columns = list(getattr(request, "columns", [])) or None  # REQ-1882
        try:
            gql_text = grpc_table_to_aggregate_graphql_text(
                ctx,
                type_name,
                funcs,
                columns,
                schema=schema,
                where_msg=request.where if request.HasField("where") else None,
                field_args=request.field_args if request.HasField("field_args") else None,
            )
        except (FilterError, FieldArgsError) as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            return None
        if gql_text is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No table for type {type_name!r}")
            return None

        try:
            document = parse_query(schema, gql_text, ctx=ctx)
        except GraphQLValidationError as exc:
            await context.abort(grpc.StatusCode.NOT_FOUND, str(exc))
            return None
        compiled_queries = compile_query(document, ctx)
        if not compiled_queries:
            await context.abort(grpc.StatusCode.INTERNAL, "Aggregate compilation failed")
            return None
        compiled = compiled_queries[0]

        ok, delivery = await self._delivery_or_abort(context, role_id)  # REQ-1194
        if not ok:
            return None
        try:
            plan = await _govern_and_route_compiled(
                compiled.pipeline_statement(),
                role_id,
                state=state,
                deliver=delivery,
                cache_hint=cache_hint_from_grpc_metadata(context.invocation_metadata()),  # REQ-544
                sdl_joins=True,
            )
        except PermissionError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
            return None
        result = await _execute_plan(plan, state)
        # REQ-1137; REQ-1194: a delivered result's handle rides the trailing metadata, and the
        # message answered is the empty aggregate.
        self._emit_trailing_metadata(context, plan.warnings, redirect=result.redirect)
        row = result.rows[0] if result.rows else ()
        top, nested = self._split_agg_columns(compiled.columns, row)
        return self._build_aggregate_result_message(type_name, top, nested)

    async def _handle_query_group_by(self, request, context, type_name: str):
        """Query{Type}GroupBy (REQ-1359, streaming): resolve+bind org, then stream the bound
        group-by query's rows as {Type}GroupByRow messages, mirroring _handle_query's org lifecycle."""
        metadata = dict(context.invocation_metadata())
        role_id = _rpc_role(metadata)
        if not role_id:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing x-provisa-role metadata")
            return
        try:
            _org_token = await self._bind_org(metadata)
        except ValueError as exc:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, str(exc))
            return
        try:
            role_id = await self._acting(role_id, context)  # REQ-1952
            async for _m in self._handle_query_group_by_bound(request, context, type_name, role_id):
                yield self._meter_msg(_m)
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    async def _handle_query_group_by_bound(self, request, context, type_name: str, role_id: str):
        import json

        from provisa.compiler.parser import GraphQLValidationError, parse_query
        from provisa.compiler.sql_gen import compile_query
        from provisa.grpc.query_ir import (
            FieldArgsError,
            FilterError,
            GroupByOrderError,
            grpc_table_to_group_by_graphql_text,
        )
        from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

        state = self._state
        surface = role_surface(state, role_id)  # one snapshot: parts of one build
        if surface is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No schema for role {role_id!r}")
            return
        # A sized numeric is a string field: its exact digits, at every depth (REQ-1961).
        ctx = surface.context.with_exact_decimals()
        schema = surface.schema

        row_cls = getattr(self._pb2, f"{type_name}GroupByRow", None)
        if row_cls is None or getattr(self._pb2, f"{type_name}AggregateResult", None) is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, f"No table for type {type_name!r}")
            return

        by_columns = list(request.by)
        include_nodes = bool(getattr(request, "include_nodes", False))
        include = list(getattr(request, "include", []))
        funcs = list(getattr(request, "funcs", [])) or None
        columns = list(getattr(request, "columns", [])) or None  # REQ-1882
        filter_msg = request.filter if request.HasField("filter") else None
        # A filter on a column this role cannot read is refused by name, as on Query{Type}.
        try:
            gql_text = grpc_table_to_group_by_graphql_text(
                ctx,
                type_name,
                by_columns,
                funcs=funcs,
                include_nodes=include_nodes,
                include=include,
                filter_msg=filter_msg,
                columns=columns,
                order_by=list(getattr(request, "order_by", [])),  # REQ-2007
                limit=request.limit or None,
                offset=request.offset or None,
                schema=schema,
                where_msg=request.where if request.HasField("where") else None,
                field_args=request.field_args if request.HasField("field_args") else None,
            )
        except (FilterError, GroupByOrderError, FieldArgsError) as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            return
        if gql_text is None:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"No table for type {type_name!r} or empty 'by'"
                if by_columns
                else "GroupBy requires at least one 'by' column",
            )
            return

        try:
            document = parse_query(schema, gql_text, ctx=ctx)
        except GraphQLValidationError as exc:
            await context.abort(grpc.StatusCode.NOT_FOUND, str(exc))
            return
        compiled_queries = compile_query(document, ctx)
        if not compiled_queries:
            await context.abort(grpc.StatusCode.INTERNAL, "Group-by compilation failed")
            return
        compiled = compiled_queries[0]

        ok, delivery = await self._delivery_or_abort(context, role_id)  # REQ-1194
        if not ok:
            return
        try:
            plan = await _govern_and_route_compiled(
                compiled.pipeline_statement(),
                role_id,
                state=state,
                deliver=delivery,
                cache_hint=cache_hint_from_grpc_metadata(context.invocation_metadata()),  # REQ-544
                sdl_joins=True,
            )
        except PermissionError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
            return
        result = await _execute_plan(plan, state)
        # REQ-1137; REQ-1194: a delivered result streams no group and names its handle instead.
        _said = self._emit_trailing_metadata(context, plan.warnings, redirect=result.redirect)
        if result.redirect is not None:
            return

        from provisa.executor.serialize import json_value
        from provisa.grpc.query_ir import split_group_by_columns

        group_key_cols, group_key_idx, agg_cols, agg_idx = split_group_by_columns(compiled.columns)

        # REQ-1405: include_nodes reads each group's nodes off its own row -- the one statement
        # every surface runs holds them as a column (aggregates._nodes_column) -- typed here
        # instead of left as JSON.
        from provisa.grpc.query_ir import nodes_index

        row_msg_cls = getattr(self._pb2, type_name, None)
        at = nodes_index(compiled.columns) if include_nodes and row_msg_cls is not None else None
        for row in result.rows:
            group_key = {c.column: row[i] for c, i in zip(group_key_cols, group_key_idx)}
            agg_row = [row[i] for i in agg_idx]
            top, nested = self._split_agg_columns(agg_cols, agg_row)
            agg_msg = self._build_aggregate_result_message(type_name, top, nested)
            nodes = (
                json_value(row[at], compiled.columns[at].field_name, compiled.columns[at].json_text)
                if at is not None
                else []
            )
            assert isinstance(nodes, list), "a group's nodes column is a JSON list"
            group = row_cls(
                group_key=json.dumps(group_key, default=str), aggregate=agg_msg
            ).SerializeToString()
            # The nodes follow as the group's repeated `nodes` field, which the encoder writes:
            # serialized fields laid end to end are one message (REQ-2194).
            yield group + _nodes_field(row_cls, row_msg_cls, nodes) if nodes else group


def start_grpc_server(
    port: int,
    state,
    tls: tuple[str, str] | None = None,
) -> grpc.Server:  # REQ-045, REQ-143, REQ-1226, REQ-1882
    """Start a thread-per-RPC gRPC server with the Provisa service (REQ-1882).

    The service is not compiled here: each RPC is served from the service of the organisation
    it is bound to (:class:`_OrgBoundService`, grpc/descriptor.py), so what a caller may call
    and is described is its organisation's own, as that organisation's model stands now.

    Args:
        port: Port to listen on.
        state: AppState with schemas, contexts, etc.
        tls: Optional ``(cert_path, key_path)``. When set the server binds a TLS
            secure port (REQ-1226); otherwise it binds an insecure port.

    Returns:
        The started grpc.Server.
    """
    from provisa.grpc.redaction import RedactingInterceptor

    servicer = ProvisaServicer(state)

    from provisa.grpc.auth import AuthInterceptor

    # REQ-1899: default 4MB max message size caps how large a client-chosen batch_rows can safely
    # go (see _handle_query_batch/_GRPC_BATCH_ROWS docstrings) — raised here so a caller that knows
    # its table is narrow enough can opt into a genuinely large batch (e.g. matching
    # _STREAM_BATCH_ROWS' 65,536-row granularity) without the server itself capping the response.
    # This does not change safety for callers who DON'T opt into a larger batch_rows: the
    # per-message cost of the plain per-row Query{Type} RPC and the server's own conservative
    # _GRPC_BATCH_ROWS default are both far under either limit.
    #
    # This is a channel/server-wide setting — gRPC has no per-RPC-call message-size knob, unlike
    # batch_rows which genuinely is per-query. Configurable rather than hardcoded, matching the
    # grpc_port pattern above (env var overrides server_cfg, which has the default) — a deployment
    # that wants a tighter or looser ceiling doesn't need a code change to set one.
    max_message_bytes = _max_message_bytes()
    # REQ-1904: overload had no fast-fail path — no concurrency ceiling meant a saturated server
    # just queued RPCs indefinitely instead of returning RESOURCE_EXHAUSTED. REQ-369's
    # max_flight_streams is a per-ROLE limit enforced by the rate limiter (fair-share across
    # tenants); this is the server-WIDE hard ceiling gRPC itself enforces per worker process (this
    # deployment runs `--workers N`, each its own process/server — the cap is per-process, not
    # multiplied across workers). Configurable, same env-var-over-server_cfg-default pattern as
    # grpc_max_message_bytes above. Sized well above the default DB pool (pool_size=5 per worker,
    # provisa/core/database.py) since most RPCs stream rather than hold a connection for their
    # whole lifetime, but still a real ceiling rather than "unbounded".
    max_concurrent_rpcs = _max_concurrent_rpcs()
    # REQ-1882 (amended 2026-09-29): one pool thread per in-flight RPC — each RPC runs entirely on
    # its thread (provisa.grpc.rpc_scope). The pool is sized to the concurrency ceiling, so every
    # admitted RPC has a thread and the ceiling alone decides RESOURCE_EXHAUSTED.
    server = grpc.server(
        concurrent.futures.ThreadPoolExecutor(
            max_workers=max_concurrent_rpcs, thread_name_prefix="provisa-grpc"
        ),
        # REQ-2087: first, so the context every handler (and the auth refusals) sees redacts.
        interceptors=[RedactingInterceptor(), AuthInterceptor(state)],
        maximum_concurrent_rpcs=max_concurrent_rpcs,
        options=[
            ("grpc.max_send_message_length", max_message_bytes),
            ("grpc.max_receive_message_length", max_message_bytes),
            # REQ-1904: keepalive tuning. A dead/half-open TCP peer (client crash, NAT timeout,
            # network partition) otherwise holds a server-side call slot forever — these bound
            # that: the server pings an idle connection every 60s and considers it dead if no
            # response lands within 20s.
            ("grpc.keepalive_time_ms", 60_000),
            ("grpc.keepalive_timeout_ms", 20_000),
            # A client is allowed to keepalive-ping even between calls (many gRPC client libraries
            # default to this) without being penalized as abusive.
            ("grpc.keepalive_permit_without_calls", 1),
            # Floor on how often a client may ping with no data in flight — below this the server
            # responds GOAWAY("too_many_pings") instead of a pong, the standard defense against a
            # ping-flood DoS. 10s comfortably tolerates a normally-configured client (gRPC's own
            # client default keepalive is 2 hours; anything below a few seconds is not a real
            # client) while still bounding the cost of a hostile one.
            ("grpc.http2.min_ping_interval_without_data_ms", 10_000),
            ("grpc.http2.max_ping_strikes", 2),
            # REQ-1904: prep for a future L4 load balancer — no LB is confirmed in front of this
            # deployment today, but a connection that never recycles is invisible to one when it
            # does arrive (a long-lived client keeps talking to the same backend process forever,
            # defeating rebalancing/rolling deploys). 30 minutes is long enough that this never
            # matters for a normal request/response or even a large streaming scan, short enough
            # that a future LB actually gets to redistribute load periodically.
            ("grpc.max_connection_age_ms", 30 * 60 * 1000),
            ("grpc.max_connection_age_grace_ms", 30_000),
        ],
    )

    # Find the add_*Servicer_to_server function
    from grpc_health.v1 import health, health_pb2, health_pb2_grpc

    server.add_generic_rpc_handlers((_OrgBoundService(servicer, state),))

    health_servicer = health.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
    for _svc_name in ("", SERVICE_NAME):
        health_servicer.set(_svc_name, health_pb2.HealthCheckResponse.SERVING)

    if not _reflection_served(state):
        log.warning(
            "gRPC reflection disabled until auth is configured: no auth configured and "
            "grpc_allow_unsecured_reflection is "
            "unset. Set it explicitly (provisa.yaml server.grpc_allow_unsecured_reflection or "
            "GRPC_ALLOW_UNSECURED_REFLECTION) to enable reflection on an unsecured deployment."
        )

    if tls is not None:
        # REQ-1228: client-certificate verification, when the deployment configures a CA. grpc
        # expects (private_key, certificate_chain) pairs.
        from provisa.security.mtls import grpc_server_credentials, resolve_client_auth

        _cert_path, _key_path = tls
        with open(_cert_path, "rb") as _cf, open(_key_path, "rb") as _kf:
            _creds = grpc_server_credentials(
                _cf.read(),
                _kf.read(),
                resolve_client_auth(
                    "PROVISA_GRPC_CLIENT_CA",
                    "PROVISA_GRPC_MTLS_MODE",
                    "PROVISA_GRPC_MTLS_BIND_PRINCIPAL",
                ),
            )
        server.add_secure_port(f"[::]:{port}", _creds)
    else:
        server.add_insecure_port(f"[::]:{port}")
    server.start()
    log.info("gRPC server started on port %d (TLS=%s)", port, tls is not None)
    return server
