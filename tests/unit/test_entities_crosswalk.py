# Copyright (c) 2026 Kenneth Stott
# Canary: 8270bfd5-b008-42d3-a0c6-54cc9edb27b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.


"""REQ-2281 (amended 2026-12-05, CROSS-REFERENCE ADAPTER AND ALIAS BACKPORT; amended 2026-12-20,
THE MDM ADAPTER IS BACK IN SCOPE): a cross-reference table an MDM hub publishes, declared by a
steward, links every mapped source row exactly at the crosswalk rung, by the golden id; each row it
cannot map or decode is refused by name. Here the plan runs on DuckDB over an Informatica-style
XREF (ROWID_SYSTEM, PKEY_SRC_OBJECT as text, ROWID_OBJECT) with one integer key cast and one
composite key decoded by a separator."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.build import (
    MAX_ROUNDS,
    BuildTargets,
    Grounding,
    Resolution,
    observation_select,
    observation_store_statements,
    transpiled,
)
from provisa.entities.crosswalk import REFUSED_ROLE, Crosswalk, CrosswalkMapping
from provisa.entities.model import Entity
from tests.helpers import finishing

TARGETS = BuildTargets(
    obs_ref=lambda domain: exp.table_(f"obs_{domain}", quoted=True),
    veto_ref=lambda domain: exp.table_(f"vetoes_{domain}", quoted=True),
    aliases_ref=lambda domain: exp.table_(f"aliases_{domain}", quoted=True),
    hub_table=lambda entity: exp.table_(f"hub_{entity}", quoted=True),
    link_table=lambda domain: exp.table_(f"links_{domain}", quoted=True),
    stage_table=lambda name: exp.table_(f"stage_{name}", quoted=True),
    values_table=lambda entity: exp.table_(f"values_{entity}", quoted=True),
    weights_table=lambda domain: exp.table_(f"weights_{domain}", quoted=True),
    blocks_table=lambda domain: exp.table_(f"blocks_{domain}", quoted=True),
)
PARTY = Entity(name="party")
SPACE = "crosswalk:c_party_xref.rowid_object"


def _t(name: str) -> exp.Table:
    return exp.table_(name, quoted=True)


CUSTOMERS = Grounding(
    domain_id="crm",
    table_name="customers",
    table_ref=_t("customers"),
    column_name="name",
    role="name",
    key_columns=("id",),
)
SUPPLIERS = Grounding(
    domain_id="erp",
    table_name="suppliers",
    table_ref=_t("suppliers"),
    column_name="label",
    role="name",
    key_columns=("num", "region"),
)


def _xref(*, source_table_column: str | None = None, crm_table: str | None = None) -> Crosswalk:
    return Crosswalk(
        domain_id="mdm",
        table_name="c_party_xref",
        table_ref=_t("c_party_xref"),
        golden_column="rowid_object",
        system_column="rowid_system",
        key_column="pkey_src_object",
        source_table_column=source_table_column,
        mappings=(
            # Informatica's PKEY_SRC_OBJECT is text: the CRM's integer key is a cast.
            CrosswalkMapping(
                system="CRM",
                source_table=crm_table,
                domain_id="crm",
                table_name="customers",
                table_ref=_t("customers"),
                columns=(("id", "integer"),),
            ),
            # The ERP's composite key is its region, then its number, joined by a bar.
            CrosswalkMapping(
                system="ERP",
                source_table=None if crm_table is None else "SUPPLIER",
                domain_id="erp",
                table_name="suppliers",
                table_ref=_t("suppliers"),
                columns=(("region", "text"), ("num", "integer")),
                separator="|",
            ),
        ),
    )


XREF_ROWS = [
    ("G1", "CRM", "42"),
    ("G1", "ERP", "EU|7"),
    ("G2", "CRM", "0043"),
    ("G3", "ERP", "US|8"),
    # Refused, each by name.
    ("G4", "LEGACY", "99"),
    ("G5", "CRM", "abc"),
    ("G6", "ERP", "EU"),
    ("G7", "ERP", "EU|7|x"),
    ("G8", "CRM", "1000"),
    (None, "CRM", "42"),
]


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE customers (id INTEGER, name VARCHAR)")
    c.execute("INSERT INTO customers VALUES (42, 'Acme Corp'), (43, 'Globex')")
    c.execute("CREATE TABLE suppliers (region VARCHAR, num INTEGER, label VARCHAR)")
    c.execute("INSERT INTO suppliers VALUES ('EU', 7, 'ACME Holdings GmbH'), ('US', 8, 'Initech')")
    c.execute(
        "CREATE TABLE c_party_xref (rowid_object VARCHAR, rowid_system VARCHAR, "
        "pkey_src_object VARCHAR)"
    )
    c.executemany("INSERT INTO c_party_xref VALUES (?, ?, ?)", XREF_ROWS)
    yield c
    c.close()


def _run(con, statements):
    for sql in transpiled(statements, "duckdb"):
        con.execute(sql)


def _refresh(con, groundings=(CUSTOMERS, SUPPLIERS), crosswalks=None):
    walks = [_xref()] if crosswalks is None else list(crosswalks)
    listed = list(groundings)
    feeding = sorted({g.domain_id for g in listed} | {w.domain_id for w in walks})
    for d in feeding:
        _run(
            con,
            observation_store_statements(
                PARTY,
                _t(f"obs_{d}"),
                observation_select(PARTY, listed, d, (), walks),
            ),
        )
    resolution = Resolution(PARTY, listed, [], TARGETS, feeding, now="2026-12-20 10:00:00")
    statements = resolution.setup()
    while statements is not None:
        _run(con, statements)
        for _ in range(MAX_ROUNDS):
            _run(con, resolution.step())
            [(moved,)] = con.execute(transpiled([resolution.changed()], "duckdb")[0]).fetchall()
            _run(con, resolution.advance())
            if moved == 0:
                break
        else:
            raise resolution.not_converged()
        statements = resolution.next_stage()
    _run(con, finishing(resolution))


def _hub_of(con, domain, raw_value):
    [(key,)] = con.execute(
        f'SELECT DISTINCT hub_key FROM "links_{domain}" WHERE raw_value = ?', [raw_value]
    ).fetchall()
    return key


def _link(con, domain, raw_value):
    [row] = con.execute(
        f'SELECT score, match, rung, rung_key_space FROM "links_{domain}" WHERE raw_value = ?',
        [raw_value],
    ).fetchall()
    return row


def test_rows_sharing_a_golden_id_link_exactly_at_the_crosswalk_rung(con):
    _refresh(con)
    # Acme Corp (CRM 42) and ACME Holdings GmbH (ERP EU|7) share golden id G1: one hub row,
    # although their names never match.
    assert _hub_of(con, "crm", "Acme Corp") == _hub_of(con, "erp", "ACME Holdings GmbH")
    assert _link(con, "crm", "Acme Corp") == (1.0, "exact", "locator", SPACE)
    assert _link(con, "erp", "ACME Holdings GmbH") == (1.0, "exact", "locator", SPACE)
    # Each other golden id is its own hub row.
    keys = {
        _hub_of(con, "crm", "Acme Corp"),
        _hub_of(con, "crm", "Globex"),
        _hub_of(con, "erp", "Initech"),
    }
    assert len(keys) == 3
    [(hubs,)] = con.execute('SELECT count(*) FROM "hub_party"').fetchall()
    assert hubs == 3


def test_a_decoded_key_locates_exactly_the_row_the_tables_own_observations_locate(con):
    # PKEY_SRC_OBJECT '0043' is cast to the integer key 43: the crosswalk's row locator carries
    # the row key customers' own name observation carries, byte for byte.
    _refresh(con)
    own = dict(
        con.execute("SELECT raw_value, row_key FROM \"obs_crm\" WHERE role = 'name'").fetchall()
    )
    located = dict(
        con.execute(
            "SELECT raw_value, row_key FROM \"obs_crm\" WHERE role = 'locator' AND key_space = ?",
            [SPACE],
        ).fetchall()
    )
    assert located == {"G1": own["Acme Corp"], "G2": own["Globex"]}
    composite = con.execute(
        "SELECT o.row_key FROM \"obs_erp\" o WHERE role = 'locator' AND raw_value = 'G1'"
    ).fetchall()
    named = con.execute(
        "SELECT row_key FROM \"obs_erp\" WHERE role = 'name' AND raw_value = 'ACME Holdings GmbH'"
    ).fetchall()
    assert composite == named


def _refusals(con):
    return sorted(
        con.execute(
            'SELECT key_space, norm_value, raw_value, canonical FROM "obs_mdm" WHERE role = ?',
            [REFUSED_ROLE],
        ).fetchall(),
        key=lambda r: (r[0], r[3] or ""),
    )


def test_rows_unmapped_undecodable_or_without_a_row_are_refused_by_name(con):
    _refresh(con)
    assert _refusals(con) == [
        ("no_golden_id", "CRM", "42", None),
        ("no_source_row", "CRM", "1000", "G8"),
        ("undecodable_key", "CRM", "abc", "G5"),
        ("undecodable_key", "ERP", "EU", "G6"),
        ("undecodable_key", "ERP", "EU|7|x", "G7"),
        ("unmapped_system", "LEGACY", "99", "G4"),
    ]
    # A refused row is no row of the entity: no hub row, link or value comes of it.
    [(hubs,)] = con.execute('SELECT count(*) FROM "hub_party"').fetchall()
    assert hubs == 3
    assert con.execute('SELECT count(*) FROM "links_mdm"').fetchall() == [(0,)]


def test_a_source_table_column_maps_by_system_and_table(con):
    con.execute("ALTER TABLE c_party_xref ADD COLUMN src_table VARCHAR")
    con.execute("UPDATE c_party_xref SET src_table = 'CUSTOMER' WHERE rowid_system = 'CRM'")
    con.execute("UPDATE c_party_xref SET src_table = 'SUPPLIER' WHERE rowid_system = 'ERP'")
    # A CRM row of another of its tables is no customer's: unmapped.
    con.execute("UPDATE c_party_xref SET src_table = 'LEAD' WHERE rowid_object = 'G2'")
    _refresh(con, crosswalks=[_xref(source_table_column="src_table", crm_table="CUSTOMER")])
    assert _hub_of(con, "crm", "Acme Corp") == _hub_of(con, "erp", "ACME Holdings GmbH")
    assert ("unmapped_system", "CRM", "0043", "G2") in _refusals(con)


def test_without_the_crosswalk_the_rows_stay_apart(con):
    _refresh(con, crosswalks=[])
    assert _hub_of(con, "crm", "Acme Corp") != _hub_of(con, "erp", "ACME Holdings GmbH")
