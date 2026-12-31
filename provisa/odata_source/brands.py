# Copyright (c) 2026 Kenneth Stott
# Canary: efa8b67b-cf53-4824-b7f1-0ce1cb924dfc
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Branded sources carried by the OData source (REQ-2192, amended 2026-11-01, 2026-11-10 and
2026-11-30; REQ-1923).

A brand is a named system whose API is OData -- SAP is the first. As the remote GraphQL source's
brands (provisa/graphql_remote/brands.py), it adds to the generic OData source only what is
particular to that system, declared, never inferred; everything else -- the URI interpreter, the
reads with filters and paging, the capability settings, Detect, the relationship candidates -- is
the generic source's.

What a brand declares:

- ``csrf``: a write fetches a CSRF token first, always (provisa/odata_source/writer.py).
- ``client_param``: the query parameter a source's ``client`` setting is sent as, on every
  request, and the form the setting takes (SAP: ``sap-client``, three digits). A source that sets
  none is served by the system's default client.
- ``writes_when_silent``: what an entity set's silent ``sap:creatable``, ``sap:updatable`` or
  ``sap:deletable`` means for the write settings' starting values (SAP: yes, its documented
  default). A plain OData source starts with every write off.
- ``auth_types``: the auth kinds it takes (provisa/odata_source/auth.py), and ``api_key_header``,
  the header a ``header`` auth sends its key in (SAP's Business Accelerator Hub: ``APIKey``).
- ``catalog_path``: where, under the system's address, its catalog service lists the system's
  services (SAP Gateway's ``/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection``), so the
  steward picks a service from a list (:func:`catalog_services`).

A branded source is an ``odata`` source whose hints record its brand (``federation_hints.brand``),
shown as the brand. The preset (:func:`apply_preset`) keeps the brand in its mapping too, where the
save writes the source's code from, and checks the brand's settings by name.
"""

# Requirements: REQ-2192, REQ-1923
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from provisa.odata_source.auth import OAUTH

#: Where a source row records its brand (``sources.federation_hints``), as every brand does.
BRAND_HINT = "brand"
#: The mapping keys a branded source keeps beside the generic source's.
MAPPING_BRAND = "brand"
MAPPING_CLIENT = "sap_client"
MAPPING_SYSTEM = "system_url"


class BrandRefused(ValueError):
    """A branded source's settings the brand does not take, by name."""


@dataclass(frozen=True)
class ODataBrand:
    id: str  # the value the source picker sends and the source row records
    label: str  # what the user sees
    csrf: bool
    client_param: str
    client_pattern: str
    writes_when_silent: bool
    auth_types: tuple[str, ...]
    api_key_header: str
    catalog_path: str

    def params(self, client: str | None) -> tuple[tuple[str, str], ...]:
        """The query parameters every request of a source with ``client`` carries."""
        return () if client is None else ((self.client_param, client),)


BRANDS: dict[str, ODataBrand] = {
    "sap": ODataBrand(
        id="sap",
        label="SAP",
        csrf=True,
        client_param="sap-client",
        client_pattern=r"\d{3}",
        writes_when_silent=True,
        auth_types=("basic", OAUTH, "header"),
        api_key_header="APIKey",
        catalog_path="/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection",
    ),
}


def brand_named(name: str) -> ODataBrand:
    """The brand ``name``; refused by name when no OData brand is so named."""
    if name not in BRANDS:
        raise BrandRefused(f"{name!r} is no OData brand ({', '.join(sorted(BRANDS))})")
    return BRANDS[name]


def brand_of(mapping: dict) -> ODataBrand | None:
    """The brand a saved source's mapping keeps; None for a plain OData source."""
    name = mapping.get(MAPPING_BRAND)
    return None if name is None else brand_named(name)


def check_client(brand: ODataBrand, client: Any) -> str | None:
    """A source's client setting as the brand takes it; None when the source sets none."""
    if client is None or client == "":
        return None
    if not isinstance(client, str) or not re.fullmatch(brand.client_pattern, client):
        raise BrandRefused(
            f"{brand.label}: sap_client {client!r} is not of the form {brand.client_pattern}"
        )
    return client


def branded_auth(brand: ODataBrand, auth: dict | None) -> dict:
    """``auth`` as the brand takes it: refused by name when it is a kind the brand does not take;
    a ``header`` auth sends its key in the header the brand declares (SAP: ``APIKey``)."""
    kind = None if auth is None else auth.get("type")
    if auth is None or kind not in brand.auth_types:
        raise BrandRefused(
            f"{brand.label}: its auth is {', '.join(brand.auth_types)}, not {kind or 'none'}"
        )
    if kind == "header":
        return {**auth, "header": brand.api_key_header}
    return auth


def apply_preset(source_type: str, hints: dict, mapping: dict) -> bool:
    """Make ``mapping`` (in place) the branded source its hints name: the brand kept in it, its
    client checked and its auth made the brand's (:func:`branded_auth`), each refused by name. False, and ``mapping`` untouched, for a source that names no
    OData brand. A mapping naming a brand its hints do not is refused by name."""
    name = hints.get(BRAND_HINT)
    if source_type != "odata" or name not in BRANDS:
        if MAPPING_BRAND in mapping:
            raise BrandRefused(
                f"the source keeps the brand {mapping[MAPPING_BRAND]!r} its hints do not name"
            )
        return False
    brand = BRANDS[name]
    check_client(brand, mapping.get(MAPPING_CLIENT))
    mapping["auth"] = branded_auth(brand, mapping.get("auth"))
    mapping[MAPPING_BRAND] = brand.id
    return True


# -- the catalog service ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Service:
    """One service the catalog lists: its id, technical name and version, title, description,
    and its service root."""

    id: str
    name: str
    version: int
    title: str
    description: str
    url: str


async def catalog_services(
    brand: ODataBrand, system_url: str, headers: dict, client: str | None, max_pages: int
) -> list[Service]:
    """Every service the system's catalog lists, page by page (its ``d.__next``), at most
    ``max_pages`` pages: refused by name past them, never cut. ``headers`` present the credential.
    Fails with the catalog's own error."""
    import httpx

    from provisa.odata_source.reader import ODataError, _page, with_params
    from provisa.security.next_address import headers_for, withheld

    params = brand.params(client)
    url = with_params(f"{system_url.rstrip('/')}{brand.catalog_path}?$format=json", params)
    out: list[Service] = []
    pages = 0
    asked = {"Accept": "application/json", "MaxDataServiceVersion": "2.0", **headers}
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
        while True:
            if pages == max_pages:
                raise ODataError(
                    f"{brand.label}: the catalog lists more than {max_pages} pages of services"
                )
            resp = await http.get(url, headers=headers_for(system_url, url, asked))
            pages += 1
            if resp.status_code >= 400:
                try:
                    message = resp.json()["error"]["message"]
                    message = message["value"] if isinstance(message, dict) else message
                except (ValueError, KeyError, TypeError):
                    message = resp.text
                kept = withheld(system_url, url, headers, resp.status_code)
                raise ODataError(
                    f"{brand.label}: the catalog service answered {resp.status_code}: {message}"
                    + (f"; {kept}" if kept else "")
                )
            page, next_link = _page(resp.json(), True, "ServiceCollection")
            out.extend(
                Service(
                    id=e["ID"],
                    name=e["TechnicalServiceName"],
                    version=int(e["TechnicalServiceVersion"]),
                    title=e["Title"],
                    description=e["Description"],
                    url=e["ServiceUrl"].rstrip("/"),
                )
                for e in page
            )
            if not next_link:
                return out
            url = with_params(next_link, params)
