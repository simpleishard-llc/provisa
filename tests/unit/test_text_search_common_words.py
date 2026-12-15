# Copyright (c) 2026 Kenneth Stott
# Canary: 826d1411-7133-48ba-b46f-b136a7f981ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: a keyword search leaves common words out, in every language the UI ships; a search
made only of common words still searches by them."""

# Requirements: REQ-2282

from __future__ import annotations

from pathlib import Path

import pytest
from sqlglot import exp

from provisa.core.pg_tsearch_english import STOP_WORDS
from provisa.vector.common_words import BY_LANGUAGE, COMMON_WORDS
from provisa.vector.text_embedding import Companion
from provisa.vector.text_search import SearchColumn, _keyword_read, words

_LOCALES = Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "i18n" / "locales"


def test_every_ui_language_has_its_common_words():
    shipped = {p.stem.split("-")[0] for p in _LOCALES.glob("*.json")}
    assert shipped, _LOCALES
    assert shipped <= set(BY_LANGUAGE)
    assert all(BY_LANGUAGE[lang] for lang in shipped)


def test_english_is_postgres_english_stop_list():
    assert BY_LANGUAGE["en"] is STOP_WORDS


def test_english_common_words_are_left_out():
    assert words("What is the refund policy for these orders?") == ["refund", "policy", "orders"]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Welche Regeln gelten für alle Rückgaben", ["regeln", "gelten", "rückgaben"]),
        ("Cuál es la política para devoluciones", ["cuál", "política", "devoluciones"]),
        ("Quelle est la politique pour nous", ["politique"]),
        ("Qual é a política para devoluções", ["política", "devoluções"]),
        ("Quale politica abbiamo per i resi", ["politica", "resi"]),
        ("Wat is het beleid voor alles", ["beleid"]),
        ("Какая политика будет для возвратов", ["политика", "возвратов"]),
        ("מה המדיניות אולי של החברה", ["המדיניות", "החברה"]),
        ("क्या अपनी नीति बदलेगी", ["क्या", "नीति", "बदलेगी"]),
        ("あるいは 契約書", ["契約書"]),
        ("一方面 合同条款", ["合同条款"]),
    ],
)
def test_each_languages_common_words_are_left_out(question, expected):
    assert words(question) == expected


def test_a_word_with_combining_marks_is_one_word():
    # Devanagari vowel signs are marks, not letters: the word is not cut at them.
    assert words("नीति") == ["नीति"]


def test_a_question_of_common_words_only_searches_by_them():
    assert words("What is the") == ["what", "the"]
    assert words("what what THE") == ["what", "the"]


def test_short_words_stay_out():
    assert words("is a") == []


def test_every_common_word_list_is_lowercase_words():
    for word in COMMON_WORDS:
        assert word == word.lower(), word
        assert words(word + " zzzunique") == ["zzzunique"] or len(word) < 3, word


def _column() -> SearchColumn:
    companion = Companion(table_id=1, domain_id="d", table_name="notes", column_name="body")
    return SearchColumn(
        companion=companion,
        domain="d",
        table="notes",
        column="body",
        table_ref=exp.to_table("notes"),
        column_sql=exp.column("body"),
        key_sql=(exp.column("id"),),
        state="plain",
        source="src",
    )


def test_the_keyword_read_takes_no_common_word():
    sql = _keyword_read(_column(), words("what is the refund policy"), 10).sql(dialect="postgres")
    assert "'%refund%'" in sql
    assert "'%policy%'" in sql
    assert "%what%" not in sql
    assert "%the%" not in sql
