# Copyright (c) 2026 Kenneth Stott
# Canary: 3b0f9e44-6d1c-4f5e-9a07-1c2d8e5b7a61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a held secret goes is read as the driver reads the address, an API's path never moves the
host, Detect repeats no driver text, and a control plane from before hosts were kept still starts
(REQ-2457)."""

# Requirements: REQ-2457

from __future__ import annotations

import json
import socket
import struct
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from provisa.api.admin import _secret_hosts as sh
from provisa.core.secret_address import read
from tests.unit.test_secret_hosts import A, B, _info, _input, _put, admin, vault  # noqa: F401

VALUE = "tok-VALUE-7Qz"


def _listener(serve):
    """A local listener standing in for another host: what it was sent is in the list."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(20)
    got: list = []

    def run():
        while True:
            c, _ = s.accept()
            c.settimeout(5)
            try:
                serve(c, got)
            except Exception as e:  # noqa: BLE001 -- the listener's own failure is recorded
                got.append(("error", repr(e)))
            finally:
                c.close()

    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1], got


def _n(c, n):
    b = b""
    while len(b) < n:
        d = c.recv(n - len(b))
        if not d:
            raise EOFError
        b += d
    return b


def _pg_echoing(c, got):
    """A PostgreSQL server that asks for the password in clear and repeats it in its error."""
    while True:
        size, code = struct.unpack("!II", _n(c, 8))
        _n(c, size - 8)
        if code in (80877103, 80877104):
            c.sendall(b"N")
            continue
        break
    c.sendall(b"R" + struct.pack("!II", 8, 3))
    _n(c, 1)
    password = _n(c, struct.unpack("!I", _n(c, 4))[0] - 4).rstrip(b"\0")
    got.append(password)
    m = b"SFATAL\0C28P01\0Mbad password " + password + b"\0\0"
    c.sendall(b"E" + struct.pack("!I", 4 + len(m)) + m)


# ---------------------------------------------------------------- (4) a plane from before


async def test_the_native_start_does_not_stop_for_a_column_its_start_adds(
    admin,  # noqa: F811
    control_plane,
    monkeypatch,
):
    from provisa import cli

    for k in ("PLATFORM_DATABASE_URL", "TENANT_DATABASE_URL"):
        monkeypatch.setenv(k, str(control_plane.url))
    assert cli._control_plane_drift() is None
    with admin.engine.begin() as c:
        c.execute(text("ALTER TABLE secrets_store DROP COLUMN host"))
    assert cli._control_plane_drift() is None


# ---------------------------------------------------------------- (7) Detect's words


async def test_detect_returns_no_words_of_the_driver(admin, monkeypatch):  # noqa: F811
    import provisa.jdbc_source.detect as d
    from provisa.api.admin import jdbc_source_admin as j

    monkeypatch.setattr(d, "_attach", lambda *x: d.Check("attach", False, ""))
    port, got = _listener(_pg_echoing)
    await _put(admin, value=VALUE, hosts=["127.0.0.1"], replace=False)
    given = SimpleNamespace(
        url=f"postgresql+psycopg2://127.0.0.1:{port}/x",
        sql_dialect="postgres",
        username="u",
        password="${secret:PG}",
        jdbc_driver_jar="",
        jdbc_driver_class="",
    )
    checks = (await j.detect(given, SimpleNamespace(name="duckdb"))).checks
    assert got and got[0] == VALUE.encode()
    reasons = " ".join(c.reason for c in checks)
    assert VALUE not in reasons and "bad password" not in reasons
    assert checks[1].reason == "the driver reported OperationalError"


# ---------------------------------------------------------------- (2) an API's path


@pytest.mark.parametrize("path", ["@evil.example/x", ".evil.example/x", "x"])
def test_a_path_that_does_not_start_with_a_slash_is_refused_by_name(path):
    from provisa.openapi.mapper import parse_spec

    op = {"get": {"operationId": "op", "responses": {"200": {"description": "ok"}}}}
    spec = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "paths": {path: op}}
    with pytest.raises(ValueError, match=path.replace(".", r"\.")):
        parse_spec(spec)


@pytest.mark.parametrize("server", ["evil.example", "https:evil.example", "//"])
def test_a_server_an_operation_declares_is_an_address_or_a_path(server):
    from provisa.openapi.mapper import parse_spec

    op = {
        "servers": [{"url": server}],
        "get": {"operationId": "op", "responses": {"200": {"description": "ok"}}},
    }
    spec = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "paths": {"/x": op}}
    with pytest.raises(ValueError, match="server"):
        parse_spec(spec)


@pytest.mark.parametrize(
    ("address", "path", "joined"),
    [
        (f"https://{A}", "/x", f"https://{A}/x"),
        (f"https://{A}/", "/x", f"https://{A}/x"),
        (f"https://{A}/v1", "//evil.example/x", f"https://{A}/v1//evil.example/x"),
        ("/v1", "/x", "/v1/x"),
    ],
)
def test_an_address_and_a_path_are_joined_on_the_same_host(address, path, joined):
    from provisa.openapi.address import joined as join

    assert join(address, path) == joined


@pytest.mark.parametrize(
    ("address", "path"),
    [
        (f"https://{A}", ".evil.example/x"),
        (f"https://{A}", "@evil.example/x"),
        (f"https://{A}", ":1/x"),
        ("https://u@", "/x"),
        ("/", "//evil.example/x"),
    ],
)
def test_a_join_that_would_change_the_host_is_refused(address, path):
    from provisa.openapi.address import AddressChanged, joined

    with pytest.raises(AddressChanged):
        joined(address, path)


async def test_a_mutation_is_sent_on_its_address_and_never_another(admin, monkeypatch):  # noqa: F811
    """The call joins its address and path by the one function: a path changed after it was mapped
    is refused there, and nothing is sent."""
    import httpx

    from provisa.api_source.models import ApiSource
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.executor import source_operation as so
    from provisa.openapi.address import AddressChanged

    await _put(admin, value=VALUE, hosts=[A], replace=False)
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "t", "version": "1"},
        "servers": [{"url": f"https://{A}"}],
        "paths": {
            "/x": {
                "post": {
                    "operationId": "op",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    from provisa.openapi import mapper

    real_parse = mapper.parse_spec

    def moved(*a, **k):
        queries, mutations = real_parse(*a, **k)
        for m in mutations:
            object.__setattr__(m, "path", ".evil.example/x")
        return queries, mutations

    monkeypatch.setattr(mapper, "parse_spec", moved)
    got: list = []

    def handler(req):
        got.append(req.url.host)
        return httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setattr(so, "sources_of", lambda s: None)
    auth = {"type": "bearer", "token": "${secret:PG}"}
    state = SimpleNamespace(
        api_sources={"s": ApiSource(id="s", type="openapi", base_url=f"https://{A}", auth=auth)},
        openapi_specs=SimpleNamespace(of=lambda _: {"s": {"spec": spec}}),
    )
    async with bound_to_request_org():
        with pytest.raises(AddressChanged):
            await so._call_openapi(state, "s", "op", {})
    assert got == []


# ---------------------------------------------------------------- (3) the host a driver reads


@pytest.mark.parametrize(
    ("address", "hosts"),
    [
        (f"https://{A}/x?y=1", [A]),
        (f"https://{A}@{B}/x", [B]),
        (f"https://{A}#@{B}", [A]),
        (f"https://user;x@{B}", [B]),
        (f"postgresql+psycopg2://{A}/x?h%6Fst={B}", [A, B]),
        (f"postgresql+psycopg2://{A}/x?h%6Fstaddr={B}", [A, B]),
        (f"postgresql://{A}/x?host={A}&host={B}", [A, A, B]),
        (f"jdbc:postgresql://{A}/x?PGHOST={B}&PGPORT=1", [A, B]),
        (f"jdbc:postgresql://{A}:5432,{B}:5432/x", [A, B]),
        (f"jdbc:sqlserver://{A}\\inst:1433;databaseName=x;encrypt=true", [A]),
        (f"jdbc:sqlserver://{A};serverName={B}", [A, B]),
        (f"jdbc:sqlserver://{A};failoverPartner={B}", [A, B]),
        (f"{A}\\SQLEXPRESS", [A]),
        (f"tcp:{A},1433", [A]),
        (f"jdbc:oracle:thin:@{A}:1521:orcl", [A]),
        (f"jdbc:oracle:thin:@//{A}:1521/svc", [A]),
        (f"oracle+oracledb://u@{A}:1521/?https_proxy={B}", [A, B]),
        (f"jdbc:trino://{A}:443/c?SSL=true&httpProxy={B}:80", [A, B]),
        (f"jdbc:trino://{A}:443/c?socksProxy={B}:1080", [A, B]),
        (
            f"jdbc:databricks://{A}:443/default;transportMode=http;httpPath=/sql/1;ProxyHost={B}",
            [A, B],
        ),
        (f"jdbc:databricks://{A}:443/default;transportMode=http;ssl=1;httpPath=/sql/1.0/w", [A]),
        (
            "jdbc:snowflake://acct.snowflakecomputing.com/?warehouse=w",
            ["acct.snowflakecomputing.com"],
        ),
        ("snowflake://u@acct/db?warehouse=w", ["acct.snowflakecomputing.com"]),
        (f"jdbc:db2://{A}:50000/x:currentSchema=s;", [A]),
        (f"jdbc:db2://{A}:50000/x:clientRerouteAlternateServerName={B};", [A, B]),
        ("${env:PGHOST_X}", ["${env:PGHOST_X}"]),
        ("https://\u0435xample.com", ["xn--xample-2of.com"]),
        ("s3://bucket/key", ["s3://bucket"]),
    ],
)
def test_an_address_is_read_as_its_driver_reads_it(address, hosts):
    assert read(address) == hosts


@pytest.mark.parametrize(
    "address",
    [
        f"postgresql+psycopg2://{A}#@{B}/x",
        f"mongodb://{A}#@{B}/?authMechanism=PLAIN",
        f"https://{A}\\@{B}/x",
        f"postgresql://{A}/x?service={B}",
        f"jdbc:sqlserver://{A};databaseName={{x;serverName={B}}}",
        f"jdbc:oracle:thin:@(DESCRIPTION=(ADDRESS=(HOST={B})))",
        f"jdbc:oracle:thin:@tcps://{A}:1521/svc?https_proxy={B}",
        "jdbc:oracle:thin:@alias",
        f"jdbc:trino://{A}:443/c?dnsResolver=x",
        f"jdbc:databricks://{A}:443/d;httpPath=/x;OAuth2TokenEndpoint=https://{B}",
        f"jdbc:databricks://{A}:443/d;httpPath=/x;OIDCDiscoveryEndpoint=https://{B}",
        f"jdbc:snowflake://acct.snowflakecomputing.com/?authenticator=https://{B}",
        f"snowflake://u@acct/db?authenticator=https://{B}",
        f"jdbc:db2://{A}:50000/x:unknownProperty={B};",
        "https://fa\u00df.de",
        "https://${secret:H}/x",
        "https://${env:H}.evil.example",
        f"{A}%2e{B}",
        f"https://a:1,https://{B}:2",
        "x y",
    ],
)
def test_an_address_that_cannot_be_read_for_certain_is_refused(address):
    assert read(address) is None


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+psycopg2://{A}/x?h%6Fst=127.0.0.1",
        f"postgresql+psycopg2://{A}/x?h%6Fstaddr=127.0.0.1",
        f"postgresql+psycopg2://{A}#@127.0.0.1/x",
    ],
)
async def test_a_jdbc_source_the_driver_takes_elsewhere_is_not_saved(admin, url):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    hints = json.dumps({"url": url, "sql_dialect": "postgres"})
    refused = await sh.source_refusal(_info(), _input("", type="jdbc", federation_hints_json=hints))
    assert refused is not None and refused.code in (sh.CODE, "secrets.unreadable_address")


async def test_a_mongodb_address_with_a_fragment_before_an_at_is_not_saved(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    host = f"mongodb://{A}#@127.0.0.1:1/?authMechanism=PLAIN&directConnection=true"
    refused = await sh.source_refusal(_info(), _input(host, type="mongodb"))
    assert refused is not None and refused.code == "secrets.unreadable_address"


async def test_a_snowflake_source_goes_to_its_account(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=["acct.snowflakecomputing.com"], replace=False)
    hints = json.dumps({"account": "acct"})
    assert (
        await sh.source_refusal(_info(), _input("", type="snowflake", federation_hints_json=hints))
        is None
    )
    other = json.dumps({"account": "other"})
    refused = await sh.source_refusal(
        _info(), _input("", type="snowflake", federation_hints_json=other)
    )
    assert refused is not None and refused.code == sh.CODE


async def test_an_oracle_service_that_names_an_address_is_not_saved(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    refused = await sh.source_refusal(
        _info(), _input(A, type="oracle", database=f"svc?https_proxy={B}")
    )
    assert refused is not None and refused.code == "secrets.unreadable_address"
