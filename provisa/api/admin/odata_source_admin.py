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

import strawberry


@strawberry.input
class ODataSourceDetectInput:
    #: The source's URI: a service root, or an entity set or navigation path with its options.
    uri: str
    #: The source's auth as its mapping states it (code_source.py): none, bearer, basic or header.
    auth_type: str = "none"
    username: str = ""
    # As the form holds them: a value, or a secret reference the operator typed.
    password: str = ""
    token: str = ""
    #: The header a ``header`` auth sends its token in.
    header: str = ""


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


def auth_of(input: ODataSourceDetectInput) -> dict | None:
    """The auth the form describes, in the mapping's shape; refused by name for an unknown type."""
    if input.auth_type == "none":
        return None
    if input.auth_type == "bearer":
        return {"type": "bearer", "token": input.token}
    if input.auth_type == "basic":
        return {"type": "basic", "username": input.username, "password": input.password}
    if input.auth_type == "header":
        return {"type": "header", "header": input.header, "token": input.token}
    raise ValueError(f"the OData source's auth type {input.auth_type!r} is unknown")


async def detect(input: ODataSourceDetectInput) -> ODataSourceDetectionType:
    """Every table the URI offers, checked with the credential the form holds (a reference read
    now)."""
    from provisa.core.secrets_store import resolved_credential
    from provisa.graphql_remote.discovered import AUTH_CREDENTIAL
    from provisa.odata_source.detect import detect_uri

    auth = auth_of(input)
    field = None if auth is None else AUTH_CREDENTIAL[auth["type"]]
    if auth is not None and field is not None:
        auth = {**auth, field: await resolved_credential(auth[field])}
    version, found = await detect_uri(await resolved_credential(input.uri), auth)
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
