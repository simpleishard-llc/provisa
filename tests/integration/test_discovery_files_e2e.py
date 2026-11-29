# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2a8c41-7b3d-4f96-a1c0-9d4e6f2b8a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: relationship discovery over a folder of files, on the default demo (REQ-413).

The ``test`` instance: the smoke check's isolated instance of the default demo, with one more
source registered through the admin as a person registers it: a files source on a copy of the
files demo's drop folder (CSV, Parquet, Excel, JSON), its five tables registered with the column
types the source reports. inspections.permit_id refers to building_permits.permit_id, and
neighborhood is shared by the budget, the permits and both complaints files.

The model is an OpenAI-compatible endpoint served by this test on the loopback: it records every
call and answers each listed table pair with the relationships a reader of those files would name
between its two tables, or "none" (REQ-413, amended 2026-11-18), one of them at a confidence under
the threshold.

A run over the five tables measures every pair it proposes on the files' own values, read as the
person who started it: inspections.permit_id is contained in building_permits.permit_id, a key,
and is suggested whatever the model rated it; neighborhood is a key of no table, so its pairs are
many-to-many and scored under the threshold; complaints' addresses barely meet the permits'. It
lists every proposal it read; a reviewer accepts two, marks one not to be recommended again and
leaves the rest undecided. A run over the demo's own domains compares none of the five and
says which domains it compared; a run over every domain reads the key relationship among the other
tables.
"""

# Requirements: REQ-413

from __future__ import annotations

import json
import shutil
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import yaml

from provisa.discovery.context import (
    KEY_SCORE,
    PAIRS_HEADER,
    CONTAINED_AT,
    SHARED_CEILING,
    TABLES_HEADER,
    Scoring,
    hybrid,
    measured_score,
)
from provisa.discovery.runner import NOT_NAMED
from tests.helpers import registered_id
from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import REPO, Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated, pytest.mark.local_platform]

_HEADERS = {"X-Provisa-Role": "org_admin"}
_VENDOR = "files-test-endpoint"
_MODEL = "fake-relationship-model"
#: The limits of the model the maintainer ran (claude-fable-5-2), so the calls are his.
_LIMITS = {"input_tokens": 1_000_000, "output_tokens": 128_000}
_DOMAIN = "city-files"
_SOURCE = "drop-test"

#: What a reader of the files would propose: (source table, column, target table, column,
#: confidence). Each is rated between the measure cutoff and the threshold, so each is measured
#: (REQ-413, amended 2026-11-16); the last is a guess the model itself rates lowest.
_ANSWERS = [
    ("inspections", "permit_id", "building_permits", "permit_id", 0.55),
    ("complaints_2026_08", "neighborhood", "budget_2026__budget", "neighborhood", 0.5),
    ("complaints_2026_09", "neighborhood", "budget_2026__budget", "neighborhood", 0.5),
    ("building_permits", "neighborhood", "budget_2026__budget", "neighborhood", 0.5),
    ("complaints_2026_08", "address", "building_permits", "address", 0.4),
]


def _call_listing(prompt: str) -> tuple[list[dict], list[dict]]:
    """The tables and the numbered table pairs a call lists."""
    tables = json.loads(prompt.split(TABLES_HEADER, 1)[1].split("\n" + PAIRS_HEADER, 1)[0])
    return tables, json.loads(prompt.split(PAIRS_HEADER, 1)[1])


def _compared(prompt: str) -> dict[tuple[str, str], dict]:
    """Every comparable column of a call, by (table name, column): its context."""
    tables, _ = _call_listing(prompt)
    return {(t["name"], c["name"]): c for t in tables for c in t["comparable_columns"]}


class _Endpoint:
    """An OpenAI-compatible endpoint: it records each call and answers each listed table pair
    with those of :data:`_ANSWERS` between its two tables, or "none"."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        endpoint = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt = body["messages"][-1]["content"]
                endpoint.prompts.append(prompt)
                _, pairs = _call_listing(prompt)
                answer = [
                    {
                        "pair": pair["pair"],
                        "column_pairs": [
                            {
                                "source_table": st,
                                "source_column": sc,
                                "target_table": tt,
                                "target_column": tc,
                                "cardinality": "many-to-one",
                                "confidence": confidence,
                                "reasoning": f"{st}.{sc} names {tt}.{tc}",
                                "suggested_name": named[0]
                                if named
                                else f"{st}-{sc}-{tt}".replace("_", "-"),
                            }
                            for st, sc, tt, tc, confidence, *named in _ANSWERS
                            if {st, tt} == {pair["source"], pair["target"]} and st != tt
                        ]
                        or "none",
                    }
                    for pair in pairs
                ]
                payload = json.dumps(
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion",
                        "created": 0,
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": json.dumps(answer)},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()


@pytest.fixture(scope="module")
def endpoint() -> Iterator[_Endpoint]:
    served = _Endpoint()
    yield served
    served.stop()


def _gql(inst: Instance, query: str) -> dict[str, Any]:
    resp = httpx.post(
        f"{inst.url}/admin/graphql", json={"query": query}, headers=_HEADERS, timeout=300
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]


def _listed(inst: Instance, query: str) -> dict[str, Any]:
    """A listing of a source's schemas, tables or columns. A source whose connector is still
    loading answers STARTING and is asked again, as the admin's pages ask it again."""
    deadline = time.monotonic() + 300
    while True:
        resp = httpx.post(
            f"{inst.url}/admin/graphql", json={"query": query}, headers=_HEADERS, timeout=300
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        errors = body.get("errors") or []
        if not errors:
            return body["data"]
        assert all(e["message"].startswith("STARTING:") for e in errors), body
        assert time.monotonic() < deadline, body
        time.sleep(2)


def _ok(resp: httpx.Response) -> dict:
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture(scope="module")
def instance(tmp_path_factory, endpoint) -> Iterator[Instance]:
    """The smoke check's instance of the default demo, its configuration naming this test's
    endpoint as a vendor whose model has the limits of the model the maintainer ran."""
    from _pytest.monkeypatch import MonkeyPatch

    home = tmp_path_factory.mktemp("discovery_files")
    config = yaml.safe_load((REPO / smoke.CONFIG).read_text())
    config["includes"] = [str(REPO / "config" / "provisa-install.yaml")]
    config["ai_endpoints"] = [
        {
            "id": _VENDOR,
            "style": "openai",
            "base_url": endpoint.url,
            # The OpenAI client the endpoint is called through needs a key, any key.
            "api_key_env": "DISCOVERY_FILES_ENDPOINT_KEY",
        }
    ]
    config["ai_models"] = {"model_limits": {_VENDOR: {_MODEL: _LIMITS}}}
    path = home / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    mp = MonkeyPatch()
    mp.setenv("DISCOVERY_FILES_ENDPOINT_KEY", "test-key")
    mp.setattr(smoke, "CONFIG", str(path))
    try:
        yield from smoke.instance.__wrapped__()
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def files(instance: Instance, tmp_path_factory) -> dict[str, int]:
    """The drop folder's five tables, registered as the admin registers them: the source's own
    list of tables, each with the columns and types the source reports. By table name, its id."""
    drop = tmp_path_factory.mktemp("drop")
    shutil.copytree(REPO / "demo" / "named" / "files" / "drop", drop, dirs_exist_ok=True)
    _gql(
        instance,
        f'mutation {{ createDomain(input: {{id: "{_DOMAIN}", description: "A drop of files"}}) '
        "{ success message } }",
    )
    created = _gql(
        instance,
        f'mutation {{ createSource(input: {{id: "{_SOURCE}", type: "files", '
        f"path: {json.dumps(str(drop))}}}) {{ success message }} }}",
    )["createSource"]
    assert created["success"], created
    schemas = _listed(instance, f'{{ availableSchemas(sourceId: "{_SOURCE}") }}')[
        "availableSchemas"
    ]
    ids: dict[str, int] = {}
    reported: dict[str, dict[str, str]] = {}
    for schema in schemas:
        tables = _listed(
            instance,
            f'{{ availableTables(sourceId: "{_SOURCE}", schemaName: "{schema}") {{ name }} }}',
        )["availableTables"]
        for table in tables:
            name = table["name"]
            columns = _listed(
                instance,
                f'{{ availableColumnsMetadata(sourceId: "{_SOURCE}", schemaName: "{schema}", '
                f'tableName: "{name}") {{ name dataType }} }}',
            )["availableColumnsMetadata"]
            reported[name] = {c["name"]: c["dataType"] for c in columns}
            cols = ", ".join(f'{{name: "{c["name"]}", visibleTo: ["org_admin"]}}' for c in columns)
            registered = _gql(
                instance,
                f'mutation {{ registerTable(input: {{sourceId: "{_SOURCE}", '
                f'domainId: "{_DOMAIN}", schemaName: "{schema}", tableName: "{name}", '
                f"columns: [{cols}]}}) {{ success message }} }}",
            )["registerTable"]
            assert registered["success"], registered
            ids[name] = registered_id(registered["message"])
    _gql(instance, "mutation { rebuildSchemas { success message } }")
    print("the files source reports:", json.dumps(reported, sort_keys=True))
    # The key the files share is text in both: the JSON file's and the Parquet file's.
    assert reported["inspections"]["permit_id"] == reported["building_permits"]["permit_id"]
    assert reported["inspections"]["permit_id"] == "varchar"
    for table in ("budget_2026__budget", "building_permits", "complaints_2026_08"):
        assert reported[table]["neighborhood"] == "varchar"
    return ids


def _run(inst: Instance, scope: dict) -> dict:
    run = _ok(
        httpx.post(f"{inst.url}/admin/discover/runs", json=scope, headers=_HEADERS, timeout=120)
    )["run"]
    deadline = time.monotonic() + 600
    while run["status"] == "running":
        assert time.monotonic() < deadline, run
        time.sleep(1)
        run = _ok(
            httpx.get(f"{inst.url}/admin/discover/runs/{run['id']}", headers=_HEADERS, timeout=60)
        )["run"]
    assert run["status"] == "done", f"{run}\n{(inst.log_dir / 'backend.log').read_text()[-6000:]}"
    return run


def _candidates(inst: Instance) -> list[dict]:
    return httpx.get(f"{inst.url}/admin/discover/candidates", headers=_HEADERS, timeout=60).json()


def _proposals(inst: Instance, run_id: int) -> list[dict]:
    """Every proposal of the run no reviewer has decided, the highest score first, but the column
    pairs the model was asked about and did not name, each scored zero (REQ-413, amended
    2026-11-18): those are counted on their own (``zero_scored``)."""
    listed = _ok(
        httpx.get(
            f"{inst.url}/admin/discover/runs/{run_id}/proposals", headers=_HEADERS, timeout=60
        )
    )
    assert listed["threshold"] == 0.7
    return [r for r in listed["proposals"] if r.get("reasoning") != NOT_NAMED]


def _scope(**sets: Any) -> dict:
    """A run as the dialog sends it by default: Key value overlap chosen, with its settings."""
    return {
        "kinds": ["foreign_keys", "semantics", "key_values"],
        "threshold": 0.7,
        "samples_per_column": 5,
        "measure_cutoff": 0.2,
        "sample_size": 10_000,
        "contained_at": CONTAINED_AT,
        "shared_ceiling": SHARED_CEILING,
        "vendor": _VENDOR,
        "model": _MODEL,
        **sets,
    }


def _edge(ids: dict[str, int], row: dict) -> tuple:
    names = {v: k for k, v in ids.items()}
    return (
        names.get(row["source_table_id"]),
        row["source_column"],
        names.get(row["target_table_id"]),
        row["target_column"],
    )


_PERMIT = ("inspections", "permit_id", "building_permits", "permit_id")
_ADDRESS = ("complaints_2026_08", "address", "building_permits", "address")

#: The same-name column pairs of the five tables the model named none of: each is measured
#: whatever the model answered (REQ-413, amended 2026-11-20), its Score its key match alone, no
#: confidence stated (amended 2026-11-28), and listed under the threshold, in the order the run
#: lists them. The shared-ceiling ones score above the neighborhood pairs the model named.
_SAME_NAME_UNNAMED = [
    (
        ("building_permits", "neighborhood", "complaints_2026_08", "neighborhood"),
        SHARED_CEILING,
        "many-to-many",
    ),
    (
        ("building_permits", "neighborhood", "complaints_2026_09", "neighborhood"),
        SHARED_CEILING,
        "many-to-many",
    ),
    (
        ("complaints_2026_08", "status", "complaints_2026_09", "status"),
        SHARED_CEILING,
        "many-to-many",
    ),
    (
        ("complaints_2026_08", "category", "complaints_2026_09", "category"),
        SHARED_CEILING,
        "many-to-many",
    ),
    (
        ("complaints_2026_08", "neighborhood", "complaints_2026_09", "neighborhood"),
        SHARED_CEILING,
        "many-to-many",
    ),
]

#: Unnamed, its key match (84 of the complaints' 219 addresses among the permits' 128: 0.3644)
#: just above the Score of the address pair the model named (0.3641).
_UNNAMED_ADDRESS = (
    ("complaints_2026_09", "address", "building_permits", "address"),
    None,
    "many-to-one",
)

#: Measured after the address pair the model named: under it.
_SAME_NAME_UNNAMED_LOW = [
    (("complaints_2026_08", "address", "complaints_2026_09", "address"), None, "many-to-many"),
    (("building_permits", "status", "complaints_2026_08", "status"), 0.0, "many-to-many"),
    (("building_permits", "status", "complaints_2026_09", "status"), 0.0, "many-to-many"),
    (
        ("complaints_2026_08", "complaint_id", "complaints_2026_09", "complaint_id"),
        0.0,
        "one-to-one",
    ),
]

#: The neighborhood pairs the model named, under the threshold.
_NAMED_NEIGHBORHOODS = [
    (table, "neighborhood", "budget_2026__budget", "neighborhood")
    for table in ("building_permits", "complaints_2026_08", "complaints_2026_09")
]

#: The one neighborhood pair the first run's reviewer marks not to be recommended again.
_NOT_WANTED = _NAMED_NEIGHBORHOODS[0]

#: Every pair of the five tables the first run's reviewer leaves undecided.
_LEFT_ALONE = {
    *_NAMED_NEIGHBORHOODS[1:],
    *(edge for edge, _, _ in (*_SAME_NAME_UNNAMED, _UNNAMED_ADDRESS, *_SAME_NAME_UNNAMED_LOW)),
}


def test_the_files_register_with_the_types_their_source_reports(files):
    assert sorted(files) == [
        "budget_2026__budget",
        "building_permits",
        "complaints_2026_08",
        "complaints_2026_09",
        "inspections",
    ]


def test_a_run_over_the_files_suggests_their_key_and_lists_all_it_read(
    instance: Instance, endpoint: _Endpoint, files
):
    """The five tables alone: every table pair of them is listed in one call, with the JSON
    file's permit_id and the Parquet file's, the key relationship is suggested, and what the model
    rated low is kept."""
    before = len(endpoint.prompts)
    run = _run(instance, _scope(source_tables=sorted(files.values())))
    prompts = endpoint.prompts[before:]
    report = run["report"]
    print("report:", json.dumps(report, sort_keys=True))
    for prompt in prompts:
        print(prompt)

    # What the run compared is said: five tables of one domain.
    assert report["source_domains"] == report["target_domains"] == [_DOMAIN]
    assert (report["source_tables"], report["target_tables"]) == (5, 5)
    assert report["target_same_as_source"] is True and report["tables_not_read"] == 0

    # One call lists every table pair; it holds both permit columns and every neighborhood. The
    # files' date and timestamp columns are in no group (REQ-413): no call lists them.
    (text,) = prompts
    _, pairs = _call_listing(text)
    assert {frozenset({p["source"], p["target"]}) for p in pairs} >= {
        frozenset({"inspections", "building_permits"}),
        frozenset({"complaints_2026_08", "budget_2026__budget"}),
    }
    assert report["semantics"]["unanswered"] == []
    compared = _compared(text)
    for table, column in (
        ("inspections", "permit_id"),
        ("building_permits", "permit_id"),
        ("budget_2026__budget", "neighborhood"),
        ("building_permits", "neighborhood"),
        ("complaints_2026_08", "neighborhood"),
        ("complaints_2026_09", "neighborhood"),
    ):
        assert compared[(table, column)]["classes"] == ["unknown"], (table, column)
    assert compared[("inspections", "permit_id")]["sample_values"][0].startswith("BP-")
    assert compared[("building_permits", "permit_id")]["sample_values"][0].startswith("BP-")
    # The request says what a confidence states and where a suggestion is kept.
    assert "A relationship is suggested at 0.7 or more" in text

    # Each pair is in the band, so admitted by its key match: the key relationship is the one
    # suggestion, admitted on matching key values, stored with its Score, the hybrid of its key
    # match and the model's 0.55 (REQ-413, amended 2026-11-28).
    semantics = report["semantics"]
    assert (semantics["proposed"], semantics["suggested"]) == (5, 1)
    assert semantics["below_threshold"] - semantics["zero_scored"] == 4
    assert semantics["invalid"] == 0
    assert semantics["scored"] == 0 and semantics["scored_below_threshold"] == 0
    mine = [c for c in _candidates(instance) if c["scope"] == f"run:{run['id']}"]
    suggested = {_edge(files, c): c["confidence"] for c in mine}
    assert suggested == {_PERMIT: hybrid(KEY_SCORE, 0.55, None)}

    # Nothing read is dropped: one table of the run's proposals, the highest Score first, each
    # with its key match and the model's confidence beside it and why it is not suggested. Every
    # same-name pair the model did not name is measured too (REQ-413, amended 2026-11-20); its
    # confidence is empty and its Score is its key match (amended 2026-11-28).
    listed = _proposals(instance, run["id"])
    address_match = measured_score(75 / 215, 75 / 128, True, Scoring(CONTAINED_AT, SHARED_CEILING))
    rows = [
        (
            _edge(files, r),
            r["confidence"],
            r["key_match"],
            r["score"],
            r["cardinality"],
            r["reason"],
        )
        for r in listed
    ]
    unnamed = {
        edge for edge, _, _ in (*_SAME_NAME_UNNAMED, _UNNAMED_ADDRESS, *_SAME_NAME_UNNAMED_LOW)
    }
    # The key matches the expectation does not state (the address pairs) are read back.
    measured = {row[0]: row[2] for row in rows}

    def _unnamed(edge: tuple, match: float | None, cardinality: str) -> tuple:
        match = measured[edge] if match is None else match
        return (edge, None, match, match, cardinality, "below_threshold")

    neighborhood = hybrid(SHARED_CEILING, 0.5, None)
    assert rows == [
        # 60 inspections, each of a different permit, all 60 among the 128 permits.
        (_PERMIT, 0.55, KEY_SCORE, hybrid(KEY_SCORE, 0.55, None), "one-to-one", None),
        # The same-name pairs the model did not name at the shared ceiling, above the
        # neighborhood pairs the model named at 0.5.
        *(_unnamed(edge, match, cardinality) for edge, match, cardinality in _SAME_NAME_UNNAMED),
        # Six neighborhoods on every side, repeated in each file: a key of none. Scored alike,
        # they keep the order the call lists their tables in (by name).
        *(
            (
                (table, "neighborhood", "budget_2026__budget", "neighborhood"),
                0.5,
                SHARED_CEILING,
                neighborhood,
                "many-to-many",
                "below_threshold",
            )
            for table in ("building_permits", "complaints_2026_08", "complaints_2026_09")
        ),
        _unnamed(*_UNNAMED_ADDRESS),
        # 75 of the complaints' 215 addresses are among the permits' 128, each permit's own.
        (
            _ADDRESS,
            0.4,
            address_match,
            hybrid(address_match, 0.4, None),
            "many-to-one",
            "below_threshold",
        ),
        *(
            _unnamed(edge, match, cardinality)
            for edge, match, cardinality in _SAME_NAME_UNNAMED_LOW
        ),
    ]
    assert all(0.0 <= measured[edge] < 0.7 for edge in unnamed)
    by_edge = {_edge(files, r): r for r in listed}
    assert [_edge(files, r) for r in listed if r["admitted_on_key_values"]] == [_PERMIT]
    assert (semantics["measured"], semantics["admitted"]) == (5 + len(unnamed), 1)
    assert report["key_values"] == {
        "cutoff": 0.2,
        "sample_size": 10_000,
        "contained_at": CONTAINED_AT,
        "shared_ceiling": SHARED_CEILING,
    }
    permit = by_edge[_PERMIT]["measure"]
    assert (permit["source_in_target"], permit["source"]["values"]) == (60, 60)
    assert permit["target"]["values"] == 128 and permit["target"]["distinct"] is True
    address = by_edge[_ADDRESS]["measure"]
    assert (address["source_in_target"], address["source"]["values"]) == (75, 215)
    # A many-to-many pair is accepted as a shared dimension (REQ-413): every row can be.
    assert all(r["acceptable"] for r in listed)
    assert by_edge[_ADDRESS]["reasoning"] == (
        "complaints_2026_08.address names building_permits.address"
    )

    # A reviewer accepts the key and the one under the threshold, marks one neighborhood pair
    # not to be recommended again, and leaves the other two alone.
    not_wanted = _NOT_WANTED
    applied = _ok(
        httpx.post(
            f"{instance.url}/admin/discover/runs/{run['id']}/apply",
            json={
                "accept": [
                    {"id": by_edge[_PERMIT]["id"], "name": "inspection-of-a-permit"},
                    {"id": by_edge[_ADDRESS]["id"], "name": "complaint-at-a-permit-address"},
                ],
                "not_again": [by_edge[not_wanted]["id"]],
            },
            headers=_HEADERS,
            timeout=120,
        )
    )["results"]
    assert [(r["action"], r["ok"]) for r in applied] == [
        ("accept", True),
        ("accept", True),
        ("not_again", True),
    ]
    registered = _gql(instance, "{ relationships { id sourceColumn targetColumn } }")
    for name, column in (
        ("inspection-of-a-permit", "permit_id"),
        ("complaint-at-a-permit-address", "address"),
    ):
        assert {"id": name, "sourceColumn": column, "targetColumn": column} in (
            registered["relationships"]
        )
    # What was decided leaves the run's table; the two left alone are undecided. Scored under
    # the threshold, they were never suggestions, so none is waiting.
    remaining = _proposals(instance, run["id"])
    assert {_edge(files, r) for r in remaining} == _LEFT_ALONE
    waiting = {_edge(files, c) for c in _candidates(instance) if c["scope"] == f"run:{run['id']}"}
    assert waiting == set()


def test_a_run_over_other_domains_says_which_and_compares_none_of_the_files(
    instance: Instance, endpoint: _Endpoint, files
):
    """The demo's own two domains: none of the five tables is in any call, and the result
    names the domains it compared, so a table outside them is plain."""
    before = len(endpoint.prompts)
    run = _run(instance, _scope(source_domains=["pet-store", "shelter"]))
    prompts = endpoint.prompts[before:]
    assert prompts
    for prompt in prompts:
        named = {table for table, _ in _compared(prompt)}
        assert not named & set(files), named & set(files)
    report = run["report"]
    assert report["source_domains"] == ["pet-store", "shelter"]
    assert report["source_tables"] > 5
    # The model named no pair. What semantics lists is only what is found whatever the model
    # answers: same-name pairs, measured (REQ-413, amended 2026-11-20), and junctions whose legs
    # are found (REQ-1586). With one of them suggested, semantics did not come back empty.
    semantics = report["semantics"]
    assert semantics["proposed"] == 0
    assert semantics["empty_reason"] == (None if semantics["suggested"] else "none_proposed")
    for r in _proposals(instance, run["id"]):
        if r["kind"] == "semantics":
            assert r["via"] is not None or r["source_column"] == r["target_column"], r


def test_a_run_over_every_domain_reads_the_files_key_among_the_other_tables(
    instance: Instance, endpoint: _Endpoint, files
):
    """All three domains, with the limits of a model that holds every table pair in one call: the
    permit columns share the call with every other table's, and every proposal is read again. What the first run's reviewer decided holds: the accepted ones are registered and the one
    marked keeps its decision, so none of them is listed, and the other neighborhood pairs, a
    key of no table, are scored under the threshold again."""
    before = len(endpoint.prompts)
    run = _run(instance, _scope(source_domains=["pet-store", "shelter", _DOMAIN]))
    prompts = endpoint.prompts[before:]
    compared = {key for p in prompts for key in _compared(p)}
    assert ("inspections", "permit_id") in compared and (
        "building_permits",
        "permit_id",
    ) in compared
    assert len({table for table, _ in compared}) > 5
    report = run["report"]
    assert report["source_domains"] == [_DOMAIN, "pet-store", "shelter"]
    read = {
        _edge(files, r): (r["reason"], r["decidable"])
        for r in _proposals(instance, run["id"])
        if r["kind"] == "semantics"
        and {r["source_table_id"], r["target_table_id"]} <= set(files.values())
    }
    # REQ-413 (amended 2026-11-18): a pair registered since (the key and the address) and one
    # marked not to be recommended again keep that decision and are not listed; the pairs left
    # alone, the same-name ones among them (amended 2026-11-20), are scored under the threshold
    # again.
    assert read == {edge: ("below_threshold", True) for edge in _LEFT_ALONE}
