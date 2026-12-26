# Copyright (c) 2026 Kenneth Stott
# Canary: eb990308-2dfc-425d-ab66-3c7e21ea7bde
# Canary: {canary}
#
# This source code is licensed under the Business Source License 1.1

"""pytest-bdd steps for REQ-781, REQ-782 and REQ-783: the Graph Explorer's favorites.

Favorites are the person's one list on the server, not the browser's (REQ-779 and REQ-2425, amended
2026-12-23). Each step acts through the repository the favorites API calls, on a control plane of
the scenario's own, and reads back on a new connection, as a reload or another browser would.

What only a browser shows (the hover bar, the input's focus, the text in the editor header, the
empty tab's words) is proved by provisa-ui/e2e/graph-favorites.spec.ts and the page's component
tests; a step that names one checks here the stored value the page draws there.
"""

# Requirements: REQ-779, REQ-781, REQ-782, REQ-783, REQ-2425

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pytest_bdd import given, scenarios, then, when

from provisa.core.repositories import favorite as favorite_repo
from provisa.core.repositories.favorite import Favorite, FavoriteReader

scenarios("../features/REQ-781.feature")
scenarios("../features/REQ-782.feature")
scenarios("../features/REQ-783.feature")

_PERSON = "ada"
_OTHER_PERSON = "bob"
_LABEL = "My Favorite"
_NEW_LABEL = "Renamed Favorite"
_CYPHER = "MATCH (p:Person)-[:KNOWS]->(q:Person)\nWHERE p.name = 'Alice'\nRETURN q"


@pytest.fixture
def shared_data(control_plane) -> dict[str, Any]:
    """The scenario's control plane, and the state passed between its steps."""
    return {"plane": control_plane}


def _run(shared_data: dict[str, Any], act) -> Any:
    """Run one act on the favorites, on a connection of its own."""

    async def _go() -> Any:
        async with shared_data["plane"].org().acquire() as conn:
            return await act(conn)

    return asyncio.run(_go())


def _keep(shared_data: dict[str, Any], person: str) -> Favorite:
    # A query favorite names no object, so what the person reads is not asked.
    async def _no_relationship(_conn, _relationship_id: str) -> bool:
        return False

    async def _no_entities() -> set[str]:
        return set()

    async def _none(_conn) -> set:
        return set()

    reader = FavoriteReader(
        table=lambda _table_id: False,
        metric=lambda _row: False,
        domain=lambda _domain_id: False,
        relationship=_no_relationship,
        entities=_no_entities,
        terms=_none,
        products=_none,
    )
    return _run(
        shared_data,
        lambda conn: favorite_repo.create(
            conn, person, "query", _LABEL, language="cypher", text=_CYPHER, reader=reader
        ),
    )


def _held(shared_data: dict[str, Any], person: str = _PERSON) -> list[Favorite]:
    return _run(shared_data, lambda conn: favorite_repo.mine(conn, person))


@given("the Favorites panel displays a favorite with a Cypher query")
@given("the Favorites panel with a visible favorite and action buttons on hover")
@given("the Favorites panel with at least one visible favorite")
def the_panel_lists_a_favorite(shared_data: dict[str, Any]) -> None:
    """One Cypher favorite of the person's, and the same one of another person's."""
    shared_data["favorite"] = _keep(shared_data, _PERSON)
    shared_data["others"] = _keep(shared_data, _OTHER_PERSON)
    assert _held(shared_data) == [shared_data["favorite"]]


# --- REQ-781 --------------------------------------------------------------------------------


@when("the user clicks the favorite's label")
def the_label_is_clicked(shared_data: dict[str, Any]) -> None:
    (shared_data["clicked"],) = [f for f in _held(shared_data) if f.label == _LABEL]


@then("the query is loaded into the editor header")
def the_query_is_the_one_kept(shared_data: dict[str, Any]) -> None:
    """The text the click hands the editor is the query as it was saved, line breaks included."""
    assert shared_data["clicked"].text == _CYPHER


@then("the editor is ready to execute or modify the query")
def the_query_opens_in_its_language(shared_data: dict[str, Any]) -> None:
    """It is a Cypher query, which the Cypher page's tab lists and its editor runs."""
    clicked = shared_data["clicked"]
    assert (clicked.kind, clicked.language) == ("query", "cypher")


# --- REQ-782 --------------------------------------------------------------------------------


@when("the user clicks the rename button")
def rename_is_clicked(shared_data: dict[str, Any]) -> None:
    (shared_data["renaming"],) = _held(shared_data)


@then("a text input appears focused with the current label")
def the_input_starts_from_the_kept_label(shared_data: dict[str, Any]) -> None:
    assert shared_data["renaming"].label == _LABEL


@when("the user types a new label and presses Enter")
def a_new_label_is_committed(shared_data: dict[str, Any]) -> None:
    favorite_id = shared_data["renaming"].id
    shared_data["renamed"] = _run(
        shared_data, lambda conn: favorite_repo.rename(conn, _PERSON, favorite_id, _NEW_LABEL)
    )


@then("the input closes and the favorite displays the new label")
def the_new_label_is_answered(shared_data: dict[str, Any]) -> None:
    """The panel shows what the rename answers: the same favorite under its new label."""
    renamed = shared_data["renamed"]
    assert (renamed.id, renamed.label, renamed.text) == (
        shared_data["favorite"].id,
        _NEW_LABEL,
        _CYPHER,
    )


# The first wording is REQ-782's scenario as it stands, the second the one its amendment asks for.
@then("the change persists in localStorage")
@then("the change is kept on the server for that user")
def the_rename_is_kept_for_that_user(shared_data: dict[str, Any]) -> None:
    assert _held(shared_data) == [shared_data["renamed"]]
    assert _held(shared_data, _OTHER_PERSON) == [shared_data["others"]]


# --- REQ-783 --------------------------------------------------------------------------------


@when("the user hovers over a favorite and clicks the delete button")
def delete_is_clicked(shared_data: dict[str, Any]) -> None:
    favorite_id = shared_data["favorite"].id
    _run(shared_data, lambda conn: favorite_repo.remove(conn, _PERSON, favorite_id))


@then("the favorite is removed from the panel immediately")
def the_favorite_is_gone(shared_data: dict[str, Any]) -> None:
    assert shared_data["favorite"].id not in [f.id for f in _held(shared_data)]


# The first wording is REQ-783's scenario as it stands, the second the one its amendment asks for.
@then("the removal persists in localStorage (empty panel shows placeholder)")
@then("the removal is kept on the server for that user (empty panel shows placeholder)")
def the_removal_is_kept_for_that_user(shared_data: dict[str, Any]) -> None:
    """The list the panel reads next is empty, which it draws as its placeholder; another person's
    favorite of the same query stays."""
    assert _held(shared_data) == []
    assert _held(shared_data, _OTHER_PERSON) == [shared_data["others"]]
