# Copyright (c) 2026 Kenneth Stott
# Canary: 1fba45f9-ca0c-4586-a722-6cc64ad76d9e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A repeat of a statement over the extended protocol is not parsed at its Describe (REQ-913,
REQ-1897).

asyncpg (the bench's SQL client, ``statement_cache_size=0``) sends every request as
Parse/Describe(Statement)/Bind/Execute, and each Parse arrives as a new ``ClientStatement``. The
Describe asks the statement's placeholders; read from the statement's tree each time, that was a
full SQLGlot parse on every request -- a response-cache hit included, which the pipeline otherwise
answers with no parse at all (measured in-process: 0 -> 1 parse per hit, +0.2-0.5 ms; on the
bench's Cascade Lake VM, pgwire cache hits +1.4-2.6 ms). The placeholders are kept per text
(``client_statement.kept_per_text``), as every other step asked on each execution is."""

# Requirements: REQ-913, REQ-1897, REQ-2175

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlglot.dialects.dialect import Dialect

from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.server import ProvisaHandler, ProvisaSession


def _handler() -> ProvisaHandler:
    handler = object.__new__(ProvisaHandler)
    handler._open_request = MagicMock()
    handler._session = None
    handler.send_parameter_description = MagicMock()
    handler.send_row_description = MagicMock()
    handler.send_no_data = MagicMock()
    handler.send_error = MagicMock()
    return handler


def _describe(handler: ProvisaHandler, session: ProvisaSession, sql: str) -> list[int]:
    """One request's Parse (a new read of ``sql``) and its Describe(Statement): the parameter
    oids the client is told."""
    session.parsed = {sql: ClientStatement(sql.strip())}
    ctx = MagicMock()
    ctx.has_error = False
    ctx.session = session
    ctx.stmts = {"": (sql, [])}
    described = MagicMock()
    described.has_results.return_value = False
    described.parameter_types = {}
    ctx.describe_statement.return_value = described
    ctx.holds_described.return_value = True
    handler.handle_describe(ctx, b"S\x00")
    handler.send_error.assert_not_called()
    return handler.send_parameter_description.call_args[0][0]


@pytest.fixture
def parses(monkeypatch) -> list[str]:
    """Every SQLGlot parse of text (``Dialect.parse`` / ``parse_into``, which ``parse_one``,
    ``parse`` and ``maybe_parse`` of text all reach)."""
    seen: list[str] = []
    real_parse, real_into = Dialect.parse, Dialect.parse_into

    def parse(self, sql, **opts):
        seen.append(sql)
        return real_parse(self, sql, **opts)

    def parse_into(self, expression_type, sql, **opts):
        seen.append(sql)
        return real_into(self, expression_type, sql, **opts)

    monkeypatch.setattr(Dialect, "parse", parse)
    monkeypatch.setattr(Dialect, "parse_into", parse_into)
    return seen


@pytest.mark.parametrize(
    ("sql", "oids"),
    [
        ("-- @provisa cache=true\nSELECT o.id FROM sales.orders o WHERE o.region = 'EU'", []),
        ("SELECT o.id FROM sales.orders o WHERE o.id = $1 AND o.region = $2::text", [20, 25]),
        ("SELECT set_config($1, $3, false)", [25, 25]),
    ],
)
def test_a_repeated_statement_is_not_parsed_at_its_describe(parses, sql, oids):
    handler, session = _handler(), ProvisaSession()
    assert _describe(handler, session, sql) == oids
    parses.clear()
    assert _describe(handler, session, sql) == oids
    assert parses == [], f"the repeat's Describe parsed {parses!r}"
