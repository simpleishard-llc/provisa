# Copyright (c) 2026 Kenneth Stott
# Canary: b1c74e05-3d92-4a6f-8e10-27fd9c4a6b83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An ephemeral AWS Redshift Serverless cluster, provisioned as a pytest fixture.

Why a fixture and not a wrapper script
--------------------------------------
Redshift is AWS-only and BILLABLE, so unlike every self-provisioning source (cassandra, exasol,
clickhouse) it cannot live in docker-compose and must not be left standing. The obvious shape — a
script that provisions, shells out to pytest, and deletes — puts the cluster up *before* pytest
starts, which means it stands through the entire isolated-stack bring-up: ``pytest_collection_finish``
(``tests/conftest.py:450``) waits on ``acquire_stack_slot()`` and then boots Trino and friends, and
on a busy Docker VM that is tens of minutes of a live cluster doing nothing.

As a session fixture it is provisioned at first *test setup* instead, which is strictly after the
compose stack is healthy, so the cluster's lifetime is the tests and nothing else.

Teardown runs from a ``finally`` and is idempotent, so a failing assertion, an errored fixture, or
Ctrl-C still deletes both resources. For the case it cannot cover — SIGKILL, a lost machine —
``reap_orphans`` deletes anything left behind by an earlier run, and is called at provision time so
every run cleans up after the last one.

Credentials live in the project's ``.env``, never ``~/.aws``:

    REDSHIFT_AWS_ACCESS_KEY_ID=AKIA...
    REDSHIFT_AWS_SECRET_ACCESS_KEY=...
    REDSHIFT_AWS_REGION=us-east-1

The ``REDSHIFT_AWS_`` prefix is required, not cosmetic. Plain ``AWS_ACCESS_KEY_ID`` /
``AWS_SECRET_ACCESS_KEY`` / ``AWS_ENDPOINT_OVERRIDE`` / ``AWS_REGION`` are already taken in that
file by Cloudflare R2; reusing those names would authenticate against the wrong service. Every
credential is passed to ``boto3.Session`` explicitly so boto3's own environment and shared-config
resolution is never reached and the R2 values cannot leak in.
"""

from __future__ import annotations

import atexit
import os
import secrets
import socket
import ssl
import string
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
import certifi
import pytest
from botocore.exceptions import ClientError
from dotenv import dotenv_values

from tests.env_creds import env_file
from tests.workflow_log import masked

_ENV_FILE = env_file()

_PREFIX = "provisa-e2e"
_DB = "dev"
_ADMIN_USER = "provisa"
_BASE_CAPACITY_RPU = 8  # Serverless minimum; anything larger only raises the per-second rate.
_AVAILABLE_TIMEOUT_S = 900
_DELETE_TIMEOUT_S = 900
_RULE_GONE_TIMEOUT_S = 60
# GetWorkgroup reporting AVAILABLE means the control plane finished creating the workgroup, not
# that the data-plane endpoint is reachable yet — DNS + ENI attachment + security-group propagation
# trail behind that status flip, which was surfacing as a bare `psycopg2.OperationalError: ...
# Operation timed out` in _seed_redshift() (REQ-1097 seeding). Measured directly (an isolated run of
# this fixture): a 180s budget was not enough — a fresh public workgroup endpoint took longer than
# that to become internet-reachable after AVAILABLE. Run 49285830077: first accepted about 160s in,
# and still dropping connections 150s after that; the settled time below comes on top.
_TCP_READY_TIMEOUT_S = 600
# The endpoint is reachable once it has accepted every new connection for this long.
_TCP_SETTLED_S = 60
_CONNECTS_PER_ROUND = 8
# A run that outlives this is dead, not slow: the whole session (stack boot included) is well
# under an hour, and anything older is debris from a killed process that is still billing.
_ORPHAN_AGE = timedelta(hours=2)

_AWS_KEYS = ("REDSHIFT_AWS_ACCESS_KEY_ID", "REDSHIFT_AWS_SECRET_ACCESS_KEY")
_ENV_KEYS = (
    "REDSHIFT_HOST",
    "REDSHIFT_PORT",
    "REDSHIFT_DATABASE",
    "REDSHIFT_USER",
    "REDSHIFT_PASSWORD",
)


def _conf() -> dict[str, str | None]:
    """.env plus the process environment, with the exported environment winning.

    The override direction lets a rotated key be tried without editing the file; ``.env`` is the
    normal source.
    """
    # No .env at all is a process whose credentials are exported (CI): the environment alone.
    return {**(dotenv_values(_ENV_FILE) if _ENV_FILE is not None else {}), **os.environ}


def have_aws_creds() -> bool:
    conf = _conf()
    return all(conf.get(k) for k in _AWS_KEYS)


def _session() -> boto3.Session:
    conf = _conf()
    missing = [k for k in _AWS_KEYS if not conf.get(k)]
    if missing:
        raise RuntimeError(
            f"{', '.join(missing)} not set in {_ENV_FILE} — create an AWS IAM user with "
            "scripts/redshift-e2e-iam-policy.json attached and put its access key there. The "
            "REDSHIFT_AWS_ prefix is required: plain AWS_* in this .env belongs to Cloudflare R2."
        )
    return boto3.Session(
        aws_access_key_id=conf["REDSHIFT_AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=conf["REDSHIFT_AWS_SECRET_ACCESS_KEY"],
        region_name=conf.get("REDSHIFT_AWS_REGION") or "us-east-1",
    )


def _password() -> str:
    """A Redshift-legal admin password: upper+lower+digit required, ``/ " @`` and space rejected."""
    body = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(24))
    return masked(f"Pv{body}9x")


def _egress_ip() -> str:
    # certifi's bundle explicitly, not the interpreter default: the python.org framework build has
    # no system CA store wired up, so a default-context urlopen fails CERTIFICATE_VERIFY_FAILED.
    # certifi is already present as a botocore dependency.
    ctx = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=15, context=ctx) as resp:
        return resp.read().decode().strip()


def _run_tags() -> list[dict[str, str]]:
    """The run's tag (tests/integration/cloud_run_tag.py), as Redshift Serverless takes tags: the
    cloud audit keeps a namespace or workgroup only while its run is in progress."""
    from tests.integration.cloud_run_tag import run_tags

    return [{"key": k, "value": v} for k, v in run_tags().items()]


def _stamp_of(name: str) -> datetime | None:
    """The UTC creation time encoded in a ``provisa-e2e[-wg]-<YYYYmmddHHMMSS>`` name.

    Read from the name rather than the API's creationDate so a namespace and its workgroup are
    judged by the same instant, and so a name this repo did not create parses to None and is left
    alone.
    """
    tail = name.rsplit("-", 1)[-1]
    try:
        return datetime.strptime(tail, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def reap_orphans(rss: Any, *, now: datetime) -> None:
    """Delete ``provisa-e2e-*`` resources older than ``_ORPHAN_AGE``.

    Covers the one case the ``finally`` cannot: a SIGKILL between provision and teardown leaves a
    namespace billing for managed storage indefinitely. Age-gated so a concurrently running
    session's cluster is never deleted out from under it.
    """
    for wg in rss.list_workgroups().get("workgroups", []):
        name = wg["workgroupName"]
        stamp = _stamp_of(name)
        if name.startswith(_PREFIX) and stamp and now - stamp > _ORPHAN_AGE:
            print(f"reaping orphaned workgroup {name}", flush=True)
            _delete_workgroup(rss, name)
    for ns in rss.list_namespaces().get("namespaces", []):
        name = ns["namespaceName"]
        stamp = _stamp_of(name)
        if name.startswith(_PREFIX) and stamp and now - stamp > _ORPHAN_AGE:
            print(f"reaping orphaned namespace {name}", flush=True)
            _delete_namespace(rss, name)


def rule_holder(stamp: str) -> str:
    """What an inbound rule's description names this run by: its id and its time, ``stamp``."""
    from tests.integration.cloud_run_tag import run_id

    return f"{run_id()}-{stamp}"


def _our_rules(ec2: Any, group_id: str, port: int) -> dict[str, list[str]]:
    """The inbound rules on ``port`` that these tests added to ``group_id``, and no other rule:
    the source address of each and the runs holding it (``rule_holder``). One written before
    rules named their run has none."""
    (group,) = ec2.describe_security_groups(GroupIds=[group_id])["SecurityGroups"]
    rules: dict[str, list[str]] = {}
    for perm in group["IpPermissions"]:
        if (perm.get("IpProtocol"), perm.get("FromPort"), perm.get("ToPort")) != (
            "tcp",
            port,
            port,
        ):
            continue
        for source in perm.get("IpRanges", []):
            prefix, *holders = source.get("Description", "").split(" ")
            if prefix == _PREFIX:
                rules[source["CidrIp"]] = holders
    return rules


def _live(holders: list[str], now: datetime) -> list[str]:
    """The holders whose run may still be in progress: those no older than ``_ORPHAN_AGE``."""
    stamps = [(holder, _stamp_of(holder)) for holder in holders]
    return [holder for holder, stamp in stamps if stamp and now - stamp <= _ORPHAN_AGE]


def _authorize(ec2: Any, group_id: str, port: int, cidr: str, holders: list[str]) -> None:
    """Let ``cidr`` in to ``port`` of ``group_id``, in the name of ``holders``."""
    print(f"== authorizing {cidr} -> {group_id}:{port} ==", flush=True)
    source = {"CidrIp": cidr, "Description": " ".join([_PREFIX, *holders])}
    try:
        ec2.authorize_security_group_ingress(
            GroupId=group_id,
            IpPermissions=[
                {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [source]}
            ],
        )
    except ClientError as exc:
        # The address is let in already, by a rule that is not these tests' to change.
        if exc.response["Error"]["Code"] != "InvalidPermission.Duplicate":
            raise


def _revoke(ec2: Any, group_id: str, port: int, cidr: str) -> None:
    """Remove the inbound rule for ``cidr`` on ``port`` from ``group_id``."""
    print(f"== revoking {cidr} -> {group_id}:{port} ==", flush=True)
    try:
        ec2.revoke_security_group_ingress(
            GroupId=group_id,
            IpPermissions=[
                {
                    "IpProtocol": "tcp",
                    "FromPort": port,
                    "ToPort": port,
                    "IpRanges": [{"CidrIp": cidr}],
                }
            ],
        )
    except ClientError as exc:
        # Another run starting at the same time removed the same dead rule first.
        if exc.response["Error"]["Code"] != "InvalidPermission.NotFound":
            raise


def open_rule(ec2: Any, group_id: str, port: int, cidr: str, holder: str, *, now: datetime) -> None:
    """Let ``cidr`` in to ``port`` of ``group_id`` for the run ``holder``.

    Every run uses the same security group. A rule whose runs are all dead is removed, or the
    group fills to its rule limit (RulesPerSecurityGroupLimitExceeded); a rule of a run that may
    be in progress stays. The group holds one rule per address, so a run behind the same address
    as a live one joins its rule. The rule is replaced to do so: the description is all that
    changes, and the tests' AWS user may not edit one in place.
    """
    rules = _our_rules(ec2, group_id, port)
    sharing = _live(rules.get(cidr, []), now)
    for address, holders in rules.items():
        if address == cidr or not _live(holders, now):
            _revoke(ec2, group_id, port, address)
    _authorize(ec2, group_id, port, cidr, [*sharing, holder])


def close_rules(ec2: Any, group_ids: list[str], port: int, holder: str, *, now: datetime) -> None:
    """Take the run ``holder`` off its rules on ``port`` and read them back: a rule no other live
    run holds is removed. Raises when the run still holds one."""
    for group_id in group_ids:
        for cidr, holders in _our_rules(ec2, group_id, port).items():
            if holder in holders:
                _revoke(ec2, group_id, port, cidr)
                others = [h for h in _live(holders, now) if h != holder]
                if others:
                    _authorize(ec2, group_id, port, cidr, others)
        deadline = time.monotonic() + _RULE_GONE_TIMEOUT_S
        while left := [c for c, hs in _our_rules(ec2, group_id, port).items() if holder in hs]:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"{group_id}:{port} rule for {', '.join(left)} ({holder}) still present: "
                    "REMOVE IT MANUALLY"
                )
            time.sleep(2)


def _wait_available(rss: Any, workgroup: str) -> dict:
    deadline = time.monotonic() + _AVAILABLE_TIMEOUT_S
    status = "PENDING"
    while time.monotonic() < deadline:
        try:
            wg = rss.get_workgroup(workgroupName=workgroup)["workgroup"]
        except ClientError:
            time.sleep(10)
            continue
        status = wg["status"]
        if status == "AVAILABLE":
            return wg
        time.sleep(10)
    raise RuntimeError(
        f"workgroup {workgroup} not AVAILABLE within {_AVAILABLE_TIMEOUT_S}s (status={status})"
    )


def _refused(addresses: list[str], port: int) -> dict[str, OSError]:
    """The addresses that did not accept every one of ``_CONNECTS_PER_ROUND`` new connections."""
    refused: dict[str, OSError] = {}
    for address in addresses:
        try:
            for _ in range(_CONNECTS_PER_ROUND):
                with socket.create_connection((address, port), timeout=5):
                    pass
        except OSError as exc:
            refused[address] = exc
    return refused


def _wait_tcp_ready(host: str, port: int) -> None:
    """Block until the endpoint accepts every new connection, for ``_TCP_SETTLED_S`` on end.

    Called after GetWorkgroup reports AVAILABLE and the security-group rule is authorized — status
    AVAILABLE only means the control plane is done, not that DNS/ENI/security-group propagation to
    the data-plane endpoint has finished (see _TCP_READY_TIMEOUT_S above). That propagation is not
    one step: for minutes after the endpoint first accepts a connection it still drops others.
    Warehouse run 39087576400: SHOW SCHEMAS answered, SHOW TABLES 13s later "Connect timed out".
    Run 49285830077: the one address the name resolves to accepted this wait's connection and the
    runtime's first, then dropped its next for the two minutes the client tried. So one accepted
    connection proves nothing: each address takes several new ones a round (each from its own
    source port), and one dropped starts the settled time again.
    """
    start = time.monotonic()
    deadline = start + _TCP_READY_TIMEOUT_S
    settled_since: float | None = None
    refused: dict[str, OSError] = {}
    history: list[str] = []
    while time.monotonic() < deadline:
        addresses = sorted(
            {
                str(info[4][0])
                for info in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            }
        )
        round_start = time.monotonic()
        refused = _refused(addresses, port)
        if refused:
            if settled_since is not None or not history:
                history.append(f"dropping at {round_start - start:.0f}s")
            settled_since = None
        else:
            if settled_since is None:
                settled_since = round_start
                history.append(f"accepting at {round_start - start:.0f}s")
            if time.monotonic() - settled_since >= _TCP_SETTLED_S:
                # At exit, where a passing run's log shows it too.
                atexit.register(print, f"== {host} reachability: {', '.join(history)} ==")
                return
        time.sleep(2)
    raise RuntimeError(
        f"{host}:{port} did not accept every new connection for {_TCP_SETTLED_S}s on end within "
        f"{_TCP_READY_TIMEOUT_S}s: {', '.join(history)}; last dropped: {refused}"
    )


def _ask(delete: Callable[[], object]) -> ClientError | None:
    """Ask AWS for ``delete``: its refusal, or None when the delete is under way or already done."""
    try:
        delete()
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            return exc
    return None


def _finish_delete(rss: Any, workgroup: str, namespace: str) -> None:
    """Both deleted and read back gone; one still there fails the process. Run at interpreter exit,
    where an exception is printed and the exit code stays the tests' own, so the process is ended
    with its own failure: a lane never passes over a cluster that may be billing."""
    try:
        _delete_workgroup(rss, workgroup)
        _delete_namespace(rss, namespace)
    except Exception as exc:  # noqa: BLE001 -- printed, and the process fails
        print(f"redshift teardown failed: {exc}", flush=True)
        sys.stderr.flush()
        os._exit(1)
    print("== redshift teardown done: workgroup and namespace read back gone ==", flush=True)


def _delete_until_gone(delete: Callable[[], object], read: Callable[[], object], what: str) -> None:
    """Delete ``what`` and wait until ``read`` answers that it does not exist; raises when it is
    still there.

    AWS refuses a delete while an operation runs on the resource (ConflictException: "Try deleting
    the namespace again later"), and a namespace still has one for a while after its workgroup
    reads gone. A refused delete deletes nothing, so it is asked for until AWS takes it.
    """
    deadline = time.monotonic() + _DELETE_TIMEOUT_S
    said = ""
    refusal = _ask(delete)
    while True:
        if refusal is not None and str(refusal) != said:
            said = str(refusal)
            print(f"deleting {what}: {said}", flush=True)
        try:
            read()
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                return
            print(f"reading {what}: {exc}", flush=True)
        if time.monotonic() >= deadline:
            break
        time.sleep(10)
        if refusal is not None:
            refusal = _ask(delete)
    why = "" if refusal is None else f" (its delete is refused: {refusal})"
    raise RuntimeError(f"{what} still present{why}: DELETE IT MANUALLY, it may be billing")


def _delete_workgroup(rss: Any, workgroup: str) -> None:
    # The namespace cannot be deleted while a workgroup still references it, so block until gone.
    _delete_until_gone(
        lambda: rss.delete_workgroup(workgroupName=workgroup),
        lambda: rss.get_workgroup(workgroupName=workgroup),
        f"workgroup {workgroup}",
    )


def _delete_namespace(rss: Any, namespace: str) -> None:
    # No finalSnapshotName/finalSnapshotRetentionPeriod: omitting both is what suppresses the
    # final snapshot. Passing a retention of 0 without a name is rejected by the API, and a
    # rejected delete would leave the namespace standing and billing for managed storage.
    _delete_until_gone(
        lambda: rss.delete_namespace(namespaceName=namespace),
        lambda: rss.get_namespace(namespaceName=namespace),
        f"namespace {namespace}",
    )


@pytest.fixture(scope="session")
def redshift_cluster():
    """Provision a Serverless workgroup, export ``REDSHIFT_*``, delete both on the way out.

    Session-scoped so the source e2e and the pipeline e2e share one cluster: the billable window
    is one provision/delete pair for the whole run, not one per test file.

    A pre-set ``REDSHIFT_HOST`` pins a standing cluster: nothing is created, so nothing is deleted
    either — this must never delete a cluster it did not create. Same rule as ``synapse_lane`` in
    ``tests/integration/synapse_provision.py``.
    """
    if os.environ.get("REDSHIFT_HOST"):
        yield {
            "host": os.environ["REDSHIFT_HOST"],
            "port": int(os.environ["REDSHIFT_PORT"]),
            "database": os.environ["REDSHIFT_DATABASE"],
        }
        return

    session = _session()
    rss = session.client("redshift-serverless")
    ec2 = session.client("ec2")

    now = datetime.now(timezone.utc)
    reap_orphans(rss, now=now)

    # Stamped per run so a leaked cluster from an earlier aborted run can never collide with, or be
    # silently reused by, this one — reuse would also mean querying its stale seed data.
    stamp = now.strftime("%Y%m%d%H%M%S")
    namespace, workgroup = f"{_PREFIX}-{stamp}", f"{_PREFIX}-wg-{stamp}"
    password = _password()

    print(f"== provisioning redshift namespace {namespace} ==", flush=True)
    rss.create_namespace(
        namespaceName=namespace,
        dbName=_DB,
        adminUsername=_ADMIN_USER,
        adminUserPassword=password,
        tags=_run_tags(),
    )
    prior = {k: os.environ.get(k) for k in _ENV_KEYS}
    holder = rule_holder(stamp)
    opened: list[tuple[str, int]] = []  # (group, port) of this run's rules: closed at teardown
    try:
        print(
            f"== provisioning workgroup {workgroup} ({_BASE_CAPACITY_RPU} RPU, public) ==",
            flush=True,
        )
        rss.create_workgroup(
            workgroupName=workgroup,
            namespaceName=namespace,
            baseCapacity=_BASE_CAPACITY_RPU,
            publiclyAccessible=True,
            tags=_run_tags(),
        )
        wg = _wait_available(rss, workgroup)
        endpoint = wg["endpoint"]["address"]
        port = int(wg["endpoint"]["port"])

        # Redshift's default VPC security group does not allow inbound 5439. Scope the rule to this
        # host's egress IP: an 0.0.0.0/0 rule on a public database endpoint is a live exposure for
        # as long as the cluster stands. The isolated Trino container reaches Redshift out through
        # this same NAT address, so one rule covers both the seeding client and the engine.
        my_ip = _egress_ip()
        for group_id in wg["securityGroupIds"]:
            opened.append((group_id, port))
            open_rule(ec2, group_id, port, f"{my_ip}/32", holder, now=datetime.now(timezone.utc))

        print(f"== waiting for TCP reachability at {endpoint}:{port} ==", flush=True)
        _wait_tcp_ready(endpoint, port)

        os.environ["REDSHIFT_HOST"] = endpoint
        os.environ["REDSHIFT_PORT"] = str(port)
        os.environ["REDSHIFT_DATABASE"] = _DB
        os.environ["REDSHIFT_USER"] = _ADMIN_USER
        os.environ["REDSHIFT_PASSWORD"] = password
        print(f"== redshift ready at {endpoint}:{port} ==", flush=True)
        yield {"host": endpoint, "port": port, "database": _DB}
    finally:
        for key, value in prior.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        # Deleting a workgroup takes minutes, and this teardown runs inside the last test's
        # teardown, under that test's own pytest-timeout (warehouse run 39087576400: the
        # BigQuery test after it failed at 900s, blocked here). The delete is asked for now and
        # waited for at interpreter exit, which no test's timeout bounds.
        print(f"== deleting {workgroup} / {namespace} (finished at exit) ==", flush=True)
        if refusal := _ask(lambda: rss.delete_workgroup(workgroupName=workgroup)):
            print(f"deleting workgroup {workgroup}: {refusal}", flush=True)
        atexit.register(_finish_delete, rss, workgroup, namespace)
        # Last, so a rule that will not go fails the run with the cluster's delete already asked for.
        for group_id, rule_port in opened:
            close_rules(ec2, [group_id], rule_port, holder, now=datetime.now(timezone.utc))
