# Copyright (c) 2026 Kenneth Stott
# Canary: 1a14bada-06d9-4280-a304-1baf9c5d3246
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 HUB AND LINKS: one plan of ordinary SQL statements builds and refreshes each domain's
link table and each entity's hub on the serving engine. Here the plan runs on DuckDB: the hub
holds one row per resolved entity with a key that stays stable across refreshes, a retired entity
is never deleted, exact matches score 1, exclusions and negative aliases survive every refresh,
and a table whose tagged column is unique is the preferred source of the hub's values."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest

from provisa.entities.build import (
    BuildTargets,
    Exclusion,
    SourceColumn,
    hub_key_sql,
    refresh_statements,
)
from provisa.entities.model import Entity

PARTY = Entity(name="party", rules=("trim", "lowercase"))
TARGETS = BuildTargets(
    hub_ref=lambda entity: f'"hub_{entity}"',
    link_ref=lambda domain: f'"links_{domain}"',
    stage_ref=lambda entity: f'"stage_{entity}"',
)
CRM = SourceColumn(
    domain_id="crm", table_name="customers", table_ref='"customers"', column_name="email"
)
BILLING = SourceColumn(
    domain_id="billing", table_name="accounts", table_ref='"accounts"', column_name="email"
)


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE customers (id INTEGER, email VARCHAR)")
    c.execute("INSERT INTO customers VALUES (1, 'Bob@X.com')")
    c.execute("CREATE TABLE accounts (id INTEGER, email VARCHAR)")
    c.execute("INSERT INTO accounts VALUES (10, 'bob@x.com'), (11, 'bob@x.com')")
    yield c
    c.close()


def _refresh(con, *, at: str, sources=(CRM, BILLING), exclusions=(), entity=PARTY, domains=None):
    for sql in refresh_statements(
        entity,
        list(sources),
        list(exclusions),
        TARGETS,
        now=at,
        domains=domains,
        dialect="duckdb",
    ):
        con.execute(sql)


def _hub(con):
    return con.execute(
        "SELECT hub_key, canonical_value, display_value, first_seen, last_seen, retired "
        'FROM "hub_party" ORDER BY canonical_value'
    ).fetchall()


def _links(con, domain):
    return con.execute(
        f'SELECT source_table, source_column, raw_value, hub_key, score FROM "links_{domain}" '
        "ORDER BY raw_value"
    ).fetchall()


def test_two_domains_resolve_to_one_hub_row_with_exact_scores_of_one(con):
    _refresh(con, at="2026-11-30 10:00:00")
    hub = _hub(con)
    assert len(hub) == 1
    key, canonical, _display, _first, _last, retired = hub[0]
    assert canonical == "bob@x.com"
    assert retired is False
    assert _links(con, "crm") == [("customers", "email", "Bob@X.com", key, 1.0)]
    assert _links(con, "billing") == [("accounts", "email", "bob@x.com", key, 1.0)]


def test_the_key_is_the_same_on_every_engine_and_every_refresh(con):
    _refresh(con, at="2026-11-30 10:00:00")
    first = _hub(con)[0][0]
    _refresh(con, at="2026-11-30 11:00:00")
    assert _hub(con)[0][0] == first
    # The key is the entity and the normalized value hashed, nothing the engine minted.
    expected = con.execute(
        f"SELECT {hub_key_sql('party', chr(39) + 'bob@x.com' + chr(39), dialect='duckdb')}"
    ).fetchone()
    assert expected is not None and expected[0] == first


def test_a_query_reaches_both_sources_through_the_hub(con):
    _refresh(con, at="2026-11-30 10:00:00")
    rows = con.execute(
        """
        SELECT c.id, a.id
        FROM customers c
        JOIN links_crm lc ON lc.source_table = 'customers' AND lc.source_column = 'email'
             AND lc.raw_value = c.email
        JOIN hub_party h ON h.hub_key = lc.hub_key
        JOIN links_billing lb ON lb.hub_key = h.hub_key AND lb.source_table = 'accounts'
        JOIN accounts a ON a.email = lb.raw_value
        ORDER BY a.id
        """
    ).fetchall()
    assert rows == [(1, 10), (1, 11)]


def test_a_disappeared_entity_is_retired_never_deleted_and_returns_unretired(con):
    _refresh(con, at="2026-11-30 10:00:00")
    key = _hub(con)[0][0]
    con.execute("DELETE FROM customers")
    con.execute("DELETE FROM accounts")
    _refresh(con, at="2026-11-30 11:00:00")
    hub = _hub(con)
    assert [(h[0], h[5]) for h in hub] == [(key, True)]
    assert str(hub[0][3]).startswith("2026-11-30 10:00")  # first seen kept
    assert str(hub[0][4]).startswith("2026-11-30 10:00")  # last seen: when it was last present
    con.execute("INSERT INTO customers VALUES (2, ' BOB@x.com')")
    _refresh(con, at="2026-11-30 12:00:00")
    hub = _hub(con)
    assert [(h[0], h[5]) for h in hub] == [(key, False)]
    assert str(hub[0][3]).startswith("2026-11-30 10:00")
    assert str(hub[0][4]).startswith("2026-11-30 12:00")


def test_an_excluded_link_is_gone_after_refresh_and_never_recreated(con):
    _refresh(con, at="2026-11-30 10:00:00")
    key = _hub(con)[0][0]
    excluded = Exclusion(
        hub_key=key,
        domain_id="billing",
        table_name="accounts",
        column_name="email",
        raw_value="bob@x.com",
    )
    _refresh(con, at="2026-11-30 11:00:00", exclusions=[excluded])
    assert _links(con, "billing") == []
    assert len(_links(con, "crm")) == 1
    _refresh(con, at="2026-11-30 12:00:00", exclusions=[excluded])
    assert _links(con, "billing") == []


def test_an_excluded_hub_entity_keeps_its_row_marked_and_loses_every_link(con):
    _refresh(con, at="2026-11-30 10:00:00")
    key = _hub(con)[0][0]
    _refresh(con, at="2026-11-30 11:00:00", exclusions=[Exclusion(hub_key=key)])
    assert _links(con, "crm") == [] and _links(con, "billing") == []
    row = con.execute('SELECT hub_key, excluded FROM "hub_party"').fetchall()
    assert row == [(key, True)]


def test_a_negative_alias_never_matches(con):
    entity = Entity(
        name="party", rules=("trim", "lowercase"), negative_aliases=frozenset({"bob@x.com"})
    )
    _refresh(con, at="2026-11-30 10:00:00", entity=entity)
    assert _hub(con) == []
    assert _links(con, "crm") == [] and _links(con, "billing") == []


def test_an_alias_matches_as_its_canonical_value(con):
    con.execute("INSERT INTO customers VALUES (3, 'robert@x.com')")
    entity = Entity(
        name="party", rules=("trim", "lowercase"), aliases={"robert@x.com": "bob@x.com"}
    )
    _refresh(con, at="2026-11-30 10:00:00", entity=entity)
    hub = _hub(con)
    assert len(hub) == 1
    assert {r[3] for r in _links(con, "crm")} == {hub[0][0]}


def test_a_table_whose_tagged_column_is_unique_is_the_preferred_source(con):
    # customers.email is unique (one row per value); accounts.email is not. The hub's display
    # value is the record's spelling.
    _refresh(con, at="2026-11-30 10:00:00")
    assert _hub(con)[0][2] == "Bob@X.com"


def test_most_complete_survivorship_picks_the_longest_spelling(con):
    con.execute("INSERT INTO accounts VALUES (12, '  bob@x.com  ')")
    entity = Entity(name="party", rules=("trim", "lowercase"), survivorship="most_complete")
    _refresh(con, at="2026-11-30 10:00:00", entity=entity)
    assert _hub(con)[0][2] == "  bob@x.com  "


def test_only_the_changed_domains_links_are_rebuilt(con):
    _refresh(con, at="2026-11-30 10:00:00")
    con.execute("INSERT INTO accounts VALUES (13, 'carol@x.com')")
    con.execute("INSERT INTO customers VALUES (4, 'dave@x.com')")
    _refresh(con, at="2026-11-30 11:00:00", domains={"billing"})
    assert {r[2] for r in _links(con, "billing")} == {"bob@x.com", "carol@x.com"}
    assert {r[2] for r in _links(con, "crm")} == {"Bob@X.com"}
    assert {h[1] for h in _hub(con)} == {"bob@x.com", "carol@x.com"}


def test_a_domains_links_of_other_entities_are_kept(con):
    other = Entity(name="contact", rules=("lowercase",))
    _refresh(con, at="2026-11-30 10:00:00")
    _refresh(con, at="2026-11-30 10:00:00", entity=other, sources=[CRM])
    _refresh(con, at="2026-11-30 11:00:00")
    entities = {r[0] for r in con.execute('SELECT entity FROM "links_crm"').fetchall()}
    assert entities == {"party", "contact"}


def test_a_column_adds_formatting_rules(con):
    con.execute("INSERT INTO customers VALUES (5, 'bob.x@x.com')")
    stripped = SourceColumn(
        domain_id="crm",
        table_name="customers",
        table_ref='"customers"',
        column_name="email",
        column_rules=("strip_punctuation",),
    )
    _refresh(con, at="2026-11-30 10:00:00", sources=[stripped])
    assert {h[1] for h in _hub(con)} == {"bobxcom", "bobxxcom"}


def test_every_statement_reaches_trino_through_provisas_transpiler():
    # REQ-2281: the plan is written once in PostgreSQL form; Trino's regexp_replace takes no 'g'.
    entity = Entity(name="party", rules=("collapse_whitespace", "lowercase"))
    sql = refresh_statements(entity, [CRM], [], TARGETS, now="2026-11-30 10:00:00", dialect="trino")
    assert all("'g'" not in s for s in sql)
    assert any("REGEXP_REPLACE" in s.upper() for s in sql)


def test_most_recent_survivorship_picks_the_spelling_seen_last_where_sources_date_their_rows(con):
    # REQ-2281 (amended 2026-11-30): built when a source declares the column that dates its rows.
    con.execute("ALTER TABLE customers ADD COLUMN updated_at TIMESTAMP")
    con.execute("UPDATE customers SET updated_at = TIMESTAMP '2026-01-01 00:00:00'")
    con.execute("ALTER TABLE accounts ADD COLUMN updated_at TIMESTAMP")
    con.execute("UPDATE accounts SET updated_at = TIMESTAMP '2026-06-01 00:00:00'")
    dated = [
        SourceColumn(
            domain_id=s.domain_id,
            table_name=s.table_name,
            table_ref=s.table_ref,
            column_name=s.column_name,
            dating_column="updated_at",
        )
        for s in (CRM, BILLING)
    ]
    entity = Entity(name="party", rules=("trim", "lowercase"), survivorship="most_recent")
    _refresh(con, at="2026-11-30 10:00:00", entity=entity, sources=dated)
    # accounts dated its bob@x.com later than customers its Bob@X.com.
    assert _hub(con)[0][2] == "bob@x.com"
    con.execute("UPDATE customers SET updated_at = TIMESTAMP '2026-09-01 00:00:00'")
    _refresh(con, at="2026-11-30 11:00:00", entity=entity, sources=dated)
    assert _hub(con)[0][2] == "Bob@X.com"


def test_most_recent_ranks_an_undated_source_after_every_dated_one(con):
    con.execute("ALTER TABLE accounts ADD COLUMN updated_at TIMESTAMP")
    con.execute("UPDATE accounts SET updated_at = TIMESTAMP '2020-01-01 00:00:00'")
    billing = SourceColumn(
        domain_id="billing",
        table_name="accounts",
        table_ref='"accounts"',
        column_name="email",
        dating_column="updated_at",
    )
    entity = Entity(name="party", rules=("trim", "lowercase"), survivorship="most_recent")
    _refresh(con, at="2026-11-30 10:00:00", entity=entity, sources=[CRM, billing])
    assert _hub(con)[0][2] == "bob@x.com"


def _fuzzy_refresh(con, entity, exclusions=()):
    from provisa.entities.build import candidate_statements

    _refresh(con, at="2026-11-30 10:00:00", entity=entity, exclusions=exclusions)
    for domain in ("crm", "billing"):
        for sql in candidate_statements(entity, list(exclusions), TARGETS, domain):
            con.execute(sql)


def test_a_similar_value_is_a_scored_candidate_never_merged(con):
    # REQ-2281 MATCHING: fuzzy matching never merges; each candidate link carries its score.
    con.execute("INSERT INTO accounts VALUES (12, 'bob@x.co')")
    entity = Entity(name="party", rules=("trim", "lowercase"), fuzzy_threshold=0.8)
    _fuzzy_refresh(con, entity)
    hub = {h[1]: h[0] for h in _hub(con)}
    # Two hub rows: the similar value is its own entity.
    assert set(hub) == {"bob@x.com", "bob@x.co"}
    links = con.execute(
        "SELECT raw_value, hub_key, score FROM links_billing ORDER BY raw_value, score DESC"
    ).fetchall()
    exact = [(raw, key) for raw, key, score in links if score == 1.0]
    assert exact == [("bob@x.co", hub["bob@x.co"]), ("bob@x.com", hub["bob@x.com"])]
    candidates = [(raw, key, round(score, 3)) for raw, key, score in links if score < 1.0]
    assert ("bob@x.co", hub["bob@x.com"], round(1 - 1 / 9, 3)) in candidates
    assert ("bob@x.com", hub["bob@x.co"], round(1 - 1 / 9, 3)) in candidates


def test_a_candidate_below_the_threshold_is_not_written(con):
    con.execute("INSERT INTO accounts VALUES (12, 'carol@y.org')")
    entity = Entity(name="party", rules=("trim", "lowercase"), fuzzy_threshold=0.8)
    _fuzzy_refresh(con, entity)
    assert con.execute("SELECT COUNT(*) FROM links_billing WHERE score < 1").fetchone() == (0,)


def test_candidates_never_change_the_hub(con):
    con.execute("INSERT INTO accounts VALUES (12, 'bob@x.co')")
    entity = Entity(name="party", rules=("trim", "lowercase"), fuzzy_threshold=0.8)
    _fuzzy_refresh(con, entity)
    before = _hub(con)
    _refresh(con, at="2026-11-30 10:00:00", entity=entity)
    assert [(h[0], h[1], h[2]) for h in _hub(con)] == [(h[0], h[1], h[2]) for h in before]


def test_an_excluded_candidate_is_never_recreated(con):
    con.execute("INSERT INTO accounts VALUES (12, 'bob@x.co')")
    entity = Entity(name="party", rules=("trim", "lowercase"), fuzzy_threshold=0.8)
    _fuzzy_refresh(con, entity)
    hub = {h[1]: h[0] for h in _hub(con)}
    wrong = Exclusion(hub["bob@x.com"], "billing", "accounts", "email", "bob@x.co")
    _fuzzy_refresh(con, entity, exclusions=[wrong])
    rows = con.execute("SELECT hub_key FROM links_billing WHERE raw_value = 'bob@x.co'").fetchall()
    assert rows == [(hub["bob@x.co"],)]


def test_no_threshold_writes_no_candidates(con):
    con.execute("INSERT INTO accounts VALUES (12, 'bob@x.co')")
    _fuzzy_refresh(con, PARTY)
    assert con.execute("SELECT COUNT(*) FROM links_billing WHERE score < 1").fetchone() == (0,)
