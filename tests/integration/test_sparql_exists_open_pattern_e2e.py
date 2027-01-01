# Copyright (c) 2026 Kenneth Stott
# Canary: df42c703-3c7e-459e-8d6b-492c732cebfd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``?s ?p ?o`` with a FILTER EXISTS or FILTER NOT EXISTS of the same pattern through /data/sparql
on a real server (REQ-2135, REQ-2167): the W3C syntax tests syntax-not-exists-01..03 and
syntax-exists-01/02, over a table whose one column is its key, as the conformance job's empty
dataset is. Each is answered: EXISTS keeps every triple, NOT EXISTS removes every triple.

One real server over a PostgreSQL source, one table ``orders(id, region)`` in domain ``sales``;
the reader is served ``id`` alone, its key."""

# Requirements: REQ-2135, REQ-2167

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
BASE = "http://sparql-exists.test"
READER = "exists_reader"
ORDER = f"{BASE}/id/sales/orders"

#: The W3C SPARQL 1.1 syntax-query tests (sparql11/syntax-query), each with whether its FILTER
#: keeps (EXISTS) or removes (NOT EXISTS) the pattern's own triples.
QUERIES = {
    "syntax-not-exists-01": ("SELECT * { ?s ?p ?o FILTER(NOT EXISTS{?s ?p ?o}) }", False),
    "syntax-not-exists-02": ("SELECT * { ?s ?p ?o FILTER NOT EXISTS{?s ?p ?o} }", False),
    "syntax-not-exists-03": ("SELECT * { ?s ?p ?o FILTER(true && NOT EXISTS{?s ?p ?o}) }", False),
    "syntax-exists-01": ("SELECT * { ?s ?p ?o FILTER(EXISTS{?s ?p ?o}) }", True),
    "syntax-exists-02": ("SELECT * { ?s ?p ?o FILTER EXISTS{?s ?p ?o} }", True),
}


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    for column in orders["columns"]:
        if column["name"] == "id":
            column["is_primary_key"] = True
            column["visible_to"] = ["org_admin", READER]
        else:
            column["visible_to"] = ["org_admin"]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders],
            "roles": [
                {
                    "id": READER,
                    "description": "Reads the sales domain.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                },
            ],
        },
        # A subject's IRI starts with the deployment's public address (REQ-2135).
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_PUBLIC_URL": BASE},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(sa.text("DELETE FROM public.orders"))
            conn.execute(sa.text("INSERT INTO public.orders (id, region) VALUES (1, 'east')"))
        engine.dispose()
        yield boot
    finally:
        boot.cleanup()


def _select(boot: WorkerBoot, query: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql",
        data=query.encode(),
        headers={
            "Content-Type": "application/sparql-query",
            "Accept": "application/sparql-results+json",
            "x-provisa-role": READER,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _triples(doc: dict) -> set[tuple[str, str, str]]:
    return {(b["s"]["value"], b["p"]["value"], b["o"]["value"]) for b in doc["results"]["bindings"]}


@pytest.mark.parametrize("name", sorted(QUERIES))
def test_a_filter_exists_of_the_open_pattern_is_answered(server, name):
    query, kept = QUERIES[name]
    status, everything = _select(server, "SELECT * { ?s ?p ?o }")
    assert status == 200, everything
    assert f"{ORDER}/1" in {s for s, _, _ in _triples(everything)}, everything
    status, doc = _select(server, query)
    assert status == 200, (doc, server.log_text()[-6000:])
    assert _triples(doc) == (_triples(everything) if kept else set()), doc
