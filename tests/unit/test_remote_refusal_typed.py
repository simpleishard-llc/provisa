# Copyright (c) 2026 Kenneth Stott
# Canary: 9e3c7a12-5f48-4b6d-8a91-d2e0b47c6f35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL source that refuses a read is answered by name, never an untyped 500.

On the default demo, ``employee(_id: "1")`` reached the shelter's endpoint as ``$id: Int!`` with
the string ``"1"``. The endpoint answered ``Variable '$id' got invalid value '1'; Int cannot
represent non-integer value``; the read wrapped that in ``RuntimeError("GQL remote fetch failed
...")`` and the request answered ``{"detail": "Internal server error", "type": "RuntimeError"}``.
A remote's refusal is the source failing the read: :class:`SourceUnavailable`, naming the source,
with the remote's errors in the operator's log.
"""

# Requirements: REQ-308, REQ-1661

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from provisa.api.data.materialization import _mat_gql_remote_table
from provisa.core.read_refusal import SourceUnavailable
from provisa.graphql_remote.executor import RemoteErrors
from tests.unit.test_materialization_api import _statement_hot

pytestmark = pytest.mark.unit

_REFUSAL = [
    {
        "message": "Variable '$id' got invalid value '1'; Int cannot represent non-integer "
        "value: '1'",
        "locations": [{"line": 1, "column": 7}],
    }
]

_EMPLOYEE = {
    "name": "employee",
    "sql_name": "employee",
    "field_name": "employee",
    "gql_type_name": "Employee",
    "columns": [{"name": "id", "type": "integer"}, {"name": "firstName", "type": "text"}],
    "required_args": [{"name": "id", "gql_type": "Int!", "provisa_type": "integer"}],
}

_REGISTERED = {
    "table_name": "employee",
    "source_id": "graphql-demo",
    "cache_ttl": 300,
    "columns": [
        {
            "column_name": "id",
            "data_type": "integer",
            "gql_selection": None,
            "missing_at_source": False,
        },
        {
            "column_name": "first_name",
            "data_type": "varchar",
            "gql_selection": None,
            "missing_at_source": False,
        },
    ],
}


def _state():
    return SimpleNamespace(
        graphql_remote_sources={
            "graphql-demo": {"source_id": "graphql-demo", "tables": [_EMPLOYEE]},
        },
        org_id="default",
        federation_engine=SimpleNamespace(
            materialize_store_dsn=lambda: "sqlite:///x.db", cache_catalog=lambda: "cat"
        ),
        config=SimpleNamespace(graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)),
    )


async def test_a_remote_that_refuses_the_read_answers_source_unavailable(caplog):
    async def remote(*_args, **_kwargs):
        raise RemoteErrors(_REFUSAL)

    caplog.set_level(logging.WARNING)
    with patch("provisa.graphql_remote.executor.execute_remote", new=remote):
        with pytest.raises(SourceUnavailable) as refused:
            await _mat_gql_remote_table(
                "employee",
                {"source_id": "graphql-demo", "url": "https://example.test/graphql"},
                _EMPLOYEE,
                _state(),
                _statement_hot(),
                500,
                {},
                {},
                variables={"id": "1"},
                registration=_REGISTERED,
            )
    assert refused.value.params == {"source": "graphql-demo"}
    # What the remote said is the operator's, in the log; the caller is told which source.
    assert "Int cannot represent non-integer value" in caplog.text
    assert "Int cannot represent" not in str(refused.value)
