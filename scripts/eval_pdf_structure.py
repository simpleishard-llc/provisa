# Copyright (c) 2026 Kenneth Stott
# Canary: c3f19a7e-0b52-4d86-9e3a-5f7d1b2e8c40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Score how unstructured PDFs and plain text are read: by the rules alone, and by a reading profile
from a model (REQ-2389, amended 2026-12-19).

    .venv/bin/python scripts/eval_pdf_structure.py --model anthropic:claude-haiku-4-5

Each PDF and plain text of the eval set (tests/fixtures/pdf_structure_eval.py: cases and
text_cases) is read by the rules, then the
model is shown its sample and the reading rules (provisa.reference_library.structure_model) and
its profile is applied when it fits the document. Each reading's outline -- its headings, each
with its level -- is scored against the document's expected outline: precision, recall and F1 of
the (level, heading) pairs, and whether the outline is exactly right. A document with no
headings expected scores 1 when none are found. The model's key is read from the vendor's own
environment variable (ANTHROPIC_API_KEY, OPENAI_API_KEY ...), as ProvisaLLMClient reads it.

The model is called once per document. Without ``--model`` the rules alone are scored.
"""

# Requirements: REQ-2389

from __future__ import annotations

import argparse
import asyncio
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from provisa.reference_library import extract, structure_model  # noqa: E402
from tests.fixtures.pdf_structure_eval import Case, cases, text_cases  # noqa: E402

Outline = list[tuple[int, str]]


def outline_of(document: extract.Document) -> Outline:
    """A reading's headings, each with its level, in reading order."""
    return [(len(s.path), s.path[-1]) for s in document.sections if s.path]


def score(found: Outline, expected: Outline) -> tuple[float, float, float, bool]:
    """Precision, recall and F1 of ``found``'s (level, heading) pairs against ``expected``, and
    whether ``found`` is exactly ``expected``."""
    if not found and not expected:
        return 1.0, 1.0, 1.0, True
    hits = sum((collections.Counter(found) & collections.Counter(expected)).values())
    precision = hits / len(found) if found else 0.0
    recall = hits / len(expected) if expected else 0.0
    f1 = 2 * precision * recall / (precision + recall) if hits else 0.0
    return precision, recall, f1, found == expected


def _model(named: str) -> structure_model.Call:
    from provisa.core.secrets_providers import set_many_organisations_resolver
    from provisa.llm.client import ProvisaLLMClient

    # A script run on one machine: one organization, whose vendor keys are the environment's.
    set_many_organisations_resolver(lambda: False)
    vendor, _, model = named.partition(":")
    if not model:
        raise SystemExit(f"--model is vendor:model, not {named!r}")
    config = {"ai_models": {structure_model.OPERATION: {"vendor": vendor, "model": model}}}
    client = ProvisaLLMClient(structure_model.OPERATION, config=config, api_keys={})
    problem = client.key_problem()
    if problem is not None:
        raise SystemExit(f"{named} cannot run: {problem}")

    async def call(text: str, brief: structure_model.Brief) -> str:
        answered = await client.complete_detailed(
            text,
            system=brief.system,
            max_tokens=structure_model.ANSWER_TOKENS,
            reasoning_off=True,
            json_schema=brief.schema,
            json_name="reading_profile",
        )
        return answered.text

    return call


async def _read(case: Case, call: structure_model.Call | None) -> dict:
    if case.media_type == extract.PLAIN:
        lines = extract.text_lines(case.data, case.name)
    else:
        lines = extract.pdf_lines(case.data, case.name)
    rules = extract.read_pdf(lines, case.name)
    row = {
        "case": case.name,
        "what": case.what,
        "structure": rules.structure,
        "media_type": case.media_type,
    }
    row["rules"] = score(outline_of(rules), list(case.outline))
    if call is not None:
        brief = structure_model.BRIEFS[case.media_type]
        text = await call(structure_model.prompt(extract.pdf_sample(lines), brief), brief)
        profile, refused = structure_model.answered(text, lines)
        read = rules if profile is None else extract.read_pdf(lines, case.name, profile)
        row["model"] = score(outline_of(read), list(case.outline))
        row["profile"] = None if profile is None else profile.to_json()
        row["refused"] = refused or None
    return row


def _said(scored: tuple[float, float, float, bool]) -> str:
    p, r, f1, exact = scored
    return f"P {p:.2f} R {r:.2f} F1 {f1:.2f}{' exact' if exact else ''}"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", help="vendor:model to decide each PDF's reading profile")
    args = parser.parse_args()
    call = _model(args.model) if args.model else None
    rows = [await _read(case, call) for case in [*cases(), *text_cases()]]
    for row in rows:
        print(f"{row['case']:<18} rules: {_said(row['rules'])}", end="")
        if call is not None:
            print(f" | model: {_said(row['model'])}", end="")
            if row["refused"]:
                print(f" (profile not used: {row['refused']})", end="")
        print()
    for kind, media in (("PDF", extract.PDF), ("plain text", extract.PLAIN)):
        some = [r for r in rows if r["media_type"] == media]
        for side in ("rules", "model") if call is not None else ("rules",):
            f1 = sum(r[side][2] for r in some) / len(some)
            exact = sum(1 for r in some if r[side][3])
            print(f"{kind} {side}: mean F1 {f1:.2f}, exact outlines {exact} of {len(some)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
