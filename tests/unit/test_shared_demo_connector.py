# Copyright (c) 2026 Kenneth Stott
# Canary: bae70162-d199-4fe1-8dea-cec10ac8dcbf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The sandboxes of one demo version share one connector server (REQ-2006, REQ-1992): a files
demo sandbox started a JVM of its own, ~570 MB each, over the same read-only files every other
sandbox of that version reads."""

# Requirements: REQ-2006, REQ-1992

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.core import demo_bundles
from provisa.core.request_context import current_org
from provisa.federation import pgwire_replica as pr

V1 = Path("/bundles/files/v1")
V2 = Path("/bundles/files/v2")


@pytest.fixture
def demo_orgs(monkeypatch):
    """sbxa00000000001 and sbxb00000000002 opened from files v1, sbxc00000000003 from v2."""
    opened = {"sbxa00000000001": V1, "sbxb00000000002": V1, "sbxc00000000003": V2}
    monkeypatch.setattr(demo_bundles, "bundled_demos", lambda: ("files",))
    monkeypatch.setattr(demo_bundles, "own_demo_directory", lambda org: opened.get(org))
    monkeypatch.setattr(pr, "_ENDPOINTS", {})
    monkeypatch.setattr(pr, "_ENDPOINT_USERS", {})
    monkeypatch.setattr(pr, "_SERVED_BY", {})
    closed: list[tuple[str, str]] = []
    # The registry stops a server it forgets by retiring its replica (REQ-1824).
    monkeypatch.setattr(pr.ConnectorReplica, "retire", lambda self: closed.append(self._key))
    return closed


def _drop(directory: Path, globs=("complaints_*.csv",)):
    return SimpleNamespace(
        id="drop",
        type=SimpleNamespace(value="files"),
        path=str(directory / "drop"),
        file_glob_tables=[{"table": "complaints", "file_glob": g} for g in globs],
    )


def _as(org_id, fn, *args):
    token = current_org.set(org_id)
    try:
        return fn(*args)
    finally:
        current_org.reset(token)


def test_sandboxes_of_one_version_share_a_server_and_others_do_not(demo_orgs):
    a = _as("sbxa00000000001", pr.server_key, _drop(V1))
    assert a == _as("sbxb00000000002", pr.server_key, _drop(V1))
    assert a[0] == "sbxtplfiles"
    assert a == _as("sbxtplfiles", pr.server_key, _drop(V1)), "the template reads the same files"
    assert a != _as("sbxc00000000003", pr.server_key, _drop(V2)), "another version"
    changed = _as("sbxb00000000002", pr.server_key, _drop(V1, globs=("other_*.csv",)))
    assert changed != a, "a sandbox whose tables changed reads differently"
    assert _as("acme", pr.server_key, _drop(V1)) == ("acme", "drop"), "an ordinary org's own"


def test_a_shared_server_stops_when_the_last_sandbox_reading_it_goes(demo_orgs):
    closed = demo_orgs
    first = _as("sbxa00000000001", pr._endpoint_replica, _drop(V1))
    assert _as("sbxb00000000002", pr._endpoint_replica, _drop(V1)) is first
    assert len(pr._ENDPOINTS) == 1
    pr.stop_org_servers("sbxa00000000001")
    assert closed == [], "another sandbox still reads it"
    pr.stop_org_servers("sbxb00000000002")
    assert closed == [first._key] and pr._ENDPOINTS == {} and pr._ENDPOINT_USERS == {}


def test_a_sandbox_closing_leaves_its_template_the_server_they_share(demo_orgs):
    """REQ-2006: the template reads the server too, and it was never counted among its users: the
    last sandbox of files to close stopped it, and the template's view failed every refresh from
    then on ('Unable to connect to Postgres at host=127.0.0.1 port=5433')."""
    closed = demo_orgs
    template = "sbxtplfiles"
    first = _as(template, pr._endpoint_replica, _drop(V1))
    assert _as("sbxa00000000001", pr._endpoint_replica, _drop(V1)) is first
    pr.stop_org_servers("sbxa00000000001")
    assert closed == [], "its template still reads it"
    pr.stop_org_servers(template)
    assert closed == [first._key] and pr._ENDPOINTS == {} and pr._ENDPOINT_USERS == {}


def test_a_template_stopping_leaves_the_sandboxes_their_server(demo_orgs):
    closed = demo_orgs
    template = "sbxtplfiles"
    first = _as(template, pr._endpoint_replica, _drop(V1))
    _as("sbxa00000000001", pr._endpoint_replica, _drop(V1))
    pr.stop_org_servers(template)
    assert closed == [], "a sandbox still reads it"
    pr.stop_org_servers("sbxa00000000001")
    assert closed == [first._key]


def test_a_statement_in_a_sandbox_requests_the_catalog_of_the_server_it_shares(demo_orgs):
    """REQ-1992, REQ-2379: a statement knows the source by its id alone, and a sandbox's source
    is served under its template's key. The statement's wait found no server under the sandbox's
    own key and returned at once, so a server started when saved never had its catalog
    requested: its attach stayed STARTING and the engine was sent a statement naming a schema
    nobody attached ('Table with name ... current_gleif_parents does not exist')."""
    shared = _as("sbxa00000000001", pr._endpoint_replica, _drop(V1))
    assert shared._key[0] == "sbxtplfiles"
    asked: list[str] = []
    shared.require_serving = lambda: asked.append("sbxa00000000001")  # type: ignore[method-assign]
    _as("sbxa00000000001", pr.await_serving, "drop", "files", 0)
    assert asked == ["sbxa00000000001"], "the statement asked the server it reads through"
    _as("sbxb00000000002", pr.await_serving, "drop", "files", 0)
    assert asked == ["sbxa00000000001"], "a sandbox that never asked for the server has none yet"


def test_a_source_deleted_in_a_sandbox_stops_its_shared_server_only_when_last(demo_orgs):
    closed = demo_orgs
    template = "sbxtplfiles"
    first = _as(template, pr._endpoint_replica, _drop(V1))
    _as("sbxa00000000001", pr._endpoint_replica, _drop(V1))
    _as("sbxa00000000001", pr.stop_endpoint, "drop")
    assert closed == [], "its template still reads it"
    assert ("sbxa00000000001", "drop") not in pr._SERVED_BY
    _as(template, pr.stop_endpoint, "drop")
    assert closed == [first._key] and pr._ENDPOINTS == {} and pr._ENDPOINT_USERS == {}
    assert pr._SERVED_BY == {}
