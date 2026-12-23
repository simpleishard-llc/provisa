# Copyright (c) 2026 Kenneth Stott
# Canary: e1a1d5fc-5ad8-456c-be9e-9e3ee583edd4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source is not saved with a secret that was entered for another host, until the user confirms
it (REQ-2457 rule 4, ``provisa.core.secret_hosts``).

The refusal carries the secret's name and both hosts. The browser draws the question from them and
sends the save again with what the user agreed to in :data:`CONFIRMED_HEADER`. The header is the
browser's to set: no tool of Polly's sends one, so the model cannot give the confirmation.
"""

# Requirements: REQ-2457

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from provisa.api.admin._connection_failure import carries_credential
from provisa.api.admin.types import MutationResult
from provisa.api.errors import ApiError
from provisa.core.secret_hosts import (
    OtherHost,
    destinations,
    names_in,
    service_of,
    used_elsewhere,
)

if TYPE_CHECKING:
    from provisa.core.database import Database

#: What the user agreed to: a percent-encoded JSON list of [secret name, host] pairs.
CONFIRMED_HEADER = "x-provisa-secret-hosts-confirmed"
CODE = "secrets.other_host"


def _confirmed(request: Any) -> set[tuple[str, str]]:
    written = None if request is None else request.headers.get(CONFIRMED_HEADER)
    if not written:
        return set()
    try:
        return {(str(name), str(host)) for name, host in json.loads(unquote(written))}
    except (ValueError, TypeError) as malformed:
        raise ApiError(
            400,
            "secrets.confirmation_malformed",
            f"{CONFIRMED_HEADER} is not a JSON list of [secret name, host] pairs",
        ) from malformed


def _said(uses: list[OtherHost]) -> str:
    return " ".join(
        f"{u.reference} was saved for {', '.join(u.saved_for)}; this source would send it "
        f"to {', '.join(u.used_for)}."
        for u in uses
    ) + (
        " Nothing was saved, because the user has not confirmed it. Saving the source with "
        "createSource, updateSource or its own admin route asks them in the browser."
    )


async def _uses(
    request: Any,
    service: str,
    settings: Mapping[str, Any],
    stored: set[tuple[str, str]],
    vault: "tuple[Database, str] | None" = None,
) -> list[OtherHost]:
    """``vault``: the control plane and the organization whose secrets these are, for a route that
    names its organization; the request's own when it is None."""
    if not names_in(settings):
        return []
    from provisa.core.secrets_store import request_org

    admin_db, org_id = request_org() if vault is None else vault
    uses = await used_elsewhere(admin_db, org_id, service, settings, agreed=stored)
    if not uses:
        return []
    return await used_elsewhere(
        admin_db, org_id, service, settings, agreed=_confirmed(request) | stored
    )


def _input_settings(input: Any) -> dict[str, Any]:
    from provisa.api.admin._row_mappers import _parse_mapping_json

    return {
        "host": input.host,
        "database": input.database,
        "username": input.username,
        "password": input.password,
        "path": input.path,
        "download_from": input.download_from,
        "mapping": _parse_mapping_json(input.mapping_json),
        # As written: the mapper a save uses turns a nested value into its text.
        "federation_hints": json.loads(input.federation_hints_json or "{}"),
        "cdc": None if input.cdc is None else vars(input.cdc),
    }


def _row_uses(row: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The (secret, host) uses a stored source has: saving it again is no new use of them."""
    settings = {
        "password": row["password_ref"],
        **{
            name: row[name]
            for name in (
                "host",
                "base_url",
                "database",
                "username",
                "path",
                "download_from",
                "mapping",
                "federation_hints",
                "brand_setup",
                "cdc",
            )
        },
    }
    going_to = destinations(service_of(row["type"], row["federation_hints"]), settings)
    return {(name, host) for name in names_in(settings) for host in going_to}


def input_carries_credential(input: Any) -> bool:
    """Whether a source as given holds a credential, or a reference to one, anywhere."""
    settings = _input_settings(input)
    # The AskAmerica API key is given as the user name.
    key = input.type == "govdata" and bool(input.username)
    return key or carries_credential(settings)


async def source_refusal(
    info: Any, input: Any, *, stored: Mapping[str, Any] | None = None
) -> MutationResult | None:
    """The refusal of a createSource or updateSource whose secrets were saved for other hosts, or
    None. Asked before anything connects with them. ``stored``: the row an update replaces."""
    settings = _input_settings(input)
    if not names_in(settings):
        return None
    uses = await _uses(
        info.context["request"],
        service_of(input.type, settings["federation_hints"]),
        settings,
        set() if stored is None else _row_uses(stored),
    )
    if not uses:
        return None
    return MutationResult(
        success=False,
        message=_said(uses),
        code=CODE,
        params={"source": input.id, "uses": [u.as_dict() for u in uses]},
    )


def brand_addresses(brand_id: str | None, setup: Mapping[str, str]) -> dict[str, str]:
    """Where a brand reached through a REST route sends its credential, by what its setup says.
    Raises ``SetupInvalid`` naming the setup value that is missing or malformed."""
    from provisa.graphql_remote.brands import BRANDS as GRAPHQL
    from provisa.openapi.brands import BRANDS as OPENAPI

    if brand_id in GRAPHQL:
        brand = GRAPHQL[brand_id]
        return {"url": brand.endpoint(brand.setup(dict(setup)))}
    api = OPENAPI[str(brand_id)]
    values = api.setup(dict(setup))
    found = {"token_url": api.token_url.format(**values)}
    if not api.ships_spec:
        found["spec_url"] = api.source_spec_path(values)
    if not api.address_from_spec:
        found["base_url"] = api.base_url(values)
    if api.verify_at:
        found["verify_url"] = api.verify_at.format(**values)
    return found


async def require_saved_for(
    request: Any,
    service: str,
    body: Mapping[str, Any],
    vault: "tuple[Database, str] | None" = None,
) -> None:
    """The same refusal for a REST route that registers a source or connects with its settings, as
    a 409."""
    uses = await _uses(request, service, body, set(), vault)
    if uses:
        raise ApiError(409, CODE, _said(uses), None, uses=[u.as_dict() for u in uses])
