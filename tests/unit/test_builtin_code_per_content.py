# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1e5c94-2f6d-4a83-9c07-d58e3a91f6b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two environments of an org hold the same built-in source at addresses of their own (REQ-2267,
REQ-1524): each runs the code its own save wrote, whatever the other has saved since, also once
its worker has ended and started again."""

# Requirements: REQ-2267, REQ-2192, REQ-2495, REQ-1524

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.codesource import builtin
from provisa.codesource import source as code_source
from provisa.codesource import worker as w
from provisa.codesource.arrow_rows import row_schema, schema_text
from provisa.codesource.attach import _prepared_dev_source, seed_config_declared_builtin
from provisa.codesource.bundle import BundleRefused, content_hash
from provisa.core import org_files
from provisa.core.models import GraphQLRemoteConfig
from provisa.graphql_remote import introspect
from tests.fixtures.sap_gateway.vault import org_vault
from tests.unit.test_builtin_code_each_server import (  # noqa: F401 -- fixture
    _ORG,
    _SOURCE,
    _Server,
    planes,
)
from tests.unit.test_graphql_code_source import remote  # noqa: F401 -- fixture
from tests.unit.test_odata_source import Service, _rows, saving  # noqa: F401 -- fixture

pytestmark = pytest.mark.unit

_ODATA, _POWERBI = "od-src", "pbi-src"


async def _environment(source_id: str, source_type: str, mapping: dict, path: str, ctx) -> dict:
    """One environment's save of the source: its mapping as recorded."""
    recorded = dict(mapping)
    await seed_config_declared_builtin(
        source_id, source_type, recorded, path, ctx, GraphQLRemoteConfig(), base_url=None
    )
    return recorded


def _end_workers(source_id: str) -> None:
    """The source's workers end, as the idle sweep ends them: the next read starts another."""
    w.pool.reap_idle(0)
    w.pool.stop_source(source_id)


@pytest.fixture
def two_services():
    services = Service(), Service()
    yield services
    for each in services:
        each.stop()


async def test_a_worker_started_again_reads_its_own_environments_odata_service(
    saving,  # noqa: F811
    monkeypatch,
    two_services,
):
    org_vault(monkeypatch)
    monkeypatch.setenv("PROD_TOKEN", "prod-token")
    monkeypatch.setenv("DEV_TOKEN", "dev-token")
    prod, dev = two_services
    ours = await _environment(
        _ODATA,
        "odata",
        {"auth": {"type": "bearer", "token": "${env:PROD_TOKEN}"}},
        prod.root,
        saving.ctx,
    )
    ready = await code_source.prepare(_ODATA, "odata", ours, saving.ctx)
    before = _rows(ready, "Orders", {})
    assert before

    theirs = await _environment(
        _ODATA,
        "odata",
        {"auth": {"type": "bearer", "token": "${env:DEV_TOKEN}"}},
        dev.root,
        saving.ctx,
    )
    asked = len(dev.requests)
    _end_workers(_ODATA)

    again = await code_source.prepare(_ODATA, "odata", ours, saving.ctx)
    assert _rows(again, "Orders", {}) == before
    assert len(dev.requests) == asked  # the other environment's service is not called

    # The other environment reads its own service, and neither save undid the other.
    other = await code_source.prepare(_ODATA, "odata", theirs, saving.ctx)
    asked = len(prod.requests)
    assert _rows(other, "Orders", {})
    assert len(prod.requests) == asked
    code_source._prepared.clear()
    _end_workers(_ODATA)
    afresh = await code_source.prepare(_ODATA, "odata", ours, saving.ctx)
    assert _rows(afresh, "Orders", {}) == before


class _SignIn:
    """A sign-in address that refuses every caller, keeping what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        asked = self.asked

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                self.rfile.read(int(self.headers["Content-Length"]))
                asked.append(self.path)
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def two_sign_ins():
    sign_ins = _SignIn(), _SignIn()
    yield sign_ins
    w.pool.stop_source(_POWERBI)
    for each in sign_ins:
        each.stop()


def _powerbi(at: _SignIn, secret: str) -> dict:
    return {
        "fabric_url": at.url,
        "auth": {
            "type": "oauth2_client_credentials",
            "token_url": f"{at.url}/token",
            "client_id": "app-id",
            "client_secret": secret,
        },
        "workspaces": ["11111111-2222-3333-4444-555555555555"],
        "activity_days": 1,
    }


def _signs_in(ready) -> None:
    """A read of the source, which signs in first and is refused."""
    export = ready.manifest.export("workspaces")
    with pytest.raises(w.CodeFailed):
        list(
            ready.worker().rows(
                export.name,
                "table",
                [],
                [],
                schema=schema_text(row_schema(ready.manifest, export)),
                takes=export.takes,
                context={"filters": [], "order_by": [], "limit": None, "columns": [], "keys": None},
            )
        )


async def test_a_worker_started_again_signs_in_at_its_own_environments_power_bi(
    saving,  # noqa: F811
    monkeypatch,
    two_sign_ins,
):
    org_vault(monkeypatch)
    monkeypatch.setenv("PROD_SECRET", "prod-secret")
    monkeypatch.setenv("DEV_SECRET", "dev-secret")
    prod, dev = two_sign_ins
    ours = await _environment(
        _POWERBI, "powerbi", _powerbi(prod, "${env:PROD_SECRET}"), prod.url, saving.ctx
    )
    ready = await code_source.prepare(_POWERBI, "powerbi", ours, saving.ctx)
    _signs_in(ready)
    assert prod.asked

    await _environment(_POWERBI, "powerbi", _powerbi(dev, "${env:DEV_SECRET}"), dev.url, saving.ctx)
    _end_workers(_POWERBI)
    asked = len(prod.asked)

    again = await code_source.prepare(_POWERBI, "powerbi", ours, saving.ctx)
    _signs_in(again)
    assert not dev.asked
    assert len(prod.asked) > asked


# --- a source saved by a release that kept its code directly under the source's folder ---------


def _as_an_earlier_release_left(source: Path, recorded: str) -> None:
    """The recorded code's files directly under the source's folder, which holds nothing else."""
    held = source / recorded
    for each in held.iterdir():
        os.replace(each, source / each.name)
    for each in source.iterdir():
        if each.is_dir():
            shutil.rmtree(each)
    assert content_hash(source) == recorded


@pytest.fixture
def schema_changes(monkeypatch):
    """Call it, and the remote's schema is another from then on."""
    real = introspect.introspect_schema

    async def changed(url, auth):
        return {**await real(url, auth), "description": "a later release of the API"}

    return lambda: monkeypatch.setattr(introspect, "introspect_schema", changed)


@pytest.mark.parametrize("tables", [True, False])
async def test_code_saved_before_an_upgrade_is_served_at_every_start(
    planes,  # noqa: F811
    remote,  # noqa: F811
    schema_changes,
    tables,
):
    plane = planes("graphql_remote", remote.url)
    server = _Server(plane, "a")
    await server.apply()
    _as_an_earlier_release_left(server.source, plane.hash)
    schema_changes()
    for _start in range(3):
        server.restart()
        served = await server.build(tables=tables)  # which asserts that the record is unchanged
        assert served or not tables
        ready = await code_source.prepare(_SOURCE, plane.source_type, server.mapping, server.ctx)
        assert ready.content_hash == plane.hash
        assert content_hash(server.code) == plane.hash
    assert not list((server.data / "orgs" / _ORG / "nodes").rglob("builtin-code-*"))


async def test_code_saved_before_an_upgrade_is_served_where_it_is_first_prepared(planes, remote):  # noqa: F811
    """Prepared with no schema build before it."""
    plane = planes("graphql_remote", remote.url)
    server = _Server(plane, "a")
    await server.apply()
    _as_an_earlier_release_left(server.source, plane.hash)
    server.restart()
    server._running()
    ready = await code_source.prepare(
        _SOURCE, plane.source_type, json.loads(plane.recorded), server.ctx
    )
    assert ready.content_hash == plane.hash


@pytest.mark.parametrize("tables", [True, False])
async def test_files_that_are_not_the_recorded_code_are_never_run(
    planes,  # noqa: F811
    remote,  # noqa: F811
    schema_changes,
    tables,
):
    plane = planes("graphql_remote", remote.url)
    server = _Server(plane, "a")
    await server.apply()
    _as_an_earlier_release_left(server.source, plane.hash)
    (server.source / "added.py").write_text("raise SystemExit('ran')\n")
    schema_changes()
    server.restart()
    assert not await server.build(tables=tables)
    with pytest.raises(BundleRefused) as refused:
        await code_source.prepare(_SOURCE, plane.source_type, server.mapping, server.ctx)
    assert refused.value.code == "codesource.builtin_not_held"
    assert not server.code.exists()


@pytest.mark.parametrize("first", ["dev", "prod"])
@pytest.mark.parametrize("changed", [True, False])
async def test_each_environment_after_an_upgrade_runs_its_own_code_or_none(
    saving,  # noqa: F811
    monkeypatch,
    two_services,
    first,
    changed,
):
    """The files are the code of the environment that saved last."""
    org_vault(monkeypatch)
    monkeypatch.setenv("PROD_TOKEN", "prod-token")
    monkeypatch.setenv("DEV_TOKEN", "dev-token")
    services = dict(zip(("prod", "dev"), two_services, strict=True))
    recorded = {}
    for name in ("dev", "prod"):
        token = {"auth": {"type": "bearer", "token": f"${{env:{name.upper()}_TOKEN}}"}}
        recorded[name] = await _environment(_ODATA, "odata", token, services[name].root, saving.ctx)
    _as_an_earlier_release_left(saving.code / _ODATA, recorded["prod"]["content_hash"])
    if changed:
        for each in two_services:  # a property more: what is read before it is read still
            each.metadata = each.metadata.replace(
                "</EntityType>", '<Property Name="Added" Type="Edm.String"/></EntityType>', 1
            )

    async def rows(name: str) -> int:
        code_source._prepared.clear()
        _end_workers(_ODATA)
        mapping = json.loads(json.dumps(recorded[name]))
        row = {"type": "odata", "mapping": mapping, "path": services[name].root, "base_url": None}
        state = SimpleNamespace(tables=[], model_db=None)
        ready = await _prepared_dev_source(
            state, "acme", _ODATA, row, saving.ctx, GraphQLRemoteConfig()
        )
        assert mapping == recorded[name]
        return len(_rows(ready, "Orders", {}))

    for name in ("dev", "prod") if first == "dev" else ("prod", "dev"):
        if name == "dev" and changed:
            with pytest.raises(BundleRefused) as refused:
                await rows(name)
            assert refused.value.code == "codesource.builtin_not_held"
        else:
            assert await rows(name)
    for name, each in services.items():
        sent = {r["headers"].get("Authorization") for r in each.requests}
        assert sent <= {f"Bearer {name}-token", None}


_ROUNDS = 40


def _start(data: str, recorded: list[str], barrier, out) -> None:
    """One process: at each round, the source's recorded code is looked for on the same folder."""
    org_files.data_dir = lambda: Path(data)
    found = []
    for n, each in enumerate(recorded):
        barrier.wait(timeout=60)
        found.append(builtin._held_as_recorded("acme", f"src-{n}", each) == each)
    out.put(found)


def test_processes_starting_at_once_after_an_upgrade_all_find_the_recorded_code(tmp_path):
    (tmp_path / "orgs/acme").mkdir(parents=True)
    recorded = []
    for n in range(_ROUNDS):
        source = tmp_path / "orgs/acme/code/builtin" / f"src-{n}"
        source.mkdir(parents=True)
        for i in range(6):
            (source / f"f{i}.py").write_text(f"{n} {i}" * 2000)
        recorded.append(content_hash(source))
    ctx = multiprocessing.get_context("spawn")
    out, barrier = ctx.Queue(), ctx.Barrier(4)
    started = [
        ctx.Process(target=_start, args=(str(tmp_path), recorded, barrier, out)) for _ in range(4)
    ]
    for each in started:
        each.start()
    found = [out.get(timeout=100) for _ in started]
    for each in started:
        each.join()
    assert found == [[True] * _ROUNDS] * 4
    for n, each in enumerate(recorded):
        assert content_hash(tmp_path / "orgs/acme/code/builtin" / f"src-{n}" / each) == each
