# Copyright (c) 2026 SimpleIsHard LLC
# Canary: dc33a4c7-f9f3-47bd-9ea8-29f469280fb1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The GraphQL capability check (REQ-042, REQ-2155): a role with no record holds no capability."""

import pytest
from fastapi import HTTPException

from provisa.api.data.endpoint_helpers import _check_role_capability
from provisa.security.rights import Capability


def test_role_with_no_record_is_refused():
    with pytest.raises(HTTPException) as caught:
        _check_role_capability(None, Capability.QUERY_DEVELOPMENT)
    assert caught.value.status_code == 403
    assert Capability.QUERY_DEVELOPMENT.value in caught.value.detail


def test_role_without_the_capability_is_refused():
    role = {"id": "analyst", "capabilities": []}
    with pytest.raises(HTTPException) as caught:
        _check_role_capability(role, Capability.QUERY_DEVELOPMENT)
    assert caught.value.status_code == 403
    assert caught.value.detail == "Role 'analyst' lacks required capability: query_development"


def test_role_with_the_capability_passes():
    role = {"id": "dev", "capabilities": [Capability.QUERY_DEVELOPMENT.value]}
    _check_role_capability(role, Capability.QUERY_DEVELOPMENT)


@pytest.mark.parametrize("role", [None, {}], ids=["no-record", "empty-record"])
def test_sql_check_refuses_a_role_with_no_record(role):
    """SQL stats, SQL explain and plan explain share this check; a missing or empty role record fails closed."""
    from provisa.api.data.endpoint_dev import _check_sql_capabilities

    with pytest.raises(HTTPException) as caught:
        _check_sql_capabilities(role)
    assert caught.value.status_code == 403
    assert Capability.QUERY_DEVELOPMENT.value in caught.value.detail


def test_sql_check_refuses_a_role_without_the_capability():
    from provisa.api.data.endpoint_dev import _check_sql_capabilities

    with pytest.raises(HTTPException) as caught:
        _check_sql_capabilities({"id": "analyst", "capabilities": []})
    assert caught.value.status_code == 403


def test_sql_check_passes_a_role_with_the_capability():
    from provisa.api.data.endpoint_dev import _check_sql_capabilities

    _check_sql_capabilities({"id": "dev", "capabilities": [Capability.QUERY_DEVELOPMENT.value]})
