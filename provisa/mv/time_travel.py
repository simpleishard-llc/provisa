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
``as_recorded`` selects it, and ``as_of`` is refused on it. A table of a warehouse that keeps
versions (REQ-372 as amended 2026-12-15) and a view stored on one (REQ-844)
travel the same way, in the warehouse's own form (``provisa.mv.warehouse_travel``). Any other
relation refuses both, by name. A reference without arguments reads as the request's default (a pgwire session's ``SET
provisa.as_of``, a Flight ticket's options), else current state.

:func:`lift` runs on the statement as read, before governance or any view stage reads it, in
place (REQ-913): each such reference becomes the plain reference governance resolves, and its
time is kept by the reference's alias, which governance and every later rewrite keep
(:class:`Travel`). The readers of versions -- bitemporal tables
(``bitemporal_tables.read_versions``), tables updated in place (``bitemporal_capture.read_logs``),
bitemporal views (``view_read``) and snapshots (:func:`read_snapshots`) -- ask it, per reference,
when to read.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlglot.expressions as exp

#: The arguments time travel takes, by the names GraphQL's fields take them.
ARGS = ("as_of", "as_recorded")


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
    read_beside: "Callable[[], set[str]]" = set,
) -> Travel:  # REQ-1163, REQ-913, REQ-2401
    """The statement ``tree`` with each relation's time-travel arguments lifted off it, in place,
    and the :class:`Travel` they say. ``kind_of(table)`` (a sqlglot ``Table`` naming the relation)
    is ``"bitemporal"``, ``"snapshot"`` (Iceberg/Delta), ``"history"`` (an ontology table read
    from the model's commits, REQ-2401), ``"plain"`` (any other relation) or None (not a relation
    the model has). A call naming one of ``commands`` is the command's and is left alone.
    ``reads_history``: the surface reads an ontology table's history (:func:`read_history`); on
    any other, as_of on one is refused. A refusal is a ``ValueError`` naming the relation.

    A time is looked up by the alias its reference is read by, wherever that reference stands. So
    one whose alias a reference that says no time also goes by -- elsewhere in the statement, or
    among those ``read_beside()`` names, which governance and the views add to it -- is given an
    alias of its own (:func:`_apart`), and each reads its own time."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.mv.bitemporal import parse_as_of, parse_as_recorded, request_as_of  # noqa: PLC0415

    by_alias: dict[str, str] = {}
    timed: dict[str, list[exp.Table]] = {}
    untimed: set[str] = set()
    for node in list(tree.find_all(exp.Table)):
        found = _travel_call(node)
        if found is None or found[0].name in commands:
            untimed.add(node.alias_or_name.lower())
            continue
        name, named = found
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
                "tables and views, and as_recorded to Iceberg, Delta and Snowflake tables and to "
                "views materialized on Snowflake"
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
        node.replace(reference)
        timed.setdefault(alias, []).append(reference)
    if not by_alias:
        return plain(default)
    untimed |= {name.lower() for name in read_beside()}
    shared = by_alias.keys() & untimed
    if shared:
        used = untimed | by_alias.keys()
        used |= {a.name.lower() for a in tree.find_all(exp.TableAlias)}
        used |= {c.table.lower() for c in tree.find_all(exp.Column)}
        for alias in sorted(shared):
            new = next(n for i in count(1) if (n := f"{alias}_at_{i}") not in used)
            used.add(new)
            for reference in timed[alias]:
                _apart(reference, alias, new)
            by_alias[new] = by_alias.pop(alias)
    return Travel(default=default, by_alias=by_alias)


def _apart(reference: "exp.Table", alias: str, new: str) -> None:
    """``reference``, read as ``alias`` (lower case), read as ``new`` instead: in place, with each
    column its scope qualifies by it, those of the queries nested there included, but where a
    nested one reads a relation of its own by that alias."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.sql_validator import _SCOPES  # noqa: PLC0415

    scope = reference.find_ancestor(*_SCOPES)
    assert scope is not None  # a relation is read by some query
    pending: list[exp.Expr] = [scope]
    renamed: list[exp.Expr] = [reference.args["alias"].this]
    while pending:
        here = pending.pop()
        nested = [
            n
            for n in here.walk(prune=lambda n, top=here: n is not top and isinstance(n, _SCOPES))
            if n is not here
        ]
        if here is not scope and any(
            isinstance(n, (exp.Table, exp.Subquery, exp.UDTF)) and n.alias_or_name.lower() == alias
            for n in nested
        ):
            continue
        for node in nested:
            if isinstance(node, _SCOPES):
                pending.append(node)
            elif isinstance(node, exp.Column):
                # The first part names the relation: ``t.col``, or a field's, ``t.col.field``.
                first = node.parts[0]
                if len(node.parts) > 1 and first.name.lower() == alias:
                    renamed.append(first)
    for identifier in renamed:
        identifier.set("this", new)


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


def _snapshot_types() -> frozenset[str]:
    """The source types whose tables travel by as_recorded: through the engine's snapshot read, or
    through the source's own."""
    from provisa.core.source_type_descriptor import types_with  # noqa: PLC0415

    return frozenset(types_with("time_travel") | types_with("own_time_travel"))


def as_travel(travel: Travel | str | None) -> Travel:
    """``travel`` as a :class:`Travel`: one time (``AsOf.key``) or none reads every reference at
    it."""
    return travel if isinstance(travel, Travel) else plain(travel)


def relation_kind(table: Any, state: Any, gov: Any, ctx: Any) -> str | None:
    """How the relation ``table`` (a sqlglot ``Table``) travels in time: ``"bitemporal"`` (a
    bitemporal view, or a table mapping business key, valid time and recorded time, REQ-2109),
    ``"snapshot"`` (an Iceberg, Delta or Snowflake table, REQ-372, or a view stored on a
    warehouse that keeps versions, REQ-844), ``"history"`` (an ontology table read
    from the model's commits, REQ-2401), ``"plain"`` (any other relation the
    model has), or None (none it has)."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.mv.bitemporal_capture import captured_table_rows  # noqa: PLC0415
    from provisa.mv.bitemporal_tables import versioned_table_rows  # noqa: PLC0415

    from provisa.compiler.view_expand import view_of  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    bitemporal = getattr(state, "bitemporal_view_reads", None) or {}
    if view_of(table, bitemporal, view_names(bitemporal, gov.table_map)) is not None:
        return "bitemporal"
    from provisa.mv.warehouse_travel import versioned_views  # noqa: PLC0415

    versioned = versioned_views(state)
    if (
        versioned
        and view_of(table, versioned, view_names(dict.fromkeys(versioned, ""), gov.table_map))
        is not None
    ):
        return "snapshot"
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
    if meta is not None and meta.source_type in _snapshot_types():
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
        read_beside=lambda: _read_beside(tree, state, gov_of()),
    )


def _read_beside(tree: "exp.Expr", state: Any, gov: Any) -> set[str]:
    """The names the relations are read by in what is added to the statement ``tree``: the body of
    each view it reads, directly or through another, and the row rules of ``gov``."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415
    from provisa.mv.view_read import _definitions, view_names, views_read  # noqa: PLC0415

    added: list[exp.Expr] = list(gov.rls_rules.values())
    for reads in gov.member_reads.values():
        added += reads.flags
    views = getattr(state, "view_sql_map", None) or {}
    if views:
        definitions = _definitions(views, state)
        read = views_read(tree, definitions, view_names(definitions, gov.table_map))
        added += [parsed_view(body) for body in read.values()]
    return {t.alias_or_name for part in added for t in part.find_all(exp.Table)}


def read_snapshots(tree: "exp.Expr", ctx: Any, travel: Any) -> "exp.Expr":  # REQ-372, REQ-913
    """The statement ``tree`` (governed, catalog-physical) with each reference to an Iceberg or
    Delta table that is read at a recorded time read from the snapshot current then (REQ-372: a
    snapshot is a commit time), with the engine's ``FOR TIMESTAMP AS OF``, and each to a table of
    a warehouse that keeps versions in the warehouse's own form (``warehouse_travel.read_at``), in
    place; the statement returned is ``tree``. Unchanged when nothing travels."""
    travel = as_travel(travel)
    if not travel.travels():
        return tree
    from provisa.core.source_type_descriptor import types_with  # noqa: PLC0415

    snapshots = {
        (m.catalog_name.lower(), m.schema_name.lower(), m.table_name.lower()): m.source_type
        for m in ctx.tables.values()
        if m.source_type in _snapshot_types()
    }
    if not snapshots:
        return tree
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import read_name  # noqa: PLC0415
    from provisa.mv.bitemporal import AsOf  # noqa: PLC0415
    from provisa.mv.warehouse_travel import read_at  # noqa: PLC0415

    engine_read = types_with("time_travel")
    for node in tree.find_all(exp.Table):
        source_type = snapshots.get((node.catalog.lower(), node.db.lower(), node.name.lower()))
        if source_type is None:
            continue
        at = travel.at(read_name(node))
        if at is None:
            continue
        as_of = AsOf.from_key(at)
        if as_of.recorded is None:
            continue  # a request's valid time alone: no snapshot is chosen by it
        if source_type in engine_read:
            recorded = as_of.recorded_node
            node.set("version", exp.Version(this="TIMESTAMP", kind="AS OF", expression=recorded))
        else:
            read_at(node, source_type, as_of.recorded)
    return tree


async def read_history(tree: "exp.Expr", state: Any, ctx: Any, travel: Any) -> bool:
    """REQ-2401: the statement ``tree`` (governed, catalog-physical) with each reference to an
    ontology table read at an instant read from the model's commit history instead, in place: the
    rows :func:`provisa.core.term_history.ontology_at` restates, typed as the table's registered
    columns, under the reference's alias, so what governance put around it applies. True when a
    reference was replaced.

    A tree's ids join the rows of one instant only (``ontology_rows``), so the ontology tables of
    one statement are read at one instant: a reference that says none (a relationship's, under a
    root field that said one) is read at the one the others say, and two instants are refused."""
    travel = as_travel(travel)
    if not travel.travels():
        return False
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import read_name  # noqa: PLC0415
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
    ]
    said = {at for node, _tid in found if (at := travel.at(read_name(node))) is not None}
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
    import asyncio  # noqa: PLC0415
    from datetime import UTC  # noqa: PLC0415

    from provisa.core.environments import PROD  # noqa: PLC0415
    from provisa.core.request_context import current_env, require_current_org  # noqa: PLC0415
    from provisa.core.term_history import ontology_at  # noqa: PLC0415

    # An as-of instant is held in UTC with no zone (bitemporal._instant), the commits' clock.
    instant = point.start.replace(tzinfo=UTC)
    try:
        restated = await asyncio.to_thread(
            ontology_at, require_current_org(), current_env.get() or PROD, instant
        )
    except ValueError as exc:
        raise ValueError(f"{', '.join(names)}: {exc}") from exc
    for node, tid in found:
        alias = node.alias or node.name
        read = _restated_rows(rows[tid], restated[rows[tid]["table_name"]])
        node.replace(exp.Subquery(this=read, alias=exp.TableAlias(this=exp.to_identifier(alias))))
    return True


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
    from provisa.mv.bitemporal_capture import captured_table_rows  # noqa: PLC0415
    from provisa.mv.bitemporal_tables import versioned_table_rows  # noqa: PLC0415
    from provisa.mv.warehouse_travel import versioned_views  # noqa: PLC0415

    versioned = versioned_views(state)
    snapshot_types = _snapshot_types()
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
        if source_types.get(table["source_id"]) in snapshot_types or (
            table.get("view_sql")
            and view_key(table["schema_name"], table["table_name"]) in versioned
        ):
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
