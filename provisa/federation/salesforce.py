# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1d8f27-3b64-4e90-a2f7-9d0e6b4a1c38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What both readers of a Salesforce source share (REQ-1946), the pgwire server's model
(``pgwire_replica``) and the Trino catalog (``trino_connectors``): its login URL, and which of its
fields are prose."""

# Requirements: REQ-1946, REQ-2282

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from provisa.core.secrets import resolve_secrets
from provisa.federation.connector_config import MissingConnectorConfig
from provisa.core.url_redaction import shown_address  # REQ-1575

LOGIN_URL_SCHEME = "https://"

#: REQ-1946 (amended 2026-12-12), REQ-2282: the fields that are prose, by Salesforce's own object
#: and field names. Registering the object tags them ``natural_language``. ``ANY_STANDARD_OBJECT``
#: holds for every object Salesforce defines. An email's HtmlBody is not one: TextBody holds the
#: same text.
ANY_STANDARD_OBJECT = "*"
PROSE: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        ANY_STANDARD_OBJECT: ("Description",),
        "Case": ("Subject",),
        "Task": ("Subject",),
        "Event": ("Subject",),
        "EmailMessage": ("Subject", "TextBody"),
        "CaseComment": ("CommentBody",),
        "FeedItem": ("Body",),
        "FeedComment": ("CommentBody",),
    }
)

#: In the name of every object and field an org or an installed package adds (``Visit__c``,
#: ``acme__Visit__c``, ``Visit__Feed``), and of none Salesforce defines.
CUSTOM_MARK = "__"


def prose_fields(sobject: str) -> frozenset[str]:
    """The prose fields of ``sobject`` (:data:`PROSE`), in lower case. Salesforce's names ignore
    case, and the two readers spell them differently: the pgwire server as Salesforce does
    (``CaseComment.CommentBody``), Trino in lower case."""
    if CUSTOM_MARK in sobject:
        return frozenset()
    name = sobject.lower()
    return frozenset(
        field.lower()
        for held_by, fields in PROSE.items()
        if held_by == ANY_STANDARD_OBJECT or held_by.lower() == name
        for field in fields
    )


def salesforce_login_url(source: Any) -> str:
    """The org's My Domain login URL, from ``base_url`` or ``host`` with its secret reference
    resolved. It must be the full URL: the adapter appends the token path to it as written, so a
    bare host fails there as an unknown URL. A missing one, or one that is not ``https://…``, is a
    config error naming the field; the scheme is never added for the steward."""
    who = f"salesforce source {source.id!r}"
    raw = source.base_url or source.host
    login_url = resolve_secrets(raw) if raw else ""
    if not login_url:
        raise MissingConnectorConfig(f"{who}: requires loginUrl (the org's My Domain URL)")
    if not login_url.startswith(LOGIN_URL_SCHEME) or login_url == LOGIN_URL_SCHEME:
        raise MissingConnectorConfig(
            f"{who}: loginUrl must be the full {LOGIN_URL_SCHEME}… My Domain URL "
            f"(for example https://acme.my.salesforce.com), got {shown_address(login_url)!r}"
        )
    return login_url
