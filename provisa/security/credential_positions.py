# Copyright (c) 2026 Kenneth Stott
# Canary: 80eed271-6215-4e94-b9a3-0c0cc35872be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a credential stands in a text (REQ-2087): after a password or secret field's name, as the
quoted value of one, in the user part of an address, in a Basic authorization value.

What stands there is replaced whatever it is, and no value held is looked at. A credential that is
short or a common word (:mod:`provisa.security.credential_class`) is so replaced wherever it stands
as one, and a text that names a field and a guess reads the same whether the guess is right: were
only a held value replaced there, ``password=<word>`` in a message a client caused would test the
word against every password this server has.

A field's name ends in one of the words a credential's does, as
:func:`provisa.core.secrets.holds_secret` reads one. ``key`` and ``credential`` alone are none: they
say which key or credential is meant, not what it is. Nor is the ``token`` of a parser's message, nor
a phrase whose colon begins its reason (``wrong password: try again``)."""

# Requirements: REQ-2087

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from provisa.security import held_values

#: What stands where a credential does is left when it is shorter than this, as one that short is
#: matched nowhere.
MIN_LENGTH = 4

_NAME = (
    r"(?:(?:passwo?r?d|(?<![A-Za-z])pass|pwd|(?<![A-Za-z])pw|passphrase|secret|token|authorization"
    r"|(?:api|access|private|account|secret|master|signing)[_.\-]?key"
    r"|[A-Za-z0-9][_\-]credentials?|credentials?[_\-]?json)"
    # What a reference to one holds may be the value itself: ``password_ref``.
    r"(?:[_\-]ref)?)"
)
#: A text holding none of these in lower case names no field.
_FIELD_MARKS = ("pass", "pw", "secret", "token", "authorization", "key", "credential")

#: A field and what joins it to its value: ``password=``, ``"password": ``, ``['password'] = ``,
#: ``password => ``, ``password::text = ``. Not the ``${secret:NAME}`` of a reference, nor the
#: ``:-`` before its default.
_FIELD = re.compile(
    rf"(?i)(?<!\$\{{){_NAME}(?P<closed>['\"`\]]{{0,2}})(?:::\w{{1,32}})?[ \t]{{0,8}}"
    r"(?P<joined>=>|:=|={1,2}|!=|<>|:(?![:\-]))[ \t]{0,8}"
)
#: A field its quoted value follows with nothing between: SQL's ``PASSWORD 'x'``, and prose's
#: ``password is 'x'``. In lower case only a password's, as prose quotes the name of a secret and a
#: parser the token it read.
_SPACED = re.compile(
    r"(?:(?i:(?:\b|_)(?:password|passwd|pwd)(?:\s{1,4}is)?|\bidentified\s{1,4}by)"
    r"|(?:\b|_)(?:SECRET|TOKEN|(?:API|ACCESS|PRIVATE|ACCOUNT|SECRET|MASTER|SIGNING)_KEY))"
    r"\s++(?=[A-Za-z]{0,2}['\"])"
)
#: SQL's ``IDENTIFIED BY x``, its value quoted or not.
_IDENTIFIED = re.compile(r"(?i)\bidentified\s{1,4}by\s{1,8}(?=\S)")
#: The table functions whose fifth argument is a password: ``postgresql(host, database, table,
#: user, password)``, and ``mysql``, ``mongodb``, ``remote`` and ``remoteSecure`` alike
#: (ClickHouse's table functions).
_LITERAL = r"[A-Za-z]{0,2}'(?:[^'\\\n]|\\[^\n]|'')*+'"
_TABLE_FUNCTION = re.compile(
    rf"(?i)\b(?:postgresql|mysql|mongodb|remote|remotesecure)\s{{0,4}}\(\s{{0,4}}"
    rf"(?:{_LITERAL}\s{{0,4}},\s{{0,4}}){{4}}"
)
_TABLE_FUNCTION_MARKS = ("postgresql", "mysql", "mongodb", "remote")
#: A value in braces, as ODBC writes one with a ``;`` in it: ``PWD={a;b}``.
_BRACED = re.compile(r"\{(?P<value>(?:[^}\n]|\}\}){1,256}+)\}")
#: A command's option: ``--password x``.
_OPTION = re.compile(rf"(?i)(?<![\w\-])--[\w\-]{{0,64}}?{_NAME}\s{{1,8}}(?![\s\-])")
#: A pair: ``('password', 'x')``.
_PAIR = re.compile(
    rf"(?i)\(\s{{0,4}}[bu]?(?P<q>['\"])[\w.\-]{{0,64}}?{_NAME}(?P=q)\s{{0,4}},\s{{0,4}}(?=[bu]?['\"])"
)
#: An HTTP client's login, its user and then its password: ``auth=('u', 'x')``,
#: ``HTTPBasicAuth('u', 'x')``.
_LOGIN_PAIR = re.compile(
    r"(?i)(?:\bauth\s{0,4}=\s{0,4}|\bhttp(?:basic|digest)auth)\(\s{0,4}[bu]?(?P<q>['\"])"
    r"[^'\"\n]{0,256}(?P=q)\s{0,4},\s{0,4}(?=[bu]?['\"])"
)
_ELEMENT = re.compile(rf"(?i)<[\w:.\-]{{0,64}}?{_NAME}>(?P<value>[^<]+)<")

_QUOTED = re.compile(
    r"[A-Za-z]{0,2}(?:'(?P<single>(?:[^'\\\n]|\\[^\n]|'')*+)"
    r"|\"(?P<double>(?:[^\"\\\n]|\\[^\n]|\"\")*+)|`(?P<back>[^`\n]*+))"
)
#: A value with no quotes ends at a space, a separator, or a comma that another field follows; a
#: quote inside it is its own.
_BARE = re.compile(
    r"(?:(?:basic|bearer|digest|negotiate|token|apikey)\s{1,4})?"
    r"(?P<value>(?!['\"`])(?:(?!,\s{0,4}[\w.\-]{1,64}\s?[=:]|</)(?:[^\s&;'\"]|['\"](?=\w)))+)",
    re.IGNORECASE,
)
_CLOSERS = ",)]}>.:'\"\\"
#: The start of an object or a list, which is no one value.
_STRUCTURE = re.compile(r"[{\[](?:[\s\"'{\[}\]]|[\w.\-]{1,64}\s?:)")

#: What a name before an unquoted value follows where it begins a clause, and so is a field.
_CLAUSE = re.compile(r"(?:[\n\r{(\[,;:|&?]\s*|[\w\-]\s?[:=]\s?\S+\s+)$")
_PARSERS = re.compile(
    r"(?i)(?:unexpected|unrecogni[sz]ed|unknown|expected|illegal|offending|date|syntax|kind of)\s$"
)
_BEFORE = 120

#: What says of itself that it is no value: a reference to one, or one hidden already.
_STAND_IN = re.compile(r"(?:\$\{[^}]*\}[^\w$]*)+\Z|(?:\[REDACTED(?::[^\]\n]*)?\][^\w\[]*)+\Z|\*+\Z")
#: Nor is nothing, a yes or no, or another field, as a join compares two.
_NO_VALUE = re.compile(rf"(?i)(?:none|null|true|false|undefined|\w+\.(?:\w+\.)*\w*{_NAME})\Z")
#: After a quoted name that another follows: ``"t"."token"``.
_MORE_OF_A_NAME = re.compile(r"[\"`]\.[\"`]")

#: The user part of an address. What follows a colon is a port where it is only that.
_ADDRESS = re.compile(
    r"://(?P<user>\[REDACTED(?::[^\]\n]*)?\]|[^:/?#@\s'\"<>]{0,256})"
    r"(?::(?!\d{1,5}[/'\",)\]])(?P<password>[^?#\s<>]{0,256}))?@"
)
_ORACLE = re.compile(r"(?i)\bthin:[^/\s@]{1,128}/(?P<value>[^@\s]{4,128})@")
#: Oracle's easy connect, ``user/password@host:port/service``, without the driver's ``thin:``.
_EASY_CONNECT = re.compile(
    r"(?<![\w/.:\-])[\w.$#\-]{1,64}/(?P<value>[^\s/@]{4,128})@[\w.\-]{1,253}:\d{1,5}/"
)
#: A secret's own wrapper as Python writes one: ``SecretStr('x')``.
_SECRET_CALL = re.compile(r"\bSecret(?:Str|Bytes)\(\s{0,4}(?=[bu]?['\"])")
_BASIC = re.compile(r"(?i)\bbasic\s{1,4}(?P<value>[A-Za-z0-9+/_\-]{4,}={0,2})")
_BASIC_SAYS = re.compile(r"[^\s:\ufffd]*:")
#: A SASL PLAIN answer, as written and in base64, which its first NUL begins with these letters.
_SASL = re.compile(r"(?:\A|(?<=['\"\s]))\0[^\0\s]{1,256}\0(?P<value>[^\0\s'\"]+)")
#: Written with its first letter ahead of the look behind it, so a search skips to each "A".
_SASL_BASE64 = re.compile(r"(?P<value>A(?<![A-Za-z0-9+/]A)[C-H][A-Za-z0-9+/]{6,}={0,2})")

_Span = tuple[int, int]


def is_value(text: str) -> bool:
    """Whether ``text``, standing where a credential does, may be one."""
    return (
        len(text) >= MIN_LENGTH and _STAND_IN.match(text) is None and _NO_VALUE.match(text) is None
    )


def is_stand_in(text: str) -> bool:
    """Whether ``text`` says of itself that it is no value: a reference to one, or one hidden
    already."""
    return _STAND_IN.match(text) is not None


def names_a_credential(name: object) -> bool:  # object-ok: a mapping's key may be of any type
    """Whether a mapping's entry ``name`` holds a credential."""
    return isinstance(name, str) and _NAMED.search(name) is not None


_NAMED = re.compile(rf"(?i){_NAME}\Z")


def _quoted(text: str, at: int) -> _Span | None:
    found = _QUOTED.match(text, at)
    if found is None:
        return None
    assert found.lastgroup is not None  # one of the three matched
    if _MORE_OF_A_NAME.match(text, found.end()) is not None:
        return None
    return found.span(found.lastgroup)


def _bare(text: str, at: int) -> _Span | None:
    if _STRUCTURE.match(text, at) is not None:
        return None
    found = _BARE.match(text, at)
    if found is None:
        return None
    start, end = found.span("value")
    if _STAND_IN.match(text[start:end]) is not None:
        return start, end
    inner = len(text[start:end].rstrip(_CLOSERS))
    return start, start + inner if inner >= MIN_LENGTH else end


def _is_field(text: str, found: re.Match[str], quoted: bool) -> bool:
    """Whether the name ``found`` is a field's and no word of a sentence that its colon ends."""
    if found["joined"] != ":" or found["closed"]:
        return True
    start = found.start()
    while start > 0 and found.start() - start < _BEFORE and held_values.is_word(text[start - 1]):
        start -= 1
    before = text[max(0, start - _BEFORE) : start]
    if start == found.start() and _PARSERS.search(before) is not None:
        return False
    if quoted or start != found.start() or text[start - 1 : start] in ("-", "."):
        return True
    return not before.strip() or _CLAUSE.search(before) is not None


def _braced(text: str, at: int) -> _Span | None:
    if _STRUCTURE.match(text, at) is not None:
        return None
    found = _BRACED.match(text, at)
    return None if found is None else found.span("value")


def _fields(text: str) -> Iterator[_Span]:
    at = 0
    while (found := _FIELD.search(text, at)) is not None:
        at = found.end()
        span = _quoted(text, at) or _braced(text, at)
        quoted = span is not None
        if span is None:
            span = _bare(text, at)
        if span is not None and _is_field(text, found, quoted):
            yield span
            at = max(at, span[1])


def _named(text: str) -> Iterator[_Span]:
    """What follows the name of a credential's field in ``text``."""
    yield from _fields(text)
    for option in _OPTION.finditer(text):
        span = _quoted(text, option.end()) or _bare(text, option.end())
        if span is not None:
            yield span
    for pair in _PAIR.finditer(text):
        span = _quoted(text, pair.end())
        if span is not None:
            yield span
    for element in _ELEMENT.finditer(text):
        yield element.span("value")


def _logins(text: str) -> Iterator[_Span]:
    """The password of an HTTP client's login pair."""
    for pair in _LOGIN_PAIR.finditer(text):
        span = _quoted(text, pair.end())
        if span is not None:
            yield span


def _in_addresses(text: str) -> Iterator[_Span]:
    """An address's password, or its user where it gives none: a token stands there alone."""
    if "://" in text:
        for address in _ADDRESS.finditer(text):
            password = address["password"] or ""
            yield address.span("user" if len(password) < MIN_LENGTH else "password")
    if "/" in text:  # each of the two writes one between its user and its password
        for pattern in (_ORACLE, _EASY_CONNECT):
            for login in pattern.finditer(text):
                yield login.span("value")


def _in_base64(text: str, lowered: str) -> Iterator[_Span]:
    """A Basic value and a SASL answer, each whole: no part of one is the password's alone."""
    for pattern, says, mark in (
        (_BASIC, _BASIC_SAYS, "basic" in lowered),
        (_SASL_BASE64, _SASL, "A" in text),
    ):
        if not mark:
            continue
        for token in pattern.finditer(text):
            if says.match(held_values.from_base64(token["value"].rstrip("="))) is not None:
                yield token.span("value")


def _standing(text: str) -> Iterator[_Span]:
    """Where a credential stands in ``text`` as it is written."""
    lowered = text.lower()
    if any(mark in lowered for mark in _FIELD_MARKS):
        yield from _named(text)
    if any(mark in lowered for mark in ("pass", "pwd", "secret", "token", "_key", "identified")):
        for named in _SPACED.finditer(text):
            span = _quoted(text, named.end())
            if span is not None:
                yield span
    if "auth" in lowered:
        yield from _logins(text)
    if "secret" in lowered:
        for call in _SECRET_CALL.finditer(text):
            span = _quoted(text, call.end())
            if span is not None:
                yield span
    if "identified" in lowered:
        for named in _IDENTIFIED.finditer(text):
            span = _quoted(text, named.end()) or _bare(text, named.end())
            if span is not None:
                yield span
    if "(" in text and any(mark in lowered for mark in _TABLE_FUNCTION_MARKS):
        for call in _TABLE_FUNCTION.finditer(text):
            span = _quoted(text, call.end())
            if span is not None:
                yield span
    if "@" in text:
        yield from _in_addresses(text)
    if "A" in text or "basic" in lowered:
        yield from _in_base64(text, lowered)
    if "\0" in text:
        for answer in _SASL.finditer(text):
            yield answer.span("value")


def standing_in(readings: Sequence[held_values.Reading]) -> list[_Span]:
    """Where a credential stands in a text, in every form the text is read in
    (:func:`held_values.readings`), in no order; two may overlap."""
    return [
        (reading.origin(start), reading.origin(end))
        for reading in readings
        for start, end in _standing(reading.text)
        if is_value(reading.text[start:end])
    ]
