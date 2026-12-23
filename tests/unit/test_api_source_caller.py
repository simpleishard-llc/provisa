# Copyright (c) 2026 Kenneth Stott
# Canary: c98b7656-5547-4e57-9f88-e5f6c3db7995
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa/api_source/caller.py.

httpx.AsyncClient is patched at its import site (provisa.api_source.caller.httpx)
since caller.py does `import httpx` at module scope.
"""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from provisa.api_source import caller, oauth_grants
from provisa.api_source.caller import (
    ApiAnswerNotJson,
    ApiCallError,
    ApiNotFoundError,
    _apply_auth,
    _build_request_parts,
    _fetch_oauth2_token,
    _paginate,
    call_api,
)
from provisa.api_source.models import (
    ApiColumn,
    ApiColumnType,
    ApiEndpoint,
    ParamType,
)
from provisa.core.auth_models import (
    ApiAuthApiKey,
    ApiAuthBasic,
    ApiAuthBearer,
    ApiAuthCustomHeaders,
    ApiAuthOAuth2ClientCredentials,
    ApiKeyLocation,
)
from provisa.core.paging import PaginationConfig, PaginationType


@pytest.fixture(autouse=True)
def _one_organisation(monkeypatch):
    """A call resolves its secret references, which asks whether the deployment holds many
    organisations; the API layer says so at its import, which these tests do not make. A
    deployment of one, as each test here sets its own references."""
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)


def _col(
    name: str,
    param_type: ParamType | None = None,
    param_name: str | None = None,
    col_type: ApiColumnType = ApiColumnType.string,
) -> ApiColumn:
    return ApiColumn(
        name=name,
        type=col_type,
        filterable=True,
        param_type=param_type,
        param_name=param_name,
    )


def _endpoint(**kwargs) -> ApiEndpoint:
    defaults: dict = dict(
        source_id="src1",
        path="/pets",
        method="GET",
        table_name="pets",
        columns=[],
    )
    defaults.update(kwargs)
    return ApiEndpoint(**defaults)


def _resp(status_code=200, json_data=None, headers=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data if json_data is not None else {}
    resp.headers = headers or {}
    resp.text = text
    resp.url = "http://example.com/pets"
    resp.raise_for_status = MagicMock()
    return resp


# ---------------------------------------------------------------------------
# _build_request_parts
# ---------------------------------------------------------------------------


class TestBuildRequestParts:
    def test_query_param(self):
        endpoint = _endpoint(
            columns=[_col("status", ParamType.query, "status")],
        )
        url, params, headers, body = _build_request_parts(endpoint, {"status": "open"})
        assert url == "/pets"
        assert params == {"status": "open"}
        assert headers == {}
        assert body is None

    def test_path_param_substitution(self):
        endpoint = _endpoint(
            path="/pets/{petId}",
            columns=[_col("petId", ParamType.path, "petId")],
        )
        url, params, headers, body = _build_request_parts(endpoint, {"petId": "42"})
        assert url == "/pets/42"
        assert params == {}

    def test_body_param(self):
        endpoint = _endpoint(columns=[_col("name", ParamType.body, "name")])
        url, params, headers, body = _build_request_parts(endpoint, {"name": "Rex"})
        assert body == {"name": "Rex"}

    def test_header_param(self):
        endpoint = _endpoint(columns=[_col("x", ParamType.header, "X-Custom")])
        url, params, headers, body = _build_request_parts(endpoint, {"x": 5})
        assert headers == {"X-Custom": "5"}

    def test_variable_param_goes_to_body(self):
        endpoint = _endpoint(columns=[_col("var1", ParamType.variable, "var1")])
        url, params, headers, body = _build_request_parts(endpoint, {"var1": "abc"})
        assert body == {"var1": "abc"}

    def test_no_param_type_skipped(self):
        endpoint = _endpoint(columns=[_col("plain")])
        url, params, headers, body = _build_request_parts(endpoint, {"plain": "x"})
        assert params == {}
        assert body is None

    def test_missing_value_skipped(self):
        endpoint = _endpoint(columns=[_col("status", ParamType.query, "status")])
        url, params, headers, body = _build_request_parts(endpoint, {})
        assert params == {}

    def test_falls_back_to_column_name_key(self):
        endpoint = _endpoint(columns=[_col("status", ParamType.query, "status_param")])
        url, params, headers, body = _build_request_parts(endpoint, {"status": "open"})
        assert params == {"status_param": "open"}

    def test_no_body_parts_is_none(self):
        endpoint = _endpoint(columns=[_col("status", ParamType.query, "status")])
        _, _, _, body = _build_request_parts(endpoint, {"status": "open"})
        assert body is None


# ---------------------------------------------------------------------------
# _request_with_retry (via _paginate for simplicity, and directly)
# ---------------------------------------------------------------------------


class TestRequestWithRetry:
    @pytest.mark.asyncio
    async def test_success_first_try(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, {"ok": True}))
        resp = await caller._request_with_retry(client, "GET", "/pets")
        assert resp.status_code == 200
        client.request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_404_raises_not_found(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(404))
        with pytest.raises(ApiNotFoundError):
            await caller._request_with_retry(client, "GET", "/pets")

    @pytest.mark.asyncio
    async def test_500_retries_then_raises(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(500, text="boom"))
        with patch("provisa.api_source.caller._wait", new=AsyncMock()):
            with pytest.raises(ApiCallError, match="failed after 3 retries"):
                await caller._request_with_retry(client, "GET", "/pets")
        assert client.request.await_count == 3

    @pytest.mark.asyncio
    async def test_429_retries_then_succeeds(self):
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[_resp(429, text="slow down"), _resp(200, {"ok": True})]
        )
        with patch("provisa.api_source.caller._wait", new=AsyncMock()) as sleep_mock:
            resp = await caller._request_with_retry(client, "GET", "/pets")
        assert resp.status_code == 200
        sleep_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_429_waits_as_long_as_the_remote_asks(self):
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[_resp(429, headers={"Retry-After": "7"}), _resp(200, {"ok": True})]
        )
        with patch("provisa.api_source.caller._wait", new=AsyncMock()) as sleep_mock:
            resp = await caller._request_with_retry(client, "GET", "/pets")
        assert resp.status_code == 200
        sleep_mock.assert_awaited_once_with(7.0)

    @pytest.mark.asyncio
    async def test_the_wait_is_counted_alone_while_another_thread_sleeps(self):
        """What a retry waited is read off the caller's own wait, so a coroutine sleeping on
        another thread at the same moment is not counted with it. The assertion above once read
        `asyncio.sleep` itself, replaced for the whole process, and a sleep on any other thread
        made it "awaited 2 times" (a full unit run, one worker, once)."""
        stop = threading.Event()
        slept = threading.Event()

        async def _sleeper():
            while not stop.is_set():
                await asyncio.sleep(0)
                slept.set()

        other = threading.Thread(target=lambda: asyncio.run(_sleeper()), daemon=True)
        other.start()
        try:
            assert slept.wait(5), "the other thread never slept"
            client = MagicMock()
            client.request = AsyncMock(
                side_effect=[_resp(429, headers={"Retry-After": "7"}), _resp(200, {"ok": True})]
            )
            with patch("provisa.api_source.caller._wait", new=AsyncMock()) as wait_mock:
                slept.clear()
                resp = await caller._request_with_retry(client, "GET", "/pets")
                # The other thread went on sleeping while the wait was replaced.
                assert await asyncio.to_thread(slept.wait, 5)
            assert resp.status_code == 200
            wait_mock.assert_awaited_once_with(7.0)
        finally:
            stop.set()
            other.join(5)
        assert not other.is_alive()

    async def test_429_retry_after_as_a_date_is_waited_until(self):
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        now = datetime(2026, 10, 9, 12, 0, 0, tzinfo=timezone.utc)
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(429, headers={"Retry-After": format_datetime(now + timedelta(seconds=5))}),
                _resp(200, {"ok": True}),
            ]
        )
        with (
            patch("provisa.api_source.caller._wait", new=AsyncMock()) as sleep_mock,
            patch("provisa.api_source.caller._utcnow", return_value=now),
        ):
            await caller._request_with_retry(client, "GET", "/pets")
        sleep_mock.assert_awaited_once_with(5.0)

    @pytest.mark.asyncio
    async def test_429_still_refused_after_the_retries_names_the_remote_wait(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(429, headers={"Retry-After": "7"}))
        with patch("provisa.api_source.caller._wait", new=AsyncMock()):
            with pytest.raises(ApiCallError, match="Retry-After: 7"):
                await caller._request_with_retry(client, "GET", "/pets")
        assert client.request.await_count == 3

    @pytest.mark.asyncio
    async def test_429_asking_longer_than_a_call_may_take_is_refused_at_once(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(429, headers={"Retry-After": "600"}))
        with patch("provisa.api_source.caller._wait", new=AsyncMock()) as sleep_mock:
            with pytest.raises(ApiCallError, match="Retry-After: 600"):
                await caller._request_with_retry(client, "GET", "/pets")
        client.request.assert_awaited_once()
        sleep_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_429_with_an_unreadable_retry_after_is_refused_naming_it(self):
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(429, headers={"Retry-After": "soon"}))
        with patch("provisa.api_source.caller._wait", new=AsyncMock()):
            with pytest.raises(ApiCallError, match="Retry-After: soon"):
                await caller._request_with_retry(client, "GET", "/pets")

    @pytest.mark.asyncio
    async def test_other_error_status_raises_for_status(self):
        resp_obj = _resp(400, text="bad request")
        resp_obj.raise_for_status.side_effect = RuntimeError("400 error")
        client = MagicMock()
        client.request = AsyncMock(return_value=resp_obj)
        with pytest.raises(RuntimeError):
            await caller._request_with_retry(client, "GET", "/pets")


# ---------------------------------------------------------------------------
# _paginate
# ---------------------------------------------------------------------------


class TestPaginate:
    @pytest.mark.asyncio
    async def test_no_pagination_single_page(self):
        endpoint = _endpoint(pagination=None)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, {"items": [1, 2]}))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [{"items": [1, 2]}]

    @pytest.mark.asyncio
    async def test_link_header_pagination(self):
        pagination = PaginationConfig(type=PaginationType.link_header, max_pages=5)
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"p": 1}, headers={"link": '<http://x/pets?page=2>; rel="next"'}),
                _resp(200, {"p": 2}, headers={}),
            ]
        )
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [{"p": 1}, {"p": 2}]
        assert client.request.await_count == 2

    @pytest.mark.asyncio
    async def test_link_header_pagination_no_next_stops(self):
        pagination = PaginationConfig(type=PaginationType.link_header, max_pages=5)
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, {"p": 1}, headers={}))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [{"p": 1}]
        assert client.request.await_count == 1

    @pytest.mark.asyncio
    async def test_cursor_pagination(self):
        pagination = PaginationConfig(
            type=PaginationType.cursor,
            cursor_param="cursor",
            cursor_field="next_cursor",
            max_pages=5,
        )
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"items": [1], "next_cursor": "abc"}),
                _resp(200, {"items": [2]}),
            ]
        )
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert len(pages) == 2
        assert client.request.await_count == 2
        # second call should have cursor param injected
        second_call_kwargs = client.request.await_args_list[1].kwargs
        assert second_call_kwargs["params"] == {"cursor": "abc"}
        # No size parameter is declared, so none is sent: the remote's own page applies.
        assert client.request.await_args_list[0].kwargs["params"] == {}

    @pytest.mark.asyncio
    async def test_cursor_pagination_sends_the_page_size_under_the_parameter_it_declares(self):
        pagination = PaginationConfig(
            type=PaginationType.cursor,
            cursor_param="page",
            cursor_field="next_page",
            page_size_param="limit",
            page_size=50,
        )
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[_resp(200, {"items": [1], "next_page": "p2"}), _resp(200, {"items": [2]})]
        )
        endpoint = _endpoint(pagination=pagination)
        await _paginate(client, endpoint, "/pets", {"q": "x"}, {}, None, 30.0)
        assert [c.kwargs["params"] for c in client.request.await_args_list] == [
            {"q": "x", "limit": 50},
            {"q": "x", "limit": 50, "page": "p2"},
        ]

    @pytest.mark.asyncio
    async def test_a_cursor_nested_in_the_answer_is_read_by_its_dotted_path(self):
        # REQ-2265: OpenMetadata answers {data, paging: {after}}; the last page has no after.
        pagination = PaginationConfig(
            type=PaginationType.cursor, cursor_param="after", cursor_field="paging.after"
        )
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"data": [1], "paging": {"after": "c1", "total": 3}}),
                _resp(200, {"data": [2], "paging": {"after": "c2", "total": 3}}),
                _resp(200, {"data": [3], "paging": {"total": 3}}),
            ]
        )
        endpoint = _endpoint(pagination=pagination)
        pages = await _paginate(client, endpoint, "/tables", {}, {}, None, 30.0)
        assert [p["data"] for p in pages] == [[1], [2], [3]]
        assert [c.kwargs["params"] for c in client.request.await_args_list] == [
            {},
            {"after": "c1"},
            {"after": "c2"},
        ]

    @pytest.mark.asyncio
    async def test_a_cursor_three_properties_down_is_read_to_the_end(self):
        # REQ-1874: HubSpot answers {results, paging: {next: {after, link}}}; the last page has
        # no paging at all.
        pagination = PaginationConfig(
            type=PaginationType.cursor,
            cursor_param="after",
            cursor_field="paging.next.after",
            page_size_param="limit",
            page_size=2,
        )
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"results": [1, 2], "paging": {"next": {"after": "2", "link": "x"}}}),
                _resp(200, {"results": [3]}),
            ]
        )
        endpoint = _endpoint(pagination=pagination)
        pages = await _paginate(client, endpoint, "/crm/v3/objects/contacts", {}, {}, None, 30.0)
        assert [p["results"] for p in pages] == [[1, 2], [3]]
        assert [c.kwargs["params"] for c in client.request.await_args_list] == [
            {"limit": 2},
            {"limit": 2, "after": "2"},
        ]

    @pytest.mark.asyncio
    async def test_an_empty_nested_cursor_ends_the_paging(self):
        # REQ-1874: Slack's last page answers response_metadata.next_cursor as "".
        pagination = PaginationConfig(
            type=PaginationType.cursor,
            cursor_param="cursor",
            cursor_field="response_metadata.next_cursor",
        )
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"members": [1], "response_metadata": {"next_cursor": "dXNl"}}),
                _resp(200, {"members": [2], "response_metadata": {"next_cursor": ""}}),
            ]
        )
        endpoint = _endpoint(pagination=pagination)
        pages = await _paginate(client, endpoint, "/api/users.list", {}, {}, None, 30.0)
        assert [p["members"] for p in pages] == [[1], [2]]
        assert client.request.await_count == 2

    @pytest.mark.asyncio
    async def test_a_nested_cursor_whose_holder_is_absent_ends_the_paging(self):
        pagination = PaginationConfig(
            type=PaginationType.cursor, cursor_param="after", cursor_field="paging.after"
        )
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, {"data": [1]}))
        endpoint = _endpoint(pagination=pagination)
        pages = await _paginate(client, endpoint, "/tables", {}, {}, None, 30.0)
        assert pages == [{"data": [1]}]
        assert client.request.await_count == 1

    @pytest.mark.asyncio
    async def test_cursor_pagination_default_names(self):
        pagination = PaginationConfig(type=PaginationType.cursor, max_pages=3)
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, {"items": []}))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [{"items": []}]

    @pytest.mark.asyncio
    async def test_cursor_pagination_non_dict_response_stops(self):
        pagination = PaginationConfig(type=PaginationType.cursor, max_pages=5)
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, [1, 2, 3]))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [[1, 2, 3]]
        assert client.request.await_count == 1

    @pytest.mark.asyncio
    async def test_offset_pagination_short_page_stops(self):
        pagination = PaginationConfig(
            type=PaginationType.offset,
            page_size=2,
            page_size_param="limit",
            page_param="offset",
            max_pages=10,
        )
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, [1, 2]),
                _resp(200, [3]),
            ]
        )
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [[1, 2], [3]]
        assert client.request.await_count == 2
        second_call_kwargs = client.request.await_args_list[1].kwargs
        assert second_call_kwargs["params"] == {"limit": 2, "offset": 2}

    @pytest.mark.asyncio
    async def test_last_row_pagination_starts_each_page_after_the_last_rows_id(self):
        pagination = PaginationConfig(
            type=PaginationType.last_row,
            page_size=2,
            page_size_param="limit",
            cursor_param="starting_after",
            cursor_field="id",
            rows_field="data",
            max_pages=10,
        )
        endpoint = _endpoint(pagination=pagination, response_root="data")
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, {"data": [{"id": "a"}, {"id": "b"}], "has_more": True}),
                _resp(200, {"data": [{"id": "c"}, {"id": "d"}], "has_more": True}),
                _resp(200, {"data": [{"id": "e"}], "has_more": False}),
            ]
        )
        pages = await _paginate(client, endpoint, "/pets", {"status": "open"}, {}, None, 30.0)
        assert [[r["id"] for r in page["data"]] for page in pages] == [
            ["a", "b"],
            ["c", "d"],
            ["e"],
        ]
        assert [call.kwargs["params"] for call in client.request.await_args_list] == [
            {"status": "open", "limit": 2},
            {"status": "open", "limit": 2, "starting_after": "b"},
            {"status": "open", "limit": 2, "starting_after": "d"},
        ]

    @pytest.mark.asyncio
    async def test_last_row_pagination_fails_by_name_when_the_last_row_has_no_id(self):
        pagination = PaginationConfig(type=PaginationType.last_row, page_size=1, max_pages=5)
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, [{"name": "rex"}]))
        with pytest.raises(caller.ApiCallError, match="last row's 'id'"):
            await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)

    @pytest.mark.asyncio
    async def test_offset_pagination_max_pages_stops(self):
        pagination = PaginationConfig(
            type=PaginationType.offset,
            page_size=2,
            max_pages=2,
        )
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, [1, 2]))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert len(pages) == 2

    @pytest.mark.asyncio
    async def test_page_number_pagination_short_page_stops(self):
        pagination = PaginationConfig(
            type=PaginationType.page_number,
            page_size=2,
            page_param="page",
            page_size_param="per_page",
            max_pages=10,
        )
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                _resp(200, [1, 2]),
                _resp(200, [3]),
            ]
        )
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert pages == [[1, 2], [3]]
        first_call_kwargs = client.request.await_args_list[0].kwargs
        assert first_call_kwargs["params"] == {"page": 1, "per_page": 2}

    @pytest.mark.asyncio
    async def test_page_number_pagination_max_pages_stops(self):
        pagination = PaginationConfig(
            type=PaginationType.page_number,
            page_size=2,
            max_pages=2,
        )
        endpoint = _endpoint(pagination=pagination)
        client = MagicMock()
        client.request = AsyncMock(return_value=_resp(200, [1, 2]))
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        assert len(pages) == 2

    @pytest.mark.asyncio
    async def test_json_decode_does_not_block_concurrent_task(self):
        """REQ-1882: `resp.json()` must run off the calling loop (`run_in_executor`), not inline,
        so a large/slow decode (confirmed live: neo4j_materialize_cold's 2M-row/485MB unfiltered
        land) doesn't starve every other query's governance dispatched onto the same shared loop
        (see provisa/api/flight/server.py's `_run_on_loop`). A slow synchronous `.json()` call
        here, run inline, would block the concurrently-scheduled `ticker` task below for its
        whole duration; run off-loop, `ticker` keeps incrementing throughout."""
        endpoint = _endpoint(pagination=None)
        client = MagicMock()

        def _slow_json():
            time.sleep(0.2)
            return {"items": [1, 2]}

        resp = _resp(200, {})
        resp.json = _slow_json
        client.request = AsyncMock(return_value=resp)

        ticks = 0

        async def ticker():
            nonlocal ticks
            for _ in range(20):
                await asyncio.sleep(0.01)
                ticks += 1

        ticker_task = asyncio.ensure_future(ticker())
        pages = await _paginate(client, endpoint, "/pets", {}, {}, None, 30.0)
        await ticker_task

        assert pages == [{"items": [1, 2]}]
        # If .json() ran inline on the loop, ticker would have been starved for the whole 0.2s
        # decode and accumulated far fewer than 20 ticks by the time _paginate returned.
        assert ticks >= 15

    @pytest.mark.asyncio
    async def test_an_answer_that_is_not_json_says_what_it_is(self):
        """A SPARQL endpoint asked for no format answers XML (Wikidata): the error names the
        call, its status, the answer's content type and its start, not a decoder's position."""
        endpoint = _endpoint(pagination=None)
        client = MagicMock()
        client.request = AsyncMock(
            return_value=httpx.Response(
                200,
                content=b"<?xml version='1.0'?><sparql/>",
                headers={"content-type": "application/sparql-results+xml"},
                request=httpx.Request("POST", "https://query.example/sparql"),
            )
        )
        with pytest.raises(ApiAnswerNotJson) as failed:
            await _paginate(client, endpoint, "/sparql", {}, {}, None, 30.0)
        message = str(failed.value)
        assert message.startswith(
            "POST https://query.example/sparql answered 200 application/sparql-results+xml, "
            "not JSON ("
        )
        assert message.endswith("\"<?xml version='1.0'?><sparql/>\"")


# ---------------------------------------------------------------------------
# _apply_auth
# ---------------------------------------------------------------------------


class TestApplyAuth:
    def test_none_auth_noop(self):
        headers: dict = {}
        params: dict = {}
        _apply_auth(None, headers, params, to="https://api.example")
        assert headers == {}
        assert params == {}

    def test_legacy_dict_bearer(self):
        headers: dict = {}
        _apply_auth({"bearer": "tok123"}, headers, {}, to="https://api.example")
        assert headers["Authorization"] == "Bearer tok123"

    def test_legacy_dict_api_key_header(self):
        headers: dict = {}
        _apply_auth(
            {"api_key_header": "X-Api-Key", "api_key": "secret"},
            headers,
            {},
            to="https://api.example",
        )
        assert headers["X-Api-Key"] == "secret"

    def test_legacy_dict_headers(self):
        headers: dict = {}
        _apply_auth({"headers": {"X-A": "1", "X-B": "2"}}, headers, {}, to="https://api.example")
        assert headers == {"X-A": "1", "X-B": "2"}

    def test_typed_bearer(self):
        headers: dict = {}
        _apply_auth(ApiAuthBearer(token="tok"), headers, {}, to="https://api.example")
        assert headers["Authorization"] == "Bearer tok"

    def test_typed_basic(self):
        headers: dict = {}
        _apply_auth(ApiAuthBasic(username="u", password="p"), headers, {}, to="https://api.example")
        assert headers["Authorization"].startswith("Basic ")

    def test_typed_api_key_header_location(self):
        headers: dict = {}
        params: dict = {}
        _apply_auth(
            ApiAuthApiKey(key="k", name="X-Key", location=ApiKeyLocation.header),
            headers,
            params,
            to="https://api.example",
        )
        assert headers["X-Key"] == "k"
        assert params == {}

    def test_typed_api_key_query_location(self):
        headers: dict = {}
        params: dict = {}
        _apply_auth(
            ApiAuthApiKey(key="k", name="api_key", location=ApiKeyLocation.query),
            headers,
            params,
            to="https://api.example",
        )
        assert params["api_key"] == "k"
        assert headers == {}

    def test_typed_custom_headers(self):
        headers: dict = {}
        _apply_auth(
            ApiAuthCustomHeaders(headers={"X-A": "1"}), headers, {}, to="https://api.example"
        )
        assert headers["X-A"] == "1"

    def test_typed_oauth2(self):
        headers: dict = {}
        with patch(
            "provisa.api_source.caller._fetch_oauth2_token", return_value="oauth-tok"
        ) as fetch_mock:
            _apply_auth(
                ApiAuthOAuth2ClientCredentials(
                    client_id="cid", client_secret="secret", token_url="http://tok"
                ),
                headers,
                {},
                to="https://api.example",
            )
        fetch_mock.assert_called_once()
        assert headers["Authorization"] == "Bearer oauth-tok"


# ---------------------------------------------------------------------------
# _fetch_oauth2_token
# ---------------------------------------------------------------------------


class TestFetchOauth2Token:
    def setup_method(self):
        oauth_grants._tokens.clear()

    def teardown_method(self):
        oauth_grants._tokens.clear()

    def test_fetches_and_caches(self):
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid1", client_secret="secret1", token_url="http://token"
        )
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"access_token": "tok-abc", "expires_in": 3600}
        with patch("httpx.Client.post", return_value=resp) as post_mock:
            token = _fetch_oauth2_token(oauth)
        assert token == "tok-abc"
        post_mock.assert_called_once()
        sent_data = post_mock.call_args.kwargs["data"]
        assert sent_data["grant_type"] == "client_credentials"
        assert "scope" not in sent_data

    def test_uses_cache_on_second_call(self):
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid2", client_secret="secret2", token_url="http://token2", scope="read"
        )
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"access_token": "tok-xyz", "expires_in": 3600}
        with patch("httpx.Client.post", return_value=resp) as post_mock:
            token1 = _fetch_oauth2_token(oauth)
            token2 = _fetch_oauth2_token(oauth)
        assert token1 == token2 == "tok-xyz"
        post_mock.assert_called_once()

    def test_expired_cache_refetches(self):
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid3", client_secret="secret3", token_url="http://token3"
        )
        key = oauth_grants.held_key(oauth.type, "http://token3", "cid3", "secret3", "")
        oauth_grants._tokens[key] = ("stale-tok", 0.0)
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"access_token": "fresh-tok", "expires_in": 3600}
        with patch("httpx.Client.post", return_value=resp) as post_mock:
            token = _fetch_oauth2_token(oauth)
        assert token == "fresh-tok"
        post_mock.assert_called_once()

    def test_token_params_are_sent_with_the_grant_and_key_the_held_token(self):
        # REQ-1874 (X-AUDIENCE): a brand's extra grant parameters, e.g. Auth0's audience.
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid5",
            client_secret="secret5",
            token_url="http://token5",
            token_params={"audience": "https://t.example/api/v2/"},
        )
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"access_token": "tok-aud", "expires_in": 3600}
        with patch("httpx.Client.post", return_value=resp) as post_mock:
            assert _fetch_oauth2_token(oauth) == "tok-aud"
        assert post_mock.call_args.kwargs["data"] == {
            "grant_type": "client_credentials",
            "client_id": "cid5",
            "client_secret": "secret5",
            "audience": "https://t.example/api/v2/",
        }
        without = oauth_grants.held_key(oauth.type, "http://token5", "cid5", "secret5", "")
        assert without not in oauth_grants._tokens

    def test_no_token_params_sends_exactly_the_grant(self):
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid6", client_secret="secret6", token_url="http://token6"
        )
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"access_token": "tok-6", "expires_in": 3600}
        with patch("httpx.Client.post", return_value=resp) as post_mock:
            _fetch_oauth2_token(oauth)
        assert post_mock.call_args.kwargs["data"] == {
            "grant_type": "client_credentials",
            "client_id": "cid6",
            "client_secret": "secret6",
        }
        key = oauth_grants.held_key(oauth.type, "http://token6", "cid6", "secret6", "")
        assert key in oauth_grants._tokens

    def test_a_token_with_no_stated_life_is_not_held(self):
        oauth = ApiAuthOAuth2ClientCredentials(
            client_id="cid4", client_secret="secret4", token_url="http://token4"
        )
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.side_effect = [{"access_token": "tok-1"}, {"access_token": "tok-2"}]
        with patch("httpx.Client.post", return_value=resp):
            assert _fetch_oauth2_token(oauth) == "tok-1"
            assert _fetch_oauth2_token(oauth) == "tok-2"
        assert oauth_grants._tokens == {}


# ---------------------------------------------------------------------------
# call_api
# ---------------------------------------------------------------------------


class TestCallApi:
    @pytest.mark.asyncio
    async def test_basic_get_json_body(self):
        endpoint = _endpoint(columns=[_col("status", ParamType.query, "status")])
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {"items": [1]}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            pages = await call_api(endpoint, {"status": "open"}, base_url="http://api.test")
        assert pages.pages == [{"items": [1]}]
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["params"] == {"status": "open"}

    @pytest.mark.asyncio
    async def test_total_timeout_fails_fast_on_never_idle_stream(self):
        """A response that never idles long enough to trip httpx's per-op timeout (e.g. a huge
        continuously-streaming body) must still fail once the call's own total wall-clock budget
        is exceeded, instead of running past an external caller's deadline undetected."""
        endpoint = _endpoint()

        async def _never_finishes(*args, **kwargs):
            await asyncio.sleep(10)
            return _resp(200, {})

        mock_client = MagicMock()
        mock_client.request = _never_finishes
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            with pytest.raises(ApiCallError, match="exceeded total_timeout"):
                await call_api(
                    endpoint, {}, base_url="http://api.test", timeout=30.0, total_timeout=0.05
                )

    @pytest.mark.asyncio
    async def test_prepends_base_url_for_relative_path(self):
        endpoint = _endpoint(path="pets")
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {}, base_url="http://api.test/")
        call_args = mock_client.request.await_args
        assert call_args.args[1] == "http://api.test/pets"

    @pytest.mark.asyncio
    async def test_absolute_path_not_prefixed(self):
        endpoint = _endpoint(path="http://other.test/pets")
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {}, base_url="http://api.test")
        call_args = mock_client.request.await_args
        assert call_args.args[1] == "http://other.test/pets"

    @pytest.mark.asyncio
    async def test_graphql_query_method_wraps_body(self):
        endpoint = _endpoint(
            path="query { pets { id } }",
            method="QUERY",
            columns=[_col("var1", ParamType.variable, "var1")],
        )
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {"data": {}}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {"var1": "x"}, base_url="http://api.test")
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["json"] == {
            "query": "query { pets { id } }",
            "variables": {"var1": "x"},
        }

    @pytest.mark.asyncio
    async def test_rpc_method_delegates_to_grpc(self):
        endpoint = _endpoint(method="RPC", path="/svc/Method")
        with patch(
            "provisa.api_source.caller._call_grpc", new=AsyncMock(return_value=[{"ok": True}])
        ) as grpc_mock:
            pages = await call_api(endpoint, {}, base_url="host:1234")
        grpc_mock.assert_awaited_once()
        assert pages.pages == [{"ok": True}]

    @pytest.mark.asyncio
    async def test_json_body_encoding_neo4j(self):
        endpoint = _endpoint(
            body_encoding="json",
            query_template="MATCH (n) RETURN n",
        )
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {}, base_url="http://api.test")
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["json"] == {"statement": "MATCH (n) RETURN n"}

    @pytest.mark.asyncio
    async def test_form_body_encoding_sparql(self):
        endpoint = _endpoint(
            body_encoding="form",
            query_template="SELECT * WHERE { ?s ?p ?o }",
            columns=[_col("limit", ParamType.body, "limit")],
        )
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {"limit": 5}, base_url="http://api.test")
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["data"] == {"query": "SELECT * WHERE { ?s ?p ?o }", "limit": 5}

    @pytest.mark.asyncio
    async def test_a_narrowed_sparql_query_is_sent_in_place_of_the_registered_one(self):
        """REQ-2138: a statement's pushed conditions come as the argument ``query``."""
        endpoint = _endpoint(body_encoding="form", query_template="SELECT * WHERE { ?s ?p ?o }")
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        narrowed = "SELECT * WHERE { { SELECT * WHERE { ?s ?p ?o } } } LIMIT 1"
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {"query": narrowed}, base_url="http://api.test")
        assert mock_client.request.await_args.kwargs["data"] == {"query": narrowed}

    @pytest.mark.asyncio
    async def test_default_body_encoding_uses_json_body(self):
        endpoint = _endpoint(
            method="POST",
            columns=[_col("name", ParamType.body, "name")],
        )
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(endpoint, {"name": "Rex"}, base_url="http://api.test")
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["json"] == {"name": "Rex"}

    @pytest.mark.asyncio
    async def test_applies_auth_bearer(self):
        endpoint = _endpoint()
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(200, {}))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            await call_api(
                endpoint, {}, base_url="http://api.test", auth=ApiAuthBearer(token="tok")
            )
        call_kwargs = mock_client.request.await_args.kwargs
        assert call_kwargs["headers"]["Authorization"] == "Bearer tok"

    @pytest.mark.asyncio
    async def test_propagates_not_found(self):
        endpoint = _endpoint()
        mock_client = MagicMock()
        mock_client.request = AsyncMock(return_value=_resp(404))
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("provisa.api_source.caller.httpx.AsyncClient", return_value=mock_ctx):
            with pytest.raises(ApiNotFoundError):
                await call_api(endpoint, {}, base_url="http://api.test")


# ---------------------------------------------------------------------------
# _call_grpc
# ---------------------------------------------------------------------------


class TestCallGrpc:
    @pytest.mark.asyncio
    async def test_invalid_path_raises(self):
        endpoint = _endpoint(method="RPC", path="/onlyoneseg")
        with pytest.raises(ApiCallError, match="Invalid gRPC path"):
            await caller._call_grpc(endpoint, {}, "host:1234")

    @pytest.mark.asyncio
    async def test_service_not_resolved_raises(self):
        endpoint = _endpoint(method="RPC", path="/svc.Service/Method")

        mock_channel = MagicMock()
        mock_stub = MagicMock()
        mock_stub.ServerReflectionInfo.return_value = iter([])

        with patch("grpc.insecure_channel", return_value=mock_channel):
            with patch(
                "grpc_reflection.v1alpha.reflection_pb2_grpc.ServerReflectionStub",
                return_value=mock_stub,
            ):
                with pytest.raises(ApiCallError, match="Could not resolve gRPC service"):
                    await caller._call_grpc(endpoint, {}, "host:1234")
        mock_channel.close.assert_called_once()
