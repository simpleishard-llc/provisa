# Copyright (c) 2026 Kenneth Stott
# Canary: bf9caa48-2fad-4907-96f9-09937313e34b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A materialized view's load management window: when consumers may read it (REQ-2066).

It is the window a source table has (REQ-1141's off-peak window, ``off_peak_window`` /
``off_peak_tz``), in the same place in the table's load management. On a source table it says when
Provisa may load from the source; on a materialized view, when the view may be read. Outside it a
read by a person's or a client's identity is refused by name, saying when the window next opens.

Provisa's own work is never refused: a refresh or a replica build (run under the system's
authorization, with no identity bound), the view cascade, and a scheduled job or trigger (bound as
``scheduler:<id>`` on the ``scheduler`` surface). A view with no window is unaffected.
"""

# Requirements: REQ-2066, REQ-1141

from __future__ import annotations

import time
from collections.abc import Collection
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from provisa.core import identity_caches
from provisa.core.read_refusal import ReadRefused
from provisa.core.view_builds import view_build_id
from provisa.federation.scheduled_refresh import (
    OffPeakWindow,
    next_window_open,
    parse_off_peak_window,
    window_open,
)

#: The surface Provisa's scheduled jobs and triggers run on (scheduler/jobs.py, trigger_runs.py).
_SCHEDULER_SURFACE = "scheduler"


class ViewOutsideLoadWindow(ReadRefused):
    """A materialized view read outside its load management window."""

    code = "data.view_outside_load_window"

    def __init__(self, view: str, opens_at: float) -> None:
        when = datetime.fromtimestamp(opens_at, tz=timezone.utc).isoformat(timespec="minutes")
        super().__init__(
            f"the view {view!r} can be read only within its read window (its load management "
            f"window); it next opens at {when}"
        )
        self.params = {"view": view, "opens_at": when}


def users_read() -> bool:
    """Whether the read running now is a person's or a client's: an identity is bound, and it is
    not one of Provisa's scheduled jobs or triggers."""
    from provisa.audit.context import current_audit_identity

    identity = current_audit_identity()
    return identity is not None and identity.surface != _SCHEDULER_SURFACE


@lru_cache(maxsize=256)
def _parsed(spec: str, tz: str) -> OffPeakWindow:
    """A window spec parsed once: the spec and its zone are the whole of what it depends on."""
    return parse_off_peak_window(spec, tz)


def _window(row: dict, state: Any) -> OffPeakWindow | None:
    """The load management window of ``row`` when it is a materialized view that has one."""
    if not (row.get("view_sql") and row.get("off_peak_window")):
        return None
    if state.mv_registry.get(view_build_id(row["schema_name"], row["table_name"])) is None:
        return None  # a view that is not materialized is read through its SQL, never stored
    # A view's own zone, else its source's: the derived source's is UTC (Source.off_peak_tz).
    return _parsed(row["off_peak_window"], row.get("off_peak_tz") or "UTC")


#: id(tables list) -> (that list, its rows that declare a view window). A model change replaces
#: the list (``AppState.tables`` is assigned, never edited in place), so the list's identity is the
#: version the index answers for; the list is held so its id is never reused while indexed.
_WINDOWED: dict[int, tuple[list, tuple[dict, ...]]] = identity_caches.registered({})
_WINDOWED_MAX = 64


def _windowed(state: Any) -> tuple[dict, ...]:
    """The rows of ``state.tables`` that declare a view window, found once per model version.

    Only such a row can have a window (``_window``); whether its view is stored is asked on every
    call, since a view is materialized and dropped without the model changing (REQ-2066)."""
    tables = getattr(state, "tables", None)
    if not tables:
        return ()
    entry = _WINDOWED.get(id(tables))
    if entry is not None and entry[0] is tables:
        return entry[1]
    rows = tuple(r for r in tables if r.get("view_sql") and r.get("off_peak_window"))
    if len(_WINDOWED) >= _WINDOWED_MAX:
        _WINDOWED.clear()  # one entry per live org's model; a reload leaves the old ones behind
    identity_caches.keep(_WINDOWED, tables, (tables, rows))
    return rows


def has_windowed_views(state: Any) -> bool:
    """Whether a read of the model may be refused by the hour it is made at."""
    return bool(_windowed(state))


#: id(tables list) -> (that list, the view map, the Classes, the ids :func:`windowed_reach` found).
#: A model change replaces each (``AppState`` assigns them, never edits one in place once served).
_REACH: dict[int, tuple[Any, Any, Any, frozenset[int]]] = identity_caches.registered({})
_REACH_MAX = 64


def windowed_reach(state: Any) -> frozenset[int]:
    """The registered tables a read of which reads a view that declares a window: each such view,
    and each view or Class whose definition reads one, however deep. Declared, whether or not the
    view is stored now: a view is materialized and dropped without the model changing. Worked out
    once per model version."""
    tables = getattr(state, "tables", None)
    windowed = _windowed(state)
    if not tables or not windowed:
        return frozenset()
    views, classes = state.view_sql_map, state.class_tables
    held = _REACH.get(id(tables))
    if held is not None and held[0] is tables and held[1] is views and held[2] is classes:
        return held[3]
    reach = _reach(state, tables, windowed, views, classes)
    if len(_REACH) >= _REACH_MAX:
        _REACH.clear()  # one entry per live org's model; a reload leaves the old ones behind
    identity_caches.keep(_REACH, tables, (tables, views, classes, reach))
    return reach


def _reach(
    state: Any, tables: list[dict], windowed: tuple[dict, ...], views: Any, classes: Any
) -> frozenset[int]:
    """:func:`windowed_reach`, worked out: a view by the views its definition names (as its
    expansion reads them), a Class by the tables bound to it."""
    from provisa.compiler.view_expand import parsed_view, read_views, view_key  # noqa: PLC0415
    from provisa.mv.view_read import lowered_view_catalog  # noqa: PLC0415

    ids = {
        key: r["id"]
        for r in tables
        if (key := view_key(r["schema_name"], r["table_name"])) in views
    }
    reached_ids = {r["id"] for r in windowed}
    reached = {view_key(r["schema_name"], r["table_name"]) for r in windowed}
    catalog = lowered_view_catalog(state)
    reads: dict[str, frozenset[str]] = {}
    for key, body in views.items():
        if key not in classes:
            reads[key] = read_views(parsed_view(body), views, view_catalog=catalog)
    grown = True
    while grown:
        grown = False
        for key in views:
            if key in reached:
                continue
            if key in classes:
                hit = any(b["table_id"] in reached_ids for b in classes[key]["class_bindings"])
            else:
                hit = not reached.isdisjoint(reads[key])
            if hit:
                reached.add(key)
                if key in ids:
                    reached_ids.add(ids[key])
                grown = True
    return frozenset(reached_ids)


def until_a_window_opens(state: Any) -> float | None:
    """When the first stored view outside its window now opens it, for a user's read: from then on
    a fresh one may answer, in its tables' place, a statement it answered none of before
    (``mv.load_window.readable_now``), and nothing moves an epoch to say so. None when none is
    closed now."""
    now = time.time()
    opens = [
        next_window_open(window, now)
        for row in _windowed(state)
        if (window := _window(row, state)) is not None and not window_open(window, now)
    ]
    return min(opens, default=None)


def refuse_outside_window(state: Any, table_ids: tuple[int, ...] | list[int]) -> None:
    """Refuse a user's read of a materialized view the statement names, outside its window."""
    if not users_read():
        return
    ids = set(table_ids)
    now = time.time()
    for row in _windowed(state):
        if row.get("id") not in ids:
            continue
        window = _window(row, state)
        if window is not None and not window_open(window, now):
            raise ViewOutsideLoadWindow(row["table_name"], next_window_open(window, now))


def refuse_stored_outside_window(state: Any, stored_views: Collection[str]) -> None:
    """Refuse a user's read of the stored rows of one of ``stored_views`` (their build ids) outside
    its window. A view the statement does not name, read through another that it does, is among
    them (REQ-1922: a materialized view is read from its stored rows alone)."""
    if not _windowed(state) or not users_read():
        return
    refuse_outside_window(
        state,
        [
            row["id"]
            for row in _windowed(state)
            if view_build_id(row["schema_name"], row["table_name"]) in stored_views
        ],
    )


def refuse_named_outside_window(state: Any, sql: str) -> None:
    """Refuse a user's read of ``sql`` when a materialized view it names is outside its window.

    Judged on the statement as written, on every call: governance replaces each view by its SQL
    (``mv.view_read.semantic_statement``), so the governed statement's tables are the view's
    inputs, and a governed plan is kept and reused while the window opens and closes."""
    # REQ-2403: a model with no windowed view (``_windowed``, once per version) refuses no read.
    if not _windowed(state) or not users_read():
        return
    from provisa.compiler.view_expand import view_key, view_table  # noqa: PLC0415

    # Only a view with a window refuses a read (``_window``): the views that have none are not
    # looked for in the statement.
    windowed = [r for r in _windowed(state) if _window(r, state) is not None]
    if not windowed:
        return
    views = getattr(state, "view_sql_map", None) or {}
    # By its name as written: the statement is not yet qualified, and a refusal reaching a view
    # the name only resembles refuses no read it should serve -- that view is outside its window.
    refuse_outside_window(
        state,
        [
            r["id"]
            for r in windowed
            if (key := view_key(r["schema_name"], r["table_name"])) in views
            and view_table(key) in sql
        ],
    )


def closed_to_reader(state: Any) -> frozenset[str]:
    """The ids of the stored views the read running now may not be answered from: for a user's
    read, each view outside its load management window; none for Provisa's own."""
    if not users_read():
        return frozenset()
    now = time.time()
    return frozenset(
        view_build_id(row["schema_name"], row["table_name"])
        for row in _windowed(state)
        if (window := _window(row, state)) is not None and not window_open(window, now)
    )


def readable_now(mvs: list, state: Any) -> list:
    """Of ``mvs`` (fresh views that could answer a statement in its place), those a user's read
    may be answered from now: a view outside its window is not read, and the statement is answered
    from what it names instead."""
    closed = closed_to_reader(state)
    return [mv for mv in mvs if mv.id not in closed]
