# Copyright (c) 2026 Kenneth Stott
# Canary: f0ee5c0d-42e9-4613-b23e-479c1d748b40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Engine-agnostic, APPEND-ONLY bitemporal materialization for MVs (REQ-1162).

Time travel is a simple idea — keep every version of a row instead of overwriting it — but
engines realize it with very different efficiency. This module expresses the idea ONCE, as
ordinary SQL the underlying engine runs, so the same MV definition works on any materializing
backend.

TWO HARD RULES shape the design:

1. PURE APPEND — never an UPDATE and never a DELETE-of-history. A version, once written, is
   immutable. "Which version was in effect at time T" is DERIVED at read time, never stamped by
   mutating an earlier row. This keeps materialization to the one write every engine does cheaply
   (INSERT ... SELECT) and makes the store an immutable log.

2. EXACTLY TWO WRITE CHOICES per refresh:
     - SNAPSHOT — append the COMPLETE fresh dataset, stamped with this refresh's system time.
       No diff at all. History is the sequence of whole snapshots; a delete is simply a key's
       absence from a later snapshot. Simple and universal; storage grows by full size per refresh.
     - DELTA — append ONLY what changed since the current reconstructed state: new/changed rows as
       upserts, disappeared keys as tombstones. The DELTA IS COMPUTED BY THE ENGINE (anti-joins in
       an INSERT ... SELECT), never folded in Provisa. Smaller storage; needs an entity key.

SYSTEM time (transaction time — when Provisa recorded it) is Provisa-managed via one append stamp.
VALID time (business time — when a fact is true) is the clock reads travel on (REQ-1163 as amended
2026-10-20, REQ-2064, REQ-2109): the view's own column holding it -- the ``valid_time`` it declares,
or for a view that inherits its versions from the one versioned table it groups
(:mod:`provisa.mv.bitemporal_inherit`), its output column that is that table's valid time
unchanged. A read answers, per key, the latest recorded version among those valid at or before a
point, or every version valid within a range. The RECORDED clock is a second axis (as recorded):
the view's declared ``recorded_time`` column, else the append stamp.

Efficiency varies by engine — a MERGE/UPDATE store could maintain fewer rows, an Iceberg store
could lean on native snapshots — which is exactly why the strategy is DECLARED, not hardcoded.
The append-only path here is the portable floor that is correct on every engine.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

import sqlglot.expressions as exp

from provisa.mv.store_sql import beneath_head

# The two write choices (REQ-1162).
MODE_SNAPSHOT = "snapshot"
MODE_DELTA = "delta"
MODES = frozenset({MODE_SNAPSHOT, MODE_DELTA})

_OP_UPSERT = "upsert"
_OP_DELETE = "delete"
#: REQ-2109: the managed column an inherited view's every appended row carries -- the latest
#: recorded time of its input that append read. Its maximum over the log is the view's watermark,
#: so the watermark advances only with an append that commits and survives a restart.
WATERMARK_COLUMN = "sys_input_recorded"


@dataclass(frozen=True)
class InheritedInput:
    """REQ-2109: the one versioned table a view inherits its versions from: its reference as the
    view's SQL spells it (its name parts, catalog and schema where the SQL gives them), and its
    own valid and recorded time columns."""

    ref: tuple[str, ...]
    valid_time: str
    recorded_time: str


@dataclass(frozen=True)
class BitemporalSpec:
    """How an MV keeps history. ``key`` is the business identity a version belongs to.
    ``mode`` is snapshot vs delta. ``system_column`` is the Provisa-managed append stamp.
    ``op_column`` (delta only) marks upsert vs tombstone. The valid-time columns, when named,
    are supplied by the view SELECT and only preserved/queried here."""

    key: tuple[str, ...]
    mode: str = MODE_SNAPSHOT
    # REQ-1163: the view's column holding the source's own change time -- the clock of its reads.
    source_column: str | None = None
    system_column: str = "sys_recorded_at"
    op_column: str = "sys_op"
    valid_from: str | None = None
    valid_to: str | None = None
    # REQ-2109: the view's column holding its valid time -- the clock its reads travel on.
    valid_column: str | None = None
    # REQ-2109: set when the view inherits its versions from one versioned table (no declaration).
    inherited: InheritedInput | None = None
    # REQ-2109: set on the log Provisa keeps of a table updated in place (bitemporal_capture):
    # each capture reads the rows recorded since the latest recorded time the log holds.
    captures: bool = False
    # The view's declared columns: what a snapshot view's read compares to tell a row recorded
    # again unchanged from a correction (the read columns and system columns are left out).
    columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(
                f"invalid bitemporal mode {self.mode!r}; expected one of {sorted(MODES)}"
            )
        if self.mode == MODE_DELTA and not self.key:
            raise ValueError("delta bitemporal mode requires an entity key (no key ⇒ no delta)")
        if self.inherited is not None and not (self.is_delta and self.valid_column):
            raise ValueError("an inherited bitemporal view appends deltas on its valid column")
        if self.captures and not (self.is_delta and self.source_column and self.valid_column):
            raise ValueError(
                "a table's version log appends deltas on its valid and recorded time columns"
            )
        managed = [
            self.system_column,
            *([self.op_column] if self.mode == MODE_DELTA else []),
            *([self.watermark_column] if self.watermark_column else []),
        ]
        valid = [c for c in (self.valid_from, self.valid_to, self.source_column) if c]
        allcols = managed + valid
        if len(set(allcols)) != len(allcols):
            raise ValueError(f"bitemporal column names must be distinct: {allcols}")

    @property
    def is_delta(self) -> bool:
        return self.mode == MODE_DELTA

    @property
    def watermark_column(self) -> str | None:
        """The managed watermark column (REQ-2109): an inherited view's only."""
        return WATERMARK_COLUMN if self.inherited is not None else None

    @property
    def recorded_clock(self) -> str:
        """The column an as-recorded read cuts the log on: the declared recorded time, else the
        append stamp."""
        return self.source_column or self.system_column


# -- the writes to the append log, as trees (REQ-913) --------------------------------------------
# Each writer builds its statement over the build's physical tree (``view_build_sql``) and the
# log's table node; the caller writes it once, in the dialect of what runs it. A routines head at
# the root of the build's tree stays ahead of the SELECT that reads it (``store_sql.beneath_head``).


def _match(cols: list[str], left: str, right: str) -> exp.Expr:
    """Each of ``cols`` equal, NULL equal to NULL, between the aliases ``left`` and ``right``: the
    dialect writes its own null-safe equality (``<=>`` in MySQL, ``IS NOT DISTINCT FROM``
    elsewhere)."""
    return exp.and_(*(exp.NullSafeEQ(this=_col(c, left), expression=_col(c, right)) for c in cols))


def _relation(query: exp.Expr, alias: str) -> exp.Subquery:
    """``(query) alias``."""
    return exp.Subquery(this=query, alias=exp.TableAlias(this=exp.to_identifier(alias)))


def system_columns_ddl(spec: BitemporalSpec) -> list[tuple[str, str]]:
    """The Provisa-managed columns to add to the landed table, as (name, sql_type) pairs."""
    cols = [(spec.system_column, "TIMESTAMP")]
    if spec.is_delta:
        cols.append((spec.op_column, "VARCHAR"))
    if spec.watermark_column:
        cols.append((spec.watermark_column, "TIMESTAMP"))
    return cols


def _watermark(spec: BitemporalSpec, watermark: exp.Expr | None) -> exp.Expr | None:
    """The watermark stamp an inherited view's append carries; None for any other view. An
    inherited view's append without one is a defect, refused."""
    if spec.watermark_column is None:
        return None
    if watermark is None:
        raise ValueError("an inherited bitemporal view's append carries its input's watermark")
    return exp.cast(watermark.copy(), exp.DataType.Type.TIMESTAMP)


def create_tree(
    target: exp.Table,
    select: exp.Expr,
    spec: BitemporalSpec,
    now_ts: exp.Expr,
    watermark: exp.Expr | None = None,
) -> exp.Create:
    """First materialization: append the whole fresh dataset as the initial state (both modes).
    ``watermark`` is an inherited view's watermark stamp (REQ-2109)."""
    stamp: list[exp.Expr] = [_named(now_ts.copy(), spec.system_column, quoted=True)]
    if spec.is_delta:
        stamp.append(_named(exp.Literal.string(_OP_UPSERT), spec.op_column, quoted=True))
    wm = _watermark(spec, watermark)
    if wm is not None:
        stamp.append(_named(wm, WATERMARK_COLUMN, quoted=True))
    return exp.Create(
        this=target.copy(),
        kind="TABLE",
        expression=beneath_head(
            select, lambda s: exp.select(_all("_s"), *stamp).from_(_relation(s, "_s"))
        ),
    )


def append_trees(
    target: exp.Table,
    select: exp.Expr,
    spec: BitemporalSpec,
    business_cols: list[str],
    now_ts: exp.Expr,
    *,
    watermark: exp.Expr | None = None,
    scope: exp.Expr | None = None,
) -> list[exp.Insert]:
    """Ordered APPEND-ONLY statements advancing the versioned table by one refresh.

    Snapshot: one INSERT of the whole fresh dataset. Delta: one INSERT of upsert rows (fresh rows
    with no identical currently-effective row — the engine computes this via anti-join) and one
    INSERT of tombstones (currently-effective keys absent from the fresh set). No UPDATE, no DELETE.

    REQ-2109, an inherited view: ``watermark`` stamps its upserts; ``scope`` (a condition on the
    current state, alias ``c``) confines its tombstones to the valid dates the refresh rebuilt,
    since the fresh set holds only those.
    """
    if not spec.is_delta:
        return [_append_snapshot(target, select, spec, business_cols, now_ts)]
    return _append_delta(target, select, spec, business_cols, now_ts, watermark, scope)


def _append_snapshot(
    target: exp.Table,
    select: exp.Expr,
    spec: BitemporalSpec,
    business_cols: list[str],
    now_ts: exp.Expr,
) -> exp.Insert:
    return exp.Insert(
        this=_into(target, [*business_cols, spec.system_column]),
        expression=beneath_head(
            select,
            lambda s: exp.select(*(_col(c, "f") for c in business_cols), now_ts.copy()).from_(
                _relation(s, "f")
            ),
        ),
    )


def _into(target: exp.Table, columns: list[str]) -> exp.Schema:
    """``target (columns)``, each column a quoted identifier."""
    return exp.Schema(
        this=target.copy(), expressions=[exp.to_identifier(c, quoted=True) for c in columns]
    )


def _absent(relation: exp.Expr, alias: str, match: exp.Expr) -> exp.Expr:
    """``NOT EXISTS (SELECT 1 FROM relation alias WHERE match)``."""
    probe = exp.select(_int(1)).from_(_relation(relation, alias)).where(match)
    return exp.not_(exp.Exists(this=probe))


def _append_delta(
    target: exp.Table,
    select: exp.Expr,
    spec: BitemporalSpec,
    business_cols: list[str],
    now_ts: exp.Expr,
    watermark: exp.Expr | None = None,
    scope: exp.Expr | None = None,
) -> list[exp.Insert]:
    wm = _watermark(spec, watermark)
    # REQ-2109: an inherited view's watermark is carried by its upserts alone, appended last: a
    # failed upsert leaves the watermark where it was, so the next refresh reads the same changes
    # again; a tombstone carries none (NULL).
    wm_cols = [WATERMARK_COLUMN] if wm is not None else []

    # Upserts: fresh rows not identical to any currently-effective row (new keys + changed rows).
    def _upserts(s: exp.Expr) -> exp.Select:
        current = current_state(target, spec, business_cols)  # the engine reconstructs "now"
        return (
            exp.select(
                *(_col(c, "f") for c in business_cols),
                now_ts.copy(),
                exp.Literal.string(_OP_UPSERT),
                *([wm.copy()] if wm is not None else []),
            )
            .from_(_relation(s, "f"))
            .where(_absent(current, "c", _match(business_cols, "c", "f")))
        )

    upserts = exp.Insert(
        this=_into(target, [*business_cols, spec.system_column, spec.op_column, *wm_cols]),
        expression=beneath_head(select, _upserts),
    )

    # Tombstones: currently-effective keys with no matching fresh row. Key columns carried, the
    # rest NULL (a tombstone records identity, not attributes); op = delete.
    key = list(spec.key)
    non_key = [c for c in business_cols if c not in spec.key]

    def _tombstones(s: exp.Expr) -> exp.Select:
        current = current_state(target, spec, business_cols)
        gone = _absent(s, "f", _match(key, "c", "f"))
        # Bare NULL (not CAST): the INSERT's target column already types it. An explicit cast to
        # a filler type is rejected by strict engines — Postgres won't assign varchar to an int
        # column.
        return (
            exp.select(
                *(_col(c, "c") for c in key),
                *(_named(exp.Null(), c, quoted=True) for c in non_key),
                now_ts.copy(),
                exp.Literal.string(_OP_DELETE),
            )
            .from_(_relation(current, "c"))
            .where(exp.and_(exp.paren(scope.copy()), gone) if scope is not None else gone)
        )

    tombstones = exp.Insert(
        this=_into(target, [*key, *non_key, spec.system_column, spec.op_column]),
        expression=beneath_head(select, _tombstones),
    )
    if wm is not None:
        return [tombstones, upserts]
    return [upserts, tombstones]


def current_state(target: exp.Expr, spec: BitemporalSpec, business_cols: list[str]) -> exp.Select:
    """A SELECT of the business columns as CURRENTLY effective (system-time now), engine-computed.

    Snapshot: the rows of the latest appended batch (max system stamp). Delta: the latest version
    per key (window over system stamp), excluding tombstones."""
    return reconstruct_as_of(target, spec, business_cols, None)


def reconstruct_as_of(
    target: exp.Expr, spec: BitemporalSpec, business_cols: list[str], ts: exp.Expr | None
) -> exp.Select:
    """A SELECT of the business columns as effective at system time ``ts`` (None ⇒ now).
    ``target`` is the log as a relation: its table node, or a table function reading it.

    Reconstruction is READ-ONLY and derives the effective set from the immutable append log — no
    stored ``system_to``, no UPDATE ever having run."""
    cols = [_col(c) for c in business_cols]
    sys = spec.system_column

    def _upto(query: exp.Select) -> exp.Select:
        return query if ts is None else query.where(exp.LTE(this=_col(sys), expression=ts.copy()))

    if not spec.is_delta:
        # Latest whole snapshot at-or-before ts: the batch whose stamp is the max ≤ ts.
        max_batch = _upto(exp.select(exp.Max(this=_col(sys))).from_(target.copy()))
        return (
            exp.select(*cols)
            .from_(target.copy())
            .where(exp.EQ(this=_col(sys), expression=exp.Subquery(this=max_batch)))
        )

    # Delta: newest version per key ≤ ts, dropping tombstones.
    op = spec.op_column
    rank = _over(exp.RowNumber(), [_col(c) for c in spec.key], [(_col(sys), True)])
    ranked = _upto(exp.select(*cols, _col(op), _named(rank, "_rn")).from_(target.copy()))
    return (
        exp.select(*(_col(c) for c in business_cols))
        .from_(_relation(ranked, "_v"))
        .where(
            exp.and_(
                exp.EQ(this=_own("_rn", "_v"), expression=_int(1)),
                exp.NEQ(this=_col(op, "_v"), expression=exp.Literal.string(_OP_DELETE)),
            )
        )
    )


#: REQ-2064: the columns every read of a bitemporal view answers beside its own: the version's
#: valid time, the valid time of its key's next version (NULL for the last), and when Provisa
#: recorded it.
SOURCE_FROM = "source_from"
SOURCE_TO = "source_to"
RECORDED_AT = "recorded_at"
READ_COLUMNS = (SOURCE_FROM, SOURCE_TO, RECORDED_AT)
_READ_DESCRIPTIONS = {
    SOURCE_FROM: "When this version took effect",
    SOURCE_TO: "When the next version took effect; empty while this one is in force",
    RECORDED_AT: "When Provisa recorded this version",
}


def describe_read_column(name: str) -> str:
    """What the read column ``name`` (one of ``READ_COLUMNS``) answers."""
    return _READ_DESCRIPTIONS[name]


def declared_spec(
    business_key: list[str], valid_time: str, recorded_time: str, columns: list[str]
) -> BitemporalSpec:
    """REQ-2109: how a view declaring business_key, valid_time and recorded_time keeps its
    versions. Provisa picks the mechanism: each refresh appends what changed (delta) keyed on the
    business key; its reads travel on the valid time and are cut as recorded on the recorded
    time."""
    return BitemporalSpec(
        key=tuple(business_key),
        mode=MODE_DELTA,
        source_column=recorded_time,
        valid_column=valid_time,
        columns=tuple(columns),
    )


def masks_of_time(masks: Iterable[dict]) -> list[dict]:
    """The mask list of a time read from a column with the list ``masks``: a truncation applies as
    it is; any other mask is made for that column's own values and leaves the time completely
    masked."""
    whole = {"type": "constant", "value": None}
    return [
        entry
        if entry.get("mask") is None or entry["mask"]["type"] == "truncate"
        else {**entry, "mask": whole}
        for entry in masks
    ]


def with_read_columns(
    columns: list[dict], valid_time: str | None, recorded_time: str | None
) -> list[dict]:
    """A bitemporal view's columns (as a config or a save gives them: ``name``, ``visible_to`` and
    ``masks`` each) with the three read columns it answers (REQ-2064) appended where missing, each
    granted and masked as the column it is read from: the view's valid time, or its recorded
    time."""
    held = {c["name"]: c for c in columns}
    out = list(columns)
    for name in READ_COLUMNS:
        clock = held.get(recorded_time if name == RECORDED_AT else valid_time)
        if name in held or clock is None or clock.get("visible_to") is None:
            continue
        masks = masks_of_time(clock.get("masks") or [])
        out.append(
            {
                "name": name,
                "data_type": "timestamp",
                "visible_to": list(clock["visible_to"]),
                "description": _READ_DESCRIPTIONS[name],
                **({"masks": masks} if masks else {}),
            }
        )
    return out


_TS_FMT = "%Y-%m-%d %H:%M:%S.%f"
#: A literal system_ts_literal writes, and nothing else: the canonical form an as-of travels in.
_LITERAL = re.compile(r"TIMESTAMP '(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6})'")


def system_ts_literal(instant: datetime) -> str:
    """A SAFE SQL TIMESTAMP literal for a Provisa-managed append stamp (REQ-1162), fixed-format so
    there is no injection surface; also the canonical form of an as-of's times (:meth:`AsOf.key`).

    When the stamp is a CALENDAR BOUNDARY (``window.end``) rather than wall-clock, the appended
    snapshot is DETERMINISTIC and addressable AS-OF that window — the basis for calendar-addressed
    time travel (REQ-1166/1167): a period sealed at its boundary is reproducible and a read as-of the
    boundary returns exactly that period's dataset."""
    return f"TIMESTAMP '{instant.strftime(_TS_FMT)}'"


def timestamp_node(instant: datetime) -> exp.Expr:
    """``instant`` as a TIMESTAMP literal node, at the microsecond precision of its canonical
    form (:func:`system_ts_literal`)."""
    return exp.cast(exp.Literal.string(instant.strftime(_TS_FMT)), exp.DataType.Type.TIMESTAMP)


def _instant(value: str) -> datetime:
    """An ISO 8601 time as the instant an as-of names: its wall-clock reading, any offset dropped
    as its canonical form drops it. Raises on anything malformed."""
    return datetime.fromisoformat(value.strip()).replace(tzinfo=None)


@dataclass(frozen=True)
class AsOf:
    """A request's time travel (REQ-1163 as amended 2026-10-20, REQ-2064), as validated instants;
    a read takes each as a TIMESTAMP literal node (:func:`timestamp_node`).

    On the view's valid time: a point (``end`` None) answers, of each key's versions valid at or
    before it, the latest recorded; a range ``[start, end)`` answers every version whose valid
    time falls in it; neither (``start`` None) the latest version of each key. ``recorded``, when
    given, is a second axis: the log as it was recorded then, every version recorded later left
    out first -- so a correction recorded since does not change what is answered about the
    past."""

    start: datetime | None
    end: datetime | None = None
    recorded: datetime | None = None

    @property
    def is_range(self) -> bool:
        return self.end is not None

    @property
    def start_node(self) -> exp.Expr | None:
        return None if self.start is None else timestamp_node(self.start)

    @property
    def end_node(self) -> exp.Expr | None:
        return None if self.end is None else timestamp_node(self.end)

    @property
    def recorded_node(self) -> exp.Expr | None:
        return None if self.recorded is None else timestamp_node(self.recorded)

    def key(self) -> str:
        """Its canonical form, the one a request's as-of travels the pipeline in -- its cache
        keys, its kept statements, its record -- turned back by :meth:`from_key` where it is read:
        ``<start>[/<end>]`` on the view's clock, then ``@<recorded>`` when recorded is given."""
        travel = "" if self.start is None else system_ts_literal(self.start)
        if self.end is not None:
            travel = f"{travel}/{system_ts_literal(self.end)}"
        if self.recorded is None:
            return travel
        return f"{travel}@{system_ts_literal(self.recorded)}"

    @classmethod
    def from_key(cls, key: str) -> "AsOf":
        """The as-of a canonical form names; anything else is refused."""
        travel, at, recorded = key.partition("@")
        parts = travel.split("/") if travel else []
        literals = [*parts, *([recorded] if at else [])]
        matched = [_LITERAL.fullmatch(p) for p in literals]
        if len(parts) > 2 or (not parts and not at) or not all(matched):
            raise ValueError(f"not a canonical as-of: {key!r}")
        instants = [datetime.strptime(m.group(1), _TS_FMT) for m in matched if m is not None]
        times = instants[: len(parts)]
        return cls(
            times[0] if times else None,
            times[1] if len(times) == 2 else None,
            instants[-1] if at else None,
        )


def _content_columns(spec: BitemporalSpec) -> list[str]:
    """A snapshot view's declared business columns: what tells a row recorded again unchanged
    from a new version, and what its derived tombstones are written over."""
    content = [
        c
        for c in spec.columns
        if c not in READ_COLUMNS and c not in (spec.system_column, spec.op_column)
    ]
    if not content:
        raise ValueError(
            "a snapshot bitemporal view's read names no columns: its declared columns tell a "
            "row recorded again unchanged from a correction"
        )
    return content


# -- the read over the append log, as a tree (REQ-913) -------------------------------------------
# Every name from configuration (the view's columns and the managed columns) is a quoted
# identifier node; the read's own aliases (_bl, _bt_gone ...) are plain identifiers it chose.


def _col(name: str, table: str | None = None) -> exp.Column:
    """A configured column ``name``, quoted, of the read's alias ``table`` when given."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=True),
        table=exp.to_identifier(table) if table else None,
    )


def _own(name: str, table: str | None = None) -> exp.Column:
    """One of the read's own columns ``name`` (``_bt_gone`` ...), of its alias ``table``."""
    return exp.column(name, table=table)


def _all(table: str | None = None) -> exp.Expr:
    """``*``, or ``table.*``."""
    if table is None:
        return exp.Star()
    return exp.Column(this=exp.Star(), table=exp.to_identifier(table))


def _named(node: exp.Expr, name: str, quoted: bool = False) -> exp.Expr:
    return exp.alias_(node, exp.to_identifier(name, quoted=quoted))


def _over(
    func: exp.Expr, partition: Sequence[exp.Expr], order: Sequence[tuple[exp.Expr, bool]]
) -> exp.Window:
    """``func OVER (PARTITION BY partition ORDER BY order)``; each order item (node, descending)."""
    return exp.Window(
        this=func,
        partition_by=list(partition) or None,
        order=exp.Order(expressions=[exp.Ordered(this=n, desc=d) for n, d in order]),
    )


def _int(value: int) -> exp.Expr:
    return exp.Literal.number(value)


def _batches(log: exp.Table, sys: str) -> exp.Select:
    """Each append stamp of the log once, with its batch number (``_bt_batch``)."""
    numbered = exp.select(
        _col(sys),
        _named(_over(exp.DenseRank(), [], [(_col(sys), False)]), "_bt_batch"),
    ).from_(log.copy())
    return exp.select(exp.Star()).distinct().from_(numbered.subquery("_bd"))


def _snapshot_log(log: exp.Table, spec: BitemporalSpec) -> exp.Query:
    """A snapshot view's log as versions and tombstones, as a delta view's is: of each key's
    recordings, those whose content differs from the one before it (or that follow a batch the key
    was absent from), and a tombstone at the first batch a key is absent from after one it was
    in."""
    content = _content_columns(spec)
    sys = spec.system_column

    def by_key(func: exp.Expr) -> exp.Window:
        return _over(func, [_col(c) for c in spec.key], [(_col(sys), False)])

    changed = exp.or_(
        exp.NullSafeNEQ(
            this=_own("_bt_prev", "_bn"),
            expression=exp.Sub(this=_own("_bt_batch", "_bn"), expression=_int(1)),
        ),
        *(
            exp.NullSafeNEQ(this=_col(c, "_bn"), expression=_col("_bt_lag_" + c, "_bn"))
            for c in content
        ),
    )
    lags = [_named(by_key(exp.Lag(this=_col(c))), "_bt_lag_" + c, quoted=True) for c in content]
    numbered = (
        exp.select(_all("_bl"), _own("_bt_batch", "_bb"))
        .from_(log.copy().as_("_bl"))
        .join(
            _batches(log, sys).subquery("_bb"),
            on=exp.EQ(this=_col(sys, "_bb"), expression=_col(sys, "_bl")),
        )
    )
    marked = exp.select(
        exp.Star(),
        _named(by_key(exp.Lag(this=_own("_bt_batch"))), "_bt_prev"),
        _named(by_key(exp.Lead(this=_own("_bt_batch"))), "_bt_next"),
        *lags,
    ).from_(numbered.subquery("_bm"))
    versions = (
        exp.select(
            *(_col(c, "_bn") for c in content), _col(sys, "_bn"), _named(_int(0), "_bt_gone")
        )
        .from_(marked.subquery("_bn"))
        .where(changed)
    )
    next_batch = exp.Add(this=_own("_bt_batch", "_bn"), expression=_int(1))
    tombstones = (
        exp.select(
            *(
                _col(c, "_bn") if c in spec.key else _named(exp.Null(), c, quoted=True)
                for c in content
            ),
            _col(sys, "_bx"),
            _named(_int(1), "_bt_gone"),
        )
        .from_(marked.copy().subquery("_bn"))
        .join(
            _batches(log, sys).subquery("_bx"),
            on=exp.EQ(this=_own("_bt_batch", "_bx"), expression=next_batch),
        )
        .where(exp.NullSafeNEQ(this=_own("_bt_next", "_bn"), expression=next_batch.copy()))
    )
    return exp.union(versions, tombstones, distinct=False)


def _versions(log: exp.Table, spec: BitemporalSpec, recorded: exp.Expr | None = None) -> exp.Select:
    """Every version and tombstone of the log, each with ``_bt_gone`` (1 for a tombstone) and
    ``_bt_clock`` (when it was recorded: the view's recorded clock, a tombstone's append stamp --
    a disappearance is known only when it was recorded). With ``recorded`` the log is read as it
    stood then: every row recorded later is left out first (REQ-1163, as recorded)."""
    sys = spec.system_column
    rows: exp.Query
    if spec.is_delta:
        gone = (
            exp.case()
            .when(
                exp.EQ(this=_col(spec.op_column), expression=exp.Literal.string(_OP_DELETE)),
                _int(1),
            )
            .else_(_int(0))
        )
        rows = exp.select(exp.Star(), _named(gone, "_bt_gone")).from_(log.copy().as_("_bl"))
    else:
        rows = _snapshot_log(log, spec)
    clock = (
        exp.case()
        .when(exp.EQ(this=_own("_bt_gone", "_bg"), expression=_int(1)), _col(sys, "_bg"))
        .else_(_col(spec.recorded_clock, "_bg"))
    )
    clocked = exp.select(exp.Star(), _named(clock, "_bt_clock")).from_(rows.subquery("_bg"))
    if recorded is None:
        return clocked
    return (
        exp.select(exp.Star())
        .from_(clocked.subquery("_bc"))
        .where(exp.LTE(this=_own("_bt_clock", "_bc"), expression=recorded.copy()))
    )


def view_read(log: exp.Table, spec: BitemporalSpec, as_of: AsOf | None = None) -> exp.Select:
    """A SELECT over the append log ``log`` that yields the versions a read answers, on valid time
    (REQ-1163 as amended 2026-10-20, REQ-2064, REQ-2109): the latest recorded version of each key
    (``as_of`` None), of those valid at or before a point, or every version valid within a range
    -- each with its valid time, its key's next version's and when Provisa recorded it
    (``READ_COLUMNS``). A key whose latest is a tombstone is answered by none. Used where a
    bitemporal view's read is expanded inline, as a tree (REQ-913).

    It projects ``*`` (business and system columns), because the caller inlines it as
    ``(<this>) alias`` and the outer consumer query selects columns by name."""
    sys = spec.system_column
    # A spec that names no valid column travels on when Provisa recorded each version, as it did
    # before valid time was declared (REQ-1163 as amended 2026-10-16).
    valid = sys if spec.valid_column is None else spec.valid_column
    part = [_col(c) for c in spec.key]
    versions = _versions(log, spec, as_of.recorded_node if as_of else None)
    # REQ-2064: a tombstone of a key that does not hold the valid time has none of its own -- a
    # disappearance is known only when it was recorded -- so it takes effect at its append stamp.
    effective = (
        exp.case()
        .when(
            exp.and_(
                exp.EQ(this=_own("_bt_gone", "_be"), expression=_int(1)),
                exp.Is(this=_col(valid, "_be"), expression=exp.Null()),
            ),
            _col(sys, "_be"),
        )
        .else_(_col(valid, "_be"))
    )
    timed = exp.select(exp.Star(), _named(effective, "_bt_eff")).from_(versions.subquery("_be"))
    # Each version's valid time, and the time its key's next version (or tombstone) took effect.
    following = _over(
        exp.Lead(this=_own("_bt_eff", "_bs")),
        part,
        [(_own("_bt_eff", "_bs"), False), (_col(sys, "_bs"), False)],
    )
    spans = exp.select(
        exp.Star(),
        _named(_col(valid, "_bs"), "_bt_from"),
        _named(
            exp.case().when(exp.EQ(this=_own("_bt_gone", "_bs"), expression=_int(0)), following),
            "_bt_to",
        ),
    ).from_(timed.subquery("_bs"))
    answered = [
        exp.Star(),
        _named(_own("_bt_from", "_bt"), SOURCE_FROM, quoted=True),
        _named(_own("_bt_to", "_bt"), SOURCE_TO, quoted=True),
        _named(_col(sys, "_bt"), RECORDED_AT, quoted=True),
    ]
    if as_of is not None and as_of.is_range:
        assert as_of.start_node is not None and as_of.end_node is not None  # a range has both
        return (
            exp.select(*answered)
            .from_(spans.subquery("_bt"))
            .where(
                exp.and_(
                    exp.EQ(this=_own("_bt_gone", "_bt"), expression=_int(0)),
                    exp.GTE(this=_col(valid, "_bt"), expression=as_of.start_node),
                    exp.LT(this=_col(valid, "_bt"), expression=as_of.end_node),
                )
            )
        )
    rank = _over(
        exp.RowNumber(),
        part,
        [(_col(sys, "_bp"), True), (_own("_bt_gone", "_bp"), True)],
    )
    ranked = exp.select(exp.Star(), _named(rank, "_bt_rank")).from_(spans.subquery("_bp"))
    if as_of is not None and as_of.start_node is not None:
        ranked = ranked.where(exp.LTE(this=_own("_bt_eff", "_bp"), expression=as_of.start_node))
    return (
        exp.select(*answered)
        .from_(ranked.subquery("_bt"))
        .where(
            exp.and_(
                exp.EQ(this=_own("_bt_rank", "_bt"), expression=_int(1)),
                exp.EQ(this=_own("_bt_gone", "_bt"), expression=_int(0)),
            )
        )
    )


def parse_as_of(value: str) -> AsOf:
    """Validate a request-level as-of value -- an ISO 8601 time, or a range ``start/end``
    (REQ-2064) -- into the instants an as-of holds.

    The value is never trusted raw: each part is parsed to a datetime (raising on anything
    malformed), and a read takes it as a literal node (REQ-1163)."""
    start, sep, end = value.strip().partition("/")
    if not sep:
        return AsOf(_instant(start))  # raises on bad input
    begin, finish = _instant(start), _instant(end)
    if finish <= begin:
        raise ValueError(f"the range's end {end.strip()} is not after its start {start.strip()}")
    return AsOf(begin, finish)


def parse_as_recorded(value: str) -> datetime:
    """Validate a request-level as-recorded value -- one ISO 8601 time -- into the instant it
    names (REQ-1163). A replay is of the record as it stood at one time, so a range is refused."""
    if "/" in value:
        raise ValueError(f"as recorded is a point in time, not a range: {value.strip()}")
    return _instant(value)  # raises on bad input


def request_as_of(as_of: str | None, as_recorded: str | None) -> str | None:
    """The canonical as-of a request's two values travel the pipeline in (``AsOf.key``), or None
    when it gives neither. Each is validated here; a malformed one raises ValueError."""
    if as_of is None and as_recorded is None:
        return None
    travel = parse_as_of(as_of) if as_of is not None else AsOf(None)
    recorded = parse_as_recorded(as_recorded) if as_recorded is not None else None
    return AsOf(travel.start, travel.end, recorded).key()


def as_of_view_map(
    view_sql_map: Mapping[str, str],
    bitemporal_reads: Mapping[str, tuple[exp.Table, BitemporalSpec]],
    as_of: AsOf | str,
) -> Mapping[str, "str | exp.Expr"]:
    """Overlay a request-level as-of onto the inline-expansion map (REQ-1163): each bitemporal view's
    entry is replaced with its read over its append log under ``as_of`` (:func:`view_read`, on
    valid time, a tree), so the whole query reads as of ``as_of``. Non-bitemporal views are
    untouched. Returns a new map (input not mutated)."""
    if not bitemporal_reads:
        return view_sql_map
    out: dict[str, str | exp.Expr] = dict(view_sql_map)
    point = AsOf.from_key(as_of) if isinstance(as_of, str) else as_of
    for name, (log, spec) in bitemporal_reads.items():
        out[name] = view_read(log, spec, point)
    return out


def as_of_valid_predicate(spec: BitemporalSpec, ts: exp.Expr, alias: str | None = None) -> exp.Expr:
    """Filter to rows valid (business time) at ``ts``. Requires the view to supply valid-time
    columns; raises rather than silently ignoring the request."""
    if not (spec.valid_from and spec.valid_to):
        raise ValueError(
            "as_of_valid requires the view to declare valid_from/valid_to columns, but the "
            "BitemporalSpec has none"
        )
    # The caller's alias is a name it chose: quoted, as every name the read is given.
    qualifier = exp.to_identifier(alias, quoted=True) if alias else None
    vf, vt = (
        exp.Column(
            this=exp.to_identifier(c, quoted=True),
            table=qualifier.copy() if qualifier else None,
        )
        for c in (spec.valid_from, spec.valid_to)
    )
    return exp.and_(
        exp.LTE(this=vf, expression=ts.copy()),
        exp.paren(
            exp.or_(
                exp.Is(this=vt, expression=exp.Null()),
                exp.GT(this=vt.copy(), expression=ts.copy()),
            )
        ),
    )
