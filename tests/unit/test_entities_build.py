# Copyright (c) 2026 Kenneth Stott
# Canary: 1a14bada-06d9-4280-a304-1baf9c5d3246
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.


"""REQ-2281 HUB AND LINKS (amended 2026-12-01): an entity's sources are its term's groundings,
each with a role, and one plan of ordinary SQL statements resolves them into each domain's link
table, the entity's hub and its values. Here the plan runs on DuckDB: identifiers match exactly
across sources, equal normalized names resolve to one hub row at a lower score, a surrogate only
locates a row in its key space (a crosswalk ties two key spaces' rows together), attributes
survive by their own rule after the canonical sources, a closed entity mints hub rows from its
canonical sources alone and lists the rest as unmatched, the key stays stable across refreshes, a
retired hub row is never deleted, and exclusions and negative aliases survive every refresh."""

# Requirements: REQ-2281, REQ-2282, REQ-2373, REQ-2374, REQ-2375

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.blocking import effective_keys, parse_key, phonetic_expr, validate_keys
from provisa.entities.build import (
    FOUND_SOURCE,
    AliasList,
    STEWARDS_ALIAS,
    BuildTargets,
    Exclusion,
    Grounding,
    Resolution,
    broader_statements,
    observation_select,
    observation_store_statements,
    transpiled,
    vocabulary_aliases,
)
from provisa.entities.crosswalk import named_sets, resolved
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.sql_tree import lit, query
from provisa.entities.weights import DECLARED_M, NameWeight, explain
from tests.helpers import KEYRING, finishing, hub_key_of, resolve_in_duckdb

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
    held_table=lambda domain: exp.table_(f"held_{domain}", quoted=True),
    hub_keys_table=lambda entity: exp.table_(f"hub_keys_{entity}", quoted=True),
    row_keys_table=lambda entity: exp.table_(f"row_keys_{entity}", quoted=True),
)
PARTY = Entity(name="party")


#: Each test table's key, declared or inferred: what locates its rows (REQ-2281 amended
#: 2026-12-02).
KEYS: dict[str, tuple[str, ...]] = {
    "accounts": ("id",),
    "clients": ("cname",),
    "companies": ("id",),
    "contacts": ("id",),
    "crm": ("cname",),
    "customers": ("id",),
    "filings": ("filer", "lei"),
    "gleif": ("lei",),
    "lei_records": ("id",),
    "notes": ("id",),
    "orders": ("order_id",),
    "people": ("email",),
    "persons": ("id",),
    "registry": ("lei",),
    "returns": ("rid",),
    "staff": ("email",),
    "suppliers": ("id",),
    "t": ("c",),
    "u": ("c",),
    "vendors": ("vname",),
    "wikidata": ("qid",),
    "xwalk": ("crm_id",),
}


def _g(domain, table, column, role, key_space=None, **kw) -> Grounding:
    return Grounding(
        domain_id=domain,
        table_name=table,
        table_ref=exp.table_(table, quoted=True),
        column_name=column,
        role=role,
        key_space=key_space,
        key_columns=kw.pop("key_columns", KEYS[table]),
        **kw,
    )


CRM_EMAIL = _g("crm", "customers", "email", "identifier", "email_address")
BILLING_EMAIL = _g("billing", "accounts", "email", "identifier", "email_address")


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE customers (id INTEGER, email VARCHAR, name VARCHAR, sub INTEGER)")
    c.execute("INSERT INTO customers VALUES (1, 'Bob@X.com', NULL, NULL)")
    c.execute("CREATE TABLE accounts (id INTEGER, email VARCHAR)")
    c.execute("INSERT INTO accounts VALUES (10, 'bob@x.com'), (11, 'bob@x.com')")
    yield c
    c.close()


def _run(con, statements):
    for sql in transpiled(statements, "duckdb"):
        con.execute(sql)


def _refresh(
    con,
    groundings=(CRM_EMAIL, BILLING_EMAIL),
    *,
    at: str = "2026-11-30 10:00:00",
    exclusions=(),
    entity=PARTY,
    domains=None,
    found=(),
    alias_lists=(),
    crosswalks=(),
    released=(),
    keys=KEYRING,
):
    """One refresh, as the runner runs it: each domain's observations (of ``domains``, or every
    one), then the resolution of every feeding domain's. A domain holding an alias list or an
    MDM crosswalk table feeds it."""
    listed = list(groundings)
    lists = list(alias_lists)
    feeding = sorted({x.domain_id for x in (*listed, *lists, *crosswalks)})
    named = [
        resolved(w, con.execute(transpiled([named_sets(entity, w)], "duckdb")[0]).fetchall())
        for w in crosswalks
    ]
    for d in feeding if domains is None else sorted(domains):
        _run(
            con,
            observation_store_statements(
                entity,
                exp.table_(f"obs_{d}", quoted=True),
                observation_select(entity, listed, d, lists, named),
            ),
        )
    resolution = Resolution(
        entity,
        listed,
        list(exclusions),
        TARGETS,
        feeding,
        now=at,
        found=found,
        crosswalks=crosswalks,
        released=released,
    )
    resolve_in_duckdb(con, resolution, keys)


def _hub(con, entity="party"):
    return con.execute(
        "SELECT hub_key, display_name, display_reason, first_seen, last_seen, retired "
        f'FROM "hub_{entity}" ORDER BY display_name NULLS LAST, hub_key'
    ).fetchall()


def _links(con, domain, entity="party"):
    return con.execute(
        "SELECT source_table, source_column, raw_value, hub_key, score, match "
        f"FROM \"links_{domain}\" WHERE entity = '{entity}' ORDER BY source_table, "
        "source_column, raw_value, score DESC"
    ).fetchall()


def _weight(con, domain, norm_value, entity="party") -> NameWeight:
    [row] = con.execute(
        "SELECT norm_value, rows_n, total, frequency, m, m_pairs, weight, score, merges "
        f"FROM \"weights_{domain}\" WHERE entity = '{entity}' AND norm_value = ?",
        [norm_value],
    ).fetchall()
    return NameWeight(*row)


def _score(m: float, u: float) -> float:
    """REQ-2372: a pair's score, m / (m + u)."""
    return m / (m + u)


def _name_sources(con, entity="party"):
    """Each name of ``entity``'s values table with the column it was read from (REQ-2281,
    amended 2026-12-14: a name is held once per column it was read from)."""
    return sorted(
        con.execute(
            f"SELECT value, source_ref FROM \"values_{entity}\" WHERE role = 'name'"
        ).fetchall()
    )


def _values(con, role, entity="party"):
    return con.execute(
        f'SELECT hub_key, key_space, value, reference, reason FROM "values_{entity}" '
        f"WHERE role = '{role}' ORDER BY hub_key, key_space, value"
    ).fetchall()


# -- identifiers -----------------------------------------------------------------------------------


def test_identifiers_match_exactly_across_sources_with_scores_of_one(con):
    _refresh(con)
    [(key, display, reason, _first, _last, retired)] = _hub(con)
    assert retired is False
    # No name grounding links to the hub row, so it has no display name, and says so.
    assert (display, reason) == (None, "no_name")
    assert _links(con, "crm") == [("customers", "email", "Bob@X.com", key, 1.0, "exact")]
    # accounts' two rows carry one value, yet are two source rows: each is located by its key
    # (REQ-2281 amended 2026-12-02), and both resolve to the one hub row.
    assert _links(con, "billing") == [("accounts", "email", "bob@x.com", key, 1.0, "exact")] * 2
    assert _values(con, "identifier") == [(key, "email_address", "bob@x.com", False, "linked")]


def _sources(con, entity="party"):
    return con.execute(
        f'SELECT h.display_name, v.value, v.source_ref FROM "values_{entity}" v '
        f"JOIN \"hub_{entity}\" h USING (hub_key) WHERE v.role = 'source' ORDER BY ALL"
    ).fetchall()


def test_every_table_with_a_row_matched_is_a_source_whether_or_not_its_value_is_kept(con):
    """REQ-2281 (amended 2026-12-28, THE GOLDEN RECORD NAMES ITS SOURCES)."""
    _refresh(con)
    # The accounts' email is the customers' own: one identifier is kept, both tables are named.
    assert len(_values(con, "identifier")) == 1
    named = [(None, "accounts", "accounts.email"), (None, "customers", "customers.email")]
    assert _sources(con) == named
    _refresh(con, at="2026-11-30 11:00:00")
    assert _sources(con) == named


def test_a_table_giving_only_an_attribute_is_a_source_and_one_matching_nothing_is_not(con):
    con.execute("CREATE TABLE companies (id INTEGER, email VARCHAR, tier VARCHAR)")
    con.execute("INSERT INTO companies VALUES (5, 'bob@x.com', 'gold')")
    con.execute("INSERT INTO accounts VALUES (12, 'other@x.com')")
    email = _g("erp", "companies", "email", "identifier", "email_address")
    tier = _g("erp", "companies", "tier", "attribute", "tier", survivorship="most_complete")
    _refresh(con, [CRM_EMAIL, BILLING_EMAIL, email, tier])
    held = con.execute(
        "SELECT hub_key, string_agg(DISTINCT value, ',' ORDER BY value) FROM \"values_party\" "
        "WHERE role = 'source' GROUP BY hub_key ORDER BY 2"
    ).fetchall()
    assert [tables for _key, tables in held] == ["accounts", "accounts,companies,customers"]


def test_a_name_found_in_text_is_of_no_source(con):
    con.execute("UPDATE customers SET name = 'Acme'")
    groundings = [_g("crm", "customers", "name", "name")]
    _refresh(con, groundings, found=[("acme", "Acme"), ("zenith", "Zenith")])
    assert {h[1] for h in _hub(con)} == {"Acme", "Zenith"}
    assert _sources(con) == [("Acme", "customers", "customers.name")]


def test_the_key_is_the_same_on_every_engine_and_every_refresh(con):
    _refresh(con)
    first = _hub(con)[0][0]
    _refresh(con, at="2026-11-30 11:00:00")
    assert _hub(con)[0][0] == first
    # REQ-2394: it is the key held against the entity and the component's least node.
    assert first == hub_key_of("party", "i|email_address|bob@x.com")


def test_an_identifier_kind_without_rules_is_refused_by_name():
    with pytest.raises(EntityRefused) as refused:
        PARTY.rules_for("identifier", "tax_id")
    assert refused.value.code == "entity.identifier_kind_without_rules"
    assert Entity("party", identifier_rules={"tax_id": ("digits_only",)}).rules_for(
        "identifier", "tax_id"
    ) == ("digits_only",)


def test_identifiers_of_different_kinds_never_match(con):
    con.execute("INSERT INTO accounts VALUES (12, 'bob@x.com')")
    other = _g("billing", "accounts", "email", "identifier", "lei")
    _refresh(con, [CRM_EMAIL, other])
    assert len(_hub(con)) == 2


# -- names -----------------------------------------------------------------------------------------


def test_equal_normalized_names_resolve_to_one_hub_row_at_a_lower_score(con):
    con.execute("UPDATE customers SET name = 'Alphabet Inc.'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('ALPHABET')")
    names = [_g("crm", "customers", "name", "name"), _g("ap", "vendors", "vname", "name")]
    _refresh(con, names)
    [(key, display, reason, *_)] = _hub(con)
    # The most complete spelling, by the entity's survivorship rule: no canonical source.
    assert (display, reason) == ("Alphabet Inc.", "survivorship:most_complete")
    # REQ-2372: both name rows hold the name, so its frequency is 1, and no confirmed pair moves
    # m from the declared value.
    score = pytest.approx(_score(DECLARED_M, 1.0))
    assert _links(con, "crm") == [("customers", "name", "Alphabet Inc.", key, score, "name")]
    assert _links(con, "ap") == [("vendors", "vname", "ALPHABET", key, score, "name")]
    assert _values(con, "name") == [(key, None, "alphabet", False, None)] * 2
    assert _name_sources(con) == [("alphabet", "customers.name"), ("alphabet", "vendors.vname")]


def test_names_in_other_scripts_resolve_by_their_own_letters(con):
    # A name in another script is a name: two different ones are two hub rows, never one row
    # merged under an empty or suffix-only fold, and each keeps its own spelling.
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('トヨタ Inc'), ('中国银行 Inc'), ('Газпром')")
    _refresh(con, [_g("ap", "vendors", "vname", "name")])
    assert sorted(d for _k, d, *_ in _hub(con)) == ["Газпром", "トヨタ Inc", "中国银行 Inc"]


def test_an_accented_name_resolves_with_its_plain_spelling(con):
    con.execute("UPDATE customers SET name = 'Société Générale SA'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('SOCIETE GENERALE')")
    _refresh(con, [_g("crm", "customers", "name", "name"), _g("ap", "vendors", "vname", "name")])
    [(key, *_)] = _hub(con)
    assert _values(con, "name") == [(key, None, "societe generale", False, None)] * 2
    assert _name_sources(con) == [
        ("societe generale", "customers.name"),
        ("societe generale", "vendors.vname"),
    ]


def test_a_name_reaching_an_identified_row_scores_below_the_identifier(con):
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO gleif VALUES ('5493 0012', 'Google LLC')")
    con.execute("UPDATE customers SET name = 'google'")
    gleif = [
        _g("ref", "gleif", "lei", "identifier", "lei"),
        _g("ref", "gleif", "legal_name", "name"),
    ]
    _refresh(con, [*gleif, _g("crm", "customers", "name", "name")])
    [(key, *_)] = _hub(con)
    assert {(r[2], r[4], r[5]) for r in _links(con, "ref")} == {
        ("5493 0012", 1.0, "exact"),
        ("Google LLC", 1.0, "exact"),
    }
    score = pytest.approx(_score(DECLARED_M, 1.0))
    assert _links(con, "crm") == [("customers", "name", "google", key, score, "name")]
    # The LEI uppercased and its punctuation stripped, as the requirement states for the kind.
    assert _values(con, "identifier") == [(key, "lei", "54930012", False, "linked")]


# -- rows located by their table's key; identity relationships join them ----------------------


def test_rows_are_located_by_their_tables_key_and_a_key_is_never_a_value(con):
    # REQ-2281 (amended 2026-12-02): there is no surrogate role. Two customers holding the same
    # name are two rows, each located by its key, and equal names resolve them to one hub row by
    # a name match; the integer key is never an entity value, a link or a hub row's value.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("INSERT INTO customers VALUES (2, NULL, 'Acme Corp', NULL)")
    _refresh(con, [_g("crm", "customers", "name", "name")])
    [(key, display, *_)] = _hub(con)
    assert display == "Acme Corp"
    links = _links(con, "crm")
    assert [(t, c, raw, k) for t, c, raw, k, *_ in links] == [
        ("customers", "name", "Acme Corp", key)
    ] * 2
    assert {r[1] for r in links} == {"name"}
    # REQ-2281 (amended 2026-12-14): a name records the column it was read from, as every
    # other value does, so a reader is shown it only where it reads that column whole.
    stored = con.execute('SELECT DISTINCT role, source_ref FROM "values_party"').fetchall()
    assert sorted(stored) == [("name", "customers.name"), ("source", "customers.name")]


def test_an_identity_relationship_merges_the_rows_it_joins(con):
    # REQ-2281 (amended 2026-12-02): a crosswalk row has no name of the customer's; the identity
    # relationship xwalk.crm_id = customers.id joins it to the customer row (a row locator, in the
    # space groundings.row_locators gives both columns), so the customer, the crosswalk and the
    # GLEIF record sharing its LEI are one hub row.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO gleif VALUES ('LEI-ACME', 'Acme Holdings')")
    con.execute("CREATE TABLE xwalk (crm_id INTEGER, lei VARCHAR)")
    con.execute("INSERT INTO xwalk VALUES (1, 'lei-acme')")
    space = (("id", "customers.id"),)
    groundings = [
        _g("crm", "customers", "name", "name", locators=space),
        _g("ref", "gleif", "lei", "identifier", "lei"),
        _g("ref", "gleif", "legal_name", "name"),
        _g("mdm", "xwalk", "lei", "identifier", "lei", locators=(("crm_id", "customers.id"),)),
    ]
    _refresh(con, groundings)
    hub = _hub(con)
    assert len(hub) == 1, hub
    key = hub[0][0]
    assert {r[3] for r in _links(con, "crm")} == {key}
    assert {r[3] for r in _links(con, "ref")} == {key}
    # The customer's row is joined exactly through the locator, not by a name match; the locator
    # itself is never written as a link.
    assert {(r[1], r[5]) for r in _links(con, "crm")} == {("name", "exact")}
    assert {r[1] for r in _links(con, "mdm")} == {"lei"}


def _suggested_pair(con, confidence=0.8, name="Acme Corp", **kw):
    """A customer and a vendor joined by an identity relationship no steward has confirmed."""
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE companies (id INTEGER, cust_id INTEGER, label VARCHAR)")
    con.execute("INSERT INTO companies VALUES (7, 1, ?)", [name])
    return [
        _g("crm", "customers", "name", "name", suggested=(("id", "co-cust", confidence),), **kw),
        _g("erp", "companies", "label", "name", suggested=(("cust_id", "co-cust", confidence),)),
    ]


def _joined_candidates(con, domain):
    return con.execute(
        "SELECT source_column, raw_value, hub_key, round(score, 6), match, rung, role, key_space "
        f"FROM \"links_{domain}\" WHERE role = 'locator' ORDER BY ALL"
    ).fetchall()


def test_a_suggested_identity_relationship_proposes_its_merge_as_a_scored_candidate(con):
    # REQ-2281 (amended 2026-12-01): a suggestion never fuses two rows. Each end is a candidate of
    # the other's hub row, scored by the suggestion's confidence and the agreement of the names:
    # "acme" and "acme global" are 4 of 11 characters alike.
    _refresh(con, _suggested_pair(con, name="Acme Global"))
    hubs = {display: key for key, display, *_ in _hub(con)}
    assert set(hubs) == {"Acme Corp", "Acme Global"}
    score = round(0.8 * 4 / 11, 6)
    rest = (score, "candidate", "probabilistic", "locator", "co-cust")
    assert _joined_candidates(con, "crm") == [("id", "1", hubs["Acme Global"], *rest)]
    assert _joined_candidates(con, "erp") == [("cust_id", "1", hubs["Acme Corp"], *rest)]


def test_a_suggested_identitys_rows_an_earlier_rung_resolved_are_no_candidates(con):
    # Equal names resolve the two rows to one hub row: nothing is left to propose.
    _refresh(con, _suggested_pair(con))
    assert len(_hub(con)) == 1
    assert _joined_candidates(con, "crm") == _joined_candidates(con, "erp") == []


def test_a_row_with_no_name_is_a_candidate_scored_by_the_suggestions_confidence(con):
    # billing.customer_id names no customer of its own: no name agrees or disagrees, so the
    # suggestion's confidence is the score, and the row is in no hub row until it is confirmed.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE orders (order_id INTEGER, customer_id INTEGER)")
    con.execute("INSERT INTO orders VALUES (5, 1), (6, 99)")
    _refresh(
        con,
        [
            _g("crm", "customers", "name", "name", suggested=(("id", "bill", 0.6),)),
            _g(
                "billing",
                "orders",
                "customer_id",
                "locator",
                suggested=(("customer_id", "bill", 0.6),),
            ),
        ],
    )
    [(key, *_)] = _hub(con)
    assert _links(con, "billing") == [("orders", "customer_id", "1", key, 0.6, "candidate")]


def test_a_confirmed_identity_merges_what_its_suggestion_only_proposed(con):
    groundings = _suggested_pair(con, name="Globex")
    _refresh(con, groundings)
    assert len(_hub(con)) == 2
    space = "companies.cust_id"
    confirmed = [
        _g("crm", "customers", "name", "name", locators=(("id", space),)),
        _g("erp", "companies", "label", "name", locators=(("cust_id", space),)),
    ]
    _refresh(con, confirmed, at="2026-12-01 10:00:00")
    assert len([h for h in _hub(con) if not h[5]]) == 1
    assert _joined_candidates(con, "crm") == _joined_candidates(con, "erp") == []


def test_an_excluded_suggested_candidate_is_never_written(con):
    groundings = _suggested_pair(con, name="Globex")
    _refresh(con, groundings)
    [(column, raw, key, *_)] = _joined_candidates(con, "erp")
    _refresh(con, groundings, exclusions=[Exclusion(key, "erp", "companies", column, raw)])
    assert _joined_candidates(con, "erp") == []
    assert len(_joined_candidates(con, "crm")) == 1


def test_without_an_identity_relationship_the_rows_stay_apart(con):
    # A table no identity relationship joins to another source's has no row locator.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO gleif VALUES ('LEI-ACME', 'Acme Holdings')")
    _refresh(
        con,
        [
            _g("crm", "customers", "name", "name"),
            _g("ref", "gleif", "lei", "identifier", "lei"),
            _g("ref", "gleif", "legal_name", "name"),
        ],
    )
    assert len(_hub(con)) == 2


def test_a_row_reached_only_through_a_locator_is_no_hub_row(con):
    # A crosswalk row whose locator joins no named customer row has no name or identifier of its
    # own, so it is no hub row and links nothing.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE xwalk (crm_id INTEGER, tier VARCHAR)")
    con.execute("INSERT INTO xwalk VALUES (7, 'gold')")
    _refresh(
        con,
        [
            _g("crm", "customers", "name", "name", locators=(("id", "customers.id"),)),
            _g(
                "mdm",
                "xwalk",
                "tier",
                "attribute",
                "tier",
                survivorship="most_complete",
                locators=(("crm_id", "customers.id"),),
            ),
        ],
    )
    assert len(_hub(con)) == 1
    assert _links(con, "mdm") == []


def test_a_table_with_no_key_is_refused_by_name(con):
    # REQ-2281 (amended 2026-12-02): a table with no key is unresolvable; a build never keys its
    # rows by their values.
    with pytest.raises(EntityRefused) as refused:
        observation_select(PARTY, [_g("crm", "customers", "name", "name", key_columns=())], "crm")
    assert refused.value.code == "entity.table_without_key"
    assert refused.value.params == {"entity": "party", "table": "customers"}


# -- canonical sources, attributes and closed entities --------------------------------------------


@pytest.fixture
def reference(con):
    """GLEIF and Wikidata as canonical sources (in that order) and a CRM table, each with a
    country attribute."""
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR, country VARCHAR)")
    con.execute(
        "INSERT INTO gleif VALUES ('LEI-A', 'Alphabet Inc.', 'US'), ('LEI-B', 'Beta GmbH', 'DE')"
    )
    con.execute("CREATE TABLE wikidata (qid VARCHAR, label VARCHAR, lei VARCHAR, country VARCHAR)")
    con.execute(
        "INSERT INTO wikidata VALUES ('Q95', 'Alphabet', 'LEI-A', 'United States'), "
        "('Q7', 'Gamma Corp', NULL, 'France')"
    )
    con.execute("CREATE TABLE crm (cname VARCHAR, country VARCHAR)")
    con.execute(
        "INSERT INTO crm VALUES ('ALPHABET INC', 'USA of America'), ('Delta LLC', 'Canada')"
    )
    return [
        _g("ref", "gleif", "lei", "identifier", "lei"),
        _g("ref", "gleif", "legal_name", "name"),
        _g("ref", "gleif", "country", "attribute", "country", survivorship="most_complete"),
        _g("ref", "wikidata", "qid", "identifier", "qid"),
        _g("ref", "wikidata", "label", "name"),
        _g("ref", "wikidata", "lei", "identifier", "lei"),
        _g("ref", "wikidata", "country", "attribute", "country", survivorship="most_complete"),
        _g("crm", "crm", "cname", "name"),
        _g("crm", "crm", "country", "attribute", "country", survivorship="most_complete"),
    ]


CANONICAL = ("gleif.legal_name", "wikidata.label")
WITH_QID = {"qid": ("trim", "uppercase")}


def _by_display(con):
    return {h[1]: h for h in _hub(con)}


def test_the_display_name_comes_from_the_highest_ranked_canonical_source(con, reference):
    entity = Entity("party", identifier_rules=WITH_QID, canonical=CANONICAL)
    _refresh(con, reference, entity=entity)
    hubs = _by_display(con)
    # Alphabet: GLEIF outranks Wikidata and the CRM; Gamma: only Wikidata is canonical there;
    # Delta: no canonical source links to it, so the survivorship rule picks, and says so.
    assert hubs["Alphabet Inc."][2] == "canonical"
    assert hubs["Gamma Corp"][2] == "canonical"
    assert hubs["Delta LLC"][2] == "survivorship:most_complete"
    assert set(hubs) == {"Alphabet Inc.", "Beta GmbH", "Gamma Corp", "Delta LLC"}


def test_reference_identifiers_and_attributes_prefer_the_canonical_sources(con, reference):
    entity = Entity("party", identifier_rules=WITH_QID, canonical=CANONICAL)
    _refresh(con, reference, entity=entity)
    alphabet = _by_display(con)["Alphabet Inc."][0]
    ids = {(k, v, ref) for key, k, v, ref, _ in _values(con, "identifier") if key == alphabet}
    # GLEIF is the top canonical source linked: its LEI is the reference identifier; the QID is
    # Wikidata's, kept but not a reference.
    assert ids == {("lei", "LEIA", True), ("qid", "Q95", False)}
    attributes = {(key, k): (v, why) for key, k, v, _, why in _values(con, "attribute")}
    # The CRM's longer spelling loses to the canonical source's.
    assert attributes[(alphabet, "country")] == ("US", "canonical")
    delta = _by_display(con)["Delta LLC"][0]
    assert attributes[(delta, "country")] == ("Canada", "survivorship:most_complete")


def test_an_attribute_survives_by_its_own_rule(con):
    con.execute("ALTER TABLE customers ADD COLUMN updated_at TIMESTAMP")
    con.execute("ALTER TABLE customers ADD COLUMN tier VARCHAR")
    con.execute("UPDATE customers SET tier = 'platinum', updated_at = TIMESTAMP '2026-01-01'")
    con.execute(
        "INSERT INTO customers VALUES (2, 'bob@x.com', NULL, NULL, TIMESTAMP '2026-06-01', 'gold')"
    )
    groundings = [
        _g("crm", "customers", "email", "identifier", "email_address", dating_column="updated_at"),
        _g(
            "crm",
            "customers",
            "tier",
            "attribute",
            "tier",
            dating_column="updated_at",
            survivorship="most_recent",
        ),
    ]
    _refresh(con, groundings)
    [(_key, _space, value, _ref, reason)] = _values(con, "attribute")
    # The most recent row's tier, though "platinum" is the more complete spelling.
    assert (value, reason) == ("gold", "survivorship:most_recent")


def test_an_attribute_observation_feeds_the_values_but_is_never_a_link(con):
    # REQ-2281 (amended 2026-12-07): links record only what resolved a row; an attribute feeds
    # survivorship and the values table.
    con.execute("ALTER TABLE customers ADD COLUMN tier VARCHAR")
    con.execute("UPDATE customers SET tier = 'gold'")
    groundings = [
        _g("crm", "customers", "email", "identifier", "email_address"),
        _g("crm", "customers", "tier", "attribute", "tier", survivorship="most_complete"),
    ]
    _refresh(con, groundings)
    assert [(k, v) for _key, k, v, _ref, _why in _values(con, "attribute")] == [("tier", "gold")]
    assert {(t, c) for t, c, *_ in _links(con, "crm")} == {("customers", "email")}


def test_one_attribute_stated_by_two_rules_is_refused_by_name():
    with pytest.raises(EntityRefused) as refused:
        Resolution(
            PARTY,
            [
                _g("a", "t", "c", "attribute", "tier", survivorship="most_recent"),
                _g("b", "u", "c", "attribute", "tier", survivorship="most_complete"),
            ],
            [],
            TARGETS,
            ["a", "b"],
            now="2026-11-30 10:00:00",
        )
    assert refused.value.code == "entity.attribute_rule_conflict"


def test_a_closed_entity_mints_hub_rows_only_from_its_canonical_sources(con, reference):
    entity = Entity("party", identifier_rules=WITH_QID, canonical=CANONICAL, closed=True)
    _refresh(con, reference, entity=entity)
    hubs = _by_display(con)
    assert set(hubs) == {"Alphabet Inc.", "Beta GmbH", "Gamma Corp"}
    alphabet = hubs["Alphabet Inc."][0]
    crm = {r[2]: r for r in _links(con, "crm") if r[1] == "cname"}
    # The CRM's Alphabet links by name to the canonical row; its Delta is listed as unmatched,
    # with no candidate: it shares no block with any canonical row (REQ-2374).
    # REQ-2372: three of the six name rows are Alphabet's; GLEIF's and Wikidata's Alphabet rows
    # share an LEI and agree on the name, the one confirmed pair moving m above the declared value.
    m = (1 + DECLARED_M * 10) / (1 + 10)
    assert crm["ALPHABET INC"][3:] == (alphabet, pytest.approx(_score(m, 0.5)), "name")
    _t, _c, _raw, candidate, score, match = crm["Delta LLC"]
    assert (candidate, score, match) == (None, None, "unmatched")


# -- retirement, exclusions and aliases -----------------------------------------------------------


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
    con.execute("INSERT INTO customers VALUES (2, ' BOB@x.com', NULL, NULL)")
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
    entity = Entity(name="party", negative_aliases=frozenset({"bobxcom"}))
    _refresh(con, entity=entity)
    assert _hub(con) == []
    assert _links(con, "crm") == [] and _links(con, "billing") == []


def test_an_alias_matches_as_the_name_it_stands_for(con):
    con.execute("UPDATE customers SET name = 'Google LLC'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('Alphabet')")
    entity = Entity(name="party", aliases={"alphabet": "google"})
    _refresh(
        con,
        [_g("crm", "customers", "name", "name"), _g("ap", "vendors", "vname", "name")],
        entity=entity,
    )
    assert len(_hub(con)) == 1


def test_a_column_adds_formatting_rules(con):
    con.execute("INSERT INTO customers VALUES (5, 'bob.x@x.com', NULL, NULL)")
    stripped = _g(
        "crm",
        "customers",
        "email",
        "identifier",
        "email_address",
        column_rules=("strip_punctuation",),
    )
    _refresh(con, [stripped])
    assert {v[2] for v in _values(con, "identifier")} == {"bobxcom", "bobxxcom"}


# -- REQ-2281 (amended 2026-12-03): aliases from a sibling column of the name ----------------------


def _companies(con, aliases_type: str = "VARCHAR", rows=()):
    """``companies`` (crm): its key, a name and an alias column of ``aliases_type``; ``orders``
    (sales): names as another domain writes them."""
    con.execute(f"CREATE TABLE companies (id INTEGER, cname VARCHAR, aka {aliases_type})")
    for key, row in enumerate(rows, start=1):
        con.execute("INSERT INTO companies VALUES (?, ?, ?)", [key, *row])
    con.execute("CREATE TABLE orders (order_id INTEGER, buyer VARCHAR)")


def _alias_groundings(**alias_kw):
    return [
        _g("crm", "companies", "cname", "name"),
        _g("crm", "companies", "aka", "alias", **alias_kw),
        _g("sales", "orders", "buyer", "name"),
    ]


def _buyers(con, *names):
    for key, n in enumerate(names, start=1):
        con.execute("INSERT INTO orders VALUES (?, ?)", [key, n])


def _alias_hub(con, domain, table, value):
    """The hub key the link of ``value`` in ``table`` (domain ``domain``) resolved to."""
    keys = {k for t, _c, raw, k, _s, _m in _links(con, domain) if t == table and raw == value}
    assert len(keys) == 1, keys
    return keys.pop()


def _column_aliases(con, domain="crm"):
    return con.execute(
        "SELECT alias, canonical, source_column, raw_value, conflict "
        f"FROM \"aliases_{domain}\" WHERE entity = 'party' ORDER BY alias, canonical"
    ).fetchall()


def test_a_text_alias_column_value_is_an_alias_of_the_name_in_its_row(con):
    _companies(con, rows=[("International Business Machines", "IBM")])
    _buyers(con, "IBM")
    _refresh(con, _alias_groundings())
    assert _alias_hub(con, "sales", "orders", "IBM") == _alias_hub(
        con, "crm", "companies", "International Business Machines"
    )
    assert len(_hub(con)) == 1
    assert _column_aliases(con) == [("ibm", "international business machines", "aka", "IBM", False)]
    # An alias column's value is no node and no link of its own.
    assert [r for r in _links(con, "crm") if r[1] == "aka"] == []


def test_an_array_alias_column_gives_one_alias_per_element(con):
    _companies(
        con, "VARCHAR[]", rows=[("International Business Machines", ["IBM", "Big Blue", None])]
    )
    _buyers(con, "Big Blue", "IBM")
    _refresh(con, _alias_groundings(array=True))
    ibm = _alias_hub(con, "crm", "companies", "International Business Machines")
    assert _alias_hub(con, "sales", "orders", "Big Blue") == ibm
    assert _alias_hub(con, "sales", "orders", "IBM") == ibm
    assert [a for a, *_ in _column_aliases(con)] == ["big blue", "ibm"]


def test_a_separator_splits_the_text_each_piece_trimmed_and_empty_pieces_dropped(con):
    _companies(con, rows=[("International Business Machines", " IBM ;Big Blue;; ; ")])
    _buyers(con, "Big Blue", "IBM")
    _refresh(con, _alias_groundings(separator=";"))
    ibm = _alias_hub(con, "crm", "companies", "International Business Machines")
    assert _alias_hub(con, "sales", "orders", "Big Blue") == ibm
    assert _alias_hub(con, "sales", "orders", "IBM") == ibm
    assert [(a, raw) for a, _c, _col, raw, _x in _column_aliases(con)] == [
        ("big blue", "Big Blue"),
        ("ibm", "IBM"),
    ]


def test_a_separator_is_a_literal_never_a_pattern(con):
    _companies(con, rows=[("Acme Rockets", "Acme.ACME Labs")])
    _refresh(con, _alias_groundings(separator="."))
    assert [a for a, *_ in _column_aliases(con)] == ["acme", "acme labs"]


def test_a_stewards_alias_overrides_a_column_alias_of_the_same_alias(con):
    _companies(con, rows=[("International Business Machines", "IBM"), ("IBM Corporation", None)])
    _buyers(con, "IBM")
    entity = Entity(name="party", aliases={"ibm": "ibm"})
    _refresh(con, _alias_groundings(), entity=entity)
    # The steward said IBM is the name IBM (the name rules strip the legal suffix of
    # "IBM Corporation"): the column's alias of International Business Machines is not read.
    assert _alias_hub(con, "sales", "orders", "IBM") == _alias_hub(
        con, "crm", "companies", "IBM Corporation"
    )
    assert _alias_hub(con, "sales", "orders", "IBM") != _alias_hub(
        con, "crm", "companies", "International Business Machines"
    )
    assert _column_aliases(con) == []


def test_a_negative_alias_excludes_a_column_alias(con):
    _companies(con, rows=[("International Business Machines", "IBM; Big Blue")])
    _buyers(con, "Big Blue")
    entity = Entity(name="party", negative_aliases=frozenset({"big blue"}))
    _refresh(con, _alias_groundings(separator=";"), entity=entity)
    assert [a for a, *_ in _column_aliases(con)] == ["ibm"]
    assert _links(con, "sales") == []


def test_an_alias_mapped_to_two_names_resolves_to_neither_and_is_listed(con):
    _companies(con, rows=[("Acme Industries", "ACME"), ("Acme Labs", "ACME")])
    _buyers(con, "Acme")
    _refresh(con, _alias_groundings())
    acme = _alias_hub(con, "sales", "orders", "Acme")
    assert acme not in {
        _alias_hub(con, "crm", "companies", "Acme Industries"),
        _alias_hub(con, "crm", "companies", "Acme Labs"),
    }
    assert len(_hub(con)) == 3
    assert _column_aliases(con) == [
        ("acme", "acme industries", "aka", "ACME", True),
        ("acme", "acme labs", "aka", "ACME", True),
    ]


def test_a_source_row_is_keyed_without_its_alias_column(con):
    _companies(con, rows=[("Acme Industries", "ACME")])
    _refresh(con, _alias_groundings())
    [(key,)] = con.execute(
        "SELECT DISTINCT row_key FROM \"obs_crm\" WHERE source_column = 'cname'"
    ).fetchall()
    con.execute("UPDATE companies SET aka = 'Acme Inc'")
    _refresh(con, _alias_groundings())
    assert con.execute(
        "SELECT DISTINCT row_key FROM \"obs_crm\" WHERE source_column = 'cname'"
    ).fetchall() == [(key,)]


def test_the_vocabulary_holds_column_aliases_under_the_stewards(con):
    rows = [
        {"alias": "ibm", "canonical": "international business machines", "conflict": False},
        {"alias": "acme", "canonical": "acme industries", "conflict": True},
        {"alias": "acme", "canonical": "acme labs", "conflict": True},
        {"alias": "blue", "canonical": "international business machines", "conflict": False},
        {"alias": "big co", "canonical": "big company", "conflict": False},
    ]
    entity = Entity(
        name="party",
        aliases={"big co": "bigco holdings"},
        negative_aliases=frozenset({"blue"}),
    )
    assert vocabulary_aliases(entity, rows) == {
        "ibm": "international business machines",
        "big co": "bigco holdings",
    }


# -- REQ-2281 (amended 2026-12-08): aliases from an alias list, a pair of columns of one table -------


def _nicknames(con, rows, *, scored: bool = True):
    """``nicknames`` (ref): a canonical name, an alias of it and (``scored``) a score per row."""
    score = ", conf DOUBLE" if scored else ""
    con.execute(f"CREATE TABLE nicknames (canon VARCHAR, nick VARCHAR{score})")
    for row in rows:
        con.execute(f"INSERT INTO nicknames VALUES ({', '.join('?' for _ in row)})", list(row))


def _list(score_column=None, cutoff=None) -> AliasList:
    return AliasList(
        domain_id="ref",
        table_name="nicknames",
        table_ref=exp.table_("nicknames", quoted=True),
        canonical_column="canon",
        alias_column="nick",
        score_column=score_column,
        cutoff=cutoff,
    )


def _named_groundings():
    return [_g("crm", "companies", "cname", "name"), _g("sales", "orders", "buyer", "name")]


def _ibm(con, *nick_rows, scored=True):
    _companies(con, rows=[("International Business Machines", None), ("Acme Labs", None)])
    _buyers(con, "IBM")
    _nicknames(con, nick_rows, scored=scored)


def _buyer_link(con):
    [(_t, _c, _raw, key, score, match)] = [r for r in _links(con, "sales") if r[2] == "IBM"]
    return key, score, match


def test_a_listed_alias_matches_as_its_canonical_name_at_the_name_rung(con):
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    _refresh(con, _named_groundings(), alias_lists=[_list()])
    ibm = _alias_hub(con, "crm", "companies", "International Business Machines")
    assert _buyer_link(con)[0] == ibm
    [rung] = con.execute(
        "SELECT DISTINCT rung FROM \"links_sales\" WHERE raw_value = 'IBM'"
    ).fetchall()
    assert rung == ("name",)
    # The list's rows are no records: no hub row, node or link of their own.
    assert len(_hub(con)) == 2
    assert _links(con, "ref") == []
    assert _column_aliases(con, "ref") == [
        ("ibm", "international business machines", "nick", "IBM", False)
    ]


def test_with_no_score_column_every_row_counts_and_scores_one(con):
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    _refresh(con, _named_groundings(), alias_lists=[_list()])
    unlisted = con.execute(
        "SELECT score FROM \"links_crm\" WHERE raw_value = 'International Business Machines'"
    ).fetchall()
    assert _buyer_link(con)[1] == unlisted[0][0]


def test_a_listed_alias_caps_the_score_of_the_link_it_makes(con):
    """The link scores the lower of the alias score and the match score: the alias's where it is
    lower, the match's where the alias scores higher."""
    for alias_score in (0.3, 0.99):
        for table in ("companies", "orders", "nicknames"):
            con.execute(f"DROP TABLE IF EXISTS {table}")
        _ibm(con, ("International Business Machines", "IBM", alias_score))
        _refresh(con, _named_groundings(), alias_lists=[_list("conf")])
        key, score, match = _buyer_link(con)
        assert key == _alias_hub(con, "crm", "companies", "International Business Machines")
        assert match == "name"
        # The canonical row's own link is not reached through the alias: it scores the match.
        [(matched,)] = con.execute(
            "SELECT score FROM \"links_crm\" WHERE raw_value = 'International Business Machines'"
        ).fetchall()
        assert 0.3 < matched < 0.99
        assert score == pytest.approx(min(alias_score, matched))


def test_a_pair_below_the_cutoff_or_without_a_score_gives_no_alias(con):
    _ibm(
        con,
        ("International Business Machines", "IBM", 0.4),
        ("Acme Labs", "Acme", None),
        ("Acme Labs", "ACME Laboratories", 0.9),
    )
    _refresh(con, _named_groundings(), alias_lists=[_list("conf", cutoff=0.5)])
    assert _buyer_link(con)[0] != _alias_hub(
        con, "crm", "companies", "International Business Machines"
    )
    assert [a for a, *_ in _column_aliases(con, "ref")] == ["acme laboratories"]


def test_a_cutoff_keeps_a_pair_at_the_cutoff(con):
    _ibm(con, ("International Business Machines", "IBM", 0.5))
    _refresh(con, _named_groundings(), alias_lists=[_list("conf", cutoff=0.5)])
    assert _buyer_link(con)[0] == _alias_hub(
        con, "crm", "companies", "International Business Machines"
    )


def test_a_stewards_alias_overrides_a_listed_alias(con):
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    con.execute("INSERT INTO companies VALUES (3, 'IBM Corporation', NULL)")
    entity = Entity(name="party", aliases={"ibm": "ibm"})
    _refresh(con, _named_groundings(), entity=entity, alias_lists=[_list()])
    assert _buyer_link(con)[0] == _alias_hub(con, "crm", "companies", "IBM Corporation")
    assert _column_aliases(con, "ref") == []


def test_a_typed_alias_wins_where_an_alias_table_names_another_canonical(con):
    """REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): the table says IBM is International
    Business Machines, the typed entry says IBM is Acme Labs. The typed entry wins in matching and
    in what the text scanner's vocabulary reads; the table's row is not listed."""
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    entity = Entity(name="party", aliases={"ibm": "acme labs"})
    _refresh(con, _named_groundings(), entity=entity, alias_lists=[_list()])
    assert _buyer_link(con)[0] == _alias_hub(con, "crm", "companies", "Acme Labs")
    assert _column_aliases(con, "ref") == []
    column = [
        {"alias": a, "canonical": n, "conflict": x}
        for a, n, _c, _r, x in _column_aliases(con, "ref")
    ]
    assert vocabulary_aliases(entity, column) == {"ibm": "acme labs"}


def test_a_negative_alias_is_never_a_listed_alias(con):
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    entity = Entity(name="party", negative_aliases=frozenset({"ibm"}))
    _refresh(con, _named_groundings(), entity=entity, alias_lists=[_list()])
    assert [r for r in _links(con, "sales") if r[2] == "IBM"] == []
    assert _column_aliases(con, "ref") == []


def test_a_listed_alias_of_two_canonical_names_resolves_to_neither_and_is_listed(con):
    _companies(con, rows=[("Acme Industries", None), ("Acme Labs", None)])
    _buyers(con, "Acme")
    _nicknames(con, [("Acme Industries", "ACME"), ("Acme Labs", "ACME")], scored=False)
    _refresh(con, _named_groundings(), alias_lists=[_list()])
    acme = _alias_hub(con, "sales", "orders", "Acme")
    assert acme not in {
        _alias_hub(con, "crm", "companies", "Acme Industries"),
        _alias_hub(con, "crm", "companies", "Acme Labs"),
    }
    assert _column_aliases(con, "ref") == [
        ("acme", "acme industries", "nick", "ACME", True),
        ("acme", "acme labs", "nick", "ACME", True),
    ]


def test_a_listed_alias_and_a_column_alias_of_different_names_conflict(con):
    _companies(con, rows=[("Acme Industries", "ACME"), ("Acme Labs", None)])
    _buyers(con, "Acme")
    _nicknames(con, [("Acme Labs", "ACME")], scored=False)
    _refresh(con, _alias_groundings(), alias_lists=[_list()])
    assert [(a, n, x) for a, n, _c, _r, x in _column_aliases(con)] == [
        ("acme", "acme industries", True)
    ]
    assert [(a, n, x) for a, n, _c, _r, x in _column_aliases(con, "ref")] == [
        ("acme", "acme labs", True)
    ]


def test_an_observation_table_standing_without_the_list_columns_gains_them(con):
    con.execute(
        'CREATE TABLE "obs_sales" (entity TEXT, row_key TEXT, source_ref TEXT, source_table TEXT, '
        "source_column TEXT, role TEXT, key_space TEXT, raw_value TEXT, norm_value TEXT, "
        "seen_at TIMESTAMP)"
    )
    _ibm(con, ("International Business Machines", "IBM"), scored=False)
    _refresh(con, _named_groundings(), alias_lists=[_list()])
    assert _buyer_link(con)[0] == _alias_hub(
        con, "crm", "companies", "International Business Machines"
    )


# -- incremental refresh ---------------------------------------------------------------------------


def test_only_the_changed_domains_observations_are_rebuilt(con):
    _refresh(con)
    con.execute("INSERT INTO accounts VALUES (13, 'carol@x.com')")
    con.execute("INSERT INTO customers VALUES (4, 'dave@x.com', NULL, NULL)")
    _refresh(con, at="2026-11-30 11:00:00", domains={"billing"})
    assert {r[2] for r in _links(con, "billing")} == {"bob@x.com", "carol@x.com"}
    assert {r[2] for r in _links(con, "crm")} == {"Bob@X.com"}
    assert len(_hub(con)) == 2


def test_a_domains_links_of_other_entities_are_kept(con):
    other = Entity(name="contact")
    _refresh(con)
    _refresh(con, [CRM_EMAIL], entity=other)
    _refresh(con, at="2026-11-30 11:00:00")
    entities = {r[0] for r in con.execute('SELECT entity FROM "links_crm"').fetchall()}
    assert entities == {"party", "contact"}


def test_every_statement_reaches_trino_through_provisas_transpiler():
    # REQ-2281: the plan is written once in PostgreSQL form; Trino's regexp_replace takes no 'g'.
    names = [_g("crm", "customers", "name", "name")]
    select = observation_select(PARTY, names, "crm")
    assert select is not None
    sql = transpiled(
        observation_store_statements(PARTY, exp.table_("obs_crm", quoted=True), select), "trino"
    )
    assert all("'g'" not in s for s in sql)
    assert any("REGEXP_REPLACE" in s.upper() for s in sql)


# -- fuzzy candidates ------------------------------------------------------------------------------


@pytest.fixture
def named(con):
    con.execute("UPDATE customers SET name = 'Acme Widgets'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('Acme Widget'), ('Zenith Partners')")
    return [_g("crm", "customers", "name", "name"), _g("ap", "vendors", "vname", "name")]


def test_a_similar_name_is_a_scored_candidate_never_merged(con, named):
    # REQ-2281 MATCHING: fuzzy matching never merges; each candidate link carries its score.
    entity = Entity(name="party", fuzzy_threshold=0.8)
    _refresh(con, named, entity=entity)
    hubs = _by_display(con)
    assert set(hubs) == {"Acme Widgets", "Acme Widget", "Zenith Partners"}
    fuzzy = [r for r in _links(con, "ap") if r[5] == "fuzzy"]
    assert [(r[2], r[3]) for r in fuzzy] == [("Acme Widget", hubs["Acme Widgets"][0])]
    # REQ-2372: similarity 11/12 is the near_90 band, half of m, against the frequency of the
    # candidate's name (one of three name rows).
    assert fuzzy[0][4] == pytest.approx(_score(DECLARED_M * 0.5, 1 / 3))
    # A suggested match is none of the record's: its table is no source of it (REQ-2281).
    assert _sources(con) == [
        ("Acme Widget", "vendors", "vendors.vname"),
        ("Acme Widgets", "customers", "customers.name"),
        ("Zenith Partners", "vendors", "vendors.vname"),
    ]


def test_no_threshold_writes_no_candidates(con, named):
    _refresh(con, named)
    assert [r for r in _links(con, "ap") if r[5] == "fuzzy"] == []


def test_an_excluded_candidate_is_never_recreated(con, named):
    entity = Entity(name="party", fuzzy_threshold=0.8)
    _refresh(con, named, entity=entity)
    hubs = _by_display(con)
    wrong = Exclusion(hubs["Acme Widgets"][0], "ap", "vendors", "vname", "Acme Widget")
    _refresh(con, named, entity=entity, exclusions=[wrong])
    assert [r for r in _links(con, "ap") if r[5] == "fuzzy"] == []


# -- a narrower term's entity ----------------------------------------------------------------------


def test_a_narrower_entitys_hub_rows_map_to_the_broader_entitys(con):
    # customer is a kind of party: party's sources include customer's groundings.
    con.execute("UPDATE customers SET name = 'Acme Corp'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('ACME CORP')")
    customer_names = _g("crm", "customers", "name", "name")
    customer = Entity("customer")
    _refresh(con, [customer_names], entity=customer)
    _refresh(con, [customer_names, _g("ap", "vendors", "vname", "name")])
    _run(con, broader_statements(customer, PARTY, ["crm"], ["crm", "ap"], TARGETS))
    [(customer_key, *_)] = _hub(con, "customer")
    [(party_key, *_)] = _hub(con)
    assert con.execute(
        "SELECT hub_key, key_space, value FROM \"values_customer\" WHERE role = 'broader'"
    ).fetchall() == [(customer_key, "party", party_key)]


# -- found values (REQ-2282) -----------------------------------------------------------------------


def _all_links(con, domain):
    return con.execute(f'SELECT source_ref FROM "links_{domain}"').fetchall()


def test_a_found_value_sharing_a_grounded_name_resolves_into_its_hub_row(con):
    # REQ-2282: an approved found value is one more name observation, beside the groundings'.
    con.execute("UPDATE customers SET name = 'Alphabet Inc.'")
    _refresh(con, [_g("crm", "customers", "name", "name")], found=[("alphabet", "ALPHABET")])
    [(key, display, *_)] = _hub(con)
    assert display == "Alphabet Inc."
    assert _values(con, "name") == [(key, None, "alphabet", False, None)] * 2
    assert _name_sources(con) == [("alphabet", "customers.name"), ("alphabet", FOUND_SOURCE)]
    # It has no source domain, so no domain's link table holds it.
    assert (FOUND_SOURCE,) not in _all_links(con, "crm")


def test_a_found_value_no_longer_approved_leaves_a_retired_row(con):
    person = Entity("person")
    names = [("ada", "Ada"), ("grace", "Grace")]
    _refresh(con, [], entity=person, found=names)
    hub = 'SELECT display_name, display_source, norm_name, retired FROM "hub_person"'
    assert sorted(con.execute(hub).fetchall()) == [
        ("Ada", FOUND_SOURCE, "ada", False),
        ("Grace", FOUND_SOURCE, "grace", False),
    ]
    _refresh(con, [], entity=person, found=names[1:], at="2026-12-01 10:00:00")
    assert sorted(con.execute(hub).fetchall()) == [
        ("Ada", FOUND_SOURCE, "ada", True),
        ("Grace", FOUND_SOURCE, "grace", False),
    ]


def test_a_found_value_alone_is_a_hub_row_of_its_own(con):
    _refresh(con, found=[("widget pro", "Widget Pro")])
    rows = {r[1]: r for r in _hub(con)}
    assert rows["Widget Pro"][2] == "survivorship:most_complete"
    found_key = rows["Widget Pro"][0]
    assert (found_key, None, "widget pro", False, None) in _values(con, "name")
    assert all(key != found_key for *_, key, _s, _m in _links(con, "crm"))


def test_a_found_value_never_observes_a_negative_alias(con):
    entity = Entity(name="party", negative_aliases=frozenset({"widget pro", "bobxcom"}))
    _refresh(con, entity=entity, found=[("widget pro", "Widget Pro")])
    assert _hub(con) == []


def test_a_found_value_is_matched_as_the_name_its_alias_stands_for(con):
    con.execute("UPDATE customers SET name = 'Google LLC'")
    entity = Entity(name="party", aliases={"alphabet": "google"})
    _refresh(
        con,
        [_g("crm", "customers", "name", "name")],
        entity=entity,
        found=[("alphabet", "Alphabet")],
    )
    assert len(_hub(con)) == 1


# -- REQ-2373: conflicting identifiers veto a merge within a domain --------------------------------


def _vetoes(con, domain, entity="party"):
    return con.execute(
        "SELECT key_space, score, a_hub_key, a_source_table, a_source_column, a_raw_value, "
        "a_name, b_hub_key, b_source_table, b_source_column, b_raw_value, b_name "
        f"FROM \"vetoes_{domain}\" WHERE entity = '{entity}' ORDER BY a_raw_value, b_raw_value"
    ).fetchall()


@pytest.fixture
def lei_rows(con):
    """Two rows of the registry domain named Acme Corp with different LEIs, and one row of the
    CRM domain named Acme Corp with a third."""
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Acme Corp'), ('LEI-2', 'ACME CORP')")
    con.execute("CREATE TABLE clients (lei VARCHAR, cname VARCHAR)")
    con.execute("INSERT INTO clients VALUES ('LEI-3', 'Acme Corp')")
    registry = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
    ]
    clients = [
        _g("crm", "clients", "lei", "identifier", "lei"),
        _g("crm", "clients", "cname", "name"),
    ]
    return registry, clients


def _hub_of(con, domain, raw):
    [key] = {r[3] for r in _links(con, domain) if r[2] == raw and r[5] in ("exact", "name")}
    return key


def test_rows_of_one_domain_with_different_identifiers_stay_apart(con, lei_rows):
    registry, _clients = lei_rows
    _refresh(con, registry)
    assert len(_hub(con)) == 2
    assert _hub_of(con, "reg", "LEI-1") != _hub_of(con, "reg", "LEI-2")
    # Each is alone in its hub row.
    assert {r[4:] for r in _links(con, "reg")} == {(1.0, "exact")}


def test_the_veto_is_listed_with_both_identifiers_and_both_rows(con, lei_rows):
    registry, _clients = lei_rows
    _refresh(con, registry)
    one, two = _hub_of(con, "reg", "LEI-1"), _hub_of(con, "reg", "LEI-2")
    assert _vetoes(con, "reg") == [
        (
            "lei",
            0.0,
            one,
            "registry",
            "lei",
            "LEI-1",
            "Acme Corp",
            two,
            "registry",
            "lei",
            "LEI-2",
            "ACME CORP",
        ),
    ]


def test_rows_of_different_domains_are_not_vetoed_and_merge_as_before(con, lei_rows):
    registry, clients = lei_rows
    con.execute("DELETE FROM registry WHERE lei = 'LEI-2'")
    _refresh(con, [*registry, *clients])
    [(key, *_)] = _hub(con)
    assert _hub_of(con, "reg", "LEI-1") == _hub_of(con, "crm", "LEI-3") == key
    assert _vetoes(con, "reg") == []
    assert _vetoes(con, "crm") == []


def test_another_domains_row_resolves_by_its_name_score_beside_a_veto(con, lei_rows):
    # The requirement's scenario: the first domain's rows resolve to different hub rows, and the
    # other domain's row is resolved by its name score and not vetoed.
    registry, clients = lei_rows
    _refresh(con, [*registry, *clients])
    one, two = _hub_of(con, "reg", "LEI-1"), _hub_of(con, "reg", "LEI-2")
    assert one != two
    # It joins the first of them by its name; its own LEI scores its row as an identified one.
    assert {(r[2], r[3]) for r in _links(con, "crm")} == {("Acme Corp", one), ("LEI-3", one)}
    assert len(_vetoes(con, "reg")) == 1
    assert _vetoes(con, "crm") == []


def test_a_veto_holds_through_a_row_of_another_domain(con):
    # The two registry rows share no node; a CRM row naming both would join them.
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Acme Corp'), ('LEI-2', 'Acme Holdings')")
    con.execute("CREATE TABLE clients (cname VARCHAR, trading_as VARCHAR)")
    con.execute("INSERT INTO clients VALUES ('Acme Corp', 'Acme Holdings')")
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
        _g("crm", "clients", "cname", "name"),
        _g("crm", "clients", "trading_as", "name"),
    ]
    _refresh(con, groundings)
    one, two = _hub_of(con, "reg", "LEI-1"), _hub_of(con, "reg", "LEI-2")
    assert one != two
    assert {r[3] for r in _links(con, "crm")} == {one}
    [veto] = _vetoes(con, "reg")
    assert (veto[5], veto[10]) == ("LEI-1", "LEI-2")


def test_rows_of_one_domain_sharing_an_identifier_still_merge(con, lei_rows):
    registry, _clients = lei_rows
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Acme Corporation')")
    _refresh(con, registry)
    assert len(_hub(con)) == 2
    assert _hub_of(con, "reg", "Acme Corporation") == _hub_of(con, "reg", "LEI-1")
    assert _hub_of(con, "reg", "LEI-2") != _hub_of(con, "reg", "LEI-1")


def test_a_fuzzy_candidate_is_never_proposed_between_conflicting_rows(con):
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Acme Widgets'), ('LEI-2', 'Acme Widget')")
    registry = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
    ]
    _refresh(con, registry, entity=Entity(name="party", fuzzy_threshold=0.8))
    assert len(_hub(con)) == 2
    assert [r for r in _links(con, "reg") if r[5] == "fuzzy"] == []


def test_a_closed_entitys_row_never_links_to_a_canonical_row_it_conflicts_with(con):
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Acme Corp')")
    con.execute("CREATE TABLE filings (lei VARCHAR, filer VARCHAR)")
    con.execute("INSERT INTO filings VALUES ('LEI-2', 'Acme Corp')")
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
        _g("reg", "filings", "lei", "identifier", "lei"),
        _g("reg", "filings", "filer", "name"),
    ]
    entity = Entity("party", canonical=("registry.lei",), closed=True)
    _refresh(con, groundings, entity=entity)
    canonical = _hub_of(con, "reg", "LEI-1")
    filed = {r[2]: r for r in _links(con, "reg") if r[0] == "filings"}
    assert filed["Acme Corp"][5] == "unmatched"
    [veto] = _vetoes(con, "reg")
    assert {veto[5], veto[10]} == {"LEI-1", "LEI-2"}
    assert canonical in {veto[2], veto[7]}


# -- REQ-2375: a hub row that would gather too much is held for a steward --------------------------


def _held(con, domain, entity="party"):
    """The held hub rows ``domain`` lists: key, size, limit, name, and a gathered identifier's kind
    and value."""
    return con.execute(
        "SELECT hub_key, size, size_limit, name, key_space, raw_value "
        f"FROM \"held_{domain}\" WHERE entity = '{entity}' "
        "ORDER BY hub_key, key_space NULLS FIRST, raw_value"
    ).fetchall()


@pytest.fixture
def chained(con):
    """Three CRM rows chained by the names they share: the first with the second by Acme, the
    second with the third by Apex."""
    con.execute("CREATE TABLE suppliers (id INTEGER, sname VARCHAR, trading_as VARCHAR)")
    con.execute(
        "INSERT INTO suppliers VALUES (1, 'Acme', NULL), (2, 'Acme', 'Apex'), (3, 'Apex', NULL)"
    )
    return [
        _g("crm", "suppliers", "sname", "name"),
        _g("crm", "suppliers", "trading_as", "name"),
    ]


LIMITED = Entity(name="party", hub_size_limit=2)


def _in_service(con):
    return [h for h in _hub(con) if not h[5]]


def test_rows_chained_past_the_size_limit_are_held_and_listed_not_merged(con, chained):
    _refresh(con, chained, entity=LIMITED)
    # Each row is alone in a hub row of its own, two of one name among them.
    assert sorted(h[1] for h in _hub(con)) == ["Acme", "Acme", "Apex"]
    assert len({h[0] for h in _hub(con)}) == 3
    assert {r[4:] for r in _links(con, "crm")} == {(1.0, "exact")}
    rungs = con.execute('SELECT DISTINCT rung FROM "links_crm"').fetchall()
    assert rungs == [("unresolved",)]
    # It is listed under the key the merged hub row would have.
    assert _held(con, "crm") == [(hub_key_of("party", "n||acme"), 3, 2, "Acme", None, None)]


def test_a_hub_row_at_the_size_limit_merges_and_is_not_listed(con, chained):
    _refresh(con, chained, entity=Entity(name="party", hub_size_limit=3))
    [(key, *_)] = _hub(con)
    assert key == hub_key_of("party", "n||acme")
    assert _held(con, "crm") == []


def test_a_hub_row_that_grows_past_the_limit_is_retired_while_it_is_held(con, chained):
    con.execute("DELETE FROM suppliers WHERE id = 3")
    _refresh(con, chained, entity=LIMITED)
    [(key, *_)] = _hub(con)
    con.execute("INSERT INTO suppliers VALUES (3, 'Apex', NULL)")
    _refresh(con, chained, entity=LIMITED, at="2026-11-30 11:00:00")
    assert [h[0] for h in _hub(con) if h[5]] == [key]
    assert len(_in_service(con)) == 3
    assert [h[0] for h in _held(con, "crm")] == [key]


def test_a_released_hub_row_merges_and_stays_merged_at_every_refresh(con, chained):
    _refresh(con, chained, entity=LIMITED)
    [(key, *_)] = _held(con, "crm")
    for at in ("2026-11-30 11:00:00", "2026-11-30 12:00:00"):
        _refresh(con, chained, entity=LIMITED, at=at, released=[key])
        assert [h[0] for h in _in_service(con)] == [key]
        assert {r[3] for r in _links(con, "crm")} == {key}
        # Still listed: the steward may change the choice.
        assert [h[0] for h in _held(con, "crm")] == [key]
    _refresh(con, chained, entity=LIMITED, at="2026-11-30 13:00:00")
    assert len(_in_service(con)) == 3


def test_a_release_holds_in_a_store_built_from_nothing(con, chained):
    # Another region's store, or one rebuilt, knows no key until it asks for them.
    key = hub_key_of("party", "n||acme")
    _refresh(con, chained, entity=LIMITED, released=[key])
    assert [h[0] for h in _hub(con)] == [key]


def test_rows_held_apart_keep_their_hub_keys_at_the_next_refresh(con, chained):
    _refresh(con, chained, entity=LIMITED)
    first = {h[0] for h in _in_service(con)}
    assert len(first) == 3
    _refresh(con, chained, entity=LIMITED, at="2026-11-30 11:00:00")
    assert {h[0] for h in _in_service(con)} == first


@pytest.fixture
def two_leis(con):
    """Two rows of one domain each holding two LEIs, one of them shared, so neither vetoes the
    other (REQ-2373): together they hold three."""
    con.execute("CREATE TABLE companies (id INTEGER, lei VARCHAR, former_lei VARCHAR)")
    con.execute("INSERT INTO companies VALUES (1, 'LEI-1', 'LEI-2'), (2, 'LEI-3', 'LEI-2')")
    return [
        _g("reg", "companies", "lei", "identifier", "lei"),
        _g("reg", "companies", "former_lei", "identifier", "lei"),
    ]


def test_a_hub_row_gathering_identifiers_of_one_domain_is_held_and_lists_them(con, two_leis):
    _refresh(con, two_leis)
    assert len(_hub(con)) == 2
    assert _vetoes(con, "reg") == []
    key = hub_key_of("party", "i|lei|LEI1")
    assert _held(con, "reg") == [
        (key, 2, 1000, None, None, None),
        (key, 2, 1000, None, "lei", "LEI-1"),
        (key, 2, 1000, None, "lei", "LEI-2"),
        (key, 2, 1000, None, "lei", "LEI-3"),
    ]
    _refresh(con, two_leis, released=[key], at="2026-11-30 11:00:00")
    assert [h[0] for h in _in_service(con)] == [key]


def test_the_identifiers_one_row_holds_itself_are_not_gathered(con, two_leis):
    # One record with a present and a former LEI, and another domain's row of the same LEI: the
    # record's own two values say nothing against the merge.
    con.execute("DELETE FROM companies WHERE id = 2")
    con.execute("CREATE TABLE registry (lei VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-2')")
    _refresh(con, [*two_leis, _g("gov", "registry", "lei", "identifier", "lei")])
    assert len(_hub(con)) == 1
    assert _held(con, "reg") == _held(con, "gov") == []


def test_identifiers_of_different_domains_are_not_gathered(con, lei_rows):
    registry, clients = lei_rows
    con.execute("DELETE FROM registry WHERE lei = 'LEI-2'")
    _refresh(con, [*registry, *clients])
    assert len(_hub(con)) == 1
    assert _held(con, "reg") == _held(con, "crm") == []


def test_a_release_never_joins_rows_a_veto_separates(con, lei_rows):
    registry, _clients = lei_rows
    _refresh(con, registry, released=[hub_key_of("party", "n||acme")])
    assert len(_hub(con)) == 2
    assert _held(con, "reg") == []


@pytest.fixture
def filed(con):
    """A closed entity's canonical row, and two rows of another domain linked to it by its name,
    each with an LEI of its own."""
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-0', 'Acme Corp')")
    con.execute("CREATE TABLE filings (lei VARCHAR, filer VARCHAR)")
    con.execute("INSERT INTO filings VALUES ('LEI-1', 'Acme Corp'), ('LEI-2', 'Acme Corp')")
    return [
        _g("gov", "registry", "lei", "identifier", "lei"),
        _g("gov", "registry", "legal_name", "name"),
        _g("reg", "filings", "lei", "identifier", "lei"),
        _g("reg", "filings", "filer", "name"),
    ]


def test_a_closed_entitys_held_rows_are_unmatched_and_its_canonical_row_stays(con, filed):
    entity = Entity("party", canonical=("registry.lei",), closed=True)
    _refresh(con, filed, entity=entity)
    [(key, *_)] = _hub(con)
    assert {(r[3], r[5]) for r in _links(con, "gov")} == {(key, "exact")}
    assert {r[5] for r in _links(con, "reg")} == {"unmatched"}
    assert [(h[0], h[1], h[4], h[5]) for h in _held(con, "reg")] == [
        (key, 3, None, None),
        (key, 3, "lei", "LEI-1"),
        (key, 3, "lei", "LEI-2"),
    ]
    # The canonical row's domain is told of the hub row, not of the other's identifiers.
    assert [(h[0], h[1], h[4]) for h in _held(con, "gov")] == [(key, 3, None)]
    _refresh(con, filed, entity=entity, released=[key], at="2026-11-30 11:00:00")
    assert {r[3] for r in _links(con, "reg")} == {key}


def test_a_keyed_entitys_authoritative_row_keeps_its_key_while_the_rest_is_held(con):
    con.execute("CREATE TABLE orders (order_id INTEGER, title VARCHAR)")
    con.execute("INSERT INTO orders VALUES (7, 'Fit out')")
    con.execute("CREATE TABLE notes (id INTEGER, title VARCHAR)")
    con.execute("INSERT INTO notes VALUES (1, 'Fit out'), (2, 'Fit out')")
    groundings = [
        _g("ops", "orders", "order_id", "key"),
        _g("ops", "orders", "title", "name"),
        _g("crm", "notes", "title", "name"),
    ]
    entity = Entity("party", kind="keyed", canonical=("orders.order_id",), hub_size_limit=2)
    _refresh(con, groundings, entity=entity)
    [(key, *_)] = _hub(con)
    assert con.execute('SELECT DISTINCT hub_key, rung FROM "links_ops"').fetchall() == [
        (key, "key")
    ]
    assert {r[5] for r in _links(con, "crm")} == {"unmatched"}
    assert [h[:3] for h in _held(con, "crm")] == [(key, 3, 2)]


# -- REQ-2372: names weighted by how common they are -----------------------------------------------


@pytest.fixture
def common(con):
    """Zyxtrol Holdings and John Smith each named once by the CRM and once by AP, and a contact
    list of six more John Smiths among twelve other people: 22 name rows, Zyxtrol Holdings in 2
    of them, John Smith in 8."""
    con.execute("CREATE TABLE clients (cname VARCHAR)")
    con.execute("INSERT INTO clients VALUES ('Zyxtrol Holdings'), ('John Smith')")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('ZYXTROL HOLDINGS'), ('john smith')")
    con.execute("CREATE TABLE contacts (id INTEGER, pname VARCHAR)")
    con.execute(
        "INSERT INTO contacts SELECT i, CASE WHEN i <= 6 THEN 'John Smith' "
        "ELSE 'Person ' || CAST(i AS VARCHAR) END FROM range(1, 19) t(i)"
    )
    return [
        _g("crm", "clients", "cname", "name"),
        _g("ap", "vendors", "vname", "name"),
        # contacts' rows are located by their key (REQ-2281 amended 2026-12-02), so its six
        # John Smiths are six rows.
        _g("crm", "contacts", "pname", "name"),
    ]


def _name_links(con, domain, raw):
    return [r for r in _links(con, domain) if r[2] == raw]


def test_a_rare_shared_name_scores_above_a_common_one(con, common):
    _refresh(con, common)
    [(_t, _c, _r, zyx, zyx_score, zyx_match)] = _name_links(con, "crm", "Zyxtrol Holdings")
    [(_t, _c, _r, smith, smith_score, smith_match)] = [
        r for r in _name_links(con, "crm", "John Smith") if r[0] == "clients"
    ]
    # Without a threshold every equal name merges, each scored by its frequency.
    assert (zyx_match, smith_match) == ("name", "name")
    assert _name_links(con, "ap", "ZYXTROL HOLDINGS")[0][3] == zyx
    assert _name_links(con, "ap", "john smith")[0][3] == smith
    assert zyx_score == pytest.approx(_score(DECLARED_M, 2 / 22))
    assert smith_score == pytest.approx(_score(DECLARED_M, 8 / 22))
    assert zyx_score > smith_score


def test_a_name_more_common_than_the_threshold_is_a_scored_candidate_never_merged(con, common):
    # The requirement's scenario: Zyxtrol Holdings resolves to one hub row with a high score;
    # the John Smith rows are listed as scored candidates and are not merged.
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.2))
    [zyx_crm] = _name_links(con, "crm", "Zyxtrol Holdings")
    [zyx_ap] = _name_links(con, "ap", "ZYXTROL HOLDINGS")
    assert zyx_crm[3] == zyx_ap[3] and zyx_crm[5] == zyx_ap[5] == "name"
    assert zyx_crm[4] == pytest.approx(_score(DECLARED_M, 2 / 22))
    crm_smith = _name_links(con, "crm", "John Smith")
    ap_smith = _name_links(con, "ap", "john smith")
    [(_t, _c, _r, own, score, match)] = [r for r in ap_smith if r[5] != "candidate"]
    # Alone in its hub row.
    assert (score, match) == (1.0, "exact")
    smith_hubs = {r[3] for r in crm_smith if r[5] != "candidate"}
    assert own not in smith_hubs and len(smith_hubs) == 7
    candidates = [r for r in ap_smith if r[5] == "candidate"]
    assert {r[3] for r in candidates} == smith_hubs
    assert all(r[4] == pytest.approx(_score(DECLARED_M, 8 / 22)) for r in candidates)
    assert all(r[4] < zyx_crm[4] for r in candidates)


def test_the_threshold_is_the_frequency_at_or_below_which_a_name_merges(con, common):
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.4))
    # 8/22 is at most 0.4: John Smith merges.
    assert len({r[3] for r in _links(con, "crm") if r[2] == "John Smith"}) == 1
    assert [r for r in _links(con, "crm") if r[5] == "candidate"] == []
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.3))
    assert (
        len({r[3] for r in _links(con, "crm") if r[2] == "John Smith" and r[5] != "candidate"}) == 7
    )


def test_the_weights_table_holds_each_domains_names_with_their_frequency(con, common):
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.2))
    [(norm,)] = con.execute(
        "SELECT DISTINCT norm_value FROM \"links_crm\" WHERE raw_value = 'John Smith'"
    ).fetchall()
    held = _weight(con, "crm", norm)
    assert (held.rows, held.total, held.m, held.m_pairs, held.merges) == (
        8,
        22,
        pytest.approx(DECLARED_M),
        0,
        False,
    )
    assert held.frequency == pytest.approx(8 / 22)
    assert held.weight == pytest.approx(__import__("math").log2(DECLARED_M / (8 / 22)))
    assert held.score == pytest.approx(_score(DECLARED_M, 8 / 22))
    # The contact list's names are the CRM's alone.
    person = con.execute(
        "SELECT COUNT(*) FROM \"weights_ap\" WHERE norm_value LIKE 'person%'"
    ).fetchone()
    assert person == (0,)


def test_a_near_miss_spelling_scores_in_its_band(con, common):
    con.execute("INSERT INTO vendors VALUES ('Zyxtrol Holding')")
    _refresh(con, common, entity=Entity(name="party", fuzzy_threshold=0.8))
    [(near, hub_name)] = con.execute(
        'SELECT l.norm_value, h.norm_name FROM "links_ap" l JOIN "hub_party" h '
        "ON h.hub_key = l.hub_key WHERE l.raw_value = 'Zyxtrol Holding' AND l.match = 'fuzzy'"
    ).fetchall()
    [fuzzy] = [r for r in _name_links(con, "ap", "Zyxtrol Holding") if r[5] == "fuzzy"]
    told = explain(near, hub_name, _weight(con, "crm", hub_name))
    assert told["band"] == "near_90"
    assert fuzzy[4] == pytest.approx(told["score"])
    assert told["score"] == pytest.approx(_score(DECLARED_M * 0.5, 2 / 23))


def test_the_explanation_lists_the_band_the_frequency_m_and_the_weight(con, common):
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.2))
    [(smith,)] = con.execute(
        "SELECT DISTINCT norm_value FROM \"links_crm\" WHERE raw_value = 'John Smith'"
    ).fetchall()
    told = explain(smith, smith, _weight(con, "crm", smith))
    assert told == {
        "a": smith,
        "b": smith,
        "band": "exact",
        "similarity": 1.0,
        "frequency": pytest.approx(8 / 22),
        "rows": 8,
        "total": 22,
        "m": pytest.approx(DECLARED_M),
        "m_declared": DECLARED_M,
        "m_pairs": 0,
        "weight": pytest.approx(__import__("math").log2(DECLARED_M * 22 / 8)),
        "score": pytest.approx(_score(DECLARED_M, 8 / 22)),
        "merges": False,
    }
    near = explain(smith + "e", smith, _weight(con, "crm", smith))
    assert (near["band"], near["merges"]) == ("near_90", False)
    assert near["m"] == pytest.approx(DECLARED_M * 0.5)


def test_m_is_estimated_from_the_rows_sharing_an_identifier(con):
    # Two pairs share an email; one agrees on the name, the other does not.
    con.execute("CREATE TABLE people (email VARCHAR, pname VARCHAR)")
    con.execute(
        "INSERT INTO people VALUES ('a@x.com', 'Ann Lee'), ('b@x.com', 'Bo Chan'), "
        "('c@x.com', 'Cy Dunn')"
    )
    con.execute("CREATE TABLE staff (email VARCHAR, sname VARCHAR)")
    con.execute("INSERT INTO staff VALUES ('a@x.com', 'Ann Lee'), ('b@x.com', 'Robert Chan')")
    groundings = [
        _g("crm", "people", "email", "identifier", "email_address"),
        _g("crm", "people", "pname", "name"),
        _g("hr", "staff", "email", "identifier", "email_address"),
        _g("hr", "staff", "sname", "name"),
    ]
    _refresh(con, groundings)
    [(ann,)] = con.execute(
        "SELECT DISTINCT norm_value FROM \"links_crm\" WHERE raw_value = 'Ann Lee'"
    ).fetchall()
    held = _weight(con, "crm", ann)
    assert held.m_pairs == 2
    assert held.m == pytest.approx((1 + DECLARED_M * 10) / (2 + 10))


def test_a_common_name_candidate_is_never_proposed_between_conflicting_rows(con):
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'John Smith'), ('LEI-2', 'John Smith')")
    con.execute("CREATE TABLE clients (cname VARCHAR)")
    con.execute("INSERT INTO clients VALUES ('John Smith')")
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
        _g("crm", "clients", "cname", "name"),
    ]
    _refresh(con, groundings, entity=Entity(name="party", name_frequency_threshold=0.5))
    one, two = _hub_of(con, "reg", "LEI-1"), _hub_of(con, "reg", "LEI-2")
    assert one != two
    candidates = [r for r in _links(con, "reg") if r[5] == "candidate"]
    # Each registry row is a candidate of the CRM's hub row only, never of the other's.
    assert {(r[3]) for r in candidates} == {_hub_of(con, "crm", "John Smith")}
    crm = [r for r in _links(con, "crm") if r[5] == "candidate"]
    assert {r[3] for r in crm} == {one, two}


def test_the_veto_still_wins_over_a_rare_shared_name(con, lei_rows):
    # Acme Corp is 2 of 5 name rows, under the threshold: the name would merge its rows, and
    # their different LEIs veto it.
    registry, _clients = lei_rows
    con.execute(
        "INSERT INTO registry VALUES ('LEI-7', 'Beta GmbH'), ('LEI-8', 'Gamma AG'), "
        "('LEI-9', 'Delta SA')"
    )
    _refresh(con, registry, entity=Entity(name="party", name_frequency_threshold=0.5))
    assert _hub_of(con, "reg", "LEI-1") != _hub_of(con, "reg", "LEI-2")
    [veto] = _vetoes(con, "reg")
    assert veto[1] == 0.0
    assert [r for r in _links(con, "reg") if r[5] == "candidate"] == []


def test_the_weight_statements_reach_trino_and_postgres():
    # REQ-2372: the name weights are ordinary SQL on every engine.
    entity = Entity(name="party", name_frequency_threshold=0.2, fuzzy_threshold=0.8)
    names = [_g("crm", "customers", "name", "name"), CRM_EMAIL]
    resolution = Resolution(entity, names, [], TARGETS, ["crm"], now="2026-12-02 10:00:00")
    plan = [*resolution.setup(), *finishing(resolution)]
    for dialect in ("trino", "postgres"):
        sql = transpiled(plan, dialect)
        assert any("LN(" in s.upper() and "frequency <= 0.2" in s for s in sql)
        assert any("'candidate'" in s for s in sql)


# -- blocking (REQ-2374) ---------------------------------------------------------------------------


@pytest.fixture
def blocked(con):
    """Acme Widgets in the CRM; Acme Widget and Acne Widgets (both similar enough to it) and
    Zenith Partners in AP."""
    con.execute("UPDATE customers SET name = 'Acme Widgets'")
    con.execute("CREATE TABLE vendors (vname VARCHAR)")
    con.execute("INSERT INTO vendors VALUES ('Acme Widget'), ('Acne Widgets'), ('Zenith Partners')")
    return [_g("crm", "customers", "name", "name"), _g("ap", "vendors", "vname", "name")]


def _fuzzy(con, domain):
    hubs = {h[0]: h[1] for h in _hub(con)}
    return sorted((r[2], hubs[r[3]]) for r in _links(con, domain) if r[5] == "fuzzy")


def _blocks(con, domain, entity="party"):
    return con.execute(
        "SELECT block_key, block_value, size, size_limit "
        f"FROM \"blocks_{domain}\" WHERE entity = '{entity}' ORDER BY block_key, block_value"
    ).fetchall()


def test_a_pair_sharing_no_block_is_never_compared(con, blocked):
    # Acne Widgets is as similar to Acme Widgets as Acme Widget is, but blocked by first word it
    # shares no block with it, so the pair is never compared.
    entity = Entity(name="party", fuzzy_threshold=0.8, blocking_keys=("first_token",))
    _refresh(con, blocked, entity=entity)
    assert _fuzzy(con, "ap") == [("Acme Widget", "Acme Widgets")]
    assert ("Acne Widgets", "Acme Widgets") not in _fuzzy(con, "ap")


def test_the_role_defaults_block_a_name_by_its_phonetic_key_and_first_word(con, blocked):
    # Acme and Acne sound alike (A25): with no declared keys, the phonetic key blocks all three
    # together, so each is compared with the other two; Zenith Partners with none of them.
    _refresh(con, blocked, entity=Entity(name="party", fuzzy_threshold=0.8))
    assert _fuzzy(con, "ap") == [
        ("Acme Widget", "Acme Widgets"),
        ("Acme Widget", "Acne Widgets"),
        ("Acne Widgets", "Acme Widget"),
        ("Acne Widgets", "Acme Widgets"),
    ]


def test_a_block_past_the_limit_is_reported_and_never_compared(con, blocked):
    con.execute("INSERT INTO vendors VALUES ('Acme Widgetz')")
    entity = Entity(
        name="party", fuzzy_threshold=0.8, blocking_keys=("first_token",), block_size_limit=2
    )
    _refresh(con, blocked, entity=entity)
    # Three rows begin with acme: the block is past the limit of 2, so none of it is compared.
    assert _fuzzy(con, "ap") == []
    assert _fuzzy(con, "crm") == []
    # It is listed with its key and size in each domain holding a row of it; the blocks within
    # the limit are not.
    assert _blocks(con, "ap") == [("first_token", "acme", 3, 2)]
    assert _blocks(con, "crm") == [("first_token", "acme", 3, 2)]


def test_a_block_at_the_limit_is_compared_and_not_reported(con, blocked):
    entity = Entity(
        name="party", fuzzy_threshold=0.8, blocking_keys=("first_token",), block_size_limit=2
    )
    _refresh(con, blocked, entity=entity)
    assert _fuzzy(con, "ap") == [("Acme Widget", "Acme Widgets")]
    assert _blocks(con, "ap") == []


def test_an_over_limit_block_leaves_another_keys_small_block_compared(con, blocked):
    # Limit 2: the acme block (Acme Widgets, Acme Widget, Acme Widgetz) is past it; the widgets
    # block (Acme Widgets, Acne Widgets) is within it, so only that pair is compared.
    con.execute("INSERT INTO vendors VALUES ('Acme Widgetz')")
    entity = Entity(
        name="party",
        fuzzy_threshold=0.8,
        blocking_keys=("first_token", "last_token"),
        block_size_limit=2,
    )
    _refresh(con, blocked, entity=entity)
    assert _fuzzy(con, "ap") == [("Acne Widgets", "Acme Widgets")]
    assert _fuzzy(con, "crm") == [("Acme Widgets", "Acne Widgets")]
    assert _blocks(con, "ap") == [("first_token", "acme", 3, 2)]


def test_a_closed_entitys_unmatched_row_takes_its_best_candidate_within_its_blocks(con, reference):
    con.execute("INSERT INTO crm VALUES ('Betta AG', 'Germany')")
    entity = Entity("party", identifier_rules=WITH_QID, canonical=CANONICAL, closed=True)
    _refresh(con, reference, entity=entity)
    hubs = _by_display(con)
    crm = {r[2]: r for r in _links(con, "crm") if r[1] == "cname"}
    # Betta sounds as Beta does (B3): its best candidate is Beta GmbH's hub row, scored.
    _t, _c, _raw, candidate, score, match = crm["Betta AG"]
    assert (candidate, match) == (hubs["Beta GmbH"][0], "unmatched")
    assert 0 < score < 1
    # Delta shares no block with any canonical row: it is listed, with no candidate.
    assert crm["Delta LLC"][3:] == (None, None, "unmatched")


def test_an_identifier_prefix_blocks_rows_by_their_identifiers(con):
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('5493001KJTIIGC8Y1R12', 'Acme Widgets')")
    con.execute("CREATE TABLE clients (lei VARCHAR, cname VARCHAR)")
    con.execute(
        "INSERT INTO clients VALUES ('5493001KJTIIGC8Y1R99', 'Zcme Widgets'), "
        "('9695001KJTIIGC8Y1R12', 'Acme Widgetz')"
    )
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei"),
        _g("reg", "registry", "legal_name", "name"),
        _g("crm", "clients", "lei", "identifier", "lei"),
        _g("crm", "clients", "cname", "name"),
    ]
    entity = Entity(name="party", fuzzy_threshold=0.8, blocking_keys=("identifier_prefix:lei:4",))
    _refresh(con, groundings, entity=entity)
    # Only the two 5493 rows share a block; Acme Widgetz, as similar, holds another prefix.
    assert _fuzzy(con, "reg") == [("Acme Widgets", "Zcme Widgets")]
    assert _fuzzy(con, "crm") == [("Zcme Widgets", "Acme Widgets")]


def test_turning_fuzzy_matching_off_clears_the_reported_blocks(con, blocked):
    con.execute("INSERT INTO vendors VALUES ('Acme Widgetz')")
    limited = dict(blocking_keys=("first_token",), block_size_limit=2)
    _refresh(con, blocked, entity=Entity(name="party", fuzzy_threshold=0.8, **limited))
    assert _blocks(con, "ap") != []
    _refresh(con, blocked, entity=Entity(name="party", **limited))
    assert _blocks(con, "ap") == []


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Robert", "r163"),
        ("Rupert", "r163"),
        ("Ashcraft", "a261"),
        ("Tymczak", "t522"),
        ("Acme", "a25"),
        ("Acne", "a25"),
        ("Lee", "l"),
    ],
)
def test_the_phonetic_key_codes_a_name_by_sound(con, name, key):
    [(got,)] = con.execute(transpiled([query([phonetic_expr(lit(name))])], "duckdb")[0]).fetchall()
    assert got == key


def test_a_blocking_key_is_parsed_and_an_unknown_one_refused_by_name():
    assert parse_key("prefix:3").length == 3
    lei = parse_key("identifier_prefix:lei:4")
    assert (lei.role, lei.kind, lei.length) == ("identifier", "lei", 4)
    for bad in ("prefix", "prefix:0", "prefix:x", "soundex", "identifier_prefix:4", ""):
        with pytest.raises(EntityRefused) as refused:
            parse_key(bad)
        assert refused.value.code == "entity.bad_blocking_key"
    with pytest.raises(EntityRefused) as empty:
        validate_keys([])
    assert empty.value.code == "entity.no_blocking_keys"
    assert validate_keys(["phonetic", "phonetic", "prefix:2"]) == ("phonetic", "prefix:2")


def test_the_role_defaults_are_the_names_keys_and_none_for_identifiers():
    assert [k.spec for k in effective_keys(None, ["identifier", "name"])] == [
        "phonetic",
        "first_token",
    ]
    # REQ-2281 (amended 2026-12-02): the roles are name, identifier and attribute.
    assert effective_keys(None, ["identifier", "attribute"]) == []
    assert [k.spec for k in effective_keys(("prefix:2",), ["name"])] == ["prefix:2"]


def test_the_blocking_statements_reach_trino_and_postgres():
    # REQ-2374: blocking is ordinary SQL on the serving engine: an equi-join and a HAVING.
    entity = Entity(
        name="party",
        fuzzy_threshold=0.8,
        blocking_keys=("phonetic", "first_token", "last_token", "prefix:3"),
        block_size_limit=50,
    )
    names = [_g("crm", "customers", "name", "name"), CRM_EMAIL]
    resolution = Resolution(entity, names, [], TARGETS, ["crm"], now="2026-12-02 10:00:00")
    plan = [*resolution.setup(), *finishing(resolution)]
    for dialect in ("trino", "postgres"):
        sql = transpiled(plan, dialect)
        assert any("HAVING COUNT(*) <= 50" in s for s in sql)
        assert any("HAVING COUNT(*) > 50" in s for s in sql)
        assert all("'g'" not in s for s in sql) or dialect == "postgres"


# -- REQ-2281 (amended 2026-12-04): deterministic methods first, fuzzy last -----------------------
#
# Resolution is a ladder: (1) identity relationships, (2) crosswalks, (3) global identifiers,
# (4) an authoritative key, (5) exact normalized names and aliases; a record a rung resolves is
# offered to no later rung and is never a fuzzy candidate; only records no rung resolves reach (6)
# probabilistic matching.


def _people(con, table: str, rows: list[tuple]) -> None:
    con.execute(f'CREATE TABLE "{table}" (id INTEGER, pname VARCHAR, email VARCHAR, lei VARCHAR)')
    for row in rows:
        con.execute(f'INSERT INTO "{table}" VALUES (?, ?, ?, ?)', list(row))


def _p(domain, table, column, role, key_space=None, **kw) -> Grounding:
    return _g(domain, table, column, role, key_space, key_columns=("id",), **kw)


def test_rung_1_an_identity_relationship_resolves_its_rows_and_no_later_rung_sees_them(con):
    # Two CRM people named Acme Corp, each joined by an identity relationship to a note row of
    # their own: rung 1 resolves each pair, so the equal names (rung 5) never merge them.
    _people(con, "persons", [(1, "Acme Corp", None, None), (2, "Acme Corp", None, None)])
    con.execute("CREATE TABLE notes (id INTEGER, person_id INTEGER, note VARCHAR)")
    con.execute("INSERT INTO notes VALUES (10, 1, 'first'), (11, 2, 'second')")
    space = "persons.id"
    groundings = [
        _p("crm", "persons", "pname", "name", locators=(("id", space),)),
        _p(
            "crm",
            "notes",
            "note",
            "attribute",
            "note",
            survivorship="most_complete",
            locators=(("person_id", space),),
        ),
    ]
    _refresh(con, groundings)
    assert len(_hub(con)) == 2
    # Each note is an attribute of its own person's hub row (an attribute is never a link,
    # REQ-2281 amended 2026-12-07); each person's name links exactly.
    notes = {v: key for key, _k, v, _ref, _why in _values(con, "attribute")}
    assert notes["first"] != notes["second"]
    assert {(r[1], r[5]) for r in _links(con, "crm")} == {("pname", "exact")}
    assert {r[3] for r in _links(con, "crm")} == set(notes.values())


def test_rung_2_a_crosswalk_ties_key_spaces_and_no_later_rung_sees_its_rows(con):
    # Each CRM person is crosswalked to an LEI; GLEIF's records join the crosswalked hub rows
    # through their LEIs (a later rung reaching a resolved hub row), and the two people, resolved
    # by the crosswalk, never merge on their equal names.
    _people(con, "persons", [(1, "Acme Corp", None, None), (2, "Acme Corp", None, None)])
    con.execute("CREATE TABLE xwalk (crm_id INTEGER, lei VARCHAR)")
    con.execute("INSERT INTO xwalk VALUES (1, 'LEI-1'), (2, 'LEI-2')")
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO gleif VALUES ('LEI-1', 'Acme Corp'), ('LEI-2', 'Acme Corp')")
    space = "persons.id"
    groundings = [
        _p("crm", "persons", "pname", "name", locators=(("id", space),)),
        _g("mdm", "xwalk", "lei", "identifier", "lei", locators=(("crm_id", space),)),
        _g("ref", "gleif", "lei", "identifier", "lei"),
        _g("ref", "gleif", "legal_name", "name"),
    ]
    _refresh(con, groundings)
    assert len(_hub(con)) == 2
    one, two = _hub_of(con, "ref", "LEI-1"), _hub_of(con, "ref", "LEI-2")
    assert one != two
    assert {r[3] for r in _links(con, "mdm") if r[2] == "LEI-1"} == {one}
    assert {r[3] for r in _links(con, "mdm") if r[2] == "LEI-2"} == {two}
    assert {r[3] for r in _links(con, "crm")} == {one, two}


def test_rung_3_an_identifier_resolves_its_rows_and_no_later_rung_sees_them(con):
    # The CRM and HR rows share an email; AP's and GLEIF's share an LEI. Each pair is one hub row
    # by its identifier, and the name all four hold never merges the two (different domains and
    # kinds, so no veto is involved).
    _people(con, "people", [(1, "Acme Corp", "a@x.com", None)])
    _people(con, "staff", [(1, "ACME CORP", "A@X.COM", None)])
    _people(con, "suppliers", [(1, "Acme Corp", None, "LEI-9")])
    _people(con, "lei_records", [(1, "Acme Corp", None, "LEI-9")])
    groundings = [
        _p("crm", "people", "email", "identifier", "email_address"),
        _p("crm", "people", "pname", "name"),
        _p("hr", "staff", "email", "identifier", "email_address"),
        _p("hr", "staff", "pname", "name"),
        _p("ap", "suppliers", "lei", "identifier", "lei"),
        _p("ap", "suppliers", "pname", "name"),
        _p("ref", "lei_records", "lei", "identifier", "lei"),
        _p("ref", "lei_records", "pname", "name"),
    ]
    _refresh(con, groundings)
    assert len(_hub(con)) == 2
    by_email = _hub_of(con, "crm", "a@x.com")
    by_lei = _hub_of(con, "ap", "LEI-9")
    assert by_email != by_lei
    assert _hub_of(con, "hr", "A@X.COM") == by_email
    assert _hub_of(con, "ref", "LEI-9") == by_lei


def test_rung_5_equal_names_resolve_and_only_the_unresolved_row_is_a_fuzzy_candidate(con):
    # The CRM and AP rows share a normalized name: resolved at rung 5, neither is ever a fuzzy
    # candidate. HR's near spelling no rung resolves, so it alone reaches probabilistic matching.
    _people(con, "people", [(1, "Acme Widgets", None, None)])
    _people(con, "suppliers", [(1, "acme widgets", None, None)])
    _people(con, "staff", [(1, "Acme Widget", None, None)])
    groundings = [
        _p("crm", "people", "pname", "name"),
        _p("ap", "suppliers", "pname", "name"),
        _p("hr", "staff", "pname", "name"),
    ]
    _refresh(con, groundings, entity=Entity(name="party", fuzzy_threshold=0.8))
    hubs = _by_display(con)
    assert set(hubs) == {"Acme Widgets", "Acme Widget"}
    assert _hub_of(con, "crm", "Acme Widgets") == _hub_of(con, "ap", "acme widgets")
    assert _fuzzy(con, "crm") == []
    assert _fuzzy(con, "ap") == []
    assert _fuzzy(con, "hr") == [("Acme Widget", "Acme Widgets")]


def test_a_row_an_identifier_resolved_is_never_a_fuzzy_candidate(con):
    _people(con, "people", [(1, "Acme Widgets", "a@x.com", None)])
    _people(con, "staff", [(1, "Acme Widgets", "a@x.com", None)])
    _people(con, "suppliers", [(1, "Acme Widget", None, None)])
    groundings = [
        _p("crm", "people", "email", "identifier", "email_address"),
        _p("crm", "people", "pname", "name"),
        _p("hr", "staff", "email", "identifier", "email_address"),
        _p("hr", "staff", "pname", "name"),
        _p("ap", "suppliers", "pname", "name"),
    ]
    _refresh(con, groundings, entity=Entity(name="party", fuzzy_threshold=0.8))
    assert _fuzzy(con, "crm") == []
    assert _fuzzy(con, "hr") == []
    assert _fuzzy(con, "ap") == [("Acme Widget", "Acme Widgets")]


def test_only_unresolved_rows_are_candidates_of_a_name_too_common_to_merge(con, common):
    # Two rows sharing an email are resolved at rung 3; their name is too common to merge, yet
    # neither becomes a scored candidate. The unresolved John Smiths still do.
    _people(con, "people", [(1, "John Smith", "js@x.com", None)])
    _people(con, "staff", [(1, "John Smith", "js@x.com", None)])
    groundings = [
        *common,
        _p("hr", "people", "email", "identifier", "email_address"),
        _p("hr", "people", "pname", "name"),
        _p("pay", "staff", "email", "identifier", "email_address"),
        _p("pay", "staff", "pname", "name"),
    ]
    _refresh(con, groundings, entity=Entity(name="party", name_frequency_threshold=0.2))
    resolved = _hub_of(con, "hr", "js@x.com")
    assert _hub_of(con, "pay", "js@x.com") == resolved
    assert [r for r in _links(con, "hr") if r[5] == "candidate"] == []
    assert [r for r in _links(con, "pay") if r[5] == "candidate"] == []
    ap_candidates = {r[3] for r in _links(con, "ap") if r[5] == "candidate"}
    assert resolved in ap_candidates


def test_a_closed_entitys_row_links_by_its_earliest_rung(con):
    # The filing reaches LEI-2's canonical hub row through an identity relationship (rung 1) and
    # LEI-1's through its LEI (rung 3): it links by the earlier rung.
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Alpha'), ('LEI-2', 'Beta')")
    con.execute("CREATE TABLE returns (rid INTEGER, reg_lei VARCHAR, lei VARCHAR)")
    con.execute("INSERT INTO returns VALUES (1, 'LEI-2', 'LEI-1')")
    space = "registry.lei"
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei", locators=(("lei", space),)),
        _g("reg", "registry", "legal_name", "name", locators=(("lei", space),)),
        _g(
            "tax",
            "returns",
            "lei",
            "identifier",
            "lei",
            key_columns=("rid",),
            locators=(("reg_lei", space),),
        ),
    ]
    entity = Entity("party", canonical=("registry.lei",), closed=True)
    _refresh(con, groundings, entity=entity)
    [link] = _links(con, "tax")
    assert link[3] == _hub_of(con, "reg", "LEI-2")
    assert link[5] == "exact"


# -- REQ-2281 (amended 2026-12-04, A HIGHER-CONFIDENCE MATCH IS FINAL; THE RUNG IS RECORDED) -------
#
# Each link stores the rung that resolved its record beside its score: an identifier (with its key
# space), a row locator (identity relationship or crosswalk, with its space), an authoritative key
# (with its table), a name match or a probabilistic match; a record alone in its hub row is
# unresolved. An exact identifier match is told from an exact name match by its rung.


def _rungs(con, domain, entity="party"):
    return con.execute(
        "SELECT source_column, raw_value, match, rung, rung_key_space "
        f"FROM \"links_{domain}\" WHERE entity = '{entity}' ORDER BY source_column, raw_value, "
        "match, rung"
    ).fetchall()


def _every_link_has_a_rung(con, *domains):
    for d in domains:
        [(missing,)] = con.execute(
            f'SELECT COUNT(*) FROM "links_{d}" WHERE rung IS NULL'
        ).fetchall()
        assert missing == 0, d


def test_a_row_locator_records_the_locator_rung_and_its_space(con):
    _people(con, "persons", [(1, "Acme Corp", None, None), (2, "Acme Corp", None, None)])
    con.execute("CREATE TABLE notes (id INTEGER, person_id INTEGER, note VARCHAR)")
    con.execute("INSERT INTO notes VALUES (10, 1, 'first'), (11, 2, 'second')")
    space = "persons.id"
    groundings = [
        _p("crm", "persons", "pname", "name", locators=(("id", space),)),
        _p(
            "crm",
            "notes",
            "note",
            "attribute",
            "note",
            survivorship="most_complete",
            locators=(("person_id", space),),
        ),
    ]
    _refresh(con, groundings)
    assert {r[3:] for r in _rungs(con, "crm")} == {("locator", space)}


def test_a_crosswalk_records_the_locator_rung_and_its_other_key_space_the_identifier_rung(con):
    _people(con, "persons", [(1, "Acme Corp", None, None), (2, "Acme Corp", None, None)])
    con.execute("CREATE TABLE xwalk (crm_id INTEGER, lei VARCHAR)")
    con.execute("INSERT INTO xwalk VALUES (1, 'LEI-1'), (2, 'LEI-2')")
    con.execute("CREATE TABLE gleif (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO gleif VALUES ('LEI-1', 'Acme Corp'), ('LEI-2', 'Acme Corp')")
    space = "persons.id"
    groundings = [
        _p("crm", "persons", "pname", "name", locators=(("id", space),)),
        _g("mdm", "xwalk", "lei", "identifier", "lei", locators=(("crm_id", space),)),
        _g("ref", "gleif", "lei", "identifier", "lei"),
        _g("ref", "gleif", "legal_name", "name"),
    ]
    _refresh(con, groundings)
    assert {r[3:] for r in _rungs(con, "crm")} == {("locator", space)}
    assert {r[3:] for r in _rungs(con, "mdm")} == {("locator", space)}
    assert {r[3:] for r in _rungs(con, "ref")} == {("identifier", "lei")}


def test_an_identifier_records_the_identifier_rung_naming_its_key_space(con):
    _people(con, "people", [(1, "Acme Corp", "a@x.com", None)])
    _people(con, "staff", [(1, "ACME CORP", "A@X.COM", None)])
    _people(con, "suppliers", [(1, "Acme Corp", None, "LEI-9")])
    _people(con, "lei_records", [(1, "Acme Corp", None, "LEI-9")])
    groundings = [
        _p("crm", "people", "email", "identifier", "email_address"),
        _p("crm", "people", "pname", "name"),
        _p("hr", "staff", "email", "identifier", "email_address"),
        _p("hr", "staff", "pname", "name"),
        _p("ap", "suppliers", "lei", "identifier", "lei"),
        _p("ap", "suppliers", "pname", "name"),
        _p("ref", "lei_records", "lei", "identifier", "lei"),
        _p("ref", "lei_records", "pname", "name"),
    ]
    _refresh(con, groundings)
    for d in ("crm", "hr"):
        assert {r[3:] for r in _rungs(con, d)} == {("identifier", "email_address")}
    for d in ("ap", "ref"):
        assert {r[3:] for r in _rungs(con, d)} == {("identifier", "lei")}


def test_an_exact_identifier_match_is_told_from_an_exact_name_match(con):
    # The CRM and HR rows are one hub row by their email, the AP and Ref rows by their equal
    # name: the rung each link records tells the identifier match from the name match.
    _people(con, "people", [(1, "Alpha", "a@x.com", None)])
    _people(con, "staff", [(1, "Beta", "a@x.com", None)])
    _people(con, "suppliers", [(1, "Gamma", None, None)])
    _people(con, "lei_records", [(1, "gamma", None, None)])
    groundings = [
        _p("crm", "people", "email", "identifier", "email_address"),
        _p("hr", "staff", "email", "identifier", "email_address"),
        _p("ap", "suppliers", "pname", "name"),
        _p("ref", "lei_records", "pname", "name"),
    ]
    _refresh(con, groundings)
    assert _rungs(con, "crm") == [("email", "a@x.com", "exact", "identifier", "email_address")]
    [(column, raw, _match, rung, space)] = _rungs(con, "ap")
    assert (column, raw, rung, space) == ("pname", "Gamma", "name", None)


def test_equal_names_record_the_name_rung_and_the_rest_unresolved_or_probabilistic(con):
    _people(con, "people", [(1, "Acme Widgets", None, None)])
    _people(con, "suppliers", [(1, "acme widgets", None, None)])
    _people(con, "staff", [(1, "Acme Widget", None, None)])
    groundings = [
        _p("crm", "people", "pname", "name"),
        _p("ap", "suppliers", "pname", "name"),
        _p("hr", "staff", "pname", "name"),
    ]
    _refresh(con, groundings, entity=Entity(name="party", fuzzy_threshold=0.8))
    assert {r[2:] for r in _rungs(con, "crm")} == {("name", "name", None)}
    assert {r[2:] for r in _rungs(con, "ap")} == {("name", "name", None)}
    # HR's row no rung resolved: its own link is unresolved, its fuzzy candidate probabilistic.
    assert {r[2:] for r in _rungs(con, "hr")} == {
        ("exact", "unresolved", None),
        ("fuzzy", "probabilistic", None),
    }


def test_a_name_too_common_to_merge_is_a_probabilistic_candidate(con, common):
    _refresh(con, common, entity=Entity(name="party", name_frequency_threshold=0.2))
    rungs = {(r[2], r[3]) for d in ("crm", "ap") for r in _rungs(con, d)}
    assert ("candidate", "probabilistic") in rungs
    assert all(rung == "probabilistic" for match, rung in rungs if match == "candidate")


def test_a_closed_entitys_row_records_the_earliest_rung_it_linked_by(con):
    con.execute("CREATE TABLE registry (lei VARCHAR, legal_name VARCHAR)")
    con.execute("INSERT INTO registry VALUES ('LEI-1', 'Alpha'), ('LEI-2', 'Beta')")
    con.execute("CREATE TABLE returns (rid INTEGER, reg_lei VARCHAR, lei VARCHAR)")
    con.execute("INSERT INTO returns VALUES (1, 'LEI-2', 'LEI-1'), (2, NULL, 'LEI-1')")
    space = "registry.lei"
    groundings = [
        _g("reg", "registry", "lei", "identifier", "lei", locators=(("lei", space),)),
        _g("reg", "registry", "legal_name", "name", locators=(("lei", space),)),
        _g(
            "tax",
            "returns",
            "lei",
            "identifier",
            "lei",
            key_columns=("rid",),
            locators=(("reg_lei", space),),
        ),
    ]
    entity = Entity("party", canonical=("registry.lei",), closed=True)
    _refresh(con, groundings, entity=entity)
    # Return 1 reaches LEI-2 through the identity relationship first; return 2 reaches LEI-1
    # through its LEI alone.
    rungs = con.execute('SELECT rung, rung_key_space FROM "links_tax" ORDER BY rung').fetchall()
    assert rungs == [("identifier", "lei"), ("locator", space)]


def test_a_closed_entitys_unmatched_row_is_probabilistic_with_a_candidate_else_unresolved(
    con, reference
):
    con.execute("INSERT INTO crm VALUES ('Betta AG', 'Germany')")
    entity = Entity("party", identifier_rules=WITH_QID, canonical=CANONICAL, closed=True)
    _refresh(con, reference, entity=entity)
    rungs = {r[1]: r[2:] for r in _rungs(con, "crm") if r[0] == "cname"}
    assert rungs["Betta AG"] == ("unmatched", "probabilistic", None)
    assert rungs["Delta LLC"] == ("unmatched", "unresolved", None)
    assert rungs["ALPHABET INC"] == ("name", "name", None)
    # The canonical rows sharing an LEI are resolved by it; Beta GmbH and Gamma Corp stand alone.
    ref = {r[1]: r[3:] for r in _rungs(con, "ref") if r[0] in ("legal_name", "label")}
    assert ref["Alphabet Inc."] == ref["Alphabet"] == ("identifier", "lei")
    assert ref["Beta GmbH"] == ref["Gamma Corp"] == ("unresolved", None)


def test_every_link_records_a_rung(con, common):
    entity = Entity(name="party", name_frequency_threshold=0.2, fuzzy_threshold=0.5)
    _refresh(con, common, entity=entity)
    _every_link_has_a_rung(con, "crm", "ap")


@pytest.mark.parametrize("own", [False, True])
def test_a_name_a_stewards_alias_alone_gives_an_alias_is_listed_as_the_stewards(con, own):
    """REQ-2281 (amended 2026-12-23): a column alias's name is its row's own, or the one a
    steward's alias says that stands for, which only its source tells; one another row holding the
    alias has as its own is no alias's."""
    from provisa.entities.build import alias_side

    full = "International Business Machines"
    _companies(con, rows=[("IBM", "BB"), ("Big Board", "BB"), *([(full, "BB")] if own else [])])
    _buyers(con, full)
    _refresh(con, _alias_groundings(), entity=Entity(name="party", aliases={"ibm": full.lower()}))
    rows = con.execute(
        "SELECT canonical, source_ref FROM \"aliases_crm\" WHERE entity = 'party'"
    ).fetchall()
    assert {name: alias_side(ref) for name, ref in rows} == {
        "big board": None,
        full.lower(): None if own else STEWARDS_ALIAS,
    }
