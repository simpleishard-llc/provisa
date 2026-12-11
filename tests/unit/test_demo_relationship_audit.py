# Copyright (c) 2026 Kenneth Stott
# Canary: 4ed121c3-6679-4da8-b3bd-a73e4e367618
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The shipped demos' relationships as the 2026-12-10 audit found them in their data (REQ-2371:
identity, lookup, hierarchical or related; Cardinality: one-to-one when neither end repeats).

Each corrected relationship is pinned with the evidence that decided it, read from the demo's own
stores on an isolated instance: a column that cannot repeat on either end is one-to-one, and two
rows naming the same thing in two places are an identity. A demo config is a model a steward
confirmed, so a kind or cardinality its data contradicts teaches the wrong inference."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_CONFIGS = sorted(
    str(p.relative_to(_REPO))
    for p in [
        *(_REPO / "config").glob("provisa*.yaml"),
        *(_REPO / "demo" / "named").glob("*/config.yaml"),
        *(_REPO / "demo" / "sources").glob("*/fragment.yaml"),
    ]
)

# (config, relationship id) -> (cardinality, relation_kind), each with the evidence that set it.
_AUDITED: dict[tuple[str, str], tuple[str, str]] = {
    # accounts.CustomerNumber__c: 240 rows, 240 distinct; customers.id the key. Each Salesforce
    # account is the order system's customer (IS_CUSTOMER): the same company in two places.
    ("demo/named/dataroom/config.yaml", "account-to-customer"): ("one-to-one", "identity"),
    # xref.system_key: 112 rows, 112 distinct; each hub link is the system's own record, as
    # hub-link-to-record already states on the same column.
    ("demo/named/customer360/config.yaml", "link-to-account"): ("one-to-one", "identity"),
    ("demo/named/customer360/config.yaml", "link-to-company"): ("one-to-one", "identity"),
    ("demo/named/customer360/config.yaml", "link-to-stripe-customer"): ("one-to-one", "identity"),
    # ref.gleif_cik_mapping: 4906 rows, 4906 distinct LEIs (its key): one SEC filer per entity.
    ("demo/named/gleif/config.yaml", "entity-sec-filer"): ("one-to-one", "identity"),
    # view_families groups by parent_lei: 28050 rows, 28050 distinct; a family is its parent's.
    ("demo/named/gleif/config.yaml", "family-to-parent"): ("one-to-one", "identity"),
    # GLEIF parents: a child has one direct parent, declared child to parent through the parents
    # junction (REQ-2371, 2026-12-10): hierarchical.
    ("demo/named/gleif/config.yaml", "entity-parent-of"): ("many-to-one", "hierarchical"),
    # ULTIMATE_PARENT_OF is a closure, not walkable: stays related.
    ("demo/named/gleif/config.yaml", "entity-ultimate-parent-of"): ("one-to-many", "related"),
    # owner_company and owner_group are each keyed by the owner's LEI: one group per owner.
    ("demo/named/groupexposure/config.yaml", "company-to-group"): ("one-to-one", "identity"),
    # ratings_by_product is a $group by product_id: one row per product.
    ("demo/named/reviews/config.yaml", "ratings-of-product"): ("one-to-one", "identity"),
    # view_dim_customer keeps ROW_NUMBER() OVER (PARTITION BY customer_hk) = 1: one per hub row.
    ("demo/named/datavault/config.yaml", "customer-now"): ("one-to-one", "identity"),
    # view_customers_with_5xx groups by c.id; view_viewed_not_bought is one row per product.
    ("demo/named/weblogs/config.yaml", "erroring-customer"): ("one-to-one", "identity"),
    ("demo/named/weblogs/config.yaml", "unbought-product"): ("one-to-one", "identity"),
    # view_team_names is SELECT DISTINCT name; country_alias returns one row per name (237 rows,
    # 237 distinct names in its replica).
    ("demo/named/worldcup/config.yaml", "name-matched"): ("one-to-one", "identity"),
    # desk_reviewer (desk, reviewer): 6 desks, 6 rows, every employee's desk among them; the
    # reviewer is a value of the desk.
    ("demo/named/insider/config.yaml", "employee-reviewer"): ("many-to-one", "lookup"),
    # settlement_rules is keyed by market (4 rows, 4 markets): a market's settlement rules.
    ("demo/named/affirmation/config.yaml", "status-rule"): ("many-to-one", "lookup"),
    ("demo/named/affirmation/config.yaml", "queue-rule"): ("many-to-one", "lookup"),
}


# Containment is hierarchical (REQ-2371, amended 2026-12-10): the one side contains the many side.
# (config, relationship id) -> why the many side is contained by the one.
_CONTAINMENT: dict[tuple[str, str], str] = {
    ("demo/named/agentdata/config.yaml", "item-to-order"): "an order's line items",
    ("demo/named/hasuramigration/config.yaml", "orders.items"): "an order's line items",
    ("demo/named/hasuramigration/config.yaml", "order_items.order"): "an order's line items",
    ("demo/named/storefront/config.yaml", "order-to-items"): "an order's line items",
    ("demo/named/testdata/config.yaml", "item-order"): "an order's line items",
    ("demo/named/weblogs/config.yaml", "item-to-order"): "an order's line items",
    ("demo/named/perf/config.yaml", "bench-orders-items"): "an order's line items",
    ("demo/named/perf/config.yaml", "bench-orders-events"): "an order's own events",
    ("demo/named/sonnets/config.yaml", "line-in-sonnet"): "a sonnet's lines",
    ("demo/named/agriculture/config.yaml", "farm-to-county"): "a county's farms",
    # A record located in a geography is contained by it (REQ-2371, amended 2026-12-10).
    ("demo/named/insurance/config.yaml", "policy-to-county"): "a county's policies",
    (
        "demo/named/insurance/config.yaml",
        "county-to-storm-damage",
    ): "a county's storm damage records",
    ("demo/named/opioids/config.yaml", "allocation-to-county"): "a county's opioid allocations",
    ("demo/named/agriculture/config.yaml", "county-to-market-losses"): "a county's crop losses",
    ("demo/named/agriculture/config.yaml", "county-to-weather"): "a county's daily weather",
    ("demo/named/agriculture/config.yaml", "county-to-yields"): "a county's crop yields",
    ("demo/named/insider/config.yaml", "deal-team"): "a deal's wall-crossed team",
    ("demo/named/insider/config.yaml", "deal-counterparty"): "a deal's counterparties",
    ("demo/named/insider/config.yaml", "message-address"): "a message's recipient rows",
    (
        "demo/named/vulnerabilities/config.yaml",
        "dependency-in-repository",
    ): "a repository's dependencies",
    ("demo/named/vulnerabilities/config.yaml", "alert-in-repository"): "a repository's alerts",
    ("demo/named/worldcup/config.yaml", "goal-in-match"): "a match's goals",
    ("demo/named/files/config.yaml", "inspection-permit"): "a permit's inspections",
    (
        "demo/named/realcustomers/config.yaml",
        "billing-address-account",
    ): "an account's billing addresses",
    (
        "demo/named/realcustomers/config.yaml",
        "shipping-address-account",
    ): "an account's shipping addresses",
    ("demo/named/realcustomers/config.yaml", "document-ticket"): "a ticket's documents",
}


@pytest.mark.parametrize(("path", "rel_id"), sorted(_CONTAINMENT))
def test_a_contained_many_side_is_hierarchical(path, rel_id):
    rel = _relationships(path)[rel_id]
    assert rel["relation_kind"] == "hierarchical", (
        f"{path}: {rel_id} ({_CONTAINMENT[(path, rel_id)]})"
    )
    assert rel["cardinality"] != "one-to-one", f"{path}: {rel_id}"


def _relationships(path: str) -> dict[str, dict]:
    cfg = yaml.safe_load((_REPO / path).read_text()) or {}
    return {r["id"]: r for r in cfg.get("relationships") or []}


@pytest.mark.parametrize(("path", "rel_id"), sorted(_AUDITED))
def test_audited_relationship_has_the_cardinality_and_kind_its_data_shows(path, rel_id):
    rel = _relationships(path)[rel_id]
    assert (rel["cardinality"], rel["relation_kind"]) == _AUDITED[(path, rel_id)], (
        f"{path}: {rel_id}"
    )


def _sole_keys(path: str) -> dict[str, str]:
    """Each table (by alias, else table name) whose primary key is one declared column."""
    cfg = yaml.safe_load((_REPO / path).read_text()) or {}
    out: dict[str, str] = {}
    for t in cfg.get("tables") or []:
        pk = [c["name"] for c in t.get("columns") or [] if c.get("is_primary_key")]
        if len(pk) == 1:
            out[t.get("alias") or t["table"]] = pk[0]
    return out


@pytest.mark.parametrize("path", _CONFIGS)
def test_a_relationship_between_two_keys_is_one_to_one(path):
    """Neither end of a relationship joining one table's key to another's can repeat, so it is
    one-to-one; declared one-to-many it promises a list that never holds a second row."""
    keys = _sole_keys(path)
    wrong = [
        rel_id
        for rel_id, r in _relationships(path).items()
        if not r.get("via_table")
        and keys.get(r["source_table_id"]) == r["source_column"]
        and keys.get(r.get("target_table_id") or "") == r.get("target_column")
        and r["cardinality"] != "one-to-one"
    ]
    assert not wrong, f"{path}: key-to-key relationships not one-to-one: {wrong}"


def test_gleif_parent_links_are_subsidiary_of_child_to_parent():
    """REQ-2371 (amended 2026-12-10): via source is the child, via target the parent."""
    rel = _relationships("demo/named/gleif/config.yaml")["entity-parent-of"]
    assert rel["alias"] == "SUBSIDIARY_OF"
    assert (rel["via_source_column"], rel["via_target_column"]) == ("child_lei", "parent_lei")
