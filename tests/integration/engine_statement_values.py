# Copyright (c) 2026 Kenneth Stott
# Canary: 5ec82219-8e0c-4b78-84bb-0c8823d8805f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statements with values, written by a URL engine's backend and run by that engine's own runtime and
driver (REQ-913). Rows are landed by the runtime and read back by two values, one of them used twice
and written before the other, beside strings holding each driver's own markers; a literal percent
sign is read with values and without.

Shared by the integration tests of the URL engines (test_url_engine_statement_values.py), the
Redshift lane's (test_redshift_engine_statement_values.py) and the Conformance (functions) legs
(scripts/conformance/statement_values.py)."""

# Requirements: REQ-913

from __future__ import annotations

from typing import Any

from provisa.federation.engine import build_engine
from provisa.federation.native_backend import runtime_args

SCHEMA, TABLE = "provisa_values", "items"
COLUMNS = [("id", "integer"), ("name", "text")]
ROWS = [
    {"id": 1, "name": "owl"},
    {"id": 2, "name": "owl"},
    {"id": 3, "name": "newt"},
    {"id": 4, "name": "$2 ? %s :1 %(p1)s @1"},
    {"id": 5, "name": "cat"},
]
_FROM = f'FROM "{SCHEMA}"."{TABLE}"'
#: (the statement, its values, the ids it reads)
Statements = dict[str, tuple[str, list[Any], list[int]]]
STATEMENTS: Statements = {
    "two-values": (
        f'SELECT "id" {_FROM} WHERE "name" = $2 AND "id" > $1 AND "name" <> \'$2 ? %s :1\' '
        f'AND "name" LIKE \'%w%\' AND "name" = $2 ORDER BY "id"',
        [1, "owl"],
        [2],
    ),
    "markers-in-a-value-and-a-string": (
        f'SELECT "id" {_FROM} WHERE "name" = $1 AND "name" = \'$2 ? %s :1 %(p1)s @1\'',
        ["$2 ? %s :1 %(p1)s @1"],
        [4],
    ),
    "no-values": (f'SELECT "id" {_FROM} WHERE "name" LIKE \'%w%\' ORDER BY "id"', [], [1, 2, 3]),
}
#: The statements of one engine kind: HANA's null-safe comparison names its operand more than once,
#: so one value is sent at several markers.
_NULL_SAFE: Statements = {
    "null-safe": (
        f'SELECT "id" {_FROM} WHERE "id" > $2 AND "name" IS NOT DISTINCT FROM $1 ORDER BY "id"',
        ["owl", 1],
        [2],
    ),
}
_OF_KIND: dict[str, Statements] = {"saphana": _NULL_SAFE, "db2": _NULL_SAFE}
TERMINALS = ("run", "run_sync")


def statements(kind: str) -> Statements:
    return {**STATEMENTS, **_OF_KIND.get(kind, {})}


def bound(backend: Any, statement: tuple[str, list[Any], list[int]]) -> tuple[Any, ...]:
    """What the engine's runtime is given for the statement: as NativeEngineBackend runs it."""
    sql, values, _ids = statement
    return runtime_args(
        backend.bound_physical(backend.lower_physical(sql, generated=False), values)
    )


async def land(runtime: Any) -> None:
    await runtime.land_table(
        schema=SCHEMA, table=TABLE, columns=COLUMNS, rows=ROWS, shape="replace"
    )


async def answers(kind: str) -> dict[tuple[str, str], Any]:
    """The ids each statement reads through each terminal of ``kind``'s runtime, at the engine
    $PROVISA_ENGINE_URL names. A failure is kept beside the others: one run says what every
    terminal does."""
    backend = build_engine(kind).backend
    runtime = backend._new_runtime()
    got: dict[tuple[str, str], Any] = {}
    try:
        await land(runtime)
        for name, statement in statements(kind).items():
            for terminal in TERMINALS:
                try:
                    call = bound(backend, statement)
                    result = (
                        await runtime.run(*call) if terminal == "run" else runtime.run_sync(*call)
                    )
                    got[name, terminal] = [int(r[0]) for r in result.rows]
                except Exception as exc:  # noqa: BLE001 -- compared by the caller, never dropped
                    got[name, terminal] = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        runtime.close()
    return got


def expected(kind: str, terminals: tuple[str, ...] = TERMINALS) -> dict[tuple[str, str], Any]:
    return {
        (name, terminal): ids
        for name, (_sql, _values, ids) in statements(kind).items()
        for terminal in terminals
    }
