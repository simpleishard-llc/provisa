# Copyright (c) 2026 Kenneth Stott
# Canary: b1463bae-9a93-48b4-a8b3-f6a67f7ab149
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2066: which reads the compiled adapter leaves to Python in an org with a windowed
view: those of the view, directly or through another view or a Class, judged per model version;
and when a kept read ends because a stored view's window opens."""

# Requirements: REQ-2404, REQ-2066

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from provisa.api import kept_reads
from provisa.mv import load_window as lw

pytestmark = pytest.mark.unit

_TRIPS, _NEAR, _NEARER, _NEAREST, _OTHER, _CLASS, _UNBOUND = 1, 2, 3, 4, 5, 6, 7


def _row(table_id: int, name: str, sql: str | None = None, **more) -> dict:
    return {"id": table_id, "schema_name": "views", "table_name": name, "view_sql": sql, **more}


def _state(window: str | None = "02:00-04:00", stored: bool = True) -> SimpleNamespace:
    """trips; near_trips over it with ``window``; nearer over near; nearest over nearer; other over
    trips; a Class bound to near_trips, and one bound to trips alone."""
    of = '"__derived__"."views".'
    views = {
        "views.view_near": 'SELECT id FROM "pg"."public"."trips"',
        "views.view_nearer": f'SELECT id FROM {of}"view_near"',
        "views.view_nearest": f'SELECT id FROM {of}"view_nearer"',
        "views.view_other": 'SELECT id FROM "pg"."public"."trips"',
        "ontology.Trip": "SELECT 1",
        "ontology.Ride": "SELECT 1",
    }
    tables = [
        {"id": _TRIPS, "schema_name": "public", "table_name": "trips", "view_sql": None},
        _row(_NEAR, "view_near", views["views.view_near"], off_peak_window=window),
        _row(_NEARER, "view_nearer", views["views.view_nearer"]),
        _row(_NEAREST, "view_nearest", views["views.view_nearest"]),
        _row(_OTHER, "view_other", views["views.view_other"]),
        {**_row(_CLASS, "Trip", views["ontology.Trip"]), "schema_name": "ontology"},
        {**_row(_UNBOUND, "Ride", views["ontology.Ride"]), "schema_name": "ontology"},
    ]
    classes = {
        "ontology.Trip": {"class_bindings": [{"table_id": _TRIPS}, {"table_id": _NEAR}]},
        "ontology.Ride": {"class_bindings": [{"table_id": _TRIPS}]},
    }
    builds = {"view-views.view_near": object()} if stored else {}
    return SimpleNamespace(
        tables=tables,
        view_sql_map=views,
        class_tables=classes,
        source_catalogs={},
        mv_registry=SimpleNamespace(get=builds.get),
    )


def test_a_windowed_view_is_reached_itself_through_views_and_through_a_class():
    assert lw.windowed_reach(_state()) == {_NEAR, _NEARER, _NEAREST, _CLASS}


@pytest.mark.parametrize("stored", [True, False], ids=["stored", "not stored yet"])
def test_a_read_of_what_reaches_it_is_pythons_and_of_anything_else_is_kept(stored):
    state = _state(stored=stored)
    for read in ({_NEAR}, {_TRIPS, _NEARER}, {_NEAREST}, {_CLASS}):
        with pytest.raises(kept_reads.Pythons):
            kept_reads.check_windows(state, read, ())
    for read in ({_TRIPS}, {_OTHER, _TRIPS}, {_UNBOUND}):
        kept_reads.check_windows(state, read, ())


def test_a_read_whose_tables_are_not_known_is_pythons_where_a_view_has_a_window():
    with pytest.raises(kept_reads.Pythons):
        kept_reads.check_windows(_state(), set(), {_TRIPS})
    kept_reads.check_windows(_state(window=None), set(), {_TRIPS})


def test_a_read_whose_governed_statement_reads_a_windowed_view_is_pythons():
    with pytest.raises(kept_reads.Pythons):
        kept_reads.check_windows(_state(), {_OTHER}, {_TRIPS, _NEAR})


def test_a_view_that_gains_or_loses_its_window_is_judged_by_the_new_model():
    without, with_one = _state(window=None), _state()
    assert lw.windowed_reach(without) == frozenset()
    assert lw.windowed_reach(with_one) == {_NEAR, _NEARER, _NEAREST, _CLASS}
    assert lw.windowed_reach(_state(window="")) == frozenset()


def _at(monkeypatch, hour: int, minute: int = 0) -> float:
    at = datetime(2026, 10, 16, hour, minute, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(lw.time, "time", lambda: at)
    return at


def test_a_kept_read_ends_when_a_stored_views_window_opens(monkeypatch):
    _at(monkeypatch, 5)
    assert lw.until_a_window_opens(_state()) == _at(monkeypatch, 2) + 24 * 3600
    _at(monkeypatch, 3)
    assert lw.until_a_window_opens(_state()) is None  # open now: nothing more opens it
    _at(monkeypatch, 5)
    assert lw.until_a_window_opens(_state(stored=False)) is None
