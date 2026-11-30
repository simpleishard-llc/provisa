# Copyright (c) 2026 Kenneth Stott
# Canary: 4b8d2e6f-1a93-4c7e-85b0-d3f9a6c2e417
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa's services to a code source's code (REQ-2104, REQ-2105, REQ-2106).

Always present in a Python code source's worker: the host puts this module on the path. Outside
Provisa it is not there, and code that imports it is tested by mocking it.

    import provisa_services as ps

    key = ps.secrets.get("openrouter")
    region = ps.settings.get("region")
    ps.cache.set("rates", rates, ttl=3600); ps.cache.get("rates")
    ps.vectors.upsert([{"id": "a1", "text": "..."}], model="text-embedding-3-small")
    ps.vectors.search("late payment", k=5, model="text-embedding-3-small")
    ps.http.get("https://api.example.com/rates").json()
    ps.llm.chat("provisa:sql_generation", [{"role": "user", "content": "..."}])
    ps.log("scored", level="info", accounts=12); ps.metric("scored", 12)
    ps.audit("spark.run", application_id=app_id, ui=ui_url, rows=12)
    ps.answer_cut("orders", max_pages=10, rows=1000)  # the read's rows stop at its page limit
    frame = ps.spark.session("spark_jobs").sql("SELECT id FROM sales.orders")  # REQ-2225

Each call is made to ``$PROVISA_SERVICES`` through the worker's egress proxy
(``$PROVISA_SERVICES_PROXY``, used for these calls alone), naming the call it
serves, so what it does is recorded against the request that called the code. A refusal is raised
as :class:`ServiceError`, naming the service; with no ``$PROVISA_SERVICES`` every call raises it.
The same calls, by the same names, are Node's ``@provisa/services`` (provisa/node/services.mjs),
but for :func:`warn` and :func:`answer_cut`, Python's alone in v0 as ``@discover`` is (REQ-2267),
and :class:`spark`, Python's alone as Spark Connect's client is (REQ-2225).

WARNINGS (REQ-2267). A call may say its answer is not the whole of what was asked --
:func:`answer_cut` for a read cut at its page limit, :func:`warn` for any other -- and its rows
are returned with the warning, as a built-in source's are: the statement that read them carries it.

THE READ CONTEXT (REQ-2100). A ``@table`` or ``@stream`` function takes up to two parameters,
``(inputs, context)``: an object whose fields are its inputs, and a :class:`ReadContext`, what the
read asks of its rows -- its filters, its order, its limit (its offset folded in), the columns it
reads and, for a ``@loader``, the join's keys. Either may be left out. Every part of the context is
a hint: Provisa applies the whole statement to the rows the function returns, so a function may
ignore any of it. One rule: if it applies the limit, it applies every filter it is given and the
order first; otherwise it ignores the limit. A landed read (the engine reads the table where it
landed) gives an empty context and asks for the whole table under its inputs.

    from dataclasses import dataclass
    from provisa_services import ReadContext

    @dataclass
    class OrderInputs:
        region: str = "EU"

    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        ...
"""

# Requirements: REQ-2104, REQ-2105, REQ-2106, REQ-2225, REQ-2267
from __future__ import annotations

import base64
import contextvars
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from collections.abc import Callable, Sequence
from typing import Any, Generic, TypeVar

__all__ = [
    "Discovered",
    "DiscoveredCommand",
    "DiscoveredQuery",
    "DiscoveredRelationship",
    "DiscoveredTable",
    "Filter",
    "Order",
    "ReadContext",
    "TableConnection",
    "TableFlight",
    "TableRef",
    "ServiceError",
    "answer_cut",
    "audit",
    "cache",
    "dq",
    "http",
    "llm",
    "log",
    "metric",
    "secrets",
    "settings",
    "spark",
    "vectors",
    "warn",
]

#: The call this code is serving: its id, and the request's traceparent (set by the host).
_call: contextvars.ContextVar[tuple[int, str | None] | None] = contextvars.ContextVar(
    "provisa_services_call", default=None
)
_MISSING = object()
#: REQ-2267: the warnings the call this context serves has taken, in order (set by the host).
_warnings: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "provisa_services_warnings", default=None
)

#: REQ-1165: where the calls go when this module runs inside Provisa itself (a view's preflight) rather
#: than in a worker: ``(method, path, body, headers) -> (status, body)``, set by the server for the
#: call it serves. Unset, the calls go to $PROVISA_SERVICES.
_transport: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "provisa_services_transport", default=None
)


class ServiceError(Exception):
    """A service refused or failed: ``service`` names it, ``status`` is its HTTP status (0 when
    the services are not reachable at all), and the message says why."""

    def __init__(self, service: str, status: int, message: str) -> None:
        super().__init__(f"{service}: {message}")
        self.service = service
        self.status = status


def _bind(call_id: int, traceparent: str | None) -> None:
    """The host's: the call this context serves, with no warning taken yet."""
    _call.set((call_id, traceparent))
    _warnings.set([])


def _taken() -> list[dict[str, Any]]:
    """The host's: the warnings the call this context serves took, in order. A call the host
    bound before this module was first imported took none: :func:`warn` raises in it."""
    taken = _warnings.get()
    return [] if taken is None else list(taken)


def _base(service: str) -> str:
    base = os.environ.get("PROVISA_SERVICES")
    if not base:
        raise ServiceError(
            service,
            0,
            "Provisa's services are reached only from a Provisa code source's worker "
            "($PROVISA_SERVICES is not set)",
        )
    # REQ-2106 (amended 2026-11-22): a worker's address is http://, through its egress proxy; a
    # developer's, through their personal access token's route, is the instance's, often https://.
    if not base.startswith(("http://", "https://")):
        raise ServiceError(
            service, 0, f"$PROVISA_SERVICES is not an http:// or https:// address: {base!r}"
        )
    return base


#: The host name of Provisa's services to a worker: answered by its egress proxy, resolving nowhere
#: (provisa/codesource/services.py's SERVICES_HOST).
_SERVICES_HOST = "provisa-services"


def _opener(service: str, base: str) -> Callable[..., Any]:
    """How a call to ``base`` is sent. REQ-2267 (amended 2026-11-30): a worker's services
    (``http://provisa-services/...``) are reached through ``$PROVISA_SERVICES_PROXY``, the egress
    proxy that answers them, and that proxy is used for them alone -- a built-in source's own calls
    go direct. A developer's address (the instance's) is called as any URL is."""
    if urllib.parse.urlsplit(base).hostname != _SERVICES_HOST:
        return urllib.request.urlopen
    proxy = os.environ.get("PROVISA_SERVICES_PROXY")
    if not proxy:
        raise ServiceError(
            service,
            0,
            "Provisa's services are reached only through a worker's egress proxy "
            "($PROVISA_SERVICES_PROXY is not set)",
        )
    if not proxy.startswith("http://") or not urllib.parse.urlsplit(proxy).netloc:
        raise ServiceError(
            service, 0, f"$PROVISA_SERVICES_PROXY is not an http:// address: {proxy!r}"
        )
    # The request is set to the proxy itself rather than through a ProxyHandler, whose bypass test
    # (no_proxy, or macOS's "exclude simple hostnames") could send it direct, where the name
    # resolves nowhere; no proxy from the environment is consulted.
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send(request: urllib.request.Request, timeout: float) -> Any:
        request.set_proxy(urllib.parse.urlsplit(proxy).netloc, "http")
        return direct.open(request, timeout=timeout)

    return send


def _send(service: str, method: str, path: str, payload: Any = None) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    held = _call.get()
    if held is not None:
        headers["X-Provisa-Call"] = str(held[0])
        if held[1]:
            headers["traceparent"] = held[1]
    data = None if payload is None else json.dumps(payload).encode()
    inside = _transport.get()
    if inside is not None:
        return inside(method, path, data, headers)
    base = _base(service)
    send = _opener(service, base)
    request = urllib.request.Request(
        f"{base}/{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        # nosec B310 - the URL is $PROVISA_SERVICES's, checked to be http(s):// in _base
        with send(request, timeout=300) as answered:  # nosec B310
            return answered.status, answered.read()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read()


def _json(service: str, method: str, path: str, payload: Any = None) -> Any:
    status, body = _send(service, method, path, payload)
    if status != 200:
        raise ServiceError(service, status, _reason(body))
    return json.loads(body)


def _reason(body: bytes) -> str:
    try:
        return json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return body.decode("utf-8", "replace")


def _q(name: str) -> str:
    return urllib.parse.quote(name, safe="")


class secrets:  # noqa: N801 -- a namespace, named as the service
    @staticmethod
    def get(name: str) -> str:
        """The declared secret ``name``, read from the org's vault now."""
        status, body = _send("secrets", "GET", f"secrets/{_q(name)}")
        if status != 200:
            raise ServiceError("secrets", status, body.decode("utf-8", "replace"))
        return body.decode()


class settings:  # noqa: N801
    @staticmethod
    def get(name: str, default: Any = _MISSING) -> Any:
        """The source's setting ``name``; ``default`` when it declares none (else raised)."""
        status, body = _send("settings", "GET", f"settings/{_q(name)}")
        if status == 404 and default is not _MISSING:
            return default
        if status != 200:
            raise ServiceError("settings", status, _reason(body))
        return json.loads(body)["value"]

    @staticmethod
    def all() -> dict:
        return _json("settings", "GET", "settings")


class cache:  # noqa: N801
    @staticmethod
    def get(key: str, default: Any = None) -> Any:
        """The cached value of ``key``, or ``default`` when none is cached."""
        status, body = _send("cache", "GET", f"cache/{_q(key)}")
        if status == 404:
            return default
        if status != 200:
            raise ServiceError("cache", status, _reason(body))
        return json.loads(body)["value"]

    @staticmethod
    def set(key: str, value: Any, ttl: float | None = None) -> None:
        """Cache ``value`` (JSON) under ``key`` for every worker of this source, for ``ttl``
        seconds (None: until deleted or replaced)."""
        _json("cache", "PUT", f"cache/{_q(key)}", {"value": value, "ttl": ttl})

    @staticmethod
    def delete(key: str) -> None:
        _json("cache", "DELETE", f"cache/{_q(key)}")


class vectors:  # noqa: N801
    """The source's own vector collection."""

    @staticmethod
    def embed(texts: list[str], model: str) -> list[list[float]]:
        return _json("vectors", "POST", "vectors/embed", {"texts": texts, "model": model})[
            "vectors"
        ]

    @staticmethod
    def upsert(items: list[dict], model: str | None = None) -> int:
        """Add or replace ``items`` -- each ``{id, text | vector, metadata}``; a text is embedded
        by ``model``, one of the org's vector models."""
        return _json("vectors", "POST", "vectors/upsert", {"items": items, "model": model})[
            "upserted"
        ]

    @staticmethod
    def search(query: str | list[float], k: int = 5, model: str | None = None) -> list[dict]:
        """The ``k`` items nearest ``query`` (a text, embedded by ``model``, or a vector):
        ``{id, score, text, metadata}``, nearest first."""
        return _json("vectors", "POST", "vectors/search", {"query": query, "k": k, "model": model})[
            "matches"
        ]

    @staticmethod
    def delete(ids: list[str]) -> None:
        _json("vectors", "POST", "vectors/delete", {"ids": ids})


class Response:
    """What a fetch through Provisa answered."""

    def __init__(self, answered: dict) -> None:
        self.status: int = answered["status"]
        self.headers: dict = answered["headers"]
        self.content: bytes = (
            base64.b64decode(answered["body_base64"])
            if "body_base64" in answered
            else answered["body"].encode()
        )

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.content)


class http:  # noqa: N801
    """A fetch Provisa makes for the code: to a host on the egress allow-list, recorded."""

    @staticmethod
    def get(url: str, headers: dict | None = None, timeout: float | None = None) -> Response:
        return Response(
            _json(
                "http",
                "POST",
                "http",
                {"method": "GET", "url": url, "headers": headers or {}, "timeout": timeout},
            )
        )

    @staticmethod
    def post(
        url: str,
        body: str | bytes | None = None,
        json_body: Any = None,
        headers: dict | None = None,
        timeout: float | None = None,
    ) -> Response:
        sent = dict(headers or {})
        request: dict[str, Any] = {"method": "POST", "url": url, "timeout": timeout}
        if json_body is not None:
            sent.setdefault("Content-Type", "application/json")
            request["body"] = json.dumps(json_body)
        elif isinstance(body, bytes):
            request["body_base64"] = base64.b64encode(body).decode()
        elif body is not None:
            request["body"] = body
        request["headers"] = sent
        return Response(_json("http", "POST", "http", request))


class llm:  # noqa: N801
    """Provisa's OpenAI-compatible LLM service; any OpenAI SDK also works at :meth:`base_url`."""

    @staticmethod
    def base_url() -> str:
        return f"{_base('llm')}/llm/v1"

    @staticmethod
    def chat(model: str, messages: list[dict], **params: Any) -> dict:
        """A chat completion: ``model`` is ``provisa:<role>`` or a model the org assigns."""
        return _json(
            "llm",
            "POST",
            "llm/v1/chat/completions",
            {"model": model, "messages": messages, **params},
        )

    @staticmethod
    def embeddings(model: str, input: str | list[str]) -> dict:  # noqa: A002 -- the API's name
        return _json("llm", "POST", "llm/v1/embeddings", {"model": model, "input": input})


class dq:  # noqa: N801
    """Everything about the data quality of a dataset or a data product, as the meta domain shows it
    to the caller (REQ-2133)."""

    @staticmethod
    def dataset(name: str | int) -> dict:
        """A dataset's checker tables -- each one's description, contract, latest run (its outcome,
        when it ran, its failing checks) and the product it is assigned to -- and its profiles,
        with each one's latest run. ``name`` is the dataset's ``domain.table``, or its table id."""
        return _json("dq", "GET", f"dq/dataset/{_q(str(name))}")

    @staticmethod
    def product(product_id: str) -> dict:
        """A data product's promises, expectations, partner DQ and orphans, each with its latest
        run (REQ-1443)."""
        return _json("dq", "GET", f"dq/product/{_q(product_id)}")


class spark:  # noqa: N801
    """A Spark source's cluster, opened from a Python code source (REQ-2225, amended 2026-11-25).
    The code needs the Spark Connect client (``pyspark-client``) among its own dependencies, and
    the worker's egress allow-list names the cluster's host, as for any address the code calls."""

    @staticmethod
    def session(source: str) -> Any:  # a pyspark.sql.SparkSession
        """A Spark Connect session on the cluster of the organisation's Spark source ``source``:
        its own cluster, else the organisation's default, with its stored credential."""
        from pyspark.sql import SparkSession

        address = _json("spark", "GET", f"spark/{_q(source)}")["address"]
        return SparkSession.builder.remote(address).getOrCreate()

    @staticmethod
    def dataframe(session: Any, table: TableRef[Any]) -> Any:  # a pyspark.sql.DataFrame
        """REQ-2270: a governed table argument as a DataFrame on ``session``'s cluster, its rows
        read over Arrow Flight SQL as the calling role (:meth:`TableRef.read`)."""
        return session.createDataFrame(table.read())


def log(message: str, level: str = "info", **fields: Any) -> None:
    """A log line, recorded against the request this call serves."""
    _json("log", "POST", "log", {"level": level, "message": message, "fields": fields})


def metric(name: str, value: float, kind: str = "counter", **attributes: Any) -> None:
    """A metric point (``counter``, ``gauge`` or ``histogram``), named ``code_source.<name>``."""
    _json(
        "metric",
        "POST",
        "metric",
        {"name": name, "value": value, "kind": kind, "attributes": attributes},
    )


def audit(event: str, /, **fields: Any) -> None:
    """A structured event written to the org's trail, attached to the request this call serves:
    ``event`` names it (lower-case letters, digits, ``_`` and ``.``), ``fields`` are JSON values,
    at most 64 KB. A secret value does not belong in it, and is redacted if it is there."""
    _json("audit", "POST", "audit", {"event": event, "fields": fields})


def warn(code: str, message: str, **params: Any) -> None:
    """REQ-2267: the call's answer carries this warning: ``code`` names it (``serverErrors.<code>``
    in Provisa's catalog), ``message`` is its English text and ``params`` fill it. The same warning
    twice is carried once. Outside a call Provisa serves there is no answer to carry it, and it is
    an error."""
    if not isinstance(code, str) or not code or not isinstance(message, str) or not message:
        raise TypeError("a warning has a code and a message, each a non-empty text")
    taken = _warnings.get()
    if taken is None:
        raise RuntimeError(f"warning {code!r}: no call is being served, so no answer carries it")
    warning = {"code": code, "params": json.loads(json.dumps(params)), "message": message}
    if warning not in taken:
        taken.append(warning)


def answer_cut(table: str, max_pages: int, rows: int) -> None:
    """REQ-2267: the read of ``table`` stopped at its page limit, ``max_pages``, with ``rows`` rows
    and more to read: its rows carry the answer-was-cut warning Provisa's own API sources give
    (provisa/api_source/caller.py answer_cut_warning, REQ-1350)."""
    warn(
        "api.answer_cut",
        f"the answer for {table} was cut at max_pages={max_pages} ({rows} rows): the API has "
        "more. Raise the endpoint's max_pages or its page size to read it all.",
        table=table,
        max_pages=max_pages,
        rows=rows,
    )


# -- the read context (REQ-2100) ---------------------------------------------------------------


@dataclass(frozen=True)
class Filter:
    """A condition the read puts on a return column: ``column op value``. ``op`` is one of eq, ne,
    gt, gte, lt, lte, in (``value`` a list) and like (a SQL pattern)."""

    column: str
    op: str
    value: Any


@dataclass(frozen=True)
class Order:
    """A key the read orders its rows by: a return column, descending or not, its nulls first or
    last."""

    column: str
    descending: bool = False
    nulls_first: bool = False


_Row = TypeVar("_Row")


@dataclass(frozen=True)
class TableConnection:
    """REQ-2226: how a function reaches its table: a PostgreSQL connection, ``password`` a token
    good for this call only. ``sslmode`` is the TLS the listener requires of it."""

    host: str
    port: int
    user: str
    password: str
    database: str
    sslmode: str


@dataclass(frozen=True)
class TableFlight:
    """REQ-2270: how a function reaches its table over Arrow Flight SQL: the server's ``uri`` (on
    a remote host, the deployment's Flight server; in a local worker, the loopback listener minted
    for the call, REQ-2226), and the bearer ``token`` good for this call only, presented with the
    call's id (``call``) in the ``x-provisa-call`` header. :meth:`TableRef.read` reads with it."""

    uri: str
    token: str
    call: str


#: The type of a Flight SQL CommandStatementQuery, as the Any it travels in names it.
_STATEMENT_QUERY = b"type.googleapis.com/arrow.flight.protocol.sql.CommandStatementQuery"


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low, value = value & 0x7F, value >> 7
        if not value:
            out.append(low)
            return bytes(out)
        out.append(low | 0x80)


def _length_delimited(number: int, data: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _statement_command(sql: str) -> bytes:
    """``sql`` as a Flight SQL CommandStatementQuery packed in its Any: the wire bytes of the two
    messages, written here so the code needs nothing beyond pyarrow."""
    statement = _length_delimited(1, sql.encode("utf-8"))  # CommandStatementQuery.query
    return _length_delimited(1, _STATEMENT_QUERY) + _length_delimited(2, statement)


@dataclass(frozen=True)
class TableRef(Generic[_Row]):
    """REQ-2226: a governed Provisa table given to a ``@command`` or ``@query``, ``TableRef[Row]``
    with ``Row`` the input columns it declares. The function reads the table as the calling role,
    so what the role cannot see it cannot read. Python code, in a local worker (REQ-2226) or on a
    remote host such as the Spark connector's (REQ-2270), is given ``flight`` and reads with
    :meth:`read`; code in a language without a Flight client runs ``sql`` on a PostgreSQL
    connection made with ``connection``. Exactly one of the two is set."""

    ref: str
    columns: tuple[str, ...]
    connection: TableConnection | None
    sql: str
    flight: TableFlight | None = None

    def read(self) -> Any:  # a pyarrow.Table
        """REQ-2270: the table's rows as a pyarrow Table, read over Arrow Flight SQL as the
        calling role: ``sql`` through the server's governed pipeline, the call's token its bearer
        credential. Refused by name for a table given over PostgreSQL."""
        target = self.flight
        if target is None:
            raise ValueError(
                f"table {self.ref!r} was given over PostgreSQL: run its sql on a connection made "
                "with its connection"
            )
        import pyarrow as pa
        from pyarrow import flight

        options = flight.FlightCallOptions(
            headers=[
                (b"authorization", f"Bearer {target.token}".encode()),
                (b"x-provisa-call", target.call.encode()),
            ]
        )
        # A local worker's listener is on its own loopback, which the egress proxy its sandbox
        # names for every other connection refuses: gRPC would otherwise go through it.
        loopback = target.uri.startswith(("grpc://127.0.0.1:", "grpc://localhost:"))
        client = flight.FlightClient(
            target.uri, generic_options=[("grpc.enable_http_proxy", 0)] if loopback else None
        )
        try:
            descriptor = flight.FlightDescriptor.for_command(_statement_command(self.sql))
            info = client.get_flight_info(descriptor, options)
            return pa.concat_tables(
                [client.do_get(e.ticket, options).read_all() for e in info.endpoints]
            )
        finally:
            client.close()


@dataclass(frozen=True)
class ReadContext:
    """What a read asks of a ``@table`` or ``@stream`` function's rows, every part a hint
    Provisa applies again (see the module's docstring): its ``filters`` (each must hold), its
    ``order_by``, its ``limit`` (None: every row; its offset folded in), the ``columns`` it reads,
    and for a ``@loader`` the join's ``keys``, a hash of sparse keys (``{hash: {input: value}}``)
    to answer with ``{hash: [rows]}``."""

    filters: tuple[Filter, ...] = ()
    order_by: tuple[Order, ...] = ()
    limit: int | None = None
    columns: tuple[str, ...] = ()
    keys: dict[str, dict[str, Any]] | None = field(default=None)

    @classmethod
    def _from_wire(cls, given: dict[str, Any]) -> ReadContext:
        """The context a call carries, as the host gives it to the function."""
        return cls(
            filters=tuple(Filter(f["column"], f["op"], f["value"]) for f in given["filters"]),
            order_by=tuple(
                Order(o["column"], o["descending"], o["nulls_first"]) for o in given["order_by"]
            ),
            limit=given["limit"],
            columns=tuple(given["columns"]),
            keys=given.get("keys"),
        )


# -- generated items (REQ-2267) ------------------------------------------------------------------
#
# A module's one ``@discover`` function, called when the code is read (never per query), returns a
# :class:`Discovered`: generated tables, queries and commands, each recorded as a hand-written
# ``@table``, ``@query`` or ``@command`` function is, and served by one handler per kind, a
# function of the module called with the item's name:
#
#     table_handler(name, inputs, context)   # inputs: a dict of the inputs given; a ReadContext
#     query_handler(name, arguments)         # arguments: a dict of the arguments given
#     command_handler(name, arguments)
#
# A row type, an inputs type and a parameters type are classes, as a hand-written function's are
# (a dataclass, a TypedDict, a Pydantic model), and may be made at discovery
# (``dataclasses.make_dataclass``).


@dataclass(frozen=True)
class DiscoveredTable:
    """A generated table: its ``row`` type, whose fields are its columns, and its ``inputs``
    type, whose fields are its inputs (None: it takes none). ``loader`` (REQ-2100): its handler
    is given a join's keys in its read context and answers each key's rows; ``loader_batch`` the
    largest batch it takes (it implies ``loader``). ``key`` (REQ-2192): the columns that identify
    a row, its primary key, in order (empty: it declares none)."""

    name: str
    row: type
    inputs: type | None = None
    description: str = ""
    loader: bool = False
    loader_batch: int | None = None
    key: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiscoveredQuery:
    """A generated query: the ``table`` whose rows it returns (generated or hand-written), and
    its ``parameters`` type, whose fields are its parameters (None: it takes none)."""

    name: str
    table: str
    parameters: type | None = None
    description: str = ""


@dataclass(frozen=True)
class DiscoveredCommand:
    """A generated command: its ``parameters`` type, and what it returns -- the rows of a
    ``table``, one value of the type ``returns``, or nothing when it names neither. ``binds``
    (REQ-2100): the writes it carries out, each ``(operation, table)`` -- ``insert``, ``update`` or
    ``delete`` and a table of the code's -- as a hand-written command's ``@insert <table>`` tag
    lines state them."""

    name: str
    parameters: type | None = None
    returns: Any = None
    table: str | None = None
    description: str = ""
    binds: Sequence[tuple[str, str]] = ()


@dataclass(frozen=True)
class DiscoveredRelationship:
    """A relationship between two of the code's tables (generated or hand-written): each row of
    ``source_table`` relates to the rows of ``target_table`` whose ``target_column`` equals its
    ``source_column``; ``cardinality`` is ``many-to-one``, ``one-to-many`` or ``one-to-one``, as
    seen from the source table. ``name`` names it among the code's relationships. Both columns
    None (REQ-2192): the code knows the two tables are related but not on which columns (an OData
    navigation property with no referential constraint); it is offered as a relationship
    candidate for the steward to supply the columns, and never written as a relationship."""

    name: str
    source_table: str
    source_column: str | None
    target_table: str
    target_column: str | None
    cardinality: str = "many-to-one"
    description: str = ""


@dataclass(frozen=True)
class Discovered:
    """What ``@discover`` returns: its generated items, the relationships between its tables, and
    the handler of each kind it generates."""

    tables: Sequence[DiscoveredTable] = ()
    queries: Sequence[DiscoveredQuery] = ()
    commands: Sequence[DiscoveredCommand] = ()
    relationships: Sequence[DiscoveredRelationship] = ()
    table_handler: Callable[..., Any] | None = None
    query_handler: Callable[..., Any] | None = None
    command_handler: Callable[..., Any] | None = None
