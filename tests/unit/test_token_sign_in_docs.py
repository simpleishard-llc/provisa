# Copyright (c) 2026 Kenneth Stott
# Canary: 936b30ef-53b8-47a8-86a3-2a9136c6bd19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1263 (amended 2026-12-24): the pages that describe personal access tokens say when a token
stops working, and that closing an account at an OIDC, OAuth, Keycloak or SAML provider does not by
itself stop a token whose roles come from Provisa."""

from __future__ import annotations

import re
from pathlib import Path

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_HEADING = "## Personal access tokens\n"


def _access_model_section() -> str:
    text = (_DOCS / "access-model.md").read_text()
    assert text.count(_HEADING) == 1
    return re.split(r"^## ", text.split(_HEADING, 1)[1], maxsplit=1, flags=re.M)[0]


def test_the_access_model_lists_when_a_token_stops_working() -> None:
    section = _access_model_section()
    for fact in (
        "expires",
        "revoked",
        "loses the role",
        "membership",
        "OIDC, OAuth, Keycloak or SAML",
        "`assignments_source: claims`",
        "entitlement lists",
        "an empty list",
        "`iat`",
        "signs in again",
        "signs in once",
    ):
        assert fact in section, fact


def test_the_access_model_says_closing_the_account_at_the_provider_needs_a_revoke() -> None:
    section = _access_model_section()
    closing = section.split("**Closing an account at the provider**", 1)[1].split("\n\n", 1)[0]
    assert "`assignments_source: provisa`" in closing
    assert "does not stop" in closing
    assert "revoke" in closing.lower()


def test_the_access_model_links_the_security_model_for_tokens() -> None:
    assert "security.md#personal-access-tokens" in _access_model_section()


def test_the_access_model_says_a_token_carries_roles_not_one_role() -> None:
    text = (_DOCS / "access-model.md").read_text()
    assert "narrowed by the role you issue it for" not in text


def test_the_security_model_tells_to_revoke_when_the_account_closes() -> None:
    text = (_DOCS / "security.md").read_text()
    tokens = text.split("### Personal access tokens", 1)[1].split("\n### ", 1)[0]
    paragraph = next(p for p in tokens.split("\n\n") if "OIDC, OAuth, Keycloak and SAML" in p)
    assert "Closing the owner's account at the provider does not stop" in paragraph
    assert "revoke" in paragraph.lower()
