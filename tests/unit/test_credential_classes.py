# Copyright (c) 2026 Kenneth Stott
# Canary: 32d3503c-5db4-4d61-8f79-cae01b01fffd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which credentials central redaction replaces wherever they appear, and which only where a
credential stands (REQ-2087, amended 2026-12-14). Every value here is made up."""

# Requirements: REQ-2087

from __future__ import annotations

import base64
import gc
import gzip
import json
import math
import re
import subprocess
import sys
import time
import tomllib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.core.secrets import holds_secret, note_entered
from provisa.security import credential_class, credential_positions, redaction

RANDOM = "Kq7vZ2xWm4Rt"
WORD = "harvest"
#: Never registered: what a guess that is wrong reads like.
WRONG = "orchard"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


# --- the class of a value -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "x7Qp2Lk",  # short
        "harvest",
        "postgres",
        "provisa",
        "minioadmin",
        "changeme",
        "payrolls",
        "correcthorsebatterystaple",
        "CorrectHorseBattery",
        "CORRECT-HORSE",
        "correct horse battery staple",
        "let.me.in.now",
        "12345678",  # digits alone, of any length (REQ-2087, amended 2026-12-14)
    ],
)
def test_short_values_and_common_words_are_guessable(value):
    assert credential_class.is_guessable(value)


@pytest.mark.parametrize(
    "value",
    [
        RANDOM,
        "xkqzjwvp",  # letters that are no words
        "harvest2024",  # a word beside digits is not certainly a guess
        "harvest!lamp",
        "s3cr3t-warehouse-pw",
        "svc_orders_rw",
        "hArVeSt-lamp",  # words are not written so
        "pässwörter",
        "harvest " * 20,  # past the length of a phrase
    ],
)
def test_a_value_not_certainly_guessable_is_treated_as_random(value):
    assert not credential_class.is_guessable(value)


def test_the_rule_is_asked_when_a_value_is_registered_and_never_as_text_is_written(monkeypatch):
    asked = []
    real = credential_class.is_guessable
    monkeypatch.setattr(redaction, "is_guessable", lambda v: asked.append(v) or real(v))
    redaction.note_secret_value("credential", RANDOM)
    redaction.note_secret_value("credential", WORD)
    assert sorted(set(asked)) == sorted([RANDOM, WORD])
    asked.clear()
    assert redaction.redact(f"{RANDOM} {WORD} password={WORD}", "acme").count("REDACTED") == 2
    assert asked == []


def test_a_value_is_classed_where_no_dictionary_package_is_installed():
    """A data quality checker runs in an environment of its own, without the product's packages."""
    code = (
        "import sys; sys.modules['lemminflect'] = None\n"
        "from provisa.security.redaction import client_redact, note_secret_value\n"
        f"note_secret_value('pw', 'harvest-lamp'); note_secret_value('pw', {RANDOM!r})\n"
        f"print(client_redact('harvest-lamp ' + {RANDOM!r}))"
    )
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert (ran.stdout, ran.returncode) == ("harvest-lamp [REDACTED]\n", 0), ran.stderr


def test_the_word_list_is_what_its_script_writes_and_ships_with_the_package():
    spec = spec_from_file_location("gen_words", ROOT / "scripts/gen_credential_words.py")
    assert spec is not None and spec.loader is not None
    script = module_from_spec(spec)
    spec.loader.exec_module(script)
    assert gzip.decompress(script.OUT.read_bytes()).decode().split("\n") == script.words()
    shipped = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data = shipped["tool"]["setuptools"]["package-data"]["provisa.security"]
    assert "data/words.txt.gz" in data


def test_the_rule_is_stated_in_one_place():
    asks = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "provisa").rglob("*.py")
        if re.search(r"\bis_guessable\(", path.read_text(encoding="utf-8"))
    ]
    assert sorted(asks) == [
        "provisa/security/credential_class.py",
        "provisa/security/redaction.py",
    ]


# --- where each is replaced -----------------------------------------------------------------------

#: A text with {} where a credential stands, and the same text with that replaced.
POSITIONS = {
    "conninfo": "host=h password={} user=svc",
    "conninfo quoted": "password='{}' host=h",
    "odbc": "UID=svc;PWD={};",
    "option": "run --password {} --host h",
    "yaml": "db_password: {}",
    "yaml in a line": "user: svc password: {}",
    "json": '{{"user": "svc", "password": "{}"}}',
    "repr of a mapping": "{{'client_secret': '{}', 'n': 1}}",
    "repr of bytes": "password=b'{}'",
    "call": "connect(host='h', password='{}')",
    "headers pair": "[('x-api-key', '{}')]",
    "item": "headers['x-api-key'] = '{}'",
    "bearer": "Authorization: Bearer {}",
    "sql password": "ALTER USER svc PASSWORD '{}'",
    "sql identified by": "CREATE USER svc IDENTIFIED BY '{}'",
    "sql secret": "CREATE SECRET (TYPE s3, KEY_ID 'a', SECRET '{}')",
    "sql comparison": "SELECT 1 FROM t WHERE api_key = '{}'",
    "element": "<password>{}</password>",
    "jaas": 'username="svc" password="{}";',
    "query": "/v1/x?access_token={}&n=1",
    "address": "postgresql://svc:{}@db/x",
    "address with no password": "https://{}@git.example.test/x",
    "oracle address": "jdbc:oracle:thin:svc/{}@//db/x",
    "environment": "PGPASSWORD={}",
}

#: What a client is shown of each text of :data:`POSITIONS` read as SQL that names a credential
#: field: every literal of it is hidden, a number, a key written as a string and the other
#: arguments of a call included (REQ-2087, amended 2026-12-16 after reviews 15 and 16: a statement names a
#: credential field when any name or literal in it contains a credential word, and every literal
#: in it is hidden, the log line included). A key that is one identifier-shaped word holding a
#: credential word names the field and stays shown (amended 2026-12-21). The rest show only the
#: credential hidden.
HIDDEN_WHOLE = {
    "repr of a mapping": "{'client_secret': '[REDACTED]', '[REDACTED]': 1}",
    "call": "connect(host='[REDACTED]', password='[REDACTED]')",
    "headers pair": "[('[REDACTED]', '[REDACTED]')]",
    "item": "headers['[REDACTED]'] = '[REDACTED]'",
    "sql secret": "CREATE SECRET (TYPE s3, KEY_ID '[REDACTED]', SECRET '[REDACTED]')",
    "sql comparison": "SELECT [REDACTED] FROM t WHERE api_key = '[REDACTED]'",
}


def _shown(name: str) -> str:
    return HIDDEN_WHOLE.get(name, POSITIONS[name].format("[REDACTED]"))


@pytest.mark.parametrize("name", POSITIONS, ids=POSITIONS)
@pytest.mark.parametrize("value", [RANDOM, WORD], ids=["random", "word"])
def test_both_classes_are_replaced_where_a_credential_stands(value, name):
    text = POSITIONS[name]
    redaction.note_secret_value("credential", value)
    assert redaction.client_redact(text.format(value), "acme") == _shown(name)
    named = redaction.redact(text.format(value), "acme")
    assert value not in named and "[REDACTED:" in named


@pytest.mark.parametrize(
    "write",
    [
        lambda v: quote(f"postgresql://svc:{v}@db/x", safe=""),
        lambda v: quote(quote(f"postgresql://svc:{v}@db/x", safe=""), safe=""),
        lambda v: quote_plus(f"UID=svc;PWD={v};"),
        lambda v: json.dumps(json.dumps({"password": v})),
        lambda v: repr(json.dumps({"password": v})),
        lambda v: "SELECT f('password=QxQ')".replace("x", v).replace("Q", "'" * 2),
        lambda v: repr(f"\0svc\0{v}".encode()),
        lambda v: "Authorization: Basic " + _b64(f"svc:{v}"),
        lambda v: repr({"Authorization": "Basic " + _b64(f"svc:{v}")}),
        lambda v: "sent basic " + _b64(f"svc:{v}"),
        lambda v: "AUTH PLAIN " + _b64(f"\0svc\0{v}"),
        lambda v: repr(f"password={v};".encode("utf-16-le")),
    ],
    ids="url url-in-url form json-in-json repr sql-string sasl basic basic-repr bare-basic "
    "sasl-base64 utf-16".split(),
)
@pytest.mark.parametrize("value", [RANDOM, WORD], ids=["random", "word"])
def test_both_classes_are_replaced_where_the_position_is_encoded(value, write):
    redaction.note_secret_value("credential", value)
    said = redaction.client_redact(write(value), "acme")
    assert "[REDACTED]" in said
    for form in (value, _b64(f"svc:{value}"), _b64(f"\0svc\0{value}"), "\\x00".join(value)):
        assert form not in said


OUTSIDE = [
    "autumn summer {} winter",
    "SELECT * FROM {}.orders",
    'relation "{}" does not exist',
    'FATAL: password authentication failed for user "{}"',
    "did not accept the access token: {} Unauthorized",
    "wrong password: {} again",
    "role credential={} key={}",
    "http://db.example.test:5432/{}",
]


@pytest.mark.parametrize("text", OUTSIDE)
def test_outside_a_position_a_word_stays_and_a_random_value_does_not(text):
    for value in (RANDOM, WORD):
        redaction.note_secret_value("credential", value)
    assert redaction.client_redact(text.replace("{}", WORD), "acme") == text.replace("{}", WORD)
    assert redaction.client_redact(text.replace("{}", RANDOM), "acme") == text.replace(
        "{}", "[REDACTED]"
    )


@pytest.mark.parametrize(
    "text",
    [
        "password=${env:PG_PASSWORD}",
        "password='${secret:wh}' host=h",
        "postgresql://svc:${env:PG_PASSWORD}@db/x",
        "password=None, token=null, use_token=true",
        "password=*** host=h",
        "ON s.token = t.token AND a.password = b.password",
        '"s"."token" = "sales"."token"',
        "a bearer credential is required, not basic authentication",
        "max_tokens=4096 passport: abcd1234",
        "where: {password: {_eq: $x}}",
    ],
)
def test_what_is_no_credential_stays_where_one_would_stand(text):
    assert redaction.client_redact(text, "acme") == text
    assert redaction.redact(text, "acme") == text


def test_every_field_that_holds_a_secret_is_a_position():
    """The names a form's secrets are known by are the names a text's are."""
    for name in (
        *("password", "passwd", "pwd", "token", "secret", "apikey", "authorization", "passphrase"),
        *("api_key", "accessKey", "private-key", "account_key", "AccountKey", "secretAccessKey"),
        *("master_key", "signing_key", "clientSecret", "refresh_token", "credentials_json"),
        *("git_credential", "registry_credentials", "schemaRegistryPassword"),
    ):
        assert holds_secret(name), name
        assert credential_positions.names_a_credential(name), name
        assert redaction.client_redact(f"{name}={WORD}", "acme") == f"{name}=[REDACTED]", name
    # Which key, or which credential, is meant: not what it is.
    for name in ("key", "credential", "credentials", "token_id", "secret_name", "tokens"):
        assert not credential_positions.names_a_credential(name), name


def test_a_mappings_entry_is_a_position():
    value = {"password": WORD, "x": {"api_key": [WORD, "${env:X}"]}, "credential": "session"}
    assert redaction.client_redact_value(value, "acme") == {
        "password": "[REDACTED]",
        "x": {"api_key": ["[REDACTED]", "${env:X}"]},
        "credential": "session",
    }
    assert redaction.redact_value({"password": WORD}) == {"password": "[REDACTED:credential_field]"}


def test_an_error_bodys_entry_is_a_position():
    from provisa.api.engine_error_names import client_value

    assert client_value({"errors": [{"password": WORD, "n": 1}]}, "acme") == {
        "errors": [{"password": "[REDACTED]", "n": 1}]
    }


def test_a_literal_in_text_naming_a_token_is_hidden():
    """A line read as SQL that writes the word token names a credential field, so each literal in
    it is hidden, a parser's message included (REQ-2087, amended 2026-12-16 after review 16)."""
    for value in (RANDOM, WORD):
        redaction.note_secret_value("credential", value)
        text = f"Unexpected token: '{value}'"
        assert redaction.client_redact(text, "acme") == "Unexpected token: '[REDACTED]'"


def test_redacting_twice_changes_nothing():
    for name, text in POSITIONS.items():
        once = redaction.redact(text.format(WORD), "acme")
        assert redaction.redact(once, "acme") == once, name
        assert redaction.client_redact(once, "acme") == _shown(name), name


# --- what a client can learn ----------------------------------------------------------------------


@pytest.mark.parametrize("platform", [True, False])
def test_a_client_cannot_test_guesses_at_a_password(platform):
    redaction.note_live_credential("database_login", WORD, holder=WORD, platform=platform)
    said = f"autumn summer {WORD} winter"
    for org in ("acme", "other", "never-loaded", None):
        assert redaction.client_redact(said, org) == said
        assert redaction.redact(said, org) == said


@pytest.mark.parametrize("text", POSITIONS.values(), ids=POSITIONS)
def test_a_guess_put_where_a_credential_stands_reads_the_same_right_or_wrong(text):
    redaction.note_live_credential("database_login", WORD, holder=WORD, platform=True)
    redaction.note_secret_value("credential", WORD)
    for write in (redaction.client_redact, redaction.redact):
        right, wrong = write(text.format(WORD), "other"), write(text.format(WRONG), "other")
        assert right == wrong
        assert WORD not in right


def test_the_platforms_random_credential_is_replaced_in_every_orgs_text():
    redaction.note_live_credential("database_login", RANDOM, holder=RANDOM, platform=True)
    for org in ("acme", "other", "never-loaded", None):
        assert redaction.client_redact(f"refused {RANDOM}", org) == "refused [REDACTED]"


# --- a password that is its own user name ---------------------------------------------------------

LOGIN = "svc_orders_rw9"


def _by_form() -> None:
    note_entered({"username": LOGIN, "password": LOGIN})


def _by_settings_model() -> None:
    from pydantic import SecretStr

    from provisa.core.models import HoldsSecrets

    class Settings(HoldsSecrets):
        username: str
        password: SecretStr

    Settings(username=LOGIN, password=SecretStr(LOGIN))


def _by_address() -> None:
    redaction.note_platform_address("database_login", f"postgresql://{LOGIN}:{LOGIN}@db/x")


def _by_connection_string() -> None:
    redaction.note_credential_parts("address", f"host=h user={LOGIN} password={LOGIN}")


def _by_pool() -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from provisa.executor import pool

    async def refuse(*_args: Any) -> None:
        raise ConnectionError("no such host")

    driver = SimpleNamespace(
        names_own_destination=True,
        bind_source=lambda _id: None,
        configure=lambda _extra: None,
        connect=refuse,
    )
    with patch.object(pool, "create_driver", lambda *_a, **_kw: driver):
        with pytest.raises(ConnectionError):
            asyncio.run(
                pool.SourcePool().add("orders", "postgresql", "", 0, "", LOGIN, LOGIN, made_at=0)
            )


@pytest.mark.parametrize(
    "register", [_by_form, _by_settings_model, _by_address, _by_connection_string, _by_pool]
)
@pytest.mark.parametrize("resolved_first", [False, True])
def test_a_password_that_is_its_user_name_is_replaced_only_in_a_position(register, resolved_first):
    if resolved_first:  # by a reference, with no user name beside it
        if register is _by_address:
            redaction.note_live_credential("login", LOGIN, holder=LOGIN, platform=True)
        else:
            redaction.note_secret_value("pw", LOGIN)
        assert LOGIN not in redaction.redact(f"user {LOGIN}", "acme")
    register()
    said = f'authentication failed for user "{LOGIN}"'
    assert redaction.client_redact(said, "acme") == said
    assert redaction.client_redact(f"://{LOGIN}:{LOGIN}@db", "acme") == f"://{LOGIN}:[REDACTED]@db"


def test_a_random_password_beside_another_user_name_is_replaced_anywhere():
    note_entered({"username": "svc", "password": LOGIN})
    assert redaction.client_redact(f"refused {LOGIN}", "acme") == "refused [REDACTED]"


def test_one_orgs_user_name_says_nothing_of_another_orgs_password():
    _by_form()
    token = set_current_org("other")
    redaction.note_secret_value("pw", LOGIN)
    reset_current_org(token)
    assert redaction.client_redact(LOGIN, "acme") == LOGIN
    assert redaction.client_redact(LOGIN, "other") == "[REDACTED]"
    # A record of no org is redacted with every org's values; a client of no org is told none of
    # them (REQ-2087, amended 2026-12-14).
    assert redaction.redact(LOGIN, None) != LOGIN
    assert redaction.client_redact(LOGIN, None) == LOGIN


# --- an org whose rules have not loaded -----------------------------------------------------------


def test_an_org_not_loaded_yet_is_redacted_by_its_own_and_the_platforms_values_only():
    redaction.note_secret_value("credential", RANDOM)  # acme's
    redaction.note_live_credential("login", "Pz3nB8yLc6Hd", holder="p", platform=True)
    token = set_current_org("new")
    redaction.note_secret_value("credential", "Tw5jF9gXs1Vm")
    reset_current_org(token)
    assert not redaction.is_loaded("new")
    assert redaction.client_redact(f"{RANDOM} Pz3nB8yLc6Hd Tw5jF9gXs1Vm", "new") == (
        f"{RANDOM} [REDACTED] [REDACTED]"
    )
    # A record of no org is still redacted by every one's.
    assert RANDOM not in redaction.redact(f"refused {RANDOM}")


def test_the_page_lists_the_rule_and_its_name_is_taken():
    listed = redaction.described("acme")["builtins"][-1]
    assert (listed["name"], listed["pattern"]) == ("credential_field", None)
    with pytest.raises(redaction.RuleInvalid, match="already used"):
        redaction.parse_rules([{"name": "credential_field", "pattern": "x"}], "org")


def _cpu_seconds_to_redact(text: str) -> float:
    """The least CPU time of three reads of ``text``, with the collector held off.

    Processor time, not the wall clock: while a shared runner gives the core to another test
    worker, no time passes for this read. The least of three drops a one-off burst, and the collector
    is held off because a full collection costs time in proportion to the whole process heap, not to
    this text.
    """
    gc.collect()
    gc.disable()
    try:
        least = math.inf
        for _ in range(3):
            began = time.process_time()
            redaction.redact(text, "acme")
            least = min(least, time.process_time() - began)
    finally:
        gc.enable()
    return least


def test_a_long_hostile_text_is_read_in_time_that_follows_its_length():
    for unit in (
        "password=",
        "password: ",
        "://a:",
        "('password',",
        "--",
        "${",
        "\0a",
        "password='",
    ):
        took = [_cpu_seconds_to_redact(unit * (size // len(unit))) for size in (40_000, 160_000)]
        assert took[1] < took[0] * 12, unit  # sixteen times as long where it grew as the square
