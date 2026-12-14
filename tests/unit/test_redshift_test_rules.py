# Copyright (c) 2026 Kenneth Stott
# Canary: 9ea3755c-31c6-4833-90c7-79ee1965b72b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Redshift fixture removes only the inbound rules it added: the ones on its port carrying
its description, never a rule anyone else made. What it made is deleted and read back gone. Its endpoint is ready
once it accepts every new connection, not once it has accepted one."""

from __future__ import annotations

import contextlib

import pytest
from botocore.exceptions import ClientError

from tests.integration import redshift_cluster as rc


class _Ec2:
    def __init__(self, permissions):
        self.permissions = permissions
        self.revoked: list[dict] = []

    def describe_security_groups(self, GroupIds):  # noqa: N803 - boto3's parameter name
        return {"SecurityGroups": [{"GroupId": GroupIds[0], "IpPermissions": self.permissions}]}

    def revoke_security_group_ingress(self, GroupId, IpPermissions):  # noqa: N803
        self.revoked.append({"GroupId": GroupId, "IpPermissions": IpPermissions})


def _perm(port, *ranges):
    return {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": list(ranges)}


def test_only_its_own_rules_on_its_port_are_found():
    ec2 = _Ec2(
        [
            _perm(
                5439,
                {"CidrIp": "1.1.1.1/32", "Description": "provisa-e2e"},
                {"CidrIp": "2.2.2.2/32", "Description": "someone else"},
                {"CidrIp": "3.3.3.3/32"},
            ),
            _perm(22, {"CidrIp": "4.4.4.4/32", "Description": "provisa-e2e"}),
        ]
    )
    assert rc._our_rules(ec2, "sg-1", 5439) == ["1.1.1.1/32"]


def test_revoking_names_exactly_the_cidrs_given_and_nothing_when_none():
    ec2 = _Ec2([])
    rc._revoke(ec2, "sg-1", 5439, [])
    assert ec2.revoked == []
    rc._revoke(ec2, "sg-1", 5439, ["1.1.1.1/32"])
    (call,) = ec2.revoked
    assert call["GroupId"] == "sg-1"
    assert call["IpPermissions"] == [_perm(5439, {"CidrIp": "1.1.1.1/32"})]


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


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rc.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))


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
