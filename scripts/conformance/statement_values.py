# Copyright (c) 2026 Kenneth Stott
# Canary: 91188062-9921-4b64-a56b-5b88f0e92676
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Conformance (functions) leg's engine runs statements with values (REQ-913): the leg's engine,
at $PROVISA_ENGINE_URL, lands a small table and reads it back by the statements the integration
tests of the URL engines run (tests/integration/engine_statement_values.py). The legs named by
``statement-values`` in function_legs.yaml run it: the integration lanes do not install those
engines' SQLAlchemy dialects. It fails when any statement answers otherwise, naming each."""

# Requirements: REQ-913

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.engine_statement_values import answers, expected  # noqa: E402


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    engine = parser.parse_args(argv[1:]).engine
    got = asyncio.run(answers(engine))
    wrong = 0
    for (name, terminal), ids in expected(engine).items():
        answer = got[name, terminal]
        wrong += answer != ids
        verdict = "ok" if answer == ids else f"WRONG, expected {ids}"
        print(f"{engine} {name} {terminal}: {answer} {verdict}", flush=True)
    if engine in ("db2", "saphana"):
        asyncio.run(_probe(engine))
    return 1 if wrong else 0


async def _probe(kind: str) -> None:
    """WIP: what the two exact engines do at the edges of a bound paging value and a long text."""
    from provisa.federation.engine import build_engine
    from tests.integration import engine_statement_values as v

    backend = build_engine(kind).backend
    runtime = backend._new_runtime()
    await v.land(runtime)
    at = f'FROM "{v.SCHEMA}"."{v.TABLE}"'
    for sql, values in (
        (f'SELECT "id" {at} ORDER BY "id" LIMIT $1', [None]),
        (f'SELECT "id" {at} ORDER BY "id" LIMIT $1', [0]),
        (f'SELECT "id" {at} ORDER BY "id" LIMIT $1', [-1]),
        (f'SELECT "id" {at} ORDER BY "id" LIMIT 2 OFFSET $1', [None]),
        (f'SELECT "id" {at} ORDER BY "id" LIMIT 2 OFFSET $1', [-1]),
        (f'SELECT "id" {at} ORDER BY "id" LIMIT NULL', []),
    ):
        try:
            call = v.bound(backend, (sql, values, []))
            said = str([tuple(r) for r in (await runtime.run(*call)).rows])
        except Exception as exc:  # noqa: BLE001 -- a probe prints what was said
            said = f"{type(exc).__name__}: {str(exc)[:300]}"
        print(f"PROBE {kind} {sql[-40:]} {values}: {said}", flush=True)
    if kind != "saphana":
        return
    con = runtime._sa.raw_connection()
    for sql, values in (
        ('CREATE COLUMN TABLE "provisa_values"."raw" ("c" NVARCHAR(5000))', ()),
        ('INSERT INTO "provisa_values"."raw" VALUES (?)', ("x" * 5001,)),
        ('INSERT INTO "provisa_values"."raw" VALUES (?)', ("\U0001f989" * 2501,)),
        ('INSERT INTO "provisa_values"."raw" VALUES (?)', ("\U0001f989" * 2500,)),
        ('INSERT INTO "provisa_values"."raw" VALUES (?)', ("x" * 5000,)),
        ('SELECT LENGTH("c") FROM "provisa_values"."raw"', ()),
        ('SELECT LENGTH("c" || "c") FROM "provisa_values"."raw"', ()),
        ('SELECT LENGTH(CAST("c" || "c" AS NVARCHAR(5000))) FROM "provisa_values"."raw"', ()),
        ("SELECT CAST('abcdef' AS NVARCHAR(3)) FROM DUMMY", ()),
    ):
        cur = con.cursor()
        try:
            cur.execute(sql, values)
            said = str(cur.fetchall()) if cur.description else f"ok {cur.rowcount}"
        except Exception as exc:  # noqa: BLE001 -- a probe prints what was said
            said = f"{type(exc).__name__}: {str(exc)[:300]}"
        print(f"PROBE raw {sql} {[len(x) for x in values]}: {said}", flush=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
