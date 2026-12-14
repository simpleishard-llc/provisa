# Copyright (c) 2026 Kenneth Stott
# Canary: a3f49622-bf82-4e47-9e7f-5f0a05edc8b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1575: the deployment's own secrets go in and never come back out.

The platform settings surfaces render forms over real credentials -- a Vault token, a KMS
credential, an identity provider's client secret, a JWT signing secret, an S3 secret key -- and a
GET that returns the stored value hands every one of them to the browser. This module is the one
place that decides what a settings response may carry: a field the registry marks ``secret: True``
is dropped, and what goes in its place is the single bit a form actually needs -- whether a value
is stored -- so the UI can say "set, replace it?" instead of showing an empty box that misstates
the state.

Nothing here masks. A masked value (``sk-****abcd``) is still a disclosure -- length, prefix, last
characters -- and worse, it looks enough like a value that a form saves it back over the real one.
The value is absent or it is not there at all.
"""

# Requirements: REQ-1575

from __future__ import annotations

from typing import Iterable, Mapping

from provisa.core.url_redaction import (
    param_name,
    redact_url_password,
    secret_query,
    with_query,
)


def secret_keys(config_fields: Iterable[Mapping]) -> set[str]:
    """The config keys a registry entry declares secret."""
    return {f["config_key"] for f in config_fields if f.get("secret")}


def redact(config: Mapping, config_fields: Iterable[Mapping]) -> tuple[dict, dict[str, bool]]:
    """Split one config block into (what may be returned, which secrets are set).

    A secret key is removed outright rather than emptied: an empty string is a legitimate stored
    value meaning "cleared", and returning one for a set credential would make the two states
    indistinguishable to the form and to anyone reading the response.
    """
    secrets = secret_keys(config_fields)
    safe = {k: v for k, v in config.items() if k not in secrets}
    return safe, {k: bool(config.get(k)) for k in sorted(secrets)}


def redact_per_provider(
    configs: Mapping[str, Mapping], specs: Iterable[Mapping]
) -> tuple[dict[str, dict], dict[str, dict[str, bool]]]:
    """The same, for the ``{provider: {field: value}}`` shape the settings GETs return."""
    safe: dict[str, dict] = {}
    is_set: dict[str, dict[str, bool]] = {}
    for spec in specs:
        key = spec["key"]
        safe[key], is_set[key] = redact(configs.get(key) or {}, spec.get("config_fields") or [])
    return safe, is_set


def restore_url_password(submitted: str | None, stored: str | None) -> str | None:
    """Put back the password a redacted DSN lost on the way out, when it is the SAME DSN.

    The form receives the URL with its password stripped, so saving the page unchanged would post
    that stripped URL back and destroy the credential. Same address (scheme, user, host, port,
    path) and no password submitted means the operator did not touch the field, so the stored
    password stands. Change the address and the stored password does NOT follow -- it belonged to
    the old target, and carrying it to a new one is a credential sent somewhere it was never issued
    for. A submitted password always wins, which is how a password is changed. Each credential
    query parameter is put back by the same rule, independently of the password and of the others.
    """
    if not submitted or not stored:
        return submitted
    if submitted == redact_url_password(stored):
        return stored
    from urllib.parse import urlsplit

    new, old = urlsplit(submitted), urlsplit(stored)
    same = (new.scheme, new.username, new.hostname, new.port, new.path) == (
        old.scheme,
        old.username,
        old.hostname,
        old.port,
        old.path,
    )
    if not same:
        return submitted
    restored = submitted
    if new.password is None and old.password is not None:
        restored = new._replace(netloc=old.netloc).geturl()
    kept, secret = secret_query(new.query)
    _, stored_secret = secret_query(old.query)
    given = {param_name(s) for _, s in secret}
    missing = [s for s in stored_secret if param_name(s[1]) not in given]
    if not missing:
        return restored
    return with_query(restored, kept + secret + missing)
