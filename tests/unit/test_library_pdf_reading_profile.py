# Copyright (c) 2026 Kenneth Stott
# Canary: 2c7f4b19-8e3d-4a65-b0d2-9f1e6a3c5d84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-19): an unstructured PDF -- no bookmarks, no heading numbers that run
in sequence, no lines set clearly apart -- may be read by a reading profile the org's model
decides: where its table of contents and index run, and the style of each heading level. The
rules apply the profile to every line. It is kept for the PDF's content, so an unchanged file is
never sent again; a profile that does not fit the document is not used; a steward's correction
replaces it until the file changes. Any other format, a model not named, or the setting off: the
rules alone."""

# Requirements: REQ-2389

from __future__ import annotations

import json
import types
from typing import Any

import pytest
from sqlalchemy import insert

from provisa.core.schema_org import domains
from provisa.reference_library import extract, library, store, structure_model
from tests.unit.library_structure_double import Mark, Text, pdf

SCHEMA = "org_default"
HEADING = 10.6


def _page(first: str, second: str) -> list[Text]:
    """A page of two sections whose headings are set a little larger than the body text, too
    little for the rules to tell, and stand close above their paragraphs. Each paragraph names
    its section, so no line repeats from page to page as a running header would."""
    a, b = first.lower(), second.lower()
    return [
        Text(first, 740, HEADING),
        Text(f"The firm keeps its {a} for every client it serves and reviews", 727),
        Text(f"the {a} once a year against the policy the board has set", 714),
        Text(f"and keeps each review of the {a} for the auditors to see.", 701),
        Text(second, 677, HEADING),
        Text(f"The {b} are kept for seven years after the account closes and", 664),
        Text(f"then the {b} move to cold storage under the records team", 651),
        Text(f"who answer for every request to read or destroy the {b}.", 638),
    ]


UNSTRUCTURED = pdf([_page("Client records", "Retention"), _page("Reviews", "Archives")])
PROFILE = {"contents": None, "index": None, "levels": [{"size": HEADING}]}


def _headings(document: extract.Document) -> list[tuple[str, ...]]:
    return [s.path for s in document.sections]


# -- the profile, applied by the rules --------------------------------------------------------------


def test_the_rules_find_no_structure_in_the_unstructured_fixture_and_read_it_by_page():
    document = extract.read(UNSTRUCTURED, extract.PDF, "manual.pdf")
    assert document.structure == extract.POSITION
    assert [s.page for s in document.sections] == [1, 2]


def test_a_pdf_reports_how_its_structure_was_decided():
    bookmarked = pdf(
        [[Text("Overview", 700), Text("Body text.", 680)]], marks=[Mark("Overview", 0)]
    )
    plain = pdf([_page("Client records", "Retention")])
    assert extract.read(bookmarked, extract.PDF, "a.pdf").structure == extract.DECLARED
    numbered = pdf(
        [
            [
                Text("1 Scope", 740),
                Text("The firm keeps a record of every client it serves and reviews it.", 720),
                Text("2 Retention", 690),
                Text("Records are kept for seven years after the account closes.", 670),
            ]
        ]
    )
    assert extract.read(numbered, extract.PDF, "n.pdf").structure == extract.NUMBERED
    assert extract.read(plain, extract.PDF, "p.pdf").structure == extract.POSITION
    markdown = b"# Title\n\nText.\n"
    assert extract.read(markdown, extract.MARKDOWN, "a.md").structure is None


def test_a_profile_is_applied_to_every_line_as_if_declared():
    lines = extract.pdf_lines(UNSTRUCTURED, "manual.pdf")
    profile = extract.ReadingProfile.from_json(PROFILE)
    assert extract.misfit(profile, lines) is None
    document = extract.read_pdf(lines, "manual.pdf", profile)
    assert document.structure == extract.PROFILE
    assert _headings(document) == [
        ("Client records",),
        ("Retention",),
        ("Reviews",),
        ("Archives",),
    ]


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ({"levels": [{"size": 30}]}, "no line of the document is set as its heading level 1"),
        ({"levels": [{"size": 10}]}, "is the style of the body text"),
        ({"levels": [{"size": HEADING}, {"bold": False}]}, "is the style of the body text"),
        ({"contents": {"first_page": 2, "last_page": 4}, "levels": []}, "runs to page 4"),
        ({"contents": {"first_page": 1, "last_page": 2}, "levels": []}, "every page"),
        ({"levels": []}, "names no table of contents"),
    ],
)
def test_a_profile_that_does_not_fit_its_document_is_refused_by_name(raw, says):
    lines = extract.pdf_lines(UNSTRUCTURED, "manual.pdf")
    reason = extract.misfit(extract.ReadingProfile.from_json(raw), lines)
    assert reason is not None and says in reason


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ([], "an object"),
        ({"levels": [{}]}, "names no style"),
        ({"levels": [{"weight": 7}]}, "not a style"),
        ({"levels": [{"numbered": "xyz"}]}, "not a heading number"),
        ({"contents": {"first_page": 3, "last_page": 1}}, "before it starts"),
        ({"levels": [{"bold": "yes"}]}, "true, false or null"),
    ],
)
def test_a_profile_that_is_not_one_is_refused_by_name(raw, says):
    with pytest.raises(extract.ProfileRefused, match=says):
        extract.ReadingProfile.from_json(raw)


def test_the_sample_carries_each_lines_style_and_the_body_style():
    lines = extract.pdf_lines(UNSTRUCTURED, "manual.pdf")
    sample = extract.pdf_sample(lines)
    assert sample["pages"] == 2 and sample["lines"] == len(lines.lines)
    assert sample["body"]["size"] == 10
    first = sample["sample"][0]
    assert first["text"] == "Client records" and first["size"] == HEADING and first["page"] == 1
    assert set(first) >= {"bold", "italic", "caps", "font", "number", "alone"}


def test_kept_lines_read_back_the_same():
    lines = extract.pdf_lines(UNSTRUCTURED, "manual.pdf")
    assert extract.PdfLines.from_bytes(lines.to_bytes()) == lines


# -- the org's model, kept by the PDF's content -------------------------------------------------------


class _Model:
    """The org's model for reading PDFs, faked: every prompt it is sent, and the answer it gives."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.schemas: list[Any] = []
        self.answer: Any = PROFILE
        self.on = True
        self.named = True

    def config(self) -> dict[str, Any]:
        return {
            "ai_models": {structure_model.OPERATION: "reader" if self.named else ""},
            structure_model.SETTINGS_KEY: {structure_model.SETTING: self.on},
        }


@pytest.fixture
def model(monkeypatch) -> _Model:
    fake = _Model()

    class Client:
        vendor, model = "fake", "reader"

        def __init__(self, operation: str, config: Any, api_keys: Any) -> None:
            assert operation == structure_model.OPERATION

        def key_problem(self) -> None:
            return None

        async def complete_detailed(self, prompt: str, **asked: Any) -> Any:
            assert asked["json_schema"] in (structure_model.SCHEMA, structure_model.TEXT_SCHEMA)
            fake.prompts.append(prompt)
            fake.schemas.append(asked["json_schema"])
            return types.SimpleNamespace(text=json.dumps(fake.answer))

    async def resolved(model_db: Any) -> dict[str, Any]:
        return fake.config()

    async def no_keys(model_db: Any) -> dict[str, str]:
        return {}

    monkeypatch.setattr("provisa.core.org_settings.resolve_org_config", resolved)
    monkeypatch.setattr("provisa.core.org_secrets.read_org_api_keys", no_keys)
    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", Client)
    return fake


@pytest.fixture
def db(control_plane, monkeypatch):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
    pool = control_plane.org()
    monkeypatch.setattr(library, "_model_db", lambda: pool)
    return pool


def _file(data: bytes, name: str = "manual.pdf") -> library.Content:
    return library.file_content(name, data)


async def _add(db, data: bytes, name: str = "manual.pdf") -> int:
    async with db.acquire() as conn:
        return await library.add(
            conn,
            _file(data, name),
            source_kind=store.FILE,
            domains=["sales"],
            status=store.KEPT,
            added_by="alice",
        )


async def _sections(db, document_id: int) -> list[str | None]:
    async with db.acquire() as conn:
        return list(dict.fromkeys(p.section for p in await store.passages(conn, document_id)))


async def _reading(db, document_id: int) -> store.Reading:
    async with db.acquire() as conn:
        found = await store.reading(conn, document_id)
    assert found is not None
    return found


async def test_an_unstructured_pdf_is_read_by_the_models_profile_in_one_call(db, model):
    document_id = await _add(db, UNSTRUCTURED)

    assert len(model.prompts) == 1
    assert "Client records" in model.prompts[0] and "Reading rules" in model.prompts[0]
    assert await _sections(db, document_id) == [
        "Client records",
        "Retention",
        "Reviews",
        "Archives",
    ]
    reading = await _reading(db, document_id)
    assert reading.structure == extract.PROFILE
    assert reading.profile == {
        "source": "model",
        "profile": {"contents": None, "index": None, "levels": [{"size": HEADING}]},
        "model": "fake:reader",
        "refused": None,
    }
    assert reading.lines is not None


async def test_a_structured_pdf_or_any_other_format_never_calls_the_model(db, model):
    bookmarked = pdf([_page("Client records", "Retention")], marks=[Mark("Client records", 0)])
    await _add(db, bookmarked, "bookmarked.pdf")
    await _add(db, b"# Policy\n\nClient records are kept.\n", "policy.md")
    # Plain text with structure (a heading in capitals standing alone) is read by the rules.
    await _add(db, b"POLICY\n\nClient records are kept seven years.\n", "policy.txt")

    assert model.prompts == []


async def test_an_unchanged_file_is_never_sent_again(db, model):
    document_id = await _add(db, UNSTRUCTURED)
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _file(UNSTRUCTURED))

    assert len(model.prompts) == 1, "the profile kept for its content is applied again"
    assert await _sections(db, document_id) == [
        "Client records",
        "Retention",
        "Reviews",
        "Archives",
    ]


async def test_a_profile_that_does_not_fit_falls_back_to_the_rules_and_is_not_asked_again(
    db, model
):
    model.answer = {"contents": None, "index": None, "levels": [{"size": 10}]}
    document_id = await _add(db, UNSTRUCTURED)

    assert await _sections(db, document_id) == [None]
    reading = await _reading(db, document_id)
    assert reading.structure == extract.POSITION
    assert reading.profile is not None and reading.profile["profile"] is None
    assert "is the style of the body text" in reading.profile["refused"]
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _file(UNSTRUCTURED))
    assert len(model.prompts) == 1


async def test_an_answer_that_is_not_a_profile_falls_back_to_the_rules(db, model):
    model.answer = {"levels": [{"weight": 7}]}
    document_id = await _add(db, UNSTRUCTURED)

    assert (await _reading(db, document_id)).structure == extract.POSITION
    assert len(model.prompts) == 1


@pytest.mark.parametrize("off", ["setting", "model"])
async def test_with_the_setting_off_or_no_model_named_the_rules_decide(db, model, off):
    if off == "setting":
        model.on = False
    else:
        model.named = False
    document_id = await _add(db, UNSTRUCTURED)

    assert model.prompts == []
    reading = await _reading(db, document_id)
    assert reading.structure == extract.POSITION and reading.profile is None
    assert reading.lines is not None, "its lines are kept for a steward's correction"


async def test_a_named_model_with_no_key_refuses_the_read_by_name(db, model, monkeypatch):
    class Keyless:
        vendor, model = "fake", "reader"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def key_problem(self) -> str:
            return "no API key is set for fake"

    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", Keyless)
    with pytest.raises(library.LibraryRefused, match="no API key is set for fake"):
        await _add(db, UNSTRUCTURED)


async def test_a_stewards_correction_wins_until_the_file_changes(db, model):
    document_id = await _add(db, UNSTRUCTURED)
    corrected = {"contents": None, "index": None, "levels": [{"size": HEADING, "caps": False}]}
    async with db.acquire() as conn:
        await library.correct_reading(conn, document_id, corrected, "steward-1")
    reading = await _reading(db, document_id)
    assert reading.profile is not None
    assert reading.profile["source"] == "steward" and reading.profile["by"] == "steward-1"
    assert reading.profile["profile"]["levels"] == [{"size": HEADING, "caps": False}]

    model.answer = {"contents": None, "index": None, "levels": [{"size": 10}]}
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _file(UNSTRUCTURED))
    assert len(model.prompts) == 1, "the correction is kept for the unchanged file"
    assert (await _reading(db, document_id)).profile["source"] == "steward"
    assert await _sections(db, document_id) == [
        "Client records",
        "Retention",
        "Reviews",
        "Archives",
    ]

    model.answer = PROFILE
    changed = pdf([_page("Client records", "Retention"), _page("Reviews", "Disposal")])
    async with db.acquire() as conn:
        await library.new_version(conn, document_id, _file(changed))
    assert len(model.prompts) == 2, "a changed file is read afresh"
    assert (await _reading(db, document_id)).profile["source"] == "model"
    assert (await _sections(db, document_id))[-1] == "Disposal"


async def test_a_correction_that_does_not_fit_or_of_a_structured_pdf_is_refused(db, model):
    document_id = await _add(db, UNSTRUCTURED)
    async with db.acquire() as conn:
        with pytest.raises(library.LibraryRefused, match="does not fit the document"):
            await library.correct_reading(conn, document_id, {"levels": [{"size": 30}]}, None)
    bookmarked = pdf([_page("Client records", "Retention")], marks=[Mark("Client records", 0)])
    other = await _add(db, bookmarked, "bookmarked.pdf")
    async with db.acquire() as conn:
        with pytest.raises(library.LibraryRefused, match="found no structure in"):
            await library.correct_reading(conn, other, PROFILE, None)


# -- the API: the detail panel's reading, and a steward's correction --------------------------------


@pytest.fixture
def api(db, monkeypatch):
    from provisa.api.admin import reference_library_router as router

    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: None)
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)

    async def no_refresh(document_id, before):
        return None

    monkeypatch.setattr(router.domain_tables, "refresh_document", no_refresh)
    return router


def _request() -> Any:
    return types.SimpleNamespace(
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
            active_org_id="default",
        )
    )


async def test_the_detail_panel_says_how_a_pdfs_structure_was_read(db, model, api):
    document_id = await _add(db, UNSTRUCTURED)
    markdown = await _add(db, b"# Policy\n\nClient records are kept.\n", "policy.md")

    shown = await api.get_document(document_id, _request())
    assert shown["reading"] == {
        "structure": "profile",
        "profile": {
            "source": "model",
            "profile": {"contents": None, "index": None, "levels": [{"size": HEADING}]},
            "model": "fake:reader",
            "refused": None,
        },
        "correctable": True,
    }
    assert (await api.get_document(markdown, _request()))["reading"] is None


async def test_a_steward_corrects_the_profile_through_the_api(db, model, api):
    from provisa.api.errors import ApiError

    document_id = await _add(db, UNSTRUCTURED)
    corrected = {"contents": None, "index": None, "levels": [{"size": HEADING, "bold": False}]}
    answer = await api.correct_reading_profile(document_id, {"profile": corrected}, _request())
    assert answer["reading"]["profile"]["source"] == "steward"
    assert answer["reading"]["profile"]["by"] == "alice"
    shown = await api.get_document(document_id, _request())
    assert shown["reading"]["profile"]["profile"]["levels"] == [{"size": HEADING, "bold": False}]
    assert [p["section"] for p in shown["passage_list"]][0] == "Client records"

    with pytest.raises(ApiError) as refused:
        await api.correct_reading_profile(
            document_id, {"profile": {"levels": [{"size": 30}]}}, _request()
        )
    assert refused.value.status_code == 400
    assert "does not fit the document" in str(refused.value.detail)
