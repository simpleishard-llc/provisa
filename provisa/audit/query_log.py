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

import hashlib
import json
import threading
from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import JSON, LargeBinary, Text, bindparam, cast, column, func, insert, select

from provisa.core.schema_org import query_audit_log

if TYPE_CHECKING:
    from sqlalchemy.sql.dml import Insert

    from provisa.core.database import Database
    from provisa.encryption import EncryptionService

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
    stage TEXT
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
_named: dict[int, tuple[Sequence[dict], dict[str, str], dict[tuple[str, ...], list[str]]]] = {}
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
        _named[id(tables)] = (tables, by_id, statements)
    return by_id, statements


def forget_tables(tables: Sequence[dict]) -> None:
    """Drop the names held of ``tables``, a model's that is served no more, and the list itself: a
    deleted org's stayed until sixteen later models had been named (REQ-2149). A row of it written
    after this names them again."""
    with _named_lock:
        _named.pop(id(tables), None)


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
    # registered_tables ids (ints) from the pipeline; the ops_table_usage view casts each
    # element to INTEGER. Sequence keeps older str-keyed callers (tests, fixtures) type-clean.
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
    from provisa.security.redaction import redact

    query_text = redact(query_text, tenant_id)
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


def _append_statement() -> "Insert":
    """``INSERT INTO query_audit_log (...) SELECT ... FROM json_to_recordset(:rows)``: a batch of
    any size is this one statement with one value, so it is compiled and prepared once. An
    executemany bound, sent and read the result of each row on its own (REQ-2403). JSON carries no
    bytes: the encrypted query text travels as hex."""
    columns = [c for c in query_audit_log.columns if c.name != "id"]
    rows = (
        func.json_to_recordset(cast(bindparam("rows", type_=Text()), JSON))
        .table_valued(
            *(
                column(c.name, Text() if isinstance(c.type, LargeBinary) else c.type)
                for c in columns
            )
        )
        .render_derived(name="batch", with_types=True)
    )
    return insert(query_audit_log).from_select(
        [c.name for c in columns],
        select(
            *(
                func.decode(rows.c[c.name], "hex")
                if isinstance(c.type, LargeBinary)
                else rows.c[c.name]
                for c in columns
            )
        ),
    )


_APPEND = _append_statement()
_ROW_KEYS = {c.name for c in query_audit_log.columns} - {"id"}


async def log_queries(pool: "Database", rows: list[dict]) -> None:  # REQ-074, REQ-689
    """Append a batch of audit rows in one round of the store (the audit writer's insert,
    :mod:`provisa.audit.writer`): one prepared INSERT carrying every row (:func:`_append_statement`),
    one commit. Each row is already complete: every column but ``id`` given, query text encrypted,
    hash computed, ``logged_at`` the time its statement finished."""
    batch = []
    for row in rows:
        if row.keys() != _ROW_KEYS:
            raise ValueError(
                f"audit row does not give query_audit_log's columns: {sorted(row.keys() ^ _ROW_KEYS)}"
            )
        batch.append(
            {
                **row,
                "query_text_enc": row["query_text_enc"].hex(),
                "logged_at": row["logged_at"].isoformat(),
            }
        )
    async with pool.acquire() as conn:
        await conn.execute_core_many(_APPEND, [{"rows": json.dumps(batch)}])


async def read_query_text(  # REQ-689
    pool: "Database", audit_id: int, encryption: "EncryptionService"
) -> str | None:
    """Decrypt and return the query text for one audit row (authorised admin read).

    Callers MUST gate this on ``view_governance``; decryption is only meaningful with
    the provider/key that wrote the row. Returns None when the row or column is absent.
    """
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(query_audit_log.c.query_text_enc).where(query_audit_log.c.id == audit_id)
        )
        row = result.fetchone()
    if row is None or row[0] is None:
        return None
    return encryption.decrypt(bytes(row[0])).decode("utf-8")
