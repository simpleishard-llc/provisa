# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8c2e5f17-04b9-4a3d-9f6e-b1d7a2c90e58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2426 guard: no response path answers a view's SQL without the one decision
(provisa.compiler.view_definition).

Every module of a serving package that touches ``view_sql`` is listed here: either it answers a
definition and asks the decision (it names ``view_definition``), or it is internal, with why. A new
module that touches ``view_sql`` fails until it is classified, so a new surface cannot return a
definition unjudged. The meta catalog's ``view_sql`` column (read on every protocol) is held by
the mask stage2 puts on it, and the admin GraphQL type answering it carries the withheld reason."""

# Requirements: REQ-2426

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVING = (
    "provisa/api",
    "provisa/pgwire",
    "provisa/codehost",
    "provisa/transpiler",
    "provisa/gql",
    "provisa/grpc",
    "provisa/cypher",
    "provisa/sparql_query",
)
_TOUCHES = re.compile(r"\bview_sql\b")

#: Modules that answer a view's definition (or text derived from it) to a reader: each asks the
#: decision.
DECIDED: dict[str, str] = {
    "provisa/api/admin/schema_query.py": "admin tables query (Tables page, view forms, SQL hand-off)",
    "provisa/api/admin/report_router.py": "model workbook: the Views and Materialized views sheets",
    "provisa/api/admin/lineage_router.py": "lineage: edge expressions of a withheld view cleared",
    "provisa/api/view_definitions.py": "the decision read for a role (lineage, EXPLAIN)",
    "provisa/pgwire/_pipeline.py": "EXPLAIN on every protocol: refused for a withheld view",
}

#: Modules that touch ``view_sql`` and answer no reader its text.
INTERNAL: dict[str, str] = {
    "provisa/api/_catalog_descriptions.py": "the meta column's description text",
    "provisa/api/_entity_text.py": "docstring naming domain_tables.view_sql",
    "provisa/api/_meta_views.py": "registered_tables_meta selects it; masked per row by stage2",
    "provisa/api/admin/_generated_view.py": "save: whether a generated view's SQL was changed; "
    "answers no definition",
    "provisa/api/admin/_left_out.py": "save input: keeps a left-out definition as stored",
    "provisa/api/admin/_live_mappers.py": "save input mapping",
    "provisa/api/admin/_metric_views.py": "regenerates a metric view's stored SQL",
    "provisa/api/admin/_table_ops.py": "save: infers a view's column types from its SQL",
    "provisa/api/admin/code_resolver.py": "builds a resolver view's SQL to register it",
    "provisa/api/admin/column_dependents.py": "lineage graph built server-side, answered by ids",
    "provisa/api/admin/db_queries.py": "loads the model (state.tables)",
    "provisa/api/admin/discovery_dimension.py": "builds a dimension view's SQL to register it",
    "provisa/api/admin/domain_guard.py": "save: the domains a definition reads",
    "provisa/api/admin/entity_golden_router.py": "builds a golden-record view's SQL to register it",
    "provisa/api/admin/materialize_right.py": "save: whether a materialized view's definition changed, and "
    "the domains it reads",
    "provisa/api/admin/mdm_mapping.py": "writes a new view's SQL; a marked view's own is read only "
    "for the tables it names",
    "provisa/api/admin/modeling_register.py": "builds a modeling view's SQL to register it",
    "provisa/api/admin/schema_common.py": "save: MV registration and checks",
    "provisa/api/admin/schema_helpers.py": "builds RegisteredTableType; trimmed by _trim_table",
    "provisa/api/admin/schema_mutation.py": "save paths",
    "provisa/api/admin/schema_mutation_ops.py": "save and deploy paths",
    "provisa/api/admin/table_read.py": "a steward's preview reads a withdrawn view's rows",
    "provisa/api/admin/types.py": "the GraphQL types; RegisteredTableType carries the reason",
    "provisa/api/app_loaders.py": "model build",
    "provisa/api/app_rebuild.py": "lowers view SQL for the query path",
    "provisa/api/app.py": "model build",
    "provisa/api/apply_dry_run.py": "config dry run: whether a table is a view",
    "provisa/api/column_drift.py": "whether a table is a view",
    "provisa/api/data/materialization.py": "whether a table is a view",
    "provisa/api/demo_replicas.py": "demo seeding",
    "provisa/api/mcp/table_edit.py": "an MCP edit's read-modify-save; answers no definition",
    "provisa/api/mcp/tools.py": "tool documentation text",
    "provisa/api/metadata_export/builder.py": "exports whether a table is a view, and lineage edges",
    "provisa/api/metadata_export/endings.py": "whether a retired table is a view; exports no "
    "definition",
    "provisa/api/metadata_export/workbook.py": "writes what report_router decided (withheld URIs)",
    "provisa/api/offer_derivation.py": "server-side derivation of offers",
    "provisa/api/view_commands.py": "view commands: save a definition, answer name and status",
    "provisa/pgwire/table_from_query.py": "whether a table is a view",
}


def _touching() -> set[str]:
    found: set[str] = set()
    for package in SERVING:
        for path in (ROOT / package).rglob("*.py"):
            if _TOUCHES.search(path.read_text(encoding="utf-8")):
                found.add(path.relative_to(ROOT).as_posix())
    return found


def test_every_serving_module_touching_view_sql_is_classified():
    unclassified = sorted(_touching() - set(DECIDED) - set(INTERNAL))
    assert unclassified == [], (
        "these modules touch view_sql and are not classified: a module answering a view's "
        "definition asks provisa.compiler.view_definition (REQ-2426) and is listed in DECIDED; "
        f"one that answers no reader its text is listed in INTERNAL with why: {unclassified}"
    )


def test_no_classified_module_is_stale():
    assert sorted((set(DECIDED) | set(INTERNAL)) - _touching()) == []


def test_every_module_answering_a_definition_asks_the_decision():
    missing = [
        path
        for path in DECIDED
        if "view_definition" not in (ROOT / path).read_text(encoding="utf-8")
    ]
    assert missing == []


def test_every_graphql_output_type_with_a_definition_carries_why_it_is_withheld():
    tree = ast.parse((ROOT / "provisa/api/admin/types.py").read_text(encoding="utf-8"))
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        fields = {
            s.target.id
            for s in cls.body
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)
        }
        if "view_sql" in fields and not cls.name.endswith("Input"):
            assert "view_sql_withheld" in fields, cls.name


def test_the_meta_column_the_mask_holds_is_the_one_the_catalog_reads():
    from provisa.api.app_loaders import _META_TABLE_ALIAS
    from provisa.compiler import stage2
    from provisa.security.rights import GOVERNANCE_META_COLUMNS

    assert _META_TABLE_ALIAS[stage2._DEFINITIONS_VIEW] == "registered_tables_meta"
    assert stage2._DEFINITION_COLUMN in GOVERNANCE_META_COLUMNS
    meta_view = (ROOT / "provisa/api/_meta_views.py").read_text(encoding="utf-8")
    assert f"rt.{stage2._DEFINITION_COLUMN}" in meta_view
