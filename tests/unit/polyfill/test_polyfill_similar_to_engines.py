# Copyright (c) 2026 Kenneth Stott
# Canary: 8e3f5a17-2c94-4b6d-a1e8-7d0c39b5f24e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SIMILAR TO on DuckDB, Trino, MySQL and Snowflake (REQ-2236).

The statement was sent as written: DuckDB read the pattern as a full regular expression, so
'apple' SIMILAR TO '(a|c)%' was false where PostgreSQL says true, and Trino, MySQL and Snowflake
have no SIMILAR TO. Each engine now matches the ARE PostgreSQL writes of the pattern
(are_re2.similar_to), anchored at both ends, or the statement is refused by name."""

# Requirements: REQ-2236

from __future__ import annotations

import duckdb
import pytest

from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile

#: (statement, PostgreSQL 17's answer)
ANSWERED = [
    ("SELECT 'apple' SIMILAR TO '(a|c)%' AS v", True),
    ("SELECT 'cat' SIMILAR TO '(a|c)%' AS v", True),
    ("SELECT 'bat' SIMILAR TO '(a|c)%' AS v", False),
    ("SELECT 'ABC' SIMILAR TO '%B%' AS v", True),
    ("SELECT 'abc' SIMILAR TO 'a_c' AS v", True),
    ("SELECT 'abc' SIMILAR TO 'a.c' AS v", False),
    ("SELECT 'a.c' SIMILAR TO 'a.c' AS v", True),
    ("SELECT 'abc' SIMILAR TO 'b' AS v", False),
    ("SELECT 'abc' NOT SIMILAR TO 'b' AS v", True),
    ("SELECT 'a%' SIMILAR TO 'a\\%' AS v", True),
    ("SELECT 'ab' SIMILAR TO 'a\\%' AS v", False),
    ("SELECT 'a%' SIMILAR TO 'a#%' ESCAPE '#' AS v", True),
    ("SELECT 'a_' SIMILAR TO 'a#_' ESCAPE '#' AS v", True),
    ("SELECT 'ab' NOT SIMILAR TO 'a#_' ESCAPE '#' AS v", True),
    ("SELECT 'aaa' SIMILAR TO 'a{3}' AS v", True),
    ("SELECT 'abab' SIMILAR TO '(ab)+' AS v", True),
    ("SELECT 'a^b' SIMILAR TO 'a^b' AS v", True),
    ("SELECT 'a$' SIMILAR TO 'a$' AS v", True),
    ("SELECT '7x' SIMILAR TO '[[:digit:]]%' AS v", True),
    ("SELECT E'a\\nb' SIMILAR TO 'a_b' AS v", True),
    ("SELECT E'abc\\n' SIMILAR TO 'abc' AS v", False),
    ("SELECT 'abc' SIMILAR TO 'a#\"b#\"c' ESCAPE '#' AS v", True),
    ("SELECT NULL::text SIMILAR TO 'a' AS v", None),
    ("SELECT 'a' SIMILAR TO NULL::text AS v", None),
    ("SELECT 'a' SIMILAR TO 'a' ESCAPE NULL AS v", None),
]


@pytest.mark.parametrize(("sql", "want"), ANSWERED)
def test_duckdb_answers_postgresql_s(sql, want):
    written = transpile(sql, "duckdb", generated=False)
    assert "SIMILAR" not in written.upper(), written
    assert duckdb.connect().execute(written).fetchone()[0] == want, written


#: (statement, the form written on Trino and on MySQL): the anchored ARE PostgreSQL writes, in
#: Java's and ICU's syntax, which read the forms written here as RE2 does.
WRITTEN = [
    (
        "SELECT x SIMILAR TO '(a|c)%' AS v FROM t",
        "(?s:\\A(?:(?:a|c).*)\\z)",
    ),
    ("SELECT x SIMILAR TO 'a#%' ESCAPE '#' AS v FROM t", "(?s:\\A(?:a\\x{25})\\z)"),
    ("SELECT x SIMILAR TO '[[:digit:]]_' AS v FROM t", "(?s:\\A(?:[0-9].)\\z)"),
    ("SELECT x SIMILAR TO '[[:xdigit:]]' AS v FROM t", "(?s:\\A(?:[0-9A-Fa-f])\\z)"),
]


@pytest.mark.parametrize(("sql", "pattern"), WRITTEN)
def test_trino_matches_the_anchored_are(sql, pattern):
    written = transpile(sql, "trino", generated=False)
    assert written == f"SELECT REGEXP_LIKE(x, '{pattern}') AS v FROM t", written


@pytest.mark.parametrize(("sql", "pattern"), WRITTEN)
def test_mysql_matches_the_anchored_are_case_sensitively(sql, pattern):
    written = transpile(sql, "mysql", generated=False)
    # MySQL's string literal reads a backslash as an escape: each is doubled.
    said = pattern.replace("\\", "\\\\")
    assert written == f"SELECT REGEXP_LIKE(x, '{said}', 'c') AS v FROM t", written


@pytest.mark.parametrize("dialect", ["trino", "mysql"])
def test_not_similar_is_the_negated_match(dialect):
    written = transpile("SELECT x NOT SIMILAR TO 'b' FROM t", dialect, generated=False)
    assert written.startswith("SELECT NOT REGEXP_LIKE(x, "), written


#: (statement, dialect, what the refusal names)
REFUSED = [
    ("SELECT x SIMILAR TO y FROM t", "duckdb", "SIMILAR TO of a pattern that is no literal"),
    ("SELECT x SIMILAR TO y FROM t", "trino", "SIMILAR TO of a pattern that is no literal"),
    ("SELECT x SIMILAR TO y FROM t", "mysql", "SIMILAR TO of a pattern that is no literal"),
    ("SELECT x SIMILAR TO '[[:alpha:]]%' FROM t", "duckdb", "a locale's class"),
    ("SELECT x SIMILAR TO '[[:alpha:]]%' FROM t", "trino", "a locale's class"),
    ("SELECT x SIMILAR TO '\\w%' FROM t", "mysql", "a locale's class"),
    ("SELECT x SIMILAR TO '[\\D]' FROM t", "mysql", "SIMILAR TO of a complemented class"),
    ("SELECT x SIMILAR TO '[\\D]' FROM t", "trino", "SIMILAR TO of a complemented class"),
    ("SELECT x SIMILAR TO 'a' FROM t", "snowflake", "SIMILAR TO has no form on snowflake"),
]


@pytest.mark.parametrize(("sql", "dialect", "why"), REFUSED)
def test_what_has_no_exact_form_is_refused_by_name(sql, dialect, why):
    with pytest.raises(FunctionRefused) as refused:
        transpile(sql, dialect, generated=False)
    assert refused.value.sqlstate == "0A000"
    assert why in str(refused.value), str(refused.value)
    assert dialect in str(refused.value), str(refused.value)


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "mysql"])
def test_a_pattern_postgresql_rejects_raises_its_error(dialect):
    with pytest.raises(FunctionRefused) as refused:
        transpile("SELECT x SIMILAR TO 'a' ESCAPE 'ab' FROM t", dialect, generated=False)
    assert refused.value.sqlstate == "22025", str(refused.value)
