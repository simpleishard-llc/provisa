# Copyright (c) 2026 Kenneth Stott
# Canary: 3c87f013-b4a0-4b60-b56e-3c5410244baa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 HUB AND LINKS, run: a refresh builds each entity's hub and its domains' link tables on
the serving engine -- as engine SQL into the store, or, for an embedded DuckDB store, the engine's
SELECT streamed into the store broker's write -- and rebuilds a domain's links only when its
sources' change signal moved (incrementally, from change signals). The sources are the
groundings of the entity's term, each with a role (amended 2026-12-01)."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest
from sqlglot import exp

from provisa.transpiler.bind_style import BoundStatement
from provisa.entities.build import AliasList, Exclusion, Grounding
from provisa.entities.model import Entity
from provisa.entities.plans import EntityPlan, GroundedColumn, ListedTable
from provisa.entities.runner import BrokerStore, EngineStore, ScanBook, refresh_plan
from provisa.entities.served import LINK_TABLE, hub_table, link_table
from provisa.federation.replica_address import ReplicaAddress
from tests.helpers import store_ref

PARTY = Entity(name="party")
CRM = GroundedColumn(
    7,
    "pg",
    "public",
    Grounding(
        "crm",
        "customers",
        exp.table_("customers", db="src", quoted=True),
        "email",
        "identifier",
        "email_address",
        key_columns=("id",),
    ),
)
BILLING = GroundedColumn(
    9,
    "pg",
    "public",
    Grounding(
        "billing",
        "accounts",
        exp.table_("accounts", db="src", quoted=True),
        "email",
        "identifier",
        "email_address",
        key_columns=("id",),
    ),
)


def _plan(exclusions=()):
    return EntityPlan(3, PARTY, [CRM, BILLING], list(exclusions))


class _Result:
    def __init__(self, rows, column_names=()):
        self.rows = rows
        self.column_names = list(column_names)


class FakeRuntime:
    """The serving engine, a DuckDB connection: the sources in schema ``src``, and -- for the
    engine path -- the store in schema ``store``."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self.con = con
        self.executed: list[str] = []

    def statement(self, pg_sql: str):
        import sqlglot

        return sqlglot.parse_one(pg_sql, read="postgres")

    def engine_physical(self, tree) -> str:
        from provisa.transpiler.transpile import transpile

        return transpile(tree, "duckdb", generated=False)

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *, authorization):
        sql = statement.text
        assert authorization.expected_sql == sql  # REQ-2302: pinned to the one statement
        self.executed.append(sql)
        cur = self.con.execute(sql)
        if not cur.description:
            return _Result([])
        return _Result(cur.fetchall(), [d[0] for d in cur.description])

    def execute_engine_stream(self, statement, *, authorization):
        sql = statement.text
        assert authorization.expected_sql == sql
        self.executed.append(sql)
        table = self.con.sql(sql).to_arrow_table()

        def batches():
            yield from table.to_batches()

        return table.schema, batches()

    def replica_address(self, *, source_id, schema_name, table_name):
        return ReplicaAddress("store", f"{source_id}__{schema_name}__{table_name}")

    async def landed_table_exists(self, *, schema, table):
        return bool(
            self.con.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute("CREATE TABLE src.customers (id INTEGER, email VARCHAR)")
    c.execute("INSERT INTO src.customers VALUES (1, 'Bob@X.com')")
    c.execute("CREATE TABLE src.accounts (id INTEGER, email VARCHAR)")
    c.execute("INSERT INTO src.accounts VALUES (10, 'bob@x.com')")
    yield c
    c.close()


def _engine_store(runtime):
    return EngineStore(runtime, catalog=None, reason="test")


class Signals:
    """A change signal per domain, set by the test: None is no signal (always rebuilt)."""

    def __init__(self) -> None:
        self.by_domain: dict[str, str | None] = {}
        self.asked: list[str] = []

    async def __call__(self, domain_id, tagged):
        self.asked.append(domain_id)
        return self.by_domain.get(domain_id)


def _run(plan, store, book, signals, at="2026-11-30 10:00:00"):
    return asyncio.run(refresh_plan(plan, store, book=book, now=at, signals=signals))


def _hub_rows(runtime_con, ref):
    return runtime_con.execute(f"SELECT hub_key, display_reason, retired FROM {ref}").fetchall()


def test_a_refresh_builds_the_hub_and_each_domains_links_as_engine_sql(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    result = _run(_plan(), store, book, Signals())
    assert result.newly_built is True
    hub = _hub_rows(con, store_ref(store, hub_table("party")))
    assert len(hub) == 1 and hub[0][2] is False
    for domain in ("crm", "billing"):
        links = con.execute(
            f"SELECT entity, hub_key, score FROM {store_ref(store, link_table(domain))}"
        ).fetchall()
        assert links == [("party", hub[0][0], 1.0)]
    status = book.status("party")
    assert status.state == "built"
    assert status.refreshed_at == "2026-11-30 10:00:00"
    assert status.built_at == "2026-11-30 10:00:00"
    assert status.domains == ("billing", "crm")


def test_a_plans_found_values_are_resolved_into_the_hub(con):
    # REQ-2282: an approved found value is a name observation of the refresh, of no domain.
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    plan = EntityPlan(3, PARTY, [CRM, BILLING], [], found=(("widget pro", "Widget Pro"),))
    _run(plan, store, ScanBook(), Signals())
    hub = con.execute(
        f"SELECT display_name FROM {store_ref(store, hub_table('party'))} ORDER BY display_name"
    ).fetchall()
    assert hub == [("Widget Pro",), (None,)]
    for domain in ("crm", "billing"):
        raw = con.execute(
            f"SELECT raw_value FROM {store_ref(store, link_table(domain))}"
        ).fetchall()
        assert ("Widget Pro",) not in raw


def test_a_second_refresh_is_not_newly_built(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    _run(_plan(), store, book, Signals())
    assert _run(_plan(), store, book, Signals()).newly_built is False


def test_a_domain_whose_change_signal_did_not_move_is_not_rebuilt(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    signals = Signals()
    signals.by_domain = {"crm": "wm:1", "billing": "wm:1"}
    _run(_plan(), store, book, signals)
    con.execute("INSERT INTO src.accounts VALUES (11, 'carol@x.com')")
    con.execute("INSERT INTO src.customers VALUES (2, 'dave@x.com')")
    signals.by_domain = {"crm": "wm:1", "billing": "wm:2"}
    _run(_plan(), store, book, signals, at="2026-11-30 11:00:00")
    billing = {
        r[0]
        for r in con.execute(
            f"SELECT raw_value FROM {store_ref(store, link_table('billing'))}"
        ).fetchall()
    }
    crm = {
        r[0]
        for r in con.execute(
            f"SELECT raw_value FROM {store_ref(store, link_table('crm'))}"
        ).fetchall()
    }
    assert billing == {"bob@x.com", "carol@x.com"}
    assert crm == {"Bob@X.com"}  # crm's signal did not move: its links were left as they were
    assert book.status("party").domains == ("billing",)


def test_a_domain_with_no_signal_is_rebuilt_every_refresh(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    _run(_plan(), store, book, Signals())
    con.execute("INSERT INTO src.customers VALUES (2, 'dave@x.com')")
    _run(_plan(), store, book, Signals(), at="2026-11-30 11:00:00")
    crm = {
        r[0]
        for r in con.execute(
            f"SELECT raw_value FROM {store_ref(store, link_table('crm'))}"
        ).fetchall()
    }
    assert crm == {"Bob@X.com", "dave@x.com"}


def test_an_exclusion_applies_at_the_next_refresh_though_no_signal_moved(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    signals = Signals()
    signals.by_domain = {"crm": "wm:1", "billing": "wm:1"}
    _run(_plan(), store, book, signals)
    key = _hub_rows(con, store_ref(store, hub_table("party")))[0][0]
    excluded = Exclusion(key, "crm", "customers", "email", "Bob@X.com")
    _run(_plan([excluded]), store, book, signals, at="2026-11-30 11:00:00")
    assert con.execute(f"SELECT * FROM {store_ref(store, link_table('crm'))}").fetchall() == []


def test_a_domain_that_stopped_feeding_the_entity_loses_its_links(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    _run(_plan(), store, book, Signals())
    only_crm = EntityPlan(3, PARTY, [CRM], [])
    _run(only_crm, store, book, Signals(), at="2026-11-30 11:00:00")
    assert con.execute(f"SELECT * FROM {store_ref(store, link_table('billing'))}").fetchall() == []


def test_a_failed_refresh_is_recorded_with_its_error(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    con.execute("DROP TABLE src.accounts")
    with pytest.raises(duckdb.Error):
        _run(_plan(), store, book, Signals())
    status = book.status("party")
    assert status.state == "failed"
    assert status.error is not None and "accounts" in status.error


def test_an_entity_never_refreshed_has_no_status():
    status = ScanBook().status("party")
    assert status.state == "never" and status.built_at is None


def test_a_failed_refresh_keeps_the_last_built_time(con):
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    _run(_plan(), store, book, Signals())
    con.execute("DROP TABLE src.accounts")
    with pytest.raises(duckdb.Error):
        _run(_plan(), store, book, Signals(), at="2026-11-30 11:00:00")
    status = book.status("party")
    assert status.state == "failed"
    assert status.refreshed_at == "2026-11-30 11:00:00"
    assert status.built_at == "2026-11-30 10:00:00"
    assert status.error is not None


def test_an_embedded_duckdb_store_is_written_through_its_broker(con, tmp_path: Path):
    from provisa.federation.materialize_broker import get_broker

    runtime = FakeRuntime(con)
    broker = get_broker(str(tmp_path / "store.duckdb"))
    store = BrokerStore(runtime, broker, reason="test")
    book = ScanBook()
    assert _run(_plan(), store, book, Signals()).newly_built is True
    hub = broker.execute(f"SELECT hub_key, retired FROM {store_ref(store, hub_table('party'))}")
    assert [r[1] for r in hub] == [False]
    links = broker.execute(f"SELECT raw_value, hub_key FROM {store_ref(store, link_table('crm'))}")
    assert links == [("Bob@X.com", hub[0][0])]
    # The engine computed the observations from the sources; only the SELECT reached it.
    assert all(s.lstrip().upper().startswith("SELECT") for s in runtime.executed)
    assert store_ref(store, link_table("crm")).startswith('mat_store."store"."')
    assert LINK_TABLE in store_ref(store, link_table("crm"))


def test_a_rebuild_never_shows_a_reader_the_entity_without_its_rows(con, tmp_path: Path):
    """A reader of an embedded store copies it between two operations of its broker: at none of
    them, during a rebuild, are the links, hub or values of the build before gone and the new ones
    not yet written (integration run 51322966846: a customer's links read as none)."""
    from provisa.entities.served import values_table
    from provisa.federation.materialize_broker import get_broker

    broker = get_broker(str(tmp_path / "store.duckdb"))
    store = BrokerStore(FakeRuntime(con), broker, reason="test")
    _run(_plan(), store, ScanBook(), Signals())
    read = {
        "crm": f"SELECT raw_value FROM {store_ref(store, link_table('crm'))}",
        "billing": f"SELECT raw_value FROM {store_ref(store, link_table('billing'))}",
        "hub": f"SELECT hub_key FROM {store_ref(store, hub_table('party'))}",
        "values": f"SELECT role, value FROM {store_ref(store, values_table('party'))}",
    }
    built = {name: broker.execute(sql) for name, sql in read.items()}
    assert all(built.values()), built

    operation = broker._run
    seen: list[dict[str, list[tuple]]] = []

    def observed(fn, **how):
        result = operation(fn, **how)
        seen.append({n: operation(lambda c, q=q: c.execute(q).fetchall()) for n, q in read.items()})
        return result

    broker._run = observed
    _run(_plan(), store, ScanBook(), Signals(), at="2026-11-30 11:00:00")
    assert seen
    assert [s for s in seen if s != built] == []


def test_the_built_links_are_read_back_from_the_store(con, tmp_path: Path):
    from provisa.entities.runner import read_links
    from provisa.federation.materialize_broker import get_broker

    runtime = FakeRuntime(con)
    for store in (
        _engine_store(runtime),
        BrokerStore(runtime, get_broker(str(tmp_path / "s.duckdb")), reason="test"),
    ):
        _run(_plan(), store, ScanBook(), Signals())
        links = asyncio.run(read_links(store, "party", ["billing", "crm"]))
        assert sorted((link.domain_id, link.table_name, link.raw_value) for link in links) == [
            ("billing", "accounts", "bob@x.com"),
            ("crm", "customers", "Bob@X.com"),
        ]
        assert {link.score for link in links} == {1.0}


# -- REQ-2281 MATCHING: fuzzy matching needs the engine's edit distance -------------------------


class _Backend:
    def __init__(self, matches_fuzzy: bool) -> None:
        self.matches_fuzzy = matches_fuzzy


def test_a_fuzzy_entity_is_refused_by_name_on_an_engine_without_edit_distance(con):
    from types import SimpleNamespace

    from provisa.entities.runner import FuzzyMatchUnavailable

    runtime = FakeRuntime(con)
    runtime.engine = SimpleNamespace(backend=_Backend(matches_fuzzy=False))
    fuzzy = EntityPlan(3, Entity(name="party", fuzzy_threshold=0.8), [CRM, BILLING], [])
    book = ScanBook()
    with pytest.raises(FuzzyMatchUnavailable, match="party.*fuzzystrmatch"):
        _run(fuzzy, _engine_store(runtime), book, Signals())
    assert book.status("party").state == "failed"
    assert "fuzzystrmatch" in (book.status("party").error or "")


def test_a_fuzzy_entity_is_scored_on_an_engine_with_edit_distance(con):
    from types import SimpleNamespace

    runtime = FakeRuntime(con)
    runtime.engine = SimpleNamespace(backend=_Backend(matches_fuzzy=True))
    fuzzy = EntityPlan(3, Entity(name="party", fuzzy_threshold=0.8), [CRM, BILLING], [])
    book = ScanBook()
    _run(fuzzy, _engine_store(runtime), book, Signals())
    assert book.status("party").state == "built"


def test_a_suggested_identity_is_refused_by_name_on_an_engine_without_edit_distance(con):
    # REQ-2281 (amended 2026-12-01): a suggested identity's candidates are scored by the agreement
    # of the two rows' names, never narrowed to the suggestion's confidence alone.
    from dataclasses import replace
    from types import SimpleNamespace

    from provisa.entities.runner import FuzzyMatchUnavailable

    runtime = FakeRuntime(con)
    runtime.engine = SimpleNamespace(backend=_Backend(matches_fuzzy=False))
    crm, billing = (
        replace(g, grounding=replace(g.grounding, suggested=((column, "same", 1.0),)))
        for g, column in ((CRM, "id"), (BILLING, "id"))
    )
    plan = EntityPlan(3, Entity(name="party"), [crm, billing], [])
    with pytest.raises(FuzzyMatchUnavailable, match="party.*fuzzystrmatch"):
        _run(plan, _engine_store(runtime), ScanBook(), Signals())


def test_an_exact_entity_needs_no_edit_distance(con):
    from types import SimpleNamespace

    runtime = FakeRuntime(con)
    runtime.engine = SimpleNamespace(backend=_Backend(matches_fuzzy=False))
    book = ScanBook()
    _run(_plan(), _engine_store(runtime), book, Signals())
    assert book.status("party").state == "built"


# -- REQ-2281 (amended 2026-12-03): aliases from a sibling column of the name -------------------


def test_a_column_alias_is_read_back_from_each_store_with_its_conflicts(con, tmp_path: Path):
    from provisa.entities.runner import read_column_aliases
    from provisa.federation.materialize_broker import get_broker

    con.execute("CREATE TABLE src.companies (id INTEGER, cname VARCHAR, aka VARCHAR[])")
    con.execute(
        "INSERT INTO src.companies VALUES (1, 'Acme Industries', ['ACME', 'AI']), "
        "(2, 'Acme Labs', ['ACME'])"
    )
    plan = EntityPlan(
        3,
        PARTY,
        [
            GroundedColumn(
                11,
                "pg",
                "public",
                Grounding(
                    "crm",
                    "companies",
                    exp.table_("companies", db="src", quoted=True),
                    "cname",
                    "name",
                    key_columns=("id",),
                ),
            ),
            GroundedColumn(
                11,
                "pg",
                "public",
                Grounding(
                    "crm",
                    "companies",
                    exp.table_("companies", db="src", quoted=True),
                    "aka",
                    "alias",
                    array=True,
                    key_columns=("id",),
                ),
            ),
        ],
        [],
    )
    runtime = FakeRuntime(con)
    for store in (
        _engine_store(runtime),
        BrokerStore(runtime, get_broker(str(tmp_path / "s.duckdb")), reason="test"),
    ):
        _run(plan, store, ScanBook(), Signals())
        listed = asyncio.run(read_column_aliases(store, "party", ["crm"]))
        assert [(a["alias"], a["canonical"], a["conflict"]) for a in listed] == [
            ("acme", "acme industries", True),
            ("acme", "acme labs", True),
            ("ai", "acme industries", False),
        ]
        assert {(a["domain_id"], a["table_name"], a["column_name"]) for a in listed} == {
            ("crm", "companies", "aka")
        }


# -- REQ-2281: a link table an earlier build wrote ------------------------------------------------


def _stores(runtime, tmp_path: Path):
    """Each store kind, with a way to run DuckDB SQL on it directly (a test's own setup)."""
    from provisa.federation.materialize_broker import get_broker

    broker = get_broker(str(tmp_path / "s.duckdb"))
    return [
        (_engine_store(runtime), runtime.con.execute),
        (BrokerStore(runtime, broker, reason="test"), broker.execute),
    ]


def _old_link_table(store, execute, domain_id: str, without: tuple[str, ...]) -> None:
    """Domain ``domain_id``'s link table as an earlier build wrote it: without ``without``, and
    holding another entity's link."""
    from provisa.entities.build import LINK_COLUMNS

    asyncio.run(store.prepare())
    ref = store_ref(store, link_table(domain_id))
    kept = [(n, k) for n, k in LINK_COLUMNS if n not in without]
    execute(f"CREATE TABLE {ref} ({', '.join(f'{n} {k}' for n, k in kept)})")
    execute(f"INSERT INTO {ref} (entity, raw_value) VALUES ('other', 'x')")


def test_a_link_table_lacking_current_columns_is_a_named_state_not_a_read_error(
    con, tmp_path: Path
):
    from provisa.entities.runner import EntityLinksNotBuilt, read_links, read_unmatched

    for store, execute in _stores(FakeRuntime(con), tmp_path):
        _old_link_table(store, execute, "crm", ("rung", "rung_key_space"))
        for read in (read_links, read_unmatched):
            with pytest.raises(EntityLinksNotBuilt) as unbuilt:
                asyncio.run(read(store, "party", ["crm"]))
            assert (unbuilt.value.entity_name, unbuilt.value.domain_id) == ("party", "crm")
            assert unbuilt.value.missing == ["rung", "rung_key_space"]


def test_a_never_built_entity_reads_no_links(con, tmp_path: Path):
    from provisa.entities.runner import read_links

    for store, _execute in _stores(FakeRuntime(con), tmp_path):
        assert asyncio.run(read_links(store, "party", ["crm", "billing"])) == []


def test_a_build_replaces_a_link_table_lacking_current_columns(con, tmp_path: Path):
    from provisa.entities.build import LINK_COLUMNS
    from provisa.entities.runner import read_links

    for store, execute in _stores(FakeRuntime(con), tmp_path):
        # seen_at is a column the build writes that no ADD COLUMN gives a standing table.
        _old_link_table(store, execute, "crm", ("rung", "rung_key_space", "seen_at"))
        _run(_plan(), store, ScanBook(), Signals())
        assert asyncio.run(store.columns(link_table("crm"))) == [n for n, _ in LINK_COLUMNS]
        links = asyncio.run(read_links(store, "party", ["crm"]))
        assert [(link.raw_value, link.rung) for link in links] == [("Bob@X.com", "identifier")]


def test_a_failed_build_leaves_no_link_table_lacking_current_columns(con, tmp_path: Path):
    from provisa.entities.runner import read_links

    for store, execute in _stores(FakeRuntime(con), tmp_path):
        _old_link_table(store, execute, "crm", ("rung", "rung_key_space"))
        con.execute("DROP TABLE IF EXISTS src.accounts")
        book = ScanBook()
        with pytest.raises(duckdb.Error):
            _run(_plan(), store, book, Signals())
        assert book.status("party").state == "failed"
        # The outdated table is gone: the entity reads as never built, not as an error.
        assert asyncio.run(read_links(store, "party", ["crm"])) == []


# -- REQ-2281 (amended 2026-12-08): an alias list's table is a change signal of the entity ---------


def _named(domain: str, table: str) -> GroundedColumn:
    return GroundedColumn(
        11,
        "pg",
        "public",
        Grounding(
            domain,
            table,
            exp.table_(table, db="src", quoted=True),
            "name",
            "name",
            key_columns=("id",),
        ),
    )


NICKNAMES = ListedTable(
    21,
    "pg",
    "public",
    AliasList(
        "ref",
        "nicknames",
        exp.table_("nicknames", db="src", quoted=True),
        canonical_column="canon",
        alias_column="nick",
    ),
)


def _named_plan():
    return EntityPlan(
        3, PARTY, [_named("crm", "firms"), _named("billing", "payers")], [], listed=(NICKNAMES,)
    )


def test_an_alias_lists_table_is_signalled_and_rebuilt_when_its_signal_moves(con):
    con.execute("CREATE TABLE src.firms (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO src.firms VALUES (1, 'International Business Machines')")
    con.execute("CREATE TABLE src.payers (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO src.payers VALUES (1, 'IBM')")
    con.execute("CREATE TABLE src.nicknames (canon VARCHAR, nick VARCHAR)")
    plan = _named_plan()
    assert plan.domains == {"crm", "billing", "ref"}
    assert NICKNAMES in plan.signalled
    runtime = FakeRuntime(con)
    store = _engine_store(runtime)
    book = ScanBook()
    signals = Signals()
    signals.by_domain = {"crm": "wm:1", "billing": "wm:1", "ref": "wm:1"}
    _run(plan, store, book, signals)
    assert "ref" in signals.asked

    def hubs() -> set[str]:
        return {
            r[0]
            for r in con.execute(
                f"SELECT hub_key FROM {store_ref(store, link_table('billing'))} "
                f"UNION ALL SELECT hub_key FROM {store_ref(store, link_table('crm'))}"
            ).fetchall()
        }

    assert len(hubs()) == 2
    con.execute("INSERT INTO src.nicknames VALUES ('International Business Machines', 'IBM')")
    # The list's signal did not move: its observations stand as they were.
    _run(plan, store, book, signals, at="2026-11-30 11:00:00")
    assert len(hubs()) == 2
    signals.by_domain["ref"] = "wm:2"
    _run(plan, store, book, signals, at="2026-11-30 12:00:00")
    assert book.status("party").domains == ("ref",)
    assert len(hubs()) == 1
