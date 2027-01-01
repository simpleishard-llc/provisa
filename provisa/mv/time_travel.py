# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6c3f0e-8b7a-4f4e-9d1a-2f5b7e1c9a43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Time travel as an argument of the relation that has versions (REQ-1163, amended 2026-10-25).

A statement says when it reads a bitemporal table or view where it names it, with the call form
SQL already has for a relation in ``FROM`` (docs/commands.md)::

    FROM "banking"."view_eod_totals"(as_recorded => '2026-10-02T17:00:00') AS e

``as_of`` is valid time and ``as_recorded`` recorded time (REQ-2109), validated as
:func:`provisa.mv.bitemporal.parse_as_of` / :func:`parse_as_recorded` validate them. An Iceberg
or Delta table travels through its snapshots (REQ-372): a snapshot is a commit time, so
``as_recorded`` selects it, and ``as_of`` is refused on it. Any other relation refuses both, by
name. A reference without arguments reads as the request's default (a pgwire session's ``SET
provisa.as_of``, a Flight ticket's options), else current state.

:func:`lift` runs on the statement as read, before governance or any view stage reads it, in
place (REQ-913): each such reference becomes the plain reference governance resolves, and its
time is kept by the reference's alias, which governance and every later rewrite keep
(:class:`Travel`). The readers of versions -- bitemporal tables
(``bitemporal_tables.read_versions``), tables updated in place (``bitemporal_capture.read_logs``),
bitemporal views (``view_read``) and snapshots (:func:`read_snapshots`) -- ask it, per reference,
when to read (:meth:`Travel.read_at`): a table a rule governance applies reads, now (REQ-1893).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.compiler.cte_utils import ColumnsOf

#: The arguments time travel takes, by the names GraphQL's fields take them.
ARGS = ("as_of", "as_recorded")

#: What each numbered column of an ontology table (``term_history.NUMBERED_COLUMNS``) numbers: only
#: ids of one numbering, at one instant, say anything of one another (REQ-1893, REQ-2401).
NUMBERING: dict[str, dict[str, str]] = {
    "_terms": {"id": "term"},
    "_term_refs": {"id": "ref", "term_id": "term", "table_id": "table", "column_key": "column"},
    "_term_edges": {"id": "edge", "from_term_id": "term", "to_term_id": "term"},
}


@dataclass(frozen=True)
class Travel:
    """When a statement reads each relation that keeps versions: ``by_alias`` (the canonical
    ``AsOf.key`` each reference with arguments said, by its alias, lower case), else ``default``
    (the request's; None: current state)."""

    default: str | None = None
    by_alias: Mapping[str, str] = field(default_factory=dict)

    def at(self, alias: str | None) -> str | None:
        """The time the reference ``alias`` is read at."""
        if alias is not None:
            said = self.by_alias.get(alias.lower())
            if said is not None:
                return said
        return self.default

    def read_at(self, table: "exp.Table") -> str | None:  # REQ-1893
        """The time ``table``, a reference in the governed statement, is read at: that of the name
        the statement reads it by. None, now, where a rule governance applies reads it: a rule is
        judged by the rights in force, whatever time the request or a reference of the same alias
        says."""
        from provisa.compiler.governed_relation import read_name, reads_now  # noqa: PLC0415

        return None if reads_now(table) else self.at(read_name(table))

    def travels(self) -> bool:
        """Whether any reference reads other than current state."""
        return self.default is not None or bool(self.by_alias)

    def single(self) -> str | None:
        """The one time the statement reads at, for its audit record's as_of and as_recorded:
        the request's when no reference says its own, else the one its references all say (and
        the request's, if it set one). None when it reads at several -- its text names each."""
        said = set(self.by_alias.values())
        if not said:
            return self.default
        if len(said) == 1 and self.default in (None, *said):
            return next(iter(said))
        return None


def plain(default: str | None) -> Travel:
    """A statement's travel when no reference carries arguments."""
    return Travel(default=default)


def _travel_call(node: Any) -> tuple[Any, dict[str, Any]] | None:
    """``(name, {argument: value})`` when ``node`` (a ``FROM`` relation) is a call carrying only
    named arguments, at least one of them a time-travel argument; else None (a plain reference, or
    a command's call)."""
    from sqlglot import exp  # noqa: PLC0415

    call = node.this
    if not isinstance(call, exp.Anonymous) or not call.expressions:
        return None
    if not all(isinstance(a, exp.Kwarg) for a in call.expressions):
        return None
    named = {a.this.name.lower(): a.expression for a in call.expressions}
    if not named.keys() & set(ARGS):
        return None
    # An unquoted name is held as text, a quoted one as an identifier.
    name = call.this if isinstance(call.this, exp.Identifier) else exp.to_identifier(call.this)
    return name, named


def _literal(name: str, relation: str, value: Any) -> str:
    from sqlglot import exp  # noqa: PLC0415

    if not isinstance(value, exp.Literal) or not value.is_string:
        raise ValueError(f"{relation}: {name} takes a quoted timestamp, not {value.sql()}")
    return value.this


def lift(
    tree: "exp.Expr",
    kind_of: Any,
    default: str | None = None,
    *,
    commands: frozenset[str] = frozenset(),
    reads_history: bool = False,
) -> Travel:  # REQ-1163, REQ-913, REQ-2401
    """The statement ``tree`` with each relation's time-travel arguments lifted off it, in place,
    and the :class:`Travel` they say. ``kind_of(table)`` (a sqlglot ``Table`` naming the relation)
    is ``"bitemporal"``, ``"snapshot"`` (Iceberg/Delta), ``"history"`` (an ontology table read
    from the model's commits, REQ-2401), ``"plain"`` (any other relation) or None (not a relation
    the model has). A call naming one of ``commands`` is the command's and is left alone.
    ``reads_history``: the surface reads an ontology table's history (:func:`read_history`); on
    any other, as_of on one is refused. A refusal is a ``ValueError`` naming the relation."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.join_groups import put_in_place  # noqa: PLC0415
    from provisa.mv.bitemporal import parse_as_of, parse_as_recorded, request_as_of  # noqa: PLC0415

    by_alias: dict[str, str] = {}
    for node in list(tree.find_all(exp.Table)):
        found = _travel_call(node)
        if found is None:
            continue
        name, named = found
        if name.name in commands:
            continue
        reference = exp.Table(
            this=name.copy(),
            db=node.args.get("db"),
            catalog=node.args.get("catalog"),
            alias=node.args.get("alias"),
        )
        relation = ".".join(p for p in (reference.db, reference.name) if p)
        kind = kind_of(reference)
        if kind is None:
            raise ValueError(f"{relation} is not a table or view")
        extra = sorted(set(named) - set(ARGS))
        if extra:
            raise ValueError(f"{relation} takes no argument {extra[0]}: only as_of and as_recorded")
        if kind == "plain":
            raise ValueError(
                f"{relation} keeps no versions: as_of and as_recorded apply to bitemporal "
                "tables and views, and as_recorded to Iceberg and Delta tables"
            )
        as_of = _literal("as_of", relation, named["as_of"]) if "as_of" in named else None
        as_recorded = (
            _literal("as_recorded", relation, named["as_recorded"])
            if "as_recorded" in named
            else None
        )
        if kind == "history":
            _history_arguments(relation, as_of, as_recorded, reads_history)
        if kind == "snapshot" and as_of is not None:
            raise ValueError(
                f"{relation} maps no valid time: it travels by its snapshots, with as_recorded"
            )
        for value, parse, arg in (
            (as_of, parse_as_of, "as_of"),
            (as_recorded, parse_as_recorded, "as_recorded"),
        ):
            if value is None:
                continue
            try:
                parse(value)
            except ValueError as exc:
                raise ValueError(f"{relation}: invalid {arg}: {exc}") from exc
        alias = (reference.alias or reference.name).lower()
        at = request_as_of(as_of, as_recorded)
        if by_alias.get(alias, at) != at:
            raise ValueError(
                f"{relation}: two references at two times share the alias {alias}; "
                "give each its own"
            )
        if not reference.alias:
            reference.set("alias", exp.TableAlias(this=exp.to_identifier(reference.name)))
        by_alias[alias] = at  # type: ignore[assignment]
        put_in_place(node, reference)
    if not by_alias:
        return plain(default)
    return Travel(default=default, by_alias=by_alias)


def _history_arguments(
    relation: str, as_of: str | None, as_recorded: str | None, reads_history: bool
) -> None:
    """REQ-2401: an ontology table's history is the model's commits, one instant each: it takes
    as_of, a point, on a surface that reads it; anything else is refused naming ``relation``."""
    if not reads_history:
        raise ValueError(
            f"{relation}: as_of on the ontology tables is read over GraphQL; this surface does "
            "not read the model's history"
        )
    if as_recorded is not None:
        raise ValueError(
            f"{relation} keeps its history as the model's commits: it takes as_of, not as_recorded"
        )
    if as_of is not None and "/" in as_of:
        raise ValueError(f"{relation}: as_of is one instant here, not a range")


def as_travel(travel: Travel | str | None) -> Travel:
    """``travel`` as a :class:`Travel`: one time (``AsOf.key``) or none reads every reference at
    it."""
    return travel if isinstance(travel, Travel) else plain(travel)


def relation_kind(table: Any, state: Any, gov: Any, ctx: Any) -> str | None:
    """How the relation ``table`` (a sqlglot ``Table``) travels in time: ``"bitemporal"`` (a
    bitemporal view, or a table mapping business key, valid time and recorded time, REQ-2109),
    ``"snapshot"`` (an Iceberg or Delta table, REQ-372), ``"history"`` (an ontology table read
    from the model's commits, REQ-2401), ``"plain"`` (any other relation the
    model has), or None (none it has)."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.core.source_type_descriptor import types_with  # noqa: PLC0415
    from provisa.mv.bitemporal_capture import captured_table_rows  # noqa: PLC0415
    from provisa.mv.bitemporal_tables import versioned_table_rows  # noqa: PLC0415

    from provisa.compiler.view_expand import view_of  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    bitemporal = getattr(state, "bitemporal_view_reads", None) or {}
    if view_of(table, bitemporal, view_names(bitemporal, gov.table_map)) is not None:
        return "bitemporal"
    tid = table_id_of(table, gov.table_map)
    if tid is None:
        views = getattr(state, "view_sql_map", None) or {}
        return (
            "plain" if view_of(table, views, view_names(views, gov.table_map)) is not None else None
        )
    rows = getattr(state, "tables", None) or []
    if tid in versioned_table_rows(rows) or tid in captured_table_rows(rows):
        return "bitemporal"
    from provisa.core.term_history import is_history_table  # noqa: PLC0415

    if any(row["id"] == tid and is_history_table(row) for row in rows):
        return "history"
    meta = next((m for m in ctx.tables.values() if m.table_id == tid), None)
    if meta is not None and meta.source_type in types_with("time_travel"):
        return "snapshot"
    return "plain"


def lift_statement(
    tree: "exp.Expr",
    state: Any,
    gov_of: Any,
    ctx: Any,
    default: str | None,
    *,
    reads_history: bool = False,
) -> Travel:  # REQ-1163, REQ-913
    """:func:`lift` of a statement a role sends, changed in place: its relations resolved in
    the governance context ``gov_of()`` gives (asked for only when a relation carries arguments)
    and ``ctx``, and the registered commands left to themselves. ``reads_history``: the surface
    reads an ontology table's history (:func:`read_history`, REQ-2401)."""
    commands = frozenset(
        {
            **(getattr(state, "tracked_functions", None) or {}),
            **(getattr(state, "tracked_webhooks", None) or {}),
        }
    )
    return lift(
        tree,
        lambda table: relation_kind(table, state, gov_of(), ctx),
        default,
        commands=commands,
        reads_history=reads_history,
    )


def read_snapshots(tree: "exp.Expr", ctx: Any, travel: Any) -> "exp.Expr":  # REQ-372, REQ-913
    """The statement ``tree`` (governed, catalog-physical) with each reference to an Iceberg or
    Delta table that is read at a recorded time read from the snapshot current then (REQ-372: a
    snapshot is a commit time), with the engine's ``FOR TIMESTAMP AS OF``, in place; the statement
    returned is ``tree``. Unchanged when nothing travels."""
    travel = as_travel(travel)
    if not travel.travels():
        return tree
    from provisa.core.source_type_descriptor import types_with  # noqa: PLC0415

    lake = {
        (m.catalog_name.lower(), m.schema_name.lower(), m.table_name.lower())
        for m in ctx.tables.values()
        if m.source_type in types_with("time_travel")
    }
    if not lake:
        return tree
    from sqlglot import exp  # noqa: PLC0415

    from provisa.mv.bitemporal import AsOf  # noqa: PLC0415

    for node in tree.find_all(exp.Table):
        if (node.catalog.lower(), node.db.lower(), node.name.lower()) not in lake:
            continue
        at = travel.read_at(node)
        if at is None:
            continue
        recorded = AsOf.from_key(at).recorded_node
        if recorded is None:
            continue  # a request's valid time alone: no snapshot is chosen by it
        node.set("version", exp.Version(this="TIMESTAMP", kind="AS OF", expression=recorded))
    return tree


async def read_history(tree: "exp.Expr", state: Any, ctx: Any, travel: Any) -> bool:
    """REQ-2401: the statement ``tree`` (governed, catalog-physical) with each reference to an
    ontology table read at an instant read from the model's commit history instead, in place: the
    rows :func:`provisa.core.term_history.ontology_at` restates, typed as the table's registered
    columns, under the reference's alias, so what governance put around it applies. True when a
    reference was replaced.

    A tree's ids join the rows of one instant only (``ontology_rows``), so the ontology tables of
    one statement are read at one instant: a reference that says none (a relationship's, under a
    root field that said one) is read at the one the others say, and two instants are refused. One
    a rule governance applies reads is read as it is now (REQ-1893): the ids it gives are the live
    glossary's, which no commit holds, so a rule, or the view it is on, comparing an id of a table read
    at an instant with anything but an id of that instant -- what it reads of the ontology, of an
    ordinary table, a constant, or a value it computes -- is refused (:func:`_refuse_ids_across_instants`)."""
    travel = as_travel(travel)
    if not travel.travels():
        return False
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415
    from provisa.core.term_history import is_history_table  # noqa: PLC0415

    rows = {row["id"]: row for row in getattr(state, "tables", None) or [] if is_history_table(row)}
    physical = {
        (
            meta.catalog_name.lower(),
            meta.schema_name.lower(),
            meta.table_name.lower(),
        ): meta.table_id
        for meta in ctx.tables.values()
        if meta.table_id in rows
    }
    found = [
        (node, tid)
        for node in tree.find_all(exp.Table)
        if (tid := physical.get((node.catalog.lower(), node.db.lower(), node.name.lower())))
        is not None
        and not reads_now(node)
    ]
    said = {at for node, _tid in found if (at := travel.read_at(node)) is not None}
    if not said:
        return False
    names = sorted({f"{rows[tid]['domain_id']}.{rows[tid]['table_name']}" for _n, tid in found})
    if len(said) > 1:
        raise ValueError(
            f"{', '.join(names)}: the ontology tables of one statement are read at one as_of"
        )
    from provisa.mv.bitemporal import AsOf  # noqa: PLC0415

    point = AsOf.from_key(said.pop())
    if point.recorded is not None or point.is_range or point.start is None:
        raise ValueError(
            f"{', '.join(names)} keep their history as the model's commits: as_of is one instant"
        )
    _refuse_ids_across_instants(
        tree, {id(node): rows[tid] for node, tid in found}, _registered_columns(state, ctx)
    )
    import asyncio  # noqa: PLC0415
    from datetime import UTC  # noqa: PLC0415

    from provisa.core.environments import PROD  # noqa: PLC0415
    from provisa.core.request_context import current_env, require_current_org  # noqa: PLC0415
    from provisa.core.term_history import ontology_at  # noqa: PLC0415

    # An as-of instant is a wall-clock reading with its offset dropped (bitemporal._instant), read
    # on the commits' clock, UTC.
    instant = point.start.replace(tzinfo=UTC)
    try:
        restated = await asyncio.to_thread(
            ontology_at, require_current_org(), current_env.get() or PROD, instant
        )
    except ValueError as exc:
        raise ValueError(f"{', '.join(names)}: {exc}") from exc
    from provisa.compiler.join_groups import put_in_place  # noqa: PLC0415

    for node, tid in found:
        alias = node.alias or node.name
        read = _restated_rows(rows[tid], restated[rows[tid]["table_name"]])
        put_in_place(
            node, exp.Subquery(this=read, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )
    return True


def _registered_columns(state: Any, ctx: Any) -> "ColumnsOf":
    """The columns the model registers for a table named catalog-physical, matched in any case."""
    from provisa.compiler.rls import AnyCaseNames, answering_names  # noqa: PLC0415

    stored = {
        row["id"]: answering_names([c["column_name"] for c in row["columns"]], {})
        for row in getattr(state, "tables", None) or []
    }
    named = {
        (m.catalog_name.lower(), m.schema_name.lower(), m.table_name.lower()): stored[m.table_id]
        for m in ctx.tables.values()
        if m.table_id in stored
    }

    def columns_of(table: "exp.Table") -> AnyCaseNames | None:
        return named.get((table.catalog.lower(), table.db.lower(), table.name.lower()))

    return columns_of


@dataclass(frozen=True)
class _Ids:
    """What a value holds of a commit's ids: ``of``, the references read at an instant they are of
    (each by its node's ``id()``; empty: none), and ``numbering``, what they number (one of
    :data:`NUMBERING`'s) where the value is one of them unchanged. None: it holds none, or is
    computed from one, or is not always one."""

    of: frozenset[int] = frozenset()
    numbering: str | None = None

    def same_as(self, other: "_Ids") -> bool:
        """Whether both are ids as they are, of one numbering: equal, or not, at every instant."""
        return self.numbering is not None and self.numbering == other.numbering


def _either(held: Iterable[_Ids]) -> _Ids:
    """What a value that is one of ``held`` holds: an id unchanged only where each is one, of one
    numbering."""
    each = list(held)
    numberings = {ids.numbering for ids in each}
    return _Ids(
        frozenset().union(*(ids.of for ids in each)),
        numberings.pop() if len(numberings) == 1 else None,
    )


def _refuse_ids_across_instants(
    tree: "exp.Expr", restated: Mapping[int, dict], columns_of: "ColumnsOf"
) -> None:  # REQ-1893, REQ-2401
    """Refuse ``tree`` where a rule governance applied is judged by an id of a table read at an
    instant, each of ``restated`` (the registered row of each such reference, by its node's
    ``id()``), in a way another instant's numbers would answer otherwise: a commit numbers its rows
    for itself (``term_history.NUMBERED_COLUMNS``), so the rule would judge one row by another's
    rights. An id is read the same at every instant where it is compared, for equality, with an id
    of the same numbering, both as they are, or tested for NULL. Any other use of one in a rule is
    refused, and any other comparison of one in the view a rule is on, whose rows it judges. The
    refusal names the table the statement reads, never one the rule does. ``columns_of``: the
    columns the model registers for a table."""
    from provisa.compiler.governed_relation import rule_conditions  # noqa: PLC0415

    for condition in rule_conditions(tree):
        misread = _RuleReads(condition, restated, columns_of).misread()
        if misread:
            row = restated[min(misread)]
            raise ValueError(
                f"{row['domain_id']}.{row['table_name']}: as_of is not read here: a row rule "
                "compares its ids with ids numbered otherwise, and each instant of the "
                "ontology's history numbers its rows for itself"
            )


class _RuleReads:  # REQ-1893, REQ-2401
    """What the rule ``condition`` reads of the ids of ``restated``: in itself, and in the view it
    is on, the relation its own SELECT reads.

    A value holds no id only where it is traced to what holds none: a registered column a commit
    does not number, a table read as it is now, a constant. One whose source is not known -- a name
    nothing gives, or that more than one output may have -- holds ids of all it may be read of."""

    def __init__(
        self, condition: "exp.Expr", restated: Mapping[int, dict], columns_of: "ColumnsOf"
    ) -> None:
        from sqlglot import exp  # noqa: PLC0415

        self.condition, self.restated, self.columns_of = condition, restated, columns_of
        self.select = condition.find_ancestor(exp.Select)
        #: The references a relation that cannot be traced may hold ids of: all the rule's
        #: SELECT reads.
        self.within = self._under(condition if self.select is None else self.select)

    def misread(self) -> frozenset[int]:
        """The references an id of which the rule is judged by otherwise than it may be."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import cte_in_scope, relations_of  # noqa: PLC0415

        if not self.within:
            return frozenset()
        relations = [] if self.select is None else relations_of(self.select)
        tables = (
            table
            for body in self._bodies([self.condition, *relations])
            for table in body.find_all(exp.Table)
        )
        if any(cte is not cte_in_scope(table) for table in tables for cte in _ctes_named(table)):
            return self.within  # which of the two is read is each engine's to say
        for node in self.condition.walk():
            held = self._spread(node) if _spreads(node) else _Ids()
            if isinstance(node, exp.Column):
                held = self._column(node)
            if held.of and not self._reads_alike(node, held):
                return held.of
        for body in self._bodies(relations):
            for node in body.walk():
                of = self._misread_by(node)
                if of:
                    return of
        return frozenset()

    def _bodies(self, relations: "list[exp.Expr]") -> "list[exp.Expr]":
        """``relations`` with each CTE they may read (:func:`_ctes_named`), through one another."""
        from sqlglot import exp  # noqa: PLC0415

        bodies = list(relations)
        for body in bodies:  # grows as it is read
            for table in body.find_all(exp.Table):
                for cte in _ctes_named(table):
                    if not any(cte is found for found in bodies):
                        bodies.append(cte)
        return bodies

    def _under(self, node: "exp.Expr") -> frozenset[int]:
        """The references of ``restated`` that ``node`` reads."""
        from sqlglot import exp  # noqa: PLC0415

        return frozenset(
            id(table)
            for body in self._bodies([node])
            for table in body.find_all(exp.Table)
            if id(table) in self.restated
        )

    # --- where an id may stand ---------------------------------------------------------------

    def _reads_alike(self, column: "exp.Expr", held: _Ids) -> bool:
        """Whether ``column``, holding ``held``, stands where every instant's numbers answer the
        same: in an equality with an id of its numbering, or tested for NULL."""
        from sqlglot import exp  # noqa: PLC0415

        node, parent = _out_of_parens(column)
        if isinstance(parent, exp.Is):
            return held.numbering is not None and isinstance(parent.expression, exp.Null)
        if isinstance(parent, (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ)):
            other = parent.expression if node is parent.this else parent.this
            return held.same_as(self._value(other))
        return False

    def _misread_by(self, node: "exp.Expr") -> frozenset[int]:
        """The references an id of which ``node``, in the view the rule is on, compares otherwise
        than it may: a column by where it stands, what stands for columns by a pattern
        (:func:`_spreads`), and what compares columns it does not write (a join's USING, a set
        operation, a DISTINCT, an ORDER BY of a position)."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import relations_of  # noqa: PLC0415

        if isinstance(node, exp.Column):
            held = self._column(node)
            alike = not held.of or self._reads_alike(node, held) or self._carried(node, held)
            return frozenset() if alike else held.of
        if _spreads(node):
            return self._spread(node).of
        if isinstance(node, exp.Star) and isinstance(node.parent, exp.Select):
            held = self._outputs(node.parent, frozenset())
            return frozenset() if not held.of or self._carried(node, held) else held.of
        if isinstance(node, exp.Join):
            select = node.find_ancestor(exp.Select)
            if select is None or not (node.args.get("using") or node.method == "NATURAL"):
                return frozenset()
            if node.method == "NATURAL":  # by every name the two sides share
                return self._under(select)
            of: frozenset[int] = frozenset()
            for name in node.args["using"]:
                column = exp.column(name.copy())
                giving = [i for i in relations_of(select) if self._gives(i, column) is not False]
                of |= _either(self._item(item, name.name, frozenset()) for item in giving).of
                of |= frozenset() if giving else self.within
            return of
        if isinstance(node, exp.SetOperation):
            all_rows = isinstance(node, exp.Union) and not node.args.get("distinct")
            return frozenset() if all_rows else self._not_alike(node)
        if isinstance(node, exp.Select) and node.args.get("distinct"):
            return self._not_alike(node)
        if isinstance(node, exp.Group) and isinstance(node.parent, exp.Select):
            return self._grouped_by_position(node, node.parent)
        if isinstance(node, exp.Order) and isinstance(node.parent, exp.Query):
            # A position, or ALL: the query's outputs, whichever they are.
            keys = [_unwrapped(ordered.this) for ordered in node.expressions]
            if any(
                not key.find(exp.Column)
                or (isinstance(key, exp.Column) and not key.table and key.name.lower() == "all")
                for key in keys
            ):
                return self._outputs(node.parent, frozenset()).of
        return frozenset()

    def _grouped_by_position(self, group: "exp.Group", select: "exp.Select") -> frozenset[int]:
        """The references an id of which ``group``, the GROUP BY of ``select``, groups by otherwise
        than as it is, through an output it names by position, in a grouping set too, or by
        ALL."""
        if group.args.get("all"):
            return self._not_alike(select)
        at = _positions_grouped(group)
        if not at:
            return frozenset()
        positions = self._positions(select, frozenset())
        if positions is None or max(at) >= len(positions):
            return self._outputs(select, frozenset()).of
        grouped = [ids for n, ids in enumerate(positions) if n in at]
        return frozenset().union(*(ids.of for ids in grouped if ids.numbering is None))

    def _not_alike(self, query: "exp.Expr") -> frozenset[int]:
        """The references an id of which ``query``, which compares its rows with one another,
        compares with anything but an id of the same numbering."""
        positions = self._positions(query, frozenset())
        if positions is None:
            return self._outputs(query, frozenset()).of
        return frozenset().union(*(ids.of for ids in positions if ids.numbering is None))

    def _carried(self, column: "exp.Expr", held: _Ids) -> bool:
        """Whether ``column``, in the view the rule is on, is only carried: into an output of a
        query of it, which :meth:`_output` reads on from, or grouped by as it is. Not where
        something on the way compares it, decides by it, or answers rows from it, as a function of
        no name sqlglot knows may."""
        from sqlglot import exp  # noqa: PLC0415

        node, parent = _out_of_parens(column)
        if isinstance(parent, exp.Group):
            return held.numbering is not None and node.arg_key == "expressions"
        while True:
            node, parent = _out_of_parens(node)
            if isinstance(parent, exp.In) and node is parent.args.get("query"):
                positions = self._positions(node, frozenset())
                return (
                    positions is not None
                    and len(positions) == 1
                    and positions[0].same_as(self._value(parent.this))
                )
            if isinstance(parent, exp.In) and node is parent.this:
                query = parent.args.get("query")
                positions = None if query is None else self._positions(query, frozenset())
                return positions is not None and len(positions) == 1 and held.same_as(positions[0])
            if isinstance(parent, exp.Exists):  # whether there is a row, whatever it holds
                return isinstance(node, exp.Query)
            if isinstance(parent, exp.Select):
                if node.arg_key != "expressions":
                    return False
                node = parent
                while isinstance(node.parent, (exp.SetOperation, exp.Subquery)):
                    if node.arg_key not in ("this", "expression"):
                        return False
                    node = node.parent
                if isinstance(node.parent, (exp.From, exp.Join, exp.Lateral, exp.CTE)):
                    return True
                continue
            if parent is None or isinstance(
                parent,
                (exp.Predicate, exp.Case, exp.If, exp.From, exp.Join, exp.Query, exp.Group),
            ):
                return False
            if isinstance(parent, (exp.UDTF, exp.Explode, exp.GenerateSeries, exp.Anonymous)):
                return False
            node = parent

    # --- what a value holds ------------------------------------------------------------------

    def _value(self, value: "exp.Expr", read: frozenset[int] = frozenset()) -> _Ids:
        """What ``value`` holds: a column, what it reads; any other, what it is computed from.
        ``read``: the CTEs and the outputs being read, so one that reads itself is read once."""
        from sqlglot import exp  # noqa: PLC0415

        value = _unwrapped(value)
        if isinstance(value, exp.Column):
            return self._column(value, read)
        of = _either(self._column(c, read) for c in value.find_all(exp.Column)).of
        for star in value.find_all(exp.Star):  # the outputs of a query in it
            if star is not value and isinstance(star.parent, exp.Select):
                of |= self._outputs(star.parent, read).of
        for node in value.walk():
            if _spreads(node):
                of |= self._spread(node, read).of
        return _Ids(of)

    def _spread(self, node: "exp.Expr", read: frozenset[int] = frozenset()) -> _Ids:
        """What ``node``, which stands for columns by a pattern (:func:`_spreads`), holds: any
        column of the relations its own query reads."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import relations_of  # noqa: PLC0415

        query = node.find_ancestor(exp.Select, exp.SetOperation)
        if query is None:
            return _Ids(self.within)
        if isinstance(query, exp.SetOperation):
            return self._outputs(query, read)
        return _Ids(_either(self._any_of(item, read) for item in relations_of(query)).of)

    def _gives(self, item: "exp.Expr", column: "exp.Column") -> bool | None:
        """Whether the relation ``item`` has a column of the name of ``column``
        (``cte_utils.relation_gives``). Not known where an engine may have given it the name: the
        second ``id`` of a derived table is its ``id_1``."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import cte_in_scope, relation_gives  # noqa: PLC0415

        gives = relation_gives(item, column, self.columns_of, any_case=True)
        if gives is not False or (isinstance(item, exp.Table) and cte_in_scope(item) is None):
            return gives
        repeated = any(
            relation_gives(item, _named(name), self.columns_of, any_case=True) is not False
            for name in _names_numbered(column.name)
        )
        return None if repeated else False

    def _column(self, column: "exp.Column", read: frozenset[int] = frozenset()) -> _Ids:
        """What ``column`` holds: of the relation its qualifier names, else of the nearest known to
        give its name, with all an engine may read it of before that: an output, or a relation's
        whole row, of that name in a nearer query."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import relation_named, relations_around  # noqa: PLC0415

        if column.args.get("table") is not None:
            item = relation_named(column)
            if item is None:  # a name nothing here answers to
                return _Ids(self.within)
            if isinstance(column.this, exp.Star):
                replaced = column.this.args.get("replace") or []
                held = [self._any_of(item, read), *(self._value(v, read) for v in replaced)]
                return _Ids(_either([*held, *self._otherwise(column, item, read)]).of)
            own = self._item(item, column.name, read)
            others = self._otherwise(column, item, read)
            return _either([own, *others]) if others else own
        found: list[_Ids] = []
        passed: list[exp.Expr] = []
        giver: exp.Expr | None = None
        for item in relations_around(column):
            gives = self._gives(item, column)
            if gives is not False:
                found.append(self._item(item, column.name, read))
            if gives:
                giver = item
                break
            passed.append(item)
        reader = None if giver is None else giver.find_ancestor(exp.Select)
        found += [
            _Ids(self._any_of(item, read).of)
            for item in _of_name(passed, column.name)
            if giver is None or item.find_ancestor(exp.Select) is not reader
        ]
        found += self._outputs_named(column, read, giver)
        ordered = column.find_ancestor(exp.Order)
        if not found and ordered is not None and column.name.lower() == "all":
            if isinstance(ordered.parent, exp.Query):  # ORDER BY ALL: each of its outputs
                return self._outputs(ordered.parent, read)
        return _either(found) if found else _Ids(self.within)

    def _otherwise(
        self, column: "exp.Column", item: "exp.Expr", read: frozenset[int]
    ) -> list[_Ids]:
        """What ``column``, qualified by the name of the relation ``item``, holds where an engine
        may read it of something else: ``t.id`` of a relation ``"T"``, or of a value ``t``, that a
        query nearer than the one that reads ``item`` gives, and ``d.t.id`` of the value ``t`` of a
        relation ``d``, or of a value ``d``; ``alias.k``, of an output ``k``. The same for ``t.*``.
        Where ``item`` is not known to have the column, one further out may; where it is known not
        to and nothing else may, what is read is not known."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import (  # noqa: PLC0415
            folded_identifier,
            relation_name,
            relations_around,
        )

        gives = self._gives(item, column)
        around, reader = list(relations_around(column)), item.find_ancestor(exp.Select)
        at = next(n for n, relation in enumerate(around) if relation is item)
        others = around[:at] if gives else [*around[:at], *around[at + 1 :]]
        qualifier = column.args["table"].name
        found = [
            self._any_of(r, read)
            if isinstance(column.this, exp.Star)
            else self._item(r, column.name, read)
            for r in _of_name(others, qualifier)
            if self._gives(r, column) is not False
        ]
        if qualifier.lower() == "alias":  # DuckDB's name for what a query's outputs are read by
            found += self._outputs_named(column, read, item if gives else None)
        held = [
            (r, "table")
            for r in (others if gives else around)
            if not gives or r.find_ancestor(exp.Select) is not reader
        ]
        for part, field_of in (("db", "table"), ("catalog", "db")):
            if (said := column.args.get(part)) is not None:
                name = folded_identifier(said)
                held += [(r, field_of) for r in around if relation_name(r) == name]
                held += [(r, part) for r in around]
        found += [
            _Ids(self._item(relation, column.args[part].name, read).of)
            for relation, part in held
            if self._gives(relation, exp.column(column.args[part].copy())) is not False
        ]
        return [_Ids(self.within)] if gives is False and not found else found

    def _outputs_named(
        self, column: "exp.Column", read: frozenset[int], giver: "exp.Expr | None"
    ) -> list[_Ids]:
        """What the outputs ``column`` may name hold: an ORDER BY or a HAVING reads its query's by
        name before a relation's column, and any other clause may read one of a query nearer than
        the one that reads ``giver``, the nearest relation known to give the name (None: none
        is)."""
        from sqlglot import exp  # noqa: PLC0415

        reader = None if giver is None else giver.find_ancestor(exp.Select)
        name, found, nearer = column.name.lower(), [], True
        below, node = column, column.parent
        while node is not None and node is not self.select:
            nearer = nearer and (giver is None or node is not reader)
            if isinstance(node, exp.SetOperation) and below.arg_key == "order":
                found.append(self._output(node, name, read))
            elif isinstance(node, exp.Select) and (
                below.arg_key in ("order", "having")
                or (nearer and below.arg_key not in ("from_", "with_"))
            ):
                found += [
                    self._value(output, read | {id(output)})
                    for output in node.expressions
                    if isinstance(output, exp.Alias)
                    and output is not below
                    and id(output) not in read
                    and output.alias.lower() == name
                ]
            below, node = node, node.parent
        return found

    def _item(self, item: "exp.Expr", name: str, read: frozenset[int]) -> _Ids:
        """What the column ``name`` of the relation ``item`` holds, through each derived table and
        CTE. A relation that cannot be traced holds ids of all the rule's SELECT reads. One a rule
        reads holds none: it is read as it is now, and an id given to it is refused where it
        stands."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import cte_in_scope  # noqa: PLC0415
        from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415

        if reads_now(item):
            return _Ids()
        if item.args.get("pivots"):
            return _Ids(self.within)
        renamed = _names_columns(item)
        if not isinstance(item, exp.Table):
            query = item.this
            if not isinstance(query, exp.Query):
                return _Ids(self.within)
        elif id(item) in self.restated:
            of = frozenset({id(item)})
            numbering = NUMBERING[self.restated[id(item)]["table_name"]].get(name.lower())
            if renamed or numbering is None:
                known = not renamed and self._gives(item, _named(name))
                return _Ids() if known else _Ids(of)
            return _Ids(of, numbering)
        elif not isinstance(item.this, exp.Identifier):  # a function's rows
            return _Ids(self.within)
        else:
            cte = cte_in_scope(item)
            if cte is None:
                return self._of_table(item)
            if id(cte) in read:
                return self._again(cte, read)
            query, read = cte.this, read | {id(cte)}
            renamed = renamed or _names_columns(cte)
        # ``t(a, b)``: named by position, so each of its outputs may be the one.
        return self._outputs(query, read) if renamed else self._output(query, name, read)

    def _any_of(self, item: "exp.Expr", read: frozenset[int]) -> _Ids:
        """What any column of the relation ``item`` holds."""
        from sqlglot import exp  # noqa: PLC0415

        from provisa.compiler.cte_utils import cte_in_scope  # noqa: PLC0415
        from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415

        if reads_now(item):
            return _Ids()
        if isinstance(item, exp.Table) and isinstance(item.this, exp.Identifier):
            if id(item) in self.restated:
                return _Ids(frozenset({id(item)}))
            cte = cte_in_scope(item)
            if cte is None:
                return self._of_table(item)
            if id(cte) in read:
                return self._again(cte, read)
            return self._outputs(cte.this, read | {id(cte)})
        if isinstance(item.this, exp.Query):
            return self._outputs(item.this, read)
        return _Ids(self.within)

    def _of_table(self, table: "exp.Table") -> _Ids:
        """What ``table``, neither read at an instant nor a CTE, holds: no id, a commit numbering
        none of an ordinary table. One that neither its schema nor the model says is one may be a
        CTE an engine finds by the name in another letter case."""
        known = table.args.get("db") is not None or self.columns_of(table) is not None
        return _Ids() if known else _Ids(self.within)

    def _again(self, cte: "exp.CTE", read: frozenset[int]) -> _Ids:
        """What the recursive ``cte``, read while it is being read, holds: whatever any output of it
        does, each turn of it giving the next its columns in any order. What it reads of itself in
        those adds nothing to them."""
        again = -id(cte)
        return _Ids() if again in read else self._outputs(cte.this, read | {again})

    def _output(self, query: "exp.Expr", name: str, read: frozenset[int]) -> _Ids:
        """What the output ``name`` of ``query`` holds, in each branch of a set operation, and any
        an engine may call so. Where the outputs do not say which it is, any of them may be."""
        from sqlglot import exp  # noqa: PLC0415

        branches = _branches(query)
        first = branches[0]
        if not isinstance(first, exp.Select) or self._numbered(first, name):
            return self._outputs(query, read)
        positions = self._positions(query, read)
        if positions is not None:
            # The first of each spelling: an engine that tells letter cases apart reads its own.
            named: dict[str | None, _Ids] = {}
            perhaps: list[_Ids] = []
            for output, held in zip(first.expressions, positions, strict=True):
                called = _called(output, name)
                if called:
                    named.setdefault(_said(output), held)
                elif called is None:
                    perhaps.append(held)
            if named:
                return _either([*named.values(), *perhaps])
        elif len(branches) == 1:
            return self._starred(first, name, read)
        return self._outputs(query, read)

    def _numbered(self, select: "exp.Select", name: str) -> bool:
        """Whether ``name`` may be one an engine gives a repeated output of ``select``: ``id_1``,
        where two of them are ``id``."""
        for base in _names_numbered(name):
            column, given = _named(base), 0
            for output in select.expressions:
                if not output.is_star:
                    given += _called(output, base) is not False
                elif (items := _items_of_star(select, output)) is None:
                    given += 1  # the fields of a value, whichever they are
                else:
                    given += sum(self._gives(item, column) is not False for item in items)
            if given > 1:
                return True
        return False

    def _starred(self, select: "exp.Select", name: str, read: frozenset[int]) -> _Ids:
        """What the output ``name`` of ``select``, whose outputs are not known by position, holds.
        Any of them may be the one where a ``*`` changes its columns (EXCEPT, REPLACE, RENAME) or
        is of no relation (the fields of a value), and where none is known to have the name."""
        from sqlglot import exp  # noqa: PLC0415

        column = _named(name)
        found: list[_Ids] = []
        perhaps: list[_Ids] = []
        for output in select.expressions:
            if not output.is_star:
                called = _called(output, name)
                if called is not False:
                    (found if called else perhaps).append(self._value(output, read))
                continue
            star = output.this if isinstance(output, exp.Column) else output
            items = _items_of_star(select, output)
            if items is None or any(star.args.values()):
                return self._outputs(select, read)
            found += [
                self._item(item, name, read)
                for item in items
                if self._gives(item, column) is not False
            ]
        return _either([*found, *perhaps]) if found else self._outputs(select, read)

    def _positions(self, query: "exp.Expr", read: frozenset[int]) -> list[_Ids] | None:
        """What each output of ``query`` holds, by position, in every branch of a set operation.
        None where they are not known by position: a ``*``, an output that may be several columns,
        VALUES, a set operation by name."""
        from sqlglot import exp  # noqa: PLC0415

        branches = _branches(query)
        selects = [branch for branch in branches if isinstance(branch, exp.Select)]
        if (
            len(selects) < len(branches)
            or len({len(select.expressions) for select in selects}) > 1
            or any(_may_be_several(output) for select in selects for output in select.expressions)
            or any(node.args.get("by_name") for node in query.find_all(exp.SetOperation))
        ):
            return None
        return [
            _either(self._value(output, read) for output in outputs)
            for outputs in zip(*(select.expressions for select in selects), strict=True)
        ]

    def _outputs(self, query: "exp.Expr", read: frozenset[int]) -> _Ids:
        """What any output of ``query`` holds, not said to be an id as it is."""
        from sqlglot import exp  # noqa: PLC0415

        of: set[int] = set()
        for branch in _branches(query):
            if not isinstance(branch, exp.Select):
                return _Ids(self.within)
            for output in branch.expressions:
                if output.is_star:
                    # The fields of a value: what it holds is said by the star itself, below.
                    for item in _items_of_star(branch, output) or []:
                        of |= self._any_of(item, read).of
                of |= self._value(output, read).of
        return _Ids(frozenset(of))


def _items_of_star(select: "exp.Select", star: "exp.Expr") -> "list[exp.Expr] | None":
    """The relations ``star``, a ``*`` or ``t.*`` output of ``select``, stands for. None where it
    may stand for the fields of a value: ``t`` is no relation ``select`` itself reads, or is said to
    be of something."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.cte_utils import (  # noqa: PLC0415
        relation_named,
        relations_of,
        relations_starred,
    )

    if isinstance(star, exp.Star):
        return relations_starred(select)
    if not isinstance(star, exp.Column) or star.args.get("db") is not None:
        return None
    named = relation_named(star)
    return next(([item] for item in relations_of(select) if item is named), None)


def _spreads(node: "exp.Expr") -> bool:
    """Whether ``node`` stands for columns its query does not name: ``COLUMNS('regex')``, or a ``*``
    in an expression (``* LIKE 'i%'``, ``f(*)``). Not one that is an output, one of a relation or a
    value written before it (``t.*``, ``(t.s).*``), or that of ``COUNT(*)``, which reads no
    column."""
    from sqlglot import exp  # noqa: PLC0415

    if isinstance(node, exp.Columns):
        return True
    plain_star = (exp.Select, exp.Column, exp.Dot, exp.Count, exp.Columns)
    return isinstance(node, exp.Star) and not isinstance(node.parent, plain_star)


def _may_be_several(output: "exp.Expr") -> bool:
    """Whether ``output`` may give its query more than one column, or none: a ``*``, a pattern
    (:func:`_spreads`), or a value unnested, a struct's fields each being one."""
    from sqlglot import exp  # noqa: PLC0415

    return (
        output.is_star
        or isinstance(_unwrapped(output), (exp.Explode, exp.Unnest))
        or any(_spreads(node) for node in output.walk())
    )


def _said(output: "exp.Expr") -> str | None:
    """The name ``output`` says it has: its alias, or that of the column it is. None for any other
    expression, which each engine names as it likes."""
    from sqlglot import exp  # noqa: PLC0415

    if isinstance(output, exp.Alias):
        return output.alias
    value = _unwrapped(output)
    return value.name if isinstance(value, exp.Column) else None


def _called(output: "exp.Expr", name: str) -> bool | None:
    """Whether ``output``, no ``*``, says it is called ``name``. None where it says no name and an
    engine may give it that one: a field's own (``(q.w).id``), or an expression's text
    (``max(t.id)``), which is no plain word."""
    from sqlglot import exp  # noqa: PLC0415

    said = _said(output)
    if said is not None:
        return said.lower() == name.lower()
    value = _unwrapped(output)
    field_of_it = isinstance(value, exp.Dot) and value.name.lower() == name.lower()
    return None if field_of_it or not re.fullmatch(r"\w+", name) else False


def _of_name(relations: "list[exp.Expr]", name: str) -> "list[exp.Expr]":
    """Those of ``relations`` read by ``name``, in any letter case."""
    from provisa.compiler.cte_utils import relation_name  # noqa: PLC0415

    return [item for item in relations if relation_name(item).lower() == name.lower()]


def _ctes_named(table: "exp.Table") -> "list[exp.CTE]":
    """The CTEs an engine may read ``table`` of: the one its name denotes (``cte_in_scope``), and,
    as DuckDB tells no letter cases apart, any no further out that is called so in another."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.cte_utils import (  # noqa: PLC0415
        cte_in_scope,
        folded_identifier,
        folded_name,
    )

    cte = cte_in_scope(table)
    found = [] if cte is None else [cte]
    if table.args.get("db") is not None or not isinstance(table.this, exp.Identifier):
        return found
    name, node = folded_identifier(table.this), table.parent
    while node is not None:
        with_ = node.args.get("with_")
        if isinstance(with_, exp.With):
            called = [(other, folded_name(other)) for other in with_.expressions]
            found += [o for o, said in called if said != name and said.lower() == name.lower()]
            if cte is not None and cte.parent is with_:
                break
        node = node.parent
    return found


def _named(name: str) -> "exp.Column":
    """A column called ``name``, as written."""
    from sqlglot import exp  # noqa: PLC0415

    return exp.column(exp.to_identifier(name, quoted=True))


def _names_numbered(name: str) -> list[str]:
    """The names an engine that tells repeated columns apart by a number may have made ``name`` of:
    ``id_1`` and ``id`` for ``id_1_1``."""
    found = []
    while numbered := re.fullmatch(r"(.+)_[0-9]+", name, re.DOTALL):
        name = numbered[1]
        found.append(name)
    return found


def _positions_grouped(group: "exp.Group") -> list[int]:
    """The outputs ``group`` groups by position, from 0, those in a grouping set, a ROLLUP or a CUBE
    of it among them."""
    from sqlglot import exp  # noqa: PLC0415

    sets = (exp.GroupingSets, exp.Rollup, exp.Cube, exp.Tuple, exp.Paren)
    keys = [key for arg in group.args.values() if isinstance(arg, list) for key in arg]
    at = []
    for key in keys:  # grows as it is read
        if isinstance(key, sets):
            keys += [key.this] if isinstance(key, exp.Paren) else key.expressions
        elif isinstance(key, exp.Literal) and key.is_int:
            at.append(int(key.this) - 1)
    return at


def _names_columns(item: "exp.Expr") -> bool:
    """Whether the relation ``item`` names its columns by position, ``t(a, b)``."""
    from sqlglot import exp  # noqa: PLC0415

    alias = item.args.get("alias")
    return isinstance(alias, exp.TableAlias) and bool(alias.args.get("columns"))


def _unwrapped(value: "exp.Expr") -> "exp.Expr":
    """``value`` without its alias and the parentheses around it."""
    from sqlglot import exp  # noqa: PLC0415

    while isinstance(value, (exp.Alias, exp.Paren)):
        value = value.this
    return value


def _out_of_parens(node: "exp.Expr") -> "tuple[exp.Expr, exp.Expr | None]":
    """``node``, or the outermost of the parentheses it stands in, and what holds that."""
    from sqlglot import exp  # noqa: PLC0415

    while isinstance(node.parent, exp.Paren):
        node = node.parent
    return node, node.parent


def _branches(query: "exp.Expr") -> "list[exp.Expr]":
    """The queries whose rows ``query`` answers: itself, or each branch of its set operation. A
    group of joined relations is no query: it is answered as it stands."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.cte_utils import is_a_group  # noqa: PLC0415

    if is_a_group(query):
        return [query]
    query = query.unnest()
    if isinstance(query, exp.SetOperation):
        return [*_branches(query.this), *_branches(query.expression)]
    return [query]


def _restated_rows(table: dict, rows: list[dict]) -> "exp.Select":
    """``rows`` as a query of ``table``'s registered columns, each cast to its registered type: a
    VALUES list, or no row at all. A registered column the restatement does not hold is a defect
    in it, raised, never read as NULL."""
    from sqlglot import exp  # noqa: PLC0415

    columns = [(c["column_name"], c["data_type"]) for c in table["columns"]]
    missing = sorted({name for name, _t in columns} - (set(rows[0]) if rows else set()))
    if rows and missing:
        raise RuntimeError(
            f"{table['domain_id']}.{table['table_name']}: the history restates no {missing[0]}"
        )

    def _literal(value: Any) -> exp.Expr:
        if value is None:
            return exp.null()
        if isinstance(value, bool):
            return exp.Boolean(this=value)
        if isinstance(value, int | float):
            return exp.Literal.number(value)
        return exp.Literal.string(str(value))

    def _cast(value: exp.Expr, data_type: str) -> exp.Expr:
        return exp.Cast(this=value, to=exp.DataType.build(data_type, dialect="postgres"))

    if not rows:
        return exp.select(
            *(_cast(exp.null(), t).as_(name, quoted=True) for name, t in columns)
        ).where(exp.false())
    values = exp.Values(
        expressions=[exp.Tuple(expressions=[_literal(r[n]) for n, _t in columns]) for r in rows],
        alias=exp.TableAlias(
            this=exp.to_identifier("_provisa_history"),
            columns=[exp.to_identifier(name, quoted=True) for name, _t in columns],
        ),
    )
    return exp.select(
        *(
            _cast(exp.column(name, "_provisa_history", quoted=True), t).as_(name, quoted=True)
            for name, t in columns
        )
    ).from_(values)


def relation_kinds(state: Any, tables: list[dict]) -> dict[int, str]:
    """How each of the registered ``tables`` travels in time, by id: ``"bitemporal"`` or
    ``"snapshot"`` (as :func:`relation_kind` decides for a statement's reference); a relation that
    keeps no versions is absent; an ontology table read from the model's commits is
    ``"history"`` (REQ-2401). A GraphQL field takes the arguments its relation's kind does."""
    kind_of = kind_reader(state)
    return {table["id"]: kind for table in tables if (kind := kind_of(table)) is not None}


def kind_reader(state: Any) -> Callable[[dict], str | None]:
    """:func:`relation_kinds` of one registered table at a time, None for one that keeps no
    versions: what every table is judged by is read from ``state`` once, here."""
    from provisa.compiler.view_expand import view_key  # noqa: PLC0415
    from provisa.core.source_type_descriptor import types_with  # noqa: PLC0415
    from provisa.mv.bitemporal_capture import captured_table_rows  # noqa: PLC0415
    from provisa.mv.bitemporal_tables import versioned_table_rows  # noqa: PLC0415

    views = getattr(state, "bitemporal_view_reads", None) or {}
    rows = getattr(state, "tables", None) or []
    keeps = set(versioned_table_rows(rows)) | set(captured_table_rows(rows))
    source_types = getattr(state, "source_types", None) or {}
    from provisa.core.term_history import is_history_table  # noqa: PLC0415

    def _kind(table: dict) -> str | None:
        if table["id"] in keeps or (
            table.get("view_sql") and view_key(table["schema_name"], table["table_name"]) in views
        ):
            return "bitemporal"
        if is_history_table(table):
            return "history"
        if source_types.get(table["source_id"]) in types_with("time_travel"):
            return "snapshot"
        return None

    return _kind


def bind_travel_params(tree: "exp.Expr", params: list | None) -> list | None:
    """``tree`` (the statement as read, still in its call form) with each time-travel argument
    given as a ``$n`` placeholder replaced, in place, by the time ``params`` binds to it, the rest
    renumbered; answers ``params`` without those values. A relation's time decides which rows the
    statement reads before it is governed -- a bitemporal table's versions are picked in the
    governed statement -- so it is part of the statement, not a value bound after; it is still only
    ever a time, validated by :func:`lift` as a written one is. ``params`` itself is answered when
    no argument takes a bound value, and ``tree`` is then unchanged."""
    if not params:
        return params
    from sqlglot import exp  # noqa: PLC0415

    taken: set[int] = set()
    for kwarg in tree.find_all(exp.Kwarg):
        value = kwarg.expression
        if kwarg.this.name.lower() not in ARGS or not isinstance(value, exp.Parameter):
            continue
        n = int(value.this.this)
        if not 1 <= n <= len(params):
            raise ValueError(f"{kwarg.this.name} => ${n} names no bound value")
        bound = params[n - 1]
        if not isinstance(bound, str):
            raise ValueError(f"{kwarg.this.name} takes an ISO 8601 time, not {bound!r}")
        value.replace(exp.Literal.string(bound))
        taken.add(n)
    if not taken:
        return params
    renumbered = {
        old: new
        for new, old in enumerate((n for n in range(1, len(params) + 1) if n not in taken), 1)
    }
    for param in tree.find_all(exp.Parameter):
        n = int(param.this.this)
        param.set("this", exp.Literal.number(renumbered[n]))
    rest = [v for i, v in enumerate(params, 1) if i not in taken]
    return rest or None
