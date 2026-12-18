# Copyright (c) 2026 Kenneth Stott
# Canary: 90e3e7f7-867e-46a5-830a-498c364a0b5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: scripts/move-control-db.sh moves the control DB from control-db to Cloud SQL once.

The part that runs on the coordinator is executed here against a fake ``docker`` (its psql,
pg_dump and pg_restore) and a fake ``gsutil``; the part that drives the VMs is executed with its
gcloud and ssh steps stubbed, and what it ran is read back in order.
"""

# Requirements: REQ-2421

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "move-control-db.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_SRC = "10.128.0.5"
_DST = "10.20.0.3"

_TABLES = "public.orgs\t3\npublic.user_profiles\t7\norg_root.user_role_assignments\t2\n"
_INVENTORY = "org_root\tr\t1\npublic\tr\t2\npublic\tv\t4\n"


def _function(text: str, name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _remote_script() -> str:
    text = _SCRIPT.read_text()
    found = re.search(r"cat <<'REMOTE'\n(.*?)\nREMOTE\n", text, re.S)
    assert found is not None
    return found.group(1)


# A fake docker: `docker run ... <image> <program> <args>`, the program one of psql, pg_dump and
# pg_restore, answered from the JSON state in $FAKE_STATE and logged to $FAKE_LOG.
_FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
assert args[0] == "run", args
state_path = os.environ["FAKE_STATE"]
state = json.load(open(state_path))
work = next(a.split(":")[0] for a in args if a.endswith(":/work"))
image_at = args.index(os.environ["FAKE_IMAGE"])
program, rest = args[image_at + 1], args[image_at + 2:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([program] + rest) + "\n")

def opt(flag):
    return rest[rest.index(flag) + 1] if flag in rest else None

def local(path):
    return path.replace("/work", work, 1)

host, db = opt("-h"), opt("-d")
side = state["sides"].get(host)
if program == "pg_dump":
    open(local(opt("-f")), "w").write("dump")
    sys.exit(0)
if program == "pg_restore":
    if "-l" in rest:
        print("215; 3079 16385 EXTENSION - plpgsql ")
        print("4012; 0 0 COMMENT - EXTENSION plpgsql ")
        print("216; 3079 16390 EXTENSION - vector ")
        print("230; 1259 16400 TABLE public orgs provisa")
        sys.exit(0)
    if state.get("fail_restore"):
        print("pg_restore: error: could not execute query", file=sys.stderr)
        sys.exit(1)
    target = state["sides"][host]
    target["restored"].append(db)
    target["dbs"] = sorted(set(target["dbs"]) | {db})
    json.dump(state, open(state_path, "w"))
    sys.exit(0)
assert program == "psql", program
sql = opt("-c")
restored = db in side["restored"] or side.get("is_source")
if sql == "SELECT 1":
    print(1)
elif "FROM pg_database WHERE NOT datistemplate" in sql:
    print("\n".join(side["dbs"]))
elif "FROM pg_database WHERE datname =" in sql:
    name = sql.split("datname = '")[1].split("'")[0]
    print(1 if name in side["dbs"] else 0)
elif sql.startswith("CREATE DATABASE"):
    side["dbs"].append(sql.split('"')[1])
    json.dump(state, open(state_path, "w"))
elif "pg_available_extensions" in sql:
    name = sql.split("name = '")[1].split("'")[0]
    print(1 if name in side["available"] else 0)
elif "FROM pg_extension" in sql:
    print("\n".join(side["extensions"].get(db, [])))
elif "pg_stat_activity" in sql:
    print(side.get("clients", 0))
elif "query_to_xml" in sql:
    sys.stdout.write(side["rows"] if restored else "")
elif "GROUP BY 1, 2" in sql:
    sys.stdout.write(_INV if restored else "")
elif "SELECT count(*) FROM pg_class" in sql:
    print(side["relations"].get(db, 0))
else:
    print("unexpected SQL: " + sql, file=sys.stderr)
    sys.exit(3)
""".replace("_INV", repr(_INVENTORY))

_FAKE_GSUTIL = """#!/usr/bin/env bash
echo "gsutil $*" >> "$FAKE_LOG"
"""


def _state(**overrides) -> dict:
    sides = {
        _SRC: {
            "is_source": True,
            "dbs": ["provisa"],
            "extensions": {"provisa": ["vector"]},
            "available": ["vector"],
            "relations": {"provisa": 3},
            "rows": _TABLES,
            "restored": [],
        },
        _DST: {
            "dbs": ["provisa"],
            "extensions": {"provisa": ["vector"]},
            "available": ["vector", "pg_trgm"],
            "relations": {},
            "rows": _TABLES,
            "restored": [],
        },
    }
    state = {"sides": sides}
    for key, value in overrides.items():
        if key in ("src", "dst"):
            sides[_SRC if key == "src" else _DST].update(value)
        else:
            state[key] = value
    return state


def _run_remote(
    tmp_path: Path, phase: str, state: dict
) -> tuple[subprocess.CompletedProcess, list]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", _FAKE_DOCKER), ("gsutil", _FAKE_GSUTIL)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))
    log = tmp_path / "log"
    log.touch()
    env_file = tmp_path / "provisa.env"
    env_file.write_text(
        "CONFIG_DB_USER=provisa\nCONFIG_DB_NAME=provisa\nCONFIG_DB_PASSWORD=s3cret\n"
    )
    script = tmp_path / "remote.sh"
    script.write_text(_remote_script())
    move_dir = tmp_path / "move"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STATE": str(state_path),
        "FAKE_LOG": str(log),
        "FAKE_IMAGE": "postgres:16",
    }
    done = subprocess.run(
        [
            "bash",
            str(script),
            phase,
            _SRC,
            _DST,
            "postgres:16",
            str(move_dir),
            "bkt",
            str(env_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    calls = [
        json.loads(line) if line.startswith("[") else line for line in log.read_text().splitlines()
    ]
    return done, calls


def test_check_passes_against_an_empty_target_holding_every_extension(tmp_path):
    done, calls = _run_remote(tmp_path, "check", _state())
    assert done.returncode == 0, done.stderr
    assert "provisa: ready (3 tables)" in done.stdout
    # Read-only: nothing dumped, restored or created.
    assert not [c for c in calls if c[0] in ("pg_dump", "pg_restore")]
    assert not [c for c in calls if c[0] == "psql" and "CREATE" in c[-1]]


def test_check_refuses_a_target_that_already_holds_relations(tmp_path):
    done, _ = _run_remote(tmp_path, "check", _state(dst={"relations": {"provisa": 5}}))
    assert done.returncode != 0
    assert "is not empty (5 relations)" in done.stderr


def test_check_refuses_an_extension_the_target_does_not_have(tmp_path):
    done, _ = _run_remote(tmp_path, "check", _state(dst={"available": ["pg_trgm"]}))
    assert done.returncode != 0
    assert "does not have extension vector" in done.stderr


def test_check_refuses_a_second_database_the_target_already_has(tmp_path):
    state = _state(
        src={"dbs": ["provisa", "us_store"], "relations": {"provisa": 3, "us_store": 1}},
        dst={"dbs": ["provisa", "us_store"]},
    )
    done, _ = _run_remote(tmp_path, "check", state)
    assert done.returncode != 0
    assert "already has database us_store" in done.stderr


def test_the_password_is_handed_over_in_a_file_never_on_a_command_line(tmp_path):
    done, calls = _run_remote(tmp_path, "check", _state())
    assert done.returncode == 0, done.stderr
    assert not [c for c in calls if "s3cret" in json.dumps(c)]
    # And the file is gone once the phase ends.
    assert not (tmp_path / "move" / "pg.env").exists()


def test_copy_dumps_uploads_restores_and_reads_back_equal_counts(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state())
    assert done.returncode == 0, done.stderr
    programs = [c[0] if isinstance(c, list) else c.split()[0] for c in calls]
    dump, upload = programs.index("pg_dump"), programs.index("gsutil")
    restore = max(i for i, c in enumerate(calls) if isinstance(c, list) and c[0] == "pg_restore")
    assert dump < upload < restore
    dumped = calls[dump]
    assert dumped[dumped.index("-h") + 1] == _SRC and "--no-owner" in dumped and "-Fc" in dumped
    assert re.fullmatch(
        r"gsutil -q cp \S+/provisa\.dump gs://bkt/move/provisa-\d{8}T\d{6}Z\.dump", calls[upload]
    )
    restored = calls[restore]
    assert restored[restored.index("-h") + 1] == _DST
    assert "--exit-on-error" in restored and "--no-owner" in restored and "--no-acl" in restored
    # plpgsql's own entries are left out of the restore list; nothing else is.
    listed = (tmp_path / "move" / "provisa.list").read_text()
    assert "plpgsql" not in listed
    assert "EXTENSION - vector" in listed and "TABLE public orgs" in listed
    assert "provisa: 3 tables, row counts equal" in done.stdout


def test_a_failed_restore_stops_before_the_comparison(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state(fail_restore=True))
    assert done.returncode != 0
    assert "row counts equal" not in done.stdout
    assert not [
        c for c in calls if isinstance(c, list) and c[0] == "psql" and "query_to_xml" in c[-1]
    ]


def test_a_row_count_that_differs_after_the_restore_fails_the_move(tmp_path):
    state = _state(dst={"rows": _TABLES.replace("public.orgs\t3", "public.orgs\t2")})
    done, _ = _run_remote(tmp_path, "copy", state)
    assert done.returncode != 0
    assert "provisa: rows differ" in done.stderr
    assert "-public.orgs\t3" in done.stderr and "+public.orgs\t2" in done.stderr


def test_every_database_beside_the_control_plane_is_created_and_moved(tmp_path):
    state = _state(
        src={
            "dbs": ["provisa", "us_store"],
            "relations": {"provisa": 3, "us_store": 1},
            "extensions": {"provisa": ["vector"], "us_store": []},
        }
    )
    done, calls = _run_remote(tmp_path, "copy", state)
    assert done.returncode == 0, done.stderr
    created = [
        c for c in calls if isinstance(c, list) and c[0] == "psql" and "CREATE DATABASE" in c[-1]
    ]
    assert [c[-1] for c in created] == ['CREATE DATABASE "us_store"']
    restored = [
        c[c.index("-d") + 1]
        for c in calls
        if isinstance(c, list) and c[0] == "pg_restore" and "-h" in c
    ]
    assert restored == ["provisa", "us_store"]


# ── The part that drives the VMs ────────────────────────────────────────────────

_DRIVER_FUNCTIONS = (
    "db_nodes",
    "start_stack",
    "on_exit",
    "require_db_host",
    "require_on_node",
    "require_moved",
    "point_at",
    "signed_in",
    "verify_signed_in_to",
    "wake",
    "do_move",
    "do_rollback",
)


def _run_move(
    tmp_path: Path,
    fail_phase: str = "",
    api_host: str = _DST,
    entry: str = "do_move",
    coordinator_db: str = "control-db",
    sandbox_db: str = _SRC,
    sandbox_api_host: str = _DST,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``entry`` run with gcloud and ssh stubbed: the coordinator's provisa.env names
    ``coordinator_db`` and its API signs in to ``api_host``, the sandbox VM's ``sandbox_db`` and
    ``sandbox_api_host``."""
    text = _SCRIPT.read_text()
    lib = _LIB.read_text()
    log = tmp_path / "log"
    log.touch()
    functions = "\n".join(_function(text, name) for name in _DRIVER_FUNCTIONS)
    harness = f"""
set -Eeuo pipefail
STAGE={tmp_path}/stage; mkdir -p "$STAGE"
NODE=provisa-saas-coordinator COORDINATOR=provisa-saas-coordinator SANDBOX_NODE=provisa-saas-sandbox
ENV_FILE=/root/.provisa/provisa.env API_CONTAINER=compose-provisa-1
{re.search(r"^SANDBOX_CONTAINER=.*$", text, re.M).group(0)}
{re.search(r"^CONTROL_DB_YML=.*$", lib, re.M).group(0)}
{re.search(r"^MOVED_EXT_DIR=.*$", text, re.M).group(0)}
NODE_DB_HOST=control-db STOPPED="" SWITCHED="" CLOUDSQL_INSTANCE=provisa-saas-control-db
say() {{ echo "$*" >> {log}; }}
cloudsql_address() {{ echo {_DST}; }}
node_vpc_address() {{ echo {_SRC}; }}
sandbox_on_own_vm() {{ true; }}
wake_and_hold() {{ say "wake $*"; }}
release_awake() {{ :; }}
recreate_control_db() {{ say "recreate control-db on $NODE"; }}
verify() {{ say verify; }}
verify_api() {{ say verify_api; }}
set_node_env() {{ say "env $NODE $1=$2"; }}
on_coordinator() {{
  say "remote $1 $2 $3"
  [ "$1" != "{fail_phase}" ] || {{ echo "remote $1 failed" >&2; return 1; }}
}}
ssh_node() {{
  say "ssh $NODE: ${{1//$'\\n'/ }}"
  case "$1" in
    *CONFIG_DB_HOST*)
      if [ "$NODE" = provisa-saas-coordinator ]; then echo {coordinator_db}; else echo {sandbox_db}; fi ;;
    *"docker inspect"*)
      if [ "$NODE" = provisa-saas-coordinator ]; then host={api_host}; else host={sandbox_api_host}; fi
      echo "PLATFORM_DATABASE_URL=postgresql+asyncpg://provisa:pw@$host:5432/provisa" ;;
    *"ls -1d"*) echo "/root/.provisa/control-db-moved/extension-20261218T170000Z" ;;
  esac
}}
{_function(lib, "node_control_db_host")}
{functions}
trap on_exit EXIT
{entry}
"""
    done = subprocess.run(["bash", "-c", harness], capture_output=True, text=True, timeout=30)
    return done, log.read_text().splitlines()


def _at(lines: list[str], needle: str) -> int:
    found = [i for i, line in enumerate(lines) if needle in line]
    assert found, (needle, lines)
    return found[0]


def test_the_move_checks_stops_copies_switches_then_starts(tmp_path):
    done, lines = _run_move(tmp_path)
    assert done.returncode == 0, done.stderr
    order = [
        _at(lines, "wake provisa-saas-coordinator provisa-saas-sandbox"),
        _at(lines, f"remote check {_SRC} {_DST}"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl stop provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl stop provisa"),
        _at(lines, "recreate control-db on provisa-saas-coordinator"),
        _at(lines, f"remote quiet {_SRC} {_DST}"),
        _at(lines, f"remote copy {_SRC} {_DST}"),
        _at(lines, f"env provisa-saas-coordinator CONFIG_DB_HOST={_DST}"),
        _at(lines, f"env provisa-saas-sandbox CONFIG_DB_HOST={_DST}"),
        _at(lines, "/root/.provisa/control-db-moved/extension-"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl start provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl start provisa"),
        _at(lines, "verify"),
    ]
    assert order == sorted(order), lines
    switch = lines[_at(lines, "/root/.provisa/control-db-moved/extension-")]
    assert "sudo mv /root/.provisa/extensions/control-db " in switch
    assert "label=com.docker.compose.service=control-db" in switch
    assert "systemctl disable --now provisa-control-db-backup.timer" in switch


@pytest.mark.parametrize("phase", ["check", "quiet", "copy"])
def test_a_failure_before_the_switch_starts_the_stack_again_on_control_db(tmp_path, phase):
    done, lines = _run_move(tmp_path, fail_phase=phase)
    assert done.returncode != 0
    assert not [line for line in lines if line.startswith("env ")]
    assert not [line for line in lines if "control-db-moved" in line]
    starts = [line for line in lines if "systemctl start provisa" in line]
    if phase == "check":
        # Nothing was stopped, so nothing is started.
        assert not starts and not [line for line in lines if "systemctl stop" in line]
    else:
        assert len(starts) == 2, lines
        assert "starting the stack again on control-db" in done.stderr


def test_an_api_that_does_not_sign_in_to_cloud_sql_fails_the_move(tmp_path):
    done, lines = _run_move(tmp_path, api_host="control-db")
    assert done.returncode != 0
    assert (
        f"compose-provisa-1 on provisa-saas-coordinator does not sign in to {_DST}" in done.stderr
    )
    # Past the switch nothing is undone by itself: rollback is its own, explicit step.
    assert len([line for line in lines if "systemctl start provisa" in line]) == 2


def test_a_sandbox_tier_that_does_not_sign_in_to_cloud_sql_fails_the_move(tmp_path):
    done, _ = _run_move(tmp_path, sandbox_api_host=_SRC)
    assert done.returncode != 0
    assert f"compose-provisa-sandbox-1 on provisa-saas-sandbox does not sign in to {_DST}" in (
        done.stderr
    )


def test_a_node_already_moved_is_refused_by_the_move(tmp_path):
    done, lines = _run_move(tmp_path, coordinator_db=_DST, sandbox_db=_DST)
    assert done.returncode != 0
    assert f"provisa-saas-coordinator's control DB is {_DST}, not control-db" in done.stderr
    assert not [line for line in lines if line.startswith("remote ") or "systemctl" in line]


def test_rollback_puts_both_vms_back_on_control_db(tmp_path):
    done, lines = _run_move(
        tmp_path,
        entry="do_rollback",
        coordinator_db=_DST,
        sandbox_db=_DST,
        api_host="control-db",
        sandbox_api_host=_SRC,
    )
    assert done.returncode == 0, done.stderr
    order = [
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl stop provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl stop provisa"),
        _at(
            lines,
            "sudo mv /root/.provisa/control-db-moved/extension-20261218T170000Z "
            "/root/.provisa/extensions/control-db",
        ),
        _at(lines, "env provisa-saas-coordinator CONFIG_DB_HOST=control-db"),
        _at(lines, f"env provisa-saas-sandbox CONFIG_DB_HOST={_SRC}"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl start provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl start provisa"),
    ]
    assert order == sorted(order), lines
    assert "systemctl enable --now provisa-control-db-backup.timer" in lines[order[2]]


def test_rollback_refuses_a_node_that_was_never_moved(tmp_path):
    done, lines = _run_move(tmp_path, entry="do_rollback")
    assert done.returncode != 0
    assert f"provisa-saas-coordinator's control DB is control-db, not {_DST}" in done.stderr
    assert not [line for line in lines if "systemctl" in line]


def test_a_node_already_moved_is_not_moved_again(tmp_path):
    text = _SCRIPT.read_text()
    assert "require_on_node" in _function(text, "do_move")
    assert "require_moved" in _function(text, "do_rollback")


@pytest.mark.parametrize("args", [[], ["rollback"], ["rollback", "--yes"], ["moov"]])
def test_usage_is_refused_before_anything_runs(args):
    done = subprocess.run(
        ["bash", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PATH": "/usr/bin:/bin"},
    )
    assert done.returncode == 2, done.stderr
    assert "usage:" in done.stderr


def test_the_script_parses_and_is_executable():
    assert subprocess.run(["bash", "-n", str(_SCRIPT)], capture_output=True).returncode == 0
    assert os.access(_SCRIPT, os.X_OK)
