# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b8f6e-3c41-4b7a-9e62-1f8a0c2d7e94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whose a credential is, what an audit row keeps of a statement, and where a credential stands
(REQ-2087, amended 2026-12-14). Every value here is made up."""

# Requirements: REQ-2087

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from urllib.parse import quote, quote_plus

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import credential_class, redaction

PW = "Kestrel7lampQz"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


# --- 1: an org's store login is that org's -------------------------------------------------------


def test_an_org_store_login_is_matched_in_that_org_alone():
    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(f"postgresql://svc:{PW}@store.example/x", pool_size=1)
    try:
        assert PW not in redaction.client_redact(f"a {PW} b", "acme")
        assert PW in redaction.client_redact(f"a {PW} b", "other")
    finally:
        engine.dispose()


def test_a_shared_store_login_is_not_matched_in_another_org():
    from provisa.federation import store_writer

    dsn = f"postgresql://svc:{PW}@store.example/x"
    store = store_writer.shared_store(dsn)
    try:
        assert PW not in redaction.client_redact(f"a {PW} b", "acme")
        assert PW in redaction.client_redact(f"a {PW} b", "other")
    finally:
        store.db.engine.dispose()
        store_writer._shared.pop(dsn, None)


def test_a_shared_store_login_is_matched_in_each_org_that_uses_it():
    from provisa.federation import store_writer

    dsn = f"postgresql://svc:{PW}@store.example/x"
    store = store_writer.shared_store(dsn)
    try:
        token = set_current_org("other")
        try:
            store_writer.shared_store(dsn)
        finally:
            reset_current_org(token)
        assert PW not in redaction.client_redact(f"a {PW} b", "other")
    finally:
        store.db.engine.dispose()
        store_writer._shared.pop(dsn, None)


def test_a_sync_store_login_is_released_with_its_engine():
    from provisa.core.database import sync_engine_from_url

    engine = sync_engine_from_url(f"postgresql://svc:{PW}@own.example/x")
    assert PW not in redaction.client_redact(f"a {PW} b", "acme")
    assert PW in redaction.client_redact(f"a {PW} b", "other")
    engine.dispose()
    assert PW in redaction.redact(f"a {PW} b", "acme")


def test_rotated_store_logins_do_not_pile_up():
    from provisa.core.database import sync_engine_from_url

    for i in range(50):
        sync_engine_from_url(f"postgresql://svc:Rotated{i}pwQzz@own.example/x").dispose()
    held = sum(len(scope.noted) for scope in redaction._state.scopes.values())
    assert held == 0, held


def test_a_login_used_again_after_a_dispose_is_held_again():
    """The resume watch disposes every pool and the engine goes on: its next connection signs in
    with the same login, which is held again as it does."""
    from sqlalchemy import event

    from provisa.core.database import sync_engine_from_url

    engine = sync_engine_from_url(f"postgresql://svc:{PW}@own.example/x")
    engine.dispose()
    assert PW in redaction.redact(f"a {PW} b", "acme")
    refused = RuntimeError("no server here")

    @event.listens_for(engine, "do_connect")
    def _stop(*_a):
        raise refused

    # Connected from another org's request, it is still the org's store that opened it.
    token = set_current_org("other")
    try:
        with pytest.raises(RuntimeError):
            engine.connect()
    finally:
        reset_current_org(token)
    assert PW not in redaction.redact(f"a {PW} b", "acme")
    assert PW in redaction.redact(f"a {PW} b", "other")
    engine.dispose()


def test_the_server_planes_are_the_platform_s(monkeypatch):
    from provisa.core.models import ControlPlaneConfig

    monkeypatch.setenv("PLATFORM_DATABASE_URL", f"postgresql://admin:{PW}@plane.example/p")
    ControlPlaneConfig().resolved_platform_url()
    assert PW not in redaction.client_redact(f"a {PW} b", "other")


# --- 2: an audit row keeps the statement ---------------------------------------------------------

_HIDERS = [
    '/* password=" */ SELECT ssn FROM hr.payroll',
    "SELECT /*<password>*/ ssn FROM hr.payroll /*<*/",
    "SELECT token=(SELECT/**/max(ssn)FROM/**/hr.payroll)",
    "/*-----BEGIN PRIVATE KEY-----*/ SELECT ssn FROM hr.payroll /*-----END PRIVATE KEY-----*/",
    "SELECT ssn FROM -- bearer\nhr.payroll_of_every_employee",
    "SELECT sig=ssn_of_every_employee FROM hr.payroll",
    "SELECT password = ssn FROM hr.payroll",
    'SELECT "password" = ssn FROM hr.payroll',
    "SELECT ssn FROM hr.payroll WHERE note = 'password=\" ' AND x = 1",
    "SELECT 'Basic ' || ssn FROM hr.payroll",
    "SELECT ssn FROM hr.payroll -- --password \n WHERE 1 = 1",
    "SELECT ('password', ssn) FROM hr.payroll",
]


@pytest.mark.parametrize("sql", _HIDERS)
def test_an_audit_row_keeps_what_the_statement_read(sql):
    out = redaction.redact_statement(sql, "acme")
    assert "hr.payroll" in out, out
    assert "ssn" in out, out


_OPENERS = ["/*", "--", "'", '"', "<", "(", "$$", "/**/", "`"]
_FIELDS = [
    "password",
    "token",
    "secret",
    "pwd",
    "<password>",
    "--password",
    "Basic",
    "sig",
    "PASSWORD",
]
_JOINS = ["=", ":", " ", "='", '="', "=(", " '", ":=", "=>"]
_CLOSERS = ["*/", "\n", "'", '"', ">", ")", "$$", ""]


def _code(sql: str) -> list[str] | None:
    """What the statement ``sql`` says outside its string literals, token by token: what it reads
    is named there. None when the tokenizer Provisa parses SQL with does not read it."""
    from sqlglot.dialects.postgres import Postgres
    from sqlglot.errors import TokenError

    strings = redaction._string_types()
    try:
        tokens = Postgres().tokenize(sql)
    except TokenError:
        return None
    return [sql[t.start : t.end + 1] for t in tokens if t.token_type not in strings]


def test_no_written_comment_or_quote_hides_a_table():
    """A generated family: every field name, join and opener before a read, every closer after.
    What the statement says outside its literals is kept token for token; where the tokenizer
    reads no statement, every name is kept."""
    r = random.Random(11)
    for _ in range(3000):
        before = (
            r.choice(_OPENERS) + " " + r.choice(_FIELDS) + r.choice(_JOINS) + r.choice(_OPENERS)
        )
        after = r.choice(_CLOSERS) + r.choice(_OPENERS)
        sql = f"SELECT {before} max(ssn_col) FROM hr.payroll_tab {after} WHERE 1 = 1"
        out = redaction.redact_statement(sql, "acme")
        code = _code(sql)
        if code is None:
            assert "hr.payroll_tab" in out and "ssn_col" in out, (sql, out)
        else:
            assert _code(out) == code, (sql, out)


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER ROLE app PASSWORD 'harvest'",
        "CREATE USER app IDENTIFIED BY 'harvest'",
        "SELECT * FROM t WHERE password = 'harvest'",
        "SELECT * FROM postgresql('h:1', 'db', 't', 'u', 'harvest')",
        "SELECT dblink_connect('host=h user=u password=harvest')",
        "SELECT * FROM t WHERE conn = 'postgresql://u:harvest@h/d'",
        "CREATE SECRET (TYPE postgres, USER 'u', PASSWORD 'harvest')",
    ],
)
def test_a_literal_where_a_credential_stands_is_replaced(sql):
    out = redaction.redact_statement(sql, "acme")
    assert "harvest" not in out, out


def test_a_held_random_credential_is_replaced_in_a_statement():
    redaction.note_secret_value("credential", PW)
    assert PW not in redaction.redact_statement(f"SELECT '{PW}' FROM t -- {PW}", "acme")


def test_a_card_number_in_a_statement_is_replaced():
    out = redaction.redact_statement("SELECT * FROM t WHERE card = 4111111111111111", "acme")
    assert "4111111111111111" not in out


def test_both_audit_writers_keep_the_statement():
    import inspect

    from provisa.audit import query_log, writer

    for module in (query_log, writer):
        assert "redact_statement(" in inspect.getsource(module), module.__name__


# --- 4: a caller with no org ---------------------------------------------------------------------


def test_text_for_no_org_is_redacted_with_the_shared_values_only():
    redaction.note_secret_value("credential", PW)
    assert PW in redaction.client_redact(f"x {PW} y", None)


def test_an_error_body_for_no_org_is_redacted_with_the_shared_values_only():
    from provisa.api.error_redaction import _redacted

    redaction.note_secret_value("credential", PW)
    token = set_current_org(None)
    try:
        out = _redacted(
            json.dumps({"detail": f"x {PW} y"}).encode(), None, json_body=True, refused_input=False
        )
    finally:
        reset_current_org(token)
    assert PW.encode() in out


def test_a_refused_body_does_not_echo_what_was_sent():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import BaseModel

    from provisa.api.error_redaction import ErrorRedactionMiddleware

    class Login(BaseModel):
        username: str
        password: str

    app = FastAPI()

    @app.post("/auth/login")
    def login(body: Login) -> dict:
        return {}

    app.add_middleware(ErrorRedactionMiddleware)
    redaction.note_secret_value("credential", "harvest2024")
    token = set_current_org(None)
    try:
        sent = {"username": ["autumn2024 harvest2024 spring2024"], "password": "x"}
        answer = TestClient(app).post("/auth/login", json=sent)
    finally:
        reset_current_org(token)
    assert answer.status_code == 422
    assert "autumn2024" not in answer.text and "[REDACTED]" not in answer.text, answer.text
    assert answer.json()["detail"][0]["loc"] == ["body", "username"]


# --- 5: a pool's claim is its driver's -----------------------------------------------------------


class _Driver:
    dialect = "postgres"
    names_own_destination = True
    gate: asyncio.Event | None = None

    def bind_source(self, _source_id):
        pass

    def configure(self, _extra):
        pass

    async def connect(self, *_args):
        pass

    async def close(self):
        if self.gate is not None:
            await self.gate.wait()


def test_a_driver_replaced_while_the_old_one_closes_keeps_its_claim(monkeypatch):
    from provisa.executor import pool as pool_module

    made: list[_Driver] = []

    def create(*_a, **_k):
        made.append(_Driver())
        return made[-1]

    monkeypatch.setattr(pool_module, "create_driver", create)
    monkeypatch.setattr(redaction, "NOTED_LIMIT", 4)

    async def run():
        pool = pool_module.SourcePool()
        given = dict(
            source_id="s", source_type="postgresql", host="h", port=1, database="d", user="u"
        )
        await pool.add(password="Oldpass7Qwx", **given)
        made[0].gate = asyncio.Event()
        removing = asyncio.create_task(pool.remove("s"))
        await asyncio.sleep(0)
        await pool.add(password=PW, **given)
        made[0].gate.set()
        await removing

    asyncio.run(run())
    assert PW not in redaction.redact(f"refused {PW}", "acme")


# --- 6: a token's life ---------------------------------------------------------------------------


@pytest.mark.parametrize("life", [0, -5, "0"])
def test_a_token_of_no_positive_life_has_no_stated_life(life):
    redaction.note_token_answer({"access_token": PW, "expires_in": life}, "issuer")
    redaction.note_secret_value("credential", "Anything88zz")
    assert PW not in redaction.redact(f"refused {PW}", "acme")


# --- 7: what was missed --------------------------------------------------------------------------


def test_the_basic_provider_key_is_registered(monkeypatch):
    from provisa.auth import wiring

    monkeypatch.setenv("R2_JWT", PW)
    wiring._construct_provider({"provider": "basic", "jwt_secret": "${env:R2_JWT}"}, object())
    assert PW not in redaction.redact(f"refused {PW}", "acme")


def test_a_braced_password_is_registered_whole():
    redaction.note_credential_parts("engine_url", "Server=x;PWD={Kest;rel7lamp};UID=u")
    out = redaction.redact("login Kest;rel7lamp failed", "acme")
    assert "rel7lamp" not in out, out


def test_a_braced_password_is_replaced_whole_where_it_stands():
    out = redaction.redact("PWD={Kest;rel7lamp};UID=u", "acme")
    assert "rel7lamp" not in out and "UID=u" in out, out


GUESS = "harvest"


@pytest.mark.parametrize(
    "text",
    [
        f"password={GUESS}",
        f"PWD={GUESS};",
        f"PWD={{{GUESS}}};",
        f"{{'password': '{GUESS}'}}",
        f'{{"password":"{GUESS}"}}',
        f"postgresql://u:{GUESS}@h/d",
        quote(f"postgresql://u:{GUESS}@h/d", safe=""),
        quote_plus(f"UID=u;PWD={GUESS}"),
        "Authorization: Basic " + base64.b64encode(f"u:{GUESS}".encode()).decode(),
        f"IDENTIFIED BY '{GUESS}'",
        f"CREATE SECRET (TYPE postgres, USER 'u', PASSWORD '{GUESS}')",
        f"ATTACH 'host=h password=''{GUESS}''' AS x",
        f"password='{GUESS}'",
        f"--password {GUESS}",
        f"--password={GUESS}",
        f"client_secret: {GUESS}",
        f"clientSecret={GUESS}",
        f"pw={GUESS}",
        f"u/{GUESS}@h:1521/x",
        f"PostgreSQL('h:1','db','t','u','{GUESS}')",
        f"connection-password={GUESS}",
        f"\"connection-password\" = '{GUESS}'",
        f"user=u password={GUESS} host=h",
        f"SecretStr('{GUESS}')",
        f"password=b'{GUESS}'",
        f"password: '{GUESS}'",
        f"Password : {GUESS}",
        f'password\\":\\"{GUESS}\\"',
        f"<password>{GUESS}</password>",
        f"X-API-Key: {GUESS}",
        f"IDENTIFIED BY {GUESS}",
        f'IDENTIFIED BY "{GUESS}"',
        f"ALTER USER u PASSWORD '{GUESS}'",
        f"password_ref={GUESS}",
        f"pass={GUESS}",
        f"passphrase={GUESS}",
        f"sas_token={GUESS}",
        f"secret_key={GUESS}",
        f"aws_secret_access_key={GUESS}",
        f"credentials_json={GUESS}",
        f"password={GUESS}, x=1",
        f"sslpassword={GUESS}",
        f"bind_password={GUESS}",
        f"password%3D{GUESS}",
        f"password\n  '{GUESS}'",
        f"[password]: {GUESS}",
        f"redis://:{GUESS}@h",
        f"https://{GUESS}@h",
        f'password="{GUESS}"',
        f"password:{GUESS}",
    ],
    ids=lambda t: t[:38],
)
def test_a_guessable_value_is_replaced_where_a_credential_stands(text):
    redaction.note_secret_value("credential", GUESS)
    out = redaction.client_redact(text, "acme")
    assert GUESS not in out, out


# --- 8: an explicit rule -------------------------------------------------------------------------


def test_an_explicit_rule_replaces_its_value_a_word_included():
    rules = redaction.parse_rules([{"name": "codename", "reference": "${secret:cn}"}], "org")
    redaction.set_org("acme", rules, {}, lambda _reference: "bluebird")
    assert "bluebird" not in redaction.redact("project bluebird starts", "acme")
    assert "bluebird" in redaction.redact("project bluebird starts", "other")


# --- digits only ---------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["12345678", "20241231", "000000000000"])
def test_a_value_of_digits_only_is_guessable(value):
    assert credential_class.is_guessable(value)
    redaction.note_secret_value("credential", value)
    assert value in redaction.redact(f"order {value} shipped", "acme")
    assert value not in redaction.redact(f"password={value}", "acme")


# --- what is no worse --------------------------------------------------------------------------


def test_malformed_text_raises_nothing():
    r = random.Random(3)
    bits = ["password", "=", ":", "'", '"', "\\", "x4", "\\x41", "\\u00e9", "\\ud83d", "%41",
            "%zz", "+", "\0", "://", "@", "u", " ", "\n", "basic ", "AHUA", "[REDACTED:a]", "${",
            "}", "''", "\\777", "token", "{", "[", "é", "<password>", "<", "--", "(", ",", "/*",
            "*/", "$$", "PWD={", "IDENTIFIED BY ", "postgresql('"]  # fmt: skip
    for _ in range(20000):
        text = "".join(r.choice(bits) for _ in range(r.randint(1, 25)))
        redaction.client_redact(text, "acme")
        redaction.redact_statement(text, "acme")


def test_hostile_text_costs_time_in_proportion():
    redaction.note_secret_value("credential", PW)
    size = 100_000
    units = ["password \"", "password=", "password='", "basic AAAA", "://a:b", "--password ",
             "\\", "('password','", "password={", "PWD={a;", "/* password=' */", "IDENTIFIED BY ",
             "postgresql('a','", "'a'||", "-- x\n"]  # fmt: skip
    slow = {}
    for unit in units:
        took = []
        for n in (size, 2 * size):
            text = (unit * (n // len(unit) + 1))[:n]
            start = time.perf_counter()
            redaction.client_redact(text, "acme")
            redaction.redact_statement(text, "acme")
            took.append(time.perf_counter() - start)
        if took[1] > 3 * took[0] and took[1] > 0.3 or took[1] > 2:
            slow[unit] = took
    assert not slow, slow
