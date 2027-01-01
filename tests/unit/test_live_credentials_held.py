# Copyright (c) 2026 Kenneth Stott
# Canary: a73b0017-b2d7-444a-90e4-8f1e9dd01a7c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How long a credential stays matched by central redaction, who may add one, and the forms it is
matched in (REQ-2087). Every value here is made up."""

# Requirements: REQ-2087

from __future__ import annotations

import ast
import asyncio
import base64
import json
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, quote_plus

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.core.secrets import note_entered
from provisa.security import redaction

PW = "Kestrel7lamp"
#: One that every quoting changes.
ODD = "Kes/trel 7\"la\\mp'x"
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


def _matched(value: str, org: str = "acme") -> bool:
    return value not in redaction.redact(f"refused {value}", org)


# --- who adds one ---------------------------------------------------------------------------------


def _mutation(name: str, monkeypatch: pytest.MonkeyPatch, refused: bool) -> Any:
    """``name`` run as GraphQL runs it, by a caller the capability check refuses or admits; one
    admitted is stopped right after it, at the first thing the mutation reads."""
    import strawberry

    from provisa.api.admin import capabilities
    from provisa.api.admin.schema_mutation import Mutation

    def check(_info: Any, capability: str) -> None:
        if refused:
            raise PermissionError(capability)

    monkeypatch.setattr(capabilities, "require_capability", check)

    @strawberry.type
    class Query:
        x: int = 1

    schema = strawberry.Schema(query=Query, mutation=Mutation)
    return asyncio.run(
        schema.execute(
            f'mutation {{ {name}(input: {{id: "x", type: "no such type", password: "payroll-q7x", '
            'cdc: {bootstrapServers: "b:9092", topicPrefix: "t", '
            'schemaRegistryPassword: "harvest-q7x", schemaRegistryToken: "lantern-q7x"}'
            "}) { success } }"
        )
    )


@pytest.mark.parametrize("name", ["createSource", "updateSource"])
def test_a_refused_callers_form_leaves_the_audit_trail_as_it_was(name, monkeypatch):
    answered = _mutation(name, monkeypatch, refused=True)
    assert answered.errors and "source_registration" in str(answered.errors[0])
    said = "SELECT 'payroll-q7x', 'harvest-q7x', 'lantern-q7x'"
    assert redaction.redact(said, "acme") == said  # what audit.writer stores as query_text


@pytest.mark.parametrize("name", ["createSource", "updateSource"])
def test_an_admitted_callers_form_is_matched_before_anything_is_done_with_it(name, monkeypatch):
    _mutation(name, monkeypatch, refused=False)
    for typed in ("payroll-q7x", "harvest-q7x", "lantern-q7x"):
        assert _matched(typed)


def test_every_mutation_that_takes_a_source_form_registers_it_after_its_check():
    """The next statement after the capability check, in each."""
    found = []
    for path in sorted((ROOT / "provisa/api/admin").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AsyncFunctionDef) and any(
                ast.unparse(decorator) == "strawberry.mutation" for decorator in node.decorator_list
            ):
                takes = [
                    a.arg
                    for a in node.args.args
                    if a.annotation is not None and "SourceInput" in ast.unparse(a.annotation)
                ]
                if takes:
                    written = [ast.unparse(statement) for statement in node.body]
                    check = next(i for i, s in enumerate(written) if "require_capability(" in s)
                    assert written[check + 1] == f"{takes[0]}.note_secrets()", node.name
                    found.append(node.name)
    assert found == ["create_source", "update_source"]


def test_building_the_form_registers_nothing():
    from provisa.api.admin.types import SourceInput

    SourceInput(id="x", type="postgresql", password="payroll-q7x")
    assert not _matched("payroll-q7x")


def test_a_password_typed_to_preview_a_database_is_matched(monkeypatch):
    from provisa.api.admin import source_meta_router as router

    seen = []

    def check(_request: Any, _capability: str) -> None:
        seen.append(_matched(PW))

    monkeypatch.setattr(router, "require_capability_request", check)
    body = router.DbDescriptionRequest(type="sqlite", password=PW)
    asyncio.run(router.get_db_description(SimpleNamespace(), body))  # type: ignore[arg-type]
    assert seen == [False] and _matched(PW)


def test_a_password_typed_to_bind_an_environments_source_is_matched(monkeypatch):
    from provisa.api.admin import environment_data_router as router

    class Stop(Exception):
        pass

    async def passes(*_args: Any, **_kw: Any) -> Any:
        assert not _matched(PW)
        return {"parent": "prod"}

    def stop() -> Any:
        raise Stop

    for name in ("_confined", "_member", "_known"):
        monkeypatch.setattr(router, name, passes)
    monkeypatch.setattr(router, "_pool", stop)
    body = router.BindingBody(binding="own", host="db.example.test", password=PW)
    with pytest.raises(Stop):
        asyncio.run(
            router.set_source_binding(SimpleNamespace(), "acme", "dev", "orders", body)  # type: ignore[arg-type]
        )
    assert _matched(PW)


# --- how long one stays ---------------------------------------------------------------------------


def test_typed_values_do_not_push_out_one_that_resolved(monkeypatch):
    monkeypatch.setattr(redaction, "NOTED_LIMIT", 8)
    redaction.note_secret_value("credential", PW)
    for n in range(20):
        note_entered({"password": f"typed-value-{n}"})
    assert _matched(PW)
    assert [_matched(f"typed-value-{n}") for n in (11, 12)] == [False, True]


def test_sign_ins_do_not_push_out_the_platform_databases_password(monkeypatch):
    monkeypatch.setattr(redaction, "LIVE_LIMIT", 8)
    redaction.note_live_credential("database_login", PW, holder=PW, platform=True)
    redaction.note_live_credential("oauth_refresh_token", "stand-in-renewal-q7", holder="mail")
    for n in range(20):
        redaction.note_live_credential("sign_in", f"state-{n:02}", expires_in=600.0, one_time=True)
    assert _matched(PW) and _matched(PW, "other") and _matched("stand-in-renewal-q7")
    assert [_matched(f"state-{n:02}") for n in (11, 12)] == [False, True]


def test_the_sign_in_notes_its_state_as_made_for_one_exchange():
    """Each is one of a bounded number, so no number of sign-ins pushes a token out."""
    source = (ROOT / "provisa/core/source_sign_in.py").read_text(encoding="utf-8")
    notes = [
        ast.unparse(node)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "note_live_credential"
    ]
    assert len(notes) == 2 and all("one_time=True" in note for note in notes)


class _Driver:
    """A pool's driver that connects to nothing."""

    names_own_destination = True
    dialect = "postgres"
    fails = False

    def bind_source(self, _source_id: str) -> None: ...

    def configure(self, _extra: dict[str, str]) -> None: ...

    async def connect(self, *_args: Any) -> None:
        redaction.note_live_credential("cloud_token", "token-of-the-driver-q7", holder="ambient")
        if self.fails:
            raise ConnectionError("no such host")

    async def close(self) -> None: ...


def _crowd(monkeypatch: pytest.MonkeyPatch, count: int = 20) -> None:
    """More values of every kind than are held of one nothing uses."""
    monkeypatch.setattr(redaction, "NOTED_LIMIT", 8)
    for n in range(count):
        redaction.note_secret_value("credential", f"resolved-{n}")
        redaction.note_typed_value("credential", f"typed-value-{n}")
        redaction.note_live_credential("cloud_token", f"next-token-{n}", holder="ambient")


def _pool(monkeypatch: pytest.MonkeyPatch, driver: _Driver) -> Any:
    from provisa.executor import pool as module

    monkeypatch.setattr(module, "create_driver", lambda *_a, **_kw: driver)
    return module.SourcePool()


async def _add(pool: Any) -> None:
    await pool.add(
        "orders",
        "postgresql",
        "",
        0,
        "",
        "",
        PW,
        extra={"client_secret": "in-a-hint-q7"},
        made_at=0,
    )


@pytest.mark.parametrize("closing", ["remove", "close", "close_all"])
def test_what_a_pool_signed_in_with_is_matched_until_it_closes(closing, monkeypatch):
    pool = _pool(monkeypatch, _Driver())
    asyncio.run(_add(pool))
    _crowd(monkeypatch)
    for held in (PW, "in-a-hint-q7", "token-of-the-driver-q7"):
        assert _matched(held)
    closed = getattr(pool, closing)
    asyncio.run(closed() if closing == "close_all" else closed("orders"))
    for held in (PW, "in-a-hint-q7", "token-of-the-driver-q7"):
        assert not _matched(held)


def test_a_pool_that_did_not_open_leaves_its_password_to_be_redacted_from_the_error(monkeypatch):
    driver = _Driver()
    driver.fails = True
    with pytest.raises(ConnectionError):
        asyncio.run(_add(_pool(monkeypatch, driver)))
    assert _matched(PW) and _matched("token-of-the-driver-q7")
    _crowd(monkeypatch)
    assert not _matched(PW)  # nothing holds it: it leaves as any value nothing uses


def test_one_pools_closing_leaves_what_another_still_uses(monkeypatch):
    first = _pool(monkeypatch, _Driver())
    asyncio.run(_add(first))
    second = _pool(monkeypatch, _Driver())  # each pool its own driver, as create_driver makes one
    asyncio.run(_add(second))
    asyncio.run(first.close_all())
    _crowd(monkeypatch)
    assert _matched(PW)


def test_a_task_begun_while_something_opens_adds_nothing_to_it_later():
    async def opened() -> None:
        go = asyncio.Event()

        async def later() -> None:
            await go.wait()
            redaction.note_live_credential("token", "noted-long-after-q7", holder="renewer")

        with redaction.held_for("it"):
            task = asyncio.create_task(later())
        go.set()
        await task

    asyncio.run(opened())
    redaction.forget_live_credential("token", holder="renewer")
    assert not _matched("noted-long-after-q7")


def _engine(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A native engine whose runtime reads its login from the engine's address."""
    from provisa.federation import native_backend

    class Runtime:
        def __init__(self, url: str) -> None:
            self.url = url

        def close(self) -> None: ...

    class Backend(native_backend.NativeEngineBackend):
        def _new_runtime(self) -> Any:
            from provisa.federation.engine import configured_engine_url

            return Runtime(configured_engine_url() or "")

    monkeypatch.setattr(
        "provisa.federation.engine.active_org_engine_url",
        lambda: f"clickhouse://svc:{PW}@ch.example.test",
    )
    return Backend(SimpleNamespace(name="clickhouse"))


def test_an_engines_login_is_matched_until_it_closes(monkeypatch):
    backend = _engine(monkeypatch)
    backend._store_runtime()
    _crowd(monkeypatch)
    assert _matched(PW) and not _matched(PW, "other")
    backend.close(None)
    assert not _matched(PW)


def test_a_trino_catalogs_password_is_matched_until_the_catalog_is_dropped(monkeypatch):
    from contextlib import nullcontext

    from provisa.core import catalog
    from provisa.federation import backend as module

    trino = module.TrinoBackend(SimpleNamespace(name="trino"))  # type: ignore[arg-type]
    monkeypatch.setattr(trino, "_provisioning_conn", lambda _state: nullcontext(object()))
    monkeypatch.setattr(catalog, "create_catalog", lambda *_a, **_kw: None)
    monkeypatch.setattr(catalog, "drop_catalog", lambda *_a, **_kw: None)
    monkeypatch.setattr("provisa.core.operator_floor.floor_setting", lambda _source: None)
    monkeypatch.setattr("provisa.jdbc_source.attach.attach_type", lambda *_a: None)
    trino.register_source(
        None,
        SimpleNamespace(id="orders", type="postgresql", username="svc"),
        PW,
        "acme_orders",
        made_at=1,
    )
    _crowd(monkeypatch)
    assert _matched(PW)
    trino.drop_source(None, "orders", "acme_orders")
    assert not _matched(PW)


def test_three_runtimes_on_one_databricks_host_each_keep_their_token(monkeypatch):
    databricks = pytest.importorskip("databricks.sql")
    from provisa.federation.databricks_runtime import DatabricksFederationRuntime

    monkeypatch.setattr(databricks, "connect", lambda **_kw: SimpleNamespace(close=lambda: None))
    tokens = ["dapi-first-token", "dapi-second-token", "dapi-third-token"]
    for token in tokens:
        with redaction.held_for(token):
            DatabricksFederationRuntime(url=f"databricks://{token}@adb.example.test?http_path=/w")
    _crowd(monkeypatch)
    assert all(_matched(token) for token in tokens)
    redaction.release(tokens[0])
    assert [_matched(token) for token in tokens] == [False, True, True]


def test_a_token_whose_life_is_stated_as_null_is_one_of_no_stated_life():
    answer = {"access_token": PW, "expires_in": None}
    redaction.note_token_answer(answer, "mail t c")
    assert _matched(PW)
    assert redaction.stated_life(answer) is None
    assert redaction.stated_life({}) is None
    assert redaction.stated_life({"expires_in": "soon"}) is None
    assert redaction.stated_life({"expires_in": "3600"}) == 3600.0


def test_an_issuer_that_states_a_null_life_is_signed_in_to(monkeypatch):
    import httpx

    from provisa.core.auth_models import ApiAuthOAuth2RefreshToken
    from provisa.quickbooks.token import exchange

    answer = {"access_token": PW, "refresh_token": "stand-in-renewal-q7", "expires_in": None}
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda _self, request: httpx.Response(200, json=answer, request=request),
    )
    auth = ApiAuthOAuth2RefreshToken(
        token_url="https://issuer.example.test/token",
        client_id="client",
        client_secret="stand-in-client-secret-q7",
        refresh_token="stand-in-first-q7",
    )
    assert exchange(auth, "stand-in-first-q7").expires_in is None


# --- a change cut short, and one that waits -------------------------------------------------------


def test_a_rebuild_cut_short_leaves_no_value_unmatched(monkeypatch):
    real = redaction._rebuild

    def cut(*_args: Any) -> Any:
        raise TimeoutError("the request's deadline passed")

    monkeypatch.setattr(redaction, "_rebuild", cut)
    with pytest.raises(TimeoutError):
        redaction.note_secret_value("credential", PW)
    with pytest.raises(TimeoutError):
        redaction.note_live_credential("token", "stand-in-token-q7", holder="issuer")
    monkeypatch.setattr(redaction, "_rebuild", real)
    redaction.note_secret_value("credential", PW)  # the next use notes it again
    redaction.note_live_credential("token", "stand-in-token-q7", holder="issuer")
    assert _matched(PW) and _matched("stand-in-token-q7")


def test_a_slow_rule_reference_stalls_no_note_of_a_value():
    started, release = threading.Event(), threading.Event()

    def slow(_reference: str) -> str:
        started.set()
        release.wait(20)
        return "another-value-q7"

    rule = redaction.Rule("slow", reference="${secret:x}", source="org")
    loading = threading.Thread(target=lambda: redaction.set_org("other", [rule], {}, slow))
    loading.start()
    assert started.wait(5)
    noted = threading.Event()

    def note() -> None:
        redaction.note_secret_value("credential", PW)  # new: it takes the lock
        noted.set()

    threading.Thread(target=note).start()
    in_time = noted.wait(5)
    release.set()
    loading.join()
    assert in_time and _matched("another-value-q7", "other")


def test_a_load_that_began_first_does_not_replace_the_one_after_it():
    started, release = threading.Event(), threading.Event()

    def slow(_reference: str) -> str:
        started.set()
        release.wait(20)
        return "rotated-out-q7"

    rule = redaction.Rule("mine", reference="${secret:x}", source="org")
    first = threading.Thread(target=lambda: redaction.set_org("other", [rule], {}, slow))
    first.start()
    assert started.wait(5)
    redaction.set_org("other", [rule], {}, lambda _reference: "rotated-in-q7")
    release.set()
    first.join()
    assert _matched("rotated-in-q7", "other") and not _matched("rotated-out-q7", "other")


# --- the forms one is written in ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        quote(f"postgresql://svc:{PW}@db/x", safe=""),
        quote(quote(f"postgresql://svc:{PW}@db/x", safe=""), safe=""),
        quote_plus(f"UID=svc;PWD={PW};"),
        repr(f"\0svc\0{PW}".encode()),
        repr(PW.encode("utf-16-le")),
        repr(PW.encode("utf-16-be")),
        "Basic " + base64.b64encode(f"svc:{PW}".encode()).decode(),
        "AUTH PLAIN " + base64.b64encode(f"\0svc\0{PW}".encode()).decode(),
        "said " + base64.urlsafe_b64encode(PW.encode()).decode().rstrip("="),
        "said " + base64.b64encode(PW.encode("utf-16-le")).decode(),
        json.dumps({"dsn": f"x\n{PW}\t"}),
    ],
    ids=[
        "address in an address",
        "address in an address in an address",
        "odbc_connect",
        "sasl repr",
        "utf-16-le repr",
        "utf-16-be repr",
        "basic header",
        "sasl answer",
        "base64url",
        "base64 of utf-16",
        "json",
    ],
)
def test_a_value_is_matched_beside_an_escape_and_in_base64(text):
    redaction.note_secret_value("credential", PW)
    said = redaction.redact(f"refused: {text} .", "acme")
    assert "[REDACTED:auto:credential]" in said
    assert "Kestrel7" not in said and "K\\x00e" not in said
    assert said.startswith("refused: ") and said.endswith(" .")


def test_a_value_beside_an_escape_in_a_literal_naming_a_password_is_hidden_whole():
    """A literal that writes the word password names a credential field, so the literal is hidden
    whole, the held value inside it with it (REQ-2087, amended 2026-12-16 after review 16)."""
    redaction.note_secret_value("credential", PW)
    said = redaction.redact(f"refused: {repr(f'password:\n{PW}')} .", "acme")
    assert said == "refused: '[REDACTED:credential_field]' ."


@pytest.mark.parametrize(
    "write",
    [
        json.dumps,
        repr,
        lambda value: repr(value.encode()),
        lambda value: json.dumps(json.dumps(value)),
        lambda value: "'" + value.replace("'", "''") + "'",
        lambda value: '"' + value.replace('"', '""') + '"',
        quote_plus,
        quote,
        lambda value: quote(value, safe=""),
        lambda value: quote(value, safe="").lower().replace("kes", "Kes"),
    ],
    ids="json repr bytes json-in-json sql-string sql-name quote_plus quote quoted lower".split(),
)
def test_a_value_is_matched_as_each_quoting_writes_it(write):
    redaction.note_secret_value("credential", ODD)
    said = redaction.redact(f"refused: {write(ODD)} .", "acme")
    assert "[REDACTED:auto:credential]" in said and "trel" not in said
    assert said.startswith("refused: ") and said.endswith(" .")


def test_a_value_beyond_ascii_is_matched_as_each_writer_escapes_it():
    value = "pässwörd-\U0001f511-key"
    redaction.note_secret_value("credential", value)
    for written in (json.dumps(value), repr(value.encode()), quote(value), ascii(value), value):
        said = redaction.redact(f"refused: {written} .", "acme")
        assert "[REDACTED:auto:credential]" in said and "key" not in said, written


@pytest.mark.parametrize(
    "odd", ["\\\u00b2", "\\\u0669", "%zz%", "\\U99999999", "\\ud800", "\\", "\ud800"]
)
def test_what_looks_like_an_escape_and_is_none_stays_beside_a_value(odd):
    redaction.note_secret_value("credential", PW)
    assert redaction.client_redact(f"{odd} {PW}", "acme") == f"{odd} [REDACTED]"


def test_the_rest_of_an_encoded_text_stays_as_it_was_written():
    redaction.note_secret_value("credential", PW)
    text = f"dsn=postgresql%3A%2F%2Fsvc%3A{PW}%40db%2Fx said {'a%20b'}"
    assert (
        redaction.client_redact(text, "acme")
        == "dsn=postgresql%3A%2F%2Fsvc%3A[REDACTED]%40db%2Fx said a%20b"
    )


def test_a_value_of_punctuation_alone_is_matched():
    redaction.note_secret_value("credential", "!!##@@$$")
    assert redaction.client_redact("id=(!!##@@$$)", "acme") == "id=([REDACTED])"


def test_overlapping_values_are_both_covered():
    for value in ("amber-field7", "field7-stone"):
        redaction.note_secret_value("credential", value)
    assert redaction.client_redact("amber-field7-stone", "acme") == "[REDACTED]"


def test_the_time_to_redact_does_not_follow_how_many_values_are_held():
    text = "SELECT o.id, sum(o.total) FROM sales.orders o WHERE o.region = 'EU' GROUP BY 1 " * 20

    def fastest() -> float:
        took = []
        for _ in range(30):
            began = time.perf_counter()
            redaction.redact(text, "acme")
            took.append(time.perf_counter() - began)
        return min(took)

    redaction.note_secret_value("credential", PW)
    few = fastest()
    redaction._keep(
        "acme", [f"held-value-{n:05}" for n in range(4000)], "auto:many", redaction._RESOLVED
    )
    assert fastest() < few * 3  # it was two hundred times as long when each was tried in turn


# --- what registers one ---------------------------------------------------------------------------


@pytest.mark.parametrize("saved", [False, True], ids=["variable", "saved"])
def test_the_password_in_the_deployments_engine_address_is_matched(saved, monkeypatch):
    from provisa.federation import engine

    url = f"snowflake://svc:{PW}@account.example.test/db/public"
    monkeypatch.delenv("PROVISA_ENGINE_URL", raising=False)
    monkeypatch.setattr(engine, "active_org_engine_url", lambda: None)
    monkeypatch.setattr(engine, "_engine_config", lambda: {"federation_engine_url": url})
    if not saved:
        monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    assert engine.configured_engine_url() == url
    assert _matched(PW) and _matched(PW, "other")  # it is the server's own
    said = "cannot reach account.example.test as svc"
    assert redaction.redact(said, "acme") == said


_UNCAUGHT = """
import sys, threading
import provisa  # what puts the writers in place
from provisa.security.redaction import note_live_credential
note_live_credential("k", "{pw}", platform=True)
def work():
    raise RuntimeError("refused " + "{one}" + "{two}")
class Finalised:
    def __del__(self):
        work()
{how}
"""


@pytest.mark.parametrize(
    "how, heading",
    [
        (
            "t = threading.Thread(target=work, name='reader'); t.start(); t.join()",
            "in thread reader",
        ),
        ("work()", "Traceback (most recent call last)"),
        ("async def boot():\n    work()\nimport asyncio; asyncio.run(boot())", "Traceback"),
        ("Finalised()", "Exception ignored"),
    ],
    ids=["thread", "process", "asyncio.run", "finaliser"],
)
def test_an_error_nothing_catches_is_redacted(how, heading):
    code = textwrap.dedent(_UNCAUGHT).format(pw=PW, one=PW[:7], two=PW[7:], how=how)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=110)
    assert heading in done.stderr and "RuntimeError: refused [REDACTED:auto:k]" in done.stderr
    assert PW not in done.stderr


def test_an_uncaught_error_that_cannot_be_redacted_is_withheld(monkeypatch, capsys):
    from provisa.observability import uncaught_redaction

    def broken(*_args: Any) -> str:
        raise LookupError

    monkeypatch.setattr(redaction, "redact", broken)
    error = RuntimeError(f"refused {PW}")
    uncaught_redaction._uncaught(RuntimeError, error, None)
    written = capsys.readouterr().err
    assert "RuntimeError: its text is withheld" in written and PW not in written
