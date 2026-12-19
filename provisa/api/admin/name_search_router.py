# Copyright (c) 2026 Kenneth Stott
# Canary: 9b2f6c41-7e3a-4d85-b1c0-5a8e2d7f3c96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The command palette's object search: names in the model store, as the caller may read them
(REQ-2277 rule 14).

``GET /admin/names?q=<text>`` answers the sources, tables, views, glossary terms, metrics, data
products, documents, roles and tags whose names hold ``q``, best match first. It names only what
the lists of those objects name to the same caller:

- a table or view: one the acting role is served a column of (``read_rights``, REQ-2152); a
  withdrawn one is left out, as the Tables list leaves it out;
- a source: every one to a holder of ``source_registration``, else those holding a table the
  caller is served (the ``sources`` query's rule, REQ-1958);
- a glossary term or a library document: to a holder of ``glossary_read``, those its domains read
  (``readable_term``, REQ-1593);
- a metric: one granted to the acting role (REQ-1958);
- a data product: to a holder of ``data_product_read`` (REQ-1634);
- a role: the acting org's roles and the system roles, as the ``roles`` query names them;
- a tag: the org's tag vocabulary, which every role's pages read.

A name matches when it holds ``q`` with case, spaces, underscores, dots and hyphens ignored. The
whole name equal to ``q`` ranks first, then a name starting with it, then one with a word starting
with it, then any other; within a rank, the shorter name first.
"""

# Requirements: REQ-2277

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Query, Request
from sqlalchemy import or_, select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import has_right
from provisa.api.admin.read_rights import DependentsReader, reader_for_request
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

router = APIRouter(prefix="/admin/names", tags=["admin", "names"])

#: The order kinds are ranked in when two names match equally well.
KINDS = ("source", "table", "view", "term", "metric", "product", "document", "role", "tag")

_SEPARATORS = re.compile(r"[\s_.\-]+")


@dataclass(frozen=True)
class Named:
    """An object the caller may read, by the name its list shows it by."""

    kind: str
    id: str
    name: str
    #: What tells two objects of one name apart: a table's domain, a source's type.
    detail: str | None = None


def _folded(text: str) -> str:
    return _SEPARATORS.sub(" ", text.lower()).strip()


def match_rank(query: str, name: str) -> int | None:
    """How well ``name`` matches ``query``: 0 equal, 1 starts with it, 2 a word of it starts with
    it, 3 holds it; ``None`` when it does not hold it."""
    q, n = _folded(query), _folded(name)
    if q not in n:
        return None
    if n == q:
        return 0
    if n.startswith(q):
        return 1
    if f" {q}" in f" {n}":
        return 2
    return 3


def ranked(query: str, named: list[Named], limit: int) -> list[Named]:
    """The objects of ``named`` whose names match ``query``, best first, at most ``limit``. A
    query of separators alone holds no text to match, so it names nothing."""
    if not _folded(query):
        return []
    scored = [(rank, item) for item in named if (rank := match_rank(query, item.name)) is not None]
    scored.sort(
        key=lambda pair: (
            pair[0],
            len(pair[1].name),
            pair[1].name.lower(),
            KINDS.index(pair[1].kind),
            pair[1].id,
        )
    )
    return [item for _rank, item in scored[:limit]]


async def _pool() -> "Database":
    from provisa.api.admin.schema_helpers import _get_pool

    return await _get_pool()


async def _tables(conn: "Connection", reader: DependentsReader) -> list[Named]:
    from provisa.api.admin.withdrawn import withdrawn_table_domains
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import registered_tables as rt
    from provisa.security.rights import SQL_CATALOG_TABLES

    rows = (
        await conn.execute_core(
            select(rt.c.id, rt.c.source_id, rt.c.domain_id, rt.c.table_name).where(
                rt.c.retired.is_(False)
            )
        )
    ).fetchall()
    withdrawn = await withdrawn_table_domains(conn)
    return [
        Named(
            "view" if r.source_id == DERIVED_SOURCE_ID else "table",
            str(r.id),
            r.table_name,
            r.domain_id,
        )
        for r in rows
        if r.id not in withdrawn
        and (r.domain_id, r.table_name) not in SQL_CATALOG_TABLES
        and reader.column(r.id, None)
    ]


async def _sources(conn: "Connection", request: Request, reader: DependentsReader) -> list[Named]:
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import sources

    rows = (
        await conn.execute_core(
            select(sources.c.id, sources.c.type).where(
                sources.c.retired.is_(False), sources.c.id != DERIVED_SOURCE_ID
            )
        )
    ).fetchall()
    if not has_right(request, Capability.SOURCE_REGISTRATION.value):
        held = (
            await conn.execute_core(select(rt.c.id, rt.c.source_id).where(rt.c.retired.is_(False)))
        ).fetchall()
        listed = {t.source_id for t in held if reader.column(t.id, None)}
        rows = [r for r in rows if r.id in listed]
    return [Named("source", r.id, r.id, r.type) for r in rows]


async def _terms(conn: "Connection", reader: DependentsReader) -> list[Named]:
    from provisa.core.repositories.glossary import term_domains
    from provisa.core.schema_org import glossary_terms as gt

    rows = (
        await conn.execute_core(select(gt.c.id, gt.c.name).where(gt.c.retired.is_(False)))
    ).fetchall()
    scope = await term_domains(conn)
    return [Named("term", str(r.id), r.name) for r in rows if reader.term(scope.get(r.id, set()))]


async def _documents(conn: "Connection", reader: DependentsReader) -> list[Named]:
    from provisa.reference_library import store

    return [
        Named("document", str(d.id), d.title)
        for d in await store.documents(conn)
        if reader.term(set(d.domains))
    ]


async def _metrics(conn: "Connection", reader: DependentsReader) -> list[Named]:
    from provisa.core.repositories import metric as metric_repo

    return [
        Named("metric", r["name"], r["name"])
        for r in await metric_repo.list_all(conn)
        if reader.metric(r)
    ]


async def _products(conn: "Connection") -> list[Named]:
    from provisa.core.repositories import data_product as data_product_repo

    return [
        Named("product", r["id"], r["name"], r["domain_id"])
        for r in await data_product_repo.list_all(conn)
    ]


async def _roles(conn: "Connection", org_id: str) -> list[Named]:
    from provisa.core.schema_org import roles

    rows = (
        await conn.execute_core(
            select(roles.c.id).where(or_(roles.c.org_id.is_(None), roles.c.org_id == org_id))
        )
    ).fetchall()
    return [Named("role", r.id, r.id) for r in rows]


async def _tags(conn: "Connection") -> list[Named]:
    from provisa.core.repositories import tag as tag_repo

    return [Named("tag", r["id"], r["id"]) for r in await tag_repo.list_all(conn)]


async def readable_names(request: Request, conn: "Connection") -> list[Named]:
    """Every object of the model store the caller may read, by name."""
    org_id = require_active_org_id(request)
    reader = reader_for_request(request)
    named = [
        *await _sources(conn, request, reader),
        *await _tables(conn, reader),
        *await _metrics(conn, reader),
        *await _roles(conn, org_id),
        *await _tags(conn),
    ]
    if has_right(request, Capability.GLOSSARY_READ.value):
        named += [*await _terms(conn, reader), *await _documents(conn, reader)]
    if has_right(request, Capability.DATA_PRODUCT_READ.value):
        named += await _products(conn)
    return named


@router.get("")
async def search_names(
    request: Request,
    q: str = Query(..., min_length=1, description="Text the names searched for hold"),
    limit: int = Query(20, ge=1, le=50),
) -> dict[str, Any]:
    """The objects the caller may read whose names hold ``q``, best match first."""
    pool = await _pool()
    async with pool.acquire() as conn:
        named = await readable_names(request, cast("Connection", conn))
    return {
        "results": [
            {"kind": n.kind, "id": n.id, "name": n.name, "detail": n.detail}
            for n in ranked(q, named, limit)
        ]
    }
