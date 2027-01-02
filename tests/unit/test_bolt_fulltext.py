# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6f4b8e-2d71-4a93-b5e8-7f13a9d2c650
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2167 (amended 2026-12-22, Bloom and Linkurious): Neo4j's full-text indexes over Cypher
and Bolt, answered by Provisa's text search.

The contract, not Lucene's answers: the procedures' names and signatures; the result columns
(``node`` or ``relationship``, ``score`` a float); rows best first; options ``skip`` and ``limit``
honoured; the Lucene query syntax read and mapped onto the text search; Neo4j's errors for an
unknown index and a malformed query; the text indexes listed by ``db.indexes`` and ``SHOW
INDEXES`` as FULLTEXT indexes with their labels and properties.

The role's searchable columns are the text search's own reading of them
(``text_runtime.searchable``: a masked column is not searched); the search itself and the
governed node read are doubles: the search ranks the rows by how many of the question's words
they hold, the read answers the nodes of the rows the role reads.
"""

# Requirements: REQ-2167, REQ-2282

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from provisa.api.data.action_exec import run_cypher_call
from provisa.api.errors import ApiError
from provisa.core.builtin_commands import declared
from provisa.cypher.command_call import parse_command_call
from provisa.gql.label_map import (
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio(loop_scope="session")]

NOTES = {
    1: ("the shipment arrived late and the customer was upset", "ann"),
    2: ("ordered two widget pro units for the late warehouse", "bob"),
    3: ("a late payment from the board member", "cy"),
    4: ("the knowledge graph shipment was on time", "dee"),
    5: ("nothing of interest here", "eve"),
}
MEMOS = {10: "late memo text"}
#: The citations junction (Notes -[:CITES]-> Memos): id, note_id, memo_id, reason.
CITATIONS = {
    20: (1, 10, "cites the late memo"),
    21: (3, 10, "an unrelated citation"),
}


def _node(name: str, table_id: int, props: dict[str, str]) -> NodeMapping:
    return NodeMapping(
        label=name,
        type_name=f"Sales_{name}",
        domain_label="Sales",
        table_label=name,
        table_id=table_id,
        source_id="s",
        id_column="id",
        pk_columns=["id"],
        catalog_name="s",
        schema_name="public",
        table_name=name.lower(),
        properties={p: p for p in props},
        physical_properties={p: p for p in props},
        property_types=tuple(props.items()),
        domain_id="sales",
    )


def _cites() -> RelationshipMapping:
    via = JunctionMapping(
        catalog_name="s",
        schema_name="public",
        table_name="citations",
        type_name="Sales_Citations",
        source_columns=("note_id",),
        target_columns=("memo_id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        attributes={"id": "id", "reason": "reason"},
        attribute_types=(("id", "integer"), ("reason", "text")),
    )
    return RelationshipMapping(
        rel_type="CITES",
        source_label="Sales_Notes",
        target_label="Sales_Memos",
        join_source_column="id",
        join_target_column="id",
        field_name="cites",
        via=via,
        registered=True,
    )


def _graph() -> CypherLabelMap:
    notes = _node("Notes", 7, {"id": "integer", "body": "text", "author": "text"})
    memos = _node("Memos", 9, {"id": "integer", "text": "text"})
    cites = _cites()
    return CypherLabelMap(
        nodes={"Sales_Notes": notes, "Sales_Memos": memos},
        relationships={"CITES": cites},
        nodes_by_table={"Notes": ["Sales_Notes"], "Memos": ["Sales_Memos"]},
        aliases={"CITES": [cites]},
    )


class _Pool:
    def acquire(self):
        class Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *exc):
                return False

        return Ctx()


def _target(table_id: int, table_name: str, column: str) -> SimpleNamespace:
    return SimpleNamespace(
        table_id=table_id,
        domain_id="sales",
        table_name=table_name,
        column_name=column,
        source_id="s",
        schema_name="public",
        sections=False,
    )


def _meta(table_id: int, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        table_id=table_id,
        domain_id="sales",
        display_name=name,
        field_name=name,
        type_name=f"Sales_{name.capitalize()}",
    )


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


@pytest.fixture
def state(monkeypatch):
    """Two roles over Notes (body tagged for text, keyed by id) and Memos (text tagged): analyst
    reads both plainly; clerk reads Notes' body masked."""
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state as column_state_mod
    from provisa.bolt import fulltext
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.entities.text import scope
    from provisa.security.inheritance import expand_grants
    from provisa.vector import text_runtime

    graph = _graph()
    monkeypatch.setattr("provisa.bolt.apoc_meta._graph", lambda _state, _role: graph)

    async def load_targets(_conn):
        return [
            _target(7, "notes", "body"),
            _target(9, "memos", "text"),
            _target(11, "citations", "reason"),
        ]

    junction_key = ["id"]

    async def declared_keys(_conn, ids):
        return {i: (junction_key if i == 11 else ["id"]) for i in ids if i in (7, 9, 11)}

    async def no_library(_conn):
        return {}

    monkeypatch.setattr(scope, "load_targets", load_targets)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)
    monkeypatch.setattr(text_runtime, "library_tables", no_library)
    masked = {"clerk": {(7, "body")}}
    monkeypatch.setattr(
        catalog_commands, "_role_governance", lambda _state, role: GovernanceContext(role_id=role)
    )
    monkeypatch.setattr(
        column_state_mod,
        "column_state",
        lambda gov, tid, col: "masked" if (tid, col) in masked.get(gov.role_id, set()) else "plain",
    )
    searches: list[dict] = []

    async def search_as(_state, role, question, *, domains=None, tables=None, k=5):
        """The double of the text search: the rows whose text holds any of the question's words
        (as the keyword read's LIKE '%word%' does), by how many, of the tables named, over the
        columns the role searches."""
        columns, skipped = await text_runtime.searchable(_state, role, tables=tables)
        searches.append({"question": question, "tables": tables, "k": k})
        asked = set(_words(question))
        hits = []
        for c in columns:
            rows = {
                7: NOTES,
                9: {i: (t, "") for i, t in MEMOS.items()},
                11: {i: (reason, "") for i, (_n, _m, reason) in CITATIONS.items()},
            }[c.target.table_id]
            for key, (text, _author) in rows.items():
                held = sum(1 for word in asked if word in text.lower())
                if held:
                    hits.append(
                        {
                            "domain": c.column.domain,
                            "table": c.column.table,
                            "column": c.column.column,
                            "row_key": str(key),
                            "score": round(held / len(asked), 4),
                        }
                    )
        hits.sort(key=lambda h: (-h["score"], int(h["row_key"])))
        return {"hits": hits[:k], "not_searched": [n.as_dict() for n in skipped]}

    monkeypatch.setattr(text_runtime, "search_as", search_as)
    reads: list[tuple[str, dict]] = []

    async def run(cypher, params, role_id):
        """The double of the governed read of nodes and relationships by key."""
        reads.append((cypher, params))
        rel = re.search(r"\[r:(\w+)\]", cypher)
        if rel is not None:
            if "count(r)" in cypher:
                return [{"c": len(CITATIONS)}]
            out = []
            for key in params["keys"]:
                if key in CITATIONS:
                    note, memo, reason = CITATIONS[key]
                    out.append(
                        {
                            "r": {
                                "identity": key,  # its registered number, as _execute_cypher answers it
                                "type": "CITES",
                                "properties": {"id": key, "reason": reason},
                                "startNode": {"id": note, "properties": {"id": note}},
                                "endNode": {"id": memo, "properties": {"id": memo}},
                            }
                        }
                    )
            return out
        label = re.search(r"MATCH \(n:(\w+)\)", cypher).group(1)
        table = NOTES if label == "Notes" else {i: (t, None) for i, t in MEMOS.items()}
        if "count(n)" in cypher:
            return [{"c": len(table)}]
        out = []
        for key in params["keys"]:
            if key in table:
                text, author = table[key]
                props = (
                    {"id": key, "body": text, "author": author}
                    if label == "Notes"
                    else {"id": key, "text": text}
                )
                out.append(
                    {"n": {"id": 1000 + key, "label": f"Sales:{label}", "properties": props}}
                )
        return out

    monkeypatch.setattr(fulltext, "_run", run)
    shipped = declared()
    expand_grants(
        shipped,
        {"analyst": ["analyst", "viewer"], "clerk": ["clerk", "viewer"], "outsider": ["outsider"]},
    )
    ctx = SimpleNamespace(
        tables={1: _meta(7, "notes"), 2: _meta(9, "memos"), 3: _meta(11, "citations")},
        physical_to_sql={
            (7, "body"): "body",
            (7, "id"): "id",
            (9, "text"): "text",
            (9, "id"): "id",
            (11, "reason"): "reason",
            (11, "id"): "id",
            (11, "note_id"): "note_id",
            (11, "memo_id"): "memo_id",
        },
    )

    def role(name: str) -> dict:
        return {"id": name, "capabilities": [], "domain_access": ["sales", "meta"]}

    return SimpleNamespace(
        model_db=_Pool(),
        contexts={"analyst": ctx, "clerk": ctx, "outsider": ctx},
        tables=[],
        roles={"analyst": role("analyst"), "clerk": role("clerk"), "outsider": role("outsider")},
        tracked_functions={f["name"]: f for f in shipped},
        tracked_webhooks={},
        undefined_commands={},
        searches=searches,
        reads=reads,
        junction_key=junction_key,
    )


async def _call(state, cypher: str, role: str = "analyst", params: dict | None = None):
    call = parse_command_call(cypher, params or {})
    assert call is not None, cypher
    return await run_cypher_call(call, state, role)


def _client_failure(exc: BaseException) -> tuple[str, str] | None:
    from provisa.bolt.run_failure import client_failure

    return client_failure(exc, SimpleNamespace())


QUERY = "CALL db.index.fulltext.queryNodes('Sales_Notes_fulltext', {q}{opts}) YIELD node, score"


def _q(query: str, opts: str = "") -> str:
    return QUERY.format(q=repr(query), opts=f", {opts}" if opts else "")


# ── The procedures ──────────────────────────────────────────────────────────────────────────────


class TestQueryNodes:
    async def test_a_call_is_a_command_call_over_cypher_and_bolt(self):
        call = parse_command_call(_q("late"), {})
        assert call is not None and call.name == "db.index.fulltext.queryNodes"

    async def test_bolt_does_not_answer_the_call_as_an_unknown_db_procedure(self):
        from provisa.bolt.session import _system_query

        assert _system_query(_q("late"), None, "analyst", False, None) is None
        assert (
            _system_query(
                "CALL db.index.fulltext.queryRelationships('x', 'y')", None, "analyst", False, None
            )
            is None
        )

    async def test_it_answers_node_and_score_best_first(self, state):
        cols, rows = await _call(state, _q("late shipment"))
        assert cols == ["node", "score"]
        assert rows
        scores = [r["score"] for r in rows]
        assert all(isinstance(s, float) for s in scores)
        assert scores == sorted(scores, reverse=True)
        first = rows[0]["node"]
        assert set(first) >= {"id", "label", "properties"}
        assert first["properties"]["id"] == 1  # holds both words

    async def test_a_node_is_packed_as_a_bolt_node(self, state):
        from provisa.bolt.packstream import TAG_NODE, pack

        _, rows = await _call(state, _q("late"))
        packed = pack(rows[0]["node"])
        assert packed[:2] == bytes([0xB4, TAG_NODE])

    async def test_return_projects_what_it_yields(self, state):
        cols, rows = await _call(state, _q("late") + " RETURN node AS hit, score AS s")
        assert cols == ["hit", "s"] and all("late" in r["hit"]["properties"]["body"] for r in rows)

    async def test_limit_and_skip_are_honoured(self, state):
        _, every = await _call(state, _q("late"))
        _, page = await _call(state, _q("late", "{skip: 1, limit: 2}"))
        assert [r["node"]["id"] for r in page] == [r["node"]["id"] for r in every[1:3]]
        _, none = await _call(state, _q("late", "{limit: 0}"))
        assert none == []

    async def test_no_limit_ranks_every_row_the_role_reads(self, state):
        await _call(state, _q("late"))
        assert state.searches[-1]["k"] == len(NOTES)

    async def test_a_limit_given_as_a_parameter_is_honoured(self, state):
        _, rows = await _call(
            state,
            "CALL db.index.fulltext.queryNodes($index, $query, {limit: $n}) YIELD node, score",
            params={"index": "Sales_Notes_fulltext", "query": "late", "n": 1},
        )
        assert len(rows) == 1

    async def test_an_option_not_honoured_is_refused_by_name(self, state):
        with pytest.raises(ValueError) as refused:
            await _call(state, _q("late", "{sortBy: 'id'}"))
        assert _client_failure(refused.value)[0] == "Neo.ClientError.Procedure.ProcedureCallFailed"
        assert "sortBy" in str(refused.value)

    async def test_a_row_the_role_does_not_read_is_not_answered(self, state, monkeypatch):
        from provisa.bolt import fulltext

        inner = fulltext._run

        async def hiding(cypher, params, role_id):
            rows = await inner(cypher, params, role_id)
            return [r for r in rows if "n" not in r or r["n"]["properties"]["id"] != 1]

        monkeypatch.setattr(fulltext, "_run", hiding)
        _, rows = await _call(state, _q("late"))
        assert 1 not in [r["node"]["properties"]["id"] for r in rows]


class TestLuceneQueries:
    async def _ids(self, state, query: str) -> list[int]:
        _, rows = await _call(state, _q(query))
        return [r["node"]["properties"]["id"] for r in rows]

    async def test_and_requires_every_term(self, state):
        assert await self._ids(state, "late AND shipment") == [1]

    async def test_not_drops_a_term(self, state):
        ids = await self._ids(state, "late NOT payment")
        assert 3 not in ids and 1 in ids
        assert 3 not in await self._ids(state, "late -payment")

    async def test_a_phrase_is_its_words_in_order(self, state):
        assert await self._ids(state, '+"knowledge graph"') == [4]
        assert await self._ids(state, '+"graph knowledge"') == []

    async def test_a_wildcard_matches_a_word(self, state):
        assert set(await self._ids(state, "+ship*")) == {1, 4}

    async def test_field_term_names_one_property(self, state):
        assert await self._ids(state, "late AND body:payment") == [3]
        # author is not an indexed property: nothing holds a term of it.
        assert await self._ids(state, "late AND author:ann") == []

    async def test_or_ranks_and_filters_nothing(self, state):
        assert set(await self._ids(state, "payment OR widget")) == {2, 3}

    async def test_the_question_is_the_words_not_prohibited(self, state):
        await _call(state, _q('"late shipment" -payment wid*'))
        assert state.searches[-1]["question"] == "late shipment wid"

    @pytest.mark.parametrize("query", ["late AND", "AND late", "(late", "late)", '"late', "a:"])
    async def test_a_malformed_query_is_neo4j_s_parse_failure(self, state, query):
        with pytest.raises(ValueError) as refused:
            await _call(state, _q(query))
        code, message = _client_failure(refused.value)
        assert code == "Neo.ClientError.Procedure.ProcedureCallFailed"
        assert "ParseException: Cannot parse" in message

    async def test_a_range_is_refused_by_name(self, state):
        with pytest.raises(ValueError, match="range query"):
            await _call(state, _q("[a TO b]"))


class TestErrors:
    async def test_an_unknown_index_is_refused_as_neo4j_refuses_it(self, state):
        with pytest.raises(ValueError) as refused:
            await _call(
                state, "CALL db.index.fulltext.queryNodes('nope', 'late') YIELD node, score"
            )
        code, message = _client_failure(refused.value)
        assert code == "Neo.ClientError.Procedure.ProcedureCallFailed"
        assert message == (
            "Failed to invoke procedure `db.index.fulltext.queryNodes`: Caused by: "
            "java.lang.IllegalArgumentException: There is no such fulltext schema index: nope"
        )

    async def test_a_masked_column_is_not_searchable_to_the_masked_role(self, state):
        from provisa.bolt.fulltext import text_indexes

        assert [i.name for i in await text_indexes(state, "clerk")] == [
            "CITES_rel_fulltext",
            "Sales_Memos_fulltext",
        ]
        with pytest.raises(ValueError, match="There is no such fulltext schema index"):
            await _call(state, _q("late"), role="clerk")
        assert not [s for s in state.searches if s["tables"] == frozenset({"sales.notes"})]

    async def test_a_role_without_the_grant_cannot_call_it(self, state):
        with pytest.raises(ApiError) as refused:
            await _call(state, _q("late"), role="outsider")
        assert refused.value.code == "functions.unknown_command"

    async def test_query_relationships_refuses_a_node_index(self, state):
        with pytest.raises(ValueError) as refused:
            await _call(
                state,
                "CALL db.index.fulltext.queryRelationships('Sales_Notes_fulltext', 'late') "
                "YIELD relationship, score",
            )
        code, message = _client_failure(refused.value)
        assert code == "Neo.ClientError.Procedure.ProcedureCallFailed"
        assert "is an index on nodes, so it cannot be queried for relationships" in message

    async def test_query_nodes_refuses_a_relationship_index(self, state):
        with pytest.raises(ValueError, match="is an index on relationships, so it cannot be"):
            await _call(state, "CALL db.index.fulltext.queryNodes('CITES_rel_fulltext', 'late')")

    async def test_query_relationships_refuses_an_unknown_index(self, state):
        with pytest.raises(ValueError, match="There is no such fulltext schema index: rels"):
            await _call(state, "CALL db.index.fulltext.queryRelationships('rels', 'late')")

    async def test_a_column_the_search_did_not_search_fails_the_call(self, state, monkeypatch):
        from provisa.vector import text_runtime

        searched = text_runtime.search_as

        async def too_slow(*args, **kwargs):
            found = await searched(*args, **kwargs)
            return {
                "hits": [],
                "not_searched": [
                    {"domain": "sales", "table": "notes", "column": "body", "reason": "slow"}
                ],
                **{k: v for k, v in found.items() if k not in ("hits", "not_searched")},
            }

        monkeypatch.setattr(text_runtime, "search_as", too_slow)
        with pytest.raises(ValueError, match="property body was not searched: slow"):
            await _call(state, _q("late"))


class TestReadStatements:
    async def test_a_node_is_read_by_its_key_under_its_own_variable(self, state):
        from provisa.bolt.fulltext import _read_statement, text_indexes

        (index,) = [i for i in await text_indexes(state, "analyst") if i.label == "Notes"]
        assert _read_statement(index, [["1"], ["3"]]) == (
            "MATCH (n:Notes) WHERE n.`id` IN $keys RETURN n",
            {"keys": [1, 3]},
        )


class TestQueryRelationships:
    async def test_it_answers_relationship_and_score_best_first(self, state):
        cols, rows = await _call(
            state,
            "CALL db.index.fulltext.queryRelationships('CITES_rel_fulltext', 'late memo') "
            "YIELD relationship, score",
        )
        assert cols == ["relationship", "score"]
        # 20 holds both words; 21's "unrelated" holds "late", as the keyword read's LIKE finds it.
        assert [r["relationship"]["properties"]["id"] for r in rows] == [20, 21]
        assert all(isinstance(r["score"], float) for r in rows)
        assert rows[0]["relationship"]["type"] == "CITES"
        cypher, params = state.reads[-1]
        assert cypher.startswith("MATCH (a:Notes)-[r:CITES]->(b:Memos) WHERE r.`id` IN $keys")

    async def test_a_relationship_is_packed_as_a_bolt_relationship(self, state):
        from provisa.bolt.packstream import TAG_RELATIONSHIP, pack

        _, rows = await _call(
            state, "CALL db.index.fulltext.queryRelationships('CITES_rel_fulltext', 'late')"
        )
        assert pack(rows[0]["relationship"])[1] == TAG_RELATIONSHIP

    async def test_a_junction_keyed_by_its_two_ends_is_read_by_them(self, state):
        from provisa.bolt.fulltext import _read_statement, text_indexes

        state.junction_key[:] = ["note_id", "memo_id"]
        (index,) = [i for i in await text_indexes(state, "analyst") if i.label == "CITES"]
        cypher, params = _read_statement(index, [["1", "10"]])
        assert cypher == (
            "MATCH (a:Notes)-[r:CITES]->(b:Memos) WHERE (a.`id` = $k0_0 AND b.`id` = $k0_1) "
            "RETURN r"
        )
        assert params == {"k0_0": 1, "k0_1": 10}

    async def test_a_junction_keyed_by_a_column_it_does_not_publish_has_no_index(self, state):
        from provisa.bolt.fulltext import text_indexes

        state.junction_key[:] = ["secret_key"]
        assert "CITES_rel_fulltext" not in [i.name for i in await text_indexes(state, "analyst")]


class TestClientShapes:
    """What a client may send around the call: answered, or refused by name, never an internal
    error."""

    async def test_a_limit_or_where_after_yield_is_a_call_composed_in_a_statement(self):
        # Read by the Cypher translator as a call composed in a statement (REQ-2168), not here.
        assert parse_command_call(_q("late") + " RETURN node LIMIT 10", {}) is None
        assert parse_command_call(_q("late") + " WITH node, score ORDER BY score DESC", {}) is None

    async def test_a_where_after_yield_is_a_call_composed_in_a_statement(self):
        assert parse_command_call(_q("late") + " WHERE score > 0.5 RETURN node", {}) is None


class TestSignatures:
    async def test_show_procedures_lists_neo4j_s_signatures(self, state):
        from provisa.api.data.action_exec import list_visible_commands
        from provisa.bolt.session import _command_signature
        from provisa.cypher.command_call import command_signature

        commands = list_visible_commands(state, "analyst", "cypher")
        # Cypher over HTTP lists them as Bolt does.
        assert {c["name"]: command_signature(c) for c in commands} == {
            c["name"]: _command_signature(c) for c in commands
        }
        listed = {c["name"]: command_signature(c) for c in commands}
        assert listed["db.index.fulltext.queryNodes"] == (
            "db.index.fulltext.queryNodes(indexName :: STRING, queryString :: STRING, "
            "options = {} :: MAP) :: (node :: NODE, score :: FLOAT)"
        )
        assert listed["db.index.fulltext.queryRelationships"] == (
            "db.index.fulltext.queryRelationships(indexName :: STRING, queryString :: STRING, "
            "options = {} :: MAP) :: (relationship :: RELATIONSHIP, score :: FLOAT)"
        )


# ── The listing ─────────────────────────────────────────────────────────────────────────────────


class TestListing:
    async def test_show_indexes_lists_each_text_index_as_fulltext(self, state):
        from provisa.bolt.fulltext import listing

        cols, rows = await listing("SHOW INDEXES", state, "analyst")
        assert cols == [
            "id",
            "name",
            "state",
            "populationPercent",
            "type",
            "entityType",
            "labelsOrTypes",
            "properties",
            "indexProvider",
            "owningConstraint",
            "lastRead",
            "readCount",
            "table",
            "builtIn",
        ]
        shown = [dict(zip(cols, r)) for r in rows]
        assert [(s["name"], s["type"], s["entityType"]) for s in shown] == [
            ("CITES_rel_fulltext", "FULLTEXT", "RELATIONSHIP"),
            ("Sales_Memos_fulltext", "FULLTEXT", "NODE"),
            ("Sales_Notes_fulltext", "FULLTEXT", "NODE"),
        ]
        assert shown[0]["labelsOrTypes"] == ["CITES"] and shown[0]["properties"] == ["reason"]
        notes = shown[2]
        assert notes["labelsOrTypes"] == ["Notes"] and notes["properties"] == ["body"]
        assert notes["state"] == "ONLINE" and notes["indexProvider"] == "fulltext-1.0"

    async def test_show_fulltext_indexes_and_a_yield(self, state):
        from provisa.bolt.fulltext import listing

        cols, rows = await listing(
            "SHOW FULLTEXT INDEXES YIELD name, labelsOrTypes, properties", state, "analyst"
        )
        assert cols == ["name", "labelsOrTypes", "properties"]
        assert rows[2] == ["Sales_Notes_fulltext", ["Notes"], ["body"]]

    async def test_another_kind_of_index_has_none(self, state):
        from provisa.bolt.fulltext import listing

        assert (await listing("SHOW RANGE INDEXES", state, "analyst"))[1] == []

    async def test_db_indexes_lists_them_too(self, state):
        from provisa.bolt.fulltext import listing

        cols, rows = await listing("CALL db.indexes()", state, "analyst")
        assert cols[:2] == ["id", "name"] and "provider" in cols
        assert [dict(zip(cols, r))["type"] for r in rows] == ["FULLTEXT"] * 3

    async def test_a_masked_column_is_not_listed_to_the_masked_role(self, state):
        from provisa.bolt.fulltext import listing

        cols, rows = await listing("SHOW INDEXES", state, "clerk")
        assert [dict(zip(cols, r))["name"] for r in rows] == [
            "CITES_rel_fulltext",
            "Sales_Memos_fulltext",
        ]

    async def test_the_name_is_stable_and_derived_from_the_label(self, state):
        from provisa.bolt.fulltext import index_name, relationship_index_name, text_indexes

        names = [i.name for i in await text_indexes(state, "analyst")]
        assert names == [
            relationship_index_name("CITES"),
            index_name("Sales_Memos"),
            index_name("Sales_Notes"),
        ]
        assert names == [i.name for i in await text_indexes(state, "analyst")]

    async def test_anything_else_after_the_listing_is_refused_by_name(self, state):
        from provisa.bolt.fulltext import listing

        with pytest.raises(ValueError, match="only YIELD may follow"):
            await listing("SHOW INDEXES WHERE name = 'x'", state, "analyst")

    async def test_another_statement_is_not_a_listing(self, state):
        from provisa.bolt.fulltext import listing

        assert await listing("MATCH (n) RETURN n", state, "analyst") is None


# ── The Lucene reader ───────────────────────────────────────────────────────────────────────────


class TestLuceneReader:
    async def test_terms_phrases_operators_fields_and_wildcards(self):
        from provisa.bolt import lucene

        parsed = lucene.parse('title:"knowledge graph" AND (gra* OR +x) NOT y^2 z~')
        assert lucene.question(parsed) == "knowledge graph gra x z"
        doc = {"title": "A Knowledge Graph primer", "body": "graphs x"}
        assert lucene.matches(parsed.clauses[0][1], doc)

    async def test_escapes_and_hyphenated_terms(self):
        from provisa.bolt import lucene

        assert lucene.question(lucene.parse(r"well-known a\:b")) == "well known a b"
        assert lucene.admits(lucene.parse("+well-known"), {"b": "a well known fact"})

    async def test_double_ampersand_and_bang(self):
        from provisa.bolt import lucene

        parsed = lucene.parse("a && b || c !d")
        assert [o for o, _ in parsed.clauses] == ["MUST", "MUST", "SHOULD", "MUST_NOT"]


class TestBindings:
    async def test_the_shipped_commands_are_bound_to_neo4j_s_names(self):
        from provisa.core.command_bindings import check_names

        check_names(declared())

    async def test_the_relationship_query_s_description_says_which_types_have_an_index(self):
        from provisa.bolt.fulltext import relationship_index_name

        (shipped,) = [f for f in declared() if f["name"] == "db_index_fulltext_query_relationships"]
        assert "No relationship type has" not in shipped["description"]
        assert "junction table" in shipped["description"]
        assert relationship_index_name("<TYPE>") in shipped["description"]

    async def test_another_command_under_neo4j_s_name_is_still_refused(self):
        from provisa.core.command_bindings import CommandBindingRefused, check_names

        (shipped,) = [f for f in declared() if f["name"] == "db_index_fulltext_query_nodes"]
        own = {**shipped, "name": "my_search", "system": False}
        with pytest.raises(CommandBindingRefused, match="procedure namespace db"):
            check_names([own])


TEXT_INDEXES = ["CITES_rel_fulltext", "Sales_Memos_fulltext", "Sales_Notes_fulltext"]


async def _session_of(state, *statements: str):
    """A graph session in which ``statements`` were run, its tables described and not stored."""
    from provisa.compiler.temp_tables import TempSession
    from provisa.ephemeral.indexes import index_statement

    session = TempSession()
    for statement in statements:
        await index_statement(statement, _graph(), session, state)
    return session


def _hold_nodes(session) -> None:
    """The session holds an anchor table for its label T, as a CREATE leaves it."""
    from provisa.compiler.temp_tables import TempTable
    from provisa.ephemeral import store

    table = store.anchor_table("T")
    session.tables[table] = TempTable(table, [("node_id", "text"), ("a", "bigint")])
    store.graph(session).anchors["T"] = table
    store.graph(session).labels.add("T")


OWN = "CREATE INDEX ix FOR (n:T) ON (n.a)"


@pytest.fixture
def no_store(monkeypatch):
    """A store landing its tables whole: a session index is held and listed, not built."""
    from provisa.pgwire import temp_exec

    monkeypatch.setattr(temp_exec, "in_place", lambda _state: None)


@pytest.mark.usefixtures("no_store")
class TestGraphSession:
    """REQ-2176 and REQ-2167: one listing of every index the principal can use."""

    async def _shown(self, state, statement: str, role: str, session) -> list[dict]:
        from provisa.bolt.fulltext import listing

        cols, rows = await listing(statement, state, role, session=session)
        return [dict(zip(cols, r)) for r in rows]

    async def test_a_session_with_none_of_its_own_lists_the_text_indexes(self, state):
        session = await _session_of(state)
        shown = await self._shown(state, "SHOW INDEXES YIELD name", "analyst", session)
        assert [r["name"] for r in shown] == TEXT_INDEXES

    @pytest.mark.parametrize("statement", ["SHOW INDEXES", "SHOW ALL INDEXES", "CALL db.indexes()"])
    async def test_a_session_with_its_own_index_lists_both_kinds(self, state, statement):
        # No node is held yet: the index alone is the session's own.
        session = await _session_of(state, OWN)
        shown = await self._shown(state, statement, "analyst", session)
        assert [r["name"] for r in shown] == ["ix", *TEXT_INDEXES]
        own = shown[0]
        assert (own["type"], own["entityType"]) == ("RANGE", "NODE")
        assert (own["labelsOrTypes"], own["properties"]) == (["T"], ["a"])
        assert own["state"] == "ONLINE"
        assert {r["type"] for r in shown[1:]} == {"FULLTEXT"}

    async def test_the_built_in_indexes_are_marked_so(self, state):
        from provisa.ephemeral import store

        session = await _session_of(state, OWN)
        _hold_nodes(session)
        shown = await self._shown(
            state, "SHOW INDEXES YIELD name, table, builtIn", "analyst", session
        )
        table = store.anchor_table("T")
        assert [(r["name"], r["table"], r["builtIn"]) for r in shown] == [
            ("ix", table, False),
            (f"key__{table}__node_id", table, True),
            *[(name, None, False) for name in TEXT_INDEXES],
        ]

    async def test_db_indexes_says_a_built_in_key_is_unique(self, state):
        session = await _session_of(state, OWN)
        _hold_nodes(session)
        shown = await self._shown(state, "CALL db.indexes()", "analyst", session)
        assert [r["uniqueness"] for r in shown] == ["NONUNIQUE", "UNIQUE", *["NONUNIQUE"] * 3]

    async def test_a_kind_asked_for_lists_only_that_kind(self, state):
        session = await _session_of(state, OWN)
        for statement, names in (
            ("SHOW RANGE INDEXES", ["ix"]),
            ("SHOW BTREE INDEXES", ["ix"]),
            ("SHOW FULLTEXT INDEXES", TEXT_INDEXES),
            ("SHOW VECTOR INDEXES", []),
        ):
            shown = await self._shown(state, statement, "analyst", session)
            assert [r["name"] for r in shown] == names, statement

    @pytest.mark.parametrize("statement", ["SHOW INDEXES", "CALL db.indexes()"])
    async def test_a_masked_column_is_not_listed_beside_the_session_s_own(self, state, statement):
        session = await _session_of(state, OWN)
        shown = await self._shown(state, statement, "clerk", session)
        assert [r["name"] for r in shown] == ["ix", "CITES_rel_fulltext", "Sales_Memos_fulltext"]

    async def test_bolt_lists_the_bound_session_s_indexes_and_the_text_ones(
        self, state, monkeypatch
    ):
        from provisa.api.app import state as app_state
        from provisa.bolt.session import _execute_cypher
        from provisa.compiler import temp_tables

        for name in ("contexts", "model_db", "roles", "tables"):
            monkeypatch.setattr(app_state, name, getattr(state, name))
        token = temp_tables.bind(await _session_of(state, OWN))
        try:
            cols, rows, landed = await _execute_cypher(
                "SHOW INDEXES", {}, "analyst", include_ops=False
            )
        finally:
            temp_tables.unbind(token)
        assert landed is None
        assert [dict(zip(cols, r))["name"] for r in rows] == ["ix", *TEXT_INDEXES]
