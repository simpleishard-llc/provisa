# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8a1c37-2d9f-4b60-8c15-7a3e9f0b2d64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2282): a booted server serves a library document's sections as tables of each domain
the document relates to.

A document with two sections is added related to la; relating it to lb as well creates la's and
lb's documents and sections tables, and each gets its one full build with no build asked for. Its
sections are read over SQL and GraphQL in each; a reader of la alone reads them only through la's
tables; a row rule on la's sections table narrows what that reader reads there; and taking lb out
of the document's domains takes the document out of lb's tables, which stay, empty.
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio

import httpx
import pytest
import pytest_asyncio

from provisa.reference_library import domain_tables as dt

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

pytest.importorskip("duckdb")

_CONFIG = "tests/fixtures/library_domain_tables_config.yaml"
_ORG = "library_domain_tables_e2e"
_ADMIN = "org_admin"
_SECTIONS = (("Who is a Client", "A Client holds an account."), ("Payments", "A payment settles."))


async def _add_document(srv, env: str | None = None) -> int:
    from provisa.core.environments import org_schema
    from provisa.reference_library import store

    # The plane names an org's schema from its id; an environment's is the org's, suffixed.
    db = srv.plane.org(org_schema(_ORG, env).removeprefix("org_"))
    try:
        async with db.acquire() as conn:
            return await store.insert_document(
                conn,
                title="client policy",
                source="https://example.com/client",
                source_kind=store.URL,
                media_type="text/markdown",
                content_sha256="b" * 64,
                status=store.KEPT,
                added_by=_ADMIN,
                domains=["la"],
                passages=[
                    store.StoredPassage(ordinal=i, section=heading, page=None, text=text)
                    for i, (heading, text) in enumerate(_SECTIONS)
                ],
            )
    finally:
        await db.close()


async def _send(srv, method: str, path: str, body: dict, role: str = _ADMIN) -> dict:
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=srv.request_timeout + 600) as c:
        resp = await c.request(method, path, json=body, headers={"X-Provisa-Role": role})
    assert resp.status_code == 200, f"{resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
    return resp.json()


async def _admin(srv, mutation: str) -> None:
    body = await _send(
        srv,
        "POST",
        "/admin/graphql",
        {"query": "mutation { " + mutation + " { success message } }"},
    )
    assert "errors" not in body, body
    (result,) = body["data"].values()
    assert result["success"], result["message"]


#: How long a created table's first build may take to publish (it runs on the build's pass).
_FIRST_BUILD_SECONDS = 180


async def _first_built(
    srv, domains: tuple[str, ...], document: int, env: str | None = None
) -> None:
    """Wait until each of ``domains``' documents and sections tables answers with ``document``:
    their first build runs by itself when they are created (``domain_tables.first_builds``)."""
    deadline = asyncio.get_running_loop().time() + _FIRST_BUILD_SECONDS
    headers = {"X-Provisa-Role": _ADMIN, **({"X-Provisa-Env": env} if env else {})}
    for domain in domains:
        for sql, key in (
            (f"SELECT id FROM {_sql_name(dt.DOCUMENTS, domain)}", "id"),
            (f"SELECT document_id FROM {_sql_name(dt.SECTIONS, domain)}", "document_id"),
        ):
            last = ""
            while True:
                async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
                    resp = await c.post("/data/sql", json={"sql": sql}, headers=headers)
                last = resp.text
                if resp.status_code == 200 and document in {r[key] for r in _rows(resp.json())}:
                    break
                assert asyncio.get_running_loop().time() < deadline, (
                    f"{domain}: {sql} never answered with document {document}: {last}\n"
                    f"{srv.dump_stderr_debug()[-6000:]}"
                )
                await asyncio.sleep(2)


async def _domains(srv, document: int, domains: list[str]) -> None:
    await _send(
        srv, "PATCH", f"/admin/reference-library/documents/{document}", {"domains": domains}
    )


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("library_domain_tables")
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=_CONFIG,
        control_plane="own",
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        document = await _add_document(srv)
        # Relating it to lb registers la's and lb's tables; their first builds hold it.
        await _domains(srv, document, ["la", "lb"])
        await _first_built(srv, ("la", "lb"), document)
        yield srv, document
    finally:
        srv.stop_process()


def _sql_name(kind: str, domain: str) -> str:
    from provisa.compiler.naming import library_table_alias

    return f"{domain}.{library_table_alias(kind, domain)}"


def _rows(body: dict) -> list[dict]:
    rows = body.get("data") or body.get("rows") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    return rows


async def _sql(srv, sql: str, role: str = _ADMIN) -> list[dict]:
    return _rows(await _send(srv, "POST", "/data/sql", {"sql": sql}, role))


def _sections(domain: str) -> str:
    return (
        f"SELECT document_id, heading, body FROM {_sql_name(dt.SECTIONS, domain)} ORDER BY ordinal"
    )


async def test_each_related_domain_serves_the_documents_sections_over_sql(server):
    srv, document = server
    for domain in ("la", "lb"):
        rows = await _sql(srv, _sections(domain))
        assert [(r["document_id"], r["heading"], r["body"]) for r in rows] == [
            (document, h, t) for h, t in _SECTIONS
        ], rows
        docs = await _sql(srv, f"SELECT id, title FROM {_sql_name(dt.DOCUMENTS, domain)}")
        assert docs == [{"id": document, "title": "client policy"}], docs


async def test_a_domain_the_document_is_not_related_to_has_no_table_of_it(server):
    srv, _document = server
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
        resp = await c.post(
            "/data/sql",
            json={"sql": f"SELECT body FROM {_sql_name(dt.SECTIONS, 'lc')}"},
            headers={"X-Provisa-Role": _ADMIN},
        )
    assert resp.status_code != 200, resp.text


async def test_sections_are_read_over_graphql(server):
    from provisa.compiler.naming import library_table_alias

    srv, document = server
    field = "".join(
        p if i == 0 else p.capitalize()
        for i, p in enumerate(library_table_alias(dt.SECTIONS, "la").split("_"))
    )
    body = await _send(
        srv, "POST", "/data/graphql", {"query": f"{{ {field} {{ documentId heading body }} }}"}
    )
    assert not body.get("errors"), body
    rows = body["data"][field]
    assert sorted(r["heading"] for r in rows) == sorted(h for h, _ in _SECTIONS), rows
    assert {r["documentId"] for r in rows} == {document}


async def test_a_reader_of_one_domain_reads_the_document_there_only(server):
    srv, document = server
    rows = await _sql(srv, _sections("la"), "a_reader")
    assert {r["document_id"] for r in rows} == {document}, rows
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
        resp = await c.post(
            "/data/sql", json={"sql": _sections("lb")}, headers={"X-Provisa-Role": "a_reader"}
        )
    assert resp.status_code != 200, resp.text
    # Nothing of the library's system tables is carried to the reader, nor read by it.
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
        resp = await c.post(
            "/data/sql",
            json={"sql": "SELECT body FROM meta.library_sections"},
            headers={"X-Provisa-Role": "a_reader"},
        )
    assert resp.status_code != 200 or not resp.json().get("data"), resp.text


async def test_a_row_rule_on_a_domains_sections_table_applies(server):
    from provisa.compiler.naming import library_table_alias

    srv, _document = server
    await _admin(
        srv,
        # A rule names its table by its model name, the alias (repositories.table.find_by_table_name).
        f'upsertRlsRule(input: {{tableId: "{library_table_alias(dt.SECTIONS, "la")}", '
        'roleId: "a_reader", filterExpr: "heading = \'Payments\'", '
        'description: "a_reader reads the payments section alone."})',
    )
    rows = await _sql(srv, _sections("la"), "a_reader")
    assert [r["heading"] for r in rows] == ["Payments"], rows
    # The rule is la's: lb's reader is not narrowed by it.
    rows = await _sql(srv, _sections("lb"), "b_reader")
    assert sorted(r["heading"] for r in rows) == sorted(h for h, _ in _SECTIONS), rows


async def test_taking_a_domain_out_takes_the_document_out_of_its_tables(server):
    srv, document = server
    await _domains(srv, document, ["la", "lc"])
    await _first_built(srv, ("lc",), document)
    rows = await _sql(srv, _sections("lc"))
    assert {r["document_id"] for r in rows} == {document}, rows
    # lb has no document left: its tables stay registered, empty, for its stewards' rules.
    assert await _sql(srv, _sections("lb")) == []
    assert await _sql(srv, f"SELECT id FROM {_sql_name(dt.DOCUMENTS, 'lb')}") == []
    # la keeps the document, and its row rule still narrows its reader.
    rows = await _sql(srv, _sections("la"), "a_reader")
    assert [r["heading"] for r in rows] == ["Payments"], rows


async def test_an_environment_opened_with_documents_and_no_built_tables_serves_them(server):
    """An org's environment -- as every org but a server's own -- is opened on its first request.
    Opened with documents whose tables were never built (the server stopped before their first
    build, say), it wires its event loop beside that build; the wiring made the tables, empty, and
    the first build took them as built, so they read as empty for good. The banksecrecy demo's
    template is opened the same way."""
    srv, _document = server
    await _send(
        srv,
        "POST",
        f"/admin/orgs/{_ORG}/environments",
        {"name": "branch", "data_mode": "inherit"},
    )
    document = await _add_document(srv, "branch")
    await _first_built(srv, ("la",), document, "branch")
