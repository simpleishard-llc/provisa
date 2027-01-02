# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2f6d14-3e7a-4c91-a5d0-6f9e2c1b7a38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The glossary's history, read from the environment's repository (REQ-1524 commits), the one
record of it: what a retired term applied to (REQ-2144), its column and table refs at the commit
before its retirement, which moved them to the successor; and the ontology tables as of an instant
(REQ-2401), restated from the commit in force then. Nothing else stores either."""

# Requirements: REQ-2144, REQ-2401

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

#: How far back the history is searched for the retirement.
_HISTORY_LIMIT = 10_000


def _names_the_retirement(message: str, term_id: int) -> bool:
    """Whether a commit's message names ``term_id``'s retirement, as model_change writes it: the
    message itself, or one ``- `` line of a change of several."""
    marker = f"retire glossary term {term_id}"
    return any(line.strip() in (marker, f"- {marker}") for line in message.splitlines())


def applied_history(org_id: str, env: str, term_id: int, term_name: str) -> dict[str, Any] | None:
    """The refs ``term_id`` held at the commit before the one that retired it -- ``columns``
    (table path and column) and ``tables`` (table paths) -- with both commits; None when the
    environment's history holds no retirement of it."""
    from provisa.core import env_files, env_repo
    from provisa.core.env_project import KIND_DIRS

    retired_in = next(
        (
            c["sha"]
            for c in env_repo.history(org_id, env, limit=_HISTORY_LIMIT)
            if _names_the_retirement(c["message"], term_id)
        ),
        None,
    )
    if retired_in is None:
        return None
    before = env_repo.parent_of(org_id, retired_in)
    if before is None:
        return {"retired_in": retired_in, "as_of": None, "columns": [], "tables": []}
    tree = env_files.load(env_repo.files_at(org_id, before))
    term_path = env_files.kind_path(KIND_DIRS["glossary_terms"], term_name)
    columns: list[dict[str, str]] = []
    tables: list[str] = []
    for path, body in sorted(tree.items()):
        for ref in body.get("glossary", []):
            if ref["term"] == term_path:
                columns.append({"table": path, "column": ref["column_name"]})
        if any(ref["term"] == term_path for ref in body.get("class_term", [])):
            tables.append(path)
    return {"retired_in": retired_in, "as_of": before, "columns": columns, "tables": tables}


# --- The ontology as of an instant (REQ-2401) -------------------------------------------------

#: The ontology tables a read takes ``as_of`` on (REQ-2401): the terms, their relationships and
#: their links to tables and columns, each restated from a commit's tree as its view states it from
#: the live glossary (provisa.api._ontology_views).
HISTORY_TABLES: tuple[str, ...] = ("_terms", "_term_refs", "_term_edges")

#: The columns of each that hold a number a commit's tree gives (:func:`ontology_rows`): they join
#: the rows of one instant only, never those of another commit or of the live glossary.
NUMBERED_COLUMNS: dict[str, frozenset[str]] = {
    "_terms": frozenset({"id"}),
    "_term_refs": frozenset({"id", "term_id", "table_id", "column_key"}),
    "_term_edges": frozenset({"id", "from_term_id", "to_term_id"}),
}


def is_history_table(row: Mapping[str, Any]) -> bool:
    """Whether the registered table ``row`` is one of the ontology's :data:`HISTORY_TABLES`."""
    from provisa.core.models import ADMIN_SOURCE_ID
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    return (
        row["source_id"] == ADMIN_SOURCE_ID
        and row["domain_id"] == ONTOLOGY_DOMAIN_ID
        and row["table_name"] in HISTORY_TABLES
    )


def commit_at(org_id: str, env: str, instant: float) -> tuple[list[dict[str, Any]], dict | None]:
    """``env``'s first-parent line, newest first and unpaged, and its latest commit at or before
    ``instant`` (seconds since the epoch), None when the line holds none by then. The drift report's
    base and an as-of read are both picked here (REQ-1386, REQ-2401)."""
    from provisa.core import env_repo

    tip = env_repo.tip(org_id, env)
    # The whole line, unpaged: a commit past a page's end would read as no history.
    line = [] if tip is None else env_repo.history(org_id, tip, limit=sys.maxsize)
    eligible = [c for c in line if c["committed_at"] <= instant]
    return line, max(eligible, key=lambda c: c["committed_at"]) if eligible else None


def term_graph(
    tree: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, int], list[tuple[int, int, str]], set[int]]:
    """A commit's term graph: each term file's path with an id of this tree (sorted by path; the
    tree holds no surrogate ids), the edges between them as ``(from, to, rel_type)``, and the
    terms holding data -- a column, a column value (REQ-2385) or a whole table."""
    from provisa.core.env_project import KIND_DIRS

    term_dir = f"{KIND_DIRS['glossary_terms']}/"
    ids = {
        path: tid for tid, path in enumerate(sorted(p for p in tree if p.startswith(term_dir)), 1)
    }
    edges = [
        (ids[path], ids[edge["to"]], edge["rel_type"])
        for path in ids
        for edge in tree[path].get("edges", [])
    ]
    rooted = {
        ids[ref["term"]]
        for body in tree.values()
        for ref in (
            *body.get("glossary", []),
            *body.get("class_term", []),
            *body.get("glossary_values", []),
        )
    }
    return ids, edges, rooted


def metric_rooted(tree: Mapping[str, Mapping[str, Any]], ids: Mapping[str, int]) -> set[int]:
    """The terms of a commit's tree (``ids``, :func:`term_graph`'s) a metric grounds (REQ-1387,
    amended 2026-12-19, A METRIC GROUNDS ITS TERM): each metric in service naming a term whose
    expression reads a table of the tree, by its virtual name (alias, else table name), as the
    live model's ``repositories.glossary.metric_groundings_of`` finds them."""
    from provisa.core.env_project import KIND_DIRS
    from provisa.core.glossary import metric_groundings

    metric_dir = f"{KIND_DIRS['metrics']}/"
    tables = {
        body.get("alias") or body["table_name"]
        for path, body in tree.items()
        if _is_table_path(path) and path not in ids
    }
    named = [
        (body["name"], body["expression"], ids[body["term"]])
        for path, body in tree.items()
        if path.startswith(metric_dir) and not body.get("retired") and body.get("term") is not None
    ]
    return set(metric_groundings(named, tables))


def _is_table_path(path: str) -> bool:
    """Whether ``path`` is a table's file (REQ-1385 ``<domain>/tables/<name>.yaml``)."""
    parts = path.split("/")
    return len(parts) >= 2 and parts[-2] == "tables"


def _domain_scope(domains: set[str]) -> str | None:
    """A term's domains as the views' ``term_domains`` column writes them: ``|a|b|``, NULL for
    none (the views' MAX over no rows)."""
    return f"|{'|'.join(sorted(domains))}|" if domains else None


def _identity_gap(term_tables: list[str], tree: Mapping[str, Mapping[str, Any]]) -> bool:
    """The views' identity_gap for a Class term grounded in ``term_tables`` (sorted paths): its
    tables that join one row to one row (no parameter column) are not all reached from the first by
    same-entity relationships (provisa.core.repositories.identity, the same rule)."""
    identity = [
        p
        for p in term_tables
        if not any(c.get("native_filter_type") is not None for c in tree[p].get("columns", []))
    ]
    if not identity:
        return False
    members = set(identity)
    links: dict[str, set[str]] = {p: set() for p in identity}
    for path in identity:
        for rel in tree[path].get("relationships", []):
            target = rel.get("target")
            if rel.get("same_entity") and target in members:
                links[path].add(target)
                links[target].add(path)
    reached, frontier = {identity[0]}, [identity[0]]
    while frontier:
        for nxt in links[frontier.pop()] - reached:
            reached.add(nxt)
            frontier.append(nxt)
    return len(members) > len(reached)


def ontology_rows(tree: Mapping[str, Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Each of :data:`HISTORY_TABLES` restated from a commit's ``tree``, row for row and column for
    column as its view states it from the live glossary (provisa.api._ontology_views).

    Ids are the tree's own (:func:`term_graph`; tables numbered by path as terms are): a commit
    holds no surrogate key, so a term's identity across commits is its name, and the ids join the
    rows of one instant only. ``tenant_id`` is a storage column no commit holds
    (env_files.STORAGE_COLUMNS), so it is NULL; the org's schema is the tenancy a read is in."""
    from provisa.core.glossary import TableLink, grounding_edge_kind, term_grounding, term_status

    term_ids, edges, rooted = term_graph(tree)
    table_paths = sorted(p for p in tree if _is_table_path(p) and p not in term_ids)
    table_ids = {path: tid for tid, path in enumerate(table_paths, 1)}
    refs = [
        (path, ref["column_name"], ref["term"])
        for path in table_paths
        for ref in sorted(tree[path].get("glossary", []), key=lambda r: r["column_name"])
    ]
    classes: dict[str, list[str]] = {}
    for path in table_paths:
        for ref in tree[path].get("class_term", []):
            classes.setdefault(ref["term"], []).append(path)
    # REQ-1591: a term's domains are those of the tables its refs point at while it holds refs,
    # its declared ones otherwise (_domains_ontology).
    held: dict[str, set[str]] = {}
    for path, _column, term in refs:
        held.setdefault(term, set()).add(tree[path]["domain_id"])
    for term, paths in classes.items():
        held.setdefault(term, set()).update(tree[p]["domain_id"] for p in paths)
    scope = {
        path: _domain_scope(
            held[path] if path in held else {d["domain_id"] for d in tree[path].get("domains", [])}
        )
        for path in term_ids
    }
    grounding = term_grounding(
        [{**tree[path], "id": tid} for path, tid in term_ids.items()], edges, rooted
    )
    ref_count = {path: sum(term == path for _p, _c, term in refs) for path in term_ids}
    terms = []
    for path, tid in term_ids.items():
        body = tree[path]
        is_class, is_property = path in classes, ref_count[path] > 0
        entity = next((e for e in body.get("entity", []) if not e.get("retired")), None)
        terms.append(
            {
                "id": tid,
                "name": body["name"],
                "definition": body.get("definition"),
                "calculation_method": body.get("calculation_method"),
                "is_abstract": not (is_class or is_property),
                "deprecated": body.get("deprecated"),
                "retired": body.get("retired"),
                "export_excluded": body.get("export_excluded"),
                "ref_count": ref_count[path],
                "is_rooted": is_class or is_property,
                "tenant_id": None,
                "grounding": grounding[tid],
                "status": term_status(body),
                "status_reason": body.get("status_reason"),
                "retire_on": body.get("retire_on"),
                "identity_gap": is_class and _identity_gap(classes[path], tree),
                "term_domains": scope[path],
                "is_class": is_class,
                "is_property": is_property,
                "entity_kind": None if entity is None else entity["kind"],
            }
        )
    # Absent where none is set, and a ref may outlive its column (the view's LEFT JOIN).
    column_aliases = {
        (path, c["column_name"]): c.get("alias")
        for path in table_paths
        for c in tree[path].get("columns", [])
    }
    # REQ-2141: a table's file holds the relationships it is the source of, a target by its path.
    links = [
        link
        for path in table_paths
        for rel in tree[path].get("relationships", [])
        if (link := TableLink.read(rel, path, rel.get("target"), rel.get("via"))) is not None
    ]
    primary_keys = {
        path: {c["column_name"] for c in tree[path].get("columns", []) if c.get("is_primary_key")}
        for path in table_paths
    }
    term_refs = [
        {
            "id": rid,
            "term_id": term_ids[term],
            "table_id": table_ids[path],
            "column_name": column,
            "column_key": f"{table_ids[path]}:{column}",
            "source_id": tree[path]["source_id"],
            "schema_name": tree[path]["schema_name"],
            "table_name": tree[path]["table_name"],
            "domain_id": tree[path]["domain_id"],
            "tenant_id": None,
            "term_domains": scope[term],
            "table_alias": tree[path].get("alias"),
            "column_alias": column_aliases.get((path, column)),
            "edge_kind": grounding_edge_kind(
                path,
                column,
                classed=set(classes.get(term, [])),
                primary_key=primary_keys[path],
                links=links,
            ),
        }
        for rid, (path, column, term) in enumerate(refs, 1)
    ]
    term_edges = [
        {
            "id": eid,
            "from_term_id": term_ids[source],
            "to_term_id": term_ids[edge["to"]],
            "rel_type": edge["rel_type"],
            "from_term": tree[source]["name"],
            "to_term": tree[edge["to"]]["name"],
            "tenant_id": None,
            "from_term_domains": scope[source],
            "to_term_domains": scope[edge["to"]],
        }
        for eid, (source, edge) in enumerate(
            ((path, edge) for path in term_ids for edge in tree[path].get("edges", [])), 1
        )
    ]
    return {"_terms": terms, "_term_refs": term_refs, "_term_edges": term_edges}


def ontology_at(org_id: str, env: str, at: datetime) -> dict[str, list[dict[str, Any]]]:
    """The ontology tables as they stood at ``at`` (REQ-2401): :func:`ontology_rows` of the latest
    commit of ``env`` at or before it. Nothing new is stored: the commits are the record. An instant
    in the future, or before the history's first commit, is refused by name (ValueError)."""
    from provisa.core import env_files, env_repo

    if at > datetime.now(UTC):
        raise ValueError(
            f"as_of {at.isoformat()} is in the future: the ontology's history runs to now"
        )
    line, commit = commit_at(org_id, env, at.timestamp())
    if commit is None:
        if not line:
            raise ValueError(f"as_of {at.isoformat()}: environment {env!r} holds no model history")
        first = datetime.fromtimestamp(min(c["committed_at"] for c in line), UTC)
        raise ValueError(
            f"as_of {at.isoformat()} is before the ontology's history begins at {first.isoformat()}"
        )
    return ontology_rows(env_files.load(env_repo.files_at(org_id, commit["sha"])))
