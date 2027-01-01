# Copyright (c) 2026 Kenneth Stott
# Canary: 677d06ed-af4f-4d99-bbdd-2a773e8bb1bc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Materialized view data models (REQ-081 through REQ-086)."""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, NamedTuple

import sqlglot.expressions as exp

from provisa.core import model_epochs
from provisa.mv.bitemporal import BitemporalSpec
from provisa.mv.store_sql import store_table

if TYPE_CHECKING:
    from sqlglot import exp

# Requirements: REQ-133, REQ-135, REQ-158, REQ-160, REQ-199, REQ-234, REQ-235

#: Never gives a number twice, so a generation that has moved on never comes back.
_GENERATIONS = itertools.count(1)
_definitions = next(_GENERATIONS)


def next_generation() -> int:
    return next(_GENERATIONS)


def definitions_generation() -> int:  # REQ-2403
    """Moves after any field of any view definition in the process is set
    (:attr:`MVRegistry.generation`)."""
    return _definitions


def _definition(sql: str) -> str:
    """A view's SQL as the rebuild keeps it, whichever of the two writers set it."""
    return sql.rstrip().rstrip(";")


class Definition(NamedTuple):
    """What a materialized view's rows are built from: the view it answers, that view's SQL,
    ``through``, a digest of the SQL as the model reads it down through every view and Class it
    reads (``view_read.defined_through``), and ``sources``, a digest of the versions of the
    connections of the sources it reads (:func:`sources_digest`, REQ-1914): a source pointed at
    another place or account gives its rows another definition. ``through`` is None until a model
    states it, and always for a materialized view declared on its own, which answers no view;
    ``sources`` until a model states it, and for a build that reads no source."""

    view: str | None
    sql: str | None
    through: str | None
    sources: str | None = None

    @property
    def version(self) -> str:
        """It as one text, for the fleet's record of what a build holds: a digest of the view, its
        SQL and ``through``, then, where it states them, ``:`` and its ``sources``. The part before
        is what the rows' columns are of: a bitemporal view's log is of it whatever the versions of
        its sources (``coordination.log_since``). One that states no ``sources`` has the version it
        had before they were stated."""
        own = hashlib.sha256(repr(tuple(self)[:3]).encode()).hexdigest()
        return own if self.sources is None else f"{own}:{self.sources}"


def sources_digest(read: frozenset[str], versions: Mapping[str, int]) -> str | None:
    """A digest of the version of each of the sources ``read`` (``core.source_version``: it moves
    with the source's place and the credential it is read with) as ``versions`` gives them
    (``OrgRuntime.source_versions_now``: a source that has never changed is not in it, version 0).
    None for a build that reads no source."""
    if not read:
        return None
    said = [[source, versions.get(source, 0)] for source in sorted(read)]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


class MVStatus(str, Enum):  # REQ-160, REQ-199, REQ-235
    FRESH = "fresh"
    STALE = "stale"
    REFRESHING = "refreshing"
    DISABLED = "disabled"
    SKIPPED_SIZE = "skipped_size"
    SKIPPED_PREFLIGHT = (
        "skipped_preflight"  # REQ-1165: a preflight ABORT/QUARANTINE held the refresh
    )
    SKIPPED_QUOTA = "skipped_quota"  # REQ-1047: the org is at its tier's storage allowance


@dataclass(frozen=True)
class JoinPattern:  # REQ-158
    """Defines a JOIN pattern that an MV covers."""

    left_table: str  # table name
    left_column: str
    right_table: str  # table name
    right_column: str
    join_type: str = "left"  # left, inner

    # REQ-1586: a junction-backed edge is two hops, not one. When ``via_table`` is set the
    # pattern reads left -> via -> right: left.left_column = via.via_left_column and
    # via.via_right_column = right.right_column. ``via_type_column``/``via_type_value``
    # carry the discriminator that splits one associative table into several edge types, so
    # the MV holds exactly the rows of that one type and may only serve a query carrying the
    # same predicate. The junction's remaining columns are the edge's own attributes and are
    # materialized alongside, prefixed "{via_table}__{col}" like any other right-side column.
    via_table: str | None = None
    via_left_column: str | None = None
    via_right_column: str | None = None
    via_type_column: str | None = None
    via_type_value: str | None = None

    def __post_init__(self) -> None:
        via_keys = (self.via_left_column, self.via_right_column)
        if self.via_table and not all(via_keys):
            raise ValueError("JoinPattern: via_table requires via_left_column and via_right_column")
        if not self.via_table and (any(via_keys) or self.via_type_column):
            raise ValueError("JoinPattern: via_* columns require via_table")
        if bool(self.via_type_column) != bool(self.via_type_value):
            raise ValueError(
                "JoinPattern: via_type_column and via_type_value are declared together"
            )

    @property
    def is_junction(self) -> bool:  # REQ-1586
        return self.via_table is not None


@dataclass(frozen=True)
class SDLConfig:  # REQ-653
    """Configuration for exposing an MV in the GraphQL SDL."""

    domain_id: str
    columns: list[dict] | None = None  # [{name, visible_to: [roles]}]


@dataclass(frozen=True)
class TableIdentity:  # REQ-939
    """A registered table by its identity — the source it is registered on, its schema and its
    name. Two sources may both hold a ``schema.table``; this names exactly one."""

    source_id: str
    schema_name: str
    table_name: str

    @property
    def label(self) -> str:
        return f"{self.source_id}/{self.schema_name}.{self.table_name}"


def stored_table(catalog: str, schema: str, table: str, *, catalog_qualified: bool) -> exp.Table:
    """:func:`stored_table_ref` as a table node, each part a quoted identifier (REQ-913)."""
    return exp.Table(
        this=exp.to_identifier(table, quoted=True),
        db=exp.to_identifier(schema, quoted=True),
        catalog=exp.to_identifier(catalog, quoted=True) if catalog_qualified else None,
    )


def stored_table_ref(catalog: str, schema: str, table: str, *, catalog_qualified: bool) -> str:
    """A view's stored table as an engine names it: ``"catalog"."schema"."table"``, or, on an
    engine with no catalog in its SQL (REQ-1730), ``"schema"."table"`` in its own database --
    which the engine route's catalog check and the catalog fold then leave as it is."""
    if not catalog_qualified:
        return f'"{schema}"."{table}"'
    return f'"{catalog}"."{schema}"."{table}"'


@dataclass
class MVDefinition:  # REQ-133, REQ-135, REQ-158, REQ-160, REQ-199, REQ-234, REQ-235
    """A materialized view definition."""

    id: str
    source_tables: list[str]  # table names referenced
    target_catalog: str
    target_schema: str
    target_table: str | None = None  # auto-generated if not specified
    # REQ-1730: whether the engine the view is stored in names a catalog in its SQL. One that
    # does not (PostgreSQL) stores it in its own database, and its reference carries no catalog
    # (:meth:`stored_ref`); ``target_catalog`` still names that store.
    target_catalog_qualified: bool = True
    # REQ-939: a join-pattern view's inputs (it has no SQL), bound to registered tables when the
    # view is declared — so another source registering the same name later does not change what
    # it reads. One per ``source_tables`` entry; empty for a view with SQL.
    inputs: list[TableIdentity] = field(default_factory=list)
    tenant_id: str | None = None  # when set, Iceberg schema = f"{tenant_id}_mv"
    refresh_interval: int = 300  # seconds
    enabled: bool = True

    # Mode 1: Join-pattern (transparent optimization)
    join_pattern: JoinPattern | None = None

    # Mode 2: Custom SQL (optionally exposed in SDL)
    sql: str | None = None
    # REQ-1921/1922: the view's SQL as defined, in the model's terms — ``sql`` is lowered to a
    # physical plan in place at schema rebuild. Where the platform declares regions a build governs
    # this through the one pipeline (``mv.governed_build``); set wherever ``sql`` is set from a
    # definition.
    semantic_sql: str | None = None
    # REQ-1921: the org region the view names, None for none. One that names a region is built,
    # refreshed and kept only by that region (``replica_converge.builds_here``); other regions
    # read that copy where it is kept. One naming none is built by every region into its own.
    region: str | None = None
    # REQ-1918: the registered view (its table name) this is the build of, set where a view's
    # build is registered; None for a materialized view declared on its own. A rebuild unregisters
    # a build whose view is deleted or no longer materialized, by this and never by the id.
    view_table: str | None = None
    # The schema that view is registered under: with ``view_table`` its identity (:attr:`view`).
    # Two domains may each hold a view of one name, and a Class shares the name of a table
    # grounded in it (REQ-2163); set and None with ``view_table``.
    view_schema: str | None = None
    # REQ-2281 (amended 2026-12-01): the entity view this is the build of, as (kind, key) -- an
    # entity's hub or values view, a domain's link or edge view (``entities.served``); None for
    # every other view. Its build is the entity build (``entities.views.build``), never its SQL:
    # its definition names only its inputs.
    entity_view: tuple[str, str] | None = None
    # The registered tables (bare names) a SQL-defined view reads, from its SEMANTIC SQL — taken
    # before ``sql`` is lowered to physical. A write to any of them marks the view stale
    # (registry.mark_stale); ``source_tables`` stays what the event graph is built from.
    read_tables: frozenset[str] = frozenset()
    expose_in_sdl: bool = False
    sdl_config: SDLConfig | None = None

    # Consistency tier (REQ-879, ADR 0001): "shared" = one coordinated copy in the
    # materialization store (snapshot-consistent; engages the refresh-coordination
    # catalog). "distributed" = per-instance materialization (eventually consistent —
    # requires a deterministic view AND a source that quiesces within a refresh cycle;
    # never converges for a never-settling high-churn source).
    consistency: str = "shared"

    # Lifecycle guards
    max_rows: int = 1_000_000
    orphan_grace_period: int = 86400  # 24h in seconds

    # REQ-881: refresh-time freshness gate. "ttl" (default) rebuilds every refresh_interval;
    # "probe" re-checks every loop ignoring TTL; "ttl_probe" probes only after the TTL floor.
    # For probe/ttl_probe, refresh skips the (expensive) rebuild when every source reports an
    # unchanged input token vs last_input_token (REQ-862 signals). Single-instance today; the
    # authoritative shared token store is REQ-879.
    freshness_mode: str = "ttl"

    # REQ-963 live-MV debounce (event-loop path). quiet<=0 → recompute-to-current fires immediately
    # (real-time). Otherwise a burst of upstream fan-ins collapses into one recompute at
    # min(last_change+quiet, first_change+max_delay); max_delay is the mandatory staleness-SLA cap.
    debounce_quiet: float = 0.0
    debounce_max_delay: float | None = None

    # REQ-961/962/1168: PERIODIC calendar trigger (the snapshot schedule). ``calendar`` names a
    # registered calendar; ``grain`` is a nesting grain ("daily".."annual") OR an nth-weekday
    # recurrence spec ("3WE" = 3rd Wednesday, "LFR" = last Friday). Declaring a calendar makes the MV
    # periodic (calendar-boundary trigger) — mutually exclusive with live debounce. ``allowed_lateness``
    # (seconds) extends the claim deadline past window.end; ``expected_events`` is the preflight
    # freshness contract (inputs fresh-through window.end; None = all SQL-lineage inputs);
    # ``business_day_grain`` gates window existence on the calendar's business days. All-None = not
    # periodic (the NRT/live default).
    calendar: str | None = None
    grain: str | None = None
    allowed_lateness: float = 0.0
    expected_events: list[str] | None = None
    business_day_grain: bool = False

    # REQ-965: the TWO independent operator-declared MV outcomes.
    #  - persist: how the recompute is applied to the MV's OWN store table (replace/append/upsert).
    #  - emit: the SET of downstream event shapes this MV may emit (subset of replace/append/delta);
    #    None keeps the default single-shape fan-out. Emission is demand-driven (pay-per-consumer).
    #  - consumes: which upstream shapes THIS MV subscribes to (drives a producer's demand routing);
    #    default {replace} = recompute-on-any-input-change.
    # REQ-970: primary_key is the operator-declared PK for the derived table (required for
    # persist=upsert / emit=delta when not inferable from a GROUP BY).
    persist: str = "replace"
    emit: list[str] | None = None
    consumes: list[str] = field(default_factory=lambda: ["replace"])
    primary_key: list[str] = field(default_factory=list)

    # REQ-969 (MAY): incremental maintenance — apply upstream deltas to prior landed state instead of
    # a full recompute. Operator-declared per MV; feasible only for an incrementalizable SQL shape
    # with a PK (a declared-but-infeasible incremental MV is an explicit error, never a silent full
    # recompute). Default False = recompute-to-current (the REQ-966 NRT baseline).
    incremental: bool = False
    # REQ-2249: seconds between whole rebuilds of a view kept by its code resolver's @change
    # function (required while it is kept incrementally); None = no clock.
    rebuild_every: int | None = None

    # REQ-1162: append-only bitemporal materialization. When set, each refresh APPENDS (never
    # UPDATEs) either the whole fresh dataset (snapshot mode) or engine-computed changes (delta
    # mode); "as-of" history is derived at read time from the immutable append log. Supersedes the
    # persist axis for this MV (replace/append/upsert do not apply). None = ordinary materialization.
    bitemporal: BitemporalSpec | None = None

    # REQ-957: the optional user preprocess hook, as inline Python source defining
    # preprocess(rows, ctx) -> rows. Run after the MV SQL and before land. None = identity.
    # Purity-checked at registration and compiled to a callable at boot (provisa.mv.preprocess).
    preprocess: str | None = None
    # REQ-2133: the registered view table this build is of (None for a configured or automatic
    # view, which is no table), its data products (REQ-1634: any number), and its Hold on failing checks option: a built-in
    # preflight that holds a refresh while a checker scanning one of its nearest physical inputs
    # failed its latest run, combined with ``preprocess`` (both must continue).
    table_id: int | None = None
    product_ids: list[str] = field(default_factory=list)
    hold_on_failing_checks: bool = False

    # REQ-877 (MAY): opt-in per-MV ROW-LEVEL delta capture. Off by default (the hash/diff path is the
    # expensive case). When on, each refresh that changed rows appends insert/update/delete events to
    # the store's mv_delta_ledger (store-independent, never stamped on the target). delta_key is the
    # row identity the diff is computed on (REQUIRED when capture is on — no identity ⇒ no delta, fail
    # loud). delta_exclude_columns are columns EXCLUDED from the row hash (e.g. volatile updated_at) so
    # a change to only an ignored column is not reported as a row change. REQ-878 point-in-time
    # reconstruction folds this ledger to rebuild the view as-of a refresh version (both directions).
    capture_row_deltas: bool = False
    delta_key: list[str] = field(default_factory=list)
    delta_exclude_columns: list[str] = field(default_factory=list)

    # Runtime state
    status: MVStatus = MVStatus.STALE
    last_refresh_at: float | None = None
    # REQ-1920: when the build its stored rows are from completed; ``last_refresh_at`` moves on when
    # a check finds its inputs unchanged.
    built_at: float | None = None
    row_count: int | None = None
    last_error: str | None = None
    last_input_token: str | None = None  # REQ-881: source version token at last materialization
    # This view's definition down through every view it reads, as the last model build gives it
    # (app_rebuild.lower_view_sql): part of :attr:`definition`.
    through: str | None = None
    # REQ-1914: the sources it reads, by id, and the digest of their versions (``sources_digest``),
    # as the last model build gives them (app_rebuild._restate_definitions): part of
    # :attr:`definition`.
    read_sources: frozenset[str] = frozenset()
    sources_at: str | None = None
    # The definition its stored rows were built from; None when this process has not built them.
    built: Definition | None = None
    # The version of the definition its stored rows were built from as its region's record gives it
    # (``mv_build_state``), when that is not the view's now: what this process did not build.
    recorded: str | None = None
    # The definition its stored rows are known to be of, learned since the view was last defined
    # otherwise: from the build that ended here, or the region's record (view_rebuild.settle).
    settled: Definition | None = None
    # REQ-2131: the kept input columns its stored table holds, as read from the table, with the
    # (last_refresh_at, rules generation) they were read for (transform_view_rules).
    stored_rule_inputs: tuple[tuple[float | None, int], frozenset[str]] | None = None
    # REQ-826: whether each float column asked about of its stored rows holds NaN or an infinity,
    # with the ``last_refresh_at`` of the rows that were read (``mv.exactness``).
    special_floats: tuple[float | None, dict[str, bool]] | None = None
    # REQ-913: ``sql`` as a tree (:attr:`tree`): the physical plan schema rebuild lowers the view
    # to, kept as it was built (:meth:`lower`). Cleared whenever ``sql`` is set.
    _tree: exp.Expr | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.target_table is None:
            self.target_table = f"mv_{self.id.replace('-', '_')}"
        if self.tenant_id is not None:
            self.target_schema = f"{self.tenant_id}_mv"

    def __setattr__(self, name: str, value: object) -> None:  # object-ok: any field's value
        global _definitions
        super().__setattr__(name, value)
        if name == "sql":
            # REQ-913: a tree is of the SQL it was built as; SQL set as text is read anew.
            super().__setattr__("_tree", None)
        # After the change: a reader that takes the generation first sees the change it names.
        _definitions = next(_GENERATIONS)
        model_epochs.moved()  # REQ-2404

    @property
    def view(self) -> str | None:
        """The view this is the build of, by its key in the view map (``schema.name``); None for a
        materialized view declared on its own. A build answers that view and no other."""
        if self.view_table is None or self.view_schema is None:
            return None
        from provisa.compiler.view_expand import view_key

        return view_key(self.view_schema, self.view_table)

    @property
    def name(self) -> str:
        """What a record calls it (REQ-1920): its view's key, or its own id when it was declared
        on its own."""
        return self.id if self.view is None else self.view

    def holds(self, view: str, semantic_sql: str) -> bool:
        """Whether the rows stored here were built for ``view`` as ``semantic_sql`` defines it."""
        return (
            self.view == view
            and self.semantic_sql is not None
            and _definition(self.semantic_sql) == _definition(semantic_sql)
        )

    @property
    def definition(self) -> Definition:
        """The view's definition as it is now: what rows built from it are fresh for."""
        sql = None if self.semantic_sql is None else _definition(self.semantic_sql)
        return Definition(self.view, sql, self.through, self.sources_at)

    @property
    def built_for_another(self) -> bool:
        """Whether the rows stored here are known to be of another definition than the view's."""
        return self.holds_another(self.definition)

    def holds_another(self, now: Definition) -> bool:
        """Whether the rows stored here are known to be of another definition than ``now``."""
        if self.built is not None:
            return self.built != now
        return self.recorded is not None and self.recorded != now.version

    @property
    def holds_its_own(self) -> bool:
        """Whether the rows stored here are known to be of the view as it is defined now. Neither
        this nor :attr:`built_for_another` where nothing has said what they are of."""
        return self.settled is not None and self.settled == self.definition

    @property
    def tree(self) -> exp.Expr:  # REQ-913
        """The view's SQL as a tree, the one form its readers read it in: the physical plan schema
        rebuild lowered it to (:meth:`lower`), as built; SQL set as text (a definition being
        registered, a rewrite) is read once, on first use. Read only: a reader that changes it
        copies it first."""
        if self.sql is None:
            raise ValueError(
                f"materialized view {self.id!r} has no SQL: a join-pattern view has no tree"
            )
        if self._tree is None:
            from provisa.compiler.view_expand import parsed_view

            super().__setattr__("_tree", parsed_view(self.sql))
        assert self._tree is not None
        return self._tree

    def lower(self, tree: exp.Expr) -> None:  # REQ-913
        """Set the view's SQL to ``tree``, the physical plan schema rebuild lowered it to, keeping
        the tree as its readers' form of it (:attr:`tree`)."""
        self.sql = tree.sql(dialect="postgres")
        super().__setattr__("_tree", tree)

    def stored_table(self) -> exp.Table:
        """The table the view is stored in, as the engine names it (:meth:`stored_ref`), as a
        table node: each part a quoted identifier."""
        assert self.target_table is not None  # set by __post_init__
        return store_table(
            self.target_catalog,
            self.target_schema,
            self.target_table,
            catalog_qualified=self.target_catalog_qualified,
        )

    def stored_ref(self) -> str:
        """The table the view is stored in, as the engine names it."""
        assert self.target_table is not None  # set by __post_init__
        return stored_table_ref(
            self.target_catalog,
            self.target_schema,
            self.target_table,
            catalog_qualified=self.target_catalog_qualified,
        )

    @property
    def is_fresh(self) -> bool:  # REQ-483
        return self.status == MVStatus.FRESH

    def freshness_subject(self):  # REQ-859
        """This MV's refresh state as a FreshnessSubject for the unified predicate."""
        from provisa.freshness.adapters import StateSubject

        return StateSubject(refreshed_at=self.last_refresh_at, ok=self.last_error is None)

    def is_fresh_at(self, now: float) -> bool:
        """TTL-aware freshness (REQ-199).

        An MV is serveable only when its status is FRESH and its last refresh is within
        ``refresh_interval`` (its TTL). A FRESH MV whose TTL has elapsed is treated as stale
        so the query falls back to the live source rather than serving expired data. The TTL
        decision is delegated to the shared freshness module (REQ-859); the FRESH-status gate
        stays here as the orthogonal lifecycle guard.
        """
        if self.status != MVStatus.FRESH:
            return False
        from provisa.freshness import Ttl, evaluate

        return evaluate(self.freshness_subject(), Ttl(self.refresh_interval), now).is_fresh

    @property
    def is_join_pattern(self) -> bool:  # REQ-653
        return self.join_pattern is not None

    @property
    def is_custom_sql(self) -> bool:
        return self.sql is not None
