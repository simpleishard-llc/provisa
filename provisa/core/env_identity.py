# Copyright (c) 2026 Kenneth Stott
# Canary: c5a80e17-46fb-4d29-8c3e-f1927b60d4ae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which registered table a table's file is, when two models hold it at two paths.

A registered table is one registration: its source, schema and table name, which the store holds
once. Its file's path is its domain and its business name, so an alias given, changed or taken away,
or a move between domains, puts the same registration at another path. A load that went by the path
alone kept the old file, wrote the new one beside it, and failed on the store's own key.

So a load first finds the tables it holds at another path than the environment does
(:func:`renames`) and addresses the environment's model as the load does (:func:`readdressed`):
the table's file is moved, every reference to it by path follows, and so does an agent's page that
draws the view by name. From there the path is the identity, as everywhere (REQ-1526).

SQL that names the table is its author's text and is not rewritten. Where it is left with the old
name the load is refused (:func:`problems_of`), as it is when another table holds the new one.
"""

# Requirements: REQ-1490, REQ-1496, REQ-1526, REQ-2248, REQ-2465

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from typing import Any

from cryptography.exceptions import InvalidTag

from provisa.agents import contract as agent_layout
from provisa.core.env_deploy import _domain_of, table_of
from provisa.core.repositories.integrity import Said, TableNames, tables_in_sql

Tree = dict[str, dict[str, Any]]

_REGISTRATION = ("source_id", "schema_name", "table_name")


def registration(path: str, body: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """The registration the file at ``path`` is, or None for a file of anything but a table."""
    if table_of(path) != "registered_tables":
        return None
    source, schema, name = (body.get(key) for key in _REGISTRATION)
    if source is None or schema is None or name is None:
        return None  # not a whole registration, which the store refuses; it is no table's twin
    return source, schema, name


def renames(incoming: Tree, current: Tree) -> dict[str, str]:
    """The path in ``current`` of each table ``incoming`` holds at another path, with that path."""
    at: dict[tuple[str, str, str], list[str]] = {}
    for path in sorted(incoming):
        held = registration(path, incoming[path])
        if held is not None:
            at.setdefault(held, []).append(path)
    moves: dict[str, str] = {}
    for path, body in current.items():
        held = registration(path, body)
        if held in at and path not in at[held]:
            moves[path] = at[held][0]
    return moves


def readdressed(current: Tree, moves: Mapping[str, str], incoming: Tree) -> Tree:
    """``current`` with each table of ``moves`` at its path in ``incoming`` and what refers to it
    by path, or draws it by name, following. All at once, so two tables may trade paths."""
    if not moves:
        return dict(current)
    drawn = _drawn_names(current, moves, incoming)
    out = {p: _follow(p, b, moves, drawn) for p, b in current.items() if p not in moves}
    out.update({new: repointed(current[old], moves) for old, new in moves.items()})
    return out


def repointed(value: Any, moved: Mapping[str, str]) -> Any:
    """``value`` with each path of ``moved`` in it re-pointed."""
    if isinstance(value, dict):
        return {k: repointed(v, moved) for k, v in value.items()}
    if isinstance(value, list):
        return [repointed(v, moved) for v in value]
    if isinstance(value, str):
        return moved.get(value, value)
    return value


def _label(body: Mapping[str, Any]) -> str:
    return body.get("alias") or body["table_name"]


def _drawn_names(current: Tree, moves: Mapping[str, str], incoming: Tree) -> dict[str, str]:
    """Each name an agent's page may draw a renamed view by, with the one it has now: qualified by
    its domain or bare, as ``integrity.rename_view`` renames them (REQ-2465)."""
    names: dict[str, str] = {}
    for old, new in moves.items():
        if not current[old].get("view_sql") or incoming[new].get("retired"):
            continue
        was, now = _label(current[old]), _label(incoming[new])
        names[f"{_domain_of(old)}.{was}"] = f"{_domain_of(new)}.{now}"
        names[was] = now
    return names


def _follow(
    path: str, body: dict[str, Any], moves: Mapping[str, str], drawn: Mapping[str, str]
) -> dict[str, Any]:
    body = repointed(body, moves)
    if table_of(path) != "agents" or not body.get("layout"):
        return body
    layout = body["layout"]
    stale = sorted(agent_layout.named(layout, "table") & drawn.keys())
    # Through a name nothing has, so that two views may trade names.
    for i, name in enumerate(stale):
        layout = agent_layout.renamed(layout, "table", name, f"\0{i}")
    for i, name in enumerate(stale):
        layout = agent_layout.renamed(layout, "table", f"\0{i}", drawn[name])
    return {**body, "layout": layout} if stale else body


def _called(path: str, body: Mapping[str, Any]) -> str:
    held = registration(path, body)
    return repr(path) if held is None else repr(".".join(held))


def problems_of(
    current: Tree,
    moves: Mapping[str, str],
    incoming: Tree,
    merged: Tree,
    uncompiled: Collection[tuple[str, str, str]],
) -> list[str]:
    """Why the load that renames ``moves`` cannot be made: a path another table of ``current``
    keeps, and each live object of ``merged`` whose SQL names a table by a name it no longer has.

    An object ``incoming`` carries was written against the incoming model, where the name may be
    another table's; one it does not carry meant the table that had it here. ``uncompiled``: the
    views composed of metrics that do not compile here
    (:func:`provisa.core.generated_views.uncompiled_views`)."""
    taken = [
        f"{_called(old, current[old])} is loaded as {new!r}, which "
        f"{'the retired table ' if current[new].get('retired') else ''}"
        f"{_called(new, current[new])} has in this environment"
        for old, new in sorted(moves.items())
        if new in current and new not in moves
    ]
    return taken or _named_as_before(current, moves, incoming, merged, uncompiled)


def _named_as_before(
    current: Tree,
    moves: Mapping[str, str],
    incoming: Tree,
    merged: Tree,
    uncompiled: Collection[tuple[str, str, str]],
) -> list[str]:
    renamed = [
        (_called(old, current[old]), new, named_as(old, current[old]), named_as(new, incoming[new]))
        for old, new in sorted(moves.items())
        if not incoming[new].get("retired")  # retired, not renamed: what reads it is left as is
    ]
    # A move to a domain or name both of which SQL already gave the table changes nothing it says.
    renamed = [r for r in renamed if r[2] != r[3]]
    if not renamed:
        return []
    live = [
        named_as(p, b)
        for p, b in merged.items()
        if registration(p, b) is not None and not b.get("retired")
    ]
    problems: list[str] = []
    for path in sorted(merged):
        if merged[path].get("retired"):
            continue
        try:
            read = _read(merged[path], path, uncompiled)
        except (ValueError, InvalidTag):  # InvalidTag: a row filter another key encrypted
            problems.append(
                f"{path!r} holds SQL that cannot be read, so whether it names a table this load "
                "renames is unknown"
            )
            continue
        for said in sorted(read, key=lambda s: (s[0] or "", s[1])):
            if path in incoming and any(names.include(said) for names in live):
                continue
            problems.extend(
                f"{path!r} names {said[1]!r}, which is {called} in this environment and which the "
                f"load renames to {new!r}"
                for called, new, was, now in renamed
                if was.include(said) and not now.include(said)
            )
    return problems


def named_as(path: str, body: Mapping[str, Any]) -> TableNames:
    return TableNames.of({"alias": None, **body, "domain_id": _domain_of(path)})


def _read(
    body: Mapping[str, Any], path: str, uncompiled: Collection[tuple[str, str, str]]
) -> Collection[Said]:
    """The tables the SQL in the file at ``path`` names. ``ValueError``: it cannot be read."""
    read = {said for sql in _sql(path, body, uncompiled) for said in tables_in_sql(sql)}
    if table_of(path) == "metrics" and body.get("from_fact"):
        read.add((None, body["from_fact"]))
    return read


#: The column of each kind that holds SQL naming tables, as ``integrity.REFERENCES`` reads them.
_SQL_COLUMN = {
    "registered_tables": "view_sql",
    "materialized_views": "custom_sql",
    "metrics": "expression",
    "property_graphs": "definition",  # REQ-2515
}


def _sql(
    path: str, body: Mapping[str, Any], uncompiled: Collection[tuple[str, str, str]]
) -> Iterator[str]:
    from provisa.api.admin._generated_view import written_by_a_load
    from provisa.core.repositories.rls import filter_text

    kind = table_of(path)
    column = _SQL_COLUMN.get(kind)
    # REQ-2281: a generated view's SQL follows a rename where the load writes it again.
    follows = kind == "registered_tables" and written_by_a_load(body, _domain_of(path), uncompiled)
    if column is not None and body.get(column) and not follows:
        yield body[column]
    if kind == "agents":
        yield from agent_layout.queries(body.get("layout") or [])
    for rule in body.get("row_policies") or []:  # its subqueries may read other tables
        yield f"SELECT 1 WHERE {filter_text(rule['filter_expr'])}"
