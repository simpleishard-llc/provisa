# Copyright (c) 2026 Kenneth Stott
# Canary: e3c1ad18-b0b2-4240-a4bc-91207db344b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source operation's read called on its own (REQ-1986): GraphQL, REST, MCP or a Cypher CALL
name it as a command. It is read through the one pipeline as the caller's role, each given
argument bound as a parameter, governed as its table is. A read with its table on is read as
that table, ``SELECT * FROM <table> WHERE <parameter> = $1 ...`` (ONE FIELD: it has no SQL
function); any other is read as SQL calls it, ``SELECT * FROM fn(name => $1, ...)``."""

# Requirements: REQ-1986

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp


def statement(fn: dict, given: list[str], state: Any, role_id: str) -> str:
    """The read of ``fn`` with the arguments ``given`` bound in order: its table with each bound
    by equality when its table is on, else ``SELECT * FROM <sql name>(<arg> => $1, ...)``."""
    from provisa.compiler.operation_function import has_table_form, table_read
    from provisa.core.command_bindings import offered_name

    if has_table_form(fn):
        return table_read(fn, given, getattr(state, "contexts")[role_id])

    call = exp.Anonymous(
        this=offered_name(fn, "sql"),
        expressions=[
            exp.Kwarg(
                this=exp.to_identifier(name, quoted=True),
                expression=exp.Parameter(this=exp.Literal.number(i + 1)),
            )
            for i, name in enumerate(given)
        ],
    )
    return exp.select(exp.Star()).from_(exp.Table(this=call)).sql(dialect="postgres")


async def run(fn: dict, args: dict, state: Any, role_id: str | None) -> list[dict]:
    from provisa.executor.serialize import result_records
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    if role_id is None:
        raise ValueError(f"function {fn['name']!r} runs as a role; none is bound")
    given = [name for name, value in args.items() if value is not None]
    plan = await _govern_and_route(
        statement(fn, given, state, role_id), role_id, params=[args[n] for n in given] or None
    )
    result = await _execute_plan(plan, state)
    return result_records(result)
