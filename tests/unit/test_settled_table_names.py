# Copyright (c) 2026 Kenneth Stott
# Canary: cefa182b-9b0a-4b43-9630-e045b85d65be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A declared physical table name is registered as written when its source reads it by name.

The config load settles the name of a table on a source the engine cannot attach in place
(``config_loader._settle_table_names``, REQ-471): an API source's table has no name in its
source, so it is registered under the naming authority's SQL name. A table of a source read
through its own SQL driver (Oracle on the DuckDB engine) is a named object in that source: the
landing read names it as registered, every Oracle identifier quoted (REQ-1730), so a name
changed at registration names a table the source does not hold (ORA-00942 on ``"durations"``
for a table Oracle stored as ``DURATIONS``).
"""

# Requirements: REQ-471, REQ-1730, REQ-2050

from __future__ import annotations

import pytest

from provisa.core.config_loader import _settle_table_names, parse_config_dict
from provisa.core.models import TagAssignment

pytestmark = pytest.mark.unit


def _config(source: dict, table: str):
    return parse_config_dict(
        {
            "sources": [source],
            "domains": [{"id": "d"}],
            "roles": [
                {
                    "id": "r",
                    "description": "Test role.",
                    "capabilities": [],
                    "domain_access": ["d"],
                }
            ],
            "tables": [
                {
                    "source_id": source["id"],
                    "domain_id": "d",
                    "schema": "SYSTEM",
                    "table": table,
                    "alias": "t_rep",
                    "columns": [{"name": "id", "visible_to": ["r"], "data_type": "integer"}],
                }
            ],
        }
    )


def _oracle() -> dict:
    return {
        "id": "ora",
        "type": "oracle",
        "host": "localhost",
        "port": 1521,
        "database": "FREEPDB1",
        "username": "system",
        "password": "provisa",
    }


def test_an_oracle_table_on_duckdb_keeps_the_name_oracle_stored():
    from provisa.federation.engine import build_engine
    from provisa.federation.strategy import engine_attaches

    engine = build_engine("duckdb")
    # The case under test: the engine does not attach Oracle, so the table is landed.
    assert not engine_attaches(engine, "oracle")
    config = _config(_oracle(), "DURATIONS")

    _settle_table_names(engine, config)

    assert [t.table_name for t in config.tables] == ["DURATIONS"]


def test_an_api_table_on_duckdb_is_named_by_the_naming_authority():
    from provisa.federation.engine import build_engine

    engine = build_engine("duckdb")
    config = _config(
        {"id": "pets", "type": "openapi", "base_url": "https://pets.example.test"}, "animalBreed"
    )

    _settle_table_names(engine, config)

    assert [t.table_name for t in config.tables] == ["animal_breed"]


def test_a_tag_on_a_landed_table_follows_the_table_to_its_registered_name():
    """A tag's ``table_ref`` names the table as declared; when the table is landed under the
    naming authority's name, the tag names it so too, or the load finds no table to tag."""
    from provisa.federation.engine import build_engine

    engine = build_engine("duckdb")
    config = _config(
        {"id": "pets", "type": "openapi", "base_url": "https://pets.example.test"}, "animalBreed"
    )
    config.tag_assignments = [
        TagAssignment(
            tag_id="natural_language",
            object_type="column",
            table_ref="pets.SYSTEM.animalBreed",
            column_name="id",
        ),
        TagAssignment(
            tag_id="pii",
            object_type="column",
            table_ref="other.SYSTEM.animalBreed",
            column_name="id",
        ),
    ]

    _settle_table_names(engine, config)

    assert [ta.table_ref for ta in config.tag_assignments] == [
        "pets.SYSTEM.animal_breed",
        "other.SYSTEM.animalBreed",
    ]
