# Copyright (c) 2026 Kenneth Stott
# Canary: 3b725ea5-23a0-48ae-8720-bab605fcad7f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ontology schema's Class tables (REQ-2163).

Each Class term a served table is grounded in (its ``class_term_id``) is a table of the ontology
schema, and each Property term bound to a column of one of those tables is a column of it. The
table is a view, generated with the model and never stored: the union of the Class's tables, one
branch per table, each row an instance from one table, with ``_source_table`` naming that table.
A Property column a table does not bind is null on its rows; one bound to several columns of a
table is a list of them. A Property's columns of differing types are read as their common
supertype (provisa.compiler.supertype).

A table that requires a parameter gives the Class no rows (REQ-1986): it cannot be read whole, so
it is no branch of the union, and the Class is read and counted without a value for it. It stays
grounded in the Class and is read by its own name. A table whose parameters are all optional is a
branch as any other.

Read rights are the bound tables' own. A reader is served a Class column when it is served one of
the columns it is bound to, and reads the view through a body made for it (:func:`reader_body`):
a branch for each table it is served a column of, with each column it is not served there read as
null. That body is then governed as any view's is, so each table's masks and row rules apply.

A Class that cannot be offered -- its name, or one of its Properties', gives no identifier, or two
of its Properties give one, or it takes a definition table's GraphQL name (``_terms`` is
``on_terms``, as a Class "terms" would be), or each of its tables requires a parameter -- is
refused by itself, naming why; every other Class is served.
"""

# Requirements: REQ-2163, REQ-1986

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from sqlglot import exp

from provisa.compiler.naming import apply_sql_name, ontology_name, semantic_relation_names
from provisa.compiler.supertype import common_supertype
from provisa.core.domain_policy import trusted_mark
from provisa.core.parameters import missing_parameters
from provisa.core.pg_data_type import pg_data_type

#: The column naming the table an instance comes from. Underscored, as system fields are, so no
#: Property's column takes it.
SOURCE_TABLE_COLUMN = "_source_table"

#: The ontology schema's definition tables, in the order their views are created: _domains
#: first, since the others read each term's domains from it.
DEFINITION_TABLES: tuple[str, ...] = (
    "_terms",
    "_term_refs",
    "_term_edges",
    "_domains",
    "_experts",
    "_axioms",
    "_closure",
)

#: Served columns of a table by id: None when every column is served.
Served = Callable[[int], "frozenset[str] | None"]


#: Ids of no registered table (registered ids are positive) lie below zero, each kind in its own
#: range so no id of one kind is ever read as another's; :func:`table_id_kind` decides which.
#: Class tables: (CLASS_TABLE_ID_FLOOR, 0). Action relations (REQ-1679):
#: [ACTION_TABLE_ID_FLOOR, CLASS_TABLE_ID_FLOOR).
CLASS_TABLE_ID_FLOOR = -(1 << 40)
_ACTION_DIGESTS = 1 << 31
ACTION_TABLE_ID_FLOOR = CLASS_TABLE_ID_FLOOR - _ACTION_DIGESTS

REGISTERED_TABLE = "registered"
CLASS_TABLE = "class"
ACTION_RELATION = "action"


def table_id_kind(table_id: int) -> str | None:
    """Which kind of table ``table_id`` belongs to: a registered table, a Class table or an
    action's relation; None for an id in no kind's range."""
    if table_id > 0:
        return REGISTERED_TABLE
    if CLASS_TABLE_ID_FLOOR < table_id < 0:
        return CLASS_TABLE
    if ACTION_TABLE_ID_FLOOR <= table_id < CLASS_TABLE_ID_FLOOR:
        return ACTION_RELATION
    return None


def class_table_id(term_id: int) -> int:
    """A Class table's id: never a registered table's, which are positive, nor an action's."""
    if not 0 < term_id < -CLASS_TABLE_ID_FLOOR:
        raise ValueError(f"term id {term_id} is outside the Class table id range")
    return -term_id


def action_table_id(digest: int) -> int:
    """An action relation's id from a 31-bit ``digest`` of its name: below every Class id."""
    if not 0 <= digest < _ACTION_DIGESTS:
        raise ValueError(f"action digest {digest} is outside the action relation id range")
    return CLASS_TABLE_ID_FLOOR - 1 - digest


def class_view_key(row: dict[str, Any]) -> str:
    """A Class table's key in the view map: ``ontology.<name>``, so it is read only where the
    ontology schema is named (provisa.compiler.view_expand), never in place of a table that shares
    its name."""
    return f"{row['schema_name']}.{row['table_name']}"


def is_class_table_id(table_id: int) -> bool:
    """Whether ``table_id`` is a Class table's (:func:`class_table_id`)."""
    return table_id_kind(table_id) == CLASS_TABLE


def _relation(table: dict) -> str:
    """The semantic name a view's SQL gives ``table``: domain-qualified."""
    return semantic_relation_names(
        table["domain_id"], apply_sql_name(table.get("alias") or table["table_name"])
    )[0]


def _column(name: str, data_type: str, *, is_list: bool) -> dict[str, Any]:
    """A Class column, in the shape a registered table's column takes."""
    return {
        "column_name": name,
        "data_type": f"array({data_type})" if is_list else data_type,
        "visible_to": [],
        "masks": [],
        "alias": None,
        "description": None,
        "path": None,
        "is_primary_key": False,
        "object_fields": [],
        "native_filter_type": None,
        "native_filter_required": None,
        "required_by_steward": False,
        "scope": "domain",
        "epoch_unit": None,
        "array_depth": 1 if is_list else 0,
        "element_type": data_type if is_list else None,
        "native_type": f"array({data_type})" if is_list else None,
        "native_platform": None,
        "fake": None,
        "fake_stable": False,
        "fake_stable_version": None,
        "synthetic_rule": None,
        "fake_why": None,
        "embedding": False,
        "embedding_model": None,
    }


def _row(term_id: int, name: str, columns: list[dict], bindings: list[dict]) -> dict[str, Any]:
    """A Class table, in the shape a registered view's row takes."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    return {
        "id": class_table_id(term_id),
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": ONTOLOGY_DOMAIN_ID,
        "schema_name": ONTOLOGY_DOMAIN_ID,
        "table_name": name,
        "alias": None,
        "description": None,
        "unique_constraints": [],
        "l1_cluster": None,
        "l2_cluster": None,
        "l3_cluster": None,
        "enable_aggregates": False,
        "enable_group_by": False,
        "view_sql": None,
        "dq_contract": None,
        "profiler_source_id": None,
        "live": {},
        "push_debounce_quiet": 0.0,
        "push_debounce_max_delay": 5.0,
        "cache_ttl": None,
        "row_materialize": False,
        "role_ttl": {},
        "replicate": None,
        "load_protected": None,
        "region": None,
        "withdrawn": False,
        "off_peak_window": None,
        "off_peak_tz": None,
        "file_glob": None,
        "source_file_column": None,
        "delta": None,
        "table_format": None,
        "change_signal": None,
        "watermark_column": None,
        "probe_type": None,
        "freshness_command": None,
        "pagination": None,
        "landing_filter": None,
        "read_wait": None,
        "freshness_gate": None,
        "query_template": None,
        "business_key": None,
        "valid_time": None,
        "recorded_time": None,
        "mv_refresh_interval": 300,
        "mv_allowed_lateness": 0.0,
        "write_grants": [],
        "columns": columns,
        # What the Class is the union of: each bound table, and the columns each Class column
        # reads there with their types.
        "class_term_id": term_id,
        "class_bindings": bindings,
        "computed_columns": [],  # REQ-2378: every column of it is bound
    }


def class_tables(
    tables: list[dict],
    groundings: dict[int, int],
    terms: dict[int, str],
    refs: list[tuple[int, int, str]],
) -> tuple[list[dict], dict[int, str]]:
    """The Class tables of a model: ``(tables, refused)``.

    ``tables`` are the served tables; ``groundings`` the Class term of each table grounded in one
    (its ``class_term_id``), served or not; ``terms`` the name of every term in service; ``refs``
    each (term, table, column) binding. ``refused`` maps each Class term that cannot be offered to
    why."""
    by_class: dict[int, list[dict]] = {}
    for table in tables:
        term_id = groundings.get(table["id"])
        if term_id is not None and term_id in terms:
            by_class.setdefault(term_id, []).append(table)
    bound: dict[int, dict[str, list[int]]] = {}
    for term_id, table_id, column in refs:
        if term_id in terms:
            bound.setdefault(table_id, {}).setdefault(column, []).append(term_id)

    result: list[dict] = []
    refused: dict[int, str] = {}
    named: dict[str, int] = {}
    for term_id in sorted(by_class):
        reason, row = _class_table(term_id, terms, by_class[term_id], bound)
        if row is not None and row["table_name"] in named:
            other = terms[named[row["table_name"]]]
            reason = f"Class {terms[term_id]!r} and Class {other!r} both name the table {row['table_name']!r}"
        if reason is not None:
            refused[term_id] = reason
            continue
        assert row is not None
        named[row["table_name"]] = term_id
        result.append(row)
    return result, refused


def _class_table(
    term_id: int,
    terms: dict[int, str],
    grounded: list[dict],
    bound: dict[int, dict[str, list[int]]],
) -> tuple[str | None, dict | None]:
    """One Class's table, or why it cannot be offered."""
    name = ontology_name(terms[term_id])
    if name is None:
        return f"Class {terms[term_id]!r} gives no table name", None
    if f"_{name}" in DEFINITION_TABLES:
        # REQ-2163: a field name drops the underscore, so it would be the definition table's
        # root field (on_terms) and type in the SDL.
        return f"Class {terms[term_id]!r} names the field the ontology table _{name} takes", None
    # What a whole read of each table is refused for: the one rule, asked with no value given.
    required = {t["id"]: missing_parameters(t["columns"], None, lambda _c: False) for t in grounded}
    readable = [t for t in grounded if not required[t["id"]]]
    if not readable:
        why = "; ".join(
            f"{_relation(t)} requires {', '.join(required[t['id']])}"
            for t in sorted(grounded, key=lambda t: t["id"])
        )
        return (
            f"Class {terms[term_id]!r} has no table that is read without a parameter: {why}",
            None,
        )
    properties: dict[str, int] = {}
    per_table: list[tuple[dict, dict[str, list[tuple[str, str]]]]] = []
    for table in sorted(readable, key=lambda t: t["id"]):
        types = {c["column_name"]: c.get("data_type") or "varchar" for c in table["columns"]}
        reads: dict[str, list[tuple[str, str]]] = {}
        for column in [c["column_name"] for c in table["columns"]]:
            for prop in bound.get(table["id"], {}).get(column, []):
                prop_name = ontology_name(terms[prop])
                if prop_name is None:
                    return (
                        f"Property {terms[prop]!r} of Class {terms[term_id]!r} gives no column name",
                        None,
                    )
                if prop_name == SOURCE_TABLE_COLUMN.lstrip("_"):
                    # A field name drops the underscore, so it would be _source_table's field.
                    return (
                        f"Property {terms[prop]!r} of Class {terms[term_id]!r} names the field "
                        f"the column {SOURCE_TABLE_COLUMN!r} takes"
                    ), None
                if properties.setdefault(prop_name, prop) != prop:
                    return (
                        f"Properties {terms[properties[prop_name]]!r} and {terms[prop]!r} of Class "
                        f"{terms[term_id]!r} both name the column {prop_name!r}"
                    ), None
                reads.setdefault(prop_name, []).append((column, types[column]))
        per_table.append((table, reads))
    columns = [_column(SOURCE_TABLE_COLUMN, "varchar", is_list=False)]
    for prop_name in sorted(properties):
        bound_types = [t for _, reads in per_table for _, t in reads.get(prop_name, [])]
        is_list = any(len(reads.get(prop_name, [])) > 1 for _, reads in per_table)
        columns.append(_column(prop_name, common_supertype(bound_types), is_list=is_list))
    bindings = [
        {
            "table_id": table["id"],
            "relation": _relation(table),
            "columns": {p: [list(r) for r in rs] for p, rs in reads.items()},
        }
        for table, reads in per_table
    ]
    return None, _row(term_id, name, columns, bindings)


def served_class_columns(row: dict, served: Served) -> frozenset[str]:
    """The columns of the Class table ``row`` a reader is served: each one bound to a column it is
    served in one of the tables, and ``_source_table`` when it is served any of them."""
    result: set[str] = set()
    for binding in row["class_bindings"]:
        visible = served(binding["table_id"])
        reads = {
            p for p, rs in binding["columns"].items() if any(_is_served(c, visible) for c, _ in rs)
        }
        if visible is None or visible:
            result.add(SOURCE_TABLE_COLUMN)
        result |= reads
    return frozenset(result)


def _is_served(column: str, visible: frozenset[str] | None) -> bool:
    return visible is None or column in visible


def _read(reads: list[list[str]], column: dict, visible: frozenset[str] | None) -> exp.Expr:
    """One branch's expression for one Class column."""
    data_type = column["element_type"] or column["data_type"]
    to = pg_data_type(data_type)

    def cast(name: str, of_type: str) -> exp.Expr:
        read = exp.column(name, quoted=True)
        return read if of_type == data_type else exp.cast(read, to.copy())

    served = [cast(c, t) for c, t in reads if _is_served(c, visible)]
    if column["array_depth"]:
        if not served:
            listed = exp.DataType(this=exp.DataType.Type.ARRAY, expressions=[to], nested=True)
            return exp.cast(exp.null(), listed)
        return exp.Array(expressions=served)
    return served[0] if served else exp.cast(exp.null(), to)


def reader_tree(row: dict, served: Served) -> exp.Expr:
    """The SQL a reader reads the Class table ``row`` through: a branch for each of its tables the
    reader is served a column of, reading each column it is not served there as null. A reader
    served none of them reads no rows, and is served none of the Class's columns either
    (:func:`served_class_columns`), so a statement naming one is refused as for any table.
    Built as a tree (REQ-913)."""
    branches: list[exp.Query] = []
    for binding in row["class_bindings"]:
        visible = served(binding["table_id"])
        if visible is not None and not visible:
            continue
        relation = binding["relation"]
        items = [exp.alias_(exp.Literal.string(relation), SOURCE_TABLE_COLUMN, quoted=True)]
        for column in row["columns"][1:]:
            reads = binding["columns"].get(column["column_name"], [])
            items.append(
                exp.alias_(_read(reads, column, visible), column["column_name"], quoted=True)
            )
        branches.append(exp.select(*items).from_(exp.to_table(relation, dialect="postgres")))
    if not branches:
        nulls = [
            exp.alias_(_read([], c, None), c["column_name"], quoted=True) for c in row["columns"]
        ]
        none = exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))
        return exp.select(*nulls).where(none)
    body = branches[0]
    for branch in branches[1:]:
        body = exp.union(body, branch, distinct=False)
    return body


#: REQ-2515: on a table reference a GRAPH_TABLE was written out as: the view key of the Class whose
#: rows of the table it reads.
IN_CLASS = trusted_mark("provisa_in_class")


def member_value(
    row: Mapping[str, Any], table_id: int, column: str, is_served: Callable[[str], bool]
) -> exp.Expr:  # REQ-2515
    """What ``column`` of the Class table ``row`` is on a row of its table ``table_id``, as the
    Class's own branch of that table reads it (:func:`reader_tree`): over the table's stored
    columns, those ``is_served`` says the reader is not served read as null."""
    (binding,) = (b for b in row["class_bindings"] if b["table_id"] == table_id)
    if column == SOURCE_TABLE_COLUMN:
        return exp.Literal.string(binding["relation"])
    (of_class,) = (c for c in row["columns"] if c["column_name"] == column)
    reads = binding["columns"].get(column, [])
    return _read(reads, of_class, frozenset(c for c, _type in reads if is_served(c)))


def reader_body(row: dict, served: Served) -> str:
    """:func:`reader_tree`, written once for the view it is the body of."""
    return reader_tree(row, served).sql(dialect="postgres")


def whole_body(row: dict) -> str:
    """The Class table's SQL read whole: what a read for no role (a build) reads."""
    return reader_body(row, lambda _table_id: None)
