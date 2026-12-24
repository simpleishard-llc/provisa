# Copyright (c) 2026 Kenneth Stott
# Canary: 6caffbdc-23f5-437a-8079-542709ce974b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a demo sandbox's DuckDB file is opened by one process only -- the sandbox tier, which
serves the sandbox-tier orgs and nothing else -- and the UI server sends each request to the tier
that serves its org."""

# Requirements: REQ-2006

from __future__ import annotations

import pytest

from provisa.api.errors import ApiError
from provisa.api.sandbox_tier import (
    is_sandbox_tier_org,
    is_template_org,
    new_sandbox_org_id,
    require_this_tier,
    template_org_id,
)
from provisa.core.org_ids import is_org_id
from provisa.core.regions import DEFAULT_REGION


def test_a_sandbox_and_a_template_are_org_ids_of_the_sandbox_tier_and_never_each_other():
    sandbox = new_sandbox_org_id()
    template = template_org_id("weblogs")
    assert is_org_id(sandbox) and is_org_id(template)
    assert is_sandbox_tier_org(sandbox) and is_sandbox_tier_org(template)
    assert is_template_org(template) and not is_template_org(sandbox)
    assert not is_sandbox_tier_org("acme") and not is_sandbox_tier_org("sandbox")
    assert len({new_sandbox_org_id() for _ in range(100)}) == 100


@pytest.mark.parametrize(
    ("tier", "org", "served"),
    [
        ("true", "sbx0123456789ab", True),
        ("true", "sbxtplweblogs", True),
        ("true", "acme", False),
        ("false", "acme", True),
        ("false", "sbx0123456789ab", False),
    ],
)
def test_each_tier_builds_its_own_orgs_only(monkeypatch, tier, org, served):
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", tier)
    if served:
        require_this_tier(org)
        return
    with pytest.raises(ApiError) as refused:
        require_this_tier(org)
    assert refused.value.status_code == 421
    assert refused.value.code == "sandbox.wrong_tier"


def test_an_unset_tier_is_the_deployments_and_a_bad_value_is_refused(monkeypatch):
    monkeypatch.delenv("PROVISA_SANDBOX_TIER", raising=False)
    require_this_tier("acme")
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "yes")
    with pytest.raises(ValueError, match="PROVISA_SANDBOX_TIER"):
        require_this_tier("acme")


def test_the_ui_server_sends_a_sandbox_and_a_demo_opening_to_the_sandbox_tier(monkeypatch):
    import provisa.ui_server as ui_server

    monkeypatch.setattr(ui_server, "API_BASE_URL", "http://provisa:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", "http://provisa-sandbox:8000")
    main, tier = "http://provisa:8000", "http://provisa-sandbox:8000"
    route = ui_server.api_base_for
    assert route("data/sql", {"host": "sbx0123456789ab.provisa.dev"}) == tier
    assert (
        route("data/sql", {"host": "cloud.provisa.dev", "x-org-provisa": "sbxtplweblogs"}) == tier
    )
    assert route("public/demos/weblogs", {"host": "cloud.provisa.dev"}) == tier
    assert route("sandboxes/weblogs", {"host": "cloud.provisa.dev"}) == tier
    assert route("data/sql", {"host": "acme.provisa.dev"}) == main
    assert route("data/sql", {"host": "cloud.provisa.dev", "x-org-provisa": "acme"}) == main
    assert route("auth/me", {"host": "cloud.provisa.dev"}) == main


def test_a_regions_demo_and_its_sandboxes_reach_the_node_of_its_region(monkeypatch):
    """REQ-2068: a demo whose model selects regions is opened by the regions tier's node of its
    visitor region, and a sandbox (``sbxr`` + region + hex) is served by the node its id names;
    every other demo and sandbox as before."""
    import provisa.ui_server as ui_server

    us, warehouse = (
        "http://provisa-sandbox-regions:8100",
        "http://provisa-sandbox-regions-warehouse:8100",
    )
    monkeypatch.setattr(ui_server, "API_BASE_URL", "http://provisa:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", "http://provisa-sandbox:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_REGIONS_NODES", {"us": us, "warehouse": warehouse})
    monkeypatch.setattr(
        ui_server, "SANDBOX_REGIONS_DEMOS", {"retail": "us", "banking": "warehouse"}
    )
    tier = "http://provisa-sandbox:8000"
    route = ui_server.api_base_for
    assert route("public/demos/retail", {"host": "cloud.provisa.dev"}) == us
    assert route("sandboxes/retail", {"host": "cloud.provisa.dev"}) == us
    assert route("public/demos/banking", {"host": "cloud.provisa.dev"}) == warehouse
    assert route("data/sql", {"host": "sbxrus0123456789ab.provisa.dev"}) == us
    assert route("data/sql", {"host": "sbxrwarehouse0123456789ab.provisa.dev"}) == warehouse
    assert route("public/demos/weblogs", {"host": "cloud.provisa.dev"}) == tier
    assert route("public/demos/retailer", {"host": "cloud.provisa.dev"}) == tier
    assert route("data/sql", {"host": "sbx0123456789ab.provisa.dev"}) == tier


def test_a_regions_route_with_no_node_is_refused_by_name(monkeypatch):
    """REQ-2068: a regions sandbox whose region has no node, or a regions demo whose region has
    none, is refused naming the region -- never served by the ordinary sandbox tier, which holds
    neither."""
    import provisa.ui_server as ui_server

    monkeypatch.setattr(ui_server, "API_BASE_URL", "http://provisa:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", "http://provisa-sandbox:8000")
    monkeypatch.setattr(
        ui_server, "SANDBOX_REGIONS_NODES", {"us": "http://provisa-sandbox-regions:8100"}
    )
    monkeypatch.setattr(
        ui_server, "SANDBOX_REGIONS_DEMOS", {"retail": "us", "banking": "warehouse"}
    )
    route = ui_server.api_base_for
    with pytest.raises(ui_server.RegionUnrouted, match="'warehouse'"):
        route("data/sql", {"host": "sbxrwarehouse0123456789ab.provisa.dev"})
    with pytest.raises(ui_server.RegionUnrouted, match="'warehouse'"):
        route("public/demos/banking", {"host": "cloud.provisa.dev"})


def test_a_regions_node_mints_sandbox_ids_naming_its_region_and_reaps_only_its_own(monkeypatch):
    from provisa.api import demo_region_seed
    from provisa.api.sandbox_tier import is_this_nodes_sandbox
    from provisa.core.org_ids import (
        is_regions_sandbox,
        is_sandbox_tier_org,
        is_template_org,
        regions_sandbox_region,
    )

    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    monkeypatch.setattr(demo_region_seed, "here", lambda: "warehouse")
    org = new_sandbox_org_id()
    assert is_regions_sandbox(org) and is_sandbox_tier_org(org) and not is_template_org(org)
    assert regions_sandbox_region(org) == "warehouse"
    assert is_this_nodes_sandbox(org)
    assert not is_this_nodes_sandbox("sbxrus0123456789ab")
    monkeypatch.setattr(demo_region_seed, "here", lambda: "us")
    assert is_this_nodes_sandbox("sbxrus0123456789ab") and not is_this_nodes_sandbox(org)
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    plain = new_sandbox_org_id()
    assert not is_regions_sandbox(plain) and is_this_nodes_sandbox(plain)
    assert not is_this_nodes_sandbox(org)


def test_with_no_sandbox_tier_everything_reaches_the_deployments_api(monkeypatch):
    import provisa.ui_server as ui_server

    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
    assert (
        ui_server.api_base_for("data/sql", {"host": "sbx0123456789ab.provisa.dev"})
        == ui_server.API_BASE_URL
    )


def test_a_demo_template_waits_only_for_what_it_serves_from_replicas(monkeypatch, tmp_path):
    """REQ-2049: a demo's own sources the sandbox's engine reads in place are read live, and its
    views have no replica; counting its views kept the weblogs template waiting forever (run
    38588163850). REQ-2006 (amended 2026-11-30): what it reads from a replica is waited for -- a
    table replicated always, and one the engine cannot read in place (the weblogs demo's two log
    files) -- so no read in a sandbox waits on a replica build."""
    from pathlib import Path

    import yaml

    from provisa.api.demo_templates import replicated_tables
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(tmp_path))
    weblogs = Path(__file__).resolve().parents[2] / "demo" / "named" / "weblogs" / "config.yaml"
    from provisa.core.demo_bundles import store_namespaces

    # As a launcher running the demo's own stores sets them (start-ui-install.sh --demo).
    for name, value in store_namespaces(weblogs.parent).items():
        monkeypatch.setenv(name, value)
    raw = read_config_with_includes(weblogs)
    assert len(parse_config_dict(raw).tables) == 12  # six tables and six views
    logs = ["shop_access", "shop_db_log"]
    assert sorted(t.table_name for t in replicated_tables(parse_config_dict(raw))) == logs
    raw = yaml.safe_load(yaml.safe_dump(raw))
    for source in raw["sources"]:
        if source["id"] == "shop-db":
            source["replicate"] = 0
            source["change_signal"] = "signal"
    assert sorted(t.table_name for t in replicated_tables(parse_config_dict(raw))) == sorted(
        ["customers", "order_items", "orders", "products", *logs]
    )


def test_a_bundles_stores_are_where_the_node_says(tmp_path):
    """REQ-2049: the node writes stores.env; each ${env:NAME} it sets takes its value, defaults
    and all, and any other reference is left to the loader."""
    from provisa.api.demo_templates import _with_stores
    from provisa.core.demo_bundles import BundleError, stores_env

    (tmp_path / "docker-compose.run.yml").write_text("services: {}\n")
    with pytest.raises(BundleError, match="wrote no stores.env"):
        stores_env(tmp_path)
    (tmp_path / "stores.env").write_text(
        "WEBLOGS_PG_HOST=provisa-demo-weblogs-1-postgres-1\nWEBLOGS_PG_PORT=5432\n"
    )
    values = stores_env(tmp_path)
    raw = {
        "sources": [
            {
                "host": "${env:WEBLOGS_PG_HOST:-localhost}",
                "port": "${env:WEBLOGS_PG_PORT:-28432}",
                "password": "${env:OTHER}",
            }
        ]
    }
    assert _with_stores(raw, values) == {
        "sources": [
            {
                "host": "provisa-demo-weblogs-1-postgres-1",
                "port": "5432",
                "password": "${env:OTHER}",
            }
        ]
    }


def test_the_sandbox_tier_never_provisions_an_engine(monkeypatch):
    """REQ-2006: the tier shares the control plane's environment, engine-cluster settings included,
    but every org on it runs an embedded DuckDB engine. cloud.provisa.dev's tier woke a GKE shard
    and a demo template's build failed there (restore_shared_terminal with no org bound)."""
    from provisa.federation import k8s_provisioner

    for name in k8s_provisioner._PROVISIONER_ENV.values():
        monkeypatch.setenv(name, "set")
    monkeypatch.delenv("PROVISA_ENGINE_CLUSTER_MODE", raising=False)
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "false")
    assert k8s_provisioner.provisioning_available() is True
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    assert k8s_provisioner.provisioning_available() is False


def _carried_settings() -> frozenset[str]:
    from provisa.core.env_classes import carries_setting
    from provisa.core.org_settings import ORG_OVERRIDABLE_KEYS

    return frozenset(k for k in ORG_OVERRIDABLE_KEYS if carries_setting(k))


async def _declared_settings(monkeypatch, demo: str) -> dict:
    """What one template build of demo ``demo`` writes to its template org's settings."""
    from pathlib import Path

    from provisa.api.demo_templates import write_declared_settings
    from provisa.core import org_settings
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    written = []

    async def write(model_db, updates, *, updated_by):
        written.append((model_db, updates, updated_by))
        return list(updates)

    monkeypatch.setattr(org_settings, "write_org_overrides", write)
    root = Path(__file__).resolve().parents[2]
    for name, value in store_namespaces(root / "demo/named" / demo).items():
        monkeypatch.setenv(name, value)
    # A regions demo's model names the regions tier's stores and addresses (REQ-2068), as every
    # node of that tier is given them (first-launch.sh).
    for region in ("EU", "US"):
        monkeypatch.setenv(
            f"PROVISA_DEMO_{region}_ADDRESS", f"https://{region.lower()}.invalid:8100"
        )
        monkeypatch.setenv(
            f"PROVISA_DEMO_{region}_PG_URL", f"postgresql://{region.lower()}/provisa"
        )
    directory = root / "demo/named" / demo
    # The demo's directory written in, as its template's build does (template_seed).
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(directory))
    seed = parse_config_dict(read_config_with_includes(directory / "config.yaml"))
    db = object()
    await write_declared_settings(db, seed)
    assert [(w[0], w[2]) for w in written] == [(db, "platform")]  # one write, every key
    return written[0][1]


async def test_a_demos_own_embedding_models_reach_its_sandboxes(monkeypatch):
    """The sonnets demo declares a local embedding model; its template org's settings carry it,
    and a sandbox is cloned with them, so lines_like is not refused by the model allowlist."""
    updates = await _declared_settings(monkeypatch, "sonnets")
    assert updates["vector_models"] == [
        {
            "id": "sentence-transformers/all-MiniLM-L6-v2",
            "provider": "huggingface",
            "dimensions": 384,
            "api_key_env": None,
            "base_url": None,
            "enabled": True,
            "version": None,
            "batch_texts": None,
            "batch_tokens": None,
            "concurrent_requests": 4,
        }
    ]
    assert "vector_models" in _carried_settings()  # the template's settings travel to each sandbox


async def test_a_demos_own_derived_roles_reach_its_sandboxes(monkeypatch):
    """REQ-2057, REQ-2151: retail declares the region attribute a derived role. Its template org's
    settings carry it, so a sandbox cloned from them declares it, and a visitor carrying region eu
    holds region__eu. Without it the tour's EU reviewer step was refused (demo-bundles run
    40191455211, security.role_probe requested='region__eu')."""
    updates = await _declared_settings(monkeypatch, "retail")
    assert [r["attribute"] for r in updates["derived_roles"]] == ["region"]
    assert "derived_roles" in _carried_settings()


async def test_every_carried_setting_is_written_and_an_undeclared_one_cleared(monkeypatch):
    """One step writes every org setting a sandbox is cloned with, so none the demo declares is
    dropped; one the configuration does not declare is cleared, as an earlier build's would be
    stale (the rest of the template's model is rebuilt from its configuration)."""
    updates = await _declared_settings(monkeypatch, "retail")
    assert set(updates) == _carried_settings()
    assert updates["vector_models"] is None
    # REQ-1327: naming conventions are the org's, so the keys retail declares are carried to its
    # sandboxes; the rest of the naming block is not written. REQ-2400: every named demo states
    # use_domains true, so its sandboxes keep their domains whatever the install default.
    assert updates["naming"] == {"use_domains": True, "domain_prefix": True}


async def test_an_undeclared_naming_block_is_cleared(monkeypatch):
    """REQ-1327: a configuration that declares no naming key leaves the template org with none."""
    from provisa.api.demo_templates import write_declared_settings
    from provisa.core import org_settings
    from provisa.core.models import ProvisaConfig

    written = []

    async def write(model_db, updates, *, updated_by):
        written.append(updates)
        return list(updates)

    monkeypatch.setattr(org_settings, "write_org_overrides", write)
    await write_declared_settings(object(), ProvisaConfig.model_construct())
    assert written[0]["naming"] is None


def test_the_demos_connector_bundles_are_located_outside_any_request(monkeypatch, tmp_path):
    """The sandbox tier locates the staged bundle of every connector a published demo reads through
    (the files demo's file connector) in the runtime-deps cache at startup, and fetches none
    (REQ-294): a bundle not staged is logged by name, and nothing reaches the network."""
    from provisa.api import demo_templates
    from provisa.core import request_deadline
    from provisa.runtime_deps import pgwire_bundles as rd

    monkeypatch.delenv("PROVISA_DEMO_BUNDLES", raising=False)
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR", raising=False)
    monkeypatch.setenv("PROVISA_RUNTIME_DEPS_CACHE", str(tmp_path))
    # A regions demo's model names the regions tier's stores and addresses (REQ-2068), as every
    # node of that tier is given them (first-launch.sh).
    for region in ("EU", "US", "LEDGER", "WAREHOUSE"):
        monkeypatch.setenv(
            f"PROVISA_DEMO_{region}_ADDRESS", f"https://{region.lower()}.invalid:8100"
        )
        monkeypatch.setenv(
            f"PROVISA_DEMO_{region}_PG_URL", f"postgresql://{region.lower()}/provisa"
        )
    # The sandbox tier's nodes are given the AskAmerica key (terraform/gcp-saas: askamerica_api_key).
    # No call is made with it.
    monkeypatch.setenv("ASKAMERICA_API_KEY", "unit-test-key")
    import httpx

    def _refuse(*_a, **_k):
        raise AssertionError("a runtime reached for the network")

    monkeypatch.setattr(httpx, "stream", _refuse)
    # Release assets are fetched through github_release's own client, not httpx.stream.
    from provisa.runtime_deps import github_release

    monkeypatch.setattr(github_release, "client", _refuse)
    # files reads through the file connector, vulnerabilities and agriculture through govdata,
    # hasuramigration's CRM source through salesforce (its bundle build lands the copy), and
    # cloudpolicy's inventory and incidents through cloudops and servicenow.
    bundles = [
        "pgwire-cloudops",
        "pgwire-file",
        "pgwire-govdata",
        "pgwire-salesforce",
        "pgwire-servicenow",
    ]
    assert [s.artifact_name for s in demo_templates.connector_bundles()] == bundles
    resolver = rd.BundleResolver()
    demo_templates.prefetch_connector_bundles()  # none staged: logged by name, nothing fetched
    assert not resolver.is_cached(rd.bundle_spec_for("files"))
    for spec in demo_templates.connector_bundles():
        (resolver.cached_path(spec) / "bin").mkdir(parents=True)
        (resolver.launcher_path(spec)).write_text("")
    demo_templates.prefetch_connector_bundles()
    assert request_deadline.remaining() is None
    assert resolver.is_cached(rd.bundle_spec_for("files"))


def test_the_demos_embedding_models_are_loaded_outside_any_request(monkeypatch):
    """The sandbox tier loads the local embedding model every published demo declares (the
    sonnets demo's) at startup, so a visitor's first search does not spend its request timeout
    importing sentence-transformers and loading the model."""
    from provisa.api import demo_templates
    from provisa.core import request_deadline
    from provisa.vector.providers import HuggingFaceLocalProvider

    monkeypatch.delenv("PROVISA_DEMO_BUNDLES", raising=False)
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR", raising=False)
    loaded: list[tuple[str, float | None]] = []

    def _loaded(self, model):
        loaded.append((model.id, request_deadline.remaining()))

    monkeypatch.setattr(HuggingFaceLocalProvider, "_loaded", _loaded)
    assert [m.id for m in demo_templates.embedding_models()] == [
        "sentence-transformers/all-MiniLM-L6-v2"
    ]
    demo_templates.load_embedding_models()
    assert loaded == [("sentence-transformers/all-MiniLM-L6-v2", None)]


def test_a_bundled_tier_loads_the_models_before_any_demos_stores_are_up(monkeypatch):
    """The node starts the demos' stores after the tier's containers, and a model left to the first
    search took it past its 60s request timeout: the models are read from each demo's
    configuration whether or not its stores are up."""
    from pathlib import Path

    from provisa.api import demo_templates
    from provisa.core import demo_bundles

    root = Path(__file__).resolve().parents[2] / "demo" / "named"
    pulled = {
        name: demo_templates.PublishedDemo(name, name, root / name)
        for name in ("sonnets", "cloudpolicy", "churnprod")
    }
    monkeypatch.setenv("PROVISA_DEMO_BUNDLES", ",".join(pulled))
    monkeypatch.setattr(demo_templates, "published_demos", lambda: pulled)
    monkeypatch.setattr(demo_bundles, "stores_up", lambda name: False)
    assert not any(demo.stores_ready for demo in pulled.values())
    assert [m.id for m in demo_templates.embedding_models()] == [
        "sentence-transformers/all-MiniLM-L6-v2"
    ]


def test_the_sandbox_tier_finds_the_deployments_demo_data():
    """The sandbox tier builds the deployment's org at startup too, so the demo config's SQLite
    sources resolve ${env:PROVISA_DEMO_DIR} there: both the compose a node is set up with and the
    overlay deploy-cloud.sh installs give it the directory the image bakes them into."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    setup = (root / "packaging" / "linux" / "first-launch.sh").read_text()
    sandbox = setup[setup.index("  provisa-sandbox:\n") :]
    sandbox = sandbox[: sandbox.index("\n  provisa-ui:\n")]
    assert 'PROVISA_DEMO_DIR: "/app/config/demo/files"' in sandbox
    overlay = (root / "scripts" / "deploy-cloud.sh").read_text()
    overlay = overlay[overlay.index("  provisa-sandbox:\n") :]
    assert 'PROVISA_DEMO_DIR: "/app/config/demo/files"' in overlay[: overlay.index("\nYAML\n")]
    assert (root / "demo" / "files" / "pet_store.sqlite").is_file()  # what the Dockerfile bakes


def test_a_deploy_gives_the_regions_tier_the_deployed_tree_and_its_config():
    """REQ-2068: the regions tier runs the deployed code under provisa-sandbox-regions.yaml. A
    patch that left it out of the overlay left it on the image's code and the image's config
    directory, which an image built before that file has no copy of: the tier then started with no
    platform regions and refused its --region us at every boot."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    deploy = (root / "scripts" / "deploy-cloud.sh").read_text()
    overlay = deploy[deploy.index("render_overlay() {") :]
    overlay = overlay[: overlay.index("\nYAML\n")]
    regions = overlay[overlay.index("  provisa-sandbox-regions:\n") :]
    for mount in ("/app/static", "/app/provisa", "/app/config"):
        assert f"${{OVERLAY_DIR}}/{mount.rsplit('/', 1)[1]}:{mount}" in regions
    listed = re.search(r'CONFIG_FILES="([^"]*)"', deploy)
    assert listed is not None
    shipped = listed.group(1).split()
    assert "provisa-sandbox-regions.yaml" in shipped
    assert (root / "config" / "provisa-sandbox-regions.yaml").is_file()


def test_every_cloud_deploy_refreshes_and_starts_the_demo_stores():
    """REQ-2006 (amended 2026-12-05): the node's demo stores tool, its settings and its one oneshot
    unit are installed with the node; deploy-cloud.sh copies them on every deploy that pushes the
    app, and starts the unit after the deploy's restart, so the stores start from the image the
    tier now runs. No sync, timer or path unit is installed, and a node that holds one has it
    removed."""
    import re
    from pathlib import Path

    deploy = (Path(__file__).resolve().parents[2] / "scripts" / "deploy-cloud.sh").read_text()
    body = deploy[deploy.index("push_demo_stores() {") :]
    body = body[: body.index("\n}\n")]
    assert '"$REPO/scripts/demo_stores.py"' in body
    assert '"$REPO/packaging/linux/demo-stores/provisa-demo-stores.service"' in body
    assert '"$REPO/packaging/linux/demo-stores/demo-stores.env"' in body
    assert "demo_stores_sync.sh) ssh_node" in body  # a node's retired sync is removed
    assert "systemctl enable provisa-demo-stores.service" in body
    retired = re.search(r'DEMO_STORES_RETIRED="([^"]*)"', deploy)
    assert retired is not None
    assert set(retired.group(1).split()) == {
        "provisa-demo-stores.timer",
        "provisa-demo-stores.path",
        "provisa-demo-stores-boot.service",
    }
    start = deploy[deploy.index("start_demo_stores() {") :]
    start = start[: start.index("\n}\n")]
    assert 'ssh_node "sudo systemctl start provisa-demo-stores.service"' in start
    arms = re.findall(r"^  (api|cfg|all|patch)\)\n(?:\s*#.*\n)*\s*(.*);;$", deploy, re.M)
    assert {arm for arm, _ in arms} == {"api", "cfg", "all", "patch"}
    for arm, steps in arms:
        steps = steps.split("; ")
        assert "push_demo_stores" in steps, arm
        assert steps.index("start_demo_stores") == steps.index("restart") + 1, arm


def test_a_cloud_deploy_reaches_the_sandbox_vm_too():
    """With the sandbox tier on a VM of its own (terraform/gcp-saas/sandbox.tf), every deploy
    that pushes the app pushes the same tree there, waking the VM for it: resumed when its idle
    suspend left it SUSPENDED, started when stopped (REQ-2006)."""
    import re
    from pathlib import Path

    scripts = Path(__file__).resolve().parents[2] / "scripts"
    # deploy-cloud.sh with the node library it sources (sandbox_on_own_vm, node_containers, ...).
    deploy = (scripts / "cloud-node-lib.sh").read_text() + (scripts / "deploy-cloud.sh").read_text()
    body = deploy[deploy.index("deploy_sandbox_vm() {") :]
    body = body[: body.index("\n}\n")]
    # Woken before the arm's first ssh and held until exit (test_deploy_cloud_wake_hold.py).
    assert 'then wake_and_hold "$NODE" "$SANDBOX_NODE"' in deploy
    wake = deploy[deploy.index("wake_vm() {") :]
    wake = wake[: wake.index("\n}\n")]
    assert "SUSPENDED | TERMINATED | STOPPED)" in wake
    assert '[ "$status" = SUSPENDED ] && verb=resume' in wake
    assert 'gcloud compute instances "$verb" "$name"' in wake
    assert 'NODE="$SANDBOX_NODE" API_CONTAINER=compose-provisa-sandbox-1' in body
    for step in ("push_demo_stores", "push_overlay", "push_api", "push_cfg", "restart"):
        assert step in body, step
    # The VM's demo stores start after its restart, from the image its tier now runs.
    assert body.index("start_demo_stores") > body.rindex("restart")
    # The coordinator of a deployment with a sandbox VM gets no demo stores of its own.
    stores = deploy[deploy.index("push_demo_stores() {") :]
    stores = stores[: stores.index("\n}\n")]
    assert "if sandbox_on_own_vm; then" in stores and "return" in stores
    own_vm = deploy[deploy.index("sandbox_on_own_vm() {") :]
    assert '[ "$NODE" != "$SANDBOX_NODE" ]' in own_vm[: own_vm.index("\n}\n")]
    # Nor is the tier's container restarted, or given plugins, on it: it is on the VM.
    node = deploy[deploy.index("node_containers() {") :]
    node = node[: node.index("\n}\n")]
    assert "if sandbox_on_own_vm; then" in node and "grep -vx compose-provisa-sandbox-1" in node
    restart = deploy[deploy.index("restart() {") :]
    assert 'containers="$(node_containers)"' in restart[: restart.index("\n}\n")]
    plugins = deploy[deploy.index("render_plugin_mount() {") :]
    assert "for c in $(node_containers); do" in plugins[: plugins.index("\n}\n")]
    plugins = deploy[deploy.index("push_plugins() {") :]
    assert 'CONTAINERS="$(node_containers)" push_commercial' in plugins[: plugins.index("\n}\n")]
    # The overlay publishes the tier on the VM's VPC address, read from the instance.
    assert 'SANDBOX_PUBLISH="$(sandbox_vm_ip):8000"' in body
    vm_ip = deploy[deploy.index("sandbox_vm_ip() {") :]
    assert "value(networkInterfaces[0].networkIP)" in vm_ip[: vm_ip.index("\n}\n")]
    assert '- "${SANDBOX_PUBLISH}:8000"' in deploy
    arms = re.findall(r"^  (api|cfg|all|patch)\)\n(?:\s*#.*\n)*\s*(.*);;$", deploy, re.M)
    for arm, steps in arms:
        assert steps.strip().split("; ")[-1] == "deploy_sandbox_vm", arm


def _on_the_tier(monkeypatch, region: str | None) -> None:
    from provisa.core import process_region

    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setattr(process_region, "region", lambda: region or DEFAULT_REGION)


def test_a_regions_sandbox_is_refused_by_name_on_the_ordinary_tier(monkeypatch):
    """REQ-2006, REQ-2068: a retail sandbox's token at cloud.provisa.dev with no org named reached
    the ordinary tier, which holds no bundle of retail: building its runtime answered GET
    /sandboxes/limits 500 "No published demo named 'retail'". It is misdirected, and said so."""
    _on_the_tier(monkeypatch, None)
    with pytest.raises(ApiError) as refused:
        require_this_tier("sbxrus2bb95f6779fa")
    assert (refused.value.status_code, refused.value.code) == (421, "sandbox.wrong_tier")


def test_a_sandbox_of_another_region_is_refused_on_a_regions_node(monkeypatch):
    _on_the_tier(monkeypatch, "us")
    with pytest.raises(ApiError) as refused:
        require_this_tier("sbxrwarehouse2bb95f6779fa")
    assert refused.value.code == "sandbox.wrong_tier"


def test_each_node_serves_its_own_sandboxes_its_templates_and_its_deployment_org(monkeypatch):
    """A regions node's own org (sbxrtier) begins as a regions sandbox does and is none."""
    _on_the_tier(monkeypatch, "us")
    for org in ("sbxrus2bb95f6779fa", "sbxtplretail", "sbxrtier"):
        require_this_tier(org)
    _on_the_tier(monkeypatch, None)
    for org in ("sbx0aef6d8dbe7d", "sbxtplweblogs", "sbxtier"):
        require_this_tier(org)


@pytest.fixture(autouse=True)
def _declared_org_base_domain(monkeypatch):
    """REQ-1276: a host names an org only under the deployment's declared base domain."""
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
