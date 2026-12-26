# Copyright (c) 2026 Kenneth Stott
# Canary: b82b4c64-5c88-4295-9cbb-af428db4cba7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the LDAP connector does with a directory's answers on the wire: referrals, answers that
come slowly or never, and what of it reaches the log (REQ-2440, REQ-1265).

The directory is a listener on the loopback that speaks as much LDAP as a bind and a search need."""

# Requirements: REQ-2440, REQ-1265

from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from provisa.auth import ldap_directory
from provisa.auth.directory_lookup import DirectoryLdapSettings
from provisa.auth.ldap_directory import LdapDirectory, LdapUnreachable
from provisa.auth.providers.ldap import LdapAuthProvider, LdapSettings
from provisa.core import request_deadline

_PEOPLE, _GROUPS = "ou=people,dc=test", "ou=groups,dc=test"
_SERVICE, _PASSWORD = "cn=svc,dc=test", "service-password"
_BIND, _SEARCH = 0x60, 0x63
_SUCCESS, _REFERRAL = 0, 10


def _tlv(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    size = len(body)
    length = bytes([size]) if size < 128 else b"\x82" + size.to_bytes(2, "big")
    return bytes([tag]) + length + body


def _text(value: str) -> bytes:
    return _tlv(0x04, value.encode())


def _done(tag: int, code: int = _SUCCESS, *referrals: str) -> bytes:
    to = [_tlv(0xA3, *(_text(uri) for uri in referrals))] if referrals else []
    return _tlv(tag, _tlv(0x0A, bytes([code])), _text(""), _text(""), *to)


def _entry(dn: str, attribute: str, *values: str, **more: str) -> bytes:
    """An entry with the ``values`` of ``attribute``, and one value of each attribute in ``more``
    (``_`` for ``-``)."""
    named = {
        attribute: values,
        **{name.replace("_", "-"): (value,) for name, value in more.items()},
    }
    held = [
        _tlv(0x30, _text(name), _tlv(0x31, *(_text(v) for v in its)))
        for name, its in named.items()
        if its
    ]
    return _tlv(0x64, _text(dn), _tlv(0x30, *held))


def _read_tlv(data: bytes) -> tuple[int, bytes, bytes]:
    """The first element's tag and content, and what follows it."""
    size, at = data[1], 2
    if size >= 128:
        at += size - 128
        size = int.from_bytes(data[2:at], "big")
    return data[0], data[at : at + size], data[at + size :]


class _Directory:
    """Answers each bind with ``binds`` and each search with what ``found`` holds for its base."""

    def __init__(self) -> None:
        self.binds = _done(0x61)
        self.found: dict[str, list[bytes]] = {
            _PEOPLE: [_entry(f"uid=alice,{_PEOPLE}", "uid", "alice"), _done(0x65)],
            _GROUPS: [_entry(f"cn=staff,{_GROUPS}", "cn", "staff"), _done(0x65)],
        }
        self.connections = 0
        self.received = b""
        #: What is done with a connection in place of answering it, from this operation on.
        self.stalls: tuple[int, Callable[[socket.socket], None]] | None = None
        self.stopped = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"ldap://127.0.0.1:{self._listener.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()
        self._listener.close()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                while data := conn.recv(65536):
                    self.received += data
                    _, message, _ = _read_tlv(data)
                    _, number, operation = _read_tlv(message)
                    tag, request, _ = _read_tlv(operation)
                    base = _read_tlv(request)[1].decode() if tag == _SEARCH else ""
                    if self.stalls and tag == self.stalls[0] and (tag == _BIND or base):
                        self.stalls[1](conn)
                        return
                    if tag == _BIND:
                        answers = [self.binds]
                    elif tag == _SEARCH:
                        answers = self.found.get(base, [_done(0x65)])
                    else:
                        return  # unbind
                    conn.sendall(b"".join(_tlv(0x30, _tlv(0x02, number), a) for a in answers))
            except OSError:
                return


@pytest.fixture
def directories() -> Iterator[Callable[[], _Directory]]:
    made: list[_Directory] = []

    def make() -> _Directory:
        made.append(_Directory())
        return made[-1]

    yield make
    for directory in made:
        directory.stop()


@pytest.fixture
def directory(directories) -> _Directory:
    return directories()


def _where(directory: _Directory) -> dict:
    return {
        "server_url": directory.url,
        "bind_dn": _SERVICE,
        "bind_password": _PASSWORD,
        "user_base_dn": _PEOPLE,
        "user_filter": "(uid={username})",
        "group_base_dn": _GROUPS,
        "group_filter": "(member={user_dn})",
        "group_name_attribute": "cn",
    }


def _looks_up(directory: _Directory) -> list[str]:
    return LdapDirectory(DirectoryLdapSettings(**_where(directory))).groups_of("alice")


def _signs_in(directory: _Directory) -> list[str]:
    settings = LdapSettings(**_where(directory), user_id_attribute="uid")
    return LdapAuthProvider(settings)._authenticate_blocking("alice", "alice-password").roles


def _reads_again(directory: _Directory) -> list[str]:
    settings = LdapSettings(**_where(directory), user_id_attribute="uid")
    return LdapAuthProvider(settings)._lookup_blocking("alice").roles


_every_call = pytest.mark.parametrize("call", [_looks_up, _signs_in, _reads_again])


@_every_call
def test_the_groups_are_read(directory, call):
    assert call(directory) == ["staff"]


# --- referrals ------------------------------------------------------------------------------------


@_every_call
@pytest.mark.parametrize("base", [_PEOPLE, _GROUPS])
def test_a_base_that_is_a_referral_is_the_directorys_error(directories, call, base):
    directory, other = directories(), directories()
    directory.found[base] = [_done(0x65, _REFERRAL, f"{other.url}/{base}")]
    with pytest.raises(LdapUnreachable, match=f"{base}.*referral"):
        call(directory)
    assert other.connections == 0


@_every_call
@pytest.mark.parametrize("named", [True, False], ids=["server-named", "no-server-named"])
def test_a_bind_answered_with_a_referral_is_the_directorys_error(directories, call, named):
    directory, other = directories(), directories()
    directory.binds = _done(0x61, _REFERRAL, *([f"{other.url}/"] if named else []))
    with pytest.raises(LdapUnreachable, match="referral"):
        call(directory)
    assert other.connections == 0


@_every_call
def test_a_continuation_referral_is_not_followed_and_said_once(directories, call, caplog):
    directory, other = directories(), directories()
    directory.found[_GROUPS].insert(0, _tlv(0x73, _text(f"{other.url}/ou=more,{_GROUPS}")))
    with caplog.at_level(logging.WARNING, logger=ldap_directory.__name__):
        assert [call(directory) for _ in range(3)] == [["staff"]] * 3
    (said,) = [r.getMessage() for r in caplog.records]
    assert _GROUPS in said and "not asked" in said
    assert other.connections == 0


# --- an account that is disabled while its entry remains -------------------------------------------


def _alice(directory: _Directory, **attributes: str) -> None:
    entry = _entry(f"uid=alice,{_PEOPLE}", "uid", "alice", **attributes)
    directory.found[_PEOPLE] = [entry, _done(0x65)]


@pytest.mark.parametrize(
    "attributes",
    [
        {"sAMAccountName": "alice", "userAccountControl": "514"},
        {"sAMAccountName": "alice", "userAccountControl": "66050"},
        {"msDS_UserAccountDisabled": "TRUE"},
        {"nsAccountLock": "true"},
        {"pwdAccountLockedTime": "000001010000Z"},
        {"loginDisabled": "TRUE"},
    ],
    ids=lambda attributes: "-".join(attributes),
)
def test_an_account_disabled_since_is_read_again_as_one_that_does_not_sign_in(
    directory, attributes
):
    assert _reads_again(directory) == ["staff"]
    _alice(directory, **attributes)
    with pytest.raises(ValueError, match="Invalid credentials"):
        _reads_again(directory)


@pytest.mark.parametrize(
    "attributes",
    [
        {"sAMAccountName": "alice", "userAccountControl": "512"},
        {"sAMAccountName": "alice", "userAccountControl": "66048"},
        {"msDS_UserAccountDisabled": "FALSE"},
        {"nsAccountLock": "false"},
        {"pwdAccountLockedTime": "20261224101500Z"},  # for a time, after wrong passwords
        {"loginDisabled": "FALSE"},
    ],
    ids=lambda attributes: "-".join(attributes),
)
def test_an_account_that_is_not_disabled_is_read_again(directory, attributes):
    _alice(directory, **attributes)
    assert _reads_again(directory) == ["staff"]


def test_an_account_that_cannot_be_told_enabled_is_the_directorys_error(directory):
    """Active Directory may keep an account's flags from the service account."""
    _alice(directory, sAMAccountName="alice")
    assert _signs_in(directory) == ["staff"]  # its password says that it is
    with pytest.raises(LdapUnreachable, match="no userAccountControl of"):
        _reads_again(directory)


@pytest.mark.parametrize(
    ("schema", "attributes"),
    [
        ("slapd24.slapd_2_4_schema", {}),
        ("ds389.ds389_1_3_3_schema", {"nsAccountLock": "true"}),
        ("ad2012R2.ad_2012_r2_schema", {"sAMAccountName": "alice", "userAccountControl": "514"}),
    ],
    ids=["OpenLDAP", "389", "Active Directory"],
)
def test_a_directory_is_asked_for_what_its_schema_has_alone(
    directory, monkeypatch, schema, attributes
):
    """The LDAP client refuses a search that names an attribute the directory's schema lacks."""
    from importlib import import_module

    from ldap3 import SchemaInfo

    module, name = schema.split(".")
    published = getattr(import_module(f"ldap3.protocol.schemas.{module}"), name)
    connect = LdapDirectory._service_connection

    def connected(self):
        service = connect(self)
        service.server.attach_schema_info(SchemaInfo.from_json(published))
        return service

    monkeypatch.setattr(LdapDirectory, "_service_connection", connected)
    _alice(directory, **attributes)
    if attributes:
        with pytest.raises(ValueError, match="Invalid credentials"):
            _reads_again(directory)
    else:
        assert _reads_again(directory) == ["staff"]


# --- a group that cannot be named -----------------------------------------------------------------


@_every_call
@pytest.mark.parametrize("values", [(), ("",)], ids=["no-attribute", "empty"])
def test_a_group_whose_name_cannot_be_read_refuses(directory, call, values):
    directory.found[_GROUPS].insert(0, _entry(f"cn=hidden,{_GROUPS}", "cn", *values))
    with pytest.raises(LdapUnreachable, match="'cn' the service account can read"):
        call(directory)


@_every_call
def test_a_dn_that_holds_a_filters_text_is_looked_up_as_it_is(directory, call):
    dn = f"cn={{username}},{_PEOPLE}"
    directory.found[_PEOPLE] = [_entry(dn, "uid", "alice"), _done(0x65)]
    assert call(directory) == ["staff"]
    assert _text("member") + _text(dn) in directory.received


@_every_call
def test_every_name_of_a_group_is_read(directory, call):
    entry = "provisa:analyst:tables:sales.orders"
    directory.found[_GROUPS].insert(
        0, _entry(f"cn=all-orders,{_GROUPS}", "cn", "all-orders", entry)
    )
    assert call(directory) == ["all-orders", entry, "staff"]


@_every_call
def test_a_group_one_of_whose_names_cannot_be_read_refuses(directory, call):
    directory.found[_GROUPS].insert(0, _entry(f"cn=half,{_GROUPS}", "cn", "half", ""))
    with pytest.raises(LdapUnreachable, match="'cn' the service account can read"):
        call(directory)


# --- an answer that is slow or never comes --------------------------------------------------------


_GIVES_UP = 8.0  # so a call that nothing ends fails its test rather than holding the run


def _silent(directory: _Directory) -> Callable[[socket.socket], None]:
    def wait(_conn: socket.socket) -> None:
        directory.stopped.wait(_GIVES_UP)

    return wait


def _dripping(directory: _Directory) -> Callable[[socket.socket], None]:
    def drip(conn: socket.socket) -> None:
        conn.sendall(b"\x30\x82\x0f\xa0")  # 4000 bytes to come
        until = time.monotonic() + _GIVES_UP
        while time.monotonic() < until and not directory.stopped.wait(0.05):
            conn.sendall(b"\x00")

    return drip


_slow = pytest.mark.parametrize("how", [_silent, _dripping])
_stage = pytest.mark.parametrize("operation", [_BIND, _SEARCH], ids=["bind", "search"])


@_every_call
@_slow
@_stage
def test_a_slow_directory_ends_with_the_calls_budget(directory, call, how, operation, monkeypatch):
    monkeypatch.setattr(ldap_directory, "CALL_SECONDS", 0.5)
    directory.stalls = (operation, how(directory))
    began = time.monotonic()
    with pytest.raises(LdapUnreachable, match="did not finish answering"):
        call(directory)
    assert time.monotonic() - began < 3


@_every_call
@_slow
@_stage
def test_a_slow_directory_ends_with_its_request(directory, call, how, operation):
    directory.stalls = (operation, how(directory))
    began = time.monotonic()
    with pytest.raises(TimeoutError), request_deadline.within(0.5):
        call(directory)
    assert time.monotonic() - began < 3


@pytest.fixture
def unresolved(directory, monkeypatch) -> _Directory:
    """The directory, under a name whose name server does not answer."""

    def look_up(host, *_args, **_kwargs):
        assert host == "directory.test"
        directory.stopped.wait(_GIVES_UP)
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    directory.url = "ldap://directory.test"
    return directory


@_every_call
def test_a_slow_name_lookup_ends_with_the_calls_budget(unresolved, call, monkeypatch):
    monkeypatch.setattr(ldap_directory, "CALL_SECONDS", 0.5)
    began = time.monotonic()
    with pytest.raises(LdapUnreachable, match="did not finish answering"):
        call(unresolved)
    assert time.monotonic() - began < 3


@_every_call
def test_a_slow_name_lookup_ends_with_its_request(unresolved, call):
    began = time.monotonic()
    with pytest.raises(TimeoutError), request_deadline.within(0.5):
        call(unresolved)
    assert time.monotonic() - began < 3


def test_a_name_no_server_knows_is_the_directorys_error(directory, monkeypatch):
    def look_up(*_args, **_kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    directory.url = "ldap://directory.test"
    with pytest.raises(LdapUnreachable, match="could not be reached"):
        _looks_up(directory)


def test_each_address_of_the_server_is_given_its_share_of_the_time(monkeypatch):
    from ldap3 import Server

    addresses = [["first"], ["second"]]
    monkeypatch.setattr(Server, "candidate_addresses", lambda _self: addresses)
    server = ldap_directory._Configured("ldap://directory.test")
    with request_deadline.within(4):
        given = [server.connect_timeout for _ in server.candidate_addresses()]
    assert given == [pytest.approx(2, abs=0.2), pytest.approx(4, abs=0.2)]


# --- the log --------------------------------------------------------------------------------------


def test_the_log_names_the_account_and_the_base_and_no_password(directory, caplog):
    import asyncio

    from provisa.auth.directory_lookup import DirectoryLookup
    from provisa.auth.models import AuthIdentity, DirectoryUnreachable

    lookup = DirectoryLookup(LdapDirectory(DirectoryLdapSettings(**_where(directory))))
    alice = AuthIdentity(user_id="alice", email=None, display_name=None, roles=[])

    def said() -> str:
        caplog.clear()
        with caplog.at_level(logging.DEBUG), pytest.raises(DirectoryUnreachable):
            asyncio.run(lookup.applied(alice))
        return caplog.text

    directory.found[_GROUPS] = [_done(0x65, 32)]
    base = said()
    directory.binds = _done(0x61, 49)
    account = said()
    assert _GROUPS in base and _SERVICE in account
    assert _PASSWORD not in base + account
    assert _PASSWORD.encode() in directory.received  # it was sent, and to this server alone
