# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2c7f19-83ae-4b60-9c41-e6f0a7b3d852
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One GraphQL model read at the top level and through its relationships, for the tests that a
nested value reads as a top-level one does on every engine (REQ-1867, REQ-2171).

Each row of ``public.vals`` is its own parent and its own child, so every read below answers every
row: at the top level, inside a to-one, a to-many, a list nested in a list, and an aggregate's and
a group's ``nodes``."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable, Sequence
from typing import Any

from graphql import parse, validate

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.executor import json_encoders as je

#: A column's name, its registered type and its subtype.
COLUMNS: dict[str, tuple[str, str | None]] = {
    "amount": ("numeric(38,10)", None),
    "price": ("numeric(10,2)", None),
    "free": ("numeric", None),
    "cash": ("numeric(21,4)", "money"),
    "r": ("real", None),
    "f": ("double precision", None),
    "d": ("date", None),
    "ts": ("timestamp", None),
    "tz": ("timestamptz", None),
    "t": ("time", None),
    "ttz": ("text", "timetz"),
    "iv": ("interval", None),
    "bin": ("bytea", None),
    "ok": ("boolean", None),
    "n": ("bigint", None),
    "u": ("uuid", None),
    "txt": ("text", None),
    "js": ("jsonb", None),
}

#: Where a row is read: the query over ``{fields}``, and the rows its answer holds.
PLACES: dict[str, tuple[str, Callable[[Any], list[dict]]]] = {
    "to-one": ("{{ vals {{ parent {{ {fields} }} }} }}", lambda a: [r["parent"] for r in a]),
    "to-many": (
        "{{ vals {{ children {{ {fields} }} }} }}",
        lambda a: [c for r in a for c in r["children"]],
    ),
    "ordered list": (
        "{{ vals {{ children(order_by: [{{id: desc}}]) {{ {fields} }} }} }}",
        lambda a: [c for r in a for c in r["children"]],
    ),
    "one of each in a list": (
        "{{ vals {{ children(distinct_on: [id], order_by: [{{id: asc}}]) {{ {fields} }} }} }}",
        lambda a: [c for r in a for c in r["children"]],
    ),
    "list in a list": (
        "{{ vals {{ children {{ children {{ {fields} }} }} }} }}",
        lambda a: [c for r in a for m in r["children"] for c in m["children"]],
    ),
    "object in a list": (
        "{{ vals {{ children {{ parent {{ {fields} }} }} }} }}",
        lambda a: [m["parent"] for r in a for m in r["children"]],
    ),
    "nodes": ("{{ valsAggregate {{ nodes {{ {fields} }} }} }}", lambda a: a["nodes"]),
    "a node's list": (
        "{{ valsAggregate {{ nodes {{ children {{ {fields} }} }} }} }}",
        lambda a: [c for r in a["nodes"] for c in r["children"]],
    ),
}
TOP = "{{ vals {{ {fields} }} }}"


def model(columns: Sequence[str]) -> tuple[Any, Any]:
    """The schema and the context of ``vals`` with ``columns``."""
    names = ["id", "parent_id", *columns]
    typed = {"id": ("integer", None), "parent_id": ("integer", None), **COLUMNS}

    def relationship(field: str, source: str, target: str, cardinality: str) -> dict:
        return {
            "id": f"vals-{field}",
            "source_table_id": 1,
            "target_table_id": 1,
            "source_column": source,
            "target_column": target,
            "cardinality": cardinality,
            "graphql_alias": field,
        }

    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "vals",
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {"column_name": c, "visible_to": ["admin"], "subtype": typed[c][1]}
                    for c in names
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[
            relationship("parent", "parent_id", "id", "many-to-one"),
            relationship("children", "id", "parent_id", "one-to-many"),
        ],
        column_types={
            1: [ColumnMetadata(c, typed[c][0], True, subtype=typed[c][1]) for c in names]
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "sales", "description": "Sales"}],
    )
    return generate_schema(si), build_context(si)


def statement(built: tuple[Any, Any], query: str) -> tuple[Any, str]:
    """``query`` compiled, and its physical statement in PostgreSQL's SQL."""
    from tests.sql_text import rewrite_semantic_to_physical

    schema, ctx = built
    document = parse(query)
    refused = validate(schema, document)
    assert not refused, refused
    (root,) = compile_query(document, ctx)
    return root, rewrite_semantic_to_physical(root.sql, ctx)


def _no_number(constant: str) -> Any:  # noqa: ANN401 -- never returns
    raise ValueError(f"the answer holds {constant}, a number JSON cannot carry")


def answer(root: Any, batches: Any) -> Any:
    """The field's JSON, as the encoder writes it of an engine's result. The engine's JSON written
    as its bytes (REQ-2404) holds the values the encoder's own reading of it does."""

    def written(written_by: str | None) -> Any:
        if "Aggregate" in root.root_field:
            body = je.graphql_aggregate(batches, root.columns, "aggregate", written_by)
        else:
            body = je.graphql_field(batches, root.columns, written_by=written_by).body
        return json.loads(body, parse_constant=_no_number)

    as_written, read = written("postgres"), written(None)
    assert as_written == read
    return as_written


def differences(
    columns: Sequence[str], run: Callable[[Any, str], Any], places: Sequence[str] = tuple(PLACES)
) -> list[str]:
    """Each value that reads otherwise nested than at the top level: ``run`` answers a compiled
    root field's physical statement with the encoder's batches. One line per column, row and
    place."""
    built = model(columns)
    fields = " ".join(["id", *columns])
    root, sql = statement(built, TOP.format(fields=fields))
    top = {r["id"]: r for r in answer(root, run(root, sql))}
    assert top, "the table holds no row"
    said = []
    for place in places:
        query, rows_of = PLACES[place]
        for column in columns:
            # A column of its own statement: an engine that refuses one answers the others.
            root, sql = statement(built, query.format(fields=f"id {column}"))
            try:
                # A value that is not JSON leaves its relationship as text, which holds no row.
                rows = rows_of(answer(root, run(root, sql)))
                read = {r["id"] for r in rows}
            except Exception as error:  # noqa: BLE001 -- a refusal is a difference, and is named
                said.append(f"{column} [{place}]: {type(error).__name__}: {str(error)[:200]}")
                continue
            assert read == set(top), place
            for row in rows:
                held, want = row[column], top[row["id"]][column]
                if not (held == want and type(held) is type(want)) and not _same_number(
                    held, want, real=COLUMNS[column][0] == "real"
                ):
                    said.append(f"{column} #{row['id']} [{place}]: {held!r}, top level {want!r}")
    return said


def _same_number(a: Any, b: Any, *, real: bool) -> bool:  # noqa: ANN401 -- a JSON value
    """A finite float reads as a number, not as its text: 1e-05 is 0.00001. A real is the number
    it holds: the encoder widens an engine's Arrow real (0.10000000149011612), and the nested form
    is PostgreSQL's, its own digits (0.1)."""
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (a, b)):
        return False
    return a == b or (real and struct.pack("f", a) == struct.pack("f", b))


def nested_values(column: str, run: Callable[[Any, str], Any], place: str = "to-many") -> dict:
    """Each row's nested value of ``column``, by its id."""
    query, rows_of = PLACES[place]
    root, sql = statement(model([column]), query.format(fields=f"id {column}"))
    return {r["id"]: r[column] for r in rows_of(answer(root, run(root, sql)))}
