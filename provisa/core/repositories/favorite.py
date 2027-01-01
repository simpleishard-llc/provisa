# Copyright (c) 2026 Kenneth Stott
# Canary: 4d7e2a91-6c3b-4f58-9e10-b2a85c7f3d46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Favorites, each person's own, in the org's model store (REQ-2425).

- A favorite is a query (its language and text) or a reference to a view, metric or report: a
  view's or report's registered table id, a metric's name (``object_id``); or a diagram: the page
  whose ERD it is, or the 2D or 3D graph (``object_id``), and that as it was left (``state``).
- Every act names the person (``user_id``): :func:`mine` reads only their favorites, and
  :func:`rename` and :func:`remove` reach only their own. Another person's favorite does not exist
  for them (``favorite.not_found``), so its id confirms nothing.
- The same item is kept once: :func:`create` answers the favorite that already keeps it.
- A favorite grants nothing: :func:`targets` answers which favorites the person can still open -- a
  query always; a view, report or metric only while it is in service and the person reads it. A
  favorite whose target was withdrawn, retired or deleted stays, and is shown as unavailable.
- A diagram's state is answered through :func:`diagram_state` only: what the person no longer reads
  is left out of it, and with none of its tables left the diagram is unavailable. A graph is
  unavailable once the term or product it is of, every one it is focused on, or every domain it is
  filtered to is no longer read: with none left, the graph would draw everything instead.
"""

# Requirements: REQ-2425, REQ-2459

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.schema_org import favorites, metrics, registered_tables

if TYPE_CHECKING:
    from provisa.core.database import Connection

QUERY = "query"
VIEW = "view"
METRIC = "metric"
REPORT = "report"
DIAGRAM = "diagram"
KINDS = (QUERY, VIEW, METRIC, REPORT, DIAGRAM)
#: The pages whose ERD a diagram favorite keeps: a diagram's ``object_id``.
ERD_PAGES = ("tables", "relationships", "views", "schema", "entities")
#: The graphs a diagram favorite keeps, its ``object_id`` otherwise: the whole ontology's and the
#: Product map, by name, and one term's or product's, by its node id (``term:5``, ``p:orders``).
ONTOLOGY_GRAPH = "ontology"
PRODUCT_MAP = "product-map"
TERM_GRAPH = "term:"
PRODUCT_GRAPH = "p:"
#: The languages a query favorite is kept in: one per authoring surface that keeps one.
LANGUAGES = ("sql", "graphql", "cypher", "sparql")


class FavoriteRefused(ValueError):
    """An act on a favorite that is refused: ``code`` names why."""

    def __init__(self, code: str, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class Favorite:
    id: int
    kind: str
    label: str
    language: str | None
    text: str | None
    object_id: str | None
    created_at: datetime
    #: A diagram's, as it was kept; answered through :func:`diagram_state`.
    state: dict[str, Any] | None = None


@dataclass(frozen=True)
class FavoriteReader:
    """What the person reads: ``table(id)`` a registered table (a view or report);
    ``metric(row)`` a metric, by its stored row; ``domain(id)`` a domain; ``relationship(conn, id)``
    a relationship; ``entities()`` the names of the entities (REQ-2459); ``terms(conn)`` and
    ``products(conn)`` the ids of the terms and of the data products."""

    table: Callable[[int], bool]
    metric: Callable[[dict], bool]
    domain: Callable[[str], bool]
    relationship: Callable[["Connection", str], Awaitable[bool]]
    entities: Callable[[], Awaitable[set[str]]]
    terms: Callable[["Connection"], Awaitable[set[int]]]
    products: Callable[["Connection"], Awaitable[set[str]]]


def _favorite(row: Any) -> Favorite:
    return Favorite(
        id=row.id,
        kind=row.kind,
        label=row.label,
        language=row.language,
        text=row.text,
        object_id=row.object_id,
        created_at=row.created_at,
        state=row.state,
    )


def _is_graph(object_id: str | None) -> bool:
    """Whether a diagram's ``object_id`` names a 2D or 3D graph rather than a page's ERD."""
    return object_id in (ONTOLOGY_GRAPH, PRODUCT_MAP) or (
        object_id is not None and object_id.startswith((TERM_GRAPH, PRODUCT_GRAPH))
    )


def _label(raw: str) -> str:
    label = raw.strip()
    if not label:
        raise FavoriteRefused("favorite.label_required", "a favorite needs a label")
    return label


#: What names each entry of a diagram state's lists of places.
_PLACE_IDS = ("tableId", "domainId", "name")
#: A box's place and size, equal within a pixel: a diagram put back is drawn to within that.
_PLACE_AXES = ("x", "y", "w", "h")


def _alike(a: Any, b: Any, key: str | None = None) -> bool:
    """Whether two parts of a diagram's state show the same. The order of a list says nothing.
    The star's own check is the same (provisa-ui/src/lib/sameFavorite.ts)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_alike(a[k], b[k], k) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        if key == "notDrawn":
            # A table added or withdrawn since, and not drawn, changes nothing that shows.
            a, b = ([t for t in side if t["selected"]] for side in (a, b))
        rows = [*a, *b]
        if not rows or not isinstance(rows[0], dict):
            return set(a) == set(b)
        named = next(k for k in _PLACE_IDS if k in rows[0])
        return _alike({e[named]: e for e in a}, {e[named]: e for e in b})
    if key in _PLACE_AXES and a is not None and b is not None:
        return abs(a - b) <= 1
    return a == b


async def _kept_already(
    conn: "Connection", user_id: str, item: Favorite, reader: FavoriteReader
) -> Favorite | None:
    """``user_id``'s favorite that keeps what ``item`` does: the same query, but for the space around
    it, the same object, or a diagram that shows the same."""
    for held in await mine(conn, user_id):
        if (held.kind, held.language, held.object_id, (held.text or "").strip()) != (
            item.kind,
            item.language,
            item.object_id,
            (item.text or "").strip(),
        ):
            continue
        if item.kind != DIAGRAM:
            return held
        state = await diagram_state(conn, held, reader)
        if state is not None and _alike(state, item.state):
            return held
    return None


def _item_key(item: Favorite) -> str:
    """One name for what ``item`` keeps, the same for two presses made at once."""
    kept = [item.kind, item.language, (item.text or "").strip(), item.object_id, item.state]
    return f"item:{hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()}"


async def create(
    conn: "Connection",
    user_id: str,
    kind: str,
    label: str,
    *,
    language: str | None = None,
    text: str | None = None,
    object_id: str | None = None,
    state: dict[str, Any] | None = None,
    copied_from: str | None = None,
    reader: FavoriteReader,
) -> Favorite:
    """Keep a query (``language`` and ``text``), an object (``object_id``) or a diagram (its page,
    ``object_id``, and its ``state``, of which only what the person reads is kept) for ``user_id``. An
    object the person does not read is refused as not found: a favorite never names what it cannot
    open. An item already kept answers its favorite, as it is named there. ``copied_from`` is the id
    a browser kept the favorite under: one sent again, by another tab or visit, answers the favorite
    already copied."""
    if (state is not None) != (kind == DIAGRAM):
        raise FavoriteRefused(
            "favorite.target_invalid", "a diagram favorite, and no other, keeps a state", kind=kind
        )
    if kind == QUERY:
        if language not in LANGUAGES or not (text or "").strip() or object_id is not None:
            raise FavoriteRefused(
                "favorite.target_invalid",
                f"a query favorite keeps a language ({', '.join(LANGUAGES)}) and its text",
                kind=kind,
            )
    elif kind == DIAGRAM:
        graph = _is_graph(object_id)
        if (
            not (graph or object_id in ERD_PAGES)
            or graph != ("settings" in (state or {}))
            or language is not None
            or text is not None
        ):
            raise FavoriteRefused(
                "favorite.target_invalid",
                f"a diagram favorite names the page it is on ({', '.join(ERD_PAGES)}) or its "
                "graph, and keeps the state of that",
                kind=kind,
            )
        state = await diagram_state(
            conn, Favorite(0, kind, "", None, None, object_id, datetime.min, state), reader
        )
        if state is None:
            raise FavoriteRefused(
                "favorite.target_not_found", "the diagram holds nothing you read", kind=kind
            )
    elif kind in KINDS:
        if object_id is None or language is not None or text is not None:
            raise FavoriteRefused(
                "favorite.target_invalid", f"a {kind} favorite names the {kind} it keeps", kind=kind
            )
        probe = Favorite(0, kind, "", None, None, object_id, datetime.min)
        if not (await targets(conn, [probe], reader)).get(0):
            raise FavoriteRefused(
                "favorite.target_not_found", f"there is no {kind} {object_id!r}", kind=kind
            )
    else:
        raise FavoriteRefused(
            "favorite.target_invalid", f"{kind!r} is no kind of favorite", kind=kind
        )
    label = _label(label)
    item = Favorite(0, kind, label, language, text, object_id, datetime.min, state)
    if (held := await _kept_already(conn, user_id, item, reader)) is not None:
        return held
    # Two presses at once both find none held: the unique (user_id, copied_from) keeps one.
    key = _item_key(item) if copied_from is None else copied_from
    values = {
        "user_id": user_id,
        "kind": kind,
        "label": label,
        "language": language,
        "text": text,
        "object_id": object_id,
        "state": state,
        "copied_from": key,
    }
    await conn.upsert(
        favorites, values, index_elements=["user_id", "copied_from"], update_columns=[]
    )
    kept = await conn.execute_core(
        select(favorites).where(favorites.c.user_id == user_id, favorites.c.copied_from == key)
    )
    return _favorite(kept.one())


async def mine(conn: "Connection", user_id: str) -> list[Favorite]:
    """``user_id``'s favorites, oldest first."""
    rows = await conn.execute_core(
        select(favorites)
        .where(favorites.c.user_id == user_id)
        .order_by(favorites.c.created_at, favorites.c.id)
    )
    return [_favorite(r) for r in rows.fetchall()]


async def one(conn: "Connection", user_id: str, favorite_id: int) -> Favorite:
    """``user_id``'s favorite ``favorite_id``."""
    row = (
        await conn.execute_core(
            select(favorites).where(favorites.c.id == favorite_id, favorites.c.user_id == user_id)
        )
    ).first()
    if row is None:
        raise _not_found(favorite_id)
    return _favorite(row)


def _not_found(favorite_id: int) -> FavoriteRefused:
    return FavoriteRefused(
        "favorite.not_found", f"you have no favorite {favorite_id}", favorite=favorite_id
    )


async def rename(conn: "Connection", user_id: str, favorite_id: int, label: str) -> Favorite:
    """Give ``user_id``'s favorite ``favorite_id`` the label ``label``."""
    row = (
        await conn.execute_core(
            update(favorites)
            .where(favorites.c.id == favorite_id, favorites.c.user_id == user_id)
            .values(label=_label(label))
            .returning(favorites)
        )
    ).first()
    if row is None:
        raise _not_found(favorite_id)
    return _favorite(row)


async def remove(conn: "Connection", user_id: str, favorite_id: int) -> None:
    """Remove ``user_id``'s favorite ``favorite_id``."""
    gone = (
        await conn.execute_core(
            delete(favorites)
            .where(favorites.c.id == favorite_id, favorites.c.user_id == user_id)
            .returning(favorites.c.id)
        )
    ).first()
    if gone is None:
        raise _not_found(favorite_id)


def _table_id(object_id: str | None) -> int | None:
    return int(object_id) if object_id is not None and object_id.isdigit() else None


def _state(favorite: Favorite) -> dict[str, Any]:
    if favorite.state is None:
        raise ValueError(f"favorite {favorite.id} is a {favorite.kind}: it keeps no state")
    # REQ-2459: a diagram kept before the ERD had two views is one of its tables, with no entity.
    return {
        "entities": [],
        **favorite.state,
        "options": {"view": "tables", **favorite.state["options"]},
    }


async def _diagram_reads(
    conn: "Connection", state: dict[str, Any], reader: FavoriteReader
) -> dict[int, str]:
    """The tables a diagram's ``state`` names that are in service and read, each with its domain."""
    named = {t["tableId"] for t in [*state["tables"], *state["notDrawn"]]}
    panel = state["panel"]
    if panel is not None and panel["kind"] == "table":
        # An open panel can show a table the page did not list (one named by its link).
        named |= {_table_id(panel["id"])} - {None}
    rows = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.domain_id).where(
            registered_tables.c.id.in_(named), registered_tables.c.retired.is_(False)
        )
    )
    return {r.id: r.domain_id for r in rows.fetchall() if reader.table(r.id)}


async def _graph_state(
    conn: "Connection", favorite: Favorite, reader: FavoriteReader
) -> dict[str, Any] | None:
    """The state of the graph ``favorite`` keeps, as the person may read it now: the terms and
    products it is focused on and the domains it is filtered to, those read. None when what it is of,
    or all of either, is read no longer."""
    state = favorite.state
    object_id = favorite.object_id
    if state is None or object_id is None:
        raise ValueError(f"favorite {favorite.id} is a graph with no state")
    terms = {f"{TERM_GRAPH}{t}" for t in await reader.terms(conn)}
    products = {f"{PRODUCT_GRAPH}{p}" for p in await reader.products(conn)}
    if object_id == ONTOLOGY_GRAPH:
        opens = bool(terms)
    elif object_id == PRODUCT_MAP:
        opens = bool(products)
    else:
        opens = object_id in terms | products
    if not opens:
        return None
    rows = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.domain_id).where(
            registered_tables.c.retired.is_(False)
        )
    )
    holding = {r.domain_id for r in rows.fetchall() if reader.table(r.id)}

    def _domains(kept: list[str]) -> list[str]:
        return [d for d in kept if d in holding or reader.domain(d)]

    focus = [f for f in state["focus"] if f in terms | products]
    settings = state["settings"]
    # None: every domain, those added since the save too.
    filtered = settings["domains"]
    domains = None if filtered is None else _domains(filtered)
    if (state["focus"] and not focus) or (filtered and not domains):
        return None
    return {
        **state,
        "settings": {**settings, "domains": domains},
        "focus": focus,
        "tickedDomains": _domains(state["tickedDomains"]),
    }


async def diagram_state(
    conn: "Connection", favorite: Favorite, reader: FavoriteReader
) -> dict[str, Any] | None:
    """The state of the diagram ``favorite`` keeps, as the person may read it now: its tables in
    service and read, the domains those are in, the open panel while its item is read, the ticked
    domains read or holding a table read, the entities read. None with none of the tables it drew left.
    A graph's is :func:`_graph_state`."""
    if _is_graph(favorite.object_id):
        return await _graph_state(conn, favorite, reader)
    state = _state(favorite)
    read = await _diagram_reads(conn, state, reader)
    tables = [t for t in state["tables"] if t["tableId"] in read]
    if not tables:
        return None
    panel = state["panel"]
    entities = state["entities"]
    named = bool(entities) or (panel is not None and panel["kind"] == "entity")
    entities_read = await reader.entities() if named else set()
    if panel is not None:
        if panel["kind"] == "table":
            opens = _table_id(panel["id"]) in read
        elif panel["kind"] == "entity":
            opens = panel["id"] in entities_read
        else:
            opens = await reader.relationship(conn, panel["id"])
        panel = panel if opens else None
    holding = set(read.values())
    return {
        **state,
        "tables": tables,
        "notDrawn": [t for t in state["notDrawn"] if t["tableId"] in read],
        "domains": [d for d in state["domains"] if d["domainId"] in holding],
        "tickedDomains": [d for d in state["tickedDomains"] if d in holding or reader.domain(d)],
        "entities": [e for e in entities if e["name"] in entities_read],
        "panel": panel,
    }


async def targets(
    conn: "Connection", held: list[Favorite], reader: FavoriteReader
) -> dict[int, str]:
    """The favorites of ``held`` the person can open, by favorite id, each with the name of what it opens:
    a query's or diagram's label, a view's or report's table name, a metric's name. A favorite left out is
    unavailable: its target is gone, retired, or not read by the person."""
    table_ids = {
        t for p in held if p.kind in (VIEW, REPORT) and (t := _table_id(p.object_id)) is not None
    }
    metric_names = {p.object_id for p in held if p.kind == METRIC and p.object_id is not None}
    tables: dict[int, str] = {}
    if table_ids:
        rows = await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.table_name).where(
                registered_tables.c.id.in_(table_ids), registered_tables.c.retired.is_(False)
            )
        )
        tables = {r.id: r.table_name for r in rows.fetchall() if reader.table(r.id)}
    readable_metrics: set[str] = set()
    if metric_names:
        rows = await conn.execute_core(
            select(metrics.c.name, metrics.c.visible_to).where(
                metrics.c.name.in_(metric_names), metrics.c.retired.is_(False)
            )
        )
        readable_metrics = {r.name for r in rows.fetchall() if reader.metric(dict(r._mapping))}
    opens: dict[int, str] = {}
    for p in held:
        if p.kind == QUERY:
            opens[p.id] = p.label
        elif p.kind == DIAGRAM and _is_graph(p.object_id):
            if await _graph_state(conn, p, reader) is not None:
                opens[p.id] = p.label
        elif p.kind == DIAGRAM:
            read = await _diagram_reads(conn, _state(p), reader)
            if any(t["tableId"] in read for t in _state(p)["tables"]):
                opens[p.id] = p.label
        elif p.kind in (VIEW, REPORT):
            table_id = _table_id(p.object_id)
            if table_id is not None and table_id in tables:
                opens[p.id] = tables[table_id]
        elif p.object_id in readable_metrics:
            opens[p.id] = p.object_id
    return opens
