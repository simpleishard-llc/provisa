# Copyright (c) 2026 Kenneth Stott
# Canary: 8b92162b-4858-4ae8-a4df-a5c316933792
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a demo's entities are there when its visitor is (REQ-2006, REQ-2281).

Everything here is the ``test`` instance. On a sandbox tier of this file's own, the demo ``herd``
declares an entity on a SQLite table it reads live, and no table it reads from a replica. Its
template builds the entity before it is ready, and a sandbox opened from it answers the entity's
hub and its domain's links on its first read. The demo ``broken`` declares one on a table its
source does not hold: its template fails, named with the entity, and no sandbox of it opens. The
demo ``dairy`` declares one on a materialized view over another: both are built before the entity,
which reads their stored rows alone (REQ-1922).

A demo started on its own machine, the default one (config/provisa-install.yaml), has its entities
built as it starts. Before, both waited for the entities' first interval, 300 s after the start.
"""

# Requirements: REQ-2006, REQ-2281, REQ-2475, REQ-1922

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import yaml

from tests.integration.test_demo_sandboxes_e2e import (
    _JWT_SECRET,
    _deployment_config,
    _opened,
    _sql,
)
from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import Instance

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_NAMES = ["Bess", "Daisy", "Rosie"]
#: Well inside the interval (materialized_views.default_ttl, 300 s) the entities were left to.
_AT_START_S = 120.0
_READERS = ["sandbox", "org_admin"]


def _demo(root: Path, name: str, *, holds_its_table: bool, through_views: bool = False) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / "farm.sqlite")
    db.execute(f"CREATE TABLE {'cows' if holds_its_table else 'fields'} (id INTEGER, name TEXT)")
    if holds_its_table:
        db.executemany("INSERT INTO cows VALUES (?, ?)", list(enumerate(_NAMES, start=1)))
    db.commit()
    db.close()
    (folder / "demo.yaml").write_text(
        yaml.safe_dump({"title": f"The {name} demo", "description": name, "published": True})
    )
    named = {"table": "view_milkers" if through_views else "cows", "column": "name"}
    config = {
        "federation_engine": "duckdb",
        "auth": {"provider": "none", "assignments_source": "provisa"},
        "naming": {"domain_prefix": False, "rules": []},
        "domains": [{"id": "farm", "description": "the herd"}],
        "roles": [],
        "sources": [
            {
                "id": "farm-db",
                "type": "sqlite",
                "path": "${env:PROVISA_NAMED_DEMO_DIR}/farm.sqlite",
            }
        ],
        "tables": [
            {
                "source_id": "farm-db",
                "domain_id": "farm",
                "schema": "main",
                "table": "cows",
                "class_term": "cow",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": _READERS,
                    },
                    {"name": "name", "data_type": "varchar", "visible_to": _READERS},
                ],
            }
        ],
        "glossary_terms": [
            {
                "name": "cow",
                "approve": True,
                "definition": "An animal of the herd.",
                "domains": ["farm"],
                "entity": {"groundings": [{**named, "role": "name"}], "canonical": [named]},
            }
        ],
        "relationships": [],
    }
    if through_views:
        del config["tables"][0]["class_term"]
        columns = config["tables"][0]["columns"]
        config["views"] = [
            {
                "id": view,
                "domain_id": "farm",
                "materialize": True,
                "description": "The cows that are milked",
                "sql": f'SELECT id, name FROM "farm"."{read}"',
                "columns": columns,
            }
            for view, read in (("milkers", "view_stalls"), ("stalls", "cows"))
        ]
    (folder / "config.yaml").write_text(yaml.safe_dump(config))


@pytest.fixture(scope="module")
def tier(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("demo_entities")
    demos = work / "named"
    _demo(demos, "herd", holds_its_table=True)
    _demo(demos, "broken", holds_its_table=False)
    _demo(demos, "dairy", holds_its_table=True, through_views=True)
    config = work / "config.yaml"
    _deployment_config(config)
    srv = IsolatedServer(
        "sbxentitiese2e",
        engine="duckdb",
        config=str(config),
        control_plane="own",
        auth={"provider": "basic", "jwt_secret": _JWT_SECRET, "assignments_source": "provisa"},
        env={
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_NAMED_DEMOS_DIR": str(demos),
            "PROVISA_DATA_DIR": str(work / "data"),
        },
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _rows(tier, sandbox: dict, sql: str) -> list[dict]:
    answered = _sql(tier, sandbox, sql)
    assert answered.status_code == 200, (answered.text, tier.dump_stderr_debug()[-6000:])
    return answered.json()["data"]["sql"]


def test_a_new_sandbox_reads_its_demos_entities_at_once(tier):
    """Asked once, with no wait: the hub, its links and the two joined to the demo's own table."""
    sandbox = _opened(tier, "herd")
    hub = _rows(tier, sandbox, "SELECT display_name FROM entities.cow ORDER BY display_name")
    assert [r["display_name"] for r in hub] == _NAMES
    joined = _rows(
        tier,
        sandbox,
        "SELECT c.id, h.display_name FROM farm.cows AS c "
        "JOIN farm.farm_entity_links AS l ON l.raw_value = c.name AND l.source_ref = 'cows.name' "
        "JOIN entities.cow AS h ON h.hub_key = l.hub_key ORDER BY c.id",
    )
    assert [(r["id"], r["display_name"]) for r in joined] == list(enumerate(_NAMES, start=1))


def test_an_entity_on_a_materialized_view_is_built_with_its_demo(tier):
    """The view was never built when the template's entities are, nor the one it reads."""
    sandbox = _opened(tier, "dairy")
    hub = _rows(tier, sandbox, "SELECT display_name FROM entities.cow ORDER BY display_name")
    assert [r["display_name"] for r in hub] == _NAMES
    linked = _rows(
        tier,
        sandbox,
        "SELECT raw_value FROM farm.farm_entity_links "
        "WHERE source_ref = 'view_milkers.name' ORDER BY raw_value",
    )
    assert [r["raw_value"] for r in linked] == _NAMES


def test_a_demo_whose_entity_cannot_be_built_is_failed_by_name(tier):
    deadline = time.monotonic() + 180
    while True:
        answered = httpx.post(f"{tier.base_url}/public/demos/broken", timeout=240)
        assert answered.status_code != 200, "a sandbox opened without its demo's entities"
        if answered.json()["code"] == "sandbox.demo_failed":
            break
        assert time.monotonic() < deadline, (answered.text, tier.dump_stderr_debug()[-6000:])
        time.sleep(2)
    log = tier.dump_stderr_debug()
    assert "demo template broken: entities not built: " in log, log[-6000:]
    assert "refresh of entity 'cow' failed" in log, log[-6000:]


@pytest.fixture
def default_demo(monkeypatch) -> Iterator[Instance]:
    """The default demo as shipped."""
    monkeypatch.setattr(smoke, "CONFIG", "config/provisa-install.yaml")
    yield from smoke._local_instance()


def test_a_demo_started_on_its_own_machine_builds_its_entities_as_it_starts(default_demo):
    """Nobody asks for the build: the hub answers soon after the instance reports ready."""
    started = time.monotonic()
    while True:
        answered = httpx.post(
            f"{default_demo.url}/data/sql",
            json={"sql": "SELECT display_name FROM entities.party"},
            headers={"X-Provisa-Role": "org_admin"},
            timeout=120,
        )
        if answered.status_code == 200:
            break
        assert time.monotonic() - started < _AT_START_S, (
            answered.text,
            default_demo.backend_log()[-6000:],
        )
        time.sleep(2)
    assert answered.json()["data"]["sql"], "the party hub holds no one"


#: Each entity edge the default demo's relationships state, walked by Cypher, and the same pairs
#: read from the junction table that states it.
_DEMO_EDGES = {
    # A vet the store's customer list holds too is shown by the name there (REQ-2475).
    "MATCH (p:Entities:Pet)-[:TREATED_BY]->(v:Entities:Party) "
    "RETURN p.displayName AS a, v.displayName AS b": "SELECT p.name AS a, "
    "CASE v.name WHEN 'Dr. Amara Osei' THEN 'Amara Osei' "
    "WHEN 'Dr. Paulo Reyes' THEN 'Paulo Reyes' ELSE v.name END AS b "
    "FROM pet_store.pet_visits j JOIN pet_store.pets p ON p.id = j.pet_id "
    "JOIN pet_store.vets v ON v.id = j.vet_id",
    "MATCH (c:Entities:Party)-[:ASKED_ABOUT]->(p:Entities:Pet) "
    "RETURN c.displayName AS a, p.displayName AS b": "SELECT u.name AS a, p.name AS b "
    "FROM pet_store.inquiries j JOIN pet_store.users u ON u.id = j.user_id "
    "JOIN pet_store.pets p ON p.id = j.pet_id",
    "MATCH (c:Entities:Party)-[:ADOPTED]->(p:Entities:Pet) "
    "RETURN c.displayName AS a, p.displayName AS b": "SELECT u.name AS a, p.name AS b "
    "FROM pet_store.adoptions j JOIN pet_store.users u ON u.id = j.user_id "
    "JOIN pet_store.pets p ON p.id = j.pet_id",
}


def test_cypher_walks_the_default_demos_table_relationships_between_records(default_demo):
    """REQ-2281 (amended 2026-12-23): no term edge is confirmed; the relationships are the edges."""

    def pairs(path: str, body: dict) -> list[tuple] | None:
        answered = httpx.post(
            f"{default_demo.url}{path}",
            json=body,
            headers={"X-Provisa-Role": "org_admin"},
            timeout=120,
        )
        if answered.status_code != 200:
            return None
        found = answered.json()
        rows = found["rows"] if path == "/data/cypher" else found["data"]["sql"]
        return sorted((r["a"], r["b"]) for r in rows)

    started = time.monotonic()
    for cypher, sql in _DEMO_EDGES.items():
        stated = pairs("/data/sql", {"sql": sql})
        assert stated, sql
        while (walked := pairs("/data/cypher", {"query": cypher})) != stated:
            assert time.monotonic() - started < _AT_START_S, (
                walked,
                default_demo.backend_log()[-6000:],
            )
            time.sleep(2)


#: The query the UI opens from the relationship of ``users`` to the party's golden record
#: (provisa-ui recordSql). It joins on the email, a key of ``users`` and so on its Class
#: (REQ-2141): an identifier is more decisive than a name.
_GOLDEN_EMAIL = (
    'select s."id", s."name", s."email", j."rung", g."email_address" as "golden_email_address", '
    'h."first_seen" from "pet_store"."users" as s '
    'join "pet_store"."pet_store_entity_links" as j on s."email" = j."raw_value" '
    "and j.\"source_ref\" = 'users.email' "
    'left join "entities"."party__golden" as g on j."hub_key" = g."hub_key" '
    'left join "entities"."party" as h on j."hub_key" = h."hub_key" limit 25'
)


def test_a_customers_email_is_answered_beside_its_golden_email(default_demo):
    """REQ-2281 (amended 2026-12-25): following users to party shows the golden values and
    what matched each row."""

    def asked(path: str, body: dict) -> httpx.Response:
        return httpx.post(
            f"{default_demo.url}{path}",
            json=body,
            headers={"X-Provisa-Role": "org_admin"},
            timeout=120,
        )

    started = time.monotonic()
    while (answered := asked("/data/sql", {"sql": _GOLDEN_EMAIL})).status_code != 200:
        assert time.monotonic() - started < _AT_START_S, (
            answered.text,
            default_demo.backend_log()[-6000:],
        )
        time.sleep(2)
    rows = answered.json()["data"]["sql"]
    assert rows, "no user is linked to a party"
    # Every user holds an email, and one email is one person, so no row is only a suggestion.
    assert len(rows) == 13
    for row in rows:
        assert row["golden_email_address"] == row["email"].lower(), row
        assert row["rung"] and row["rung"] != "probabilistic" and row["first_seen"], row
    # Cypher follows the same relationship.
    walk = (
        "MATCH (u:PetStore:Users)-[:IS_PARTY_GOLDEN]->(g) RETURN u.email AS a, g.emailAddress AS b"
    )
    walked = asked("/data/cypher", {"query": walk})
    assert walked.status_code == 200, walked.text
    assert sorted((r["a"].lower(), r["b"]) for r in walked.json()["rows"]) == sorted(
        (r["email"].lower(), r["golden_email_address"]) for r in rows
    )


#: Each party's rows, and what matched them, over both domains that hold any.
_PARTY_ROWS = " UNION ALL ".join(
    "SELECT h.display_name AS shown, l.source_table AS held, l.rung AS rung, "
    'l."match" AS how, l.raw_value AS value '
    f"FROM {domain}.{domain}_entity_links AS l JOIN entities.party AS h ON h.hub_key = l.hub_key"
    for domain in ("pet_store", "shelter")
)
_STAFF = "MATCH (e:Shelter:Employees)-[r:IS_PARTY]->(p:Entities:Party)"
#: The rows that are the party's, not those a similar name only suggests.
_RESOLVED = "WHERE r.rung <> 'probabilistic' AND s.rung <> 'probabilistic'"
#: The questions the demo answers, each with who it finds.
_QUESTIONS = {
    # Which of our staff have also asked about adopting a pet?
    f"{_STAFF}<-[s:IS_PARTY]-(:PetStore:Users)-[:SUBMITTED]->(i:PetStore:Inquiries) "
    f"{_RESOLVED} AND i.inquiryType = 'adoption' "
    "RETURN DISTINCT p.displayName AS who": ["Casey Okonkwo"],
    # Which vets are our own employees?
    f"{_STAFF}<-[s:IS_PARTY]-(:PetStore:Vets) {_RESOLVED} RETURN DISTINCT p.displayName AS who": [
        "Paulo Reyes"
    ],
    # Which vets have treated a pet they adopted?
    "MATCH (p:Entities:Party)-[:ADOPTED]->(:Entities:Pet)-[:TREATED_BY]->(v:Entities:Party) "
    "WHERE v.hubKey = p.hubKey RETURN DISTINCT p.displayName AS who": ["Paulo Reyes"],
}


def test_one_person_of_several_roles_is_one_party(default_demo):
    """REQ-2475, on the running demo: its employees are read from its GraphQL server, its customers and vets from two SQLite files, and rows of one email are one party."""

    def asked(path: str, body: dict) -> httpx.Response:
        return httpx.post(
            f"{default_demo.url}{path}",
            json=body,
            headers={"X-Provisa-Role": "org_admin"},
            timeout=120,
        )

    started = time.monotonic()
    while True:
        answered = asked("/data/sql", {"sql": _PARTY_ROWS})
        rows = answered.json()["data"]["sql"] if answered.status_code == 200 else []
        if {"users", "vets", "employees"} <= {r["held"] for r in rows}:
            break
        assert time.monotonic() - started < _AT_START_S, (
            answered.text,
            default_demo.backend_log()[-6000:],
        )
        time.sleep(2)
    for name, tables in (
        ("Casey Okonkwo", {"users", "employees"}),
        ("Amara Osei", {"users", "vets"}),
        ("Paulo Reyes", {"users", "vets", "employees"}),
        ("Bob Martinez", {"users"}),
        ("Robert Martinez", {"employees"}),
    ):
        mine = [r for r in rows if r["shown"] == name and r["how"] != "fuzzy"]
        assert {r["held"] for r in mine} == tables, (name, mine)
        if len(tables) > 1:
            assert {r["rung"] for r in mine} == {"identifier"}, (name, mine)
    suggested = {frozenset({r["value"], r["shown"]}) for r in rows if r["how"] == "fuzzy"}
    assert suggested == {frozenset({"Bob Martinez", "Robert Martinez"})}
    for cypher, who in _QUESTIONS.items():
        found = asked("/data/cypher", {"query": cypher})
        assert found.status_code == 200, (cypher, found.text)
        assert sorted(r["who"] for r in found.json()["rows"]) == who, cypher
    staff = asked("/data/sql", {"sql": "SELECT * FROM shelter.employee_directory"})
    assert staff.status_code == 200, staff.text
    assert {c for r in staff.json()["data"]["sql"] for c in r} == {"id", "full_name", "email"}
