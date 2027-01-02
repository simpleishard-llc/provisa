# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2b7e14-60ca-4f58-8b31-d7e5a04c16f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``GET /admin/usage/export`` on a running server (REQ-1174): what it holds, who may take it, and
what it refuses rather than answer short."""

# Requirements: REQ-1174

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from provisa.core.schema_org import query_audit_log
from tests.unit.test_http_graphql_adapter import (  # noqa: F401  (postgres: a fixture)
    Answer,
    _connect,
    _launched,
    _send,
    _set,
    postgres,
)

_DAY = "2026-01-05"
_USERS = ("ann", "bob", "cyd", "dee", "eve")


def _role(name: str, *capabilities: str) -> dict:
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": ["query_development", *capabilities],
        "domain_access": ["*"],
    }


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    """``billing`` holds the right and reads the whole table, ``partial`` all but one column of the
    export, ``keyless`` all but the row key, which the export has not,
    ``curious`` is granted the columns and not the right. None holds full results. The table's columns are
    granted once the first launch has seeded it, and read by the second."""
    roles = [
        _role("billing", "observability"),
        _role("partial", "observability"),
        _role("keyless", "observability"),
        _role("curious"),
    ]
    with _launched(postgres, "provisa_usage_export", roles=roles, rls_rules=[]) as boot:
        engine = sa.create_engine(boot.url, poolclass=sa.pool.NullPool)
        with engine.begin() as conn:
            conn.execute(sa.text("SET LOCAL search_path TO org_default"))
            hidden = {"billing": "", "curious": "", "partial": "user_name", "keyless": "id"}
            for role, column in hidden.items():
                conn.execute(
                    sa.text(
                        "UPDATE table_columns SET visible_to = visible_to || CAST(:role AS jsonb) "
                        "WHERE column_name <> :column AND table_id = (SELECT id "
                        "FROM registered_tables WHERE table_name = 'usage_by_principal')"
                    ),
                    {"role": json.dumps([role]), "column": column},
                )
            days = [(user, day) for user in _USERS for day in (4, 5, 6)]
            for user, day in [*days, ("+15550100", 8), ("ann", 8)]:
                conn.execute(
                    query_audit_log.insert().values(
                        user_id=user,
                        role_id="analyst",
                        query_hash="h",
                        table_ids=[],
                        table_names=[],
                        source="pgwire",
                        status_code=200,
                        duration_ms=1,
                        region="default",
                        row_count=3,
                        bytes_sent=100 * day,
                        logged_at=datetime(2026, 1, day, 12, tzinfo=timezone.utc),
                    )
                )
        engine.dispose()
        boot.stop()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot


def _export(boot, role: str, first: str = _DAY, last: str = _DAY) -> Answer:
    with _connect(boot) as sock:
        path = f"/admin/usage/export?from={first}&to={last}"
        return _send(sock, "GET", path, b"", {"X-Provisa-Role": role})


def _lines(answer: Answer) -> list[dict[str, str]]:
    assert answer.status == 200, answer
    assert dict(answer.headers)["content-type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(answer.body.decode())))


def test_the_export_is_the_periods_usage_both_days_included(server):
    lines = _lines(_export(server, "billing"))
    assert sorted(line["user_id"] for line in lines) == list(_USERS)
    assert {(r["day"], r["source"], r["query_count"], r["row_count"]) for r in lines} == {
        (_DAY, "pgwire", "1", "3")
    }
    assert {line["bytes_sent"] for line in lines} == {"500"}
    days = [line["day"] for line in _lines(_export(server, "billing", "2026-01-04", _DAY))]
    assert sorted(days) == ["2026-01-04"] * 5 + [_DAY] * 5


def test_an_export_the_roles_row_limit_would_cut_is_refused(server):
    _set(server, limits__default_row_limit=4)
    try:
        refused = _export(server, "billing")
        said = json.loads(refused.body)
        assert (refused.status, said["code"]) == (409, "usage.cut"), refused
        assert said["params"] == {"lines": 5, "limit": 4}
        _set(server, limits__default_row_limit=5)
        assert len(_lines(_export(server, "billing"))) == 5
    finally:
        _set(server, limits__default_row_limit=100)


def test_it_is_refused_while_the_query_log_is_off(server):
    _set(server, audit__query_log=False)
    try:
        refused = _export(server, "billing")
    finally:
        _set(server, audit__query_log=True)
    assert (refused.status, json.loads(refused.body)["code"]) == (409, "query.audit_log_off")


def test_a_role_that_reads_part_of_the_table_takes_none_of_it(server):
    refused = _export(server, "partial")
    assert (refused.status, json.loads(refused.body)["code"]) == (403, "usage.not_readable")


def test_a_role_that_reads_no_row_key_takes_the_whole_export(server):
    lines = _lines(_export(server, "keyless"))
    assert [line["user_id"] for line in lines] == list(_USERS)


def test_a_text_a_spreadsheet_would_run_is_exported_as_text(server):
    lines = _lines(_export(server, "billing", "2026-01-08", "2026-01-08"))
    assert {(line["user_id"], line["bytes_sent"]) for line in lines} == {
        ("'+15550100", "800"),
        ("ann", "800"),
    }


def test_the_columns_alone_are_not_the_right_to_export_them(server):
    assert _export(server, "curious").status == 403
