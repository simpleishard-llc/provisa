# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3f6a21-58c4-4e7b-b0a2-1c6e8f4d7b93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Spark source's direct driver: Spark Connect, spoken by Provisa itself (REQ-2272).

A Spark source is a database source whose database is a Spark cluster's catalog. Provisa speaks
Spark Connect to it over gRPC as its connection test does (provisa/core/spark_cluster.py), with no
Spark client and no Spark host: each statement is one ``ExecutePlan`` call whose plan's root is a
``SQL`` relation holding the statement's Spark SQL, and its answer is the result as Arrow IPC
batches (``ArrowBatch.data``), read with pyarrow. A write (INSERT, UPDATE, DELETE, MERGE) is sent
the same way: Spark runs a command when its relation is made, and answers it with no rows.

The cluster is the source's ``cluster`` connection hint, the one ``sc://`` address its form
composes (REQ-2225), its token already resolved from its secret reference where the source's hints
are read. A source that names none is connected to its organisation's default cluster, else, in a
demo or local install, the local test cluster (:func:`provisa.core.spark_cluster.
default_in_request_org`). The address is checked against the organisation's egress rule and dialed
at the address checked (REQ-2006), as any source's; the local test cluster, which Provisa started
itself, is dialed on loopback only.

The protocol's messages are written and read here field by field (spark/connect/base.proto,
relations.proto; Spark 4.0): ``ExecutePlanRequest`` session_id = 1, user_context = 2 {user_id =
1}, plan = 3 {root = 1 {sql = 10 {query = 1}}}, client_type = 4; ``ExecutePlanResponse``
arrow_batch = 2 {row_count = 1, data = 2}.
"""

# Requirements: REQ-2272, REQ-2275
from __future__ import annotations

import ipaddress
import uuid
from typing import TYPE_CHECKING, Any

import grpc

from provisa.core.spark_cluster import Endpoint, _field, _fields, parse
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.arrow_result import source_arrow_result
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.result import QueryResult
from provisa.security.source_errors import spark_said
from provisa.transpiler.bind_style import INLINE, BoundStatement

if TYPE_CHECKING:
    import pyarrow as pa

SOURCE_TYPE = "spark"
#: The connection hint naming the source's own cluster (a ``sc://`` address).
CLUSTER_HINT = "cluster"
EXECUTE_PLAN = "/spark.connect.SparkConnectService/ExecutePlan"
#: What the server records as the client (ExecutePlanRequest.client_type).
CLIENT_TYPE = "provisa"
#: The Spark Connect user a source names none for (Spark Connect's ``user_id`` parameter).
DEFAULT_USER = "provisa"


class SparkStatementFailed(RuntimeError):
    """The cluster refused or failed ``sql``: its gRPC status, and the server's ``details`` without
    a value of a row (``source_errors.spark_said``, REQ-2087)."""

    def __init__(self, target: str, code: str, details: str, sql: str) -> None:
        said = spark_said(code, details, sql)
        super().__init__(f"the Spark cluster at {target} answered {code}: {said}")
        self.target = target
        self.code = code


# -- the messages ---------------------------------------------------------------------------------


def execute_request(session_id: str, user_id: str, sql: str) -> bytes:
    """An ``ExecutePlanRequest`` running ``sql`` as the root relation of its plan."""
    relation = _field(10, _field(1, sql.encode()))  # Relation.sql = 10 {SQL.query = 1}
    plan = _field(1, relation)  # Plan.root = 1
    return (
        _field(1, session_id.encode())
        + _field(2, _field(1, user_id.encode()))  # UserContext.user_id = 1
        + _field(3, plan)
        + _field(4, CLIENT_TYPE.encode())
    )


def arrow_batches(responses: Any) -> list[bytes]:  # an iterator of ExecutePlanResponse bytes
    """The Arrow IPC stream of each ``arrow_batch`` the responses carry, in order."""
    found: list[bytes] = []
    for response in responses:
        for number, _wire, value in _fields(response):
            if number == 2 and isinstance(value, bytes):  # ExecutePlanResponse.arrow_batch
                for inner, _inner_wire, data in _fields(value):
                    if inner == 2 and isinstance(data, bytes):  # ArrowBatch.data
                        found.append(data)
    return found


def arrow_table(batches: list[bytes]) -> pa.Table | None:
    """The batches as one Arrow table; None when the answer carried none (a command)."""
    import pyarrow as pa

    tables = [pa.ipc.open_stream(data).read_all() for data in batches]
    if not tables:
        return None
    return pa.concat_tables(tables) if len(tables) > 1 else tables[0]


# -- the driver -----------------------------------------------------------------------------------


def _as_is(message: bytes) -> bytes:
    return message


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class SparkConnectDriver(DirectDriver):  # REQ-2272
    """One gRPC channel to the cluster, shared by every statement (a gRPC channel multiplexes
    concurrent calls); one Spark Connect session per source."""

    #: Spark Connect takes a statement's values as expression literals; each is written into the
    #: statement as a Spark SQL literal at the one render instead (REQ-913).
    bind_style = INLINE
    #: The address is the source's ``cluster`` hint or its organisation's default, checked and
    #: pinned here, never the ``host`` it is handed.
    names_own_destination = True

    def __init__(self) -> None:
        self._own: str | None = None
        self._endpoint: Endpoint | None = None
        self._target = ""
        self._channel: grpc.Channel | None = None
        self._session = str(uuid.uuid4())
        self._metadata: tuple[tuple[str, str], ...] = ()

    def configure(self, extra: dict[str, str]) -> None:
        """The source's own cluster (its ``cluster`` hint), its token resolved; checked as a Spark
        Connect address now, refused by name when it is not one."""
        own = (extra.get(CLUSTER_HINT) or "").strip()
        if own:
            parse(own)
            self._own = own
        else:
            self._own = None

    async def _address(self) -> str:
        if self._own is not None:
            return self._own
        from provisa.core.spark_cluster import default_in_request_org

        return (await default_in_request_org()).address

    # The standard host/port/user/password are not this source's: its cluster is one address.
    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,  # pyright: ignore[reportUnusedParameter]
        port: int,  # pyright: ignore[reportUnusedParameter]
        database: str,  # pyright: ignore[reportUnusedParameter]
        user: str,  # pyright: ignore[reportUnusedParameter]
        password: str,  # pyright: ignore[reportUnusedParameter]
        min_pool: int = 1,  # pyright: ignore[reportUnusedParameter]
        max_pool: int = SOURCE_POOL_MAX,  # pyright: ignore[reportUnusedParameter]
    ) -> None:
        from provisa.security.redaction import note_secret_value

        endpoint = parse(await self._address())
        if endpoint.token is not None:
            note_secret_value(f"spark:{self._session}", endpoint.token)
            self._metadata = (("authorization", f"Bearer {endpoint.token}"),)
        self._endpoint = endpoint
        self._target = f"{endpoint.host}:{endpoint.port}"
        self._channel = self._open(endpoint)
        # An unreachable cluster fails here, at registration, as any source's connection does.
        await self.execute(BoundStatement("SELECT 1", (), None))

    def _open(self, endpoint: Endpoint) -> grpc.Channel:
        if _is_loopback(endpoint.host) and not endpoint.tls:
            # The local test cluster, started by Provisa itself: no organisation typed its address.
            host = f"[{endpoint.host}]" if ":" in endpoint.host else endpoint.host
            return grpc.insecure_channel(f"{host}:{endpoint.port}")
        from provisa.security.sandbox_egress import pin_host

        pinned = pin_host(endpoint.host, endpoint.port, SOURCE_TYPE)
        target = f"{pinned}:{endpoint.port}"
        if endpoint.tls:
            options = (
                [("grpc.ssl_target_name_override", endpoint.host)]
                if pinned != endpoint.host
                else []
            )
            return grpc.secure_channel(target, grpc.ssl_channel_credentials(), options=options)
        return grpc.insecure_channel(target)

    def _run(self, sql: str, caller: str | None = None) -> pa.Table | None:
        from provisa.core import request_deadline

        if self._channel is None or self._endpoint is None:
            raise RuntimeError(f"the Spark source's driver is not connected ({self._target})")
        call = self._channel.unary_stream(
            EXECUTE_PLAN,
            request_serializer=_as_is,
            response_deserializer=_as_is,
        )
        user = caller or self._endpoint.params.get("user_id") or DEFAULT_USER
        responses = call(execute_request(self._session, user, sql), metadata=self._metadata)
        try:
            # The call's cancel says whether it was still running; the deadline needs no answer.
            with request_deadline.cancel_on_deadline(lambda: None if responses.cancel() else None):
                batches = arrow_batches(responses)
        except grpc.RpcError as failed:
            code = failed.code() if isinstance(failed, grpc.Call) else None
            details = failed.details() if isinstance(failed, grpc.Call) else str(failed)
            refused = SparkStatementFailed(
                self._target, code.name if code is not None else "UNKNOWN", details or "", sql
            )
        else:
            return arrow_table(batches)
        # Raised here and not as the call's error is handled, which holds the server's own words.
        raise refused

    async def execute(self, statement: BoundStatement) -> QueryResult:
        """``statement`` run on the cluster, its rows read as Arrow (REQ-2194); a statement that
        answers no rows (a write) is an empty result."""
        return await self._answer(statement, None)

    async def execute_as(self, statement: BoundStatement, caller: str) -> QueryResult:
        """:meth:`execute` as the user ``caller`` (REQ-2275): the request's Spark Connect user
        (``UserContext.user_id``), which the cluster runs the statement and records it for."""
        return await self._answer(statement, caller)

    async def _answer(self, statement: BoundStatement, caller: str | None) -> QueryResult:
        import asyncio

        sql = statement.args(self.bind_style)[0]  # an inline statement carries no values
        table = await asyncio.to_thread(self._run, sql, caller)
        if table is None:
            return QueryResult(rows=[], column_names=[])
        return source_arrow_result(table)

    async def close(self) -> None:
        if self._channel is not None:
            self._channel.close()
            self._channel = None

    @property
    def is_connected(self) -> bool:
        return self._channel is not None
