# Copyright (c) 2026 Kenneth Stott
# Canary: 684cff40-49a0-4292-8637-8ded0e8ab8f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2185 (amended 2026-12-18): a document written in Provisa, in Markdown. It is kept as its text,
read by its # headings and indexed like an uploaded .md file, its terms are looked for, and only a
written document is edited and saved again; an uploaded or fetched one is not edited in place."""

# Requirements: REQ-2185

from __future__ import annotations

import base64
import types
from typing import Any, cast

import pytest
from fastapi import Request
from sqlalchemy import insert

from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router as finding
from provisa.api.errors import ApiError
from provisa.core.schema_org import domains

SCHEMA = "org_default"
WRITTEN = "# Client policy\n\nA Client holds an account.\n\n## Payments\n\nA payment settles.\n"
EDITED = "# Client policy\n\nA Client holds an account.\n\n## Settlement\n\nSettlement is final.\n"


def _request() -> Request:
    return cast(
        "Request",
        types.SimpleNamespace(
            state=types.SimpleNamespace(
                identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
                active_org_id="default",
            )
        ),
    )


def _written(title: Any = "Client rules", markdown: Any = WRITTEN, **extra: Any) -> dict:
    return {"title": title, "markdown": markdown, "domains": ["sales"], **extra}


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
    return control_plane.org()


@pytest.fixture
def api(db, monkeypatch):
    """The API with its background work held: each job runs when the test says."""
    jobs: list[Any] = []
    found: list[tuple[int, str, str | None]] = []
    refreshed: list[tuple[int, set[str]]] = []
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(finding, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: None)
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_launch", jobs.append)
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)

    async def refresh(document_id, before):
        refreshed.append((document_id, set(before)))

    monkeypatch.setattr(router.domain_tables, "refresh_document", refresh)

    async def find_terms_in(pool, document, role, started_by):
        found.append((document.id, role, started_by))

    monkeypatch.setattr(finding, "find_terms_in", find_terms_in)
    yield types.SimpleNamespace(db=db, jobs=jobs, found=found, refreshed=refreshed)
    for job in jobs:
        job.close()


async def _run_jobs(api) -> None:
    while api.jobs:
        await api.jobs.pop(0)


async def _write(api, **body: Any) -> dict:
    added = await router.add_document(_written(**body), _request())
    await _run_jobs(api)
    return await router.get_document(added["id"], _request())


async def test_a_written_document_is_kept_as_its_markdown_file_and_indexed_by_its_headings(api):
    added = await router.add_document(_written(), _request())

    assert added["index_status"] == "indexing"
    assert added["status"] == "kept"
    assert added["source_kind"] == "file"
    assert added["source"] == "Client rules.md"
    assert added["authored"] is True
    await _run_jobs(api)

    ready = await router.get_document(added["id"], _request())
    assert ready["index_status"] == "ready"
    assert ready["title"] == "Client rules"
    assert ready["media_type"] == "text/markdown"
    assert ready["markdown"] == WRITTEN
    assert [p["section"] for p in ready["passage_list"]] == ["Client policy", "Payments"]
    assert ready["domains"] == ["sales"]


async def test_its_terms_are_looked_for_once_it_is_indexed(api):
    ready = await _write(api)

    assert api.found == [(ready["id"], "steward", "alice")]


async def test_a_written_document_is_edited_and_indexed_again(api):
    ready = await _write(api)
    api.found.clear()
    api.refreshed.clear()

    saved = await router.edit_markdown(ready["id"], {"markdown": EDITED}, _request())

    assert saved["index_status"] == "ready"
    assert saved["replaced_at"] is not None
    again = await router.get_document(ready["id"], _request())
    assert again["markdown"] == EDITED
    assert [p["section"] for p in again["passage_list"]] == ["Client policy", "Settlement"]
    assert again["title"] == "Client rules"
    assert api.refreshed == [(ready["id"], {"sales"})]
    await _run_jobs(api)
    assert api.found == [(ready["id"], "steward", "alice")]


async def test_an_uploaded_document_is_not_edited_in_place(api):
    upload = {
        "file_name": "policy.md",
        "content_b64": base64.b64encode(WRITTEN.encode()).decode(),
        "domains": ["sales"],
    }
    added = await router.add_document(upload, _request())
    await _run_jobs(api)

    listed = await router.get_document(added["id"], _request())
    assert listed["authored"] is False
    assert listed["markdown"] is None
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(added["id"], {"markdown": EDITED}, _request())
    assert refused.value.status_code == 400
    assert "not edited in place" in str(refused.value.detail)


async def test_a_written_document_takes_no_uploaded_version(api):
    ready = await _write(api)
    upload = {"file_name": "v2.md", "content_b64": base64.b64encode(EDITED.encode()).decode()}

    with pytest.raises(ApiError) as refused:
        await router.upload_version(ready["id"], upload, _request())
    assert refused.value.status_code == 400
    assert "edit its Markdown" in str(refused.value.detail)


async def test_a_document_still_indexing_is_not_saved_again(api):
    added = await router.add_document(_written(), _request())

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(added["id"], {"markdown": EDITED}, _request())
    assert refused.value.code == "reference_library.not_ready"


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (_written(title=""), "named by its title"),
        (_written(title=None), "named by its title"),
        (_written(markdown="  \n"), "has Markdown text"),
        (_written(markdown=7), "has Markdown text"),
        (_written(url="https://example.com/a.md"), "one of them"),
    ],
)
async def test_a_written_document_needs_a_title_and_text_alone(api, body, said):
    with pytest.raises(ApiError) as refused:
        await router.add_document(body, _request())
    assert refused.value.status_code == 400
    assert said in str(refused.value.detail)
    assert (await router.list_documents(_request()))["documents"] == []


async def test_saving_empty_markdown_is_refused_and_keeps_the_text(api):
    ready = await _write(api)

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(ready["id"], {"markdown": ""}, _request())
    assert "has Markdown text" in str(refused.value.detail)
    assert (await router.get_document(ready["id"], _request()))["markdown"] == WRITTEN


async def test_the_same_text_as_another_document_is_refused_naming_it(api):
    first = await _write(api)

    with pytest.raises(ApiError) as again:
        await router.add_document(_written(title="Copy"), _request())
    assert again.value.status_code == 409
    assert again.value.params == {"document_id": first["id"]}
