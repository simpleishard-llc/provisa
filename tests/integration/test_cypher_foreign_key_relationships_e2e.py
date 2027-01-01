# Copyright (c) 2026 Kenneth Stott
# Canary: 8d1b5f27-6e3c-4a90-b7f4-19c2e05da8b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Cypher write of a relationship a foreign key gives, over HTTP and Bolt, on
PostgreSQL and on SQLite (REQ-665, amended 2026-12-29): what could update the model does, by the
governed UPDATE of the key; otherwise it goes into the session, and the answer says why.

Every assertion on what was written is on the rows at the source, read directly."""

# Requirements: REQ-038, REQ-041, REQ-665, REQ-2074, REQ-2176

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_WRITER = "key_writer"
#: Reads what the writer reads and writes nothing.
_READER = "key_reader"
#: Writes as the writer does, and reads the key through a mask.
_MASKED = "key_masked"
#: Writes as the writer does, and is not served the key.
_BLIND = "key_blind"
_ROLES = (_WRITER, _READER, _MASKED, _BLIND)
_HELD = "the row holding the key already has another, or is not one this role may change"
_NOT_THE_ROLES = "this role may not write the key that relates them"
_PROPERTIES = "it has properties, which a key column does not hold"


_NOT_THE_SOURCES = "the source of the row holding the key does not take the write"


def _table(source: str, schema: str, name: str, *columns: tuple[str, str], **of: Any) -> dict:
    keyed = "owner_id" if any(c == "owner_id" for c, _ in columns) else None
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": schema,
        "table": name,
        "columns": [
            {
                "name": c,
                "data_type": t,
                "visible_to": [r for r in _ROLES if not (c == keyed and r == _BLIND)],
                "is_primary_key": c in of.get("pk", ("id",)),
                "not_null": c in of.get("required", ("id",)),
                **(
                    {
                        # A reader no entry names reads it as null (REQ-2153).
                        "masks": [{"to": [_WRITER, _READER], "mask": None}]
                    }
                    if c == keyed
                    else {}
                ),
            }
            for c, t in columns
        ],
        "write_grants": config_write_grants([_WRITER, _MASKED, _BLIND], [c for c, _t in columns]),
    }


#: Each source's tables: its owners, its pets (the key may be empty), its tags (it may not), its
#: toys (related from the owner), its rooms (of a key of two columns) and the stays in them.
_NAMES = {
    "postgresql": ("owners", "pets", "collars", "toys", "rooms", "stays"),
    "sqlite": ("keepers", "birds", "rings", "bells", "cages", "perches"),
}


def _tables(source: str, schema: str, kind: str) -> list[dict]:
    owners, pets, tags, toys, rooms, stays = _NAMES[kind]
    key = ("owner_id", "integer")
    room = (("house", "varchar"), ("door", "integer"))
    return [
        _table(source, schema, owners, ("id", "integer"), ("name", "varchar")),
        _table(source, schema, pets, ("id", "integer"), ("name", "varchar"), key),
        _table(source, schema, tags, ("id", "integer"), key, required=("id", "owner_id")),
        _table(source, schema, toys, ("id", "integer"), key),
        _table(
            source,
            schema,
            rooms,
            *room,
            ("name", "varchar"),
            pk=("house", "door"),
            required=("house", "door"),
        ),
        _table(source, schema, stays, ("id", "integer"), *room),
        # A view takes no write, whatever its roles are granted.
        {
            **_table("__derived__", "views", f"{pets}_seen", ("id", "integer"), key),
            "view_sql": f'SELECT "id", "owner_id" FROM "{pets}"',
        },
    ]


def _relationships(kind: str) -> list[dict]:
    owners, pets, tags, toys, rooms, stays = _NAMES[kind]
    return [
        {
            "id": f"{source}-{alias.lower()}",
            "source_table_id": source,
            "target_table_id": target,
            "source_column": on,
            "target_column": to,
            "cardinality": cardinality,
            "alias": alias,
        }
        for source, alias, target, on, to, cardinality in (
            (pets, "OWNED_BY", owners, "owner_id", "id", "many-to-one"),
            (tags, "WORN_BY", owners, "owner_id", "id", "many-to-one"),
            (owners, "KEEPS", toys, "id", "owner_id", "one-to-many"),
            (stays, "STAYS_IN", rooms, "house,door", "house,door", "many-to-one"),
            (f"{pets}_seen", "SEEN_WITH", owners, "owner_id", "id", "many-to-one"),
        )
    ]


_READS = ["query_development", "full_results", "catalog_read"]


@pytest.fixture(scope="module")
def server() -> Iterator[Any]:
    with tempfile.TemporaryDirectory(prefix="provisa-keys-") as folder:
        path = Path(folder) / "birds.sqlite"
        boot = WorkerBoot(
            1, pg_host=_PG_HOST, pg_port=_PG_PORT, env={"PROVISA_REDIRECT_ENABLED": "false"}
        )
        base = _config(_PG_HOST, _PG_PORT, boot.database)
        boot._extra_config = {
            "sources": [*base["sources"], {"id": "birds-db", "type": "sqlite", "path": str(path)}],
            "tables": [
                *_tables("sales-pg", "public", "postgresql"),
                *_tables("birds-db", "main", "sqlite"),
            ],
            "relationships": [*_relationships("postgresql"), *_relationships("sqlite")],
            "roles": [
                {
                    "description": "Test role.",
                    "id": role,
                    "capabilities": _READS if role == _READER else [*_READS, "write"],
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                }
                for role in _ROLES
            ],
            # REQ-041: a row a role may not see is a row it may not write, nor relate.
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": _NAMES[kind][1],
                    "role_id": _WRITER,
                    "filter": "name <> 'hidden'",
                }
                for kind in _NAMES
            ]
            + [
                {
                    "description": "Test rule.",
                    "table_id": _NAMES[kind][0],
                    "role_id": _BLIND,
                    "filter": "name <> 'secret'",
                }
                for kind in _NAMES
            ],
        }
        boot.create_database()
        boot.sqlite_path = path  # type: ignore[attr-defined]
        try:
            for kind in _NAMES:
                _at(boot, kind, *_ddl(kind))
            boot.start()
            boot.wait_all_ready(timeout=300)
            yield boot
        finally:
            boot.cleanup()


def _ddl(kind: str) -> list[str]:
    owners, pets, tags, toys, rooms, stays = _NAMES[kind]
    return [
        f"CREATE TABLE {owners} (id integer PRIMARY KEY, name text)",
        f"CREATE TABLE {pets} (id integer PRIMARY KEY, name text, owner_id integer)",
        f"CREATE TABLE {tags} (id integer PRIMARY KEY, owner_id integer NOT NULL)",
        f"CREATE TABLE {toys} (id integer PRIMARY KEY, owner_id integer)",
        f"CREATE TABLE {rooms} (house text, door integer, name text, PRIMARY KEY (house, door))",
        f"CREATE TABLE {stays} (id integer PRIMARY KEY, house text, door integer)",
    ]


def _at(boot: Any, kind: str, *statements: str) -> list[tuple]:
    """``statements`` run at the source itself; the last one's rows, if it answers any."""
    if kind == "sqlite":
        with closing(sqlite3.connect(boot.sqlite_path, timeout=30)) as con:
            for statement in statements:
                rows = con.execute(statement).fetchall()
            con.commit()
            return rows
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            for statement in statements:
                done = conn.execute(sa.text(statement))
            return [tuple(r) for r in done] if done.returns_rows else []
    finally:
        engine.dispose()


class Source:
    """One source's tables, filled for one test, and the surface its statements go through."""

    def __init__(self, boot: Any, kind: str, surface: str) -> None:
        self.boot, self.kind, self.surface = boot, kind, surface
        self.owners, self.pets, self.tags, self.toys, self.rooms, self.stays = _NAMES[kind]
        self.labels = {
            "Owner": self.owners.capitalize(),
            "Pet": self.pets.capitalize(),
            "Tag": self.tags.capitalize(),
            "Toy": self.toys.capitalize(),
            "Room": self.rooms.capitalize(),
            "Stay": self.stays.capitalize(),
            "Seen": f"{self.pets}_seen".title().replace("_", ""),
        }
        _at(
            boot,
            kind,
            *(f"DELETE FROM {t}" for t in _NAMES[kind]),
            f"INSERT INTO {self.owners} VALUES (1, 'ann'), (2, 'bo')",
            f"INSERT INTO {self.pets} VALUES (1, 'rex', 1), (2, 'tom', NULL), (3, 'hidden', NULL)",
            f"INSERT INTO {self.tags} VALUES (1, 1)",
            f"INSERT INTO {self.toys} VALUES (1, NULL)",
            f"INSERT INTO {self.rooms} VALUES ('east', 1, 'e1'), ('west', 1, 'w1')",
            f"INSERT INTO {self.stays} VALUES (1, NULL, NULL), (2, 'west', NULL)",
        )
        for role in _ROLES:
            self.clear(role)

    def clear(self, role: str) -> None:
        status, _, answer = self._call("DELETE", "/data/cypher/session", role, None)
        assert status == 200, answer

    def _call(self, method: str, path: str, role: str, body: Any) -> tuple[int, Any, Any]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.boot.ports['http']}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "x-provisa-role": role},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, resp.headers, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, json.loads(exc.read().decode())

    def held(self) -> dict[str, list[tuple]]:
        """Every row at the source."""
        return {t: _at(self.boot, self.kind, f"SELECT * FROM {t}") for t in _NAMES[self.kind]}

    def refused_whole(self, statement: str, match: str, role: str = _WRITER, **params: Any) -> None:
        """``statement`` is refused, no row is written, and nothing says that one was."""
        before = self.held()
        with pytest.raises(AssertionError, match=match) as refused:
            self.run(statement, role, **params)
        assert self.held() == before
        assert "before it failed is kept" not in str(refused.value)

    def run(
        self, statement: str, role: str = _WRITER, **params: Any
    ) -> tuple[list[dict], dict, list[str]]:
        """What the statement answers: its rows, its counters as Neo4j names them, and what the
        answer says beside them. A refusal is raised with its text."""
        for name, label in self.labels.items():
            statement = statement.replace(f":{name}", f":{label}")
        if self.surface == "bolt":
            return self._bolt(statement, role, params)
        status, headers, answer = self._call(
            "POST", "/data/cypher", role, {"query": statement, "params": params}
        )
        if status != 200:
            raise AssertionError(json.dumps(answer))
        said = json.loads(headers["x-provisa-warnings"]) if "x-provisa-warnings" in headers else []
        counted = answer.get("counters", {})
        # A governed write with no RETURN answers its counters alone.
        rows = answer["rows"] if "rows" in answer else []
        return rows, counted, [w["message"] for w in said if "kept" in w["code"]]

    def _bolt(
        self, statement: str, role: str, params: dict[str, Any]
    ) -> tuple[list[dict], dict, list[str]]:
        from neo4j import GraphDatabase
        from neo4j.exceptions import Neo4jError

        uri = f"bolt://127.0.0.1:{self.boot.ports['bolt']}"
        with GraphDatabase.driver(uri, auth=(role, "")) as driver, driver.session() as session:
            try:
                result = session.run(statement, params)
                rows = [r.data() for r in result]
                summary = result.consume()
            except Neo4jError as exc:
                raise AssertionError(str(exc)) from exc
        counted = {k.replace("_", "-"): v for k, v in vars(summary.counters).items()}
        said = [n["description"] for n in summary.notifications or [] if "kept" in n["code"]]
        return rows, counted, said

    def owner(self, pet: int) -> Any:
        [(held,)] = _at(self.boot, self.kind, f"SELECT owner_id FROM {self.pets} WHERE id = {pet}")
        return held

    def read(self, pet: int, role: str = _WRITER) -> list[str]:
        rows, _, _ = self.run(
            f"MATCH (:Pet {{id: {pet}}})-[:OWNED_BY]->(o:Owner) RETURN o.name AS n", role
        )
        return sorted(r["n"] for r in rows)


@pytest.fixture(params=["http", "bolt"])
def surface(request) -> str:
    return request.param


@pytest.fixture(params=list(_NAMES))
def source(request, server, surface) -> Iterator[Source]:
    before = len(server.log_text())
    made = Source(server, request.param, surface)
    yield made
    # Shown only for a test that failed: what the source holds, and what the server said.
    print(_at(server, made.kind, f"SELECT * FROM {made.pets}"))
    print(server.log_text()[before:][-20000:])


def _ends(pet: int, owner: int) -> str:
    return f"MATCH (p:Pet {{id: {pet}}}), (o:Owner {{id: {owner}}}) "


def _created(counted: dict) -> int:
    return counted.get("relationships-created", 0)


def _said(reason: str) -> list[str]:
    return [f"The relationship OWNED_BY was kept in the session only: {reason}"]


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_an_empty_key_is_set_and_then_left(source, verb):
    _, counted, said = source.run(f"{_ends(2, 2)}{verb} (p)-[:OWNED_BY]->(o)")
    assert (source.owner(2), _created(counted), said) == (2, 1, [])
    assert source.read(2) == ["bo"]
    # It points there already: no relationship is made, by either verb.
    _, counted, said = source.run(f"{_ends(2, 2)}{verb} (o)<-[:OWNED_BY]-(p)")
    assert (source.owner(2), _created(counted), said) == (2, 0, [])
    assert source.read(2) == ["bo"]


def test_merges_of_both_rows_and_it_set_the_key(source):
    for made in (1, 0):
        rows, counted, said = source.run(
            "MERGE (o:Owner {id: 2}) MERGE (p:Pet {id: 2}) MERGE (p)-[:OWNED_BY]->(o) "
            "RETURN p.name AS p, o.name AS o"
        )
        assert (rows, _created(counted), said) == ([{"p": "tom", "o": "bo"}], made, [])
        assert source.owner(2) == 2


def test_a_key_that_points_elsewhere_is_kept_and_the_session_has_the_other(source):
    for created, reason in ((1, _said(_HELD)), (0, [])):  # the second MERGE matches it
        _, counted, said = source.run(f"{_ends(1, 2)}MERGE (p)-[:OWNED_BY]->(o)")
        assert (source.owner(1), _created(counted), said) == (1, created, reason)
    assert source.read(1) == ["ann", "bo"]
    # The session's alone: with the session cleared, the row points where it did.
    source.clear(_WRITER)
    assert source.read(1) == ["ann"]


def test_one_with_properties_is_the_sessions(source):
    rows, _, said = source.run(
        f"{_ends(2, 2)}CREATE (p)-[r:OWNED_BY {{since: 4}}]->(o) RETURN r.since AS n"
    )
    assert (rows, said) == ([{"n": 4}], _said(_PROPERTIES))
    assert source.owner(2) is None


def test_it_is_returned_by_its_own_statement(source):
    rows, _, _ = source.run(
        f"{_ends(2, 2)}CREATE (p)-[r:OWNED_BY]->(o) RETURN p.name AS p, type(r) AS t, o.name AS o"
    )
    assert rows == [{"p": "tom", "t": "OWNED_BY", "o": "bo"}]
    assert source.owner(2) == 2


def test_a_row_made_with_its_relationship_is_written_with_the_key(source):
    _, counted, said = source.run(
        "MATCH (o:Owner {id: 2}) CREATE (p:Pet {id: 7, name: 'new'})-[:OWNED_BY]->(o)"
    )
    assert (source.owner(7), said) == (2, [])
    assert (counted["nodes-created"], _created(counted)) == (1, 1)
    # Where the key may not be empty, that is the only way to make the row.
    source.run("MATCH (o:Owner {id: 2}) CREATE (:Tag {id: 7})-[:WORN_BY]->(o)")
    held = _at(source.boot, source.kind, f"SELECT id, owner_id FROM {source.tags} ORDER BY id")
    assert held == [(1, 1), (7, 2)]


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_the_key_is_set_in_the_end_the_relationship_leads_to(source, verb):
    _, counted, said = source.run(
        f"MATCH (o:Owner {{id: 2}}), (t:Toy {{id: 1}}) {verb} (o)-[:KEEPS]->(t)"
    )
    assert (_created(counted), said) == (1, [])
    assert _at(source.boot, source.kind, f"SELECT owner_id FROM {source.toys}") == [(2,)]
    rows, _, _ = source.run("MATCH (o:Owner)-[:KEEPS]->(t:Toy) RETURN o.name AS o, t.id AS t")
    assert rows == [{"o": "bo", "t": 1}]


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_a_key_of_two_columns_is_set_read_and_emptied_whole(source, verb):
    def held() -> list[tuple]:
        return _at(
            source.boot, source.kind, f"SELECT id, house, door FROM {source.stays} ORDER BY id"
        )

    east = "MATCH (s:Stay {id: 1}), (r:Room {house: 'east', door: 1})"
    _, counted, said = source.run(f"{east} {verb} (s)-[:STAYS_IN]->(r)")
    assert (_created(counted), said) == (1, [])
    assert held() == [(1, "east", 1), (2, "west", None)]
    for read in ("(s:Stay)-[:STAYS_IN]->(r:Room)", "(r:Room)<-[]-(s:Stay)"):
        rows, _, _ = source.run(f"MATCH {read} RETURN s.id AS s, r.name AS r")
        assert rows == [{"s": 1, "r": "e1"}]
    # It has part of another room's key: nothing of it is overwritten.
    _, _, said = source.run(
        "MATCH (s:Stay {id: 2}), (r:Room {house: 'east', door: 1}) CREATE (s)-[:STAYS_IN]->(r)"
    )
    assert said == [f"The relationship STAYS_IN was kept in the session only: {_HELD}"]
    source.clear(_WRITER)
    _, counted, _ = source.run("MATCH (:Stay {id: 1})-[r:STAYS_IN]->(:Room) DELETE r")
    assert counted["relationships-deleted"] == 1
    assert held() == [(1, None, None), (2, "west", None)]


def test_one_whose_key_a_view_holds_is_the_sessions(source):
    _, counted, said = source.run(
        "MATCH (p:Seen {id: 2}), (o:Owner {id: 2}) CREATE (p)-[:SEEN_WITH]->(o)"
    )
    assert said == [f"The relationship SEEN_WITH was kept in the session only: {_NOT_THE_SOURCES}"]
    assert (source.owner(2), _created(counted)) == (None, 1)
    rows, _, _ = source.run("MATCH (:Seen {id: 2})-[:SEEN_WITH]->(o:Owner) RETURN o.name AS n")
    assert rows == [{"n": "bo"}]


def test_one_given_a_property_after_it_is_made_is_the_sessions(source):
    rows, _, said = source.run(
        f"{_ends(2, 2)}CREATE (p)-[r:OWNED_BY]->(o) SET r.since = 4 RETURN r.since AS n"
    )
    assert (rows, said) == ([{"n": 4}], _said(_PROPERTIES))
    assert source.owner(2) is None


def test_a_delete_empties_the_key_or_is_refused_by_name(source):
    _, counted, _ = source.run("MATCH (:Pet {id: 1})-[r:OWNED_BY]->(:Owner) DELETE r")
    assert (source.owner(1), counted["relationships-deleted"]) == (None, 1)
    assert source.read(1) == []
    with pytest.raises(AssertionError, match="WORN_BY relationship is the owner"):
        source.run("MATCH (:Tag)-[r:WORN_BY]->(:Owner) DELETE r")
    assert _at(source.boot, source.kind, f"SELECT id, owner_id FROM {source.tags}") == [(1, 1)]


def test_a_role_with_no_right_to_the_row_has_it_in_its_session(source):
    _, _, said = source.run(f"{_ends(2, 2)}CREATE (p)-[:OWNED_BY]->(o)", _READER)
    assert (source.owner(2), said) == (None, _said(_NOT_THE_ROLES))
    assert source.read(2, _READER) == ["bo"]
    source.clear(_READER)
    assert source.read(2, _READER) == []
    # A row the role's rule hides is no end.
    _, counted, said = source.run(f"{_ends(3, 2)}CREATE (p)-[:OWNED_BY]->(o)")
    assert (source.owner(3), _created(counted), said) == (None, 0, [])


@pytest.mark.parametrize("role", [_MASKED, _BLIND])
def test_a_role_that_does_not_read_the_key_is_told_nothing_of_it(source, role):
    # Points there, elsewhere, nowhere: one answer and one count, and nothing is written.
    answers = []
    for pet, owner in ((1, 1), (1, 2), (2, 2)):
        _, counted, said = source.run(f"{_ends(pet, owner)}CREATE (p)-[:OWNED_BY]->(o)", role)
        answers.append((counted, said))
    assert answers[0] == answers[1] == answers[2]
    assert answers[0][1] == _said(_NOT_THE_ROLES)
    assert (source.owner(1), source.owner(2)) == (1, None)


@pytest.mark.parametrize("role", [_MASKED, _BLIND])
def test_a_merge_tells_that_role_no_more_than_its_match_does(source, role):
    for pet, owner in ((1, 1), (1, 2), (2, 2)):
        shown, _, _ = source.run(
            f"MATCH (:Pet {{id: {pet}}})-[r:OWNED_BY]->(:Owner {{id: {owner}}}) RETURN type(r) AS t",
            role,
        )
        _, counted, said = source.run(f"{_ends(pet, owner)}MERGE (p)-[:OWNED_BY]->(o)", role)
        assert _created(counted) == 1 - len(shown)
        assert said == ([] if shown else _said(_NOT_THE_ROLES))
    assert (source.owner(1), source.owner(2)) == (1, None)


def test_a_role_the_key_is_hidden_from_reads_the_same_once_it_keeps_one(source):
    # Pet 4's owner is one this role's rule hides from it.
    _at(
        source.boot,
        source.kind,
        f"INSERT INTO {source.owners} VALUES (3, 'secret')",
        f"INSERT INTO {source.pets} VALUES (4, 'may', 3), (5, 'ivy', 1)",
    )
    before = source.read(4, _BLIND), source.read(5, _BLIND)
    source.run(f"{_ends(2, 2)}CREATE (p)-[:OWNED_BY]->(o)", _BLIND)
    assert before == ([], ["ann"]) == (source.read(4, _BLIND), source.read(5, _BLIND))
    assert source.read(2, _BLIND) == ["bo"]
    rows, _, _ = source.run("MATCH (p:Pet) RETURN p.id AS i ORDER BY i", _BLIND)
    assert [r["i"] for r in rows] == [1, 2, 3, 4, 5]


def test_both_ends_are_returned_where_it_has_no_name(source):
    for owner, name in ((1, "ann"), (2, "bo")):  # the model's, then the session's
        rows, _, _ = source.run(
            f"{_ends(1, owner)}CREATE (p)-[:OWNED_BY]->(o) RETURN p.name AS p, o.name AS o"
        )
        assert rows == [{"p": "rex", "o": name}]


def test_a_wrong_write_is_still_an_error(source):
    with pytest.raises(AssertionError, match="(?i)colour"):
        source.run("MATCH (o:Owner {id: 2}) CREATE (:Pet {id: 8, colour: 'x'})-[:OWNED_BY]->(o)")
    assert _at(source.boot, source.kind, f"SELECT id FROM {source.pets} WHERE id = 8") == []


@pytest.mark.parametrize("kind", list(_NAMES))
def test_of_two_writers_at_once_one_sets_the_key(server, kind):
    source = Source(server, kind, "http")
    for _ in range(5):
        _at(server, kind, f"UPDATE {source.pets} SET owner_id = NULL WHERE id = 2")
        source.clear(_WRITER)

        def write(owner: int) -> list[str]:
            return source.run(f"{_ends(2, owner)}CREATE (p)-[:OWNED_BY]->(o)")[2]

        with ThreadPoolExecutor(2) as pool:
            said = dict(zip((1, 2), pool.map(write, (1, 2)), strict=True))
        # The one that set it says nothing; the other is told it is the session's.
        assert said == {o: [] if o == source.owner(2) else _said(_HELD) for o in (1, 2)}


_GUARD = "Invalid JOIN"
_BULK = "UNWIND [{p: 2, o: 2}, {p: 20, o: 1}] AS x "


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (t:Toy {id: 1}) MERGE (a:Pet {id: 21}) MERGE (a)-[:LIKES]->(t)",
        "MERGE (a:Pet {id: 21}) MERGE (t:Toy {id: 9}) MERGE (a)-[:LIKES]->(t)",
        _BULK + "MERGE (a:Pet {id: x.p}) MERGE (t:Toy {id: x.o}) MERGE (a)-[:LIKES]->(t)",
        "MERGE (a:Pet {id: 21}) MERGE (b:Owner {id: 2}) MERGE (t:Toy {id: 2}) "
        "MERGE (a)-[:OWNED_BY]->(t) MERGE (a)-[:OWNED_BY]->(b)",
        "MATCH (p:Pet {id: 2}) MERGE (t:Toy {id: 60}) RETURN p.name AS p, t.id AS t",
        "MATCH (a:Pet {id: 2}), (b:Tag {id: 1}) "
        "CREATE (a)-[:OWNED_BY]->(:Owner {id: 50})<-[:WORN_BY]-(b) RETURN a.name AS a, b.id AS b",
        "MATCH (t:Toy {id: 1}), (p:Pet {id: 2}) "
        "CREATE (t)<-[:KEEPS]-(:Owner {id: 51})<-[:OWNED_BY]-(p) RETURN t.id AS t, p.id AS p",
        "MATCH (o:Owner {id: 2}) CREATE (p:Pet {id: 24})-[:OWNED_BY]->(o) SET p.name = 'n' "
        "RETURN p.name AS p, o.name AS o",
        "MATCH (p:Pet {id: 2}), (o:Owner {id: 2}) CREATE (p)-[:OWNED_BY]->(o) SET p.name = 'n' "
        "RETURN p.name AS p, o.name AS o",
    ],
)
def test_a_join_a_later_clause_makes_is_refused_before_a_write(source, statement):
    source.refused_whole(statement, _GUARD)


def test_a_merge_whose_set_changes_what_it_is_found_by_is_refused_before_a_write(source):
    source.refused_whole(
        "MERGE (a:Pet {id: 22}) ON CREATE SET a.id = 23 MERGE (b:Owner {id: 1}) "
        "MERGE (a)-[:OWNED_BY]->(b)",
        "ON CREATE or ON MATCH SET changed",
    )


@pytest.mark.parametrize(
    "merges",
    [
        "MERGE (myPet:Pet {id: aRow.p, name: aRow.n}) MERGE (b:Owner {id: aRow.o})",
        "MERGE (b:Owner {id: aRow.o}) MERGE (myPet:Pet {id: aRow.p, name: aRow.n})",
    ],
)
@pytest.mark.parametrize(
    "rows", ["[{p: 2, n: 'tom', o: 2}, {p: 20, n: 'new', o: 1}]", "$rows"], ids=["list", "param"]
)
def test_a_bulk_upsert_of_both_rows_and_it(source, merges, rows):
    done, counted, said = source.run(
        f"UNWIND {rows} AS aRow {merges} MERGE (myPet)-[:OWNED_BY]->(b) "
        "RETURN myPet.id AS a, b.id AS b",
        rows=[{"p": 2, "n": "tom", "o": 2}, {"p": 20, "n": "new", "o": 1}],
    )
    assert sorted((r["a"], r["b"]) for r in done) == [(2, 2), (20, 1)]
    assert (source.owner(2), source.owner(20)) == (2, 1)
    assert (counted["nodes-created"], _created(counted), said) == (1, 2, [])


def test_a_merge_by_a_value_of_a_column_is_still_a_join(source):
    source.refused_whole(
        "MATCH (p:Pet) WITH p.id AS x MERGE (a:Pet {id: 50, name: 'z'}) MERGE (o:Owner {id: x}) "
        "MERGE (a)-[:OWNED_BY]->(o)",
        _GUARD,
    )


def test_a_new_row_that_states_its_key_by_name_is_written(source):
    _, _, said = source.run(
        "MATCH (o:Owner {id: 2}) CREATE (:Pet {id: 43, name: 'z', ownerId: 2})-[:OWNED_BY]->(o)"
    )
    assert (source.owner(43), said) == (2, [])


def test_a_clients_own_parameter_is_never_the_rows_a_write_gave(source):
    source.refused_whole(
        "UNWIND $__bound AS __b MATCH (p) WHERE provisa.nodeIdentity(p) = __b.p "
        "MATCH (c) WHERE provisa.nodeIdentity(c) = __b.c CREATE (p)-[:OWNED_BY]->(c)",
        _GUARD,
        __bound=[{"p": "x"}],
    )
