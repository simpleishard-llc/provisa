"""Probe, removed before landing: the test as it was and as it is, where the warm-up is long."""

import time

import pytest

from tests.unit import test_http_sql_adapter as adapter
from tests.unit.test_http_graphql_adapter import _launched, _until, postgres  # noqa: F401


@pytest.fixture(scope="module")
def slow(postgres):  # noqa: F811
    with _launched(
        postgres,
        "provisa_kept_sql_slow",
        setup=adapter._SETUP,
        tables=adapter._TABLES,
        app="tests.probe_slow_main:app",
    ) as boot:
        yield boot


@pytest.mark.parametrize("within", ["as it was", "as it is"])
def test_slow(slow, monkeypatch, within):
    began = time.monotonic()
    if within == "as it was":
        monkeypatch.setattr(adapter, "_until", lambda holds, within_s=20: _until(holds))
    try:
        adapter.test_the_check_of_the_sources_column_types_is_no_requests_statement(slow)
    finally:
        print("PROBE TOOK", within, round(time.monotonic() - began, 1))
        said = [x[:300] for x in slow.log_text().splitlines() if "warm-up of" in x]
        print("PROBE WARM", *said[-4:], sep="\n  ")
