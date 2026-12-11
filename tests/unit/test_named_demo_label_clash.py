# Copyright (c) 2026 Kenneth Stott
# Canary: 005179cf-4b22-4d37-9c94-ab7bd3dba41d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No named demo registers a table whose Cypher label is a domain's (REQ-572). The model store
refuses such a table at load (refuse_label_clash), so the demo fails to start: gleif's table
aliased ``entities`` took the label Entities, the Entities domain's in every org (REQ-2281)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_NAMED = Path(__file__).resolve().parents[2] / "demo" / "named"
CONFIGS = sorted(_NAMED.glob("*/config.yaml"))


@pytest.mark.parametrize("path", CONFIGS, ids=[p.parent.name for p in CONFIGS])
def test_no_table_label_is_a_domain_label(path):
    from provisa.compiler.naming import refuse_label_clash
    from provisa.core.config_loader import views_as_tables
    from provisa.core.domain_policy import system_like_domain_ids
    from provisa.core.models import Table, pending_profile_result_name

    # A table that names no schema is stored under the model's default schema, as the load does.
    default_schema = Table.model_fields["schema_name"].default
    config = views_as_tables(yaml.safe_load(path.read_text()))
    domain_ids = [*system_like_domain_ids(), *(d["id"] for d in config.get("domains", []))]
    tables = [
        {
            "source_id": t["source_id"],
            # Table reads either spelling of each name (AliasChoices("schema", "schema_name")).
            "schema_name": t.get("schema", t.get("schema_name", default_schema)),
            "table_name": _table_name(t, pending_profile_result_name),
            "alias": t.get("alias"),
            "gql_naming_convention": t.get("gql_naming_convention"),
        }
        for t in config.get("tables", [])
    ]
    refuse_label_clash(tables, domain_ids, config["naming"]["rules"] if "naming" in config else [])


def _table_name(t: dict, pending_profile_result_name) -> str:
    """A profiler's result table names its member and kind, not a table: the model names it
    pending until the load resolves the member's stored id (REQ-2052). It carries an alias, and
    an alias is its label either way."""
    if "profile_of" in t:
        return pending_profile_result_name(t["profile_of"], t["kind"])
    return t["table"] if "table" in t else t["table_name"]


def test_the_check_refuses_a_table_aliased_as_the_entities_domain():
    """The test above would catch gleif's original alias: a table aliased ``entities``."""
    from provisa.compiler.naming import LabelClash, refuse_label_clash
    from provisa.core.domain_policy import system_like_domain_ids

    table = {
        "source_id": "govdata",
        "schema_name": "ref",
        "table_name": "current_gleif_entities",
        "alias": "entities",
    }
    with pytest.raises(LabelClash, match="Entities"):
        refuse_label_clash([table], system_like_domain_ids(), [])
