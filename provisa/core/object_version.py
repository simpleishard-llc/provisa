# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0b2f48-71ce-4a39-9b5d-e3f8a1c47d26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The version each model object was read at, and what changed in it since (REQ-2307, REQ-1914).

An editor sends with an update the version of the object it read. :func:`require_current`, called
inside the transaction that would apply the update, compares it with the stored one and refuses a
stale update (:class:`StaleVersion`), naming what changed in between; nothing is written.

The DATABASE keeps the versions: the config stamp's trigger function (:mod:`config_stamp`) runs
:func:`trigger_statements` for every write to a table of :data:`OBJECT_ROWS`, so no write path can
forget one. A version's value is the model stamp at the change, so it only ever rises, and an
object deleted and made again never repeats one. It is compared with the object's own stored
version and never with the config stamp: two editors of unrelated objects do not block each other.

``object_versions`` holds one row per part of an object -- the object's own row (part ``''``), each
column and each write grant of a table -- with the version each field of it last changed at. A save
replaces a table's columns wholesale (delete, then insert); a row put back by the transaction that
removed it is compared with what it was, so only the fields that differ count as changed.
"""

# Requirements: REQ-2307, REQ-1914

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import Text, cast, func, literal, select

from provisa.codesource.languages import (
    BUILTIN_RECORDED,
    BUILTIN_TYPES,
    CONTENT_HASH,
    LANGUAGES,
    TABLES_RECORDED_TYPES,
)

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement

    from provisa.core.database import Connection

#: A registered table, with its columns and its write grants. Its key is ``registered_tables.id``.
TABLE = "table"

#: The field of a part made or removed whole.
WHOLE = ""


class ObjectRow(NamedTuple):
    """How a row of a model table belongs to an object: the object's kind, the column holding its
    key, and -- for a row that is a part of it -- the part's name, the columns naming it, and the
    object's own table, key column and key type."""

    kind: str
    key: str
    part: str = ""
    named_by: tuple[str, ...] = ()
    owner: tuple[str, str, str] | None = None


#: A source. Its key is ``sources.id``. What a read of it reaches is versioned by the fields that
#: say so (:mod:`provisa.core.source_version`).
SOURCE = "source"

#: The address and credential a source's API tables are called with. Its key is the source's id.
API_SOURCE = "api_source"

WRITE_GRANT = "write_grant"

_TABLE_OWNER = ("registered_tables", "id", "integer")

OBJECT_ROWS: dict[str, ObjectRow] = {
    "registered_tables": ObjectRow(TABLE, "id"),
    "sources": ObjectRow(SOURCE, "id"),
    "api_sources": ObjectRow(API_SOURCE, "id"),
    "table_columns": ObjectRow(TABLE, "table_id", "column", ("column_name",), _TABLE_OWNER),
    "table_write_grants": ObjectRow(
        TABLE, "table_id", WRITE_GRANT, ("role_id", "operation"), _TABLE_OWNER
    ),
}

#: What no save of the object sets: storage keys, what Provisa records of its own work on the row
#: or of its source (REQ-2320), and the class term, which the glossary settles.
NOT_EDITED: tuple[str, ...] = (
    "id",
    "created_at",
    "class_term_id",
    "class_term_derived",
    "class_name",
    "source_tags_applied",
    "source_tags",
    "copied_tags",
    "generated_kind",
    "l1_cluster",
    "l2_cluster",
    "l3_cluster",
    "clusters_computed_at",
    "listed_type",
    "listed_by",
)


@dataclass(frozen=True)
class Change:
    """One thing changed since a version: ``field`` of the part ``name`` of kind ``part``; the
    object's own field when ``part`` is empty; the whole part when ``field`` is."""

    part: str
    name: str
    field: str

    def __str__(self) -> str:
        if not self.part:
            return self.field
        whole = f"{self.part} {self.name}"
        return f"{whole}: {self.field}" if self.field else whole


class StaleVersion(Exception):
    """An update made against a version of the object that is no longer the stored one."""

    def __init__(
        self, kind: str, key: Any, read_at: int, stored: int, changes: list[Change]
    ) -> None:
        self.kind, self.key, self.changes = kind, key, changes
        super().__init__(
            f"the {kind} was read at version {read_at} and is now at {stored}; "
            f"changed since: {', '.join(str(c) for c in changes)}"
        )


class ObjectGone(Exception):
    """An update of an object that is no longer stored."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(f"the {kind} was removed after it was read")


def _literals(values: tuple[str, ...]) -> str:
    return f"ARRAY[{', '.join(repr(v) for v in values)}]::text[]"


TRIGGER_DECLARATIONS = (
    "v_kind text; v_key text; v_part text; v_old jsonb; v_new jsonb; v_row jsonb; "
    "v_prior jsonb; v_changed text[]; v_version bigint; v_held boolean; "
)


def _code_recorded() -> str:
    """The PL/pgSQL naming a change of a source's ``mapping`` that only records its code as the
    field ``content_hash``, not ``mapping`` (REQ-2098, REQ-1914). What a read of it reaches is what
    it was: a configuration declares no hash, and the code it declared is pinned once its model is
    built (a language's reference is an exact one: a package's version, a commit, an upload's hash,
    the text entered); a built-in source's code is first written when its service first
    answers; and a Redis source's is written again as tables are registered on it, reached where
    it was (REQ-2489)."""

    def mapping(row: str) -> str:
        held = f"{row}->'mapping'"
        return f"(CASE WHEN jsonb_typeof({held}) = 'object' THEN {held} ELSE '{{}}'::jsonb END)"

    was, now, pinned = mapping("v_old"), mapping("v_new"), f"'{CONTENT_HASH}'"
    recorded = _literals(BUILTIN_RECORDED)
    return (
        "IF TG_TABLE_NAME = 'sources' AND 'mapping' = ANY (v_changed) AND ("
        f"(v_new->>'type' = ANY ({_literals(tuple(LANGUAGES))}) "
        f"AND ({was}->{pinned} IS NULL) <> ({now}->{pinned} IS NULL) "
        f"AND {was} - {pinned} = {now} - {pinned}) "
        f"OR (v_new->>'type' = ANY ({_literals(tuple(BUILTIN_TYPES))}) "
        f"AND {was} = {now} - {recorded}) "
        f"OR (v_new->>'type' = ANY ({_literals(TABLES_RECORDED_TYPES)}) "
        f"AND {was} - {recorded} = {now} - {recorded})) THEN "
        f"v_changed := array_replace(v_changed, 'mapping', {pinned}); "
        "END IF; "
    )


def trigger_statements() -> str:
    """The PL/pgSQL keeping the versions, for the stamp's trigger function: run after the stamp
    advanced, for a row write to any table of :data:`OBJECT_ROWS`."""
    cases = " ".join(
        f"WHEN '{table}' THEN v_kind := '{row.kind}'; v_key := v_row->>'{row.key}'; v_part := "
        + (
            f"'{row.part}:' || " + " || '/' || ".join(f"(v_row->>'{c}')" for c in row.named_by)
            if row.part
            else "''"
        )
        + ";"
        # Whether the object a removed part belonged to is still there.
        + (
            " IF TG_OP = 'DELETE' THEN "
            f"EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.{row.owner[0]} "
            f"WHERE {row.owner[1]} = $1::{row.owner[2]})', TG_TABLE_SCHEMA) "
            "INTO v_held USING v_key; END IF;"
            if row.owner
            else ""
        )
        for table, row in sorted(OBJECT_ROWS.items())
    )
    keys_before = " ".join(
        f"WHEN '{table}' THEN v_old->>'{row.key}'" for table, row in sorted(OBJECT_ROWS.items())
    )
    differing = (
        "SELECT array_agg(n.key) FROM jsonb_each(v_new) n "
        f"WHERE n.value IS DISTINCT FROM v_old->n.key AND n.key <> ALL ({_literals(NOT_EDITED)})"
    )
    own = "kind = $1 AND object_key = $2 AND part = $3"
    return (
        # A statement-level TRUNCATE has no row.
        f"IF TG_OP <> 'TRUNCATE' AND TG_TABLE_NAME = ANY ({_literals(tuple(sorted(OBJECT_ROWS)))}) "
        "THEN "
        "v_old := to_jsonb(OLD); v_new := to_jsonb(NEW); "
        "v_row := CASE TG_OP WHEN 'DELETE' THEN v_old ELSE v_new END; "
        f"CASE TG_TABLE_NAME {cases} END CASE; "
        "EXECUTE format('SELECT stamp FROM %I.config_stamp WHERE kind = ''model''', "
        "TG_TABLE_SCHEMA) INTO STRICT v_version; "
        "IF TG_OP = 'DELETE' AND v_part = '' THEN "
        "EXECUTE format('DELETE FROM %I.object_versions WHERE kind = $1 AND object_key = $2', "
        "TG_TABLE_SCHEMA) USING v_kind, v_key; "
        # A part removed with its object: the object's versions went, or go, with it.
        "ELSIF TG_OP = 'DELETE' AND NOT v_held THEN NULL; "
        "ELSIF TG_OP = 'DELETE' THEN "
        # What the part was, for the same transaction putting it back.
        "EXECUTE format('INSERT INTO %I.object_versions AS o "
        "(kind, object_key, part, version, fields, replaced) "
        f"VALUES ($1, $2, $3, $4, jsonb_build_object(''{WHOLE}'', $4), jsonb_build_object("
        "''row'', $5, ''version'', 0, ''fields'', ''{}''::jsonb, "
        "''tx'', pg_current_xact_id()::text)) "
        "ON CONFLICT (kind, object_key, part) DO UPDATE SET version = EXCLUDED.version, "
        "fields = EXCLUDED.fields, replaced = jsonb_build_object(''row'', $5, "
        "''version'', o.version, ''fields'', o.fields::jsonb, ''tx'', pg_current_xact_id()::text)', "
        "TG_TABLE_SCHEMA) USING v_kind, v_key, v_part, v_version, v_old; "
        "ELSE "
        "IF TG_OP = 'INSERT' THEN "
        f"v_changed := ARRAY['{WHOLE}']; "
        f"EXECUTE format('SELECT replaced::jsonb FROM %I.object_versions WHERE {own} "
        "AND replaced->>''tx'' = pg_current_xact_id()::text', TG_TABLE_SCHEMA) "
        "INTO v_prior USING v_kind, v_key, v_part; "
        "IF v_prior IS NOT NULL THEN "
        "v_old := v_prior->'row'; "
        f"v_changed := ({differing}); "
        "EXECUTE format('UPDATE %I.object_versions SET version = ($4->>''version'')::bigint, "
        f"fields = $4->''fields'', replaced = NULL WHERE {own}', TG_TABLE_SCHEMA) "
        "USING v_kind, v_key, v_part, v_prior; "
        "END IF; "
        # A row moved to another key is made whole there: another object had that key, or none.
        f"ELSIF v_key IS DISTINCT FROM (CASE TG_TABLE_NAME {keys_before} END) THEN "
        f"v_changed := ARRAY['{WHOLE}']; "
        "ELSE "
        f"v_changed := ({differing}); "
        "END IF; "
        f"{_code_recorded()}"
        "IF v_changed IS NOT NULL THEN "
        "EXECUTE format('INSERT INTO %I.object_versions AS o "
        "(kind, object_key, part, version, fields) "
        "SELECT $1, $2, $3, $4, jsonb_object_agg(f, $4) FROM unnest($5) AS f "
        "ON CONFLICT (kind, object_key, part) DO UPDATE SET version = EXCLUDED.version, "
        "fields = o.fields::jsonb || EXCLUDED.fields::jsonb, replaced = NULL', TG_TABLE_SCHEMA) "
        "USING v_kind, v_key, v_part, v_version, v_changed; "
        "END IF; "
        "END IF; "
        "END IF; "
    )


def version_of(kind: str, key: "ColumnElement[Any]") -> "ColumnElement[int]":
    """The version of the object of ``kind`` at ``key``, for the statement that reads its row:
    read with the row, so a change landing after it makes the version stale and never the row."""
    from provisa.core.schema_org import object_versions as versions

    return (
        # An object no write has touched since its schema holds versions is at 0.
        select(func.coalesce(func.max(versions.c.version), 0))
        .where(versions.c.kind == kind, versions.c.object_key == cast(key, Text))
        .scalar_subquery()
    )


async def stored_version(conn: "Connection", kind: str, key: Any) -> int:
    """The version the object of ``kind`` at ``key`` is at now."""
    return (await conn.execute_core(select(version_of(kind, literal(key))))).scalar_one()


async def require_current(
    conn: "Connection", kind: str, key: Any, read_at: int, *, not_sent: str | None = None
) -> None:
    """Refuse (:class:`StaleVersion`) when the object changed after version ``read_at``. The
    caller holds the object's own row locked (``FOR UPDATE``) in this transaction, so of two
    updates at one version the second waits here and then finds the first's change. ``not_sent`` names a kind of part the update leaves as it is stored,
    so cannot overwrite: a change to one does not make it stale."""
    from provisa.core.schema_org import object_versions as versions

    rows = (
        await conn.execute_core(
            select(versions.c.part, versions.c.version, versions.c.fields).where(
                versions.c.kind == kind, versions.c.object_key == str(key)
            )
        )
    ).fetchall()
    stored = max((int(r.version) for r in rows), default=0)
    rows = [r for r in rows if not_sent is None or r.part.partition(":")[0] != not_sent]
    # A version above the stored one was never read from this object.
    if max((int(r.version) for r in rows), default=0) <= read_at <= stored:
        return
    changes: list[Change] = []
    for row in sorted(rows, key=lambda r: r.part):
        part, _, name = row.part.partition(":")
        fields = sorted(field for field, version in row.fields.items() if int(version) > read_at)
        # A part made, retired or put back changed whole. A write grant is one rule: its sealed
        # predicates are no names an editor knows.
        if fields and part and (part == WRITE_GRANT or WHOLE in fields or "retired" in fields):
            fields = [WHOLE]
        changes += [Change(part, name, field) for field in fields]
    raise StaleVersion(kind, key, read_at, stored, changes)
