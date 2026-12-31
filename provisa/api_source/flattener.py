# Copyright (c) 2026 Kenneth Stott
# Canary: 4f17878b-3843-4602-9076-94d664cce22e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Response flattening: API response data -> row dicts (Phase U)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any

from provisa.api_source.models import ApiColumn, ApiColumnType
from provisa.api_source.normalizers import get_normalizer

# Requirements: REQ-295, REQ-297, REQ-299, REQ-316, REQ-2087


def _navigate_path(
    data: object,  # object-ok: arbitrary JSON payload from API responses
    path: str | None,
) -> object:  # object-ok: arbitrary JSON payload from API responses
    """Navigate to a nested value via dot-notation path.

    e.g. "data.users" navigates data["data"]["users"].
    """
    if not path:
        return data
    parts = path.split(".")
    current = data
    for part in parts:
        if isinstance(current, dict):
            current = current[part]
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        else:
            raise KeyError(
                f"Cannot navigate path {path!r}: {part!r} not found in {type(current).__name__}"
            )
    return current


# The lexical forms of a boolean an answer gives as text (xsd:boolean's four: a SPARQL binding's
# value is always a string).
_BOOLEAN_TEXT = {"true": True, "1": True, "false": False, "0": False}


def _boolean(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in _BOOLEAN_TEXT:
        return _BOOLEAN_TEXT[value.strip().lower()]
    if isinstance(value, int):
        return bool(value)
    raise ValueError("not a boolean")


def _extract_value(row: dict, col: ApiColumn, json_values: bool) -> object:
    """Extract and coerce a single column value from a row dict. ``json_values``: a jsonb
    column's value is the JSON value itself, not its text. A value its column's type does not
    hold is refused naming the column and the type (REQ-2087)."""
    value = row.get(col.name)
    if value is None:
        return None
    try:
        return _coerced(value, col, json_values)
    except (ValueError, TypeError, OverflowError):
        pass  # refused below, where Python's own error is no longer the context of the refusal
    raise ValueError(f"column {col.name!r} was given a value that is not of type {col.type.value}")


def _coerced(
    value: Any,  # noqa: ANN401 -- any JSON value of an API's response
    col: ApiColumn,
    json_values: bool,
) -> object:
    """``value`` as a column of ``col``'s type holds it; Python's error where it cannot."""
    if col.type == ApiColumnType.jsonb and json_values:
        return value
    if col.type == ApiColumnType.jsonb:
        # Objects and arrays stored as JSON strings for JSONB
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        return str(value)
    if col.type == ApiColumnType.integer:
        return int(value)
    if col.type == ApiColumnType.number:
        return float(value)
    if col.type == ApiColumnType.boolean:
        return _boolean(value)
    if col.type == ApiColumnType.date:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    if col.type == ApiColumnType.timestamp:
        # A timestamp has no zone: one given with an offset is that instant in UTC, as a
        # timestamp column lands one (ir_arrow.arrow_value).
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
        return stamp
    return str(value)


def flatten_item(item: dict, columns: list[ApiColumn], *, json_values: bool = False) -> dict:
    """One response item as a row: each declared column's value, extracted and coerced; a jsonb
    column's its JSON text, or with ``json_values`` the JSON value itself."""
    return {col.name: _extract_value(item, col, json_values) for col in columns}


def flatten_response(  # REQ-295, REQ-297, REQ-299, REQ-316
    data: object,  # object-ok: arbitrary JSON payload from API responses
    root_path: str | None,
    columns: list[ApiColumn],
    response_normalizer: str | None = None,
    *,
    json_values: bool = False,
) -> list[dict]:
    """Flatten API response data into row dicts suitable for PG insertion.

    If response_normalizer is set, applies it before root_path navigation.
    Navigates to root_path, then for each item extracts column values.
    Primitives become native values; objects/arrays become JSON strings, or with ``json_values``
    stay the JSON values they are (a code source's json field, REQ-2267).
    """
    if response_normalizer:
        # Normalizer returns ready-made row dicts; skip root navigation.
        items = get_normalizer(response_normalizer)(data)
        return [
            flatten_item(item, columns, json_values=json_values)
            for item in items
            if isinstance(item, dict)
        ]

    root = _navigate_path(data, root_path)

    # Map-shaped response (e.g. {"available": 3, "sold": 12}): register.py's _schema_to_columns
    # registers a fixed {status, count} column pair for an additionalProperties schema, since the
    # response has no fixed property names. Flatten to one row per key/value pair to match.
    _col_names = {c.name for c in columns}
    if (
        isinstance(root, dict)
        and _col_names == {"status", "count"}
        and all(not isinstance(v, (dict, list)) for v in root.values())
    ):
        items = [{"status": k, "count": v} for k, v in root.items()]
    elif isinstance(root, dict):
        items = [root]
    elif isinstance(root, list):
        items = root
    else:
        raise ValueError(
            f"Expected dict or list at root path {root_path!r}, got {type(root).__name__}"
        )

    return [
        flatten_item(item, columns, json_values=json_values)
        for item in items
        if isinstance(item, dict)
    ]
