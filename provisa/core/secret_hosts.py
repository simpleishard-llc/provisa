# Copyright (c) 2026 Kenneth Stott
# Canary: 4d3f3c3c-1119-48e6-80b3-1c599c395f3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a source sends its credentials, and which of its secrets were saved for somewhere else.

A secret entered in the credentials form Polly opens is saved for the hosts the form named
(``secrets_store.host``). A source that refers to it and connects to another host is not saved
until the user confirms, in a question that names the secret and both hosts (REQ-2457 rule 4).

One reading of a source's settings serves both sides: the form states the hosts
:func:`destinations` gives, and the save compares the hosts it gives then. Every address among the
settings counts, wherever it is, so an address the form was not told of is another host. One that
cannot be read as a host is taken as written: it equals only itself.
"""

# Requirements: REQ-2457

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from provisa.core.database import Database

#: The settings whose value is an address whatever it looks like.
_ADDRESS_FIELDS = frozenset(
    {
        "host",
        "endpoint",
        "url",
        "uri",
        "cluster",
        "server_address",
        "storage_account",
        "azure_account_name",
        "bootstrap_servers",
    }
)
#: Settings that hold a URI naming something and no place anything is sent.
_NAMES_ONLY = frozenset({"default_graph_uri"})
#: The parameters of an address that name a host, in place of the one it is written with.
_HOST_PARAMETERS = frozenset({"host", "hostaddr", "hostname", "server", "servername"})
#: Schemes whose authority is a store's name and no host: shown with the scheme.
_STORE_SCHEMES = frozenset(
    {"s3", "s3a", "s3n", "gs", "az", "abfs", "abfss", "wasb", "wasbs", "gdrive", "onedrive"}
)
_WHOLE_ADDRESS = re.compile(r"(?:jdbc:)?[A-Za-z][A-Za-z0-9+.\-]*://\S+")
_SCHEME = re.compile(r"(?:jdbc:)?([A-Za-z][A-Za-z0-9+.\-]*)://")
_HOST = re.compile(r"[a-z0-9_](?:[a-z0-9_.\-]*[a-z0-9_])?")
_SPACE = re.compile(r"[\s\x00-\x1f\x7f]+")
#: ``${secret:NAME}``, as the resolver reads one (provisa.core.secrets).
_ORG_SECRET = re.compile(r"\$\{secret:([^}#]+)(?:#[^}]*)?\}")
#: The hosts of one secret, as its row keeps them: no host has a line break in it.
_SEPARATOR = "\n"


def kept(hosts: Iterable[str]) -> str:
    """``hosts`` as ``secrets_store.host`` keeps them."""
    return _SEPARATOR.join(sorted({_SPACE.sub(" ", h) for h in hosts}))


def read_kept(stored: str) -> list[str]:
    return stored.split(_SEPARATOR)


def _host(written: str) -> str | None:
    """The host of ``host``, ``host:port`` or ``[ipv6]:port``, or None when it is none of them."""
    try:
        parts = urlsplit(f"//{written}")
        parts.port  # noqa: B018  (raises on a port that is none)
        name = parts.hostname
    except ValueError:
        return None
    if name is None or parts.path or parts.query or parts.fragment:
        return None
    if ":" in name:
        return name  # an IPv6 address, which urlsplit has validated
    try:
        # A name in another script is shown as DNS is asked for it, so it cannot pass for a
        # look-alike written in Latin letters.
        name = name.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    return name if _HOST.fullmatch(name) else None


def hosts_of(address: str) -> list[str]:
    """The hosts ``address`` names: a URL's, a ``host:port``, a comma-separated list of either,
    and one a parameter of it names. One that cannot be read is given as written, without the
    user name, password and parameters an address may carry; an address that can be read two ways
    gives both."""
    found = _SCHEME.match(address)
    scheme = found.group(1).lower() if found else ""
    rest = address[found.end() :] if found else address
    authorities = {re.split(r"[/?#]", rest, maxsplit=1)[0].rpartition("@")[2].split(";")[0]}
    if address.startswith("jdbc:"):
        # A jdbc: address keeps its parameters after a ";", where a password may hold an "@".
        authorities.add(re.split(r"[/?#;]", rest, maxsplit=1)[0].rpartition("@")[2])
    named = [
        value
        for _, name, value in re.findall(r"([?&;])([^=&;?]+)=([^&;]+)", rest)
        if name.strip().lower() in _HOST_PARAMETERS
    ]
    if scheme in _STORE_SCHEMES:
        return [f"{scheme}://{_SPACE.sub(' ', a)}" for a in sorted(authorities)] + named
    out = []
    for part in [p.strip() for a in sorted(authorities) for p in a.split(",")] + named:
        if part:
            host = _host(part)
            out.append(_SPACE.sub(" ", part) if host is None else host)
    return out


def is_readable(host: str) -> bool:
    """Whether ``host`` (one of :func:`destinations`) is a host or a store, and not text that
    could not be read as either."""
    scheme, separator, name = host.partition("://")
    if separator:
        return scheme in _STORE_SCHEMES and _HOST.fullmatch(name.lower()) is not None
    if ":" in host:
        return _host(f"[{host}]") == host
    return _host(host) == host


def _addresses(name: str, value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        for key, held in value.items():
            # A brand's setup (its shop, its instance) decides the address it is reached at.
            in_setup = name in ("setup", "brand_setup")
            yield from _addresses("host" if in_setup else str(key), held)
    elif isinstance(value, (list, tuple)):
        for held in value:
            yield from _addresses(name, held)
    elif isinstance(value, str) and value.strip():
        word = name.lower()
        if word in _NAMES_ONLY:
            return
        text = value.strip()
        named = word in _ADDRESS_FIELDS or word.endswith(("_url", "_uri"))
        if named or _WHOLE_ADDRESS.fullmatch(text):
            yield text


def destinations(service: str, settings: Mapping[str, Any]) -> list[str]:
    """Every host a source with ``settings`` connects to, sorted. ``service`` (its brand, else its
    type) stands for one whose settings name no address: MotherDuck, Athena, GitHub."""
    hosts = {h for address in _addresses("", settings) for h in hosts_of(address)}
    return sorted(hosts) or [service]


def service_of(source_type: str, hints: Any) -> str:
    """What a source without an address is a source of: the brand it records, else its type."""
    brand = hints.get("brand") if isinstance(hints, Mapping) else None
    return brand if isinstance(brand, str) and brand else source_type


def names_in(value: Any) -> set[str]:
    """Every organization secret ``value`` refers to, however deep; a code source's ``secrets``
    names them without the reference around them."""
    if isinstance(value, Mapping):
        named = {n for held in value.values() for n in names_in(held)}
        listed = value.get("secrets")
        if isinstance(listed, (list, tuple, Mapping)):
            named |= {str(n) for n in listed}
        return named
    if isinstance(value, (list, tuple)):
        return {n for held in value for n in names_in(held)}
    return set(_ORG_SECRET.findall(value)) if isinstance(value, str) else set()


@dataclass(frozen=True)
class OtherHost:
    """A secret saved for ``saved_for`` that a source would send to ``used_for``."""

    name: str
    reference: str
    saved_for: tuple[str, ...]
    used_for: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "saved_for": list(self.saved_for),
            "used_for": list(self.used_for),
        }

    def pairs(self) -> set[tuple[str, str]]:
        return {(self.name, host) for host in self.used_for}


async def used_elsewhere(
    admin_db: "Database",
    org_id: str,
    service: str,
    settings: Mapping[str, Any],
    *,
    agreed: "set[tuple[str, str]] | frozenset[tuple[str, str]]" = frozenset(),
) -> list[OtherHost]:
    """The secrets ``settings`` refer to that were saved for hosts other than the ones it connects
    to. ``agreed``: the (secret, host) uses already confirmed, or already the stored source's. A
    secret with no host was not saved through the form and is held to none."""
    from provisa.core import secrets_store

    names = names_in(settings)
    if not names:
        return []
    going_to = destinations(service, settings)
    held = await secrets_store.listing(admin_db, org_id, owner_id=secrets_store.ORG_OWNER)
    out = []
    for info in held:
        if info.name not in names or info.host is None:
            continue
        saved_for = read_kept(info.host)
        others = [h for h in going_to if h not in saved_for and (info.name, h) not in agreed]
        if others:
            out.append(OtherHost(info.name, info.reference, tuple(saved_for), tuple(others)))
    return out
