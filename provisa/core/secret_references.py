# Copyright (c) 2026 Kenneth Stott
# Canary: 61400649-c176-4903-82d5-a9068dae6a51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where an org's stored values name one of its secrets (REQ-1918).

An org secret is referred to by text: ``${secret:NAME}`` in a source's password reference, its
host or path, a hint, a webhook header, a setting. A secret is deleted only when nothing stored
in the org names it, so the delete asks here first and is refused with the list.

The search is over STORED ROWS: every text and JSON column of every model-store table in each
environment schema of the org, and of the org's own rows in the platform plane. The columns come from the
schema's own definitions (``schema_org.metadata``, ``schema_admin.metadata``), so a column added
later is searched without anything being registered for it. It runs only when a secret is being
deleted. It compares stored text with the reference's literal text; it never resolves a
reference.

Two columns hold what they store ENCRYPTED and are resolved for references at the moment they
are used: an API source's auth config and an org's own service keys. A reference can therefore
live inside them, so for these two — and only these — the check decrypts each value in memory,
as the server already does at call time, and looks for the literal. Nothing decrypted is
returned, logged or put in a refusal: a hit names the row like any other. A value that cannot be
decrypted is never read as "no reference": that row is named in the refusal as unreadable.
"""

# Requirements: REQ-1918, REQ-1558

from __future__ import annotations

import re

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, LargeBinary, String, Text, cast, select, union_all
from sqlalchemy import Table as SATable

from provisa.core import schema_admin, schema_org

if TYPE_CHECKING:
    from collections.abc import Mapping

    from provisa.core.database import Connection, Database

#: Encrypted columns whose plaintext is resolved for secret references when it is used, so a
#: reference CAN live inside them. These are decrypted in memory by the check and searched.
SEARCHED_DECRYPTED: dict[tuple[str, str], str] = {
    ("api_sources", "auth"): (
        "an API source's auth config; its fields are resolved at call time "
        "(provisa/api_source/caller.py)"
    ),
    ("org_secrets", "value_enc"): (
        "an org's own service keys; the value is resolved when read (provisa/core/org_secrets.py)"
    ),
}

#: Columns that are NOT searched, each with why. They hold ciphertext or bytes that are never
#: resolved as a secret reference, so none can take effect there.
NOT_SEARCHED: dict[tuple[str, str], str] = {
    # --- an environment's schema ---
    ("rls_rules", "filter_expr"): (
        "a row filter's SQL predicate, encrypted at rest; a predicate is never resolved as a "
        "secret reference, so none can take effect there"
    ),
    ("table_write_grants", "rows_expr"): (
        "a write restriction's rows predicate, encrypted at rest; a predicate is never resolved as a "
        "secret reference, so none can take effect there"
    ),
    ("table_write_grants", "check_expr"): (
        "a write restriction's check predicate, encrypted at rest; a predicate is never resolved as a "
        "secret reference, so none can take effect there"
    ),
    ("query_audit_log", "query_text_enc"): (
        "the text of a statement someone ran, encrypted at rest; a record of the past, never "
        "resolved"
    ),
    ("query_audit_start", "query_text_enc"): (
        "the text of a statement someone started, encrypted at rest; a record of the past, never "
        "resolved"
    ),
    ("reference_documents", "pending_content"): (
        "an uploaded file's bytes waiting to be read into passages; a document's content, never "
        "resolved as a reference, and gone when it is indexed or the document is removed"
    ),
    # REQ-2389: kept so a reading-profile correction applies without the file.
    ("reference_documents", "reading_lines"): (
        "a PDF's text lines, compressed, kept so a steward's reading-profile correction is applied "
        "without the file; a document's content, never resolved as a reference"
    ),
    # REQ-2448: state, so the environment's model handle does not read its table either.
    ("graph_projections", "graph"): (
        "a projected graph's nodes and relationships, compressed; data a query returned, never "
        "resolved as a reference, and gone when the graph session ends"
    ),
    # --- the platform plane ---
    ("secrets_store", "value"): "the vault's own envelope: the secrets themselves",
    ("org_code_bundles", "archive"): (
        "a code source's uploaded code archive; code, never resolved as a reference"
    ),
    ("org_config", "encrypted_dek"): "key material",
    ("org_config", "iv"): "key material",
    ("org_config", "ciphertext"): "the org's encrypted configuration blob",
    ("org_encryption_keys", "wrapped_key"): "key material",
    ("orgs", "engine_url_enc"): "the org's engine DSN, encrypted at rest; used as it is stored",
    ("orgs", "storage_url_enc"): "the org's store DSN, encrypted at rest; used as it is stored",
    ("orgs", "branding_logo"): "an image",
    ("source_sign_ins", "verifier"): (
        "a pending sign-in's one-time code verifier, sealed by the vault's cipher; random, "
        "never resolved as a reference, and gone when the sign-in is"
    ),
}

#: Platform-plane tables that belong to the vault itself and are never a "reference".
_VAULT_TABLES = frozenset({"secrets_store"})

#: The column that names a row to an operator, in the order tried.
_NAME_COLUMNS = ("name", "table_name", "column_name", "title", "key")


@dataclass(frozen=True)
class SecretReference:
    """One stored value that names the secret: the row's table, its key and the name an operator
    knows it by, the column, and the environment it is in (None for the org's platform rows)."""

    table: str
    id: Any
    name: str
    column: str
    environment: str | None
    #: The value is encrypted and could not be decrypted, so whether it names the secret is not
    #: known. It blocks the delete: an unreadable value is never taken for "no reference".
    unreadable: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.table,
            "id": self.id,
            "name": self.name,
            "column": self.column,
            "environment": self.environment,
            "unreadable": self.unreadable,
        }


def _model_tables() -> list[SATable]:
    """The environment tables the search reads: the model store's (REQ-1919, REQ-1922).

    Each environment is searched through its model handle, which refuses a region's state and
    record tables. Those hold what a region did (builds, change events, the request record), not
    a stored value that is resolved as a secret reference, so no reference can take effect there.
    """
    from provisa.core.store_sides import RECORD, STATE

    return [t for t in schema_org.metadata.sorted_tables if t.name not in STATE | RECORD]


def _platform_tables() -> list[SATable]:
    """The platform tables the search reads: the registry's, through ``admin_db`` (REQ-1922).

    The registry handle refuses the deployment's operating state (``platform_state_db``:
    cluster nodes, coordinator catalogs, running sinks). That holds what the deployment is doing,
    not a stored value resolved as a secret reference, so no reference can take effect there. The
    vault itself holds the secrets, not references to them.
    """
    from provisa.core.platform_state import TABLES as PLATFORM_STATE

    return [
        t
        for t in schema_admin.metadata.sorted_tables
        if t.name not in _VAULT_TABLES and t.name not in PLATFORM_STATE
    ]


def reference_text(name: str) -> str:
    """The literal text that refers to the org secret ``name``."""
    return "${secret:" + name + "}"


def searched_columns(table: SATable) -> list[Any]:
    """The columns of ``table`` this search reads: its text and JSON columns. Binary columns are
    ciphertext and are the ones listed in :data:`NOT_SEARCHED`."""
    return [
        column
        for column in table.columns
        if isinstance(column.type, (Text, String, JSON))
        and (table.name, column.name) not in NOT_SEARCHED
    ]


def decrypted_columns(table: SATable) -> list[Any]:
    """The encrypted columns of ``table`` the check decrypts in memory and searches."""
    return [c for c in table.columns if (table.name, c.name) in SEARCHED_DECRYPTED]


def binary_columns(metadata: Any) -> set[tuple[str, str]]:
    """Every binary column the given schema defines — what :data:`NOT_SEARCHED` must account for."""
    return {
        (table.name, column.name)
        for table in metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, LargeBinary)
    }


async def _in_table(
    conn: "Connection", table: SATable, literal: str, *, environment: str | None, where: Any = None
) -> list[SecretReference]:
    columns = searched_columns(table)
    if not columns:
        return []
    key = list(table.primary_key.columns)
    named = next((table.c[n] for n in _NAME_COLUMNS if n in table.c), None)
    found: list[SecretReference] = []
    for column in columns:
        statement = select(*key, *([named] if named is not None else [])).where(
            cast(column, Text).contains(literal, autoescape=True)
        )
        if where is not None:
            statement = statement.where(where)
        for row in (await conn.execute_core(statement)).fetchall():
            ident = row[0] if len(key) == 1 else tuple(row[: len(key)])
            found.append(
                SecretReference(
                    table=table.name,
                    id=ident if not isinstance(ident, tuple) else list(ident),
                    name=str(row[len(key)]) if named is not None else str(ident),
                    column=column.name,
                    environment=environment,
                )
            )
    for column in decrypted_columns(table):
        statement = select(*key, *([named] if named is not None else []), column).where(
            column.is_not(None)
        )
        if where is not None:
            statement = statement.where(where)
        for row in (await conn.execute_core(statement)).fetchall():
            ident = row[0] if len(key) == 1 else list(row[: len(key)])
            verdict = _names_it(row[-1], literal)
            if verdict is False:
                continue
            found.append(
                SecretReference(
                    table=table.name,
                    id=ident,
                    name=str(row[len(key)]) if named is not None else str(ident),
                    column=column.name,
                    environment=environment,
                    unreadable=verdict is None,
                )
            )
    return found


def _names_it(ciphertext: Any, literal: str) -> bool | None:
    """Whether the encrypted value names the secret: True or False, or None when it cannot be
    decrypted. The plaintext lives only inside this function; nothing of it leaves."""
    from cryptography.exceptions import InvalidTag

    from provisa.encryption.runtime import encryption_service

    try:
        plaintext = encryption_service().decrypt(bytes(ciphertext)).decode("utf-8")
    except (ValueError, InvalidTag, RuntimeError):
        # What a blob this worker cannot open raises: an envelope naming a key it does not hold
        # or malformed (ValueError, which UnicodeDecodeError is too), a failed authentication tag
        # (InvalidTag), an org on the key roster with no ring loaded (RuntimeError).
        return None
    return literal in plaintext


async def references(
    admin_db: "Database", org_id: str, name: str, *, environments: "Mapping[str, Database]"
) -> list[SecretReference]:
    """Every stored value of the org that names the org secret ``name``.

    ``environments`` is the control plane of each environment the org holds, by environment
    name. The org's platform-plane rows are those carrying its ``org_id`` (and its own row in
    ``orgs``).
    """
    from provisa.core.request_context import reset_current_org, set_current_org

    literal = reference_text(name)
    found: list[SecretReference] = []
    # The org is bound while its environments are read: the two encrypted columns are written
    # under the ORG's key when it holds one, and the encryption service follows the bound org.
    token = set_current_org(org_id)
    try:
        for environment in sorted(environments):
            async with environments[environment].acquire() as conn:
                for table in _model_tables():
                    found.extend(await _in_table(conn, table, literal, environment=environment))
    finally:
        reset_current_org(token)
    async with admin_db.acquire() as conn:
        for table in _platform_tables():
            if table.name == "orgs":
                scope = table.c.id == org_id
            elif "org_id" in table.c:
                scope = table.c.org_id == org_id
            else:
                continue  # not an org's row: deployment-wide records are not the org's values
            found.extend(await _in_table(conn, table, literal, environment=None, where=scope))
    return found


#: A ``${secret:NAME}`` reference, as stored text holds one.
_SECRET_REFERENCE = re.compile(r"\$\{secret:([^}#]+)(?:#[^}]*)?\}")

#: Exactly one reference as an operator types it: ``${secret:NAME}`` or ``${env:NAME}``, NAME an
#: identifier (secrets_store.NAME).
_ONE_REFERENCE = re.compile(r"\$\{(?:secret|env):[A-Za-z_][A-Za-z0-9_]*\}")


def one_reference(text: str) -> str:
    """``text``, unchanged, when it is exactly one ``${secret:NAME}`` or ``${env:NAME}``
    reference; a ValueError naming the form otherwise. A reference is taken as typed, never
    built from a bare name. The refusal does not repeat ``text``: it may be a credential."""
    if not _ONE_REFERENCE.fullmatch(text):
        raise ValueError(
            "not a secret reference: write it as ${secret:NAME} (an organization secret) "
            "or ${env:NAME} (a variable)"
        )
    return text


async def _names_in_tables(conn: "Connection", scoped: "list[tuple[SATable, Any]]") -> set[str]:
    """Every org secret a stored value of each ``(table, where)`` names, encrypted columns
    included. Every text and JSON column of them is read in ONE statement (REQ-2006): one per
    column was hundreds of round trips, and an org's first use (a demo sandbox's open) waited on
    them. A JSON value is searched as its text, where a secret's name (an identifier,
    secrets_store.NAME) reads as it does in the value."""
    names: set[str] = set()
    searches = []
    for table, where in scoped:
        for column in searched_columns(table):
            text = cast(column, Text)
            statement = select(text.label("value")).where(
                text.contains("${secret:", autoescape=True)
            )
            searches.append(statement if where is None else statement.where(where))
    if searches:
        for (value,) in (await conn.execute_core(union_all(*searches))).fetchall():
            names.update(_SECRET_REFERENCE.findall(value))
    for table, where in scoped:
        names |= await _decrypted_names(conn, table, where)
    return names


async def _decrypted_names(conn: "Connection", table: SATable, where: Any) -> set[str]:
    """Every org secret an encrypted column of ``table`` names, each opened in memory."""
    names: set[str] = set()
    for column in decrypted_columns(table):
        statement = select(column).where(column.is_not(None))
        if where is not None:
            statement = statement.where(where)
        for (ciphertext,) in (await conn.execute_core(statement)).fetchall():
            names.update(_SECRET_REFERENCE.findall(_plaintext(ciphertext)))
    return names


def _plaintext(ciphertext: Any) -> str:
    """The text of an encrypted value, or "" when this worker cannot open it (as _names_it)."""
    from cryptography.exceptions import InvalidTag

    from provisa.encryption.runtime import encryption_service

    try:
        return encryption_service().decrypt(bytes(ciphertext)).decode("utf-8")
    except (ValueError, InvalidTag, RuntimeError):
        return ""


async def referenced_names(
    admin_db: "Database", org_id: str, *, environments: "Mapping[str, Database]"
) -> set[str]:
    """Every org secret any stored value of the org names, in any environment and on the
    platform plane -- what the automatic redaction rule matches (REQ-2087). The same tables and
    columns :func:`references` reads."""
    from provisa.core.request_context import reset_current_org, set_current_org

    found: set[str] = set()
    token = set_current_org(org_id)
    try:
        for environment in sorted(environments):
            async with environments[environment].acquire() as conn:
                found |= await _names_in_tables(conn, [(t, None) for t in _model_tables()])
    finally:
        reset_current_org(token)
    scoped: list[tuple[SATable, Any]] = []
    for table in _platform_tables():
        if table.name == "orgs":
            scoped.append((table, table.c.id == org_id))
        elif "org_id" in table.c:
            scoped.append((table, table.c.org_id == org_id))
    async with admin_db.acquire() as conn:
        found |= await _names_in_tables(conn, scoped)
    return found


@dataclass(frozen=True)
class StoredUse:
    """One stored row that names org secrets: where it is (its table and key, and the environment,
    None for a platform row) and the row itself, its encrypted values opened (REQ-2457)."""

    table: str
    id: Any
    environment: str | None
    row: "Mapping[str, Any]"

    @property
    def place(self) -> str:
        where = f"{self.table} {self.id}" if self.id is not None else self.table
        return where if self.environment is None else f"{where} ({self.environment})"


def _opened(text: str) -> Any:
    import json

    try:
        return json.loads(text)
    except ValueError:
        return text  # not JSON: the text it is


async def _rows_naming(
    conn: "Connection", table: SATable, where: Any, environment: str | None
) -> list[StoredUse]:
    from sqlalchemy import or_

    searched = searched_columns(table)
    sealed = decrypted_columns(table)
    tests = [cast(c, Text).contains("${secret:", autoescape=True) for c in searched]
    tests += [c.is_not(None) for c in sealed]
    if not tests:
        return []
    statement = select(table)
    # A code source names its secrets in its mapping without the reference around them.
    if table.name != "sources":
        statement = statement.where(or_(*tests))
    if where is not None:
        statement = statement.where(where)
    found: list[StoredUse] = []
    for record in (await conn.execute_core(statement)).fetchall():
        row = dict(record._mapping)
        for column in sealed:
            if row.get(column.name) is not None:
                row[column.name] = _opened(_plaintext(row[column.name]))
        key = next((row[c.name] for c in table.primary_key.columns), None)
        found.append(StoredUse(table.name, key, environment, row))
    return found


async def stored_uses(
    admin_db: "Database", org_id: str, *, environments: "Mapping[str, Database]"
) -> list[StoredUse]:
    """Every stored row of the org that may name an org secret, in any environment and on the
    platform plane: the same tables :func:`references` reads."""
    from provisa.core.request_context import reset_current_org, set_current_org

    found: list[StoredUse] = []
    token = set_current_org(org_id)
    try:
        for environment in sorted(environments):
            async with environments[environment].acquire() as conn:
                for table in _model_tables():
                    found += await _rows_naming(conn, table, None, environment)
    finally:
        reset_current_org(token)
    async with admin_db.acquire() as conn:
        for table in _platform_tables():
            if table.name == "orgs":
                found += await _rows_naming(conn, table, table.c.id == org_id, None)
            elif "org_id" in table.c:
                found += await _rows_naming(conn, table, table.c.org_id == org_id, None)
    return found
