# Copyright (c) 2026 Kenneth Stott
# Canary: f56d8d42-ddf9-438e-967d-f0e277176b0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""PostgreSQL's lower() and upper() fold every letter; ClickHouse's lower() and upper() fold ASCII
alone. A ClickHouse server writes lowerUTF8()/upperUTF8(); the embedded ClickHouse (chDB) has
neither, so there a fold is translateUTF8 over a stated mapping (REQ-2236, amended 2026-12-05)."""

import pytest
import sqlglot

from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.transpiler import clickhouse_case_fold
from provisa.transpiler.polyfill import GRID
from provisa.transpiler.transpile import transpile

_SERVER = "clickhouse-server"
_EMBEDDED = "clickhouse"


@pytest.mark.parametrize(
    ("statement", "written"),
    [
        ("SELECT lower('ÖBB Газпром')", "lowerUTF8('ÖBB Газпром')"),
        ("SELECT upper('öbb газпром')", "upperUTF8('öbb газпром')"),
        ("SELECT lower(upper(name)) FROM t", "lowerUTF8(upperUTF8(name))"),
    ],
)
def test_clickhouse_server_folds_every_letter(statement: str, written: str) -> None:
    sql = transpile(statement, "clickhouse", generated=False, engine_kind=_SERVER)
    assert written in sql
    assert "LOWER(" not in sql.upper().replace("LOWERUTF8(", "")
    assert "UPPER(" not in sql.upper().replace("UPPERUTF8(", "")


def test_clickhouse_server_fold_in_a_filter() -> None:
    sql = transpile(
        "SELECT id FROM t WHERE lower(name) = lower('ÖBB')",
        "clickhouse",
        generated=False,
        engine_kind=_SERVER,
    )
    assert sql.count("lowerUTF8(") == 2


@pytest.mark.parametrize("engine_kind", [_EMBEDDED, None])
def test_chdb_folds_through_translate(engine_kind: str | None) -> None:
    sql = transpile(
        "SELECT lower(name), upper(name) FROM t",
        "clickhouse",
        generated=False,
        engine_kind=engine_kind,
    )
    assert "UTF8(name" not in sql.replace("translateUTF8(name", "")
    lower = f"translateUTF8(name, '{clickhouse_case_fold.LOWER_FROM}', '{clickhouse_case_fold.LOWER_TO}')"
    upper = f"translateUTF8(name, '{clickhouse_case_fold.UPPER_FROM}', '{clickhouse_case_fold.UPPER_TO}')"
    assert lower in sql
    assert upper in sql


def test_chdb_mapping_is_two_equal_strings_of_the_bound() -> None:
    m = clickhouse_case_fold
    assert len(m.LOWER_FROM) == len(m.LOWER_TO) == len(set(m.LOWER_FROM))
    assert len(m.UPPER_FROM) == len(m.UPPER_TO) == len(set(m.UPPER_FROM))
    for letters in (m.LOWER_FROM, m.UPPER_FROM):
        assert all(any(lo <= ord(c) <= hi for _, lo, hi in m.BOUND) for c in letters)
    assert "Ö" in m.LOWER_FROM and "Ж" in m.LOWER_FROM and "Ω" in m.LOWER_FROM
    # ß has no one-character upper case, and İ no one-character lower case: left as written.
    assert "ß" not in m.UPPER_FROM and "İ" not in m.LOWER_FROM


@pytest.mark.parametrize(
    ("statement", "answer"),
    [
        ("SELECT lower('ÖBB Газпром Ωμέγα')", "öbb газпром ωμέγα"),
        ("SELECT upper('öbb газпром ωμέγα')", "ÖBB ГАЗПРОМ ΩΜΈΓΑ"),
        # Outside the bound (Armenian, Georgian Mtavruli): left as written.
        ("SELECT lower('ԱԲ Ა')", "ԱԲ Ა"),
    ],
)
def test_chdb_answers_the_fold(statement: str, answer: str) -> None:
    runtime = ClickHouseFederationRuntime.embedded()
    try:
        sql = transpile(statement, "clickhouse", generated=False, engine_kind=_EMBEDDED)
        ((value,),) = list(runtime.run_sync(sql).iter_rows())
    finally:
        runtime.close()
    assert value == answer


def test_clickhouse_fold_written_from_any_tree() -> None:
    """A Lower node any step builds is written in the product's fold, not only a parsed one."""
    tree = sqlglot.exp.select(sqlglot.exp.Lower(this=sqlglot.exp.column("name"))).from_("t")
    assert "lowerUTF8(name)" in transpile(
        tree.copy(), "clickhouse", generated=False, engine_kind=_SERVER
    )
    assert "translateUTF8(name, " in transpile(
        tree, "clickhouse", generated=False, engine_kind=_EMBEDDED
    )


def test_text_search_lower_folds_per_product() -> None:
    """The text search forms' lower() is folded as any other (pg_forms_textsearch)."""
    statement = "SELECT ts_lexize('english_stem', x::text) FROM t"
    server = transpile(statement, "clickhouse", generated=False, engine_kind=_SERVER)
    embedded = transpile(statement, "clickhouse", generated=False, engine_kind=_EMBEDDED)
    assert "lowerUTF8(" in server and "translateUTF8(" not in server
    assert "translateUTF8(" in embedded and "lowerUTF8(" not in embedded


def test_another_engine_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="no ClickHouse product"):
        transpile("SELECT lower(name) FROM t", "clickhouse", generated=False, engine_kind="duckdb")


def test_grid_states_the_chdb_bound() -> None:
    rows = {f.name: f for f in GRID.features}
    for name in ("lower(text)", "upper(text)"):
        (limitation,) = rows[name].read.limitations["clickhouse"]
        assert clickhouse_case_fold.BOUND_TEXT in limitation.text
        assert "chDB" in limitation.text


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "postgres"])
def test_other_dialects_keep_lower(dialect: str) -> None:
    sql = transpile("SELECT lower(name) FROM t", dialect, generated=False)
    assert "UTF8" not in sql.upper()
