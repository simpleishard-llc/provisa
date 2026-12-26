# Copyright (c) 2026 Kenneth Stott
# Canary: d4ca97eb-dab5-486b-b206-3973bb0af292
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Sources registered, changed and removed as system commands (REQ-1008, amended 2026-12-02).

``CALL provisa.register_source(source_id, type, settings, secrets)``,
``provisa.update_source(source_id, settings, secrets)`` and ``provisa.remove_source(source_id)``
are model edits, not DDL. Each is a built-in (core/system_commands.yaml) called on every protocol
through the one command invocation, which admits the caller by the command's grant first. Inside,
the caller is asked source_registration, the right the Sources page asks, and the change is the
admin mutation the page sends (``createSource``, ``updateSource``, ``deleteSource``), run as the
caller (:func:`provisa.api.data_change_commands.caller_request`). So every validation and schema
build check the page's save runs runs here, and a change it would refuse is refused by name before
anything is stored.

The arguments map onto ``SourceInput``, the input those mutations take:

- ``settings``: a JSON object of ``SourceInput`` fields by their GraphQL names, as the page sends
  them (``host``, ``port``, ``database``, ``username``, ``path``, ``description``,
  ``allowedDomains``, ``cacheTtl``, ...). ``mappingJson`` and ``federationHintsJson`` are JSON
  objects; on an update each of their keys replaces the stored one, and a key given null is
  removed. ``id``, ``type`` and ``cdc`` are not settings: the id and type are arguments, and a
  source's CDC transport is set on the Sources page.
- ``secrets``: a JSON object giving, for each secret field of the type (its descriptor's secret
  fields, api/admin/source_types.py), the reference the caller writes to it: ``${secret:NAME}``
  (an organization secret) or ``${env:NAME}``. Each is checked to be exactly one reference
  (:func:`provisa.core.secret_references.one_reference`) and stored as typed, where the type's
  descriptor places it; product code never builds one from a bare name. A secret field given in
  ``settings`` is refused by name: a credential is given only as a secret reference.

An update starts from the source as stored, as the page's form does, and changes only what the
call names. Each answers one row: id, type, status (registered, updated or removed), and the
build's own message and code.
"""

# Requirements: REQ-1008, REQ-012, REQ-1695, REQ-2114

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any, cast

from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError

#: The form a secret field's reference takes, as the refusals show it.
_REFERENCE_FORM = '"${secret:NAME}"'

#: The admin input's JSON-object fields, given in settings as objects.
_JSON_OBJECT_FIELDS = ("mapping_json", "federation_hints_json")

#: The input fields a call never gives in settings, and why.
_NOT_SETTINGS = {
    "id": "the source id is the source_id argument",
    "type": "the type is the type argument; an update keeps the stored one",
    "cdc": "a source's CDC transport is set on the Sources page",
}

#: Where a descriptor field given in the admin input sits: the input itself, or a key of one of
#: its JSON objects.
_AT = {"input": None, "mappingJson": "mapping_json", "federationHintsJson": "federation_hints_json"}


def _graphql_name(python_name: str) -> str:
    """A ``SourceInput`` field's name in the admin GraphQL schema, as strawberry names it."""
    from strawberry.utils.str_converters import to_camel_case

    return to_camel_case(python_name)


def _input_fields() -> dict[str, str]:
    """``SourceInput``'s fields, GraphQL name to Python name."""
    from provisa.api.admin.types import SourceInput

    return {_graphql_name(f.name): f.name for f in dataclasses.fields(SourceInput)}


def _refused(code: str, message: str, **params: Any) -> ApiError:
    return ApiError(400, code, message, **params)


def _json_object(argument: str, text: Any) -> dict[str, Any]:
    """The JSON object an argument holds; null is the empty object."""
    if text is None:
        return {}
    try:
        value = json.loads(str(text))
    except json.JSONDecodeError as exc:
        raise _refused(
            "commands.source_argument_not_json",
            f"{argument} is not JSON: {exc.msg}",
            argument=argument,
        ) from None
    if not isinstance(value, dict):
        raise _refused(
            "commands.source_argument_not_object",
            f"{argument} must be a JSON object, not {type(value).__name__}",
            argument=argument,
        )
    return value


def _descriptor(source_type: str, brand: str | None = None) -> Any:
    """The type's descriptor, refused by name when the product offers no such type or registers
    it through a route other than the admin mutation."""
    from provisa.api.admin.source_types import source_type as descriptor_of

    try:
        d = descriptor_of(brand or source_type)
    except KeyError as exc:
        raise _refused("commands.source_type_unknown", str(exc.args[0]), type=source_type) from None
    if d.create.via != "admin_mutation":
        where = d.create.path or d.create.link
        raise _refused(
            "commands.source_type_not_by_command",
            f"a {d.name} source is registered through {where}, not createSource: register it "
            "on the Sources page",
            type=d.name,
            route=where,
        )
    return d


def _secret_fields(d: Any) -> dict[tuple[str | None, str], Any]:
    """The type's secret fields, by where each sits in the admin input and its name."""
    return {(_AT[f.at], f.name): f for f in d.fields if f.secret}


def _refuse_literal_secrets(d: Any, settings: dict[str, Any]) -> None:
    """A secret field of the type named in ``settings`` is refused by name, whatever its value:
    a credential is given only as a secret reference, in ``secrets``."""
    for at, name in _secret_fields(d):
        if at is None:
            given = name in settings
        else:
            given = name in (settings.get(_graphql_name(at)) or {})
        if given:
            raise _refused(
                "commands.source_literal_secret",
                f"{name} is a secret of a {d.name} source: give a reference to it in secrets "
                f'({{"{name}": {_REFERENCE_FORM}}}), never its value',
                field=name,
                type=d.name,
            )


def _placed_secrets(d: Any, secrets: dict[str, Any]) -> dict[tuple[str | None, str], str]:
    """Each secret field's reference, as the caller typed it, where the type's descriptor places
    it."""
    from provisa.core.secret_references import one_reference

    fields = _secret_fields(d)
    by_name = {name: at for (at, name) in fields}
    placed: dict[tuple[str | None, str], str] = {}
    for name, reference in secrets.items():
        if name not in by_name:
            raise _refused(
                "commands.source_not_a_secret_field",
                f"{name!r} is not a secret field of a {d.name} source; its secret fields are "
                f"{sorted(by_name) or 'none'}",
                field=name,
                type=d.name,
            )
        if not isinstance(reference, str):
            raise _refused(
                "commands.source_secret_not_a_reference",
                f"secrets.{name} is a secret reference, a text such as {_REFERENCE_FORM}",
                field=name,
            )
        try:
            placed[(by_name[name], name)] = one_reference(reference)
        except ValueError as exc:
            raise _refused(
                "commands.source_secret_not_a_reference", f"secrets.{name} is {exc}", field=name
            ) from None
    return placed


def _apply(
    values: dict[str, Any], settings: dict[str, Any], placed: dict[tuple[str | None, str], str]
) -> dict[str, Any]:
    """``values`` (input fields by Python name) with ``settings`` and the placed secrets over
    them. A JSON object setting merges key by key into the one held; a null key removes it."""
    fields = _input_fields()
    out = dict(values)
    for key, value in settings.items():
        if key in _NOT_SETTINGS or fields.get(key) in _NOT_SETTINGS:
            raise _refused(
                "commands.source_not_a_setting",
                f"{key} is not a setting: {_NOT_SETTINGS[fields.get(key, key)]}",
                setting=key,
            )
        if key not in fields:
            raise _refused(
                "commands.source_unknown_setting",
                f"{key!r} is not a source setting; the settings are "
                f"{sorted(k for k, v in fields.items() if v not in _NOT_SETTINGS)}",
                setting=key,
            )
        python = fields[key]
        if python in _JSON_OBJECT_FIELDS:
            if not isinstance(value, dict):
                raise _refused(
                    "commands.source_argument_not_object",
                    f"settings.{key} must be a JSON object",
                    argument=f"settings.{key}",
                )
            held = dict(out.get(python) or {})
            held.update(value)
            out[python] = {k: v for k, v in held.items() if v is not None}
        else:
            out[python] = value
    for (at, name), reference in placed.items():
        if at is None:
            out[name] = reference
        else:
            out[at] = {**(out.get(at) or {}), name: reference}
    return out


def _input(values: dict[str, Any]) -> Any:
    """The admin ``SourceInput`` of ``values``, its JSON objects as the JSON text it takes."""
    from provisa.api.admin.types import SourceInput

    given = dict(values)
    for name in _JSON_OBJECT_FIELDS:
        if name in given:
            given[name] = json.dumps(given[name]) if given[name] else None
    try:
        return SourceInput(**given)
    except TypeError as exc:
        raise _refused("commands.source_settings_refused", str(exc)) from None


def _stored_values(row: dict) -> dict[str, Any]:
    """A stored source as the admin input the page's form fills from it. The region and the
    allowed domains change through their own mutations and are left as stored."""
    import strawberry

    from provisa.api.admin.types import SourceCdcConfigInput

    cdc = row.get("cdc")
    if isinstance(cdc, str):
        cdc = json.loads(cdc)
    cdc_fields = {f.name for f in dataclasses.fields(SourceCdcConfigInput)}
    return {
        "id": row["id"],
        "type": row["type"],
        "host": row["host"],
        "port": row["port"],
        "database": row["database"],
        "username": row["username"],
        "password": row["password_ref"],
        "path": row["path"],
        "description": row["description"],
        "allowed_domains": None,
        "mapping_json": dict(row["mapping"] or {}),
        "federation_hints_json": dict(row["federation_hints"] or {}),
        "change_signal": row["change_signal"],
        "load_protected": row["load_protected"],
        "off_peak_window": row["off_peak_window"],
        "off_peak_tz": row["off_peak_tz"],
        "cache_enabled": row["cache_enabled"],
        "cache_ttl": row["cache_ttl"],
        "replicate": row["replicate"],
        "gql_naming_convention": strawberry.UNSET,
        "max_live_concurrency": row["max_live_concurrency"],
        "sentinel_path": row["sentinel_path"],
        "download_from": row["download_from"],
        "freshness_gate": row["freshness_gate"],
        "cdc": (
            None
            if not cdc
            else SourceCdcConfigInput(**{k: v for k, v in cdc.items() if k in cdc_fields})
        ),
    }


async def _stored(source_id: str) -> dict | None:
    from provisa.api.admin._table_ops import _get_pool
    from provisa.core.repositories import source as source_repo

    async with (await _get_pool()).acquire() as conn:
        return await source_repo.get(cast(Any, conn), source_id)


def _answered(result: Any, source_id: str, source_type: str, status: str) -> list[dict]:
    """The mutation's result as the command's row; a refusal is refused by name, with the
    build's own message and code."""
    if not result.success:
        raise ApiError(
            409,
            "commands.source_change_refused",
            result.message,
            source=source_id,
            reason_code=result.code,
            reason=result.params,
        )
    return [
        {
            "id": source_id,
            "type": source_type,
            "status": status,
            "message": client_text(result.message),
            "code": result.code,
        }
    ]


async def _caller(state: Any, role: str) -> tuple[Any, Any]:
    """The caller's request, asked source_registration as the Sources page is, and the admin
    resolver ``info`` that carries it."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request

    request = await caller_request(state, role)
    require_capability_request(request, "source_registration")
    return request, SimpleNamespace(context={"request": request})


def _not_found(source_id: str) -> ApiError:
    return ApiError(
        404,
        "schema.source_not_found",
        f"Source {source_id!r} not found",
        source=source_id,
    )


async def register_source(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.register_source(source_id, type, settings, secrets)``: the admin
    ``createSource``, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    source_id, source_type = str(args["source_id"]), str(args["type"])
    d = _descriptor(source_type)
    settings = _json_object("settings", args["settings"])
    _refuse_literal_secrets(d, settings)
    placed = _placed_secrets(d, _json_object("secrets", args["secrets"]))
    fixed = {(_AT[f.at], f.name): f.value for f in d.fields if f.value is not None}
    values = _apply({"id": source_id, "type": d.backend_type}, settings, {})
    for (at, name), value in fixed.items():  # a brand's own name, as the page writes it
        if at is None:
            values[name] = value
        else:
            values[at] = {**(values.get(at) or {}), name: value}
    values = _apply(values, {}, placed)
    result = await Mutation().create_source(info, _input(values))  # pyright: ignore[reportCallIssue]
    return _answered(result, source_id, d.name, "registered")


async def update_source(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.update_source(source_id, settings, secrets)``: the admin
    ``updateSource`` of the stored source with what the call names changed, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    source_id = str(args["source_id"])
    row = await _stored(source_id)
    if row is None:
        raise _not_found(source_id)
    d = _descriptor(row["type"], (row["federation_hints"] or {}).get("brand"))
    settings = _json_object("settings", args["settings"])
    _refuse_literal_secrets(d, settings)
    placed = _placed_secrets(d, _json_object("secrets", args["secrets"]))
    values = _apply(_stored_values(row), settings, placed)
    result = await Mutation().update_source(info, _input(values))  # pyright: ignore[reportCallIssue]
    return _answered(result, source_id, d.name, "updated")


async def save_mapping(info: Any, row: dict, mapping: dict) -> list[dict]:
    """The admin ``updateSource`` of the stored source ``row`` with ``mapping`` as its mapping and
    everything else as stored, as the caller ``info`` carries; a refusal is refused by name."""
    from provisa.api.admin.schema_mutation import Mutation

    values = {**_stored_values(row), "mapping_json": mapping}
    result = await Mutation().update_source(info, _input(values))  # pyright: ignore[reportCallIssue]
    return _answered(result, row["id"], row["type"], "updated")


async def remove_source(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.remove_source(source_id)``: the admin ``deleteSource``, as the
    caller; a source others depend on is refused as the page refuses it."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    source_id = str(args["source_id"])
    row = await _stored(source_id)
    if row is None:
        raise _not_found(source_id)
    result = await Mutation().delete_source(info, source_id)  # pyright: ignore[reportCallIssue]
    return _answered(result, source_id, row["type"], "removed")
