# Copyright (c) 2026 Kenneth Stott
# Canary: d58a4a83-5bf9-489f-b61d-6b59018d391c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Python half of the adapter's core: what decides whether any front's read may be kept, the
records each served request leaves, and the runs of a source whose Python driver runs the
statement (REQ-2404; docs/arch/compiled-operations.md, section 8).

A front (``provisa.api.http_graphql`` is the first) observes a request the Python pipeline
answers, and keeps its read when nothing but the plan decides the next one. What it checks of the
deployment, the org, the plan and its route is here, and holds for every front; what it checks of
its own request is its own. A run of a MySQL, Oracle or SQL Server source, or of the DuckDB
engine, is taken from its line (:class:`Lines`) by threads of Python's, and answered by the front's
:class:`Reader`. A SQLite source's file is read by the adapter's own driver
(:func:`opened_file`)."""

# Requirements: REQ-2404, REQ-2444, REQ-2403, REQ-596, REQ-1905

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from provisa._encoders import http_graphql, sqliteexec
from provisa._encoders.plans import Epochs
from provisa.audit.level import guaranteed
from provisa.transpiler.router import Route

if TYPE_CHECKING:
    from provisa.api.otel_setup import ServedTemplate
    from provisa.audit.writer import AuditRecord
    from provisa.core.statement_warnings import ServerWarning

log = logging.getLogger(__name__)

#: How long a thread waits for a run, or the tending thread for a connection to give back, before
#: it looks again.
TEND_S = 0.5


class Reader(Protocol):
    """How a front's kept statement is run by its source's Python driver, and its rows written."""

    def answer(self, job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
        """Runs the statement with ``job``'s values, and hands ``job`` the statement's text."""
        ...

    def no_connection(self, wait_s: float) -> BaseException | None:
        """What the source's pool tells a borrower that waited ``wait_s`` for a connection; None
        when the request's deadline ended that wait (``sync_pool.cut_by_deadline``)."""
        ...


class Pythons(Exception):
    """Why a read is not kept: every request of it is Python's."""


def check_deployment(state: Any) -> None:
    """What this deployment has done for each request that only Python does."""
    from provisa import otel_compat
    from provisa.api.app import rebuild_in_progress
    from provisa.core import process_mode

    if process_mode.is_coordinator():
        raise Pythons("a coordinator serves no data")
    if state.security_high:
        raise Pythons("high security checks each request")
    if guaranteed():
        # REQ-2410: a statement's start is committed before it runs, by Python. A change of the
        # level moves the epochs, as every stored setting's does, and ends the reads kept before.
        raise Pythons("each statement is recorded before it runs")
    if otel_compat.process_trace_detail() != "normal":
        raise Pythons("every stage has a span")
    if rebuild_in_progress():
        raise Pythons("the model is being rebuilt")


def check_org(state: Any, org_id: str, role: dict[str, Any], role_id: str, *, began: float) -> None:
    """What decides a request of ``role`` in the org by more than the model. ``began``: when the
    request did (``time.monotonic``)."""
    from provisa.core import commerce
    from provisa.core.environments import PROD
    from provisa.core.org_ids import is_demo_sandbox
    from provisa.core.request_context import active_env
    from provisa.core.trace_scope import held_windows
    from provisa.entitlements.runtime import names_anyone

    if active_env() != PROD:
        raise Pythons("it is served by another environment than production")
    if commerce.load() is not None:
        # REQ-1044: a hosted org's plan is asked for on every request, as pgwire's kept plans do
        # (served_plan._serves): a change of plan applies on the next read, in every worker.
        raise Pythons("the org's plan is asked for on every request")
    if is_demo_sandbox(org_id):
        raise Pythons("a sandbox's every request is recorded as its use")  # REQ-2006
    if names_anyone(state, role_id):
        raise Pythons("a person's own lists may narrow the role")  # REQ-2219
    # REQ-1910: an open window traces whatever it covers; unread, it is not known to be closed. One
    # opened elsewhere since ends the read: the adapter compares them as it tends (_Serving._look).
    if state.admin_db is not None and held_windows(state.admin_db, began) != ():
        raise Pythons("a debug-trace window is open, or they were not read lately")


def check_windows(state: Any, named: Collection[int], read: Collection[int]) -> None:
    """Whether the field reads no view that declares a load management window (REQ-2066), directly
    or through another view or a Class (``mv.load_window.windowed_reach``). Python judges such a
    read on every request: a window opens and closes with the hour, which moves no epoch.
    ``named``: the registered tables the field's statement names, its views unexpanded (a view or a
    Class among them); ``read``: those its governed statement reads."""
    from provisa.mv.load_window import windowed_reach

    reached = windowed_reach(state)
    if not reached:
        return
    if not named:
        raise Pythons("which tables it names is not known, and a view is read only in its window")
    if not (reached.isdisjoint(named) and reached.isdisjoint(read)):
        raise Pythons("it reads a view that is read only within its window")


#: What a plan holds when more than its one statement answers it, or its answer says more.
MORE_THAN_A_READ = (
    "cache_hit",
    "materialize",
    "auto_deliver",
    "temp",
    "kept",
    "two_step",
    "staged",
    "code_write",
    "keyed_write",
    "scratch",
    "embedded",
    "columns",
    "no_rows_yet",
    "tier_caps",
    "live_caps",
    "warnings",
    "cache_zone",
    "replicas_read",
    "stored_views",
    "views_read",
    "answered_in",
    "pk_bounds",
    "optimizations",
    "limit_outcome",
    "writes_tables",
    "reads_session",
    "session_hints",
    # REQ-203, REQ-204: the approval hook is asked for each statement it covers, its cached answer
    # too; one it does not cover is kept, until a flag, the scope or the hook changes.
    "approval_asked",
)

#: Those of them that say only how the statement's rows are read, and so say nothing of an answer
#: the response cache gives: no statement is run for it, by Python or by the adapter. The rest stay
#: Python's on a hit too. ``tier_caps``: the org's plan is asked for on every request, and may
#: refuse it. ``warnings``, ``no_rows_yet``: Python gives no such answer from the cache.
#: ``reads_session``: the answer is the one caller's whose values the statement reads.
#: ``cache_zone``: part of the cache's key that the session says and the request does not.
#: ``replicas_read``, ``views_read``, ``answered_in``, ``limit_outcome``: set by running the
#: statement, so the answer was not the cache's. The others are a write, a delivery, or a read of
#: several steps.
OF_THE_RUN = frozenset(
    {
        "pk_bounds",  # the rows a table replicated by key is asked for
        "live_caps",  # the sources whose connections the run waits for (REQ-1909)
        "session_hints",  # the engine's settings: the request's own are refused by _check_request
        "scratch",  # what was landed for the statement to read, and nothing else reads (REQ-1986)
        "stored_views",  # the views it would read the stored rows of
        "optimizations",  # what the statement reads in a table's place; a view: check_answer
    }
)


def check_answer(
    plan: Any,
    *,
    cached: bool,
    probed: bool = False,
    hit_planned: bool = False,
    sessions: bool = False,
) -> None:
    """Whether the field's answer is one statement's and nothing more, or one the response cache
    keeps (``cached``), and the role's. ``probed``: the front answers a read whose rows are measured
    against the delivery threshold, on its own source (``engine_landing``, REQ-1224) or on the
    engine, only while they fit it, so ``auto_deliver`` alone does not make it Python's. ``hit_planned``: the front keeps a
    cached answer by the plan that found it before it was routed (``cache_hit``), and reads of that
    plan which session variables decide it (``session_read``). ``sessions``: the front binds each
    caller's own value of a session variable the statement reads, or refuses it by name."""
    if not cached:
        if plan.replicas_by_facts is None:
            raise Pythons("more than the replica facts decides whether its replicas answer it")
        # Each replica it reads is judged on every request, or it would be served at any age.
        if {judged.key for judged in plan.replicas_by_facts} != set(plan.replicas_read):
            raise Pythons("it reads a replica the replica facts were not asked of")
    for name in MORE_THAN_A_READ:
        if not getattr(plan, name) or (cached and name in OF_THE_RUN):
            continue
        if name == "cache_hit" and cached and hit_planned:
            continue
        if name == "reads_session" and sessions:
            continue
        if name == "replicas_read" and not cached:
            continue  # REQ-2404: judged by the replica facts on each request (judged_replicas)
        if name == "warnings" and not cached and only_old_copies(plan.warnings):
            continue  # what the adapter says itself, while it is so (core/replicas.rs)
        if (
            name == "auto_deliver"
            and probed
            and (plan.engine_landing is not None or plan.route == Route.ENGINE)
        ):
            continue
        raise Pythons(f"its plan has {name}")
    # A view is read in its tables' place until its refresh time passes, which moves no epoch:
    # from then on the record of a cached answer names the tables' sources, not the view's.
    if any(label.startswith("materialized view: ") for label in plan.optimizations):
        raise Pythons("a materialized view answers it, until its time passes")
    from provisa.compiler import temp_tables

    if temp_tables.slot_key():
        raise Pythons("its session holds temporary tables")


def only_old_copies(warnings: Collection[ServerWarning]) -> bool:
    """Whether ``warnings`` say only that a replica's old copy answered after its refresh failed
    (REQ-860): the adapter warns of it on each request it is so for. Any other is of the answer
    just given, and its read is not kept."""
    from provisa.federation.query_residency import OLD_COPY_CODE

    return all(warning.code == OLD_COPY_CODE for warning in warnings)


def judged_replicas(plan: Any) -> list[tuple[Any, ...]]:
    """The replicas ``plan``'s statement reads, as a kept field is given them: what each request of
    it asks the replica facts, and the warning of an old copy whose refresh failed (REQ-2404)."""
    from provisa.federation.query_residency import old_copy_warning_around

    return [
        (r.facts, list(r.key), r.rule, r.protected, r.store, old_copy_warning_around(r.key))
        for r in plan.replicas_by_facts
    ]


def check_route(
    plan: Any, libpq_columns: Any, state: Any, *, files: bool = False, asks: bool = False
) -> None:
    """Whether ``plan`` was one statement on a PostgreSQL source, on a source whose Python driver
    runs it for the adapter (:func:`run_by_python`), on the PostgreSQL engine on a connection
    its read pool lent, or on an engine whose own driver runs it (``EngineRuntime.keeps``: DuckDB)
    (REQ-2404). ``libpq_columns``: how the encoder reads its columns from libpq, when it reads
    every one. ``files``: the front reads a SQLite source's file too (:func:`read_from_file`,
    REQ-2444). ``asks``: Python read the engine otherwise than on such a connection, and the front
    asks the engine how its columns are read there (:func:`lent_columns`)."""
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.federation.execution_auth import plan_authorization
    from provisa.pgwire._pipeline import wakes_engine
    from provisa.transpiler.router import CODE_SOURCES
    from provisa.transpiler.server_functions import acts_on_its_server

    if plan.cache_opt_in:
        raise Pythons("its answer is kept by the response cache, which had none")
    if plan.route == Route.ENGINE:
        if plan.engine_explain is not None:
            raise Pythons("it explains its statement")
        if wakes_engine(state):
            raise Pythons("the engine is woken for each read")  # REQ-1448
        if any(state.source_types.get(s) in CODE_SOURCES for s in plan.sources or ()):
            raise Pythons("a code source's sidecar is started again for a read")  # REQ-2267
        if acts_on_its_server(plan.physical_tree, state.federation_engine.defines):
            # What it leaves on its session would be there for another request's read.
            raise Pythons("it calls a function that acts on the engine's server, or may")
        # Only a read the engine lends a connection (EngineRuntime.lends) says how its columns
        # are encoded from libpq: libpq_columns.
        if (
            libpq_columns is None
            and not asks
            and not state.federation_engine.keeps(plan.physical_tree)
        ):
            raise Pythons("the encoder reads it from no libpq, and no driver of the engine runs it")
        # The adapter sends a lent connection the statement itself, past the engine's terminals.
        if (libpq_columns is not None or asks) and state.federation_engine.reads_files(
            plan.physical_tree, plan_authorization(plan)
        ):
            raise Pythons("the files it reads are asked of before each read")  # REQ-788
    elif plan.route != Route.DIRECT or plan.direct is None or plan.direct_explain is not None:
        raise Pythons(f"its route is {plan.route}")
    else:
        pools = plan.handles(state)  # REQ-1914: refused a source moved since the plan's model
        if not pools.has(plan.source_id):
            raise Pythons("its source is not open")
        driver = pools.get(plan.source_id)
        if files and read_from_file(driver):
            return
        if type(driver) is not PostgreSQLDriver and not run_by_python(driver):
            raise Pythons(f"its source's driver, {type(driver).__name__}, runs no statement for it")
        if type(driver) is PostgreSQLDriver and libpq_columns is None:
            raise Pythons("the encoder does not read one of its columns from libpq")


def lent_columns(plan: Any, tree: Any, state: Any) -> list[tuple[int, Any]]:
    """How the encoders read from libpq the columns of ``tree``, ``plan``'s statement on an engine
    that lends its reads a connection (``EngineRuntime.lends``): what a read of none of its rows
    says of them. Python read the statement's rows another way, which says nothing of libpq
    (REQ-2404). Waits for the engine: never called on the event loop."""
    import sqlglot.expressions as exp

    from provisa.federation.execution_auth import plan_authorization
    from provisa.pgwire._pipeline import _mint_stamp
    from provisa.transpiler.nested_reads import row_shapes

    engine = state.federation_engine
    if row_shapes(tree):
        raise Pythons("one of its columns is a nested list's rows")
    named = exp.TableAlias(this=exp.to_identifier("_kept"))
    none = exp.select("*").from_(exp.Subquery(this=tree.copy(), alias=named)).limit(0)
    authorization = dataclasses.replace(plan_authorization(plan), stamp=_mint_stamp())
    try:
        statement = engine.bound(none, plan.exec_params or [])
        if not engine.lends(statement):
            raise Pythons("the engine lends its reads no connection")
        if engine.names_its_databases(statement):
            raise Pythons("it may call what the engine's database defines")
        stream = engine.execute_engine_lent(statement, authorization=authorization)
        try:
            columns = stream.libpq_columns
        finally:
            now(stream.close())
    except Pythons:
        raise
    except Exception as failed:
        # REQ-2404: the request is answered already, and asking fails nothing of it. An engine that
        # does not say how the columns are read has the read stay Python's, which is why and logged.
        raise Pythons(f"the engine did not say how its columns are read: {failed}") from failed
    if columns is None:
        raise Pythons("the encoder does not read one of its columns from libpq")
    return columns


def most_rows(plan: Any, state: Any) -> int | None:
    """The most rows ``plan``'s statement can return, when it states so; None when it does not."""
    from provisa.executor.drivers.postgresql import row_bound

    if plan.route == Route.ENGINE:
        if state.federation_engine.kept_line() is not None:
            return stated_bound(plan.physical_tree, plan.exec_params or [])
    else:
        driver = plan.handles(state).get(plan.source_id)
        if run_by_python(driver) or read_from_file(driver):
            return stated_bound(plan.direct.tree, plan.exec_params or [])
    return row_bound(bound_statement(plan, state))


def bound_statement(plan: Any, state: Any) -> Any:  # noqa: ANN401 -- a BoundStatement
    """The statement ``plan`` runs, with its values: on its source, or on the engine."""
    if plan.route == Route.ENGINE:
        from provisa.pgwire._pipeline import engine_statement

        return engine_statement(plan, state.federation_engine)
    return plan.bound_statement(plan.handles(state))  # REQ-1914


def stated_bound(tree: Any, values: list[Any]) -> int | None:  # noqa: ANN401 -- a lowered tree
    """The most rows a lowered statement can return, when its outermost row count says so (a
    LIMIT, TOP or FETCH FIRST, in whichever form its dialect writes it): a number, or a value bound
    as ``$N``. None when it states none. (REQ-913: read from the tree, never the text.)"""
    import sqlglot.expressions as exp

    stated = tree.args.get("limit")
    if isinstance(stated, exp.Limit):
        count = stated.expression
    elif isinstance(stated, exp.Fetch):
        count = stated.args.get("count")
    else:
        stated = tree.args.get("fetch")
        count = stated.args.get("count") if isinstance(stated, exp.Fetch) else None
    if isinstance(count, exp.Literal) and count.is_int:
        return int(count.this)
    if isinstance(count, exp.Parameter) and isinstance(count.this, exp.Literal):
        at = int(count.this.this) - 1
        value = values[at] if 0 <= at < len(values) else None
        return value if type(value) is int else None
    return None


def owed(record: AuditRecord) -> AuditRecord | None:
    """``record`` when something comes of one like it: with the query audit log off, nothing
    metered, no grant to mark and no Hot count, a request pays for none (REQ-596)."""
    # REQ-1174: the adapter says each answer's bytes itself; this request's answer is not kept.
    return dataclasses.replace(record, answer=None) if record.is_read else None


def template(
    org_id: str, plans: list[Any], *, cached: bool, transport: str
) -> ServedTemplate | None:
    """What the server span and the metrics of each request of the read are written from: this
    request's. None when neither is."""
    from provisa.api import otel_setup
    from provisa.observability.request_facts import NO_ENGINE

    span = None
    if otel_setup.serves_spans():
        span = otel_setup.served_span()
        if span is None:
            raise Pythons("this request of it has no span to write the next one's from")
    statements = ()
    if otel_setup.counts_requests():
        statements = tuple(
            # As request_facts.observe_plan counts a statement the response cache answered.
            otel_setup.ServedStatement("cache", NO_ENGINE)
            if cached
            else otel_setup.ServedStatement(p.route.name.lower(), p.dialect)
            for p in plans
        )
    if span is None and not statements:
        return None
    return otel_setup.ServedTemplate(org_id, span, statements, transport)


def run_by_python(driver: Any) -> bool:
    """Whether a kept read of ``driver``'s source has its statement run by the driver itself, for
    the adapter. REQ-2404 (amended 2026-12-14): a direct source that is not PostgreSQL, where its
    driver's call leaves room under the budget of a request; measured for MySQL, Oracle and SQL
    Server, whose drivers say so (``DirectDriver.runs_kept_reads``). Any other is Python's, request
    and all. The MySQL family's is the Rust driver (REQ-2415), whose statements Python calls as it
    called PyMySQL's. The driver is asked, never compared with another source's: importing that one
    costs the first request its client library (REQ-2403), which an install without that source may
    lack (REQ-229)."""
    from provisa.executor.drivers.base import DirectDriver

    return isinstance(driver, DirectDriver) and driver.runs_kept_reads


def read_from_file(driver: Any) -> bool:
    """Whether ``driver``'s source is a SQLite file, which the adapter reads with a SQLite driver
    of its own (REQ-2444, rust/ops/sqliteexec)."""
    from provisa.executor.drivers.base import DirectDriver

    return isinstance(driver, DirectDriver) and driver.adapter_reads_file


def opened_file(driver: Any, sql: str, values: Collection[object]) -> sqliteexec.File:
    """The file ``driver``'s source reads, once the adapter's SQLite takes ``sql`` with ``values``
    (``$1`` first) as Python's does: it has the functions the statement calls (REQ-2444)."""
    for value in values:
        # Any other is bound by a step of Python's (sqlite3's adapters, SQLAlchemy's), or refused.
        if value is not None and type(value) not in (bool, int, float, str, bytes):
            raise Pythons(f"SQLite holds no value of the type {type(value).__name__}")
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise Pythons("SQLite holds no integer past 64 bits")
    opened = driver.sqlite_file()
    if opened is None:
        raise Pythons("its file is in WAL mode, or being written")
    try:
        checked = opened.file.check(sql, len(values))
    except sqliteexec.SQLiteRefused as refused:
        code, said = refused.args
        raise Pythons(f"the adapter's SQLite does not take it: {said} ({code})") from refused
    if checked is None:
        raise Pythons("its file is being written, or read by as many as may")
    return opened.file


@dataclass(frozen=True)
class OnLine:
    """A kept statement run by Python's threads: by a source's Python driver, or by the engine's
    own. Its rows are Python's, and so is their writing (:class:`Reader`), which the GraphQL front
    has, and SQL's for the engine's."""

    #: What its line is made for (:meth:`Lines.line`): the source's driver, or the engine's
    #: ``kept_line``.
    driver: Any
    name: str


def run_of(plan: Any, state: Any) -> http_graphql.Run | OnLine:
    """What runs ``plan``'s kept statement, whichever front writes its rows: one choice, for every
    front (REQ-2404; docs/arch/bolt-adapter-design.md, section 3). :func:`check_route` says first
    whether a front keeps the plan at all."""
    if plan.route == Route.ENGINE:
        engine = state.federation_engine
        line = engine.kept_line()
        if line is not None:
            return OnLine(line, line.pool_name)
        return http_graphql.Run.lent(engine.lent_pool().lender)
    driver = plan.handles(state).get(plan.source_id)  # REQ-1914
    if run_by_python(driver):
        return OnLine(driver, plan.source_id)
    if read_from_file(driver):
        # REQ-2444: the adapter's own SQLite driver, on the statement Python's runs.
        values = tuple(plan.exec_params or [])
        sql, _ = plan.direct.numbered(len(values)).compiled.bind(values)
        return http_graphql.Run.of_file(opened_file(driver, sql, values))
    # A PostgreSQL connection the adapter drives itself, lent by the source's own pool.
    return http_graphql.Run.lent(driver.lender)


def rows_run_of(plan: Any, state: Any) -> http_graphql.Run:
    """:func:`run_of`, for a front that writes the rows the adapter is given and no others: a read
    whose rows are Python's is not kept for it."""
    run = run_of(plan, state)
    if isinstance(run, OnLine):
        raise Pythons("its source's Python driver runs its statement")
    return run


def untaken(job: Any, wait_s: float) -> None:  # noqa: ANN401 -- http_graphql.Job
    """A run no thread of its line took in ``wait_s``, as long as its source's pool has a borrower
    wait for a connection: its request raises what the pool raises at such a borrower
    (``Reader.no_connection``), as Python's own path does (REQ-2404), and is timed out when its
    deadline ended the wait."""
    read: Reader = job.reader
    try:
        error = read.no_connection(wait_s)
    except Exception as exc:  # noqa: BLE001 -- what failed in saying it is what the request raises
        error = exc
    if error is None:
        job.expired()
    else:
        job.raised(str(error), error)


def open_for(opening: Any) -> None:  # noqa: ANN401 -- http_graphql.Opening
    """Open the connection a read of the adapter waits for, on a thread of its own. Where none can
    be, the read raises what its source's pool raised, as Python's own does (REQ-2404), told as an
    error of a source is (REQ-2087)."""
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.security.source_errors import source_errors

    try:
        with source_errors(of_a_role=True):
            PostgreSQLDriver.open_for(opening.lender)
    except Exception as exc:  # noqa: BLE001 -- the read's to raise
        if not opening.failed(str(exc), exc):
            log.warning(
                "a connection a kept read no longer waits for was not opened", exc_info=True
            )


class Unwritten(Exception):  # noqa: N818 -- what it says, not an error's name
    """Writing the answer of rows read failed, and the encoder refused nothing: on Python's own
    path that failure is the request's, never the read's own. Rows read whole fail it after the
    read (the audit row says the read succeeded); a root's first rows fail it as it lands
    (``endpoint._StreamedField.rows``: ``Unanswered``, a 500 with no audit row of the statement);
    later ones are the field's error in the answer."""


def writing(write: Any) -> Any:  # noqa: ANN401 -- what ``write`` returns
    """``write()``, the answer of rows read; its failure, :class:`Unwritten`."""
    from provisa.core.json_refusal import JsonRefused

    try:
        return write()
    except JsonRefused:
        raise
    except Exception as exc:
        raise Unwritten(str(exc)) from exc


def now(call: Any) -> Any:  # noqa: ANN401 -- a driver's coroutine, and what it returns
    """A driver's coroutine that never waits (``DirectDriver``: async only for the contract; each
    call runs synchronously in its thread), run to its end on the calling thread."""
    try:
        call.send(None)
    except StopIteration as done:
        return done.value
    call.close()
    raise RuntimeError(f"{call.__qualname__} waited for an event loop")


def timed_out(deadline: Any, exc: Exception) -> bool:  # noqa: ANN401 -- request_deadline.Deadline
    """Whether a run's failure is its request's timeout, as Python's own path tells
    (``endpoint._answer_error``): its client left, or a timeout once its deadline has passed. Any
    other failure is the read's, however late: a wait for a connection that the pool's own limit
    ended is, and one the deadline ended is a timeout already (``sync_pool.Wait``). A failure to write the
    rows read is told by what failed: the deadline's own raise while a batch is written
    (``Deadline._at_expiry``) is the request's timeout there too (``_StreamedField.rows``)."""
    failed = exc.__cause__ if isinstance(exc, Unwritten) else exc
    return deadline.client_left or (isinstance(failed, TimeoutError) and deadline.fired)


def run(job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
    """One run, under a deadline that is the request's: its failure is handed to the request,
    the exception itself, which is dropped with it when the request no longer waits. An encoder's
    refusal is said back instead, and the request is Python's own, as a PostgreSQL read's is."""
    from provisa.core import request_deadline
    from provisa.core.json_refusal import JsonRefused

    read: Reader = job.reader
    shield = request_deadline.shielded()
    deadline = None
    try:
        with request_deadline.within(job.remaining_s) as deadline:
            if not job.begin(deadline):
                return  # its client left before it began
            read.answer(job)
    except JsonRefused as exc:
        job.refused(str(exc))
    except Exception as exc:
        if deadline is not None and timed_out(deadline, exc):
            job.expired()
        elif isinstance(exc, Unwritten):
            # The request is Python's own, which reads the rows and fails writing them there.
            job.refused(str(exc))
        else:
            job.raised(str(exc), exc)
    finally:
        with shield.lock:
            shield.settle()
            shield.quiesce()


class Line:
    """One source's line, or an engine's (``EngineRuntime.kept_line``), and the threads of Python's
    that run its statements: as many as its pool holds connections.

    It is opened by the request that keeps the source's first read, and its threads are started by
    background work that request detaches: they outlive it and run none of its work (REQ-1882). A
    run put on the line before they start waits to be taken, as one does while they are busy."""

    def __init__(self, adapter: http_graphql.Adapter, driver: Any, source_id: str) -> None:
        from provisa.core.connection_loop import spawn_background

        self.driver = driver
        self.source_id = source_id
        # A run waits to be taken as long as the pool has a borrower wait for a connection.
        self.line = http_graphql.Line(adapter, driver._ACQUIRE_TIMEOUT)
        self.threads = [
            threading.Thread(target=self._serve, name=f"http-graphql-{source_id}-{n}", daemon=True)
            for n in range(driver.pool_max)
        ]
        spawn_background(self._start(), name=f"http-graphql-{source_id}-start")

    async def _start(self) -> None:
        for thread in self.threads:
            thread.start()

    def _serve(self) -> None:
        while not self.line.closed:
            job = self.line.take(TEND_S)
            if job is None:
                continue
            try:
                run(job)
            except Exception:
                # One run's failure to be told is that request's; the thread serves the next.
                log.exception("a run of the source %s was not answered", self.source_id)

    def close(self) -> None:
        self.line.close()


class Lines:
    """The line of each source, and of the engine, whose statements its Python driver runs for the
    adapter."""

    def __init__(self, adapter: http_graphql.Adapter) -> None:
        self._adapter = adapter
        self._lock = threading.Lock()
        self._lines: dict[int, Line] = {}  # by the driver's id: one line per open driver

    def line(self, driver: Any, source_id: str) -> http_graphql.Line:  # noqa: ANN401 -- DirectDriver
        with self._lock:
            held = self._lines.get(id(driver))
            if held is None or held.driver is not driver:
                held = self._lines[id(driver)] = Line(self._adapter, driver, source_id)
            return held.line

    def close_gone(self) -> None:
        """Closes the line of each driver closed: its source was removed, or opened again (a
        driver is closed before its source's next one opens, ``SourcePool``)."""
        with self._lock:
            gone = [key for key, held in self._lines.items() if not held.driver.is_connected]
            closed = [self._lines.pop(key) for key in gone]
        for held in closed:
            held.close()

    def close_all(self) -> None:
        with self._lock:
            closed, self._lines = list(self._lines.values()), {}
        for held in closed:
            held.close()


def epochs(generation: int) -> Epochs:
    """The one number in the place of each version: every one of them moves it."""
    return Epochs(
        "",
        generation,
        governance=generation,
        replicas=generation,
        hot=generation,
        views=generation,
        sources=generation,
        engine=generation,
    )


def trusted() -> list[bytes]:
    """The certificate authorities redis-py checks a server's certificate against when a URL names
    none, each as DER: what OpenSSL reads of its default file and directory."""
    import ssl
    from pathlib import Path

    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if paths.capath is not None:
        # OpenSSL reads the directory as it meets each authority, so the context lists none of it.
        for held in Path(paths.capath).glob("[0-9a-f]*.[0-9]"):
            context.load_verify_locations(held)
    return context.get_ca_certs(binary_form=True)
