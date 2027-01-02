# Copyright (c) 2026 Kenneth Stott
# Canary: 1182e13d-115e-4372-ad11-cae551f5fa65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The model store's dependency guard: what refers to an object, and whether it may go (REQ-1918).

An object has PARTS and DEPENDENTS. A part exists only as part of it and goes with it. A
dependent is another object that refers to it, and blocks its deletion. A LINK is a column that
only points at the object, on a row that lives on without it (a review record's source document):
it never blocks, and :func:`remove_parts` empties it. A reference from an
object to itself never blocks. Dependents are chosen so that something can always be deleted
first — a relationship stands on its own and goes before the tables it joins — so no legitimate
circle of objects blocking each other exists; views that read each other, the one way to make
one, are refused when a view is saved.

``REFERENCES`` is the inventory: every column that refers to an object, whether or not the
schema declares a foreign key for it, with its standing. It is data. A test holds that every
declared foreign key is listed. The answers are computed in code from rows read through the
control-plane connection, so they are the same on PostgreSQL and SQLite and rely on no database
cascade.

A kind's delete in the model store calls :func:`guard` first and refuses while it returns
anything; then :func:`remove_parts` and the row itself, in one transaction. A change of an
object's domain will ask the same inventory.

Not covered here: objects kept in the platform plane (org, environment, user, secret, personal
access token, invite) and their references — among them the sources and configuration that
name an org secret; the config file's scheduled triggers, which name a table in a form not yet
established; data held outside the control plane (replicas, view storage,
caches).

One reference is in no column: a materialized view relies on the relationships its SQL joins
over, matched by the joined tables and columns. :func:`guard` works it out for a relationship
with the publish gate's own matcher (``provisa.mv.relationship_gate``).
"""

# Requirements: REQ-1917, REQ-1918

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

import sqlglot
from sqlalchemy import and_, func, or_, select
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import names_a_cte_in_scope
from provisa.agents import contract as agent_layout
from provisa.compiler.metric_dimensions import columns_by_name, table_names
from provisa.compiler.naming import domain_to_sql_name
from provisa.compiler.sql_types import key_list
from provisa.core.schema_org import metadata
from provisa.core.view_builds import built_view, view_build_id
from provisa.transpiler.property_graph import columns_named
from provisa.transpiler.sqlglot_nodes import CreatePropertyGraph

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database


class Standing(Enum):
    PART = "part"
    DEPENDENT = "dependent"
    LINK = "link"  # the row outlives the object: its column is emptied, and nothing blocks


class Match(Enum):
    EQUALS = "equals"  # the column holds the object's key
    MEMBER = "member"  # the column holds a JSON list (or, with ``path``, an object holding one)
    MENTIONS = "mentions"  # the column holds SQL text that names the object
    MENTIONS_ANY = "mentions_any"  # SQL text that names the table by any of its names (TableNames)
    MASK_TO = "mask_to"  # the column holds a mask list (REQ-2059); an entry's ``to`` names it
    # REQ-2465: the column holds an agent's layout; a block's source, a button's command, or the SQL
    # of a query kept in a block names it (agents.contract.named, agents.contract.queries).
    LAYOUT = "layout"


@dataclass(frozen=True)
class Kind:
    """A kind of object: the table its rows live in, the column that identifies one, and — when
    other objects refer to it by a name rather than by that key — the column holding the name."""

    table: str
    key: str
    name: str | None = None


@dataclass(frozen=True)
class ObjectRef:
    kind: str
    id: Any


@dataclass(frozen=True)
class Reference:
    """One column that refers to objects of kind ``to``.

    ``by`` is which attribute of the referred object the column holds (``"key"``, ``"name"``, or
    for a table ``"view_mv_id"`` or ``"schema_table"``). A DEPENDENT reference names the object the
    referring row is, or belongs to: its kind ``of`` and the column ``owner`` holding that object's key. A PART
    reference names them only when the part is itself an object with parts of its own, which
    then go too. ``ends`` groups the columns of one row that are the ends of a link; a row all
    of whose ends are the same object is that object's reference to itself, and goes with it.
    """

    table: str
    column: str
    to: str
    standing: Standing
    match: Match = Match.EQUALS
    by: str = "key"
    of: str | None = None
    owner: str | None = None
    path: str | None = None
    ends: tuple[str, ...] = ()


@dataclass(frozen=True)
class Dependent:
    ref: ObjectRef
    via: tuple[str, ...]  # the referring columns, as "table.column"
    name: str = ""  # what an operator knows it by: a table's name, "table.column", a holder
    # What the dependent is changed through, beside its own id: a column's ``table_id`` (a
    # column grant is revoked per table) and an assignment's ``user_id`` (it is removed from its
    # holder). Empty for every other kind.
    owner: tuple[tuple[str, Any], ...] = ()
    # REQ-2240: what its own page shows it as, so it is found where its link leads: a
    # relationship as its two tables, a table or view by its table name.
    label: str = ""

    def as_dict(self) -> dict[str, Any]:
        """The dependent as a refusal reports it, with its ``owner`` keys when it has any."""
        return {
            "kind": self.ref.kind,
            "id": self.ref.id,
            "name": self.name,
            "label": self.label,
            "via": list(self.via),
            **dict(self.owner),
        }


KINDS: dict[str, Kind] = {
    "domain": Kind("domains", "id"),
    "source": Kind("sources", "id"),
    "table": Kind("registered_tables", "id", name="table_name"),
    "column": Kind("table_columns", "id"),
    "relationship": Kind("relationships", "id"),
    "role": Kind("roles", "id"),
    "role_assignment": Kind("user_role_assignments", "id"),
    "row_filter": Kind("rls_rules", "id"),
    "column_rule": Kind("column_rules", "id"),  # REQ-2278
    "metric": Kind("metrics", "name"),
    "materialized_view": Kind("materialized_views", "id"),
    "command": Kind("tracked_functions", "name"),
    "webhook": Kind("tracked_webhooks", "name"),
    "data_product": Kind("data_products", "id"),
    "agent": Kind("agents", "name"),  # REQ-2465
    "property_graph": Kind("property_graphs", "name"),  # REQ-2515
    "glossary_term": Kind("glossary_terms", "id"),
    "entity": Kind("entities", "name"),  # REQ-2281
    "entity_exclusion": Kind("entity_exclusions", "id"),  # REQ-2281
    "entity_edge_exclusion": Kind("entity_edge_exclusions", "id"),  # REQ-2281
    "tag": Kind("tags", "id"),
    "tag_assignment": Kind("tag_assignments", "id"),
    "calendar": Kind("calendars", "name"),
    "api_source": Kind("api_sources", "id"),
    "kafka_source": Kind("kafka_sources", "id"),
    "remote_registration": Kind("provisa_sources", "id"),
    "event": Kind("events", "id"),
    "store": Kind("stores", "id"),  # REQ-1922
    "region": Kind("org_regions", "id"),  # REQ-1921
    "synthetic_dataset": Kind("synthetic_datasets", "id"),  # REQ-1939
    "reference_document": Kind("reference_documents", "id"),  # REQ-2185
    "reference_collection": Kind("reference_collections", "id"),  # REQ-2389
    "term_scan": Kind("glossary_term_scans", "id"),  # REQ-2179
    "discovery_run": Kind("discovery_runs", "id"),  # REQ-413
    "ontology_import": Kind("glossary_ontology_imports", "id"),  # REQ-2237
    "ontology_item": Kind("glossary_ontology_items", "id"),  # REQ-2237
    "erd_layout": Kind("erd_layouts", "name"),  # REQ-2189
    "data_product_offer": Kind("data_product_offers", "id"),  # REQ-2180
    "data_product_bid": Kind("data_product_bids", "id"),  # REQ-2180
    "access_review": Kind("access_reviews", "id"),  # REQ-2266
    "channel": Kind("channels", "id"),  # REQ-2411
    "catalog_publish": Kind("catalog_publishes", "id"),  # REQ-2259
    "product_suggestion": Kind("product_suggestions", "id"),  # REQ-2180
    "creation_request": Kind("creation_requests", "id"),  # REQ-2340
}

_P, _D, _L = Standing.PART, Standing.DEPENDENT, Standing.LINK
_ENDS = ("source_table_id", "target_table_id", "via_table_id")


def _part(table: str, column: str, to: str, **kw: Any) -> Reference:
    return Reference(table, column, to, _P, **kw)


def _dep(table: str, column: str, to: str, of: str, owner: str, **kw: Any) -> Reference:
    return Reference(table, column, to, _D, of=of, owner=owner, **kw)


def _link(table: str, column: str, to: str) -> Reference:
    return Reference(table, column, to, _L)


# REQ-2465: a record or graph widget of an agent's page draws an entity by its name.
_ENTITY_DRAWN: tuple[Reference, ...] = (
    _dep("agents", "layout", "entity", "agent", "name", match=Match.LAYOUT),
)

REFERENCES: tuple[Reference, ...] = (
    # --- to a domain: it removes only itself (REQ-1917), so everything in it blocks -------------
    _dep("registered_tables", "domain_id", "domain", "table", "id"),
    _dep("table_columns", "domain_id", "domain", "table", "table_id"),
    _dep("data_products", "domain_id", "domain", "data_product", "id"),
    _dep("agents", "domain_id", "domain", "agent", "name"),  # REQ-2465
    _dep("property_graphs", "domain_id", "domain", "property_graph", "name"),  # REQ-2515
    _dep("agents", "other_domains", "domain", "agent", "name", match=Match.MEMBER),
    _dep("rls_rules", "domain_id", "domain", "row_filter", "id"),
    _dep("roles", "domain_access", "domain", "role", "id", match=Match.MEMBER),
    _dep("sources", "allowed_domains", "domain", "source", "id", match=Match.MEMBER),
    _dep("glossary_term_domains", "domain_id", "domain", "glossary_term", "term_id"),
    _dep("tracked_functions", "domain_id", "domain", "command", "name"),
    _dep("tracked_webhooks", "domain_id", "domain", "webhook", "name"),
    _dep("provisa_sources", "domain_id", "domain", "remote_registration", "id"),
    _dep("user_role_assignments", "domain_id", "domain", "role_assignment", "id"),
    # REQ-1363: a domain's children block it -- they are moved or removed first.
    _dep("domains", "parent_domain_id", "domain", "domain", "id"),
    # REQ-2189: a domain's place in a saved ERD layout goes with it.
    _part("erd_layout_domains", "domain_id", "domain"),
    # REQ-1375: a domain's tags (technical among them) go with it.
    _part("tag_assignments", "domain_id", "domain"),
    # --- to a source ---------------------------------------------------------------------------
    _dep("registered_tables", "source_id", "source", "table", "id"),
    # REQ-1934: a table's Data Profiler membership.
    _dep("registered_tables", "profiler_source_id", "source", "table", "id"),
    _dep("tracked_functions", "source_id", "source", "command", "name"),
    _part("tag_assignments", "source_id", "source"),
    _part("provisa_sources", "source_id", "source"),
    _part("bi_proposals", "source_id", "source"),  # REQ-2495: a BI source's proposals
    _part("dbt_manifests", "source_id", "source"),  # REQ-2228: a source's manifest goes with it
    _part("dbt_node_runs", "source_id", "source"),  # REQ-858: and what its runs last built
    # REQ-1923: where a mail source's replicas were read to goes with the source.
    _part("mail_sync_state", "source_id", "source"),
    # REQ-1942: what a source was bound to before its synthetic store goes with the source.
    _part("synthetic_source_bindings", "source_id", "source"),
    _part("api_sources", "id", "source", of="api_source", owner="id"),
    _part("kafka_sources", "id", "source", of="kafka_source", owner="id"),
    # --- to a registered table (a view is one) -------------------------------------------------
    _part("table_columns", "table_id", "table"),
    _part("source_losses", "table_id", "table"),  # REQ-1387: what its source is missing of it
    # REQ-1939: a table a synthetic dataset generates is not removed under it; drop the dataset.
    _dep("synthetic_dataset_tables", "table_id", "table", "synthetic_dataset", "dataset_id"),
    _part("synthetic_dataset_tables", "dataset_id", "synthetic_dataset"),
    _part("synthetic_report", "dataset_id", "synthetic_dataset"),
    # REQ-1934: a decision on a table's constraint is part of the table, removed with it.
    _part("profiler_constraints", "table_id", "table"),
    # REQ-2147: a steward's decision on a table's column classification is part of the table.
    _part("profiler_classifications", "table_id", "table"),
    # REQ-2189: a table's place in a saved ERD layout goes with it: it disappears from the layout.
    _part("erd_layout_tables", "table_id", "table"),
    _part("data_product_tables", "table_id", "table"),  # REQ-1634: its memberships go with it
    # --- to a saved ERD layout (REQ-2189): its places go with it -------------------------------
    _part("erd_layout_domains", "layout_name", "erd_layout"),
    _part("erd_layout_tables", "layout_name", "erd_layout"),
    # REQ-2091: an adequacy check's result on a table's column is part of the table.
    _part("fake_adequacy_checks", "table_id", "table"),
    # REQ-2147: a scan of a table for sensitive values in its text, and its hints, are the table's.
    _part("profiler_sensitive_scans", "table_id", "table"),
    _part("profiler_sensitive_hints", "table_id", "table"),
    _part("file_source_mtimes", "table_id", "table"),
    _part("glossary_term_refs", "table_id", "table"),
    _part("glossary_term_value_refs", "table_id", "table"),  # REQ-2385
    _part("table_meta_links", "source_table_id", "table"),
    _part("table_meta_links", "target_table_id", "table"),
    _part("tag_assignments", "table_id", "table"),
    _part("relationship_candidates", "source_table_id", "table"),
    _part("relationship_candidates", "target_table_id", "table"),
    # REQ-413: what a discovery run read of a table goes with the table.
    _part("discovery_run_proposals", "source_table_id", "table"),
    _part("discovery_run_proposals", "target_table_id", "table"),
    _part("discovery_run_proposals", "via_table_id", "table"),  # REQ-1586: a junction suggestion
    # REQ-413: a run's proposals go with the run.
    _part("discovery_run_proposals", "run_id", "discovery_run"),
    _part("materialized_views", "id", "table", by="view_mv_id", of="materialized_view", owner="id"),
    _part("rls_rules", "table_id", "table"),
    _part("table_write_grants", "table_id", "table"),  # REQ-2074
    # A relationship stands on its own: it blocks every table it takes part in, at either end
    # or as the table it goes through, and nothing refers to it, so it can always go first.
    _dep("relationships", "source_table_id", "table", "relationship", "id", ends=_ENDS),
    _dep("relationships", "target_table_id", "table", "relationship", "id", ends=_ENDS),
    _dep("relationships", "via_table_id", "table", "relationship", "id", ends=_ENDS),
    _dep(
        "registered_tables",
        "view_sql",
        "table",
        "table",
        "id",
        match=Match.MENTIONS_ANY,
        by="name",
    ),
    _dep(
        "materialized_views",
        "source_tables",
        "table",
        "materialized_view",
        "id",
        match=Match.MEMBER,
        by="name",
    ),
    _dep(
        "materialized_views",
        "custom_sql",
        "table",
        "materialized_view",
        "id",
        match=Match.MENTIONS_ANY,
        by="name",
    ),
    _dep("metrics", "expression", "table", "metric", "name", match=Match.MENTIONS_ANY, by="name"),
    _dep("metrics", "from_fact", "table", "metric", "name", by="name"),
    _dep(  # REQ-2515
        "property_graphs",
        "definition",
        "table",
        "property_graph",
        "name",
        match=Match.MENTIONS_ANY,
        by="name",
    ),
    # REQ-2465: a data widget of an agent's page draws the view, or a query kept in one reads it.
    _dep("agents", "layout", "table", "agent", "name", match=Match.LAYOUT, by="name"),
    # A command or webhook that returns the table's rows names it as "schema.table".
    _dep("tracked_functions", "returns", "table", "command", "name", by="schema_table"),
    _dep("tracked_webhooks", "returns", "table", "webhook", "name", by="schema_table"),
    # --- to a relationship ---------------------------------------------------------------------
    _part("tag_assignments", "relationship_id", "relationship"),
    # --- to a role -----------------------------------------------------------------------------
    _dep("roles", "parents", "role", "role", "id", match=Match.MEMBER),  # REQ-2155
    # Anyone who holds the role, and every grant or ownership that names it, blocks it: nothing
    # may be left naming a deleted role.
    _dep("user_role_assignments", "role_id", "role", "role_assignment", "id"),
    _part("rls_rules", "role_id", "role"),
    _part("column_rules", "role_id", "role"),  # REQ-2278: a role's column rules go with it
    _dep("table_columns", "visible_to", "role", "column", "id", match=Match.MEMBER),
    # REQ-2074: a table's write grant to the role.
    _dep("table_write_grants", "role_id", "role", "table", "table_id"),
    _dep("table_columns", "masks", "role", "column", "id", match=Match.MASK_TO),
    _dep("metrics", "visible_to", "role", "metric", "name", match=Match.MEMBER),
    _dep("tracked_functions", "visible_to", "role", "command", "name", match=Match.MEMBER),
    _dep("tracked_webhooks", "visible_to", "role", "webhook", "name", match=Match.MEMBER),
    _dep("data_products", "team_role", "role", "data_product", "id"),
    _dep("agents", "roles", "role", "agent", "name", match=Match.MEMBER),  # REQ-2465
    # --- to a metric ---------------------------------------------------------------------------
    _dep(
        "registered_tables",
        "view_metrics",
        "metric",
        "table",
        "id",
        match=Match.MEMBER,
        path="metrics",
    ),
    _dep("registered_tables", "view_sql", "metric", "table", "id", match=Match.MENTIONS),
    # REQ-2465: a data widget of an agent's page draws it, or a query kept in one reads it.
    _dep("agents", "layout", "metric", "agent", "name", match=Match.LAYOUT),
    # --- to a materialized view ----------------------------------------------------------------
    _part("mv_build_state", "mv_id", "materialized_view"),
    _part("mv_refresh_log", "mv_id", "materialized_view"),
    _part("mv_delta_ledger", "mv_id", "materialized_view"),
    # --- to a store or a region (REQ-1921/1922) ------------------------------------------------
    *(
        _dep("org_regions", role, "store", "region", "id")
        for role in ("engine", "replicas", "views", "cache", "state", "record")
    ),
    _dep("sources", "region", "region", "source", "id"),
    _dep("registered_tables", "region", "region", "table", "id"),
    # --- to a calendar -------------------------------------------------------------------------
    _dep("materialized_views", "calendar", "calendar", "materialized_view", "id"),
    _dep("registered_tables", "mv_calendar", "calendar", "table", "id"),
    # --- to a command or a webhook -------------------------------------------------------------
    _part("rls_rules", "action_name", "command"),
    _part("tag_assignments", "command_name", "command"),
    _part("data_product_commands", "command_name", "command"),
    _part("rls_rules", "action_name", "webhook"),
    _part("tag_assignments", "command_name", "webhook"),
    # REQ-1159 (amended 2026-11-25): its output columns' terms and classifications.
    _part("glossary_term_refs", "command_name", "command"),
    _part("glossary_term_refs", "command_name", "webhook"),
    # REQ-2178: and the links of the terms it carries out.
    _part("glossary_term_commands", "command_name", "command"),
    _part("glossary_term_commands", "command_name", "webhook"),
    _part("profiler_classifications", "command_name", "command"),
    _part("profiler_classifications", "command_name", "webhook"),
    # REQ-858: a table whose freshness a command answers for names it.
    _dep("registered_tables", "freshness_command", "command", "table", "id"),
    _dep("registered_tables", "freshness_command", "webhook", "table", "id"),
    # REQ-2465: an agent features it: whoever removes it is told which agents do, and takes it off
    # them first. A name is one command, whichever registry holds it (REQ-1385).
    _dep("agents", "commands", "command", "agent", "name", match=Match.MEMBER),
    _dep("agents", "commands", "webhook", "agent", "name", match=Match.MEMBER),
    # REQ-2465: a button of its page runs it.
    _dep("agents", "layout", "command", "agent", "name", match=Match.LAYOUT),
    _dep("agents", "layout", "webhook", "agent", "name", match=Match.LAYOUT),
    _dep("agents", "commands", "agent", "agent", "name", match=Match.MEMBER),  # REQ-2478
    # --- to a data product ---------------------------------------------------------------------
    # REQ-1634: a product's member tables and commands block it; a membership row is a part of its
    # member, and goes with it.
    _dep("data_product_tables", "product_id", "data_product", "table", "table_id"),
    _dep("data_product_commands", "product_id", "data_product", "command", "command_name"),
    _part("tag_assignments", "product_id", "data_product"),
    # REQ-1634 STATUS: a retired product names the product its members moved to.
    _dep("data_products", "successor_id", "data_product", "data_product", "id"),
    # REQ-2180: a product's offers and the requests made of them go with it; an offer's contracts
    # go with the offer, and a contract on a dataset with that dataset (contracts are derived).
    # A request outlives its offer (it records what was asked), and a cancel goes with its bid.
    _part("data_product_offers", "product_id", "data_product", of="data_product_offer", owner="id"),
    _part("data_product_bids", "product_id", "data_product", of="data_product_bid", owner="id"),
    _part("data_product_offer_contracts", "offer_id", "data_product_offer"),
    _part("data_product_offer_contracts", "table_id", "table"),
    _link("data_product_bids", "offer_id", "data_product_offer"),
    _part("data_product_bids", "cancels", "data_product_bid"),
    # --- to a glossary term --------------------------------------------------------------------
    # A term's physical refs point it at real data, so they block it: the operator retires the
    # term or moves its refs to another first. Its edges, domain links and experts go with it.
    _dep("glossary_term_refs", "term_id", "glossary_term", "table", "table_id"),
    # REQ-2385: a term bound at a column value points at real data, as a column ref does.
    _dep("glossary_term_value_refs", "term_id", "glossary_term", "table", "table_id"),
    # REQ-2130: a table a class term grounds is real data the term names, so it blocks the term as
    # a column ref does.
    _dep("registered_tables", "class_term_id", "glossary_term", "table", "id"),
    # REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): the term's entity block
    # goes with the term, its own parts first.
    _part("entities", "term_id", "glossary_term", of="entity", owner="name"),
    # REQ-2281: a column grounding of a term feeds an entity; it goes with the term and the table.
    _part("entity_groundings", "term_id", "glossary_term"),
    _part("entity_groundings", "table_id", "table"),
    # REQ-2281: an entity's aliases go with it. Its exclusions (reversible history, never
    # hard-deleted) have no cascade, so they block it.
    _part("entity_aliases", "entity", "entity"),
    _dep("entity_exclusions", "entity", "entity", "entity_exclusion", "id"),
    # REQ-2465: a record or graph widget of an agent's page draws it.
    *_ENTITY_DRAWN,
    # REQ-2243: a metric names a term only for its meaning, so it outlives the term: deleting the
    # term leaves the metric unnamed (ON DELETE SET NULL) and nothing blocks.
    _link("metrics", "term_id", "glossary_term"),
    # REQ-2259: a confirmed tag loss is history that keeps the term's name, so it outlives the
    # term (ON DELETE SET NULL) and nothing blocks.
    _link("glossary_tag_losses", "term_id", "glossary_term"),
    # REQ-2145: a term's tags go with it; a term holding columns is blocked above, so no column
    # loses a tag it carried through the term.
    _part("tag_assignments", "term_id", "glossary_term"),
    # REQ-2208: a tag on a row rule, a role or a metric goes with it.
    _part("tag_assignments", "rls_rule_id", "row_filter"),
    _part("tag_assignments", "role_id", "role"),
    _part("tag_assignments", "metric_name", "metric"),
    _part("tag_assignments", "agent_name", "agent"),  # REQ-2465
    _part("agent_setting_values", "agent_name", "agent"),  # REQ-2465
    _part("agent_approvals", "agent_name", "agent"),  # REQ-2471
    _part("agent_own_actions", "agent_name", "agent"),
    # REQ-2478: what its calls took says nothing of the next command of the name.
    _part("command_usage", "command", "agent"),
    _part("command_usage", "command", "command"),
    _part("command_usage", "command", "webhook"),
    # REQ-2185 (GRAPH RETRIEVAL): a term's embedding goes with the term.
    _part("glossary_term_vectors", "term_id", "glossary_term"),
    _part("glossary_term_domains", "term_id", "glossary_term"),
    _part("glossary_term_experts", "term_id", "glossary_term"),
    _part("glossary_term_commands", "term_id", "glossary_term"),  # REQ-2178
    _part("glossary_term_statements", "term_id", "glossary_term"),  # REQ-2237
    _part("glossary_term_sources", "term_id", "glossary_term"),  # REQ-2247
    _part("glossary_term_edges", "from_term_id", "glossary_term"),
    _part("glossary_term_edges", "to_term_id", "glossary_term"),
    # --- to a tag ------------------------------------------------------------------------------
    _part("tag_param_values", "tag_id", "tag"),
    # A tag takes its assignments with it.
    _part("tag_assignments", "base_tag_id", "tag"),
    # REQ-2208: and its assignments on library documents and their sections.
    _part("reference_document_tags", "base_tag_id", "tag"),
    # REQ-2208: and the citations of its definition and of its assignments.
    _part("reference_citations", "tag_id", "tag"),
    # REQ-1384: a row filter on the tag blocks it. Removing the filter with the tag would widen
    # what the filter's role reads; the operator removes the filter first, and says so.
    _dep("rls_rules", "tag_id", "tag", "row_filter", "id"),
    # REQ-2278: so does a column rule on the tag: removing it would unhide or unmask its columns.
    _dep("column_rules", "tag_id", "tag", "column_rule", "id"),
    # --- to a remote source registration, and runtime rows -------------------------------------
    _part("api_endpoints", "source_id", "api_source"),
    _part("kafka_topics", "source_id", "kafka_source"),
    _part("event_status", "event_id", "event"),
    # --- to a reference-library document -------------------------------------------------------
    # REQ-2185: a document's domains and its embedded passages go with the document.
    _part("reference_document_domains", "document_id", "reference_document"),
    _part("reference_passages", "document_id", "reference_document"),
    # REQ-2389: a folder's or a repository's files are documents that go with it.
    _part("reference_documents", "collection_id", "reference_collection"),
    # REQ-2208: the tags on the document and its sections go with it.
    _part("reference_document_tags", "document_id", "reference_document"),
    # REQ-2179: a scan keeps the document's title and source, so it outlives the document.
    _link("glossary_term_scans", "document_id", "reference_document"),
    # REQ-2208: a citation keeps the document's title and source, so it outlives the document,
    # shown as broken.
    _link("reference_citations", "document_id", "reference_document"),
    # --- to a term scan, and the terms its drafts touch ----------------------------------------
    # REQ-2179: a scan's drafts go with it. A draft outlives a term it matched or became: an
    # accepted draft is the history of how the term came about, and a review record never blocks.
    _part("glossary_term_drafts", "scan_id", "term_scan"),
    _link("glossary_term_drafts", "match_term_id", "glossary_term"),
    _link("glossary_term_drafts", "term_id", "glossary_term"),
    # --- to an ontology import, and the terms it aligns ----------------------------------------
    # REQ-2237: an import's items and alignments go with it, and an item's alignments with the
    # item. An item outlives the term it became, as a draft does; a proposal to align with a term
    # goes with the term, since there is nothing left to align with.
    _part("glossary_ontology_items", "import_id", "ontology_import"),
    _link("glossary_ontology_items", "term_id", "glossary_term"),
    _part("glossary_ontology_alignments", "import_id", "ontology_import"),
    _part("glossary_ontology_alignments", "item_id", "ontology_item"),
    _part("glossary_ontology_alignments", "other_item_id", "ontology_item"),
    _part("glossary_ontology_alignments", "term_id", "glossary_term"),
    # --- to an access review ---------------------------------------------------------------------
    # REQ-2266: a review's rows are what it found and what was decided on each; they go with it.
    _part("access_review_rows", "review_id", "access_review"),
    # --- to a channel (REQ-2411) ---------------------------------------------------------------
    # A channel's members, invitations and posts are the channel; they go with it.
    _part("channel_members", "channel_id", "channel"),
    _part("channel_invitations", "channel_id", "channel"),
    _part("channel_posts", "channel_id", "channel"),
    # --- to a catalog publish -------------------------------------------------------------------
    # REQ-2259: what a publish sent to each data product is the publish's record; it goes with it.
    _part("catalog_publish_products", "publish_id", "catalog_publish"),
    # --- to a product suggestion (REQ-2180) -----------------------------------------------------
    # A domain's suggestions go with it; the junction rows go with the suggestion and the table.
    _part("product_suggestions", "domain_id", "domain"),
    _part("product_suggestion_tables", "suggestion_id", "product_suggestion"),
    _part("product_suggestion_tables", "table_id", "table"),
    # REQ-2340: a decided suggestion outlives the product it came to: it records what was asked.
    _link("product_suggestions", "product_id", "data_product"),
    # --- to a creation request (REQ-2340) ------------------------------------------------------
    # A column request held for a new role goes with the request for that role.
    _part("creation_requests", "waits_on", "creation_request"),
)


#: A table as SQL text names it: its qualifier (a domain or a schema; None where it has none) and
#: its name.
Said = tuple[str | None, str]

#: The qualifier of a name the statement gives a query of its own (a CTE, a derived table): no
#: domain or schema has it, so the name is no table's alias.
_OF_THE_STATEMENT = ""


@dataclass(frozen=True)
class TableNames:
    """What SQL text may call one registered table, letter case aside: the one answer for a view,
    a materialized view, a metric, a row filter and an agent's query (REQ-1918, REQ-2438).

    Each of its ``names`` -- its registered name, its alias, the name its naming convention
    serves -- is it bare or qualified by its own domain or schema: a view registered or served as
    ``orders`` is not the ``raw.orders`` it reads."""

    registered: str
    names: frozenset[str]
    qualifiers: frozenset[str]

    @classmethod
    def of(cls, table: Mapping[str, Any]) -> "TableNames":
        """The names of the registered ``table``, given its ``table_name``, ``alias``,
        ``domain_id`` and ``schema_name``."""
        return cls(
            table["table_name"].lower(),
            frozenset(name.lower() for name in table_names(table)),
            frozenset(
                {domain_to_sql_name(table["domain_id"]).lower(), table["schema_name"].lower()}
            ),
        )

    def include(self, said: Said) -> bool:
        """Whether ``said`` names this table."""
        qualifier, name = said[0], said[1].lower()
        return name in self.names and (qualifier is None or qualifier.lower() in self.qualifiers)


def names_in_sql(sql: str) -> tuple[set[str], set[str]]:
    """The relation names a SQL text reads, and the metric names it reads as ``metrics.<name>``.

    Relation names are the tables in FROM/JOIN position (names the statement defines itself, as
    CTEs, excluded) and the qualifiers of its columns — a metric expression names its tables
    only that way (``SUM(orders.amount)``). Text that does not parse raises ``ValueError``: what
    it reads is unknown, and unknown is not "nothing".
    """
    said, metric_names = _said_in_sql(sql)
    return {name for _, name in said}, metric_names


def tables_in_sql(sql: str) -> set[Said]:
    """The tables a SQL text names, each with what qualifies it (:meth:`TableNames.include`).
    Read as a view's or a row filter's save reads it. ``ValueError`` for text that does not parse."""
    return _said_in_sql(sql, read="postgres")[0]


def _said_in_sql(sql: str, read: str | None = None) -> tuple[set[Said], set[str]]:
    """:func:`names_in_sql`, each relation with what qualifies it."""
    try:
        statement = sqlglot.parse_one(sql, read=read)
    except SqlglotError as e:
        raise ValueError(f"SQL could not be parsed, so what it reads is unknown: {e}") from e
    relations: set[Said] = set()
    metric_names: set[str] = set()
    for table in statement.find_all(exp.Table):
        if not table.name or names_a_cte_in_scope(table):
            continue
        if table.db == "metrics":
            metric_names.add(table.name)
        else:
            relations.add((table.db or None, table.name))
    relations |= _tables_passed_to_calls(statement)
    stands_for = _stands_for(statement)
    aliases = {t.alias for t in statement.find_all(exp.Table) if t.alias}
    for column in statement.find_all(exp.Column):
        if column.table and column.table not in aliases and not _qualified_by_a_cte(column):
            relations.add(_table_of(column, stands_for))
    return relations, metric_names


def _stands_for(statement: exp.Expr) -> dict[str, Said]:
    """What each name a column of ``statement`` may be qualified by stands for: a table it reads,
    by its alias there or its name, or a query of the statement's own."""
    stands_for: dict[str, Said] = {
        query.alias: (_OF_THE_STATEMENT, query.alias)
        for query in statement.find_all(exp.Subquery)
        if query.alias
    }
    for table in statement.find_all(exp.Table):
        if table.name:
            own = names_a_cte_in_scope(table)
            stands_for[table.alias_or_name] = (
                _OF_THE_STATEMENT if own else table.db or None,
                table.name,
            )
    return stands_for


def _table_of(column: exp.Column, stands_for: Mapping[str, Said]) -> Said:
    """The table the qualified ``column`` is of: what its qualifier stands for in the statement,
    else the table it names itself, as a metric's expression does (``SUM(orders.amount)``)."""
    return stands_for.get(column.table, (column.db or None, column.table))


def _qualified_by_a_cte(column: exp.Column) -> bool:
    """Whether ``column``'s qualifier names a CTE in scope where the column stands: the one rule
    of a name in FROM (``cte_utils.cte_in_scope``), asked of the qualifier at the column's place."""
    named = exp.Table(this=column.args["table"].copy())
    named.parent = column
    return names_a_cte_in_scope(named)


#: A table named as a statement writes it, ``domain.table`` or ``table``.
_TABLE_NAME_LITERAL = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*")


def _tables_passed_to_calls(statement: exp.Expr) -> set[Said]:
    """REQ-1986: the tables a call in FROM position reads through its arguments. A function that
    takes tables (a code resolver's bridge, codesource/resolver.call_sql) is given each as a string
    naming it, ``'domain.table'``; the view reads those tables as surely as one it selects from.
    Each string argument written as a table name counts: the name after its last dot, qualified by
    the one before it."""
    passed: set[Said] = set()
    for table in statement.find_all(exp.Table):
        if not isinstance(table.this, exp.Func):
            continue
        for argument in table.this.expressions:
            if (
                isinstance(argument, exp.Literal)
                and argument.is_string
                and _TABLE_NAME_LITERAL.fullmatch(argument.this)
            ):
                *qualified, name = argument.this.split(".")
                passed.add((qualified[-1] if qualified else None, name))
    return passed


def _matches(reference: Reference, value: Any, wanted: Any) -> bool:
    if value is None:
        return False
    if reference.match is Match.EQUALS:
        return value == wanted
    if reference.match is Match.MEMBER:
        members = value[reference.path] if reference.path is not None else value
        return wanted in members
    if reference.match is Match.MASK_TO:
        return any(wanted in (entry.get("to") or ()) for entry in value)
    if reference.match is Match.LAYOUT:
        return _in_layout(value, reference.to, wanted)
    # REQ-2515: no other dialect reads a graph's declaration.
    read = "postgres" if reference.table == "property_graphs" else None
    said, metric_names = _said_in_sql(value, read=read)
    if reference.match is Match.MENTIONS_ANY:
        return any(wanted.include(table) for table in said)
    assert reference.match is Match.MENTIONS and reference.to == "metric", reference
    return wanted in metric_names


def _in_layout(layout: list[Mapping[str, Any]], kind: str, wanted: Any) -> bool:
    """Whether an agent's ``layout`` names ``wanted``, an object of ``kind`` (a table by any of
    its :class:`TableNames`): outright, or in the SQL of a query kept in a block (REQ-2465)."""
    named = agent_layout.named(layout, kind)
    if kind == "table":
        # A view is named as SQL reads it, domain.view or view.
        if any(wanted.include((None, n.rsplit(".", 1)[-1])) for n in named):
            return True
    elif wanted in named:
        return True
    if kind not in ("table", "metric"):
        return False
    for sql in agent_layout.queries(layout):
        said, metric_names = _said_in_sql(sql)
        if kind == "metric":
            if wanted in metric_names:
                return True
        elif any(wanted.include(table) for table in said):
            return True
    return False


async def _attributes(conn: "Connection", ref: ObjectRef) -> dict[str, Any]:
    """What other rows may hold to refer to this object: its key, its name when its kind has
    one, and for a table the id its view storage row is kept under. ``LookupError`` when there
    is no such object."""
    kind = KINDS[ref.kind]
    table = metadata.tables[kind.table]
    columns = [table.c[kind.key]] + ([table.c[kind.name]] if kind.name else [])
    if ref.kind == "table":
        columns += [table.c.schema_name, table.c.alias, table.c.domain_id]
    row = (await conn.execute_core(select(*columns).where(table.c[kind.key] == ref.id))).fetchone()
    if row is None:
        raise LookupError(f"no {ref.kind} {ref.id!r}")
    attributes: dict[str, Any] = {"key": row[0]}
    if kind.name:
        attributes["name"] = row[1]
    if ref.kind == "table":
        attributes["view_mv_id"] = view_build_id(row[2], row[1])
        attributes["schema_table"] = f"{row[2]}.{row[1]}"
        attributes["names"] = TableNames.of(
            {"table_name": row[1], "alias": row[3], "domain_id": row[4], "schema_name": row[2]}
        )
    return attributes


def _sought(reference: Reference, attributes: Mapping[str, Any]) -> Any:
    """What ``reference``'s column holds when it refers to the object of ``attributes``: with
    ``MENTIONS_ANY``, and for a table an agent's layout draws (REQ-2465), any of the names SQL may
    give it (:class:`TableNames`)."""
    if reference.match is Match.MENTIONS_ANY or (
        reference.match is Match.LAYOUT and reference.to == "table"
    ):
        return attributes["names"]
    return attributes[reference.by]


async def _referring_rows(
    conn: "Connection", reference: Reference, wanted: Any
) -> list[Mapping[str, Any]]:
    """The rows of ``reference.table`` whose column refers to ``wanted``."""
    table = metadata.tables[reference.table]
    names = {reference.column, *reference.ends}
    if reference.owner is not None:
        names.add(reference.owner)
    statement = select(*(table.c[name] for name in sorted(names)))
    if reference.match is Match.EQUALS:
        statement = statement.where(table.c[reference.column] == wanted)
    if "retired" in table.c:
        # REQ-2248: a retired object is out of service and blocks nothing.
        statement = statement.where(table.c.retired.is_(False))
    rows = (await conn.execute_core(statement)).fetchall()
    return [r._mapping for r in rows if _matches(reference, r._mapping[reference.column], wanted)]


async def _name_of(conn: "Connection", ref: ObjectRef) -> str:
    """What an operator knows an object by, for the list a refusal shows. Kinds identified by a
    surrogate id are named from their row; the others are known by their id."""

    async def row(table: str, key: str, *columns: str):
        tbl = metadata.tables[table]
        found = await conn.execute_core(
            select(*(tbl.c[c] for c in columns)).where(tbl.c[key] == ref.id)
        )
        return found.fetchone()

    if ref.kind == "table":
        found = await row("registered_tables", "id", "table_name")
        return found[0] if found else str(ref.id)
    if ref.kind == "column":
        found = await row("table_columns", "id", "table_id", "column_name")
        if found is None:
            return str(ref.id)
        return f"{await _name_of(conn, ObjectRef('table', found[0]))}.{found[1]}"
    if ref.kind == "role_assignment":
        found = await row("user_role_assignments", "id", "user_id", "role_id")
        return f"{found[0]} holds {found[1]}" if found else str(ref.id)
    if ref.kind == "row_filter":
        found = await row(
            "rls_rules", "id", "role_id", "table_id", "domain_id", "action_name", "tag_id"
        )
        if found is None:
            return str(ref.id)
        role_id, table_id, domain_id, action_name, tag_id = found
        if table_id is not None:
            on = await _name_of(conn, ObjectRef("table", table_id))
        elif tag_id is not None:  # REQ-1384
            on = f"tag {tag_id}"
        else:
            on = domain_id or action_name or ""
        return f"{role_id} on {on}"
    if ref.kind == "column_rule":  # REQ-2278
        found = await row("column_rules", "id", "role_id", "action", "tag_id", "classification")
        if found is None:
            return str(ref.id)
        role_id, action, tag_id, classification = found
        on = f"tag {tag_id}" if tag_id is not None else f"classification {classification}"
        return f"{action} {on} for {role_id}"
    if ref.kind in ("glossary_term", "data_product"):
        table = "glossary_terms" if ref.kind == "glossary_term" else "data_products"
        found = await row(table, "id", "name")
        return found[0] if found else str(ref.id)
    return str(ref.id)


async def _label_of(conn: "Connection", ref: ObjectRef, name: str) -> str:
    """What ``ref``'s own page shows it as (REQ-2240), given its ``name`` (:func:`_name_of`): a
    relationship as its two tables (``users -> inquiries``), a remote registration by the table
    it registers; every other kind as it is named."""
    if ref.kind == "relationship":
        rel = metadata.tables["relationships"]
        found = (
            await conn.execute_core(
                select(
                    rel.c.source_table_id, rel.c.target_table_id, rel.c.target_function_name
                ).where(rel.c.id == ref.id)
            )
        ).fetchone()
        if found is None:
            return name
        source_id, target_id, function = found
        source = await _name_of(conn, ObjectRef("table", source_id))
        target = (
            await _name_of(conn, ObjectRef("table", target_id))
            if target_id is not None
            else function
        )
        return f"{source} -> {target}"
    if ref.kind == "remote_registration":
        reg = metadata.tables["provisa_sources"]
        found = (
            await conn.execute_core(select(reg.c.table_name).where(reg.c.id == ref.id))
        ).fetchone()
        return found[0] if found else name
    return name


_OWNER_OF: dict[str, tuple[str, str]] = {
    "column": ("table_columns", "table_id"),
    "role_assignment": ("user_role_assignments", "user_id"),
    # REQ-2240: a remote registration is opened on its source's panel.
    "remote_registration": ("provisa_sources", "source_id"),
}


async def _owner_of(conn: "Connection", ref: ObjectRef) -> tuple[tuple[str, Any], ...]:
    """What a column or a role assignment is changed through, and the source a remote
    registration is opened on (see :class:`Dependent`)."""
    if ref.kind not in _OWNER_OF:
        return ()
    table, column = _OWNER_OF[ref.kind]
    tbl = metadata.tables[table]
    found = (await conn.execute_core(select(tbl.c[column]).where(tbl.c.id == ref.id))).fetchone()
    return () if found is None else ((column, found[0]),)


async def _is_retired(conn: "Connection", ref: ObjectRef) -> bool:
    """Whether ``ref`` is a retired object (REQ-2248): its kind keeps a retirement, and its row
    is marked retired."""
    kind = KINDS.get(ref.kind)
    if kind is None:
        return False
    view = built_view(str(ref.id)) if ref.kind == "materialized_view" else None
    if view is not None:
        # A view's storage row (``view_builds.view_build_id``, _attributes) is a part of its table and
        # keeps no retirement of its own: it is retired with that table.
        tables = metadata.tables["registered_tables"]
        retired = (
            await conn.execute_core(
                select(tables.c.retired).where(
                    tables.c.schema_name + "." + tables.c.table_name == view,
                    tables.c.view_sql.is_not(None),
                )
            )
        ).scalar_one_or_none()
        return bool(retired)
    table = metadata.tables[kind.table]
    if "retired" not in table.c:
        return False
    found = (
        await conn.execute_core(select(table.c.retired).where(table.c[kind.key] == ref.id))
    ).fetchone()
    return bool(found is not None and found[0])


async def _dependents(conn: "Connection", blocking: dict[ObjectRef, set[str]]) -> list[Dependent]:
    """``blocking`` (object → the columns it refers through) as the sorted, named list."""
    named = []
    for referrer, via in blocking.items():
        name = await _name_of(conn, referrer)
        named.append(
            Dependent(
                referrer,
                tuple(sorted(via)),
                name,
                await _owner_of(conn, referrer),
                await _label_of(conn, referrer, name),
            )
        )
    return sorted(named, key=lambda d: (d.ref.kind, str(d.ref.id)))


def _is_its_own(reference: Reference, row: Mapping[str, Any], ref: ObjectRef) -> bool:
    """True when the referring row is the object's reference to ITSELF, which never blocks it:
    the row is the object, or it is a link row every end of which is the object."""
    if reference.of == ref.kind and reference.owner is not None and row[reference.owner] == ref.id:
        return True
    return bool(reference.ends) and all(row[end] in (None, ref.id) for end in reference.ends)


async def guard(conn: "Connection", ref: ObjectRef) -> list[Dependent]:
    """The objects that block ``ref``'s deletion — empty when it may go.

    Direct dependents only: its parts and its references to itself are not among them.
    ``LookupError`` when there is no such object.
    """
    attributes = await _attributes(conn, ref)
    blocking = await _blocking(conn, ref, REFERENCES, attributes)
    if ref.kind == "glossary_term":
        entity_rows = metadata.tables["entities"]
        # REQ-2465: the term's entity goes with it (a part), and an agent's page that draws the
        # entity would draw nothing: the page blocks the term as it blocks the entity.
        for (name,) in (
            await conn.execute_core(
                select(entity_rows.c.name).where(entity_rows.c.term_id == ref.id)
            )
        ).fetchall():
            entity = ObjectRef("entity", name)
            drawn = await _blocking(conn, entity, _ENTITY_DRAWN, await _attributes(conn, entity))
            for referrer, columns in drawn.items():
                blocking.setdefault(referrer, set()).update(columns)
    if ref.kind == "relationship":
        for view_id in await _views_published_over(conn, ref.id):
            blocking.setdefault(ObjectRef("table", view_id), set()).add(
                "registered_tables.view_sql"
            )
    return await _dependents(conn, blocking)


async def _blocking(
    conn: "Connection",
    ref: ObjectRef,
    references: tuple[Reference, ...],
    attributes: Mapping[str, Any],
) -> dict[ObjectRef, set[str]]:
    """Each object that refers to ``ref`` through one of the DEPENDENT ``references``, with the
    columns it refers through; its references to itself and retired objects left out."""
    blocking: dict[ObjectRef, set[str]] = {}
    for reference in references:
        if reference.to != ref.kind or reference.standing is not Standing.DEPENDENT:
            continue
        assert reference.of is not None and reference.owner is not None
        for row in await _referring_rows(conn, reference, _sought(reference, attributes)):
            if _is_its_own(reference, row, ref):
                continue
            referrer = ObjectRef(reference.of, row[reference.owner])
            if await _is_retired(conn, referrer):
                # REQ-2248: a retired object blocks nothing -- nor does a row of it that is not
                # itself marked (a retired table's columns).
                continue
            blocking.setdefault(referrer, set()).add(f"{reference.table}.{reference.column}")
    return blocking


# REQ-1986: a function's derived table is hidden by turning its attribute off, which is refused
# while a live object refers to the table: its dependents, and these, which are parts of a table
# (they go when it is deleted) but are made on it by a steward -- a row rule, a data product's
# membership (what its offers offer), a write grant to a role. A glossary term's reference and a
# tag are made by the product as well as by a steward, and are not among them.
HIDING_BLOCKS: tuple[Reference, ...] = (
    _dep("rls_rules", "table_id", "table", "row_filter", "id"),
    _dep("data_product_tables", "table_id", "table", "data_product", "product_id"),
    _dep("table_write_grants", "table_id", "table", "role", "role_id"),
)


async def hiding_guard(conn: "Connection", table_id: int, function_name: str) -> list[Dependent]:
    """REQ-1986: the objects that block hiding the table ``table_id`` derived from the function
    ``function_name`` -- empty when it may be hidden. The function's own reference to the table
    it returns does not count."""
    ref = ObjectRef("table", table_id)
    attributes = await _attributes(conn, ref)
    blocking = await _blocking(conn, ref, (*REFERENCES, *HIDING_BLOCKS), attributes)
    blocking.pop(ObjectRef("command", function_name), None)
    return await _dependents(conn, blocking)


async def _views_published_over(conn: "Connection", rel_id: str) -> list[int]:
    """The materialized views that rely on a relationship: published views whose SQL joins the
    two tables on the relationship's columns, where no other relationship approves that join.

    A materialized view is published only over approved relationships (REQ-1140), and the
    approval is matched by the joined tables and columns, not by a relationship's id — so this
    reference is in no column, and is worked out with the publish gate's own matcher.
    """
    from provisa.mv.relationship_gate import (  # noqa: PLC0415 — only this answer needs it
        extract_join_deps,
        registered_column,
        relationship_present,
    )

    relationships = metadata.tables["relationships"]
    # REQ-2248: a retired relationship approves no join, and a retired view relies on none.
    rows = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(relationships).where(relationships.c.retired.is_(False)))
        ).fetchall()
    ]
    this = [r for r in rows if r["id"] == rel_id]
    others = [r for r in rows if r["id"] != rel_id]

    tables = metadata.tables["registered_tables"]
    listed = (
        await conn.execute_core(
            select(
                tables.c.id,
                # A view reads a table by its virtual name, as the gate resolves it.
                func.coalesce(tables.c.alias, tables.c.table_name),
                tables.c.view_sql,
                tables.c.materialize,
            ).where(tables.c.retired.is_(False))
        )
    ).fetchall()
    id_of = {name: table_id for table_id, name, _, _ in listed}
    columns = metadata.tables["table_columns"]
    columns_of: dict[int, list[tuple[str, str | None]]] = {}
    for table_id, column, alias in (
        await conn.execute_core(
            select(columns.c.table_id, columns.c.column_name, columns.c.alias).where(
                columns.c.retired.is_(False)
            )
        )
    ).fetchall():
        columns_of.setdefault(table_id, []).append((column, alias))

    async def _registered(name: str) -> list[tuple[str, str | None]] | None:
        table_id = id_of.get(name)
        return None if table_id is None else columns_of.get(table_id, [])

    relying: list[int] = []
    for view_id, _, view_sql, materialize in listed:
        if not view_sql or not materialize:
            continue
        # A column registered since the view was published can leave an unqualified one to more
        # than one table: the view relies on the relationship of each.
        for dep in await extract_join_deps(view_sql, _registered, every=True):
            left, right = id_of.get(dep.left_table), id_of.get(dep.right_table)
            if left is None or right is None:
                continue
            join = (
                left,
                registered_column(columns_of.get(left, ()), dep.left_column),
                right,
                registered_column(columns_of.get(right, ()), dep.right_column),
            )
            if relationship_present(this, *join) and not relationship_present(others, *join):
                relying.append(view_id)
                break
    return relying


def _part_statements(ref: ObjectRef, attributes: Mapping[str, Any]):
    """One (reference, WHERE clause) per kind of row that goes with ``ref``: its PART rows, and
    the link rows that are its reference to itself."""
    for reference in REFERENCES:
        if reference.to != ref.kind:
            continue
        table = metadata.tables[reference.table]
        refers = table.c[reference.column] == attributes[reference.by]
        if reference.standing is Standing.PART:
            # Every PART reference holds the object's key or name outright (a test holds this),
            # so the rows are found by equality.
            yield reference, refers
        elif reference.ends:
            own = [or_(table.c[end].is_(None), table.c[end] == ref.id) for end in reference.ends]
            yield reference, and_(refers, *own)


@asynccontextmanager
async def _reaching(conn: "Connection", table_name: str) -> AsyncIterator["Connection"]:
    """A connection to the store that keeps ``table_name`` (REQ-1922): ``conn`` itself when it is
    that store's (or an unguarded one), else the active org's handle for that store. An object
    of the model can have parts kept in the region's state store (a table's file mtimes, an MV's
    refresh log and delta ledger): those are read and removed there, never through the model's
    connection."""
    from provisa.core.request_context import org_store
    from provisa.core.store_sides import side_of

    side = side_of(table_name)
    if conn.holds is None or conn.holds == side:
        yield conn
        return
    store = org_store(side)
    if conn.over(store):
        # One database keeps both sides: the part is reached in this connection's transaction.
        yield conn.as_handle(store)
        return
    async with store.acquire() as other:
        yield other


async def parts(conn: "Connection", ref: ObjectRef) -> dict[str, int]:
    """How many rows go with ``ref``, by ``table.column`` — only the columns that have any."""
    attributes = await _attributes(conn, ref)
    counts: dict[str, int] = {}
    for reference, where in _part_statements(ref, attributes):
        table = metadata.tables[reference.table]
        async with _reaching(conn, reference.table) as there:
            found = (
                await there.execute_core(select(func.count()).select_from(table).where(where))
            ).scalar_one()
        if found:
            counts[f"{reference.table}.{reference.column}"] = found
    return counts


async def discard(conn: "Connection", ref: ObjectRef) -> None:
    """Remove ``ref``'s parts and its row WITHOUT asking :func:`guard`: for a caller that has
    already established it may go."""
    await remove_parts(conn, ref)
    kind = KINDS[ref.kind]
    table = metadata.tables[kind.table]
    await conn.execute_core(table.delete().where(table.c[kind.key] == ref.id))


async def remove_parts(conn: "Connection", ref: ObjectRef) -> None:
    """Delete the rows that go with ``ref``. The caller holds the transaction, has asked
    :func:`guard`, and deletes the object's own row after this."""
    attributes = await _attributes(conn, ref)
    for reference in REFERENCES:
        if reference.standing is Standing.LINK and reference.to == ref.kind:
            # The database's ON DELETE SET NULL is not relied on: the link is emptied here.
            table = metadata.tables[reference.table]
            await conn.execute_core(
                table.update()
                .where(table.c[reference.column] == attributes[reference.by])
                .values({reference.column: None})
            )
    for reference, where in _part_statements(ref, attributes):
        table = metadata.tables[reference.table]
        if reference.standing is Standing.PART and reference.of is not None:
            # A part that is itself an object: its own parts go first.
            assert reference.owner is not None
            keys = (
                await conn.execute_core(select(table.c[reference.owner]).where(where))
            ).fetchall()
            for (key,) in keys:
                await remove_parts(conn, ObjectRef(reference.of, key))
        # REQ-1922: a part kept in this region's state store is removed there, in the same call;
        # the org's other regions remove theirs when they next reload the model (prune_state_parts).
        async with _reaching(conn, reference.table) as there:
            await there.execute_core(table.delete().where(where))


async def _rename_in_layouts(
    there: "Connection", reference: Reference, kind: str, old: str, new: str
) -> None:
    """REQ-2465: the name ``old`` of an object of ``kind`` inside each layout ``reference`` reads
    made ``new``: a name no column holds alone."""
    referring = metadata.tables[reference.table]
    column = referring.c[reference.column]
    pk = list(referring.primary_key.columns)
    for found in (await there.execute_core(select(*pk, column))).fetchall():
        layout = found._mapping[column.name]
        moved = agent_layout.renamed(layout, kind, old, new)
        if moved != layout:
            await there.execute_core(
                referring.update()
                .where(*(c == found._mapping[c.name] for c in pk))
                .values({column.name: moved})
            )


async def rename_view(conn: "Connection", domain: str, old: str, new: str) -> None:
    """REQ-2465: a view renamed from ``old`` to ``new`` in ``domain`` is renamed in each agent's
    layout that draws it, as SQL reads it (``domain.view``) or bare. The SQL of a query kept in a
    block is the author's text, and is not rewritten."""
    for reference in REFERENCES:
        if reference.to != "table" or reference.match is not Match.LAYOUT:
            continue
        async with _reaching(conn, reference.table) as there:
            await _rename_in_layouts(
                there, reference, "table", f"{domain}.{old}", f"{domain}.{new}"
            )
            await _rename_in_layouts(there, reference, "table", old, new)


async def rekey(conn: "Connection", kind: str, old: Any, new: Any) -> None:  # REQ-2248
    """Move object ``old`` of ``kind`` to key ``new``, with every row that refers to it by its
    key: its row is copied to ``new``, each referring column re-pointed (a part that is itself an
    object, keyed by this one's key, moved the same way), and the row at ``old`` removed. Nothing
    else changes, so ``old`` is free afterwards. The caller holds the transaction.

    A retired source or domain is kept under a key of its own this way, which leaves its id free
    for reuse; its restore moves it back. A command's row has a serial beside its name, so its
    name is changed in the row itself."""
    table = metadata.tables[KINDS[kind].table]
    key = table.c[KINDS[kind].key]
    # No foreign key refers to a key that is not the row's primary key, so the row can take the new
    # one in place; a copy would hold the same serial twice.
    in_place = key.name not in {c.name for c in table.primary_key.columns}
    if in_place:
        await conn.execute_core(table.update().where(key == old).values({key.name: new}))
    else:
        row = (await conn.execute_core(select(table).where(key == old))).one()._mapping
        await conn.execute_core(table.insert().values({**row, key.name: new}))
    for reference in REFERENCES:
        if reference.to != kind or reference.by != "key":
            continue
        referring = metadata.tables[reference.table]
        column = referring.c[reference.column]
        if reference.of is not None and reference.owner == reference.column:
            # A part keyed by this object's own key (an API source's registration row).
            held = await conn.execute_core(select(column).where(column == old))
            if held.fetchone() is not None:
                await rekey(conn, reference.of, old, new)
            continue
        async with _reaching(conn, reference.table) as there:
            if reference.match is Match.EQUALS:
                await there.execute_core(
                    referring.update().where(column == old).values({column.name: new})
                )
                continue
            if reference.match is Match.LAYOUT:
                await _rename_in_layouts(there, reference, kind, old, new)
                continue
            assert reference.match is Match.MEMBER and reference.path is None, reference
            pk = list(referring.primary_key.columns)
            for found in (await there.execute_core(select(*pk, column))).fetchall():
                members = found._mapping[column.name]
                if members and old in members:
                    await there.execute_core(
                        referring.update()
                        .where(*(c == found._mapping[c.name] for c in pk))
                        .values({column.name: [new if m == old else m for m in members]})
                    )
    if not in_place:
        await conn.execute_core(table.delete().where(key == old))


def _names_column(sql: str, table: TableNames, columns: set[str]) -> bool:
    """Whether SQL text names one of ``columns`` (in lower case) of ``table``: qualified by any
    of the table's names or by an alias the text gives it, or unqualified where the table is the
    only relation read. A ``SELECT *`` names no column, so a text that reaches the column only
    through one is not seen here."""
    try:
        statement = sqlglot.parse_one(sql)
    except SqlglotError as e:
        raise ValueError(f"SQL could not be parsed, so what it reads is unknown: {e}") from e
    stands_for = _stands_for(statement)
    read = [t for t in statement.find_all(exp.Table) if t.name]
    only = len({t.name for t in read}) == 1 and any(
        table.include((t.db or None, t.name)) for t in read if not names_a_cte_in_scope(t)
    )
    return any(
        table.include(_table_of(column, stands_for)) if column.table else only
        for column in statement.find_all(exp.Column)
        if column.name.lower() in columns
    )


def _graph_names_column(declaration: str, table: TableNames, columns: set[str]) -> bool:
    """Whether a property graph's ``declaration`` names one of ``columns`` of ``table``."""
    # REQ-913: admin-rule -- a declaration is the model's, read where a change of a table asks of it.
    tree = sqlglot.parse_one(declaration, read="postgres")
    assert isinstance(tree, CreatePropertyGraph)
    return any(
        table.include((of.db, of.name)) and any(name.lower() in columns for name in named)
        for of, named in columns_named(tree)
    )


async def column_dependents(conn: "Connection", table_id: int, column: str) -> list[Dependent]:
    """The objects that refer to one COLUMN of a table: the relationships keyed on it, the views,
    materialized views and metrics whose SQL names it, and the row filters on the table whose
    predicate names it, each by any name SQL may give the table and the column. What
    becomes of each when the column is dropped is the consequences gate's to say (REQ-1969).
    ``LookupError`` when there is no such table."""
    attributes = await _attributes(conn, ObjectRef("table", table_id))
    table_name = attributes["name"]
    blocking: dict[ObjectRef, set[str]] = {}

    rel = metadata.tables["relationships"]
    keyed = (
        ("source_table_id", ("source_column",)),
        ("target_table_id", ("target_column",)),
        ("via_table_id", ("via_source_column", "via_target_column", "via_type_column")),
    )
    rows = (await conn.execute_core(select(rel))).fetchall()
    for row in rows:
        r = row._mapping
        for end, columns in keyed:
            for named in columns:
                # A composite key lists several columns.
                if r[end] == table_id and r[named] and column in key_list(r[named]):
                    blocking.setdefault(ObjectRef("relationship", r["id"]), set()).add(
                        f"relationships.{named}"
                    )

    # SQL names a table and its columns by any of their names (REQ-2438); a retired column's name
    # is no longer its own (REQ-2248).
    tc = metadata.tables["table_columns"]
    held = await conn.execute_core(
        select(tc.c.column_name, tc.c.alias).where(
            tc.c.table_id == table_id, tc.c.retired.is_(False)
        )
    )
    called = {
        said
        for said, name in columns_by_name(
            {"columns": [dict(r._mapping) for r in held.fetchall()]}
        ).items()
        if name == column
    }

    texts = (
        ("registered_tables", "view_sql", "table", "id"),
        ("materialized_views", "custom_sql", "materialized_view", "id"),
        ("metrics", "expression", "metric", "name"),
    )
    for table, text_column, kind, key in texts:
        tbl = metadata.tables[table]
        found = await conn.execute_core(
            select(tbl.c[key], tbl.c[text_column]).where(tbl.c[text_column].isnot(None))
        )
        for owner, text in found.fetchall():
            if kind == "table" and owner == table_id:
                continue
            if not text:
                continue
            if _names_column(text, attributes["names"], called):
                blocking.setdefault(ObjectRef(kind, owner), set()).add(f"{table}.{text_column}")

    # REQ-2515: a graph whose declaration names the column: as a property, or as a key.
    graphs = metadata.tables["property_graphs"]
    for owner, text in (
        await conn.execute_core(select(graphs.c.name, graphs.c.definition))
    ).fetchall():
        if _graph_names_column(text, attributes["names"], called):
            blocking.setdefault(ObjectRef("property_graph", owner), set()).add(
                "property_graphs.definition"
            )

    # A row filter defined on the table whose predicate names the column: it would fail for
    # every reader of that role once the column is gone. The predicate is stored encrypted
    # (REQ-686); it is decrypted here, in the server that holds the key, read, and neither
    # returned nor logged. A domain-level filter is not read: it is not about this table.
    from provisa.core.repositories import rls as rls_repo  # noqa: PLC0415 — rls imports table

    for rule in await rls_repo.list_all(conn):
        if rule["table_id"] != table_id or not rule["filter_expr"]:
            continue
        predicate = f'SELECT 1 FROM "{table_name}" WHERE {rule["filter_expr"]}'
        if _names_column(predicate, attributes["names"], called):
            blocking.setdefault(ObjectRef("row_filter", rule["id"]), set()).add(
                "rls_rules.filter_expr"
            )

    # REQ-2248: a retired object is served no more, so the column is nothing to it.
    live = {ref: via for ref, via in blocking.items() if not await _is_retired(conn, ref)}
    return await _dependents(conn, live)


async def view_loop(conn: "Connection", name: str, view_sql: str, saved: TableNames) -> list[str]:
    """The loop saving view ``name`` with ``view_sql`` would close — the view names in reading
    order, starting and ending at ``name`` — or ``[]`` when it closes none (REQ-1918).

    A view that reads itself, directly or through other views, cannot be evaluated, and is the
    one way objects could come to block each other's deletion in a circle; it is refused when the
    view is saved. The views are the control plane's rows that carry view SQL, with the one being
    saved taken as given: its SQL, and the names it is ``saved`` under. A view is read by any of its
    names, as :func:`guard` finds it, except that a bare name another table is registered by is
    that table's. SQL that does not parse raises ``ValueError`` naming the view: what it reads is
    unknown.
    """
    tables = metadata.tables["registered_tables"]
    rows = (
        await conn.execute_core(
            select(
                tables.c.table_name,
                tables.c.alias,
                tables.c.domain_id,
                tables.c.schema_name,
                tables.c.view_sql,
            )
        )
    ).fetchall()
    registered = {row.table_name.lower() for row in rows}
    views = {row.table_name: row.view_sql for row in rows if row.view_sql}
    named = {row.table_name: TableNames.of(dict(row._mapping)) for row in rows if row.view_sql}
    views[name] = view_sql
    named[name] = saved

    def is_read(view: str, said: Said) -> bool:
        qualifier, bare = said[0], said[1].lower()
        if qualifier is None and bare in registered and bare != named[view].registered:
            return False
        return named[view].include(said)

    def reads(view: str) -> list[str]:
        try:
            relations, _ = _said_in_sql(views[view])
        except ValueError as e:
            raise ValueError(f"view {view!r}: {e}") from e
        return sorted(v for v in views if any(is_read(v, said) for said in relations))

    path = [name]
    seen: set[str] = set()

    def walk(view: str) -> list[str]:
        for read in reads(view):
            if read == name:
                return [*path, name]
            if read in seen:
                continue
            seen.add(read)
            path.append(read)
            found = walk(read)
            if found:
                return found
            path.pop()
        return []

    return walk(name)


class ViewCallsAgent(ValueError):
    """A view whose SQL calls an agent (REQ-2478): an agent is asked by a person, once, in their
    statement; a view's SQL is expanded into every read and refresh of it."""

    code = "schema.view_calls_agent"

    def __init__(self, view: str, agent: str) -> None:
        self.params = {"view": view, "agent": agent}
        super().__init__(
            f"View {view!r} calls the agent {agent!r}: a view calls no agent. Ask the agent in the "
            "statement that reads the view instead."
        )


def calls_in_sql(sql: str) -> set[str]:
    """The names a SQL text calls that are no function SQL itself knows -- a command's call form,
    in FROM (``FROM name(...)``, ``LATERAL name(...)``) or as a value (``SELECT name(...)``) -- in
    lower case, as an unquoted name is read. Parsed as :func:`names_in_sql` parses a view's SQL;
    text that does not parse raises ``ValueError``: what it calls is unknown."""
    try:
        statement = sqlglot.parse_one(sql)
    except SqlglotError as e:
        raise ValueError(f"SQL could not be parsed, so what it calls is unknown: {e}") from e
    return {call.name.lower() for call in statement.find_all(exp.Anonymous) if call.name}


async def refuse_view_calling_agent(conn: "Connection", view: str, view_sql: str) -> None:
    """Refuse view ``view`` when ``view_sql`` calls an agent, naming both (:class:`ViewCallsAgent`)."""
    try:
        called = calls_in_sql(view_sql)
    except ValueError as e:
        raise ValueError(f"view {view!r}: {e}") from e
    if not called:
        return
    agents = metadata.tables["agents"]
    rows = await conn.execute_core(select(agents.c.name))
    found = sorted(r[0] for r in rows.fetchall() if r[0].lower() in called)
    if found:
        raise ViewCallsAgent(view, found[0])


class ViewCallsServer(ValueError):
    """A view whose SQL calls a function that reads or acts on the server it runs on (REQ-001),
    which no rule of the tables it reads governs."""

    #: Its message says it: the function and why, as a statement that calls it is told.
    code = None
    params: Mapping[str, str] = {}

    def __init__(self, view: str, problem: str) -> None:
        super().__init__(f"View {view!r}: {problem}")


async def refuse_view_calling_server(conn: "Connection", view: str, view_sql: str) -> None:
    """Refuse view ``view`` when ``view_sql`` calls a function that reads or acts on the engine, or
    on a source of a table it names (:class:`ViewCallsServer`), as a read of it does."""
    from provisa.api.app import state  # noqa: PLC0415
    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415
    from provisa.pgwire.call_rights import model_calls_refused  # noqa: PLC0415

    try:
        body = parsed_view(view_sql)
    except SqlglotError as e:
        raise ValueError(f"view {view!r}: SQL could not be parsed: {e}") from e
    if body.find(exp.Func) is None:
        return
    named = {table.name.lower() for table in body.find_all(exp.Table)}
    tables, sources = (metadata.tables[t] for t in ("registered_tables", "sources"))
    rows = await conn.execute_core(
        select(tables.c.table_name, tables.c.alias, sources.c.type).join_from(
            tables, sources, tables.c.source_id == sources.c.id
        )
    )
    types = {
        t for name, alias, t in rows.fetchall() if named & {name.lower(), (alias or "").lower()}
    }
    problem = model_calls_refused(body, types, state)
    if problem is not None:
        raise ViewCallsServer(view, problem)


async def refuse_agent_a_view_calls(conn: "Connection", agent: str) -> None:
    """Refuse saving agent ``agent`` when a view's SQL calls that name, naming both
    (:class:`ViewCallsAgent`)."""
    tables = metadata.tables["registered_tables"]
    rows = await conn.execute_core(
        select(tables.c.table_name, tables.c.view_sql).where(tables.c.view_sql.isnot(None))
    )
    for view, view_sql in sorted(rows.fetchall()):
        try:
            called = calls_in_sql(view_sql) if view_sql else set()
        except ValueError as e:
            raise ValueError(f"view {view!r}: {e}") from e
        if agent.lower() in called:
            raise ViewCallsAgent(view, agent)


async def circle_of(conn: "Connection", ref: ObjectRef) -> list[ObjectRef]:
    """The OTHER objects that block ``ref`` and are in turn blocked by it — empty when there
    are none, which is the case on any control plane written through the model store.

    Only a damaged control plane holds such a circle (views saved reading each other before that
    was refused, a role parent loop written around the save check). A deletion is refused there
    like any other; this names the members so that the operator can edit one of them.
    """
    blocked_by: dict[ObjectRef, list[ObjectRef]] = {}
    frontier = [ref]
    while frontier:
        current = frontier.pop()
        if current in blocked_by:
            continue
        blocked_by[current] = [d.ref for d in await guard(conn, current)]
        frontier.extend(blocked_by[current])
    # ``blocked_by`` holds everything that blocks ref, at any distance. A member of ref's circle
    # is one of those that ref blocks in turn: one from which ref is reachable.
    reaches_ref = {ref}
    grew = True
    while grew:
        grew = False
        for node, blockers in blocked_by.items():
            if node not in reaches_ref and any(b in reaches_ref for b in blockers):
                reaches_ref.add(node)
                grew = True
    return sorted(reaches_ref - {ref}, key=lambda o: (o.kind, str(o.id)))


async def prune_state_parts(model_db: "Database", state_db: "Database") -> dict[str, int]:
    """Remove the rows of this region's state store whose model owner no longer exists, by
    ``table.column`` (REQ-1922). Returns what was removed.

    An object of the model can have parts kept in each region's state store (a table's file
    mtimes, an MV's refresh log and delta ledger). Removing the object removes the parts in the
    region that removed it (``remove_parts``); every other region of the org removes its own here,
    at boot and on every model reload. This is the ongoing cross-region consistency sweep a
    model shared by separate state stores needs while the deployment runs — not a conversion of
    an earlier install."""
    from provisa.core.store_sides import MODEL_SIDE, STATE_SIDE, side_of

    removed: dict[str, int] = {}
    for reference in REFERENCES:
        if reference.standing is not Standing.PART or side_of(reference.table) != STATE_SIDE:
            continue
        kind = KINDS[reference.to]
        if side_of(kind.table) != MODEL_SIDE:
            continue
        owner_column = {"key": kind.key, "name": kind.name}[reference.by]
        assert owner_column is not None  # a part held by name names a kind that has one
        owners = metadata.tables[kind.table]
        part = metadata.tables[reference.table]
        async with model_db.acquire() as conn:
            live = {r[0] for r in (await conn.execute_core(select(owners.c[owner_column])))}
        async with state_db.acquire() as conn:
            held = {
                r[0] for r in await conn.execute_core(select(part.c[reference.column]).distinct())
            }
            orphaned = sorted(held - live, key=str)
            if orphaned:
                result = await conn.execute_core(
                    part.delete().where(part.c[reference.column].in_(orphaned))
                )
                removed[f"{reference.table}.{reference.column}"] = result.rowcount
    return removed
