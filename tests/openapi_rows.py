# Copyright (c) 2026 Kenneth Stott
# Canary: 508f58be-34d2-4aa1-90c7-4891a2897ff4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an OpenAPI description of a table's row says of its columns, for the REST and JSON:API
descriptions alike."""

from __future__ import annotations


def admits_null(spec: dict, columns: tuple[str, ...]) -> dict[str, bool]:
    """Whether each of ``columns`` admits null in the schema of the row ``spec`` answers a GET
    with, inline or among the components. JSON:API describes a row as a resource: its attributes,
    and beside them, when it is no attribute, the column its id is (REQ-1929)."""
    from jsonschema import Draft202012Validator

    def _rows(node: object) -> list[dict]:
        if isinstance(node, list):
            return [found for item in node for found in _rows(item)]
        if not isinstance(node, dict):
            return []
        held = node.get("properties")
        if isinstance(held, dict) and "attributes" in held:
            held = {"id": held["id"], **held["attributes"]["properties"]}
        here = [held] if isinstance(held, dict) and set(columns) <= set(held) else []
        return here + [found for item in node.values() for found in _rows(item)]

    answers = [
        found
        for path in spec["paths"].values()
        if "get" in path
        for found in _rows(path["get"]["responses"]["200"])
    ]
    row = [*answers, *_rows(spec.get("components"))][0]
    return {c: Draft202012Validator(row[c]).is_valid(None) for c in columns}
