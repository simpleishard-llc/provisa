# Copyright (c) 2026 Kenneth Stott
# Canary: 86792e8a-55f0-4204-b543-18df9f125bea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin API of an OData source's form (REQ-2192): Detect, the small real requests per table
the admin runs from the form against the service its URI names (provisa/odata_source/detect.py).
Detect saves nothing."""

# Requirements: REQ-2192

from __future__ import annotations

from typing import Any

from provisa.core.secret_hosts import sending_to

import strawberry


@strawberry.input
class ODataSourceDetectInput:
    #: The source's URI: a service root, or an entity set or navigation path with its options.
    uri: str
    #: The source's auth as its mapping states it (provisa/odata_source/auth.py): none, bearer,
    #: basic, header or oauth2_client_credentials.
    auth_type: str = "none"
    username: str = ""
    # As the form holds them: a value, or a secret reference the operator typed.
    password: str = ""
    token: str = ""
    #: The header a ``header`` auth sends its token in.
    header: str = ""
    #: An ``oauth2_client_credentials`` auth's token endpoint, client id and secret.
    token_url: str = ""
    client_id: str = ""
    client_secret: str = ""
    #: The source's brand (provisa/odata_source/brands.py), empty for a plain OData source, and
    #: its client setting, sent as the brand's query parameter (SAP's sap-client).
    brand: str = ""
    sap_client: str = ""


@strawberry.type
class ODataSourceCheckType:
    capability: str
    #: The column a filter check is on; None for every other check.
    column: str | None
    passed: bool
    reason: str


@strawberry.type
class ODataTableCapabilityType:
    """The capability settings a table's checks give (``mapping["capabilities"]``)."""

    filterable: list[str]
    top: bool
    skip: bool


@strawberry.type
class ODataTableDetectionType:
    table: str
    checks: list[ODataSourceCheckType]
    capability: ODataTableCapabilityType
    #: Whether the table pages: by the service's next-page link, or by $top and $skip.
    paging: bool


@strawberry.type
class ODataSourceDetectionType:
    #: The service's OData version, as its $metadata states it.
    version: str
    tables: list[ODataTableDetectionType]


def auth_of(input: Any) -> dict | None:
    """The auth the form describes (an input with the auth fields of
    :class:`ODataSourceDetectInput`), in the mapping's shape; refused by name for an unknown
    type."""
    from provisa.odata_source.auth import AUTH_FIELDS

    if input.auth_type == "none":
        return None
    if input.auth_type not in AUTH_FIELDS:
        raise ValueError(f"the OData source's auth type {input.auth_type!r} is unknown")
    fields = AUTH_FIELDS[input.auth_type]
    return {"type": input.auth_type, **{f: getattr(input, f) for f in fields}}


async def read_auth(auth: dict | None, uri: str) -> dict | None:
    """``auth`` with its credential read now (a value, or the reference the form holds), for a call
    to ``uri``: there, and to the token endpoint a client secret is exchanged at."""
    from provisa.core.secrets_store import resolved_credential
    from provisa.odata_source.auth import AUTH_CREDENTIAL

    if auth is None:
        return None
    field = AUTH_CREDENTIAL[auth["type"]]
    with sending_to("odata", url=uri, auth=auth):  # REQ-2457
        return {**auth, field: await resolved_credential(auth[field])}


def params_of(brand: str, sap_client: str) -> tuple[tuple[str, str], ...]:
    """The query parameters the form's brand sends with its client setting; none for a plain
    OData source."""
    from provisa.odata_source.brands import brand_named, check_client

    if not brand:
        return ()
    named = brand_named(brand)
    return named.params(check_client(named, sap_client))


async def detect(input: ODataSourceDetectInput) -> ODataSourceDetectionType:
    """Every table the URI offers, checked with the credential the form holds (a reference read
    now)."""
    from provisa.core.secrets_store import resolved_credential
    from provisa.odata_source.detect import detect_uri

    from provisa.odata_source.brands import brand_named, branded_auth

    given = auth_of(input)
    # A brand's form sends the auth its brand takes (SAP's API key goes in its header).
    auth = await read_auth(
        branded_auth(brand_named(input.brand), given) if input.brand else given, input.uri
    )
    params = params_of(input.brand, input.sap_client)
    version, found = await detect_uri(await resolved_credential(input.uri), auth, params)
    return ODataSourceDetectionType(
        version=version,
        tables=[
            ODataTableDetectionType(
                table=t.table,
                checks=[
                    ODataSourceCheckType(
                        capability=c.capability, column=c.column, passed=c.passed, reason=c.reason
                    )
                    for c in t.checks
                ],
                capability=ODataTableCapabilityType(
                    filterable=sorted(t.capability.filterable),
                    top=t.capability.top,
                    skip=t.capability.skip,
                ),
                paging=t.paging,
            )
            for t in found
        ],
    )
