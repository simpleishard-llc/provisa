# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2c71e4-5b8a-4f13-a6e0-3c7b18f4d562
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The copy recorder of scripts/perf/ast_copy_profile.py: what it counts as one copy, and how it
tells a copy of a shared tree, of a tree the request keeps, and of a tree that dies with the
request apart."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import sqlglot
from sqlglot.expressions import core

_REPO = Path(__file__).resolve().parents[2]


def _profile():
    spec = importlib.util.spec_from_file_location(
        "ast_copy_profile", _REPO / "scripts" / "perf" / "ast_copy_profile.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ast_copy_profile"] = module  # its dataclasses read their own module
    spec.loader.exec_module(module)
    return module


profile = _profile()

#: A tree that predates every request: what a model or a kept plan holds.
_SHARED = sqlglot.parse_one("SELECT a, b FROM t WHERE a = 1")
#: Where a request keeps a tree past its end (a stand-in for a plan store).
_KEPT: list = []


def _attributed(work) -> list:
    recorder = profile.CopyRecorder(attribute=True)
    uninstall = recorder.install()
    try:
        recorder.begin()
        work()
        recorder.end()
    finally:
        uninstall()
    return recorder.records


def test_a_copy_is_counted_once_with_the_nodes_it_made():
    tree = sqlglot.parse_one("SELECT CAST(a AS INT) FROM t")  # a DataType copied inside the copy
    recorder = profile.CopyRecorder(attribute=False)
    uninstall = recorder.install()
    try:
        tree.copy()
        tree.copy()
    finally:
        uninstall()
    assert recorder.count == 2
    assert recorder.seconds > 0


def test_a_shared_tree_a_kept_tree_and_a_discarded_tree_are_told_apart():
    def work():
        _SHARED.copy()
        kept = sqlglot.parse_one("SELECT 1 FROM kept")
        _KEPT.append(kept)
        kept.copy()
        sqlglot.parse_one("SELECT 2 FROM gone").copy()

    records = _attributed(work)
    _KEPT.clear()
    assert [r.source for r in records] == ["shared", "owned-kept", "owned-discarded"]


def test_a_copy_names_its_call_site_and_sqlglot_entry():
    def work():
        sqlglot.parse_one("SELECT a FROM t").transform(lambda n: n)

    (record,) = _attributed(work)
    assert record.site.startswith("tests/unit/test_ast_copy_profile.py:")
    assert record.site.endswith(" work")
    # A function of sqlglot's compiled build has no frame to name.
    compiled = not str(core.__file__).endswith(".py")
    assert record.entry.endswith("copy.deepcopy" if compiled else "core.py:transform")
    assert record.nodes == len(list(sqlglot.parse_one("SELECT a FROM t").walk()))


def test_a_copy_of_a_copy_is_marked():
    def work():
        first = sqlglot.parse_one("SELECT a FROM t").copy()
        first.copy()

    records = _attributed(work)
    assert [r.copy_of_copy for r in records] == [False, True]


def test_each_request_has_its_own_copy_count_and_time():
    tree = sqlglot.parse_one("SELECT a FROM t")
    recorder = profile.CopyRecorder(attribute=False)
    uninstall = recorder.install()
    try:
        for copies in (1, 3):
            recorder.begin()
            for _ in range(copies):
                tree.copy()
            recorder.end()
    finally:
        uninstall()
    assert [n for _seconds, n in recorder.per_request] == [1, 3]
    assert all(seconds > 0 for seconds, _n in recorder.per_request)
