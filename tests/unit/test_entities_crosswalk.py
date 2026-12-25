# Copyright (c) 2026 Kenneth Stott
# Canary: 8270bfd5-b008-42d3-a0c6-54cc9edb27b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.


"""REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE, AND EVERY EXTERNAL MDM IS MAPPED INTO IT;
THE CANONICAL MDM TABLE'S COLUMNS): the entity build reads who is the same as whom from the
canonical MDM crosswalk table alone, exactly, at the crosswalk rung. Here the build runs on DuckDB
through the store seam, its crosswalk a view over an MDM's own table."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import json

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.build import Grounding
from provisa.entities.crosswalk import (
    COLUMNS,
    Crosswalk,
    MappedTable,
    crosswalk_observations,
    named_sets,
    names_row,
    refused_observations,
    resolved,
)
from provisa.entities.crosswalk_store import CrosswalkTable, check_mapping, kind_of
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.plans import EntityPlan, GroundedColumn
from provisa.entities.runner import (
    BrokerStore,
    EngineStore,
    ScanBook,
    obs_table,
    read_crosswalk_refusals,
    refresh_plan,
)
from provisa.entities.served import hub_table, link_table
from tests.helpers import KEYRING, store_ref
from tests.unit.test_entities_runner import FakeRuntime, Signals

PARTY = Entity(name="party")
SPACE = "crosswalk:mdm.mdm_crosswalk"


def _ref(name: str) -> exp.Table:
    return exp.table_(name, db="src", quoted=True)


#: Each source table: its columns by the name SQL serves them, with registered name and type.
TABLES = {
    "customers": MappedTable(
        "salesforce",
        "customers",
        "crm",
        "customers",
        _ref("customers"),
        ("id",),
        (("id", "id", "integer"), ("name", "name", "text"), ("email", "email", "text")),
    ),
    # Served by an alias, with an aliased column.
    "vendors": MappedTable(
        "netsuite",
        "vendors",
        "erp",
        "tbl_vend",
        _ref("tbl_vend"),
        ("country", "vendor_no"),
        (
            ("country", "country", "text"),
            ("vendor_no", "vend_no", "integer"),
            ("name", "name", "text"),
            ("rate", "rate", "number"),
        ),
    ),
    "customer_master": MappedTable(
        "mdm",
        "customer_master",
        "mdm",
        "customer_master",
        _ref("customer_master"),
        ("master_id",),
        (("master_id", "master_id", "text"), ("legal_name", "legal_name", "text")),
    ),
}
VENDORS = MappedTable(**{**TABLES["vendors"].__dict__, "key_columns": ("country", "vend_no")})
TABLES["vendors"] = VENDORS
NAMES = {"customers": "name", "vendors": "name", "customer_master": "legal_name"}


def _grounded(i: int, key: str) -> GroundedColumn:
    t = TABLES[key]
    return GroundedColumn(
        i,
        t.source_id,
        "src",
        Grounding(
            domain_id=t.domain_id,
            table_name=t.table_name,
            table_ref=t.table_ref,
            column_name=NAMES[key],
            role="name",
            key_columns=t.key_columns,
        ),
    )


def _plan(*marked: str, tables=("customers", "vendors"), domains=None) -> EntityPlan:
    mapped = tuple(TABLES[t] for t in tables)
    walks = tuple(
        Crosswalk((domains or {}).get(m, "mdm"), m, _ref(m), COLUMNS, mapped) for m in marked
    )
    return EntityPlan(
        1,
        PARTY,
        [_grounded(i, t) for i, t in enumerate(tables)],
        [],
        crosswalks=walks,
        crosswalked=tuple(
            CrosswalkTable(100 + i, "mdm", "src", w.table_name, d)
            for i, w in enumerate(walks)
            for d in sorted(w.domains)
        ),
    )


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA src")
    c.execute("CREATE TABLE src.customers (id INTEGER, name VARCHAR, email VARCHAR)")
    c.execute(
        "INSERT INTO src.customers VALUES (42, 'Acme Corp', 'a@x.com'), (43, 'Globex', 'g@x.com'), "
        "(44, 'Umbrella', 'g@x.com')"
    )
    c.execute(
        "CREATE TABLE src.tbl_vend (country VARCHAR, vend_no INTEGER, name VARCHAR, "
        "rate DECIMAL(10, 2))"
    )
    c.execute(
        "INSERT INTO src.tbl_vend VALUES ('EU', 7, 'ACME Holdings GmbH', 2.50), "
        "('US', 8, 'Initech', 10.00)"
    )
    for name in ("mdm_crosswalk", "other_crosswalk"):
        c.execute(
            f"CREATE TABLE src.{name} (entity VARCHAR, master_id VARCHAR, source VARCHAR, "
            '"table" VARCHAR, "columns" VARCHAR, "keys" VARCHAR)'
        )
    yield c
    c.close()


def customer(master, key, columns='["id"]'):
    return ("party", master, "salesforce", "customers", columns, key)


def vendor(master, *keys):
    return (
        "party",
        master,
        "netsuite",
        "vendors",
        '["country","vendor_no"]',
        json.dumps(keys, separators=(",", ":")),
    )


def _fill(con, *rows, into="mdm_crosswalk"):
    con.executemany(f"INSERT INTO src.{into} VALUES (?, ?, ?, ?, ?, ?)", list(rows))


class Built:
    def __init__(self, con, plan):
        self.con = con
        self.store = EngineStore(FakeRuntime(con), catalog=None, reason="test")
        self.book = ScanBook()
        self.refresh(plan)

    def refresh(self, plan, at="2026-12-24 10:00:00"):
        asyncio.run(
            refresh_plan(plan, self.store, book=self.book, now=at, signals=Signals(), keys=KEYRING)
        )

    def _links(self, domain):
        return store_ref(self.store, link_table(domain))

    def hub(self, domain, raw_value):
        [(key,)] = self.con.execute(
            f"SELECT DISTINCT hub_key FROM {self._links(domain)} WHERE raw_value = ?", [raw_value]
        ).fetchall()
        return key

    def link(self, domain, raw_value):
        [row] = self.con.execute(
            f"SELECT score, match, rung, rung_key_space FROM {self._links(domain)} "
            "WHERE raw_value = ?",
            [raw_value],
        ).fetchall()
        return row

    def joined(self) -> bool:
        return self.hub("crm", "Acme Corp") == self.hub("erp", "ACME Holdings GmbH")

    def hubs(self):
        return [
            n
            for (n,) in self.con.execute(
                f"SELECT display_name FROM {store_ref(self.store, hub_table('party'))} "
                "WHERE NOT retired ORDER BY 1"
            ).fetchall()
        ]

    def refusals(self, *domains):
        rows = asyncio.run(read_crosswalk_refusals(self.store, "party", list(domains or ("mdm",))))
        return sorted((r["reason"], r["record"], r["master_id"]) for r in rows)


def test_records_sharing_a_master_id_are_one_through_a_view_of_an_mdms_own_table(con):
    # The MDM's crosswalk writes a system code and one text key; the view alone knows that.
    con.execute("CREATE TABLE src.c_party_xref (rowid_object VARCHAR, sys VARCHAR, pkey VARCHAR)")
    con.execute(
        "INSERT INTO src.c_party_xref VALUES ('G1', 'CRM', '42'), ('G1', 'ERP', 'EU|7'), "
        "('G2', 'CRM', '43'), ('G3', 'ERP', 'US|8')"
    )
    con.execute("DROP TABLE src.mdm_crosswalk")
    con.execute(
        """CREATE VIEW src.mdm_crosswalk AS
        SELECT 'party' AS entity, rowid_object AS master_id, 'salesforce' AS source,
               'customers' AS "table", '["id"]' AS "columns", '["' || pkey || '"]' AS "keys"
        FROM src.c_party_xref WHERE sys = 'CRM'
        UNION ALL
        SELECT 'party', rowid_object, 'netsuite', 'vendors', '["country","vendor_no"]',
               '["' || split_part(pkey, '|', 1) || '",' || split_part(pkey, '|', 2) || ']'
        FROM src.c_party_xref WHERE sys = 'ERP'"""
    )
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.joined()
    assert built.link("crm", "Acme Corp") == (1.0, "exact", "locator", SPACE)
    assert built.link("erp", "ACME Holdings GmbH") == (1.0, "exact", "locator", SPACE)
    assert len(built.hubs()) == 4  # one for both Acme records, one each for the others
    assert built.refusals() == []


def test_without_a_crosswalk_the_records_stay_apart(con):
    assert not Built(con, _plan()).joined()


def test_a_key_of_several_columns_is_read_in_the_order_the_row_names_them(con):
    _fill(
        con,
        customer("M-1", "[42]"),
        ("party", "M-1", "netsuite", "vendors", '["vendor_no", "country"]', '[ 7 , "EU" ]'),
    )
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.joined()
    assert built.refusals() == []


@pytest.mark.parametrize("key", ["[42]", '["42"]', '["0042"]', "[42.0]", '[ "42" ]'])
def test_a_number_and_the_same_number_as_text_find_the_same_row(con, key):
    _fill(con, customer("M-1", key), vendor("M-1", "EU", "7"))
    assert Built(con, _plan("mdm_crosswalk")).joined()


@pytest.mark.parametrize("key", ["[2.5]", '["2.50"]', "[2.500]"])
def test_a_decimal_column_is_compared_by_value(con, key):
    _fill(
        con,
        customer("M-1", "[42]"),
        ("party", "M-1", "netsuite", "vendors", '["rate"]', key),
    )
    assert Built(con, _plan("mdm_crosswalk")).joined()


def test_any_columns_that_identify_a_row_serve_not_only_the_tables_key(con):
    _fill(con, customer("M-1", '["a@x.com"]', '["email"]'), vendor("M-1", "EU", 7))
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.joined()
    # The locator is of the row the table's own key locates, byte for byte.
    obs = store_ref(built.store, obs_table("crm"))
    located = con.execute(f"SELECT row_key FROM {obs} WHERE role = 'locator'").fetchall()
    own = con.execute(
        f"SELECT row_key FROM {obs} WHERE role = 'name' AND raw_value = 'Acme Corp'"
    ).fetchall()
    assert located == own


def test_text_with_commas_quotes_and_backslashes_is_read_as_json_reads_it(con):
    names = ['a,b"c\\d', "x]y", "é/ü", ""]
    for i, name in enumerate(names):
        con.execute("INSERT INTO src.tbl_vend VALUES (?, ?, ?, 0)", [name, 100 + i, f"V{i}"])
    _fill(
        con,
        *(
            ("party", f"M-{i}", "netsuite", "vendors", '["country","vendor_no"]', k)
            for i, name in enumerate(names)
            for k in [json.dumps([name, 100 + i], ensure_ascii=False).replace("/", "\\/")]
        ),
    )
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.refusals() == []
    obs = store_ref(built.store, obs_table("erp"))
    assert con.execute(
        f"SELECT raw_value FROM {obs} WHERE role = 'locator' ORDER BY 1"
    ).fetchall() == [(f"M-{i}",) for i in range(len(names))]


def test_columns_that_find_two_rows_link_none_and_are_counted(con):
    _fill(con, customer("M-1", '["g@x.com"]', '["email"]'), vendor("M-1", "US", 8))
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.refusals() == [
        ("several_rows", 'salesforce.customers ["email"] = ["g@x.com"]', "M-1")
    ]
    assert len(built.hubs()) == 5


def test_a_row_written_twice_finds_one_row(con):
    _fill(con, customer("M-1", "[42]"), customer("M-1", "[42]"), customer("M-1", '["42"]'))
    _fill(con, vendor("M-1", "EU", 7))
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.joined()
    assert built.refusals() == []


def test_a_row_that_names_no_table_column_or_key_is_counted_and_links_nothing(con):
    _fill(
        con,
        ("party", "M-1", "salesforce", "leads", '["id"]', "[1]"),
        ("party", "M-2", "legacy", "customers", '["id"]', "[42]"),
        customer("M-3", "[42]", '["ident"]'),
        customer("M-4", "[42]", "id"),
        customer("M-5", "42"),
        customer("M-6", "[42, 43]"),
        customer("M-7", None),
        customer("M-8", "[1000]"),
        customer("M-9", '["abc"]'),
        customer("M-10", "[null]"),
        customer(None, "[42]"),
        # Another entity's rows are its own build's.
        ("product", "P-1", "salesforce", "leads", '["id"]', "[1]"),
    )
    built = Built(con, _plan("mdm_crosswalk"))
    assert built.refusals() == [
        ("bad_keys", 'salesforce.customers ["id"] = ', "M-7"),
        ("bad_keys", 'salesforce.customers ["id"] = 42', "M-5"),
        ("bad_keys", 'salesforce.customers ["id"] = [42, 43]', "M-6"),
        ("no_master_id", 'salesforce.customers ["id"] = [42]', None),
        ("unknown_columns", 'salesforce.customers ["ident"] = [42]', "M-3"),
        ("unknown_columns", "salesforce.customers id = [42]", "M-4"),
        ("unknown_key", 'salesforce.customers ["id"] = ["abc"]', "M-9"),
        ("unknown_key", 'salesforce.customers ["id"] = [1000]', "M-8"),
        ("unknown_key", 'salesforce.customers ["id"] = [null]', "M-10"),
        ("unknown_table", 'legacy.customers ["id"] = [42]', "M-2"),
        ("unknown_table", 'salesforce.leads ["id"] = [1]', "M-1"),
    ]
    # None is a record: no hub row, link or value comes of it.
    assert len(built.hubs()) == 5
    assert con.execute(f"SELECT count(*) FROM {built._links('mdm')}").fetchall() == [(0,)]
    obs = store_ref(built.store, obs_table("crm"))
    assert con.execute(f"SELECT * FROM {obs} WHERE role = 'locator'").fetchall() == []


def test_a_crosswalk_row_for_each_master_record_carries_the_masters_names(con):
    # The master's own row is a record like any other: a crosswalk row naming it with its own
    # master id ties its name to the records it stands for, though no name of theirs matches.
    con.execute("CREATE TABLE src.customer_master (master_id VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO src.customer_master VALUES ('M-1', 'Coyote Supply')")
    tables = ("customers", "vendors", "customer_master")
    _fill(con, customer("M-1", "[42]"), vendor("M-1", "EU", 7))
    plan = _plan("mdm_crosswalk", tables=tables)
    without = Built(con, plan)
    assert without.joined()
    assert without.hub("mdm", "Coyote Supply") != without.hub("crm", "Acme Corp")
    _fill(con, ("party", "M-1", "mdm", "customer_master", '["master_id"]', '["M-1"]'))
    without.refresh(plan, "2026-12-24 11:00:00")
    assert without.joined()
    assert without.hub("mdm", "Coyote Supply") == without.hub("crm", "Acme Corp")
    assert without.link("mdm", "Coyote Supply")[2] == "locator"


def test_two_mdms_that_agree_are_both_applied_whatever_ids_they_use(con):
    _fill(con, customer("M-1", "[42]"), vendor("M-1", "EU", 7))
    _fill(con, customer("X-9", "[42]"), vendor("X-9", "EU", 7), into="other_crosswalk")
    built = Built(con, _plan("mdm_crosswalk", "other_crosswalk"))
    assert built.joined()
    assert built.refusals() == []


def test_an_mdm_that_knows_only_one_of_the_records_does_not_disagree(con):
    _fill(con, customer("M-1", "[42]"), vendor("M-1", "EU", 7))
    _fill(con, customer("X-1", "[42]"), into="other_crosswalk")
    built = Built(con, _plan("mdm_crosswalk", "other_crosswalk"))
    assert built.joined()
    assert built.refusals() == []


def test_two_mdms_that_disagree_about_a_record_are_shown_and_neither_is_applied_to_it(con):
    _fill(con, customer("M-1", "[42]"), vendor("M-1", "EU", 7))
    _fill(con, customer("M-2", "[43]"), vendor("M-2", "US", 8))  # no disagreement here
    _fill(con, customer("X-1", "[42]"), vendor("X-2", "EU", 7), into="other_crosswalk")
    plan = _plan("mdm_crosswalk", "other_crosswalk", domains={"other_crosswalk": "crm"})
    built = Built(con, plan)
    assert not built.joined()
    assert built.hub("crm", "Globex") == built.hub("erp", "Initech")
    first = 'netsuite.vendors ["country","vendor_no"] = ["EU",7]'
    second = 'salesforce.customers ["id"] = [42]'
    assert built.refusals("mdm") == [
        ("mdms_disagree", first, "M-1"),
        ("mdms_disagree", second, "M-1"),
    ]
    assert built.refusals("crm") == [
        ("mdms_disagree", first, "X-2"),
        ("mdms_disagree", second, "X-1"),
    ]
    # A second refresh says it once, and one after they agree says nothing.
    built.refresh(plan, "2026-12-24 11:00:00")
    assert len(built.refusals("mdm", "crm")) == 4
    con.execute("UPDATE src.other_crosswalk SET master_id = 'X-1'")
    built.refresh(plan, "2026-12-24 12:00:00")
    assert built.joined()
    assert built.refusals("mdm", "crm") == []


def test_an_embedded_store_reads_the_crosswalk_on_the_engine(con, tmp_path):
    from provisa.federation.materialize_broker import get_broker

    _fill(con, customer("M-1", "[42]"), vendor("M-1", "EU", 7), customer("M-2", "[9]"))
    _fill(con, customer("X-1", "[42]"), vendor("X-2", "EU", 7), into="other_crosswalk")
    broker = get_broker(str(tmp_path / "store.duckdb"))
    store = BrokerStore(FakeRuntime(con), broker, reason="test")
    asyncio.run(
        refresh_plan(
            _plan("mdm_crosswalk", "other_crosswalk"),
            store,
            book=ScanBook(),
            now="2026-12-24 10:00:00",
            signals=Signals(),
            keys=KEYRING,
        )
    )
    found = asyncio.run(read_crosswalk_refusals(store, "party", ["mdm"]))
    assert sorted((r["reason"], r["table_name"], r["master_id"]) for r in found) == [
        ("mdms_disagree", "mdm_crosswalk", "M-1"),
        ("mdms_disagree", "mdm_crosswalk", "M-1"),
        ("mdms_disagree", "other_crosswalk", "X-1"),
        ("mdms_disagree", "other_crosswalk", "X-2"),
        ("unknown_key", "mdm_crosswalk", "M-2"),
    ]


@pytest.mark.parametrize("dialect", ["postgres", "trino", "clickhouse", "databricks"])
def test_the_crosswalk_statements_are_written_for_each_engine_a_build_runs_on(dialect):
    from provisa.transpiler.transpile import transpile, transpile_to_trino

    [walk] = _plan("mdm_crosswalk").crosswalks
    read = resolved(
        walk,
        [
            ("salesforce", "customers", '["id"]'),
            ("netsuite", "vendors", '["country","rate"]'),
            ("x", "y", None),
        ],
    )
    for statement in (
        named_sets(PARTY, walk),
        *crosswalk_observations(PARTY, [read], "crm"),
        *crosswalk_observations(PARTY, [read], "erp"),
        *refused_observations(PARTY, [read], "mdm"),
    ):
        written = (
            transpile_to_trino(statement, generated=False)
            if dialect == "trino"
            else transpile(statement, dialect, generated=False)
        )
        assert "mdm_crosswalk" in written


# -- the shape -------------------------------------------------------------------------------------


def _served(*names):
    return [(n, None, False) for n in names]


def test_the_shape_is_the_canonical_tables_columns_by_the_names_sql_serves(con):
    renamed = [("ent", "entity", False), *_served(*COLUMNS[1:]), ("extra", None, False)]
    assert check_mapping("mdm.x", renamed) == ("ent", *COLUMNS[1:])


def test_a_missing_column_is_named():
    with pytest.raises(EntityRefused) as refused:
        check_mapping("mdm.x", _served("entity", "master_id", "source", "table", "key"))
    assert refused.value.code == "entity.mdm_mapping_missing_column"
    assert refused.value.params["missing"] == "columns, keys"
    assert "mdm.x cannot be an MDM mapping: it has no column columns, keys" in str(refused.value)


def test_a_table_that_needs_a_parameter_is_no_mapping():
    with pytest.raises(EntityRefused) as refused:
        check_mapping("mdm.x", [*_served(*COLUMNS), ("region", None, True)])
    assert refused.value.code == "entity.mdm_mapping_parameterized"


@pytest.mark.parametrize(
    ("data_type", "kind"),
    [
        ("integer", "integer"),
        ("bigint", "integer"),
        ("numeric(10,2)", "number"),
        ("double precision", "number"),
        ("varchar", "text"),
        ("uuid", "uuid"),
        ("boolean", "boolean"),
        ("timestamp", "timestamp"),
        ("date", "text"),
        (None, "text"),
    ],
)
def test_a_value_is_compared_as_its_columns_type(data_type, kind):
    assert kind_of(data_type) == kind


@pytest.mark.parametrize(
    ("keys", "held", "same"),
    [
        ('["US",88]', [("text", "US"), ("integer", "88")], True),
        ('["US","088"]', [("text", "US"), ("integer", "88")], True),
        ("[88.0]", [("integer", "88")], True),
        ("[2.5]", [("number", "2.50")], True),
        ("[true]", [("boolean", "True")], True),
        ('["2026-01-02T03:04:05"]', [("timestamp", "2026-01-02 03:04:05")], True),
        ("[88]", [("integer", "89")], False),
        ("[88]", [("integer", "88"), ("text", "US")], False),
        ("[null]", [("text", None)], False),
        ("[null]", [("text", "null")], False),
        ("88", [("integer", "88")], False),
        ("nonsense", [("integer", "88")], False),
        (None, [("integer", "88")], False),
    ],
)
def test_one_row_already_read_is_compared_as_the_build_compares_it(keys, held, same):
    # REQ-2450: the record view shows the crosswalk row that matched a source row.
    assert names_row(keys, held) is same
