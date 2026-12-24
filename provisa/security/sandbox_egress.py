# Copyright (c) 2026 Kenneth Stott
# Canary: c3d2f542-7928-4406-80da-cf059f7e689c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a sandbox's sources may point (REQ-2006).

A sandbox's visitor may register a source -- that is the point of a sandbox -- and Provisa then
connects to wherever the source points, from inside the deployment. A destination on a private,
loopback, link-local or otherwise non-public address would therefore be reached from the
deployment's own network: its control-plane database, its cache, a cloud metadata endpoint. A
source of a sandbox org (a demo sandbox, a demo template, or the hosted sandbox org of REQ-1598)
may not resolve to any such address.

One check, :func:`require_public_destination`, is asked at each point a sandbox's source gains or
uses a destination: when it is registered or changed, and when Provisa connects to it -- again,
because the name may resolve differently by then -- including each redirect an HTTP source
follows. It resolves the name and refuses, by name, when ANY address it resolves to is not public.

On a deployment that holds many organizations (``multitenancy: true``, the shared hosted platform),
every org's sources are held to the same check: the deployment's private network carries its
control-plane database, cache and object store, which no org's source may reach. Only a sandbox
org is further held to the address it was checked at (pinning, below); any other org's source is
checked when it is saved and each time Provisa connects. A deployment of one organization (a
dedicated platform) holds only its sandboxes to it: its own org may have private sources.
"""

# Requirements: REQ-2006, REQ-1598

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import socket
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from provisa.core.org_ids import is_sandbox_tier_org
from provisa.core.url_redaction import shown_address  # REQ-1575

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

#: The REQ-1598 hosted sandbox org.
_HOSTED_SANDBOX_ORG = "sandbox"


class PrivateDestinationRefused(PermissionError):
    """A held org's source names a destination that is not on the public internet."""

    code = "sources.private_destination"

    def __init__(self, host: str, address: str) -> None:
        super().__init__(
            f"This org's sources may reach only public addresses; {host!r} is {address}, "
            "which is not one"
        )
        self.params = {"host": host, "address": address}


class PrivateEndpointRefused(PrivateDestinationRefused):
    """A held org's webhook, scheduled trigger, command, Syncing or metadata-export endpoint -- a
    destination that is not a source -- is not on the public internet."""

    code = "egress.private_destination"

    def __init__(self, host: str, address: str) -> None:
        PermissionError.__init__(
            self,
            f"This org may call only public addresses; {host!r} is {address}, which is not one",
        )
        self.params = {"host": host, "address": address}


#: Which refusal a check raises: a source's, or another destination's (:class:`PrivateEndpointRefused`).
Refusal = type[PrivateDestinationRefused]


def confined(org_id: str | None) -> bool:
    """Whether ``org_id`` is a sandbox org: its sources are held to public destinations and to the
    address each was checked at, apart from what its demo declares."""
    return org_id is not None and (is_sandbox_tier_org(org_id) or org_id == _HOSTED_SANDBOX_ORG)


#: The deployment's own org (the API layer says which). Its sources are the operator's, named in
#: the deployment's own configuration -- as a demo's are its template's -- so they are reached
#: wherever they point.
_deployment_org: "Callable[[], str] | None" = None


def set_deployment_org_resolver(resolver: "Callable[[], str]") -> None:
    """Install the deployment's answer to "which org is the deployment's own". Called once, at
    import of the API layer."""
    global _deployment_org
    _deployment_org = resolver


def held(org_id: str | None) -> bool:
    """Whether ``org_id``'s sources are held to public destinations: a sandbox org, or any org but
    the deployment's own on a deployment that holds many organizations."""
    if org_id is None:
        return False
    if confined(org_id):
        return True
    from provisa.core.secrets_providers import many_organisations

    if not many_organisations():
        return False
    if _deployment_org is None:
        raise RuntimeError(
            "Nothing has said which org is the deployment's own. The API layer says it at import "
            "(provisa.api.app)."
        )
    return org_id != _deployment_org()


def _public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def resolve(host: str, port: int | None = None) -> list[str]:
    """Every address ``host`` resolves to now (an IP literal is itself)."""
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        # A name with no address now cannot be shown to be public, and may be given one later.
        raise PrivateDestinationRefused(host, "a name that does not resolve") from exc
    return sorted({str(info[4][0]) for info in infos})


def require_public_destination(
    host: str | None, port: int | None = None, refusal: Refusal = PrivateDestinationRefused
) -> list[str]:
    """The addresses ``host`` resolves to, refused by name (``refusal``) when any is not public.
    A source with no network host (an uploaded file, an embedded store) has nothing to check."""
    if not host:
        return []
    try:
        addresses = resolve(host, port)
    except PrivateDestinationRefused as unresolved:
        if refusal is PrivateDestinationRefused:
            raise
        raise refusal(host, unresolved.params["address"]) from unresolved
    for address in addresses:
        if not _public(ipaddress.ip_address(address)):
            raise refusal(host, address)
    return addresses


# --- what a sandbox org may reach -------------------------------------------------------------
#
# A demo's own sources are the operator's: its template's configuration names them (the demo's
# shared, read-only database is on the deployment's private network by design). Each sandbox org's
# runtime records them when it is built (app._build_org_runtime), and a destination among them is
# reached whatever its address; every other destination must be public.

_demo_destinations: dict[str, frozenset[tuple[str, int | None]]] = {}

# An ordinary org created with the deployment's demo (include_demo) holds the demo's sources, which
# the operator wrote as a template's are: those sources reach what the demo declares. The org's own
# sources are held to public destinations whatever host the demo names (REQ-2006).
_seeded_demo_sources: dict[str, frozenset[str]] = {}

# REQ-1997: the places on the server's own disk a demo's sources name (its shipped files), by
# their real paths. A held org reads those and its own folder, and nothing else on this disk
# (provisa.core.source_uploads.require_own_disk).
_demo_locations: dict[str, frozenset[str]] = {}
#: A glob's wildcard characters, as ``glob.glob`` reads them.
_WILDCARD = re.compile(r"[*?\[]")

#: A network-host source with no host given is reached at this host (schema_common._add_source_pool).
_DEFAULT_HOST = "localhost"
#: A file source's download_from (REQ-2113) is a URL it reads from, as a path or base_url is.
_URL_FIELDS = ("path", "base_url", "download_from")


def _plain(value: object) -> str | None:  # object-ok: any field value a source holds
    """``value`` with any secret reference resolved -- a source may name its host as
    ``${secret:NAME}``, and the address it reaches is the resolved one."""
    if not isinstance(value, str) or not value:
        return None
    from provisa.core.secrets import resolve_secrets

    return str(resolve_secrets(value))


def _host_destination(host: str, port: int | None) -> tuple[str, int | None]:
    """Where a source's ``host`` points: the name and port a URL names (a Qdrant source's host
    is its instance's URL), else the host itself at ``port``."""
    url = _url_destination(host) if "://" in host else None
    return url if url is not None else (host.lower(), port)


def _url_destination(url: str | None) -> tuple[str, int | None] | None:
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme.lower() not in _NETWORK_SCHEMES or not parts.hostname:
        return None
    return parts.hostname.lower(), parts.port


_NETWORK_SCHEMES = ("http", "https", "ftp", "sftp", "s3", "gs", "ws", "wss", "postgresql", "mysql")


def destinations(fields: dict) -> list[tuple[str, int | None]]:
    """Every network destination a source names, from its fields: ``host``/``port``, a URL in
    ``path`` or ``base_url``, and any URL among the values of ``federation_hints`` and ``mapping``
    (an object store's endpoint, a crawl's start). A network source given a port and no host is
    reached at localhost, so that is its destination."""
    found: list[tuple[str, int | None]] = []
    host = _plain(fields.get("host"))
    port = fields.get("port") or None
    if host:
        found.append(_host_destination(host, port))
    elif port:
        found.append((_DEFAULT_HOST, port))
    for name in _URL_FIELDS:
        url = _url_destination(_plain(fields.get(name)))
        if url is not None:
            found.append(url)
    for bag in ("federation_hints", "mapping"):
        for value in _strings(fields.get(bag)):
            url = _url_destination(_plain(value))
            if url is not None:
                found.append(url)
    sql_url = _sql_url_destination(fields.get("federation_hints"))
    if sql_url is not None and sql_url not in found:
        found.append(sql_url)
    return found


def _sql_url_destination(
    hints: object,
) -> tuple[str, int | None] | None:  # object-ok: a source's federation_hints as stored
    """REQ-2191: where a JDBC source's connection URL points. Its scheme is any SQLAlchemy
    dialect's (``mssql+pyodbc://...``), which :func:`_url_destination` does not know as a network
    scheme; a file database's URL points nowhere."""
    if not isinstance(hints, dict):
        return None
    from provisa.jdbc_source.settings import URL, InvalidJdbcSource
    from provisa.jdbc_source.url import destination

    url = _plain(hints.get(URL))
    if url is None or "://" not in url:
        return None
    try:
        return destination(url)
    except InvalidJdbcSource:
        return None  # no URL at all: nothing can be connected to, and the save refuses it


def _strings(node: object) -> list[str]:  # object-ok: any JSON node
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _strings(v)]
    if isinstance(node, (list, tuple)):
        return [s for v in node for s in _strings(v)]
    return []


def set_demo_destinations(org_id: str, sources: list[dict]) -> None:
    """Record what the demo of sandbox org ``org_id`` declares, from its configuration's sources:
    the destinations they reach and the places on the server's own disk they read (REQ-1997)."""
    from provisa.core.source_uploads import real_locations

    _demo_destinations[org_id] = frozenset(d for s in sources for d in destinations(s))
    _demo_locations[org_id] = frozenset(
        # A source given with no type names no path a type reads; its other files still count.
        real
        for s in sources
        for real in real_locations(str(s.get("type", "")), s)
    )


def _glob_names(pattern: str, real_path: str) -> bool:
    """Whether ``real_path`` is a path the glob ``pattern`` matches as ``glob.glob`` reads it: a
    wildcard matches within one directory, and a name starting with '.' only where the pattern's
    segment starts with one too."""
    wanted = pattern.split(os.sep)
    parts = real_path.split(os.sep)
    if len(wanted) != len(parts):
        return False
    for want, part in zip(wanted, parts, strict=True):
        if not _WILDCARD.search(want):
            if want != part:
                return False
        elif not fnmatch.fnmatchcase(part, want) or (
            part.startswith(".") and not want.startswith(".")
        ):
            return False
    return True


def declared_location(org_id: str, real_path: str) -> bool:
    """Whether ``real_path`` is a place on the server's own disk ``org_id``'s demo declares: one
    of its declared places, or a file a declared glob matches (a Logs source's, REQ-1996)."""
    declared = _demo_locations.get(org_id, frozenset())
    return real_path in declared or any(
        _glob_names(place, real_path) for place in declared if _WILDCARD.search(place)
    )


def set_seeded_demo(org_id: str, sources: list) -> None:
    """Record, for the ordinary org ``org_id`` created with the deployment's demo, the demo's
    sources and the destinations they declare (:data:`_seeded_demo_sources`)."""
    set_demo_destinations(org_id, [source_fields(s) for s in sources])
    _seeded_demo_sources[org_id] = frozenset(s.id for s in sources)


def forget(org_id: str) -> None:
    _demo_destinations.pop(org_id, None)
    _seeded_demo_sources.pop(org_id, None)
    _demo_locations.pop(org_id, None)


def _own_beside_a_seeded_demo(org: str, source_id: str | None) -> bool:
    """Whether ``source_id`` is an ordinary org's own source beside the demo it was seeded with."""
    seeded = _seeded_demo_sources.get(org)
    return seeded is not None and not confined(org) and source_id not in seeded


def _org(org_id: str | None) -> str | None:
    if org_id is not None:
        return org_id
    from provisa.core.request_context import current_org

    return current_org.get(None)


def held_here(org_id: str | None = None) -> bool:
    """Whether the sources of ``org_id`` (the bound org when None) are held (:func:`held`)."""
    return held(_org(org_id))


def require_allowed(
    host: str,
    port: int | None,
    org_id: str | None = None,
    refusal: Refusal = PrivateDestinationRefused,
) -> None:
    """Refuse, by name, ``host`` for a held org (:func:`held`) unless its demo declares it or every
    address it resolves to is public. Any other org reaches what it names."""
    org = _org(org_id)
    if not held(org):
        return
    assert org is not None
    if (host.lower(), port) in _demo_destinations.get(org, frozenset()):
        return
    require_public_destination(host, port, refusal)


def require_url_allowed(
    url: str, org_id: str | None = None, refusal: Refusal = PrivateDestinationRefused
) -> None:
    """:func:`require_allowed` for the host and port ``url`` names, any secret reference in it
    resolved first: what a held org's webhook, scheduled trigger, Syncing or metadata-export
    endpoint calls is held to public destinations as a source's is (REQ-2006, amended
    2026-11-16), when it is saved and at each call (:func:`http_event_hooks`). A URL that names no
    host cannot be shown to be public, so a held org is refused it."""
    org = _org(org_id)
    if not held(org):
        return
    plain = _plain(url) or ""
    parts = urlsplit(plain)
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        raise refusal(plain, "a URL with no valid port") from None
    if not host:
        raise refusal(plain, "a URL that names no host")
    require_allowed(host, port, org, refusal)


def require_endpoint_url_allowed(url: str, org_id: str | None = None) -> None:
    """:func:`require_url_allowed` for a destination that is not a source -- a webhook, a
    scheduled trigger, a Syncing or metadata-export endpoint -- refused as one
    (:class:`PrivateEndpointRefused`)."""
    require_url_allowed(url, org_id, PrivateEndpointRefused)


def require_source_allowed(fields: dict, org_id: str | None = None) -> None:
    """:func:`require_allowed` for every destination a source names (:func:`destinations`)."""
    org = _org(org_id)
    if not held(org):
        return
    for host, port in destinations(fields):
        require_allowed(host, port, org)


def source_fields(source: object) -> dict:  # object-ok: a Source (models import cycle)
    """The address-bearing fields of a registered :class:`provisa.core.models.Source`, with
    its type and its sentinel marker: what says where it reads from (REQ-2006, REQ-1997)."""
    return {
        "type": str(getattr(source.type, "value", source.type)),  # type: ignore[attr-defined]
        "sentinel_path": getattr(source, "sentinel_path", None),
        "host": source.host,  # type: ignore[attr-defined]
        "port": source.port,  # type: ignore[attr-defined]
        "path": source.path,  # type: ignore[attr-defined]
        "download_from": source.download_from,  # type: ignore[attr-defined]
        "base_url": source.base_url,  # type: ignore[attr-defined]
        "federation_hints": source.federation_hints,  # type: ignore[attr-defined]
        "mapping": source.mapping,  # type: ignore[attr-defined]
    }


def http_event_hooks(
    org_id: str | None = None, refusal: Refusal = PrivateDestinationRefused
) -> dict:
    """httpx event hooks that check each request a held org's source makes -- every redirect
    is a request of its own -- and send it to the address checked (:func:`_pin_request`). Empty
    for any other org."""
    org = _org(org_id)
    if not held(org):
        return {}

    assert org is not None

    async def _acheck(request: "httpx.Request") -> None:
        _pin_request(request, org, refusal)

    return {"request": [_acheck]}


def endpoint_event_hooks(org_id: str | None = None) -> dict:
    """:func:`http_event_hooks` for a destination that is not a source (a webhook, a trigger, a
    command, a Syncing or metadata-export endpoint): refused as one (:class:`PrivateEndpointRefused`)."""
    return http_event_hooks(org_id, PrivateEndpointRefused)


def http_sync_event_hooks(
    org_id: str | None = None, refusal: Refusal = PrivateDestinationRefused
) -> dict:
    """:func:`http_event_hooks` for a synchronous ``httpx.Client``."""
    org = _org(org_id)
    if not held(org):
        return {}

    assert org is not None

    def _check(request: "httpx.Request") -> None:
        _pin_request(request, org, refusal)

    return {"request": [_check]}


def endpoint_sync_event_hooks(org_id: str | None = None) -> dict:
    """:func:`endpoint_event_hooks` for a synchronous ``httpx.Client``."""
    return http_sync_event_hooks(org_id, PrivateEndpointRefused)


def checked_get(
    url: str,
    *,
    timeout: float,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
) -> "httpx.Response":
    """``httpx.get(url, headers=headers, params=params, follow_redirects=True)``, with every
    hop of a sandbox org's request checked (:func:`http_sync_event_hooks`), and ``headers`` sent
    to ``url``'s own host alone (:mod:`provisa.security.redirects`)."""
    import httpx

    from provisa.security.redirects import credential_hooks

    hooks = credential_hooks(url, headers or {}, http_sync_event_hooks(), sync=True)
    with httpx.Client(timeout=timeout, follow_redirects=True, event_hooks=hooks) as client:
        return client.get(url, headers=headers, params=params)


def pinned_address(
    server_address: str, org_id: str | None = None, refusal: Refusal = PrivateDestinationRefused
) -> tuple[str, str]:
    """A ``host:port`` target (a gRPC channel's) as a sandbox org dials it: ``(target, name)``,
    the target carrying the checked address and the name kept for TLS. Any other org's is
    itself."""
    host, _, port = server_address.rpartition(":")
    if not host:
        host, port = server_address, ""
    name = host.strip("[]")
    address = pin(name, int(port) if port.isdigit() else None, org_id, refusal)
    if address == name:
        return server_address, name
    literal = f"[{address}]" if ":" in address else address
    return (f"{literal}:{port}" if port else literal), name


def pinned_url(url: str, org_id: str | None = None) -> tuple[str, str]:
    """``url`` as a held org connects to it, for a client that resolves its own host (a Qdrant
    client): ``(url, name)``, the URL carrying the address its check resolved and the name kept
    for Host and TLS (:func:`named_request_hooks`). Any other org's, and a demo's own, is itself."""
    parts = urlsplit(url)
    try:
        name, port = parts.hostname, parts.port
    except ValueError:
        raise PrivateDestinationRefused(shown_address(url), "a URL with no valid port") from None
    if not name:
        raise PrivateDestinationRefused(shown_address(url), "a URL that names no host")
    address = pin(name, port, org_id)
    if address == name:
        return url, name
    literal = f"[{address}]" if ":" in address else address
    netloc = f"{literal}:{port}" if port else literal
    if parts.username or parts.password:
        netloc = parts.netloc.rpartition("@")[0] + "@" + netloc
    return parts._replace(netloc=netloc).geturl(), name


def named_request_hooks(name: str, address_url: str) -> dict:
    """httpx event hooks for a synchronous client built on ``address_url`` (:func:`pinned_url`):
    each request to its address is sent with ``name`` for the Host header and TLS. A request to
    any other host is refused: it would resolve its own address."""
    address = urlsplit(address_url).hostname
    if address == name:
        return {}

    def _name(request: "httpx.Request") -> None:
        url = request.url
        if url.host != address:
            raise PrivateDestinationRefused(url.host, "not the address the check resolved")
        request.headers["Host"] = f"{name}:{url.port}" if url.port else name
        request.extensions["sni_hostname"] = name

    return {"request": [_name]}


# --- pinning: the address checked is the address connected to ----------------------------------
#
# A name checked and then resolved again by whoever connects could resolve elsewhere by then (DNS
# rebinding). For a sandbox org, every connection is therefore made to the address the check
# resolved: a source's host is replaced by that address before its connection is built, an HTTP
# request is sent to that address with its own name kept for the Host header and for TLS (each
# redirect hop the same), and a gRPC channel dials it with its name kept for TLS. A source whose
# connection reads its address from somewhere that cannot be pinned -- a URL handed to the engine's
# own readers, a service the engine reaches through a child process -- is refused, by name, unless
# its demo declares the destination.

#: Source types whose connection, on every engine, takes its network address from ``host`` alone.
#: (ClickHouse is not one: the DuckDB engine reaches it over HTTP, whose redirects it follows
#: itself.)
#: A JDBC source's network URL is one (REQ-2191): its driver connects at the checked
#: address in place of the URL's host, and a held org's URL carries no option naming another.
PINNABLE_TYPES = frozenset(
    {"postgresql", "mysql", "mariadb", "sqlserver", "oracle", "firebird", "jdbc"}
)


class UnpinnableDestinationRefused(PermissionError):
    """A sandbox's source would be reached by a connection that resolves its own address."""

    code = "sources.unpinnable_destination"

    def __init__(self, source_type: str, host: str) -> None:
        super().__init__(
            f"A sandbox's {source_type} source cannot be held to the address it was checked "
            f"at, so it may not reach {host!r}"
        )
        self.params = {"type": source_type, "host": host}


def _declared(org: str, host: str, port: int | None) -> bool:
    return (host.lower(), port) in _demo_destinations.get(org, frozenset())


def pin(
    host: str,
    port: int | None,
    org_id: str | None = None,
    refusal: Refusal = PrivateDestinationRefused,
) -> str:
    """The address to connect to for ``host``: for a held org, a checked address it resolves
    to (a demo's own destinations are connected to by name); for any other org, ``host``."""
    org = _org(org_id)
    if not held(org):
        return host
    assert org is not None
    if _declared(org, host, port):
        return host
    return require_public_destination(host, port, refusal)[0]


def pin_host(host: str, port: int | None, source_type: str, org_id: str | None = None) -> str:
    """The host a source's connection is made to (:func:`pin`), checked first
    (:func:`require_allowed`). A host given as a URL is checked by the name and port it names,
    and connected to by that URL, which cannot be held to the address checked: for a sandbox org
    it may reach only a destination its demo declares."""
    if "://" not in host:
        require_allowed(host, port, org_id)
        return pin(host, port, org_id)
    name, url_port = _host_destination(host, port)
    require_allowed(name, url_port, org_id)
    org = _org(org_id)
    if not confined(org):
        return host
    assert org is not None
    if not _declared(org, name, url_port):
        raise UnpinnableDestinationRefused(source_type, name)
    return host


def _pinnable_destination(fields: dict, source_type: str) -> list[tuple[str, int | None]]:
    """The destination a pinnable source's connection takes its address from: its ``host``, or
    a JDBC source's URL host (REQ-2191)."""
    from provisa.jdbc_source import SOURCE_TYPE as JDBC_SOURCE

    if source_type == JDBC_SOURCE:
        url = _sql_url_destination(fields.get("federation_hints"))
        return [] if url is None else [url]
    return destinations({"host": fields.get("host"), "port": fields.get("port")})


def require_connectable(
    fields: dict, source_type: str, org_id: str | None = None, *, source_id: str | None = None
) -> str | None:
    """Refuse, by name, a held org's source (:func:`held`) that names a destination its demo does
    not declare and that is not public, or a sandbox org's that cannot be held to the address it
    is checked at; the checked address its host is to be connected at, when there is one to pin.
    None for any other org's source, and for one whose destinations are all its demo's own."""
    org = _org(org_id)
    if not held(org):
        return None
    assert org is not None
    # REQ-1997: nor may it read the server's own disk outside its folder and its demo's files.
    from provisa.core.source_uploads import require_source_own_disk

    require_source_own_disk(source_type, fields, org)
    if _own_beside_a_seeded_demo(org, source_id):
        # Not one of the demo's: every destination it names must be public, the demo's included.
        for host, port in destinations(fields):
            require_public_destination(host, port)
        return None
    require_source_allowed(fields, org)
    undeclared = [d for d in destinations(fields) if not _declared(org, *d)]
    if not undeclared:
        return None
    host_only = _pinnable_destination(fields, source_type)
    if source_type not in PINNABLE_TYPES or undeclared != host_only:
        if not confined(org):
            # Not a sandbox: checked here and at each connection, not pinned (module docstring).
            return None
        raise UnpinnableDestinationRefused(source_type, undeclared[0][0])
    host, port = host_only[0]
    return pin(host, port, org)


def pinned_source(
    source: object, org_id: str | None = None
) -> object:  # object-ok: a Source (models import cycle)
    """``source`` as a sandbox org connects to it: its host replaced by its checked address
    (:func:`require_connectable`). Any other org's source is itself."""
    org = _org(org_id)
    if not held(org):
        return source
    source_type = str(getattr(source.type, "value", source.type))  # type: ignore[attr-defined]
    address = require_connectable(
        source_fields(source),
        source_type,
        org,
        source_id=source.id,  # type: ignore[attr-defined]
    )
    if address is None or source_type == "jdbc":
        # REQ-2191: a JDBC source's driver connects at the checked address itself.
        return source
    return source.model_copy(update={"host": address})  # type: ignore[attr-defined]


def _pin_request(
    request: "httpx.Request", org: str, refusal: Refusal = PrivateDestinationRefused
) -> None:
    """Send ``request`` to its host's checked address, keeping the name for Host and TLS."""
    url = request.url
    host, port = url.host, url.port
    address = pin(host, port, org, refusal)
    if address == host:
        return
    request.headers["Host"] = url.netloc.decode("ascii")
    request.extensions["sni_hostname"] = host
    request.url = url.copy_with(host=address)
