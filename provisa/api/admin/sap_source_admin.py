# Copyright (c) 2026 Kenneth Stott
# Canary: 775a821d-aa52-4302-a1e0-d3edd5353e71
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin API of the SAP source's form (REQ-2192, amended 2026-11-30; REQ-1923): the services
the system's catalog service lists, so the steward picks the service the source reads from a
list (provisa/odata_source/brands.py). It saves nothing."""

# Requirements: REQ-2192, REQ-1923

from __future__ import annotations

import strawberry

#: The most catalog pages one listing follows: refused by name past them, never cut.
CATALOG_MAX_PAGES = 100


@strawberry.input
class SapServicesInput:
    #: The system's address: where its Gateway serves /sap/opu/odata (the sandbox's
    #: https://sandbox.api.sap.com/s4hanacloud).
    system_url: str
    #: The client setting, sent as sap-client; empty for the system's default client.
    sap_client: str = ""
    #: The auth the SAP brand takes (provisa/odata_source/auth.py): basic, header (the API key)
    #: or oauth2_client_credentials, each field as the form holds it -- a value, or a secret
    #: reference the operator typed.
    auth_type: str = "basic"
    username: str = ""
    password: str = ""
    token: str = ""
    header: str = ""
    token_url: str = ""
    client_id: str = ""
    client_secret: str = ""


@strawberry.type
class SapServiceType:
    id: str
    #: The technical service name (API_SALES_ORDER_SRV) and its version.
    name: str
    version: int
    title: str
    description: str
    #: The service root: the source's URI when the steward picks it.
    url: str


async def list_services(input: SapServicesInput) -> list[SapServiceType]:
    """Every service the system's catalog lists, asked with the form's credential and client."""
    from provisa.api.admin.odata_source_admin import auth_of, read_auth
    from provisa.odata_source.auth import auth_headers
    from provisa.odata_source.brands import BRANDS, branded_auth, catalog_services, check_client

    brand = BRANDS["sap"]
    auth = branded_auth(brand, auth_of(input))
    client = check_client(brand, input.sap_client)
    found = await catalog_services(
        brand,
        input.system_url,
        auth_headers(await read_auth(auth, input.system_url)),
        client,
        CATALOG_MAX_PAGES,
    )
    return [
        SapServiceType(
            id=s.id,
            name=s.name,
            version=s.version,
            title=s.title,
            description=s.description,
            url=s.url,
        )
        for s in found
    ]
