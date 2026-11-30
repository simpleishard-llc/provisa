#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: b92ec75f-5e15-49f4-8601-e0730f95b447
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Build provisa/govdata/catalog_metadata.json (REQ-1798) from the govdata engine's
*-schema.yaml files — a static, checked-in snapshot of schema/table descriptions so
search_govdata_subjects can do real keyword matching (e.g. "inflation" -> the econ
schema's `inflation_metrics`/`metro_cpi` tables) without a live askamerica connection
or the sibling Java repo being present at runtime.

Re-run this whenever the adapter bundle pin moves (provisa/runtime_deps/pgwire_bundles.py),
against the schema YAML of THAT release, not of the adapter repo's working tree, which may
describe schemas the pinned bundle does not serve:

    git -C <calcite repo> archive <release tag> govdata/src/main/resources | tar -x -C <dir>
    python3 scripts/build_govdata_catalog.py <dir>/govdata/src/main/resources

A unit test holds the result to the schemas recorded for the pinned bundle
(provisa/govdata/bundle_schemas.json). It is not part of the app's runtime or CI (the
sibling repo isn't guaranteed to be checked out everywhere Provisa runs).

Usage: python3 scripts/build_govdata_catalog.py <govdata resources dir>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

OUT_PATH = Path(__file__).resolve().parent.parent / "provisa" / "govdata" / "catalog_metadata.json"


def _tables_from(doc: dict, key: str) -> list[dict]:
    out = []
    for entry in doc.get(key) or []:
        if not isinstance(entry, dict) or "name" not in entry:
            continue
        comment = entry.get("comment") or ""
        out.append({"name": entry["name"], "comment": " ".join(comment.split())})
    return out


def build(src_dir: Path) -> dict[str, dict]:
    catalog: dict[str, dict] = {}
    for schema_yaml in sorted(src_dir.glob("*/*-schema.yaml")):
        with open(schema_yaml) as f:
            doc = yaml.safe_load(f)
        if not isinstance(doc, dict):
            continue
        schema_name = schema_yaml.stem.removesuffix("-schema")
        comment = doc.get("comment") or ""
        tables = _tables_from(doc, "tables") + _tables_from(doc, "partitionedTables")
        if not comment and not tables:
            continue
        catalog[schema_name] = {"comment": " ".join(comment.split()), "tables": tables}
    return catalog


def main() -> None:
    parser = argparse.ArgumentParser(description="Build provisa/govdata/catalog_metadata.json.")
    parser.add_argument(
        "src_dir", type=Path, help="the govdata resources dir of the pinned release's schema YAML"
    )
    src_dir = parser.parse_args().src_dir
    if not src_dir.is_dir():
        raise SystemExit(f"govdata resources dir not found: {src_dir}")
    catalog = build(src_dir)
    OUT_PATH.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n")
    n_tables = sum(len(v["tables"]) for v in catalog.values())
    print(f"Wrote {OUT_PATH} — {len(catalog)} schemas, {n_tables} tables.")


if __name__ == "__main__":
    main()
