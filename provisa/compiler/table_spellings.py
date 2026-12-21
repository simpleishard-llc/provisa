# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7f3a9c15-e2b8-4d60-91a4-c58d0b6e3f27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every spelling a SQL reference may name a registered table by, from its row alone: the one
resolution a view's inputs (provisa.mv.view_inputs) and its definition's readers
(provisa.compiler.view_definition) read."""

# Requirements: REQ-939, REQ-2426

from __future__ import annotations


def row_spellings(row: dict, catalog: str | None) -> list[tuple[str, ...]]:
    """Every spelling a reference may name the registered table ``row`` by, from the row alone:
    its name (as registered and as the model spells it), qualified by its domain, its schema, its
    source's engine ``catalog`` (when known) and the model's own spelling of that catalog, and its
    alias."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name, source_to_catalog

    out: list[tuple[str, ...]] = []
    original = row["table_name"]
    for name in {original, apply_sql_name(original)}:
        out.append((name,))
        if row.get("domain_id"):
            out.append((domain_to_sql_name(row["domain_id"]), name))
        out.append((row["schema_name"], name))
        if catalog is not None:
            out.append((catalog, row["schema_name"], name))
        # The model's own spelling of the source's catalog, the same in every org and
        # environment: a view written once names it so (the demo config's dim_pet reads
        # "pet_store_sqlite"."pet_store"."pets"), while the physical catalog above is
        # prefixed outside the default org's prod. The compiler binds a schema-qualified
        # name whatever catalog it carries (sql_rewrite); this resolves it the same.
        out.append((source_to_catalog(row["source_id"]), row["schema_name"], name))
    if row.get("alias"):
        out.append((apply_sql_name(row["alias"]),))
    return out
