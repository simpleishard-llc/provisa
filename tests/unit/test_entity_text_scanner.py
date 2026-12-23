# Copyright (c) 2026 Kenneth Stott
# Canary: 3d9b7f2a-6e1c-4a5b-8f0d-c2a4e6b8d197
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 COST: the rotating scanner rescans an item only when its fingerprint (content,
pattern list, model, narrowing) changed; a text's work is keyed by its content, so a section
related to several domains is scanned once and written to each; the budget stops a cycle
part-way, and the next resumes; progress is one status line. And the scope the tags give, the
link rows of the mentions, and the found edges aggregated from them."""

# Requirements: REQ-2282

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.entities.build import LINK_COLUMNS
from provisa.entities.text import patterns as pl
from provisa.entities.text.found import aggregate
from provisa.entities.text.matcher import Mention
from provisa.entities.text.mentions import (
    SCHEMA_MENTION,
    TextRow,
    link_rows,
    store_statements,
    without_excluded,
)
from provisa.entities.text.ner import Proposal
from provisa.entities.text.scanner import (
    ScanContext,
    Scanned,
    TextBook,
    TextScanFailed,
    content_key,
    run_cycle,
    scan_item,
    status_line,
)
from provisa.entities.text.scope import ScanTarget, ScopeRefused, narrowing, targets

_WIDGET = pl.PatternKey(pl.ENTITY, "k-widget", entity="product")
_EMAIL = pl.PatternKey(pl.COLUMN, "7.customer_email", table_id=7)


def _target(table_id: int, domain: str = "sales", *, sections: bool = False) -> ScanTarget:
    return ScanTarget(
        table_id=table_id,
        source_id="pg",
        schema_name="public",
        table_name=f"t{table_id}",
        domain_id=domain,
        column_name="body",
        sections=sections,
    )


def _row(text: str) -> TextRow:
    return TextRow(text, content_key(text))


class _Source:
    def __init__(self, texts: dict[str, list[TextRow]]) -> None:
        self.texts = texts
        self.written: list[tuple[str, list[tuple[TextRow, list[Mention]]]]] = []
        self.settled: list[Proposal] = []
        self.reads: list[str] = []

    async def read(self, target: ScanTarget) -> list[TextRow]:
        self.reads.append(target.item_id)
        if target.item_id not in self.texts:
            raise RuntimeError(f"no table {target.table_name}")
        return self.texts[target.item_id]

    async def settle(self, target: ScanTarget, proposals: list[Proposal]) -> list[Mention]:
        self.settled.extend(proposals)
        return []

    async def write(self, target: ScanTarget, found: list[tuple[TextRow, list[Mention]]]) -> None:
        self.written.append((target.item_id, found))


class _Analysis:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str, names: frozenset[str] | None) -> Scanned:
        self.calls.append(text)
        if "widget" in text:
            return Scanned((Mention(_WIDGET, "widget pro", 1.0, (0, 10)),))
        return Scanned()


def _ctx(analysis: _Analysis, patterns_fp: str = "p1", model_fp: str = "m1") -> ScanContext:
    return ScanContext(patterns_fp, model_fp, analysis)


# -- fingerprints and reuse ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_unchanged_item_is_not_rescanned_and_a_change_of_any_part_rescans_it():
    target = _target(1)
    source = _Source({target.item_id: [_row("two widget pro units")]})
    analysis = _Analysis()
    book = TextBook()
    first = await scan_item(target, source, _ctx(analysis), book, budget=None, now="t")
    assert (first.written, first.analyzed) == (True, 1)
    again = await scan_item(target, source, _ctx(analysis), book, budget=None, now="t")
    assert (again.written, again.analyzed) == (False, 0)
    # The pattern list changed: rescanned, the text analyzed afresh.
    moved = await scan_item(target, source, _ctx(analysis, "p2"), book, budget=None, now="t")
    assert (moved.written, moved.analyzed) == (True, 1)
    # The model changed.
    model = await scan_item(target, source, _ctx(analysis, "p2", "m2"), book, budget=None, now="t")
    assert (model.written, model.analyzed) == (True, 1)
    # The content changed: only the new text is analyzed.
    source.texts[target.item_id] = [_row("two widget pro units"), _row("a new note")]
    content = await scan_item(
        target, source, _ctx(analysis, "p2", "m2"), book, budget=None, now="t"
    )
    assert (content.written, content.analyzed) == (True, 1)
    assert analysis.calls[-1] == "a new note"


@pytest.mark.asyncio
async def test_a_sections_content_is_scanned_once_and_written_to_each_domain_copy():
    a, b = _target(10, "la", sections=True), _target(11, "lb", sections=True)
    section = TextRow("Customer email is encrypted. widget", "c" * 64, "doc1-0")
    source = _Source({a.item_id: [section], b.item_id: [section]})
    analysis = _Analysis()
    book = TextBook()
    await scan_item(a, source, _ctx(analysis), book, budget=None, now="t")
    await scan_item(b, source, _ctx(analysis), book, budget=None, now="t")
    assert analysis.calls == [section.text]  # one analysis, keyed by content_sha256
    assert [item for item, _ in source.written] == [a.item_id, b.item_id]
    assert source.written[0][1] == source.written[1][1]


@pytest.mark.asyncio
async def test_a_narrowing_is_part_of_the_content_key():
    wide = _target(1)
    narrow = ScanTarget(2, "pg", "public", "t2", "sales", "body", names=frozenset({"product"}))
    text = _row("two widget pro units")
    source = _Source({wide.item_id: [text], narrow.item_id: [text]})
    analysis = _Analysis()
    book = TextBook()
    await scan_item(wide, source, _ctx(analysis), book, budget=None, now="t")
    await scan_item(narrow, source, _ctx(analysis), book, budget=None, now="t")
    assert len(analysis.calls) == 2


@pytest.mark.asyncio
async def test_proposals_are_settled_once_per_content():
    class _Proposing(_Analysis):
        def __call__(self, text, names):
            self.calls.append(text)
            return Scanned((), (Proposal("organization", "Globex", 0.8, "review", (0, 6)),))

    a, b = _target(1), _target(2, "other")
    text = _row("Globex")
    source = _Source({a.item_id: [text], b.item_id: [text]})
    book = TextBook()
    analysis = _Proposing()
    await scan_item(a, source, _ctx(analysis), book, budget=None, now="t")
    await scan_item(b, source, _ctx(analysis), book, budget=None, now="t")
    assert len(source.settled) == 1  # the second copy reused the text's result


# -- the rotation and the budget -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_budget_stops_a_cycle_part_way_and_the_next_resumes_and_starts_over():
    one, two = _target(1), _target(2)
    source = _Source(
        {
            one.item_id: [_row(f"note {i}") for i in range(3)],
            two.item_id: [_row("widget pro"), _row("other")],
        }
    )
    analysis = _Analysis()
    book = TextBook()
    await run_cycle([one, two], source, _ctx(analysis), book, budget=2, now="t")
    assert (book.cursor, book.pending, source.written) == (0, {one.item_id: 1}, [])
    line = status_line(book, [one, two], placement="server", budget=2)
    assert "0 of 2 items current" in line and "(1 texts left)" in line
    await run_cycle([one, two], source, _ctx(analysis), book, budget=2, now="t")
    # The first item finished with one new text, the second started and stopped.
    assert [item for item, _ in source.written] == [one.item_id]
    assert book.pending == {two.item_id: 1}
    await run_cycle([one, two], source, _ctx(analysis), book, budget=2, now="t")
    assert [item for item, _ in source.written] == [one.item_id, two.item_id]
    # Past the last item it started over; the first, unchanged, needed no rescan.
    assert (book.cursor, book.cycle) == (1, 1)
    assert len(analysis.calls) == 5  # each text analyzed once
    line = status_line(book, [one, two], placement="server", budget=2)
    assert line.startswith("Text scan: 2 of 2 items current; pass 2")
    assert "budget 2 texts per cycle on the Provisa server" in line


@pytest.mark.asyncio
async def test_a_failing_item_is_recorded_the_cycle_goes_on_and_the_failure_is_raised():
    broken, fine = _target(1), _target(2)
    source = _Source({fine.item_id: [_row("widget pro")]})
    book = TextBook()
    with pytest.raises(TextScanFailed) as failed:
        await run_cycle([broken, fine], source, _ctx(_Analysis()), book, budget=10, now="t")
    assert list(failed.value.errors) == [broken.item_id]
    assert [item for item, _ in source.written] == [fine.item_id]
    assert "1 failed" in status_line(book, [broken, fine], placement="server", budget=10)


def test_the_status_line_says_when_nothing_is_tagged():
    assert status_line(TextBook(), [], placement="server", budget=1) == (
        "Text scan: nothing is tagged natural_language"
    )


# -- the scope -------------------------------------------------------------------------------------


def test_the_bare_tag_searches_everything_and_a_parameter_narrows_it():
    assert narrowing("natural_language") is None
    assert narrowing("natural_language:product, person") == frozenset({"product", "person"})
    with pytest.raises(ScopeRefused):
        narrowing("natural_language:product,,person")
    with pytest.raises(ScopeRefused):
        narrowing("entity-search:product")


def test_each_natural_language_column_is_a_target_a_sections_body_marked_as_sections():
    tables = {
        1: {
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "notes",
            "domain_id": "sales",
            "sections": False,
        },
        2: {
            "source_id": "derived",
            "schema_name": "views",
            "table_name": "library_sections__p",
            "domain_id": "policy",
            "sections": True,
        },
    }
    assigned = [
        {"tag_id": "natural_language:product", "table_id": 1, "column_name": "body"},
        {"tag_id": "natural_language", "table_id": 1, "column_name": "title"},
        {"tag_id": "natural_language", "table_id": 2, "column_name": "body"},
        {"tag_id": "natural_language", "table_id": 3, "column_name": "gone"},
    ]
    found = {(t.table_id, t.column_name): (t.names, t.sections) for t in targets(assigned, tables)}
    assert found == {
        (1, "body"): (frozenset({"product"}), False),
        (1, "title"): (None, False),
        (2, "body"): (None, True),
    }


# -- link rows and found edges ---------------------------------------------------------------------


def test_mentions_become_link_rows_keyed_by_kind_with_the_text_as_the_raw_value():
    target = _target(1)
    note = _row("two widget pro units")
    rows = link_rows(
        target,
        [
            (
                note,
                [
                    Mention(_WIDGET, "Widget Pro", 1.0, (0, 10)),
                    Mention(_EMAIL, "customer email", 0.9, (0, 14)),
                ],
            )
        ],
        now="2026-12-01 00:00:00",
    )
    assert [r[:14] for r in rows] == [
        (
            "text:entity:product",
            "k-widget",
            "t1.body",
            "t1",
            "body",
            note.text,
            "widget pro",
            "mention",
            None,
            None,
            1.0,
            "mention",
            "mention",
            None,
        ),
        (
            SCHEMA_MENTION,
            "7.customer_email",
            "t1.body",
            "t1",
            "body",
            note.text,
            "customer email",
            "mention",
            None,
            None,
            0.9,
            "mention",
            "mention",
            None,
        ),
    ]
    assert all(len(r) == len(LINK_COLUMNS) for r in rows)
    trees = store_statements(exp.table_("l", db="s", quoted=True), target, rows)
    statements = [t.sql(dialect="postgres") for t in trees]
    # REQ-2281 (amended 2026-12-04): a standing link table gains the rung columns.
    assert statements[1:3] == [
        'ALTER TABLE "s"."l" ADD COLUMN IF NOT EXISTS rung TEXT',
        'ALTER TABLE "s"."l" ADD COLUMN IF NOT EXISTS rung_key_space TEXT',
    ]
    assert statements[3] == (
        "DELETE FROM \"s\".\"l\" WHERE source_ref = 't1.body' AND entity LIKE 'text:%'"
    )
    assert statements[4].startswith('INSERT INTO "s"."l" (entity, hub_key, source_ref')


def test_an_excluded_link_is_never_written():
    target = _target(1)
    note = _row("two widget pro units")
    rows = link_rows(target, [(note, [Mention(_WIDGET, "widget pro", 1.0, (0, 10))])], now="t")
    excluded = [("product", "sales", "t1", "body", note.text, "k-widget")]
    assert without_excluded(rows, "sales", excluded) == []
    assert without_excluded(rows, "other", excluded) == rows


def test_a_columns_edges_are_a_share_of_its_rows_and_a_sections_its_own():
    column = _target(1)
    found = [
        (_row("widget pro"), [Mention(_WIDGET, "widget pro", 1.0, (0, 10))]),
        (_row("nothing"), []),
    ]
    [edge] = aggregate(column, found)
    assert (edge.target_key, edge.score, edge.mentions, edge.section_id) == ("k-widget", 0.5, 1, "")
    sections = _target(2, sections=True)
    found = [
        (
            TextRow("customer email", "c1", "doc-0"),
            [Mention(_EMAIL, "customer email", 0.9, (0, 14))],
        ),
        (
            TextRow("customer emails", "c2", "doc-1"),
            [Mention(_EMAIL, "customer emails", 0.9, (0, 15))],
        ),
    ]
    edges = aggregate(sections, found)
    assert [(e.section_id, e.target_kind, e.score, e.mentions) for e in edges] == [
        ("doc-0", "column", 0.9, 1),
        ("doc-1", "column", 0.9, 1),
    ]
