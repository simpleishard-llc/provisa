# Copyright (c) 2026 Kenneth Stott
# Canary: 6eb2c96e-6ab7-4a06-acda-1c5dc33497c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The CI lane runner: its lanes are scripts/test-all's, and its shards partition a lane."""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _runner():
    spec = importlib.util.spec_from_file_location(
        "run_lane", REPO / "scripts" / "ci" / "run_lane.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["run_lane"] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def test_the_shards_partition_the_lane():
    run_lane = _runner()
    files = run_lane.test_files(("tests/integration", "tests/steps"))
    assert len(files) > 100
    shards = [run_lane.shard(files, k, 6) for k in range(1, 7)]
    flat = [f for s in shards for f in s]
    assert sorted(flat) == files  # every file once
    assert max(map(len, shards)) - min(map(len, shards)) <= 1


def test_an_out_of_range_shard_is_refused():
    with pytest.raises(ValueError, match="out of range"):
        _runner().shard(["a"], 7, 6)


@pytest.mark.parametrize(
    "lane", ["core", "app", "hive_s3", "kafka", "neo4j", "datastores", "vector"]
)
def test_the_lane_selectors_are_test_alls(lane):
    """scripts/test-all is the local definition of these lanes; CI must select the same tests."""
    test_all = (REPO / "scripts" / "test-all").read_text()
    run_lane = _runner()
    expanded = run_lane.LANES[lane].marker
    selectors = [
        m.replace("$_BASE", run_lane._BASE)
        .replace("$_KAFKA", run_lane._KAFKA)
        .replace("$_DATASTORE", run_lane._DATASTORE)
        .replace("$_HIVE_S3", run_lane._HIVE_S3)
        for m in re.findall(r'-m "([^"]+)"', test_all)
    ]
    assert expanded in selectors


def test_the_base_exclusions_are_test_alls():
    test_all = (REPO / "scripts" / "test-all").read_text()
    run_lane = _runner()
    assert f'_BASE_NO_BENCH="{run_lane._BASE_NO_BENCH}"' in test_all
    assert '_BASE="$_BASE_NO_BENCH and not bench"' in test_all
    assert run_lane._BASE == f"{run_lane._BASE_NO_BENCH} and not bench"
    assert f'_KAFKA="{run_lane._KAFKA}"' in test_all
    assert f'_DATASTORE="{run_lane._DATASTORE}"' in test_all


def test_a_shard_runs_only_its_files():
    run_lane = _runner()
    total = run_lane.SUITE["core"][0]
    cmd = run_lane.command("core", f"2/{total}", [])
    files = run_lane.pack(run_lane.lane_files("core"), run_lane.recorded_seconds("core"), total)[1]
    assert cmd[3 : 3 + len(files)] == files
    total = run_lane.SUITE["app"][0]
    cmd = run_lane.command("app", f"{total}/{total}", [])
    files = run_lane.pack(run_lane.lane_files("app"), run_lane.recorded_seconds("app"), total)[-1]
    assert cmd[3 : 3 + len(files)] == files
    assert "--durations=50" in cmd


def test_all_is_every_suite_lane_with_its_shards(monkeypatch):
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    run_lane = _runner()
    include = run_lane.matrix("all")["include"]
    core = run_lane.SUITE["core"][0]
    assert [m["shard"] for m in include if m["lane"] == "core"] == [
        f"{k}/{core}" for k in range(1, core + 1)
    ]
    app = run_lane.SUITE["app"][0]
    assert [m["shard"] for m in include if m["lane"] == "app"] == [
        f"{k}/{app}" for k in range(1, app + 1)
    ]
    assert {"lane": "kafka", "shard": "", "timeout": 90} in include
    assert not [m for m in include if m["lane"] in ("cluster", *_runner().LIVE)]


def test_a_selection_runs_only_those_lanes():
    include = _runner().matrix("kafka, app")["include"]
    assert sorted({m["lane"] for m in include}) == ["app", "kafka"]


def test_an_unknown_lane_is_refused():
    with pytest.raises(ValueError, match="no such lane: kafak"):
        _runner().matrix("kafak")


def test_the_workflow_takes_its_matrix_from_the_runner():
    workflow = (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    assert "run_lane.py --matrix" in workflow
    assert "fromJSON(needs.plan.outputs.matrix)" in workflow


@pytest.mark.parametrize("lane", ["core", "app", "e2e", "warehouse", "salesforce"])
def test_every_lane_bounds_each_test(lane):
    """A hung test failed nothing: core 6/6 held its runner until the job was cancelled, and a
    cancelled job's log is gone. Every lane command now bounds each test (pytest-timeout), so a hang
    fails by name with every thread's stack."""
    run_lane = _runner()
    cmd = run_lane.command(lane, None, [])
    assert cmd[cmd.index("--timeout") + 1] == str(run_lane.TEST_TIMEOUT_S)
    assert cmd[cmd.index("--timeout-method") + 1] == "signal"


@pytest.mark.parametrize("lane", ["core", "app", "e2e", "warehouse", "salesforce"])
def test_every_lane_writes_a_long_tests_stacks_to_the_log_before_its_bound(lane):
    """The bound's stacks come in pytest's final report. A lane cancelled by its job limit never
    prints one: the e2e lane hung in seven module teardowns, 15 minutes each, and its log named
    no frame. faulthandler writes the stacks when the phase is still running, ahead of the bound."""
    run_lane = _runner()
    cmd = run_lane.command(lane, None, [])
    setting = cmd[cmd.index("-o", cmd.index("--timeout")) + 1]
    name, _, seconds = setting.partition("=")
    assert name == "faulthandler_timeout"
    assert 0 < int(seconds) < run_lane.TEST_TIMEOUT_S


LANE = "./.github/workflows/lane.yml"


def _suite_job() -> dict:
    import yaml

    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    )
    return workflow["jobs"]["suite"]


def _suite_steps() -> list[dict]:
    """The steps a suite lane runs: the suite's matrix job IS the one lane workflow (lane.yml),
    called with the Splunk CIM cache and the plugin cache switched on."""
    import yaml

    suite = _suite_job()
    assert suite["uses"] == LANE
    for switch in ("trino-plugins", "splunk-cim-cache", "client", "odbc"):
        assert suite["with"][switch] is True, switch
    lane = yaml.safe_load((REPO / ".github" / "workflows" / "lane.yml").read_text())
    return lane["jobs"]["lane"]["steps"]


def test_no_suite_step_fetches_the_splunk_cim_add_on():
    """A suite step that fetched it failed every lane whose files merely mention splunk, before any
    test ran, while the Splunkbase secrets were absent (run 37315768931: nine lanes, zero tests).
    tests/conftest.py fetches it when it is about to start splunk, so only a splunk test can fail."""
    runs = [step.get("run", "") for step in _suite_steps()]
    assert not [r for r in runs if "fetch-splunk-cim" in r]


def _splunk_cim_image() -> str:
    fetch = (REPO / "scripts" / "fetch-splunk-cim.sh").read_text()
    found = re.search(
        r'^IMAGE="(ghcr\.io/simpleishard-llc/splunk-cim@sha256:[0-9a-f]{64})"$', fetch, re.M
    )
    assert found, "scripts/fetch-splunk-cim.sh pins no ghcr.io/simpleishard-llc/splunk-cim digest"
    return found.group(1)


def test_the_splunk_cim_add_on_comes_from_the_pinned_ghcr_image():
    """Maintainer 2026-12-16: the add-on is 8.9.0, read from the private image the lead pushed,
    pinned by digest; Splunkbase is not reached and its account is not needed."""
    fetch = (REPO / "scripts" / "fetch-splunk-cim.sh").read_text()
    assert _splunk_cim_image().endswith(
        "@sha256:ecf4323481ae45eb0f923e63a8ff95f8a3eaff54d60b39ac1118d2a4207f06ef"
    )
    assert 'VERSION="8.9.0"' in fetch
    assert 'docker cp "$CID:/splunk-cim.tgz"' in fetch
    assert "splunkbase" not in fetch.lower()


def test_no_workflow_reads_a_splunkbase_credential():
    places = [*(REPO / ".github").rglob("*.yml"), REPO / "packaging" / "nixos" / "vm-guest.nix"]
    for path in places:
        assert "SPLUNKBASE" not in path.read_text(), path.relative_to(REPO)


def test_the_lane_logs_in_to_ghcr_before_the_fetch():
    """tests/conftest.py runs the fetch inside the lane's command, so the login is a step before
    it, taken only when the cached tarball was not restored; it uses the job's own token."""
    steps = _suite_steps()
    names = [s.get("name") for s in steps]
    login = next(
        s
        for s in steps
        if str(s.get("uses", "")).startswith("docker/login-action")
        and s["with"]["registry"] == "ghcr.io"
    )
    assert names.index(login["name"]) < names.index("Run lane")
    assert login["with"]["password"] == "${{ github.token }}"
    assert "inputs.splunk-cim-cache" in login["if"]
    assert "steps.splunk-cim.outputs.cache-hit != 'true'" in login["if"]


def test_the_suite_token_can_read_the_splunk_cim_package():
    """A called workflow is refused at start when it asks for more than its caller gives, so the
    grant runs down the chain: integration-suite.yml's lanes job, the suite job, and lane.yml,
    which sets no token permissions of its own and so takes its caller's."""
    import yaml

    workflows = REPO / ".github" / "workflows"
    read = {"contents": "read", "packages": "read"}
    top = yaml.safe_load((workflows / "integration-suite.yml").read_text())
    assert top["jobs"]["lanes"]["permissions"] == read
    assert _suite_job()["permissions"] == read
    lane = yaml.safe_load((workflows / "lane.yml").read_text())
    assert "permissions" not in lane
    assert "permissions" not in lane["jobs"]["lane"]
    # Every other caller of lane.yml still hands it a token that reads the repository only.
    for path in sorted(workflows.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        for job, body in (doc.get("jobs") or {}).items():
            if body.get("uses") != LANE or (path.name, job) == (
                "integration-suite-lanes.yml",
                "suite",
            ):
                continue
            granted = body.get("permissions", doc.get("permissions"))
            assert granted == {"contents": "read"}, f"{path.name}:{job} grants {granted}"
    nixos = yaml.safe_load((workflows / "nixos.yml").read_text())
    assert nixos["jobs"]["lane"]["permissions"]["packages"] == "read"


def test_the_splunk_cim_cache_is_keyed_on_the_pinned_digest():
    digest = _splunk_cim_image().split("@", 1)[1]
    steps = _suite_steps()
    keys = [
        s["with"]["key"]
        for s in steps
        if str(s.get("uses", "")).startswith("actions/cache/") and "splunk" in s["with"]["path"]
    ]
    assert len(keys) == 2
    import yaml

    lane = yaml.safe_load((REPO / ".github" / "workflows" / "lane.yml").read_text())
    assert lane["env"]["SPLUNK_CIM_DIGEST"] == digest
    assert lane["env"]["SPLUNK_CIM_VERSION"] == "8.9.0"
    for key in keys:
        assert key == "splunk-cim-${{ env.SPLUNK_CIM_VERSION }}-${{ env.SPLUNK_CIM_DIGEST }}"


def test_a_tarball_fetched_inside_the_lane_is_saved_under_the_restored_key():
    """actions/cache's own post-step saves only when the job succeeded; the save is explicit, runs
    whatever the lane's outcome, and names the same path and key the restore does."""
    steps = _suite_steps()
    restore = next(
        s
        for s in steps
        if str(s.get("uses", "")).startswith("actions/cache/restore")
        and "splunk" in s["with"]["path"]
    )
    save = next(
        s
        for s in steps
        if str(s.get("uses", "")).startswith("actions/cache/save") and "splunk" in s["with"]["path"]
    )
    assert (save["with"]["path"], save["with"]["key"]) == (
        restore["with"]["path"],
        restore["with"]["key"],
    )
    assert "always()" in save["if"]
    fetch = (REPO / "scripts" / "fetch-splunk-cim.sh").read_text()
    assert 'CACHE="${PROVISA_SPLUNK_CIM_CACHE:-$HOME/.cache/provisa-splunk-cim}"' in fetch
    assert restore["with"]["path"] == "~/.cache/provisa-splunk-cim"


def test_the_code_runtimes_a_test_fetches_are_kept_between_runs():
    """Run 49697217168: a code table's server fetched the pinned pyarrow wheel (48.8 MB) from PyPI
    into a cache of the test's own, every run, and lost 8 tests when the download stopped at
    13.9 MB. The suite keeps the code runtimes a test resolves (tests/code_runtimes_cache.py) by
    their pins: restored before the lane, saved after it whatever its outcome when it fetched any,
    under the same path and key."""
    from tests import code_runtimes_cache

    assert _suite_job()["with"]["code-runtimes-cache"] is True
    steps = _suite_steps()
    names = [s.get("name") for s in steps]
    restore = steps[names.index("Restore code runtimes")]
    fetched = steps[names.index("Code runtimes fetched")]
    save = steps[names.index("Cache code runtimes")]
    assert restore["uses"] == "actions/cache/restore@v4"
    assert save["uses"] == "actions/cache/save@v4"
    assert restore["if"] == "inputs.code-runtimes-cache"
    path = "~/" + str(code_runtimes_cache.SHARED.relative_to(Path.home()))
    assert restore["with"]["path"] == save["with"]["path"] == path
    key = "code-runtimes-${{ hashFiles('provisa/runtime_deps/code_runtimes.py') }}"
    assert restore["with"]["key"] == save["with"]["key"] == key
    assert fetched["if"] == (
        "always() && inputs.code-runtimes-cache && steps.code-runtimes.outputs.cache-hit != 'true'"
    )
    assert save["if"] == "always() && steps.code-runtimes-fetched.outputs.present == 'true'"
    assert restore["id"] == "code-runtimes" and fetched["id"] == "code-runtimes-fetched"
    assert names.index("Restore code runtimes") < names.index("Run lane")
    assert names.index("Run lane") < names.index("Code runtimes fetched")


def test_a_test_server_resolves_its_code_runtimes_into_the_kept_cache(tmp_path, monkeypatch):
    """The cache root a test gives its server is its own; the code runtimes in it are the kept
    ones, where a resolution of the server's lands."""
    from tests import code_runtimes_cache

    monkeypatch.setattr(code_runtimes_cache, "SHARED", tmp_path / "kept")
    root = code_runtimes_cache.runtime_deps_cache(tmp_path / "own")
    assert root == tmp_path / "own"
    (root / "code" / "pyarrow").mkdir(parents=True)
    assert (tmp_path / "kept" / "pyarrow").is_dir()


def _job_steps(job: str) -> list[dict]:
    import yaml

    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    )
    return workflow["jobs"][job]["steps"]


def _plugin_cache_action() -> list[dict]:
    import yaml

    action = REPO / ".github" / "actions" / "trino-plugins" / "action.yml"
    return yaml.safe_load(action.read_text())["runs"]["steps"]


_RESTORE = {"uses": "./.github/actions/trino-plugins", "with": {"phase": "restore"}}


def _plugin_cache_step(steps: list[dict], phase: str = "restore") -> int:
    """Where a job restores the Trino plugins through the one action that does it; asserts the
    call is the action's, unaltered, and that the job saves nothing of its own."""
    by_name = {step.get("name"): (i, step) for i, step in enumerate(steps)}
    at_restore, restore = by_name["Restore Trino plugins"]
    assert restore["id"] == "trino-plugins"
    wanted = {"uses": "./.github/actions/trino-plugins", "with": {"phase": phase}}
    assert {k: restore[k] for k in wanted} == wanted
    assert "Cache Trino plugins" not in by_name
    return at_restore


@pytest.mark.parametrize(
    "job", ["suite", "cluster", "warehouse", "salesforce", "athena", "servicenow"]
)
def test_every_collecting_job_restores_the_pinned_trino_plugins_before_its_lane(job):
    """A lane never fetches the plugin jars: each restores the cache the workflow's trino-plugins
    job primed, verified, before its lane (release 510: every lane missed an evicted cache and
    fetched from Maven Central inside collection at once; run 44081179966 got HTTP 429)."""
    steps = _suite_steps() if job == "suite" else _job_steps(job)
    lane = [step.get("name") for step in steps].index("Run lane")
    assert _plugin_cache_step(steps) < lane
    needs = (_suite_job() if job == "suite" else _lanes_workflow()["jobs"][job])["needs"]
    assert "trino-plugins" in needs


def test_the_lanes_workflow_primes_the_plugin_cache_in_one_job():
    prime = _lanes_workflow()["jobs"]["trino-plugins"]
    assert "needs" not in prime  # it starts with the plan, not after it
    (step,) = [s for s in prime["steps"] if s.get("uses") == "./.github/actions/trino-plugins"]
    assert step["with"] == {"phase": "prime"}


def test_no_job_that_primes_the_plugin_cache_uploads_the_artifact_the_action_uploads():
    """The prime phase uploads the run's plugin artifact itself; a job that uploads that name
    again is refused with HTTP 409 (release-prebuilt.yml download-plugins, run 45024448489)."""
    import yaml

    (upload,) = [
        s for s in _plugin_cache_action() if s.get("name") == "Upload the run's Trino plugins"
    ]
    name = upload["with"]["name"].replace("${{ inputs.key-prefix }}", "")
    primers = []
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        for job, body in (yaml.safe_load(path.read_text())["jobs"] or {}).items():
            steps = body.get("steps") or []
            if not any(
                s.get("uses") == "./.github/actions/trino-plugins"
                and (s.get("with") or {}).get("phase") == "prime"
                for s in steps
            ):
                continue
            primers.append(f"{path.name}:{job}")
            for s in steps:
                if (s.get("uses") or "").startswith("actions/upload-artifact"):
                    assert (s.get("with") or {}).get("name") != name, (
                        f"{path.name}:{job} uploads '{name}' after the action already did"
                    )
    assert "release-prebuilt.yml:download-plugins" in primers


def test_the_plugin_cache_action_primes_once_and_every_lane_restores_and_verifies():
    by_name = {step["name"]: step for step in _plugin_cache_action()}
    assert list(by_name) == [
        "Trino plugin phase",
        "Trino plugin pin",
        "Restore Trino plugins",
        "Whether this ref saves its own copy",
        "Download Trino plugins",
        "Cache Trino plugins",
        "provisa-functions key",
        "Restore the provisa-functions plugin",
        "Build the provisa-functions plugin",
        "Cache the provisa-functions plugin",
        "Download the run's Trino plugins",
        "Verify Trino plugins",
        "Verify the provisa-functions plugin",
        "Upload the run's Trino plugins",
    ]
    restored = by_name["Restore Trino plugins"]["with"]
    # The pin behind a prefix that is empty for every caller but the action's own self-test.
    # A restore that misses takes an entry its key is a prefix of: a self-test key that extended
    # the real one put stand-in jars into Trino (run 40005357162).
    assert restored["key"] == (
        "${{ inputs.key-prefix }}trino-plugins-${{ steps.trino-pin.outputs.version }}-jars"
    )
    assert by_name["Cache Trino plugins"]["with"] == {
        "path": restored["path"],
        "key": restored["key"],
    }
    # Only a priming or keeping phase downloads, once, and saves at once, where this ref saves. A lane's restore that misses
    # (the cache is branch-scoped and evictable: runs 44942101401, 44940962731) takes the jars
    # from the run's artifact, which priming uploads after it verified them.
    assert restored["fail-on-cache-miss"] is False
    for step in ("Whether this ref saves its own copy", "Download Trino plugins"):
        assert by_name[step]["if"] == (
            "inputs.phase != 'restore' && steps.trino-plugins.outputs.cache-hit != 'true'"
        )
    assert by_name["Cache Trino plugins"]["if"] == "steps.own.outputs.save == 'true'"
    assert by_name["Download Trino plugins"]["run"] == "python3 tests/trino_plugins.py fetch"
    # Every phase verifies each jar's sha256 before the job goes on, and never conditionally.
    assert by_name["Verify Trino plugins"]["run"] == "python3 tests/trino_plugins.py verify"
    assert "if" not in by_name["Verify Trino plugins"]


def test_the_plugin_cache_action_builds_provisa_functions_once_and_every_lane_restores_it():
    """Run 44216356740 (release 510, bench and core 13/18): the cache held only the pinned
    trino-* jars, so every lane built Provisa's own function plugin with Maven inside collection
    (conftest's first-use build) and each asked Maven Central for its plugins at the same moment;
    core 13/18 got HTTP 429 for maven-compiler-plugin, bench a failed resolution of
    maven-resources-plugin. The priming phase builds it once, keyed by every input of the build,
    and a lane's restore that misses takes it from the run's artifact, so no lane runs Maven."""
    by_name = {step["name"]: step for step in _plugin_cache_action()}
    restored = by_name["Restore the provisa-functions plugin"]
    assert restored["id"] == "provisa-functions"
    assert restored["uses"] == "actions/cache/restore@v4"
    assert restored["with"]["path"] == "trino/plugins/provisa-functions"
    # Every input of the build is in the key: the pom and sources, the portable fake definitions
    # it mounts, and the script that names the Maven image; never trino-functions/target/, which
    # the build writes. The prefix goes first, as for the pinned jars (run 40005357162). The key
    # is computed once, before the build, and both the restore and the save read it: a hash taken
    # again at the save included the build's output and named a key no lane restored (run
    # 44299143758).
    key = by_name["provisa-functions key"]
    assert key["id"] == "provisa-functions-key"
    assert key["env"]["KEY"] == (
        "${{ inputs.key-prefix }}provisa-functions-${{ hashFiles('trino-functions/pom.xml', "
        "'trino-functions/src/**', 'provisa/fakes/portable/**', "
        "'scripts/build_trino_functions.sh') }}-jar"
    )
    assert key["run"] == 'echo "key=$KEY" >> "$GITHUB_OUTPUT"'
    assert restored["with"]["key"] == "${{ steps.provisa-functions-key.outputs.key }}"
    assert restored["with"]["fail-on-cache-miss"] is False  # the run's artifact answers a miss
    miss = "inputs.phase != 'restore' && steps.provisa-functions.outputs.cache-hit != 'true'"
    built = by_name["Build the provisa-functions plugin"]
    assert built["if"] == miss and built["run"] == "scripts/build_trino_functions.sh"
    saved = by_name["Cache the provisa-functions plugin"]
    assert saved["if"] == f"github.ref_type != 'tag' && {miss}"
    assert saved["uses"] == "actions/cache/save@v4"
    assert saved["with"] == {"path": restored["with"]["path"], "key": restored["with"]["key"]}
    verify = by_name["Verify the provisa-functions plugin"]
    assert "if" not in verify
    assert "trino/plugins/provisa-functions/provisa-functions-1.jar" in verify["run"]


def test_the_maven_image_that_builds_provisa_functions_is_pinned_to_one_release():
    """The plugin's cache key hashes the build script, so the script names one Maven release: a
    floating tag changes the default plugin versions (and so what Maven fetches) under an
    unchanged key."""
    import re

    script = (REPO / "scripts" / "build_trino_functions.sh").read_text()
    images = re.findall(r"\bmaven:\S+", script)
    assert len(images) == 1, images
    assert re.fullmatch(r"maven:\d+\.\d+\.\d+-eclipse-temurin-\d+", images[0]), images


def test_no_lane_builds_provisa_functions_itself():
    """The Trino stack script (UI Trino, swap and functions-conformance lanes) checks the jar its
    caller restored; it never runs the Maven build of its own."""
    stack = (REPO / "scripts" / "ci" / "lanes" / "trino-stack-prepare.sh").read_text()
    assert "build_trino_functions.sh" not in stack
    assert "trino/plugins/provisa-functions/provisa-functions-1.jar" in stack


def _zaychik_image_action() -> list[dict]:
    import yaml

    action = REPO / ".github" / "actions" / "zaychik-image" / "action.yml"
    return yaml.safe_load(action.read_text())["runs"]["steps"]


_ZAYCHIK_RESTORE = {"uses": "./.github/actions/zaychik-image", "with": {"phase": "restore"}}


def test_the_zaychik_image_action_builds_once_and_every_lane_loads_it():
    """Run 44379779451 (release 510, kafka lane): compose found no zaychik:latest and built it
    inside the lane, and Maven's lookup of the `dependency:` prefix on Maven Central failed after
    752 s. The priming phase gets the image by its content's registry tag (image.sh, whose runs
    are test_ci_workflow_structure.py's) and hands it to the run; a lane's restore loads it, so no
    lane runs Maven."""
    by_name = {step["name"]: step for step in _zaychik_image_action()}
    assert list(by_name) == [
        "zaychik image phase",
        "Pull the zaychik image, or build and push it when absent",
        "Save the run's zaychik image",
        "Upload the run's zaychik image",
        "Download the run's zaychik image",
        "Load the zaychik image",
    ]
    got = by_name["Pull the zaychik image, or build and push it when absent"]
    assert got["if"] == "inputs.phase != 'restore'"
    assert got["run"] == '"$GITHUB_ACTION_PATH/image.sh" "$TAG"'
    assert got["env"] == {"TAG": "${{ inputs.tag }}", "PUSH_TOKEN": "${{ inputs.push-token }}"}
    saved = by_name["Save the run's zaychik image"]
    assert saved["if"] == "inputs.phase == 'prime'"
    assert 'docker save -o ~/zaychik-image/zaychik.tar "$TAG"' in saved["run"]
    # The registry and the run's artifact are the image's two homes: none is the Actions cache.
    assert not [s for s in by_name.values() if "actions/cache" in str(s.get("uses", ""))]
    up = by_name["Upload the run's zaychik image"]
    assert up["if"] == "inputs.phase == 'prime'"
    assert up["uses"] == "actions/upload-artifact@v4"
    assert up["with"]["path"] == "~/zaychik-image/zaychik.tar"
    assert up["with"]["if-no-files-found"] == "error"
    # A re-run of the priming job replaces the run's artifact instead of a 409 on the name.
    assert up["with"]["overwrite"] is True
    down = by_name["Download the run's zaychik image"]
    assert down["if"] == "inputs.phase == 'restore'"
    assert down["uses"] == "actions/download-artifact@v4"
    assert down["with"] == {"name": up["with"]["name"], "path": "~/zaychik-image"}
    loaded = by_name["Load the zaychik image"]
    assert loaded["if"] == "inputs.phase == 'restore'"
    assert loaded["run"] == "docker load -i ~/zaychik-image/zaychik.tar"


def test_the_compose_zaychik_service_is_the_image_the_action_builds():
    import yaml

    core = yaml.safe_load((REPO / "docker-compose.core.yml").read_text())
    service = core["services"]["zaychik"]
    assert (service["build"], service["image"]) == ("./zaychik", "zaychik:latest")
    action = REPO / ".github" / "actions" / "zaychik-image" / "action.yml"
    assert yaml.safe_load(action.read_text())["inputs"]["tag"]["default"] == service["image"]


def test_the_lanes_workflow_primes_the_zaychik_image_in_the_priming_job():
    prime = _lanes_workflow()["jobs"]["trino-plugins"]
    (step,) = [s for s in prime["steps"] if s.get("uses") == "./.github/actions/zaychik-image"]
    assert step["with"] == {"phase": "prime"}


@pytest.mark.parametrize(
    "job", ["suite", "cluster", "warehouse", "salesforce", "athena", "servicenow"]
)
def test_every_collecting_job_loads_the_zaychik_image_before_its_lane(job):
    steps = _suite_steps() if job == "suite" else _job_steps(job)
    names = [step.get("name") for step in steps]
    at = names.index("Restore the zaychik image")
    assert {k: steps[at][k] for k in _ZAYCHIK_RESTORE} == _ZAYCHIK_RESTORE
    assert at < names.index("Run lane")
    if job == "suite":
        assert _suite_job()["with"]["zaychik-image"] is True
        assert steps[at]["if"] == "inputs.zaychik-image"
        # No lane image cache loads a zaychik:latest from an older zaychik/ over it (REQ-1989).
        assert "Load images" not in names
    else:
        assert "trino-plugins" in _lanes_workflow()["jobs"][job]["needs"]


def test_no_lane_builds_the_zaychik_image_itself():
    workflow = (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    assert "build zaychik" not in workflow
    assert "docker build" not in workflow


def test_the_zaychik_build_names_its_maven_plugin_by_coordinates_on_a_pinned_maven():
    """A plugin prefix is resolved from Maven Central's group metadata, and a failed read of it is
    reported only as "No plugin found for prefix" (run 44379779451). The image's Maven release is
    pinned, as the provisa-functions build's is."""
    import re

    dockerfile = (REPO / "zaychik" / "Dockerfile").read_text()
    assert re.search(r"^FROM maven:\d+\.\d+\.\d+-eclipse-temurin-\d+ AS build$", dockerfile, re.M)
    assert re.search(
        r"^ARG DEPENDENCY_PLUGIN=org\.apache\.maven\.plugins:maven-dependency-plugin:\d+\.\d+\.\d+$",
        dockerfile,
        re.M,
    )
    assert not re.search(r"\bmvn\b[^\n]*\sdependency:", dockerfile)


def test_the_plugin_cache_self_test_keys_cannot_stand_in_for_the_real_key():
    """Run 40005357162: the warehouse job's restore missed the real key and took the self-test's
    entry, whose key extended it; its stand-in jars went into Trino. The self-test's part goes
    before the key, so the real key is never a prefix of a self-test key, and the self-test saves
    nothing under a key of its own."""
    import yaml

    leaf = yaml.safe_load((REPO / ".github" / "workflows" / "ci-leaf-check.yml").read_text())
    uses = [
        s["with"]
        for s in leaf["jobs"]["trino-plugins"]["steps"]
        if s.get("uses") == "./.github/actions/trino-plugins"
    ]
    prefixed = [w for w in uses if "key-prefix" in w]
    assert prefixed == [
        {
            "phase": "restore",
            "key-prefix": "leafcheck-${{ github.run_id }}-${{ github.run_attempt }}-",
        }
    ]
    assert [w["phase"] for w in uses if "key-prefix" not in w] == ["prime", "restore"]


def test_the_trino_plugin_pin_step_names_the_harness_pin(tmp_path):
    import subprocess

    pin = next(s for s in _plugin_cache_action() if s.get("name") == "Trino plugin pin")
    written = tmp_path / "output"
    action = REPO / ".github" / "actions" / "trino-plugins"
    subprocess.run(  # noqa: S603 — the workflow's own step, run at the repo root
        ["bash", "-eo", "pipefail", "-c", pin["run"]],
        cwd=REPO,
        env={**os.environ, "GITHUB_ACTION_PATH": str(action), "GITHUB_OUTPUT": str(written)},
        check=True,
    )
    import tests.trino_plugins as pins

    # The cache key names the pin and every plugin fetched at a version of its own.
    own = pins._TRINO_PLUGIN_VERSIONS
    key = "_".join([pins._TRINO_PLUGIN_VERSION, *(f"{n}-{own[n]}" for n in sorted(own))])
    lines = written.read_text().splitlines()
    assert lines[0] == f"version={key}"
    assert lines[1].removeprefix("jars=").split() == [
        f"trino/plugins/{n}/{pins.jar_name(n)}" for n in pins._TRINO_PLUGINS
    ]


# --- live lanes: what runs is decided by lane selection, and each lane names its secrets ---------


def _lanes_workflow() -> dict:
    import yaml

    return yaml.safe_load(
        (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    )


def _credentials_step(job: str) -> dict:
    (step,) = [s for s in _job_steps(job) if s.get("name") == "Credentials present"]
    return step


def test_the_live_salesforce_test_is_in_no_lane_but_its_own():
    """The org allows 15,000 API calls a day and a cold run costs about 2,450: the test carries
    requires_warehouse, and the nightly warehouse lane must not select it."""
    run_lane = _runner()
    marker = run_lane.LANES["warehouse"].marker
    assert marker == (
        "requires_warehouse and not requires_salesforce and not requires_athena and not requires_servicenow "
        "and not requires_microsoft_365 and not requires_google_workspace and not requires_quickbooks "
        "and not requires_shopify and not requires_polly_bakeoff and not requires_purview "
        "and not requires_alation"
    )
    assert run_lane.LANES["salesforce"].marker == "requires_salesforce"
    # Every other lane excludes the live tests through the base exclusion or its own marker.
    for name, lane in run_lane.LANES.items():
        if name in (*run_lane.LIVE, "polly_bakeoff"):
            continue
        assert "not requires_warehouse" in lane.marker or name in (
            "isolated",
            "smoke",
            "e2e",
            "cluster",
        )
    for test in ("test_salesforce_source_e2e.py", "test_cloudops_source_e2e.py"):
        source = (REPO / "tests" / "integration" / test).read_text()
        assert "pytest.mark.requires_warehouse" in source  # so no push lane selects it


def test_the_salesforce_lane_runs_only_when_a_dispatch_asks_for_it():
    job = _lanes_workflow()["jobs"]["salesforce"]
    assert job["if"] == (
        "(github.event_name == 'workflow_dispatch' && inputs.include_salesforce) "
        "&& needs.plan.outputs.salesforce == 'true'"
    )
    import yaml

    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    dispatch = caller[True]["workflow_dispatch"]["inputs"]["include_salesforce"]  # `on` is True
    assert dispatch["default"] is False
    assert caller["jobs"]["lanes"]["with"]["include_salesforce"] == (
        "${{ inputs.include_salesforce || false }}"
    )


def test_the_athena_lane_runs_only_when_a_dispatch_asks_for_it_with_its_secrets():
    """REQ-1981: the live account is used only when a dispatch asks for it, and a missing
    credential fails the lane by name."""
    run_lane = _runner()
    assert run_lane.LANES["athena"].marker == "requires_athena"
    job = _lanes_workflow()["jobs"]["athena"]
    assert job["if"] == (
        "(github.event_name == 'workflow_dispatch' && inputs.include_athena) "
        "&& needs.plan.outputs.athena == 'true'"
    )
    names = (
        "ATHENA_AWS_ACCESS_KEY_ID",
        "ATHENA_AWS_SECRET_ACCESS_KEY",
        "ATHENA_REGION",
        "ATHENA_S3_BUCKET",
    )
    assert {k: job["env"][k] for k in names} == {k: f"${{{{ secrets.{k} }}}}" for k in names}
    assert all(k in _credentials_step("athena")["run"] for k in names)
    import yaml

    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    assert caller[True]["workflow_dispatch"]["inputs"]["include_athena"]["default"] is False
    assert caller["jobs"]["lanes"]["with"]["include_athena"] == (
        "${{ inputs.include_athena || false }}"
    )
    assert "athena" in _lanes_workflow()["jobs"]["report"]["needs"]
    for test in ("test_athena_source_e2e.py", "test_athena_pipeline_e2e.py"):
        source = (REPO / "tests" / "integration" / test).read_text()
        assert "pytest.mark.requires_athena" in source


def test_the_servicenow_lane_runs_only_when_a_dispatch_asks_for_it_with_its_secrets():
    """REQ-1954: the live instance is read only when a dispatch asks for it, and a missing
    credential fails the lane by name."""
    run_lane = _runner()
    assert run_lane.LANES["servicenow"].marker == "requires_servicenow"
    job = _lanes_workflow()["jobs"]["servicenow"]
    assert job["if"] == (
        "(github.event_name == 'workflow_dispatch' && inputs.include_servicenow) "
        "&& needs.plan.outputs.servicenow == 'true'"
    )
    names = ("SERVICENOW_INSTANCE_URL", "SERVICENOW_USERNAME", "SERVICENOW_PASSWORD")
    assert {k: job["env"][k] for k in names} == {k: f"${{{{ secrets.{k} }}}}" for k in names}
    assert all(k in _credentials_step("servicenow")["run"] for k in names)
    import yaml

    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    assert caller[True]["workflow_dispatch"]["inputs"]["include_servicenow"]["default"] is False
    assert caller["jobs"]["lanes"]["with"]["include_servicenow"] == (
        "${{ inputs.include_servicenow || false }}"
    )
    assert "servicenow" in _lanes_workflow()["jobs"]["report"]["needs"]
    source = (REPO / "tests" / "integration" / "test_servicenow_source_e2e.py").read_text()
    assert "pytest.mark.requires_servicenow" in source


def test_the_servicenow_lane_reads_the_pinned_release_bundle():
    """REQ-1954: the e2e reads through the pinned release's pgwire-servicenow, restored by
    the lane as every other connector's bundle is (REQ-294: the app never fetches one); the lane builds no
    server of its own and takes no calcite ref, so a dispatch needs nothing beyond the instance's
    credentials."""
    steps = _job_steps("servicenow")
    assert not [
        s for s in steps if s.get("with", {}).get("repository") == "simpleishard-llc/calcite"
    ]
    assert not [s for s in steps if "build-bundle.sh" in s.get("run", "")]
    job = _lanes_workflow()["jobs"]["servicenow"]
    assert "PROVISA_PGWIRE_BUNDLE_SERVICENOW" not in str(job)
    assert [s for s in steps if s.get("uses") == "./.github/actions/pgwire-bundles"]
    assert "CALCITE_REF" not in _credentials_step("servicenow")["run"]
    import yaml

    lanes = _lanes_workflow()
    assert "servicenow_calcite_ref" not in lanes[True]["workflow_call"]["inputs"]
    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    assert "servicenow_calcite_ref" not in caller[True]["workflow_dispatch"]["inputs"]
    assert "servicenow_calcite_ref" not in caller["jobs"]["lanes"]["with"]


_M365_TESTS = (
    "tests/integration/test_microsoft365_live_e2e.py",
    "tests/integration/test_microsoft365_calendar_live_e2e.py",
)
_M365_SECRETS = ("M365_TENANT_ID", "M365_CLIENT_ID", "M365_CLIENT_SECRET", "M365_TEST_MAILBOXES")


def test_the_microsoft_365_lane_runs_only_when_a_dispatch_asks_for_it_with_its_secrets():
    """REQ-1923, REQ-1994: the maintainer's tenant is used only when a dispatch asks for it
    (maintainer 2026-11-10), and a missing credential fails the lane by name."""
    run_lane = _runner()
    assert run_lane.LANES["microsoft_365"].marker == "requires_microsoft_365"
    assert "microsoft_365" in run_lane.LIVE and "microsoft_365" not in run_lane.SUITE
    job = _lanes_workflow()["jobs"]["microsoft_365"]
    assert job["if"] == (
        "(github.event_name == 'workflow_dispatch' && inputs.include_microsoft_365) "
        "&& needs.plan.outputs.microsoft_365 == 'true'"
    )
    names = _M365_SECRETS
    assert {k: job["env"][k] for k in names} == {k: f"${{{{ secrets.{k} }}}}" for k in names}
    # The tests drive the loader directly: no stack is brought up for them.
    assert job["env"]["PYTEST_NO_DOCKER"] == "1"
    assert "microsoft_365 --junitxml results/microsoft_365/junit.xml" in str(
        [s.get("run") for s in _job_steps("microsoft_365")]
    )
    import yaml

    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    assert caller[True]["workflow_dispatch"]["inputs"]["include_microsoft_365"]["default"] is False
    assert caller["jobs"]["lanes"]["with"]["include_microsoft_365"] == (
        "${{ inputs.include_microsoft_365 || false }}"
    )
    for name in names:
        assert caller["jobs"]["lanes"]["secrets"][name] == f"${{{{ secrets.{name} }}}}"
    assert "microsoft_365" in _lanes_workflow()["jobs"]["report"]["needs"]


def test_the_microsoft_365_lane_selects_every_live_m365_test_and_the_warehouse_lane_none():
    """Both live M365 modules carry requires_warehouse (a skip fails them by name) and
    requires_microsoft_365: only the microsoft_365 lane selects them. The warehouse lane's
    exclusion still holds -- its nightly job is handed no M365 secret."""
    run_lane = _runner()
    for path in _M365_TESTS:
        tests = run_lane.test_markers(path)
        assert tests
        for test, variants in tests.items():
            for marks in variants:
                assert {"requires_warehouse", "requires_microsoft_365"} <= marks, test
                lanes = [
                    lane
                    for lane in run_lane.LANES
                    if run_lane._in_lane(lane, path) and run_lane.selects(lane, marks)
                ]
                assert lanes == ["microsoft_365"], (test, lanes)
    assert not set(_M365_SECRETS) & set(_lanes_workflow()["jobs"]["warehouse"]["env"])


_GWS_SECRETS = ("GWS_SERVICE_ACCOUNT_KEY_FILE", "GWS_TEST_MAILBOXES")


def test_the_google_workspace_lane_runs_only_when_a_dispatch_asks_for_it_with_its_secrets():
    """REQ-2280 (maintainer 2026-11-26): the live Google Workspace tests run in their own on-demand
    lane, like microsoft_365, never nightly. Its job reads the `live` environment's service
    account key (written to a file, whose path the tests read) and test mailboxes, and a missing
    one fails the lane by name."""
    run_lane = _runner()
    assert run_lane.LANES["google_workspace"].marker == "requires_google_workspace"
    assert "google_workspace" in run_lane.LIVE and "google_workspace" not in run_lane.SUITE
    assert "requires_google_workspace" not in run_lane.NO_CI_LANE
    job = _lanes_workflow()["jobs"]["google_workspace"]
    assert job["if"] == (
        "(github.event_name == 'workflow_dispatch' && inputs.include_google_workspace) "
        "&& needs.plan.outputs.google_workspace == 'true'"
    )
    assert job["environment"] == "live"
    assert job["env"]["GWS_SERVICE_ACCOUNT_KEY"] == "${{ secrets.GWS_SERVICE_ACCOUNT_KEY_FILE }}"
    assert job["env"]["GWS_TEST_MAILBOXES"] == "${{ secrets.GWS_TEST_MAILBOXES }}"
    assert job["env"]["PYTEST_NO_DOCKER"] == "1"
    steps = _job_steps("google_workspace")
    (present,) = [s for s in steps if s.get("name") == "Credentials present"]
    assert "GWS_SERVICE_ACCOUNT_KEY GWS_TEST_MAILBOXES" in present["run"]
    assert "GWS_SERVICE_ACCOUNT_KEY_FILE=$RUNNER_TEMP/gws-key.json" in present["run"]
    assert "google_workspace --junitxml results/google_workspace/junit.xml" in str(
        [s.get("run") for s in steps]
    )
    import yaml

    lanes = _lanes_workflow()
    assert lanes[True]["workflow_call"]["inputs"]["include_google_workspace"]["default"] is False
    caller = yaml.safe_load((REPO / ".github" / "workflows" / "integration-suite.yml").read_text())
    assert (
        caller[True]["workflow_dispatch"]["inputs"]["include_google_workspace"]["default"] is False
    )
    assert caller["jobs"]["lanes"]["with"]["include_google_workspace"] == (
        "${{ inputs.include_google_workspace || false }}"
    )
    for name in _GWS_SECRETS:
        assert name in lanes[True]["workflow_call"]["secrets"]
        assert caller["jobs"]["lanes"]["secrets"][name] == f"${{{{ secrets.{name} }}}}"
    assert "google_workspace" in lanes["jobs"]["report"]["needs"]
    assert not set(_GWS_SECRETS) & set(lanes["jobs"]["warehouse"]["env"])


def test_a_targeted_gdrive_run_is_routed_to_the_google_workspace_lane_when_included(
    monkeypatch, capsys
):
    run_lane = _runner()
    test = (
        "tests/integration/test_cloud_drive_transports_live.py"
        "::test_gdrive_folder_csv_reads_as_the_file_does"
    )
    monkeypatch.setenv("PROVISA_LANE_TESTS", test)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",,,,,")
    with pytest.raises(ValueError) as refused:
        run_lane.matrix("all")
    assert "needs google_workspace" in str(refused.value)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",,,,,google_workspace")
    assert run_lane.matrix("all")["include"] == []
    assert run_lane.routes(run_lane.runnable_lanes()) == {"google_workspace": [test]}
    run_lane.main(["--has-targets", "google_workspace"])
    assert capsys.readouterr().out.strip() == "true"


def test_the_live_drive_tests_run_only_in_the_lane_holding_their_credentials():
    """REQ-2280: the OneDrive test signs in to the M365 tenant, so only the microsoft_365 lane
    selects it; the Google Drive test signs in to the Workspace domain (domain-wide delegation),
    so only the google_workspace lane. Run 45862171059: the OneDrive test, marked
    requires_microsoft_365 alone, was selected by core too, whose job has no M365 secret."""
    run_lane = _runner()
    path = "tests/integration/test_cloud_drive_transports_live.py"
    want = {
        f"{path}::test_onedrive_folder_csv_reads_as_the_file_does": ["microsoft_365"],
        f"{path}::test_gdrive_folder_csv_reads_as_the_file_does": ["google_workspace"],
    }
    tests = run_lane.test_markers(path)
    assert set(tests) == set(want)
    for test, variants in tests.items():
        for marks in variants:
            lanes = [
                lane
                for lane in run_lane.LANES
                if run_lane._in_lane(lane, path) and run_lane.selects(lane, marks)
            ]
            assert lanes == want[test], (test, lanes)


def test_a_targeted_m365_run_is_routed_to_its_lane_only_when_the_dispatch_includes_it(
    monkeypatch, capsys
):
    run_lane = _runner()
    monkeypatch.setenv("PROVISA_LANE_TESTS", " ".join(_M365_TESTS))
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",,,,")
    with pytest.raises(ValueError) as refused:
        run_lane.matrix("all")
    assert "needs microsoft_365" in str(refused.value)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",,,,microsoft_365")
    assert run_lane.matrix("all")["include"] == []
    assert run_lane.routes(run_lane.runnable_lanes()) == {"microsoft_365": list(_M365_TESTS)}
    run_lane.main(["--has-targets", "microsoft_365"])
    assert capsys.readouterr().out.strip() == "true"
    run_lane.main(["--has-targets", "warehouse"])
    assert capsys.readouterr().out.strip() == "false"
    monkeypatch.delenv("PROVISA_INCLUDE_LIVE")
    assert run_lane.targets("microsoft_365", None) == list(_M365_TESTS)
    cmd = run_lane.command("microsoft_365", None, [])
    at = cmd.index("-m", 3)  # after `python -m pytest`
    assert cmd[3:at] == list(_M365_TESTS)
    assert cmd[at + 1 : at + 4] == ["requires_microsoft_365", "-o", "addopts="]


def test_the_salesforce_lane_keeps_its_describe_caches_between_runs_by_org():
    steps = {s.get("name"): s for s in _job_steps("salesforce")}
    names = list(steps)
    restore, save = (
        steps["Restore Salesforce describe caches"],
        steps["Cache Salesforce describe caches"],
    )
    assert (
        names.index("Credentials present") < names.index(restore["name"]) < names.index("Run lane")
    )
    assert names.index("Run lane") < names.index(save["name"])
    assert restore["with"]["path"] == save["with"]["path"]
    for kept in ("salesforce-itest-state", "itest-trino-salesforce-describe"):
        # Where the tests keep them: default_cache_root, which the lane leaves at its default.
        assert f"~/.cache/provisa/runtime_deps/{kept}" in save["with"]["path"]
    assert restore["with"]["key"] == save["with"]["key"]
    assert "steps.org.outputs.digest" in save["with"]["key"]
    assert restore["with"]["restore-keys"].endswith("${{ steps.org.outputs.digest }}-")
    assert "PROVISA_RUNTIME_DEPS_CACHE" not in _lanes_workflow()["jobs"]["salesforce"]["env"]


_CLOUDOPS_SECRETS = [
    "CLOUDOPS_AZURE_TENANT_ID",
    "CLOUDOPS_AZURE_CLIENT_ID",
    "CLOUDOPS_AZURE_CLIENT_SECRET",
    "CLOUDOPS_AZURE_SUBSCRIPTION_IDS",
    "CLOUDOPS_AWS_ACCESS_KEY_ID",
    "CLOUDOPS_AWS_SECRET_ACCESS_KEY",
    "CLOUDOPS_AWS_ACCOUNT_IDS",
    "CLOUDOPS_AWS_REGION",
    "CLOUDOPS_GCP_PROJECT_IDS",
]
_SALESFORCE_SECRETS = [
    "SF_LOGIN_URL",
    "SF_CONSUMER_KEY",
    "SF_CONSUMER_SECRET",
    "SF_PASSWORD",
    "SF_SECURITY_TOKEN",
    "SF_NICKNAME",
]


@pytest.mark.parametrize(
    ("job", "secrets"),
    [
        ("warehouse", [*_CLOUDOPS_SECRETS, "CLOUDOPS_GCP_CREDENTIALS_JSON_BASE64"]),
        ("salesforce", _SALESFORCE_SECRETS),
        ("microsoft_365", list(_M365_SECRETS)),
    ],
)
def test_a_live_lane_declares_its_secrets_and_fails_by_name_when_one_is_missing(job, secrets):
    """A live test runs in CI only in a lane whose job is handed its secrets and checks them
    before anything runs: a missing one ends the lane naming it, it is never a skipped test."""
    declared = {**_lanes_workflow()["jobs"][job]["env"], **_credentials_step(job).get("env", {})}
    script = _credentials_step(job)["run"]
    checked = set(re.search(r"for v in (.*?); do", script, re.S).group(1).replace("\\", "").split())
    for name in secrets:
        assert declared[name] == f"${{{{ secrets.{name} }}}}"
        assert name in checked
    # The microsoft_365 job reads its secrets from the `live` environment (maintainer 2026-11-10).
    where = "secrets of environment live" if job == "microsoft_365" else "repo secrets"
    assert f"{where} not set:$missing" in script and "exit 1" in script


def test_the_cloudops_gcp_key_reaches_the_test_as_a_file_and_is_never_printed():
    script = _credentials_step("warehouse")["run"]
    assert (
        "printf '%s' \"$CLOUDOPS_GCP_CREDENTIALS_JSON_BASE64\" | base64 -d > "
        '"$RUNNER_TEMP/cloudops-gcp-key.json"'
    ) in script
    assert (
        'CLOUDOPS_GCP_CREDENTIALS_PATH=$RUNNER_TEMP/cloudops-gcp-key.json" >> "$GITHUB_ENV"'
        in script
    )
    assert "echo $CLOUDOPS" not in script and 'echo "$CLOUDOPS' not in script


def _workflow_jobs() -> list[tuple[str, str, dict]]:
    import yaml

    found = []
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            found.append((path.name, name, job))
    return found


def _collects_the_container_suite(command: str) -> bool:
    return (
        ("pytest" in command or "run_lane.py" in command)
        and "--matrix" not in command
        and any(
            d in command for d in ("tests/integration", "tests/steps", "tests/e2e", "run_lane.py")
        )
    )


def test_every_job_that_collects_the_container_suite_restores_the_trino_plugins_by_pin():
    """The container suite mounts the pinned Trino plugin jars, and a fetch from inside collection
    ended the run before any test (37874425655: HTTP 404; release 510's lane core 17/18: HTTP 429,
    run 44081179966). Every job that collects tests/integration, tests/steps or tests/e2e restores
    them through the one plugin-cache action before its tests -- as a call of the lane workflow
    with `trino-plugins: true`, or with the action's step of its own. A NixOS lane restores them on
    the runner before the guest boots, since the guest copies the checkout jars and all.
    (test_ci_workflow_structure.py checks each restore needs the job that primes the cache.)"""
    collecting, no_stack = [], []
    for workflow, job, body in _workflow_jobs():
        if body.get("uses") == LANE:
            if _collects_the_container_suite(str(body["with"]["run"])):
                collecting.append(f"{workflow}:{job}")
                assert body["with"].get("trino-plugins") is True, (
                    f"{workflow}:{job} collects the container suite without the Trino plugin cache"
                )
            continue
        steps = body.get("steps") or []
        runs = [(i, s.get("run") or "") for i, s in enumerate(steps)]
        tests_at = [i for i, run in runs if _collects_the_container_suite(run)]
        if not tests_at:
            continue
        if (body.get("env") or {}).get("PYTEST_NO_DOCKER") == "1":
            # tests/conftest.py brings up no stack and fetches no plugin under PYTEST_NO_DOCKER.
            no_stack.append(f"{workflow}:{job}")
            continue
        collecting.append(f"{workflow}:{job}")
        names = [s.get("name") for s in steps]
        assert "Restore Trino plugins" in names, (
            f"{workflow}:{job} collects the container suite without the Trino plugin cache"
        )
        phase = next(s for s in steps if s.get("name") == "Restore Trino plugins")["with"]["phase"]
        assert _plugin_cache_step(steps, phase) < tests_at[0], f"{workflow}:{job}"
        if any("packaging/nixos/vm-run" in run for _i, run in runs):
            boot = next(
                i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/nixos-vm"
            )
            assert _plugin_cache_step(steps, phase) < boot, f"{workflow}:{job}"
    assert sorted(collecting) == [
        "amd64-engines.yml:exasol",
        "demo-bundles.yml:bundle",
        "integration-suite-lanes.yml:athena",
        "integration-suite-lanes.yml:cluster",
        "integration-suite-lanes.yml:salesforce",
        "integration-suite-lanes.yml:servicenow",
        "integration-suite-lanes.yml:suite",
        "integration-suite-lanes.yml:warehouse",
        "nixos.yml:lane",
        "polly-bakeoff.yml:bakeoff",
    ], collecting
    assert no_stack == [
        "integration-suite-lanes.yml:microsoft_365",
        "integration-suite-lanes.yml:google_workspace",
    ], no_stack


@pytest.mark.parametrize(
    "lane", ["warehouse", "salesforce", "athena", "servicenow", "microsoft_365", "google_workspace"]
)
def test_a_live_lane_runs_only_the_named_tests_of_a_targeted_run(lane):
    # A targeted dispatch with include_warehouse ran the whole warehouse lane (~108 tests, 35+
    # minutes): the live jobs were not handed the run's named tests.
    job = _lanes_workflow()["jobs"][lane]
    assert job["env"]["PROVISA_LANE_TESTS"] == "${{ inputs.tests }}"
    # microsoft_365 and google_workspace run with PYTEST_NO_DOCKER: they need no plugin jars. Every
    # live lane restores the pgwire bundles the run's priming job staged (923ee1179d).
    expected = (
        ["plan", "pgwire-bundles"]
        if lane in ("microsoft_365", "google_workspace")
        else ["plan", "trino-plugins", "pgwire-bundles"]
    )
    assert job["needs"] == expected
    assert job["if"].endswith(f"&& needs.plan.outputs.{lane} == 'true'")
    plan = _lanes_workflow()["jobs"]["plan"]
    assert plan["outputs"][lane] == f"${{{{ steps.plan.outputs.{lane} }}}}"
    step = next(s for s in plan["steps"] if s.get("id") == "plan")
    assert "run_lane.py --has-targets" in step["run"]


_MIXED = """
import pytest

pytestmark = [pytest.mark.integration]


def test_plain():
    pass


@pytest.mark.requires_sparql
def test_on_fuseki():
    pass


class TestKafka:
    pytestmark = pytest.mark.requires_kafka

    def test_topic(self):
        pass
"""

_PARAMETRIZED = """
import pytest

pytestmark = [pytest.mark.integration]
_ENGINES = ["duckdb", "snowflake"]


@pytest.mark.parametrize(
    "engine",
    [pytest.param(e, marks=[] if e == "duckdb" else [pytest.mark.requires_warehouse])
     for e in _ENGINES],
)
def test_certified(engine):
    pass


@pytest.fixture(params=["duckdb", pytest.param("trino", marks=pytest.mark.requires_neo4j)])
def engine(request):
    return request.param


@pytest.fixture
def server(engine):
    return engine


def test_through_the_server(server):
    pass
"""

_WAREHOUSE = """
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]


def test_published():
    pass
"""

_DEMO_WALK = """
import pytest

pytestmark = [pytest.mark.demo_walk, pytest.mark.integration, pytest.mark.local_platform]


def test_a_visitor_walks_the_demo():
    pass
"""

_MIXED_FILE = "tests/integration/test_mixed.py"
_PARAM_FILE = "tests/integration/test_parametrized.py"
_WAREHOUSE_FILE = "tests/integration/test_warehouse_only.py"
_DEMO_WALK_FILE = "tests/integration/test_sandbox_visitor_walk.py"


@pytest.fixture()
def runner(tmp_path, monkeypatch):
    """The runner over a repository holding only the two modules above."""
    module = _runner()
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.delenv("PROVISA_INCLUDE_LIVE", raising=False)
    (tmp_path / "tests" / "integration").mkdir(parents=True)
    (tmp_path / _MIXED_FILE).write_text(_MIXED)
    (tmp_path / _PARAM_FILE).write_text(_PARAMETRIZED)
    (tmp_path / _WAREHOUSE_FILE).write_text(_WAREHOUSE)
    (tmp_path / _DEMO_WALK_FILE).write_text(_DEMO_WALK)
    return module


def test_markers_are_read_from_the_module_its_classes_and_each_test(runner):
    assert runner.test_markers(_MIXED_FILE) == {
        f"{_MIXED_FILE}::test_plain": [frozenset({"integration"})],
        f"{_MIXED_FILE}::test_on_fuseki": [frozenset({"integration", "requires_sparql"})],
        f"{_MIXED_FILE}::TestKafka::test_topic": [frozenset({"integration", "requires_kafka"})],
    }


def test_a_marked_parameter_is_a_variant_of_its_test_however_it_reaches_it(runner):
    marks = runner.test_markers(_PARAM_FILE)
    certified = {
        m - {"integration", "parametrize"} for m in marks[f"{_PARAM_FILE}::test_certified"]
    }
    assert certified == {frozenset(), frozenset({"requires_warehouse"})}
    assert set(marks[f"{_PARAM_FILE}::test_through_the_server"]) == {
        frozenset({"integration"}),
        frozenset({"integration", "requires_neo4j"}),
    }


def test_a_targeted_file_runs_in_every_lane_that_selects_one_of_its_tests(runner, monkeypatch):
    # ci/sparqlsrc (run 39836681175), ci/esheal (run 39873270651): dispatched on core alone, the
    # tests only the datastores lane selects were deselected and the run reported success.
    monkeypatch.setenv("PROVISA_LANE_TESTS", _MIXED_FILE)
    include = runner.matrix("core")["include"]
    assert [(e["lane"], e["shard"]) for e in include] == [
        ("core", ""),
        ("kafka", ""),
        ("datastores", ""),
    ]
    for lane in ("core", "kafka", "datastores"):
        assert runner.targets(lane, None) == [_MIXED_FILE]
    assert runner.targets("neo4j", None) == []


def test_a_named_test_runs_only_in_the_lane_that_selects_it(runner, monkeypatch):
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_MIXED_FILE}::test_on_fuseki")
    assert [e["lane"] for e in runner.matrix("core")["include"]] == ["datastores"]
    assert runner.targets("datastores", "2/6") == [f"{_MIXED_FILE}::test_on_fuseki"]
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_MIXED_FILE}::TestKafka")
    assert [e["lane"] for e in runner.matrix("all")["include"]] == ["kafka"]


def test_a_test_only_a_live_lane_selects_is_refused_unless_the_dispatch_includes_it(
    runner, monkeypatch, capsys
):
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_PARAM_FILE}::test_certified")
    with pytest.raises(ValueError) as refused:
        runner.matrix("all")
    said = str(refused.value)
    assert f"{_PARAM_FILE}::test_certified" in said
    assert "requires_warehouse" in said and "needs warehouse" in said
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",warehouse,,")
    assert [e["lane"] for e in runner.matrix("all")["include"]] == ["core"]
    runner.main(["--has-targets", "warehouse"])
    assert capsys.readouterr().out.strip() == "true"
    runner.main(["--has-targets", "salesforce"])
    assert capsys.readouterr().out.strip() == "false"


def _ran(runner, monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(runner.subprocess, "call", lambda cmd, **k: calls.append(cmd) or 0)
    return calls


def test_a_warehouse_test_is_planned_when_the_dispatch_includes_the_warehouse(
    runner, monkeypatch, capsys
):
    monkeypatch.setenv("PROVISA_LANE_TESTS", _WAREHOUSE_FILE)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", "warehouse,,,")
    assert runner.matrix("warehouse")["include"] == []
    runner.main(["--has-targets", "warehouse"])
    assert capsys.readouterr().out.strip() == "true"


def test_a_warehouse_test_is_refused_by_name_when_the_dispatch_leaves_the_warehouse_out(
    runner, monkeypatch, capsys
):
    monkeypatch.setenv("PROVISA_LANE_TESTS", _WAREHOUSE_FILE)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", ",,,")
    with pytest.raises(ValueError) as refused:
        runner.matrix("warehouse")
    assert (
        f"{_WAREHOUSE_FILE}::test_published [integration, requires_warehouse] needs warehouse"
        in str(refused.value)
    )


def test_a_live_lanes_own_job_runs_its_named_tests_without_the_dispatchs_include(
    runner, monkeypatch
):
    # Run 39983405847 (lanes=warehouse, include_warehouse): the plan carried PROVISA_INCLUDE_LIVE
    # and passed, but the warehouse job, which does not, refused every test it was handed.
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_WAREHOUSE_FILE} {_MIXED_FILE}::test_plain")
    monkeypatch.delenv("PROVISA_INCLUDE_LIVE", raising=False)
    calls = _ran(runner, monkeypatch)
    assert runner.main(["warehouse"]) == 0
    assert runner.main(["core"]) == 0
    assert [c[3 : c.index("-m", 3)] for c in calls] == [
        [_WAREHOUSE_FILE],
        [f"{_MIXED_FILE}::test_plain"],
    ]


def test_a_demo_walk_test_is_refused_saying_which_workflow_runs_it(runner, monkeypatch):
    # ci/gqlir (run 39983391673): the visitor walk needs a demo bundle that demo-bundles.yml
    # builds, so no integration-suite dispatch can run it.
    monkeypatch.setenv("PROVISA_LANE_TESTS", _DEMO_WALK_FILE)
    monkeypatch.setenv("PROVISA_INCLUDE_LIVE", "warehouse,salesforce,athena,servicenow")
    with pytest.raises(ValueError, match=r"needs demo_walk \(run by demo-bundles\.yml"):
        runner.matrix("all")
    calls = _ran(runner, monkeypatch)
    assert runner.main(["demo_walk"]) == 0  # demo-bundles.yml's own run of it
    assert calls[0][3 : calls[0].index("-m", 3)] == [_DEMO_WALK_FILE]


def test_a_test_the_module_does_not_hold_is_refused(runner, monkeypatch):
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_MIXED_FILE}::test_x")
    with pytest.raises(ValueError, match="no such test"):
        runner.matrix("core")


def test_a_parametrized_id_names_its_test(runner, monkeypatch):
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_PARAM_FILE}::test_through_the_server[duckdb]")
    assert [e["lane"] for e in runner.matrix("core")["include"]] == ["core", "neo4j"]


_TWO_TESTS = """
import pytest

pytestmark = [pytest.mark.integration]


def test_one():
    pass


def test_two():
    pass
"""


def test_a_targeted_run_longer_than_a_core_shard_is_dealt_into_shards_that_each_fit(
    runner, monkeypatch
):
    # Run 52060431429 (fix/hot-promote-on-read): 41 named files ran as one core job, and its lane
    # budget ran out with 73 of 548 tests never started. A targeted run of a planned lane is dealt
    # out by measured time, as the whole lane is.
    files = [f"tests/integration/test_long_{i}.py" for i in range(5)]
    for f in files:
        (runner.REPO / f).write_text(_TWO_TESTS)
    capacity = runner.capacity_s("core")
    seconds = {f: capacity * 0.4 for f in files}
    monkeypatch.setattr(runner, "recorded_seconds", lambda lane: seconds)
    split = [f"{files[4]}::test_one", f"{files[4]}::test_two"]
    named = [*files[:4], *split]
    monkeypatch.setenv("PROVISA_LANE_TESTS", " ".join(named))
    include = runner.matrix("core")["include"]
    assert [(e["lane"], e["shard"]) for e in include] == [
        ("core", "1/3"),
        ("core", "2/3"),
        ("core", "3/3"),
    ]
    parts = [runner.targets("core", f"{k}/3") for k in (1, 2, 3)]
    assert sorted(t for p in parts for t in p) == sorted(named)  # every named test once
    for part in parts:
        assert runner.shard_load(list({t.split("::", 1)[0]: 0 for t in part}), seconds) <= capacity
    assert any(part[-2:] == split for part in parts)  # a file's named tests stay together
    calls = _ran(runner, monkeypatch)
    assert runner.main(["core", "--shard", "2/3"]) == 0
    assert calls[0][3 : calls[0].index("-m", 3)] == parts[1]
    with pytest.raises(ValueError, match="is 3 shards"):
        runner.targets("core", "1/2")


def test_a_targeted_run_a_core_shard_holds_is_one_job(runner, monkeypatch):
    files = [f"tests/integration/test_long_{i}.py" for i in range(2)]
    for f in files:
        (runner.REPO / f).write_text(_TWO_TESTS)
    seconds = {f: runner.capacity_s("core") * 0.4 for f in files}
    monkeypatch.setattr(runner, "recorded_seconds", lambda lane: seconds)
    monkeypatch.setenv("PROVISA_LANE_TESTS", " ".join(files))
    assert [(e["lane"], e["shard"]) for e in runner.matrix("core")["include"]] == [("core", "")]
    assert runner.targets("core", None) == files


def test_a_targeted_run_naming_a_missing_file_is_refused(monkeypatch):
    runner = _runner()
    monkeypatch.setenv("PROVISA_LANE_TESTS", "tests/integration/test_no_such_file.py::test_x")
    with pytest.raises(ValueError, match="no such test file"):
        runner.matrix("core")


def test_a_lane_routed_a_test_that_then_selects_none_of_it_fails(runner, monkeypatch):
    """A lane that collects nothing of what it was routed means the markers were read differently
    from pytest and the test ran nowhere: a failure, never a pass with nothing run."""
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_MIXED_FILE}::test_on_fuseki")
    monkeypatch.setattr(runner.subprocess, "call", lambda *a, **k: 5)
    assert runner.main(["datastores"]) == 1
    assert runner.main(["core"]) == 0  # routed nothing: not run at all
    monkeypatch.setattr(runner.subprocess, "call", lambda *a, **k: 1)
    assert runner.main(["datastores"]) == 1
    monkeypatch.delenv("PROVISA_LANE_TESTS")
    monkeypatch.setattr(runner.subprocess, "call", lambda *a, **k: 5)
    assert runner.main(["neo4j"]) == 5


# Lanes no dispatch of integration-suite.yml runs: a test only they select is never routed.
_NO_CI_LANE = {
    "packaging",
    "requires_microsoft_365",
    "requires_google_workspace",
    "requires_quickbooks",
    "requires_shopify",
    "requires_purview",
    "requires_alation",
}


def test_every_test_of_the_repository_is_read_and_some_lane_selects_it():
    runner = _runner()
    for path in runner.test_files(("tests/integration", "tests/steps", "tests/e2e")):
        for test, variants in runner.test_markers(path).items():
            for marks in variants:
                lanes = [
                    lane
                    for lane in runner.LANES
                    if runner._in_lane(lane, path) and runner.selects(lane, marks)
                ]
                assert lanes or marks & runner.NO_CI_LANE.keys(), (test, sorted(marks))


def test_a_live_lane_is_planned_whole_for_a_run_that_names_no_test(monkeypatch, capsys):
    runner = _runner()
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    runner.main(["--has-targets", "warehouse"])
    assert capsys.readouterr().out.strip() == "true"


def test_the_plan_routes_the_cluster_job_and_passes_the_included_live_lanes():
    step = next(s for s in _lanes_workflow()["jobs"]["plan"]["steps"] if s.get("id") == "plan")
    assert "run_lane.py --has-targets cluster" in step["run"]
    for lane in (
        "warehouse",
        "salesforce",
        "athena",
        "servicenow",
        "microsoft_365",
        "google_workspace",
    ):
        assert f"inputs.include_{lane} && '{lane}'" in step["env"]["PROVISA_INCLUDE_LIVE"]
        assert f"outputs.{lane} }}}}" in str(_lanes_workflow()["jobs"]["plan"]["outputs"])


def test_the_leak_lane_runs_only_when_named(monkeypatch):
    """REQ-2149: the leak loop takes about half an hour, so an "all" run leaves it out; a dispatch
    naming it runs it, and no other lane selects its test."""
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    run_lane = _runner()
    lanes = lambda selection: [job["lane"] for job in run_lane.matrix(selection)["include"]]  # noqa: E731
    assert "leak" not in lanes("all")
    assert lanes("leak") == ["leak"]
    assert "not leak" in run_lane._BASE
    # deselected by default: a term of addopts' -m expression, wherever it stands in it
    addopts = shlex.split(
        tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"][
            "addopts"
        ]
    )
    marks = addopts[addopts.index("-m") + 1]
    assert "not leak" in marks.split(" and "), marks


def test_a_measurement_runs_only_when_named(monkeypatch):
    """The GraphQL explorer's query time is a measurement of about five minutes and an npm ci: no
    lane of an "all" run takes it, and a run naming it runs it once, in the measure lane."""
    path = "tests/integration/test_ui_query_time_measure.py"
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    run_lane = _runner()
    everywhere = {job["lane"] for job in run_lane.matrix("all")["include"]}
    marks = [m for sets in run_lane.test_markers(path).values() for m in sets]
    assert marks
    taking = {lane for lane in run_lane.LANES for m in marks if run_lane.selects(lane, m)}
    assert taking == {"measure"}
    assert "measure" not in everywhere
    assert [job["lane"] for job in run_lane.matrix("measure")["include"]] == ["measure"]
    # deselected by default, so a plain pytest run of the directory leaves it out
    ini = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    addopts = shlex.split(ini["addopts"])
    default = addopts[addopts.index("-m") + 1]
    assert not any(run_lane._selected(default, m) for m in marks), default
    monkeypatch.setenv("PROVISA_LANE_TESTS", path)
    assert [job["lane"] for job in run_lane.matrix("all")["include"]] == ["measure"]
    assert run_lane.targets("measure", None) == [path]


# --- an untargeted "all" run: every test under the suite's paths has a lane ---------------------

# A cluster test placed under tests/integration: the cluster lane reads only its own file, and every
# lane of the suite's paths excludes cluster, so no lane selects it, and cluster is no NO_CI_LANE
# marker.
_NO_LANE = """
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.cluster]


def test_installs():
    pass
"""
_NO_LANE_FILE = "tests/integration/test_no_lane.py"


def test_an_all_run_is_refused_while_a_test_is_selected_by_no_lane(runner, monkeypatch):
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    assert runner.unselected() == []  # the fixture's modules: each has a lane, demo_walk's too
    assert {e["lane"] for e in runner.matrix("all")["include"]} >= {"core", "kafka"}
    (runner.REPO / _NO_LANE_FILE).write_text(_NO_LANE)
    assert runner.unselected() == [f"{_NO_LANE_FILE}::test_installs [cluster, integration]"]
    with pytest.raises(ValueError) as refused:
        runner.matrix("all")
    assert f"{_NO_LANE_FILE}::test_installs [cluster, integration]" in str(refused.value)
    assert "selected by no lane" in str(refused.value)
    # A selection of lanes, and a targeted run, are not "all": the rule is the untargeted run's.
    assert [e["lane"] for e in runner.matrix("kafka")["include"]] == ["kafka"]
    monkeypatch.setenv("PROVISA_LANE_TESTS", f"{_MIXED_FILE}::TestKafka")
    assert [e["lane"] for e in runner.matrix("all")["include"]] == ["kafka"]


def test_a_variant_no_lane_selects_is_named_though_its_test_has_a_lane(runner, monkeypatch):
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    (runner.REPO / _NO_LANE_FILE).write_text(
        _PARAMETRIZED.replace("pytest.mark.requires_neo4j", "pytest.mark.cluster")
    )
    assert runner.unselected() == [
        f"{_NO_LANE_FILE}::test_through_the_server [cluster, integration]"
    ]


@pytest.mark.parametrize(
    "exempt",
    [
        "packaging",
        "requires_quickbooks",
        "requires_shopify",
        "requires_purview",
        "requires_alation",
    ],
)
def test_a_test_no_lane_selects_is_refused_unless_it_carries_a_no_ci_lane_marker(
    runner, monkeypatch, exempt
):
    """Maintainer 2026-11-10: the rule, with named exemptions. A lane-less test is refused; the same
    test carrying a NO_CI_LANE marker runs where that marker's reason says, and is not."""
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    assert exempt in runner.NO_CI_LANE
    assert "cluster" not in runner.NO_CI_LANE
    (runner.REPO / _NO_LANE_FILE).write_text(_NO_LANE)
    with pytest.raises(ValueError, match="selected by no lane") as refused:
        runner.matrix("all")
    assert f"{_NO_LANE_FILE}::test_installs [cluster, integration]" in str(refused.value)
    (runner.REPO / _NO_LANE_FILE).write_text(
        _NO_LANE.replace("pytest.mark.cluster]", f"pytest.mark.cluster, pytest.mark.{exempt}]")
    )
    assert runner.unselected() == []
    assert {e["lane"] for e in runner.matrix("all")["include"]} >= {"core", "kafka"}


def test_an_exemption_covers_only_the_variants_that_carry_it(runner, monkeypatch):
    """A parameter marked with an exempt marker excuses that variant; its unmarked sibling that no
    lane selects is still named. (test_certified's warehouse variant has a lane: warehouse.)"""
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    (runner.REPO / _NO_LANE_FILE).write_text(
        _PARAMETRIZED.replace(
            "pytestmark = [pytest.mark.integration]",
            "pytestmark = [pytest.mark.integration, pytest.mark.cluster]",
        ).replace("pytest.mark.requires_neo4j", "pytest.mark.requires_quickbooks")
    )
    assert runner.unselected() == [
        f"{_NO_LANE_FILE}::test_certified [cluster, integration, parametrize]",
        f"{_NO_LANE_FILE}::test_through_the_server [cluster, integration]",
    ]


def test_every_no_ci_lane_marker_says_where_its_tests_run_and_is_a_registered_marker():
    runner = _runner()
    registered = {
        line.split(":", 1)[0].strip()
        for line in tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["pytest"][
            "ini_options"
        ]["markers"]
    }
    for marker, reason in runner.NO_CI_LANE.items():
        assert marker in registered, marker
        assert reason.strip(), marker


def test_the_smoke_check_runs_in_the_smoke_workflow_and_in_no_suite_lane():
    # REQ-1989: tests/smoke needs the UI's node modules and Chromium, which smoke.yml installs and
    # no suite lane does (release 509: the isolated lane failed every run with "Cannot find package
    # '@playwright/test'"). The lane selects by marker and directory: the smoke module's `isolated`
    # marker must not pull it into the isolated lane.
    runner = _runner()
    path = "tests/smoke/test_main_is_startable.py"
    assert "isolated" in (REPO / path).read_text()  # still marked: the module is not softened
    assert not runner._in_lane("isolated", path)
    assert runner._in_lane("smoke", path)
    assert "smoke" not in runner.SUITE
    assert "smoke" in runner.ELSEWHERE
    workflow = (REPO / ".github" / "workflows" / "smoke.yml").read_text()
    assert "pytest -m isolated tests/smoke/test_main_is_startable.py" in " ".join(workflow.split())
    assert "playwright: chromium" in workflow


@pytest.mark.parametrize("lane", sorted(_runner().SUITE))
def test_a_suite_lane_stops_starting_tests_before_its_job_limit_cancels_it(lane):
    """core 3/6 of release 509 ran its tests one after another until its 150-minute job limit
    cancelled it: no junit, no durations, and no log. A suite lane starts tests only for its
    budget, so the last one started ends inside the job's limit with the job's other steps."""
    run_lane = _runner()
    budget = run_lane.budget_s(lane)
    assert budget is not None and budget > 0
    limit = run_lane.SUITE[lane][1] * 60
    assert budget + run_lane.TEST_TIMEOUT_S + run_lane.JOB_STEPS_S <= limit
    cmd = run_lane.command(lane, None, [])
    assert cmd[cmd.index("tests.lane_budget") - 1] == "-p"


def test_a_lane_whose_workflow_raised_its_job_limit_budgets_by_that_limit():
    """The NixOS workflow raises each core shard's limit for its guest; read from the suite's
    limit, the budget stopped core 6/21 with 25 tests not run (run 45912217581)."""
    run_lane = _runner()
    limit = run_lane.SUITE["core"][1]
    raised = run_lane.budget_s("core", limit + 45)
    assert raised == run_lane.budget_s("core") + 45 * 60
    assert raised + run_lane.TEST_TIMEOUT_S + run_lane.JOB_STEPS_S == (limit + 45) * 60


def _session_under_budget(tmp_path, deadline: float):
    import os
    import subprocess

    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_two.py").write_text(
        "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n"
    )
    env = {**os.environ, "PROVISA_LANE_DEADLINE": str(deadline), "PYTHONPATH": str(REPO)}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(tmp_path / "pytest.ini"),
            "-p",
            "tests.lane_budget",
            "-p",
            "no:cacheprovider",
            "--durations=5",
            "--junitxml",
            str(tmp_path / "junit.xml"),
            str(tmp_path / "test_two.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_past_its_budget_a_lane_fails_naming_the_tests_it_did_not_run(tmp_path):
    import time

    done = _session_under_budget(tmp_path, time.time() - 1)
    out = done.stdout + done.stderr
    assert done.returncode == 1, out
    assert "lane budget spent: 2 of 2 tests not run, from test_two.py::test_one" in out
    assert (tmp_path / "junit.xml").is_file()


def test_inside_its_budget_a_lane_runs_every_test(tmp_path):
    import time

    done = _session_under_budget(tmp_path, time.time() + 3600)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout


def test_the_warehouse_lane_stages_the_govdata_bundle_and_has_the_key():
    """REQ-294: a running Provisa never fetches a bundle, and an AskAmerica source's server is the
    pgwire-govdata bundle; unstaged, the warehouse lane's govdata tests are refused with
    BundleNotStaged. The lane's prepare step stages it from the pinned release, and the job hands
    the tests the AskAmerica key (checked present before anything runs)."""
    steps = _job_steps("warehouse")
    (prepare,) = [s for s in steps if "scripts/ci/lanes/suite-prepare.sh" in s.get("run", "")]
    assert prepare["run"].split()[-1] == "warehouse"
    script = (REPO / "scripts" / "ci" / "lanes" / "suite-prepare.sh").read_text()
    block = script.split('if [ "${1:-}" = warehouse ]; then', 1)[1].split("fi", 1)[0]
    assert (
        "uv run --no-sync python -m provisa.runtime_deps.stage_pgwire_bundles --only govdata"
        in block
    )
    job = _lanes_workflow()["jobs"]["warehouse"]
    assert job["env"]["ASKAMERICA_API_KEY"] == "${{ secrets.FREE_ASKAMERICA_KEY }}"
    assert "ASKAMERICA_API_KEY" in _credentials_step("warehouse")["run"]
    stage_at = steps.index(prepare)
    (run_lane,) = [s for s in steps if s.get("name") == "Run lane"]
    assert stage_at < steps.index(run_lane)


def test_every_suite_lane_stages_the_file_splunk_and_salesforce_bundles_before_it_runs():
    """REQ-294: a running Provisa never fetches a bundle. The suite lanes' tests attach a files
    source (the pgwire-file bundle: test_files_*, test_duckdb_attach_calcite_pgwire.py, the
    insider demo's control room), a Splunk source (the pgwire-splunk bundle:
    test_splunk_duckdb_attach.py) and a Salesforce source (the pgwire-salesforce bundle:
    test_salesforce_prose_by_default_e2e.py); unstaged, each is refused with BundleNotStaged. A
    test lands in whichever shard the planner gives it, so every suite lane's prepare stages all
    three, from the pinned release, whatever the lane's name."""
    suite = _lanes_workflow()["jobs"]["suite"]
    assert suite["with"]["prepare"].split()[0] == "scripts/ci/lanes/suite-prepare.sh"
    script = (REPO / "scripts" / "ci" / "lanes" / "suite-prepare.sh").read_text()
    unconditional = script.split("\ncase ", 1)[0]
    assert (
        "uv run --no-sync python -m provisa.runtime_deps.stage_pgwire_bundles "
        "--only file --only splunk --only salesforce" in unconditional
    )
