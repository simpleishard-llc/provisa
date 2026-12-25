# Copyright (c) 2026 Kenneth Stott
# Canary: 1f7c2b9e-3a4d-4e8f-b6a1-9d0c5e2f7a84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 PATTERNS and MATCHING: the three kinds of pattern, each keyed to what its mention
links to, matched by spaCy's EntityRuler on token boundaries; a one-word column name only where
its table's name is in the same sentence."""

# Requirements: REQ-2282

from __future__ import annotations


import duckdb
from sqlglot import exp

from provisa.entities.build import identity_expr, node_expr, transpiled
from provisa.entities.text import patterns as pl
from provisa.entities.text.matcher import PhraseMatcher

_PRODUCT = pl.EntityValues(
    name="product",
    rows=(("k-widget", "widget pro", "Widget Pro"),),
    aliases={"wpro": "widget pro"},
    negative_aliases=frozenset({"pro"}),
)
_TERM = pl.GlossaryTerm(31, "Customer", ("Client",))
_CUSTOMERS = pl.SchemaTable(
    7, "customers", None, (("customer_email", None), ("email", None), ("signupDate", "joined"))
)


def _list() -> pl.PatternList:
    return pl.build([_PRODUCT], [_TERM], [_CUSTOMERS])


def _keys(text: str, names: frozenset[str] | None = None) -> dict[tuple[str, str], float]:
    found = PhraseMatcher(_list().narrowed(names)).match(text)
    return {(m.key.kind, m.key.key): m.score for m in found}


# -- the pattern kinds -----------------------------------------------------------------------------


def test_names_split_at_snake_and_camel_case_lowercased():
    assert pl.split_name("customer_email") == ["customer", "email"]
    assert pl.split_name("customerEmail") == ["customer", "email"]
    assert pl.split_name("HTTPStatusCode") == ["http", "status", "code"]


def test_a_name_has_its_singular_and_plural_forms():
    assert pl.forms(["customer", "email"]) == {"customer email": 1.0, "customer emails": 0.9}
    assert pl.forms(["categories"]) == {"categories": 1.0, "category": 0.9}
    assert pl.forms(["box"]) == {"box": 1.0, "boxes": 0.9}


def test_entity_patterns_are_keyed_to_the_hub_key_and_drop_negative_aliases():
    listed = pl.entity_patterns(_PRODUCT)
    by_phrase = {p.phrase: p.key for p in listed}
    assert by_phrase["widget pro"] == pl.PatternKey(pl.ENTITY, "k-widget", entity="product")
    assert by_phrase["wpro"].key == "k-widget"  # an alias stands for its canonical value
    assert "pro" not in by_phrase


def test_an_alias_of_a_value_with_no_hub_row_is_keyed_by_the_key_held_for_that_row():
    aliases = {"gz": "gizmo", "wpro": "widget pro"}
    assert pl.unheld_names(_PRODUCT.rows, _PRODUCT.names, aliases) == ["gizmo"]
    entity = pl.EntityValues(name="product", aliases={"gz": "gizmo"}, unheld={"gizmo": "k-gizmo"})
    (pattern,) = pl.entity_patterns(entity)
    assert pattern.key.key == "k-gizmo"


def test_the_scanner_identifies_a_name_as_the_build_does():
    # REQ-2394: a hub row's identity is the entity and its least node, here the name node.
    node = node_expr("name", None, exp.Literal.string("widget pro"))
    [sql] = transpiled([exp.select(identity_expr("product", node))], "duckdb")
    [(built,)] = duckdb.connect().execute(sql).fetchall()
    assert pl.name_identity("product", "widget pro") == built


def test_term_patterns_are_its_name_and_synonyms_keyed_to_its_id():
    assert {(p.phrase, p.key.key) for p in pl.term_patterns(_TERM)} == {
        ("customer", "31"),
        ("client", "31"),
    }


def test_schema_patterns_key_tables_and_columns_and_mark_one_word_columns():
    listed = pl.schema_patterns(_CUSTOMERS)
    by_phrase: dict[str, set[pl.PatternKey]] = {}
    for p in listed:
        by_phrase.setdefault(p.phrase, set()).add(p.key)
    assert pl.PatternKey(pl.TABLE, "7") in by_phrase["customers"]
    assert pl.PatternKey(pl.TABLE, "7") in by_phrase["customer"]
    email = pl.PatternKey(pl.COLUMN, "7.email", table_id=7, one_word=True)
    assert by_phrase["email"] == {email}
    two = pl.PatternKey(pl.COLUMN, "7.customer_email", table_id=7, one_word=False)
    assert by_phrase["customer email"] == {two}
    assert pl.PatternKey(pl.COLUMN, "7.signupDate", table_id=7) in by_phrase["signup date"]
    # A served alias is a pattern of the same column.
    assert {k.key for k in by_phrase["joined"]} == {"7.signupDate"}


def test_the_fingerprint_changes_with_any_pattern():
    before = _list().fingerprint
    assert pl.build([_PRODUCT], [_TERM], [_CUSTOMERS]).fingerprint == before
    other = pl.GlossaryTerm(31, "Customer", ("Client", "Patron"))
    assert pl.build([_PRODUCT], [other], [_CUSTOMERS]).fingerprint != before


def test_a_narrowed_list_holds_only_the_named_entities_and_terms():
    narrowed = _list().narrowed(frozenset({"product"}))
    assert {p.key.kind for p in narrowed.patterns} == {pl.ENTITY}
    assert _list().narrowed(None) == _list()


# -- matching --------------------------------------------------------------------------------------


def test_an_entity_value_is_found_on_token_boundaries_whatever_its_case():
    assert _keys("ordered two widget pro units", frozenset({"product"})) == {
        ("entity", "k-widget"): 1.0
    }
    assert _keys("ordered two WIDGET PRO units", frozenset({"product"})) == {
        ("entity", "k-widget"): 1.0
    }
    # Inside a longer word it is no mention.
    assert _keys("ordered two widget prof units", frozenset({"product"})) == {}


def test_a_term_and_its_synonym_link_to_the_term():
    assert _keys("Every client signs.")[("term", "31")] == 1.0


def test_a_two_word_column_name_matches_alone_and_its_plural_scores_less():
    assert _keys("We encrypt customer email at rest.")[("column", "7.customer_email")] == 1.0
    assert _keys("We encrypt customer emails at rest.")[("column", "7.customer_email")] == 0.9


def test_a_one_word_column_name_needs_its_table_in_the_same_sentence():
    assert ("column", "7.email") not in _keys("Send an email. Customers wait.")
    found = _keys("Customers give an email when they sign up.")
    assert found[("column", "7.email")] == pl.CO_OCCURRENCE_SCORE


def test_a_date_matches_no_pattern():
    assert _keys("Shipped on 2026-01-05.") == {}


# -- every name a hub row holds (REQ-2282, amended 2026-12-01) -------------------------------------

#: One hub row holding two names (its values table's name observations) and a confirmed alias of
#: its second name; "acme" is a negative alias and also observed as a name of the row.
_ORG = pl.EntityValues(
    name="organization",
    rows=(("k-acme", "acme corp", "Acme Corp"),),
    names=(("k-acme", "acme corp"), ("k-acme", "acme corporation"), ("k-acme", "acme")),
    aliases={"acme inc": "acme corporation"},
    negative_aliases=frozenset({"acme"}),
)


def _org_keys(text: str) -> dict[tuple[str, str], float]:
    found = PhraseMatcher(pl.build([_ORG], [], [])).match(text)
    return {(m.key.kind, m.key.key): m.score for m in found}


def test_every_name_of_a_hub_row_is_a_pattern_keyed_to_that_row():
    by_phrase = {p.phrase: p.key.key for p in pl.entity_patterns(_ORG)}
    assert by_phrase["acme corp"] == "k-acme"
    assert by_phrase["acme corporation"] == "k-acme"
    # An alias of a name other than the display name stands for the row holding that name.
    assert by_phrase["acme inc"] == "k-acme"
    assert "acme" not in by_phrase


def test_text_naming_a_hub_row_by_any_of_its_names_or_alias_links_to_it():
    assert _org_keys("Signed with Acme Corp today.") == {("entity", "k-acme"): 1.0}
    assert _org_keys("Signed with ACME Corporation today.") == {("entity", "k-acme"): 1.0}
    assert _org_keys("Signed with Acme Inc today.") == {("entity", "k-acme"): 1.0}


def test_a_negative_alias_never_matches_even_when_observed_as_a_name():
    assert _org_keys("Signed with Acme today.") == {}
