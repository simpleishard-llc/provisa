# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6a9c21-8d47-4e0b-b5a2-7c1e9d04f6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1159, REQ-1679: a pgwire read is given a kept plan only when the plan is one its
role's callers share. A statement that composes a registered command holds the rows the command
gave its caller as it was prepared, and no text of it says whose they are: each caller, and each
request of one caller, is answered with its own, on one worker and on two."""

# Requirements: REQ-2404, REQ-1159, REQ-1679

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PASSWORD,
    _launched,
    _signed_in,
    _state,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_sql_adapter import _SETUP, _TABLES, _role, _rule
from tests.unit.test_http_sql_cached_reads import _COMMANDS

#: The rows of ``listed()``, which a test changes between two requests.
_LISTED = {
    "name": "listed",
    "function_name": "listed",
    "arguments": [],
    "binding": {"callable": "tests.kept_reads_commands:listed"},
    "output_columns": [
        {"name": "id", "type": "integer"},
        {"name": "owner", "type": "text"},
    ],
}

_CALLS = {
    **{name: sql for name, (sql, _command) in _COMMANDS.items()},
    "a command beside its source's table": (
        "SELECT p.id FROM sales.parcels p WHERE p.id IN (SELECT b.id FROM badges() b) ORDER BY p.id"
    ),
}

#: A read of the source's table beside a command whose rows change.
_BESIDE_LISTED = (
    "SELECT p.id FROM sales.parcels p WHERE p.id IN (SELECT l.id FROM listed() l) ORDER BY p.id"
)


@contextmanager
def _of_callers(postgres, database: str, workers: int, listed: Path) -> Iterator[WorkerBoot]:  # noqa: F811
    """A server whose callers sign in over pgwire, and whose commands' rows are the caller's own."""
    given = {
        "description": "Test command.",
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "python",
        "source_id": "",
        "returns": "",
        "visible_to": ["owner"],
    }
    whose = "owner = current_setting('provisa.user_id')"
    commands = [command for _sql, command in _COMMANDS.values()] + [_LISTED]
    with _launched(
        postgres,
        database,
        setup=_SETUP,
        tables=_TABLES,
        auth={**_AUTH, "default_role": "owner"},
        env={
            "PROVISA_CONFIG_RELOAD_INTERVAL": "600",
            "PROVISA_COMMANDS_ALLOW_HOST_CODE": "true",  # REQ-2134: the commands are Python's
            "KEPT_READS_LISTED": str(listed),
        },
        workers=workers,
        roles=[_role("owner", capabilities=["query_development", "command_execution"])],
        rls_rules=[
            _rule("owner", whose),
            *(
                {
                    "description": "Test rule.",
                    "action_name": name,
                    "role_id": "owner",
                    "filter": whose,
                }
                for name in ("badges", "listed")
            ),
        ],
        functions=[{**given, **command} for command in commands],
    ) as boot:
        for name in ("alice", "bob"):
            _signed_in(boot, name, "owner")
        yield boot


def _listed(path: Path, ids: list[int]) -> None:
    path.write_text(json.dumps([{"id": n, "owner": "alice"} for n in ids]))


@pytest.fixture(scope="module")
def listed(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("listed") / "rows.json"
    _listed(path, [1])
    return path


@pytest.fixture(scope="module")
def secured(postgres, listed):  # noqa: F811
    with _of_callers(postgres, "provisa_pgwire_callers", 1, listed) as boot:
        yield boot


@pytest.fixture(scope="module")
def secured_pair(postgres, listed):  # noqa: F811
    """The same, by two workers."""
    with _of_callers(postgres, "provisa_pgwire_callers_pair", 2, listed) as boot:
        yield boot


@contextmanager
def _connections(boot: WorkerBoot, name: str, count: int) -> Iterator[list[Any]]:
    """``count`` pgwire connections of ``name``, acting as the role ``owner``."""
    with ExitStack() as held:
        yield [
            held.enter_context(
                psycopg.connect(
                    host="127.0.0.1",
                    port=boot.ports["pgwire"],
                    user=name,
                    password=_PASSWORD,
                    dbname="provisa",
                    options="-c provisa.role=owner",
                    autocommit=True,
                    connect_timeout=30,
                )
            )
            for _ in range(count)
        ]


def _ids(conn: Any, sql: str, prepare: bool | None = None) -> list[int]:
    return [row[0] for row in conn.execute(sql, prepare=prepare).fetchall()]


#: Connections of each caller: on two workers, enough that both callers are on each.
_EACH = 6


@pytest.mark.parametrize("name", _CALLS)
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_one_callers_command_rows_are_never_anothers_over_pgwire(request, workers, name):
    boot = request.getfixturevalue(workers)
    sql = _CALLS[name]
    owners = {"alice": [1, 3], "bob": [2]}
    with ExitStack() as held:
        conns = {who: held.enter_context(_connections(boot, who, _EACH)) for who in owners}
        for _ in range(3):
            for who, ids in owners.items():
                for conn in conns[who]:
                    assert (who, _ids(conn, sql)) == (who, ids)


@pytest.mark.parametrize("prepare", [None, True], ids=["", "prepared"])
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_a_callers_repeat_after_the_command_rows_changed_is_answered_anew(
    request, workers, listed, prepare
):
    boot = request.getfixturevalue(workers)
    with _connections(boot, "alice", _EACH) as conns:
        try:
            _listed(listed, [1])
            for _ in range(2):
                for conn in conns:
                    assert _ids(conn, _BESIDE_LISTED, prepare) == [1]
            _listed(listed, [1, 3])
            for conn in conns:
                assert _ids(conn, _BESIDE_LISTED, prepare) == [1, 3]
        finally:
            _listed(listed, [1])


def test_a_statement_composing_a_command_is_never_served_a_kept_plan(secured):
    """And a plain read of the same source on the same server is: kept plans are in force."""
    with _connections(secured, "alice", 1) as (conn,):
        for sql in (*_CALLS.values(), _BESIDE_LISTED):
            for _ in range(3):
                before = _state(secured)["pgwire_served"]
                conn.execute(sql).fetchall()
                assert _state(secured)["pgwire_served"] == before, sql
        plain = "SELECT p.id FROM sales.parcels p WHERE p.id < 3 ORDER BY p.id"
        for _ in range(5):
            before = _state(secured)["pgwire_served"]
            assert _ids(conn, plain) == [1, 2]
            if _state(secured)["pgwire_served"] > before:
                return
    raise AssertionError("no plain read was served from its kept plan")
