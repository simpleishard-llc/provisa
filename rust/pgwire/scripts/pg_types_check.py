# Copyright (c) 2026 Kenneth Stott
# Canary: 7e3c1b84-2a9d-4f61-b0c5-8d4e6f2a9b17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The encoder's text and binary for each type it writes, against a live PostgreSQL's own: its
output function and its send function (``encode(<type>_send(v), 'hex')``), byte for byte. The
cases are tests/unit/pgwire_encoder/pg_type_cases.py's.
Covers each product defect pg_reference corrects. The server is any running PostgreSQL reached by
psql arguments; PostgreSQL 18's send and output functions for these types are 17's.

    PYTHONPATH=.:vendor/buenavista \\
        .venv/bin/python rust/pgwire/scripts/pg_types_check.py <psql> [psql args...]
"""

from __future__ import annotations

import struct
import subprocess
import sys

import pyarrow as pa

from provisa._encoders import pgwire as pgwire_encoder
from tests.unit.pgwire_encoder.pg_type_cases import CASES


def _cells(b: bytes) -> list[bytes | None]:
    out, at = [], 0
    while at < len(b):
        (n,) = struct.unpack_from("!i", b, at + 7)
        out.append(None if n < 0 else b[at + 11 : at + 11 + n])
        at += 11 + max(n, 0)
    return out


def main() -> None:
    psql = sys.argv[1:] + ["-X", "-q", "-At", "-v", "ON_ERROR_STOP=1"]
    version = subprocess.run(psql + ["-c", "SHOW server_version"], capture_output=True, check=True)
    print("server", version.stdout.decode().strip())
    pgwire_encoder.register_catalog_names([], [])
    checked = differ = 0
    for bvtype, column, coercers, exprs, send in CASES:
        batch = pa.RecordBatch.from_arrays([column], names=["c"])
        cells = {}
        for fmt in (0, 1):
            out = pgwire_encoder.encode_batch(batch, [bvtype], [fmt], [coercers])
            cells[fmt] = _cells(out)
        for k, expr in enumerate(exprs):
            sql = (
                f"SET TimeZone = 'UTC'; SELECT encode(convert_to(format('%s', {expr}), 'UTF8'), 'hex') || '|' || "
                f"encode({send}({expr}), 'hex')"
            )
            done = subprocess.run(psql + ["-c", sql], capture_output=True, check=True)
            text_hex, binary_hex = done.stdout.decode().strip().split("|")
            for fmt, want in ((0, bytes.fromhex(text_hex)), (1, bytes.fromhex(binary_hex))):
                got = cells[fmt][k]
                checked += 1
                if got != want:
                    differ += 1
                    kind = "text" if fmt == 0 else "binary"
                    print(f"DIFF {bvtype} {kind} {expr}: postgres {want!r} encoder {got!r}")
    print(f"{checked} cells checked, {differ} differ")
    sys.exit(1 if differ else 0)


if __name__ == "__main__":
    main()
