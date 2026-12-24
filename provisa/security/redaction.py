# Copyright (c) 2026 Kenneth Stott
# Canary: f42773bc-3fe6-4377-b8c5-4a9c02ad29b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Central redaction: one rule list applied wherever Provisa writes text out (REQ-2087).

A rule is a named regular expression, or a ``${secret:...}`` / ``${env:...}`` reference resolved
when the rules are built and matched literally, as a whole token only (never inside a longer
identifier). A value that is short, a common word or words, or its own user name is not matched by
its text: it is replaced where a credential stands, as whatever stands there is
(:mod:`provisa.security.credential_class`, :mod:`provisa.security.credential_positions`). A match becomes ``[REDACTED:<rule>]`` in what
Provisa records (logs, spans, the audit trail), and a bare ``[REDACTED]`` in text sent to a client
(:func:`client_redact`): a client is never told which rule or which variable a word matched. The
list:

- the built-ins, a starter set of common shapes (card numbers checked by Luhn, US SSNs, bearer
  tokens, Provisa's own access tokens, common cloud keys and private-key blocks), and what stands
  where a credential does;
- the deployment's rules (``deployment_settings`` row ``redaction.rules``) and each org's
  (its ``org_settings`` block ``redaction``), edited on the Redaction page;
- the automatic rule: every secret the model can reach -- the names Provisa's own vault holds,
  every ``${secret:...}`` the org's stored model and settings reference (on any backend), and each
  ``${user:...}`` value as it resolves -- matched by value, listed by name only;
- the credentials the server obtains or makes itself (an access token, a temporary key, a
  generated password), each given to :func:`note_live_credential` where it is obtained, before
  its first use.

A value stays matched for as long as something uses it: what a connection pool, an engine or an
engine's attach was opened with (:func:`held_for`) until that closes (:func:`release`); a token
until the one after the one that replaced it; the server's own credentials for good. A value
nothing holds -- typed into a form, resolved for one call, made for one sign-in -- stays until as
many of its own kind as the limit have been used since, so none of them can push out one in use.

Everything held is one value that is never changed, only replaced (:class:`_State`): the list and
what matches it cannot disagree, whatever interrupts the change. How a value is found in text, in
each form it is written in, is :mod:`provisa.security.held_values`'s.

Patterns are best effort, and the built-ins are a start: an org adds rules for its own sensitive
formats (account numbers, internal ids).

An org's rules apply only to that org's text: a record (span, log record, audit row, admin trail)
the org's request or task produced, and the text its clients and models are sent; another org's
secrets are never matched in it, whether or not its own rules have loaded yet. A record no org
produced (start-up, a task bound to none) is redacted by the built-ins, the deployment's rules and
every secret value Provisa holds, so a secret is never written out for want of an org. An org's
pattern runs on :mod:`provisa.security.bounded_pattern`'s matcher, checked when saved and limited
in steps at use, so no org's pattern can stall the thread that writes another org's record. A
held org (:func:`provisa.security.sandbox_egress.held`) may not reference the server's
environment (``${env:...}``): the redaction of a probe word would tell it the variable's value.
"""

# Requirements: REQ-2087

from __future__ import annotations

import json
import logging
import re
import threading
import time
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import count
from typing import Any, Literal, NamedTuple
from urllib.parse import unquote

from provisa.security import credential_positions, held_values
from provisa.security.bounded_pattern import (
    BoundedPattern,
    PatternRefused,
    StepLimitExceeded,
    compile_bounded,
)
from provisa.security.credential_class import is_guessable

_log = logging.getLogger(__name__)

#: The deployment_settings row holding the deployment's own rules, and the org_settings block.
DEPLOYMENT_KEY = "redaction.rules"
ORG_BLOCK = "redaction"
#: The automatic rule's name prefix: ``auto:<secret name>``.
AUTO = "auto"
#: A value shorter than this is not matched as a secret. A two-character secret matched literally
#: would rewrite every word holding those two letters in every log line and span, making the
#: records unreadable without protecting a value that short (REQ-2087).
MIN_SECRET_LENGTH = 4
#: How many values nothing holds are matched for one org: so many typed into forms, and apart from
#: them so many that resolved. Each use of a value notes it again, so what leaves past the limit is
#: the value that has gone unused longest (REQ-2087).
NOTED_LIMIT = 4096
#: How many values made for one sign-in are matched for one org.
LIVE_LIMIT = 4096
#: How many values one live credential keeps matched: the one in use and the one it replaced, which
#: a call begun before the replacement may still hold.
LIVE_PER_HOLDER = 2
#: The marker in text sent to a client: it names no rule and no variable (REQ-2087).
CLIENT_MARKER = "[REDACTED]"
#: A marker that names its rule, as the records carry it.
_NAMED_MARKER = re.compile(r"\[REDACTED:[^\]\n]*\]")


def _marker(name: str, named: bool) -> str:
    return f"[REDACTED:{name}]" if named else CLIENT_MARKER


_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_REFERENCE = re.compile(r"^\$\{(env|secret):([^}]+)\}$")


@dataclass(frozen=True)
class Rule:
    """One rule: a named pattern, or a named ``${secret:}`` / ``${env:}`` reference."""

    name: str
    pattern: str | None = None
    reference: str | None = None
    source: str = "deployment"  # "builtin", "deployment" or "org"

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "pattern": self.pattern,
            "reference": self.reference,
            "source": self.source,
        }


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _card(match: re.Match) -> bool:
    digits = re.sub(r"[ -]", "", match.group(0))
    return 13 <= len(digits) <= 19 and _luhn(digits)


#: The starter set. Each is a common shape, not a guarantee: an org adds its own formats.
BUILTINS: tuple[Rule, ...] = (
    Rule("card_number", r"\b(?:\d[ -]?){12,18}\d\b", source="builtin"),
    Rule("us_ssn", r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b", source="builtin"),
    # A token is 16 or more token characters, so prose ("a bearer credential") is not one.
    Rule("bearer_token", r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{16,}=*", source="builtin"),
    # Its own access tokens, and the token a code source's call signs in to pgwire with.
    Rule("provisa_access_token", r"provisa_(?:pat|call)_[A-Za-z0-9_\-]{20,}", source="builtin"),
    # A signed token (RFC 7519): a browser session's, an identity provider's, a cloud's.
    Rule(
        "json_web_token",
        r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{16,}",
        source="builtin",
    ),
    # A signed address's signature (S3, Google Cloud Storage, Azure storage): with it the address
    # opens the object. The rest of the address stays readable.
    Rule(
        "signed_address",
        r"(?i)(?<![A-Za-z0-9])(?:signature|x-amz-security-token|sig)"
        r"=[A-Za-z0-9%+/_\-]{16,}=*",
        source="builtin",
    ),
    Rule("gcp_access_token", r"\bya29\.[A-Za-z0-9_\-.]{20,}", source="builtin"),
    Rule("aws_access_key_id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", source="builtin"),
    Rule(
        "aws_secret_access_key",
        r"(?i)aws_secret_access_key[\"']?\s*[=:]\s*[\"']?[A-Za-z0-9/+=]{40}",
        source="builtin",
    ),
    Rule("gcp_api_key", r"\bAIza[0-9A-Za-z\-_]{35}\b", source="builtin"),
    Rule("azure_storage_key", r"AccountKey=[A-Za-z0-9+/=]{86,88}", source="builtin"),
    Rule("github_token", r"\bgh[pousr]_[A-Za-z0-9]{36,}\b", source="builtin"),
    Rule("slack_token", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b", source="builtin"),
    Rule(
        "private_key",
        # Only what a key is written in lies between the two lines (base64, and PEM's headers):
        # a pair of them around other text hides none of it.
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[A-Za-z0-9+/=\s:,\-]*?-----END [A-Z ]*PRIVATE KEY-----",
        source="builtin",
    ),
)

#: What stands where a credential does, replaced whatever it is
#: (:mod:`provisa.security.credential_positions`). Last of the rules, so what another names keeps
#: that name. It is no one pattern, so it has none to show.
CREDENTIAL_FIELD = Rule("credential_field", source="builtin")

_VALIDATORS: dict[str, Callable[[re.Match], bool]] = {"card_number": _card}


class RuleInvalid(ValueError):
    """A rule refused by name for what is wrong with it; ``code`` is the catalogued message."""

    def __init__(self, name: str, why: str, code: str = "redaction.rule_invalid") -> None:
        super().__init__(f"redaction rule {name!r}: {why}")
        self.rule = name
        self.why = why
        self.code = code


#: The catalogued message for each way the bounded matcher refuses an org's pattern.
_PATTERN_CODES = (
    ("backtrack catastrophically", "redaction.pattern_backtracks"),
    ("is not available in an org's rule", "redaction.pattern_unsupported"),
    ("is too large", "redaction.pattern_too_large"),
)


def _org_pattern(name: str, pattern: str) -> None:
    try:
        compile_bounded(pattern)
    except PatternRefused as exc:
        why = str(exc)
        code = next((c for said, c in _PATTERN_CODES if said in why), "redaction.rule_invalid")
        raise RuleInvalid(name, why, code) from exc


def parse_rules(raw: Iterable[dict], source: str, *, server_references: bool = True) -> list[Rule]:
    """``raw`` (``[{name, pattern | reference}]``) as rules, each checked: a name of letters,
    digits, ``_ . -``; exactly one of a pattern that compiles or a ``${secret:}`` / ``${env:}``
    reference; no name twice, nor a built-in's. An org's pattern must be one the bounded matcher
    runs (:mod:`provisa.security.bounded_pattern`); with ``server_references`` False (a held
    org's rules) an ``${env:...}`` reference is refused by name."""
    rules: list[Rule] = []
    seen = {r.name for r in (*BUILTINS, CREDENTIAL_FIELD)}
    for item in raw:
        name = str(item.get("name") or "").strip()
        pattern = item.get("pattern") or None
        reference = item.get("reference") or None
        if not _NAME.match(name):
            raise RuleInvalid(name, "a name is 1-64 letters, digits, '_', '.' or '-'")
        if name in seen:
            raise RuleInvalid(name, "the name is already used")
        if (pattern is None) == (reference is None):
            raise RuleInvalid(name, "give either a pattern or a reference")
        if pattern is not None:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise RuleInvalid(name, f"the pattern does not compile: {exc}") from exc
            if source == "org":
                _org_pattern(name, pattern)
        if reference is not None:
            matched = _REFERENCE.match(reference)
            if matched is None:
                raise RuleInvalid(name, "a reference is ${secret:NAME} or ${env:NAME}")
            if matched.group(1) == "env" and not server_references:
                raise RuleInvalid(name, _SERVER_REFERENCE, "redaction.server_reference")
        seen.add(name)
        rules.append(Rule(name, pattern, reference, source))
    return rules


_SERVER_REFERENCE = (
    "an organization on this server may not reference the server's environment; "
    "use ${secret:NAME} from the organization's own vault"
)


def _replacer(rule: Rule) -> Callable[[str, str], str]:
    """``(text, marker) -> text`` for one pattern rule: an org's on the bounded matcher, the
    built-ins and the deployment's (the operator's own) on ``re``."""
    assert rule.pattern is not None
    if rule.source == "org":
        bounded: BoundedPattern = compile_bounded(rule.pattern)
        return lambda text, said: bounded.sub(lambda _m: said, text)
    compiled = re.compile(rule.pattern)
    check = _VALIDATORS.get(rule.name)
    if check is None:
        return lambda text, said: compiled.sub(lambda _m: said, text)
    return lambda text, said: compiled.sub(lambda m: said if check(m) else m.group(0), text)


#: One pattern rule as it runs: its name, and ``(text, marker) -> text``.
_Pattern = tuple[str, Callable[[str, str], str]]


def _patterns(rules: Iterable[Rule]) -> tuple[_Pattern, ...]:
    return tuple((rule.name, _replacer(rule)) for rule in rules if rule.pattern is not None)


_BUILTIN_PATTERNS = _patterns(BUILTINS)

# --- what is held --------------------------------------------------------------------------------

#: What keeps a value matched. One of these three, for a value nothing holds; else the slot of a
#: live credential (``("slot", kind, holder)``) or what uses it (``("user", owner)``).
_Claim = tuple[Hashable, ...]
_TYPED: _Claim = ("typed",)
_RESOLVED: _Claim = ("resolved",)
_ONE_TIME: _Claim = ("one time",)

#: Counts uses, so the value unused longest is known.
_uses = count()


class _Entry:
    """One value held: the name its marker says, what claims it -- each claim with when it lapses
    on the monotonic clock, None for never -- whether it is a login's password and its user name
    both, and its last use, the one field ever changed."""

    __slots__ = ("claims", "is_user_name", "name", "used")

    def __init__(
        self, name: str, claims: dict[_Claim, float | None], is_user_name: bool = False
    ) -> None:
        self.name = name
        self.claims = claims
        self.is_user_name = is_user_name
        self.used = next(_uses)

    def without(self, claim: _Claim) -> _Entry:
        kept = _Entry(
            self.name,
            {c: lapses for c, lapses in self.claims.items() if c != claim},
            self.is_user_name,
        )
        kept.used = self.used
        return kept


@dataclass(frozen=True)
class _Scope:
    """What one org holds; under "" what the deployment does, with what was noted with no org
    bound. No dict in it is changed once it is here."""

    rules: tuple[Rule, ...] = ()
    patterns: tuple[_Pattern, ...] = ()
    loaded: bool = False
    #: Reference rules' resolved values (value -> rule name).
    references: dict[str, str] = field(default_factory=dict)
    #: The secrets the org's model can reach (value -> ``auto:<name>``), and their names.
    secrets: dict[str, str] = field(default_factory=dict)
    secret_names: tuple[str, ...] = ()
    #: The values noted: as they resolved, as they were typed, as the server obtained them.
    noted: dict[str, _Entry] = field(default_factory=dict)
    #: Each live credential's values, newest first: (kind, holder) -> values.
    slots: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    #: Which load of the rules this is of: one that began earlier never replaces it.
    turn: int = -1
    index: held_values.Index = held_values.NOTHING

    def holds(self, value: str) -> bool:
        return value in self.noted or value in self.secrets or value in self.references

    def matches(self, value: str) -> bool:
        """Whether ``value``, one that no one could guess, is replaced wherever its text appears:
        held, and nowhere known to be its login's user name, which any text may name."""
        entry = self.noted.get(value)
        return self.holds(value) and not (entry is not None and entry.is_user_name)

    def matches_anywhere(self, value: str) -> bool:
        """Whether ``value`` is replaced wherever a statement the audit trail keeps writes it: as
        :meth:`matches`, unless only a form it was typed into holds it. Whoever may fill the form
        chooses that value, so it is replaced only where a credential stands, and no one blanks a
        name every statement of the org reads by typing it there (REQ-2087)."""
        entry = self.noted.get(value)
        typed_only = (
            entry is not None
            and entry.claims.keys() == {_TYPED}
            and value not in self.secrets
            and value not in self.references
        )
        return self.matches(value) and not typed_only

    def secret_name(self, value: str) -> str | None:
        entry = self.noted.get(value)
        return self.secrets.get(value) if entry is None else entry.name

    def name_of(self, value: str) -> str | None:
        return self.secret_name(value) or self.references.get(value)


@dataclass(frozen=True)
class _State:
    """Everything held, and the values' table of each org and of all of them together."""

    scopes: dict[str, _Scope]
    every: held_values.Index = held_values.NOTHING

    def name_in_any(self, value: str) -> str | None:
        """The marker's name for ``value`` in a record of no org: the deployment's rules and every
        secret, never another org's own reference rule."""
        own = self.scopes[""].name_of(value)
        if own is not None:
            return own
        names = (scope.secret_name(value) for scope in self.scopes.values())
        return next((name for name in names if name is not None), None)


#: Nothing but the built-ins.
BUILTINS_ONLY = _State({"": _Scope()})
_state = BUILTINS_ONLY
#: Held while the next state is made from this one; never to read one, nor while a reference
#: resolves. Re-entrant, so a note made by what interrupts one (a signal's handler) returns.
_lock = threading.RLock()
#: Which load of the rules began first (``_Scope.turn``).
_turns = count()
#: Pattern rules that exceeded the matcher's step limit, per org ("" for no org's records).
_exceeded: dict[str, set[str]] = {}
#: How many statements :func:`redact_statement` keeps as it redacted them, the least recently used
#: forgotten first: the audit trail keeps the same statement on every request that runs it, and
#: redacting it again each time costs more than the request's CPU bound (REQ-2404).
STATEMENT_MEMO_SIZE = 512


class _StatementMemo:
    """The statements redacted under one state, by (text, org, language). A memo is of one state
    only: a state in force that is not its own is redacted by none of it."""

    __slots__ = ("kept", "state")

    def __init__(self, state: _State) -> None:
        self.state = state
        self.kept: OrderedDict[tuple[str, str | None, str], str] = OrderedDict()


_statement_memo = _StatementMemo(BUILTINS_ONLY)
#: Held while the memo is read or changed; never while a statement is redacted.
_memo_lock = threading.Lock()


def _forget_statements(state: _State) -> None:
    """The memo of ``state``, which is now in force, empty: what an earlier state redacted is
    kept no longer."""
    global _statement_memo
    with _memo_lock:
        _statement_memo = _StatementMemo(state)


def _exceeded_once(org_id: str | None, name: str, exc: StepLimitExceeded) -> None:
    said = _exceeded.setdefault(org_id or "", set())
    if name in said:
        return
    said.add(name)
    _log.error(
        "redaction rule %r of org %s: %s; the text was withheld",
        name,
        org_id,
        exc,
    )


def _rebuild(state: _State, org: str, scope: _Scope, touched: Iterable[str]) -> _State:
    """``state`` with ``org`` holding ``scope``; ``touched`` is every value that may have come or
    gone. The tables are made with it, so there is no state whose tables miss a value of it. Here
    a value is classed, as it is registered: the tables hold those replaced wherever they appear
    (one no one could guess, or an explicit rule's) and no other."""
    before = state.scopes.get(org, _Scope())
    # An explicit rule's value is replaced wherever it appears, a guessable one included: the org
    # named it to be (REQ-2087, amended 2026-12-14).
    explicit = {*before.references, *scope.references}
    values = {
        v for v in touched if len(v) >= MIN_SECRET_LENGTH and (v in explicit or not is_guessable(v))
    }
    added = [v for v in values if scope.matches(v) and not before.matches(v)]
    removed = [v for v in values if before.matches(v) and not scope.matches(v)]
    others = [held for name, held in state.scopes.items() if name != org]
    index, every = before.index, state.every
    if added or removed:
        index = held_values.changed(index, added, removed)
        every = held_values.changed(
            every,
            [v for v in added if not any(held.matches(v) for held in others)],
            [v for v in removed if not any(held.matches(v) for held in others)],
        )
    return _State({**state.scopes, org: replace(scope, index=index)}, every)


def _swap(org: str, scope: _Scope, touched: Iterable[str]) -> None:
    """Put ``scope`` in force for ``org``. Called under ``_lock``."""
    global _state
    _state = _rebuild(_state, org, scope, touched)
    _forget_statements(_state)


def _marked(text: str, found: list[tuple[int, int, str]], named: bool) -> str:
    """``text`` with each (start, end, name) of ``found`` replaced by its marker. Where two
    overlap, one marker, of the one that begins first (the longer of two that begin together),
    stands for both."""
    if not found:
        return text
    parts: list[str] = []
    at = 0
    for start, end, name in sorted(found, key=lambda span: (span[0], -span[1], span[2])):
        if start >= at:
            parts += [text[at:start], _marker(name, named)]
        at = max(at, end)
    return "".join([*parts, text[at:]])


def _redacted(text: str, org_id: str | None, named: bool) -> str:
    """:func:`_redacted_by` under the state in force."""
    return _redacted_by(_state, text, org_id, named)


def _redacted_by(state: _State, text: str, org_id: str | None, named: bool) -> str:
    """``text`` with each match replaced: by the marker naming its rule, or (``named`` False, the
    client's form) by the bare marker, a marker already in the text losing its name too. Text a
    client of no org is sent is redacted with the shared values only. The text
    of an org whose rules are not loaded yet is redacted by the deployment's and by what is held
    for that org so far, never by another org's secrets."""
    if not text:
        return text
    from provisa.core.domain_policy import without_key_marks

    text = without_key_marks(text)  # REQ-039: an internal name is in no record and no answer
    source = text
    shared = state.scopes[""]
    patterns = (*_BUILTIN_PATTERNS, *shared.patterns)
    if org_id is None and not named:
        # A caller with no org is told no org's value: that it was replaced would confirm it.
        indexes: tuple[held_values.Index, ...] = (shared.index,)
        name_of = shared.name_of
    elif org_id is None:
        indexes = (state.every,)
        name_of = state.name_in_any
    else:
        own = state.scopes.get(org_id, _Scope())
        patterns = (*patterns, *own.patterns)
        indexes = (shared.index, own.index)

        def name_of(value: str) -> str | None:
            return own.name_of(value) or shared.name_of(value)

    read = held_values.readings(text)
    given, text = (
        text,
        _marked(
            text,
            [
                (start, end, name)
                for start, end, value in _held_found(text, read, indexes)
                if (name := name_of(value)) is not None
            ]
            # Read before any rule replaces the key an engine's error names (REQ-2087, amended
            # 2026-12-16 after review 22).
            + [(*span, CREDENTIAL_FIELD.name) for span in _engine_echoes(text)],
            named,
        ),
    )
    for name, rewrite in patterns:
        marker = _marker(name, named)
        try:
            text = rewrite(text, marker)
        except StepLimitExceeded as exc:
            # The text is withheld whole: what the rule would have removed is not known, and
            # a rule only ever removes text (REQ-2087). Said once per rule, by name.
            _exceeded_once(org_id, name, exc)
            return marker
    if text != given:
        read = held_values.readings(text)
    standing = _within_dollar_quotes(text, credential_positions.standing_in(read))
    standing += _sql_in_line(text)
    text = _marked(text, [(*span, CREDENTIAL_FIELD.name) for span in standing], named)
    echoes = _echoes_hidden(source, text)
    text = _marked(text, [(*span, CREDENTIAL_FIELD.name) for span in echoes], named)
    return text if named else _NAMED_MARKER.sub(CLIENT_MARKER, text)


#: PostgreSQL's syntax error, which repeats the token where it stopped (``at or near "x"``); the
#: token runs to the first quote that ends a word.
_ECHO = re.compile(r'at or near "(?P<token>[^\n]*?)"(?=\s|$)')
#: The statement line a PostgreSQL error shows (``LINE 1: ALTER ROLE r PASSWORD x``).
_ECHO_LINE = re.compile(r"(?m)^LINE \d++: (?P<line>[^\n]*+)")


def _echo_lines(text: str) -> list[tuple[int, int, str, str]]:
    """Each ``at or near "token"`` of ``text``: where the token begins, where it ends (the last
    quote of its line, so what the token would leave of a quote it holds is in it), the token, and
    the LINE text that follows it (empty where none does)."""
    lines = [(m.start(), m.group("line")) for m in _ECHO_LINE.finditer(text)]
    starts = [start for start, _ in lines]
    echoes = []
    for m in _ECHO.finditer(text):
        i = bisect_left(starts, m.end())
        line_end = text.find("\n", m.end())
        last_quote = text.rfind('"', m.start("token"), len(text) if line_end < 0 else line_end)
        echoes.append(
            (m.start("token"), last_quote, m.group("token"), lines[i][1] if i < len(lines) else "")
        )
    return echoes


def _echoes_hidden(source: str, text: str) -> list[tuple[int, int]]:
    """Where ``text``, ``source`` redacted, still repeats in a PostgreSQL error's ``at or near``
    a token its LINE text no longer shows as often as ``source`` showed it: what the LINE hides,
    the echo hides too (REQ-2087). Each echo of ``text`` is read against the next echo of
    ``source`` with the same token."""
    if "at or near" not in text:
        return []
    given = _echo_lines(source)
    found: list[tuple[int, int]] = []
    i = 0
    for start, end, token, line in _echo_lines(text):
        while i < len(given) and given[i][2] != token:
            i += 1
        if i == len(given):
            break
        shown = given[i][3].count(token) if token else 0
        if line.count(token) < shown and not credential_positions.is_stand_in(token):
            found.append((start, end))
        i += 1
    return found


#: PostgreSQL's unique and foreign-key detail: ``Key (<column>[, ...])=(<value>[, ...])``, the
#: value running to the close before what PostgreSQL writes after it, or to the end of its line.
_KEY_DETAIL = re.compile(
    r"(?m)Key \((?P<columns>[^()\n]*+)\)=\((?P<values>[^\n]*?)\)"
    r"(?= already exists| is not present in table| is still referenced from table"
    r"| conflicts with existing key|\.?$)"
)
#: MySQL's duplicate-entry error, however it is wrapped (``(1062, "Duplicate entry '<value>' for
#: key '<table>.<key>'")``): the text inside is the same.
_DUPLICATE_ENTRY = re.compile(r"Duplicate entry '(?P<value>[^'\n]*+)' for key '(?P<key>[^'\n]*+)'")
#: SQL Server's duplicate-key value; the constraint or index it names stands before it on its line.
_DUPLICATE_KEY_VALUE = re.compile(r"The duplicate key value is \((?P<value>[^\n]*)\)")
_NAMED_KEY = re.compile(r"(?:constraint|index) '(?P<key>[^'\n]*+)'")


def _key_detail_values(columns: str, start: int, values: str) -> list[tuple[int, int]]:
    """Where the values of a PostgreSQL key detail paired with a credential column stand, ``start``
    where ``values`` begins in the text. Where the values do not split into one per column (a value
    holding ``, ``), which value is the credential's is not known, so all of them are hidden, as a
    statement that does not lex names nothing (REQ-2087, amended 2026-12-16 after review 22)."""
    names = [name.strip().strip('"') for name in columns.split(",")]
    if not any(_names_credential(name) for name in names):
        return []
    parts = values.split(", ")
    if len(parts) != len(names):
        return [(start, start + len(values))]
    found = []
    at = start
    for name, part in zip(names, parts):
        if _names_credential(name):
            found.append((at, at + len(part)))
        at += len(part) + 2
    return found


def _engine_echoes(text: str) -> list[tuple[int, int]]:
    """Where a database error repeats a value it names a credential column or key for (REQ-2087,
    amended 2026-12-16 after review 22): PostgreSQL's ``Key (column)=(value)`` detail, MySQL's
    ``Duplicate entry 'value' for key '...'`` however it is wrapped, and SQL Server's ``The
    duplicate key value is (value)`` after a constraint or index whose name holds a credential
    word. Each pattern reads forward once, within a line: linear."""
    found: list[tuple[int, int]] = []
    if "Key (" in text:
        for m in _KEY_DETAIL.finditer(text):
            found += _key_detail_values(m.group("columns"), m.start("values"), m.group("values"))
    if "Duplicate entry '" in text:
        found += [
            m.span("value")
            for m in _DUPLICATE_ENTRY.finditer(text)
            if _names_credential(m.group("key"))
        ]
    if "The duplicate key value is (" in text:
        keys = list(_NAMED_KEY.finditer(text))
        key_ends = [key.end() for key in keys]
        for m in _DUPLICATE_KEY_VALUE.finditer(text):
            i = bisect_right(key_ends, m.start()) - 1
            line_start = text.rfind("\n", 0, m.start()) + 1
            if i >= 0 and keys[i].start() >= line_start and _names_credential(keys[i]["key"]):
                found.append(m.span("value"))
    return [
        (start, end)
        for start, end in found
        if start < end and not credential_positions.is_stand_in(text[start:end])
    ]


def _within_dollar_quotes(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """``spans`` with each that begins inside a dollar-quoted string of the SQL a line carries cut
    at the string's close: the line keeps its closing ``$$`` as the kept statement does
    (``dblink_connect($$host=h password=x$$)``, REQ-2087 amended 2026-12-15)."""
    if "$" not in text or not spans:
        return spans
    quoted = [
        (literal.opened, literal.closed)
        for literal in _sql_parts(text).literals
        if text[literal.start] == "$"
    ]
    if not quoted:
        return spans
    opens = [opened for opened, _ in quoted]
    cut = []
    for start, end in spans:
        i = bisect_right(opens, start) - 1
        if i >= 0 and start < quoted[i][1] < end:
            end = quoted[i][1]
        cut.append((start, end))
    return cut


def _sql_in_line(text: str) -> list[tuple[int, int]]:
    """Where a credential stands in the SQL a log line, an error message or a span attribute
    carries, read by the reader a kept statement is read by (REQ-2087, amended 2026-12-15, log
    lines read SQL too): :func:`_sql_positions`. What a rule has already replaced there is left as
    it stands."""
    if not _may_name_credential(text, text.lower()):
        return []
    return [
        (start, end)
        for start, end in _sql_positions(text, line=True) + _prose_values(text)
        if start < end and not credential_positions.is_stand_in(text[start:end])
    ]


#: A word of prose, or what ends a clause there: a semicolon or a line break.
_PROSE_TOKEN = re.compile(r"[;\n]|[^\s;]++")
#: What may wrap a value in prose and is no part of it.
_PROSE_WRAP_OPEN = "('\"`["
_PROSE_WRAP_CLOSE = ".,:;)'\"`]"


#: A word of prose after which, in a clause holding a credential word, the next word is a value:
#: ``to`` (review 19) and ``is``, ``was``, ``=`` (REQ-2087, amended 2026-12-16 after review 20).
_PROSE_VALUE_MARKS = frozenset({"to", "is", "was", "="})


def _prose_values(text: str) -> list[tuple[int, int]]:
    """Each value in prose that directly follows a credential word (``login failed password
    73914826``, ``token 73914826 executing: ...``), or follows ``to``, ``is``, ``was``, ``=`` or a
    colon after a credential word in the same clause (``password reset for 'bob' to 73914826``,
    ``password for bob = 73914826``, ``changed password: old 73914826``): hidden as a key=value
    pair's value is (REQ-2087, amended 2026-12-16 after reviews 19 and 20). After ``to``, ``is``,
    ``was`` and ``=`` the value is the next word; after a colon it is the next word holding a digit
    in the clause. A value holds a digit, so a word of prose (``password authentication failed``)
    is none. An ``=`` written against a word in the clause marks the value as one standing alone
    does (``bob=73914826``, ``bob= 73914826``, ``=73914826``; amended after review 21). A word
    written with ``=`` in it (``max_tokens=4096``, ``pwd:=x``) is a key=value, read by the
    key-value rule: it opens no clause. A clause ends at a semicolon, a line break, or a
    word that ends with a period or a comma. Each word is read once: linear."""
    found: list[tuple[int, int]] = []
    after_word = False  # the word before named a credential
    in_clause = False  # a credential word was written earlier in this clause
    after_mark = False  # the word before was ``to``, ``is``, ``was`` or ``=``
    after_colon = False  # a colon stood earlier in this credential clause, no value after it yet
    for token in _PROSE_TOKEN.finditer(text):
        word = token.group()
        if word in (";", "\n"):
            after_word = in_clause = after_mark = after_colon = False
            continue
        start, end = token.span()
        while start < end and text[start] in _PROSE_WRAP_OPEN:
            start += 1
        while end > start and text[end - 1] in _PROSE_WRAP_CLOSE:
            end -= 1
        equals = text.rfind("=", start, end)
        if in_clause and equals >= 0:
            # An ``=`` written against a word is an ``=`` of the clause as one standing alone is
            # (``bob=73914826``, ``bob= 73914826``, ``=73914826``; REQ-2087, amended 2026-12-16
            # after review 21): what follows it in the word is the value, and a word ending with
            # it marks the next.
            value = equals + 1
            while value < end and text[value] in _PROSE_WRAP_OPEN:
                value += 1
            if any(ch.isdigit() for ch in text[value:end]):
                found.append((value, end))
                after_colon = False
        elif (after_word or (in_clause and (after_mark or after_colon))) and any(
            ch.isdigit() for ch in text[start:end]
        ):
            found.append((start, end))
            after_colon = False
        # A comma or a period after the word parts it from what follows: no value of it.
        parted = word.endswith((".", ","))
        after_word = (
            not parted
            and not _counts_tokens(text, start, end)
            and any(
                m["marker"] is None
                and not _in_url_path(text, token.start() + m.start(), token.start() + m.end())
                for m in _CREDENTIAL_WORD.finditer(word)
            )
        )
        bare = text[start:end].lower()
        after_mark = bare in _PROSE_VALUE_MARKS or (in_clause and bare.endswith("="))
        in_clause = (in_clause or (after_word and "=" not in word)) and not parted
        after_colon = in_clause and (after_colon or ":" in text[end : token.end()])
    return found


#: What a text holds where MySQL (or Spark) may read it otherwise than Postgres does even where
#: Postgres reads every quote and comment of it closed: a ``#`` comment, a backquoted name, code
#: MySQL runs inside ``/*! ... */``, and a backslash, which MySQL reads as an escape in a string
#: (``'p\\assword'`` is ``password``; before a quote it keeps the string open) (REQ-2087, amended
#: 2026-12-16 after review 16: a literal hidden by either reading is hidden). A block comment
#: nested, which MySQL also reads otherwise, is read so only where the Postgres reading meets a
#: quote or a comment never closed.
_MYSQL_MARKS = ("#", "`", "/*!", "\\")


def _sql_positions(text: str, *, line: bool) -> list[tuple[int, int]]:
    """Where a credential stands in the SQL ``text``, one reader for a kept statement, a log line,
    an error message and a span attribute (REQ-2087, amended 2026-12-15), so each hides what the
    others hide. The text is read as Postgres reads it and, where it holds a mark MySQL reads
    otherwise (:data:`_MYSQL_MARKS`) or a quote or a comment is never closed, as MySQL reads it too:
    a credential either reading finds is hidden, the MySQL reading adding only values it reads
    closed (what follows a quote never closed is the Postgres reading's to hide). Where a reading meets a quote or a comment never
    closed, the SQL a statement's first word begins after it is read on its own (``can't execute
    ALTER ...``); and since which quote was the stray one is then not known, each credential's
    field from the first statement word on, a quoted one included (``SELECT ' ; ALTER ROLE r
    PASSWORD 'x'``), is also read with every quote taken as it comes
    (:func:`_quotes_as_they_come`). Each reading begins past where the one before stopped, so the
    cost stays linear. A ``line`` (a log line, not a kept statement) hides a statement's numbers
    from its first SQL word on (:meth:`_Statements.numbers`) only where it lexes: one that does not
    reads as the kept statement does, so whatever either hides, both hide (REQ-2087, amended
    2026-12-16 after review 19)."""
    found: list[tuple[int, int]] = []
    unclosed = False
    prose = line
    first_parts = _sql_parts(text, prose=prose)
    line = line and first_parts.open_from is None
    # MySQL has no dollar quote: a text that writes one is Postgres's from there on, and the MySQL
    # reading adds nothing past it.
    mysql_until = len(text)
    for mysql in (False, True):
        if mysql and not (unclosed or any(mark in text for mark in _MYSQL_MARKS)):
            break
        begin = 0
        while True:
            parts = (
                first_parts
                if begin == 0 and not mysql
                else _sql_parts(text, begin, mysql=mysql, prose=prose)
            )
            spans = _sql_credential_positions(
                text,
                parts,
                begin=begin,
                unclosed=not mysql,
                mysql=mysql,
                line=line,
                record=prose,
            )
            found += [span for span in spans if span[0] < mysql_until] if mysql else spans
            if not mysql:
                dollar = next((lit.start for lit in parts.literals if text[lit.start] == "$"), None)
                if dollar is not None:
                    mysql_until = min(mysql_until, dollar)
            if parts.open_from is None:
                break
            unclosed = True
            if not mysql and text[parts.open_from] == "$":
                mysql_until = min(mysql_until, parts.open_from)
            restart = _LINE_STATEMENT.search(text, parts.open_from + 1)
            if restart is None:
                break
            begin = restart.start()
    if unclosed and (first := _LINE_STATEMENT.search(text)) is not None:
        found += _quotes_as_they_come(text, first.start())
    return sorted(set(found))  # one marker where two readings find the same, an empty one too


#: A word that begins a statement setting a credential, where a log line's SQL may begin. It is
#: read where a quote is written against it too (``SELECT 'ALTER ROLE r PASSWORD x``): it is read
#: only where a quote is never closed, and which quote was the stray one is then not known.
_LINE_STATEMENT = re.compile(r"(?i)(?<![\w$.\"])(?:alter|create|set|do)(?![\w$\"'])")


#: The built-ins whose matches are digits, spaces and dashes alone, matched anywhere in a
#: statement: no name of what it reads is written so.
_DIGIT_SHAPES = frozenset({"card_number", "us_ssn"})
_STATEMENT_PATTERNS = tuple(
    (name, rewrite) for name, rewrite in _BUILTIN_PATTERNS if name in _DIGIT_SHAPES
)
#: What a statement holds in lower case wherever a built-in shape is in it: one holding none of a
#: shape's is not searched for that shape, so a statement costs no pass of each over its text.
_SHAPE_MARKS: dict[str, tuple[str, ...]] = {
    "bearer_token": ("bearer",),
    "provisa_access_token": ("provisa_",),
    "json_web_token": ("eyj",),
    "signed_address": ("sig", "x-amz-security-token"),
    "gcp_access_token": ("ya29.",),
    "aws_access_key_id": ("akia", "asia"),
    "aws_secret_access_key": ("aws_secret_access_key",),
    "gcp_api_key": ("aiza",),
    "azure_storage_key": ("accountkey=",),
    "github_token": ("gh",),
    "slack_token": ("xox",),
    "private_key": ("private key",),
}
_LITERAL_PATTERNS = tuple(
    (rule.name, re.compile(rule.pattern), _VALIDATORS.get(rule.name), _SHAPE_MARKS[rule.name])
    for rule in BUILTINS
    if rule.pattern is not None and rule.name not in _DIGIT_SHAPES
)

#: The language a statement the audit trail keeps is written in. Only SQL's literals are read:
#: GraphQL, Cypher and SPARQL write their strings with escapes SQL does not read, so a reading of
#: them as SQL would pair their quotes otherwise than they do (REQ-2087, amended 2026-12-14).
StatementLanguage = Literal["sql", "graphql", "cypher", "sparql"]


class _Literal(NamedTuple):
    """A string literal of a SQL statement: where it is written, and where its value is."""

    start: int
    opened: int
    closed: int
    end: int


#: A literal, a quoted name or a comment of SQL, as the dialect Provisa parses SQL with (Postgres)
#: reads it: ``E'...'`` alone reads backslash escapes. A block comment nests and a dollar quote ends
#: at its own tag, so of each of those only the opening is matched here; an opening quote never
#: closed is matched alone. A line comment ends at a carriage return as at a line feed (scan.l:
#: non_newline [^\n\r]), so what follows either is code.
_SQL_PART = re.compile(
    r"(?P<line>--[^\n\r]*+)"
    r"|(?P<escaped>(?<![\w$])[Ee]'(?:[^'\\]|\\.|'')*+')"
    r"|(?P<quote>(?:(?<![\w$])(?:[XxBbNn]|[Uu]&))?'(?:[^']|'')*+')"
    r'|(?P<name>"(?:[^"]|"")*+")'
    r"|(?P<block>/\*)"
    r"|(?P<dollar>(?<![\w$])\$(?:[^\W\d]\w*+)?\$)"
    r"|(?P<open>(?<![\w$])[Ee]'|['\"])",
    re.DOTALL,
)
_BLOCK_EDGE = re.compile(r"/\*|\*/")
#: The same parts as MySQL (and Spark, which reads strings as it does) reads them: a backslash escapes
#: the character after it in a string, ``#`` begins a line comment as ``--`` does, a block comment
#: does not nest, and ``/*! ... */`` is code MySQL runs (mysqldump writes it), so only its opening
#: and its close are comments. A double-quoted string is a string literal, as MySQL's default mode
#: and Spark read one (REQ-2087, amended 2026-12-16 after review 16); a backquoted name (MySQL,
#: Spark, Databricks) is a quoted name, an option's key among them.
_MYSQL_PART = re.compile(
    r"(?P<line>(?:--|#)[^\n\r]*+)"
    r"|(?P<quote>(?:(?<![\w$])[XxBbNn])?(?:'(?:[^'\\]|\\.|'')*+'|\"(?:[^\"\\]|\\.|\"\")*+\"))"
    r"|(?P<name>`(?:[^`]|``)*+`)"
    r"|(?P<run>/\*!\d*+)"
    r"|(?P<block>/\*)"
    r"|(?P<close>\*/)"
    r"|(?P<open>['\"])",
    re.DOTALL,
)
#: An apostrophe inside a word of prose (``model's``, ``can't``): a letter on each side. In a log
#: line, an error message or a span attribute it opens no quoted value (REQ-2087, amended
#: 2026-12-17); a kept statement is read as its dialect reads it.
_APOSTROPHE = r"(?P<apostrophe>(?<=[^\W\d_])'(?=[^\W\d_]))|"
_SQL_PROSE_PART = re.compile(_APOSTROPHE + _SQL_PART.pattern, re.DOTALL)
_MYSQL_PROSE_PART = re.compile(_APOSTROPHE + _MYSQL_PART.pattern, re.DOTALL)


class _Edges(NamedTuple):
    """What a SQL text writes that ends a comment or a dollar quote, read once for the text
    however many readings of it begin past a quote or a comment never closed (REQ-2087, amended
    2026-12-16: hiding costs time in proportion to the statement's length, a statement never
    closed included): the block comment edges as one scan from the text's start reads them, the
    depth after each, and the first later edge each one's depth falls below; where each ``*/`` is
    written; and where each ``$tag$`` is written."""

    starts: list[int]
    ends: list[int]
    depths: list[int]
    lower: list[int]
    closes: list[int]
    tags: dict[str, list[int]]


class _ThisText:
    """A text as the key of what was read of it, equal to that very object alone. A string found
    again by its characters is compared with the whole of an equal one kept from an earlier
    reading, at each lookup: a line hidden a second time cost the square of its length."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __hash__(self) -> int:
        return id(self.text)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ThisText) and self.text is other.text


@lru_cache(maxsize=8)
def _edges(this: _ThisText) -> _Edges:
    text = this.text
    starts: list[int] = []
    ends: list[int] = []
    depths: list[int] = []
    depth = 0
    for edge in _BLOCK_EDGE.finditer(text):
        depth += 1 if edge.group() == "/*" else -1
        starts.append(edge.start())
        ends.append(edge.end())
        depths.append(depth)
    lower = [len(depths)] * len(depths)
    waiting: list[int] = []
    for i, value in enumerate(depths):
        while waiting and depths[waiting[-1]] > value:
            lower[waiting.pop()] = i
        waiting.append(i)
    closes = [m.start() for m in _BLOCK_CLOSE.finditer(text)]
    tags: dict[str, list[int]] = {}
    for tag in _DOLLAR_TAGS.finditer(text):
        tags.setdefault(tag.group(1), []).append(tag.start())
    return _Edges(starts, ends, depths, lower, closes, tags)


#: Each ``$tag$`` written, overlapping ones included, as :meth:`str.find` finds a tag.
_DOLLAR_TAGS = re.compile(r"(?=(\$(?:[^\W\d]\w*+)?\$))")
#: Where ``*/`` is written, overlapping ones included, as :meth:`str.find` finds it.
_BLOCK_CLOSE = re.compile(r"(?=\*/)")


def _block_end(text: str, at: int) -> int:
    """Where the block comment opened before ``at`` ends, its nested ones read; -1 if never, as
    :meth:`str.find` says it. The edges are those one scan of the whole text reads, so each
    reading costs a bounded number of steps."""
    edges = _edges(_ThisText(text))
    i = bisect_left(edges.starts, at)
    if i == len(edges.starts):
        return -1
    floor = edges.depths[i - 1] if i else 0
    # The first edge from ``i`` on whose depth is below ``floor``: each step down is one.
    j = i
    while j < len(edges.depths) and edges.depths[j] >= floor:
        j = edges.lower[j]
    return -1 if j == len(edges.depths) else edges.ends[j]


def _next_close(text: str, at: int) -> int:
    """Where the first ``*/`` from ``at`` begins; -1 if none, as :meth:`str.find` says it."""
    closes = _edges(_ThisText(text)).closes
    i = bisect_left(closes, at)
    return closes[i] if i < len(closes) else -1


def _next_tag(text: str, tag: str, at: int) -> int:
    """Where the first ``tag`` (a dollar quote's ``$tag$``) from ``at`` begins; -1 if none."""
    ats = _edges(_ThisText(text)).tags.get(tag, [])
    i = bisect_left(ats, at)
    return ats[i] if i < len(ats) else -1


class _Parts(NamedTuple):
    """The string literals, the comments and the quoted names of a SQL statement, each in order,
    and where a quote or a comment of it opens that is never closed (None when each is): the
    statement is then no SQL the dialect reads, and what follows there is no name it read."""

    literals: list[_Literal]
    comments: list[tuple[int, int]]
    names: list[tuple[int, int]]
    open_from: int | None


def _sql_parts(text: str, begin: int = 0, *, mysql: bool = False, prose: bool = False) -> _Parts:
    """The string literals and the comments of the SQL statement ``text`` from ``begin``, up to a
    quote or a comment of it never closed, as Postgres reads them, or as MySQL does where
    ``mysql`` (:data:`_MYSQL_PART`); in ``prose`` (a log line, an error message, a span attribute)
    an apostrophe inside a word opens nothing (:data:`_APOSTROPHE`). One scan, so a statement costs
    in proportion to its length."""
    if prose:
        lexer = _MYSQL_PROSE_PART if mysql else _SQL_PROSE_PART
    else:
        lexer = _MYSQL_PART if mysql else _SQL_PART
    literals: list[_Literal] = []
    comments: list[tuple[int, int]] = []
    names: list[tuple[int, int]] = []
    running = 0  # how many ``/*!`` MySQL runs the code of are open
    at = begin
    while at < len(text):
        for part in lexer.finditer(text, at):
            kind, start, end = part.lastgroup, part.start(), part.end()
            if kind == "apostrophe":
                continue
            if kind == "escaped" or kind == "quote":
                # A prefix (E, U&, X, B, N) is at most two characters before the quote.
                opened = start + next(
                    i for i, c in enumerate(text[start : start + 3]) if c in "'\""
                )
                literals.append(_Literal(start, opened + 1, end - 1, end))
            elif kind == "line" or kind == "run":
                comments.append((start, end))
                running += kind == "run"
            elif kind == "close":
                if running:  # the close of code MySQL runs; anywhere else an operator's text
                    comments.append((start, end))
                    running -= 1
            elif kind == "name":
                names.append((start, end))
            elif kind == "block":
                at = _next_close(text, end) + 2 if mysql else _block_end(text, end)
                if at < (2 if mysql else 0):
                    return _Parts(literals, comments, names, start)
                comments.append((start, at))
                break  # the scan goes on after the comment, read by hand
            elif kind == "dollar":
                tag = part.group()
                while True:
                    closed = _next_tag(text, tag, end)
                    if closed < 0:
                        return _Parts(literals, comments, names, start)
                    at = closed + len(tag)
                    literals.append(_Literal(start, end, closed, at))
                    # A tag written against the one that closes opens a dollar quote of its
                    # own: the closing tag's ``$`` is no identifier's, as Postgres reads
                    # ``$$a$$$$b$$`` as two literals.
                    follow = _DOLLAR_TAG.match(text, at)
                    if follow is None:
                        break
                    start, end, tag = follow.start(), follow.end(), follow.group()
                break  # the scan goes on after the literal, read by hand
            elif kind == "open":
                return _Parts(literals, comments, names, start)
        else:
            break
    return _Parts(literals, comments, names, None)


def _without_comments(
    read: held_values.Reading, comments: list[tuple[int, int]]
) -> held_values.Reading:
    """The statement ``read`` holds with each comment one space, mapped back to where its text
    was written: what stands before a literal is read from the code alone, so no comment between a
    name and its value hides the value, and none says a literal stands where it does not."""
    text = read.text
    parts: list[str] = []
    here, there = [0], [0]
    at = written = 0
    for start, end in comments:
        parts += [text[at:start], " "]
        written += start - at
        here += [written, written + 1]
        there += [start, end]
        written += 1
        at = end
    parts.append(text[at:])
    return held_values.Reading("".join(parts), here, there, read)


def _in_literals(
    literals: list[_Literal], spans: Iterable[tuple[tuple[int, int], str]]
) -> list[tuple[int, int, str]]:
    """What of ``spans`` (each with its rule's name) is replaced: a literal's whole value where a
    credential's position begins at its opening (the literal stands where a credential does), and
    one that lies inside a literal's value. Nothing outside a literal: what the statement names is never replaced, and
    one read past a literal's end was read across what the statement says."""
    starts = [literal.start for literal in literals]
    found = []
    for (start, end), name in spans:
        i = bisect_right(starts, start) - 1
        if i < 0:
            continue
        literal = literals[i]
        if name == CREDENTIAL_FIELD.name and start <= literal.opened < literal.closed:
            found.append((literal.opened, literal.closed, name))
        elif literal.opened <= start and end <= literal.closed:
            found.append((start, end, name))
    return found


#: A name as SQL writes one unquoted (Postgres): a letter or an underscore, then those, digits and
#: dollar signs.
_BARE_NAME = re.compile(r"[^\W\d][\w$]*+")
#: A word that may name a credential's field or begin where one is written: one holding a mark of a
#: credential's name (:func:`credential_positions.names_a_credential` decides), or IDENTIFIED; with
#: the dotted parts of a setting's name after it (Spark's ``spark.hadoop.fs.s3a.secret.key``).
_TRIGGER = re.compile(
    r"(?i)(?<![\w$])(?=[^\W\d])[\w$]*?(?:pass|pw|secret|token|key|credential|authoriz|identified)"
    r"[\w$]*+(?:\.(?=[^\W\d])[\w$]++)*+"
)
#: What a statement holds in lower case wherever a credential may be written in it (a U& name may
#: spell one with escapes: ``U&"p\\0061ssword"``; an address split across continued strings,
#: ``'postgresql://u:x' 'y@h/d'``, holds ``://``; a literal may spell a credential word with
#: backslash escapes, an E literal's or MySQL's: ``E'p\\x61ssword'``, ``'p\\assword'``).
_TRIGGER_MARKS = (
    "pass", "pw", "secret", "token", "key", "credential", "authoriz", "identified", "u&", "://",
    "\\",
)  # fmt: skip
#: The keys a password follows with nothing between, in a role statement, an OPTIONS list
#: (postgres_fdw's password and libpq's sslpassword, a key file's passphrase) or anywhere else.
_PASSWORD_KEYS = frozenset({"password", "sslpassword"})
#: What joins a field to its value in a comparison or an assignment: an equality, a range, a regular
#: expression's match (``~``, ``!~*``, ``~~``), LIKE and its kin, IN, BETWEEN, and IS [NOT]
#: DISTINCT FROM (REQ-2087, amended 2026-12-15: a credential column's value in any comparison).
_JOIN = re.compile(
    r"(?i)=>|:=|<=>|<>|!=|<=|>=|={1,2}|<|>|!?~~?\*?"
    r"|(?:not\s++)?(?:i?like|rlike|regexp|glob|similar\s++to|in|between(?:\s++symmetric)?)(?![\w$])"
    r"|is\s++(?:not\s++)?distinct\s++from(?![\w$])"
)
#: The joins a comparison is written with the other way round, its value first: ``"x" = password``.
_JOIN_BEFORE = re.compile(r"<=>|<>|!=|<=|>=|={1,2}|<|>|!?~~?\*?")
#: A line break, as Postgres reads one (scan.l: newline [\n\r]).
_LINE_BREAK = re.compile(r"[\n\r]")
#: What may stand before the quote of a literal never closed: E, U&, and the bit and national forms.
_LITERAL_PREFIX = re.compile(r"(?:[EeNnBbXx]|[Uu]&)?")
#: What stands unquoted after PASSWORD or IDENTIFIED BY: whatever runs to the next space, quote,
#: comma, parenthesis or semicolon, a word or not (``12345678`` is no name either).
_BARE_VALUE = re.compile(r"[^\s;,()'\"]++")
#: The words a role statement writes after PASSWORD that are no password: NULL (Postgres), and
#: MySQL's password options (PASSWORD EXPIRE, HISTORY, REUSE INTERVAL, REQUIRE CURRENT).
_NO_PASSWORD = frozenset({"null", "expire", "history", "reuse", "require"})
_SEMICOLON = re.compile(";")
#: The words that begin a statement wherever they stand as code.
_STATEMENT_START = re.compile(r"(?i)(?<![\w$.\"])(?:alter|create)(?![\w$\"])")
#: The words that begin a statement where no statement that takes them as a clause is open.
_CLAUSE_START = re.compile(r"(?i)(?<![\w$.\"])(?:set|do)(?![\w$\"])")
#: The first words of the statements that take SET or DO as a clause: UPDATE's SET, ALTER ROLE's
#: SET, INSERT's ON CONFLICT DO, CREATE RULE's DO INSTEAD, MERGE's UPDATE SET, GRANT SET.
#: A dialect's control words (T-SQL's and MySQL's IF, WHILE and ELSE, Postgres's PREPARE ... AS)
#: take a statement as their body, which is part of the statement they begin (REQ-2087, amended
#: 2026-12-16 after review 16).
_TAKES_CLAUSE = frozenset(
    {"alter", "update", "insert", "merge", "create", "with", "grant", "revoke", "explain",
     "upsert", "replace", "if", "while", "else", "prepare"}
)  # fmt: skip


#: The first words of the statements whose SET assigns columns, never a setting: UPDATE's SET,
#: INSERT's ON CONFLICT DO UPDATE SET and MySQL's INSERT ... SET, MERGE's UPDATE SET, and each
#: of those a WITH, EXPLAIN or PREPARE ... AS begins.
_ASSIGNS_COLUMNS = frozenset(
    {"update", "insert", "merge", "upsert", "replace", "with", "explain", "prepare"}
)


def _char_before(text: str, at: int) -> str:
    """The last character before ``at`` that is no white space; empty where none is."""
    while at > 0 and text[at - 1].isspace():
        at -= 1
    return text[at - 1] if at else ""


#: What stands unquoted after a credential's field and a join that is no name: it begins with a
#: digit (``12345678``, SQL Server's hashed ``0x0100...``).
_NUMBER_VALUE = re.compile(r"\d[^\s;,()'\"]*+")
#: A numeric literal written as code: digits, a decimal point, an exponent, a hexadecimal or binary
#: prefix and digit separators (``73914826``, ``1.5e3``, ``.5``, ``0x0100``, ``1_000``); none
#: begins inside a name or after a parameter's ``$``.
_NUMBER_LITERAL = re.compile(r"(?<![\w$.])(?:\d|\.\d)[\w.]*+")
#: A subscript of whole positions: ``[1]``, ``[1:2]``, ``[:2]``, ``[1:]``.
_SUBSCRIPT = re.compile(r"\[\s*+(?:\d++\s*+)?(?::\s*+(?:\d++\s*+)?)?\]")
#: A word that begins SQL, after which a log line's text is read as a statement whose numbers are
#: literals.
_SQL_WORD = re.compile(
    r"(?i)(?<![\w$.])(?:select|insert|update|delete|with|merge|values|set|alter|create|call"
    r"|exec|execute|do|upsert|replace|grant|revoke|prepare|if|while|declare|begin|where)(?![\w$])"
)
#: A word a statement begins with, where a record's line may begin one that goes on onto later
#: lines (:meth:`_Statements.scope`; REQ-2087, amended 2026-12-17).
_STATEMENT_VERB = re.compile(
    r"(?i)(?:select|insert|update|delete|merge|upsert|alter|create|call|exec|execute|grant"
    r"|revoke|prepare|declare|do|set|with|values)(?![\w$])"
)
#: A key=value a log line's prose writes (``max_tokens=4096``): a name, then ``=`` and no other
#: comparison.
_PROSE_PAIR = re.compile(r"(?<![\w$.\-])[A-Za-z_][\w.\-]*+[ \t]*+=(?![=>])")
#: MySQL's character set introducer before a string: ``_utf8mb4'x'``, ``_binary 'x'``.
_INTRODUCER = re.compile(r"_[A-Za-z0-9]++(?=\s*+['\"])")
#: A plain literal as MySQL reads one: a backslash escapes the character after it.
_MYSQL_LITERAL = re.compile(r"'(?:[^'\\]|\\.|'')*+'", re.DOTALL)
_MYSQL_STRING = re.compile(r'"(?:[^"\\]|\\.|"")*+"', re.DOTALL)
#: What an expression stands after when written just before it: an operator, an opening
#: parenthesis, a comma, a dot, a bracket.
_EXPRESSION_MARKS = frozenset("(,=<>!+-*/|&~^%:.[@#?")
#: The words an expression follows (a WHERE condition, a selected column, a function's argument).
_EXPRESSION_WORDS = frozenset(
    {"select", "where", "and", "or", "not", "on", "when", "then", "else", "having", "by", "in",
     "is", "like", "ilike", "between", "returning", "values", "case", "exists", "any", "all",
     "some", "distinct", "return", "from", "join", "lateral", "default", "check", "limit",
     "offset", "filter", "over", "into", "perform", "raise", "execute", "using", "call"}
)  # fmt: skip
#: How deep a dollar-quoted body inside another is read as SQL. A deeper one that holds a mark of a
#: credential is replaced whole, so the cost stays in proportion to the statement's length.
_BODY_DEPTH = 4


class _Statements:
    """The statements of a SQL text read into ``parts``: where each begins, the kind of each (read
    from its first words once), and what is a literal, a comment or a quoted name in it."""

    def __init__(
        self,
        text: str,
        parts: _Parts,
        begin: int = 0,
        *,
        unclosed: bool = True,
        mysql: bool = False,
        line: bool = False,
        record: bool = False,
    ) -> None:
        self.text = text
        self.begin = begin
        self.parts = parts
        self.hides_unclosed = unclosed
        self.mysql = mysql  # the parts are read as MySQL reads them (:data:`_MYSQL_PART`)
        # The text is a log line that lexes, not a kept statement: its statement begins at its
        # first SQL word (:meth:`numbers`).
        self.line = line
        # The text is a record (a log line, an error, a span attribute), lexing or not, not a kept
        # statement: a credential word in it hides only what its physical line holds
        # (:meth:`scope`; REQ-2087, amended 2026-12-17).
        self.record = record
        self._breaks: list[int] | None = None  # where each line break stands, read once
        self._line_sql: dict[tuple[int, int], int] = {}  # each window's first SQL word, read once
        self._prose_pair: dict[tuple[int, int], bool] = {}  # whether a window writes a key=value
        self._scopes: dict[tuple[int, int], tuple[int, int]] = {}  # each line's scope, read once
        self._chain_ends: dict[int, int] = {}  # where each literal's continued run ends
        self.regions = sorted(
            [(literal.start, literal.end) for literal in parts.literals]
            + parts.comments
            + parts.names
        )
        self.starts = [start for start, _ in self.regions]
        self.comment_at = dict(parts.comments)
        self.comment_ending = {end: start for start, end in parts.comments}
        self.literal_at = {literal.start: literal for literal in parts.literals}
        self.name_at = dict(parts.names)
        self.stop = len(text) if parts.open_from is None else parts.open_from
        self._openings: dict[int, str] = {}
        # A statement begins after a semicolon, and at ALTER or CREATE, which begin one wherever
        # they are code: a log line's SQL follows the line's own words (``executing: ALTER ...``).
        heads = sorted(
            [begin]
            + [
                m.end()
                for m in _SEMICOLON.finditer(text, begin, self.stop)
                if self.region_at(m.start()) is None
            ]
            + [
                m.start()
                for m in _STATEMENT_START.finditer(text, begin, self.stop)
                if m.start() > begin and self.region_at(m.start()) is None
            ]
        )
        # SET and DO begin one too where no statement that takes either as a clause is open
        # (``statement: SET PASSWORD FOR u = 'x'``; not UPDATE's SET, ALTER ROLE's SET, ON
        # CONFLICT DO): a log line's statement may begin at either (REQ-2087, amended 2026-12-15).
        self.heads = sorted(
            heads
            + [
                m.start()
                for m in _CLAUSE_START.finditer(text, begin, self.stop)
                if m.start() > begin
                and self.region_at(m.start()) is None
                and _char_before(text, m.start()) not in ("(", ",")
                and self.opening_word(heads[bisect_right(heads, m.start()) - 1])
                not in _TAKES_CLAUSE
            ]
        )
        self.kinds: dict[int, tuple[str, frozenset[int]]] = {}
        self.set_values: dict[int, int] = {}
        self.name_ending = {end: start for start, end in parts.names}
        self._lists: _Lists | None = None
        self._literal_starts = [literal.start for literal in parts.literals]
        # For each literal, the first literal from it on not yet hidden by :meth:`hide_literals`
        # (a path-compressed pointer), so each literal is handed out once however many sides of
        # comparisons cover it.
        self._unhidden = list(range(len(parts.literals) + 1))

    def _next_unhidden(self, i: int) -> int:
        root = i
        while self._unhidden[root] != root:
            root = self._unhidden[root]
        while self._unhidden[i] != root:
            self._unhidden[i], i = root, self._unhidden[i]
        return root

    def hide_literals(self, begin: int, end: int) -> list[tuple[int, int]]:
        """The value of each closed literal written from ``begin`` to ``end`` that no earlier call
        handed out: each literal once, so sides of comparisons that overlap cost no more than the
        literals they hold."""
        literals = self.parts.literals
        found: list[tuple[int, int]] = []
        i = self._next_unhidden(bisect_left(self._literal_starts, begin))
        while i < len(literals) and literals[i].start < end:
            literal = literals[i]
            if literal.end > end:
                break  # literals never overlap: none after it is inside either
            if literal.opened <= literal.closed:
                found.append((literal.opened, literal.closed))
            self._unhidden[i] = i + 1
            i = self._next_unhidden(i + 1)
        return found

    def _line_of(self, at: int) -> tuple[int, int]:
        """The physical line holding ``at``, within what this reading reads (from ``begin`` to
        ``stop``): where it begins, and where the line break that ends it stands. The breaks are
        found once for the reading, in its part of the text only, so readings begun one after
        another each read their own part."""
        if self._breaks is None:
            self._breaks = [
                m.start() for m in _LINE_BREAK.finditer(self.text, self.begin, self.stop)
            ]
        i = bisect_left(self._breaks, at)
        start = self._breaks[i - 1] + 1 if i > 0 else self.begin
        return start, self._breaks[i] if i < len(self._breaks) else self.stop

    def _window(self, begin: int, end: int) -> tuple[int, int]:
        """What is read for the first SQL word of the statement from ``begin`` to ``end``: the
        whole line of a text that is no record; in a record, the physical lines that the scope
        from ``begin`` to ``end`` covers (:meth:`scope`), so each line of a record is read as a
        line of its own is. A record of one line is read whole, as before."""
        if not self.record:
            return self.begin, self.stop
        first = self._line_of(begin)[0]
        last = self._line_of(max(begin, end - 1))[1]
        return max(self.begin, first), min(self.stop, last)

    def first_sql_word(self, begin: int | None = None, end: int | None = None) -> int:
        """Where the first SQL word (:data:`_SQL_WORD`) that is code stands in what is read for the
        statement from ``begin`` to ``end`` (:meth:`_window`; the whole line where neither is
        given); -1 where none does. Read once for each window."""
        window = (
            (self.begin, self.stop) if begin is None or end is None else self._window(begin, end)
        )
        if window not in self._line_sql:
            self._line_sql[window] = self._sql_word_in(*window)
        return self._line_sql[window]

    def _sql_word_in(self, at: int, stop: int) -> int:
        """Where the first SQL word that is code stands from ``at`` to ``stop``; -1 where none."""
        while (word := _SQL_WORD.search(self.text, at, stop)) is not None:
            region = self.region_at(word.start())
            if region is None:
                return word.start()
            at = region[1]
        return -1

    def _holds_prose_pair(self, begin: int, end: int) -> bool:
        """Whether what is read for the statement from ``begin`` to ``end`` (:meth:`_window`)
        writes a key=value as code (``max_tokens=4096``): prose, not a statement. Read once for
        each window."""
        window = self._window(begin, end)
        if window not in self._prose_pair:
            self._prose_pair[window] = any(
                self.region_at(m.start()) is None for m in _PROSE_PAIR.finditer(self.text, *window)
            )
        return self._prose_pair[window]

    def _begins_statement(self, start: int, line_end: int) -> bool:
        """Whether the line from ``start`` to ``line_end`` begins a statement: its first SQL word
        that is code is a word a statement begins with (:data:`_STATEMENT_VERB`), written first on
        the line or after a colon or a semicolon (``executing: UPDATE ...``, ``SELECT 1; ALTER
        ...``). A word of prose an SQL word spells (``login failed with password``, ``failed to
        update the token``) begins none."""
        first = self._sql_word_in(start, line_end)
        if first < 0 or not _STATEMENT_VERB.match(self.text, first):
            return False
        before = self.text[self._line_of(first)[0] : first].rstrip()
        return before == "" or before.endswith((":", ";"))

    def scope(self, at: int) -> tuple[int, int]:
        """What a credential word at ``at`` hides the literals and numbers of: in a kept
        statement, the statement it is in. In a record (a traceback, a multi-line log message or
        error), only the physical line that holds the word, within that statement, together with
        any statement or literal that line begins and that continues onto later lines (REQ-2087,
        amended 2026-12-17): the statement the word is in when its first SQL word stands on the
        line, and the literal (with each literal continued from it) the line writes last. A
        literal an earlier line opened that the word's line is inside is the line's own. A path
        or a name holding a credential word thus hides nothing on another line. A record of one
        line is its statement, as before. Read once for each line of each statement."""
        head, end = self.head(at), self.end(at)
        if not self.record:
            return head, end
        line_start, line_end = self._line_of(at)
        key = (head, line_start)
        if key not in self._scopes:
            region = self.region_at(line_start)
            if region is not None and region[0] in self.literal_at:
                line_start = region[0]
            start = max(head, line_start)
            stop = min(line_end, end)
            # Only the line the statement's head stands on begins it, and only a statement that
            # goes on past the line is read further: each statement is read for it once, so the
            # cost stays in proportion to the text.
            if stop < end and head >= key[1] and self._begins_statement(start, stop):
                stop = end
            i = bisect_left(self._literal_starts, line_end) - 1
            if stop < end and i >= 0 and self.parts.literals[i].start >= start:
                stop = max(stop, self._chain_end(i))
            self._scopes[key] = (start, min(stop, end))
        return self._scopes[key]

    def literals_from(self, begin: int, end: int) -> int | None:
        """Where the literals of the statement from ``begin`` to ``end`` that names a credential
        field are hidden from; None where none is. A kept statement, and a log line with no SQL
        word, hide every literal the statement writes (REQ-2087, amended 2026-12-16 after review
        16). In a log line the statement begins at the line's first SQL word (amended 2026-12-16
        after review 19), for its literals as for its numbers (:meth:`numbers`): prose before it
        is no statement, so a quoted name there stays (``sparql source 'graph' reads ... no
        credential: declare ...``), and a credential the prose writes is hidden by the prose
        readers (:func:`_prose_values`, the key-value rule)."""
        if not self.line:
            return begin
        first = self.first_sql_word(begin, end)
        if first < 0:
            return begin
        if first >= end:
            return None
        return max(begin, first)

    def numbers(
        self, begin: int, end: int, *, identifier: bool, call: bool = False
    ) -> list[tuple[int, int]]:
        """Each number written as code between ``begin`` and ``end``: a numeric literal, outside
        every literal, comment and quoted name (REQ-2087, amended 2026-12-16 after review 16:
        every literal of a statement naming a credential field is hidden, a number too). A kept
        statement is all statement: every number in it (amended 2026-12-16 after review 19). In a
        log line the statement begins at the line's first SQL word, once per line, so every
        statement after it hides its numbers and prose before it keeps them (``max_tokens=4096``);
        a line with no SQL word is a statement where it names a credential through an
        ``identifier`` (``sp_password NULL, 7, 'sa'``) and writes no prose key=value. A ``call``
        whose name holds a credential word is a statement from its name on whatever prose
        key=value the line writes and wherever its first SQL word stands (``request_id=7
        sp_password NULL, 7``, ``password_reset(7) then SELECT 1``; REQ-2087, amended 2026-12-16
        after review 20): ``begin`` is then where its name stands. A digit
        that ends a name (``password1``) or a parameter (``$1``) begins none. Called once per
        statement and read no further than the reading reached, so each part of the text is read
        once."""
        text = self.text
        found: list[tuple[int, int]] = []
        end = min(end, self.stop)
        at = begin
        prose = False  # a line with no SQL word, read as a statement
        if self.line and call:
            prose = True  # a number a hyphen joins to a word is still a word of prose
        elif self.line:
            first = self.first_sql_word(begin, end)
            if first < 0:
                if not identifier or self._holds_prose_pair(begin, end):
                    return found
                prose = True
            elif first >= end:
                return found
            else:
                at = max(at, first)
        i = bisect_right(self.starts, at)
        while at < end:
            gap_end = min(end, self.regions[i][0]) if i < len(self.regions) else end
            # A subscript's numbers are positions in the value it is written after, never a value
            # (``password[1]``, ``password[1:2]``).
            positions = [
                m.span()
                for m in _SUBSCRIPT.finditer(text, at, gap_end)
                if self._subscripts(m.start())
            ]
            found += [
                m.span()
                for m in _NUMBER_LITERAL.finditer(text, at, gap_end)
                # In such a line a number a hyphen joins to a word is part of a word of prose
                # (``the-servers-own-value-7f3a``), as a hyphenated word names no identifier.
                if not (prose and _hyphenated(text, m.start(), m.end()))
                and not any(start < m.start() < stop for start, stop in positions)
            ]
            if i >= len(self.regions):
                break
            at = max(at, self.regions[i][1])
            i += 1
        return found

    def _subscripts(self, at: int) -> bool:
        """Whether the ``[`` at ``at`` subscripts what is written before it (a name, a quoted name,
        a parenthesis or another subscript), not ARRAY's ``[``, which opens values."""
        before = _char_before(self.text, at)
        if before in ('"', ")", "]"):
            return True
        return (before.isalnum() or before in "_$") and self.word_before(at) != "array"

    @property
    def lists(self) -> _Lists:
        """The parenthesized lists of the statement, read once on first use (:class:`_Lists`)."""
        if self._lists is None:
            self._lists = _Lists.read(self)
        return self._lists

    def entry_of(self, first: int) -> tuple[int, int] | None:
        """The list ``(`` and the index of the entry the word at ``first`` begins: one an opening
        parenthesis or a comma of that list stands before. None where neither does."""
        text = self.text
        k = first
        while k > 0 and text[k - 1].isspace():
            k -= 1
        if k == 0 or text[k - 1] not in "(,":
            return None
        lists = self.lists
        opening = k - 1 if text[k - 1] == "(" else lists.enclosing.get(k - 1)
        if opening is None:
            return None
        if text[k - 1] == "(":
            return opening, 0
        return opening, bisect_right(lists.commas.get(opening, []), k - 1)

    def entry_at(self, opening: int, index: int) -> int | None:
        """Where the entry ``index`` of the list that opens at ``opening`` begins; None where the
        list has fewer entries."""
        commas = self.lists.commas.get(opening, [])
        if index > len(commas):
            return None
        return self.past_space(opening + 1 if index == 0 else commas[index - 1] + 1)

    def in_property_list(self, first: int) -> bool:
        """Whether the key at ``first`` begins an entry of an OPTIONS or WITH property list
        (``OPTIONS (password x)``, ``WITH ("connection-password" = x)``), or follows ALTER's SET
        or ADD there (``OPTIONS (SET password x)``)."""
        entry = self.entry_of(first)
        if entry is None:
            word = self.word_before(first)
            if word not in ("set", "add"):
                return False
            entry = self.entry_of(first - len(word) - _spaces_before(self.text, first))
            if entry is None:
                return False
        opening = entry[0]
        keyword = self.word_before(opening)
        if keyword not in ("options", "with"):
            return False
        # Only after the keyword in a DDL's or a command's option position: ``options(...)`` where
        # an expression stands is a call of a function so named, no property list (REQ-2087,
        # amended 2026-12-16 after review 16: only a quoted key inside a property list is kept).
        return not self._in_expression(opening - _spaces_before(self.text, opening) - len(keyword))

    def _in_expression(self, at: int) -> bool:
        """Whether the word at ``at`` stands where an expression does: after an operator, an
        opening parenthesis, a comma, a dot, or a word that an expression follows."""
        text = self.text
        while True:
            at -= _spaces_before(text, at)
            comment = self.comment_ending.get(at)
            if comment is None:
                break
            at = comment
        if at == 0:
            return False
        if text[at - 1] in _EXPRESSION_MARKS:
            return True
        return self.word_before(at) in _EXPRESSION_WORDS

    def opening_word(self, head: int) -> str:
        """The first bare word of the statement that begins at ``head``, in lower case; empty
        where a quoted name or no word begins it. Read once for each statement."""
        if head not in self._openings:
            word = _BARE_NAME.match(self.text, self.past_space(head))
            self._openings[head] = "" if word is None else word.group().lower()
        return self._openings[head]

    def region_at(self, at: int) -> tuple[int, int] | None:
        i = bisect_right(self.starts, at) - 1
        return self.regions[i] if i >= 0 and at < self.regions[i][1] else None

    def past_space(self, at: int) -> int:
        """Where the next word after ``at`` begins, white space and comments skipped."""
        text = self.text
        while True:
            while at < len(text) and text[at].isspace():
                at += 1
            end = self.comment_at.get(at)
            if end is None:
                return at
            at = end

    def word(self, at: int) -> re.Match[str] | None:
        """The bare word that begins at ``at``, white space and comments before it skipped."""
        return _BARE_NAME.match(self.text, self.past_space(at))

    def word_before(self, at: int) -> str:
        """The bare word that ends where white space before ``at`` begins, in lower case; empty
        if none ends there."""
        text = self.text
        while at > 0 and text[at - 1].isspace():
            at -= 1
        start = at
        while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_$"):
            start -= 1
        word = _BARE_NAME.fullmatch(text, start, at)
        return "" if word is None else word.group().lower()

    def head(self, at: int) -> int:
        return self.heads[bisect_right(self.heads, at) - 1]

    def end(self, at: int) -> int:
        """Where the statement ``at`` is in ends: its semicolon, or the end of the text."""
        i = bisect_right(self.heads, at)
        return self.heads[i] - 1 if i < len(self.heads) else len(self.text)

    def kind(self, at: int) -> tuple[str, frozenset[int]]:
        """The kind of the statement ``at`` is in: role (CREATE [OR REPLACE] or ALTER ROLE, USER
        or GROUP, a user mapping not), secret (DuckDB's CREATE SECRET), set_password (MySQL's SET
        PASSWORD), or other; and where its own words begin, which are no field: the name a role
        statement creates or alters, and CREATE SECRET's SECRET and the secret's name (a role named
        password is no PASSWORD keyword). A PL/pgSQL block's BEGIN before it is skipped."""
        head = self.head(at)
        if head not in self.kinds:
            words: list[str] = []
            starts: list[int] = []
            here = self.past_space(head)
            while len(words) < 8:
                name_end = self.name_at.get(here)
                if name_end is not None:
                    word, end = "", name_end  # a quoted name is no keyword
                else:
                    found = _BARE_NAME.match(self.text, here)
                    if found is None:
                        break
                    word, end = found.group().lower(), found.end()
                if words or word != "begin":
                    words.append(word)
                    starts.append(here)
                here = self.past_space(end)
            kind, own = _statement_kind(words)
            self.kinds[head] = (kind, frozenset(starts[i] for i in own if i < len(starts)))
        return self.kinds[head]

    def set_value(self, at: int) -> int:
        """Where the value of MySQL's ``SET PASSWORD [FOR user] = value`` that ``at`` is in begins,
        read once for the statement however many PASSWORD words it holds: -1 if it has none."""
        head = self.head(at)
        if head not in self.set_values:
            self.set_values[head] = _past_equals(self, head)
        return self.set_values[head]

    def chain(self, literal: _Literal) -> list[_Literal]:
        """``literal`` and each literal continued from it: two literals with only white space
        holding a line break between are one (Postgres); a dollar-quoted one is never continued."""
        text = self.text
        pieces = [literal]
        while text[literal.start] != "$":
            after = self.past_space(literal.end)
            following = self.literal_at.get(after)
            if (
                following is None
                or text[following.start] == "$"
                or _LINE_BREAK.search(text, literal.end, after) is None
            ):
                break
            pieces.append(following)
            literal = following
        return pieces

    def _chain_end(self, i: int) -> int:
        """Where the run of literals continued from literal ``i`` (:meth:`chain`) ends. Each run
        is walked once, every literal of it then answered at once, so a run of many continued
        lines costs no more than its literals."""
        if i not in self._chain_ends:
            pieces = self.chain(self.parts.literals[i])
            for piece in pieces:
                self._chain_ends[bisect_left(self._literal_starts, piece.start)] = pieces[-1].end
        return self._chain_ends[i]

    def unclosed(self, at: int) -> bool:
        """Whether a literal or a quoted name that never closes begins at ``at``, in a reading
        that hides everything after one (the Postgres reading; the MySQL reading only adds what it
        reads closed)."""
        open_from = self.parts.open_from
        return (
            self.hides_unclosed
            and open_from is not None
            and at <= open_from
            and _LITERAL_PREFIX.fullmatch(self.text, at, open_from) is not None
        )


def _spaces_before(text: str, at: int) -> int:
    """How many white space characters stand right before ``at``."""
    k = at
    while k > 0 and text[k - 1].isspace():
        k -= 1
    return at - k


_LIST_MARK = re.compile(r"[(),]")


class _Lists(NamedTuple):
    """The parentheses and commas a statement writes as code, read in one scan: where each ``(``
    closes, which ``(`` each ``)`` closes, the ``(`` each comma and each ``(`` stands inside (a
    ``(`` inside itself), and the commas of each list at its own depth."""

    closing: dict[int, int]
    opening: dict[int, int]
    enclosing: dict[int, int]
    commas: dict[int, list[int]]

    @classmethod
    def read(cls, sql: _Statements) -> _Lists:
        closing: dict[int, int] = {}
        opening: dict[int, int] = {}
        enclosing: dict[int, int] = {}
        commas: dict[int, list[int]] = {}
        stack: list[int] = []
        for mark in _LIST_MARK.finditer(sql.text, sql.begin, sql.stop):
            at = mark.start()
            if sql.region_at(at) is not None:
                continue
            char = mark.group()
            if char == "(":
                enclosing[at] = at
                stack.append(at)
            elif char == ",":
                if stack:
                    enclosing[at] = stack[-1]
                    commas.setdefault(stack[-1], []).append(at)
            elif stack:
                start = stack.pop()
                closing[start] = at
                opening[at] = start
        return cls(closing, opening, enclosing, commas)


def _past_if_exists(words: list[str], at: int) -> int:
    for clause in (["if", "exists"], ["if", "not", "exists"]):
        if words[at : at + len(clause)] == clause:
            return at + len(clause)
    return at


def _statement_kind(words: list[str]) -> tuple[str, tuple[int, ...]]:
    """The kind of a statement whose first words are ``words``, and which of them are its own
    (:meth:`_Statements.kind`)."""
    if len(words) >= 2 and words[0] in ("alter", "create"):
        i = 3 if words[0] == "create" and words[1:3] == ["or", "replace"] else 1
        if words[i : i + 1] in (["role"], ["user"], ["group"]) and words[i + 1 : i + 2] != [
            "mapping"
        ]:
            return "role", (_past_if_exists(words, i + 1),)
        if words[0] == "create":
            for i, word in enumerate(words[1:], 1):
                if word == "secret":
                    return "secret", (i, _past_if_exists(words, i + 1))
                if word not in ("or", "replace", "persistent", "temporary"):
                    break
    if words[:1] == ["do"]:
        return "do", ()
    if words[:2] == ["set", "password"]:
        return "set_password", ()
    if words[:1] == ["set"]:
        return "set", ()
    return "other", ()


def _values(pieces: list[_Literal]) -> list[tuple[int, int]]:
    return [(piece.opened, piece.closed) for piece in pieces if piece.opened < piece.closed]


#: The last word of a dotted name's part that says the part holds a credential (Trino's
#: ``iceberg.rest-catalog.oauth2.credential``), and the words before ``key`` that do
#: (``bigquery.credentials-key``, ``hive.gcs.json-key``).
_CREDENTIAL_WORDS = frozenset(
    {"credential", "credentials", "secret", "password", "passwd", "passphrase", "token"}
)
_KEY_KINDS = frozenset(
    {"json", "credential", "credentials", "private", "secret", "api", "account", "access",
     "master", "signing"}
)  # fmt: skip
_WORD_PARTS = re.compile(r"[-_]")


def _names_credential(name: str) -> bool:
    """Whether a field, a setting or a property named ``name`` holds a credential: its name read as
    :func:`credential_positions.names_a_credential` reads one, or any dotted part of it so read
    (Hadoop's ``fs.azure.account.key.<account>.dfs.core.windows.net``, REQ-2087 amended
    2026-12-15), or a part whose last word names one (Trino's ``bigquery.credentials-key``)."""
    if credential_positions.names_a_credential(name):
        return True
    parts = name.split(".")
    for i, part in enumerate(parts):
        if credential_positions.names_a_credential(part) or (
            i and credential_positions.names_a_credential(f"{parts[i - 1]}.{part}")
        ):
            return True
        words = _WORD_PARTS.split(part)
        if words[-1] in _CREDENTIAL_WORDS or (
            words[-1] == "key" and len(words) > 1 and words[-2] in _KEY_KINDS
        ):
            return True
    return False


def _unicode_escaped(text: str, escape: str = "\\") -> str:
    """``text`` with the escapes of a U& literal or name read, ``escape`` its escape character
    (a backslash unless UESCAPE names another): ``\\0077``, ``\\+000077``, and the escape character
    written twice for itself."""
    mark = re.escape(escape)
    pattern = re.compile(rf"{mark}(?:{mark}|([0-9A-Fa-f]{{4}})|\+([0-9A-Fa-f]{{6}}))")

    def read(match: re.Match[str]) -> str:
        code = match.group(1) or match.group(2)
        if code is None:
            return escape
        value = int(code, 16)
        return chr(value) if value <= 0x10FFFF else match.group()

    return pattern.sub(read, text)


#: What a U& name or literal may name its own escape character with: ``UESCAPE '!'``.
_UESCAPE = re.compile(r"(?i)uescape\s*+'([^'\s0-9A-Fa-f+\"])'")


def _name_read(sql: _Statements, start: int, end: int) -> tuple[str, int]:
    """The quoted name written from ``start`` to ``end`` as the dialect reads it, in lower case:
    doubled quotes as one, and a U& name's escapes read with the escape character its UESCAPE
    names; and where the name, its UESCAPE included, ends."""
    text = sql.text
    quote = text[start]
    name = text[start + 1 : end - 1].replace(quote * 2, quote)
    if text[max(0, start - 2) : start].lower() == "u&":
        escape = _UESCAPE.match(text, sql.past_space(end))
        if escape is None:
            name = _unicode_escaped(name)
        else:
            name, end = _unicode_escaped(name, escape.group(1)), escape.end()
    return name.lower(), end


def _dotted_before(text: str, at: int, begin: int) -> int:
    """Where the dotted name whose part begins at ``at`` begins: ``spark.hadoop.`` before
    ``fs.s3a.secret.key`` is part of its name."""
    start = at
    while start - 1 > begin and text[start - 1] == ".":
        k = start - 1
        while k > begin and (text[k - 1].isalnum() or text[k - 1] in "_$"):
            k -= 1
        if k == start - 1 or not (text[k].isalpha() or text[k] == "_"):
            break
        start = k
    return start


#: A credential word anywhere in a name or a literal, in any case or spelling (REQ-2087, amended
#: 2026-12-16 after review 16): ``password_hash``, ``password1``, ``passwords``, ``userpass``,
#: ``dbPass``, ``pw_hash``, ``"api key"``, a literal ``'password'``, ``'API Key'`` or
#: ``'... password = %L'``. ``pass`` and ``pw``
#: count where no letter follows (``passenger``, ``passing`` and ``bypassrls`` are none). What says
#: of itself that it is no value is matched whole and names nothing: a marker a rule has already
#: written (``[REDACTED:credential_field]``), so redacting twice changes nothing, and a reference
#: to a value (``${secret:NAME}``), which names a vault's entry, not a field.
_CREDENTIAL_WORD = re.compile(
    r"(?P<marker>\[REDACTED(?::[^\]\n]*)?\]|\$\{(?:secret|env|user):[\w.\-]{1,128}\})"
    r"|(?i:passw|passphrase|pass(?![a-z])|pwd|(?<![a-z])pw(?![a-z])|secret|token"
    r"|(?:api|access|private|account|master|signing)[_.\- ]?key|credential)"
)
#: A count of model tokens: a number (``900``, ``1,000``), then at most one word saying which
#: tokens it counts, then ``token`` or ``tokens`` (``900 tokens``, ``512 output tokens``).
_COUNTED_TOKENS = re.compile(
    r"(?i)(?<![\w$.,])\d[\d,.]*+[ \t]++(?:(?:input|output|prompt|completion|total|cached"
    r"|reasoning)[ \t]++)?tokens?(?![\w$])"
)


def _counts_tokens(text: str, start: int, end: int) -> bool:
    """Whether the bare word from ``start`` to ``end`` is ``token`` or ``tokens`` counting model
    tokens (:data:`_COUNTED_TOKENS`): no credential's name, so it names no credential field and no
    value follows it (REQ-2087, amended 2026-12-17: ``role analyst spent 900 tokens`` and ``held a
    call to 512 output tokens`` are shown whole). Reads only the two words before it."""
    if text[start:end].lower() not in ("token", "tokens"):
        return False
    # The number and its one word stand within the 64 characters before: no count is longer.
    window = max(0, start - 64)
    return any(m.end() == end for m in _COUNTED_TOKENS.finditer(text, window, end))


#: A URL path, written at the start of a word (after a space, a quote or a parenthesis): ``/`` then
#: what runs to a space, a quote, the query or the fragment, after a scheme and authority or not
#: (``/admin/orgs/e2e/secrets``, ``https://host/secrets``). Group ``path`` is the path.
_URL_PATH = re.compile(
    r"(?i)(?<![^\s\"'`(])(?:[a-z][a-z0-9+.\-]*+://[^/\s\"'`?#]*+)?(?P<path>/[^\s\"'`?#]*+)"
)
#: A segment of a URL path: what lies between two of its slashes.
_PATH_SEGMENT = re.compile(r"[^/]++")


@lru_cache(maxsize=8)
def _url_path_segments(this: _ThisText) -> tuple[list[int], list[int]]:
    """Where each segment of each URL path of the text begins, and where it ends, in order; a
    segment holding ``=`` is left out. Read once for a text, in one pass."""
    text = this.text
    starts: list[int] = []
    ends: list[int] = []
    for path in _URL_PATH.finditer(text):
        for segment in _PATH_SEGMENT.finditer(text, path.start("path"), path.end("path")):
            if "=" not in segment.group():
                starts.append(segment.start())
                ends.append(segment.end())
    return starts, ends


def _in_url_path(text: str, start: int, end: int) -> bool:
    """Whether the word from ``start`` to ``end`` lies in a segment of a URL path
    (:data:`_URL_PATH`; ``GET /admin/orgs/e2e/secrets HTTP/1.1``). Such a segment names a resource,
    not a credential's field, so no value follows it (REQ-2087; a uvicorn access line's client
    address, HTTP version and status are shown whole). A query string's key (``?token=x``) and a
    segment holding ``=`` are no such segment: each is still read."""
    starts, ends = _url_path_segments(_ThisText(text))
    i = bisect_right(starts, start) - 1
    return i >= 0 and end <= ends[i]


def _credential_word_statements(
    sql: _Statements, keys: set[int], named: set[int]
) -> list[tuple[int, int]]:
    """Every literal of each statement that names a credential field: one where a credential word
    (:data:`_CREDENTIAL_WORD`) is written in a name or a literal, bare or quoted, a comment aside
    (REQ-2087, amended 2026-12-16 after review 16); an option's key written as a string stays. A
    literal is read as the dialect reads it: a word spelled with an E literal's, a U& literal's or
    MySQL's escapes counts (``E'p\\x61ssword'``, ``U&'p\\0061ssword'``, MySQL's
    ``'p\\assword'``). A dollar-quoted literal is a literal like any other, a body the server runs
    among them, which is also read as SQL of its own; a DO block's or EXECUTE's body written as a
    plain or E string is read only as SQL of its own. Each statement is read from its head once,
    and the search goes on past its end: linear. In a log line with no SQL word, a statement's
    numbers are hidden only where an identifier names the credential (:meth:`_Statements.numbers`),
    so its words are read on to the first identifier that does: at most twice for each statement."""
    text = sql.text
    found: list[tuple[int, int]] = []
    numbered: dict[int, bool] = {}  # each statement's numbers read: whether through an identifier
    called: set[int] = set()  # each statement of a log line whose numbers a call's name hid

    # Whether a statement's numbers depend on what names its credential: in a log line with no SQL
    # word only.
    def name(at: int, identifier: bool) -> int:
        """The statement ``at`` is in names a credential field, through an ``identifier`` or
        not; where what it hides ends (:meth:`_Statements.scope`: in a record, the word's line)."""
        head, end = sql.scope(at)
        if head not in named:
            named.add(head)
            begin = sql.literals_from(head, end)
            if begin is not None:
                found.extend(span for span in sql.hide_literals(begin, end) if span[0] not in keys)
        if numbered.get(head) in (None, False) and (identifier or head not in numbered):
            numbered[head] = identifier
            found.extend(sql.numbers(head, end, identifier=identifier))
        return end

    at = sql.begin
    while (word := _CREDENTIAL_WORD.search(text, at, sql.stop)) is not None:
        at = word.end()
        if word["marker"] is not None or _in_url_path(text, word.start(), word.end()):
            continue
        region = sql.region_at(word.start())
        if region is not None:
            if region[0] in sql.comment_at:
                at = max(at, region[1])
                continue
            literal = sql.literal_at.get(region[0])
            if literal is not None and _is_body(sql, literal):
                at = max(at, region[1])
                continue
        if region is None and _counts_tokens(text, *_name_around(sql, word.start(), word.end())):
            continue
        identifier = region is None or region[0] in sql.name_at
        if region is None:
            identifier = not _hyphenated(text, word.start(), word.end())
        end = name(word.start(), identifier)
        by_identifier = sql.line and sql.first_sql_word(*sql.scope(word.start())) < 0
        if sql.line and (region is None or region[0] in sql.name_at):
            # A log line's statement may hold a call further on whose name holds a credential word,
            # bare or quoted (``token=x sp_password NULL, 7``, ``"sp_password" NULL, 7``): read on
            # name by name, each once.
            if region is None:
                start, at = _name_around(sql, word.start(), word.end())
            else:
                start, at = region[0], max(at, region[1])
            call = _call_name(sql, start, at, quoted=region is not None) if identifier else None
            if call is not None and sql.scope(call)[0] not in called:
                called.add(sql.scope(call)[0])
                # A call named for a credential is a statement wherever it stands, its literals
                # hidden from its name on as its numbers are (REQ-2087, amended after review 20).
                # In a record its arguments may begin on a later line (``sp_password\n NULL,
                # 7``): it is hidden to the end of the line its first argument is written on
                # (amended 2026-12-17).
                argument = sql.past_space(at)
                call_end = end if argument >= sql.stop else max(end, sql.scope(argument)[1])
                found.extend(sql.numbers(call, call_end, identifier=True, call=True))
                found.extend(
                    span for span in sql.hide_literals(call, call_end) if span[0] not in keys
                )
            continue
        if identifier or not by_identifier:
            at = max(at, end + 1)
        elif region is not None:
            at = max(at, region[1])
    for literal in sql.parts.literals:  # a word spelled with a dialect's escapes
        if (
            literal.end <= sql.stop
            and sql.scope(literal.start)[0] not in named
            and literal.opened not in keys
            and not _is_body(sql, literal)
            and (value := _escapes_read(sql, literal)) is not None
            and any(word["marker"] is None for word in _CREDENTIAL_WORD.finditer(value))
        ):
            name(literal.start, False)
    # A run of continued literals is one string (``'tok'\n'en'``), read joined as the held-value
    # reader reads it (REQ-2087, amended 2026-12-16 after review 20). Each literal is read in one
    # run only, so the cost stays in proportion to the statement.
    continued: set[int] = set()
    for literal in sql.parts.literals if _JOINED_STRINGS.search(text, sql.begin, sql.stop) else ():
        if literal.start in continued or literal.end > sql.stop or text[literal.start] == "$":
            continue
        group = sql.chain(literal)
        continued.update(piece.start for piece in group[1:])
        if (
            len(group) > 1
            and sql.scope(literal.start)[0] not in named
            and literal.opened not in keys
            and not any(_is_body(sql, piece) for piece in group)
            and any(
                word["marker"] is None
                for word in _CREDENTIAL_WORD.finditer(
                    "".join(_string_of(sql, piece)[0] for piece in group)
                )
            )
        ):
            name(literal.start, False)
    for start, end in sql.parts.names:  # a U& name may spell a credential word with escapes
        if end <= sql.stop and text[max(0, start - 2) : start].lower() == "u&":
            if numbered.get(sql.scope(start)[0]) is not True and any(
                word["marker"] is None
                for word in _CREDENTIAL_WORD.finditer(_name_read(sql, start, end)[0])
            ):
                name(start, True)
    return found


#: What, written first after a name, continues or ends an expression, so the name names no call: an
#: operator or a mark of punctuation. A sign or a dot before a digit begins a number, and a colon
#: before a name or a number a parameter (``:old``, ``:1``), so neither is one.
_NO_CALL_MARK = re.compile(r"[-+](?![\d.])|\.(?!\d)|:(?![\w$])|[=<>!*/|&^%~,;)\]}]")
#: The words an argument may be written as: NULL and DEFAULT. Any other word after a name is a
#: keyword that goes on with an expression or a word of prose (``token refreshed``), unless it is
#: written against a quote, as a literal's prefix (``N'x'``, ``E'x'``, ``X'ab'``, ``_utf8'x'``).
_ARGUMENT_WORDS = frozenset({"null", "default"})


def _name_around(sql: _Statements, start: int, end: int) -> tuple[int, int]:
    """Where the bare, possibly dotted, name holding the word from ``start`` to ``end`` begins and
    ends. Reads only that name."""
    text = sql.text
    while start > sql.begin and (text[start - 1].isalnum() or text[start - 1] in "_$."):
        start -= 1
    while end < sql.stop and (text[end].isalnum() or text[end] in "_$."):
        end += 1
    return start, end


def _call_name(sql: _Statements, start: int, end: int, *, quoted: bool = False) -> int | None:
    """``start`` where the name from ``start`` to ``end``, which holds a credential word, names a
    call; None where it names none (REQ-2087, amended 2026-12-16 after reviews 20 and 21). The
    name is bare, bracketed (``[sp_password]``) or ``quoted`` (``"sp_password"``); a bare one is
    no word of prose a hyphen joins (``personal-token``) and no key of a prose key=value
    (``max_tokens=4096``). It names a call where what is written first after it, past any space,
    line break and comment, begins an argument: anything but an operator or a mark of punctuation
    (:data:`_NO_CALL_MARK`) and a word, NULL and DEFAULT aside (:data:`_ARGUMENT_WORDS`), so a
    literal in any dialect's form, a number, a parameter (``$1``, ``:old``, ``?``, ``@v``) or an
    opening parenthesis. Reads only the space and comments that follow the name, which follow no
    other name: linear."""
    text = sql.text
    if not quoted:
        if _hyphenated(text, start, end) or not (text[start].isalpha() or text[start] == "_"):
            return None
        if text[start - 1 : start] == "[" and text[end : end + 1] == "]":
            end += 1  # T-SQL's bracketed name
    after = end
    while after < sql.stop:
        if text[after].isspace():
            after += 1
        elif after in sql.comment_at:
            after = sql.comment_at[after]
        else:
            break
    if after >= sql.stop or _NO_CALL_MARK.match(text, after) is not None:
        return None
    word = _BARE_NAME.match(text, after)
    if (
        word is not None
        and word.group().lower() not in _ARGUMENT_WORDS
        and text[word.end() : word.end() + 1] != "'"
        and text[word.end() : word.end() + 2] != "&'"
    ):
        return None
    return start


def _hyphenated(text: str, start: int, end: int) -> bool:
    """Whether the bare word or number from ``start`` to ``end`` is part of a word joined by a
    hyphen (``personal-token-99``): a word of prose, no identifier. Reads only the word around
    it."""
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_$"):
        start -= 1
    while end < len(text) and (text[end].isalnum() or text[end] in "_$"):
        end += 1
    # The hyphen joins two words: a sign before a number (``-5``) joins none.
    return (text[start - 1 : start] == "-" and text[start - 2 : start - 1].isalnum()) or (
        text[end : end + 1] == "-" and text[end + 1 : end + 2].isalnum()
    )


def _key_literal(sql: _Statements, literal: _Literal) -> bool:
    """Whether ``literal`` is an option's key written as a string (Spark's ``OPTIONS ('password'
    'x')``): it begins an entry of an OPTIONS or WITH property list and a value or ``=`` (no other
    comparison) follows it. Only there is a quoted key a key; a literal elsewhere, value first in
    a comparison or a row (``WHERE ('x' = password)``, ``VALUES ('bob', 'x' '')``), is a value
    (REQ-2087, amended 2026-12-16 after review 16)."""
    text = sql.text
    if text[literal.start] != "'" or literal.closed - literal.opened > 64:
        return False
    before = literal.start
    while before > 0 and text[before - 1].isspace():
        before -= 1
    if before == 0 or text[before - 1] not in "(,":
        return False
    after = sql.past_space(literal.end)
    if not (
        after in sql.literal_at or (text.startswith("=", after) and _is_assignment(text, after))
    ):
        return False
    return sql.in_property_list(literal.start)


#: A literal's whole text that is one identifier-shaped word (``secret``, ``password_hash``).
_IDENTIFIER_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*+")


def _names_field(sql: _Statements, literal: _Literal) -> bool:
    """Whether ``literal`` names a credential field: its whole text is one identifier-shaped word
    holding a credential word (``'secret'`` in ``[V003] Column 'secret' is not visible to this
    role``). It names the field and stays shown, as an identifier does; every other literal of its
    statement or line is still hidden (REQ-2087, amended 2026-12-21)."""
    value = sql.text[literal.opened : literal.closed]
    return (
        literal.closed - literal.opened <= 128
        and _IDENTIFIER_WORD.fullmatch(value) is not None
        and any(word["marker"] is None for word in _CREDENTIAL_WORD.finditer(value))
    )


def _is_assignment(text: str, at: int) -> bool:
    """Whether the ``=`` at ``at`` stands alone, no part of ``==``, ``=>`` or ``=<``."""
    return not text.startswith(("==", "=>", "=<"), at)


#: An escape a plain or E literal's value is read with when it is read as SQL: a doubled quote,
#: and in an E literal a backslash before a quote or a backslash.
_DOUBLED_QUOTE = re.compile(r"''")
_E_QUOTE = re.compile(r"''|\\['\\]")


def _literal_body(text: str, literal: _Literal) -> tuple[str, list[int]]:
    """The value of ``literal`` (a plain or E string) as Postgres reads it, and where each of its
    characters is written in ``text``; one more entry, the literal's close, for its end."""
    pattern = _E_QUOTE if text[literal.start] in "Ee" else _DOUBLED_QUOTE
    chars: list[str] = []
    origin: list[int] = []
    at = literal.opened
    for escape in pattern.finditer(text, literal.opened, literal.closed):
        chars += [text[at : escape.start()], escape.group()[-1]]
        origin += range(at, escape.start() + 1)
        at = escape.end()
    chars.append(text[at : literal.closed])
    origin += range(at, literal.closed + 1)
    return "".join(chars), origin


#: A backslash escape of an E literal (Postgres): ``\\x61``, ``\\141``, ``\\u0061``,
#: ``\\U00000061``, or any character after a backslash.
_E_ESCAPE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|([0-7]{1,3})|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|(.))", re.DOTALL
)
#: A backslash escape of a MySQL string: the character after the backslash.
_MYSQL_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
#: The escapes a backslash before a letter writes for another character; any other character after
#: a backslash is itself (MySQL keeps the backslash before ``%`` and ``_``).
_E_LETTERS = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_MYSQL_LETTERS = {
    "b": "\b", "n": "\n", "r": "\r", "t": "\t", "0": "\0", "Z": "\x1a", "%": "\\%", "_": "\\_"
}  # fmt: skip


def _e_char(match: re.Match[str]) -> str:
    code = match.group(1) or match.group(3) or match.group(4)
    if code is not None or match.group(2) is not None:
        value = int(code, 16) if code is not None else int(match.group(2), 8) & 0xFF
        return chr(value) if value <= 0x10FFFF else match.group()
    return _E_LETTERS.get(match.group(5), match.group(5))


def _escapes_read(sql: _Statements, literal: _Literal) -> str | None:
    """The value of ``literal`` as the dialect reads it where its escapes make it other than as
    written: an E literal's backslash escapes (Postgres), a U& literal's (with the escape
    character its UESCAPE names), and a backslash in a string MySQL reads. None where the literal
    writes none of these."""
    text = sql.text
    first = text[literal.start]
    if first == "$":
        return None
    body = text[literal.opened : literal.closed]
    if first in "Uu":
        return _string_of(sql, literal)[0]
    if "\\" not in body:
        return None
    if first in "Ee" and not sql.mysql:
        return _E_ESCAPE.sub(_e_char, body.replace("''", "'"))
    if sql.mysql:
        return _MYSQL_ESCAPE.sub(lambda m: _MYSQL_LETTERS.get(m.group(1), m.group(1)), body)
    return None


def _is_body(sql: _Statements, literal: _Literal) -> bool:
    """Whether ``literal`` holds SQL the server runs: a DO block's body written as a plain or E
    string, or the string PL/pgSQL's EXECUTE runs (REQ-2087, amended 2026-12-15)."""
    if sql.text[literal.start] not in "'Ee":
        return False
    return sql.kind(literal.start)[0] == "do" or sql.word_before(literal.start) == "execute"


def _sql_credential_positions(
    text: str,
    parts: _Parts,
    depth: int = 0,
    begin: int = 0,
    *,
    unclosed: bool = True,
    mysql: bool = False,
    line: bool = False,
    record: bool = False,
) -> list[tuple[int, int]]:
    """Where a credential stands in the SQL statement ``text`` (read into ``parts``), whether or not
    anything held is written there (REQ-2087, amended 2026-12-15):

    - in a statement that names a credential field anywhere (a column, an option key, a setting or
      a variable), every literal it writes, whatever form the comparison, list, row, call, cast or
      expression takes, on either side (amended 2026-12-16; supersedes the per-form comparison
      list); an option's key written as a string stays;
    - after PASSWORD, sslpassword or a quoted name of either, and after a credential's field name
      and ``=`` (or another join), the value of the literal that follows in any form Postgres reads
      (plain, ``E``, ``U&``, dollar-quoted), with each literal continued from it after a line break,
      whatever the value (amended 2026-12-15: a three-character password is still one), or the
      quoted name there in every statement kind (not the first part of a qualified name), or,
      after a join, an unquoted value that begins with a digit (SQL Server's ``0x... HASHED``);
      after a join the value may be wrapped in parentheses or a cast (``= ('x')``,
      ``= CAST('x' AS text)``), and each literal concatenated to it (``'a' || 'b'``) is part of
      it; a literal never closed there hides everything after it, in every statement kind;
    - in an OPTIONS list, the literal after any key that names a credential (``api_key``,
      ``token``, ``client_secret``, quoted or not);
    - in Postgres's SET, the value after ``=`` or TO of a setting that names a credential,
      quoted or bare, its dotted name read whole (``spark.hadoop.fs.s3a.secret.key``);
    - in a role statement (CREATE [OR REPLACE] or ALTER ROLE, USER or GROUP), the password
      whatever its value looks like: the literal or quoted name after PASSWORD, or the bare word
      there, after a join or not and whatever its length (NULL and MySQL's password options
      aside); where that word is broken by a parenthesis,
      everything after PASSWORD to the statement's end, and where the literal never closes,
      everything after PASSWORD. The name the statement creates or alters is
      no keyword, though it be password;
    - in DuckDB's CREATE SECRET, the value after any key that names a credential, in any case:
      a literal, a quoted name or a bare word, each read as its text;
    - Oracle's and MySQL's IDENTIFIED BY [VALUES] (and IDENTIFIED WITH plugin BY or AS) value,
      a literal, a quoted name or a bare word, MySQL's SET PASSWORD [FOR user] = value, a
      literal read with MySQL's backslash escapes, and the current password a REPLACE after
      either names; a character set introducer before it (``_utf8mb4'x'``) is skipped, and each
      literal written next to it is part of it, as MySQL joins them;
    - all of these inside a dollar-quoted body (a DO block, a function's body), and in the SQL a
      log line carries after its own words: ALTER and CREATE begin a statement wherever they
      are code.

    White space and comments of any length may stand between. A word inside a literal, a comment or
    a quoted name is none, nor one past where the statement stops being SQL the dialect reads. Each
    part of the text is read a bounded number of times, so the cost is in proportion to its
    length."""
    sql = _Statements(text, parts, begin, unclosed=unclosed, mysql=mysql, line=line, record=record)
    found: list[tuple[int, int]] = []
    # Each: where the word begins and ends, the word, where its dotted name begins, the whole name
    # as read, and whether it is written bare.
    triggers = [
        (m.start(), m.end(), m.group().lower(), first, text[first : m.end()].lower(), True)
        for m in _TRIGGER.finditer(text, begin, sql.stop)
        for first in (_dotted_before(text, m.start(), begin),)
        if not _counts_tokens(text, m.start(), m.end())
    ]
    for start, end in parts.names:
        if end <= sql.stop:
            name, read_end = _name_read(sql, start, end)
            first = start - 2 if text[max(0, start - 2) : start].lower() == "u&" else start
            triggers.append((start, read_end, name, first, name, False))
    for literal in parts.literals:
        if literal.end <= sql.stop and _key_literal(sql, literal):
            name = text[literal.opened : literal.closed].replace("''", "'").lower()
            triggers.append((literal.start, literal.end, name, literal.start, name, False))
    triggers.sort()
    read_to = 0  # a word inside a value already read is part of that value
    named: set[int] = set()  # the statements that name a credential field, read once each
    # An option's key written as a string, and a literal that only names a credential field, name
    # the field and stay shown (REQ-2087, amended 2026-12-16 and 2026-12-21).
    keys = {
        literal.opened
        for literal in parts.literals
        if _key_literal(sql, literal) or _names_field(sql, literal)
    }
    found += _credential_word_statements(sql, keys, named)
    for start, end, name, first, whole, bare in triggers:
        if start < read_to or (bare and sql.region_at(start) is not None):
            continue
        if name == "identified" and bare:
            read_to = _identified(sql, end, found)
            continue
        kind, own = sql.kind(start)
        # Postgres's SET, and the SET of ALTER ROLE, DATABASE or SYSTEM, take ``name TO value``.
        # UPDATE's SET assigns a column from an expression: a bare word there is a column or a
        # function the statement reads, as in its WHERE clause (REQ-2087, the valid PostgreSQL
        # reading).
        setting = kind == "set" or (
            sql.word_before(first) == "set"
            and sql.opening_word(sql.head(first)) not in _ASSIGNS_COLUMNS
        )
        # A setting holds a credential where any word of its name names one
        # (``ssl_passphrase_command``).
        if not (_names_credential(whole) or (setting and _words_name_credential(whole))):
            continue
        if start in own or first in own:
            continue
        # A statement that names a credential field anywhere hides every literal it writes,
        # whatever form the comparison, list, row, call, cast or expression takes, on either side
        # (REQ-2087, amended 2026-12-16; supersedes the per-form comparison list). An option's key
        # written as a string names the field and stays. Each statement is read once.
        head, statement_end = sql.scope(start)
        if head not in named:
            named.add(head)
            hidden_from = sql.literals_from(head, statement_end)
            if hidden_from is not None:
                found += [
                    span
                    for span in sql.hide_literals(hidden_from, statement_end)
                    if span[0] not in keys
                ]
        # A double-quoted value compared value first (``"x" = password``): the one exception to
        # the PostgreSQL reading (REQ-2087, amended 2026-12-15).
        before = _quoted_before(sql, first)
        if before is not None:
            found.append(before)
        is_password = name in _PASSWORD_KEYS
        at = sql.past_space(end)
        declared = bare and (text[first - 1 : first] == "@" or _declares(sql, first, depth))
        if declared:
            # T-SQL's DECLARE @password nvarchar(50) = ..., PL/pgSQL's DECLARE password text := ...
            at = _past_declared_type(sql, at)
        join: re.Match[str] | None = _JOIN.match(text, at)
        if join is None and declared:
            join = _DEFAULT.match(text, at)  # PL/pgSQL's password text DEFAULT 'x'
        if join is None and not setting:
            # ``(password) = 'x'``, ``password::text = 'x'``, ``password COLLATE "C" = 'x'``
            past = _past_field(sql, at, first)
            join = _JOIN.match(text, past) if past != at else None
            if join is not None:
                at = past
            elif sql.word_before(first) == "case":  # CASE password WHEN 'x' THEN ...
                when = sql.word(at)
                join = when if when is not None and when.group().lower() == "when" else None
        if join is None and setting:
            to = _BARE_NAME.match(text, at)  # SET name TO value
            join = to if to is not None and to.group().lower() == "to" else None
        # An OPTIONS or WITH property list takes a key's value bare too: ``OPTIONS (password x)``,
        # ``WITH ("connection-password" = x)`` (REQ-2087, amended 2026-12-15).
        option = None
        if kind == "set_password" and is_password:
            at = sql.set_value(start)
            if at < 0:
                continue
        elif join is not None:
            at = sql.past_space(join.end())
            if kind == "set_password":
                at = _unwrapped(sql, at)
        elif not (is_password or kind == "secret") and (
            kind == "set" or (at not in sql.literal_at and not sql.unclosed(at))
        ):
            # Any other key that names a credential takes a value with nothing between only in
            # an OPTIONS list (a wrapper's api_key, token or client_secret; ALTER SERVER's
            # ``OPTIONS (SET api_key 'x')``).
            option = sql.in_property_list(first)
            if not option:
                continue
        mysql = kind == "set_password"
        # After a join the value may be wrapped: ``= ('x')``, ``= CAST('x' AS text)``,
        # ``= ANY (ARRAY['x'])``; DuckDB's SECRET ('x') too.
        joined = join is not None and not mysql
        inside = _inside(sql, at) if joined or kind == "secret" else _Inside(at, False, None)
        inner = inside.at
        listing = inside.listing
        if join is not None and join.group().lower().split()[-1] == "in":
            listing = at if text.startswith("(", at) else None
        # A double-quoted value is a string where a credential stands, in every statement kind:
        # MySQL reads "..." as one, DuckDB's CREATE SECRET an option written as a name, and a
        # name there would be read as the credential (REQ-2087, amended 2026-12-15), in a
        # parenthesis too (``= (("x"))``, IN's ``("x")``); inside a cast it is a column's name
        # (amended 2026-12-15, the one exception to the PostgreSQL reading).
        value = _value(
            sql,
            inner,
            names=not inside.cast,
            bare=kind == "secret" or setting or (mysql and is_password),
            mysql=mysql,
            qualified=kind in ("other", "set") or setting,
            adjacent=join is not None,
        )
        if value is None and kind == "role" and is_password and bare:
            # A role statement's password whatever the value looks like, after a join or not
            # (Snowflake's and Redshift's PASSWORD = value), its length whatever it is.
            broken = _bare_password(sql, at)
            value = None if broken is None else ([broken], broken[1])
        if value is None and join is not None:
            number = _NUMBER_VALUE.match(text, at)
            value = None if number is None else ([number.span()], number.end())
        if value is None and (option or (option is None and sql.in_property_list(first))):
            value = _option_value(sql, inner)
        if value is not None:
            if not mysql:  # ``= 'a' || 'b'``, DuckDB's ``SECRET 'a' || 'b'``
                value = _concatenated(sql, value)
            if listing is not None:  # IN's list, ANY's array
                value = _listed(sql, value, listing)
            elif join is not None:  # BETWEEN's second bound, CASE's WHEN
                value = _more_values(sql, value, join.group().lower())
            read_to = _with_replaced(sql, value, found)
    for literal in parts.literals:
        dollar = text[literal.start] == "$"
        if not (dollar or _is_body(sql, literal)):
            continue
        if not any(
            mark in text[literal.opened : literal.closed].lower() for mark in _TRIGGER_MARKS
        ):
            continue
        if depth >= _BODY_DEPTH:
            found.append((literal.opened, literal.closed))
        elif dollar:
            body = text[literal.opened : literal.closed]
            inner = _sql_credential_positions(body, _sql_parts(body), depth + 1)
            found += [(s + literal.opened, e + literal.opened) for s, e in inner]
        else:
            body, origin = _literal_body(text, literal)
            inner = _sql_credential_positions(body, _sql_parts(body), depth + 1)
            found += [(origin[s], origin[e]) for s, e in inner]
    return found + _strings_read(sql)


def _string_of(sql: _Statements, literal: _Literal) -> tuple[str, list[int]]:
    """The value of ``literal`` as the dialect reads it, and where each of its characters is
    written; one more entry, the literal's close, for its end. A dollar-quoted body as written,
    a U& literal's escapes read (with the escape character its UESCAPE names)."""
    text = sql.text
    if text[literal.start] == "$":
        return text[literal.opened : literal.closed], list(
            range(literal.opened, literal.closed + 1)
        )
    body, origin = _literal_body(text, literal)
    if text[literal.start] not in "Uu":
        return body, origin
    named = _UESCAPE.match(text, sql.past_space(literal.end))
    mark = re.escape("\\" if named is None else named.group(1))
    chars: list[str] = []
    where: list[int] = []
    at = 0
    for escape in re.finditer(rf"{mark}(?:{mark}|([0-9A-Fa-f]{{4}})|\+([0-9A-Fa-f]{{6}}))", body):
        chars.append(body[at : escape.start()])
        where += origin[at : escape.start()]
        code = escape.group(1) or escape.group(2)
        value = int(code, 16) if code is not None else -1
        chars.append(escape.group()[0] if code is None or value > 0x10FFFF else chr(value))
        where.append(origin[escape.start()])
        at = escape.end()
    chars.append(body[at:])
    where += origin[at:]
    return "".join(chars), where


#: What a text holds where a string of SQL may be written in a form a reading as written misses:
#: a U& literal, or a literal a line break may continue, a ``--`` comment before the break
#: included (scan.l: whitespace_with_newline takes one, REQ-2087 amended 2026-12-16).
_JOINED_STRINGS = re.compile(r"[Uu]&'|'[^\S\n\r]*+(?:--[^\n\r]*+)?[\n\r]")


def _may_name_credential(text: str, lowered: str) -> bool:
    """Whether SQL ``text`` (``lowered`` its lower case) may write a credential or name one's field:
    it holds a mark of one (:data:`_TRIGGER_MARKS`), or continued literals, which may spell a
    credential word across them (``'tok'\n'en'``, REQ-2087 amended 2026-12-16 after review 20)."""
    return any(mark in lowered for mark in _TRIGGER_MARKS) or (
        "'" in text and _JOINED_STRINGS.search(text) is not None
    )


def _held_found(
    text: str, read: list[held_values.Reading], indexes: tuple[held_values.Index, ...]
) -> list[held_values.Found]:
    """Each held value ``text`` (read into ``read``) writes, as written and in the strings of SQL
    it writes (:func:`_held_in_strings`)."""
    return [*held_values.found_in(read, indexes), *_held_in_strings(text, indexes)]


def _held_in_strings(text: str, indexes: tuple[held_values.Index, ...]) -> list[held_values.Found]:
    """Each held value a SQL text writes across literals continued after a line break, or with a
    U& literal's escapes, read as the one string PostgreSQL reads (REQ-2087, amended 2026-12-15:
    a held value is replaced in every form PostgreSQL reads it in, as ``E'..\\x51..'`` is): each
    part of it, in each literal it is written in. Each literal is read once, so the cost stays in
    proportion to the text."""
    if "'" not in text or _JOINED_STRINGS.search(text) is None:
        return []
    parts = _sql_parts(text)
    sql = _Statements(text, parts)
    found: list[held_values.Found] = []
    continued: set[int] = set()
    for literal in parts.literals:
        if literal.start in continued or text[literal.start] == "$":
            continue
        group = sql.chain(literal)
        continued.update(piece.start for piece in group[1:])
        if len(group) == 1 and text[literal.start] not in "Uu":
            continue  # a single plain string is read as written
        pieces = [_string_of(sql, piece) for piece in group]
        value = "".join(piece for piece, _ in pieces)
        for held in held_values.found_in(held_values.readings(value), indexes):
            offset = 0
            for piece, origin in pieces:
                low, high = max(held.start, offset), min(held.end, offset + len(piece))
                if low < high:
                    found.append(
                        held_values.Found(origin[low - offset], origin[high - offset], held.value)
                    )
                offset += len(piece)
    return found


def _strings_read(sql: _Statements) -> list[tuple[int, int]]:
    """Where a credential stands in a string the statement writes in a form a reading of the text
    as written misses, read as the one string the dialect reads (REQ-2087, amended 2026-12-15): a
    dollar-quoted connection string (``dblink_connect($$host=h password=x$$)``), a U& literal's
    escapes (``U&'pass\\0077ord=x'``), and literals written next to each other, continued after a
    line break or joined as MySQL joins them, a key or a value split across them (``'host=h passw'
    'ord=x'``). Each literal is read once, so the cost stays in proportion to the statement."""
    text = sql.text
    found: list[tuple[int, int]] = []
    joined: set[int] = set()
    for literal in sql.parts.literals:
        if literal.start in joined or literal.end > sql.stop:
            continue
        group = [literal]
        while text[group[-1].start] != "$":
            following = sql.literal_at.get(sql.past_space(group[-1].end))
            if following is None or text[following.start] == "$":
                break
            group.append(following)
            joined.add(following.start)
        if len(group) == 1 and text[literal.start] not in "$Uu":
            continue  # a single plain string is read where the statement is
        pieces = [_string_of(sql, piece) for piece in group]
        value = "".join(piece for piece, _ in pieces)
        spans = credential_positions.standing_in(held_values.readings(value))
        offset = 0
        for piece, origin in pieces:
            for start, end in spans:
                low, high = max(start, offset), min(end, offset + len(piece))
                if low < high:
                    found.append((origin[low - offset], origin[high - offset]))
            offset += len(piece)
    return found


_Read = tuple[list[tuple[int, int]], int]


def _words_name_credential(name: str) -> bool:
    """Whether any word of the setting's name ``name`` names a credential:
    ``ssl_passphrase_command``."""
    return any(
        word in _CREDENTIAL_WORDS or credential_positions.names_a_credential(word)
        for word in re.split(r"[-_.]", name)
    )


#: How many parentheses, casts and COLLATE clauses around a credential's field are read past to
#: its join: a bound, so a field read costs no more than a fixed stretch of text.
_FIELD_WRAPS = 8


#: The words a type's name may go on with after its first: ``character varying``, ``double
#: precision``, ``timestamp with time zone``, ``national character``, ``bit varying``.
_TYPE_WORDS = frozenset(
    {"varying", "precision", "with", "without", "time", "zone", "char", "character", "varchar",
     "national", "large", "object", "local"}
)  # fmt: skip


def _past_type(sql: _Statements, at: int) -> int | None:
    """Where a cast's type that begins at ``at`` ends, in any form PostgreSQL reads one: a bare word
    or a quoted name, schema-qualified (``pg_catalog.text``, ``"text"``), of several words
    (``character varying``), with a modifier (``varchar(20)``, ``numeric(10,2)``) and array marks
    (``text[]``); None where no type begins there. Read a bounded number of parts."""
    text = sql.text
    here: int | None = None
    first_word = True
    for _ in range(_FIELD_WRAPS):
        name_end = sql.name_at.get(at)
        if name_end is not None and text[at] == '"':
            end = name_end
        else:
            word = _BARE_NAME.match(text, at)
            if word is None or not (first_word or word.group().lower() in _TYPE_WORDS):
                break
            end = word.end()
        after = sql.past_space(end)
        if text.startswith("(", after):
            close = sql.lists.closing.get(after)
            if close is None:
                break
            after = sql.past_space(close + 1)
        while text.startswith("[", after):
            close = text.find("]", after, after + 16)
            if close < 0:
                break
            after = sql.past_space(close + 1)
        here = after
        first_word = text.startswith(".", after)
        at = sql.past_space(after + 1) if first_word else after
    return here


def _past_field(sql: _Statements, at: int, first: int) -> int:
    """Where the join of a comparison goes on after a credential's field whose name begins at
    ``first`` and is followed at ``at``: past the closing parentheses that match the ones opened
    before it (``(password) = 'x'``), a cast (``password::text``) and a COLLATE clause
    (``password COLLATE "C"``), REQ-2087 amended 2026-12-15: a credential column's value in any
    comparison. ``at`` where none of those follows."""
    text = sql.text
    opened = 0
    k = first
    for _ in range(_FIELD_WRAPS):
        while k > 0 and text[k - 1].isspace():
            k -= 1
        if k == 0 or text[k - 1] != "(":
            break
        opened += 1
        k -= 1
    here = at
    for _ in range(_FIELD_WRAPS):
        if opened and text.startswith(")", here):
            opened -= 1
            here = sql.past_space(here + 1)
            continue
        if text.startswith("::", here):
            cast = _past_type(sql, sql.past_space(here + 2))
            if cast is None:
                break
            here = sql.past_space(cast)
            continue
        word = _BARE_NAME.match(text, here)
        if word is None or word.group().lower() != "collate":
            break
        collation = sql.past_space(word.end())
        named = sql.name_at.get(collation)
        if named is None:
            bare = _BARE_NAME.match(text, collation)
            named = None if bare is None else bare.end()
        if named is None:
            break
        here = sql.past_space(named)
    return here


def _quoted_before(sql: _Statements, first: int) -> tuple[int, int] | None:
    """The double-quoted value of a comparison written value first with the credential field whose
    name begins at ``first``: ``"x" = password``, ``("x") <> (t.password)``; None where none
    stands there. A literal there is hidden with every literal of its statement; a double-quoted
    value is the one exception to the PostgreSQL reading (REQ-2087, amended 2026-12-15). Reads a
    bounded number of parentheses."""
    text = sql.text
    at = first
    for _ in range(_FIELD_WRAPS):
        at -= _spaces_before(text, at)
        if at == 0 or text[at - 1] != "(":
            break
        at -= 1
    mark = at
    while mark > 0 and at - mark < 3 and text[mark - 1] in "=<>!~*":
        mark -= 1
    if mark == at or _JOIN_BEFORE.fullmatch(text, mark, at) is None:
        return None
    for _ in range(_FIELD_WRAPS):
        mark -= _spaces_before(text, mark)
        if mark == 0 or text[mark - 1] != ")":
            break
        mark -= 1
    name = sql.name_ending.get(mark)
    if name is None or text[name] != '"' or text[name - 1 : name] == ".":
        return None
    return name + 1, mark - 1


def _past_declared_type(sql: _Statements, at: int) -> int:
    """Where the join after T-SQL's ``DECLARE @name [AS] type[(n[, m])]`` begins, ``at`` being
    where the type begins; ``at`` itself where no join follows a type."""
    text = sql.text
    here = at
    for _ in range(4):
        if _JOIN.match(text, here) is not None or _DEFAULT.match(text, here) is not None:
            return here
        word = _BARE_NAME.match(text, here)
        if word is None:
            return at
        here = sql.past_space(word.end())
        if text.startswith("(", here):
            close = text.find(")", here, here + 32)
            if close < 0:
                return at
            here = sql.past_space(close + 1)
    return at


#: PL/pgSQL's DEFAULT, which joins a declared variable to its value as ``:=`` does.
_DEFAULT = re.compile(r"(?i)default(?![\w$])")


def _declares(sql: _Statements, first: int, depth: int) -> bool:
    """Whether the word at ``first`` names a variable a PL/pgSQL DECLARE section declares: DECLARE
    stands before it, or, inside a block's body, it begins a declaration of its own (``DECLARE a
    int; password text := 'x';``)."""
    if sql.word_before(first) == "declare":
        return True
    return depth > 0 and sql.past_space(sql.head(first)) == first


#: What ends an entry of a list.
_ENTRY_END = re.compile(r"[,)]")


def _option_value(sql: _Statements, at: int) -> _Read | None:
    """The bare value of a property list's key at ``at``: one word, an entry's whole
    (``OPTIONS (password x)``, ``WITH ("connection-password" = x)``)."""
    word = _BARE_VALUE.match(sql.text, at)
    if word is None or not _ENTRY_END.match(sql.text, sql.past_space(word.end())):
        return None
    return [word.span()], word.end()


def _listed(sql: _Statements, value: _Read, opening: int) -> _Read:
    """``value``, the first of the list that opens at ``opening`` (IN's, ANY's array), with each
    other entry of the list, each read inside its own parentheses (``IN ('a', ('x'))``)."""
    spans, read_to = value
    spans = list(spans)
    for index in range(1, len(sql.lists.commas.get(opening, [])) + 1):
        entry = sql.entry_at(opening, index)
        if entry is None or entry < read_to:
            continue
        inside = _inside(sql, entry)
        more = _value(
            sql,
            inside.at,
            names=not inside.cast,
            bare=False,
            mysql=False,
            qualified=True,
            adjacent=True,
        )
        if more is not None:
            more = _concatenated(sql, more)
            spans += more[0]
            read_to = max(read_to, more[1])
    close = sql.lists.closing.get(opening)
    return spans, read_to if close is None else max(read_to, close + 1)


def _more_values(sql: _Statements, value: _Read, join: str) -> _Read:
    """``value`` with the rest of the comparison ``join`` begins: CASE's further WHEN values and
    BETWEEN's second bound. IN's list is :func:`_listed`'s."""
    spans, read_to = value
    spans = list(spans)
    joins = join.split()
    if joins[-1] == "when":  # CASE password WHEN 'a' THEN ... WHEN 'b' THEN ...
        while (
            then := sql.word(_past_operand(sql, read_to))
        ) is not None and then.group().lower() == "then":
            result = _operand_end(sql, sql.past_space(then.end()))
            when = sql.word(result) if result is not None else None
            if when is None or when.group().lower() != "when":
                break
            more = _value(
                sql,
                _opened(sql, sql.past_space(when.end())),
                names=True,
                bare=False,
                mysql=False,
                qualified=True,
                adjacent=True,
            )
            if more is None:
                break
            spans += more[0]
            read_to = more[1]
    elif "between" in joins:
        word = sql.word(_past_operand(sql, read_to))
        if word is not None and word.group().lower() == "and":
            bound = sql.past_space(word.end())
            inner = _opened(sql, bound)
            more = _value(
                sql,
                inner,
                names=inner == bound,
                bare=False,
                mysql=False,
                qualified=True,
                adjacent=True,
            )
            if more is not None:
                spans += more[0]
                read_to = more[1]
    return spans, read_to


def _value(
    sql: _Statements,
    at: int,
    *,
    names: bool,
    bare: bool,
    mysql: bool,
    unclosed: bool = True,
    qualified: bool = False,
    adjacent: bool = False,
) -> _Read | None:
    """The value that begins at ``at`` where a credential stands, as :func:`_one_value` reads it.
    Where ``mysql`` the statement is MySQL's: a character set introducer before the value
    (``_utf8mb4'x'``, ``_binary 'x'``) is skipped, and each literal or double-quoted string written
    next to it after only white space is part of it, as MySQL joins them into one. Where
    ``adjacent`` (a value after a credential's field and a join) such strings are part of it too,
    as MySQL would join them (REQ-2087, amended 2026-12-15: a double-quoted value is hidden in
    adjacent strings); one a ``.`` follows is a qualified name's first part."""
    text = sql.text
    if mysql:
        introducer = _INTRODUCER.match(text, at)
        if introducer is not None:
            at = sql.past_space(introducer.end())
    value = _one_value(
        sql, at, names=names, bare=bare, mysql=mysql, unclosed=unclosed, qualified=qualified
    )
    if not (mysql or adjacent) or value is None:
        return value
    spans, read_to = value
    spans = list(spans)  # built once: each literal joined adds to it, none copies it
    while read_to < len(text):
        after = sql.past_space(read_to)
        # Only MySQL's own reading takes a quote never closed there as a string it joins: the
        # Postgres reading keeps what follows a closed value as the statement wrote it.
        if (
            after not in sql.literal_at
            and after not in sql.name_at
            and not (mysql and sql.unclosed(after))
        ):
            break
        more = _one_value(
            sql, after, names=True, bare=False, mysql=mysql, unclosed=mysql, qualified=not mysql
        )
        if more is None:
            break
        spans += more[0]
        read_to = more[1]
    return spans, read_to


def _one_value(
    sql: _Statements,
    at: int,
    *,
    names: bool,
    bare: bool,
    mysql: bool,
    unclosed: bool = True,
    qualified: bool = False,
) -> _Read | None:
    """The value that begins at ``at`` where a credential stands, whatever it holds, and where
    reading it ended: a literal in any form with each literal continued from it, a quoted name
    where ``names`` (a string there; where ``qualified``, not one a ``.`` follows, which is the
    first part of a qualified name: ``"sales"."token"``), a quote never closed where
    ``unclosed`` (everything to the text's end: the grammar takes only a password there), or a
    bare word where ``bare``. Where ``mysql`` the statement is MySQL's, which reads a backslash
    inside a plain literal as an escape: the literal runs to MySQL's closing quote."""
    text = sql.text
    literal = sql.literal_at.get(at)
    if literal is not None:
        if text[literal.start] == "'" and "\\" in text[literal.opened : literal.closed]:
            # MySQL, Snowflake and Spark read a backslash as escaping the quote after it: the
            # value runs to the quote they close it with, as the log reader reads it.
            read = _MYSQL_LITERAL.match(text, literal.start)
            if read is None:
                return [(literal.opened, len(text))], len(text)
            return [(literal.opened, read.end() - 1)], read.end()
        pieces = sql.chain(literal)
        return _values(pieces), pieces[-1].end
    if text[at : at + 2] in ("U&", "u&") and at + 2 in sql.name_at:
        at += 2  # U&"..." is a quoted name too, its escapes read as a U& literal's
    name_end = sql.name_at.get(at)
    if (
        names
        and name_end is not None
        and text[at] == '"'  # a backquoted name is a name in every dialect that writes one
        and not (qualified and text.startswith(".", name_end))
    ):
        if "\\" in text[at:name_end]:  # MySQL's "a\"b" is one string
            read = _MYSQL_STRING.match(text, at)
            if read is None:
                return [(at + 1, len(text))], len(text)
            return [(at + 1, read.end() - 1)], read.end()
        return [(at + 1, name_end - 1)], name_end
    if unclosed and sql.unclosed(at):
        return [(at, len(text))], len(text)
    if bare and name_end is None:
        word = _BARE_VALUE.match(text, at)
        if word is not None and word.group().lower() not in _NO_PASSWORD:
            return [word.span()], word.end()
    return None


def _opened(sql: _Statements, at: int) -> int:
    """Where the value at ``at`` after a credential's field and a join begins inside the
    parentheses and the casts that wrap it: ``('x')``, ``CAST('x' AS text)``."""
    return _inside(sql, at)[0]


#: The words a list of values a comparison takes follows: ``= ANY (...)``, ``<> ALL (...)``.
_QUANTIFIERS = frozenset({"any", "all", "some"})


class _Inside(NamedTuple):
    """Where a value after a credential's field and a join begins inside what wraps it, whether a
    cast wraps it (a double-quoted name there is a column's), and the ``(`` of the list of values
    it is the first of (``ANY (ARRAY['a', 'b'])``), None where it is no list's."""

    at: int
    cast: bool
    listing: int | None


def _inside(sql: _Statements, at: int) -> _Inside:
    """Where the value at ``at`` after a credential's field and a join begins inside the
    parentheses, the casts, ANY, ALL or SOME, and the ARRAY constructor that wrap it: ``('x')``,
    ``CAST('x' AS text)``, ``ANY (ARRAY['x'])`` (REQ-2087, amended 2026-12-15: every form of a
    comparison with a credential column)."""
    text = sql.text
    cast = False
    listing: int | None = None
    while at < len(text):
        if text[at] == "(":
            at = sql.past_space(at + 1)
            continue
        word = _BARE_NAME.match(text, at)
        if word is None:
            return _Inside(at, cast, listing)
        lowered = word.group().lower()
        bracket = sql.past_space(word.end())
        if lowered in _QUANTIFIERS and text.startswith("(", bracket):
            listing = bracket
            at = sql.past_space(bracket + 1)
            continue
        if lowered == "array" and text.startswith("[", bracket):
            at = sql.past_space(bracket + 1)
            continue
        if lowered not in ("cast", "try_cast"):
            # A typed literal, ``text 'x'``: the type's name a literal follows.
            typed = sql.past_space(word.end())
            if typed in sql.literal_at and typed > word.end():
                return _Inside(typed, True, listing)
            return _Inside(at, cast, listing)
        if not text.startswith("(", bracket):
            return _Inside(at, cast, listing)
        cast = True
        at = sql.past_space(bracket + 1)
    return _Inside(at, cast, listing)


def _operand_end(sql: _Statements, at: int) -> int | None:
    """Where the single operand at ``at`` (a literal with those continued from it, or a bare word
    or number) ends; None where none begins there."""
    literal = sql.literal_at.get(at)
    if literal is not None:
        return sql.chain(literal)[-1].end
    word = _BARE_VALUE.match(sql.text, at)
    return None if word is None else word.end()


def _past_operand(sql: _Statements, at: int) -> int:
    """Where what follows a value read at ``at`` goes on after the closing parentheses and the casts
    around it: ``)``, ``::text``, a cast's ``AS text``."""
    text = sql.text
    while True:
        at = sql.past_space(at)
        if text.startswith(")", at):
            at += 1
        elif text.startswith("::", at) and (name := _BARE_NAME.match(text, at + 2)) is not None:
            at = name.end()
        elif (word := _BARE_NAME.match(text, at)) is not None and word.group().lower() == "as":
            name = _BARE_NAME.match(text, sql.past_space(word.end()))
            if name is None:
                return at
            at = name.end()
        else:
            return at


def _concatenated(sql: _Statements, value: _Read) -> _Read:
    """``value`` with each literal concatenated to it after it (``'a' || 'b'``): the whole is the
    value of the field it follows."""
    spans, read_to = value
    spans = list(spans)  # built once: each literal joined adds to it, none copies it
    text = sql.text
    while True:
        after = _past_operand(sql, read_to)
        if not text.startswith("||", after):
            return spans, read_to
        more = _value(
            sql, _opened(sql, sql.past_space(after + 2)), names=False, bare=False, mysql=False
        )
        if more is None:
            return spans, read_to
        spans += more[0]
        read_to = more[1]


def _with_replaced(sql: _Statements, value: _Read, found: list[tuple[int, int]]) -> int:
    """Add the spans of ``value`` to ``found``, and the current password MySQL's and Oracle's
    ``REPLACE`` names after it (``IDENTIFIED BY 'new' REPLACE 'current'``). Returns where reading
    ended."""
    spans, read_to = value
    found += spans
    word = sql.word(read_to)
    if word is not None and word.group().lower() == "replace":
        current = _value(sql, sql.past_space(word.end()), names=True, bare=True, mysql=True)
        if current is not None:
            found += current[0]
            read_to = current[1]
    return read_to


def _bare_password(sql: _Statements, at: int) -> tuple[int, int] | None:
    """What stands unquoted after a role statement's PASSWORD at ``at``: the bare word, or, where a
    parenthesis breaks it, everything to the statement's end (no statement the dialect reads)."""
    text = sql.text
    word = _BARE_VALUE.match(text, at)
    after = sql.past_space(word.end()) if word is not None else at
    if after < len(text) and text[after] in "()'\"":
        # No statement the dialect reads: ``PASSWORD ab(x)``, ``PASSWORD ab'x`` with the quote never
        # closed. Everything after PASSWORD is hidden.
        return at, len(text) if sql.unclosed(after) else sql.end(at)
    if word is None or word.group().lower() in _NO_PASSWORD:
        return None
    return word.span()


def _past_equals(sql: _Statements, at: int) -> int:
    """Where the value of MySQL's ``SET PASSWORD FOR user = value`` begins, after the first ``=``
    outside a literal or a quoted name from ``at`` to the statement's end; -1 if none. A value
    written ``PASSWORD('x')`` begins at its literal."""
    text = sql.text
    end = min(sql.end(at), sql.stop)  # an = past an unclosed quote is inside it
    while (equals := text.find("=", at, end)) >= 0:
        region = sql.region_at(equals)
        if region is None:
            return _unwrapped(sql, sql.past_space(equals + 1))
        at = region[1]
    return -1


def _unwrapped(sql: _Statements, at: int) -> int:
    """Where the value of MySQL's ``PASSWORD('x')`` at ``at`` begins: at its literal."""
    word = _BARE_NAME.match(sql.text, at)
    if word is not None and word.group().lower() == "password":
        bracket = sql.past_space(word.end())
        if sql.text.startswith("(", bracket):
            return sql.past_space(bracket + 1)
    return at


def _identified(sql: _Statements, at: int, found: list[tuple[int, int]]) -> int:
    """Read Oracle's and MySQL's ``IDENTIFIED BY value``, ``IDENTIFIED WITH plugin BY value`` or
    ``IDENTIFIED WITH plugin AS hash`` after IDENTIFIED (which ends at ``at``) into ``found``, with
    the current password a ``REPLACE`` after it names: each is a password whatever it is, a
    literal, a quoted name or a bare word. Returns where reading ended."""
    text = sql.text
    word = sql.word(at)
    joins = ("by",)
    if word is not None and word.group().lower() == "with":
        at = sql.past_space(word.end())
        plugin = sql.literal_at.get(at)
        plugin_end = plugin.end if plugin is not None else sql.name_at.get(at)
        if plugin_end is None:
            bare = _BARE_NAME.match(text, at)
            plugin_end = bare.end() if bare is not None else None
        if plugin_end is None:
            return at
        word = sql.word(plugin_end)
        joins = ("by", "as")
    if word is None or word.group().lower() not in joins:
        return at
    at = sql.past_space(word.end())
    bare = _BARE_VALUE.match(text, at)
    if bare is not None and bare.group().lower() == "password":
        return at  # MySQL's IDENTIFIED BY PASSWORD 'hash': PASSWORD's value is read after it
    if bare is not None and bare.group().lower() == "values":
        at = sql.past_space(bare.end())  # Oracle's IDENTIFIED BY VALUES 'hash'
    if text.startswith("(", at):
        at = _opened(sql, at)  # IDENTIFIED BY ('x'): the value inside the parentheses
    value = _value(sql, at, names=True, bare=True, mysql=True)
    return at if value is None else _with_replaced(sql, value, found)


#: What joins a credential's field to its value where every quote is taken as it comes: a join, or
#: SET's TO, or nothing.
_JOIN_AHEAD = re.compile(r"(?i)\s*+(?:(?:=>|:=|<=>|[=!<>]=?|<>|to(?![\w$]))\s*+)?")
#: What stands between IDENTIFIED and its value: ``BY``, ``WITH plugin BY`` or ``AS``, ``BY VALUES``.
_IDENTIFIED_AHEAD = re.compile(
    r"(?i)\s*+(?:with\s++(?:'[^'\n]{0,64}'|\"[^\"\n]{0,64}\"|`[^`\n]{0,64}`|[\w$]{1,64})\s*+)?"
    r"(?:by|as)\s++(?:values\s++)?"
)


#: What may stand before a value's quote where every quote is taken as it comes: parentheses, a
#: literal's prefix (``E``, ``N``, ``U&``, ``B``, ``X``).
_VALUE_OPENING = re.compile(r"(?:\(\s*+)*+(?:[EeNnBbXx](?=['\"])|[Uu]&)?")
_DOLLAR_TAG = re.compile(r"\$(?:[^\W\d]\w*+)?\$")


def _quotes_as_they_come(text: str, begin: int) -> list[tuple[int, int]]:
    """Where a credential stands in ``text`` read with each quote taken as it comes, no literal
    or comment paired: the quoted value after IDENTIFIED BY, or after a credential's field with a
    join or nothing between. A text holding a quote or a comment never closed is no SQL any dialect
    reads, so which of its quotes is the stray one is not known (``SELECT ' ; ALTER ROLE r PASSWORD
    'x'``): what follows a credential's field from ``begin`` (a statement's first word) on in
    quotes is hidden whatever pairing it was read in.
    Each value runs to the next quote like its own, found once for all the fields before it, so
    the cost stays linear."""
    found: list[tuple[int, int]] = []
    closes: dict[str, int] = {}
    tags: dict[str, list[int]] = {}
    for tag in _DOLLAR_TAG.finditer(text, begin):
        tags.setdefault(tag.group(), []).append(tag.start())

    def close_of(quote: str, at: int) -> int:
        if quote[0] == "$":  # the next ``$tag$`` like its own
            ats = tags[quote]
            i = bisect_left(ats, at)
            return ats[i] if i < len(ats) else len(text)
        close = closes.get(quote, -1)
        if close < at:
            close = text.find(quote, at)
            closes[quote] = close = len(text) if close < 0 else close
        return close

    for m in _TRIGGER.finditer(text, begin):
        if _counts_tokens(text, m.start(), m.end()):
            continue
        if m.group().lower() == "identified":
            ahead = _IDENTIFIED_AHEAD.match(text, m.end())
        elif _names_credential(text[_dotted_before(text, m.start(), begin) : m.end()].lower()):
            ahead = _JOIN_AHEAD.match(text, m.end())
        else:
            continue
        opening = _VALUE_OPENING.match(text, m.end() if ahead is None else ahead.end())
        assert opening is not None  # each of its parts is optional: it matches where it begins
        at = opening.end()
        if at < len(text) and text[at] in "'\"`":
            found.append((at + 1, close_of(text[at], at + 1)))
        elif (tag := _DOLLAR_TAG.match(text, at)) is not None:
            found.append((tag.end(), close_of(tag.group(), tag.end())))
    return found


def _within(positions: list[tuple[int, int]]) -> Callable[[int, int], bool]:
    """Whether a span lies inside one of ``positions``: the positions sorted once, each span then
    found by bisection, so the check costs in proportion to the statement, not to the number of
    held values times the number of positions."""
    ordered = sorted(positions)
    ats = [at for at, _ in ordered]
    reach: list[int] = []
    for _, until in ordered:
        reach.append(max(until, reach[-1]) if reach else until)

    def within(start: int, end: int) -> bool:
        i = bisect_right(ats, start) - 1
        return i >= 0 and end <= reach[i]

    return within


def _held_in_sql(
    text: str, parts: _Parts, positions: list[tuple[int, int]], held: list[tuple[int, int, str]]
) -> list[tuple[int, int, str]]:
    """What of ``held`` (held values found in the SQL statement ``text``) is replaced: one inside a
    literal's value or a comment, one where a credential stands, and one written bare that no name
    can be written as (what stands after PASSWORD is replaced by :func:`_in_sql`). A held value
    the statement writes as a name, quoted or not, is a name it read, and stays. Only a statement
    that lexes is read here: one that does not is kept as its log line reads it
    (:func:`redact_statement`)."""
    regions = sorted(
        [(literal.opened, literal.closed) for literal in parts.literals] + parts.comments
    )
    starts = [start for start, _ in regions]
    name_starts = [start for start, _ in parts.names]
    within = _within(positions)
    found = []
    for start, end, name in held:
        i = bisect_right(starts, start) - 1
        j = bisect_right(name_starts, start) - 1
        if (
            (i >= 0 and end <= regions[i][1])
            or within(start, end)
            or not (
                (j >= 0 and end <= parts.names[j][1])
                or _BARE_NAME.fullmatch(text, start, end) is not None
            )
        ):
            found.append((start, end, name))
    return found


def _in_sql(
    text: str,
    read: list[held_values.Reading],
    held: list[tuple[int, int, str]],
    parts: _Parts | None,
) -> list[tuple[int, int, str]]:
    """What a SQL statement holds that is replaced: of ``held`` what :func:`_held_in_sql` keeps; a
    literal that stands where a credential does, what stands where one does inside a literal, and
    the built-in shapes there; and what stands where the statement's grammar puts a credential
    (:func:`_sql_credential_positions`), held or not. ``text`` lexes; ``parts`` is its reading
    where :func:`redact_statement` already read it. The statement is read for its literals only
    once something is found that one may hold: most hold nothing to replace, and are not read so."""
    code = read
    if parts is None and ("--" in text or "/*" in text):
        parts = _sql_parts(text)
    if parts is not None:
        if parts.comments:  # each closed, an unclosed one never listed
            code = held_values.readings_of(_without_comments(read[0], parts.comments))
    positions = credential_positions.standing_in(code)
    spans = [(span, CREDENTIAL_FIELD.name) for span in positions]
    lowered = text.lower()
    for name, pattern, check, marks in _LITERAL_PATTERNS:
        if any(mark in lowered for mark in marks):
            spans += [(m.span(), name) for m in pattern.finditer(text) if check is None or check(m)]
    triggered = _may_name_credential(text, lowered)
    if not spans and not held and not triggered:
        return []
    if parts is None:
        parts = _sql_parts(text)
    found = _held_in_sql(text, parts, positions, held) if held else []
    # The grammar is read with each held value it replaces already out of the way, as a log line
    # reads it past the value's marker: a credential word inside a held value (``s3cr3t-db-pw``)
    # names no field of the statement. Each is blanked to the same length, so positions stand.
    code_text = _blanked(text, found) if found else text
    if triggered:
        found += [
            (start, end, CREDENTIAL_FIELD.name)
            for start, end in _sql_positions(code_text, line=False)
        ]
    return found + _in_literals(parts.literals, spans)


#: A SQL statement this matches whole lexes, read by the regular expression engine alone: one
#: whose single and double quotes all close (a doubled quote inside each, no backslash inside a
#: single-quoted one) and that holds no ``$``, ``/*`` or backslash outside its quotes and its
#: ``--`` comments, is read so by Postgres too. A statement it does not match whole is scanned
#: (:func:`_sql_parts`) to say whether it lexes.
_LEXES_PLAINLY = re.compile(
    r"(?:[^'\"$/\\-]++|'(?:[^'\\]|'')*+'|\"(?:[^\"]|\"\")*+\"|--[^\n\r]*+|-|/(?!\*))*+"
)


def _blanked(text: str, spans: list[tuple[int, int, str]]) -> str:
    """``text`` with each of ``spans`` written over by letters that name nothing and close
    nothing, its length kept."""
    chars = list(text)
    for start, end, _ in spans:
        chars[start:end] = "x" * (end - start)
    return "".join(chars)


def rules_in_force() -> object:
    """The state every redaction is made by now: the same object until a rule or a value held
    changes, when another is put in force (``_swap``). Text redacts the same under it for as long
    as it is in force, so a caller may keep what it redacted to under it (REQ-2087, REQ-2403)."""
    return _state


def redact_statement(text: str, org_id: str | None, language: StatementLanguage) -> str:
    """:func:`_statement_redacted` under the state in force, each statement redacted once per state:
    the same statement, org and language give the same text until the rules or the values held
    change, and any change puts a new state in force (``_swap``). A statement withheld whole (a
    rule exceeded its step limit) is not kept, so the next one is redacted, and reported, again."""
    global _statement_memo
    state = _state
    key = (text, org_id, language)
    with _memo_lock:
        memo = _statement_memo
        if memo.state is not state:
            memo = _statement_memo = _StatementMemo(state)
        kept = memo.kept.get(key)
        if kept is not None:
            memo.kept.move_to_end(key)
            return kept
    redacted = _statement_redacted(state, text, org_id, language)
    if _NAMED_MARKER.fullmatch(redacted) is None:
        with _memo_lock:
            memo.kept[key] = redacted
            memo.kept.move_to_end(key)
            if len(memo.kept) > STATEMENT_MEMO_SIZE:
                memo.kept.popitem(last=False)
    return redacted


def _statement_redacted(
    state: _State, text: str, org_id: str | None, language: StatementLanguage
) -> str:
    """A statement written in ``language`` as the audit trail keeps it (REQ-2087, amended
    2026-12-15): redacted as :func:`redact` redacts a record, except that nothing a comment, a name
    or a quote of it can be taken for is replaced, so no statement hides what it read. A held value
    no one could guess, a digit shape and an org's or the deployment's own rules are replaced where
    they appear; a value typed into a form only where a credential stands, as anyone with the form
    chooses it. In a SQL statement a held value is replaced only inside a literal or a comment, or
    where a credential stands: written as a name, it is a name the statement read. A credential
    position and every other built-in shape only inside a string literal of a SQL statement: a
    literal that stands where a credential does is replaced whole, and inside a literal what stands
    where one does there. The literals of another language are not read."""
    if not text:
        return text
    from provisa.core.domain_policy import without_key_marks

    text = without_key_marks(text)  # REQ-039: an internal name is in no record and no answer
    parts = None
    if language == "sql" and _LEXES_PLAINLY.fullmatch(text) is None:
        parts = _sql_parts(text)
        if parts.open_from is not None:
            # A statement that does not lex (a quote or comment never closed) is kept as its log
            # line reads it: whatever the line hides, the kept statement hides, and the line's
            # reader is the one reader (REQ-2087, amended 2026-12-16 after fix 22, aa63c376e6).
            return _redacted_by(state, text, org_id, True)
    shared = state.scopes[""]
    patterns = (*_STATEMENT_PATTERNS, *shared.patterns)
    if org_id is None:
        scopes: tuple[_Scope, ...] = tuple(state.scopes.values())
        indexes: tuple[held_values.Index, ...] = (state.every,)
        name_of = state.name_in_any
    else:
        own = state.scopes.get(org_id, _Scope())
        scopes = (own, shared)
        patterns = (*patterns, *own.patterns)
        indexes = (shared.index, own.index)

        def name_of(value: str) -> str | None:
            return own.name_of(value) or shared.name_of(value)

    read = held_values.readings(text)
    found = [
        (start, end, name)
        for start, end, value in _held_found(text, read, indexes)
        if any(scope.matches_anywhere(value) for scope in scopes)
        and (name := name_of(value)) is not None
    ]
    if language == "sql":
        found = _in_sql(text, read, found, parts)
    text = _marked(text, found, True)
    for name, rewrite in patterns:
        marker = _marker(name, True)
        try:
            text = rewrite(text, marker)
        except StepLimitExceeded as exc:
            _exceeded_once(org_id, name, exc)  # withheld whole, as _redacted's
            return marker
    return text


def _under(name: Any, value: Any, named: bool) -> Any:
    """``value``, redacted, as the entry ``name`` of a mapping: a credential stands in a string
    there, or in each of a list's, where ``name`` is a credential field's."""
    if isinstance(value, str):
        if credential_positions.names_a_credential(name) and credential_positions.is_value(value):
            return _marker(CREDENTIAL_FIELD.name, named)
    elif isinstance(value, (list, tuple)):
        return type(value)(_under(name, item, named) for item in value)
    return value


def _redacted_value(value: Any, org_id: str | None, named: bool) -> Any:
    """``value`` with every string inside it redacted (dicts, lists and tuples walked)."""
    if isinstance(value, str):
        return _redacted(value, org_id, named)
    if isinstance(value, dict):
        return {k: _under(k, _redacted_value(v, org_id, named), named) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_redacted_value(v, org_id, named) for v in value)
    return value


def redact(text: str, org_id: str | None = None) -> str:
    """``text`` redacted for Provisa's own records (a log, a span, the audit trail), each match
    naming its rule: by the deployment's rules, ``org_id``'s and the secrets that org reaches;
    with ``org_id`` None (a record no org produced) by the deployment's rules and every secret
    value held. Never for text sent to a client: that is :func:`client_redact`."""
    return _redacted(text, org_id, True)


def redact_value(value: Any, org_id: str | None = None) -> Any:
    """:func:`redact` over every string inside ``value``: for the records only."""
    return _redacted_value(value, org_id, True)


def client_redact(text: str, org_id: str | None = None) -> str:
    """``text`` redacted as anything outside Provisa's own records is sent it -- a client's error
    on any transport, a prompt or a text sent to a model: the same matches as :func:`redact`, each
    replaced by the bare marker, and a named marker the text already carries made bare. The marker
    names no rule and no variable, so a client cannot learn which secret a word it typed matches
    (REQ-2087)."""
    return _redacted(text, org_id, False)


def client_redact_value(value: Any, org_id: str | None = None) -> Any:
    """:func:`client_redact` over every string inside ``value``."""
    return _redacted_value(value, org_id, False)


def client_fields(fields: dict) -> dict:
    """``fields``, whose strings are already as a client is told them, without what stands in a
    credential's field: the strings alone do not say which those are."""
    return {name: _under(name, value, False) for name, value in fields.items()}


def note_user_value(reference: str, value: str) -> None:
    """A ``${user:...}`` value as it resolves (per request): matched from now on, in the bound
    org's text and in records of no org."""
    _note(value, f"{AUTO}:user:{reference}")


def note_secret_value(
    reference: str, value: str, *, is_user_name: bool = False, platform: bool = False
) -> None:
    """A ``${secret:...}`` value as it resolves anywhere: matched from now on, in the bound org's
    text and in records of no org. ``is_user_name``: it is also the user name it signs in.
    ``platform``: it is the server's own, as what its environment gives a ``${env:...}`` is, and
    not the bound org's: matched in every org's text and in text sent to a caller of none."""
    _note(value, f"{AUTO}:{reference}", is_user_name=is_user_name, platform=platform)


def note_typed_value(reference: str, value: str, *, is_user_name: bool = False) -> None:
    """A secret typed into a form, matched from now on as :func:`note_secret_value`'s is, and
    bounded apart from it: no number of them pushes out a value that resolved. Called once the
    caller is known to hold the right the form needs: what is noted is replaced in the org's own
    audit trail, which a refused caller has no say in."""
    _note(value, f"{AUTO}:{reference}", _TYPED, is_user_name)


#: A login in an address, as far as the last ``@`` before its path: a password may hold one.
_ADDRESS_LOGIN = re.compile(r"://([^:/@\s]*):([^/?#\s]+)@")
#: Text that may hold a credential in a part of it: an address, a connection string, a key file.
_MAY_HOLD = re.compile(r"://|;|^\s*\{|(?i:password=)")
#: A credential given by name in a connection string or an address's query.
_NAMED_PART = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|accountkey|accesskey|access_key|api_key|apikey)"
    r"\s*=\s*(?:\{(?P<braced>(?:[^}]|\}\}){0,256}+)\}|(?P<bare>[^;&\s'\"]+))"
)


#: The user name a connection string gives.
_NAMED_USER = re.compile(r"(?i)(?<![a-z])(?:user|username|user id|uid)\s*=\s*([^;&\s'\"]+)")


def _key_file_parts(value: str) -> Iterable[str]:
    """The credentials of a JSON key file (a service account's, a client's)."""
    from provisa.core.secrets import holds_secret

    try:
        held = json.loads(value)
    except ValueError:
        return  # not a key file: nothing inside it to match
    pending = [held]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending += item
        elif isinstance(item, dict):
            for key, inner in item.items():
                if isinstance(inner, str) and holds_secret(key):
                    yield inner
                elif isinstance(inner, (dict, list)):
                    pending.append(inner)


def credential_parts(value: str) -> list[str]:
    """The credentials inside ``value``: an address's password, as written and decoded; one a
    connection string or a query gives by name; a key file's. A driver names the part, not the
    whole, when it fails."""
    found = [password for _, password in _ADDRESS_LOGIN.findall(value)]
    # An ODBC value in braces is read whole, its ``}}`` a brace of its own.
    found += [
        part["bare"] or part["braced"].replace("}}", "}") for part in _NAMED_PART.finditer(value)
    ]
    if value.lstrip()[:1] == "{":
        found += _key_file_parts(value)
    # A reference left where its password goes is no password: what it names is, as it resolves.
    found = [part for part in found if "${" not in part]
    return [*found, *(unquote(part) for part in found if "%" in part)]


def _user_names(value: str) -> frozenset[str]:
    """The credentials of ``value``, an address or a connection string, that are the user names
    it gives too."""
    users = [user for user, _ in _ADDRESS_LOGIN.findall(value)] + _NAMED_USER.findall(value)
    named = {unquote(user) for user in users}
    return frozenset(part for part in credential_parts(value) if unquote(part) in named)


def _note(
    value: str,
    name: str,
    claim: _Claim = _RESOLVED,
    is_user_name: bool = False,
    *,
    platform: bool = False,
) -> None:
    from provisa.core.request_context import current_org

    if value and len(value) >= MIN_SECRET_LENGTH:
        own = _user_names(value) | ({value} if is_user_name else set())
        values = [value, *credential_parts(value)]
        org = "" if platform else current_org.get() or ""
        _keep(org, values, name, claim, user_names=own)


def note_credential_parts(reference: str, value: str) -> None:
    """The credentials inside ``value`` (:func:`credential_parts`), where the whole is no secret:
    an address or a connection string whose host and database stay readable."""
    from provisa.core.request_context import current_org

    if _MAY_HOLD.search(value) is not None:
        _keep(
            current_org.get() or "",
            credential_parts(value),
            f"{AUTO}:{reference}",
            _RESOLVED,
            user_names=_user_names(value),
        )


# --- what uses a value ---------------------------------------------------------------------------


class _Opening:
    """What ``owner`` is being opened with: the values noted meanwhile. Not ``open`` any more once
    it is, or is not: a task begun meanwhile runs on in a copy of the context."""

    def __init__(self, owner: Hashable) -> None:
        self.claim: _Claim = ("user", owner)
        self.open = True
        self.taken: list[tuple[str, str]] = []


_opening: ContextVar[_Opening | None] = ContextVar("provisa_redaction_opening", default=None)


@contextmanager
def held_for(owner: Hashable) -> Iterator[None]:
    """``owner`` (a connection pool, an engine's runtime, a source's attach) is opened in this
    block: every credential noted meanwhile stays matched until :func:`release`, whatever else is
    noted. Where the block raises, nothing was opened: what it took is held as a value that
    resolved is, so the error that says why is redacted too."""
    opening = _Opening(owner)
    token = _opening.set(opening)
    try:
        yield
    except BaseException:
        opening.open = False
        for org, value in opening.taken:
            _hand_back(org, value, opening.claim)
        raise
    finally:
        opening.open = False
        _opening.reset(token)


def _hand_back(org: str, value: str, claim: _Claim) -> None:
    with _lock:
        scope = _state.scopes[org]
        entry = scope.noted.get(value)
        if entry is None or claim not in entry.claims:
            return
        claims = {_RESOLVED if c == claim else c: lapses for c, lapses in entry.claims.items()}
        noted = {**scope.noted, value: _Entry(entry.name, claims, entry.is_user_name)}
        past = _bounded(noted, _RESOLVED)
        _swap(org, replace(scope, noted=noted), past)


def release(owner: Hashable) -> None:
    """What ``owner`` was opened with is in use by it no longer: it has closed."""
    claim: _Claim = ("user", owner)
    with _lock:
        for org, scope in _state.scopes.items():
            held = [value for value, entry in scope.noted.items() if claim in entry.claims]
            if held:
                noted = dict(scope.noted)
                for value in held:
                    _drop_claim(noted, value, claim)
                _swap(org, replace(scope, noted=noted), held)


def _drop_claim(noted: dict[str, _Entry], value: str, claim: _Claim) -> None:
    """``value`` without ``claim``; gone, when that was the last."""
    kept = noted[value].without(claim)
    if kept.claims:
        noted[value] = kept
    else:
        del noted[value]


def _bounded(noted: dict[str, _Entry], claim: _Claim) -> list[str]:
    """Drop from ``noted`` what is past the limit on values that only ``claim`` keeps, the ones
    unused longest; the values that lost it."""
    limit = LIVE_LIMIT if claim == _ONE_TIME else NOTED_LIMIT
    held = [(entry.used, value) for value, entry in noted.items() if claim in entry.claims]
    past = [value for _, value in sorted(held)[: max(0, len(held) - limit)]]
    for value in past:
        _drop_claim(noted, value, claim)
    return past


def _lapsed(noted: dict[str, _Entry], slots: dict[tuple[str, str], tuple[str, ...]]) -> list[str]:
    """Drop from ``noted`` and ``slots`` every claim whose time is over; the values that lost one."""
    now = time.monotonic()
    over = [
        (value, claim)
        for value, entry in noted.items()
        for claim, lapses in entry.claims.items()
        if lapses is not None and lapses <= now
    ]
    for value, claim in over:
        _drop_claim(noted, value, claim)
        if claim[0] == "slot":
            slot = (str(claim[1]), str(claim[2]))
            kept = tuple(held for held in slots[slot] if held != value)
            if kept:
                slots[slot] = kept
            else:
                del slots[slot]
    return [value for value, _ in over]


def _keep(
    org: str,
    values: list[str],
    name: str,
    claim: _Claim,
    *,
    lapses: float | None = None,
    slot: tuple[str, str] | None = None,
    user_names: frozenset[str] = frozenset(),
) -> None:
    """Hold ``values`` for ``org`` under ``claim``, and under what is being opened now
    (:func:`held_for`). One that resolved while something is opened with it is held by that
    alone. One held so already is marked used, without the lock. ``user_names``: those of
    ``values`` that are the user names of their own logins."""
    usable = [value for value in values if len(value) >= MIN_SECRET_LENGTH]
    if not usable:
        return
    opening = _opening.get()
    claims: dict[_Claim, float | None] = {claim: lapses}
    if opening is not None and opening.open:
        if claim == _RESOLVED:
            claims = {}
        claims[opening.claim] = None
    else:
        opening = None
    scope = _state.scopes.get(org, _Scope())
    held = [scope.noted.get(value) for value in usable]
    if slot is None or scope.slots.get(slot, ("",))[0] == usable[0]:
        if all(
            entry is not None
            and claims.items() <= entry.claims.items()
            and (entry.is_user_name or value not in user_names)
            for value, entry in zip(usable, held, strict=True)
        ):
            for entry in held:
                assert entry is not None  # each was just found
                entry.used = next(_uses)
            return
    with _lock:
        scope = _state.scopes.get(org, _Scope())
        noted, slots = dict(scope.noted), dict(scope.slots)
        touched = [*usable, *_lapsed(noted, slots)]
        taken = []
        for value in usable:
            before = noted.get(value)
            if opening is not None and (before is None or opening.claim not in before.claims):
                taken.append((org, value))
            noted[value] = _Entry(
                name if before is None else before.name,
                {**({} if before is None else before.claims), **claims},
                value in user_names or (before is not None and before.is_user_name),
            )
        if slot is not None:
            others = [value for value in slots.get(slot, ()) if value != usable[0]]
            slots[slot] = (usable[0], *others[: LIVE_PER_HOLDER - 1])
            for value in others[LIVE_PER_HOLDER - 1 :]:
                _drop_claim(noted, value, claim)
                touched.append(value)
        elif claim in claims:
            touched += _bounded(noted, claim)
        _swap(org, replace(scope, noted=noted, slots=slots), touched)
        if opening is not None:
            opening.taken += taken


def note_live_credential(
    kind: str,
    value: str,
    *,
    holder: str = "",
    expires_in: float | None = None,
    platform: bool = False,
    one_time: bool = False,
    is_user_name: bool = False,
) -> str:
    """``value``, a credential this server obtained or made, matched from now on, and returned:
    call it where the value is obtained, before anything else is done with it (REQ-2087).

    ``kind`` names it in the records' marker (``oauth_access_token``). ``holder`` is what it is
    for (a source and account, an issuer and client): the next value of the same kind and holder
    replaces it, and it leaves with the one after that (:data:`LIVE_PER_HOLDER`), or once the
    ``expires_in`` seconds its issuer gave it have passed; nothing else pushes it out.
    ``platform``: it is the server's own and not the bound org's, so it is matched in every org's
    text. ``one_time``: it is made for one exchange and nothing holds it, so it is one of
    :data:`LIVE_LIMIT` of its org's. ``is_user_name``: it is also the user name it signs in."""
    from provisa.core.request_context import current_org

    lapses = None if expires_in is None else time.monotonic() + expires_in
    org = "" if platform else current_org.get() or ""
    own = frozenset({value} if is_user_name else ())
    slot = None if one_time else (kind, holder)
    claim = _ONE_TIME if slot is None else ("slot", *slot)
    _keep(org, [value], f"{AUTO}:{kind}", claim, lapses=lapses, slot=slot, user_names=own)
    return value


def note_platform_address(kind: str, address: str) -> None:
    """The credentials inside ``address``, where this server keeps its own state or runs its
    queries: matched in every org's text, and for good, as the server may connect there again."""
    own = _user_names(address)
    for part in credential_parts(address):
        note_live_credential(kind, part, holder=part, platform=True, is_user_name=part in own)


#: The credentials a token endpoint's answer may carry (RFC 6749 section 5.1, OpenID Connect).
_ANSWERED = ("access_token", "refresh_token", "id_token")


def stated_life(body: dict) -> float | None:
    """How many seconds a token endpoint's answer ``body`` says its access token lives, or None
    where it states none: RFC 6749 only recommends ``expires_in``, and an issuer may leave it out
    or send null, or text that is no number, or a life of zero or less. The token is one without a stated life then, which
    its reader asks for again when it next needs one; the sign-in itself succeeded."""
    life = body.get("expires_in")
    if life is None:
        return None
    try:
        seconds = float(life)
    except (TypeError, ValueError):
        return None
    # A life of no seconds says nothing of how long the token is used: it is no stated life.
    return seconds if seconds > 0 else None


def note_token_answer(body: dict, holder: str) -> None:
    """Have central redaction match every credential of a token endpoint's answer ``body``, as it
    is read and before anything uses it (REQ-2087). ``holder`` is what they were issued for."""
    life = stated_life(body)
    for name in _ANSWERED:
        if body.get(name):
            note_live_credential(
                f"oauth_{name}",
                str(body[name]),
                holder=holder,
                # A refresh token outlives the access token it came with, by a life not stated.
                expires_in=None if name == "refresh_token" else life,
            )


def forget_live_credential(kind: str, *, holder: str, platform: bool = False) -> None:
    """A credential that was withdrawn and opens nothing now: no longer matched."""
    from provisa.core.request_context import current_org

    org = "" if platform else current_org.get() or ""
    with _lock:
        scope = _state.scopes.get(org, _Scope())
        values = scope.slots.get((kind, holder))
        if values is None:
            return
        noted = dict(scope.noted)
        for value in values:
            _drop_claim(noted, value, ("slot", kind, holder))
        slots = {slot: held for slot, held in scope.slots.items() if slot != (kind, holder)}
        _swap(org, replace(scope, noted=noted, slots=slots), values)


def is_loaded(org_id: str) -> bool:
    scope = _state.scopes.get(org_id)
    return scope is not None and scope.loaded


def _resolved(
    rules: list[Rule], resolve: Callable[[str], str], *, server_references: bool = True
) -> dict[str, str]:
    """Each reference rule's value. One that does not resolve is logged at ERROR by name and left
    out: the other rules stand, and the page shows it unresolved (REQ-2087). Without
    ``server_references`` (a held org) an ``${env:...}`` reference is never resolved: one stored
    is refused here, as the save refuses it."""
    out: dict[str, str] = {}
    for rule in rules:
        if rule.reference is None:
            continue
        if not server_references and rule.reference.startswith("${env:"):
            _log.error("redaction rule %r: %s", rule.name, _SERVER_REFERENCE)
            continue
        try:
            out[resolve(rule.reference)] = rule.name
        except (KeyError, ValueError) as exc:
            _log.error("redaction rule %r: its reference does not resolve: %s", rule.name, exc)
    return out


def _load(
    org: str,
    rules: list[Rule],
    references: dict[str, str],
    secrets: dict[str, str],
    names: Iterable[str],
    turn: int,
) -> None:
    patterns = _patterns(rules)
    with _lock:
        before = _state.scopes.get(org, _Scope())
        if before.turn > turn:
            return  # a load that began after this one is in force: what this one read is older
        scope = replace(
            before,
            rules=tuple(rules),
            patterns=patterns,
            loaded=org != "",
            references=references,
            secrets=secrets,
            secret_names=tuple(sorted(names)),
            turn=turn,
        )
        _swap(org, scope, {*before.references, *before.secrets, *references, *secrets})


def set_deployment_rules(rules: list[Rule], resolve: Callable[[str], str]) -> None:
    turn = next(_turns)
    # Before the lock: a vault may be slow to answer, and every note of a value waits for it.
    _load("", rules, _resolved(rules, resolve), {}, (), turn)


def set_org(
    org_id: str,
    rules: list[Rule],
    secrets: dict[str, str],
    resolve: Callable[[str], str],
    *,
    server_references: bool = True,
) -> None:
    """The org's own rules and the secrets its model can reach (name -> value). A held org
    (``server_references`` False) has no ``${env:...}`` reference resolved."""
    turn = next(_turns)
    # Before the lock, as set_deployment_rules'.
    references = _resolved(rules, resolve, server_references=server_references)
    values = {
        part: f"{AUTO}:{name}"
        for name, value in secrets.items()
        for part in [*credential_parts(value), value]
    }
    _load(org_id, rules, references, values, secrets, turn)
    _exceeded.pop(org_id, None)


def described(org_id: str) -> dict:
    """What the Redaction page shows: every rule, by source; the automatic rule by name only."""
    state = _state
    shared, own = state.scopes[""], state.scopes.get(org_id, _Scope())
    resolved = {*shared.references.values(), *own.references.values()}
    unresolved = [
        r.name
        for r in [*shared.rules, *own.rules]
        if r.reference is not None and r.name not in resolved
    ]
    return {
        "builtins": [r.as_dict() for r in (*BUILTINS, CREDENTIAL_FIELD)],
        "deployment": [r.as_dict() for r in shared.rules],
        "org": [r.as_dict() for r in own.rules],
        "automatic": list(own.secret_names),
        "resolved_at_use": _resolved_at_use(own) + _resolved_at_use(shared),
        "unresolved": unresolved,
        "exceeded": sorted(_exceeded.get(org_id, set())),
    }


def _resolved_at_use(scope: _Scope) -> int:
    """How many values are held from their use, the server's own live credentials apart."""
    return sum(any(claim[0] != "slot" for claim in entry.claims) for entry in scope.noted.values())


def reset() -> None:
    """Forget every rule but the built-ins (test isolation)."""
    global _state
    with _lock:
        _state = BUILTINS_ONLY
        _forget_statements(_state)
        _exceeded.clear()
