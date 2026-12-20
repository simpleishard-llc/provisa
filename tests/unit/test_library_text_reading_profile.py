# Copyright (c) 2026 Kenneth Stott
# Canary: 8d4e2b71-3c9f-4a06-b5e8-6f1a7d2c9e43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-19): plain text (.txt) the rules find no structure in gets the same
reading profile from the org's model as an unstructured PDF: a sample of its lines with the cues
plain text carries, the same validation, kept by content hash, a steward's correction, the same
setting and the same AI Models role. Its table of contents and index are placed by line."""

# Requirements: REQ-2389

from __future__ import annotations

import json

import pytest

from provisa.reference_library import extract, library, structure_model

from tests.unit import test_library_pdf_reading_profile as pdf_profile
from tests.unit.test_library_pdf_reading_profile import _add, _reading, _sections

# The PDF test's fake model and control plane, so both formats run against the same fake.
db = pdf_profile.db
model = pdf_profile.model

TITLES = ("Client records", "Retention", "Reviews", "Archives")


def _block(title: str) -> str:
    """A section whose heading opens its block, with no blank line under it, no capitals, no
    underline and no colon: plain text whose headings the rules cannot tell."""
    t = title.lower()
    return (
        f"{title}\n"
        f"The firm keeps its {t} for every client it serves and reviews\n"
        f"the {t} once a year against the policy the board has set\n"
        f"and keeps each review of the {t} for the auditors to see.\n"
    )


UNSTRUCTURED = "\n".join(_block(t) for t in TITLES).encode()
PROFILE = {"contents": None, "index": None, "levels": [{"words": 3}]}


def _lines(data: bytes = UNSTRUCTURED) -> extract.PdfLines:
    return extract.text_lines(data, "policy.txt")


def _paths(document: extract.Document) -> list[tuple[str, ...]]:
    return [s.path for s in document.sections]


# -- the rules, and the profile applied by them --------------------------------------------------


def test_plain_text_reports_how_its_structure_was_decided():
    assert extract.read(UNSTRUCTURED, extract.PLAIN, "a.txt").structure == extract.POSITION
    capitals = b"POLICY\n\nClient records are kept seven years.\n"
    assert extract.read(capitals, extract.PLAIN, "b.txt").structure == extract.VISUAL
    numbered = b"1 Scope\n\nThe firm keeps records.\n\n2 Retention\n\nThey are kept.\n"
    assert extract.read(numbered, extract.PLAIN, "c.txt").structure == extract.NUMBERED


def test_a_profile_is_applied_to_every_line_of_plain_text_as_if_declared():
    lines = _lines()
    assert lines.media_type == extract.PLAIN
    profile = extract.ReadingProfile.from_json(PROFILE)
    assert extract.misfit(profile, lines) is None
    document = extract.read_pdf(lines, "policy.txt", profile)
    assert document.structure == extract.PROFILE
    assert _paths(document) == [(t,) for t in TITLES]


def test_a_texts_contents_and_index_are_placed_by_line():
    contents = "In this policy\n" + "\n".join(TITLES) + "\n\n"
    index = "\naccounts 2\naudits 3\nreviews 2\n"
    data = (contents + "\n".join(_block(t) for t in TITLES) + index).encode()
    lines = _lines(data)
    assert extract.read_pdf(lines, "policy.txt").structure == extract.POSITION
    count = len(lines.lines)
    raw = {
        "contents": {"first_line": 1, "last_line": 5},
        "index": {"first_line": count - 2, "last_line": count},
        "levels": [{"words": 3}],
    }
    profile = extract.ReadingProfile.from_json(raw)
    assert profile.unit == extract.LINE and profile.to_json() == raw
    assert extract.misfit(profile, lines) is None
    document = extract.read_pdf(lines, "policy.txt", profile)
    assert _paths(document) == [(t,) for t in TITLES]
    words = " ".join(p for s in document.sections for p in s.paragraphs)
    assert "In this policy" not in words and "accounts 2" not in words


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ({"levels": [{"size": 12.0}]}, "names size, which plain text does not carry"),
        ({"levels": [{"bold": True}]}, "names bold, which plain text does not carry"),
        ({"contents": {"first_page": 1, "last_page": 1}}, "is placed by line"),
        ({"contents": {"first_line": 1, "last_line": 99}}, "runs to line 99"),
        ({"index": {"first_line": 1, "last_line": 16}}, "every line"),
        ({"levels": [{"alone": False}]}, "is the style of the body text"),
        ({"levels": [{"words": 12}]}, "is the style of the body text"),
        ({"levels": [{"underline": "="}]}, "no line of the document is set as its heading level 1"),
    ],
)
def test_a_profile_that_does_not_fit_plain_text_is_refused_by_name(raw, says):
    reason = extract.misfit(extract.ReadingProfile.from_json(raw), _lines())
    assert reason is not None and says in reason


def test_a_pdf_profile_naming_a_plain_text_cue_does_not_fit_a_pdf():
    lines = extract.pdf_lines(pdf_profile.UNSTRUCTURED, "manual.pdf")
    profile = extract.ReadingProfile.from_json({"levels": [{"words": 3}]})
    assert "names words, which a PDF does not carry" in (extract.misfit(profile, lines) or "")
    by_line = extract.ReadingProfile.from_json({"contents": {"first_line": 1, "last_line": 2}})
    assert "is placed by page" in (extract.misfit(by_line, lines) or "")


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ({"levels": [{"underline": "*"}]}, "underline is = or -"),
        ({"levels": [{"words": 0}]}, "words is a number of words"),
        ({"levels": [{"alone": "yes"}]}, "true, false or null"),
        ({"contents": {"first_line": 4, "last_line": 2}}, "ends on line 2"),
        (
            {
                "contents": {"first_line": 1, "last_line": 2},
                "index": {"first_page": 3, "last_page": 3},
            },
            "both by page or by line",
        ),
        ({"contents": {"first_line": 1, "last_page": 2}}, "or first_line and last_line"),
    ],
)
def test_a_text_profile_that_is_not_one_is_refused_by_name(raw, says):
    with pytest.raises(extract.ProfileRefused, match=says):
        extract.ReadingProfile.from_json(raw)


def test_the_sample_carries_the_cues_plain_text_carries():
    sample = extract.pdf_sample(_lines())
    assert sample["lines"] == 16 and sample["pages"] == 1
    assert sample["body"] == {
        "caps": False,
        "underline": None,
        "alone": False,
        "lead": False,
        "words": 12,
    }
    first, second = sample["sample"][:2]
    assert first == {
        "line": 1,
        "text": "Client records",
        "caps": False,
        "underline": None,
        "alone": False,
        "lead": False,
        "words": 2,
        "opens": True,
        "number": None,
    }
    assert second["opens"] is False
    underlined = extract.pdf_sample(_lines(b"Scope\n=====\n\nBody text here.\n"))
    assert underlined["sample"][0]["underline"] == "="


def test_kept_text_lines_read_back_the_same():
    lines = _lines()
    assert extract.PdfLines.from_bytes(lines.to_bytes()) == lines


# -- the org's model, kept by the text's content -------------------------------------------------


def _text_file(data: bytes = UNSTRUCTURED) -> library.Content:
    return library.file_content("policy.txt", data)


async def test_unstructured_text_is_read_by_the_models_profile_in_one_call(db, model):
    model.answer = PROFILE
    document_id = await _add(db, UNSTRUCTURED, "policy.txt")

    assert len(model.prompts) == 1
    assert model.schemas == [structure_model.TEXT_SCHEMA]
    asked = model.prompts[0]
    assert "plain text" in asked and "first_line" in asked
    sample = json.loads(asked[len(structure_model.TEXT_BRIEF.rules) :])
    assert sample["sample"][0]["text"] == "Client records" and "opens" in sample["sample"][0]
    assert await _sections(db, document_id) == list(TITLES)
    reading = await _reading(db, document_id)
    assert reading.structure == extract.PROFILE
    assert reading.profile == {
        "source": "model",
        "profile": PROFILE,
        "model": "fake:reader",
        "refused": None,
    }
    assert reading.lines is not None

    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _text_file(), model_db=db)
    assert len(model.prompts) == 1, "the profile kept for its content is applied again"


async def test_structured_text_never_calls_the_model(db, model):
    document_id = await _add(db, b"POLICY\n\nClient records are kept seven years.\n", "p.txt")
    assert model.prompts == []
    reading = await _reading(db, document_id)
    assert reading.structure == extract.VISUAL and reading.lines is None


async def test_a_text_profile_that_does_not_fit_leaves_the_rules_to_read_it(db, model):
    model.answer = {"contents": None, "index": None, "levels": [{"size": 14}]}
    document_id = await _add(db, UNSTRUCTURED, "policy.txt")

    assert await _sections(db, document_id) == [None]
    reading = await _reading(db, document_id)
    assert reading.structure == extract.POSITION
    assert reading.profile is not None and reading.profile["profile"] is None
    assert "which plain text does not carry" in reading.profile["refused"]


@pytest.mark.parametrize("off", ["setting", "model"])
async def test_with_the_setting_off_or_no_model_named_the_rules_read_text(db, model, off):
    if off == "setting":
        model.on = False
    else:
        model.named = False
    document_id = await _add(db, UNSTRUCTURED, "policy.txt")

    assert model.prompts == []
    reading = await _reading(db, document_id)
    assert reading.structure == extract.POSITION and reading.profile is None
    assert reading.lines is not None, "its lines are kept for a steward's correction"


async def test_a_stewards_correction_of_text_wins_until_the_file_changes(db, model):
    model.on = False
    document_id = await _add(db, UNSTRUCTURED, "policy.txt")
    assert await _sections(db, document_id) == [None]

    async with db.acquire() as conn:
        with pytest.raises(library.LibraryRefused, match="which plain text does not carry"):
            await library.correct_reading(conn, document_id, {"levels": [{"bold": True}]}, None)
        await library.correct_reading(conn, document_id, PROFILE, "steward-1")
    reading = await _reading(db, document_id)
    assert reading.profile is not None
    assert reading.profile["source"] == "steward" and reading.profile["by"] == "steward-1"
    assert await _sections(db, document_id) == list(TITLES)

    model.on = True
    model.answer = {"levels": [{"size": 14}]}
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _text_file(), model_db=db)
    assert model.prompts == [], "the correction is kept for the unchanged file"
    assert await _sections(db, document_id) == list(TITLES)

    changed = UNSTRUCTURED + b"\n" + _block("Disposal").encode()
    model.answer = PROFILE
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _text_file(changed), model_db=db)
    assert len(model.prompts) == 1, "a changed file is read afresh"
    assert (await _reading(db, document_id)).profile["source"] == "model"
    assert (await _sections(db, document_id))[-1] == "Disposal"


async def test_a_correction_of_structured_text_is_refused(db, model):
    document_id = await _add(db, b"POLICY\n\nClient records are kept seven years.\n", "p.txt")
    async with db.acquire() as conn:
        with pytest.raises(library.LibraryRefused, match="found no structure in"):
            await library.correct_reading(conn, document_id, PROFILE, None)
