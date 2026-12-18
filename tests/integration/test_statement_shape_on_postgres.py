# Copyright (c) 2026 Kenneth Stott
# Canary: d140e631-863d-47e5-8a07-018142b0baeb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement kept by its shape is answered by PostgreSQL as its own text is (REQ-1877).

The engine takes two expressions written alike for one, so a value bound twice under two numbers
makes a statement PostgreSQL answers one it refuses. Every form of ``tests/statement_forms.py`` is
planned by the pipeline for a run of values, and each plan is run on a real server, through the
driver a PostgreSQL source is read by, beside the plan of the statement's own text."""

# Requirements: REQ-1877

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from provisa.executor.drivers.postgresql import PostgreSQLDriver
from tests.bound_statements import bound
from tests.statement_forms import ASKED, FORMS, NOT_POSTGRES, on_its_own_text
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_statement_shape import _built, _sql, orders  # noqa: F401

pytestmark = [pytest.mark.integration]

_PG = {
    "host": os.environ.get("PG_HOST", "localhost"),
    "port": int(os.environ.get("PG_PORT", "5432")),
    "user": os.environ.get("PG_USER", "provisa"),
    "password": os.environ.get("PG_PASSWORD", "provisa"),
}
_ADMIN = os.environ.get("PG_DATABASE", "provisa")


@pytest.fixture(scope="module")
def database():
    """A database of the test's own, holding the table the model registers, ``sales.orders``."""
    name = f"statement_forms_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(**_PG, dbname=_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(**_PG, dbname=name, autocommit=True) as db:
                db.execute("CREATE SCHEMA sales")
                db.execute(
                    "CREATE TABLE sales.orders (id int, region varchar(20), code char(5),"
                    " amount numeric(10,2), placed date, kind int)"
                )
                db.execute(
                    "INSERT INTO sales.orders VALUES (1, 'a', 'c', 1.5, '2024-01-01', 1),"
                    " (2, 'b', 'c', 2.5, '2024-01-02', 2), (3, 'a', 'd', 9, '2024-01-03', 1)"
                )
            yield name
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(FORMS.keys() - NOT_POSTGRES))
async def test_a_kept_statement_answers_as_its_text_does_on_postgres(
    orders,  # noqa: F811
    database,
    ask,
    form,
):
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    driver = PostgreSQLDriver()
    await driver.connect(min_pool=1, max_pool=1, database=database, **_PG)

    async def answered(plan):
        ran = await driver.execute(
            bound(plan.sql, plan.exec_params or (), style=PostgreSQLDriver.bind_style)
        )
        return ran.column_names, sorted(map(str, ran.rows))

    try:
        for values in ASKED:
            sql = FORMS[form].format(*values)
            own = await answered(await on_its_own_text(orders, ask, sql))
            assert await answered(await ask(orders, sql)) == own, values
    finally:
        await driver.close()
