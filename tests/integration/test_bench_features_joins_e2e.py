# Copyright (c) 2026 Kenneth Stott
# Canary: 7e80decd-4349-46c0-9a4b-432bcd2fd919
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Benchmark features, end to end: joins, the route hint, join replication and the contract's roles
(REQ-1911, REQ-2092). The stack and the checks are bench_features.py's.
"""

# Requirements: REQ-1911, REQ-2092

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from provisa.core.db import STANDARD_ROLE_RIGHTS
from tests.integration.bench_features import (
    JOIN_TRANSPORTS,
    READER,
    TRANSPORTS,
    Stack,
    audit_baseline,
    audit_since,
    check_join,
    check_single,
    described,
    registered_ids,
    run_cell,
    running_stack,
    send,
    specs,
    spellable,
    table_of,
    variant,
)

# The bench's own modules: bench_features puts their folder on the path.
import contract_model as cm
import governance
import replication

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.bench,
    pytest.mark.requires_clickhouse,
    pytest.mark.requires_mongodb,
    pytest.mark.requires_neo4j,
]


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    with running_stack(Path(__file__).stem) as built:
        yield built


# --------------------------------------------------------------------------------------------
# joins, route, join replication
# --------------------------------------------------------------------------------------------


_CROSS = {
    "bench-postgresql": 0.5,
    "bench-clickhouse": 0.25,
    "bench-mongodb": 0.25,
    "bench-neo4j": 0,
}


@pytest.mark.parametrize("transport", JOIN_TRANSPORTS)
@pytest.mark.parametrize("knob", ["joins_same_source", "joins_cross_source"])
def test_joins_answer_pairs_that_join(stack, transport, knob):
    weights = _CROSS if knob == "joins_cross_source" else None
    setup = variant(stack, transport, weights=weights, knobs={knob: 1, "fields": 2})
    assert run_cell(stack, transport, knob, setup) > 0


@pytest.mark.parametrize(
    "transport", [t for t in JOIN_TRANSPORTS if cm.TRANSPORT_LANGUAGE[t] == "sql"]
)
def test_a_join_from_a_row_level_table_filtered_on_its_key_answers(stack, transport):
    """REQ-1915: order_docs is replicated row by row, so a join that starts at it is answered where
    it filters the key. Only SQL starts a join there: GraphQL and Cypher follow the declared
    direction, orders to order_docs."""

    def only_keys(c: dict[str, Any]) -> None:
        for source in c["sources"].values():
            for table in source["tables"]:
                for col in table["columns"]:
                    if col["name"] != "order_id":
                        col.pop("domain", None)

    weights = {
        "bench-postgresql": 0.1,
        "bench-clickhouse": 0,
        "bench-mongodb": 0.9,
        "bench-neo4j": 0,
    }
    knobs = {"joins_cross_source": 1, "fields": 2, "filters": 1}
    setup = variant(stack, transport, weights=weights, knobs=knobs, raw_edit=only_keys)
    read_from = set()
    for spec, query in specs(setup, transport, f"features/row-level-join/{transport}"):
        assert [f[0] for f in spec.filters] == ["order_id"]
        _, rows, _ = send(stack, setup, transport, query, spec.role, "row-level-join")
        check_join(transport, setup, spec, rows, stack.oracle)
        read_from.add(spec.table)
    assert "order_docs" in read_from


@pytest.mark.parametrize("transport", ("data_sql", "graphql", "cypher_http", "pgwire"))
@pytest.mark.parametrize("mode", ["direct", "federated"])
def test_a_route_hint_answers_the_same_rows_and_is_the_route_taken(stack, transport, mode):
    def route(c: dict[str, Any]) -> None:
        c["knobs"]["route"]["bench-postgresql"] = {
            "mode": mode,
            "federated_probability": 1.0 if mode == "federated" else 0.0,
        }

    setup = variant(stack, transport, knobs={"fields": 2}, raw_edit=route)
    baseline = audit_baseline(stack)
    sent_as: set[str] = set()
    read: set[str] = set()
    sent = run_cell(stack, transport, f"route:{mode}", setup, sent_as=sent_as, read=read)
    assert sent > 0
    ids = registered_ids(stack, setup)
    rows = audit_since(
        stack, baseline, sent, transport, roles=sent_as, table_ids=[ids[t] for t in read]
    )
    routes = {r["route"] for r in rows if r["status_code"] < 400}
    assert routes == {"engine" if mode == "federated" else "direct"}, described(stack, rows)


@pytest.mark.parametrize("transport", JOIN_TRANSPORTS)
def test_join_replication_answers_the_same_pairs(stack, transport):
    def replicated(c: dict[str, Any]) -> None:
        # both ends of every cross-source join read from replicas, and only such joins drawn
        for sid in ("bench-postgresql", "bench-clickhouse", "bench-mongodb"):
            c["sources"][sid]["replication"] = {"setting": "replica", "ttl_seconds": 600}
        c["knobs"]["join_replication"] = {"probability": 1, "weights": {"both_replica": 1.0}}

    setup = variant(
        stack,
        transport,
        weights=_CROSS,
        knobs={"joins_cross_source": 1, "fields": 2},
        raw_edit=replicated,
    )
    with httpx.Client(
        base_url=stack.server.base_url, timeout=600, headers={"X-Provisa-Role": stack.ep.role}
    ) as client:
        with replication.AdminReplication(client, stack.ep.role).applied(setup, stack.resolved):
            # a replica is built when the model declares it; a read before then is answered that
            # it is still being built (REQ-1915), so the cell waits for the builds
            deadline = time.monotonic() + 600
            while True:
                try:
                    sent = run_cell(stack, transport, "join_replication", setup)
                    break
                except Exception as exc:  # noqa: BLE001 - re-raised unless it is the build wait
                    text = str(getattr(getattr(exc, "response", None), "text", "")) + str(exc)
                    if "being built" not in text or time.monotonic() > deadline:
                        raise
                    time.sleep(5)
            assert sent > 0


# --------------------------------------------------------------------------------------------
# deployment.roles
# --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def reader(stack) -> str:
    """The second contract role: a child of org_admin, so it reads what org_admin reads."""
    with httpx.Client(base_url=stack.server.base_url, timeout=60) as client:
        gov = governance.AdminGovernance(client, stack.ep.role)
        top = gov._roles()["org_admin"]  # noqa: SLF001 - the bench's own admin client
        gov._mutate(  # noqa: SLF001
            "createRole",
            "$input: RoleInput!",
            "input: $input",
            {
                "input": {
                    "id": READER,
                    "description": "The features test's second reader.",
                    "capabilities": sorted(STANDARD_ROLE_RIGHTS["org_admin"]),
                    "domainAccess": list(top["domainAccess"]),
                    "parents": ["org_admin"],
                }
            },
        )
    return READER


@pytest.mark.parametrize("transport", TRANSPORTS)
def test_each_role_answers_and_the_audit_log_names_it(stack, reader, transport):
    def roles(c: dict[str, Any]) -> None:
        c["deployment"]["roles"] = [
            {"role": "org_admin", "weight": 0.5},
            {"role": reader, "weight": 0.5},
        ]

    setup = variant(stack, transport, knobs={"fields": 2}, raw_edit=roles)
    baseline = audit_baseline(stack)
    sent_roles = []
    read: set[str] = set()
    for spec, query in specs(setup, transport, f"features/roles/{transport}", n=6):
        if not spellable(query, transport):
            continue
        assert spec.role in ("org_admin", reader)
        columns, rows, _ = send(stack, setup, transport, query, spec.role, "deployment.roles")
        check_single(transport, table_of(setup, spec), spec, columns, rows, stack.oracle)
        sent_roles.append(spec.role)
        read.add(spec.table)
    assert set(sent_roles) == {"org_admin", reader}, sent_roles
    ids = registered_ids(stack, setup)
    audited = audit_since(
        stack,
        baseline,
        len(sent_roles),
        transport,
        roles=sent_roles,
        table_ids=[ids[t] for t in read],
    )
    recorded = {r["role_id"] for r in audited}
    assert {"org_admin", reader} <= recorded, described(stack, audited)
