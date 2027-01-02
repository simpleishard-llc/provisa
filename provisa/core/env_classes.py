# Copyright (c) 2026 Kenneth Stott
# Canary: 9f27b4c1-3ad8-4e60-8c15-7b0e2d94af63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an environment copy carries, stated as an ALLOW-LIST (REQ-1489).

Every table in the org schema falls in exactly one class, and the classification is exhaustive by
construction: :data:`CLASSIFIED` is checked against ``schema_org``'s own metadata by a test that
fails on any table carrying no classification. The failure mode for a table somebody added and
forgot is therefore a red test, not a copied secret.

It is an allow-list and not an exclusion list for the same reason. An exclusion list is safe only
while it is complete, and it stops being complete the moment a table is added — which is exactly
when nobody is looking at it. Under an allow-list a new table travels only when someone writes its
name down here, and the test makes writing it down unavoidable.
"""

# Requirements: REQ-1489, REQ-1491, REQ-1492, REQ-1539

from __future__ import annotations

#: The governed model. This is what an environment IS, and all of it travels.
CARRIED: frozenset[str] = frozenset(
    {
        "domains",
        "data_products",  # REQ-1634: domain-scoped metadata, travels with the domain it belongs to
        # REQ-1634: a product's members travel with the product and the tables and commands.
        "data_product_tables",
        "data_product_commands",
        # REQ-2180: a product's offers and the contracts derived from them travel with it.
        "data_product_offers",
        "data_product_offer_contracts",
        "naming_rules",
        "registered_tables",
        "table_columns",
        "relationships",
        # REQ-1934: the operator's accepted and dismissed constraints are decisions about the
        # model's tables, so they travel with them.
        "profiler_constraints",
        # REQ-2147: a steward's classification decisions are about the model's columns, as the
        # constraints are, so they travel with them.
        "profiler_classifications",
        # REQ-2189: a saved ERD layout is stored in the model and versions with the environment.
        "erd_layouts",
        "erd_layout_domains",
        "erd_layout_tables",
        "metrics",
        "property_graphs",  # REQ-2515: a declared graph travels with the tables it names
        "agents",  # REQ-2465: an agent travels with the domains, roles and commands it names
        # ``roles`` and ``user_role_assignments`` are additionally SEEDED_AT_CREATION: CARRIED,
        # but only by a creation. See that class for why no later copy touches them.
        "roles",
        # REQ-1539: assignments travel with the roles they name. WHAT a role may do is the
        # environment's own answer -- dev's ``developer`` can be unrestricted while prod's holds
        # nothing -- and that answer is worthless if nobody is assigned the role here. Copying the
        # assignment carries no new right: the person arrives holding exactly what they held in the
        # environment this one came from, and every capability behind the name is re-read from THIS
        # environment's ``roles`` row.
        "user_role_assignments",
        # REQ-1382: what the org records of its members travels with who holds which role: a
        # row rule on an attribute admits nobody in an environment where nobody has one.
        "user_attributes",
        "rls_rules",
        "table_write_grants",  # REQ-2074: a table's write grants travel with its row filters
        "tags",
        "tag_param_values",
        "tag_assignments",
        # REQ-2278: a column rule on a tag or a classification travels with the tags and the
        # roles it names, as a row filter on a tag does.
        "column_rules",
        "glossary_terms",
        "judgment_bases",  # REQ-2094: the named bases judgments cite, as the glossary travels
        "glossary_term_refs",
        "glossary_term_value_refs",  # REQ-2385: a term bound to one value of a column
        "glossary_term_edges",
        "glossary_term_experts",
        "glossary_term_commands",  # REQ-2178: the commands that carry a term out
        "glossary_term_statements",  # REQ-2237: what an imported ontology stated about a term
        "glossary_term_sources",  # REQ-2247: the catalogs a term was sourced from
        "glossary_term_domains",
        "materialized_views",
        "calendars",
        "kafka_topics",
        "api_endpoints",
        "tracked_functions",
        "tracked_webhooks",
        "scheduled_triggers",  # REQ-1003: a branch's triggers are definitions until promoted
        "table_meta_links",
        # REQ-1919: that a configuration seeded this model store. A created environment opens
        # holding the model it was copied from, so it is seeded too; like ``roles``, only when
        # an environment is created.
        "model_seed",
        # REQ-2221: the connectors an org offers: a version runs where the model's branches say.
        "connectors",
        # REQ-1921/1922: the regions an org selects travel with its model; the stores they name
        # are bindings (IDENTITY_ONLY).
        "org_regions",
        # REQ-2281: an entity is a definition of the model, so it travels with its aliases, column
        # rules and groundings, in foreign-key order.
        "entities",
        "entity_aliases",
        "entity_column_rules",
        "entity_groundings",
    }
)

#: CARRIED, but only when the environment is being CREATED (REQ-1539). These two say WHO MAY DO
#: WHAT, and a new environment needs them or it opens with nobody able to act -- so they are seeded
#: from the environment it came from. Afterwards they are that environment's own answer and no
#: later copy touches them. A merge is a statement about the MODEL, and prod's ``developer`` row
#: holding nothing is precisely the guarantee a merge from an unrestricted dev must not overwrite;
#: were these to travel on merge, the review path itself would become the escalation route.
SEEDED_AT_CREATION: frozenset[str] = frozenset(
    {"roles", "user_role_assignments", "user_attributes", "model_seed"}
)

#: The source rows carry their id, type and governance fields; WHERE THEY POINT stays behind
#: (REQ-1491). They cannot simply be excluded — registered_tables references a source, and dropping
#: the row would cascade the model away — so they travel stripped, and the environment marks them
#: unbound rather than leaving a blank host the connection builder would read as localhost:5432.
IDENTITY_ONLY: frozenset[str] = frozenset({"sources", "api_sources", "kafka_sources", "stores"})

#: Never copied: a credential or an identity. ``user_role_assignments`` used to be here, on
#: REQ-1492's reasoning that a copied environment inheriting where it points TOGETHER WITH
#: permission to write there was a compound failure. REQ-1539 answers that where it actually arose:
#: the escalation was REQ-1528 conferring ``developer`` -- ``write`` included -- on whoever created
#: an environment, not the assignment a member already held. Withholding the assignments instead
#: left an environment in which nobody could do anything and made rights look like a property of
#: the environment rather than of the person.
#: ``user_idp_attributes`` (REQ-1383) is what each identity provider said at a sign-in to THIS
#: environment; it is rewritten there at the next one.
NEVER_SENSITIVE: frozenset[str] = frozenset(
    {
        "org_secrets",
        "user_directory",
        "user_idp_attributes",
        # REQ-2219: the role claims each identity provider sent at a sign-in to this environment,
        # rewritten there at the next one, as user_idp_attributes is.
        "user_idp_roles",
        # REQ-2219: what each person is entitled to within a role, and when it ends: grants
        # keyed by this environment's principals, as the directory is. A role's defaults
        # (roles.default_entitlements) travel with the role; a person's narrowing and expiry
        # are this environment's own answer, and carrying them through a merge would be a way
        # to grant or to widen a right, the escalation REQ-1539 closed for roles.
        "entitlements",
        "entitlement_expiries",
        # REQ-2219: a grant waiting on a typed email attaches to this environment's principal.
        "entitlement_pending",
        # REQ-2219: what each person's entitlements come to, computed from those rows: this
        # environment's own, as they are.
        "effective_entitlements",
        # REQ-2180: a bid is keyed by this environment's principals and what accepting it granted
        # them, as the entitlements are.
        "data_product_bids",
        # REQ-2180: a product suggestion is keyed by this environment's principals (who made it,
        # who it went to), as a bid is.
        "product_suggestions",
        "product_suggestion_tables",
    }
)

#: Never copied: runtime state and evidence, which belong to the environment that PRODUCED them.
#: ``catalog_bindings`` is here rather than with the model because its vendor_ref and physical_key
#: address another environment's external catalog.
NEVER_RUNTIME: frozenset[str] = frozenset(
    {
        "mv_build_state",
        "mv_refresh_log",
        "mv_delta_ledger",
        "relationship_candidates",
        # REQ-2495: what this environment's BI sources proposed, until a person decides on each.
        "bi_proposals",
        # REQ-413: this environment's discovery runs and their progress.
        "discovery_runs",
        # REQ-413: what each of those runs read, shown and left out.
        "discovery_run_proposals",
        "creation_requests",
        # REQ-2216: the approve and decide calls this environment already answered.
        "idempotent_calls",
        "live_query_state",
        "file_source_mtimes",
        "node_ids",
        "rel_ids",
        "query_audit_log",
        "query_audit_start",  # REQ-2410: the statements started, at Guaranteed
        "query_audit_gap",  # REQ-2410: the periods the log lacks records for
        "sla_breach_log",
        "source_catalog_cache",
        "events",
        "event_status",
        "node_freshness_state",
        # REQ-1912: which replicas this environment promoted and built. Its replicas live in its
        # own store schema, so their state describes nothing another environment has.
        "replica_state",
        "session_temp_schemas",  # REQ-1926: the schemas sessions hold temporary tables in
        "graph_sessions",  # REQ-2176: each principal's ephemeral graph session
        "graph_session_statements",  # REQ-2446: the write statements that built those sessions
        "graph_projections",  # REQ-2448: the graphs projected in those sessions
        "paused_agent_answers",  # REQ-2469: agents' answers waiting for a person's browser
        "replica_build_log",  # the builds that ended, of those replicas
        # REQ-1923: where this environment's replicas of a mail source were read to.
        "mail_sync_state",
        # REQ-2054: when this environment's triggers last ran, and how.
        "trigger_runs",
        "trigger_run_log",  # REQ-2054: each of those runs, for the load view
        # REQ-2282: where this environment's text embeddings stand, in its own store.
        "text_embedding_runs",
        "preserved_snapshots",
        "admin_audit_log",
        # REQ-2266: the access reviews of this environment's grants, and their decisions.
        "access_reviews",
        "access_review_rows",
        # REQ-2425: each person's favorites in this environment, naming its own tables and metrics.
        "favorites",
        # REQ-2465: each person's own values for the settings of this environment's agents.
        "agent_setting_values",
        # REQ-2471: what each person approved this environment's agents to do, and what they did.
        "agent_approvals",
        "agent_own_actions",
        # REQ-2411: this environment's shared channels: members, invitations and posts.
        "channels",
        "channel_members",
        "channel_invitations",
        "channel_posts",
        # REQ-2098: the image builds made in this environment.
        "code_source_builds",
        # REQ-2105: what this environment's code sources spent on the LLM service.
        "code_source_llm_usage",
        # REQ-1174: what this environment's roles spent of their LLM budgets.
        "role_llm_usage",
        # REQ-2478: what the calls of this environment's commands took.
        "command_usage",
        # REQ-2106: what this environment's code sources cached and indexed for themselves.
        "code_source_cache",
        "code_source_vectors",
        # REQ-2185: its own reference library; a document is added to the environment whose
        # assistants draw on it.
        "reference_collections",  # REQ-2389: its folders and repositories, as its documents
        "reference_documents",
        "reference_document_domains",
        "reference_passages",
        # REQ-2208: the tags on its documents and their sections, which go where the documents go.
        "reference_document_tags",
        # REQ-2208: the citations of its documents and their sections, by tags' definitions and
        # assignments, which go where the documents they cite go.
        "reference_citations",
        # REQ-2185 (GRAPH RETRIEVAL): its glossary terms' embeddings, by its own vector model,
        # made again from its own terms wherever they are missing or stale.
        "glossary_term_vectors",
        # REQ-2179: the glossary's scans of this environment's library documents and the review
        # queue of the terms they propose, drafts until a steward decides on them.
        "glossary_term_scans",
        "glossary_term_drafts",
        # REQ-2259, REQ-2145: the tag losses confirmed in this environment, evidence of its own moves.
        "glossary_tag_losses",
        # REQ-1387: what this environment's own sources were found to be missing.
        "source_losses",
        # REQ-2237: the ontologies imported into this environment's glossary and the alignments
        # proposed for them, until a steward decides on each and applies the import.
        "glossary_ontology_imports",
        "glossary_ontology_items",
        "glossary_ontology_alignments",
        "catalog_bindings",
        # REQ-2294: the URIs this environment's own publishes sent.
        "exported_uris",
        # REQ-2247: what this environment last exchanged with its own Syncing entries' systems.
        "catalog_exchanges",
        # REQ-2247: the standing choices of this environment's own Syncing entries.
        "catalog_standing_choices",
        # REQ-2247: the runs of this environment's own Syncing entries.
        "catalog_sync_runs",
        # REQ-2259: the publishes of this environment's own Syncing entries, per data product.
        "catalog_publishes",
        "catalog_publish_products",
        "email_send_authority_audit",
        # REQ-1742: grpc_remote_router.py's own per-table registration log for this process's
        # grpc_remote sources — nothing else reads it, and it belongs to the environment that
        # produced the registration, same as the other operational logs above.
        "provisa_sources",
        # REQ-1914: the environment's own config stamp. The database advances it for every write
        # a copy or a merge makes to this environment's tables; carrying another environment's
        # value over it would move it backwards and hide a change from the workers watching it.
        "config_stamp",
        # REQ-2307: the versions of its own objects, drawn from its own stamp by the same triggers.
        "object_versions",
        # REQ-1914: the workers reading this environment's model.
        "source_watchers",
        # REQ-231: the writes made in this environment, as its own workers find them.
        "table_write_marks",
        # REQ-1914: what this environment's engine catalogs were made of.
        "engine_attaches",
        # The layout this environment's schema was given: its own DDL's, which no copy changes.
        "schema_layout",
        # REQ-1174: the secret its own usage rows' ids are digested with.
        "usage_row_key",
        # REQ-1939: an environment's synthetic datasets belong to it alone -- they replace its
        # bindings with data in its own store -- so no copy or promotion carries them.
        "synthetic_datasets",
        "synthetic_dataset_tables",
        "synthetic_report",
        # REQ-1942: what its sources were bound to before generating bound them to its
        # synthetic store; restored there, and nowhere else.
        "synthetic_source_bindings",
        # REQ-1942: how long its own generations took, in its own store.
        "synthetic_generations",
        # REQ-2091: the adequacy checks run on its own fakes and rules, with their run times.
        "fake_adequacy_checks",
        # REQ-2094: its own review queue, about its own judgments.
        "judgment_findings",
        # REQ-2129: derived from its own compiled views by its own model build.
        "lineage_edges",
        # REQ-2229: what the tools pointed at this environment reported to it.
        "openlineage_run_datasets",
        # REQ-2263: the dataset facets those tools reported to it.
        "openlineage_dataset_facets",
        # REQ-2125: resolved from its own contracts by its own model build.
        "checker_targets",
        # REQ-2219: derived from its own entitlement rows by its own model build.
        "object_owners",
        # REQ-194: its own names table and refused clashes, from its own model build.
        "model_names",
        "model_name_clashes",
        # REQ-2132: its own checkers' latest scans.
        "checker_latest_runs",
        # REQ-2158: its own members' latest declared-logical-type checks.
        "contract_type_checks",
        # REQ-2371: its own relationships' latest scheduled kind checks.
        "relationship_check_runs",
        # REQ-2147: its own scans for sensitive values inside text, and the hints they left.
        "profiler_sensitive_scans",
        "profiler_sensitive_hints",
        # REQ-2228: what this environment's dbt source last read from its own manifest. The
        # manifest comes through the source's binding and states the databases and schemas of the
        # dbt target that built it, so like catalog_bindings it addresses this environment's
        # warehouse; another environment reads its own.
        "dbt_manifests",
        # REQ-2228, REQ-858: what this environment's dbt runs last built.
        "dbt_node_runs",
        # REQ-2281, REQ-2282: a steward's history and findings about this environment's entities
        # (exclusions, text edges and their log, the names the statistical model found) stay with
        # the environment whose data produced them.
        "entity_exclusions",
        # REQ-2375: and what its stewards decided of its held hub rows, by its own hub keys.
        "entity_held_decisions",
        "entity_edge_exclusions",
        # REQ-2394: its own hub rows' keys, which those name, and its linked rows'.
        "entity_hub_keys",
        "entity_row_keys",
        # REQ-2281: its own stewards' bulk accepts, undone where they were made (term ids are the
        # environment's own).
        "term_edge_change_sets",
        "entity_text_edges",
        "text_entity_names",
        "text_entity_sources",
    }
)

#: Classified PER KEY, not per table: the settings keys that name an external target or a
#: per-environment runtime stay behind, and the rest of the org's settings travel.
PARTIAL: frozenset[str] = frozenset({"org_settings"})

#: The org_settings key PREFIXES that never travel — each names an external target or a runtime
#: belonging to one environment. Prefixes rather than exact keys because these are namespaces
#: (``metadata_export.endpoint``, ``cache.redis_url``), and an exact list would miss the next key
#: added inside one.
#: REQ-2122: ``catalogs`` names the external catalogs and how to sign in to them.
NEVER_SETTING_PREFIXES: tuple[str, ...] = (
    "metadata_export",
    "catalogs",
    "redirect",
    "cache",
    # REQ-2180: the system an environment's access requests go to is the environment's own.
    "offer_hook",
)

#: Every table name this module classifies. The test asserts it equals ``schema_org``'s metadata.
CLASSIFIED: frozenset[str] = CARRIED | IDENTITY_ONLY | NEVER_SENSITIVE | NEVER_RUNTIME | PARTIAL


def carries_setting(key: str) -> bool:
    """Whether an ``org_settings`` key travels with an environment copy (REQ-1489).

    Default-CARRY within a table that is already classified PARTIAL: the excluded namespaces are
    named, and a governance setting added later travels, which is what an operator expects of a
    setting that is part of the model.
    """
    head = key.split(".", 1)[0]
    return head not in NEVER_SETTING_PREFIXES


#: The column an IDENTITY_ONLY row says where its connection came from in (REQ-1491, REQ-1942):
#: given in this environment (OWN), copied from the parent as the parent wrote it (COPIED), or
#: none (UNBOUND). An environment's sources are its own once created: a copied connection is the
#: environment's to read and edit, and nothing is resolved through the parent. COPIED is kept
#: apart from OWN for one reason: a Direct mutation never writes through a connection the
#: environment did not give itself -- that one reaches its parent's data.
BINDING_COLUMN = "binding"
OWN = "own"
COPIED = "copied"
UNBOUND = "unbound"
#: REQ-1942: bound to a synthetic store by generating a Test (synthetic) environment's model. The
#: row's ``type`` is the store's, its connection columns are cleared and its ``synthetic`` column
#: names the store schema; the platform resolves the store. An environment created from it copies
#: that binding like any other and reads the same generated data.
SYNTHETIC = "synthetic"
BINDINGS = (OWN, COPIED, UNBOUND, SYNTHETIC)


def model_type(row: dict) -> str:
    """The type the MODEL gives the source ``row`` (a ``sources`` row): its ``type``, except
    while it is bound to a synthetic store, when ``type`` is the store's and the model's is kept
    in ``synthetic`` (REQ-1942). What a merge, a deploy and a tree compare and carry."""
    if row[BINDING_COLUMN] == SYNTHETIC:
        return row["synthetic"]["model_type"]
    return row["type"]


#: An environment's data modes (REQ-1942); prod has none -- it is always real.
INHERIT = "inherit"
UNBOUND_MODE = "unbound"
TEST_FAKE = "test_fake"
TEST_SYNTHETIC = "test_synthetic"
DATA_MODES = (INHERIT, UNBOUND_MODE, TEST_FAKE, TEST_SYNTHETIC)

#: What a mutation in an environment does (REQ-1942): refused, naming the environment (the
#: default); kept in the environment's own change log, the data underneath never changed
#: (reversible); or applied to data the environment owns, never through an inherited source
#: (direct).
REFUSED = "refused"
REVERSIBLE = "reversible"
DIRECT = "direct"
MUTATION_HANDLINGS = (REFUSED, REVERSIBLE, DIRECT)


def landing_binding(data_mode: str | None) -> str:
    """What a source row new to an environment carries (REQ-1942): its connection copied from the
    environment it comes from, as written there, in every mode that reads the parent's data --
    Inherit, and both Test modes -- and none in Unbound, or in prod (``None``)."""
    if data_mode is None or data_mode == UNBOUND_MODE:
        return UNBOUND
    if data_mode not in DATA_MODES:
        raise ValueError(f"unknown data mode {data_mode!r}; one of {DATA_MODES}")
    return COPIED


#: The columns of an IDENTITY_ONLY table that say WHERE the environment points, per REQ-1491.
#: These stay behind. Everything else on those tables is identity or governance and travels.
#:
#: ``sources.mapping`` is here because REQ-1489's amendment classifies it PER KEY by the connector
#: that owns it, and the declaration is DEFAULT-DENY: until a connector names the mapping keys that
#: are governance, none of its keys are, so the bag stays behind whole. That is the requirement's
#: own stated behaviour for a connector that declares nothing — not a placeholder standing in for
#: the per-key split, which lands with the connector declarations.
#: ``cdc`` is a per-environment runtime fact for the same reason a cache setting is: it names slots
#: and publications in the database this environment happens to point at.
BINDING_COLUMNS: dict[str, frozenset[str]] = {
    "sources": frozenset(
        {
            "host",
            "port",
            "database",
            "username",
            # REQ-1695: a password reference names a credential in the vault. A merge or deploy
            # carries neither the credential nor the name of one; a source new to an environment
            # that reads its parent's data copies the name as the parent wrote it (REQ-1942).
            "password_ref",
            "dialect",
            "path",
            "federation_hints",
            "mapping",
            "cdc",
            "synthetic",
        }
    ),
    "api_sources": frozenset({"base_url", "spec_url", "auth"}),
    "kafka_sources": frozenset({"bootstrap_servers", "schema_registry_url", "auth_type"}),
    "stores": frozenset({"url"}),  # REQ-1922: where a region's data is kept is the environment's
}


#: A source with no connection: its binding columns as an unbound row holds them.
CLEARED_SOURCE_CONNECTION: dict[str, object] = {
    "host": "",
    "port": 0,
    "database": "",
    "username": "",
    "password_ref": "",
    "dialect": "",
    "path": None,
    "federation_hints": {},
    "mapping": {},
    "cdc": None,
    "synthetic": None,
}


#: REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): the columns of a CARRIED table that
#: are the environment's own record, as a NEVER_RUNTIME table's rows are: never written to a model
#: file, never carried by a copy but a clone's, and kept by a deploy as the environment holds them. The columns an
#: entity's builds read are named by this environment's table ids, which another's are not.
RUNTIME_COLUMNS: dict[str, frozenset[str]] = {"entities": frozenset({"value_sources"})}


def binding_columns(table: str) -> frozenset[str]:
    """The columns of ``table`` that no copy ever supplies, plus its boundness marker.

    Raises for a table that is not IDENTITY_ONLY: asking which of a CARRIED table's columns are
    bindings is a question with no answer, and answering it with an empty set would silently carry
    a connection value the day somebody moved one.
    """
    if table not in IDENTITY_ONLY:
        raise KeyError(f"{table!r} is not an IDENTITY_ONLY table; it has no binding columns")
    return BINDING_COLUMNS[table] | {BINDING_COLUMN}
