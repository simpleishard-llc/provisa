# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9c4a57-61de-4f0a-9f3e-2d8b7c15a640
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The texts SPARQL's hash functions and ENCODE_FOR_URI are replayed over on each engine
(REQ-2135), and what each answers: Python's hashlib over the text's UTF-8, and RFC 3986
percent-encoding. Read by tests/unit/test_text_digests.py and
tests/integration/test_text_digests_on_engines.py."""

# Requirements: REQ-2135

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from urllib.parse import quote

from provisa.compiler.sql_literals import sql_literal
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile

HASHES = ("MD5", "SHA1", "SHA256", "SHA384", "SHA512")
ENCODE_FOR_URI = "ENCODE_FOR_URI"
FUNCTIONS = (*HASHES, ENCODE_FOR_URI)

#: The W3C suite's own (its functions/data.ttl and hash-unicode.ttl, 👪 and its family), then what engines differ in: the empty
#: text, a text an engine may read as bytes' input or an escape, every ASCII character a form's
#: encoding treats apart, and texts whose digests begin or end with a zero byte.
TEXTS: tuple[str, ...] = (
    "abc",
    "食",
    "食べ物",
    "foo",
    "BAZ",
    "100%",
    "👪",
    "👨‍👩‍👧‍👦",
    "é",
    "",
    " a  b ",
    r"\x41",
    r"a\nb\\c",
    "a\nb\tc",
    "http://example.org/a b?c=d&e=f#g",
    "AZaz09-._~",
    "!\"#$%&'()*+,/:;<=>?@[\\]^`{|}",
    "%20",
    *("v787", "v407", "v68", "v223", "v2"),  # 00... of MD5, SHA1, SHA256, SHA384, SHA512
    *("v250", "v196", "v65", "v1082", "v556"),  # ...00 of each
)


def expected(function: str, text: str | None) -> str | None:
    if text is None:
        return None
    if function == ENCODE_FOR_URI:
        return quote(text, safe="-._~")
    return hashlib.new(function.lower(), text.encode("utf-8")).hexdigest()


def call(function: str, argument: str) -> str:
    """``function`` of ``argument`` as the semantic SQL holds it (provisa.transpiler.digests)."""
    if function == ENCODE_FOR_URI:
        return f"provisa_uri_encode({argument})"
    return f"provisa_text_hash({argument}, '{function.lower()}')"


def refused_and_wrong(
    run: Callable[[str], list[tuple]],
    dialect: str,
    product: str | None = None,
    texts: Sequence[str | None] = (*TEXTS, None),
    relation: str | None = None,
) -> tuple[list[str], dict[str, str]]:
    """The functions ``dialect`` (``product``, its engine kind) refuses by name, and what each it
    writes answers wrong when ``run`` there: of each text, a literal of the statement or, given a
    ``relation``, its column v, by its key k (the text's place in ``texts``)."""
    refused, wrong = [], {}
    for function in FUNCTIONS:
        try:
            transpile(f"SELECT {call(function, 'v')} AS h FROM t", dialect, generated=True, engine_kind=product)  # fmt: skip
        except FunctionRefused as refusal:
            assert function in str(refusal)
            refused.append(function)
            continue
        want = {k: expected(function, text) for k, text in enumerate(texts)}
        try:
            got: dict[int, str | None] = {}
            for k, text in enumerate(texts):
                if relation is not None:
                    break
                literal = "CAST(NULL AS VARCHAR)" if text is None else sql_literal(text, "postgres")
                sql = f"SELECT {call(function, 't.v')} AS h FROM (SELECT {literal} AS v) AS t"
                [(got[k],)] = run(transpile(sql, dialect, generated=True, engine_kind=product))
            if relation is not None:
                sql = f"SELECT k, {call(function, 'v')} AS h FROM {relation}"
                got = {k: h for k, h in run(transpile(sql, dialect, generated=True, engine_kind=product))}  # fmt: skip
        except Exception as error:  # noqa: BLE001 -- every function is reported, not the first
            wrong[function] = f"{type(error).__name__}: {str(error)[:300]}"
            continue
        if got != want:
            wrong[function] = str({texts[k]: (got.get(k), h) for k, h in want.items() if got.get(k) != h})  # fmt: skip
    return refused, wrong
