# Copyright (c) 2026 Kenneth Stott
# Canary: 1d549658-81bd-4d27-8d86-b06be147e002
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CLI bridge to the ephemeral Redshift Serverless fixture, for callers outside pytest (REQ-1730).

`tests/integration/redshift_cluster.py`'s `redshift_cluster` fixture is pytest-scoped (a
generator), so nothing outside a pytest session can provision/tear down through it directly — the
Playwright-side `engine-swap.spec.ts` reboot harness needs exactly that (provision once in
`beforeAll`, register against it, survive a real backend kill+restart, tear down in `afterAll`).
Rather than reimplementing namespace/workgroup/security-group provisioning a second time, this
reuses `redshift_cluster.py`'s own module-level functions directly (`_session`, `_password`,
`reap_orphans`, `_run_tags`, `_wait_available`, `open_rule`, `close_rules`, `_wait_tcp_ready`,
`_delete_workgroup`, `_delete_namespace`) —
the only new code here is the CLI plumbing and the state file that lets `up` and `down` be two
separate process invocations from a shell/Node caller instead of one Python generator's two halves.

    python3 scripts/redshift_e2e.py up    # provisions, seeds public.provisa_widgets_e2e, prints
                                           # {"host": ..., "port": ..., "database": ..., ...} JSON,
                                           # writes the same plus resource names to the state file;
                                           # one that fails deletes what it made
    python3 scripts/redshift_e2e.py down  # reads the state file, deletes workgroup+namespace
                                           # and this run's inbound rule

State file location: $REDSHIFT_E2E_STATE_FILE, default /tmp/redshift_e2e_state.json. It names the
cluster before the cluster is asked for and goes once the cluster is read back gone, so whatever
stops `up`, `down` (or the next `up`) deletes what it left. `down` is a no-op (not an error) if the
state file is missing: nothing was asked for, so it is always safe to call from a test's `afterAll`.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))

from tests.integration.redshift_cluster import (  # noqa: E402
    _ADMIN_USER,
    _AVAILABLE_TIMEOUT_S,
    _DB,
    _PREFIX,
    _delete_namespace,
    _delete_workgroup,
    _password,
    _run_tags,
    _session,
    _wait_available,
    _wait_tcp_ready,
    _egress_ip,
    close_rules,
    open_rule,
    reap_orphans,
    rule_holder,
)

_STATE_FILE = Path(os.environ.get("REDSHIFT_E2E_STATE_FILE", "/tmp/redshift_e2e_state.json"))
_SCHEMA = "public"
_TABLE = "provisa_widgets_e2e"
_WIDGETS = [(1, "Widget A"), (2, "Widget B"), (3, "Widget C")]


def _seed(host: str, port: int, database: str, user: str, password: str) -> None:
    import psycopg2

    deadline = time.monotonic() + 120
    conn = None
    while conn is None:
        try:
            conn = psycopg2.connect(
                host=host,
                port=port,
                dbname=database,
                user=user,
                password=password,
                connect_timeout=10,
            )
        except psycopg2.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(f"DROP TABLE IF EXISTS {_SCHEMA}.{_TABLE}")
        cur.execute(f"CREATE TABLE {_SCHEMA}.{_TABLE} (id INTEGER, name VARCHAR(64))")
        for wid, name in _WIDGETS:
            cur.execute(f"INSERT INTO {_SCHEMA}.{_TABLE} (id, name) VALUES (%s, %s)", (wid, name))
        cur.close()
    finally:
        conn.close()


def _save(state: dict[str, Any]) -> None:
    _STATE_FILE.write_text(json.dumps(state))


def _workgroup_status(rss: Any, workgroup: str) -> str | None:
    """The workgroup's status, or None when there is no such workgroup."""
    try:
        return rss.get_workgroup(workgroupName=workgroup)["workgroup"]["status"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        return None


def _delete_cluster(rss: Any, workgroup: str, namespace: str) -> None:
    """Delete both and read them back; raises, naming it, when one is still there."""
    # AWS refuses to delete a workgroup it is still creating.
    deadline = time.monotonic() + _AVAILABLE_TIMEOUT_S
    while _workgroup_status(rss, workgroup) == "CREATING" and time.monotonic() < deadline:
        time.sleep(10)
    _delete_workgroup(rss, workgroup)
    _delete_namespace(rss, namespace)


def _tear_down(rss: Any, ec2: Any, state: dict[str, Any]) -> None:
    """Remove everything ``state`` names, made or not, and then the state file. It stays until all
    of it is read back gone: `down` can be run again."""
    print(
        f"== deleting {state['workgroup']} / {state['namespace']} ==", file=sys.stderr, flush=True
    )
    try:
        if "port" in state:  # known before a rule is opened: without it there is none
            close_rules(
                ec2,
                state["security_groups"],
                state["port"],
                state["rule_holder"],
                now=datetime.now(timezone.utc),
            )
    finally:
        # The cluster bills, so it goes whatever became of the rule.
        _delete_cluster(rss, state["workgroup"], state["namespace"])
    _STATE_FILE.unlink()


def _provision(rss: Any, ec2: Any, state: dict[str, Any]) -> None:
    """Make the cluster ``state`` names, let this host in and seed it, adding to ``state`` what
    each step learns."""
    password = _password()
    namespace, workgroup = state["namespace"], state["workgroup"]
    print(f"== provisioning redshift namespace {namespace} ==", file=sys.stderr, flush=True)
    rss.create_namespace(
        namespaceName=namespace,
        dbName=_DB,
        adminUsername=_ADMIN_USER,
        adminUserPassword=password,
        tags=_run_tags(),
    )
    print(f"== provisioning workgroup {workgroup} ==", file=sys.stderr, flush=True)
    rss.create_workgroup(
        workgroupName=workgroup,
        namespaceName=namespace,
        baseCapacity=8,
        publiclyAccessible=True,
        tags=_run_tags(),
    )
    wg = _wait_available(rss, workgroup)
    endpoint = wg["endpoint"]["address"]
    port = int(wg["endpoint"]["port"])

    state |= {"security_groups": wg["securityGroupIds"], "port": port}
    _save(state)
    my_ip = _egress_ip()
    for group_id in state["security_groups"]:
        open_rule(
            ec2,
            group_id,
            port,
            f"{my_ip}/32",
            state["rule_holder"],
            now=datetime.now(timezone.utc),
        )

    print(f"== waiting for TCP reachability at {endpoint}:{port} ==", file=sys.stderr, flush=True)
    _wait_tcp_ready(endpoint, port)

    print("== seeding public.provisa_widgets_e2e ==", file=sys.stderr, flush=True)
    _seed(endpoint, port, _DB, _ADMIN_USER, password)

    state |= {"host": endpoint, "database": _DB, "user": _ADMIN_USER, "password": password}
    _save(state)


def _up() -> None:
    session = _session()
    rss = session.client("redshift-serverless")
    ec2 = session.client("ec2")

    # Idempotency guard (REQ-1730): playwright.config.ts's global `retries: 1` re-invokes a failed
    # test's `beforeAll` on a FRESH worker without ever calling the failed attempt's `afterAll` —
    # reproduced live, two full Serverless workgroups billing simultaneously from one retried test.
    # The state file survives across worker processes within the same run (unlike in-memory
    # state), so a retry that finds one already there reuses it instead of provisioning a second.
    if _STATE_FILE.exists():
        state = json.loads(_STATE_FILE.read_text())
        # "host" is written last: without it the `up` that wrote the file was killed on its way.
        if "host" in state and _workgroup_status(rss, state["workgroup"]) == "AVAILABLE":
            print(
                f"== reusing already-provisioned {state['workgroup']} (retry) ==",
                file=sys.stderr,
                flush=True,
            )
            print(json.dumps(state))
            return
        print(
            f"== state file points at unusable {state['workgroup']}: removing what is left ==",
            file=sys.stderr,
            flush=True,
        )
        _tear_down(rss, ec2, state)

    now = datetime.now(timezone.utc)
    reap_orphans(rss, now=now)

    stamp = now.strftime("%Y%m%d%H%M%S")
    state = {
        "namespace": f"{_PREFIX}-{stamp}",
        "workgroup": f"{_PREFIX}-wg-{stamp}",
        "rule_holder": rule_holder(stamp),
    }
    _save(state)
    try:
        _provision(rss, ec2, state)
    except BaseException:
        _tear_down(rss, ec2, state)
        raise
    print(json.dumps(state))


def _down() -> None:
    if not _STATE_FILE.exists():
        print("no state file, nothing to tear down", file=sys.stderr, flush=True)
        return
    session = _session()
    _tear_down(
        session.client("redshift-serverless"),
        session.client("ec2"),
        json.loads(_STATE_FILE.read_text()),
    )
    print("== redshift teardown done ==", file=sys.stderr, flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("up", "down"):
        print("usage: redshift_e2e.py <up|down>", file=sys.stderr)
        sys.exit(1)
    (_up if sys.argv[1] == "up" else _down)()
