# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e7a51-2b8d-4f60-a4e7-b15d0c8f2e96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2179, REQ-2208, amended 2026-12-16): a booted server runs Find terms over a library
document with two sections, and each term it creates carries the Defined tag citing the sections
that define it, never one that only uses it.

The document's "Definitions" section defines client and payment; its "Onboarding" section defines
client again and only uses payment. The org's model for finding terms is a scripted
OpenAI-compatible endpoint answering each step from the prompt it is sent. The steward accepts
every draft; client is then defined by both sections, payment by Definitions alone, each read from
the term's defining sections on its page.
"""

# Requirements: REQ-2179, REQ-2208

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import yaml

from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ORG = "find_terms_defined_e2e"
_ADMIN = "org_admin"
_MODEL = "anthropic/claude-haiku-5.5"  # priced in polly.model_prices' defaults
_DEFINITIONS = "Definitions"
_ONBOARDING = "Onboarding"
_SECTIONS = (
    (
        _DEFINITIONS,
        '"Client" means a party holding an account with the Bank. "Payment" means money a '
        "client sends from its account.",
    ),
    (
        _ONBOARDING,
        "For onboarding, a client is a party whose identity checks are complete. A client may "
        "then send a payment.",
    ),
)
_DEFINITIONS_TEXT, _ONBOARDING_TEXT = (text for _heading, text in _SECTIONS)
#: What the scripted model finds in each section: (name, quote, whether the quote defines it).
_MENTIONS = {
    _DEFINITIONS: [
        ("client", '"Client" means a party holding an account with the Bank.', True),
        ("payment", '"Payment" means money a client sends from its account.', True),
    ],
    _ONBOARDING: [
        ("client", "For onboarding, a client is a party whose identity checks are complete.", True),
        ("payment", "A client may then send a payment.", False),
    ],
}


def _answer(prompt: str) -> dict:
    """The answer to one step of the scan: the mentions of the passages a batch shows, or their
    grouping into the two concepts."""
    if "Group the mentions" in prompt:
        groups: dict[str, list[int]] = {}
        for n, name in re.findall(r"^M(\d+) \[[^\]]*\] '([^']+)'", prompt, re.M):
            groups.setdefault(name, []).append(int(n))
        return {
            "groups": [
                {
                    "name": name,
                    "sense": "",
                    "mentions": held,
                    "variants": [],
                    "conflicts": [],
                    "definition": None,
                    "uses": [],
                }
                for name, held in groups.items()
            ]
        }
    passages = dict((s, int(n)) for n, s in re.findall(r"\[P(\d+)\] \(section '([^']+)'", prompt))
    return {
        "mentions": [
            {
                "passage": passages[section],
                "name": name,
                "category": "business concept",
                "everyday": False,
                "explained": True,
                "sense": "",
                "quote": quote,
                "explicit": explicit,
                "variants": [],
            }
            for section, found in _MENTIONS.items()
            if section in passages
            for name, quote, explicit in found
        ]
    }


class _ScriptedModel:
    """An OpenAI-compatible endpoint answering each chat completion from its prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        model = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt = body["messages"][-1]["content"]
                model.prompts.append(prompt)
                answer = json.dumps(
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion",
                        "created": 0,
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(_answer(prompt)),
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()


@pytest.fixture(scope="module")
def model():
    served = _ScriptedModel()
    yield served
    served.stop()


@pytest.fixture(scope="module")
def server(tmp_path_factory, model):
    work = tmp_path_factory.mktemp("find_terms_defined")
    cfg = {
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "d", "description": "Find terms defined e2e"}],
        "sources": [],
        "tables": [],
        "roles": [
            {
                "id": "d_reader",
                "description": "Reads domain d.",
                "capabilities": ["glossary_read"],
                "domain_access": ["d"],
                "parents": ["viewer"],
            }
        ],
        # The OpenAI wire sends a key; the scripted endpoint reads none.
        "ai_endpoints": [
            {
                "id": "scripted",
                "style": "openai",
                "base_url": model.url,
                "api_key_env": "FIND_TERMS_SCRIPTED_KEY",
            }
        ],
        "ai_models": {"glossary_term_finding": {"vendor": "scripted", "model": _MODEL}},
    }
    cfg_path = work / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(cfg_path),
        control_plane="own",
        env={
            "PROVISA_DATA_DIR": str(work / "data"),
            "FIND_TERMS_SCRIPTED_KEY": "scripted-endpoint-reads-no-key",
        },
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()


def _add_document(srv) -> int:
    """The two-section policy, kept in domain d's library."""
    import asyncio

    from provisa.reference_library import store

    async def _add() -> int:
        db = srv.plane.org(_ORG)
        try:
            async with db.acquire() as conn:
                return await store.insert_document(
                    conn,
                    title="client policy",
                    source="https://example.com/client-policy",
                    source_kind=store.URL,
                    media_type="text/markdown",
                    content_sha256="c" * 64,
                    status=store.KEPT,
                    added_by=_ADMIN,
                    domains=["d"],
                    passages=[
                        store.StoredPassage(ordinal=i, section=heading, page=None, text=text)
                        for i, (heading, text) in enumerate(_SECTIONS)
                    ],
                )
        finally:
            await db.close()

    return asyncio.run(_add())


def _send(srv, method: str, path: str, body: dict | None = None) -> dict:
    resp = httpx.request(
        method,
        f"{srv.base_url}{path}",
        json=body,
        headers={"X-Provisa-Role": _ADMIN},
        timeout=srv.request_timeout + 120,
    )
    assert resp.status_code == 200, f"{resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
    return resp.json()


_SCANS = "/admin/glossary/term-finding/scans"
#: How long the scan of two passages may take: two scripted calls.
_SCAN_SECONDS = 120


def _scanned(srv, document_id: int) -> dict:
    started = _send(srv, "POST", _SCANS, {"document_id": document_id, "domains": ["d"]})
    scan_id = started["scan"]["id"]
    deadline = time.monotonic() + _SCAN_SECONDS
    while True:
        found = _send(srv, "GET", f"{_SCANS}/{scan_id}")
        if found["scan"]["status"] != "running":
            break
        assert time.monotonic() < deadline, f"scan {scan_id} still running: {found['scan']}"
        time.sleep(1)
    assert found["scan"]["status"] == "done", (
        f"{found['scan']['error']}\n{srv.dump_stderr_debug()[-6000:]}"
    )
    return found


def test_find_terms_tags_each_term_defined_by_the_sections_that_define_it(server, model):
    document_id = _add_document(server)
    found = _scanned(server, document_id)
    drafts = {d["name"]: d for d in found["drafts"]}
    assert sorted(drafts) == ["client", "payment"], [p[:200] for p in model.prompts]

    decided = _send(
        server,
        "POST",
        f"{_SCANS}/{found['scan']['id']}/accept",
        {"draft_ids": [d["id"] for d in drafts.values()]},
    )
    assert decided["refused"] == [], decided
    by_draft = {d["id"]: d["term_id"] for d in decided["decided"]}
    terms = {name: by_draft[d["id"]] for name, d in drafts.items()}

    def defined_by(term_id: int) -> list[tuple[int, str, str]]:
        page = _send(server, "GET", f"/admin/reference-library/terms/{term_id}/defined")
        return [(s["document_id"], s["section_heading"], s["state"]) for s in page["sections"]]

    # Client is defined in both sections: one citation of each.
    assert sorted(defined_by(terms["client"])) == [
        (document_id, _DEFINITIONS, "current"),
        (document_id, _ONBOARDING, "current"),
    ]
    # Onboarding only uses payment: it stays a supporting passage, never a citation of the tag.
    assert defined_by(terms["payment"]) == [(document_id, _DEFINITIONS, "current")]
    passages = _send(server, "GET", f"/admin/reference-library/terms/{terms['payment']}/citations")
    assert _ONBOARDING in {c["section_heading"] for c in passages["citations"]}
