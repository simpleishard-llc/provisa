# Copyright (c) 2026 Kenneth Stott
# Canary: 8e85bc4b-6025-4751-b33f-993d3af79f75
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL 17's types, as both catalog hosts list them (REQ-532): read from the one generated
type table (:data:`provisa.pgcatalog_core.pg17.TYPES`), never a copy of it."""

# Requirements: REQ-532
from __future__ import annotations

from provisa.pgcatalog_core.pg17 import TYPES

#: The two system schemas' oids, as PostgreSQL 17 numbers them.
PG_CATALOG_OID = 11
INFORMATION_SCHEMA_OID = 13283
NAMESPACE_OIDS = {"pg_catalog": PG_CATALOG_OID, "information_schema": INFORMATION_SCHEMA_OID}

#: A pg_catalog type's oid, by its typname.
OIDS_BY_NAME: dict[str, int] = {
    entry[1]: oid for oid, entry in TYPES.items() if entry[0] == "pg_catalog"
}
#: An element type's array type (``_`` and the element's typname), by the element's oid.
ARRAYS: dict[int, int] = {
    entry[10]: oid
    for oid, entry in TYPES.items()
    if entry[4] == "A" and entry[1] == "_" + TYPES[entry[10]][1]
}

#: A code host's column type, by IR type (provisa/codesource/names.py): its PostgreSQL typname.
IR_TYPES: dict[str, str] = {
    "text": "text",
    "double": "float8",
    "bigint": "int8",
    "boolean": "bool",
    "timestamp": "timestamptz",
    "date": "date",
    "numeric": "numeric",
    "json": "json",
    "list": "_text",
}


def type_oid(typname: str) -> int:
    """The oid of pg_catalog's type ``typname``."""
    return OIDS_BY_NAME[typname]


def ir_type_oid(ir_type: str) -> int:
    """The oid of the PostgreSQL type an IR type is listed as."""
    return OIDS_BY_NAME[IR_TYPES[ir_type]]


def typname(oid: int) -> str:
    return TYPES[oid][1]


def format_type(oid: int) -> str:
    """``format_type(oid, NULL)``: the type's SQL name (``bigint``, ``text[]``)."""
    return TYPES[oid][12]


def standard_type_name(oid: int) -> str:
    """information_schema's ``data_type`` of a built-in type: ``ARRAY`` for an array type, else
    its SQL name."""
    return "ARRAY" if TYPES[oid][4] == "A" else TYPES[oid][12]


def is_array(oid: int) -> bool:
    return TYPES[oid][4] == "A"


def storage(oid: int) -> tuple[int, bool, str, str]:
    """A type's (typlen, typbyval, typalign, typstorage): how a column of it is stored."""
    _ns, _name, length, _kind, _category, _notnull, _base, byval, align, kept, *_ = TYPES[oid]
    return length, byval, align, kept


def pg_type_fields(oid: int) -> tuple:
    """A type's (oid, typname, typnamespace, typlen, typtype, typcategory, typnotnull,
    typbasetype, typbyval, typalign, typstorage)."""
    ns, name, length, kind, category, notnull, base, byval, align, kept, *_ = TYPES[oid]
    return (
        oid,
        name,
        NAMESPACE_OIDS[ns],
        length,
        kind,
        category,
        notnull,
        base,
        byval,
        align,
        kept,
    )


# PostgreSQL 17's subscripting functions (pg_type.dat's typsubscript): an array's, a fixed-length
# type's that subscripts as an array of its parts, and jsonb's.
_ARRAY_SUBSCRIPT_HANDLER = 6179
_RAW_ARRAY_SUBSCRIPT_HANDLER = 6180
_JSONB_SUBSCRIPT_HANDLER = 6098
_JSONB_OID = 3802
#: name, point, lseg, box and line.
_RAW_ARRAY_TYPES = frozenset({19, 600, 601, 603, 628})


def subscript_handler(oid: int, category: str, base: int) -> int:
    """pg_type.typsubscript: 0 (written "-") for a type that takes no subscript. A domain
    subscripts as its base type does."""
    subscripted = base or oid
    if subscripted == _JSONB_OID:
        return _JSONB_SUBSCRIPT_HANDLER
    if subscripted in _RAW_ARRAY_TYPES:
        return _RAW_ARRAY_SUBSCRIPT_HANDLER
    return _ARRAY_SUBSCRIPT_HANDLER if category == "A" else 0


def element_type(oid: int) -> int:
    """pg_type.typelem: the element type of an array type (oidvector and int2vector too), as
    PostgreSQL 17 records it; 0 for any other type and for a type PostgreSQL 17 does not ship."""
    entry = TYPES.get(oid)
    return 0 if entry is None or entry[4] != "A" else entry[10]


def pg_type_row(fields: tuple, *, array: int, relid: int = 0) -> tuple:
    """A pg_type row, PostgreSQL 17's columns in order, of a type's :func:`pg_type_fields`;
    ``array`` its typarray, ``relid`` its typrelid (a composite type's relation). No I/O function
    is listed (regproc 0, whose text form is "-")."""
    oid, name, ns, length, kind, category, notnull, base, byval, align, kept = fields
    return (
        oid, name, ns, 10, length, byval, kind, category, False, True, ",", relid,
        subscript_handler(oid, category, base), element_type(oid), array,
        0, 0, 0, 0, 0, 0, 0, align, kept, notnull, base, -1, 0, 0, None, None, None,
    )  # fmt: skip
