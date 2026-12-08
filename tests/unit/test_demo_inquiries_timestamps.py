# Copyright (c) 2026 Kenneth Stott
# Canary: 69d4af2d-fd7d-4d27-b833-b631ef434c96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The default demo's inquiries-sqlite source carries its times as timestamps end to end.

SQLite has no datetime storage class, but it keeps a column's declared type name, and the sqlite
reach of every engine (DuckDB's sqlite scanner, sqlite_fdw, Provisa's own discovery) reads a
declared TIMESTAMP as a timestamp. So the file declares users.created_at and
inquiries.submitted_at TIMESTAMP, and every config that registers them types them timestamp.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.file_source.source import FileSourceConfig, discover_schema

ROOT = Path(__file__).resolve().parents[2]
SQLITE = ROOT / "demo" / "files" / "inquiries.sqlite"
TIME_COLUMNS = {("users", "created_at"), ("inquiries", "submitted_at")}
CONFIGS = [
    "config/provisa.yaml",
    "config/provisa-install.yaml",
    "demo/named/perf/config.yaml",
    "demo/named/starthere/config.yaml",
    "tests/fixtures/duckdb_sqlite_config.yaml",
]


def test_the_demo_file_declares_its_time_columns_timestamp() -> None:
    cols = discover_schema(
        FileSourceConfig(id="inquiries-sqlite", source_type="sqlite", path=str(SQLITE))
    )
    types = {(c["table"], c["name"]): c["type"] for c in cols}
    assert {k: types[k] for k in TIME_COLUMNS} == dict.fromkeys(TIME_COLUMNS, "TIMESTAMP")


@pytest.mark.parametrize("config", CONFIGS)
def test_every_config_registers_the_time_columns_timestamp(config: str) -> None:
    doc = yaml.safe_load((ROOT / config).read_text())
    registered = {
        (t["table"], c["name"]): c["data_type"]
        for t in doc["tables"]
        if t["source_id"] == "inquiries-sqlite"
        for c in t["columns"]
        if (t["table"], c["name"]) in TIME_COLUMNS
    }
    assert registered, f"{config} registers none of {sorted(TIME_COLUMNS)}"
    assert set(registered.values()) == {"timestamp"}, registered
