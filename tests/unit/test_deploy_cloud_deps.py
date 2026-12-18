# Copyright (c) 2026 Kenneth Stott
# Canary: 500ff5b2-40d2-4338-984e-bc70a8a73e6b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh installs the release's Python dependency set on every node it pushes code to.

511 reached cloud-dev as code importing packages the node's image did not have (lemminflect,
rdflib, ...), and the coordinator and the sandbox VM crash-looped. scripts/deploy_deps.py exports
the set as the Dockerfile installs it and fingerprints it; push_deps rebuilds a node's image only
when the image's recorded fingerprint differs, saves it over the tarball first-launch reloads on
every boot, recreates the stack on it, and refuses the deploy before the restart when the image
does not satisfy the set or the app does not import."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_HELPER = _REPO / "scripts" / "deploy_deps.py"

_spec = importlib.util.spec_from_file_location("deploy_deps", _HELPER)
assert _spec is not None and _spec.loader is not None
deploy_deps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_deps)

_FP = "a" * 64
_LOCKED = """\
-e ./provisa-notebook
lemminflect==0.2.3
nvidia-cublas-cu12==12.4.5.8 ; sys_platform == 'linux'
pixeltable-pgserver==0.5.1 ; platform_machine != 'aarch64' or sys_platform != 'linux'
torch==2.15.0 ; sys_platform != 'linux'
torch==2.15.0+cpu ; sys_platform == 'linux'
triton==3.1.0 ; sys_platform == 'linux'
"""


def _source() -> str:
    """deploy-cloud.sh with the node library it sources (its shared functions live there)."""
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    text = _source()
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _assignment(name: str) -> str:
    match = re.search(rf"^{name}=.*$", _source(), re.MULTILINE)
    assert match is not None, name
    return match.group(0)


# --- the set and its fingerprint ---------------------------------------------------------------


def test_extras_are_the_dockerfiles_default():
    dockerfile = (_REPO / "Dockerfile").read_text()
    declared = re.search(r"^ARG PROVISA_EXTRAS=(\S+)$", dockerfile, re.MULTILINE)
    assert declared is not None
    assert deploy_deps.dockerfile_extras(dockerfile) == declared.group(1).split(",")


def test_a_dockerfile_without_the_extras_arg_is_refused():
    with pytest.raises(ValueError, match="PROVISA_EXTRAS"):
        deploy_deps.dockerfile_extras("FROM python:3.12\n")


def test_the_fingerprint_follows_pyproject_lock_extras_the_extension_pin_and_the_layer():
    pin = 'EXT_PACKAGE_RELEASE = "0.4.0"'
    ex = ["firebase", "vector"]
    layer = "FROM base\n"
    base = deploy_deps.fingerprint(b"pyproject", b"lock", ex, pin, layer)
    assert re.fullmatch(r"[0-9a-f]{64}", base)
    assert base == deploy_deps.fingerprint(b"pyproject", b"lock", ex, pin, layer)
    assert base != deploy_deps.fingerprint(b"pyproject2", b"lock", ex, pin, layer)
    assert base != deploy_deps.fingerprint(b"pyproject", b"lock2", ex, pin, layer)
    assert base != deploy_deps.fingerprint(b"pyproject", b"lock", ["firebase"], pin, layer)
    # An image staged for another provisa-duckdb-ext release is not this set (2026-11-30).
    moved = 'EXT_PACKAGE_RELEASE = "0.5.0"'
    assert base != deploy_deps.fingerprint(b"pyproject", b"lock", ex, moved, layer)
    # A changed layer is a different install: an image recording the set as an earlier layer
    # installed it, with uv's executable missing, is installed again (2026-11-30).
    assert base != deploy_deps.fingerprint(b"pyproject", b"lock", ex, pin, "FROM base\nRUN x\n")
    # Parts are hashed separately: moving bytes across the boundary is a different set.
    assert deploy_deps.fingerprint(b"ab", b"c", [], "", "") != deploy_deps.fingerprint(
        b"a", b"bc", [], "", ""
    )


def test_the_extension_pin_is_the_release_and_parts_the_code_stages():
    from provisa.federation import duckdb_extensions

    pin = deploy_deps.extension_pin((_REPO / deploy_deps.EXTENSIONS_MODULE).read_text())
    assert pin == (
        f'EXT_PACKAGE_RELEASE = "{duckdb_extensions.EXT_PACKAGE_RELEASE}"\n'
        f"EXT_PACKAGE_PARTS = {duckdb_extensions.EXT_PACKAGE_PARTS}"
    )
    with pytest.raises(ValueError, match="EXT_PACKAGE_RELEASE"):
        deploy_deps.extension_pin("nothing pinned here")


def test_the_export_splits_as_the_dockerfile_does():
    torch, requirements = deploy_deps.split_locked(_LOCKED)
    assert torch == "torch==2.15.0+cpu"
    assert requirements == [
        "lemminflect==0.2.3",
        "pixeltable-pgserver==0.5.1 ; platform_machine != 'aarch64' or sys_platform != 'linux'",
    ]


def test_an_export_without_the_linux_cpu_torch_is_refused():
    with pytest.raises(ValueError, match="torch"):
        deploy_deps.split_locked("lemminflect==0.2.3\ntorch==2.15.0\n")


def test_stage_writes_the_layer_inputs(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=_LOCKED, stderr="")

    monkeypatch.setattr(deploy_deps.subprocess, "run", fake_run)
    out = tmp_path / "deps"
    fp = deploy_deps._stage(_REPO, out)

    extras = deploy_deps.dockerfile_extras((_REPO / "Dockerfile").read_text())
    assert fp == deploy_deps.fingerprint(
        (_REPO / "pyproject.toml").read_bytes(),
        (_REPO / "uv.lock").read_bytes(),
        extras,
        deploy_deps.extension_pin((_REPO / deploy_deps.EXTENSIONS_MODULE).read_text()),
        deploy_deps.layer_dockerfile(),
    )
    assert calls[0][:2] == ["uv", "export"] and "--frozen" in calls[0]
    assert [calls[0][i + 1] for i, a in enumerate(calls[0]) if a == "--extra"] == extras
    assert (out / "fingerprint").read_text() == fp + "\n"
    assert (out / "torch.txt").read_text() == "torch==2.15.0+cpu\n"
    assert "lemminflect==0.2.3" in (out / "requirements.txt").read_text().splitlines()
    assert (out / "Dockerfile").read_text() == deploy_deps.layer_dockerfile()
    assert (out / "deploy_deps.py").read_text() == _HELPER.read_text()
    for rel in deploy_deps.EXT_BUILD_SOURCES:
        assert (out / "ext-src" / rel).exists(), rel
    assert (out / "ext-src" / "packaging" / "duckdb-ext" / "collect.py").read_text() == (
        _REPO / "packaging" / "duckdb-ext" / "collect.py"
    ).read_text()


def test_the_layer_installs_the_set_and_records_its_fingerprint():
    layer = deploy_deps.layer_dockerfile()
    assert layer.startswith("ARG BASE\nFROM ${BASE}\n")
    assert "--index-url https://download.pytorch.org/whl/cpu" in layer
    assert "pip install --no-cache-dir --no-deps -r /tmp/provisa-deps/requirements.txt" in layer
    assert f"cp /tmp/provisa-deps/fingerprint {deploy_deps.RECORD_PATH}" in layer


def test_the_layer_reinstalls_every_locked_package_whose_files_are_gone_then_runs_uv():
    """2026-11-30: images built before 99d73b7c39 hold the uv package with /usr/local/bin/uv
    deleted. pip counts uv as installed at its locked version and skips it, so the layer kept the
    image's broken copy and every demo with a code source failed with RuntimeUnavailable. The layer
    force-reinstalls each locked package whose recorded files are missing, checks the set, and runs
    the executable the code finds, before it records the fingerprint."""
    layer = deploy_deps.layer_dockerfile()
    install = layer.index(
        "pip install --no-cache-dir --no-deps -r /tmp/provisa-deps/requirements.txt"
    )
    found = layer.index(
        'reinstall="$(python /tmp/provisa-deps/deploy_deps.py incomplete '
        '/tmp/provisa-deps/requirements.txt)"'
    )
    force = layer.index(
        'if [ -n "$reinstall" ]; then pip install --no-cache-dir --no-deps --force-reinstall '
        "$reinstall; fi"
    )
    check = layer.index(
        "python /tmp/provisa-deps/deploy_deps.py check /tmp/provisa-deps/requirements.txt"
    )
    uv = layer.index(
        "\"$(python -c 'from uv import find_uv_bin; print(find_uv_bin())')\" --version"
    )
    record = layer.index(f"cp /tmp/provisa-deps/fingerprint {deploy_deps.RECORD_PATH}")
    assert install < found < force < check < uv < record


def _fake_dist(site: Path, name: str, version: str, files: dict[str, bool]) -> None:
    """A distribution in ``site`` whose RECORD names ``files``; those mapped True exist."""
    info = site / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    (info / "RECORD").write_text("".join(f"{rel},,\n" for rel in files))
    for rel, present in files.items():
        if present:
            target = (site / rel).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("")


def test_incomplete_names_a_locked_package_whose_recorded_executable_is_gone(tmp_path):
    """The cloud image's uv: package files present, the scripts-directory executable deleted."""
    from importlib.metadata import distributions

    site = tmp_path / "lib" / "python3.12" / "site-packages"
    _fake_dist(
        site,
        "uv",
        "0.13.9",
        {"uv/__init__.py": True, "uv/_find_uv.py": True, "../../../bin/uv": False},
    )
    _fake_dist(site, "rdflib", "7.1.0", {"rdflib/__init__.py": True})
    # A bytecode cache the interpreter rewrites is not a missing file.
    _fake_dist(site, "lemminflect", "0.2.3", {"lemminflect/__pycache__/x.cpython-312.pyc": False})
    dists = {deploy_deps._canonical(d.metadata["Name"]): d for d in distributions(path=[str(site)])}
    found = deploy_deps.incomplete(
        ["uv==0.13.9", "rdflib==7.1.0", "lemminflect==0.2.3", "nope==1.0 ; sys_platform == 'x'"],
        dists,
        lambda marker: marker != "sys_platform == 'x'",
    )
    assert found == {"uv==0.13.9": ["../../../bin/uv"]}


def test_the_image_takes_site_packages_and_bin_from_the_installer():
    """The two directories ``missing_files`` holds a package to are the Dockerfile's copies."""
    copied = re.findall(
        r"^COPY --from=installer (/usr/local/\S+) ",
        (_REPO / "Dockerfile").read_text(),
        re.MULTILINE,
    )
    assert copied == ["/usr/local/lib/python3.12/site-packages", "/usr/local/bin"]


@pytest.mark.parametrize(
    ("absent", "counted"),
    [
        ("../../../include/site/python3.12/greenlet/greenlet.h", False),
        ("../../../data/hexfile.bin", False),
        ("../../../share/man/man1/isympy.1", False),
        ("../../../bin/tool", True),
        ("pkg/core.py", True),
        ("pkg/_native.cpython-312-x86_64-linux-gnu.so", True),
        ("pkg.libs/libdep.so.1", True),
        ("pkg/include/pkg.h", True),
    ],
)
def test_a_package_is_held_to_its_files_under_site_packages_and_bin(tmp_path, absent, counted):
    """The 517 deploy refused a working image over greenlet.h, hexdump's data/hexfile.bin and
    sympy's man page: the runtime image takes only site-packages and bin from the installer stage,
    so a file recorded elsewhere is in no image. A missing module, library or executable still
    makes the package incomplete."""
    from importlib.metadata import distributions

    site = tmp_path / "lib" / "python3.12" / "site-packages"
    _fake_dist(site, "pkg", "1.0", {"pkg/__init__.py": True, absent: False})
    dists = {deploy_deps._canonical(d.metadata["Name"]): d for d in distributions(path=[str(site)])}
    found = deploy_deps.incomplete(["pkg==1.0"], dists, lambda _m: True)
    assert found == ({"pkg==1.0": [absent]} if counted else {})


def test_incomplete_leaves_a_package_at_another_version_to_unmet(tmp_path):
    from importlib.metadata import distributions

    site = tmp_path / "lib" / "python3.12" / "site-packages"
    _fake_dist(site, "uv", "0.12.0", {"../../../bin/uv": False})
    dists = {deploy_deps._canonical(d.metadata["Name"]): d for d in distributions(path=[str(site)])}
    assert deploy_deps.incomplete(["uv==0.13.9"], dists, lambda _m: True) == {}


def test_the_uv_wheel_records_the_executable_where_find_uv_bin_looks():
    """Restoring the files the uv wheel's RECORD names restores what the code runs: the RECORD's
    executable resolves to the path find_uv_bin returns."""
    from importlib.metadata import distribution

    from uv import find_uv_bin

    dist = distribution("uv")
    recorded = [Path(dist.locate_file(f)).resolve() for f in dist.files or [] if f.name == "uv"]
    assert Path(find_uv_bin()).resolve() in recorded
    assert deploy_deps.incomplete([f"uv=={dist.version}"], {"uv": dist}, lambda _m: True) == {}


def test_the_incomplete_command_and_check_name_a_package_with_missing_files(tmp_path):
    """Run against this interpreter: a requirement naming a distribution installed here passes; one
    whose RECORD lists a file that is gone is printed by ``incomplete`` and fails ``check``."""
    import pytest as installed_pytest

    site = tmp_path / "lib" / "python3.12" / "site-packages"
    _fake_dist(site, "provisa-broken-dist", "1.0", {"../../../bin/provisa-broken-dist": False})
    reqs = tmp_path / "reqs.txt"
    reqs.write_text(f"pytest=={installed_pytest.__version__}\nprovisa-broken-dist==1.0\n")
    env = {"PYTHONPATH": str(site), "PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [sys.executable, str(_HELPER), "incomplete", str(reqs)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["provisa-broken-dist==1.0"]
    checked = subprocess.run(
        [sys.executable, str(_HELPER), "check", str(reqs)], capture_output=True, text=True, env=env
    )
    assert checked.returncode == 1
    assert (
        "incomplete: provisa-broken-dist==1.0 (missing: ../../../bin/provisa-broken-dist)"
        in checked.stderr
    )


def test_the_layer_stages_the_duckdb_extensions_with_the_pushed_code():
    """The image's extension directory is staged for the release the pushed code pins, by that
    code, and checked by loading each one; then the fingerprint is recorded."""
    layer = deploy_deps.layer_dockerfile()
    assert "COPY provisa /app/provisa\n" in layer
    stage = layer.index("python -m provisa.federation.stage_duckdb_extensions")
    check = layer.index("python -m provisa.federation.duckdb_extensions ")
    assert layer.index("pip install --no-cache-dir --no-deps") < stage < check
    assert check < layer.index(f"cp /tmp/provisa-deps/fingerprint {deploy_deps.RECORD_PATH}")


def _collect():
    """packaging/duckdb-ext/collect.py, the platform labels the wheels are built for."""
    spec = importlib.util.spec_from_file_location(
        "duckdb_ext_collect", _REPO / "packaging" / "duckdb-ext" / "collect.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_layer_stages_from_wheels_it_built_not_from_the_index():
    """The cause of the 2026-11-30 failure: the layer's stage fetched provisa-duckdb-ext
    0.4.0.1 from the release's Pages index, which holds a release only once it is published, and
    pip found no version for it. The layer builds the image platform's wheels from the pushed
    checkout first and gives the stage that directory as find-links."""
    layer = deploy_deps.layer_dockerfile()
    assert f"COPY ext-src {deploy_deps.EXT_SRC}\n" in layer
    label = layer.index(f"deploy_deps.py ext-label {deploy_deps.EXT_SRC}")
    mirror = layer.index("python scripts/ci/mirror_duckdb_extensions.py")
    build = layer.index("bash scripts/ci/build_duckdb_ext_wheels.sh")
    stage = layer.index(
        f"PIP_FIND_LINKS={deploy_deps.EXT_WHEELS} python -m provisa.federation.stage_duckdb_extensions"
    )
    assert layer.index("pip install --no-cache-dir --no-deps") < label < mirror < build < stage
    assert f'{deploy_deps.EXT_WHEELS} "$label"' in layer[build:stage]
    # The build tools stay out of the image's site-packages; the layer removes them with its inputs.
    assert "pip install --no-cache-dir --target /tmp/provisa-deps/tools build wheel" in layer
    assert layer.rstrip().endswith("rm -rf /tmp/provisa-deps")


def test_the_layer_build_sources_exist_and_the_build_script_takes_them_from_its_directory():
    for rel in deploy_deps.EXT_BUILD_SOURCES:
        assert (_REPO / rel).exists(), rel
    build = (_REPO / "scripts" / "ci" / "build_duckdb_ext_wheels.sh").read_text()
    assert "collect=packaging/duckdb-ext/collect.py" in build


def test_the_label_is_the_collect_platform_of_the_images_duckdb():
    collect = _collect()
    assert deploy_deps.ext_label("linux_amd64", collect.PLATFORMS) == "linux-x64"
    assert deploy_deps.ext_label("linux_arm64", collect.PLATFORMS) == "linux-arm64"
    with pytest.raises(ValueError, match="linux_riscv64"):
        deploy_deps.ext_label("linux_riscv64", collect.PLATFORMS)


def test_ext_label_reads_this_interpreters_duckdb(tmp_path):
    import duckdb

    collect = _collect()
    con = duckdb.connect()
    (platform,) = con.execute("PRAGMA platform").fetchall()[0]
    con.close()
    deploy_deps._copy_ext_build_sources(_REPO, tmp_path / "ext-src")
    result = subprocess.run(
        [sys.executable, str(_HELPER), "ext-label", str(tmp_path / "ext-src")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == deploy_deps.ext_label(platform, collect.PLATFORMS)


# --- the per-node plan -------------------------------------------------------------------------


def test_a_node_whose_image_records_the_same_set_is_current():
    assert deploy_deps.plan(_FP, _FP) == "current"


@pytest.mark.parametrize("have", ["", "b" * 64])
def test_a_node_with_no_record_or_another_set_installs(have):
    assert deploy_deps.plan(_FP, have) == "install"


def test_a_malformed_wanted_fingerprint_is_refused():
    with pytest.raises(ValueError, match="fingerprint"):
        deploy_deps.plan("", "")


# --- the check inside the image ----------------------------------------------------------------


def test_unmet_names_missing_and_wrong_versions_and_skips_markers_that_do_not_apply():
    installed = {"lemminflect": "0.2.3", "python-docx": "1.1.0", "rdflib": "7.0.0"}
    missing = deploy_deps.unmet(
        [
            "lemminflect==0.2.3",
            "python_docx==1.1.0",  # canonical name match
            "rdflib==7.1.0",
            "statsmodels==0.14.6",
            "pixeltable-pgserver==0.5.1 ; sys_platform != 'linux'",
        ],
        installed,
        lambda marker: marker != "sys_platform != 'linux'",
    )
    assert missing == [
        "rdflib==7.1.0 (installed: 7.0.0)",
        "statsmodels==0.14.6 (installed: none)",
    ]


def test_an_unpinned_line_is_refused():
    with pytest.raises(ValueError, match="pinned"):
        deploy_deps.unmet(["lemminflect>=0.2"], {}, lambda _marker: True)


def test_check_against_this_interpreter(tmp_path):
    import pytest as installed_pytest

    good = tmp_path / "good.txt"
    good.write_text(f"pytest=={installed_pytest.__version__}\nnope==1.0 ; python_version < '3'\n")
    bad = tmp_path / "bad.txt"
    bad.write_text("provisa-no-such-distribution==1.0\n")
    run = [sys.executable, str(_HELPER), "check"]
    assert subprocess.run([*run, str(good)], capture_output=True, text=True).returncode == 0
    failed = subprocess.run([*run, str(bad)], capture_output=True, text=True)
    assert failed.returncode == 1
    assert "unmet: provisa-no-such-distribution==1.0 (installed: none)" in failed.stderr


# --- the shell wiring --------------------------------------------------------------------------


def test_the_script_and_the_helper_name_the_same_record():
    assert _assignment("DEPS_RECORD") == f"DEPS_RECORD={deploy_deps.RECORD_PATH}"


def test_the_saved_tarball_is_the_one_first_launch_reloads():
    # first-launch.sh load_images: staged="${PROVISA_HOME}/images"; the release names the app's
    # tarball provisa-local.tar.gz (release-prebuilt.yml).
    assert (
        'local staged="${PROVISA_HOME}/images"'
        in (_REPO / "packaging" / "linux" / "first-launch.sh").read_text()
    )
    assert (
        "images/provisa-local.tar.gz"
        in (_REPO / ".github" / "workflows" / "release-prebuilt.yml").read_text()
    )
    assert (
        _assignment("IMAGE_TARBALL") == "IMAGE_TARBALL=/root/.provisa/images/provisa-local.tar.gz"
    )


def _arms() -> dict[str, str]:
    text = _source()
    case = text[text.index('case "$TARGET" in\n  ui)') :]
    return dict(re.findall(r"^  ([a-z-]+)\)\n(?:    #.*\n)*    (.*) ;;$", case, re.MULTILINE))


def test_every_arm_that_pushes_code_installs_the_set_before_its_restart():
    arms = _arms()
    pushing = {name for name, steps in arms.items() if "push_api;" in steps}
    assert pushing == {"api", "all", "patch"}
    for name in pushing:
        steps = [s.strip() for s in re.split(r"[;{}|]+", arms[name])]
        assert steps.index("build_deps") > steps.index("build_api"), name
        assert steps.index("push_api") < steps.index("push_deps") < steps.index("restart"), name
    for name in set(arms) - pushing:
        assert "push_deps" not in arms[name], name


def _deploy_sandbox_vm(tmp_path: Path, target: str, staged: tuple[str, ...]) -> list[str]:
    """deploy_sandbox_vm run as TARGET with STAGE holding STAGED, every other step recorded by
    name; the pushes change what the tier runs, so it restarts."""
    stage = tmp_path / "stage"
    stage.mkdir()
    for name in staged:
        (stage / name).write_text("tgz")
    log = tmp_path / "calls"
    log.touch()
    names = re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", _source(), re.MULTILINE)
    script = "\n".join(
        [
            "set -euo pipefail",
            f"STAGE={stage} TARGET={target}",
            "NODE=coordinator SANDBOX_NODE=sandbox-vm OVERLAY_DIR=/o OVERLAY_NEXT=/o.next HF_CACHE_DIR=/h",
            "RUNTIME_DEPS_DIR=/r ENV_FILE=/e",
            _assignment("RECREATE"),
            _assignment("RECREATE_CHECKS"),
            *(f'{name}() {{ echo "{name}" >> "$LOG"; }}' for name in names),
            "sandbox_on_own_vm() { return 0; }",
            'sandbox_tier_digest() { wc -l < "$LOG"; echo "sandbox_tier_digest" >> "$LOG"; }',
            'ssh_node() { case "$1" in *State.Status*) echo running ;; *Config.Image*) echo img ;;'
            " *) : ;; esac; }",
            _function("deploy_sandbox_vm"),
            "deploy_sandbox_vm",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    assert done.returncode == 0, done.stderr
    return log.read_text().splitlines()


def test_the_sandbox_vm_runs_the_package_on_its_commits_demo_image_before_its_restart(tmp_path):
    """REQ-2006: the sandbox VM's tiers run the deployed commit's demo image, that commit's own
    build and dependency set (push_demo_image verifies the set on it); no layer is added."""
    calls = _deploy_sandbox_vm(tmp_path, "patch", ("api.tgz",))
    assert calls.index("push_api") < calls.index("push_demo_image") < calls.index("restart"), calls
    assert "push_deps" not in calls, calls
    # REQ-2006: a deploy of code never resets the sandbox tier.
    assert "reset_sandbox_state" not in calls, calls


def test_the_sandbox_vm_takes_the_demo_image_with_the_package_before_a_reset(tmp_path):
    calls = _deploy_sandbox_vm(tmp_path, "sandbox-reset", ("api.tgz",))
    assert (
        calls.index("push_api")
        < calls.index("push_demo_image")
        < calls.index("reset_sandbox_state")
        < calls.index("restart")
    ), calls
    assert "push_deps" not in calls, calls


def test_the_sandbox_vm_takes_no_demo_image_without_the_package(tmp_path):
    calls = _deploy_sandbox_vm(tmp_path, "cfg", ("cfg.tgz",))
    assert "push_api" not in calls and "push_demo_image" not in calls, calls
    assert "push_deps" not in calls, calls
    assert calls.index("push_cfg") < calls.index("restart"), calls


_NEXT_MOUNT = "-v /root/.provisa/overlay.next/provisa:/app/provisa"


def _run_push_deps(
    tmp_path: Path,
    *,
    have: str,
    check_rc: int = 0,
    import_rc: int = 0,
    ext_rc: int = 0,
    build_rc: int = 0,
    uv_rc: int = 0,
) -> tuple[subprocess.CompletedProcess, str]:
    stage = tmp_path / "stage"
    (stage / "deps").mkdir(parents=True)
    (stage / "deps.tgz").write_text("tgz")
    log = tmp_path / "ssh.log"
    script = "\n".join(
        [
            "set -euo pipefail",
            f"REPO={_REPO}",
            f"STAGE={stage}",
            "NODE=test-node",
            "API_CONTAINER=compose-provisa-1",
            f"DEPS_WANT={_FP}",
            f"LOG={log}",
            f"HAVE='{have}'",
            f"CHECK_RC={check_rc}",
            f"IMPORT_RC={import_rc}",
            f"EXT_RC={ext_rc}",
            f"BUILD_RC={build_rc}",
            f"UV_RC={uv_rc}",
            _assignment("DEPS_RECORD"),
            _assignment("DEPS_DIR"),
            _assignment("DEPS_BUILD_LOG"),
            _assignment("IMAGE_TARBALL"),
            _assignment("OVERLAY_DIR"),
            _assignment("OVERLAY_NEXT"),
            'RECREATE="" RECREATE_CHECKS=""',
            'scp_node() { echo "scp $1 $2" >> "$LOG"; }',
            "ssh_node() {",
            '  echo "$1" >> "$LOG"',
            '  case "$1" in',
            '    *"find_uv_bin"*) return "$UV_RC" ;;',
            f'    *"sudo find "*) echo "{_NEXT_MOUNT}" ;;',
            '    *"docker inspect"*) echo "provisa/provisa:local" ;;',
            '    *"--entrypoint cat"*) [ -n "$HAVE" ] || return 1; echo "$HAVE" ;;',
            '    *"docker build"*) return "$BUILD_RC" ;;',
            '    *"tail -n 80"*) echo "ERROR: No matching distribution found" ;;',
            '    *"deploy_deps.py check"*) return "$CHECK_RC" ;;',
            '    *"import provisa.api.app"*) return "$IMPORT_RC" ;;',
            '    *"-m provisa.federation.duckdb_extensions"*) return "$EXT_RC" ;;',
            "    *) return 0 ;;",
            "  esac",
            "}",
            _function("request_recreate"),
            _function("next_tree_mounts"),
            _function("verify_deps"),
            _function("stage_deps_on_node"),
            _function("push_deps"),
            "push_deps",
            'echo "RECREATE=$RECREATE"',
        ]
    )
    path = f"{Path(sys.executable).parent}:/usr/bin:/bin"
    result = subprocess.run(
        ["bash", "-c", script], env={"PATH": path}, capture_output=True, text=True
    )
    return result, log.read_text() if log.exists() else ""


def test_a_node_without_the_set_gets_it_built_saved_and_recreated(tmp_path):
    result, log = _run_push_deps(tmp_path, have="")
    assert result.returncode == 0, result.stderr
    assert "scp " + str(tmp_path / "stage" / "deps.tgz") + " /tmp/provisa-deps.tgz" in log
    assert (
        "docker build --progress=plain --build-arg BASE=provisa/provisa:local "
        "-t provisa/provisa:local /tmp/provisa-deps > /tmp/provisa-deps-build.log 2>&1" in log
    )
    assert (
        "docker save provisa/provisa:local | gzip > /root/.provisa/images/provisa-local.tar.gz.new"
        in log
    )
    assert "cp -r /root/.provisa/overlay.next/provisa /tmp/provisa-deps/provisa" in log
    assert log.index("cp -r /root/.provisa/overlay.next/provisa") < log.index("docker build")
    assert log.index("docker build") < log.index("deploy_deps.py check")
    assert "-m provisa.federation.duckdb_extensions" in log
    assert "import provisa.api.app" in log
    assert "find_uv_bin" in log
    # Each check that reads the code reads the pushed tree, not the live one the containers mount.
    checks = [line for line in log.splitlines() if "--volumes-from" in line]
    assert len(checks) == 3, checks
    for line in checks:
        assert f"--volumes-from compose-provisa-1 {_NEXT_MOUNT} " in line, line
    assert "RECREATE=test-node" in result.stdout


def test_a_failed_layer_build_prints_its_output_and_stops_the_deploy(tmp_path):
    """2026-11-30: a --quiet build failed naming only its RUN line. The deploy prints the tail of
    the build's log, which names the command that exited, and stops before saving or verifying."""
    result, log = _run_push_deps(tmp_path, have="", build_rc=1)
    assert result.returncode == 1
    assert "sudo tail -n 80 /tmp/provisa-deps-build.log" in log
    assert "ERROR: No matching distribution found" in result.stderr
    assert "the layer build failed" in result.stderr
    assert "docker save" not in log and "deploy_deps.py check" not in log
    assert "RECREATE" not in result.stdout


def test_a_node_whose_image_holds_the_set_is_only_verified(tmp_path):
    result, log = _run_push_deps(tmp_path, have=_FP)
    assert result.returncode == 0, result.stderr
    assert "docker build" not in log and "docker save" not in log
    assert "deploy_deps.py check /deps/requirements.txt" in log
    assert "import provisa.api.app" in log
    assert "RECREATE=\n" in result.stdout


def test_an_image_missing_a_locked_package_fails_the_deploy(tmp_path):
    result, log = _run_push_deps(tmp_path, have=_FP, check_rc=1)
    assert result.returncode == 1
    assert "does not hold the release's set" in result.stderr
    assert "RECREATE" not in result.stdout


def test_an_app_that_does_not_import_fails_the_deploy(tmp_path):
    result, log = _run_push_deps(tmp_path, have=_FP, import_rc=1)
    assert result.returncode == 1
    assert "provisa.api.app does not import" in result.stderr


def test_an_image_whose_uv_does_not_answer_fails_the_deploy_by_name(tmp_path):
    """2026-11-30: the sandbox VM's image held the uv package without its executable, and every
    demo with a code source failed with RuntimeUnavailable after the deploy reported success."""
    result, log = _run_push_deps(tmp_path, have=_FP, uv_rc=1)
    assert result.returncode == 1
    assert "uv --version does not answer on provisa/provisa:local" in result.stderr
    assert "RECREATE" not in result.stdout


def test_verify_deps_runs_the_uv_the_code_finds():
    body = _function("verify_deps")
    assert "uv.find_uv_bin(), '--version'" in body


def test_an_image_without_the_extensions_the_code_loads_fails_the_deploy(tmp_path):
    result, _log = _run_push_deps(tmp_path, have=_FP, ext_rc=1)
    assert result.returncode == 1
    assert "does not hold the DuckDB extensions the code loads" in result.stderr


@pytest.mark.parametrize(
    ("recreate", "expected"),
    [("test-node", "systemctl restart provisa"), ("", "docker restart compose-provisa-1")],
)
def test_restart_recreates_a_node_whose_image_was_rebuilt(recreate, expected):
    script = "\n".join(
        [
            "set -euo pipefail",
            "NODE=test-node",
            f'RECREATE="{recreate}" RECREATE_CHECKS="" COLLECTOR_RESTART="" TREE_STAGED=""',
            'node_containers() { echo "compose-provisa-1"; }',
            'ssh_node() { echo "ssh: $1"; }',
            _function("restart"),
            _function("drop_previous_tree"),
            "restart",
            'echo "after=$RECREATE"',
        ]
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert f"ssh: sudo {expected}" in result.stdout
    assert "after=\n" in result.stdout


def _layer_into(app: Path, pushed: Path) -> None:
    """Runs the layer's steps that write /app/provisa against ``app``: each RUN before the package's
    COPY, then the COPY, which (like docker's) merges ``pushed`` into what is there."""
    layer = deploy_deps.layer_dockerfile()
    lines = layer.splitlines()
    copy = lines.index("COPY provisa /app/provisa")
    for line in lines[:copy]:
        if line.startswith("RUN "):
            cmd = line.removeprefix("RUN ").replace("/app/", f"{app}/")
            subprocess.run(["sh", "-c", cmd], check=True)
    shutil.copytree(pushed, app / "provisa", dirs_exist_ok=True)


def test_a_module_the_release_deleted_does_not_reach_the_layer(tmp_path):
    """2026-12-18: the 518 deploy's layer copied the pushed package over the image's /app/provisa,
    the previous release's code, so 518's deleted provisa/codesource/source_descriptor.py stayed and
    the build stopped on "source type 'spark' is declared twice". The layer clears the image's package
    first; _graph_render, built into the image and never shipped, stays."""
    app = tmp_path / "app"
    (app / "provisa" / "codesource").mkdir(parents=True)
    (app / "provisa" / "codesource" / "source_descriptor.py").write_text("old")
    (app / "provisa" / "stale.py").write_text("old")
    (app / "provisa" / "_graph_render" / "dist").mkdir(parents=True)
    (app / "provisa" / "_graph_render" / "dist" / "index.js").write_text("built")
    pushed = tmp_path / "pushed"
    (pushed / "codesource").mkdir(parents=True)
    (pushed / "codesource" / "__init__.py").write_text("new")
    (pushed / "app.py").write_text("new")

    _layer_into(app, pushed)

    assert not (app / "provisa" / "codesource" / "source_descriptor.py").exists()
    assert not (app / "provisa" / "stale.py").exists()
    assert (app / "provisa" / "codesource" / "__init__.py").read_text() == "new"
    assert (app / "provisa" / "app.py").read_text() == "new"
    assert (app / "provisa" / "_graph_render" / "dist" / "index.js").read_text() == "built"


def test_the_layer_refuses_an_image_without_a_package_to_clear(tmp_path):
    """No fallback: an image with no /app/provisa is not the node image the layer is built on."""
    pushed = tmp_path / "pushed"
    pushed.mkdir()
    (pushed / "app.py").write_text("new")
    with pytest.raises(subprocess.CalledProcessError):
        _layer_into(tmp_path / "app", pushed)


def _push_package_to_deps(tmp_path: Path) -> Path:
    """Runs push_deps' copy of the pushed package into DEPS_DIR for real, over a DEPS_DIR/provisa an
    earlier run left."""
    deps = tmp_path / "deps"
    (deps / "provisa" / "codesource").mkdir(parents=True)
    (deps / "provisa" / "codesource" / "source_descriptor.py").write_text("old")
    nxt = tmp_path / "overlay.next"
    (nxt / "provisa").mkdir(parents=True)
    (nxt / "provisa" / "app.py").write_text("new")
    line = next(
        line.strip()
        for line in _function("push_deps").splitlines()
        if "$OVERLAY_NEXT/provisa" in line and "$DEPS_DIR/provisa" in line
    )
    script = "\n".join(
        [
            "set -euo pipefail",
            f"DEPS_DIR={deps}",
            f"OVERLAY_NEXT={nxt}",
            'sudo() { "$@"; }',
            'ssh_node() { eval "$1"; }',
            line,
        ]
    )
    subprocess.run(["bash", "-c", script], check=True)
    return deps


def test_push_deps_replaces_the_package_an_earlier_run_left(tmp_path):
    """cp -r into an existing DEPS_DIR/provisa nests the pushed package in it and keeps every module
    the release deleted; push_deps replaces the directory whole."""
    deps = _push_package_to_deps(tmp_path)
    assert sorted(p.name for p in (deps / "provisa").iterdir()) == ["app.py"]


# --- the vendored buenavista in the image's site-packages ----------------------------------------


def _site_with_stale_buenavista(tmp_path: Path) -> tuple[Path, Path]:
    site = tmp_path / "site-packages"
    (site / "buenavista").mkdir(parents=True)
    (site / "buenavista" / "postgres.py").write_text(
        "from provisa.pgwire.catalog_pg17 import TYPES"
    )
    (site / "buenavista" / "stale.py").write_text("old")
    pushed = tmp_path / "pushed" / "buenavista"
    pushed.mkdir(parents=True)
    (pushed / "postgres.py").write_text("new")
    return site, pushed


def test_the_layer_replaces_the_images_buenavista_whole_with_the_pushed_one(tmp_path):
    """2026-12-18, cloud-dev on 518: the codehost pgwire sidecar imported the image's site-packages
    buenavista, the previous release's, whose postgres.py imported provisa.pgwire.catalog_pg17,
    which 518 deleted; the pushed /app/buenavista was never seen by it. The layer replaces the
    site-packages copy whole, so a module the release deleted is gone there too."""
    site, pushed = _site_with_stale_buenavista(tmp_path)
    deploy_deps.replace_package(pushed, site)
    assert sorted(p.name for p in (site / "buenavista").iterdir()) == ["postgres.py"]
    assert (site / "buenavista" / "postgres.py").read_text() == "new"


def test_replacing_a_package_the_image_does_not_hold_is_refused(tmp_path):
    """No fallback: an image without buenavista in site-packages is not the node image."""
    pushed = tmp_path / "pushed" / "buenavista"
    pushed.mkdir(parents=True)
    with pytest.raises(SystemExit, match="buenavista"):
        deploy_deps.replace_package(pushed, tmp_path / "site-packages")


def test_the_layer_replaces_buenavista_after_installing_the_set_from_the_pushed_copy():
    layer = deploy_deps.layer_dockerfile()
    copy = f"COPY buenavista {deploy_deps.PUSHED_BUENAVISTA}\n"
    replace = f"deploy_deps.py replace-package {deploy_deps.PUSHED_BUENAVISTA}"
    assert copy in layer
    assert replace in layer
    # After the set's install: a reinstall of the provisa wheel would otherwise put an old copy back.
    assert layer.index(replace) > layer.index("-r /tmp/provisa-deps/requirements.txt")
    assert layer.index(replace) < layer.index("rm -rf /tmp/provisa-deps")


def test_replace_package_command_uses_this_interpreters_site_packages(tmp_path, monkeypatch):
    site, pushed = _site_with_stale_buenavista(tmp_path)
    monkeypatch.setattr(deploy_deps.sysconfig, "get_paths", lambda: {"purelib": str(site)})
    assert deploy_deps.main(["replace-package", str(pushed)]) == 0
    assert (site / "buenavista" / "postgres.py").read_text() == "new"


def test_push_deps_gives_the_layer_the_pushed_buenavista_replacing_an_earlier_runs(tmp_path):
    deps = tmp_path / "deps"
    (deps / "buenavista").mkdir(parents=True)
    (deps / "buenavista" / "stale.py").write_text("old")
    nxt = tmp_path / "overlay.next"
    (nxt / "buenavista").mkdir(parents=True)
    (nxt / "buenavista" / "postgres.py").write_text("new")
    line = next(
        line.strip()
        for line in _function("push_deps").splitlines()
        if "$OVERLAY_NEXT/buenavista" in line and "$DEPS_DIR/buenavista" in line
    )
    script = "\n".join(
        [
            "set -euo pipefail",
            f"DEPS_DIR={deps}",
            f"OVERLAY_NEXT={nxt}",
            'sudo() { "$@"; }',
            'ssh_node() { eval "$1"; }',
            line,
        ]
    )
    subprocess.run(["bash", "-c", script], check=True)
    assert sorted(p.name for p in (deps / "buenavista").iterdir()) == ["postgres.py"]
