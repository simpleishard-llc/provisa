# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.http_graphql (rust/ops/http_graphql), the HTTP adapter of GraphQL, SQL and Cypher.
# All but Adapter, Rates and Sessions are missing on Windows, where there is no listener for one to answer on.

from typing import Any, Literal, final

from provisa._encoders.audit import Queue
from provisa._encoders.bind import Template
from provisa._encoders.freshness import Rule, Table
from provisa._encoders.pgexec import Lender
from provisa._encoders.plans import Epochs
from provisa._encoders.redis import Store
from provisa._encoders.sqliteexec import File
from provisa._encoders.token import Planes, Principals, Watch

_Address = tuple[str, int]
_Headers = list[tuple[str, str]]
#: An answer's headers after its Date, as they are sent: each stretch of text, and in its place the
#: name of each value an answer has of its own.
_Parts = list[tuple[Literal["text", "length", "age", "warned", "origin"], bytes]]
#: To its own origin's client, and to a page of another.
_Written = tuple[_Parts, _Parts]
#: Its facts table, its key, the reader's rule, whether the read is load-protected, the store read,
#: and the parts of its old copy's warning.
_Replica = tuple[Table, list[str], Rule, bool, str, list[str]]
#: A stretch of a field's query stats as JSON has it, or the name of the value that stands there;
#: for ``joined``, the relationships whose rows it counts.
_StatsPiece = tuple[Literal["text", "elapsed", "elapsed whole", "rows", "joined"], str, list[str]]
#: A field's entries of the stats' sources, and its part of their diagram.
_FieldStats = tuple[list[_StatsPiece], list[_StatsPiece]]

@final
class Run:
    """What gives a kept statement's rows, whichever front writes them."""

    @staticmethod
    def lent(lender: Lender[Any]) -> Run:
        """On a connection ``lender`` lends: a PostgreSQL source's, or the PostgreSQL engine's."""

    @staticmethod
    def of_file(file: File) -> Run:
        """From a SQLite ``file``, which the adapter reads itself (REQ-2444); its statement is
        written with ``$1``, ``$2`` ... for its values. No Cypher or SPARQL answer is written of
        one (ValueError)."""

@final
class Field:
    """One root field of a kept read. ``open`` is its place in the document, ``"name":``;
    ``run`` what gives its rows (``kept_reads.run_of``);
    ``columns`` what ``json.graphql.encode_field`` takes; ``read`` each result column's type oid
    and its kind for the reader, None for a file's; ``to_one`` the JSON of the warning of each nested path that matched
    several rows for one parent; ``cut_at`` the row limit at which Python looks for another row;
    ``replicas`` the replicas its statement reads, each with what a request of it asks the replica
    facts and the warning of its old copy, cut where that says the time (REQ-2404);
    ``record`` the AuditRecord its own read is recorded with, None when nobody would read it;
    ``stats`` its part of the query stats, None for a role that may not be shown them."""

    def __new__(
        cls,
        open: bytes,
        template: Template,
        run: Run,
        columns: list[Any],
        read: list[tuple[int, int]] | None,
        *,
        kind: Literal["rows", "one", "aggregate"],
        limit: int | None,
        alias: str | None,
        to_one: dict[str, str],
        cut_at: int | None,
        replicas: list[_Replica],
        record: object | None,
        stats: _FieldStats | None,
    ) -> Field: ...
    @staticmethod
    def of_statement(
        open: bytes,
        template: Template,
        run: Run,
        columns: list[tuple[str, bool, bool]],
        read: list[tuple[int, int]],
        *,
        exact: bool,
        cut_at: int | None,
        replicas: list[_Replica],
        record: object | None,
    ) -> Field:
        """The rows of a SQL statement, as the data route's response writes them. ``columns``: each
        one's name, whether its values are written as integers, and whether as the JSON their text
        holds (REQ-1965); ``exact``: a decimal is the string of its digits (REQ-2171)."""

    @staticmethod
    def of_cypher(
        open: bytes,
        template: Template,
        run: Run,
        columns: list[tuple[str, str]],
        read: list[tuple[int, int]],
        *,
        exact: bool,
        numbers: Numbers,
        cut_at: int | None,
        list_limit: int | None,
        replicas: list[_Replica],
        record: object | None,
    ) -> Field | None:
        """The rows of a Cypher statement, as the graph route's response writes them, or None when
        a column is of a type only Python writes. ``columns``: each one's name and what it holds:
        ``value``, ``money``, ``numbers`` (nodes' ids), ``node``, ``edge``, ``path``, ``either``
        a node or a relationship, ``json`` (a value read from it) or ``properties``. ``numbers``: what each is registered by (REQ-394): an answer with
        one it does not hold is Python's, and so is one with a list of ``list_limit`` entries, which
        may have been cut (REQ-005)."""

    @staticmethod
    def of_sparql(
        template: Template,
        run: Run,
        form: Literal["SELECT", "ASK"],
        format: Literal["json", "xml", "csv", "tsv"],
        base: str,
        variables: list[str],
        columns: list[str],
        read: list[tuple[int, int]],
        *,
        cut_at: int | None,
        replicas: list[_Replica],
        record: object | None,
    ) -> Field | None:
        """The rows of a SPARQL SELECT or ASK, written in ``format`` as the endpoint writes them
        with rdflib, the whole document; or None when a column is of a type only Python reads.
        ``columns``: each one's name, a variable's or the column that says a row was cut."""

    @staticmethod
    def of_rest(
        template: Template,
        run: Run,
        columns: list[Any],
        read: list[tuple[int, int]],
        *,
        alias: str | None,
        to_one: dict[str, str],
        cut_at: int | None,
        list_limit: int | None,
        replicas: list[_Replica],
        record: object | None,
    ) -> Field:
        """The answer of a REST read of a table (REQ-222), all but its last brace: its rows, or the
        aggregate named ``alias``. ``list_limit``: as :meth:`of_cypher`'s. The rest as the
        constructor's."""

    @staticmethod
    def of_document(
        template: Template,
        run: Run,
        document: object,
        read: list[tuple[int, int]],
        *,
        to_one: dict[str, str],
        cut_at: int | None,
        list_limit: int | None,
        record: object | None,
    ) -> Field:
        """The whole answer of a JSON:API or OData read, written by ``document``
        (``provisa._encoders.json.Document``). The rest as :meth:`of_rest`'s."""

    @staticmethod
    def by_python(
        open: bytes,
        template: Template,
        line: Line,
        reader: object,
        *,
        list: bool,
        cut_at: int | None,
        replicas: list[_Replica],
        record: object | None,
        stats: _FieldStats | None,
    ) -> Field:
        """A root field whose statement the source's Python driver runs (REQ-2404): each run is
        taken from ``line`` by a thread of Python's, given ``reader`` (what runs the statement and
        writes the field's text). ``list``: its answer is a list of rows."""

@final
class Job:
    """One run of a statement, in the hands of the thread of Python's running it."""

    @property
    def reader(self) -> Any:
        """What runs the statement and writes the field's text, as ``Field.by_python`` was
        given it."""

    def values(self) -> list[Any]:
        """The statement's values, ``$1`` first, as the Python values the plan's own were."""

    @property
    def remaining_s(self) -> float:
        """The seconds left before the request's deadline."""

    @property
    def pool_wait_left_s(self) -> float:
        """The seconds left of its source's pool wait for a connection, which began as it was
        put in the line (REQ-2404)."""

    @property
    def pool_wait_s(self) -> float:
        """The whole of that wait: what the pool names to a borrower no connection was returned
        to."""

    def begin(self, deadline: Any) -> bool:
        """The run begins under ``deadline``, which is ended if the client leaves; False when it
        has already, and nothing is to be run."""

    def send(self, text: bytes, read: int) -> bool:
        """More of the field's text; ``read``: the rows the source has given so far. False when
        the request no longer waits for it."""

    def done(
        self, text: bytes, read: int, rows: int, warnings: list[str], joined: dict[str, int]
    ) -> bool:
        """The end of the field's text: the rows the source gave, those written, the JSON of each
        warning the answer must carry, and the rows written of each relationship."""

    def expired(self) -> bool:
        """The request's time ran out."""

    def refused(self, said: str) -> bool:
        """The encoder refuses the rows, in these words: as Python's own path refuses them."""

    def raised(self, said: str, error: BaseException) -> bool:
        """The driver or the encoder raised ``error``, which said ``said``: the request that
        waits for the run raises it; one that does not drops it."""

@final
class Line:
    """A source's statements as its Python driver runs them: the line the threads of Python's
    that run them take each run from."""

    def __new__(cls, adapter: Adapter, wait_s: float) -> Line:
        """``wait_s``: how long the source's pool has a borrower wait for a connection, which is
        as long as a run waits to be taken: one not taken by then is answered as that borrower
        is (``reader.no_connection(wait_s)``)."""

    def take(self, timeout_s: float) -> Job | None:
        """The next run, waiting at most ``timeout_s`` for one; None when there is none, or the
        line is closed. A run whose request no longer waits for it to be taken is not given."""

    def close(self) -> None:
        """Runs nothing more: each run still waiting is Python's, as its request is."""

    @property
    def closed(self) -> bool: ...

@final
class Numbers:
    """The numbers an org's nodes and relationships are registered by (REQ-394), as Python has read
    them: at most 100,000 of each, learned again past that."""

    def __new__(cls) -> Numbers: ...
    def learn(self, nodes: dict[str, int], edges: dict[str, int]) -> None:
        """Holds each one's number, by its identity."""

@final
class Sessions:
    """The graph sessions that hold nothing (REQ-2176), as this worker's copies of them say."""

    def __new__(cls) -> Sessions: ...
    def empty(self, schema: str, user_id: str, until: float) -> None:
        """``user_id``'s session in the org ``schema`` holds nothing; its last-use mark is fresh
        ``until``, in seconds since 1970, and past that it is Python's to read."""

    def forget(self, schema: str, user_id: str) -> None:
        """Nothing is known of that session."""

    def clear(self) -> None:
        """Nor of any."""

@final
class Org:
    """One org's kept reads: at most ``entries`` in at most ``bytes``, the least recently used
    going first."""

    def __new__(cls, org_id: str, entries: int, bytes: int) -> Org: ...
    def publish(self, epochs: Epochs) -> None:
        """The versions in force from now on. A read kept under any other is served no more."""

    def end_sources(self, source_ids: list[str]) -> None:
        """What decided the reads run on ``source_ids`` has changed: they are served no more."""

    def end_tables(self, table_ids: list[int]) -> None:
        """The rows held hot of ``table_ids`` for every read have changed: the reads of them, those
        the response cache answers among them, are served no more (REQ-2404)."""

    def holds(
        self, scheme: str, path: str, headers: _Headers, body: bytes, role: str | None
    ) -> bool:
        """Whether the ``POST`` to ``path`` of ``headers`` and ``body`` has a read here that can be
        served.
        ``role``: its principal's; None on a deployment with no authentication, where it is the
        one the request names."""

    def keep(
        self,
        adapter: Adapter,
        scheme: str,
        path: str,
        headers: _Headers,
        body: bytes,
        role: str | None,
        bound: list[str],
        fields: list[Field],
        *,
        statement: tuple[bytes, list[tuple[str, str]], bool, bytes] | None = None,
        session: tuple[Sessions, str] | None = None,
        epochs: Epochs,
        tables: list[int],
        source_id: str,
        pool: str,
        valid_until: float | None,
        role_limit_ms: int | None,
        rate: tuple[str, int] | None,
        record: object | None,
        queue: Queue,
        trace: object | None,
    ) -> bool:
        """Keep a read for this request and those that differ in the variables ``bound`` alone (a
        SQL request's: its placeholders', ``$1`` on). ``statement``: of a SQL or Cypher read, whose
        one field is its statement and whose ``open`` is all of the document before the rows: what
        follows them but its last brace; the role's own value of each session variable the
        statement reads, for a caller whose session holds none; whether the document says its
        warnings; and its end, written after the rows and the tail (a SPARQL answer's is its
        field's own). ``path``: the request's target, a ``GET``'s query string with it. ``session``: of a Cypher read, served only to a caller whose graph session, kept
        in that org schema, is known to hold nothing.
        ``tables``: the registered tables and views it reads, whose hot rows' change ends it
        (:meth:`end_tables`).
        ``valid_until``: seconds since the epoch at which it is served no more (None: never).
        ``record``: the AuditRecord of the whole request; ``trace``: what its server span is
        written from (``Adapter.take_traces``). False when ``epochs`` are no longer in force, or
        the request is one the adapter never reads."""

    def keep_cached(
        self,
        adapter: Adapter,
        scheme: str,
        path: str,
        headers: _Headers,
        body: bytes,
        role: str | None,
        answers: Store,
        entry: str,
        names: list[bytes],
        records: list[object | None],
        *,
        stats: bool,
        epochs: Epochs,
        tables: list[int],
        role_limit_ms: int | None,
        rate: tuple[str, int] | None,
        record: object | None,
        queue: Queue,
        trace: object | None,
    ) -> bool:
        """Keep a read the response cache answers, for requests of this one's text and variables:
        ``answers`` holds it at ``entry`` (provisa/cache/parts.py), and Python answers while it
        does not. ``names`` and ``records``: each root field's ``"name":`` and AuditRecord, as
        ``Field``'s; ``stats``: whether the role may be shown the query stats. The rest, and what
        is returned, as ``keep``'s."""

    def keep_encoded(
        self,
        adapter: Adapter,
        scheme: str,
        path: str,
        headers: _Headers,
        body: bytes,
        role: str | None,
        answers: Store,
        entry: str,
        field: str,
        *,
        around: list[bytes],
        session: tuple[Sessions, str] | None = None,
        epochs: Epochs,
        tables: list[int],
        role_limit_ms: int | None,
        rate: tuple[str, int] | None,
        record: object | None,
        queue: Queue,
        trace: object | None,
    ) -> bool:
        """``keep_cached`` for a SQL or Cypher read: its answer is the one kept encoded as ``field``
        beside ``entry`` (provisa/cache/encoded.py), with the fact ``rows``; ``around``: what of the
        document stands before each of its parts, and after the last. ``session``: as ``keep``'s."""

    def __len__(self) -> int: ...

@final
class Rates:
    """Where this worker counts each role's requests a second (REQ-369, REQ-2404): Python's
    middleware and the adapter in one count, saved to the shared store in the background."""

    def __init__(self) -> None: ...
    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        """Admits one request of ``key`` when fewer than ``limit`` were within ``window_s``:
        whether it was, and when it was not the seconds until there is room. Raises RuntimeError
        when the system clock reads before 1970."""
    def take(
        self,
    ) -> tuple[float, list[tuple[str, float, list[tuple[float, int]], list[tuple[float, int]]]]]:
        """The time it was taken at, and each bucket asked of lately: its key, its window, the
        requests admitted here that the shared store has not confirmed, and those it is to let
        go (refunded), each as its time and its number. Nothing is given up until ``settle``."""
    def settle(
        self, key: str, saved: list[int], removed: list[int], total: int, oldest: float | None
    ) -> None:
        """The shared store was given the requests numbered ``saved``, let go those numbered
        ``removed``, and then held ``total`` requests of ``key`` within its window, the oldest at
        ``oldest``."""

@final
class Answers:
    """How one front's requests are answered: the seconds each may take, and the headers of its
    answers, of one the response cache gave, and of one that says something of itself. An answer whose headers state its ``length`` goes whole behind it; any
    other goes in chunks."""

    def __new__(
        cls, *, timeout_s: float, headers: _Written, hit: _Written, warned: _Written
    ) -> Answers: ...

class Front:
    """Everything a request is served with, published whole. ``orgs``: each org served here, with
    the model stamp its runtime was loaded at. ``secured``: the kept principals, the access stamps
    this worker reads and the authentication settings' generation; None when every caller is
    ``anonymous`` in ``home``. ``batch_rows``: the rows Python reads of a statement before it
    answers; nothing of an answer is sent before they are read. ``graphql``, ``sql`` and
    ``cypher``: how the requests to ``/data/graphql``, ``/data/sql`` and ``/data/cypher`` are
    answered; ``sparql``: those to ``/data/sparql``, in each form of answer (JSON, XML, CSV,
    TSV); ``rest``: those of a table under ``/data/rest``;
        ``jsonapi`` and ``odata``: those under ``/data/jsonapi`` and ``/data/odata``."""

    def __new__(
        cls,
        orgs: list[tuple[Org, int]],
        *,
        home: str,
        secured: tuple[Principals, Watch, int] | None,
        anonymous: str,
        graphql: Answers,
        sql: Answers,
        cypher: Answers,
        sparql: list[Answers],
        rest: Answers,
        jsonapi: Answers,
        odata: Answers,
        batch_rows: int,
        dated: bool,
        access_log: bool,
        rates: Rates,
    ) -> Front: ...

@final
class Opening:
    """A connection a read waits for in its lender's line, that psycopg's pool is to open."""

    @property
    def lender(self) -> Lender[Any]:
        """Who is to lend it, once it is given one (``give_back``)."""

    def failed(self, said: str, error: BaseException) -> bool:
        """None was opened: the read raises ``error``, as Python's own does. False when it waits no
        more, and nobody is told."""

class Adapter:
    """One worker's adapter. ``secret`` begins the name of each failure it hands to Python."""

    def __new__(cls, secret: str) -> Adapter: ...
    def publish(self, front: Front | None) -> None:
        """What the next request is served with; None: every request is Python's."""

    def host(self, host: str, org: str | None) -> None:
        """The org a request's Host names by itself."""

    def expire(self) -> None:
        """End the statements in flight, as at their deadline: the server is stopping."""

    def under(self, number: int) -> None:
        """The model in force is the one numbered ``number`` (``model_epochs.current``); 0: no
        connection's socket stays lent (:meth:`BoltGrants.serve`). Once this returns, no message
        that comes on one is answered under another."""

    @property
    def lent(self) -> int:
        """The RUNs answered while their connections' sockets were lent, since the start."""

    def take_runs(self) -> list[tuple[Any, str, int, int, int | None]]:
        """Each of them since the last call whose span or metrics are to be written: what its read
        was kept with, its org, when it began and how long it took in nanoseconds, and its rows
        (None: not all of them came first)."""

    def take_failure(
        self, named: str
    ) -> (
        tuple[
            int,
            Literal["server", "deadline", "lost", "raised"],
            str,
            str,
            list[tuple[int, bytes]],
            BaseException | None,
        ]
        | None
    ):
        """The failure ``named`` names, once: the number of its root field, its kind, and for the
        source's own error its SQLSTATE, message and fields; last, for an exception a run of
        Python's raised, the exception itself."""

    def take_cancelled(self, timeout_s: float) -> list[Any]:
        """The deadlines of the runs of Python's whose clients left, for Python to end: waiting
        at most ``timeout_s`` for one, or for a run to tell (:meth:`take_untaken`)."""

    def take_untaken(self) -> list[tuple[Job, float]]:
        """Each run no thread of its line took in as long as its source's pool has a borrower
        wait, with the seconds it waited: Python tells it what the pool says to such a borrower
        (:meth:`Job.raised`)."""

    def take_openings(self) -> list[Opening]:
        """Each connection a read waits for, that psycopg's pool is to open."""

    def take_returned(self, timeout_s: float) -> list[Any]:
        """The connections to give back to psycopg's pool, waiting at most ``timeout_s`` for
        one."""

    def take_log(self) -> list[tuple[str, int, str, str, int]]:
        """Each request answered since the last call: the client's address and port, the method,
        the target, the status."""

    def take_traces(
        self,
    ) -> list[
        tuple[
            Any,
            _Address,
            _Address,
            str | None,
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
        the client's and the server's addresses, the Host, the User-Agent and a ``GET``'s query string as sent, when it began and
        how long it took in nanoseconds, how long each root field's read did, the rows its audit
        record counts, and for an answer the response cache gave how long finding it and writing
        it took, without the time it was being sent."""

    def take_passes(self) -> list[tuple[str, int]]:
        """How many requests were left to Python since the last call, by why."""

    def take_cut(self) -> list[tuple[str, str]]:
        """Each root field whose rows failed part way since the last call, and why."""

    def take_egress(self) -> dict[str, int]:
        """The body bytes sent to each org's clients since the last call."""

    def take_answered(self) -> list[tuple[str, str]]:
        """Each org's source a kept read's statement was sent to since the last call, as (org,
        source); the engine's own reads name none (REQ-2404)."""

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

def rest_filter(target: str) -> tuple[str, list[tuple[int, int]]] | None:
    """The ``filter`` of the REST read ``target`` asks for, and where each value in it that a kept
    read may bind stands, in order: the start and the end of its text, in characters. The adapter
    reads the one numbered ``n`` as the variable named ``str(n)``. None when it reads no such
    request."""

# -- a kept Bolt RUN (provisa/bolt/kept.py) --------------------------------------------------------

def bolt_bindable(message: bytes) -> list[str] | None:
    """The names of the parameters of the RUN ``message`` (packed, whole) whose values a kept read
    may bind; None for a message the adapter does not read."""

def bolt_holds(org: Org, message: bytes, ops: bool, role: str) -> bool:
    """Whether the RUN ``message`` has a read in ``org`` that can be served to ``role``; ``ops``: over
    a database that shows the domains of the operation too."""

def bolt_keep(
    org: Org,
    adapter: Adapter,
    message: bytes,
    *,
    ops: bool,
    role: str,
    bound: list[str],
    template: Template,
    run: Run,
    columns: list[tuple[str, str]],
    read: list[tuple[int, Any]],
    offsets: bool,
    numbers: Numbers,
    facts: object,
    words: tuple[bytes, bytes | None, bool],
    limit: tuple[int, object | None] | None,
    constants: list[tuple[str, str]],
    replicas: list[_Replica],
    record: object | None,
    queue: Queue,
    session: tuple[Sessions, str],
    epochs: Epochs,
    tables: list[int],
    source_id: str,
    pool: str,
    role_limit_ms: int | None,
) -> bool:
    """Keep in ``org`` the read the RUN ``message`` was answered by. ``bound``: the parameters
    ``template`` binds anew. ``columns``: each one's name and what it holds
    (``answer.columns_of``); ``read``: its type oid and its kind for the reader; ``offsets``:
    whether an instant is told by its offset. ``facts``: given back with each answer
    (``BoltAnswer.facts``). ``words``: what is said of each where Python does not
    (``BoltGrants.serve``): its columns' names and the notifications of one its row limit cut, each
    a packed list, and whether it is read whole. ``limit``: the rows a client may have where the statement asks for one
    more, and the AuditRecord of an answer cut there. The rest as ``Org.keep``. False when it is
    not kept: one of its columns is only Python's to write, or it is no such message."""

@final
class BoltStop:
    """Ends one RUN from another thread, for as long as its rows are read."""

    def __new__(cls) -> BoltStop: ...
    def cancel(self) -> None:
        """Its deadline has passed. Returns at once."""

#: ``Adapter.take_failure``'s, and ``unwritten``: later rows of an answer begun are only Python's
#: to write.
_BoltFailure = tuple[int, str, str, str, list[tuple[int, bytes]], BaseException | None]

@final
class BoltGrants:
    """What one sign-in's RUNs are answered from: each database Python resolved for it, by the name
    it was given (None: none)."""

    def __new__(cls) -> BoltGrants: ...
    def __len__(self) -> int: ...
    def clear(self) -> None: ...
    def grant(
        self,
        database: str | None,
        org: Org,
        *,
        role: str,
        user_id: str,
        graph_user: str,
        session: dict[str, str],
        ops: bool,
    ) -> None:
        """A RUN of ``database`` reads ``org`` as ``role``. ``user_id``: whom its audit records
        name; ``graph_user``: whose graph session it reads; ``session``: the session variables it
        binds."""

    def run(
        self,
        adapter: Adapter,
        message: bytes,
        *,
        begins: str | None,
        major: int,
        left_s: float,
        stop: BoltStop,
        register: Any,
    ) -> tuple[BoltAnswer | None, str | None, _BoltFailure | None]:
        """The answer to the RUN ``message`` of a kept read, why it is Python's, or how its read
        failed: one of the three. ``begins``: the database its transaction's BEGIN named;
        ``major``: the version of Bolt spoken; ``register(nodes, edges)``: gives the numbers of
        those that have none (``assembler.registered_numbers``), on this thread. The GIL is let go
        while it is read."""

    def serve(
        self,
        adapter: Adapter,
        fd: int,
        unread: bytes,
        *,
        org: str,
        under: int,
        access: tuple[Watch, Planes, int, int, int] | None,
        ends: int | None,
        asked_s: float | None,
        major: int,
        timeout_s: float,
        traced: bool,
        register: Any,
        in_tx: bool,
        begins: str | None,
        next_qid: int,
        last_qid: int | None,
    ) -> BoltBack:
        """Answers what comes on the socket ``fd``, which is this thread's alone, until a message
        is Python's. ``unread``: what was read of it already. ``org``: whose bytes are metered;
        ``under``: the number of the model these databases were resolved under; ``access``: where
        the access stamps are read, whose they are, and what they were; ``ends``: when the first of
        what the session rests on does, in seconds since 1970; ``asked_s``: how long an outside
        directory's last answer still holds; ``timeout_s``: how long a request may take;
        ``traced``: whether each RUN is told of (``Adapter.take_runs``); the last four: where the
        session stands. The GIL is let go meanwhile. OSError when the socket is none."""

@final
class BoltBack:
    """A socket given back."""

    @property
    def unread(self) -> bytes:
        """What was read and not answered: the next message, from its start."""

    @property
    def unsent(self) -> bytes:
        """What was answered and not sent, to be sent first. It was metered."""

    @property
    def in_tx(self) -> bool: ...
    @property
    def begins(self) -> str | None: ...
    @property
    def next_qid(self) -> int: ...
    @property
    def last_qid(self) -> int | None: ...
    @property
    def run(self) -> bytes | None:
        """A RUN no kept read answered, whole: ``why`` it is Python's, or how its read failed
        (``failure``)."""

    @property
    def why(self) -> str | None: ...
    @property
    def failure(self) -> _BoltFailure | None:
        """Without a RUN: how the open answer ended in the middle of a PULL."""

    @property
    def answer(self) -> BoltAnswer | None:
        """The open answer."""

    @property
    def stop(self) -> BoltStop | None: ...
    @property
    def told(self) -> bool:
        """Whether its client was told that it began."""

    @property
    def spent_s(self) -> float:
        """How long ago its RUN came, or that of the one that failed; ``qid``: its number."""

    @property
    def qid(self) -> int | None: ...

@final
class BoltAnswer:
    """An answer begun: its rows as RECORD messages in their chunks, a few at a time."""

    @property
    def facts(self) -> Any:
        """What its read was kept with."""

    @property
    def warnings(self) -> list[str]:
        """What it warns of, each the JSON of an entry of ``extensions.warnings``."""

    @property
    def rows(self) -> int | None:
        """How many it has, when the first batch was all of them."""

    def take(self, most: int) -> tuple[bytes, int, bool, bool, _BoltFailure | None]:
        """At most ``most`` of its records, how many, whether more are left, whether the row limit
        left rows out, and the failure that ended it in place of all of them. Fewer than ``most``
        do not mean the end. RuntimeError once it has ended."""

    def skip(self, most: int) -> tuple[bytes, int, bool, bool, _BoltFailure | None]:
        """:meth:`take`, of rows its client wants none of."""

    def read_whole(self) -> None:
        """Read what is left of it now, to be taken later: its connection is given back."""

    def expired(self) -> None:
        """Its deadline has passed: it ends, and its audit record says so. Nothing once it has
        ended."""

    def close(self) -> None:
        """No more of it is read. Its audit record counts the rows given."""
