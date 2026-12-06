# Copyright (c) 2026 Kenneth Stott
# Canary: a9e7dc75-8b86-4578-83b4-7be37f997f44
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 NORMALIZATION: each entity declares its rules once, a column may add formatting but
not change meaning, and values are normalized before they are compared. The rules are one SQL
expression run on the serving engine; the same expression gives the same answer on DuckDB."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.normalize import (
    MEANING_RULES,
    RULES,
    UnknownRule,
    effective_rules,
    normalize_expr,
    validate_rules,
)
from provisa.transpiler.transpile import transpile


def _normalized(rules, dialect: str = "duckdb") -> str:
    """Column ``v`` normalized by ``rules``, as ``dialect`` writes the tree."""
    return transpile(normalize_expr(exp.column("v", quoted=True), rules), dialect, generated=False)


def _run(expr_sql: str, value: str | None) -> str | None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t (v VARCHAR)")
    con.execute("INSERT INTO t VALUES (?)", [value])
    row = con.execute(f"SELECT {expr_sql} FROM t").fetchone()
    assert row is not None
    return row[0]


@pytest.mark.parametrize(
    ("rules", "raw", "expected"),
    [
        (("trim", "lowercase"), "  Bob@X.com ", "bob@x.com"),
        (("lowercase",), "bob@x.com", "bob@x.com"),
        (("strip_punctuation",), "12-345.678/9", "123456789"),
        (("collapse_whitespace",), "a   b \t c", "a b c"),
        (("digits_only",), "+1 (555) 010-9999", "15550109999"),
        (("e164",), "+1 (555) 010-9999", "+15550109999"),
        ((), "Same", "Same"),
    ],
)
def test_each_rule_normalizes_on_the_engine(rules, raw, expected):
    assert _run(_normalized(rules), raw) == expected


def test_e164_without_a_country_code_matches_nothing():
    # E.164 needs a leading + and a country code: a bare national number is no E.164 number, so
    # it normalizes to NULL and links to nothing rather than to a guessed country.
    assert _run(_normalized(("e164",)), "555 010 9999") is None


def test_null_stays_null():
    assert _run(_normalized(("trim", "lowercase")), None) is None


def test_an_unknown_rule_is_refused_by_name():
    with pytest.raises(UnknownRule, match="soundex"):
        validate_rules(["lowercase", "soundex"])


def test_rules_apply_in_one_canonical_order_whatever_the_declared_order():
    a = _normalized(("lowercase", "trim"))
    b = _normalized(("trim", "lowercase"))
    assert a == b


def test_a_column_adds_formatting_but_keeps_the_entitys_meaning():
    # The entity lowercases; a column strips punctuation first. Both apply.
    assert effective_rules(("lowercase",), ("strip_punctuation",)) == (
        "strip_punctuation",
        "lowercase",
    )


def test_a_column_may_not_declare_a_meaning_rule():
    meaning = sorted(MEANING_RULES)[0]
    with pytest.raises(UnknownRule, match="meaning"):
        effective_rules(("trim",), (meaning,))


def test_every_rule_is_known():
    assert MEANING_RULES <= RULES


def test_rules_reach_trino_through_provisas_transpiler():
    # REQ-2281: one expression on every engine. PostgreSQL's 'g' flag is not Trino's (its
    # regexp_replace replaces every match already); a raw sqlglot transpile leaves it in.
    sql = _normalized(("collapse_whitespace", "strip_punctuation"), "trino")
    assert "'g'" not in sql
    assert "REGEXP_REPLACE" in sql.upper()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Alphabet Inc.", "alphabet"),
        ("AT&T Inc.", "att"),
        # A name in another script keeps its letters: it is a name, never NULL.
        ("トヨタ自動車株式会社", "トヨタ自動車株式会社"),
        ("Газпром PJSC", "газпром pjsc"),
        # Its Latin legal suffix drops as an ASCII name's does, and nothing else of it does.
        ("トヨタ Inc", "トヨタ"),
        # Accented Latin letters fold to their plain letter, composed or decomposed.
        ("Société Générale SA", "societe generale"),
        ("Société Générale", "societe generale"),
        ("ÖBB AG", "obb"),
        ("Ørsted A/S", "orsted as"),
        ("Straße GmbH", "strasse"),
        # CJK and fullwidth punctuation drops as ASCII punctuation does.
        ("「株式会社」トヨタ！", "株式会社トヨタ"),
        ("---", None),
    ],
)
def test_fold_name_keeps_every_scripts_letters(raw, expected):
    assert _run(_normalized(("trim", "fold_name")), raw) == expected


def test_names_in_other_scripts_sharing_a_suffix_stay_different():
    # Before: both folded to 'inc', so two unrelated companies compared equal by name.
    fold = _normalized(("trim", "fold_name"))
    assert _run(fold, "トヨタ Inc") != _run(fold, "中国银行 Inc")
    assert _run(fold, "Газпром PJSC") != _run(fold, "Лукойл PJSC")
