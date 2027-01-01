# Copyright (c) 2026 Kenneth Stott
# Canary: ef838928-2500-41bc-8d7f-4d401f96929a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""DuckDB 2.0.1 is the first release of the 2.0 line with the fixed Brotli decoder (CVE-2026-111497).
Every file that names a DuckDB for Provisa to run, and every extension built for one, names it or a
later one, and a Brotli-compressed Parquet file reads back as written."""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

REPO = Path(__file__).resolve().parents[2]
FIXED = (2, 0, 1)

#: Each file that pins DuckDB -> the text its version stands in.
PINS = {
    "pyproject.toml": r'"duckdb==([\d.]+)"',
    "uv.lock": r'\[\[package\]\]\nname = "duckdb"\nversion = "([\d.]+)"',
    "packaging/duckdb-ext/pyproject.toml": r'"duckdb==([\d.]+)"',
    "packaging/pypi/requirements-embedded.lock": r"(?m)^duckdb==([\d.]+)",
    "provisa/codehost/front_requirements.txt": r"(?m)^duckdb==([\d.]+)",
    ".github/workflows/windows-container-smoke.yml": r"\bduckdb==([\d.]+)",
}


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.lstrip("v").split("."))


@pytest.mark.parametrize("path", sorted(PINS))
def test_every_pin_is_a_duckdb_with_the_fixed_decoder(path):
    found = re.findall(PINS[path], (REPO / path).read_text())
    assert len(found) == 1, f"{path}: {found}"
    assert _version(found[0]) >= FIXED


def test_every_extension_provisa_builds_is_built_for_a_duckdb_with_the_fixed_decoder():
    pins = sorted((REPO / "packaging" / "duckdb-ext").glob("*/pin.json"))
    assert pins
    for pin in pins:
        assert _version(json.loads(pin.read_text())["duckdb_version"]) >= FIXED, pin


def test_the_running_duckdb_has_the_fixed_decoder():
    assert _version(duckdb.__version__) >= FIXED


def test_a_brotli_parquet_file_reads_back_as_written(tmp_path):
    path = (tmp_path / "rows.parquet").as_posix()
    rows = "SELECT i AS id, 'name ' || (i % 97) AS name, i / 7.0 AS ratio FROM range(50000) t(i)"
    con = duckdb.connect()
    try:
        con.execute(f"COPY ({rows}) TO '{path}' (FORMAT parquet, COMPRESSION brotli)")
        codecs = con.execute(f"SELECT DISTINCT compression FROM parquet_metadata('{path}')")
        assert codecs.fetchall() == [("BROTLI",)]
        read = con.execute(f"SELECT * FROM read_parquet('{path}') ORDER BY id").fetchall()
        assert read == con.execute(f"{rows} ORDER BY id").fetchall()
    finally:
        con.close()
