# Copyright (c) 2026 Kenneth Stott
# Canary: 4f8b2d61-3a9c-4e17-b5d0-8c6e1a7f2b93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A forced redirect asked for over HTTP (REQ-1194): the X-Provisa-Redirect headers.

The format a request names is read as a format name or its media type and refused by name when it
is neither. It used to go through the Accept-header parser, which knows only media types and
answers ``json`` for anything else, so ``X-Provisa-Redirect-Format: parquet`` asked for a JSON
delivery the results store cannot write."""

# Requirements: REQ-029, REQ-137, REQ-1194

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.executor.redirect import RedirectFormatUnknown, parse_redirect_format


@pytest.mark.parametrize(
    ("named", "fmt"),
    [
        ("parquet", "parquet"),
        ("PARQUET", "parquet"),
        ("application/vnd.apache.parquet", "parquet"),
        ("orc", "orc"),
        ("application/x-orc", "orc"),
    ],
)
def test_a_format_is_read_by_name_or_media_type(named, fmt):
    assert parse_redirect_format(named) == fmt


def test_a_format_that_is_none_is_refused_by_name():
    with pytest.raises(RedirectFormatUnknown, match="'parquett'"):
        parse_redirect_format("parquett")


def _delivery(headers: dict):
    from provisa.api.redirect_headers import delivery_from_headers

    return delivery_from_headers(headers, "analyst")


def test_the_headers_force_a_delivery_in_the_format_they_name(monkeypatch):
    monkeypatch.setattr(
        "provisa.executor.redirect.request_redirect_config",
        lambda threshold: SimpleNamespace(default_format=None, threshold=threshold),
    )
    delivery = _delivery({"x-provisa-redirect": "true", "x-provisa-redirect-format": "orc"})
    assert delivery is not None and (delivery.output_format, delivery.role) == ("orc", "analyst")
    assert _delivery({}) is None


def _grpc(asked: dict):
    from provisa.grpc.server import ProvisaServicer

    return ProvisaServicer._asked_delivery(asked, "analyst")


@pytest.mark.parametrize("read", [_delivery, _grpc], ids=["http", "grpc"])
@pytest.mark.parametrize("flag", [{}, {"x-provisa-redirect": "false"}], ids=["absent", "false"])
def test_a_format_without_a_threshold_forces_the_redirect(monkeypatch, read, flag):
    """REQ-137: a format alone lands the result whatever its size; a threshold beside it decides
    instead, 0 included."""
    monkeypatch.setenv("PROVISA_REDIRECT_ENABLED", "false")
    named = {**flag, "x-provisa-redirect-format": "orc"}
    alone = read(named)
    assert alone is not None
    assert (alone.output_format, alone.over_threshold, alone.role) == ("orc", False, "analyst")
    beside = read({**named, "x-provisa-redirect-threshold": "0"})
    assert beside is not None and (beside.over_threshold, beside.config.threshold) == (True, 0)
    assert read(flag) is None


async def test_a_format_without_a_threshold_forces_the_redirect_over_bolt(monkeypatch):
    """REQ-137: Bolt's transaction metadata carries the same names and is read the same way."""
    from tests.unit.test_bolt_tx_results_by_qid import _session

    monkeypatch.setenv("PROVISA_REDIRECT_ENABLED", "false")
    delivered = []

    async def execute(*_args, deliver, **_kwargs):
        delivered.append(deliver)
        return ["n"], [[1]], None

    monkeypatch.setattr("provisa.bolt.session._execute_cypher", execute)
    for metadata in (
        {"provisa_redirect_format": "orc"},
        {"provisa_redirect_format": "orc", "provisa_redirect_threshold": 0},
        {},
    ):
        session, _writer = _session()
        monkeypatch.setattr(session, "_resolve_db", lambda *_a, **_k: ("analyst", False))
        try:
            await session.handle_run(["RETURN 1", {}, {"tx_metadata": metadata}])
        finally:
            session.close()  # the connection ends: its unpulled request with it (REQ-1905)
    alone, beside, nothing = delivered
    assert (alone.output_format, alone.over_threshold) == ("orc", False)
    assert (beside.over_threshold, beside.config.threshold) == (True, 0)
    assert nothing is None


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        (
            {"x-provisa-redirect": "true", "x-provisa-redirect-format": "xlsx"},
            "invalid_redirect_format",
        ),
        (
            {"x-provisa-redirect": "true", "x-provisa-redirect-threshold": "many"},
            "invalid_redirect_threshold",
        ),
    ],
)
def test_a_header_that_cannot_be_read_is_refused(headers, code):
    with pytest.raises(ApiError) as refused:
        _delivery(headers)
    assert (refused.value.status_code, refused.value.code) == (400, f"data.{code}")


def test_graphql_reads_the_format_header_by_name_too():
    from provisa.api.data.endpoint_helpers import _build_redirect_params

    directives = SimpleNamespace(redirect_format=None, redirect_threshold=None)
    fmt, threshold, force = _build_redirect_params("true", None, "parquet", directives)
    assert (fmt, threshold, force) == ("parquet", None, True)
    with pytest.raises(ApiError):
        _build_redirect_params("true", None, "xlsx", directives)


def test_a_threshold_alone_asks_for_a_redirect_over_it(monkeypatch):
    """REQ-137: naming a threshold asks for the redirect of a result over it, forced or not."""
    monkeypatch.setenv("PROVISA_REDIRECT_ENABLED", "false")
    named = _delivery({"x-provisa-redirect-threshold": "10", "x-provisa-redirect-format": "orc"})
    assert named is not None
    assert (named.over_threshold, named.config.threshold, named.output_format) == (True, 10, "orc")
    forced = _delivery({"x-provisa-redirect-threshold": "10", "x-provisa-redirect": "true"})
    assert forced is not None and forced.over_threshold is False


def test_graphql_takes_the_headers_threshold_over_the_directives_zero_included():
    from provisa.api.data.endpoint_helpers import _build_redirect_params

    directives = SimpleNamespace(redirect_format=None, redirect_threshold=500)
    assert _build_redirect_params(None, None, None, directives) == (None, 500, False)
    assert _build_redirect_params(None, 0, "parquet", directives) == ("parquet", 0, False)


def test_graphql_forces_the_redirect_by_the_shared_rule(monkeypatch):
    """REQ-137: ``redirect_forced`` decides for GraphQL as for every other surface, on the format
    and threshold left once the headers are laid over the directive."""
    from provisa.api.data.endpoint_helpers import _build_redirect_params
    from provisa.executor import redirect

    asked = []
    rule = redirect.redirect_forced

    def _recorded(*args):
        asked.append(args)
        return rule(*args)

    monkeypatch.setattr(redirect, "redirect_forced", _recorded)
    named = SimpleNamespace(redirect_format="orc", redirect_threshold=None)
    assert _build_redirect_params(None, None, None, named) == ("orc", None, True)
    assert _build_redirect_params("false", 5, None, named) == ("orc", 5, False)
    assert asked == [(False, "orc", None), (False, "orc", 5)]
