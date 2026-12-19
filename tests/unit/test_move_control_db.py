# Copyright (c) 2026 Kenneth Stott
# Canary: 90e3e7f7-867e-46a5-830a-498c364a0b5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: scripts/move-control-db.sh moves the control DB onto its own disk once.

Before the move control-db keeps its data on the coordinator's object-store disk; after it, on
terraform's google_compute_disk.control_db. The part that runs on the coordinator is executed here
against a fake ``docker`` (the second server, psql, pg_dump, pg_dumpall and pg_restore) and a fake
``gsutil``; the part that drives the VMs is executed with its gcloud and ssh steps stubbed, and
what it ran is read back in order.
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
_TEMPLATE = _REPO / "terraform" / "gcp-saas" / "control-db.compose.yml.tftpl"
_SRC = "10.10.0.4:5432"
_DST = "127.0.0.1:55432"
_OLD = "/var/lib/provisa-object-store/control-db"
_NEW = "/var/lib/provisa-control-db/pgdata"
_TARGET = "provisa-control-db-move-target"

_TABLES = "public.orgs\t3\npublic.user_profiles\t7\norg_root.user_role_assignments\t2\n"
_INVENTORY = "org_root\tr\t1\npublic\tr\t2\npublic\tv\t4\n"
_ROLES = "provisa\tt\tt\tt\tt\tt\nrole_root\tf\tt\tf\tf\tf\n"
_GLOBALS = "CREATE ROLE provisa;\nALTER ROLE provisa WITH SUPERUSER;\nCREATE ROLE role_root;\n"


def _function(text: str, name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(text: str, name: str) -> str:
    found = re.search(rf"^{name}=.*$", text, re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _remote_script() -> str:
    text = _SCRIPT.read_text()
    found = re.search(r"cat <<'REMOTE'\n(.*?)\nREMOTE\n", text, re.S)
    assert found is not None
    return found.group(1)


# A fake docker. `docker run --rm ... <image> <program> <args>` runs one of psql, pg_dump,
# pg_dumpall and pg_restore against the side its -h/-p name, answered from the JSON state in
# $FAKE_STATE; `docker run -d --name <target>` starts the second server, `exec` its pg_isready,
# `ps`/`rm`/`logs` see and remove it. Every call is logged to $FAKE_LOG.
_FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state_path = os.environ["FAKE_STATE"]
state = json.load(open(state_path))
def save():
    json.dump(state, open(state_path, "w"))
def log(entry):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps(entry) + "\n")
verb = args[0]
if verb == "ps":
    print("cid" if state.get("target_running") or state.get("target_stopped") else "")
    sys.exit(0)
if verb == "rm":
    log(["docker"] + args)
    state["target_running"] = False
    state["target_stopped"] = False
    save()
    sys.exit(0)
if verb == "logs":
    print("FATAL: data directory has wrong ownership", file=sys.stderr)
    sys.exit(0)
if verb == "exec":
    log(["docker"] + args)
    sys.exit(0 if state.get("target_answers", True) else 2)
assert verb == "run", args
if args[1] == "-d":
    log(["docker"] + args)
    state["target_running"] = True
    save()
    sys.exit(0)
work = next(a.split(":")[0] for a in args if a.endswith(":/work"))
image_at = args.index(os.environ["FAKE_IMAGE"])
program, rest = args[image_at + 1], args[image_at + 2:]
log([program] + rest)

def opt(flag):
    return rest[rest.index(flag) + 1] if flag in rest else None

def local(path):
    return path.replace("/work", work, 1)

side_key = f"{opt('-h')}:{opt('-p')}"
db = opt("-d")
side = state["sides"].get(side_key)
if program == "pg_dumpall":
    open(local(opt("-f")), "w").write(_GLOBALS)
    sys.exit(0)
if program == "pg_dump":
    open(local(opt("-f")), "w").write("dump")
    sys.exit(0)
if program == "pg_restore":
    if state.get("fail_restore"):
        print("pg_restore: error: could not execute query", file=sys.stderr)
        sys.exit(1)
    side["restored"].append(db)
    side["dbs"] = sorted(set(side["dbs"]) | {db})
    save()
    sys.exit(0)
assert program == "psql", program
restored = db in side["restored"] or side.get("is_source")
tables = [line.split("\t") for line in side["rows"].splitlines()] if restored else []
if "-f" in rest:
    script = open(local(opt("-f"))).read()
    if "count(*)" not in script:
        side["globals"] = script
        save()
        sys.exit(0)
    # A count script: one statement per line, each its own transaction (autocommit), so each
    # locks one table.
    counts = dict(tables)
    for statement in script.splitlines():
        name = statement.split("'")[1]
        assert statement == f"SELECT '{name}', count(*) FROM {name};", statement
        print(f"{name}\t{counts[name]}")
    sys.exit(0)
sql = opt("-c")
if sql == "SELECT 1":
    print(1)
elif "pg_database_size" in sql:
    print(side.get("kib", 1))
elif "FROM pg_database WHERE NOT datistemplate" in sql:
    print("\n".join(side["dbs"]))
elif "FROM pg_database WHERE datname =" in sql:
    name = sql.split("datname = '")[1].split("'")[0]
    print(1 if name in side["dbs"] else 0)
elif sql.startswith("CREATE DATABASE"):
    side["dbs"].append(sql.split('"')[1])
    save()
elif "pg_available_extensions" in sql:
    name = sql.split("name = '")[1].split("'")[0]
    print(1 if name in side["available"] else 0)
elif "FROM pg_extension" in sql:
    print("\n".join(side["extensions"].get(db, [])))
elif "FROM pg_roles" in sql:
    sys.stdout.write(side["roles"] if (side.get("is_source") or side.get("globals")) else "provisa\tt\tt\tt\tt\tt\n")
elif "pg_stat_activity" in sql:
    print(side.get("clients", 0))
elif "query_to_xml" in sql:
    # One statement counting every table holds a lock on each at once.
    if len(tables) > side.get("lock_slots", len(tables)):
        print("ERROR:  out of shared memory", file=sys.stderr)
        print("HINT:  You might need to increase max_locks_per_transaction.", file=sys.stderr)
        sys.exit(1)
    sys.stdout.write(side["rows"] if restored else "")
elif "format('SELECT %L, count(*) FROM %I.%I;'" in sql:
    for name, _ in tables:
        print(f"SELECT '{name}', count(*) FROM {name};")
elif "current_setting('max_connections')" in sql:
    print(f"{side.get('max_connections', 2000)}\t{side.get('max_locks', 64)}")
elif "GROUP BY 1, 2" in sql:
    sys.stdout.write(_INV if restored else "")
elif "SELECT count(*) FROM pg_class" in sql:
    print(side["relations"].get(db, 0))
else:
    print("unexpected SQL: " + sql, file=sys.stderr)
    sys.exit(3)
""".replace("_INV", repr(_INVENTORY)).replace("_GLOBALS", repr(_GLOBALS))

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
            "roles": _ROLES,
            "restored": [],
        },
        _DST: {
            "dbs": ["provisa"],
            "extensions": {"provisa": ["vector"]},
            "available": ["vector", "pg_trgm"],
            "relations": {},
            "rows": _TABLES,
            "roles": _ROLES,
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


class _Node:
    """The coordinator's files the remote script reads, under tmp_path."""

    def __init__(self, tmp_path: Path) -> None:
        self.old = tmp_path / "object-store" / "control-db"
        self.old.mkdir(parents=True)
        (self.old / "PG_VERSION").write_text("16\n")
        self.new = tmp_path / "control-db-disk" / "pgdata"
        self.new.parent.mkdir()
        self.compose = tmp_path / "docker-compose.control-db.yml"
        self.compose.write_text(
            f"services:\n  control-db:\n    volumes:\n      - {self.old}:/var/lib/postgresql/data\n"
        )
        self.device = tmp_path / "google-provisa-control-db"
        self.device.touch()


def _run_remote(
    tmp_path: Path, phase: str, state: dict, node: _Node | None = None, script_text: str = ""
) -> tuple[subprocess.CompletedProcess, list]:
    node = node or _Node(tmp_path)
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
    script.write_text(script_text or _remote_script())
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
            "pgvector/pgvector:pg16",
            str(move_dir),
            "bkt",
            str(env_file),
            str(node.old),
            str(node.new),
            str(node.compose),
            str(node.device),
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


def _psql(calls: list) -> list[list]:
    return [c for c in calls if isinstance(c, list) and c[0] == "psql"]


# ── The part that runs on the coordinator ────────────────────────────────────────


def test_check_passes_on_the_object_store_disk_with_the_new_disk_attached_and_empty(tmp_path):
    done, calls = _run_remote(tmp_path, "check", _state())
    assert done.returncode == 0, done.stderr
    assert "control-db: 3 tables in provisa, on " in done.stdout
    # Read-only: nothing dumped, restored, created or started.
    assert not [c for c in calls if c[0] in ("pg_dump", "pg_dumpall", "pg_restore", "docker")]
    assert not [c for c in _psql(calls) if "CREATE" in c[-1]]


def test_check_refuses_a_control_db_that_is_not_on_the_object_store_disk(tmp_path):
    node = _Node(tmp_path)
    (node.old / "PG_VERSION").unlink()
    done, _ = _run_remote(tmp_path, "check", _state(), node)
    assert done.returncode != 0
    assert "holds no database: control-db is not on the object-store disk" in done.stderr


def test_check_refuses_an_installed_compose_that_names_another_directory(tmp_path):
    node = _Node(tmp_path)
    node.compose.write_text(f"      - {node.new}:/var/lib/postgresql/data\n")
    done, _ = _run_remote(tmp_path, "check", _state(), node)
    assert done.returncode != 0
    assert "does not keep control-db's data in" in done.stderr


def test_check_refuses_a_disk_that_is_not_attached(tmp_path):
    node = _Node(tmp_path)
    node.device.unlink()
    done, _ = _run_remote(tmp_path, "check", _state(), node)
    assert done.returncode != 0
    assert "is not attached: apply terraform first" in done.stderr


def test_check_refuses_a_disk_that_already_holds_a_database(tmp_path):
    node = _Node(tmp_path)
    node.new.mkdir()
    (node.new / "PG_VERSION").write_text("16\n")
    done, _ = _run_remote(tmp_path, "check", _state(), node)
    assert done.returncode != 0
    assert "already holds a database: the move fills an empty disk" in done.stderr


def test_the_target_is_control_dbs_image_on_the_new_disk_on_loopback(tmp_path):
    node = _Node(tmp_path)
    done, calls = _run_remote(tmp_path, "target-up", _state(), node)
    assert done.returncode == 0, done.stderr
    started = [c for c in calls if c[:2] == ["docker", "run"]]
    assert len(started) == 1, calls
    run = started[0]
    assert run[run.index("--name") + 1] == _TARGET
    assert f"{node.new}:/var/lib/postgresql/data" in run
    image = run.index("pgvector/pgvector:pg16")
    assert run[image + 1 :] == [
        "postgres",
        "-c",
        "listen_addresses=127.0.0.1",
        "-c",
        "port=55432",
        "-c",
        "max_connections=2000",
        "-c",
        "max_locks_per_transaction=64",
    ]
    # Its sign-in comes by file, as control-db's own does.
    assert not [c for c in calls if "s3cret" in json.dumps(c)]
    assert not (tmp_path / "move" / "target.env").exists()
    assert f"target: answering on {_DST}" in done.stdout


def test_the_targets_lock_table_is_control_dbs_not_postgres_defaults(tmp_path):
    """PostgreSQL's defaults (100 connections x 64 locks) ran out on 6,510 tables; the target takes
    control-db's own max_connections and max_locks_per_transaction."""
    state = _state(src={"max_connections": 1440, "max_locks": 256})
    done, calls = _run_remote(tmp_path, "target-up", state)
    assert done.returncode == 0, done.stderr
    run = next(c for c in calls if c[:2] == ["docker", "run"])
    assert run[-4:] == ["-c", "max_connections=1440", "-c", "max_locks_per_transaction=256"]


def test_a_disk_without_room_for_the_databases_is_refused_naming_what_is_set_aside(tmp_path):
    """The disk the 519 move left holds that move's partial data, set aside by abandon: a disk too
    full for control-db's databases is refused before the target starts, naming it."""
    node = _Node(tmp_path)
    aside = node.new.parent / "pgdata.failed-20261219T170000Z"
    aside.mkdir()
    done, calls = _run_remote(tmp_path, "target-up", _state(src={"kib": 10**15}), node)
    assert done.returncode != 0
    assert "KiB free; control-db's databases take 1000000000000000 KiB" in done.stderr
    assert str(aside) in done.stderr
    assert not [c for c in calls if c[:2] == ["docker", "run"]]
    assert not node.new.exists()


def test_check_accepts_the_disk_an_earlier_failed_move_left(tmp_path):
    """The 519 move made, attached, mounted and filled the disk, then failed and set its data
    aside: the next check passes on that disk."""
    node = _Node(tmp_path)
    aside = node.new.parent / "pgdata.failed-20261219T170000Z"
    aside.mkdir()
    (aside / "PG_VERSION").write_text("16\n")
    done, _ = _run_remote(tmp_path, "check", _state(), node)
    assert done.returncode == 0, done.stderr


def test_a_target_that_never_answers_fails_with_its_log(tmp_path):
    # Its 60 tries without the two seconds between them.
    script = _remote_script().replace("    sleep 2\n", "")
    assert script != _remote_script()
    done, _ = _run_remote(tmp_path, "target-up", _state(target_answers=False), script_text=script)
    assert done.returncode != 0
    assert f"did not answer on {_DST}" in done.stderr
    assert "data directory has wrong ownership" in done.stderr


def test_the_password_is_handed_over_in_a_file_never_on_a_command_line(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state())
    assert done.returncode == 0, done.stderr
    assert not [c for c in calls if "s3cret" in json.dumps(c)]
    # And the file is gone once the phase ends.
    assert not (tmp_path / "move" / "pg.env").exists()


def test_copy_moves_roles_then_every_database_and_reads_back_equal(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state())
    assert done.returncode == 0, done.stderr
    lists = [c for c in calls if isinstance(c, list)]
    programs = [c[0] for c in lists]
    globals_dump = programs.index("pg_dumpall")
    globals_restore = next(i for i, c in enumerate(lists) if c[0] == "psql" and "-f" in c)
    dump = programs.index("pg_dump")
    restore = programs.index("pg_restore")
    assert globals_dump < globals_restore < dump < restore
    assert "--globals-only" in lists[globals_dump]
    dumped = lists[dump]
    assert f"{dumped[dumped.index('-h') + 1]}:{dumped[dumped.index('-p') + 1]}" == _SRC
    assert "-Fc" in dumped
    restored = lists[restore]
    assert f"{restored[restored.index('-h') + 1]}:{restored[restored.index('-p') + 1]}" == _DST
    # Owners and grants kept: the target has every role the source has.
    assert "--exit-on-error" in restored
    assert "--no-owner" not in restored and "--no-acl" not in restored
    uploads = [c for c in calls if isinstance(c, str) and c.startswith("gsutil")]
    assert [re.sub(r"\d{8}T\d{6}Z", "T", u.split()[-1]) for u in uploads] == [
        "gs://bkt/move/globals-T.sql",
        "gs://bkt/move/provisa-T.dump",
    ]
    # control-db's own user exists on the target from its initialisation; every other role is made.
    restored_globals = json.loads((tmp_path / "state.json").read_text())["sides"][_DST]["globals"]
    assert "CREATE ROLE provisa;" not in restored_globals
    assert "ALTER ROLE provisa WITH SUPERUSER;" in restored_globals
    assert "CREATE ROLE role_root;" in restored_globals
    assert "provisa: 3 tables, row counts equal" in done.stdout


def test_row_counts_never_lock_every_table_in_one_statement(tmp_path):
    """The 519 move's read-back counted every table of every org schema in one statement, which
    locks them all at once: out of shared memory on the target. Each table is counted in its own
    statement, so the lock table never holds more than one table's."""
    state = _state(src={"lock_slots": 1}, dst={"lock_slots": 1})
    done, calls = _run_remote(tmp_path, "copy", state)
    assert done.returncode == 0, done.stderr
    assert "out of shared memory" not in done.stderr
    assert "provisa: 3 tables, row counts equal" in done.stdout
    for side in ("src", "dst"):
        script = (tmp_path / "move" / f"provisa.counts.{side}.sql").read_text().splitlines()
        assert sorted(script) == [
            "SELECT 'org_root.user_role_assignments', count(*) FROM org_root.user_role_assignments;",
            "SELECT 'public.orgs', count(*) FROM public.orgs;",
            "SELECT 'public.user_profiles', count(*) FROM public.user_profiles;",
        ]
    # Run as a script of separate statements, never in one transaction.
    scripts = [c for c in _psql(calls) if "-f" in c and c[c.index("-f") + 1].endswith(".sql")]
    counted = [c for c in scripts if ".counts." in c[c.index("-f") + 1]]
    assert len(counted) == 2
    assert not [c for c in counted if "-1" in c or "--single-transaction" in c]


def test_copy_refuses_a_target_that_already_holds_relations(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state(dst={"relations": {"provisa": 5}}))
    assert done.returncode != 0
    assert "is not empty (5 relations)" in done.stderr
    assert not [c for c in calls if c[0] in ("pg_dump", "pg_dumpall", "pg_restore")]


def test_copy_refuses_an_extension_the_target_does_not_have(tmp_path):
    done, _ = _run_remote(tmp_path, "copy", _state(dst={"available": ["pg_trgm"]}))
    assert done.returncode != 0
    assert "does not have extension vector" in done.stderr


def test_a_failed_restore_stops_before_the_comparison(tmp_path):
    done, calls = _run_remote(tmp_path, "copy", _state(fail_restore=True))
    assert done.returncode != 0
    assert "row counts equal" not in done.stdout
    assert not [c for c in _psql(calls) if "count(*) FROM %I.%I" in c[-1]]


def test_a_row_count_that_differs_after_the_restore_fails_the_move(tmp_path):
    state = _state(dst={"rows": _TABLES.replace("public.orgs\t3", "public.orgs\t2")})
    done, _ = _run_remote(tmp_path, "copy", state)
    assert done.returncode != 0
    assert "provisa: rows differ" in done.stderr
    assert "-public.orgs\t3" in done.stderr and "+public.orgs\t2" in done.stderr


def test_a_role_missing_after_the_restore_fails_the_move(tmp_path):
    state = _state(dst={"roles": "provisa\tt\tt\tt\tt\tt\n"})
    done, _ = _run_remote(tmp_path, "copy", state)
    assert done.returncode != 0
    assert "provisa: roles differ" in done.stderr
    assert "-role_root" in done.stderr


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
    created = [c for c in _psql(calls) if "-c" in c and "CREATE DATABASE" in c[-1]]
    assert [c[-1] for c in created] == ['CREATE DATABASE "us_store"']
    restored = [c[c.index("-d") + 1] for c in calls if isinstance(c, list) and c[0] == "pg_restore"]
    assert restored == ["provisa", "us_store"]


def test_abandon_removes_the_target_and_sets_its_data_aside(tmp_path):
    node = _Node(tmp_path)
    node.new.mkdir()
    (node.new / "PG_VERSION").write_text("16\n")
    done, calls = _run_remote(tmp_path, "abandon", _state(target_running=True), node)
    assert done.returncode == 0, done.stderr
    assert [c for c in calls if c[:3] == ["docker", "rm", "-f"]]
    assert not node.new.exists()
    aside = list(node.new.parent.glob("pgdata.failed-*"))
    assert len(aside) == 1 and (aside[0] / "PG_VERSION").is_file()
    # The old data is never touched.
    assert (node.old / "PG_VERSION").is_file()


# ── The part that drives the VMs ────────────────────────────────────────────────

_DRIVER_FUNCTIONS = (
    "db_nodes",
    "stop_stack",
    "start_stack",
    "on_exit",
    "require_attached",
    "require_control_db_data",
    "kept_compose",
    "wake",
    "lock_settings",
    "require_lock_settings",
    "do_disk",
    "do_move",
    "do_rollback",
)


def _run_move(
    tmp_path: Path,
    fail_phase: str = "",
    entry: str = "do_move",
    users: str = "https://www.googleapis.com/compute/v1/projects/p/zones/z/instances/provisa-saas-coordinator",
    kept: str = "no",
    data_after: str = _NEW,
    locks_after: str = "2000\\t64",
    tf_fails: bool = False,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``entry`` run with gcloud and ssh stubbed: the disk's users are ``users``, the pre-move
    compose is kept on the node or not (``kept``), and control-db, once recreated, runs on
    ``data_after`` (before any recreate, on the object-store disk)."""
    text = _SCRIPT.read_text()
    lib = _LIB.read_text()
    log = tmp_path / "log"
    log.touch()
    functions = "\n".join(_function(text, name) for name in _DRIVER_FUNCTIONS)
    harness = f"""
set -Eeuo pipefail
REPO={_REPO}
STAGE={tmp_path}/stage; mkdir -p "$STAGE"
NODE=provisa-saas-coordinator COORDINATOR=provisa-saas-coordinator SANDBOX_NODE=provisa-saas-sandbox
{_assignment(lib, "CONTROL_DB_TEMPLATE")}
{_assignment(lib, "CONTROL_DB_YML")}
{_assignment(lib, "CONTROL_DB_DATA")}
{_assignment(lib, "CONTROL_DB_DISK")}
{_assignment(lib, "CONTROL_DB_DEVICE")}
{_assignment(text, "OLD_DATA")}
{_assignment(text, "MOVED_EXT_DIR")}
{_assignment(text, "KEPT_COMPOSE")}
{_assignment(text, "MOUNT_SCRIPT")}
{_assignment(text, "TARGET_PORT")}
STOPPED="" TARGET="" SWITCHED="" SRC="" DST=""
if grep -q "{_NEW}" {tmp_path}/installed 2>/dev/null; then DATA={_NEW}; else DATA={_OLD}; fi
say() {{ echo "$*" >> {log}; }}
node_vpc_address() {{ echo {_SRC.split(":")[0]}; }}
sandbox_on_own_vm() {{ true; }}
wake_and_hold() {{ say "wake $*"; }}
release_awake() {{ :; }}
recreate_control_db() {{
  say "recreate control-db on $NODE"
  if grep -q "{_NEW}" {tmp_path}/installed 2>/dev/null; then DATA={data_after}; else DATA={_OLD}; fi
}}
verify() {{ say verify; }}
verify_api() {{ say verify_api; }}
gce_zonal() {{ say "gce $*"; echo "{users}"; }}
on_coordinator() {{
  say "remote $1 $2 $3"
  [ "$1" != "{fail_phase}" ] || {{ echo "remote $1 failed" >&2; return 1; }}
  if [ "$1" = locks ]; then
    if [ "$DATA" = {_NEW} ]; then printf '{locks_after}\\n'; else printf '2000\\t64\\n'; fi
  fi
}}
tf_apply() {{
  say "tf_apply $*"
  [ -z "{"yes" if tf_fails else ""}" ] || {{ echo "terraform: plan failed:" >&2; exit 1; }}
}}
scp_node() {{
  say "scp $NODE: $1 $2"
  case "$1" in *docker-compose.control-db.yml) cp "$1" {tmp_path}/staged ;; esac
}}
ssh_node() {{
  say "ssh $NODE: ${{1//$'\\n'/ }}"
  case "$1" in
    *"docker inspect"*) echo "$DATA" ;;
    *"test -s $KEPT_COMPOSE"*) echo {kept} ;;
    *"cp /tmp/docker-compose.control-db.yml"*) cp {tmp_path}/staged {tmp_path}/installed ;;
    *"cp $KEPT_COMPOSE $CONTROL_DB_YML"*) echo old > {tmp_path}/installed ;;
  esac
}}
{_function(lib, "render_control_db_compose")}
{_function(lib, "disk_user")}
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
        _at(lines, "gce disks describe provisa-saas-control-db"),
        _at(lines, f"remote check {_SRC} {_DST}"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl stop provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl stop provisa"),
        _at(lines, "recreate control-db on provisa-saas-coordinator"),
        _at(lines, f"remote quiet {_SRC} {_DST}"),
        _at(lines, "control-db-mount.sh /tmp/provisa-control-db-mount.sh"),
        _at(lines, "sudo bash /tmp/provisa-control-db-mount.sh"),
        _at(lines, f"remote target-up {_SRC} {_DST}"),
        _at(lines, f"remote copy {_SRC} {_DST}"),
        _at(lines, f"remote target-down {_SRC} {_DST}"),
        _at(lines, "sudo cp /tmp/docker-compose.control-db.yml"),
        _at(lines, "docker inspect"),
        len(lines) - 1 - lines[::-1].index(f"remote locks {_SRC} {_DST}"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl start provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl start provisa"),
        _at(lines, "verify"),
    ]
    assert order == sorted(order), lines
    switch = lines[_at(lines, "sudo cp /tmp/docker-compose.control-db.yml")]
    # The pre-move compose is kept for rollback before the new one is installed.
    assert switch.index(
        "sudo cp /root/.provisa/extensions/control-db/docker-compose.control-db.yml "
        "/root/.provisa/control-db-moved/docker-compose.control-db.yml"
    ) < switch.index("sudo cp /tmp/docker-compose.control-db.yml")
    # What is installed is terraform's template: control-db's data on the disk.
    assert f"- {_NEW}:/var/lib/postgresql/data" in (tmp_path / "installed").read_text()
    # Recreated on the disk before the stack starts.
    recreates = [i for i, line in enumerate(lines) if "recreate control-db" in line]
    assert len(recreates) == 2 and recreates[1] > order[12], lines
    # control-db's lock table is read before the stack stops, and again on the disk.
    locks = [i for i, line in enumerate(lines) if line.startswith("remote locks")]
    assert len(locks) == 2 and locks[0] < order[3], lines
    assert "max_connections, max_locks_per_transaction = 2000, 64" in done.stdout


def test_a_control_db_on_the_disk_with_a_smaller_lock_table_is_refused_before_the_stack_starts(
    tmp_path,
):
    done, lines = _run_move(tmp_path, locks_after="2000\\t32")
    assert done.returncode != 0
    assert "= 2000, 32, lower than 2000, 64" in done.stderr
    assert not [line for line in lines if "systemctl start provisa" in line]


# ── disk: terraform's disk, made and attached ───────────────────────────────────

_ON_COORDINATOR = (
    "https://www.googleapis.com/compute/v1/projects/p/zones/z/instances/provisa-saas-coordinator"
)


def test_disk_plans_only_the_control_db_disk_then_attaches_it(tmp_path):
    done, lines = _run_move(tmp_path, entry="do_disk", users="")
    assert done.returncode == 0, done.stderr
    applies = [line for line in lines if line.startswith("tf_apply ")]
    # Only the disk is planned, and only its creation is allowed: the 519 run's targets took in the
    # base coordinator, whose stale machine_type GCE refused to change on a running instance.
    assert applies == [
        "tf_apply ^google_compute_disk\\.control_db create$ google_compute_disk.control_db"
    ]
    attach = _at(
        lines,
        "gce instances attach-disk provisa-saas-coordinator --disk provisa-saas-control-db "
        "--device-name provisa-control-db",
    )
    assert _at(lines, "tf_apply ") < attach
    assert _at(lines, "wake provisa-saas-coordinator") < _at(lines, "tf_apply ")


def test_disk_keeps_a_disk_already_made_and_attached_to_the_coordinator(tmp_path):
    """The 519 run made the disk and attached it: the next run plans a no-op and attaches nothing."""
    done, lines = _run_move(tmp_path, entry="do_disk", users=_ON_COORDINATOR)
    assert done.returncode == 0, done.stderr
    assert "provisa-saas-control-db is attached to provisa-saas-coordinator" in done.stdout
    assert not [line for line in lines if "attach-disk" in line]


def test_disk_refuses_a_disk_attached_to_another_instance(tmp_path):
    users = _ON_COORDINATOR.replace("provisa-saas-coordinator", "provisa-saas-coordinator-v519")
    done, lines = _run_move(tmp_path, entry="do_disk", users=users)
    assert done.returncode != 0
    assert (
        "is attached to provisa-saas-coordinator-v519, not provisa-saas-coordinator" in done.stderr
    )
    assert not [line for line in lines if "attach-disk" in line]


def test_a_failed_terraform_step_stops_the_disk_step(tmp_path):
    """The 519 wrapper piped terraform into tail and ran on past a failed apply."""
    done, lines = _run_move(tmp_path, entry="do_disk", users="", tf_fails=True)
    assert done.returncode != 0
    assert "terraform: plan failed" in done.stderr
    assert not [line for line in lines if "attach-disk" in line or "disks describe" in line]


@pytest.mark.parametrize("phase", ["check", "quiet", "target-up", "copy", "target-down"])
def test_a_failure_before_the_switch_starts_the_stack_again_on_the_object_store_disk(
    tmp_path, phase
):
    done, lines = _run_move(tmp_path, fail_phase=phase)
    assert done.returncode != 0
    assert not (tmp_path / "installed").exists()
    starts = [line for line in lines if "systemctl start provisa" in line]
    abandons = [line for line in lines if line.startswith("remote abandon")]
    if phase == "check":
        # Nothing was stopped, so nothing is started.
        assert not starts and not [line for line in lines if "systemctl stop" in line]
        assert not abandons
    else:
        assert len(starts) == 2, lines
        assert "starting the stack again on" in done.stderr
        # Once the target was started, it is removed and its data set aside.
        assert bool(abandons) == (phase not in ("quiet",)), lines
        if abandons:
            assert abandons[0] == f"remote abandon {_SRC} {_DST}"
            assert _at(lines, "remote abandon") < _at(lines, "systemctl start provisa")


def test_a_control_db_that_does_not_come_up_on_the_disk_fails_the_move(tmp_path):
    done, lines = _run_move(tmp_path, data_after=_OLD)
    assert done.returncode != 0
    assert f"keeps its data in '{_OLD}', not {_NEW}" in done.stderr
    # Past the switch nothing is undone by itself: rollback is its own, explicit step.
    assert not [line for line in lines if "systemctl start provisa" in line]
    assert not [line for line in lines if line.startswith("remote abandon")]


def test_a_disk_not_attached_to_the_coordinator_is_refused_before_anything_runs(tmp_path):
    done, lines = _run_move(tmp_path, users="")
    assert done.returncode != 0
    assert "provisa-saas-control-db is not attached to provisa-saas-coordinator" in done.stderr
    assert not [line for line in lines if line.startswith("remote ") or "systemctl" in line]


def test_a_move_already_made_is_refused(tmp_path):
    done, lines = _run_move(tmp_path, kept="yes")
    assert done.returncode != 0
    assert "is there from an earlier move" in done.stderr
    assert not [line for line in lines if line.startswith("remote ") or "systemctl" in line]


def test_an_unanswered_kept_compose_check_is_refused(tmp_path):
    done, lines = _run_move(tmp_path, kept="")
    assert done.returncode != 0
    assert "cannot tell whether" in done.stderr
    assert not [line for line in lines if "systemctl" in line]


def _rollback(tmp_path: Path, **kwargs) -> tuple[subprocess.CompletedProcess, list[str]]:
    # A moved node: control-db runs on the disk until the rollback reinstalls the kept compose.
    (tmp_path / "installed").write_text(f"- {_NEW}:/var/lib/postgresql/data\n")
    return _run_move(tmp_path, entry="do_rollback", **kwargs)


def test_rollback_puts_control_db_back_on_the_object_store_disk(tmp_path):
    done, lines = _rollback(tmp_path, kept="yes")
    assert done.returncode == 0, done.stderr
    order = [
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl stop provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl stop provisa"),
        _at(lines, "sudo cp /root/.provisa/control-db-moved/docker-compose.control-db.yml"),
        _at(lines, "recreate control-db on provisa-saas-coordinator"),
        _at(lines, "ssh provisa-saas-coordinator: sudo systemctl start provisa"),
        _at(lines, "ssh provisa-saas-sandbox: sudo systemctl start provisa"),
        _at(lines, "verify"),
    ]
    assert order == sorted(order), lines
    restore = lines[order[2]]
    # The disk's data is set aside, never deleted, so the next full boot refuses until a new move.
    assert f"sudo mv {_NEW} {_NEW}.rolled-back-$stamp" in restore
    assert (
        "sudo mv /root/.provisa/control-db-moved/docker-compose.control-db.yml "
        "/root/.provisa/control-db-moved/docker-compose.control-db.yml.rolled-back-$stamp"
    ) in restore
    assert "rm " not in restore


def test_rollback_refuses_a_node_that_was_never_moved(tmp_path):
    done, lines = _rollback(tmp_path, kept="no")
    assert done.returncode != 0
    assert "nothing to roll back to" in done.stderr
    assert not [line for line in lines if "systemctl" in line]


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


def test_the_target_runs_control_dbs_own_image():
    """The second server is the image control-db runs (pgvector), read from terraform's template."""
    on_coordinator = _function(_SCRIPT.read_text(), "on_coordinator")
    assert "sed -n 's/^    image: //p' \"$REPO/$CONTROL_DB_TEMPLATE\"" in on_coordinator
    assert re.search(r"^    image: pgvector/pgvector:pg16", _TEMPLATE.read_text(), re.M)
