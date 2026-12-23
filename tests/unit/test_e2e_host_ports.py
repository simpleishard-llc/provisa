# Copyright (c) 2026 Kenneth Stott
# Canary: 2b664cfd-3998-4f6d-9533-309c6450b569
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The host ports the test stacks publish or listen on: outside Linux's ephemeral range, each used once.

The kernel gives outgoing connections a local port from 32768-60999, so a fixed port in there can be
held by any connection when a container is to bind it. Run 51246647148 failed at start on Neo4j's:
"failed to bind host port 0.0.0.0:37474/tcp: address already in use", with
net.ipv4.ip_local_reserved_ports=33000-39999 set: a reservation keeps the kernel from handing a port
out and takes none back from a socket that already has it."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

from provisa.core.port_lease import LEASE_FIRST, LEASE_LAST

REPO = Path(__file__).resolve().parents[2]
E2E = REPO / "provisa-ui" / "e2e"
PLAYWRIGHT = REPO / "provisa-ui" / "playwright.config.ts"
EPHEMERAL = range(32768, 61000)
# The most core workers the blocks of playwright.config.ts are held to here (its default is 4).
WORKERS = 8

# The compose files an integration session starts (tests/conftest.py, tests/e2e/conftest.py).
INTEGRATION_COMPOSE = [
    REPO / f"docker-compose.{name}.yml"
    for name in ("core", "test", "e2e", "itest", "e2e-mounts", "observability")
]
# Every stack that can run beside an e2e one. docker-compose.*.yml and demo/ hold local-dev's own.
OTHER_COMPOSE = sorted(
    p
    for pattern in (
        "docker-compose*.yml",
        "demo/named/*/docker-compose*.yml",
        "demo/sources/*/compose.yml",
    )
    for p in REPO.glob(pattern)
)

_DECLARED = re.compile(
    r"^(?:export )?const (\w*PORTS?(?:_BASE)?|MINTED_FLIGHT_BASE)\b[^=\n]*= *"
    r"(?:Number\()?(?:process\.env\.(\w+) *\?\? *)?\"?(\d{4,5})\b",
    re.MULTILINE,
)
_IN_BODY = re.compile(r"^ +const (PORT) = (\d{4,5});", re.MULTILINE)
_TABLE = re.compile(r"^export const (\w*PORTS)\b[^=]*= \{\n(.*?)^\}", re.MULTILINE | re.DOTALL)
_ENTRY = re.compile(r"^ +(\w+): (\d{4,5}),|^ +(\w+): \{$|^ +\},?$", re.MULTILINE)
_PUBLISHED = re.compile(
    r"^ +- +\"?(?:[^\"\n]*:)??(?:\$\{(\w+):?-(\d+)\}|(\d{4,5})):(?:\$\{[^}]+\}|\d+)(?:/\w+)?\"?"
    r" *(?:#.*)?$",
    re.MULTILINE,
)


def _table_ports(text: str) -> dict[str, int]:
    """The entries of each ``export const X_PORTS = {...}``, nested one level, by their path."""
    found: dict[str, int] = {}
    for table, body in _TABLE.findall(text):
        group = ""
        for name, port, opened in _ENTRY.findall(body):
            if port:
                found[f"{table}{group}.{name}"] = int(port)
            else:
                group = f".{opened}" if opened else ""
    return found


def _e2e_ports() -> dict[str, int]:
    """Every fixed host port the UI e2e declares, by the name that identifies it: the environment
    variable that moves it (the same one in several files), else where it is declared."""
    found: dict[str, int] = {}
    for source in [*sorted(E2E.glob("*.ts")), PLAYWRIGHT]:
        text = source.read_text()
        for name, env, port in _DECLARED.findall(text):
            if name.startswith("CONTAINER_"):
                continue  # the port inside a container, published on another
            found[env or f"{source.name}:{name}"] = int(port)
        for name, port in _IN_BODY.findall(text):
            found[f"{source.name}:{name}"] = int(port)
        for name, port in _table_ports(text).items():
            found[f"{source.name}:{name}"] = port
    return found


def _playwright_blocks() -> dict[str, range]:
    text = PLAYWRIGHT.read_text()
    blocks = {}
    for base, size in (
        ("PGWIRE_PORTS_BASE", "PGWIRE_PORTS_PER_WORKER"),
        ("MINTED_FLIGHT_BASE", "MINTED_FLIGHT_PER_WORKER"),
    ):
        first = re.search(rf"const {base} = .*\?\? (\d+)\)", text)
        each = re.search(rf"const {size} = (\d+);", text)
        assert first and each, base
        # One block per core worker, then the Trino and the fresh-install backends'.
        blocks[base] = range(int(first[1]), int(first[1]) + int(each[1]) * (WORKERS + 2))
    return blocks


def _published(compose: Path) -> dict[str, int]:
    return {
        var or literal: int(default or literal)
        for var, default, literal in _PUBLISHED.findall(compose.read_text())
    }


def _twice(ports: dict[str, int]) -> dict[int, list[str]]:
    names = defaultdict(list)
    for name, port in ports.items():
        names[port].append(name)
    return {port: users for port, users in names.items() if len(users) > 1}


def test_the_scans_see_the_ports_they_are_about():
    e2e = _e2e_ports()
    assert len(e2e) > 50
    assert any("neo4j" in name.lower() for name in e2e)
    assert any("saphana" in name.lower() for name in e2e)
    assert "source-to-query-special-cases.spec.ts" in PLAYWRIGHT.read_text()
    assert {"AIRPORT_PORT", "MONETDB_PORT"} <= set(_published(REPO / "docker-compose.test.yml"))
    assert {"PG_PORT", "TRINO_PORT"} <= set(_published(REPO / "docker-compose.core.yml"))
    assert set(_published(REPO / "demo/sources/neo4j/compose.yml").values()) == {27474, 27687}
    assert len(OTHER_COMPOSE) > 60


def test_no_e2e_port_is_in_the_ephemeral_range():
    bad = {name: port for name, port in _e2e_ports().items() if port in EPHEMERAL}
    assert not bad, bad


def test_no_e2e_port_is_used_twice():
    assert not _twice(_e2e_ports())
    ports = _e2e_ports()
    for base, block in _playwright_blocks().items():
        inside = {n: p for n, p in ports.items() if p in block and p != block[0]}
        assert not inside, (base, inside)


def test_no_e2e_port_is_another_stacks():
    """Local-dev's demo sources, a named demo, the bench or an integration stack may be up on the
    same machine; provisa/core/port_lease.py hands its range out to pytest sessions."""
    others: dict[int, list[str]] = defaultdict(list)
    for compose in OTHER_COMPOSE:
        for name, port in _published(compose).items():
            others[port].append(f"{compose.relative_to(REPO)}:{name}")
    mine = {port: name for name, port in _e2e_ports().items()}
    for base, block in _playwright_blocks().items():
        mine.update(dict.fromkeys(block, base))
    shared = {port: (name, others[port]) for port, name in mine.items() if port in others}
    assert not shared, shared
    leased = {port: name for port, name in mine.items() if LEASE_FIRST <= port <= LEASE_LAST}
    assert not leased, leased


@pytest.mark.parametrize("compose", INTEGRATION_COMPOSE, ids=lambda p: p.name)
def test_no_integration_port_is_in_the_ephemeral_range(compose: Path):
    bad = {name: port for name, port in _published(compose).items() if port in EPHEMERAL}
    assert not bad, bad


def test_no_integration_port_is_used_twice():
    ports: dict[str, int] = {}
    for compose in INTEGRATION_COMPOSE:
        ports.update(_published(compose))
    assert not _twice(ports)


def test_a_function_conformance_leg_dials_the_port_its_service_publishes():
    """scripts/conformance/engine_service.sh starts a leg's service on the compose defaults, moved
    only by the leg's service-env; the leg's engine-url states the port a second time."""
    legs = yaml.safe_load((REPO / "scripts/conformance/function_legs.yaml").read_text())["legs"]
    compose = yaml.safe_load((REPO / "docker-compose.test.yml").read_text())["services"]
    checked = []
    for leg in legs:
        if "service" not in leg:
            continue
        moved = dict(word.split("=", 1) for word in leg.get("service-env", "").split())
        published = set()
        for spec in compose[leg["service"]]["ports"]:
            var, default = re.match(r"\$\{(\w+):-(\d+)\}:", spec).groups()
            published.add(int(moved.get(var, default)))
        dialled = int(re.search(r"@127\.0\.0\.1:(\d+)", leg["engine-url"])[1])
        assert dialled in published, leg["engine"]
        checked.append(leg["service"])
    assert {"monetdb", "db2", "greenplum"} <= set(checked)


def _demo_source_ports() -> dict[str, set[str]]:
    return {
        compose.parent.name: {v for v in _published(compose) if v.startswith("PROVISA_DEMO_")}
        for compose in REPO.glob("demo/sources/*/compose.yml")
    }


def test_a_file_that_starts_a_demo_source_sets_every_port_it_publishes():
    """A variable left unset publishes the compose default, which is local-dev's port."""
    missing = {}
    for source in sorted(E2E.glob("*.ts")):
        text = source.read_text()
        named = set(re.findall(r"\bPROVISA_DEMO_\w*PORT\w*(?=: String\()", text))
        if "PROVISA_DEMO_${name.toUpperCase()}_PORT" in text:
            swapped = re.search(r"RDB_WIDGETS_PORTS[^=]*= ([\w.]+|\{.*?\});", text, re.DOTALL)
            assert swapped, source.name
            body = swapped[1]
            if not body.startswith("{"):
                group = body.rsplit(".", 1)[1]
                registry = _table_ports((E2E / "demo-source-containers.ts").read_text())
                keys = [k.rsplit(".", 1)[1] for k in registry if f".{group}." in k]
            else:
                keys = re.findall(r"^ +(\w+): \d", body, re.MULTILINE)
            assert "saphana" in keys
            named |= {f"PROVISA_DEMO_{key.upper()}_PORT" for key in keys}
        for name, published in _demo_source_ports().items():
            if named & published and not published <= named:
                missing[f"{source.name}: {name}"] = sorted(published - named)
    assert not missing, missing
