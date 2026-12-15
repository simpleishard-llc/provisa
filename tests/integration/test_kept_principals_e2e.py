# Copyright (c) 2026 Kenneth Stott
# Canary: b0f7bf02-6436-4d05-b0fd-afd3c8a24754
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A revocation holds within 5 seconds on the compiled path too (REQ-2404).

One real multi-tenant server on a PostgreSQL control plane of its own, with a compiled path in
front (``kept_principals_app``) that answers from the principal kept for a credential. Each test
brings a person to the point where the path answers for them, writes one revocation from THIS
process, not the server's, and asks without pause: no request begun 5 seconds or more after the
save is answered as before. The operator's ``config.reload_interval`` is ten minutes.

Each write is also made with the control plane's access triggers off. Every request is then still
answered from the kept principal, past the 5 seconds: it is the stamp, and nothing else here, that
ends it."""

# Requirements: REQ-2404, REQ-1263

from __future__ import annotations

import datetime
import itertools
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import bcrypt
import httpx
import psycopg
import pytest
import yaml

from provisa.core import config_stamp
from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_REPO = Path(__file__).resolve().parents[2]
_ORG = "default"  # the org the cloned control plane is laid out for
_SCHEMA = f"org_{_ORG}"
_BOUND_S = 5.0
_PASSWORD = "kept-principals-password"
_HASH = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
_AUTH = {
    "provider": "basic",
    "jwt_secret": "kept-principals-signing-key-not-a-secret",
    "assignments_source": "provisa",
    # A wire sign-in wants one named; nobody here holds it, so nobody acts as it.
    "default_role": "analyst",
    "superuser": {"username": "operator", "password": "kept-principals-operator"},
}
_people = itertools.count()


@dataclass
class Person:
    """A member of the org signed in to the server, with one credential."""

    plane: Plane
    user_id: str
    credential: str

    def ask(self, role: str | None = None, path: str = "/probe") -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.credential}", "X-Org-Provisa": _ORG}
        if role is not None:
            headers["X-Provisa-Role"] = role
        return httpx.get(f"{self.plane.url}{path}", headers=headers, timeout=60)

    def kept(self, role: str | None = None) -> dict:
        """The answer once the compiled path gives it. The first requests write what a sign-in
        records (the person's profile), each of which ends what was kept before it. Answered so
        for longer than the server takes to read a stamp, it stays so."""
        deadline = time.monotonic() + 30
        since = None
        while since is None or time.monotonic() - since < 2:
            answer = self.ask(role)
            assert answer.status_code == 200, answer.text
            if not answer.json()["kept"]:
                since = None
            elif since is None:
                since = time.monotonic()
            assert time.monotonic() < deadline, (
                f"not answered from the kept principal: {answer.text}"
            )
            time.sleep(0.05)
        return answer.json()

    def until(
        self, changed: Callable[[httpx.Response], bool], role: str | None = None
    ) -> httpx.Response:
        """The first answer that ``changed``, asked without pause from a save just made: begun
        within the 5 seconds."""
        saved = time.monotonic()
        while True:
            began = time.monotonic()
            answer = self.ask(role)
            if changed(answer):
                return answer
            assert began - saved < _BOUND_S, answer.text


class Plane:
    """The server's control plane, written by this process on a connection of its own."""

    def __init__(self, server: IsolatedServer) -> None:
        assert server.plane is not None
        self.server = server
        self.url = server.base_url
        self._dsn = server.plane.pg.dsn(server.plane.name)

    def write(self, *statements: str) -> None:
        with psycopg.connect(self._dsn) as conn:
            conn.execute(f'SET search_path TO "{_SCHEMA}", public')  # type: ignore[arg-type]
            for statement in statements:
                written = conn.execute(statement)  # type: ignore[arg-type]
                assert written.rowcount != 0, f"wrote nothing: {statement}"

    def stamps(self) -> list[int]:
        read = " UNION ALL ".join(
            f"SELECT stamp FROM \"{schema}\".config_stamp WHERE kind = '{config_stamp.ACCESS}'"
            for schema in ("public", _SCHEMA)
        )
        with psycopg.connect(self._dsn) as conn:
            return [row[0] for row in conn.execute(read)]  # type: ignore[arg-type]

    def stamped(self, on: bool) -> None:
        """Turn the triggers that advance the stamp on or off, for every table of access."""
        tables = [f'"{_SCHEMA}".{t}' for t in config_stamp.ALSO_ACCESS] + [
            f"{schema}.{table}"
            for schema, named in (
                (f'"{_SCHEMA}"', config_stamp.TENANT_TABLES),
                ("public", config_stamp.PLATFORM_TABLES),
            )
            for table, kind in named.items()
            if kind == config_stamp.ACCESS
        ]
        does = "ENABLE" if on else "DISABLE"
        with psycopg.connect(self._dsn) as conn:
            for table in tables:
                conn.execute(f"ALTER TABLE {table} {does} TRIGGER USER")  # type: ignore[arg-type]

    def person(self, *roles: str, token_for: str | None = None, until: str = "NULL") -> Person:
        """A new member holding ``roles`` until ``until``, signed in; ``token_for``: with a
        personal access token acting as that role in place of the session."""
        user_id = f"person-{next(_people)}"
        self.write(
            "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
            f"VALUES ('{user_id}', '{user_id}', '{_HASH}', '{user_id}@kept.test', '[]', '{{}}')",
            "INSERT INTO public.user_org_memberships (user_id, org_id) "
            f"VALUES ('{user_id}', '{_ORG}')",
            *(
                "INSERT INTO user_role_assignments (user_id, role_id, domain_id, expires_at) "
                f"VALUES ('{user_id}', '{role}', '*', {until})"
                for role in roles
            ),
        )
        signed_in = httpx.post(
            f"{self.url}/auth/login",
            json={"username": user_id, "password": _PASSWORD},
            timeout=60,
        )
        assert signed_in.status_code == 200, signed_in.text
        person = Person(self, user_id, signed_in.json()["access_token"])
        if token_for is not None:
            issued = httpx.post(
                f"{self.url}/auth/tokens",
                json={"name": "kept", "scopes": [token_for]},
                headers={"Authorization": f"Bearer {person.credential}", "X-Org-Provisa": _ORG},
                timeout=60,
            )
            assert issued.status_code == 200, issued.text
            person.credential = issued.json()["token"]
        return person


@pytest.fixture(scope="module")
def plane(tmp_path_factory):
    with open(_REPO / "tests/fixtures/sample_config.yaml") as f:
        base = yaml.safe_load(f)
    described = {"description": "Kept principals test role.", "domain_access": ["*"]}
    config = {
        "naming": base["naming"],
        "multitenancy": True,
        "roles": [
            *base["roles"],
            {"id": "reviewer", "capabilities": ["usage", "query_development"], **described},
            {"id": "reader", "capabilities": ["usage"], **described},
        ],
        "sources": [],
        "domains": [],
        "tables": [],
        "relationships": [],
    }
    path = tmp_path_factory.mktemp("kept_principals") / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    server = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(path),
        control_plane="own",
        auth=_AUTH,
        app="tests.integration.kept_principals_app:app",
        enable_pgwire=True,
        enable_bolt=True,
        env={"PROVISA_CONFIG_RELOAD_INTERVAL": "600"},
    )
    try:
        server.start()
        yield Plane(server)
    finally:
        server.stop_process()


def _grant_revoked(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer")
    return who, f"DELETE FROM user_role_assignments WHERE user_id = '{who.user_id}'", "reviewer"


def _one_of_two_grants_revoked(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer", "reader")
    gone = f"WHERE user_id = '{who.user_id}' AND role_id = 'reviewer'"
    return who, f"DELETE FROM user_role_assignments {gone}", "reviewer"


def _grant_cut_short(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer")
    ended = f"SET expires_at = now() - interval '1 second' WHERE user_id = '{who.user_id}'"
    return who, f"UPDATE user_role_assignments {ended}", "reviewer"


def _member_removed(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer")
    gone = f"DELETE FROM public.user_org_memberships WHERE user_id = '{who.user_id}'"
    return who, gone, None


def _account_disabled(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer")
    off = f"UPDATE public.local_users SET is_active = false WHERE id = '{who.user_id}'"
    return who, off, None


def _token_revoked(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer", token_for="reviewer")
    revoked = f"SET revoked_at = now() WHERE user_id = '{who.user_id}'"
    return who, f"UPDATE public.personal_access_tokens {revoked}", None


def _token_owner_loses_the_role(plane: Plane) -> tuple[Person, str, str | None]:
    who = plane.person("reviewer", token_for="reviewer")
    return who, f"DELETE FROM user_role_assignments WHERE user_id = '{who.user_id}'", None


_REVOCATIONS = [
    _grant_revoked,
    _one_of_two_grants_revoked,
    _grant_cut_short,
    _member_removed,
    _account_disabled,
    _token_revoked,
    _token_owner_loses_the_role,
]


@pytest.mark.parametrize("revocation", _REVOCATIONS)
def test_a_revocation_holds_within_five_seconds(plane, revocation):
    who, write, role = revocation(plane)
    assert who.kept(role)["role"] == "reviewer"
    plane.write(write)
    who.until(lambda answer: answer.status_code in (401, 403), role)
    assert who.ask(role).status_code in (401, 403)


@pytest.mark.parametrize("protocol", ["pgwire", "bolt"])
def test_a_member_removed_is_signed_out_of_an_open_connection(plane, protocol):
    """Each names the org it opens: the pgwire database, and the Bolt one's first part."""
    who = plane.person("reviewer")
    asks, refused = (_pgwire if protocol == "pgwire" else _bolt)(plane.server, who.user_id)
    asks()
    plane.write(f"DELETE FROM public.user_org_memberships WHERE user_id = '{who.user_id}'")
    saved = time.monotonic()
    with pytest.raises(refused):
        while True:
            began = time.monotonic()
            asks()
            assert began - saved < _BOUND_S
            time.sleep(0.05)


def _pgwire(server: IsolatedServer, user_id: str):
    conn = psycopg.connect(
        host="127.0.0.1",
        port=server.pgwire_port,
        user=user_id,
        password=_PASSWORD,
        dbname=_ORG,
        autocommit=True,
    )
    return lambda: conn.execute("SELECT 1").fetchall(), psycopg.errors.InsufficientPrivilege


def _bolt(server: IsolatedServer, user_id: str):
    from neo4j import GraphDatabase
    from neo4j.exceptions import ClientError

    driver = GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.bolt_port}",
        auth=(user_id, _PASSWORD),
        max_connection_pool_size=1,
    )

    def _asks() -> None:
        with driver.session(database=f"{_ORG}.provisa_reviewer") as session:
            session.run("RETURN 1 AS one").consume()

    return _asks, ClientError


@pytest.mark.parametrize("revocation", _REVOCATIONS)
def test_without_the_stamp_the_same_write_is_not_seen(plane, revocation):
    """The control: the refusal above rests on the trigger."""
    who, write, role = revocation(plane)
    who.kept(role)
    plane.stamped(False)
    try:
        plane.write(write)
        time.sleep(_BOUND_S + 1)
        answered = who.ask(role)
    finally:
        plane.stamped(True)
    assert answered.status_code == 200, answered.text
    assert answered.json()["kept"] is True


def _redefine(plane: Plane, role: str, capabilities: list[str]) -> None:
    plane.write(f"UPDATE roles SET capabilities = '{json.dumps(capabilities)}' WHERE id = '{role}'")


def test_a_redefined_role_is_what_it_now_says_within_five_seconds(plane):
    who = plane.person("reviewer")
    before = who.kept()
    assert before["capabilities"] == ["query_development", "usage"]
    _redefine(plane, "reviewer", ["usage"])
    try:
        narrowed = who.until(lambda answer: answer.json()["capabilities"] == ["usage"])
        assert narrowed.json()["kept"] is False
        # ...and what is kept from here on is the role as it now is.
        assert who.kept()["capabilities"] == ["usage"]
    finally:
        _redefine(plane, "reviewer", ["usage", "query_development"])


def test_without_the_stamp_a_redefined_role_is_not_seen(plane):
    who = plane.person("reviewer")
    who.kept()
    plane.stamped(False)
    try:
        _redefine(plane, "reviewer", ["usage"])
        time.sleep(_BOUND_S + 1)
        answered = who.ask()
        _redefine(plane, "reviewer", ["usage", "query_development"])
    finally:
        plane.stamped(True)
    assert answered.json()["kept"] is True
    assert answered.json()["capabilities"] == ["query_development", "usage"]


def test_a_grant_ends_on_its_own_with_no_write(plane):
    """Its end is a moment, not a write: the kept principal carries it."""
    who = plane.person("reviewer", until="now() + interval '20 seconds'")
    who.kept("reviewer")
    with psycopg.connect(plane._dsn) as conn:
        conn.execute(
            f"SELECT pg_sleep_until(expires_at + interval '1 second') FROM "
            f"\"{_SCHEMA}\".user_role_assignments WHERE user_id = '{who.user_id}'"  # type: ignore[arg-type]
        )
    refused = who.ask("reviewer")
    assert refused.status_code in (401, 403), refused.text


def test_a_kept_principal_answers_only_the_headers_it_was_resolved_for(plane):
    who = plane.person("reviewer", "reader")
    assert who.kept("reviewer")["role"] == "reviewer"
    other = who.ask("reader")
    assert other.status_code == 200, other.text
    assert (other.json()["kept"], other.json()["role"]) == (False, "reader")
    # A role the person does not hold is refused with the first one kept.
    assert who.ask("org_admin").status_code == 403


def test_what_every_request_records_does_not_end_what_is_kept(plane):
    who = plane.person("reviewer", token_for="reviewer")
    who.kept()
    before = plane.stamps()
    now = datetime.datetime.now(datetime.UTC).isoformat()
    plane.write(
        f"UPDATE public.user_profiles SET last_seen = '{now}' WHERE user_id = '{who.user_id}'",
        "UPDATE public.personal_access_tokens "
        f"SET last_used_at = '{now}' WHERE user_id = '{who.user_id}'",
        f"UPDATE user_role_assignments SET last_used_at = '{now}' WHERE user_id = '{who.user_id}'",
    )
    assert plane.stamps() == before
    time.sleep(_BOUND_S + 1)
    assert who.ask().json()["kept"] is True


def test_what_a_lookup_costs(plane, record_property):
    """Reported, not judged: the machine is whatever the run is given."""
    who = plane.person("reviewer")
    who.kept()
    cost = who.ask(path="/probe-cost")
    assert cost.status_code == 200, cost.text
    for name, value in cost.json().items():
        record_property(name, value)
    print(f"one lookup, its stamps compared: {cost.json()}")
    assert cost.json()["cpu_us"] <= cost.json()["wall_us"]
