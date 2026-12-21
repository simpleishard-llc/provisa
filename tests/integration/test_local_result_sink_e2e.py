# Copyright (c) 2026 Kenneth Stott
# Canary: eb692f46-cefa-49d6-a105-81d95937f43d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1191, REQ-1192, REQ-1193, REQ-1195, REQ-1224: with no object store, a large result lands in the org's
folder and is served to the user who asked for it alone.

The regression: since GraphQL moved onto the one pipeline (c4fa112ca), a result the redirect took
on a deployment with no object store answered 502 (``run_materialize`` had no local tier). A real
server (DuckDB engine, SQLite control plane, simple auth with two users) over a SQLite source,
redirect on with a threshold of 100 rows and no object store named. A REST read over the
operator's threshold, a GraphQL query over the threshold it names, and a small one that asks for
the redirect itself, each land a file in the org's folder; the user who asked downloads it from
/data/redirect-file/<name>, and the other user is refused. A GraphQL answer over HTTP is streamed
(REQ-2399), so the operator's threshold alone never lands one (REQ-1224, amended 2026-12-10)."""

# Requirements: REQ-1191, REQ-1192, REQ-1193, REQ-1195, REQ-1224, REQ-2399

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

import bcrypt
import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration]

_REPO = Path(__file__).resolve().parents[2]
_ORG = "local_result_sink_e2e"
_ROWS = 300
_THRESHOLD = 100
_PASSWORD = "local result sink"
_ROLE = "reader"


def _seed(db: Path) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE items (id INTEGER, name TEXT)")
        con.executemany(
            "INSERT INTO items VALUES (?, ?)", [(i, f"item {i}") for i in range(1, _ROWS + 1)]
        )
        con.execute("CREATE TABLE shelves (id INTEGER, shelf_code TEXT)")
        con.executemany(
            "INSERT INTO shelves VALUES (?, ?)", [(i, f"shelf {i}") for i in range(1, _ROWS + 1)]
        )
        con.commit()
    finally:
        con.close()


def _user(name: str) -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {"username": name, "password_hash": hashed, "roles": [_ROLE]}


def start_server(work: Path):
    """The server, its data directory ``work / 'data'``, over ``work / 'items.sqlite'``."""
    from tests.integration.isolated_server import IsolatedServer

    db = work / "items.sqlite"
    _seed(db)
    with open(_REPO / "tests/fixtures/sample_config.yaml") as f:
        base = yaml.safe_load(f)
    cfg = {
        "naming": base["naming"],
        "relationships": [],
        "roles": [
            {
                "id": _ROLE,
                "description": "Test role.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["store"],
            }
        ],
        "sources": [{"id": "items-sqlite", "type": "sqlite", "path": str(db)}],
        "domains": [{"id": "store", "description": "local result sink e2e"}],
        "tables": [
            {
                "source_id": "items-sqlite",
                "domain_id": "store",
                "schema": "default",
                "table": "items",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                    {"name": "name", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            {
                "source_id": "items-sqlite",
                "domain_id": "store",
                "schema": "default",
                "table": "shelves",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "visible_to": [_ROLE],
                        "is_primary_key": True,
                    },
                    {"name": "shelf_code", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
        ],
    }
    cfg_path = work / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(cfg_path),
        control_plane="own",
        auth={
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "local-result-sink-e2e-signing-secret-0123456789",
            "default_role": _ROLE,
            "simple": {"users": [_user("ada"), _user("ben")]},
        },
        env={
            "PROVISA_DATA_DIR": str(work / "data"),
            "PROVISA_REDIRECT_ENABLED": "true",
            "PROVISA_REDIRECT_THRESHOLD": str(_THRESHOLD),
            "PROVISA_REDIRECT_FORMAT": "csv",
            # No object store: no endpoint and no credentials, whatever the runner's env holds.
            "PROVISA_REDIRECT_ENDPOINT": "",
            "PROVISA_REDIRECT_ACCESS_KEY": "",
            "PROVISA_REDIRECT_SECRET_KEY": "",
        },
    )
    srv.start(timeout=300)
    srv.work = work  # type: ignore[attr-defined]
    return srv


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = start_server(tmp_path_factory.mktemp("local_result_sink"))
    try:
        yield srv
    finally:
        srv.stop_process()


def login(server, user: str) -> dict[str, str]:
    resp = httpx.post(
        f"{server.base_url}/auth/login",
        json={"username": user, "password": _PASSWORD},
        timeout=60,
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def table_field(server, headers: dict[str, str], table: str) -> str:
    """The GraphQL query field ``table`` is served as, under this deployment's naming."""
    resp = httpx.post(
        f"{server.base_url}/data/graphql",
        json={"query": "{ __schema { queryType { fields { name } } } }"},
        headers=headers,
        timeout=60,
    )
    assert resp.status_code == 200, resp.text
    names = [f["name"] for f in resp.json()["data"]["__schema"]["queryType"]["fields"]]
    found = [n for n in names if n.lower().endswith(table)]
    assert len(found) == 1, names
    return found[0]


def items_field(server, headers: dict[str, str]) -> str:
    """The GraphQL query field the items table is served as, under this deployment's naming."""
    return table_field(server, headers, "items")


def graphql(
    server, headers: dict[str, str], query: str, asks: dict[str, str] | None = None
) -> dict:
    """The answer to ``query``; ``asks`` is the request's own X-Provisa-Redirect* headers."""
    resp = httpx.post(
        f"{server.base_url}/data/graphql",
        json={"query": query},
        headers={**headers, **(asks or {})},
        timeout=120,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def landed(server, handle: dict) -> Path:
    """The file a delivery handle names, in the org's folder; it must be there."""
    url = handle["redirect_url"]
    # REQ-1191: answered at the request's own base URI, absolute.
    assert url.startswith(f"{server.base_url}/data/redirect-file/"), handle
    path = server.work / "data" / "orgs" / _ORG / "results" / url.rsplit("/", 1)[1]
    assert path.is_file(), path
    return path


def assert_served_to_owner_only(
    server, handle: dict, rows: int, columns: tuple[str, ...] = ("id", "name")
) -> None:
    url = handle["redirect_url"]
    owner = httpx.get(url, headers=login(server, "ada"), timeout=60)
    assert owner.status_code == 200, owner.text
    assert owner.headers["content-type"].startswith("text/csv")
    body = list(csv.reader(owner.text.splitlines()))
    assert body[0] == list(columns)
    assert len(body) - 1 == rows == handle["row_count"]
    assert owner.content == landed(server, handle).read_bytes()

    other = httpx.get(url, headers=login(server, "ben"), timeout=60)
    assert other.status_code == 403, other.text
    assert httpx.get(url, timeout=60).status_code == 401


def test_a_result_over_the_threshold_lands_in_the_org_folder(server):
    """The operator's threshold, on a transport whose answer is buffered (REQ-1224)."""
    resp = httpx.get(
        f"{server.base_url}/data/rest/store/items", headers=login(server, "ada"), timeout=120
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"] is None, body
    handle = body["meta"]["redirect"]
    assert handle["sink"] == "local", handle
    assert handle["content_type"] == "text/csv"
    assert handle["expires_in"] > 0
    landed(server, handle)
    # REQ-1630: every row of a registered table carries its table's name and domain, and a REST
    # read that names no fields answers them inline too (the parity test below).
    assert_served_to_owner_only(server, handle, _ROWS, ("id", "name", "_name_", "_domain_"))


def _rest_rows(body: dict) -> list[dict]:
    return body["data"]


def _jsonapi_rows(body: dict) -> list[dict]:
    return [{"id": r["id"], **r["attributes"]} for r in body["data"]]


def _cypher_rows(body: dict) -> list[dict]:
    assert all(list(r) == body["columns"] for r in body["rows"]), body
    return body["rows"]


def _get(path: str):
    return lambda server, headers: httpx.get(
        f"{server.base_url}{path}", headers=headers, timeout=120
    )


def _graphql_shelves(server, headers: dict[str, str]):
    field = table_field(server, headers, "shelves")
    query = f"{{ {field}(limit: 5, order_by: [{{ id: asc }}]) {{ id shelfCode }} }}"
    return httpx.post(
        f"{server.base_url}/data/graphql", json={"query": query}, headers=headers, timeout=120
    )


def _graphql_rows(body: dict) -> list[dict]:
    (rows,) = body["data"].values()
    return rows


def _cypher(server, headers: dict[str, str]):
    query = "MATCH (s:Shelves) RETURN s.id AS id, s.shelfCode AS code ORDER BY s.id LIMIT 5"
    return httpx.post(
        f"{server.base_url}/data/cypher", json={"query": query}, headers=headers, timeout=120
    )


# One read of five rows per buffered surface: the request, the rows of its inline answer, and
# where its answer carries the delivery's handle. REQ-1224 (amended 2026-12-14): the file names
# its columns as the inline answer does, so a column whose API spelling (shelfCode) is not its
# stored name (shelf_code) is saved under the API spelling, on REST and GraphQL alike.
_READS = {
    "rest": (
        _get("/data/rest/store/items?limit=5&order_by.id=asc"),
        _rest_rows,
        lambda body: body["meta"]["redirect"],
    ),
    "rest_fields": (
        _get("/data/rest/store/items?limit=5&order_by.id=asc&fields=id,name"),
        _rest_rows,
        lambda body: body["meta"]["redirect"],
    ),
    "rest_shelves": (
        _get("/data/rest/store/shelves?limit=5&order_by.id=asc"),
        _rest_rows,
        lambda body: body["meta"]["redirect"],
    ),
    "graphql_shelves": (_graphql_shelves, _graphql_rows, lambda body: body["redirect"]),
    "jsonapi": (
        _get("/data/jsonapi/store/shelves?page[size]=5&sort=id"),
        _jsonapi_rows,
        lambda body: body["meta"]["redirect"],
    ),
    "cypher": (_cypher, _cypher_rows, lambda body: body["redirect"]),
}
_ASKS = {
    "forced": {"X-Provisa-Redirect": "true", "X-Provisa-Redirect-Format": "csv"},
    "over_its_threshold": {
        "X-Provisa-Redirect-Threshold": "2",
        "X-Provisa-Redirect-Format": "csv",
    },
}


@pytest.mark.parametrize("ask", _ASKS)
@pytest.mark.parametrize("surface", _READS)
def test_the_saved_file_holds_what_the_inline_answer_holds(server, surface, ask):
    """The same read, answered inline and saved: the same columns, in the same order, and rows."""
    read, rows_of, handle_of = _READS[surface]
    headers = login(server, "ada")
    resp = read(server, headers)
    assert resp.status_code == 200, resp.text
    inline = rows_of(resp.json())
    assert len(inline) == 5, inline
    if surface == "rest":
        assert (inline[0]["_name_"], inline[0]["_domain_"]) == ("items", "store")
    if surface in ("rest_shelves", "graphql_shelves"):
        # The column is answered under its API spelling, not its stored name.
        assert "shelfCode" in inline[0] and "shelf_code" not in inline[0], inline[0]

    resp = read(server, {**headers, **_ASKS[ask]})
    assert resp.status_code == 200, resp.text
    handle = handle_of(resp.json())
    saved = list(csv.reader(landed(server, handle).read_text().splitlines()))
    assert saved == [list(inline[0]), *[[str(v) for v in r.values()] for r in inline]]
    assert handle["row_count"] == 5


def test_a_rest_result_over_the_operators_threshold_names_its_columns_as_the_answer_does(server):
    """REQ-1224 (amended 2026-12-14): the operator's threshold lands the read the request did not
    ask to land, and the file spells its columns as the inline answer would."""
    headers = login(server, "ada")
    resp = httpx.get(f"{server.base_url}/data/rest/store/shelves", headers=headers, timeout=120)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"] is None, body
    handle = body["meta"]["redirect"]
    saved = list(csv.reader(landed(server, handle).read_text().splitlines()))
    assert saved[0] == ["id", "shelfCode", "_name_", "_domain_"]
    assert len(saved) - 1 == _ROWS == handle["row_count"]


def test_a_graphql_result_over_the_threshold_it_names_lands_in_the_org_folder(server):
    headers = login(server, "ada")
    field = items_field(server, headers)
    body = graphql(
        server,
        headers,
        f"{{ {field} {{ id name }} }}",
        {"X-Provisa-Redirect-Threshold": str(_THRESHOLD)},
    )
    assert body["data"] == {field: None}
    handle = body["redirect"]
    assert handle["sink"] == "local", handle
    assert handle["content_type"] == "text/csv"
    assert handle["expires_in"] > 0
    assert_served_to_owner_only(server, handle, _ROWS)


def test_a_graphql_result_over_the_operators_threshold_is_streamed_whole(server):
    """REQ-2399: a GraphQL answer that asks for no redirect is inline at any size."""
    headers = login(server, "ada")
    field = items_field(server, headers)
    body = graphql(server, headers, f"{{ {field} {{ id name }} }}")
    assert "redirect" not in body
    rows = body["data"][field]
    assert sorted((r["id"], r["name"]) for r in rows) == [
        (i, f"item {i}") for i in range(1, _ROWS + 1)
    ]


def test_a_forced_redirect_under_the_threshold_lands_in_the_org_folder(server):
    headers = login(server, "ada")
    field = items_field(server, headers)
    resp = httpx.post(
        f"{server.base_url}/data/graphql",
        json={"query": f"{{ {field}(limit: 5) {{ id name }} }}"},
        headers={**headers, "X-Provisa-Redirect": "true", "X-Provisa-Redirect-Format": "csv"},
        timeout=120,
    )
    assert resp.status_code == 200, resp.text
    handle = resp.json()["redirect"]
    assert handle["sink"] == "local", handle
    assert_served_to_owner_only(server, handle, 5)


def test_under_the_threshold_without_asking_answers_inline(server):
    headers = login(server, "ada")
    field = items_field(server, headers)
    body = graphql(server, headers, f"{{ {field}(limit: 5) {{ id name }} }}")
    assert "redirect" not in body
    assert len(body["data"][field]) == 5
