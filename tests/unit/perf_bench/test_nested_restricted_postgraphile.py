# Copyright (c) 2026 Kenneth Stott
# Canary: f4cfebba-bc7f-42f5-9ad7-5656cdf0743a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The restricted role's table with PostGraphile in it (maintainer 2026-12-15): PostGraphile's
role may not name the masked column, so a restricted run that names PostGraphile leaves the
column out of every product's forms, as the other benches do."""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import configurations as cf  # noqa: E402
import loadgen  # noqa: E402
import nested_bench as nb  # noqa: E402
import nested_forms as nf  # noqa: E402
import nested_report as nr  # noqa: E402

EVERY = ("provisa", *nf.COMPETITORS)
FARE = {cf.MASKED_COLUMN, nf.cv.camel(cf.MASKED_COLUMN)}


def _args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", action="append")
    parser.add_argument("--parts", nargs="+", default=["lean"])
    return parser.parse_args(list(argv))


def _columns(read: nf.Read) -> Iterator[str]:
    yield from read.columns
    for under in read.under:
        yield from _columns(under)


def test_postgraphile_plays_the_restricted_role() -> None:
    asked = _args(*(a for p in nf.COMPETITORS for a in ("--product", p)), "--parts", "restricted")
    assert nb.competitors_of(asked) == nf.COMPETITORS
    assert "restricted" not in nb.ONLY_WITH


def test_a_restricted_run_with_postgraphile_selects_the_masked_column_on_no_product() -> None:
    how = nb.setup("restricted", EVERY)
    assert how.left_out == (cf.MASKED_COLUMN,)
    assert set(how.forms) == set(nf.FORMS)
    for name, kind in how.forms.items():
        assert cf.MASKED_COLUMN not in set(_columns(kind.read)), name
        for product in how.products:
            query = nf._Speller(product, None).document(kind.read)
            assert not any(f in query for f in FARE), (product, name, query)


def test_the_forms_are_otherwise_the_same() -> None:
    kept = nb.setup("restricted", EVERY).forms["three_levels"]
    whole = nf.FORMS["three_levels"]
    assert kept.read.under[0].columns == tuple(
        c for c in whole.read.under[0].columns if c != cf.MASKED_COLUMN
    )
    assert kept.read.under[0].under == whole.read.under[0].under
    assert (kept.number, kept.sizes, kept.counted) == (whole.number, whole.sizes, whole.counted)


@pytest.mark.parametrize(
    ("name", "products"),
    [
        ("restricted", ("provisa", "hasura", "apollo")),
        ("lean", EVERY),
        ("audited", EVERY),
    ],
)
def test_every_other_run_selects_the_masked_column(name: str, products: tuple[str, ...]) -> None:
    how = nb.setup(name, products)
    assert how.left_out == ()
    assert how.forms == nf.FORMS


class _Stack:
    def url(self, product: str) -> str:
        return f"http://127.0.0.1:1/{product}"

    def quiet(self) -> None:
        raise AssertionError("no request runs out of time here")


def test_the_gate_and_the_timed_requests_send_the_forms_of_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    how = nb.setup("restricted", EVERY)
    zones = tuple(nf.ZoneKey(z, 5_000, 5_000) for z in range(1, 9))
    keys = nf.Keys(zones, 100_000, datetime(2024, 1, 1), 30)
    asked = nf.alone(nf.Cell("zone_trips", 100), keys, "timed", 2)
    bodies: list[dict[str, Any]] = []

    def ask(_stack: Any, _product: str, body: dict[str, Any], *_: Any) -> tuple[dict, int, float]:
        bodies.append(body)
        return {}, 0, 1.0

    monkeypatch.setattr(nb, "ask", ask)
    assert nb.gate_failures(_Stack(), how, asked[0], 1.0)[0] == {}  # type: ignore[arg-type]
    player = nb.Player.__new__(nb.Player)
    player.stack, player.how = _Stack(), how  # type: ignore[assignment]
    for product in how.products:
        player.product = product
        sent = player.sent(asked, nb.VARIABLES)
        bodies += [{"query": s.request.decode()} for s in sent]
    assert len(bodies) == len(how.products) * (1 + len(asked))
    for body in bodies:
        assert not any(f in body["query"] for f in FARE), body


def test_the_restricted_role_s_grants_may_be_given_again() -> None:
    """The statements part brings the governed PostGraphile up after the restricted table did."""
    sql = cf.restricted_sql()
    assert f"rolname = '{cf.RESTRICTED_ROLE}'" in sql
    assert "DROP POLICY IF EXISTS card_only" in sql
    assert sql.index("DROP POLICY IF EXISTS card_only") < sql.index("CREATE POLICY card_only")


def test_the_report_says_the_masked_column_was_left_out() -> None:
    assert nr.left_out_lines({"left_out": [cf.MASKED_COLUMN]}) == [
        f"The column {cf.MASKED_COLUMN} is left out of every product's requests: PostGraphile's "
        "role may not name it.",
        "",
    ]
    assert nr.left_out_lines({"left_out": []}) == []


def test_request_bytes_hold_the_query() -> None:
    # the check above reads the query from the bytes sent
    sent = loadgen.request_bytes("http://127.0.0.1:1/x", {"query": "fareAmount"}, {})
    assert b"fareAmount" in sent
