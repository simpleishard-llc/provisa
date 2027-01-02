# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8c8cbe40-9497-4766-9343-71e4c182d671
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION).

The decision is tested on named columns. The read and the API run against a real DuckDB file
through its own driver, a CSV file through the DuckDB engine's attach, and a real control plane.
Stood in for: the schema build and the embedding started at registration.
"""

# Requirements: REQ-2282

from __future__ import annotations

import base64
import contextlib
import json
import types
from typing import Any, cast

import duckdb
import pytest
import respx
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.api.admin.types import ColumnInput, TableInput
from provisa.core.registration_tags import PERSON
from provisa.core.schema_org import domains, roles, sources, tag_assignments
from provisa.discovery.text_sample import read_sample, statement
from provisa.entities.prose import (
    FEW_WORDS,
    NOT_LANGUAGE,
    PROSE,
    PROSE_BY_NAME,
    REPEATS,
    SENSITIVE,
    SHORT_TYPE,
    TOO_FEW,
    SampledColumn,
    judge_column,
    propose,
    sampled_columns,
)
from provisa.profiler.classify import catalogue
from provisa.sources.applications import APPLICATION_TYPES, prose_is_sampled
from tests.unit.gate_identity import serve_every_column

WHO = ["customer", "driver", "agent", "supplier", "warehouse team", "account manager"]
DID = ["reported", "confirmed", "asked about", "complained about", "cancelled"]
NOTES = [
    f"The {WHO[n % 6]} {DID[n % 5]} order {1000 + n} and wants a call back before Friday."
    for n in range(30)
]
COMMENTS = [f"{DID[n % 5].capitalize()} by the {WHO[n % 6]}, see visit {n}" for n in range(30)]
FIRST = ["Maria", "James", "Linda", "Robert", "Susan", "David", "Karen", "Thomas", "Nancy", "Paul"]
LAST = [
    "Garcia",
    "Smith",
    "Johnson",
    "Brown",
    "Miller",
    "Davis",
    "Wilson",
    "Moore",
    "Taylor",
    "Lee",
]

#: Each named column: (its name, its values, the reason it is ticked or not, what is found).
CASES: dict[str, tuple[str, list[str | None], str, str | None]] = {
    "notes": ("notes", [*NOTES], PROSE, None),
    "comments": ("comments", [*COMMENTS], PROSE, None),
    "prose under a name that says nothing": ("col_7", [*NOTES], PROSE, None),
    "japanese notes": (
        "memo",
        [f"お客様から注文{n}の配送が遅れていると連絡がありました。" for n in range(20)],
        PROSE,
        None,
    ),
    "product names": (
        "title",
        [f"{w} dining chair {n}" for n, w in enumerate(LAST)],
        FEW_WORDS,
        None,
    ),
    "codes": ("sku", [f"AB-{n:05d}-X" for n in range(30)], NOT_LANGUAGE, "code"),
    "statuses": ("status", ["open", "closed", "pending"] * 10, FEW_WORDS, None),
    "long statuses": (
        "state_text",
        ["waiting for the customer to reply", "closed after the customer replied"] * 15,
        REPEATS,
        None,
    ),
    "URLs": ("link", [f"https://example.com/a/{n}" for n in range(20)], NOT_LANGUAGE, "address"),
    "file paths": ("path", [f"/var/data/in/{n}.csv" for n in range(20)], NOT_LANGUAGE, "address"),
    "JSON": (
        "comment",
        [json.dumps({"who": w, "said": n}) for w, n in zip(WHO * 5, NOTES)],
        NOT_LANGUAGE,
        "json",
    ),
    "JSON cut short": (
        "payload",
        [json.dumps({"n": n, "said": " ".join(NOTES)})[:500] for n in range(20)],
        NOT_LANGUAGE,
        "json",
    ),
    "HTML": ("body", [f"<p>{n}</p><br/>" for n in NOTES], NOT_LANGUAGE, "markup"),
    "base64": (
        "content",
        [base64.b64encode(n.encode()).decode() for n in NOTES],
        NOT_LANGUAGE,
        "code",
    ),
    "base64 in lines": (
        "text",
        [base64.encodebytes((n * 8).encode()).decode()[:500] for n in NOTES],
        NOT_LANGUAGE,
        "code",
    ),
    "lists of codes": (
        "description",
        [" ".join(f"A{n}{m}-9" for m in range(8)) for n in range(20)],
        NOT_LANGUAGE,
        "code",
    ),
    "an empty column": ("notes", [None] * 1000, TOO_FEW, None),
    "a column of blanks": ("notes", ["", "  "] * 500, TOO_FEW, None),
    "nine notes": ("notes", [*NOTES[:9], *[None] * 900], TOO_FEW, None),
}


def _text(name: str, data_type: str = "text", **kw: Any) -> SampledColumn:
    return SampledColumn(name=name, data_type=data_type, **kw)


# ------------------------------------------------------------------------- the decision


@pytest.mark.parametrize("data_type", ["text", "varchar", "varchar(255)"])
@pytest.mark.parametrize("case", CASES)
def test_each_named_column(case, data_type):
    name, values, reason, found = CASES[case]
    got = judge_column(_text(name, data_type), values, catalogue())
    assert (got.reason, got.found) == (reason, found), got
    assert got.prose is (reason in (PROSE, PROSE_BY_NAME))


def test_a_ticked_column_says_what_was_measured():
    got = judge_column(_text("notes"), NOTES, catalogue())
    assert (got.values, got.different) == (30, 1.0)
    assert got.words is not None and 12 <= got.words <= 15


@pytest.mark.parametrize(
    "name,value",
    [
        ("notes", [f"{n}@example.com" for n in FIRST * 2]),
        ("body", [f"{a} {b}" for a in FIRST for b in LAST]),
        ("comments", [f"{n} Oak Street, Springfield, IL 62704" for n in range(100, 130)]),
    ],
)
def test_a_sensitive_column_is_never_ticked_and_names_its_kind(name, value):
    got = judge_column(_text(name), value, catalogue())
    assert (got.prose, got.reason) == (False, SENSITIVE)
    assert got.found


def test_a_type_that_declares_fewer_than_200_characters_is_not_ticked():
    for column in (
        _text("notes", "varchar(199)"),
        _text("notes", "text", native_type="varchar(40)"),
        _text("notes", "varchar", length=40),  # its source lists the type's name alone
    ):
        assert judge_column(column, NOTES, catalogue()).reason == SHORT_TYPE
    for column in (_text("notes", "varchar(200)"), _text("notes", native_type="varchar(200)")):
        assert judge_column(column, NOTES, catalogue()).prose


def test_the_first_hundred_values_that_are_not_null_decide():
    later = ["open"] * 900
    assert (
        judge_column(_text("x"), [None, None, *(NOTES * 4)[:100], *later], catalogue()).values
        == 100
    )
    # Thirty different notes repeated are 30 percent different: on no line.
    assert judge_column(_text("x"), (NOTES * 4)[:100], catalogue()).reason == REPEATS


def test_the_name_decides_only_a_column_on_the_line():
    on_the_line = [
        f"Called the {w} {n}".replace("warehouse team", "depot") for n, w in enumerate(WHO * 4)
    ]
    on_the_line = [" ".join(v.split()[:4]) + chr(97 + n) for n, v in enumerate(on_the_line)]
    assert judge_column(_text("call_notes"), on_the_line, catalogue()).reason == PROSE_BY_NAME
    assert judge_column(_text("outcome"), on_the_line, catalogue()).reason == FEW_WORDS
    # Off the line, no name makes prose of it.
    assert judge_column(_text("notes"), ["open", "shut", "held"] * 10, catalogue()).prose is False


# ------------------------------------------------------------------------- the table

NOW = "2026-12-14 10:00:00"
COLUMNS = [
    SampledColumn("ticket_id", "bigint"),
    SampledColumn("notes", "text"),
    SampledColumn("created_at", "timestamp"),
    SampledColumn("updated_at", "timestamp"),
]
ROWS: dict[str, list[object]] = {
    "ticket_id": list(range(30)),
    "notes": [*NOTES],
    "updated_at": [NOW] * 30,
}


def test_a_table_without_a_key_has_nothing_ticked_and_is_offered_the_key_the_sample_suggests():
    got = propose(COLUMNS, ROWS, "tickets", catalogue(), updates_followed=False)
    assert [(c.column, c.prose) for c in got.columns] == [("notes", True)]
    assert (got.key, got.ticked, got.suggested_key) == ((), (), "ticket_id")
    repeated = {**ROWS, "ticket_id": [1] * 30}
    assert (
        propose(COLUMNS, repeated, "tickets", catalogue(), updates_followed=False).suggested_key
        is None
    )


def test_a_keyed_table_has_its_prose_ticked_and_its_change_time_suggested():
    keyed = [SampledColumn("ticket_id", "bigint", primary_key=True), *COLUMNS[1:]]
    got = propose(keyed, ROWS, "tickets", catalogue(), updates_followed=False)
    assert (got.ticked, got.suggested_key) == (("notes",), None)
    assert got.suggested_timestamp == "updated_at"


def test_the_one_read_takes_the_text_and_what_else_the_proposal_needs():
    wide = [
        *COLUMNS,
        SampledColumn("status", "varchar(20)"),
        SampledColumn("amount", "numeric(10,2)"),
        SampledColumn("password_changed_at", "timestamp"),
        SampledColumn("etl_updated_at", "timestamp"),
    ]
    assert [c.name for c in sampled_columns(wide, "tickets")] == [
        "ticket_id",
        "notes",
        "updated_at",
    ]
    # No text to judge: nothing to read.
    assert sampled_columns([COLUMNS[0], COLUMNS[3]], "tickets") == []


# ------------------------------------------------------------------------- the read


def test_the_read_is_one_statement_that_cuts_each_text_and_bounds_the_rows():
    import sqlglot.expressions as exp

    read = statement([COLUMNS[0], COLUMNS[1]])(exp.table_("tickets", db="s", quoted=True))
    assert read.sql("postgres") == (
        'SELECT "ticket_id" AS "ticket_id", SUBSTRING("notes" FROM 1 FOR 500) AS "notes" '
        'FROM "s"."tickets" LIMIT 1000'
    )
    assert "TOP 1000" in read.sql("tsql")
    assert "FETCH FIRST 1000 ROWS ONLY" in read.sql("oracle")


def _source(kind: str, **kw: Any) -> Any:
    from provisa.core.models import Source

    return Source(id="src", type=kind, **kw)


async def _pools(path: str) -> Any:
    from provisa.executor.pool import SourcePool

    pools = SourcePool()
    await pools.add("src", "duckdb", "", 0, path, "", "", made_at=0)
    return pools


def _runtime(state: Any) -> Any:
    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.runtime import EngineRuntime

    return EngineRuntime(build_duckdb_engine(), state)


async def test_a_database_is_read_once_through_its_own_driver(tmp_path, monkeypatch):
    from provisa.executor.pool import SourceHandles

    path = str(tmp_path / "d.duckdb")
    with duckdb.connect(path) as con:
        con.execute("CREATE TABLE tickets (ticket_id BIGINT, notes TEXT)")
        con.execute("INSERT INTO tickets SELECT i, repeat('word ', 200) FROM range(1500) t(i)")
    pools = await _pools(path)
    state = types.SimpleNamespace(source_pools=pools)
    state.federation_engine = _runtime(state)
    sent: list[Any] = []
    execute = SourceHandles.execute

    async def counted(self, source_id, bound):
        sent.append(bound)
        return await execute(self, source_id, bound)

    monkeypatch.setattr(SourceHandles, "execute", counted)
    try:
        got = await read_sample(state, _source("duckdb", path=path), "main", "tickets", COLUMNS[:2])
    finally:
        await pools.close_all()
    assert got is not None and len(sent) == 1
    assert len(got["notes"]) == len(got["ticket_id"]) == 1000
    assert {len(str(v)) for v in got["notes"]} == {500}


#: Each warehouse whose listing names a text type without its length: its driver's bind style and
#: dialect, the catalog read it is sent, and that read's answer for a table of ``notes`` (an
#: unbounded text), ``sku`` (400 characters) and ``label`` (60), recorded as the catalog states
#: them: a type with no length (MAX, a CLOB) is left out by the read itself.
_WAREHOUSE_LENGTHS = {
    "snowflake": (
        "pyformat",
        "snowflake",
        "SELECT column_name, character_maximum_length FROM information_schema.columns WHERE "
        "table_schema = %(p1)s AND table_name = %(p2)s AND character_maximum_length > 0",
        [("NOTES", 16777216), ("SKU", 400), ("LABEL", 60)],
    ),
    **{
        kind: (
            "qmark",
            "tsql",
            "SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS WHERE "
            "TABLE_SCHEMA = ? AND TABLE_NAME = ? AND CHARACTER_MAXIMUM_LENGTH > 0",
            [("sku", 400), ("label", 60)],
        )
        for kind in ("fabric", "synapse")
    },
    "saphana": (
        "named",
        "saphana",
        'SELECT "COLUMN_NAME", "LENGTH" FROM "SYS"."TABLE_COLUMNS" WHERE "SCHEMA_NAME" = :p1 AND '
        "\"TABLE_NAME\" = :p2 AND \"DATA_TYPE_NAME\" IN ('VARCHAR', 'NVARCHAR', 'CHAR', "
        "'NCHAR', 'ALPHANUM', 'SHORTTEXT')",
        [("SKU", 400), ("LABEL", 60)],
    ),
}


@pytest.mark.parametrize("kind", sorted(_WAREHOUSE_LENGTHS))
async def test_a_warehouse_states_a_text_columns_length_from_its_catalog(kind):
    """Snowflake, Fabric, Synapse and SAP HANA list a varchar as its type's name alone: the length
    is read from the catalog, so a short label is not proposed as prose."""
    import provisa.core.source_registry  # noqa: F401 -- registers the saphana dialect
    from provisa.discovery.text_sample import catalog_lengths
    from provisa.entities.prose import may_hold_prose
    from provisa.executor.result import QueryResult
    from provisa.transpiler import bind_style

    style, dialect, text, recorded = _WAREHOUSE_LENGTHS[kind]
    sent: list[Any] = []

    async def execute(_source_id, bound):
        sent.append(bound)
        return QueryResult(rows=recorded, column_names=["name", "length"])

    pools = types.SimpleNamespace(
        has=lambda _source_id: True,
        execute=execute,
        bind_style=lambda _source_id: getattr(bind_style, style.upper()),
        dialect_for=lambda _source_id: dialect,
    )
    lengths = await catalog_lengths(pools, kind, "wh", "sch", "tickets")
    assert [(b.text, b.values) for b in sent] == [(text, ("sch", "tickets"))]
    assert lengths == {name: length for name, length in recorded}
    # Each column as its listing names it: TEXT (Snowflake), varchar, NVARCHAR, NCLOB.
    spelled = {name.lower(): name for name, _length in recorded}
    held = {
        name: may_hold_prose(
            SampledColumn(name, "text", length=lengths.get(spelled.get(name, name)))
        )
        for name in ("notes", "sku", "label")
    }
    assert held == {"notes": True, "sku": True, "label": False}


async def test_a_file_is_read_through_the_engines_attach(tmp_path):
    from provisa.executor.pool import SourcePool

    path = tmp_path / "tickets.csv"
    with duckdb.connect() as con:
        con.execute("CREATE TABLE t (ticket_id BIGINT, notes TEXT)")
        con.executemany("INSERT INTO t VALUES (?, ?)", list(enumerate(NOTES)))
        con.execute(f"COPY t TO '{path}' (HEADER)")
    state = types.SimpleNamespace(source_pools=SourcePool())
    state.federation_engine = _runtime(state)
    got = await read_sample(state, _source("csv", path=str(path)), "main", "tickets", COLUMNS[:2])
    assert got is not None
    assert sorted(map(str, got["notes"])) == sorted(NOTES)


async def test_a_topic_is_sampled_off_its_cursor_and_its_landed_offsets_stand(monkeypatch):
    """A drain that lands a table records where it stopped; a sample lands nothing, and a recorded
    offset would have the table's listener skip every message before it."""
    from provisa.executor.pool import SourcePool

    asked: list[dict] = []

    async def batches(_conn, _topic, columns, **kw):
        asked.append(kw)
        try:
            for _ in range(5):
                yield [{c: NOTES[n % 30] for c in columns} for n in range(400)]
        finally:
            asked.append({"closed": True})

    monkeypatch.setattr("provisa.kafka.fetch.iter_row_batches", batches)
    state = types.SimpleNamespace(source_pools=SourcePool(), source_types={}, config=None)
    state.federation_engine = _runtime(state)
    got = await read_sample(
        state, _source("kafka", host="broker", port=9092), "default", "events", [COLUMNS[1]]
    )
    assert got is not None and len(got["notes"]) == 1000
    assert asked == [{}, {"closed": True}]


@respx.mock
async def test_a_remote_graphql_table_is_sampled_off_the_reader_that_lands_it():
    """REQ-1387: the sampler states the table's columns itself, as the model does, where a registry
    row also says which were found missing at their source; the one reader takes both."""
    from provisa.executor.pool import SourcePool
    from provisa.federation.engine import build_pg_engine
    from provisa.federation.runtime import EngineRuntime
    from tests.bound_statements import held_remote

    url = "https://remote.example.test/graphql"
    route = respx.post(url).respond(json={"data": {"tickets": [{"notes": note} for note in NOTES]}})
    table = {
        "name": "tickets",
        "sql_name": "tickets",
        "field_name": "tickets",
        "columns": [{"name": "notes", "type": "text"}],
    }
    state = types.SimpleNamespace(
        source_pools=SourcePool(),
        source_types={},
        config=types.SimpleNamespace(
            graphql_remote=types.SimpleNamespace(max_list_items=25, max_rows=1000)
        ),
        graphql_remote_sources=held_remote({"src": {"url": url, "auth": None, "tables": [table]}}),
    )
    # DuckDB samples it through its attach; any other store's engine takes the reader's rows.
    state.federation_engine = EngineRuntime(build_pg_engine(), state)
    got = await read_sample(state, _source("graphql_remote"), "graphql", "tickets", [COLUMNS[1]])
    assert got == {"notes": NOTES}
    assert route.call_count == 1


async def test_a_source_no_reader_samples_is_answered_as_not_read():
    from provisa.executor.pool import SourcePool

    state = types.SimpleNamespace(source_pools=SourcePool(), source_types={}, config=None)
    state.federation_engine = _runtime(state)
    for kind in ("qdrant", "websocket"):  # one the engine cannot reach, one it only lands
        assert await read_sample(state, _source(kind), "default", "t", [COLUMNS[1]]) is None, kind


def test_an_application_and_a_source_that_supplies_its_tags_are_never_sampled():
    from provisa.core.source_type_descriptor import descriptors

    assert APPLICATION_TYPES <= set(descriptors())
    for name, d in descriptors().items():
        if d.supplied_tags is not None or name in APPLICATION_TYPES:
            assert not prose_is_sampled(name), name
    for name in ("postgresql", "snowflake", "csv", "parquet", "files", "kafka", "mongodb"):
        assert prose_is_sampled(name), name


# ------------------------------------------------------------------------- the API


async def _nothing(*_a, **_k):
    return None


@pytest.fixture
async def org(monkeypatch, control_plane, tmp_path):
    """An org with one DuckDB source of two tables: tickets (a key) and log (none)."""
    path = str(tmp_path / "d.duckdb")
    with duckdb.connect(path) as con:
        for table, key in (("tickets", " PRIMARY KEY"), ("log", "")):
            con.execute(
                f"CREATE TABLE {table} (id BIGINT{key}, notes TEXT, status VARCHAR, "
                "email VARCHAR, updated_at TIMESTAMP)"
            )
            con.executemany(
                f"INSERT INTO {table} VALUES (?, ?, 'open', ?, '{NOW}')",
                [(n, v, f"user{n}@example.com") for n, v in enumerate(NOTES)],
            )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(id="src", type="duckdb", path=path, cache_ttl=300)
        )
        await conn.execute_core(insert(domains).values(id="support"))
        await conn.execute_core(
            insert(roles).values(id="agent", capabilities=[], domain_access=["support"])
        )

    pools = await _pools(path)
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"src": "duckdb"},
        "source_pools": pools,
        "federation_engine": _runtime(appmod.state),
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "reprovision_source_after_registration", _nothing)
    monkeypatch.setattr("provisa.dq.scan.reschedule_org_checkers", _nothing)
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)
    followed: list[tuple[str, bool]] = []

    async def follows(model, *, assigned):
        followed.append((model.column_name, assigned))

    monkeypatch.setattr(schema_mutation, "_embedding_follows_tag", follows)
    monkeypatch.setattr("provisa.vector.text_runtime.start", lambda _state, _table: None)
    monkeypatch.setattr("provisa.core.secrets_store.bound_to_request_org", contextlib.nullcontext)
    serve_every_column(monkeypatch)
    yield types.SimpleNamespace(db=db, followed=followed)
    await pools.close_all()


def _info() -> Any:
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=None, active_org_id="a", role="agent")
    )
    return types.SimpleNamespace(context={"request": request})


def _input(table: str = "tickets", tags: dict[str, list[str]] | None = None, key: bool = False):
    typed = {"id": "bigint", "notes": "text", "status": "text", "updated_at": "timestamp"}
    return TableInput(
        source_id="src",
        domain_id="support",
        schema_name="main",
        table_name=table,
        columns=[
            ColumnInput(
                name=name,
                data_type=data_type,
                visible_to=["agent"],
                is_primary_key=key and name == "id",
                tags=(tags or {}).get(name),
            )
            for name, data_type in typed.items()
        ],
    )


async def _tags(db) -> set[tuple[str, str, str]]:
    ta = tag_assignments.c
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(ta.column_name, ta.base_tag_id, ta.tag_origin).where(
                ta.base_tag_id.in_(["natural_language", "nl_timestamp"])
            )
        )
        return {tuple(r) for r in rows.fetchall()}


async def test_the_proposal_answers_each_text_column_with_its_reason(org):
    from provisa.api.admin._text_proposal import text_proposal

    got = await text_proposal("src", "main", "tickets")
    assert got.status == "sampled"
    assert {c.name: (c.ticked, c.reason) for c in got.columns} == {
        "notes": (True, PROSE),
        "status": (False, FEW_WORDS),
        "email": (False, SENSITIVE),
    }
    assert (got.key, got.suggested_key, got.suggested_timestamp) == (["id"], None, "updated_at")


async def test_a_keyless_table_is_ticked_once_its_registration_declares_the_key(org):
    from provisa.api.admin._text_proposal import text_proposal

    got = await text_proposal("src", "main", "log")
    assert [(c.name, c.prose, c.ticked) for c in got.columns][0] == ("notes", True, False)
    assert (got.key, got.suggested_key) == ([], "id")
    again = await text_proposal("src", "main", "log", ["id"])
    assert [c.name for c in again.columns if c.ticked] == ["notes"]


async def test_a_source_whose_listing_leaves_out_lengths_reads_them_through_its_driver(
    org, monkeypatch
):
    """MySQL, SQL Server and Oracle list a text type without its length: the proposal reads the
    declared lengths through the source's driver, as the source stands, before the sample."""
    from provisa.api.admin._text_proposal import text_proposal

    monkeypatch.setattr(appmod.state, "source_types", {"src": "mysql"})
    got = await text_proposal("src", "main", "tickets", ["id"])
    assert got.status == "sampled"
    assert [c.name for c in got.columns if c.ticked] == ["notes"]


async def test_a_registration_is_answered_the_proposal_and_tagged_only_as_it_states(org):
    plain = await schema_mutation_ops.register_table(_info(), _input())
    assert plain.success, plain.message
    answered: Any = await cast("Any", plain).text_proposal()
    assert [c.name for c in answered.columns if c.ticked] == ["notes"]
    assert await _tags(org.db) == set()
    assert org.followed == []


async def test_a_sample_that_cannot_be_read_is_said_beside_the_registration(org, monkeypatch):
    from provisa.api.admin._text_proposal import registered_proposal

    async def broken(*_a):
        raise OSError("the file is gone")

    monkeypatch.setattr("provisa.discovery.text_sample.read_sample", broken)
    result = await schema_mutation_ops.register_table(_info(), _input())
    assert result.success, result.message
    got = await registered_proposal(result.registered)
    assert (got.status, got.error) == ("failed", "the file is gone")


async def test_a_table_its_login_is_listed_no_column_of_fails_naming_what_the_login_lacks(
    org, monkeypatch
):
    """A login that holds no privilege on a table is listed none of its columns: the proposal
    fails, naming the login and the privilege it lacks, rather than answering a sample of nothing."""
    from provisa.api.admin._text_proposal import registered_proposal
    from provisa.federation import registry_view

    result = await schema_mutation_ops.register_table(_info(), _input())
    assert result.success, result.message
    listed = registry_view.registered_sources

    async def with_login(state):
        return [s.model_copy(update={"username": "reader"}) for s in await listed(state)]

    async def none_listed(*_a):
        return []

    monkeypatch.setattr(registry_view, "registered_sources", with_login)
    monkeypatch.setattr(
        "provisa.api.admin.schema_query.resolve_available_columns_metadata", none_listed
    )
    got = await registered_proposal(result.registered)
    assert (got.status, got.columns) == ("failed", [])
    assert got.error == (
        "the catalog of source 'src' lists no column of main.tickets to its login 'reader': "
        "the login holds no privilege on the table there"
    )


async def test_the_tags_a_registration_states_are_put_on_and_embedded(org):
    stated = {"notes": ["natural_language"], "updated_at": ["nl_timestamp"]}
    result = await schema_mutation_ops.register_table(_info(), _input("log", stated, key=True))
    assert result.success, result.message
    assert await _tags(org.db) == {
        ("notes", "natural_language", PERSON),
        ("updated_at", "nl_timestamp", PERSON),
    }
    assert org.followed == [("notes", True)]


@pytest.mark.parametrize(
    "stated,code",
    [
        ({"notes": ["pii"]}, "schema.registration_tag"),
        ({"id": ["natural_language"]}, "text_scan.not_text"),
        ({"notes": ["nl_timestamp"]}, "tag.nl_timestamp_not_date_and_time"),
    ],
)
async def test_a_tag_that_may_not_be_stated_refuses_the_whole_registration(org, stated, code):
    from provisa.core.repositories import tag as tag_repo

    result = await schema_mutation_ops.register_table(_info(), _input(tags=stated))
    assert (result.success, result.code) == (False, code)
    async with org.db.acquire() as conn:
        assert await tag_repo.resolve_table_id(conn, "src", "main", "tickets") is None


async def test_an_update_states_no_tag(org):
    assert (await schema_mutation_ops.register_table(_info(), _input())).success
    mutation: Any = schema_mutation.Mutation()
    result = await mutation.update_table(_info(), _input(tags={"notes": []}))
    assert (result.success, result.code) == (False, "schema.tags_at_registration")


async def test_an_application_is_not_read(org, monkeypatch):
    from provisa.api.admin._text_proposal import text_proposal

    monkeypatch.setattr(appmod.state, "source_types", {"src": "microsoft_365"})
    got = await text_proposal("src", "default", "messages")
    assert (got.status, got.columns) == ("source_declares", [])


async def test_the_mcp_registration_is_answered_the_proposal(org, monkeypatch):
    from provisa.api.mcp import tools

    async def register(_self, info, input):
        return await schema_mutation_ops.register_table(_info(), input)

    monkeypatch.setattr(schema_mutation.Mutation, "register_table", register)
    table = _input()
    sent = {
        "source_id": "src",
        "domain_id": "support",
        "schema_name": "main",
        "table_name": "tickets",
        "columns": [
            {"name": c.name, "data_type": c.data_type, "visible_to": ["agent"]}
            for c in table.columns
        ],
    }
    state = types.SimpleNamespace(
        contexts={"agent": None}, roles={"agent": {"capabilities": ["table_registration"]}}
    )
    got = await tools.register_table_now(state, "agent", sent, "asked for", request=None)
    assert got["success"], got
    said = got["text_proposal"]
    assert said["status"] == "sampled" and said["key"] == ["id"]
    assert [c["name"] for c in said["columns"] if c["ticked"]] == ["notes"]
    assert await _tags(org.db) == set()
