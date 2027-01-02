# Copyright (c) 2026 Kenneth Stott
# Canary: 94f60667-013d-445f-928a-b796c8b13795
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Merging one environment's model into another's (REQ-1490), landed by the one apply (REQ-1548).

A MERGE HAS TWO HALVES. The first decides WHAT the target's model becomes: every object the source
has, the target gets; an object the source no longer has is removed only when the merge asks for
removals. The second WRITES that model, and it is not this module's: the merged tree is handed to
:func:`provisa.core.env_deploy.land`, the same validation and the same apply a deploy, an undo, a
redo and a pull go through. So a merge cannot land a model a deploy would refuse, and there is one
place a model is written into an environment.

IDENTITY IS THE PATH (REQ-1526), never the serial a schema happened to hand a row: matching by that
matched two DIFFERENT tables that had drawn the same one in their own schemas, and merged one over
the other. A registered table's path follows its alias and its domain, so one the two environments
hold at two paths -- one source, schema and table name -- is first addressed as the source addresses
it (:mod:`provisa.core.env_identity`): the merge renames it.

WHAT A MERGE DOES NOT MOVE is what no load moves: bindings never travel (REQ-1491), an
identity-only row is never removed, and the seeded classes -- roles and who holds them -- are the
target's own answer (REQ-1539). Those are properties of the apply, which is why they hold here
without being restated.

A MERGE MAY BE SCOPED TO PART OF A MODEL (REQ-1506). A selection names the objects to carry, by
path; the rest of the target is left exactly as it is. The selection CLOSES OVER WHAT IT REQUIRES:
a table brought without its source, or a relationship without the table on its other side, would
land inconsistent, so an object a selected one requires and the target does not hold is carried
too and NAMED in the report. What cannot be closed -- a requirement neither environment holds -- is
refused by the apply's validation, whole.

THE GOVERNANCE SETTINGS travel with a whole merge and are not part of the tree (REQ-1489 classes
``org_settings`` per key), so they are copied beside the apply, in its transaction.
"""

# Requirements: REQ-1489, REQ-1490, REQ-1491, REQ-1506, REQ-1539, REQ-1548, REQ-1555, REQ-2178
# Requirements: REQ-2248

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.core import model_change
from provisa.core.builtin_commands import shipped_kinds
from provisa.core.env_classes import IDENTITY_ONLY, SEEDED_AT_CREATION
from provisa.core.env_conflicts import Conflict
from provisa.core.env_copy import TableDelta, _copy_settings
from provisa.core.env_deploy import (
    AgentChangeRight,
    MaterializeRight,
    PROJECTED,
    DeployDelta,
    DeployError,
    _domain_id_of,
    in_scope,
    land,
    table_of,
)
from provisa.core.env_files import domain_path, kind_path
from provisa.core.env_identity import problems_of, readdressed, renames, repointed
from provisa.core.env_project import COMMANDS_DIR, KIND_DIRS, project
from provisa.core.environments import PROD, org_schema
from provisa.core.repositories import retirement

if TYPE_CHECKING:
    from provisa.core.freshness_contract import ContractRight
    from provisa.core.database import Connection, Database

Tree = dict[str, dict[str, Any]]


class MergeSelectionError(Exception):
    """A selection that names something a merge cannot carry, saying which and why."""


@dataclass
class MergeReport:
    """What a merge does, by PATH: the unit the model is versioned in and the one a reader can
    act on. The counts are the same lists, counted, for a surface that shows a summary."""

    source_env: str
    target_env: str
    removals: bool
    delta: DeployDelta
    settings: TableDelta
    #: The paths the merge was scoped to, or None for a merge of the whole model (REQ-1506).
    selection: list[str] | None = None
    #: What the selection REQUIRED and did not name, carried with it and said so (REQ-1506).
    pulled_in: list[str] = field(default_factory=list)
    #: The commit both lines last held, and every object they each moved away from it differently
    #: (REQ-1555). ``base`` is None when the lines share no ancestor, and the empty list under it
    #: then means NOTHING WAS COMPARED rather than nothing collided.
    base: str | None = None
    conflicts: list[Conflict] = field(default_factory=list)
    #: The generated views the merge writes again in the target (:class:`DeployReport`).
    regenerated: list[str] = field(default_factory=list)

    @property
    def compared(self) -> bool:
        return self.base is not None

    @property
    def touches_connectivity(self) -> bool:
        """Whether the merge changed how a source is REACHED (REQ-1544)."""
        return self.delta.touches_connectivity

    def as_dict(self) -> dict[str, Any]:
        settings = self.settings
        return {
            "source_env": self.source_env,
            "target_env": self.target_env,
            "mode": "merge",
            "removals": self.removals,
            "added": len(self.delta.added) + len(settings.added),
            "changed": len(self.delta.changed) + len(settings.changed),
            "unchanged": self.delta.unchanged + settings.unchanged,
            "removed": len(self.delta.removed) + len(settings.removed),
            "paths": {
                "added": self.delta.added,
                "changed": self.delta.changed,
                "removed": self.delta.removed,
            },
            "settings": settings.as_dict(),
            "selection": self.selection,
            "pulled_in": self.pulled_in,
            "base": self.base,
            "compared": self.compared,
            "conflicts": [c.as_dict() for c in self.conflicts],
            "regenerated": self.regenerated,
        }


async def plan_merge(
    db: "Database",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    *,
    removals: bool = False,
    selection: list[str] | None = None,
    agent_right: AgentChangeRight | None = None,
) -> MergeReport:
    """What :func:`merge_model` would do, without doing any of it. Validation runs in full, so a
    plan that returns is a plan that can be applied. ``agent_right``, when given, is told every
    agent the merge would change in the target (REQ-2465)."""
    async with db.acquire() as conn:
        return await _merge(
            conn,
            org_id,
            source_env,
            target_env,
            removals,
            selection,
            apply=False,
            agent_right=agent_right,
        )


async def merge_model(
    db: "Database",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    *,
    removals: bool = False,
    selection: list[str] | None = None,
    agent_right: AgentChangeRight | None = None,
    view_right: MaterializeRight | None = None,
    contract_right: ContractRight | None = None,
) -> MergeReport:
    """Merge ``source_env``'s model into ``target_env``. One transaction: whole or not at all.
    ``agent_right`` is asked for every agent the merge changes in the target (REQ-2465), and
    ``view_right`` for the views it materializes there (REQ-2516), and ``contract_right`` for every
    freshness contract, and every trigger that runs as a role, it stores that the target did not
    hold (REQ-858, REQ-1003)."""
    async with db.acquire() as conn, conn.transaction():
        return await _merge(
            conn,
            org_id,
            source_env,
            target_env,
            removals,
            selection,
            apply=True,
            agent_right=agent_right,
            view_right=view_right,
            contract_right=contract_right,
        )


async def _merge(
    conn: "Connection",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    removals: bool,
    selection: list[str] | None,
    *,
    apply: bool,
    agent_right: AgentChangeRight | None = None,
    view_right: MaterializeRight | None = None,
    contract_right: ContractRight | None = None,
) -> MergeReport:
    src_schema = org_schema(org_id, source_env)
    dst_schema = org_schema(org_id, target_env)
    if src_schema == dst_schema:
        raise ValueError(f"an environment cannot be merged into itself ({src_schema})")

    scope = PROJECTED - SEEDED_AT_CREATION
    source = {
        p: _rebased(p, b, src_schema, dst_schema)
        for p, b in (await project(conn, src_schema)).items()
        if in_scope(p, scope)
    }
    target = {p: b for p, b in (await project(conn, dst_schema)).items() if in_scope(p, scope)}

    chosen, pulled_in = _chosen(selection, source, target, removals)
    from provisa.core.generated_views import uncompiled_views

    merged = merged_tree(
        source,
        target,
        chosen,
        removals,
        by=model_change.actor(),
        why=f"removed by a merge from {source_env or PROD}",
        uncompiled=await uncompiled_views(conn, dst_schema),
    )

    report = await land(
        conn,
        org_id,
        target_env,
        merged,
        target,
        _source_ref(org_id, source_env),
        False,
        _base(org_id, source_env, target_env),
        apply=apply,
        agent_right=agent_right,
        view_right=view_right,
        contract_right=contract_right,
    )
    # The settings are the model's too, and a scoped merge carries the objects it named alone.
    settings = (
        await _copy_settings(conn, src_schema, dst_schema, removals, apply)
        if selection is None
        else TableDelta("org_settings")
    )
    return MergeReport(
        source_env or PROD,
        target_env or PROD,
        removals,
        report.delta,
        settings,
        None if selection is None else sorted(selection),
        pulled_in,
        report.base,
        report.conflicts,
        report.regenerated,
    )


def _source_ref(org_id: str, source_env: str | None) -> str:
    """What the merge names as where the model came from: the source's commit when it has one."""
    from provisa.core.env_repo import tip

    return tip(org_id, source_env or PROD) or (source_env or PROD)


def _base(org_id: str, source_env: str | None, target_env: str | None) -> str | None:
    """The commit the two environments last shared, or None when they share none (REQ-1555).

    None covers two cases that read the same way to a caller: a line that has not started holds no
    commits, and two environments rooted separately have no common ancestor. Either way there is
    nothing to compare against, and the report says so rather than reporting a clean merge.
    """
    from provisa.core.env_repo import merge_base, tip

    source_tip = tip(org_id, source_env or PROD)
    target_tip = tip(org_id, target_env or PROD)
    if source_tip is None or target_tip is None:
        return None
    return merge_base(org_id, source_tip, target_tip)


def _rebased(path: str, body: dict[str, Any], src_schema: str, dst_schema: str) -> dict[str, Any]:
    """A table registered against the source environment's OWN schema, re-addressed to the target's.

    The org tables hold a self-catalog (the registry view of REQ-1301 is registered against the
    schema it lives in), so carried verbatim it would tell the target that its registry view sits
    in the source's schema. Only a value equal to the source schema is rewritten; a real source
    schema (``public`` and the like) is left exactly as it is.
    """
    if table_of(path) == "registered_tables" and body.get("schema_name") == src_schema:
        return {**body, "schema_name": dst_schema}
    return body


#: REQ-2248: the kinds whose objects are retired, never removed: a merge that removes one of them
#: retires it in the target instead. Columns and relationships are parts of a table's file and are
#: retired inside it (:func:`_keeping_retired`); a domain is retired by :func:`_retire_domains`, as
#: its delete retires it. A source is identity-only and no merge removes it (REQ-1491).
RETIRED_NOT_REMOVED: frozenset[str] = frozenset(
    {"registered_tables", "tags", "metrics", "glossary_terms"}
)

#: A table file's parts that are model objects in their own right, by the key that addresses each.
_RETIRED_PARTS: dict[str, str] = {"columns": "column_name", "relationships": "id"}

#: What a term's retirement clears beside the stamp, as its delete does (``glossary._mark_retired``):
#: a retired term is neither approved nor deprecated, and has no planned retirement.
_TERM_RETIRED: dict[str, Any] = {"approved": False, "deprecation_asserted": False}

#: The keys under which a file names a domain by its id, as one value or as a list of them: the
#: columns :func:`provisa.core.repositories.integrity.rekey` re-points when a domain is retired.
_DOMAIN_KEYS: frozenset[str] = frozenset({"domain_id", "parent_domain_id"})
_DOMAIN_LISTS: frozenset[str] = frozenset({"allowed_domains", "domain_access", "other_domains"})


def merged_tree(
    source: Tree,
    target: Tree,
    chosen: set[str],
    removals: bool,
    *,
    by: str | None = None,
    why: str = "removed by a merge",
    uncompiled: Collection[tuple[str, str, str]] = (),
) -> Tree:
    """The model the target holds after the merge: its own, with every ``chosen`` object the source
    has laid over it, and -- when ``removals`` -- less every chosen object the source lacks.

    An identity-only object is never removed (REQ-1491): its binding is a fact the target
    established, and the source not naming it is no evidence that it should go.

    Nothing in the model is removed (REQ-2248): a table, tag, metric or glossary term the merge
    would remove is kept in the target RETIRED, ``by`` the person merging, for ``why``; a column or
    relationship the target holds in a table the source carries without it is kept in that table,
    retired; and a domain the merge would remove is retired as its delete retires it, only when no
    live object holds it (:func:`_retire_domains`). A retirement the source holds travels as any
    other change to its file.

    A command the merge removes leaves the terms kept from the target (:func:`_unlink_removed`).

    A table a ``chosen`` file is, which the target holds at another path, is renamed: the target's
    own is moved there, and what refers to it follows. :class:`DeployError` names what cannot.
    ``uncompiled``: the target's views composed of metrics that do not compile, whose SQL no load
    writes again (:func:`provisa.core.generated_views.uncompiled_views`).
    """
    stamp = retirement.stamped(why, by)
    brought = {p: source[p] for p in chosen if p in source}
    moves = renames(brought, target)
    held, target = target, readdressed(target, moves, brought)
    merged = dict(target)
    domains: list[str] = []
    for path in chosen:
        if path in source:
            merged[path] = _keeping_retired(path, source[path], target.get(path), stamp)
        elif removals and path in merged and table_of(path) not in IDENTITY_ONLY:
            kind = table_of(path)
            if kind in RETIRED_NOT_REMOVED:
                merged[path] = _retired(merged[path], stamp, kind)
            elif kind == "domains":
                domains.append(path)
            else:
                del merged[path]
    _unlink_removed(merged, target, brought)
    if moves and (problems := problems_of(held, moves, brought, merged, uncompiled)):
        raise DeployError(problems)
    _retire_domains(merged, source, domains, stamp)
    return merged


def _unlink_removed(merged: Tree, target: Tree, brought: Tree) -> None:  # REQ-2178
    """Take the links to each command the merge removed from every term of ``merged`` that is the
    target's own, as deleting the command does (``integrity``'s parts of a command). A term the
    merge ``brought`` is left as its file states it: one naming a command the tree does not hold is
    refused. The file of a command Provisa ships is the org's grant of it, so that command stays."""
    shipped = {kind_path(COMMANDS_DIR, name) for name in shipped_kinds()}
    gone = {p for p in target.keys() - merged.keys() if table_of(p) == COMMANDS_DIR} - shipped
    if not gone:
        return
    for path, body in merged.items():
        if path in brought or table_of(path) != "glossary_terms" or "commands" not in body:
            continue
        links = [
            link
            for link in body["commands"]
            if kind_path(COMMANDS_DIR, link["command_name"]) not in gone
        ]
        # A file states no empty collection (``env_files.entity``).
        own = {k: v for k, v in body.items() if k != "commands"}
        merged[path] = {**own, "commands": links} if links else own


def _retire_domains(merged: Tree, source: Tree, paths: list[str], stamp: dict[str, Any]) -> None:
    """Retire in ``merged`` each domain at ``paths`` that no live object holds, as its delete does
    (REQ-2248, amended 2026-11-15: DELETING A SOURCE OR A DOMAIN RETIRES IT).

    A domain a live object holds -- a live table in it, or a live object naming it: a domain under
    it, a product, command, term or source placed in it -- is kept unchanged, as its delete is
    refused; so is a domain the deployment keeps. Any other is moved, with the retired tables in
    it, to a key of its own (:func:`retirement.retired_key`) holding its id in ``retired_id``, and
    every reference to it or to those tables is re-pointed (``integrity.rekey``): its id is free.
    One retired already keeps its own key and retirement. A domain held only by another that is
    retired here is retired after it.

    When the source carries this domain's own retirement -- the delete that retired it there, at a
    key the target does not hold -- the target's domain joins it at that key rather than being
    retired a second time: one retirement, the one that travelled."""
    from provisa.core import domain_policy

    keep = set(domain_policy.kept_domain_ids())
    pending = [p for p in sorted(paths) if not merged[p].get("retired")]
    while True:
        free = [p for p in pending if _domain_id_of(p) not in keep and not _held(merged, p)]
        if not free:
            return
        for path in free:
            pending.remove(path)
            _move_retired_domain(merged, path, stamp, _travelled(source, merged, path))


def _tables_in(merged: Tree, path: str) -> list[str]:
    """The table files sitting directly in the domain whose ``domain.yaml`` is at ``path``."""
    prefix = _directory(path) + "tables/"
    return [
        p
        for p in merged
        if p.startswith(prefix)
        and "/" not in p[len(prefix) :]
        and table_of(p) == "registered_tables"
    ]


def _directory(path: str) -> str:
    """The directory a domain's ``domain.yaml`` at ``path`` describes, with its trailing slash."""
    return path[: path.rindex("/") + 1] if "/" in path else ""


def _held(merged: Tree, path: str) -> bool:
    """Whether a live object in ``merged`` holds the domain at ``path``."""
    domain = _domain_id_of(path)
    if any(not merged[t].get("retired") for t in _tables_in(merged, path)):
        return True
    return any(
        other != path and not body.get("retired") and _names_domain(body, domain)
        for other, body in merged.items()
    )


def _names_domain(value: Any, domain: str) -> bool:
    if isinstance(value, dict):
        return any(
            (k in _DOMAIN_KEYS and v == domain)
            or (k in _DOMAIN_LISTS and isinstance(v, list) and domain in v)
            or _names_domain(v, domain)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_names_domain(v, domain) for v in value)
    return False


def _travelled(source: Tree, merged: Tree, path: str) -> str | None:
    """The path of the source's retirement of the domain at ``path`` that the merge carried in --
    the latest, when it was retired there more than once -- or None when it carries none."""
    domain = _domain_id_of(path)
    carried = [
        p
        for p, body in source.items()
        if table_of(p) == "domains"
        and body.get("retired")
        and body.get("retired_id") == domain
        and merged.get(p) == body
    ]
    if not carried:
        return None
    return max(carried, key=lambda p: (str(source[p].get("status_at")), p))


def _move_retired_domain(
    merged: Tree, path: str, stamp: dict[str, Any], joined: str | None
) -> None:
    """Move the domain at ``path`` and the tables in it to the key it is retired under -- the one
    at ``joined`` when the merge carried one in, else a new one -- and re-point every reference to
    either. A table the joined retirement already holds is the one that stands."""
    domain = _domain_id_of(path)
    if joined is None:
        new_path = domain_path(retirement.retired_key(domain))
        merged[new_path] = {**merged.pop(path), **stamp, "retired_id": domain}
    else:
        new_path = joined
        del merged[path]
    key = _domain_id_of(new_path)
    old_dir, new_dir = _directory(path), _directory(new_path)
    moved = {t: new_dir + t[len(old_dir) :] for t in _tables_in(merged, path)}
    for old, new in moved.items():
        body = merged.pop(old)
        merged.setdefault(new, body)
    for p, body in merged.items():
        merged[p] = _rekeyed(repointed(body, moved), domain, key)


def _rekeyed(value: Any, domain: str, key: str) -> Any:
    """``value`` with each reference to ``domain`` by id re-pointed to ``key``."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in _DOMAIN_KEYS and v == domain:
                out[k] = key
            elif k in _DOMAIN_LISTS and isinstance(v, list):
                out[k] = [key if m == domain else m for m in v]
            else:
                out[k] = _rekeyed(v, domain, key)
        return out
    if isinstance(value, list):
        return [_rekeyed(v, domain, key) for v in value]
    return value


def _retired(
    body: dict[str, Any], stamp: dict[str, Any], kind: str | None = None
) -> dict[str, Any]:
    """``body`` retired with ``stamp``; one retired already keeps its own who, when and why."""
    if body.get("retired"):
        return body
    if kind == "glossary_terms":
        held = {k: v for k, v in body.items() if k != "retire_on"}
        return {**held, **_TERM_RETIRED, **stamp}
    return {**body, **stamp}


def _keeping_retired(
    path: str, carried: dict[str, Any], held: dict[str, Any] | None, stamp: dict[str, Any]
) -> dict[str, Any]:
    """The source's table file, with each column and relationship the target's ``held`` file has
    and the source's lacks kept in it, retired (REQ-2248)."""
    if held is None or table_of(path) != "registered_tables":
        return carried
    body = dict(carried)
    for part, key in _RETIRED_PARTS.items():
        ours: list[dict[str, Any]] = list(carried.get(part) or [])
        present = {item[key] for item in ours}
        kept = [_retired(item, stamp) for item in held.get(part) or [] if item[key] not in present]
        if kept:
            items: list[dict[str, Any]] = [*ours, *kept]
            body[part] = sorted(items, key=lambda i, k=key: str(i[k]))
    return body


def _chosen(
    selection: list[str] | None, source: Tree, target: Tree, removals: bool
) -> tuple[set[str], list[str]]:
    """The paths the merge acts on, and those among them the selection required without naming."""
    if selection is None:
        return set(source) | set(target), []
    # A table named by the target's own path for it is the one the source holds at another.
    moves = renames(source, target)
    renamed = set(moves.values())
    named = {p if p in source else moves.get(p, p) for p in selection}
    for path in sorted(named):
        if path not in source and path not in target:
            raise MergeSelectionError(
                f"the selection names {path!r}, which neither environment holds"
            )
        if path not in source and not removals:
            raise MergeSelectionError(
                f"the selection names {path!r}, which the source does not hold; carrying its "
                f"absence is a removal, and removals are asked for separately"
            )
    chosen = set(named)
    pulled_in: list[str] = []
    queue = sorted(named & set(source))
    while queue:
        path = queue.pop()
        for needed in sorted(requirements(path, source[path], source)):
            # What the target already holds is not carried for the selection's sake: the selection
            # said which objects to bring, and the target's own version of the rest stays. A table it
            # holds at another path is not held at this one, whatever is: its rename is carried.
            held = needed in target and needed not in renamed
            if held or needed in chosen or needed not in source:
                continue
            chosen.add(needed)
            pulled_in.append(needed)
            queue.append(needed)
    return chosen, sorted(pulled_in)


def requirements(path: str, body: dict[str, Any], source: Tree) -> set[str]:
    """The paths ``path``'s object cannot stand without: what it references by name or address."""
    kind = table_of(path)
    needs: set[str] = set()
    if kind == "registered_tables":
        needs.add(domain_path("/".join(path.split("/")[:-2])))
        if body.get("source_id") is not None:
            needs.add(kind_path(KIND_DIRS["sources"], body["source_id"]))
        for rel in body.get("relationships") or []:
            needs.update(p for p in (rel.get("target"), rel.get("via")) if p is not None)
        needs.update(ref["term"] for ref in body.get("glossary") or [])
        needs.update(ref["term"] for ref in body.get("glossary_values") or [])  # REQ-2385
        needs.update(ref["term"] for ref in body.get("class_term") or [])  # REQ-2130
        needs.update(g["term"] for g in body.get("groundings") or [])  # REQ-2281
        needs.update(link["target"] for link in body.get("meta_links") or [])
        # REQ-2281 (amended 2026-12-29): what a generated view's SQL is written from.
        needs.update(
            kind_path(KIND_DIRS["metrics"], name)
            for name in (body.get("view_metrics") or {}).get("metrics") or []
        )
        if body.get("golden_record"):
            needs.update(_entity_terms(body["golden_record"]["entity"], source))
    elif kind == "data_products":
        if body.get("domain_id") is not None:
            needs.add(domain_path(body["domain_id"]))
        # REQ-1634: a product stands on its members, which its file names.
        needs.update(member["table"] for member in body.get("tables") or [])
        needs.update(
            kind_path(COMMANDS_DIR, member["command_name"]) for member in body.get("commands") or []
        )
    elif kind == "agents":  # REQ-2465: the domains and commands it names
        needs.update(domain_path(d) for d in (body["domain_id"], *body.get("other_domains", [])))
        needs.update(kind_path(COMMANDS_DIR, name) for name in body.get("commands", []))
    elif kind == "property_graphs":  # REQ-2515: its domain, and the tables its definition names
        needs.add(domain_path(body["domain_id"]))
        needs.update(_graph_tables(body["definition"], source))
    elif kind == "glossary_terms":
        needs.update(edge["to"] for edge in body.get("edges") or [])
        needs.update(  # REQ-2178: the commands that carry it out
            kind_path(COMMANDS_DIR, link["command_name"]) for link in body.get("commands") or []
        )
        # REQ-2281 (amended 2026-12-03): its entity block's canonical sources' tables.
        for block in body.get("entity") or []:
            needs.update(c["table"] for c in block.get("canonical") or [])
    elif kind == "metrics":
        needs.update(_metric_tables(body.get("expression"), source))
        if body.get("term") is not None:  # REQ-2243: the term the metric names
            needs.add(body["term"])
    return needs


def _entity_terms(entity: str, source: Tree) -> set[str]:
    """The term file whose entity block is ``entity``: an entity's name is unique in the org."""
    return {
        path
        for path, body in source.items()
        if table_of(path) == "glossary_terms"
        and any(block["name"] == entity for block in body.get("entity") or [])
    }


def _graph_tables(definition: str, source: Tree) -> set[str]:  # REQ-2515
    """The table files a declared graph's definition names."""
    from provisa.core.env_identity import named_as
    from provisa.core.repositories.integrity import tables_in_sql

    said = tables_in_sql(definition)
    return {
        path
        for path, body in source.items()
        if table_of(path) == "registered_tables"
        and any(named_as(path, body).include(table) for table in said)
    }


def _metric_tables(expression: str | None, source: Tree) -> set[str]:
    """The table files a metric's expression reads (``SUM(orders.amount)`` reads ``orders``).

    Resolved against the source's own tables by the name the expression uses for one -- its alias,
    else its physical name. An expression that does not parse names no table here; the metric's own
    save refused such an expression, so this is not where it is reported.
    """
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    if not expression:
        return set()
    try:
        parsed = sqlglot.parse_one(expression)
    except SqlglotError:
        return set()
    named = {column.table for column in parsed.find_all(exp.Column) if column.table}
    return {
        path
        for path, body in source.items()
        if table_of(path) == "registered_tables"
        and (body.get("alias") or body.get("table_name")) in named
    }
