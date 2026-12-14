# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7b1e94c2-53d8-4f06-a9e7-20c6f1d84b35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A save that stalls between reading its rows and putting them in force puts no older rows there
than are in force, or than a build has read.

A save on this worker reads the part it wrote again whole and puts it in force at once. Stopped in
between while another save ended something, it gave that back, and with the model in force already at
the stored stamp nothing ended it again until the next change of the model.

The saves are the product's own, each on a thread of its own as a request is, over a control plane;
the rebuild is the real one."""

# Requirements: REQ-1914, REQ-2219, REQ-1382

from __future__ import annotations

import ast
import asyncio
import contextvars
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import provisa
from provisa.api import model_reload
from provisa.api.governed_model import SAVED_AT_ONCE
from provisa.api.org_runtime import OrgRuntime
from provisa.core import config_stamp, config_watch
from provisa.core.request_context import set_current_env, set_current_org
from tests.unit.test_rebuild_beside_the_model import (
    _SAVED,
    ROLE,
    _build,
    _rebuilt,
    _unchanged,
    _write,
    state,
)

__all__ = ["state"]  # the fixture


async def _set_an_attribute(state: Any, conn: Any) -> None:
    del state
    from provisa.api.admin.local_users_router import _reload_attributes

    await _reload_attributes(conn)


async def _set_a_list(state: Any, conn: Any) -> None:
    from provisa.api.admin.entitlements_router import _reload_held

    await _reload_held(conn, state, "ann")


async def _set_an_owner(state: Any, conn: Any) -> None:
    from provisa.entitlements.owners import reload_owner_rows

    await reload_owner_rows(conn, state, [])


async def _sign_in(state: Any, conn: Any) -> None:
    del conn
    from provisa.auth import middleware
    from provisa.auth.models import AuthIdentity

    identity = AuthIdentity(
        user_id="ann",
        email=None,
        display_name=None,
        roles=[ROLE],
        raw_claims={"entitlements": {ROLE: {"domains": ["sales"]}}},
        entitlements_claim="entitlements",
    )
    await middleware._record_idp_entitlements(state.model_db, identity)


#: The save that stalls, by the part it puts in force.
_STALLS: dict[str, Callable[[Any, Any], Any]] = {
    "attributes": _set_an_attribute,
    "lists held": _set_a_list,
    "lists sent": _sign_in,
    "owner rows": _set_an_owner,
    "products": _set_an_owner,
}


@pytest.fixture
def effective_rows_aside(monkeypatch):
    """What a save recomputes after it has put its part in force."""
    from provisa.auth import middleware
    from provisa.entitlements import effective_store

    async def _none(*_a: Any, **_k: Any) -> int:
        return 0

    monkeypatch.setattr(effective_store, "write_person", _none)
    monkeypatch.setattr(middleware, "_recorded_idp_lists", {})


class _Stalled:
    """``save`` run on a thread of its own, stopped as it first puts in force what it read."""

    def __init__(self, monkeypatch: Any, state: Any, save: Callable[[Any, Any], Any]) -> None:
        self._read, self._go = threading.Event(), threading.Event()
        self._failed: list[BaseException] = []
        for name in ("save_read", "save_idp_lists"):
            monkeypatch.setattr(OrgRuntime, name, self._stopping(getattr(OrgRuntime, name)))
        self._thread = threading.Thread(
            target=contextvars.Context().run, args=(self._run, state, save)
        )
        self._thread.start()
        assert self._read.wait(60), self._failed

    def _stopping(self, put: Callable[..., Any]) -> Callable[..., Any]:
        def _put(*args: Any, **named: Any) -> Any:
            if threading.current_thread() is self._thread and not self._read.is_set():
                self._read.set()
                assert self._go.wait(120)
            return put(*args, **named)

        return _put

    def _run(self, state: Any, save: Callable[[Any, Any], Any]) -> None:
        async def _save() -> None:
            async with state.model_db.acquire() as conn:
                await save(state, conn)

        set_current_org("default")
        set_current_env(None)
        try:
            asyncio.run(_save())
        except BaseException as exc:  # allow-ble: raised again on the test's thread
            self._failed.append(exc)

    def goes_on(self) -> None:
        self._go.set()
        self._thread.join(60)
        assert not self._thread.is_alive(), "the save did not end"
        if self._failed:
            raise self._failed[0]


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("ended_by", ["this worker", "another worker"])
@pytest.mark.parametrize("when", ["during the build", "after it"])
@pytest.mark.parametrize("part", _SAVED)
async def test_a_stalled_save_gives_back_nothing_a_build_read_as_ended(
    state, monkeypatch, effective_rows_aside, part, when, ended_by
) -> None:
    from provisa.api import app as app_module

    give, end, save, held = _SAVED[part]
    await _build(state, masked=False, then=give)
    assert held(state)
    stalled = _Stalled(monkeypatch, state, _STALLS[part])
    await _write(state, end, save if ended_by == "this worker" else None)
    fakes = app_module._check_fakes

    async def _after_the_read(conn: Any) -> Any:
        assert not held(state), "the build read it as ended"
        stalled.goes_on()
        return await fakes(conn)

    with monkeypatch.context() as during:
        if when == "during the build":
            during.setattr(app_module, "_check_fakes", _after_the_read)
        await _rebuilt(state)
    if when == "after it":
        stalled.goes_on()
    assert not held(state), "the stalled save gave it back"
    for _ in range(3):
        await config_watch.check(model_reload.targets())
    assert not held(state), "it came back and stays"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("part", _SAVED)
async def test_a_stalled_save_gives_back_nothing_a_save_after_it_ended(
    state, monkeypatch, effective_rows_aside, part
) -> None:
    """No build between them."""
    give, end, save, held = _SAVED[part]
    await _build(state, masked=False, then=give)
    stalled = _Stalled(monkeypatch, state, _STALLS[part])
    await _write(state, end, save)
    assert not held(state)
    stalled.goes_on()
    assert not held(state), "the stalled save gave it back"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("part", _SAVED)
async def test_a_stalled_save_that_reads_again_puts_what_is_stored_then_in_force(
    state, monkeypatch, effective_rows_aside, part
) -> None:
    """It is its own value that is dropped, not the save: what another worker gave since is there."""
    give, _end, _save, held = _SAVED[part]
    await _build(state, masked=False, then=_unchanged)
    stalled = _Stalled(monkeypatch, state, _STALLS[part])
    await _write(state, give, None)
    stored = (await config_stamp.read(state.model_db))[config_stamp.BUILD]
    state._active_runtime().served_model.saved_at.update(dict.fromkeys(SAVED_AT_ONCE, stored))
    assert not held(state)
    stalled.goes_on()
    assert held(state), "what is stored was dropped with it"


def test_parts_read_together_are_put_together_or_not_at_all() -> None:
    rt = OrgRuntime(org_id="default")
    assert rt.save_read({"data_product_refs": (("new", "sales"),)}, 7) is None
    both = {"data_product_refs": (("old", "sales"),), "user_attributes": {"ann": {"a": "old"}}}
    assert rt.save_read(both, 6) == 7
    assert (rt.data_product_refs, rt.user_attributes) == ((("new", "sales"),), {})
    assert rt.save_read(both, 7) is None
    assert rt.user_attributes == {"ann": {"a": "old"}}


def test_rows_read_after_the_newer_ones_were_seen_are_put_whatever_their_stamp() -> None:
    """A store whose stamp went back (its schema laid out again) ends no save in a loop."""
    rt = OrgRuntime(org_id="default")
    rt.save_read({"user_attributes": {"ann": {"a": "1"}}}, 9)
    newer = rt.save_read({"user_attributes": {}}, 2)
    assert newer == 9
    assert rt.save_read({"user_attributes": {}}, 2, newer) is None
    assert rt.user_attributes == {}


def test_a_save_older_than_a_builds_read_is_dropped_before_the_build_ends() -> None:
    rt = OrgRuntime(org_id="default")
    with rt.building():
        rt.model.read_at = 5
        rt.reads_saved_parts()
        rt.user_attributes = {}

        def _saves() -> None:
            assert rt.save_read({"user_attributes": {"ann": {"a": "old"}}}, 4) == 5
            assert rt.save_idp_lists("ann", {ROLE: {"domains": ("old",)}}, 4) == 5

        contextvars.Context().run(_saves)
        rt.publish_model()
    assert (rt.user_attributes, rt.idp_entitlements) == ({}, {})


def test_what_a_failed_build_read_is_as_new_as_its_stamp() -> None:
    rt = OrgRuntime(org_id="default")
    with pytest.raises(ValueError), rt.building():
        rt.model.read_at = 5
        rt.reads_saved_parts()
        rt.user_attributes = {}
        raise ValueError("the stored model is refused")
    assert rt.save_read({"user_attributes": {"ann": {"a": "old"}}}, 4) == 5


def test_no_save_puts_a_part_in_force_without_the_stamp_it_was_read_at() -> None:
    """Assigned on the runtime, a part is put there whatever is in force. Only the build and the
    making of a runtime do that (api/app.py); a save goes through ``save_parts``."""
    root = Path(provisa.__file__).parent
    found = [
        f"{path.relative_to(root)}:{target.lineno}"
        for path in root.rglob("*.py")
        if path != root / "api" / "app.py"
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Attribute)
        and target.attr in SAVED_AT_ONCE
        and path.name not in ("governed_model.py", "org_runtime.py")
    ]
    assert found == []
