# Copyright (c) 2026 Kenneth Stott
# Canary: 21bff4b6-3915-4ac8-9202-fd89605e2e86
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Graph Explorer's favorites as the server keeps them (REQ-781, REQ-782, REQ-783, REQ-2425):
Cypher queries in the person's one list, read, renamed and removed through the repository the
favorites API calls. Ownership, the API and the copy of a browser's favorites are in
tests/unit/test_favorites.py; what the page draws is in provisa-ui/e2e/graph-favorites.spec.ts."""

# Requirements: REQ-781, REQ-782, REQ-783, REQ-2425

from __future__ import annotations

import pytest

from provisa.core.repositories import favorite as favorite_repo
from provisa.core.repositories.favorite import Favorite, FavoriteReader, FavoriteRefused

pytestmark = pytest.mark.unit

_PERSON = "ada"
_UNKNOWN_ID = 999_999


def _reads_nothing() -> FavoriteReader:
    """A query favorite names no object, so keeping one asks nothing of what the person reads."""

    async def _no_relationship(_conn, _relationship_id: str) -> bool:
        return False

    async def _no_entities() -> set[str]:
        return set()

    async def _none(_conn) -> set:
        return set()

    return FavoriteReader(
        table=lambda _table_id: False,
        metric=lambda _row: False,
        domain=lambda _domain_id: False,
        relationship=_no_relationship,
        entities=_no_entities,
        terms=_none,
        products=_none,
    )


class _Favorites:
    """One person's favorites in the store, each act on a connection of its own, as the API's are:
    what is read back was committed."""

    def __init__(self, db) -> None:
        self._db = db

    async def add(self, label: str, cypher: str) -> Favorite:
        async with self._db.acquire() as conn:
            return await favorite_repo.create(
                conn,
                _PERSON,
                "query",
                label,
                language="cypher",
                text=cypher,
                reader=_reads_nothing(),
            )

    async def list(self) -> list[Favorite]:
        async with self._db.acquire() as conn:
            return await favorite_repo.mine(conn, _PERSON)

    async def get(self, favorite_id: int) -> Favorite:
        (found,) = [f for f in await self.list() if f.id == favorite_id]
        return found

    async def rename(self, favorite_id: int, label: str) -> Favorite:
        async with self._db.acquire() as conn:
            return await favorite_repo.rename(conn, _PERSON, favorite_id, label)

    async def delete(self, favorite_id: int) -> None:
        async with self._db.acquire() as conn:
            await favorite_repo.remove(conn, _PERSON, favorite_id)


@pytest.fixture
def store(control_plane) -> _Favorites:
    return _Favorites(control_plane.org())


# ---------------------------------------------------------------------------
# REQ-781: clicking a favorite's label loads its saved Cypher query
# ---------------------------------------------------------------------------


class TestLoadFavoriteCypher:
    async def test_load_returns_saved_cypher(self, store):
        """REQ-781: a favorite is read back with its Cypher, as a query in that language."""
        fav = await store.add("Find actors", "MATCH (a:Actor) RETURN a")
        result = await store.get(fav.id)
        assert (result.kind, result.language, result.text) == (
            "query",
            "cypher",
            "MATCH (a:Actor) RETURN a",
        )

    async def test_load_returns_label_unchanged(self, store):
        """REQ-781: the label is kept alongside the Cypher query."""
        fav = await store.add("My query", "MATCH (n) RETURN n LIMIT 10")
        assert (await store.get(fav.id)).label == "My query"

    async def test_an_unknown_id_is_not_found(self, store):
        """REQ-782, REQ-783: an act on an id the person has no favorite under is refused by name."""
        kept = await store.add("Kept", "MATCH (n) RETURN n")
        with pytest.raises(FavoriteRefused) as refused:
            await store.rename(_UNKNOWN_ID, "New label")
        assert refused.value.code == "favorite.not_found"
        with pytest.raises(FavoriteRefused) as refused:
            await store.delete(_UNKNOWN_ID)
        assert refused.value.code == "favorite.not_found"
        assert await store.list() == [kept]

    async def test_load_one_of_many_returns_correct_cypher(self, store):
        """REQ-781: each favorite keeps its own Cypher, and the list is oldest first."""
        await store.add("First", "MATCH (a) RETURN a")
        target = await store.add("Second", "MATCH (b:Movie) RETURN b.title")
        await store.add("Third", "MATCH (c)-[:ACTED_IN]->(m) RETURN c, m")
        assert (await store.get(target.id)).text == "MATCH (b:Movie) RETURN b.title"
        assert [f.label for f in await store.list()] == ["First", "Second", "Third"]

    async def test_multiline_cypher_preserved(self, store):
        """REQ-781: multi-line Cypher is kept and returned verbatim."""
        cypher = "MATCH (p:Person)-[:KNOWS]->(q:Person)\n  WHERE p.name = 'Alice'\nRETURN q\n"
        fav = await store.add("Alice's friends", cypher)
        assert (await store.get(fav.id)).text == cypher


# ---------------------------------------------------------------------------
# REQ-782: inline rename updates label without altering the Cypher query
# ---------------------------------------------------------------------------


class TestRenameFavorite:
    async def test_rename_updates_label(self, store):
        """REQ-782: rename changes the label of the favorite, and the change is kept."""
        fav = await store.add("Old label", "MATCH (n) RETURN n")
        assert (await store.rename(fav.id, "New label")).label == "New label"
        assert (await store.get(fav.id)).label == "New label"

    async def test_rename_does_not_alter_cypher(self, store):
        """REQ-782: rename leaves the saved Cypher query unchanged."""
        cypher = "MATCH (m:Movie) RETURN m.title ORDER BY m.released"
        fav = await store.add("Movies", cypher)
        await store.rename(fav.id, "All movies ordered")
        renamed = await store.get(fav.id)
        assert (renamed.language, renamed.text) == ("cypher", cypher)

    async def test_rename_preserves_id(self, store):
        """REQ-782: rename does not change the favorite's identity."""
        fav = await store.add("Label", "MATCH (n) RETURN n")
        assert (await store.rename(fav.id, "New label")).id == fav.id
        assert [f.id for f in await store.list()] == [fav.id]

    async def test_rename_does_not_affect_other_favorites(self, store):
        """REQ-782: renaming one favorite leaves all others, and the order, unchanged."""
        a = await store.add("A", "MATCH (a) RETURN a")
        b = await store.add("B", "MATCH (b) RETURN b")
        c = await store.add("C", "MATCH (c) RETURN c")
        renamed = await store.rename(b.id, "B-renamed")
        assert await store.list() == [a, renamed, c]

    async def test_rename_to_a_blank_label_is_refused(self, store):
        """REQ-782: a favorite always has a label; a blank one is refused and the old one stays."""
        fav = await store.add("Label", "MATCH (n) RETURN n")
        for blank in ("", "   "):
            with pytest.raises(FavoriteRefused) as refused:
                await store.rename(fav.id, blank)
            assert refused.value.code == "favorite.label_required"
        assert (await store.get(fav.id)).label == "Label"

    async def test_rename_reflected_in_list(self, store):
        """REQ-782: the new label is in the list, and the old one is not."""
        fav = await store.add("Old", "MATCH (n) RETURN n")
        await store.rename(fav.id, "Updated")
        assert [f.label for f in await store.list()] == ["Updated"]


# ---------------------------------------------------------------------------
# REQ-783: delete removes the favorite from the list
# ---------------------------------------------------------------------------


class TestDeleteFavorite:
    async def test_delete_removes_favorite(self, store):
        """REQ-783: a deleted favorite no longer exists: deleting it again finds nothing."""
        fav = await store.add("To delete", "MATCH (n) RETURN n")
        await store.delete(fav.id)
        with pytest.raises(FavoriteRefused) as refused:
            await store.delete(fav.id)
        assert refused.value.code == "favorite.not_found"

    async def test_delete_removes_from_list(self, store):
        """REQ-783: a deleted favorite is not in the list."""
        fav = await store.add("To delete", "MATCH (n) RETURN n")
        await store.delete(fav.id)
        assert fav.id not in [f.id for f in await store.list()]

    async def test_delete_does_not_affect_other_favorites(self, store):
        """REQ-783: deleting one favorite leaves all others intact."""
        a = await store.add("A", "MATCH (a) RETURN a")
        b = await store.add("B", "MATCH (b) RETURN b")
        c = await store.add("C", "MATCH (c) RETURN c")
        await store.delete(b.id)
        assert await store.list() == [a, c]

    async def test_delete_reduces_list_length(self, store):
        """REQ-783: of two favorites with the same label, a delete removes one."""
        for node in ("a", "b"):
            await store.add("Same", f"MATCH ({node}) RETURN {node}")
        first, second = await store.list()
        await store.delete(first.id)
        assert await store.list() == [second]

    async def test_delete_all_leaves_empty_list(self, store):
        """REQ-783: deleting every favorite results in an empty list."""
        await store.add("Q1", "MATCH (a) RETURN a")
        await store.add("Q2", "MATCH (b) RETURN b")
        for fav in await store.list():
            await store.delete(fav.id)
        assert await store.list() == []
