# Copyright (c) 2026 Kenneth Stott
# Canary: 043d758a-1407-4ab5-bce9-2767d3f0b39a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The host a Python source's worker runs (REQ-1993): the protocol of every code source
(provisa/codesource/worker.py), in Python.

    <python> host.py <socket path | fd:N[,M...]> <code directory> <entry module>

It imports the entry module (which imports nothing of Provisa's), connects to the socket
``PROVISA_HOST_CONNECTIONS`` times (or takes the connections it inherited, already connected),
says on each which functions it has, and serves every connection's calls until one closes, when
it exits: each of Provisa's concurrent calls has a connection of its own, so one call's slow
reader holds back no other. A coroutine function is awaited; a generator or an async generator
is iterated; any other function runs on a thread, so a slow one holds no other call. A table's
rows go in batches of 1000 -- a generator's pulled a batch per thread hop -- a stream's each as
it is yielded. A row is a dict, a dataclass, a NamedTuple, a Pydantic model or an object with
annotated fields; a function may also return or yield Arrow (a Table, a RecordBatch or a
RecordBatchReader), sent as it is, cast to the call's schema. The warnings a call took
(provisa_services.warn, REQ-2267) are sent after its rows, each a ``warning`` message, before its
end.

Rows go as Arrow IPC batches against the schema the call gives (REQ-2098,
provisa/codesource/arrow_rows.py): a field Arrow has no exact form for (a ``numeric``, a ``json``
value) is text, named so in its metadata. Its one import beside the standard library is pyarrow:
the pinned copy Provisa gives the local worker (``PROVISA_HOST_LIB``, put after the code's own
paths, so code that installs its own pyarrow keeps it), or the one in a remote host's image.
"""

# Requirements: REQ-1993, REQ-2098, REQ-2267
from __future__ import annotations

import asyncio
import dataclasses
import datetime
import decimal
import enum
import importlib
import importlib.util
import inspect
import itertools
import json
import os
import socket
import struct
import sys
import time
import traceback
import typing
from pathlib import Path

BATCH = 1000
#: The protocol this host speaks (provisa/codesource/worker.py PROTOCOL).
PROTOCOL = 5
_EXACT = 2**53 - 1
_HEAD = struct.Struct(">I")
_ID = struct.Struct(">Q")
_IR_KEY = b"provisa.ir"
#: REQ-2100: the field a loader call's row carries its key in.
_KEY = "$key"
#: An argument the read does not give: left out of the call, so the function's default applies.
_ABSENT = object()
#: How many connections the host makes to a socket path (provisa/codesource/worker.py).
CONNECTIONS_ENV = "PROVISA_HOST_CONNECTIONS"
#: REQ-2133: the function of the entry module that runs a preflight check. Only the module Provisa
#: serves preflights with has it; any other code's host answers a preflight call with an error.
PREFLIGHT = "_provisa_preflight"
#: Put on a preflight's queue of pulled batches when Provisa cancels the call.
_STOPPED = object()
#: REQ-2267: each item the code's @discover generated, by name, with the handler function that
#: serves it, as JSON (provisa/codesource/worker.py DISCOVERED_ENV): given to every host.
DISCOVERED_ENV = "PROVISA_DISCOVERED"


def _is_model(value: typing.Any) -> bool:
    """Whether ``value`` is a Pydantic (v2) model instance; pydantic is the code's, never imported
    here."""
    return isinstance(getattr(type(value), "__pydantic_fields__", None), dict) and not isinstance(
        value, type
    )


def to_wire(value: typing.Any) -> typing.Any:  # a value the code returned: any shape
    """``value`` as the wire carries it."""
    if value is None or isinstance(value, (bool, str, float)):
        return value
    if isinstance(value, int):
        return value if -_EXACT <= value <= _EXACT else {"$bigint": str(value)}
    if isinstance(value, decimal.Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, datetime.datetime):
        return {"$date": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"$day": value.isoformat()}
    if isinstance(value, enum.Enum):
        return to_wire(value.value)
    if isinstance(value, dict):
        return {str(k): to_wire(v) for k, v in value.items()}
    if _is_model(value):
        return to_wire(value.model_dump(by_alias=True))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_wire(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, tuple) and hasattr(value, "_asdict"):
        return to_wire(typing.cast(typing.Any, value)._asdict())
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_wire(v) for v in value]
    annotations = getattr(type(value), "__annotations__", None)
    if annotations:
        return {name: to_wire(getattr(value, name, None)) for name in annotations}
    raise TypeError(f"a {type(value).__name__} has no form a row or a value can take")


def from_wire(value: typing.Any) -> typing.Any:  # a decoded JSON value: any shape
    if isinstance(value, list):
        return [from_wire(v) for v in value]
    if isinstance(value, dict):
        if len(value) == 1:
            if "$date" in value:
                return datetime.datetime.fromisoformat(value["$date"].replace("Z", "+00:00"))
            if "$day" in value:
                return datetime.date.fromisoformat(value["$day"])
            if "$bigint" in value:
                return int(value["$bigint"])
            if "$decimal" in value:
                return decimal.Decimal(value["$decimal"])
            if value.get("$absent") is True:
                return _ABSENT
        return {k: from_wire(v) for k, v in value.items()}
    return value


def exported(module: typing.Any) -> list[str]:  # a module object
    """The module's public functions that are the code's own (the reader's rule)."""
    package = module.__name__.split(".")[0]
    names = getattr(module, "__all__", None) or [n for n in vars(module) if not n.startswith("_")]
    return [
        n
        for n in names
        if inspect.isfunction(getattr(module, n, None))
        and (getattr(module, n).__module__ or "").split(".")[0] == package
    ]


def _call_arguments(args: list, names: list[str]) -> tuple[list, dict]:
    """The call's positional arguments up to the first absent one, and every given one after it
    by its name: an absent one is left out, so its default applies."""
    if _ABSENT not in args:
        return args, {}
    first = args.index(_ABSENT)
    keywords = {
        name: value
        for name, value in zip(names[first:], args[first:], strict=True)
        if value is not _ABSENT
    }
    return args[:first], keywords


def _inputs_and_context(
    fn: typing.Callable, takes: list[str], args: list, names: list[str], context: typing.Any
) -> list:
    """REQ-2100: a @table or @stream function's arguments: its inputs, an instance of the class
    its first parameter is annotated with, made of the inputs the read gives (one it leaves out
    takes the class's default); then its read context, a ReadContext."""
    out: list = []
    if "inputs" in takes:
        first = next(iter(inspect.signature(fn).parameters))
        kind = typing.get_type_hints(fn)[first]
        given = {n: v for n, v in zip(names, args, strict=True) if v is not _ABSENT}
        out.append(kind(**given))
    if "context" in takes:
        out.append(sys.modules["provisa_services"].ReadContext._from_wire(context))
    return out


def _is_table_ref(hint: typing.Any) -> bool:
    origin = typing.get_origin(hint)
    return getattr(origin, "__module__", "") == "provisa_services" and (
        origin.__name__ == "TableRef"
    )


def _with_table_refs(fn: typing.Callable, args: list, keywords: dict) -> tuple[list, dict]:
    """REQ-2226: each argument of a parameter annotated ``TableRef[Row]``, as the TableRef."""
    hints = typing.get_type_hints(fn)
    tables = {n for n in inspect.signature(fn).parameters if _is_table_ref(hints.get(n))}
    if not tables:
        return args, keywords
    services = sys.modules["provisa_services"]

    def made(name: str, value: typing.Any) -> typing.Any:
        if name not in tables:
            return value
        # REQ-2270: given over pgwire or over Arrow Flight SQL, never both (table_reads).
        connection, over_flight = value.get("connection"), value.get("flight")
        return services.TableRef(
            value["ref"],
            tuple(value["columns"]),
            None if connection is None else services.TableConnection(**connection),
            value["sql"],
            None if over_flight is None else services.TableFlight(**over_flight),
        )

    names = list(inspect.signature(fn).parameters)
    return (
        [made(n, v) for n, v in zip(names, args, strict=False)],
        {n: made(n, v) for n, v in keywords.items()},
    )


def _arrow() -> typing.Any:  # the pyarrow module
    lib = os.environ.get("PROVISA_HOST_LIB")
    # Set for the local worker only (python/source.py): a remote host's image installs pyarrow
    # into its interpreter, where the import finds it without a path of its own.
    if lib and lib not in sys.path:
        sys.path.append(lib)
    return importlib.import_module("pyarrow")


def _plain(value: typing.Any) -> typing.Any:  # a row or a field of one, as the code made it
    """A record (a dataclass, a NamedTuple, a Pydantic model, an annotated object) as a dict; an
    enum as its value."""
    if isinstance(value, enum.Enum):
        return value.value
    if _is_model(value):
        # By alias: the reader names a model's columns by the alias it is sent under.
        return value.model_dump(by_alias=True)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    if isinstance(value, tuple) and hasattr(value, "_asdict"):
        return typing.cast(typing.Any, value)._asdict()
    if isinstance(value, (dict, list, tuple, set, frozenset, str, bytes, int, float, bool)):
        return value
    if value is None or isinstance(value, (datetime.date, decimal.Decimal)):
        return value
    annotations = getattr(type(value), "__annotations__", None)
    if annotations:
        return {name: getattr(value, name, None) for name in annotations}
    return value


def _for_field(value: typing.Any, field: typing.Any) -> typing.Any:  # a value; a pyarrow Field
    """``value`` in the form ``field`` takes it."""
    pa = _arrow()
    if value is None:
        return None
    ir = (field.metadata or {}).get(_IR_KEY)
    if ir == b"json":
        return json.dumps(to_wire(value), separators=(",", ":"))
    if ir == b"numeric":
        return str(value)
    value = _plain(value)
    kind = field.type
    if pa.types.is_struct(kind):
        return {
            kind.field(i).name: _for_field(value.get(kind.field(i).name), kind.field(i))
            for i in range(kind.num_fields)
        }
    if pa.types.is_list(kind):
        return [_for_field(v, kind.value_field) for v in value]
    return value


def _taken_warnings() -> list[dict]:
    """REQ-2267: the warnings the call this task serves took (provisa_services.warn), in order.
    Code that never imported Provisa's services module took none: a warning is taken through it
    alone."""
    services = sys.modules.get("provisa_services")
    if services is None:
        return []
    return services._taken()


def _bind_call(call_id: int, traceparent: str | None) -> None:
    """REQ-2106: the call this task serves, for Provisa's services (provisa_services, on the path
    beside this host), and the request's trace for the code's own OpenTelemetry, when it has it.
    Bound in the call's task, so a thread the call runs code on carries it too."""
    services = sys.modules.get("provisa_services")
    if services is not None:
        services._bind(call_id, traceparent)
    if traceparent:
        try:
            from opentelemetry import context, propagate
        except ImportError:
            return  # the code does not trace itself: there is no trace of its own to join
        context.attach(propagate.extract({"traceparent": traceparent}))


def discovered_handlers() -> dict[str, str]:
    """REQ-2267: the generated items' handlers, by item name, as the host is given them."""
    return json.loads(os.environ[DISCOVERED_ENV])


def offered(module: typing.Any, discovered: dict[str, str]) -> list[str]:
    """What the hello offers (REQ-2267): the code's own functions but the handlers, which are
    called only for the items they serve, and every generated item."""
    handlers = set(discovered.values())
    return [n for n in exported(module) if n not in handlers] + list(discovered)


def _handler_arguments(
    name: str, takes: list[str] | None, args: list, names: list[str], context: typing.Any
) -> list:
    """REQ-2267: a handler's arguments for the generated item ``name``: a table handler's
    ``(name, inputs, context)``, ``inputs`` a dict of the inputs the read gives and ``context`` a
    ReadContext; a query or command handler's ``(name, arguments)``, a dict of those given."""
    given = {n: v for n, v in zip(names, args, strict=True) if v is not _ABSENT}
    if takes is None:
        return [name, given]
    return [name, given, sys.modules["provisa_services"].ReadContext._from_wire(context)]


class Host:
    def __init__(
        self, module: typing.Any, writer: asyncio.StreamWriter, discovered: dict[str, str]
    ) -> None:
        self.module = module
        self.writer = writer
        #: REQ-2267: each generated item's handler, by item name.
        self.discovered = discovered
        self.running: dict[int, asyncio.Task] = {}
        #: Each call's credit (REQ-2100): how many more rows frames it may send before its
        #: reader takes one.
        self.credits: dict[int, asyncio.Semaphore] = {}
        #: REQ-2133: each preflight call's answers to its pulls, as Provisa sends them.
        self.pulled: dict[int, asyncio.Queue] = {}

    async def preflight(self, call_id: int, message: dict) -> None:
        """REQ-2133: run a preflight check, its text in the call. The check runs on a thread; each
        batch it reads of an input is pulled from Provisa as it reads it, and its answer (the
        verdict, or what it raised, and its warnings) is the call's value."""
        started = time.process_time()
        _bind_call(call_id, message.get("traceparent"))
        loop = asyncio.get_running_loop()

        async def ask(name: str) -> typing.Any:
            waiting = self.pulled.get(call_id)
            if waiting is None:
                return _STOPPED
            await self.send({"op": "pull", "id": call_id, "input": name})
            return await waiting.get()

        def pull(name: str) -> bytes | None:
            """The next batch of the input ``name`` (an Arrow IPC stream), None at its end."""
            got = asyncio.run_coroutine_threadsafe(ask(name), loop).result()
            if got is _STOPPED:
                raise RuntimeError("the preflight was cancelled")
            return got

        try:
            run = getattr(self.module, PREFLIGHT, None)
            if run is None:
                raise LookupError("this host serves no preflight")
            value = await asyncio.to_thread(
                run,
                message["source"],
                from_wire(message["ctx"]),
                message["inputs"],
                message["whole"],
                pull,
                _arrow(),
            )
            await self.send({"op": "value", "id": call_id, "value": to_wire(value)})
            cpu_ms = round((time.process_time() - started) * 1000, 3)
            await self.send({"op": "end", "id": call_id, "cpu_ms": cpu_ms})
        except asyncio.CancelledError:
            pass  # Provisa stopped the call and is no longer waiting for it
        except BaseException as exc:  # noqa: BLE001 -- the host's own failure, sent back by name
            await self.send(
                {
                    "op": "error",
                    "id": call_id,
                    "message": f"{type(exc).__name__}: {exc}",
                    "stack": "".join(traceback.format_exception(exc)),
                }
            )
        finally:
            self.running.pop(call_id, None)
            self.pulled.pop(call_id, None)

    async def send(self, message: dict) -> None:
        body = b"J" + json.dumps(message, separators=(",", ":")).encode()
        self.writer.write(_HEAD.pack(len(body)) + body)
        await self.writer.drain()

    async def send_rows(self, call_id: int, rows: list, schema: typing.Any) -> None:
        """``rows`` as one Arrow IPC frame, against ``schema`` (a pyarrow Schema)."""
        pa = _arrow()
        fields = [schema.field(i) for i in range(len(schema))]
        values = []
        for row in rows:
            plain = _plain(row)
            if not isinstance(plain, dict):
                raise TypeError(f"a {type(row).__name__} is not a row")
            values.append({f.name: _for_field(plain.get(f.name), f) for f in fields})
        await self.send_batch(call_id, pa.RecordBatch.from_pylist(values, schema=schema))

    async def send_batch(self, call_id: int, batch: typing.Any) -> None:  # a pyarrow RecordBatch
        """One Arrow IPC frame of ``batch``, already in the call's schema, once the call has a
        credit for it: the function is pulled no further than its reader's window ahead."""
        await self.credits[call_id].acquire()
        pa = _arrow()
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, batch.schema) as stream:
            stream.write_batch(batch)
        body = b"A" + _ID.pack(call_id) + sink.getvalue().to_pybytes()
        self.writer.write(_HEAD.pack(len(body)) + body)
        await self.writer.drain()

    async def send_arrow(self, call_id: int, value: typing.Any, schema: typing.Any) -> None:
        """Arrow the code made (a Table, a RecordBatch or a RecordBatchReader), each of its
        batches sent as it is, its columns the schema's, by name, cast to the schema's types."""
        pa = _arrow()
        batches = value if isinstance(value, pa.RecordBatchReader) else [value]
        for part in batches:
            table = pa.Table.from_batches([part]) if isinstance(part, pa.RecordBatch) else part
            missing = [n for n in schema.names if n not in table.column_names]
            if missing:
                raise TypeError(f"the Arrow rows have no column {missing[0]}")
            for batch in table.select(schema.names).cast(schema).to_batches():
                await self.send_batch(call_id, batch)

    async def serve(
        self,
        call_id: int,
        name: str,
        kind: str,
        calls: typing.Sequence[tuple[typing.Any, typing.Any, typing.Any]],
        schema: str | None,
        traceparent: str | None = None,
        keyed: bool = False,
        takes: list[str] | None = None,
        context: dict | None = None,
    ) -> None:
        """Run the call: the function once for each of ``calls`` (its arguments and their names),
        in order, every set's rows sent under ``call_id`` and one end after the last (REQ-2099:
        one round trip for every argument set a join feeds the table). ``keyed`` (REQ-2100): a
        call with a loader, answered with each key's rows, each row sent with its ``$key``.
        ``takes`` (REQ-2100): what a @table or @stream function takes -- its ``inputs`` object,
        made of the arguments, and its read ``context`` -- in order; None for a command's or a
        @columns function's own arguments."""
        started = time.process_time()
        _bind_call(call_id, traceparent)
        try:
            handler = self.discovered.get(name)
            if handler is not None:
                # REQ-2267: a generated item, served by its kind's handler, called with its name.
                fn = getattr(self.module, handler)
            else:
                fn = getattr(self.module, name, None)
                if not inspect.isfunction(fn) or name not in exported(self.module):
                    raise LookupError(f"the code has no function {name}")
            rows_schema = None
            if schema is not None:
                import base64

                pa = _arrow()
                rows_schema = pa.ipc.open_stream(pa.py_buffer(base64.b64decode(schema))).schema
            for args, names, own in calls:
                if handler is not None:
                    read = own if own is not None else context
                    positional = _handler_arguments(
                        name, takes, from_wire(args), names, from_wire(read)
                    )
                    keywords = {}
                elif takes is None:
                    positional, keywords = _call_arguments(from_wire(args), names)
                else:
                    # A call's own context (a loader's batch of keys), else the read's.
                    read = own if own is not None else context
                    positional = _inputs_and_context(
                        fn, takes, from_wire(args), names, from_wire(read)
                    )
                    keywords = {}
                if keyed:
                    await self._run_keyed(call_id, fn, positional, keywords, rows_schema)
                else:
                    await self._run(call_id, fn, kind, positional, keywords, rows_schema)
            # REQ-2267: what the call's answer carries, each warning the code took, before its end.
            for warning in _taken_warnings():
                await self.send({"op": "warning", "id": call_id, **warning})
            # REQ-2106: the CPU the call took in this process (every thread of it).
            cpu_ms = round((time.process_time() - started) * 1000, 3)
            await self.send({"op": "end", "id": call_id, "cpu_ms": cpu_ms})
        except asyncio.CancelledError:
            pass  # Provisa stopped the call and is no longer waiting for it
        except BaseException as exc:  # noqa: BLE001 -- the code's own failure, sent back by name
            await self.send(
                {
                    "op": "error",
                    "id": call_id,
                    "message": f"{type(exc).__name__}: {exc}",
                    "stack": "".join(traceback.format_exception(exc)),
                }
            )
        finally:
            self.running.pop(call_id, None)
            self.credits.pop(call_id, None)

    async def _run(
        self,
        call_id: int,
        fn: typing.Callable,
        kind: str,
        args: list,
        keywords: dict,
        schema: typing.Any,  # the rows' pyarrow Schema; None for a single value
    ) -> None:
        if kind == "command":
            args, keywords = _with_table_refs(fn, args, keywords)
        if inspect.isasyncgenfunction(fn) or inspect.isgeneratorfunction(fn):
            result = fn(*args, **keywords)
        elif inspect.iscoroutinefunction(fn):
            result = await fn(*args, **keywords)
        else:
            result = await asyncio.to_thread(fn, *args, **keywords)
        if schema is None:
            # A single value, or a command whose result is not rows: its JSON value message.
            await self.send({"op": "value", "id": call_id, "value": to_wire(result)})
        elif _is_arrow(result):
            await self.send_arrow(call_id, result, schema)
        elif hasattr(result, "__aiter__"):
            await self._rows(call_id, kind, self._async_rows(result), schema)
        elif isinstance(result, (list, tuple)) and not hasattr(result, "_asdict"):
            for at in range(0, len(result), BATCH):
                await self.send_rows(call_id, list(result[at : at + BATCH]), schema)
        elif inspect.isgenerator(result) or (
            hasattr(result, "__iter__") and not isinstance(result, dict)
        ):
            # A table's rows pulled a batch per thread hop; a stream's each as it comes.
            chunk = 1 if kind == "stream" else BATCH
            await self._rows(call_id, kind, self._sync_rows(iter(result), chunk), schema)
        else:
            raise TypeError(f"a {type(result).__name__} is not a collection of rows")

    async def _run_keyed(
        self, call_id: int, fn: typing.Callable, args: list, keywords: dict, schema: typing.Any
    ) -> None:
        """REQ-2100: a loader call. The function answers with a hash of the keys it was given to
        each key's rows; every row is sent with its key as ``$key``."""
        if inspect.iscoroutinefunction(fn):
            result = await fn(*args, **keywords)
        else:
            result = await asyncio.to_thread(fn, *args, **keywords)
        if not isinstance(result, dict):
            raise TypeError(
                f"a loader call is answered with a hash of each key's rows, not a "
                f"{type(result).__name__}"
            )
        for key, rows in result.items():
            if isinstance(rows, dict) or not hasattr(rows, "__iter__"):
                raise TypeError(
                    f"key {key}: its rows are a collection, not a {type(rows).__name__}"
                )
            tagged = [{**_plain(row), _KEY: key} for row in rows]
            for at in range(0, len(tagged), BATCH):
                await self.send_rows(call_id, tagged[at : at + BATCH], schema)

    @staticmethod
    async def _async_rows(rows: typing.AsyncIterator) -> typing.AsyncIterator:
        try:
            async for row in rows:
                yield [row]
        finally:
            close = getattr(rows, "aclose", None)
            if close is not None:
                await close()

    @staticmethod
    async def _sync_rows(rows: typing.Iterator, chunk: int) -> typing.AsyncIterator:
        # Up to ``chunk`` steps per thread hop: a generator that blocks between rows holds no
        # other call, and a fast one pays one hop per batch, not per row.
        def pull() -> list:
            return list(itertools.islice(rows, chunk))

        try:
            while taken := await asyncio.to_thread(pull):
                yield taken
        finally:
            close = getattr(rows, "close", None)
            if close is not None:
                close()

    async def _rows(
        self, call_id: int, kind: str, chunks: typing.AsyncIterator, schema: typing.Any
    ) -> None:
        batch: list = []
        async for chunk in chunks:
            for row in chunk:
                if _is_arrow(row):
                    if batch:
                        await self.send_rows(call_id, batch, schema)
                        batch = []
                    await self.send_arrow(call_id, row, schema)
                elif kind == "stream":
                    await self.send_rows(call_id, [row], schema)  # a stream's row goes as it comes
                else:
                    batch.append(row)
                    if len(batch) >= BATCH:
                        await self.send_rows(call_id, batch, schema)
                        batch = []
        if batch:
            await self.send_rows(call_id, batch, schema)


def _is_arrow(value: typing.Any) -> bool:
    """Whether ``value`` is Arrow the code made: a Table, a RecordBatch or a RecordBatchReader."""
    pa = sys.modules.get("pyarrow")
    return pa is not None and isinstance(value, (pa.Table, pa.RecordBatch, pa.RecordBatchReader))


async def run(address: str, code: str, entry: str) -> None:
    module = load(code, entry)
    discovered = discovered_handlers()
    if address.startswith("fd:"):
        # The Linux sandbox refuses the host any new socket but TCP: Provisa hands it these.
        socks = [socket.socket(fileno=int(fd)) for fd in address[3:].split(",")]
    else:
        socks = []
        for _ in range(int(os.environ[CONNECTIONS_ENV])):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(address)
            socks.append(sock)
    served = []
    for sock in socks:
        reader, writer = await asyncio.open_connection(sock=sock)
        served.append(asyncio.create_task(serve(module, reader, writer, discovered)))
    # One connection closing is Provisa stopping the worker: the others' calls end with it.
    done, pending = await asyncio.wait(served, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    for task in done:
        task.result()  # a refusal is raised by name


def load(code: str, entry: str) -> typing.Any:  # the code's entry module
    sys.path.insert(0, code)
    # REQ-2106: Provisa's services module, always present: services/ beside this host, here and in
    # a built image alike. The host runs isolated (-I), so it is put on the path here.
    sys.path.insert(1, str(Path(__file__).resolve().parent / "services"))
    # REQ-2267: a built-in's code imports Provisa; its host is named where the running provisa
    # package is (provisa/codesource/builtin.py), ahead of site-packages so it is that provisa.
    # A user's code source names none: nothing of Provisa's is on its path.
    root = os.environ.get("PROVISA_PACKAGE_ROOT")
    if root is not None:
        sys.path.insert(2, root)
    importlib.import_module("provisa_services")
    return importlib.import_module(entry)


async def serve(
    module: typing.Any,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    discovered: dict[str, str],
) -> None:
    """Say hello on the connection and serve its calls until it closes: Provisa's, or in a built
    image its front end's (provisa/codehost/front.py, REQ-2100)."""
    host = Host(module, writer, discovered)
    await host.send(
        {
            "op": "hello",
            "protocol": PROTOCOL,
            "code_hash": os.environ["PROVISA_CODE_HASH"],
            "exports": offered(module, discovered),
        }
    )
    while True:
        try:
            head = await reader.readexactly(_HEAD.size)
            body = await reader.readexactly(_HEAD.unpack(head)[0])
        except (asyncio.IncompleteReadError, ConnectionError):
            for waiting in host.pulled.values():
                waiting.put_nowait(_STOPPED)
            for task in list(host.running.values()):
                task.cancel()
            return  # the socket closed: Provisa stopped the worker
        if body[:1] == b"A":
            # REQ-2133: rows Provisa sends: the batch a preflight call pulled.
            waiting = host.pulled.get(_ID.unpack(body[1 : 1 + _ID.size])[0])
            if waiting is not None:
                waiting.put_nowait(body[1 + _ID.size :])
            continue
        message = json.loads(body[1:])
        op = message["op"]
        if op == "refused":
            raise Refused(message["message"])
        if op == "ping":
            await host.send({"op": "pong", "id": message["id"]})
        elif op == "cancel":
            waiting = host.pulled.get(message["id"])
            if waiting is not None:
                waiting.put_nowait(_STOPPED)  # the check's thread stops at its next read
            task = host.running.get(message["id"])
            if task is not None:
                task.cancel()
        elif op == "drained":
            waiting = host.pulled.get(message["id"])
            if waiting is not None:
                waiting.put_nowait(None)
        elif op == "call" and message["kind"] == "preflight":
            host.pulled[message["id"]] = asyncio.Queue()
            host.running[message["id"]] = asyncio.create_task(
                host.preflight(message["id"], message)
            )
        elif op == "credit":
            # The call's reader took ``n`` of its rows frames: as many more may go.
            credits = host.credits.get(message["id"])
            if credits is not None:
                for _ in range(int(message["n"])):
                    credits.release()
        elif op == "call":
            # One argument set, or a table's several (REQ-2099: ``calls``), served in order.
            calls = (
                [(c["args"], c["names"], c.get("context")) for c in message["calls"]]
                if "calls" in message
                else [(message["args"], message["names"], None)]
            )
            host.credits[message["id"]] = asyncio.Semaphore(int(message["window"]))
            host.running[message["id"]] = asyncio.create_task(
                host.serve(
                    message["id"],
                    message["export"],
                    message["kind"],
                    calls,
                    message["schema"],
                    message.get("traceparent"),
                    bool(message.get("keyed")),
                    message.get("takes"),
                    message.get("context"),
                )
            )


class Refused(Exception):
    """Provisa refused this host: its protocol or its code is not the source's."""


def main(argv: list[str]) -> int:
    address, code, entry = argv
    # What the code prints goes to stderr, which Provisa keeps to name a crash.
    os.dup2(2, 1)
    try:
        asyncio.run(run(address, code, entry))
    except Refused as refused:
        sys.stderr.write(f"provisa refused this host: {refused}\n")
        return 2
    os._exit(0)  # threads still running a cancelled call do not hold the process open


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
