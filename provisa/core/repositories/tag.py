# Copyright (c) 2026 Kenneth Stott
# Canary: 21fe6831-1a92-4290-a21a-ec4ddd5d5d5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tag registry + assignment repository, via SQLAlchemy Core (dialect-portable).

One org-level registry (REQ-1373); assignments attach tags to sources, tables,
columns, and relationships (REQ-1377). The system tags are code-defined
intrinsics (models.SYSTEM_TAGS) — present in every install, never stored — so the
tags table holds user tags only, and reads synthesize the system tags in front of
it. System-tag immutability is enforced at the mutation layer.
"""

# Requirements: REQ-1373, REQ-1375, REQ-1377

import datetime as _dt
from collections.abc import Mapping, Sequence

from provisa.core import model_change, model_uri, nl_timestamp
from provisa.core.ontology_exclusion import (
    EXCLUDING_TAG,
    built_in_technical,
    excludes,
    technical_domains,
)
from provisa.core.registration_tags import MODEL, PERSON, SOURCE
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as _delete, func, select, update

from provisa.core.models import (
    LIBRARY_TAG_OBJECT_TYPES,
    DERIVED_TAG_IDS,
    DERIVED_TAGS,
    SYSTEM_TAG_IDS,
    RowRuleRef,
    SYSTEM_TAGS,
    Tag,
    TagAssignment,
    TagParamValue,
    base_tag_id,
)
from provisa.core.repositories import retirement
from provisa.core.repositories.consequences import admit_delete
from provisa.core.repositories.integrity import Dependent, ObjectRef
from provisa.reference_library import citations
from provisa.core.schema_org import (
    glossary_terms,
    metrics,
    reference_document_tags,
    registered_tables,
    relationships,
    rls_rules,
    table_columns,
    tag_assignments,
    tag_param_values,
    tags,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _code_tag_row(tag: Tag) -> dict:
    return {
        "id": tag.id,
        "description": tag.description,
        "applies_to": list(tag.applies_to),
        "is_system": True,
        "derived": tag.derived,
        "reason_policy": tag.reason_policy,
        "expires_policy": tag.expires_policy,
        "param_policy": tag.param_policy,
        "sensitive": tag.sensitive,
        "requires_citation": tag.requires_citation,
        "required": tag.required,
        "allowed_domains": list(tag.allowed_domains),
        "copy_to_derived": tag.copy_to_derived,
    }


def _user_tag_row(row) -> dict:
    # The tags table holds user tags only, so nothing in it is ever derived (REQ-1443) — the
    # column does not exist and the flag is supplied here rather than defaulted at every reader.
    return {**dict(row._mapping), "derived": False}


def as_model(row: Mapping[str, Any]) -> Tag:
    """A tag :func:`list_all` reads, as the in-memory configuration holds it."""
    return Tag(
        id=row["id"],
        description=row["description"],
        applies_to=list(row["applies_to"] or []),
        is_system=bool(row["is_system"]),
        derived=bool(row["derived"]),
        reason_policy=row["reason_policy"],
        expires_policy=row["expires_policy"],
        param_policy=row["param_policy"],  # REQ-1467
        sensitive=bool(row["sensitive"]),  # REQ-1943
        requires_citation=bool(row["requires_citation"]),  # REQ-2208
        required=bool(row["required"]),
        allowed_domains=list(row["allowed_domains"] or []),
        copy_to_derived=row["copy_to_derived"],  # REQ-1375
    )


async def upsert(conn: "Connection", tag: Tag) -> None:  # REQ-1373, REQ-1919
    """Create the tag, or replace its definition. One that leaves out whether the tag is copied to
    derived columns, as a configuration file may, keeps what the stored tag says (REQ-1375)."""
    model_change.name("upsert", model_change.uri(model_uri.tag_uri, tag.id))  # REQ-1524
    # REQ-2248: a retired tag keeps its id; a save under it would bring it back.
    held = (await conn.execute_core(select(tags.c.retired).where(tags.c.id == tag.id))).fetchone()
    if held is not None and held.retired:
        raise retirement.RetiredNameTaken("tag", tag.id)
    await conn.upsert(
        tags,
        {
            "id": tag.id,
            "description": tag.description,
            "applies_to": tag.applies_to,
            "is_system": tag.is_system,
            "reason_policy": tag.reason_policy,
            "expires_policy": tag.expires_policy,
            "param_policy": tag.param_policy,
            "sensitive": tag.sensitive,
            "requires_citation": tag.requires_citation,  # REQ-2208
            "required": tag.required,  # REQ-2208 (THE TAGS REPORT)
            "allowed_domains": list(tag.allowed_domains),  # REQ-2208 (A TAG IS OFFERED BY DOMAIN)
            "copy_to_derived": tag.copy_to_derived,  # REQ-1375
        },
        index_elements=["id"],
        update_columns=[
            "description",
            "applies_to",
            "reason_policy",
            "expires_policy",
            "param_policy",
            "sensitive",
            "requires_citation",
            "required",
            "allowed_domains",
            *(["copy_to_derived"] if "copy_to_derived" in tag.model_fields_set else []),
        ],
    )


async def get(conn: "Connection", tag_id: str) -> dict | None:
    """Look up the registry tag *tag_id* names, accepting an assigned parameterized id.

    REQ-1467: callers hold ids in assigned form ("entity:customer"), and the registry is
    keyed by the base id — resolving here keeps every caller from having to split first.
    """
    base = base_tag_id(tag_id)
    for code_tag in SYSTEM_TAGS + DERIVED_TAGS:
        if code_tag.id == base:
            return _code_tag_row(code_tag)
    result = await conn.execute_core(select(tags).where(tags.c.id == base))
    row = result.fetchone()
    return _user_tag_row(row) if row is not None else None


async def list_all(conn: "Connection", *, retired: bool = False) -> list[dict]:
    """Every tag in service: the code-defined ones, then the user tags. ``retired`` lists the
    retired user tags instead (REQ-2248), with who, when and why; a code-defined tag is never
    retired."""
    result = await conn.execute_core(
        select(tags).where(tags.c.retired.is_(retired)).order_by(tags.c.id)
    )
    reserved = SYSTEM_TAG_IDS + DERIVED_TAG_IDS
    user_rows = [_user_tag_row(r) for r in result.fetchall() if r._mapping["id"] not in reserved]
    if retired:
        return user_rows
    return [_code_tag_row(t) for t in SYSTEM_TAGS + DERIVED_TAGS] + user_rows


class TagDeleteRefused(Exception):  # REQ-1384
    """A tag that may not be deleted because objects still refer to it; ``dependents`` lists
    them. Today that is a row filter attached to the tag."""

    def __init__(self, tag_id: str, dependents: list[Dependent]) -> None:
        self.tag_id = tag_id
        self.dependents = dependents
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = f"Tag {tag_id!r} is still referred to by"
        named = ", ".join(f"{d.ref.kind} {d.name or d.ref.id}" for d in dependents)
        super().__init__(f"Tag {tag_id!r} is still referred to by: {named}")


async def delete(  # REQ-1918, REQ-1384, REQ-2248
    conn: "Connection", tag_id: str, *, reason: str | None = None
) -> bool:
    """Delete a user tag: THE delete, for every surface. It RETIRES the tag (REQ-2248): the row,
    its id, its assignments and its parameter values are kept, the tag marked retired with
    ``reason``, the acting person and the time. False when there is no such tag, or it is
    retired already.

    A row filter attached to the tag blocks it (REQ-1384, :class:`TagDeleteRefused`). How many
    objects carry the tag is :func:`assignment_count`, for the confirmation shown before a tag
    that carries a policy is deleted. One transaction.
    """
    # The base id, not tag_id: a parameterized tag is stored under its base (REQ-1467).
    model_change.name("retire", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    base = base_tag_id(tag_id)
    ref = ObjectRef("tag", base)
    async with conn.transaction():
        found = (
            await conn.execute_core(select(tags.c.retired).where(tags.c.id == base))
        ).fetchone()
        if found is None or found.retired:
            return False
        await admit_delete(conn, ref, lambda blocking: TagDeleteRefused(base, blocking))
        await conn.execute_core(
            update(tags).where(tags.c.id == base).values(**retirement.values(reason))
        )
    return True


async def restore(conn: "Connection", tag_id: str) -> bool:  # REQ-2248
    """Restore a retired tag: the same tag, its retirement cleared, served again with the
    assignments it kept. False when there is no such tag, or it is not retired."""
    model_change.name("restore", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    base = base_tag_id(tag_id)
    done = await conn.execute_core(
        update(tags)
        .where(tags.c.id == base, tags.c.retired.is_(True))
        .values(**retirement.cleared())
    )
    return done.rowcount == 1


async def assignment_count(conn: "Connection", tag_id: str) -> int:
    """How many objects carry this tag, counting every parameter value (REQ-1467), the library's
    documents and sections included (REQ-2208)."""
    count = 0
    for held_in in (tag_assignments, reference_document_tags):
        result = await conn.execute_core(
            select(held_in.c.id).where(held_in.c.base_tag_id == base_tag_id(tag_id))
        )
        count += len(result.fetchall())
    return count


def _held_in(object_type: str):  # REQ-2208
    """The table that holds a tag on an object of ``object_type``: the library's for a document or
    a section, the environment's own as the documents are; tag_assignments, with the model, for
    every other object. A tag follows its object's environment class."""
    return reference_document_tags if object_type in LIBRARY_TAG_OBJECT_TYPES else tag_assignments


def _target(assignment: TagAssignment) -> dict:
    """The columns that name the tagged object, in the table that holds the tag."""
    if assignment.object_type in LIBRARY_TAG_OBJECT_TYPES:  # REQ-2208
        return {
            "document_id": assignment.document_id,
            "section_heading": assignment.section_heading,
            "section_page": assignment.section_page,
        }
    return {
        "source_id": assignment.source_id,
        "table_id": assignment.table_id,
        "column_name": assignment.column_name,
        "relationship_id": assignment.relationship_id,
        "command_name": assignment.command_name,
        "term_id": assignment.term_id,  # REQ-2145
        "product_id": assignment.product_id,  # REQ-1634
        "rls_rule_id": assignment.rls_rule_id,  # REQ-2208
        "role_id": assignment.role_id,
        "metric_name": assignment.metric_name,
        "agent_name": assignment.agent_name,  # REQ-2465
        "domain_id": assignment.domain_id,  # REQ-1375 (amended 2026-12-08)
    }


class TechnicalBuiltIn(ValueError):  # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS)
    """technical on a domain that carries it built in (meta, ontology, ops): never assigned or
    removed by a person."""

    code = "tag.technical_built_in"

    def __init__(self, domain: str) -> None:
        super().__init__(
            f"domain {domain!r} carries the technical tag built in: it cannot be assigned or removed"
        )
        self.domain = domain
        self.params = {"tag": EXCLUDING_TAG, "domain": domain}


async def assign(  # REQ-1377, REQ-1919
    conn: "Connection", assignment: TagAssignment
) -> None:
    """Put the tag on the object, or change that assignment. REQ-2094: its why is stamped with
    who decided it, when and on what evidence when the tag or its why changes. REQ-2141 (FIRST
    REGISTRATION TAGS): every save here is a person's, and a person's save of a tag the model
    applied makes it theirs."""
    await _put(conn, assignment, PERSON)


async def assign_at_first_registration(conn: "Connection", assignment: TagAssignment) -> None:
    """REQ-2141 (FIRST REGISTRATION TAGS): put a tag a table's first registration applies, of
    origin model (:mod:`provisa.core.registration_tags`), its only caller. Not a writer a
    configuration or a person reaches (REQ-1919): the origin is who applied the tag, Provisa or a
    person, never where a write came from."""
    await _put(conn, assignment, MODEL)


async def assign_supplied_by_source(conn: "Connection", *assignments: TagAssignment) -> None:
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): put the tags a table's source supplied
    at its first registration, of origin source (:func:`provisa.core.registration_tags.
    apply_supplied`, its only caller). A person's later save of one makes it theirs. The table's
    refs follow once, when every tag is in place."""
    from provisa.core.class_identifiers import moves_identifiers

    for assignment in assignments:
        await _store(conn, assignment, SOURCE)
    for moves in (excludes, moves_identifiers):
        followed = {a.table_id: a for a in assignments if moves(a.tag_id, a.object_type)}
        for a in followed.values():
            await _follow_exclusion(conn, a.tag_id, a.object_type, a.table_id, a.domain_id)


async def assign_unless_held(conn: "Connection", assignment: TagAssignment) -> bool:
    """Put a tag Provisa applies by itself, of origin model, where the object has none of it: one
    Find terms proposes on a term it created or matched from a library document (REQ-2179, REQ-2208
    amended 2026-12-16; :mod:`provisa.term_finding.defined`), or one a derived column is given of
    its sources (REQ-1375 amended 2026-12-30; :mod:`provisa.mv.source_tags`). A steward accepts,
    corrects or removes it. An assignment already held is kept as it is. True when this put
    it."""
    held_in = _held_in(assignment.object_type)
    held = (
        await conn.execute_core(
            select(held_in.c.id).where(
                (held_in.c.base_tag_id == assignment.base_tag_id())
                & (held_in.c.object_key == assignment.object_key())
            )
        )
    ).fetchone()
    if held is not None:
        return False
    await _put(conn, assignment, MODEL)
    return True


async def stands(conn: "Connection", assignment: TagAssignment) -> bool:
    """Whether assigning ``assignment`` would change nothing a person states of it: the same tag,
    with the same reason, end date and why, is on the object already."""
    from provisa.judgments.why import given_part

    held_in = _held_in(assignment.object_type)
    found = (
        await conn.execute_core(
            select(held_in).where(
                (held_in.c.base_tag_id == assignment.base_tag_id())
                & (held_in.c.object_key == assignment.object_key())
            )
        )
    ).fetchone()
    if found is None:
        return False
    held = dict(found._mapping)
    if any(held[f] != getattr(assignment, f) for f in ("tag_id", "reason", "expires_on")):
        return False
    # A why it does not state is kept as it is (_stamped_why).
    if assignment.why is None:
        return True
    given = {k: v for k, v in given_part(assignment.why).items() if k != "reason"}
    return given == given_part(why_of(held))


async def _put(conn: "Connection", assignment: TagAssignment, tag_origin: str) -> None:
    """Store the assignment, and have the refs it moves follow it."""
    await _store(conn, assignment, tag_origin)
    await _follow_exclusion(
        conn,
        assignment.tag_id,
        assignment.object_type,
        assignment.table_id,
        assignment.domain_id,
    )


async def _store(conn: "Connection", assignment: TagAssignment, tag_origin: str) -> None:
    if excludes(assignment.tag_id, assignment.object_type) and built_in_technical(
        assignment.object_type, assignment.domain_id
    ):
        raise TechnicalBuiltIn(str(assignment.domain_id))
    if assignment.base_tag_id() == nl_timestamp.NL_TIMESTAMP_TAG:  # REQ-2282
        await nl_timestamp.admit(conn, assignment)
    model_change.name("assign", model_change.uri(model_uri.tag_uri, assignment.tag_id))  # REQ-1524
    why = await _stamped_why(conn, assignment)
    await conn.upsert(
        _held_in(assignment.object_type),
        {
            "tag_id": assignment.tag_id,
            "base_tag_id": assignment.base_tag_id(),
            "object_type": assignment.object_type,
            **_target(assignment),
            "object_key": assignment.object_key(),
            "reason": assignment.reason,
            "expires_on": assignment.expires_on,
            "purpose": why.get("purpose"),
            "bases": why.get("bases"),
            "review_on": why.get("review_on"),
            "decided_by": why.get("decided_by"),
            "decided_at": _dt.datetime.fromisoformat(why["decided_at"])
            if why.get("decided_at")
            else None,
            "evidence": why.get("evidence"),
            "tag_origin": tag_origin,
        },
        index_elements=["base_tag_id", "object_key"],
        # tag_id updates: re-assigning entity:employee where entity:customer sat is a
        # correction of the parameter, which is the only way to change one (REQ-1467).
        update_columns=[
            "tag_id",
            "object_type",
            "reason",
            "expires_on",
            "purpose",
            "bases",
            "review_on",
            "decided_by",
            "decided_at",
            "evidence",
            "tag_origin",
        ],
    )
    if excludes(assignment.tag_id, assignment.object_type) and assignment.object_type == "table":
        # REQ-1375 (amended 2026-12-08): a person putting technical back on a table undoes their
        # earlier removal of its domain's.
        await _set_technical_removed(conn, assignment.table_id, False)


async def _set_technical_removed(conn: "Connection", table_id: int | None, removed: bool) -> None:
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(technical_removed=removed)
    )


async def _follow_exclusion(
    conn: "Connection",
    tag_id: str,
    object_type: str,
    table_id: int | None,
    domain_id: str | None = None,
) -> None:
    """REQ-1387 (THE TECHNICAL TAG EXCLUDES), REQ-1375 (amended 2026-12-08): tagging a column, a
    table or a domain technical, or removing the tag, moves the ontology refs of the column's
    table, the table, or every table of the domain now: the tag is the exclusion, so nothing else
    records it. So does the identifier tag (REQ-2141 amended 2026-12-07): the tag is the soft
    identifier."""
    from provisa.core.class_identifiers import moves_identifiers
    from provisa.core.repositories import glossary as glossary_repo

    if excludes(tag_id, object_type) and object_type == "domain":
        members = (
            await conn.execute_core(
                select(registered_tables.c.id)
                .where(registered_tables.c.domain_id == domain_id)
                .order_by(registered_tables.c.id)
            )
        ).fetchall()
        for member in members:
            await glossary_repo.resync_table_refs(conn, member.id)
        return
    if table_id is None:
        return
    if excludes(tag_id, object_type):
        await glossary_repo.resync_table_refs(conn, table_id)
    # REQ-2141 (amended 2026-12-07): an identifier-tagged column follows its table's Class, and
    # an untagged one leaves it, at once.
    elif moves_identifiers(tag_id, object_type):
        if await glossary_repo.lacks_computed_ref(conn, table_id):  # REQ-2378
            await glossary_repo.resync_table_refs(conn, table_id)
        await glossary_repo.rehome_keys(conn, {table_id})


async def _stamped_why(conn: "Connection", assignment: TagAssignment) -> dict:
    """The assignment's why to store (REQ-2094): its reason (the ``reason`` column), and the given
    purpose, bases and review-by date -- the stored ones when the save does not restate them --
    with the decider, time and evidence moved when the tag or its why changes."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.judgments.evidence import evidence
    from provisa.judgments.why import given_part, parse, stamp_for

    held_in = _held_in(assignment.object_type)
    held = (
        await conn.execute_core(
            select(held_in).where(
                (held_in.c.base_tag_id == assignment.base_tag_id())
                & (held_in.c.object_key == assignment.object_key())
            )
        )
    ).fetchone()
    previous = None
    if held is not None:
        h = held._mapping
        previous = {
            "reason": h["reason"],
            "purpose": h["purpose"],
            "bases": h["bases"],
            "review_on": h["review_on"],
            "decided_by": h["decided_by"],
            "decided_at": h["decided_at"].isoformat() if h["decided_at"] else None,
            "evidence": h["evidence"],
        }
    where = f"tag {assignment.tag_id} on {assignment.object_key()}"
    given = given_part(previous) if assignment.why is None else parse(assignment.why, where)
    given = {k: v for k, v in given.items() if k != "reason"}
    if assignment.reason:
        given["reason"] = assignment.reason

    async def _evidence() -> dict:
        if assignment.table_id is None:
            return {}
        reg = (await conn.execute_core(select(rt).where(rt.c.id == assignment.table_id))).fetchone()
        if reg is None:
            return {}
        return await evidence(
            conn,
            None,
            dict(reg._mapping),
            assignment.column_name if assignment.object_type == "column" else None,
        )

    return await stamp_for(
        conn,
        previous,
        given,
        changed=held is None or held._mapping["tag_id"] != assignment.tag_id,
        where=where,
        evidence=_evidence,
    )


async def unassign(
    conn: "Connection", tag_id: str, object_key: str, object_type: str | None = None
) -> bool:
    """Take the tag off the object keyed ``object_key``. ``object_type`` says which table holds
    it (:func:`_held_in`); left out, the model's."""
    # Matched on the base id so removing "the entity tag" from a column succeeds whether the
    # caller names the parameter or not; (base_tag_id, object_key) is unique, so it is exact.
    model_change.name("unassign", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    held_in = _held_in(object_type or "")
    held_table = None
    domain_id = None
    if excludes(tag_id, object_type or "") and object_type == "domain":
        domain_id = object_key.partition(":")[2]
        if built_in_technical(object_type, domain_id):
            raise TechnicalBuiltIn(domain_id)
    from provisa.core.class_identifiers import moves_identifiers

    if excludes(tag_id, object_type or "") or moves_identifiers(tag_id, object_type or ""):
        held_table = (
            await conn.execute_core(
                select(held_in.c.table_id).where(
                    (held_in.c.base_tag_id == base_tag_id(tag_id))
                    & (held_in.c.object_key == object_key)
                )
            )
        ).scalar()
    result = await conn.execute_core(
        _delete(held_in).where(
            (held_in.c.base_tag_id == base_tag_id(tag_id)) & (held_in.c.object_key == object_key)
        )
    )
    removed = (result.rowcount or 0) > 0
    if removed:  # REQ-2208: its citations go with the assignment
        await citations.uncite_all(conn, citations.TAG_ASSIGNMENT, base_tag_id(tag_id), object_key)
    if excludes(tag_id, object_type or "") and object_type == "table":
        # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): technical taken off a table of a
        # technical domain brings the table back, and the removal sticks.
        held_table = _keyed_id(object_key)
        if await _technical_by_domain(conn, held_table):
            await _set_technical_removed(conn, held_table, True)
            removed = True
    if removed:
        await _follow_exclusion(conn, tag_id, object_type or "", held_table, domain_id)
    return removed


def _keyed_id(object_key: str) -> int:
    """The table serial of a ``table:<id>`` object key (TagAssignment.object_key)."""
    return int(object_key.partition(":")[2])


async def _technical_by_domain(conn: "Connection", table_id: int) -> bool:
    """Whether the table is technical by its domain's tag, its own removal not yet recorded."""
    row = (
        await conn.execute_core(
            select(registered_tables.c.domain_id, registered_tables.c.technical_removed).where(
                registered_tables.c.id == table_id
            )
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    return not row.technical_removed and row.domain_id in await technical_domains(conn)


# ---------------------------------------------------------------------------
# Citations of the reference library (REQ-2208)
# ---------------------------------------------------------------------------


class CitationTargetNotFound(LookupError):  # REQ-2208
    """The tag, or the assignment, a citation is to be made on or taken off is not there."""


async def _require_tag(conn: "Connection", tag_id: str) -> str:
    if await get(conn, tag_id) is None:
        raise CitationTargetNotFound(f"Tag {tag_id!r} not found")
    return base_tag_id(tag_id)


async def _require_assignment(conn: "Connection", assignment: TagAssignment) -> tuple[str, str]:
    held_in = _held_in(assignment.object_type)
    key = (assignment.base_tag_id(), assignment.object_key())
    found = await conn.execute_core(
        select(held_in.c.id).where(
            (held_in.c.base_tag_id == key[0]) & (held_in.c.object_key == key[1])
        )
    )
    if found.fetchone() is None:
        raise CitationTargetNotFound(f"Tag {assignment.tag_id!r} is not assigned to {key[1]}")
    return key


async def cite_definition(  # REQ-2208
    conn: "Connection", tag_id: str, place: "citations.Place", cited_by: str | None
) -> "citations.Citation":
    """The tag's definition cites ``place`` (the section that defines it); a system tag's too."""
    model_change.name("cite", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    base = await _require_tag(conn, tag_id)
    return await citations.cite(conn, citations.TAG, base, "", place, cited_by)


async def uncite_definition(  # REQ-2208
    conn: "Connection", tag_id: str, place: "citations.Place"
) -> bool:
    model_change.name("uncite", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    base = await _require_tag(conn, tag_id)
    return await citations.uncite(conn, citations.TAG, base, "", place)


async def cite_assignment(  # REQ-2208
    conn: "Connection", assignment: TagAssignment, place: "citations.Place", cited_by: str | None
) -> "citations.Citation":
    """The assignment cites ``place``: what traces or confirms the tag on that object."""
    model_change.name("cite", model_change.uri(model_uri.tag_uri, assignment.tag_id))  # REQ-1524
    base, key = await _require_assignment(conn, assignment)
    return await citations.cite(conn, citations.TAG_ASSIGNMENT, base, key, place, cited_by)


async def uncite_assignment(  # REQ-2208
    conn: "Connection", assignment: TagAssignment, place: "citations.Place"
) -> bool:
    model_change.name("uncite", model_change.uri(model_uri.tag_uri, assignment.tag_id))  # REQ-1524
    base, key = await _require_assignment(conn, assignment)
    return await citations.uncite(conn, citations.TAG_ASSIGNMENT, base, key, place)


async def _replace_citations(
    conn: "Connection",
    citer: str,
    base: str,
    key: str,
    places: "Sequence[citations.Place]",
    cited_by: str | None,
) -> None:
    """``citer``'s citations are exactly ``places``: a place not cited yet is cited, one cited that
    ``places`` leaves out is uncited, and one already cited is left as it is, with the text hash
    and state it was recorded with (only citing it again, a confirmation, records it anew)."""
    held = {
        citations.citation_key(c)
        for c in (await citations.of_citers(conn, citer, [base])).get((base, key), [])
    }
    wanted = {p.key(): p for p in places}
    for cite_key, place in wanted.items():
        if cite_key not in held:
            await citations.cite(conn, citer, base, key, place, cited_by)
    for cite_key in held - wanted.keys():
        await citations.uncite_key(conn, citer, base, key, cite_key)


async def replace_assignment_citations(  # REQ-2208
    conn: "Connection",
    assignment: TagAssignment,
    places: "Sequence[citations.Place]",
    cited_by: str | None,
) -> None:
    """The assignment cites exactly ``places`` (:func:`_replace_citations`). The caller holds the
    transaction that writes the assignment with them."""
    model_change.name("cite", model_change.uri(model_uri.tag_uri, assignment.tag_id))  # REQ-1524
    base, key = await _require_assignment(conn, assignment)
    await _replace_citations(conn, citations.TAG_ASSIGNMENT, base, key, places, cited_by)


async def replace_definition_citations(  # REQ-2208
    conn: "Connection",
    tag_id: str,
    places: "Sequence[citations.Place]",
    cited_by: str | None,
) -> None:
    """The tag's definition cites exactly ``places`` (:func:`_replace_citations`). The caller holds
    the transaction that writes the tag with them."""
    model_change.name("cite", model_change.uri(model_uri.tag_uri, tag_id))  # REQ-1524
    base = await _require_tag(conn, tag_id)
    await _replace_citations(conn, citations.TAG, base, "", places, cited_by)


async def definition_citations(  # REQ-2208
    conn: "Connection",
) -> "dict[str, list[citations.Citation]]":
    """Each tag's definition citations, by base tag id, each with its state."""
    found = await citations.of_citers(conn, citations.TAG)
    return {tag: cited for (tag, _key), cited in found.items() if tag is not None}


async def assignment_citations(  # REQ-2208
    conn: "Connection",
) -> "dict[tuple[str, str], list[citations.Citation]]":
    """Each assignment's citations, by (base tag id, object key), each with its state."""
    found = await citations.of_citers(conn, citations.TAG_ASSIGNMENT)
    return {(tag, key): cited for (tag, key), cited in found.items() if tag is not None}


def citation_gap(tag_row: dict | None, cited: "list[citations.Citation]") -> bool:  # REQ-2208
    """Whether an assignment of the tag lacks the citation its tag requires: a gap, reported
    and never refused."""
    return bool(tag_row and tag_row.get("requires_citation")) and not cited


# ---------------------------------------------------------------------------
# Parameter values (REQ-1467)
# ---------------------------------------------------------------------------


async def list_param_values(conn: "Connection", tag_id: str) -> list[dict]:
    result = await conn.execute_core(
        select(tag_param_values)
        .where(tag_param_values.c.tag_id == base_tag_id(tag_id))
        .order_by(tag_param_values.c.value)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def list_all_param_values(conn: "Connection") -> list[dict]:
    result = await conn.execute_core(
        select(tag_param_values).order_by(tag_param_values.c.tag_id, tag_param_values.c.value)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def upsert_param_value(conn: "Connection", param: TagParamValue) -> None:
    await conn.upsert(
        tag_param_values,
        {
            "tag_id": base_tag_id(param.tag_id),
            "value": param.value,
            "description": param.description,
        },
        index_elements=["tag_id", "value"],
        update_columns=["description"],
    )


async def param_value_assignment_count(conn: "Connection", tag_id: str, value: str) -> int:
    """Assignments carrying exactly this parameter value — the delete guard (REQ-1467)."""
    base = base_tag_id(tag_id)
    count = 0
    for held_in in (tag_assignments, reference_document_tags):  # REQ-2208: the library's too
        result = await conn.execute_core(
            select(held_in.c.id).where(held_in.c.tag_id == f"{base}:{value}")
        )
        count += len(result.fetchall())
    return count


async def delete_param_value(conn: "Connection", tag_id: str, value: str) -> bool:
    result = await conn.execute_core(
        _delete(tag_param_values).where(
            (tag_param_values.c.tag_id == base_tag_id(tag_id)) & (tag_param_values.c.value == value)
        )
    )
    return (result.rowcount or 0) > 0


def _in_service() -> list:
    """REQ-2248: an assignment in effect: neither its tag nor the table, column, relationship or
    metric it is on is retired. A retired object's assignments are kept, and not applied."""
    retired_column = (
        select(table_columns.c.id)
        .where(
            table_columns.c.table_id == tag_assignments.c.table_id,
            table_columns.c.column_name == tag_assignments.c.column_name,
            table_columns.c.retired.is_(True),
        )
        .exists()
    )
    # The query this filters joins registered_tables itself: an alias keeps this read its own.
    retired_table = registered_tables.alias("retired_table")
    return [
        ~select(tags.c.id)
        .where(tags.c.id == tag_assignments.c.base_tag_id, tags.c.retired.is_(True))
        .exists(),
        ~select(retired_table.c.id)
        .where(
            retired_table.c.id == tag_assignments.c.table_id,
            retired_table.c.retired.is_(True),
        )
        .exists(),
        ~retired_column,
        ~select(relationships.c.id)
        .where(
            relationships.c.id == tag_assignments.c.relationship_id,
            relationships.c.retired.is_(True),
        )
        .exists(),
        ~select(metrics.c.name)
        .where(
            tag_assignments.c.object_key == "metric:" + metrics.c.name,
            metrics.c.retired.is_(True),
        )
        .exists(),
    ]


async def list_assignments(conn: "Connection") -> list[dict]:
    """All assignments in effect (REQ-2248: not of a retired tag, nor on a retired object), with
    the qualified table address joined in for table/column targets, the
    term's name for a term (REQ-2145) and the rule's role, target and rights for a row rule
    (REQ-2208).

    ``table_ref`` ("source.schema.table"), ``term`` and ``rls_rule`` are the config-vocabulary
    identities the export builder resolves; DB serials never leave the repository layer.
    """
    rule_table = registered_tables.alias("rule_table")
    result = await conn.execute_core(
        select(
            tag_assignments,
            registered_tables.c.source_id.label("ref_source_id"),
            registered_tables.c.schema_name.label("ref_schema_name"),
            registered_tables.c.table_name.label("ref_table_name"),
            glossary_terms.c.name.label("term"),
            rls_rules.c.role_id.label("rule_role_id"),
            rls_rules.c.domain_id.label("rule_domain_id"),
            rls_rules.c.action_name.label("rule_action_name"),
            rls_rules.c.tag_id.label("rule_tag_id"),
            rls_rules.c.rights.label("rule_rights"),
            func.coalesce(rule_table.c.alias, rule_table.c.table_name).label("rule_table"),
        )
        .join(
            registered_tables,
            tag_assignments.c.table_id == registered_tables.c.id,
            isouter=True,
        )
        .join(glossary_terms, tag_assignments.c.term_id == glossary_terms.c.id, isouter=True)
        .join(rls_rules, tag_assignments.c.rls_rule_id == rls_rules.c.id, isouter=True)
        .join(rule_table, rls_rules.c.table_id == rule_table.c.id, isouter=True)
        .where(*_in_service())
        .order_by(tag_assignments.c.tag_id, tag_assignments.c.object_key)
    )
    rows = []
    for r in result.fetchall():
        row = dict(r._mapping)
        src = row.pop("ref_source_id", None)
        schema = row.pop("ref_schema_name", None)
        table = row.pop("ref_table_name", None)
        row["table_ref"] = f"{src}.{schema}.{table}" if src is not None else None
        row["rls_rule"] = _rule_ref(row)  # REQ-2208
        row["why"] = why_of(row)  # REQ-2094
        rows.append(row)
    return rows


async def list_library_assignments(conn: "Connection") -> list[dict]:  # REQ-2208
    """The tags on reference library documents and their sections, kept with the library, as
    :func:`list_assignments` answers rows: every other object's column None."""
    result = await conn.execute_core(
        select(reference_document_tags).order_by(
            reference_document_tags.c.tag_id, reference_document_tags.c.object_key
        )
    )
    model = (
        "source_id",
        "table_id",
        "column_name",
        "relationship_id",
        "command_name",
        "product_id",
        "term_id",
        "term",
        "table_ref",
        "rls_rule_id",
        "rls_rule",
        "role_id",
        "metric_name",
        "agent_name",
    )
    rows = []
    for r in result.fetchall():
        row = {**dict.fromkeys(model), **dict(r._mapping)}
        row["why"] = why_of(row)
        rows.append(row)
    return rows


_RULE_COLUMNS = (
    "rule_role_id",
    "rule_domain_id",
    "rule_action_name",
    "rule_tag_id",
    "rule_rights",
    "rule_table",
)


def _rule_ref(row: dict) -> dict | None:
    """The row rule an assignment row is on, as a configuration names it (models.RowRuleRef), with
    the joined rule columns taken off the row; None when the assignment is not on a rule."""
    rule = {k: row.pop(k, None) for k in _RULE_COLUMNS}
    if row.get("rls_rule_id") is None or rule["rule_role_id"] is None:
        return None
    ref = {
        "role_id": rule["rule_role_id"],
        "table_id": rule["rule_table"],
        "domain_id": rule["rule_domain_id"],
        "action_name": rule["rule_action_name"],
        "tag_id": rule["rule_tag_id"],
        "rights": list(rule["rule_rights"]),
    }
    return {k: v for k, v in ref.items() if v is not None}


async def resolve_rls_rule_id(conn: "Connection", ref: RowRuleRef) -> int | None:  # REQ-2208
    """The serial of the row rule ``ref`` names in THIS schema, or None when there is none: the
    role's rule on the target holding exactly those rights (a right is in at most one of a role's
    rules on a target, REQ-2188)."""
    from provisa.core.repositories import table as table_repo

    rights = "".join(r for r in ("R", "U", "D") if r in ref.rights)
    if ref.action_name:
        target = rls_rules.c.action_name == ref.action_name
    elif ref.tag_id:
        target = rls_rules.c.tag_id == ref.tag_id
    elif ref.domain_id:
        target = rls_rules.c.domain_id == ref.domain_id
    elif ref.table_id:
        from provisa.core.repositories.rls import stored_rule_tables

        table = await table_repo.find_by_table_name(
            conn, ref.table_id, held=await stored_rule_tables(conn, ref.role_id, rights)
        )
        if table is None:
            return None
        target = rls_rules.c.table_id == table["id"]
    else:
        raise ValueError(f"row rule of {ref.role_id!r} names no target")
    row = (
        await conn.execute_core(
            select(rls_rules.c.id).where(
                target, rls_rules.c.role_id == ref.role_id, rls_rules.c.rights == rights
            )
        )
    ).fetchone()
    return row.id if row is not None else None


def why_of(row: dict) -> dict | None:
    """An assignment row's why beyond its ``reason`` (REQ-2094), or None when nothing is
    recorded."""
    decided_at = row.get("decided_at")
    why = {
        "purpose": row.get("purpose"),
        "bases": row.get("bases") or None,
        "review_on": row.get("review_on"),
        "decided_by": row.get("decided_by"),
        "decided_at": decided_at.isoformat() if decided_at else None,
        "evidence": row.get("evidence") or None,
    }
    why = {k: v for k, v in why.items() if v is not None}
    return why or None


async def resolve_table_id(
    conn: "Connection", source_id: str, schema_name: str, table_name: str
) -> int | None:
    result = await conn.execute_core(
        select(registered_tables.c.id).where(
            (registered_tables.c.source_id == source_id)
            & (registered_tables.c.schema_name == schema_name)
            & (registered_tables.c.table_name == table_name)
        )
    )
    row = result.fetchone()
    return row.id if row is not None else None
