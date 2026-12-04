# Copyright (c) 2026 Kenneth Stott
# Canary: 1c7e4b92-6a35-4d18-b0f9-5e2a8d3c7f40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A command carries one role list, and its GraphQL field applies what it is asked or refuses."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from provisa.api.data.mutations import _apply_action_filters
from provisa.api.errors import ApiError
from provisa.core.models import Function

_ROWS = [{"id": 1, "region": "east"}, {"id": 2, "region": "west"}, {"id": 3, "region": "east"}]


def test_a_command_configured_with_a_second_role_list_fails_naming_the_key():
    with pytest.raises(ValidationError, match="'writable_by' is not a command key"):
        Function.model_validate(
            {
                "name": "refund",
                "source_id": "s",
                "function_name": "refund",
                "returns": "",
                "visible_to": ["seller"],
                "writable_by": ["seller"],
            }
        )


def test_filters_it_knows_are_applied():
    got = _apply_action_filters(
        _ROWS, {"where": {"region": {"_eq": "east"}}, "order_by": ["id desc"], "limit": 1}
    )
    assert got == [{"id": 3, "region": "east"}]


@pytest.mark.parametrize(
    "args, named",
    [
        ({"where": {"region": {"eq": "east"}}}, "where operator 'eq'"),
        ({"where": {"nope": {"_eq": 1}}}, "'nope' is not a column"),
        ({"order_by": ["id sideways"]}, "order_by 'id sideways'"),
        ({"order_by": ["nope"]}, "'nope' is not a column"),
        ({"where": ["region"]}, "where takes an object"),
    ],
)
def test_a_filter_it_cannot_apply_is_refused_by_name(args, named):
    with pytest.raises(ApiError) as refused:
        _apply_action_filters(_ROWS, args, "s__orders_by")
    assert refused.value.status_code == 400
    assert named in str(refused.value.detail)
    assert str(refused.value.detail).startswith("s__orders_by:")


@pytest.mark.parametrize(
    "setting", [{"governance": "requires_approval"}, {"requires_approval": True}]
)
def test_a_webhook_asking_for_an_approval_requires_it(setting):
    # REQ-209: a webhook's calls are put to the approval hook, as a command's are (REQ-1924).
    from provisa.core.models import Webhook

    hook = Webhook.model_validate({"name": "notify", "url": "https://x/hook", **setting})
    assert hook.requires_approval is True


def test_a_webhook_governance_that_is_not_a_setting_is_refused_by_name():
    from provisa.core.models import Webhook

    with pytest.raises(ValidationError, match="governance 'pre-approved' is not a webhook setting"):
        Webhook.model_validate(
            {"name": "notify", "url": "https://x/hook", "governance": "pre-approved"}
        )


_SCHEMAS = [
    {"schema": "sales", "table_count": 4},
    {"schema": "hr", "table_count": 2},
    {"schema": "empty", "table_count": 0},
]


@pytest.mark.parametrize(
    "where, named",
    [
        (
            {"table_count": {"_gt": {}}},
            "where '_gt' on 'table_count' expects a number, not an object",
        ),
        (
            {"schema": {"_eq": ["sales"]}},
            "where '_eq' on 'schema' expects a string or null, not an array",
        ),
        ({"table_count": ["x"]}, "where '_eq' on 'table_count' expects a number or null"),
        ({"table_count": {"_lt": "3"}}, "expects a number, not a string"),
        ({"table_count": {"_gte": None}}, "expects a number, not null"),
        ({"table_count": {"_in": 3}}, "'_in' on 'table_count' expects an array of number values"),
        ({"table_count": {"_in": [1, "2"]}}, "expects an array of number values, not a string"),
        ({"table_count": {"_like": "1%"}}, "matches strings; the column holds a number"),
        ({"schema": {"_ilike": 5}}, "'_ilike' on 'schema' expects a string pattern"),
    ],
)
def test_a_filter_value_the_column_cannot_be_compared_with_is_refused_by_name(where, named):
    with pytest.raises(ApiError) as refused:
        _apply_action_filters(_SCHEMAS, {"where": where}, "provisa.list_schemas")
    assert refused.value.status_code == 400
    assert refused.value.code == "data.command_filter_refused"
    assert named in str(refused.value.detail)
    assert str(refused.value.detail).startswith("provisa.list_schemas:")


@pytest.mark.parametrize(
    "where, schemas",
    [
        ({"table_count": {"_gt": 1}}, ["sales", "hr"]),
        ({"table_count": {"_lte": 2.5}}, ["hr", "empty"]),
        ({"schema": {"_eq": "hr"}}, ["hr"]),
        ({"schema": {"_neq": None}}, ["sales", "hr", "empty"]),
        ({"table_count": {"_in": [0, 4]}}, ["sales", "empty"]),
        ({"schema": {"_like": "e%"}}, ["empty"]),
    ],
)
def test_a_filter_value_of_the_column_type_is_applied(where, schemas):
    got = _apply_action_filters(_SCHEMAS, {"where": where}, "provisa.list_schemas")
    assert [r["schema"] for r in got] == schemas
