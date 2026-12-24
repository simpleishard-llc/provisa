# Copyright (c) 2026 Kenneth Stott
# Canary: b2e64f07-9d35-4c18-8a7b-50f1d8c3e692
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 13 (7c4b275eb1): a document is an entity grounded on the table that holds it, and
a text mention is an edge of the reserved type MENTIONS from the document's hub row to the hub row
it names, carrying the mention's span, spelling and score. The type comes from no term edge and is
served like any other entity edge type."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import asyncio

import duckdb
import pytest
from sqlglot import exp

from provisa.core.glossary import edge_alias_refusal
from provisa.entities.build import Exclusion, Grounding
from provisa.entities.governance import edge_inputs, with_link_masks
from provisa.entities.graph import EDGE_COLUMNS, MENTIONS, EdgeExclusion, MentionSource
from provisa.entities.mention_edges import documents_of, mention_rows
from provisa.entities.model import Entity
from provisa.entities.plans import DocumentTexts, EdgePlan, EntityPlan, GroundedColumn
from provisa.entities.runner import ScanBook, mentions_table, refresh_edges, refresh_plan
from provisa.entities.served import EDGES, HUB, edge_relationships, edge_table, hub_table
from provisa.entities.text import mentions
from provisa.entities.text.matcher import Mention
from provisa.entities.text.patterns import ENTITY, PatternKey
from provisa.entities.text.scope import ScanTarget
from provisa.reference_library.domain_tables import DOCUMENTS, SECTIONS, table_name
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import KEYRING, hub_key_of, store_ref
from tests.unit.test_entities_graph import Signals, _store

MEMO = Entity(name="memo", name_rules=("trim", "lowercase"))
#: Two hub rows of another entity a memo names.
ACME, GLOBEX = hub_key_of("company", "n||acme"), hub_key_of("company", "n||globex")
BODY = "Acme Inc. bought ACME stock"
TARGET = ScanTarget(9, "pg", "src", "memos", "crm", "body")


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute("CREATE TABLE src.memos (id INTEGER, title VARCHAR, body VARCHAR)")
    c.execute("INSERT INTO src.memos VALUES (1, 'First', ?), (2, 'Second', 'nothing')", [BODY])
    yield c
    c.close()


def _ground(table: str, column: str, role: str, key: tuple[str, ...]) -> GroundedColumn:
    node = exp.table_(table, db="src", quoted=True)
    return GroundedColumn(
        9, "pg", "src", Grounding("crm", table, node, column, role, None, key_columns=key)
    )


def _hubs(store, sources=None) -> None:
    grounded = sources or [_ground("memos", "title", "name", ("id",))]
    asyncio.run(
        refresh_plan(
            EntityPlan(5, MEMO, grounded, []),
            store,
            book=ScanBook(),
            now="2026-12-12 08:00:00",
            signals=Signals(),
            keys=KEYRING,
        )
    )


def _companies(con, store) -> None:
    """The hub of the entity the memos name, holding the two hub rows they name."""
    ref = store_ref(store, hub_table("company"))
    con.execute(f"CREATE TABLE {ref} (hub_key VARCHAR)")
    con.executemany(f"INSERT INTO {ref} VALUES (?)", [(ACME,), (GLOBEX,)])


def _scan(store, found, target=TARGET) -> None:
    """What the scanner writes of ``found`` (a text and its mentions) to the mentions table."""
    links = mentions.link_rows(target, found, now="t")
    table = mentions_table(target.domain_id)
    node = store.table(table.schema_name, table.table_name)

    async def write() -> None:
        await store.prepare()
        for s in mentions.mention_store_statements(
            node, target, mentions.mention_rows(target, found, links)
        ):
            await store.run(s)

    asyncio.run(write())


def _memo_texts(**over) -> MentionSource:
    given = {
        "domain_id": "crm",
        "table_name": "memos",
        "table_ref": exp.table_("memos", db="src", quoted=True),
        "text_column": "body",
        "row_entity": "memo",
        "row_table": "memos",
        "row_columns": ("id",),
        **over,
    }
    return MentionSource(**given)


def _refresh(store, sources, exclusions=(), hub_exclusions=(), book=None) -> None:
    plan = EdgePlan(
        declared=[],
        types=[],
        entities={"memo": MEMO},
        feeding={"memo": {"crm"}},
        exclusions=list(exclusions),
        hub_exclusions=list(hub_exclusions),
        documents=[DocumentTexts(9, "pg", "src", s) for s in sources],
    )
    asyncio.run(
        refresh_edges(
            plan, store, book=book or ScanBook(), now="2026-12-12 09:00:00", signals=Signals()
        )
    )


def _edges(con, store) -> list[tuple]:
    return sorted(
        con.execute(
            "SELECT from_key, type, to_key, score, origin, source_ref, span, spelling "
            f"FROM {store_ref(store, edge_table('crm'))}"
        ).fetchall()
    )


def _company(key: str, surface: str, score: float, start: int) -> Mention:
    return Mention(
        PatternKey(ENTITY, key, entity="company"), surface, score, (start, start + len(surface))
    )


FOUND = [
    (
        mentions.TextRow(BODY, "c1"),
        [_company(ACME, "ACME", 0.9, 17), _company(GLOBEX, "Globex", 0.8, 3)],
    )
]


@pytest.fixture
def scanned(con):
    store = _store(con)
    _hubs(store)
    _companies(con, store)
    _scan(store, FOUND)
    return store


FIRST = hub_key_of("memo", "n||first")


def test_a_mention_is_an_edge_from_its_document_to_the_entity_it_names(con, scanned):
    _refresh(scanned, [_memo_texts()])
    assert _edges(con, scanned) == sorted(
        [
            (FIRST, "MENTIONS", ACME, 0.9, "found", "memos#body", "17-21", "ACME"),
            (FIRST, "MENTIONS", GLOBEX, 0.8, "found", "memos#body", "3-9", "Globex"),
        ]
    )


def test_a_document_naming_itself_states_no_edge(con):
    store = _store(con)
    _hubs(store)
    itself = Mention(PatternKey(ENTITY, FIRST, entity="memo"), "First", 1.0, (0, 5))
    _scan(store, [(mentions.TextRow(BODY, "c1"), [itself])])
    _refresh(store, [_memo_texts()])
    assert _edges(con, store) == []


def test_a_new_scan_replaces_the_edges_and_an_exclusion_withholds_one(con, scanned):
    _refresh(scanned, [_memo_texts()])
    _scan(scanned, [(FOUND[0][0], [_company(ACME, "Acme Inc.", 1.0, 0)])])
    _refresh(scanned, [_memo_texts()])
    assert [(e[2], e[6], e[7]) for e in _edges(con, scanned)] == [(ACME, "0-9", "Acme Inc.")]
    _refresh(scanned, [_memo_texts()], exclusions=[EdgeExclusion(MENTIONS, FIRST, ACME)])
    assert _edges(con, scanned) == []
    _refresh(scanned, [_memo_texts()], hub_exclusions=[Exclusion(hub_key=ACME)])
    assert _edges(con, scanned) == []


def test_a_text_no_longer_scanned_leaves_no_edges(con, scanned):
    book = ScanBook()
    _refresh(scanned, [_memo_texts()], book=book)
    _refresh(scanned, [], book=book)
    assert _edges(con, scanned) == []


def test_before_the_first_scan_a_document_has_no_edges(con):
    store = _store(con)
    _hubs(store)
    _refresh(store, [_memo_texts()])
    assert _edges(con, store) == []


def test_an_edge_table_standing_without_the_mention_columns_is_replaced(con, scanned):
    ref = store_ref(scanned, edge_table("crm"))
    con.execute(f"CREATE TABLE {ref} (from_key VARCHAR, type VARCHAR)")
    _refresh(scanned, [_memo_texts()])
    assert len(_edges(con, scanned)) == 2
    assert [r[0] for r in con.execute(f"DESCRIBE {ref}").fetchall()] == [n for n, _ in EDGE_COLUMNS]


def test_a_section_s_mention_is_an_edge_from_the_document_it_is_part_of(con):
    library, sections = table_name(DOCUMENTS, "crm"), table_name(SECTIONS, "crm")
    con.execute(f'CREATE TABLE src."{library}" AS SELECT id, title FROM src.memos')
    con.execute(
        f'CREATE TABLE src."{sections}" AS SELECT 7 AS id, 1 AS document_id, ? AS body', [BODY]
    )
    store = _store(con)
    _hubs(store, [_ground(library, "title", "name", ("id",))])
    _companies(con, store)
    target = ScanTarget(4, "pg", "src", sections, "crm", "body", sections=True)
    _scan(store, FOUND, target)
    [document] = documents_of([target], [_source(3, library)])
    assert (document["row_entity"], document["row_table"]) == ("memo", library)
    read = _memo_texts(
        table_name=sections,
        table_ref=exp.table_(sections, db="src", quoted=True),
        row_table=document["row_table"],
        row_columns=document["row_columns"],
    )
    _refresh(store, [read])
    assert {(e[0], e[2]) for e in _edges(con, store)} == {(FIRST, ACME), (FIRST, GLOBEX)}


# -- which texts are documents, and how their mentions are served ----------------------------------


def _source(table_id: int, name: str, role: str = "name", entity: str = "memo") -> dict:
    return {
        "entity": entity,
        "table_id": table_id,
        "table_name": name,
        "domain_id": "crm",
        "role": role,
        "key_columns": ("id",),
    }


def test_a_text_column_is_a_document_s_only_where_its_rows_resolve_to_one():
    assert documents_of([TARGET], [_source(9, "memos", "attribute")]) == []
    assert documents_of([TARGET], [_source(8, "other")]) == []
    [d] = documents_of([TARGET], [_source(9, "memos")])
    assert (d["row_entity"], d["row_table"], d["row_columns"]) == ("memo", "memos", ("id",))


def test_mentions_are_served_from_the_document_hub_to_each_entity_found_in_its_texts():
    documents = documents_of([TARGET], [_source(9, "memos")])
    rows = mention_rows(documents, {(9, "body"): {"company", "text_person"}})
    entities = [
        {"name": "memo", "term_id": 5},
        {"name": "company", "term_id": 6},
        {"name": "text_person", "term_id": 7},
    ]
    # REQ-2281 (amended 2026-12-01): each hub and the domain's edge table is a registered view;
    # the relationships are generated by the ids the build's tables hold.
    ids = {
        (HUB, "memo"): 105,
        (HUB, "company"): 106,
        (HUB, "text_person"): 107,
        (EDGES, "crm"): 301,
    }
    rels = edge_relationships(entities, rows, naming_rules=[], ids=ids)
    assert {"span", "spelling", "score"} <= {name for name, _ in edge_table("crm").columns}
    assert [(r["source_table_id"], r["target_table_id"], r["cypher_type"]) for r in rels] == [
        (105, 106, "MENTIONS"),
        (105, 107, "MENTIONS"),
    ]
    assert {r["via_table_id"] for r in rels} == {301}
    # One hub reaches several entities under the one type, each its own field.
    assert len({r["graphql_field"] for r in rels}) == 2


def test_a_mask_on_the_text_masks_the_mention_s_spelling():
    documents = documents_of([TARGET], [_source(9, "memos")])
    inputs = edge_inputs(
        mention_rows(documents, {(9, "body"): {"company", "text_person"}}), {"crm": 301}, {}
    )
    assert [i.source_ref for i in inputs] == ["memos#body"]
    rule = MaskingRule(mask_type=MaskType.constant, value="x")
    out = with_link_masks({(9, "r"): {"body": (rule, "varchar")}}, inputs)
    masked = out[(301, "r")]
    assert set(masked) == {"source_row", "spelling"}
    assert masked["spelling"] == masked["source_row"]


def test_no_term_edge_takes_the_reserved_type_as_its_alias():
    assert "reserved" in (edge_alias_refusal("RELATED_TO", "MENTIONS") or "")
    assert edge_alias_refusal("RELATED_TO", "MENTIONED_WITH") is None
