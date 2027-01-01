# Features

<!-- Generated from docs/arch/features.yaml by scripts/gen_features_doc.py. Do not hand-edit. -->

What Provisa does, feature by feature.

## Model your data

### Source registration

You add a source by naming its type and giving the connection details. Provisa checks the connection before it saves anything, and the source is live without a restart. The same registration path serves the Sources page, the chat assistant and approved requests, so a source behaves the same whichever way it arrived. For a file-based source you can upload the file on the form instead of typing a path.
{ #source-registration-connect }

Connecting a source exposes nothing. A table can be queried only after someone with the right registers it. Until then it's invisible: it doesn't appear in the schema browser and can't be named in a query. Registering a table puts it straight into the generated schema, so the schema shows what the business chose to publish, whatever the database's own layout. Some sources need extra care at this step. A graph source has no table list to browse, so you supply the query, and a table that takes parameters declares them so callers know what to pass.
{ #source-registration-explicit-tables }

Register Table lists the schemas and tables the source actually offers, using the source's own names for them. Internal namespaces such as engine catalogs or cache schemas never show up. Columns arrive with a data type, including the precision and scale of numbers, and a column is never saved without one. Where the source has a native catalog that tells more, Provisa asks it; otherwise it asks the engine.
{ #source-registration-introspection }

The table picker lists lookups apart from ordinary tables. A lookup is a table that can't be read without a parameter, such as a remote GraphQL field with a required `id` or an OpenAPI operation with a path parameter. Lookups sit in their own group, **Lookups (need a parameter)**. Each is marked 🔑, as in `🔑 customer`, and its tooltip names what it needs, such as `needs id`. You see the required filter before you pick the table.
{ #source-registration-lookups }

### Connector catalog

Provisa reads the common relational databases and cloud warehouses: PostgreSQL, MySQL and their wire-compatible relatives, SQL Server, Oracle, Snowflake, BigQuery, Databricks, Athena and others, plus Trino and HiveServer2 endpoints. You register one with host, credentials and database, and the same registration works whichever engine runs underneath. Operators can also declare their own connectors in configuration when a source is not in the list.
{ #connector-catalog-relational-and-warehouses }

Files are sources too. CSV, Parquet, SQLite and DuckDB files, Iceberg and Delta Lake tables, and directories of files matched by a glob all register as tables, with column names mapped to GraphQL-friendly fields. Iceberg and Delta tables can be read as of an earlier point in time. A files source can also crawl web pages, landing HTML tables and linked data files as ordinary tables, which is how Wikipedia becomes a source.
{ #connector-catalog-files-and-lake }

Non-relational stores appear as tables you can join to everything else. MongoDB and Cosmos DB, Elasticsearch, Redis, Cassandra, Druid, Pinot, Prometheus and Splunk are covered, along with the vector store Qdrant and the graph and triple stores Neo4j and SPARQL endpoints. Each has a mapping from its native shape to columns, so a document or a metric series reads like any other row.
{ #connector-catalog-nosql-search-and-graph }

A remote GraphQL, gRPC or OpenAPI service can be registered as a source. Provisa introspects the schema or spec, turns each readable operation into a virtual table, and turns write operations into commands you register one at a time. The service's authentication, depth limits and relationships to local tables are configured at registration, and a refresh re-reads the spec on demand. Everything the service returns passes through the same row, column and masking rules as local data.
{ #connector-catalog-remote-schemas }

Business applications register as named source types: Salesforce, ServiceNow, SharePoint, Jira, Google Workspace, Microsoft 365, Google Sheets and cloud inventory, along with branded APIs built on the generic API sources: Stripe over OpenAPI, and GitHub and GitLab over GraphQL. Each asks only for what that application needs, such as a login URL and credential, and exposes its objects as tables. Operations to exclude, and write operations to expose, are chosen one at a time.
{ #connector-catalog-saas-and-enterprise }

Event and reference data has its own source types. Kafka topics register with schemas inferred from the topic or a schema registry, log files become tables, and AskAmerica exposes U.S. government open data by subject. Kaggle datasets can be searched and registered, and data-quality checkers and profilers report their results as tables. Node and Python sources let a script supply rows when no connector exists.
{ #connector-catalog-streams-logs-and-public-data }

### Semantic model

Provisa decides every client-facing name in one place. You can alias a table or column, add a description that shows up in the schema, and prefix names with their domain. A naming convention can match Hasura's if you are migrating. Every protocol uses the same names, comparisons go through one normalizer, and nothing is matched by guesswork. A table's SQL address is unique within its domain.
{ #semantic-model-naming }

Registered tables and views are queryable under the user's own rights, with no separate governance mode. You pick which columns to publish, mark primary keys, including composite ones, and declare unique constraints. Columns can pull values out of JSON with a path, and nested fields can be promoted to real columns. Path columns are computed and read-only. A computed column is an expression over the other columns of its row, written once on the table and read by name in SQL. It follows the masks of the columns it uses.
{ #semantic-model-tables-and-columns }

Relationships describe how tables join, and they turn into nested fields in GraphQL and joins elsewhere. Provisa proposes candidates from foreign keys and ranks them by how much evidence backs each one, and a steward confirms or rejects them. Cross-source relationships are declared by hand with a cardinality. Saving a relationship marks the key columns on both sides, and a relationship alias becomes the type name in Cypher. A relationship can feed a parameterized table, such as a code source's function, from its source's columns, so a join scores each source row the role reads, with the role's masks applied to the values passed.
{ #semantic-model-relationships }

Domains group tables by business area. Each domain has a steward, can nest under a parent, and decides which other domains may read its tables. Views, relationships and grants that cross a domain boundary are approved by the domain that owns the data, and cross-domain access is enforced in GraphQL and in SQL alike. A deployment that does not want domains can turn them off.
{ #semantic-model-domains }

The model is stored once in a model store: sources, tables, columns, relationships, roles, rules and views. Every save goes through a check that shows what the change would affect before it lands. You can review the whole model as JSON or as a workbook.
{ #semantic-model-governed-changes }

The entity relationship diagram is a view of the Tables and Relationships pages, turned on by its icon, and draws every registered table and its relationships. Tables sit inside a box for their domain, and a domain can be collapsed to hide its tables. Domains are packed side by side to fill the pane. A toggle picks how much of each table to show: all columns, only key columns, or none. Hovering a domain, table or column shows its description. The table or relationship whose detail panel is open is highlighted. The diagram follows the domain filter on the page and draws a relationship backed by a junction table through that table's own node. Point at the diagram to show its image controls: zoom, fit, full screen, and a download as SVG, PNG, JPEG or JSON.
{ #semantic-model-erd }

An arrangement you build by hand can be kept as a named layout. The **Layout** menu in the diagram's toolbar lists the saved layouts beside **Automatic**, the generated arrangement, which always exists and can't be deleted. **Save as…** names a new layout, **Save** writes your changes to the one shown, and **Delete** removes it for everyone. Once you change the diagram, the layout is marked **Unsaved**. A layout keeps the selection, where each domain and table stands, what is collapsed, and every option in the toolbar: column detail, edge style, snap and whether orphans show. Columns and relationships always come from the live model. Places are kept by id, so a renamed table keeps its place, and a deleted one simply disappears. A table registered later in a domain the layout shows is not placed for you: it waits in a "new since the layout was saved" tray until you click **Place**. Layouts are shared in the environment. Anyone signed in can open one, and read rights still apply, so a reader sees a layout without the tables they can't read. Saving and deleting a layout need the right to register tables. To link to one, add it to the page address: `?view=erd&layout=Sales%20overview`.
{ #semantic-model-erd-layouts }

### Views

A view is a computed dataset written in semantic SQL and registered in the model. It gets the same governance as a table: row security, masking, column visibility and role-based schema. Analysts use views to pull cross-domain data into their own domain for reports, and creating one needs approval unless the author already holds the rights to everything underneath.
{ #views-governed-datasets }

Mark a view as materialized and Provisa keeps a periodically refreshed copy. Queries that match the view's pattern are rewritten to read the copy without anyone changing the query.
{ #views-materialization }

A view can be built from metrics, choosing the metrics, dimensions and filters to project. Views, metric views and other definition-backed relations have no physical source of their own, and they are registered without a placeholder one.
{ #views-from-metrics }

### Metrics and aggregates

Every table can offer an aggregate query and a group-by query in the style Hasura users know. A modeler turns them on per table, and roles are gated on whether they may aggregate at all. Gated tables get these on the gRPC, JSON:API and OpenAPI surfaces too. Expensive aggregates can be served from a materialized copy when one matches. A group-by is ordered by its keys and its aggregates, so a limit returns the top groups, such as the ten slowest pages by average time.
{ #metrics-and-aggregates-aggregates }

A metric is a named, governed aggregate with its own definition. You write it once and every query surface can use it with that surface's native syntax. Fact and entity roles you assign to tables carry through, and the Explore page builds SQL from metrics, facts and dimensions, limited to the domains you have checked. Metrics are managed on their own page with inline editing.
{ #metrics-and-aggregates-metric-objects }

### Glossary, tags and ontology

The business glossary maps plain-language terms to the physical fields behind them. Terms can be derived from column names or written by hand, scoped to one or more domains, related to other terms, and owned by a curator. A term with relationships cannot be deleted. Reading the glossary and administering it are separate rights.
{ #glossary-tags-ontology-terms }

Find terms proposes new terms from the places your organization already writes definitions down. It reads a document (PDF, Word, Markdown, HTML, plain text or a regulation's eCFR XML), a registered table of terms and definitions, or a registered table of text. A table of terms and definitions is read as it stands, with no AI model. A document or a table of text is read by the organization's AI model, within the role's AI budget. Every proposal lands in a review queue as a draft that cites the passages or rows it came from, and is matched against the glossary so it is offered as a new term or a merge. See [Finding terms in documents and tables](ontology.md#finding-terms-in-documents-and-tables).
{ #glossary-tags-ontology-find-terms }

Tags come from one org-wide registry. A tag can apply to sources, tables, columns or relationships, and can take a parameter such as the entity a column holds. People assign tags; nothing assigns them automatically. A few system tags have fixed meaning, and the deprecated tag works on any model object. Tags travel with metadata exports and show up in catalog comments.
{ #glossary-tags-ontology-tags }

The glossary and the tag graph are data. Terms, their physical references and relationships, and every tag assignment can be queried like any other table in the meta domain, so a report or an AI client can ask what a column means or what is tagged sensitive.
{ #glossary-tags-ontology-queryable-metadata }

Entity resolution scores and explains every match. A name match is weighted by how common the name is, so a rare name is strong evidence and a common one only a candidate. Two rows of one domain that carry different identifiers of one kind never merge. Fuzzy matching compares rows only within blocks, so it scales to many millions of rows. A hub row that would grow too large or gather conflicting identifiers is held for a steward, and every hub row says which rule, evidence and score joined each of its rows.
{ #glossary-tags-ontology-entity-resolution-quality }

### Catalog and discovery

People find data in layers that get more governed as they go: the source's own schema, the registered model, the semantic names and the data products. Catalog and schema metadata also say which tables support aggregates and group-by.
{ #catalog-and-discovery-discovery }

A data product bundles tables from one domain into something a consumer can browse. Its page lists related tables, the profiles of its tables and a lineage view drawn in lanes by distance from the product's tables. Marking a table as a data product limits what metadata exports publish.
{ #catalog-and-discovery-data-products }

Provisa publishes the model to external catalogs such as OpenMetadata and Atlas. The payload carries tables, columns, domains, stewards, lineage and the governance facts Provisa enforces, with stable provisa:// addresses. Pushes happen on change or on demand from the CLI. A catalog's human enrichment is preserved on update, and columns can be held back from export.
{ #catalog-and-discovery-metadata-export }

Data products can be listed in the catalogs of the warehouse they run on, including Snowflake Horizon and BigQuery Dataplex. Descriptions, data dictionaries, governance tags and the link back to the product's page in Provisa are generated from the model.
{ #catalog-and-discovery-warehouse-listings }

The semantic model can be exported to the standards other tools read: Apache Ossie, the dbt semantic manifest, the Cube model and a dbt sources file.
{ #catalog-and-discovery-model-interchange }

### Environments

An organization can run its governed model in more than one environment, such as dev, test and prod. Each environment is a schema of its own. Copying one environment into another carries the model and nothing else; connection settings are set per environment, and write authority is never carried over. Copying into an existing environment is a merge. A credential belongs to exactly one environment, and the browser always says which one it is reading.
{ #environments-isolation }

Changes are saved as immutable builds, so promotion and rollback are exact. You can compare two environments, merge all of one or part of it, and step back and forward along an environment's history. A merge lands as one commit, needs a comment, says when it overwrites someone else's work, and waits for approval if the target is protected. Every operation is also available from the command line.
{ #environments-promotion-and-history }

Each environment has a git repository that mirrors it, one file per entity, so the model lives in version control and can be applied back from files. Provisa pushes to the git host you already use and pulls from it, and your own CI runs the checks. A non-prod environment can also be exported for a developer's desktop.
{ #environments-git-and-ci }

A non-prod environment can own the data it needs. It may hold synthetic datasets generated to match the real shape, have copies of its file-based sources, and keep its own derived stores, all removed when it is. Each environment has one data mode, chosen when you create it. Temporary environments expire and cannot use the administrator's mutation bypass.
{ #environments-test-data }

Authority is scoped to an environment, and the usual way to get it is to create your own. Two rights govern managing environments, and neither comes with an analyst role by default. An invitation can say which environment its redeemer works in, and a membership can be confined to one, which the switcher then shows.
{ #environments-access }

### Regions and data residency

A deployment can run clusters in several regions off one shared model. The model is declared once; each cluster has its own nodes, engine, replica storage, cache and record, and serves clients that connect to its address. What a reader sees follows the model's rules, wherever they connect, and each audit record names the region whose data answered.
{ #regions-and-residency-clusters }

Residency is a short list of rules. Row and column rules written on user attributes and on the region of the node answering decide what each reader gets and what crosses between regions. A table can name a home region, and only that region builds and refreshes its replica. Readers elsewhere read that replica in place, with their own rules applied in the home region, so only what they may see leaves it. When the home region cannot serve, the read is refused rather than answered from the source live somewhere else. Setting or moving a table's home region needs the data-residency right for the regions involved.
{ #regions-and-residency-residency-rules }

### Commands and functions

Stored procedures and functions in a source can be tracked and exposed as GraphQL mutations or queries. A function returns a registered table or declares its own result shape in JSON Schema. Result rows resolve nested relationships and run directly against the source's connection. Discovered routines are offered for registration, never added automatically.
{ #commands-and-functions-tracked-functions }

An HTTP endpoint can be registered as a command and called like a mutation or query. Its arguments and return type are declared inline, and it is exposed only after a steward approves it.
{ #commands-and-functions-webhooks }

A command can also be implemented by a Provisa SQL statement with typed arguments, including MongoDB aggregation pipelines. Commands can be called inline within a larger SQL statement, take bind parameters and column references as arguments, and appear in every protocol that lists registered commands. An agent is a command as well, so SQL, Cypher, GraphQL, REST and MCP can put a question to it and read one of its results as rows.
{ #commands-and-functions-sql-commands }

The Commands page lists everything registered, grouped by type, with a form to add one and a Test button that runs it with sample arguments and shows the result with the governance applied.
{ #commands-and-functions-command-admin }

A trigger runs a command, a SQL statement or a webhook on a cron schedule or on an event. A trigger on a registered table fires once per burst of changes its change signal reports, whether that is a database's own change stream, Debezium, Kafka, the signal webhook or a write made through Provisa, and it can also fire on the table's error or quarantine event. The command receives what fired it as arguments.
{ #commands-and-functions-scheduled-triggers }

### Writes

A write goes to the one source that owns the table. What a role may write is stated per table and per operation as a write grant: the columns an insert or update may set, the rows an update or delete may touch, a check every written row must pass, and presets the grant fills in itself. A table holds no grants until one is given, mutation inputs show only the columns a grant names, and a child role inherits its parent's grants. Only registered tables get mutations. Upserts and batched mutations are available.
{ #writes-governed-mutations }

Writes take the best available path for the source: its native driver, a generic SQLAlchemy driver, the source's own bundled PostgreSQL-wire server for Salesforce, SharePoint and ServiceNow, the engine's write-capable connector, or the application's API for calendar and task writes. A statement over a Qdrant collection is written to Qdrant directly. Every write on every surface passes through one admission step.
{ #writes-write-routing }

Whether a mutation is a write is settled by its contract. What the caller says doesn't change it. A global write capability and per-mutation grants decide who may run mutations, and only an admin can reclassify one as read-safe. At registration, Provisa suggests which table a mutation belongs to.
{ #writes-classification }

## Govern access

### Roles and capabilities

What a person can do is spelled out as capabilities, and each capability is assigned on its own. Registering sources, defining relationships, writing security rules and administering the organization are separate rights, so an admin builds a role from the pieces it needs. Every gate in the server and the UI tests a capability, never a role name, and every admin handler sits behind one. A role grant can carry an expiry, and a role can remove grants that have gone unused for a set number of days; each removal is recorded, and where mail is configured the holder and the admins are told before a grant ends.
{ #roles-and-capabilities-capabilities }

A role can inherit from one parent, and the child gets everything the parent holds. A request can act as several of the caller's roles at once: their rights are combined, each row is read under the rules of the roles that admitted it, and the audit names every role that acted. Roles can also come from a user's attributes. A declared attribute such as region gives a user the role region__eu, and a grant can require it alongside another role, so "an analyst in the EU sees this column unmasked" is an ordinary grant. Every role carries a description of what it is for, so an access review can read why it exists.
{ #roles-and-capabilities-inheritance }

Domains are permission boundaries. A role reads freely inside the domains it is granted and needs an explicit grant for any other. Even the built-in operations domain follows this rule, and a seeded data steward role owns the governance of a domain.
{ #roles-and-capabilities-domain-access }

Platform administration and organization administration are separate roles. The platform admin runs the control plane and holds no data capabilities. An org admin runs one organization, and nobody can change their own role. The deployment can never be left without a platform admin, and any recovery that crosses into an org is explicit and recorded in that org's audit trail.
{ #roles-and-capabilities-platform-admins }

The sandbox role lets a visitor see how an admin surface looks without being able to change anything. It shows read-only views of normally restricted pages and data, and it can display a control the role does not hold as an inert, visibly disabled one. It is meant for demos and evaluation.
{ #roles-and-capabilities-sandbox-role }

A join is allowed only where a relationship has been registered and approved. When the guard refuses a join, it names the valid paths between the two tables, computed in one place so the refusal, the API and AI clients all agree. A role with the ignore-relationships capability can join tables that have no registered relationship.
{ #roles-and-capabilities-join-guard }

### Row-level security, column visibility and masking

Access is enforced twice. Schema visibility hides tables and columns a role may not see, so they never appear in the schema, the query builder or the admin API's listings. Then the SQL layer filters rows and strips columns from every query before it runs, on every surface. No code path returns rows without a role bound to them. A request acts only as roles its caller holds: naming one it does not hold is refused, recorded as a high-severity security event and, for a token-based client, suspends that token until an administrator lifts it. An AI client over MCP is held to the roles it was given.
{ #row-security-and-masking-two-layers }

Row filters are written as SQL predicates and attached to a table, a whole domain or a tag. They are checked when saved, so a bad rule fails at once instead of at the first query. Predicates can use attributes of the signed-in user, taken from the identity provider or set locally, constants the role carries, and the region of the node answering; those values take the type of the column they are compared with. A role constant can be a reference to an environment variable or a secret, resolved when a query uses it.
{ #row-security-and-masking-row-rules }

A column can be masked per role. The options are a regular-expression replace on text, a constant, a truncated date, or a consistent fake value, and the same real value always shows the same fake. The raw value never leaves the database. Masks respect column types, only touch the selected output, and leave filters and joins working on the real value. A masked column cannot be used to filter results. A column carrying a sensitive tag, such as the built-in pii tag, has its masks, fakes and grants changed only by a holder of the sensitive-data right, in every environment including production.
{ #row-security-and-masking-masking }

The metadata about the model is governed like any other data. Core facts about tables and columns are open, while the governance columns, such as who may see or unmask a column, need a dedicated capability. Admins see every column.
{ #row-security-and-masking-metadata-visibility }

### Approvals and query limits

For rules too complex to write as row filters, Provisa calls out to an approval hook before a query runs. The hook can be switched on for a table, a source or the whole deployment, and it speaks over a webhook, gRPC or a Unix socket. A circuit breaker protects queries when the hook is unhealthy, and the gRPC channel is reused across calls.
{ #approvals-and-limits-approval-hook }

Each role has its own request-rate limit, kept in Redis so any number of stateless containers share one count, along with caps on concurrent subscriptions and Flight streams. A stream over its cap waits for a free slot. Natural-language queries have a separate limit because they cost LLM calls.
{ #approvals-and-limits-rate-limits }

Roles carry ceilings on how long a query may run and how many rows it may return. Roles without the right to full results get a sample, and when a read is cut short the response says so. A role, or the whole organization, can also cap how much one statement may ask for: its score counts the relations, joins, columns and nested queries, with a read from a remote API counting ten. A statement over the cap is refused before it runs, on every interface. Each organization tier also has hard ceilings on query cost, and a query over the ceiling is refused with a message naming the tier it would need.
{ #approvals-and-limits-query-limits }

Creating a relationship, view, table, source or webhook goes through an approval. The approver must hold the matching right, must not be the requester, and for a relationship must have reach over one of the two domains it touches. When a registration change affects an entry, that entry is flagged for review.
{ #approvals-and-limits-creation-approvals }

### Lineage and provenance

Provisa traces any column back to its sources. From one SQL statement, including commands composed inline, it builds the column-level lineage, and it merges all of them into a single graph across the estate. The graph is drawn with one box per relation and its columns as rows, arrives collapsed when it is large, and is read through a role picked on the lineage form. Every refresh of a materialized view also records its own lineage: the source columns and transform behind each output column, the versions of the definition and of the inputs it read, and the trace of the refresh. Those records are queryable in the ops domain as mv_refresh_lineage. On Trino they are kept in the telemetry catalog's Iceberg tables, and on DuckDB Provisa lands its own traces as Parquet files.
{ #lineage-and-provenance-column-lineage }

A table can record row-level changes into an append-only delta ledger, and a materialized view can be declared bitemporal: each refresh appends a version and never rewrites one, on any store. A plain read returns the current state. A request can read as of a time, measured on the source's own change time where the view declares one and on Provisa's load time where it does not. It can also read as recorded at a time, which reads the view as Provisa had recorded it then, so a correction recorded later does not change a replay of the past. The audit record keeps both times, so a report can be reproduced exactly.
{ #lineage-and-provenance-point-in-time }

Because every change is an event and every derived dataset is a view over those events, the platform describes itself. Quality scorecards, history and operational facts are just more views over streams the system already emits. None of them needs a subsystem of its own.
{ #lineage-and-provenance-self-describing }

### Audit

Every query is recorded in its organization's audit log, written at the single governed pipeline so no surface can skip it. The record names the user and every role that acted, and holds a hash of the query, the tables touched, the source, status, duration, route and row count, and what was enforced on the statement. It also records the version of the model that answered, the sources read and the age of their data, the region that answered, and the as-of and as-recorded times of a time-travel read. The query text is kept encrypted under the organization's key, or the deployment's where the organization has set none, and is decrypted only on authorized admin reads.
{ #audit-query-log }

The audit log is append-only, and the database itself blocks updates and deletes. Each organization's log is a table in its own schema, in the record store it names for each region it selects. Indexes by tenant and time and by user and time make compliance reports fast to run. Nobody, including an admin, can edit the history. Before anything Provisa records is written, whether a span, a log line, an audit row or an error message to a client, it passes the organization's redaction rules, and every secret Provisa holds or the model references is redacted without a rule naming it.
{ #audit-append-only }

### Public data publishing

An organization can publish data to people who are not signed in. A request with no login is routed to its organization by subdomain, and it can see only what has been published.
{ #public-data-publishing-anonymous-access }

Publishing is a governance grant. Every organization has a built-in public role that starts with no visibility at all, and publishing an asset means granting that role visibility on it. The same row and column rules apply as for any other role.
{ #public-data-publishing-public-role }

Anything marked public is served to every role in the organization, whatever domain the role is in. A public table, relationship or metric does not need a separate grant to each domain.
{ #public-data-publishing-all-domains }

Public endpoints face the internet with no login, so they get the tightest rate and query-cost limits. High-volume public publishing needs a premium public tier.
{ #public-data-publishing-traffic-caps }

### Encryption and secrets

Sensitive payloads are protected with envelope encryption. Each payload gets its own data key, wrapped by an organization master key. This covers stored API keys and security rules, hot-table row data in Redis and the text of audit entries. Where no OS keychain is available, the master key falls back to a local file so the admin console can still generate a key.
{ #encryption-and-secrets-envelope }

The key service is pluggable. AWS KMS, HashiCorp Vault Transit and Azure Key Vault ship as providers, and an enterprise can register its own in-house KMS or HSM without touching core code. Providers are configured from the admin console, which lists each one with its settings.
{ #encryption-and-secrets-providers }

Bulk results written to S3 or Iceberg can be encrypted with a key only the client holds, and the JDBC driver, the Python client and GraphQL clients decrypt on their side, so the server never sees the clear text. The key can be a customer-managed key in the customer's own cloud account. A high-security mode turns off the wire-protocol listener.
{ #encryption-and-secrets-client-side }

An organization sets and changes its own encryption key and can never read it back. The deployment's own secrets follow the same rule: set, change, never read.
{ #encryption-and-secrets-org-keys }

Config holds references to credentials, never the credentials themselves. A reference such as an environment variable or a secret name is resolved at the moment of use. An org admin creates a secret by name and value, the value never comes back out, and a secret can belong to one developer. A vendor API key can be held as a reference to the secrets service.
{ #encryption-and-secrets-secrets }

## Query it any way

### GraphQL

Each role gets a GraphQL schema generated from the model, showing only what that role may see. Filtering, ordering and pagination follow the Hasura convention, and ordering can reach into related objects. Nested relationships take the same arguments as a root query, relationship fields use the configured naming convention, and date and time types are typed precisely. GraphQL is the canonical API from which gRPC, JSON:API and OpenAPI are derived.
{ #graphql-schema }

Operations can use variables with defaults, and limit and offset travel as bound parameters, never pasted into the SQL.
{ #graphql-variables }

Provisa supports Apollo automatic persisted queries. A client can send the hash of a query it has run before and skip sending the text. The cache lives in Redis with a configurable lifetime. A hash still passes the same rights and governance checks as the original query.
{ #graphql-persisted-queries }

### SQL over HTTP

Send PostgreSQL-compatible SQL to a REST endpoint and get governed results back. The SQL uses the model's names for tables and columns, and goes through the same governance as every other surface. The role comes from the credentials, never from the request body. A test endpoint offers the same guards for trying queries.
{ #sql-over-http-endpoint }

A compile-only route returns the SQL Provisa would run, with row filters and masks applied, along with the routing decision and parameters, without executing anything. It helps when checking what a role would actually be allowed to see.
{ #sql-over-http-compile }

Semantic SQL is the one dialect used throughout. It has no array, struct or map type, and nested data comes back as JSON on every engine. Objects are defined in the model, so CREATE, ALTER and DROP are refused on every surface. TRUNCATE is a data write, and the write right admits it like any other.
{ #sql-over-http-semantic-sql }

### Cypher and graph analytics

Send Cypher to an HTTP endpoint and get rows back, with named parameters. Provisa derives labels and relationship types from the model, so there is no graph to load. Cypher can join across sources in one query. Domain boundaries are enforced when the query is parsed, and a graph-schema endpoint lists the labels and relationship types a role can use.
{ #cypher-and-graph-analytics-endpoint }

A large part of Cypher is supported, including optional matches, subqueries, comprehensions, map projections, CASE, UNWIND and label alternation. Each construct is translated into semantic SQL, so the same governance applies as for SQL. A relationship is a join between tables. One that passes through a junction table has that table's other columns as its properties.
{ #cypher-and-graph-analytics-translation }

Path queries cover shortest paths and variable-length patterns, which compile to recursive queries with a maximum number of hops. A shortest path is the shortest the data holds for each pair of ends. A path variable returns its nodes and edges, and length(p) gives the hop count.
{ #cypher-and-graph-analytics-paths }

Returning a node, a relationship or a path produces a graph object with stable ids and properties, so a graph tool can draw it directly. Returning a whole domain gives every node it holds. Scalar columns stay plain values.
{ #cypher-and-graph-analytics-graph-results }

CREATE, SET, MERGE and DELETE on rows of the model write to the source through the same write pipeline as SQL, so access rules, row filters and write permissions all apply. A relationship stored in a junction table can be created, changed and deleted too. Anything the model does not have, such as a new label, an extra property or a relationship of your own, is kept in your graph session. Only you see it there, beside the model's data in the same query, and you can save the session as a Cypher script and run it again later. The result reports what was created, set and deleted.
{ #cypher-and-graph-analytics-writes }

Centrality and community algorithms, PageRank, betweenness, Louvain and Leiden among them, are called from Cypher under their Neo4j Graph Data Science names, over a named graph projected from the model or from your own queries. The graph holds only what your role may read and lasts as long as your graph session. The Graph Explorer shows each node's degree and centrality and the statistics of the graph on screen.
{ #cypher-and-graph-analytics-analytics }

### SPARQL

SPARQL is a graph language beside Cypher, written in the same query editor and sent by standard RDF clients to a SPARQL 1.1 endpoint. A table is a class and its rows are its subjects, a column linked to a term is a predicate, and a relationship is an edge, so there is no triple store to load. Each query becomes one SQL statement, governed and routed like any other. Property paths stop at a depth limit the operator sets, and a result cut there says so.
{ #sparql-query }

SPARQL Update changes the ontology and the data through the same governed writes as every other surface, under the same rights. It never writes raw triples.
{ #sparql-update }

### Natural-language query

Ask a question in plain language and Provisa starts an asynchronous job. It generates the answer as SQL, GraphQL, Cypher, gRPC, JSON:API and OpenAPI requests in parallel, runs each one, and returns the results side by side. Seeing the same answer in every language makes it easy to check and reuse.
{ #natural-language-query-jobs }

The model is shown only the schema the asking role may see. A generated query runs with that role's rights like any other query, and it can be saved.
{ #natural-language-query-role-scope }

You choose what an answer's queries may use. **API**, the default, is what the API languages can express along approved relationships: one chain turns the question into GraphQL, then SQL, then Cypher, and nothing is added on top. **SQL / Cypher** is all of SQL and Cypher, still along approved relationships. **SQL / Cypher, any join** may also join tables that no approved relationship connects, and is offered only to a role that may bypass them. When a choice cannot answer a question, the answer says why and names the next choice that can.
{ #natural-language-query-strict-mode }

### REST, JSON:API and OpenAPI

Every registered table gets a plain REST endpoint and a JSON:API endpoint with no setup. Query-string parameters map to filters, ordering and paging. JSON:API uses the physical column and relationship names throughout, and its total count is computed by pushing a COUNT down to the source.
{ #rest-and-jsonapi-endpoints }

An OpenAPI specification is generated from the model, with typed parameters for each table. Registered commands appear as POST paths, and an operation can be marked as a query or a mutation. Tools that read OpenAPI can use the API directly.
{ #rest-and-jsonapi-openapi }

A grouped or aggregated result can carry the rows behind each group. A parameter on REST and JSON:API selects which columns of those rows to include, with dot-paths that reach through any number of relationships.
{ #rest-and-jsonapi-group-by-nodes }

A semantic URI for a piece of data can be resolved through REST, and by an MCP tool, to the governed value, optionally as of an earlier time.
{ #rest-and-jsonapi-resolve }

### gRPC with a per-role proto

Provisa generates a gRPC service from the model, and the proto each role downloads shows only that role's tables and columns. The role is selected by a metadata key on every call. Column types map to protobuf scalar types, and field numbers stay stable.
{ #grpc-per-role-proto }

Clients that cannot speak gRPC can use an HTTP endpoint that accepts JSON shaped like the gRPC request, turns it into a governed query and returns JSON.
{ #grpc-http-proxy }

Queries stream their rows lazily, a batch at a time, so a large scan does not have to fit in memory. Point lookups take a direct route to the source. The streaming path has been tuned against Flight SQL for large reads.
{ #grpc-streaming }

### PostgreSQL wire protocol

Provisa can speak the PostgreSQL wire protocol, so BI tools and anything with a Postgres driver connect without special support. The listener is off until a port is set. It authenticates through the same auth provider as every other surface, supports TLS, and reports a Postgres-compatible version string. It accepts SQL only, never GraphQL or Cypher.
{ #postgres-wire-protocol-server }

Tools such as DBeaver browse through the usual catalog queries, and Provisa answers these from the model, showing only what the connected role may see. Primary keys, unique constraints and composite foreign keys are reconstructed, so tools can draw the schema and suggest joins.
{ #postgres-wire-protocol-catalog }

The simple and extended query protocols both work, including multiple statements, positional parameters, binary parameters, cursors and COPY. Session commands such as BEGIN and SET are accepted without effect. Writes to existing tables go through the single write admission, and definitions are not accepted over the wire.
{ #postgres-wire-protocol-queries }

Provisa ships client libraries for the places where a standard driver is not enough. The JDBC driver lists the tables and views a role can see and moves results as Arrow over Flight. The Python client offers DB-API, pandas and SQLAlchemy, and one call, query, reads a governed SQL, GraphQL or Cypher statement into a pandas DataFrame, the same on a desktop and in the browser. Either way, the server decides the role.
{ #postgres-wire-protocol-client-drivers }

### Arrow Flight

Provisa runs an Arrow Flight server for high-throughput consumers. Every governance rule applies. Most results stream batch by batch, so a large one does not have to fit in the server's memory. A few, such as a GraphQL query answered straight from one source, are read whole first. Engines that cannot produce Arrow natively are adapted by a generic row-to-Arrow converter.
{ #arrow-flight-server }

The same server speaks Arrow Flight SQL, so a standard Flight SQL client such as the ADBC Flight SQL driver connects without a Provisa-specific client. It serves statements, prepared statements with bound parameters, updates, bulk ingest into the model's tables, catalog metadata (catalogs, schemas, tables, table types and keys), transactions (acknowledged, holding nothing) and sessions, whose current schema a client sets and whose temporary tables an ingest may create. Each statement runs as the caller's role through the same governed SQL pipeline as every other transport, and the catalog lists what pgwire lists to that role. Results against the ADBC driver validation suite are on the Arrow Flight SQL conformance page.
{ #arrow-flight-sql }

When Trino is the engine, its query results reach Provisa through a Flight SQL proxy. If the proxy can't be reached, Provisa retries for a limited time and then the request fails. It does not fall back to another route.
{ #arrow-flight-trino-route }

ADBC clients connect to the Flight server, on a default port that can be changed. This gives Python and other ADBC users columnar results without converting from rows.
{ #arrow-flight-adbc }

Provisa also serves the DuckDB Airport protocol, so DuckDB can attach to it as if it were a catalog. Each role sees only its own registered columns, and writes are held in a transaction until commit.
{ #arrow-flight-airport }

### Neo4j compatibility

Provisa answers on the Bolt protocol, so Neo4j Browser, Bloom and the Neo4j drivers can connect and run Cypher. The user is the principal and each of their roles appears as a database, and the active role's domain access is always respected. Relationships get stable integer ids.
{ #neo4j-compatibility-bolt }

A graph visible in Provisa can be exported to a real Neo4j instance. Nodes and relationships are merged by a stable id, in batches, and the call reports how many were imported and which statements failed. Connection and auth failures come back as distinct errors.
{ #neo4j-compatibility-export }

### MCP server for AI clients

Provisa exposes a Model Context Protocol server, so AI clients such as Claude Desktop can discover the catalog and run governed queries. An AI client can also propose a new source or table for a human to approve, but never creates one itself. An optional tool exposes an external decision-evaluation service when its key is configured, and AI clients can run Cypher under the caller's role.
{ #mcp-server-tools }

The desktop build turns on a local MCP server, bound to loopback. The Explore page gives a copy-ready Claude Desktop configuration with a connect URL that is aware of proxies, and the bundled bridge needs no Node install. The local connector speaks plain HTTP, with optional TLS for public deployments. Each agent you define has its own address on the same server, which gives a client that agent's instructions, skills and domains.
{ #mcp-server-connect }

Remote bearer tokens map to Provisa roles. Every tool call is scoped to the capabilities of the identity behind it, so an AI client can never do more than that person could. A remote client names only roles its token's holder holds, and a local client only the roles the operator pinned for it; any other role is refused. A client can ask which role it acts as and what that role is for, but never sees the rules that narrowed its results.
{ #mcp-server-identity }

AI clients can describe, correlate, regress, compare and forecast over any SQL the caller's role may run. Each tool runs the SQL through the same governed pipeline as run_sql, so row rules, masks and redaction apply, and returns only results with their method and n. The rows behind an analysis never enter the model's context, which is data minimization by default. Counts, means and group comparisons are computed by the engine over every row; a fitted model reads up to a set number of rows and says when the result held more.
{ #mcp-server-stats }

### Vector and semantic search

Embedding models are declared in a registry with their provider and dimensions. OpenAI-compatible APIs, Ollama and local HuggingFace models are supported. The embed function in SQL returns the embedding of a text from any registered model, and API keys can be secret references.
{ #vector-search-models }

A column can be declared as an embedding. A virtual embedding column can be generated from a query and refreshed on a schedule, re-embedding only the rows that changed. Once generated, its model is locked so vectors from different models are never mixed.
{ #vector-search-columns }

Use cosine_similarity in SQL, and in Cypher, which compiles to it. A search can pass a text string, which Provisa embeds at query time. When a source has its own vector support, Provisa detects it and uses it. A Qdrant collection is offered as search tables, and a statement that reads only one Qdrant source is lowered to Qdrant's own API, with its governance applied first.
{ #vector-search-queries }

Embedding columns obey the same governance as other columns: row filters, domain rules and sensitivity tags. A vector cannot be partially masked, so masks do not apply to it. Where a replica serves the table, it has a vector index built with each replica build and swapped in with it, so the index is as fresh as the replica.
{ #vector-search-governance-and-replicas }

## Run it fast and fresh

### Federation and routing

Every query takes one of a few routes, and Provisa picks it for you. A query that touches a single source goes straight to it over its native driver. A query that joins across sources goes to the federation engine. A source the engine cannot reach directly is read through a replica. When the default is wrong for a particular table or view, a steward can override the route. A write goes to the source that owns the table, through its own driver wherever it has one.
{ #federation-and-routing-routes }

You choose the engine that runs cross-source joins. Trino, DuckDB, MotherDuck, PostgreSQL, ClickHouse, the cloud warehouses and a generic SQLAlchemy engine all sit behind one contract, and you pick one in the admin console. MotherDuck is the production counterpart of the embedded DuckDB engine: the same DuckDB SQL runs there, with the organization's replicas kept in its own MotherDuck account. Each engine declares what it can do, and the planner reads those declarations when it decides what to push down and what to pull back. A source an engine reaches through a connector is queried live. Anything else lands in the engine's own store first. Pick any engine and the same model gives the same answer, because governance runs the same way on all of them.
{ #federation-and-routing-engines }

Provisa compiles every request to one canonical PostgreSQL-style statement, then translates it into the dialect of wherever it will run: the source database, or the engine. The dialect follows from the source type recorded when the table was registered, so you never write dialect-specific SQL. The compiler does the translating, and the protocol you connected with has no say, so pgwire, Flight, GraphQL and the rest produce the same SQL for the same question. Joins across sources get their column types coerced to match automatically.
{ #federation-and-routing-transpilation }

Compilation happens in two stages. The first turns your request into plain SQL against the semantic model. The second rewrites that SQL under the caller's role, applying row filters, masking and column visibility, whatever shape the SQL takes: subqueries, CTEs, joins, star expansion. Because the second stage only needs SQL and a role, every client path gets the same governance.
{ #federation-and-routing-governed-pipeline }

### Replicas and freshness

Small lookup tables that many queries join against can be held hot in Redis and injected into queries as an inline set of rows, so the join never leaves memory. A table becomes hot automatically when it is the target of a many-to-one relationship or its row count is under a threshold, and you can opt any table out or force it in. Size limits keep a hot table from growing without bound, and governance still applies to the cached rows.
{ #replicas-and-freshness-hot-tables }

A replica is a copy of a source table that Provisa keeps in a store the engine can read quickly. Sources the engine can attach live are read live. Sources it can't reach are replicated, and so is any table you ask to have replicated for speed. What the engine can reach decides this; there's no setting to tune. Replicas land at boot as empty tables and fill when first needed. A table can also opt in to replicating only the rows a query asks for by primary key. If a replica can't be built, the read is refused with a message naming the table and the cause. It is never answered from nothing.
{ #replicas-and-freshness-warm-placement }

A landed replica carries the shape of the model it came from. Column names, types, primary keys, descriptions and steward tags travel with it, and the landing step reconciles an existing table instead of blindly recreating it. Incoming rows are matched to target columns by name, and bulk-load paths are used wherever the target store has them. Once a replica lands it is indexed on its primary key, enforced as a key, and on the columns its declared relationships join on, so joins in a relational store read an index. The indexes are built after the landing, so the replica is readable at once. An index that fails is recorded by name and tried again at the next landing, and rows that repeat a declared key are reported as such.
{ #replicas-and-freshness-landed-shape }

Freshness is judged in one place for every replica and view. You choose per table whether staleness is bounded by a time-to-live, by a probe that checks whether the upstream changed, or by both. A time-to-live of -1 means the table lands once and never expires; after that Provisa never contacts its source again, and the UI shows when it landed. A probe can be a query, a version token, or a marker file that a producer writes when new data is ready. A Kafka or WebSocket source's tables apply its changes as they arrive, a table captured by Debezium applies each change event from its topic after its first build, and a PostgreSQL, MongoDB or Cosmos DB table that opts into its database's own change stream is rebuilt on each burst of changes. For databases that cannot absorb heavy reads, a steward can mark a source load-sensitive, so queries never read it and only its scheduled refreshes, on a cadence or a change probe and, where it names one, only in its off-peak window, do. A materialized view can keep the same off-peak window. The table's detail page shows the resulting policy in plain words.
{ #replicas-and-freshness-freshness-gate }

A materialized view stores the result of a view so queries that match it read the stored rows. You never name the view: you query the same schema and Provisa rewrites to the stored result, including when only part of a join pattern matches. A write to a source table marks affected views stale, and stale views are not used. Row security applies after the rewrite, so a stored result never widens what a role can see. Views are hidden from the schema by default and a steward can expose one. A view can be published only when the relationships it depends on are approved, and in a fleet the refresh of any one view is coordinated so two instances do not rebuild it at once.
{ #replicas-and-freshness-materialized-views }

Some sources, such as files, SharePoint and Splunk, are reached through a bundled connector that Provisa fetches on demand and runs for you, then replicates into the engine's store. To keep the answer to a query as a table, run CREATE TABLE sales.summary AS SELECT over SQL over HTTP, pgwire or Flight SQL. The query may join any number of sources. Provisa creates the table in the sales domain's source, fills it and registers it, so it can be queried at once. It holds only what the person who ran it may read, and takes the right to register a table there and the right to write. The source must be PostgreSQL, CockroachDB, YugabyteDB, Greenplum, MySQL, MariaDB, TiDB or SQL Server. If a step fails, no table and no registration is left.
{ #replicas-and-freshness-moving-data }

### Response caching

Provisa can serve a repeated request from a stored result, but only when the request asks for it. A GraphQL query opts in with a directive, a Cypher query with a comment line, and a gRPC call with request metadata. Without it, the request neither reads nor writes the cache. Every response says whether it was a hit or a miss. A hit is a real route in the planner, so a cached answer skips execution entirely. The store is Redis when configured and an embedded fallback otherwise.
{ #response-caching-store-and-opt-in }

How long a result lives is set at the most specific level that has an opinion: the table, then the source, then the deployment. A table can also set a different tolerance per role, so a trader sees live data while an analyst accepts a few minutes of staleness. Any mutation to a table drops the cached results that read it.
{ #response-caching-ttl-and-staleness }

A cache hit can never show one person another person's data. The key is built from the governed, normalized form of the query together with the caller's role and the row-security values that apply, so two callers share an entry only when they would see identical rows. In multi-organization deployments the key is also partitioned by organization.
{ #response-caching-isolation }

### Large results

Results come back in the shape the consumer needs. JSON keeps the nested structure of the query, and newline-delimited JSON streams one object per line. Tabular exports come as a single flattened table or as normalized tables with their foreign keys, in Parquet or CSV. The query itself is normalized, so nothing reshapes a serialized response afterward.
{ #large-results-formats }

When a result is too big to send inline, Provisa can write it to object storage and return a presigned link that expires. The caller sets the format and the size threshold with request headers, and the operator sets the defaults. Parquet and ORC are written by the engine straight to the store, so the data never passes through Provisa. Other formats are produced by Provisa and uploaded. The decision is made automatically where the query runs, so no protocol has to implement it. Files are readable only by the user who asked for them and are cleaned up after the link expires. Without a cloud bucket, results can be served from local disk with the same scoping and expiry.
{ #large-results-redirect }

Protocols that stream, such as pgwire, Flight SQL and gRPC, receive rows as the engine produces them instead of waiting for the full set. Direct reads use a server-side cursor or an Arrow reader, and each engine's runtime streams in batches. A million-row scan therefore starts returning almost at once and holds only a batch in memory. A GraphQL answer over HTTP streams at any size too. Its lists pass through Redis, so Provisa's memory stays flat. A cached answer streams from there.
{ #large-results-streaming }

### Performance and scale

Federated joins run well when the engine has statistics, so Provisa analyzes registered tables when you add a source and again on demand, and after each replica load. When a query still needs help, you can attach engine session properties to a table, a view or a source, or put a hint in the query text to broadcast a table or pick a join strategy. A constant filter on one side of a join is also carried to the other side, so each source scans less.
{ #performance-and-scale-optimizer-hints }

Compiling and governing a query is cached so repeated shapes skip the work. Raw SQL surfaces key the cache on the statement with its literals blanked, and governance outcomes are cached per organization for a short time. The registry of sources is cached too. All of these caches are keyed to the current model, so a change to the model is never answered from a stale entry.
{ #performance-and-scale-compile-caches }

One slow query does not block the others. Asynchronous queries run on their own connections, and each source can cap its concurrent live reads so an operational database is not overwhelmed. For PostgreSQL sources, connection pooling through PgBouncer is available as an opt-in.
{ #performance-and-scale-concurrency }

On Trino, work that exceeds memory is retried rather than failed, using fault-tolerant execution. Resource groups give each tenant its own CPU and memory ceiling and concurrency limit, and keep interactive queries apart from batch refresh work so one cannot starve the other.
{ #performance-and-scale-engine-resources }

### High availability and multi-worker serving

Recovery works in two tiers. Reads that hit a transient error are retried with backoff for a bounded time. A watcher restarts failed components within a few minutes. Writes are never retried automatically, so a retry cannot double-apply a change. Machine and cluster failures stay with the operator's own platform. On the hosted platform, recovery times are published and measured in minutes, for the control plane, the admin database and the engine alike. A failover ends queries that were running at the time.
{ #high-availability-recovery }

One instance can run several worker processes that share the same ports, so every protocol uses all the cores of a machine. Each worker holds its own connections and event loop, and the embedded DuckDB store is arranged so workers never fight over its file. A change to the model or to governance made in any worker reaches every worker and every instance within the propagation interval. A deployment can also split roles. Query nodes serve requests and nothing else, while coordinators run replica builds, view refreshes and scheduled jobs.
{ #high-availability-multi-worker }

Provisa is stateless in front of its control-plane database, so you can run any number of instances behind a load balancer. Secondary nodes read their configuration from the shared database, and only the primary writes it, with concurrent config loads serialized so they cannot collide. Trino scales out by adding stateless workers behind a single coordinator, and coordination of view refreshes is shared across instances.
{ #high-availability-fleet }

## Live data

### Subscriptions and live queries

A client can subscribe to a table over server-sent events and receive each insert, update and delete as a JSON event. For PostgreSQL sources, Provisa installs triggers at startup and listens for notifications, so changes arrive without polling. Mutations made through Provisa notify as well. A subscription can select columns from related tables, and a trigger that cannot be installed is reported rather than silently skipped.
{ #subscriptions-and-live-queries-postgres-notify }

How changes are detected depends on the source. Databases with change capture use it: PostgreSQL through notifications, other relational databases through Debezium. Sources without it are polled by a single live-query engine that runs through the federation engine. You can set the delivery mode per table in the admin console, and the choice follows from the source type and whether the table has a watermark. Push-fed tables repeat their events. Tables with a watermark append new rows as they appear. Tables without one are compared as a whole, using a hash that ignores row order, and only real changes are sent.
{ #subscriptions-and-live-queries-delivery-modes }

A watermark column is a monotonically increasing value, such as an update timestamp, that tells Provisa which rows are new. Subscriptions need one. If the source has none, you can build one in a view, never at the source. Subscriptions deliver inserts and updates. Hard deletes are not delivered.
{ #subscriptions-and-live-queries-watermarks }

The same live query can feed a Kafka topic instead of a browser. A request header redirects a subscription's events to a Kafka topic, and a table's live output publishes its new rows there, governed as the role it names. The Kafka output and the event stream are two outputs of one mechanism.
{ #subscriptions-and-live-queries-sinks }

### Change events and streams

A Kafka cluster registers as a source, and each topic becomes a table you can query. Schemas come from a Schema Registry when there is one, or you declare them by hand. A default time window keeps an unbounded topic from being scanned end to end, and a discriminator filter lets one topic with several message types appear as several tables.
{ #change-events-and-streams-kafka-topics }

Provisa can announce that a dataset changed. Each mutation emits a small event naming the table, with no row detail, to a Kafka topic you configure, and an external ETL job can send the same signal with a trivial mutation. A table can also publish its new rows to Kafka as JSON, one message per row, through a live output governed as a role; it is opt-in and can be added or removed at any time.
{ #change-events-and-streams-sinks-and-events }

Not every feed lives in a database. An ingest source is an HTTP endpoint that accepts JSON from collectors and webhooks. The steward declares the columns and where to find each in the payload. A WebSocket source connects out, reconnects on its own, and turns messages into rows. An RSS or Atom source polls a feed. All three become governed tables that can be queried and subscribed to like any other.
{ #change-events-and-streams-push-sources }

Change data capture lets a replica follow its source row by row. Debezium topics, including Avro-encoded ones, are read as rows; MongoDB change streams give near-real-time freshness; Kafka and WebSocket sources land through the same path. A source table has at most one watermark column, chosen from its existing columns, and it must only move forward. Content hashing suppresses no-op updates so downstream consumers are not woken for nothing.
{ #change-events-and-streams-cdc-and-watermarks }

A derived table is a view written in SQL that Provisa keeps current as its inputs change. Lineage comes from the SQL, so you do not wire up a pipeline. When an input changes, the dependent tables recompute, optionally only from the changed rows, and a failed run can be replayed. An optional processor step can validate, enrich or halt on bad data before it lands. Work is claimed so that exactly one worker handles each unit, and a crashed worker's claim is picked up by another. Preserved snapshots seal a table's state at a point in time.
{ #change-events-and-streams-derived-tables }

A derived table can be tied to a calendar instead of a fixed interval. Calendars are named and versioned, declared in the admin console, and support recurrence rules like those in a calendar app. A table that follows a calendar cuts a window at each boundary, such as end of day or end of quarter, and the window can be recomputed later by its address.
{ #change-events-and-streams-calendars }

## Workspace

### Admin console

The console is where you run Provisa: register sources and tables, define relationships, set security, review creation requests and read reports. What a person sees depends on the roles they hold. Destructive actions ask for confirmation and say what will happen, and the test tools show the effect of row filters, hidden columns and schema scope as the role would see them. When the deployment stops answering, the whole application says so in one place, and a query waiting for a stopped engine to start tells you that. A user without the right to create something can file a request that an administrator approves or rejects with a reason. The Admin Dashboard opens with what needs fixing, then shows whether each component is up, how large the model is, and how queries, cache hits and response times compare with the period before.
{ #admin-console-surface }

Platform settings are edited in the console and persisted to the control plane. You can download and upload the configuration, or turn on live export that shows exactly what has changed since startup. AI model endpoints, including any provider reachable through an OpenAI-compatible or custom API, are assigned here for chat and embedding.
{ #admin-console-settings }

Everything the console does goes through an admin GraphQL API at its own endpoint, with an interactive GraphiQL page. Scripts and CI pipelines can call it directly.
{ #admin-console-api }

The interface follows one design language. Forms share a layout in which a field is as wide as what it holds. Each item opens in a detail panel with its name and actions pinned at the top and its sections in tabs. Creating an object asks only for what it needs, and editing happens on the page rather than in a modal. Light and dark themes are supported, and every tooltip looks the same.
{ #admin-console-design }

Deleting from a detail panel works like saving. After you confirm, the delete control shows a spinner, every field and action in the panel is disabled, and the item's row in the list is marked as being deleted so nothing else offers it. When the delete finishes, the panel closes and the list no longer shows the item. A delete that fails unlocks the panel and says why, where a refused save would. A glossary term's Delete behaves the same way.
{ #admin-console-delete }

### Explorers

The Graph Explorer draws a Cypher result as a graph. Statistics for what is on the canvas and each node's degree are computed in the browser, with no extra query. You can color and group nodes by any property, collapse a group into a single node, and size nodes by a number. These are view changes only, and the underlying data is untouched.
{ #explorers-graph }

Queries worth keeping can be saved as favorites in the Graph Explorer. A favorite has a label you can rename, loads into the editor on click, and can be run or deleted in place.
{ #explorers-favorites }

Each way to query Provisa has a page in the browser. The gRPC explorer runs calls against the per-role service, the JSON:API explorer composes requests, and the OpenAPI page serves Swagger UI against a spec generated for your role. GraphiQL includes a view of the compiled, governed SQL. The explorers sit outside the form and detail-panel conventions of the rest of the console. On the SQL page, a Canvas shows the statement as tables and joins. Select two or more tables and ask how they connect, and it lists the routes between them in plain words for you to preview and add.
{ #explorers-query-pages }

Results from the SQL explorer, reports, and table or view previews share one grid. It sorts, filters per column, and groups by several levels. Previews are paged on the server, so the governed viewer reads only the page you are looking at. Timestamps are shown the way a person reads them, the page size is yours to choose, and a filter that matches nothing leaves the grid in place with a clear-filters button. Export to Excel or CSV covers the whole relation under your current filter and sort, and the workbook has a second sheet recording how it was produced.
{ #explorers-results-grid }

Explore's Python and Notebook tabs run Python in your browser over the data your role is served. The Python tab runs a script, each run starting fresh, that reads a statement into a pandas DataFrame as you, with your current role, org and environment, and shows what it prints, its tables and its matplotlib figures. It holds several scripts as tabs, each with its own code and last output, kept in your browser across reloads. The Notebook tab is a Jupyter notebook (cells, and %%sql, %%graphql and %%cypher magics) that reads as you the same way. Both stay as you left them while you visit other pages, open to 95% of the window, and Polly can write code into either, unrun, for you to press Run. Python and its packages (pandas, pyarrow, scikit-learn, matplotlib, networkx) are served by Provisa itself, so it works with no internet access. They come with every install; an install missing them says so.
{ #explorers-data-science }

### Chat assistant

Polly, the chat assistant, lives in a panel docked beside whatever page you are on, and she knows which page that is without being told. The panel suggests questions when it opens empty, accepts voice input through the browser, and checks that a model is configured before it opens. Messages can be copied, the conversation can be cleared, and while she works the panel shows each tool call as a badge with a spinner. You can also ask her from where you are working. Select SQL in the editor and she answers in a box beneath it, and she changes your text only when you choose to replace or insert. A question can be retried, or edited and sent again.
{ #chat-assistant-panel }

When Polly needs a decision from you, she shows a choice widget in the panel: yes or no, one of several, or several of many, with a free-text option for anything else. Questions and answers are recorded in the transcript. Some tools pause the model mid-turn so the browser can act, for example to open a page or refresh a view.
{ #chat-assistant-choices }

The assistant runs on the model your organization configures, whether that is Anthropic, Ollama, OpenRouter, or any endpoint that speaks an OpenAI-compatible API. Tool calling works across vendors. With Anthropic, answers stream token by token and hosted web search and fetch are available.
{ #chat-assistant-models }

Polly can do the work as well as describe it. She can search for data sources, register a source or table, create data products, metrics and glossary terms, and build a query and open it in the right explorer with the query filled in. Everything she does runs with the signed-in person's own roles and capabilities, so she can never do more than you could. Admin pages refresh on their own after she changes something. A row rule or a mask applies to every read she makes after it changes. Rows she already showed you earlier in a conversation, while you were allowed to read them, stay in that conversation, and a later turn can quote them or act on them. To apply a tightened rule to everything, start a new conversation. A query in one of her answers opens in its own editor, or goes in at the cursor of the editor you have open. Under an answer she offers next steps, such as charting the rows or saving the query as a view.
{ #chat-assistant-actions }

### Product tour and named demos

A new user is offered a short core tour: welcome, Polly, registering a source and a table, and running a query. Every step has a Deep Dives button that jumps to a menu of topic tours. Each step waits until the page it points at is loaded and ready, and the tour is never offered over a sign-in or registration form.
{ #product-tour-and-demos-guided-tour }

You can start Provisa already loaded with a demo. Running the launcher with a demo name picks one of the bundled scenarios, and plain demo mode loads the default. In demo mode a complete configuration is loaded instead of the first-run wizard, and tier restrictions are lifted so every feature can be shown. Each demo, instance and organization keeps what you left in the browser, such as the domain filter, saved query tabs and open panels, so switching demos carries none of it across and coming back restores it. A named demo can also tell its own story, a guided track over its own sources, queries and roles, offered before the product tour, with the Deep Dives after it.
{ #product-tour-and-demos-named-demos }

On the hosted service, a prospect can try Provisa with no signup in an ephemeral sandbox cloned from a prepared template. The sandbox is deleted on logout or after a period of inactivity, has caps on time, rows and cost, and can only use the bundled sample sources.
{ #product-tour-and-demos-sandbox }

### Internationalization and accessibility

The interface is translated into many languages and picks yours from the browser's language setting. No user-facing string is hard-coded. Translations are produced in a working session by the agent and kept in catalogs, with English as the source. Server errors carry stable codes and parameters, so the interface can show them in your language, and the guided tour is translated too.
{ #i18n-and-accessibility-locales }

Languages written right to left, such as Hebrew, get a mirrored layout as well as translated text.
{ #i18n-and-accessibility-rtl }

The interface targets WCAG Level AA, including focus management and keyboard operation. Automated axe-core checks run in the browser tests, so a regression fails the build.
{ #i18n-and-accessibility-accessibility }

## Identity and organizations

### Sign-in and identity

Provisa signs people in through the identity provider a deployment already has: Firebase, Keycloak, any OIDC provider such as Okta or Azure AD, an LDAP or Active Directory directory, SAML 2.0 single sign-on, a simple username-and-password option for testing, or no provider at all in development. The provider is chosen in the admin UI, or by a setting when a cloud deployment is provisioned. One built image can run unsecured, with basic auth or behind a full identity provider, and the login page offers every provider the server advertises at once, so Google, GitHub and email can sit side by side.
{ #sign-in-and-identity-providers }

Every request carries a credential, and every credential belongs to exactly one organization. Browsers use a session bearer token. Programs that speak pgwire, Bolt, Arrow Flight or gRPC use personal access tokens meant to last. Roles come either straight from token claims or from assignments Provisa holds itself, and a multi-tenant deployment always uses its own assignments. Failed attempts are counted and locked out in one place for every surface, and pgwire can prove a local password with SCRAM so it never crosses the wire. The health and setup-status endpoints stay open so load balancers and installers can reach them.
{ #sign-in-and-identity-credentials }

A new deployment has no administrator until someone claims the slot. Claiming platform administration is an explicit act, never a side effect of signing in, and the person who does lands in a populated deployment with a root org to work in. A seeded break-glass account with a username and password signs in under any provider, so a broken identity provider never locks the operator out. A backup administrator is added by inviting them, not by a second claim.
{ #sign-in-and-identity-bootstrap }

Signing in and out behaves the same way everywhere. Interactive sign-in happens only on the control-plane host, and an org's own address borrows that session instead of running a login of its own. Signing out ends the session where it lives. The sign-in card disables its controls while a sign-in runs, the login and registration pages render without the app shell, and the guided tour is never offered over a sign-in form. A stored token is dropped only when the provider says it is dead, and an identity check that has not finished never shows a 'not authorized' screen. A first Firebase login creates the user's profile without creating a password.
{ #sign-in-and-identity-sessions }

### Organizations

Each organization is an isolated tenant. Its model, cache entries, audit log and materialized data live in its own schema, under its own database role, with its own cache-key and object-store prefix, so no query from another org can reach them. Where a backend has no schemas, each org gets a database of its own. An org on the external-engine lane can run an engine of its own kind, and its sources are provisioned onto that engine even while it sleeps. Creating an org builds all of this in the background and tells the creator when it is ready.
{ #organizations-tenancy }

An org is addressed by its subdomain, and the subdomain only names the org; it never authorizes. The credential must belong to a member of that org, and a header naming another org is checked against membership. Wire protocols cross-check the org named in the TLS server name against the credential and refuse a mismatch. A request acts in the org it names, with no implied org, and a platform administrator can act across orgs without being able to read an org's data unless they are a member there.
{ #organizations-addressing }

People get into an org by invitation, by asking, or by an email rule. A signed-in person with no org accepts a pending invitation or creates an org of their own, and where an org takes requests, an admin approves or denies them. An org can set an email-address rule and an auto-join role, with the breadth of that rule acknowledged by the org that writes it. An invitation is itself the admission decision and can be sent as a message, limited to roles the inviter may confer, and given its own lifetime and number of uses.
{ #organizations-membership }

Org admins run their team from a Team page: create, copy and revoke invitation links and choose the role each invitee receives, and remove members. An org can never be left without an admin by an ordinary act, members can leave on their own, and an org id is checked when it is created and never changes. Deleting an org drops its tenant data and scrubs personal information while keeping the billing record and a platform audit entry that the deletion happened.
{ #organizations-administration }

A public Try it Out link gives each visitor a sandbox. Startup builds the sandbox org itself, and a single invitation admits many people, each into an environment named after them. The environment lasts for a span of use rather than a fixed deadline, so an hour of work does not end it, and reopening the link finds the environment the visitor already holds. Any org admin can mint such an invitation from their own Team page, deployment administrators may use the sandbox, and a visitor's account is deleted when they leave.
{ #organizations-sandbox }

An org can make the workspace its own. An admin sets a display name and logo for the surfaces its people meet, including the glossary and Explore pages of a data portal. On a multi-tenant deployment the org also picks the AI model it uses, with its own API key per vendor and a model picker read live from the vendor. Its AI runs only on the keys it stored, never on a key from the server's environment. Files that Provisa generates for an org, such as conversion caches and crawl downloads, are kept under the org.
{ #organizations-customization }

### Hasura migration

Point the converter at a Hasura v2 metadata export or a DDN supergraph project and get Provisa YAML back. Tracked tables, relationships with their cardinality, source kinds, column naming and aggregate expressions are carried across, DDN field names are resolved to physical columns, and Hasura filter expressions become SQL. The result either validates as Provisa config or does not come out at all.
{ #hasura-migration-converters }

Permissions come across in Provisa's own vocabulary. Select permissions become per-role column visibility and row-level security rules, and insert, update and delete permissions become write grants with their columns, row filter, check and column presets. JWT settings become an OAuth provider with role mapping, and the admin secret becomes the superuser. Roles are collected only from permission entries, so a role nobody granted anything is not invented.
{ #hasura-migration-permissions }

The same conversion runs from the admin console, under Admin → Migrations, so a migration no longer needs shell access to the deployment. The preview lists each converted SQL source with the connection the conversion guessed, ready to edit, and then types every column from the live source. Remote schemas land as GraphQL remote sources with a table per query root field, and a relationship declared only by a foreign-key column is resolved from the export itself.
{ #hasura-migration-import }

What cannot be mapped is reported, not hidden. Event triggers, cron triggers, boolean expression types and webhook-backed actions produce warnings rather than failed conversions, and stored-procedure actions become tracked functions. Connection credentials are placeholders that read from environment variables, to be filled in before the config is used. A model that points at an unknown object type is skipped with a warning.
{ #hasura-migration-gaps }

## Install and operate

### Installation

The desktop installer is a single download that extracts into a hidden Provisa directory and is driven by start, stop, status and open commands. By default it runs everything natively with no Docker: DuckDB as the federation engine, an embedded PostgreSQL control plane and an in-memory cache. Trino on Docker or an external engine are opt-in choices in the setup wizard, and Docker or a VM is provisioned only when one of those, or the demo, needs it. The demo is optional and off by default; when it is installed the launcher opens the guided tour.
{ #installation-desktop }

On first launch the native installers show what is happening instead of running hidden. The Windows launcher puts up a startup window with breadcrumbs for each stage, waits for the demo mock servers to answer before starting the API, kills every process holding the runtime before an upgrade, and leaves opening the browser to the startup window when it is in charge. Afterwards it tells the user which optional pieces, such as the federation engine, still need Docker.
{ #installation-windows-startup }

Provisa also installs from PyPI as a wheel with the built UI inside it, and a provisa command launches the whole stack. The run command waits for the API to report ready before it prints success. The PostgreSQL extensions and foreign data wrappers the embedded engines rely on ship in a separate wheel with pinned per-platform binaries, and a script stages them into an operator's own PostgreSQL. The Python version is pinned, so an airgapped mirror knows which wheels to hold.
{ #installation-python-package }

On Linux the AppImage bundles the core and observability images, and a non-interactive first launch installs a systemd unit so Provisa starts on boot. The compose files are staged out of the AppImage into a writable location, and identity-provider settings are saved with the unit. In a multi-node install the secondary nodes run only the API and an engine worker and read their configuration from the primary.
{ #installation-linux }

Provisa ships in separate packages, a core, an observability add-on and a demo, installed in that order. Heavy add-ons are found locally first, then on mounted volumes and downloads, and the whole distribution works airgapped with no network calls at install time or first launch. A release is cut by one workflow and is never published with a missing installer, and the core image is built with the UI already inside.
{ #installation-packaging }

### Deployment

Docker Compose is the quick way to run Provisa for development or a small team: one command brings up the server, the engine and the connectors, and separate compose projects hold the demo upstreams and the telemetry stack so they start and stop on their own. For production on Kubernetes there is a Helm chart that serves the UI, exposes every protocol port, scales engine workers and validates its values. Authentication is chosen at install time and does not require Firebase.
{ #deployment-compose-helm }

On a cloud VM, Terraform modules for GCP, AWS and Azure provision the stack, stage the release artifacts and run it under systemd. The AWS path builds a multi-node cluster behind load balancers. On GCP each wire protocol gets its own load-balanced address, and the interview that drives the modules lets you switch pgwire, Bolt, MCP and gRPC on or off. The UI is published on the standard HTTPS port, and enterprise modules are single-tenant. A first deployment can run on one modest VM with the database on a separate disk so the VM can be resized without losing data.
{ #deployment-cloud-vm }

A cluster deployment serves every endpoint over TLS, web UI and API as well as pgwire, Bolt, Flight and the rest. If the operator supplies no certificates Provisa generates self-signed ones, so HTTPS works from the first start. The Helm chart takes an existing certificate secret or a cert-manager issuer, and a wildcard certificate from ACME DNS-01 covers the per-org subdomains. Traffic between Trino's coordinator and workers can be put on HTTPS too, and the engine keeps its catalogs and their credentials in memory only, never on its disk.
{ #deployment-tls }

Clustered deployments run one primary and any number of secondaries. Only the primary may write the shared configuration, and secondaries load a byte-identical copy and serve the application tier. Every engine in a fleet runs the same container image, and control-plane state lives in a database that all instances share. Nothing is held only in memory.
{ #deployment-clustered }

Provisa keeps its model, its operating state and platform state in PostgreSQL: an embedded PostgreSQL on the desktop, in demos and in tests, and the operator's own PostgreSQL elsewhere. The embedded DuckDB engine is for desktop, edge and development. It isn't meant for multi-user production, and its extensions ship offline.
{ #deployment-state-and-engine }

### Operator settings and configuration

Operators configure a deployment from one config file, its fragments and environment variables. A config file can include other files, resolved relative to the including file, so a large estate stays in readable pieces. The config path comes from an explicit environment variable with no default, so leaving it unset is an error and Provisa never guesses. Every setting an operator can change also has a place in the admin settings pages and the settings API.
{ #operator-settings-config }

Each organization tier has a storage quota for what it keeps in the relational materialization store. An operation that would push an org past its ceiling is rejected with a clear error instead of being cut short. Usage is metered per org on demand, and an org may register its own materialization store in its own cloud account.
{ #operator-settings-storage }

Settings for the systems Provisa talks to are adjustable without code changes. Databricks TLS trust can be set for connections behind an intercepting proxy, the login timeout for SQL Server warehouses such as Synapse and Fabric is configurable, and the mail transport for invitations is set from the platform settings page rather than a file on the node. Invitations name the org in the sender and route replies to the inviter.
{ #operator-settings-integrations }

### Observability

Provisa emits OpenTelemetry traces, metrics and logs over OTLP from its API, compiler, executor and engine calls. Tracing is on by default in a lean form, with every request traced and detail added in a debug mode, and individual subsystems can have their traces switched on. Each stage of the query pipeline records the SQL it saw, so a governed query can be followed from request to engine. An opt-in stack of collector, Prometheus and Grafana is available for demonstration.
{ #observability-otel }

A raw SQL statement explains itself the way a GraphQL query does: the plan shows the semantic sources it scanned and how it was routed, and carries the row and cost estimates the target engine already computed, whichever engine that is.
{ #observability-query-plans }

Telemetry has two independent exits: the operator's own collector, and an optional Provisa support endpoint. The support path is off until an endpoint is set. Each path has its own filter, filtering works on copies so original spans are untouched, and SQL literals are redacted by default so query data is not shared.
{ #observability-support-telemetry }

Telemetry lands in an object store that every participant finds through the same environment variables. A scheduled job expires old snapshots and compacts logs, metrics and traces, each signal on its own so none starves another, and timestamps are stored as timestamps rather than epoch integers.
{ #observability-signal-store }

Operations reporting is delivered as views in the built-in ops domain: the query audit log and other internal logs are exposed as queryable tables, and the Reports tab in the admin console shows them with a resizable list.
{ #observability-operational-views }

### Sizing guide

The sizing tool measures your own Provisa deployment under a workload you describe in one setup file, and writes a sizing and tuning guide from what it measured: how many physical cores and worker processes the workload needs, and what each setting buys. Every figure in the guide comes from a measurement of your deployment, so after a change to the deployment or the workload you rerun the tool and regenerate the guide. The guide and the steps to run the tool are in the documentation.
{ #sizing-guide-your-workload }

### Licensing and editions

Provisa runs free for an evaluation period. The first-use date is signed and stored in several places outside the install directory, and elapsed time is measured against a high-water mark so setting the clock back does not extend the trial. Once the trial ends without a license, a notice appears on every access surface: a banner in the UI and the native notice channel of each protocol. An Unregistered marker stays in the footer whenever the deployment is not licensed.
{ #licensing-and-editions-trial }

A license is a signed file that proves its own validity offline and is tied to the machine it was issued for. Apply it with a command, upload it in Settings, or drop it in the Provisa directory. Demo mode skips entitlement checks so every feature can be shown.
{ #licensing-and-editions-license-file }

Anyone can get a free license by registering on a web form and confirming by email; the signed file is sent after the confirmation link is clicked. Some source types are refused on the hosted plane where their license forbids offering them as a managed service.
{ #licensing-and-editions-registration }
