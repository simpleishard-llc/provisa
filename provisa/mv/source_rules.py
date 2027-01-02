# Copyright (c) 2026 Kenneth Stott
# Canary: ca234ef2-2946-4f35-8c65-2d8e7d3949c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a materialized view's columns start with: the masks of the source columns each comes from,
and those columns' role restrictions, stored as the view's own (REQ-1922).

A materialized view has its own rules and only those. The copy is made once, in the transaction
that makes the view, after its rows are written, and for each column a later save adds. It is a
convenience to the view's owner, a starting point to edit: nothing done at a source follows, and
nothing is taken back when the definition changes. A column a changed definition feeds from another
source column too is given that one's rules beside its own, once; one it does not is left as its
owner made it.

A column so given its rules holds the record of it (``table_columns.rules_from``): every source
column it has been given the rules of, those among them that had any to give, and what its
registration stated of it: a configuration file that states the same again leaves it as its owner
made it. A view with no record was made before a view had rules of its own, and is judged by
its sources until it is made again. So is one a column of which waits: a column made, added or
given another definition while what feeds it was not registered, or itself waited, has no rules to
be given and holds no record. An adopted golden record's waits so for its entity to be in service
(REQ-2281). A load gives a waiting column its rules once what feeds it has them; a save does too,
where the view's other columns have theirs."""

# Requirements: REQ-1922, REQ-2059, REQ-2163, REQ-2180, REQ-2278, REQ-2281

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import select
from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID, MaskEntry
from provisa.core.schema_org import (
    domains,
    registered_tables,
    table_columns,
    tracked_functions,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import Table
    from provisa.entities.served import ServedTable
    from provisa.security.copied_masks import SourceMasks
    from provisa.security.masking import MaskingRule

#: A registered column: its table's id and its name.
_Column = tuple[int, str]
#: Where a view's column comes from: the source columns its value is computed from, and whether it
#: holds one's values as they are.
_Origin = tuple[frozenset[_Column], bool]


class Defined(NamedTuple):
    """What says where a view's columns come from: its SQL, and for a bitemporal one the columns
    its versions are told apart and dated by."""

    sql: str
    business_key: list[str]
    valid_time: str | None
    recorded_time: str | None

    @classmethod
    def of(cls, row: Mapping[str, Any]) -> "Defined":
        times = (row["business_key"], row["valid_time"], row["recorded_time"])
        return cls(defined_sql(row), *times)

    def same_as(self, other: "Defined") -> bool:
        from provisa.compiler.view_expand import parsed_view

        if self[1:] != other[1:]:
            return False
        return self.sql == other.sql or parsed_view(self.sql) == parsed_view(other.sql)

    def given_anew(self, earlier: "Defined", names: Iterable[str]) -> set[str]:
        """Those of the columns ``names`` this does not surely give as ``earlier`` did
        (:func:`_given_anew`)."""
        from provisa.compiler.view_expand import parsed_view

        if self.same_as(earlier):
            return set()
        anew = None
        if self[1:] == earlier[1:]:
            now, was = parsed_view(self.sql), parsed_view(earlier.sql)
            anew = _given_anew(now, was, names)
        return set(names) if anew is None else anew & set(names)


def _given_anew(now: exp.Expr, was: exp.Expr, names: Iterable[str] = ()) -> set[str] | None:
    """The columns the query ``now`` gives, or is asked for as ``names``, that ``was`` did not
    surely give so: written otherwise, or read of one that is, in the SELECT itself or in a query
    it reads from. None where any of them may be: the rest of the two is not the same. Which rows
    a WHERE keeps is no part of a column's value. Both trees are the caller's to give up."""
    from provisa.mv.item_columns import gives_one_column
    from provisa.mv.transform_view_rules import _relations, _said

    if not (isinstance(now, exp.Select) and isinstance(was, exp.Select)):
        return None
    if not all(gives_one_column(item) for item in now.expressions):
        return None  # any of its columns may be one of a star's
    items: list[dict[str, list[exp.Expr]]] = []
    for select_ in (now, was):
        said: dict[str, list[exp.Expr]] = {}
        for item in select_.expressions:
            said.setdefault(_said(item), []).append(item.copy())
        items.append(said)
        select_.set("expressions", [])
        select_.set("where", None)
    given, had = items

    # What the queries read from give anew, by the name each is read as; then the rest alone.
    inner: set[str] = set()
    read_as: set[str] = set()
    within = [[r for r in _relations(q) if isinstance(r, exp.Subquery)] for q in (now, was)]
    for one, other in zip(*within):
        if one.this != other.this:
            changed = _given_anew(one.this, other.this)
            if changed is None or one.args.get("pivots") or one.alias_column_names:
                return None
            if changed:
                inner |= {n.lower() for n in changed}
                read_as.add(one.alias_or_name.lower())
        one.set("this", exp.Null())
        other.set("this", exp.Null())
    if now != was:
        return None

    def reads(node: exp.Expr, changed: set[str]) -> bool:
        """Whether ``node`` may read a column of ``changed``, by its name or in a whole row."""
        if read_as and node.find(exp.Star) is not None:
            return True
        parts = [[p.name.lower() for p in c.parts] for c in node.find_all(exp.Column)]
        return any(changed.intersection(p) or (len(p) == 1 and p[0] in read_as) for p in parts)

    if inner and (
        reads(now, inner)
        or any(j.args.get("using") or j.args.get("method") for j in now.args.get("joins") or [])
    ):
        return None
    anew = {n for n in {*given, *had, *names} if len(given.get(n, ())) != 1}
    anew |= {n for n in given if given[n] != had.get(n)}
    while True:
        # An engine may read an unqualified name as another item of the SELECT.
        named = inner | {n.lower() for n in anew}
        more = {n for n in given.keys() - anew if reads(given[n][0], named)}
        if not more:
            return anew
        anew |= more


class Held(NamedTuple):
    """A view's column as stored: its mask list, its readers, and the record of what its rules
    were copied from; None where they never were."""

    masks: list[dict]
    readers: list[str]
    record: dict[str, Any] | None
    data_type: str | None


@dataclass
class Stored:
    """The views in service, as stored."""

    #: Each one's columns, by its table's id.
    columns: dict[int, dict[str, Held]] = field(default_factory=dict)
    #: Those declared materialized, but one landed for a transform or a command it applies.
    ruled_alone: set[int] = field(default_factory=set)
    #: What each one declared materialized is defined by.
    defined: dict[int, Defined] = field(default_factory=dict)
    #: Those of them that adopt an entity's golden records: what feeds a column of one is said by
    #: its entity too (REQ-2281).
    golden: set[int] = field(default_factory=set)
    #: Those of them that name a region (REQ-1921).
    homed: set[int] = field(default_factory=set)

    def recorded(self, table_id: int) -> bool:
        """Whether view ``table_id`` was given rules of its own."""
        return any(h.record is not None for h in self.columns.get(table_id, {}).values())

    def judged_alone(self, table_id: int) -> bool:
        """Whether view ``table_id`` is judged by its own rules alone: every column of it was given
        them. One that waits (:meth:`_Copier._waiting`) would be read with no rules at all."""
        if table_id not in self.ruled_alone or not self.recorded(table_id):
            return False
        return all(h.record is not None for h in self.columns[table_id].values())


#: The columns of a hub, values, link or edge table that hold what a source column holds; the
#: others are the build's own (a hub key, a score, a date, a rule's name).
_HOLDING = {
    "hub": frozenset({"display_name", "norm_name"}),
    "values": frozenset({"value"}),
    "links": frozenset({"raw_value", "norm_value", "row_key"}),
    "edges": frozenset({"source_row", "span", "spelling"}),
}
_NAME_ROLES = ("name", "alias")


def stored_alone(
    row: Mapping[str, Any], transforms: Iterable[str], commands: Iterable[str]
) -> bool:
    """Whether the registered view ``row`` is landed, declared materialized or not, and read from
    its stored table alone."""
    from provisa.entities.served import stored_view_of
    from provisa.mv.view_read import lands_stored_read
    from provisa.reference_library.domain_tables import owned_kind

    return (
        lands_stored_read(defined_sql(row), set(transforms), set(commands))
        # REQ-2282: a domain's library documents and sections are read from their stored
        # tables alone, as tables the domain owns (mv.view_read: owned views).
        or owned_kind(dict(row)) is not None
        # REQ-2281: an entity view's rows are its build's, in its stored table alone.
        or stored_view_of(row) is not None
    )


def defined_sql(row: Mapping[str, Any]) -> str:
    """The registered view ``row``'s SQL as defined, in the model's terms."""
    return row["view_sql"].rstrip().rstrip(";")


async def stored_rules(conn: "Connection") -> Stored:
    """The views in service as stored now: what :func:`copy_source_rules` tells what a registration
    changed from."""
    out = Stored()
    views = await conn.execute_core(
        select(registered_tables).where(
            registered_tables.c.source_id == DERIVED_SOURCE_ID,
            registered_tables.c.view_sql.is_not(None),
            registered_tables.c.materialize.is_(True),
            registered_tables.c.retired.is_(False),
        )
    )
    if held := [dict(r._mapping) for r in views.fetchall()]:
        applied = await _applied(conn)
        out.ruled_alone = {row["id"] for row in held if not stored_alone(row, *applied)}
        out.defined = {row["id"]: Defined.of(row) for row in held}
        out.golden = {row["id"] for row in held if row["golden_record"] is not None}
        out.homed = {row["id"] for row in held if row["region"] is not None}
    rows = await conn.execute_core(
        select(
            table_columns.c.table_id,
            table_columns.c.column_name,
            table_columns.c.masks,
            table_columns.c.visible_to,
            table_columns.c.rules_from,
            table_columns.c.data_type,
        )
        .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
        .where(
            registered_tables.c.source_id == DERIVED_SOURCE_ID,
            registered_tables.c.view_sql.is_not(None),
            registered_tables.c.retired.is_(False),
            table_columns.c.retired.is_(False),
        )
    )
    for r in rows.fetchall():
        held = Held(r.masks, r.visible_to, r.rules_from, r.data_type)
        out.columns.setdefault(r.table_id, {})[r.column_name] = held
    return out


def copied_from(record: Mapping[str, Any] | None, rules: str) -> list[str]:
    """The source columns whose ``rules`` ("masks", or "readers") a view's column started with, by
    its ``record``, each as schema.table.column."""
    return [] if record is None else [".".join(address[1:]) for address in record[rules]]


async def judged_by_their_own(conn: "Connection") -> set[int]:
    """The materialized views judged by their own rules alone: those made since a view was given
    its own, but one a column of which waits to be given some."""
    stored = await stored_rules(conn)
    return {table_id for table_id in stored.ruled_alone if stored.judged_alone(table_id)}


async def copy_source_rules(
    conn: "Connection",
    before: Stored,
    *,
    only: int | set[int] | None = None,
    declared: Iterable["Table"] | None = None,
) -> None:
    """Give each column of a materialized view a registration makes, and each it adds to one that
    has its own rules, its sources' masks and role restrictions; and each column such a one had,
    where its definition changed, those of the sources it gains. ``before``: :func:`stored_rules`
    as the registration began. ``only``: the table or tables registered. ``declared``: those of a
    configuration loaded, which makes each view it declares that has no rules of its own yet, and
    of one that has them changes what its file states otherwise than it did before. A view a
    configuration homes in a region keeps the readers it names: what is read of that region's
    copy is its author's to say (REQ-1921). One saved in the admin does not, as it starts in the
    region its author is connected to, chosen or not."""
    from provisa.core.repositories import table as table_repo
    from provisa.entities.reading import one_reading

    now = await stored_rules(conn)
    if declared is not None:
        saved = await _registered(conn, declared) & now.columns.keys()
    elif only is not None:
        saved = ({only} if isinstance(only, int) else only) & now.columns.keys()
    else:
        raise ValueError("copy_source_rules is given a table registered, or those declared")
    due: dict[int, dict[str, _Due]] = {}
    for table_id in saved:
        columns, was = now.columns[table_id], before.columns.get(table_id, {})
        if table_id not in now.ruled_alone:
            if now.recorded(table_id):  # it starts anew, should it be materialized again
                await table_repo.update_column_values(
                    conn, table_id, list(columns), {"rules_from": None}
                )
            continue
        own = table_id in before.ruled_alone and before.recorded(table_id)
        if table_id in before.ruled_alone and not own and declared is None:
            continue  # made before a view had rules of its own: an ordinary save changes nothing
        redefined = own and (
            table_id in now.golden or not now.defined[table_id].same_as(before.defined[table_id])
        )
        for name, held in columns.items():
            stated = {"masks": _bare(held.masks), "readers": held.readers}
            record = was[name].record if own and name in was else None
            if record is None:
                named = declared is not None and table_id in now.homed
                due.setdefault(table_id, {})[name] = _Due(stated, None, readers_named=named)
                continue
            if redefined:
                newly = declared is not None and stated["masks"] != record["stated"]["masks"]
                due.setdefault(table_id, {})[name] = _Due(stated, before.defined[table_id], newly)
            if declared is not None:
                # What the file states as its registration did stays as its owner made it since.
                kept: dict[str, Any] = {"rules_from": {**record, "stated": stated}}
                if stated["masks"] == record["stated"]["masks"]:
                    kept["masks"] = await _fitted(conn, was[name], held.data_type)
                if stated["readers"] == record["stated"]["readers"]:
                    kept["visible_to"] = was[name].readers
                loaded = {
                    "masks": held.masks, "visible_to": held.readers, "rules_from": held.record
                }  # fmt: skip
                if changed := {k: v for k, v in kept.items() if v != loaded[k]}:
                    await table_repo.update_column_values(conn, table_id, name, changed)
    if not due:
        return
    own_rules = {t for t in now.ruled_alone if t in due or now.judged_alone(t)}
    copier = await _Copier.of(conn, due, own_rules)
    if declared is not None and copier.may_read_an_entity():
        # REQ-2281: a file declares its entities with the views over them, and their hub and
        # values tables hold what such a view reads. They are registered here as the build that
        # follows the load registers them, so the rules are traced through them. A file with no
        # view over them leaves that to the build: a load adds nothing its file does not state.
        from provisa.entities.views import sync as sync_entity_views

        await sync_entity_views(conn)
        due = _still_due(due, now, await stored_rules(conn))
        copier = await _Copier.of(conn, due, own_rules)
    with one_reading(conn):  # every column of an entity's asks what feeds it
        for table_id in due:
            await copier.settle(table_id)


def _still_due(
    due: Mapping[int, dict[str, "_Due"]], was: Stored, now: Stored
) -> dict[int, dict[str, "_Due"]]:
    """``due`` once the entity views, and the adopted golden records that follow them (REQ-2281),
    are brought to the model: less a column its entity lost, and one given its rules there; with
    one its entity gained that was given none, its view having none of its own yet. The views in
    service were ``was``, and are ``now``."""

    def given(table_id: int, name: str) -> bool:
        return (
            was.columns[table_id][name].record is None
            and now.columns[table_id][name].record is not None
        )

    out: dict[int, dict[str, _Due]] = {}
    for table_id, columns in due.items():
        held = now.columns[table_id]
        out[table_id] = {n: d for n, d in columns.items() if n in held and not given(table_id, n)}
        for name in held.keys() - was.columns[table_id].keys():
            if held[name].record is None:
                stated = {"masks": _bare(held[name].masks), "readers": held[name].readers}
                out[table_id][name] = _Due(stated, None)
    return out


async def _fitted(conn: "Connection", held: Held, data_type: str | None) -> list[dict]:
    """The mask list of ``held`` for its column registered with ``data_type``: a mask that does not
    fit that type masks completely, as one that did not would fail the model's build."""
    from provisa.core.repositories import role
    from provisa.security.copied_masks import SourceMasks, copied_masks
    from provisa.security.inheritance import role_chains

    if held.data_type == data_type or held.data_type is None or data_type is None:
        return held.masks
    chains = role_chains(await role.list_all(conn))
    own = SourceMasks(tuple(_bare(held.masks)), held.data_type)
    fitted = copied_masks(
        [own], data_type, carried=True, chain_of=lambda reader: chains.get(reader, [reader])
    )
    return _bare(fitted)


async def _registered(conn: "Connection", declared: Iterable["Table"]) -> set[int]:
    """The ids of the tables a configuration declares."""
    stated = {(t.source_id, t.schema_name, t.table_name) for t in declared}
    t = registered_tables.c
    found = await conn.execute_core(select(t.id, t.source_id, t.schema_name, t.table_name))
    return {r.id for r in found.fetchall() if (r.source_id, r.schema_name, r.table_name) in stated}


def _bare(masks: Iterable[Any]) -> list[dict]:
    """A mask list as a save stores it, without why each entry is what it is."""
    from provisa.security.sensitive import mask_entry_dict

    whole = (mask_entry_dict(MaskEntry.model_validate(entry)) for entry in masks)
    return [{k: v for k, v in entry.items() if k != "why"} for entry in whole]


def _masks_a_key(rule: "MaskingRule", data_type: str) -> bool:
    """Whether a primary key of ``data_type`` copied into a view may be read through ``rule``: one
    that fits its type and gives a value. One read as NULL names no row (REQ-1922), so the
    reader is hidden the column instead, though a NULL mask may be saved on it (REQ-742)."""
    from provisa.security.masking import MaskingValidationError, reads_null, validate_masking_rule

    try:
        validate_masking_rule(rule, "", data_type)
    except MaskingValidationError:
        return False
    return not reads_null(rule, data_type)


async def _applied(conn: "Connection") -> tuple[dict[str, dict], dict[str, dict]]:
    """The org's column transforms by name, and its code commands by the name a statement calls
    each by."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.codesource.commands import CODE_COMMAND
    from provisa.core.command_bindings import binding_name

    transforms: dict[str, dict] = {}
    commands: dict[str, dict] = {}
    found = await conn.execute_core(
        select(tracked_functions).where(
            tracked_functions.c.impl_kind.in_([COLUMN_TRANSFORM, CODE_COMMAND])
        )
    )
    for r in found.fetchall():
        row = dict(r._mapping)
        if row["impl_kind"] == COLUMN_TRANSFORM:
            transforms[row["name"]] = row
        elif (name := binding_name(row, "sql")) is not None:
            commands[name] = row
    return transforms, commands


def _names(rows: Iterable[dict]) -> dict[str, int]:
    """Each name a definition may call a registered table by that is one table's alone, to the
    table. A domain's name for a table comes before a schema's (REQ-1366)."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
    from provisa.compiler.table_spellings import row_spellings

    every: dict[str, set[int]] = {}
    of_domain: dict[str, set[int]] = {}
    for row in rows:
        domain = domain_to_sql_name(row["domain_id"])
        spelled = row_spellings(row, None)
        if row["alias"]:
            spelled.append((domain, apply_sql_name(row["alias"])))
        for parts in spelled:
            every.setdefault(".".join(parts), set()).add(row["id"])
            if len(parts) == 2 and parts[0] == domain:
                of_domain.setdefault(".".join(parts), set()).add(row["id"])
    chosen = {name: of_domain.get(name, ids) for name, ids in every.items()}
    return {name: next(iter(ids)) for name, ids in chosen.items() if len(ids) == 1}


async def _roles(conn: "Connection") -> tuple[dict[str, dict], dict[str, list[str]]]:
    """The roles as the model's build expands them (api.app): each with its own domain access kept
    beside that of the domain tree and of the roles it descends from; and each one's chain."""
    from provisa.core.repositories import role
    from provisa.security import domain_tree
    from provisa.security.inheritance import flatten_role_dicts, role_chains, with_own_domains

    found = await conn.execute_core(select(domains.c.id, domains.c.parent_domain_id))
    parents = domain_tree.parent_map(dict(r._mapping) for r in found.fetchall())
    stored = await role.list_all(conn)
    roles = domain_tree.flatten_role_domains(with_own_domains(stored), parents)
    return {r["id"]: r for r in flatten_role_dicts(roles)}, role_chains(stored)


async def _classes(conn: "Connection", texts: Iterable[str]) -> dict[str, str]:
    """The body of each ontology Class (REQ-2163), by the name it is read by, where one of
    ``texts`` may name one."""
    from provisa.api._ontology_classes import read_class_tables
    from provisa.compiler.ontology_classes import class_view_key, whole_body
    from provisa.core.repositories import table as table_repo
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    if not any(ONTOLOGY_DOMAIN_ID in text.lower() for text in texts):
        return {}
    classes, _refused = await read_class_tables(conn, await table_repo.list_all(conn))
    return {class_view_key(row).lower(): whole_body(row) for row in classes}


class _Due(NamedTuple):
    """A column to give rules to."""

    #: What its registration states of it.
    stated: dict[str, Any]
    #: What its view was defined by, for one that has its rules, which is given those of the
    #: sources it gains alone; None for one that starts.
    earlier: Defined | None
    #: Whether a configuration states masks for it that it did not before.
    newly: bool = False
    #: Whether its readers are those a configuration names for a view of a region: its sources'
    #: role restrictions are then not taken from them.
    readers_named: bool = False


@dataclass
class _Copier:
    """The model as registered, and the columns due (:func:`copy_source_rules`)."""

    conn: "Connection"
    #: The columns due of each view.
    due: Mapping[int, Mapping[str, _Due]]
    rows: dict[int, dict]
    columns: dict[int, dict[str, dict]]
    table_map: dict[str, int]
    transforms: dict[str, dict]
    commands: dict[str, dict]
    ruled: Mapping[Any, tuple]
    #: The roles offered synthetic data alone of a table (REQ-2180), by its id.
    synthetic: Mapping[int, list[str]]
    #: The roles as the model's build expands them, and each one's chain.
    roles: dict[str, dict]
    chains: dict[str, list[str]]
    #: The definitions read through, by the name each is read by: a Class's, and that of a view
    #: with no rules of its own.
    views: dict[str, str]
    #: The views with rules of their own, those due among them.
    own: set[int]
    settled: set[int] = field(default_factory=set)
    #: What :meth:`_not_registered` found, by its view.
    unregistered: dict[int, set[str]] = field(default_factory=dict)

    @classmethod
    async def of(
        cls, conn: "Connection", due: Mapping[int, Mapping[str, _Due]], own: set[int]
    ) -> "_Copier":
        """``own``: the views with rules of their own, those due among them."""
        from provisa.compiler.view_expand import view_key
        from provisa.core.repositories import column_rule
        from provisa.core.repositories.data_product_offer import synthetic_readers
        from provisa.entities.served import is_entity_view
        from provisa.reference_library.domain_tables import owned_kind
        from provisa.security.column_rules import with_computed_rules

        found = await conn.execute_core(
            select(registered_tables).where(registered_tables.c.retired.is_(False))
        )
        rows = {r.id: dict(r._mapping) for r in found.fetchall()}
        columns: dict[int, dict[str, dict]] = {table_id: {} for table_id in rows}
        held = await conn.execute_core(
            select(table_columns)
            .where(table_columns.c.table_id.in_(list(rows)))
            .order_by(table_columns.c.id)
        )
        for c in held.fetchall():
            columns[c.table_id][c.column_name] = dict(c._mapping)
        views = {
            view_key(row["schema_name"], row["table_name"]): defined_sql(row)
            for table_id, row in rows.items()
            if row["source_id"] == DERIVED_SOURCE_ID
            and row["view_sql"] is not None
            and table_id not in own
            and not (is_entity_view(row) or owned_kind(row) is not None)
        }
        texts = [*views.values(), *(defined_sql(rows[t]) for t in due)]
        return cls(
            conn,
            due,
            rows,
            columns,
            _names(rows.values()),
            *await _applied(conn),
            with_computed_rules(await column_rule.ruled_columns(conn), rows.values()),
            await synthetic_readers(conn),
            *await _roles(conn),
            views | await _classes(conn, texts),
            own,
        )

    async def read_as(self, table_id: int, table: "Table") -> None:
        """Take table ``table_id`` as ``table`` states it, a form not saved yet: one not registered
        is among those that are, under that id."""
        row = {"id": table_id, "copied_tags": None} | self.rows.get(table_id, {})
        stated = table.model_dump(
            include={
                "source_id",
                "domain_id",
                "schema_name",
                "table_name",
                "alias",
                "view_sql",
                "computed_columns",
                "golden_record",
                "business_key",
                "valid_time",
                "recorded_time",
            }
        )
        self.rows[table_id] = row | stated
        self.columns[table_id] = {c.name: {"alias": c.alias} for c in table.columns}
        if table.view_sql is not None:
            self.views |= await _classes(self.conn, [defined_sql(self.rows[table_id])])

    def chain_of(self, role_id: str) -> list[str]:
        """A role with its ancestors; a list may name a role since deleted, which has none."""
        return self.chains.get(role_id, [role_id])

    def may_read_an_entity(self) -> bool:
        """Whether a view due adopts an entity's golden records, or reads an entity view or what is
        not registered, as an entity view the build has yet to register is not (REQ-2281)."""
        from provisa.entities.served import is_entity_view
        from provisa.mv.transform_view_rules import COMPUTED, UNPLACED, UNREGISTERED

        for table_id in self.due:
            if self.rows[table_id]["golden_record"] is not None:
                return True
            lineage, _given = self._lineage(table_id, defined_sql(self.rows[table_id]))
            read = frozenset().union(*lineage.values())
            if UNREGISTERED in read:
                return True
            if any(is_entity_view(self.rows[t]) for t, _ in read - {COMPUTED, UNPLACED}):
                return True
        return False

    async def settle(self, table_id: int) -> None:
        """Store what the columns due of view ``table_id`` start with, or are given of the sources
        they gain, once, after those of the views it reads. A column that waits
        (:meth:`_waiting`) is given nothing, and holds no record that it was."""
        from provisa.core.repositories import table as table_repo
        from provisa.security.copied_masks import hidden_roles_removed

        if table_id in self.settled or table_id not in self.due:
            return
        self.settled.add(table_id)
        origins = await self._origins(table_id)
        waiting = await self._waiting(table_id, origins)
        for name, due in self.due[table_id].items():
            column = self.columns[table_id][name]
            if name in waiting:
                if column["rules_from"] is not None:
                    column["rules_from"] = None
                    await table_repo.update_column_values(
                        self.conn, table_id, name, {"rules_from": None}
                    )
                continue
            sources, carried = origins[name]
            had: dict[str, Any] = {"masks": [], "readers": [], "sources": [], "stated": due.stated}
            if due.earlier is not None:
                had = column["rules_from"]
                sources = await self._gained(table_id, name, sources, due.earlier)
                if not sources:
                    continue
            for source in sorted({source for source, _name in sources}):
                await self.settle(source)
            given = {s: m for s in sorted(sources) if (m := self._masks(s)) is not None}
            masks, hidden = self._given(column, list(given.values()), carried, due)
            restricted = {} if due.readers_named else {s: self._hidden(s) for s in sources}
            readers = hidden_roles_removed(
                column["visible_to"], hidden.union(*restricted.values()), self.chains
            )
            masking = [s for s in given if given[s].masks]
            hiding = [s for s in sorted(sources) if restricted.get(s) or (hidden and s in masking)]
            masked, narrowed = masks != _bare(column["masks"]), readers != column["visible_to"]
            values = {
                "masks": await self._stamped(table_id, column, masks),
                "visible_to": readers,
                "rules_from": {
                    **had,
                    "masks": had["masks"] + [self._address(s) for s in masking if masked],
                    "readers": had["readers"] + [self._address(s) for s in hiding if narrowed],
                    "sources": had["sources"] + [self._address(s) for s in sorted(sources)],
                },
            }
            column.update(values)
            await table_repo.update_column_values(self.conn, table_id, name, values)

    async def _waiting(self, table_id: int, origins: Mapping[str, _Origin]) -> set[str]:
        """The columns due of view ``table_id``, whose ``origins`` are as traced now, that wait:
        those of them that start, or are given another definition, and read a table or a column not
        registered, or a column that waits itself. Whose rules they are due is not known until it
        is. All that start wait in a golden record whose entity is not in service (REQ-2281)."""
        due = self.due[table_id]
        starting = {name for name, d in due.items() if d.earlier is None}
        now = Defined.of(self.rows[table_id])
        earlier = next((d.earlier for d in due.values() if d.earlier is not None), None)
        anew = set() if earlier is None else now.given_anew(earlier, due.keys() - starting)
        out = starting if await self._entity_out(table_id) else set()
        out |= (starting | anew) & self._not_registered(table_id)
        for name in (starting | anew) - out:
            for source in sorted(origins[name][0]):
                if await self._waits(source):
                    out.add(name)
                    break
        return out

    async def _waits(self, column: _Column) -> bool:
        """Whether ``column`` is one of a view with rules of its own that waits for them, one of a
        view read through that reads what is not registered, or is computed from one."""
        from provisa.compiler.view_expand import view_key

        table_id, name = column
        row = self.rows[table_id]
        held = self.columns[table_id].get(name)
        if held is None:
            return any([await self._waits(i) for i in self._inputs(column) or ()])
        if table_id in self.own:
            await self.settle(table_id)
            return held["rules_from"] is None
        read_through = view_key(row["schema_name"], row["table_name"]) in self.views
        return read_through and name in self._not_registered(table_id)

    def _not_registered(self, table_id: int) -> set[str]:
        """The columns of view ``table_id`` that read a table or a column not registered."""
        from provisa.mv.transform_view_rules import UNREGISTERED

        if table_id not in self.unregistered:
            lineage, given = self._lineage(table_id, defined_sql(self.rows[table_id]))
            times = self._version_times(table_id, given)
            self.unregistered[table_id] = {
                name for name in lineage if UNREGISTERED in lineage[times.get(name, name)]
            }
        return self.unregistered[table_id]

    def _address(self, column: _Column) -> list[str]:
        """What ``column`` is named by in every environment of the org."""
        row = self.rows[column[0]]
        return [row["source_id"], row["schema_name"], row["table_name"], column[1]]

    async def _gained(
        self, table_id: int, name: str, sources: frozenset[_Column], earlier: Defined
    ) -> frozenset[_Column]:
        """Those of ``sources``, what feeds column ``name`` of view ``table_id`` now, that it was
        never given the rules of."""
        given = self.columns[table_id][name]["rules_from"]["sources"]
        gained = frozenset(s for s in sources if self._address(s) not in given)
        return await self._gained_of_entity(table_id, name, gained, earlier)

    async def _gained_of_entity(
        self, table_id: int, name: str, gained: frozenset[_Column], earlier: Defined
    ) -> frozenset[_Column]:
        """Those of ``gained`` that column ``name`` of view ``table_id`` gains, where it adopts an
        entity's golden record by a definition that is no longer the record's."""
        from provisa.entities.served import golden_table

        if not gained or self.rows[table_id]["golden_record"] is None:
            return gained
        if await self._golden_origins(table_id) is not None:
            return gained
        # A golden record its owner has edited: its SQL traces every value of its entity to the one
        # column that holds them all, as it did before the edit, so that alone is no gain. What
        # feeds the record's column of this name is told by the entity.
        entity = self.rows[table_id]["golden_record"]["entity"]
        traced, _carried = (await self._traced(table_id, earlier.sql))[name]
        fed, _carried = await self._of_view(golden_table(entity), name)
        return gained - (traced - fed)

    def _given(
        self, column: dict, given: list["SourceMasks"], carried: bool, due: _Due
    ) -> tuple[list[dict], frozenset[str]]:
        """The mask list ``column`` has once ``given`` its sources' masks. One that starts, or whose
        file newly states masks: those its registration states stand over its sources'. One that
        gains sources: its own and theirs, completely masked where two differ. And the roles it is
        hidden from instead: those a key that cannot be masked as NULL would be completely masked
        for."""
        from provisa.security.copied_masks import SourceMasks, copied_masks, stated_over
        from provisa.security.masking import resolve, rule_of

        data_type, own = column["data_type"], _bare(column["masks"])
        stated = SourceMasks(tuple(own), data_type)
        of_sources = copied_masks(given, data_type, carried=carried, chain_of=self.chain_of)
        if due.earlier is None or due.newly:
            started = stated_over(stated, of_sources, chain_of=self.chain_of)
        else:
            both = [stated, SourceMasks(tuple(of_sources), data_type)]
            started = copied_masks(both, data_type, carried=True, chain_of=self.chain_of)
        alone = copied_masks([stated], data_type, carried=True, chain_of=self.chain_of)
        started = own if started == alone else _bare(started)
        rules = [rule_of(e["mask"]) for e in started if e["mask"] is not None]
        if column["is_primary_key"] and not all(_masks_a_key(r, data_type) for r in rules):
            masked = {r for r, chain in self.chains.items() if resolve(started, chain, data_type)}
            return [], frozenset(masked)
        return started, frozenset()

    async def _stamped(self, table_id: int, column: dict, masks: list[dict]) -> list[dict]:
        """``masks`` as a save stores them, each entry with its why (REQ-2094): the registration's
        own where it stated the entry, else stamped as this change's."""
        from provisa.judgments.evidence import evidence
        from provisa.judgments.why import stamp_for

        name = column["column_name"]
        row = self.rows[table_id]
        address = {k: row[k] for k in ("source_id", "schema_name", "table_name")}
        out: list[dict] = []
        for i, entry in enumerate(masks):
            known = next((m for m in column["masks"] if _bare([m]) == [entry]), None)
            out.append(
                known
                or {
                    **entry,
                    "why": await stamp_for(
                        self.conn,
                        None,
                        None,
                        changed=True,
                        where=f"{row['table_name']}.{name} mask entry {i + 1}",
                        evidence=lambda: evidence(self.conn, None, address, name),
                    ),
                }
            )
        return out

    # --- a source column's own rules ---

    def _inputs(self, column: _Column) -> frozenset[_Column] | None:
        """The stored columns the computed column ``column`` is computed from (REQ-2378); None for
        a stored one."""
        from provisa.compiler.computed_expand import expanded

        table_id, name = column
        row = self.rows[table_id]
        of_table = expanded(
            row["table_name"], row["computed_columns"], list(self.columns[table_id])
        )
        for computed, expression in of_table:
            if computed == name:
                return frozenset((table_id, c.name) for c in expression.find_all(exp.Column))
        return None

    def _masks(self, column: _Column) -> "SourceMasks | None":
        """The masks ``column`` is read through, a complete one by a role offered synthetic data
        alone of its table; None for one its table does not register."""
        from provisa.security.column_rules import floor_entries
        from provisa.security.copied_masks import SourceMasks, copied_masks
        from provisa.security.masking import synthetic_masks

        table_id, name = column
        rules = self.ruled.get(("column", table_id, name), ())
        held = self.columns[table_id].get(name)
        if held is not None:
            masks, data_type = _bare(held["masks"]), held["data_type"]
            if offered := self.synthetic.get(table_id):
                masks = synthetic_masks(masks, offered, data_type, None)
            return SourceMasks((*masks, *floor_entries(rules)), data_type)
        inputs = self._inputs(column)
        if inputs is None:
            return None
        of = [m for i in sorted(inputs) if (m := self._masks(i)) is not None]
        # Every mask on it is a complete one, whatever its type: written as text's.
        masks = copied_masks(of, "varchar", carried=False, chain_of=self.chain_of)
        return SourceMasks((*masks, *floor_entries(rules)), "varchar")

    def _hidden(self, column: _Column) -> frozenset[str]:
        """The roles ``column`` is hidden from: served another column of its table, or reaching
        its domain, and not served this one; or named, itself or an ancestor, by a hide rule. One
        its table's domain alone keeps from it is none of them."""
        from provisa.security.column_rules import HIDE
        from provisa.security.inheritance import holds_entry
        from provisa.security.rights import reaches_domain, reads_data, served_roles

        table_id, name = column

        def readers(held: Iterable[dict]) -> set[str]:
            entries = {e for c in held for e in c["visible_to"]}
            return {
                r for r, chain in self.chains.items() if any(holds_entry(e, chain) for e in entries)
            }

        ruled = {
            r.role_id for r in self.ruled.get(("column", table_id, name), ()) if r.action == HIDE
        }
        hidden = {r for r, chain in self.chains.items() if ruled & set(chain)}
        held = self.columns[table_id].get(name)
        if held is not None:
            hidden |= readers(self.columns[table_id].values()) - readers([held])
            domain = self.rows[table_id]["domain_id"]
            reaching = {
                r
                for r, role in self.roles.items()
                if reads_data(role["capabilities"])
                and reaches_domain(role["domain_access"], domain)
            }
            hidden |= reaching - served_roles(self.roles, self.chains, domain, held)
        else:
            hidden |= frozenset().union(*(self._hidden(i) for i in self._inputs(column) or ()))
        return frozenset(hidden)

    # --- where a view's column comes from ---

    async def _origins(self, table_id: int) -> dict[str, _Origin]:
        """Each column of view ``table_id`` with where it comes from."""
        golden = await self._golden_origins(table_id)
        if golden is not None:
            return golden
        return await self._traced(table_id, defined_sql(self.rows[table_id]))

    async def _traced(self, table_id: int, definition: str) -> dict[str, _Origin]:
        """Each column of view ``table_id`` with where the SQL ``definition`` gives it from."""
        from provisa.mv.transform_view_rules import COMPUTED, UNPLACED, UNREGISTERED

        lineages, given = self._lineage(table_id, definition)
        out: dict[str, _Origin] = {}
        for name, lineage in lineages.items():
            sources = lineage - {COMPUTED, UNPLACED, UNREGISTERED}
            carried = sources == lineage
            for source in sources:
                more, unchanged = await self._of_entity(source)
                sources, carried = sources | more, carried and unchanged
            out[name] = (sources, carried)
        times = self._version_times(table_id, given)
        return out | {name: out[of] for name, of in times.items()}

    def _lineage(
        self, table_id: int, definition: str
    ) -> tuple[dict[str, frozenset[_Column]], set[str]]:
        """What each column of view ``table_id`` derives from as the SQL ``definition`` gives it,
        marked (``transform_view_rules.output_lineage``), and the names that SQL gives. Where a star
        of it gives none by a column's name, the column is one the star's table has not registered."""
        from provisa.compiler.view_expand import parsed_view
        from provisa.mv.transform_view_rules import (
            UNREGISTERED,
            _by_column,
            _held_as,
            output_lineage,
        )

        relation = output_lineage(
            definition,
            self.table_map,
            self._published,
            self._read_as,
            self.views,
            self.transforms,
            self.commands,
            marked=True,
        )
        names = {o.name for o in relation.outputs}
        lineages = _by_column(list(self.columns[table_id]), relation)
        starred = parsed_view(definition).find(exp.Star) is not None
        for column, name in _held_as(lineages, names).items() if starred else ():
            if relation.find(name)[0] is None and relation.find(column)[0] is None:
                lineages[column] |= {UNREGISTERED}
        return lineages, names

    def _version_times(self, table_id: int, given: set[str]) -> dict[str, str]:
        """The times bitemporal view ``table_id`` answers beside the names its definition gives
        (REQ-2064), registered with it, each with the view's own valid or recorded time that it is
        read from."""
        from provisa.mv.bitemporal import READ_COLUMNS, RECORDED_AT

        row = self.rows[table_id]
        if not row["business_key"]:
            return {}
        return {
            name: row["recorded_time" if name == RECORDED_AT else "valid_time"]
            for name in READ_COLUMNS
            if name in self.columns[table_id] and name not in given
        }

    def _published(self, table_id: int) -> dict[str, str]:
        """Each name a star over table ``table_id`` gives a column, to that column."""
        from provisa.compiler.naming import apply_sql_name

        named = {
            c["alias"] or apply_sql_name(name): name for name, c in self.columns[table_id].items()
        }
        computed = self.rows[table_id]["computed_columns"]
        return named | {apply_sql_name(c["name"]): c["name"] for c in computed}

    def _read_as(self, table_id: int, column: exp.Expr) -> str:
        """The column of table ``table_id`` the reference ``column`` reads."""
        published, name = self._published(table_id), column.name
        if name in published:
            return published[name]
        if name in published.values():
            return name
        folded = {said.lower(): c for said, c in published.items()}
        return folded.get(name.lower(), name)

    # --- entities ---

    async def _entity_out(self, table_id: int) -> bool:
        """Whether view ``table_id`` adopts the golden record of an entity not in service, which
        has no table that holds its values."""
        from provisa.entities.store import list_entities

        record = self.rows[table_id]["golden_record"]
        if record is None:
            return False
        return record["entity"] not in {e["name"] for e in await list_entities(self.conn)}

    async def _golden_origins(self, table_id: int) -> dict[str, _Origin] | None:
        """The origins of an adopted golden record's columns (REQ-2281), each a value of its
        entity: its definition folds the values table, which holds every value of it in one
        column. The definition is the record of the columns it has, as it was adopted, or the whole
        record with those its entity lost kept empty, as it follows its entity. None for any other view, for one whose definition is no longer the record's, and
        for one whose entity is not in service."""
        from provisa.compiler.view_expand import parsed_view
        from provisa.entities import golden
        from provisa.entities.adopted import with_kept
        from provisa.entities.groundings import entity_sources
        from provisa.entities.served import HUB, VALUES, golden_table, view_of

        row = self.rows[table_id]
        if row["golden_record"] is None or await self._entity_out(table_id):
            return None
        entity = row["golden_record"]["entity"]
        names = self.columns[table_id]
        offered = golden.record_columns(entity, await entity_sources(self.conn, entity))
        kept = [name for name in names if name not in golden.column_names(offered)]
        written = (
            golden.record_sql(entity, [c for c in offered if c.name in names]),
            with_kept(golden.record_sql(entity, offered), kept),
        )
        if parsed_view(defined_sql(row)) not in [parsed_view(sql) for sql in written]:
            return None
        read = {
            view.kind: t
            for t, r in self.rows.items()
            if (view := view_of(r)) is not None and view.key == entity
        }
        out: dict[str, _Origin] = {}
        for name in names:
            sources, carried = await self._of_view(golden_table(entity), name)
            # The column of the hub or values view it is read from, with what a steward set on it.
            on_hub = name in ("hub_key", "display_name")
            own = (read[HUB], name) if on_hub else (read[VALUES], "value")
            out[name] = (sources | {own}, carried)
        return out

    async def _of_entity(self, column: _Column) -> _Origin:
        """What ``column`` holds of the sources of an entity, where its table is an entity view;
        nothing, unchanged, where it is any other's."""
        from provisa.entities.served import view_of

        view = view_of(self.rows[column[0]])
        return (frozenset(), True) if view is None else await self._of_view(view, column[1])

    async def _of_view(self, view: "ServedTable", name: str) -> _Origin:
        """The source columns column ``name`` of entity view ``view`` is filled from, and whether
        it holds one's value as it is."""
        from provisa.entities.golden import value_column
        from provisa.entities.groundings import entity_sources
        from provisa.entities.model import ATTRIBUTE_ROLE, KEY_ROLE
        from provisa.entities.served import EDGES, GOLDEN, HUB, LINKS
        from provisa.entities.text.scope import load_targets

        if view.kind != GOLDEN and name not in _HOLDING[view.kind]:
            return frozenset(), True
        if view.kind in (LINKS, EDGES):
            fed = [s for s in await entity_sources(self.conn) if s["domain_id"] == view.key]
            texts = {
                (t.table_id, t.column_name)
                for t in await load_targets(self.conn)
                if t.domain_id == view.key
            }
            keys = {(s["table_id"], k) for s in fed for k in s["key_columns"]}
            return _fed_by(fed) | keys | texts, False
        fed = await entity_sources(self.conn, view.key)
        if view.kind == GOLDEN:
            if name == "hub_key":
                return frozenset(), True
            if name == "sources":
                # A table's name, told by the columns of its own rows, never by a lookup's.
                return frozenset((s["table_id"], s["column_name"]) for s in fed), False
            of = [
                s
                for s in fed
                if s["role"] in ("identifier", ATTRIBUTE_ROLE, KEY_ROLE)
                and value_column(s["role"], s["key_space"]) == name
            ]
            if name not in ("display_name", "aliases"):
                return _fed_by(of), True
        elif view.kind != HUB:
            return _fed_by(fed) | await self._names_of(view.key, fed), False
        return await self._names_of(view.key, fed), name == "display_name"

    async def _names_of(self, entity: str, fed: list[dict]) -> frozenset[_Column]:
        """Every column ``entity``'s names are read from: those declared a name or an alias, its
        alias lists, the texts it may be found in, and any its builds read a name from before."""
        from provisa.entities.governance import entity_value_sources
        from provisa.entities.store import get_entity
        from provisa.entities.text.scope import load_targets

        read = {(t.table_id, t.column_name) for t in await load_targets(self.conn)}
        # None: declared before its entity is, or of a type no text has been found to name yet.
        if (held := await get_entity(self.conn, entity)) is not None:
            read = read.union(*entity_value_sources(held, fed, self.rows).values())
        others = _fed_by(s for s in fed if s["role"] not in _NAME_ROLES)
        return _fed_by(s for s in fed if s["role"] in _NAME_ROLES) | (read - others)


def _fed_by(sources: Iterable[Mapping[str, Any]]) -> frozenset[_Column]:
    """The columns ``sources`` (``groundings.entity_sources`` rows) read: each its own and, for an
    attribute read through a lookup, the lookup's."""
    out: set[_Column] = set()
    for s in sources:
        out.add((s["table_id"], s["column_name"]))
        if s["lookup"] is not None:
            out.add((s["lookup"]["table_id"], s["lookup"]["column_name"]))
    return frozenset(out)
