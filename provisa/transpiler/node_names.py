# Copyright (c) 2026 Kenneth Stott
# Canary: cc957f38-2588-4728-ac88-1fb0103c2af0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL names of a type node and a call node, read from the nodes (REQ-913).

A decision about a statement reads its tree, never the text ``.sql()`` renders of it. Where the
decision is "is this one of these types", ``exp.DataType.is_type`` answers it; where a catalog
table keyed by PostgreSQL's names is consulted, or a message names the type or the call, the name
comes from here.

SQLGlot mechanisms considered: ``DataType.is_type`` compares nodes, but builds each operand
without a dialect and compares a user-defined type's whole node, so it cannot say *which* name a
type has. ``Func.sql_name()`` names a parser class, not PostgreSQL's function
(``ExplodingGenerateSeries`` for generate_series); the Postgres generator renames those in
closures (``rename_func``) that cannot be read back. So the type's name is its enum through the
Postgres generator's ``TYPE_MAPPING`` (the table the generator itself names types by), a
user-defined type's identifiers, an object identifier's own name; and a call's is its own name,
or its class's PostgreSQL name below.
"""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot.expressions as exp
from sqlglot.dialects.postgres import Postgres

_T = exp.DataType.Type

#: The parser classes PostgreSQL calls by another name than ``sql_name()`` gives: the names the
#: Postgres generator writes them by.
_PG_CALL_NAMES: dict[type[exp.Func], str] = {
    exp.ExplodingGenerateSeries: "generate_series",
    exp.GenerateSeries: "generate_series",
    exp.Explode: "unnest",
    exp.GroupConcat: "string_agg",
    exp.TimestampTrunc: "date_trunc",
    exp.StrPosition: "position",
    exp.TimeToStr: "to_char",
}


def _identifier(node: exp.Expr) -> str:
    name = node.name
    return f'"{name}"' if isinstance(node, exp.Identifier) and node.quoted else name


def _params(data_type: exp.DataType) -> list[str]:
    """A type's size parameters (``varchar(10)``'s 10), each a literal or a word (``max``)."""
    params = []
    for param in data_type.expressions:
        if not isinstance(param, exp.DataTypeParam):
            raise TypeError(f"not a type parameter: {param!r}")
        params.append(param.name)
    return params


def pg_type_name(data_type: exp.DataType, *, sized: bool = False) -> str:
    """The lowercase PostgreSQL name of the type ``data_type``: ``int``, ``timestamptz``,
    ``pg_catalog.regclass``, ``"char"``, ``text[]``. ``sized`` keeps its size parameters
    (``varchar(10)``, ``decimal(10, 2)``, ``interval day``), as a cast says them."""
    this = data_type.this
    if isinstance(this, exp.Interval):  # interval day, interval day to second
        unit = this.args.get("unit")
        if not sized or unit is None:
            return "interval"
        spans = [unit.this, unit.expression] if isinstance(unit, exp.IntervalSpan) else [unit]
        return "interval " + " to ".join(s.name.lower() for s in spans)
    if isinstance(this, str):  # an object identifier or pseudo type: regclass, cstring
        return this.lower()
    if this == _T.ARRAY:
        if not data_type.expressions:
            return "array"
        return f"{pg_type_name(data_type.expressions[0], sized=sized)}[]"
    if this == _T.USERDEFINED:
        kind = data_type.args.get("kind")
        if kind is None:
            # sqlglot's coercion of a user-defined type with another keeps the type, not its name
            raise TypeError(f"a user-defined type without its name: {data_type!r}")
        if isinstance(kind, str):  # a type built by its name (DataType.build(..., udt=True))
            name = kind.lower()
        else:
            parts = kind.flatten() if isinstance(kind, exp.Dot) else [kind]
            name = ".".join(_identifier(p) for p in parts).lower()
    else:
        params = data_type.expressions
        if this in (_T.DOUBLE, _T.FLOAT) and params:
            name = "float"  # PostgreSQL's float(p), which it reads as real or double
        else:
            name = Postgres.Generator.TYPE_MAPPING.get(this, str(this.value)).lower()
        if sized and params and this == _T.INTERVAL:
            return f"{name} {', '.join(_params(data_type))}"
    if data_type.args.get("nested"):
        return name  # a struct's or map's members, which type annotation infers, are no sizes
    if sized and data_type.expressions:
        return f"{name}({', '.join(_params(data_type))})"
    return name


def pg_call_name(call: exp.Func) -> str:
    """The lowercase PostgreSQL name of the function ``call`` calls, without its schema."""
    if isinstance(call, exp.Anonymous):
        return call.name.lower()
    return _PG_CALL_NAMES.get(type(call)) or call.sql_name().lower()
