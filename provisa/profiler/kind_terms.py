# Copyright (c) 2026 Kenneth Stott
# Canary: 6a98ed51-8ed7-47ad-b258-02435a6801c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every classification kind is a term in the ontology (REQ-2147, amended 2026-12-20).

Each kind of the org, shipped or its own, enabled or not, names a glossary term (``Kind.term``).
That term exists from the moment the kind does: :func:`sync` creates it, approved, with a definition
written from the kinds naming it -- what a value is (the kind's noun) and how it is recognised (its
test, in words). Several kinds may name one term (IPv4 and IPv6 address both name ``ip address``):
the definition is written from all of them.

The sync is the one writer, run at every build of an org's model (startup) and after every change
of the org's kinds (the kinds' routes). It reads the kinds as they are now and the terms it
adopted (``glossary_term_sources`` rows of catalog ``classification``), so a second run with
nothing changed writes nothing.

- A term of the kind's name already there (a column's derived term, a steward's) is adopted, not
  duplicated: every term of that name, one per domain where several domains hold it (REQ-1591).
  None there: one is created with no domain, which the column a confirmed suggestion links in any
  domain then takes (``glossary_repo._find_or_create_term``).
- A definition is written where the term has none, and rewritten when the kinds change only where
  it is still the one written from the kinds as they were: a steward's wording wins.
- A term no kind names any more (an added kind deleted, or its term renamed) is deprecated unless a
  column still carries it; a kind naming it again restores it.
- Disabling a kind keeps its term: a disabled kind is still a kind of the org.
- The term of a sensitive kind carries pii, while it is still a Concept holding no column, and
  passes it to each column once one is linked (REQ-2145, amended 2026-12-20). The tag comes off
  when the kinds naming the term were sensitive and none is any more; a steward's pii on the term
  of a kind that never was sensitive is left alone.

Every write goes through the model store (REQ-1919): ``glossary_repo`` for the terms, ``tag_repo``
for the pii tag.
"""

# Requirements: REQ-2147, REQ-2145

from __future__ import annotations

import datetime
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.term_tags import KIND_TERM_CATALOG
from provisa.profiler.classify import Kind, kind_of

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The ``glossary_term_sources.catalog`` of a term a classification kind names: its catalog_ref is
#: the ids of the kinds naming it.
CATALOG = KIND_TERM_CATALOG

#: The tag the term of a sensitive kind carries (REQ-2145, amended 2026-12-20).
PII = "pii"

#: The reason a kind's term is deprecated with when no kind names it; a term deprecated with it is
#: restored when a kind names it again (a steward's own deprecation is left alone).
UNNAMED_REASON = "no classification kind names this term any more"

#: The transaction lock the sync takes: the workers building one org at once each sync, and the
#: second must find the terms the first created, not create them again.
_SYNC_LOCK_KEY = 0x50524F5649534139


def term_name(kind: Kind) -> str:
    """The glossary name of the kind's term (REQ-1844: every term name is lowercase)."""
    return kind.term.strip().lower()


def test_in_words(kind: Kind) -> str:
    """How a value is recognised as the kind, said as the sampled values' predicate: a shipped
    kind's own words; a custom kind's pattern, the characters it ignores and the shipped check it
    takes."""
    if not kind.custom:
        return kind.passes
    said = f"match the pattern {kind.pattern}"
    if kind.ignore:
        said += f" once the characters matching {kind.ignore} are removed"
    if kind.check:
        said += f", and {kind_of(kind.check).passes}"
    return said


def definition_of(kinds: Iterable[Kind]) -> str:
    """The definition of the term ``kinds`` name: what a value is, then how each kind recognises
    one. Ordered by kind id, so the same kinds always write the same words."""
    ordered = sorted(kinds, key=lambda k: k.id)
    if not ordered:
        raise ValueError("a kind's term is defined from at least one kind")
    what = " or ".join(k.noun for k in ordered)
    out = [what[:1].upper() + what[1:] + "."]
    for k in ordered:
        out.append(f"A column's values are recognised as {k.noun} when they {test_in_words(k)}.")
    return " ".join(out)


def by_term(kinds: Iterable[Kind]) -> dict[str, tuple[Kind, ...]]:
    """The kinds naming each term, by the term's name."""
    out: dict[str, list[Kind]] = {}
    for k in kinds:
        out.setdefault(term_name(k), []).append(k)
    return {name: tuple(held) for name, held in out.items()}


def _ref(kinds: Iterable[Kind]) -> str:
    return " ".join(sorted(k.id for k in kinds))


async def adopted(conn: "Connection") -> dict[int, dict[str, Any]]:
    """Every term a kind named, by id: its name, definition, status flags and the kinds' ids it was
    last adopted for."""
    from provisa.core.schema_org import glossary_term_sources as src
    from provisa.core.schema_org import glossary_terms as gt

    rows = (
        await conn.execute_core(
            select(
                gt.c.id,
                gt.c.name,
                gt.c.definition,
                gt.c.approved,
                gt.c.retired,
                gt.c.deprecated,
                gt.c.deprecation_asserted,
                gt.c.status_reason,
                src.c.catalog_ref,
            )
            .join(src, src.c.term_id == gt.c.id)
            .where(src.c.catalog == CATALOG)
        )
    ).fetchall()
    return {r.id: dict(r._mapping) for r in rows}


async def term_ids(conn: "Connection") -> dict[str, list[int]]:
    """The ids of the terms the kinds name, by the term's name (several where several domains
    each hold a term of the name, REQ-1591)."""
    out: dict[str, list[int]] = {}
    for term_id, row in sorted((await adopted(conn)).items()):
        out.setdefault(row["name"], []).append(term_id)
    return out


async def _term_rows(conn: "Connection", ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    from provisa.core.schema_org import glossary_terms as gt

    rows = (
        await conn.execute_core(
            select(
                gt.c.id,
                gt.c.name,
                gt.c.definition,
                gt.c.approved,
                gt.c.retired,
                gt.c.deprecated,
                gt.c.deprecation_asserted,
                gt.c.status_reason,
            ).where(gt.c.id.in_(sorted(set(ids))))
        )
    ).fetchall()
    return {r.id: dict(r._mapping) for r in rows}


async def _terms_for(conn: "Connection", name: str, held: dict[int, dict]) -> list[int]:
    """The terms the kinds naming ``name`` define: those already adopted under the name, else
    every term of that name there is (one per domain, REQ-1591), else a new one with no domain."""
    from provisa.core.repositories import glossary as glossary_repo

    mine = [t for t, row in held.items() if row["name"] == name]
    if mine:
        return sorted(mine)
    found = await glossary_repo.terms_named(conn, name)
    if found:
        return sorted(found)
    # REQ-1591: a kind is the org's, not a domain's, so its term is declared in none; the column a
    # confirmed suggestion links takes it from any domain (_derivation_target).
    return [await glossary_repo.create_abstract_term(conn, name, domains=set())]


def _sensitive(kinds: Iterable[Kind]) -> bool:
    return any(k.sensitive for k in kinds)


async def _set_pii(conn: "Connection", term_id: int, *, carried: bool) -> None:
    """Put pii on the term, or take it off; nothing written when it is already so."""
    from provisa.core.models import TagAssignment
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.core.repositories import tag as tag_repo

    held = any(t["tag_id"] == PII for t in await glossary_repo.term_tags(conn, term_id))
    if held == carried:
        return
    assignment = TagAssignment(tag_id=PII, object_type="term", term_id=term_id)
    if carried:
        await tag_repo.assign(conn, assignment)
    else:
        await tag_repo.unassign(conn, PII, assignment.object_key(), "term")


async def sync(
    conn: "Connection", after: Iterable[Kind], before: Iterable[Kind] | None = None
) -> None:
    """Make the org's glossary hold a term for every kind of ``after``, every kind of the org,
    enabled or not (see the module docstring).

    ``before`` is the org's kinds as they were before the change being saved, when there was one:
    a definition still the one written from them is the kinds' own, and is rewritten. At a build
    there is no change, and only a term with no definition is written. Run in the caller's
    transaction, which the sync's lock lasts for."""
    from provisa.core.glossary import term_status
    from provisa.core.repositories import glossary as glossary_repo

    await conn.advisory_xact_lock(_SYNC_LOCK_KEY)
    now = datetime.datetime.now(datetime.UTC)
    wanted = by_term(after)
    was = by_term(before) if before is not None else {}
    held = await adopted(conn)
    for name, kinds in sorted(wanted.items()):
        definition = definition_of(kinds)
        earlier = definition_of(was[name]) if name in was else None
        ids = await _terms_for(conn, name, held)
        rows = await _term_rows(conn, ids)
        for term_id in ids:
            row = rows[term_id]
            current = (row["definition"] or "").strip()
            if not current or (current == earlier and current != definition):
                await glossary_repo.set_definition(conn, term_id, definition)
                current = definition
            if row["deprecation_asserted"] and row["status_reason"] == UNNAMED_REASON:
                # The sync deprecated it when no kind named it; a kind names it again.
                await glossary_repo.restore_term(conn, term_id, by=None)
                row = {**row, "deprecation_asserted": False}
            if row["deprecated"] and not row["retired"]:
                # It held columns once and lost them (_settle_terms); the kind keeps it in service.
                await glossary_repo.keep_in_service(conn, term_id)
                row = {**row, "deprecated": False}
            if term_status(row) == "draft" and current:
                await glossary_repo.approve_term(conn, term_id, by=None)
            if _sensitive(kinds):
                await _set_pii(conn, term_id, carried=True)
            elif name in was and _sensitive(was[name]):
                await _set_pii(conn, term_id, carried=False)  # the kind is no longer sensitive
            ref = _ref(kinds)
            if held.get(term_id, {}).get("catalog_ref") != ref:
                await glossary_repo.add_term_source(
                    conn, term_id, catalog=CATALOG, catalog_ref=ref, at=now
                )
    today = now.date()
    for term_id, row in sorted(held.items()):
        if row["name"] in wanted or term_status(row) != "approved":
            continue
        if await glossary_repo.term_column_count(conn, term_id):
            continue  # a column still carries it
        await glossary_repo.deprecate_term(
            conn, term_id, reason=UNNAMED_REASON, retire_on=None, by=None, today=today
        )


async def seed(conn: "Connection") -> None:
    """The build's sync (REQ-2147), on the caller's connection to the org's model: every kind of
    the org has its term."""
    from provisa.profiler.classifications import org_kinds_on

    async with conn.transaction():
        await sync(conn, (await org_kinds_on(conn)).values())
