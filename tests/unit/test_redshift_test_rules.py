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

    def __init__(self, reads: int, refusals: dict[str, int] | None = None) -> None:
        self.reads = reads
        self.refusals = dict(refusals or {})  # how many deletes of a name AWS refuses first
        self.deleted: list[str] = []

    def _delete(self, name: str, operation: str) -> None:
        if self.refusals.get(name):
            self.refusals[name] -= 1
            message = "There is an operation running on it. Try again later."
            raise ClientError(
                {"Error": {"Code": "ConflictException", "Message": message}}, operation
            )
        self.deleted.append(name)

    def delete_workgroup(self, workgroupName):  # noqa: N803 - boto3's parameter name
        self._delete(workgroupName, "DeleteWorkgroup")

    def delete_namespace(self, namespaceName):  # noqa: N803
        self._delete(namespaceName, "DeleteNamespace")

    def _gone(self, operation: str) -> ClientError:
        return ClientError({"Error": {"Code": "ResourceNotFoundException"}}, operation)

    def get_workgroup(self, workgroupName):  # noqa: N803
        if not self.refusals.get(workgroupName):
            raise self._gone("GetWorkgroup")

    def get_namespace(self, namespaceName):  # noqa: N803
        if namespaceName in self.deleted:
            if self.reads == 0:
                raise self._gone("GetNamespace")
            self.reads -= 1


def test_a_deleted_namespace_is_read_back_until_it_is_gone(clock):
    rss = _Serverless(reads=3)
    rc._finish_delete(rss, "wg", "ns")
    assert rss.deleted == ["wg", "ns"]
    assert rss.reads == 0


@pytest.mark.parametrize("name", ["wg", "ns"])
def test_a_delete_aws_refuses_while_an_operation_runs_is_asked_for_again(
    clock, monkeypatch, capsys, name
):
    """A refused delete deletes nothing: waiting for it to take effect waits for ever."""
    codes: list[int] = []
    monkeypatch.setattr(rc.os, "_exit", codes.append)
    rss = _Serverless(reads=3, refusals={name: 4})
    rc._finish_delete(rss, "wg", "ns")
    assert codes == []
    assert rss.deleted == ["wg", "ns"]
    assert capsys.readouterr().out.count("ConflictException") == 1


def test_a_delete_aws_never_stops_refusing_fails_the_process_with_its_answer(
    clock, monkeypatch, capsys
):
    codes: list[int] = []
    monkeypatch.setattr(rc.os, "_exit", codes.append)
    rc._finish_delete(_Serverless(reads=0, refusals={"ns": 10_000}), "wg", "ns")
    assert codes == [1]
    said = capsys.readouterr().out.splitlines()
    (failure,) = [line for line in said if line.startswith("redshift teardown failed")]
    assert "namespace ns still present" in failure
    assert "ConflictException" in failure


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
        self.namespaces: set[str] = set()
        self.tags: dict[str, list[dict[str, str]]] = {}
        self.statuses: list[str] = []  # what a workgroup answers before it is AVAILABLE
        self.keeps: set[str] = set()  # the kinds whose delete is answered and changes nothing

    def client(self, service):
        return self.ec2 if service == "ec2" else self

    def list_workgroups(self):
        return {}

    list_namespaces = list_workgroups

    def create_namespace(self, namespaceName, tags=(), **_):  # noqa: N803 - boto3's parameter name
        self.namespaces.add(namespaceName)
        self.tags[namespaceName] = list(tags)

    def create_workgroup(self, workgroupName, tags=(), **_):  # noqa: N803
        self.workgroups.add(workgroupName)
        self.tags[workgroupName] = list(tags)

    def get_workgroup(self, workgroupName):  # noqa: N803
        if workgroupName not in self.workgroups:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetWorkgroup")
        answer = self._workgroup()
        self.statuses = self.statuses[1:]
        return answer

    def _workgroup(self):
        return {
            "workgroup": {
                "status": self.statuses[0] if self.statuses else "AVAILABLE",
                "endpoint": {"address": "wg.example", "port": _PORT},
                "securityGroupIds": ["sg-1"],
            }
        }

    def delete_workgroup(self, workgroupName):  # noqa: N803
        if self.statuses:
            raise ClientError({"Error": {"Code": "ConflictException"}}, "DeleteWorkgroup")
        if "workgroup" not in self.keeps:
            self.workgroups.discard(workgroupName)

    def delete_namespace(self, namespaceName):  # noqa: N803
        if self.workgroups:
            raise ClientError({"Error": {"Code": "ConflictException"}}, "DeleteNamespace")
        if "namespace" not in self.keeps:
            self.namespaces.discard(namespaceName)

    def get_namespace(self, namespaceName):  # noqa: N803
        if namespaceName not in self.namespaces:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetNamespace")
        return {}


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


def _fail(message="never reachable"):
    def fail(*_, **__):
        raise RuntimeError(message)

    return fail


def _nothing_left(aws, script) -> None:
    assert aws.workgroups == set()
    assert aws.namespaces == set()
    assert aws.ec2.sources == {"9.9.9.9/32"}
    assert not script._STATE_FILE.exists()


def test_the_scripts_cluster_carries_its_runs_tags(aws, script, monkeypatch):
    monkeypatch.setattr(cloud_run_tag, "run_id", lambda: "gh-77")
    script._up()
    (workgroup,), (namespace,) = aws.workgroups, aws.namespaces
    for name in (workgroup, namespace):
        tags = {tag["key"]: tag["value"] for tag in aws.tags[name]}
        assert tags[cloud_run_tag.RUN_KEY] == "gh-77"
        assert tags[cloud_run_tag.CREATED_KEY].isdigit()


@pytest.mark.parametrize(
    "step",
    ["create_workgroup", "_wait_available", "_egress_ip", "open_rule", "_wait_tcp_ready", "_seed"],
)
def test_an_up_that_fails_leaves_no_cluster(aws, script, monkeypatch, clock, step):
    monkeypatch.setattr(aws if step == "create_workgroup" else script, step, _fail())
    with pytest.raises(RuntimeError, match="never reachable"):
        script._up()
    _nothing_left(aws, script)


def test_an_up_interrupted_leaves_no_cluster(aws, script, monkeypatch, clock):
    def interrupted(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(script, "_wait_tcp_ready", interrupted)
    with pytest.raises(KeyboardInterrupt):
        script._up()
    _nothing_left(aws, script)


def test_an_up_that_fails_while_its_workgroup_is_being_made_still_deletes_it(
    aws, script, monkeypatch, clock
):
    """AWS refuses to delete a workgroup it is still creating."""
    aws.statuses = ["CREATING"] * 3
    monkeypatch.setattr(script, "_wait_available", _fail())
    with pytest.raises(RuntimeError, match="never reachable"):
        script._up()
    _nothing_left(aws, script)


@pytest.mark.parametrize("kind", ["workgroup", "namespace"])
def test_a_cluster_still_there_after_a_failed_up_fails_by_name_and_down_deletes_it(
    aws, script, monkeypatch, clock, kind
):
    aws.keeps = {kind}
    monkeypatch.setattr(script, "_wait_tcp_ready", _fail())
    with pytest.raises(RuntimeError, match=rf"{kind} provisa-e2e-\S+ still present"):
        script._up()
    aws.keeps = set()
    script._down()
    _nothing_left(aws, script)


@pytest.mark.parametrize("step", ["create_namespace", "create_workgroup", "_wait_tcp_ready"])
def test_down_deletes_what_a_killed_up_had_made(aws, script, monkeypatch, clock, step):
    """A killed process runs no cleanup: the state file is all that names its cluster. The kill
    lands after ``step``, so what the step makes is made."""
    _kill_up_at(aws, script, monkeypatch, step)
    script._down()
    _nothing_left(aws, script)


def test_an_up_after_a_killed_one_deletes_its_cluster_and_makes_its_own(
    aws, script, monkeypatch, clock, capsys
):
    _kill_up_at(aws, script, monkeypatch, "_wait_tcp_ready")
    left = {"provisa-e2e-wg-killed"}
    state = json.loads(script._STATE_FILE.read_text())
    # The second run starts in the same second here: the first one's cluster under another name.
    aws.workgroups, aws.namespaces = set(left), {"provisa-e2e-killed"}
    state |= {"workgroup": "provisa-e2e-wg-killed", "namespace": "provisa-e2e-killed"}
    script._STATE_FILE.write_text(json.dumps(state))
    script._up()
    made = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert made["host"] == "wg.example"
    assert aws.workgroups == {made["workgroup"]} != left
    assert aws.namespaces == {made["namespace"]}


def test_an_up_again_reuses_the_standing_cluster(aws, script, capsys):
    script._up()
    first = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    script._up()
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == first
    assert aws.workgroups == {first["workgroup"]}


def test_an_up_that_cannot_read_the_standing_cluster_keeps_its_state(
    aws, script, monkeypatch, clock
):
    script._up()
    kept = script._STATE_FILE.read_text()
    denied = ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetWorkgroup")

    def refuse(**_):
        raise denied

    monkeypatch.setattr(aws, "get_workgroup", refuse)
    with pytest.raises(ClientError, match="AccessDenied"):
        script._up()
    assert script._STATE_FILE.read_text() == kept


def test_an_up_after_the_workgroup_alone_went_deletes_its_namespace(aws, script, clock):
    script._up()
    aws.workgroups.clear()
    aws.namespaces = {"provisa-e2e-old"}
    state = json.loads(script._STATE_FILE.read_text())
    script._STATE_FILE.write_text(json.dumps(state | {"namespace": "provisa-e2e-old"}))
    script._up()
    assert "provisa-e2e-old" not in aws.namespaces


def _kill_up_at(aws, script, monkeypatch, step) -> None:
    """``up``, its process killed as ``step`` returns: the state file and AWS are as they were."""

    class Killed(BaseException):
        pass

    owner = script if step.startswith("_") else aws
    run = getattr(owner, step)

    def killed(*args, **kwargs):
        run(*args, **kwargs)
        saved = script._STATE_FILE.read_text()
        made = (set(aws.workgroups), set(aws.namespaces), dict(aws.ec2.rules))
        raise Killed(saved, made)

    with monkeypatch.context() as patch:
        patch.setattr(owner, step, killed)
        with pytest.raises(Killed) as kill:
            script._up()
    saved, (aws.workgroups, aws.namespaces, aws.ec2.rules) = kill.value.args
    script._STATE_FILE.write_text(saved)
