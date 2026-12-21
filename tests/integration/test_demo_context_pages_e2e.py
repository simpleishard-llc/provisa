# Copyright (c) 2026 Kenneth Stott
# Canary: 852a1d50-b7a3-4d7c-880b-f0018f381949
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2281, REQ-2282): the default demo's Context pages from a fresh start. An isolated
instance of config/provisa-install.yaml on DuckDB, with nothing done by anyone after it reports
ready: the Documents page lists the demo's documents as indexed and cited, the Entities page lists
its entities as built, and a search by meaning and one by word each find the rows and the document
passage that answer them. A role of the pet-store domain alone is shown nothing of the shelter's. A
restart adds no second copy."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import yaml

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import REPO, Instance

# requires_vector: the search by meaning embeds with the demo's local model, in that lane.
pytestmark = [pytest.mark.integration, pytest.mark.requires_vector, pytest.mark.local_platform]

_ADMIN = "org_admin"
#: A demo user's role, and one that reads the pet store's domain alone.
_ANALYST = "pet_analyst"
_STORE_ONLY = "store_reader"
_FILLED_SECONDS = 240

_BOTH = ["pet-store", "shelter"]
_DOCUMENTS = {
    "Shelter Policy": ["shelter"],
    "Data Requirements": _BOTH,
    "Pet Classification Methodology": _BOTH,
}
#: The columns searched: the two tagged in the configuration, and each domain's document sections.
_SEARCHED = (
    "pet-store.message",
    "pet-store.body",
    "shelter.description",
    "shelter.body",
)


@pytest.fixture(scope="module")
def instance(tmp_path_factory) -> Iterator[Instance]:
    from _pytest.monkeypatch import MonkeyPatch

    path = tmp_path_factory.mktemp("demo_context_pages") / "config.yaml"
    shipped = REPO / "config" / "provisa-install.yaml"
    config = yaml.safe_load(shipped.read_text())
    [analyst] = [r for r in config["roles"] if r["id"] == _ANALYST]
    store_only = {
        "id": _STORE_ONLY,
        "description": "Reads the pet store's domain alone.",
        "capabilities": [*analyst["capabilities"], "catalog_read"],
        "domain_access": ["pet-store"],
        # The demo's role brings its column grants; developer brings catalog_read.
        "parents": [_ANALYST, "developer"],
    }
    config["roles"].append(store_only)
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    mp = MonkeyPatch()
    mp.setattr(smoke, "CONFIG", str(path))
    try:
        yield from smoke.instance.__wrapped__()
    finally:
        mp.undo()


def _get(inst: Instance, path: str, role: str = _ADMIN) -> dict[str, Any]:
    r = httpx.get(f"{inst.url}{path}", headers={"X-Provisa-Role": role}, timeout=120)
    assert r.status_code == 200, f"{path}: {r.text}\n{inst.backend_log()[-6000:]}"
    return r.json()


def _search(inst: Instance, question: str, role: str = _ADMIN) -> list[dict]:
    """The Search page's own statement, as ``role``: its hits."""
    return [h for h in _answer(inst, question, role) if h["not_searched"] is None]


def _answer(inst: Instance, question: str, role: str) -> list[dict]:
    """Every row of it: the hits, and each column it did not search with the reason."""
    sql = f"select * from provisa.search_text('{question}', 20, '', '')"
    r = httpx.post(
        f"{inst.url}/data/sql", json={"sql": sql}, headers={"X-Provisa-Role": role}, timeout=120
    )
    assert r.status_code == 200, f"{r.text}\n{inst.backend_log()[-6000:]}"
    return r.json()["data"]["sql"]


def _log(inst: Instance) -> str:
    """The backend's log without its access lines and its waits on the materialize store's lock,
    which fill the tail a failure shows."""
    lines = [
        line
        for line in inst.backend_log().splitlines()
        if '" 200 OK' not in line and "materialize store lock" not in line
    ]
    return "\n".join(lines)[-8000:]


def _until(inst: Instance, what: str, read: Callable[[], Any], done: Callable[[Any], bool]) -> Any:
    """``read`` once ``done`` holds of it: the pages fill after the instance reports ready."""
    deadline = time.monotonic() + _FILLED_SECONDS
    while not done(found := read()):
        assert time.monotonic() < deadline, f"{what}: {found}\n{_log(inst)}"
        time.sleep(2)
    return found


def _embedded(inst: Instance) -> None:
    """Every searched column's embedding has finished, as the admin page states it."""

    def states() -> dict[str, str]:
        r = httpx.post(
            f"{inst.url}/admin/graphql",
            json={"query": "{ textEmbeddings { domainId columnName state error } }"},
            headers={"X-Provisa-Role": _ADMIN},
            timeout=120,
        )
        assert r.status_code == 200 and "errors" not in r.json(), r.text
        return {
            f"{c['domainId']}.{c['columnName']}": c["error"] or c["state"]
            for c in r.json()["data"]["textEmbeddings"]
        }

    _until(inst, "embeddings", states, lambda s: s == dict.fromkeys(_SEARCHED, "finished"))


def _documents(inst: Instance, role: str = _ADMIN) -> dict[str, dict]:
    return {
        d["title"]: d for d in _get(inst, "/admin/reference-library/documents", role)["documents"]
    }


def _entities(inst: Instance) -> dict[str, dict]:
    return {e["name"]: e for e in _get(inst, "/admin/entities")["entities"]}


def test_the_documents_are_indexed_and_cited(instance: Instance):
    found = _until(instance, "documents", lambda: _documents(instance), lambda d: len(d) == 3)
    assert {t: sorted(d["domains"]) for t, d in found.items()} == _DOCUMENTS
    assert {d["index_status"] for d in found.values()} == {"ready"}, found
    cited = _get(
        instance,
        f"/admin/reference-library/documents/{found['Data Requirements']['id']}/cited-by",
    )
    assert {a["tag_id"] for a in cited["tag_assignments"]} == {
        "identifier",
        "natural_language",
        "pii",
    }, cited
    assert not any(a["needs_review"] for a in cited["tag_assignments"]), cited


def test_the_entities_are_built(instance: Instance):
    found = _until(
        instance,
        "entities",
        lambda: {n: e["scan"]["state"] for n, e in _entities(instance).items()},
        lambda s: set(s.values()) == {"built"},
    )
    assert set(found) == {"pet", "customer", "vet"}


def test_a_search_by_meaning_finds_rows_and_a_document_passage(instance: Instance):
    """Neither question is worded as what answers it: a vocal breed, and the policy's rule for
    matching an adopter to a breed."""
    _embedded(instance)

    def answered(question: str, table: str, text: str) -> None:
        _until(
            instance,
            question,
            lambda: _answer(instance, question, _ADMIN),
            lambda rows: any(
                h["table"] == table and text in h["snippet"]
                for h in [h for h in rows if h["not_searched"] is None][:5]
            ),
        )

    answered("people worried about noise", "animal_breeds", "vocal temperament")
    # The snippet opens at the first question word the passage holds in any dictionary form
    # (REQ-2282): "best", a form of "good", in the placing rule's sentence on Siamese cats.
    answered(
        "good choice for someone who has never owned a pet",
        "shelter_library_sections",
        "settle best with someone who has kept cats before",
    )


def test_a_search_by_word_finds_rows_of_both_domains(instance: Instance):
    _embedded(instance)

    def hits() -> set[tuple[str, str]]:
        return {
            (h["table"], h["snippet"])
            for h in _search(instance, "socialization")
            if "keyword" in h["ranked_by"]
        }

    found = _until(
        instance, "search by word", hits, lambda h: {"animal_breeds", "inquiries"} <= dict(h).keys()
    )
    assert ("inquiries", "Lion 3 socialization history?") in found
    assert any(t == "animal_breeds" and "daily socialization" in s for t, s in found), found


def test_a_role_of_one_domain_is_shown_nothing_of_the_other(instance: Instance):
    """Asked in SQL, which acts as the role named: with no login, the admin routes gate no domain."""
    _embedded(instance)
    assert any(h["table"] == "animal_breeds" for h in _search(instance, "socialization")), (
        "the administrator finds the shelter's row"
    )
    for question in ("socialization", "Two trained staff", "keeper"):
        hits = _search(instance, question, _STORE_ONLY)
        assert hits, f"{question}: the role reads its own domain"
        assert {h["domain"] for h in hits} <= {"pet_store"}, hits
        assert not any("Two trained staff" in h["snippet"] for h in hits), hits


def test_a_restart_adds_no_second_copy(instance: Instance):
    before = {t: d["id"] for t, d in _documents(instance).items()}
    instance.restart_backend()
    _until(
        instance,
        "entities after a restart",
        lambda: {n: e["scan"] for n, e in _entities(instance).items()},
        lambda s: {scan["state"] for scan in s.values()} == {"built"} or _diag(instance),
    )
    assert {t: d["id"] for t, d in _documents(instance).items()} == before


_DIAG_AT = [0.0]


def _diag(inst: Instance) -> bool:  # TEMPORARY diagnostic, removed before landing
    import re

    if not _DIAG_AT[0]:
        _DIAG_AT[0] = time.monotonic()
    if time.monotonic() - _DIAG_AT[0] < _FILLED_SECONDS - 6:
        return False
    r = httpx.post(
        f"{inst.url}/admin/graphql",
        json={"query": "{ mvList { id targetTable status lastRefreshAt rowCount lastError } }"},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=120,
    )
    mvs = [
        m for m in r.json()["data"]["mvList"] if "entit" in m["targetTable"] or "entit" in m["id"]
    ]
    lines = [
        line[:400]
        for line in inst.backend_log().splitlines()
        if re.search(r"entit|hub|event loop|Traceback|Error|redefined", line, re.I)
        and "materialize store lock" not in line
        and '" 200 OK' not in line
    ]
    print("DIAG MVS", mvs)
    print("DIAG LOG\n" + "\n".join(lines[-150:]))
    return False
