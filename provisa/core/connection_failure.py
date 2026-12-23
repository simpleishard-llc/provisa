# Copyright (c) 2026 Kenneth Stott
# Canary: ab33a75b-e22c-4869-95ea-6afa668fd83e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What kind of failure a connection was, read from its driver's exception without repeating it
(REQ-2457 rule 6): the driver's message may hold the credential it was given."""

# Requirements: REQ-2457

from __future__ import annotations

import re
import socket
import ssl
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

from provisa.core.secrets import holds_secret

SIGN_IN = "sign_in"
UNREACHABLE = "unreachable"
DATABASE = "database"
TLS = "tls"
OTHER = "other"

_WORDS = {
    SIGN_IN: "the sign-in failed: the server did not accept the user name or the credential",
    UNREACHABLE: "the server could not be reached at that address",
    DATABASE: "the server has no such database",
    TLS: "no secure (TLS) connection could be made to the server",
}

_REFERENCE = re.compile(r"\$\{(?:secret|user|env):")

# How each driver family says it. Matched against its text, which is then dropped.
_SIGN_IN_WORDS = re.compile(
    r"password authentication failed|no password supplied|access denied|login failed"
    r"|authentication ?fail|authentication error|authentication_failed|auth(?:entication)? failed"
    r"|not authenticated|unauthenticated|unauthori[sz]ed|invalid (?:user ?name|password|credential"
    r"|token|access token|api key|authorization)|incorrect (?:username|password)|bad credentials"
    r"|wrongpass|noauth|invalid username-password|ora-01017|ora-01005|\b(?:401|403)\b"
    r"|user name and password are not defined|your (?:username|user name) and password"
    r"|failed to authenticate|signature ?does ?not ?match|invalidaccesskeyid|permission denied",
    re.IGNORECASE,
)
_UNREACHABLE_WORDS = re.compile(
    r"could not translate host name|name or service not known|nodename nor servname"
    r"|connection refused|no route to host|network is unreachable|timed? ?out|unknown host"
    r"|connection reset|name resolution|can't connect|cannot connect|unable to connect"
    r"|serverselectiontimeout|nohostavailable|failed to connect|connect call failed",
    re.IGNORECASE,
)
_DATABASE_WORDS = re.compile(
    r"database .{0,200} does not exist|unknown database|cannot open database"
    r"|unknown_database|ora-12514|ora-12505",
    re.IGNORECASE | re.DOTALL,
)
_TLS_WORDS = re.compile(r"certificate|\bssl\b|\btls\b|handshake", re.IGNORECASE)

_SIGN_IN_NUMBERS = frozenset({1045, 1698, 18456, 1017, 516, 251001, 250001})
_DATABASE_NUMBERS = frozenset({1049, 4060})


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and what it was raised from, each once."""
    seen: set[int] = set()
    waiting: list[Any] = [exc]
    while waiting:
        one = waiting.pop(0)
        if not isinstance(one, BaseException) or id(one) in seen:
            continue
        seen.add(id(one))
        yield one
        waiting += [getattr(one, "orig", None), one.__cause__, one.__context__]


def _sqlstate(exc: BaseException) -> str | None:
    for name in ("sqlstate", "pgcode"):
        state = getattr(exc, name, None)
        if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state):
            return state
    first = exc.args[0] if exc.args else None  # pyodbc
    return first if isinstance(first, str) and re.fullmatch(r"[0-9A-Z]{5}", first) else None


def _number(exc: BaseException) -> int | None:
    for held in (getattr(exc, "errno", None), getattr(exc, "code", None), *exc.args[:1]):
        if isinstance(held, int) and not isinstance(held, bool):
            return held
    return None


def _status(exc: BaseException) -> int | None:
    held = getattr(getattr(exc, "response", None), "status_code", None)
    return held if isinstance(held, int) else None


def _kind_of(exc: BaseException) -> str | None:
    state, number, name = _sqlstate(exc), _number(exc), type(exc).__name__.lower()
    if (state or "").startswith("28") or _status(exc) in (401, 403):
        return SIGN_IN
    if state == "3D000":
        return DATABASE
    if isinstance(exc, ssl.SSLError):
        return TLS
    if isinstance(exc, (socket.gaierror, ConnectionError, TimeoutError)):
        return UNREACHABLE
    if not isinstance(exc, OSError):
        if number in _SIGN_IN_NUMBERS:
            return SIGN_IN
        if number in _DATABASE_NUMBERS:
            return DATABASE
    if any(word in name for word in ("autherror", "authenticat", "unauthorized", "accessdenied")):
        return SIGN_IN
    if any(word in name for word in ("connecterror", "timeout", "nohostavailable")):
        return UNREACHABLE
    return None


def kind(exc: BaseException) -> str:
    """Which of the failures above ``exc`` is."""
    chain = list(_chain(exc))
    for one in chain:
        found = _kind_of(one)
        if found is not None:
            return found
    text = "\n".join(str(one) for one in chain)
    for words, found in (
        (_SIGN_IN_WORDS, SIGN_IN),
        (_DATABASE_WORDS, DATABASE),
        (_UNREACHABLE_WORDS, UNREACHABLE),
        (_TLS_WORDS, TLS),
    ):
        if words.search(text):
            return found
    return OTHER


def error_code(exc: BaseException) -> str:
    """The driver's class and error code: what an administrator looks the failure up by."""
    for one in _chain(exc):
        code = _sqlstate(one) or _number(one) or _status(one)
        if code is not None:
            return f"{type(one).__name__} {code}"
    return type(exc).__name__


def _in_address(text: str) -> bool:
    """Whether an address carries a user name and password, or a parameter that is a secret."""
    if "://" not in text:
        return False
    try:
        if urlsplit(text.removeprefix("jdbc:")).password:
            return True
    except ValueError:
        return True  # an address that cannot be read is not known to hold none
    return any(holds_secret(name) for name in re.findall(r"[?&;]([^=&;?]+)=[^&;]", text))


def carries_credential(value: Any, name: str = "") -> bool:
    """Whether a source's settings hold a credential, or a reference to one, anywhere."""
    if isinstance(value, Mapping):
        return any(carries_credential(held, str(key)) for key, held in value.items())
    if isinstance(value, (list, tuple)):
        return any(carries_credential(held, name) for held in value)
    if not isinstance(value, str) or not value:
        return False
    name = name.removesuffix("_ref")  # a stored source's ``password_ref`` may be the value itself
    return holds_secret(name) or _REFERENCE.search(value) is not None or _in_address(value)


def cause(exc: BaseException, *, credential: bool) -> str:
    """Why a connection failed: in the driver's own words for a source with no ``credential``,
    else by its kind, or by the driver's class and code where it has none."""
    if not credential:
        return str(exc) or type(exc).__name__
    found = kind(exc)
    if found == OTHER:
        return f"the driver reported {error_code(exc)}"
    answered = next((s for s in map(_status, _chain(exc)) if s is not None), None)
    return _WORDS[found] + ("" if answered is None else f" (HTTP {answered})")
