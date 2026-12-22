# Copyright (c) 2026 Kenneth Stott
# Canary: f4b27152-a89c-49b2-82cf-1f68b890c4a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What a feature adds to a request and what governance costs (REQ-2403, amended 2026-12-11): the
subtraction, what it refuses, the drift, and the tables; and the checks that a feature is on."""

# Requirements: REQ-2403

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import feature_cost as fcost  # noqa: E402
import mixed_workload as mw  # noqa: E402

CELLS = (mw.Cell("flat", 1), mw.Cell("join", 1_000))


def _run(
    product: str,
    configuration: str,
    cpu: float,
    p50: float,
    role: str = fcost.UNRESTRICTED,
    **over: Any,
) -> dict[str, Any]:
    """A run whose every figure follows from its CPU and p50: the mix doubles the p50 alone, the
    second cell costs ten times the first."""
    cells = {
        mw.cell_key(cell): {
            "mixed": {"n": 5, "p50_ms": 2 * p50 * scale, "p99_ms": 9.0},
            "alone": {
                "n": 5,
                "p50_ms": p50 * scale,
                "p99_ms": 9.0,
                "cpu_ms_per_request": cpu * scale,
            },
        }
        for cell, scale in zip(CELLS, (1, 10), strict=True)
    }
    return (
        {
            "product": product,
            "configuration": configuration,
            "role": role,
            "requests": 10,
            "errors": 0,
            "alone_errors": 0,
            "cpu_ms_per_request": cpu,
            "interference": {"small_p50_alone_ms": p50, "small_p50_mixed_ms": 2 * p50},
            "cells": cells,
        }
        | cc.report_fields(product)
        | over
    )


def _matrix(product: str, added_cpu: dict[str, float], drift: float = 0.25) -> list[dict[str, Any]]:
    """Every run of ``product``'s matrix: lean at 4 ms CPU and 8 ms p50, each configuration that
    much more CPU and half as much more p50."""
    runs = []
    for conf in cf.matrix(product):
        extra = drift if conf.name == cf.LEAN_AGAIN else added_cpu.get(conf.name, 0.0)
        runs.append(_run(product, conf.name, 4.0 + extra, 8.0 + extra / 2))
        if conf.governed:
            extra = added_cpu["restricted"]
            runs.append(
                _run(product, conf.name, 4.0 + extra, 8.0 + extra / 2, role=fcost.RESTRICTED)
            )
    return runs


PROVISA_ADDED = {
    "query_log": 1.0,
    "otel": 2.0,
    "materialized_view": 0.5,
    "load_window": 0.75,
    "observed": 3.5,
    "restricted": 0.75,
}


def _cost(rows: list[dict[str, Any]], product: str, feature: str) -> dict[str, Any]:
    found = [r for r in rows if (r["product"], r["feature"]) == (product, feature)]
    assert len(found) == 1
    return found[0]


# --------------------------------------------------------------------------------------------
# One run less another
# --------------------------------------------------------------------------------------------


def test_the_added_cost_is_the_difference_per_request_and_per_cell() -> None:
    got = fcost.added(_run("provisa", "otel", 6.0, 9.0), _run("provisa", "lean", 4.0, 8.0))
    assert (got["cpu_ms"], got["p50_ms"], got["p50_mixed_ms"]) == (2.0, 1.0, 2.0)
    assert got["cells"] == {
        mw.cell_key(CELLS[0]): {"cpu_ms": 2.0, "p50_ms": 1.0, "p50_mixed_ms": 2.0},
        mw.cell_key(CELLS[1]): {"cpu_ms": 20.0, "p50_ms": 10.0, "p50_mixed_ms": 20.0},
    }


def test_a_run_that_is_cheaper_than_its_base_is_reported_as_negative() -> None:
    got = fcost.added(_run("provisa", "otel", 3.5, 7.0), _run("provisa", "lean", 4.0, 8.0))
    assert (got["cpu_ms"], got["p50_ms"]) == (-0.5, -1.0)


def test_a_cost_over_another_product_is_refused() -> None:
    with pytest.raises(ValueError, match="hasura"):
        fcost.added(_run("hasura", "lean", 1.0, 1.0), _run("provisa", "lean", 1.0, 1.0))


@pytest.mark.parametrize("field", ("errors", "alone_errors"))
@pytest.mark.parametrize("failing", (0, 1))
def test_a_run_with_failed_requests_has_no_cost(field: str, failing: int) -> None:
    runs = [_run("provisa", "otel", 2.0, 2.0), _run("provisa", "lean", 1.0, 1.0)]
    runs[failing][field] = 3
    with pytest.raises(ValueError, match="3 requests failed"):
        fcost.added(*runs)


def test_runs_of_another_sequence_have_no_cost() -> None:
    lean = _run("provisa", "lean", 1.0, 1.0)
    with pytest.raises(ValueError, match="same sequence"):
        fcost.added(_run("provisa", "otel", 2.0, 2.0, requests=11), lean)
    fewer = _run("provisa", "otel", 2.0, 2.0)
    fewer["cells"].popitem()
    with pytest.raises(ValueError, match="same sequence"):
        fcost.added(fewer, lean)


# --------------------------------------------------------------------------------------------
# The costs of a whole run
# --------------------------------------------------------------------------------------------


def test_each_feature_is_costed_over_lean_and_a_load_window_over_its_view() -> None:
    rows = fcost.costs(_matrix("provisa", PROVISA_ADDED))
    for feature in ("query_log", "otel", "materialized_view", "observed"):
        row = _cost(rows, "provisa", feature)
        assert row["over"] == "lean"
        assert row["added"]["cpu_ms"] == PROVISA_ADDED[feature]
        assert row["added"]["p50_ms"] == PROVISA_ADDED[feature] / 2
    window = _cost(rows, "provisa", "load_window")
    assert (window["over"], window["added"]["cpu_ms"]) == ("materialized_view", 0.25)


def test_governance_costs_the_restricted_run_less_the_unrestricted_one() -> None:
    rows = fcost.costs(_matrix("hasura", {"restricted": 1.5, "governance": 0.5}))
    row = _cost(rows, "hasura", "governance")
    assert row["over"] == "unrestricted"
    assert row["added"]["cpu_ms"] == 1.0
    assert row["added"]["p50_ms"] == 0.5


def test_a_cost_no_larger_than_the_drift_is_marked() -> None:
    rows = fcost.costs(_matrix("provisa", PROVISA_ADDED | {"otel": -0.25}, drift=0.5))
    assert _cost(rows, "provisa", "drift")["added"]["cpu_ms"] == 0.5
    assert _cost(rows, "provisa", "query_log")["within_drift"]["cpu_ms"] is False
    assert _cost(rows, "provisa", "materialized_view")["within_drift"]["cpu_ms"] is True
    assert _cost(rows, "provisa", "otel")["within_drift"]["cpu_ms"] is True


def test_a_feature_a_candidate_does_not_have_is_na_with_its_reason() -> None:
    rows = fcost.costs(_matrix("hasura", {"restricted": 1.0}))
    otel = _cost(rows, "hasura", "otel")
    assert otel["status"] == "NA" and "Community Edition" in otel["reason"]
    assert "added" not in otel
    assert _cost(rows, "hasura", "replica")["status"] == "NA"


def test_a_missing_run_is_an_error_not_a_gap() -> None:
    runs = [r for r in _matrix("provisa", PROVISA_ADDED) if r["configuration"] != "otel"]
    with pytest.raises(KeyError, match="otel"):
        fcost.costs(runs)


def test_two_runs_of_one_configuration_are_refused() -> None:
    runs = _matrix("provisa", PROVISA_ADDED)
    with pytest.raises(ValueError, match="two runs"):
        fcost.costs([*runs, runs[0]])


def test_the_tables_name_every_configuration_role_and_reason() -> None:
    runs = [
        r
        for p in cc.PRODUCTS
        for r in _matrix(p, PROVISA_ADDED if p == "provisa" else {"restricted": 1.0})
    ]
    text = fcost.tables({"runs": runs, "costs": fcost.costs(runs), "not_run": cf.NOT_RUN})
    provisa = f"| {cc.LABEL['provisa']} "
    assert f"{provisa}| governance | restricted | 4.75 |" in text
    assert f"{provisa}| otel | lean | +2.00 | +1.00 | +2.00 |" in text
    assert f"{provisa}| replica | lean | +0.00 ~ |" in text
    assert f"| {cc.LABEL['hasura']} | otel | - | NA | NA | NA |" in text
    assert "Enterprise" in text and "residency" in text


# --------------------------------------------------------------------------------------------
# Is a feature on
# --------------------------------------------------------------------------------------------


def test_a_feature_that_is_off_must_record_nothing() -> None:
    assert fcost.evidence_failure("otel", on=False, recorded=0, probes=5) is None
    assert "is off and recorded 2" in str(fcost.evidence_failure("otel", False, 2, 5))


def test_a_query_log_must_hold_every_probe_and_an_export_batches_them() -> None:
    assert fcost.evidence_failure("query_log", True, 5, 5) is None
    assert "recorded 4 of 5" in str(fcost.evidence_failure("query_log", True, 4, 5))
    assert fcost.evidence_failure("otel", True, 1, 5) is None
    assert "recorded nothing" in str(fcost.evidence_failure("otel", True, 0, 5))


def _answers(short: bool = False) -> Callable[[str], list[dict[str, Any]]]:
    def rows(sql: str) -> list[dict[str, Any]]:
        n = int(sql.partition("LIMIT ")[2].split(")")[0]) - short
        fare = None if "NULL AS fare_amount" in sql else 5
        every = {c: 1 for form in mw.mix_forms(1, (1,)).values() for c in form.columns}
        return [every | {"trip_id": i, "fare_amount": fare} for i in range(n)]

    return rows


def test_the_expected_rows_are_read_per_role_with_the_mask_where_it_reads_null() -> None:
    columns = cf.governed_columns("provisa")
    forms = mw.mix_forms(1, (1, 10), columns)
    open_rows = fcost.right_rows(_answers(), "provisa", forms, 1, columns, restricted=False)
    masked = fcost.right_rows(_answers(), "provisa", forms, 1, columns, restricted=True)
    assert set(open_rows) == {f.id for f in forms.values()}
    assert open_rows != masked
    flat = forms[mw.Cell("flat", 10)].id
    assert sum(masked[flat]["provisa"].values()) == 10


def test_too_few_rows_to_read_stops_the_run() -> None:
    forms = mw.mix_forms(1, (10,))
    with pytest.raises(RuntimeError, match="9 rows to read, not 10"):
        fcost.right_rows(_answers(short=True), "hasura", forms, 1, cv.TRIP_FORM_COLUMNS, False)


# --------------------------------------------------------------------------------------------
# Both roles start alike
# --------------------------------------------------------------------------------------------


class _Stack:
    """A stack that records what is done to it, in order."""

    def __init__(self) -> None:
        self.did: list[str] = []
        self.plan = cs.CpuPlan((0,), (1,), (2,), (3,), (0,))
        self.rows = _answers()

    def url(self, product: str) -> str:
        return f"http://{product}"

    def restart(self, product: str) -> None:
        self.did.append("restart")


@pytest.mark.parametrize(
    ("name", "did"),
    (
        ("lean", ["unrestricted"]),
        ("governance", ["restart", "unrestricted", "restart", "restricted"]),
    ),
)
def test_each_role_is_measured_on_a_process_started_for_it(
    name: str, did: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = _Stack()

    def measure(product: str, *_: Any, headers: dict[str, str], **__: Any) -> dict[str, Any]:
        restricted = headers == cf.role_headers(product, restricted=True)
        stack.did.append("restricted" if restricted else "unrestricted")
        return {"product": product}

    monkeypatch.setattr(mw, "measure_mix", measure)
    monkeypatch.setattr(fcost, "show_features", lambda *_: {})
    args = argparse.Namespace(
        mix_buckets=[1], mix_seed=1, mix_concurrency=1, mix_requests=5, settle_s=0.0
    )
    runs = fcost.measure_configuration(
        cast(Any, stack), cf.configuration("provisa", name), args, 1, lambda _: None
    )
    assert stack.did == did
    assert [r["role"] for r in runs] == [d for d in did if d != "restart"]
