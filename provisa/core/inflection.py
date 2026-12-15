# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f6b2e-41a7-4c9e-b5d0-7e2c9a1f6034
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Singular and plural noun forms, and every form of a word, general-English dictionary first
(REQ-194, REQ-2282).

The dictionary is ``data/noun_plurals.tsv.gz``: English noun singular/plural pairs extracted from
the English Speller Database (scripts/gen_noun_plurals.py; notice in ``data/THIRD_PARTY_NOTICES``).
A noun in it takes only its dictionary forms; a form the table marks as a word of its own
(``data``) is its own singular and plural, though it is another noun's plural too; a word it does
not list is looked up in lemminflect's dictionary; a word in neither the supplement, the table nor
lemminflect (an abbreviation, a coined table name) stays as written in both directions. This is the one inflection helper every naming path uses (relationship fields, aliases,
glossary terms), and the one text search looks a typed word's forms up in (:func:`word_forms`):
the noun's from the table, then the verb's and the adjective's from lemminflect's dictionary. Only
dictionary words: no suffix rule ever cuts a word, so ``delivery`` and ``delivered`` (two
dictionary words, a noun and a verb) are not forms of each other.
"""

# Requirements: REQ-194, REQ-2282

import functools
import gzip
import sys
from collections.abc import Iterator
from pathlib import Path


class _SpacyAbsent:
    """A finder that answers ``import spacy`` with ModuleNotFoundError, as an install without it
    does; on ``sys.meta_path`` only while lemminflect's package is imported."""

    @staticmethod
    def find_spec(fullname: str, path: object = None, target: object = None) -> None:
        if fullname == "spacy":
            raise ModuleNotFoundError("No module named 'spacy'", name="spacy")


def _import_lemminflect_without_spacy() -> None:
    """Import lemminflect without the spaCy import its package runs (REQ-2006).

    lemminflect's ``__init__`` imports spaCy, when installed, only to register spaCy token
    extensions nothing here uses; spaCy imports thinc, which imports torch. So every process of the
    deployment -- each demo template's and each visitor sandbox's own on the sandbox tier --
    carried spaCy and torch from its first import of this module, whether or not anything in it
    ever ran spaCy or an embedding model. While lemminflect's package is imported, ``import spacy``
    is answered as an install without spaCy answers it (lemminflect catches the ImportError and
    registers nothing); the finder is then removed, so a later ``import spacy`` (the text
    scanner's) imports it. This module is imported while ``provisa.api.app`` is, before the
    process starts any thread."""
    if "lemminflect" in sys.modules or "spacy" in sys.modules:
        return
    sys.meta_path.insert(0, _SpacyAbsent)  # type: ignore[arg-type]
    try:
        import lemminflect  # noqa: F401
    finally:
        sys.meta_path.remove(_SpacyAbsent)  # type: ignore[arg-type]


_import_lemminflect_without_spacy()

from lemminflect import config as _lemminflect_config  # noqa: E402
from lemminflect import getAllInflectionsOOV  # noqa: E402
from lemminflect.codecs.InflectionLUCodec import InflectionLUCodec  # noqa: E402

_TABLE = Path(__file__).parent / "data" / "noun_plurals.tsv.gz"

# Recorded supplement (REQ-194): words the dictionary and lemminflect inflect wrongly or lack
# (coined table-name nouns, abbreviations). Consulted before the dictionary.
_SUPPLEMENT: tuple[tuple[str, str], ...] = (
    ("person", "people"),
    ("doc", "docs"),
    ("dataset", "datasets"),
    ("timestamp", "timestamps"),
    ("webhook", "webhooks"),
    ("endpoint", "endpoints"),
    ("username", "usernames"),
    ("signup", "signups"),
    ("lineitem", "lineitems"),
    ("littermate", "littermates"),
    ("sku", "skus"),
    ("kpi", "kpis"),
)


@functools.cache
def _dictionary() -> tuple[dict[str, str], dict[str, str], frozenset[str]]:
    """(singular -> its plural, plural -> its singular, words of their own). A row marked ``main``
    (before every pair) names the singular of a plural more than one noun lists; then the table lists
    each noun's chosen plural first, then its other plurals; a noun listed with itself as plural has
    no other form; a row marked ``own`` (after every pair) is a word that is its own singular,
    whatever else it is the plural of."""
    plural_of: dict[str, str] = {}
    singular_of: dict[str, str] = {}
    own: set[str] = set()
    for singular_form, plural_form in _SUPPLEMENT:
        plural_of[singular_form] = plural_form
        singular_of[plural_form] = singular_form
        own.discard(singular_form)
    with gzip.open(_TABLE, "rt", encoding="utf-8") as f:
        for line in f:
            singular_form, plural_form, *mark = line.rstrip("\n").split("\t")
            if mark == ["main"]:
                singular_of.setdefault(plural_form, singular_form)
                continue
            plural_of.setdefault(singular_form, plural_form)
            if mark == ["own"]:
                own.add(singular_form)
            elif plural_form != singular_form:
                singular_of.setdefault(plural_form, singular_form)
    return plural_of, singular_of, frozenset(own)


_NOUN_TAGS = ("NN", "NNS", "NNP", "NNPS")  # lemminflect's tags of upos NOUN (uposToTags)


# The words InflectionLUCodec.updateForAuxMod replaces wholesale with verb-only forms once the
# inflection table is read, so none of them keeps a noun form from the table.
_AUX_MODAL_REPLACED = frozenset({"can", "may", "will", "shall", "must", "ought", "dare", "be"})


def _overrides(fn: str) -> Iterator[tuple[str, str, str]]:
    """(word, pos, form) per entry of a lemminflect overrides file, as OverridesCodec reads it."""
    with open(fn, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line[0] == "#":
                continue
            word, pos, form = line.split(",")
            yield word, pos, form


def _lemma_map(upos: str) -> dict[str, str]:
    """Lower-case word -> the first ``upos`` lemma ``getAllLemmas(word, upos=upos)`` gives.

    Streams lemminflect's lemma table row by row as LemmaLUCodec parses it (word, category,
    spellings; the category upper-cased is the upos), a later row of a word and upos replacing an
    earlier one, then applies its overrides, keeping only ``upos`` rows of lower-case words."""
    lemma_of: dict[str, str] = {}
    with gzip.open(_lemminflect_config.lemma_lu_fn, "rt", encoding="utf-8") as f:
        for raw in f:
            word, category, forms = raw.strip().split(",")
            if category.upper() == upos and word == word.lower():
                lemma = forms.split("/", 1)[0].lower()
                lemma_of[word] = word if lemma == word else lemma  # one string where they match
    for word, pos, form in _overrides(_lemminflect_config.lemma_overrides_fn):
        if pos == upos and word == word.lower():
            lemma_of[word] = form.lower()
    return lemma_of


def _plural_map() -> dict[str, str | None]:
    """Lower-case lemma -> the first NNS form ``getAllInflections(lemma, upos="NOUN")`` gives, or
    None for a lemma lemminflect lists with a noun tag but no NNS form.

    Streams lemminflect's inflection table row by row as InflectionLUCodec parses it: a ``noun``
    row gives its word the NN tag and, when its plural field is not empty, NNS spellings that
    replace an earlier row's; the aux and modal words are then replaced by verb-only forms; then
    its overrides apply. Only lower-case lemmas with a noun tag are kept."""
    plural_form: dict[str, str | None] = {}
    with gzip.open(_lemminflect_config.inflection_lu_fn, "rt", encoding="utf-8") as f:
        for raw in f:
            word, category, *forms = raw.strip().split(",")
            if category != "noun" or word != word.lower():
                continue
            if forms and forms[0]:
                plural_form[word] = forms[0].split("/", 1)[0].lower()
            else:
                plural_form.setdefault(word, None)
    for word in _AUX_MODAL_REPLACED:
        plural_form.pop(word, None)
    for word, pos, form in _overrides(_lemminflect_config.infl_overrides_fn):
        if pos not in _NOUN_TAGS or word != word.lower():
            continue
        if pos == "NNS":
            plural_form[word] = form.lower()
        else:
            plural_form.setdefault(word, None)
    return plural_form


@functools.cache
def _lemminflect_nouns() -> tuple[dict[str, str], dict[str, str | None]]:
    """lemminflect's dictionary answers for nouns, as two compact maps: (lower-case word -> the
    first NOUN lemma ``getAllLemmas(word, upos="NOUN")`` gives, lower-case lemma -> the first NNS
    form ``getAllInflections(lemma, upos="NOUN")`` gives, or None for a lemma it lists with no NNS
    form). A word absent from a map is one lemminflect answers ``{}`` for.

    Streamed row by row from lemminflect's own lookup files, keeping only the noun answers for
    lower-case words, the only ones the functions below ask. lemminflect's functions and codecs
    both build every part of speech of every word in memory (a 42 MB transient at boot whose
    pages the allocator keeps); these maps hold a few MB.
    tests/unit/test_inflection_lemminflect_maps.py checks every answer against lemminflect's."""
    return _lemma_map("NOUN"), _plural_map()


#: lemminflect's tags of each upos (uposToTags), sorted, and of each row category the tags of its
#: form fields in order (InflectionLUCodec.penn_dict) and of its base form, the row's own word.
_UPOS_TAGS = {
    "VERB": ("MD", "VB", "VBD", "VBG", "VBN", "VBP", "VBZ"),
    "ADJ": ("JJ", "JJR", "JJS"),
}
_ROW_TAGS = {"verb": ("VBD", "VBN", "VBG", "VBZ"), "adj": ("JJR", "JJS")}
_BASE_TAGS = {"verb": ("VB", "VBP"), "adj": ("JJ",)}


def _inflection_map(category: str) -> dict[str, tuple[str, ...]]:
    """Lower-case lemma -> the first spelling of each form ``getAllInflections(lemma, upos)`` gives
    for the upos of row ``category`` (``verb`` or ``adj``), in tag order; a lemma it answers
    ``{}`` for is absent.

    Streams lemminflect's inflection table row by row as InflectionLUCodec parses it: a
    ``category`` row gives its word the base tags and, for each form field that is not empty, that
    tag's spellings, replacing an earlier row's; the aux and modal words are then replaced by
    lemminflect's own verb-only forms; then its overrides apply. Only lower-case lemmas are kept.
    Each lemma's forms are held in a list of one slot per tag while the files are read, each list
    made a tuple in its place after."""
    upos_tags = _UPOS_TAGS[category.upper()]
    slot = {tag: at for at, tag in enumerate(upos_tags)}
    row_slots = tuple(slot[tag] for tag in _ROW_TAGS[category])
    base_slots = tuple(slot[tag] for tag in _BASE_TAGS[category])
    slots_of: dict[str, list[str | None]] = {}

    def slots(word: str) -> list[str | None]:
        found = slots_of.get(word)
        if found is None:
            found = slots_of[word] = [None] * len(upos_tags)
        return found

    with gzip.open(_lemminflect_config.inflection_lu_fn, "rt", encoding="utf-8") as f:
        for raw in f:
            word, row_category, *forms = raw.strip().split(",")
            if row_category != category or word != word.lower():
                continue
            held = slots(word)
            for at, spellings in zip(row_slots, forms):
                if spellings:
                    form = spellings.split("/", 1)[0].lower()
                    held[at] = word if form == word else form  # one string where they match
            for at in base_slots:
                held[at] = word
    for word, replaced in InflectionLUCodec.updateForAuxMod({}).items():
        held = slots_of[word] = [None] * len(upos_tags)
        for tag, spellings in replaced.items():
            if tag in slot:
                held[slot[tag]] = spellings[0]
    for word, pos, form in _overrides(_lemminflect_config.infl_overrides_fn):
        if pos in slot and word == word.lower():
            slots(word)[slot[pos]] = form.lower()
    forms_of: dict[str, tuple[str, ...]] = {}
    for word in list(slots_of):
        forms = tuple(form for form in slots_of.pop(word) if form is not None)
        if forms:
            forms_of[word] = forms
    return forms_of


@functools.cache
def _lemminflect_verbs_adjectives() -> dict[str, tuple[dict[str, str], dict[str, tuple[str, ...]]]]:
    """For VERB and ADJ: (lower-case word -> its first lemma, lower-case lemma -> the first
    spelling of each of its forms), streamed as :func:`_lemminflect_nouns` streams the nouns'.
    tests/unit/test_inflection_word_forms.py checks every answer against lemminflect's."""
    return {
        "VERB": (_lemma_map("VERB"), _inflection_map("verb")),
        "ADJ": (_lemma_map("ADJ"), _inflection_map("adj")),
    }


def _match_case(form: str, written: str) -> str:
    """``form`` (lower case) in the case ``written`` was given in."""
    if written.isupper() and len(written) > 1:
        return form.upper()
    if written[:1].isupper():
        return form[:1].upper() + form[1:]
    return form


def is_plural(word: str) -> bool:
    """True when ``word`` is the plural of a different noun."""
    lower = word.lower()
    plural_of, singular_of, own = _dictionary()
    if lower in own:
        return False
    if lower in singular_of:
        return True
    if lower in plural_of:
        return False
    lemma = _lemminflect_nouns()[0].get(lower)
    return lemma is not None and lemma != lower


def singular(word: str) -> str:
    """``word``'s singular: the dictionary's (then lemminflect's) for a word listed there, else as written."""
    lower = word.lower()
    plural_of, singular_of, own = _dictionary()
    if lower in own:
        return word
    if lower in singular_of:
        return _match_case(singular_of[lower], word)
    if lower in plural_of:
        return word
    lemma = _lemminflect_nouns()[0].get(lower)
    if lemma is None:
        return word
    return _match_case(lemma, word)


def regular_plural(word: str) -> str:
    """The rule-based plural (lower case) lemminflect forms for any word, listed or not. For
    scripts/gen_noun_plurals.py only: it names the regularly formed plural among a listed noun's
    accepted forms. No naming path calls it."""
    return getAllInflectionsOOV(word.lower(), upos="NOUN")["NNS"][0]


def rule_plural(word: str) -> str:
    """``word``'s plural per lemminflect's dictionary (lower case); as written when lemminflect does
    not list it."""
    lower = word.lower()
    plural_forms = _lemminflect_nouns()[1]
    if lower not in plural_forms:
        return lower
    form = plural_forms[lower]
    if form is None:
        # lemminflect lists the noun with no plural form: getAllInflections(...)["NNS"] raised.
        raise KeyError("NNS")
    return form


def plural(word: str) -> str:
    """``word``'s plural: as written when it is already one, the dictionary's for a noun it
    lists, else lemminflect's, else as written."""
    if is_plural(word):
        return word
    lower = word.lower()
    plural_of, _, _ = _dictionary()
    if lower in plural_of:
        return _match_case(plural_of[lower], word)
    return _match_case(rule_plural(lower), word)


def word_forms(word: str) -> tuple[str, ...]:  # REQ-2282
    """Every dictionary form of ``word``, lower case, distinct, ``word`` first; empty when no
    dictionary lists it.

    The noun's singular and plural come from the table (then lemminflect, as :func:`singular` and
    :func:`plural` give them); the verb's and the adjective's forms are those of its first
    lemminflect lemma (deliveries: delivery, deliveries; paid: pay, paid, paying, pays; went: go,
    went, gone, going, goes). Each lemma takes only its own forms, so a noun and a verb that are
    different dictionary words (delivery, deliver) are not forms of each other."""
    lower = word.lower()
    found: list[str] = []
    plural_of, singular_of, own = _dictionary()
    if lower in own or lower in singular_of or lower in plural_of:
        noun = singular(lower)
        found += [noun, plural(noun)]
    else:
        lemma_of, plural_form = _lemminflect_nouns()
        noun_lemma = lemma_of.get(lower)
        if noun_lemma is not None:
            found.append(noun_lemma)
            noun_plural = plural_form.get(noun_lemma)
            if noun_plural is not None:
                found.append(noun_plural)
    for lemma_map, forms_of in _lemminflect_verbs_adjectives().values():
        lemma = lemma_map.get(lower)
        if lemma is not None:
            found += [lemma, *forms_of.get(lemma, ())]
    if not found:
        return ()
    return tuple(dict.fromkeys([lower, *found]))
