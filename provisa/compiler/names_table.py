# Copyright (c) 2026 Kenneth Stott
# Canary: 2f8e6a1c-5b47-4d93-a0c2-9e7b31d4f856
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The names table: every model object's name on every surface, built once per model version.

REQ-194 (amended 2026-11-07, ONE NAMES TABLE PER MODEL VERSION): the naming authority runs where
the schema is built and produces one table -- for every model object, each surface's name -- with
an index of SQL names ignoring case (REQ-2214). Every clash (case-only, cross-surface, a taken
address) is settled while the table is built under the org's clash policy: refused naming both
objects, or disambiguated from an attribute that tells them apart and frozen as the object's
alias. Every name is checked as it is entered, and each problem is a warning on the object
(THE NAMES TABLE FINDS NAMING PROBLEMS).

This module computes no name itself: every name comes from :mod:`provisa.compiler.naming`.
"""

# Requirements: REQ-194, REQ-2214

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING

from provisa.compiler import naming
from provisa.compiler.context import ModelNotServable

if TYPE_CHECKING:
    from provisa.compiler.schema_types import SchemaInput
    from provisa.compiler.sql_types import CompilationContext, TableMeta

#: REQ-194 (CLASH POLICY): how a name clash is settled. Refuse is the default.
CLASH_POLICIES: tuple[str, ...] = ("refuse", "disambiguate")
DEFAULT_CLASH_POLICY = "refuse"


def clash_policy(org_overrides: Mapping) -> str:  # REQ-194
    """The org's clash policy, from its ``names`` settings override (``org_settings``). An org
    that set none has refuse: REQ-194 (CLASH POLICY) makes refuse the default."""
    names = org_overrides.get("names") or {}
    policy = names.get("clash_policy", DEFAULT_CLASH_POLICY)
    if policy not in CLASH_POLICIES:
        raise ValueError(f"unknown clash policy {policy!r}; expected one of {CLASH_POLICIES}")
    return policy


#: REQ-194 (CLASH POLICY): the kinds whose derived name can be frozen as a stored alias (a
#: table's or view's ``registered_tables.alias``, a column's ``table_columns.alias``). A clash of
#: any other kind is refused under either policy: there is nowhere to keep its new name.
FREEZABLE_KINDS: frozenset[str] = frozenset({"table", "view", "column"})

#: The object kinds the table names (REQ-194, ONE NAMES TABLE PER MODEL VERSION).
OBJECT_KINDS: tuple[str, ...] = (
    "source",
    "table",
    "view",
    "column",
    "relationship",
    "command",
    "enum",
    "enum_value",
    "metric",
)

#: Each surface name a row carries, with the surface its name checks run against
#: (:data:`naming.SURFACES`).
SURFACE_NAMES: dict[str, str] = {
    "sql": "sql",
    "catalog": "sql",
    "graphql_field": "graphql",
    "graphql_type": "graphql",
    "graphql_aggregate": "graphql",
    "graphql_group_by": "graphql",
    "graphql_connection": "graphql",
    "graphql_by_pk": "graphql",
    "graphql_stream": "graphql",
    "graphql_insert": "graphql",
    "graphql_update": "graphql",
    "graphql_delete": "graphql",
    "graphql_enum_value": "graphql",
    "cypher_label": "cypher",
    "cypher_rel_type": "cypher",
    "cypher_property": "cypher",
    "proto_message": "proto",
    "proto_field": "proto",
    "proto_rpc": "proto",
    "pg_constraint": "pg_constraint",
}

#: Surfaces whose names are matched ignoring case: SQL's (REQ-2214), so two names differing only
#: by case are one name there.
_CASE_INSENSITIVE = frozenset({"sql", "catalog", "pg_constraint"})

#: The surfaces of a table's GraphQL query root fields (REQ-467: a root field resolves by them).
_ROOT_FIELD_SURFACES = frozenset(
    {
        "graphql_field",
        "graphql_aggregate",
        "graphql_group_by",
        "graphql_connection",
        "graphql_by_pk",
        "graphql_stream",
    }
)


@dataclass(frozen=True)
class NameRow:
    """One model object's name on one surface."""

    object_kind: str
    object_id: str
    surface: str
    name: str
    physical_name: str
    label: str  # how a message names the object (``pg.public.orders``, ``orders.customer_id``)
    domain_id: str = ""
    table_id: int | None = None  # the table whose readers may see the row (REQ-1132)
    # The namespace the name must be unique in (empty: no uniqueness asked, e.g. a Cypher
    # relationship type many edges share).
    scope: tuple[str, ...] = ()
    alias: bool = False  # the name is an operator-set alias, not derived
    # REQ-194 (CLASH POLICY): what tells this object apart from one of its name, for the
    # disambiguate policy (a relationship's FK column, a table's source, a junction's target).
    attribute: str | None = None
    warnings: tuple[NameWarning, ...] = ()
    # REQ-194 (A COLUMN'S PRIME GROUNDED TERM): on each row of a column, the glossary Property
    # term whose column refs name it, and that term's ontology name (REQ-2163); None on every
    # other row and on a column no term owns.
    prime_term: str | None = None
    prime_term_ontology_name: str | None = None


@dataclass(frozen=True)
class NameWarning:
    """A naming problem recorded on an object (REQ-194, THE NAMES TABLE FINDS NAMING PROBLEMS)."""

    object_kind: str
    object_id: str
    surface: str
    code: str
    message: str


@dataclass(frozen=True)
class NameClash:
    """Two objects that would have one name in one namespace."""

    surface: str
    name: str
    holder: str
    newcomer: str

    def message(self) -> str:
        return (
            f"{self.newcomer} and {self.holder} would both be named {self.name!r} on "
            f"{self.surface}: set an alias on one of them"
        )


class NamesClashRefused(ModelNotServable):  # REQ-194
    """The model holds names that clash; under the refuse policy the model version is not
    built. Every clash is named, with both its objects: a change that would make one is refused
    by name (as every ``ModelNotServable``), never the catch-all's "Internal server error"."""

    code = "model.names_clash"

    def __init__(self, clashes: list[NameClash]) -> None:
        self.clashes = clashes
        message = "; ".join(c.message() for c in clashes)
        self.params = {"clashes": message}
        super().__init__(message)


@dataclass(frozen=True)
class FrozenAlias:
    """REQ-194 (CLASH POLICY): a name the disambiguate policy derived for an object, to be kept as
    its alias so later builds never rename it."""

    object_kind: str
    object_id: str
    surface: str
    alias: str


@dataclass
class NamesTable:
    """The names of one model version."""

    rows: tuple[NameRow, ...]
    frozen_aliases: tuple[FrozenAlias, ...] = ()
    _sql_index: dict[tuple[tuple[str, ...], str], NameRow] = field(default_factory=dict)
    # REQ-194 (THE NAMES TABLE SPANS THE DATA ESTATE): each table of the model version as its
    # names where it lives are derived (:func:`stored_name_rows`). Only the model version's table
    # carries them (:func:`build_model_names`); a context's table resolves client names and
    # names no estate (:func:`context_names`).
    estate: tuple[EstateTable, ...] = ()
    # REQ-467: each object's row on each surface, and each table's (a table or a view, by id).
    _by_object: dict[tuple[str, str, str], NameRow] = field(default_factory=dict, init=False)
    _by_table: dict[tuple[int, str], NameRow] = field(default_factory=dict, init=False)
    # REQ-467: the tables each GraphQL root field (a table's field and its variants) names.
    _root_fields: dict[str, list[NameRow]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        for r in self.rows:
            self._by_object[(r.object_kind, r.object_id, r.surface)] = r
            if r.object_kind in ("table", "view") and r.table_id is not None:
                self._by_table[(r.table_id, r.surface)] = r
                if r.surface in _ROOT_FIELD_SURFACES:
                    self._root_fields.setdefault(r.name, []).append(r)

    @property
    def warnings(self) -> list[NameWarning]:
        return [w for r in self.rows for w in r.warnings]

    def resolve_sql(self, scope: tuple[str, ...], name: str) -> NameRow | None:  # REQ-2214
        """The object an unquoted SQL ``name`` in ``scope`` names, ignoring case; None if none."""
        return self._sql_index.get((scope, name.lower()))

    def table_row(self, table_id: int, surface: str) -> NameRow:  # REQ-467
        """Table ``table_id``'s row on ``surface``. A table the table does not name on that
        surface raises KeyError: a name not in the names table does not exist (REQ-194)."""
        return self._by_table[(table_id, surface)]

    def sql_address(self, table_id: int) -> tuple[str, str]:  # REQ-2361
        """Table ``table_id``'s SQL schema (its domain's SQL name, the namespace its SQL name is
        unique in) and its SQL name, as a statement names it. KeyError when the table names no
        such table on SQL (REQ-194: a name not in the names table does not exist)."""
        row = self.table_row(table_id, "sql")
        return row.scope[1], row.name

    def object_name(self, object_kind: str, object_id: str, surface: str) -> str:  # REQ-467
        """The object's name on ``surface``; KeyError when it has none there."""
        return self._by_object[(object_kind, object_id, surface)].name

    def names_of(self, object_kind: str, object_id: str) -> dict[str, str]:
        """The object's name on each surface."""
        return {
            r.surface: r.name
            for r in self.rows
            if r.object_kind == object_kind and r.object_id == object_id
        }

    def root_field_holders(self, name: str) -> tuple[NameRow, ...]:  # REQ-194, REQ-627
        """Every row whose GraphQL query root field is ``name`` (a table's field or a variant);
        empty when no table's root field is so named."""
        return tuple(self._root_fields.get(name, ()))

    def root_field(self, name: str) -> NameRow | None:  # REQ-467
        """The row of GraphQL query root field ``name`` (a table's field, its aggregate,
        group-by or connection field: the row's surface says which); None when no table's root
        field is so named."""
        held = self._root_fields.get(name)
        if not held:
            return None
        if len(held) > 1:
            raise ValueError(
                f"GraphQL root field {name!r} names tables {sorted(r.table_id or 0 for r in held)}"
            )
        return held[0]


def _key(row: NameRow) -> str:
    return row.name.lower() if row.surface in _CASE_INSENSITIVE else row.name


def _checked(row: NameRow) -> NameRow:
    """``row`` with every problem its name has on its surface recorded as a warning."""
    surface = SURFACE_NAMES[row.surface]
    found = [
        NameWarning(row.object_kind, row.object_id, row.surface, code, f"{row.label}: {message}")
        for code, message in naming.name_problems(row.name, surface)
    ]
    return replace(row, warnings=(*row.warnings, *found)) if found else row


def _conversion_warnings(rows: Iterable[NameRow]) -> dict[tuple[str, str], list[NameWarning]]:
    """Each object's lossy or badly reading conversion, once per object (on its SQL row)."""
    out: dict[tuple[str, str], list[NameWarning]] = {}
    for r in rows:
        if r.surface != "sql" or r.alias or r.object_kind not in ("table", "view", "column"):
            continue
        for code, message in naming.conversion_problems(r.physical_name):
            out.setdefault((r.object_kind, r.object_id), []).append(
                NameWarning(r.object_kind, r.object_id, r.surface, code, f"{r.label}: {message}")
            )
    return out


def build_names_table(
    rows: Iterable[NameRow], policy: str = DEFAULT_CLASH_POLICY
) -> NamesTable:  # REQ-194, REQ-2214
    """The names table of ``rows``: each name checked, each clash settled under ``policy``.

    Rows are taken in the order given (the earlier holds a name), so a caller lists objects in a
    stable order. Under ``refuse`` every clash is collected and :class:`NamesClashRefused` raised
    naming both objects of each. Under ``disambiguate`` the later object is renamed by the
    authority (:func:`naming.disambiguate`) and the name returned as a :class:`FrozenAlias`, with
    a warning on the object."""
    if policy not in CLASH_POLICIES:
        raise ValueError(f"unknown clash policy {policy!r}; expected one of {CLASH_POLICIES}")
    rows = list(rows)
    conversion = _conversion_warnings(rows)
    held: dict[tuple[tuple[str, ...], str], NameRow] = {}
    clashes: list[NameClash] = []
    frozen: list[FrozenAlias] = []
    out: list[NameRow] = []
    for row in rows:
        if row.surface not in SURFACE_NAMES:
            raise ValueError(f"{row.surface!r} is not a names-table surface")
        if row.scope:
            holder = held.get((row.scope, _key(row)))
            if holder is not None and (holder.object_kind, holder.object_id) != (
                row.object_kind,
                row.object_id,
            ):
                clash = NameClash(row.surface, row.name, holder.label, row.label)
                if policy == "refuse" or row.object_kind not in FREEZABLE_KINDS:
                    clashes.append(clash)
                    continue
                scope = row.scope
                new_name = naming.disambiguate(
                    row.object_kind,
                    row.name,
                    row.attribute,
                    lambda n, s=scope, sf=row.surface: (
                        (
                            s,
                            n.lower() if sf in _CASE_INSENSITIVE else n,
                        )
                        in held
                    ),
                )
                # One alias per object: its first renamed surface's name (its SQL name, for a
                # column); its other surfaces derive from that alias at the next build.
                if not any(
                    (f.object_kind, f.object_id) == (row.object_kind, row.object_id) for f in frozen
                ):
                    frozen.append(
                        FrozenAlias(row.object_kind, row.object_id, row.surface, new_name)
                    )
                row = replace(
                    row,
                    name=new_name,
                    alias=True,
                    warnings=(
                        *row.warnings,
                        NameWarning(
                            row.object_kind,
                            row.object_id,
                            row.surface,
                            "disambiguated",
                            f"{clash.message()}; named {new_name!r} instead and kept as its alias",
                        ),
                    ),
                )
            held.setdefault((row.scope, _key(row)), row)
        row = _checked(row)
        extra = conversion.pop((row.object_kind, row.object_id), None)
        if extra:
            row = replace(row, warnings=(*row.warnings, *extra))
        out.append(row)
    if clashes:
        raise NamesClashRefused(clashes)
    out = _shadow_warnings(out)
    index = {
        (r.scope, r.name.lower()): r for r in out if r.surface in ("sql", "catalog") and r.scope
    }
    return NamesTable(rows=tuple(out), frozen_aliases=tuple(frozen), _sql_index=index)


def _shadow_warnings(rows: list[NameRow]) -> list[NameRow]:
    """REQ-194: an alias naming what another object's physical name is, in the alias's scope,
    shadows that object for a reader who knows it by its physical name."""
    physical: dict[tuple[tuple[str, ...], str], NameRow] = {}
    for r in rows:
        if r.scope and r.surface == "sql":
            physical.setdefault((r.scope, r.physical_name.lower()), r)
    out = []
    for r in rows:
        if r.alias and r.scope and r.surface == "sql":
            other = physical.get((r.scope, r.name.lower()))
            if other is not None and (other.object_kind, other.object_id) != (
                r.object_kind,
                r.object_id,
            ):
                r = replace(
                    r,
                    warnings=(
                        *r.warnings,
                        NameWarning(
                            r.object_kind,
                            r.object_id,
                            r.surface,
                            "alias_shadows",
                            f"{r.label}: its alias {r.name!r} is {other.label}'s physical name; "
                            "set a different alias",
                        ),
                    ),
                )
        out.append(r)
    return out


# ── the rows of a built model ──────────────────────────────────────────────────────────────────


def _table_label(tm: TableMeta) -> str:
    return f"{tm.source_id}.{tm.schema_name}.{tm.original_table_name or tm.table_name}"


def model_name_rows(  # REQ-194
    ctx: CompilationContext,
    tables: Iterable[Mapping],
    commands: Iterable[Mapping] = (),
    enums: Mapping[str, Iterable[str]] | None = None,
    sql_name_of: Mapping[int, str] | None = None,
) -> list[NameRow]:
    """Every name of the model compiled into ``ctx`` (the whole model's context, which belongs to
    no role), with ``tables`` (the stored table rows: ``id``, ``source_id``, ``alias``,
    ``view_sql``, ``columns`` with ``column_name`` and ``alias``),
    ``commands`` (each with ``name``, ``kind``, its GraphQL ``field`` and ``table_form``: a read
    whose one GraphQL field is its parameterized table's, REQ-1986 ONE FIELD) and ``enums`` (each
    source enum's labels, by name). ``sql_name_of`` gives each table's bare SQL name as the
    compiler spells it (``sql_rewrite.semantic_table_name``)."""
    stored = {t["id"]: t for t in tables}
    sql_names = sql_name_of or {}
    rows: list[NameRow] = []
    seen_sources: set[str] = set()
    by_type: dict[str, TableMeta] = {}
    # By table, read once: a pass over the whole model for each table is one per table squared.
    columns: dict[int, set[str]] = {}
    for table_id, name in (*ctx.physical_to_sql, *ctx.physical_to_gql):
        columns.setdefault(table_id, set()).add(name)
    for tm in sorted(
        {tm.table_id: tm for tm in ctx.tables.values()}.values(), key=lambda m: m.table_id
    ):
        by_type[tm.type_name] = tm
        t = stored.get(tm.table_id, {})
        if tm.source_id not in seen_sources:
            seen_sources.add(tm.source_id)
            rows.append(
                NameRow(
                    "source",
                    tm.source_id,
                    "catalog",
                    tm.catalog_name,
                    tm.source_id,
                    f"source {tm.source_id}",
                    # Only a catalog named after its source is an address that source takes; a
                    # catalog it is pinned to is shared by design and asks no uniqueness.
                    scope=("catalog",)
                    if naming.is_own_catalog(tm.catalog_name, tm.source_id)
                    else (),
                )
            )
        rows.extend(_table_rows(ctx, tm, t, sql_names.get(tm.table_id)))
        rows.extend(_column_rows(ctx, tm, t, columns.get(tm.table_id, set())))
    rows.extend(_relationship_rows(ctx, by_type))
    rows.extend(_command_rows(commands))
    rows.extend(_enum_rows(enums or {}))
    return rows


def _table_rows(
    ctx: CompilationContext, tm: TableMeta, t: Mapping, sql_name: str | None
) -> list[NameRow]:
    kind = "view" if t.get("view_sql") else "table"
    oid = str(tm.table_id)
    label = _table_label(tm)
    physical = tm.original_table_name or tm.table_name
    convention = tm.gql_convention or naming.active_gql_convention()
    domain_sql = naming.domain_to_sql_name(tm.domain_id)
    bare = naming.bare_field_name(tm.field_name, tm.domain_id)
    proto_type = naming.proto_type_name(tm.type_name)

    def row(surface: str, name: str, scope: tuple[str, ...] = ()) -> NameRow:
        return NameRow(
            kind,
            oid,
            surface,
            name,
            physical,
            label,
            domain_id=tm.domain_id,
            table_id=tm.table_id,
            scope=scope,
            alias=bool(t.get("alias")) and surface == "sql",
            attribute=tm.source_id,
        )

    out = [
        row("sql", sql_name or naming.apply_sql_name(tm.display_name or bare), ("sql", domain_sql)),
        row("graphql_field", tm.field_name, ("graphql_query",)),
        row("graphql_type", tm.type_name, ("graphql_type",)),
        row("cypher_label", naming.apply_cql_label(bare)),
        row("proto_message", proto_type, ("proto_message",)),
        row("proto_field", naming.proto_field_name(tm.field_name), ("proto_query_field",)),
        row("proto_rpc", naming.proto_table_rpcs(proto_type)["query"], ("proto_rpc",)),
    ]
    hasura = naming.hasura_convention_of(convention)
    # REQ-194, REQ-627: a Hasura-preset table's custom root fields, as Hasura set them.
    root_fields: Mapping[str, str] = dict(tm.root_fields) if hasura is not None else {}
    for variant in ("aggregate", "group_by", "connection"):
        name = (
            naming.served_aggregate_field(tm.field_name, convention, root_fields)
            if variant == "aggregate"
            else naming.root_field_variant(tm.field_name, variant, convention)
        )
        out.append(row(f"graphql_{variant}", name, ("graphql_query",)))
    if hasura is not None and ctx.pk_columns.get(tm.table_id):
        # REQ-194: a Hasura-preset table's read of one row by its primary key.
        out.append(
            row(
                "graphql_by_pk",
                naming.custom_root_field(
                    root_fields,
                    "select_by_pk",
                    naming.hasura_root_field(hasura, tm.field_name, suffix="by_pk"),
                ),
                ("graphql_query",),
            )
        )
    if hasura is not None:
        # REQ-194: a Hasura-preset table's streaming subscription, beside its read on the
        # subscription root, so a name it takes is checked against the root fields.
        out.append(
            row(
                "graphql_stream",
                naming.hasura_root_field(hasura, tm.field_name, suffix="stream"),
                ("graphql_query",),
            )
        )
    for op in sorted(ctx.write_ops.get(tm.table_id, frozenset())):
        if f"graphql_{op}" in SURFACE_NAMES:
            out.append(
                row(
                    f"graphql_{op}",
                    naming.mutation_field_name(op, tm.field_name, convention),
                    ("graphql_mutation",),
                )
            )
    if ctx.pk_columns.get(tm.table_id):
        out.append(
            row(
                "pg_constraint",
                naming.pg_pk_constraint_name(sql_name or naming.apply_sql_name(bare)),
                ("pg_constraint", domain_sql),
            )
        )
    return out


def _column_rows(
    ctx: CompilationContext, tm: TableMeta, t: Mapping, columns: set[str]
) -> list[NameRow]:
    aliased = {c["column_name"] for c in t.get("columns", []) if c.get("alias")}
    out: list[NameRow] = []
    metrics = {name for (tid, name) in ctx.metric_exprs if tid == tm.table_id}
    for physical in sorted(columns):
        kind = "metric" if physical in metrics else "column"
        oid = f"{tm.table_id}:{physical}"
        label = f"{_table_label(tm)}.{physical}"

        is_alias = physical in aliased
        make = partial(
            NameRow,
            object_kind=kind,
            object_id=oid,
            physical_name=physical,
            label=label,
            domain_id=tm.domain_id,
            table_id=tm.table_id,
        )

        def row(
            surface: str, name: str, scope: tuple[str, ...] = (), make=make, is_alias=is_alias
        ) -> NameRow:
            return make(
                surface=surface, name=name, scope=scope, alias=is_alias and surface == "sql"
            )

        sql = ctx.physical_to_sql.get((tm.table_id, physical))
        gql = ctx.physical_to_gql.get((tm.table_id, physical))
        if sql is not None:
            out.append(row("sql", sql, ("sql_column", str(tm.table_id))))
        # A field pointing at a registered type is a relationship, not data: the schema builds no
        # column field for it (schema_inputs._build_column_fields), so it holds no name there.
        if gql is not None and (tm.table_id, physical) not in ctx.gql_governed_object_cols:
            out.append(row("graphql_field", gql, ("graphql_type_field", tm.type_name)))
            out.append(row("cypher_property", naming.apply_cql_property(gql)))
            out.append(
                row(
                    "proto_field",
                    naming.proto_field_name(gql),
                    ("proto_field", naming.proto_type_name(tm.type_name)),
                )
            )
    return out


def _relationship_rows(ctx: CompilationContext, by_type: Mapping[str, TableMeta]) -> list[NameRow]:
    out: list[NameRow] = []
    for (type_name, field_name), join in sorted(ctx.joins.items()):
        src = by_type.get(type_name)
        oid = f"{type_name}.{field_name}"
        label = f"relationship {oid}"
        common = {
            "domain_id": src.domain_id if src else "",
            "table_id": src.table_id if src else None,
            "attribute": join.source_column,
        }
        out.append(
            NameRow(
                "relationship",
                oid,
                "graphql_field",
                field_name,
                field_name,
                label,
                scope=("graphql_type_field", type_name),
                **common,
            )
        )
        if join.disable_cypher:
            continue
        if join.via is not None:
            via = join.via
            nominated = {
                "column": via.type_value,
                "table": via.table.table_name,
                "fixed": via.label_fixed,
            }.get(via.label_source)
            if not nominated:
                raise ValueError(f"{label}: junction has no label source nomination")
            rel_type = naming.cql_junction_rel_type(nominated)
        else:
            rel_type = join.cypher_alias or naming.cql_rel_type(field_name, join.cardinality)
        out.append(
            NameRow("relationship", oid, "cypher_rel_type", rel_type, field_name, label, **common)
        )
    return out


def _command_rows(commands: Iterable[Mapping]) -> list[NameRow]:
    out: list[NameRow] = []
    for c in sorted(commands, key=lambda c: c["name"]):
        root = "graphql_mutation" if c.get("kind") == "mutation" else "graphql_query"
        label = f"command {c['name']}"
        # REQ-1986 (ONE FIELD): a read with its parameterized table on has no GraphQL field of
        # its own; its field is the table's, named by the table's row.
        if not c["table_form"]:
            out.append(
                NameRow(
                    "command",
                    c["name"],
                    "graphql_field",
                    c["field"],
                    c["name"],
                    label,
                    domain_id=c.get("domain") or "",
                    scope=(root,),
                )
            )
        out.append(
            NameRow(
                "command",
                c["name"],
                "proto_rpc",
                naming.proto_command_rpc(c["field"]),
                c["name"],
                label,
                scope=("proto_rpc",),
            )
        )
    return out


def _enum_rows(enums: Mapping[str, Iterable[str]]) -> list[NameRow]:
    out: list[NameRow] = []
    for enum_name in sorted(enums):
        type_name = naming.gql_enum_type_name(enum_name)
        out.append(
            NameRow(
                "enum",
                enum_name,
                "graphql_type",
                type_name,
                enum_name,
                f"enum {enum_name}",
                scope=("graphql_type",),
            )
        )
        for label in enums[enum_name]:
            out.append(
                NameRow(
                    "enum_value",
                    f"{enum_name}:{label}",
                    "graphql_enum_value",
                    naming.gql_enum_value_name(label),
                    label,
                    f"enum {enum_name} value {label!r}",
                    scope=("graphql_enum_value", type_name),
                )
            )
    return out


def build_model_names(
    ctx: CompilationContext, si: SchemaInput, policy: str
) -> NamesTable:  # REQ-194
    """The names table of the model version whose whole-model context is ``ctx``, built from
    ``si`` (that context's input): its tables, commands and source enums, under the org's clash
    ``policy``. Raises :class:`NamesClashRefused` under refuse when any names clash."""
    from provisa.compiler.operation_function import has_table_form
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.core.command_bindings import binding_name

    commands = []
    for c in [*si.functions, *si.webhooks]:
        field_name = binding_name(c, "graphql")
        if field_name is not None:
            commands.append(
                {
                    "name": c["name"],
                    "kind": c.get("kind"),
                    "field": field_name,
                    "domain": c.get("domain_id"),
                    "table_form": has_table_form(c),
                }
            )
    enums = {
        pg_name: [v.value for v in enum_type.values.values()]
        for pg_name, enum_type in si.enum_types.items()
    }
    rows = model_name_rows(
        ctx,
        si.tables,
        commands=commands,
        enums=enums,
        sql_name_of={tm.table_id: semantic_table_name(tm) for tm in ctx.tables.values()},
    )
    return replace(build_names_table(rows, policy), estate=estate_tables(ctx, si.tables))


# ── the names a compilation context resolves by ───────────────────────────────────────────────


def context_names(ctx: CompilationContext) -> NamesTable:  # REQ-467, REQ-194
    """The names table of the objects ``ctx`` holds: what SQL, Cypher and GraphQL resolve a
    model name by (REQ-467), so no language derives a name of its own. Built once per context
    (kept on ``ctx.lowering_memo`` beside the other lookups derived from it) from the same rows
    as the model version's table (:func:`model_name_rows`). Its clashes are not settled again:
    the model version's build settled every one (:func:`build_model_names`), and a context holds
    a subset of that model's objects under the same names."""
    from provisa.compiler.sql_rewrite import context_derived, semantic_table_name

    def build(c: CompilationContext) -> NamesTable:
        metas = {tm.table_id: tm for tm in c.tables.values()}.values()
        rows = model_name_rows(
            c, (), sql_name_of={tm.table_id: semantic_table_name(tm) for tm in metas}
        )
        return NamesTable(rows=tuple(rows))

    return context_derived(ctx, ("names", naming.active_gql_convention()), build)


def root_field(ctx: CompilationContext, field_name: str) -> tuple[str, TableMeta] | None:  # REQ-467
    """What GraphQL query root field ``field_name`` reads in ``ctx``, resolved through the names
    table: its surface (``graphql_field``, ``graphql_aggregate``, ``graphql_group_by``,
    ``graphql_connection``, ``graphql_by_pk``, ``graphql_stream``) and its table. None when no table of ``ctx`` has a root field so
    named."""
    from provisa.compiler.sql_rewrite import context_derived

    row = context_names(ctx).root_field(field_name)
    if row is None:
        return None
    assert row.table_id is not None  # a table's root-field row carries its table (_table_rows)
    # Each table by id, as the context holds it under its own root field.
    by_id = context_derived(
        ctx,
        "tables_by_id",
        lambda c: {tm.table_id: tm for key, tm in c.tables.items() if key == tm.field_name},
    )
    return row.surface, by_id[row.table_id]


def root_table(ctx: CompilationContext, field_name: str) -> TableMeta:  # REQ-467
    """The table GraphQL query root field ``field_name`` reads in ``ctx``. A field no table has
    raises KeyError, as no name outside the names table exists (REQ-194)."""
    found = root_field(ctx, field_name)
    if found is None:
        raise KeyError(field_name)
    return found[1]


# ── the names of the data estate (REQ-194, THE NAMES TABLE SPANS THE DATA ESTATE) ──────────────


@dataclass(frozen=True)
class EstateTable:
    """One table of a model version, as its names where it lives and where it is published are
    derived: its registered address, the address the engine reads it at, the business name its
    URI carries (REQ-1385) and its registered columns."""

    table_id: int
    kind: str  # table | view
    source_id: str
    schema_name: str
    table_name: str  # the registered (source-native) table name
    engine_address: str  # catalog.schema.table, as the bound engine reads it
    business_name: str  # its alias, else its table name (model_uri.table_uri)
    domain_id: str
    label: str
    # REQ-194 (ONLY ADMITTED OBJECTS, NOT EVERY NAME HAS A SOURCE NAME): registered from a source
    # -- not a model-defined view and not a system or meta table.
    admitted: bool
    # Each registered column: its name, its alias (the name its URI carries) and its path at the
    # source (None: the column is the source's column of that name).
    columns: tuple[tuple[str, str | None, str | None], ...]


@dataclass(frozen=True)
class Estate:
    """What the data estate holds of the model's objects when the names table is stored: the
    bound engine and the replicas it keeps, every name an export target carries, and the
    glossary terms the objects realise."""

    org_id: str | None
    engine: str  # the bound engine's name
    # A replicated table's replica address in the engine's store, (schema, table), by the
    # table's registered identity (source_id, schema_name, table_name).
    replicas: Mapping[tuple[str, str, str], tuple[str, str]]
    # Each export target's names, by the Provisa URI of what it carries (catalog_bindings):
    # only what was exported to it.
    exports: Mapping[str, Mapping[str, str]]
    terms: Mapping[int, str]  # each glossary term in force, by id
    column_terms: Mapping[
        tuple[int, str], int
    ]  # a column's owning Property term, by (table, column)
    table_terms: Mapping[int, int]  # a table's Class term, by table id


def estate_tables(ctx: CompilationContext, tables: Iterable[Mapping]) -> tuple[EstateTable, ...]:
    """Each table of ``ctx`` (a model version's whole-model context) with its stored row from
    ``tables``, as :class:`EstateTable`."""
    from provisa.security.rights import SYSTEM_DOMAINS

    stored = {t["id"]: t for t in tables}
    out = []
    for tm in sorted(
        {tm.table_id: tm for tm in ctx.tables.values()}.values(), key=lambda m: m.table_id
    ):
        t = stored[tm.table_id]
        view = bool(t.get("view_sql"))
        out.append(
            EstateTable(
                table_id=tm.table_id,
                kind="view" if view else "table",
                source_id=t["source_id"],
                schema_name=t["schema_name"],
                table_name=t["table_name"],
                engine_address=f"{tm.catalog_name}.{tm.schema_name}.{tm.table_name}",
                business_name=t.get("alias") or t["table_name"],
                domain_id=t["domain_id"],
                label=_table_label(tm),
                admitted=not view and tm.domain_id not in SYSTEM_DOMAINS,
                columns=tuple(
                    (c["column_name"], c.get("alias"), c.get("path")) for c in t["columns"]
                ),
            )
        )
    return tuple(out)


def stored_name_rows(names: NamesTable, estate: Estate) -> list[NameRow]:  # REQ-194
    """The rows the stored names table holds for model version ``names``: its client surfaces'
    rows, each of a column carrying the column's prime grounded term, and the names of the data
    estate -- each admitted object's ``source`` name, each table's ``engine:<engine>`` address
    and its ``replica:<engine>`` one when it is replicated, ``export:<target>`` for each export
    target that carries the object, and ``term:<id>`` for each glossary term it realises. None
    is invented: an object with no such name has no such row."""
    from provisa.core.model_uri import (
        command_uri,
        metric_uri,
        named_column_uri,
        named_table_uri,
        source_uri,
    )

    by_table = {e.table_id: e for e in names.estate}
    out: list[NameRow] = list(names.rows)

    def exported(uri: str) -> list[tuple[str, str]]:
        return [
            (target, carried[uri])
            for target, carried in sorted(estate.exports.items())
            if uri in carried
        ]

    def estate_row(
        kind: str,
        oid: str,
        surface: str,
        name: str,
        physical: str,
        label: str,
        e: EstateTable | None,
    ) -> NameRow:
        return NameRow(
            kind,
            oid,
            surface,
            name,
            physical,
            label,
            domain_id=e.domain_id if e is not None else "",
            table_id=e.table_id if e is not None else None,
        )

    def term_row(
        kind: str, oid: str, term_id: int, physical: str, label: str, e: EstateTable
    ) -> NameRow:
        return estate_row(kind, oid, f"term:{term_id}", estate.terms[term_id], physical, label, e)

    # The objects that are not a table's: a source, a command and a metric, each once.
    others: dict[tuple[str, str], NameRow] = {}
    for r in names.rows:
        if r.object_kind in ("source", "command", "metric"):
            others.setdefault((r.object_kind, r.object_id), r)
    for (kind, oid), r in others.items():
        if kind == "source":
            uri, e = source_uri(estate.org_id, oid), None
        elif kind == "command":
            uri, e = command_uri(estate.org_id, oid), None
        else:
            assert r.table_id is not None  # a metric's row carries its table (_column_rows)
            uri, e = metric_uri(estate.org_id, _column_key(oid)[1]), by_table[r.table_id]
        for target, name in exported(uri):
            out.append(estate_row(kind, oid, f"export:{target}", name, r.physical_name, r.label, e))

    for e in names.estate:
        oid = str(e.table_id)
        identity = (e.source_id, e.schema_name, e.table_name)
        if e.admitted:
            out.append(
                estate_row(
                    e.kind,
                    oid,
                    "source",
                    f"{e.schema_name}.{e.table_name}",
                    e.table_name,
                    e.label,
                    e,
                )
            )
        if e.kind == "table":
            out.append(
                estate_row(
                    e.kind,
                    oid,
                    f"engine:{estate.engine}",
                    e.engine_address,
                    e.table_name,
                    e.label,
                    e,
                )
            )
        replica = estate.replicas.get(identity)
        if replica is not None:
            out.append(
                estate_row(
                    e.kind,
                    oid,
                    f"replica:{estate.engine}",
                    f"{replica[0]}.{replica[1]}",
                    e.table_name,
                    e.label,
                    e,
                )
            )
        table_address = named_table_uri(estate.org_id, e.domain_id, e.business_name)
        for target, name in exported(table_address):
            out.append(estate_row(e.kind, oid, f"export:{target}", name, e.table_name, e.label, e))
        class_term = estate.table_terms.get(e.table_id)
        if class_term is not None:
            out.append(term_row(e.kind, oid, class_term, e.table_name, e.label, e))
        for column, alias, path in e.columns:
            coid = f"{e.table_id}:{column}"
            clabel = f"{e.label}.{column}"
            if e.admitted:
                out.append(estate_row("column", coid, "source", path or column, column, clabel, e))
            uri = named_column_uri(estate.org_id, e.domain_id, e.business_name, column, alias)
            for target, name in exported(uri):
                out.append(estate_row("column", coid, f"export:{target}", name, column, clabel, e))
            term_id = estate.column_terms.get((e.table_id, column))
            if term_id is not None:
                out.append(term_row("column", coid, term_id, column, clabel, e))
    return [_with_prime_term(r, estate) for r in out]


def _with_prime_term(r: NameRow, estate: Estate) -> NameRow:
    """``r`` carrying its column's prime grounded term, when it is a row of a column a term
    owns directly (REQ-194, A COLUMN'S PRIME GROUNDED TERM)."""
    if r.object_kind != "column":
        return r
    term_id = estate.column_terms.get(_column_key(r.object_id))
    if term_id is None:
        return r
    term = estate.terms[term_id]
    return replace(r, prime_term=term, prime_term_ontology_name=naming.ontology_name(term))


def _column_key(object_id: str) -> tuple[int, str]:
    table_id, column = object_id.split(":", 1)
    return int(table_id), column
