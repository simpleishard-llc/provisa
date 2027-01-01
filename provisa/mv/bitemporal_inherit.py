# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1d93e4-58a2-4f0c-9e27-d3a41c8f7b25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A materialized view that inherits its versions from the one versioned table it groups
(REQ-2109).

A view declaring none of business_key, valid_time and recorded_time, whose definition reads
exactly one table -- a versioned table (:mod:`provisa.mv.bitemporal_tables`: its rows are its
versions) -- and groups it, keeps every version of its own with no settings:

* its business key is its GROUP BY output columns (``events.lineage.infer_pk``);
* its valid time is its output column that is the input's valid time unchanged (column lineage,
  an identity projection); a view with no such column inherits nothing and is an ordinary MV;
* its recorded time is the append stamp of each refresh.

Each refresh is scoped by a watermark: the latest input recorded time an append has read, kept in
the log itself as the managed column ``sys_input_recorded`` on every upsert, so it advances only
when an append commits and survives a restart (watermark = its maximum over the log). A refresh
reads the input's valid dates changed since the watermark (less the view's allowed lateness, so a
row committed late with an earlier recorded time is still read), rebuilds only those dates through
the one pipeline, and appends what changed, its tombstones confined to the current keys of those
dates. Re-reading a date already appended appends nothing: the delta compares values.

What a scoped refresh cannot see -- a full refresh (``refresh_mv(full=True)``, the admin refresh's
``full``) recomputes every date with tombstones unconfined:

* a row moved between valid dates: the new date is rebuilt, the old date keeps its stale
  aggregate;
* a source that hard-deletes rows: a deleted row has no recorded time to be read by;
* a row with no valid time: it belongs to no date a scoped refresh rebuilds.
"""

# Requirements: REQ-2109

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.mv.bitemporal import (
    MODE_DELTA,
    WATERMARK_COLUMN,
    BitemporalSpec,
    InheritedInput,
    system_columns_ddl,
)
from provisa.mv.store_shape import shape_probe

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.mv.models import MVDefinition

log = logging.getLogger(__name__)


def _key(parts: tuple[str, ...]) -> str:
    return ".".join(p.lower() for p in parts)


def _spellings(row: dict) -> set[str]:
    """Every spelling a view's SQL may name the registered table ``row`` by (as the model index
    resolves it), and its alias qualified by its domain."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
    from provisa.mv.view_inputs import row_spellings

    spelled = list(row_spellings(row, None))
    if row.get("alias") and row.get("domain_id"):
        spelled.append((domain_to_sql_name(row["domain_id"]), apply_sql_name(row["alias"])))
    return {_key(p) for p in spelled if all(p)}


def _identity_output(view_sql: str, valid_time: str) -> str | None:
    """The output column of ``view_sql`` that is ``valid_time`` unchanged: a bare column whose
    lineage is that column alone. None when there is none."""
    from provisa.compiler.view_expand import parsed_view
    from provisa.lineage.columns import resolve_column_lineage

    projections = list(getattr(parsed_view(view_sql), "selects", []) or [])
    derivations = resolve_column_lineage(view_sql, "postgres")
    for projection, derivation in zip(projections, derivations, strict=True):
        sources = [s.rsplit(".", 1)[-1] for s in derivation.sources]
        if isinstance(projection.unalias(), exp.Column) and sources == [valid_time]:
            return derivation.output
    return None


def with_inherited_read_columns(row: dict, spec: BitemporalSpec) -> dict:
    """The registered row ``row`` of a view inheriting its versions (``spec``), its columns given
    the times every read of a bitemporal view answers (REQ-2064): the two read from its valid time
    granted as that column is and naming it (``read_from``, for :func:`read_time_masks`), the
    append stamp as the first of its key. A view declaring its versions has them registered where it is declared
    (``bitemporal.with_read_columns``); this one declared nothing, so its build adds them, and a
    governed relation of the view exposes them like any column it holds (REQ-039). ``row`` is
    changed in place and returned."""
    from provisa.mv.bitemporal import describe_read_column, READ_COLUMNS, RECORDED_AT

    held = {c["column_name"]: c for c in row["columns"]}
    read_from = {
        name: spec.key[0] if name == RECORDED_AT else spec.valid_column for name in READ_COLUMNS
    }
    row["columns"] = row["columns"] + [
        {
            "column_name": name,
            "data_type": "timestamp",
            "visible_to": list(held[read_from[name]].get("visible_to") or []),
            "description": describe_read_column(name),
            **({} if name == RECORDED_AT else {"read_from": read_from[name]}),
        }
        for name in READ_COLUMNS
        # A time read from an output the view does not register is not registered either.
        if name not in held and read_from[name] in held
    ]
    return row


def read_time_masks(
    masked: list[tuple[int, str, list[dict], str]],
    faked: set[tuple[int, str]],
    tables: "Iterable[dict]",
) -> list[tuple[int, str, list[dict], str]]:
    """The masks (as ``masked`` holds them: table id, column, mask list, data type) of the times
    :func:`with_inherited_read_columns` gave ``tables``: they hold the view's valid time, so a
    reader it is masked for reads them masked (REQ-1922). A truncation applies as it is; any other
    mask, and a fake (``faked``: the columns a test environment fakes), is made for the valid
    time's own values and leaves them completely masked."""
    lists = {(table_id, column): masks for table_id, column, masks, _type in masked}
    from provisa.mv.bitemporal import masks_of_time

    out = []
    for table in tables:
        for column in table["columns"]:
            clock = (table["id"], column.get("read_from"))
            if clock in faked:
                masks = [{"to": None, "mask": {"type": "constant", "value": None}}]
            elif clock in lists:
                masks = masks_of_time(lists[clock])
            else:
                continue
            out.append((table["id"], column["column_name"], masks, column["data_type"]))
    return out


def inherited_spec(view_sql: str, tables: list[dict]) -> BitemporalSpec | None:
    """The versions a materialized view declaring none inherits (module doc), or None when it
    inherits none: it reads other than exactly one table, that table is not versioned, it has no
    GROUP BY key, or no output column is the table's valid time unchanged. ``tables`` are the
    registered table rows as the build that registers the view loaded them."""
    from provisa.events.lineage import infer_pk
    from provisa.mv.bitemporal_tables import versioned_table_rows
    from provisa.mv.view_inputs import table_refs

    refs = table_refs(view_sql)
    if len(refs) != 1:
        return None
    named = _key(refs[0])
    matches = [row for row in tables if named in _spellings(row)]
    if len(matches) != 1:
        return None
    versioned = versioned_table_rows(matches).get(matches[0]["id"])
    if versioned is None:
        return None
    key = infer_pk(view_sql)
    if not key:
        return None
    valid = _identity_output(view_sql, versioned.valid_time)
    if valid is None:
        return None
    return BitemporalSpec(
        key=tuple(key),
        mode=MODE_DELTA,
        valid_column=valid,
        inherited=InheritedInput(
            ref=tuple(refs[0]),
            valid_time=versioned.valid_time,
            recorded_time=versioned.recorded_time,
        ),
    )


@dataclass(frozen=True)
class InheritedBuild:
    """One refresh of an inherited view: the engine statement it appends from, as its physical
    tree (``view_build_sql``; None: no input row changed, nothing is appended), the watermark its
    upserts carry, and the valid dates it rebuilt (None: every date, tombstones unconfined)."""

    select: exp.Expr | None
    watermark: Any = None
    dates: tuple[Any, ...] | None = None
    # A table's version log read since its watermark (bitemporal_capture) appends no tombstones:
    # a row missing from what it read is a row not changed since, not a row deleted.
    tombstones: bool = True

    @property
    def scoped(self) -> bool:
        return self.dates is not None or not self.tombstones

    def watermark_node(self) -> exp.Expr:
        """The watermark its upserts carry, as a literal node."""
        from provisa.compiler.sql_literals import literal_expr

        return literal_expr(self.watermark)

    def scope(self, spec: BitemporalSpec) -> exp.Expr | None:
        """The condition confining tombstones to the rebuilt dates, on the current state's alias
        ``c`` (:func:`provisa.mv.bitemporal.append_trees`); None for a full build."""
        if not self.tombstones:
            return exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))
        if self.dates is None:
            return None
        assert spec.valid_column is not None  # an inherited spec always has one
        return exp.In(this=_column(spec.valid_column, "c"), expressions=_literals(self.dates))


def _column(name: str, table: str | None = None) -> exp.Column:
    """A configured column ``name``, quoted, of the alias ``table`` when given."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=True),
        table=exp.to_identifier(table) if table else None,
    )


def _literals(values: tuple[Any, ...]) -> list[exp.Expr]:
    from provisa.compiler.sql_literals import literal_expr

    return [literal_expr(v) for v in values]


def _input_table(inp: InheritedInput) -> exp.Table:
    """The versioned input's table node, by the name parts the view's SQL gives it."""
    *qualifiers, name = inp.ref
    catalog, db = ([None, None] + qualifiers)[-2:]
    return exp.table_(name, db=db, catalog=catalog, quoted=True)


def scoped_definition(mv: "MVDefinition", condition: exp.Expr) -> exp.Select:
    """``SELECT * FROM (<mv's definition>) AS _v WHERE condition``: the rows of ``mv``'s
    definition a scoped build reads."""
    assert mv.semantic_sql is not None  # a scoped build is built from its definition
    from provisa.compiler.view_expand import parsed_view

    # The view's definition as its administrator saved it, parsed once and kept by its text;
    # the scoped statement is built over this caller's own copy (REQ-913).
    definition = parsed_view(mv.semantic_sql)
    return (
        exp.select(exp.Star())
        .from_(exp.Subquery(this=definition, alias=exp.TableAlias(this=exp.to_identifier("_v"))))
        .where(condition)
    )


def governed_copy(mv: "MVDefinition", statement: exp.Expr) -> "MVDefinition":
    """``mv`` with ``statement`` as its definition: the statement a build governs and routes as
    ``mv``'s own, as its region's administrator (``governed_build``). It is written once, in
    PostgreSQL's SQL, where it enters the one pipeline as a definition does."""
    written = statement.sql(dialect="postgres")
    return dataclasses.replace(mv, sql=written, semantic_sql=written)


async def _input_rows(mv: "MVDefinition", engine: Any, statement: exp.Expr) -> list[dict]:
    from provisa.mv.governed_build import view_build_rows

    return await view_build_rows(governed_copy(mv, statement), engine)


async def inherited_build(
    engine: Any,
    mv: "MVDefinition",
    reason: str,
    existing: list[str] | None,
    *,
    full: bool,
) -> InheritedBuild:
    """This refresh of the inherited view ``mv`` (module doc). ``existing`` is its log's columns
    (None: not built yet); ``full`` ignores the watermark and rebuilds every date. ``reason``: what
    the statements the system runs here are for (REQ-2302)."""
    from provisa.federation.execution_auth import run_as_system

    build = await _build(engine, mv, reason, existing, full=full)
    if build.scoped and build.select is not None:
        assert existing is not None  # a scoped build reads a log that exists
        shape = await run_as_system(engine, shape_probe(build.select), reason)
        managed = {c for c, _ in system_columns_ddl(_spec(mv))}
        if list(shape.column_names) != [c for c in existing if c not in managed]:
            # Its definition changed since its log was built: the log is rebuilt from every date.
            log.info("MV %s: definition changed since its log was built — full build", mv.id)
            build = await _build(engine, mv, reason, None, full=True)
    return build


def _spec(mv: "MVDefinition") -> BitemporalSpec:
    spec = mv.bitemporal
    assert spec is not None and spec.inherited is not None  # called for an inherited view only
    return spec


async def _build(
    engine: Any,
    mv: "MVDefinition",
    reason: str,
    existing: list[str] | None,
    *,
    full: bool,
) -> InheritedBuild:
    from provisa.mv.governed_build import view_build_sql
    from provisa.mv.refresh import _store_statement
    from provisa.mv.store_sql import max_of

    spec = _spec(mv)
    inp = spec.inherited
    assert inp is not None and spec.valid_column is not None
    if mv.semantic_sql is None:
        raise ValueError(f"MV {mv.id}: an inherited view is built from its definition")
    valid, recorded = _column(inp.valid_time), _column(inp.recorded_time)
    watermark = None
    if existing is not None and not full:
        rows = await _store_statement(engine, max_of(mv.stored_table(), WATERMARK_COLUMN), reason)
        watermark = rows[0][0]
    if watermark is None:
        # First build (or full): every date, the watermark the input's latest recorded time.
        latest_read = exp.select(exp.alias_(exp.Max(this=recorded), "m")).from_(_input_table(inp))
        latest = await _input_rows(mv, engine, latest_read)
        return InheritedBuild(await view_build_sql(mv, engine), latest[0]["m"], None)
    # mv_allowed_lateness is a declared numeric setting whose default is 0 (REQ-961).
    since = watermark - timedelta(seconds=mv.allowed_lateness)
    changed_read = (
        exp.select(exp.alias_(valid.copy(), "d"), exp.alias_(exp.Max(this=recorded.copy()), "m"))
        .from_(_input_table(inp))
        .where(
            exp.and_(
                exp.GT(this=recorded.copy(), expression=_literals((since,))[0]),
                exp.not_(exp.Is(this=valid.copy(), expression=exp.Null())),
            )
        )
        .group_by(valid.copy())
    )
    changed = await _input_rows(mv, engine, changed_read)
    if not changed:
        return InheritedBuild(None)
    dates = tuple(sorted(r["d"] for r in changed))
    scoped = scoped_definition(
        mv, exp.In(this=_column(spec.valid_column), expressions=_literals(dates))
    )
    select = await view_build_sql(governed_copy(mv, scoped), engine)
    return InheritedBuild(select, max(r["m"] for r in changed), dates)
