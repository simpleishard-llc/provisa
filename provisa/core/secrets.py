# Copyright (c) 2026 Kenneth Stott
# Canary: 6773fcaa-c61e-4fc2-b7e3-cc9ab9ab3d01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The reference grammar every secret is written in: ``${provider:reference}``.

Three provider names matter to a person writing config. ``env`` is the process environment -- the
deployment's own configuration, and the only thing a central secrets backend's own credential may
be written against. ``secret`` is the SECRETS SERVICE, whichever one this deployment is wired to
(``provisa/core/secrets_registry.py``): Provisa's own encrypted per-org store by default, a central
service when one is configured. The reference does not change when the backend does. ``user`` is
the same service and the PERSONAL vault inside it (REQ-1560): it resolves against whoever is
acting, so the same reference hands each person their own credential and hands a person who has
stored none an error. There is no third name for "somebody else's secret", which is what stops one
member of an org using another's.

Resolution is FAIL-CLOSED throughout: an unknown provider, an unset name and an unreachable backend
all raise. A secret that could not be resolved is never an empty string and never falls through to
another provider (REQ-1557).
"""

# Requirements: REQ-125, REQ-251, REQ-320, REQ-557, REQ-1557, REQ-1560

import os
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

_SECRET_PATTERN = re.compile(r"\$\{(\w+):([^}]+)\}")
_ENV_REFERENCE = re.compile(r"\$\{env:([^}]+)\}")

#: The words that make a field a credential's, in a structure resolved whole
#: (:func:`resolve_secrets_in_dict`): REQ-1557's "password, token, key, secret".
_CREDENTIAL_WORDS = frozenset(
    {"password", "passwd", "pwd", "token", "key", "secret", "credential", "credentials"}
)


def is_credential_field(name: str) -> bool:
    """Whether a field called ``name`` holds a credential: one of its words says so
    (``password``, ``api_key``, ``clientSecret``, ``refresh_token``)."""
    words = re.findall(r"[A-Za-z][a-z]*", name)
    return any(word.lower() in _CREDENTIAL_WORDS for word in words)


#: What a ``key`` field is the key of when its value is a secret: an ``api_key`` is one, a
#: ``partition_key`` names a column.
_KEY_KINDS = frozenset({"api", "access", "private", "account", "secret", "master", "signing"})


def holds_secret(name: str) -> bool:
    """Whether the value written in a field called ``name`` is itself a secret: its name ends in
    one of the credential words, a ``key`` only of a kind that is secret (:data:`_KEY_KINDS`), and
    it is no yes or no (``use_token``). Narrower than :func:`is_credential_field`, which is asked
    only of a value the environment gave."""
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", name)]
    if not words or words[0] in ("use", "has", "require"):
        return False
    if words[-1] == "key":
        return len(words) == 1 or words[-2] in _KEY_KINDS
    if words[-1] == "json":  # a key file's text: ``credentials_json``
        return len(words) > 1 and words[-2] in ("credential", "credentials")
    return words[-1] in _CREDENTIAL_WORDS or words[-1] in ("apikey", "authorization", "passphrase")


class SecretsProvider(ABC):  # REQ-125, REQ-320
    @abstractmethod
    def resolve(self, reference: str) -> str: ...

    def resolve_user(self, reference: str) -> str:  # REQ-1560
        """Resolve ``${user:NAME}`` from the acting person's vault in this backend.

        Fail-closed by default: a backend that has no personal vault says so rather than answering
        with the org's value, which would hand one member another member's credential.
        """
        raise ValueError(
            f"The configured secrets service ({type(self).__name__}) holds no personal vault, so "
            f"${{user:{reference}}} cannot be resolved. Store it as an organization secret, or "
            "select a secrets service that supports personal vaults."
        )


class EnvSecretsProvider(SecretsProvider):  # REQ-125
    def resolve(self, reference: str) -> str:
        if ":-" in reference:
            var, default = reference.split(":-", 1)
            return os.environ.get(var, default)
        value = os.environ.get(reference)
        if value is None:
            raise KeyError(f"Environment variable not set: {reference}")
        return value


#: The names :class:`ScopeProvider` answers, and how. Each is read from the context the resolution
#: is happening in, never from configuration -- that is the whole point of the provider.
_SCOPE_NAMES = ("ENV", "ORG")


class ScopeProvider(SecretsProvider):  # REQ-1622
    """``${scope:ENV}`` / ``${scope:ORG}`` -- WHERE this resolution is happening.

    Not a secret, but the same grammar, because an author writing a source's path or a store's DSN
    is writing one string and should not have to know which half of it is templated by which syntax.
    ``${env:...}`` is the DEPLOYMENT's process environment and ``${scope:ENV}`` is the PROVISA
    environment the request is bound to; the two words collide in English, so the provider names
    keep them apart.

    What this buys is REQ-1622's rule: a source or a store whose address carries ``${scope:ENV}``
    resolves somewhere the environment owns alone, and what an environment owns alone is what
    ``retire_environment`` may remove without asking anything else.

    Fail-closed like every other provider: an unknown name raises rather than resolving empty.
    ``ORG`` with no org bound raises for the same reason. ``ENV`` never does -- REQ-1487 settles
    that a context naming no environment IS prod, so ``active_env()`` is an answer, not a hole.
    """

    def resolve(self, reference: str) -> str:
        from provisa.core.request_context import active_env, current_org

        if reference == "ENV":
            return active_env()
        if reference == "ORG":
            org_id = current_org.get()
            if org_id is None:
                raise KeyError(
                    "${scope:ORG} was resolved with no organization bound to this context"
                )
            return org_id
        raise ValueError(f"Unknown scope variable: {reference}. Known: {', '.join(_SCOPE_NAMES)}.")


_PROVIDERS: dict[str, SecretsProvider] = {
    "env": EnvSecretsProvider(),
    "scope": ScopeProvider(),
}

#: Matches ONLY the scope provider. :func:`expand_scope` uses it so a caller can template a value
#: with where-it-is without also forcing every ``${env:...}`` and ``${secret:...}`` in the same
#: string to resolve -- those resolve at their own use points, and pulling them forward here would
#: raise on a name that was never going to be read.
_SCOPE_PATTERN = re.compile(r"\$\{scope:(\w+)\}")


def register_provider(name: str, provider: SecretsProvider) -> None:  # REQ-557
    _PROVIDERS[name] = provider


def _provider_for(name: str) -> SecretsProvider:
    """The provider ``name`` refers to.

    ``secret`` is resolved through the runtime rather than the table above, because WHICH backend
    it means is deployment configuration that can be installed after this module is imported, and
    because its default -- Provisa's own store -- must not be constructed until something actually
    asks for a secret (REQ-1557).
    """
    if name in ("secret", "user"):
        from provisa.core.secrets_runtime import secrets_backend

        return secrets_backend()
    provider = _PROVIDERS.get(name)
    if provider is None:
        raise ValueError(f"Unknown secrets provider: {name}")
    return provider


def _note_env_values(written: str, resolved: str) -> None:  # REQ-1557, REQ-2087
    """Hand central redaction each value ``written``'s ``${env:NAME}`` references resolved to in
    ``resolved``, a credential field's value. A written default that was used is the reference's
    own text, not the server's, and is not noted."""
    from provisa.security.redaction import note_secret_value

    for reference in _ENV_REFERENCE.findall(written):
        name = reference.partition(":-")[0]
        held = os.environ.get(name)
        if held and held in resolved:
            note_secret_value(f"env:{name}", held, platform=True)  # the server's, no org's


def resolve_secrets(  # REQ-125, REQ-251, REQ-320, REQ-1557
    value: str, *, providers: tuple[str, ...] | None = None, credential: bool = False
) -> str:
    """Replace ${provider:reference} patterns with resolved secret values.

    ``providers`` narrows which provider names this particular call will honour. The caller that
    uses it is the one building a central backend from its config: that backend's own credential
    cannot come out of the store it opens, so its resolution is restricted to ``env``.

    ``credential``: ``value`` is a credential field's (a password, a token, a key, a secret). What
    the server's environment gave it is then matched by central redaction from this first use, so
    an error or a log line that echoes it does not carry it (REQ-1557). A value the environment
    gives any other field (a host, a port, a database's name) stays readable.
    """

    def _replace(match: re.Match) -> str:
        provider_name = match.group(1)
        reference = match.group(2)
        if providers is not None and provider_name not in providers:
            raise ValueError(
                f"Secrets provider {provider_name!r} is not permitted here; "
                f"expected one of {', '.join(providers)}."
            )
        provider = _provider_for(provider_name)
        # REQ-1560: the NAME in the reference decides the vault. ``user`` never reads the org's
        # names and ``secret`` never reads a person's -- neither scope stands in for the other.
        if provider_name == "user":
            value = provider.resolve_user(reference)
            # REQ-2087: a personal secret is matched by central redaction from its first use.
            from provisa.security.redaction import note_user_value

            note_user_value(reference, value)
            return value
        value = provider.resolve(reference)
        if provider_name == "secret":
            # REQ-2087: a secret resolved anywhere (an environment's model, a central backend's
            # reference) is matched by central redaction from its first use.
            from provisa.security.redaction import note_secret_value

            note_secret_value(reference, value)
        return value

    from provisa.core.secret_hosts import resolving

    if _SECRET_PATTERN.search(value) is None:
        resolved = value
    else:
        with resolving(value):  # REQ-2457: where a secret in it is sent
            resolved = _SECRET_PATTERN.sub(_replace, value)
    if credential:
        _note_credential(value, resolved)
    else:
        # REQ-2087: an address stays readable; the password in it does not.
        from provisa.security.redaction import note_credential_parts

        note_credential_parts("address", resolved)
    return resolved


def _note_credential(written: str, resolved: str) -> None:  # REQ-1557, REQ-2087
    """Hand central redaction a credential field's value: what the environment gave it, or the
    value itself where one was written and no reference (typed into a form, held by the model)."""
    from provisa.security.redaction import note_secret_value

    if _SECRET_PATTERN.search(written) is None:
        note_secret_value("credential", resolved)
    else:
        _note_env_values(written, resolved)


def resolve_secret_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """``fields`` (a source's mapping or hints) with each text value's references resolved, one
    under a credential's name as a credential (:func:`resolve_secrets`)."""
    return {
        name: _resolve_field(name, value) if isinstance(value, str) else value
        for name, value in fields.items()
    }


def _resolve_field(name: object, written: str, *, leave_held: bool = False) -> str:
    """One named text value, resolved. A reference under a credential's field name
    (:func:`is_credential_field`) is resolved as one, and so is a value written there whose name
    says it is a secret (:func:`holds_secret`). ``leave_held``: as :func:`resolve_secrets_in_dict`'s."""
    from provisa.core.secret_hosts import HeldElsewhere, UnreadableAddress

    try:
        resolved = resolve_secrets(written)
    except (HeldElsewhere, UnreadableAddress):
        if leave_held:
            return written
        raise
    if isinstance(name, str):
        is_reference = _SECRET_PATTERN.search(written) is not None
        if holds_secret(name) or (is_reference and is_credential_field(name)):
            _note_credential(written, resolved)
    return resolved


def _user_names(fields: Mapping[str, Any]) -> set[str]:
    """The user names among ``fields``: ``username``, ``user``, ``schema_registry_username``."""
    return {
        value
        for name, value in fields.items()
        if isinstance(value, str) and name.lower().rpartition("_")[2] in ("user", "username")
    }


def note_entered(  # REQ-2087
    fields: Mapping[str, Any],
    *,
    all_secret: bool = False,
    stored: bool = False,
    beside: Mapping[str, Any] | None = None,
) -> None:
    """Hand central redaction each secret typed into a form's ``fields`` (:func:`holds_secret`),
    once the caller is known to hold the right the form needs and before anything is done with
    them. A reference holds none: what it names is matched from where it resolves. ``all_secret``:
    every field is one, whatever its name. ``stored``: they are read back from where a form's were
    kept, and are in use. A password that is also a user name of the form's is said to be one, as it
    is then replaced only where a credential stands: ``beside`` holds the form's fields that are no
    secrets, where ``fields`` has only those that are."""
    from provisa.security.redaction import note_secret_value, note_typed_value

    note = note_secret_value if stored else note_typed_value
    users = _user_names({**fields, **(beside or {})})
    for name, value in fields.items():
        if not isinstance(value, str) or _SECRET_PATTERN.search(value):
            continue
        if all_secret or holds_secret(name):
            note("credential", value, is_user_name=value in users)


def expand_scope(value: str) -> str:  # REQ-1622
    """Replace ``${scope:NAME}`` with where this resolution is happening, and nothing else.

    The narrow counterpart to :func:`resolve_secrets`, for the places that hold a value which is
    part address and part credential -- a source's path, a store's DSN. Those two halves are read at
    different moments by different code, and expanding the address half here leaves the credential
    half written exactly as the author wrote it, for its own use point to resolve.
    """
    return _SCOPE_PATTERN.sub(lambda m: _PROVIDERS["scope"].resolve(m.group(1)), value)


async def resolve_api_key_field(value: str | None) -> str | None:  # REQ-1827
    """A credential config field's value: either a ``${secret:NAME}``/``${env:NAME}``/
    ``${user:NAME}`` reference (this module's grammar), or — for backward compatibility with
    fields that only ever meant this — a bare env-var NAME whose OWN value is looked up.

    The one resolution every "API key env" style config field should share (REQ-1808's actual
    scope: any credential field, not only the MCP chat path that originally generalized it) —
    provisa.core.org_secrets' AI endpoint key (``endpoint_key``) and embedding-model key
    (``vector_model_key``) both delegate here rather than each reimplementing (and, before this,
    diverging on) the same grammar.

    Returns ``None`` for an empty/``None`` value, or when a bare env-var name is not set. Only a
    ``${secret:...}``/``${user:...}`` reference needs the org vault bound
    (``provisa.core.secrets_store.bound_to_request_org``) — ``${env:...}`` resolves against the
    process environment alone.
    """

    async def _resolve_reference(ref: str) -> str:
        if "${secret:" in ref or "${user:" in ref:
            from provisa.core.secrets_store import bound_to_request_org

            async with bound_to_request_org():
                return resolve_secrets(ref)
        resolved = resolve_secrets(ref)
        _note_env_values(ref, resolved)  # REQ-1557: an API key is a credential
        return resolved

    if not value:
        return None
    # REQ-1557: a key variable a held organization's own settings name is not read. It cannot be
    # saved there; this is the read's own refusal of a row that holds one all the same.
    from provisa.core.env_reference_guard import refuse_named_by_org

    refuse_named_by_org(value)
    if "${" in value:
        return await _resolve_reference(value)
    # A plain name: look up the env var. Its OWN value is returned as-is unless it too contains a
    # reference (one layer deeper) — so a deployment can inject an env var whose own value is a
    # ${secret:...} reference, and that still resolves against the org's vault; a plain literal
    # value (the common case) is never re-interpreted as yet another env-var name to look up.
    raw = os.environ.get(value)
    if not raw:
        return None
    if "${" in raw:
        return await _resolve_reference(raw)
    from provisa.security.redaction import note_secret_value

    # REQ-1557: an API key is a credential; the server's environment gave it, so no org owns it.
    note_secret_value(f"env:{value}", raw, platform=True)
    return raw


def resolve_secret_name(name: str) -> str:  # REQ-2104
    """The organisation secret ``name``, from the vault bound to this context, as a reference to it
    resolves: for a value that names a secret rather than holding a reference to one (a code
    source's declared secrets, listed by name). Matched by central redaction from its first use."""
    from provisa.security.redaction import note_secret_value

    from provisa.core.secret_hosts import resolving

    with resolving(name):
        value = _provider_for("secret").resolve(name)
    note_secret_value(name, value)
    return value


def resolve_secrets_in_dict(  # REQ-251, REQ-320
    data: dict, *, leave_held: bool = False
) -> dict:
    """Recursively resolve secret references in a dict. A value under a credential's field name
    (:func:`is_credential_field`) is resolved as one (``resolve_secrets``'s ``credential``).
    ``leave_held``: a reference to a secret held to another host (REQ-2457) stays the reference,
    for its own use to refuse; else it is refused here."""
    result = {}
    for key, value in data.items():
        if isinstance(value, str):
            result[key] = _resolve_field(key, value, leave_held=leave_held)
        elif isinstance(value, dict):
            result[key] = resolve_secrets_in_dict(value, leave_held=leave_held)
        elif isinstance(value, list):
            result[key] = [
                resolve_secrets_in_dict(item, leave_held=leave_held)
                if isinstance(item, dict)
                else _resolve_field(key, item, leave_held=leave_held)
                if isinstance(item, str)
                else item
                for item in value
            ]
        else:
            result[key] = value
    return result


# --- role constants (REQ-2086) -----------------------------------------------------------------


def resolve_role_constant(name: str, value: str) -> str:
    """A role constant's value with its ``${env:...}`` and ``${secret:...}`` references resolved
    now, at use, through :func:`resolve_secrets`: the model holds the reference, never what it
    resolved to. A reference that resolves to nothing is refused, naming the constant and the
    reference; there is no default. The resolved value takes part in the statement it governs."""
    if "${" not in value:
        return value
    try:
        return resolve_secrets(value, providers=("env", "secret"))
    except (KeyError, ValueError) as exc:
        raise ValueError(f"role constant {name!r} ({value}) could not be resolved: {exc}") from exc
