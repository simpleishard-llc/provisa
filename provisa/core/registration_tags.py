# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9b2d4f71-3e86-4a0c-8d15-c7e2a9f05b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, FIRST REGISTRATION TAGS): the tags a table's first registration
applies, and the only place Provisa applies a tag by itself.

When a table is registered for the first time, each column Provisa derives as a soft identifier
gets the ``identifier`` tag and each column it suggests is technical gets the ``technical`` tag
(REQ-1375), both of origin model. A later sync of the table applies, re-applies and removes
neither: from then on they are a person's, and a removal stays removed. A column a later sync adds
is not tagged.

- A soft identifier (KEYS AND IDENTIFIERS, 2026-12-05) is derived from the name role and the
  ranked key words (:mod:`provisa.core.glossary`): a name, label or title of the thing, or a code,
  key, number or reference that is not an integer counter. A declared key (primary or alternate)
  or a foreign key is not one: it is a key, not a soft identifier, and is never tagged.
- A technical column (REQ-1387: suggested by its name and type) is ingestion plumbing: a column a
  loader adds (``_airbyte_*``, ``_fivetran_*``, ``_sdc_*``, ``_dlt_*``, ``etl_*``, ``dw_*``), a
  load or ingest time, a load batch, or a row hash or checksum. The lists are defined once, here.

A column suggested technical is not also tagged an identifier: the technical tag excludes it from
the ontology (REQ-1387), so it identifies no class's instances.
"""

# Requirements: REQ-2141, REQ-1387, REQ-1375

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.compiler.sql_types import is_integer_type
from provisa.core.class_identifiers import IDENTIFIER_TAG
from provisa.core.glossary import key_role, key_word, name_role, raw_words
from provisa.core.models import TagAssignment
from provisa.core.ontology_exclusion import EXCLUDING_TAG

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection

#: The origin of an assignment Provisa made by itself; a person's is ``person``.
MODEL = "model"
PERSON = "person"
ORIGINS = (MODEL, PERSON)

#: Name prefixes loaders put on the columns they add (lower case, compared to the raw name).
TECHNICAL_PREFIXES: tuple[str, ...] = (
    "_airbyte_",
    "_fivetran_",
    "_sdc_",
    "_dlt_",
    "_etl_",
    "etl_",
    "_dw_",
    "dw_",
)

#: A word that alone makes a column technical: it names ingestion or a row's checksum.
TECHNICAL_WORDS = frozenset(
    {"etl", "ingest", "ingested", "ingestion", "checksum", "hashdiff", "rowhash"}
)

#: ``hash`` with one of these words: a row hash (row_hash, record_hash, hash_diff).
_HASH_PARTNERS = frozenset({"row", "record", "diff"})

#: ``load`` or ``loaded`` with one of these words, or on a temporal type: a load time.
_LOAD_WORDS = frozenset({"load", "loaded"})
_TIME_WORDS = frozenset({"at", "on", "ts", "timestamp", "date", "dt", "time", "datetime"})
_TEMPORAL_TYPE_PREFIXES = ("date", "time", "timestamp")

#: ``batch`` with one of these words: the load batch a row came in (batch_id, batch_number).
_BATCH_PARTNERS = frozenset({"id", "number", "no", "num", "key"})


@dataclass(frozen=True)
class RegisteredColumn:
    """A column as its table's first registration writes it."""

    name: str  # physical
    business_name: str  # its alias where set, else its physical name (REQ-1581)
    data_type: str | None
    key: bool  # a declared primary or alternate key, or a foreign key


def _temporal(data_type: str | None) -> bool:
    return data_type is not None and data_type.strip().lower().startswith(_TEMPORAL_TYPE_PREFIXES)


def suggested_technical(name: str, data_type: str | None) -> bool:
    """Whether Provisa suggests the column ``name`` typed ``data_type`` is technical."""
    if name.lower().startswith(TECHNICAL_PREFIXES):
        return True
    words = set(raw_words(name))
    if words & TECHNICAL_WORDS:
        return True
    if "hash" in words and words & _HASH_PARTNERS:
        return True
    if words & _LOAD_WORDS and (words & _TIME_WORDS or _temporal(data_type)):
        return True
    return "batch" in words and bool(words & _BATCH_PARTNERS)


def soft_identifier(column: RegisteredColumn) -> bool:
    """Whether Provisa derives ``column`` as a soft identifier of its row's thing."""
    if column.key:
        return False
    integer = is_integer_type(column.data_type)
    role = name_role(column.business_name)
    if role == "name":
        return True
    if role == "identifier" and not integer:
        return True
    # A ranked key word names an identifier (a code, key, number or reference); a name is the
    # name role's to say, so a person's first or last name is not one.
    found = key_word(column.business_name)
    return found is not None and key_role(found.rank, integer=integer) == "identifier"


def registration_tags(columns: "Iterable[RegisteredColumn]") -> list[tuple[str, str]]:
    """Each (column, tag) a table's first registration applies, in column order."""
    out: list[tuple[str, str]] = []
    for column in columns:
        if suggested_technical(column.name, column.data_type):
            out.append((column.name, EXCLUDING_TAG))
        elif soft_identifier(column):
            out.append((column.name, IDENTIFIER_TAG))
    return out


async def registered_columns(
    conn: "Connection", table_id: int, declared: "Iterable[Any]"
) -> list[RegisteredColumn]:
    """The columns of ``table_id`` as its registration wrote them, in ``declared`` order (the
    registration's Column models): native-filter pseudo-columns left out, as they derive no terms
    (REQ-1387), and a key being a primary, alternate or single-column unique key (REQ-1093) or a
    foreign key."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns

    stored = {
        r.column_name: r
        for r in (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.data_type,
                    table_columns.c.is_primary_key,
                    table_columns.c.is_alternate_key,
                    table_columns.c.is_foreign_key,
                ).where(table_columns.c.table_id == table_id)
            )
        ).fetchall()
    }
    uniques = (
        await conn.execute_core(
            select(registered_tables.c.unique_constraints).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()
    unique = {u["columns"][0] for u in uniques if len(u["columns"]) == 1}
    out = []
    for col in declared:
        if getattr(col, "native_filter_type", None) is not None or col.name.startswith("_nf_"):
            continue
        row = stored[col.name]
        out.append(
            RegisteredColumn(
                name=col.name,
                business_name=getattr(col, "alias", None) or col.name,
                data_type=row.data_type,
                key=bool(row.is_primary_key or row.is_alternate_key or row.is_foreign_key)
                or col.name in unique,
            )
        )
    return out


async def apply_first_registration(
    conn: "Connection", table_id: int, columns: "Iterable[RegisteredColumn]"
) -> None:
    """Apply the first registration's tags to ``table_id``, each of origin model. Called once, by
    the registration that creates the table (``table_repo.upsert``); never by a sync."""
    from provisa.core.repositories import tag as tag_repo

    for column, tag_id in registration_tags(columns):
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=tag_id, object_type="column", table_id=table_id, column_name=column
            ),
            origin=MODEL,
        )
