# Copyright (c) 2026 Kenneth Stott
# Canary: e2b7409d-6f1a-4c83-95de-08c4a7b3d615
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-24): discovery finds a table that looks like an MDM's crosswalk by the
registered keys in it, works out how its keys read, and writes the view into the canonical MDM
crosswalk table. The tables are real ones in DuckDB, each suggested view is run there, and its rows
are read as an entity build reads them."""

# Requirements: REQ-2371, REQ-2281

from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.api.admin import mdm_mapping as mm
from provisa.api.errors import ApiError
from provisa.discovery import gather
from provisa.discovery.columns import UNKNOWN, ColumnFacts, TableFacts, type_groups
from provisa.entities.crosswalk import (
    COLUMNS,
    Crosswalk,
    MappedTable,
    crosswalk_observations,
    named_sets,
    resolved,
)
from provisa.entities.crosswalk_store import kind_of
from provisa.entities.model import Entity
from provisa.transpiler.transpile import transpile

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "customer360"

NAMES = [
    "Acme",
    "Globex",
    "Initech",
    "Umbrella",
    "Stark Industries",
    "Wayne Enterprises",
    "Cyberdyne",
    "Tyrell",
    "Soylent",
    "Oscorp",
    "Hooli",
    "Vandelay",
]


def _duck(statement: exp.Expr) -> str:
    text = statement.sql(dialect="postgres")
    return transpile(sqlglot.parse_one(text, read="postgres"), "duckdb", generated=False)


class World:
    """Tables ``domain.name`` in DuckDB, read as the governed pipeline would read them."""

    def __init__(self) -> None:
        self.con = duckdb.connect()
        self.facts: dict[str, TableFacts] = {}
        self.unreadable: set[int] = set()
        self.statements: list[str] = []
        self.by_caller: list[str] = []

    def table(self, name: str, columns: str, rows: list[tuple], key: tuple[str, ...] = ()) -> None:
        domain, table = name.split(".")
        spec = [c.split() for c in columns.split(", ")]
        self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {domain}")
        self.con.execute(f"CREATE TABLE {name} ({', '.join(columns.split(', '))})")
        self.con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(spec))})", rows)
        self.facts[name] = TableFacts(
            table_id=len(self.facts) + 1,
            domain_id=domain,
            schema_name="public",
            table_name=table,
            description=None,
            tags=(),
            role=None,
            columns=tuple(
                ColumnFacts(
                    name=n.strip('"'),
                    data_type=t.lower(),
                    description=None,
                    tags=(),
                    classes=(UNKNOWN,),
                    sensitive=False,
                    samples=(),
                    is_primary_key=n in key,
                    groups=type_groups(t, subtype=None, array_depth=0),
                )
                for n, t in spec
            ),
        )

    def feeding(self, *names: str, called: str = "name", email: bool = False) -> mm.Feeding:
        tables: dict[int, MappedTable] = {}
        told: dict[int, tuple] = {}
        for name in names:
            f = self.facts[name]
            tables[f.table_id] = MappedTable(
                source_id=f"{f.domain_id}_db",
                name=f.table_name,
                domain_id=f.domain_id,
                table_name=f.table_name,
                table_ref=exp.to_table(f"t{f.table_id}"),
                key_columns=f.primary_key,
                columns=tuple((c.name, c.name, kind_of(c.data_type)) for c in f.columns),
            )
            told[f.table_id] = ((called, "name", None, ()),)
            if email:
                told[f.table_id] += (("email", "identifier", "email_address", ()),)
        return mm.Feeding(Entity("company"), tables, told)

    # mm.Reader
    def relation(self, table_id: int) -> tuple[str, dict[str, str]] | None:
        if table_id in self.unreadable:
            return None
        [f] = [f for f in self.facts.values() if f.table_id == table_id]
        return f'"{f.domain_id}"."{f.table_name}"', {c.name: c.name for c in f.columns}

    async def rows(self, table: str, statement: exp.Query) -> list[tuple]:
        self.statements.append(statement.sql(dialect="postgres"))
        return self.con.execute(_duck(statement)).fetchall()

    async def caller_rows(self, table: str, statement: exp.Query) -> list[tuple]:
        self.by_caller.append(statement.sql(dialect="postgres"))
        try:
            return self.con.execute(_duck(statement)).fetchall()
        except duckdb.Error as exc:
            raise gather.TableUnreadable(table, str(exc)) from exc

    async def found(self, name: str, fed: mm.Feeding) -> dict[str, Any] | None:
        read = await mm.read_table(self, self.facts[name], fed)
        if read is None:
            return None
        return await mm._described(self, self.facts[name], fed, *read)

    def canonical(self, sql: str) -> list[tuple]:
        return self.con.execute(_duck(sqlglot.parse_one(sql, read="postgres"))).fetchall()

    def linked(self, sql: str, fed: mm.Feeding) -> set[tuple[str, str]]:
        """What an entity build links by the view: each master id with the row it names, by the
        build's own statements."""
        self.con.execute(
            f"CREATE OR REPLACE TABLE mapping AS {_duck(sqlglot.parse_one(sql, read='postgres'))}"
        )
        for t in fed.tables.values():
            self.con.execute(
                f"CREATE OR REPLACE VIEW {t.table_ref.name} AS "
                f"SELECT * FROM {t.domain_id}.{t.table_name}"
            )
        walk = Crosswalk(
            "mdm", "mapping", exp.to_table("mapping"), COLUMNS, (*fed.tables.values(),)
        )
        sets = self.con.execute(_duck(named_sets(fed.entity, walk))).fetchall()
        out: set[tuple[str, str]] = set()
        for domain in {t.domain_id for t in fed.tables.values()}:
            for s in crosswalk_observations(fed.entity, [resolved(walk, sets)], domain):
                rows = self.con.execute(f"SELECT raw_value, canonical FROM ({_duck(s)}) q")
                out |= {(r[0], r[1]) for r in rows.fetchall()}
        return out


def _world() -> World:
    """Accounts with whole-number keys, vendors with a key of a country and a number, and people
    in a CRM whose keys are text."""
    w = World()
    n = range(len(NAMES))
    w.table(
        "crm.accounts",
        "id INTEGER, name VARCHAR",
        [(1007 + i, f"{NAMES[i]} Inc.") for i in n],
        ("id",),
    )
    w.table(
        "erp.vendors",
        "country VARCHAR, vendor_no INTEGER, name VARCHAR",
        [("US" if i % 2 else "DE", 88 + i, NAMES[i].upper()) for i in n],
        ("country", "vendor_no"),
    )
    w.table(
        "desk.customers",
        "code VARCHAR, name VARCHAR",
        [(f"{4400 + i}", NAMES[i]) for i in n],
        ("code",),
    )
    return w


def _vendor(i: int) -> tuple[str, int]:
    return ("US" if i % 2 else "DE", 88 + i)


_ALL = ("crm.accounts", "erp.vendors", "desk.customers")
_N = range(len(NAMES))


def _tables(found: dict[str, Any]) -> list[tuple[str, int, int]]:
    return [
        (f"{x['source']}.{x['table']}", x["rows"], x["found"]) for x in found["preview"]["lines"]
    ]


def _every(w: World, found: dict[str, Any], fed: mm.Feeding, *per: str) -> None:
    """The view finds a record for every row, in both the preview and a build."""
    assert sorted(_tables(found)) == sorted((t, len(NAMES), len(NAMES)) for t in per)
    assert found["preview"]["uncovered"] == []
    links = w.linked(found["sql"], fed)
    assert len(links) == len(per) * len(NAMES)
    assert {m for m, _ in links} == {f"M-{i}" for i in _N}


# -- the layouts and the forms ---------------------------------------------------------------------


async def test_one_row_per_system_with_a_cast_and_a_composite_key():
    w = _world()
    w.table(
        "mdm.customer_xref",
        "master_id VARCHAR, system VARCHAR, record_key VARCHAR",
        [(f"M-{i}", "salesforce", str(1007 + i)) for i in _N]
        + [(f"M-{i}", "netsuite", "{}|{}".format(*_vendor(i))) for i in _N],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.customer_xref", fed)
    assert found is not None
    assert found["mapping"]["master"] == "master_id"
    assert found["mapping"]["by_column"] is False
    assert [(p["where"], [o["table"] for o in p["options"]]) for p in found["places"]] == [
        ([["system", "netsuite"]], ["erp.vendors"]),
        ([["system", "salesforce"]], ["crm.accounts"]),
    ]
    assert found["places"][0]["example"] == "DE|88"
    assert found["places"][0]["options"][0]["reads"] == [["country", "DE"], ["vendor_no", "88"]]
    _every(w, found, fed, "crm_db.accounts", "erp_db.vendors")
    rows = w.canonical(found["sql"])
    assert ("company", "M-0", "crm_db", "accounts", '["id"]', '["1007"]') in rows
    assert (
        "company",
        "M-0",
        "erp_db",
        "vendors",
        '["country","vendor_no"]',
        '["DE","88"]',
    ) in rows


async def test_one_column_per_system():
    w = _world()
    w.table(
        "mdm.company_ids",
        "golden_id VARCHAR, sfdc VARCHAR, ns VARCHAR, note VARCHAR",
        [
            (f"M-{i}", str(1007 + i), None if i == 3 else "{}/{}".format(*_vendor(i)), "ok")
            for i in _N
        ],
        ("golden_id",),
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.company_ids", fed)
    assert found is not None and found["mapping"]["by_column"] is True
    assert found["mapping"]["master"] == "golden_id"
    assert _tables(found) == [("crm_db.accounts", 12, 12), ("erp_db.vendors", 11, 11)]
    assert len(w.linked(found["sql"], fed)) == 23


async def test_location_and_key_in_one_text():
    """The country of a vendor's key repeats as the location does; the keys found tell them
    apart."""
    w = _world()
    w.table(
        "mdm.keys",
        "hub_ref VARCHAR, encoded VARCHAR",
        [(f"M-{i}", f"CRM.sales.accounts.id={1007 + i}") for i in _N]
        + [(f"M-{i}", "ERP|vendors|{}|{}".format(*_vendor(i))) for i in _N],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.keys", fed)
    assert found is not None
    assert [p["prefix"] for p in found["places"]] == ["ERP|vendors|", "CRM.sales.accounts.id="]
    _every(w, found, fed, "crm_db.accounts", "erp_db.vendors")


async def test_location_in_columns_of_their_own():
    w = _world()
    w.table(
        "crm.partners",
        "id INTEGER, name VARCHAR",
        [(70001 + i, NAMES[i]) for i in _N],
        ("id",),
    )
    w.table(
        "mdm.xref",
        "mid VARCHAR, sys VARCHAR, tab VARCHAR, k VARCHAR",
        [(f"M-{i}", "SYS_04", "accounts", str(1007 + i)) for i in _N]
        + [(f"M-{i}", "SYS_04", "partners", str(70001 + i)) for i in _N]
        + [(f"M-{i}", "SYS_09", "accounts", str(4400 + i)) for i in _N],
    )
    fed = w.feeding(*_ALL, "crm.partners")
    found = await w.found("mdm.xref", fed)
    assert found is not None
    assert [[v for _, v in p["where"]] for p in found["places"]] == [
        ["SYS_04", "accounts"],
        ["SYS_04", "partners"],
        ["SYS_09", "accounts"],
    ]
    _every(w, found, fed, "crm_db.accounts", "crm_db.partners", "desk_db.customers")


@pytest.mark.parametrize(
    ("form", "accounts", "desk"),
    [
        ("padded", lambda i: f"{1007 + i:010d}", lambda i: f"{4400 + i:010d}"),
        ("prefixed", lambda i: f"SF-{1007 + i}", lambda i: f"C{4400 + i}"),
        ("mixed", lambda i: f"{1007 + i}", lambda i: f"DESK:{4400 + i:08d}"),
    ],
)
async def test_padded_prefixed_and_mixed_forms(form, accounts, desk):
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", accounts(i)) for i in _N] + [(f"M-{i}", "b", desk(i)) for i in _N],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.xref", fed)
    assert found is not None, form
    _every(w, found, fed, "crm_db.accounts", "desk_db.customers")
    assert found["checks"]["agreeing"] == found["checks"]["compared"] == len(NAMES)


async def test_a_composite_key_written_in_another_order():
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N]
        + [(f"M-{i}", "b", "{1}_{0}".format(*_vendor(i))) for i in _N],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.xref", fed)
    assert found is not None
    [vendors] = [p for p in found["places"] if p["options"][0]["table"] == "erp.vendors"]
    assert vendors["options"][0]["rule"]["order"] == [1, 0]
    _every(w, found, fed, "crm_db.accounts", "erp_db.vendors")


async def test_a_key_holding_a_quote_and_a_backslash_is_written_so_it_reads_back():
    w = _world()
    w.table(
        "legacy.firms",
        "ref VARCHAR, name VARCHAR",
        [(f'a"b\\{i}', NAMES[i]) for i in _N],
        ("ref",),
    )
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N] + [(f"M-{i}", "b", f'a"b\\{i}') for i in _N],
    )
    fed = w.feeding("crm.accounts", "legacy.firms")
    found = await w.found("mdm.xref", fed)
    assert found is not None
    _every(w, found, fed, "crm_db.accounts", "legacy_db.firms")
    keys = [json.loads(r[5]) for r in w.canonical(found["sql"]) if r[3] == "firms"]
    assert ['a"b\\0'] in keys


async def test_two_forms_that_fit_equally_are_both_shown_and_neither_is_chosen():
    w = _world()
    w.table(
        "crm_copy.accounts",
        "id INTEGER, name VARCHAR",
        [(1007 + i, f"{NAMES[i]} Inc.") for i in _N],
        ("id",),
    )
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N]
        + [(f"M-{i}", "b", "{}|{}".format(*_vendor(i))) for i in _N],
    )
    fed = w.feeding(*_ALL, "crm_copy.accounts")
    found = await w.found("mdm.xref", fed)
    assert found is not None
    [tied] = [p for p in found["places"] if p["where"] == [["src", "a"]]]
    assert sorted(o["table"] for o in tied["options"]) == ["crm.accounts", "crm_copy.accounts"]
    # The view covers only the location that is settled; the other's rows are told, not dropped.
    assert _tables(found) == [("erp_db.vendors", 12, 12)]
    assert [(u["location"], u["rows"]) for u in found["preview"]["uncovered"]] == [("a", 12)]
    # Chosen by a person, its rows are read by the reading chosen.
    mapping = mm.Mapping_(**found["mapping"])
    [copy] = [o["rule"] for o in tied["options"] if o["table"] == "crm_copy.accounts"]
    mapping.rules.append(mm.Rule(**copy))
    shown = await mm._view(w, mapping, fed)
    assert shown["preview"]["uncovered"] == []
    assert len(w.linked(shown["sql"], fed)) == 24


async def test_two_orders_of_one_key_that_both_exist_are_both_shown():
    w = _world()
    pairs = [(f"{a}", f"{b}") for a in range(10, 13) for b in range(10, 13) if a != b]
    w.table(
        "geo.sites",
        "x VARCHAR, y VARCHAR, name VARCHAR",
        [(a, b, NAMES[i]) for i, (a, b) in enumerate(pairs)],
        ("x", "y"),
    )
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in range(len(pairs))]
        + [(f"M-{i}", "b", f"{a}-{b}") for i, (a, b) in enumerate(pairs)],
    )
    found = await w.found("mdm.xref", w.feeding("crm.accounts", "geo.sites"))
    assert found is not None
    [sites] = [p for p in found["places"] if p["where"] == [["src", "b"]]]
    # The order whose names agree is listed first, and neither is chosen.
    assert [o["rule"]["order"] for o in sites["options"]] == [[0, 1], [1, 0]]
    assert [r["table_id"] for r in found["mapping"]["rules"]] == [w.facts["crm.accounts"].table_id]


async def test_a_system_of_no_registered_table_is_listed_and_a_later_one_too():
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N]
        + [(f"M-{i}", "b", str(4400 + i)) for i in _N]
        + [(f"M-{i}", "gone", f"zz{i}q") for i in range(5)]
        + [("M-1", None, "77")],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.xref", fed)
    assert found is not None
    assert [(u["location"], u["rows"]) for u in found["preview"]["uncovered"]] == [
        ("", 1),
        ("gone", 5),
    ]
    w.con.execute("INSERT INTO mdm.xref VALUES ('M-2', 'new', '5')")
    again = await mm.preview(w, fed, found["sql"])
    assert [u["location"] for u in again["uncovered"]] == ["", "gone", "new"]
    assert len(w.linked(found["sql"], fed)) == 24


# -- what is never suggested -----------------------------------------------------------------------


async def test_orders_are_not_suggested():
    w = _world()
    w.table(
        "sales.orders",
        "order_no VARCHAR, channel VARCHAR, account VARCHAR, vendor VARCHAR",
        [
            (f"O-{n}", "web" if n % 2 else "store", str(1007 + n % 12), f"{4400 + (n * 5) % 12}")
            for n in range(120)
        ],
        ("order_no",),
    )
    assert await w.found("sales.orders", w.feeding(*_ALL)) is None


async def test_one_order_a_customer_is_not_suggested():
    """Each key appears once, and the records it pairs are different things."""
    w = _world()
    w.table(
        "sales.orders",
        "order_no INTEGER, account INTEGER, supplier VARCHAR",
        [(n, 1007 + n, str(4400 + (n + 5) % 12)) for n in _N],
        ("order_no",),
    )
    assert await w.found("sales.orders", w.feeding(*_ALL)) is None


async def test_parent_and_subsidiary_companies_are_not_suggested():
    w = _world()
    w.table(
        "crm.parents",
        "parent VARCHAR, child VARCHAR",
        [(str(1007 + i), str(1007 + (i + 1) % 12)) for i in _N],
    )
    w.table(
        "crm.owned",
        "group_id VARCHAR, part VARCHAR, company VARCHAR",
        [(f"G-{i}", "parent", str(1007 + i)) for i in _N]
        + [(f"G-{i}", "subsidiary", str(4400 + (i + 1) % 12)) for i in _N],
    )
    fed = w.feeding(*_ALL)
    assert await w.found("crm.parents", fed) is None
    assert await w.found("crm.owned", fed) is None


async def test_companies_of_like_names_and_different_identifiers_are_not_suggested():
    w = World()
    for domain, start in (("crm", 100), ("desk", 900)):
        w.table(
            f"{domain}.companies",
            "id INTEGER, name VARCHAR, email VARCHAR",
            [(start + i, NAMES[i], f"{domain}{i}@example.com") for i in _N],
            ("id",),
        )
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(100 + i)) for i in _N] + [(f"M-{i}", "b", str(900 + i)) for i in _N],
    )
    assert await w.found("mdm.xref", w.feeding("crm.companies", "desk.companies")) is not None
    fed = w.feeding("crm.companies", "desk.companies", email=True)
    assert await w.found("mdm.xref", fed) is None


@pytest.mark.parametrize(
    "made",
    [
        lambda text: hashlib.md5(text.encode()).hexdigest(),
        lambda text: hashlib.sha256(f"random {text}".encode()).hexdigest()[:20],
    ],
    ids=["hashed", "random"],
)
async def test_hashed_and_random_keys_are_not_suggested(made):
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", made(str(1007 + i))) for i in _N]
        + [(f"M-{i}", "b", made(str(4400 + i))) for i in _N],
    )
    assert await w.found("mdm.xref", w.feeding(*_ALL)) is None


async def test_an_entity_fed_by_one_table_gets_no_suggestion():
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N] + [(f"M-{i}", "b", str(4400 + i)) for i in _N],
    )
    assert await w.found("mdm.xref", w.feeding("crm.accounts")) is None
    # Nor where the caller may read only one of them.
    w.unreadable.add(w.facts["desk.customers"].table_id)
    assert await w.found("mdm.xref", w.feeding("crm.accounts", "desk.customers")) is None


# -- the SaaS demo ---------------------------------------------------------------------------------


def _demo() -> World:
    w = World()
    for name, path, key in (
        ("salesforce.accounts", "salesforce/salesforce.Account.tsv", "Id"),
        ("servicenow.companies", "servicenow/servicenow.core_company.tsv", "sys_id"),
        ("stripe.customers", "stripe/default.get_customers.tsv", "id"),
    ):
        with (_DEMO / "replica_rows" / path).open() as f:
            header, *rows = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        columns = ", ".join(f'"{h}" VARCHAR' for h in header)
        w.table(name, columns, [tuple(r) for r in rows], (f'"{key}"',))
    sql = (_DEMO / "db" / "init.sql").read_text()
    [values] = re.findall(r"INSERT INTO mdm\.xref \([^)]*\) VALUES\n(.*?);\n", sql, re.S)
    parsed = w.con.execute(f"SELECT * FROM (VALUES {values}) v").fetchall()
    w.table(
        "hub.xref",
        "master_id VARCHAR, system VARCHAR, system_key VARCHAR, linked_at VARCHAR, "
        "linked_by VARCHAR, match_method VARCHAR, match_score VARCHAR, model_version VARCHAR",
        parsed,
        ("system", "system_key"),
    )
    return w


async def test_the_customer_hub_of_the_saas_demo_is_found():
    w = _demo()
    fed = w.feeding("salesforce.accounts", "servicenow.companies", "stripe.customers")
    for table_id, name in ((1, "Name"),):
        fed.called[table_id] = ((name, "name", None, ()),)
    found = await w.found("hub.xref", fed)
    assert found is not None
    assert found["mapping"]["master"] == "master_id"
    assert found["mapping"]["locations"] == ["system"]
    assert {p["where"][0][1]: [o["table"] for o in p["options"]] for p in found["places"]} == {
        "salesforce": ["salesforce.accounts"],
        "servicenow": ["servicenow.companies"],
        "stripe": ["stripe.customers"],
    }
    # Jira names its customer in words, which is no key of a registered table.
    assert [u["location"] for u in found["preview"]["uncovered"]] == ["jira"]
    assert found["checks"]["agreeing"] < found["checks"]["compared"]  # its two swapped links


# -- what a view gives -----------------------------------------------------------------------------


async def _simple() -> tuple[World, mm.Feeding, str]:
    w = _world()
    w.table(
        "mdm.xref",
        "master_id VARCHAR, src VARCHAR, src_key VARCHAR",
        [(f"M-{i}", "a", str(1007 + i)) for i in _N] + [(f"M-{i}", "b", str(4400 + i)) for i in _N],
    )
    fed = w.feeding(*_ALL)
    found = await w.found("mdm.xref", fed)
    assert found is not None
    return w, fed, found["sql"]


async def test_an_edit_shows_its_own_counts():
    w, fed, sql = await _simple()
    broken = await mm.preview(w, fed, sql.replace("'[\"'", "'[\"9'", 1))
    [line] = [x for x in broken["lines"] if x["found"] == 0]
    assert [(r["reason"], r["rows"]) for r in line["refused"]] == [("unknown_key", 12)]
    assert line["refused"][0]["samples"]
    other = await mm.preview(w, fed, sql.replace("'company'", "'compny'"))
    assert other["other_entities"] == [{"entity": "compny", "rows": 24}]
    assert other["lines"] == []


async def test_sql_a_person_wrote_is_read_as_their_own_query_first():
    w, fed, sql = await _simple()
    w.statements.clear()
    w.by_caller.clear()
    await mm.preview(w, fed, sql)
    assert len(w.by_caller) == 2 and len(w.statements) == 1

    async def refusing(table: str, statement: exp.Query) -> list[tuple]:
        raise gather.TableUnreadable(table, "no approved relationship")

    w.caller_rows = refusing  # type: ignore[method-assign]
    w.statements.clear()
    with pytest.raises(ApiError, match="no approved relationship"):
        await mm.preview(w, fed, sql)
    assert w.statements == []


@pytest.mark.parametrize("sql", ["SELEC 1 FROM", "DELETE FROM mdm.xref", "SELECT 1 AS entity"])
async def test_sql_that_is_no_such_select_is_refused_by_name(sql):
    w, fed, _ = await _simple()
    with pytest.raises(ApiError) as refused:
        await mm.preview(w, fed, sql)
    assert refused.value.code == "discovery.mdm_sql_refused"
