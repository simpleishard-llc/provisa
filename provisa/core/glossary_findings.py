# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1a8f3c-2e94-4b7a-9c05-8f3e1b6d2a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a curator should look at in the ontology (REQ-2146): findings, by term, each
``{kind, message, params}``. One function per kind, in :data:`FINDERS`; a kind is added by adding
one. Findings speak the logical model: a table is named domain.table and a column
domain.table.column (:func:`glossary_repo.table_label`), as the entity form and Relationships name
them, the table ids beside the names in params. A plain draft -- a term not yet approved -- is not
a finding: drafts are the ontology's ordinary state, and the term list already says which they
are. A term reaching data only through drafts is (path_pending), naming the approval that grounds
it."""

# Requirements: REQ-2146, REQ-2385

from __future__ import annotations

import datetime
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.glossary import GROUNDED_PENDING, NOT_GROUNDED
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import identity
from provisa.core.schema_org import glossary_terms, relationships

if TYPE_CHECKING:
    from provisa.core.database import Connection

Finding = dict[str, Any]
#: A finder: the findings of its kind, by term id.
Finder = Callable[["Connection"], Awaitable[dict[int, list[Finding]]]]


def _finding(kind: str, message: str, *, case: str | None = None, **params: Any) -> Finding:
    """A finding; ``code`` names its message in the UI catalogs (serverErrors), one per kind or,
    where a kind has cases, per case."""
    code = f"glossary.finding.{kind}" + (f"_{case}" if case else "")
    return {"kind": kind, "code": code, "message": message, "params": params}


def _named(key: str, items: list[dict], ids_key: str | None = None) -> dict[str, str]:
    """Params naming ``items`` (each ``{name, table_id}``): ``key`` their names and ``ids_key``
    (``table_ids`` by default) their table ids, in the same order."""
    return {
        key: ", ".join(i["name"] for i in items),
        ids_key or "table_ids": ", ".join(str(i["table_id"]) for i in items),
    }


async def _candidate_relationships(conn: "Connection", table_ids: set[int]) -> list[dict]:
    """The relationships joining two of ``table_ids`` directly (no junction), by
    ``{id, source_table_id, target_table_id, same_entity}``, in id order."""
    rows = await conn.execute_core(
        select(
            relationships.c.id,
            relationships.c.source_table_id,
            relationships.c.target_table_id,
            relationships.c.same_entity,
        )
        .where(relationships.c.source_table_id.in_(sorted(table_ids)))
        .where(relationships.c.target_table_id.in_(sorted(table_ids)))
        .where(relationships.c.via_table_id.is_(None))
        .order_by(relationships.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


def _groups(tables: list[dict], edges: list[dict]) -> list[list[dict]]:
    """``tables`` (in name order) grouped by what ``edges`` join, each group in name order, the
    groups in the order of their first table."""
    group = {t["table_id"]: t["table_id"] for t in tables}

    def root(table_id: int) -> int:
        while group[table_id] != table_id:
            table_id = group[table_id]
        return table_id

    for e in edges:
        a, b = root(e["source_table_id"]), root(e["target_table_id"])
        group[max(a, b)] = min(a, b)
    out: dict[int, list[dict]] = {}
    for t in tables:
        out.setdefault(root(t["table_id"]), []).append(t)
    return list(out.values())


async def _key_columns(conn: "Connection", source_id: int, target_id: int) -> tuple[str, str]:
    """Two grounded tables' keys as a relationship joining them declares them, paired column to
    column (REQ-1586): by name when both keys have the same names, else each in its own declared
    order. A class grounds only a keyed table (REQ-2141), so each has one."""
    source = await glossary_repo.ordered_table_key(conn, source_id)
    target = await glossary_repo.ordered_table_key(conn, target_id)
    if set(source) == set(target):
        target = source
    return ",".join(source), ",".join(target)


async def unlinked_tables(conn: "Connection") -> dict[int, list[Finding]]:
    """A Class grounded in several tables that same-entity relationships do not all join
    (REQ-2141). A parameterized table is not listed: it is never joined as the same entity.
    Beside the tables, what joins them all: ``relationships``, the ids of those joining two of
    them that are not the same entity, to mark so; and ``pairs``, one for each group of tables
    those leave apart, to declare, each end by its key."""
    out: dict[int, list[Finding]] = {}
    for term_id in await identity.identity_gap_ids(conn):
        grounded = await glossary_repo.term_tables(conn, term_id)
        parameterized = await identity.parameterized_ids(conn, [t["table_id"] for t in grounded])
        tables = sorted(
            (
                {
                    "name": glossary_repo.table_label(t["domain_id"], t["table_name"], t["alias"]),
                    "table_id": t["table_id"],
                }
                for t in grounded
                if t["table_id"] not in parameterized
            ),
            key=lambda t: t["name"],
        )
        joining = await _candidate_relationships(conn, {t["table_id"] for t in tables})
        anchor, *apart = [g[0] for g in _groups(tables, joining)]
        pairs = []
        for other in apart:
            source_column, target_column = await _key_columns(
                conn, anchor["table_id"], other["table_id"]
            )
            pairs.append(
                {
                    "source": anchor["name"],
                    "source_table_id": anchor["table_id"],
                    "source_column": source_column,
                    "target": other["name"],
                    "target_table_id": other["table_id"],
                    "target_column": target_column,
                }
            )
        out[term_id] = [
            _finding(
                "unlinked_tables",
                "the class is grounded in tables that same-entity relationships do not all join",
                **_named("tables", tables),
                relationships=[r["id"] for r in joining if not r["same_entity"]],
                pairs=pairs,
            )
        ]
    return out


async def class_and_attribute(conn: "Connection") -> dict[int, list[Finding]]:
    """A Class holding column refs that are not its keys, and a keyed table left without a Class
    because its concept is a Property holding non-key refs (REQ-2141)."""
    conflicts = await glossary_repo.role_conflicts(conn)
    out: dict[int, list[Finding]] = {}
    for t in conflicts["terms"]:
        out.setdefault(t["term_id"], []).append(
            _finding(
                "class_and_attribute",
                "the class also holds columns that are not its keys",
                **_named("tables", t["tables"]),
                **_named("columns", t["columns"], "column_table_ids"),
            )
        )
    for t in conflicts["tables"]:
        out.setdefault(t["term_id"], []).append(
            _finding(
                "class_and_attribute",
                "a table's concept is this term, which holds columns that are not keys, so the "
                "table has no class",
                case="table",
                table=t["table"],
                table_id=str(t["table_id"]),
                **_named("columns", t["columns"], "column_table_ids"),
            )
        )
    return out


async def tag_wrong_kind(conn: "Connection") -> dict[int, list[Finding]]:
    """A term tag on a term that is not a Property: only a Property passes a tag to its columns
    (REQ-2145)."""
    tagged: dict[int, list[dict]] = {}
    for t in await glossary_repo.misplaced_tags(conn):
        tagged.setdefault(t["term_id"], []).append(t)
    return {
        term_id: [
            _finding(
                "tag_wrong_kind",
                "the term carries tags only a property passes to columns",
                tags=", ".join(t["tag_id"] for t in items),
                role=items[0]["role"],
            )
        ]
        for term_id, items in tagged.items()
    }


async def retirement_blocked(conn: "Connection") -> dict[int, list[Finding]]:
    """A deprecated term past its planned retirement that still holds columns or tables, which
    need a successor no date can name (REQ-2144)."""
    rows = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.retire_on)
            .where(glossary_terms.c.deprecation_asserted & ~glossary_terms.c.retired)
            .where(glossary_terms.c.retire_on <= datetime.date.today())
        )
    ).fetchall()
    out: dict[int, list[Finding]] = {}
    for r in rows:
        role = await glossary_repo.term_role(conn, r.id)
        if role != "concept":
            out[r.id] = [
                _finding(
                    "retirement_blocked",
                    "the term was due for retirement but still holds data; retire it with a "
                    "successor to take it",
                    retire_on=r.retire_on.isoformat(),
                    role=role,
                )
            ]
    return out


async def no_data(conn: "Connection") -> dict[int, list[Finding]]:
    """A draft Concept that reaches no data: no chain of in-service edges leads it to a term
    holding a column or a table (REQ-1387). An approved one is approved_not_grounded."""
    grounded = await glossary_repo.grounded_ids(conn)
    statuses = await glossary_repo.term_statuses(conn)
    out: dict[int, list[Finding]] = {}
    for term_id, status in statuses.items():
        if status != "draft" or term_id in grounded:
            continue
        if await glossary_repo.term_role(conn, term_id) == "concept":
            out[term_id] = [
                _finding("no_data", "the concept is connected to no term that holds data")
            ]
    return out


async def approved_not_grounded(conn: "Connection") -> dict[int, list[Finding]]:
    """An approved term that reaches no data (REQ-1387): an agent cannot see it."""
    grounding = await glossary_repo.grounding(conn)
    statuses = await glossary_repo.term_statuses(conn)
    return {
        term_id: [
            _finding(
                "approved_not_grounded",
                "the term is approved but reaches no data, so no agent sees it",
            )
        ]
        for term_id, status in statuses.items()
        if status == "approved" and grounding[term_id] == NOT_GROUNDED
    }


async def path_pending(conn: "Connection") -> dict[int, list[Finding]]:
    """A term that reaches data only through terms not yet approved (REQ-1387): Grounded · path
    pending approval, naming the terms whose approval alone grounds it. A pending term no single
    approval grounds names none."""
    grounding = await glossary_repo.grounding(conn)
    unlocking = await glossary_repo.pending_on(conn)
    names = {
        r.id: r.name
        for r in (
            await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
        ).fetchall()
    }
    out: dict[int, list[Finding]] = {}
    for term_id, value in grounding.items():
        if value != GROUNDED_PENDING:
            continue
        drafts = sorted(names[d] for d in unlocking.get(term_id, []))
        out[term_id] = [
            _finding(
                "path_pending",
                "Grounded · path pending approval"
                + (f": approving {', '.join(drafts)} grounds it" if drafts else ""),
                case="approve" if drafts else None,
                approve=", ".join(drafts),
            )
        ]
    return out


async def antonym_value(conn: "Connection") -> dict[int, list[Finding]]:
    """A suggestion to ground the ungrounded side of a binary antonym pair (REQ-2385). Two terms
    linked ANTONYM_OF that are the only two VALID_VALUE_OF terms of one parent, the parent bound
    whole to a column measured to hold exactly two values and no null, one of them bound to one of
    the values and the other grounded nowhere: the other is suggested at the other value. The
    finding only suggests; ANTONYM_OF itself grounds nothing (NARROWING_EDGE_TYPES), and accepting
    writes the ordinary value ref."""
    edges = await glossary_repo.term_edges(conn)
    children: dict[int, set[int]] = {}
    antonyms: set[frozenset[int]] = set()
    for src, dst, rel in edges:
        if rel == "VALID_VALUE_OF":
            children.setdefault(dst, set()).add(src)
        elif rel == "ANTONYM_OF":
            antonyms.add(frozenset((src, dst)))
    pairs = {
        parent: tuple(sorted(kids))
        for parent, kids in children.items()
        if len(kids) == 2 and frozenset(kids) in antonyms
    }
    if not pairs:
        return {}
    grounding = await glossary_repo.grounding(conn)
    out: dict[int, list[Finding]] = {}
    for parent, (a, b) in pairs.items():
        for ref in await glossary_repo.term_column_refs(conn, parent):
            measured = await glossary_repo.two_valued_column(
                conn, ref["table_id"], ref["column_name"]
            )
            if measured is None:
                continue
            held = await glossary_repo.column_value_refs(conn, ref["table_id"], ref["column_name"])
            by_term = {term_id: value for value, term_id in held.items()}
            for grounded, other in ((a, b), (b, a)):
                value = by_term.get(grounded)
                if value not in measured.values or other in by_term:
                    continue
                if grounding[other] != NOT_GROUNDED:
                    continue
                (free,) = (v for v in measured.values if v != value)
                if free in held:
                    continue
                column = f"{ref['table']}.{ref['column_name']}"
                out.setdefault(other, []).append(
                    _finding(
                        "antonym_value",
                        f"the antonym {await glossary_repo.term_name(conn, grounded)} is bound to "
                        f"{column} = {value!r}; the column holds exactly {measured.values[0]!r} "
                        f"and {measured.values[1]!r} and no null over {measured.rows} rows, so "
                        f"this term may be {column} = {free!r}",
                        antonym=await glossary_repo.term_name(conn, grounded),
                        column=column,
                        table_id=str(ref["table_id"]),
                        column_name=ref["column_name"],
                        value=free,
                        antonym_value=value,
                        values=f"{measured.values[0]}, {measured.values[1]}",
                        rows=str(measured.rows),
                    )
                )
    return out


async def orphaned_value_ref(conn: "Connection") -> dict[int, list[Finding]]:
    """A value ref whose column ref was dropped or moved (REQ-2385): the column is no longer bound
    whole, or is bound to a term this one is not VALID_VALUE_OF, so the value no longer reads as
    a value of what the column means."""
    out: dict[int, list[Finding]] = {}
    for ref in await glossary_repo.orphaned_value_refs(conn):
        column = f"{ref['table']}.{ref['column_name']}"
        params = {
            "column": column,
            "table_id": str(ref["table_id"]),
            "column_name": ref["column_name"],
            "value": ref["value"],
        }
        if ref["column_term_id"] is None:
            found = _finding(
                "orphaned_value_ref",
                f"the term is bound to {column} = {ref['value']!r}, but the column is no longer "
                "bound to a term",
                case="dropped",
                **params,
            )
        else:
            column_term = await glossary_repo.term_name(conn, ref["column_term_id"])
            found = _finding(
                "orphaned_value_ref",
                f"the term is bound to {column} = {ref['value']!r}, but the column now means "
                f"{column_term}, which this term is not a valid value of",
                case="moved",
                column_term=column_term,
                **params,
            )
        out.setdefault(ref["term_id"], []).append(found)
    return out


FINDERS: dict[str, Finder] = {
    "unlinked_tables": unlinked_tables,
    "class_and_attribute": class_and_attribute,
    "tag_wrong_kind": tag_wrong_kind,
    "retirement_blocked": retirement_blocked,
    "no_data": no_data,
    "approved_not_grounded": approved_not_grounded,
    "path_pending": path_pending,
    "antonym_value": antonym_value,
    "orphaned_value_ref": orphaned_value_ref,
}


async def findings(conn: "Connection") -> dict[int, list[Finding]]:
    """Every finding, by term id, in the order of :data:`FINDERS`."""
    out: dict[int, list[Finding]] = {}
    for finder in FINDERS.values():
        for term_id, found in (await finder(conn)).items():
            out.setdefault(term_id, []).extend(found)
    return out
