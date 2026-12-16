# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.http_graphql (rust/ops/http_graphql), the HTTP GraphQL adapter. All
# but Adapter are missing on Windows, where there is no listener for one to answer on.

from typing import Any, Literal, final

from provisa._encoders.audit import Queue
from provisa._encoders.bind import Template
from provisa._encoders.pgexec import Lender
from provisa._encoders.plans import Epochs
from provisa._encoders.redis import Store
from provisa._encoders.token import Principals

_Address = tuple[str, int]
_Headers = list[tuple[str, str]]

@final
class Field:
    """One root field of a kept read. ``open`` is its place in the document, ``"name":``;
    ``columns`` what ``json.graphql.encode_field`` takes; ``read`` each result column's type oid
    and its kind for the reader; ``to_one`` the JSON of the warning of each nested path that matched
    several rows for one parent; ``cut_at`` the row limit at which Python looks for another row;
    ``record`` the AuditRecord its own read is recorded with, None when nobody would read it."""

    def __new__(
        cls,
        open: bytes,
        template: Template,
        lender: Lender[Any],
        columns: list[Any],
        read: list[tuple[int, int]],
        *,
        kind: Literal["rows", "one", "aggregate"],
        limit: int | None,
        alias: str | None,
        to_one: dict[str, str],
        cut_at: int | None,
        record: object | None,
    ) -> Field: ...

@final
class Org:
    """One org's kept reads: at most ``entries`` in at most ``bytes``, the least recently used
    going first."""

    def __new__(cls, org_id: str, entries: int, bytes: int) -> Org: ...
    def publish(self, epochs: Epochs) -> None:
        """The versions in force from now on. A read kept under any other is served no more."""

    def holds(self, headers: _Headers, body: bytes, role: str | None) -> bool:
        """Whether the request of ``headers`` and ``body`` has a read here that can be served.
        ``role``: its principal's; None on a deployment with no authentication, where it is the
        one the request names."""

    def keep(
        self,
        adapter: Adapter,
        headers: _Headers,
        body: bytes,
        role: str | None,
        bound: list[str],
        fields: list[Field],
        *,
        epochs: Epochs,
        source_id: str,
        pool: str,
        role_limit_ms: int | None,
        record: object | None,
        queue: Queue,
        trace: object | None,
    ) -> bool:
        """Keep a read for this request and those that differ in the variables ``bound`` alone.
        ``record``: the AuditRecord of the whole request; ``trace``: what its server span is
        written from (``Adapter.take_traces``). False when ``epochs`` are no longer in force, or
        the request is one the adapter never reads."""

    def keep_cached(
        self,
        adapter: Adapter,
        headers: _Headers,
        body: bytes,
        role: str | None,
        answers: Store,
        entry: str,
        names: list[bytes],
        records: list[object | None],
        *,
        epochs: Epochs,
        role_limit_ms: int | None,
        record: object | None,
        queue: Queue,
        trace: object | None,
    ) -> bool:
        """Keep a read the response cache answers, for requests of this one's text and variables:
        ``answers`` holds it at ``entry`` (provisa/cache/parts.py), and Python answers while it
        does not. ``names`` and ``records``: each root field's ``"name":`` and AuditRecord, as
        ``Field``'s. The rest, and what is returned, as ``keep``'s."""

    def __len__(self) -> int: ...

@final
class Front:
    """Everything a request is served with, published whole. ``orgs``: each org served here, with
    the model stamp its runtime was loaded at. ``secured``: the kept principals, the control
    plane's connections and the authentication settings' generation; None when every caller is
    ``anonymous`` in ``home``. ``batch_rows``: the rows Python reads of a statement before it
    answers; nothing of an answer is sent before they are read. ``headers`` are an answer's after its Date, as they are sent, and
    ``origin_headers`` those for a page of another origin, before and after
    the origin itself. ``hit_headers``: the same two of an answer the response cache gave, with a
    further break where its age in seconds goes, ahead of the origin."""

    def __new__(
        cls,
        orgs: list[tuple[Org, int]],
        *,
        home: str,
        secured: tuple[Principals, Lender[Any], int] | None,
        anonymous: str,
        timeout_s: float,
        batch_rows: int,
        dated: bool,
        headers: bytes,
        origin_headers: tuple[bytes, bytes],
        hit_headers: tuple[tuple[bytes, bytes], tuple[bytes, bytes, bytes]],
        access_log: bool,
    ) -> Front: ...

@final
class Adapter:
    """One worker's adapter. ``secret`` begins the name of each failure it hands to Python."""

    def __new__(cls, secret: str) -> Adapter: ...
    def publish(self, front: Front | None) -> None:
        """What the next request is served with; None: every request is Python's."""

    def host(self, host: str, org: str | None) -> None:
        """The org a request's Host names by itself."""

    def expire(self) -> None:
        """End the statements in flight, as at their deadline: the server is stopping."""

    def take_failure(
        self, named: str
    ) -> (
        tuple[int, Literal["server", "deadline", "lost"], str, str, list[tuple[int, bytes]]] | None
    ):
        """The failure ``named`` names, once: the number of its root field, its kind, and for the
        source's own error its SQLSTATE, message and fields."""

    def take_returned(self, timeout_s: float) -> list[Any]:
        """The connections to give back to psycopg's pool, waiting at most ``timeout_s`` for
        one."""

    def take_log(self) -> list[tuple[str, int, int]]:
        """Each request answered since the last call: the client's address and port, the status."""

    def take_traces(
        self,
    ) -> list[
        tuple[
            Any,
            _Address,
            _Address,
            str | None,
            str | None,
            int,
            int,
            list[int],
            int,
            tuple[int, int] | None,
        ]
    ]:
        """Each request answered since the last call whose read was kept with a ``trace``: that,
        the client's and the server's addresses, the Host and User-Agent sent, when it began and
        how long it took in nanoseconds, how long each root field's read did, the rows its audit
        record counts, and for an answer the response cache gave how long finding it and writing
        it took, without the time it was being sent."""

    def take_cut(self) -> list[tuple[str, str]]:
        """Each root field whose rows failed part way since the last call, and why."""

    def take_egress(self) -> dict[str, int]:
        """The body bytes sent to each org's clients since the last call."""

    @property
    def served(self) -> int:
        """The requests answered here since the start."""

def bindable(text: str) -> bool:
    """Whether a kept read binds a variable whose JSON is ``text``, rather than being compiled
    for its value."""

def written(query: str) -> list[tuple[int, int]]:
    """Where each value written in ``query`` stands, in order: the start and the end of its text,
    in characters. The adapter reads the one numbered ``n`` as the variable named ``str(n)``
    (REQ-1877)."""
