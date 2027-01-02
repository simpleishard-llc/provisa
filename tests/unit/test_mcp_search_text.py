# Copyright (c) 2026 Kenneth Stott
# Canary: 4326c787-eed6-4d0d-87ef-72feedc08f5f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282, REQ-427: search_text, the built-in table function behind the MCP and Polly tool.

The companion vectors are read as the system; every row is read back as the caller, so a row the
caller's row rules hide drops out. A column read masked is not ranked by meaning; a table with no
key is listed as not searched. A hit carries the entity mentions its domain's link table records
for its text, read as the caller. The function answers in SQL (``SELECT * FROM provisa.search_text(...)``)
and through the MCP tool, which calls it.

Each caller's governed reads run on an in-memory DuckDB holding only the rows that caller may
read; the model is stubbed.
"""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import json
from types import SimpleNamespace

import duckdb
import pytest

from provisa.entities.served import HUB, VALUES
from provisa.entities.text import patterns as pl
from provisa.transpiler.transpile import transpile
from provisa.vector import name_vocabulary
from provisa.vector.name_vocabulary import HeldNames
from sqlglot import exp
from provisa.vector.text_embedding import Companion, declare
from provisa.vector.text_search import KEYWORD_WEIGHT, LinkRef, NotSearched, SearchColumn, search
from provisa.pgwire.client_statement import ClientStatement
from tests.unit.text_refresh_double import refresh_rows

NOW = "2026-12-02 12:00:00"

NOTES = {
    "1": "the shipment arrived late and the customer was upset",
    "2": "ordered two widget pro units for the warehouse",
    "3": "confidential: late payment from the board member",
}
# Each text's stub vector: what it is about, on axes (delay, product, finance).
MEANING = {
    NOTES["1"]: [1.0, 0.0, 0.1],
    NOTES["2"]: [0.0, 1.0, 0.0],
    NOTES["3"]: [0.9, 0.0, 0.9],
}
QUESTION = "which deliveries were delayed"
QUESTION_VECTOR = [1.0, 0.0, 0.2]


class DuckStore:
    takes_arrow = False  # each statement is run as SQL

    def __init__(self) -> None:
        self.db = duckdb.connect()

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        self.db.cursor().execute(transpile(statement, "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        return self.db.cursor().execute(transpile(statement, "duckdb", generated=False)).fetchall()


async def _stub_embed(texts: list[str]) -> list[list[float]]:
    return [MEANING[t] for t in texts]


COMPANION = Companion(7, "sales", "notes", "body")


async def _store() -> DuckStore:
    from provisa.vector.text_embedding import KeyedText

    store = DuckStore()
    await declare(store, COMPANION)
    await refresh_rows(
        store,
        COMPANION,
        [KeyedText(k, t, f"h{k}") for k, t in NOTES.items()],
        "m",
        3,
        _stub_embed,
        now=NOW,
    )
    return store


def _caller(visible: set[str], *, links: list[tuple] = ()) -> tuple[list[str], object]:
    """A caller's governed reads: a DuckDB holding the note rows in ``visible`` and the link table
    rows ``links``; the statements it was sent."""
    db = duckdb.connect()
    db.execute('CREATE SCHEMA "sales"')
    db.execute('CREATE TABLE "sales"."notes" ("id" INTEGER, "body" TEXT)')
    for k in sorted(visible):
        db.execute('INSERT INTO "sales"."notes" VALUES (?, ?)', [int(k), NOTES[k]])
    db.execute(
        'CREATE TABLE "sales"."entity_links" (source_table TEXT, source_column TEXT, '
        "raw_value TEXT, entity TEXT, hub_key TEXT, norm_value TEXT, score DOUBLE)"
    )
    for row in links:
        db.execute('INSERT INTO "sales"."entity_links" VALUES (?, ?, ?, ?, ?, ?, ?)', list(row))
    sent: list[str] = []

    async def read(sql: str) -> list[tuple]:
        sent.append(sql)
        return db.cursor().execute(transpile(sql, "duckdb", generated=False)).fetchall()

    return sent, read


def _col(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


LINK = LinkRef(
    ref=exp.table_("entity_links", db="sales", quoted=True),
    source_table=_col("source_table"),
    source_column=_col("source_column"),
    raw_value=_col("raw_value"),
    entity=_col("entity"),
    hub_key=_col("hub_key"),
    norm_value=_col("norm_value"),
    score=_col("score"),
)


def _column(state: str = "plain", link: LinkRef | None = None) -> SearchColumn:
    return SearchColumn(
        companion=COMPANION,
        domain="sales",
        table="notes",
        column="body",
        table_ref=exp.table_("notes", db="sales", quoted=True),
        column_sql=_col("body"),
        key_sql=(_col("id"),),
        state=state,  # type: ignore[arg-type]
        source="s",
        link=link,
    )


async def _search(read, columns, k=3, skipped=()):
    return await search(
        QUESTION,
        columns,
        list(skipped),
        k,
        store=await _store(),
        model_id="m",
        question_vector=QUESTION_VECTOR,
        read=read,
        corrected={},
    )


class TestGovernedSearch:
    async def test_the_nearest_rows_by_meaning_come_first(self):
        _, read = _caller({"1", "2", "3"})
        found = await _search(read, [_column()])
        keys = [h["row_key"] for h in found["hits"]]
        assert keys[0] == "1"
        assert keys.index("3") < keys.index("2")
        hit = found["hits"][0]
        assert {k: hit[k] for k in ("domain", "table", "column", "row_key")} == {
            "domain": "sales",
            "table": "notes",
            "column": "body",
            "row_key": "1",
        }
        assert hit["snippet"] == NOTES["1"]
        # No word of the question is in the note.
        assert hit["ranked_by"] == ["meaning"]
        assert hit["score"] > 0

    async def test_a_restricted_role_sees_no_hidden_row(self):
        # Row 3 is near the question, but the caller's row rules hide it.
        sent, read = _caller({"1", "2"})
        found = await _search(read, [_column()])
        assert "3" not in {h["row_key"] for h in found["hits"]}
        assert all("confidential" not in h["snippet"] for h in found["hits"])
        # Every row came back through the caller's read, by key.
        assert any('CAST("id" AS TEXT) IN (' in s for s in sent)

    async def test_a_keyword_hit_is_found_where_meaning_is_far(self):
        _, read = _caller({"1", "2", "3"})
        found = await search(
            "widget pro",
            [_column()],
            [],
            3,
            store=await _store(),
            model_id="m",
            question_vector=QUESTION_VECTOR,
            read=read,
            corrected={},
        )
        # The question's vector is far from note 2; its words find it all the same.
        by_key = {h["row_key"]: h for h in found["hits"]}
        assert by_key["2"]["score"] == KEYWORD_WEIGHT

    async def test_a_faked_column_is_not_ranked_by_meaning(self):
        sent, read = _caller({"1", "2", "3"})
        found = await _search(read, [_column("faked")])
        # No word of the question is in any note: nothing is found by keyword, and nothing by
        # meaning, whose vectors are of the real text.
        assert found["hits"] == []
        assert not any("IN (" in s for s in sent)

    async def test_a_faked_column_is_searched_by_keyword(self):
        _, read = _caller({"1", "2", "3"})
        found = await search(
            "late payment",
            [_column("faked")],
            [],
            3,
            store=await _store(),
            model_id="m",
            question_vector=QUESTION_VECTOR,
            read=read,
            corrected={},
        )
        assert [h["ranked_by"] for h in found["hits"]] == [["keyword"], ["keyword"]]
        assert found["hits"][0]["row_key"] == "3"

    async def test_the_columns_not_searched_are_listed_with_why(self):
        _, read = _caller({"1"})
        skipped = [NotSearched("hr", "reviews", "comment", "no key")]
        found = await _search(read, [], skipped=skipped)
        assert found == {
            "hits": [],
            "not_searched": [
                {"domain": "hr", "table": "reviews", "column": "comment", "reason": "no key"}
            ],
            "corrected": [],
        }


class TestMentions:
    async def test_a_hit_carries_the_mentions_found_in_its_text(self):
        links = [
            ("notes", "body", NOTES["2"], "text:entity:product", "p-7", "widget pro", 0.92),
            ("notes", "body", NOTES["1"], "text:term", "t-3", "shipment", 0.6),
            ("other", "body", NOTES["2"], "text:entity:product", "p-9", "x", 0.9),
        ]
        _, read = _caller({"1", "2", "3"}, links=links)
        found = await _search(read, [_column(link=LINK)])
        by_key = {h["row_key"]: h for h in found["hits"]}
        assert by_key["2"]["mentions"] == [
            {"entity": "text:entity:product", "key": "p-7", "name": "widget pro", "score": 0.92}
        ]
        assert [m["key"] for m in by_key["1"]["mentions"]] == ["t-3"]
        assert by_key["3"]["mentions"] == []

    async def test_a_caller_who_cannot_read_the_link_table_sees_no_mention(self):
        links = [("notes", "body", NOTES["2"], "text:entity:product", "p-7", "widget pro", 0.9)]
        _, read = _caller({"1", "2", "3"}, links=links)
        found = await _search(read, [_column(link=None)])
        assert all(h["mentions"] == [] for h in found["hits"])


# -- the caller's columns: which are searched (search_as) -----------------------------------------


def _target(table_id, table_name, column="body"):
    return SimpleNamespace(
        table_id=table_id,
        domain_id="sales",
        table_name=table_name,
        column_name=column,
        source_id="s",
        schema_name="public",
        sections=False,
    )


#: The product entity's hub and values views, as the build registered them.
HUB_ID = 60
VALUES_ID = 61


def _view_row(kind, entity, table_id):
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


#: The columns of a domain's link view a mention is read from.
LINK_COLUMNS = (
    "source_table",
    "source_column",
    "raw_value",
    "entity",
    "hub_key",
    "norm_value",
    "score",
)


def _link_build(state, *, built_at: float | None) -> None:
    """Register the build of the sales domain's link view, completed at ``built_at`` (None: not
    completed yet)."""
    from provisa.entities.served import LINKS, entity_view

    mv_id = entity_view(LINKS, "sales").mv_id
    state.mv_registry = {
        mv_id: SimpleNamespace(id=mv_id, consistency="distributed", built_at=built_at)
    }


def _meta(table_id, name):
    return SimpleNamespace(table_id=table_id, domain_id="sales", display_name=name, field_name=name)


class _Pool:
    def acquire(self):
        class Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *exc):
                return False

        return Ctx()


def _rule_rows(state, role: str, table_id: int) -> None:
    """Give ``role`` a row rule of its own on ``table_id``, as a schema build does: the rule is in
    its governance, and the table is no longer one it reads every source of whole (REQ-2281)."""
    state.rules[role] = {table_id: object()}
    state.entity_held_whole -= {(role, table_id)}


@pytest.fixture
def runtime(monkeypatch):
    """search_as over three tagged columns: notes.body (plain, keyed), reviews.comment (no
    key), memos.text (read masked), and hidden.body (a table the caller does not read)."""
    from provisa.api.mcp import column_state as column_state_mod
    from provisa.api import catalog_commands
    from provisa.api.mcp import tools
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.entities.text import scope
    from provisa.pgwire import _pipeline
    from provisa.vector import providers, text_runtime

    targets = [
        _target(7, "notes"),
        _target(8, "reviews", "comment"),
        _target(9, "memos", "text"),
        _target(10, "hidden"),
    ]

    async def load_targets(_conn):
        return targets

    async def declared_keys(_conn, _ids):
        return {7: ["id"], 9: ["id"], 10: ["id"]}

    states = {(9, "text"): "masked"}
    monkeypatch.setattr(scope, "load_targets", load_targets)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)

    async def no_library(_conn):
        return {}

    monkeypatch.setattr(text_runtime, "library_tables", no_library)
    monkeypatch.setattr(
        column_state_mod, "column_state", lambda gov, tid, col: states.get((tid, col), "plain")
    )

    async def source_kinds(_conn, ids):
        # The model store's sources in service: "s", the one source every column is in.
        return {source: ("postgresql", {}) for source in ids}

    monkeypatch.setattr(text_runtime, "source_kinds", source_kinds)
    # Each role's governance: its row rules by table (REQ-2282 KEYWORD SEARCH: a reader under a row
    # rule on an entity's hub is told none of its names).
    rules: dict[str, dict] = {}
    monkeypatch.setattr(
        catalog_commands,
        "_role_governance",
        lambda state, role: GovernanceContext(
            rls_rules=rules.get(role, {}),
            all_columns={HUB_ID: [], VALUES_ID: []},
            visible_columns={HUB_ID: None, VALUES_ID: None},  # every column served
        ),
    )
    # The names Provisa holds, as one model build read them: the product entity's (its hub row
    # Widget) and the glossary term Shipment, scoped to sales.
    names = HeldNames.of(
        pl.build(
            [pl.EntityValues(name="product", rows=(("p-7", "widget", "Widget"),))],
            [pl.GlossaryTerm(3, "Shipment")],
            [],
        ),
        {3: {"sales"}},
    )

    async def held(_state):
        return names

    monkeypatch.setattr(name_vocabulary, "held", held)

    async def model(_state):
        return SimpleNamespace(id="m", provider="stub", dimensions=3)

    monkeypatch.setattr(tools, "enabled_embedding_model", model)

    class Provider:
        async def embed(self, texts, _model):
            return [QUESTION_VECTOR for _ in texts]

    monkeypatch.setattr(providers, "get_provider", lambda name: Provider())
    store_holder = {}

    def companion_store(state):
        return store_holder["store"]

    monkeypatch.setattr(text_runtime, "companion_store", companion_store)
    sent, read = _caller({"1", "2"})

    async def execute_sql_batch(sql, role, state, buffered):
        assert role == "analyst" and buffered
        return SimpleNamespace(rows=await read(sql))

    monkeypatch.setattr(_pipeline, "execute_sql_batch", execute_sql_batch)
    ctx = SimpleNamespace(
        tables={1: _meta(7, "notes"), 2: _meta(8, "reviews"), 3: _meta(9, "memos")},
        physical_to_sql={
            (7, "body"): "body",
            (7, "id"): "id",
            (8, "comment"): "comment",
            (9, "text"): "text",
            (9, "id"): "id",
        },
    )
    # The build's registered tables (``state.tables``): the product entity's hub and values views
    # and no domain's link table, so no searched column carries a link table (REQ-2281, amended 2026-12-01).
    state = SimpleNamespace(
        model_db=_Pool(),
        contexts={"analyst": ctx},
        tables=[_view_row(HUB, "product", HUB_ID), _view_row(VALUES, "product", VALUES_ID)],
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["catalog_read", "glossary_read"],
                "domain_access": ["sales", "meta"],
            }
        },
        rules=rules,
        # Each role reads every source of the product entity whole, until a test rules its rows.
        entity_held_whole=frozenset(
            (role, table_id)
            for role in ("analyst", "restricted")
            for table_id in (HUB_ID, VALUES_ID)
        ),
    )
    return state, store_holder, sent


class TestCallerColumns:
    async def test_keyless_and_masked_are_listed_and_hidden_is_never_named(self, runtime):
        from provisa.vector.text_runtime import KEYLESS, MASKED, search_as

        state, holder, _ = runtime
        holder["store"] = await _store()
        found = await search_as(state, "analyst", QUESTION, k=3)
        assert found["not_searched"] == [
            {"domain": "sales", "table": "reviews", "column": "comment", "reason": KEYLESS},
            {"domain": "sales", "table": "memos", "column": "text", "reason": MASKED},
        ]
        assert "hidden" not in json.dumps(found)
        assert [h["row_key"] for h in found["hits"]][0] == "1"
        assert "3" not in {h["row_key"] for h in found["hits"]}

    async def test_tables_narrow_the_search(self, runtime):
        from provisa.vector.text_runtime import search_as

        state, holder, sent = runtime
        holder["store"] = await _store()
        found = await search_as(
            state, "analyst", QUESTION, tables=frozenset({"sales.reviews"}), k=3
        )
        assert found["hits"] == [] and [n["table"] for n in found["not_searched"]] == ["reviews"]
        assert sent == []

    async def test_a_column_carries_its_domains_registered_link_view_as_the_caller_reads_it(
        self, runtime
    ):
        """REQ-2281 (amended 2026-12-01): the link table is the domain's registered link view,
        found by its registration's id; a caller who reads none of it gets no link."""
        from provisa.entities.served import (
            DERIVED_SOURCE_ID,
            LINKS,
            VIEW_SCHEMA,
            entity_view,
        )
        from provisa.vector.text_runtime import searchable

        state, _, _ = runtime
        state.tables = [
            {
                "id": 40,
                "source_id": DERIVED_SOURCE_ID,
                "schema_name": VIEW_SCHEMA,
                "table_name": entity_view(LINKS, "sales").table_name,
                "domain_id": "sales",
            }
        ]
        _link_build(state, built_at=1.0)
        columns, _ = await searchable(state, "analyst")
        assert [c.column.link for c in columns] == [None]

        ctx = state.contexts["analyst"]
        ctx.tables[4] = _meta(40, "entity_links")
        ctx.physical_to_sql.update({(40, c): c for c in LINK_COLUMNS})
        columns, _ = await searchable(state, "analyst")
        link = columns[0].column.link
        assert link is not None
        assert link.ref == exp.table_("entity_links", db="sales", quoted=True)

    async def test_a_search_before_the_link_views_first_build_answers_with_no_mentions(
        self, runtime
    ):
        """REQ-2281, REQ-2282: a domain's link view is registered with the column's tag and built
        in the background after it; until its build is recorded a read of it is refused
        (ViewAgeUnknown), so a search in between reads nothing of it and answers its hits."""
        from provisa.entities.served import LINKS
        from provisa.vector.text_runtime import search_as

        state, holder, sent = runtime
        holder["store"] = await _store()
        state.tables.append({**_view_row(LINKS, "sales", 40), "domain_id": "sales"})
        ctx = state.contexts["analyst"]
        ctx.tables[4] = _meta(40, "entity_links")
        ctx.physical_to_sql.update({(40, c): c for c in LINK_COLUMNS})

        _link_build(state, built_at=None)
        found = await search_as(state, "analyst", QUESTION, k=3)
        assert found["hits"] and all(h["mentions"] == [] for h in found["hits"])
        assert sent and not [s for s in sent if "entity_links" in s]

        _link_build(state, built_at=1.0)
        sent.clear()
        await search_as(state, "analyst", QUESTION, k=3)
        assert [s for s in sent if "entity_links" in s]


class TestWildcardSelection:
    """REQ-2376: a search is a wildcard. Under the domain filter's selection it reaches only the
    selected domains (and the system domains); a table named in ``tables`` is an explicit
    reference, governed by the role alone; with no selection nothing is narrowed."""

    async def test_a_selection_without_the_domain_searches_none_of_it(self, runtime):
        from provisa.security.selected_domains import wildcards_within
        from provisa.vector.text_runtime import searchable

        state, _, _ = runtime
        with wildcards_within(frozenset({"crm"})):
            columns, skipped = await searchable(state, "analyst")
        assert columns == [] and skipped == []

    async def test_a_selection_with_the_domain_searches_it(self, runtime):
        from provisa.security.selected_domains import wildcards_within
        from provisa.vector.text_runtime import searchable

        state, _, _ = runtime
        with wildcards_within(frozenset({"sales"})):
            columns, _ = await searchable(state, "analyst")
        assert [c.column.table for c in columns] == ["notes"]

    async def test_no_selection_searches_every_domain(self, runtime):
        from provisa.vector.text_runtime import searchable

        state, _, _ = runtime
        columns, _ = await searchable(state, "analyst")
        assert [c.column.table for c in columns] == ["notes"]

    async def test_a_named_table_is_searched_outside_the_selection(self, runtime):
        from provisa.security.selected_domains import wildcards_within
        from provisa.vector.text_runtime import searchable

        state, _, _ = runtime
        with wildcards_within(frozenset({"crm"})):
            columns, _ = await searchable(state, "analyst", tables=frozenset({"sales.notes"}))
        assert [c.column.table for c in columns] == ["notes"]


# -- the Search page (REQ-2282, A SEARCH PAGE) -----------------------------------------------------


@pytest.fixture
def page(runtime, monkeypatch):
    """The command as the page calls it, in SQL, for two roles: the analyst reads every note, the
    restricted role reads notes 1 and 2 (its row rules hide 3)."""
    from provisa.core.builtin_commands import declared
    from provisa.pgwire import _pipeline

    state, holder, _ = runtime
    readers = {"analyst": _caller({"1", "2", "3"})[1], "restricted": _caller({"1", "2"})[1]}

    async def execute_sql_batch(sql, role, state, buffered):
        return SimpleNamespace(rows=await readers[role](sql))

    monkeypatch.setattr(_pipeline, "execute_sql_batch", execute_sql_batch)
    fn = next(f for f in declared() if f["name"] == "provisa.search_text")
    fn["visible_to"] = list(readers)
    state.tracked_functions = {"provisa.search_text": fn}
    state.tracked_webhooks = {}
    state.contexts["restricted"] = state.contexts["analyst"]
    state.roles = {
        r: {
            "id": r,
            "capabilities": ["catalog_read", "glossary_read"],
            "domain_access": ["sales", "meta"],
        }
        for r in readers
    }
    return state, holder


async def _page_rows(state, role: str, question: str) -> list[dict]:
    """The rows of the statement the page runs and shows (provisa-ui searchText.ts)."""
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    sql = f"select * from provisa.search_text('{question}', 20, 'sales', '')"
    result = await maybe_invoke_registered_function(ClientStatement(sql), role, state)
    assert result is not None
    return [dict(zip(result.column_names, r)) for r in result.rows]


def _no_vector_model(monkeypatch):
    from provisa.api.mcp import tools

    async def none(_state):
        return None

    monkeypatch.setattr(tools, "enabled_embedding_model", none)


class TestSearchPage:
    async def test_the_pages_rows_are_search_texts_own_in_its_order(self, page):
        from provisa.vector.text_runtime import as_rows, search_as

        state, holder = page
        holder["store"] = await _store()
        rows = await _page_rows(state, "analyst", QUESTION)
        own = as_rows(
            await search_as(state, "analyst", QUESTION, domains=frozenset({"sales"}), k=20)
        )
        assert rows == own
        assert [r["row_key"] for r in rows if r["not_searched"] is None] == ["1", "3", "2"]

    async def test_a_restricted_role_sees_fewer(self, page):
        state, holder = page
        holder["store"] = await _store()
        every = await _page_rows(state, "analyst", QUESTION)
        fewer = await _page_rows(state, "restricted", QUESTION)
        assert len(fewer) == len(every) - 1
        assert "confidential" not in json.dumps(fewer)

    async def test_with_no_vector_model_it_searches_by_keyword(self, page, monkeypatch):
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        rows = await _page_rows(state, "analyst", "late payment")
        hits = [r for r in rows if r["not_searched"] is None]
        # Note 3 holds both words, note 1 one of them, note 2 neither.
        assert [(h["row_key"], h["score"], h["ranked_by"]) for h in hits] == [
            ("3", 1.0, "keyword"),
            ("1", 0.5, "keyword"),
        ]

    async def test_the_scope_names_the_columns_searched_and_their_keys(self, page):
        from provisa.vector.text_runtime import search_scope

        state, _ = page
        assert await search_scope(state, "analyst") == {
            "vectorModel": True,
            "tagged": True,
            "documents": False,
            "columns": [
                {
                    "tableId": 7,
                    "domainId": "sales",
                    "domain": "sales",
                    "table": "notes",
                    "column": "body",
                    "physicalColumn": "body",
                    "key": ["id"],
                    "section": None,
                }
            ],
        }

    async def test_the_scope_says_what_is_missing(self, page, monkeypatch):
        from provisa.entities.text import scope
        from provisa.vector.text_runtime import search_scope

        async def nothing(_conn):
            return []

        state, _ = page
        _no_vector_model(monkeypatch)
        monkeypatch.setattr(scope, "load_targets", nothing)
        assert await search_scope(state, "analyst") == {
            "vectorModel": False,
            "tagged": False,
            "documents": False,
            "columns": [],
        }

    @pytest.mark.parametrize("readable", [True, False])
    async def test_a_sections_table_names_its_section_columns(self, page, monkeypatch, readable):
        from provisa.entities.text import scope
        from provisa.vector.text_runtime import search_scope

        state, _ = page
        target = _target(7, "notes")
        target.sections = True

        async def sections(_conn):
            return [target]

        monkeypatch.setattr(scope, "load_targets", sections)
        ctx = state.contexts["analyst"]
        ctx.physical_to_sql.update({(7, "heading"): "heading", (7, "page"): "page"})
        if readable:
            ctx.physical_to_sql[(7, "document_id")] = "document_id"
        (column,) = (await search_scope(state, "analyst"))["columns"]
        assert column["section"] == (
            {"document": "document_id", "heading": "heading", "page": "page"} if readable else None
        )

    def test_the_scope_is_gated_on_the_right_that_reaches_the_command(self):
        import inspect

        from provisa.api.admin import text_search_router
        from provisa.security.rights import META_DOMAIN_ID, SYSTEM_DOMAIN_CAPABILITIES

        assert SYSTEM_DOMAIN_CAPABILITIES[META_DOMAIN_ID] == "catalog_read"
        assert "_require_right(request, Capability.CATALOG_READ.value)" in inspect.getsource(
            text_search_router.search_scope
        )

    def test_the_page_words_every_reason_a_column_is_not_searched(self):
        from pathlib import Path

        from provisa.vector.text_runtime import KEY_UNREADABLE, KEYLESS, MASKED
        from provisa.vector.text_search import FAILED, NOT_READY, TOO_SLOW

        words = (
            Path(__file__).resolve().parents[2] / "provisa-ui/src/api/searchText.ts"
        ).read_text()
        for reason in (KEYLESS, KEY_UNREADABLE, MASKED, FAILED, TOO_SLOW, NOT_READY):
            assert f'"{reason}"' in words


# -- a misspelled name (REQ-2282, KEYWORD SEARCH) -------------------------------------------------


def _said(rows: list[dict]) -> list[tuple[str, str]]:
    """The words the page's rows say were corrected, with the names searched for."""
    return [(r["typed"], r["searched_as"]) for r in rows if r["typed"] is not None]


def _found(rows: list[dict]) -> list[str]:
    return [r["row_key"] for r in rows if r["typed"] is None and r["not_searched"] is None]


class TestNameCorrection:
    """A word close to a name the reader sees is searched for as that name too, and the answer
    says so: through the page's statement and the MCP tool. Keyword search alone (no vector model),
    so a hit is found by its words."""

    async def test_a_misspelled_entity_name_finds_its_rows_and_says_so(self, page, monkeypatch):
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        rows = await _page_rows(state, "analyst", "widgett")
        assert _found(rows) == ["2"]
        assert _said(rows) == [("widgett", "widget")]
        (hit,) = [r for r in rows if r["row_key"] == "2"]
        assert hit["score"] == 1.0  # the name is the word, not a second one

    async def test_a_misspelled_glossary_term_finds_its_rows(self, page, monkeypatch):
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        rows = await _page_rows(state, "analyst", "shipmnet")
        assert _found(rows) == ["1"]
        assert _said(rows) == [("shipmnet", "shipment")]

    async def test_a_word_spelled_right_is_not_corrected(self, page, monkeypatch):
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        rows = await _page_rows(state, "analyst", "widget")
        assert _found(rows) == ["2"]
        assert _said(rows) == []

    @pytest.mark.parametrize("ruled", [HUB_ID, VALUES_ID])
    async def test_an_entity_name_under_a_row_rule_is_never_a_correction(
        self, page, monkeypatch, ruled
    ):
        # The restricted role reads note 2, but its row rule on the product's hub or values view
        # may hide Widget's row or a name of it: correcting to it would tell the name.
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        _rule_rows(state, "restricted", ruled)
        rows = await _page_rows(state, "restricted", "widgett")
        assert _said(rows) == [] and _found(rows) == []
        assert "widget" not in json.dumps(rows).replace("widgett", "")
        # The analyst, with no rule on the hub, is corrected as before.
        assert _said(await _page_rows(state, "analyst", "widgett")) == [("widgett", "widget")]

    async def test_a_term_the_reader_may_not_read_is_never_a_correction(self, page, monkeypatch):
        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        state.roles["restricted"]["capabilities"] = ["catalog_read"]  # no glossary_read
        rows = await _page_rows(state, "restricted", "shipmnet")
        assert _said(rows) == [] and _found(rows) == []

    async def test_the_mcp_tool_says_so(self, page, monkeypatch):
        from provisa.api.mcp.chat import _dispatch_tool

        state, holder = page
        holder["store"] = await _store()
        _no_vector_model(monkeypatch)
        found = await _dispatch_tool(
            state,
            "analyst",
            "search_text",
            {"question": "widgett", "domains": ["sales"]},
            scope=None,
        )
        assert [h["row_key"] for h in found["hits"]] == ["2"]
        assert found["corrected"] == [{"typed": "widgett", "name": "widget"}]
        _rule_rows(state, "restricted", HUB_ID)
        hidden = await _dispatch_tool(
            state,
            "restricted",
            "search_text",
            {"question": "widgett", "domains": ["sales"]},
            scope=None,
        )
        assert hidden["corrected"] == [] and hidden["hits"] == []


# -- the built-in table function, in SQL and through the MCP tool ---------------------------------


@pytest.fixture
def command_state(monkeypatch):
    from provisa.core.builtin_commands import declared
    from provisa.vector import text_runtime

    calls = []

    async def search_as(state, role, question, *, domains, tables, k):
        calls.append(
            {"role": role, "question": question, "domains": domains, "tables": tables, "k": k}
        )
        return {
            "hits": [
                {
                    "domain": "sales",
                    "table": "notes",
                    "column": "body",
                    "row_key": "1",
                    "snippet": NOTES["1"],
                    "score": 0.9,
                    "ranked_by": ["meaning", "keyword"],
                    "mentions": [{"entity": "text:term", "key": "t-3", "name": "x", "score": 0.6}],
                }
            ],
            "not_searched": [
                {"domain": "sales", "table": "reviews", "column": "comment", "reason": "no key"}
            ],
            "corrected": [{"typed": "deliveris", "name": "deliveries"}],
        }

    monkeypatch.setattr(text_runtime, "search_as", search_as)
    fn = next(f for f in declared() if f["name"] == "provisa.search_text")
    fn["visible_to"] = ["analyst"]
    state = SimpleNamespace(
        tracked_functions={"provisa.search_text": fn},
        tracked_webhooks={},
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["catalog_read"],
                "domain_access": ["sales", "meta"],
            },
            "outsider": {
                "id": "outsider",
                "capabilities": ["catalog_read"],
                "domain_access": ["sales"],
            },
        },
    )
    return state, calls


class TestTableFunction:
    async def test_it_answers_in_sql_as_the_caller(self, command_state):
        from provisa.pgwire.function_call import maybe_invoke_registered_function

        state, calls = command_state
        result = await maybe_invoke_registered_function(
            ClientStatement(
                "SELECT * FROM provisa.search_text('late deliveries', 3, 'sales', 'notes,sales.memos')"
            ),
            "analyst",
            state,
        )
        assert calls == [
            {
                "role": "analyst",
                "question": "late deliveries",
                "domains": frozenset({"sales"}),
                "tables": frozenset({"notes", "sales.memos"}),
                "k": 3,
            }
        ]
        assert result.column_names == [
            "domain",
            "table",
            "column",
            "row_key",
            "snippet",
            "score",
            "ranked_by",
            "mentions",
            "not_searched",
            "typed",
            "searched_as",
        ]
        hit, skipped, corrected = result.rows
        assert hit[3] == "1" and hit[6] == "meaning+keyword" and hit[8] is None
        assert json.loads(hit[7])[0]["key"] == "t-3"
        assert skipped[:3] == ("sales", "reviews", "comment") and skipped[8] == "no key"
        # REQ-2282 KEYWORD SEARCH: a word corrected is a row of its own, saying so.
        assert corrected == (None,) * 9 + ("deliveris", "deliveries")

    async def test_its_trailing_arguments_take_their_defaults(self, command_state):
        from provisa.pgwire.function_call import maybe_invoke_registered_function

        state, calls = command_state
        await maybe_invoke_registered_function(
            ClientStatement("SELECT * FROM provisa.search_text('q')"), "analyst", state
        )
        assert calls[0]["k"] == 10 and calls[0]["domains"] is None and calls[0]["tables"] is None

    async def test_a_role_that_does_not_reach_it_reads_no_such_function(self, command_state):
        from provisa.pgwire.function_call import maybe_invoke_registered_function

        state, calls = command_state
        assert (
            await maybe_invoke_registered_function(
                ClientStatement("SELECT * FROM provisa.search_text('q')"), "outsider", state
            )
            is None
        )
        assert calls == []

    async def test_the_bare_name_is_no_function(self, command_state):
        from provisa.pgwire.function_call import maybe_invoke_registered_function

        state, calls = command_state
        assert (
            await maybe_invoke_registered_function(
                ClientStatement("SELECT * FROM search_text('q')"), "analyst", state
            )
            is None
        )
        assert calls == []

    async def test_the_mcp_tool_calls_the_function(self, command_state):
        from provisa.api.mcp.chat import _dispatch_tool

        state, calls = command_state
        # REQ-1008: Polly's tool, as the MCP server's, only calls provisa.search_text.
        found = await _dispatch_tool(
            state,
            "analyst",
            "search_text",
            {"question": "late", "domains": ["sales"], "k": 2},
            scope=None,
        )
        assert calls[0]["k"] == 2 and calls[0]["domains"] == frozenset({"sales"})
        assert found["hits"][0]["mentions"][0]["key"] == "t-3"
        assert found["hits"][0]["ranked_by"] == "meaning+keyword"
        assert found["not_searched"] == [
            {"domain": "sales", "table": "reviews", "column": "comment", "reason": "no key"}
        ]
        assert found["corrected"] == [{"typed": "deliveris", "name": "deliveries"}]


class TestToolSurfaces:
    def test_polly_and_the_mcp_server_offer_it_and_say_when(self):
        from provisa.api.mcp.chat import _TOOLS as TOOLS
        from provisa.api.mcp.tool_groups import GROUP_OF

        spec = next(t for t in TOOLS if t["name"] == "search_text")
        assert "search_catalog" in spec["description"]
        assert "search_reference_library" in spec["description"]
        assert spec["input_schema"]["required"] == ["question"]
        assert GROUP_OF["search_text"] == "find"

    async def test_the_mcp_server_lists_it(self):
        from provisa.api.mcp.server import build_mcp_server

        names = {t.name for t in await build_mcp_server(SimpleNamespace()).list_tools()}
        assert {"search_text", "search_reference_library", "search_catalog"} <= names
