# Copyright (c) 2026 Kenneth Stott
# Canary: 5cd28634-bedb-4ff0-846a-b90e99a751ec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2394 THE KEYS OF HUB ROWS AND LINKED ROWS, over time: a store an earlier release built holds
no key of that release after one refresh, its text mentions among them, and the scanner's next
writes stand; a mention no hub row stands for states no edge; and the key of a source row that is
gone is kept, so the row has it again when it returns.

``req_2394_fixtures/former_store.json`` is what that release's own statements left in a store: one
refresh of an entity, a scan of a text column of its domain and of one of a domain that grounds
nothing, and one refresh of the edges."""

# Requirements: REQ-2394, REQ-2281, REQ-2282

from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.build import Resolution
from provisa.entities.graph import MentionSource
from provisa.entities.plans import DeclaredEdges, DocumentTexts, EdgePlan, EntityPlan
from provisa.entities.runner import (
    ScanBook,
    clear_former_mentions,
    mentions_table,
    refresh_edges,
    refresh_plan,
    row_keys_table,
    targets_of,
)
from provisa.entities.served import edge_table, link_table
from provisa.entities.text import mentions
from provisa.entities.text.matcher import Mention
from provisa.entities.text.patterns import (
    ENTITY,
    EntityValues,
    PatternKey,
    entity_patterns,
    unheld_names,
)
from provisa.entities.text.scope import ScanTarget
from tests.helpers import HubKeyring, transpile
from tests.unit.test_entities_runner import Signals
from tests.unit.test_entity_keys_random import (
    COMPANY,
    GROUNDINGS,
    OWNERS,
    OWNS,
    ROWS,
    _hub,
    _links,
    _of,
    _org_keys,
    _rows,
    _store,
)

FORMER = json.loads(
    (Path(__file__).with_name("req_2394_fixtures") / "former_store.json").read_text()
)
BODY = "we buy from Globex"
CRM = ScanTarget(7, "pg", "src", "companies", "crm", "body")
DOCS = ScanTarget(8, "pg", "src", "notes", "docs", "body")
TEXTS = MentionSource(
    domain_id="crm",
    table_name="companies",
    table_ref=exp.table_("companies", db="src", quoted=True),
    text_column="body",
    row_entity="company",
    row_table="companies",
    row_columns=("id",),
)


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute(
        "CREATE TABLE src.companies "
        "(id INTEGER, name VARCHAR, code VARCHAR, owner INTEGER, body VARCHAR)"
    )
    c.executemany(
        "INSERT INTO src.companies VALUES (?, ?, ?, ?, ?)",
        [(*row, BODY if row[0] == 1 else "x") for row in ROWS],
    )
    yield c
    c.close()


@pytest.fixture
def former(con):
    """The store as the earlier release left it."""
    for schema in {t["schema"] for t in FORMER}:
        con.execute(f'CREATE SCHEMA "{schema}"')
    for t in FORMER:
        name = f'"{t["schema"]}"."{t["table"]}"'
        con.execute(f"CREATE TABLE {name} ({', '.join(f'{n} {k}' for n, k in t['columns'])})")
        if t["rows"]:
            marks = ", ".join("?" for _ in t["columns"])
            con.executemany(f"INSERT INTO {name} VALUES ({marks})", t["rows"])
    return _store(con)


def _refresh(store, keys, *, book=None, scanned=("docs",)) -> None:
    async def run() -> None:
        plan = EntityPlan(5, COMPANY, GROUNDINGS, [])
        await refresh_plan(
            plan,
            store,
            book=book or ScanBook(),
            now="2026-12-24 10:00:00",
            signals=Signals(),
            keys=keys,
            scanned=scanned,
        )

    asyncio.run(run())


def _edges(store) -> None:
    plan = EdgePlan(
        declared=[DeclaredEdges(7, "pg", "src", OWNERS)],
        types=[OWNS],
        entities={"company": COMPANY},
        feeding={"company": {"crm"}},
        exclusions=[],
        hub_exclusions=[],
        documents=[DocumentTexts(7, "pg", "src", TEXTS)],
    )
    asyncio.run(
        refresh_edges(plan, store, book=ScanBook(), now="2026-12-24 11:00:00", signals=Signals())
    )


def _scan(store, target: ScanTarget, key: str, entity: str = "company") -> None:
    """What the scanner writes of one text naming the hub row under ``key``."""
    named = Mention(PatternKey(ENTITY, key, entity=entity), "Globex", 0.9, (12, 18))
    found = [(mentions.TextRow(BODY, "c"), [named])]
    links = mentions.link_rows(target, found, now="2026-12-24 10:30:00")
    table = mentions_table(target.domain_id)

    async def run() -> None:
        await store.prepare()
        for s in mentions.store_statements(store.node(link_table(target.domain_id)), target, links):
            await store.run(s)
        for s in mentions.mention_store_statements(
            store.node(table), target, mentions.mention_rows(target, found, links)
        ):
            await store.run(s)

    asyncio.run(run())


SCANNED = [
    (link_table("crm"), "hub_key, row_key"),
    (link_table("docs"), "hub_key, row_key"),
    (mentions_table("crm"), "hub_key"),
    (mentions_table("docs"), "hub_key"),
    (edge_table("crm"), "from_key, to_key"),
]


def _former_keys(con, store) -> dict[str, int]:
    """How many keys of the earlier release each table a mention is written to holds."""
    out = {}
    for table, columns in SCANNED:
        held = [k for row in _rows(con, store, table, columns) for k in row if k is not None]
        out[f"{table.schema_name}.{table.table_name}"] = sum(
            1 for k in held if re.fullmatch("[0-9a-f]{32}", k)
        )
    return out


def _mentioned(con, store, domain_id: str) -> list[tuple]:
    rows = _rows(con, store, link_table(domain_id), "entity, hub_key")
    return [row for row in rows if row[0].startswith("text:")]


def test_one_refresh_leaves_no_key_of_the_earlier_release_and_a_scan_writes_the_mentions_again(
    con, former
):
    assert all(_former_keys(con, former).values())
    keys, book = HubKeyring(), ScanBook()
    _refresh(former, keys, book=book)
    # Before any edge is rebuilt, no MENTIONS edge is left to a key no hub row has.
    kinds = _rows(con, former, edge_table("crm"), "type")
    assert kinds == [("OWNED_BY",), ("OWNED_BY",)]
    _edges(former)
    assert set(_former_keys(con, former).values()) == {0}
    # A term's mention is under the term's id, and stays.
    for domain_id in ("crm", "docs"):
        assert _mentioned(con, former, domain_id) == [("text:term", "41")]
        assert _rows(con, former, mentions_table(domain_id), "hub_key") == []
    hub = {name: key for name, (key, _) in _hub(con, former).items()}
    for target in (CRM, DOCS):
        _scan(former, target, hub["globex"])
    _refresh(former, keys, book=book)
    _refresh(former, keys)
    _edges(former)
    for domain_id in ("crm", "docs"):
        assert _mentioned(con, former, domain_id) == [("text:entity:company", hub["globex"])]
    edges = _rows(con, former, edge_table("crm"), "type, from_key, to_key")
    assert ("MENTIONS", hub["acme"], hub["globex"]) in edges and len(edges) == 3


def test_a_domains_former_mentions_go_whatever_entity_they_name(con, former):
    """An entity that is built no longer has no refresh of its own to remove them."""
    asyncio.run(clear_former_mentions(former, ["docs"], book=ScanBook()))
    assert _mentioned(con, former, "docs") == [("text:term", "41")]
    assert _rows(con, former, mentions_table("docs"), "hub_key") == []


def test_a_mention_of_a_name_no_hub_row_holds_yet_stays(con):
    """An alias of a name no hub row holds is written under the key held for that name's row."""
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys, scanned=())
    held = str(uuid.uuid4())
    _scan(store, DOCS, held)
    _refresh(store, keys)
    _refresh(store, keys, book=ScanBook())
    assert _mentioned(con, store, "docs") == [("text:entity:company", held)]


def test_a_mention_under_a_key_the_org_has_another_for_goes_with_the_key(con):
    store, copied = _store(con), HubKeyring()
    _refresh(store, copied, scanned=())
    former = _hub(con, store)["globex"][0]
    for target in (CRM, DOCS):
        _scan(store, target, former)
    _scan(store, ScanTarget(8, "pg", "src", "notes", "docs", "title"), former, entity="party")
    own = HubKeyring()
    own.give("company", {i: None for _, i in copied.held})
    _refresh(_store(con), own)
    assert _mentioned(con, store, "crm") == []
    assert _mentioned(con, store, "docs") == [("text:entity:party", former)]
    assert _rows(con, store, mentions_table("crm"), "hub_key") == []
    assert _rows(con, store, mentions_table("docs"), "entity") == [("party",)]


def test_a_mention_no_hub_row_stands_for_states_no_edge(con):
    store = _store(con)
    _refresh(store, HubKeyring())
    globex = _hub(con, store)["globex"][0]
    for key, entity, stated in (
        (str(uuid.uuid4()), "company", 0),
        # The key of another entity's hub row, and of an entity with no hub.
        (globex, "party", 0),
        (globex, "company", 1),
    ):
        _scan(store, CRM, key, entity)
        _edges(store)
        kinds = [k for (k,) in _rows(con, store, edge_table("crm"), "type")]
        assert kinds.count("MENTIONS") == stated


def test_a_hub_row_under_a_key_of_the_earlier_release_is_no_pattern():
    """A scan that starts before the entity is built again writes none of its keys."""
    old, new = _of("company|n||acme"), str(uuid.uuid4())
    rows = ((old, "acme", "Acme"), (new, "globex", "Globex"))
    names, aliases = ((old, "acme ltd"), (new, "globex")), {"ac": "acme", "gx": "globex"}
    assert unheld_names(rows, names, aliases) == ["acme"]
    held = str(uuid.uuid4())
    values = EntityValues("company", rows, names, aliases, unheld={"acme": held})
    found = {(p.phrase, p.key.key) for p in entity_patterns(values)}
    assert found == {("globex", new), ("gx", new), ("ac", held)}


# -- a source row that is gone ---------------------------------------------------------------------


def _row_keys(con, store) -> set[str]:
    return {k for (k,) in _rows(con, store, row_keys_table("company"), "row_key")}


def test_a_source_row_that_returns_has_its_key_again(con):
    keys, store, book = HubKeyring(), _store(con), ScanBook()
    _refresh(store, keys, book=book)
    before = _links(con, store)
    con.execute("DELETE FROM src.companies WHERE id = 3")
    _refresh(store, keys, book=book)
    assert _links(con, store) == {k: v for k, v in before.items() if k[1] not in ("I-1", "Initech")}
    assert _row_keys(con, store) == set(keys.rows.values()) == {row for _, row in before.values()}
    con.execute("INSERT INTO src.companies VALUES (3, 'Initech', 'I-1', 1, 'x')")
    _refresh(store, keys, book=book)
    assert _links(con, store) == before


def test_a_row_away_for_one_regions_refresh_has_one_key_in_both(con):
    """Emptied and loaded again: one region refreshed in between, the other did not."""
    keys, here, there = HubKeyring(), ScanBook(), ScanBook()
    with duckdb.connect() as other:
        other.execute("CREATE SCHEMA src")
        rows = con.execute("SELECT * FROM src.companies").fetchall()
        other.execute(
            "CREATE TABLE src.companies "
            "(id INTEGER, name VARCHAR, code VARCHAR, owner INTEGER, body VARCHAR)"
        )
        other.executemany("INSERT INTO src.companies VALUES (?, ?, ?, ?, ?)", rows)
        _refresh(_store(con), keys, book=here)
        _refresh(_store(other), keys, book=there)
        con.execute("DELETE FROM src.companies")
        _refresh(_store(con), keys, book=here)
        con.executemany("INSERT INTO src.companies VALUES (?, ?, ?, ?, ?)", rows)
        _refresh(_store(con), keys, book=here)
        _refresh(_store(other), keys, book=there)
        assert _links(con, _store(con)) == _links(other, _store(other))


def test_the_org_keeps_the_keys_of_gone_rows(con, control_plane):
    keys, store = _org_keys(control_plane), _store(con)

    async def held() -> set[str]:
        async with control_plane.org().acquire() as conn:
            rows = await conn.fetch("SELECT row_key FROM entity_row_keys")
            return {str(r["row_key"]) for r in rows}

    _refresh(store, keys)
    linked = {row for _, row in _links(con, store).values()}
    assert len(linked) == 3 and asyncio.run(held()) == linked
    con.execute("DELETE FROM src.companies WHERE id = 3")
    _refresh(store, keys)
    assert asyncio.run(held()) == linked


def test_no_statement_holds_the_locator_of_a_gone_row(con):
    keys, store = HubKeyring(), _store(con)
    _refresh(store, keys)
    known = [of for _, of in keys.rows]
    con.execute("DELETE FROM src.companies WHERE id = 3")
    _refresh(store, keys)
    assert not [of for of in known if of in "\n".join(store._runtime.executed)]


# -- large hubs ------------------------------------------------------------------------------------


def test_the_hub_rows_with_no_key_are_found_by_one_join(con, control_plane):
    """PostgreSQL reads a NOT IN once per hub row where the keys outgrow its memory for hashing."""
    resolution = Resolution(
        COMPANY,
        [g.grounding for g in GROUNDINGS],
        [],
        targets_of(_store(con)),
        ["crm"],
        now="2026-12-24 10:00:00",
    )
    tests = [
        s
        for s in resolution._hub()
        if isinstance(s, (exp.Delete, exp.Update)) and s.find(exp.Exists) is not None
    ]
    assert [type(s) for s in tests] == [exp.Delete, exp.Update]
    assert not [s for s in resolution._hub() if s.find(exp.Not) and "NOT IN" in s.sql("postgres")]

    async def plans() -> list[str]:
        async with control_plane.org().acquire() as conn:
            out = []
            async with conn.transaction():
                for s in tests:
                    for table in {t.sql("postgres") for t in _plain_tables(s)}:
                        schema = table.split(".")[0]
                        if "." in table:
                            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                        await conn.execute(
                            f"CREATE TABLE IF NOT EXISTS {table} (hub_key TEXT, retired BOOLEAN)"
                        )
                        await conn.execute(
                            f"INSERT INTO {table} SELECT md5(i::text), false "
                            "FROM generate_series(1, 200000) i"
                        )
                        await conn.execute(f"ANALYZE {table}")
                    text = transpile(s, "postgres", generated=False)
                    rows = await conn.fetch("EXPLAIN " + text)
                    out.append("\n".join(str(r[0]) for r in rows))
            return out

    for plan in asyncio.run(plans()):
        assert "Anti Join" in plan and "SubPlan" not in plan, plan


def _plain_tables(statement: exp.Expr) -> list[exp.Table]:
    out = []
    for table in statement.find_all(exp.Table):
        plain = table.copy()
        plain.set("alias", None)
        out.append(plain)
    return out
