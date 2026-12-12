# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171 on a running server: what REST writes for a number JSON has no number for is what its
OpenAPI description declares.

A real PostgreSQL source holds NaN, Infinity and -Infinity in a double precision and in an unsized
numeric column (served as floating point), and NaN in a sized one. The table, its aggregate and a
command's rows are read over REST, and every body is validated against the schema the served
description declares for it.
"""

# Requirements: REQ-2171

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

import pytest
import sqlalchemy as sa
from jsonschema import Draft202012Validator

from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_TYPES = {"id": "integer", "reading": "double", "ratio": "numeric", "amount": "numeric(18,2)"}
_READ_ALL = "SELECT id, reading, ratio FROM public.readings ORDER BY id"


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    readings = {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "readings",
        "columns": [
            {"name": name, "data_type": data_type, "visible_to": ["org_admin"]}
            for name, data_type in _TYPES.items()
        ],
    }
    command = {
        "name": "read_readings",
        "source_id": "sales-pg",
        "schema": "public",
        "function_name": "read_readings",
        "returns": "",
        "kind": "query",
        "impl_kind": "source_query",
        "binding": {"sql": _READ_ALL},
        "domain_id": "sales",
        "visible_to": ["org_admin"],
        "arguments": [],
        "output_columns": [
            {"name": name, "type": _TYPES[name]} for name in ("id", "reading", "ratio")
        ],
        "return_schema": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "reading": {"type": "number"},
                    "ratio": {"type": "number"},
                },
            },
        },
    }
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={"tables": [*base["tables"], readings], "functions": [command]},
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        source = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with source.connect() as conn:
            conn.execute(
                sa.text(
                    "CREATE TABLE public.readings (id integer PRIMARY KEY, "
                    "reading double precision, ratio numeric, amount numeric(18,2))"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO public.readings VALUES (1, 1.5, 0.5, 12.50), "
                    "(2, 'NaN', 'NaN', 'NaN'), (3, 'Infinity', 'Infinity', NULL), "
                    "(4, '-Infinity', '-Infinity', NULL), (5, NULL, NULL, NULL)"
                )
            )
        source.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _get(server: WorkerBoot, path: str) -> Any:
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.ports['http']}{path}", headers={"X-Provisa-Role": "org_admin"}
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read())


@pytest.fixture(scope="module")
def spec(server) -> dict[str, Any]:
    return _get(server, "/data/rest/openapi.json")


def _errors(spec: dict[str, Any], schema: dict[str, Any], body: Any) -> list[str]:
    root = {**schema, "components": spec["components"]}
    return [f"{e.json_path}: {e.message}" for e in Draft202012Validator(root).iter_errors(body)]


def _row_schema(spec: dict[str, Any], suffix: str) -> dict[str, Any]:
    schemas = spec["components"]["schemas"]
    (name,) = [n for n in schemas if n.lower().endswith(suffix)]
    return schemas[name]


_SPECIALS = [(1, 1.5, 0.5)] + [
    (i, special, special)
    for i, special in ((2, "NaN"), (3, "Infinity"), (4, "-Infinity"), (5, None))
]


def test_a_tables_float_and_unsized_numeric_are_what_its_description_declares(server, spec):
    rows = _get(server, "/data/rest/sales/readings?fields=id,reading,ratio")["data"]
    assert sorted((r["id"], r["reading"], r["ratio"]) for r in rows) == _SPECIALS
    schema = _row_schema(spec, "readings")
    assert [error for row in rows for error in _errors(spec, schema, row)] == []


@pytest.mark.parametrize("column", ["reading", "ratio", "amount"])
def test_an_aggregate_over_a_nan_is_what_its_description_declares(server, spec, column):
    functions = "sum,avg,stddev,variance,min,max"
    path = f"/data/rest/sales/readings?aggregate={functions}&fields={column}"
    aggregate = _get(server, path)["data"]
    written = {function: values[column] for function, values in aggregate.items()}
    # -Infinity is the least value; the sized column holds no infinity, and 12.50 is its least.
    least = {"reading": "-Infinity", "ratio": "-Infinity", "amount": "12.50"}[column]
    assert written == {**dict.fromkeys(functions.split(","), "NaN"), "min": least}
    assert _errors(spec, _row_schema(spec, "readingsaggregateresult"), aggregate) == []


def test_a_commands_rows_are_what_its_description_declares(server, spec):
    (path,) = [p for p in spec["paths"] if p.endswith("/commands/read_readings")]
    answered = spec["paths"][path]["get"]["responses"]["200"]
    body = _get(server, f"/data/rest{path}")
    assert sorted((r["id"], r["reading"], r["ratio"]) for r in body["data"]) == _SPECIALS
    assert _errors(spec, answered["content"]["application/json"]["schema"], body) == []
