# Copyright (c) 2026 Kenneth Stott
# Canary: 9ea3755c-31c6-4833-90c7-79ee1965b72b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Redshift fixture and scripts/redshift_e2e.py open the shared security group to their own run
and remove only that rule and the ones dead runs left: never a rule of a run in progress, nor one
anyone else made. What it made is deleted and read back gone. Its endpoint is ready
once it accepts every new connection, not once it has accepted one."""

from __future__ import annotations

import contextlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from tests.integration import cloud_run_tag
from tests.integration import redshift_cluster as rc


_PORT = 5439
_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
_LIVE = "20261214110000"  # an hour before _NOW: its run may still be going
_DEAD = "20261214090000"  # three hours before: past _ORPHAN_AGE


class _Ec2:
    """The inbound rules of one security group, as EC2 keeps them: one per source address and
    port, whatever its description."""

    def __init__(self, *rules: tuple[int, str, str | None], keeps: bool = False) -> None:
        self.rules = {(port, cidr): description for port, cidr, description in rules}
        self.keeps = keeps  # a revoke is answered and changes nothing

    def describe_security_groups(self, GroupIds):  # noqa: N803 - boto3's parameter name
        permissions = [
            {
                "IpProtocol": "tcp",
                "FromPort": port,
                "ToPort": port,
                "IpRanges": [
                    {"CidrIp": cidr} | ({} if description is None else {"Description": description})
                ],
            }
            for (port, cidr), description in self.rules.items()
        ]
        return {"SecurityGroups": [{"GroupId": GroupIds[0], "IpPermissions": permissions}]}

    def authorize_security_group_ingress(self, GroupId, IpPermissions):  # noqa: N803
        (permission,) = IpPermissions
        (source,) = permission["IpRanges"]
        key = (permission["FromPort"], source["CidrIp"])
        if key in self.rules:
            raise ClientError({"Error": {"Code": "InvalidPermission.Duplicate"}}, "Authorize")
        self.rules[key] = source["Description"]

    def revoke_security_group_ingress(self, GroupId, IpPermissions):  # noqa: N803
        (permission,) = IpPermissions
        for source in permission["IpRanges"]:
            key = (permission["FromPort"], source["CidrIp"])
            if key not in self.rules:
                raise ClientError({"Error": {"Code": "InvalidPermission.NotFound"}}, "Revoke")
            if not self.keeps:
                del self.rules[key]

    @property
    def sources(self) -> set[str]:
        return {cidr for _, cidr in self.rules}


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rc.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))


def _open(ec2, cidr, holder, now=_NOW):
    rc.open_rule(ec2, "sg-1", _PORT, cidr, holder, now=now)


def _close(ec2, holder, now=_NOW):
    rc.close_rules(ec2, ["sg-1"], _PORT, holder, now=now)


def test_a_rule_names_its_run_and_its_time(monkeypatch):
    monkeypatch.setattr(cloud_run_tag, "run_id", lambda: "gh-77")
    ec2 = _Ec2()
    _open(ec2, "1.1.1.1/32", rc.rule_holder(_LIVE))
    assert ec2.rules == {(_PORT, "1.1.1.1/32"): f"provisa-e2e gh-77-{_LIVE}"}


def test_a_run_starting_leaves_the_rule_of_a_run_in_progress():
    ec2 = _Ec2()
    _open(ec2, "1.1.1.1/32", f"gh-1-{_LIVE}")
    _open(ec2, "2.2.2.2/32", f"gh-2-{_LIVE}")
    assert ec2.sources == {"1.1.1.1/32", "2.2.2.2/32"}
    _close(ec2, f"gh-2-{_LIVE}")
    assert ec2.sources == {"1.1.1.1/32"}
    _close(ec2, f"gh-1-{_LIVE}")
    assert ec2.rules == {}


def test_a_run_starting_removes_dead_runs_rules_and_nobody_elses():
    others = {
        (_PORT, "4.4.4.4/32"): "someone else",
        (_PORT, "5.5.5.5/32"): None,
        (_PORT, "6.6.6.6/32"): "provisa-e2e-notes",
        (22, "7.7.7.7/32"): f"provisa-e2e gh-3-{_DEAD}",
    }
    ec2 = _Ec2(
        (_PORT, "1.1.1.1/32", f"provisa-e2e gh-1-{_DEAD}"),
        (_PORT, "2.2.2.2/32", "provisa-e2e"),  # from before rules carried their run
        *((port, cidr, description) for (port, cidr), description in others.items()),
    )
    _open(ec2, "3.3.3.3/32", f"gh-2-{_LIVE}")
    assert ec2.rules == others | {(_PORT, "3.3.3.3/32"): f"provisa-e2e gh-2-{_LIVE}"}


def test_a_dead_rule_for_this_runs_own_address_becomes_this_runs():
    ec2 = _Ec2((_PORT, "1.1.1.1/32", f"provisa-e2e gh-1-{_DEAD}"))
    _open(ec2, "1.1.1.1/32", f"gh-2-{_LIVE}")
    assert ec2.rules == {(_PORT, "1.1.1.1/32"): f"provisa-e2e gh-2-{_LIVE}"}


@pytest.mark.parametrize("first, last", [("gh-1", "gh-2"), ("gh-2", "gh-1")])
def test_runs_behind_one_address_share_its_rule_until_the_last_ends(first, last):
    ec2 = _Ec2()
    _open(ec2, "1.1.1.1/32", f"gh-1-{_LIVE}")
    _open(ec2, "1.1.1.1/32", f"gh-2-{_LIVE}")
    _close(ec2, f"{first}-{_LIVE}")
    assert ec2.rules == {(_PORT, "1.1.1.1/32"): f"provisa-e2e {last}-{_LIVE}"}
    _close(ec2, f"{last}-{_LIVE}")
    assert ec2.rules == {}


def test_a_rule_someone_else_made_for_this_address_is_used_and_left():
    ec2 = _Ec2((_PORT, "1.1.1.1/32", "someone else"))
    _open(ec2, "1.1.1.1/32", f"gh-1-{_LIVE}")
    _close(ec2, f"gh-1-{_LIVE}")
    assert ec2.rules == {(_PORT, "1.1.1.1/32"): "someone else"}


def test_a_rule_two_starting_runs_both_remove_is_no_error():
    ec2 = _Ec2()
    rc._revoke(ec2, "sg-1", _PORT, "1.1.1.1/32")
    assert ec2.rules == {}


def test_a_rule_still_there_after_its_removal_fails_by_name(clock):
    ec2 = _Ec2((_PORT, "1.1.1.1/32", f"provisa-e2e gh-1-{_LIVE}"), keeps=True)
    with pytest.raises(RuntimeError, match=r"sg-1:5439 .*1\.1\.1\.1/32.* still present"):
        _close(ec2, f"gh-1-{_LIVE}")


class _Serverless:
    """A Redshift Serverless API whose namespace outlives its delete by ``reads`` reads."""

    def __init__(self, reads: int) -> None:
        self.reads = reads
        self.deleted: list[str] = []

    def delete_workgroup(self, workgroupName):  # noqa: N803 - boto3's parameter name
        self.deleted.append(workgroupName)

    def delete_namespace(self, namespaceName):  # noqa: N803
        self.deleted.append(namespaceName)

    def _gone(self, operation: str) -> ClientError:
        return ClientError({"Error": {"Code": "ResourceNotFoundException"}}, operation)

    def get_workgroup(self, workgroupName):  # noqa: N803
        raise self._gone("GetWorkgroup")

    def get_namespace(self, namespaceName):  # noqa: N803
        if self.reads == 0:
            raise self._gone("GetNamespace")
        self.reads -= 1


def test_a_deleted_namespace_is_read_back_until_it_is_gone(clock):
    rss = _Serverless(reads=3)
    rc._finish_delete(rss, "wg", "ns")
    assert rss.deleted == ["wg", "ns"]
    assert rss.reads == 0


def test_a_namespace_still_there_fails_the_process_by_name(clock, monkeypatch, capsys):
    codes: list[int] = []
    monkeypatch.setattr(rc.os, "_exit", codes.append)
    rc._finish_delete(_Serverless(reads=10_000), "wg", "ns")
    assert codes == [1]
    assert "namespace ns still present" in capsys.readouterr().out


class _Endpoint:
    """An endpoint on one address that accepts some connections and drops others until
    ``settles_at``: what a fresh public workgroup does (warehouse run 49285830077)."""

    def __init__(self, now: list[float], settles_at: float) -> None:
        self.now = now
        self.settles_at = settles_at
        self.connects = 0

    def getaddrinfo(self, host, port, *_):
        return [(None, None, None, "", ("192.0.2.1", port))]

    def create_connection(self, address, timeout):
        self.connects += 1
        if self.now[0] < self.settles_at and self.connects % 3 == 0:
            self.now[0] += timeout
            raise TimeoutError("timed out")
        return contextlib.nullcontext()


def _endpoint(monkeypatch, settles_at: float) -> _Endpoint:
    now = [0.0]
    endpoint = _Endpoint(now, settles_at)
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rc.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(rc.socket, "getaddrinfo", endpoint.getaddrinfo)
    monkeypatch.setattr(rc.socket, "create_connection", endpoint.create_connection)
    monkeypatch.setattr(rc.atexit, "register", lambda *_: None)
    return endpoint


def test_an_endpoint_that_accepts_one_connection_and_drops_the_next_is_waited_for(monkeypatch):
    endpoint = _endpoint(monkeypatch, settles_at=200.0)
    rc._wait_tcp_ready("wg.example", 5439)
    assert endpoint.now[0] >= 200.0


def test_an_endpoint_that_never_stops_dropping_connections_fails_by_name(monkeypatch):
    _endpoint(monkeypatch, settles_at=float("inf"))
    with pytest.raises(RuntimeError, match=r"wg\.example:5439 did not accept every new connection"):
        rc._wait_tcp_ready("wg.example", 5439)


class _Aws:
    """The session both callers open: one Serverless API and one security group, shared by every
    run in the test."""

    def __init__(self) -> None:
        self.ec2 = _Ec2()
        self.workgroups: set[str] = set()

    def client(self, service):
        return self.ec2 if service == "ec2" else self

    def list_workgroups(self):
        return {}

    list_namespaces = list_workgroups

    def create_namespace(self, **_):
        pass

    def create_workgroup(self, workgroupName, **_):  # noqa: N803 - boto3's parameter name
        self.workgroups.add(workgroupName)

    def get_workgroup(self, workgroupName):  # noqa: N803
        if workgroupName not in self.workgroups:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetWorkgroup")
        return {
            "workgroup": {
                "status": "AVAILABLE",
                "endpoint": {"address": "wg.example", "port": _PORT},
                "securityGroupIds": ["sg-1"],
            }
        }

    def delete_workgroup(self, workgroupName):  # noqa: N803
        self.workgroups.discard(workgroupName)

    def delete_namespace(self, namespaceName):  # noqa: N803
        pass

    def get_namespace(self, namespaceName):  # noqa: N803
        raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetNamespace")


@pytest.fixture
def aws(monkeypatch):
    aws = _Aws()
    monkeypatch.delenv("REDSHIFT_HOST", raising=False)
    monkeypatch.setattr(rc, "_session", lambda: aws)
    monkeypatch.setattr(rc, "_egress_ip", lambda: "1.1.1.1")
    monkeypatch.setattr(rc, "_wait_tcp_ready", lambda host, port: None)
    monkeypatch.setattr(rc.atexit, "register", lambda *_: None)
    other = f"gh-9-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    aws.ec2.rules[(_PORT, "9.9.9.9/32")] = f"provisa-e2e {other}"
    return aws


def test_two_fixture_runs_at_once_each_keep_their_rule_until_their_own_end(aws, monkeypatch):
    runs = []
    for address in ("1.1.1.1", "2.2.2.2"):
        # Another process each: its own run id and address, and no cluster in its environment.
        monkeypatch.setattr(cloud_run_tag, "run_id", lambda address=address: f"local-{address}")
        monkeypatch.setattr(rc, "_egress_ip", lambda address=address: address)
        monkeypatch.delenv("REDSHIFT_HOST", raising=False)
        run = rc.redshift_cluster.__wrapped__()
        next(run)
        runs.append(run)
    first, second = runs
    assert aws.ec2.sources == {"1.1.1.1/32", "2.2.2.2/32", "9.9.9.9/32"}
    assert list(second) == []
    assert aws.ec2.sources == {"1.1.1.1/32", "9.9.9.9/32"}
    assert list(first) == []
    assert aws.ec2.sources == {"9.9.9.9/32"}


@pytest.fixture
def script(aws, monkeypatch, tmp_path):
    """scripts/redshift_e2e.py, loaded over the stand-in AWS."""
    monkeypatch.setenv("REDSHIFT_E2E_STATE_FILE", str(tmp_path / "state.json"))
    path = Path(__file__).resolve().parents[2] / "scripts" / "redshift_e2e.py"
    spec = importlib.util.spec_from_file_location("redshift_e2e_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_seed", lambda *_: None)
    return module


def test_the_script_opens_its_rule_on_up_and_removes_only_its_own_on_down(aws, script, capsys):
    script._up()
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["host"] == "wg.example"
    assert aws.ec2.sources == {"1.1.1.1/32", "9.9.9.9/32"}
    script._down()
    assert aws.ec2.sources == {"9.9.9.9/32"}
    assert aws.workgroups == set()
    assert not script._STATE_FILE.exists()


def test_an_up_that_fails_after_opening_its_rule_removes_it(aws, script, monkeypatch):
    def unreachable(host, port):
        raise RuntimeError("never reachable")

    monkeypatch.setattr(script, "_wait_tcp_ready", unreachable)
    with pytest.raises(RuntimeError, match="never reachable"):
        script._up()
    assert aws.ec2.sources == {"9.9.9.9/32"}


def test_a_rule_that_cannot_be_removed_still_deletes_the_scripts_cluster(aws, script, clock):
    script._up()
    aws.ec2.keeps = True
    with pytest.raises(RuntimeError, match="still present"):
        script._down()
    assert aws.workgroups == set()
    assert script._STATE_FILE.exists()
