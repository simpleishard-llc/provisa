# Copyright (c) 2026 Kenneth Stott
# Canary: 04b08437-d8d4-44c2-a18f-51d860afea84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421 (amended 2026-12-31): the release under test has query engines of its own.

Both slots ran their shards in the one namespace provisa-engines, where a shard's provisa_admin
catalog follows the last server started: the live release's queries read the test copy, and the
tested one could write the live control database. Each slot now has its own engine namespace. The
test does not start while the two are one, the cost guard follows the slot that is live, and a
removed slot's namespace is deleted with it and read back.

A slot made before this has no namespace in the slots file: its engines are in provisa-engines.
"""

# Requirements: REQ-2421

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_TF = _REPO / "terraform" / "gcp-saas"
_TAG = "v0.1.0-alpha.526"
_SLOT = "v0-1-0-alpha-526"
_OLD = "v0-1-0-alpha-524"
_NAMESPACE = f"provisa-engines-{_SLOT}"
_ENGINE_RESOURCES = (
    "kubernetes_namespace.engines",
    "kubernetes_role.engine_operator",
    "kubernetes_role_binding.engine_operator",
    "kubernetes_role.engine_stopper",
    "kubernetes_role_binding.engine_stopper",
)
#: The slots file as the 524 release left it: no slot names a namespace.
_LIVE_524 = {
    "active_slot": _OLD,
    "coordinator_slots": {_OLD: {"provisa_version": "v0.1.0-alpha.524"}},
}


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="[^"]*"$', _source(), re.M)
    assert found is not None, f"no {name}="
    return found.group(0)


_FUNCTIONS = (
    "clock_time",
    "release_set",
    "phase_index",
    "phase_reached",
    "rollback_reached",
    "slots_json",
    "slot_coordinator",
    "slot_sandbox",
    "slot_coordinator_address",
    "slot_sandbox_address",
    "slot_namespace",
    "slot_actions",
    "engine_actions",
    "old_namespace_recorded",
)


def _run(
    tmp_path: Path,
    call: str,
    *functions: str,
    slots: dict | None = None,
    setup: str = "",
    **state: str,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``call`` with ``functions`` as the scripts write them, a release of _TAG over 524 recorded."""
    log = tmp_path / "log"
    log.write_text("")
    (tmp_path / "slots.json").write_text(json.dumps(_LIVE_524 if slots is None else slots))
    record = {
        "TAG": _TAG,
        "SLOT": _SLOT,
        "OLD_SLOT": _OLD,
        "OLD_NAMESPACE": "provisa-engines",
        "CTL_COPY": "ctl-copy",
        "OBJ_COPY": "obj-copy",
        "HAS_SANDBOX": "",
        "PHASE": "",
        "CUTOVER_AT": "0",
        "TIER_RESET": "",
        **state,
    }
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f'SLOTS_FILE="{tmp_path}/slots.json" STAGE="{tmp_path}" ZONE=us-central1-a PROJECT=p',
            f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state" TF_MODULE_DIR=/module',
            "CONTROL_DB_DISK=ctl OBJECT_STORE_DISK=obj ROLLBACK_WINDOW_SECONDS=7200",
            "API_CONTAINER=compose-provisa-1 SITE=x NODE=provisa-saas-coordinator-" + _SLOT,
            *(_assignment(n) for n in ("RELEASE_KEYS", "RELEASE_PHASES", "ROLLBACK_PHASES")),
            'SLOT_RESOURCES="a.b"',
            *(f"{k}='{v}'" for k, v in record.items()),
            *(_function(name) for name in (*_FUNCTIONS, *functions)),
            setup,
            call,
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin", "LOG": str(log)},
    )
    return done, log.read_text().splitlines()


def _stand_ins(*names: str) -> str:
    return "\n".join(f'{name}() {{ echo "{name} $*" >> "$LOG"; }}' for name in names)


def _slots(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "slots.json").read_text())["coordinator_slots"]


# ---- the slots file ----


def test_a_new_slot_names_its_own_namespace_and_keeps_it_once_it_is_live(tmp_path):
    done, _ = _run(
        tmp_path,
        f'slots_json add {_SLOT} {_TAG} ctl obj "$(slot_namespace {_SLOT})"\n'
        f"slots_json activate {_SLOT}\nslots_json remove {_OLD}\nslots_json namespace {_SLOT}",
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{_NAMESPACE}\n"
    # Dropped at the activation, the live slot would be planned in provisa-engines.
    assert _slots(tmp_path) == {_SLOT: {"provisa_version": _TAG, "engine_namespace": _NAMESPACE}}
    # A Kubernetes namespace is a DNS label.
    assert re.fullmatch(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?", _NAMESPACE)


def test_a_slot_made_before_the_field_has_its_engines_where_they_run(tmp_path):
    done, _ = _run(tmp_path, f"slots_json namespace {_OLD}")
    assert done.stdout == "provisa-engines\n", done.stderr
    done, _ = _run(tmp_path, "slots_json namespace nosuch")
    assert done.returncode != 0 and "no slot nosuch" in done.stderr


# ---- the refusals ----


def _answers(**namespaces: str) -> str:
    """ssh_node as each coordinator's API container would answer for its namespace."""
    cases = " ".join(
        f"*{slot.replace('_', '-')}) echo PROVISA_ENGINE_NAMESPACE={namespace} ;;"
        for slot, namespace in namespaces.items()
    )
    return f'ssh_node() {{ case "$NODE" in {cases} *) return 9 ;; esac; }}'


_APART = ("engine_namespace_on", "release_engines_apart")


def test_a_release_whose_namespace_is_the_live_ones_is_refused(tmp_path):
    done, _ = _run(
        tmp_path,
        f"release_engines_apart provisa-saas-coordinator-{_OLD}",
        *_APART,
        setup=_answers(**{"524": _NAMESPACE}),
    )
    assert done.returncode == 1
    assert _NAMESPACE in done.stderr and "nothing was created" in done.stderr


def test_a_record_that_names_another_namespace_than_the_live_one_is_refused(tmp_path):
    """The finish deletes the recorded one."""
    done, _ = _run(
        tmp_path,
        f"release_engines_apart provisa-saas-coordinator-{_OLD}",
        *_APART,
        setup=_answers(**{"524": "provisa-engines-other"}),
    )
    assert done.returncode == 1
    assert "provisa-engines-other" in done.stderr and "nothing was created" in done.stderr


@pytest.mark.parametrize("answer", ["ssh_node() { return 9; }", "ssh_node() { :; }"])
def test_a_live_coordinator_that_does_not_say_its_namespace_is_refused(tmp_path, answer):
    done, _ = _run(
        tmp_path, f"release_engines_apart provisa-saas-coordinator-{_OLD}", *_APART, setup=answer
    )
    assert done.returncode == 1, done.stdout


def test_a_release_with_engines_of_its_own_goes_on(tmp_path):
    done, _ = _run(
        tmp_path,
        f"release_engines_apart provisa-saas-coordinator-{_OLD}",
        *_APART,
        setup=_answers(**{"524": "provisa-engines"}),
    )
    assert done.returncode == 0, done.stderr


def test_the_release_arm_asks_before_it_creates_anything():
    arm = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = arm[arm.index("\n  release)\n") :]
    asked = arm.index(
        'phase_reached created || release_engines_apart "$(slot_coordinator "$OLD_SLOT")"'
    )
    assert arm.index('wake_and_hold "$(slot_coordinator "$OLD_SLOT")"') < asked
    assert asked < arm.index("release_create;")


@pytest.mark.parametrize(
    ("running", "refused"), [(_NAMESPACE, False), ("provisa-engines", True), ("", True)]
)
def test_the_test_starts_only_on_a_pair_that_runs_in_its_own_namespace(tmp_path, running, refused):
    """The compose file falls to provisa-engines when the node was given none, so the value is
    compared, not only asked for."""
    done, log = _run(
        tmp_path,
        "release_verify",
        "engine_namespace_on",
        "verify_engine_namespace",
        "release_verify",
        PHASE="configured",
        setup="SITE_CONNECT=open\n"
        + _stand_ins(
            "close_private_site",
            "verify",
            "verify_api",
            "verify_engine",
            "verify_org_base",
            "verify_commerce",
        )
        + "\n"
        + _answers(**{"526": running}),
    )
    assert (done.returncode != 0) is refused, done.stderr
    assert bool(log) is not refused, log
    if refused:
        assert _NAMESPACE in done.stderr


def test_a_tag_whose_module_gives_no_slot_a_namespace_is_refused(tmp_path):
    """terraform drops a field the tag's variable does not declare, without a word: the slot would
    be made in the live namespace."""
    module = tmp_path / "module"
    module.mkdir()
    for text, wanted in (
        ("provisa_version = optional(string)\n", 1),
        ("    engine_namespace  = optional(string)\n", 0),
    ):
        (module / "variables.tf").write_text(text)
        done, _ = _run(
            tmp_path,
            f'TF_MODULE_DIR="{module}" RELEASE_TAG={_TAG}\nrelease_module_has_slot_engines',
            "release_module_has_slot_engines",
        )
        assert done.returncode == wanted, done.stderr
    assert "release_module_has_slot_engines || ok=1" in _function("release_terraform_ready")


# ---- created and deleted with the slot ----


def test_the_slot_is_created_with_its_namespace_and_only_that_one(tmp_path):
    done, log = _run(
        tmp_path, "release_create", "release_create", setup=_stand_ins("release_apply")
    )
    assert done.returncode == 0, done.stderr
    assert _slots(tmp_path)[_SLOT]["engine_namespace"] == _NAMESPACE
    allowed = log[0].removeprefix("release_apply ").rsplit(" a.b", 1)[0]
    for resource in _ENGINE_RESOURCES:
        assert re.search(allowed, f'{resource}["{_NAMESPACE}"] create'), (resource, allowed)
        for other in (
            f'{resource}["provisa-engines"] create',
            f'{resource}["{_NAMESPACE}"] delete',
        ):
            assert not re.search(allowed, other), (other, allowed)
    assert re.search(allowed, f'google_compute_instance.coordinator["{_SLOT}"] create')
    # Targeted whole: terraform refuses a target that leaves out a resource instance it moves.
    assert set(_ENGINE_RESOURCES) <= set(re.sub(r"\\\n", " ", _slot_resources()).split())


def _slot_resources() -> str:
    found = re.search(r'^SLOT_RESOURCES="([^"]*)"$', _source(), re.M)
    assert found is not None
    return found.group(1)


_TWO = {
    "active_slot": _SLOT,
    "coordinator_slots": {
        **_LIVE_524["coordinator_slots"],  # type: ignore[dict-item]
        _SLOT: {"provisa_version": _TAG, "engine_namespace": _NAMESPACE},
    },
}


def _finish(tmp_path: Path, *, slots: dict, phase: str, keep: str, extra: str = "", **state: str):
    return _run(
        tmp_path,
        "release_finish",
        "test_copy_snapshot",
        "release_finish",
        slots=slots,
        PHASE=phase,
        CUTOVER_AT=str(int(time.time()) - 9000),
        **{"CTL_COPY": "ctl-test-1", "OBJ_COPY": "obj-test-1", **state},
        setup="\n".join(
            [
                f"disk_user() {{ echo provisa-saas-coordinator-{keep}; }}",
                "release_module() { :; }\nrelease_variables_set() { :; }",
                _stand_ins(
                    "release_apply", "require_gone", "delete_test_copy", "require_namespace_gone"
                ),
                extra,
            ]
        ),
    )


@pytest.mark.parametrize(
    ("phase", "active", "namespace"),
    [("recorded", _SLOT, "provisa-engines"), ("rolled-back", _OLD, _NAMESPACE)],
    ids=["after-the-window", "after-a-rollback"],
)
def test_a_removed_slots_namespace_is_deleted_with_it_and_read_back(
    tmp_path, phase, active, namespace
):
    done, log = _finish(tmp_path, slots={**_TWO, "active_slot": active}, phase=phase, keep=active)
    assert done.returncode == 0, done.stderr
    apply = log[0]
    for resource in _ENGINE_RESOURCES:
        # Whole: a release ended before its create has not applied the moves, and terraform refuses
        # a target that leaves out an instance it moves.
        assert f" {resource} " in f"{apply} ", resource
    allowed = apply.removeprefix("release_apply ").split(" google_compute_address", 1)[0]
    assert re.search(allowed, f'kubernetes_namespace.engines["{namespace}"] delete')
    kept = _NAMESPACE if namespace == "provisa-engines" else "provisa-engines"
    assert not re.search(allowed, f'kubernetes_namespace.engines["{kept}"] delete')
    assert f"require_namespace_gone {namespace}" in log
    assert "PHASE=finished" in (tmp_path / "state").read_text()


def test_a_finish_run_again_after_the_slot_left_the_file_still_deletes_its_namespace(tmp_path):
    done, log = _finish(
        tmp_path,
        slots=_TWO,
        phase="recorded",
        keep=_SLOT,
        extra="release_apply() { return 7; }",
    )
    assert done.returncode == 7
    left = json.loads((tmp_path / "slots.json").read_text())
    assert set(left["coordinator_slots"]) == {_SLOT}
    done, log = _finish(tmp_path, slots=left, phase="recorded", keep=_SLOT)
    assert done.returncode == 0, done.stderr
    assert "require_namespace_gone provisa-engines" in log


@pytest.mark.parametrize("old", ["", _NAMESPACE], ids=["unrecorded", "the-one-that-stays"])
def test_no_namespace_is_deleted_that_is_unnamed_or_the_live_ones(tmp_path, old):
    done, log = _finish(tmp_path, slots=_TWO, phase="recorded", keep=_SLOT, OLD_NAMESPACE=old)
    assert done.returncode == 1
    assert "nothing deleted" in done.stderr
    assert log == [] and set(_slots(tmp_path)) == {_OLD, _SLOT}


# ---- the engine cluster's own answer ----


def _cluster(tmp_path: Path, *codes: str, body: str = "{}") -> str:
    """gcloud and curl stood in for: curl answers each of ``codes`` in turn, the last one on."""
    (tmp_path / "codes").write_text("\n".join(codes) + "\n")
    (tmp_path / "body").write_text(body)
    return f"""
remote_retry() {{ shift; "$@"; }}
sleep() {{ echo "sleep" >> "$LOG"; }}
gcloud() {{ case "$*" in *print-access-token*) echo sekret ;; *) printf '10.1.1.1\\tQ0E=\\n' ;; esac; }}
curl() {{
  cat > "{tmp_path}/curl-config"
  echo "curl $*" >> "$LOG"
  local out="" code
  while [ "$#" -gt 0 ]; do [ "$1" != -o ] || out="$2"; shift; done
  code="$(head -n 1 "{tmp_path}/codes")"
  [ "$(wc -l < "{tmp_path}/codes")" -le 1 ] || sed -i.bak 1d "{tmp_path}/codes"
  cat "{tmp_path}/body" > "$out"
  printf %s "$code"
}}
"""


@pytest.mark.parametrize(
    ("codes", "gone"),
    [(("404",), True), (("200", "200", "404"), True), (("403",), False), (("200",), False)],
    ids=["gone", "terminating-then-gone", "no-answer", "still-there"],
)
def test_only_a_not_found_says_the_namespace_is_gone(tmp_path, codes, gone):
    done, log = _run(
        tmp_path,
        f"require_namespace_gone {_NAMESPACE}",
        "engine_api",
        "require_namespace_gone",
        setup=_cluster(tmp_path, *codes),
    )
    assert (done.returncode == 0) is gone, done.stderr
    assert f"https://10.1.1.1/api/v1/namespaces/{_NAMESPACE}" in log[0]
    # The operator's token is in no argument and no output.
    assert "sekret" not in "\n".join(log) + done.stdout + done.stderr
    assert "sekret" in (tmp_path / "curl-config").read_text()
    if codes == ("403",):
        assert "sleep" not in log


def test_a_stopped_slots_engines_still_up_are_scaled_to_zero(tmp_path):
    items = [
        {"metadata": {"name": "trino-shared-1"}, "spec": {"replicas": 1}},
        {"metadata": {"name": "trino-org-a"}, "spec": {"replicas": 0}},
    ]
    done, log = _run(
        tmp_path,
        "stop_slot_engines provisa-engines",
        "engine_api",
        "stop_slot_engines",
        setup=_cluster(tmp_path, "200", body=json.dumps({"items": items})),
    )
    assert done.returncode == 0, done.stderr
    patched = [line for line in log if "-X PATCH" in line]
    assert len(patched) == 1
    assert "/namespaces/provisa-engines/deployments/trino-shared-1/scale" in patched[0]
    done, _ = _run(
        tmp_path,
        "stop_slot_engines provisa-engines",
        "engine_api",
        "stop_slot_engines",
        setup=_cluster(tmp_path, "500"),
    )
    assert done.returncode == 1


# ---- the cost guard follows the live slot ----


def test_the_switch_moves_the_cost_guard_to_the_slots_engines(tmp_path):
    switch = subprocess.run(
        ["bash", "-c", _function("front_door_switch_script") + "\nfront_door_switch_script"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    door = {"instance": "a", "backend_host": "h", "sandbox_instance": ""}
    guard = {"coordinator": "a", "engine_namespace": "provisa-engines", "daily_max_hours": {"a": 8}}
    (tmp_path / "door").write_text(json.dumps(door))
    (tmp_path / "guard").write_text(json.dumps(guard))
    files = [str(tmp_path / "door"), str(tmp_path / "guard")]
    subprocess.run(
        ["python3", "-", *files, "b", "h2", "", _NAMESPACE], input=switch, text=True, check=True
    )
    assert json.loads((tmp_path / "guard").read_text()) == {
        "coordinator": "b",
        "engine_namespace": _NAMESPACE,
        "daily_max_hours": {"b": 8},
    }


@pytest.mark.parametrize(
    ("step", "phase", "namespace"),
    [
        ("release_cutover", "verified", _NAMESPACE),
        ("release_rollback", "recorded", "provisa-engines"),
    ],
)
def test_the_cutover_and_the_rollback_each_switch_to_their_slots_engines(
    tmp_path, step, phase, namespace
):
    done, log = _run(
        tmp_path,
        step,
        step,
        slots=_TWO,
        PHASE=phase,
        setup="slot_address() { echo 10.0.0.9; }\n"
        + _stand_ins(
            "release_awake",
            "close_private_site",
            "open_private_site",
            "front_door_close",
            "front_door_switch",
            "coordinator_disks_cutover",
            "coordinator_disks_back",
            "wake_vm",
            "wake_and_hold",
            "verify",
            "verify_api",
            "release_module",
            "release_variables_set",
            "release_apply",
            "stop_slot_engines",
            "give_live_credentials",
        ),
    )
    assert done.returncode == 0, done.stderr
    (switch,) = [line for line in log if line.startswith("front_door_switch ")]
    assert switch.endswith(f" {namespace}"), switch
    if step == "release_rollback":
        # The guard no longer watches the pair that stopped.
        assert f"stop_slot_engines {_NAMESPACE}" in log


_LIVE_STEPS = (
    "wake_and_hold",
    "verify",
    "verify_api",
    "verify_live_credentials",
    "stop_slot_engines",
)


def test_the_old_slots_engines_are_stopped_once_the_guard_has_left_them(tmp_path):
    done, log = _run(
        tmp_path,
        "release_verify_live",
        "release_verify_live",
        slots=_TWO,
        PHASE="switched",
        setup=_stand_ins(*_LIVE_STEPS),
    )
    assert done.returncode == 0, done.stderr
    # Before a verify that can stop the release with them running.
    assert log[0] == "stop_slot_engines provisa-engines"
    assert "verify_live_credentials " in log
    assert "PHASE=live" in (tmp_path / "state").read_text()


@pytest.mark.parametrize("phase", ["created", "configured", "verified"])
def test_a_release_ended_before_its_cutover_leaves_no_engine_running(tmp_path, phase):
    done, log = _run(
        tmp_path,
        "release_rollback",
        "release_rollback",
        slots=_TWO,
        PHASE=phase,
        setup=_stand_ins("stop_slot_engines"),
    )
    assert done.returncode == 0, done.stderr
    assert log == [f"stop_slot_engines {_NAMESPACE}"]


# ---- what a pair on copies is not given: the keys that reach people and customers ----


def test_a_pair_under_test_is_not_given_the_stripe_secret_keys(tmp_path):
    """Its copy names the live customers, and its jobs bill them."""
    (tmp_path / "env").write_text(
        "STRIPE_MODE=live\nSTRIPE_SECRET_KEY=sk-1\nSTRIPE_PUBLISHABLE_KEY=pk-1\n"
    )
    setup = f"""
REPO_ENV="{tmp_path}/env" COMMERCE_KEYS=STRIPE_MODE
COMMERCE_CREDENTIAL_KEYS="STRIPE_SECRET_KEY STRIPE_PUBLISHABLE_KEY"
{_assignment("STRIPE_SECRETS")}
ssh_node() {{ :; }}
set_node_env() {{ echo "set $NODE $1" >> "$LOG"; }}
request_recreate() {{ :; }}"""
    functions = ("repo_env_value", "plan_commerce_env", "push_commerce_env")
    done, log = _run(
        tmp_path, 'COMMERCE_HOLD="$STRIPE_SECRETS"; push_commerce_env', *functions, setup=setup
    )
    assert done.returncode == 0, done.stderr
    assert [line.split()[-1] for line in log] == ["STRIPE_MODE", "STRIPE_PUBLISHABLE_KEY"]
    # Any other deploy gives it.
    done, log = _run(tmp_path, "push_commerce_env", *functions, setup=setup)
    assert done.returncode == 0, done.stderr
    assert "STRIPE_SECRET_KEY" in [line.split()[-1] for line in log]
    assert 'COMMERCE_HOLD="$STRIPE_SECRETS"' in _function("release_configure")


def test_a_slot_on_test_copies_is_not_given_the_mail_key():
    assert (
        'slot_email_api_key = { for k, s in local.slots : k => s.control_db_disk == null ? var.email_api_key : "" }'
        in _tf("slots.tf")
    )
    assert "export PROVISA_EMAIL_API_KEY='${local.slot_email_api_key[k]}'" in _tf("main.tf")


@pytest.mark.parametrize("sandbox", ["", "1"])
def test_the_cutover_gives_them_before_the_front_door_closes(tmp_path, sandbox):
    (tmp_path / "env").write_text("STRIPE_SECRET_KEY=sk-1\n")
    done, log = _run(
        tmp_path,
        "give_live_credentials",
        "repo_env_value",
        "give_live_credentials",
        HAS_SANDBOX=sandbox,
        setup=f"""REPO_ENV="{tmp_path}/env" SANDBOX_NODE=sandbox
{_assignment("STRIPE_SECRETS")}
mail_key() {{ echo mk-1; }}
set_node_env() {{ echo "set $NODE $1 $2" >> "$LOG"; }}""",
    )
    assert done.returncode == 0, done.stderr
    coordinator = f"provisa-saas-coordinator-{_SLOT}"
    mailers = [coordinator, *(["sandbox"] if sandbox else [])]
    assert log == [
        *(f"set {node} PROVISA_EMAIL_API_KEY mk-1" for node in mailers),
        f"set {coordinator} STRIPE_SECRET_KEY sk-1",
    ]
    # By name only.
    assert "mk-1" not in done.stdout + done.stderr and "sk-1" not in done.stdout + done.stderr
    cutover = _function("release_cutover")
    given = cutover.index("phase_reached closed || give_live_credentials")
    assert given < cutover.index("front_door_close")


def test_a_live_pair_without_the_mail_key_stops_the_release(tmp_path):
    for answer, code in (("echo 1", 0), ("return 1", 1)):
        done, _ = _run(
            tmp_path,
            "verify_live_credentials",
            "verify_live_credentials",
            setup=f"ssh_node() {{ {answer}; }}\n"
            + _stand_ins("stage_commerce_compose", "preflight_commerce"),
        )
        assert done.returncode == code, done.stderr
    assert "has no PROVISA_EMAIL_API_KEY" in done.stderr


# ---- terraform ----


def _tf(name: str) -> str:
    return (_TF / name).read_text()


def _block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 3]


@pytest.mark.parametrize("resource", _ENGINE_RESOURCES)
def test_each_engine_resource_is_one_per_namespace_and_the_present_one_stays(resource):
    kind, name = resource.split(".")
    block = _block(_tf("gke.tf"), f'resource "{kind}" "{name}"')
    assert re.search(r"^  for_each = local\.engine_namespaces$", block, re.M), block
    assert f'moved {{\n  from = {resource}\n  to   = {resource}["provisa-engines"]\n}}' in _tf(
        "slots.tf"
    )
    if kind != "kubernetes_namespace":
        assert "kubernetes_namespace.engines[each.key].metadata[0].name" in block


def test_a_slots_servers_are_given_their_own_slots_namespace():
    slots, main = _tf("slots.tf"), _tf("main.tf")
    assert 's.engine_namespace == null ? "provisa-engines" : s.engine_namespace' in slots
    assert "engine_namespaces     = toset(values(local.slot_engine_namespace))" in slots
    of_slot = "kubernetes_namespace.engines[local.slot_engine_namespace[k]].metadata[0].name"
    assert f'export PROVISA_ENGINE_NAMESPACE="${{{of_slot}}}"' in main
    assert (
        "engine_namespace = kubernetes_namespace.engines"
        "[local.slot_engine_namespace[var.active_slot]].metadata[0].name" in main
    )
    assert re.search(r"^\s+engine_namespace\s+= optional\(string\)$", _tf("variables.tf"), re.M)
    # Its first boot provisions its shard: the grant is there before it.
    block = _block(main, 'resource "google_compute_instance" "coordinator"')
    assert "kubernetes_role_binding.engine_operator," in block


def test_each_slots_nightly_dumps_are_in_a_folder_of_their_own():
    """Both pairs run the nightly job: the copy's dump would stand among the live database's."""
    main = _tf("main.tf")
    assert "/nightly/${k}/provisa-$(date" in main
    assert 'matches_prefix = ["nightly/"]' in main


def test_a_standard_clusters_shard_pool_holds_the_live_slot_and_the_one_under_test():
    pool = _block(_tf("gke.tf"), 'resource "google_container_node_pool" "shard"')
    assert re.search(r"^    max_node_count = 2$", pool, re.M)


def test_what_both_slots_use_is_named_in_the_script_with_its_reason():
    text = _SCRIPT.read_text()
    shared = text[text.index("# What both slots use") : text.index('GITHUB_REPO="${GITHUB_REPO')]
    for name in ("front door", "encryption key", "certificate", "GKE cluster", "service account"):
        assert name in shared, name
