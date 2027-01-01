# Copyright (c) 2026 Kenneth Stott
# Canary: 6e2a9c41-0b7d-4f53-a8e1-92c4d07b5f16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 KEYWORD SEARCH: where a word of the question is close to a name Provisa holds (an
entity's name or alias, a glossary term), the search also looks for that name and says so. Only
names, never ordinary words; only a name the reader may see; one stated threshold
(``weights.CORRECTION_SIMILARITY``) chosen on the cases below; the names held in memory, read once
per model build.

The search over SQL (the page's statement), MCP and HTTP is proven in test_mcp_search_text.py and
test_text_search_streams.py; the pieces here.
"""

# Requirements: REQ-2282

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlglot import exp

from provisa.entities.text import patterns as pl
from provisa.entities.weights import CORRECTION_SIMILARITY, similarity
from provisa.vector import name_vocabulary
from provisa.vector.name_vocabulary import HeldNames, ReaderNames
from provisa.vector.text_search import (
    SearchColumn,
    _as_caller,
    _keyword_read,
    asked_terms,
    corrections,
    keyword_score,
    snippet,
)


# -- the threshold, on named cases ----------------------------------------------------------------

CORRECTED = [
    ("acmee", "acme"),  # one letter more in a word of four: 0.8
    ("globx", "globex"),  # one letter dropped: 0.83
    ("hubspto", "hubspot"),  # a swapped pair in a word of seven: 0.71
    ("mircosoft", "microsoft"),  # a swapped pair in a word of nine: 0.78
]
NOT_CORRECTED = [
    ("ibn", "ibm"),  # one edit in a word of three: 0.67
    ("globus", "globex"),  # two edits in a word of six: 0.67
    ("stirpe", "stripe"),  # a swapped pair in a word of six: 0.67
]


@pytest.mark.parametrize(("typed", "name"), CORRECTED)
def test_the_threshold_corrects_these(typed, name):
    assert similarity(typed, name) >= CORRECTION_SIMILARITY


@pytest.mark.parametrize(("typed", "name"), NOT_CORRECTED)
def test_the_threshold_does_not_correct_these(typed, name):
    assert similarity(typed, name) < CORRECTION_SIMILARITY


def test_the_threshold_is_one_stated_number():
    assert CORRECTION_SIMILARITY == 0.7


# -- what a word is corrected to ------------------------------------------------------------------


class Names:
    """A reader's name words (``text_search.KnownNames``)."""

    def __init__(self, *words: str) -> None:
        self.words = set(words)

    def of_length(self, length: int):
        return [w for w in self.words if len(w) == length]

    def sees(self, word: str) -> bool:
        return word in self.words


@pytest.mark.parametrize(("typed", "name"), CORRECTED)
def test_a_word_close_to_a_name_is_corrected_to_it(typed, name):
    assert corrections(f"orders from {typed}", Names(name, "stripe")) == {typed: (name,)}


@pytest.mark.parametrize(("typed", "name"), NOT_CORRECTED)
def test_a_word_not_close_enough_is_not(typed, name):
    assert corrections(f"orders from {typed}", Names(name)) == {}


def test_an_ordinary_word_is_never_corrected():
    # acne is in the dictionary: it is searched as typed, though acme is one edit off.
    assert corrections("acne", Names("acme")) == {}


def test_a_word_that_is_a_name_is_not_corrected():
    assert corrections("acme", Names("acme", "acmes")) == {}


def test_only_the_closest_names_are_taken():
    assert corrections("mircosoft", Names("microsoft", "mircosofts", "macrosoft")) == {
        "mircosoft": ("mircosofts",)
    }
    assert corrections("acmee", Names("acme", "acmed")) == {"acmee": ("acme", "acmed")}


def test_a_word_with_no_name_near_it_is_left_alone():
    assert corrections("mircosoft", Names()) == {}


# -- the corrected word is the same word ----------------------------------------------------------


def _column() -> SearchColumn:
    from provisa.vector.text_embedding import Companion

    return SearchColumn(
        companion=Companion(7, "sales", "notes", "body"),
        domain="sales",
        table="notes",
        column="body",
        table_ref=exp.table_("notes", db="sales", quoted=True),
        column_sql=exp.column("body", quoted=True),
        key_sql=(exp.column("id", quoted=True),),
        state="plain",
        source="s",
    )


def test_a_row_holding_the_name_holds_the_word_whole():
    terms = asked_terms("mircosoft licence", {"mircosoft": ("microsoft",)})
    assert terms == [("mircosoft", "microsoft"), "licence"]
    assert keyword_score("the microsoft licence renewal", terms) == 1.0
    assert keyword_score("a mircosoft typo", terms) == 0.5
    assert keyword_score("nothing here", terms) == 0.0


def test_the_snippet_centres_on_the_name():
    text = "x " * 300 + "the microsoft licence"
    terms = asked_terms("mircosoft", {"mircosoft": ("microsoft",)})
    assert "microsoft" in snippet(text, terms)


def test_the_keyword_read_looks_for_both_and_counts_them_as_one_word():
    terms = asked_terms("mircosoft", {"mircosoft": ("microsoft",)})
    sql = _as_caller(_keyword_read(_column(), terms, 5))
    assert "'%mircosoft%'" in sql and "'%microsoft%'" in sql
    # One CASE: the two spellings are one word, so a row holding both scores no higher.
    assert sql.count("CASE WHEN") == 1


# -- the names held, and which a reader sees ------------------------------------------------------


def _patterns() -> pl.PatternList:
    return pl.build(
        [
            pl.EntityValues(
                name="vendor",
                rows=(("h1", "microsoft corporation", "Microsoft Corporation"),),
                aliases={"msft": "microsoft corporation"},
            ),
            pl.EntityValues(name="secret_project", rows=(("h2", "bluebird", "Bluebird"),)),
        ],
        [pl.GlossaryTerm(1, "Shipment", ("Consignment",)), pl.GlossaryTerm(2, "Consignment")],
        [pl.SchemaTable(5, "invoices", None, (("amount", None),))],
    )


def _held() -> HeldNames:
    return HeldNames.of(_patterns(), {1: {"sales"}, 2: {"finance"}})


def test_the_names_held_are_entities_aliases_and_terms_by_word():
    held = _held()
    words = {w: owners for by in held.by_length.values() for w, owners in by.items()}
    assert words["microsoft"] == {("entity", "vendor")}
    # An ordinary word of a longer name is no correction: corporation of Microsoft Corporation.
    assert "corporation" not in words
    assert words["msft"] == {("entity", "vendor")}
    assert words["bluebird"] == {("entity", "secret_project")}
    # A term's own name: a synonym is a term of its own, seen by its own domains.
    assert words["shipment"] == {("term", "1")}
    assert words["consignment"] == {("term", "2")}
    # A table or column name is no correction.
    assert "invoices" not in words and "amount" not in words
    assert held.term_domains == {"1": frozenset({"sales"}), "2": frozenset({"finance"})}


@pytest.mark.parametrize(
    ("name", "held"),
    [
        ("Microsoft Corporation", ["microsoft"]),  # corporation is in the dictionary
        ("Acme", ["acme"]),  # a name of one word is held whole, a dictionary word or not
        ("Shipment", ["shipment"]),
        ("Widget Pro", []),  # both words are in the dictionary
        ("HubSpot CRM", ["hubspot", "crm"]),
        ("ox", []),  # shorter than any word a keyword search looks for
    ],
)
def test_a_name_is_held_by_its_words_never_an_ordinary_one(name, held):
    assert name_vocabulary.name_words(name) == held


def test_a_reader_sees_only_the_names_of_what_it_reads():
    reader = ReaderNames(_held(), frozenset({"vendor"}), frozenset({"1"}))
    assert reader.sees("microsoft") and reader.sees("shipment")
    assert not reader.sees("bluebird") and not reader.sees("consignment")
    assert sorted(reader.of_length(8)) == ["shipment"]
    assert corrections("bluebirt shipmnet", reader) == {"shipmnet": ("shipment",)}


def _view_row(kind: str, entity: str, table_id: int) -> dict:
    """An entity's hub or values view as the build registered it."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.served import VIEW_SCHEMA, entity_view

    view = entity_view(kind, entity)
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": VIEW_SCHEMA,
        "table_name": view.table_name,
        "alias": view.alias,
        "domain_id": "entities",
    }


@pytest.fixture
def governed(monkeypatch):
    """Entities whose hub and values views the reader reads: vendor's both plainly;
    secret_project's hub under a row rule; person's hub name masked; partner's values view under a
    row rule; client's values view not served; supplier's value masked. And the reader's
    governance as the query pipeline checks it."""
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state
    from provisa.entities.served import HUB, VALUES

    ids = [*range(60, 66), *range(70, 74), 75]
    gov = SimpleNamespace(
        rls_rules={61: object(), 73: object()},
        all_columns={i: [] for i in ids},
        visible_columns={i: None for i in ids},  # none hidden by the governance itself
        masking_rules={},
        computed_columns={},
        computed_withheld=frozenset(),
        member_reads={},
    )
    states = {(62, "display_name"): "masked", (75, "value"): "masked"}
    monkeypatch.setattr(catalog_commands, "_role_governance", lambda state, role: gov)
    monkeypatch.setattr(
        column_state, "column_state", lambda g, tid, col: states.get((tid, col), "plain")
    )
    return SimpleNamespace(
        tables=[
            *(
                _view_row(HUB, e, 60 + n)
                for n, e in enumerate(
                    ["vendor", "secret_project", "person", "partner", "client", "supplier"]
                )
            ),
            *(
                _view_row(VALUES, e, 70 + n)
                for n, e in enumerate(["vendor", "secret_project", "person", "partner"])
            ),
            _view_row(VALUES, "supplier", 75),
        ],
        roles={
            "analyst": {"id": "analyst", "capabilities": ["glossary_read"], "domain_access": ["*"]},
            "sales_rep": {
                "id": "sales_rep",
                "capabilities": ["glossary_read"],
                "domain_access": ["sales"],
            },
            "no_glossary": {"id": "no_glossary", "capabilities": [], "domain_access": ["*"]},
        },
        # The views whose every source the reader reads whole, no other row rule on them.
        entity_held_whole=frozenset(("analyst", i) for i in ids if i not in gov.rls_rules),
        meta_roles={},
    )


def test_an_entity_is_seen_where_its_hub_and_values_are_read_plainly_and_whole(governed):
    assert name_vocabulary.readable_entities(governed, "analyst") == {"vendor"}


def test_a_term_is_seen_in_the_readers_domains_with_the_glossary_right(governed):
    held = _held()
    assert name_vocabulary.readable_terms(governed, "analyst", held) == {"1", "2"}
    assert name_vocabulary.readable_terms(governed, "sales_rep", held) == {"1"}
    assert name_vocabulary.readable_terms(governed, "no_glossary", held) == frozenset()


async def test_the_names_are_read_once_per_model_build(monkeypatch):
    from provisa.api import _entity_text
    from provisa.core.repositories import glossary
    from provisa.core.request_context import current_org

    loads = []

    async def load_patterns(_state, _conn):
        loads.append(1)
        return _patterns()

    async def term_domains(_conn):
        return {1: {"sales"}}

    class Pool:
        def acquire(self):
            class Held:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, *exc):
                    return False

            return Held()

    monkeypatch.setattr(_entity_text, "load_patterns", load_patterns)
    monkeypatch.setattr(glossary, "term_domains", term_domains)
    monkeypatch.setattr(name_vocabulary, "_HELD", {})
    state = SimpleNamespace(model_db=Pool(), schema_boot_id="start-1", schema_version=4)
    token = current_org.set("acme")
    try:
        first = await name_vocabulary.held(state)
        assert await name_vocabulary.held(state) is first
        assert loads == [1]
        state.schema_version = 5
        second = await name_vocabulary.held(state)
        assert second is not first
        assert loads == [1, 1]
        # A new start of the process counts its versions again: the same number is another model.
        state.schema_boot_id = "start-2"
        assert await name_vocabulary.held(state) is not second
        assert loads == [1, 1, 1]
    finally:
        current_org.reset(token)
