# Copyright (c) 2026 Kenneth Stott
# Canary: f006c2f0-a070-47ee-9f19-0b8ac2b8e0e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The gleif demo's legal_entities read one row per LEI although ref.current_gleif_entities carries
duplicate rows from a source load that ran twice (govdata-ops #1582): legal_entities is a view that
selects DISTINCT over the table, lei its primary key, every relationship still onto it."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import yaml
from sqlglot import exp, parse_one

from provisa.core.config_loader import views_as_tables

pytestmark = pytest.mark.unit

CONFIG = Path(__file__).resolve().parents[2] / "demo" / "named" / "gleif" / "config.yaml"


def _config() -> dict:
    return views_as_tables(yaml.safe_load(CONFIG.read_text()))


def _by_alias(config: dict, alias: str) -> dict:
    [t] = [t for t in config["tables"] if t.get("alias") == alias]
    return t


def test_legal_entities_is_a_view_over_the_landed_table_selecting_distinct():
    config = _config()
    view = _by_alias(config, "legal_entities")
    assert view["source_id"] == "provisa-derived" or view.get("view_sql")
    tree = parse_one(view["view_sql"], read="postgres")
    assert tree.args.get("distinct"), "legal_entities must SELECT DISTINCT"
    base = _by_alias(config, "legal_entity_rows")
    assert (base["schema"], base["table"]) == ("ref", "current_gleif_entities")
    [source] = list(tree.find_all(exp.Table))
    assert source.name == "legal_entity_rows"


def test_lei_stays_the_primary_key_and_the_columns_match_the_landed_table():
    config = _config()
    view = _by_alias(config, "legal_entities")
    base = _by_alias(config, "legal_entity_rows")
    assert [c["name"] for c in view["columns"]] == [c["name"] for c in base["columns"]]
    assert [c["name"] for c in view["columns"] if c.get("is_primary_key")] == ["lei"]


def test_every_relationship_onto_legal_entities_still_resolves():
    config = _config()
    aliases = {t.get("alias") or t["table"] for t in config["tables"]}
    ids = set()
    for r in config["relationships"]:
        for end in ("source_table_id", "target_table_id"):
            assert r[end] in aliases, (r["id"], r[end])
            if r[end] == "legal_entities":
                ids.add(r["id"])
    assert {"entity-parent-of", "entity-sec-filer", "family-to-parent"} <= ids


def test_the_view_cites_the_upstream_issue_in_an_inline_comment():
    text = CONFIG.read_text()
    assert "#1582" in text
    assert "removed when #1582 lands" in text


def test_the_view_sql_counts_rows_equal_distinct_lei_on_a_twice_loaded_table():
    config = _config()
    view = _by_alias(config, "legal_entities")
    cols = [c["name"] for c in view["columns"]]
    con = duckdb.connect()
    con.execute(f"CREATE TABLE legal_entity_rows ({', '.join(c + ' VARCHAR' for c in cols)})")
    rows = [tuple([f"LEI{i:017d}"] + [f"v{i}"] * (len(cols) - 1)) for i in range(50)]
    marks = ", ".join("?" * len(cols))
    for _ in range(2):  # the source load that ran twice
        con.executemany(f"INSERT INTO legal_entity_rows VALUES ({marks})", rows)
    sql = parse_one(view["view_sql"], read="postgres").sql(dialect="duckdb")
    sql = sql.replace('"gleif".', "")
    assert con.execute("SELECT COUNT(*) FROM legal_entity_rows").fetchone()[0] == 100
    count, distinct = con.execute(f"SELECT COUNT(*), COUNT(DISTINCT lei) FROM ({sql})").fetchone()
    assert count == distinct == 50
