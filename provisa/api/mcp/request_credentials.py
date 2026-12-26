# Copyright (c) 2026 Kenneth Stott
# Canary: d41ea542-c02e-4426-a49b-097fea8aacd5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly asks for a source's credentials and never sees them (REQ-2457).

``request_credentials`` names a source type, the source's id, its settings and which of the type's
secret fields it needs. The browser is handed a form made here, from the type's own descriptor and
from the hosts those settings connect to (``provisa.core.secret_hosts``): nothing the model wrote
is shown but the source's id and the hosts themselves. The browser sends the values to the secrets
endpoint the secrets page uses, and the model is answered with their references, or that the user
cancelled.

The other half is :func:`credential_in_change`: a change of the model's that carries a credential
as a value, or that writes a secret itself, is not put to the user.
"""

# Requirements: REQ-2457
from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

from provisa.core.secret_hosts import UnreadableAddress, destinations, held_to, names_in, shown
from provisa.core.secrets import holds_secret

REQUEST_CREDENTIALS = "request_credentials"

SPEC: dict[str, Any] = {
    "name": REQUEST_CREDENTIALS,
    "description": (
        "Ask the user for a source's credentials in a form Provisa draws in the chat, for the "
        "secret fields of the source type's own descriptor (source_types). The user's browser "
        "saves each value as a secret; you never see one. Call it once every other setting of the "
        "source is known and before you create the source. The result gives each field's reference "
        "(${secret:NAME}) -- put it in that field when you create the source -- or says the user "
        "cancelled: then create no source and say so. The form names the hosts your `settings` "
        "connect to, and a secret is kept for those hosts: a source that goes to another one is "
        "held until the user confirms it. A source that is signed in to (Google Workspace, "
        "Microsoft 365, QuickBooks) shows its sign-in button there, and the result gives the "
        "account signed in."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "type": {"type": "string", "description": "The source type's name in source_types."},
            "source_id": {"type": "string", "description": "The id the source will have."},
            "secrets": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The descriptor's secret fields this source needs, by name (e.g. password). "
                    "Empty for a source that only signs in."
                ),
            },
            "settings": {
                "type": "object",
                "description": (
                    "Every other field the source will be created with, by its name in the "
                    "descriptor: host, path, a hint's or a mapping's key. Never a credential."
                ),
            },
        },
        "required": ["type", "source_id", "secrets", "settings"],
    },
}

#: Fields that hold a credential inside an object with its kind beside it. One of these with
#: choices is the kind alone (Cosmos DB's key or entra) and holds none.
_AUTH_OBJECTS = frozenset({"auth", "auth_config"})
_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}")
_MAX_HOSTS = 10
_REFERENCE = re.compile(r"\$\{(?:secret|user|env):[^}]+\}")


class Refused(ValueError):
    """Why the form cannot be opened, for the model to correct."""


def _descriptor(name: Any):
    from provisa.api.admin.source_types import source_type

    try:
        return source_type(str(name))
    except KeyError as unknown:
        raise Refused(str(unknown.args[0])) from unknown


def _signs_in(d: Any) -> bool:
    """Whether a source of the type is signed in to by a person at its issuer."""
    from provisa.api.admin import source_sign_in_router  # noqa: F401  (registers the kinds)
    from provisa.core.source_sign_in import KINDS

    return d.name in KINDS


def secret_fields(d: Any) -> list[str]:
    """The fields of the type the form can ask for: its descriptor's secret ones. An approval a
    sign-in gives is entered by nobody."""
    given_by_sign_in = {"refresh_token"} if _signs_in(d) else set()
    return list(
        dict.fromkeys(
            f.name
            for f in d.fields
            if (f.secret or (f.name in _AUTH_OBJECTS and not f.choices))
            and f.name not in given_by_sign_in
        )
    )


def _asked(d: Any, call_input: Mapping[str, Any]) -> list[str]:
    asked = call_input.get("secrets")
    if not isinstance(asked, list) or not all(isinstance(name, str) for name in asked):
        raise Refused("'secrets' must list the secret fields the source needs, by name")
    offered = secret_fields(d)
    unknown = [name for name in asked if name not in offered]
    if unknown:
        raise Refused(
            f"{d.name} has no secret field {', '.join(map(repr, unknown))}; "
            + (f"it has {', '.join(offered)}" if offered else "it has none")
        )
    if not asked and not _signs_in(d):
        raise Refused(
            f"name at least one secret field of {d.name}: {', '.join(offered)}"
            if offered
            else f"{d.name} has no secret field. If one of its settings refers to a secret, the user "
            "saves it on the organization's secrets page and tells you its name"
        )
    return list(dict.fromkeys(asked))


def _brand_addresses(d: Any, setup: dict[str, str]) -> dict[str, str]:
    from provisa.api.admin._secret_hosts import brand_addresses
    from provisa.graphql_remote.brands import SetupInvalid

    try:
        return brand_addresses(d.brand, setup)
    except SetupInvalid as bad:
        raise Refused(str(bad)) from bad


def _hosts(d: Any, call_input: Mapping[str, Any]) -> list[str]:
    settings = call_input.get("settings")
    if not isinstance(settings, dict):
        raise Refused("'settings' must hold the source's other fields, by name")
    known = {f.name: f for f in d.fields}
    unknown = [name for name in settings if name not in known]
    if unknown:
        raise Refused(f"{d.name} has no field {', '.join(map(repr, unknown))}")
    if _literal_in(settings):
        raise Refused("'settings' holds a credential; the user enters it in the form, never you")
    missing = [
        f.name
        for f in d.fields
        if f.required and not f.when and f.value is None and f.default is None
        if not f.secret and f.name in ("host", "path", "url", "server_address")
        if not settings.get(f.name)
    ]
    if missing:
        raise Refused(f"give the source's {', '.join(missing)} in 'settings': the form names it")
    fixed = {f.name: f.value for f in d.fields if f.value is not None}
    setup = {n: str(v) for n, v in settings.items() if known[n].at == "setup"}
    others = {n: v for n, v in settings.items() if known[n].at != "setup"}
    remote = d.brand is not None and d.create.via == "admin_request"
    try:
        going_to = destinations(
            d.brand or d.backend_type,
            {**fixed, **others, **(_brand_addresses(d, setup) if remote else {})},
        )
    except UnreadableAddress as unread:
        raise Refused(
            f"'settings' holds an address the form cannot show as a host, in {unread.field!r}: "
            "write the host itself"
        ) from unread
    if len(going_to) > _MAX_HOSTS:
        raise Refused(f"'settings' names {len(going_to)} hosts; a source connects to a few")
    return going_to


def _sign_in(d: Any, call_input: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the sign-in button starts the sign-in with, for a type that has one."""
    from provisa.core.source_sign_in import KINDS

    if not _signs_in(d):
        return None
    settings = call_input["settings"]
    fields = {f.name: f for f in d.fields}
    mapping = {n: v for n, v in settings.items() if fields[n].at == "mappingJson"}
    mapping |= {
        f.name: f.value
        for f in d.fields
        if f.at == "mappingJson" and f.value and "accounts" in mapping
    }
    if KINDS[d.name].client_of_source:
        if not settings.get("username"):
            raise Refused("give the client id as 'username' in 'settings'")
        return {
            "kind": d.name,
            "account": str(settings.get("database") or ""),
            "mapping": mapping,
            "client_id": str(settings["username"]),
            "client_secret_field": "password",
        }
    accounts = settings.get("accounts")
    if not (isinstance(accounts, list) and len(accounts) == 1 and isinstance(accounts[0], str)):
        raise Refused("give the one account to sign in, as 'accounts': [address], in 'settings'")
    return {"kind": d.name, "account": accounts[0], "mapping": mapping}


def secret_name(source_id: str, field: str) -> str:
    """The name a source's secret is offered under: the source's id and the field."""
    name = re.sub(r"[^A-Za-z0-9]+", "_", f"{source_id}_{field}").strip("_").upper()
    return f"_{name}" if name[0].isdigit() else name


def as_form(call_input: Mapping[str, Any], org_id: str) -> dict[str, Any]:
    """The form the browser draws. Raises :class:`Refused`."""
    d = _descriptor(call_input.get("type"))
    if d.create.via == "form":
        raise Refused(
            f"a {d.name} source is created on its own form: give the user {d.create.link}"
        )
    source_id = call_input.get("source_id")
    if not isinstance(source_id, str) or not _SOURCE_ID.fullmatch(source_id):
        raise Refused("'source_id' must be the source's id: letters, digits, '_', '-' and '.'")
    asked = _asked(d, call_input)
    hosts = _hosts(d, call_input)
    sign_in = _sign_in(d, call_input)
    if sign_in is not None and "client_secret_field" in sign_in:
        asked = list(dict.fromkeys([sign_in["client_secret_field"], *asked]))
    return {
        "org_id": org_id,
        "source_id": source_id,
        "type_label": d.label,
        "hosts": hosts,
        # A source is the organization's, read with nobody acting (a refresh, another person's
        # query), so its secret is too: a personal one resolves only for the person it is of.
        "vaults": ["org"],
        "fields": [{"name": name, "secret_name": secret_name(source_id, name)} for name in asked],
        "sign_in": sign_in,
    }


def refusal(call_input: Mapping[str, Any], org_id: str | None, request: Any) -> str | None:
    """Why the form is not opened for this call, or None when it is."""
    from provisa.api.admin.capabilities import has_capability_request
    from provisa.core.secrets_runtime import secrets_backend_spec

    if org_id is None:
        return "Not asked: no organization is active, so there is nowhere to keep a secret"
    for right in ("source_registration", "org_settings"):
        if not has_capability_request(request, right):
            return (
                f"Not asked: the user does not hold {right}, which saving a source's credentials "
                "needs. Someone who holds it can add the source."
            )
    try:
        form = as_form(call_input, org_id)
    except Refused as why:
        return f"Not asked: {why}"
    backend = secrets_backend_spec()
    if form["fields"] and (backend is None or not backend.writable):
        return (
            "Not asked: this deployment reads its secrets from a central service, where the user "
            "adds the secret. Ask them to add it there and to tell you its name."
        )
    return None


# ---------------------------------------------------------------- a credential in a change

IN_CHANGE = (
    "Not proposed: this change carries a credential as a value. Never use one typed in the chat. "
    "Open the form with request_credentials and put the ${secret:NAME} it returns in the field."
)
SECRET_WRITE = (
    "Not proposed: you do not write secrets. Open the form with request_credentials for a "
    "source's credentials, or send the user to the organization's secrets page."
)
_SECRETS_ROUTE = re.compile(r"/admin/orgs/[^/]+/(?:my-)?secrets(?:/.*)?")


#: The changes that hold a secret to the hosts it was entered for (_secret_hosts), and ask.
_HELD_TO_HOSTS = frozenset({"createSource", "updateSource"})
_HELD_TO_HOSTS_ROUTES = re.compile(
    r"/admin/(?:sources/graphql-remote|(?:openapi|dbt)/(?:register|preview)|grpc-remote/register"
    r"|orgs/[^/]+/environments/[^/]+/sources/[^/]+/binding)"
)


def _strings(name: str, value: Any) -> Iterator[tuple[str, str]]:
    if isinstance(value, Mapping):
        if value.get("type") == "govdata" and isinstance(value.get("username"), str):
            yield "api_key", value["username"]  # the AskAmerica key is given as the user name
        for key, held in value.items():
            yield from _strings(str(key), held)
    elif isinstance(value, (list, tuple)):
        for held in value:
            yield from _strings(name, held)
    elif isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                yield from _strings(name, json.loads(text))
            except ValueError:
                yield name, text  # not JSON: read as the text it is
        elif text:
            yield name, text


def _password_in(text: str) -> bool:
    if "://" not in text:
        return False
    try:
        password = urlsplit(text.removeprefix("jdbc:")).password
    except ValueError:
        return False
    return bool(password) and not _REFERENCE.search(password or "")


def _literal_in(value: Any) -> bool:
    """Whether ``value`` holds a credential written out: under a credential's name, or in an
    address. A field called only ``key`` names a column as often as a secret and is not read as
    one."""
    return any(
        (holds_secret(name) and name.lower() != "key" and not _REFERENCE.search(text))
        or _password_in(text)
        for name, text in _strings("", value)
    )


def _mutation_values(
    document: str, variables: Mapping[str, Any]
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each field of ``document`` and its arguments, its variables put in."""
    from graphql import (
        FieldNode,
        GraphQLSyntaxError,
        OperationDefinitionNode,
        Visitor,
        parse,
        value_from_ast_untyped,
        visit,
    )

    try:
        parsed = parse(document)
    except GraphQLSyntaxError:
        return  # the server refuses it unread; its variables are read by the caller
    given: dict[str, Any] = {}
    for definition in parsed.definitions:
        if isinstance(definition, OperationDefinitionNode):
            for variable in definition.variable_definitions or ():
                if variable.default_value is not None:
                    given[variable.variable.name.value] = value_from_ast_untyped(
                        variable.default_value
                    )
    given |= variables
    found: list[tuple[str, dict[str, Any]]] = []

    class _Fields(Visitor):
        def enter_field(self, node: FieldNode, *_: Any) -> None:
            arguments = node.arguments or ()
            found.append(
                (
                    node.name.value,
                    {a.name.value: value_from_ast_untyped(a.value, given) for a in arguments},
                )
            )

    visit(parsed, _Fields())
    yield from found


def _path(call_input: Mapping[str, Any]) -> str:
    """The path a request goes to, as the browser reads the address and the server decodes it."""
    path = re.sub(r"[\t\r\n]", "", str(call_input.get("path") or "")).replace("\\", "/")
    return posixpath.normpath(unquote(re.split(r"[?#]", path, maxsplit=1)[0]))


def _writes_a_secret(call_input: Mapping[str, Any]) -> bool:
    if str(call_input.get("method") or "GET").upper() not in ("PUT", "POST", "PATCH"):
        return False
    return _SECRETS_ROUTE.fullmatch(_path(call_input)) is not None


def _names_used(name: str, call_input: Mapping[str, Any]) -> set[str]:
    """The organization's secrets a call of the model's refers to, other than in a change that
    checks their hosts itself."""
    if name == "admin_request" and _HELD_TO_HOSTS_ROUTES.fullmatch(_path(call_input)):
        return set()
    if name == "admin_mutation":
        variables = call_input.get("variables")
        variables = variables if isinstance(variables, Mapping) else {}
        return {
            secret
            for field, arguments in _mutation_values(
                str(call_input.get("mutation") or ""), variables
            )
            if field not in _HELD_TO_HOSTS
            for secret in names_in(arguments)
        }
    return names_in(call_input)


async def kept_for_a_host(name: str, call_input: Mapping[str, Any]) -> str | None:
    """Why a call of the model's is not put to the user, or None: it would use a secret that was
    entered for a host anywhere but in a source (a webhook, a model's address, a field filled on a
    page). Such a save asks the user as a source's does (``_secret_hosts``), but it is theirs to
    make."""
    used = _names_used(name, call_input)
    if not used:
        return None
    from provisa.core import secrets_store

    admin_db, org_id = secrets_store.request_org()
    held = await secrets_store.listing(admin_db, org_id, owner_id=secrets_store.ORG_OWNER)
    bound = [i for i in held if i.name in used and held_to(i.host) is not None]
    if not bound:
        return None
    said = "; ".join(
        f"{i.reference} was saved for {', '.join(map(shown, held_to(i.host) or ()))}" for i in bound
    )
    return (
        f"Not proposed: {said}. You may name it in a source only. The user can use it here by "
        "saving this themselves, and is asked first if it goes to another host; or they save a "
        "secret on the organization's secrets page and tell you its name."
    )


def credential_in_change(name: str, call_input: Mapping[str, Any]) -> str | None:
    """Why a change of the model's is not put to the user, or None: it writes a secret, or carries
    a credential as a value. The refusal does not repeat it."""
    if name == "admin_request":
        if _writes_a_secret(call_input):
            return SECRET_WRITE
        return IN_CHANGE if _literal_in(call_input.get("body")) else None
    if name != "admin_mutation":
        return None
    variables = call_input.get("variables")
    variables = variables if isinstance(variables, Mapping) else {}
    if _literal_in(variables) or any(
        _literal_in(arguments)
        for _, arguments in _mutation_values(str(call_input.get("mutation") or ""), variables)
    ):
        return IN_CHANGE
    return None
