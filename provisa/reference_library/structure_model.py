# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e9c2a-7d41-4f8e-a3c6-1e9d2f7b4a60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An unstructured PDF's reading profile, by the org's model (REQ-2389, amended 2026-12-19).

A PDF the rules find no structure in -- no bookmarks, no heading numbers that run in sequence, no
lines set clearly apart, so it is read by position -- may be read by a profile the org's model
decides: the pages its table of contents and its index run over, and the style that marks each
heading level. The model is shown a sample of the document's lines with their style features
(extract.pdf_sample) and a brief of the reading rules, and answers with the profile, not with each
line's level. The rules then apply it to every line (extract.read_pdf). A profile that does not
fit the document (extract.misfit) is not used, and the rules read it alone.

The model is the one the org's AI Models settings name for :data:`OPERATION`, called with the
org's own vendor keys, and only while the org's setting (:data:`SETTINGS_KEY`.:data:`SETTING`) is
on. With no model named for it, or the setting off, the rules decide. Any other format never
calls the model.

The answer is kept with the document, for its content (store.reading_of_content), so an unchanged
file is never sent again, a refused profile included. A steward may correct the profile; the
correction replaces it until the file changes (:func:`correct`).
"""

# Requirements: REQ-2389

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.reference_library import extract, store

if TYPE_CHECKING:
    from provisa.core.database import Database

log = logging.getLogger(__name__)

#: The ``ai_models`` entry that names the model reading unstructured PDFs.
OPERATION = "library_pdf_structure"
#: The org setting (provisa.core.org_settings) that turns it on, and its field.
SETTINGS_KEY = "library"
SETTING = "pdf_structure_by_model"
#: Where the model and its vendor's key are set, as the admin navigation names it.
WHERE_TO_SET = "Admin, AI Models"
#: Who decided a profile, as kept.
MODEL, STEWARD = "model", "steward"
#: The longest answer asked of the model, in tokens: one small JSON object.
ANSWER_TOKENS = 2048

SYSTEM = "You read the layout of a PDF document to decide how its structure is read."

_NUMBER_OR_NULL = {"type": ["number", "null"]}
_FLAG = {"type": ["boolean", "null"]}
_TEXT_OR_NULL = {"type": ["string", "null"]}


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_PAGES = {
    "anyOf": [
        {"type": "null"},
        _object({"first_page": {"type": "integer"}, "last_page": {"type": "integer"}}),
    ]
}
#: The JSON schema of the model's answer: extract.ReadingProfile.to_json's shape.
SCHEMA = _object(
    {
        "contents": _PAGES,
        "index": _PAGES,
        "levels": {
            "type": "array",
            "items": _object(
                {
                    "size": _NUMBER_OR_NULL,
                    "bold": _FLAG,
                    "italic": _FLAG,
                    "caps": _FLAG,
                    "numbered": _TEXT_OR_NULL,
                    "font": _TEXT_OR_NULL,
                }
            ),
        },
    }
)

#: The reading rules the model is briefed with.
_RULES = """\
Decide the document's reading profile. The reading rules then apply it to every line.

Reading rules:
- A heading is a short line (at most 14 words, not a sentence) that starts a section. Body text,
  list items, captions and table rows are not headings.
- Heading levels are told apart by style. Give each level's style, outermost first, with these
  fields: size (points), bold, italic, caps (all capitals), numbered (an example of the level's
  heading number, such as 1, 1.2, A., (a), I. or Article 1), font (its family). Name a field only
  when every heading of that level shares it and it sets the level apart from body text and from
  the other levels; leave the rest null. A level names at least one field.
- A table of contents (a run of entries, often after dot leaders, ending in page numbers, often
  headed Contents) is left out. Give the pages it runs over, or null when it has none. A list of
  figures or tables counts as part of it.
- A back-of-book index (short terms followed by comma-separated page numbers or ranges, often
  alphabetised, with see / see also references) is left out. Give the pages it runs over, or null.
- A glossary at the back is not an index.
- When the document has no headings, give an empty list of levels.

The document: its pages and lines counted, its body text's style, and a sample of its lines (each
with its page, text, style, the heading number it opens with, and whether it stands alone with
space around it):
"""


def prompt(sample: dict[str, Any]) -> str:
    """What the model is asked: the reading rules, then the document's sample."""
    return _RULES + json.dumps(sample, separators=(",", ":"))


#: A call to the model: the prompt in, its answer's text out.
Call = Callable[[str], Awaitable[str]]


@dataclass(frozen=True)
class Model:
    """The org's model for reading PDFs: its name (``vendor:model``) and the call that asks it."""

    name: str
    call: Call


class ModelUnavailable(ValueError):
    """A model named for reading PDFs, with the setting on, that cannot run: said naming why."""


def enabled(config: dict[str, Any]) -> bool:
    """Whether the org's setting is on in the resolved ``config``."""
    return (config.get(SETTINGS_KEY) or {}).get(SETTING) is True


def named(config: dict[str, Any]) -> bool:
    """Whether the resolved ``config`` names a model for :data:`OPERATION`."""
    choice = (config.get("ai_models") or {}).get(OPERATION)
    return bool(choice.get("model") if isinstance(choice, dict) else choice)


async def model_for(model_db: Database) -> Model | None:
    """The org's model for reading PDFs, or None when the setting is off or no model is named for
    it (the rules decide). A named model that cannot run (no key for its vendor) is refused
    (:class:`ModelUnavailable`)."""
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.core.org_settings import resolve_org_config
    from provisa.core.request_context import current_org
    from provisa.llm.client import ProvisaLLMClient
    from provisa.security.redaction import client_redact

    config = await resolve_org_config(model_db)
    if not (enabled(config) and named(config)):
        return None
    client = ProvisaLLMClient(OPERATION, config=config, api_keys=await read_org_api_keys(model_db))
    problem = client.key_problem()
    name = f"{client.vendor}:{client.model}"
    if problem is not None:
        raise ModelUnavailable(f"{name} cannot read PDFs: {problem}. Set one under {WHERE_TO_SET}")
    org_id = current_org.get()

    async def call(text: str) -> str:
        answered = await client.complete_detailed(
            client_redact(text, org_id),
            system=SYSTEM,
            max_tokens=ANSWER_TOKENS,
            # Reasoning off: the profile is read off the sample, and a model that reasons by
            # default spends its output limit before any answer (provisa.term_finding.model).
            reasoning_off=True,
            json_schema=SCHEMA,
            json_name="reading_profile",
        )
        return answered.text

    return Model(name, call)


def _kept(source: str, profile: extract.ReadingProfile | None, **said: Any) -> dict[str, Any]:
    return {
        "source": source,
        "profile": None if profile is None else profile.to_json(),
        **said,
    }


def _answered(text: str, lines: extract.PdfLines) -> tuple[extract.ReadingProfile | None, str]:
    """The profile a model's answer gives, or None with why it is not used: it is not a profile,
    or it does not fit the document."""
    try:
        profile = extract.ReadingProfile.from_json(json.loads(text))
    except json.JSONDecodeError as exc:
        return None, f"its answer is not JSON: {exc}"
    except extract.ProfileRefused as exc:
        return None, str(exc)
    reason = extract.misfit(profile, lines)
    return (None, reason) if reason is not None else (profile, "")


async def read_pdf(
    data: bytes, name: str, sha256: str, model_db: Database
) -> tuple[extract.Document, store.Reading]:
    """A PDF read into its sections, and how it was read. A profile kept for its content is
    applied (a steward's always, the model's while the setting is on), and the model is not asked
    again. Else the rules read it; when they find no structure and the org's model is on, the
    model is asked once for its profile, which is applied when it fits the document."""
    lines = extract.pdf_lines(data, name)
    rules = extract.read_pdf(lines, name)
    unstructured = rules.structure == extract.POSITION
    async with model_db.acquire() as conn:
        kept = await store.reading_of_content(conn, sha256)
    if kept is not None and kept.profile is not None:
        held = kept.profile
        if held.get("source") == STEWARD or (await model_for(model_db)) is not None:
            kept_lines = kept.lines or (lines.to_bytes() if unstructured else None)
            if held.get("profile") is None:  # the model's profile did not fit: the rules read it
                return rules, store.Reading(rules.structure, held, kept_lines)
            profile = extract.ReadingProfile.from_json(held["profile"])
            return extract.read_pdf(lines, name, profile), store.Reading(
                extract.PROFILE, held, kept_lines
            )
    if not unstructured:
        return rules, store.Reading(rules.structure)
    model = await model_for(model_db)
    if model is None:
        return rules, store.Reading(rules.structure, None, lines.to_bytes())
    profile, refused = _answered(await model.call(prompt(extract.pdf_sample(lines))), lines)
    if profile is None:
        log.info("the profile %s gave %r does not fit it: %s", model.name, name, refused)
        held = _kept(MODEL, None, model=model.name, refused=refused)
        return rules, store.Reading(rules.structure, held, lines.to_bytes())
    held = _kept(MODEL, profile, model=model.name, refused=None)
    return extract.read_pdf(lines, name, profile), store.Reading(
        extract.PROFILE, held, lines.to_bytes()
    )


def correct(
    reading: store.Reading, raw: Any, name: str, by: str | None
) -> tuple[extract.Document, store.Reading]:
    """A steward's correction of a PDF's reading profile, applied to its kept lines; refused
    (extract.ProfileRefused) when it is not a profile, or does not fit the document, naming why.
    It replaces the profile until the file changes."""
    if reading.lines is None:
        raise extract.ProfileRefused(
            "only a PDF the rules found no structure in is read by a profile; this one's "
            f"structure is {reading.structure or 'not a PDF'}"
        )
    lines = extract.PdfLines.from_bytes(reading.lines)
    profile = extract.ReadingProfile.from_json(raw)
    reason = extract.misfit(profile, lines)
    if reason is not None:
        raise extract.ProfileRefused(f"the profile does not fit the document: {reason}")
    held = _kept(STEWARD, profile, by=by)
    return extract.read_pdf(lines, name, profile), store.Reading(
        extract.PROFILE, held, reading.lines
    )
