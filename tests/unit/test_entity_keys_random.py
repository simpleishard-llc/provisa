# Copyright (c) 2026 Kenneth Stott
# Canary: fcad4e4a-3559-473b-9764-279702c10c86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2394 THE KEYS OF HUB ROWS AND LINKED ROWS: each is a random v4 UUID held against what it is
the key of. No served key equals an unkeyed hash of a value of its hub; a key is the same after
every rebuild and restart, in every region and in a clone; a key belongs to a hub row's identity
when labels move, and to no second one; an exclusion names a hub row by it; and the text scanner
and the build give one hub row one key."""

# Requirements: REQ-2394

from __future__ import annotations

import asyncio
import hashlib
import itertools
import re
import threading
import traceback
import uuid
from dataclasses import replace
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest
from sqlglot import exp

from provisa.entities import hub_keys
from provisa.entities.build import Exclusion, Grounding
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeSource, EdgeType, Typing
from provisa.entities.model import Entity
from provisa.entities.plans import DeclaredEdges, EdgePlan, EntityPlan, GroundedColumn
from provisa.entities.runner import (
    BrokerStore,
    EngineStore,
    ScanBook,
    refresh_edges,
    refresh_plan,
)
from provisa.entities.served import edge_table, hub_table, link_table, values_table
from tests.helpers import HubKeyring, store_ref
from tests.unit.test_entities_runner import FakeRuntime, Signals

COMPANY = Entity(
    name="company",
    name_rules=("trim", "lowercase"),
    identifier_rules={"reference": ("trim",)},
)
OWNS = EdgeType("OWNED_BY", "company", "company")
ROWS = [(1, "Acme", "A-1", None), (2, "Globex", "G-1", 1), (3, "Initech", "I-1", 1)]


def _g(table: str, column: str, role: str, key_space: str | None = None) -> GroundedColumn:
    node = exp.table_(table, db="src", quoted=True)
    grounding = Grounding("crm", table, node, column, role, key_space, key_columns=("id",))
    return GroundedColumn(7, "pg", "src", grounding)


GROUNDINGS = [
    _g("companies", "name", "name"),
    _g("companies", "code", "identifier", "reference"),
]
OWNERS = EdgeSource(
    id=1,
    domain_id="crm",
    table_name="companies",
    table_ref=exp.table_("companies", db="src", quoted=True),
    fk_column="owner",
    end=EdgeEnd("companies", "id", KEY_END),
    row_columns=("id",),
    typings=(Typing(OWNS, False),),
)


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute("CREATE TABLE src.companies (id INTEGER, name VARCHAR, code VARCHAR, owner INTEGER)")
    c.executemany("INSERT INTO src.companies VALUES (?, ?, ?, ?)", ROWS)
    yield c
    c.close()


def _store(con) -> EngineStore:
    return EngineStore(FakeRuntime(con), catalog=None, reason="test")


def _refresh(store, keys, *, exclusions=(), book=None, edges=False, at="2026-12-23 10:00:00"):
    """One refresh as a process that has just started makes it, unless given its ``book``."""

    async def run() -> None:
        book_ = book or ScanBook()
        plan = EntityPlan(5, COMPANY, GROUNDINGS, list(exclusions))
        await refresh_plan(plan, store, book=book_, now=at, signals=Signals(), keys=keys)
        if edges:
            stated = EdgePlan(
                declared=[DeclaredEdges(7, "pg", "src", OWNERS)],
                types=[OWNS],
                entities={"company": COMPANY},
                feeding={"company": {"crm"}},
                exclusions=[],
                hub_exclusions=[e for e in exclusions if e.whole_entity],
            )
            await refresh_edges(stated, store, book=book_, now=at, signals=Signals())

    asyncio.run(run())


def _rows(con, store, table, columns: str) -> list[tuple]:
    return con.execute(f"SELECT {columns} FROM {store_ref(store, table)} ORDER BY ALL").fetchall()


def _hub(con, store) -> dict[str, tuple[str, bool]]:
    """Each hub row by its name: its key and whether it is retired."""
    rows = _rows(con, store, hub_table("company"), "norm_name, hub_key, retired")
    return {name: (key, retired) for name, key, retired in rows}


def _links(con, store) -> dict[tuple[str, str], tuple[str, str]]:
    """Each link by its source value: its hub key and its row key."""
    columns = "source_column, raw_value, hub_key, row_key"
    return {
        (column, value): (hub, row)
        for column, value, hub, row in _rows(con, store, link_table("crm"), columns)
    }


def _served_keys(con, store) -> set[str]:
    keys = {key for key, _ in _hub(con, store).values()}
    values = _rows(con, store, values_table("company"), "hub_key, role, value")
    keys |= {key for key, _, _ in values}
    # A broader entity's hub row is named by its key.
    keys |= {value for _, role, value in values if role == "broader"}
    keys |= {k for pair in _links(con, store).values() for k in pair}
    edges = _rows(con, store, edge_table("crm"), "from_key, to_key")
    assert edges
    return keys | {k for pair in edges for k in pair}


def _guesses() -> set[str]:
    """Every value of the test's hub rows as a reader could write it: as its source holds it,
    normalized, as a build's node, and each with what the entity and its table are called."""
    names = ["", "company", "companies", "crm", "name", "code", "id", "reference", "src"]
    forms: set[str] = set()
    for row in ROWS:
        for value in (str(v) for v in row if v is not None):
            for v in {value, value.lower(), value.upper()}:
                forms |= {v, f"n||{v}", f"i|reference|{v}", f"a|companies|{v}"}
    out = set(forms)
    for form, mark in itertools.product(forms, ("|", ":", "/", "", "\x1f")):
        for a, b in itertools.product(names, names):
            out.add(mark.join(p for p in (a, b, form) if p))
    return out


def _unkeyed_hashes(value: str) -> set[str]:
    raw = value.encode()
    digests = [hashlib.new(a, raw) for a in ("md5", "sha1", "sha256", "sha512", "sha3_256")]
    hexes = [d.hexdigest() for d in digests] + [hashlib.blake2b(raw).hexdigest()]
    spaces = (uuid.NAMESPACE_DNS, uuid.NAMESPACE_URL, uuid.NAMESPACE_OID, uuid.NAMESPACE_X500)
    named = {str(make(s, value)) for make in (uuid.uuid3, uuid.uuid5) for s in spaces}
    # A digest cut to a UUID, as it is and with a version 4 UUID's own bits set.
    cut = {str(uuid.UUID(h[:32])) for h in hexes}
    cut |= {str(uuid.UUID(h[:32], version=4)) for h in hexes}
    return {*hexes, *(h[:32] for h in hexes), *named, *cut}


def test_no_served_key_is_an_unkeyed_hash_of_a_value_of_its_hub(con):
    store = _store(con)
    _refresh(store, HubKeyring(), edges=True)
    keys = _served_keys(con, store)
    guessed = {h for value in _guesses() for h in _unkeyed_hashes(value)}
    assert keys & guessed == set()
    # Three hub rows and three source rows, each with a random key of its own.
    assert len(keys) == 6
    assert {uuid.UUID(k).version for k in keys} == {4}


def test_a_broader_entitys_hub_row_is_named_by_its_random_key(con):
    from provisa.entities.runner import map_broader

    keys, store = HubKeyring(), _store(con)
    party = replace(COMPANY, name="party")
    plans = [
        EntityPlan(5, COMPANY, GROUNDINGS, [], broader=["party"]),
        EntityPlan(6, party, GROUNDINGS, []),
    ]

    async def run() -> None:
        for plan in plans:
            await refresh_plan(
                plan,
                store,
                book=ScanBook(),
                now="2026-12-23 10:00:00",
                signals=Signals(),
                keys=keys,
            )
        await map_broader(plans, store)

    asyncio.run(run())
    values = _rows(con, store, values_table("company"), "role, value")
    broader = {value for role, value in values if role == "broader"}
    assert broader == {k for (k,) in _rows(con, store, hub_table("party"), "hub_key")}
    assert len(broader) == 3 and {uuid.UUID(k).version for k in broader} == {4}


def test_a_key_written_twice_makes_no_link_twice(con):
    from provisa.entities.runner import hub_keys_table, row_keys_table

    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys, edges=True)
    links = _rows(con, store, link_table("crm"), "source_column, raw_value, hub_key")
    edges = _rows(con, store, edge_table("crm"), "from_key, to_key")
    hubs, rows = (store_ref(store, t("company")) for t in (hub_keys_table, row_keys_table))
    con.execute(f"INSERT INTO {hubs} SELECT * FROM {hubs}")
    con.execute(f"INSERT INTO {rows} SELECT locator, CAST(uuid() AS VARCHAR) FROM {rows}")
    _refresh(store, keys, edges=True)
    assert _rows(con, store, link_table("crm"), "source_column, raw_value, hub_key") == links
    assert _rows(con, store, edge_table("crm"), "from_key, to_key") == edges


def test_two_orgs_with_the_same_rows_share_no_key(con):
    other = duckdb.connect()
    other.execute("CREATE SCHEMA src")
    other.execute(
        "CREATE TABLE src.companies (id INTEGER, name VARCHAR, code VARCHAR, owner INTEGER)"
    )
    other.executemany("INSERT INTO src.companies VALUES (?, ?, ?, ?)", ROWS)
    one, two = _store(con), _store(other)
    _refresh(one, HubKeyring(), edges=True)
    _refresh(two, HubKeyring(), edges=True)
    assert _served_keys(con, one) & _served_keys(other, two) == set()
    other.close()


def test_a_rebuild_after_a_restart_gives_every_row_the_key_it_had(con):
    keys = HubKeyring()
    _refresh(_store(con), keys, edges=True)
    hub, links = _hub(con, _store(con)), _links(con, _store(con))
    edges = _rows(con, _store(con), edge_table("crm"), "from_key, type, to_key")
    acme, globex, initech = (hub[n][0] for n in ("acme", "globex", "initech"))
    assert edges == sorted([(globex, "OWNED_BY", acme), (initech, "OWNED_BY", acme)])
    # The source's rows in another order, one of them new.
    con.execute("CREATE TABLE src.other AS SELECT * FROM src.companies ORDER BY id DESC")
    con.execute("DELETE FROM src.companies")
    con.execute("INSERT INTO src.companies VALUES (9, 'Aaa', 'A-0', NULL)")
    con.execute("INSERT INTO src.companies SELECT * FROM src.other")
    _refresh(_store(con), keys, edges=True, at="2026-12-23 11:00:00")
    assert {n: v for n, v in _hub(con, _store(con)).items() if n != "aaa"} == hub
    assert {k: v for k, v in _links(con, _store(con)).items() if v in links.values()} == links
    assert _rows(con, _store(con), edge_table("crm"), "from_key, type, to_key") == edges


def test_of_two_rows_that_become_one_the_least_nodes_key_is_kept_and_a_split_gives_each_its_own(
    con,
):
    keys, store = HubKeyring(), _store(con)
    con.execute("DELETE FROM src.companies WHERE id = 3")
    _refresh(store, keys)
    before = _links(con, store)
    acme, globex = before["code", "A-1"][0], before["code", "G-1"][0]
    # One code: one hub row, whose least node is Acme's.
    con.execute("UPDATE src.companies SET code = 'A-1' WHERE id = 2")
    _refresh(store, keys)
    assert {hub for hub, _ in _links(con, store).values()} == {acme}
    retired = dict(_rows(con, store, hub_table("company"), "hub_key, retired"))
    assert (retired[acme], retired[globex]) == (False, True)
    # Another company while Globex's key is retired is given a new one.
    con.execute("INSERT INTO src.companies VALUES (4, 'Hooli', 'H-1', NULL)")
    _refresh(store, keys)
    assert _links(con, store)["code", "H-1"][0] not in {acme, globex}
    # Split: the part holding the least node keeps its key, and the other has its own again.
    con.execute("UPDATE src.companies SET code = 'G-1' WHERE id = 2")
    _refresh(store, keys)
    after = _links(con, store)
    assert (after["code", "A-1"][0], after["code", "G-1"][0]) == (acme, globex)
    # The rows are the same rows throughout.
    assert {k: after[k][1] for k in before} == {k: row for k, (_, row) in before.items()}


def test_a_retired_key_is_given_to_no_other_hub_row(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys)
    acme = _hub(con, store)["acme"][0]
    con.execute("UPDATE src.companies SET name = 'Zeta', code = 'Z-1' WHERE id = 1")
    _refresh(store, keys)
    hub = _hub(con, store)
    assert hub["acme"] == (acme, True)
    assert hub["zeta"][0] != acme
    # The same identity, returned, has the key that was always its own.
    con.execute("UPDATE src.companies SET name = 'Acme', code = 'A-1' WHERE id = 1")
    _refresh(store, keys)
    assert _hub(con, store)["acme"] == (acme, False)


def test_an_exclusion_names_a_hub_row_by_its_key_on_every_refresh(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys, edges=True)
    hub = {name: key for name, (key, _) in _hub(con, store).items()}
    kept = [
        Exclusion(hub["globex"]),
        Exclusion(hub["acme"], "crm", "companies", "name", "Acme"),
    ]
    for _ in range(2):
        _refresh(_store(con), keys, exclusions=kept, edges=True)
        links = _links(con, store)
        assert ("name", "Acme") not in links and links["code", "A-1"][0] == hub["acme"]
        assert hub["globex"] not in {h for h, _ in links.values()}
        edges = _rows(con, store, edge_table("crm"), "from_key, to_key")
        assert edges == [(hub["initech"], hub["acme"])]


def test_every_region_gives_a_hub_row_the_orgs_key(con):
    keys = HubKeyring()
    here = _store(con)
    _refresh(here, keys)
    elsewhere = duckdb.connect()
    elsewhere.execute("CREATE SCHEMA src")
    elsewhere.execute(
        "CREATE TABLE src.companies (id INTEGER, name VARCHAR, code VARCHAR, owner INTEGER)"
    )
    elsewhere.executemany("INSERT INTO src.companies VALUES (?, ?, ?, ?)", reversed(ROWS))
    there = _store(elsewhere)
    _refresh(there, keys)
    assert _hub(elsewhere, there) == _hub(con, here)
    assert _links(elsewhere, there) == _links(con, here)
    elsewhere.close()


def test_a_copied_store_keeps_its_keys_and_an_orgs_own_key_wins(con):
    store = _store(con)
    _refresh(store, HubKeyring(), edges=True)
    served = _served_keys(con, store)
    # The copy's org holds no key: it takes the store's.
    cloned = HubKeyring()
    _refresh(_store(con), cloned, edges=True)
    assert _served_keys(con, store) == served
    assert {k for k, _ in _hub(con, store).values()} == set(cloned.held.values())
    assert {row for _, row in _links(con, store).values()} == set(cloned.rows.values())
    # An org that holds other keys for the same hub rows has its own, and no row under another.
    own = HubKeyring()
    held = own.give("company", {i: None for _, i in cloned.held})
    own.give("company", {i: None for _, i in cloned.rows}, "row")
    _refresh(_store(con), own, edges=True)
    assert {k for k, _ in _hub(con, store).values()} == set(held.values())
    assert _served_keys(con, store) == set(held.values()) | set(own.rows.values())
    assert _served_keys(con, store) & served == set()


def test_a_hub_row_under_a_key_no_identity_holds_is_no_longer_served(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys)
    kept = _hub(con, store)
    con.execute(
        f"INSERT INTO {store_ref(store, hub_table('company'))} (hub_key, norm_name, retired) "
        "VALUES (?, 'former', false)",
        [str(uuid.uuid4())],
    )
    _refresh(store, keys)
    assert _hub(con, store) == kept


def test_an_embedded_store_is_given_the_keys_too(con, tmp_path):
    from provisa.federation.materialize_broker import get_broker

    broker = get_broker(str(tmp_path / "store.duckdb"))
    keys = HubKeyring()
    store = BrokerStore(FakeRuntime(con), broker, reason="test")
    _refresh(store, keys)
    read = f"SELECT hub_key FROM {store_ref(store, hub_table('company'))}"
    built = {k for (k,) in broker.execute(read)}
    assert built == set(keys.held.values()) and len(built) == 3
    _refresh(BrokerStore(FakeRuntime(con), broker, reason="test"), keys)
    assert {k for (k,) in broker.execute(read)} == built


@pytest.mark.parametrize("made", [uuid.uuid1, uuid.uuid4])
def test_a_key_is_random_whatever_uuid_the_engine_makes(con, monkeypatch, made):
    # An engine whose UUID is a version 1 (MySQL's own), and one that makes one a statement.
    monkeypatch.setattr(exp, "Uuid", lambda: exp.Literal.string(str(made())))
    store = _store(con)
    _refresh(store, HubKeyring(), edges=True)
    keys = _served_keys(con, store)
    assert len(keys) == 6 and {uuid.UUID(k).version for k in keys} == {4}
    assert not [s for s in store._runtime.executed if "uuid" in s.lower()]


def _identity(name: str) -> str:
    return hashlib.md5(f"company|n||{name}".encode()).hexdigest()


def test_no_statement_holds_what_a_key_is_the_key_of(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys)
    # Another process, whose org holds other keys: every key of the store is replaced.
    again = _store(con)
    _refresh(again, HubKeyring(), edges=True)
    told = "\n".join([*store._runtime.executed, *again._runtime.executed])
    known = [of for _, of in (*keys.held, *keys.rows)]
    assert len(known) == 6
    assert [of for of in known if of in told] == []


@pytest.mark.parametrize("kind", ["hub", "row"])
def test_a_key_the_store_lost_fails_the_build_by_name(con, monkeypatch, kind):
    from provisa.entities import runner

    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys, edges=True)
    hub, links = _hub(con, store), _links(con, store)
    give = runner._give_keys

    async def losing(resolution, store_, asked, settled):
        await give(resolution, store_, asked, settled)
        if asked.kind.name == kind:
            table = {"hub": runner.hub_keys_table, "row": runner.row_keys_table}[kind]("company")
            con.execute(f"DELETE FROM {store_ref(store, table)}")

    book = ScanBook()
    monkeypatch.setattr(runner, "_give_keys", losing)
    with pytest.raises(runner.KeysMissing, match=f"'company'.* no {kind} key for 3 of its rows"):
        _refresh(store, keys, book=book)
    assert book.status("company").state == "failed"
    # What a reader is served is what it was, and the next refresh is whole.
    assert (_hub(con, store), _links(con, store)) == (hub, links)
    monkeypatch.setattr(runner, "_give_keys", give)
    _refresh(store, keys, book=book)
    assert (_hub(con, store), _links(con, store)) == (hub, links)


def test_a_store_built_anew_gives_every_row_the_key_it_had(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys)
    before = _links(con, store)
    con.execute("DROP SCHEMA store CASCADE")
    _refresh(_store(con), keys)
    assert _links(con, store) == before


# -- the org's hub keys, in its model store --------------------------------------------------------


def _of(name: str) -> str:
    return hashlib.md5(name.encode()).hexdigest()


async def _settle(conn, offered, entity="company", kind=hub_keys.HUB) -> dict[str, str]:
    of = pa.array([_of(name) for name in offered], pa.large_string())
    held = pa.array(list(offered.values()), pa.large_string())
    settled = await hub_keys.settle(conn, kind, entity, of, held)
    return dict(zip(offered, settled.to_pylist(), strict=True))


def _settled(control_plane, offered, entity="company", kind=hub_keys.HUB) -> dict[str, str]:
    async def run():
        async with control_plane.org().acquire() as conn:
            return await _settle(conn, offered, entity, kind)

    return asyncio.run(run())


def _org_keys(control_plane):
    from provisa.entities.views import _org_keys

    return _org_keys(SimpleNamespace(model_db=control_plane.org()))


@pytest.mark.parametrize("kind", [hub_keys.HUB, hub_keys.ROW])
def test_the_first_asker_gives_an_identity_its_key_and_all_are_answered_it(control_plane, kind):
    first = _settled(control_plane, {"a": None, "b": None}, kind=kind)
    assert {uuid.UUID(k).version for k in first.values()} == {4}
    assert first["a"] != first["b"]
    # Among others new to the org, in another order, one offered with another key.
    asked = {"b": None, "c": None, "a": str(uuid.uuid4()), "e": None}
    again = _settled(control_plane, asked, kind=kind)
    assert {i: again[i] for i in first} == first
    assert len(set(again.values())) == 4
    assert _settled(control_plane, dict.fromkeys(again), kind=kind) == again
    # A key a store holds is kept, and another entity's hub row of the same identity has its own.
    held = str(uuid.uuid4())
    assert _settled(control_plane, {"d": held}, kind=kind) == {"d": held}
    assert _settled(control_plane, {"a": None}, entity="person", kind=kind)["a"] != first["a"]
    assert _settled(control_plane, {}, kind=kind) == {}


def test_a_hub_rows_key_and_a_linked_rows_are_kept_apart(control_plane):
    hub = _settled(control_plane, {"a": None})
    assert _settled(control_plane, {"a": None}, kind=hub_keys.ROW) != hub


def test_many_askers_at_once_are_answered_one_key_for_each(control_plane):
    asks = [range(0, 6000), range(2000, 8000), range(4000, 10_000), range(0, 6000)]
    gate, out, failed = threading.Barrier(len(asks)), {}, []

    def ask(n: int) -> None:
        try:
            gate.wait(60)
            out[n] = _settled(control_plane, {str(i): None for i in asks[n]})
        except BaseException as exc:  # shown by the assertion below, on the test's own thread
            failed.append(repr(exc))

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(len(asks))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert failed == []
    seen: dict[str, str] = {}
    for answered in out.values():
        assert {i: seen.setdefault(i, k) for i, k in answered.items()} == answered
    assert len(seen) == len(set(seen.values())) == 10_000


def test_the_scanner_and_the_build_give_a_name_one_key(con, control_plane):
    async def scanned() -> dict[str, str]:
        async with control_plane.org().acquire() as conn:
            return await hub_keys.of_names(conn, "company", {"acme", "umbrella"})

    before, keys = asyncio.run(scanned()), _org_keys(control_plane)
    con.execute("UPDATE src.companies SET code = NULL")
    store = _store(con)
    _refresh(store, keys)
    assert _hub(con, store)["acme"][0] == before["acme"]
    con.execute("INSERT INTO src.companies VALUES (5, 'Umbrella', NULL, NULL)")
    _refresh(store, keys)
    assert _hub(con, store)["umbrella"][0] == before["umbrella"]
    assert asyncio.run(scanned()) == before
    # A store of another region, and one built again from nothing.
    links = _links(con, store)
    con.execute("DROP SCHEMA store CASCADE")
    _refresh(_store(con), keys)
    assert _links(con, store) == links


def test_a_clone_is_given_the_keys(control_plane):
    from provisa.core.env_copy import copy_found_texts

    held = [_settled(control_plane, {"a": None, "b": None}, kind=k) for k in ("hub", "row")]

    async def cloned() -> list[dict[str, str]]:
        tables = ("text_entity_sources", "text_entity_names", "entity_hub_keys", "entity_row_keys")
        async with control_plane.org().acquire() as conn:
            await conn.execute("CREATE SCHEMA cloned")
            for table in tables:
                await conn.execute(f"CREATE TABLE cloned.{table} (LIKE {table} INCLUDING ALL)")
            await copy_found_texts(conn, "org_default", "cloned")
            hubs = await conn.fetch(
                "SELECT identity AS i, hub_key AS k FROM cloned.entity_hub_keys"
            )
            rows = await conn.fetch("SELECT locator AS i, row_key AS k FROM cloned.entity_row_keys")
            return [{str(r["i"]): str(r["k"]) for r in found} for found in (hubs, rows)]

    named = [{str(uuid.UUID(_of(i))): k for i, k in given.items()} for given in held]
    assert asyncio.run(cloned()) == named


@pytest.mark.parametrize(
    "altered",
    [
        "RENAME COLUMN identity TO former",
        "ADD CONSTRAINT refuses CHECK (entity <> 'company') NOT VALID",
    ],
)
@pytest.mark.parametrize("among", [False, True])
def test_a_failed_refresh_tells_the_entity_and_the_kind_of_failure(
    con, control_plane, altered, among
):
    """Neither the parameters nor the row a store names in its error is told, whether the keys
    asked for are the entity's first or not."""
    con.execute("UPDATE src.companies SET code = NULL")
    if among:
        _settled(control_plane, {"another": None})

    async def alter() -> None:
        async with control_plane.org().acquire() as conn:
            await conn.execute(f"ALTER TABLE entity_hub_keys {altered}")

    asyncio.run(alter())
    book = ScanBook()
    with pytest.raises(hub_keys.KeysNotSettled) as failed:
        _refresh(_store(con), _org_keys(control_plane), book=book)
    told = [str(book.status("company").error), "".join(traceback.format_exception(failed.value))]
    for text in told:
        assert "the keys of entity 'company' could not be settled: " in text
        assert "SQLSTATE 42703" in text or "SQLSTATE 23514" in text
        assert not [n for n in ("acme", "globex", "initech") if _identity(n) in text]
        assert not re.search(r"[0-9a-f]{8}-?[0-9a-f]{4}|DETAIL|parameters", text)


def test_a_decision_naming_a_former_key_is_removed_with_the_keys(control_plane):
    """A steward's decisions of before keys were random name no hub row; those made since stay."""
    from provisa.core import model_change
    from provisa.entities import views
    from provisa.entities.text import found

    old, new = _identity("acme"), str(uuid.uuid4())
    target = SimpleNamespace(domain_id="crm", table_id=7, table_name="notes", column_name="body")

    def edge(key: str, kind: str = "entity"):
        return found.FoundEdge("", kind, key, "company" if kind == "entity" else None, 0.5, 3)

    async def go():
        async with control_plane.org().acquire() as conn, model_change.committed_by_caller():
            await conn.execute("SET session_replication_role = replica")
            # A term is no hub row, whatever its key looks like.
            edges = [edge(old), edge(new), edge(_identity("globex")), edge(old, "term")]
            await found.store_edges(conn, target, edges)
            held = {
                (e["target_kind"], e["target_key"]): e["id"] for e in await found.list_edges(conn)
            }
            for key, state in (
                (old, "curated"),
                (_identity("globex"), "excluded"),
                (new, "curated"),
            ):
                await found.decide_edge(
                    conn, held["entity", key], curation_state=state, reason="r", by="s"
                )
            await conn.execute(
                "INSERT INTO entity_edge_exclusions (edge_type, from_key, to_key, reason) VALUES "
                f"('OWNED_BY', '{old}', '{new}', 'r'), ('OWNED_BY', '{new}', '{old}', 'r'), "
                f"('OWNED_BY', '{new}', '{new}', 'r')"
            )
            await conn.execute(
                "INSERT INTO entity_exclusions (entity, hub_key, reason) VALUES "
                f"('company', '{old}', 'r'), ('company', '{new}', 'r')"
            )
            await views.sync(conn)
            return (
                {(e["target_kind"], e["target_key"]) for e in await found.list_edges(conn)},
                await conn.fetch("SELECT from_key, to_key FROM entity_edge_exclusions"),
                await conn.fetch("SELECT hub_key FROM entity_exclusions"),
            )

    edges, links, hubs = asyncio.run(go())
    assert edges == {("entity", new), ("term", old)}
    assert [tuple(r.values()) for r in links] == [(new, new)]
    assert [r["hub_key"] for r in hubs] == [new]
