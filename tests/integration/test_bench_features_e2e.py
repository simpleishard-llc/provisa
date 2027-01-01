# Copyright (c) 2026 Kenneth Stott
# Canary: b74132fc-2225-4ddf-8d8c-9a77944b4cac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every benchmark feature, end to end, answering correctly before any measurement (REQ-1911,
REQ-2092): here the request shapes, the sources and tables, the cache and the load modes;
test_bench_features_joins_e2e.py and test_bench_features_governance_e2e.py hold the rest. The
stack and the checks are bench_features.py's.
"""

# Requirements: REQ-1911, REQ-2092

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.integration.bench_features import (
    ROW_LEVEL_SOURCES,
    SOURCES,
    TRANSPORTS,
    Stack,
    check_single,
    key_map,
    projected,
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
import optimistic_load as ol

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
# fields, filters, rows; source_weights and tables.weight
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize(
    "shape",
    [
        {"fields": 1},
        {"fields": 3},
        {"filters": 1},
        {"filters": 2, "fields": 2},
        {"rows": 1},
        {"rows": 25},
    ],
    ids=["fields1", "fields3", "filters1", "filters2", "rows1", "rows25"],
)
def test_fields_filters_rows_answer_the_expected_rows(stack, transport, shape):
    cell = "+".join(f"{k}{v}" for k, v in shape.items())
    setup = variant(stack, transport, knobs=shape)
    assert run_cell(stack, transport, cell, setup) > 0


@pytest.mark.parametrize("transport", TRANSPORTS)
def test_each_source_answers_over_each_transport_that_spells_it(stack, transport):
    """source_weights: each source alone. A source whose table the transport's language has no
    spelling for is not sent (the contract refuses that combination); every other one answers."""
    lang = cm.TRANSPORT_LANGUAGE[transport]
    spelled = [
        sid
        for sid, src in stack.bound.sources.items()
        if any(t.has(lang) and t.weight > 0 for t in src.tables)
    ]
    assert spelled, f"{transport} spells no source's table"
    for source in spelled:
        weights = {s: 1.0 if s == source else 0.0 for s in SOURCES}
        setup = variant(stack, transport, weights=weights, knobs={"fields": 2, "filters": 1})
        assert run_cell(stack, transport, f"source:{source}", setup) > 0, source


def _filtered_on_customer_only(source: str) -> Callable[[dict[str, Any]], None]:
    def edit(c: dict[str, Any]) -> None:
        for t in c["sources"][source]["tables"]:
            for col in t["columns"]:
                col.pop("domain", None)
                if col["name"] == "customer_id":
                    col["domain"] = {"kind": "int_range", "min": 1, "max": 250000}

    return edit


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("source", ROW_LEVEL_SOURCES)
def test_a_non_key_filter_on_a_row_level_table_is_refused_by_name(stack, source, transport):
    """REQ-1915: order_docs and bench_order_node are replicated row by row, and MongoDB and Neo4j
    have no direct driver to apply a filter on a column other than the key, so such a read is
    refused with the reason, on every transport that spells the table -- never answered from the
    rows replicated so far."""
    (table,) = stack.bound.sources[source].tables
    if not table.has(cm.TRANSPORT_LANGUAGE[transport]):
        return  # the contract sends nothing there (test_each_source_...)
    weights = {s: 1.0 if s == source else 0.0 for s in SOURCES}
    setup = variant(
        stack,
        transport,
        weights=weights,
        knobs={"filters": 1},
        raw_edit=_filtered_on_customer_only(source),
    )
    sent = 0
    for spec, query in specs(setup, transport, f"features/row-level-refusal/{transport}"):
        assert [f[0] for f in spec.filters] == ["customer_id"]
        # each transport reports it in its own error type; the message is the same everywhere
        refusal = f"'{table.name}'.* cannot apply this filter itself"
        with pytest.raises(Exception, match=refusal):
            send(stack, setup, transport, query, spec.role, "row-level-refusal")
        sent += 1
    assert sent > 0


@pytest.mark.parametrize("transport", TRANSPORTS)
def test_each_table_answers_by_its_weight(stack, transport):
    """tables.weight: order_items (weight 0 in the contract) read alone, its weight 1."""

    def only_items(c: dict[str, Any]) -> None:
        for t in c["sources"]["bench-postgresql"]["tables"]:
            t["weight"] = 1.0 if t["table"] == "order_items" else 0.0

    setup = variant(stack, transport, knobs={"fields": 2}, raw_edit=only_items)
    for spec, _ in specs(setup, transport, f"features/tables/{transport}"):
        assert spec.table == "order_items"
    assert run_cell(stack, transport, "tables.weight:order_items", setup) > 0


# --------------------------------------------------------------------------------------------
# cache, cache_repetition
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "transport",
    [t for t in TRANSPORTS if ol.TRANSPORTS[t][1] is not None and t not in ("rest", "jsonapi")],
)
def test_a_cached_request_answers_the_same_rows_again(stack, transport):
    def cached(c: dict[str, Any]) -> None:
        c["knobs"]["cache"] = {"probability": 1.0}

    setup = variant(
        stack, transport, knobs={"fields": 2, "filters": 1, "cache_repetition": 1}, raw_edit=cached
    )
    for spec, query in specs(setup, transport, f"features/cache/{transport}", n=2):
        if not spellable(query, transport):
            continue
        assert spec.cached
        role = spec.role
        first = send(stack, setup, transport, query, role, "cache:first")
        again = send(stack, setup, transport, query, role, "cache:again")
        table = table_of(setup, spec)
        check_single(transport, table, spec, first[0], first[1], stack.oracle)
        keys = key_map(table)
        assert Counter(projected(r, keys, spec.columns) for r in again[1]) == Counter(
            projected(r, keys, spec.columns) for r in first[1]
        )
        if again[2] is not None:  # the transport says whether it was a hit
            assert again[2] is True, f"{transport}: the repeat was not served from the cache"


# --------------------------------------------------------------------------------------------
# load.mode
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["closed_loop", "open_loop"])
@pytest.mark.parametrize("transport", ("data_sql", "graphql"))
def test_load_mode_runs_a_step_with_no_failed_request(stack, transport, mode):
    def load(c: dict[str, Any]) -> None:
        c["load"]["mode"] = mode
        if mode == "open_loop":
            # one step: the offered rate over this many connections (contract_parse)
            c["load"]["connections"] = c["load"].pop("steps")[0]
            c["load"]["rate_per_s"] = 20

    setup = variant(stack, transport, knobs={"fields": 2, "filters": 1}, raw_edit=load)
    ep = ol.Endpoints(**{**stack.ep.__dict__, "setup": setup})
    step = ol.run_step(transport, ep, 2, 3.0, 2, None)
    stack.latency.append({"cell": f"load.mode:{mode}", "transport": transport, "step": step})
    assert "error" not in step, step
    assert step["errors"] == 0, step.get("first_error")
    assert step["requests"] > 0, step
