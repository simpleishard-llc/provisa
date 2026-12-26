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
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_plus

import yaml

from provisa.core.secret_address import HOST_PARAMETERS, read, snowflake_host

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
#: Settings a driver is given by name, beside the source's own.
_DRIVER_SETTINGS = frozenset({"federation_hints", "cdc"})
#: Settings that hold a statement or prose: what looks like ``host = 'x'`` in one is no connection.
_STATEMENTS = frozenset(
    {"sql", "query", "statement", "query_template", "expression", "code", "description"}
)
_SCHEME = re.compile(r"(?:jdbc:)?([A-Za-z][A-Za-z0-9+.\-]*)://")
#: An address inside other text, to where its authority ends.
_ADDRESS_WITHIN = re.compile(r"(?:jdbc:)?[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'<>]*")
_PARAMETER = re.compile(r"(?:^|[;&?,\s{(])\s*([A-Za-z%][A-Za-z0-9%_ ]*?)\s*=\s*([^;&\s)}]*)")
#: What an Oracle service is named by: anything else is read by the driver as part of its address.
_ORACLE_SERVICE = re.compile(r"[\w.$#\-]*")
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
    return stored.split(_SEPARATOR) if stored else []


#: What a secret's row holds for one held to no host. No host is written so.
UNHELD = "*"


def held_to(stored: str | None) -> tuple[str, ...] | None:
    """The hosts a secret's row holds it to, or None for one held to none."""
    if stored is None or stored == UNHELD:
        return None
    return tuple(read_kept(stored))


def _host_parameters(text: str) -> list[str]:
    """The hosts ``name=value`` pairs in a driver's connection text name, a name decoded as the
    driver decodes it."""
    return [
        value.strip()
        for name, value in _PARAMETER.findall(text)
        if re.sub(r"[ _]", "", unquote_plus(name)).lower() in HOST_PARAMETERS and value.strip()
    ]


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
            or (driver and re.sub(r"[ _]", "", word) in HOST_PARAMETERS)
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
    """Every host a source with ``settings`` connects to, sorted, each read as its driver reads it
    (``provisa.core.secret_address``). ``service`` (its brand, else its type) stands for one whose
    settings name no address: MotherDuck, Athena, GitHub. Raises :class:`UnreadableAddress` for an
    address that cannot be read for certain."""
    if isinstance(service, CodeOf):
        return [str(service)]
    if isinstance(service, CodeUnread):
        raise UnreadableCode(str(service))
    settings = _as_driver_reads(service, settings)
    hosts = set()
    for field, address in _addresses("", settings):
        read_ = read(address)
        if not read_:
            raise UnreadableAddress(field)
        hosts.update(read_)
    if not hosts and ":" in service:
        raise UnreadableAddress("brand")  # a brand is a name, never an address of its own
    return sorted(hosts) or [service]


def _as_driver_reads(service: str, settings: Mapping[str, Any]) -> Mapping[str, Any]:
    """``settings`` with what a driver makes of them where it is not what they say: a Snowflake
    account is reached at its address under Snowflake's domain, and an Oracle service is written
    into the address the driver connects to."""
    if service == "oracle" and not _ORACLE_SERVICE.fullmatch(str(settings.get("database") or "")):
        raise UnreadableAddress("database")
    if service != "snowflake":
        return settings
    hints = dict(settings.get("federation_hints") or {})
    account = str(hints.pop("account", None) or settings.get("host") or "")
    if account and not re.fullmatch(r"[A-Za-z0-9_.\-]+", account):
        raise UnreadableAddress("account")
    return {
        **settings,
        "federation_hints": hints,
        "host": snowflake_host(account) if account else "",
    }


def service_of(source_type: str, hints: Any) -> str:
    """What a source without an address is a source of: the brand it records, else its type. A
    source staged from a Kaggle dataset sends its token to Kaggle, whatever its type."""
    if isinstance(hints, Mapping) and hints.get("kaggle_owner"):
        return KAGGLE
    brand = hints.get("brand") if isinstance(hints, Mapping) else None
    return brand if isinstance(brand, str) and brand else source_type


class CodeOf(str):
    """Where a code source's secrets go: to its code itself, named by the source and a digest of
    what defines the code, its content hash included (REQ-2457). No setting says where code sends a
    value, so its addresses are not read; a yes is for this source with this code, and other code,
    a changed code directory, a moved Git ref or another source asks again. Only :func:`code_of`
    makes one, so no brand or hint can spell it."""


#: What a code source's mapping holds that changes nowhere its code sends: the secrets it names
#: (each held on its own), its model cost cap and its worker count. Its settings are part of the
#: code: the code reads them to know where to send (``services.reads_with``), so a yes for the code
#: pointed at one remote is no yes for it pointed at another.
_NOT_THE_CODE = frozenset({"secrets", "llm", "workers"})
_CODE_TEXT = re.compile(r"code:(.+)@[0-9a-f]{64}")


def code_of(source_type: str, source_id: str, mapping: Any) -> CodeOf | None:
    """The destination of a source of ``source_type`` whose code a user wrote, or None for any other
    source. A built-in code source runs Provisa's own code, which sends to the addresses it is
    given, so it is read by them."""
    import hashlib
    import json

    from provisa.codesource.languages import LANGUAGES

    if source_type not in LANGUAGES:
        return None
    held = mapping if isinstance(mapping, Mapping) else {}
    defining = {str(k): v for k, v in held.items() if k not in _NOT_THE_CODE}
    written = json.dumps([source_type, defining], sort_keys=True, default=str)
    return CodeOf(f"code:{source_id}@{hashlib.sha256(written.encode()).hexdigest()}")


class CodeUnread(str):
    """A code source whose code directory was refused, as the refusal says: where its secrets go
    cannot be told (:class:`UnreadableCode`)."""


class UnreadableCode(UnreadableAddress):
    """A code source's code directory cannot be read, so where its secrets go cannot be told."""

    code = "secrets.unreadable_code"

    def __init__(self, refusal: str) -> None:
        ValueError.__init__(
            self, f"{refusal}. A secret is not sent to code that cannot be read as it is now."
        )
        self.field = "code"
        self.params = {"field": "code", "refusal": refusal}


def code_source_of(destination: str) -> str | None:
    """The source whose code ``destination`` is, or None for a host."""
    found = _CODE_TEXT.fullmatch(destination)
    return found.group(1) if found else None


def shown(destination: str) -> str:
    """A destination as the person reads it: a host as written, a code source's code in words."""
    source = code_source_of(destination)
    return destination if source is None else f"the code of source {source!r} itself"


def source_service(source_type: str, hints: Any, source_id: str, mapping: Any) -> str:
    """:func:`service_of` for a source whose id and mapping are known: its code for a code source."""
    return code_of(source_type, source_id, mapping) or service_of(source_type, hints)


#: Where a source (its id and its row or item) sends its secrets.
SourceService = Callable[[Any, Mapping[str, Any]], str]


def _source_service_of(source_id: Any, row: Mapping[str, Any]) -> str:
    """:func:`source_service` of a source's row or configuration item, as it is stored."""
    return source_service(
        str(row.get("type")), row.get("federation_hints"), str(source_id), row.get("mapping")
    )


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

    def saved(self) -> str:
        return ", ".join(map(shown, self.saved_for)) or "nothing yet"

    def said(self) -> str:
        return (
            f"{self.reference} was saved for {self.saved()}; this would give it to "
            f"{', '.join(map(shown, self.used_for))}."
        )


class HeldElsewhere(ValueError):
    """A use of a secret that would send it to a host it is not held to, or that does not say
    where it sends it. Nothing was sent. The message names the secret and the hosts, no value."""

    code = "secrets.other_host"

    def __init__(self, use: OtherHost) -> None:
        self.use = use
        super().__init__(
            f"{self.use.said()} Nothing was sent: save it again where it is used, which asks."
            if self.use.used_for
            else f"{self.use.reference} was saved for {self.use.saved()}, and this use of it does "
            "not say where it sends it. Nothing was sent."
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


def of_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A ``sources`` row whose references know where the source sends them, for a reader that
    makes no ``Source`` of it (whose own do)."""
    return sent_with(
        source_service(
            str(row["type"]), row.get("federation_hints"), str(row.get("id")), row.get("mapping")
        ),
        row,
    )


def _item_service(
    section: str, item: Mapping[str, Any], service_of: SourceService = _source_service_of
) -> str:
    """What an item of a configuration's section is one of, as the call it is used in says it: a
    source where ``service_of`` says it sends its secrets."""
    if section == "sources":
        return service_of(item.get("id"), item)
    if section == "vector_models":
        return str(item.get("provider"))
    if section == "ai_endpoints":
        return str(item.get("id"))
    return section


def config_uses(
    data: Mapping[str, Any], *, service_of: SourceService = _source_service_of
) -> list[Use]:
    """Everything a configuration connects to, each with its own settings: every item of a list
    (a source, a webhook, an AI endpoint), every mail provider, and every other section whole. A
    source sends its secrets where ``service_of`` says."""
    uses: list[Use] = []
    for section, held in data.items():
        if section == "mail" and isinstance(held, Mapping):
            uses += [(name, own) for name, own in held.items() if isinstance(own, Mapping)]
        elif isinstance(held, (list, tuple)):
            uses += [
                (_item_service(section, i, service_of), i) for i in held if isinstance(i, Mapping)
            ]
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


def require_held_to(name: str, reference: str, held_to: Iterable[str]) -> None:
    """Refuse the value of ``name`` (its ``reference``), held to ``held_to``, to a use that sends it elsewhere."""
    if _kept_here.get():
        return
    saved_for = tuple(held_to)
    going_to = {host for service, said in _going_to.get() for host in destinations(service, said)}
    if not going_to:
        raise HeldElsewhere(OtherHost(name, reference, saved_for, ()))
    others = sorted(going_to.difference(saved_for))
    if others:
        raise HeldElsewhere(OtherHost(name, reference, saved_for, tuple(others)))


async def used_elsewhere(admin_db: "Database", org_id: str, uses: Iterable[Use]) -> list[OtherHost]:
    """The secrets ``uses`` refer to that are held to other hosts than the ones each connects to,
    each secret once. A secret saved on the secrets page is held to none; one whose hosts were
    never recorded (saved before hosts were kept, :func:`record_hosts_in_use` not yet run over it)
    is held to no host yet, so any use asks. Raises :class:`UnreadableAddress` when a held one goes
    to an address that cannot be read."""
    from provisa.core import secrets_store

    named = [(names, use) for use in uses if (names := names_in(use[1]))]
    if not named:
        return []
    listed = await secrets_store.listing(admin_db, org_id, owner_id=secrets_store.ORG_OWNER)
    held = {
        i.name: (i.reference, list(hosts))
        for i in listed
        if (hosts := () if i.host is None else held_to(i.host)) is not None
    }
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


async def require_sendable(
    admin_db: "Database", org_id: str, service: str, credential: Any, **addresses: Any
) -> None:
    """Refuse a credential whose references are held to other hosts than ``addresses`` name, found
    while its source is prepared (a spec that names its own servers). No value is read."""
    for other in await used_elsewhere(
        admin_db, org_id, [(service, {**addresses, "auth": credential})]
    ):
        raise HeldElsewhere(other)


# ---------------------------------------------------------------- the uses a secret already has

#: One stored use of secrets: where it is, as the person reads it, what it is a use of, and its
#: settings.
Placed = tuple[str, str, Mapping[str, Any]]


def placed_uses(
    stored: Iterable[Any],
    extra: Iterable[Placed] = (),
    *,
    service_of: SourceService = _source_service_of,
) -> list[Placed]:
    """Each stored row (``secret_references.StoredUse``) as the use it is: a source's settings sent
    where the source sends them (``service_of``), any other row's where its addresses say, else to
    its table."""
    found: list[Placed] = list(extra)
    for use in stored:
        row = use.row
        if use.table == "sources":
            # As a reader of the row marks it (of_row): every address of the row counts.
            found.append((use.place, service_of(use.id, row), row))
        else:
            found.append((use.place, use.table, row))
    return found


def hosts_in_use(uses: Iterable[Placed]) -> dict[str, dict[str, tuple[str, ...] | None]]:
    """By secret name, each place that uses it and the hosts it sends it to; None for a place whose
    address cannot be read."""
    found: dict[str, dict[str, tuple[str, ...] | None]] = {}
    for place, service, settings in uses:
        names = names_in(settings)
        if not names:
            continue
        try:
            hosts: tuple[str, ...] | None = tuple(destinations(service, settings))
        except UnreadableAddress:
            hosts = None
        for name in names:
            found.setdefault(name, {})[place] = hosts
    return found


async def has_unrecorded(admin_db: "Database", org_id: str) -> bool:
    """Whether the org holds a secret saved before hosts were kept."""
    from sqlalchemy import select

    from provisa.core.schema_admin import secrets_store
    from provisa.core.secrets_store import ORG_OWNER

    async with admin_db.acquire() as conn:
        found = await conn.execute_core(
            select(secrets_store.c.name)
            .where(
                secrets_store.c.org_id == org_id,
                secrets_store.c.owner_id == ORG_OWNER,
                secrets_store.c.host.is_(None),
            )
            .limit(1)
        )
        return found.first() is not None


async def orgs_unrecorded(admin_db: "Database") -> list[str]:
    """Every org holding a secret saved before hosts were kept, by id."""
    from sqlalchemy import select

    from provisa.core.schema_admin import secrets_store
    from provisa.core.secrets_store import ORG_OWNER

    async with admin_db.acquire() as conn:
        found = await conn.execute_core(
            select(secrets_store.c.org_id)
            .where(secrets_store.c.owner_id == ORG_OWNER, secrets_store.c.host.is_(None))
            .distinct()
            .order_by(secrets_store.c.org_id)
        )
        return [r[0] for r in found]


async def record_hosts_in_use(
    admin_db: "Database", org_id: str, uses: Iterable[Placed]
) -> dict[str, tuple[str, ...]]:
    """Hold each org secret saved before hosts were kept to the hosts its uses send it to, once:
    any other use asks (REQ-2457). A use whose address cannot be read adds no host; it is refused
    where it is used, naming the field. Returns what was recorded, by name."""
    import logging

    from sqlalchemy import select, update

    from provisa.core.schema_admin import secrets_store
    from provisa.core.secrets_store import ORG_OWNER

    of_org = (
        secrets_store.c.org_id == org_id,
        secrets_store.c.owner_id == ORG_OWNER,
        secrets_store.c.host.is_(None),
    )
    async with admin_db.acquire() as conn:
        unrecorded = [
            r[0] for r in (await conn.execute_core(select(secrets_store.c.name).where(*of_org)))
        ]
    if not unrecorded:
        return {}
    found = hosts_in_use(uses)
    recorded: dict[str, tuple[str, ...]] = {}
    async with admin_db.acquire() as conn, conn.transaction():
        for name in unrecorded:
            places = found.get(name, {})
            for place, hosts in places.items():
                if hosts is None:
                    logging.getLogger(__name__).warning(
                        "secret %r: %s holds an address that cannot be read; it adds no host",
                        name,
                        place,
                    )
            hosts = tuple(sorted({h for held in places.values() if held for h in held}))
            await conn.execute_core(
                update(secrets_store)
                .where(*of_org, secrets_store.c.name == name)
                .values(host=kept(hosts))
            )
            recorded[name] = hosts
    return recorded


def stopping(name: str, hosts: Iterable[str], uses: Iterable[Placed]) -> list[dict[str, Any]]:
    """The uses of ``name`` that stop once it is held to ``hosts`` alone: each place and where it
    sends it (empty where its address cannot be read)."""
    kept_for = set(hosts)
    return [
        {"place": place, "sends_to": [shown(h) for h in held or ()]}
        for place, held in sorted(hosts_in_use(uses).get(name, {}).items())
        if held is None or not set(held) <= kept_for
    ]
