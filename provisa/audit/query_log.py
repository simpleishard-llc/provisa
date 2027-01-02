# Copyright (c) 2026 Kenneth Stott
# Canary: 647a99d1-2725-4f2b-bca6-57c1dee08c63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SOC2 append-only query audit log."""

# Requirements: REQ-074

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Integer,
    LargeBinary,
    Text,
    bindparam,
    cast,
    column,
    exists,
    func,
    insert,
    literal,
    null,
    select,
    table,
    update,
)

from provisa.core import identity_caches
from provisa.core.schema_org import query_audit_gap, query_audit_log, query_audit_start

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from datetime import datetime

    from sqlalchemy import Column, ColumnClause, Select, Subquery, Table
    from sqlalchemy.sql.dml import Insert

    from provisa.core.database import Database
    from provisa.encryption import EncryptionService
    from provisa.security.redaction import StatementLanguage

AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS query_audit_log (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT,
    user_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    query_hash TEXT NOT NULL,
    query_text_enc BYTEA,
    table_ids JSONB NOT NULL DEFAULT '[]',
    table_names JSONB NOT NULL,
    source TEXT NOT NULL,
    status_code INT NOT NULL,
    duration_ms INT NOT NULL,
    route TEXT,
    row_count INT,
    trace_id TEXT,
    model_stamp BIGINT,
    model_commit TEXT,
    enforced JSONB,
    route_reason TEXT,
    sources JSONB,
    data_age JSONB,
    region TEXT NOT NULL,
    as_of TEXT,
    as_recorded TEXT,
    logged_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage TEXT,
    bytes_sent BIGINT
);

DO $$ BEGIN
    CREATE RULE no_delete_audit AS ON DELETE TO query_audit_log DO INSTEAD NOTHING;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- An UPDATE does nothing, except the one an account's erasure makes: user_id, and only
-- user_id, goes from a person's id to that id's tombstone (org_membership.tombstone_id, computed
-- here the same way), so the entry stays and stops naming anyone. A tombstone is never rewritten.
-- CREATE OR REPLACE, never only on create: a database made under the unconditional rule gets this
-- one the next time its schema is initialized.
CREATE OR REPLACE RULE no_update_audit AS ON UPDATE TO query_audit_log
    WHERE NOT (
        OLD.user_id NOT LIKE 'deleted-user-%'
        AND NEW.user_id = 'deleted-user-'
            || left(encode(sha256(convert_to(OLD.user_id, 'UTF8')), 'hex'), 16)
        AND (to_jsonb(NEW) - 'user_id') = (to_jsonb(OLD) - 'user_id')
    )
    DO INSTEAD NOTHING;

CREATE INDEX IF NOT EXISTS idx_audit_tenant_time ON query_audit_log (tenant_id, logged_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user_time ON query_audit_log (user_id, logged_at DESC);

-- A statement's start, committed before it runs (Guaranteed). Its outcome is the
-- query_audit_log row of the same id: no row of either table is ever updated.
CREATE TABLE IF NOT EXISTS query_audit_start (
    id BIGINT PRIMARY KEY,
    tenant_id TEXT,
    user_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    query_hash TEXT NOT NULL,
    query_text_enc BYTEA,
    table_ids JSONB NOT NULL,
    table_names JSONB NOT NULL,
    source TEXT NOT NULL,
    region TEXT NOT NULL,
    model_stamp BIGINT,
    trace_id TEXT,
    started_at TIMESTAMPTZ NOT NULL
);

DO $$ BEGIN
    CREATE RULE no_delete_audit_start AS ON DELETE TO query_audit_start DO INSTEAD NOTHING;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- The one update an account's erasure makes, as no_update_audit above.
CREATE OR REPLACE RULE no_update_audit_start AS ON UPDATE TO query_audit_start
    WHERE NOT (
        OLD.user_id NOT LIKE 'deleted-user-%'
        AND NEW.user_id = 'deleted-user-'
            || left(encode(sha256(convert_to(OLD.user_id, 'UTF8')), 'hex'), 16)
        AND (to_jsonb(NEW) - 'user_id') = (to_jsonb(OLD) - 'user_id')
    )
    DO INSTEAD NOTHING;

CREATE INDEX IF NOT EXISTS idx_audit_start_tenant_time
    ON query_audit_start (tenant_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_start_user_time
    ON query_audit_start (user_id, started_at DESC);

-- A period the log is missing records for, and how many (Best effort).
CREATE TABLE IF NOT EXISTS query_audit_gap (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT,
    region TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ NOT NULL,
    missing BIGINT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$ BEGIN
    CREATE RULE no_delete_audit_gap AS ON DELETE TO query_audit_gap DO INSTEAD NOTHING;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

CREATE OR REPLACE RULE no_update_audit_gap AS ON UPDATE TO query_audit_gap DO INSTEAD NOTHING;

CREATE INDEX IF NOT EXISTS idx_audit_gap_tenant_time ON query_audit_gap (tenant_id, started_at DESC);
"""


def org_schema_ddl() -> list[str]:
    """REQ-2006: what this module creates in an org's schema (schema_org.ddl_fingerprint)."""
    return [AUDIT_SCHEMA_SQL]


async def init_audit_schema(
    pool: "Database",
    org_id: str = "default",
    env: str | None = None,
    *,
    region: str | None = None,  # REQ-1922: the record a region keeps, in its own schema
) -> None:  # REQ-074, REQ-1488
    from provisa.core.db import _validate_org_id, schema_lock_key
    from provisa.core.environments import org_schema

    _validate_org_id(org_id)
    # REQ-1488: an environment is a schema of its own, so its query audit log is the one in its
    # own schema — an environment's reads are not entries in prod's log.
    schema_name = org_schema(org_id, env, region=region)
    if pool.search_path != schema_name:
        pool = pool.laying_out(schema_name)
    async with pool.acquire() as conn:
        # Same advisory lock id as init_schema (provisa/core/db.py) — both bootstrap relations into
        # org_<id>, and two callers can run them concurrently for one org (provision_org runs
        # outside the org registry's per-org lock, so a request that lazily builds the same org's
        # runtime overlaps it). CREATE TABLE IF NOT EXISTS is NOT race-safe in PostgreSQL: two
        # transactions both pass the catalog check and the loser raises DuplicateTable. Serialize.
        async with conn.advisory_lock(schema_lock_key(schema_name)):
            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema_name}")
            await conn.execute(f"SET search_path TO {schema_name}")
            # multi-statement script (CREATE TABLE + DO $$ RULEs + indexes); raw
            # asyncpg runs it natively, the Database shim auto-routes to the driver.
            await conn.execute(AUDIT_SCHEMA_SQL)


# Each model table list's names by id, and the names each statement's ids came to: kept by the
# list's identity, with the list itself held so the identity cannot be reused. The model publishes
# a new list when its tables change and never edits one in place (an audit record already reads
# the list later, on the writer thread, as the tables were when its statement ran). REQ-2403: the
# writer named every row by walking the whole list, about 25 µs a row at 300 tables.
_NAMED_LISTS = 16
_NAMED_STATEMENTS = 1024
_named: dict[int, tuple[Sequence[dict], dict[str, str], dict[tuple[str, ...], list[str]]]] = (
    identity_caches.registered({})
)
_named_lock = threading.Lock()


def _names_of(tables: Sequence[dict]) -> tuple[dict[str, str], dict[tuple[str, ...], list[str]]]:
    held = _named.get(id(tables))
    if held is not None and held[0] is tables:
        return held[1], held[2]
    by_id = {str(t["id"]): f"{t['source_id']}.{t['schema_name']}.{t['table_name']}" for t in tables}
    statements: dict[tuple[str, ...], list[str]] = {}
    with _named_lock:
        if len(_named) >= _NAMED_LISTS:
            # Lists of models no longer served; the ones in use are indexed again on next use.
            _named.clear()
        identity_caches.keep(_named, tables, (tables, by_id, statements))
    return by_id, statements


def qualified_table_names(table_ids: Sequence[int | str], tables: Sequence[dict]) -> list[str]:
    """Each of ``table_ids`` by its qualified name (``source.schema.table``), in the same order,
    from ``tables`` -- the model's registered tables as they were when the statement ran. An id
    that is not among them is refused by name: the row would otherwise name a table it cannot."""
    by_id, statements = _names_of(tables)
    key = tuple(str(t) for t in table_ids)
    names = statements.get(key)
    if names is None:
        missing = [t for t in key if t not in by_id]
        if missing:
            raise ValueError(
                f"audit row names table id(s) {', '.join(missing)}, which the model the statement "
                "ran under does not hold"
            )
        names = [by_id[t] for t in key]
        if len(statements) >= _NAMED_STATEMENTS:
            statements.clear()  # ad hoc statements' table sets; a served one is named again
        statements[key] = names
    return list(names)


async def log_query(  # REQ-074, REQ-689
    pool: "Database",
    *,
    tenant_id: str | None,
    user_id: str,
    role_id: str,
    query_text: str,
    # The language query_text is written in (redact_statement).
    language: StatementLanguage,
    # registered_tables ids (ints) from the pipeline; the ops_table_usage view casts each
    # element to BIGINT. Sequence keeps older str-keyed callers (tests, fixtures) type-clean.
    table_ids: Sequence[int | str],
    # Each of table_ids' tables by its qualified name, in the same order (qualified_table_names).
    table_names: Sequence[str],
    source: str,
    status_code: int,
    duration_ms: int,
    encryption: "EncryptionService",
    region: str,
    trace_id: str | None = None,
) -> None:
    """Append an audit row. The query text is stored ENCRYPTED (REQ-689) — query text
    can reveal schema shape and data intent — and the plaintext SHA hash is kept for
    indexing/dedup. Pass NullEncryption in dev/test; a real provider in production.

    REQ-886: when this row is written under a UDF's minted session, trace_id adopts the
    invocation's ambient correlation id so the audit row joins back to the engine-side UDF
    trace. An explicit trace_id wins; otherwise the ambient UDF correlation id (if any) is used."""
    from provisa.otel_compat import current_udf_correlation_id

    if len(table_names) != len(table_ids):
        raise ValueError(
            f"audit row has {len(table_ids)} table id(s) and {len(table_names)} table name(s); "
            "each id is named, in the same order"
        )
    # REQ-2087: redacted before it is hashed or encrypted, as the batch writer does.
    from provisa.security.redaction import redact_statement

    query_text = redact_statement(query_text, tenant_id, language)
    query_hash = hashlib.sha256(query_text.encode()).hexdigest()
    query_text_enc = encryption.encrypt(query_text.encode("utf-8"))
    async with pool.acquire() as conn:
        await conn.execute_core(
            insert(query_audit_log).values(
                tenant_id=tenant_id,
                user_id=user_id,
                role_id=role_id,
                query_hash=query_hash,
                # Binary column takes bytes directly; JSON table_ids takes the list directly.
                query_text_enc=query_text_enc,
                table_ids=list(table_ids),
                table_names=list(table_names),
                source=source,
                status_code=status_code,
                duration_ms=duration_ms,
                region=region,
                trace_id=trace_id if trace_id is not None else current_udf_correlation_id(),
            )
        )


#: The batch a statement sends, read as it runs. ``Select.params`` would copy the whole statement for
#: each batch, about as much CPU as all else the batch costs (REQ-2403).
_sent: "ContextVar[str]" = ContextVar("provisa_audit_batch")


def _batch(columns: "Sequence[Column[Any]]", *further: "ColumnClause[Any]") -> Any:
    """``json_to_recordset(:rows)`` with ``columns`` and ``further``: the rows of a batch, as one
    bound value."""
    return (
        func.json_to_recordset(cast(bindparam("rows", type_=Text(), callable_=_sent.get), JSON))
        .table_valued(
            *(
                column(c.name, Text() if isinstance(c.type, LargeBinary) else c.type)
                for c in columns
            ),
            *further,
        )
        .render_derived(name="batch", with_types=True)
    )


def _given(rows: Any, c: "Column[Any]") -> Any:
    """Column ``c`` of :func:`_batch`: JSON carries no bytes, so a binary one travels as hex."""
    return func.decode(rows.c[c.name], "hex") if isinstance(c.type, LargeBinary) else rows.c[c.name]


#: What a gap entry is given; its id and when it was recorded are the store's.
GAP_KEYS = ("tenant_id", "region", "started_at", "ended_at", "missing")

#: The sequence both a statement's start and its outcome take their id from (REQ-2410).
_NEXT_ID = func.nextval(func.pg_get_serial_sequence("query_audit_log", "id"))


def _append_statement(*, once: bool = False) -> "Insert":
    """``INSERT INTO query_audit_log (...) SELECT ... FROM json_to_recordset(:rows)``: a batch of
    any size is this one statement with one value, so it is compiled and prepared once. An
    executemany bound, sent and read the result of each row on its own (REQ-2403). A row whose
    statement's start was recorded takes that start's id (REQ-2410), any other the next one.
    ``once``: a row the log holds already is left out. One without a start is known by its org, its
    time to the microsecond, its role, its surface, its text's hash, its status and its duration;
    not by its user, whose id an erasure replaces (REQ-1312)."""
    columns = list(query_audit_log.columns)
    rows = _batch(columns)
    appended = select(
        *(
            func.coalesce(rows.c.id, _NEXT_ID) if c.name == "id" else _given(rows, c)
            for c in columns
        )
    )
    if once:
        held = query_audit_log.alias("held")
        same = (
            "tenant_id",
            "logged_at",
            "role_id",
            "source",
            "query_hash",
            "status_code",
            "duration_ms",
        )
        # Two conditions, each answered by an index of its own.
        appended = appended.where(
            ~exists().where(held.c.id == rows.c.id),
            ~exists().where(*(held.c[n] == rows.c[n] for n in same)),
        )
    return insert(query_audit_log).from_select([c.name for c in columns], appended)


def _start_statement() -> "Select[Any]":
    """The insert of a batch of starts, answering each one's id by its place ``n`` in the batch."""
    columns = [c for c in query_audit_start.columns if c.name != "id"]
    rows = _batch(columns, column("n", Integer()))
    batch = (
        select(_NEXT_ID.label("id"), rows.c.n, *(_given(rows, c).label(c.name) for c in columns))
        .cte("numbered")
        .prefix_with("MATERIALIZED")
    )
    written = (
        insert(query_audit_start)
        .from_select(
            ["id", *(c.name for c in columns)],
            select(batch.c.id, *(batch.c[c.name] for c in columns)),
        )
        .cte("written")
    )
    return select(batch.c.n, batch.c.id).add_cte(written)


def _gap_statement() -> "Insert":
    """The insert of one gap entry, unless the log holds the same one."""
    columns = [query_audit_gap.c[n] for n in GAP_KEYS]
    given = {c.name: cast(bindparam(c.name, type_=c.type), c.type) for c in columns}
    return insert(query_audit_gap).from_select(
        [c.name for c in columns],
        select(*given.values()).where(
            ~exists().where(*(c.is_not_distinct_from(given[c.name]) for c in columns))
        ),
    )


@dataclass(frozen=True)
class Written:
    """What a write to the log did, for one whose commit went unanswered: its transaction, by the
    number the server's locks know it by, and the last id it gave (None: it added no row)."""

    transaction: int
    log: "Table"
    id: int | None


#: Told of each write of the current call before its commit is asked for: a call that then fails may
#: have made it, and :func:`log_landed` tells. One that raises keeps the write from being committed.
committing: "ContextVar[Callable[[Written], None] | None]" = ContextVar(
    "provisa_audit_committing", default=None
)


def _marked(append: "Insert") -> "Select[Any]":
    """``append``, answering what :class:`Written` holds."""
    written = append.returning(append.table.c.id).cte("written")
    return select(
        func.max(written.c.id), func.mod(func.txid_current(), literal(2**32, BigInteger()))
    )


_APPEND = _marked(_append_statement())
_APPEND_ONCE = _marked(_append_statement(once=True))
_START = _start_statement()
_APPEND_GAP = _marked(_gap_statement())
ROW_KEYS = {c.name for c in query_audit_log.columns}
_START_KEYS = {c.name for c in query_audit_start.columns} - {"id"}


def _checked(row: dict, keys: set[str], table: str) -> dict:
    if row.keys() != keys:
        raise ValueError(f"audit row does not give {table}'s columns: {sorted(row.keys() ^ keys)}")
    return {**row, "query_text_enc": row["query_text_enc"].hex()}


async def _write(pool: "Database", log: "Table", *appends: "Select[Any]") -> None:
    """Run ``appends`` (:func:`_marked`) in one transaction, noted in :data:`committing` before it
    is committed."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            ids: list[int] = []
            transaction = 0
            for append in appends:
                last, transaction = (await conn.execute_core(append)).one()
                if last is not None:
                    ids.append(last)
            asked = committing.get()
            if asked is not None:
                asked(Written(int(transaction), log, max(ids, default=None)))


async def transactions_running(pool: "Database", transactions: Sequence[int]) -> bool:
    """Whether the server still has one of ``transactions`` (:class:`Written`) open. Each holds the
    lock on its own number until it has ended, one that waits to be replicated as it commits
    included."""
    locks = table(
        "pg_locks",
        column("locktype"),
        column("transactionid"),
        column("granted"),
        schema="pg_catalog",
    )
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(func.count())
            .select_from(locks)
            .where(
                locks.c.locktype == "transactionid",
                locks.c.granted,
                cast(cast(locks.c.transactionid, Text()), BigInteger()).in_(transactions),
            )
        )
        return bool(result.scalar())


async def log_landed(pool: "Database", written: Written) -> bool | None:
    """Whether ``written`` was committed. None: its transaction has not
    ended yet, and until it has nothing it may have written is written again."""
    if await transactions_running(pool, [written.transaction]):
        return None
    if written.id is None:
        return True
    # A statement of its own, begun once the transaction is known to have ended: it sees its rows.
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(func.count()).select_from(written.log).where(written.log.c.id == written.id)
        )
        return bool(result.scalar())


async def log_queries(pool: "Database", rows: list[dict]) -> None:  # REQ-074, REQ-689
    """Append a batch of audit rows in one round of the store (the audit writer's insert,
    :mod:`provisa.audit.writer`): one prepared INSERT carrying every row (:func:`_append_statement`),
    one commit. Each row is already complete: query text encrypted, hash computed, ``logged_at``
    the time its statement finished, ``id`` its start's (REQ-2410) or None."""
    with _sending(_log_batch(rows)):
        await _write(pool, query_audit_log, _APPEND)


def _log_batch(rows: list[dict]) -> list[dict]:
    return [
        {**_checked(row, ROW_KEYS, "query_audit_log"), "logged_at": row["logged_at"].isoformat()}
        for row in rows
    ]


@contextlib.contextmanager
def _sending(batch: list[dict]) -> "Iterator[None]":
    """Within the block ``batch`` is what a statement of :func:`_batch` sends."""
    token = _sent.set(json.dumps(batch))
    try:
        yield
    finally:
        _sent.reset(token)


async def log_kept(pool: "Database", rows: list[dict]) -> None:  # REQ-2410
    """Append the rows a process kept at its stop, less those the log holds already: one may have
    been committed as that process, or an earlier one entering them, was ended."""
    with _sending(_log_batch(rows)):
        await _write(pool, query_audit_log, _APPEND_ONCE)


async def users_named(
    pool: "Database", tenant_id: str | None, first: "datetime", last: "datetime"
) -> set[str]:
    """Whom the log's entries of one org between ``first`` and ``last`` name."""
    log = query_audit_log.c
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(log.user_id)
            .where(log.tenant_id == tenant_id, log.logged_at.between(first, last))
            .distinct()
        )
        return {user_id for (user_id,) in result.fetchall()}


async def name_erased(
    pool: "Database", tenant_id: str | None, user_id: str, first: "datetime", last: "datetime"
) -> None:
    """Give the log's entries of ``user_id`` in one org between ``first`` and ``last`` the
    tombstone of that id: the one update the log takes (REQ-1312)."""
    from provisa.core.org_membership import tombstone_id

    log = query_audit_log.c
    async with pool.acquire() as conn:
        await conn.execute_core(
            update(query_audit_log)
            .where(
                log.user_id == user_id,
                log.tenant_id == tenant_id,
                log.logged_at.between(first, last),
            )
            .values(user_id=tombstone_id(user_id))
        )


async def log_schema_exists(pool: "Database") -> bool:
    """Whether the schema the log is in is there: an org's deletion drops it. A store without
    schemas keeps the log of the one org it holds."""
    schemas = table("pg_namespace", column("nspname"), schema="pg_catalog")
    async with pool.acquire() as conn:
        if not conn.capabilities.schemas:
            return True
        result = await conn.execute_core(
            select(schemas.c.nspname).where(schemas.c.nspname == pool.search_path)
        )
        return result.scalar() is not None


async def log_starts(pool: "Database", rows: list[dict]) -> list[int]:  # REQ-2410
    """Commit the starts of ``rows``, in one statement and one commit, and answer their ids in the
    same order. With none it asks whether the store takes a commit: a transaction that wrote nothing
    ends at once where one that did waits (for a standby that is away), so this one writes a message
    that nothing reads."""
    batch = [
        {
            **_checked(row, _START_KEYS, "query_audit_start"),
            "started_at": row["started_at"].isoformat(),
            "n": n,
        }
        for n, row in enumerate(rows)
    ]
    async with pool.acquire() as conn:
        async with conn.transaction():
            with _sending(batch):
                result = await conn.execute_core(_START)
            if not rows:
                await conn.execute_core(
                    select(func.pg_logical_emit_message(True, "provisa.audit", ""))
                )
            ids = {n: audit_id for n, audit_id in result.fetchall()}
    return [ids[n] for n in range(len(rows))]


def statements_run() -> "Subquery":  # REQ-2410
    """What an export of the log reads: every row, and every statement whose start is recorded with
    no outcome, at the time it started, with no status or duration and its ``outcome`` unknown."""
    log, start = query_audit_log.c, query_audit_start.c
    recorded = select(
        log.id,
        log.tenant_id,
        log.user_id,
        log.role_id,
        log.query_hash,
        log.table_ids,
        log.source,
        log.status_code,
        log.duration_ms,
        log.logged_at,
        literal("recorded").label("outcome"),
    )
    unknown = select(
        start.id,
        start.tenant_id,
        start.user_id,
        start.role_id,
        start.query_hash,
        start.table_ids,
        start.source,
        null(),
        null(),
        start.started_at,
        literal("unknown"),
    ).where(~exists().where(log.id == start.id))
    return recorded.union_all(unknown).subquery("statements_run")


async def log_gaps(pool: "Database", rows: list[dict]) -> None:  # REQ-2410
    """Append the gap entries ``rows``: a period, and how many records the log lacks for it. One the
    log holds already is left out: a process may end, or a call be cut off, as it commits."""
    await _write(pool, query_audit_gap, *(_APPEND_GAP.params(**row) for row in rows))


async def read_query_text(  # REQ-689
    pool: "Database", audit_id: int, encryption: "EncryptionService"
) -> str | None:
    """Decrypt and return the query text for one audit row (authorised admin read).

    Callers MUST gate this on ``view_governance``; decryption is only meaningful with
    the provider/key that wrote the row. Returns None when the row or column is absent.
    """
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            # REQ-2410: a statement whose outcome is unknown has its start alone.
            select(query_audit_log.c.query_text_enc)
            .where(query_audit_log.c.id == audit_id)
            .union_all(
                select(query_audit_start.c.query_text_enc).where(query_audit_start.c.id == audit_id)
            )
            .limit(1)
        )
        row = result.fetchone()
    if row is None or row[0] is None:
        return None
    return encryption.decrypt(bytes(row[0])).decode("utf-8")
