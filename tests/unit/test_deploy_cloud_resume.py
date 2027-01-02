# Copyright (c) 2026 Kenneth Stott
# Canary: 8741430e-a453-4a11-8751-e3d3c81c9fd7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh resumes, checks first, retries what never reached the node, and deploys the
sandbox tier alone.

On 2026-12-18 the 518 patch deploy failed nine times and reached the sandbox tier, its last step,
once: a missing engine image tag, a base image's old buenavista, the sandbox disk past
Elasticsearch's watermark, an org schema's model_names.table_id still INTEGER with six views on it,
ssh and gcloud timeouts on a slow network. Every failure stopped the run, and every retry rebuilt
and pushed everything for ~20 minutes.

- A run records each step it completes, keyed by target and tree; a rerun of the same target on the
  same tree starts at the step that failed. The checks run on every run.
- The `sandbox` arm runs deploy_sandbox_vm alone, on the tree's kept builds: no build, no push to the
  coordinator, no reset.
- One preflight runs every check that failed that day, names every failure, then refuses.
- A remote call that never reached the node is retried, each attempt printed.

The arms run here with every step a stub that records its name; the resume, the preflight and the
retry are the script's own."""

# Requirements: REQ-2006

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_DEMO_REPO = "ghcr.io/o/provisa-demo"
_GIB_KB = 1024 * 1024


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _functions() -> list[str]:
    return re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", _source(), re.M)


def _assignment(name: str) -> str:
    found = re.search(rf"^{name}=(?:\"[^\"]*\"|'[^']*'|\S*)$", _source(), re.M | re.S)
    assert found is not None, f"no {name}="
    return found.group(0)


def _words(name: str) -> list[str]:
    value = _assignment(name).split("=", 1)[1].strip('"')
    return value.replace("\\\n", " ").split()


def _dispatch() -> str:
    text = _SCRIPT.read_text()
    return text[text.index("# Before any arm's first ssh") :]


def _arm(target: str) -> str:
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    found = re.search(rf"^  {target}\)\n(.*?);;$", arms, re.M | re.S)
    assert found is not None, target
    return "\n".join(
        line for line in found.group(1).splitlines() if not line.strip().startswith("#")
    )


def _steps(text: str) -> list[str]:
    joined = text.replace("{", ";").replace("}", ";").replace("||", ";").replace("&&", ";")
    steps = []
    for part in joined.split(";"):
        words = part.split()
        if words and re.fullmatch(r"[a-z_][a-z0-9_]*", words[0]):
            steps.append(words[0])
    return steps


_ARMS = (
    "ui",
    "api",
    "cfg",
    "all",
    "reset",
    "patch",
    "sandbox",
    "sandbox-reset",
    "verify-demos",
    "commerce",
)

# ---- every step is a check or a recorded step ----

# The resume's own machinery and what it reads: run as written in the arm harness below.
_REAL = {
    "run_step",
    "wrap_steps",
    "begin_run",
    "end_run",
    "step_done",
    "forget_steps_from",
    "save_run_vars",
    "build_artifacts",
    "prune_state",
    "resume_guard_next_tree",
    "mark_next_tree",
    "stage_tree_builds",
    "report_stop",
}


def test_every_step_of_every_arm_is_either_a_check_or_a_recorded_step():
    checks, steps = set(_words("RESUME_CHECKS")), set(_words("RESUME_STEPS"))
    assert not checks & steps, checks & steps
    defined = set(_functions())
    assert steps <= defined, steps - defined
    assert checks <= defined, checks - defined
    for target in _ARMS:
        called = [s for s in _steps(_arm(target)) if s not in {"echo", "exit"}]
        recorded = [s for s in called if s in steps]
        # A step's record is its name: an arm runs each step once.
        assert len(recorded) == len(set(recorded)), (target, recorded)
        unknown = set(called) - checks - steps
        assert not unknown, (target, unknown)


def test_the_resumed_variables_are_the_ones_steps_leave_for_later_steps():
    carried = set(_words("RESUME_VARS"))
    assert {"RECREATE", "RECREATE_CHECKS", "TREE_STAGED", "OVERLAY_STAGED"} <= carried
    assert {"COLLECTOR_RESTART", "DEPS_WANT"} <= carried
    for name in carried:
        assert re.search(rf"^{name}=", _source(), re.M), f"{name} has no initial value"


# ---- the arms, run with stubbed steps ----

_BUILDS = {
    "build_ui": "ui.tgz",
    "build_api": "api.tgz",
    "build_cfg": "cfg.tgz",
    "build_deps": "deps.tgz",
}


def _stub(name: str) -> str:
    body = f'echo "{name}" >> "$LOG"; [ "${{FAIL:-}}" != "{name}" ] || return 7'
    if name in _BUILDS:
        body += f'; echo built > "$STAGE/{_BUILDS[name]}"'
    if name == "build_deps":
        body += "; DEPS_WANT=fingerprint"
    if name == "push_cp_compose":
        body += "; RECREATE=coordinator"
    if name == "seed_overlay":
        body += "; TREE_STAGED=1"
    if name == "restart":
        body = (
            'echo "restart RECREATE=$RECREATE TREE_STAGED=$TREE_STAGED" >> "$LOG";'
            ' [ "${FAIL:-}" != restart ] || return 7; RECREATE=""; TREE_STAGED=""'
        )
    if name == "push_deps":
        body += '; echo "push_deps DEPS_WANT=$DEPS_WANT" >> "$LOG"'
    if name == "deploy_sandbox_vm":
        body += '; ls "$STAGE" | tr "\\n" " " | sed "s/^/staged: /" >> "$LOG"; echo >> "$LOG"'
    return f"{name}() {{ {body}; }}"


def _run_arm(
    tmp_path: Path, target: str, *, tree: str = "tree1", fail: str = "", marker: str = "same"
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``target``'s arm as the script runs it after the wake, with the resume machinery real and
    every step and check a stub recording its name; ``fail``: the step that exits 7; ``marker``:
    which run the node's next tree says built it ("same": this one)."""
    log = tmp_path / "log"
    log.write_text("")
    state = tmp_path / "state"
    stubs = [_stub(name) for name in sorted(set(_functions()) - _REAL)]
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f"TARGET={target}",
            "NODE=coordinator SANDBOX_NODE=sandbox-vm OVERLAY_DIR=/o OVERLAY_NEXT=/o.next",
            "RECREATE='' RECREATE_CHECKS='' TREE_STAGED='' OVERLAY_STAGED='' COLLECTOR_RESTART=''",
            "DEPS_WANT='' SANDBOX_IMAGE='' STAGE=''",
            _function("report_stop"),
            # bash -c has no source file: the script's own trap names deploy-cloud.sh.
            'trap \'report_stop deploy-cloud.sh "$LINENO" "$?" "$BASH_COMMAND"\' ERR',
            *stubs,
            *(_function(name) for name in sorted(_REAL - {"report_stop"})),
            f"deploy_tree_id() {{ echo {tree}; }}",
            "org_base_domain() { echo provisa.dev; }",
            "sandbox_on_own_vm() { return 0; }",
            "release_awake() { :; }",
            'ssh_node() { echo "ssh $1" >> "$LOG";'
            ' case "$1" in *"sudo cat"*) [ "$MARKER" = same ] && echo "$RUN_KEY" || echo "$MARKER" ;; esac; }',
            _assignment("RESUME_CHECKS").replace("\\\n", " "),
            _assignment("RESUME_STEPS").replace("\\\n", " "),
            _assignment("RESUME_VARS"),
            'TREE="" RUN_DIR="" RUN_KEY="" BUILD_DIR="" RUN_STEP="" DEPLOY_DONE=""',
            'OVERLAY_NEXT_RUN="$OVERLAY_DIR.next-run"',
            f'STATE_ROOT="{state}"',
            "trap 'release_awake; end_run' EXIT",
            _dispatch(),
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log), "FAIL": fail, "MARKER": marker},
    )
    return done, log.read_text().splitlines()


def _ran(log: list[str], name: str) -> bool:
    return name in log


def test_a_rerun_on_the_same_tree_starts_at_the_step_that_failed(tmp_path):
    first, log = _run_arm(tmp_path, "patch", fail="push_control_db")
    assert first.returncode == 7
    assert "resume: patch stopped in step push_control_db" in first.stderr, first.stderr
    assert "(in step push_control_db)" in first.stderr
    assert _ran(log, "build_api") and _ran(log, "push_api") and "push_control_db" in log
    assert not [line for line in log if line.startswith("restart")]

    second, log = _run_arm(tmp_path, "patch")
    assert second.returncode == 0, second.stderr
    assert "== deployed patch" in second.stdout
    # The checks read the node again; nothing the first run completed runs again.
    for check in ("preflight_engine", "preflight_inputs", "preflight_release"):
        assert _ran(log, check), check
    for step in ("build_ui", "build_api", "build_deps", "build_cfg", "seed_overlay", "push_api"):
        assert not _ran(log, step), step
    # It starts at the step that failed and goes on to the end.
    assert log.index("push_control_db") < log.index("deploy_sandbox_vm")
    # The first run's push_cp_compose asked for a recreate, and its seed staged the next tree: the
    # resumed restart recreates and switches it in.
    assert "restart RECREATE=coordinator TREE_STAGED=1" in log
    # A completed run leaves no record; the tree's builds stay for the next arm.
    assert not list((tmp_path / "state" / "runs").iterdir())
    assert sorted(p.name for p in (tmp_path / "state" / "builds").iterdir()) == [
        "tree1-provisa.dev"
    ]


def test_a_resumed_push_deps_plans_with_the_kept_fingerprint(tmp_path):
    first, _ = _run_arm(tmp_path, "patch", fail="push_deps")
    assert first.returncode == 7
    second, log = _run_arm(tmp_path, "patch")
    assert second.returncode == 0, second.stderr
    assert "push_deps DEPS_WANT=fingerprint" in log
    assert not _ran(log, "build_deps")


def test_another_tree_starts_over(tmp_path):
    first, _ = _run_arm(tmp_path, "patch", fail="restart")
    assert first.returncode == 7
    second, log = _run_arm(tmp_path, "patch", tree="tree2")
    assert second.returncode == 0, second.stderr
    for step in ("build_api", "seed_overlay", "push_api", "push_control_db"):
        assert _ran(log, step), step
    # The first tree's record is gone: it can never be resumed again.
    assert not list((tmp_path / "state" / "runs").iterdir())


def test_a_next_tree_another_deploy_replaced_has_its_pushes_made_again(tmp_path):
    first, _ = _run_arm(tmp_path, "patch", fail="push_control_db")
    assert first.returncode == 7
    second, log = _run_arm(tmp_path, "patch", marker="api@tree9")
    assert second.returncode == 0, second.stderr
    assert "next tree is not this run's (api@tree9); its pushes are made again" in second.stdout
    for step in ("seed_overlay", "push_api", "push_cfg", "push_cp_compose", "push_control_db"):
        assert _ran(log, step), step
    # Built once: the builds belong to the tree, not to the node's state.
    assert not _ran(log, "build_api")
    # Steps before the seed (they changed the node's env, not its tree) are not made again.
    assert not _ran(log, "push_engine_env")


def test_the_seed_marks_the_next_tree_with_its_run(tmp_path):
    done, log = _run_arm(tmp_path, "patch")
    assert done.returncode == 0, done.stderr
    marks = [line for line in log if "tee /o.next-run" in line]
    assert marks == ["ssh echo patch@tree1 | sudo tee /o.next-run >/dev/null"], marks
    assert log.index("seed_overlay") < log.index(marks[0]) < log.index("push_ui")


def test_another_code_arm_on_the_same_tree_uses_its_builds(tmp_path):
    done, _ = _run_arm(tmp_path, "patch")
    assert done.returncode == 0, done.stderr
    again, log = _run_arm(tmp_path, "api")
    assert again.returncode == 0, again.stderr
    assert not _ran(log, "build_api") and not _ran(log, "build_deps")
    assert "build_api: this tree's build, kept in" in again.stdout
    assert _ran(log, "push_api") and _ran(log, "restart RECREATE=coordinator TREE_STAGED=1")


# ---- the sandbox arm ----


def test_the_sandbox_arm_deploys_the_tier_alone_on_the_trees_builds(tmp_path):
    built, _ = _run_arm(tmp_path, "patch")
    assert built.returncode == 0, built.stderr
    done, log = _run_arm(tmp_path, "sandbox")
    assert done.returncode == 0, done.stderr
    assert "== deployed sandbox" in done.stdout
    ran = [
        line for line in log if not line.startswith(("ssh ", "staged:")) and line != "wake_and_hold"
    ]
    assert ran == [
        "preflight_plugin",
        "preflight_sandbox_tier",
        "preflight_release",
        "deploy_sandbox_vm",
    ], ran
    staged = next(line for line in log if line.startswith("staged:")).split()[1:]
    assert {"api.tgz", "cfg.tgz", "deps.tgz"} <= set(staged), staged


def test_the_sandbox_arm_without_the_trees_builds_is_refused_by_name(tmp_path):
    done, log = _run_arm(tmp_path, "sandbox")
    assert done.returncode == 1
    assert "no build of this tree (tree1)" in done.stderr
    assert "api.tgz cfg.tgz deps.tgz" in done.stderr
    assert "deploy_sandbox_vm" not in log and "preflight_release" not in log


def test_the_sandbox_arm_resets_nothing_and_pushes_the_trees_code_to_the_tier(tmp_path):
    from tests.unit.test_deploy_cloud_patch_keeps_sandboxes import _deploy_sandbox_vm

    done, calls = _deploy_sandbox_vm(tmp_path, "sandbox", changed=True)
    assert done.returncode == 0, done.stderr
    assert "reset_sandbox_state" not in calls
    for step in ("ensure_coordinator", "push_api", "push_demo_image", "push_cfg", "restart"):
        assert step in calls, (step, calls)


def test_the_sandbox_arm_is_woken_with_the_tier_and_named_in_the_usage():
    text = _SCRIPT.read_text()
    assert (
        "ui|api|cfg|all|reset|patch|sandbox|sandbox-reset|verify-demos|commerce|release-rollback"
        "|release-finish) ;;" in text
    )
    wake = _dispatch()[: _dispatch().index("esac")]
    assert re.search(r"^  api \| cfg \| all \| patch \| sandbox \| sandbox-reset", wake, re.M)
    arm = _arm("sandbox")
    for absent in ("build_", "push_", "reset", "restart"):
        assert absent not in arm.replace("'reset'", "").replace("'patch'", ""), absent


# ---- the release preflight ----


@pytest.mark.parametrize(
    "target", ["ui", "api", "cfg", "all", "patch", "reset", "sandbox", "sandbox-reset", "commerce"]
)
def test_the_preflight_runs_before_any_build_or_change(target):
    steps = _steps(_arm(target))
    assert steps.count("preflight_release") == 1, steps
    at = steps.index("preflight_release")
    recorded = set(_words("RESUME_STEPS"))
    assert all(step not in recorded for step in steps[:at]), steps[:at]
    assert at < steps.index(next(s for s in steps if s in recorded)), steps


_CHECKS = (
    "preflight_engine_images",
    "preflight_demo_image",
    "preflight_sandbox_disk",
    "preflight_schema_types",
    # REQ-918 (amended 2026-12-20): every arm that recreates a stack checks its nodes' key.
    "preflight_encryption_key",
)
_WANTED = {
    "api": set(_CHECKS),
    "all": set(_CHECKS),
    "patch": set(_CHECKS),
    "sandbox": {
        "preflight_demo_image",
        "preflight_sandbox_disk",
        "preflight_schema_types",
        "preflight_encryption_key",
    },
    "cfg": {"preflight_engine_images", "preflight_sandbox_disk", "preflight_encryption_key"},
    "reset": {"preflight_engine_images", "preflight_encryption_key"},
    "sandbox-reset": {"preflight_sandbox_disk", "preflight_encryption_key"},
    "ui": {"preflight_encryption_key"},
    "commerce": {"preflight_encryption_key"},
}


def _preflight(target: str, failing: tuple[str, ...]) -> subprocess.CompletedProcess:
    stubs = [
        f'{name}() {{ echo "ran {name}"; {"echo {} named >&2; return 1".format(name) if name in failing else "return 0"}; }}'
        for name in _CHECKS
    ]
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    f"TARGET={target}",
                    # The schema check is given the checkout's schema.sql.
                    "NODE=coordinator SANDBOX_NODE=sandbox REPO=/checkout",
                    "sandbox_on_own_vm() { return 0; }",
                    *stubs,
                    _function("preflight_release"),
                    "preflight_release",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin"},
    )


@pytest.mark.parametrize("target", sorted(_WANTED))
def test_the_preflight_runs_each_check_its_arm_needs(target):
    done = _preflight(target, ())
    assert done.returncode == 0, done.stderr
    ran = {line.split()[1] for line in done.stdout.splitlines() if line.startswith("ran ")}
    assert ran == _WANTED[target]


@pytest.mark.parametrize("target", ["ui", "commerce"])
def test_a_missing_or_wrong_key_refuses_the_ui_and_commerce_arms(target):
    done = _preflight(target, ("preflight_encryption_key",))
    assert done.returncode == 1
    assert "preflight_encryption_key named" in done.stderr
    assert "refused before anything was built or changed; failed: encryption-key" in done.stderr


def test_every_failed_check_is_named_before_the_refusal(tmp_path):
    done = _preflight("patch", _CHECKS)
    assert done.returncode == 1
    for name in _CHECKS:
        assert f"ran {name}" in done.stdout
        assert f"{name} named" in done.stderr
    assert (
        "refused before anything was built or changed; failed: engine-images demo-image"
        " sandbox-disk schema-types encryption-key" in done.stderr
    )


def _bin(tmp_path: Path, tools: dict[str, str]) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, text in tools.items():
        (bin_dir / name).write_text(text)
        os.chmod(bin_dir / name, 0o755)
    return bin_dir


def test_a_release_whose_engine_image_tag_is_unpublished_is_named(tmp_path):
    docker = (
        '#!/bin/bash\ncase "$3" in *provisa-zaychik*) echo "manifest unknown" >&2; exit 1 ;; esac\n'
    )
    bin_dir = _bin(tmp_path, {"docker": docker})
    done = subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    "IMAGE_REGISTRY=ghcr.io/o",
                    "checkout_release() { echo v0.1.0-alpha.518; }",
                    _function("engine_images"),
                    _function("registry_has"),
                    _function("preflight_engine_images"),
                    "preflight_engine_images",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )
    assert done.returncode == 1
    assert "ghcr.io/o/provisa-trino-engine:v0.1.0-alpha.518 present" in done.stdout
    assert (
        "image ghcr.io/o/provisa-zaychik:v0.1.0-alpha.518 is not on the registry: manifest unknown"
        in done.stderr
    )


def test_push_engine_env_pins_the_images_the_preflight_checked():
    body = _function("push_engine_env")
    assert 'engine_images "$ver"' in body and 'ver="$(checkout_release)"' in body


def _disk(
    tmp_path: Path, target: str, probe: str, download_kb: int = 0
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    f"TARGET={target} SANDBOX_NODE=sandbox-vm DEMO_IMAGE_REPO={_DEMO_REPO}",
                    "demo_image() { echo ghcr.io/o/provisa-demo:abc; }",
                    f'ssh_node() {{ echo "{probe}"; }}',
                    f"image_download_kb() {{ echo {download_kb}; }}",
                    _assignment("SANDBOX_ES_LOW_WATERMARK_PCT"),
                    _assignment("SANDBOX_DISK_PROBE"),
                    _function("human_kb"),
                    _function("preflight_sandbox_disk"),
                    "preflight_sandbox_disk",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin"},
    )


def test_a_disk_the_pull_would_take_past_the_watermark_is_refused_with_its_numbers(tmp_path):
    total = 100 * _GIB_KB
    # 80 GiB used; the prune frees 2 GiB of images and 1 GiB of cache; the new image adds 8 GiB.
    probe = f"{total} {20 * _GIB_KB} {2 * 1024**3} 1.073741824GB"
    done = _disk(tmp_path, "patch", probe, download_kb=8 * _GIB_KB)
    assert done.returncode == 1
    assert "sandbox disk: sandbox-vm would be about 85% used after the deploy" in done.stderr
    assert "plus 8.0 GiB of the new demo image" in done.stderr
    assert "Free 0.1 GiB more" in done.stderr


def test_a_disk_the_prune_brings_under_the_watermark_passes(tmp_path):
    total = 100 * _GIB_KB
    probe = f"{total} {10 * _GIB_KB} {12 * 1024**3} 0B"
    done = _disk(tmp_path, "patch", probe, download_kb=5 * _GIB_KB)
    assert done.returncode == 0, done.stderr
    assert "about 83% used" in done.stdout


def test_an_arm_that_pulls_no_image_counts_none(tmp_path):
    total = 100 * _GIB_KB
    probe = f"{total} {16 * _GIB_KB} 0 0B"
    done = _disk(tmp_path, "cfg", probe, download_kb=50 * _GIB_KB)
    assert done.returncode == 0, done.stderr
    assert "about 84% used" in done.stdout


def test_a_new_image_already_on_the_vm_downloads_nothing(tmp_path):
    total = 100 * _GIB_KB
    probe = f"{total} {16 * _GIB_KB} 0 0B present"
    done = _disk(tmp_path, "patch", probe, download_kb=50 * _GIB_KB)
    assert done.returncode == 0, done.stderr


def test_a_disk_answer_that_is_not_one_is_refused(tmp_path):
    done = _disk(tmp_path, "patch", "permission denied")
    assert done.returncode == 1
    assert "answered 'permission denied', not its disk" in done.stderr


_FAKE_DOCKER = f"""#!/bin/bash
case "$1" in
  info) echo /var/lib/docker ;;
  ps) printf 'c1\\nc2\\n' ;;
  inspect)
    shift
    if [ "$1" = -f ]; then shift 2; fi
    for c in "$@"; do
      case "$c" in
        c1|compose-provisa-sandbox-1) echo sha256:tier ;;
        c2) echo sha256:stopped ;;
      esac
    done ;;
  image)
    case "$*" in
      *"{_DEMO_REPO}:new"*) [ -n "$NEW_PRESENT" ] || exit 1; [ "$3" != -f ] || echo sha256:new ;;
      *sha256:old*) echo 1000000000 ;;
      *sha256:tier*) echo 3000000000 ;;
      *sha256:dangling*) echo 500000000 ;;
      *) echo "unexpected image $*" >&2; exit 9 ;;
    esac ;;
  images)
    case "$*" in
      *dangling=true*) echo sha256:dangling ;;
      *)
        printf '%s\\n' 'sha256:old|{_DEMO_REPO}:old|sha256:d1' \\
          'sha256:tier|{_DEMO_REPO}:tier|sha256:d2' \\
          'sha256:stopped|{_DEMO_REPO}:stopped|sha256:d3' \\
          'sha256:local|{_DEMO_REPO}:built|<none>' ;;
    esac ;;
  system) printf 'Images=20GB\\nBuild Cache=1.5GB\\n' ;;
  *) echo "unexpected docker $*" >&2; exit 9 ;;
esac
"""


@pytest.mark.parametrize(
    ("replaces", "present", "want"),
    [
        # The previous demo image, the dangling one and, replaced, the tier's own.
        ("1", "", "4500000000 1.5GB"),
        ("", "", "1500000000 1.5GB"),
        ("1", "1", "4500000000 1.5GB present"),
    ],
)
def test_the_disk_probe_counts_what_the_prune_removes(tmp_path, replaces, present, want):
    df = "#!/bin/bash\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\necho '/dev/sda1 1000 600 400 60% /'\n"
    bin_dir = _bin(tmp_path, {"docker": _FAKE_DOCKER, "df": df})
    probe = _assignment("SANDBOX_DISK_PROBE").split("=", 1)[1][1:-1]
    done = subprocess.run(
        ["bash", "-c", probe, "probe", _DEMO_REPO, f"{_DEMO_REPO}:new", replaces],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "NEW_PRESENT": present},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"1000 400 {want}"


def test_the_download_is_the_vms_architectures_layers(tmp_path):
    manifest = (
        '[{"Descriptor": {"platform": {"architecture": "arm64"}},'
        ' "SchemaV2Manifest": {"layers": [{"size": 999999999}]}},'
        ' {"Descriptor": {"platform": {"architecture": "amd64"}},'
        ' "SchemaV2Manifest": {"layers": [{"size": 2048}, {"size": 1024}]}}]'
    )
    bin_dir = _bin(tmp_path, {"python3": f'#!/bin/bash\nexec {sys.executable} "$@"\n'})
    done = subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    "SANDBOX_NODE=sandbox-vm",
                    'ssh_node() { case "$1" in uname*) echo x86_64 ;; *) echo "$MANIFEST" ;; esac; }',
                    _function("image_download_kb"),
                    "image_download_kb img",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "MANIFEST": manifest},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "3"


def _schema_check(tmp_path: Path, answer: str) -> subprocess.CompletedProcess:
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    # A wrapper, not a link: a link to a virtualenv's interpreter is not in the virtualenv.
    (repo / ".venv" / "bin" / "python").write_text(f'#!/bin/bash\nexec {sys.executable} "$@"\n')
    (repo / ".venv" / "bin" / "python").chmod(0o755)
    (repo / "scripts").symlink_to(_REPO / "scripts")
    (repo / "provisa").symlink_to(_REPO / "provisa")
    stage = tmp_path / "stage"
    stage.mkdir()
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    f"REPO={repo} STAGE={stage} NODE=coordinator",
                    'run_sql() { cp "$1" "$STAGE/sent.sql"; printf "%s\\n" "$ANSWER"; }',
                    _assignment("SCHEMA_MISMATCH_PREFIX"),
                    _assignment("SCHEMA_CHECK_PREFIX"),
                    _function("preflight_schema_types"),
                    f"preflight_schema_types {repo}/provisa/core/schema.sql",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        env={
            "PATH": "/usr/bin:/bin",
            "ANSWER": answer,
            "PYTHONPATH": str(_REPO),
            # The script lays schema.sql out on a throwaway embedded PostgreSQL of this account's.
            "HOME": os.environ["HOME"],
        },
    )


def test_each_org_column_not_of_schema_sqls_type_is_named_with_its_views(tmp_path):
    row = (
        "schema mismatch: org_acme.model_names.table_id is integer, schema.sql says bigint;"
        " views on it: org_acme.v1, org_acme.v2"
    )
    done = _schema_check(tmp_path, f"Tuples only is on.\n{row}")
    assert done.returncode == 1
    assert row in done.stderr
    assert "1 org schema column(s) above are not of schema.sql's type" in done.stderr
    assert "The deploy alters no database" in done.stderr
    sent = (tmp_path / "stage" / "sent.sql").read_text()
    assert (
        "BEGIN TRANSACTION READ ONLY;" in sent and "('model_names', 'table_id', 'bigint')" in sent
    )


def test_org_schemas_of_schema_sqls_types_pass(tmp_path):
    done = _schema_check(tmp_path, "")
    assert done.returncode == 0, done.stderr
    assert "every org schema's columns have schema.sql's types" in done.stdout
    assert "every org schema's and public's CHECK constraints are schema.sql's" in done.stdout
    # The checks are compared in the same read-only script: 521's citer_kind check among them.
    sent = (tmp_path / "stage" / "sent.sql").read_text()
    assert "'reference_citations_citer_kind_check'" in sent
    assert sent.index("BEGIN TRANSACTION READ ONLY;") < sent.index("check mismatch: ")
    assert sent.rstrip().endswith("COMMIT;")


def test_each_check_not_schema_sqls_is_named_with_the_statement_that_brings_it_there(tmp_path):
    # 521: the live control DB's citer_kind check had no 'term'.
    row = (
        "check mismatch: org_default.reference_citations: reference_citations_citer_kind_check is"
        " CHECK ((citer_kind = ANY (ARRAY['tag'::text]))), schema.sql has"
        " CHECK ((citer_kind = ANY (ARRAY['tag'::text, 'term'::text]))); to bring it to"
        " schema.sql: ALTER TABLE org_default.reference_citations DROP CONSTRAINT"
        " reference_citations_citer_kind_check, ADD CONSTRAINT reference_citations_citer_kind_check"
        " CHECK ((citer_kind = ANY (ARRAY['tag'::text, 'term'::text])));"
    )
    done = _schema_check(tmp_path, row)
    assert done.returncode == 1
    assert row in done.stderr
    assert "1 CHECK constraint(s) above are not schema.sql's" in done.stderr
    assert "The deploy alters no database: run each statement named" in done.stderr
    # The columns passed: only the checks refuse.
    assert "every org schema's columns have schema.sql's types" in done.stdout


def test_the_bash_prefix_is_the_scripts():
    from scripts.deploy_schema_types import CHECK_PREFIX, MISMATCH_PREFIX

    assert _assignment("SCHEMA_MISMATCH_PREFIX") == f'SCHEMA_MISMATCH_PREFIX="{MISMATCH_PREFIX}"'
    assert _assignment("SCHEMA_CHECK_PREFIX") == f'SCHEMA_CHECK_PREFIX="{CHECK_PREFIX}"'


# ---- transient remote errors ----

_FLAKY_GCLOUD = r"""#!/bin/bash
n=$(cat "$COUNT"); echo $((n + 1)) > "$COUNT"
if [ "$n" -lt "$FAILS" ]; then printf '%b\n' "$ERR" >&2; exit "$RC"; fi
echo answered
"""


def _remote(
    tmp_path: Path, call: str, *, fails: int, err: str, rc: int, attempts: int = 4
) -> tuple[subprocess.CompletedProcess, int]:
    bin_dir = _bin(tmp_path, {"gcloud": _FLAKY_GCLOUD})
    count = tmp_path / "count"
    count.write_text("0")
    done = subprocess.run(
        ["bash", "-c", f"set -euo pipefail; REPO={_REPO}; . {_LIB}; sleep() {{ :; }}; {call}"],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "COUNT": str(count),
            "FAILS": str(fails),
            "ERR": err,
            "RC": str(rc),
            "REMOTE_ATTEMPTS": str(attempts),
            "NODE": "n",
            "ZONE": "z",
            "PROJECT": "p",
        },
    )
    return done, int(count.read_text())


_IAP = "ERROR: (gcloud.compute.start-iap-tunnel) Error while connecting [4003: 'failed to connect to backend']."
_READ_TIMEOUT = "ERROR: gcloud crashed (ReadTimeout): HTTPSConnectionPool(host='compute.googleapis.com'): Read timed out."


@pytest.mark.parametrize("err", [_IAP, "kex_exchange_identification: Connection closed by remote"])
def test_an_ssh_that_never_connected_is_retried_with_its_attempts_printed(tmp_path, err):
    done, calls = _remote(tmp_path, "ssh_node true", fails=2, err=err, rc=255)
    assert done.returncode == 0, done.stderr
    assert calls == 3
    assert done.stdout.strip() == "answered"
    assert "remote: ssh n: attempt 1 of 4 failed (exit 255" in done.stderr
    assert "remote: ssh n: attempt 2 of 4 failed (exit 255" in done.stderr


def test_a_gcloud_read_timeout_is_retried(tmp_path):
    done, calls = _remote(tmp_path, "scp_node /a /b", fails=1, err=_READ_TIMEOUT, rc=1)
    assert done.returncode == 0, done.stderr
    assert calls == 2
    assert "remote: scp to n: attempt 1 of 4 failed (exit 1" in done.stderr


def test_the_retries_are_bounded_and_the_last_is_printed(tmp_path):
    done, calls = _remote(tmp_path, "ssh_node true", fails=99, err=_IAP, rc=255, attempts=3)
    assert done.returncode == 255
    assert calls == 3
    assert "remote: ssh n: attempt 3 of 3 failed (exit 255); giving up" in done.stderr


@pytest.mark.parametrize(
    ("err", "rc"),
    [
        # The session dropped part way: the command may have run.
        ("client_loop: send disconnect: Broken pipe", 255),
        ("Connection to n closed by remote host.", 255),
        # The command's own failure.
        ("tar: Error opening archive", 2),
    ],
)
def test_a_failure_that_may_have_run_the_command_is_not_retried(tmp_path, err, rc):
    done, calls = _remote(tmp_path, "ssh_node true", fails=1, err=err, rc=rc)
    assert done.returncode == rc
    assert calls == 1
    assert "remote:" not in done.stderr


def test_set_node_env_sends_its_value_again_on_each_attempt(tmp_path):
    gcloud = (
        '#!/bin/bash\nn=$(cat "$COUNT"); echo $((n + 1)) > "$COUNT"\n'
        'cat >> "$SEEN"\n'
        f'if [ "$n" = 0 ]; then echo "{_IAP}" >&2; exit 255; fi\n'
    )
    bin_dir = _bin(tmp_path, {"gcloud": gcloud})
    (tmp_path / "count").write_text("0")
    seen = tmp_path / "seen"
    done = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; REPO={_REPO}; . {_LIB}; sleep() {{ :; }}; set_node_env K secret-v",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "COUNT": str(tmp_path / "count"),
            "SEEN": str(seen),
        },
    )
    assert done.returncode == 0, done.stderr
    assert seen.read_text() == "K=secret-v\nK=secret-v\n"
    assert "secret-v" not in done.stderr + done.stdout


def test_the_wake_prints_each_failed_ssh_attempt(tmp_path):
    from tests.unit.test_deploy_cloud_wake_hold import _wake

    done, log = _wake(tmp_path, ["RUNNING"], [255, 255, 0])
    assert done.returncode == 0, done.stderr
    # Each attempt is one ssh: the wake's loop is the probe's retry.
    assert log.count("compute ssh n") == 3
    assert (
        "wake: n ssh attempt 1 of 60 failed: ERROR: (gcloud.compute.start-iap-tunnel)"
        in done.stderr
    )
    assert "wake: n ssh attempt 2 of 60 failed" in done.stderr


def test_a_describe_that_timed_out_is_asked_again_not_read_as_no_vm(tmp_path):
    done, calls = _remote(
        tmp_path,
        "SANDBOX_NODE=s; if sandbox_on_own_vm; then echo own; else echo none; fi",
        fails=1,
        err=_READ_TIMEOUT,
        rc=1,
    )
    assert done.returncode == 0, done.stderr
    assert calls == 2
    assert done.stdout.strip() == "own"
    assert "remote: describe s: attempt 1 of 4 failed" in done.stderr


def test_a_vm_that_does_not_exist_is_no_sandbox_vm(tmp_path):
    done, _ = _remote(
        tmp_path,
        "SANDBOX_NODE=s; if sandbox_on_own_vm; then echo own; else echo none; fi",
        fails=1,
        err="ERROR: (gcloud.compute.instances.describe) Could not fetch resource:\\n - The resource 'projects/p/zones/z/instances/s' was not found",
        rc=1,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "none"


def test_a_describe_that_fails_otherwise_ends_the_deploy_by_name(tmp_path):
    done, _ = _remote(
        tmp_path,
        "SANDBOX_NODE=s; if sandbox_on_own_vm; then echo own; else echo none; fi",
        fails=1,
        err="ERROR: (gcloud.compute.instances.describe) permission denied",
        rc=1,
    )
    assert done.returncode == 1
    assert "cannot tell whether the sandbox VM s exists" in done.stderr
    assert done.stdout.strip() == ""


# ---- a release resumed at configured ----

_RELEASE_STAND_INS = (
    "convert_control_db",
    "wait_for_startup",
    "preflight_plugin",
    "push_engine_env",
    "push_commerce_env",
    "push_cp_compose",
    "open_private_site",
    "close_private_site",
    "verify",
    "verify_api",
    "verify_engine_namespace",
    "verify_engine",
    "verify_org_base",
    "verify_commerce",
    "release_start_demo_stores",
    "release_reset_demo_tier",
    "verify_sandbox_demos",
    "push_site_env",
    "verify_site_env",
    "check_plugin_mount",
)


def test_a_release_resumed_at_configured_mounts_the_plugin_before_it_verifies_commerce(tmp_path):
    """The 519 pair stopped at verify_commerce with PHASE=configured and its site values already
    right: its copied plugin was dropped by release_site_env's recreate. The resume configures
    nothing again, mounts the plugin, recreates the coordinator once and proves the mount, all
    before verify_commerce."""
    log = tmp_path / "log"
    log.write_text("")
    stand_ins = [f'{name}() {{ echo "{name} $NODE" >> "$LOG"; }}' for name in _RELEASE_STAND_INS]
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            *stand_ins,
            'push_plugin_mount() { echo "push_plugin_mount $NODE" >> "$LOG"; PLUGIN_MOUNT_CHANGED=1; }',
            'ssh_node() { echo "ssh $NODE $1" >> "$LOG"; }',
            "slot_address() { echo 10.128.0.9; }",
            _function("slot_coordinator_address"),
            _assignment("RELEASE_KEYS"),
            _assignment("RELEASE_PHASES"),
            f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
            "TAG=v0.1.0-alpha.519 SLOT=v0-1-0-alpha-519 OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY='' OBJ_COPY='' "
            "HAS_SANDBOX=1 PHASE=configured CUTOVER_AT='' TIER_RESET=''",
            "NODE=coord SANDBOX_NODE=sandbox SITE_CONNECT=''",
            _function("phase_index"),
            _function("phase_reached"),
            _function("release_set"),
            _function("release_configure"),
            _function("release_site_env"),
            _function("release_verify"),
            "release_configure",
            "release_site_env",
            "release_verify",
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
    calls = log.read_text().splitlines()
    # Nothing of the configure step runs again.
    for step in ("wait_for_startup", "preflight_plugin", "push_cp_compose", "push_engine_env"):
        assert not any(c.startswith(step) for c in calls), (step, calls)
    restarts = [c for c in calls if "systemctl restart provisa" in c]
    assert restarts == ["ssh coord sudo systemctl restart provisa"], calls
    assert (
        calls.index("push_plugin_mount coord")
        < calls.index(restarts[0])
        < calls.index("check_plugin_mount coord")
        < calls.index("verify_commerce coord")
    ), calls
    assert "PHASE=verified" in (tmp_path / "state").read_text()
