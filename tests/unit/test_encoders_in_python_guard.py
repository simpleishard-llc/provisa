# Copyright (c) 2026 Kenneth Stott
# Canary: b83d5e07-1f64-4c92-9a3b-e27d40c6f815
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2194 guard: no new Python encoder of a client's rows.

REQ-2194 (amended 2026-12-29, ALL ENCODERS IN RUST): no answer to a client is encoded in Python;
the Rust encoders write it from the engine's Arrow batches or row cursor.

The scanner (``encoders_in_python_scan.py``, whose docstring says what it finds) lists every place
Python may write rows. ``encoders_in_python.json`` holds each of them, by module, function and kind:

- ``encoders``: the ones still to move, under the job that moves them. This list only gets
  shorter: its length under each job is :data:`STILL_IN_PYTHON`, lowered with every row removed;
- ``not_rows``: what is no client's rows, with the reason.

A place on neither fails by name. A listed place that is gone fails too, so its row goes in the
change that removed it.
"""

# Requirements: REQ-2194

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit import encoders_in_python_scan as scan

ROOT = Path(__file__).resolve().parents[2]
LIST = Path(__file__).with_name("encoders_in_python.json")

#: How many places each job has left. A number here is only ever lowered.
STILL_IN_PYTHON = {
    # A Bolt read's values.
    "adapter-bolt-batches": 1,
    # CSV, Parquet, Arrow IPC, ORC, JSON and NDJSON answers and files.
    "file-formats-in-rust": 17,
    # Cypher's and SPARQL's Arrow.
    "graph-answers-over-flight-in-rust": 5,
    # SPARQL results and RDF.
    "rdf-encoders-in-rust": 9,
    # PostgreSQL's text and CSV COPY.
    "copy-text-in-rust": 4,
    # The general JSON response and the rows handed to it.
    "json-answers-in-rust": 31,
    # gRPC's nested rows, groups, aggregates and command answers.
    "grpc-messages-in-rust": 9,
    # Subscriptions and the other streams of JSON messages.
    "change-streams-in-rust": 6,
    # Arrow (Flight, Airport) of a result that came as Python rows.
    "arrow-of-row-results-in-rust": 6,
    # What an MCP tool and the chat answer.
    "mcp-answers-in-rust": 11,
}

Key = tuple[str, str, str]


def _listed() -> tuple[dict[str, list[Key]], dict[Key, str]]:
    held = json.loads(LIST.read_text(encoding="utf-8"))
    encoders = {job: [(p, s, k) for p, s, k in rows] for job, rows in held["encoders"].items()}
    return encoders, {(p, s, k): why for p, s, k, why in held["not_rows"]}


def _known() -> set[Key]:
    encoders, not_rows = _listed()
    return {key for rows in encoders.values() for key in rows} | set(not_rows)


def _unlisted(sites: list[scan.Site], known: set[Key]) -> list[str]:
    return [f"{s.path}:{s.line} {s.scope} ({s.kind})" for s in sites if s.key not in known]


@pytest.fixture(scope="module")
def found() -> list[scan.Site]:
    return scan.scan_tree(ROOT)


def test_no_new_encoder_in_python(found):
    new = _unlisted(found, _known())
    assert not new, (
        "Python that may write a client's rows, on neither list of "
        f"{LIST.name} (REQ-2194). Rows are written by an encoder in rust/encoders or rust/pgwire, "
        "from the engine's Arrow batches or row cursor. Where these are no client's rows, add a "
        "not_rows row that says what they are.\n" + "\n".join(new)
    )


def test_a_listed_place_that_is_gone_leaves_the_list(found):
    gone = sorted(_known() - {s.key for s in found})
    assert not gone, (
        f"Listed in {LIST.name} and no longer in the code: remove each row, and lower its job's "
        "number in STILL_IN_PYTHON.\n" + "\n".join(" ".join(key) for key in gone)
    )


def test_the_list_of_encoders_only_gets_shorter():
    encoders, _ = _listed()
    assert {job: len(rows) for job, rows in encoders.items()} == STILL_IN_PYTHON, (
        "The encoders still in Python are not as many as STILL_IN_PYTHON says. A number is lowered "
        "with the row it counted, and never raised: a new encoder is written in Rust (REQ-2194)."
    )


def test_each_place_is_listed_once_and_an_exception_says_why():
    encoders, not_rows = _listed()
    held = json.loads(LIST.read_text(encoding="utf-8"))
    keys = [key for rows in encoders.values() for key in rows]
    assert len(keys) == len(set(keys))
    assert len(held["not_rows"]) == len(not_rows)
    assert not set(keys) & set(not_rows)
    assert not [key for key, why in not_rows.items() if len(why.split()) < 3]


def test_every_package_left_out_is_there():
    named = [p for group in scan.NOT_ANSWERS.values() for p in group.split()]
    assert not [p for p in (*named, *scan.ANSWERS) if not (ROOT / p).exists()]


# -- the scanner on modules written here ----------------------------------------------------------

_ENCODERS = {
    "format": """
import pyarrow.csv as pcsv
def answer(table, sink):
    pcsv.write_csv(table, sink)
""",
    "json": """
def answer(rows):
    from json import dumps as _written
    return _written([list(r) for r in rows])
""",
    "values": """
from provisa.executor.serialize import result_records
def answer(result):
    return result_records(result)
""",
    "arrow": """
import pyarrow as pa
def answer(rows):
    return pa.table({"a": [r[0] for r in rows]})
""",
    "struct": """
import struct
def answer(value):
    return struct.pack("!i", value)
""",
    "protobuf": """
def answer(message):
    return message.SerializeToString()
""",
    "joined": """
def answer(fields: list[str]) -> bytes:
    return ",".join(fields).encode()
""",
}


@pytest.mark.parametrize("kind", _ENCODERS)
def test_a_new_encoder_of_each_kind_fails_by_name(kind):
    path = "provisa/a_package_made_tomorrow/answers.py"
    sites = scan.scan_source(path, _ENCODERS[kind])
    assert [s.key for s in sites] == [(path, "answer", kind)]
    (said,) = _unlisted(sites, _known())
    assert said.startswith(path) and "answer" in said and kind in said


def test_the_json_responses_writer_is_found_under_any_name():
    source = """
from provisa.api.json_response import AppJSONResponse as Answer, dumps as d
def frame(payload):
    return d(payload)
def answer(rows):
    return Answer(rows)
"""
    sites = scan.scan_source("provisa/api/new_route.py", source)
    assert [(s.scope, s.kind) for s in sites] == [("answer", "json"), ("frame", "json")]


def test_json_written_to_a_stream_is_found_whatever_it_is_named():
    source = """
import json
async def lines(turn):
    async for event in turn:
        yield json.dumps(event)
def message(event):
    return f"data: {json.dumps(event)}"
"""
    sites = scan.scan_source("provisa/api/new_route.py", source)
    assert [(s.scope, s.kind) for s in sites] == [("lines", "json"), ("message", "json")]


def test_json_that_names_no_rows_is_not_an_encoder():
    source = """
import json
from fastapi.responses import JSONResponse
def digest(settings):
    return json.dumps(settings, sort_keys=True)
def refused(reason):
    return JSONResponse({"detail": reason}, status_code=400)
"""
    assert scan.scan_source("provisa/api/new_route.py", source) == []


def test_a_module_that_answers_no_client_is_read_for_file_formats_only():
    source = """
import csv, json
def landed(rows, out):
    csv.writer(out).writerows(rows)
    return json.dumps(rows)
"""
    sites = scan.scan_source("provisa/mv/new.py", source, formats_only=True)
    assert [s.kind for s in sites] == ["format"]
