# Copyright (c) 2026 Kenneth Stott
# Canary: 919b140c-0c0a-459b-96a3-4b7aea7be146
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PostgreSQL stored procedure offered, registered and called on a real server (REQ-205, amended
2026-11-19).

One real server over a PostgreSQL source holding ``orders(id PRIMARY KEY, region)`` and two
procedures: ``add_order`` writes a row, commits it and leaves the number of its region's orders in
an OUT parameter declared before its inputs, and ``drop_region`` declares no output. The
Commands form's listing offers both, a steward registers them, and a caller runs them as CALL.
"""

# Requirements: REQ-205, REQ-887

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
_SEED = [(1, "east"), (2, "west")]
_PROCEDURES = (
    """
    CREATE OR REPLACE PROCEDURE public.add_order(
        OUT in_region bigint, IN new_id integer, IN new_region text
    ) LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO public.orders (id, region) VALUES (new_id, new_region);
        COMMIT;
        SELECT count(*) INTO in_region FROM public.orders WHERE region = new_region;
    END $$
    """,
    """
    CREATE OR REPLACE PROCEDURE public.drop_region(IN gone text)
    LANGUAGE sql AS $$ DELETE FROM public.orders WHERE region = gone $$
    """,
    """
    CREATE OR REPLACE PROCEDURE public.read_code(IN code char(3), IN flags bit(4), OUT got text)
    LANGUAGE plpgsql AS $$ BEGIN got := code || '/' || flags::text; END $$
    """,
)
#: What each command declares it returns; ``add_order_silent`` calls add_order and answers nothing.
_RETURNED = {
    "add_order": [{"name": "in_region", "type": "bigint"}],
    "add_order_silent": [],
    "drop_region": [],
    "read_code": [{"name": "got", "type": "varchar"}],
}


def _http(boot, role: str, path: str, body: dict, method: str = "POST") -> tuple[int, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


@pytest.fixture(scope="module")
def server():
    config = _config(_PG_HOST, _PG_PORT, "unused")
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": config["tables"],
            "roles": [
                {
                    "id": "writer",
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results", "command_execution"],
                    "domain_access": ["*"],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _command(name: str, /, **over) -> dict:
    return {
        "name": name,
        "sourceId": "sales-pg",
        "schemaName": "public",
        "functionName": name.removesuffix("_silent"),
        "domainId": "sales",
        "visibleTo": ["org_admin", "writer"],
        "outputColumns": _RETURNED[name],
        **over,
    }


@pytest.fixture(scope="module")
def commands(server):
    """The procedures, created on the source and registered as the Commands form registers them: by
    name and the columns returned."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for procedure in _PROCEDURES:
            conn.exec_driver_sql(procedure)
    for name in _RETURNED:
        status, body = _http(server, "org_admin", "/admin/actions/functions", _command(name))
        assert status == 200, f"{body}\n{server.dump_stderr_debug()[-6000:]}"
    yield engine
    engine.dispose()


@pytest.fixture
def source(commands):
    with commands.connect() as conn:
        conn.execute(sa.text("DELETE FROM public.orders"))
        for order_id, region in _SEED:
            conn.execute(
                sa.text("INSERT INTO public.orders (id, region) VALUES (:i, :r)"),
                {"i": order_id, "r": region},
            )

    def rows() -> list[tuple[int, str]]:
        with commands.connect() as conn:
            return [
                tuple(r)
                for r in conn.execute(sa.text("SELECT id, region FROM public.orders ORDER BY id"))
            ]

    return rows


def _called(boot, sql: str) -> list[dict]:
    status, body = _http(boot, "writer", "/data/sql", {"sql": sql})
    assert status == 200 and '"errors"' not in body, f"{body}\n{boot.dump_stderr_debug()[-6000:]}"
    return json.loads(body)["data"]["sql"]


@pytest.mark.usefixtures("commands")
def test_the_form_is_offered_the_sources_procedures(server):
    query = (
        '{ availableFunctions(sourceId: "sales-pg", schemaName: "public") '
        "{ name comment outputs { name type } givesValues } }"
    )
    status, body = _http(server, "org_admin", "/admin/graphql", {"query": query})
    assert status == 200 and '"errors"' not in body, body
    listed = json.loads(body)["data"]["availableFunctions"]
    offered = {f["name"]: (f["comment"], f["outputs"], f["givesValues"]) for f in listed}
    assert offered["add_order"] == ("mutation", [{"name": "in_region", "type": "bigint"}], True)
    assert offered["drop_region"] == ("mutation", [], False)
    assert offered["read_code"] == ("mutation", [{"name": "got", "type": "text"}], True)


def test_a_call_answers_its_out_parameter_and_keeps_its_write(server, source):
    region = "it's; DROP TABLE public.orders; --"
    quoted = region.replace("'", "''")
    assert _called(server, f"SELECT * FROM add_order(10, '{quoted}')") == [{"in_region": 1}]
    assert source() == [*_SEED, (10, region)]


def test_a_procedure_with_no_output_answers_nothing(server, source):
    assert _called(server, "SELECT * FROM drop_region('west')") == []
    assert source() == [(1, "east")]


def test_a_command_declared_to_return_nothing_shows_none_of_the_procedures_values(server, source):
    assert _called(server, "SELECT * FROM add_order_silent(11, 'north')") == []
    assert source() == [*_SEED, (11, "north")]


def test_an_argument_arrives_whole(server, source):
    assert _called(server, "SELECT * FROM read_code('abc', '1010')") == [{"got": "abc/1010"}]


def test_a_procedure_is_not_made_a_query(server, source):
    path = "/admin/actions/functions/drop_region"
    for asked in (
        _http(server, "org_admin", f"{path}/kind", {"kind": "query"}, "PUT"),
        _http(server, "org_admin", path, _command("drop_region", kind="query"), "PUT"),
    ):
        assert asked[0] == 422, asked[1]
    assert _called(server, "SELECT * FROM drop_region('west')") == []


def test_a_binding_the_caller_wrote_is_not_kept(server, source):
    sent = {"procedure": [{"name": "gone", "mode": "in", "type": "text); DROP TABLE x --"}]}
    unlisted = _command("drop_region", name="unlisted", functionName="nope", binding=sent)
    status, body = _http(server, "org_admin", "/admin/actions/functions", unlisted)
    assert status == 422 and "procedure_not_listed" in body, body
    edited = _command("drop_region", binding=sent)
    status, body = _http(server, "org_admin", "/admin/actions/functions/drop_region", edited, "PUT")
    assert status == 200, body
    assert _called(server, "SELECT * FROM drop_region('west')") == []
