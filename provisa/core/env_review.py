# Copyright (c) 2026 Kenneth Stott
# Canary: cd823c81-d344-4eab-a0e1-f8a5065c8625
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Who is asked to review a branch on the org's git host (REQ-1551): the stewards of every domain
the branch's changes touch.

A person is eligible only with a git id on their user record (``user_profiles.git_id``): the host
knows its own accounts, and nobody else can be asked there.

WHAT A CHANGE TOUCHES. A file's own domains always: the directory a table or a domain is in, the
domain a product or a command names, the domains a term is in, the domains of the tables a metric
reads. And the domains the CHANGED PARTS of the file name: a relationship is written in its source
table's file alone, so one added, removed or edited there touches its target's domain (and that of
the table or command it goes through) as well. An unchanged relationship touches nothing: editing
a column of a table is not a matter for every domain the table is joined to.
"""

# Requirements: REQ-1551, REQ-609

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from functools import cached_property
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.env_classes import SEEDED_AT_CREATION
from provisa.core.env_deploy import PROJECTED, _domain_id_of, _domain_of, in_scope, table_of
from provisa.core.env_files import kind_path, load
from provisa.core.env_merge import _metric_tables
from provisa.core.env_project import COMMANDS_DIR

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

Files = Mapping[str, str]
Body = dict[str, Any]

#: What a merge carries (``env_merge._merge``): a role's file is each environment's own.
_SCOPE = PROJECTED - SEEDED_AT_CREATION
#: The keys that name a domain, a list of domains, a table by its path, and a command by its name.
_DOMAIN_KEYS = frozenset({"domain_id", "parent_domain_id"})
_DOMAIN_LISTS = frozenset({"allowed_domains", "other_domains"})
_TABLE_KEYS = frozenset({"target", "via", "table"})
_COMMAND_KEYS = frozenset({"target_function_name", "command_name"})


class _Side:
    """The model on one side of the change: its files, parsed whole only when a file's domains are
    written in other files (a metric's, a term's)."""

    def __init__(self, files: Files) -> None:
        self.files = files

    def body(self, path: str) -> Body:
        """The file at ``path``; a file this side does not hold has nothing in it."""
        return load({path: self.files[path]})[path] if path in self.files else {}

    @cached_property
    def tables(self) -> dict[str, Body]:
        return load({p: t for p, t in self.files.items() if table_of(p) == "registered_tables"})

    def command_domain(self, name: str) -> set[str]:
        return _named({"domain_id": self.body(kind_path(COMMANDS_DIR, name)).get("domain_id")})

    def own(self, path: str) -> set[str]:
        """The domains the object at ``path`` is in, on this side."""
        if path not in self.files:
            return set()
        kind = table_of(path)
        if kind == "domains":
            return {_domain_id_of(path)}
        if kind == "registered_tables":
            return {_domain_of(path)}
        body = self.body(path)
        found = _named({k: body.get(k) for k in ("domain_id", *_DOMAIN_LISTS)})
        if kind == "metrics":
            found |= {_domain_of(p) for p in _metric_tables(body.get("expression"), self.tables)}
        elif kind in ("glossary_terms", "erd_layouts"):
            found |= {d["domain_id"] for d in body.get("domains") or []}
            if kind == "glossary_terms":
                # REQ-1591: a term on a table is in the table's domain, and the table's file says so.
                found |= {_domain_of(p) for p, table in self.tables.items() if _on(path, table)}
        return found

    def referenced(self, part: Any) -> set[str]:
        """The domains ``part`` of a file names, itself or through a table or a command."""
        if isinstance(part, list):
            return {d for item in part for d in self.referenced(item)}
        if not isinstance(part, dict):
            return set()
        found = _named(part)
        for key, value in part.items():
            if key in _TABLE_KEYS and isinstance(value, str) and value in self.files:
                found.add(_domain_of(value))
            elif key in _COMMAND_KEYS and isinstance(value, str):
                found |= self.command_domain(value)
            else:
                found |= self.referenced(value)
        return found


def _named(part: Body) -> set[str]:
    """The domains ``part``'s own keys name by id. ``*`` in a list is every domain, and names none."""
    found = {part[k] for k in _DOMAIN_KEYS if part.get(k)}
    for key in _DOMAIN_LISTS:
        found |= {d for d in part.get(key) or [] if d != "*"}
    return found


def _on(term: str, table: Body) -> bool:
    """Whether ``table``'s file puts the term at path ``term`` on the table or a part of it."""
    parts = ("glossary", "glossary_values", "groundings", "class_term")
    return any(ref["term"] == term for part in parts for ref in table.get(part) or [])


def _changed(ours: Any, theirs: Any) -> Iterator[Any]:
    """The parts of ``ours`` that ``theirs`` does not hold: the keys that differ, and in a list the
    whole of each item that is not in the other."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        for key, value in ours.items():
            other = theirs.get(key)
            if value == other:
                continue
            if isinstance(value, list):
                kept = other if isinstance(other, list) else []
                # Under its key: a list of domains is known by the key that holds it.
                yield {key: [item for item in value if item not in kept]}
            elif isinstance(value, dict):
                yield from _changed(value, other if isinstance(other, dict) else {})
            else:
                yield {key: value}


def touched_domains(before: Files, after: Files) -> set[str]:
    """The ids of the domains touched by the change from ``before`` to ``after``, two trees of
    model files. An object in no domain (the root's tables, a calendar) touches none."""
    old, new = _Side(before), _Side(after)
    touched: set[str] = set()
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path) or not in_scope(path, _SCOPE):
            continue
        was, now = old.body(path), new.body(path)
        touched |= old.own(path) | new.own(path)
        for side, ours, theirs in ((old, was, now), (new, now, was)):
            for part in _changed(ours, theirs):
                touched |= side.referenced(part)
    return touched - {""}


def branch_domains(org_id: str, head: str, base: str) -> set[str]:
    """The domains touched by what commit ``head`` adds to commit ``base``'s line: the changes since
    the two last shared a commit, which are the ones the host shows. Two lines that share none
    differ by the whole of ``head``."""
    from provisa.core.env_repo import files_at, merge_base

    shared = merge_base(org_id, head, base)
    before = files_at(org_id, shared) if shared is not None else {}
    return touched_domains(before, files_at(org_id, head))


def eligible(
    domains: Iterable[str],
    stewards: Mapping[str, Iterable[str]],
    git_ids: Mapping[str, str],
) -> dict[str, list[str]]:
    """domain -> the git ids to ask for it: those of its ``stewards`` who have one. A domain with
    nobody to ask is there with an empty list, so the answer says so."""
    return {
        domain: sorted({git_ids[u] for u in stewards.get(domain, ()) if u in git_ids})
        for domain in sorted(domains)
    }


async def git_ids(admin_db: "Database", user_ids: Iterable[str]) -> dict[str, str]:
    """user id -> the git id on their user record, for those of ``user_ids`` who have one."""
    from provisa.core.schema_admin import user_profiles

    async with admin_db.acquire() as conn:
        rows = await conn.execute_core(
            select(user_profiles.c.user_id, user_profiles.c.git_id).where(
                user_profiles.c.user_id.in_(sorted(set(user_ids))),
                user_profiles.c.git_id.is_not(None),
            )
        )
        return {r.user_id: r.git_id for r in rows.fetchall()}


async def reviewers(
    admin_db: "Database", conn: "Connection", domains: Iterable[str]
) -> dict[str, list[str]]:
    """domain -> the git ids asked to review for it. ``conn`` reads the org's own model store, whose
    entitlements say who stewards what: an environment is created without them (``env_classes``), and
    a branch must not name its own reviewers."""
    from provisa.entitlements.owners import DOMAINS, holders

    wanted = set(domains)
    stewards = {d: who for d, who in (await holders(conn, DOMAINS)).items() if d in wanted}
    return eligible(
        wanted, stewards, await git_ids(admin_db, {u for who in stewards.values() for u in who})
    )
