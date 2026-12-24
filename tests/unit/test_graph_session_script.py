# Copyright (c) 2026 Kenneth Stott
# Canary: e81b3d57-0f6a-4c29-b7d4-92a5c06e1f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2446: a principal's graph session keeps the write statements that built it, in the order
they ran, with their parameters; it ends with the session. GET /data/cypher/session/script gives
them as one Cypher script, and running that script in another session, by another principal,
rebuilds the session from what the runner may read."""

# Requirements: REQ-2446, REQ-2176

from __future__ import annotations

import datetime as dt
import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from provisa.api import graph_session
from provisa.api.rest import cypher_session
from provisa.cypher.parser import CypherParseError, split_cypher_statements, writes_in
from provisa.cypher.script import inlined, literal, literals, script
from provisa.core.schema_org import graph_session_statements
from provisa.gql.spatial import Point
from provisa.gql.temporal import Duration
from tests.unit import test_cypher_page_session as page
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cypher_page_session import _body, _http_session, _request, _state

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

dbs = page.dbs
ended = page.ended

_PETS = {"id": "INTEGER", "name": "TEXT"}
_ALL_PETS = {"Pets": (_PETS, "(1, 'Rex'), (2, 'Tom'), (3, 'Ivy')")}
#: The same model as a role that reads one pet reads it.
_ONE_PET = {"Pets": (_PETS, "(2, 'Tom')")}

_GIZMO = "CREATE (a:Gizmo {id: 1})"
_SHORTLIST = "MATCH (p:Pets) CREATE (:Shortlist {name: p.name})"


async def _run(state, h: Session, statement: str, user="ada", **params):
    """One statement of ``user``'s in its graph session, as HTTP and Bolt run it."""
    async with graph_session.session_for(
        state, user, ["analyst"], writes=writes_in(statement)
    ) as held:
        h.session = held.session
        made = await graph_session.write(
            statement, params, h.model, h.session, h.state, h.read, h.write
        )
        return made if made is not None else await h.read(statement, params)


async def _script(state, user="ada") -> str:
    return await graph_session.script(state, user, ["analyst"])


async def _replayed(state, h: Session, text: str, user: str) -> None:
    for statement in split_cypher_statements(text):
        await _run(state, h, statement, user=user)


@pytest.fixture
def ada(dbs, monkeypatch):
    h = Session(monkeypatch, _ALL_PETS)
    return _state(dbs, h), h


async def _kept(dbs) -> list[str]:
    async with dbs[1].acquire() as conn:
        found = await conn.execute_core(
            select(graph_session_statements.c.user_id).order_by(graph_session_statements.c.id)
        )
        return [r.user_id for r in found.fetchall()]


# --- what is kept -------------------------------------------------------------------------------


async def test_the_script_is_the_sessions_writes_in_the_order_they_ran(ada):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "MATCH (g:Gizmo) RETURN g.id AS id")
    await _run(state, h, _SHORTLIST)
    await _run(state, h, "MATCH (g:Gizmo) SET g.size = $size", size=3)
    await _run(state, h, "MATCH (s:Shortlist) WHERE s.name = $name DELETE s;", name="Tom")
    assert await _script(state) == (
        f"{_GIZMO};\n{_SHORTLIST};\nMATCH (g:Gizmo) SET g.size = 3;\n"
        "MATCH (s:Shortlist) WHERE s.name = 'Tom' DELETE s;\n"
    )


async def test_a_refused_statement_is_not_in_it(ada):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "CREATE (:Note)-[:ON]->(:Note)")
    with pytest.raises(CypherParseError, match="still has relationships"):
        await _run(state, h, "MATCH (n:Note) DELETE n")
    assert await _script(state) == f"{_GIZMO};\nCREATE (:Note)-[:ON]->(:Note);\n"


async def test_a_write_of_governed_rows_alone_is_not_in_it(ada):
    # Replayed, it would write the model's rows again.
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "MATCH (p:Pets) WHERE p.id = 3 DELETE p")
    assert h.sent and h.sent[-1].startswith("DELETE")
    assert await _script(state) == f"{_GIZMO};\n"


async def test_a_session_index_is_in_it(ada):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "CREATE INDEX gizmo_id FOR (g:Gizmo) ON (g.id)")
    assert (await _script(state)).endswith("CREATE INDEX gizmo_id FOR (g:Gizmo) ON (g.id);\n")


async def test_each_principals_script_is_its_own(ada):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "CREATE (:Note)", user="bo")
    assert await _script(state) == f"{_GIZMO};\n"
    assert await _script(state, "bo") == "CREATE (:Note);\n"
    assert await _script(state, "new") == ""


# --- its end ------------------------------------------------------------------------------------


async def test_clear_empties_it(ada, dbs, ended):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "CREATE (:Note)", user="bo")
    await graph_session.clear(state, "ada")
    assert await _kept(dbs) == ["bo"]
    assert await _script(state) == ""


async def test_a_clear_within_a_statement_leaves_only_what_ran_after_it(ada, ended):
    # CALL provisa.graph_clear() among the statements of one request.
    state, h = ada
    await _run(state, h, _GIZMO)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as held:
        await _run(state, h, "CREATE (:Before)")
        await graph_session.clear(state, "ada")
        h.session = held.session
        for table in h.duck.execute("SELECT table_name FROM duckdb_tables()").fetchall():
            if table[0].startswith("cypher__"):
                h.duck.execute(f'DROP TABLE "{table[0]}"')
        await _run(state, h, "CREATE (:After)")
    assert await _script(state) == "CREATE (:After);\n"


async def test_it_ends_with_a_session_past_its_retention(ada, dbs, ended):
    state, h = ada
    await _run(state, h, _GIZMO)
    assert await graph_session.sweep(state, datetime.now(UTC) + timedelta(days=8)) == ["ada"]
    assert await _kept(dbs) == []


async def test_it_ends_when_the_principals_rights_change(ada, dbs, ended):
    state, h = ada
    await _run(state, h, _GIZMO)
    assert await graph_session.script(state, "ada", ["analyst", "auditor"]) == ""
    assert await _kept(dbs) == []


# --- replay -------------------------------------------------------------------------------------


async def test_a_replay_holds_only_what_its_runner_reads(ada, monkeypatch, dbs):
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, _SHORTLIST)
    text = await _script(state)
    assert split_cypher_statements(text) == [_GIZMO, _SHORTLIST]

    narrow = Session(monkeypatch, _ONE_PET)
    other = _state(dbs, narrow)
    await _replayed(other, narrow, text, "bo")
    names = "MATCH (s:Shortlist) RETURN s.name AS name"
    assert await _run(other, narrow, names, user="bo") == [{"name": "Tom"}]
    gizmos = "MATCH (g:Gizmo) RETURN g.id AS id"
    assert await _run(other, narrow, gizmos, user="bo") == [{"id": 1}]
    # A replayed session's own script is the one it was built by.
    assert await _script(other, "bo") == text


_PARIS = datetime(2026, 7, 1, 12, 30, tzinfo=ZoneInfo("Europe/Paris"))
_VALUES = {
    "plain": "Rex",
    "quoted": 'it\'s "so" \\ `x`',
    "lines": "a\nb\tc\r\n",
    "separators": "a; b // c",
    "looks_named": "costs $5 for $name",
    "looks_legacy": "hello {name}",
    "accented": "caf\u00e9 \U0001f436",
    "empty": "",
    "integer": 7,
    "negative": -7,
    "smallest": -(2**63),
    "float": 1.5,
    "large": 1e16,
    "tiny": -2.5e-07,
    "infinite": math.inf,
    "true": True,
    "strings": ["a", "$b"],
    "numbers": [1, 2, 3],
    "date": dt.date(2026, 1, 2),
    "localtime": dt.time(1, 2, 3, 4000),
    "time": dt.time(1, 2, 3, tzinfo=dt.timezone(timedelta(hours=2))),
    "localdatetime": datetime(2026, 1, 2, 3, 4, 5),
    "datetime": datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone(timedelta(hours=-5))),
    "region": _PARIS,
    "duration": Duration(14, -3, 4_500_000),
    "point": Point(4326, (12.5, 55.5)),
}
_FORMS = {
    "create": ["CREATE (:N {v: $v})"],
    "merge": ["MERGE (:N {v: $v})"],
    "set": ["CREATE (:N)", "MATCH (n:N) SET n.v = $v"],
    "rows": ["UNWIND $rows AS row CREATE (:N {v: row.v})"],
    "set_map": ["CREATE (:N)", "MATCH (n:N) SET n += $map"],
}


#: The harness's DuckDB binds no duration or point inside a parameter's map or list: the statement
#: itself fails there, and there is nothing to replay.
_UNBOUND = {(name, form) for name in ("duration", "point") for form in ("rows", "set_map")}


@pytest.mark.parametrize(
    ("name", "form"), [(n, f) for n in _VALUES for f in _FORMS if (n, f) not in _UNBOUND]
)
async def test_a_parameters_value_is_carried_as_it_was_given(ada, monkeypatch, dbs, name, form):
    state, h = ada
    value = _VALUES[name]
    params = {"v": value, "rows": [{"v": value}], "map": {"v": value}}
    for statement in _FORMS[form]:
        await _run(state, h, statement, **params)
    text = await _script(state)
    assert "$v" not in text and "$rows" not in text and "$map" not in text

    again = Session(monkeypatch, _ALL_PETS)
    other = _state(dbs, again)
    await _replayed(other, again, text, "bo")
    read = "MATCH (n:N) RETURN n.v AS v"
    held = await _run(state, h, read)
    assert len(held) == 1 and held[0]["v"] is not None
    assert await _run(other, again, read, user="bo") == held


async def test_rows_written_as_literals_hold_the_values_they_hold(ada):
    state, h = ada
    await _run(
        state,
        h,
        "UNWIND [{n: -1, x: 1, d: date('2026-01-02')}, {n: -2, x: -2.5, d: null}] AS row "
        "CREATE (:N {n: row.n, x: row.x, d: row.d})",
    )
    held = await _run(state, h, "MATCH (n:N) RETURN n.n AS n, n.x AS x, n.d AS d ORDER BY n DESC")
    assert held == [
        {"n": -1, "x": 1.0, "d": dt.date(2026, 1, 2)},
        {"n": -2, "x": -2.5, "d": None},
    ]


async def test_a_map_literal_sets_its_values_whole(ada):
    state, h = ada
    await _run(state, h, "CREATE (:N {a: 1, b: 2})")
    await _run(
        state, h, "MATCH (n:N) SET n = {d: duration('P1M'), p: point({x: 1, y: 2}), b: n.a + 1}"
    )
    held = await _run(state, h, "MATCH (n:N) RETURN n.a AS a, n.b AS b, n.d AS d, n.p AS p")
    assert (held[0]["a"], held[0]["b"]) == (None, 2)
    await _run(state, h, "CREATE (:M {d: duration('P1M'), p: point({x: 1, y: 2})})")
    [whole] = await _run(state, h, "MATCH (m:M) RETURN m.d AS d, m.p AS p")
    assert {k: held[0][k] for k in ("d", "p")} == whole


# --- its text -----------------------------------------------------------------------------------


async def test_a_parameters_name_inside_a_string_or_a_comment_is_left_as_written():
    statement = "CREATE (:N {a: '$x', b: $x}) // $x"
    assert inlined(statement, literals(statement, {"x": 1})) == (
        "CREATE (:N {a: '$x', b: 1}) // $x"
    )


async def test_a_legacy_parameter_is_written_in():
    statement = "CREATE (:N {a: {x}})"
    assert inlined(statement, literals(statement, {"x": "v"})) == "CREATE (:N {a: 'v'})"


async def test_only_the_parameters_a_statement_names_are_kept():
    assert literals("CREATE (:N {a: $x})", {"x": None, "y": 2}) == {"x": "null"}


async def test_a_statement_ending_in_a_comment_does_not_take_the_next():
    text = script([("CREATE (:A) // one", {}), ("CREATE (:B);", {}), ("CREATE (:C)", {})])
    assert text == "CREATE (:A) // one\n;\nCREATE (:B);\nCREATE (:C);\n"
    assert split_cypher_statements(text) == ["CREATE (:A) // one", "CREATE (:B)", "CREATE (:C)"]


async def test_a_nested_value_is_written_whole():
    assert literal({"a b": [1, None, {"c": "d"}], "n": math.nan}) == (
        "{`a b`: [1, null, {c: 'd'}], n: toFloat('NaN')}"
    )


# --- over HTTP and Bolt -------------------------------------------------------------------------


async def test_a_request_of_several_statements_keeps_those_not_refused(dbs, monkeypatch):
    from provisa.api.rest import cypher_router

    _http_session(dbs, monkeypatch)
    body = _body(
        await cypher_router.cypher_query(
            cypher_router.CypherRequest(
                query="CREATE (:Note {t: $t}); CREATE (:A)-[:R]->(:B); MATCH (a:A) DELETE a; "
                "MATCH (n:Note) SET n.seen = true",
                params={"t": "x"},
                results="each",
            ),
            _request(),
            None,
            None,
        )
    )
    assert [r["status"] for r in body["results"]] == [200, 200, 400, 200]
    answer = await cypher_session.script(_request())
    assert answer.media_type == "text/plain"
    assert bytes(answer.body).decode() == (
        "CREATE (:Note {t: 'x'});\nCREATE (:A)-[:R]->(:B);\nMATCH (n:Note) SET n.seen = true;\n"
    )


async def test_a_statement_over_bolt_is_in_it(ada, monkeypatch):
    # The Bolt server's own execution of a statement, which MCP runs too.
    from provisa.bolt import session as bolt

    state, h = ada
    state.contexts = {"analyst": SimpleNamespace()}
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(bolt, "_bolt_label_map", lambda *_a: h.model)
    statement = "CREATE (:Note {text: $text})"
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as held:
        h.session = held.session
        real = graph_session.write

        async def write(text, params, model, session, _state_, _read, _write):
            return await real(text, params, model, session, h.state, h.read, h.write)

        monkeypatch.setattr(graph_session, "write", write)
        await bolt._execute_cypher(statement, {"text": "hi"}, "analyst")
    assert await _script(state) == "CREATE (:Note {text: 'hi'});\n"
