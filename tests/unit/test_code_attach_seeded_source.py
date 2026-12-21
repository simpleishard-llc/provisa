# Copyright (c) 2026 Kenneth Stott
# Canary: c54c8983-25e7-4a48-9196-a2155ae56c30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source the schema build names on Trino gets its catalog from the registry the attach walk
reads (REQ-2267): ``state.runtime_sources``. A seeded source (graphql-demo, SEEDED_SOURCE_IDS) is a
``sources`` row and never one of ``state.config.sources`` (store_config._sources), so reading the
config alone left Trino with no ``graphql_demo`` catalog on a Linux install."""

# Requirements: REQ-2267
from __future__ import annotations

from types import SimpleNamespace

from provisa.codesource import attach
from provisa.core.db import SEEDED_SOURCE_IDS


def _row(sid: str) -> dict:
    """A ``sources`` row as the schema build reads it (model_reload.registered_source_rows)."""
    return {
        "id": sid,
        "type": "graphql_remote",
        "host": "",
        "port": 0,
        "database": "",
        "username": "",
        "password_ref": "",
        "dialect": "",
        "path": "http://graphql-demo:4000/graphql",
        "mapping": {"code": {"kind": "builtin"}},
    }


def test_a_seeded_runtime_source_is_registered_on_the_engine():
    assert "graphql-demo" in SEEDED_SOURCE_IDS
    registered: list[tuple[str, str, str | None]] = []
    state = SimpleNamespace(
        # The seeded source is not in the configuration the store reads (store_config._sources).
        config=SimpleNamespace(sources=[]),
        runtime_sources={"graphql-demo": _row("graphql-demo"), "other": _row("other")},
        source_catalogs={"graphql-demo": "graphql_demo", "other": "other"},
        federation_engine=SimpleNamespace(
            register_source=lambda source, password, catalog_name, made_at: registered.append(
                (source.id, source.type.value, catalog_name)
            )
        ),
        _active_runtime=lambda: SimpleNamespace(runtime_sources_at=1),
    )
    attach._register_on_engine(state, ["graphql-demo"])
    assert registered == [("graphql-demo", "graphql_remote", "graphql_demo")]
