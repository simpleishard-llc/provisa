# Copyright (c) 2026 Kenneth Stott
# Canary: a0575544-9b57-41a5-8434-46b759cb22cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 GOVERNANCE: a reader sees a domain's links only by reading that domain's link table;
column visibility on an input column applies to the links drawn from it; references in domains
the reader cannot read show as a count, or not at all when the entity's disclosure hides them."""

# Requirements: REQ-2281

from __future__ import annotations

from provisa.entities.references import Link, references

CRM = Link("crm", "customers", "email", "Bob@X.com", "k1", 1.0, "identifier", "email_address")
BILLING = Link(
    "billing", "accounts", "email", "bob@x.com", "k1", 1.0, "identifier", "email_address"
)


def _sees_all(_d: str, _t: str, _c: str) -> bool:
    return True


def test_a_reader_of_one_domain_sees_one_reference_and_a_count_of_one_more():
    seen = references(
        [CRM, BILLING],
        reads_domain=lambda d: d == "crm",
        sees_column=_sees_all,
        disclosure="count",
    )
    assert seen.grouped == {"crm": {"customers": {"email": [CRM]}}}
    assert seen.hidden_count == 1


def test_hidden_disclosure_shows_not_even_the_count():
    seen = references(
        [CRM, BILLING],
        reads_domain=lambda d: d == "crm",
        sees_column=_sees_all,
        disclosure="hidden",
    )
    assert seen.grouped == {"crm": {"customers": {"email": [CRM]}}}
    assert seen.hidden_count is None


def test_a_link_from_a_column_the_reader_cannot_see_is_not_shown():
    seen = references(
        [CRM, BILLING],
        reads_domain=lambda _d: True,
        sees_column=lambda _d, t, _c: t != "accounts",
        disclosure="count",
    )
    assert seen.grouped == {"crm": {"customers": {"email": [CRM]}}}
    assert seen.hidden_count == 0


def test_a_reader_of_every_domain_sees_every_reference_grouped():
    seen = references(
        [CRM, BILLING], reads_domain=lambda _d: True, sees_column=_sees_all, disclosure="count"
    )
    assert set(seen.grouped) == {"crm", "billing"}
    assert seen.hidden_count == 0


def test_a_column_is_judged_in_its_own_domain():
    # Two domains may each hold a table of one name: the column is the domain's.
    seen = references(
        [
            CRM,
            Link(
                "billing",
                "customers",
                "email",
                "bob@x.com",
                "k1",
                1.0,
                "identifier",
                "email_address",
            ),
        ],
        reads_domain=lambda _d: True,
        sees_column=lambda d, _t, _c: d == "crm",
        disclosure="count",
    )
    assert set(seen.grouped) == {"crm"}


def test_a_domains_links_are_read_from_its_link_table_by_the_readers_query():
    from provisa.entities.references import link_read_sql

    assert link_read_sql("o'brien", "crm") == (
        "SELECT source_table, source_column, raw_value, hub_key, score, rung, rung_key_space "
        "FROM crm.crm_entity_links "
        # REQ-2281 (amended 2026-12-01): an attribute is carried, and an unmatched row is listed
        # apart; neither is a reference.
        "WHERE entity = 'o''brien' AND (role <> 'attribute' AND match IN ('exact', 'name', "
        "'candidate', 'fuzzy')) ORDER BY source_table, raw_value"
    )


async def test_each_readable_domains_links_are_read_through_the_governed_pipeline_as_the_reader(
    monkeypatch,
):
    from types import SimpleNamespace

    from provisa.api import _entity_tables
    from provisa.pgwire import _pipeline

    governed: list[tuple[str, str]] = []

    async def govern(sql, role_id):
        governed.append((sql, role_id))
        return sql

    async def execute(plan):
        masked = "****" if "crm.crm_entity_links" in plan else "bob@x.com"
        return SimpleNamespace(
            rows=[("customers", "email", masked, "k1", 1, "identifier", "email_address")]
        )

    monkeypatch.setattr(_pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    links = await _entity_tables.governed_links("party", ["billing", "crm"], "masked")
    assert [role for _sql, role in governed] == ["masked", "masked"]
    assert links == [
        Link(
            "billing", "customers", "email", "bob@x.com", "k1", 1.0, "identifier", "email_address"
        ),
        Link("crm", "customers", "email", "****", "k1", 1.0, "identifier", "email_address"),
    ]
