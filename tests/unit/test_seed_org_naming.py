# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2f4a61-0c3e-4b9a-a7f5-e61b9c2d4f08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An org seeded from a configuration file holds the file's naming as its own settings.

Every build reads an org's naming from its settings only (REQ-1327), so the naming a file
declares reaches the org it seeds through the org's ``naming`` settings row, written at the seed:
the same row on every node that builds the org."""

# Requirements: REQ-1327, REQ-1919

from typing import Any

from provisa.core.models import ProvisaConfig
from provisa.core.org_settings import declared_org_naming, write_declared_naming


def _config(naming: dict | None) -> ProvisaConfig:
    raw: dict[str, Any] = {"sources": [], "domains": [], "tables": [], "roles": []}
    if naming is not None:
        raw["naming"] = naming
    return ProvisaConfig.model_validate(raw)


class _Conn:
    def __init__(self) -> None:
        self.upserts: list[dict] = []
        self.deletes = 0

    async def upsert(self, table, values, *, index_elements, update_columns=None) -> None:
        assert table.name == "org_settings" and index_elements == ["key"]
        self.upserts.append(values)

    async def execute_core(self, stmt) -> None:
        self.deletes += 1


def test_the_owned_naming_keys_the_file_declares_are_the_orgs():
    config = _config(
        {
            "domain_prefix": True,
            "convention": "hasura_graphql",
            "relay_pagination": True,
            "rules": [],
        }
    )
    assert declared_org_naming(config) == {"domain_prefix": True, "convention": "hasura_graphql"}


def test_a_file_declaring_no_owned_naming_key_declares_none():
    assert declared_org_naming(_config(None)) is None
    assert declared_org_naming(_config({"relay_pagination": True})) is None


async def test_the_seed_writes_the_files_naming_as_the_orgs_naming_row():
    conn = _Conn()
    await write_declared_naming(conn, _config({"domain_prefix": True, "sql_convention": "snake"}))
    assert len(conn.upserts) == 1
    row = conn.upserts[0]
    assert row["key"] == "naming"
    assert row["value"] == {"domain_prefix": True, "sql_convention": "snake"}
    assert row["updated_by"] == "platform"
    assert conn.deletes == 0


async def test_a_file_with_no_naming_clears_the_orgs_naming_row():
    """A demo organisation is its configuration: a rebuild from a file that declares no naming
    leaves the org none, as the rest of its model is rebuilt from that file."""
    conn = _Conn()
    await write_declared_naming(conn, _config(None))
    assert conn.upserts == []
    assert conn.deletes == 1
