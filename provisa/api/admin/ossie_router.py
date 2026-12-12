# Copyright (c) 2026 Kenneth Stott
# Canary: 02f9efb2-cd7e-420c-8af4-4c631c050003
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Apache Ossie interchange REST endpoints (REQ-1316, REQ-1321)."""

# Requirements: REQ-1316, REQ-1321

from dataclasses import asdict

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from provisa.api.admin._platform_guard import require_org_settings

router = APIRouter()


@router.get("/admin/ossie")
async def download_ossie(request: Request):  # REQ-1321
    """THE canonical live Ossie endpoint: the semantic model derived from live state on
    every read — no caching, no regeneration step."""
    require_org_settings(request)
    from provisa.api.admin.config_export import build_live_config
    from provisa.core.models import STORED_MODEL, ProvisaConfig
    from provisa.api.errors import ApiError
    from provisa.ossie.convert import OssieExportRefused, ossie_yaml

    config = ProvisaConfig.model_validate(await build_live_config(), context={STORED_MODEL: True})
    try:
        content = ossie_yaml(config)
    except OssieExportRefused as refused:
        raise ApiError(422, "ossie.export_refused", str(refused)) from None
    return Response(
        content=content,
        media_type="text/yaml",
        headers={"Content-Disposition": "attachment; filename=provisa.ossie.yaml"},
    )


@router.get("/admin/dbt/sources")
async def download_dbt_sources(request: Request, role: str):  # REQ-1967
    """The governed catalog as a dbt sources file, as ``role`` is served it: derived from live
    state on every read. ``role`` is one the caller holds, or any role for the holder of the
    right that administers what roles are served."""
    require_org_settings(request)
    from datetime import UTC, datetime

    from provisa.api.admin.capabilities import require_inspectable_role_request
    from provisa.api.admin.config_export import build_live_config
    from provisa.api.errors import ApiError
    from provisa.core.models import STORED_MODEL, ProvisaConfig
    from provisa.dbt.sources import FILENAME, UnknownRole, dbt_sources_yaml, role_ids

    # REQ-1620: "Role: All" names the selected set; each of its roles is one the caller may inspect.
    for member in role_ids(role):
        require_inspectable_role_request(request, member)
    config = ProvisaConfig.model_validate(await build_live_config(), context={STORED_MODEL: True})
    try:
        content = dbt_sources_yaml(
            config, role, derived_at=datetime.now(UTC).isoformat(timespec="seconds")
        )
    except UnknownRole as unknown:
        raise ApiError(404, "dbt_sources.unknown_role", str(unknown), role=role) from None
    return Response(
        content=content,
        media_type="text/yaml",
        headers={"Content-Disposition": f"attachment; filename={FILENAME}"},
    )


@router.post("/admin/ossie/import")
async def import_ossie(request: Request):  # REQ-1316
    """Parse a posted Ossie document (YAML or JSON) into registration PROPOSALS. Nothing
    is registered here — imported definitions never bypass registration review; the UI
    review screen applies proposals via the existing registration mutations."""
    require_org_settings(request)
    from provisa.ossie.convert import parse_ossie_model

    body = (await request.body()).decode("utf-8")
    try:
        doc = yaml.safe_load(body)  # YAML superset: parses JSON bodies too
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML/JSON: {e}") from e
    try:
        proposals = parse_ossie_model(doc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return asdict(proposals)
