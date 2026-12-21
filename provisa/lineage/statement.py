# Copyright (c) 2026 Kenneth Stott
# Canary: 12c82310-9b99-4c7d-932b-5ec3e51f94ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What Statement Lineage traces, and what it refuses (REQ-1161, amended 2026-12-20).

Statement Lineage refuses a statement it cannot trace: one that names a relation or a command the
model does not hold, or one in which no result column derives from a source. It never answers with
a result box that has no edges. A ``*`` in the statement's own select list stands for the
registered columns of the relations it reads, so ``SELECT * FROM <table>`` traces each of them.
"""

from __future__ import annotations

from typing import cast

import sqlglot
from sqlglot import exp

from provisa.lineage.graph import LineageGraph, _input_relation

#: The node kinds a result column may derive from: a registered table's column, the raw field
#: beneath it, a command with no input relation (its output starts there), a dataset outside the
#: model that a job reported.
_ORIGIN_KINDS = frozenset({"source", "native", "command", "external"})

REFUSAL = "Statement Lineage cannot trace this statement"


class UntraceableStatement(ValueError):
    """A statement Statement Lineage refuses, saying what could not be resolved."""


def _resolver(relations: list[str], view_relations: list[str]) -> dict[str, str]:
    """A relation reference (``schema.table`` or a bare table name) -> the relation it names. A
    bare name two relations share names neither."""
    from provisa.lineage.merge import _bare_to_full

    known = {*relations, *view_relations}
    return {**_bare_to_full(view_relations, relations), **{r: r for r in known}}


def _reference(table: exp.Table) -> str:
    return f"{table.db}.{table.name}" if table.db else table.name


def _cte_names(tree: exp.Expression) -> set[str]:
    return {cte.alias_or_name for cte in tree.find_all(exp.CTE)}


def unresolved_references(
    tree: exp.Expression,
    *,
    relations: list[str],
    view_relations: list[str],
    commands: dict[str, dict],
) -> list[str]:
    """What ``tree`` names that the model does not hold, each as ``relation <name>`` or
    ``command <name>``, in the order the statement names them: a table reference that is not a
    registered relation, a view or one of the statement's own CTEs; a table-function call that is
    not a registered command; a command's input relation that is not a registered relation."""
    resolve = _resolver(relations, view_relations)
    ctes = _cte_names(tree)
    missing: list[str] = []

    def note(what: str) -> None:
        if what not in missing:
            missing.append(what)

    for table in tree.find_all(exp.Table):
        call = table.this
        if isinstance(call, exp.Anonymous):
            command = commands.get(call.name)
            if command is None:
                note(f"command {call.name}")
                continue
            args = [a.this if isinstance(a, exp.Literal) else a.sql() for a in call.expressions]
            ref, _columns = _input_relation(command, args)
            if ref is not None and ref not in resolve:
                note(f"relation {ref}")
            continue
        ref = _reference(table)
        if not table.db and ref in ctes:
            continue
        if ref not in resolve:
            note(f"relation {ref}")
    return missing


def expand_stars(
    tree: exp.Expression,
    *,
    relations: list[str],
    view_relations: list[str],
    columns: dict[str, list[str]],
) -> bool:
    """Replace each ``*`` and ``t.*`` of the statement's own select list with the registered
    columns of the relations it stands for (``columns``: relation -> its columns' SQL names).
    A star over a relation the model does not hold is left as written. Whether anything changed."""
    if not isinstance(tree, exp.Select):
        return False
    resolve = _resolver(relations, view_relations)
    reads: list[tuple[str, str]] = []  # (the name the statement reads it by, its relation)
    for source in [tree.args.get("from_"), *(tree.args.get("joins") or [])]:
        table = source.this if source is not None else None
        if not isinstance(table, exp.Table) or isinstance(table.this, exp.Anonymous):
            continue
        relation = resolve.get(_reference(table))
        if relation is not None and relation in columns:
            reads.append((table.alias_or_name, relation))
    changed = False
    items: list[exp.Expr] = []
    for item in tree.selects:
        if isinstance(item, exp.Star):
            over = reads
        elif isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
            over = [(name, rel) for name, rel in reads if name == item.table]
        else:
            items.append(item)
            continue
        if not over:
            items.append(item)
            continue
        changed = True
        items.extend(
            exp.column(column, table=name, quoted=True)
            for name, relation in over
            for column in columns[relation]
        )
    if changed:
        tree.set("expressions", items)
    return changed


def parse_statement(sql: str, dialect: str) -> exp.Expression:
    """``sql`` parsed, or :class:`UntraceableStatement` saying it does not parse."""
    from sqlglot.errors import SqlglotError

    try:
        return cast(exp.Expression, sqlglot.parse_one(sql, read=dialect))
    except SqlglotError as exc:
        raise UntraceableStatement(f"could not parse SQL for lineage: {exc}") from exc


def refuse_unresolved(missing: list[str]) -> None:
    """Refuse a statement naming what the model does not hold (:func:`unresolved_references`)."""
    if missing:
        raise UntraceableStatement(f"{REFUSAL}: the model holds no {', no '.join(missing)}")


def refuse_untraced(graph: LineageGraph) -> None:
    """Refuse ``graph`` when none of its result columns derives from a source: an edge path from a
    node of an origin kind (:data:`_ORIGIN_KINDS`) to an output. A statement with no named result
    column (a ``*`` the model could not expand) is refused too."""
    ups: dict[str, list[str]] = {}
    for edge in graph.edges:
        ups.setdefault(edge.target, []).append(edge.source)
    for output in graph.outputs:
        seen: set[str] = set()
        stack = list(ups.get(output, []))
        while stack:
            nid = stack.pop()
            if nid in seen:
                continue
            seen.add(nid)
            node = graph.nodes.get(nid)
            if node is not None and node.kind in _ORIGIN_KINDS:
                return
            stack.extend(ups.get(nid, []))
    raise UntraceableStatement(f"{REFUSAL}: no result column derives from a source column")
