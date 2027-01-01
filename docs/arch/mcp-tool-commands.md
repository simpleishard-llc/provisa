# MCP tools and the built-in commands that back them

Audit of 2026-12-02 against `origin/main`. Rule under audit: every MCP tool that reads or changes data is backed by a built-in command or table function, so the same capability is a standard database feature on every protocol and the MCP tool only calls it.

## Result

127 tools were found: 107 registered on the MCP server (`provisa/api/mcp/server.py`, `model_tool_server.py`) and 20 offered only to Polly (`provisa/api/mcp/chat.py`).

| Class | Count |
|---|---|
| Backed: the capability is the SQL or Cypher feature itself | 3 |
| Partly backed: readable in SQL through a meta view or table, no command or table function | 14 |
| Not backed: needs a new built-in command or table function | 91 |
| Out of scope: UI, plan-only, chat session mechanics, vendor-hosted | 18 |

No tool is backed by a built-in command. The built-in registry (`provisa/core/builtin_commands.py:30`) lists three implementations (`apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes`). The shipped command set (`provisa/core/apoc_commands.yaml`) declares 23 APOC commands and functions, and each one excludes the MCP binding (`mcp: exclude: true`, for example `apoc_commands.yaml:37`). Nothing in it corresponds to an MCP tool.

## What exists today

A registered command has per-language bindings and runs through `invoke_tracked_function` (`provisa/api/data/action_exec.py`). The `builtin` kind runs only code the registry names (`builtin_commands.py:28-37`, dispatched at `provisa/executor/function_dispatch.py:771`). Cypher reaches commands through the marker table function `CALL_MARKER` (`provisa/gql/translator_types.py:71`, resolved in `provisa/api/data/cypher_commands.py`), and a command composed in SQL takes the same path.

`provisa/api/mcp/command_tools.py` already lists each command the role sees as its own MCP tool and calls it through `invoke_tracked_function`. The fixed tools in `server.py` bypass it. Each calls a function in `provisa/api/mcp/tools.py`, `entity_tools.py` or `model_tools.py` directly.

No registry of shipped table functions exists. PostgreSQL-form server functions (`provisa/transpiler/metadata_server_forms.py`) and DuckDB macros (`provisa/pgwire/catalog_macros.py`) serve catalog compatibility only.

Tables, columns, keys, roles, metrics, data products, tags and commands are already SQL-readable (`provisa/api/_meta_views.py`: `registered_tables_meta:1413`, `table_columns_meta:1528`, `data_products_meta:1495`, `tracked_functions_meta`, `metric_definitions`). Rows marked partly backed read through these. They need no new command to be queried; a command is added only where a tool does more than select rows (semantic search, composed answers, filtering by role rules).

## Scope

Seven kinds of tool are out of scope. UI route changes and widgets (the route-change tool, `present_choice`, `show_plan`, `read_screen`) act on the browser alone. `run_helpers` starts further conversations with Polly's own model, whose reads have their own rows. `explain_sql` only plans. Chat session mechanics (`read_attachment`, `offer_download`, `tool_groups`) move files and tool lists. `render_graph` draws an image. The admin API passthroughs and introspection tools (`admin_*`) each lead to model changes that have their own rows. Product documentation and static metadata (`search_docs`, `read_doc`, `source_types`) hold no governed rows. The model vendor hosts `web_search` and `web_fetch`.

The Kind column separates data reads, data changes, model reads (catalog, glossary, profile metadata) and model changes (edits to the governed model and control plane). Model reads and changes are listed because control-plane state is data a database client may want to read or change. If the maintainer narrows scope to data reads and changes only, the jobs below shrink as the open questions say.

## Proposed signatures

By convention a read is a table function in the `meta` domain or a bare name, called `SELECT * FROM name(args)`. A change is a command called `CALL name(args)` and answers one row. Both are declared in a shipped command file beside `apoc_commands.yaml`, with `builtin` implementations registered in `builtin_commands._REGISTRY`, and bound to SQL, GraphQL, REST, gRPC, Flight SQL, Cypher and MCP. The MCP tool then calls the command through `invoke_tracked_function`. Argument names match the tool's parameters. Every command runs as the caller's role and checks the same rights the tool checks today (`tool_groups.py` rights table, `server.py:620` onward).

## Tool table

Evidence is a registration (`server.py`, `model_tool_specs.py` or `chat.py`) followed by the implementation. Line numbers are against `origin/main` on 2026-12-02.

### Queries and graph

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `run_sql` | MCP+Polly | data read | Runs SQL under the role, paged, optional redirect to the results store | Native | server.py:671, tools.py:1432, chat.py:319 | None: SQL is the feature |
| `explain_sql` | MCP+Polly | plan only | Validates and plans SQL without running it | Native | server.py:716, tools.py:1697 | Out of scope (plan only) |
| `run_cypher` | MCP+Polly | data read | Runs Cypher under the role; returns rows and graph elements | Native | server.py:856, tools.py:1560 | None: Cypher is the feature |
| `clear_graph_session` | MCP+Polly | data change | Drops labels, nodes and relationships the principal's Cypher created, on every client | No | server.py:869, tools.py:1600 | `CALL provisa.graph_clear()` (Cypher binding); `SELECT * FROM graph_clear()` (SQL) |
| `render_graph` | MCP+Polly | UI or session | Draws run_cypher elements as a PNG | No | server.py:875, tools.py:1616 | Out of scope (image rendering, no data read) |

### Statistics and decisions

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `describe` | MCP+Polly | data read | Per-column statistics of a SQL result (count, missing, distinct, mean, sd, quantiles, top values) | No | server.py:723, tools.py:2388 | `SELECT * FROM stats_describe(sql text)` |
| `correlate` | MCP+Polly | data read | Pearson or Spearman correlation matrix over columns of a SQL result | No | server.py:729, tools.py:2432 | `SELECT * FROM stats_correlate(sql text, columns text[], method text DEFAULT 'pearson')` |
| `regress` | MCP+Polly | data read | Linear or logistic regression of a target on features over a SQL result | No | server.py:737, tools.py:2441 | `SELECT * FROM stats_regress(sql text, target text, features text[], kind text DEFAULT 'linear')` |
| `compare` | MCP+Polly | data read | Welch t-test or one-way ANOVA of a value across the groups of a column | No | server.py:749, tools.py:2450 | `SELECT * FROM stats_compare(sql text, value text, grp text)` |
| `forecast` | MCP+Polly | data read | Exponential-smoothing forecast with 95% intervals | No | server.py:755, tools.py:2477 | `SELECT * FROM stats_forecast(sql text, time text, value text, horizon int, seasonal_periods int DEFAULT NULL)` |
| `jev_evaluate` | MCP+Polly | data read | Calibrated typed decisions (yes/no, choice, score) from the Jev API over a JSON context; listed only to an org with a Jev key | No | server.py:1373, tools.py:1980 | `SELECT * FROM jev_evaluate(questions json, context json DEFAULT NULL)` |

### Metrics

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `query_metric` | MCP+Polly | data read | Evaluates a governed metric by name at chosen dimensions; builds SQL over the reserved `metrics` schema and runs it through the governed pipeline | Native | server.py:808, tools.py:1758 | None needed: `SELECT dim, m FROM metrics.<name>`; optional `query_metric(metric text, dimensions text[], filters text)` as sugar |
| `list_metrics` | MCP+Polly | model read | Governed metrics with description, ai_context, datatype, fact | SQL-readable (`metric_definitions`) | server.py:801, tools.py:1730, api/_meta_views.py | None needed: `SELECT` over `metric_definitions` |
| `upsert_metric` | MCP+Polly | model change | Creates or replaces a governed metric by name | No | server.py:1334, tools.py:1346 | `CALL metric_upsert(name text, expression text, description text, ai_context text, from_fact text)` |
| `delete_metric` | MCP+Polly | model change | Deletes a governed metric (irreversible) | No | server.py:1359, tools.py:1396 | `CALL metric_delete(name text)` |

### Find and describe

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `meta_resolve` | MCP+Polly | data read | The governed value a semantic address (`provisa://org/domain/tables/t/pk=v[/col]`) names, with as-of and as-recorded instants | No (GraphQL `resolve`, REST, MCP only) | server.py:649, data/resolve.py | `SELECT * FROM meta.resolve(uri text, as_of timestamptz DEFAULT NULL, as_recorded timestamptz DEFAULT NULL)` |
| `search_catalog` | MCP+Polly | model read | Semantic search for the k best-matching tables with columns, keys and schema | No | server.py:770, tools.py:1874 | `SELECT * FROM meta.search_catalog(query text, k int DEFAULT 5)` |
| `search_terms` | MCP+Polly | model read | Business-glossary lookup by name or definition with grounding, refs and paths to data | No | server.py:777, tools.py:1931 | `SELECT * FROM meta.search_terms(query text, lim int DEFAULT 25)` |
| `search_reference_library` | MCP+Polly | data read | Passage search over the org's reference documents the role may read, with neighbours and term citations | No | server.py:787, tools.py:1963 | `SELECT * FROM meta.search_reference_library(question text, k int DEFAULT 5)` |
| `generate_explore_queries` | MCP+Polly | model read | Natural-language question to ready-to-run SQL, GraphQL, Cypher, gRPC, JSON:API and OpenAPI queries (calls an LLM) | No | server.py:889, tools.py:431 | `SELECT * FROM meta.generate_explore_queries(question text, domains text[] DEFAULT NULL)` |
| `list_schemas` | MCP+Polly | model read | Catalog schemas with description and table count | SQL-readable (`registered_tables_meta`, `domains_meta`) | server.py:626, tools.py:164, api/_meta_views.py:1413 | None needed: `SELECT` over meta views; optional `meta.list_schemas()` |
| `list_tables` | MCP+Polly | model read | Tables of a schema with description and column count | SQL-readable (`registered_tables_meta`) | server.py:631, tools.py:178 | None needed: `SELECT` over meta views |
| `describe_table` | MCP+Polly | model read | Columns, keys and per-surface names of one table | SQL-readable (`table_columns_meta`, `table_keys`) | server.py:635, tools.py:258, api/_meta_views.py:1528 | None needed: `SELECT` over meta views |
| `list_commands` | MCP+Polly | model read | Registered commands the role may invoke, with arguments | SQL-readable (`tracked_functions_meta`) | server.py:643, tools.py:1417, api/_meta_views.py | None needed: `SELECT` over `tracked_functions_meta` |
| `describe_role` | MCP+Polly | model read | The role in force, its purpose and switchable roles | SQL-readable (`roles_meta`, `roles_parents`) | server.py:621, tools.py:2321 | None needed |
| `graphql_field_names` | MCP+Polly | model read | GraphQL, gRPC, JSON:API and OpenAPI identifiers of a table and columns | SQL-readable (`model_names_meta`, `names_report`) | server.py:844, tools.py:316 | None needed |
| `cypher_field_names` | MCP+Polly | model read | Cypher label, id property and property names of a table | SQL-readable (`model_names_meta`) | server.py:850, tools.py:375 | None needed |
| `list_native_tables` | MCP+Polly | model read | Tables read from a source itself, outside the governed catalog | No | server.py:900, tools.py:600 | `SELECT * FROM meta.native_tables(source_id text, schema_name text DEFAULT 'public')` |
| `describe_native_table` | MCP+Polly | model read | Columns and types of a table read from the source itself | No | server.py:908, tools.py:623 | `SELECT * FROM meta.native_columns(source_id text, schema_name text, table_name text)` |
| `tool_groups` | MCP+Polly | UI or session | Names the tool groups and adds one to the session | No | server.py:1480, tool_groups.py:1 | Out of scope (MCP session listing control) |

### Proposals

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `propose_source` | MCP+Polly | model change | Queues a new source for a person to review (never creates it) | No | server.py:823, tools.py:2078 | `SELECT * FROM meta.propose_source(source json, reason text)` |
| `propose_table` | MCP+Polly | model change | Queues a table of a registered source for review (never registers it) | No | server.py:834, tools.py:2132 | `SELECT * FROM meta.propose_table(tbl json, reason text)` |

### Glossary

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `list_glossary_terms` | MCP+Polly | model read | Glossary terms for curation, filtered by q | SQL-readable (`glossary_terms` in the admin source, api/_meta_views.py:273) | server.py:918, tools.py:641 | `SELECT * FROM meta.glossary_terms(q text DEFAULT NULL, include_deprecated bool DEFAULT true)` |
| `list_glossary_findings` | MCP+Polly | model read | Terms needing a curator's attention, with findings | No | server.py:1020, tools.py:798 | `SELECT * FROM meta.glossary_findings()` |
| `create_glossary_term` | MCP+Polly | model change | Creates an abstract term | No | server.py:929, tools.py:665 | `CALL glossary_create_term(name text, definition text DEFAULT NULL, domains text[] DEFAULT NULL)` |
| `update_glossary_term` | MCP+Polly | model change | Updates name, definition or export flag | No | server.py:942, tools.py:708 | `CALL glossary_update_term(term_id int, name text, definition text, export_excluded bool)` |
| `approve_glossary_term` | MCP+Polly | model change | Approves a draft term | No | server.py:962 | `CALL glossary_approve_term(term_id int)` |
| `deprecate_glossary_term` | MCP+Polly | model change | Deprecates an approved term | No | server.py:970 | `CALL glossary_deprecate_term(term_id int, reason text, retire_on date DEFAULT NULL)` |
| `retire_glossary_term` | MCP+Polly | model change | Retires a term; moves columns and tables to a successor | No | server.py:985 | `CALL glossary_retire_term(term_id int, reason text, successor int DEFAULT NULL, confirm_tag_loss text[] DEFAULT NULL, carry_tags bool DEFAULT false)` |
| `restore_glossary_term` | MCP+Polly | model change | Restores a deprecated or retired term | No | server.py:1012 | `CALL glossary_restore_term(term_id int)` |
| `delete_glossary_term` | MCP+Polly | model change | Deletes a term (irreversible) | No | server.py:1028, tools.py:815 | `CALL glossary_delete_term(term_id int)` |
| `add_glossary_term_edge` | MCP+Polly | model change | Adds a relationship edge between two terms | No | server.py:1036, tools.py:850 | `CALL glossary_add_edge(from_id int, to_id int, edge_type text)` |
| `remove_glossary_term_edge` | MCP+Polly | model change | Removes an edge between two terms | No | server.py:1046, tools.py:885 | `CALL glossary_remove_edge(from_id int, to_id int, edge_type text)` |
| `ground_glossary_term_to_table` | MCP+Polly | model change | Makes a term the class term of a table or view | No | server.py:1056, tools.py:914 | `CALL glossary_ground_table(term_id int, table_id int)` |
| `unground_glossary_term_from_table` | MCP+Polly | model change | Withdraws a term as a table's class term | No | server.py:1067, tools.py:942 | `CALL glossary_unground_table(term_id int, table_id int)` |
| `tag_glossary_term` | MCP+Polly | model change | Tags a Property term so its columns carry the tag | No | server.py:1077, tools.py:968 | `CALL glossary_tag_term(term_id int, tag_id text)` |
| `untag_glossary_term` | MCP+Polly | model change | Removes a tag from a term | No | server.py:1088, tools.py:1003 | `CALL glossary_untag_term(term_id int, tag_id text)` |

### Entities

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `list_entities` | MCP+Polly | model read | Entities (shared keys across sources) with rules, sources and relationship types | No | server.py:1098, entity_tools.py | `SELECT * FROM meta.entities()` |
| `describe_entity` | MCP+Polly | model read | One entity: definition, rules, aliases, exclusions, groundings, roles | No | server.py:1105, entity_tools.py | `SELECT * FROM meta.entity(entity text)` |
| `resolve_entity` | MCP+Polly | data read | Hub keys a name or identifier resolves to, normalized by the entity rules, with scores | SQL-readable (hub tables; the tool builds governed SQL) | server.py:1114, entity_tools.py | `SELECT * FROM entity_resolve(entity text, value text, kind text DEFAULT NULL, min_score float DEFAULT 1)` |
| `entity_references` | MCP+Polly | data read | A hub key's references and text mentions by domain, table and column | SQL-readable (hub tables; the tool builds governed SQL) | server.py:1129, entity_tools.py | `SELECT * FROM entity_references(entity text, hub_key text)` |
| `entity_neighbors` | MCP+Polly | data read | Walks the entity graph from a hub key with path confidence | SQL-readable (hub tables; the tool builds governed SQL) | server.py:1138, entity_tools.py | `SELECT * FROM entity_neighbors(entity text, hub_key text, type text DEFAULT NULL, depth int DEFAULT 1)` |
| `request_entity_exclusion` | MCP+Polly | model change | Asks stewards to exclude a link or hub row (never excludes it) | No | server.py:1161, entity_tools.py | `CALL entity_request_exclusion(entity text, hub_key text, domain_id text DEFAULT NULL, table_name text DEFAULT NULL, column_name text DEFAULT NULL, raw_value text DEFAULT NULL)` |
| `request_entity_grounding` | MCP+Polly | model change | Asks stewards to ground a column to an entity with a grounding role | No | server.py:1189, entity_tools.py | `CALL entity_request_grounding(entity text, domain_id text, table_name text, column_name text, grounding_role text)` |

### Data products

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `list_data_products` | MCP+Polly | model read | Data products with domain, owner, status | SQL-readable (`data_products_meta`) | server.py:1217, tools.py:1033 | `SELECT * FROM meta.data_products()` |
| `list_data_product_findings` | MCP+Polly | model read | Products needing a curator's attention | No | server.py:1326, tools.py:1269 | `SELECT * FROM meta.data_product_findings()` |
| `create_data_product` | MCP+Polly | model change | Creates or fully replaces a product by id | No | server.py:1223, tools.py:1097 | `CALL data_product_upsert(id text, domain_id text, name text, purpose text, owner json, team json)` |
| `set_data_product_members` | MCP+Polly | model change | Sets the members to exactly these tables and commands | No | server.py:1260, tools.py:1057 | `CALL data_product_set_members(id text, tables text[], commands text[])` |
| `delete_data_product` | MCP+Polly | model change | Deletes a product (irreversible) | No | server.py:1271, tools.py:1297 | `CALL data_product_delete(id text)` |
| `publish_data_product` | MCP+Polly | model change | Publishes a draft product | No | server.py:1277 | `CALL data_product_publish(id text)` |
| `deprecate_data_product` | MCP+Polly | model change | Deprecates a live product | No | server.py:1285 | `CALL data_product_deprecate(id text, retire_on date DEFAULT NULL)` |
| `retire_data_product` | MCP+Polly | model change | Retires a product, moving members to a successor | No | server.py:1301 | `CALL data_product_retire(id text, successor text DEFAULT NULL)` |
| `restore_data_product` | MCP+Polly | model change | Restores a deprecated or retired product | No | server.py:1317 | `CALL data_product_restore(id text)` |

### Tags

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `assign_tag` | MCP+Polly | model change | Puts a tag on an object or changes the assignment (proposal a person confirms) | No | model_tool_specs.py:732, model_tools.py | `CALL tag_assign(tag_id text, object_type text, object_id text, reason text, expiry date, citations json)` |
| `unassign_tag` | MCP+Polly | model change | Takes a tag off an object | No | model_tool_specs.py:748, model_tools.py | `CALL tag_unassign(tag_id text, object_type text, object_id text)` |
| `cite_tag_assignment` | MCP+Polly | model change | Cites a document or section for an assignment | No | model_tool_specs.py:756, model_tools.py | `CALL tag_cite_assignment(assignment_id int, citation json)` |
| `uncite_tag_assignment` | MCP+Polly | model change | Removes a citation from an assignment | No | model_tool_specs.py:767, model_tools.py | `CALL tag_uncite_assignment(assignment_id int, citation_id int)` |
| `cite_tag_definition` | MCP+Polly | model change | Cites why a tag exists | No | model_tool_specs.py:777, model_tools.py | `CALL tag_cite_definition(tag_id text, citation json)` |
| `uncite_tag_definition` | MCP+Polly | model change | Removes a citation from a tag definition | No | model_tool_specs.py:787, model_tools.py | `CALL tag_uncite_definition(tag_id text, citation_id int)` |

### Profiler

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `find_table_id` | MCP+Polly | model read | A registered table's numeric id from domain and name | SQL-readable (`registered_tables_meta`) | model_tool_specs.py:45, model_tools.py | `SELECT * FROM meta.table_id(domain text, tbl text)` (or SELECT over `registered_tables_meta`) |
| `list_profilers` | MCP+Polly | model read | Profiler sources with schedule, budget and member tables | No | model_tool_specs.py:56, model_tools.py | `SELECT * FROM meta.profilers()` |
| `set_table_profiler` | MCP+Polly | model change | Adds or removes a table to a profiler | No | model_tool_specs.py:64, model_tools.py | `CALL profiler_set_table(table_id int, profiler_source_id text DEFAULT NULL)` |
| `run_profiler` | MCP+Polly | data change | Runs a profiler now over all member tables | No | model_tool_specs.py:80, model_tools.py | `CALL profiler_run(source_id text)` |
| `run_table_profile` | MCP+Polly | data change | Profiles one table now | No | model_tool_specs.py:87, model_tools.py | `CALL profile_table(table_id int)` |
| `declare_table_profile` | MCP+Polly | data change | Stores a hand-written profile in the active environment | No | model_tool_specs.py:95, model_tools.py | `CALL profile_declare(table_id int, profile json)` |
| `get_profile_run_as_declared` | MCP+Polly | data read | A profile run as an editable declared profile | No | model_tool_specs.py:109, model_tools.py | `SELECT * FROM profile_as_declared(table_id int, run_id int DEFAULT NULL)` |
| `list_profile_runs` | MCP+Polly | model read | A table's profile runs, newest first | No | model_tool_specs.py:119, model_tools.py | `SELECT * FROM profile_runs(table_id int)` |
| `get_table_profile` | MCP+Polly | data read | One run's results as the role may see them (masked stay masked) | No | model_tool_specs.py:127, model_tools.py | `SELECT * FROM table_profile(table_id int, run_id int DEFAULT NULL, kinds text[] DEFAULT NULL)` |
| `list_profile_constraints` | MCP+Polly | model read | Proposed constraints and decisions from the latest run | No | model_tool_specs.py:145, model_tools.py | `SELECT * FROM profile_constraints(table_id int)` |
| `decide_profile_constraint` | MCP+Polly | model change | Accepts or dismisses one proposed constraint | No | model_tool_specs.py:155, model_tools.py | `CALL profile_decide_constraint(table_id int, kind text, column_name text, decision text, definition json DEFAULT NULL)` |
| `forget_profile_constraint` | MCP+Polly | model change | Withdraws a decision by id | No | model_tool_specs.py:175, model_tools.py | `CALL profile_forget_constraint(decision_id int)` |
| `export_profile_constraint` | MCP+Polly | model change | Adds an accepted constraint to a data-quality checker table | No | model_tool_specs.py:186, model_tools.py | `CALL profile_export_constraint(decision_id int, checker_id int DEFAULT NULL)` |
| `list_profile_checks` | MCP+Polly | model read | What a drift or expectation check can use | No | model_tool_specs.py:201, model_tools.py | `SELECT * FROM profile_checks(table_id int)` |
| `create_drift_check` | MCP+Polly | model change | Adds a drift check to a checker | No | model_tool_specs.py:210, model_tools.py | `CALL profile_create_drift_check(table_id int, checker_id int DEFAULT NULL)` |
| `create_expectation_check` | MCP+Polly | model change | Adds an expectations-table check to a checker | No | model_tool_specs.py:220, model_tools.py | `CALL profile_create_expectation_check(table_id int, expectations_table_id int, checker_id int DEFAULT NULL)` |

### Fakes and classification kinds

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `list_fake_kinds` | MCP+Polly | model read | Fake kinds and methods a column can declare | No | model_tool_specs.py:236, model_tools.py | `SELECT * FROM meta.fake_kinds()` |
| `get_table_fakes` | MCP+Polly | model read | Each column with its fake, stable flag, rule, pii tag and family | No | model_tool_specs.py:249, model_tools.py | `SELECT * FROM table_fakes(table_id int)` |
| `set_column_fake` | MCP+Polly | model change | Sets or clears a column's fake, synthetic rule and stable flag | No | model_tool_specs.py:258, model_tools.py | `CALL fake_set_column(table_id int, column_name text, fake json, synthetic_rule json, stable bool)` |
| `propose_fakes` | MCP+Polly | model read | Proposes fakes and rules from the latest profile run; saves nothing | No | model_tool_specs.py:281, model_tools.py | `SELECT * FROM fake_proposals(table_id int)` |
| `list_classification_kinds` | MCP+Polly | model read | Profiler classification kinds, shipped and custom | No | model_tool_specs.py:495, model_tools.py | `SELECT * FROM meta.classification_kinds()` |
| `create_classification_kind` | MCP+Polly | model change | Adds a custom kind | No | model_tool_specs.py:506, model_tools.py | `CALL classification_create_kind(label text, pattern text, check_name text DEFAULT NULL, sensitive bool DEFAULT false)` |
| `change_classification_kind` | MCP+Polly | model change | Changes a kind by id | No | model_tool_specs.py:541, model_tools.py | `CALL classification_change_kind(id text, enabled bool, threshold float, sensitive bool, mask_preset text)` |
| `delete_classification_kind` | MCP+Polly | model change | Deletes a custom kind with its decisions | No | model_tool_specs.py:565, model_tools.py | `CALL classification_delete_kind(id text)` |

### Synthetic data and environments

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `list_synthetic_datasets` | MCP+Polly | model read | Synthetic datasets in the environment | No | model_tool_specs.py:298, model_tools.py | `SELECT * FROM synthetic_datasets()` |
| `list_synthetic_profile_runs` | MCP+Polly | model read | Tables with succeeded runs a dataset can be generated from | No | model_tool_specs.py:306, model_tools.py | `SELECT * FROM synthetic_profile_runs(env text)` |
| `define_synthetic_dataset` | MCP+Polly | model change | Defines or replaces a synthetic dataset | No | model_tool_specs.py:314, model_tools.py | `CALL synthetic_define(id text, seed int, scale float, tables json)` |
| `generate_synthetic_dataset` | MCP+Polly | data change | Generates a dataset's rows into its store schema | No | model_tool_specs.py:362, model_tools.py | `CALL synthetic_generate(id text)` |
| `get_synthetic_report` | MCP+Polly | data read | Comparison report of a generated dataset | No | model_tool_specs.py:370, model_tools.py | `SELECT * FROM synthetic_report(id text)` |
| `drop_synthetic_dataset` | MCP+Polly | data change | Drops a dataset and its generated tables | No | model_tool_specs.py:378, model_tools.py | `CALL synthetic_drop(id text)` |
| `get_environment_detail` | MCP+Polly | model read | An environment's parent, data mode, mutation handling and source bindings | No | model_tool_specs.py:386, model_tools.py | `SELECT * FROM environment_detail(env text)` |
| `set_environment_data` | MCP+Polly | model change | Changes data mode and mutation handling | No | model_tool_specs.py:396, model_tools.py | `CALL environment_set_data(env text, mode text, mutations text)` |
| `set_source_binding` | MCP+Polly | model change | Sets one source's binding in an environment | No | model_tool_specs.py:418, model_tools.py | `CALL environment_bind_source(env text, source_id text, binding text, connection json)` |
| `recopy_environment_sources` | MCP+Polly | data change | Replaces named sources' connections with the parent's | No | model_tool_specs.py:435, model_tools.py | `CALL environment_recopy_sources(env text, sources text[] DEFAULT NULL)` |
| `get_environment_synthetic_plan` | MCP+Polly | model read | What generating a Test environment's model would do | No | model_tool_specs.py:446, model_tools.py | `SELECT * FROM environment_synthetic_plan(env text)` |
| `generate_environment_model` | MCP+Polly | data change | Generates a Test environment's whole model (two-call digest) | No | model_tool_specs.py:456, model_tools.py | `CALL environment_generate_model(env text, digest text DEFAULT NULL)` |
| `reset_environment_mutations` | MCP+Polly | data change | Drops a Reversible environment's mutations | No | model_tool_specs.py:477, model_tools.py | `CALL environment_reset_mutations(env text)` |
| `export_model_config` | MCP+Polly | model read | Exports the org's model as YAML | No | model_tool_specs.py:485, model_tools.py | `SELECT * FROM meta.export_model_config()` |

### Polly only

| Tool | Where | Kind | What it does | Backed by | Evidence | Proposed command or signature |
|---|---|---|---|---|---|---|
| `search_docs` | Polly only | model read | Searches the product documentation | No | chat.py:218 | Out of scope (static product docs, not governed data) |
| `read_doc` | Polly only | model read | Reads one docs page or section | No | chat.py:244 | Out of scope (static product docs) |
| `read_attachment` | Polly only | UI or session | Reads a file attached in the chat | No | chat.py:266 | Out of scope (chat session plumbing) |
| `offer_download` | Polly only | UI or session | Hands the user a file card (code, report, model export) | No | chat.py:291 | Out of scope (chat UI delivery) |
| `admin_schema` | Polly only | model read | Reads the admin GraphQL schema | No | chat.py:369 | Out of scope (admin API introspection) |
| `admin_query` | Polly only | data read | Runs an admin GraphQL query as the user | No | chat.py:387 | Out of scope (a passthrough to the admin API; each admin read is covered by its own row) |
| `admin_rest_routes` | Polly only | model read | Lists the UI's admin REST routes | No | chat.py:403 | Out of scope (admin API introspection) |
| `source_types` | Polly only | model read | The source types the Sources page offers | No | chat.py:418 | Out of scope (static metadata); optional `SELECT * FROM meta.source_types()` |
| `discover_relationships` | Polly only | model change | Runs relationship discovery for a table's domain as a stored run | No | chat.py:443 | `SELECT * FROM meta.discover_relationships(domain_id text)` |
| `search_govdata_subjects` | Polly only | external lookup | Matches a topic to GovData (askamerica) subjects | No | chat.py:464 | `SELECT * FROM meta.search_govdata_subjects(topic text)` |
| `search_kaggle_datasets` | Polly only | external lookup | Searches public Kaggle datasets with the operator's token | No | chat.py:479 | `SELECT * FROM meta.search_kaggle_datasets(topic text)` |
| `refresh_mv` | Polly only | data change | Triggers a manual refresh of a materialized view (user confirms in the chat) | No | chat.py:1053 | `REFRESH MATERIALIZED VIEW <name>` as a command: `CALL mv_refresh(mv_id text)` |
| route-change tool | Polly only | UI or session | Moves the browser to an app route (the route-change tool; its name is a banned word in the docs prose check) | No | chat.py:925 | Out of scope (UI route change) |
| `present_choice` | Polly only | UI or session | Shows a choice widget in the chat | No | chat.py:1065 | Out of scope (UI widget) |
| `show_plan` | Polly only | UI or session | Shows the steps of a request that needs several, and their progress, in the chat | No | polly_plan.py | Out of scope (UI widget) |
| `run_helpers` | Polly only | UI or session | Gives independent parts of a request to helpers, further conversations with Polly's own model that only read | No | polly_helpers.py | Out of scope (each read a helper makes has its own row) |
| `admin_mutation` | Polly only | UI or session | Sends an admin GraphQL mutation from the user's browser after confirmation | No | chat.py:1094 | Out of scope (UI confirmation passthrough; each mutation is covered by its own row) |
| `admin_request` | Polly only | UI or session | Calls an admin REST route from the user's browser after confirmation | No | chat.py:1118 | Out of scope (UI confirmation passthrough) |
| `read_screen` | Polly only | UI or session | Reads the user's current screen and editor text | No | chat.py:1175 | Out of scope (UI state) |
| `web_search` | Polly only | external lookup | Server-hosted web search (Anthropic tool) | No | chat.py:2833 | Out of scope (hosted by the model vendor) |
| `web_fetch` | Polly only | external lookup | Server-hosted web fetch (Anthropic tool) | No | chat.py:1211 | Out of scope (hosted by the model vendor) |

Commands registered by an operator are not in this table: `command_tools.py` already lists each one as its own tool and calls it as a command, so they meet the rule.

## Proposed jobs, ordered by value

Each job is one agent and one branch. The first job unblocks all the others; after it the rest are independent and can run in parallel.

| Order | Job | Covers | Size |
|---|---|---|---|
| 0 | `MCP-CMD-FOUNDATION` | The shipped command file and registry for MCP-backed commands: a second YAML beside `apoc_commands.yaml`, `_REGISTRY` entries, bindings for every protocol (not `exclude: true`), and one adapter so `server._tool` wrappers call the command through `invoke_tracked_function` instead of `tools.py`. Adds a check, as `tool_groups.check_registered` does, that every in-scope tool has a command. Proof of the path: `list_metrics` and `query_metric` move onto it. | 2 (needs the three-surface test: SQL, GraphQL, MCP) |
| 1 | `MCP-CMD-STATS` | `stats_describe`, `stats_correlate`, `stats_regress`, `stats_compare`, `stats_forecast` as table functions over a SQL text argument. Highest value: pure data reads that every SQL client can use. Implementations already exist (`tools.py:2388-2477`, `provisa/api/mcp/stats.py`). | 5 tools |
| 2 | `MCP-CMD-SEARCH` | `meta.search_catalog`, `meta.search_terms`, `meta.search_reference_library`, `meta.generate_explore_queries`. Reads that a SQL or Cypher client lacks today. | 4 tools |
| 3 | `MCP-CMD-ENTITY` | `entity_resolve`, `entity_references`, `entity_neighbors`, `meta.entities`, `meta.entity`, `meta.resolve` (`meta_resolve`), plus `entity_request_exclusion` and `entity_request_grounding`. The reads already build governed SQL (`entity_tools.py`), so the move is a wrapper. | 8 tools |
| 4 | `MCP-CMD-DATA-CHANGES` | The data-changing commands that are not model edits: `refresh_mv` (Polly only, user-confirmed), `graph_clear`, `profiler_run`, `profile_table`, `synthetic_generate`, `synthetic_drop`, `environment_*` generate, recopy and reset. Smallest set that changes stored rows. | about 8 tools |
| 5 | `MCP-CMD-GLOSSARY` | All 15 glossary tools as `glossary_*` commands and `meta.glossary_terms`, `meta.glossary_findings`. They already share `change_glossary_term_status` (`tools.py:755`). | 15 tools |
| 6 | `MCP-CMD-PRODUCTS-METRICS` | Data products (9) and `metric_upsert`, `metric_delete`. They share `change_data_product_status` (`tools.py:1212`). | 11 tools |
| 7 | `MCP-CMD-TAGS` | The six tag tools. Each is a proposal a person confirms (`_CONFIRMED` in `model_tool_specs.py`), so the command must return the proposal and not apply it. | 6 tools |
| 8 | `MCP-CMD-PROFILER` | Profiler reads and decisions: `list_profilers`, profile runs, constraints and checks, `find_table_id` (16 tools, thin wrappers over admin routes in `model_tools.py`). | 16 tools |
| 9 | `MCP-CMD-FAKES-CLASS` | Fakes and classification kinds (8 tools). | 8 tools |
| 10 | `MCP-CMD-SYNTH-ENV` | Synthetic datasets and environment reads and definitions that remain after the data-changing job (about 10 tools), plus `export_model_config`. | about 11 tools |
| 11 | `MCP-CMD-PROPOSE-NATIVE` | `propose_source`, `propose_table`, `meta.native_tables`, `meta.native_columns`, `discover_relationships`. | 5 tools |
| 12 | `MCP-CMD-EXTERNAL` | `jev_evaluate`, `search_govdata_subjects`, `search_kaggle_datasets`. Last: they call outside services with operator keys, so each command needs the credential to come from the org secret store and not the call. | 3 tools |

Not a job: the 14 meta-view reads (`list_schemas`, `list_tables`, `describe_table`, `list_commands`, `list_metrics`, `describe_role`, `graphql_field_names`, `cypher_field_names`, `find_table_id` and the like) are already SQL-readable. A later pass decides whether the MCP tool should select from the view, so the tool stops owning a second implementation.

## Open questions for the maintainer

The first question is scope. Do model reads and edits (glossary, data products, tags, profiler, environments) count as data? The table lists them; narrowing to data reads and data changes drops 79 model rows from the job list.

The second is naming. Should reads carry a `meta.` prefix and changes use `CALL name(...)`, or should one namespace such as `provisa.*` hold both? APOC uses its own dotted names in the Cypher binding only.

Third, tag tools are proposals a person confirms, so a command that only queues the proposal needs the same pending-request queue every surface can read (the Requests page).