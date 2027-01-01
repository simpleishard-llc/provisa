# Copyright (c) 2026 Kenneth Stott
# Canary: 0f8a2c4d-1b3e-4f6a-8c9d-2e5f7a0b1c3d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Admin AI-models / vector-models / AI-endpoints / NL rate-limit REST endpoints.

Edits four config keys: ``ai_models`` (per-role model assignments,
:class:`AIModelsConfig`), ``vector_models`` (embedding-model registry, a list of
:class:`VectorModelConfig`), ``ai_endpoints`` (custom OpenAI/Anthropic-style endpoints, a list of
:class:`AiEndpointConfig`, REQ-1790), and ``nl.rate_limit`` (:class:`NlConfig`). It also reads and
stores each model's input and output limits (``ai_models.model_limits``, REQ-464,
:mod:`provisa.llm.limits`).

REQ-1349: these three are ORG-scoped. A write lands in the acting org's ``org_settings`` table,
layered over the deployment config, and takes effect on the next request — an org administrator
owns which LLM provider answers their org's NL queries. The surface is gated on the
``org_settings`` right, which org_admin holds in both tenancy modes; before REQ-1349 it had no
server-side gate at all and wrote the deployment config file directly.
"""

# Requirements: REQ-464, REQ-419, REQ-500, REQ-370, REQ-1349, REQ-1790

from fastapi import APIRouter, Request

from provisa.core.http_failure import describe_http_failure
from provisa.api.admin._platform_guard import require_org_settings
from provisa.api.errors import ApiError
from provisa.reference_library.structure_model import SETTING, SETTINGS_KEY, enabled

router = APIRouter()

_AI_MODEL_ROLES = (
    "table_description",
    "column_description",
    "relationship_inference",
    "sql_generation",
    "table_selection",
    "mcp_chat",  # REQ-1794: the right-hand chat assistant panel's model (provisa/api/mcp/chat.py)
    "glossary_term_finding",  # REQ-2179: Find terms (provisa/term_finding/model.py)
    # REQ-2389 (amended 2026-12-19): reading unstructured PDFs
    # (provisa/reference_library/structure_model.py)
    "library_pdf_structure",
)

# REQ-1349: org-scoped writes are read back per request, so no restart is involved. The note is
# kept in the payload because the UI renders it; it now states the actual behavior.
_RESTART_NOTE = "AI model settings apply to this org and take effect on the next query."


def _model_default(key: str):
    """The single source of truth for a model-role default — the AIModelsConfig field."""
    from provisa.core.models import AIModelsConfig

    return AIModelsConfig.model_fields[key].default


async def _effective_config() -> dict:
    """Deployment config with the acting org's overrides layered on (REQ-1349)."""
    from provisa.api.app import state
    from provisa.core.org_settings import resolve_org_config

    assert state.model_db is not None
    return await resolve_org_config(state.model_db)


@router.get("/admin/ai-models")
async def get_ai_models(request: Request):  # REQ-464, REQ-419, REQ-500, REQ-370, REQ-1349
    """Return the acting org's AI-model assignments, vector-model registry, and NL rate limit."""
    require_org_settings(request)
    from provisa.api.app import state
    from provisa.core.models import VectorModelConfig
    from provisa.core.org_secrets import (
        JEV_SECRET_KEY,
        LLM_VENDORS,
        read_org_api_keys,
        read_org_secret,
    )
    from provisa.core.secrets_providers import many_organisations

    assert state.model_db is not None
    cfg = await _effective_config()
    ai = cfg.get("ai_models", {}) or {}
    nl = cfg.get("nl", {}) or {}

    def _assignment(key: str):
        # str form returned as-is; dict (full {vendor, model, fallback}) form returned verbatim.
        val = ai.get(key, _model_default(key))
        return val if isinstance(val, str) else dict(val)

    # REQ-1395, REQ-1398: keys themselves are never echoed back — only whether each vendor has
    # one set. "jev" is not an aisuite vendor (no model assignment), so it is checked separately
    # and merged into the same map the UI already renders vendor keys from.
    configured = await read_org_api_keys(state.model_db)
    api_keys_set = {vendor: vendor in configured for vendor in sorted(LLM_VENDORS)}
    api_keys_set["jev"] = (await read_org_secret(state.model_db, JEV_SECRET_KEY)) is not None

    assignments = {k: _assignment(k) for k in _AI_MODEL_ROLES}
    return {
        "ai_models": assignments,
        "model_limits": _assigned_limits(assignments, cfg),  # REQ-464
        # Every field, the ones an entry leaves to the registration's default included.
        "vector_models": [
            VectorModelConfig(**vm).model_dump() for vm in cfg.get("vector_models") or []
        ],
        "ai_endpoints": list(cfg.get("ai_endpoints", []) or []),  # REQ-1790
        "nl": {"rate_limit": nl.get("rate_limit")},
        # REQ-2389 (amended 2026-12-19): whether the model named for library_pdf_structure reads
        # the structure of the PDFs the rules find none in.
        "library": {SETTING: enabled(cfg)},
        "api_keys_set": api_keys_set,
        # REQ-1395: whether a vendor with no key set is called with the deployment's own (an
        # install of one organization); on a server of many organizations it is not called.
        "deployment_keys": not many_organisations(),
        "restart_required_note": _RESTART_NOTE,
    }


def _assigned_limits(assignments: dict, cfg: dict) -> dict[str, dict[str, dict]]:
    """REQ-464: each assigned model's limits, by vendor and model id (provisa.llm.limits)."""
    from provisa.llm.limits import assignment, describe

    out: dict[str, dict[str, dict]] = {}
    for choice in assignments.values():
        named = assignment(choice)
        if named is not None:
            vendor, model = named
            out.setdefault(vendor, {})[model] = describe(vendor, model, cfg)
    return out


@router.get("/admin/ai-models/limits")
async def get_model_limits(request: Request, vendor: str, model: str):  # REQ-464
    """One vendor/model's limits, assigned or not: what the AI models page shows when a task is
    given a model it has not loaded the limits of."""
    require_org_settings(request)
    from provisa.llm.limits import describe

    return describe(vendor, model, await _effective_config())


def _limits_entry(vendor: str, model: str, entry) -> dict[str, int]:
    """A ``model_limits`` entry from the PUT body, checked: two whole numbers above zero."""
    values = {}
    for field in ("input_tokens", "output_tokens"):
        raw = entry.get(field) if isinstance(entry, dict) else None
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise ApiError(
                400,
                "ai_models.model_limits_invalid",
                f"model_limits {vendor}/{model}: {field} must be a whole number above zero",
            )
        values[field] = raw
    return values


def _check_batch_settings(vm: dict) -> None:  # REQ-2282
    """A ``vector_models`` entry's batch limits and requests at a time, where it names them: whole
    numbers above zero (a limit may be null, the provider's own)."""
    for field in ("batch_texts", "batch_tokens", "concurrent_requests"):
        if field not in vm or (vm[field] is None and field != "concurrent_requests"):
            continue
        value = vm[field]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ApiError(
                400,
                "ai_models.vector_model_batch_invalid",
                f"vector model {vm['id']}: {field} must be a whole number above zero",
                model=vm["id"],
                field=field,
            )


def _check_price(vm: dict) -> None:  # REQ-2282
    """A ``vector_models`` entry's price, where it names one: a number of USD at or above zero a
    million input tokens, or null (no price is set)."""
    value = vm.get("price_per_million_tokens")
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ApiError(
            400,
            "ai_models.vector_model_price_invalid",
            f"vector model {vm['id']}: price_per_million_tokens must be a number at or above zero",
            model=vm["id"],
        )


async def _run_model_listing(vendor: str, fetch) -> list[str]:
    """Run a list-models fetch, turning transport failures into the admin surface's own errors."""
    import httpx

    try:
        return await fetch()
    except httpx.HTTPStatusError as exc:
        raise ApiError(
            502,
            "ai_models.vendor_list_failed",
            f"{vendor} rejected the model listing: HTTP {exc.response.status_code}",
        ) from exc
    except httpx.HTTPError as exc:
        raise ApiError(
            502,
            "ai_models.vendor_unreachable",
            f"{vendor} model listing is unreachable: {describe_http_failure(exc)}",
        ) from exc


@router.get("/admin/ai-models/vendors/{vendor}/models")
async def get_vendor_models(
    request: Request, vendor: str
):  # REQ-1395, REQ-1398, REQ-1409, REQ-1790
    """The model names ``vendor`` currently serves, for the model picker.

    Read live from the vendor's own list-models API with the org's key, so a model released after
    this build shipped is selectable the day the vendor serves it. ``vendor`` may also name one of
    the org's custom ``ai_endpoints`` (REQ-1790), listed the same way against its own base_url.
    """
    require_org_settings(request)
    return {"vendor": vendor, "models": await models_of(vendor)}


async def models_of(vendor: str) -> list[str]:
    """The model names ``vendor``, or the acting org's custom endpoint of that id, serves now."""
    from provisa.api.app import state
    from provisa.core.org_secrets import (
        endpoint_address,
        endpoint_key,
        org_ai_key,
        read_org_api_keys,
    )
    from provisa.llm.vendor_models import (
        VENDOR_MODEL_APIS,
        fetch_endpoint_models,
        fetch_vendor_models,
    )

    assert state.model_db is not None

    if vendor in VENDOR_MODEL_APIS:
        # The key the vendor's calls are made with, so the picker lists exactly the models the
        # org's queries would reach; refused when there is none (REQ-1395, REQ-1398).
        api_key = await org_ai_key(state.model_db, vendor)
        return await _run_model_listing(vendor, lambda: fetch_vendor_models(vendor, api_key))

    cfg = await _effective_config()
    endpoints = {ep["id"]: ep for ep in (cfg.get("ai_endpoints", []) or [])}
    endpoint = endpoints.get(vendor)
    if endpoint is None or not endpoint.get("enabled", True):
        raise ApiError(
            400,
            "ai_models.vendor_has_no_model_api",
            f"'{vendor}' publishes no list-models API; enter the model name directly",
        )

    # The key and address the endpoint's calls are made with (REQ-1395, REQ-1557, REQ-1790).
    api_key = await endpoint_key(await read_org_api_keys(state.model_db), endpoint)
    style, base_url = endpoint["style"], endpoint_address(endpoint)
    return await _run_model_listing(vendor, lambda: fetch_endpoint_models(style, base_url, api_key))


async def providers_set_up() -> list[str]:
    """The providers the acting org can call a model of now (REQ-2479): the named vendors it has a
    key for, its enabled custom endpoints, and those its own model assignments name, each checked
    as the chat checks the one it calls."""
    from provisa.api.app import state
    from provisa.api.mcp.chat import vendor_usable
    from provisa.core.org_secrets import LLM_VENDORS, ai_key_or_none, read_org_api_keys
    from provisa.llm.limits import assignment

    assert state.model_db is not None
    cfg = await _effective_config()
    stored = await read_org_api_keys(state.model_db)
    ai = cfg.get("ai_models", {}) or {}
    chosen = [assignment(ai.get(k, _model_default(k))) for k in _AI_MODEL_ROLES]
    known = (
        {v for v in LLM_VENDORS if ai_key_or_none(stored, v) is not None}
        | {ep["id"] for ep in cfg.get("ai_endpoints", []) or [] if ep.get("enabled", True)}
        | {named[0] for named in chosen if named is not None}
    )
    return [v for v in sorted(known) if (await vendor_usable(state, v))[0]]


@router.put("/admin/ai-models")
async def set_ai_models(request: Request):  # REQ-464, REQ-419, REQ-500, REQ-370, REQ-1349
    """Persist the acting org's AI-model, vector-model, and NL rate-limit overrides.

    Writes only the org's DELTA against the deployment config: a blank/empty model string removes
    the org's override for that role, so the org falls back to the deployment's choice rather than
    to a value baked in here.
    """
    require_org_settings(request)
    from provisa.api.app import state
    from provisa.core.org_settings import read_org_overrides, write_org_overrides

    assert state.model_db is not None
    body = await request.json()
    overrides = await read_org_overrides(state.model_db)
    updates: dict = {}
    updated: list[str] = []

    ai = dict(overrides.get("ai_models") or {})
    if "ai_models" in body:
        for k, v in (body["ai_models"] or {}).items():
            if k not in _AI_MODEL_ROLES:
                continue
            # Blank/empty → drop the org override for this role (deployment config governs again).
            if isinstance(v, str) and not v.strip():
                ai.pop(k, None)
            else:
                ai[k] = v
            updated.append(f"ai_models.{k}")

    if "model_limits" in body:  # REQ-464
        # Per vendor and model: an entry sets the org's own limits, null clears them so the model
        # returns to its published figure (or the default pair). Models not named keep theirs.
        limits = {v: dict(m) for v, m in (ai.get("model_limits") or {}).items()}
        for vendor, models in (body["model_limits"] or {}).items():
            for model, entry in (models or {}).items():
                if entry is None:
                    limits.get(vendor, {}).pop(model, None)
                else:
                    limits.setdefault(vendor, {})[model] = _limits_entry(vendor, model, entry)
                updated.append(f"model_limits.{vendor}.{model}")
        limits = {v: m for v, m in limits.items() if m}
        if limits:
            ai["model_limits"] = limits
        else:
            ai.pop("model_limits", None)

    if "ai_models" in body or "model_limits" in body:
        # An empty delta means "override nothing" — store None so the row is deleted outright.
        updates["ai_models"] = ai or None

    if "vector_models" in body:
        # Full-list replace. Validate the required fields (REQ-500) before persisting.
        vms = body["vector_models"] or []
        for vm in vms:
            if not (vm.get("id") and vm.get("provider") and vm.get("dimensions")):
                raise ApiError(
                    400,
                    "ai_models.vector_model_fields_required",
                    "each vector_models entry requires id, provider, and dimensions",
                )
            _check_batch_settings(vm)
            _check_price(vm)
        updates["vector_models"] = vms or None
        updated.append("vector_models")

    if "ai_endpoints" in body:  # REQ-1790
        # Full-list replace, mirroring vector_models. Each entry needs a unique id, a style
        # (aisuite wire protocol to dispatch through), and the base_url to point that protocol
        # at — api_key_env is optional (a local/unauthenticated gateway needs none).
        endpoints = body["ai_endpoints"] or []
        seen_ids: set[str] = set()
        for ep in endpoints:
            ep_id = ep.get("id")
            style = ep.get("style")
            if not (ep_id and style and ep.get("base_url")):
                raise ApiError(
                    400,
                    "ai_models.ai_endpoint_fields_required",
                    "each ai_endpoints entry requires id, style, and base_url",
                )
            if style not in ("openai", "anthropic"):
                raise ApiError(
                    400,
                    "ai_models.ai_endpoint_bad_style",
                    f"ai_endpoints '{ep_id}': style must be 'openai' or 'anthropic'",
                )
            if ep_id in seen_ids:
                raise ApiError(
                    400,
                    "ai_models.ai_endpoint_duplicate_id",
                    f"ai_endpoints id '{ep_id}' is used more than once",
                )
            seen_ids.add(ep_id)
        updates["ai_endpoints"] = endpoints or None
        updated.append("ai_endpoints")

    if "library" in body:  # REQ-2389 (amended 2026-12-19)
        on = (body["library"] or {}).get(SETTING)
        if not isinstance(on, bool):
            raise ApiError(
                400,
                "ai_models.library_setting_invalid",
                f"library.{SETTING} is true or false",
            )
        library = dict(overrides.get(SETTINGS_KEY) or {})
        library[SETTING] = on
        updates[SETTINGS_KEY] = library
        updated.append(f"library.{SETTING}")

    if "nl" in body and "rate_limit" in body["nl"]:
        nl = dict(overrides.get("nl") or {})
        rl = body["nl"]["rate_limit"]
        if rl in (None, ""):
            nl.pop("rate_limit", None)
        else:
            nl["rate_limit"] = int(rl)
        updates["nl"] = nl or None
        updated.append("nl.rate_limit")

    identity = getattr(request.state, "identity", None)
    updated_by = getattr(identity, "user_id", "anonymous")

    await write_org_overrides(state.model_db, updates, updated_by=updated_by)

    # REQ-1395, REQ-1398: the org's own per-vendor API keys — secrets, not config overrides, so
    # they go through org_secrets (encrypted at rest) rather than write_org_overrides. A
    # blank/empty string clears a vendor's key, reverting that vendor's LLM calls to the
    # deployment's env-var credential (where one exists).
    if "api_keys" in body:
        from provisa.core.org_secrets import JEV_SECRET_KEY, LLM_VENDORS, write_org_secret

        for vendor, raw_key in (body["api_keys"] or {}).items():
            if vendor not in LLM_VENDORS and vendor != "jev":
                continue
            secret_key = JEV_SECRET_KEY if vendor == "jev" else f"{vendor}_api_key"
            await write_org_secret(
                state.model_db,
                secret_key,
                raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None,
                updated_by=updated_by,
            )
            updated.append(f"api_keys.{vendor}")

    return {"success": True, "updated": updated, "restart_required": False}
