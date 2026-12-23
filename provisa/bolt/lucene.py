# Copyright (c) 2026 Kenneth Stott
# Canary: 3087e8d9-e51b-4c12-94b8-4d645648af40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Lucene query syntax a Neo4j full-text query string is written in, read for Provisa's own
text search (REQ-2167, amended 2026-12-22: Bloom and Linkurious).

Read here, as Lucene's classic query parser reads it (its default operator OR):

* terms (``graph``), phrases (``"knowledge graph"``), escapes (``\\:``);
* ``AND`` / ``&&``, ``OR`` / ``||``, ``NOT`` / ``!``, and the ``+`` (required) and ``-``
  (prohibited) prefixes; groups in parentheses;
* wildcards in a term (``gra*``, ``gr?ph``);
* ``field:term``, ``field:"a phrase"`` and ``field:(a group)``;
* a boost (``^2``) and a fuzzy or proximity mark (``~``, ``~0.8``, ``"a b"~3``), read and not
  used: Provisa's search ranks by its own score.

A range (``[a TO b]``, ``{a TO b}``) is refused by name. Anything Lucene's parser cannot read is
:class:`LuceneSyntaxError`, worded as Lucene words it (``Cannot parse '<query>': ...``).

How a query maps onto Provisa's text search (:func:`question`, :func:`admits`): every word of a
clause that is not prohibited is the question asked of the search, which ranks the rows; each
required clause must hold of a row and no prohibited clause may (a term is a word of the
property's text, compared without case; a phrase its words in order; ``field:`` names the one
property). A clause that is neither ranks the rows and does not filter them.
"""

# Requirements: REQ-2167

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

MUST = "MUST"
SHOULD = "SHOULD"
MUST_NOT = "MUST_NOT"

_WORD_RE = re.compile(r"\w+", re.UNICODE)
# A character that ends a bare term: whitespace and Lucene's syntax characters.
_SPECIAL = set(' \t\r\n()[]{}"^~:+-!&|\\')
# What may follow a term's first character within it, though it starts a clause elsewhere: a
# hyphen and a plus (Lucene's _TERM_CHAR). An escape may stand anywhere in a term.
_IN_TERM = set("+-")


class LuceneSyntaxError(ValueError):
    """A query string Lucene's parser cannot read."""

    def __init__(self, query: str, detail: str) -> None:
        super().__init__(f"Cannot parse '{query}': {detail}")


class LuceneUnsupported(ValueError):
    """Lucene syntax that is read and not answered (a range), refused by name."""


@dataclass(frozen=True)
class Term:
    text: str  # lowercased; may hold * and ?
    field: str | None = None

    @property
    def wildcard(self) -> bool:
        return "*" in self.text or "?" in self.text


@dataclass(frozen=True)
class Phrase:
    words: tuple[str, ...]  # lowercased
    field: str | None = None


@dataclass(frozen=True)
class Group:
    clauses: tuple[tuple[str, "Node"], ...]  # (occur, node)


Node = Term | Phrase | Group


@dataclass(frozen=True)
class _Tok:
    kind: str  # TERM, PHRASE, AND, OR, NOT, PLUS, MINUS, LPAREN, RPAREN, COLON, MOD, RANGE
    text: str
    at: int  # 1-based column


def _lex(query: str) -> list[_Tok]:
    toks: list[_Tok] = []
    i, n = 0, len(query)
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        col = i + 1
        two = query[i : i + 2]
        if two in ("&&", "||"):
            toks.append(_Tok("AND" if two == "&&" else "OR", two, col))
            i += 2
            continue
        if ch in "()":
            toks.append(_Tok("LPAREN" if ch == "(" else "RPAREN", ch, col))
            i += 1
            continue
        if ch == ":":
            toks.append(_Tok("COLON", ch, col))
            i += 1
            continue
        if ch in "+-!":
            toks.append(_Tok({"+": "PLUS", "-": "MINUS", "!": "NOT"}[ch], ch, col))
            i += 1
            continue
        if ch in "[{":
            close = min((k for k in (query.find("]", i), query.find("}", i)) if k >= 0), default=-1)
            if close < 0:
                raise LuceneSyntaxError(query, f'Encountered "<EOF>" at line 1, column {n}.')
            toks.append(_Tok("RANGE", query[i : close + 1], col))
            i = close + 1
            continue
        if ch in "]}":
            raise LuceneSyntaxError(query, f'Encountered "{ch}" at line 1, column {col}.')
        if ch in "^~":
            j = i + 1
            while j < n and (query[j].isdigit() or query[j] == "."):
                j += 1
            if ch == "^" and j == i + 1:
                raise LuceneSyntaxError(query, f'Encountered "^" at line 1, column {col}.')
            toks.append(_Tok("MOD", query[i:j], col))
            i = j
            continue
        if ch == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and query[j] != '"':
                if query[j] == "\\" and j + 1 < n:
                    buf.append(query[j + 1])
                    j += 2
                    continue
                buf.append(query[j])
                j += 1
            if j >= n:
                raise LuceneSyntaxError(
                    query,
                    f"Lexical error at line 1, column {n + 1}.  Encountered: <EOF> after "
                    f": {query[i:]!r}",
                )
            toks.append(_Tok("PHRASE", "".join(buf), col))
            i = j + 1
            continue
        buf = []
        j = i
        while j < n and (
            query[j] not in _SPECIAL or query[j] == "\\" or (j > i and query[j] in _IN_TERM)
        ):
            if query[j] == "\\":
                if j + 1 >= n:
                    raise LuceneSyntaxError(
                        query,
                        f"Lexical error at line 1, column {n + 1}.  Encountered: <EOF> "
                        "after a backslash",
                    )
                buf.append(query[j + 1])
                j += 2
                continue
            buf.append(query[j])
            j += 1
        if j == i:
            raise LuceneSyntaxError(query, f'Encountered "{ch}" at line 1, column {col}.')
        text = "".join(buf)
        kind = {"AND": "AND", "OR": "OR", "NOT": "NOT"}.get(text, "TERM")
        toks.append(_Tok(kind, text, col))
        i = j
    return toks


class _Parser:
    def __init__(self, query: str) -> None:
        self.query = query
        self.toks = _lex(query)
        self.pos = 0

    def _peek(self) -> _Tok | None:
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def _fail(self, tok: _Tok | None) -> LuceneSyntaxError:
        if tok is None:
            return LuceneSyntaxError(
                self.query, f'Encountered "<EOF>" at line 1, column {len(self.query)}.'
            )
        return LuceneSyntaxError(
            self.query, f'Encountered "{tok.text}" at line 1, column {tok.at}.'
        )

    def parse(self) -> Group:
        if not self.toks:
            raise LuceneSyntaxError(self.query, 'Encountered "<EOF>" at line 1, column 0.')
        group = self._query(top=True)
        if self._peek() is not None:
            raise self._fail(self._peek())
        return group

    def _query(self, top: bool) -> Group:
        """Clauses joined by AND/OR (Lucene's classic reading: a conjunction makes the clauses on
        each side of an AND required, unless prohibited)."""
        clauses: list[list] = []  # [occur, node, explicit]
        conj: str | None = None
        while True:
            tok = self._peek()
            if tok is None or tok.kind == "RPAREN":
                if conj is not None or not clauses:
                    raise self._fail(tok)
                break
            if tok.kind in ("AND", "OR"):
                if not clauses or conj is not None:
                    raise self._fail(tok)
                conj = tok.kind
                self.pos += 1
                continue
            occur, node = self._clause()
            if conj == "AND":
                if clauses[-1][0] == SHOULD:
                    clauses[-1][0] = MUST
                if occur == SHOULD:
                    occur = MUST
            clauses.append([occur, node])
            conj = None
        if not top and not clauses:
            raise self._fail(self._peek())
        return Group(tuple((o, n) for o, n in clauses))

    def _clause(self) -> tuple[str, Node]:
        tok = self._peek()
        assert tok is not None
        occur = SHOULD
        if tok.kind in ("PLUS", "MINUS", "NOT"):
            occur = {"PLUS": MUST, "MINUS": MUST_NOT, "NOT": MUST_NOT}[tok.kind]
            self.pos += 1
            tok = self._peek()
            if tok is None or tok.kind not in ("TERM", "PHRASE", "LPAREN", "RANGE"):
                raise self._fail(tok)
        field = None
        nxt = self.toks[self.pos + 1] if self.pos + 1 < len(self.toks) else None
        if tok.kind == "TERM" and nxt is not None and nxt.kind == "COLON":
            field = tok.text
            self.pos += 2
            tok = self._peek()
            if tok is None or tok.kind not in ("TERM", "PHRASE", "LPAREN", "RANGE"):
                raise self._fail(tok)
        node = self._atom(field)
        while (mod := self._peek()) is not None and mod.kind == "MOD":
            self.pos += 1
        return occur, node

    def _atom(self, field: str | None) -> Node:
        tok = self._peek()
        assert tok is not None
        self.pos += 1
        if tok.kind == "RANGE":
            raise LuceneUnsupported(
                f"Cannot parse '{self.query}': the range query {tok.text} is not answered by "
                "Provisa's text search"
            )
        if tok.kind == "TERM":
            return Term(tok.text.lower(), field)
        if tok.kind == "PHRASE":
            words = tuple(w.lower() for w in _WORD_RE.findall(tok.text))
            return Phrase(words, field)
        if tok.kind == "LPAREN":
            inner = self._query(top=False)
            close = self._peek()
            if close is None or close.kind != "RPAREN":
                raise self._fail(close)
            self.pos += 1
            if field is None:
                return inner
            return Group(tuple((o, _with_field(n, field)) for o, n in inner.clauses))
        raise self._fail(tok)


def _with_field(node: Node, field: str) -> Node:
    if isinstance(node, Term):
        return Term(node.text, node.field or field)
    if isinstance(node, Phrase):
        return Phrase(node.words, node.field or field)
    return Group(tuple((o, _with_field(n, field)) for o, n in node.clauses))


def parse(query: str) -> Group:
    """``query`` read as Lucene's classic query parser reads it; :class:`LuceneSyntaxError` when
    it cannot be, :class:`LuceneUnsupported` for a range."""
    return _Parser(query).parse()


def _words(node: Node, prohibited: bool) -> list[str]:
    if isinstance(node, Term):
        if prohibited:
            return []
        return [w for w in _WORD_RE.findall(node.text.replace("*", " ").replace("?", " ")) if w]
    if isinstance(node, Phrase):
        return [] if prohibited else list(node.words)
    out: list[str] = []
    for occur, child in node.clauses:
        out.extend(_words(child, prohibited or occur == MUST_NOT))
    return out


def question(query: Group) -> str:
    """The words the search is asked: those of every clause not prohibited, in order, each once."""
    seen: dict[str, None] = {}
    for w in _words(query, False):
        seen.setdefault(w, None)
    return " ".join(seen)


def _tokens(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


def _term_in(term: Term, tokens: list[str]) -> bool:
    """A term holds of a text holding its word; a term the analyzer splits into several words
    (``well-known``) holds where they stand in order, as Lucene reads it."""
    if term.wildcard:
        return any(fnmatch.fnmatchcase(t, term.text) for t in tokens)
    return _phrase_in(tuple(_tokens(term.text)), tokens)


def _phrase_in(words: tuple[str, ...], tokens: list[str]) -> bool:
    if not words:
        return False
    width = len(words)
    return any(tuple(tokens[i : i + width]) == words for i in range(len(tokens) - width + 1))


def _texts(field: str | None, doc: dict[str, str]) -> list[list[str]]:
    if field is None:
        return [_tokens(v) for v in doc.values()]
    return [_tokens(doc[field])] if field in doc else []


def matches(node: Node, doc: dict[str, str]) -> bool:
    """Whether ``node`` holds of a row whose indexed properties are ``doc`` (property to text), as
    Lucene's boolean reading has it."""
    if isinstance(node, Term):
        return any(_term_in(node, tokens) for tokens in _texts(node.field, doc))
    if isinstance(node, Phrase):
        return any(_phrase_in(node.words, tokens) for tokens in _texts(node.field, doc))
    musts = [n for o, n in node.clauses if o == MUST]
    shoulds = [n for o, n in node.clauses if o == SHOULD]
    if any(matches(n, doc) for o, n in node.clauses if o == MUST_NOT):
        return False
    if not all(matches(n, doc) for n in musts):
        return False
    return bool(musts) or not shoulds or any(matches(n, doc) for n in shoulds)


def admits(query: Group, doc: dict[str, str]) -> bool:
    """Whether a row the search ranked is kept: every required clause holds of it and no
    prohibited one does. The other clauses rank the rows and filter none."""
    for occur, node in query.clauses:
        if occur == MUST and not matches(node, doc):
            return False
        if occur == MUST_NOT and matches(node, doc):
            return False
    return True
