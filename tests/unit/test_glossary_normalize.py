# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1e5b28-4a9c-4e3f-b6d2-8c0a5f7e9b11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1387: deterministic physical-name → term normalization.

The rules under test are the dedup engine: case folding, separator and camelCase
tokenization, abbreviation expansion, and trailing-proxy stripping must all land the
key/id/camel spellings of one concept on the SAME phrase, or the glossary fragments.
"""

# Requirements: REQ-1387, REQ-1582, REQ-2141

from __future__ import annotations

import pytest

from provisa.core.glossary import name_role, normalize_term, table_concept


@pytest.mark.parametrize(
    "physical",
    ["cust_id", "customerId", "CUSTOMER_KEY", "Customer-Id", "customer id", "CUSTOMER_SK"],
)
def test_customer_spellings_converge(physical):
    assert normalize_term(physical) == "customer"


def test_phrase_is_the_unit_not_tokens():
    assert normalize_term("order_line_amt") == "order line amount"


def test_camel_case_and_acronyms_tokenize():
    assert normalize_term("XMLParserRef") == "xml parser"
    assert normalize_term("orderDt") == "order date"


def test_trailing_proxy_tokens_strip_only_from_the_tail():
    assert normalize_term("status_code") == "status"
    assert normalize_term("customer_ref_id") == "customer"
    # An interior proxy token is part of the concept, not a dangling stand-in.
    assert normalize_term("code_page") == "code page"


def test_lone_proxy_token_survives():
    assert normalize_term("id") == "identifier"
    assert normalize_term("ref") == "reference"


def test_abbreviation_expansion():
    assert normalize_term("emp_dob") == "employee date of birth"
    assert normalize_term("txn_qty") == "transaction quantity"


def test_connective_by_drops_anywhere_in_the_phrase():
    # "by" carries no concept: pet_by_name and pet_name are the same term -- the pet's name,
    # which folds onto "pet" (REQ-1387 amended 2026-12-01, "table sync folds a thing's name and ids onto one term").
    assert normalize_term("pet_by_name") == normalize_term("pet_name") == "pet"
    assert normalize_term("created_by") == "created"
    assert normalize_term("approved_by") == "approved"
    # ... unless nothing else remains.
    assert normalize_term("by") == "by"


def test_unknown_short_forms_stay_as_written():
    assert normalize_term("st_min_no") == "st min no"


def test_untokenizable_name_case_folds_raw():
    assert normalize_term("___") == "___"


def test_determinism():
    assert normalize_term("Cust_ID") == normalize_term("cust_id")


def test_generic_phrase_qualifies_with_the_table_concept():
    # A bare name/date/id column names an attribute of its table's concept; one shared
    # "name" term for employees.name and products.name would over-merge unrelated meanings.
    assert normalize_term("first_name", table_context="employees") == "employee first name"
    # A bare name is the table's thing's own name: it folds onto the concept (REQ-1387 amended 2026-12-01, "table sync folds a thing's name and ids onto one term").
    assert normalize_term("name", table_context="products") == "product"
    # A qualified proxy collapses into the concept it identifies: the PK column lands
    # on the same term as FK references to it (order_id elsewhere → "order").
    assert normalize_term("id", table_context="orders") == "order"
    assert normalize_term("guid", table_context="shipments") == "shipment"
    assert normalize_term("code", table_context="products") == "product"
    assert normalize_term("dt", table_context="orders") == "order date"
    # Audit-trail phrases sit on every table, so they qualify too ("by" drops first).
    assert normalize_term("created_by", table_context="orders") == "order created"
    assert normalize_term("created_dt", table_context="orders") == "order created date"
    assert normalize_term("submitted_at", table_context="claims") == "claim submitted at"
    # Generic attribute nouns shared across many tables qualify the same way.
    assert normalize_term("price", table_context="products") == "product price"
    assert normalize_term("qty", table_context="order_lines") == "order line quantity"
    assert normalize_term("role", table_context="assignments") == "assignment role"
    assert normalize_term("phone", table_context="employees") == "employee phone"
    # A phrase with its own non-generic modifier is a concept already — no qualification.
    assert normalize_term("ship_dt", table_context="orders") == "ship date"


def test_non_generic_phrase_ignores_the_table_context():
    # cust_id means customer wherever it appears — qualification is only for phrases
    # that carry no concept of their own.
    assert normalize_term("cust_id", table_context="orders") == "customer"


def test_table_concept_singularizes_the_head_noun():
    assert normalize_term("phone", table_context="order_lines") == "order line phone"
    # -ss nouns keep their form (inflect's false singular 'addres' is rejected).
    assert normalize_term("phone", table_context="address") == "address phone"


def test_a_table_name_is_cut_at_its_connective():
    # An access-path name reaches one thing through a lookup key (REQ-1582): the concept is
    # the thing, so the surrogate key on user_by_name lands on "user" -- the term that names
    # what the key stands for. users.name is the user's own name and lands there too (REQ-1387 amended 2026-12-01, "table sync folds a thing's name and ids onto one term").
    assert table_concept("user_by_name") == "user"
    assert table_concept("orders_by_customer") == "order"
    assert table_concept("userByName") == "user"
    assert normalize_term("id", table_context="user_by_name") == "user"
    assert normalize_term("name", table_context="users") == "user"
    # A connective with nothing before it names no concept to cut back to.
    assert table_concept("by_products") == "product"


def test_a_things_names_and_ids_fold_onto_one_term():
    # REQ-1387 amended 2026-12-01, "table sync folds a thing's name and ids onto one term"; REQ-2281 amended 2026-12-01, "name-like columns ground to the class term".
    for column in ("breed_id", "breed_code", "breed_name", "breed_label", "breed_title"):
        assert normalize_term(column) == "breed", column
    # The maintainer's name kinds (2026-12-01), underscored and joined.
    for column in ("full_name", "fullname", "short_name", "shortname", "name", "label", "title"):
        assert normalize_term(column, table_context="breeds") == "breed", column
    assert normalize_term("breed_full_name") == "breed"
    assert normalize_term("breed_shortname") == "breed"
    assert "breed name" not in {normalize_term(c) for c in ("breed_name", "breedName")}


def test_person_name_parts_and_nicknames_do_not_fold():
    # A first, last or nick name is a part or variant of a person's name, not the thing's own:
    # folding it would over-merge (nickname: maintainer 2026-12-01).
    assert normalize_term("first_name", table_context="employees") == "employee first name"
    assert normalize_term("last_name", table_context="employees") == "employee last name"
    assert normalize_term("nickname", table_context="employees") == "nickname"
    assert normalize_term("nick_name") == "nick name"
    assert normalize_term("display_name") == "display name"


def test_a_columns_name_suggests_its_grounding_role():
    # REQ-2281 amended 2026-12-01: a code is an identifier, a name, label or title a name, a
    # nickname an attribute. Amended 2026-12-02: an id, index or reference names no role, since
    # there is no surrogate role.
    assert name_role("breed_code") == "identifier"
    assert name_role("breed_id") is None
    assert name_role("breed_reference") is None
    for column in (
        "breed_name",
        "label",
        "title",
        "full_name",
        "fullname",
        "short_name",
        "shortname",
    ):
        assert name_role(column) == "name", column
    assert name_role("nickname") == "attribute"
    assert name_role("nick_name") == "attribute"
    assert name_role("first_name") is None
    # REQ-1387 amended 2026-12-02, "description-like columns fold onto the class term as
    # attributes".
    assert name_role("description") == "attribute"


def test_star_schema_prefix_is_stripped_from_table_concept():
    # REQ-2141: a dimension or fact table derives the same Class term as the table it
    # models, so dim_pet shares the "pet" Class instead of getting its own "dim pet" term.
    assert table_concept("dim_pet") == "pet"
    assert table_concept("fact_pet_inquiries") == "pet inquiry"
    assert table_concept("dimension_customer") == "customer"
    assert table_concept("fct_sales") == "sale"
    # A bare prefix with nothing after it must NOT be emptied.
    assert table_concept("dim") == "dim"
    assert table_concept("fact") == "fact"
    # Non-star-schema prefixes are kept.
    assert table_concept("mv_dim_pet") == "mv dim pet"
    # normalize_term with a star-schema-prefixed table_context resolves to the concept.
    assert normalize_term("id", table_context="dim_pet") == "pet"
    assert normalize_term("name", table_context="fact_pet_inquiries") == "pet inquiry"
