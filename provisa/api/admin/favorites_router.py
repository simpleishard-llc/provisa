# Copyright (c) 2026 Kenneth Stott
# Canary: a83f6c15-2e94-4b7d-8d01-5c6e9f4b2a37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Favorites over REST (REQ-2425), for the signed-in person:

- ``GET /admin/favorites``: my favorites, each marked whether I can still open it.
- ``GET /admin/favorites/{id}``: my favorite, a diagram's with its state: what I read of it now.
- ``POST /admin/favorites``: keep a query (its language and text), a view, metric or report, or a
  diagram (the page or graph it is and the state of that).
- ``PATCH /admin/favorites/{id}``: rename my favorite.
- ``DELETE /admin/favorites/{id}``: remove my favorite.

The person is the signed-in identity, or the dev where sign-in is off; no parameter names another,
so the only favorites a request reaches are the caller's own. A favorite grants nothing: whether it
opens is decided by what the caller reads now (``read_rights.reader_for_request``), and one that no
longer opens is listed as unavailable, naming nothing of its target.
"""

# Requirements: REQ-2425, REQ-2459

from __future__ import annotations

import types
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from provisa.api.admin._platform_guard import has_right
from provisa.api.admin.capabilities import require_person
from provisa.api.admin.erd_layouts_router import LayoutBody
from provisa.api.errors import ApiError
from provisa.core.repositories import favorite as favorite_repo
from provisa.security.rights import Capability

router = APIRouter(prefix="/admin/favorites", tags=["favorites"])

# The one person of a deployment that signs nobody in, for favorites only (REQ-2425 amended 2026-12-21).
_DEV = "dev"


class DiagramPanel(BaseModel):
    """The side panel open beside the diagram, by the item it shows."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["table", "relationship", "entity"]
    id: str


class UndrawnTable(BaseModel):
    """A table the page held and did not draw, and whether the focus names it."""

    model_config = ConfigDict(extra="forbid")

    tableId: int
    selected: bool


class ErdState(LayoutBody):
    """An ERD as it was left (api/erdLayouts.ts, ``ErdDiagramState``): a layout's arrangement --
    options, places, focus and collapsed domains -- and the page's settings around it."""

    model_config = ConfigDict(extra="forbid")

    # They are not new since the save.
    notDrawn: list[UndrawnTable]
    filter: str
    panel: DiagramPanel | None
    showWithdrawn: bool
    includeParameterized: bool
    tickedDomains: list[str]


class GraphSettings(BaseModel):
    """A 2D or 3D graph's settings, by the names the browser keeps them under (GraphExplorer.tsx,
    useGraphOptions.ts). A null selection is every choice."""

    model_config = ConfigDict(extra="forbid")

    preset: str
    layers: list[str]
    orphans: bool
    rotate: bool
    attraction: float
    grid: bool
    layout: str
    lateral: bool
    domains: list[str] | None
    edgeTypes: list[str] | None
    hiddenStatuses: list[str]
    tags: list[str]
    sensitivities: list[str]
    flat: bool
    depth: str
    includeParameterized: bool
    includeViews: bool


class GraphState(BaseModel):
    """A 2D or 3D graph as it was left (api/favorites.ts, ``GraphDiagramState``)."""

    model_config = ConfigDict(extra="forbid")

    settings: GraphSettings
    # The terms and products focused, by the graph's node ids: ``term:<id>`` and ``p:<id>``.
    focus: list[str]
    # The Ontology page's search, which focuses its graph; "" for any other.
    search: str
    tickedDomains: list[str]


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["query", "view", "metric", "report", "diagram"]
    label: str = Field(min_length=1)
    language: Literal["sql", "graphql", "cypher", "sparql"] | None = None
    text: str | None = None
    objectId: str | None = None
    state: ErdState | GraphState | None = None
    # The id a browser kept this favorite under, when it is copied from there.
    copiedFrom: str | None = Field(default=None, min_length=1)


class RenameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)


def _db() -> Any:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "favorite.database_unavailable", "Database unavailable")
    return state.model_db


def _signs_nobody_in() -> bool:
    """Whether this deployment has sign-in off: no auth section, as AuthMiddleware's wiring reads it
    (``provisa.auth.wiring._resolve_auth_settings``)."""
    from provisa.api.app import state

    return state.auth_config is None


def _favorite_person(request: Request) -> str:
    """Whose favorites a request reaches: a favorite is a person's.

    With sign-in on, the signed-in person; an anonymous caller is refused, and so is the org's
    public visitor (REQ-1058), one identity shared by everyone who presents no credential.
    With sign-in off there is one person, the dev (REQ-2425 amended 2026-12-21): the server-wide anonymous identity keeps its
    favorites under ``dev``. Only the favorites are kept under that name; the request's identity, and every
    other route that reads it, stay anonymous."""
    return require_person(
        request,
        "favorite.sign_in_required",
        "sign in to keep favorites",
        unsecured=_DEV if _signs_nobody_in() else None,
    )


def _reader(request: Request) -> favorite_repo.FavoriteReader:
    """What the caller reads, by the rule every admin answer is narrowed by (REQ-2152)."""
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    info = types.SimpleNamespace(context={"request": request})
    scope = catalog_scope(info)

    async def _relationship(conn: Any, relationship_id: str) -> bool:
        # By what the ERD lists: a generated relationship has no stored row to judge.
        from provisa.api.admin.schema_query import erd_relationships

        listed = await erd_relationships(conn, info, include_withdrawn=True)
        return any(str(r.id) == relationship_id for r in listed)

    async def _entities() -> set[str]:
        # REQ-2459: the entities the ERD's Entities view draws for the caller.
        from provisa.api.admin.entities_router import entity_tables

        return {e["name"] for e in (await entity_tables(request))["entities"]}

    async def _terms(conn: Any) -> set[int]:
        from provisa.core.repositories.glossary import term_domains
        from provisa.core.schema_org import glossary_terms

        if not has_right(request, Capability.GLOSSARY_READ.value):
            return set()
        rows = await conn.execute_core(select(glossary_terms.c.id))
        scopes = await term_domains(conn)
        return {r.id for r in rows.fetchall() if reader.term(scopes.get(r.id, set()))}

    async def _products(conn: Any) -> set[str]:
        # REQ-1659: whoever reads data products reads every one, whatever its domain.
        from provisa.core.schema_org import data_products

        if not has_right(request, Capability.DATA_PRODUCT_READ.value):
            return set()
        return {r.id for r in (await conn.execute_core(select(data_products.c.id))).fetchall()}

    return favorite_repo.FavoriteReader(
        table=lambda table_id: reader.column(table_id, None),
        metric=reader.metric,
        domain=lambda domain_id: scope.lists_domain(domain_id, False),
        relationship=_relationship,
        entities=_entities,
        terms=_terms,
        products=_products,
    )


_STATUS = {
    "favorite.not_found": 404,
    "favorite.target_not_found": 404,
    "favorite.label_required": 422,
    "favorite.target_invalid": 422,
}


def _refused(exc: favorite_repo.FavoriteRefused) -> ApiError:
    return ApiError(_STATUS[exc.code], exc.code, str(exc), **exc.params)


def _answer(favorite: favorite_repo.Favorite, opens: dict[int, str]) -> dict[str, Any]:
    available = favorite.id in opens
    return {
        "id": favorite.id,
        "kind": favorite.kind,
        "label": favorite.label,
        "language": favorite.language,
        "text": favorite.text,
        "objectId": favorite.object_id,
        "createdAt": favorite.created_at.isoformat(),
        "available": available,
        # What the favorite opens, by name (a view's or report's table, a metric); only while it opens.
        "target": opens[favorite.id]
        if available and favorite.kind not in (favorite_repo.QUERY, favorite_repo.DIAGRAM)
        else None,
    }


@router.get("")
async def my_favorites(request: Request) -> dict[str, Any]:
    person = _favorite_person(request)
    async with _db().acquire() as conn:
        held = await favorite_repo.mine(conn, person)
        opens = await favorite_repo.targets(conn, held, _reader(request))
    return {"favorites": [_answer(p, opens) for p in held]}


@router.get("/{favorite_id}")
async def my_favorite(favorite_id: int, request: Request) -> dict[str, Any]:
    person = _favorite_person(request)
    reader = _reader(request)
    try:
        async with _db().acquire() as conn:
            favorite = await favorite_repo.one(conn, person, favorite_id)
            opens = await favorite_repo.targets(conn, [favorite], reader)
            state = (
                await favorite_repo.diagram_state(conn, favorite, reader)
                if favorite.kind == favorite_repo.DIAGRAM
                else None
            )
    except favorite_repo.FavoriteRefused as refused:
        raise _refused(refused) from refused
    return {**_answer(favorite, opens), "state": state}


@router.post("")
async def create_favorite(body: CreateBody, request: Request) -> dict[str, Any]:
    person = _favorite_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                favorite = await favorite_repo.create(
                    conn,
                    person,
                    body.kind,
                    body.label,
                    language=body.language,
                    text=body.text,
                    object_id=body.objectId,
                    state=None if body.state is None else body.state.model_dump(),
                    copied_from=body.copiedFrom,
                    reader=_reader(request),
                )
            opens = await favorite_repo.targets(conn, [favorite], _reader(request))
    except favorite_repo.FavoriteRefused as refused:
        raise _refused(refused) from refused
    return _answer(favorite, opens)


@router.patch("/{favorite_id}")
async def rename_favorite(favorite_id: int, body: RenameBody, request: Request) -> dict[str, Any]:
    person = _favorite_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                favorite = await favorite_repo.rename(conn, person, favorite_id, body.label)
            opens = await favorite_repo.targets(conn, [favorite], _reader(request))
    except favorite_repo.FavoriteRefused as refused:
        raise _refused(refused) from refused
    return _answer(favorite, opens)


@router.delete("/{favorite_id}")
async def delete_favorite(favorite_id: int, request: Request) -> dict[str, Any]:
    person = _favorite_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                await favorite_repo.remove(conn, person, favorite_id)
    except favorite_repo.FavoriteRefused as refused:
        raise _refused(refused) from refused
    return {"deleted": favorite_id}
