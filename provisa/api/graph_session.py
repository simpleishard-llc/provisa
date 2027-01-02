# Copyright (c) 2026 Kenneth Stott
# Canary: b97914cc-074c-4706-bb7c-2521bbafa040
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A principal's ephemeral graph session: one per environment, the same on every client
(REQ-2176).

Every tab of the Cypher page, every Bolt connection, MCP and every server worker a statement of a
principal reaches runs it in the principal's one graph session. Its tables live in the
environment's store under the principal's own schema (a session id fixed by the principal,
:func:`session_id`); what the session knows of them -- each table's shape and serials, its
generation and its ephemeral graph's index -- is one control-plane row per principal
(``graph_sessions``). :func:`session_for` reads it for each statement. A statement with no write
clause reads this worker's copy of the row (:mod:`provisa.api.graph_session_cache`), touching no
row, or reads the row alone and copies it; a statement with a write clause reads it under its
exclusive lock and writes it back, its generation advanced, telling every worker so (NOTIFY); a
worker hearing no such channel reads a session holding objects under the shared lock. Whichever
worker or connection a statement reaches therefore sees what every earlier statement made --
another worker's write once its notification arrives -- and nothing is lost when a connection, a
tab or a worker goes.

It ends when the principal clears it (:func:`clear`), when it has gone unused for the retention
(``temp_tables.graph_session_retention_days``), or when the principal's rights change: the role
claims it holds, or any grant of those roles (:func:`rights`). A principal's rights are the union
of its roles; which one it acts as is no part of them. The write statements that built it are kept
with it in the order they ran (``graph_session_statements``) and end with it: :func:`script` gives
them as one Cypher script, which rebuilds it under whoever runs it (REQ-2446). A SQL temporary table keeps its connection's
own session (REQ-615); only the graph session is the principal's.
"""

# Requirements: REQ-2176, REQ-2446

from __future__ import annotations

import contextvars
import functools
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from provisa.api.admin._platform_guard import is_unsecured_user
from provisa.api import graph_session_cache as cache
from provisa.api.errors import refuse_shared_visitor
from provisa.compiler import temp_tables
from provisa.compiler.temp_tables import TempSession, TempTable
from provisa.core import request_deadline
from provisa.core.database import IDLE_TXN_TIMEOUT_MS
from provisa.core.request_deadline import to_its_end
from provisa.core.schema_org import graph_session_statements as statements
from provisa.core.schema_org import graph_sessions as rows
from provisa.ephemeral import store

log = logging.getLogger(__name__)


def session_id(user_id: str) -> str:
    """The principal's graph session id: its store schema is the same on every statement. Hex,
    as every session's id is: a session's store schema is known by it
    (``replica_address.temp_schema``, whose writes the replica guard admits by that form)."""
    return hashlib.sha256(user_id.encode()).hexdigest()[:16]


@dataclass
class GraphSession:
    """The principal's graph session, for one statement."""

    user_id: str
    session: TempSession
    exclusive: bool
    # Set by a statement that wrote to it -- one whose rows changed in place leaves the shapes and
    # the graph's index as they were -- so its generation is advanced.
    wrote: bool = False
    # Set once it is written back; the statement's answer says so.
    changed: bool = False
    # Whether the statement holds its row's lock, so no other ends it meanwhile.
    locked: bool = False
    # REQ-2446: the write statements run in this binding that wrote to it, each with its
    # parameters' literals, kept with the session as the binding ends.
    ran: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    # Whether it was cleared within this binding: what was kept before it goes too.
    cleared: bool = False
    # What a statement that fails puts back (:func:`undo`): ``wrote``, ``cleared`` and ``ran`` as
    # its running statement found them, and each projected graph (REQ-2448) it added, changed or
    # dropped, by name: its row before that, None where there was none.
    found: tuple[bool, bool, list[tuple[str, dict[str, str]]]] = (False, False, [])
    projections: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    # Whether it is this worker's copy of the row, read under no lock (graph_session_cache): a
    # write on another worker may have moved past it (read_statement).
    from_copy: bool = False


# The graph session the statements of the current context belong to.
_bound: contextvars.ContextVar[GraphSession | None] = contextvars.ContextVar(
    "graph_session", default=None
)


def bound() -> GraphSession | None:
    return _bound.get()


def _begun(held: GraphSession, graph: dict[str, Any] | None = None) -> None:
    held.found = (held.wrote, held.cleared, list(held.ran))
    held.projections = {}
    if held.exclusive:
        store.begin(held.session, graph)


def begin() -> None:
    """A statement of the graph session bound now begins, one of several sent together: if it
    fails, what the statements before it did stays."""
    held = _bound.get()
    if held is not None:
        _begun(held)


async def undo(state: Any) -> None:
    """The running statement of the graph session bound now failed: leave the session as the
    statement found it -- its nodes, relationships, labels, properties, indexes, projected graphs
    and kept statements. Done whatever becomes of the request, its deadline passed included."""
    held = _bound.get()
    if held is not None:
        await to_its_end(_undone(state, held))


async def _undone(state: Any, held: GraphSession) -> None:
    from provisa.graph_analytics import catalog

    await store.undo(state, held.session)
    if held.projections:
        await catalog.put_back(state, held.user_id, held.projections)
    held.wrote, held.cleared, held.ran = held.found
    _begun(held)


#: What the answer of a statement that failed after it wrote model data says of its two parts.
MODEL_PART_KEPT = (
    "The model data this statement wrote before it failed is kept; "
    "what it wrote in the graph session is undone."
)


def say_model_part(exc: Exception) -> None:
    """Add :data:`MODEL_PART_KEPT` to ``exc``'s message, its type and so its code left as it is."""
    from starlette.exceptions import HTTPException

    if isinstance(exc, HTTPException):
        exc.detail = f"{exc.detail} {MODEL_PART_KEPT}"
    elif exc.args and isinstance(exc.args[0], str):
        exc.args = (f"{exc.args[0]} {MODEL_PART_KEPT}", *exc.args[1:])
    else:
        exc.args = (f"{exc} {MODEL_PART_KEPT}".strip(),)


def internal_failure(message: str, exc: BaseException) -> str:
    """``message``, what a client is told of ``exc``, a fault whose own words it is not told, with
    :data:`MODEL_PART_KEPT` where ``exc`` was given it (:func:`say_model_part`)."""
    return f"{message} {MODEL_PART_KEPT}" if MODEL_PART_KEPT in str(exc) else message


async def write(
    statement: str,
    params: dict[str, Any],
    model: Any,
    session: TempSession,
    state: Any,
    run_read: Any,
    run_write: Any,
) -> Any:
    """``statement`` done by the ephemeral layer (``ephemeral.seam.write``, whose answer this
    gives back) in the principal's graph session bound now, which keeps it for its script
    (REQ-2446) when it wrote to the session, or when it creates and found nothing to create from:
    whoever replays it may. One the layer refuses is not kept, nor one that wrote governed rows
    alone, nor a SET, REMOVE or DELETE that reached nothing: replayed, either would write the
    model's rows. One that fails leaves the session as it was (:func:`undo`); model data it wrote
    before that stays written, and its error says so. One given a value with no Cypher literal
    (bytes) that writes the session is refused by name with no model row written: its governed
    writes are held until the session's part is known, and done only where there is none."""
    from provisa.cypher import counters
    from provisa.cypher.parser import CypherParseError
    from provisa.cypher.script import refuse_unwritten
    from provisa.ephemeral.judge import judging

    governed = done = False
    unwritten: CypherParseError | None = None
    try:
        refuse_unwritten(statement, params)
    except CypherParseError as exc:
        unwritten = exc
    held_back: list[tuple[str, dict[str, Any]]] = []

    async def governed_write(text: str, values: dict[str, Any]) -> None:
        nonlocal governed, done
        if judging():
            await run_write(text, values)  # admitted, never done, so never held back
            return
        governed = True
        if unwritten is not None:
            held_back.append((text, values))
            return
        before = counters.standing()
        await run_write(text, values)
        # Counters nobody keeps do not say that nothing was written.
        done = done or before is None or counters.standing() != before

    try:
        before = store.written(session)
        made = await _write(
            statement,
            params,
            model,
            session,
            state,
            run_read,
            governed_write,
            lambda: governed,
        )
        if held_back:
            assert unwritten is not None, "governed writes are held back only for one"
            if store.written(session) != before:
                raise unwritten
            for text, values in held_back:
                await run_write(text, values)
                done = True
        return made
    except BaseException as exc:
        await undo(state)
        if done and isinstance(exc, Exception):
            say_model_part(exc)
        raise


async def _write(
    statement: str,
    params: dict[str, Any],
    model: Any,
    session: TempSession,
    state: Any,
    run_read: Any,
    run_write: Any,
    governed: Callable[[], bool],
) -> Any:
    """:func:`write`; ``governed``: whether ``run_write`` was called."""
    from provisa.cypher.script import creates, literals
    from provisa.ephemeral import seam
    from provisa.cypher.parser import has_write_clause
    from provisa.ephemeral.indexes import Indexed

    before = store.written(session)
    made = await seam.write(statement, params, model, session, state, run_read, run_write)
    if made is None:
        return None
    # Rows changed in place leave the shapes as they were: its generation is advanced all the same.
    changed = any(seam.counters(made).values())
    built = store.written(session) != before
    if (
        not built
        and not governed()
        and not isinstance(made, Indexed)
        and has_write_clause(statement)
    ):
        built = creates(statement)
    if changed or built:
        held = _bound.get()
        assert held is not None, "an ephemeral write is made in the principal's graph session"
        held.wrote = held.wrote or changed
        if built:
            held.ran.append((statement, literals(statement, params)))
    return made


# --- rights -------------------------------------------------------------------------------------


def role_ids(claims: list[str]) -> list[str]:
    """The roles named by role claims (``role`` or ``role:domain``)."""
    return sorted({c.partition(":")[0] for c in claims})


#: The principal of an unsecured deployment and of a local MCP client: whoever sends a request.
ANONYMOUS = "anonymous"


def claims_of(user_id: str, roles: Any, derived: Any) -> list[str]:
    """The roles a principal holds: its role claims and its derived roles. The anonymous
    principal holds none: an unsecured request names whichever role it acts as, and that is no
    change of rights -- its session ends only when cleared or past its retention."""
    if is_unsecured_user(user_id):
        return []
    return sorted({*(roles or []), *(derived or ())})


def principal(state: Any, identity: Any) -> tuple[str, list[str]]:
    """``identity``'s graph-session principal and the roles it holds, alike on every client: the
    derived roles the HTTP middleware bound with it, or, for a transport that authenticates its
    own caller, those its attributes give it (``auth.derived_roles.principal_of``)."""
    derived = identity.derived_roles
    if derived is None:
        from provisa.auth.derived_roles import principal_of

        derived = principal_of(state, identity)[1]
    return identity.user_id, claims_of(identity.user_id, identity.roles, derived)


def _sorted(items: Any) -> list:
    return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, default=str))


def _role_grants(state: Any, role_id: str) -> dict[str, Any]:
    """Everything ``role_id`` is granted in this build, its inherited grants expanded: the
    columns it is served by the one rule (``security.visibility.visible_tables``)."""
    from provisa.security.visibility import visible_tables

    inputs = state.role_build_inputs
    tables = inputs["tables"]
    role = state.roles.get(role_id)
    served = [] if role is None else visible_tables(tables, role)
    return {
        "role": role,
        "columns": _sorted(
            [t["id"], c["column_name"]] for t in served for c in t.get("columns") or []
        ),
        "writes": _sorted(
            g for t in tables for g in t.get("write_grants") or [] if g.get("role") == role_id
        ),
        "rows": _sorted(r for r in inputs["rls_rules"] if r.get("role_id") == role_id),
        "metrics": sorted(
            m["name"] for m in inputs["metrics"] if role_id in (m.get("visible_to") or [])
        ),
    }


#: Where a build's inputs keep each role's grant fingerprint, made once per build: a role's grants
#: are a pure function of them, and walking every table's columns per statement grows with the model.
_PRINTS = "graph_session_role_prints"


def _role_print(state: Any, role_id: str) -> str:
    prints = state.role_build_inputs.setdefault(_PRINTS, {})
    held = prints.get(role_id)
    if held is None:
        held = prints[role_id] = hashlib.sha256(
            json.dumps(_role_grants(state, role_id), sort_keys=True, default=str).encode()
        ).hexdigest()
    return held


def rights(state: Any, claims: list[str]) -> str:
    """The fingerprint of a principal's rights in the build bound now: the role claims it holds
    and every grant of the roles they name."""
    held = {
        "claims": sorted(claims),
        "grants": {r: _role_print(state, r) for r in role_ids(claims)},
    }
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()


async def _assigned(state: Any, user_ids: list[str]) -> dict[str, list[str]]:
    """The role claims the org assigns each of ``user_ids`` now, rendered as the auth middleware
    renders them into an identity's roles (a ``*`` domain is the bare role)."""
    from provisa.auth.role_grants import in_force
    from provisa.core.schema_org import user_role_assignments as t

    async with state.model_db.acquire() as conn:
        found = (
            await conn.execute_core(
                select(t.c.user_id, t.c.role_id, t.c.domain_id).where(
                    t.c.user_id.in_(user_ids), in_force()
                )
            )
        ).fetchall()
    out: dict[str, list[str]] = {}
    for r in found:
        out.setdefault(r.user_id, []).append(
            r.role_id if r.domain_id == "*" else f"{r.role_id}:{r.domain_id}"
        )
    return {u: sorted(c) for u, c in out.items()}


# --- the session's row ----------------------------------------------------------------------


def _session_of(user_id: str, row: Any) -> TempSession:
    session = TempSession(
        id=session_id(user_id),
        tables={
            t["name"]: TempTable(t["name"], [tuple(c) for c in t["columns"]], dict(t["serials"]))
            for t in row.tables
        },
        stored=row.stored,
        generation=row.generation,
        kept=True,
    )
    store.load(session, row.graph)
    return session


def _held(session: TempSession) -> dict[str, Any]:
    """What the row keeps of ``session``."""
    return {
        "tables": [
            {"name": t.name, "columns": [list(c) for c in t.columns], "serials": t.serials}
            for t in session.tables.values()
        ],
        "graph": store.graph_to_json(store.graph(session)),
        "stored": session.stored,
    }


def _first_generation(after: int = -1) -> int:
    """The generation a session begins at: the clock in microseconds, so one begun after a clear,
    a retention sweep or a change of rights (the row gone, or replaced) never repeats a generation
    its principal's earlier session had -- the session id is fixed, so ``id:generation`` keys what
    is kept for it. Never at or below ``after``, the generation a replaced row held."""
    return max(time.time_ns() // 1000, after + 1)


def _empty_row(
    user_id: str, claims: list[str], assigned: list[str], fingerprint: str, after: int = -1
) -> dict:
    return {
        "user_id": user_id,
        "generation": _first_generation(after),
        "used_at": datetime.now(UTC),
        "roles": sorted(claims),
        "assigned": assigned,
        "rights": fingerprint,
        **_held(TempSession(kept=True)),
    }


async def _forget(conn: Any, user_id: str) -> None:
    """Delete the statements kept of the principal's session (REQ-2446), in ``conn``'s
    transaction."""
    await conn.execute_core(delete(statements).where(statements.c.user_id == user_id))


async def _keep_statements(conn: Any, held: GraphSession) -> None:
    """Write the statements ``held`` ran to those kept of its session, in ``conn``'s transaction,
    which holds its row's exclusive lock."""
    if held.cleared:
        await _forget(conn, held.user_id)
    if held.ran:
        from provisa.encryption.runtime import encryption_service

        sealed = encryption_service()
        await conn.execute_core(
            insert(statements).values(
                [
                    {
                        "user_id": held.user_id,
                        "statement": sealed.encrypt(s.encode("utf-8")),
                        "params": sealed.encrypt(json.dumps(p).encode("utf-8")),
                    }
                    for s, p in held.ran
                ]
            )
        )


async def _end(state: Any, conn: Any, user_id: str, stored: bool) -> None:
    """Drop the principal's projected graphs (REQ-2448), its kept statements (in ``conn``'s
    transaction) and its store schema, in the org environment bound now."""
    from provisa.graph_analytics import catalog
    from provisa.pgwire import temp_exec

    await catalog.free(state, user_id)
    await _forget(conn, user_id)
    if stored:
        await temp_exec.end(TempSession(id=session_id(user_id), stored=True, kept=True), state)


@functools.cache
def _nothing_held() -> dict[str, Any]:
    """What the row of a session holding nothing keeps, as the control plane gives it back."""
    return json.loads(json.dumps(_held(TempSession(kept=True))))


def _key(state: Any, user_id: str) -> cache.Key:
    return state.tenant_db.search_path, user_id


def _written(state: Any, user_id: str, generation: int | None) -> Any:
    """The NOTIFY of a write of ``user_id``'s row, sent in the transaction that writes it."""
    return cache.notify(state.tenant_db.search_path, user_id, generation)


async def _read_alone(state: Any, user_id: str) -> Any:
    async with state.tenant_db.acquire() as conn:
        return (await conn.read_alone(select(rows).where(rows.c.user_id == user_id))).first()


async def _unlocked(
    state: Any, user_id: str, fingerprint: str
) -> tuple[cache.Held, AbstractContextManager[Any]] | None:
    """For a statement with no write clause: what the principal's row holds under the rights it
    holds now, and the order it is read in, with no row lock -- this worker's copy of the row
    (:mod:`graph_session_cache`), or the row read alone and copied. A session holding nothing is
    read in no order: a write another client makes meanwhile changes nothing it reads. One holding
    objects is read after a write of it this worker is making. None for any other -- a first
    session, one whose rights changed, or, while this worker hears no channel, one holding
    objects -- which the locked read takes."""
    sessions = cache.of(state.tenant_db)
    key = _key(state, user_id)
    while True:
        held = sessions.get(key)
        if held is None:
            ticket = sessions.ticket(key)
            row = await _read_alone(state, user_id)
            if row is None or row.rights != fingerprint:
                return None
            nothing = _nothing_held()
            empty = (row.tables, row.graph, row.stored) == (
                nothing["tables"],
                nothing["graph"],
                nothing["stored"],
            )
            held = cache.Held.of(row, empty)
            if not empty and ticket is None:
                return None
            sessions.put(key, ticket, held)
        elif held.rights != fingerprint:
            return None
        if held.empty:
            return held, nullcontext()
        order = ExitStack()
        order.enter_context(sessions.reading(key))
        if sessions.get(key) is held:
            return held, order
        # Written while this read waited: read again.
        order.close()


@asynccontextmanager
async def _read_in(state: Any, user_id: str, held: cache.Held) -> AsyncGenerator[GraphSession]:
    """The session ``held`` holds (:func:`_unlocked`), bound for one statement with no write
    clause; its last-use mark renewed first when stale, as the locked read renews it."""
    now = datetime.now(UTC)
    if held.used_at < now - cache.USE_MARKED_EVERY:
        async with state.tenant_db.acquire() as conn:
            await conn.execute_core(
                update(rows).where(rows.c.user_id == user_id).values(used_at=now)
            )
        cache.of(state.tenant_db).renewed(_key(state, user_id), held, now)
    session = GraphSession(user_id, _session_of(user_id, held), exclusive=False, from_copy=True)
    before = _held(session.session)
    token = _bound.set(session)
    temp = temp_tables.bind(session.session)
    try:
        yield session
    except BaseException:
        await undo(state)
        raise
    finally:
        temp_tables.unbind(temp)
        _bound.reset(token)
    assert not session.wrote and _held(session.session) == before, (
        "a statement with no write clause changed the graph session"
    )


@asynccontextmanager
async def session_for(
    state: Any, user_id: str, claims: list[str], *, writes: bool
) -> AsyncGenerator[GraphSession]:
    """The principal's graph session in the org environment bound now, for one statement --
    ``writes``: the statement holds a write clause -- bound as the temporary-table session its
    statements run in. A statement made within it (a write's read) is in it already and is not
    bound again. A session whose principal's rights changed is ended and a new one begun."""
    outer = _bound.get()
    if outer is not None:
        yield outer
        return
    if writes:
        refuse_shared_visitor(user_id)  # what it made, every other visitor would read
    fingerprint = rights(state, claims)
    if not writes:
        unlocked = await _unlocked(state, user_id, fingerprint)
        if unlocked is not None:
            held, order = unlocked
            with order:
                async with _read_in(state, user_id, held) as session:
                    yield session
            return
    sessions = cache.of(state.tenant_db)
    with sessions.writing(_key(state, user_id)) if writes else nullcontext():
        async with _locked(state, user_id, claims, fingerprint, writes) as session:
            yield session


async def read_statement[T](
    state: Any,
    user_id: str,
    claims: list[str],
    statement: Callable[[GraphSession], Awaitable[T]],
    failed: Callable[[T], bool] = lambda _answer: False,
) -> T:  # REQ-2176
    """``statement``, one with no write clause, run in the principal's graph session; ``failed``
    says whether an answer is a failure it answers rather than raises.

    REQ-2176 (amended 2026-11-23, sessions cached per worker) lets this worker's copy lag a write
    another worker made until its notification arrives; a write in that moment may have dropped
    what the copy names (a clear drops the session's schema). So a statement that fails bound in a
    copy is bound again under the row's shared lock, which reads the row as it is now: when the
    row has moved past the copy, the copy is dropped and the statement runs once more there,
    where it cannot lag again; when it has not, the statement's own failure is its answer. A
    statement bound in no copy, or within a statement already bound, runs once."""
    if _bound.get() is not None:
        async with session_for(state, user_id, claims, writes=False) as outer:
            return await statement(outer)
    # The copy's failure: what it raised, or the answer it failed in.
    raised: Exception | None = None
    refused: tuple[T] | None = None
    async with session_for(state, user_id, claims, writes=False) as held:
        copied = held.session.generation
        try:
            answer = await statement(held)
        except Exception as exc:  # noqa: BLE001 — raised below unless the copy had moved
            if not held.from_copy:
                raise
            raised = exc
        else:
            if not held.from_copy or not failed(answer):
                return answer
            refused = (answer,)
    async with _locked(state, user_id, claims, rights(state, claims), False) as again:
        if again.session.generation != copied:
            cache.of(state.tenant_db).invalidate(_key(state, user_id))
            return await statement(again)
    if raised is not None:
        raise raised
    assert refused is not None
    return refused[0]


@asynccontextmanager
async def _locked(
    state: Any, user_id: str, claims: list[str], fingerprint: str, writes: bool
) -> AsyncGenerator[GraphSession]:
    """:func:`session_for` under the row's lock -- shared for a statement with no write clause,
    exclusive for one with -- each write of the row told to every worker."""
    wrote_row = False
    async with state.tenant_db.acquire() as conn:
        failure: BaseException | None = None
        async with conn.transaction():
            locking = select(rows).where(rows.c.user_id == user_id)
            row = (
                await conn.execute_core(
                    locking.with_for_update() if writes else locking.with_for_update(read=True)
                )
            ).first()
            if row is None or row.rights != fingerprint:
                # A principal's first session, or one whose rights changed: begun afresh, under
                # the exclusive lock (taken again over a shared one).
                assigned = (await _assigned(state, [user_id])).get(user_id, [])
                await conn.execute_core(
                    pg_insert(rows)
                    .values(**_empty_row(user_id, claims, assigned, fingerprint))
                    .on_conflict_do_nothing(index_elements=["user_id"])
                )
                row = (await conn.execute_core(locking.with_for_update())).one()
                if row.rights != fingerprint:
                    await _end(state, conn, user_id, row.stored)
                    await conn.execute_core(
                        update(rows)
                        .where(rows.c.user_id == user_id)
                        .values(
                            **_empty_row(user_id, claims, assigned, fingerprint, row.generation)
                        )
                    )
                    row = (await conn.execute_core(locking)).one()
                await conn.execute_core(_written(state, user_id, row.generation))
                wrote_row = True
            await _wait_for_the_statement(conn)
            held = GraphSession(user_id, _session_of(user_id, row), exclusive=writes, locked=True)
            before = _held(held.session)
            _begun(held, before["graph"])
            token = _bound.set(held)
            temp = temp_tables.bind(held.session)
            try:
                yield held
            except BaseException as exc:  # noqa: BLE001 — undone and written back, then raised
                failure = exc
                await undo(state)
            finally:
                temp_tables.unbind(temp)
                _bound.reset(token)
            after = _held(held.session)
            held.changed = after != before or held.wrote
            # One undone passed through generations a plan or an answer was kept under: the row
            # moves past them, though it holds what it held.
            wrote_row = wrote_row or held.changed or held.session.generation != row.generation
            if held.changed or held.session.generation != row.generation:
                assert held.exclusive, "a statement with no write clause changed the graph session"
                await to_its_end(_write_back(state, conn, held, after, row.generation))
            else:
                await to_its_end(_keep_statements(conn, held))
        if wrote_row:
            # This worker's copy is dropped at once: its next statement reads what this wrote.
            cache.of(state.tenant_db).invalidate(_key(state, user_id))
        if failure is not None:
            raise failure
        now = datetime.now(UTC)
        if not held.changed and row.used_at < now - cache.USE_MARKED_EVERY:
            # A read is a use too, marked after its shared lock is let go: readers holding it
            # together would each wait on the others' to write the mark.
            await conn.execute_core(
                update(rows).where(rows.c.user_id == user_id).values(used_at=now)
            )


async def _wait_for_the_statement(conn: Any) -> None:
    """Let ``conn``'s transaction, which holds the row's lock, stay open while the statement runs on
    connections of its own. The server ends one idle for ``IDLE_TXN_TIMEOUT_MS`` (REQ-2006), so a
    graph that took longer to project failed as its session was written back. Its request's
    deadline ends the statement, so that much longer is allowed and no more."""
    deadline = request_deadline.current()
    if deadline is not None:
        allowed = IDLE_TXN_TIMEOUT_MS + int(deadline.remaining() * 1000)
        await conn.execute_core(
            select(func.set_config("idle_in_transaction_session_timeout", str(allowed), True))
        )


async def _write_back(
    state: Any, conn: Any, held: GraphSession, after: dict[str, Any], generation: int
) -> None:
    """Write what the session holds, ``after``, and the statements it keeps to its rows, in
    ``conn``'s transaction, past ``generation``, the row's. To its end: the store holds the
    statement's writes already."""
    await _keep_statements(conn, held)
    # Past every generation the statement passed through: each table it made or dropped advanced
    # it, and a plan it kept between was keyed by that one.
    generation = max(generation, held.session.generation) + 1
    await conn.execute_core(
        update(rows)
        .where(rows.c.user_id == held.user_id)
        .values(**after, generation=generation, used_at=datetime.now(UTC))
    )
    await conn.execute_core(_written(state, held.user_id, generation))


# --- what it holds ------------------------------------------------------------------------------


async def _rows_of(state: Any, session: TempSession, name: str) -> list[dict[str, Any]]:
    from provisa.pgwire import temp_exec

    if name not in session.tables:
        return []
    names = [c for c, _ in session.tables[name].columns]
    return [dict(zip(names, r)) for r in await temp_exec.held_rows(state, session, name)]


async def contents(state: Any, session: TempSession) -> dict[str, Any]:
    """The session's labels, each with how many of its ephemeral nodes carry it and how many
    model nodes it tags; its relationship types, each with how many relationships it has; how
    many statements are kept for its script (REQ-2446), none for one built by SPARQL alone; and
    whether it holds nothing, a gds projection (REQ-2448) included."""
    from provisa.graph_analytics import catalog

    g = store.graph(session)
    labelled = await _rows_of(state, session, store.NODE_LABELS)
    tagged = Counter(r["label"] for r in labelled if r[store.NODE_ID] not in g.node_keys)
    nodes = Counter(label for keys in g.node_keys.values() for label in keys)
    rels = Counter(r["type"] for r in await _rows_of(state, session, store.RELS))
    labels = sorted(g.labels | set(g.tag_types) | set(tagged))
    held = _bound.get()
    assert held is not None, "what a graph session holds is read in it"
    counted = select(func.count()).where(statements.c.user_id == held.user_id)
    async with state.tenant_db.acquire() as conn:
        kept = (await conn.read_alone(counted)).scalar_one()
    return {
        "labels": [
            {"label": x, "nodes": nodes[x], "tagged_model_nodes": tagged[x]} for x in labels
        ],
        "types": [{"type": t, "relationships": rels[t]} for t in sorted(g.types | set(rels))],
        "statements": kept,
        "empty": g.empty and not session.tables and not await catalog.names(state),
    }


async def script(state: Any, user_id: str, claims: list[str]) -> str:
    """The write statements that built the principal's session, in the order they ran, as one
    Cypher script (REQ-2446)."""
    from provisa.cypher.script import script as written

    # A session whose principal's rights changed is ended first, its statements with it.
    async with session_for(state, user_id, claims, writes=False):
        pass
    kept = (
        select(statements.c.statement, statements.c.params)
        .where(statements.c.user_id == user_id)
        .order_by(statements.c.id)
    )
    from provisa.encryption.runtime import encryption_service

    sealed = encryption_service()
    async with state.tenant_db.acquire() as conn:
        found = (await conn.read_alone(kept)).fetchall()
    return written(
        (
            sealed.decrypt(bytes(r.statement)).decode("utf-8"),
            json.loads(sealed.decrypt(bytes(r.params))),
        )
        for r in found
    )


# --- its end ------------------------------------------------------------------------------------


async def clear(state: Any, user_id: str) -> None:
    """End the principal's graph session in the org environment bound now: its objects are
    dropped and its row deleted, and a later statement begins a new one. Called within one of
    the principal's statements (a Cypher procedure call), it empties the bound session, which
    that statement's exclusive lock writes back."""
    refuse_shared_visitor(user_id)
    held = _bound.get()
    if held is not None and held.user_id == user_id:
        assert held.exclusive, "a graph session is cleared under its exclusive lock"
        from provisa.graph_analytics import catalog

        await catalog.free(state, user_id)
        await store.clear(state, held.session)
        held.ran.clear()
        held.cleared = True
        return
    with cache.of(state.tenant_db).writing(_key(state, user_id)):
        async with state.tenant_db.acquire() as conn:
            async with conn.transaction():
                row = (
                    await conn.execute_core(
                        select(rows.c.stored).where(rows.c.user_id == user_id).with_for_update()
                    )
                ).first()
                if row is None:
                    return
                await _end(state, conn, user_id, row.stored)
                await conn.execute_core(delete(rows).where(rows.c.user_id == user_id))
                await conn.execute_core(_written(state, user_id, None))


def _retained_since(now: datetime) -> datetime:
    from provisa.core import settings_registry

    days = int(settings_registry.value("temp_tables.graph_session_retention_days"))
    return now - timedelta(days=days)


async def sweep(state: Any, now: datetime) -> list[str]:
    """End, in the org environment bound now, each graph session unused for the retention or
    whose principal's rights changed since it was last used: a grant of its roles (this build),
    or the roles assigned to it. One a statement holds now is left for the next sweep. Returns
    the principals whose session was ended."""
    async with state.tenant_db.acquire() as conn:
        held = (
            await conn.execute_core(
                select(rows.c.user_id, rows.c.used_at, rows.c.roles, rows.c.assigned, rows.c.rights)
            )
        ).fetchall()
    if not held:
        return []
    assigned = await _assigned(state, [r.user_id for r in held])
    lapsed = [
        r.user_id
        for r in held
        if r.used_at < _retained_since(now)
        or assigned.get(r.user_id, []) != r.assigned
        or r.rights != rights(state, r.roles)
    ]
    ended: list[str] = []
    sessions = cache.of(state.tenant_db)
    for user_id in lapsed:
        with sessions.writing_if_free(_key(state, user_id)) as free:
            if not free:
                continue
            async with state.tenant_db.acquire() as conn:
                async with conn.transaction():
                    row = (
                        await conn.execute_core(
                            select(rows.c.stored)
                            .where(rows.c.user_id == user_id)
                            .with_for_update(skip_locked=True)
                        )
                    ).first()
                    if row is None:
                        continue
                    await _end(state, conn, user_id, row.stored)
                    await conn.execute_core(delete(rows).where(rows.c.user_id == user_id))
                    await conn.execute_core(_written(state, user_id, None))
        ended.append(user_id)
    if ended:
        log.info("ended %d graph session(s): %s", len(ended), ", ".join(ended))
    return ended


async def _sweep_every(state: Any) -> None:
    """One sweep of every org environment this worker holds a runtime of and runs the jobs of.
    REQ-2006: the sandbox tier would end the deployment's sessions by the rights of its own build
    of the model, and drop their objects in a store that is not theirs."""
    from provisa.core.org_ids import runs_jobs_of
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    now = datetime.now(UTC)
    for runtime in state.org_registry.runtimes():
        if not runs_jobs_of(runtime.org_id):
            continue
        org, env = set_current_org(runtime.org_id), set_current_env(runtime.env)
        try:
            await sweep(state, now)
        finally:
            reset_current_env(env)
            reset_current_org(org)


async def keep(state: Any) -> None:
    """A worker's sweep of the graph sessions, in every org environment it holds a runtime of.
    Runs until the worker stops; any worker's sweep may end any principal's session. A sweep is a
    call of its own: the keeper holds no runtime while it waits, so a deleted org's is freed."""
    import asyncio

    from provisa.pgwire.temp_keeper import BEAT_SECONDS

    while True:
        try:
            await _sweep_every(state)
        except Exception:  # noqa: BLE001 — the sweep outlives a pass that failed; it says so
            log.exception("graph session sweep failed; it runs again")
        await asyncio.sleep(BEAT_SECONDS)
