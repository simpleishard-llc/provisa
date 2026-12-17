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

REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): a source connector may supply tags for the
table and the columns it registers, through its descriptor's ``supplied_tags`` hook
(:class:`provisa.core.source_type_descriptor.SourceDescriptor`). The first registration applies
them too, each of origin ``source``, under the same rule: a later sync neither re-applies nor
removes them, and a person's removal stays removed. Which tags a source supplies is its
connector's knowledge; Provisa holds no list of them. A tag that does not exist, or does not apply
to the object it is supplied for, is refused, naming the source and the tag.

REQ-2282, REQ-1923 (amended 2026-12-12): a connector that reads an application supplies
``natural_language`` for its prose columns (:func:`on_columns`), so its text is embedded, scanned
for entities and found by text search with no further step. What a source supplies is shown before
the table is registered (:func:`offered`), and a registration may keep only some of it
(:func:`keeping`). A branded source's are its brand's (``SourceDescriptor.brand_tags``). An
application whose tables are the customer's own tags by the field type its connector gives
(:func:`prose_by_field_type`). Which
source types and brands are applications is listed in ``provisa.sources.applications``.

What the source supplied is recorded on the table (``registered_tables.source_tags``), so a
configuration written from the store names each tag of it that is no longer held
(``removed_source_tags``) and loading it into another store does not put that tag back.
"""

# Requirements: REQ-2141, REQ-1387, REQ-1375, REQ-1923, REQ-2282

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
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
#: REQ-1375 (SOURCE-SUPPLIED TAGS): the origin of a tag the table's source supplied.
SOURCE = "source"

#: REQ-2282: the system tag that marks a column as prose.
PROSE_TAG = "natural_language"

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


def registration_tags(
    columns: "Iterable[RegisteredColumn]", source_technical: "frozenset[str]" = frozenset()
) -> list[tuple[str, str]]:
    """Each (column, tag) a table's first registration applies, in column order. A column in
    ``source_technical`` (the source supplied technical for it) takes none: the source's tag is
    applied, and a technical column identifies nothing."""
    out: list[tuple[str, str]] = []
    for column in columns:
        if column.name in source_technical:
            continue
        if suggested_technical(column.name, column.data_type):
            out.append((column.name, EXCLUDING_TAG))
        elif soft_identifier(column):
            out.append((column.name, IDENTIFIER_TAG))
    return out


async def apply_first_registration(
    conn: "Connection",
    table_id: int,
    columns: "Iterable[RegisteredColumn]",
    source_technical: "frozenset[str]" = frozenset(),
) -> None:
    """Apply the first registration's tags to ``table_id``, each of origin model. Called once, by
    the registration that creates the table (``table_repo.upsert``); never by a sync.
    ``source_technical``: the columns the table's source supplies technical for
    (:func:`registration_tags`)."""
    from provisa.core.repositories import tag as tag_repo

    for column, tag_id in registration_tags(columns, source_technical):
        await tag_repo.assign_at_first_registration(
            conn,
            TagAssignment(
                tag_id=tag_id, object_type="column", table_id=table_id, column_name=column
            ),
        )


@dataclass(frozen=True)
class SuppliedTags:
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags a source supplies for one
    table it registers: the table's own, and each column's by its physical name."""

    table: tuple[str, ...] = ()
    columns: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def technical_columns(self) -> frozenset[str]:
        """The columns supplied the technical tag."""
        return frozenset(c for c, tags in self.columns.items() if EXCLUDING_TAG in tags)

    def without(self, removed: "SuppliedTags") -> "SuppliedTags":
        """These tags less those of ``removed``."""
        columns = {
            column: tuple(t for t in tags if t not in removed.columns.get(column, ()))
            for column, tags in self.columns.items()
        }
        return SuppliedTags(
            table=tuple(t for t in self.table if t not in removed.table),
            columns={column: tags for column, tags in columns.items() if tags},
        )

    def recorded_with(self, removed: "SuppliedTags") -> dict[str, Any] | None:
        """``registered_tables.source_tags``: these tags and those of ``removed``, which a
        configuration named as removed before the source's were applied; None when there are
        none."""
        added = removed.without(self)
        columns = {
            column: [*self.columns.get(column, ()), *added.columns.get(column, ())]
            for column in (*self.columns, *(c for c in added.columns if c not in self.columns))
        }
        table = [*self.table, *added.table]
        return {"table": table, "columns": columns} if table or columns else None


def recorded(source_tags: Mapping[str, Any] | None) -> SuppliedTags:
    """The tags a stored table's ``source_tags`` records; none where it records none."""
    if source_tags is None:
        return SuppliedTags()
    return SuppliedTags(
        table=tuple(source_tags["table"]),
        columns={column: tuple(tags) for column, tags in source_tags["columns"].items()},
    )


def removed_by(table: object) -> SuppliedTags:
    """The tags ``table`` (a Table a configuration declares) says were removed
    (``removed_source_tags``, its own and each column's)."""
    return SuppliedTags(
        table=tuple(getattr(table, "removed_source_tags", ())),
        columns={
            c.name: tuple(c.removed_source_tags)
            for c in getattr(table, "columns", [])
            if getattr(c, "removed_source_tags", None)
        },
    )


def on_table_and_columns(table: object, tag_id: str) -> SuppliedTags:
    """``tag_id`` on ``table`` (a Table being registered) and on each of its columns but its
    native-filter parameters, which are query machinery and take no tag (REQ-1387)."""
    columns = [
        c.name
        for c in getattr(table, "columns", [])
        if getattr(c, "native_filter_type", None) is None and not c.name.startswith("_nf_")
    ]
    return SuppliedTags(table=(tag_id,), columns={name: (tag_id,) for name in columns})


def on_columns(table: object, tag_id: str, names: "Iterable[str]") -> SuppliedTags:
    """``tag_id`` on each column of ``names`` that ``table`` (a Table being registered) registers:
    a table may be registered with only some of its source's columns."""
    registered = {c.name for c in getattr(table, "columns", [])}
    return SuppliedTags(columns={name: (tag_id,) for name in names if name in registered})


#: In a declaration of prose, the fields that are prose on whichever of the application's tables
#: has them.
ANY_TABLE = "*"


def declared_prose(
    table: Any, prose: Mapping[str, tuple[str, ...]], kind: str | None
) -> SuppliedTags:
    """REQ-2282: ``natural_language`` on each column of ``table`` (a Table being registered) that
    its application declares prose. ``prose`` names the application's fields, as the application
    spells them, by what its tables are told apart by (a table's name, an API's row type), and
    under :data:`ANY_TABLE` those of every table; ``kind`` is which one ``table`` is, None for one
    the application does not name. A column is a field by its name under the naming authority
    (``bodyText`` is ``body_text``); a table's parameter, named ``_nf_<name>``, is none."""
    from provisa.compiler.naming import apply_sql_name

    fields = (*prose.get(ANY_TABLE, ()), *(prose.get(kind, ()) if kind is not None else ()))
    wanted = {apply_sql_name(field) for field in fields}
    return on_columns(
        table,
        PROSE_TAG,
        [c.name for c in table.columns if apply_sql_name(c.name) in wanted],
    )


class FieldTypeNotGiven(ValueError):
    """A column of a table whose prose is told by field type has no field type given for it."""

    code = "tag.field_type_not_given"

    def __init__(self, table_name: str, columns: "list[str]") -> None:
        super().__init__(
            f"table {table_name!r}: no field type is given for columns {columns}, so whether they "
            "are prose cannot be told"
        )
        self.params = {"table": table_name, "columns": columns}


def prose_by_field_type(
    table: Any, field_types: Mapping[str, str], prose_types: "Iterable[str]"
) -> SuppliedTags:
    """REQ-2282: ``natural_language`` on each column of ``table`` (a Table being registered) whose
    field type, as its application names it and its connector gives it (``field_types``, by
    column name), is one of ``prose_types`` (``provisa.sources.applications.PROSE_FIELD_TYPES``):
    for an application whose tables are the customer's own. The type is compared as the
    application spells it. A column with no field type given is refused by name; a table's
    parameter (``_nf_<name>``) needs none and takes no tag."""
    prose = frozenset(prose_types)
    columns = [
        c.name
        for c in table.columns
        if getattr(c, "native_filter_type", None) is None and not c.name.startswith("_nf_")
    ]
    untyped = [name for name in columns if name not in field_types]
    if untyped:
        raise FieldTypeNotGiven(table.table_name, untyped)
    return on_columns(table, PROSE_TAG, [name for name in columns if field_types[name] in prose])


async def supplied_by_source(
    conn: "Connection", source_type: str, table: Any, manifest: Any
) -> SuppliedTags | None:
    """What the saved source of ``table`` (a Table being registered), of ``source_type``, supplies
    for it: its brand's tags where the type carries brands, the type's otherwise (``manifest``: a
    code source's code, as ``SourceDescriptor.supplied_tags`` takes it). None where the type
    answers None."""
    from sqlalchemy import select

    from provisa.core.schema_org import sources
    from provisa.core.source_type_descriptor import descriptor

    declared = descriptor(source_type)
    if declared.brand_tags is not None:
        source = (
            await conn.execute_core(
                select(sources.c.path, sources.c.federation_hints).where(
                    sources.c.id == table.source_id
                )
            )
        ).one()
        return declared.brand_tags(table, source)
    if declared.supplied_tags is None:
        return SuppliedTags()
    return declared.supplied_tags(table, manifest)


def offered(source_type: str, table: object) -> SuppliedTags:
    """The tags a source of ``source_type`` supplies for ``table`` (its source_id, schema_name,
    table_name and columns), as registering it would apply them, its brand's apart
    (:func:`offered_by`). None of a code source, whose tags are its code's and are the table's
    own (``provisa.codesource.table``)."""
    from provisa.core.source_type_descriptor import descriptor

    hook = descriptor(source_type).supplied_tags
    supplied = None if hook is None else hook(table, None)
    return SuppliedTags() if supplied is None else supplied


async def offered_by(conn: "Connection", source_type: str, table: object) -> SuppliedTags:
    """:func:`offered` for a table of a saved source, its brand's tags included."""
    supplied = await supplied_by_source(conn, source_type, table, None)
    return SuppliedTags() if supplied is None else supplied


class TagNotSupplied(ValueError):
    """A registration keeps a tag on a column that the table's source does not supply for it."""

    code = "tag.not_supplied"

    def __init__(self, source_id: str, column: str, tag_id: str) -> None:
        super().__init__(
            f"source {source_id!r} supplies no tag {tag_id!r} for column {column!r}: suppliedTags "
            "keeps tags the source supplies; assignTag adds any other"
        )
        self.params = {"source": source_id, "column": column, "tag": tag_id}


def keeping(
    supplied: SuppliedTags, kept: "Mapping[str, Iterable[str]]", source_id: str
) -> SuppliedTags:
    """``supplied`` with the tags of each column ``kept`` names narrowed to those it lists (none
    listed: the column takes none); a column it does not name keeps all of its own."""
    columns = dict(supplied.columns)
    for column, tag_ids in kept.items():
        wanted = tuple(tag_ids)
        held = columns.pop(column, ())
        for tag_id in wanted:
            if tag_id not in held:
                raise TagNotSupplied(source_id, column, tag_id)
        if wanted:
            columns[column] = wanted
    return SuppliedTags(table=supplied.table, columns=columns)


class SuppliedTagRefused(ValueError):
    """A tag a source supplied that does not exist, or that does not apply to what it was
    supplied for: the registration is refused, naming the source and the tag."""

    code = "tag.source_supplied_refused"

    def __init__(self, source_id: str, tag_id: str, reason: str) -> None:
        super().__init__(f"source {source_id!r} supplies the tag {tag_id!r}, which {reason}")
        self.source_id = source_id
        self.tag_id = tag_id
        self.params = {"source": source_id, "tag": tag_id}


async def _checked(conn: "Connection", source_id: str, tag_id: str, object_type: str) -> None:
    from provisa.core.repositories import tag as tag_repo

    row = await tag_repo.get(conn, tag_id)
    if row is None:
        raise SuppliedTagRefused(source_id, tag_id, "does not exist")
    if object_type not in list(row["applies_to"] or []):
        raise SuppliedTagRefused(source_id, tag_id, f"does not apply to a {object_type}")


async def apply_supplied(
    conn: "Connection",
    table_id: int,
    source_id: str,
    supplied: SuppliedTags,
    registered: "Iterable[str]",
) -> None:
    """Apply the tags ``source_id`` supplied for the table ``table_id``, each of origin source.
    Called once, by the registration that creates the table (``table_repo.upsert``), after the
    model's; never by a sync. ``registered`` names the table's registered columns: a column the
    source names that is not one of them is refused. Every tag is checked before any is put."""
    from provisa.core.repositories import tag as tag_repo

    columns = set(registered)
    unregistered = sorted(set(supplied.columns) - columns)
    if unregistered:
        raise ValueError(
            f"source {source_id!r} supplies tags for columns {unregistered}, which the table "
            "does not register"
        )
    for tag_id in supplied.table:
        await _checked(conn, source_id, tag_id, "table")
    for tag_ids in supplied.columns.values():
        for tag_id in tag_ids:
            await _checked(conn, source_id, tag_id, "column")
    for tag_id in supplied.table:
        await tag_repo.assign_supplied_by_source(
            conn, TagAssignment(tag_id=tag_id, object_type="table", table_id=table_id)
        )
    for column, tag_ids in supplied.columns.items():
        for tag_id in tag_ids:
            await tag_repo.assign_supplied_by_source(
                conn,
                TagAssignment(
                    tag_id=tag_id, object_type="column", table_id=table_id, column_name=column
                ),
            )
