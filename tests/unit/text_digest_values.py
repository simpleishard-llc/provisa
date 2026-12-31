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
from urllib.parse import quote

HASHES = ("MD5", "SHA1", "SHA256", "SHA384", "SHA512")
ENCODE_FOR_URI = "ENCODE_FOR_URI"
FUNCTIONS = (*HASHES, ENCODE_FOR_URI)

#: The W3C suite's own (abc, 食べ物, 👪 and its family), then what engines differ in: the empty
#: text, a text an engine may read as bytes' input or an escape, every ASCII character a form's
#: encoding treats apart, and texts whose digests begin or end with a zero byte.
TEXTS: tuple[str, ...] = (
    "abc",
    "食べ物",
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
