# Copyright (c) 2026 Kenneth Stott
# Canary: 4d3f3c3c-1119-48e6-80b3-1c599c395f3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a saved secret may be sent, and the one place that decides it.

A secret entered in the credentials form Polly opens is saved for the hosts the form named
(``secrets_store.host``) and is held to them (REQ-2457 rule 4). Two readings of one comparison:

- AT USE: the vault gives a held secret's value only to a use that says where it sends it, and only
  when every host it names is one the secret is held to (:func:`require_held_to`, asked by
  ``secrets_store.StoredSecretsProvider``). A use that says nothing is refused, by name, so a route
  nobody thought of sends nothing. A setting says it by being a :class:`SentTo` (every reference of
  a ``Source`` is one); a call that knows its address says it with :func:`sending_to`.
- AT A SAVE: :func:`used_elsewhere` finds the same uses before anything is written, so the person
  can be asked. Their yes adds the host to the secret's own (``secrets_store.also_for``), which is
  what lets a refresh with nobody present use it.

Every address among the settings counts, wherever it is. One that cannot be read as a host is
refused by the name of its field (:class:`UnreadableAddress`), and so is an address written into a
setting that is none (``database: "x;Address=other.example"``), which a driver would read.
"""

# Requirements: REQ-2457

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml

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
#: The words that name a host in a driver's connection text, or among the hints a driver is given.
#: Compared without spaces, underscores and case.
_HOST_PARAMETERS = frozenset(
    {
        "host",
        "hostaddr",
        "hostname",
        "server",
        "servername",
        "address",
        "addr",
        "networkaddress",
        "datasource",
        "failoverpartner",
        "proxy",
        "proxyhost",
        "proxyserver",
        "proxyservername",
        "socksproxyhost",
    }
)
#: Settings a driver is given by name, beside the source's own.
_DRIVER_SETTINGS = frozenset({"federation_hints", "cdc"})
#: Settings that hold a statement or prose: what looks like ``host = 'x'`` in one is no connection.
_STATEMENTS = frozenset(
    {"sql", "query", "statement", "query_template", "expression", "code", "description"}
)
#: Schemes whose authority is a store's name and no host: shown with the scheme.
_STORE_SCHEMES = frozenset(
    {"s3", "s3a", "s3n", "gs", "az", "abfs", "abfss", "wasb", "wasbs", "gdrive", "onedrive"}
)
_SCHEME = re.compile(r"(?:jdbc:)?([A-Za-z][A-Za-z0-9+.\-]*)://")
#: An address inside other text, to where its authority ends.
_ADDRESS_WITHIN = re.compile(r"(?:jdbc:)?[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'<>]*")
_PARAMETER = re.compile(r"(?:^|[;&?,\s])\s*([A-Za-z][A-Za-z_ ]*?)\s*=\s*([^;&\s]*)")
_HOST = re.compile(r"[a-z0-9_](?:[a-z0-9_.\-]*[a-z0-9_])?")
_SPACE = re.compile(r"[\s\x00-\x1f\x7f]+")
#: ``${secret:NAME}``, as the resolver reads one (provisa.core.secrets).
_ORG_SECRET = re.compile(r"\$\{secret:([^}#]+)(?:#[^}]*)?\}")
#: The hosts of one secret, as its row keeps them: no host has a line break in it.
_SEPARATOR = "\n"


KAGGLE = "kaggle"

#: One use of settings that may name secrets: what they are settings of (what stands for its host
#: when none of them is an address) and the settings.
Use = tuple[str, Mapping[str, Any]]


class UnreadableAddress(ValueError):
    """An address among the settings cannot be read, so where a secret goes cannot be told."""

    code = "secrets.unreadable_address"

    def __init__(self, field: str) -> None:
        super().__init__(
            f"{field!r} holds an address that cannot be read as a host, so a secret saved for "
            f"one host is not sent there. Write the host itself in {field!r}, or put the address "
            "in the field that is for it."
        )
        self.field = field
        self.params = {"field": field}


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


def _host_parameters(text: str) -> list[str]:
    """The hosts ``name=value`` pairs in a driver's connection text name."""
    return [
        value.strip()
        for name, value in _PARAMETER.findall(text)
        if re.sub(r"[ _]", "", name).lower() in _HOST_PARAMETERS and value.strip()
    ]


def hosts_of(address: str) -> list[str]:
    """The hosts ``address`` names: a URL's, a ``host:port``, a comma-separated list of either,
    and one a parameter of it names. One that cannot be read is given as written, without the
    user name, password and parameters an address may carry; an address that can be read two ways
    gives both."""
    found = _SCHEME.match(address)
    if found is None and re.search(r"[;=]", re.split(r"[/?#]", address, maxsplit=1)[0]):
        return [_SPACE.sub(" ", address)]  # connection text, which no field for a host holds
    scheme = found.group(1).lower() if found else ""
    rest = address[found.end() :] if found else address
    authorities = {re.split(r"[/?#]", rest, maxsplit=1)[0].rpartition("@")[2].split(";")[0]}
    if address.startswith("jdbc:"):
        # A jdbc: address keeps its parameters after a ";", where a password may hold an "@".
        authorities.add(re.split(r"[/?#;]", rest, maxsplit=1)[0].rpartition("@")[2])
    named = [part for value in _host_parameters(rest) for part in value.split(",") if part]
    if scheme in _STORE_SCHEMES:
        return [f"{scheme}://{_SPACE.sub(' ', a)}" for a in sorted(authorities)] + named
    out = []
    for authority in [*sorted(authorities), *named]:
        for i, part in enumerate(p.strip() for p in authority.split(",")):
            if not part or (i > 0 and part.isdigit() and int(part) < 65536):
                continue  # SQL Server writes a port after a comma
            host = _host(part)
            out.append(_SPACE.sub(" ", part) if host is None else host)
    return out


def is_readable(host: str) -> bool:
    """Whether ``host`` (one of :func:`hosts_of`) is a host or a store, and not text that could not
    be read as either."""
    scheme, separator, name = host.partition("://")
    if separator:
        return scheme in _STORE_SCHEMES and _HOST.fullmatch(name.lower()) is not None
    if ":" in host:
        return _host(f"[{host}]") == host
    return _host(host) == host


def _addresses(name: str, value: Any, *, driver: bool = False) -> Iterator[tuple[str, str]]:
    """Each address among the settings, with the field it is in. Raises
    :class:`UnreadableAddress` for one written into a setting that is no address."""
    if isinstance(value, Mapping):
        for key, held in value.items():
            # A brand's setup (its shop, its instance) decides the address it is reached at.
            in_setup = name == "setup"
            yield from _addresses(
                "host" if in_setup else str(key), held, driver=name in _DRIVER_SETTINGS
            )
    elif isinstance(value, (list, tuple)):
        for held in value:
            yield from _addresses(name, held, driver=driver)
    elif isinstance(value, str) and value.strip():
        word = name.lower()
        if word in _NAMES_ONLY:
            return
        from provisa.core.secrets import expand_scope

        text = expand_scope(value.strip())
        named = (
            word in _ADDRESS_FIELDS
            or word.endswith(("_url", "_uri"))
            or (driver and re.sub(r"[ _]", "", word) in _HOST_PARAMETERS)
        )
        if named or _SCHEME.match(text):
            yield name, text
            return
        within = _ADDRESS_WITHIN.findall(text)
        for address in within:
            yield name, address
        if word not in _STATEMENTS and (("://" in text and not within) or _host_parameters(text)):
            raise UnreadableAddress(name)


def destinations(service: str, settings: Mapping[str, Any]) -> list[str]:
    """Every host a source with ``settings`` connects to, sorted. ``service`` (its brand, else its
    type) stands for one whose settings name no address: MotherDuck, Athena, GitHub. Raises
    :class:`UnreadableAddress` for an address that is not a host."""
    hosts = set()
    for field, address in _addresses("", settings):
        read = hosts_of(address)
        if not read or not all(is_readable(h) for h in read):
            raise UnreadableAddress(field)
        hosts.update(read)
    return sorted(hosts) or [service]


def service_of(source_type: str, hints: Any) -> str:
    """What a source without an address is a source of: the brand it records, else its type. A
    source staged from a Kaggle dataset sends its token to Kaggle, whatever its type."""
    if isinstance(hints, Mapping) and hints.get("kaggle_owner"):
        return KAGGLE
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

    def said(self) -> str:
        return (
            f"{self.reference} was saved for {', '.join(self.saved_for)}; this would send it to "
            f"{', '.join(self.used_for)}."
        )


class HeldElsewhere(ValueError):
    """A use of a secret that would send it to a host it is not held to, or that does not say
    where it sends it. Nothing was sent. The message names the secret and the hosts, no value."""

    code = "secrets.other_host"

    def __init__(self, name: str, saved_for: Iterable[str], used_for: Iterable[str]) -> None:
        self.use = OtherHost(name, f"${{secret:{name}}}", tuple(saved_for), tuple(used_for))
        super().__init__(
            f"{self.use.said()} Nothing was sent: save it again where it is used, which asks."
            if self.use.used_for
            else f"{self.use.reference} was saved for {', '.join(self.use.saved_for)}, and this "
            "use of it does not say where it sends it. Nothing was sent."
        )
        self.params = {"uses": [self.use.as_dict()]}


# ---------------------------------------------------------------- where a reference is sent


class SentTo(str):
    """A setting that names a secret, knowing the settings it is one of: where it is sent is read
    from them when it is resolved. Text in every other way."""

    service: str
    settings: Mapping[str, Any]

    @classmethod
    def of(cls, text: str, service: str, settings: Mapping[str, Any]) -> "SentTo":
        made = cls(text)
        made.service, made.settings = service, settings
        return made


def _as_text(dumper: Any, value: SentTo) -> Any:
    return dumper.represent_str(str(value))


yaml.SafeDumper.add_representer(SentTo, _as_text)
yaml.Dumper.add_representer(SentTo, _as_text)


def sent_with(service: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    """``settings`` with every reference to a secret in them a :class:`SentTo`. ``service``: as
    :func:`destinations`'s."""

    def marked(value: Any) -> Any:
        if isinstance(value, Mapping):
            out = {k: marked(v) for k, v in value.items()}
            # A code source's secrets, named without the reference around them.
            if isinstance(named := value.get("secrets"), (list, tuple)):
                out["secrets"] = [SentTo.of(str(n), service, settings) for n in named]
            elif isinstance(named, Mapping):
                out["secrets"] = {
                    SentTo.of(str(n), service, settings): marked(v) for n, v in named.items()
                }
            return out
        if isinstance(value, (list, tuple)):
            return [marked(v) for v in value]
        if isinstance(value, str) and _ORG_SECRET.search(value):
            return SentTo.of(value, service, settings)
        return value

    return {k: marked(v) for k, v in settings.items()}


#: Where the call being prepared goes: each (service, settings) that says it. Read as hosts only
#: for a secret that is held to some (:func:`require_held_to`). Empty: nothing has said.
_going_to: ContextVar[tuple[Use, ...]] = ContextVar("provisa_secret_going_to", default=())
#: Inside a use that sends nothing anywhere.
_kept_here: ContextVar[bool] = ContextVar("provisa_secret_kept_here", default=False)


@contextmanager
def _also_to(service: str, settings: Mapping[str, Any]) -> Iterator[None]:
    token = _going_to.set((*_going_to.get(), (service, settings)))
    try:
        yield
    finally:
        _going_to.reset(token)


def sending_to(service: str, **addresses: Any) -> AbstractContextManager[None]:
    """For the block, what is resolved is sent to the hosts ``addresses`` name (as settings, by
    field name), else to ``service``; beside where a :class:`SentTo` says it goes."""
    return _also_to(service, addresses)


@contextmanager
def sending_nowhere() -> Iterator[None]:
    """For the block, what is resolved leaves this process for nobody: it is what central redaction
    looks for, or what a signature is made with."""
    token = _kept_here.set(True)
    try:
        yield
    finally:
        _kept_here.reset(token)


@contextmanager
def resolving(written: str) -> Iterator[None]:
    """For the block, ``written`` is being resolved: it says itself where it is sent when it is a
    :class:`SentTo`, or an address that holds its own credential."""
    if isinstance(written, SentTo):
        with _also_to(written.service, written.settings):
            yield
    elif _SCHEME.match(written):
        with _also_to("", {"url": written}):
            yield
    else:
        yield


def require_sendable(service: str, credential: Any, **addresses: Any) -> None:
    """Refuse a credential whose references are held to other hosts than ``addresses`` name, found
    while its source is prepared (a spec that names its own servers). Called with the vault bound,
    as the call it stands for is."""
    from provisa.core.secrets import resolve_secrets

    with sending_to(service, **addresses):
        for name in names_in(credential):
            resolve_secrets(f"${{secret:{name}}}")


def of_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A ``sources`` row whose references know where the source sends them, for a reader that
    makes no ``Source`` of it (whose own do)."""
    return sent_with(service_of(str(row["type"]), row.get("federation_hints")), row)


def _item_service(section: str, item: Mapping[str, Any]) -> str:
    """What an item of a configuration's section is one of, as the call it is used in says it."""
    if section == "sources":
        return service_of(str(item.get("type")), item.get("federation_hints"))
    if section == "vector_models":
        return str(item.get("provider"))
    if section == "ai_endpoints":
        return str(item.get("id"))
    return section


def config_uses(data: Mapping[str, Any]) -> list[Use]:
    """Everything a configuration connects to, each with its own settings: every item of a list
    (a source, a webhook, an AI endpoint), every mail provider, and every other section whole."""
    uses: list[Use] = []
    for section, held in data.items():
        if section == "mail" and isinstance(held, Mapping):
            uses += [(name, own) for name, own in held.items() if isinstance(own, Mapping)]
        elif isinstance(held, (list, tuple)):
            uses += [(_item_service(section, i), i) for i in held if isinstance(i, Mapping)]
        else:
            uses.append((section, held if isinstance(held, Mapping) else {section: held}))
    return uses


def config_sent(data: Mapping[str, Any]) -> dict[str, Any]:
    """``data`` with each reference of its :func:`config_uses` a :class:`SentTo`."""

    def said(section: str, held: Any) -> Any:
        if isinstance(held, (list, tuple)):
            return [
                sent_with(_item_service(section, i), i) if isinstance(i, Mapping) else i
                for i in held
            ]
        if section == "mail" and isinstance(held, Mapping):
            return {k: sent_with(k, v) if isinstance(v, Mapping) else v for k, v in held.items()}
        if isinstance(held, Mapping):
            return sent_with(section, held)
        return sent_with(section, {section: held})[section]

    return {section: said(section, held) for section, held in data.items()}


def require_held_to(name: str, held_to: Iterable[str]) -> None:
    """Refuse the value of ``name``, held to ``held_to``, to a use that sends it elsewhere."""
    if _kept_here.get():
        return
    saved_for = tuple(held_to)
    going_to = {host for service, said in _going_to.get() for host in destinations(service, said)}
    if not going_to:
        raise HeldElsewhere(name, saved_for, ())
    others = sorted(going_to.difference(saved_for))
    if others:
        raise HeldElsewhere(name, saved_for, others)


async def used_elsewhere(admin_db: "Database", org_id: str, uses: Iterable[Use]) -> list[OtherHost]:
    """The secrets ``uses`` refer to that are held to other hosts than the ones each connects to,
    each secret once. A secret with no host was not saved through the form and is held to none.
    Raises :class:`UnreadableAddress` when a held one goes to an address that cannot be read."""
    from provisa.core import secrets_store

    named = [(names, use) for use in uses if (names := names_in(use[1]))]
    if not named:
        return []
    listed = await secrets_store.listing(admin_db, org_id, owner_id=secrets_store.ORG_OWNER)
    held = {i.name: (i.reference, read_kept(i.host)) for i in listed if i.host is not None}
    elsewhere: dict[str, set[str]] = {}
    for names, (service, settings) in named:
        for name in names & held.keys():
            others = set(destinations(service, settings)).difference(held[name][1])
            if others:
                elsewhere.setdefault(name, set()).update(others)
    return [
        OtherHost(name, held[name][0], tuple(held[name][1]), tuple(sorted(others)))
        for name, others in sorted(elsewhere.items())
    ]
