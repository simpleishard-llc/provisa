# Copyright (c) 2026 Kenneth Stott
# Canary: f829b2d8-06bc-4381-80e7-768bf0650a60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Table repository — CRUD for registered tables and columns, via SQLAlchemy Core (dialect-portable)."""

# Requirements: REQ-013, REQ-014, REQ-016, REQ-133, REQ-155, REQ-156, REQ-260, REQ-334, REQ-393, REQ-399

from provisa.core.column_scope import SCOPE_DOMAIN, require_column_scope
from provisa.core import model_change, model_uri, object_version
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, NamedTuple


from dataclasses import dataclass

from sqlalchemy import (
    String,
    bindparam,
    case,
    cast as _sa_cast,
    delete as _delete,
    func as _sa_func,
    insert as _insert,
    select,
    update,
)

from provisa.core.paging import paging_row
from provisa.core import domain_policy
from provisa.core.ir_types import names_null_type, unsized_numeric_column
from provisa.core.listed_types import ColumnKey, Listed, differs
from provisa.core.models import Column, Table, named_in_domain
from provisa.core.numeric_type import ReportedNumericMalformed, stored_type_of
from provisa.core.glossary import table_business_name
from provisa.core.registration_tags import (
    RegisteredColumn,
    SuppliedTags,
    apply_first_registration,
    apply_supplied,
    keeping,
    removed_by,
    supplied_by_source,
)
from provisa.core.repositories import data_product as data_product_repo
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import retirement
from provisa.core.repositories.consequences import (
    Assessment,
    Change,
    assess,
    settle,
)
from provisa.core.repositories.integrity import (
    Dependent,
    ObjectRef,
    TableNames,
    refuse_view_calling_agent,
    refuse_view_calling_server,
    remove_parts,
    rename_view,
    view_loop,
)
from provisa.core.repositories.key_size import require_table_keys_sized
from provisa.core.schema_org import (
    api_endpoints,
    registered_tables,
    roles,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.core.repositories.mask_lists import refuse_unreachable_masks
from provisa.security.masking import refuse_non_text_constant
from provisa.fakes.portable import pinned_version
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from sqlalchemy import ColumnElement, Label

    from provisa.codesource.manifest import Manifest
    from provisa.discovery.declared_keys import DeclaredKeys
    from provisa.core.database import Connection
    from provisa.core.models import WriteGrant


async def _control_plane_role_ids(conn: "Connection") -> set[str]:  # REQ-1337
    """The ids of every role in THIS org's schema holding ``cross_org`` — the CONTROL-PLANE roles.

    Read from the ``roles`` table on the caller's own connection, never from ``state.roles``: the
    in-memory map is populated by build_org_runtime AFTER the config load has already registered
    every table, so an in-memory read during the load resolves an empty map and strips nothing —
    which is how a tenant org came up with ``platform_admin`` on its column grants. schema.sql
    seeds the roles table before any table registration runs, so the DB answer is always resolved.
    """
    rows = (await conn.execute_core(select(roles.c.id, roles.c.capabilities))).fetchall()
    return {r[0] for r in rows if Capability.CROSS_ORG.value in (r[1] or [])}


def _ungrant_control_plane(role_ids: list[str] | None, control_plane: set[str]) -> list[str]:
    """REQ-1297/REQ-1337: a CONTROL-PLANE role can never appear in a column grant.

    This is the single write path for ``table_columns``, so every registration source — config load,
    admin GraphQL, introspection, view creation, the modeling registrar — passes through here. The
    shipped install config named platform_admin in every column's ``visible_to``, which is what put
    it on the column chips of a tenant org's tables. A column grant is a data-plane right; a role
    holding ``cross_org`` is control-plane only and holds none. The membership test is that RIGHT,
    never a role name.
    """
    return [r for r in (role_ids or []) if r not in control_plane]


_COLUMN_PROJECTION = [
    table_columns.c.column_name,
    table_columns.c.domain_id,
    table_columns.c.data_type,
    table_columns.c.path,  # REQ-2222: a nested field's location is the model's
    table_columns.c.alias,
    table_columns.c.description,
    table_columns.c.visible_to,
    table_columns.c.masks,
    table_columns.c.native_filter_type,
    table_columns.c.native_filter_required,
    table_columns.c.required_by_steward,
    table_columns.c.is_primary_key,
    table_columns.c.not_null,
    table_columns.c.is_foreign_key,
    table_columns.c.is_alternate_key,
    table_columns.c.object_fields,
    table_columns.c.scope,
    table_columns.c.gql_selection,
    table_columns.c.gql_object_type,
    table_columns.c.gql_is_list,
    table_columns.c.epoch_unit,
    table_columns.c.array_depth,
    table_columns.c.element_type,
    table_columns.c.native_type,
    table_columns.c.native_platform,
    table_columns.c.listed_type,  # REQ-2320
    table_columns.c.listed_by,
    table_columns.c.subtype,  # REQ-2171
    table_columns.c.fake,
    table_columns.c.fake_stable,
    table_columns.c.fake_stable_version,
    table_columns.c.synthetic_rule,
    table_columns.c.fake_why,  # REQ-2094
    table_columns.c.embedding,
    table_columns.c.embedding_model,
    table_columns.c.embedding_source_column,
    table_columns.c.encrypted,
]


def _nested_attributes(
    col: Any, data_type: str, existing: tuple[str, int, str | None, str, str | None] | None
) -> dict[str, Any]:
    """The hidden attributes to store for ``col`` (REQ-1965), its measured size declared when
    ``col`` says so (REQ-826, A MEASURED SIZE CAN BE DECLARED): the native type recorded is then
    the sized type, as for a domain over a sized numeric, where the source's bare ``numeric``
    said the size was measured. It is stated and not dropped, so a configuration carries the
    declaration: a column stating no native type leaves the stored one as it is."""
    from provisa.core.ir_types import size_measured

    kept = _kept_attributes(col, data_type, existing)
    if col.declare_size and size_measured(data_type, kept["native_type"]):
        kept["native_type"] = data_type
    return kept


def _kept_attributes(
    col: Any, data_type: str, existing: tuple[str, int, str | None, str, str | None] | None
) -> dict[str, Any]:
    """The hidden attributes of ``col`` before its size is declared: the ones this registration
    recorded from the source, else the ones already stored while the column's type is the one
    they were recorded with, else none. A numeric given another size keeps a record of its
    source's numeric: the declared size (``ir_types.declared_numeric_native``)."""
    from provisa.core.ir_types import declared_numeric_native

    native = getattr(col, "native_type", None)
    if native:
        return {
            "array_depth": getattr(col, "array_depth", 0),
            "element_type": getattr(col, "element_type", None),
            "native_type": native,
            "native_platform": getattr(col, "native_platform", None),
        }
    if existing is not None and existing[0] == data_type:
        return {
            "array_depth": existing[1],
            "element_type": existing[2],
            "native_type": existing[3],
            "native_platform": existing[4],
        }
    if existing is not None and (declared := declared_numeric_native(data_type, existing[3])):
        return {
            "array_depth": 0,
            "element_type": None,
            "native_type": declared,
            "native_platform": existing[4],
        }
    return {"array_depth": 0, "element_type": None, "native_type": None, "native_platform": None}


class _NotASubtype(ValueError):
    """The declared subtype; named with its column where the column is written."""


class SubtypeRefused(ValueError):
    """A column declared with a subtype that is no subtype, or not of its data_type (REQ-2171)."""

    def __init__(self, table_name: str, column: str, declared: str, data_type: str) -> None:
        self.table_name, self.column, self.declared, self.data_type = (
            table_name,
            column,
            declared,
            data_type,
        )
        super().__init__(
            f"Column {table_name}.{column} declares the subtype {declared!r}, which is no "
            f"subtype of its type {data_type!r}."
        )


def _stored_subtype(
    data_type: str, declared: str | None, existing: tuple[str, str] | None
) -> tuple[str, str | None]:
    """``(data_type, subtype)`` to store for a column registered as ``data_type`` (REQ-2171): a
    subtype is stored as its base carrying the subtype; a declared subtype is kept with the base
    it is a subtype of; the stored base restated keeps the stored subtype; any other type has
    none."""
    from provisa.core.ir_types import base_type, subtype_named, to_ir

    named = subtype_named(data_type)
    if named is not None:
        return base_type(data_type), named
    if declared:
        named = subtype_named(declared)
        if named is None or to_ir(base_type(named)) != to_ir(data_type):
            raise _NotASubtype(declared)
        return data_type, named
    # The stored base is in its one spelling, a configuration's may be in another
    # (``decimal(21,4)``): the base restated either way.
    if existing is not None and existing[0] == stored_type_of(data_type):
        return data_type, existing[1]
    return data_type, None


def _stored_column_type(
    table: Table, col: Any, resolved: str, existing: tuple[str, str] | None
) -> tuple[str, str | None]:
    """``(data_type, subtype)`` a column is stored with, from the type it resolved to (REQ-1426):
    a subtype as its base (REQ-2171), a numeric in its one spelling (REQ-1961)."""
    try:
        data_type, subtype = _stored_subtype(resolved, getattr(col, "subtype", None), existing)
        return stored_type_of(data_type), subtype
    except _NotASubtype as refused:
        raise SubtypeRefused(table.table_name, col.name, str(refused), resolved) from None
    except ReportedNumericMalformed as malformed:
        raise NumericSizeRefused(table.table_name, col.name, resolved) from malformed


async def stored_column_types(
    conn: "Connection", source_id: str, schema_name: str, table_name: str
) -> dict[str, str]:
    """``{column: data_type}`` as a registered table stores them; empty for a table not yet
    registered. A column stored with a type was settled against its source when it was
    registered with that type (REQ-1965)."""
    result = await conn.execute_core(
        select(table_columns.c.column_name, table_columns.c.data_type)
        .select_from(
            table_columns.join(
                registered_tables, table_columns.c.table_id == registered_tables.c.id
            )
        )
        .where(
            registered_tables.c.source_id == source_id,
            registered_tables.c.schema_name == schema_name,
            registered_tables.c.table_name == table_name,
        )
    )
    return {r.column_name: r.data_type for r in result.fetchall()}


async def listed_types(  # REQ-2320
    conn: "Connection", table: "tuple[str, str, str] | None" = None
) -> "dict[ColumnKey, Listed]":
    """The type recorded of each column from its source, by (source, schema, table, column): the
    columns of ``table`` (source, schema, table), or of every table. One with none is left out."""
    of = select(
        registered_tables.c.source_id,
        registered_tables.c.schema_name,
        registered_tables.c.table_name,
        table_columns.c.column_name,
        table_columns.c.listed_type,
        table_columns.c.listed_by,
    ).select_from(
        registered_tables.join(table_columns, table_columns.c.table_id == registered_tables.c.id)
    )
    if table is not None:
        of = of.where(
            registered_tables.c.source_id == table[0],
            registered_tables.c.schema_name == table[1],
            registered_tables.c.table_name == table[2],
        )
    rows = (await conn.execute_core(of.where(table_columns.c.listed_type.is_not(None)))).fetchall()
    return {(r[0], r[1], r[2], r[3]): Listed(r[4], r[5]) for r in rows}


async def record_first_listed(  # REQ-2320
    conn: "Connection",
    listed: "Mapping[ColumnKey, Listed]",
    money: "Collection[ColumnKey]" = (),
) -> bool:
    """Record each column's type at its source where none is recorded yet, never over one that is:
    another worker's check, or a steward's save, may have recorded it since this one read. Read
    from the source and not authored, so no change is named for it.

    ``money``: those of ``listed`` the source holds as PostgreSQL's money. One the model has as
    money's plain base is recorded as money (REQ-2171) with the type its source gives it. Answers
    whether any was, which is a change the model is built again for; the rest are not (REQ-2320)."""
    from provisa.core import config_stamp
    from provisa.core.ir_types import SUBTYPES

    retyped = 0
    by_table: dict[tuple[str, str, str], dict[str, Listed]] = {}
    for (source_id, schema_name, table_name, column), typed in listed.items():
        by_table.setdefault((source_id, schema_name, table_name), {})[column] = typed
    async with conn.transaction():
        # The model's stamp first, which every writer of the model comes to hold: one part-way
        # through a save is waited for with no row held that it has still to write.
        await config_stamp.hold_model(conn)
        for (source_id, schema_name, table_name), columns in by_table.items():
            table_id = (
                select(registered_tables.c.id)
                .where(
                    registered_tables.c.source_id == source_id,
                    registered_tables.c.schema_name == schema_name,
                    registered_tables.c.table_name == table_name,
                )
                .scalar_subquery()
            )
            name = table_columns.c.column_name
            engines = {c: t.by for c, t in columns.items() if t.by is not None}
            # A statement of their own, ahead of the rest: one that sets a subtype is a change of
            # what is kept of the registry, which the others' is not (registry_generation).
            for column in columns:
                if (source_id, schema_name, table_name, column) in money:
                    retyped += await update_column_values(
                        conn,
                        table_id,
                        column,
                        {
                            "listed_type": columns[column].type,
                            "listed_by": columns[column].by,
                            "subtype": "money",
                        },
                        unset="listed_type",
                        where=(
                            table_columns.c.subtype.is_(None),
                            table_columns.c.data_type == SUBTYPES["money"].base,
                        ),
                    )
            await update_column_values(
                conn,
                table_id,
                sorted(columns),
                {
                    "listed_type": case({c: t.type for c, t in columns.items()}, value=name),
                    "listed_by": case(engines, value=name, else_=None) if engines else None,
                },
                unset="listed_type",
            )
    return retyped > 0


async def registered_columns(
    conn: "Connection", source_id: str, schema_name: str, table_name: str
) -> list[dict]:
    """A registered table's columns in their stored order: each one's name, type, description and
    whether it is a primary key; empty for a table not registered."""
    result = await conn.execute_core(
        select(
            table_columns.c.column_name,
            table_columns.c.data_type,
            table_columns.c.description,
            table_columns.c.is_primary_key,
        )
        .select_from(
            table_columns.join(
                registered_tables, table_columns.c.table_id == registered_tables.c.id
            )
        )
        .where(
            registered_tables.c.source_id == source_id,
            registered_tables.c.schema_name == schema_name,
            registered_tables.c.table_name == table_name,
        )
        .order_by(table_columns.c.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def _load_columns(conn: "Connection", table_id: int) -> list[dict]:
    """A table's columns in service, in registration order (REQ-2248: a retired column is absent
    from its table, and a save of what this returns leaves it retired)."""
    result = await conn.execute_core(
        select(*_COLUMN_PROJECTION)
        .where(table_columns.c.table_id == table_id, table_columns.c.retired.is_(False))
        .order_by(table_columns.c.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def retired_columns(conn: "Connection", table_id: int) -> list[dict]:
    """REQ-2248: a table's retired columns in registration order, each with who retired it,
    when and why."""
    result = await conn.execute_core(
        select(*_COLUMN_PROJECTION, *retirement.stamp_of(table_columns))
        .where(table_columns.c.table_id == table_id, table_columns.c.retired.is_(True))
        .order_by(table_columns.c.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def retired_columns_by_table(conn: "Connection") -> dict[int, list[dict]]:
    """REQ-2248, REQ-1387: every table's retired columns (:func:`retired_columns`) in one read, by
    the table's id; a table with none has no entry."""
    result = await conn.execute_core(
        select(table_columns.c.table_id, *_COLUMN_PROJECTION, *retirement.stamp_of(table_columns))
        .where(table_columns.c.retired.is_(True))
        .order_by(table_columns.c.table_id, table_columns.c.id)
    )
    by_table: dict[int, list[dict]] = {}
    for row in result.fetchall():
        column = dict(row._mapping)
        by_table.setdefault(column.pop("table_id"), []).append(column)
    return by_table


async def load_columns(conn: "Connection", table_id: int) -> list[dict]:
    """A registered table's columns as stored, in registration order."""
    return await _load_columns(conn, table_id)


class NumericSizeRefused(ValueError):
    """A column declared with a numeric size no numeric can have (REQ-1961)."""

    def __init__(self, table_name: str, column: str, declared: str) -> None:
        self.table_name = table_name
        self.column = column
        self.declared = declared
        super().__init__(
            f"column {table_name}.{column} is declared {declared!r}, which is not a numeric "
            "type a column can have: precision is 1 to 76 and scale is 0 to the precision"
        )


class TableDeleteRefused(Exception):
    """A table or view that may not be deleted because other objects refer to it;
    ``dependents`` lists them."""

    def __init__(self, table_id: int, name: str, dependents: list[Dependent]) -> None:
        self.table_id = table_id
        self.name = name
        self.dependents = dependents
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = f"Table {name!r} is still referred to by"
        named = ", ".join(f"{d.ref.kind} {d.ref.id}" for d in dependents)
        super().__init__(f"Table {name!r} is still referred to by: {named}")


class ColumnReadByComputed(ValueError):
    """A column computed columns of its table read (REQ-2378): it is not dropped under them."""


class ColumnDropRefused(ValueError):
    """A save that would drop columns other objects refer to, which the consequences gate did not
    pass (REQ-1969): not feasible, or consequential and not confirmed -- ``assessment`` says which.
    ``columns`` maps each such column to what refers to it. Nothing was changed."""

    def __init__(self, table_name: str, assessment: Assessment) -> None:
        self.table_name = table_name
        self.assessment = assessment
        self.columns = columns = assessment.by_column()
        named = "; ".join(
            f"{column} (referred to by: "
            + ", ".join(f"{d.ref.kind} {d.ref.id}" for d in dependents)
            + ")"
            for column, dependents in columns.items()
        )
        super().__init__(
            f"Table {table_name!r} cannot drop column(s) that are still referred to: {named}"
        )

    def report(self) -> dict[str, list[dict]]:
        return {
            column: [d.as_dict() for d in dependents] for column, dependents in self.columns.items()
        }


class ViewLoopRefused(ValueError):
    """A view whose SQL would read the view itself, directly or through other views;
    ``loop`` is the view names in reading order, starting and ending at the view."""

    def __init__(self, loop: list[str]) -> None:
        self.loop = loop
        super().__init__(
            f"View {loop[0]!r} would read itself: {' -> '.join(loop)}. A view cannot read "
            "itself through other views; change one of them."
        )


async def _source_supplied(
    conn: "Connection", table: Table, manifest: "Manifest | None"
) -> tuple[SuppliedTags | None, bool]:
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags ``table``'s source supplies
    for it, asked of its type's descriptor (``supplied_tags``, or ``brand_tags`` for a branded
    source) with the code ``manifest`` this registration read, and whether they are settled: a
    type or brand that supplies none is. (None, False), amended 2026-12-09: a code table
    registered without its code read (the seed, a rebuild); the first read of its code applies
    them (``provisa.codesource.table``)."""
    source_type = (
        await conn.execute_core(select(sources.c.type).where(sources.c.id == table.source_id))
    ).scalar_one()
    supplied = await supplied_by_source(conn, source_type, table, manifest)
    return supplied, supplied is not None


async def upsert(
    conn: "Connection",
    table: Table,
    *,
    declared: "DeclaredKeys | None" = None,
    withdrawn: bool | None = None,
    config_foreign_keys: "frozenset[str]" = frozenset(),
    manifest: "Manifest | None" = None,
    confirmed: str | None = None,
    kept_tags: "Mapping[str, Sequence[str]]" = MappingProxyType({}),
) -> int | None:  # REQ-013, REQ-016, REQ-133, REQ-155, REQ-156, REQ-260, REQ-334, REQ-393, REQ-399
    """Upsert a registered table and its columns. Returns the table row id.

    REQ-1914: one transaction. The table row, the wholesale column replace and the glossary refs
    commit together, so the config stamp they advance is seen only with the finished table —
    another worker never reloads a table whose columns are deleted and not yet re-inserted.

    REQ-1918: a view whose SQL would read the view itself through other views is refused
    (:class:`ViewLoopRefused`) — it cannot be evaluated, and it is the one way objects could come
    to block each other's deletion in a circle. This is the write path the admin mutations and the
    config loader share, so both refuse it.

    REQ-1969: a registration that drops a column other objects refer to passes the consequences
    gate or is refused (:class:`ColumnDropRefused`). Where only relationships are keyed on the
    column it proceeds on ``confirmed``, the confirmation of exactly that list
    (``Assessment.confirmation``), and flags them for review in this transaction.

    REQ-2170: ``declared`` is what the table's source declares of its keys, as this registration
    read it; a column is a primary or alternate key when the source declares it one, when the
    registration's input does, or (an alternate key) when a relationship is keyed on it. None:
    this registration read no declaration (no driver for the source here), and the input's marks
    are the table's.

    REQ-1921: ``withdrawn`` is written only when given -- by a configuration, which carries it as
    the store holds it. Every other save keeps what is held (a new table is live): a table is
    withdrawn and put back only by ``withdrawTable`` / ``putBackTable``.

    REQ-2141 (amended 2026-12-08, VIEW CONCEPT AND EMPTIED TERMS): ``config_foreign_keys`` are the
    columns a relationship of the configuration being registered makes foreign keys of this table.
    That configuration's relationships are saved after its tables, so a first registration reads
    them here and tags none of them: a foreign key is mechanical and never tagged. A registration
    that is not a configuration's has no such relationships.

    REQ-1375 (amended 2026-12-09): ``manifest`` is a code source's code as this registration read
    it (admin registration prepares it); its table's ``@table tags=`` are applied at the first
    registration. None: this registration read no code (the seed and a rebuild never prepare
    code), and a code table's tags wait for the first read of its code.

    REQ-1923 (amended 2026-12-12): ``kept_tags`` are the tags to apply, by column, of those the
    source supplies: a first registration applies no other to a column named here, and all of its
    own to one that is not (:func:`provisa.core.registration_tags.keeping`)."""
    model_change.name("upsert", model_change.uri(model_uri.table_uri, table))  # REQ-1524
    async with conn.transaction():
        view_sql = getattr(table, "view_sql", None)
        if view_sql:
            saved = TableNames.of(
                {
                    "table_name": table.table_name,
                    "alias": table.alias,
                    "domain_id": domain_policy.table_domain_id(table.domain_id, table.table_name),
                    "schema_name": table.schema_name,
                }
            )
            loop = await view_loop(conn, table.table_name, view_sql, saved)
            if loop:
                raise ViewLoopRefused(loop)
            await refuse_view_calling_agent(conn, table.table_name, view_sql)  # REQ-2478
            await refuse_view_calling_server(conn, table.table_name, view_sql)  # REQ-001
        table_id = await _upsert(
            conn, table, declared, withdrawn, config_foreign_keys, manifest, confirmed, kept_tags
        )
        if table_id is not None:
            from provisa.dq.regulation import uncite_removed

            # REQ-2245: a kept regulation check its contract no longer holds takes its citation.
            await uncite_removed(conn, table_id)
        return table_id


async def naming_rules(conn: "Connection") -> list[dict]:
    """The org's naming rules, as :mod:`provisa.compiler.naming` applies them."""
    from sqlalchemy import select

    from provisa.core.schema_org import naming_rules as naming_rules_t

    return [
        {"pattern": r.pattern, "replacement": r.replacement}
        for r in (
            await conn.execute_core(select(naming_rules_t.c.pattern, naming_rules_t.c.replacement))
        ).fetchall()
    ]


async def _require_not_retired(conn: "Connection", table: Table) -> None:
    """REQ-2248: a retired table keeps its name, and its physical identity with it: registering
    the table again would bring the retired one back by a write that did not ask for it. Refused
    (:class:`RetiredNameTaken`), naming the retired table; restoring it is its own act."""
    from sqlalchemy import and_, func, or_

    # The same physical table, or another one at a retired table's model name (its alias, else
    # its table name) in the same domain.
    model_name = func.coalesce(registered_tables.c.alias, registered_tables.c.table_name)
    held = (
        await conn.execute_core(
            select(registered_tables.c.alias, registered_tables.c.table_name)
            .where(
                registered_tables.c.retired.is_(True),
                or_(
                    and_(
                        registered_tables.c.source_id == table.source_id,
                        registered_tables.c.schema_name == table.schema_name,
                        registered_tables.c.table_name == table.table_name,
                    ),
                    and_(
                        registered_tables.c.domain_id == table.domain_id,
                        model_name == (table.alias or table.table_name),
                    ),
                ),
            )
            .limit(1)
        )
    ).fetchone()
    if held is not None:
        raise retirement.RetiredNameTaken("table", held.alias or held.table_name)


async def _require_label_not_a_domain(conn: "Connection", table: Table) -> None:
    """REQ-572: refuse a table whose Cypher label is an org domain's, naming both
    (:class:`provisa.compiler.naming.LabelClash`)."""
    from sqlalchemy import select

    from provisa.compiler.naming import refuse_label_clash
    from provisa.core.schema_org import domains

    domain_ids = [
        r.id
        for r in (
            await conn.execute_core(select(domains.c.id).where(domains.c.retired.is_(False)))
        ).fetchall()
    ]
    candidate = {
        "source_id": table.source_id,
        "schema_name": table.schema_name,
        "table_name": table.table_name,
        "alias": table.alias,
        "gql_naming_convention": table.gql_naming_convention,
    }
    refuse_label_clash([candidate], domain_ids, await naming_rules(conn))


async def _require_free_sql_address(conn: "Connection", table: Table, domain_id: str) -> None:
    """REQ-1933: refuse a table whose SQL address another registered table in its domain holds,
    naming that table (:class:`provisa.compiler.naming.SqlAddressTaken`). The table itself being
    saved again is not another table."""
    from sqlalchemy import select

    from provisa.compiler.naming import refuse_taken_sql_addresses

    rules = await naming_rules(conn)
    rt = registered_tables
    others = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    rt.c.domain_id,
                    rt.c.source_id,
                    rt.c.schema_name,
                    rt.c.table_name,
                    rt.c.alias,
                    rt.c.gql_naming_convention,
                ).where(rt.c.domain_id == domain_id)
            )
        ).fetchall()
        if (r.source_id, r.schema_name, r.table_name)
        != (table.source_id, table.schema_name, table.table_name)
    ]
    candidate = {
        "domain_id": domain_id,
        "source_id": table.source_id,
        "schema_name": table.schema_name,
        "table_name": table.table_name,
        "alias": table.alias,
        "gql_naming_convention": table.gql_naming_convention,
    }
    refuse_taken_sql_addresses([*others, candidate], rules)


async def _require_landed_if_member(  # REQ-1634
    conn: "Connection", table: Table, domain_id: str
) -> None:
    """A data product's member keeps to what joining one requires (set_members), refused here, the
    last write gate: it stays in each of its products' domain, and it does not become
    parameterized -- a table with a native-filter (query/path-param) column is a function
    f(args) -> rows with no snapshot (provisa/events/boot.py), which never lands and so can never
    back a Share/listing export."""
    stored = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
            )
        )
    ).fetchone()
    products = [] if stored is None else await data_product_repo.products_of_table(conn, stored.id)
    await data_product_repo.require_domain_of_products(
        conn, products, domain_id, f"table {table.table_name}"
    )
    parameterized = any(getattr(c, "native_filter_type", None) is not None for c in table.columns)
    if products and parameterized:
        raise ValueError(
            f"table {table.table_name} has a native-filter (parameterized) column and cannot "
            f"be a member of data product {products[0]!r} — it is never landed"
        )


def _declared_key_columns(table: Table, declared: "DeclaredKeys | None") -> set[str]:
    """The columns ``table``'s registration declares part of a key (REQ-826): its primary key, its
    unique keys and its foreign-key marks, with the keys its source declares."""
    keys = {
        c.name for c in table.columns if c.is_primary_key or c.is_alternate_key or c.is_foreign_key
    }
    keys.update(table.mv_primary_key)
    for unique in table.unique_constraints:
        keys.update(unique.columns)
    if declared is not None:
        keys.update((*declared.primary_key, *declared.alternate_columns))
    return keys


def _kept_primary_key(
    table: Table, declared: "DeclaredKeys | None", stored: "Collection[str]"
) -> frozenset[str]:
    """The ``stored`` primary key of ``table`` this registration leaves standing (REQ-2141): a key
    a relationship derived, or one a person set, is kept while the registration says nothing of
    the table's key. Stating a key replaces it; stating a column of it is no key removes it. Kept
    whole or not at all: part of a composite key identifies no row."""
    if (
        table.mv_primary_key
        or (declared is not None and declared.primary_key)
        or any(c.is_primary_key for c in table.columns)
    ):
        return frozenset()
    silent = {c.name for c in table.columns if "is_primary_key" not in c.model_fields_set}
    return frozenset(stored) if silent.issuperset(stored) else frozenset()


async def _holds_columns(  # REQ-1914, REQ-2248
    conn: "Connection", table_id: int, rows: list[dict[str, Any]]
) -> bool:
    """Whether the columns stored of table ``table_id`` are ``rows``, in their order."""
    held = [
        row._mapping
        for row in (
            await conn.execute_core(
                select(table_columns)
                .where(table_columns.c.table_id == table_id)
                .order_by(table_columns.c.id)
            )
        ).fetchall()
    ]
    # A row in service names no retirement: written, it holds none.
    wanted = [{"retired": False, **row} for row in rows]
    return len(held) == len(wanted) and all(
        all(was[name] == value for name, value in row.items())
        for was, row in zip(held, wanted, strict=True)
    )


async def _upsert(
    conn: "Connection",
    table: Table,
    declared: "DeclaredKeys | None",
    withdrawn: bool | None,
    config_foreign_keys: "frozenset[str]",
    manifest: "Manifest | None",
    confirmed: str | None,
    kept_tags: "Mapping[str, Sequence[str]]",
) -> int | None:
    domain_id = domain_policy.table_domain_id(table.domain_id, table.table_name)  # REQ-1531
    domain_policy.require_table_name(table.table_name, table.alias)  # REQ-1929
    for column in table.columns:  # REQ-266
        domain_policy.refuse_reserved_column(column.name, column.alias)
    await _require_not_retired(conn, table)
    await _require_free_sql_address(conn, table, domain_id)
    await _require_label_not_a_domain(conn, table)
    if table.mdm_mapping:
        # REQ-2281: a table marked as an MDM mapping has the canonical MDM crosswalk table's
        # columns, whoever saves it: an admin, an agent or a configuration.
        from provisa.entities.crosswalk_store import check_mapping

        check_mapping(
            f"{domain_id}.{table.alias or table.table_name}",
            [(c.name, c.alias, c.native_filter_type is not None) for c in table.columns],
        )
    from provisa.core.repositories.region import require_table_region

    await require_table_region(  # REQ-1921: a table names one of its org's regions, or none
        conn,
        f"table {table.source_id}/{table.schema_name}.{table.table_name}",
        getattr(table, "region", None),
    )
    if getattr(table, "row_materialize", False):
        # A table a materialized view reads may not become row-level: refused here, the last
        # write gate, naming the views (provisa/mv/readable_inputs.py).
        from provisa.mv.readable_inputs import require_row_level_switch_allowed

        await require_row_level_switch_allowed(conn, table)
    await _require_landed_if_member(conn, table, domain_id)  # REQ-1634
    # Column data_type is resolved at registration (design time) and PERSISTS: a column type once
    # resolved (by the type-introspection user-assist) survives a config reload even though the YAML
    # carries no type. Capture the currently-stored types before the column replace and reuse any
    # that the incoming config leaves unset (REQ-471) — never null a resolved type back out.
    _existing_rows = (
        await conn.execute_core(
            select(
                table_columns.c.column_name,
                table_columns.c.data_type,
                table_columns.c.is_primary_key,
                table_columns.c.is_foreign_key,
                table_columns.c.is_alternate_key,
                table_columns.c.not_null,
                table_columns.c.array_depth,
                table_columns.c.element_type,
                table_columns.c.native_type,
                table_columns.c.native_platform,
                table_columns.c.listed_type,
                table_columns.c.listed_by,
                table_columns.c.subtype,
                table_columns.c.retired,
                table_columns.c.alias,
            )
            .select_from(
                table_columns.join(
                    registered_tables, table_columns.c.table_id == registered_tables.c.id
                )
            )
            .where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
            )
        )
    ).fetchall()
    _existing_types = {r.column_name: r.data_type for r in _existing_rows}
    # REQ-1426: a column without a type is not registrable. Every writer resolves the type before
    # it gets here (source introspection, SQLGlot annotation for views, the remote mappers' own
    # type maps); persisting NULL made the catalog render "unknown" and left the SQL layer with no
    # type to compile against. Refused here, naming the column, before anything is written.
    _resolved_types: dict[str, str] = {}
    for col in table.columns:
        _resolved = getattr(col, "data_type", None) or _existing_types.get(col.name)
        if not _resolved:
            raise ValueError(
                f"column {table.table_name}.{col.name} has no data_type; declare its data_type "
                "in the configuration (the config loader assigns no types), or register the "
                "table where its source's types are discovered — an untyped column cannot be "
                "persisted"
            )
        if names_null_type(_resolved):  # REQ-1426: the type of NULL is no type
            raise ValueError(
                f"column {table.table_name}.{col.name} is typed as NULL ({_resolved!r}); "
                "resolve the type at registration — a column typed as NULL cannot be persisted"
            )
        _resolved_types[col.name] = _resolved
    # REQ-2171: a column's subtype persists with the base type it was recorded with: an edit that
    # restates the stored base keeps it.
    _existing_subtypes = {
        r.column_name: (r.data_type, r.subtype) for r in _existing_rows if r.subtype
    }
    # REQ-1961, REQ-2171: the stored form, settled once: the column rows write it.
    _stored = {
        col.name: _stored_column_type(
            table, col, _resolved_types[col.name], _existing_subtypes.get(col.name)
        )
        for col in table.columns
    }
    _unsized = [
        col.name
        for col in table.columns
        if unsized_numeric_column(*_stored[col.name], getattr(col, "array_depth", 0))
    ]
    # JSON columns take Python objects directly — SQLAlchemy serializes per dialect.
    values = {
        "source_id": table.source_id,
        "domain_id": domain_id,
        "schema_name": table.schema_name,
        "table_name": table.table_name,
        "alias": getattr(table, "alias", None),
        "description": getattr(table, "description", None),
        "watermark_column": getattr(table, "watermark_column", None),
        "unique_constraints": [
            u.model_dump() for u in getattr(table, "unique_constraints", [])
        ],  # REQ-1093
        "computed_columns": [c.model_dump() for c in table.computed_columns],  # REQ-2378
        "view_sql": getattr(table, "view_sql", None),
        "dq_contract": getattr(table, "dq_contract", None),  # REQ-1443
        "dq_rules": getattr(table, "dq_rules", None),  # REQ-1443 clause 10
        "profiler_source_id": getattr(table, "profiler_source_id", None),  # REQ-1934
        "view_metrics": (
            vm.model_dump() if (vm := getattr(table, "view_metrics", None)) else None
        ),  # REQ-1318
        "golden_record": (
            None if table.golden_record is None else table.golden_record.model_dump()
        ),  # REQ-2281
        "materialize": getattr(table, "materialize", False),
        "mv_refresh_interval": getattr(table, "mv_refresh_interval", 300),
        "mv_debounce_quiet": getattr(table, "mv_debounce_quiet", 0.0),  # REQ-963
        "mv_debounce_max_delay": getattr(table, "mv_debounce_max_delay", 5.0),  # REQ-963
        "push_debounce_quiet": getattr(table, "push_debounce_quiet", 0.0),  # REQ-1733
        "push_debounce_max_delay": getattr(table, "push_debounce_max_delay", 5.0),  # REQ-1733
        "mv_consistency": getattr(table, "mv_consistency", "shared"),  # REQ-879
        "mv_preprocess": getattr(table, "mv_preprocess", None),  # REQ-957
        "mv_hold_on_failing_checks": getattr(table, "mv_hold_on_failing_checks", False),  # REQ-2133
        "business_key": getattr(table, "business_key", []),  # REQ-2109
        "valid_time": getattr(table, "valid_time", None),  # REQ-2109
        "recorded_time": getattr(table, "recorded_time", None),  # REQ-2109
        "mv_persist": getattr(table, "mv_persist", "replace"),  # REQ-965
        "mv_primary_key": getattr(table, "mv_primary_key", []),  # REQ-970
        "mv_incremental": getattr(table, "mv_incremental", False),  # REQ-969
        "mv_rebuild_every": getattr(table, "mv_rebuild_every", None),  # REQ-2249
        "mv_calendar": getattr(table, "mv_calendar", None),  # REQ-962
        "mv_grain": getattr(table, "mv_grain", None),  # REQ-962/1168
        "mv_allowed_lateness": getattr(table, "mv_allowed_lateness", 0.0),  # REQ-961
        "mv_expected_events": getattr(table, "mv_expected_events", None),  # REQ-961
        "mv_business_day_grain": getattr(table, "mv_business_day_grain", False),  # REQ-962
        "modeling_role": getattr(table, "modeling_role", None),  # REQ-1320
        "modeling_history": getattr(table, "modeling_history", None),  # REQ-1320
        "enable_aggregates": table.enable_aggregates,  # REQ-2400: default lives on Table
        "enable_group_by": getattr(table, "enable_group_by", False),
        "live": table.live.model_dump() if table.live else None,
        "change_signal": getattr(table, "change_signal", None),
        "probe_query": getattr(table, "probe_query", None),
        "probe_type": getattr(table, "probe_type", None),
        "freshness_command": table.freshness_command,  # REQ-858
        "load_protected": getattr(table, "load_protected", None),  # REQ-1141
        "replicate": getattr(table, "replicate", None),  # REQ-826
        "region": getattr(table, "region", None),  # REQ-1921
        "off_peak_window": getattr(table, "off_peak_window", None),  # REQ-1141
        "off_peak_tz": getattr(table, "off_peak_tz", None),  # REQ-1141
        # REQ-1865: never written here despite fetch_tables() SELECTing both columns and
        # _validate_row_materialize gating registration on them -- every config-declared
        # row_materialize=True table silently persisted as False, so the row-level cache could
        # never engage no matter what the read side (registry_view.py, ensure_resident,
        # ensure_rows_resident) correctly did with it. Confirmed live: querying the control-plane
        # DB directly showed row_materialize='f'/cache_ttl=NULL for 5 tables fragment.yaml
        # declared row_materialize: true, cache_ttl: 300 on.
        "row_materialize": getattr(table, "row_materialize", False),
        "file_glob": getattr(table, "file_glob", None),  # REQ-788
        "source_file_column": getattr(table, "source_file_column", None),  # REQ-788
        "table_format": getattr(table, "table_format", None),  # REQ-1981
        "source_definition": getattr(table, "source_definition", None),  # REQ-2230
        "import_set": getattr(table, "import_set", None),  # REQ-1954
        "delta": _delta.model_dump()
        if (_delta := getattr(table, "delta", None))
        else None,  # REQ-874
        "cache_ttl": getattr(table, "cache_ttl", None),
        "role_ttl": dict(table.role_ttl),  # REQ-1907
        "root_fields": dict(table.root_fields),  # REQ-194, REQ-627
        "log": None if table.log is None else table.log.model_dump(),  # REQ-2451
        "pagination": paging_row(table.pagination),  # REQ-318
        "arguments": dict(table.arguments) or None,  # REQ-2061
        "landing_filter": table.landing_filter,  # REQ-2062
        "read_wait": table.read_wait,  # REQ-2224
        "freshness_gate": table.freshness_gate,  # REQ-860
        # REQ-1919: every setting a configuration can give a table is the store's to hold.
        "approval_hook": table.approval_hook,
        "mdm_mapping": table.mdm_mapping,  # REQ-2281
        "hot": table.hot,
        "promotions": list(table.promotions),
        "query_template": table.query_template,
        "relay_pagination": table.relay_pagination,
    }
    _update_columns = [
        "domain_id",
        "alias",
        "description",
        "watermark_column",
        "unique_constraints",  # REQ-1093
        "computed_columns",  # REQ-2378
        "view_sql",
        "dq_contract",  # REQ-1443
        "dq_rules",  # REQ-1443 clause 10
        "profiler_source_id",  # REQ-1934
        "view_metrics",  # REQ-1318
        "golden_record",  # REQ-2281
        "materialize",
        "mv_refresh_interval",
        "mv_debounce_quiet",
        "mv_debounce_max_delay",
        "push_debounce_quiet",
        "push_debounce_max_delay",
        "mv_consistency",
        "mv_preprocess",
        "mv_hold_on_failing_checks",  # REQ-2133
        "business_key",  # REQ-2109
        "valid_time",  # REQ-2109
        "recorded_time",  # REQ-2109
        "mv_persist",  # REQ-965
        "mv_primary_key",  # REQ-970
        "mv_incremental",  # REQ-969
        "mv_rebuild_every",  # REQ-2249
        "mv_calendar",  # REQ-962
        "mv_grain",  # REQ-962/1168
        "mv_allowed_lateness",  # REQ-961
        "mv_expected_events",  # REQ-961
        "mv_business_day_grain",  # REQ-962
        "modeling_role",  # REQ-1320
        "modeling_history",  # REQ-1320
        "enable_aggregates",
        "enable_group_by",
        "live",
        "change_signal",
        "probe_query",
        "probe_type",
        "freshness_command",  # REQ-858
        "load_protected",  # REQ-1141
        "replicate",  # REQ-826
        "region",  # REQ-1921
        "off_peak_window",  # REQ-1141
        "off_peak_tz",  # REQ-1141
        "row_materialize",  # REQ-1865
        "file_glob",  # REQ-788
        "source_file_column",  # REQ-788
        "table_format",  # REQ-1981
        # REQ-2230: read from the source at registration only, so a save that did not read it
        # (None: a configuration applied again) keeps what is held.
        *(["source_definition"] if getattr(table, "source_definition", None) is not None else []),
        "import_set",  # REQ-1954
        "delta",  # REQ-874
        "cache_ttl",  # REQ-1865
        "role_ttl",  # REQ-1907
        "root_fields",  # REQ-194, REQ-627
        "log",  # REQ-2451
        "pagination",  # REQ-318
        "arguments",  # REQ-2061
        "landing_filter",  # REQ-2062
        "read_wait",  # REQ-2224
        "freshness_gate",  # REQ-860
        "approval_hook",  # REQ-1919
        "mdm_mapping",  # REQ-2281
        "hot",
        "promotions",
        "query_template",
        "relay_pagination",
    ]
    if withdrawn is not None:  # REQ-1921: a configuration's, as the store holds it
        values["withdrawn"] = withdrawn
        _update_columns.append("withdrawn")
    # REQ-2141 (FIRST REGISTRATION TAGS): whether this save creates the table, read before the
    # table row is written. Only that registration applies the model's tags; a sync never does.
    _registered_before = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.computed_columns,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.class_name,
            ).where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
            )
        )
    ).first()
    _first_registration = _registered_before is None
    # REQ-2141 (A SQL ALIAS IS NO CLASS): the first edit of its alias keeps the name the table had,
    # which its Class is proposed from.
    if (
        _registered_before is not None
        and _registered_before.class_name is None
        and (_registered_before.alias or None) != (table.alias or None)
    ):
        values["class_name"] = table_business_name(
            _registered_before.alias,
            _registered_before.table_name,
            view=_registered_before.view_sql is not None,
        )
        _update_columns.append("class_name")
    table_id = await conn.upsert_returning(
        registered_tables,
        values,
        index_elements=["source_id", "schema_name", "table_name"],
        returning="id",
        update_columns=_update_columns,
    )

    # REQ-826 (KEY COLUMNS MUST DECLARE A SIZE): before any column is written.
    await require_table_keys_sized(
        conn, table, _unsized, _declared_key_columns(table, declared), table_id
    )

    # REQ-1965: the hidden attributes of a natively nested column are recorded from the source at
    # registration and persist with the type they describe: a re-registration that restates the
    # same type without them (a configuration apply, an admin's edit of another field) keeps them.
    _existing_nested = {
        r.column_name: (
            r.data_type,
            r.array_depth,
            r.element_type,
            r.native_type,
            r.native_platform,
        )
        for r in _existing_rows
        if r.native_type
    }
    # REQ-2320: the source's own type of each column persists with the column, whatever type the
    # model gives it: only a registration that states one (a save that asked the source, a
    # configuration that carries it) replaces it. The attributes above are of the type they were
    # recorded with, so they are not kept over another.
    _listed_types = {
        r.column_name: Listed(r.listed_type, r.listed_by) for r in _existing_rows if r.listed_type
    }
    for col in table.columns:
        _was_listed = _listed_types.get(col.name)
        if col.listed_type is None:
            continue
        _listed_types[col.name] = Listed(col.listed_type, col.listed_by)
        if _was_listed is not None and differs(_was_listed, _listed_types[col.name]):
            _existing_nested.pop(col.name, None)
    # REQ-1919: a column's foreign- and alternate-key marks are derived from the relationships
    # that are keyed on it (relationship.upsert), not declared with the table. A re-registration
    # of the table — an apply of a configuration that does not restate its relationships, or an
    # admin's edit — keeps them while those relationships stand.
    _derived_keys = {
        r.column_name: (bool(r.is_foreign_key), bool(r.is_alternate_key)) for r in _existing_rows
    }
    # REQ-2141: so is a primary key, unless this registration says otherwise. A retired column's
    # mark counts where this registration lists the column, which restores it.
    _stated = {col.name for col in table.columns}
    _kept_pk = _kept_primary_key(
        table,
        declared,
        [
            r.column_name
            for r in _existing_rows
            if r.is_primary_key and (not r.retired or r.column_name in _stated)
        ],
    )
    # REQ-2190: NOT NULL is recorded from the source at registration and persists with the column:
    # a re-registration that does not read the source keeps it.
    _not_null = {r.column_name for r in _existing_rows if r.not_null}
    # REQ-1918, REQ-1969: a column this registration no longer lists is dropped, once the
    # consequences gate passes it; refused, the transaction around this call undoes the table
    # row's update. A dropped column's tag assignments are its parts and go with it.
    # REQ-1494: each stable fake's pinned portable definition version, kept while its fake is.
    _held = (
        await conn.execute_core(
            select(
                table_columns.c.column_name,
                table_columns.c.fake,
                table_columns.c.fake_stable,
                table_columns.c.fake_stable_version,
                table_columns.c.synthetic_rule,
                table_columns.c.fake_why,
                table_columns.c.masks,
                table_columns.c.rules_from,
            ).where(table_columns.c.table_id == table_id)
        )
    ).fetchall()
    _pins = {r.column_name: (r.fake, bool(r.fake_stable), r.fake_stable_version) for r in _held}
    # REQ-2094: each column's judgments as stored, for their why.
    _decided = {r.column_name: r for r in _held}
    # REQ-2248: a column this registration no longer lists is RETIRED, not removed: its row, its
    # name and what is attached to it are kept, marked retired. A column is its physical name in
    # its table, so a registration listing a retired column's name lists THAT column, and restores
    # it: its retirement is cleared and what is attached to it is still there. A DIFFERENT column
    # whose business name (alias, else column name) is a retired column's is refused naming it
    # (RetiredNameTaken): the retired name is not taken by another object.
    _listed = {col.name for col in table.columns}
    _retired_names = {
        (r.alias or r.column_name): r.column_name
        for r in _existing_rows
        if r.retired and r.column_name not in _listed
    }
    for col in table.columns:
        held = _retired_names.get(getattr(col, "alias", None) or col.name)
        if held is not None and held != col.name:
            raise retirement.RetiredNameTaken("column", f"{table.table_name}.{held}")
    _retired_columns = {r.column_name for r in _existing_rows if r.retired} - _listed
    for _restored in sorted(
        (r for r in _existing_rows if r.retired and r.column_name in _listed),
        key=lambda r: r.column_name,
    ):
        model_change.name(  # REQ-1524
            "restore",
            model_change.uri(model_uri.column_uri, table, _restored.column_name, _restored.alias),
        )
    _dropped = sorted(set(_existing_types) - _retired_columns - {col.name for col in table.columns})
    if _dropped:
        _assessment = await assess(
            conn, Change(ObjectRef("table", table_id), drops_columns=tuple(_dropped))
        )
        if not _assessment.passes(confirmed):
            raise ColumnDropRefused(table.table_name, _assessment)
        await settle(conn, _assessment)
    # REQ-2248: the rows kept retired -- those retired before and those this registration drops
    # -- read whole, to be written back after the replace below.
    _by = model_change.actor()
    _kept_retired = [
        {
            **{k: v for k, v in r._mapping.items() if k != "id"},
            **(
                {}
                if r.retired
                else retirement.stamped("dropped from the table's registration", _by)
            ),
        }
        for r in (
            await conn.execute_core(
                select(table_columns)
                .where(
                    table_columns.c.table_id == table_id,
                    table_columns.c.column_name.in_(sorted(_retired_columns | set(_dropped))),
                )
                .order_by(table_columns.c.id)
            )
        ).fetchall()
    ]
    # REQ-2094: each column's fake and mask entries carry their why, stamped when they change.
    from provisa.judgments.evidence import evidence as _evidence
    from provisa.judgments.why import stamp_for
    from provisa.security.sensitive import mask_entry_dict

    _reg = {
        "source_id": table.source_id,
        "schema_name": table.schema_name,
        "table_name": table.table_name,
    }
    _whys: dict[str, tuple[dict | None, list[dict]]] = {}
    for col in table.columns:
        _was = _decided.get(col.name)

        def _ev(name: str = col.name) -> Any:
            return _evidence(conn, None, _reg, name)

        _fake_why = None
        if getattr(col, "fake", None) or getattr(col, "synthetic_rule", None):
            _fake_why = await stamp_for(
                conn,
                _was.fake_why if _was is not None else None,
                getattr(col, "fake_why", None),
                changed=_was is None
                or (_was.fake, bool(_was.fake_stable), _was.synthetic_rule)
                != (
                    getattr(col, "fake", None),
                    bool(getattr(col, "fake_stable", False)),
                    getattr(col, "synthetic_rule", None),
                ),
                where=f"{table.table_name}.{col.name} fake",
                evidence=_ev,
            )
        _old_masks = list(_was.masks or []) if _was is not None else []
        _entries = []
        for _i, _e in enumerate(col.masks):
            _new = mask_entry_dict(_e)
            _prev = mask_entry_dict(_old_masks[_i]) if _i < len(_old_masks) else None
            _bare = {k: v for k, v in _new.items() if k != "why"}
            _was_bare = None if _prev is None else {k: v for k, v in _prev.items() if k != "why"}
            _entry_why = await stamp_for(
                conn,
                None if _prev is None else _prev.get("why"),
                _new.get("why"),
                changed=_was_bare != _bare,
                where=f"{table.table_name}.{col.name} mask entry {_i + 1}",
                evidence=_ev,
            )
            _entries.append({**_bare, "why": _entry_why})
        _whys[col.name] = (_fake_why, _entries)
    _control_plane = await _control_plane_role_ids(conn)
    # What each column's list is stored as: a control-plane role is no reader of it.
    _stored_masks = {
        name: [
            e
            if e.get("to") is None  # every other reader: names no role (REQ-2153)
            else {**e, "to": _ungrant_control_plane(e["to"], _control_plane)}
            for e in entries
        ]
        for name, (_, entries) in _whys.items()
    }
    await refuse_unreachable_masks(conn, _stored_masks)  # REQ-2059
    for _name, _masks in _stored_masks.items():  # REQ-2131
        refuse_non_text_constant(_name, _masks, _stored[_name][0])
    # REQ-2141 (FIRST REGISTRATION TAGS): each column as this registration writes it, for the tags
    # a first registration applies. A single-column unique constraint's column is a key (REQ-1093).
    _unique = {
        u.columns[0] for u in getattr(table, "unique_constraints", []) if len(u.columns) == 1
    }
    _registered: list[RegisteredColumn] = []
    _rows: list[dict[str, Any]] = []
    for col in table.columns:
        object_fields_raw = getattr(col, "object_fields", [])
        object_fields = [
            f.model_dump() if hasattr(f, "model_dump") else f for f in object_fields_raw
        ]
        _data_type, _subtype = _stored[col.name]
        _is_pk = (
            getattr(col, "is_primary_key", False)
            or col.name in _kept_pk
            or (declared is not None and col.name in declared.primary_key)  # REQ-2170
        )
        _is_fk = (
            getattr(col, "is_foreign_key", False) or _derived_keys.get(col.name, (False, False))[0]
        )
        # REQ-2141 (amended 2026-12-08): a foreign key the configuration's relationships make
        # takes no first-registration tag; the relationship marks it when it is saved.
        _config_fk = col.name in config_foreign_keys
        _is_ak = (
            getattr(col, "is_alternate_key", False)
            or _derived_keys.get(col.name, (False, False))[1]
            or (declared is not None and col.name in declared.alternate_columns)
        )
        if getattr(col, "native_filter_type", None) is None and not col.name.startswith("_nf_"):
            # Native-filter pseudo-columns derive no terms (REQ-1387) and take no tag.
            _registered.append(
                RegisteredColumn(
                    name=col.name,
                    business_name=getattr(col, "alias", None) or col.name,
                    data_type=_data_type,
                    key=_is_pk or _is_fk or _config_fk or _is_ak or col.name in _unique,
                )
            )
        _rows.append(
            dict(
                table_id=table_id,
                domain_id=domain_id,
                column_name=col.name,
                visible_to=_ungrant_control_plane(col.visible_to, _control_plane),
                masks=_stored_masks[col.name],
                # REQ-1922: kept through a save: what the column was given is not copied again.
                rules_from=_was.rules_from if (_was := _decided.get(col.name)) else None,
                alias=getattr(col, "alias", None),
                description=getattr(col, "description", None),
                data_type=_data_type,
                path=getattr(col, "path", None),
                native_filter_type=getattr(col, "native_filter_type", None),
                native_filter_required=getattr(col, "native_filter_required", None),
                required_by_steward=getattr(col, "required_by_steward", False),  # REQ-1986
                is_primary_key=_is_pk,
                not_null=getattr(col, "not_null", False)
                or getattr(col, "is_primary_key", False)
                or col.name in _not_null
                or (
                    declared is not None
                    and (col.name in declared.primary_key or col.name in declared.not_null)
                ),
                is_foreign_key=_is_fk,
                is_alternate_key=_is_ak,
                object_fields=object_fields,
                # REQ-1959: stored only when it is a scope; the last gate on every write path.
                scope=require_column_scope(col.name, getattr(col, "scope", SCOPE_DOMAIN)),
                gql_selection=getattr(col, "gql_selection", None),
                gql_object_type=getattr(col, "gql_object_type", None),
                gql_is_list=getattr(col, "gql_is_list", False),
                epoch_unit=getattr(col, "epoch_unit", None),
                **_nested_attributes(col, _data_type, _existing_nested.get(col.name)),
                listed_type=_own.type if (_own := _listed_types.get(col.name)) else None,
                listed_by=_own.by if _own else None,
                subtype=_subtype,  # REQ-2171
                fake=getattr(col, "fake", None),  # REQ-1494
                fake_stable=getattr(col, "fake_stable", False),
                fake_stable_version=pinned_version(
                    getattr(col, "fake", None),
                    getattr(col, "fake_stable", False),
                    _pins.get(col.name),
                ),
                synthetic_rule=getattr(col, "synthetic_rule", None),
                fake_why=_whys[col.name][0],  # REQ-2094
                embedding=getattr(col, "embedding", False),  # REQ-421
                embedding_model=getattr(col, "embedding_model", None),
                embedding_source_column=getattr(col, "embedding_source_column", None),
                encrypted=getattr(col, "encrypted", False),  # REQ-1919
            )
        )
    # Those in service, then those kept retired. Rows that already are what is stored are left as
    # they are, so a save that changes no column advances no stamp and has no worker build again.
    _rows += _kept_retired
    if not await _holds_columns(conn, table_id, _rows):
        await conn.execute_core(_delete(table_columns).where(table_columns.c.table_id == table_id))
        for _row in _rows:
            await conn.execute_core(table_columns.insert().values(**_row))
    # REQ-2074: the table's write grants are written with it, as its columns are.
    from provisa.core.repositories import write_grant as write_grant_repo

    await write_grant_repo.replace_for_table(
        conn, table_id, list(table.write_grants), unheld=_control_plane
    )
    if _first_registration:
        # REQ-2141 (FIRST REGISTRATION TAGS): before the glossary refs, so a column tagged
        # technical is excluded from them from the start (REQ-1387).
        # REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): and the tags its source supplies,
        # once, as the model's are; a column the source tags technical takes no model tag.
        _offered, _settled = await _source_supplied(conn, table, manifest)
        _removed = removed_by(table)
        _supplied = _offered
        # REQ-1923 (amended 2026-12-12): less those the person removed before saving.
        if kept_tags:
            _supplied = keeping(_supplied or SuppliedTags(), kept_tags, table.source_id)
        # REQ-2282: and less those the configuration says were removed where it was written.
        if _supplied is not None:
            _supplied = _supplied.without(_removed)
        # REQ-2281: an adopted golden record's columns are what its entity declares them to be, so
        # none is told by its name (provisa.mv.source_tags tags its identifiers).
        await apply_first_registration(
            conn,
            table_id,
            _registered if table.golden_record is None else [],
            # A column whose technical was removed takes no model tag either: the store the
            # removal was made in, and one its configuration is loaded into, tag it alike.
            frozenset() if _offered is None else _offered.technical_columns(),
        )
        if _supplied is not None:
            await apply_supplied(
                conn, table_id, table.source_id, _supplied, [c.name for c in _registered]
            )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(
                source_tags_applied=_settled,
                source_tags=(_offered or SuppliedTags()).recorded_with(_removed),
            )
        )
    if _registered_before is not None:
        # REQ-2378: a computed column is its definition alone, so one this save no longer defines
        # is gone (nothing of it is kept retired) and its tags, which are its parts, go with it.
        _undefined = {c["name"] for c in _registered_before.computed_columns} - {
            *(c.name for c in table.computed_columns),
            *_listed,
        }
        if _undefined:
            await conn.execute_core(
                _delete(tag_assignments).where(
                    tag_assignments.c.table_id == table_id,
                    tag_assignments.c.object_type == "column",
                    tag_assignments.c.column_name.in_(sorted(_undefined)),
                )
            )
    # REQ-1387: this is the single write path for table_columns, so the glossary term
    # lifecycle (create/link on add, remove-or-deprecate on departure) rides it here —
    # every registration source gets it and none can forget it. Native-filter pseudo-columns
    # (_nf_<arg> / native_filter_type) are query-parameter machinery, not business fields,
    # so they derive no terms; the table's business name qualifies TOO-GENERIC phrases.
    await glossary_repo.sync_table_refs(
        conn,
        table_id,
        # REQ-1581: the term derives from the column's BUSINESS name -- its alias where the
        # modeller set one, the physical name where they did not. Aliasing the column is what
        # makes the data self-describing everywhere it is read; the glossary follows it rather
        # than asking for the same correction a second time.
        [
            (c.name, getattr(c, "alias", None) or c.name)
            for c in table.columns
            if getattr(c, "native_filter_type", None) is None and not c.name.startswith("_nf_")
        ]
        # REQ-2378: a computed column is grounded as any column is, by its name.
        + [(c.name, c.name) for c in table.computed_columns],
        # REQ-1591: the domain this upsert writes, which tells same-named terms apart.
        domain=domain_id,
        # REQ-2141 (amended 2026-12-08): a view's business name drops its registered view_ prefix.
        table_context=table_business_name(
            getattr(table, "alias", None),
            table.table_name,
            view=getattr(table, "view_sql", None) is not None,
        ),
    )
    return table_id


#: REQ-1919: the stored settings the admin's table form does not carry, on the table and on each
#: column. An edit through the form keeps each as the store holds it.
KEPT_ON_FORM_EDIT: tuple[str, ...] = (
    "approval_hook",  # REQ-204: kept unless the form carries it (TableInput.approval_hook)
    "hot",
    "mdm_mapping",  # REQ-2281: kept unless the form carries it (TableInput.mdm_mapping)
    "log",  # REQ-2451: kept unless the form carries it (TableInput.log)
    "promotions",
    "relay_pagination",
    "root_fields",  # REQ-627: kept unless the form carries it (TableInput.root_fields)
)
# REQ-2000: a column's embedding and its model are carried by the form, which sets them.
COLUMN_KEPT_ON_FORM_EDIT: tuple[str, ...] = (
    "embedding_source_column",
    "encrypted",
)


async def keep_unedited(conn: "Connection", table: Table) -> Table:
    """``table`` as the admin's form gives it, with the settings the form does not carry taken
    from the stored registration of the same table. A table not yet registered is returned as
    it is."""
    row = (
        await conn.execute_core(
            select(registered_tables).where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
            )
        )
    ).fetchone()
    if row is None:
        return table
    stored = dict(row._mapping)
    stored_columns = {c["column_name"]: c for c in await _load_columns(conn, stored["id"])}
    columns = [
        col.model_copy(
            update={name: stored_columns[col.name][name] for name in COLUMN_KEPT_ON_FORM_EDIT}
        )
        if col.name in stored_columns
        else col
        for col in table.columns
    ]
    kept: dict[str, Any] = {name: stored[name] for name in KEPT_ON_FORM_EDIT}
    kept["promotions"] = list(kept["promotions"])
    if kept["log"] is not None:
        from provisa.core.table_log import TableLog

        kept["log"] = TableLog.model_validate(kept["log"])
    # REQ-2281: who adopted an entity's records, and when, is no field of the form; a view no
    # longer materialized is no golden record, nor is one registered where one was removed.
    if (
        stored["golden_record"] is not None
        and not stored["retired"]
        and table.view_sql
        and table.materialize
    ):
        from provisa.core.models import GoldenRecord

        kept["golden_record"] = GoldenRecord.model_validate(stored["golden_record"])
    held_kafka = (stored["live"] or {}).get("kafka")
    if table.live is not None and table.live.kafka is not None and held_kafka:
        # REQ-813: which message field fills which column is a configuration's; the form has no
        # control for it.
        kafka = table.live.kafka.model_copy(
            update={"field_mapping": dict(held_kafka["field_mapping"])}
        )
        kept["live"] = table.live.model_copy(update={"kafka": kafka})
    # REQ-2074: the form edits a table's columns and settings; its write grants are edited on
    # their own (setTableWriteGrants), so a form edit keeps the stored ones.
    kept["write_grants"] = await _stored_write_grants(conn, stored["id"])
    return table.model_copy(update={**kept, "columns": columns})


async def _stored_write_grants(conn: "Connection", table_id: int) -> "list[WriteGrant]":
    from provisa.core.models import WriteGrant
    from provisa.core.repositories import write_grant as write_grant_repo

    return [WriteGrant.model_validate(g) for g in await write_grant_repo.for_table(conn, table_id)]


#: What a remote source suggests of a table or a column and the model may replace: the stored one
#: is kept, and the source's is taken only while the model has none.
_SUGGESTED: frozenset[str] = frozenset({"alias", "description"})


#: How a column's stored type is held: the old type's, so none of it outlives a change of type.
_OF_ITS_TYPE = (
    "subtype",
    "epoch_unit",
    "array_depth",
    "element_type",
    "native_type",
    "native_platform",
)


def _over_stored(stated: Any, stored: Any) -> Any:
    """``stored`` with what ``stated`` states (the fields it was made with) laid over it."""
    over = {
        name: getattr(stated, name)
        for name in stated.model_fields_set
        if name not in _SUGGESTED or getattr(stored, name) is None
    }
    return stored.model_copy(update=over)


def _held_column(row: "Mapping[str, Any]") -> Column:
    """A stored column's row as the model column it was saved from."""
    return Column.model_validate(
        {
            **{k: v for k, v in row.items() if k in Column.model_fields and v is not None},
            "name": row["column_name"],
        }
    )


async def keep_unstated(conn: "Connection", table: Table) -> Table:  # REQ-1320
    """``table`` as a refresh of its remote source writes it. The source decides which columns the
    table has and their types, and ``table`` states only that; every other setting the model
    holds -- the modeling role and history, the grants, masks and fakes of its columns -- is kept as
    stored. A table not yet registered is returned as it is."""
    stored = await get_by_name(conn, table.source_id, table.schema_name, table.table_name)
    if stored is None:
        return table
    held = Table.model_validate(
        {
            **{k: v for k, v in stored.items() if k in Table.model_fields and v is not None},
            "columns": [_held_column(c) for c in stored["columns"]],
        }
    )
    columns = {c.name: c for c in held.columns}

    def _column(stated: Column) -> Column:
        was = columns.get(stated.name)
        if was is None:
            return stated
        if stated.data_type != was.data_type:
            was = was.model_copy(update={n: Column.model_fields[n].default for n in _OF_ITS_TYPE})
        return _over_stored(stated, was)

    kept = _over_stored(table, held)
    return kept.model_copy(
        update={
            "columns": [_column(c) for c in table.columns],
            "write_grants": await _stored_write_grants(conn, stored["id"]),
        }
    )


class ModelName(NamedTuple):
    """What a table is named by in the model (REQ-1385): its domain and its business name, the
    alias when it has one, else its table name. Never its serial."""

    domain_id: str
    name: str


async def model_name(conn: "Connection", table_id: int) -> ModelName | None:  # REQ-1524
    """The model name of registered table ``table_id``, for naming a change to it in the model's
    history (:func:`provisa.core.model_uri.named_table_uri`). None when there is no such table."""
    row = (
        await conn.execute_core(
            select(
                registered_tables.c.domain_id,
                registered_tables.c.alias,
                registered_tables.c.table_name,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    return None if row is None else ModelName(row.domain_id, row.alias or row.table_name)


def table_version() -> "Label[int]":  # REQ-2307
    """A registered table's version, selected with its row: what an update of it sends back."""
    return object_version.version_of(object_version.TABLE, registered_tables.c.id).label("version")


async def require_read_version(
    conn: "Connection", table: Table, read_at: int, *, grants_sent: bool
) -> None:
    """REQ-2307: hold ``table``'s registration for the update about to be written in this
    transaction, and refuse (:class:`provisa.core.object_version.StaleVersion`) when it changed
    after version ``read_at``, or is no longer registered. An update that sends no write grants
    leaves them as stored, so a change to them alone does not refuse it."""
    from provisa.core import config_stamp

    await config_stamp.hold_model(conn)
    row = (
        await conn.execute_core(
            select(registered_tables.c.id)
            .where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
            )
            .with_for_update()
        )
    ).fetchone()
    if row is None:
        raise object_version.ObjectGone(object_version.TABLE)
    await object_version.require_current(
        conn,
        object_version.TABLE,
        row.id,
        read_at,
        not_sent=None if grants_sent else object_version.WRITE_GRANT,
    )


async def get(conn: "Connection", table_id: int) -> dict | None:  # REQ-013, REQ-393, REQ-399
    result = await conn.execute_core(
        select(registered_tables).where(registered_tables.c.id == table_id)
    )
    row = result.fetchone()
    if row is None:
        return None
    result_dict = dict(row._mapping)
    result_dict["columns"] = await _load_columns(conn, table_id)
    result_dict["product_ids"] = await data_product_repo.products_of_table(conn, table_id)
    return result_dict


async def get_by_name(
    conn: "Connection", source_id: str, schema_name: str, table_name: str
) -> dict | None:  # REQ-013, REQ-155
    result = await conn.execute_core(
        select(registered_tables).where(
            registered_tables.c.source_id == source_id,
            registered_tables.c.schema_name == schema_name,
            registered_tables.c.table_name == table_name,
        )
    )
    row = result.fetchone()
    if row is None:
        return None
    result_dict = dict(row._mapping)
    result_dict["columns"] = await _load_columns(conn, result_dict["id"])
    result_dict["product_ids"] = await data_product_repo.products_of_table(conn, result_dict["id"])
    return result_dict


class AmbiguousTableName(ValueError):
    """A table name that more than one registered table answers to (REQ-014): each is named by
    its ``source.schema.table``, the name that reads as it alone."""

    def __init__(self, name: str, candidates: list[dict]) -> None:
        self.name = name
        self.sources = [str(r["source_id"]) for r in candidates]
        self.candidates = [qualified_name(r) for r in candidates]
        super().__init__(
            f"Table name {name!r} reads as {len(candidates)} tables: "
            f"{', '.join(self.candidates)}. Name one as source.schema.table."
        )


def qualified_name(row: "Mapping[str, Any]") -> str:  # REQ-014
    """A registered table's ``source.schema.table``: the name no other table answers to."""
    return f"{row['source_id']}.{row['schema_name']}.{row['table_name']}"


async def find_by_table_name(
    conn: "Connection",
    table_name: str,
    *,
    to_update: bool = False,
    domain_id: str | None = None,
    held: "Collection[int]" = (),
) -> dict | None:  # REQ-014, REQ-155, REQ-1634
    """Find a registered table by the name a reference gives it: ``source.schema.table``, or its
    virtual name (its alias when set, otherwise its table name).

    A virtual name may be held by tables of several domains (REQ-433). ``domain_id``: the
    reference has a domain of its own (a data product's member), so the name means that domain's
    table, else one of another domain, for the caller to refuse by its domain. ``held``: the ids
    of the tables the reference is already stored against; a name a second table took since
    keeps meaning the stored one. A name that still reads as more than one table raises
    :class:`AmbiguousTableName`, naming each.

    ``to_update``: read it with its ``version``, which the update the caller is about to make
    sends back (REQ-2307)."""
    read = (registered_tables, table_version()) if to_update else (registered_tables,)
    named = _virtually_named(table_name)
    parts = table_name.split(".")
    if len(parts) == 3:
        source_id, schema_name, physical = parts
        named = named | (
            (registered_tables.c.source_id == source_id)
            & (registered_tables.c.schema_name == schema_name)
            & (registered_tables.c.table_name == physical)
        )
    rows = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(*read).where(named).order_by(registered_tables.c.id))
        ).fetchall()
    ]
    if domain_id is not None:
        rows = named_in_domain(rows, domain_id, lambda row: row["domain_id"])
        if rows and rows[0]["domain_id"] != domain_id:
            return rows[0]  # none of its domain: the caller refuses it by the domain it is in
    if len(rows) > 1:
        kept = set(held)
        stored = [r for r in rows if int(r["id"]) in kept]
        if len(stored) != 1:
            raise AmbiguousTableName(table_name, rows)
        rows = stored
    return rows[0] if rows else None


def _virtually_named(table_name: str) -> "ColumnElement[bool]":
    return (registered_tables.c.alias == table_name) | (
        (registered_tables.c.alias.is_(None)) & (registered_tables.c.table_name == table_name)
    )


async def find_named_or_numbered(conn: "Connection", given: str) -> dict | None:  # REQ-2114
    """The registered table a change through the admin API names: by the name
    :func:`find_by_table_name` reads, or by its id. A name is read first, so a table named with
    another table's id is the one meant. For a change made now, never for a declaration: an id is
    one installation's own."""
    named = await find_by_table_name(conn, given)
    if named is not None:
        return named
    # REQ-2114: compared as text, so only the id as it is written is an id.
    found = (
        await conn.execute_core(
            select(registered_tables.c.id).where(_sa_cast(registered_tables.c.id, String) == given)
        )
    ).fetchone()
    return None if found is None else await get(conn, found.id)


async def find_member(conn: "Connection", name: str, domain_id: str) -> dict | None:  # REQ-1634
    """The registered table a data product of ``domain_id`` names ``name``: the one of that virtual
    name in its own domain, or the one of that ``source.schema.table``. Where its domain has none,
    one another domain has, which the membership refuses by its domain. Raises
    :class:`AmbiguousTableName` if two match."""
    return await find_by_table_name(conn, name, domain_id=domain_id)


async def list_all(
    conn: "Connection",
    *,
    parts_of: "Callable[[dict], bool] | None" = None,
    retired: bool = False,
) -> list[dict]:  # REQ-013, REQ-016
    """Every registered table's row in service with its ``product_ids`` (REQ-1634: the products
    it is a member of, in id order), ``columns`` (those in service) and ``write_grants``.
    ``retired`` lists the retired tables instead (REQ-2248), with who, when and why.
    ``parts_of``, when given, says which tables' parts are read: a table it refuses is its row
    alone, with neither key — for a reader that needs no more of it than its row
    (``store_model``'s seeded tables)."""
    from provisa.core.repositories import write_grant as write_grant_repo

    result = await conn.execute_core(
        select(registered_tables)
        .where(registered_tables.c.retired.is_(retired))
        .order_by(registered_tables.c.id)
    )
    rows = [dict(row._mapping) for row in result.fetchall()]
    with_parts = [r["id"] for r in rows if parts_of is None or parts_of(r)]
    # Every table's columns in one read, each table's in registration order (as _load_columns
    # reads one table's): a rebuild lists every table, and a query per table was a query for each.
    columns_read = (
        select(table_columns.c.table_id, *_COLUMN_PROJECTION)
        .where(table_columns.c.retired.is_(False))
        .order_by(table_columns.c.table_id, table_columns.c.id)
    )
    if parts_of is not None:
        columns_read = columns_read.where(table_columns.c.table_id.in_(with_parts))
    columns: dict[int, list[dict]] = {}
    for c in (await conn.execute_core(columns_read)).fetchall():
        column = dict(c._mapping)
        columns.setdefault(column.pop("table_id"), []).append(column)
    grants = await write_grant_repo.by_table(conn)
    memberships = await data_product_repo.table_memberships(conn)
    wanted = set(with_parts)
    for r in rows:
        r["product_ids"] = memberships.get(r["id"], [])
        if r["id"] in wanted:
            r["columns"] = columns.get(r["id"], [])
            r["write_grants"] = grants.get(r["id"], [])  # REQ-2074
    return rows


async def restore(conn: "Connection", table_id: int) -> bool:  # REQ-2248
    """Restore a retired table: the same table, its retirement cleared, served again with the
    columns and links it kept. A column retired on its own stays retired. False when there is
    no such table, or it is not retired."""
    async with conn.transaction():
        row = await get(conn, table_id)
        if row is None or not row["retired"]:
            return False
        model_change.name(  # REQ-1524
            "restore",
            model_change.uri(
                model_uri.named_table_uri, row["domain_id"], row["alias"] or row["table_name"]
            ),
        )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(**retirement.cleared())
        )
        if row["golden_record"] is not None:  # REQ-2281: it is of its entity's Class again
            await glossary_repo.resync_table_refs(conn, table_id)
    return True


async def restore_registered(conn: "Connection", table: Table) -> bool:  # REQ-433, REQ-2248
    """Registering a source table that was removed restores it: the same table (its id, columns
    and links), its retirement cleared, so the registration that follows saves it into the
    domain it names. REQ-433 (amended 2026-11-20): removing a table frees it at once, a table
    registered with no domain included. A different table at a retired table's name is still
    refused (:func:`_require_not_retired`). False when no retired table is that source table."""
    held = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                registered_tables.c.source_id == table.source_id,
                registered_tables.c.schema_name == table.schema_name,
                registered_tables.c.table_name == table.table_name,
                registered_tables.c.retired.is_(True),
            )
        )
    ).fetchone()
    return held is not None and await restore(conn, int(held.id))


async def restore_column(conn: "Connection", table_id: int, column_name: str) -> bool:  # REQ-2248
    """Restore a retired column of a table: the same column, its retirement cleared, in its
    table again with the tags it kept. False when the table has no such retired column."""
    retired_column = (
        table_columns.c.table_id == table_id,
        table_columns.c.column_name == column_name,
        table_columns.c.retired.is_(True),
    )
    async with conn.transaction():
        held = (
            await conn.execute_core(
                select(
                    registered_tables.c.domain_id,
                    registered_tables.c.alias.label("table_alias"),
                    registered_tables.c.table_name,
                    table_columns.c.alias,
                )
                .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
                .where(*retired_column)
            )
        ).fetchone()
        if held is None:
            return False
        model_change.name(  # REQ-1524
            "restore",
            model_change.uri(
                model_uri.named_column_uri,
                held.domain_id,
                held.table_alias or held.table_name,
                column_name,
                held.alias,
            ),
        )
        await conn.execute_core(
            update(table_columns).where(*retired_column).values(**retirement.cleared())
        )
    return True


#: REQ-1919: what :func:`update_values` never sets. A table's id is its key; its domain moves
#: only with a registration (:func:`upsert`), where the guards that answer a domain change run.
_NOT_SET_ALONE = frozenset({"id", "domain_id"})


async def update_values(  # REQ-1919, REQ-2308
    conn: "Connection", table_id: int, values: dict[str, Any]
) -> int:
    """Set ``values`` on the registered table ``table_id``: a setting saved on its own (its
    cache, paging, naming, replication, load window, a view's SQL, a description, its address
    when a view is deployed or a config renames it). Returns the row count changed, 0 when there
    is no such table."""
    refused = sorted(_NOT_SET_ALONE & values.keys())
    if refused:
        raise ValueError(f"table {table_id}: {', '.join(refused)} is not set by update_values")
    held = (
        await conn.execute_core(
            select(
                registered_tables.c.domain_id,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if held is None:
        return 0
    model_change.name(  # REQ-1524
        "update",
        model_change.uri(model_uri.named_table_uri, held.domain_id, held.alias or held.table_name),
    )
    result = await conn.execute_core(
        update(registered_tables).where(registered_tables.c.id == table_id).values(**values)
    )
    if held.view_sql is not None:
        # REQ-2465: an agent's page draws a view by the name it is read by.
        was = held.alias or held.table_name
        alias = values["alias"] if "alias" in values else held.alias
        now = alias or (values["table_name"] if "table_name" in values else held.table_name)
        if now != was:
            await rename_view(conn, held.domain_id, was, now)
    return int(result.rowcount or 0)


async def claim_source_tags(  # REQ-1375, REQ-2308
    conn: "Connection", table_id: int, source_tags: dict[str, Any] | None
) -> bool:
    """Mark the registered table ``table_id`` as given its source's tags
    (``registered_tables.source_tags_applied``) if it was not yet, recording what they are
    (``source_tags``). True: this call claimed it, so the caller applies them; False: they were
    applied already (or there is no such table)."""
    result = await conn.execute_core(
        update(registered_tables)
        .where(
            registered_tables.c.id == table_id,
            registered_tables.c.source_tags_applied.is_(False),
        )
        .values(source_tags_applied=True, source_tags=source_tags)
    )
    return bool(result.rowcount)


async def set_clusters(  # REQ-1919, REQ-2308
    conn: "Connection", clusters: dict[int, tuple[Any, Any, Any]]
) -> None:
    """Store each table's computed clusters (``table_id -> (l1, l2, l3)``) and when they were
    computed: derived at boot, not authored, so no change is named for them. One statement a
    table: outside a transaction no lock is held from one to the next, so a deployment of many
    tables holds up no other writer of the model for the whole pass."""
    for table_id, (l1, l2, l3) in clusters.items():
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(
                l1_cluster=l1,
                l2_cluster=l2,
                l3_cluster=l3,
                clusters_computed_at=_sa_func.now(),
            )
        )


async def record_granted_roles(  # REQ-2281
    conn: "Connection", table_id: int, role_ids: list[str]
) -> None:
    """Record ``role_ids`` as the roles entity view ``table_id`` was granted at this sync: derived
    by the sync, not authored, so no change is named for it. The save passes the consequences gate
    (REQ-1969) as every save of a table does; it neither deletes the view nor drops a column."""
    assessment = await assess(conn, Change(ObjectRef("table", table_id)))
    if not assessment.passes(None):
        raise RuntimeError(
            f"entity view {table_id}: the consequences gate did not pass recording its granted "
            f"roles ({assessment.verdict.value})"
        )
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(granted_roles=sorted(role_ids))
    )


async def record_generated_kind(  # REQ-1443
    conn: "Connection", table_id: int, kind: str
) -> None:
    """Record that Provisa generated view ``table_id``, as ``kind`` (``core.derived_tags``): written
    by its generator, not authored, so no change is named for it, and no save of the table sets or
    clears it. The save passes the consequences gate (REQ-1969) as every save of a table does; it
    neither deletes the view nor drops a column."""
    from provisa.core.derived_tags import GENERATED_KINDS

    if kind not in GENERATED_KINDS:
        raise ValueError(f"view {table_id}: {kind!r} is no kind of view Provisa generates")
    assessment = await assess(conn, Change(ObjectRef("table", table_id)))
    if not assessment.passes(None):
        raise RuntimeError(
            f"view {table_id}: the consequences gate did not pass recording what generated it "
            f"({assessment.verdict.value})"
        )
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(generated_kind=kind)
    )


async def record_source_tags(  # REQ-2281
    conn: "Connection", table_id: int, source_tags: dict[str, Any] | None
) -> None:
    """Record ``source_tags`` as the tags supplied for entity view ``table_id``
    (``registered_tables.source_tags``): derived by the sync, not authored, so no change is named
    for it. The save passes the consequences gate (REQ-1969) as every save of a table does; it
    neither deletes the view nor drops a column."""
    assessment = await assess(conn, Change(ObjectRef("table", table_id)))
    if not assessment.passes(None):
        raise RuntimeError(
            f"entity view {table_id}: the consequences gate did not pass recording its source "
            f"tags ({assessment.verdict.value})"
        )
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(source_tags=source_tags)
    )


async def save_table_row(  # REQ-1919, REQ-2308
    conn: "Connection",
    values: dict[str, Any],
    *,
    update_columns: list[str],
    set_extra: dict[str, Any] | None = None,
) -> int:
    """Register the table the stored row ``values`` describes, or set ``update_columns`` (and the
    expressions in ``set_extra``) on the one held at its source, schema and name: a built-in
    table a boot seeds. Returns its id."""
    model_change.name(  # REQ-1524
        "upsert",
        model_change.uri(model_uri.named_table_uri, values["domain_id"], values["table_name"]),
    )
    return await conn.upsert_returning(
        registered_tables,
        values,
        index_elements=["source_id", "schema_name", "table_name"],
        returning="id",
        update_columns=update_columns,
        set_extra=set_extra,
    )


async def save_column_row(  # REQ-1919, REQ-2308
    conn: "Connection",
    values: dict[str, Any],
    *,
    update_columns: list[str],
    set_extra: dict[str, Any] | None = None,
) -> None:
    """Register the column the stored row ``values`` describes, or set ``update_columns`` (and
    the expressions in ``set_extra``) on the one held at its table and name: a built-in table's
    column a boot seeds."""
    await conn.upsert(
        table_columns,
        values,
        index_elements=["table_id", "column_name"],
        update_columns=update_columns,
        set_extra=set_extra,
    )


async def update_column_values(  # REQ-1919, REQ-2308
    conn: "Connection",
    table_id: "int | ColumnElement[int]",
    column_names: "str | list[str]",
    values: dict[str, Any],
    *,
    unset: str | None = None,
    where: "Sequence[ColumnElement[bool]]" = (),
) -> int:
    """Set ``values`` on the column(s) ``column_names`` of table ``table_id`` (its id, or a scalar
    subquery that selects it by its address): a description, a key or not-null mark, nested
    fields, a judgment's restamped reasons, the types its source gives them. With ``unset``, only
    on those of them that hold nothing in that field yet; with ``where``, only on those that meet
    each of its conditions as well. Returns the row count changed, 0 when none of them is
    registered."""
    names = [column_names] if isinstance(column_names, str) else list(column_names)
    written = [table_columns.c.table_id == table_id, table_columns.c.column_name.in_(names)]
    if unset is not None:
        written.append(table_columns.c[unset].is_(None))
    written.extend(where)
    result = await conn.execute_core(update(table_columns).where(*written).values(**values))
    return int(result.rowcount or 0)


async def set_column_readers(  # REQ-1919, REQ-2308
    conn: "Connection", readers: dict[int, list[str]]
) -> None:
    """Store each column's readers (``column id -> visible_to``), in one statement for every
    column (REQ-2006)."""
    await conn.execute_core_many(
        update(table_columns)
        .where(table_columns.c.id == bindparam("b_id"))
        .values(visible_to=bindparam("b_visible_to", type_=table_columns.c.visible_to.type)),
        [{"b_id": col_id, "b_visible_to": visible_to} for col_id, visible_to in readers.items()],
    )


async def drop_column(  # REQ-1919, REQ-1929, REQ-2308
    conn: "Connection", table_id: int, column_name: str, table_name: str
) -> None:
    """Take column ``column_name`` out of the registration of table ``table_id`` (named
    ``table_name`` in a refusal). Refused (:class:`ColumnDropRefused`), naming them, while other
    objects refer to the column, or (:class:`ColumnReadByComputed`) while a computed column reads
    it; nothing is changed then."""
    assessment = await assess(
        conn, Change(ObjectRef("table", table_id), drops_columns=(column_name,))
    )
    if not assessment.passes(None):
        raise ColumnDropRefused(table_name, assessment)
    from provisa.compiler.computed_expand import inputs
    from provisa.core.repositories.computed_column import computed_reads

    reading = [
        name
        for (_, name), read in (await computed_reads(conn, {table_id})).items()
        if column_name in inputs(read.expression)
    ]
    if reading:  # REQ-2378: as a save dropping it is refused
        raise ColumnReadByComputed(
            f"table {table_name!r}: column {column_name!r} is read by computed column(s) "
            f"{', '.join(reading)}"
        )
    await conn.execute_core(
        _delete(table_columns).where(
            table_columns.c.table_id == table_id, table_columns.c.column_name == column_name
        )
    )


async def delete(  # REQ-014, REQ-1918, REQ-2248
    conn: "Connection", table_id: int, *, reason: str | None = None
) -> bool:
    """Delete one registered table or view: THE delete, for every surface. It RETIRES the table
    (REQ-2248): the row, its name, its columns and everything attached to it are kept, the table
    marked retired with ``reason``, the acting person and the time. False when there is no such
    table, or it is retired already.

    Refused (:class:`TableDeleteRefused`), naming each dependent, while a relationship takes
    part in it — at either end, or through it — a view or materialized view reads it, a metric's
    expression reads it, or a command or webhook returns it. An entity view that reads it is
    generated from the model, not made by anyone, and does not refuse it: the entity views are
    registered again without it, a view left with no input removed (REQ-2281). One transaction.

    Data kept for the table outside the control plane (replica, row-level rows, a view's
    storage relation, cache entries) is not removed here; the caller runs what exists for it.
    """
    ref = ObjectRef("table", table_id)
    async with conn.transaction():
        row = await get(conn, table_id)
        if row is None or row["retired"]:
            return False
        model_change.name(  # REQ-1524
            "retire",
            model_change.uri(
                model_uri.named_table_uri, row["domain_id"], row["alias"] or row["table_name"]
            ),
        )
        from provisa.entities import views as entity_views  # noqa: PLC0415 — it registers
        # its views through this module

        dependents = [a.dependent for a in (await assess(conn, Change(ref, deletes=True))).affected]
        generated = await entity_views.generated(conn, [d.ref for d in dependents])
        blocking = [d for d in dependents if d.ref not in generated]
        if blocking:
            raise TableDeleteRefused(table_id, row["table_name"], blocking)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(**retirement.values(reason))
        )
        if row["golden_record"] is not None:
            # REQ-2281 (amended 2026-12-29): a removed adopted view leaves its entity's Class.
            await glossary_repo.resync_table_refs(conn, table_id)
        if generated:
            await entity_views.sync(conn)
    return True


async def discard(conn: "Connection", table_id: int) -> None:
    """Remove a table's parts and its row WITHOUT asking the guard: for a caller that has
    already established it may go — :func:`delete`."""
    await remove_parts(conn, ObjectRef("table", table_id))
    # The endpoint a remote table is served from is derived from its registration (REQ-316/
    # REQ-318, REQ-1668) and goes with it; it is keyed by the table's name, not its id.
    named = (
        await conn.execute_core(
            select(registered_tables.c.source_id, registered_tables.c.table_name).where(
                registered_tables.c.id == table_id
            )
        )
    ).fetchone()
    if named is not None:
        await conn.execute_core(
            _delete(api_endpoints).where(
                api_endpoints.c.source_id == named.source_id,
                api_endpoints.c.table_name == named.table_name,
            )
        )
    await conn.execute_core(_delete(registered_tables).where(registered_tables.c.id == table_id))


async def missing_generated(  # REQ-1918, REQ-1387
    conn: "Connection", source_id: str, schema_name: str, current: set[str]
) -> dict[str, tuple[int, list[Dependent]]]:
    """The tables in service that a source's generated set no longer contains, by name: each
    one's id and what refers to it (the entity views generated from it left out, as in
    :func:`delete`).

    A remote source's tables are generated from its schema, and re-registering the source
    upserts each by its identity (source, schema, name), so a table that is still there keeps its
    id and everything that refers to it. One the remote no longer has is missing at its source:
    REQ-1387 (amended 2026-11-14) keeps it with its links, and the caller records the finding
    (:mod:`provisa.core.repositories.source_loss`). Nothing is changed here. ``current`` is the
    names in the set just registered."""
    from provisa.entities import views as entity_views  # noqa: PLC0415 -- as in :func:`delete`

    rows = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.table_name)
        .where(
            registered_tables.c.source_id == source_id,
            registered_tables.c.schema_name == schema_name,
            registered_tables.c.retired.is_(False),
            registered_tables.c.table_name.not_in(sorted(current)),
        )
        .order_by(registered_tables.c.table_name)
    )
    missing: dict[str, tuple[int, list[Dependent]]] = {}
    for table_id, name in rows.fetchall():
        change = Change(ObjectRef("table", table_id), deletes=True)
        dependents = [a.dependent for a in (await assess(conn, change)).affected]
        generated = await entity_views.generated(conn, [d.ref for d in dependents])
        missing[name] = (table_id, [d for d in dependents if d.ref not in generated])
    return missing


async def with_stored_columns(  # REQ-1387
    conn: "Connection", table: Table, names: "Collection[str]"
) -> Table:
    """``table`` with its stored columns ``names`` added as they are held: those its source no
    longer lists, which a refresh keeps (amended 2026-11-14, A SOURCE LOSS IS A FINDING)."""
    if not names:
        return table
    stored = await get_by_name(conn, table.source_id, table.schema_name, table.table_name)
    assert stored is not None, f"{table.table_name} holds {sorted(names)}, so it is registered"
    kept = [_held_column(c) for c in stored["columns"] if c["column_name"] in names]
    return table.model_copy(update={"columns": [*table.columns, *kept]})


async def remove_registrations(conn: "Connection", *where) -> None:
    """Remove every registered table matching ``where`` (clauses on ``registered_tables``) —
    for the startup seed removing built-in rows it wrote and no longer declares. The one
    exception to retirement it serves (REQ-2248, amended 2026-11-15): a startup seed may delete
    Provisa's own built-in rows that it no longer declares; they are not a person's objects.

    It declares a set; it is not a deletion of one object, so it does not ask the dependency
    guard, as a full replace does not. What referred to those tables is left to the database, as
    it was when each caller issued this statement itself: removed by the schema's cascades on
    PostgreSQL, left in place on SQLite."""
    await conn.execute_core(_delete(registered_tables).where(*where))


@dataclass(frozen=True)
class SeededColumn:  # REQ-2006, REQ-2308
    """One column of a built-in table a boot seed registers."""

    name: str
    data_type: str
    is_primary_key: bool
    description: str | None


@dataclass(frozen=True)
class SeededTable:  # REQ-2006, REQ-2308
    """One built-in table a boot seed registers (meta, ontology, ops), with its columns."""

    domain_id: str
    table_name: str
    description: str | None
    visible_to: tuple[str, ...]
    columns: tuple[SeededColumn, ...]


def _filled_description(column: Any, seeded: Any) -> Any:
    """A blank description filled with the seeded text, an edited one left (as
    :func:`provisa.api.startup_seed._keep_edited_description`), as an expression over a bound
    ``seeded`` that may be NULL: then the description is left as it is."""
    return _sa_func.coalesce(_sa_func.nullif(column, ""), seeded, column)


async def register_seeded_tables(  # REQ-2006, REQ-1919, REQ-2308
    conn: "Connection",
    source_id: str,
    schema_name: str,
    tables: list[SeededTable],
    *,
    prune_columns: bool,
) -> None:
    """REQ-2006: register ``tables`` under ``source_id``/``schema_name`` as a set, in a fixed number
    of statements whatever their number: each table's row and each column's, inserted when absent;
    a held row keeps what it holds but its domain and a blank description, filled with the seeded
    text (an edited one is kept, :func:`_filled_description`); with ``prune_columns``, a held
    column a table no longer has is removed.

    Written a row at a time, the meta domain's few hundred views and their thousands of columns
    were an UPDATE, a SAVEPOINT and an INSERT each: on cloud, 42 s of a demo template's cold boot,
    every template booting at once after a reset. The seed holds its schema's lock
    (:func:`provisa.api.startup_seed._seed_lock_key`), so no other writer races these rows."""
    if not tables:
        return
    rt = registered_tables
    tc = table_columns
    names = [t.table_name for t in tables]

    async def _held_tables() -> dict[str, Any]:
        rows = await conn.execute_core(
            select(rt.c.id, rt.c.table_name, rt.c.domain_id, rt.c.description).where(
                rt.c.source_id == source_id,
                rt.c.schema_name == schema_name,
                rt.c.table_name.in_(names),
            )
        )
        return {row.table_name: row for row in rows.all()}

    async with conn.transaction():  # one commit for the whole set
        held = await _held_tables()
        await conn.execute_core_many(
            _insert(rt),
            [
                {
                    "source_id": source_id,
                    "domain_id": t.domain_id,
                    "schema_name": schema_name,
                    "table_name": t.table_name,
                    "description": t.description,
                }
                for t in tables
                if t.table_name not in held
            ],
        )
        await conn.execute_core_many(
            update(rt)
            .where(rt.c.id == bindparam("b_id"))
            .values(
                domain_id=bindparam("b_domain"),
                description=_filled_description(
                    rt.c.description, bindparam("b_desc", type_=String)
                ),
            ),
            [
                {"b_id": row.id, "b_domain": t.domain_id, "b_desc": t.description}
                for t in tables
                if (row := held.get(t.table_name)) is not None
                and (row.domain_id != t.domain_id or _blank_filled(row.description, t.description))
            ],
        )
        ids = {name: row.id for name, row in (await _held_tables()).items()}
        missing = sorted(set(names) - set(ids))
        if missing:
            raise RuntimeError(f"{schema_name}: {', '.join(missing)} not registered by the seed")
        held_columns: dict[tuple[int, str], str | None] = {
            (row.table_id, row.column_name): row.description
            for row in (
                await conn.execute_core(
                    select(tc.c.table_id, tc.c.column_name, tc.c.description).where(
                        tc.c.table_id.in_(list(ids.values()))
                    )
                )
            ).all()
        }
        wanted = {(ids[t.table_name], c.name): (t, c) for t in tables for c in t.columns}
        if prune_columns:
            await conn.execute_core_many(
                _delete(tc).where(
                    tc.c.table_id == bindparam("b_table"), tc.c.column_name == bindparam("b_column")
                ),
                [
                    {"b_table": table_id, "b_column": column}
                    for table_id, column in held_columns
                    if (table_id, column) not in wanted
                ],
            )
        await conn.execute_core_many(
            _insert(tc),
            [
                {
                    "table_id": table_id,
                    "domain_id": t.domain_id,
                    "column_name": c.name,
                    "visible_to": list(t.visible_to),
                    "data_type": c.data_type,
                    "is_primary_key": c.is_primary_key,
                    "description": c.description,
                }
                for (table_id, _), (t, c) in wanted.items()
                if (table_id, c.name) not in held_columns
            ],
        )
        await conn.execute_core_many(
            update(tc)
            .where(tc.c.table_id == bindparam("b_table"), tc.c.column_name == bindparam("b_column"))
            .values(description=bindparam("b_desc")),
            [
                {"b_table": table_id, "b_column": c.name, "b_desc": c.description}
                for (table_id, _), (_t, c) in wanted.items()
                if (table_id, c.name) in held_columns
                and _blank_filled(held_columns[(table_id, c.name)], c.description)
            ],
        )


def _blank_filled(held: str | None, seeded: str | None) -> bool:
    """Whether a held description is blank and the seed has text for it."""
    return seeded is not None and not held
