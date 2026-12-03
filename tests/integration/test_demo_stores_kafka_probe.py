# Copyright (c) 2026 Kenneth Stott
# Canary: 31a42aef-dfc2-4ed1-9858-24eeb272d2e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: the demo stores' Kafka probe (scripts/demo_stores.py kafka_probe, REQ-2006) on a real
cp-kafka 7.6.0 broker, the image the demo runs. It fails naming a partition that has no leader and
passes when every partition has one. The no-leader state is the one cloud-dev's shared broker was
found in after a VM resume: a second broker holds a topic's only replica and is stopped, so the
first broker, which the probe runs in, still answers while that partition has no leader."""

# Requirements: REQ-2006

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]

_REPO = Path(__file__).resolve().parents[2]
_IMAGE = "confluentinc/cp-kafka:7.6.0"
# 22 chars: unpadded url-safe base64 of 16 bytes, the form kafka-storage format requires.
_CLUSTER_ID = "a2Fma2EtcHJvYmUtdGVzdA"
_READY_S = 180


def _module():
    spec = importlib.util.spec_from_file_location(
        "demo_stores", _REPO / "scripts" / "demo_stores.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ds = _module()


def _docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, check=True, text=True)
    return done.stdout


def _wait(what: str, done) -> None:
    deadline = time.monotonic() + _READY_S
    while not done():
        assert time.monotonic() < deadline, f"{what} not reached in {_READY_S}s"
        time.sleep(2)


def _kafka_topics(name: str, *args: str) -> str:
    return _docker("exec", name, "kafka-topics", "--bootstrap-server", "localhost:9092", *args)


def _answers(name: str) -> bool:
    try:
        _kafka_topics(name, "--list")
    except subprocess.CalledProcessError:
        return False
    return True


def _leaderless(name: str) -> bool:
    return bool(ds._LEADERLESS.search(_kafka_topics(name, "--describe", "--exclude-internal")))


def _start(net: str, node: int, roles: str) -> str:
    name = f"{net}-kafka{node}"
    env = {
        "KAFKA_NODE_ID": str(node),
        "KAFKA_PROCESS_ROLES": roles,
        "KAFKA_CONTROLLER_QUORUM_VOTERS": f"1@{net}-kafka1:29093",
        "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_LISTENERS": "INTERNAL://0.0.0.0:9092"
        + (",CONTROLLER://0.0.0.0:29093" if "controller" in roles else ""),
        "KAFKA_ADVERTISED_LISTENERS": f"INTERNAL://{name}:9092",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
        "KAFKA_INTER_BROKER_LISTENER_NAME": "INTERNAL",
        "CLUSTER_ID": _CLUSTER_ID,
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "true",
        "KAFKA_HEAP_OPTS": "-Xmx256m -Xms256m",
    }
    flags = [f for k, v in env.items() for f in ("-e", f"{k}={v}")]
    _docker("run", "-d", "--name", name, "--network", net, "--hostname", name, *flags, _IMAGE)
    return name


@pytest.fixture(scope="module")
def cluster():
    """Broker 1 (also the controller) and broker 2 on a network of their own, unpublished; topic
    "has_leader" and the probe's own topic held by broker 1 and topic "orphan" by broker 2 alone."""
    net = f"provisa-itest-kprobe-{uuid.uuid4().hex[:8]}"
    _docker("network", "create", net)
    try:
        one = _start(net, 1, "broker,controller")
        two = _start(net, 2, "broker")
        _wait("broker 1 answering", lambda: _answers(one))
        _wait(
            "two brokers registered",
            lambda: (
                "(id: 2 "
                in _docker(
                    "exec", one, "kafka-broker-api-versions", "--bootstrap-server", "localhost:9092"
                )
            ),
        )
        # The probe's own topic is held by broker 1 too: left to auto-creation its first produce
        # places it by the brokers' turn, on broker 2 as often as not, and stopping broker 2 then
        # leaves it leaderless beside "orphan".
        for topic, broker in (("has_leader", "1"), ("orphan", "2"), (ds.PROBE_TOPIC, "1")):
            _kafka_topics(one, "--create", "--topic", topic, "--replica-assignment", broker)
        yield one, two
    finally:
        _docker("rm", "-f", f"{net}-kafka1", f"{net}-kafka2")
        _docker("network", "rm", net)


def _both_up(one: str, two: str) -> None:
    _docker("start", two)
    _wait("every partition led", lambda: _answers(one) and not _leaderless(one))


def test_a_broker_whose_partitions_all_have_leaders_passes(cluster):
    one, two = cluster
    _both_up(one, two)
    ds.kafka_probe(ds.Runner(), one)


def test_a_partition_without_a_leader_fails_the_probe_naming_it(cluster):
    one, two = cluster
    _both_up(one, two)
    _docker("stop", two)
    try:
        _wait("orphan partition leaderless", lambda: _leaderless(one))
        with pytest.raises(ds.StoreError, match=r"partitions with no leader: orphan/0$"):
            ds.kafka_probe(ds.Runner(), one)
    finally:
        _both_up(one, two)


def test_the_probe_passes_again_once_the_leader_is_back(cluster):
    one, two = cluster
    _docker("stop", two)
    _wait("orphan partition leaderless", lambda: _leaderless(one))
    _both_up(one, two)
    ds.kafka_probe(ds.Runner(), one)
