# Copyright (c) 2026 Kenneth Stott
# Canary: 11cf66b5-6b2f-4511-a079-c6897c432941
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2016: a named demo's setup.yaml runs once per control plane, in order, through the API; the
first step that fails stops it, naming the step. A demo's demo.yaml names the optional groups it
needs installed, and start-ui-install.sh installs them for that demo alone."""

# Requirements: REQ-2016

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import httpx
import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]
_LAUNCHER = (_REPO / "start-ui-install.sh").read_text()


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = _script("run_demo_setup")
extras = _script("demo_extras")


class _Server:
    """The API calls a setup makes, answered as a server answers them, and recorded."""

    def __init__(self, done: list[str], fail: str | None = None) -> None:
        self.done = done
        self.fail = fail
        self.calls: list[str] = []
        self.stored: list | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/admin/settings/catalog" and request.method == "GET":
            setting = {"key": setup.SETTING, "value": self.done}
            return httpx.Response(200, json={"cards": [{"id": "bootstrap", "settings": [setting]}]})
        if path == "/admin/settings/catalog":
            self.stored = json.loads(request.content)["values"][setup.SETTING]
            return httpx.Response(200, json={"updated": [setup.SETTING]})
        if path.startswith("/admin/profilers/"):
            self.calls.append(path)
            error = "it broke" if self.fail is not None and self.fail in path else None
            return httpx.Response(
                200,
                json=[
                    {"table": "customers", "run_id": "r1", "error": None},
                    {"table": "orders", "run_id": None if error else "r2", "error": error},
                ],
            )
        query = json.loads(request.content)["query"]
        if "__schema" in query:
            fields = [
                {"name": "sonnets__embedLines", "type": {"kind": "SCALAR", "name": "JSON"}},
                {"name": "sonnets__linkEchoes", "type": {"kind": "SCALAR", "name": "JSON"}},
            ]
            return httpx.Response(
                200, json={"data": {"__schema": {"mutationType": {"fields": fields}}}}
            )
        self.calls.append(query)
        if self.fail is not None and self.fail in query:
            return httpx.Response(200, json={"errors": [{"message": "it broke"}]})
        if "refreshMv" in query:
            return httpx.Response(
                200, json={"data": {"refreshMv": {"success": True, "message": "refreshed"}}}
            )
        field = query.split("{", 1)[1].split()[0]
        return httpx.Response(200, json={"data": {field: [{"rows_affected": 3}]}})


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    home = tmp_path / "sonnets"
    home.mkdir()
    (home / "setup.yaml").write_text(
        yaml.safe_dump(
            {
                "steps": [
                    {"command": "embed_lines"},
                    {"command": "link_echoes"},
                    {"refresh": "theme_time"},
                ]
            }
        )
    )
    return home


def _run(monkeypatch, demo: Path, server: _Server) -> int:
    real = httpx.Client

    def _client(**kw):
        return real(transport=httpx.MockTransport(server), **kw)

    monkeypatch.setattr(setup.httpx, "Client", _client)
    return setup.run(demo, "http://provisa.test")


def test_the_steps_run_in_order_and_the_demo_is_marked_set_up(monkeypatch, demo):
    server = _Server(done=["weblogs"])
    assert _run(monkeypatch, demo, server) == 0
    assert [c.split("{", 2)[1].split()[0] for c in server.calls] == [
        "sonnets__embedLines",
        "sonnets__linkEchoes",
        "refreshMv(mvId:",
    ]
    assert 'refreshMv(mvId: "view-views.view_theme_time")' in server.calls[2]
    assert server.stored == ["weblogs", "sonnets"]


def test_a_demo_already_set_up_runs_nothing(monkeypatch, demo):
    server = _Server(done=["sonnets"])
    assert _run(monkeypatch, demo, server) == 0
    assert server.calls == [] and server.stored is None


def test_the_first_step_that_fails_stops_the_run_naming_it(monkeypatch, demo, capsys):
    server = _Server(done=[], fail="linkEchoes")
    assert _run(monkeypatch, demo, server) == 1
    assert len(server.calls) == 2  # the view is never built
    assert server.stored is None  # and the demo is not marked set up
    assert "{'command': 'link_echoes'}" in capsys.readouterr().err


def test_a_step_that_is_neither_a_command_nor_a_refresh_is_refused(tmp_path):
    (tmp_path / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"sql": "SELECT 1"}]}))
    with pytest.raises(
        SystemExit, match="'profile: <profiler>', 'scan: <url>', 'environment.* or 'client"
    ):
        setup.steps(tmp_path)


def _client_demo(tmp_path: Path, script: str) -> Path:
    (tmp_path / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"client": "pulls.py"}]}))
    (tmp_path / "pulls.py").write_text(script)
    return tmp_path


def test_a_client_step_runs_the_demo_s_script_told_where_the_server_is(monkeypatch, tmp_path):
    """REQ-2067: the provisioning demo's setup pulls over Arrow Flight from the server it is set
    up on, and what the client writes to the demo's stores is theirs."""
    out = tmp_path / "told.txt"
    demo = _client_demo(
        tmp_path,
        "import os, pathlib\n"
        f"pathlib.Path({str(out)!r}).write_text("
        "os.environ['PROVISA_URL'] + ' ' + os.environ['PROVISA_FLIGHT'])\n",
    )
    server = _Server(done=[])
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(demo, "http://provisa.test", flight="grpc://127.0.0.1:8815") == 0
    assert out.read_text() == "http://provisa.test grpc://127.0.0.1:8815"
    assert server.stored == [tmp_path.resolve().name]


def test_a_client_that_fails_fails_its_step_naming_it(monkeypatch, tmp_path, capsys):
    demo = _client_demo(tmp_path, "raise SystemExit(3)\n")
    server = _Server(done=[])
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(demo, "http://provisa.test", flight="grpc://127.0.0.1:8815") == 1
    assert "pulls.py exited 3" in capsys.readouterr().err
    assert server.stored is None


def test_a_client_step_needs_the_servers_flight_address(monkeypatch, tmp_path, capsys):
    demo = _client_demo(tmp_path, "")
    server = _Server(done=[])
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(demo, "http://provisa.test") == 1
    assert "--flight" in capsys.readouterr().err


def test_a_client_step_names_a_script_of_the_demo(tmp_path):
    (tmp_path / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"client": "gone.py"}]}))
    with pytest.raises(SystemExit, match="a client step names a script of the demo's"):
        setup.steps(tmp_path)


def test_the_launcher_tells_the_setup_where_its_flight_is():
    set_up = _LAUNCHER[_LAUNCHER.index("scripts/run_demo_setup.py") :][:400]
    assert '--flight "grpc://localhost:$FLIGHT_PORT"' in set_up
    assert 'export FLIGHT_PORT="${FLIGHT_PORT:-8815}"' in _LAUNCHER


def test_an_environment_step_creates_it_in_the_active_org(monkeypatch, tmp_path):
    """REQ-2053: a demo's environments are made as the Environments page makes them."""
    home = tmp_path / "testdata"
    home.mkdir()
    (home / "setup.yaml").write_text(
        yaml.safe_dump({"steps": [{"environment": {"name": "dev", "data_mode": "test_fake"}}]})
    )
    made: list[tuple[str, dict]] = []

    class _EnvServer(_Server):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/me":
                return httpx.Response(200, json={"active_org_id": "acme"})
            if request.url.path.endswith("/environments"):
                body = json.loads(request.content)
                made.append((request.url.path, body))
                return httpx.Response(200, json={"environment": body})
            return super().__call__(request)

    server = _EnvServer(done=[])
    assert _run(monkeypatch, home, server) == 0
    assert made == [("/admin/orgs/acme/environments", {"name": "dev", "data_mode": "test_fake"})]
    assert server.stored == ["testdata"]


def test_an_environment_step_names_its_name_and_data_mode(tmp_path):
    (tmp_path / "setup.yaml").write_text(
        yaml.safe_dump({"steps": [{"environment": {"name": "dev"}}]})
    )
    with pytest.raises(SystemExit, match="names its name and data_mode"):
        setup.steps(tmp_path)


def test_environments_only_runs_the_environment_steps_alone(monkeypatch, demo):
    (demo / "setup.yaml").write_text(
        yaml.safe_dump(
            {
                "steps": [
                    {"command": "embed_lines"},
                    {"environment": {"name": "dev", "data_mode": "test_fake"}},
                ]
            }
        )
    )
    made: list[str] = []

    class _EnvServer(_Server):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/me":
                return httpx.Response(200, json={"active_org_id": "acme"})
            if request.url.path.endswith("/environments"):
                made.append(json.loads(request.content)["name"])
                return httpx.Response(200, json={"environment": json.loads(request.content)})
            return super().__call__(request)

    server = _EnvServer(done=[])
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(demo, "http://provisa.test", environments_only=True) == 0
    assert made == ["dev"] and server.calls == []  # the command ran at the bundle build
    assert server.stored == ["sonnets"]


def test_a_demo_with_no_setup_has_nothing_to_run(tmp_path):
    assert setup.steps(tmp_path) == []


def test_the_sonnets_setup_names_its_own_commands_and_views():
    home = _REPO / "demo" / "named" / "sonnets"
    config = yaml.safe_load((home / "config.yaml").read_text())
    commands = {f["name"] for f in config["functions"]}
    stored = {v["id"] for v in config["views"] if v.get("materialize")}
    for step in setup.steps(home):
        if "command" in step:
            assert step["command"] in commands, step
        else:
            assert step["refresh"] in stored, step


def test_a_demo_s_extras_are_the_packages_of_the_groups_it_names(tmp_path):
    groups = tomllib.loads((_REPO / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    # sonnets names the vector group (its local sentence-transformers embedding model).
    assert groups["vector"]
    assert extras.requirements(_REPO / "demo" / "named" / "sonnets") == groups["vector"]
    assert extras.requirements(_REPO / "demo" / "named" / "weblogs") == []
    (tmp_path / "demo.yaml").write_text("extras: [nosuch]\n")
    with pytest.raises(SystemExit, match="'nosuch'"):
        extras.requirements(tmp_path)


def test_the_launcher_installs_a_demo_s_extras_before_the_server_and_sets_it_up_after():
    install = _LAUNCHER.index("scripts/demo_extras.py")
    started = _LAUNCHER.index('"$SCRIPT_DIR/.venv/bin/uvicorn" main:app')
    healthy = _LAUNCHER.index('echo "Backend healthy (PID $BACKEND_PID)"')
    set_up = _LAUNCHER.index("scripts/run_demo_setup.py")
    assert install < started < healthy < set_up


def _sonnets_search() -> dict:
    """The sonnets demo's lines_like search as registered: its columns under their column
    names, its collection without the per-run namespace."""
    config = yaml.safe_load((_REPO / "demo" / "named" / "sonnets" / "config.yaml").read_text())
    [search] = [t for t in config["tables"] if t["table"] == "lines_like"]
    return {
        "table_name": search["table"],
        "query_template": search["query_template"].replace("${env:SONNETS_QDRANT_NS}", ""),
        "columns": [
            {
                "native_filter_type": None,
                "native_filter_required": False,
                **c,
                "column_name": c["name"],
            }
            for c in search["columns"]
        ],
    }


async def _planned(monkeypatch, given: dict) -> dict:
    from provisa.qdrant import table as qdrant_table

    async def embedded(_state, _table, _column, value, model):
        assert model == "sentence-transformers/all-MiniLM-L6-v2"
        return [float(len(value))]

    monkeypatch.setattr(qdrant_table, "_vector", embedded)
    return await qdrant_table.plan(None, _sonnets_search(), given)


@pytest.mark.asyncio
async def test_link_echoes_asks_for_each_line_s_nearest_lines_in_other_sonnets(monkeypatch):
    """link_echoes's join feeds lines_like a line's words and sonnet, and takes 3 (REQ-2099)."""
    request = await _planned(
        monkeypatch,
        {"query": "Then thou alone kingdoms of hearts shouldst owe.", "sonnet": 36, "k": 3},
    )
    assert (request["collection"], request["using"], request["limit"]) == (
        "sonnet_lines",
        "text",
        3,
    )
    assert request["query"] == [48.0]
    assert request["filter"] == {"must_not": [{"key": "sonnet_number", "match": {"value": 36}}]}


@pytest.mark.asyncio
async def test_link_echoes_reads_the_points_embed_lines_wrote_and_a_theme_leaves_no_sonnet_out(
    monkeypatch,
):
    """The points link_echoes searches are the ones embed_lines writes before it; a theme's search,
    which gives no sonnet, leaves none out."""
    steps = yaml.safe_load((_REPO / "demo" / "named" / "sonnets" / "setup.yaml").read_text())[
        "steps"
    ]
    assert steps.index({"command": "embed_lines"}) < steps.index({"command": "link_echoes"})
    request = await _planned(monkeypatch, {"query": "the ravages of time", "k": 20})
    assert request["collection"] == "sonnet_lines"
    assert (request["filter"], request["limit"]) == (None, 20)


def test_a_profile_step_runs_the_profiler_for_every_member_table(monkeypatch, tmp_path):
    """REQ-2052: a demo's profiler is run at its template build, so its sandboxes carry the runs."""
    home = tmp_path / "profiling"
    home.mkdir()
    (home / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"profile": "harbor-profiler"}]}))
    server = _Server(done=[])
    assert _run(monkeypatch, home, server) == 0
    assert server.calls == ["/admin/profilers/harbor-profiler/run"]
    assert server.stored == ["profiling"]


def test_a_profile_run_that_fails_for_a_table_fails_the_step_naming_it(
    monkeypatch, tmp_path, capsys
):
    home = tmp_path / "profiling"
    home.mkdir()
    (home / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"profile": "harbor-profiler"}]}))
    server = _Server(done=[], fail="harbor-profiler")
    assert _run(monkeypatch, home, server) == 1
    assert server.stored is None
    assert "orders: it broke" in capsys.readouterr().err


class _CarriedServer(_Server):
    """A bundled demo's server: the runs its bundle carries are loaded, or refused by name."""

    def __init__(self, refused: str | None = None) -> None:
        super().__init__(done=[])
        self.refused = refused

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == setup.CARRIED_RUNS:
            self.calls.append(request.url.path)
            if self.refused is not None:
                return httpx.Response(404, json={"error": {"message": self.refused}})
            return httpx.Response(200, json={"loaded": ["customers_7_profile_runs"]})
        if request.url.path == "/auth/me":
            return httpx.Response(200, json={"active_org_id": "acme"})
        if request.url.path.endswith("/environments"):
            self.calls.append(request.url.path)
            return httpx.Response(200, json={"environment": json.loads(request.content)})
        return super().__call__(request)


def _profiling(tmp_path: Path) -> Path:
    home = tmp_path / "profiling"
    home.mkdir()
    steps = [
        {"profile": "harbor-profiler"},
        {"client": "setup_drift.py"},
        {"profile": "harbor-profiler"},
        {"environment": {"name": "dev", "data_mode": "test_fake"}},
    ]
    (home / "setup.yaml").write_text(yaml.safe_dump({"steps": steps}))
    (home / "setup_drift.py").write_text("")
    return home


def test_a_bundled_demo_loads_the_runs_its_bundle_carries_once_in_place_of_profiling(
    monkeypatch, tmp_path
):
    """REQ-2052 (A FIRST RUN IS SEEDED): a bundle's demo started here has the runs its build
    measured -- the first and the drift run -- as its hosted template does, not two runs of the
    data as setup left it."""
    server = _CarriedServer()
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(_profiling(tmp_path), "http://provisa.test", environments_only=True) == 0
    assert server.calls == [setup.CARRIED_RUNS, "/admin/orgs/acme/environments"]


def test_a_bundle_whose_runs_are_refused_fails_the_start_naming_why(monkeypatch, tmp_path, capsys):
    refusal = "the bundle carries no profile runs (profile_results.json): rebuild it"
    server = _CarriedServer(refused=refusal)
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    assert setup.run(_profiling(tmp_path), "http://provisa.test", environments_only=True) == 1
    assert server.stored is None
    assert refusal in capsys.readouterr().err


# -- REQ-2201: a document scanned for terms at the build, carried in the bundle -------------------

_RULE = (
    "https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311"
)


class _ScanServer(_Server):
    """The glossary's Find terms as a server answers it: a scan that runs ``polls`` reads, then
    ends ``ending`` (``done`` with two drafts, or ``failed`` naming why)."""

    def __init__(self, polls: int = 2, ending: str = "done") -> None:
        super().__init__(done=[])
        self.polls = polls
        self.ending = ending
        self.started: list[dict] = []
        self.kept: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == setup.SCANS and request.method == "POST":
            self.started.append(json.loads(request.content))
            return httpx.Response(200, json={"scan": {"id": 9, "status": "running"}})
        if path == f"{setup.SCANS}/9":
            self.calls.append(path)
            if len(self.calls) < self.polls:
                return httpx.Response(200, json={"scan": {"status": "running"}, "drafts": []})
            drafts = [{"name": "transaction in currency"}, {"name": "business day"}]
            error = "cancelled by alice" if self.ending == "failed" else None
            return httpx.Response(
                200,
                json={
                    "scan": {"status": self.ending, "error": error, "document_id": 4},
                    "drafts": drafts,
                },
            )
        if path.startswith(setup.DOCUMENTS) and request.method == "PATCH":
            self.kept.append((path, json.loads(request.content)))
            return httpx.Response(200, json={"id": 4, "status": "kept"})
        if path == setup.CARRIED_SCANS:
            self.calls.append(path)
            return httpx.Response(200, json={"loaded": [_RULE]})
        if path == "/auth/me":
            return httpx.Response(200, json={"active_org_id": "acme"})
        if path.endswith("/environments"):
            self.calls.append(path)
            return httpx.Response(200, json={"environment": json.loads(request.content)})
        return super().__call__(request)


def _scanning(tmp_path: Path, scan: "str | dict" = _RULE) -> Path:
    home = tmp_path / "bsa"
    home.mkdir()
    steps = [{"scan": scan}, {"environment": {"name": "dev", "data_mode": "test_fake"}}]
    (home / "setup.yaml").write_text(yaml.safe_dump({"steps": steps}))
    return home


def _serve(monkeypatch, server: _Server) -> None:
    real = httpx.Client
    monkeypatch.setattr(
        setup.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    monkeypatch.setattr(setup, "_SCAN_POLL_S", 0)


def test_a_scan_step_scans_the_document_at_its_address_and_waits_for_the_scan_to_end(
    monkeypatch, tmp_path, capsys
):
    server = _ScanServer(polls=3)
    _serve(monkeypatch, server)
    assert setup.run(_scanning(tmp_path), "http://provisa.test") == 0
    assert server.started == [{"url": _RULE}]
    assert server.calls[:3] == [f"{setup.SCANS}/9"] * 3
    assert f"scan {_RULE}: done, 2 candidate terms" in capsys.readouterr().out
    assert server.stored == ["bsa"]


def test_a_scan_that_stops_fails_the_setup_naming_why(monkeypatch, tmp_path, capsys):
    server = _ScanServer(ending="failed")
    _serve(monkeypatch, server)
    assert setup.run(_scanning(tmp_path), "http://provisa.test") == 1
    assert "the scan stopped: cancelled by alice" in capsys.readouterr().err
    assert server.stored is None


def test_a_bundled_demo_loads_the_scans_its_bundle_carries_in_place_of_scanning(
    monkeypatch, tmp_path
):
    """REQ-2201: a bundle's demo started here opens the scan its build made; nothing asks a
    model."""
    server = _ScanServer()
    _serve(monkeypatch, server)
    assert setup.run(_scanning(tmp_path), "http://provisa.test", environments_only=True) == 0
    assert server.started == []
    assert server.calls == [setup.CARRIED_SCANS, "/admin/orgs/acme/environments"]


def test_a_scan_step_names_the_domains_its_terms_are_curated_in(monkeypatch, tmp_path):
    """A demo in domains names them: a scan with none is refused there, as Find terms refuses."""
    server = _ScanServer()
    _serve(monkeypatch, server)
    home = _scanning(tmp_path, scan={"url": _RULE, "domains": ["bank"]})
    assert setup.run(home, "http://provisa.test") == 0
    assert server.started == [{"url": _RULE, "domains": ["bank"]}]


def test_a_scan_step_that_says_keep_keeps_the_scanned_document_as_a_steward_does(
    monkeypatch, tmp_path, capsys
):
    """REQ-2185: the build keeps the document through the library's own keep, so the bundle
    carries it kept and an assistant in every sandbox finds its passages."""
    server = _ScanServer()
    _serve(monkeypatch, server)
    home = _scanning(tmp_path, scan={"url": _RULE, "domains": ["bank"], "keep": True})
    assert setup.run(home, "http://provisa.test") == 0
    assert server.started == [{"url": _RULE, "domains": ["bank"]}]
    assert server.kept == [(f"{setup.DOCUMENTS}/4", {"status": "kept"})]
    assert f"scan {_RULE}: done, 2 candidate terms; document 4 kept" in capsys.readouterr().out


def test_a_scan_step_without_keep_leaves_the_document_proposed(monkeypatch, tmp_path):
    server = _ScanServer()
    _serve(monkeypatch, server)
    assert (
        setup.run(
            _scanning(tmp_path, scan={"url": _RULE, "domains": ["bank"]}), "http://provisa.test"
        )
        == 0
    )
    assert server.kept == []


def test_a_keep_the_library_refuses_fails_the_setup_naming_why(monkeypatch, tmp_path, capsys):
    class Refusing(_ScanServer):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.method == "PATCH":
                return httpx.Response(409, json={"message": "document 4 is already kept"})
            return super().__call__(request)

    server = Refusing()
    _serve(monkeypatch, server)
    home = _scanning(tmp_path, scan={"url": _RULE, "domains": ["bank"], "keep": True})
    assert setup.run(home, "http://provisa.test") == 1
    assert "HTTP 409" in capsys.readouterr().err
    assert server.stored is None


@pytest.mark.parametrize(
    "scan",
    [
        {"url": _RULE},
        {"url": _RULE, "domains": []},
        {"url": _RULE, "domains": "bank"},
        {"url": _RULE, "domains": ["bank"], "keep": False},
        {"url": _RULE, "domains": ["bank"], "keep": "yes"},
    ],
)
def test_a_scan_step_s_domains_are_a_list_of_some(tmp_path, scan):
    with pytest.raises(SystemExit, match="domains: \\[<domain>"):
        setup.steps(_scanning(tmp_path, scan=scan))


def test_a_scan_step_names_a_document_s_https_address(tmp_path):
    with pytest.raises(SystemExit, match="a scan step names a document's https:// address"):
        setup.steps(_scanning(tmp_path, scan="ecfr.gov/title-31"))
