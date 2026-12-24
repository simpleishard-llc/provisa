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
import re
import time
from urllib.parse import quote, quote_plus

import pytest
from pydantic import BaseModel

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import credential_class, redaction
from tests.frozen_heap import cpu_costs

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
    out = redaction.redact_statement(sql, "acme", "sql")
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


def _string_types() -> frozenset:
    from sqlglot.tokens import TokenType

    return frozenset(
        {
            TokenType.STRING,
            TokenType.NATIONAL_STRING,
            TokenType.RAW_STRING,
            TokenType.NATIONAL_RAW_STRING,
            TokenType.BYTE_STRING,
            TokenType.UNICODE_STRING,
            TokenType.HEREDOC_STRING,
            TokenType.HEX_STRING,
            TokenType.BIT_STRING,
        }
    )


_STRING_TYPES = _string_types()


def _code(sql: str) -> list[str] | None:
    """What the statement ``sql`` says outside its string literals, token by token: what it reads
    is named there. None when the tokenizer Provisa parses SQL with does not read it."""
    from sqlglot.dialects.postgres import Postgres
    from sqlglot.errors import TokenError

    strings = _STRING_TYPES
    try:
        tokens = Postgres().tokenize(sql)
    except TokenError:
        return None
    return [sql[t.start : t.end + 1] for t in tokens if t.token_type not in strings]


#: The joins after which a credential's value stands: an equality or an assignment, and a range
#: (REQ-2087, release review 11: a credential column's value in any comparison is hidden).
_JOINED = ("=", "==", ":=", "=>", "!=", "<>", "<", ">", "<=", ">=", "<=>")


def _credential_names_hidden(code: list[str]) -> list[str]:
    """``code`` with each double-quoted value that stands where a credential does as an audit row
    keeps it: after a credential's field and a join, in the parentheses that may wrap it there
    (REQ-2087, amended 2026-12-15: parenthesized operands and double-quoted values in every
    comparison form), or after PASSWORD with nothing between, a value is hidden whatever its
    quoting (amended 2026-12-15, whatever the value, everywhere). A name a ``.`` follows is the
    first part of a qualified name, and stays."""
    from provisa.security.credential_positions import names_a_credential

    kept = list(code)
    for i, token in enumerate(code):
        if not token.startswith('"') or (i + 1 < len(code) and code[i + 1] == "."):
            continue
        opened = i
        while opened > 0 and code[opened - 1] == "(":
            opened -= 1
        field = opened - 1
        while field >= 0 and code[field] and set(code[field]) <= set("=:<>!"):
            field -= 1
        if field < 0:
            continue
        joined = "".join(code[field + 1 : opened])
        name = code[field].lower()
        if (joined in _JOINED and names_a_credential(name)) or (
            not joined and opened == i and name in ("password", "sslpassword")
        ):
            kept[i] = '"[REDACTED:credential_field]"'
    return kept


#: What has the product read a statement as MySQL reads it as well, beside a quote or a comment
#: Postgres never closes: a ``#`` comment, a backquote, code MySQL runs, a backslash before a quote.
_MYSQL_MARKS = ("#", "`", "/*!", "\\'", '\\"')
_HIDDEN_NAME = '"[REDACTED:credential_field]"'


def _mysql_read(sql: str) -> bool:
    """Whether ``sql`` is read as MySQL reads it as well as Postgres does."""
    return any(mark in sql for mark in _MYSQL_MARKS) or _code(sql) is None


#: A credential word anywhere in a statement, which makes every literal of it hidden, a number
#: too (REQ-2087, amended 2026-12-16 after review 16).
_CREDENTIAL_WORD = re.compile(
    r"(?i)passw|passphrase|pass(?![a-z])|pwd|(?<![a-z])pw(?![a-z])|secret|token|credential"
    r"|(?:api|access|private|account|master|signing)[_.\- ]?key"
)
#: A number written as code, and the bare marker that stands for one hidden.
_NUMBER = re.compile(r"(?<![\w$.])(?:\d|\.\d)[\w.]*")
_BARE_MARKER = re.compile(r"(?<![\w'\"$])\[REDACTED:credential_field\](?![\w'\"$])")
_HIDDEN_NUMBER = "0"


def _numbers_hidden(sql: str) -> bool:
    """Whether the numbers ``sql`` writes may be hidden: it writes a credential word."""
    return _CREDENTIAL_WORD.search(sql) is not None


def _out_code(out: str) -> list[str] | None:
    """:func:`_code` of a kept statement, a number hidden there read as one number."""
    return _code(_BARE_MARKER.sub(_HIDDEN_NUMBER, out))


def _same_code(
    out: list[str] | None, expected: list[str], mysql: bool, numbers: bool = False
) -> bool:
    """Whether ``out`` (what the kept statement says outside its literals) is ``expected``. Where
    the statement is read as MySQL reads it too, a double-quoted name may be hidden whole: MySQL
    reads a double-quoted string as a string literal, and a literal hidden by either reading is
    hidden (REQ-2087, amended 2026-12-16 after review 16). Where ``numbers``, the statement
    names a credential, and a number of it may be hidden (:func:`_out_code` reads one so)."""
    if out is None or len(out) != len(expected):
        return False
    return all(
        got == want
        or (mysql and want.startswith('"') and got == _HIDDEN_NAME)
        or (numbers and got == _HIDDEN_NUMBER and _NUMBER.fullmatch(want) is not None)
        for got, want in zip(out, expected)
    )


def _same_read(out: str, expected: tuple[list[str], str], numbers: bool = False) -> bool:
    """Whether what ``out`` says up to the quote or comment it never closes, and what follows
    that, are ``expected``; a statement never closed is read as MySQL reads it as well. Where
    ``numbers``, a number may be hidden in either part."""
    read, rest = _read_until_open(_BARE_MARKER.sub(_HIDDEN_NUMBER, out))
    same_rest = rest == expected[1] or (
        numbers and rest == _NUMBER.sub(_HIDDEN_NUMBER, expected[1])
    )
    return same_rest and _same_code(read, expected[0], True, numbers)


def _read_until_open(sql: str) -> tuple[list[str], str]:
    """For a statement the tokenizer does not read: what it says outside its literals up to the
    quote or comment it never closes (the last place before a quote, a comment or a dollar sign
    where what precedes is read), and the text from there on."""
    for at in range(len(sql) - 1, -1, -1):
        if sql[at] in "'\"$" or sql.startswith("/*", at):
            code = _code(sql[:at])
            if code is not None:
                return code, sql[at:]
    return [], sql


def _continued_name(read: list[str], rest: str, sql: str) -> bool:
    """Whether the quote never closed that ``rest`` begins with continues the quoted name ``read``
    ends with (``"a""b`` is one name, its doubled quote inside it): only where the name ends where
    the quote begins. One with a comment or a literal between ends where it ends."""
    return (
        bool(read)
        and rest.startswith('"')
        and read[-1].startswith('"')
        and sql[: len(sql) - len(rest)].endswith(read[-1])
    )


def _opens_where_a_credential_stands(read: list[str], before: str, rest: str) -> bool:
    """Whether the quote or comment never closed that ``rest`` begins with (``before`` is written
    before it, and says ``read`` outside its literals) opens where a credential stands: after a
    credential's field and a join (in the parentheses that may wrap the value), or after the
    field with nothing between. A literal between is no field's value position."""
    from sqlglot.dialects.postgres import Postgres
    from sqlglot.errors import TokenError

    from provisa.security.credential_positions import names_a_credential

    try:
        tokens = Postgres().tokenize(before)
    except TokenError:
        # ``before`` is what _read_until_open read, less a quoted name the quote continues: the
        # tokenizer reads it. One it does not read is a defect of this test's own reading.
        raise AssertionError(f"the generated family read {before!r} as code") from None
    if tokens and tokens[-1].token_type in _STRING_TYPES:
        # A literal right before the quote is continued by it ('' inside a literal): the
        # quote that never closes is that literal's own. A dollar-quoted literal ends at its own
        # tag and is never continued: the quote after it opens a literal of its own.
        last = tokens[-1]
        if not (rest.startswith("'") and last.end + 1 == len(before) and before[last.start] != "$"):
            return False
        tokens = tokens[:-1]
    if not read or not tokens:
        return False
    end = len(read)
    while end > 0 and read[end - 1] == "(":
        end -= 1
    field = end - 1
    while field >= 0 and read[field] and set(read[field]) <= set("=:<>!"):
        field -= 1
    if field < 0 or not names_a_credential(read[field].lower()):
        return False
    joined = "".join(read[field + 1 : end])
    return joined in _JOINED or (not joined and end == len(read))


@pytest.mark.parametrize("seed", range(1, 21))
def test_no_written_comment_or_quote_hides_a_table(seed):
    """A generated family: every field name, join and opener before a read, every closer after.
    What a statement that lexes says outside its literals is kept token for token. A statement
    that does not lex (a quote or comment never closed) is kept as its log line reads it:
    whatever the log line hides, the kept statement hides, and nothing more (REQ-2087, amended
    2026-12-16 after fix 22, aa63c376e6). Run at seeds 1 to 20."""
    r = random.Random(seed)
    for _ in range(3000):
        before = (
            r.choice(_OPENERS) + " " + r.choice(_FIELDS) + r.choice(_JOINS) + r.choice(_OPENERS)
        )
        after = r.choice(_CLOSERS) + r.choice(_OPENERS)
        sql = f"SELECT {before} max(ssn_col) FROM hr.payroll_tab {after} WHERE 1 = 1"
        out = redaction.redact_statement(sql, "acme", "sql")
        code = _code(sql)
        if code is None:
            assert out == redaction.redact(sql, "acme"), (sql, out)
        else:
            assert _same_code(
                _out_code(out),
                _credential_names_hidden(code),
                _mysql_read(sql),
                _numbers_hidden(sql),
            ), (sql, out)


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
    out = redaction.redact_statement(sql, "acme", "sql")
    assert "harvest" not in out, out


def test_a_held_random_credential_is_replaced_in_a_statement():
    redaction.note_secret_value("credential", PW)
    assert PW not in redaction.redact_statement(f"SELECT '{PW}' FROM t -- {PW}", "acme", "sql")


def test_a_card_number_in_a_statement_is_replaced():
    out = redaction.redact_statement("SELECT * FROM t WHERE card = 4111111111111111", "acme", "sql")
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


class _Login(BaseModel):
    """A sign-in body. At module level: under ``from __future__ import annotations`` FastAPI reads
    a handler's annotations by name from the module, and one defined in the test function is not
    found there, so the body would be read as a query parameter."""

    username: str
    password: str


def test_a_refused_body_does_not_echo_what_was_sent():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from provisa.api.error_redaction import ErrorRedactionMiddleware

    app = FastAPI()

    @app.post("/auth/login")
    def login(body: _Login) -> dict:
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
            source_id="s",
            source_type="postgresql",
            host="h",
            port=1,
            database="d",
            user="u",
            made_at=0,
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
        redaction.redact_statement(text, "acme", "sql")


def test_hostile_text_costs_time_in_proportion(monkeypatch):
    """What the text costs, and nothing of what the process held before: the objects alive when
    it begins are frozen out of the collector, so a full collection that the call's own objects
    set off walks those alone, and not a heap the tests run before it in this worker left. Such a
    walk costs as the heap is large, once, whatever the text. No statement is kept, so one read
    again is redacted again."""
    monkeypatch.setattr(redaction, "STATEMENT_MEMO_SIZE", 0)
    redaction.note_secret_value("credential", PW)
    size = 100_000
    units = ["password \"", "password=", "password='", "basic AAAA", "://a:b", "--password ",
             "\\", "('password','", "password={", "PWD={a;", "/* password=' */", "IDENTIFIED BY ",
             "postgresql('a','", "'a'||", "-- x\n"]  # fmt: skip
    slow = {}
    for unit in units:

        def hide(n: int, unit: str = unit) -> None:
            text = (unit * (n // len(unit) + 1))[:n]
            redaction.client_redact(text, "acme")
            redaction.redact_statement(text, "acme", "sql")

        took = cpu_costs(hide, size, 2 * size, 3)
        if took[1] > 3 * took[0] and took[1] > 0.3:
            slow[unit] = took
    assert not slow, slow


@pytest.mark.parametrize(
    ("unit", "hide"),
    [
        ("password=", lambda text: redaction.client_redact(text, "acme")),
        ("https://h/token/a ", lambda text: redaction.client_redact(text, "acme")),
        ("/* a */ ", lambda text: redaction.redact_statement(text, "acme", "sql")),
    ],
    ids=["credential_words", "url_paths", "block_comments"],
)
def test_a_text_hidden_again_costs_what_it_cost_the_first_time(monkeypatch, unit, hide):
    """The same line written again is another string of the same characters. What was read of the
    first was found for the second by comparing the two whole, at each word and each comment: the
    second read of 1.2 MB took three times the first, and of a statement of comments ten."""
    monkeypatch.setattr(redaction, "STATEMENT_MEMO_SIZE", 0)  # one read again is redacted again
    body = unit * (1_200_000 // len(unit))
    first, again = 0, 1
    texts = 0

    def read(which: int) -> None:
        nonlocal texts
        texts += which == first
        hide(f"{texts} {body}")

    took = cpu_costs(read, first, again, 2)
    assert took[1] <= 2 * took[0], took


def test_time_taken_from_the_thread_is_no_cost_of_its_work():
    """A runner that gives the core to another process while the longer text is read."""

    def work(n: int) -> None:
        sum(range(n))
        if n > 1_000_000:
            time.sleep(0.2)

    took = cpu_costs(work, 1_000_000, 2_000_000, 3)
    assert took[1] <= 3 * took[0], took


def test_work_that_grows_with_the_square_is_over_the_bound():
    def work(n: int) -> None:
        for _ in range(n):
            sum(range(n))

    took = cpu_costs(work, 1_000, 4_000, 3)
    assert took[1] > 3 * took[0], took


# --- the language a kept statement is written in ------------------------------------------------

#: Statements of a language that writes its strings with backslash escapes, which SQL does not
#: read: read as SQL, their quotes would pair otherwise than they do.
_OTHER_LANGUAGES = [
    ("graphql", '{ x(s: "\\"\'"), password: hr_payroll { ssn }, y(s: "\'\\"") }'),
    (
        "graphql",
        '{ orders(where: {note: {_eq: "\\"\'"}}), password: hr_payroll { ssn }, '
        'customers(where: {note: {_eq: "\'\\""}}) { id } }',
    ),
    (
        "cypher",
        "MATCH (p:Payroll) WHERE p.note = '\\'' RETURN {password: p.ssn} AS hr_payroll, '\\''",
    ),
    ("cypher", 'MATCH (p:hr_payroll) WHERE p.n = "\'" RETURN p.ssn, {token: 1} , "\'"'),
    (
        "cypher",
        "MATCH (a) WHERE a.n = '\\'' WITH a, {token: p.ssn} AS m MATCH (p:hr_payroll) "
        "RETURN p.ssn, '\\''",
    ),
    (
        "sparql",
        'SELECT ?ssn WHERE { ?p :note "\'" , password: hr_payroll ; :ssn ?ssn . ?p :n "\'" }',
    ),
    (
        "sparql",
        "PREFIX password: <urn:hr:> SELECT ?v WHERE { ?p :n '\\'' ; password:payroll_ssn ?v ; "
        ":m '\\'' }",
    ),
]


@pytest.mark.parametrize(("language", "statement"), _OTHER_LANGUAGES)
def test_a_statement_of_another_language_keeps_what_it_read(language, statement):
    assert redaction.redact_statement(statement, "acme", language) == statement


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        # The literal after password = is hidden whatever its length (REQ-2087, amended
        # 2026-12-15); read as the dialect reads E'\\'', each literal is its own, and each is
        # hidden in a statement naming a credential field (amended 2026-12-16).
        (
            "SELECT ssn FROM hr.payroll WHERE note = E'\\'' OR password = 'x'",
            "SELECT ssn FROM hr.payroll WHERE note = E'[REDACTED:credential_field]' OR password = "
            "'[REDACTED:credential_field]'",
        ),
        (
            "SELECT /* /* */ password = ' */ ssn FROM hr.payroll /* ' */",
            "SELECT /* /* */ password = ' */ ssn FROM hr.payroll /* ' */",
        ),
        # The dollar-quoted literal holds a credential word, so the statement names a credential
        # field and every literal of it is hidden, the dollar-quoted one whole (REQ-2087, amended
        # 2026-12-16 after review 16: any string literal holding a credential word).
        (
            "SELECT ssn FROM hr.payroll WHERE note = $q$ password=' $q$ AND x = '\\'",
            "SELECT ssn FROM hr.payroll WHERE note = $q$[REDACTED:credential_field]$q$"
            " AND x = '[REDACTED:credential_field]'",
        ),
    ],
)
def test_a_sql_statement_read_as_its_dialect_reads_it_keeps_what_it_read(sql, kept):
    assert redaction.redact_statement(sql, "acme", "sql") == kept


@pytest.mark.parametrize(
    ("language", "quote"), [("sql", "'"), ("graphql", '"'), ("cypher", '"'), ("sparql", '"')]
)
def test_a_held_value_is_replaced_in_a_statement_of_any_language(language, quote):
    """In each language's own string literal: SQL writes a name in double quotes."""
    redaction.note_secret_value("credential", PW)
    statement = f"{{ q(s: {quote}{PW}{quote}) }} 4111111111111111"
    out = redaction.redact_statement(statement, "acme", language)
    assert PW not in out and "4111111111111111" not in out, out


def test_a_comment_between_a_credential_s_name_and_its_literal_hides_nothing():
    out = redaction.redact_statement("ALTER ROLE app PASSWORD /* x */ 'harvest'", "acme", "sql")
    assert "harvest" not in out and "ALTER ROLE app" in out, out


def test_an_audit_row_reads_the_literals_of_sql_alone():
    from datetime import datetime, timezone

    from provisa.audit.writer import AuditRecord

    class _Plain:
        def encrypt(self, data: bytes) -> bytes:
            return data

    def row(text: str, language: str) -> bytes:
        record = AuditRecord(
            record_db=None,
            tenant_id="acme",
            user_id="alice",
            role_id="analyst",
            query_text=text,
            language=language,  # type: ignore[arg-type]
            table_ids=(),
            source="http",
            status_code=200,
            duration_ms=1,
            logged_at=datetime.now(timezone.utc),
            trace_id=None,
            encryption=_Plain(),  # type: ignore[arg-type]
            model_stamp=1,
            model_env="prod",
            enforced={},
            route_reason=None,
            sources=(),
            data_age=None,
            region="default",
            time_travel=None,
            tables=[],
            query_log=True,
        )
        return record.row(None, None)["query_text_enc"]

    graphql = _OTHER_LANGUAGES[1][1]
    assert row(graphql, "graphql") == graphql.encode()
    assert b"harvest" not in row("ALTER ROLE app PASSWORD 'harvest'", "sql")


def test_a_cypher_refusal_is_kept_as_cypher(monkeypatch):
    from provisa.audit import pipeline
    from provisa.audit.context import AuditIdentity, reset_audit_identity, set_audit_identity

    kept = []
    monkeypatch.setattr(pipeline, "enqueue_audit", lambda pending, *a, **k: kept.append(pending))

    class _State:
        model_stamp = 1

    cypher = _OTHER_LANGUAGES[2][1]
    token = set_audit_identity(AuditIdentity("alice", "http"))
    try:
        asyncio.run(
            pipeline.write_denial(cypher, "analyst", None, None, _State(), language="cypher")
        )
    finally:
        reset_audit_identity(token)
    assert [(p.query_text, p.language) for p in kept] == [(cypher, "cypher")]


# --- a server environment credential is the platform's ------------------------------------------


def test_a_server_environment_credential_is_hidden_from_a_caller_of_no_org(monkeypatch):
    from provisa.core.secrets import resolve_secrets

    monkeypatch.setenv("FIX4_SOURCE_PASSWORD", PW)
    assert resolve_secrets("${env:FIX4_SOURCE_PASSWORD}", credential=True) == PW  # acme bound
    assert PW not in redaction.client_redact(f"login failed: {PW}", None)


def test_a_server_environment_credential_is_hidden_from_another_org(monkeypatch):
    from provisa.core.secrets import resolve_secrets

    monkeypatch.setenv("FIX4_SOURCE_PASSWORD", PW)
    resolve_secrets("${env:FIX4_SOURCE_PASSWORD}", credential=True)
    assert PW not in redaction.client_redact(f"login failed: {PW}", "other")


def test_a_key_named_by_its_environment_variable_is_the_platform_s(monkeypatch):
    from provisa.core.secrets import resolve_api_key_field

    monkeypatch.setenv("FIX4_ENDPOINT_KEY", PW)
    assert asyncio.run(resolve_api_key_field("FIX4_ENDPOINT_KEY")) == PW
    assert PW not in redaction.client_redact(f"refused: {PW}", "other")
    assert PW not in redaction.client_redact(f"refused: {PW}", None)


# --- a value typed into a form, in a kept statement ---------------------------------------------


def test_a_typed_value_is_replaced_in_a_statement_only_where_a_credential_stands():
    from provisa.core.secrets import note_entered

    note_entered({"username": "u", "password": "payroll_2024q"})
    kept = redaction.redact_statement("SELECT ssn FROM hr.payroll_2024q", "acme", "sql")
    assert kept == "SELECT ssn FROM hr.payroll_2024q"
    out = redaction.redact_statement("ALTER ROLE u PASSWORD 'payroll_2024q'", "acme", "sql")
    assert "payroll_2024q" not in out, out
    # The text a client is sent still never carries it.
    assert "payroll_2024q" not in redaction.client_redact("refused payroll_2024q", "acme")


def test_a_typed_value_also_resolved_is_replaced_in_a_literal_and_a_comment():
    from provisa.core.secrets import note_entered

    note_entered({"username": "u", "password": PW})
    redaction.note_secret_value("credential", PW)
    out = redaction.redact_statement(f"SELECT '{PW}' FROM t -- {PW}", "acme", "sql")
    assert PW not in out, out


# --- a held value a SQL statement names ----------------------------------------------------------


def test_a_used_source_password_naming_a_table_keeps_the_table_name():
    """A form's password is held again, as stored, once its source is used (executor pool): a
    statement naming a table of that name keeps the name, while the value in a literal or a comment
    is hidden (REQ-2087)."""
    from provisa.core.secrets import note_entered

    note_entered({"username": "u", "password": "payroll_2024q"}, stored=True)
    for sql in [
        "SELECT ssn FROM hr.payroll_2024q",
        'SELECT ssn FROM hr."payroll_2024q"',
        "SELECT payroll_2024q.ssn FROM payroll_2024q JOIN t ON t.id = payroll_2024q.id",
    ]:
        assert redaction.redact_statement(sql, "acme", "sql") == sql
    for sql in [
        "SELECT ssn FROM t WHERE note = 'payroll_2024q'",
        "SELECT ssn FROM t -- payroll_2024q",
        "SELECT ssn FROM t /* payroll_2024q */",
        "SELECT ssn FROM t WHERE note = $$payroll_2024q$$",
        "SELECT dblink_connect('host=h user=u password=payroll_2024q')",
    ]:
        out = redaction.redact_statement(sql, "acme", "sql")
        assert "payroll_2024q" not in out, out
        assert "SELECT ssn FROM t" in out or "dblink_connect" in out, out


def test_a_held_value_naming_a_table_keeps_it_while_the_literal_is_hidden():
    redaction.note_secret_value("credential", PW)
    sql = f"SELECT ssn FROM hr.{PW} WHERE note = '{PW}'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert out.startswith(f"SELECT ssn FROM hr.{PW} WHERE note = '"), out
    assert out.count(PW) == 1, out


def test_a_held_value_no_name_can_be_written_as_is_replaced_where_it_stands_bare():
    """Unquoted, ``Kestrel-7lamp-Qz`` reads as names subtracted: no name the statement read is
    written so, and the held value is hidden; quoted as a name, it is one."""
    redaction.note_secret_value("credential", "Kestrel-7lamp-Qz")
    out = redaction.redact_statement("SELECT * FROM t WHERE x = Kestrel-7lamp-Qz", "acme", "sql")
    assert "Kestrel-7lamp-Qz" not in out and "SELECT * FROM t WHERE x = " in out, out
    sql = 'SELECT * FROM "Kestrel-7lamp-Qz"'
    assert redaction.redact_statement(sql, "acme", "sql") == sql


def test_a_held_value_after_a_quote_never_closed_is_replaced():
    """A statement whose quote is never closed is no SQL the dialect reads: what follows the quote
    is no name the statement read, and a held value there is hidden."""
    redaction.note_secret_value("credential", PW)
    out = redaction.redact_statement(f"SELECT ssn FROM t WHERE note = '{PW}", "acme", "sql")
    assert PW not in out and "SELECT ssn FROM t" in out, out


# --- a login written as a client library writes one ---------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "auth=('u', 'harvest')",
        'auth = ("u", "harvest")',
        "HTTPBasicAuth('u', 'harvest')",
        "password is 'harvest'",
        'Password is "harvest"',
    ],
)
def test_a_login_pair_or_a_quoted_password_is_replaced(text):
    assert "harvest" not in redaction.client_redact(text, "acme")


@pytest.mark.parametrize("text", ["password is required", "auth=(user, word)"])
def test_prose_and_names_around_a_login_stay(text):
    assert redaction.client_redact(text, "acme") == text


@pytest.mark.parametrize(
    ("text", "same_shape"),
    [
        ("mysql -h db -u app -p harvest", "mkdir -p harvest"),
        ("the password is harvest", "the password is expired"),
    ],
)
def test_a_bare_word_after_dash_p_or_password_is_stays(text, same_shape):
    """``-p word`` and an unquoted ``password is word`` are written as ``mkdir -p dir`` and
    "password is expired" are: no text tells a credential there from a name or a word of prose,
    so neither is replaced; a held value there is, as anywhere (REQ-2087)."""
    assert redaction.client_redact(text, "acme") == text
    assert redaction.client_redact(same_shape, "acme") == same_shape
    redaction.note_secret_value("credential", PW)
    assert PW not in redaction.client_redact(text.replace("harvest", PW), "acme")


# --- what a kept statement costs ----------------------------------------------------------------


def test_a_kept_statement_costs_about_one_pass_over_its_text():
    """The audit writer redacts every statement before it writes the row, and a request waits on
    an enqueue while the writer's queue is full: a statement's redaction costs a few passes of the
    regular expression engine over its text, and no reading of it token by token in Python."""
    import re

    redaction.note_secret_value("credential", PW)
    rows = ",".join(f"({i}, 'name {i}', 'x@y.z')" for i in range(10000))
    statement = f"INSERT INTO t VALUES {rows}"

    def best(run) -> float:
        took = []
        for _ in range(5):
            start = time.perf_counter()
            run()
            took.append(time.perf_counter() - start)
        return min(took)

    words = re.compile(r"\w+")
    one_pass = best(lambda: words.findall(statement))
    kept = best(lambda: redaction.redact_statement(statement, "acme", "sql"))
    assert kept < 12 * one_pass, (kept, one_pass)
