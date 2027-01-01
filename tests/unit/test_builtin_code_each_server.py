# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0f7c0e-3c0b-4d6a-9a53-6d0f2b1e84c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two servers on one control plane, each with its own org folder, serve a built-in source the
other one recorded (REQ-2267, REQ-1914, REQ-2006).

On cloud-dev a config apply on one server wrote graphql-demo's code with a newer generator and
recorded its hash; the other server kept the file it had and refused the source for good:

    BundleRefused: source graphql-demo: its built-in code is ..., not the ... its save recorded

Each server here is a data folder, a connector and what one process has prepared; the control
plane is the recorded mapping alone, read by each build as its JSON column gives it."""

# Requirements: REQ-2267, REQ-1914, REQ-2006

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.codesource import attach, pgwire_sidecar, source as code_source
from provisa.codesource.bundle import BundleRefused, content_hash
from provisa.core import org_files
from provisa.core.models import GraphQLRemoteConfig
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DuckDBCodeHostConnector
from provisa.graphql_remote import discovered
from tests.unit.test_builtin_code_source_create import spec_file  # noqa: F401 -- fixture
from tests.unit.test_graphql_code_source import remote  # noqa: F401 -- fixture
from tests.unit.test_odata_source import service  # noqa: F401 -- fixture
from tests.unit.test_openapi_code_source import api  # noqa: F401 -- fixture

pytestmark = pytest.mark.unit

_ORG = "acme"
_SOURCE = "shared-src"


class _Server:
    """One server: its own org folder, its version's generator, and its process's state."""

    def __init__(self, plane: _Plane, name: str) -> None:
        self.plane = plane
        self.data = plane.tmp / name
        (self.data / "orgs" / _ORG).mkdir(parents=True)
        self.source = self.data / "orgs" / _ORG / "code" / "builtin" / _SOURCE
        self.generator = plane.newer
        self.prepared: dict = {}
        self.dev: dict = {}
        self.connector = DuckDBCodeHostConnector(plane.source_type)
        self.ctx = code_source.Context(
            cache_root=self.data / "cache",
            registries=[],
            egress=[],
            admin_db=None,
            org_id=_ORG,
            model_db=None,
            bundles=self.data / "cache" / "code-bundles",
        )

    @property
    def code(self) -> Path:
        """The directory of the code the control plane records now, there or not."""
        return self.source / self.plane.hash

    def held(self) -> set[str]:
        """The content hashes of the source's code this server holds, each under its own name."""
        kept = {d.name: content_hash(d) for d in self.source.iterdir()}
        assert all(name == found for name, found in kept.items()), kept
        return set(kept)

    def _running(self) -> None:
        """The process from here on is this server's."""

        async def _context(_state):
            return self.ctx

        patch = self.plane.monkeypatch
        patch.setattr(org_files, "data_dir", lambda: self.data)
        patch.setattr(code_source, "_prepared", self.prepared)
        patch.setattr(code_source, "context_for", _context)
        patch.setattr(codehost_connectors, "_DEV", self.dev)
        patch.setattr(discovered, "write_code", self.generator)

    async def apply(self) -> None:
        """A config apply: the code written here, its hash recorded in the control plane."""
        self._running()
        self.prepared.clear()
        mapping = dict(self.plane.declared)
        await attach.seed_config_declared_builtin(
            _SOURCE,
            self.plane.source_type,
            mapping,
            self.plane.path,
            self.ctx,
            GraphQLRemoteConfig(),
            base_url=None,
        )
        self.plane.recorded = json.dumps(mapping)

    async def build(self, *, tables: bool = True) -> bool:
        """The schema build at the control plane's record; whether the source is served here."""
        self._running()
        self.mapping = json.loads(self.plane.recorded)
        table = {
            "source_id": _SOURCE,
            "schema_name": "s",
            "table_name": "t",
            "id": 1,
            "cache_ttl": None,
            "columns": [],
        }
        state = SimpleNamespace(
            runtime_sources={
                _SOURCE: {
                    "type": self.plane.source_type,
                    "mapping": self.mapping,
                    "path": self.plane.path,
                    "base_url": None,
                }
            },
            federation_engine=SimpleNamespace(
                engine=SimpleNamespace(scan_connectors={self.plane.source_type: self.connector}),
                drop_source=lambda *_args, **_kwargs: None,  # no engine attached it
            ),
            tables=[table] if tables else [],
            model_db=None,
            config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
        )
        await attach._prepare_dev(state)
        # A build reads the record and never changes it: no other server has to build again.
        assert self.mapping == json.loads(self.plane.recorded)
        return self.connector.dev_ready(_SOURCE)

    def restart(self, generator=None) -> None:
        """The process ends and another starts over the same folder, of ``generator``'s version."""
        self.prepared, self.dev = {}, {}
        self.connector = DuckDBCodeHostConnector(self.plane.source_type)
        if generator is not None:
            self.generator = generator


class _Plane:
    """The one control plane: what is declared, and what the last apply recorded."""

    def __init__(self, tmp, monkeypatch, source_type: str, path: str) -> None:
        self.tmp, self.monkeypatch = tmp, monkeypatch
        self.source_type, self.path = source_type, path
        self.declared: dict = {}
        self.recorded = ""
        self.newer = discovered.write_code
        newer = self.newer

        def older(code_dir, config):
            """The older version's generator: one file the newer one does not write."""
            written = newer(code_dir, config)
            (code_dir / "older.txt").write_text("written by the older version\n")
            return written

        self.older = older

    @property
    def hash(self) -> str:
        return json.loads(self.recorded)["content_hash"]


@pytest.fixture
def planes(tmp_path, monkeypatch):
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: _ORG)
    return lambda source_type, path: _Plane(tmp_path, monkeypatch, source_type, path)


async def _both_at_the_older_code(plane: _Plane) -> tuple[_Server, _Server]:
    """Two servers of the older version, both serving the code it writes."""
    a, b = _Server(plane, "a"), _Server(plane, "b")
    a.generator = b.generator = plane.older
    await b.apply()
    await a.apply()
    assert await a.build() and await b.build()
    return a, b


async def test_a_server_holding_the_older_file_serves_the_code_another_recorded(planes, remote):  # noqa: F811
    plane = planes("graphql_remote", remote.url)
    a, b = await _both_at_the_older_code(plane)
    older = plane.hash
    a.restart(plane.newer)
    b.restart(plane.newer)
    await a.apply()
    assert plane.hash != older and b.held() == {older}

    assert await b.build()
    assert b.held() == {older, plane.hash}
    assert b.connector.dev_source(_SOURCE).prepared.content_hash == plane.hash
    assert await a.build()
    assert not list((b.data / "orgs" / _ORG / "nodes").rglob("builtin-code-*"))  # nothing left


async def test_while_two_versions_run_only_the_version_that_recorded_serves_the_source(
    planes,
    remote,  # noqa: F811
    caplog,
):
    plane = planes("graphql_remote", remote.url)
    a, b = await _both_at_the_older_code(plane)
    older = plane.hash
    a.restart(plane.newer)
    await a.apply()  # a is upgraded and applies; b still runs the older version
    newer = plane.hash
    assert await a.build()
    b.restart()
    assert not await b.build()
    assert b.held() == {older}  # its code is left as it was, and not run
    assert f"does not hold the built-in code {newer} its save recorded" in caplog.text
    # What prepares it outside a build refuses it the same way.
    with pytest.raises(BundleRefused) as refused:
        await code_source.prepare(_SOURCE, plane.source_type, b.mapping, b.ctx)
    assert refused.value.code == "codesource.builtin_not_held"

    b.restart(plane.newer)  # b is upgraded too: its first build generates the recorded code
    assert await b.build()
    assert b.held() == {older, newer}


async def test_an_older_server_applying_after_a_newer_one_is_served_where_its_code_is_held(
    planes,
    remote,  # noqa: F811
):
    """A server that held the recorded code before it was upgraded runs exactly that code; one of
    the newer version that never held it is refused until it applies."""
    plane = planes("graphql_remote", remote.url)
    a, b = await _both_at_the_older_code(plane)
    older = plane.hash
    a.restart(plane.newer)
    await a.apply()
    newer = plane.hash
    c = _Server(plane, "c")
    assert await c.build()
    await b.apply()
    assert plane.hash == older
    assert await b.build()
    a.restart()
    assert await a.build()
    assert a.connector.dev_source(_SOURCE).prepared.content_hash == older
    c.restart()
    assert not await c.build()
    assert c.held() == {newer}

    await a.apply()
    assert await a.build()
    b.restart(plane.newer)
    assert await b.build()


async def test_a_changed_file_is_replaced_by_the_recorded_code_and_never_run(planes, remote):  # noqa: F811
    plane = planes("graphql_remote", remote.url)
    a = _Server(plane, "a")
    await a.apply()
    (a.code / discovered.CONFIG_FILE).write_text('{"changed": true}')
    (a.code / "added.py").write_text("raise SystemExit('ran')\n")
    (a.code / "added").mkdir()
    (a.code / "added" / "more.py").write_text("raise SystemExit('ran')\n")
    assert await a.build()
    assert content_hash(a.code) == plane.hash


async def test_a_changed_file_whose_code_cannot_be_generated_now_stays_refused(
    planes,
    remote,  # noqa: F811
    monkeypatch,
    caplog,
):
    from provisa.graphql_remote import introspect

    plane = planes("graphql_remote", remote.url)
    a = _Server(plane, "a")
    await a.apply()
    entry = a.code / discovered.CONFIG_FILE
    entry.write_text('{"changed": true}')

    async def _down(url, auth):
        raise OSError("the remote is down")

    with monkeypatch.context() as down:
        down.setattr(introspect, "introspect_schema", _down)
        with caplog.at_level(logging.WARNING):
            assert not await a.build()
    assert "the remote is down" in caplog.text and plane.hash in caplog.text
    assert entry.read_text() == '{"changed": true}'
    assert await a.build()  # the next build, the remote answering


async def test_a_source_with_no_table_yet_is_discovered_on_the_server_that_did_not_save_it(
    planes,
    remote,  # noqa: F811
):
    plane = planes("graphql_remote", remote.url)
    a, b = _Server(plane, "a"), _Server(plane, "b")
    await a.apply()
    await b.build(tables=False)
    ready = await code_source.prepare(_SOURCE, plane.source_type, b.mapping, b.ctx)
    assert ready.content_hash == plane.hash
    assert ready.manifest.export("authors") is not None


@pytest.mark.parametrize("source_type", ["openapi", "odata"])
async def test_every_built_in_is_generated_again_from_its_record_as_it_was_saved(
    planes,
    spec_file,  # noqa: F811
    service,  # noqa: F811
    source_type,
):
    """An OData save keeps its capability and write settings in the record it is generated from."""
    plane = planes(source_type, str(spec_file) if source_type == "openapi" else service.root)
    a, b = _Server(plane, "a"), _Server(plane, "b")
    await b.apply()
    # An OpenAPI source's code is data alone; an OData source's holds Python.
    written = min(p for p in b.code.iterdir() if p.is_file())
    written.write_text("# an older generator's\n")
    await a.apply()
    assert await b.build()
    assert content_hash(b.code) == plane.hash
