# Copyright (c) 2026 SimpleIsHard LLC
# Canary: a77fa4d1-2c3c-49b9-bbaa-bfed26ebf398
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The cloud engine probe waits out a cold Trino shard (SERVER_STARTING_UP) within a bound and
fails at once on any other error."""

import importlib.util
from pathlib import Path

import pytest
from trino.exceptions import TrinoQueryError

_SPEC = importlib.util.spec_from_file_location(
    "cloud_engine_probe", Path(__file__).resolve().parents[2] / "scripts" / "cloud_engine_probe.py"
)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


def _err(name):
    return TrinoQueryError({"errorName": name, "message": name, "errorType": "X"}, "q1")


class _Cursor:
    query_id = "20260101_000000_00001_abcde"

    def __init__(self, script):
        self.script = script

    def execute(self, statement):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step

    def fetchall(self):
        return [[1]]


class _Conn:
    def __init__(self, script):
        self.script = script

    def cursor(self):
        return _Cursor(self.script)


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_cold_shard_then_ok():
    script = [_err("SERVER_STARTING_UP"), _err("SERVER_STARTING_UP"), None]
    clock = _Clock()
    rows, qid = probe.run_statement(
        lambda: _Conn(script), "SELECT 1", sleep=clock.sleep, clock=clock
    )
    assert rows == [[1]]
    assert qid == _Cursor.query_id
    assert len(clock.sleeps) == 2


def test_other_error_fails_at_once():
    script = [_err("SYNTAX_ERROR"), None]
    clock = _Clock()
    with pytest.raises(TrinoQueryError) as exc:
        probe.run_statement(lambda: _Conn(script), "SELECT 1", sleep=clock.sleep, clock=clock)
    assert exc.value.error_name == "SYNTAX_ERROR"
    assert clock.sleeps == []
    assert script == [None]


def test_bound_passes_fails_with_last_error():
    script = [_err("SERVER_STARTING_UP")] * 1000
    clock = _Clock()
    with pytest.raises(TrinoQueryError) as exc:
        probe.run_statement(
            lambda: _Conn(script), "SELECT 1", bound=20, interval=5, sleep=clock.sleep, clock=clock
        )
    assert exc.value.error_name == "SERVER_STARTING_UP"
    assert clock.now <= 20
