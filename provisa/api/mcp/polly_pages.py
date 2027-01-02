# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e12c9-40d6-4f8a-9e15-c7a2d86f0b41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every route of the app, and what Polly can do with it: the one table.

A row says how a page is set (navigate's ``state`` keys, or query parameters on its route) and
what read_screen reports for it beyond the visible fields and result grids. The table is written
into Polly's system prompt, and tests/unit/test_polly_pages.py fails when a route of
provisa-ui/src/App.tsx has no row, or a route that publishes to screenState says it does not.
"""

from __future__ import annotations

from typing import NamedTuple

from provisa.api.mcp.prompt_guide import CUT, TABLE_EDITOR, about

FIELDS = "visible fields"

# What a section of the guidance about opening an Explore page is ``about``: open to a person who
# holds query_development (REQ-2469). No tool or action, and never a word of the text.
EXPLORE = "explore_pages"

# What a section of the guidance about building an agent is ``about``: open to a person who holds
# agent_rw (REQ-2465). No tool or action, and never a word of the text.
BUILD_AGENTS = "build_agents"

# The pages query_development opens, as App.tsx gates them. /explore is not one: it is a chat.
EXPLORE_PAGES: frozenset[str] = frozenset(
    {
        "/query",
        "/schema",
        "/graph",
        "/sparql",
        "/sql",
        "/grpc",
        "/jsonapi",
        "/odata",
        "/openapi",
        "/python",
        "/notebook",
        "/science",
    }
)


class PollyPage(NamedTuple):
    """A page's row. What is said of an action only some may take is a section of its own
    (``about`` the action, ended by ``CUT``), left out for a person it is not open to."""

    what: str
    sets: str = "nothing beyond opening it"
    reads: str = FIELDS
    # The page shows objects' tag chips (it mounts the tag control): read_screen reports each
    # object's tags, and the chips and the picker are the controls TAG_CONTROLS names.
    tags: bool = False


PAGES: dict[str, PollyPage] = {
    "/": PollyPage("redirects to the first page the person may open"),
    "/setup": PollyPage("redirects to /"),
    "/login": PollyPage("sign in; only a signed-out visitor sees it"),
    "/register": PollyPage("register; only a signed-out visitor sees it"),
    "/welcome": PollyPage("a new org's welcome"),
    "/docs": PollyPage("the product documentation"),
    "/demos/:name": PollyPage("a named demo's opening page"),
    "/sources": PollyPage(
        "data sources"
        + about("createSource")
        + ". + Source opens the picker of every source type; the JDBC form picks a "
        "driver (jdbc-source-driver-select), fills its URL or host fields, and Detect "
        "(jdbc-source-detect) ticks the capabilities the source passes. A driver jar is a file on "
        "the user's machine: they choose it themselves" + CUT,
        "?source= etc. as its links do",
        tags=True,
    ),
    "/tables": PollyPage(
        "the registered tables, as a list or the ERD",
        "query parameters: view=erd, table=<id> (its panel), section=<section> (tab within the "
        "panel: quality opens the Quality tab with profiler results), domains=<a,b> (only these "
        "shown), objects=<domain.table,...> (highlighted), collapsed=<a,b> or collapsed=all, "
        "layout=<saved layout name>, profile=<run id or latest> (with table: its Profile Runs "
        "dialog) and profileView=<terrain, relationsMap, jointCloud, driftStrata, drift, columns, "
        "quantiles, histogram, top_values, ...> (the result shown in it; columns when absent), as "
        "in /tables?table=<id>&profile=latest&profileView=terrain; review=constraints or "
        "review=classifications (with table: the review of its latest run's proposed constraints "
        "or suggested classifications); suggestions=<table id> (the product suggestions naming "
        "that table)" + about(TABLE_EDITOR) + ". + Model (tables-model-toggle) "
        "opens the entity/fact form; "
        "its drop down (tables-model-menu) offers tables-model-entity-fact, tables-model-star "
        "and tables-model-vault, the Star Schema and Data Vault wizards, stepped with wizard-next "
        "and wizard-back and ended with wizard-create" + CUT + ". + Quality tab: "
        "table-read-view-profile-runs opens the Profile Runs modal with the profile terrain",
        "inputs: view, table, domains, objects, modeling (entityFact, star, vault or null), "
        "wizardStep (number, count, title), erdView, collapsed, expanded, layout, layoutUnsaved, profile, "
        "profileView",
        tags=True,
    ),
    "/relationships": PollyPage(
        "relationships, as a list or the same ERD. A relationship's edit form sets its Kind "
        "(relationship-kind: identity, lookup, hierarchical or related); until a steward picks "
        "one the Select "
        "shows the suggested kind, and the detail reads it as suggested. The read view and the "
        "edit form show the entity edges the stored kind yields (relationship-entity-edges): an "
        "identity feeds entity resolution and yields none, a lookup feeds attributes and yields "
        "none; a hierarchical or related relationship whose ends resolve to "
        "entities is an entity edge by itself, under its own name, with no term edge to confirm; "
        "relationship-entity-edges-problem when it cannot be read. A changed kind, once saved, re-derives the edges",
        "query parameters: view=erd, relationship=<id>, domains, objects, collapsed, layout, "
        "as /tables; discover=new (the Discover relationships dialog setting up a run) or "
        "discover=<run id> (the dialog showing that run); sqlModeling=open (the SQL modeling "
        "workbench)",
        "inputs: view, relationship, domains, objects, erdView, collapsed, expanded, layout, "
        "layoutUnsaved, discover",
        tags=True,
    ),
    "/team": PollyPage("the org's members"),
    "/security": PollyPage("redirects to /security/roles"),
    "/security/roles": PollyPage("roles", tags=True),
    "/security/rls": PollyPage("row-level security rules", tags=True),
    "/query": PollyPage("GraphQL explorer", "state.query", "editor"),
    "/schema": PollyPage("the schema explorer: the ERD, as on /tables with view=erd"),
    "/graph": PollyPage("Cypher graph", "state.query, state.view", "editor"),
    "/sparql": PollyPage("SPARQL graph", "state.query", "editor"),
    "/sql": PollyPage("SQL editor", "state.sql", "editor, result grids"),
    "/nl": PollyPage("the old address of Ask your data: it opens /agents/ask_your_data"),
    "/grpc": PollyPage(
        "gRPC explorer",
        "state.grpcMethod, state.grpcBody",
        "inputs: method, body, status, error",
    ),
    "/jsonapi": PollyPage(
        "JSON:API explorer",
        "state.jsonapiUrl",
        "inputs: url, table, fields, include, filter, sort, status, error",
    ),
    "/odata": PollyPage(
        "OData explorer: the service root and metadata addresses to paste into Excel, Power BI or "
        "any OData client, and the role's entity sets, each with a query builder and its rows",
        "state.odataUrl, a read of one entity set as /data/odata/<set>?<options> with any of "
        "$filter, $select, $expand, $orderby, $top, $skip, $count=true, opened in its panel with "
        "those options set, for the user to press Run",
        "inputs: entitySets, set, url, filter, select, expand, orderby, top, skip, count, status, "
        "error, rows, total, nextPage, warnings, handoffError",
    ),
    "/openapi": PollyPage(
        "OpenAPI docs",
        "state.openApiUrl, state.openApiBody",
        "inputs: operation, parameters, body, requestUrl, status, error",
    ),
    "/python": PollyPage("Python tab", "state.code, state.newTab, state.title", "editor"),
    "/notebook": PollyPage("Notebook tab", "state.cells, added unrun for the user to press Run"),
    "/science": PollyPage("redirects to /python"),
    "/explore": PollyPage(
        "the MCP explorer: a separate chat, not yours, in which an assistant answers with the governed "
        "MCP tools under the active role; the tool calls of its last answer are listed as badges, "
        "and a run_sql call's badge shows its statement and its explain"
        + about(EXPLORE)
        + ". To carry its statement "
        "to another tab, read it from the run_sql call's sql and navigate to /sql with it as "
        "state.sql, or to /python with a script that runs it (import provisa_client) as "
        "state.code" + CUT,
        "state.mcpQuestion, a question for its assistant, put in its input unsent: the user presses "
        "Send, so tell them it waits there; state.mcpConnect true opens its Connect Claude "
        "Desktop panel",
        "inputs: status (idle, running, answered or failed), error, tools (each call of the last "
        "answer: name, status running, done or error, and sql, a run_sql call's statement in "
        "full), draft (the text in its input), messageCount, messages (the last 4: role, text "
        "cut at 500 characters, cut true when it was)",
    ),
    "/views": PollyPage(
        "views",
        "query parameters as /tables: table=<id>, profile=<run id or latest> with profileView, "
        "review=constraints or review=classifications, suggestions=<table id>",
    ),
    "/metrics": PollyPage("governed metrics", tags=True),
    "/agents": PollyPage(
        "the agents the person may use, each with its purpose, its domain, its chat and its "
        "address for MCP clients; the first is Ask your data, /agents/ask_your_data. An agent is "
        "defined on /commands" + about(BUILD_AGENTS) + ". + Agent (agents-new) opens the form of a "
        "new one there, agent-<name>-edit one the person may define, and "
        "agent-ask_your_data-copy a copy of Ask your data to start from" + CUT
    ),
    "/agents/:name": PollyPage(
        "an agent's own page: one conversation with it, not yours, seen as Results or as Chat. "
        "/agents/ask_your_data is Ask your data: type a question into agent-question and press "
        "agent-ask with actions; the answer comes with its rows and how it was answered, and to a "
        "holder of query_development its query in each language (agent-query-tab-sql, -graphql, "
        "-cypher, -grpc, -jsonapi, -openapi), the open one with agent-open-<language>"
    ),
    "/data-products": PollyPage(
        "data products",
        "query parameters: product=<id>, contract=<id>, search=<text>; with product: "
        "table=<dataset id> and profile=<run id or latest> (that dataset's Profile Runs dialog, "
        "profileView as on /tables) or review=constraints or review=classifications (the review "
        "of its latest run), dq=promises or dq=expectations (the product's checks and their "
        "latest runs), rules=<checker table id> (a checker table's contract as its rules); "
        "graph=p:<product id> (its graph) or graph=product-map (the Product map)",
        "inputs: product, contract, search, toReviewOnly, creating, editing",
        tags=True,
    ),
    "/commands": PollyPage(
        "commands. A system command (provisa.<name>, marked System) has a definition no one "
        "edits"
        + about(TABLE_EDITOR)
        + "; a holder of table_registration changes the roles it is granted to with its "
        "panel's pencil 'Edit the roles <name> is granted to' (the Visible To picker, then Save), "
        "and Use default roles returns it to the roles it ships granted to"
        + about("createSource")
        + ". Source edits are "
        "system commands too: provisa.register_source, provisa.update_source and "
        "provisa.remove_source register, change and remove a source as the caller (who needs "
        "source_registration), with the Sources page's checks; a credential is never given as a "
        "value: their secrets argument is a JSON object giving each secret field of the type as "
        "a secret reference, ${secret:NAME} (an organization secret) or ${env:NAME} "
        '({"password": "${secret:NAME}"}), and a secret field given in settings is '
        "refused" + about(TABLE_EDITOR) + ". So are table edits: "
        "provisa.register_table, provisa.update_table and provisa.remove_table register, change "
        "and remove a table as the caller (who needs table_registration), with the Register "
        "Table form's checks: columns is a JSON list of its columns (name, visibleTo, "
        "description, alias) and settings a JSON object of the form's other fields by their "
        "admin names (rootFields, rowMaterialize, cacheTtl, writeGrants, ...)"
        + about("updateRelationship")
        + ". So are "
        "relationship edits: provisa.create_relationship, provisa.update_relationship and "
        "provisa.remove_relationship create, change and remove a relationship as the caller (who "
        "needs create_relationship), with the Relationships page's checks: name, source_table and "
        "target_table as source_id.schema.table, their columns (or target_function, a code "
        "resolver function), kind identity, lookup, hierarchical or related, and settings a "
        "JSON object of the page's other fields by their admin names (cardinality, alias, graphqlAlias, "
        "materialize, ...)"
        + about(BUILD_AGENTS)
        + ". An agent is a command too, listed in commands-agents-list, its panel at "
        "command=agent:<name>. Its panel and its form have the same tabs, agent-section-<section>, "
        "and draw only the open one. To build an agent, take these steps with navigate's actions, "
        "every later navigate on the route on screen: press commands-toggle-form (+ Command), then "
        "choose Agent in command-type. Or start from a copy: command-duplicate-agent in an agent's "
        "panel opens the form filled from it under the name <name>_copy; Provisa's own "
        "ask_your_data is never edited, only copied, and its copy needs a domain and roles of its "
        "own. agent-edit opens the form of one that exists. Fill agent-section-command (Agent): "
        "agent-name, agent-domain and the Roles picker (who may use it), all three required; "
        "agent-purpose, the Other domains and Featured commands pickers (the only commands it may "
        "call), agent-chat-page, agent-opening-message, agent-suggested-questions and agent-sites; "
        "a picker with no test id is the combobox of that name. agent-section-steps (Steps): a new "
        "agent is one step the model does, which stands alone: to set the steps, press its button "
        "named Remove answer, then agent-add-step and agent-add-step-query, agent-add-step-command "
        "or agent-add-step-text for each (agent-add-step-model puts a model step back); step <n>, from 0, has agent-step-<n>-name, "
        "agent-step-<n>-sql, agent-step-<n>-command, agent-step-<n>-text and agent-step-<n>-gives "
        "(the result it gives). agent-section-instructions (Instructions): agent-instructions, "
        "agent-update-when and agent-add-skill. agent-section-contract (Results and settings): "
        "agent-add-result, agent-add-ask-value and agent-add-setting. agent-section-page (Page): "
        "agent-views, agent-start-layout (lays the page out from the plain one), then "
        "agent-add-block. Preview it there: agent-live-view draws the page with sample results as "
        "the form changes, agent-live-waiting says it still lacks its name, domain or roles, and "
        "agent-live-refused says why it cannot be drawn. Show the person the preview, then save "
        "with agent-save, which waits for their yes; a refusal is shown in the form. "
        "command-delete-agent-<name>, then command-delete-agent-<name>-confirm-dialog-confirm, "
        "deletes one"
        + about(BUILD_AGENTS)
        + ". The fields of a result, a value, a setting, a skill or a block have no names of their "
        "own on the form, so an agent with several is built with admin_request: admin_rest_routes "
        "with search agent-definitions gives the shape of each list, GET /admin/agent-widgets the "
        "blocks, POST /admin/agent-definitions/<name>/page previews it and PUT "
        "/admin/agent-definitions/<name> saves it" + CUT,
        "query parameters: command=<name> (its panel), section=<section> (tab within the panel)"
        + about(BUILD_AGENTS)
        + "; an agent's is command=agent:<name>, its section command, steps, instructions, "
        "contract or page, and a new agent's form has no address of its own" + CUT,
        tags=True,
    ),
    "/actions": PollyPage("redirects to /commands"),
    "/lineage": PollyPage("lineage"),
    "/admin": PollyPage("redirects to the first admin page the role may open"),
    "/admin/requests": PollyPage("approval requests"),
    "/context/ontology": PollyPage(
        "the glossary's terms, or the ontology graph",
        "state.panel 'graph' or 'terms', state.term <id>, and state.graph, the graph's controls: "
        "flat true (2D) or false (3D), layout 'auto', 'force' or 'layered', preset 'ontology' or "
        "'taxonomy', layers from 'ontology', 'domains', 'data', 'columns'; or query parameters "
        "panel= and term=, graph=term:<id> (that term's graph) or graph=ontology (the page's graph "
        "expanded), and findTerms=open (the Find terms dialog: its scan form and scans) or "
        "findTerms=<scan id> (the review of that scan's drafts)"
        + about("create_glossary_term")
        + ". Find terms (glossary-generate-menu, "
        "then glossary-find-terms-btn) "
        "reads a document by URL or file, or a registered table; find-terms-start starts the "
        "scan. A term's delete is glossary-delete-btn, then glossary-delete-confirm-confirm"
        + CUT
        + ". A term "
        "that is an entity has term-open-entity, which opens its panel on /context/entities"
        + about(TABLE_EDITOR)
        + "; "
        "otherwise a holder of table registration in the Entities domain has term-make-entity, "
        "which opens term-entity-form: each grounding of the term (and of every narrower term) "
        "term-entity-grounding-<table id>.<column> with its role term-entity-role-<table id>."
        "<column> (name, identifier, alias, authoritative key; attribute, which keeps the column's "
        "value in the golden record and matches nothing, for an attribute column of the term's "
        "Classes, and what such a column is until decided; or leave out, which does neither; "
        "there is no surrogate role, an "
        "integer key column locating its table's rows is offered no role, and another integer "
        "column is offered identifier only when the org declares a numeric "
        "code kind), started at its confirmed or suggested role; an identifier has its kind "
        "term-entity-kind-<table id>.<column>, a searchable select of the org's known kinds, near "
        "matches first, whose term-entity-kind-<table id>.<column>-create row creates the typed "
        "kind normalized (lowercase, underscores); an alias of a text array column is read as a "
        "list, one alias per element, shown read-only as term-entity-alias-list-<table id>."
        "<column>, and an alias of another text column has its separator "
        "term-entity-separator-<table id>.<column> (blank: one alias per value). A foreign-key "
        "column has no role, only the "
        "read-only term-entity-references-<table id>.<column>: it references the entity via its "
        "relationship (term-entity-no-groundings when there are none, term-entity-hidden counting "
        "those in domains the caller cannot read); term-entity-submit makes the entity and opens "
        "it, and a term with no text grounding (a name or identifier whose column is text) is "
        "refused with the server's reason" + CUT,
        "inputs: panel, term, termName, editing, graph, findTerms (the dialog is open)",
        tags=True,
    ),
    "/admin/overview": PollyPage("the admin dashboard"),
    "/admin/domains": PollyPage("domains"),
    "/admin/secrets": PollyPage("the org's secrets"),
    "/admin/my-secrets": PollyPage("the user's own secrets"),
    "/admin/cache": PollyPage("cache settings"),
    "/admin/scheduled-tasks": PollyPage("scheduled tasks"),
    "/admin/federation-engine": PollyPage("federation engine settings"),
    "/admin/org-engine": PollyPage("the org's engine"),
    "/admin/encryption": PollyPage("encryption settings"),
    "/admin/auth": PollyPage("authentication settings"),
    "/admin/system-health": PollyPage("system health"),
    "/admin/observability": PollyPage("the org's traces and debug tracing"),
    "/admin/platform-observability": PollyPage("the deployment's telemetry and query engine"),
    "/admin/mcp-server": PollyPage("the MCP server's settings"),
    "/admin/local-users": PollyPage("local users"),
    "/admin/orgs": PollyPage("organizations"),
    "/admin/ai-models": PollyPage("AI model settings"),
    "/admin/package-registries": PollyPage("package registries"),
    "/admin/container-registries": PollyPage("container registries"),
    "/admin/spark-cluster": PollyPage("the org's default Spark cluster"),
    "/context/health": PollyPage(
        "context health: the steward summary with its bulk approval, and a "
        "card per health signal (terms, documents, classification, drift, tags lost, sync for a "
        "holder of the Context Sync right, and for an entity steward identifier conflicts "
        "health-vetoes, oversized blocks health-blocks: each entity's blocks past its block "
        "size limit, never compared by fuzzy matching, with key, value and size "
        "health-blocks-block-<n>, merges held for review health-held: merges past the entity's merge "
        "size limit or gathering different identifiers of one kind from one domain, each "
        "health-held-row-<n>, released with health-held-release-<n> or kept separate with "
        "health-held-apart-<n>, and entity tables without a key health-unresolvable: tables "
        "feeding an entity whose rows cannot be located, each health-unresolvable-table-<i>); in "
        "health-relationships a glossary curator accepts the suggested term edges of the uncovered "
        "table relationships together (health-bulk-accept-open previews each, "
        "health-bulk-accept-accept makes the ticked ones, health-bulk-accept-undo undoes the "
        "latest bulk accept)"
    ),
    "/context/sync": PollyPage(
        "context sync: the outside systems kept in step with Provisa (data catalogs, ontologies, "
        "custom), each with its direction and, for a data catalog, its export settings"
    ),
    "/context/documents": PollyPage("documents: the reference library", tags=True),
    "/context/metrics": PollyPage(
        "the governed metrics as /metrics shows them, read-only; metrics are edited on /metrics"
    ),
    "/context/tags": PollyPage(
        "each tag, where it is applied and what depends on it, read-only; tags are edited on "
        "/admin/tags"
    ),
    "/context/classification": PollyPage(
        "the classification kinds and where each was detected, read-only; kinds are switched on "
        "/admin/classification-kinds, and a column's classification is decided in the table editor"
    ),
    "/context/glossary": PollyPage(
        "the glossary of approved terms, read-only: glossary-search filters by text, "
        "glossary-domain-filter by domain, glossary-sort orders the entries, and "
        "glossary-letters jumps to a letter section; terms are edited elsewhere"
    ),
    "/context/search": PollyPage(
        "search: one question of every natural_language column the role reads, the rows of the "
        "command provisa.search_text in its order. search-question is the question and "
        "search-submit runs it; search-results lists each result (search-hit) with its text, its "
        "domain, table and column, whether meaning or keyword found it and the entities it "
        "mentions (search-mention); a result opens its row beside the list, or its section for a "
        "library document. search-skipped lists the columns not searched, each with why; "
        "search-nothing-tagged and search-no-model say what is not set up yet; search-sql is the "
        "statement run",
        "query parameters q=<question>, domains=<domains, by SQL name, comma separated> and "
        "tables=<domain.table, comma separated>",
    ),
    "/context/entities": PollyPage(
        "entities, on four tabs: Entities, Map, Alias review and Settings (entities-tabs; each tab "
        "entities-tab-<tab>). An entity is made "
        "from a glossary term: from the term's panel on /context/ontology, or here with "
        "entities-add, shown to a holder of table registration in the Entities domain (with no "
        "entity, entities-empty-state-action does the same). It opens new-entity in the panel: "
        "new-entity-search over new-entity-terms, the terms of the domains in view, those that can "
        "become an entity first; new-entity-term-<term id> opens term-entity-form on it, the form "
        "of the term's panel, and one that cannot says why in new-entity-reason-<term id> with "
        "new-entity-fix-<term id> to what fixes it; new-entity-another-term goes back, and "
        "new-entity-create-term opens the glossary's new-term form with the name typed. The "
        "Entities tab (entities-page, "
        "entities-intro, entities-filter, entities-split): the list entities-table, one row "
        "entity-row-<name> per entity with its definition, owner, feeding domains and tables and "
        "its last scan entity-scan-<name>; a row opens its panel entity-detail-<name>, on five "
        "tabs (an entity the store refuses shows its refusal in entity-detail-error-<name> in "
        "place of the panel, and a failed action in the panel shows entity-problem-<name>). "
        "Records (entity-tab-records, entity-records), the first and the one open: "
        "entity-records-find finds one record by name, alias or identifier; before a search, "
        "entity-records-counts says how many records there are and how many source rows went into "
        "them, and entity-records-review how many alias suggestions wait for review, linking to "
        "them (entity-records-not-built: the entity has never been built; entity-records-problem: "
        "the counts cannot be read). The record chosen opens its record view, entity-record: "
        "entity-record-golden, the golden record, each kept value "
        "entity-record-golden-<column> with its source column and the rule that kept it, then the "
        "golden tables of the domains that adopted it (entity-record-adopted) or that none has "
        "(entity-record-not-adopted), with entity-golden-adopt where the reader may adopt it; "
        "entity-record-sources, each source row matched to it entity-record-source-<row> with its "
        "system, table, key, values and what matched it (the match rule and score, the alias "
        "entity-record-alias or the MDM crosswalk row entity-record-reference); "
        "entity-record-mentions, for a record named in scanned text, each mention the reader may "
        "read with its table, column, text and score, and entity-record-text-handling to how such "
        "names are handled (a record named in text alone has no source records and no lineage); "
        "entity-record-lineage, the graph from those rows through the hub to each golden record, "
        "each golden column opening its column lineage; entity-record-related, the records of "
        "other entities it is connected to, drawn as the instance graph described below; and "
        "entity-record-details-toggle, closed until pressed, the hub row's own fields "
        "entity-record-details. Nothing the reader's role cannot read is in it; "
        "entity-record-problem says why a record cannot be shown. "
        "Overview (entity-tab-overview) "
        "shows entity-read-<name> (its term entity-term-<name>, linking to the term, disclosure, "
        "survivorship, closed, owner; entity-definition-generated marks a definition generated with "
        "the term until it is edited), then Defined in (entity-defined): the library sections "
        "that define the entity's term, read from its Defined tags, as entity-defined-<name> with "
        "each section entity-defined-<name>-<key>, entity-defined-<name>-empty when none does and "
        "entity-defined-<name>-error when they cannot be read. Sources (entity-tab-sources): "
        "entity-groundings, "
        "each grounding entity-grounding-<table id>.<column> with its role (name, identifier, "
        "alias, authoritative key), attribute, or left out, and entity-hidden-groundings counting those in "
        "domains the reader cannot read; entity-text-source, shown when names found in scanned text "
        "are records of the entity, with entity-text-handling to how they are handled; entity-attributes, the attributes derived from the term "
        "(the attribute columns of its Classes, none for a Property or a Concept), each "
        "entity-attribute-<attribute> with its survivorship rule and columns; entity-canonical, "
        "the canonical setting as the ordered list "
        "entity-canonical-list of domain.table.column groundings; "
        "entity-referenced-by, shown when a foreign key references the entity, lists each such "
        "column as entity-referenced-by-<table id>.<column> (linking to the column) with the "
        "relationship it references the entity through, never among the groundings. Matching (entity-tab-matching): "
        "entity-normalization (name rules and rules per identifier kind); "
        "entity-aliases-section, the entity's aliases read only (edited in its edit form) in "
        "one list entity-aliases: each typed entry entity-alias-<alias>, then each alias table "
        "entity-alias-list-<n>, a domain.table.column address with its cutoff, or hidden where "
        "the reader cannot read its domain; "
        "entity-matching-<name> (fuzzy threshold, common-name threshold, blocking keys, block size "
        "limit); entity-exclusions-section (entity-exclusions, entity-reverse-<id> opening "
        "entity-reverse-form, whose reason is required, and entity-reverse-submit). References "
        "(entity-tab-references): entity-references, by domain entity-references-<domain>, "
        "each column's link count and the resolution rungs its links were made on "
        "entity-reference-rungs-<domain>.<table>.<column>, "
        "with entity-hidden-references; and "
        "entity-edges, the entity's edges, read only: entity-edge-<id> each with "
        "entity-edge-relationship-<id> linking to the relationship that states it (none: "
        "entity-edges-empty)"
        + about(TABLE_EDITOR)
        + ". A steward of the entity has entity-refresh-<name> and "
        "entity-edit-<name>, which opens entity-edit-form: the name rules and each identifier "
        "kind's rules, entity-disclosure, entity-survivorship, entity-fuzzy-threshold (blank: "
        "exact matching only), entity-name-frequency-threshold (a share of the name rows above "
        "which an equal name is a scored candidate, never a merge; blank: every equal name "
        "merges), entity-block-size-limit (a block of more rows is never compared and is listed "
        "on /context/health), entity-hub-size-limit (a merge into more rows is held for a steward "
        "on /context/health), the blocking keys (phonetic key, first or last word, a name's or "
        "an identifier kind's first characters; none picked: a name's phonetic key and first "
        "word), the canonical sources in order of precedence as picked, "
        "entity-closed, each attribute's survivorship rule "
        "entity-edit-attribute-survivorship-<attribute> (in entity-edit-attributes), and each "
        "grounding's role entity-edit-role-<table id>.<column> (in "
        "entity-edit-grounding-<table id>.<column>, with an identifier's kind "
        "entity-edit-kind-<table id>.<column>, an alias's reading: a text array column is read "
        "as a list, one alias per element, shown read-only as "
        "entity-edit-alias-list-<table id>.<column>, and another text column has its separator "
        "entity-edit-separator-<table id>.<column> (each value split on it, pieces trimmed, empty "
        "pieces dropped; blank: one alias per value), and a foreign key's "
        "read-only entity-edit-references-<table id>.<column> in place of a role; "
        "entity-edit-no-groundings when there are none); entity-edit-submit saves, a role change in "
        "a domain where the steward may not create relationships going to that domain's stewards "
        "as a request"
        + CUT
        + ". View ERD (entities-erd-toggle) draws the entities and the relationships between them in "
        "the list's place: the one ERD that the Tables and Relationships pages show, opened here in "
        "its Entities view, narrowed to the entity whose panel is open. erd-view-switch changes "
        "between Tables and Entities. In Entities one box stands for the tables whose rows are an "
        "entity, across sources and domains; graph-box-toggle-e:<entity> expands it to those tables "
        "and collapses it. A table that only refers to an entity stays a table, outlined and joined "
        "to the box by a dashed line, and a junction table is folded into the line of its "
        "relationship. Clicking a box opens the entity's panel on its Records tab, and clicking a "
        "line opens its relationship; a line drawing several asks which one (erd-line-choice, "
        "erd-line-choice-<relationship id>). In the entity's panel erd-focus-entity narrows the ERD "
        "to it. "
        "A record's related records are the instance graph (entity-instances, "
        "entity-instances-graph): the record and its neighbours one hop out, entity-instances-reading while a hop is "
        "read. Double-clicking a record expands or collapses it, and a 'More' node reads the next "
        "neighbours. With none to draw, entity-instances-none says whether the entity has no "
        "relationships (entity-instances-add opens the Relationships page) or this record no "
        "connection. The panel entity-instances-side-panel shows the record picked "
        "(entity-instance-row, entity-instance-open to open its own record view, its hub row's "
        "fields entity-instance-row-facts under entity-instance-details-toggle, "
        "entity-instance-toggle to "
        "expand or collapse it, entity-instance-on-map to show its entity on the ERD) or the line "
        "picked (entity-instance-edge: each edge it stands for with the table relationship it "
        "comes from, entity-instance-edge-relationship-<n>, a junction row's attributes, "
        "entity-instance-edge-attributes-<n>-<i>, and its own, "
        "entity-instance-edge-facts-<n>, entity-instance-edge-more for the next). "
        "A refused read says why in "
        "entity-instances-error, entity-instance-row-error, entity-instance-edge-error or "
        "entity-instances-unavailable. "
        "Edges are never declared here: they follow from "
        "relationship kinds and term edges. "
        "The Alias review tab (entities-tab-aliases, entity-alias-review) lists every name that "
        "may be another name of an entity, best score first, and applies none by itself: the list "
        "entity-alias-review-table (entity-alias-review-empty when there is none), one row "
        "entity-alias-review-item-<n> with its score entity-alias-review-score-<n> (the signals "
        "behind it as its title), the name, its entity, the canonical name it would stand for "
        "entity-alias-review-canonical-<n> (a choice where there are several) and where it was "
        "seen entity-alias-review-seen-<n>. A steward of the Entities domain selects rows, which "
        "shows entity-alias-review-bulk: entity-alias-review-accept makes each an alias of the "
        "canonical name picked; entity-alias-review-decline, which requires "
        "entity-alias-review-reason, makes each a name that never matches its entity anywhere, "
        "never suggested again. entity-alias-review-hidden counts the names seen only in domains "
        "the reader cannot read, entity-alias-review-readonly says the stewards decide them, and "
        "entity-alias-review-problem shows a refusal. "
        "The Found names tab (entities-tab-names, found-names) lists the names the statistical "
        "model found in scanned text, those waiting first: the list found-names-table "
        "(found-names-empty when there is none), one row found-names-item-<n> with the name, its "
        "type, its status found-names-state-<n> (waiting, added or rejected), what it resolves to or "
        "is suggested for it found-names-resolved-<n>, confidence, mentions and spellings. A type "
        "set to review sends every new name there to wait; one set to add sends only the ambiguous "
        "ones, where it resolves against several entities and one is open. A steward of the "
        "Entities domain selects rows, which shows found-names-bulk: found-names-accept takes what "
        "is suggested, shown when every row selected has a suggestion; found-names-add opens "
        "found-names-add-form, whose found-names-add-entities picks the open entities each name "
        "becomes a row of; found-names-alias opens found-names-alias-form, whose "
        "found-names-alias-entity picks an entity or the names' own type and "
        "found-names-alias-row or found-names-alias-name the name they stand for "
        "(found-names-apply saves either); found-names-keep makes each a row of its type's entity; "
        "each is linked by the next scan. found-names-reject keeps each "
        "from being added. Where a term already has a type's name, the type's names wait and "
        "found-names-choice-<type> asks a steward once which entity they are records of: "
        "found-names-choice-term-<type> picks an existing term whose entity is not closed, or a new "
        "separate term, and found-names-choice-save-<type> saves it. found-names-hidden counts the names found in text the reader cannot "
        "read, found-names-readonly says the stewards decide them, and found-names-problem shows "
        "a refusal. "
        "The Settings tab (entities-settings): the text "
        "scanner's line text-scan-line (text-scan-status, text-scan-now for a steward, "
        "text-scan-problem) and text-scan-settings: each type the statistical model (spaCy) "
        "detects in prose (person, organization, place, product, group, event, work_of_art, law, "
        "language), whose first name added makes a glossary term and entity of the type, one row "
        "text-scan-type-<type> with "
        "its handling text-scan-handling-<type> (add, review or ignore; organization, person, "
        "place and product add by default) and the table-based entities it also resolves "
        "against, in order, text-scan-resolve-<type>; then text-scan-placement, text-scan-budget, "
        "text-scan-interval (the minutes between scans; the Triggers page lists the scan), and "
        "text-scan-save for the org's administrators",
        "query parameters: tab=<entities, aliases, names or settings>, entity=<name> (its panel), "
        "section=<records, overview, sources, matching or references> (the panel's tab), "
        "record=<hub key> (the record open on the Records tab), search=<text>, "
        "view=erd (the ERD in the list's place), erdView=<tables or entities>, "
        "entities=<entity names, comma separated> (what the ERD is narrowed to), "
        "expanded=<entity names or all> (the boxes expanded to their tables)",
        "inputs: tab, view, entity, entities, erdView, collapsed, expanded, layout, layoutUnsaved",
    ),
    "/admin/migrations": PollyPage("migrations"),
    "/admin/tags": PollyPage(
        "the tag editor"
        + about("createTag")
        + ": + Tag (tags-create-button) opens the form; the scope tabs "
        "(tags-scope-bar), one per kind of object, choose the kind whose tags are listed; a "
        'row\'s edit button, named "Edit tag <tag id>", opens its form, and tags-delete-<tag id> '
        "deletes it. The form's reason, expiry and parameter policies are tags-reason-policy, "
        'tags-expires-policy and tags-param-policy; "Assignments require a citation" is '
        'tags-requires-citation; "Definition source" is the citation list tags-defined-by, '
        "added to with tags-defined-by-picker-document, tags-defined-by-picker-section and "
        "tags-defined-by-picker-add; tags-save saves the form. "
        "The form's Required switch (tags-required) makes every object of the kinds "
        "in Applies to carry the tag; one without it is a missing row in the tags report. Its "
        "Allowed Domains field (tags-allowed-domains) offers the tag only on objects of those "
        "domains and requires it only there; none selected means all domains" + CUT
    ),
    "/admin/classification-kinds": PollyPage("classification kinds"),
    "/admin/reports": PollyPage("reports"),
    "/admin/security": PollyPage("security settings"),
    "/admin/maintenance": PollyPage("maintenance"),
    "/admin/deployment-settings": PollyPage("deployment settings"),
    "/admin/platform": PollyPage(
        "the platform's regions, the default region grant and each org's grant, applied on "
        "restart; read-only in a demo sandbox"
    ),
    "/admin/regions": PollyPage(
        "the regions the platform granted the org and the store it keeps each kind of data in "
        "there, read-only"
    ),
    "/admin/billing": PollyPage("billing"),
    "/admin/environments": PollyPage("environments"),
    "/admin/email": PollyPage("email settings"),
}


def _row(route: str, page: PollyPage) -> str:
    tags = "; and read_screen's tags (TAGS ON SCREEN)" if page.tags else ""
    return f"{route}: {page.what}. Set: {page.sets}. read_screen: {page.reads}{tags}."


# The pages that show tag chips, in the table's order.
TAG_ROUTES: tuple[str, ...] = tuple(route for route, page in PAGES.items() if page.tags)

TAG_CONTROLS = (
    "TAGS ON SCREEN: on a page that shows tag chips, read_screen's tags lists each object on "
    "screen with its kind and key (as meta.tag_instances keys it), control (the test id of its "
    "tag control, tag-control-<kind>-<id>), readOnly, and each tag's id with via (assigned, "
    "inherited from the glossary term a column means, or derived from the object's own "
    "registration), citationGap (the tag requires a citation and the assignment cites "
    "nothing), needsReview (a place it cites changed) and expired. Weigh these to evaluate the "
    "tags. "
    + about("assign_tag")
    + 'The controls, each named with "within": <control> since every object has its own: '
    "the chip tag-pill-<tag id> opens the assignment form, filled; tag-picker-toggle opens the "
    "picker, where tag-option-<tag id> checks or clears a tag and tag-edit-<tag id> opens an "
    "assigned one's form. The form: tag-param-<tag id>, tag-reason-<tag id>, "
    "tag-expires-<tag id>, its citations tag-citations-<tag id> (added to with "
    "tag-citations-<tag id>-picker-document, tag-citations-<tag id>-picker-section and "
    "tag-citations-<tag id>-picker-add), then Save tag-apply-<tag id> or Cancel "
    "tag-cancel-<tag id>. "
    + CUT
    + "To learn more about a tag, what cites it, or which objects a document "
    "covers, query the meta views (SQL, GraphQL or Cypher, as the user): meta.tag_instances, "
    "meta.tag_citations, meta.section_tags, meta.policy_coverage and meta.library_documents. "
    + CUT
    + "An edit is a proposal the user confirms before it is written: through the form (its Save waits "
    "for their yes) or with assign_tag, unassign_tag, cite_tag_assignment, "
    "uncite_tag_assignment, cite_tag_definition or uncite_tag_definition."
)


# REQ-2430: a result on screen is reshaped on the grid's own controls, with no extra button on the
# page; she tells which rows she acts on first, and writes "all the data" into the statement.
RESULT_GRIDS = (
    CUT
    + "RESHAPING A RESULT ON SCREEN: asked to filter, sort, group or page a result grid already on "
    "screen (pets over $1,000, most expensive first), call read_screen, then set the grid's own "
    "controls with navigate's actions on the route on screen, with no state: no query runs and "
    "the statement stays as it is, and the reader undoes it with the same controls. read_screen "
    "gives each grid's columns with their types, never its rows: work from those alone. By a "
    "column's name: fill results-filter-<column> with the quick syntax (>1000, <=5, 10..20, "
    "a, b, c for any of them, =exact, !text to exclude, plain text for contains; empty clears "
    "it); press results-sort-<column> to sort (each press goes unsorted, ascending, descending, "
    "unsorted, added after the sort in force, which read_screen's sort lists first key first); "
    "press results-group-<column> to group by it or ungroup it (groupBy); choose rows per page "
    "in page-size-select; press clear-filters-btn to clear every filter. Before acting, when the "
    "grid's sample is set or partial is true, say which rows you act on with show_plan, in the "
    "same reply as the actions, its step naming them: the <rows> sampled rows when sample is "
    "set, the <rows> loaded rows when only partial is, never the whole result; say it again in "
    "your answer. "
    + about(EXPLORE)
    + "Asked to apply it to all the data, edit the statement read_screen gives (its WHERE, ORDER "
    "BY or GROUP BY) and put it on the SQL page with navigate (/sql, state.sql, no autoRun) for "
    "the user to run; never run it yourself." + CUT
)

# How Polly reads the catalog and the ontology: through the provisa.* catalog commands' tools and
# the meta and ontology system schemas, never information_schema, which run_sql refuses (V006: not
# a registered table) -- a maintainer's "tag the technical terms' columns" turn read it and ended.
CATALOG_READS = (
    "READING THE CATALOG AND THE ONTOLOGY: there is no information_schema, and run_sql refuses it "
    "as an unregistered relation. Schemas, tables and columns are read with list_schemas, "
    "list_tables and describe_table (the provisa.list_schemas, provisa.list_tables and "
    "provisa.describe_table catalog commands), and found with search_catalog. "
    + CUT
    + "Glossary terms are read with list_glossary_terms (id, name, status, grounding, "
    "ref_count). " + CUT + "A term's grounded "
    "columns are read with run_sql over the ontology system schema: "
    "SELECT term_id, table_id, column_name, schema_name, table_name FROM ontology._term_refs "
    "(add WHERE term_id IN (...)), ontology._terms has each term's id and name, and "
    "meta.effective_column_tags lists the tags each column already carries (table_id, "
    "column_name, tag_id, via). A column's tag key is column:<table_id>:<column_name>, built from "
    "those rows."
)

# REQ-1387 (THE TECHNICAL TAG EXCLUDES): tagging columns technical on the terms Polly judges
# technical -- a judgment the person confirms before any tag edit is proposed.
TECHNICAL_TAGS = (
    "TAGGING TECHNICAL COLUMNS: the technical tag (tag id technical, columns only) marks a column "
    "as plumbing with no business meaning; it excludes the column from the ontology, so the "
    "column's term ref is dropped. Asked to tag the columns of the terms you judge technical: "
    "read the terms (list_glossary_terms) and their grounded columns (ontology._term_refs, "
    "above), skip columns meta.effective_column_tags shows already tagged technical, then list "
    "the terms you judge technical with each one's columns and ask the user to confirm the list "
    "(present_choice, mode='yes_no', the list in its question). On their yes, call assign_tag "
    "once per column with object_kind 'column', object_key column:<table_id>:<column_name> and "
    "tag_id 'technical' -- each is a proposal the user confirms, so ask nothing more -- and "
    "report each column tagged, and each refused with its reason. On their no, tag nothing and "
    "ask which terms they mean."
)


# What holds on every page: the dialogs the shell draws, each with its deep link (REQ-2277 rules
# 4 and 5).
EVERY_PAGE = (
    "On every page, query parameters open the dialogs the shell draws: account=open (the user's "
    "own profile: name, tokens, account), favorites=open (Favorites: the user's own by "
    "kind, each opened, renamed or removed) and telemetry=trace:<id> or telemetry=span:<id> (a "
    "trace's or a span's details, as a results grid opens them from an id)."
)


SYSTEM_SECTION = (
    "THE PAGES: every page of the app, how to set it and what read_screen reports. On every "
    "page read_screen also reports dataNode: the data node a coordinator-served UI sends its "
    "data calls to (the address chosen in the NavBar's data address control), or null when the "
    "UI is not coordinator-served. " + EVERY_PAGE + " A navigate "
    "with state or query parameters on these reads the screen back before it answers. On the "
    "ERD (/tables, /relationships or /context/entities with view=erd) a table's "
    "panel, the focus, the view (erd-view-switch: every table, or each entity as one box for its "
    "tables; erdView=<tables or entities> in a link), the entities it is narrowed to "
    "(entities=<names>) and expanded (expanded=<names or all>), the collapsed "
    "domains and the saved layout shown are all in the link; its exports are in the canvas "
    "bar's Download menu: press erd-download, then erd-export-svg, erd-export-png, "
    "erd-export-jpeg or erd-export-json, with navigate's actions by testId, and a whole domain "
    "collapses with collapsed=<domain id>. Its Layout menu (erd-layout-menu) chooses "
    "erd-layout-automatic or erd-layout-choose-<name>, saves with erd-layout-save, saves under "
    "a new name with erd-layout-save-as (fill erd-layout-name, press erd-layout-save-as-ok) and "
    "deletes with erd-layout-delete, then erd-layout-delete-confirm-confirm; the star beside it "
    "(erd-favorite) keeps the page as it stands in Favorites."
    + "".join(
        f"{about(EXPLORE) if route in EXPLORE_PAGES else CUT}\n- {_row(route, page)}"
        for route, page in PAGES.items()
    )
    + CUT
)
