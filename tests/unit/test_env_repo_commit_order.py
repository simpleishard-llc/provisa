# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2f4a61-3c9e-4b07-a5d8-e61f0b7c92a4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two write-throughs of one environment record their positions in the order they read the model.

At a first boot the baseline commit (``_ensure_environment_baselines``, on the boot loop) and the
commit of the types the sources give their columns (``column_drift``, detached on a background
worker's loop, REQ-2320) can run at once. Each reads the model's stamp and tree, commits, then
records the environment's position. Overlapped, the one that read the older model committed its
tree over the newer one, or recorded its position last, and the environment then stood at a commit
or a stamp that is not its model's: no statement's audit row named a commit until the next model
change (REQ-1524, REQ-1543)."""

# Requirements: REQ-1524, REQ-1543, REQ-2320

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from tests.helpers import ready_org_folder

from provisa.core import env_files, env_repo

pytestmark = pytest.mark.unit

ORG, ENV = "acme", "prod"
BASELINE, DRIFT = "baseline", "drift"

BEFORE = {"meta/tables/orders.yaml": {"table_name": "orders", "columns": [{"name": "amount"}]}}
AFTER = {
    "meta/tables/orders.yaml": {
        "table_name": "orders",
        "columns": [{"name": "amount", "listed_type": "numeric(12,2)"}],
    }
}

WAIT_S = 1.0


class Plane:
    """The model (its stamp and tree) and the environment's row, shared by both writers. The
    baseline can be held at one point of its write-through until the test lets it go."""

    def __init__(self, hold_at: str) -> None:
        self.stamp = 1
        self.tree: dict[str, dict[str, Any]] = BEFORE
        self.row: dict[str, Any] = {"deployed_sha": None, "deployed_stamp": None}
        self.hold_at = hold_at
        self.held = threading.Event()
        self.go = threading.Event()
        self.guard = threading.Lock()

    def hold(self, point: str, who: str) -> None:
        if who == BASELINE and point == self.hold_at and not self.held.is_set():
            self.held.set()
            assert self.go.wait(10), "the baseline was never let go"

    def change_model(self) -> None:
        """The detached check records each column's source type: the model moves."""
        with self.guard:
            self.stamp, self.tree = 2, AFTER


@pytest.fixture
def plane(tmp_path, monkeypatch, request) -> Plane:
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    ready_org_folder(ORG)
    monkeypatch.setattr(env_repo, "_rendered", {})
    state = Plane(request.param)

    async def _stamp(conn, schema):
        with state.guard:
            return state.stamp

    async def _project(conn, schema):
        with state.guard:
            tree = {path: dict(entity) for path, entity in state.tree.items()}
        state.hold("model read", conn)
        return tree

    async def _set_drifted(admin_db, org_id, env, drifted):
        state.hold("committed", admin_db)

    async def _set_position(admin_db, org_id, env, *, deployed_sha, deployed_stamp, redo_sha):
        state.row = {"deployed_sha": deployed_sha, "deployed_stamp": deployed_stamp}

    async def _set_deployed_stamp(admin_db, org_id, env, stamp):
        state.row = {**state.row, "deployed_stamp": stamp}

    async def _get_env(admin_db, org_id, env):
        return dict(state.row)

    async def _announce(admin_db, org_id, env, sha, drifted):
        state.hold("announced", admin_db)

    monkeypatch.setattr(env_repo, "project", _project)
    monkeypatch.setattr("provisa.core.env_project.model_stamp", _stamp)
    monkeypatch.setattr("provisa.core.env_store.set_drifted", _set_drifted)
    monkeypatch.setattr("provisa.core.env_store.set_position", _set_position)
    monkeypatch.setattr("provisa.core.env_store.set_deployed_stamp", _set_deployed_stamp)
    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_ci.announce", _announce)
    return state


def _writer(who: str, message: str, errors: list[BaseException]) -> threading.Thread:
    """A write-through on a thread and event loop of its own, as the boot loop and a background
    worker's loop are."""

    def run() -> None:
        try:
            asyncio.run(env_repo.write_through(who, who, ORG, ENV, "org_acme", message, None))
        except BaseException as failure:  # noqa: BLE001 — re-raised by the test on join
            errors.append(failure)

    thread = threading.Thread(target=run, name=who, daemon=True)
    thread.start()
    return thread


def _overlap(plane: Plane) -> bool:
    """The baseline starts and is held; the model moves and the drift check's write-through runs
    while it is held; then the baseline goes on. Whether the drift check ended while the baseline
    was held."""
    errors: list[BaseException] = []
    baseline = _writer(BASELINE, "provisioned", errors)
    assert plane.held.wait(10), "the baseline never reached the point it is held at"
    plane.change_model()
    drift = _writer(DRIFT, "the types the sources give their columns", errors)
    drift.join(WAIT_S)  # finishes here when nothing orders it behind the baseline
    ended_while_held = not drift.is_alive()
    plane.go.set()
    baseline.join(10)
    drift.join(10)
    assert not baseline.is_alive() and not drift.is_alive()
    if errors:
        raise errors[0]
    return ended_while_held


def _assert_stands_at_its_model(plane: Plane) -> None:
    tip = env_repo.tip(ORG, ENV)
    assert tip is not None
    assert env_repo.files_at(ORG, tip) == env_files.dump(AFTER)
    assert plane.row == {"deployed_sha": tip, "deployed_stamp": 2}


@pytest.mark.parametrize("plane", ["model read"], indirect=True)
def test_a_baseline_that_read_the_older_model_does_not_commit_it_over_the_newer(plane):
    _overlap(plane)

    _assert_stands_at_its_model(plane)


@pytest.mark.parametrize("plane", ["committed"], indirect=True)
def test_a_baseline_that_committed_first_does_not_record_its_position_last(plane):
    _overlap(plane)

    _assert_stands_at_its_model(plane)


@pytest.mark.parametrize("plane", ["announced"], indirect=True)
def test_a_baseline_announcing_its_commit_holds_no_other_write_through(plane):
    """The announcement pushes to the org's remote: a slow remote does not hold the next save."""
    assert _overlap(plane)

    _assert_stands_at_its_model(plane)
