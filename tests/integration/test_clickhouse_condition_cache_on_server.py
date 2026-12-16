# Copyright (c) 2026 Kenneth Stott
# Canary: 3ed89fb3-65f6-44a4-96fd-34022fa08ac5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A filter with a lambda keeps its rows on a ClickHouse server, whatever filter was asked before it
(REQ-913, REQ-986): over each protocol the engine speaks, the source driver's, and DuckDB's read of
ClickHouse over HTTP. A server before 25.3 has no query condition cache and refuses its setting's
name over HTTP; it is asked the same."""

# Requirements: REQ-913, REQ-986

from __future__ import annotations

import os
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import quote

import clickhouse_connect
import pytest

from provisa.executor.drivers.clickhouse import ClickHouseDriver
from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS, ClickHouseFederationRuntime
from provisa.transpiler.bind_style import BindStyle, BoundStatement
from tests.bound_statements import bound, duck
from tests.quantified import clickhouse_ddl

pytestmark = [pytest.mark.integration]

_HOST = os.environ.get("CLICKHOUSE_HOST", "localhost")
_USER = os.environ.get("CLICKHOUSE_USER", "default")
_FUNCTIONS = ("gcd", "lcm")


def _asked(function: str, style: BindStyle = TYPED_PARAMETERS) -> BoundStatement:
    """A filter with ``function``, gcd or lcm, of a computed value, which is written with a lambda
    that holds it. The two differ in the lambda's body alone; of ``quantified_t`` gcd keeps no row
    and lcm two."""
    return bound(
        f"SELECT id FROM quantified_t WHERE {function}(n + id, id) > 5 ORDER BY id",
        style=style,
        dialect="clickhouse",
    )


def _password() -> str:
    return os.environ.get("CLICKHOUSE_PASSWORD", "")


def _seed(port: int, *more: str) -> None:
    client = clickhouse_connect.get_client(
        host=_HOST, port=port, username=_USER, password=_password()
    )
    with closing(client):
        for statement in (*clickhouse_ddl(), *more):
            client.command(statement)


def _engine_answers(service: str) -> dict[str, list[list[tuple]]]:
    """What the engine answers the two filters over each protocol, each asked of its own table."""
    ports = {
        "clickhouse": os.environ[f"{service}_PORT"],
        "clickhouse+native": os.environ[f"{service}_NATIVE_PORT"],
    }
    answers = {}
    at = f"{quote(_USER, safe='')}:{quote(_password(), safe='')}@{_HOST}"
    for scheme, port in ports.items():
        with closing(ClickHouseFederationRuntime.from_url(f"{scheme}://{at}:{port}")) as runtime:
            answers[scheme] = [
                # The rows read, which native TCP has and run_sync's Arrow read is not.
                runtime._backend.query(*runtime._driven(_asked(function)))[0]
                for function in _FUNCTIONS
            ]
    return answers


_RIGHT = [[], [(3,), (4,)]]


@pytest.mark.requires_clickhouse_26
def test_an_engine_server_tells_one_lambda_from_another():
    _seed(int(os.environ["CLICKHOUSE_26_PORT"]))
    assert _engine_answers("CLICKHOUSE_26") == {"clickhouse": _RIGHT, "clickhouse+native": _RIGHT}


@pytest.mark.requires_clickhouse_24
def test_an_engine_server_without_the_setting_answers():
    _seed(int(os.environ["CLICKHOUSE_24_PORT"]))
    assert _engine_answers("CLICKHOUSE_24") == {"clickhouse": _RIGHT, "clickhouse+native": _RIGHT}


@pytest.mark.requires_clickhouse_26
@pytest.mark.asyncio
async def test_a_source_tells_one_lambda_from_another():
    port = int(os.environ["CLICKHOUSE_26_PORT"])
    _seed(port)
    driver = ClickHouseDriver()
    await driver.connect(_HOST, port, "default", _USER, _password())
    try:
        answers = [
            list((await driver.execute(_asked(function, ClickHouseDriver.bind_style))).rows)
            for function in _FUNCTIONS
        ]
    finally:
        await driver.close()
    assert answers == _RIGHT


@pytest.mark.requires_clickhouse
def test_duckdb_reads_a_view_whose_filter_has_a_lambda():
    """The read DuckDB sends holds no lambda of its own; a ClickHouse view's filter can."""
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    port = int(os.environ["CLICKHOUSE_PORT"])
    views = {function: f"of_{function}" for function in _FUNCTIONS}
    made = [
        f"CREATE VIEW {view} AS {_asked(function).args(TYPED_PARAMETERS)[0]}"
        for function, view in views.items()
    ]
    _seed(port, *made)
    answers = []
    with closing(DuckDBFederationRuntime()) as runtime:
        for view in views.values():
            runtime.attach_source(
                SimpleNamespace(
                    id="ch-cache",
                    type=SimpleNamespace(value="clickhouse"),
                    host=_HOST,
                    port=port,
                    username=_USER,
                    password=_password(),
                    database=None,
                    federation_hints={},
                    mapping={},
                    base_url=None,
                    path=None,
                    schema_name="default",
                    table_name=view,
                )
            )
            answers.append(
                runtime.run_sync(duck(f'SELECT id FROM "ch_cache"."default"."{view}"')).rows
            )
    assert answers == _RIGHT
