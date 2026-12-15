# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c62-9d4e-4b7a-a215-6e0c9b8d7f41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A repeat of an opted-in pgwire read is answered from the response cache without reading the
statement again (REQ-1897, REQ-913). A pooled client sends each request as Parse, Describe and
Execute; for a statement the server already governed, none of the three parses the statement,
types its parameters or reads its result casts again: the statement is kept governed (REQ-1877),
its tree is read only where the pipeline asks for it, and each protocol step's answer is kept per
text, as before the statement was read where it arrived."""

# Requirements: REQ-1897, REQ-913

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.unit.test_cache_before_route import _CACHED, pipe  # noqa: F401


def _round(sess, sql: str, params: list) -> None:
    """One extended-protocol round as a pooled client sends it: Parse (read where it arrives and
    refused at once when sqlglot cannot read it), Describe(Statement), then Bind and Execute,
    continuing from the statement the Describe governed."""
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.server import _refuse_bad_syntax

    statement = ClientStatement(sql.strip())
    _refuse_bad_syntax(statement)
    sess.parsed = {sql: statement}
    described = sess.describe_sql(sql)
    sess.execute_sql(sql, params, prepared=described.prepared, shape=described.statement_shape)


@pytest.fixture
def session(pipe):  # noqa: F811
    """A pgwire session of the analyst over the pipeline's stand-in state."""
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire.server import ProvisaSession

    pipe.state.pg_source_enums = {}
    pipe.state.source_pools.supports_stream = lambda _sid: False
    pipe.state.schema_build_cache = {
        "column_types": {
            1: [
                SimpleNamespace(
                    column_name="id", data_type="integer", subtype=None, native_type=None
                )
            ]
        }
    }
    with connection_loop():
        sess = ProvisaSession()
        sess.role_id = "analyst"
        sess.user_id = "u-1"
        sess.org_id, sess.env = "org_a", "prod"
        try:
            yield sess
        finally:
            sess.close()


def test_a_pgwire_cache_hit_parses_nothing(pipe, session, monkeypatch):  # noqa: F811
    from provisa.compiler import parameter_types as parameter_types_mod
    from provisa.pgwire import cast_types

    typed: list[int] = []
    real_types = parameter_types_mod.parameter_types

    def _counted_types(*args, **kwargs):
        typed.append(1)
        return real_types(*args, **kwargs)

    monkeypatch.setattr(parameter_types_mod, "parameter_types", _counted_types)
    cast_reads: list[int] = []
    real_casts = cast_types.tree_casts

    def _counted_casts(*args, **kwargs):
        cast_reads.append(1)
        return real_casts(*args, **kwargs)

    monkeypatch.setattr(cast_types, "tree_casts", _counted_casts)

    _round(session, _CACHED, [7])
    parses, types, casts = pipe.counts["parses"], len(typed), len(cast_reads)
    for _ in range(3):
        _round(session, _CACHED, [7])

    assert [a["route"] for a in pipe.audits] == ["direct", "cache", "cache", "cache"]
    assert len(pipe.state.federation_engine.statements) == 1, "a cache hit reached the source"
    assert pipe.counts["parses"] == parses, "a pgwire cache hit parsed the statement again"
    assert len(typed) == types, "a repeat's Describe typed its parameters again"
    assert len(cast_reads) == casts, "a repeat read its result casts on the tree again"
