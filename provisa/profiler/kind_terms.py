# Copyright (c) 2026 Kenneth Stott
# Canary: 6a98ed51-8ed7-47ad-b258-02435a6801c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A classification kind's term appears with its first column (REQ-2147, amended 2026-12-21).

Each kind of the org, shipped or its own, names a glossary term (``Kind.term``). The term exists
only once a column of the org is confirmed as the kind (or a steward adds it): a kind no column
carries puts no term in the glossary. When the first column is linked
(:func:`took_column`, from the classification accept paths) the term is adopted: defined from the
kinds naming it -- what a value is (the kind's noun) and how it is recognised (its test, in words)
--, approved, and, for a sensitive kind, marked pii (REQ-2145). Several kinds may name one term
(IPv4 and IPv6 address both name ``ip address``): the definition is written from all of them.

The sync keeps the adopted terms (``glossary_term_sources`` rows of catalog ``classification``) in
step with the kinds, at every build of an org's model (startup) and after every change of the
org's kinds (the kinds' routes). It never creates a term. A second run with nothing changed
writes nothing.

- An adopted term holding a column: its definition is rewritten when the kinds change only where
  it is still the one written from the kinds as they were (a steward's wording wins); its pii
  follows the kinds' sensitivity; a deprecation the sync made is lifted.
- An adopted term holding no column loses its pii: a pii mark on a term holding no column reaches
  nothing, and on a Concept it is a tag on the wrong kind of term (REQ-2145, tag_wrong_kind). Its
  first column puts it back. One whose wording no steward edited is also deprecated; one a steward
  worded is otherwise left alone.
- A term no kind names any more (an added kind deleted, or its term renamed) is deprecated unless a
  column still carries it.
- Disabling a kind keeps its term: a disabled kind is still a kind of the org.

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

#: The tag the term of a sensitive kind carries once it holds a column (REQ-2145).
PII = "pii"

#: The reason a kind's term is deprecated with when no kind names it.
UNNAMED_REASON = "no classification kind names this term any more"

#: The reason a kind's term is deprecated with when no column carries it (REQ-2147, amended
#: 2026-12-21).
NO_COLUMN_REASON = "no column is confirmed as this classification kind"

#: The deprecations the sync makes, lifted when the term holds a column a kind names it for (a
#: steward's own deprecation is left alone).
_SYNC_REASONS = (UNNAMED_REASON, NO_COLUMN_REASON)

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
    """The ids of the in-service terms the kinds name, by the term's name (several where several
    domains each hold a term of the name, REQ-1591). A kind no column carries has none
    (REQ-2147, amended 2026-12-21)."""
    from provisa.core.glossary import term_status

    out: dict[str, list[int]] = {}
    for term_id, row in sorted((await adopted(conn)).items()):
        if term_status(row) in ("draft", "approved"):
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


async def _keep(
    conn: "Connection",
    term_id: int,
    row: dict[str, Any],
    kinds: tuple[Kind, ...],
    was: tuple[Kind, ...] | None,
    now: datetime.datetime,
) -> None:
    """The term ``kinds`` name, holding a column: defined from the kinds where it has no wording or
    still the wording of the kinds as they ``was``, in service, approved, pii as the kinds are
    sensitive, and adopted for the kinds."""
    from provisa.core.glossary import term_status
    from provisa.core.repositories import glossary as glossary_repo

    adopted_for = row.get("catalog_ref")
    definition = definition_of(kinds)
    earlier = definition_of(was) if was else None
    current = (row["definition"] or "").strip()
    if not current or (current == earlier and current != definition):
        await glossary_repo.set_definition(conn, term_id, definition)
    if row["deprecation_asserted"] and row["status_reason"] in _SYNC_REASONS:
        await glossary_repo.restore_term(conn, term_id, by=None)
    if row["deprecated"] and not row["retired"]:
        # It held columns once and lost them (_settle_terms); a column holds it again.
        await glossary_repo.keep_in_service(conn, term_id)
    row = (await _term_rows(conn, [term_id]))[term_id]
    if term_status(row) == "draft" and (row["definition"] or "").strip():
        await glossary_repo.approve_term(conn, term_id, by=None)
    if _sensitive(kinds):
        await _set_pii(conn, term_id, carried=True)
    elif was and _sensitive(was):
        await _set_pii(conn, term_id, carried=False)  # the kind is no longer sensitive
    ref = _ref(kinds)
    if adopted_for != ref:
        await glossary_repo.add_term_source(conn, term_id, catalog=CATALOG, catalog_ref=ref, at=now)


async def took_column(conn: "Connection", term_id: int) -> None:
    """A column of the org was just confirmed as a kind and linked to ``term_id``, the kind's term
    (REQ-2147, amended 2026-12-21): the term is defined from every kind of the org naming it
    (unless a steward has worded it), approved, marked pii for a sensitive kind and adopted. Run
    in the caller's transaction, after the link."""
    from provisa.profiler.classifications import org_kinds_on

    rows = await _term_rows(conn, [term_id])
    row = rows[term_id]
    kinds = by_term((await org_kinds_on(conn)).values())[row["name"].strip().lower()]
    held = await adopted(conn)
    row = {**row, "catalog_ref": held.get(term_id, {}).get("catalog_ref")}
    await _keep(conn, term_id, row, kinds, None, datetime.datetime.now(datetime.UTC))


async def _deprecate(conn: "Connection", term_id: int, reason: str, today: datetime.date) -> None:
    from provisa.core.repositories import glossary as glossary_repo

    await glossary_repo.deprecate_term(
        conn, term_id, reason=reason, retire_on=None, by=None, today=today
    )


async def sync(
    conn: "Connection", after: Iterable[Kind], before: Iterable[Kind] | None = None
) -> None:
    """Keep the terms the org's kinds adopted in step with ``after``, every kind of the org,
    enabled or not (see the module docstring). Creates no term.

    ``before`` is the org's kinds as they were before the change being saved, when there was one:
    a definition still the one written from them is the kinds' own, and is rewritten. At a build
    there is no change, and only a term with no definition is written. Run in the caller's
    transaction, which the sync's lock lasts for."""
    from provisa.core.glossary import term_status
    from provisa.core.repositories import glossary as glossary_repo

    await conn.advisory_xact_lock(_SYNC_LOCK_KEY)
    now = datetime.datetime.now(datetime.UTC)
    today = now.date()
    wanted = by_term(after)
    was = by_term(before) if before is not None else {}
    for term_id, row in sorted((await adopted(conn)).items()):
        name = row["name"]
        kinds = wanted.get(name)
        held = await glossary_repo.term_column_count(conn, term_id)
        if kinds is not None and held:
            await _keep(conn, term_id, row, kinds, was.get(name), now)
            continue
        if held:
            continue  # a column still carries a term no kind names
        # A pii mark on a term holding no column reaches nothing, and on a Concept it is a tag on
        # the wrong kind of term (REQ-2145); the first column puts it back (took_column).
        await _set_pii(conn, term_id, carried=False)
        if term_status(row) != "approved":
            continue  # deprecated already (its last column left it, or a steward's)
        if kinds is None:
            await _deprecate(conn, term_id, UNNAMED_REASON, today)
            continue
        current = (row["definition"] or "").strip()
        kinds_words = {definition_of(kinds)}
        if name in was:
            kinds_words.add(definition_of(was[name]))
        if current and current not in kinds_words:
            continue  # a steward worded it: left alone
        await _deprecate(conn, term_id, NO_COLUMN_REASON, today)


async def seed(conn: "Connection") -> None:
    """The build's sync (REQ-2147), on the caller's connection to the org's model."""
    from provisa.profiler.classifications import org_kinds_on

    async with conn.transaction():
        await sync(conn, (await org_kinds_on(conn)).values())
