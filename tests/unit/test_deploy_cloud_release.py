# Copyright (c) 2026 Kenneth Stott
# Canary: 623440ee-fa31-4f58-a818-0d2aecd2b039
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud-release.sh installs a release on cloud.provisa.dev from its own artifacts (REQ-1989).

The source hot-patch (deploy-cloud.sh) pushed this checkout's tree into a node whose image was
older, and failed whenever the two disagreed (a module the old image's Python could not find). A
release deploy runs the node's own installer for a tag and carries no source at all.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud-release.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_HOTPATCH = _REPO / "scripts" / "deploy-cloud.sh"


def _function(name: str) -> str:
    text = _SCRIPT.read_text()
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert found is not None, f"deploy-cloud-release.sh has no {name}"
    return found.group(0)


def _steps() -> list[str]:
    """The top-level calls the script makes, in order, after its last function. A wake names the
    VM it wakes (``wake_and_hold $NODE``), so the coordinator's and the sandbox VM's are told apart."""
    text = _SCRIPT.read_text()
    tail = text[text.rindex("\n}\n") + 3 :]
    return [
        m.group(0).replace('"', "") if m.group(1) == "wake_and_hold" else m.group(1)
        for m in re.finditer(r"^([a-z_]+)(?: [^\n]*)?$", tail, re.M)
    ]


def _node_installer(tmp_path: Path) -> str:
    out = tmp_path / "node-install.sh"
    done = subprocess.run(
        ["bash", "-c", f'{_function("write_node_installer")}\nwrite_node_installer "$1"', "_", out],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return out.read_text()


@pytest.mark.parametrize(
    "args", [[], ["latest"], ["0.1.0-alpha.513"], ["--check-only"], ["--check-only", "latest"]]
)
def test_a_release_tag_is_required(args):
    done = subprocess.run(["bash", str(_SCRIPT), *args], capture_output=True, text=True, timeout=30)
    assert done.returncode == 2
    assert "usage:" in done.stderr


def test_the_steps_run_in_order():
    steps = _steps()
    order = [
        "check_release",
        "wake_and_hold $NODE",
        "wait_for_stack",
        "install_release",
        "recreate_stack",
        "reset_state",
        "verify",
    ]
    assert [s for s in steps if s in order] == order, steps
    reset = steps.index("reset_state")
    for check in (
        "verify_api",
        "verify_demo",
        "verify_engine",
        "verify_org_base",
        "verify_commerce",
    ):
        assert steps.index(check) > reset, (check, steps)


def test_the_engine_and_commerce_settings_are_written_before_the_recreate():
    steps = _steps()
    install, recreate = steps.index("install_release"), steps.index("recreate_stack")
    assert install < steps.index("push_engine_env") < recreate
    assert install < steps.index("push_commerce_env") < recreate
    # The running container is read only once the recreate has brought it up.
    assert recreate < steps.index("preflight_commerce")
    assert steps.count("preflight_engine") == 2
    assert recreate < len(steps) - 1 - steps[::-1].index("preflight_engine")


def test_the_release_engine_images_are_the_tag():
    assert 'push_engine_env "$TAG"' in _SCRIPT.read_text()


def test_no_source_is_pushed():
    # Comments name the hot-patch's steps to say why they are absent; calls are what count.
    text = re.sub(r"^\s*#.*$", "", _SCRIPT.read_text(), flags=re.M)
    for push in (
        "build_ui",
        "build_api",
        "build_cfg",
        "build_deps",
        "push_ui",
        "push_api",
        "push_cfg",
        "push_deps",
        "push_overlay",
        "stage_runtime_deps",
        "push_app",
        "push_cp_compose",
    ):
        assert not re.search(rf"\b{push}\b", text), push
    assert "deploy-cloud.sh" not in text
    # Nothing from the checkout is packed for the node: the one file sent is the installer
    # this script writes.
    # The one tar extracts the tag's tree here, for the render; nothing is packed.
    assert re.findall(r"\btar\s[^\n]*", text) == ['tar -x -C "$src" \\']
    assert re.findall(r"scp_node ([^ ]+)", text) == ['"$STAGE/node-install.sh"']


def test_the_installer_runs_the_rendered_startup_script_not_the_metadata_copy(tmp_path):
    # The instance's metadata holds the startup-script of whatever terraform apply last ran (491
    # when 513 was deployed: a .zip asset 513 does not ship, from the repo before its move). The
    # release's installer is rendered from the tag's own terraform/gcp-saas instead.
    installer = _node_installer(tmp_path)
    assert installer.rstrip().endswith('bash "$dir/startup.sh"')
    done = subprocess.run(["bash", "-n"], input=installer, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    for text in (installer, _SCRIPT.read_text()):
        assert "computeMetadata" not in text
        assert "perl -pe" not in text


def test_the_installer_clears_what_would_stop_or_shadow_the_install(tmp_path):
    installer = _node_installer(tmp_path)
    run = installer.index('bash "$dir/startup.sh"')
    for cleared in (
        'rm -f "$overlay_ext"',
        "rm -f /root/.provisa/images/.version",
        "rm -f /var/lib/provisa-startup.sha256",
    ):
        assert installer.index(cleared) < run, cleared


def test_the_render_plans_the_tags_module_and_applies_nothing():
    body = _function("render_startup")
    assert 'git -C "$REPO" archive "$TAG"' in body
    plan = body[body.index("terraform plan") : body.index("-out=coordinator.tfplan")]
    for flag in (
        "-refresh=false",
        "-lock=false",
        "-target=google_compute_instance.coordinator",
        '"provisa_version=$TAG"',
        '"github_repo=$GITHUB_REPO"',
    ):
        assert flag in plan, flag
    # The plan is the render. Nothing in it changes the deployment's state or the coordinator's
    # metadata; the one apply is the sandbox instance's (pin_sandbox_release).
    assert "terraform apply" not in body
    text = re.sub(r"^\s*#.*$", "", _SCRIPT.read_text(), flags=re.M)
    assert "add-metadata" not in text
    applies = re.findall(r"terraform apply -[^\n]*", text)
    assert applies == ['terraform apply -input=false -no-color "$STAGE/sandbox.tfplan" ) \\'], (
        applies
    )
    # The deployment's state is copied for the render, never used in place.
    assert 'cd "$CLOUD_TF_DIR"' not in body
    assert 'install -m 600 "$f" "$tf/"' in body
    # Only an in-place update renders known values.
    assert "update | no-op) ;;" in body


def test_the_rendered_script_reaches_the_node_without_a_tmp_copy():
    body = _function("install_release")
    assert "umask 077 && cat > $RELEASE_DIR/startup.sh" in body
    assert '< "$STARTUP"' in body


def test_the_render_and_asset_check_come_before_the_node_is_touched():
    steps = _steps()
    assert steps.index("check_release") < steps.index("render_startup")
    assert steps.index("render_startup") < steps.index("check_startup_assets")
    assert steps.index("check_startup_assets") < steps.index("wake_and_hold $NODE")
    text = _SCRIPT.read_text()
    check_only = text[text.index('if [ -n "$CHECK_ONLY" ]') :]
    assert check_only.index("exit 0") < check_only.index("wake_and_hold")


_TAG = "v0.1.0-alpha.513"
_REPO_NAME = "simpleishard-llc/provisa"
_BASE = f"https://github.com/{_REPO_NAME}/releases/download/{_TAG}"
_MANIFEST = f"provisa-core-images-amd64-{_TAG}.sha256"
_PARTS = [
    f"provisa-core-image-provisa-amd64-{_TAG}.tar.gz.part1",
    f"provisa-core-image-provisa-amd64-{_TAG}.tar.gz.part2",
    f"provisa-core-image-redis-amd64-{_TAG}.tar.gz",
]
_NAMED = [
    f"Provisa-{_TAG}-linux-x86_64.AppImage",
    _MANIFEST,
    f"provisa-trino-plugins-{_TAG}.tar.gz",
]


def _startup(base: str = _BASE, extra: str = "") -> str:
    return (
        "#!/bin/bash\n"
        f'gh_base="{base}"\n'
        f'curl -fSL "$gh_base/{_NAMED[0]}" -o /opt/Provisa.AppImage\n'
        f'curl -fSL "$gh_base/{_MANIFEST}" -o /opt/{_MANIFEST}\n'
        f"for asset in $(awk '{{print $2}}' /opt/{_MANIFEST}); do\n"
        '  curl -fSL "$gh_base/$asset" -o "/opt/$asset"\n'
        "done\n"
        f'curl -fSL "$gh_base/{_NAMED[2]}" -o /opt/{_NAMED[2]}\n'
        f"{extra}"
        f'export PROVISA_VERSION="{_TAG}"\n'
    )


def _check_assets(
    tmp_path: Path, startup: str, assets: list[str], manifest: list[str] | None = None
) -> subprocess.CompletedProcess[str]:
    """check_startup_assets against a release whose assets are `assets`; `gh` serves its manifest."""
    stage = tmp_path / "stage"
    stage.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    published = tmp_path / "published"
    published.mkdir()
    listed = manifest if manifest is not None else _PARTS
    (published / _MANIFEST).write_text("".join(f"{'0' * 64}  {name}\n" for name in listed))
    # gh release download <tag> --repo <r> --pattern <name> --dir <dir> --clobber
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        'while [ $# -gt 0 ]; do case "$1" in --pattern) p="$2"; shift ;; --dir) d="$2"; shift ;;'
        " esac; shift; done\n"
        f'cp "{published}/$p" "$d/$p"\n'
    )
    gh.chmod(0o755)
    script = tmp_path / "startup.sh"
    script.write_text(startup)
    listing = tmp_path / "assets"
    listing.write_text("".join(f"{a}\n" for a in assets))
    return subprocess.run(
        [
            "bash",
            "-c",
            f'{_function("check_startup_assets")}\ncheck_startup_assets "$@"',
            "_",
            str(script),
            str(listing),
            _REPO_NAME,
            _TAG,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "STAGE": str(stage)},
    )


def test_every_download_of_a_complete_release_passes(tmp_path):
    done = _check_assets(tmp_path, _startup(), _NAMED + _PARTS)
    assert done.returncode == 0, done.stderr
    # The manifest's own download plus the AppImage, the plugins and every listed part.
    assert f"{len(_NAMED) + len(_PARTS)} downloads" in done.stdout


def test_a_named_asset_the_release_lacks_is_refused_by_name(tmp_path):
    done = _check_assets(tmp_path, _startup(), [_NAMED[0], _MANIFEST, *_PARTS])
    assert done.returncode == 1
    assert f"release {_TAG} has no asset {_NAMED[2]}" in done.stderr


def test_a_manifest_entry_the_release_lacks_is_refused_by_name(tmp_path):
    done = _check_assets(tmp_path, _startup(), _NAMED + _PARTS[:1] + _PARTS[2:])
    assert done.returncode == 1
    assert f"has no asset {_PARTS[1]} (listed in {_MANIFEST})" in done.stderr


def test_a_missing_manifest_is_refused_by_name(tmp_path):
    done = _check_assets(tmp_path, _startup(), [_NAMED[0], _NAMED[2], *_PARTS])
    assert done.returncode == 1
    assert f"has no asset {_MANIFEST}" in done.stderr


def test_the_old_zip_layout_is_refused_by_name(tmp_path):
    # What the 491 metadata copy fetched for 513 (deploy-release-513b.log: curl 404).
    zip_name = f"provisa-core-images-amd64-{_TAG}.zip"
    startup = (
        f'gh_base="{_BASE}"\n'
        f'curl -fSL "$gh_base/{_NAMED[0]}" -o /opt/Provisa.AppImage\n'
        f'curl -fSL "$gh_base/{zip_name}" -o /opt/{zip_name}\n'
    )
    done = _check_assets(tmp_path, startup, _NAMED + _PARTS)
    assert done.returncode == 1
    assert f"has no asset {zip_name}" in done.stderr


def test_a_download_from_another_repository_is_refused(tmp_path):
    old = f"https://github.com/kenstott/provisa/releases/download/{_TAG}"
    done = _check_assets(tmp_path, _startup(base=old), _NAMED + _PARTS)
    assert done.returncode == 1
    assert f"downloads from {old}, not {_BASE}" in done.stderr


def test_a_release_url_outside_gh_base_is_refused(tmp_path):
    extra = f'curl -fSL "{_BASE}/other.tar.gz" -o /opt/other.tar.gz\n'
    done = _check_assets(tmp_path, _startup(extra=extra), _NAMED + _PARTS)
    assert done.returncode == 1
    assert "a release URL other than gh_base" in done.stderr


def test_a_download_name_it_cannot_resolve_is_refused(tmp_path):
    extra = 'curl -fSL "$gh_base/$other" -o /opt/other\n'
    done = _check_assets(tmp_path, _startup(extra=extra), _NAMED + _PARTS)
    assert done.returncode == 1
    assert "$gh_base/$other, a name this check cannot resolve" in done.stderr


def test_a_script_with_no_downloads_is_refused(tmp_path):
    done = _check_assets(tmp_path, f'gh_base="{_BASE}"\n', _NAMED + _PARTS)
    assert done.returncode == 1
    assert "downloads nothing" in done.stderr


def test_the_install_runs_detached_and_is_checked_after():
    body = _function("install_release")
    assert "systemd-run --unit $INSTALL_UNIT" in body
    assert body.index("systemd-run") < body.index("$SENTINEL") < body.index("$IMAGES_MARKER")


def test_the_node_is_woken_and_held_before_its_first_ssh():
    """REQ-2006: the coordinator suspends when idle. The shared wake (cloud-node-lib.sh wake_vm,
    test_deploy_cloud_wake_hold.py) runs before any step that reaches the node over ssh, and the
    steps before it are local."""
    steps = _steps()
    wake = steps.index("wake_and_hold $NODE")
    assert wake < steps.index("wait_for_stack")
    text = _SCRIPT.read_text()
    before = [step for step in steps[:wake] if re.search(rf"^{step}\(\) \{{", text, re.M)]
    assert "check_release" in before and "render_startup" in before, before
    for step in before:
        assert "ssh_node" not in _function(step) and "ssh_sandbox" not in _function(step), step
    assert "wake_node" not in _SCRIPT.read_text() and "keep_awake" not in _SCRIPT.read_text()


def test_the_stack_is_awaited_before_its_environment_is_read():
    steps = _steps()
    assert steps.index("wait_for_stack") < steps.index("preflight_engine")
    body = _function("wait_for_stack")
    assert (
        body.index("google-startup-scripts")
        < body.index("$API_CONTAINER")
        < body.index("verify_api")
    )


def test_the_hot_patch_still_sources_the_shared_library():
    text = _HOTPATCH.read_text()
    assert '. "$REPO/scripts/cloud-node-lib.sh"' in text
    lib = _LIB.read_text()
    for name in ("ssh_node", "preflight_engine", "reset_state", "verify_demo", "verify_engine"):
        assert re.search(rf"^{name}\(\) \{{", lib, re.M), name
        assert not re.search(rf"^{name}\(\) \{{", text, re.M), name


@pytest.mark.parametrize("path", [_SCRIPT, _LIB], ids=lambda p: p.name)
def test_no_check_stops_reading_a_pipe_early(path):
    # Under pipefail `producer | grep -q` fails whenever the producer was still writing.
    early = [
        line
        for line in path.read_text().splitlines()
        if re.search(r"\|\s*grep\s+-[A-Za-z]*q", line)
    ]
    assert not early, early


@pytest.mark.parametrize("path", [_SCRIPT, _LIB], ids=lambda p: p.name)
def test_the_scripts_parse(path):
    done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# --- the release's engine images reach the installer (the 513 deploy, 2026-11-28) ---------------
#
# The render planned the tag's module with the deployment's terraform.tfvars, whose engine_image
# and zaychik_image are whatever the last apply pinned (ghcr.io/kenstott/...:alpha.391/344). The
# rendered installer exported those, the installer's stack booted on them, and boot's
# converge_boot_shard rolled the shard to the 391 engine: the release's own images never ran.

_ENGINE = f"us-central1-docker.pkg.dev/provisa-test-473/provisa/provisa-trino-engine:{_TAG}"
_ZAYCHIK = f"us-central1-docker.pkg.dev/provisa-test-473/provisa/provisa-zaychik:{_TAG}"


def test_the_render_pins_the_release_engine_images():
    body = _function("render_startup")
    plan = body[body.index("terraform plan") : body.index("-out=coordinator.tfplan")]
    assert '"engine_image=$IMAGE_REGISTRY/provisa-trino-engine:$TAG"' in plan
    assert '"zaychik_image=$IMAGE_REGISTRY/provisa-zaychik:$TAG"' in plan
    # And the rendered script is checked to carry them, by the function the tests below run.
    assert 'check_startup_images "$STARTUP" "$TAG"' in body


def _check_images(tmp_path: Path, exports: str) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "startup.sh"
    script.write_text(_startup(extra=exports))
    return subprocess.run(
        [
            "bash",
            "-c",
            f"IMAGE_REGISTRY=us-central1-docker.pkg.dev/provisa-test-473/provisa\n{_function('check_startup_images')}\n"
            'check_startup_images "$@"',
            "_",
            str(script),
            _TAG,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_a_rendered_installer_on_the_release_images_passes(tmp_path):
    done = _check_images(
        tmp_path,
        f'    export PROVISA_ENGINE_IMAGE="{_ENGINE}"\n    export PROVISA_ZAYCHIK_IMAGE="{_ZAYCHIK}"\n',
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    ("exports", "named"),
    [
        (
            '    export PROVISA_ENGINE_IMAGE="ghcr.io/kenstott/provisa-trino-engine:v0.1.0-alpha.391"\n'
            f'    export PROVISA_ZAYCHIK_IMAGE="{_ZAYCHIK}"\n',
            "PROVISA_ENGINE_IMAGE",
        ),
        (
            f'    export PROVISA_ENGINE_IMAGE="{_ENGINE}"\n'
            '    export PROVISA_ZAYCHIK_IMAGE="ghcr.io/kenstott/provisa-zaychik:v0.1.0-alpha.344"\n',
            "PROVISA_ZAYCHIK_IMAGE",
        ),
        (f'    export PROVISA_ZAYCHIK_IMAGE="{_ZAYCHIK}"\n', "PROVISA_ENGINE_IMAGE"),
    ],
    ids=["old-engine", "old-zaychik", "no-engine"],
)
def test_a_rendered_installer_on_other_images_is_refused_by_name(tmp_path, exports, named):
    done = _check_images(tmp_path, exports)
    assert done.returncode != 0
    assert named in done.stderr, done.stderr


# --- every exit names its reason (the 513 deploy exited 1 after "== commerce env", silently) -----


def test_an_unexpected_failure_names_the_command_and_line(tmp_path):
    text = _SCRIPT.read_text()
    assert re.search(r"^set -Eeuo pipefail$", text, re.M)
    trap = re.search(r"^trap '[^\n]*' ERR$", text, re.M)
    assert trap is not None, "deploy-cloud-release.sh sets no ERR trap"
    done = subprocess.run(
        [
            "bash",
            "-c",
            f"set -Eeuo pipefail\n{trap.group(0)}\n"
            'step() { local v; v="$(sed -n p /nonexistent/.env 2>/dev/null | tail -1)"; }\n'
            "step\necho unreachable\n",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode != 0
    assert "unreachable" not in done.stdout
    assert "/nonexistent/.env" in done.stderr, done.stderr
    assert "line" in done.stderr, done.stderr


# --- the steps the 515 deploy needed by hand (2026-11-29) ----------------------------------------
#
# The install failed on the apt lock a fresh boot's own apt run held; the coordinator's 97G disk
# filled with older releases' images; the sandbox VM kept serving alpha.509 (terraform.tfvars was
# never pinned, and a resume never reruns its startup script) under a hot-patch overlay.


def _run(body: str, tmp_path: Path, env: dict[str, str] | None = None):
    return subprocess.run(
        ["bash", "-c", "set -Eeuo pipefail\n" + body],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", **(env or {})},
    )


def test_each_hand_step_of_the_515_deploy_is_a_step_in_order():
    steps = _steps()
    # (1) apt idle after the node's own startup script, before the install.
    assert (
        steps.index("wait_for_stack") < steps.index("wait_for_apt") < steps.index("install_release")
    )
    # (2) the replaced stack's images recorded before the install, the older ones pruned once the
    # new release is verified.
    assert steps.index("record_running_images") < steps.index("install_release")
    assert steps.index("verify_commerce") < steps.index("prune_old_images")
    # (3) and (4) the sandbox VM: pinned and applied, its overlay removed while it runs, then a
    # boot reinstalls it, then it is proven to serve the release.
    sandbox = [
        "prune_old_images",
        "pin_sandbox_release",
        "wake_and_hold $SANDBOX_NODE",
        "remove_sandbox_overlay",
        "reinstall_sandbox",
        "verify_sandbox",
    ]
    assert [s for s in steps if s in sandbox] == sandbox, steps
    assert steps[-len(sandbox) - 1 : -1] == sandbox, steps
    # The tfvars the pin rewrites are checked before the node is touched, and by --check-only.
    assert steps.index("check_sandbox_tfvars") < steps.index("wake_and_hold $NODE")
    text = _SCRIPT.read_text()
    check_only = text.index('if [ -n "$CHECK_ONLY" ]')
    assert text.index("\ncheck_sandbox_tfvars\n") < check_only


def _wait_for_apt(tmp_path: Path, codes: list[int]):
    probes = tmp_path / "probes"
    probes.write_text("\n".join(map(str, codes)) + "\n")
    stubs = (
        "NODE=n\nsleep() { :; }\n"
        f'ssh_node() {{ local rc; rc="$(head -1 {probes})"; sed -i.bak 1d {probes}; return "$rc"; }}\n'
    )
    apt_locks = re.search(r'^APT_LOCKS="[^"]*"$', _SCRIPT.read_text(), re.M)
    assert apt_locks is not None
    return _run(f"{stubs}{apt_locks.group(0)}\n{_function('wait_for_apt')}wait_for_apt\n", tmp_path)


def test_the_install_waits_for_apt_to_release_its_locks(tmp_path):
    done = _wait_for_apt(tmp_path, [0, 0, 255, 1])
    assert done.returncode == 0, done.stderr
    assert "apt idle after 45s" in done.stdout
    body = _function("wait_for_apt")
    for lock in ("/var/lib/apt/lists/lock", "/var/lib/dpkg/lock-frontend"):
        assert lock in _SCRIPT.read_text()
    assert "sudo fuser $APT_LOCKS" in body


def test_a_node_without_fuser_is_refused_by_name(tmp_path):
    done = _wait_for_apt(tmp_path, [127])
    assert done.returncode == 1
    assert "no fuser on n" in done.stderr


def test_the_nodes_startup_script_waits_for_apt_before_every_apt_get():
    main = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    base = main[main.index("base_startup = <<-SHELL") :]
    base = base[: base.index("\n  SHELL\n")]
    assert 'DPkg::Lock::Timeout "900";' in base
    assert "apt_get() { apt_idle && apt-get" in base
    calls = re.findall(r"^\s*(apt-get|apt_get) ", base, re.M)
    assert calls and set(calls) == {"apt_get"}, calls
    idle = base[base.index("apt_idle() {") : base.index("apt_get() {")]
    assert "/var/lib/apt/lists/lock" in idle
    assert base.index("apt_get() {") < base.index("apt_get update")


def test_the_nodes_apt_wait_runs_until_the_locks_are_free(tmp_path):
    main = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    base = main[main.index("    apt_idle() {") :]
    funcs = base[: base.index("    apt_get update")]
    funcs = "\n".join(line[4:] for line in funcs.splitlines())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    count = tmp_path / "count"
    count.write_text("")
    # Busy twice, then free; apt-get records that it ran.
    (bindir / "fuser").write_text(f'#!/bin/sh\necho x >> {count}\n[ "$(wc -l < {count})" -le 2 ]\n')
    (bindir / "apt-get").write_text(f'#!/bin/sh\necho "apt-get $*" >> {count}\n')
    for f in ("fuser", "apt-get"):
        (bindir / f).chmod(0o755)
    done = _run(
        f"sleep() {{ :; }}\n{funcs}\napt_get update -qq\n",
        tmp_path,
        {"PATH": f"{bindir}:/usr/bin:/bin"},
    )
    assert done.returncode == 0, done.stderr
    assert count.read_text().splitlines() == ["x", "x", "x", "apt-get update -qq"]


def _prune(tmp_path: Path, prior: list[str], current: list[str], images: list[str], loaded: str):
    log = tmp_path / "ssh.log"
    (tmp_path / "prior").write_text("".join(f"{i}\n" for i in prior))
    stubs = (
        f"NODE=n\nAPP_IMAGE=provisa/provisa:local\nPRIOR_IMAGES={tmp_path}/prior\n"
        "ssh_node() {\n"
        f'  echo "$1" >> {log}\n'
        '  case "$1" in\n'
        f"    *'docker ps -aq'*) printf '%s\\n' {' '.join(current)} ;;\n"
        f"    *'docker image inspect'*) echo {loaded} ;;\n"
        f"    *'docker images -q'*) printf '%s\\n' {' '.join(images)} ;;\n"
        "  esac\n"
        "}\n"
    )
    done = _run(
        stubs
        + _function("container_images")
        + _function("prune_old_images")
        + "prune_old_images\n",
        tmp_path,
    )
    removed = [
        line.split("rm -f ", 1)[1].split(" >")[0].split()
        for line in (log.read_text().splitlines() if log.exists() else [])
        if "docker image rm" in line
    ]
    return done, removed


def test_older_releases_images_are_removed_and_the_replaced_and_new_kept(tmp_path):
    done, removed = _prune(
        tmp_path,
        prior=["sha256:old514", "sha256:pg"],
        current=["sha256:new515", "sha256:pg"],
        images=["sha256:new515", "sha256:old514", "sha256:pg", "sha256:r509", "sha256:r511"],
        loaded="sha256:new515",
    )
    assert done.returncode == 0, done.stderr
    assert removed == [["sha256:r509", "sha256:r511"]]


def test_nothing_older_removes_nothing(tmp_path):
    done, removed = _prune(
        tmp_path, ["sha256:a"], ["sha256:b"], ["sha256:a", "sha256:b"], "sha256:b"
    )
    assert done.returncode == 0, done.stderr
    assert removed == []
    assert "nothing older" in done.stdout


def test_a_listing_without_the_new_image_prunes_nothing(tmp_path):
    # An empty or failed container listing would otherwise remove every image on the node.
    done, removed = _prune(tmp_path, ["sha256:a"], [], ["sha256:a", "sha256:b"], "sha256:b")
    assert done.returncode == 1
    assert removed == []
    assert "is not among the images" in done.stderr


def test_the_recreate_no_longer_drops_the_replaced_release():
    assert "image prune" not in _function("recreate_stack")


def _pin(tmp_path: Path, actions: str):
    tf = tmp_path / "tf"
    tf.mkdir()
    tfvars = tf / "terraform.tfvars"
    tfvars.write_text(
        'project = "p"\n'
        'provisa_version = "v0.1.0-alpha.509"\n'
        'engine_image    = "ghcr.io/kenstott/provisa-trino-engine:alpha.391"\n'
        'zaychik_image = "ghcr.io/kenstott/provisa-zaychik:alpha.344"\n'
        "sandbox_vm = true\n"
    )
    tfvars.chmod(0o600)
    log = tmp_path / "tf.log"
    stage = tmp_path / "stage"
    stage.mkdir()
    show = (
        '{"resource_changes":[{"address":"google_compute_instance.sandbox[0]",'
        f'"change":{{"actions":{actions},'
        '"after":{"metadata":{"startup-script":"#!/bin/bash\\necho sandbox"}}}}]}'
    )
    stubs = (
        f"TAG={_TAG}\nIMAGE_REGISTRY=us-central1-docker.pkg.dev/provisa-test-473/provisa\nCLOUD_TF_DIR={tf}\n"
        f"TFVARS={tfvars}\nSTAGE={stage}\nSANDBOX_NODE=s\n"
        f"SANDBOX_STARTUP_SHA={stage}/sandbox-startup.sha256\n"
        'DEMO_IMAGE_REPO="$IMAGE_REGISTRY/provisa-demo"\n'
        'ENGINE_IMAGES="provisa-trino-engine provisa-zaychik"\n'
        f'keep_deployed_image() {{ echo "registry deployed $1" >> {log}; }}\n'
        f'tag_image() {{ echo "registry $2 $1" >> {log}; }}\n'
        "terraform() {\n"
        f'  echo "$PWD $*" >> {log}\n'
        f"  [ \"$1\" = show ] && echo '{show}'\n"
        "  return 0\n"
        "}\n"
    )
    done = _run(
        stubs
        + _function("check_sandbox_tfvars")
        + _function("pin_sandbox_release")
        + "check_sandbox_tfvars\npin_sandbox_release\n",
        tmp_path,
    )
    return done, tfvars, (log.read_text() if log.exists() else "")


def test_the_sandbox_release_is_pinned_and_its_instance_alone_applied(tmp_path):
    done, tfvars, log = _pin(tmp_path, '["update"]')
    assert done.returncode == 0, done.stderr
    assert tfvars.read_text() == (
        'project = "p"\n'
        f'provisa_version = "{_TAG}"\n'
        f'engine_image = "{_ENGINE}"\n'
        f'zaychik_image = "{_ZAYCHIK}"\n'
        "sandbox_vm = true\n"
    )
    assert oct(tfvars.stat().st_mode & 0o777) == "0o600"
    calls = log.splitlines()
    # The registry keeps the release's images: what the VM now installs, once it is applied.
    demo = _ENGINE.replace("provisa-trino-engine", "provisa-demo")
    assert calls[2] == f"registry deployed {demo}"
    assert calls[4:] == [f"registry installed {i}" for i in (demo, _ENGINE, _ZAYCHIK)]
    calls = [c for c in calls if not c.startswith("registry ")]
    assert [c.split()[1] for c in calls] == ["plan", "show", "apply"], calls
    assert all(c.startswith(str(tmp_path / "tf") + " ") for c in calls), calls
    assert "-target=google_compute_instance.sandbox[0]" in calls[0]
    assert calls[2].endswith("sandbox.tfplan")
    # What the VM's run records once complete: the sha256 of the metadata value, no newline added.
    want = hashlib.sha256(b"#!/bin/bash\necho sandbox").hexdigest()
    assert (tmp_path / "stage" / "sandbox-startup.sha256").read_text().strip() == want


def test_a_sandbox_plan_that_would_replace_the_vm_is_not_applied(tmp_path):
    done, _, log = _pin(tmp_path, '["delete","create"]')
    assert done.returncode == 1
    assert "not update it in place" in done.stderr
    assert " apply " not in log
    assert "registry " not in log


def test_tfvars_that_do_not_set_a_pin_exactly_once_are_refused(tmp_path):
    tfvars = tmp_path / "terraform.tfvars"
    tfvars.write_text('provisa_version = "a"\nengine_image = "b"\n')
    done = _run(
        f"TFVARS={tfvars}\n{_function('check_sandbox_tfvars')}check_sandbox_tfvars\n", tmp_path
    )
    assert done.returncode == 1
    assert "sets zaychik_image 0 times, not once" in done.stderr


def test_the_sandbox_overlay_goes_before_the_boot_that_reinstalls_it():
    remove = _function("remove_sandbox_overlay")
    assert 'ssh_sandbox "sudo rm -f $OVERLAY_EXT"' in remove
    assert 'ssh_sandbox "sudo test -e $OVERLAY_EXT"' in remove
    reinstall = _function("reinstall_sandbox")
    # A resume never reruns the startup script: only a stop and a start do.
    assert "instances resume" not in reinstall
    assert reinstall.index("instances stop") < reinstall.index("instances start")
    assert "/var/lib/provisa-startup.sha256" in reinstall
    assert 'want="$(cat "$SANDBOX_STARTUP_SHA")"' in reinstall
    assert 'ssh_sandbox() { NODE="$SANDBOX_NODE" ssh_node "$1"; }' in _SCRIPT.read_text()


def test_the_sandbox_is_proven_to_serve_the_release():
    body = _function("verify_sandbox")
    for check in (
        '[ "$sentinel" = "$TAG" ]',
        '[ "$staged" = "$TAG" ]',
        '[ "$running" = "$loaded" ]',
        'grep -qF "$OVERLAY_DIR"',
        ":8000/health",
    ):
        assert check in body, check
