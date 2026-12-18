# Copyright (c) 2026 Kenneth Stott
# Canary: 200f8270-fb3a-4b2c-bee8-c8ea9dfa6439
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which of central redaction's two classes a credential is of (REQ-2087). The one place that says.

- A long random one is replaced wherever its text appears.
- One that is short, is digits alone, is a common word or words, or equals its own user name is replaced only
  where a credential stands (:mod:`provisa.security.credential_positions`). Its text is also what
  people write and name things by, and a reader of an error who could have any word tested against
  it would learn it.

A value is classed when it is registered, never as a message is written. Its length and its words
are asked here (:func:`is_guessable`); its own user name is known only to what registers the two
together, which says so there. A value that is not certainly of the second class is of the first: a
word beside a digit, a word no dictionary lists."""

# Requirements: REQ-2087

from __future__ import annotations

import functools
import gzip
import re
from pathlib import Path

_WORDS = Path(__file__).parent / "data" / "words.txt.gz"

#: A value of fewer characters than this is short.
SHORT = 8
#: The longest word looked for; the dictionary lists none longer but a few chemicals.
_LONGEST_WORD = 20
#: A phrase longer than this is nobody's guess.
_LONGEST_PHRASE = 128

#: Digits alone, of any length: a date, a phone number, a PIN (REQ-2087, amended 2026-12-14).
_DIGITS = re.compile(r"[0-9]+")
#: Letters alone, or with spaces, dots, hyphens and underscores between them.
_PHRASE = re.compile(r"[A-Za-z]+(?:[ ._\-]+[A-Za-z]+)*")
#: A run of letters as words are written: all lower case, all upper case, or each with a capital.
_CASED = re.compile(r"[A-Z]?[a-z]+(?:[A-Z][a-z]*)*|[A-Z]+|(?:[A-Z][a-z]*)+")
_PIECE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[A-Z]")

#: Common words the dictionary's tables leave out, as they have no other form; the dictionary's
#: own entries of one or two letters are abbreviations and are not used.
_FUNCTION_WORDS = """
a an and any are as at be but by can could do does for from go he her here him his how i if in
into is it its let many me my no not of off on or our out she should so than that the their them
then there these they this those to too up us was we were what when where which who why will with
would you your
"""
#: Names of databases and services, and the logins and passwords their defaults are made of.
_DEFAULTS = """
admin airflow analytics api app asdfgh asdfghjkl bigquery cassandra changeit clickhouse config
databricks db demo dev duckdb elastic elasticsearch grafana kafka keycloak localhost login mariadb
minio mongo mongodb mssql mysql opensearch oracle passwd postgres postgresql presto prod provisa
qwerty qwertyuiop readonly readwrite redis redshift root salesforce servicenow singlestore
snowflake sql sqlite sqlserver superset superuser svc sys sysadmin temp tmp trino username vertica
zxcvbn zxcvbnm
"""


@functools.cache
def _words() -> frozenset[str]:
    """The English words of ``data/words.txt.gz`` (scripts/gen_credential_words.py), with the two
    lists above. The file is the product's own: a credential is registered in a data quality
    checker's environment too, where no dictionary package is installed."""
    listed = gzip.decompress(_WORDS.read_bytes()).decode("ascii").split("\n")
    return frozenset({*listed, *_FUNCTION_WORDS.split(), *_DEFAULTS.split()})


def _is_words(letters: str) -> bool:
    """Whether ``letters``, all lower case, is words written one after the other."""
    words = _words()
    ends = [True] + [False] * len(letters)  # whether words end at each offset
    for end in range(1, len(letters) + 1):
        ends[end] = any(
            ends[start] and letters[start:end] in words
            for start in range(max(0, end - _LONGEST_WORD), end)
        )
    return ends[-1]


def is_guessable(value: str) -> bool:
    """Whether ``value`` is short, is digits alone, or is certainly a common word or words."""
    if len(value) < SHORT or _DIGITS.fullmatch(value) is not None:
        return True
    if len(value) > _LONGEST_PHRASE or _PHRASE.fullmatch(value) is None:
        return False
    for run in re.findall(r"[A-Za-z]+", value):
        if _CASED.fullmatch(run) is None:
            return False
        if not all(_is_words(piece.lower()) for piece in _PIECE.findall(run)):
            return False
    return True
