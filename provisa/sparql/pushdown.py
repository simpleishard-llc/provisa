# Copyright (c) 2026 Kenneth Stott
# Canary: 8037d943-7414-4c30-b539-23819ae009be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's conditions, ORDER BY and LIMIT on a SPARQL table, pushed into the table's SELECT
(REQ-2138, REQ-2490), so the endpoint answers only the rows the statement can read.

Pushed: the top-level AND conjuncts of the WHERE of the one SELECT reading the table (no join),
each a comparison or IN of one column with literals -- a text column by equality (``STR(?v)``, so
an IRI and a literal compare by their text, as their rows hold them), a number by any comparison,
a boolean by equality. The conditions stay in the statement and are applied again to the rows,
so a pushed condition only ever narrows what is fetched.

The SELECT's ORDER BY is pushed when every key is a plain column of the table (by its name, the
output it names first, or an ordinal) that the endpoint orders as the engine does: a number, a
boolean, or a date by its ISO text. Text (the engine's collation) and a timestamp (SPARQL cannot
order one with a zone against one without) are not, and then nothing of the sort is. SPARQL puts
an unbound value first ascending and last descending, so each key is preceded by one placing its
nulls where the statement does (``nulls_first``, PostgreSQL's place when unstated). A grouping,
aggregating or de-duplicating SELECT orders rows of another shape, so its sort is not pushed.

The LIMIT is pushed only when every conjunct was, the SELECT groups, aggregates and de-duplicates
nothing, and either orders nothing or its whole ORDER BY was pushed. The statement keeps its own
ORDER BY, LIMIT and OFFSET and applies them to the rows fetched, so an OFFSET is never sent: the
endpoint sends the first OFFSET + LIMIT rows, which the statement then skips and limits. An OFFSET
with no pushed ORDER BY keeps the LIMIT back.

The table's own SELECT becomes a subquery: ``SELECT * WHERE { { <its SELECT> } FILTER(...) }
ORDER BY ... LIMIT n``, its PREFIX and BASE declarations kept in front.
"""

# Requirements: REQ-2138, REQ-2490

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, NamedTuple

from sqlglot import exp

from provisa.api_source.models import ApiColumnType, ApiEndpoint
from provisa.codehost.residual import conjuncts, predicate
from provisa.compiler.governed_relation import inline

#: The form field a SPARQL 1.1 query is posted under, and the argument a narrowed query is
#: sent as (``caller.prepare_call``): part of the call, so the answer is kept under it.
QUERY_ARG = "query"

_SQL_OPS = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_NUMBERS = (ApiColumnType.integer, ApiColumnType.number)
_PROLOGUE = re.compile(
    r"\A(?:\s*(?:#[^\n]*\n|PREFIX\s+[\w.-]*:\s*<[^>]*>|BASE\s+<[^>]*>))*\s*", re.IGNORECASE
)


def _text(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _term(kind: ApiColumnType, value: Any) -> str | None:
    """``value`` as a SPARQL term a column of ``kind`` compares with, or None when it is not one."""
    if kind == ApiColumnType.string:
        return _text(value) if isinstance(value, str) else None
    if kind in _NUMBERS:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            return None
        return repr(value) if isinstance(value, float) else str(value)
    if kind == ApiColumnType.boolean and isinstance(value, bool):
        return "true" if value else "false"
    return None


def pushed_filter(var: str, kind: ApiColumnType, op: str, value: Any) -> str | None:
    """The FILTER expression of one pushed conjunct, or None when it is not pushed."""
    if kind not in _NUMBERS and op not in ("eq", "ne", "in"):
        return None
    subject = f"STR(?{var})" if kind == ApiColumnType.string else f"?{var}"
    if op == "in":
        terms = [_term(kind, v) for v in value]
        if not terms or None in terms:
            return None
        return f"{subject} IN ({', '.join(t for t in terms if t is not None)})"
    term = _term(kind, value)
    sql_op = _SQL_OPS.get(op)
    if term is None or sql_op is None:
        return None
    return f"{subject} {sql_op} {term}"


def _count(node: exp.Expr | None) -> int | None:
    """The row count a LIMIT or OFFSET clause states as a literal, or None."""
    value = None if node is None else node.expression
    if isinstance(value, exp.Literal) and not value.is_string and str(value.this).isdigit():
        return int(value.this)
    return None


def _reshaped(select: exp.Select) -> bool:
    """Whether ``select`` groups, aggregates or de-duplicates: its rows are not the table's."""
    if any(select.args.get(k) for k in ("group", "having", "distinct")):
        return True
    return any(e.find(exp.AggFunc, exp.Window) for e in select.expressions)


class Key(NamedTuple):
    """One pushed ORDER BY term: its variable, whether it is ordered by its text, its direction,
    and whether its nulls (unbound) come first."""

    var: str
    by_text: bool
    desc: bool
    nulls_first: bool


def _key(
    ordered: exp.Ordered,
    select: exp.Select,
    names: set[str],
    columns: Mapping[str, tuple[str, ApiColumnType]],
) -> Key | None:
    """One ORDER BY term as the endpoint orders it, or None when the endpoint would not order it
    as the engine does."""
    term = ordered.this
    outputs = select.expressions
    if isinstance(term, exp.Literal) and not term.is_string and str(term.this).isdigit():
        index = int(term.this) - 1
        if not 0 <= index < len(outputs) or any(o.is_star for o in outputs[: index + 1]):
            return None  # a star before it: the ordinal counts the columns the star stands for
        term = outputs[index].unalias()
    elif isinstance(term, exp.Column) and not term.table:
        # A bare name in a SELECT's ORDER BY is the output it names first (PostgreSQL's rule),
        # an unquoted name in whatever case.
        named = [o for o in outputs if o.alias_or_name.lower() == term.name.lower()]
        if len(named) > 1 or any(o.alias_or_name != term.name for o in named):
            return None
        if named:
            term = named[0].unalias()
    if not isinstance(term, exp.Column) or (term.table and term.table not in names):
        return None
    found = columns.get(term.name)
    if found is None:
        return None
    var, kind = found
    desc = bool(ordered.args.get("desc"))
    nulls_first = ordered.args.get("nulls_first")
    return order_key(var, kind, desc, desc if nulls_first is None else bool(nulls_first))


def order_key(var: str, kind: ApiColumnType, desc: bool, nulls_first: bool) -> Key | None:
    """One ORDER BY term on ``var``, a column of ``kind``, as the endpoint orders it, or None when
    the endpoint would not order it as the engine does: only a number, a boolean, or a date by its
    ISO text are ordered alike."""
    if kind not in _NUMBERS and kind not in (ApiColumnType.boolean, ApiColumnType.date):
        return None
    # A date lands only from its ISO 8601 text (api_source.flattener), whose order is its text's:
    # unlike an xsd:dateTime, SPARQL 1.1 defines no order for an xsd:date.
    return Key(var, kind == ApiColumnType.date, desc, nulls_first)


def _order(
    select: exp.Select, names: set[str], columns: Mapping[str, tuple[str, ApiColumnType]]
) -> list[Key] | None:
    """The pushed keys of ``select``'s whole ORDER BY, or None when any one is not pushed."""
    order = select.args.get("order")
    if order is None or _reshaped(select):
        return None
    keys = [_key(o, select, names, columns) for o in order.expressions]
    if not keys or None in keys:
        return None
    return [k for k in keys if k is not None]


def _limit(select: exp.Select, ordered: bool) -> int | None:
    """The rows the endpoint sends so ``select`` reads all it returns: its OFFSET and LIMIT
    together, the statement skipping the OFFSET itself; None when the first rows the table
    gives are not those (``ordered``: its whole ORDER BY is pushed)."""
    limit = _count(select.args.get("limit"))
    if limit is None or _reshaped(select):
        return None
    if not select.args.get("order") and not select.args.get("offset"):
        return limit
    if not ordered:
        return None
    offset = select.args.get("offset")
    if offset is None:
        return limit
    skipped = _count(offset)
    return None if skipped is None else skipped + limit


def narrowed_query(
    query_template: str,
    statement: exp.Expr,
    table: str,
    columns: Mapping[str, tuple[str, ApiColumnType]],
) -> str | None:
    """``query_template`` narrowed by what the statement tree ``statement`` (read, never changed:
    REQ-913) asks of ``table``:
    ``columns`` maps each column's SQL name to its SPARQL variable and type. None when nothing is
    pushed."""
    # A governed read: its governed relation read as the table, its row rules as conditions.
    tree = inline(statement.copy())
    reads = [t for t in tree.find_all(exp.Table) if t.name == table]
    if len(reads) != 1:
        return None  # read twice, the rows fetched serve both reads
    read = reads[0]
    select = read.parent_select
    if not isinstance(select, exp.Select) or select.args.get("joins"):
        return None
    source = select.args.get("from_") or select.args.get("from")
    if source is None or source.this is not read:
        return None
    names = {read.alias_or_name, read.name}
    where = select.args.get("where")
    filters: list[str] = []
    every_one = True
    for conjunct in conjuncts(where.this if where is not None else None):
        found = predicate(conjunct, names)
        pushed = None
        if found is not None and found[0] in columns:
            var, kind = columns[found[0]]
            pushed = pushed_filter(var, kind, found[1], found[2])
        if pushed is None:
            every_one = False
        else:
            filters.append(pushed)
    order = _order(select, names, columns)
    limit = _limit(select, order is not None) if every_one else None
    if not filters and order is None and limit is None:
        return None
    return wrapped(query_template, filters, order, limit)


def wrapped(
    query_template: str,
    filters: list[str],
    order: list[Key] | None,
    limit: int | None,
    variables: list[str] | None = None,
) -> str:
    """``query_template`` as the subquery of a SELECT of ``variables`` (every one, ``*``, when
    None) holding each of ``filters``, ordered by ``order`` and limited to ``limit`` rows, its
    PREFIX and BASE declarations kept in front (REQ-2138, REQ-2490, REQ-2491)."""
    prologue = _PROLOGUE.match(query_template)
    head = prologue.group(0) if prologue else ""
    body = query_template[len(head) :].strip().rstrip(";")
    projected = "*" if variables is None else " ".join(f"?{v}" for v in variables)
    narrowed = f"{head}SELECT {projected} WHERE {{\n  {{ {body} }}\n"
    narrowed += "".join(f"  FILTER({f})\n" for f in filters)
    narrowed += "}"
    if order is not None:
        # SPARQL puts an unbound value first ascending: each term's nulls take a key of their own.
        keys = " ".join(
            f"{'DESC' if k.nulls_first else 'ASC'}(!BOUND(?{k.var})) "
            f"{'DESC' if k.desc else 'ASC'}({f'STR(?{k.var})' if k.by_text else f'?{k.var}'})"
            for k in order
        )
        narrowed += f"\nORDER BY {keys}"
    if limit is not None:
        narrowed += f"\nLIMIT {limit}"
    return narrowed


def pushed_arguments(endpoint: ApiEndpoint, statement: exp.Expr, table: str) -> dict[str, str]:
    """The argument a SPARQL table's call is sent with to answer the statement tree ``statement``: its query
    narrowed (``QUERY_ARG``), or none when nothing is pushed."""
    from provisa.compiler.naming import apply_sql_name

    if endpoint.response_normalizer != "sparql_bindings" or not endpoint.query_template:
        return {}
    columns = {
        apply_sql_name(c.name): (c.name, c.type) for c in endpoint.columns if c.param_type is None
    }
    narrowed = narrowed_query(endpoint.query_template, statement, table, columns)
    return {} if narrowed is None else {QUERY_ARG: narrowed}
