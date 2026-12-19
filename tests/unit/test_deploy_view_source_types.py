# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7d1e62-9a35-4c08-8f1d-2e6a0c93b5d7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy_view_to_db writes a real view back only to the RDBs that take its DDL; every other
source type is refused by name before any DDL runs."""

# Requirements: REQ-2184

import pytest

from provisa.api.admin.schema_mutation_ops import (
    VIEW_DEPLOY_SOURCE_TYPES,
    view_deploy_type_refusal,
)
from provisa.core.source_type_descriptor import dialects


@pytest.mark.parametrize("source_type", sorted(VIEW_DEPLOY_SOURCE_TYPES))
def test_a_supported_type_is_not_refused(source_type):
    assert view_deploy_type_refusal("src1", source_type) is None


@pytest.mark.parametrize("source_type", sorted(set(dialects()) - VIEW_DEPLOY_SOURCE_TYPES))
def test_every_other_registered_type_is_refused_naming_source_and_type(source_type):
    refusal = view_deploy_type_refusal("src1", source_type)
    assert refusal is not None
    assert refusal.success is False
    assert refusal.code == "schema.view_deploy_unsupported_type"
    assert "'src1'" in refusal.message and repr(source_type) in refusal.message


def test_the_supported_types_are_all_registered_source_types():
    assert VIEW_DEPLOY_SOURCE_TYPES <= set(dialects())


# -- the view's DDL is a tree lowered for the source (REQ-913) ---------------------------------

_VIEW_SQL = (
    'SELECT o."id", o."amount" * 2 AS "doubled", c."name" FROM "sales"."orders" AS o '
    'JOIN "sales"."customers" AS c ON c."id" = o."customer_id" '
    "WHERE o.\"note\" LIKE '50%' AND o.\"placed\" >= NOW() - INTERVAL '7 days' "
    'ORDER BY o."id" LIMIT 10'
)


@pytest.mark.parametrize("source_type", sorted(VIEW_DEPLOY_SOURCE_TYPES))
def test_the_view_ddl_renders_as_the_hand_written_create_did(source_type):
    from provisa.api.admin.schema_mutation_ops import view_ddl
    from provisa.transpiler.transpile import lowered_statement, transpile

    dialect = dialects()[source_type]
    hand_written = (
        f'CREATE OR REPLACE VIEW "sales"."big_orders" AS '
        f"{transpile(_VIEW_SQL, dialect, generated=False)}"
    )
    lowered = lowered_statement(
        view_ddl("sales", "big_orders", _VIEW_SQL), dialect, generated=False
    )
    assert lowered.text() == hand_written


@pytest.mark.asyncio
async def test_the_view_ddl_reaches_the_driver_as_a_statement_written_for_it():
    from provisa.api.admin.schema_mutation_ops import view_ddl
    from provisa.executor.pool import SourcePool
    from provisa.transpiler.bind_style import PYFORMAT, BoundStatement

    ran: list[BoundStatement] = []

    class _Driver:
        bind_style = PYFORMAT

        async def execute_ddl(self, statement: BoundStatement) -> None:
            ran.append(statement)

        async def close(self) -> None:
            return None

    pool = SourcePool()
    await pool.add_driver("pg1", _Driver(), "postgres", made_at=0)  # type: ignore[arg-type]
    await pool.now("a test").execute_ddl(
        "pg1", pool.bound("pg1", view_ddl("sales", "big_orders", _VIEW_SQL), ())
    )
    (statement,) = ran
    assert statement.values == ()
    # no value is bound, so a % in the view's text is sent as written, never doubled
    assert "LIKE '50%'" in statement.text
    assert statement.text.startswith('CREATE OR REPLACE VIEW "sales"."big_orders" AS SELECT')
