# Copyright (c) 2027 Kenneth Stott
# Canary: f91858d4-ca7b-4b89-924e-f5a9929fb383
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A glossary request field that takes a list is refused by name when it holds anything else
(REQ-2145's confirm_tag_loss, REQ-2141's release, REQ-2144's term_ids, REQ-1591's domains)."""

import pytest

from provisa.api.admin import glossary_router
from provisa.api.errors import ApiError
from provisa.core.repositories import glossary as glossary_repo
from tests.unit.test_pii_term_moves import (
    _ground_releasing,
    _model,
    _move,
    _pii_columns,
    _request,
    _served,  # noqa: F401  (an autouse fixture)
    _term_of,
)

NOT_TAG_IDS = [True, False, 0, "", "pii", {}, {"pii": True}, [["pii"]], [{}], [None], [1]]
NOT_TERM_IDS = [True, False, "", "12", {}, {"1": 1}, ["x"], [None], [True], [1.5], [[1]]]
NOT_COLUMNS = [
    True,
    False,
    "",
    "home_address",
    {"table_id": 1, "column_name": "home_address"},
    ["home_address"],
    [None],
    [{"table_id": 1}],
    [{"column_name": "home_address"}],
    [{"table_id": "x", "column_name": "home_address"}],
    [{"table_id": True, "column_name": "home_address"}],
    [{"table_id": 1, "column_name": None}],
]
NOT_DOMAIN_IDS = [True, False, "", "sales", {"sales": True}, [None], [1], [["sales"]]]


async def _retire(ids, **options) -> dict:
    body = {"reason": "Old.", "successor": ids["body"], **options}
    return await glossary_router.retire_term(_request(body), ids["address"])


async def _ground_only(ids, **options) -> dict:
    return await glossary_router.add_term_table(
        _request({"table_id": ids["customers"], **options}), ids["address"]
    )


async def _refused(call, field: str, said: str, bad) -> None:
    with pytest.raises(ApiError) as err:
        await call
    assert (err.value.status_code, err.value.code) == (400, "glossary.invalid"), bad
    assert err.value.detail == f"{field} must be a list of {said}", bad


@pytest.mark.asyncio
@pytest.mark.parametrize("act", [_retire, _move, _ground_releasing, _ground_only])
async def test_a_confirm_tag_loss_that_is_not_tag_ids_is_refused(control_plane, monkeypatch, act):
    async with _model(control_plane, monkeypatch) as (db, ids):
        held = await _pii_columns(db)
        assert (ids["customers"], "home_address") in held
        for bad in NOT_TAG_IDS:
            await _refused(act(ids, confirm_tag_loss=bad), "confirm_tag_loss", "tag ids", bad)
        # nothing moved, and nothing lost its tag
        assert await _pii_columns(db) == held
        async with db.acquire() as conn:
            assert await _term_of(conn, ids["customers"], "home_address") == ids["address"]


@pytest.mark.asyncio
async def test_a_retirement_confirmed_with_a_list_goes_through(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        for none_named in ({}, {"confirm_tag_loss": None}, {"confirm_tag_loss": []}):
            with pytest.raises(ApiError) as err:
                await _retire(ids, **none_named)
            assert (err.value.status_code, err.value.code) == (409, "tag.move_loses")
        assert (await _retire(ids, confirm_tag_loss=["pii"]))["status"] == "retired"
        assert await _pii_columns(db) == set()


@pytest.mark.asyncio
async def test_a_release_that_is_not_columns_is_refused(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        for bad in NOT_COLUMNS:
            await _refused(
                _ground_only(ids, release=bad), "release", "{table_id, column_name} columns", bad
            )
        async with db.acquire() as conn:
            assert await _term_of(conn, ids["customers"], "home_address") == ids["address"]


@pytest.mark.asyncio
async def test_term_ids_that_are_not_ids_are_refused(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch):
        for bad in NOT_TERM_IDS:
            await _refused(
                glossary_router.bulk_approve(_request({"term_ids": bad})),
                "term_ids",
                "term ids",
                bad,
            )
        for none_named in ({}, {"term_ids": None}, {"term_ids": []}):
            with pytest.raises(ApiError) as err:
                await glossary_router.bulk_approve(_request(none_named))
            assert err.value.code == "glossary.term_ids_required"


@pytest.mark.asyncio
async def test_domains_that_are_not_domain_ids_are_refused(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, _ids):
        async with db.acquire() as conn:
            concept = await glossary_repo.create_abstract_term(conn, "ledger", domains={"sales"})
        for bad in NOT_DOMAIN_IDS:
            for call in (
                glossary_router.create_abstract_term(_request({"name": "remark", "domains": bad})),
                glossary_router.update_term(_request({"domains": bad}), concept),
            ):
                await _refused(call, "domains", "domain ids", bad)
