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
from provisa.cypher.script import inlined, literal, literals, refuse_unwritten, script
from provisa.core.schema_org import graph_session_statements
from provisa.ephemeral import store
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


async def test_a_create_that_found_nothing_to_create_from_is_in_it(ada):
    # A runner who reads more than its author did has something to create from.
    state, h = ada
    found_none = "MATCH (p:Pets) WHERE p.id = 99 CREATE (:Shortlist {name: p.name})"
    await _run(state, h, _GIZMO)
    await _run(state, h, found_none)
    await _run(state, h, "MERGE (:Gizmo {id: 1})")
    assert await _script(state) == f"{_GIZMO};\n{found_none};\nMERGE (:Gizmo {{id: 1}});\n"


async def test_a_delete_or_set_that_reached_nothing_is_not_in_it(ada):
    # A runner who reads more than its author did would delete or change the model's rows.
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "MATCH (p:Pets) WHERE p.id = 99 DELETE p")
    await _run(state, h, "MATCH (p:Pets) WHERE p.id = 99 SET p.name = 'x'")
    assert await _script(state) == f"{_GIZMO};\n" and h.sent == []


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


@pytest.fixture
def a_key(monkeypatch):
    """A real key, so what is kept is encrypted with it (NullEncryption keeps plain text)."""
    import base64
    import os

    from provisa.encryption.runtime import configure_encryption, reset_encryption

    monkeypatch.setenv("PROVISA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    configure_encryption("local")
    yield
    reset_encryption()


async def test_its_statements_and_values_are_kept_encrypted(ada, dbs, a_key):
    state, h = ada
    await _run(state, h, "CREATE (:Gizmo {secret: $secret})", secret="hush-7731")
    async with dbs[1].acquire() as conn:
        found = await conn.execute_core(
            select(graph_session_statements.c.statement, graph_session_statements.c.params)
        )
        [(statement, params)] = found.fetchall()
    for held in (statement, params):
        assert b"Gizmo" not in bytes(held) and b"hush-7731" not in bytes(held)
    assert await _script(state) == "CREATE (:Gizmo {secret: 'hush-7731'});\n"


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
    "nan": math.nan,
    "keywords": "please set it",
    "syntax": "\"} ) CREATE (x) RETURN ']",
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


def _kept_as(h: Session):
    """The types the session holds its properties as, and the zones of its date times."""
    tables = {name: sorted(t.columns) for name, t in h.session.tables.items()}
    return tables, store.graph(h.session).zones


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
    kept = _kept_as(h)
    assert len(held) == 1 and held[0]["v"] is not None
    replayed = await _run(other, again, read, user="bo")
    if form == "set_map" and name in ("region", "datetime"):
        # The harness's DuckDB binds a date time inside a map as its instant, in UTC; the replay
        # keeps the zone it was given in.
        assert replayed == held
        return
    # Each value with its type and its zone: 7 is not 7.0.
    assert repr(replayed) == repr(held)
    assert _kept_as(again) == kept


_BATCHES = {
    "null": [{"v": 1}, {"v": None}],
    "missing": [{"v": "a", "w": 1}, {"v": "b"}],
    "numbers": [{"v": 1}, {"v": -2.5}],
    "mixed": [{"v": 1}, {"v": "a"}],
    "strings": [{"v": "1"}, {"v": "true"}],
    "lists": [{"v": [1, -2]}, {"v": [3]}],
    # A keyword as a property's name: row.order is a property, no ORDER BY.
    "keyword": [{"order": 1}, {"order": 2}],
}


@pytest.mark.parametrize("name", _BATCHES)
async def test_a_batch_of_rows_is_carried_as_it_was_given(ada, monkeypatch, dbs, name):
    state, h = ada
    rows = _BATCHES[name]
    keys = sorted({k for row in rows for k in row})
    made = ", ".join(f"{k}: row.{k}" for k in keys)
    await _run(state, h, f"UNWIND $rows AS row CREATE (:N {{{made}}})", rows=rows)
    text = await _script(state)
    again = Session(monkeypatch, _ALL_PETS)
    other = _state(dbs, again)
    await _replayed(other, again, text, "bo")
    read = f"MATCH (n:N) RETURN {', '.join(f'n.{k} AS {k}_' for k in keys)}"
    held = sorted(map(repr, await _run(state, h, read)))
    kept = _kept_as(h)
    assert sorted(map(repr, await _run(other, again, read, user="bo"))) == held
    assert _kept_as(again) == kept


@pytest.mark.parametrize("key", ["order", "set", "a b", "a:b"])
async def test_a_maps_key_is_carried_as_it_was_given(ada, monkeypatch, dbs, key):
    state, h = ada
    await _run(state, h, "CREATE (:N)")
    await _run(state, h, "MATCH (n:N) SET n += $map", map={key: 1})
    text = await _script(state)
    again = Session(monkeypatch, _ALL_PETS)
    other = _state(dbs, again)
    await _replayed(other, again, text, "bo")
    kept = _kept_as(h)
    assert any(key in dict(columns) for columns in kept[0].values())
    await _run(other, again, "MATCH (n:N) RETURN count(n) AS n", user="bo")
    assert _kept_as(again) == kept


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


_SPATIOTEMPORAL = "{d: duration('P14M-3DT4.5S'), p: point({x: 1, y: 2})}"


@pytest.mark.parametrize(
    "made",
    [
        f"UNWIND [{_SPATIOTEMPORAL}] AS row CREATE (:N {{d: row.d, p: row.p}})",
        # Another row's null: still a duration and a point.
        f"UNWIND [{_SPATIOTEMPORAL}, {{d: null, p: null}}] AS row "
        "WITH row WHERE row.d IS NOT NULL CREATE (:N {d: row.d, p: row.p})",
        f"CREATE (n:N) SET n += {_SPATIOTEMPORAL}",
    ],
)
async def test_a_duration_and_a_point_in_a_map_literal_keep_their_type(ada, made):
    # The script writes a parameter's rows and maps as literals: what they hold is held as a
    # CREATE of those values holds it.
    state, h = ada
    await _run(state, h, f"CREATE (:N {_SPATIOTEMPORAL})")
    await _run(state, h, made)
    [whole, from_map] = await _run(state, h, "MATCH (n:N) RETURN n.d AS d, n.p AS p")
    assert repr(from_map) == repr(whole)
    assert isinstance(whole["d"], Duration)
    [columns] = [c for name, c in _kept_as(h)[0].items() if "anchor" in name]
    assert ("d", "interval") in columns


async def test_a_write_keyword_inside_a_string_or_a_comment_is_no_write():
    from provisa.cypher.parser import parse_cypher

    parse_cypher("MATCH (p:Pets) WHERE p.name = 'set it, then DELETE' RETURN p.name // CREATE")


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


async def test_a_value_with_no_literal_is_refused_by_name():
    with pytest.raises(CypherParseError, match="bytes has no Cypher literal"):
        literal(b"x")


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE (:Toy {b: $b})",
        # A governed row beside the session's own node: neither is written.
        "CREATE (:Pets {id: 9, name: 'Max'}), (:Toy {b: $b})",
        "MATCH (p:Pets) WHERE p.id = 1 CREATE (:Toy {b: $b, name: p.name})",
    ],
)
async def test_a_write_given_a_value_with_no_literal_is_refused_before_it_writes(ada, statement):
    state, h = ada
    with pytest.raises(CypherParseError, match="bytes"):
        await _run(state, h, statement, b=b"x")
    assert not [sent for sent in h.sent if not sent.startswith("SELECT")]
    assert "Toy" not in store.graph(h.session).labels and not h.session.tables
    assert await _run(state, h, "MATCH (p:Pets) RETURN count(p) AS pets") == [{"pets": 3}]
    assert await _script(state) == ""


async def test_a_value_with_no_literal_inside_a_list_is_refused_by_name(ada):
    state, h = ada
    with pytest.raises(CypherParseError, match="cannot be set to bytes"):
        await _run(state, h, "CREATE (:Toy {b: $b})", b=[b"x"])
    assert not h.session.tables


async def test_a_governed_write_given_a_value_with_no_literal_is_written(ada):
    # The session holds objects, so the layer does the DELETE: it writes model rows alone.
    state, h = ada
    await _run(state, h, _GIZMO)
    await _run(state, h, "MATCH (p:Pets) WHERE p.id = 3 AND $b IS NOT NULL DELETE p", b=b"x")
    assert h.sent and h.sent[-1].startswith("DELETE")
    assert await _script(state) == f"{_GIZMO};\n"


async def test_a_read_given_a_value_with_no_literal_is_answered(ada):
    state, h = ada
    assert await _run(
        state, h, "MATCH (p:Pets) WHERE $b IS NOT NULL RETURN count(p) AS pets", b=b"x"
    ) == [{"pets": 3}]


async def test_a_parameter_not_given_is_left_to_the_statements_own_error():
    refuse_unwritten("CREATE (:N {a: $x, b: $y})", {"y": 1})
    with pytest.raises(CypherParseError, match="bytes has no Cypher literal"):
        refuse_unwritten("CREATE (:N {a: $x, b: $y})", {"y": b"x"})


# --- over HTTP and Bolt -------------------------------------------------------------------------


async def test_a_request_of_several_statements_keeps_those_not_refused(dbs, monkeypatch):
    from provisa.api.rest import cypher_router

    _http_session(dbs, monkeypatch)
    body = _body(
        await cypher_router.cypher_query(
            cypher_router.CypherRequest(
                query="CREATE (:Note {t: $t}); CREATE (:A)-[:R]->(:B); MATCH (a:A) DELETE a; "
                "MATCH (n:Note) SET n.seen = true",
                variables={"t": "x"},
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


async def test_a_write_over_bolt_given_a_value_with_no_literal_is_refused(ada, monkeypatch):
    from provisa.bolt import session as bolt

    state, h = ada
    state.contexts = {"analyst": SimpleNamespace()}
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(bolt, "_bolt_label_map", lambda *_a: h.model)
    statement = "CREATE (:Pets {id: 9, name: 'Max'}), (:Toy {b: $b})"
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as held:
        h.session = held.session
        real = graph_session.write

        async def write(text, params, model, session, _state_, _read, _write):
            return await real(text, params, model, session, h.state, h.read, h.write)

        monkeypatch.setattr(graph_session, "write", write)
        with pytest.raises(CypherParseError, match="cannot be set to bytes"):
            await bolt._execute_cypher(statement, {"b": b"x"}, "analyst")
    assert not [sent for sent in h.sent if not sent.startswith("SELECT")]
    assert await _script(state) == ""
