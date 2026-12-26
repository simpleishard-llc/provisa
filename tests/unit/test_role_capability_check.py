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
