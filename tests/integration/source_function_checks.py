# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c6f0e-6a43-4d0b-9c0e-2f5f6a1f7b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-870: a command that is a function of a real source, called as its catalog declares it."""

from __future__ import annotations

from types import SimpleNamespace

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.source_names import Function, write_as
from provisa.executor.called_function import signature
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.pool import SourcePool
from provisa.otel_compat import MemoryUdfTraceSink

#: Two functions of one name, and one alone of its own.
CREATED = [
    "CREATE FUNCTION public.p_twice(i bigint) RETURNS bigint LANGUAGE sql IMMUTABLE AS "
    "$$ SELECT i * 2 $$",
    "CREATE FUNCTION public.p_twice(t text) RETURNS bigint LANGUAGE sql IMMUTABLE AS "
    "$$ SELECT 7::bigint $$",
    "CREATE FUNCTION public.p_plus(a bigint, b bigint) RETURNS bigint LANGUAGE sql IMMUTABLE AS "
    "$$ SELECT a + b $$",
]
DROPPED = [
    "DROP FUNCTION IF EXISTS public.p_twice(bigint)",
    "DROP FUNCTION IF EXISTS public.p_twice(text)",
    "DROP FUNCTION IF EXISTS public.p_plus(bigint, bigint)",
]


def _command(source_id: str, name: str, *arguments: str) -> dict:
    return {
        "name": name,
        "source_id": source_id,
        "schema_name": "public",
        "function_name": name,
        "kind": "query",
        "returns": "",
        "impl_kind": "source_procedure",
        "binding": {},
        "materialize": False,
        "arguments": [{"name": a, "type": "Int"} for a in arguments],
    }


async def call_source_functions(pools: SourcePool, source_id: str) -> None:
    """Call each of :data:`CREATED` a command registers, and no other of its name."""
    state = SimpleNamespace(
        roles={"ops": {"id": "ops", "capabilities": []}},
        source_pools=pools,
        udf_trace_sink=MemoryUdfTraceSink(),
        minted_sessions=[],
        udf_egress_allowlist=[],
    )
    twice, plus = _command(source_id, "p_twice", "i"), _command(source_id, "p_plus", "a", "b")
    (row,) = await dispatch_function(twice, {"i": 2}, state, "ops")
    assert list(row.values()) == [4]
    (row,) = await dispatch_function(plus, {"a": 2, "b": 3}, state, "ops")
    assert list(row.values()) == [5]
    held = await signature(pools.now("a test"), twice)
    assert held is not None
    assert (held[0].names, held[0].types, held[0].defaults) == (("i",), ("bigint",), 0)
    assert not held[0].variadic and not held[1]
    # As a statement calls it over a table of the source.
    statement = sqlglot.parse_one("SELECT p_twice(w.id) AS c FROM widgets AS w WHERE w.id = 2")
    (call,) = [f for f in statement.find_all(exp.Anonymous)]
    write_as(call, Function(source_id, "public", "p_twice"), *held)
    handles = pools.now("a test")
    answer = await handles.execute(source_id, handles.bound(source_id, statement, ()))
    assert [tuple(r) for r in answer.rows] == [(4,)]
