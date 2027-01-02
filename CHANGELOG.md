# Changelog

All notable changes to Provisa are documented in this file.
Format based on [Keep a Changelog](https://keepachangelog.com/).

## v0.1.0-alpha.525

Released 2027-01-01.

### Features

#### Authorization

- Split 2026-11-27 from (Deletion scrubs personal data, keeps the record) after verification.

#### Data Products

- A data product shows the profiles of its tables without anyone wiring them to it.

#### Licensing

- Double opt-in web registration for free Provisa licenses: users submit a registration form on /register (company, position, role, first/last name, email, phone optional, machine_id), receive a time-limited confirmation email with a link, and clicking the link signs and sends the license.json file.

#### Marketing & Presence

- Release emails on provisa.dev with double opt-in.

#### Protocol Conformance

- Split 2026-11-27 from (Polyfill grid (PostgreSQL behaviour on other engines)) after verification.

#### Schema Registration

- Split 2026-11-27 from (IR subtypes (inet, money, ranges...) and per-dialect function rules) after verification.

### Changes

#### adapter

- A stopped read is cancelled once and read to its end, and a finished one not at all

#### admin

- Materializing over a view with its own rules asks nothing in its sources' domains

#### agents

- Act under a person's approval given in advance
- Approval hint under its field, errors told as to a client
- A trigger acts for who saved it; a cut read of a write's rows stops it
- The read of a write's rows fails closed, is live and warns of no cut
- Approval writes held to their read keys, steps asked, taken role ends the run
- Approval key typed and read as stored; live read reuses no landing
- Approval writes held tighter; withdrawal and earlier rows rechecked
- A held write is counted by the rows it answers; more controls that save say so
- Approval checked again before a write runs; kept words withheld by role; settings that save themselves ask first
- A waiting question shown withheld is not done; kept words fingerprinted on every table read
- A trigger gives an agent the table and event only; kept words fingerprinted at start and at keep
- An answered question keeps a fresh read_as; a refused agent trigger table is named in every locale
- An agent trigger on a table its role does not read is refused when it fires; a model rebuilt during a run withholds its words; the meta row scope is in the fingerprint; rows an earlier turn showed stay, documented
- The model version also guards the rows a write reads; the meta row scope only in the fingerprint of a table whose rule reads it
- Unattended run keeps, attributes and saved parts
- Compare all a run binds; fixed text for refused keeps
- How a role reads is compared again as an action ends
- A called agent is part of the run that calls it
- A run is looked at again as an agent it calls has answered
- Each agent is shown with its MCP address, and a command outside its domains is refused
- A domain that does not exist is refused as that, before a command's domain is asked
- An agent's MCP address is left out of the definition sent back to the server
- An agent's steps are added, moved, removed and edited
- A step's heading is laid out as the form's other rows
- A step's number is its own after a move

#### api

- SQL over HTTP writes a JSON column the engine hands over as text as its JSON
- SQL over HTTP writes a registered JSON column as its JSON, held hot or read of its source

#### api-source

- A statement's read of an API source resolves its ${secret:...} credential
- An error met as a source's rows are put in the engine names the column and its type
- A kept copy outlives a change no build reads

#### arrow

- Read a nested zoned timestamp in the zone its column names

#### auth

- A token request leaves its owner's profile as their sign-in wrote it
- Read the sign-in settings of the auth in force as the configuration does

#### bench

- A pool's DISCARD ALL has no plan, and stopped the plans of a round
- BEAVER trial harness, with and without Provisa's model
- Run the BEAVER trial's smoke test in CI, by hand
- A failed BEAVER step prints no text of the dataset
- A failed BEAVER step names its error and our line
- The BEAVER trial's PostgreSQL carries pgvector
- The BEAVER source states how often its copies are refreshed
- The BEAVER trial's model answers MCP on its own machine
- The BEAVER trial's agent can search the catalog
- The benchmark sweep stops Provisa with SIGTERM, so its cleanup runs (#446)

#### bolt

- A cell whose Bolt form its text does not say is left to Python; UTC goes by its name
- An engine's REAL column is the double its row holds, as before
- neo4j:// connects, routed to the address the client used (#450)
- A whole number past 64 bits is refused with struct.error, as before; the design page has the encoder as built
- An engine read keeps a rule on the caller's own value, and half read answers leave the pool to others
- The share of a pool's connections half read answers keep is taken and given back in the deadline's shield
- A RUN handed to Python because the model moved says so in the debug log
- A caller's own answer is refused first, and the crate rule knows the PackStream encoder

#### clickhouse

- Outer joins read as PostgreSQL reads them
- The HTTP scan projects the columns a NATURAL join, a group's alias or a column list names
- Answer aliased join groups beside an outer join
- Chdb 26.11's empty partition and time columns answered as before
- The HTTP scan reads renamed, sampled and ASOF-joined tables as the statement does
- A count of COLUMNS, a named join and a short column list read the columns they name

#### client

- Dial Arrow Flight over TLS when the server URL is https
- A result is written to a Parquet file as it arrives

#### codesource

- Python and Node dependency installs run where Go and Rust builds do
- A lockfile entry names a hash or a full commit
- built-in code is kept in a folder named by its content
- built-in code saved by an earlier release is found where it was written

#### compiler

- A join group keeps its joins when its first table is lowered
- A group with an outer join is refused on ClickHouse; a table read at a time keeps its joins
- A join group after a comma or beside an outer join reads as written
- Every table of a join group is read as joined, with its alias or without
- A subtyped column is read as its text at the statement's result columns only
- Count a select item's columns one way in every statement
- A choice of a subtyped column is handed on as it is, and one beside text is its text
- A name in the ON of a join group reads the relations that ON joins
- Name such an item by its relation where a name may read it
- Judge a relation's name by what a reference is shown
- Keep a query's known columns to those it surely gives
- Read a row in DISTINCT ON as columns, and order by a named output
- Read a name of the FROM item that is shown to have it
- A join on a computed column takes its type from the model
- Order by an output's expression, not its name, in a rule with a column list
- Count only the joins and items a name is shown
- Compare the alias a name is qualified by without case
- Bind names of FROM items as PostgreSQL does
- Read no item joined after a condition
- Tell apart names that differ in letter case alone
- Judge a name past the items that may have it
- Read an item by its name as it is written
- Hold a function's column by its name in lower case
- Rename each read of a row with its table
- Answer a view's filters and names as its database does
- A governed relation keeps a column read by a field of it or by COLUMNS
- Give to_json a typed NULL for a column with no value
- A relation's name before a column is no field read of a column
- The star of a column's fields is no star of a relation of that name
- A join group keeps its joins when a function or a catalog table in it is lowered
- A star after the name of a relation reads that relation
- One rule for the relations a star covers
- Refuse the fields of a column of a relation a SEMI join leaves out
- Judge a column by the FROM items it is shown
- Read the names in a star's REPLACE and past a SEMI join
- Only a qualifier names the relation of a SEMI join
- A name past a SEMI join is judged by the side it keeps
- A name a served column is published under hides nothing

#### conformance

- A failed driver test's garbage is collected inside its own report
- Drop 24 psycopg range and multirange array tests that now pass from the expected-failure list
- Drop 24 psycopg range and multirange array tests that now pass from the expected-failure list
- Drop 24 psycopg range and multirange array tests that now pass from the expected-failure list

#### control-plane

- Sessions writing the same rows lock them in one order

#### core

- A value its column does not hold is refused naming the column and its type

#### cypher

- A walk over the types of one junction reads it once each way, not once per type
- A node carried into a CALL body keeps its properties, labels and id
- A CALL body matches on from a node it carries, and reads it in UNWIND and n {.prop}
- point.distance, point.withinBBox and vector.similarity
- The parts and distance of a point a session's node holds
- A write's WHERE reads a column named as a point's part
- A bound relationship named again, and an alternation over different relationships
- A walk started by a parameter starts from its rows alone
- A MATCH takes a relationship once in hops read as joins (#443)
- Search a bounded shortest path by length, from both ends
- An OPTIONAL MATCH of two hops of one type passes the relationship guard (#443)
- A recursive shortest path is chosen for each pair of ends
- A shortest path passes the relationship guard, and Trino reads each step once
- Trino answers a walk's own path, and refuses too long a one by name
- Trino is given the recursion depth a walk needs, not the maximum
- Trino answers a walk's path as its nodes and relationships
- A MERGE between nodes no label names matches them by row
- A parameter's plain name binds it beside a column of that name
- A model relationship merged with no direction is refused whichever end is first
- The UI writes a parameter's plain name and a refusal says it
- A long path search is told before it is written, and a path's length is its walk's count
- A shortest path between two labels is the shortest in the data
- A shortest path search cut short says so in a union, and a masked key is refused by name
- Tell two hops apart by equalities alone, so a masked or hidden key is read as a join reads it
- A relationship or path beside an aggregate is grouped by what it is built from
- A node of several labels is grouped by its columns; an either-way relationship through a WITH
- A node asked for with another condition is read, and an output keeps its name
- An OPTIONAL relationship or path that matched none is one group
- A key-only node is told by a key as declared, and by its witness's own name
- A node grouped by in a WITH keeps its key for the hop after it; a json grouping over the client's maps is the engine's

#### deadline

- A request that waits past its deadline ends with its timeout
- Work fanned out keeps its own wait; Flight's catalog read ends too

#### demo

- Employee grounds the employees table, and an SSN is no contact detail
- The employee directory refers to the roster and is no source of a party
- The employee directory is only a view of the employees
- A locked visits table no longer holds a demo open
- The demo's glossary has a synonym, a valid value and a derivation
- Start here holds the standard demo's new terms, edges and metric
- A moved source's built-in code goes with its address, recorded or not
- animal_breeds.name states its key

#### demos

- The provisioning close joins the dataset along a relationship of its own
- Count visits to the live demos by link and by first query
- A build stages the newest bundle of the demo as it is, not the last one published

#### deps

- Take pyarrow 26.0.1, the first with the fixed Brotli decoder
- An install picks no chdb before the fixed Brotli decoder
- js-yaml 4.3.3 and 3.15.3, ws 8.23.2 for the CVE audit
- Ws 8.23.4 for GHSA-25qv-j4h4-x525 and GHSA-8862-65x6-997w

#### docs,tests

- The sources page's HTTPS setting is in every language, and the Neo4j login test masks its password

#### duckdb

- On DuckDB 2.0.1 a statement answers as it did on 2.0.0
- A MERGE that would write one row twice is refused, as PostgreSQL refuses it
- A MERGE on a DuckDB source reports the rows it wrote, not 1

#### encryption

- The deployment org's ring is resolved at start, not by its first reload

#### entities

- Refreshing an entity builds each golden record of it that was never built, whoever built its hub
- The first name found in text makes its type a term and an entity
- Show names found in text on their entity, its records and its term
- Suggest no entity for a type awaiting a choice, and no lineage for a record named in text alone
- Name each type of name found in text plainly, and tell MCP which entities hold them
- The golden record names its source tables
- One save makes a newly chosen role canonical, and a source without its role lapses
- Save of a type's entity choice checks the field on its press
- A record's source is told only by a column of its own table, under its own name
- A located table's rows are told apart from another's of its name
- A lookup's referencing column is a source reference of its own
- A domain may name its golden records as the entity is named
- A view of an entity's own hub is no source of it
- A table built from an entity's own hub gives it no attribute
- Without domain prefixes an adopted name is taken by any domain's table
- A role added takes no alias suggestion away
- Two domains' records of one entity reach each other
- A key map sits in one of its two domains, and the catalog describes no far end
- A reader masked the values two domains are related by is not served their key map
- A demo starts on the database an earlier release laid out
- A declared grounding goes to the class derivation gives it
- A relationship generated between two domains is named only to readers of both
- The materialized views an entity reads are built before it
- No view to build first asks nothing of the model

#### environments

- Bringing a materialized view into an environment asks materialize_view
- A golden record and a view applying a transform ask materialize_view
- A deploy and a merge write each generated view from what generates it there
- A load of a table under another alias renames it (#452)
- A fetched file does not end a view's generation; a merge that does asks the right
- A scoped merge carries the rename it refers to, and a refused request is stale (#452)
- An adopted view a load retires leaves its entity's Class
- A load that writes a view again gives it its columns' rules, and follows a rename only where it does

#### erd

- No box of the Entities view is moved farther than past the one in the way

#### executor

- The DuckDB driver reads a write's RETURNING from its tree, not its text

#### favorites

- The star on view, metric and report pages

#### federation

- A code host's foreign table is never ANALYZEd; the Redis MONITOR watch survives an idle read
- A replica's JSON column stays JSON in the engine's copy of it
- A cached table's copy is made again only when that table changed
- A session's rows and a dropped table say which store table they changed
- A delta is applied to an embedded DuckDB store through its broker
- An API source's copy is cached on the PostgreSQL engine
- A kept API copy is read again on the PostgreSQL engine
- A kept API copy is read from its own schema on the PostgreSQL engine

#### files

- The file adapter is given no Brotli Parquet file; chdb-core 26.11.1 (CVE-2026-111497,)
- A saved crawl that names Parquet leaves only its own source unread; pg-ext asks for the restart on an upgrade (CVE-2026-111497,)
- The Brotli check takes its source by the statement's model; the sources page is level in every language

#### flight

- A stream collected in a cycle closes its source on its own loop
- A client that stops early closes the source's cursor whatever the columns' types
- Send a Cypher result as it is read (issue 445)
- A Cypher query's parameters are read from the ticket's variables; a streamed cut answer says it was cut (#458, #459)

#### glossary

- A table's Class is named once, never by a later alias
- Adopting an entity with attributes grounds its Class in the adopted view
- An adopted view leaves its entity's Class when it or the entity is removed
- Removing an adopted view takes only the refs on its entity's term, and its Class is not exported

#### governance

- A star over a derived table beside a join is its columns by name
- A column list that names every item names every column
- Judge a statement's calls by the functions served to its role
- A name in PostgreSQL's own schema is PostgreSQL's
- Judge operators and field reads as the calls PostgreSQL makes of them
- A column's own call in DuckDB, and ClickHouse's ICU functions
- A field read is judged by the value it is read of
- DuckDB's functions are known by its own schema and by the names it binds unlisted
- A name read of a relation or a JSON column is one it has
- A star reads a table by its alias in the letter case its FROM gives it
- A row read by its name past a view's hidden column of another letter case
- A field of a column not served is refused as the column
- Each relation of a view carries its hidden columns under names of its own
- Calls judged by the engine that ships them; a literal is no call
- A struct value is told by its fields
- A relation of the model is judged as one, whatever its name
- A session's role is told as its other settings are

#### graph

- Dragging a node keeps the zoom and the view
- A drop adds the shortest path through each table next to either end
- A label whose view was never built is said uncounted, and the others are counted

#### graphql

- Rows read before a list fails part way are answered, and its entries are half the store's step
- A streamed list's entries are 384 KB, within the memory an answer may hold
- A streamed list's first batch is sent once it is an entry's size

#### grpc_remote

- A packed message of the source's own type is refused as the Python client refuses it
- A filter on a key column reads the method as the Python client does

#### guard

- A column is traced to its table once, however many ways lead back to it

#### harness

- Only tests under tests/ bring up the compose stack, so files outside it run with tests/unit

#### http-adapter

- A kept SQL read writes a JSON column as its JSON, as Python's answer does

#### i18n

- Key the new translations by their locale in the translation memory

#### image

- The msodbcsql18 step retries what Microsoft refuses

#### integrity

- A view that reads by alias holds its table and column
- A CTE name stands for its table only where the CTE is in scope

#### jdbc

- Dial Arrow Flight over TLS when the address is https
- A write through a jdbc: URL is saved, and a read sees newer rows

#### library

- Write a library table's definition again where it differs, and nothing else of it
- A crawl's Link depth, and its allowed hosts as one pattern
- A crawl that holds a list of hosts says to add it again

#### model-store

- A role's default lists pass the consequences gate

#### mv

- A mask a materialized view states stands over the one copied from its sources
- Record what each view column's rules were copied from
- What an ordinary save, a view made again and an awaited table do to its rules
- A table read with arguments, and a view a loaded file does not declare
- Name a stored view's computed columns in one place
- Hand a stored view's named definition to its build as a tree
- One walk of a view's definition for its rules
- A view waits for what the model does not govern, and settles at each build
- A view whose rows a masked column keeps or leaves out is hidden from who reads it masked
- Name a stored view's columns once, for its build, its readers and its version
- A view's column read with arguments, unnested or pivoted starts with the masks it is read by
- A view's column that has its own rules is never given its sources' again
- A golden record's sources column starts with its sources' rules
- A view column that gains a source is given that source's rules once
- An adopted golden record its owner edited is given a gained source's rules
- A role offered synthetic data of a source starts completely masked on a new view
- A view a file homes in a region keeps the readers it names
- A view loaded with the entity it reads is given that entity's rules
- A golden record waits for its entity to be given rules of its own
- A column defined anew waits for its entity as an added one does
- A column is defined anew only where what it reads is
- A view made before what feeds it is registered waits for its rules
- Only a star hides what its table has not registered
- A column no star gives yet waits through derived tables and plain views
- A load registers the entity views only where a view it gives rules to may read one
- An org store made before rules_from gets the column
- A stored view keeps its rows while it is refreshed on the PostgreSQL engine

#### neo4j

- Only a Neo4j row is read for its federation hints at the code walk
- The reach faces leave a live-by-choice type out; regenerate sourceTypes.json
- A Neo4j copy source caches in its own catalog, not the code-host store
- A neo4j source is read with the login it holds, on every save path
- A refused login's message keeps the source's name through redaction
- A source read live is read with the login its row holds
- A copied Neo4j source has no Trino catalog of its own
- The scripts that name a source catalog give its hints

#### neo4j-export

- Each relationship is its own with its properties, each value its own type
- A number of the drawing is never exported as the node's own
- A duration within a node's properties is written as one

#### nl

- POST /data/nl-to-sql asks for query_development
- A strict question sends the model the schema of its tables alone
- A strict question sends the model the schema of its tables alone, restored after its red run
- A strict question is sent no mutation or subscription root
- An answer shows every served column, or lists those left out
- A question about employees does not name the key that leads to them

#### packages

- Register GITHUB_TOKEN wherever it is read

#### pg-ext

- Every Parquet reader is built with Brotli 1.2.1's decoder (CVE-2026-111497,)

#### pgwire

- The writes by key and the RETURNING read over them are one transaction
- A store that cannot be read fails the request on the SQL and Cypher text paths
- An engine URL that cannot be read fails the request, by its own error
- Binary COPY is written in Rust from the engine's batches
- A call a step of the product writes is told from its caller's
- A statement written from a text that could not be read keeps no names
- A column of NULLs an engine gives no type is described as its call returns, from an Arrow null too

#### pgwire tests

- The DuckDB attach state holds the registry its Describe is governed by

#### pinot

- A Pinot source is read live through a built-in Rust code source
- A declared Pinot table keeps its Pinot name; the live test waits for each container
- A filter with no exact Pinot literal is applied after the read; a LIKE is sent without the limit

#### prometheus

- Only the code's own tables are attached; a long matcher is left to the engine

#### qdrant

- A table-written code source's unregistered table is sampled by its own reader
- The refusal of a held org's source names no requirement

#### redis

- Redis a built-in type; typed filters applied in the worker; json columns; RESP3 nulls and simple strings; error replies raised
- A string table served from its declaration; redis tables on DuckDB and PostgreSQL land nowhere
- A config-declared source serves its config tables from the apply, so the first build rebuilds nothing
- A Redis source code rewritten for its tables is no change of the source; registered types win; every IR type decoded

#### registration

- A table registered again keeps its primary key

#### replicas

- A table replicated row by row answers a join whole, and is refreshed
- A chained join of row-level tables waits for the first one's rows
- A replica's indexes are built only by a server on the store it landed in
- No source column is registered under a name the row replica reads beside it
- A replica is written into SQL Server, Fabric and Synapse again

#### rest,jsonapi

- A read of related rows is kept too, and the tests name what they compare

#### rules

- A write reads a rule's schema-qualified name as a read does
- A rule reads its own relations' names as PostgreSQL does, on reads as on writes
- A query in a join group's condition reads what PostgreSQL shows it
- A name of two relations in a row rule is refused by name
- A refused group is quoted by its author's name, and a rule by place reads unnamed derived tables
- A bare name is one column where any join around its relation merges it
- A joined column is one the rule reads, and a renamed address stays an address
- An address is sought among an array's elements as an address
- What a name is, an address or none, is settled in one place, saved and applied alike
- Addresses are matched by their text only where one registered column meets itself
- Two sources' tables of one schema and name hold two columns, not one met with itself
- A rule compares a column of addresses with itself as addresses, and a written list is a relation
- A name after a short column list is read by place where relations further out hold it
- A name a whole column list leaves out is read of the relation further out

#### security

- A column rule with a mask of its own no longer fails the build
- materialize_view, a right of its own to materialize a view
- Refreshing a materialized view is gated by name, and the no-domain refusal comes first
- The view form says a save becomes a request when the author's right is missing too
- An error of a value a driver writes into a statement is told by its condition
- An error of a value a table's rows write into a statement is told by its condition
- A value a landing refuses is told by its column and type
- An error that repeats its statement's line is told without it

#### serving

- A busy worker is not killed after 5 seconds
- A busy worker is not killed after 5 seconds
- Say why a worker is waited on for 120 seconds

#### setup

- Apply the setup wizard's choice on every worker
- Note the config a worker reads once its settings are bound
- Keep the config file once the other workers were told of it

#### site

- Keep "AI-native" on one line in the home page band at phone width

#### source-indexes

- An index built on a table's copy ends the kept reads of that table alone
- An index built on a stored entity view ends every kept read, as any view's does

#### sources

- An API source's login goes where its form says, over https when ticked
- A remote GraphQL credential kept in the org vault asks the vault's own right
- Follow an answered address with one shared rule
- A DuckDB file write no longer hangs behind a result still open
- Ask for an answered page at the source's own address
- The Snowflake edit form opens with the saved username

#### sparql

- Read a source's hints only for a live-by-choice type; list wrapped as SPARQL text
- Read dates and timestamps as CPython fromisoformat; live e2e and generate tests
- An OPTIONAL link of several types is read as one hop, not the statement once per type
- Read an OPTIONAL link of several types as one hop again
- A link of several types is matched before the OPTIONALs written before it
- List the SPARQL reach hint for the UI and order the kept reads' ties
- MD5, SHA1, SHA256, SHA384, SHA512 and ENCODE_FOR_URI on each engine

#### sql

- A statement of a nested list's rows stays Python's
- One tokenizer reads all PostgreSQL text
- The catalog core's parse goes through sqlglot's parse_one
- PostgreSQL's kin and DuckDB read $1,$2 as two parameters

#### sql-canvas

- SELECT * draws every column ticked, and unticking one keeps the rest

#### sqlite

- A write to a local file is no longer undone by a read of the engine

#### start

- A start ends only its own checkout's servers, not every Provisa on the machine (#446)
- The virtual environment check stays the start's first step (#446)
- A restart ends only the server it recorded, a start touches no other's version file (#446)

#### tags

- Saving a tag keeps its Sensitive data option

#### time-travel

- Trace a name through scopes as the engine binds it

#### transpiler

- A PostGIS value is its WKT wherever it is read
- Datemultirange and its kin and int2vectorsend of a column answer on DuckDB
- A ClickHouse read of a computed instant writes its value once
- A ClickHouse text cast of a value said to be no instant keeps its type in sight
- A clock called by pg_catalog is built as the clock, and the marks of names are keyed
- An engine is told the name a call's column has in PostgreSQL
- A clock is not named as another result of its select

#### ui

- Every control that saves a change says so; Polly asks before a choice that saves
- Change guard reads what a file binds at its top; picker tests answer the new question
- A nested value is columns and subtables, shared, in the GraphQL results table
- A subtable is the same size however deep it is
- The entity diagram draws no system domain
- The Canvas's Add a route and Only matches say they save nothing
- The SPARQL page shows a term by its name, not its encoded form
- The canonical-sources test's entity has the text-name fields
- Agent approval writes refresh the served tables and free their buttons; the status badge guard reads past comments
- The source picker's All chip shows its count
- A graph node carries the number of its connected component
- The Chart/Table switch sits at the right end of the card heading row
- Group found names by type and by what they resolve to
- The glossary and Context Health say Visible to AI, and a connecting program is an AI client
- A data product request and the agentdata demo say AI client
- A new agent is one full form, and its fields explain themselves
- A generated view's SQL is read, not edited, and names its source
- The "Replicate row by row" help opens the row-level replication section
- A merge preview names the generated views it writes again, a pull those whose SQL is not used
- A graph about a term opens with its lines at rest
- The diagram and the Glossary load with the page's own loading state
- Lists of domains, and the columns an entity names, are links
- A graph is shown with its selection already marked
- Pages give less to margins, and Polly's launcher is moved
- The top bar ends where the page does below 116em too
- The allowed hosts are typed in code font, and their label is not
- The Sensitive data option's help links its docs section
- The SQL tree's splitter is taken hold of where the results' one crosses it
- The empty Favorites names every place with a star, and has no button
- The SQL modeling dialog wraps its toolbars and folds its schema pane when narrow
- An answer's table draws nested values as columns and subtables; files hold a row per list item
- The SQL modeling dialog's schema tab is whole and clickable while the tree is folded
- The SQL editors offer semantic SQL and the model's names, and an agent's steps are named by what they do
- The SQL modeling dialog's result tabs stay in reach when its toolbars wrap
- A subtable keeps its lines and an empty item its height; numbers stay as the table writes them
- The relationship detail has four tabs
- The same-entity finding opens the Meaning tab, and each form tab is tested

#### views

- A read of an out-of-date materialized view starts its rebuild
- A materialized view starts with the masks and hidden columns of its sources
- A view added again, and a golden record, start with the masks of what they are read from
- Copied masks carry their why, and the times of a versioned view follow its own time columns
- The times an inheriting view answers are masked and hidden as the valid time they are read from
- A configuration loaded again keeps why each copied mask was set
- The times a versioned view answers are granted and masked as its own time columns
- A generated view's SQL is changed at what generated it
- A removed view's name takes a view of one's own
- materialize_view is asked wherever a view's sources judge it
- An entity's stored views are read through where materialize_view is asked
- A stored view's columns are read by the names it holds them under
- A refused import, upload or load names its views and domains in every language

#### General

- agents, their tags and the lists that name them follow one rule each
- A load that keeps an environment's roles updates their default lists
- A Bolt read from batches waits, fails and is recorded as one from rows
- A time with an offset is a Bolt time from any engine batch, and no type is left to Python
- A projection read as columns holds what its rows do, from any engine
- Polly puts a refused change right and never asks for the same one twice
- The ends of a relationship are named without shaping a name; the chat tests are given what a refused change needs
- JSON:API gives the first page of a statement with no LIMIT

## v0.1.0-alpha.524

Released 2026-12-29.

### Changes

#### 524

- Three stand-ins follow the product, and says what this release does

#### admin

- Dashboard Use measures from the query audit log
- Dashboard Use aggregated in the audit store; cache rate over cacheable reads; most-missed text
- organization-wide acts read prod rights and keep a token to its environment
- One environment rule for tokens on platform and account routes
- One check for a deployment with no sign-in
- The account routes answer for the caller's own organization
- People join an organization by invitation when a deployment has several

#### agents

- A refused text is told the names it can use
- Each agent lists the sites it may be embedded in
- An answer with a heading is drawn as one piece
- An agent in a React application, @provisa/agent-react
- The chat shows each answer with the steps it took
- The sites field is explained by its help, and the release build uses the UI toolchain action
- What the results show is said with a heading too
- A step badge shows what it was given only to a person who may see queries
- A page asks the model for its example questions once
- A delivered answer reaches the agent as its handle, not a KeyError
- Data widgets with a source of their own, page values and pins
- Data widget strings, form fields and the profitability page test
- The shipped Ask your data agent lists no embedding sites
- Entity and view names followed, typed filters read once, bound values kept, answers added from any query
- Filters reuse the typed value input, entity widgets an embedded graph surface, guard lists
- The shipped agent declares its hints as any agent does; time a parse on CPU, frozen from the suite's heap
- The shipped agent's results carry the image source every result now has
- Limits of an agent called as a command
- Agent call limits, review follow-up
- An agent's turn calls a shipped command only when it names it
- A schema offering no command is served whole
- The rows chart takes TOP_LIMIT from nl/bars, where main moved it
- A called agent's own timeout stays its own; data/graphql tested
- Fixed plan checks, paging, notes, Chat ask values
- Text references kept whole; TM entry for discovery.bi_refused
- ratchet: no REQ id in a refusal; run_sql fakes take params
- An agent shows its steps, and a model step may name its provider and model
- The roles being edited say who may use the agent; steps use the shared input and link
- The page asks whether its own agent can answer; a provider that is gone is refused by name
- An agent page opens as it was left
- An answer's table sorts, groups, copies and downloads as the SQL results grid does

#### api

- The SQL capability check refuses a role with no record
- A schema build names its code sources before its model is in force
- A graph statement refused before the pipeline is logged with its SQL

#### audit

- A lock that cannot be removed is let go; one unanswered question a look
- Who was removed leaves the log for all the time a kept file covers, and records in memory
- Who registered again keeps their records while the control clock is unread
- The writer threads ask only an application already loaded
- What a compiled adapter drops is said at once, not at the writer's next pass
- Watch each engine as it is built, not at its first store call
- Engines are told of store calls when built, not by the first call
- What a compiled adapter dropped is told at once, not after the writer's next pass
- The adapter's count is read whole while the writer moves it
- A store call on an engine Provisa did not build is refused
- Every refusal is one 403 row naming its table
- A kept GraphQL read records each request's own document text
- Rows a kept GraphQL read has begun sending always get their records
- A held audit record keeps the queue's capacity and flush
- A refusal left to a GraphQL request is its 403 and names its tables

#### auth

- Read the serving environment for every request in an org
- Tokens and debug-trace settings follow the environment rule

#### bolt

- A money is the same digits read of its source or through the engine

#### cache

- A statement that reads a small candidate table makes it hot
- Every type a reader returns is held hot and read back as it is (WIP)
- The hot tier holds the Trino row through its owner
- redis-py 8.0.1, whose hiredis parser waits with poll() past 1024 descriptors

#### cached-reads

- The store is emptied with no read limit of redis-py's own

#### canvas

- How do these connect: routes between tables, added to the SQL
- The connect panel in every language, and its scenario in a browser
- The connect panel resizes, and a route's cards leave room for their join menus

#### catalogs

- A relationship over several columns is one foreign key; a junction row names each leg's check
- A foreign key column names its place in the key it references

#### codesource

- A host that never starts leaves no grant
- Remote worker reads its call's context; trino declared by its own package

#### compiler

- PIVOT and UNPIVOT are the plain SQL they stand for
- A PIVOT reads columns by the names a table serves
- The column forms PostgreSQL does not have are refused by name

#### computed-columns

- The expression travels as a tree; one visibility rule; test tables carry the key

#### conformance

- A failed driver test's garbage is collected inside its own report

#### control-plane

- The registry routes ask the deployment settings check

#### core

- graph_session_statements declares bytea with no conversion of an old table

#### cosmosdb

- A Cosmos DB container is read live through a built-in Rust code source
- Ordered reads follow the indexing policy, dates read as fromisoformat reads them

#### cypher

- SHOW INDEXES over HTTP answers its listing, not a 500
- What a CALL { } body returns is the statement's own variable
- type(), labels() and length() of a carried value on PostgreSQL
- A carried node's hop to any node is joined on its key
- A carried node's hop is joined on its key as HTTP and Bolt serve it
- A row of maps keeps each key's own type
- A key of rows of maps reads on PostgreSQL, and a list of nulls unwinds
- A map key of numbers reads from jsonb, a null row stays null through WITH
- A map literal null value is a JSON null on PostgreSQL
- An item of a list of nulls is null; id keys and kept plans covered
- A map an UNWIND gives is answered as its JSON on every engine
- A PostgreSQL read over the client's maps is sent to it; properties(map), [$row, {k: 5}]
- Integers and floats one SET writes stay each as given; group and dedupe direct by typed keys
- A json key beside another type is the engine's, not PostgreSQL's
- A write mode for every algorithm that answers a value for each node
- A map among values of several kinds orders as its JSON; a client's map read by a number is a TypeError
- A relationship matched after a WITH is returned whole
- A date time in a map literal an UNWIND gives keeps the zone it names
- Collect after WITH, several collects, null interval, type(r) and numbers of an untyped hop
- A carried typed relationship, a grouping key and a distinct read the untyped hop's type and number
- A zone-less date-time shares its shape's plan
- labels() of an untyped hop end names the tags the session gives it
- Several collects over a WITH of two nodes, and collect of a node of any label a WITH carries
- An untyped hop end names its session tags within its own arm
- labels() of a model node names its session tags on every read
- A quoted map key with a colon and a keyword property name replay
- A session script keeps durations and points, refuses bytes before writing, is encrypted
- A bytes property is refused by name before the session is written
- A relationship CREATE takes the WHERE of its MATCH; a write's WHERE reads lists
- A relationship CREATE's WHERE takes what a governed DELETE's does
- X IN a list a WITH holds or + builds
- governed-only writes given bytes still run; nested bytes and a null beside a point
- A list column, a join with a row value, unions and subqueries
- Only a list holding a client parameter is inlined
- A returned map is decoded once on every engine
- An id in a map answered as JSON is still its node number
- Trino reads a returned list of maps as a list of JSON
- A map a CALL or COLLECT of a UNION returns is decoded once
- The row-identity mark a governed write carries is keyed
- A type the session tags none of looks up no labels
- labels, keys and properties of a hop's node answer in every return position
- A write's WHERE refuses labels(), keys() of a list's graph element by name

#### demo

- Resolve customers, vets and employees into one party
- A regions demo carries only finished view builds
- A regions record carried on again keeps its finished build
- An employee's directory row is the employee, so the relationship is identity

#### demos

- A copy the model changed under keeps what it was built from when it is carried
- A seed replica of a table the model reads live is not adopted

#### deploy

- One /health wait of 600s, sandbox VM after its coordinator, CHECK constraints in the schema check
- The release checks the tag's schema.sql; what the start adds or drops is not named

#### discovery

- Suggest the view into the canonical MDM crosswalk table
- Find an MDM of many or sparse systems, by the build's own rules
- A junction suggestion's legs sit beside its via, not in it

#### docs

- The nine security page memories name the merged English page

#### druid

- A Druid source is read live through a built-in Rust code source
- A text filter answers every multi-value row; FLOAT filters and a lone order stay unsent

#### duckdb

- A code source loads the extension of the connector that reaches it
- A kept statement that fails is prepared anew; a changed engine forgets them
- An extension error is raised as DuckDB raises it, in its own words

#### elasticsearch

- An Elasticsearch source is read live through a built-in Rust code source
- A scroll search leaves track_total_hits as it is
- A list in a document never drops a row a filter, order or limit keeps
- null_value fields are not pushed; a counted limit reads full pages

#### encoders

- Refusals name the column and type, never the value
- Every refusal names its type; expansions and twins swept

#### engine

- A wait the deadline ended on an engine pool is the request timeout

#### entities

- Build an entity again once its source's connection is re-read
- End the wait for a build the machinery refuses
- Derive link and edge read rules from current inputs only
- Resolve names found in text against several entities and decide the ambiguous ones
- Names no steward decided follow their type, and link to the row they join
- List crosswalk rows naming no entity; register relationships on computed columns
- Attribute is a choice for a column, always offered
- A reload registers the entity views in a model change of its own
- Names found in text stop resolving against an entity that is gone
- A role's graph schema lists no edge type it reads nothing stating
- Golden records are offered after a restart, from the stored records
- A first build refused for a model not loaded yet runs on that model
- A record's page does not look for the stored records again

#### env

- A domain's tags travel in its environment tree

#### erd

- A box moves out of the way of a line it does not join

#### errors

- written-raise rule ported from fix/r522-732922-1
- A refusal raised by a cast, a UDF or in a later batch is told in its words
- A cast's error is told in its words only where it is a refusal by name

#### federation

- An empty answer is believed the second time
- A kept copy is judged by what it holds; probe and group read keep no position
- A landed copy's place digests the secret references its source is read with
- A redirect's error told by its statement's text alone
- A code host's foreign table is never ANALYZEd

#### freshness

- A table may override its source's freshness guarantee

#### gds

- gds.graph.project takes a graph session's own labels and types
- Hold a model relationship once where only the session maps its read

#### glossary

- A computed column is tagged, typed, claimed and resolved as any column is

#### governance

- A tag rule on a computed column masks or hides it
- A computed column is judged by its name in validation
- Writes answer supplied values, calls and joined columns as reads do
- Upserts without a list, and RETURNING beside another source, read as written
- A conflict update writes a supplied column into itself, and RETURNING names what it computes

#### graph

- A fault after a model write says the model part is kept; the no-script line sits in the actions row
- The page says a failed statement's model part is kept
- Undo a failed statement in the state it ran in; the 500 body is the stream's
- Undoing a statement that left the indexes as they were asks nothing of the store
- A dropped relationship is a UNION ALL part of its own
- A node of no label a WITH carries is read type by type, each type joined to its own relationships
- Rows of one type named by place, read apart from earlier labels, and after a WHERE or a second WITH
- A hop no relationship can be matches no row, never a held key compared with an untyped null

#### graph-session

- A read failing on a stale worker copy is read again

#### graphql

- A role with no record is refused a capability check

#### hot

- Money is its number and JSON its text on every surface, held or read
- The rows held of a money are money, and an OPTIONAL's literal is its number or JSON text
- A read the compiled adapter keeps on the engine holds no table for it

#### i18n

- Say why a decision on a found name was refused, in every language
- Text for dashboard.unknown_period in every locale
- Drop the translation memory entries for plural forms English does not have
- Record the English of serverErrors.environments.token_addresses_another in every translation memory

#### llm

- Hold newer OpenAI models to their published limits

#### looker

- Looker as an OpenAPI brand, its LookML metadata and System Activity history
- Views per model, timeframes and quoted columns read exactly, nullable answers named, egress-checked client

#### mcp

- A command may name a template for its result
- An unknown resource names its address through shown_address

#### model

- A reload that finds a new generated view writes its definition instead of failing at every check

#### money

- A projected money column is its number where the engine holds the source's text

#### motherduck

- The motherduck extension is installed before the sign-in starts the sync worker

#### mv

- One meaning of a request's time for every relation a statement reads
- A rule's tables read through a view are routed, kept and resolved as the statement's own
- Only a rule's view keeps a table at the place its definition names
- A materialized view's definition holds the versions of the sources it reads
- A bitemporal view's history survives a move of its sources; a held log's login is part of its place

#### neo4j

- The cancel of an ended request looks until Neo4j lists its statement

#### nl

- Accept a group-by's aggregated nodes column; tell a refused compile in GraphQL terms
- A refused group-by compile names its own columns and nodes, not another root
- Leave an argument-only table out of the breed question path
- Hold each example to the tables the job's selection names for it

#### orgs

- The status route answers the creator and the platform administrator

#### params

- A parameter's values are read as the statement governed them
- A parameter's values read under their own record, a rule's relations as governed
- A parameter's values read under the org's caps, no further than the calls cap

#### pgwire

- A JSON column an engine returns as text is described as JSON
- A jsonb registered as json is json read straight from its source too
- A PostgreSQL engine's jsonb is told and sent as json where registered so
- Keep a served plan only when its callers share it
- A two-step write computes its RETURNING over the rows served, and a SET names its column alone
- A computed RETURNING item reads a column with no value by its registered type
- A two-step write reads its comment's values, and a keyword it returns by its name
- A write across sources names no session user its source does not answer
- A two-step write tells no database, schema or user its source does not answer
- A write split over two sources keeps the caller's parameters in place

#### polly

- Answer actions: Retry, Edit and resend, Open in editor, Insert at cursor
- Answer actions reach every reader and keep the cursor
- follow-up chips on the input after each answer
- The model's blocks go back with only the fields it sent
- Tools offer the term relationship types that exist, with their meanings
- A chat outlives a page change; she finds views and computed columns; her plan keeps up

#### powerbi

- Register the service principal token; list the Power BI hosts and registry read

#### registration

- Name each table's embedding estimate under its columns
- Estimate reads queued and kept, applications not counted, rate of finished runs
- A count says whether it was bounded at the bound it read with

#### release

- A requirement id in lower case is taken out of the notes too

#### replicas

- A copy that still answers is kept, whether it expires or not

#### router

- Send split_part to the engine where a source has none; keep like names apart
- Name the computed column a source has no exact form of before the construct inside it

#### rust

- The runtime's fork tests fork in a process of their own

#### search

- A streamed search whose request time ends closes with its error message
- A search made before the link views first build is answered

#### security

- The statement DuckDB ran ends outside its values; provisa_raise read where the statement writes its mark
- Read an engine raise only at its opening; whole sentences for attached databases; ClickHouse kinds by code
- A constant raise reads no row; DuckDB conflict sentences whole
- throwIf message read by argument; whole sentences tightened; DuckDB commit key
- A role's raise honoured only where its statement is known; Trino and ClickHouse marks read where the statement writes them
- A column rule with a mask of its own no longer fails the build

#### sparql

- Only a money column is written as money; an unsized numeric keeps its digits
- Read EXISTS, NOT EXISTS and MINUS wherever SPARQL puts them
- A variable only an OPTIONAL binds is an EXISTS pattern's own where unbound
- An EXISTS over a session edge reads the session relation
- A statement the pipeline refuses is logged with its SQL
- An EXISTS of the group's own triples is decided, not read
- A glossary moved before the first look ends kept reads; only a production read names the version they are planned under
- Read a typed form as Starlette does; bound the glossary read
- An OPTIONAL no table of the subject can match leaves its variables unbound
- First queries at once no longer break the parser until a restart

#### sql

- The names a counted nested read reads by are held from source columns

#### time-travel

- Judge every value a row rule compares an instant's ids with
- Judge an id a row rule reads through a subquery or CASE
- Read an ontology id in a row rule by its numbering
- Read a value of no known source by all it may hold
- Read a qualified name by everything it may name

#### trace

- An export cut short by its deadline says what the collector refused it for

#### trace-scope

- A read is kept by the windows its request was served while they are read again

#### traces

- Land the traces source dark: no picker entry until its form

#### transpiler

- An ordered array_agg answers on ClickHouse
- A pg_catalog array_agg of an order and a FILTER on ClickHouse
- Reshaping forms kept in the semantic text and in shape digests
- A list past the driver limit is written in the statement
- SQL Server binds 2098 values beside its statement
- SQL Server binds 2097 values to a statement
- A keyword is written so that an engine reads the keyword
- A writer registered for DuckDB later is still read
- A DuckDB macro named with its schema is written out too
- A macro in a schema of the source is its own, and a clock written as a call reads the zone

#### trino

- A statement refused through the Flight proxy is a 400, as on every engine
- A Trino source is read live through a built-in Rust code source
- Discover a Trino source's tables over Trino's client protocol
- A catalog-only Trino source reads a table name held in two schemas

#### ui

- Review and create a suggested MDM mapping from a discovery run
- A system left out of an MDM mapping is one mapped to no table
- Page the suggested mapping and refresh the tables it creates
- The template's columns use the standard TagsInput
- Admin Dashboard at a glance: needs attention, health tiles, model and use cards
- Dashboard period switch beside the description, under the Admin header
- Panel commands float over their panel
- The result grid commands stand under its column headers
- Polly's starter suggestions fit the page
- Inline Polly on the SQL editor, its errors and result columns
- Grid commands over the header corner; touch and canvas rules
- A starter question on every list page
- Inline Polly offered from beside her panel, not from the grid; translations
- Inline Polly asks an error about the whole text, keeps focus, never strands a confirm
- Inline Polly status beside, not inside, the panel's chat gate
- A relationship pill dropped on a Cypher result joins its relationships
- Found names tab draws the count strip on its filter line
- The found names list has a filter, status counts and an empty state
- The found names list has a filter, status counts and an empty state
- The old Ask page is gone; its Polly hint is on the agent page
- The old Ask page is gone; its Polly hint is on the agent page
- Sparkle guard lists inline Polly as an AI control
- Ask your data is listed among the commands, and its page gives the answer its room
- Number inputs take both separators from the page's language
- Only the language's decimal separator marks decimals in number inputs
- SideFold bar hint through Tip, not a native title
- An agent's roles read as every role list does, and a loading tab shows the moving loader clear of the tab bar
- The agent's roles field holds its own form cell
- Provisa spinner registered as the theme Loader type
- Provisa spinner arc long enough to clear the stem
- The inline Polly box stays in view of a long query
- Small loaders are the standard spinner, medium and larger the Provisa one
- The graph says whose sources its Sources are

#### ui-test

- Pass editorViewRef in the profile Download JSON test
- Drop duplicate editorViewRef prop that broke tsc in the image build

#### views

- Reshaped and FROM-item reads of a view judged for the reader
- A reshape through a CTE, a join or a view it reads told apart
- A row rule held on each read of a table in a stored view
- One relationship filter holds one read a command is given
- Each read of a table counted, and a relationship held to its own call
- A star that renames or replaces columns names none a history is filtered by
- An item of several columns leaves no output known by its name
- A select item is one column only where every part of it is known to be
- The literals, slices and extension functions a select item may hold are known

#### writes

- A refused write's sources told without an f-string the SQL guard reads as text

#### General

- A write is seen by the next read of a hot table on every worker
- A table Redis had no room to mark is promoted by a later read
- A write to a table held hot is sent to its source
- A buffered write is not measured against the redirect threshold
- Only a read the engine runs makes a small table hot
- Rows held in memory name their columns in a statement sent to MariaDB
- A table held for the engine's joins ends no kept direct read
- Power BI discovery proposals, bi_proposals store, admin router, type wiring
- Power BI prose checked against its served schema; regenerated sourceTypes.json
- BIRelationship.cardinality may be None where unresolved
- A metric over a name a derived table answers to is checked at every table save

## v0.1.0-alpha.523

Released 2026-12-28.

### Changes

#### admin

- A source saved as it already is builds no model; the demo sources are one describe's
- The mutations pass-through asks the build for a stale model only
- A table saved as it is stored builds no model
- An unchanged save of a materialized view still builds the model

#### agents

- Define an agent as an object of the model
- Delete an agent's row in its own repository
- A grant reaches the roles that inherit it, and an invalid upload is answered
- Pass the consequences gate and reach the tag tools
- Answer an upload whose agent names an unset reference
- Offer agents to a person, and ask agent_rw of a load that changes one
- Give an agent a contract, checked when it is saved
- Two saves of a person's settings at once both succeed, and a YAML date is a default
- Keep an agent's results apart from how they are drawn
- Each agent has an address on the MCP server
- A text names a row by a value it holds, so that it follows the row
- Nothing at an agent's address reaches past its domains
- Write the figures of an agent's prose for a person
- The chat runs as an agent, and its results are versions
- The Agents page, an agent's page, and its form on the Commands page
- The agent page, its form and their tests; the texts in every language
- An agent that was read can be saved and previewed again, its read view shows its page and headings, and its form keeps an entry and its buttons on one line
- A read agent says why its blocks are not shown, and heads no empty list

#### api

- The leak probe tells every kept object's holders in two passes over the heap
- The leak probe's walk refuses an object the collector does not list
- The leak probe tells an object the collector lists no more, and not its own wait
- The leak probe reads what grew in one pass over the traced blocks

#### audit

- A replaced model's context goes with it, and a shared join side stays one tree

#### auth

- Personal access tokens carry their owner's entitlement lists
- A token outlasts a sign-in it does not rest on
- A token follows all its owner's sign-in says
- A changed setting leaves the last sign-in the last

#### bolt

- One index listing: the graph session's own and the full-text ones

#### cancel

- A statement its cancel did not reach is cancelled again until it ends

#### canvas

- Review fixes: registered names, quoting, metric splice, edit queue
- Metric card edits, scroll-aware canvas

#### chat

- An improvement request agreed to in a later message is about the answer that ran something

#### clickhouse

- Writes go as commands, ordered string_agg and the hub's update have a ClickHouse form
- A landing keeps no request's zone, and a governed update is never exchanged
- The unknown column refusal is not read as statement text

#### codesource

- Build Go and Rust code from its hashed copy only
- Vendor through the registry, hold the build to the lock

#### columns

- The listing attach names no driver of its own

#### commands

- A role's row cap bounds a composed command's final answer, after ordering
- An aggregate a translator writes by its name keeps the command rows capped
- A sample wrapper round a call stays standalone; stubs take capped
- The cap is lifted only where it is known to hold

#### compiler

- Each column reference is bound once
- A column renamed beside a merged join names its own table
- A FROM item column list names its first columns
- A scalar column has no fields; items named alike keep their aliases
- One name for each column a relation exposes
- One walk binds fields and columns; a relationship is found by its published columns
- The name of an item a statement sees is its row
- A table's column is read by the name it is stored under
- A write names a column by the name it is stored under
- A join is judged by the names its keys are published under
- A statement a surface built names each column as published
- Read a column by its stored name before its conventional one
- Read a write's own relations by the names it gives them
- Know the columns a star gives over a list of values
- Know what a query gives from its own list and bind a write within itself
- A column named as an item around it is that column
- Keep the alias an aggregate of a HAVING reads
- Know every name a select list gives its items
- A query's columns are known only where the statement names them
- A name the relation is not known to have is left to the engine
- Convert to API converts comma, CROSS, NATURAL, parenthesised and later RIGHT joins, conditions of two tables, left-joined junctions and aggregates over LEFT joins
- A junction joined for Convert to API is read by the relationship of its type alone; refusals name the clause at fault
- A negated condition of two tables is named by its node
- A view's build is told by the identity it is built as
- A junction left joined is refused with the spelling /data/sql runs
- types, quoted function names and TABLE are judged as PostgreSQL reads them
- An INSERT of values or of a query is served
- TABLE t is refused in each place a query stands
- RETURNING old and new read the target governed, on PostgreSQL
- A MERGE's join group led by a derived table is its source; a DELETE with no USING reads its target alone
- Old and new in any letter case are masked as the target
- Old and new read in steps as the plain route reads them
- Old and new read in steps by the names PostgreSQL folds
- A metric condition is also the WHERE where the result cannot change
- Keyed mark, literal casts, governance and call-site tests
- A view spec's metric filter is one SQL condition
- bind_fields reads each query's output columns once

#### config

- The watcher reloads nothing on a stamp read before its own write

#### control-plane

- A write of the model takes its stamp before any row, so two writers never deadlock
- An engine keeps no compiled statement of one org's schema

#### core

- Bound opening a control-plane connection
- The models load without the request deadline
- A coroutine waiting for a control-plane connection leaves its loop running
- A table's columns are written only where the gate is asked
- A background worker counts itself idle before its work is seen to end

#### cypher

- paths, searches, spanning trees and similarity by Neo4j's names
- gds.util.asNode over a call that answered no row
- Apoc paths walk the relationships of the graph session
- An apoc path of no named type takes what an untyped hop does
- auto-impute draws the graph session's relationships
- An imputed node is kept apart from a relationship whatever its label
- Session relationships are imputed by each two kinds of node
- An imputed read names only relationships held now, apart from a tagged row
- A branch of a UNION returns each node, relationship or path as one column, whatever its labels
- SQL-to-Cypher has no form for a RIGHT, FULL, NATURAL or parenthesised join, never a MATCH without it
- Virtual nodes and relationships drawn and marked on the Graph page
- A node grouped by after a WITH, and keys(), on PostgreSQL; values made by a statement in order
- A returned node beside an aggregate groups by the columns it reads
- A write WHERE refuses a virtual element or a path by name, as its context protocol asks
- A refusal an engine raises keeps its own words
- A replaced model's label maps go when the new model is in force
- A SQL join's Cypher reads each column from its own MATCH variable
- Convert to API's Cypher answers a row per LEFT joined row, and groups as the SQL does
- A UNION in a graph session keeps each node, relationship and path once
- Size the grammar's packrat cache to hold a nested literal's parse
- An optional hop no relationship joins binds null, not an engine error
- A path an optional match did not find reads as null everywhere

#### demo

- The roles imported from Hasura hold no chat
- The start-here demo identifies a customer by email, as the standard demo does

#### demos

- Open a sandbox from a kept replica its template still answers from
- demo-bundles builds every published demo older than its last change, on each push and nightly

#### deploy

- A rollback runs again from any stage; a release restarts the front door on the tag's proxy.py

#### engine

- An attach replaced under an open result is kept until it ends
- The alias check raises no statement-like text; the pool-cap fakes carry the alias map

#### entities

- Keep hub and row keys in tables of their own
- The org's store gives each linked row its key too
- Row keys are settled as the rows resolve
- A scan status names the kind of failure where one line of it is repeated
- Mentions and row keys follow the rows they are held for
- The links and keys of a domain follow what feeds it
- + Entity on the Entities page starts from a term
- The record view tells a source row by its random key
- The term picker within the list, link and panel standards
- A refused term's link takes the panel from the term picker
- A term created from a link closes its form, and a refusal is told through client_value
- A record's two tables draw a page at a time
- A record's related records open on the record
- First builds count only the views their refresh built
- Trino changes the rows of its store in the store
- Serve each entity's golden record and relate it to its sources
- Answer an adoption with its relationships, and ground the demo customer email
- A shared table is made before the transaction that fills it
- A view registered again keeps the readers and masks a steward set
- A column named by its table loses the catalog of the store too
- Name the golden record's relationship to its hub for its own type
- A known entity wins over a model guess on the same words
- Any scanned row MENTIONS what its text names
- A text mentions the golden record a domain adopted
- Review the names found in text on the Entities page

#### entitlements

- A rebuilt model lets go the last one's masks and indexes
- Using an agent takes an entitlement to it

#### env

- Triggers travel in the model snapshot, so a merge, deploy, pull or undo keeps them
- One environment's write-throughs run one at a time
- Announce a write-through after its lock is released

#### environments

- A preview says when applying it needs the right to define an agent
- Tell a preview's agent note as a refusal is told

#### ephemeral

- A model type with a matched session node at an end is the session's

#### erd

- The entity box control and the line choice follow the UI rules
- Polly's rows for the ERD by who may open Explore, the entity tables read by the catalog's scope, the rights cases of the scenario
- The Favorites star stays beside the Layout menu however the bar wraps
- An entity focused is drawn whatever the domain filter leaves unticked, + Entity keeps its place
- Entities' View ERD icon follows + Entity, the layout spec measures the header's last command
- The automatic layout packs entities with domains, as peers
- Boxes too near each other share the move that parts them
- An ERD opened on a withdrawn item draws it, and the pointer shows over what opens
- An opened withdrawn item stays reached while its two reads disagree; page and entity tests

#### errors

- Tell an error once, a statement's own as it is, a domain by its name
- Tell a source's words only where they are its connection's or the statement's
- Read a statement's names in whatever case it is written
- Give an error's condition with its SQLSTATE on every path
- Tell a refusal of the server state, and one by name, in its own words
- A type is told by its name alone
- An error of memory is told by its condition alone
- The error mark's key starts with a letter, so ClickHouse always tells a refusal
- A value its registered size does not hold is refused by name again
- An error of the connection is told in fixed words
- A type and a constraint are told in one spelling
- An error of a customer's JDBC driver is told, not lost to a TypeError
- A kept read's failure is told as Python's own path tells it
- A failed statement of a file has a class of its own
- Libpq out of memory for an answer is told as such; the nightly reads wait for what they rest on
- Tell each refusal by name a form raises over a row
- Tell a raised sentence whole under one SQLSTATE
- Tell a value DuckDB could not convert in one sentence
- Read nothing from the text of a DuckDB conversion error
- Tell a failed statement in words no unserved row chooses
- One text for each SQLSTATE of a value told to a role
- A graph read's stats need query_development; groups led back to are told
- A role held by no record is refused the stats too
- Exasol code kept once told; width_bucket 2201G raises told in their words

#### events

- A changed cache_ttl moves the running poll job; a deleted source fails no other build

#### favorites

- An ERD is a favorite, kept as it stands and opened as it was left
- A reload keeps what the reader changed since, and a generated line keeps its panel
- A 2D or 3D graph is a favorite, kept as it stands and opened as it was left
- A graph's favorite drops its own link parameter

#### federation

- Read YugabyteDB and Greenplum live through the PostgreSQL connectors
- Fork pool cap refused at save; large-table and ctid proofs
- YugabyteDB foreign tables ANALYZEd by random sampling, not TABLESAMPLE

#### flight

- The relay and the LISTEN thread keep working past 1024 descriptors

#### freshness

- The crate depends on pgexec as bind does; its python feature turns on pyo3 only

#### glossary

- A generated relationship makes no column a key in the term form
- A term edge names no entity edge; graph names stay readable
- The glossary says what things mean, the tables say how they connect
- Long names in a term's table relationships break at their underscores

#### graph

- A drop reads short labels as the server does and keeps virtual relationships

#### http

- A kept read waits for its source's connection, and a pass to Python says why

#### i18n

- Translation memory for sqlResultsPanel.sortByCol
- The Found names review in every language
- The canvas card's alias label in every language

#### kept-reads

- What changes of one source ends that source's kept reads alone

#### library

- A document's terms draw a page at a time

#### mcp

- Tool definitions fit the budget; a metric's grant is read by its one rule
- propose_fakes keeps its tested guidance
- The MCP server status answers when the server is given a set of roles; an agent page says no model is set up to who may not read why

#### metrics

- A metric's Group by is remembered for each metric

#### mv

- Name the columns of a view a stored view reads as its build does
- Read a stored view's column names as its build does
- Read a join in parentheses, and a name an item before it has, whole
- Place a name by what an item or a column list calls it
- Read a relation by its own name where an engine gives that name a meaning
- A stored view's star and its row conditions are read column by column
- An aggregate of a HAVING tests the relation it names
- What a HAVING's aggregate filters by is of the relation it names
- A stored view's row conditions are read by the column itself, whatever names it
- A select item is of what every query inside it gives
- Every form of query is read with the clauses beside it
- Every name of a stored view's definition is read or counted
- A condition in a clause is one the rows of a view are chosen by
- Declare mv_build_state.log_since in schema.sql

#### nl

- How an answer was reached, beside it
- No resolved role constant in a rule shown for several roles
- POST /query/nl asks for query_development
- Any answer with a numeric column can be a chart
- Read a question with the ontology terms it means
- Name a term as used only where its data was read
- Chart key-name words are cased by the naming authority
- Ask your data's examples come from the model
- The example questions leave room for a model that reasons first
- Example questions read a metric grant through role_sees_metric

#### otel

- No span is dropped when many end at once
- A wait past any deadline ends an export's tries; no gRPC client import
- A direct bulk load's execute stage names its source's system

#### pgwire

- The two-step list names only relations it shows, unnamed items stay unnamed
- The two-step list names no relation by its schema
- Binary results with no values, nothing of a refused batch kept
- A cursor over what is no query and an interval's fields answer as PostgreSQL does
- A cursor body DuckDB's parser does not read goes to the pipeline

#### pipeline

- An expression where a statement stands is a syntax error

#### polly

- Navigate runs nothing on pages only the user runs
- A press on a page only the user runs waits for their yes
- An answer whose client left stops its lookups, and each tool's end marks its own call
- Independent parts of a request run at once, each shown
- The plan shows each part's own time and rows
- Helpers are counted and ended one at a time
- Polly states what her helpers found
- A press of any Run, Send or Execute waits for the person's yes, and a question for the MCP explorer opens unsent
- OpenAI models that call tools only through the Responses API work
- Reshape a result on the grid's own controls; read_screen tells a sample
- The grid's mark decides a press is no change, on pages that declare every press

#### release

- Publish the extension packages the dry run built
- pg-ext dry run, 5-day retention, nightly packages its alpha
- pg-ext PyPI job reads the dry run; every artifact a publish takes kept 5 days
- Notarize reads its unnotarized DMGs with actions: read

#### replicas

- The reader's statements have one shape for any number of replicas
- Rebuild a kept copy the model outgrew, under the model that asked
- Reconcile a kept copy by what stands in the store

#### requests

- Ask for a wrong or missing answer to be fixed at its source
- The Requests page shows, accepts, refers and declines improvement requests
- An improvement request's form fields follow the form and time rules
- Send request on a draft waits for the person's yes when Polly presses it

#### rest

- A query parameter of the OpenAPI document states its one type, never null
- A command read typed in by hand sends only what was typed

#### rust

- Clear the build's warnings and fail CI on a new one

#### security

- The encoders' own refusals are told as Provisa's and quote no value
- A file DuckDB's configuration keeps a statement from is told as that
- An unparsed statement of Provisa's own says where on ClickHouse
- Never tell a type for a conversion failure on any engine
- A missing grant is told as a permission refusal on MySQL, SQL Server and Oracle

#### setup

- A setup whose build fails leaves the deployment still to be set up, and can be run again
- A setup the environment configures is run again after a failed build too

#### source_watch

- A stopped worker starts no watch until its shutdown has ended
- A start reopens the watching a raised shutdown left stopped

#### sources

- One reach function, LIVE / PUSH / PULL per type per engine
- LIVE / PUSH / PULL in the picker and source form; no freshness for PUSH
- A pushed type drops freshness on a type switch; cadence keeps -1; RSS poll interval says what it governs
- The source form asks the server of the type a picker entry registers as

#### sparql

- Push ORDER BY into a SPARQL table query, and its LIMIT with it
- An ORDER BY ordinal after a star and an output name in another case are not pushed
- Parse SPARQL outside the process-wide packrat cache
- An OPTIONAL relationship of several types is one OPTIONAL holding a UNION
- Refuse an OPTIONAL holding a UNION joined by what may be unbound
- First queries at once no longer break the parser until a restart

#### sql

- The Canvas reads and edits the SQL statement on the server
- The Canvas tells a parse error through client_text

#### sql-canvas

- Head a card with the table's readable name and its alias apart
- Show the card's table name where the object-link guard reads it

#### sql-to-api

- Provisa's shaped and plain GraphQL SQL converts back to its query on every surface
- A shaped list or to-one column reads under its served name with no alias

#### sqliteexec

- A kept connection drops its statement's progress handler

#### subscribe

- The table stream is checked against its owner
- A closed table stream lets go of what it holds at once

#### tables

- The tag menu writes tag:NAME into the filter box

#### test-compose

- Greenplum is healthy only after its restart with the opened pg_hba.conf
- Greenplum's healthcheck connects to testdb, created after the restart

#### transpiler

- A BC timestamp array element keeps its era

#### ui

- The chat page explains a call to query developers alone, and an address is read as the server reads it
- The golden record and its source records are tables
- One filter, then pills: To review is a pill on Data Products and the Ontology
- The filter line keeps clear of the title with every pill counted
- Ontology, Context Health and Lineage carry no page title
- A count on Context Health's cards is always drawn whole
- Unwritten examples say so in their own place
- The data address test keeps sessionToken's other exports in its mock
- A Log files source is for a log of no database
- The note on a database's log ends in its links; a value read among a form's fields has no margin
- SQL Explorer's star and actions check an empty statement on the press
- A server that is starting is told in words on every page, and reads are sent again
- A Kaggle source opens its setup once created, as every type does
- The Entities page reads the entity its address names through useDetailParam's module
- The opening time in a server's sentence is formatted in timeWords, with every other time
- Define a source's table in Register tables
- A product's graph keeps Related tables inline and expanded
- A preset chosen in a product's expanded graph keeps Related tables
- The SQL page Canvas shows the SQL and edits it through the server
- A Canvas join line runs from the left card to the right one
- Polly hints, a sparkle not a toast
- The hint request leads the suggestions before the first message
- Polly hints switch in the form layout of the profile
- Polly hints end with the page and the session; result known by content
- An open term's dialog survives an address change; golden link test names the table link
- TM keys for the SQL Canvas carry the locale prefix; Canvas reads stand as no-table writes
- The question guide says synonyms and business terms work
- A Canvas join type is editable, and removing the last table blanks the SQL
- The source picker scrolls its list alone, the filter and pills pinned
- Query it offers Cypher and SPARQL through an entity link view
- A click on an action in an open (...) menu is not lost when the row widens
- A held (...) menu lays its row out again once released after its buttons change
- A dropped label joins every result label one hop away
- The RSS poll interval help links its docs section
- The Polly hints help links its docs section
- Found names list draws the count strip and EmptyState
- The found names list has a filter, status counts and an empty state
- A completion loading at blur never opens; polly spec picks from the Domain list

#### writes

- A list of columns on a reference to the statement's own CTE is carried

#### General

- Know Provisa's own error by its keyed mark alone
- Say what kind of value a database refused, of DuckDB's JSON too
- A form's raise refused as it is read is told as the error; its key is registered for redaction
- Every result a form is in is named on every dialect but ClickHouse, and once
- A source too busy to be asked keeps what was known of its tables
- The load generator checks an answer's length without its timings
- A source too busy to be asked keeps what was known of its tables
- A read whose client left is not begun again by Python
- An engine read whose client left keeps the record Python writes of it
- A kept read whose client left keeps its audit rows
- A deploy removes the other architecture's connectors program as root
- Restore the change a test run reverted in 4487fc49b8
- A kept read line starts its threads off the request thread
- The boot lays its org schema out only on a stale layout stamp
- Keep the boot's role defaults; the reboot harness always kills its backend

## v0.1.0-alpha.522

Released 2026-12-25.

### Features

#### Audit Logging

- Maintainer 2026-12-14, relayed by another session (relates to).
    - Choose what a query does when its audit record cannot be saved
    - A command response that fails in the engine has its outcome in the log at Guaranteed
    - A statement that fails before its terminal has its outcome in the log at Guaranteed
    - The wait for a start is inside the request shield; a direct gRPC read commits its start alone
    - One org's audit store never touches another's, and a stop keeps denials whole
    - One unreadable or refused kept file holds up no other
    - Records a stop leaves are kept by a thread that waits on no store; each lands once
    - Asking a store whether it answers commits something; a folder is reported once
    - A batch is sent without copying its statement
    - Records are kept from the stop signal on; a killed commit and a deaf key service lose none

#### Chat UI

- Maintainer 2026-12-23.
    - Polly shows her plan for a request that needs several steps
    - The plan's last tick animates too, though the turn ends with it

#### Cypher Mutations

- Maintainer 2026-12-22 (relates to).
    - A graph session's write statements as a Cypher script
    - A session script replays every value and batch it was given
    - gds.pageRank.write and gds.wcc.write

#### Desktop Installation

- Maintainer 2026-12-22 (relates to issue #438).
    - A bare pip install provisa starts the demo; a missing extra is refused at use

#### GraphQL Response Streaming

- A GraphQL answer over HTTP is never held whole in memory (maintainer 2026-12-10, amended the same day: the cursor is streamed out per root field, in place of the first JSONL spool).
    - A deadline passed mid-stream ends the document, not the connection

#### Semantic Metrics

- Maintainer 2026-12-21 (relates to).
    - Every metric compiles at each model build
    - Refuse a metric that does not compile at every save
    - A metric refers to its table by name, matched by any of its names
    - A load's metric check and writes are one transaction; the refusals are said in every language

#### UI

- Maintainer 2026-12-04.
    - Convert to API converts a join along an approved relationship
    - A bare ORDER BY key of a join is the column selected under its name

### Changes

#### adapter

- A PostgreSQL read imports no other source's client library

#### admin

- A derived view's column listing knows the view's domain and alias
- A caller answered a table is answered its parameters

#### api

- REST and JSON:API serve an entity view under its alias, never its stored name
- A shape's proof lets the request's deadline through
- The leak probe's count answers every type, not the 60 most numerous

#### api-source

- Fill tables of a version no model holds are dropped
- Moved fill tables go once every worker holds the new version

#### audit

- A cached answer names every source the statement reads; rows held hot are named with when they were read
- gap-file locks taken in the deadline's shield; no requirement id in audit SQL
- The gap table's DDL names no requirement id
- An org's audit writer thread starts with its runtime, not with a request
- The wake test waits until the writer's queue says it sleeps
- Record every refused write as a denial
- A GraphQL request's row is its refused write's denial only when left to it
- A physical name is refused before governance is built

#### auth

- Open wire connections re-read outside directories within 5 s
- A directory re-read keeps what the credential decided
- An approval filter a view history cannot hold is denied
- Approval hook remember_s is a live operator setting
- Ask a directory for a validated token's groups
- The directory lookup's refusals name no server and lock nobody out
- The directory lookup reads the subject's own entry, whole and in time
- One directory lookup serves a subject's simultaneous requests
- A request that leaves before the lookup starts ends no other's
- A wire connection's held work follows its sign-in's current lists
- A sign-in read again keeps its lists, and held work follows its attributes
- What a token says of itself is no change of the person
- A sign-in read again holds what a new one would be given
- A running stream keeps the derived roles it was opened with in view
- A sign-in read again agrees with the token, the entry and the environment
- A sign-in read again agrees with the token's profile too

#### bench

- Load sweep compares its schedule's boundaries as offsets from the step's start
- Drop replica-kept, the pg engine pool keeps its connections
- --product-ref keeps none of the bench commit's own product files
- A plan bound and the same plan prepared are one shape
- Run Hasura from the v2.51.9-ce image
- setup-effort harness returns once no host address is tentative
- Hold an answer to the gate's size before its extensions

#### bolt

- Neo4j full-text indexes answered by Provisa's text search
- Relationship full-text indexes over junctions; Neo4j signatures on every surface
- List full-text indexes in an empty graph session; e2e embeds its tagged column
- Read a full-text node index's rows under the node's variable
- A model node keeps its registered id beside a graph session, as over HTTP

#### build

- Rename a new _encoders.so into place instead of copying over it
- The compiled build ignores what mypy finds in an imported stub

#### cache

- Reload hot: true tables when the model stamp moves
- A configured hot table that fails to load does not fail the rebuild

#### chat

- An emoji-only reply answers Polly's last question
- One reply emoji table for Polly and the picker

#### classification

- Every classification kind is a term in the ontology
- The Context Classification view carries each kind's term ids
- Kind terms written through the model store; sensitive kinds tag their term pii

#### clickhouse

- Read a statement as its tree says, never as clickhouse-connect guesses
- Read a Time64 and an interval of a minute or longer as PostgreSQL holds them
- Trino and pg_clickhouse turn the query condition cache off
- The DSN options live with the driver owner; review the catalog DDL

#### cloud

- A release slot carries the site's org base domain and public address
- One deployment encryption key outside the VMs
- Patch arms check the deployment key; fingerprint read is positive
- Watch a suspend until the VM is down, and let only visitors keep it awake

#### codehost

- A cancelled residual read stops its statement on the host

#### codesource

- A direct code-source read stops at the request's deadline
- A code source's kept answers, sidecar and worker are of the credential it reads with

#### columns

- The check of the sources' column types runs after a build's pass, once at a time, and reads an OpenAPI table's from its spec

#### commands

- provisa.create_view, update_view, remove_view

#### compiler

- A metric is laid on its semantic table, never the Class table of the same name
- Action relation ids in their own range below Class ids
- A metric is laid on its semantic table, never the Class table of the same name
- Name a table by its catalog where its schema.table names another table
- Join of two same-named tables of different schemas reads each by its own name
- Table names in column references compare as PostgreSQL compares them
- A reference to an unquoted name in FROM is not quoted past it
- A MERGE names its columns by where each stands
- Each column reference is bound over one walk of the statement
- A MERGE reads only the relations it names
- A view's parameter is read where the statement around it uses its alias
- One rule for the columns a join gives; a mutation returns what its answer selects
- One rule for every relation of a statement

#### config

- The config upload applies the file as read after its reload

#### conformance

- Drop psycopg TestTimeTz::test_load_copy from the expected-failure list
- The MonetDB and Db2 legs dial the ports docker-compose.test.yml now publishes
- Drop 27 psycopg COPY TO STDOUT tests that now pass from the expected-failure list

#### context-health

- Name the draft terms each waiting relationship waits on

#### core

- Move out of reading_lines description into a comment

#### cypher

- Refuse a call to a function Cypher does not have, by name
- Refuse an unknown member of Cypher's own namespaces; relationship() kept
- A session write answers rows keyed by return name, drawn
- A session write answers its rest read's graph_columns as it answers them
- A statement read inside another names its own union of every relationship
- A number JSON cannot carry is refused by its registered type, on every Cypher HTTP route
- A money property is not read as a decimal; embed() follows its model's registration
- id(n) is the node number in every form and position
- A read after a write joins a session node by its key
- The read of the nodes a number can be of is governed as a tree
- gds.util.asNodes answers a role with a row limit
- id(n) in the WHERE of a governed write
- An OPTIONAL MATCH's WHERE reads the relationship between nodes matched before it
- An OPTIONAL MATCH's parts relate tables along registered relationships alone
- The GDS centrality and community algorithms
- A clustering coefficient refuses a count triangleCount left out
- A written score reaches a node read by its source's own driver
- id(n) compared with a value made from an UNWIND's finds its node
- A label test on an open end runs on the PostgreSQL engine
- Keep a read whose text writes a decimal or a date without failing it
- A governed statement's label list is read on PostgreSQL too
- A list parameter of IN answers on every source and engine
- A list of UUIDs and one of whole and fractional numbers answer IN
- A write's WHERE reads a list too

#### data-products

- Offers only on a live product

#### deadline

- No connection goes back to its pool while a cancel sent for it is on its way

#### delivery

- A release is cut only when its own cloud deploy would not be refused
- The cut gate names a fix's own commits, not the ones its landing brought along

#### demo

- Read a template entity status once its build in progress ends
- Affirmation views round a numeric, not a double
- Starthere declares ASKED_ABOUT, as the standard demo does
- A demo template is exported and opened with its views built
- A template lacking a bitemporal view's finished build is not exported
- No template state is read for a demo with no built views

#### demo-walk

- Print first and second open time per demo and the slowest

#### demos

- Region stores stored as written; a release walks its tag's demos
- Banksecrecy explains the regulation it kept as a document, adds none
- A template's seed is written once its after-answer pass has run
- Realcustomers carries its context now that it is published
- A demo that does not open says what the tier raised; a deleted org's sources are watched no more
- No rule-change build of an entity view as a sandbox opens

#### deploy

- The commerce arm is named in deploy-cloud.sh usage; the test reads the usage
- startup_stopped_at_stack matches the journal locally, not with grep -q on the node
- A release wakes and holds its slot pair before any ssh
- Ui and commerce arms check the deployment key before recreating

#### deploy-cloud

- Mount the private plugin on a release slot so a recreate keeps it

#### discovery

- Check against the data what would start selected
- A foreign key of several columns is one proposal, and each row badges its check
- A registered column named with a comma stops no run, and a junction row says its legs on hover

#### docs

- Pip quick start installs provisa[embedded,demo] in a python3.12 venv

#### duckdb

- run_sync reads its column types before its result is open

#### encoders

- Read a CockroachDB numeric written with an exponent

#### entities

- Entity views have no scheduler of their own; grants follow the role set
- A steward's refresh never answers a view it did not build as built
- A role a steward removed from an entity view stays removed
- Record an entity view's granted roles through the model store
- An entity view's generate takes the whole the view processor passes
- Record an entity view's granted roles through the consequences gate
- cross-reference adapter in the entity edit form and Context Health
- Refused cross-reference rows leave out system and derived tables; governed-read tests
- The hub reaches its sources
- An entity view's generate takes the whole the view processor passes
- A refresh builds on the model it stored
- The cross-reference section is named in the Entities page row; recapture the resolution setup with the refused-row filter
- Entity machinery columns are technical
- Record an entity view's source tags through the consequences gate
- Hold hub, values and kept text values to their source columns
- Show hub and values rows only of sources read whole
- Record sources from the model store; tests follow names held per source
- Held rule for every role; found names judged by recorded texts
- A scan records the text its found names came from; meta-role hub names
- One decision for who sees an entity value
- An alias's name is recorded under every column it is read from
- An entity's sources are recorded with its views, and a value is folded by the aliases its role is shown
- Record a built-in entity's texts with its views
- Name the source of an alias-given name, and match foreign keys through aliases
- Serve a hub row without its name fields to a role not reading its source
- A clone keeps whether a found name's text is known
- An entity's links are replaced in one step on every store
- The ClickHouse step is written as trees and sent as commands
- A cancelled waiter leaves the first builds; no write server for a sandbox's declared source
- A table relationship is an entity edge by itself
- The record view's strings in every locale
- The related graph keeps its width in a narrow panel
- An entity chosen on the map opens its detail, with Find a record
- Entity views registered before the grant record sync on upgrade
- Trino changes the rows of its store in the store
- A shared table is made before the transaction that fills it
- A column named by its table loses the catalog of the store too
- The conflicts of a resolution are listed by equality, as Trino plans

#### environments

- A review asks the touched domains' stewards on the git host

#### ephemeral

- Hold a model node's undeclared property in the graph session
- Write a governed SET by key when it reads a held property

#### erd

- A click on Explore's schema ERD opens the item's panel, and a line's card says its relationship
- The hovered line's card reads a straight line's points without failing, and clears its arrow
- Say a relationship's state on its card, and open every item clicked

#### errors

- Word a source's error the same on every path
- An error of memory, of a connection and of a kept read is told in fixed words
- What main corrected after wording a source's errors

#### events

- A push listener whose source moved starts again at the new place
- A listener records the model stamp read before its rows

#### export

- The export roots a metric-grounded term by a published table

#### favorites

- The public visitor of an org keeps no favorites

#### federation

- Shared engine views and drops take their turn
- An engine catalog records the source rows it was made from
- Every engine attach names the source rows it is made from
- A SQLAlchemy engine stream invalidates a connection a cancel was sent for
- A table the engine never attaches keeps no earlier walk's refusal
- Renew of the ADBC pool counts inside the shield; tests model state
- Judge a replica's fit against the model on every worker
- A pending build's model stamp says nothing of the standing copy
- A table's key column is read under a keyed mark
- An attach of a code source reading as another account is made again

#### flight

- The relay and the LISTEN thread keep working past 1024 descriptors

#### front-door

- Only a visitor's waking page wakes the coordinator

#### glossary

- A metric grounds the term it measures
- A term shows the metrics that measure it
- Keep a term in service through the consequences gate
- natural_language flows from a Property term to its text columns
- text-type check reads on every control-plane dialect; demo test tags a non-flowing term tag
- A technical column keeps no ref on a system table
- The term list says what each term is grounded to and its relationships

#### governance

- The steps of a kept write carry its approval
- Judge an alias by every column its relation exposes
- A write reads its columns as a SELECT does
- A write's names are judged where its relations are known
- The session-value mark is keyed as every trusted mark is

#### gql

- A node hops from a label the graph session adds as from its own
- One id and every label of a node a session label names, however read
- The ends of a typed hop from a session label keep their _id

#### graph

- A node has the same properties wherever a statement returns it
- A hop from a node of no label is read type by type, never refused as a join of unrelated tables
- The type a stage reads a node as ends with its WITH
- A hover card goes where it was placed in a right-to-left page too
- A frame's star checks an empty query on the press

#### graph_analytics

- Gds graph catalog, pageRank and wcc (stream, stats, mutate)
- Keys of yielded maps, asNode over any label, session and compound-key nodes
- The node asNode answers has the id a MATCH gives it, over Bolt too
- asNode reads its nodes in a form PostgreSQL takes

#### graphql

- Explorer shows only the checked domains; per-domain schema keeps Class bindings
- No domain checked asks for the role whole schema
- A DIRECT read over HTTP GraphQL ends at the plan's output-row ceiling
- A streamed root refused past its first rows names its code
- Every /data/graphql answer carries its prep, query, audit and stats times; the explorer shows them beside the round trip
- A document error is answered with its timings too, so the explorer shows its errors beside them

#### grpc

- A DIRECT read ends at the plan's output-row ceiling

#### http-graphql

- A kept read reads every value root before the first byte
- A source whose Python driver runs a kept read is asked for no lender
- A MySQL-family read is kept again, through its Rust driver
- The MySQL Rust driver names its pool to a kept read
- A field whose named tables are unknown stays Python's
- A stale shared count lapses after its window; save loop proven in a server
- Role rates lose no request on a failed save, count a refund once, save from any load
- On a hosted deployment a read under an org plan stays Python's
- The push wiring's slot notes end no kept read
- A replica read is kept only with the facts to judge it by
- The notices name the lock in force; tests of kept replica reads run apart from the index schedule
- The mark of a kept field's stats is a uuid, not a made secret

#### http-sql

- Serve cached hits, keep NaN, share session parameters, end the span in its org

#### i18n

- Text for data_product.offer.product_not_live in every locale
- reply_emoji.json is the English of chatPanel.replyEmoji for parity, locale-diff and the TM

#### import

- Every apply is answered its text proposals, sampled together
- The import page lists the text proposals of an apply; docs
- The text proposals' filter finds every text a row shows; pins and empty state in the modal guard

#### ingest

- Subscriptions follow commit order; a COPY whose rows may remain is followed as a write

#### library

- Steward correction API, AI-models setting tests, UI guards
- PDF structure eval set and rules-vs-model script
- Plain text reading profile from the org model
- PDF reading meets the guards
- Name a cited tag's target as a user knows it, link a column to its row
- Mark a cited command column on its command, name a cited row rule by its table and role
- Read and correct a plain text's reading profile in the UI
- Say what came of a document's terms and list them
- Say that a document's terms are being looked for, and clip no state

#### lineage

- statement-local steps are no shared federation nodes
- Statement Lineage refuses a statement it cannot trace

#### llm

- Send each OpenAI model the output limit and tool settings it takes

#### logs

- A logs source of many logs in the form, its docs and the live Snowflake test
- A preview belongs to the log it read; the live test reads the history from its start
- An answer tells a log's error through client_text; no system source is named
- The check of a log follows what its source says of it now
- The replica of an attached log is not retired by a build of the model before it
- The last record of a log is read once its file is quiet, with nothing written after it
- A log read as its source changes is read on, never made anew from the files left

#### mcp

- Status lists the tools the server registers
- Keep the catalog search index on the model it was built from
- Read the catalog search index of the model a search reads
- Polly's Cypher reads and writes the asking user's graph session
- run_cypher description within the tool-size budget

#### meta

- No requirement id inside the effective_column_tags view text
- No requirement id in the tag_assignments view text

#### metrics

- query_metric's filters is one condition, or refused
- A name's place in a metric's text is read by the literal reader's helper

#### mv

- Record a refresh that fails after writing as no build
- Read bitemporal views under the reader's input rules
- The view relationship gate counts the entities' generated relationships
- A stopping process releases the view build claims it holds
- A view's definition row is written with its registration, before the build reads its stamp
- A rebuild waits for the claim another refresh holds on its view
- A view's definition row follows the view when it is redefined
- A history grouped by what a row rule reads is filtered by it
- A history is read by the definition its versions were built from
- A kept history's read is told its business key
- A kept history has one output of each name, and a new build follows the last
- Every output of a grouped history has a name
- Declare mv_build_state.log_since in schema.sql

#### nl

- Each branch of a question says how long its query ran and its route

#### otel

- Span processing off the request path; traces land without a collector
- Merge the native trace lane on every engine
- request-span tests read the SDK's spans with the recorder off; recorded events redacted in the records module
- The recorded spans' drain is stopped at exit, before the interpreter finalizes
- Texts say traces are kept without a collector, and which relationships have a full-text index
- A direct read's span names its source's system

#### packaging

- Relock the airgap mirror lock after the pypdf bump

#### perf

- What a hand-worked test shows wrong in the DuckDB read figures

#### pgwire

- COPY TO STDOUT declares its columns and sends a row per CopyData
- The served database in front of a schema names the model table
- Describe of a comment-only statement is PostgreSQL's empty query
- Bind a written moment only where its source reads it alike
- Bind a ClickHouse date as Date32, and only on the days Date holds
- Judge a moment by the engine that compares it too
- Bind a date on the ClickHouse engine strictly inside Date32's days
- Bind a moment only on an engine proven to compare it as its text
- Keep every PostgreSQL moment in the text on the ClickHouse engine
- Judge a moment by its type name and its engine product
- Key ClickHouse by what runs; an untyped source fails every path
- A DuckDB engine on a MotherDuck store binds no moment; ClickHouse judged by its built runtime
- approval_asked is required on every plan and never kept
- A cursor's refused statement is answered 0A000, as every statement is

#### pgwire tests

- The stand-in states hold the org the deployment serves

#### pins

- per-user pin store, PinButton, My pins, SQL Explorer pinning
- Kind and target are checked by the repository, not table constraints
- Keep pins under the dev identity when sign-in is off

#### pipeline

- One rule for which statements are served, on every SQL surface
- A PIVOT statement in a query's place meets the served-statement rule

#### polly

- avatars, emoji picker, Stop icon and queued prompts
- The Stop icon is borderless, as the toolbar rule asks
- The emoji picker is Polly's, so a dialog beneath her stays open
- A question what fake Polly would propose is answered, not asked
- Offer only the tools and actions the person's rights allow
- describe_role in the chat answers for the person, and page guidance follows rights
- Never send a reply without text back as empty content
- Resend no tool rounds across a role change, and only ids the vendor accepts
- Which commands exist is read from the server, and a CALL runs
- A command that changes data runs only once the person confirms it
- A statement she runs changes nothing
- A metric filter she writes changes nothing either
- Lookups one reply asks for run at the same time
- The bake-off reads the end of each lookup by its id

#### pools

- Every pool keeps its connections, closes idle ones after 600 s
- Closed connections are not counted idle; sweep and region stores follow the plane rule
- Kept pool logs under sqlalchemy.pool, not provisa
- A wait for a connection the request's deadline ended is its timeout

#### profiler

- A kind's term appears with its first confirmed column
- A kind term holding no column carries no pii

#### prose

- Warehouse varchar lengths from the catalog; an unlisted table fails naming the login

#### qdrant

- Every call of a write carries the request time limit

#### redaction

- A credential word in a URL path names no field
- Read URL path segments once per text
- A text hidden again costs what it cost the first time

#### redirect

- A saved file names its columns as the inline answer does

#### residency

- A failed refresh serves the old copy with a warning
- RSS fetches keep refusing; serve-old e2e on a PostgreSQL replica
- The replica facts answer as the read did, and the reader outlives a gone runtime
- A permission lands only on the record its read judged; the reader goes on past a failing org environment
- Number each published entry; grants and the reader compare it, not read_at; drop grant_old
- A warned permission on a failed build ends with its retry wait; the reader statements have a deadline
- The background reader publishes a new generation without moving the epoch; the first read that answers from it does
- A row-level read is recognized at its source's version
- A feed's failed refresh refuses its reads at once
- A read does not ask for a build that has just landed

#### rls

- A rule's table name is read as PostgreSQL folds it; a whole row and a column alias list on a registered table are refused
- A column alias list keeps its meaning where it is read
- Save and apply read a rule's qualifiers by one rule
- A schema-qualified qualifier still names a table governance aliased
- The table's name quoted in another case is refused as a whole row
- Rule names read the same at save and apply
- A quoted published name in another case reads; action names read lazily

#### schema

- New tables in _CREATE_ONLY, ALTERs for columns added later

#### scripts

- deploy_schema_types.py passes sqlglot ErrorLevel, not its name

#### search

- search_as leaves out a deleted source; a library answer names domains not set up yet
- Correct a misspelled name in a text search's question
- Name corrections in the command's description and the integration hits
- Correct only to names a reader sees in both entity views, never to an ordinary word of a longer name
- Key held names by the model in force, not the version counter alone
- Add each source to the end of the search list, score as a column
- The score column gives way beside an open row; the layout spec answers the columns the server sends
- A search whose request time is over leaves no deadline live

#### secrets

- Class graph_projections.graph as not searched on a secret's delete

#### security

- A view's SQL never leaks what the reader cannot read
- Withheld view definitions: EXPLAIN on routing, USING columns, published catalog lineage
- Judge a published role's views only when the catalog carries transform text

#### server

- The thread dump lists every thread, not the newest 100

#### sources

- An edited source's pool reopens from the stored source by the boot's one call

#### sparql

- An EXISTS reads its own constant object and the EXISTS inside it

#### sqlite

- Answer unnamed aggregates by the engine's names and leave its attach alone
- Open the file through SQLAlchemy's driver and take the shape digest from the tree
- A file's declared types are read once per statement
- A file is let go before its request hears the end

#### startup

- The first types a source gives its columns build no model again
- Recording a column's source type leaves the kept registry as it is
- Keeping a read asks its driver, and imports no other

#### store

- insert-if-absent upsert leaves a row a concurrent writer inserted

#### tags

- The views Provisa generates carry entity_links and library
- The derived tag filter is an icon opening a menu
- The tag filter follows the icon and tooltip rules
- A domain is a kind of object tags are for, on the Tags page and wherever tags go
- A table that requires parameters carries parameterized

#### tour

- A term step opens its term by name, past the list's first fifty
- A term step continuing on its page takes the page capability
- banksecrecy's Find terms step runs on a tier with the sandbox AI, and stops on a refused Start
- A step whose action cannot be done stops naming it
- A scan step opens Find terms by its deep link; a timed-out wait names its selector
- A stuck step shows the selector its wait timed out on beside its message
- The documentation page never offers or starts the tour

#### trace

- Every engine read is one execute stage with its statement

#### transpiler

- mod, to_date and to_timestamp on the MySQL family answer as PostgreSQL or are refused
- MySQL-family mod is strict and raises row by row; the mysql server joins the integration tests
- Timestamp array elements written as the scalar column writes them
- A pg_snapshot array is a list of its elements' text
- A geometry[] or geography[] column is a list of its elements' text
- A PostGIS array lands each element as its scalar lands
- The dates and UUIDs of a bound list are read on every dialect
- Mod reads every digit of a wide numeric literal on the MySQL family

#### ui

- One StatusBadge with an optional count, and its guard
- Entities is never in the domain selection
- A detail panel head never wraps; extra actions go to its (...) menu
- The term panel names the metric grounding it
- Admin rail in six groups
- Syncing "+ System" and Team "+ Invite" drawn by CreateButton
- Context rail in four groups
- No empty Polly rows, one avatar per run, parrot-head icon
- Tag pickers fit the window and scroll inside
- Parrot head legible at avatar size (18px, larger beak hook, eye clear of throat)
- A tag form keeps the citation picked in its popover
- Polly avatar back to the parrot emoji, md size, contrasting fill
- Lineage intro folds into a remembered collapsible, closed by default
- Animated working mark for Polly
- Status counts strip on Tables, Documents, glossary terms, Data Products, stewardship; guard
- Data Products status narrowing and filtered list memoized
- Create buttons read "+ Noun": "+ Offer", guard verbs next to the plus
- A draft with no offers says why in the shared EmptyState
- Lineage head carries Complete Lineage beside Statement Lineage; role pills bounded to three lines
- Prettify draws the broom; sparkle only on AI controls
- Entities is a domain you can view
- Report SQL field uses the shared SQL Explorer button
- TagChipMounts term fixture carries grounding_metrics
- ontologyImport term fixture carries grounding_metrics
- Read and keep a withheld view definition
- AI models PDF structure help links its docs section
- Search box icon on the input, wrapper never taller than the box
- Resizable Ontology term list and SQL modeling schema tree
- Term list yields a kept width to the row; schema tree tab over the editor
- Detail tabs scroll in one row
- Classify the reading-profile correction dialog
- Types for scripts/locale-diff.mjs so tsc passes on the i18n guards
- Context and Data pages drop their page title; help at the foot of the section list
- Sources region choice takes the untitled header's left track
- My pins rename Save not disabled by an empty label; empty list is an EmptyState
- The Glossary head stays on screen while the term list scrolls
- Graph options kept per surface; expanded graph shares the inline graph's
- Open a ready demo sandbox from a background tab
- A Context Health filter link opens the term list with no term
- Select and DataMultiSelect take typing past DROPDOWN_LIMIT
- Schema Explorer opens on the ERD and remembers the SDL/ERD choice
- Status pills share the filter line; zero-count pills hidden
- Count strip wraps beside a narrow filter rather than overflow
- The rail keeps one remembered width for every section
- Graph page reads its schema again when the model changes
- Filter line stays centred; a wide action row yields to its menu
- Import text proposals list draws its count strip on a filter line
- A panel head keeps its (...) button while it lays itself out; e2e uses head actions wherever the head has them
- The log list adds with the shared create button
- A pushed query brings its domains into the filter, a typed one's are marked
- A handed graph query runs once its domains are in the selection
- An action chosen in a (...) menu closes the menu
- A term's personal-data reason can be given from the (...) menu
- A source of a type the form does not offer holds no log; the log forms rendered
- The personal-data reason form keeps clicks on its own ground
- The note of a Logs source opens the source that holds its log; an attached log is read again
- A source read says how its log stands and offers the one a Logs source reads
- A source read names its log table and how it stands
- Every dialog lays out beside Polly, whose panel is opaque
- Polly is exactly the width dialogs leave her
- The source type picker wraps beside Polly at her widest
- A source's log shows its last read through RelativeTime and links through detailHref
- A form opened from a panel's (...) menu keeps clicks on its own ground
- The entity map draws the table relationships
- The Ontology page is a list page
- An Ontology row's cells give way with their column
- The way back from a related term asks before it drops an edit
- The git id field saves through the shared form footer
- List the natural language proposals of a config upload
- Narrower graph icon strip, one hover bar for controls over content
- A favorite row keeps its hover bar inset on every side
- The dialog inventory names the new term dialog in its own file
- Each graph keeps its own options
- Open the ontology graph's query with its Include options
- Graph Include checkboxes carry their hidden count, no Context Health button on Ontology
- A data product keeps no view the ontology graph leaves out
- Ask your data shows the answer first, then one tab per language
- A role's restricted columns are a searchable list by table
- The open language tab shows its query and result at full height
- The columns by table show that there are more below
- Translation memory keeps {n,}; the send button is a filled one on purpose
- The columns by table say nothing matches as every list does
- The question is sent by the shared run shortcut; the docs capture reads the tabs
- A proposal's failed or missing check leads its Measured cell
- Mark the tables that feed an entity apart from those that refer to it
- No line crosses the name of a table that refers to an entity
- Call no table a reference that may be a hidden source, and no link to the page shown
- A session relationship type's pill runs and draws both ends
- Every write that changes a served table reads the tables and their links again
- Tables served after a write has answered get their links too; the guard reads every write
- The check badge of a proposal stands inside its Score cell
- A metric's panel links each thing it names
- A form opened from a read view is editable; an unsaved tag tick is not kept
- Each tag on the Domains list links to its tag
- Draw a graph's Include option only where it has something to include
- One copy button, the shared one, wherever a text is copied
- A field's copy button is level with the field; the Cypher badge no longer says click to copy
- Polly is never so wide that less than 480px is left for the page and its dialogs
- A setup step decided right after registering is kept

#### ui-actions

- A choice that opened no list sends no Escape, so its dialog stays open

#### ui-test

- QueryPageStopQuery keeps one checkedDomains Set across renders
- Every DomainFilterContext mock keeps one checkedDomains Set across renders

#### views

- A view is found by its own registration, never by a name another table is served under
- A bare name reads the table it is served for, a view by its own
- A view is its stored name's table wherever that table is stored as it
- A catalog-physical view key is the view's own name

#### writes

- Name the write forms that are not served and what to use instead
- A write is served in the clauses admission knows, on a table or a temporary table
- Carry or refuse by name every part of an UPDATE or DELETE
- A temporary table's refusal is told in plain words, and the writes it takes are tested
- A refused part of a write is told in its own words
- A column named in an INSERT's PARTITION clause is one it writes
- Refuse by name a part dropped from a table a write reads
- Serve INSERT OR REPLACE and ON DUPLICATE KEY UPDATE by the grants they use
- Serve ORDER BY and LIMIT of an UPDATE or DELETE where the source takes them

#### General

- A size declared over an unsized numeric keeps its exact read
- The source read casts outside the CASE so its size is kept
- Kept change log and derived store keep a decimal's size
- A read the compiled adapter serves keeps its source answered
- A copy's index is recorded with the types it is looked up by
- The entity on the term page and its findings name tables and columns as SQL serves them
- An entity's references name tables and columns as SQL serves them
- Judge a lambda parameter and a returned whole row by what the engine reads
- An array of JSON values is a list
- Name the to-JSON templates of an array of JSON values
- The merge of main takes main's JSON array change
- The graph favorites list follows the control and form guards
- Favorites dialog labels sit on their badge line
- Favorites dialog labels keep their descenders
- Drift is the source's own type changed since it was recorded
- A source's type is not recorded while its own driver is down
- A first recorded type advances the build stamp like any registry column
- One gate for what belongs to a signed-in person
- The first record of a column's type is a model change, and an entity refresh survives it
- A first recorded type is stored by the columns' one writer, and the kept-read tests start after it

## v0.1.0-alpha.521

Released 2026-12-24.

### Changes

#### cloud

- One deployment encryption key outside the VMs
- Patch arms check the deployment key; fingerprint read is positive
- The deployment key's secret and its one reader
- A release slot carries the site's org base domain and public address

#### demos

- No rule-change build of an entity view as a sandbox opens
- Region stores stored as written; a release walks its tag's demos

#### deploy

- Ui and commerce arms check the deployment key before recreating
- startup_stopped_at_stack matches the journal locally, not with grep -q on the node
- A release wakes and holds its slot pair before any ssh
- A release applies its tag's terraform module and resets the demo tier
- A rollback and a finish check the module's variables before anything moves
- The released module carries the file its front door links to

#### deploy-cloud

- Mount the private plugin on a release slot so a recreate keeps it

## v0.1.0-alpha.520

Released 2026-12-23.

### Features

#### Data Catalog Integration

- Split 2026-11-27 from (Data product access: offers, bids, hooks, suggestions) after verification.

#### Infrastructure

- Maintainer 2026-12-18.

#### Source Connectors

- Maintainer 2026-11-25, phase 3 of serving a Spark cluster's objects.

### Changes

#### admin

- The SQL preview governs on one view of the model

#### api

- Region ops views docstring names no CREATE VIEW; the module runs no DDL
- The leak probe count answers every type, not only the 60 most numerous
- The role warm-up holds at most a quarter of the loop
- The boot's role warm-up ends before the worker reports ready
- The first request after ready loads no module

#### audit

- Engine errors repeating a credential column value hide it
- Land a burst's audit backlog in a few round trips

#### bench

- The limits probe takes a streaming product past 2 GiB to the whole table, with memory per answer byte
- Engine comparison on a longer Spot VM, each timed step fetched as it ends
- three-way routing bench: source, Trino and Provisa on the same data, hot tables off and on
- Routing bench waits for hot tables and counts each source's statements per step
- The limits probe gives each Node server its pool size, one request at a time
- timing.sh --zones passes the zones tried to spot-bench.sh
- Routing bench times every client at least 3 times and reads each step's CPU
- Engine comparison sets engine_query_timeout, so Trino is not cut at 120 s
- An engine that does not settle names what it still runs
- A 1-row read beside a TPC-H join load, per product
- Quiet CPU a request over each part's idle use (Trino's JVM is never idle)
- The mixed run settles under 0.5 CPU; Trino idles at 0.16 after a frozen spell

#### cloud

- Control DB move never locks every table at once; disk step refuses other changes
- CLOUD_TF_DIR stays with its callers, not the shared lib

#### compiler

- Name the tables a rule reads by their registered names
- Refuse a view input rule naming no one table
- A domain-qualified name is the domain's table; a rule's table function is refused
- Refuse every row function in a rule at the one point it enters a query
- A literal VALUES group is no row function; a region rule reading another table is not evaluable
- A rule FROM item that is no name or reads another time is refused; names compare without case in statements
- A domain's semantic name ranks above another table's stored name
- The lowering reads a name at governance's ranks; a rule calls no server function
- The lowering ranks a name among every registered table
- The bare-read check knows every registered table
- Routing counts the source of every table a rule reads
- A kept answer is indexed by every table a rule reads; preview routes as the run
- A plan answered or held from the cache carries the tables it is kept by
- A write's check reads each column by its registered name
- An unqualified name keeps schema-only qualification where the catalog stage places it
- A bare name keeps its catalog where its schema-qualified name is another table's
- A bare name keeps its catalog where its schema-only name is another table's rename key
- A write's row rule binds to its target under a reserved name
- Lower served column names in a write inside a CTE
- A metric is laid on its semantic table, never the Class table of the same name

#### config

- A configured row rule is held to the check a saved one is
- A reload reads a rule's table as its save does; fixtures follow the rule-name check
- Rename stale server.limits.trino_query_timeout to engine_query_timeout

#### conformance

- Drop psycopg TestTimeTz::test_load_copy from the expected-failure list

#### core

- A run cut after its task finished no longer stops the loop's next run
- A load registers its views after every other table, so a view's Class is the same whatever order the file lists it in
- The projected keys of an unregistered table are refused, as before

#### demo

- entities, documents, tags and metrics for retail, reviews, hasuramigration, datavault, weblogs
- A sandbox carries its bitemporal views' history with the record of its build
- Publish realcustomers: its card on the live demos page, served by the sandbox tier, answered by entity and LEI
- Read a template entity status once its build in progress ends
- A sandbox carries its entity views' build records with their rows
- Carry the record of every entity view the template registers, refusing each unbuilt by name
- An open's stage names write no credential word, so its timing line survives redaction
- Region copy leaves out entity build stage tables
- Sandbox copies and seeds leave out view and entity build stage tables
- A template's entity view held unbuilt is named with what its record holds; the loop exclusion is backed out
- A template builds each entity view its entities' refresh leaves unbuilt
- A template's documents are followed by its library tables and its entities again
- A template builds its demo's entities once, after its documents
- A demo with no documents is failed by its entities alone

#### demo-image

- The template preparation fails on no progress, not on its total
- A template's export moves a replica by the definition its build recorded

#### demos

- Named demos ship documents through a manifest; check_demo context check
- agentdata, churn, churnprod, quality, streaming, storefront carry their context
- Context for agriculture, audit, insurance, opioids, pharma, vulnerabilities
- affirmation, banksecrecy, groupexposure, insider and dataroom carry their context
- Context for cloudpolicy, files, profiling, provisioning, sonnets, worldcup
- Churn and churnprod ground the customer email as its own Property term
- The J2 to J5 demos state the Class of every keyed table, and their loads read retail's region stores
- starthere's adoption_rate metric names the adoption rate term
- worldcup's entity takes the term "national team", not the countries view's Class
- A template judges each entity once no build of it is under way
- Realcustomers carries its context now that it is published
- A ready template's runtime build keeps what its preparation built
- Only a tier running a demo image loads its templates as prepared
- An imported template's runtime build leaves its entity views as built

#### deploy

- Every process imports the pushed buenavista, sidecar included
- Prune the sandbox VM's unused demo images before its stores start
- push_mail_env never prints the node's old mail key
- blue/green release deploy to new cloud instances
- Verify the site through the front door as its own release phase
- Release preflight checks disks and terraform variables; failed gcloud steps stop it
- blue/green release-arm harness stands in the coordinator address read
- deploy-cloud.sh commerce replaces differing STRIPE_ values
- A release slot runs the checkout's control-plane compose
- The release starts a sandbox stack that stopped with its coordinator
- Read the startup journal whole before matching it
- The commerce arm runs the one engine check
- Keep the guard pattern out of the startup-journal comment
- The commerce arm is named in deploy-cloud.sh usage; the test reads the usage

#### deploy-cloud

- The dependency layer and push_deps replace the package, never merge it
- Resume by step, one release preflight, retried remote calls, a sandbox arm

#### deps

- Clear CVE Audit reds on release 520 (snowflake-connector-python, parse5)
- Clear CVE Audit red on release 520 (transformers, pillow)
- Pypdf >=7.2.0 for CVE-2026-150312 (GHSA-vxwm-8m4v-3m2w)

#### drives

- Decide Graph writability by the write, not by reading the token

#### duckdb

- The statement path imports nothing under its request deadline
- A statement sees one attachment of its source from start to end

#### entities

- A hub and values view is told by its alias; one refresh of a view at a time; never skipped as current
- A hub build reads its plan under its entity lock
- graph-schema names an entity link or edge junction by its kind, never its stored name
- An entity view's generate takes the whole the view processor passes
- An entity view's generate takes the whole the view processor passes
- A link build failure is raised by the entity, not its domain
- Run entity views first builds detached from the build pass
- A link view the text scanner wrote first still gets its first build
- A refresh builds on the model it stored
- An entity view redefined since its rows were built is built again
- A demo template's table change refreshes none of its entities
- An entity view left stale with its own rows is built again; a template names its unbuilt entity views
- A table's changes refresh its entities one run at a time, the rest in one more run
- A view build resolves its table nodes on the connection it holds
- An entity view whose build failed is left to its refresh, whatever its rows are of
- A rebuild replaces an entity's rows in one hold of the embedded store

#### env

- A pin outranks a token; owner rights follow its scopes
- Change log and overlay read columns by stored name; late columns added

#### events

- A view awaiting an input is wired however late the scheduler starts the rewire
- A template's entity views stay off its event loop

#### federation

- Residency and live caps judge every table a read reaches
- The engine read terminal and Trino hold governed writes
- Every engine terminal holds a governed write
- A table no engine attaches keeps no refusal from an older walk
- A table the engine never attaches is not left refused by a boot-time MovedOn
- A table no engine attaches keeps no refusal from an older walk
- A row cache made in a server store is seen through the engine attach

#### front-door

- Cost guard leaves a self-deleting provisa-bench VM labelled purpose=bench

#### gcp-saas

- Public protocol ports and wake, admin access kept separate

#### glossary

- An entity view derives no Class and no column term

#### governance

- A table joined to a governed one is governed wherever the parser hangs it
- A JOIN inside a rule's parenthesised group is lowered as before

#### graph

- A role removed after its plan slot is refused and its denial recorded

#### graphql

- The SQL shown and handed to SQL Explorer is the one the role can send
- An answer the cache does not keep streams from its cursor past the held room
- A streamed read is kept for the adapter once its body is sent
- A streamed answer's request record follows its body
- A kept read of a driver that runs its own statement asks no lender
- A deadline passed mid-stream ends the document, not the connection

#### http-graphql

- A MySQL-family read is kept again, through its Rust driver
- The MySQL Rust driver names its pool to a kept read

#### i18n

- Translate the 13 sourceFormFields.uri* keys into all locales
- Translate commandPalette into every UI locale

#### import

- A relationship filter joins the row by its table's own name
- Write keyword-named columns quoted in imported filters

#### library

- Documents written in Markdown, kept as their text and edited
- Write document opens the Markdown editor with its preview
- Crawl a URI directly and follow links to a depth
- Edit a folder's Markdown file on its mount
- Localized texts for the read-only and source-changed refusals
- Edit a Markdown file on OneDrive, Google Drive and SharePoint
- Read PowerPoint decks and follow their links
- One section tree for every reader: numbers, cues, contents and index left out
- A deck's subtitle, outline levels and set-apart text boxes are subheaders; notes a Notes subsection
- A two-column index is left out; a table is one passage with its header
- A boot's pass leaves entity views to their own background first build

#### lineage

- A computed column is a lineage hop carrying its expression

#### llm

- Send each Claude model the thinking setting it accepts

#### model

- The control plane versions each source connection, read before one moves
- The companion source is counted on the connection it was stored on

#### mv

- The view relationship gate counts the entities' generated relationships
- A loop build is recorded before it is fresh; a template's entity views stay off its loop
- Rows carried in are of the definition the sandbox's first model gave their view
- Record a refresh that fails after writing as no build (cherry picked from commit f6f2a51e4e5c4ee84bc8cd50bc1ecdf55fc41864)
- A stopping process releases the view build claims it holds

#### mysql

- The Rust MySQL driver's bulk load is one transaction

#### otel

- Redact an ended span once for the view and every channel

#### packaging

- Mirror lock leaves out provisa-notebook; seed command works
- control-plane MinIO from the anonymous mirror
- Export the airgap mirror lock from uv.lock
- Relock the airgap mirror lock after the transformers bump
- Relock the airgap mirror lock after the pypdf bump
- The Mac installers take the UI the release built

#### packaging,ui

- Find terms takes the library's file types; mirror lock at uv.lock's pins

#### pgwire

- A request reads its role once and refuses one that is gone
- A view named in other letters is still given its registered name
- A write reading several sources goes by its keys, never to one source
- A write by key holds the target columns its dropped terms read, and keeps its key
- A rule column is found by its registered name however it is spelled
- Refuse a write by key read in a query of its own; fold insert column names
- Only a write carried across sources returns its RETURNING as asked
- The domain-access check reads a catalog-qualified name by its catalog
- A kept DIRECT read is served on an engine that starts apart; a provisioned shard is not
- The served database in front of a schema names the model table
- Describe of a comment-only statement is PostgreSQL's empty query
- A shape's first plan keeps no plan slot, so a rebuilt model is freed

#### pipeline

- A role removed as its statement is planned is refused, not a KeyError

#### plans

- A kept shape is never of an older model, nor answers as its text would not
- A value is bound only where the expression around it stands once

#### polly

- Recommended options arrive selected
- A question what fake Polly would propose is answered, not asked

#### rebuild

- A build that runs its own after-answer pass is its only runner

#### redaction

- Hide a syntax error's echo the LINE hides; UPDATE SET and subscripts keep names
- Memoize redact_statement per state, bounded LRU
- A literal that only names a credential field stays shown

#### registration

- Read declared text lengths through the source's handles

#### release

- No release is published without its engine and zaychik images
- The core image jobs build zaychik through the gha layer cache

#### rls

- A rule's time travel, reshaped reads and action relation are refused by name
- Key a rule's table marks; tests follow registered rule tables and folded names
- A qualified name never falls back to the bare name; an action's rule reads no table
- A parenthesised unnest in a rule's FROM is a function that returns rows
- The save-time validator names a rule's tables as run time does
- No rows function anywhere in a rule; a domain rule fits its actions
- A prefixed field name through the naming authority; registry rows carry ids
- The meta scope compares with = ANY, calling no function that returns rows
- The save-time validator names a table's field as the schema build serves it
- A row rule name is read through every scope and held at apply time
- Refusals name what to write; tests read the model
- A row column is matched in any letter case, as a relation's is
- A bare name in a rule subquery is the row's only by its physical name
- A name the physical row does not hold is no row name in a rule subquery
- A bare name of a registered table in a rule subquery is read by its stored name
- A relation inside a rule answers by its table's stored names, however it is reached
- A rule's subquery is judged and read by the same names
- A save gives the refusal the rule's application gives
- A rule reading an unregistered table is refused by that name
- A rule reads a path table's row by its stored names on every route
- A rule's bare row name in a subquery is qualified on every route
- A rule relation going by the row's alias in any letter case is refused
- Merged rule naming holds on every route; importer names a custom table by its semantic name
- A rule reads a qualified row column in a subquery as written; importer quotes case-folded names; refusals quote the author
- Refusals on the write route name the rule's relations as written; a row-column refusal in a subquery says what to write
- A refusal quotes and advises names as the author quoted them
- A refusal quotes a column as written, not as governance quoted it

#### routing

- Name the hot lowering slot and build vector batches from buffers

#### schema

- A control plane made before 520 gains the reference collection crawl columns

#### scripts

- deploy_schema_types.py parses through the provisa package

#### security

- Hide ClickHouse s3-shaped, azureBlobStorage and redis credentials
- Hide s3 session_token and ClickHouse gcsCluster/icebergAzure/deltaLakeAzure credentials

#### site

- Verify a Turnstile token on every form before saving or sending
- The form bot check uses provisa.dev's Turnstile site key
- Space the Turnstile widget from the form row above it

#### sources

- A rebuild and a replica build follow a moved source once every worker does
- Hold remote registrations by source version
- Versioned row cache, replica moves, engine write recheck
- One value per registration, API place, write held on its connection
- A take-up waits for the writes it admitted; ClickHouse writes hold the attach

#### stripe-hooks

- Cloudflare Worker that queues Stripe webhooks and forwards them to cloud
- Drop events with no Provisa price before queueing

#### trace

- The engine stream's opening is an execute stage with its statement

#### ui

- Context pages hide the system domains
- Route scope beside the domain filter, App untouched otherwise
- Ontology list waits for the role domains; e2e mocks match the page
- System domains are never selected by default in the domain filter
- Layout menu on the Explore schema ERD
- main's UI guards hold again
- siteTurnstile test uses the site/functions declarations
- One URI field on connection-string create forms fills the detail fields on blur
- Domains off registers tables with no domain step (#435)
- The Library's Folder import is the Crawler: a URI, its sign-in, crawl depth and allowed schemes and hosts
- The Crawler's strings in every locale
- Navbar divider between Context and Products
- TagChipMounts detail fixture carries editable and read_only_reason
- Crawler form starts from one folder address, plain help text
- Markdown editor inline in the Library panel
- Markdown editor fills the panel without overflowing it
- Shortcut button shows its keys by OS; Mod+Enter on SQL Run, gRPC Send, JSON:API Run
- EmptyState for rule 16, with its guard; Metrics converted
- RelativeTime with exact time on hover, and its guard
- Shared CountStrip above management lists, guard, Sources converted
- RowMenu for rule 13, with its guard; discovery proposals converted
- WorkSurfaceHeader for work surfaces, guarded
- Detail panel collapses to an edge bar
- PanelRowActions draws a row's action list in its panel head
- Cmd/Ctrl+K command palette with server name search
- RelativeTime draws its hover through Tip, not the Mantine Tooltip
- One shared Query it row that overflows into a (...) menu
- PanelRowActions lays the panel body out with PanelBody
- Work surface header draws the page title, not a breadcrumb
- Lineage pads its page with the page gutter, so its head stands where every page head does
- Data rail dividers after Relations and Commands
- Shared CreateButton draws every create button as "+ <Thing>"
- Polly prompt history on Up and Down arrows
- Add form table, resolver and command pickers are searchable past the dropdown limit
- A split-pane list whose tables sit under headings scrolls inside its pane

#### wire

- Serve every protocol the environment HTTP would
- Name the environment in test sessions; document wire env rule
- Read no membership pin on a single-tenant deployment; tests name the environment
- A single-tenant session with no credential env builds nothing; fakes take the env
- pgwire, Bolt, MCP and Flight read, mint and list in the served environment
- Owner rights are settled for a non-production environment only
- A wire session ends with its environment; owner rights reach MCP gates
- A wire session is held to its environment's row at each statement
- Bolt, minted pgwire and MCP held to the served environment
- A Flight session ends with its environment; commands carry the token's scopes
- A pgwire or Bolt session watches its environment's access stamp
- The environment's schema is watched beside the org's production one

#### write

- A write's row rule reads its tables unfiltered by the writer's rules

#### writes

- Check each column of a SET column list; two-step writes return as asked
- A write in two steps not carried across sources keeps its served list
- A write in two steps answers a read of its rows as PostgreSQL does
- A two-step write reading a table besides its rows is refused by name, its target named

#### General

- Write a bulk load in batches, whole or not at all
- A ClickHouse INSERT is not described after it ran
- A source's connection is followed the same way by every worker
- A read of the registry takes no turn where no source is newer
- A bulk load is cancelled at its request's deadline and rolled back uninterrupted
- A source is reached for the version its statement was compiled under

## v0.1.0-alpha.519

Released 2026-12-18.

### Changes

#### admin

- Read and set the approval flag of a table and a source

#### api

- A server that crashes in native code writes its threads stacks
- A runtime's after-answer pass is let go once it ends, so a deleted org's model is freed
- The session and scan keepers hold no runtime between passes; the probe tells what is held unseen
- A retired runtime drops its kept plans, which held it for the process's life
- A rebuilt model lets go of the plans made from the one it replaces
- A rebuild lets go of what was worked out from the replaced model's lists

#### approval-flag

- The bench saves a table's approval flag as the editor does; stored-source rows carry it

#### audit

- A retired runtime's table list is held no more; the demo check says the tier's peak memory and longest wait
- A read of a replica says so, and a cached answer names what it was built from
- A row names stored views, a hit's region, and a GraphQL request's reads

#### auth

- Approval hook asks again when a kept connection's answer names another question

#### bench

- Fetch size sweep on the PostgreSQL engine picks the default

#### bigquery

- Every comparison with ANY and ALL answers as PostgreSQL does
- A NULL written in a list compared with ANY or ALL answers null
- A null whose type the statement does not say is refused by name again

#### bolt

- Read the sign-in again with the deployment's org bound
- Undecodable sign-in and reset state
- A role granted mid-read keeps the open results

#### cache

- A cached row result holds the values its miss was given
- An answer an entry cannot hold is served and not kept
- A cached GraphQL answer is given before routing, and its record names its sources
- A cached entry is the same whichever protocol wrote it, on every engine

#### channels

- Channel refusal texts in every locale
- Pass the ratchet's four guards

#### clickhouse

- Type a bound list from a tree, its decimals at one scale
- A bound list of dates is one of dates, and a null is one over native TCP
- Turn the query condition cache off on every connection
- A declared native port attaches the pg engine over the binary driver

#### codesource

- A sidecar that exits before its hello is ServerExited with its last words

#### columns

- A staged CTE joined to a derived relation is read by its keys

#### compiler

- A list is ordered by a related object's field as its reader is served it
- Key node marks per process
- A rule's own-name mark is keyed like every governance mark

#### config

- The written model names no include, so it reads back each command once
- A landed table renames its tags table_ref; read_config reads includes as the start does
- A save on an included config keeps includes; the including file overrides its fragments

#### copies

- Every copy holds a decimal at the size a replica does

#### core

- A waiting loop and an idle worker or request thread keep no deleted org's runtime
- A retired runtime's table list and command map leave every cache keyed by them
- A request that stops waiting never costs a request slot
- What a replaced model's statement works out after the rebuild is not kept

#### cypher

- Combine rows over a hop several relationships serve
- An expression count or a WHERE ends at a UNION
- A parsed expression leaves its caller's frames to go

#### data-products

- A product's member name is read in the product's own domain

#### demos

- A bundle whose region view builds name no completion time is refused by name

#### deploy-cloud

- Pushes replace the directories they ship whole

#### discovery

- Read each table's declared keys once a start (#428)

#### encoders

- DuckDB's own types and its UNION are answered as their values

#### entities

- Entity reads follow the rules of the tables they come from
- Kept entity values judged through views and every feeding domain
- View inputs judged by every table behind them; weights by identifiers

#### federation

- A URL engine's schema is made by the quoted name its tables are made in
- Exasol reads its landed tables by name, HANA text is compared
- openGauss's session setting, and live reads on the other psycopg2 engines
- A freshness-gated read asks the source's probe before it asks for a rebuild
- A far timestamp Redshift writes with a trailing zero reads as PostgreSQL writes it
- Type a row stream with no rows from its described columns
- Every PostgreSQL source's engine pool is its pool_max, capped share when smaller

#### find-terms

- Defined tag listed after nl_timestamp, entity library refusals have texts, Polly names entity-defined

#### flight

- A slice of a union is exported whole, and a uncached read asks the cache for no reader
- An uncached PostgreSQL Flight read is typed as the kept one

#### glossary

- No automatic terms for library documents and sections tables

#### google-workspace

- Calendar and task writes and reads follow Google's own answers

#### google_workspace

- List assigned tasks; name an all-day occurrence by its day

#### graph-session

- Log the reconnection before counting the worker connected

#### graphql

- An answer that runs no statement drops the tables landed for it
- Jsonb _eq and _neq compare documents on engines with no jsonb (#420,)
- Jsonb equality on Trino compares a number by its digits (#420,)

#### hot

- Size a hot-table candidate without scanning it whole

#### keys

- A stated key is the only one for mail, Jira and ServiceNow

#### leak-probe

- A widely held object is traced in one pass a level; Go comes from the host that holds it
- No mark, nothing grown: the heap is not walked before a mark

#### library

- Folder and GitHub repository documents
- Library page adds, lists, rescans and removes folders and repositories
- Gate a folder removal, reset a rescan report, layout spec
- The folders list fits beside the panel; the layout spec picks a segment by its label
- The folders list truncates its titles to fit beside the panel
- A scan badge keeps its whole label beside the panel
- The add form marks every field that blocks submit required
- The folder and repository fields link their docs

#### masking

- A constant mask reads as NULL of its column's declared type

#### meta

- REQ ids out of the meta view SQL; glossary view fixture has lineage_edges

#### microsoft-365

- A moved occurrence is read whole, a series names its cancelled ones, and a task is found in its own list

#### model

- A table reference keeps its table once a second takes the name

#### mv

- An average read from a view's totals keeps their digits
- Stored rows answer only the definition their region's record names
- A worker behind the stored model records why it did not build
- An MV refresh hands the DuckDB store the engine's own read, not an Arrow client's

#### mysql

- Kill reads the server thread without the connection's lock

#### nested

- A grouped read answers each parent once
- A two-dimensional decimal array keeps its dimensions nested

#### packaging

- The macOS UI build runs tsc with a 4096 MB Node heap

#### pg-engine

- postgres_fdw servers fetch engine.pg_fdw_fetch_size rows a round trip
- Each fetch size statement carries its writer mark; analyze test answers the wrapper

#### pgwire

- A date past Python's calendar from a URL engine is described as a date, not text
- A kept plan is asked under the routes and bindings in force

#### pipeline

- A statement whose routing fails drops the tables it landed

#### redaction

- A count of model tokens is no credential; an in-word apostrophe opens no quote
- A log line's literals, like its numbers, begin at its first SQL word
- A line with no SQL word and a credential call keep hiding every literal
- A credential word hides the literals of its own line in a record
- A credential call in a record is hidden to its end; scope reads stay linear
- Line breaks read per reading; a credential call keeps to its argument line
- Only the line a statement begins on extends its scope; continued runs read once

#### redshift

- A test run removes only its own inbound rule and dead runs' ones
- The e2e script deletes its cluster when `up` fails and tags it with its run
- A delete AWS refuses is asked for until it is taken

#### release

- Build named legs alone and publish legs across runs
- The gate counts a green run of the same code from any ref
- Every publication needs the full set; publish_from_run attaches to the draft first
- attach-from-run is a reusable, dispatchable workflow
- Carry unchanged required files from the newest published release
- A green run on any ref at an ancestor commit counts

#### sandbox

- A tier of every demo in one process builds a role's surface when it is first acted as

#### scheduler

- Trigger load view

#### search

- Each org gets its share of the search places
- Keyword search looks for every dictionary form of a word
- Keyword read returns the rows matching most words first
- Read the word forms before the search's time limit is taken
- Context Search also searches the library documents the role may read
- Document hits translated and covered by the layout spec

#### site

- Home hero shows the product beside the headline
- The product definition is a band of its own under the hero
- Limit the mail the site forms send per visitor and per address
- Confirm links show a Confirm button; only its POST confirms

#### smoke

- Stage mcp_pin with the tests modules it imports on the installed host

#### sources

- Declare prose by field type for customer-owned app tables

#### sparql

- A column grounded to a Class term keeps its own property IRI

#### tags

- plain-words description for the identifier system tag

#### text-search

- Leave common words of every UI language out of keyword search

#### tour

- A statement step waits until its page has taken the hand-off

#### transpiler

- Db2 and SAP HANA bind a value used twice or out of order
- DuckDB and ClickHouse compare with ANY and ALL as PostgreSQL does

#### trigger-load

- locales, ClientText run type, trigger command stub answers a tuple

#### ui

- A section lists its pages down the left side
- A page header keeps its filter centred beside the section list
- Title the minted-token setting groups in every locale
- The tour declares its hand-off count once
- Network grouping takes server.<t>_ports keys with their transport
- MCP and OData explore pages drop their page title
- Relationship chip returns its end nodes
- Type the site/functions modules the site tests import
- Form dialogs ignore outside clicks; Polly above dialogs
- Polly can use pickers (#434)
- Polly reads and chooses in a picker drawn as a button (SummaryMultiSelect); an open list is not pressed again (#434)
- Term and entity pages list the sections that define the term
- Every MultiSelect is a combobox; entitlement and Kaggle pickers readable by Polly (#434)
- Computed columns on the table page's Columns section
- Computed column actions beside the expression; e2e layout spec; fixtures carry computedColumns

#### ui,docs

- A revocation is recorded at once and holds within 5 seconds [WIP]

#### General

- A DuckDB nested value, VARINT and HUGEINT have one form on every protocol (WIP)
- A nested value has one form from Arrow and rows on every protocol
- A nested REAL, 24:00:00, a nested TIMESTAMP_NS and a struct- or list-keyed map read alike from Arrow and rows
- Pgwire widens a REAL to its shortest text only where a list, struct or map holds it
- Cascade 518 onto main: org-bound service reads, start traceback, CI structure tests

## v0.1.0-alpha.517

Released 2026-12-11.

### Changes

#### api

- Write JSON responses without orjson.dumps (PYSEC-2026-4406)
- A client disconnect mid-request is cancellation, not a logged query failure

#### bench

- Hasura v2 and PostGraphile v5 beside Provisa on the bench database, same-rows gate
- Type fidelity tables and grading for Provisa, Hasura v2 and PostGraphile v5
- Types config declares each column data_type from the catalogue
- NYC TLC trips loaded and served by Provisa, Hasura and PostGraphile; volumes 1 to 100,000 rows and the limits probe
- Close the PostGraphile nested TLC form selection set; parse every product query
- The four competitor forms read the NYC TLC tables; no generated data
- Grade types by the output function's text, json by its JSON text
- Competitor limits probe at scale, past 2 GiB, with per-component resource usage
- Apollo Server 5 + Prisma beside Hasura and PostGraphile, reported apart as the hand-written-resolver baseline
- Limits probe report tables
- A NULL is no value's text in the equality answer
- The limits probe's harness usage is its own process; anon memory beside memory.current; Node's string limit
- Name PostgreSQL's 1 GB string buffer and a bare 500 from the product's own log
- Types filters spell Provisa's jsonb operators, enum values and money numbers
- Apollo's Prisma schema gets only the relations of the dataset the bench database holds
- Read only a scalar column's value as a number in its equality filter
- The TLC trips table enables its aggregate root for the aggregate form
- Timed competitor run on a whole-core split, warm/cold latency and fixed-concurrency throughput
- setup-effort comparison report, Provisa vs Hasura, PostGraphile, Apollo + Prisma
- The timed run serves Provisa with one worker a product CPU, as its load-test deployment does
- Types bench compares the generated products and builds the competitor compose file with its dataset
- element_texts writes format's % as %% beside its parameter
- Provisa admin-UI setup path counted beside Hasura's console
- element_texts reads each array element by subscript, so a composite stays whole
- startup, first compile and warm timed apart; distinct-shape first-compile stream
- Seeded mixed workload across all four candidates with interference ratio

#### cache

- A hot table an engine cannot hold exactly is read direct, not inlined

#### cli

- Provisa env bind sets an environment source's binding

#### codesource

- One source that cannot be prepared never stops the server

#### compiler

- A registered column of any PostgreSQL type is read as that type
- Order a read that can repeat a root by its root key
- Jsonb equality, held-as-text subtypes compared by text, composite values cast to their type
- Refuse order_by on a to-many relationship; key a columnless root by its primary key
- A where's enum value compares its label, a money amount compares as money
- A held-as-text column read through its governed relation is compared by its text
- A column type is read from the engine the state runs on now

#### config

- Settle natively nested columns at config load as registration does
- An apply on a first start with no config file yet writes a built-in source's code with the declared graphql_remote limits

#### core

- untyped-column refusal names the config fix; quickstart step 3 in the loader's shape

#### cypher

- A root read ordered by its root key keeps its Cypher form

#### demo

- Declare same-entity dim_pet<->pets and orders<->Order so demos have no identity gap
- Visitor walk reads the image record, not the removed ready marker; insurance storm_damage declares no key (county-less rows)
- Correct relationships whose data contradicts their cardinality or kind

#### discovery

- Measure key values only past the cutoff; a shared name is no evidence
- A key-values-only run measures every candidate pair
- Relationships from declared foreign keys at registration, config and UI, 1:1 or 1:N from the key
- A junction relationship's keys are not tracked as FK relationships
- A declared key registered already is found by a run and is a junction's leg
- A foreign key between two domains registers no relationship by itself
- A foreign key on an unregistered column is not tracked as a relationship

#### domains

- Demos state use_domains true; turning domains on always allowed, off refused while 2+ domains hold tables

#### duckdb-ext

- A checkout stages the patched extensions from provisa-duckdb-ext on the package index

#### entities

- Make an entity lists only columns that take a role; foreign keys under Referenced by
- Record Not a source as withdrawn when making an entity

#### executor

- Read every date and time PostgreSQL holds on the direct driver

#### gleif

- legal_entities reads one row per LEI, a DISTINCT view over the landed table (govdata-ops #1582)

#### glossary

- Findings name tables and columns logically
- A keyed view of its own grain proposes its Class under lineage

#### graphql

- Subscriptions over WebSocket with graphql-transport-ws
- Hasura v2 where operators _nin, patterns, jsonb and array containment
- PostGraphile naming preset with connection-filter operators
- Rows stream from the cursor unbuffered; answers land as Redis parts
- An array's _eq and _neq of a list, element by element in order

#### graphql-ws

- A stream refused before execution is one error message
- Hold /data/graphql to and tell WS error texts through client_text

#### i18n

- gleifFamilyGraph walks SUBSIDIARY_OF in all locales

#### install

- Ship install configs with domains off; Admin > Domains switch turns them on
- Quick start drops its domain step; stale expectations follow

#### json

- Write a BC date or a year past 9999 as ISO 8601 with an expanded year on JSON surfaces

#### json-encoder

- Stateful GraphQL field writer, open/push/finish
- A float's NaN and infinities are PostgreSQL's text; stream_rows reads as the pool does
- Finite floats as PostgreSQL's float4out/float8out on every JSON surface; result_records writes float text
- A finite float is its shortest JSON number on every JSON surface, a real at its own width; pgwire keeps float4out/float8out

#### jsonapi

- A key column named after a relationship stays an attribute

#### lineage

- Trace columns through CTEs, subqueries, command writes and reported copies
- Tests and demos follow the wider lineage trace

#### metrics

- A join declared from both its ends is one dimension path

#### naming

- An org built for another takes its naming from that org, not the node's file
- An org's naming is its own settings only; the file's is written at the seed

#### ontology

- /2141 identity gap leaves parameterized tables out
- Unlinked tables offers one fix per relationship it needs

#### orgs

- destroy_org drops each runtime's schemas under its rebuild lock
- The registry view refresh commits as a change of root's model

#### pg-ext

- pg_analytics and parquet_fdw work side by side in one database

#### pgwire

- Send PostgreSQL's text of a date or time Python cannot hold in both formats

#### registration

- Aggregates on by default for a registered table

#### relationships

- Containment is hierarchical

#### requests

- Approve and deny links in request notices

#### rest

- A float array's OpenAPI element is a number or NaN/Infinity/-Infinity, as the body writes it

#### search

- Parentheses group page-search items

#### transpiler

- SIMILAR TO on DuckDB, Trino and MySQL matches PostgreSQL's ARE; refused by name on Snowflake
- An anonymous row answered on DuckDB names its fields f1, f2

#### trino

- per-tier resource groups generated by trino_setup

#### ui

- A junction suggestion's row names its junction and its two legs
- Search hint names (…) grouping in every locale
- Isolate the (…) runs in the Hebrew search hint
- /2141 ontology graph unlinked tables leave parameterized tables out
- A lookup relationship draws dotted in the 2D graph, keyed in a legend
- Lookup legend takes the shared legend position, top right
- Line menu shows dotted for a lookup type; graphFrame legend keys in 12 locales

#### ui-tests

- Follow search hint and aggregates default

#### General

- Every row is answered, equal to another or not

## v0.1.0-alpha.516

Released 2026-12-10.

### Features

#### API & Integration

- GraphQL object relationship paths (`many-to-one` and `one-to-one`) must not expose collection query arguments such as `limit`, `offset`, `where`, `order_by`, or `distinct_on`; this follows Hasura v2 object relationship behavior.

#### Authorization

- An organization can be deleted.
- When an org's administrators are unreachable, recovery runs through the platform_admin via an explicit, audited operation.

#### Business Glossary & Ontology

- Maintainer 2026-12-08: "everything in the grounded lists should have hyperlinks when possible".
    - Link grounded columns and tables on a term's read view
    - Typed alias adder checks required fields on the press; TermDag test mocks useAuth

#### Clustered Deployment Configuration

- Split 2026-11-27 from (Secondary cluster nodes run the app tier only) after verification.

#### Data Discovery

- refresh_kaggle_source (provisa/api/admin/schema_mutation.py) shall skip re-downloading and re-staging a Kaggle dataset when nothing has changed since it was last staged.
- The files connector's Calcite operand builder (provisa/federation/pgwire_replica.py, _files_operand) shall pass through an optional `mapping.refresh_interval` (a duration string such as "5 minutes", matching Calcite FileSchema's own RefreshInterval.parse format) as the `refreshInterval` operand key.

#### Deployment

- A HOSTED DEPLOY ALSO ASSERTS THAT THE COMMERCIAL SEAM ACTUALLY LOADED.
- THE BILLING KEY IS ASSERTED FOR THE STORE THE DEPLOYMENT ACTUALLY TRANSACTS AGAINST, AND A BLANK KEY IS A MISSING KEY. [SUPERSEDED by 2026-11-16 -- the credentials are Stripe's (a private commercial requirement).

#### Deployment & Infrastructure

- Cloudflare DNS split: Zone `provisa.dev` stays on Cloudflare.

#### Documentation & Developer Experience

- Hosted documentation surface: product docs and API reference published on Cloudflare Pages (same deployment or docs subsite), sourced from doc-writer agent output.

#### Environments

- One word, one meaning, and the two words stay apart.

#### Kubernetes Deployment

- Helm chart must ship a served UI surface: a provisa-ui Deployment + Service exposing the SPA on port 3000 internally, reverse-proxying the API backend.
- Helm chart must support operator TLS on every endpoint: PROVISA_TLS_CERT and PROVISA_TLS_KEY env vars, a TLS cert Secret mounted into provisa and provisa-ui containers, uvicorn --ssl-certfile/--ssl-keyfile flags, and /health probes using scheme: HTTPS when TLS enabled.
- Helm provisa Service must expose all protocol endpoints served by the API container: pgwire (5439), Bolt (7687), MCP (8009), gRPC (50051), in addition to API (8000) and Arrow Flight (8815).

#### Linux AppImage Deployment

- Linux AppImage deployments must stage the docker-compose tree out of the AppImage's self-mount into a persistent, writable location (${PROVISA_HOME}/compose) during first-launch and record project_dir there, as the AppImage mount (/tmp/.mount_Provis*) is read-only and ephemeral.

#### Model Store

- Split 2026-11-27 from (Model store owns every model write) after verification.
    - stand-ins stub the store's update_values; a domain's tags are its parts
    - A code table's first-read tag claim goes through the model store

#### Onboarding & Entry Points

- Split 2026-11-27 from (Marketing site calls to action) after verification.
    - Contact sales form mails the sales inbox
    - Contact form textarea keeps its height in the column layout

#### SaaS Front Door

- The front-door proxy (terraform/gcp-saas/front-door/proxy.py, the always-on e2-micro that owns the shared static IP and wakes/idle-stops the coordinator instance) is resilient to more than a process crash.

#### Security

- Split 2026-11-27 from (Row rules with R/U/D rights; product ownership via rules) after verification.
    - Owner field on the metric form and detail; tests own the shared fixture's metrics

#### Source Registration

- Lead 2026-12-08 under the maintainer's standing rule (accept recommended), from the review of release 517's tenant Cypher timeout: a source never connects to the control plane's own PostgreSQL database as the control plane's login.
    - Demo and test PostgreSQL sources sign in as provisa_source
    - The source login in its own file, applied at every start
    - The Docker path waits on postgres-source-login before the app starts
    - Chart PostgreSQL sources sign in as provisa_source
    - gcp-saas control-plane role boots from a base with no PostgreSQL source
    - release-workflow tests follow gated publish; install-host postgres env carries the source login schemas
    - The perf bench provisions the source login and gives it to its servers
    - Refuse a postgresql source that is the control plane's database as its login
    - smoke-pg source gets its own database and login
    - gRPC e2e sources open their schemas to the source login; kept-mutation reads go to the engine; grpc stand-in states get a ready org folder; SQL page answers read via route.fetch

### Changes

#### access

- Editor shows chosen roles only with inherited count line

#### admin

- updateMetric keeps the stored from_fact
- technicalScope answered by the caller's catalog scope
- Platform rights checks read the deployment org's roles, never the bound org's
- A new source's catalog index starts after the schema build publishes it

#### admin,test

- createRelationships reaches its gate at module level; command arg schema test admits null

#### api

- Build the shared deployment engine on first use, not at import
- Keep tables and their source types in step (r516 B1)
- The data plane's table rows carry the arguments each fixes
- A never-expiring API table not landed waits on its replica, never read live

#### api-cache

- Coalesce concurrent cold reads of same API table (single-flight)

#### ast

- Compiled code-table and keyed writes carry the governed tree; step writes report no generated key; stand-ins follow (int run 47891030799)

#### ast913

- integrate-2 regressions: replica row count reads read_key, keyed write uses the governed tree, tests follow rendered spelling
- integrate-3 unit stand-ins and text tests follow the tree contracts; live stamp's wall clock is its own seam
- The validator reads a built tree's relation aliases as a parse holds them
- Preflight engine stand-in renders trees; integration catalog read is authored for psycopg2
- Engine terminals take bound statements written from the physical tree; Trino EXECUTE IMMEDIATE and CTAS are tree wrappers; text placeholder helpers removed
- The compiled entry reads a built tree's relation aliases as a parse holds them; the Cypher NaN guard is the IsNan node
- The compiled entry reads a built tree's calls as a parse reads them
- A built scalar subquery in a select list keeps its result column name
- Update _Pool fake in test_ir_subtypes to match authored() API
- Built Cypher trees carry the parser's node flags and render as the parse on every engine
- Update callers to pass/handle BoundStatement
- use.text on BoundStatement in test_grpc_parameters

#### auth

- A stale pending invite never blocks the first-login claim
- 401 challenge names each scheme by its IANA-registered spelling
- Single platform admin warning on the admin overview
- Main unit red: gate last-admin revoke on cross_org, stale fakes
- acting_roles holds only named or default roles, never held control-plane roles
- Refuse an expiry on the last platform_admin grant

#### bench

- Stage DuckDB extensions in mini-job checkout

#### boot

- A deferred boot settles table names from the built engine
- Build the model once when PROVISA_IDP auto-configures auth
- Stage the DuckDB extensions the pushed code pins; name why config views were not registered

#### client

- Importing provisa_client in an IPython shell registers its cell magics

#### cloud

- Suspend the idle coordinator, resume it on a hit, reconnect pools after a resume
- Engine probe waits out a cold Trino shard; verify_engine shows probe stderr

#### codehost

- version() answers the code host's VERSION, not DuckDB's
- A catalog statement's LIKE takes PostgreSQL's backslash escape, so Trino's JDBC lookup finds a code table with an underscore

#### codesource

- A built-in source's host reaches Provisa's services through a services-only proxy
- OpenAPI and remote GraphQL built-ins are attached live like OData
- Seed config-declared built-in sources at startup before attach reads them
- Unreachable built-in source at startup must not stop the server
- A built-in source's query is not attached live
- A built-in's reader and host import the provisa the parent runs
- Boot writes a built-in source's code afresh when its folder is empty
- A code table that fixes arguments lands, never attached
- An attached built-in code read keeps its pushed request's answer for the table's cache_ttl; row_materialize refused on an attached code source
- An attached OpenAPI or remote GraphQL table's TTL holds the fetch cache instead of landing it; fetch entries scoped by place, keyed by code, TTL and pushed request
- A built-in's table export that requires a parameter is not attached; its calls are bound by the statement
- A built-in table with a registered column its code's row lacks is read through its endpoint path, not attached
- A code source's Trino catalog is registered from state.runtime_sources, so seeded graphql-demo gets its catalog
- Inherited worker socket on every platform; org code bundles in the org's folder
- Every language host takes only inherited connections; Deno serves them as sockets
- Install scratch beside the bundle, not the bound org's tmp

#### commands

- per-org grant of a system command, its definition read-only
- provisa.register_source, update_source and remove_source system commands
- Tables registered, changed and removed as system commands
- Relationships created, changed and removed as system commands
- gRPC Query it calls a command by its GraphQL binding
- Source secrets taken as typed references; command messages through client_text
- Catalog and search caller errors are named 4xx, never 500
- A parameterized read is one field, listed as a command under its name
- Name a source read only at registration; integration names follow the one-name rule
- Config parameterized tables derive their read; a source read is named as its operation

#### compiler

- Custom select_aggregate on gRPC and REST; refuse unprefixed served-name clashes
- TableAddress note is a comment, not a string literal naming a requirement id
- Junction joins cast mismatched pair types as FK joins do
- Join guard reads a cast column equality as the relationship's own
- sql_to_api refusal clauses from tree nodes, client parse marked
- Expand computed columns inline; push or engine-compute; EXPLAIN says which
- Govern a built tree's JSON_OBJECT, lambdas and void-call alias as a parse reads them
- The entry's access check reads a built tree as governance does
- A read with its table on has no SQL function form

#### config

- A demo rebuild replaces its source's earlier registration of a renamed table
- A config-declared built-in source records its built-in code at the apply, so its first table registration writes nothing to the model after its stamp

#### conformance

- catalog-types config pool gives dialect_for and bind_style, as catalog_read reads them
- catalog-types config pool reads BoundStatement.parameters as the property it is
- Add dialect_for/bind_style to _SourcePool stub
- Drop 13 psycopg tests that now pass from the expected-failure list
- Functions run hands pgwire classify a ClientStatement

#### context-health

- Consistency counts on Context Health and the term edge list
- Scheduled relationship-check counts narrow by selected domains
- Sync card review total narrows by the navbar Domains selection
- Coverage in four states with the not_modeled system tag
- Draft a property term from a described uncovered column

#### control-plane

- The org registry view is never missing to another session
- The control-plane role defaults jit off

#### core

- Bound control-plane advisory lock waits; idle VM quiesces before suspend
- Kept control-plane sessions recover after a resume or a lost connection
- control-plane PostgreSQL connections set idle_in_transaction_session_timeout 60s
- Set idle_in_transaction_session_timeout as the control-plane role default on the server, for PgBouncer stores
- pg_engine keeps URL options alongside the idle-txn timeout
- No control-plane checkout bypasses the pool gate
- DDL fingerprint hashes declared org-schema DDL, not module source
- A schema is laid out through a handle scoped to it
- An environment's layout runs schema.sql in its own schema, not prod's
- Declare replica_state.awaited_at in schema.sql

#### cypher

- DISTINCT over an untyped hop and a walk across key types run on PostgreSQL
- A walk carries keys as text only where registered key types differ
- Refuse a table's internal type name as a label, naming the served label
- Money is its number in a Cypher over HTTP answer, columns and node properties
- Relationship money attribute is a JSON number on Cypher HTTP
- A served label is never read as a type name (r516 K2)
- Wildcards reach only the domain filter's selection; generated ontology query names every type
- Domains query param resolves to None on a direct call
- An unresolved join pair has no Cypher form, refused by name
- A returned node is built from the relation it is read from, by schema too; an entity's hub and its Class share a table name
- A walk no relationship reaches is answered, not refused V002

#### database

- Apply search_path as SET LOCAL inside every transaction
- Use session-level SET search_path in read_alone autocommit mode
- Raise on a missing driver connection, pin psycopg 3.3, prove the BEGIN is unscoped on checkin
- Open an executemany's scoped transaction before psycopg's pipeline
- Send the org-scoped BEGIN ourselves; psycopg 3.3.5+ refuses a two-result BEGIN
- Upsert scopes the transaction its savepoint opens to the org search_path
- Catalog reflection opens its transaction in the org search_path

#### demo

- Idle demo start text says about a minute in all locales
- A never-expiring demo table is landed, seeded and copied to each sandbox
- Tour Cypher uses the served Domain:Table labels
- Tours and tests write Cypher's served labels, never a table's type name
- A sandbox opens with its template's built views, fresh
- A sandbox runtime build registers its carried views fresh
- A sandbox does not carry a view over a live-landed table
- Demos come back by themselves after a reboot
- Land every replica a demo reads in its template and sandbox
- Adopt a bundle's seed under the node's suffixed store names
- A sandbox's own process lands the refresh records its history carries
- A regional sandbox lands the refresh records its region seeds carry
- Realcustomers setup builds the customer and document entities; its integration test
- Realcustomers payment states lookup named apart from its code column; entities on the class terms the tables ground
- Realcustomers entities ground no integer key and no surrogate role
- Shipped kinds checked by the four-kind rule; streaming region is a lookup
- named-demo tooling learns entities; entity tour step; realcustomers declares its entities on their terms
- Realcustomers tour steps for GLEIF; GraphQL answers recaptured
- Gleif named demo -- card, vector model for Polly, site card
- Gleif -- organisation crosswalk and source aliases, roll-up tour step
- Gleif -- alias the entities table legal_entities, clear of the Entities domain's label
- Realcustomers groundings land on narrower terms of customer
- Realcustomers takes GLEIF and the LEI as owned properties
- Remove customer self-edge in realcustomers config
- Refuse to publish a bundle whose config this Provisa refuses
- Demo image with the build's bundles baked in and verified; the tier asks no registry
- Gleif lands its AskAmerica tables at bundle build, never refreshed
- Gleif drops the organisation crosswalk and lands the roll-up's LEI rows only
- Ground the Class of every keyed demo table in its config
- animalBreeds keyed by name; views: entries take no class_term
- The graphql-demo seed keeps the config's ASSIGNMENT_EMPLOYEE alias on shelter-assignments-to-employees
- inquiries-sqlite time columns are timestamps end to end
- Groupexposure owner_group's Class is the group term

#### demo-image

- Templates prepared and exported in the app image at build time, carried in a second stage, imported at the tier start; CI opens every demo against the image
- control_plane_pg start failure surfaced and /etc/passwd mounted for initdb
- A failed template preparation reports the stores it read and keeps the tiers' logs; an unoffered ontology Class names its org
- The preparing tier installs code-source bundles into a directory of its own, not the image's root-owned cache; the shared Kafka's log read by container name
- Each template worker prepares on a loop of its own; an ontology definition table proposes no Class
- The app image stages the Python and Node code-source host runtimes, so the template prepare under the runner's uid resolves pyarrow without writing the root-owned cache
- A template export leaves out the org folder's node subtrees, whose pgwire run directory links to the build machine's bundle cache by absolute path; an import refuses one by name
- A template is exported with the rows its stopped store holds as its readiness record; the open stage ends at a demo the image tier refused
- The open stage closes each sandbox through its visitor's route and waits for a place, so it never holds more than sandbox.max_concurrent
- Cloud demos run from the demo image; the release publishes provisa-demo:<version>, main provisa-demo:<sha>
- Drop the writable code-bundles mount; org code bundles live in the org's folder

#### demo-stores

- Check and restart demo stores after a VM resume; producer rebuilds a stuck Kafka client
- Start every demo store once from the demo image; remove the sync, timer, path, boot units and the tier handshake

#### demo-streaming

- producer.py runs its feed again as a script

#### demo_walk

- Record httpx timeout/transport errors as FAILED, continue walk
- Fix test fake sites to handle /data/graphql from _EXPLORERS

#### deploy

- Release deploy waits for apt, prunes old images, reinstalls the sandbox VM
- Every cloud deploy wakes and holds the VMs it touches
- Engine probe loads the platform fake key before waking the shard
- Build the node platform provisa-duckdb-ext wheels in the deps layer; print a failed layer build
- Verify every published demo opens and answers its tour
- Restart drop-in beside the unit first-launch installs
- Reinstall locked packages whose files are gone; verify the node's uv answers
- Build steps take the local slot themselves; verify-demos target
- Push code before any compose change; recreate the stack once, after every push
- Refuse a node that cannot bill before any push, from the staged compose and provisa.env
- Sync control-db's compose from terraform's template and recreate it before the restart
- Every Postgres container gets /dev/shm sized for its connections
- /dev/shm sized for max_connections on helm, CI and bench Postgres
- Patch keeps the sandbox tier's templates, sandboxes and processes
- ssh_node/scp_node timeout flags; hold_awake before ssh wait in wake_vm

#### deploy-cloud

- Push ASKAMERICA_API_KEY to the sandbox tier between boots
- Askamerica key status never prints the running value

#### deps

- Bump filelock to 4.3.3 and dompurify to 3.5.1 for CVE audit
- Declare certifi as a direct runtime dependency

#### discovery

- Offer an OData navigation with no referential constraint as a candidate the steward completes
- Supplied columns replace the proposal's; manifest test for a relationship naming no columns
- Jev's informed score decides key value overlap band pairs
- A serial parent key's overlap is not evidence; Jev is told
- Ask relationship_inference models with reasoning off

#### docs

- Keep connector-read-tree design note out of the published site
- Regenerate polyfill pages for functions run 47663096076
- Link claim identifier columns help to its ontology section

#### domains

- Entities is a system domain in every domain list and picker

#### duckdb

- Ship a patched postgres_scanner that serializes the transaction connection
- re-land the patched postgres_scanner and stage it before every native start

#### duckdb-ext

- Release tag digests patches with LF endings; patches checked out byte-exact
- Carry upstream duckdb-postgres PR 676 for issue 674 in place of the own patch
- Ask again for a release asset whose cached redirect is expired (618 jwt:expired)

#### entities

- Entities domain, entity model, entity tag declaration, hub/link build plan, generated relationships, governance, Context > Entities page
- Refresh SQL through Provisa transpiler; hubs and link tables served as build tables with generated relationships by id
- Refresh runner: engine SQL or broker stream, incremental from change signals, scan status
- Runtime wiring: served hubs/links in the schema build, store routes, refresh endpoint, schema rebuild and refresh on entity tag change
- most-recent survivorship where a source declares the column that dates its rows
- Scan status column and refresh on the Entities page; tagged columns show the entity they feed; most-recent survivorship option
- References endpoint over the built links, governed by domain reach and the input column; served columns granted to every role
- Fuzzy matching as scored candidates that never merge; most_recent in the entities check
- amendment: no entity-tag request without a tag right; an entity term cannot be renamed
- link-table governance, change-signal refresh, fuzzystrmatch, fuzzy threshold field
- References read through link-table governance; meta-roles take derived link rules and masks
- Entity graph router tests, declarable tables
- Entity graph UI: relationship types and edge declarations on the Entities page
- tag-change refresh runs on a background worker; refresh lock shared across loops
- found-store tests, text scan render spec, scan failure code
- The natural_language tag marks scanned text; no entity-search tag
- An entity's sources are its term's groundings, each with a role
- One generated relationship per table and entity; a one-type declaration stores no kind map as SQL NULL
- Serve each domain's link and edge tables as <domain>_entity_links/_entity_edges
- Scanner mints the name-node hub key; entity graph UI reads the declarations API's relationships
- Text scan matches every name a hub row holds
- Refuse an entity or grounding change the schema build would refuse, 409 before it is stored
- Conflicting in-domain identifiers veto a merge; Context Health lists the vetoed pairs
- Make/Open entity on the term panel; Entities page tabs, panel with groundings, canonical, edges; Polly rows; i18n
- Space each Entities tab's body below the tabs
- Relate each values table to its hub on hub_key
- Refuse unservable ontology column moves and edge declarations before storing
- Entity edges derived from association relationships; review tab, thresholds, relationship form edges
- re-derive on kind change, schema parity, e2e and integration specs for derived edges
- Text scan settings UI per built-in text entity, Polly row, locales
- Refuse a stored text_scan setting of the old shape by name; drop unused ENTITY_TYPES
- Settings tab scrolls the page (.page-aux); e2e wheels to the last type and Save
- frequency-weighted name matching, Fellegi-Sunter style
- Text grounding required, surrogate spaces from relationships, foreign keys as references
- Measure edge resolution rate and cycle shape fit on the serving engine
- Fuzzy candidates come from blocking keys
- resolve_entity ranks a hub row's names by their computed score
- Serve each values table under its own name; a names clash is a named refusal
- Every grounded association is an edge under its own Cypher name; type list unifies
- No surrogate role; rows located by table key, keyless tables reported
- ClickHouse with no store DSN starts; entity tables asked of the engine's own tables
- Tell entity error text through client_text; gate entity columns and stating reads
- Grounding UI alias role with separator; locale strings
- Use KIND_OF edge for key-column identifier groundings
- Scan status records the last built time, kept through a failed refresh
- Entities in environment trees; groundings in table files
- An entity is the entity block of its term
- Term detail Entity tab edits the term's entity block
- Entity badge in the ontology graph and the Entities map
- Retire relationship types and review; term edge alias
- Entity edges from confirmed term edges; term edges proposed by relationship kinds
- Keyed entities by their authoritative source key
- Build reads a derived view by its definition
- Key role in grounding constraints; keyed store and config tests; dialog render spec
- Keyed entity traversable from its table and connected by term edges
- Carry an alias grounding separator in the entity config block
- A values table reaches its hub under VALUE_OF, not the sources' IS_<ENTITY>
- Resolve by the deterministic ladder, fuzzy last
- fold_name keeps every script's letters
- Each link records the rung that resolved it
- An entity owns its properties
- An alias keeps its own text, folded on read
- Each domain's entity edges are their own hub field, qualified by the domain
- Answer an entity the store refuses as a 4xx and show it in the panel
- A table relates to its entity through its Class grounding before an owned property
- A resolution's statements name the qualified columns they select
- identity-joined locator sources; tests follow the superseded attribute role
- An attribute is never a link; a grounding column is not also an attribute; text groundings read the kind-of closure
- A table that needs a parameter is a lookup, never an entity source
- Leave a table that needs a parameter out of entity analysis
- A failed refresh is a named failure; an outdated link table is replaced and read as a named state
- Ask for and require rules of identifier kinds without stated rules
- Not a source is kept as a withdrawn grounding
- Alias lists section in the entity edit form and panel
- Alias lists in config, read-back and environment tree
- Main unit red after alias lists: tests follow signalled plans, column names, identity locator sources; Polly names alias lists
- Entity make/edit offers and saves no parameterized table

#### entities-ui

- Placeholder asks for an identifier kind's rules

#### entity-text

- Use curation_state, not origin, for entity_text_edges after K7 rename
- Use curation_state, not origin, for entity_text_edges after K7 rename

#### env

- Classify entity tables for environments
- entity_edge_types, rel_edges, col_rules carried in env file tree; entity_exclusions FK deferred

#### events

- Align mv_bitemporal_append type with datetime | None contract
- A retired view or deleted table leaves the running event loop

#### exasol

- Wrap execute() calls in BoundStatement.native()

#### executor

- Never raise a converted error as its own cause

#### federation

- Replica text columns read the driver's rows of the whole batch
- Landing is total; remove the not-landed refusal
- Every engine reaches the derived source it computes
- A created org's store seams skip the single-org attach walk
- Skip withdrawn sources in _walk_registry config.sources filter
- Exasol's DECIMAL read as a Decimal, money's float rounding rounds the double on Exasol
- run() holds the runtime's one DBAPI connection one statement at a time
- The API-result cache terminal holds the runtime's one connection under its lock
- run() holds the runtime's one DBAPI connection one statement at a time
- close() closes the runtime's held connection under _con_lock
- isolated_sync takes every runtime's declared connection_lock, no getattr default
- ClickHouse engine names its product so the server writes lowerUTF8
- Probe row-level replicas under Trino's RoutinesHead physical tree
- row_materialize is ignored for a code source the engine attaches; an attached remote GraphQL read pushes its key condition into one request
- A homed replica is keyed and addressed per calling region
- A calling region's read requests its homed replica in the home store; the home coordinator builds it under that region's rules
- The first landing of a never-expiring table advances the replica stamp
- An environment's attach walk reads its own source rows, not the deployment file
- The build runner takes builds a read awaits first, FIFO
- A DuckDB store read keeps its alias; DuckDB's interval text read whole

#### flight

- Answer an unexpected failure its message, not its traceback
- A failure mid-stream reaches the client as its message, not its traceback
- Answer a SPARQL SELECT as the table /data/query answers

#### flight-sql

- Bind before Prepare is answered by Provisa's unbound-placeholder refusal

#### glossary

- Table sync folds a thing's name and ids onto one term; prose is never a name
- A name of the thing a key refers to grounds to its class; demo glossaries follow
- description-like columns fold onto the class term; keys inferred where a table declares none
- _concept_of names an unregistered table; relationship upsert test stub returns registered tables
- Lookup table Class term no longer raises TermIsClass at seed
- Reject a proposed term edge, kept rejected and restorable
- Shelter assignment derives its draft Class
- A term whose columns all refer to a table's rows can be its Class
- class-tables names blocking columns by table and column
- PART_OF is the one term self-edge; realcustomers restores customer CHILD_OF customer
- An ontology definition table proposes no Class
- A table grounding releases the term's attribute columns in one change
- An identifier-tagged column of any table may be held by a class as a ref
- A one-to-one's source column is a ref to the target's class, so billing's customer_id keeps feeding the customer entity
- A view projecting a key unchanged is keyed by it and another definition of its Class; demo pet arrives grounded
- A config's class terms settle together; the sync's name refs re-place once the Class exists
- A valid-value term binds its column at one value
- Antonym value and orphaned value ref findings
- Main unit red after projections and first-registration tags
- A view concept drops its view_ prefix; first registration skips config foreign keys
- meta, ontology, ops and entities tables derive and ground no term; reads leave such terms out
- Only meta, ontology and ops are left out of the ontology; Context pickers offer none of them
- A table derived by lineage from grounded columns proposes no new term; a hub's refs are no evidence for its entity
- A column traced by lineage to a Class's column is that Class's ref, not a value column
- A table's sync resyncs every view or copy reading it
- A traced table withdraws the draft Class it proposed for itself
- A person-placed ref on an untraced lineage column survives resync
- A traced view keeps a curated Class it joined

#### glossary-ui

- Accept an antonym value, unbind an orphaned one

#### golden

- Recapture hasuramigration GraphQL goldens under Hasura names
- Recapture ontology entries for entityKind and alias

#### gql

- A path step reads one junction once per direction, not once per type
- to_serializable recurses into graph element properties

#### graph

- Lineage and ontology 2D/3D node caps, one table of caps, lineage filter
- Lineage flow layout fast at scale, ELK in a Web Worker
- Hidden node's exclusion goes on the MATCH binding it, IN list de-duplicated
- Generated Cypher names every label and type

#### graph3d

- Picking a node shows a hidden detail panel

#### graphql

- An aggregate root field answers its object without its nodes
- A query-kind command is a read field and mixes with table fields
- Tell a mixed query's per-field error through client_text

#### graphql_remote

- Detect more key-batch styles for loaders
- Declare the paging variable with the remote's after type
- Filter query-table cross-refs from plan and pass pagination to execute_remote
- Type a list-of-scalars field as a json column
- A REST-added remote GraphQL source records its built-in code at save, so the schema build writes nothing to the model after reading its stamp

#### groundings

- value-kind columns suggest attribute, not name

#### grpc

- Decide reflection per call, so a deployment secured by first-run setup serves it

#### grpc_remote

- Detect BatchGet/List-by-keys methods as loaders, fetch a join's keys a page at a time

#### guards

- Four main-unit-guard failures on 78b33f9495
- Requirement id out of bound_statement's error message (main's new copy)
- MCP tools within budget, no REQ id in product strings, replica digest suffix in one place

#### helm

- Derive init.sql org schemas from ORG_ID

#### i18n

- Plural forms for every count in ru, he, es, fr, it, pt; guard test
- Tour step 2 connector count from SOURCE_TYPES; {{count}} in every dropdown.moreMatch_one; TM refreshed; step3 title_many for es fr it pt
- Tour step 2 connector count from SOURCE_TYPES; {{count}} in every dropdown.moreMatch_one; TM refreshed; step3 title_many for es fr it pt
- Translate antonym_value and orphaned_value_ref findings

#### image

- Keep the uv wheel's executable in the image

#### install-host

- Retry the uv download with growing waits; curl timeouts on release downloads
- List release assets through the token-aware GitHub API curl

#### installers

- Shell installers download release assets through the GitHub REST API (618 jwt:expired)

#### integration

- Pin PROVISA_ENGINE=duckdb in mv_refresh_lineage test; pass pagination to execute_remote in github branded source test

#### json

- Write a Float-declared money column as a JSON number

#### landing

- tables_land reads the CodeHost reach the picker uses

#### library

- search_reference_library reads the sections' companion embeddings; passage store retired

#### library-ui

- Readers tab raises the document_domains request where the right is lacking

#### lineage

- Draw each transform on its own line in the flow preset
- Title each native box by its source and the native thing it reads
- A cut native title gives up its type label first

#### llm

- Ask table_description, column_description and glossary_definition models with reasoning off

#### main

- Weblogs glossary follows DERIVED BY LINEAGE; entities row names alias tables; 518 notes name no requirement

#### materialization

- Feed a code table from a view read through its expansion
- A view is never a native read; conformance summaries stay under the 1024k step limit
- A Class table never hides the parameters of the registered table of its name

#### mcp

- Entity tools resolve, references, neighbors, list, describe and requests
- System commands back MCP tools; list_metrics and query_metric converted
- Search tools backed by provisa.* system commands
- Stats tools backed by provisa.* system commands
- data-change tools backed by provisa.* system commands
- Admit provisa.* system commands by grant and meta reach; caller's env-owner rights
- provisa.graph_clear is caller-scoped, admitted by its grant alone
- Catalog reads as provisa.* system commands (MCP-CMD-META-READS)
- Command MCP links run in the chat through call_command
- search_terms carries links_not_grounding
- The tag tools admit a domain's editor, as assignTag does

#### mcp-chat

- A tool's ApiError reaches the model as its message, not '<status>: <message>'
- Cap call_command rows at run_sql's ceiling with its summary

#### metadata-export

- Publish product profile results to OpenMetadata and DataHub

#### metrics

- query_metric reads the metric registry; unknown metric is a named 404; no metric GraphQL link
- The server states each metric's dimensions
- Dimensions follow one-to-one; role-playing dimensions listed per path
- A metric's domains are derived from what it reads; filter and edit gate by them
- A metric composed of metrics saves and reads
- Drill across metrics of different facts

#### model

- Computed columns on registered tables -- model and save check
- Computed columns on registered tables -- model and save check

#### mongodb

- Build a pipeline table's replica by running its pipeline
- Resolve the source database secret references in the replica and row loaders

#### motherduck

- The extension gate names DuckDB 2.0.1, which MotherDuck supports, and 2.0.0, which it refuses
- Verify the Postgres endpoint against certifi's bundle, not libpq's system store
- Refuse a source pointed at a share at registration

#### mv

- A retired view leaves no build; tests name a table argument schema.table
- Watermark read raises and reads a view input by its definition
- A watermark read failure is recorded on the view or entity it fails

#### names

- Store model_names.table_id as BIGINT so served entity table ids fit
- A read with its parameterized table on takes no GraphQL field row of its own

#### naming

- Hasura-preset tables take no domain prefix; custom root fields served as set
- Move naming-ok comment to immediate predecessor line in refresh.py

#### nightly-e2e-core

- Ontology view reads each label's served domain property; a Class table never stands in for a registered table; specs follow/2281/1387 amendments

#### nl

- An NL SQL answer writes a money column as its number
- An NL Cypher answer writes a money column as its number
- A money property of a returned node is its number in an NL Cypher answer
- A money attribute of a returned relationship is its number in an NL Cypher answer
- Ask NL query roles' models with reasoning off; table selection budget 1024
- Scope a metric by every table it reads, through metric() references
- Resolve metric() references in the whole registry when scoping

#### notebook

- Every kernel loads provisa_client's cell magics; cells carry no setup cell
- %%sparql cell magic; /data/query detects SPARQL and answers a SELECT as rows

#### odata

- Generic OData V4 source as a built-in code source
- Bound a read's pages by the max_pages setting and replicate tables whole
- OData V2 services: EDMX 1.0 $metadata, SAP capabilities, V2 literals and response shapes
- Detect checks each table against the service
- 401 carries exactly one Basic and one Bearer challenge whichever the middleware added
- Replace auth challenges on 401, enforce Basic-first order

#### ontology

- Open as query reads the meta elements the graph draws
- Read budget follows the drawn cap per view, 2D 1500 and 3D 600
- Open as Cypher answers only the terms the walk reached, in the view's domains
- The technical tag excludes a column from the ontology
- Requirement ids leave view SQL; glossary view test schema follows entities and edge alias/status

#### ontology-view

- Draw no internal domain and keep the domain filter for everything drawn

#### openapi

- Detect key-batch loaders by style, explode and batch POST
- Classic OpenAPI tables fetch a join's keys in batches
- row_materialize by a table's key fetch; re-registration recomputes key fetches
- A new table's row_materialize is judged by the key fetches its spec gives it
- A GET answering a map of typed values is a typed table (petstore getInventory)
- built-in sidecar serves tables under naming-authority names
- built-in OpenAPI rows carry jsonb as JSON values; a code table's fixed arguments go on every call

#### oracle

- Write TIMESTAMP WITH LOCAL TIME ZONE as Oracle spells it and keep a TIMESTAMP literal's zone
- A table of a source read through its own SQL driver keeps the name declared
- Mark the LTZ type spelling as a writer step; register the zoned Oracle tables as Oracle stored them
- Mark the LTZ type spelling as a writer step on main

#### orgs

- Registry view leaves out sandbox-tier orgs; open and reap no longer rebuild it
- Record org deletion on the platform audit trail

#### pg-ext

- Catalog names the shipped bundles and their release address
- dry-run 46717409445 root causes
- Wheels artifact named provisa-pg-ext-wheels, as the PyPI publish leg reads
- Catalog imports release_tag at call time; the bundle smoke runtime has no SQLAlchemy
- dry-run 46744098356 root causes
- One quoted literal per shared_preload_libraries entry
- Create pg_analytics in its own schema so it coexists with parquet_fdw

#### pgwire

- Exasol's sqlCode and text read from pyexasol's error under the empty websocket DBAPI error
- A driver's error reaches the client in the driver's own text
- postgres_error reads each error of a chain once; a self-caused error looped to the deadline
- A statement on a demo org's source waits on the server it shares
- The catalog read takes the arrived statement; test doubles follow
- Keep a user-defined type name through nullif/coalesce/case in catalog result types
- The Bind count check reads the session's held statements, not a session method

#### pipeline

- Direct routing callers pass the governed tree; a domain operand is its base type
- Entitlement statement expanded on the loop, its org context kept; rule-order test names semantic_trees
- A repeated compiled read reuses the kept lowering, its text and route; no tree copy

#### pkg

- install-host passes duckdb-ext wheels to service on --assets-dir

#### polly

- Notebook code using provisa_client imports it and signs in
- Entities row names the Entities, Map and Settings tabs
- /commands page states source credentials as ${secret:NAME} references in secrets
- A blank round after a refused tool is asked to reply; catalog reads steered off information_schema
- Name failed tool calls in nudge; add ontology table shapes to run_sql

#### polyfill

- DuckDB's corr, regr_slope and regr_intercept at a level or non-finite variable answer PostgreSQL's
- DuckDB's regexp_count counts an empty match; mod, numeric_mod and int8_sum exact past scale 18
- DuckDB's lcm of integers raises 22003 past the type; array_to_string of NULLs only is the empty text
- DuckDB's percentile_cont of equal infinities is NaN; in_range of a time does not wrap; an empty bit string is refused; jsonb_delete of a 2-D text[] raises 2202E; initcap starts a word after a combining mark
- DuckDB's array_to_string of an array of more than one dimension joins every element
- DuckDB refuses int8_sum, mod and numeric_mod of a numeric past 38 digits by name; CAST('' AS varbit) is an empty bit string
- person_name(given, middle, family, suffix) on every dialect

#### ports

- Port lease moves to provisa.core; a run skips a block a live server still listens on

#### postgresql

- Read money as its numeric value

#### profiler

- GUID, name and address classification kinds
- Name lists deduplicated after normalising
- Name kinds never pass on a category; name and address kinds have fakes
- No name kind on a previewed category

#### r516-k7

- Fix 14 guard/inventory ratchet tests
- curation_state ADD COLUMN on existing entity_text_edges; drop old origin

#### reach

- Pg engine without identity directory reads code sources live in dev mode alone

#### reference_library

- Domain library tables: unique aliases, sync at build, e2e test
- Keep emptied domain tables; one first build, no periodic rebuild

#### relationships

- createRelationships creates many relationships with one schema build
- Kind control tests and UI fixtures
- Kind suggested by cardinality; startup suggests unstated kinds
- Shipped demos state each relationship's kind; config-stated kinds load confirmed
- Four kinds -- identity, lookup, hierarchical, related
- Kind checks on a schedule; lookup label exported as a datatype property
- The referencing column is the foreign key, the referenced one a key (#399)
- A join on a parameter column of a table the caller reads is within its reads

#### release

- Nightly blocks only on failed releases; published tagged alphas keep branches
- A requirement id in any case as a commit scope is dropped from the notes
- Connector block takes provisa-python-runtime from this run's wheels via a local index
- The gate takes a green run from the release branch a release was started from
- The gate takes a green run from the release branch a release was started from
- Pip download output goes to stderr, keeping connector build's stdout the block
- Dry run builds the Spark connector and fills the block as a release does

#### rest

- Nullable and JSON columns declared as served, 401 challenges, HEAD answered as GET
- json, array and bigint columns declared as served
- Refuse a command filter value the column cannot be compared with as a named 400
- Command GET parameters required when they declare no default; IR-typed arguments take their GraphQL scalar

#### result_shape

- A call with no PostgreSQL text raises UnnamedCall

#### results

- A result link names the org's own host under a declared base

#### reviews

- The graph step reads ratings and bought-together pairs built into the template
- A MongoDB pipeline table has no replica build; only the Neo4j pairs are built in
- Time the bought-with step once the template's replicas have landed

#### runtime

- A Test environment stays served while its runtime is built again

#### runtime-deps

- Download every GitHub release asset through the REST API (618 jwt:expired)
- Resend a GitHub release request answered with a gateway status (502/503/504)

#### runtime_deps

- Honour Maven 429/503 Retry-After in bundle and govdata jar downloads
- Back off a 429/503 without Retry-After instead of refusing

#### sandbox

- Regions nodes start once the sandbox tier is healthy
- Prepare the default demo's template first, requested demos next, failed ones last
- A supervisor runs each template and sandbox in its own process
- A sandbox is opened in its template's process and finished in its own
- The supervisor gives the templates' processes their turn in the tier's order
- The tier's reapers, VM idle stop and prefetch run once under its supervisor
- A visitor sandbox process preloads the embedding models of the demo it was opened from
- The sandbox machine runs the supervisor and the UI server reaches each process at its own port
- Each supervised child keeps its own telemetry folder and starts no protocol listener
- The supervisor brings the platform plane up at its start before reading stored settings
- The bearer gate leaves the supervisor's housekeeping call to its key check
- The release reap spares sandboxes opened since the tier started; a stopped process is refused as stopped
- Marker writers stage under their own name; child and build ports never handed out while held
- Demo templates and opens that failed after the cloud-dev patch
- Bound each sandbox process's control-plane connections; back off restarts
- Processes import neither spaCy nor torch at start; a sandbox handed to its own process is forgotten by its template's
- Each sandbox child's pgwire servers draw from a port block of its own
- Refuse a child pool below what runs in it at once; size the tier's budget to the floor
- Bound the children starting at once; a visitor's start goes ahead of background template starts
- A visitor waiting for a demo slot sees their place in line
- Give the sandbox tier ASKAMERICA_API_KEY at run time
- A demo template and its sandboxes prepare their built-in sources from their own folder
- Prune sandbox telemetry past sandbox.telemetry_retention_days, prune sandbox VM images and build cache, cap demo-store logs
- Relieve the control DB under the sandbox tier
- A cloned environment records its own schema's stamps
- A sandbox child runs no deployment boot; the supervisor boots the tier once
- Admin attach lets idle control-plane connections go
- Stop an idle demo template's process; an open starts it again

#### scheduler

- Register the rotating text scan cycle per org
- A demo template schedules no job of its own, so its prepare is the same at any hour; docker-image dispatch publish input

#### schema

- ADD COLUMN for root_fields, relation_kind, relation_kind_confirmed
- schema.sql DO blocks no longer swallow errors with WHEN OTHERS
- for_region reaches replica tables created before it

#### sdk

- Regenerate services stubs; check them in the unit lane
- Table tags= in every SDK, docs tag examples as tab pairs

#### search,catalog

- Searches and catalog listings reach only the domain filter selection

#### shutdown

- Background work stays refused until the databases have closed

#### shutdown,demo

- Bounded exit after stuck background work; demo servers checked before every backend start; refused sources logged in one line

#### site

- Regenerate source picker and counts from constants.ts
- Regenerate demos.html for the gleif card's landed wording

#### sources

- per-package source type descriptors and the two checks
- Descriptors declare reach, driver, adapter, landing, write and config facts
- The derived source is typed derived, a type with a descriptor, on every engine
- Registering a source of a seeded type is refused by name
- Code source types show live reach where the engine attaches them

#### sparql

- A sandbox's subject IRIs start with its own address
- Export an untyped relationship as a branch per vocabulary type, NOT type(r) IN dropping types
- Every org under a declared base gets its own-host IRI base
- SPARQL UPDATE writes the served label, not the type name
- An edge's relationship kind declares what a reasoner infers
- Wildcards reach only the domain filter selection
- Export resolves a served label to its node type
- _type_of falls back to nodes when nodes_by_table is unpopulated
- _type_of reads only nodes_by_table; fixtures fill it as production does
- A property of several classes has one owl:unionOf rdfs:domain in the RDF export
- The export route lowers the plan's rdfs:domain query with its other queries
- A property of several ranges has one union rdfs:range in the RDF export
- A term bound to a key column of a Class table is an object property in the vocabulary

#### start

- --faulthandler dumps backend thread stacks on SIGUSR1
- Wait on a named demo's seeder with docker compose wait

#### startup

- /ready waits for the boot's graphql-demo registration and its schema build; the smoke waits on /ready

#### stats

- Statistics caller errors are named 400s, never 500

#### store_config

- Withdrawn source excluded from runtime config upstream
- Separate export and runtime model readers

#### tables

- Register Table asks the Cache TTL per source, by its mode and the CodeHost attach rule

#### tags

- First registration applies identifier and technical tags of origin model
- first-registration tags pass the branch's unit run
- Technical on tables and domains leaves them out of the ontology
- A source supplies tags for the tables and columns it registers
- A code table's @table tags apply at admin registration or its code's first read

#### terminology

- Write grants become Writes, a restriction

#### tour

- The Roles step runs for a sandbox visitor; a failed page read stops the step naming it
- Show a failed start read in the status overlay stuck card
- Hasuramigration steps say the app queries run unchanged
- source-type count comes from SOURCE_TYPES, not tour.json
- source-type count comes from SOURCE_TYPES, not tour.json

#### transpiler

- Nested JSON objects written once on DuckDB
- A flat JSON object stays json_object on DuckDB
- Nested polyfill forms evaluate a repeated operand once
- Bind once only operands that are calls, outside forms a lambda cannot hold
- Apply Provisa-only grid functions (person_name) on postgres targets
- Stack meets main: empty statement writes empty, a type built by name has its name, correlated tests run the tree rewrite
- Never bind an operand holding a subquery in a DuckDB lambda; L tests read the parsed tree
- DuckDB tree steps read the nodes the parser builds
- Fill a template hole in a unit's place
- regexp_like is strict in its flags on DuckDB
- one-tree transpile writes what the text path wrote for the functions drops
- Driver bind style applied on the tree at the one render
- ClickHouse rounds money's cents double as it is, not cast to its Decimal
- ClickHouse lower/upper fold every letter per product
- TREE bind style; Qdrant reads statement.tree, no parse
- Bound render and qualified calls run on sqlglot's compiled build
- A kept statement is written for its bind style once; a repeat binds its values
- Register writer nodes so a dialect that already wrote still writes them
- Bitwise reading overrides loop in their own frame
- Trino DECIMAL literal keeps its precision and scale

#### trino

- Store catalog maps PostgreSQL arrays so REAL[] companion tables are created and read

#### ui

- Query it offers SPARQL by node key and OData for tables and relationships
- SPARQL table link follows Cypher; query-link tests count the OData $metadata read and use node-key predicate labels
- Ontology Open as Cypher/SPARQL with every layer: a constant link is no grounding hop
- Modal buttons carry keyboard shortcuts with key hints
- Split key hint from modalKeys for fast refresh
- Docs links to the Write Restrictions section; mock default read roles in OfferContracts test
- Cancel shows the Esc hint only while Esc closes the dialog
- List paging follow-up: one Security pager, non-table lists paged, 10,000-item tests per page group
- Table form edits root_fields with validation; server refuses invalid or taken names
- Data products SPARQL example finds the table class by node key
- Give list-paging table fixture rootFields
- The app opens on Sources for every role that can see it
- Modal key hints are plain muted text, not key caps
- The OData source form, with Detect
- The OData page bound field is medium, its hint readable
- Profile dialog offers no token section to the unsecured dev principal
- HomeEntry keeps the deep link query and hash through the landing redirect
- Profile dialog offers the unsecured dev principal no account actions
- NL page answers fill the height below the question, panels scroll inside
- NL Open in gRPC/OpenAPI run the handed read_mask and fields
- NL hand-off e2e drives the NL page; list items committed; no deep links in the docs frame
- Result panel title is a div, so a block title (NL's branch badge) is valid markup
- OpenAPI hand-off adds every list item before typing any, so no debounced item report is dropped
- A SPARQL SELECT draws each row's bound link type, not every type its query writes
- UI guards on main: Entities panel body, Polly row, required fields in proposal edit and OData Detect
- Entities filter finds every shown text, domain links, field docs; OData entity-set heading; head action style
- Library readers request help links its docs section
- Context > Entities uses the standard page container like Classification
- Lay the text scanning panel body out with PanelBody and PanelSection
- A SPARQL SELECT whose UNION branches write different predicates, none BIND-ed, draws one unnamed edge
- Restricted to shows topmost admitted roles, each expanding to its successors
- Entity columns client reads a list of entities per column
- Documents are not called a library in visible text
- A switch or tick's (?) opens its card; plain-words name frequency help in every locale
- Field help docs targets for grounding roles, relation kind, Closed, entity type names
- Field help docs targets for grounding roles, relation kind, Closed, entity type names
- 516 K12-K14: router mocks, Data Vault wizard createRelationships, detailHref in ColumnNameCell, reject validates via useRequiredFields
- Bump cross-spawn to 7.1.2 (GHSA-ghv9-86vm-4v8m)
- Entities panel actions as icons, body in Overview/Sources/Matching/References tabs
- Each Entities panel tab lays its sections out in its own PanelBody
- A page command's card stays closed while its own menu is open
- Commands page scrolls to its webhook rows
- A command's Query it line links every surface it is called on, MCP included
- Metric detail Query it line on every surface that serves the metric
- Link inherited role names in RestrictedToInherited
- Metric gRPC links use the served grpc name of provisa.query_metric
- Start graph Cypher and SPARQL editors empty with a placeholder hint
- Metric Query it opens the grand total with no arguments dialog
- Metric surfaces read the server's dimensions
- Navbar offers the Domains filter on the Context pages that take it
- Ontology graph focus offers every term and product the role may read
- SQL explorer Convert to API button and answer; metric GraphQL Query it from the converter
- Kind column on the Relationships list, suggested kinds marked
- Relationships rows hide their cells under columns that gave way
- Metric GraphQL Query it from query_metric's served field; MCP run_sql on table and relationship rows
- Convert to API open link in the dialog's FormFooter action row
- Convert to API draws no button bar on a tab with no equivalent
- Label the guid, street, address and name classification kinds in every locale
- Data nav group with Derived lifted; top bar Data, Context, Products, Explore, Security apart
- Grounded in tables follows the server's class rule and names blocking columns
- The term editor waits on class-tables in its field only; layout spec at 1280 and 1900
- Entities map is the page's embedded graph work surface
- r517 UI unit failures: dialog inventory, docs targets, list cell rule, corpus recapture, test scoping
- r517 panel head guards: head actions take PanelHeadStyle; EntityPanel a stated Duplicate exception
- r517 e2e core: no pre-save snapshot replayed on reload; graph menu clicks an uncovered point; table pick types to narrow
- REST docs open with tags collapsed and the handed call opens its tag; a write marks the snapshot stale until its refetch; graph menu clicks the node body
- Graph opens with the fewest edge crossings found off screen
- off-screen layout copy keeps each node's size
- Picking a table as a term's Class releases its attribute columns; pickers offer no system-domain table
- ProvisaGraph undims when the pointer leaves the graph
- Graphs leave parameterized tables out by default
- A view's projected key shows as a key
- Entity grounding picker shows Undecided apart from Not a source
- Make an entity starts a withdrawn column at Not a source ahead of its suggestion
- Entity Sources tab lists sources first, Not a source behind one closed expander
- Success confirmations are green auto-closing toasts
- Created views keep the panel rhythm without the green banner
- Admin tab saves confirm with the success toast; restart stays an inline warning
- Spark cluster and mail platform saves confirm with the success toast
- Entity Sources tab draws no empty Attributes or Canonical sources section; Groundings title, no intro
- Entity Aliases is one section of typed entries and alias tables; typed entry wins
- Read a reached table's parameter columns with no alias past the root
- Entities page explanations behind the (?) beside their titles, none inline

#### ui-tests

- Stub fetchEntityColumns in test setup so column cells make no relative-URL fetch in jsdom
- Mock useSearchParams in sql-no-query, hoist idb-keyval store, stub refresh-policy preview

#### unit

- Main unit reds: entity visibility through column_served, entity DDL classed, clone and init_schema doubles
- client_text in data-change and search commands; Polly entity rows; realcustomers init-complete name and front-coverage golden

#### vector

- natural_language embeddings and the search_text table function

#### views

- A reader's row rule on a view's input holds when the view has rules of its own

#### wikidata

- Offer only neighbour classes with instances; wait out 429 Retry-After

#### xml

- table_to_xml writes a money column by cash_out, not as its number
- Money array elements written as cash_out text in table_to_xml

#### General

- Pro HA add-on standby coordinator, 30 s repoint on a dead engine
- Recover a dead isolated engine on the query path
- Pro HA standby shard and 30 s repoint on the GKE provisioner
- Retry a failed demo template by itself; wait for the demo stores' Kafka to serve
- Wire k8s standby recovery, serving-shard wake and pair release
- Clear runtime_sources for withdrawn/deleted source in reconcile_sources
- OData 401 carries exactly one Basic+Bearer challenge; atlas term count 5
- DuckDB polyfill K26 edges — INT_MIN/MAX, in_range overflow, lpad/rpad empty fill
- DuckDB bpchar/varchar typmod INT_MIN no longer overflows; drop 8 fixed duckdb entries from functions.json
- Mark the K26 polyfill form templates as the template step
- Uncompiled tables visible to governance callers in relationship listings
- json_object(NULL::text[]) reads as PostgreSQL's plain call
- Narrow _of_cast_to_array so named-path JSON_OBJECT(':' syntax) reparses cleanly
- Gleif served by the sandbox tier and in the GraphQL golden; demo image test; no REQ id in a message
- Sandbox tier holds 48 processes: 31 templates + 10 sandboxes with headroom
- Ship 517 without the gleif demo (known issue; walk fix #397/#398 on main)
- Source procedure call and driver SQL tap take statements
- Pgwire timeout names its setting over the source's cancel; DataZone revises an outdated form and asset type; dataplex counts six term links
- built-in OpenAPI code calls the source's own base_url; metadata exports expect the customer Class; catalog read-only counts table writes only
- built-in OpenAPI code is written with its base_url's references resolved in the server
- Route platform rights in import_router through platform_rights()
- Integration tests follow ONE FIELD and DERIVED BY LINEAGE; test state names no commands; banksecrecy grounds computed-column terms by edges
- Graphql command test's remote names its operations per run

## v0.1.0-alpha.518

Released 2026-12-09.

### Changes

#### release

- Connector block takes provisa-python-runtime from this run's wheels via a local index
- The gate takes a green run from the release branch a release was started from

## v0.1.0-alpha.515

Released 2026-11-29.

### Features

#### API & Integration

- For all remote schema adapters (GraphQL, gRPC, OpenAPI), a root query/GET operation whose return type is a scalar (not an object or message) MUST be registered as a tracked function with `return_schema [{"name": "value", "type": <scalar_type>}]`, not as a virtual table.

#### Authentication

- A claimed platform-admin slot lands the administrator in a populated deployment, not an empty one.

#### Authorization

- The deployment can never be left with zero platform_admins.
- Pressing delete on an organization downloads that org's configuration before the deletion is confirmed.
- Deletion scrubs personal data while preserving the record that the deletion happened.

#### Boot-Time Replica Landing

- Split 2026-11-27 from (Boot-time replicas are schema-only and idempotent) after verification.

#### Clustered Deployment Configuration

- Secondary nodes in a cluster deployment run application tier only (Provisa API/UI + in-process protocol listeners on ports 3000, 5439, 7687, etc.).

#### Compiler & Schema

- Apollo Federation v2 subgraph support: when enabled, Provisa generates a Federation v2 compliant schema with @key directives on entity types (derived from primary keys), _service and _entities root fields, and batch entity resolution.

#### Control Plane & Deployment

- WSL2 Windows deployment: `start-ui.sh` and install scripts detect WSL2 environment and adjust host network bindings accordingly.

#### Data Catalog Integration

- Every metadata export target has an end-to-end test against the real service, and no target is complete without one.
- Split 2026-11-27 from (Data contracts per output port (ODPS/ODCS)) after verification.

#### Data Discovery

- The create_source mutation (provisa/api/admin/schema_mutation.py) shall support an opt-in discover_tables_now flag that, when true, triggers an automatic background crawl_directory call immediately after source creation succeeds.

#### Data Quality Sources

- Split 2026-11-27 from (Profiler classification kinds (SSN, IBAN, cities...)) after verification.

#### Kubernetes Deployment

- Helm chart cert provisioning must be a values.yaml toggle: supply an existing TLS Secret name, or specify cert-manager issuer configuration to auto-provision certificates.

#### Naming Convention

- Split 2026-11-27 from (naming authority) after verification.

#### Onboarding & Entry Points

- Website-to-SaaS entry-point wiring: the marketing site's primary CTAs (calls-to-action) map to the specified onboarding paths: "Try it now" initiates an anonymous ephemeral sandbox session; [SUPERSEDED by a private commercial requirement, 2026-10-03 -- is superseded; on a deployment that sells the org, org creation waits at awaiting_checkout until a subscription pays for it.

#### Platform Admin Break-Glass Access

- Split 2026-11-27 from (Seeded break-glass platform admin account) after verification.

#### Profile Runs Terrain View

- Split 2026-11-27 from (3D/2D graph stage: best view, layouts, lanes, one ontology graph) after verification.

#### Registration & Governance

- Catalog preparation is centralized per query language.
- Maintainer 2026-11-25.

### Changes

#### auth

- Test instances and demos seed an org_admin by first-run setup, not the config superuser

#### boot

- Wake the engine shard in the background, never on the boot

#### clickhouse

- Refuse a server before 26 at connect; test on ClickHouse 26.10 with UUID
- array_cat, arrays of two dimensions, hash_array, width_bucket, json_array_length and instant edges
- State instant rows' refusal by name; array_cat's form replaces its refusal
- regexp_replace and regexp_substr of the empty pattern answer PostgreSQL's
- regexp_replace's Nth match from start of an empty-matching pattern searches as PostgreSQL
- A streamed DIRECT read converts its batches as a whole read does
- Read PostgreSQL's regex escapes as PostgreSQL does before RE2
- ASCII digits in regex escapes; tests follow the RE2 form
- Substring of a pattern, SIMILAR TO, the Nth match's pattern, column patterns and leftmost-first matches read as PostgreSQL does
- The catalog's regex functions read their pattern as PostgreSQL does
- Literal readers raise PostgreSQL's range errors; numerics held to 38 digits each side
- PostgreSQL's longest match where RE2 chooses another, and six-argument regexp_replace
- A constant pattern of regexp_replace from a start is read where its checks pass; stale regex tests follow the RE2 form
- Hold dates and timestamps outside 1900..2299 in calls of literals
- A constant range past a far bound raises 22000 first; measured and expected follow the hold
- A pattern that can match the empty text is searched as PostgreSQL searches it
- Money times or divided by a NaN or infinite float raises 22003, not CH407
- Money times or divided by a float with a NULL argument answers NULL
- Scale is the Decimal type's; mod reads its literal arguments
- One DIRECT Arrow conversion for every read; DateTime in the server type's unit
- Engine integration tests on ClickHouse 26.10
- Two result columns of one name answer as PostgreSQL's

#### commands

- A quoted SQL literal is read as its argument's declared type
- Relation argument table names its served name, read governed

#### compiler

- A window's or FILTER's call is named for its function, as FigureColname names it
- A governed relation under a mixed-case alias is quoted with the qualifiers that read it

#### conformance

- functions.json from run 45541980979 on 655b434255, nothing below the floor
- A float's last-digits difference from an engine's math library is a documented difference
- Take the two fixed clickhouse-server float cases off functions.json
- Take the two fixed regexp_replace cases off functions.json
- mysql-family interval_out/intervaltypmodout refuse by name, not wrong answers
- clickhouse-server base passed 2091, edge served 1820 as run 45686505128 measured (dexp/dlog1 are documented differences, not passes)
- Measured tables read each overload's samples; ClickHouse DESCRIBE in its driver

#### cypher

- graph-schema names a junction by its registered table; Open as query e2e reads the prettified hand-off

#### deploy

- cloud-dev deploy installs a release from its own artifacts
- Verify the cloud engine path with no account after a reset
- Release deploy replaces a stack whose API is down
- Release deploy runs the installer rendered from the tag's terraform
- Release deploy rolls the shard to the release's engine images

#### discovery

- Hybrid Score, key match, empty confidence, likely coincidence

#### drivers

- ClickHouse reads DIRECT results as Arrow, each value the row read's

#### erd

- Node cap of 300 and the ERD filter

#### functions

- Read a command's relation argument whole, held to the role's hard row cap
- Hold a relation argument to the default row limit unless the role holds FULL_RESULTS

#### geometric

- poly_contain is lseg_inside_poly's recursion on ClickHouse, DuckDB and Trino; length of a shape by its type; ClickHouse bounding box

#### graph

- Apply an edge's restyled label room at once, so its label box is re-measured

#### graph3d

- Ontology All hops opens as a typed, bounded Cypher walk
- Ontology opens as Cypher in every state; RETURN DISTINCT of graph values runs on PostgreSQL

#### integrate

- Tests and grid rows follow the merged ClickHouse stack

#### ontology

- Open as query offers SPARQL wherever it offers the view's Cypher

#### polly

- State how code functions are tagged (@table, @query, @command)

#### polyfill

- DuckDB timestamp edges answer or raise as PostgreSQL does
- DuckDB's date-against-timestamp tweaks stated in the tweak guard; a statement sqlglot cannot read is left to the transpile
- ClickHouse timestamptz_larger/smaller and isfinite answer edge literals exactly
- DuckDB cot of a zero is infinity; an infinite instant's difference refused by name
- An instant's difference is DuckDB's row alone; other dialects keep their own
- regexp_replace g of an empty-matching pattern on ClickHouse searches as PostgreSQL
- Engine and source hint rows in the grid and its pages
- Area of a shape on DuckDB's whole path is geo_ops' row form, NaN and infinities included
- DuckDB's Date wrong answers: extract and age of an infinity, interval scaling rounds half to even
- DuckDB's sum(interval) past a field raises 22008; a mark in DuckDB's echoed cast column is no raise

#### provisa-graph

- Each node role its own colour across kinds; sidebar legend in its view's canvas colours; ERD edges in the shared edge colour

#### regex

- An empty match where a non-empty one ended is replaced as PostgreSQL replaces it on DuckDB, Trino and openGauss

#### registration

- Refuse a column typed as NULL

#### sandbox

- Suspend the idle sandbox VM and detect a down VM in seconds

#### security

- Default read roles org setting; restriction cell compares with it

#### telemetry

- No compaction removal while a query may open a landed trace file

#### transpiler

- Folded refusal raises by engine capability, CAST where provisa_raise is absent
- Integer forms' unchosen branches are total on embedded ClickHouse
- Mod and gcd of integers and mod of numerics answer or raise as PostgreSQL on ClickHouse
- Type I/O reads time 24:00:00, timetz offsets to 15:59 and dates BC; 24:00:00 reaches the client
- An unaliased polyfilled column is named as PostgreSQL names it: ?column? for an operator, the type for a cast

#### ui

- Open a GraphQL query handed to the explorer prettified
- Graph detail panel hides and shows by its edge handle
- Command Visible To fields are the multi-select of the org's roles
- A saved or deleted command rereads what the role is served
- Command Returns shows its dataset's shape
- Page header actions overflow into a (...) menu; one (?) per page header
- A query forwarded into the Cypher explorer always runs
- A write CALL or a query with parameter placeholders opens unrun in Cypher and SPARQL
- Open every docs link in a new tab through DocsLink
- The Cypher frame's stats view scrolls inside the frame
- Product map is an icon-only header command
- The role inheritance graph drawn as before: one box per role listing its capabilities
- Every shared graph draws compact nodes
- Graphs open at no more than natural size; a group is as wide as its title
- Review samples finish button reads Reviewed data
- Source detail panel tabs: Overview, Settings, Governance
- Profiler settings take their section on the field, per the form guard
- Read grants cells name granted roles as chips, +N lists inheriting roles, three rows tall
- Read grants cell cap uses the chip height itself; the badge height var is scoped to the badge
- A field (?) closes on Escape from its icon
- Read grants cell links each role name to its role
- A column role list is a restriction, labelled Restricted to
- A restriction admitting only the default readers shows nothing
- Ontology page head overflows its commands into (...) like every page
- Every dropdown shows at most 100 options and says when more match
- The more-match hint in every locale
- Point grants docs targets at "Read constraints and grants"; link default read roles help
- Discover suggestions show Score, Key match, Confidence, Jev; tick by the hybrid

## v0.1.0-alpha.514

Released 2026-11-28.

### Features

#### API & Integration

- Every GraphQL one-to-many nested path must expose the same query arguments as the related target table's root query field.

#### Access requests

- Maintainer 2026-11-07: two scenarios, and roles and access rights are never edited directly in production.

#### Admin UI

- Maintainer 2026-11-11: consistency across the 2D diagrams has been hard to keep, so every 2D graph view (the ERD, the graph explorer's lane diagram, the ontology graph and any later one) is drawn by one component of Provisa's own, built on the existing graph library (cytoscape), and by nothing else.
    - Every graph keeps its view's mode on resize; lanes bend pairs apart; fit goes below the least zoom
    - The Lineage page drawn by the one graph component, as the 2D ontology graph is
    - The flow preset puts a group fold node last; flow tests
    - Network graph takes the shared hover command bar; 3D bar order; lineage enlarge icon
    - Lineage edges carry their transforms in both views
    - One image export module for every graph; frame header keeps data downloads only
    - Lineage layouts give edge labels room between layers and lanes
    - One fit control, 3D zoom in/out, pan and zoom hint on every graph
- Maintainer 2026-11-11: a list such as Registered Tables gets long for a developer, so rows can be selected and deleted together.
- Maintainer 2026-11-12: three pairs of words each mean one thing, in every label, tooltip and accessible name of the UI.

#### Authorization

- Removing a person from an org is an org_admin operation and it removes them from both planes. [SUPERSEDED by amendment, 2026-10-03 -- Describes the pre-implementation state; the route is now org_admin-gated and removes both planes (orgs_router.py:1089-1095).
- platform_admin is a purely control-plane role with ZERO data capabilities anywhere, including root.
- Maintainer 2026-11-05: security choices link to the organization's policy.
    - Tags list shows counts; the panel groups where applied and what depends on it

#### Boot-Time Replica Landing

- Boot-time eager landing for MATERIALIZED sources must create schema-only (zero-row) replica tables, not full data copies.
    - Boot copies no rows into a replica

#### Branded API Sources

- Branded source types implemented over the generic API sources.
- A source built from a published API specification carries exclusions: operations and request arguments of the specification that the source does not offer.

#### Business Glossary & Ontology

- A term stays the curated word, a SKOS concept, and its OWL role is derived from what it grounds.
- The glossary's Generate with AI menu gains From a document: a steward provides a document (PDF, Word, Markdown, HTML) and the glossary proposes the concepts it defines and uses (business concepts, roles, organization types, policies, processes, regulations), never named individuals (a particular person, company or policy edition).
- An org keeps a reference library: documents relevant to its ongoing work in Provisa (policies, regulations, contracts, specifications, standards), added as a file or an http(s) URL.
- Maintainer 2026-11-11, from a comparison with Entropy Data.
- Maintainer 2026-11-14: 'just show a list of differences with Accept buttons'; 'predetermined choices made by the data steward on how to handle diffs'; an ontology 'is just added to the catalog list'; 'the catalog list is where you declare how to handle diffs'.
- Maintainer 2026-11-14: 'when keeping things in sync you must have soft deletes'; 'we can't reuse a retired name. it was retired for a reason'; 'without knowing why something was renamed you can't tell what the right approach would be'.
    - A merge retires a glossary term or domain it removes
    - A code table the engine attaches is still fed by its relationship's join; env-copy test follows domain retirement

#### Catalog Explore

- Polly can operate the UI in the user's browser: navigate to a screen, fill in fields, choose options and press buttons, visibly, so the user watches each step happen.

#### Chat UI

- Polly's spend is metered and, in demo sandboxes, capped.

#### Column-Level Masking

- Maintainer 2026-11-25.
    - JSON template fake tests, scenario e2e and lane timing
    - Adequacy computes a sample's fakes by the statement a faked read sends
    - set_column_fake's template note within the tool size budget
    - Digest a JSON column as its canonical text on every engine

#### Command Line

- Maintainer 2026-11-08.

#### Commercial Website

- Maintainer 2026-11-09.
- Maintainer 2026-11-09.

#### Compilation Caching

- Raw-SQL-text surfaces (pgwire, Flight SQL, HTTP Cypher-to-SQL, Bolt) should cache the compiled physical-to-semantic table-ref rewrite, keyed on SQL/Cypher text or parsed shape, to avoid re-executing make_semantic_sql on every call.

#### Config Export

- Config exports carry JSON Pointer refs for internal cross-references plus composed physical resourcePath URIs for data elements, enabling external validators and interchange converters (Ossie/DDN) to resolve semantic and physical locations without second passes.

#### Control Plane & Deployment

- Control plane module (`provisa/control_plane/`): manages SLA monitoring, quota enforcement, and cluster health aggregation across multi-tenant deployments.
- Helm chart (`helm/`): Kubernetes deployment via Helm chart.

#### Cypher Mutations

- [SUPERSEDED by 2026-10-27 -- the consolidated design below replaces every earlier text of this requirement.

#### Data Catalog Integration

- Semantic URIs (provisa:// scheme) on metadata-exported assets, addressed by business identity, self-describing to the point practical: kind is stated in the URI path at the leaf transition and domain nesting is unmarked (homogeneous).
- Catalog upsert preserves human enrichment: an attribute-ownership contract for every exporter.
- The Data Product detail panel shows a computed, read-only "Related Tables" section: tables one approved relationship away from the product's member tables (source or target of a relationships-table row where exactly one end is a current member), each annotated with the connecting relationship's alias or cardinality.
- The data product export publishes Provisa's data products as listings in the internal catalogs an enterprise's other data teams use.
- Catalogs are their own admin panel, and Provisa both publishes to and reads from them.
- A data product (ODPS) declares a data contract (ODCS) for each output port, stored with the product rather than generated at export: the port's schema (its member's columns), its promises, a structured SLA (freshness from the member's declared freshness) and its terms.
    - Consumer views name each column by its query name; access said once
    - consumer-view column hover finds an aliased column's term by its query name
    - Contract logical-type promise check
    - Check every offer contract on a dataset against its source types
    - type-check members with no cache_ttl once after each model build
- A data product organises an access request.
    - Split suggester guard so counting never requires sign-in

#### Data Discovery

- `crawl_directory` (provisa/file_source/crawler.py) shall accept `simple_links: bool = True`, `same_domain: bool = True`, and `exclude_pattern: str | None = None`, threaded through `_walk_fsspec`/`_walk_fsspec_recursive`.

#### Data Governance

- User attribute sources: the IdP is the system of record for attributes it provides (OIDC claims: groups, department, region); locally-administered user attributes supplement what the IdP does not carry.
- Both IdP-sourced and local attributes resolve into the same `user.*` namespace consumed by RLS predicates; predicates are source-agnostic.
- The `deprecated` system tag applies to every object of the model: metrics, commands, roles and row-level rules, as well as source, table/view, column and relationship.

#### Data Quality Sources

- The profiler classifies columns from their profiled values, as Purview's classification rules do.
    - Custom classification kinds on Context > Classification: + Kind, edit, duplicate, delete
    - r514 e2e core: results keep their least on screen; specs follow/2147/2259/2277

#### Demo Provisioning

- provisa.dev has a live demos page with one card for each published named demo: its title, description and screenshot, and an "Open live demo" button.

#### Developer Experience

- Maintainer 2026-11-04: the repository carries a dev container definition (.devcontainer) that VS Code and GitHub Codespaces open as is.

#### Docker Image Build

- The provisa/provisa:local core Docker image must have the built React SPA present in static/ at image-build time; CI core-image jobs must run the vite build into static/ before `docker build`.

#### Domain Hierarchy

- Add hierarchical domain structure via parent_domain_id to Domain model, with flattening applied at execution time to governance, addressing, and access control layers.

#### Domain Model

- When use_domains=false, domain_prefix is forced off (internally overridden to false) and domain-based access gating is bypassed entirely.

#### Enterprise SaaS

- Jira Cloud is a source type (jira) read and written through its own Apache Calcite adapter's bundled pgwire server, as ServiceNow is: an API with a query language is read through Calcite, JQL taking what can be pushed down.

#### Environments

- Every environment operation is available from the provisa command line, because an environment change is rarely the only thing happening: it lands beside a schema change in a source, a deployment, a data load or a test run, and those are scripted.
- Environments take their shape from two exemplars, and which one governs is decided per half of the design rather than argued case by case.

#### Extensible Functions

- Command calls take bind parameters and column references as arguments.

#### Federation

- (Amended 2026-09-28, LIVE-TESTED, mixed per-source verdict:) Evaluate Supabase's `wrappers` framework (github.com/supabase/wrappers, Apache-2.0, pgrx/Rust) as a SUPPLEMENT to, not a wholesale replacement of,/'s dedicated per-source FDWs.
- (Amended 2026-09-28, scope widened to include mongodb; see's policy decision) A captive-Postgres pattern for source types reached via Supabase `wrappers`: SaaS-API types (Stripe, HubSpot, Airtable, Notion, Auth0, etc.) AND mongodb specifically.
    - A GET whose rows have no properties is untyped
    - Brand token_params sent with the client credentials grant
    - Find next-page cursors nested at any depth or in camelCase
    - Brand version header from the spec's own header parameter, per operation
    - Carry the per-operation version on the loaded endpoint
    - Read the rows of a response that is the rows or a page wrapping them
    - Every brand header reaches the built-in OpenAPI code source calls

#### Federation Engine Abstraction

- Spike: generalize time-travel (as_of) from a hardcoded Iceberg/Delta source-type special case to a general connector capability, so time-travel can be synthesized over non-versioned sources (REST APIs, MongoDB, etc.) from materialization snapshots.

#### Glossary Admin

- The Ontology page's filter controls are shorthand for a SPARQL query that scopes the graph. [SUPERSEDED by 2026-10-22 -- the SPARQL button is the "Open as query" control of every graph view (OPEN AS QUERY below).
- The Ontology View reads, on the server, the graph it draws, and the query it reads is the one Open as query exports.
- A glossary term's read view shows the term's neighbourhood as a small graph laid out left to right in layers: the terms whose relationships point to this term, the term itself, the terms this term's relationships point to, then what the term refers to (the columns it is applied to, and for a Class term the tables).

#### Governance Column Visibility

- What is public is available to all domains.

#### Graph Query

- Common APOC calls work unchanged against Provisa's Cypher surface (HTTP and Bolt), scheduled before green because agent frameworks depend on them: LangChain's Neo4j integration and similar tools call apoc.meta.data / apoc.meta.schema to learn the graph's schema before writing Cypher.

#### Hasura Migration

- Maintainer 2026-11-09. dbt survives: a team keeps its dbt project and goes on running it. [SUPERSEDED by 2026-11-09 -- dbt survives, so it is a source that stays in sync and not a one-time import.

#### Identity

- Maintainer 2026-11-07: requests and other work are addressed to roles, and where membership comes from an identity provider Provisa does not know who holds a role.

#### JDBC/ODBC Integration

- Maintainer 2026-10-30: all metadata pgwire presents lives in the meta domain. pg_catalog and information_schema are answered from it, so there is one source of what a table, column, type or relationship is, and no second store of metadata. pgwire may still rewrite a client's statement and add what true PostgreSQL shows and the model does not hold, such as additional roles, so a client sees PostgreSQL, but it holds none of the details itself.
    - Register reg* OID-alias types in SQLAlchemy ischema_names
    - Update graphql meta-model golden for regproc type recognition
- Maintainer 2026-11-02: the Rust DataRow encoder (experiment J483: 14.5x text, 40.8x binary on 5M rows) replaces the Python path, and its blockers have to be resolved: named time zones, nanosecond units, date64, every type pgwire serves (inet, cidr, money, geometric, range, tsvector, xml, catalog types and their arrays), the raw DataRow passthrough and the row coercers.
    - Engine image pin and column_types contract error
    - Extend _await_ready deadline during rolling image update
    - Three root causes for NixOS CI failures
    - Run the perf demo's ClickHouse on 26.8 so its DIRECT source connects
    - Apply bytes_where_not_text on DIRECT read path
    - Build the Linux provisa wheel from source for Build image
    - Compile the source-built wheel with the pinned rustup toolchain's cargo
    - Build image builds the provisa wheel from source after the cache and the release, rebuilding a stale one
    - List the build image's release-wheel fetch on the pip-path guard; ziglang 0.17.1

#### JSON Columns

- [SUPERSEDED by (amended 2026-11-11, TYPED ARRAYS ARE AN IR TYPE), 2026-11-11 -- an array of a primitive is now a semantic SQL type; structs and maps stay JSON.

#### Kafka Sources & Sink

- Schema Registry integration: fetch Avro/Protobuf/JSON Schema from Confluent Schema Registry.

#### MCP & AI Integration

- Maintainer 2026-11-13: asked which values of a column may indicate non-compliance with a cited library section, the assistant writes a candidate condition from the section's text, runs it as a governed query under the asker's rights, and reports counts and examples as "may indicate", quoting the section and saying the counts cover only the rows the asker reads; it never states non-compliance as fact.

#### Materialization Store

- An aggregate query is answered from a fresh materialized view that pre-aggregates its table, with nothing declared (Amended 2026-10-14, maintainer ruling: the earlier catalog rewrote the SELECT list to the bare columns its aggregates used and re-applied filters to pre-aggregated rows, which gave wrong answers, and nothing set serves_aggregates, so it never fired).

#### Model Propagation

- A model or governance change reaches every worker and every instance.

#### Model Store

- The model store.

#### Multi-Tenant Onboarding

- Self-service multi-tenant onboarding with four coupled workstreams: (1) sign-up → create-org → become-org-admin workflow where any authenticated user creates a new organization (org_<id> PG schema + role_<id>), specifying zero or more allowed email domains that will auto-join via domain matching, and becomes its admin, replacing the single-admin bootstrap gate; (2) split super-admin roles into platform-scoped (tenant/org/user/billing/provisioning management, zero standing data access) and org-scoped (data plane: sources, model, members, secrets within one org_<id>), with cross-plane data access requiring audited, time-boxed break-glass elevation; (3) request-to-join by known org identifier (org name or GUID), reusing the approval queue pattern from creation_requests; (4) domain-based auto-join where a user's verified email domain is matched against an organization's allowed-domains list captured at org creation, automatically joining the user to the org if a match is found.

#### Naming Convention

- Maintainer 2026-11-07: SQL names are case insensitive.

#### OpenAPI Auto-Registration Connector

- Maintainer 2026-11-21.
    - Each engine attaches a dev-mode code source through its pgwire sidecar
    - Save openapi and graphql_remote sources as built-in code sources; the runtime serves them
    - A Postgres engine attaches dev sources without the identity directory
    - built-in code is read and hosted with -B so no bytecode changes its content hash
    - A COPY's format name may be quoted; pgfront and catalog tests for ClickHouse
    - ClickHouse sidecar integration tests
    - Push _nf_ conditions into ClickHouse governed subqueries
    - Push _nf_ conditions into subqueries on every compiled front door
    - Parse postgres-dialect SQL with postgres in push_nf_into_subqueries; fix Cypher type
    - Output clickhouse dialect from push_nf_into_subqueries; fix Cypher type to IS_REGION_DETAIL
    - push_nf_into_subqueries stays PostgreSQL, finds FROM and unqualified parameters; front-door tests name real labels and pass the parameter
    - An attached read's text argument pinned to byte order is its literal

#### Operational Views

- Management/operations reporting is delivered as defined views in the built-in ops domain, extending the registry mechanism (_OPS_LOG_TABLE_VIEWS + _seed_ops_domain): each report is a view joining query_audit_log to catalog metadata, registered as a first-class ops-domain table so it is queryable through every governed surface (SQL/pgwire, GraphQL, Cypher) under role + domain access control.

#### Performance Benchmark

- The benchmark contract has governance knobs: row rules per table, the share of columns masked, central redaction on or off, role inheritance depth (derived roles included) and telemetry on or off.

#### Performance Benchmarking

- The perf benchmark tooling should produce results in a format suitable for public marketing presentation, comparing throughput (bytes/sec, QPS) and latency (percentile distributions) across federation engines (duckdb, postgresql, trino) and transports (pgwire, Bolt, HTTP, Arrow Flight).

#### Platform Admin Break-Glass Access

- Platform super-admin is a seeded local break-glass account (username + bcrypt password via simple auth provider), created at install with an installation-generated random password.
    - Seeded break-glass platform-admin account
    - Banner copy fails loudly and records the run last; skip-path test names the password change
    - sign-in answers password_change_required with the break-glass change-password form

#### Profile Runs Terrain View

- Every 3D stage (BaseScene: the graph explorer, the inline product graph, the Ontology View and the profile graphs) shows the most information it can from where it looks.
    - A connected ontology graph is one query
    - A nested where is applied by the grouped read
    - The one ontology query is a reach filter
    - The ontology count stays at the root; the read carries the reach
    - A junction field's grouped read is its relationships' COLLECT

#### Protocol Conformance

- Maintainer 2026-11-04: the PostgreSQL drivers' own upstream test suites run against a Provisa test instance over pgwire, as CockroachDB runs them against its own server: pgjdbc, psycopg, asyncpg, npgsql and pgx, each at a pinned upstream version.
- Maintainer 2026-11-11, on conformance discipline.
    - Each grid row prints its provenance from the test configuration

#### Public Data Publishing

- Publishing is a governance grant, not new machinery: each org has a built-in 'public' role starting with ZERO visibility.

#### Query Governance

- Every call to provisa/federation/runtime.py's execute_engine (and any other physical execution primitive) MUST pass an explicit, typed authorization argument, never a bare SQL string with no accountability.

#### Registration & Governance

- Maintainer 2026-11-18 ('all AI assisted features should narrow their concerns to the filtered domains (for example the ontology relationships assistant should only work against the selected domains)').
    - Normalize domain id in find_table_id scope guard and DB query
- Maintainer 2026-11-20.
- Maintainer 2026-11-20.

#### Role Assignments

- Maintainer 2026-11-07: access to specific tables and columns is often per person, and a role per person explodes.

#### SPARQL

- A sparql source may name a reasoner, HermiT first, and an OWL axioms file.

#### SPARQL Query Frontend

- Later: SPARQL Update is lowered to the governed writes that exist: ontology curation (under its rights,), mutations and commands.

#### Schema Registration

- The model records the precision and scale of a numeric column.
    - Exact decimals in Parquet from the registered type or the values
- A zoned timestamp is an instant, and the model has a type for it: timestamptz, carried as UTC with its zone marked, beside timestamp, a date and time with no zone.
- The canonical IR has type aliases.

#### Security

- Composite grant entries: an entry in a grant list (visible_to, writable_by, a mask entry's to) may be a+b, meaning the reader holds all of the named roles.
- Maintainer 2026-10-30: a role is given R or RW on a model, and that is the ceiling of what it may do; RW includes create, which has no row to narrow.
- Maintainer 2026-11-25.
    - Column rules carried with environments; rule-key check inside the decision's connection
    - Column rules in config, export and environment trees; term-ref change rebuilds
    - An imported hide column rule asks column_grant; import page opens on it

#### Sizing Guide

- The documentation has a sizing guide for a customer, and the steps to run the sizing tool that produces it.

#### Snowflake Horizon Catalog Export

- Auto-generate Horizon Catalog listing descriptions from Provisa's Data Product Product Page metadata including owner, domain, and member tables/columns.

#### Source Connectors

- Google Sheets source adapter (`provisa/google_sheets/`): registered via `POST /admin/sources/google_sheets`.
- A table on an Elasticsearch source can be registered from a native search instead of an index: one JSON document, {"index":..., "query": {...}}, the Query DSL of a _search request, optionally with aggs, sort and highlight.
- A Node or Python code source runs in one of two modes.
- Maintainer 2026-11-02: rather than a generic Python driver option, Provisa adds each of these as its own source type, as HANA, Exasol and Athena are: Teradata, IBM Db2, Vertica, Netezza, Informix, Sybase (ASE and IQ) and Google Spanner.
- Maintainer 2026-11-08.
    - Document @on-start's setup values as the parameter the reader accepts
- Maintainer 2026-11-09.
    - Update spark_source fixture to use type spark not python
    - Reuse existing connection loop in _stood_in to fix Spark script validation
    - No Spark script; Python code sources open a Spark source's session
    - Minted Flight block for the Python source's table read; the demo cluster answers locally

#### State Store

- The platform state store.

#### Subscriptions

- Kaggle registers under the admin UI's "Subscriptions" source category (provisa-ui/src/pages/sources/constants.ts SOURCE_TYPES).

#### Tag Registry

- Tag assignments are readable as a queryable relation, not only through the admin API: a `column_tags` view yields one row per (object_type, source, schema, table, column, relationship, tag_id), NULL at the levels coarser than the assignment's own grain, so table-level and source-level tags are not lost to a column-only projection.

#### Tenant Isolation

- Every file Provisa itself generates (a source's conversion caches and crawl downloads, the Calcite file adapter's working files, replicas, checker and profiler output, large results, downloaded runtimes' and bundles' per-org state, and any other file a source or engine writes by default) is written only under its org's directory in the server's default file location.

#### Trino Resource Management

- Per-tenant Trino resource groups enforce isolated CPU/memory ceilings and concurrency limits (maxRunning, maxQueued) per org_id, preventing noisy-neighbor contention on the shared cluster.

#### Trino Scaling & HA

- Horizontal Trino worker scale-out path: staged from single-node (coordinator executes, worker replicas=0) -> dedicated workers (include-coordinator=false, trino-worker replicas>0, coordinator remains single) -> k8s HPA on workers autoscaling on CPU/queue depth.

#### UI

- The sonnets named demo: Shakespeare's 154 sonnets in Postgres, embedded into Qdrant, searched by meaning, grown into a graph.
- The reviews named demo: an electronics shop's three NoSQL stores, read live and joined on the product id they share.
- A named demo, files (Instant data lake): a folder of mixed CSV, Parquet, XLSX and JSON files (a small city open-data drop: 311 complaints in one CSV file a month, building permits in Parquet, a budget workbook, inspections in JSON) becomes a governed catalog through one files source, read where it lies with no load step.
- A named demo, customer-360 (Customer 360 across enterprise SaaS): Salesforce accounts and renewals, ServiceNow incidents, Jira issues and Stripe test-mode invoices, built once against real accounts and served from TTL -1 replicas.
- A named demo, vulnerabilities (Are we shipping an exploited vulnerability?): A demo GitHub organization whose repositories pin old dependency versions (repositories, dependency manifests and Dependabot alerts through the GitHub source), joined to govdata's NVD vulnerabilities, CWE catalog, CISA Known Exploited Vulnerabilities and OSV tables, trimmed at build to the CVEs that touch those packages plus the whole KEV catalog.
- An industry vertical demo, pharma: Which of our products face shortage or recall risk?
- An industry vertical demo, audit firm: Single Audit readiness: do a nonprofit client's recorded federal awards match what the government reports paying it?
- A feature demo, data quality (quality): a medallion over the demo's own Postgres, every layer after bronze a materialized view kept current by the product's own cascade, driven by landing alone.
- A capability demo, insider review at an investment bank: Is anyone sending deal-sensitive or customer data out of the bank?
- [SUPERSEDED by 2026-10-17 -- Explore has two top-level tabs, Python and Notebook, not one area with two sub-tabs.
- A named demo, banking: end-of-day reporting without copying the ledger.
- A capability demo, "Give an agent your data": can an AI agent be given a retailer's order data and held to what the person it acts for may see?

#### UI & Design Patterns

- A working surface is not modal: an editor or a form an operator works in is part of the page.

#### Views (Governed Computed Datasets)

- A Provisa view whose SQL reads one source only can be deployed onto that source (Deploy to DB on the table's page): Provisa writes CREATE OR REPLACE VIEW with the view's SQL in the chosen schema of the source, and the source then answers the view natively as Provisa did.

### Changes

#### actions

- A code command's re-read output columns keep their Columns-tab governance

#### admin

- Gate the naming-suggestion resolvers

#### bench

- mini.sh --base REF runs base and candidate rounds alternately on one VM and compares them

#### cli

- Provisa run without --demo names the install provisa.yaml in PROVISA_CONFIG
- Profile materialize store applies only with the profile engine

#### codesource

- Code entered here as a fourth origin for every code source language
- Grant a worker its Nix store closure, not the store; strip LD_LIBRARY_PATH; surface canvas load errors
- Build image fetches the provisa wheel from its release on a miss

#### commands

- Columns tab for a command output columns, with alias and description
- Command output column tags, terms and classification; alias is the queried name
- Relation argument as a table, a query or rows; graph-schema lists served commands
- Query it argument form, gRPC command hand-off, i18n for all locales
- Relation source as a radio group in the argument form
- JSON:API in a command Query it line; JSON:API Explorer calls a command

#### conformance

- Run the functions Trino leg as three shards joined by the merge

#### core

- Register PostgreSQL system types with the dialect type map

#### cypher

- A subpattern's other-way branch reads its own hop; a free end follows the named end's mapping
- An OPTIONAL undirected self-referential hop is one outer join matching either direction
- startNode(r)/endNode(r) read as values and as property sources
- startNode/endNode of an unmatched OPTIONAL either-way hop are NULL
- An OPTIONAL undirected self-referential FK hop is one row per relationship; its path edge is oriented per row
- A named path's relationship is reported as stored, whichever way the pattern traversed it
- A variable-length path reads in pattern order and a recursive one returns every node and relationship
- A variable-length walk over several relationship types whose types place both free ends on one label is walked

#### demo

- Start Provisa only after the demo servers answer
- Signal only the demo servers this checkout started

#### deploy

- Use --abbrev=0 to find release tag for engine image pin

#### discovery

- Read registered GraphQL columns; leave an unreadable table out of a run
- An unnamed accepted proposal takes an id built from its ends
- Measure a masked column under its mask; keep a registered GraphQL selection column across an endpoint refresh

#### docker

- Build provisa-ui in a ui-build stage so a source-checkout image serves the UI
- Dockerfile.dev builds the UI in the ui-build stage; release-prebuilt drops its unused static/ UI build
- Pin ziglang 0.17.1; PyPI yanked 0.17.0

#### fakes

- Refused fake names the column type and what fits it in plain words

#### federation

- Native attach walk leaves a dev code source the schema build has not named
- row-cache missing-table check reads the store dialect, not sqlite3; no REQ id in the DuckDB refusal

#### files

- onedrive:// and gdrive:// File Crawler transports
- Engines read onedrive:// and gdrive:// live through the Calcite file adapter
- Trino reads onedrive:// and gdrive:// via trino-file storage-config; repin calcite to engine-v0.130.0
- Gdrive domain-wide delegation subject on calcite engine-v0.131.0; google_workspace live lane
- Name an unstaged connector bundle on Register tables; stage moved bundles at launch

#### golang

- Read context and @loader for Go code sources

#### google_sheets

- List a landed sheet's columns through the Sheets API

#### graph

- Resize keeps the view's mode; lines between one pair bend apart with clear labels
- Sidebar splitter drags on pointer events

#### graph-schema

- Drop the no-schema guard in served_commands; fixtures carry a real schema

#### graphql-remote

- A refresh from the endpoint keeps every column property the endpoint does not own
- Every reader selects a registered column through its gql_selection
- A refresh does not make a column of the field the model reads through its own selection

#### grpc

- Serve reflection v1 beside v1alpha; conformance OK case queries the fixture table

#### i18n

- Drop orphaned referenceLibrary help keys from every locale TM

#### install

- Install paths set ORG_ID=root
- First launch keeps an existing ORG_ID, writes root only when absent

#### install-host

- Keep ORG_ID=root with the release env content; existing installs keep their org
- Pull the published Zaychik image from ghcr.io/simpleishard-llc

#### jsonapi

- JSON:API 1.1 content negotiation, reserved params, lookup 404, jsonapi object; conformance fixture table

#### launcher

- Stage moved pgwire bundles from Maven, not the GitHub release

#### library

- A term's document citations read, picked and removed

#### logging

- Redact credentials from every URL a log line formats

#### mcp

- Tool definitions back under the size budget
- system-section confirm rule leaves the propose_fakes line as it was
- Conformance answers for bad bearers, unknown tools and logging/setLevel

#### naming

- Suggestions from the authority, served SQL names, shaping guard

#### nix

- Root flake with the NixOS module, the release package and app, and a dev shell

#### nixos

- nixosModules.provisa runs the release as a service on users' hosts
- Native start names PROVISA_CONFIG; installer job restores Trino plugins
- Stage assets in the guest, sandbox reads /nix/store, cwd off sys.path, service runtime dir, app compose config
- Guest store on disk, sandbox runtime dir, uvicorn app dir, lz4, unit shards, lane app-image inputs, service bundle cache
- render_graph on nix-ld's libraries, steady-open test alone, targeted guest runs
- Lanes load a primed zaychik image; the delta scenario rereads a locked store
- nix-ld carries harfbuzz for its pango; the CI host trusts Docker's bridges
- A guest lane budgets by the job limit its planner raised
- The module trusts the Docker bridges; the app-image file runs alone
- gRPC approval hook answers on every request loop; guest swap; warm stream reads; image-build bound
- Guest swap reaches the VM; boot refuses a guest without swap

#### packaging

- Native installers ship exactly uv.lock's dependency set

#### params

- A relationship field's grouped read binds its parameter from the join key

#### perf

- Keep the seeder's ORDERS default unique in the compose file

#### pgwire

- Make the explain write check's comment skip linear

#### polly

- Name failed tools on a blank ending; fake kinds fit by column family; propose_fakes no prerequisite
- Read attached files and hand back downloads
- Log each chat turn; upload drafted code with upload_code; blank ending states stop reason
- Glossary writes refresh the screen; Polly acts on and reports the term on screen

#### redirect

- One results store per deployment for every format; local results answered at the request's base URI

#### release

- Serve the wheel index at pkgs.provisa.dev
- Publish images and demo bundles to ghcr.io/simpleishard-llc
- Collapse identical duplicate wheels in the index to the newest release
- List a duplicate wheel name at the newest release and print the hidden copies

#### release-notes

- Published release notes name no requirement id

#### rustlang

- Read context and @loader for Rust code sources

#### setup

- setup.sh checks and installs the dev toolchain at the dev container pins
- macOS without Homebrew installs Node and Go from pinned tarballs, offers Homebrew for Docker
- Review samples step replaces Your data
- Existing relationships no longer pass Discover relationships

#### site

- Release emails with double opt-in

#### sources

- The code source's mapping note names no requirement id
- Setup stepper records each step's outcome per source; Skip, Finish setup, Run setup again
- A source type declares whether it has the setup flow

#### sql

- Schema collapse tab no longer covers the side splitter
- Analyze with several statements asks which one

#### terraform

- Copy the break-glass banner to the GCP serial console

#### trino

- Every file catalog gets its own base-directory

#### ui

- The code reference link opens in a new tab so the source dialog stays open
- SparkClusterFields and SuggestProductModal validate on click
- Profile runs dialog deep link
- Tag and classification forms take the panel head
- Tag value list and kind switch in the shared form layout
- A tag panel offers Duplicate; shipped kinds stated as no create
- Ontology is a work surface again; the header guard holds management pages only
- Explore shell: one gutter and frame for every Explore surface
- SPARQL prefixes strip in the query block; GraphiQL themed to Provisa tokens and flush; e2e for the Explore shell
- The JSON:API tour step points at the result panel
- TagsTab form-open flag is not a busy flag; rename to createOpen
- SQL handed to the SQL Explorer arrives formatted; graph Open as query runs at once
- /tables?open= becomes ?table=<id>
- Each SQL Explorer tab owns its results
- Shared step strip for source setup and the modeling wizards, step in the URL
- The create form's deep link is written from the live URL, beside the opened source's
- Label relationship physicalName as API name
- Short parenthesised list values stay whole; low-priority columns give way first
- Tag citation wording belongs to the assignment
- Discover relationships dialog takes the large dialog size, its settings in two columns, and a deep link
- List hides one column per drawing, not per size report
- Data product Profile section opens profile runs dialog from the URL
- Platform regions take the object page anatomy
- Environments take the object page anatomy
- Admin page header e2e at 1280 and 1900; translations
- Team and Environments actions move to the panel head; rows only select
- Environment head says Protect or Unprotect; translations
- Classification list scroller is the list's direct child, so the panel head is not covered
- Object names link to their deep links
- Required fields checked on press, not by a disabled action
- An object link takes the size of the text it names
- PanelBody, one vertical rhythm for a detail panel body
- Page help (?) on every page from a route-keyed registry
- A term's Documents section lists, adds, accepts and removes library citations
- Parameterized tables obvious in the Tables list and detail panel
- Tables ?open= resolves through useDetailParam.resolve
- Ontology term panel takes the standard panel head; PII asks its reason
- expand-all and collapse-all icons on every group of 3+ collapsibles, and the contract document
- An Explore editor with no statement says so before sending
- Source setup is one flow, the same step strip after save and on the read view
- Main UI unit failures: graph-fit stub, guard entry of the removed Spark panel, ColumnRules validate-on-click, table tests provide auth, derived-role search excludes by the whole role
- Term panel body and head actions use the standard PanelBody
- Source setup choices in the panel's command bar; strip shows progress only
- Every dialog keeps its buttons in a fixed bottom bar
- Save as follows the link before the layout loads; core-tour test reads the button in the dialog bar
- Modeling wizards are dialogs whose step choices are the fixed bar; strip shows progress
- Modeling wizards stay in the + Model panel, step choices in its command bar
- Quality tab profiler name links to its source
- Lay the setup stepper body out with PanelBody
- A result_set argument offers only the tables that fit its columns
- Command form offers Code (entered), kept as entered code
- Top bar splits into two rows below the single-row width
- Top bar measures its single row live to choose one or two rows
- Domains picker lists business domains, then System domains
- formLayoutGuard not-a-form entry moves from NavBar to NavBarDomainList
- Translate lineage edge text (column count, via)
- r514 UI Unit failures

#### ui-server

- Read the UI address only on a query node

## v0.1.0-alpha.513

Released 2026-11-27.

### Features

#### Authentication

- First verified Firebase login provisions a user_profile record, decoupled from the local_users/bcrypt-password path.

#### Business Glossary & Ontology

- Maintainer 2026-11-19.

#### Correctness

- New e2e coverage (provisa-ui/e2e/source-to-query-special-cases.spec.ts) for five SourceTypes that don't fit the plain register-a-table-and-SELECT shape well enough to share source-to-query.spec.ts: google_sheets, govdata, grpc_remote, soda, great_expectations.

#### Data Governance

- PII is on columns, and Provisa offers to cover every column with the same meaning, including future ones.

#### Installer & Packaging

- Maintainer 2026-11-22 (idea raised 2026-11-20).
    - install-host.sh installs Provisa with Trino on a Linux host
    - Config federation_engine wins over the native launch profile's default
    - Register the platform-config provider before the deployment engine is built
    - Trino owns its exchange spool; a refused selection stops install-host
    - install-host starts PostgreSQL, MinIO and Zaychik beside Trino
    - aarch64 loads Zaychik from the release's core-images asset
    - Trino's materialize store is the install's PostgreSQL
    - installed-host smoke config is one file on the install's engine

#### Naming Convention

- The naming authority is the single source of truth for all client-facing names.
    - The names table spans the data estate
    - Dataplex, OpenLineage and Snowflake Horizon record catalog bindings
    - Dataplex, OpenLineage and Snowflake Horizon bind each column they publish
    - Collibra, DataHub, DataZone, OpenMetadata and Unity Catalog bind each column they publish

#### Protocol Conformance

- Maintainer 2026-11-04: the catalog queries that DBeaver, Metabase, Grafana and psql's \d commands send when they connect and browse a schema are captured from each tool at a pinned version, stored as statements, and replayed against both PostgreSQL 17 and a Provisa test instance serving the same fixture model; the answers are compared as the catalog check compares them.
    - A scalar function in a catalog statement's FROM is its one row

#### Public Data Publishing

- Public-publish anonymous access: unauthenticated requests carry no tenant_id claim; the org is resolved from Host subdomain only, and the request is bound to a built-in read-only 'public' role scoped to that org.
    - Refuse an import granting the public role a write, by name
    - An imported public role starts with only the read rights it may hold

#### Security

- Per-reader masks: a column's masking is one ordered list of entries, each {to: a grant list (composites allowed), a mask or unmasked}; the first entry matching the request's roles applies, and an entry for everyone last is the default.

#### Source Connectors

- A Visual Studio Code extension for Node and Python code sources, published on the VS Code Marketplace.
    - Forward PROVISA_SERVICES into terminals and debug sessions; ship the.vsix as a release asset
    - Serve a dev-mode source's services on its developer's PAT route; shims accept https
- Maintainer 2026-11-23 (Spark is the default expectation for data engineers; this work is done before the feature freeze).
    - Spark command table arguments read over Arrow Flight SQL
    - Provisa data source e2e against a one-node Spark, docs page, lock
    - Describe a governed relation's masked column under SELECT *
    - get_flight_info's minted-token dispatch runs inside _run_rpc
    - Describe a masked column by its declared type in the quick path
    - JVM DataSource V2 jar for spark.read.format("provisa") over Arrow Flight

#### Table Registration

- A table declares its parameters: the values a caller passes to the source to read the table.
    - A table a derived table reads through a call's arguments is not deleted under it
    - The refusal of a table something still reads is worded in every locale
    - A retired view's storage row blocks none of the tables it read
- A table Provisa reads itself for each statement (a parameterized or native-query table: a MongoDB pipeline, a Cosmos DB query, a Qdrant search, a code source's function, a live-only table's part) is kept for its TTL, [SUPERSEDED by 2026-10-23 -- a parameterized table's TTL is its own, else 0; only a table with no parameter takes the chain.

### Changes

#### api

- Sized numeric is exact digits on GraphQL, gRPC and Bolt; filters compare as numbers

#### bolt

- A Bolt row keeps a decimal for its exact digits; update mutation and REST tests to the String contract

#### cache

- A rows entry's mixed-scale Decimals read back as Decimal
- Request pre-key; GraphQL text-only kept document
- Encoded responses kept beside the Arrow result entry

#### ch

- Untyped NULL column described by PostgreSQL's type of the call on both ClickHouse engines

#### clickhouse

- DIRECT reads arrive as Arrow; a server older than 26 is refused at connect
- A DIRECT read gives DateTime and Date as the Arrow temporals their integers encode

#### code-sources

- @discover relationships, call warnings, credentials as secret references

#### codehost

- A native connector host listens on loopback alone
- DuckDB preserve_insertion_order=False with threads>=2 returns batches in parallel-completion order, breaking FETCH on a cursor without ORDER BY under CPU contention (xdist)

#### codesource

- A local Python worker reads its table arguments through a Flight listener minted for the call
- The services PAT route refuses every bad token opaquely and serves the token's environment
- Pgwire sidecar for dev-mode code sources
- Write @discover relationships once both tables are registered; offer them in the registration review

#### compiler

- Judge a stored view's code-command table argument as the call's read
- A code call's table read keeps the caller's relationship-guard setting

#### conformance

- Documented limit as its own category in every conformance report
- Functions edge counts carry documented limits, so base passed is the edge sides' sum
- REST/OpenAPI, JSON:API, gRPC and MCP conformance runs
- A value-free answer holds its NULLs and its types text forms
- functions.json and polyfill docs from run 45453337906 at c82a9c938c
- mysql-family interval_out/intervaltypmodout refuse by name, not wrong answers
- MySQL-family intervaltypmodout refuses both edges by name

#### cypher

- A sized numeric is its exact digit string on Cypher HTTP, the Neo4j Query API and NL jobs
- A float literal is a DOUBLE, compared as written

#### data-products

- Demo contracts offer pet_analyst; a role reading nothing says so
- Preview offer contracts as the acting role
- The decision hook decides a cancel sent to a hook
- Signed external decisions through the decision hook
- Suggest a product from a listed table

#### demo

- A demo rebuild replaces only what its config declares; admin registrations survive a restart
- A sandbox template keeps the full rebuild; a demo org's boot keeps admin work
- customer360's entity resolution reads its tables over Flight; archive repacked
- Local test cluster from the pinned pyspark sdist on PyPI

#### deploy

- Install the release's python dependency set on every node deploy-cloud pushes to

#### direct

- Flight DIRECT, airport scan and replica read the driver's Arrow batches cast to registered types

#### drivers

- Snowflake, Databricks and BigQuery read DIRECT results as Arrow
- Athena reads DIRECT results as Arrow; an unreadable output location is refused
- Athena reads no result file for a statement with no result set; an empty result is a typed empty Arrow table

#### duckdb-ext

- DuckDB installs outside the mirror; the fill reads only the mirror's layout

#### executor

- DIRECT streams carry the driver Arrow batches end to end
- Oracle DIRECT reads results as Arrow through fetch_df_all/fetch_df_batches
- Oracle Arrow casts ROWID, UROWID, JSON and XMLTYPE in the database
- Sized numerics exact in redirect JSON/NDJSON, CSV, and Parquet

#### federation

- Roll back the SQLAlchemy runtime's held connection after a failed statement

#### files

- A glob table on a files source created in the admin restarts its server
- Every start of a files server reads the glob tables the build recorded
- A file pattern's files of more than one type are refused by name

#### generated-plan

- A sized numeric filter's shape is kept, its digits bound as their decimal

#### graph

- One label's or relationship's refused read is its own entry, never the whole answer
- Show each relationship type auto-impute could not read, with its reason

#### graph-session

- A region node starts hearing graph sessions once its state store is bound

#### graph-session-cache

- Stale G0 notification must not drop a fresh G0+1 copy
- A stopped listener has closed its connection when stop returns

#### grpc

- A sized numeric parameter stays a double, as its GraphQL argument

#### helm

- Production sizing in values.yaml; minikube lane deploys lean ci-values.yaml

#### i18n

- Every locale's translation memory records the English its key was translated from
- owner/steward strings follow the glossary; TM keys carry the locale prefix
- Drop TM entries for the removed ownerPlaceholder and ownerRole keys

#### install-host

- Trino reads the install's files directory; a wildcard bind names localhost

#### mcp

- Route native tools through offered_tables and add table_registration gate
- Hooks over the native tools change; requirements edits are the lead's
- Polly reads the docs the app serves in every run mode

#### metadata-export

- An unreadable DQ checker table publishes as status unreadable

#### mv

- A view over a code command's call reads its table argument from its lowered SQL

#### owner-j2j4

- Every owner-row path rewrites object_owners; expiry ends owner rows

#### owners

- Test doubles follow the owners rewrite and the renamed seeded_domains
- Owners reached through per-kind owners meta views
- Owners views list named principals as entered with their kind; pages show them
- Boot key pass skips computed owners views; hook test names its owner by a data_product_owner row
- call.fetchall() on execute_core result in owned_objects

#### packaging

- Assets come from package repositories
- Prune third-party test payload from the macOS runtime before signing
- Bound every AppImage build download with retries and a named failure

#### pgwire

- char(n) is listed as bpchar; prove char/varchar typmods and JSON surfaces

#### pip-path

- Every host outside PyPI, Maven Central and npm is listed with its move; Swagger UI from npm

#### polly

- search_docs and read_doc read the shipped docs site
- source-type descriptor, source_types tool and the no-secret-in-chat rule
- Add owners/ownerRoles to RelationshipInput prompt; strip provisa-ui/ prefix in focused-tests CI

#### polyfill

- ClickHouse forms the 24.3 server takes; rows state only real bounds
- ClickHouse regexp_count of an empty match, replace and typed-NULL tests, pages
- DuckDB float edges raise PostgreSQL's SQLSTATE
- DuckDB literals past their type raise PostgreSQL's SQLSTATE
- A TRY_CAST past its type answers NULL, not PostgreSQL's refusal
- DuckDB arrays of more than one dimension read as PostgreSQL does
- J2 refusals in their own module; interval past its type is 22008 in measured rows
- DuckDB guards NULL and integer-extreme edges with PostgreSQL's answer
- DuckDB answers PostgreSQL's infinite dates and timestamps
- DuckDB answers PostgreSQL's text and character edges
- DuckDB format() writes each value as its output function does
- Add generated= to transpile() calls and add max_character to GRID
- Regenerate polyfill pages; state max/min of character(n) as enforced

#### relationships

- A save of what is stored keeps its version

#### release

- DMG dry run: one plugin artifact upload, SDK tests in the project env, docs link
- A dry run's app image stages the provisa-duckdb-ext wheels its own run built
- Core images ship one asset per image under 2 GiB, with a sha256 manifest

#### release-gate

- Accept a suite's green run from an ancestor when every later commit is docs-only or proved by its targeted runs
- The release notes the UI bundles count as documentation, so a re-cut accepts the previous cut's notes commit

#### setup

- setup.sh checks and installs the dev toolchain at the dev container pins
- macOS without Homebrew installs Node and Go from pinned tarballs, offers Homebrew for Docker

#### smoke

- Register the parquet table where Trino's file catalog exposes it (main.products)

#### sources

- Stripe and Shopify are brands only; drop their SourceType stubs
- The site picker reads the descriptor; Spark counted in the docs index and the tour
- Form builders read keys, flags, choices and defaults from the source-type descriptor
- The remaining inline builders read their keys from the source-type descriptor

#### spark

- Org default Spark cluster setting, connection test, admin tab; unit tests
- Polly entry for /admin/spark-cluster; probe through the grpc owner; generic secret name in a message
- Hold the cluster connection test to sandbox egress before any dial
- The demo's Spark Connect server is checked ready on loopback, not through probe
- The script validation panel in 12 locales
- Spark is a built-in source type in the Code group; cluster as structured fields
- Register spark code loader so replica uses function path not engine

#### sparql

- SPARQL Update session objects in the Cypher session tables
- Reasoner as a precompiled Maven Central jar on jdk4py's Java
- Reads of session objects; WITH, USING, DELETE WHERE and GRAPH in WHERE on session graphs
- RDF export test stub reads the SessionRead; refresh sparql expected list from run 45191380582
- A session property of many values answers one solution per value; a variable in several graphs joins across them
- Refuse a reasoner source reading its own tables' output
- A sparql source reads its endpoint under its declared credential

#### surface

- role_tables reads visibility through _build_visible_tables; role-surface stand-in finds its tables

#### tables

- Suggest dialog's tables field is long, tests wait for the opened dialog
- suggestion-count badge per table opens its suggestions

#### test-setup

- Polyfill Range.getClientRects for CodeMirror in jsdom; guard bindStorageScope/bindViewer for node env; stub useAuth in openapiBrand and wikidata tests

#### transpiler

- PostgreSQL's array dimensions only for client SQL; graph IR keeps nested lists
- Every caller states the statement's origin; generated has no default
- DuckDB reads and writes dates and timestamps BC as PostgreSQL does
- DuckDB's BC year correction leaves an interval's years and to_char's ISO year alone
- DuckDB's to_char reads ISO's year from PostgreSQL's EXTRACT
- DuckDB's year-of-era form lives in pg_literals, which the code image carries
- Use provisa_raise in _said_refusal so MySQL-family dialects raise instead of answering '0'
- Revert _said_refusal to CAST approach; drop 7 stale psycopg expected failures
- Folded refusal raises by engine capability, CAST where provisa_raise is absent

#### ui

- File Crawler Path / Glob takes the long field width, its hint behind (?)
- Relationship panel links its source, target and junction tables
- Vite refuses to start naming a missing npm package
- Connector script field in the code editor
- Code source views in the code editor
- Code source dialog links its language's reference section; /docs opens a page at a section
- Remaining code fields in the code editor
- Command read view shows SQL in the code editor
- Polly reads and fills every code-editor field
- Green r513 UI unit tests — useAuth stubs, namedOwners/owners fixtures, golden recapture, formRequiredGuard, oneTableSqlName
- SparkClusterFields and SuggestProductModal validate on click

#### General

- Free worker lane on cursor close and exit sidecar on bridge EOF
- Shutdown bridge socket before close so sidecar sees EOF on Linux
- r513 integration blockers — bulk_copy INTRANS, domain-alias collision, and test fixes
- Spark setup values on the request's loop, perf ClickHouse 26, test drift to/2219/2135 and glob serving

## v0.1.0-alpha.512

Released 2026-11-24.

### Features

#### Business Glossary & Ontology

- Bulk RDF export of the governed graph, the counterpart of the Neo4j export, so a customer who already runs a triple store (Jena, GraphDB, Stardog or another) uses it with Provisa's data: we work with what you have.
    - Bulk RDF export -- Turtle file, streamed N-Triples, Graph Store load

#### Deployment & Infrastructure

- Wildcard TLS for `*.provisa.dev` via ACME DNS-01.

#### Environments

- Maintainer 2026-11-20.

#### Naming Convention

- Query-language dataset name resolution via centralized identity service (extends).
    - SQL, Cypher and GraphQL resolve model names through the names table
    - Keep names_of; resolve a root field's table by id; tests name served variants
    - A root field's table is the one held under its own field; tests name served variants
    - Test stand-ins carry what the names table reads; O(1) context stamp

#### Org Membership

- Org membership is pull-based via org_join_requests, the inverse of org_invites.
    - Org join requests with silent invite-only refusal
    - Gate POST /admin/orgs/{org_id}/join-requests
    - held_assignments judges tenant roles by the state it was given

#### Protocol Support

- GraphQL is the canonical API, and gRPC, JSON:API and OpenAPI are derived from it.
    - REST, OpenAPI and JSON:API commands derive from the role's GraphQL command fields
    - SPARQL fixture relationship takes its junction's name as its GraphQL field

#### Registration & Governance

- Maintainer 2026-11-20.
    - Key names kind and either-way scope for the review after registration
    - Create relationships after registering tables opens the scoped review
    - Edit a candidate's name and cardinality before accepting it

#### Security

- Provisa ships standard roles: named collections of capabilities, maintained by Provisa, that organisations extend with their own roles.
- Maintainer 2026-11-20.
    - Product and docs obey the five main unit guards

#### Source Connectors

- A Node or Python code source's tables are reached two more ways beside landing. [SUPERSEDED by the 2026-10-23 CODE TABLES ARE LANDED amendment below -- a read of a code table is landed and run by the engine; no read is answered from the function.
    - @discover for Python code sources, v0
    - built-in OpenAPI code source on the @discover contract
- A code-source function (Node, or Python,) tagged @columns is a batch column transform, the batched form of's column transform.
    - A masked value keeps its column's type
    - A stored view's kept rule inputs reach no reader; every read names the view's columns
    - A bridge's rows are filtered through the junction through it

#### Table Processor (Shared)

- The Python preflight check can call Provisa's services, the provisa_services module a code source's worker gets, plus a dq service that finds everything about the data quality of any dataset or data product.
    - Preflight worker starts on a framework Python, a cancel ends it, idle workers are reaped

#### UI

- A feature demo, environments and test data: The model's git-branch environments (dev, test, prod) with fake data generated per environment and masking, over a demo's schema (weblogs'): the same queries return production-shaped but generated rows in dev and test, and real rows only in prod.
- Maintainer 2026-11-20.

### Changes

#### access-review

- Team page access review section, schedule, export; integration test
- Scheduled review posts to a signed webhook; identity provider roles listed read-only; locales

#### actions

- Governed action rows use InlineRows; the VALUES-CTE builder reads column_types

#### api

- /data/domains keeps reach beside the readable-table test (meta's SQL tier)
- neo4j and sparql admin routes use provisa's app state (#345)

#### auth

- A credential-less request on an org host is that org's public visitor
- Scheduled triggers ask query_development
- Metric authoring asks create_view
- revokeRoleFromObject asks create_view for a metric
- Build the approval hook at each schema build, after the config loads (#344)

#### auth,ui

- Union of held roles by default; member roles and entitlement lists in one save

#### bench

- Device 3 is brought up by naming its services, which compose refuses with --scale seeder=0
- ClickHouse events per order are a mean, as items are
- Device 1 builds the image its engine runs
- The login the server runs as can read the commit of the clone root owns
- Rsync in one process, which on macOS hung with the devices billing; quota and per-unit cost in the methodology

#### cache

- VALUES CTE casts every typed literal to its column type
- hot-held rows keep their registered column types in the VALUES CTE
- hot-tier stored rows keep the registered column types

#### calcite pin

- Cloudops and servicenow lanes on engine-v0.128.8

#### catalog

- postgresql_fdw_validator checks each option's name

#### catalog-import

- Glossary reading on its own inbound port; MetadataExport stays outbound-only

#### cloudops

- A source's pgwire server gets credentials only for the clouds it names
- A source's pgwire server inherits no cloud credential variable at all

#### code-resolver

- A resolver set saves only its bridge and junction

#### codesource

- A command or query returning the loader union is refused by name

#### compiler

- GraphQL serves junction-backed relationship fields
- A composite relationship key relates two tables only when joined on all of it

#### config-export

- Addressed export with JSON Pointer refs and resourcePath

#### conformance

- W3C SPARQL 1.1 suite workflow against /data/sparql
- Map hash namespaces, keep open patterns from fixture scaffolding; CONSTRUCT WHERE
- The DBeaver capture also opens the Session Manager and the Dashboard
- DBeaver 25.1.4 catalog capture, by hand, incl. Session Manager and Dashboard
- Report a column call skipped by design by its group
- Polyfill check probes with the run's NULL call
- SPARQL fixture refuses a predicate spanning target tables
- SPARQL graph management by design by its refusal in every directory
- Take opengauss like/notlike(bytea, bytea) off functions.json
- openGauss counts for bytealike/byteanlike now answering

#### context

- Record confirmed tag losses; Tags lost card counts this period
- Record each publish per data product; Data Products sync status; Context Sync product filter

#### core

- Declare glossary_tag_losses.term_id as a link in the integrity inventory

#### customer360

- entity-resolution registry, matching job and shipped narrow bridges
- Spell the four short Jira customers in full and plant one fuzzy organization
- Register the entity-resolution rerun as Provisa commands
- entity_steward gets developer as a second parent, which holds write

#### cypher

- Seeded junction hops are GraphQL-only; joinThrough mutation gated; proposal via columns in schema.sql

#### db2

- Db2 sqlglot dialect for the db2 federation engine, refuse-by-name allowlist
- Refuse a cast to an integer type of a value not known to be integral

#### demo

- customer360 entity_steward takes write from data_writer, not developer
- Opioids public audience is its own role, resident; cloudpolicy trigger step asks query_development

#### demos

- Insider over three systems -- Microsoft 365 mail from declared rows, the watch list workbook, the bank's Postgres

#### discovery

- A junction's registered legs are the relationships registered
- One junction suggestion per pair of ends

#### executor

- Trino reads reach Provisa as Arrow through the Zaychik proxy

#### fabric

- Item read-back after workspace delete treats 401/403 as gone once the workspace answers 404

#### federation

- Custom connector templates take raw values, quoted per engine (SEC-C6b)
- Engine dialect from the one SOURCE_TO_DIALECT table; refuse no-dialect engines at build
- DETACH every raw attach before closing a DuckDB connection
- SqlAlchemyFederationRuntime.refresh_live_relations no-op

#### file_source

- A files source's glob decides its files (#337)

#### files

- A glob table registered on a running files source is served under its name
- Glob tables registered through the admin API restart the files server

#### glossary

- same-named terms shown together carry their domains
- Every term lookup takes the column table's domain
- Every term records when it last changed; the Glossary's recent sort reads it

#### governance

- V003 judges every column in every clause where it resolves
- V003 judges whole-row t.* in expressions, only a view body's list, nothing-resolves over enclosing scopes
- Only FROM items provide names a column resolves to, not a scalar subquery

#### graph

- Cypher graph labels follow their edges and the zoom; a caption change restyles every node
- A label governance refuses is uncounted with its reason, not a 403 for the page

#### graphql

- Hasura x_stream streaming subscriptions for Hasura-preset tables
- Refuse an x_stream whose cursor column the role reads masked
- A Hasura-preset table's group-by and connection take its one bool_exp

#### graphql_remote

- Remote GraphQL as a built-in code source on @discover

#### helm

- Size the API container to its boot; the 512Mi limit OOM-killed it

#### how-to-scale

- Correct deployment.md anchor from #kubernetes--helm to #kubernetes-helm

#### insider

- The watch list workbook's sheets read with their header row

#### lineage

- A malformed OpenLineage facet is skipped and reported, the event kept

#### live

- A live poll is narrowed to its subscriber's entitlements

#### macos

- The DuckDB extensions asset holds no AppleDouble files

#### materialize

- A joined search's carried words inline as text, not its vector type

#### meta

- A retired seeded relationship is removed at startup

#### meta-views

- No requirement ids inside served view SQL
- Drop requirement id from served pg_catalog view SQL comment

#### metadata-export

- Write the Provisa address to Snowflake Horizon and Unity Catalog

#### naming

- Recorded supplement word list for inflection
- Hasura hasura-default/graphql-default name rules; import picks customization.naming_convention

#### node

- Optional @provisa/sdk typed wrappers, read as their JSDoc tags
- A bundle without @provisa/sdk reads as before; a loader must take its context

#### openapi

- Brands pass through base URL setup, instance spec and client credentials (WIP)
- Page a nested cursor and take the required array as rows
- DataHub brand over its OpenAPI v3 spec; live spec test
- Read DataHub's v3 spec from its springdoc group 10-openapi-v3
- Call a spec's relative server on the host it was read from; DataHub address from its spec
- Read a source's spec with the credential its data calls carry

#### opengauss

- Bytea LIKE matches hextoraw(encode(x, 'hex')), not a bytea-to-raw cast

#### packaging

- Prune third-party test payload from the macOS runtime before signing

#### pgwire

- pg_timezone_names offsets from pinned tzdata; PostgreSQL text for list clocks
- A pg_catalog table function is named by its OUT parameters up front
- postgresql_fdw_validator on DuckDB raises 42601 for an unlisted option
- Describe a NULL-only result column of an untyped engine as the statement declares
- Transpile DIRECT Db2/HANA statements with registered column types
- COLLATE takes a collation name, not a column; engine-compared collations dropped off PostgreSQL
- Describe BI tools catalog unions, regclass in CASE, current_catalog and integer division as PostgreSQL does
- A one-column set-returning function alias names its column
- Typed arrays read natively on PostgreSQL/DuckDB and described as arrays
- Name an unaliased call as PostgreSQL spells it
- Name a scalar subquery by its inner output column as PostgreSQL does
- string_to_array in FROM is a client table function on a catalog statement
- Read string_to_array in FROM as PostgreSQL does on a catalog statement
- Describe an information_schema domain column as its base type, as PostgreSQL does
- Describe an information_schema domain column with the domain's typmod

#### polly

- Tags on screen in read_screen; tag edits as agent tools
- Add /context/glossary page entry

#### polyfill

- Db2 and SAP HANA refusals and limitations live in the grid, a page per engine
- Array rows refuse on Db2 and SAP HANA; conformance check follows engine_dialect
- postgresql_fdw_validator of a NULL option element raises 22004
- Rows state the translator's refusals and the engines' measured edge bounds
- Leave the ClickHouse rows of triage groups G4, G5, G6 and G11 to their own change
- DuckDB decode escape and to_char of an instant, substr of constant bounds the engine's own; functions baseline from run 45073449513

#### python

- Refuse a TableRef parameter on a generated query or command by name

#### quickbooks

- Sign in with QuickBooks beside the refresh token field

#### redaction

- Match a secret value only as a whole token

#### relationships

- Rel type (fk/jct/dim) and prop badge in the Relationships list, Discover results and Cypher detail; Never suggest wording
- A joined relationship names its tables by virtual name

#### release

- Download Pyodide before build-macos-core builds the notebook
- The macOS container build downloads Pyodide before it builds the notebook

#### requests

- (5) approve_view/approve_relationship decide requests; server sets the deciding right by type; approved views carried out on the approval's authority

#### role-surface

- Dropping a part of an unbuilt role builds nothing

#### runtime_deps

- Pin calcite engine-v0.128.10

#### saphana

- SAP HANA sqlglot dialect for the saphana federation engine, refuse-by-name allowlist

#### scripts

- Purview legacy listing uses Atlas basic search on the Data Map base
- Purview legacy dm_search body is the class method, not the Protocol stub

#### sdk

- Optional Python SDK, decorators that write the docstring tag
- A loader's promise may resolve to rows or a mapping; typing negative count 17
- The server's sdk.d.ts takes the loader union the package declares
- Rust SDK README; rustfmt
- SDK tests run with only the SDK installed; regenerate services stubs

#### security

- A constant mask on a non-text column reads as NULL (WIP)
- Public is a built-in read-only standard role
- Strip query strings from httpx request log lines

#### sparql

- VALUES, each row a group with its terms in the triples
- EXISTS, NOT EXISTS, MINUS, ORDER BY a subject, a variable predicate's constant object
- Answer TSV; read EXISTS beside another FILTER
- Previews limit the pattern producing rows; SPARQL query timeout is an operator setting
- SPARQL Update over the shared governed write planner

#### sparql-conformance

- Follow main's job assignments, dispatch-only workflow, release gate

#### syncing

- Read a catalog's values back, review differences and apply a side
- Standing choices per entry, direction and kind
- Difference list and standing choices in the entry panel
- unsupported-read refusal names the provider the reader refused, not the entry's
- A direction that is off lists none of its differences
- Scheduled import applies standing choices
- Import schedule field, Run import now, last import run
- Tell the last import run error through client_value
- Record hold reasons as codes with params; render via i18n in 12 locales

#### tables

- Names per domain; every table registration names a domain; domain move in the editor
- The register form refuses a registration with no domain; Domain select tests

#### transpile

- Sqlglot 30.29 SHA2Digest for sha256/384/512; regen engine anomalies

#### transpiler

- bind-once row read inside a FROM relation is a CTE, not a sibling join
- postgresql_fdw_validator raises 42601 for an option the catalog does not list
- Typed Db2/HANA transpile input; HANA integer division truncates toward zero
- FunctionRefused reaches pgwire as 0A000, a row's sqlstate wins
- Trino EXTRACT(EPOCH) is written by Trino's own extract_sql again
- postgresql_fdw_validator reads a multidimensional options array as its elements, as untransformRelOptions does
- openGauss bytea LIKE as byte-wise rawlike/rawnlike

#### trino

- The driver's value mappers come from its owner; docs name no requirements
- floats, double aggregates, literals, clocks and char at PostgreSQL's edges (WIP)
- money, arrays, texts, date parts, substr and chr at PostgreSQL's edges
- Years BC, abs of an integer's least and mod by zero as PostgreSQL's
- Integers of NaN and the day's end 24:00:00 as PostgreSQL's
- Calls of a two-dimensional array as array.c answers them
- Trino's forms written in Trino's SQL on Athena and Presto too
- Refuse a two-dimensional array_cat another call reads; replay engine errors
- BC years, held literals and real aggregates at PostgreSQL's edges
- EXTRACT(YEAR) of a column before Christ answers PostgreSQL's year
- Arrays arrive as Arrow lists, written as PostgreSQL array text

#### ui

- hide/show schema panel, restore size, close wording in all locales
- Glossary page labels in every locale, e2e spec, rendered layout
- Wikidata registration registers starters and a custom table at once; SPARQL columns from the SELECT, Preview optional
- A SPARQL-defined table shows and edits its query in Identity
- A class reached by browsing shows in the Class field and is not searched for
- Table editor offers the AI describe while a table is being created
- OpenAPI brand setup asks for declared fields and client credentials
- DataHub source type, catalog brand strings in 12 locales, counts to 82
- Relationship detail query links survive a stale table list
- ER diagram exit control reads Restore size in every locale
- org_admin acts shown only to an org_admin
- model, commands, roles, row rule and bulk gates
- Term edit/delete only where the server accepts them; Domains picker lists only domains with a readable table
- Glossary filters sit in FormField
- Proposal edit dialog in FormLayout with the shared footer
- Context Health cards in every locale; stale nav, metric and form-guard tests follow
- Context Health's Tags lost card says losses are not yet recorded
- graphql-default naming preset label, mirror and locales
- Top nav in build order, Derived before Context
- Standard field loader on the register Tables picker while listing, and on the glob while checked
- Leave untouched data product files as they were
- Table query links refresh on table writes, drawn as relationship links; API tab aggregate links
- Polly status and tag tools refresh the Ontology page
- Source picker groups flow in 210px columns; long names wrap to two lines
- required-field guard with a shrinking not-yet-converted list
- Local users form validates on Save instead of disabling it
- Wikidata Continue stays enabled with no domain and asks for one on press
- Unit tests follow nav order and gates; sync status uses the one tooltip

#### wikidata

- Class search offers only classes with instances; browse view of top-level classes; columns from the SELECT
- Read a row's own label right after its anchor, before optional values multiply the rows
- Read item values' labels before the plain values multiply the rows
- Read each label once per grouped row, joined on a bound id
- Show progress while the class search and class fetch run

#### zaychik

- An org reads its own coordinator through the proxy when declared

#### General

- Store lineage edges by executemany and show a failed backend startup
- GET /auth/invite/{token} is documented as needing a session, and a test pins it
- Remove GET /auth/invite/{token}; no caller, signed-out lookup is /public/invite-info/
- SDK launchers for provisa code check
- Code check test bundles use an inputs object
- Fdw validator form sizes arrays per engine; Trino error message ends before query_id; pg test takes pg_dsn fixture
- A table named commands is refused by name on every registration path
- Release builds and publishes the Python and TypeScript SDKs
- Fdw validator form: NULL option elements coalesced for constant ClickHouse message; parenthesized subscript for pg
- Go SDK module test reads generic function signatures with nested type brackets
- A table derived from a function is not moved to another region on its own
- Trino BC year correction reads YEAR(value) so regenerated SQL is not corrected again
- Fdw validator refuses an unlisted option by name on ClickHouse; psycopg2 errors read as PostgreSQL's
- provisa_raise's two overloads as one statement each
- Three integration failures of release 512 (R512-INTEG3)

## v0.1.0-alpha.511

Released 2026-11-22.

### Features

#### Admin UI

- Maintainer 2026-10-30: the ERD is a main view of the Tables page, swapped with the list in place by an icon in the page's toolbar, filled while on, the way the Ontology view is; it is no longer a modal.
- Maintainer 2026-11-11: opening a detail view puts it in the address, so every detail view has a precise link (not a search) and Back returns to it.
- Maintainer 2026-11-11: a glossary term may carry its calculation method beside its definition: how the measure or derived value is computed, in business language (for example net revenue is gross order value less refunds and discounts, on the order date, in the order's currency).

#### Business Glossary & Ontology

- A third generated system schema, ontology, holds the model's meaning, as meta holds its structure.

#### Column-Level Lineage Graph

- Maintainer 2026-11-09.

#### Command Line

- Maintainer 2026-11-09.

#### Control Plane

- The control plane is PostgreSQL only, in every tier and every test: embedded PostgreSQL (pgserver) where no control-plane URL is given -- demo, native, desktop, an ephemeral profile (in a throwaway data directory removed when the process ends), the UI e2e lanes and the unit tests -- and an external PostgreSQL server otherwise.

#### Cypher Query Frontend (Phase AU)

- Cypher's temporal values are read as openCypher defines them.

#### Data Catalog Integration

- The data product panel shows the product's owner a different subset from other readers.
- Maintainer 2026-11-11.

#### Demo Provisioning

- Each published named demo is its own bundle, built and published on its own and never part of a release or the app image.
    - logs, code directories and download_from follow held() for the own-disk rule

#### Deployment

- A HOSTED DEPLOY ASSERTS ITS COMMERCE CONFIGURATION BEFORE IT SHIPS ANYTHING.

#### Environments

- A credential addresses exactly one environment.
- A merge can be scoped to part of a model.

#### Glossary Admin

- [SUPERSEDED by 2026-10-22 -- the page is named Ontology in the UI and its route is /admin/ontology; the API path /admin/glossary is unchanged.

#### Hasura Migration

- Maintainer 2026-11-09.

#### MCP & AI Integration

- Maintainer 2026-11-13: an LLM client is sent every MCP tool's definition on every model call, and the server's full list is large (88 tools, about 15,000 tokens, measured that day).
    - List only the tools a session's roles may use; each visible command is its own typed tool
    - A sip session lists no command tools; they are listed in full mode only

#### Protocol Conformance

- Provisa's Arrow Flight endpoint speaks the Arrow Flight SQL protocol (Arrow's FlightSql.proto), so standard Flight SQL clients (the ADBC Flight SQL driver, the JDBC Flight SQL driver, tools built on them) connect and query it.

#### Registration & Governance

- Maintainer 2026-11-10.
- Maintainer 2026-11-17 ('def need to have hyperlinks for cypher/sql/sparql/graphql - to see a relationship... similar to ones we have in the data products screens'; 'we could create queries for relationships across all surfaces as well').
    - A relationship links to itself on every query surface
    - A table's Identity section links it on every query surface
    - A relationship's gRPC link reads it through its own field

#### SPARQL Query Frontend

- SPARQL is a graph query language served over the semantic model, a peer of Cypher.
    - Drops and Show children stay in the selected domains, one shared path finder
    - A SPARQL drop's scope in the vocabulary's labels; the SPARQL view reads the graph schema

#### Security

- [SUPERSEDED by 2026-11-10 -- the default applies only to a column registered with no grant named.

#### Source Connectors

- Maintainer 2026-11-09.
- Maintainer 2026-11-09.
- Maintainer 2026-11-15: 'add a requirement to code resolvers to use a @change decorator, that is only called when the code resolver is landed'.
    - A code resolver's incremental setting on its form and on the landed view

#### Table Registration

- Maintainer 2026-11-09.

#### Workflow

- Maintainer 2026-11-07: rather than Provisa sending email notices, larger organisations run approvals in their own workflow tools (ServiceNow, Jira, Slack workflows, Power Automate, Camunda, Temporal); Provisa feeds them and stays the system of record for what was decided.

### Changes

#### actions

- Read an action's nested relationship fields through the governed pipeline

#### admin

- Tables listing hands timeTravel the view's schema

#### ai

- On a server of many no AI value comes from the server's environment

#### api

- Binding refusals answer under their code on the Cypher and SPARQL surfaces
- /debug/logs is the platform plane's
- An API table the operator puts on its replica is read from it, never fetched

#### api_source

- Hold OAuth tokens per organization and per resolved credential

#### auth

- A personal access token's scopes are the roles it may use
- A signed-in register needs user_management; only a verified email is matched
- A signed-in register that names no org is refused, not a 500
- Wire sign-ins act only as held roles; cross-org judged from assignments
- HTTP and Bolt act only as held roles; Bolt judges cross-org from assignments
- Wire sign-ins judge cross_org with the deployment org bound

#### bench

- Read REST field names from the anyOf fields form (R511-S4A)

#### billing-ui

- Stripe embedded checkout replaces the Lemon Squeezy overlay

#### binding

- A text given a vector query is stamped as the text; a failed statement command is named
- A join over a relationship that feeds a search is the feed's; sonnets links its echoes in one statement

#### catalog-import

- Glossary reading on its own inbound port; MetadataExport stays outbound-only

#### clickhouse

- A time of day held as Int64 microseconds on servers without Time64
- No raised AST bounds; the range fold no longer needs them

#### cloud

- first-login ends the Firebase session; seeded public sandbox invite; only reset wipes

#### codesource

- What a code resolver must be, and the call that reads its matches
- @change keeps a landed code resolver's result fresh by cursor
- Count a brokered view's rows in mat_store; save a set's change under its bridge's schema; gate codeResolverIncremental

#### commands

- A source operation saved from the form is never declared VOID

#### compiler

- A statement binds a table's parameters in one step
- A join's keys are read from the statement; IN (SELECT) binds; a real-column filter reads its column
- end-to-end proofs of parameter binding; refusals carry their code on pgwire and REST
- A view is expanded only where it is read as a table
- Relate a subquery to a marked view along its relationship
- Key the physical table map by source and table

#### conformance

- Call every overload with edge values; served within a stated bound
- Read a call's grid row as the translator reads it
- An edge call reads at most 1001 rows
- The polyfill check judges a rewrite function's refusal instead of crashing
- The instance's PostgreSQL password is no name a measure reads
- The TCK session user is assigned tck_empty, the role its Bolt sessions act as
- The pgwire suite reads the validator's V007 by the function measure's rule
- Report a column call skipped by design by its group
- Psycopg date overflow tests pass since the encoder writes PostgreSQL's whole date range

#### conformance-tests

- Import by_design as the one sibling module, never re-executed

#### cypher

- A join onto a table's parameter makes it no key of the table's node
- A parameter's property binds it; a relationship joined on one is not written
- The first translation in a process does a later one's work
- A junction its own registered relationships join keeps its Cypher node; a junction suggestion names its junction

#### ddn

- Read only files whose real path is inside the project

#### demo

- Trade affirmation named demo
- Affirmation price break seeded above the matcher's tolerance
- Affirmation views join only along declared relationships
- Affirmation SSI relationships get their own GraphQL fields
- Affirmation legs view stored, so it feeds the matcher
- Affirmation card on the site in BI across sources; catalog search model
- Sonnets links its echoes in three statements under the parameter call cap

#### deploy

- Commerce preflight and first-launch forward the Stripe settings
- Assert billing settings after the compose that forwards them
- Read the env dump whole so no check fails on a broken pipe

#### discovery

- The count before Run answers for tables read only with an argument
- A table that requires a parameter is known from its registration and never read
- Mark suggestions found on reduced information; catalogue the dialog's refusals
- The count before Run reads no table and is an upper bound
- A column is grouped by the IR type its source's spelling names
- Keep and show what a run leaves out; ask Jev with evidence; state the confidence rubric
- A left-out proposal is accepted once its run has ended
- One table of a run's proposals with Apply; a new run starts from the last one's fields
- Run proposals declared in the SQL schema and the inventory; key tests pass the run's tables
- The model's score decides; Jev's is shown beside it; MCP discovery is a run
- Restore a run over everything as everything; name tables registered since outside it; wider result dialog
- Last run's fields only on New run; refuse a set of no table; name tables left out
- The relationships route refuses a field it does not read
- Each proposed pair measured on its data decides its cardinality and score; the threshold is the person's own
- Accept a many-to-many pair as a shared dimension
- Measure only the band, after Jev; key value overlap choice with cutoff and sample size
- A shared dimension's edges take unique names too
- One collapsible run block, Run in background, one page line; send no untyped name
- The run block's own line does not repeat its first line
- Date and timestamp columns are in no compared type group
- The key value overlap band runs from the cutoff up to the run's threshold
- Key value overlap is one engine join count per pair on limited non-null rows
- A run lists every pair it found but existing and not-again pairs
- Results open with a kept Score >= 10% filter; Accept acts on shown rows
- Every threshold and sample size a run uses is a run setting, recorded and kept per person
- The measure join runs governed without the approved-relationship check; an unreadable pair is left unmeasured
- One per-person settings store holds the run settings and the Score filter
- Relationship discovery reads and proposes only within the selected domains

#### duckdb

- Factorial past 32177 raises 22003 at once, as numeric_fac does
- polygon(n, circle), bit(.., n,..), date_mii of infinity and factorial past 4300 digits answer or raise as PostgreSQL does
- Bpchar past MaxAllocSize raises palloc's XX000, and a NULL typmod or explicit answers NULL
- A NULL path step into an object is 22004, as in PostgreSQL

#### engine

- The default Trino heap fits its 7g container

#### entitlements

- An email names a known person only by an address verified at sign-in
- Valid time on the entitlement store
- Owner capabilities and their kinds
- The expiry run acts on expiries and sends them through the outbound hook
- Stored effective rows per person, role and capability
- A model build recomputes every holder's effective rows, batched per org
- Role grants on every path recompute the person's effective rows
- A removed account leaves no effective rows under its name

#### environments

- Every environment route reads the caller's right in the path's org
- The owner path needs current membership and the path's org
- The env CLI names its org; org-path routes are checked to bind the path's org
- Stage in the switcher and on the environments page, translated
- Stage picker fits the row at 1280

#### federation

- The native attach carries download_from, which the sandbox check reads

#### functions

- A source operation that requires a parameter is a function read as its table
- A function's catalog rows are scoped to the table it returns; a spec is read once for its reads too
- A derived table is in service with its function; a relationship on a parameter is named; update reads the stored row only for a reading operation
- A derived table's parameters are named as the function's arguments, unaliased

#### glossary

- A person's term delete retires it
- A cut-off relationship suggestion keeps its complete relationships and asks again for the rest
- The ontology's AI assistants work only within the selected domains
- Definition assistant reads bound columns' descriptions, types and samples
- Definition assistant's own sample count; an unreadable table gives no samples and is named
- Term finding and table search work only within the selected domains
- List a catalog's business glossary; catalog terms become draft terms or merge
- No retirement history is an empty answer in the editor

#### golden

- Read demo views by schema.table key and the reader's names; bitemporal test refs the view's own catalog

#### graph

- Cypher graph labels follow the theme, and restyle on a theme switch
- Cypher graph colours from provisa-graph's graphTokens
- A cluster edge is laid out twice its label's width, so no two labels overlap

#### graph-render

- The image's renderer resolves the theme and Mantine that graphTokens import

#### graphql_remote

- A relationship is offered only to a table mapped in full
- A stored relationship takes the nested column it rides on
- A column in use refuses the whole registration

#### grpc

- read_mask relation paths read each row's relationships nested
- A field per relationship on the row message, named by its GraphQL relationship

#### http

- Name the kind and address of an httpx failure, never an empty reason

#### i18n

- Billing checkout strings and error codes in every locale
- The retired discovery.endpoint_has_no_key leaves every translated catalog

#### import

- Confine Hasura !include to the upload; permission values as sqlglot literals
- An imported role passes the role forms' checks and carries only rights its importer holds

#### jsonapi

- Row reads need no primary key; dotted includes and fields per included type
- A one-to-many include never collapses its resources
- A column named id is a real id; GET /<type>/<id> only for a real identifier

#### llm

- A model has an input and an output limit
- Stream a request the Anthropic SDK refuses to send whole; say a failed request in the product's words
- Read an endpoint's vault-held key where the vault is bound

#### mcp

- The MCP chat works only within the selected domains
- Every MCP chat tool stays within the selected domains

#### meta

- stand-in contexts carry parameters; no requirement id in the meta view SQL
- The registered tables view's SQL names no requirement

#### meta-views

- No requirement ids inside served view SQL

#### model

- deploy/undo and metric removal retire, never delete
- Withdrawn tests, catalog views and meta rows leave withdrawn out
- Withdrawn source's tables take no write ops; kept builds listed; fakes carry the withdrawn column
- A withdrawn table's builds are listed to who may preview it
- A relationship never hides a column; a clash is refused by name

#### model-store

- The store model leaves out built-in relationships

#### money

- Cents back to dollars by a decimal, not a Float64

#### mv

- A view over a command call reads the tables the call is given
- The preflight purity check refuses frame, generator and traceback attributes
- A held organization's Python preflight runs in a confined process of its own
- A held organization's preflight runs as a call to its warm sandboxed worker
- The preflight worker reads the environment its interpreter starts from
- A transform view's stored rows are read under the reader's row rules and masks
- A transform view's kept inputs come from the stored rule rows, building no role
- Stored code-command views read under the reader's rules; a rule change rebuilds, refused by name until it publishes
- A code-command view's rows are filtered by the reader's rule on each input through its relationship
- A read walks a snapshot of the MV registry; a server fault on /data/sql is a named 500

#### naming

- Pin customer360 incident-to-company field; disambiguation store holds naming_rules
- Dictionary first; rule form only for a word the dictionary does not know
- general-English noun dictionary (ESDB/SCOWLv2) first, lemminflect rules only for unlisted words
- An everyday plural is its own singular; a function word read as another noun is not inflected
- A tie between dictionary plurals is broken by general-English frequency
- A zero plural wins only in the dictionary's (fish | fishes*) pattern

#### nl

- Derived gRPC, JSON:API and REST panels read relationships nested
- natural-language query works only within the selected domains

#### offers

- A declared sample is checked by the build after the load

#### ops

- Publish ops.entitlements and ops.entitlement_expiries

#### orgs

- Deleting an org and granting org_admin need org_admin

#### packaging

- AppImage installs Provisa only from its bundled wheelhouse, never PyPI (R511-S6D)

#### parameters

- A table's parameter limits are published in the meta views and every catalog comment
- The table page states a parameterized table's limits; an unread profiler member is reported

#### pgwire

- Carry a MERGE's BY SOURCE delete on every path; narrow a MERGE's deletes by the delete rule
- An edge value is answered or raised, the connection kept
- A statement's own 0A000 no longer poisons a pooled passthrough connection
- A catalog function reads an oid past the type as oidin does and a constant NULL as a strict function does
- A call's type is read once per typing; ClickHouse's five range calls past 30 s answer
- A write to a session temp table advances the generation keying its cached reads (SEC-C2)

#### polyfill

- ClickHouse answers 12 overloads in DuckDB's form, verified on edge values
- Carry a ClickHouse call only where the statement says every argument's type
- Adapt time and interval, overlaps, int8inc_any and money's limits on ClickHouse
- ClickHouse's NULL array rule names what it reads
- ClickHouse answers regexp count, instr, substr, like and split; the old table keeps Trino's refusals
- ClickHouse holds a bit string as its text; 39 bit overloads answered
- ClickHouse's new rows keep every other dialect's old form
- ClickHouse answers array containment, array_remove, array_position from a start, pg_size_pretty, pg_encoding_max_length, pg_typeof, bit of an integer and max/min of tids
- read-first rows answer only calls the old table refuses; oidvectortypes stays refused on ClickHouse; a column's bit varying cast keeps ClickHouse's
- ClickHouse's array containment rows are their own family; a server form's split into rows stays refused
- ClickHouse's refusals name their call as name() of what has no form
- ClickHouse lcm, factorial and chr at their edges; a row reads its argument once
- ClickHouse in_range of numbers and float aggregates at PostgreSQL's edges
- ClickHouse to_hex and its kin read a literal past its type as PostgreSQL does
- ClickHouse sum of bigints exact and of floats overflowing; a kept row reads no argument
- ClickHouse text by characters and character(n) literals
- ClickHouse rows leave range forms' own text, char() and a form's abs as they were
- ClickHouse edge wrong answers (degree trig, double literals, byte compares, dimensions, ranges)
- Jsonb key existence and object keys on ClickHouse
- exp, ln and tanh of a double on ClickHouse
- round/trunc of a numeric to a negative or text scale on ClickHouse
- ClickHouse jsonb_exists_any/all read an untyped text[] literal; jsonb_delete by index on a ClickHouse without Variant types

#### profiler

- The classification sample is non-null values per column
- A masked or pii column shows its classification state and count
- A declared profile of a table that requires a parameter is stored; a code command's score follows's mask

#### provisa-graph

- Lanes draw each beside-lane name on its own run to the track

#### ranges

- ClickHouse reads a fold's items as ranges before the fold

#### rebuild

- Each schema build records its phases, cause, stamps and counts
- The admin pass-through hands the build no cause; its caller is read past it

#### redaction

- An error told inside a 200 answer is redacted like a 400

#### relationships

- A code resolver kept as a bridge view and two relationships, as one
- A code resolver set carries a junction relationship for Cypher
- Refuse ids with a prefix reserved for built-in relationships
- Code resolver set gated, readers by the visibility rule, guard after columns
- A code resolver set's panel note spaced, its retire named, its change form titled by the set
- The page's suggestions are decided in the run result's table; a relationship joins on its columns
- No suggested section on the page; a joined or decided pair is never suggested again
- Generated relationship names never collide

#### release

- Bound and retry notarytool submit; a stalled upload hung the Demo DMG job 44 min
- macOS Core DMG installs uv.lock's versions into the native runtime

#### rest

- Fields takes dot-paths through relationships and nests the related row

#### roles

- Org admins hold the five owner capabilities
- One job per standard role

#### sandbox

- A template whose shape is unchanged is kept; a live landing gives up its build-queue place

#### schema

- ADD COLUMN for every column added to an existing table

#### secrets

- The platform-plane secret search skips platform-state tables

#### security

- Hold a source's producer command to commands.allow_host_code
- Every value in the DuckDB engine's DDL is written through one quoting helper
- A held organization's member neither saves nor edits an environment reference
- SEC-C3b the seven failures of focused run 43877114094
- A governed statement calls no function that reads or acts on its server
- The redaction marker sent to a client names no rule
- A held org's downloads and its demo's logs follow held() and the declared paths
- Revoking org_admin needs org_admin at every door
- Hold a held org's webhooks, triggers, commands, sync/export endpoints, token exchanges, registries, code hosts and source clients to public destinations
- An org's redaction rules apply only to its own text, run bounded, and read no server environment
- /debug/logs filters with the bounded matcher
- An admin-trail entry is stored under and redacted by the org it is about
- Check applied webhooks and triggers, word endpoint refusals, pin Dataplex and Qdrant
- V007 serves the product's own call governance writes into a view body
- A view body's mark comes only from a view the server expands
- A view reference is the view only under its own schema
- A catalog-qualified reference keeps the catalog it names

#### setup

- first-run setup refuses a configured deployment

#### sources

- A held org's source reads no file on the server's own disk outside its folder
- Ask the held rule before the upload types' own path checks
- A JDBC source's file URL is held to the own-disk rule

#### sparql

- Wikidata branded source preset, starter tables, class-table builder (server)

#### subscriptions

- A Kafka sink and an open stream end with their owner's role; sinks capped per person
- Starting a Kafka sink needs the write right; claims-mode sinks end with the sign-in

#### tables

- AI describe on the Register table form before registration

#### temp-tables

- UPDATE and DELETE of a temporary table read as the session's role

#### textsearch

- ts_lexize of a constant is a text[], even of no lexeme

#### transpiler

- A rewrite's mention walks a statement only on its own dialect
- ClickHouse percentile of an array of fractions without Variant types

#### ui

- A role holding the query right opens the app on Explore
- Discovery dialog on the run API: scope, count, model, progress, Stop, run suggestions
- The file-source Combine switch lines up with the glob input, not its label
- The discovery dialog says its count is an upper bound and names the tables not read
- A created source whose tables were registered closes Your data on its read view
- A created source opens in its read view when registering its tables is skipped
- Clear npm audit high/critical advisories
- Withdraw and put back tables and sources; withdrawn badges; Show withdrawn in the ERD views
- No draft left in the table read view; a source's Tables section marks its withdrawn tables
- The token list's Revoked badge reads whole
- Put back's confirm is the filled primary button, as a non-destructive confirm is
- Discover dialog results scroll under a pinned header; New run beside Apply
- Mermaid 12 with mermaid 11's look pinned
- Discover dialog takes the wide size only for a run's results
- A many-to-many proposal is accepted as the shared dimension it names
- A many-to-many row's note names its dimension first
- Key value overlap under Semantics with cutoff and sample size; summary and admitted note
- Relationship discovery heads the model's rating Confidence; no date or timestamp groups
- The discover dialog sets every threshold and sample size; the count shows calls and table pairs
- Discover dialog is wide only while it lists proposals
- Relationship query links on every surface, each named
- Wikidata in the source picker; starter and class table chooser
- Wikidata class chooser groups browse and filter fields
- Drop formatter churn from untouched code
- A table's associated terms link to the term on the Ontology page
- Every column of the discovery results has a filter
- Duplicate in a row of labelled buttons is bordered and labelled
- Name the tables that gave no samples after drafting definitions
- Ws is a devDependency of its own, so the websocket e2e specs resolve it
- Context nav labels in every locale; docs name the Context pages
- Context Classification state as text; e2e for the read-only Context views
- List pages reopen the detail left open
- Data Products list filters by domain
- Wikidata starter/class switch level with the Identity row's inputs
- Tag list shows a policy badge only for a required policy

#### vector

- Embedding keys and addresses through the resolver; none from the server's environment on a server of many
- Refuse a missing embedding library at startup; hub endpoint setting; org OpenAI key and env base_url for embedding models

#### views

- A star over a view's code command call reads the command's declared columns
- A lowered view reference is the view under its org's derived catalog

#### wikidata

- Live CI check, i18n for 13 locales
- Keep describe-class queries within the query service's limit
- Keep the written join order of starter and class tables
- Count Wikidata in the sources index, site and tour

#### General

- Release Unit failures: core_long optional, affirmation wired, explode kept by name
- Full set 2 blockers A: audit stage column, step on the real control plane, ClickHouse forms matrix follows what CONF-CH4 answers
- Set 3 blockers -- stale fixtures and the DuckDB attach view's download_from
- Four integration blockers of R511-S4D

## v0.1.0-alpha.510

Released 2026-11-19.

### Changes

#### admin

- A bulk delete reaches each single delete when GraphQL runs it

#### api

- A client that disconnects cancels its statement on the engine

#### bolt

- An internal fault in RUN is UnknownError, not SyntaxError
- Answer each deliberate RUN refusal as Cypher over HTTP does

#### build

- Pyodide is pinned by sha256 and downloaded once per pin, never inside a build

#### clickhouse

- A decided CASE keeps an aggregate it would drop; a NULL array is described by its cast

#### commands

- Native SQL source_query command on a relational source

#### compiler

- A joined list row that is absent is no element, not one of nulls (J1218)
- Guard only a nested list, not a to-one; recapture GraphQL goldens (J1218)

#### conformance

- Bind before Prepare matches DuckDB 2.0's wording of a missing value
- An internal type's own functions are by design in the function report

#### core

- Background work submitted while shutdown runs is refused, never started on a fresh pool

#### data-products

- Gate bid and decision routes, one commit per product, hook secret as entered

#### discovery

- Ask before running, run only the kinds asked, use the assigned model's own key, say what each kind found
- A model answer cut off at its token limit keeps its complete suggestions and says so; accept or reject every suggestion in one request

#### docker

- Copy provisa-graph into the graph-render stage, drop the removed erd layout file (#340)
- Give pip a 120 s read timeout and 10 retries in the image build
- Give Dockerfile.dev's wheel stage the same pip timeout and retries

#### dq

- A product's checks name the failures of their latest scan
- Keep a regulation check as a Soda failed_rows rule citing its section
- A kept regulation check's condition reads the named column alone
- The regulation-check route asks pgwire for a sign-in's validator, not its own copy

#### draft

- An org_admin's SQL statement naming a draft reads it through the preview path
- An org_admin role's GraphQL and REST surface offers drafts, read through the preview path
- The ways to reach a draft are told to a role holding org_admin, marked as a draft's
- A draft is served by the right to register tables in its domain, not by a role id
- The Access section answers a draft to its preview's right; a catalog publish omits drafts
- An ordinary statement pays nothing for drafts; test stand-ins carry the build's fields

#### export

- Snowflake TERM tag in the landing reconcile; unset stale Unity Catalog tags

#### fakes

- The Test data dialog offers by column family, Stable only when it can be, and names the saved text

#### federation

- Never route a source to a connector whose extension has no build for the running DuckDB
- A closed native engine builds no runtime, and its close ends every open result

#### glossary

- Metric term picker, dataset metrics panel, locales, meta golden
- The term page says Grounded in columns

#### gql

- A free node never reads a parameterized table

#### graph

- Term lane level with its columns, blocks of siblings where their lines are flattest; tests and SPEC to the new rule
- A drop's path stays in the selected domains and out of system domains
- The paths between two nodes never walk a link from a constant
- Label pills read in the light theme; text colour by contrast
- Saved frames read back join the page's frames, never replace them

#### graph-ui

- Split the Cypher explorer node list into Nodes and Parameterized nodes

#### graph3d

- Read a term's snippet a hop at a time, each term once
- Open a term's snippet as every hop it read, in one query
- Pin each line name to its own line, hide colliding names
- A line name on a patch of the canvas, readable over its own line
- The Product map opens on products, their tables and product links
- A term's graph expands a table to its other columns, read on asking
- A selected term lights its associations in 2D (J1240)
- Open as query offers the search now shown, once its hop reads are in

#### graphql

- Where takes _not; the Ontology View's root excludes with it

#### i18n

- The translation memory records only the test-data strings translated here
- Translate maintenanceTab stopTitle and stopConsequence in every locale
- Keep the TM sidecars in their order, add only the two tag keys

#### installer

- install_systemd uses an env_file it defines, renders the unit atomically

#### ir

- Typed arrays are an IR type

#### lanes

- Fix the column lane, align tables and products to their columns

#### mcp

- list_fake_kinds names no column type when it reads the fake catalog
- describe_table names how the caller reads each column
- Sip mode lists a session its asking tools and adds groups on request

#### meta

- The meta relationships table lists no retired relationship

#### meta,background

- A retired domain is not in the meta domains table; cancel_background cancels queued work first

#### metadata-export

- Send ODCS customProperties to OpenMetadata in the shapes its model reads

#### model

- A draft's row of registered_tables is read by a role holding org_admin
- Retired column listed again is restored; retired objects declare no key and leave the ERD
- Retired objects are not served; retired names refused; restore per kind
- A relationship that joins a retired column is not traversable
- Retirement aftermath on the release branch
- A domain that still holds a retired table is kept
- A retired table holds its source too; refusals name it as retired

#### model-history

- Name each changed object by its model URI, never a serial id
- Keep the requirement id out of a refusal; the relationship fake is a whole row

#### model-reload

- Reconcile reads only the added and changed sources

#### nl

- gRPC preview row read unpacks the helper's (cq, result) pair

#### offers

- bid.granted stores None as SQL NULL; dbt product tests build the offer tables
- A synthetic offer is served through a role-wide fake mask
- A synthetic acceptance refused for a column with no fake lists the offer for review

#### ontology

- Draft explanation moves into the Draft badge tip

#### ontology-import

- import, review and apply an ontology from the Ontology page; a term shows its IRI

#### pgwire

- Describe ClickHouse's bytea, time, array and window results as PostgreSQL's types
- ClickHouse Strings of bytes read as bytes; bigint[] described by the call; ordered array_agg refused by name on ClickHouse
- A MERGE whose USING reads another source is read first, then merged on its target
- Describe only a literal cast to interval as interval; a column cast keeps the engine type

#### polly

- Polly reads the MCP explorer
- The /explore row says how a run_sql statement goes to /sql or /python

#### polyfill

- A column and a page per connector dialect; array_length reads its dimension on Trino and ClickHouse; refusals name the routed dialect
- array_length refused by name on array-less sources, first dimension only on Snowflake, BigQuery, Databricks, Hive and Druid; the index is one table per dialect
- array_append, array_prepend and array_cat of a NULL array on ClickHouse as PostgreSQL answers; the array text pass reads every statement's tree
- pg_timezone_names and timezone() of a POSIX zone as grid rows on DuckDB
- Trino type operators answer as PostgreSQL or are refused by name, from the grid
- Trino's engine errors of pg_catalog functions as grid rows
- int8shl's exact wrap, jsonb literals and pgwire's server forms on Trino
- age(xid), mxid_age, pg_char_to_encoding and the last Trino engine errors as grid rows
- json_agg of a said text and unnest of a tsvector on ClickHouse refused by name
- ClickHouse array_agg keeps its NULLs; current_schemas refused by name on ClickHouse
- ClickHouse NULL-array fold, text dates, date_trunc and window defaults as grid rows
- ClickHouse json_agg of said scalars, numeric_mod by nullIf; regression tests of run 43410717058 engine errors; polyfill docs
- A NULL IS NOT NULL is false in the ClickHouse CASE fold; record orders, int8shl, window offsets, array_to_string, ts_rank seed on ClickHouse; numeric_mod kept elsewhere
- A row polyfilling ClickHouse alone refuses nothing on a dialect with no grid column (array_agg, date_trunc, numeric_mod on spark)
- The last engine errors of run 43450123314: jsonb casts, spg_poly_quad_compress, range_intersect_agg
- ClickHouse answers bool and numeric of a jsonb value, its limits a grid Limitation
- ClickHouse reads the grid before refusing a type, and compares timestamptz
- ClickHouse answers max, min, isfinite, date, timestamp and date_trunc of timestamptz
- ClickHouse answers date_part, extract, overlaps, timezone and precision of timestamptz
- ClickHouse answers the 33 geometric measures through pg_forms_geometric
- ClickHouse answers bytea's functions as its bytes, date_trunc at a zone, tstzrange's bounds and to_char of a NULL
- An instant's row keeps the old form on a dialect outside the grid
- ClickHouse's four holes give PostgreSQL's answer, its error outside a bound, or a refusal
- ClickHouse's LIKE ESCAPE, timestamp bounds, row-computed range bounds, bytea LIKE/ILIKE and native exception text
- interval_mul, interval_div and mul_d_interval on ClickHouse, PostgreSQL 17's float cascade in Float64 (J1337 tranche 2)
- DuckDB keeps its own reading of an interval input not read here, refusing only what PostgreSQL refuses; function_macros reads a row named by its signature (J1337)
- DuckDB refuses by name an interval input it fails on or misreads, keeping a bare number of seconds (J1337)
- ClickHouse array_agg of arrays writes no NULL of an array; PostgreSQL's errors of its arrays, the edge of no rows raised by name

#### products

- Offer requests go through hooks; open offers are public data; sanitized profiles

#### provisa-graph

- Lanes placed from a barycentre order, spread to the tallest, boxes apart; labels sized and wrapped; readable fit; no dot grid
- Readable floor across too, a lane hint that says the wheel scrolls, depth redraw pinned
- A label wraps at its spaces unless a word is wider than its room
- Fit control fits the whole image; control tips on one line
- Draw a beside-lane line's name clear of the term boxes (J1227)
- A graph with a focus opens and resets with the focus in view

#### reload

- A retired source is not among the rows a schema build reads

#### request-thread

- The client watch keeps one receive relay; shard plan holds the disconnect test

#### router

- provisa-admin is typed and dialected by the source-state loader

#### sandboxes

- A template whose folder is not on this node is not served as built

#### schema

- is_system is a column of the sources CREATE TABLE, not an ALTER
- sources.is_system keeps its ADD COLUMN beside the table's others

#### site

- Sources story leads with classes and the connector tree

#### sparql

- A table the model reads through a view is named by its registered name

#### store

- Write a metrics view by its declaration alone

#### syncing

- A new entry's direction follows its type until chosen; tour says an entry can import
- An entry's panel offers Duplicate, and its head actions take the head's one style

#### tables

- Register table source picker omits __derived__ and is_system sources
- Associations relationship links carry the detail param; system relationships left out

#### tags

- Reserve the term tag name for the grounded term
- Tag definitions and assignments cite library sections
- Read tags report rows as the tag admin reads assignments
- Tags report reads term domains without the ontology views
- Required tags, on the admin API and as missing rows in the tags report
- One form for a tag assignment: reason, expiry and citations
- Meta views connecting tags, library sections and objects
- meta.library_documents, related to the library views both ways

#### transpiler

- Array text and NULL arrays on Trino and ClickHouse; Trino array results as PostgreSQL arrays
- ClickHouse's day of a value a call computes is Date32's, and the call keeps its bound
- The interval keyword's literal read whole; interval literals on ClickHouse, Trino and DuckDB answered or refused by name; f(..)::text of an interval call answered (J1337 part 1)
- array_to_tsvector raises PostgreSQL's error for a NULL or empty lexeme on the engine
- A grid row walks a statement only on a dialect it writes; forms and json matrices follow what the engines now answer

#### ui

- Graph marks only what a view sets; controls bottom-left, legend top-right
- Graph copy says done beside its control; ERD filter test reads the graph's dim class
- A junction is a diamond, the one named exception to the node shape
- Stacked terms spaced at the drawn node height; SPEC names the junction diamond
- A fit keeps the diagram below the legend
- PanelDelete releases its panel lock with the settle, not a later effect
- Data product offers in a tabbed right-hand panel; locale strings
- Product panel details closed by default; in-panel offer forms guard leaving; sample view placeholder
- Contracts only per offer; hand-written contract editor and save removed
- Contracts only per offer, no ?contract= links; offer change kinds in words
- Every list page's detail panel is in the URL
- Escape in a detail panel asks before dropping unsaved changes
- Derived roles and webhooks have their own deep links
- Bulk delete strings in 13 locales; Tables bulk delete keeps its refusals shown
- Ontology import review passes the busy-flag and panel-head guards
- An expanded term graph opens on the term alone
- An expanded term graph opens at the product graph's depth
- Each dependent of a refused delete is its page's label, linked to its panel
- A dependent's link reads at the list's size
- A 2D graph being laid out says so and draws no stacked nodes
- A graph's layout starts once the frame saying so is painted
- View controls sit in the canvas stack in 2D and 3D
- The ontology graph's Lateral edges chip is called Associations
- The Associations hint sits on a span round the chip
- A list page's own add button is the filled primary
- Reword the Related to dialog intro and heading in plain words
- A form read flows as its edit form; the term page reads through it, its state hints beside their values
- One Cancel button everywhere (CancelButton)
- The product panel's edit action takes the panel head's one style
- The data product page is summary rows; quality is status and counts
- Each test-data section lays its fields out in its own form layout
- A destructive confirm is filled red, one component, Delete says Delete
- A node picked in the plan diagram keeps the view; a row picked brings its node into view
- + Source opens empty; Duplicate opens the create form from a source
- Duplicate and empty create for Commands, Tables and Views, Relationships, Metrics
- Stop a running query in the SQL editor and the GraphQL, Cypher and SPARQL explorers
- Keep the query bar's Stop off the bar's edge
- Duplicate for Roles, Derived roles, RLS rules, Data Products, Terms, Triggers, Regions, Grants; _copy for SQL names; view copy name editable
- Duplicate beside Edit on a term; a rule's tip names its panel title
- The SQL page's running flag is cleared in a finally
- Stop all services asks for confirmation first
- 3D graph floor Grid is off at first; the choice is remembered
- Tag citations of the reference library in the tag editor, chips and Library
- Tag citation links read as links; the detail spacing; render fixes
- Native SQL arguments take no relation kind
- Table panel edits import set, file glob and column discovery; Register one blocked table
- Register sits under the row's reason; read-view guard knows the moved fields
- MultiSelect option carries its own reason when it cannot be picked
- The Tables field states its listing in its hint, at long width
- A native SQL command's read view shows its source and its SQL
- Register Table combines files into one table
- The Combine section reads as one block at every width
- Required switch in the tag editor and Required badge in the tag list
- A graph whose ELK layout fails after it started shows the error
- A change of size reads Enlarge; a row's detail reads Expand/Collapse
- Register Table keeps its Tables list open while the list is asked again; a remote source is saved only once its settings are read
- ELK layouts run through provisa-elk only; a failed layout is shown
- Every standard role sees its pages and opens the app on one
- Sandbox Create Organization signs out as Log Out does; invite button never switches role
- Discovery dialog's Run and Cancel sit in the form's footer spacing

#### ui,api

- Bulk delete on Relationships, Metrics, Sources, Roles, Domains, Data products, Tags, Scheduled tasks

#### General

- Tables panel leaves the preview when an action changes the panel body
- The SQL editor and modeling dialog hover buttons use the shared canvas controls

## v0.1.0-alpha.509

Released 2026-11-14.

### Changes

#### admin

- table_registration reads the materialized list and store info
- Redact credentials in any DSN query parameter
- Count only the materialized views the caller reads
- Redact odbc_connect and semicolon-separated DSN credentials
- Gate registerTables and tableAccess with require_capability

#### admin-ui

- Mail transport and MV actions asked a right the API does not (J684 follow-up, audit #7)

#### apply-dry-run

- Stamp write_ops on tables before schema build

#### audit tour

- Name the Ontology step term as the catalog stores it

#### bench

- A table save keeps its read wait

#### cli

- Provisa api, a generic call to an instance API
- Keep requirement id out of the --person refusal
- Diff keeps a typed-field reference and compares it only with a reference
- plan, drift exit, can-i, contexts, shared output and filter, wait, schema
- Query --changed runs the statements a model change affects

#### code-sources

- A code source can be written in Rust

#### codehost

- DuckDB 2.0 -- an engine error met as a code statement's answer streams is raised as DuckDB raises it; a full spill volume still refused naming the cap

#### codesource

- A sort past the capped DuckDB is refused by name, memory per thread has a minimum
- Refuse loose row types by name, drop preview typing
- The code can write an audit event to the org trail
- Size the Node host's record batch from its rows

#### compiler

- A mask the source cannot evaluate is computed by the engine, not refused
- A role context built over types already read tokenizes no SQL

#### config

- A change the model build does not read does not rebuild the schema
- The rebuild itself answers whether only the stamp moved

#### conformance

- The Cypher TCK stops inside its bound, naming the scenario in progress

#### connectors

- @requires tag, connectors config block, provisa connector build/check/rebuild
- operator-run connectors join by handshake; block in the model; private indexes
- The pairing explanation is help, not a hint
- Standard connector.yaml sets the store, defaults and fixed values
- Lifecycle tags, health shown on the source

#### core

- Table constraints upgrade in place on an older schema

#### cypher

- Write a session node's labels as JSON in its object
- An OPTIONAL MATCH walk that found nothing gives a null path
- A variable-length relationship variable with no path variable reads its walk's relationships
- nodes(), relationships(), length(), startNode(), endNode() of a carried path or relationship
- A value a WITH carries is grouped by its column, not a node's star
- collect(nodes(p)) of a walk is a list of node lists, read as nodes
- A variable-length pattern comprehension gives one column; its walk still fails past the depth limit
- A walk's property map filters each hop; [rs*] walks a carried list of relationships

#### dbt

- A dbt source type: manifest, offered models and commands, setup form
- Classify dbt_manifests and count the dbt source in the docs, site and tour
- A public, contracted model is offered as a candidate data product
- Registering a source's models as data products asks table_registration in the domain

#### demo

- The sandbox tier serves audit, now published

#### demo-templates

- A template's readiness record counts its store in one operation

#### demos

- Write glossary term names in lower case, and test it
- Publish the audit demo with a card from its real answer page

#### deps

- Raise locked dnspython to 2.9.2 (CVE-2026-128089)

#### discovery

- A catalog nothing has requested is not reported as being prepared

#### duckdb

- DuckDB 2.0 lambdas in the keyword form; pg_timezone_names' table macro before its value macro
- Postgres filter pushdown back on -- postgres_scanner 2.0.0 fixes duckdb-postgres#564
- DuckDB 2.0 -- statements on cursors, JSON extraction as a function, forms safe where 2.0 evaluates an untaken branch
- DuckDB 2.0 -- relations read with fetchall, the default connection read to its end, a JSON extraction a call takes read back as itself, lambdas sent as written in the keyword form
- DuckDB 2.0 -- streams from the statement's relation, a NULL scale answers NULL, the excerpt's run of carets dropped, sources reachable in the source-save doubles
- A PostgreSQL store's catalog cache cleared with postgres_scanner 2.0's postgres_clear_cache
- A SQL Server source pinning trust_server_certificate attaches with TrustServerCertificate=yes
- A live read's NULLs inlined typed as its table declares; a view over an empty search keeps its scores DOUBLE
- Airport from Query.Farm's repository on DuckDB 2.0; provisa-duckdb-ext 0.2.2 carries it
- The connector probe brings airport up from its repository, as the loader does
- DuckDB 2.0 -- the control plane's catalog cache cleared on every registry walk, so an org schema made since the attach resolves
- DuckDB 2.0 -- every database opened without 2.0's remote_pushdown optimizer; a statement over a large constant list planned in milliseconds, not minutes
- DuckDB 2.0 -- a geometric form's run of names written as a pipeline; the deepest bound in 1.5GB, not 4.4GB
- A JSON step keeps DuckDB's own arrow outside a call; JSON_EXTRACT only as a call's argument

#### duckdb-ext

- Mirror every extension with its.info; staging refuses one without it; provisa-duckdb-ext 0.2.1
- Ship and stage Query.Farm's repository trust anchor; crypto unknown-repository is not staged

#### duckdb-runtime

- Attach another region's store once when two reads reach it at once
- Restore the attach lock after the red probe
- Restore the attach lock after the second red probe

#### entitlements

- The core of per-person entitlements on a coarse role
- The nested claim is named in each identity provider's settings
- Product save reads the caller through the resolver info; entitlements tables never travel
- One write API for a principal's lists
- People search and grants by email that attach on sign-in
- Person roles and kinds reads on the entitlements API
- Names tree in the model's spelling; undefined IdP roles left out of /roles
- Mirror identity provider role claims at sign-in
- rule, add-access, history and per-capability reads for the UI
- Expiry rules end every capability they name

#### entitlements-ui

- Read kinds, names and a person's roles from the API

#### ephemeral

- Name session tables quoted so a label in capitals passes V006
- Name anchor tables in lower case, as Trino's store catalog finds them

#### export

- A config export keeps seeded data product members and relationships to seeded tables

#### federation

- The DuckDB engine attaches only what is staged; MotherDuck refused by name
- Not attachable means replica; unreachable only with no reader, shown at add naming what is missing
- Read the DuckDB version for MotherDuck in the module that owns DuckDB

#### golang

- Go code sources get provisa_services

#### gql

- A path over the session's graph starts from its more selective end

#### graph3d

- A product graph opens on its product, the rest of the model on asking

#### grpc-remote

- A source's message classes in a descriptor pool of its own
- The demo server builds its message classes as load_stubs now takes them

#### i18n

- Translate the org engine strings for the platform administrator

#### image

- The product image carries a C linker for Rust sources

#### library

- A top-level Library page with a background index job
- Upgrade an existing reference_documents in place

#### lineage

- Receive OpenLineage run events into the lineage graph

#### mcp

- Every MCP call runs as a principal with its entitlements

#### metadata-export

- Exported data products carry their grounded terms

#### metadata_export

- Scope product_memberships; include graphql-demo tables in config
- product_memberships refuses unknown members, tolerates seeded ones
- An edge, rule or lineage leaf on a seeded table publishes nothing

#### mv

- Serialize store schema creation with a per-schema advisory lock

#### oauth

- A refresh lock is released by name before its session is closed
- Closing a refresh lock whose session already ended releases nothing

#### org-engine

- The lane is read-only for the org, saved from the Platform page
- An org admin changes its own lane on the org page

#### pgwire

- pg's last three function-check differences (J1185,)

#### rebuild

- One rebuild lock per runtime; a reload builds only a stale runtime

#### release

- Platform connector block as a release leg
- Build the Spark connector image into the run, push it only at publish

#### reload

- The config watcher waits for the save it follows

#### replicas

- A table says what a read does with nothing landed

#### residency

- Without the freshness guarantee a read answers from the replica it holds

#### scheduler

- A scheduled job is not audited as the request that last armed the wakeup

#### schema

- Every column added to an existing table has its ADD COLUMN IF NOT EXISTS
- Drop constraints removed from CREATE that survive on older planes (J1158)
- glossary_terms.iri is added to a table that predates it

#### secrets

- Account for reference_documents.pending_content in the reference search

#### settings

- Naming and processing settings are the org's
- An org-only graphql_remote save leaves the deployment config file

#### site

- Tighten the home page for product-led adoption
- The rotating headline keeps one height
- The AI access guide points at the queries report
- Stylesheet changes reach returning visitors, button reads Live Demo

#### snowflake

- Dynamic Tables and Tasks as tables and commands
- Read the connector error class through the driver that owns it

#### spark-e2e

- Set SPARK_HOME so pyspark-client probe succeeds in CI

#### sql

- A command the role may not call reads as a name never registered (V006)

#### sql-validator, ephemeral

- A field of a derived value column is read; a session node keeps its alias's spelling

#### start

- End the launch when the backend fails to start
- End start-ui.sh when the backend fails to start
- Refuse a virtual environment out of step with uv.lock

#### storage

- An org store is assigned by the platform administrator

#### store_config

- Revert J1161 seeded-table inclusion; fix product_memberships skip

#### tables

- Register several tables at once, from the source just saved to its data

#### transpiler

- A to_json of a map or a list is encoded once on DuckDB
- A to_json of a to_json is encoded once on DuckDB
- Cast an array literal to its own nesting depth, not the declared type's plus it
- Give array_cat a Trino form
- Give an array's @> a Trino form
- A to_json object value reaches Trino as FORMAT JSON text

#### ui

- A landed result shows no row count; the redirect test finds the row-limit option in its portal
- A Quality contract read cut short by its panel leaving answers null; e2e budgets from measured CI latency
- Source sign-in page reads the runtime base domain
- Each admin page one layer: the stores on Platform, Cache per right
- Translate the DuckDB thread memory refusal into every locale
- Give the Unregistered badge its own shell row
- Point a regional org on a plan to Billing
- Add assign_entitlements capability to DEFAULT_ADMIN_ROLE and locale catalogs
- Entitlement strings in every locale
- Grant and end entitlement lists from the Team page
- Cascading searchable pickers for entitlement lists
- Entitlement pickers claim their Escape and sit beside their level names
- Entitlement ended and superseded hints use the shared Tip
- A grant's end dates, soonest first, with extend on a list's end
- End dates keep their dates on one line; the superseded hint sits on its text

#### windows

- Pin and cache the WSL rootfs, verify its sha256

#### General

- to_json of a list of instants reads as PostgreSQL's does
- Enforce column visibility in minted listener, skip function-call table refs
- Governed pipeline enforces column visibility when context is empty
- Enforce calling role governance on minted-token listener
- Resolve a qualified column outward and refuse an unresolved one; drop listener bolt-on
- A column registered with a grant named keeps exactly that list
- Governance caller sees all columns; command ops survive hidden input
- Revert governance gate widening; fix integration test caller
- A code_command's table arguments are prepared, not passed through
- Scalar SELECT fn(args) form and minted_call_tokens parity
- Resolve diagnostics in test_background_work.py
- Rewrite only qualified calls recognised by node type

## v0.1.0-alpha.508

Released 2026-11-10.

### Changes

#### admin

- Each page's UI gate matches its API gate and owner

#### audit

- Let an account's erasure tombstone query_audit_log
- Keep the requirement id out of the audit-rule DDL

#### authz

- The assignment is the grant
- Add command_execution to fixture roles for admission-every-surface test (R508d)

#### ci,sharepoint

- Let the runner's pgwire server read the certificate

#### codehost

- A built image's worker has its thread pool sized at spawn

#### codesource

- A code table is given the arguments its governed relation passes up
- A host on inherited sockets has its thread pool sized at spawn
- A built image holds the provisa modules its PostgreSQL protocol imports

#### conformance

- Take psycopg tests that pass now off the expected-failure list
- Charge a pool worker's late thread exception to the test that started it

#### contracts

- A version snapshots a column's declared type as the store holds it, null when none
- A version column's type is required; registration guarantees it
- A table save snapshots each column's resolved type

#### cypher

- Schema procedures take YIELD/RETURN; model nodes keep stable ids beside a graph session
- An unlabelled relationship read skips relationships lacking the property its WHERE filters

#### data-products

- Refuse moving a product with members; exports tests to the m2m shape

#### demo

- Users id and name served to org_admin through data_steward, not by name
- customer360 relationships get distinct GraphQL fields
- customer360 views filter by one table's columns, as the join guard requires
- Restore view_* names in account_health product; copy source_catalogs in cloned env (R508e)
- test_fake cloned env reloads masking_rules with faking=True (R508e3)

#### demo-sandbox

- test_fake cloned env reloads masking rules with fake generators

#### demos

- Replace RELATED_TO term edges where a truer type fits
- The data room reads SUM of a bigint as the numeric PostgreSQL answers

#### docs,demo

- No requirement ids in the governance note; starthere users serve org_admin the id and name

#### e2e,sharepoint

- The certificate path both Trino and the host's server can open

#### engine

- A statement runs in the pgwire session's zone
- The session's zone written into what Trino and ClickHouse read of an instant
- A text function's result is no instant to ask about
- ClickHouse zone answers typed for Arrow, Trino to_json of a timestamptz as PostgreSQL's
- ClickHouse start of a second keeps its fraction, a replacement of nothing is served, the forms matrix is the replay's
- A range reads an instant that names UTC; Trino's start of a microsecond is the value

#### exasol,saphana

- An unquoted reference reads the governed relation's quoted output; the register form waits out a model rebuild

#### federation

- A governed relation is read as its table by predicate propagation and the ClickHouse scan
- Connector server exit error names the Java root cause
- Read the control plane's attach from DuckDB, refuse provisa_admin for a source
- A pooled ADBC engine read holds no transaction between borrows

#### governance

- An action reads only its served columns; tests read answers; no shared registry
- A read's governed relations serve the outputs it reads; a path column is its path
- A path column is read by its name, and at its path on Trino's MongoDB catalog; every chain level reads only what is read
- Path columns are served by the governed relation
- Sources declare how they serve a path column; a SQL path column is a String
- What a statement names beyond a table's columns reaches its governed relation

#### graph3d

- Term graph in demos: 2D at one hop, emphasis, tooltip, crossings

#### grpc

- One proto field per remote GraphQL parameter

#### grpc_remote

- Register gRPC tables under lower snake case names
- A gRPC table is addressed in SQL by its convention alias

#### guard

- Whether a statement is connected is settled without listing its unions' branches

#### join-guard

- A filter on a window result over joined rows is not a match

#### lineage

- Fold a view between an input and a member into the column edge

#### live-only

- Cut a live-only table's part where its governed relation stands

#### mcp

- The tool request shim carries headers, so MCP decisions survive the idempotency key

#### meta

- Read product membership through the junction tables

#### meta-views

- Read registered_tables before table_columns, as schema.sql locks them
- Drop a requirement id from the table_columns SQL comment

#### model-build

- Replace lineage edges and checker targets one build at a time

#### model-names

- Replace the stored names one build at a time

#### names

- Store the names table in one batched insert

#### naming

- Rules for every client-facing name kind
- Names table built per model version
- Names table published as meta table with a report

#### orgs

- Account deletion removes each org's copy of who the person was

#### pgwire

- A client's catalog statement runs unprepared and without JIT on the control plane
- Read a TimeZone bound to set_config
- Read a POSIX TimeZone with no abbreviation

#### polly

- A delivered file downloads, and no delivery is said as none

#### rebuild

- Write names-table after schema_version increments, skip for env builds

#### release

- A commit scope of requirement or work item ids is no scope in the notes

#### site

- Dremio is not an engine Provisa can register

#### sql

- An aliased table's published columns are lowered like any other's

#### startup

- Type the registered table name in the admin key pass

#### transpiler

- A timestamptz literal names UTC on Trino, Presto and Athena; json_agg and json_build_object of a stated instant refused by name on Trino
- ClickHouse start of a sub-minute unit writes no dateTrunc in either branch
- Cypher range() on the pg engine is generate_series, not sequence
- Cypher list functions on the pg engine are PostgreSQL's own
- J731 english_stem keeps an empty stem and a word over 1000 bytes, ts_rank of no lexemes is 0
- A NULL beside a range, multirange_cmp of columns, a multirange of an array
- J731 ClickHouse flattens one level, Trino counts past 10000 in blocks
- -> and ->> of a step the rows hold read a key or an index, never a path
- Trino's array index is an array's alone and counts back from the end
- J731 a token's parts by a searched CASE, which ClickHouse reads
- J731 a search reads a column's vector once, within ClickHouse's max_query_size
- A zoned instant's form keeps what the statement says of its value
- A to_json is told apart once, never around what json_encoded already told apart
- A to_json of an ARRAY_AGG or JSON_OBJECT is not wrapped, it is never an instant
- A to_json of a map or a list is encoded once on DuckDB
- A to_json of a to_json is encoded once on DuckDB

#### ui

- Name clash policy control
- Role form capabilities as one multi-select dropdown with a tick per option
- A graph redrawn mid-layout keeps its canvas
- A product's inputs are its Lineage panel's Inputs lane
- Show a delivered file in the Explore MCP chat
- List SQL explorer schemas and tables alphabetically
- Product membership read and written through the many-to-many surface
- Lineage inputs read product_ids, drawing a node per product; data products label and domain_has_members refusal in every locale; prettier
- An enclosing Tip stays closed while the pointer or focus is on a nested Tip target
- Admin and Docs move from the top navigation into the user menu
- Remove the Settings entry from the user menu
- A Kaggle search a newer one replaced answers nothing; a taken alias gets the source's catalog name

#### General

- A governed read keeps its instant on Trino, a row timetz has no date; tests follow the amended requirements
- Restore launch server and test ordering to unblock CI re-run failures
- Fail closed when table absent from visible_columns
- Populate visible_columns in _model() so V003 passes under fail-closed
- Route cloned-env surface copy through install_surface (J1157d)
- Populate state.tables in pg_backed_flight to avoid V003 on Flight DoGet
- Complete state.tables shape in pg_backed_flight fixture (R508c2)
- Clone path: source_catalogs, SYNTHETIC unbound, as_generated, __derived__ guard
- Synthetic env — camelCase param column rename and mat_store catalog not found
- Wire pgwire_pg_backend model_db + remove stale '^' MATRIX entries
- pgwire_pg_backend registers the meta catalog views as the product does
- A SYNTHETIC-bound env is built in full, not cloned from PROD
- pgwire_pg_backend grants the catalog client role its views
- A generated parameter column is published by its own name, no alias
- A client's catalog statement is answered whole, past the role's row cap
- A schema-qualified WITHIN GROUP or FILTER call is a call, not a column

## v0.1.0-alpha.507

Released 2026-11-07.

### Changes

#### api

- A TTL -1 API table with declared rows is read from its replica, never fetched
- Resolve a table's TTL before asking whether it is kept for good

#### demo

- Banksecrecy relationships get their own GraphQL field names

#### guard

- A union's branch choices are judged unexpanded, never listed as their product

#### macos

- Allow only the container-image unpack warning in Apple's notarization log

#### packaging

- Retry a dropped staple connection and fail on Apple's notarization log

#### tags

- Library document and section tags kept with the library

#### ui

- The tags scope bar wraps its twelve object kinds

## v0.1.0-alpha.506

Released 2026-11-07.

### Changes

#### conformance

- Keep psycopg's brace-form UUID parameter failures listed

#### demo

- setup_pulls waits for the view's read window to open

#### naming

- Name client-facing names through the naming authority
- naming.ts answers as naming.py, takes presets; B16 alias follows the convention (D18, B16)
- Type attach_catalog's source as Source | SimpleNamespace

#### pgwire

- Read a text Bind value as an array only for an array-typed parameter

#### reference-library

- read.xlsx workbooks, a sheet a section and a row a paragraph

#### schema

- Refuse a computed relationship's field another relationship holds
- Add the row rule, role and metric tag columns to a tag_assignments that predates them

#### ui

- metaGraph rowKey and ServiceNow schema name use naming.ts (D15, D17)
- Filter box on the Admin Reports list

#### General

- J856 /data/sql column_types lists a registered integer as integer

## v0.1.0-alpha.505

Released 2026-11-06.

### Changes

#### release

- Oauthlib 4.0.1 (CVE-2026-49272); keep openssl@4 headers out of the macOS PG build

#### tags

- Row rules, roles and metrics carry tags

## v0.1.0-alpha.504

Released 2026-11-06.

### Features

#### Admin UI

- Maintainer 2026-10-30: a layout is a saved arrangement of the ERD, for building a high quality diagram that can keep being revised.

#### Authorization

- A capability assigned to a role never widens that role's read or write grants.

#### Business Glossary & Ontology

- Maintainer 2026-11-03: "another angle for getting terms from docs would be a sql query with id + text against a registered table", then "it could literally just be domain,,table,id,text".

#### CI/CD

- CI runs a leak test on the local platform (embedded PostgreSQL and DuckDB): one server process serves a mixed request loop over every surface -- GraphQL, SQL, Cypher, SPARQL, pgwire, Arrow Flight, REST and JSON:API reads, a write, a subscription opened and closed, a sign-in and a sign-out -- for N iterations after a warm-up, then N more, and a churn of K demo sandbox orgs, each created, used and reaped.

#### Catalog Explore

- Polly can perform every action the UI can, as the chatting user, through the admin API the UI uses.

#### Data Catalog Integration

- Databricks Unity Catalog joins the data product export (docs/data-products.md, metadata export) as a target that approximates a data product, as the BigQuery Analytics Hub target does: Unity Catalog has no data-product entity.
- A feature that works but is not yet proven for production, such as a metadata export target not yet verified against a live tenant of that product, is shown as "<Name> (beta)" wherever a user picks or sees it, and its documentation states why it is beta.

#### Data Products

- The Data Products page and the core of its detail panel are drawn from the meta domain through the governed pipeline as the signed-in user: the product list, and each panel section's summary (the product's fields, its domain, member tables, commands, tags, glossary terms, data-quality and profile evidence, related tables and lineage) come from data_products_meta and its relationships and data_product_edges. [SUPERSEDED by 2026-11-06 -- lineage comes from the product lineage endpoint.
- The Data Product detail panel has a Knowledge Graph panel, one of its masonry panels, scoped to the selected product.
- A data-quality checker table's description states its quality claim: why the check exists, in business terms (for example, "Orders are complete and unique so daily revenue reconciles with finance").
- A data product's data quality has three parts.

#### Demo Provisioning

- A hosted demo sandbox can carry two regions, so a regions demo runs live and not only locally.
- A published named demo may declare, in its demo.yaml, the attributes its sandbox visitor carries (visitor: attributes: {name: value}).

#### Extensible Functions

- A deployment setting, commands.allow_host_code (off by default), governs host code: the python command kind (an in-process module:attr callable) and the script command kind (a subprocess on the server's host).

#### Federation-Wide Provenance Graph

- Every lineage surface answers only what the caller can read, through one shared server-side filter: the admin Lineage page (the federation graph and statement lineage), the data product panel's Lineage and Inputs, the product Graph panel, and anything else that names a field from lineage.

#### Governance Column Visibility

- A column's scope says how far beyond its table's domain it reaches, and nothing else: domain, listed or public. domain, the default: outside the domain the column does not exist; inside it, roles that reach the domain read and write it per grants. listed: every role of the organisation sees the table's name and the column's name in the catalog and nothing more (no description, type, sample, value or count); reading or writing it still needs a role that reaches the domain and holds a grant. listed is how a domain makes a table discoverable, so that someone in another domain (one allowed to bypass the relationship guard, for example) can find its keys and ask its owners for a grant. public: every role of the organisation sees the table's and column's names and descriptions, and the column is served to roles of every domain per grants; masks, row rules and limits apply as inside the domain.

#### JDBC/ODBC Integration

- Maintainer 2026-11-02: transport (HTTP, pgwire, Flight, gRPC, Bolt...), query language (SQL, GraphQL, Cypher, SPARQL...) and encoder (pgwire rows, GraphQL JSON, gRPC protobuf, Arrow...) are independent.

#### MCP Authentication

- MCP tool describe_role returns only the caller's resolved role (for a meta-role, also its members, derived roles among them) with each one's description, and the roles the caller may switch to: the set named_role checks a named role against (remote: the token's held roles, the role it maps to and its principal's derived roles; stdio: the pinned mcp.role set), each with its description.

#### Materialization Store

- Fixed table arguments: a table whose source takes arguments (a parameterized API table, such as a GitHub table taking owner and name) may declare the argument values in its config (arguments: {name: value}).
- Landing filter: a table may declare landing_filter, a SQL predicate over its own columns that is applied when its replica lands, so only matching rows are copied.

#### OData

- Maintainer 2026-11-01: a Provisa OData service, the easier lift with more commercial benefit, a very clean mapping of the model.

#### Profile Runs 3D Relationship and Distribution Views

- The profile runs modal has three more 3D tabs that share the Terrain tab's controls: drag to rotate, a reset-view control, and an expand button that opens the view in a modal at 95% of the viewport with its own camera.

#### Profile Runs Terrain View

- The profile runs modal (ProfileRunsModal, opened from the table editor's profiler panel) has a Terrain tab: a rotatable, zoomable 3D view of the selected run's column profiles, with one ridge per column arranged front to back from low to high values (categories from most to least common), each ridge's height equal to the rows per range, p5, median and p95 quantile marks, and a null-share block per column.

#### Schema Registration

- Discovery records the keys a source declares: its primary key, unique (alternate) keys and foreign keys, into the model (table_columns.is_primary_key and is_alternate_key, and foreign keys as relationship candidates), for every source whose catalog exposes them, starting with SQLite, Postgres and DuckDB and then each other connector that can.

#### Security

- Derived roles: roles derived from identity claims, which turn an attribute-conditioned (ABAC) column rule into an ordinary role grant (RBAC).
- Rights follow the request.
- Derived roles join the Roles list.
- Every role carries a required description of what it is for: ordinary roles, derived parent roles and the seeded roles (whose descriptions the deployment writes).
- The Security page's role detail panel shows the role's effective rights, as the composition of scope, capabilities and grants: every capability the role holds with the role it comes from (its own or the ancestor that carries it), its domain reach, and per table and column the access it has (read, write, masked, row rule) with the grant that gives it and the column's scope.
- A table's detail panel answers who can read or write each of its columns: for a chosen column, every role that reads it, writes it, sees it masked or has a row rule on it, each with the chain that gives it (the granting role, the ancestor it is inherited through, the column's scope and the role's reach).

#### Source Connectors

- A MotherDuck database is reached in place on the DuckDB engine as well as on the Postgres engine: the DuckDB engine attaches it with DuckDB's MotherDuck extension (md:<database>), signed in with the source's MotherDuck token (its password field) resolved with the standard resolution.
- A Node or Python code source can take its code from a folder on the developer's machine, and opens in VS Code from its form.
- Maintainer 2026-11-01: a source type called Generic SQL (generic_sql), so a database with no named source type can be registered and behave similar to something.
- Maintainer 2026-11-03 (after asking how feasible QuickBooks and NetSuite are, and adding QuickBooks sandbox credentials): QuickBooks Online is a source type.
- Maintainer 2026-11-03: asked whether a Go or Java code resolver is possible, and chose Go first.

#### UI

- Everything the UI saves in the browser is saved per control plane and organization, so each demo, instance and org keeps its own state: the domain filter, the explorers' saved queries and tabs, remembered collapsibles, and every other remembered choice.
- A named demo ships example GraphQL queries, one file a query in its directory (demo/named/<name>/queries/*.graphql), and the GraphQL explorer opens them as its tabs, in file-name order, the first time that demo is opened in a browser.
- A named demo has its own tour, the story of the demo told with its own data, for a demo that runs with no one to present it.
- Each tour declares its prerequisites, what its steps show of the org beyond the rights its pages need: the sources, the registered tables and whether a data product exists.
- A named demo, streaming (Live order stream): A live order feed arriving through Kafka or a webhook, joined to a static product catalog, on the demo's own containers.
- A named demo, GDPR at an international retail group (one group, EU and US subsidiaries): two regions, EU and US, defined in one model so that every cross-border data movement rule is coordinated and enforced in one place; the visitor stays on one node (the US node) and the EU region's setup is shown in tour screenshots or explained; EU-homed data is landed and EU-named views, including the in-region message scoring, are built in the EU region's own store at bundle build, and the US node reads them in place from that store, the per-request record naming eu as the serving region, or refuses naming eu when that store is absent; each subsidiary's own sources with their home region -- loyalty-programme customers with their marketing consent, orders, stores and staff -- plus shared reference data (products, stores), all generated; users with a region attribute and row rules on it.
- An industry vertical demo, insurance: Where is our property exposure concentrated against hazard risk?
- A feature demo, data profiling: The built-in Data Profiler profiles a demo's tables on a schedule; its results are governed tables the tour shows (nulls, distinct counts, value ranges, outliers), and a profile run is visible on each profiled table.
- A feature demo, data vault: how to set up a data vault in Provisa.
- A capability demo, provisioning: a warehouse takes several feeds (orders, inventory, prices) and builds large datasets as materialized views refreshed by the view cascade as the feeds land, then provisions them downstream to two consumers (a finance mart and a data-science feature store).
- A named demo's tour step can take its "as recorded at" time from data instead of a literal: as_recorded_from {step, row, column} names an earlier sql step of the tour, a 0-based row and a column its statement returns.
- A named demo may ship a notebook (notebook.ipynb beside its tour.yaml).
- The named demo churn answers which customers of a subscription business are about to cancel.
- The named demo "groupexposure" joins company data to public linked data by an identifier both share.
- Maintainer 2026-11-03: deleting a table can take a while, and the UI still let the table be used while it was being deleted.
- Maintainer 2026-11-03: the entity/fact form is built from the right primitives, but people won't get how to interpret their method into the primitive.
- Maintainer 2026-11-03: "reading a u.s. law text, extracting terms and applying a bank example, then querying based on a concept, could interesting"; chose the Bank Secrecy Act.
    - A served view is found by its stored name; a classified column is proposed its fake

### Changes

#### admin

- Gate specialized surfaces by their own rights (WIP)
- Nav and route tests follow the specialized gates

#### api

- A schema rebuild's lifecycle wiring failure raises

#### build_mongo_fdw

- Drop libmongoc's -Werror cmake option, which cmake 4.4 refuses

#### codesource

- A code host's rows are pulled on the statement's own threads, so a refused statement's process exits

#### deploy

- Put the org base domain in the API containers, and verify it

#### devcontainer

- Make the UI's port 3000 public when a Codespace starts

#### discovery

- A Register Table listing goes before the catalog index's next read

#### dq

- great_expectations checker connects to Provisa without the hstore catalog probe
- great_expectations checker percent-escapes the user and password in its URL

#### duckdb

- Drain results read from shared DuckDB connections

#### ephemeral

- Name a graph session's tables quoted, so governance's folded reading keeps them

#### federation

- Lock registered_tables before table_columns in fetch_tables

#### pg

- Run the engine's ADBC read pool in autocommit

#### pgwire

- J764 the engine replays write a jsonb answer as the wire does
- Send a reply's messages together, as PostgreSQL does

#### security

- org_from_host reads an org only under the declared base domain

#### site

- Architecture FAQ page, linked from the home FAQ and How it works

#### sql-validator

- Every alias the statement binds is in scope (J775)
- Judge an unqualified column at the relations that have it

#### tour

- reference-library tour steps name glossary_rw
- Test fixture library step names glossary_rw
- Anchor the Observability step on the trace feed, not the debug tab

#### transpiler

- The engine forms matrix recaptured; NULL array and pg_notify refused by name
- A NULL fraction in a percentile's array answers NULL in its place
- Trino's exact percentile over no keys answers NULL, not element 0
- Trino's exact percentile over no rows answers NULL as well

#### ui

- A table's class term is read-only, set from the glossary term
- Table API tab, Read grants and Write grants wording
- Read an org from the host only under a declared base domain
- Serve a null deployment-config.js in dev
- The table header's profile icon opens Quality with the profile in view

#### General

- J788 /data/sql writes a registered column as its registered type

## v0.1.0-alpha.503

Released 2026-11-05.

### Changes

#### api

- region-lane rebuild skips schema DDL; row-materialize wiring failure raises

#### contract

- Every remote call of a REST, GraphQL, gRPC or SPARQL connector is its contract's call
- A remote GraphQL table's keyed fetch is its contract's call

#### deploy

- Refresh the node's control-plane compose; name the container a failed verify finds down

#### graph3d

- The one graph's product layers -- commands, quality, product links, lineage
- A snippet holds its panel's place before it is seen

#### kafka

- A Kafka source reaches a secured cluster over TLS and SASL
- A sandbox's live landing reaches a secured Kafka source over its TLS and SASL

#### routing

- A SPARQL or remote GraphQL source is an API source: it lands for want of a capability

#### ui

- Observability says the ops traces table could not be checked, with the reason

#### validator

- A column is judged where it resolves; pg_catalog.unnest is a client table function
- A hidden column is refused in every clause; unknown sources never end the check (J597b)

## v0.1.0-alpha.502

Released 2026-11-05.

### Changes

#### admin

- admin-layer API gates match
- The invite gate names no role id

#### control-plane

- Create the embedded data directory parent; report the real start failure

#### demo

- Declare the audit demo's Assistance Listing and state joins
- Banking config region description quote breaks YAML
- The audit demo requires Provisa 0.1.0a497

#### demos

- Banksecrecy shows the glossary walk -- structuring and SAR passages scanned, a Polly step asks for them

#### devcontainer

- One container, no compose stack, so Codespaces creates it
- The environment is the checkout.venv, on a volume
- Forward the UI and API ports; fetch the manifest with credentials
- Singleton killer no longer kills the shell that launched the script

#### erd

- Save as keeps the new layout current in the link

#### fakes

- propose_fakes for named columns; testdata tour asks Polly for a fake

#### federation-ui

- A tab per region on Admin > Federation, each its engine store

#### llm

- Term scans turn reasoning off where the wire has a switch; other vendors keep their default

#### main

- The full unit suite green after today's focused-only landings

#### mv

- A join view never answers a subquery that shadows a covered table

#### profiler

- regex-declared classification kinds, 15 new sensitive kinds
- Scan text columns for sensitive values held inside them; hints on the column access settings and in the coverage report
- contained_pattern for kinds searched inside text; in-sentence hint noun

#### reference-library

- Neighbours in governed retrieval
- Graph retrieval over the glossary

#### regions

- Admin routes for platform regions and an org's stores and regions
- The platform grants regions and assigns stores; a region is an id, description, purposes and data addresses

#### regions-ui

- Platform page grants and regions, read-only Admin > Regions, sandbox note, purposes legend

#### reports

- Sensitive coverage is a seeded ops report
- The list highlights the report shown, a linked or default one included

#### retail-demo

- Title the GDPR demo "A Tale of Two Regions"

#### retail-tour

- Show where regions are defined before the residency queries

#### sandbox

- Prepare every published demo at once when the sandbox tier starts

#### term_finding

- Ask the vendor for one JSON object on every scan call

#### tour

- Testdata coverage step opens the sensitive coverage report

#### ui

- Page help opens on hover and stays open once clicked
- own-domain in the column scope selects
- Open a live demo outside the login's identity bootstrap
- Replace ~grounded with plain words in glossary strings

## v0.1.0-alpha.501

Released 2026-11-04.

### Changes

#### compiler

- Refuse shapes that hide a registered relation from governance
- Stage 2 refuses a parenthesised join group with a registered relation
- Govern a leftmost parenthesised join group as the flat join
- Quote a request-given name as one identifier

#### cypher,compiler

- Lower a write's WHERE from its tree; no SQL text rewrites

#### meta

- The meta seed retires the tables it no longer declares

#### ui

- page-level (?) help, first on the Reference library page

## v0.1.0-alpha.500

Released 2026-11-04.

### Changes

#### catalog

- A set-returning catalog form in FROM keeps WITH ORDINALITY

#### compiler

- Bind schema-qualified column refs before FROM rewrites

#### conformance

- apply's 2026-11-03/04 pgcatalog decisions to the function check
- A call PostgreSQL cannot make is skipped by design

#### demo

- Banksecrecy registered, captured and answering one way

#### demos

- The banksecrecy named demo -- the Bank Secrecy Act read, its terms grounded, asked by concept
- Banksecrecy aliases its two customer edges and asks Polly in plain words

#### devcontainer

- Dev container with pinned toolchains and control-plane PostgreSQL
- Codespaces-ready setup and feature lock

#### glossary

- The menu item is named Find terms

#### go

- A Go source's remote image; each language's image parts its own
- Each language's image fetch looks its install up when called; the Go tests pass export names
- A Go source names its Module and its Package; the proxies help fits one line

#### installers

- Check the bundled runtime, not the checkout, for provisa._encoders

#### library

- half-precision HNSW index for 2001-4000 dimension embeddings

#### pgwire

- query_to_xml and its kin map a row result's rows
- Answer the server state client tools read as Provisa's own
- current_setting shortcut only for a bare SELECT current_setting(...)
- comment-only query is empty; keyword after AS is a quoted label
- pg's last four function-check failures (J603,)

#### polly

- read_screen reports the data node
- read_screen's tool description names dataNode

#### reference-library

- Passages in pgvector under per-dimension HNSW indexes

#### sql-validator

- Fold identifiers as PostgreSQL does and refuse unknown qualifiers (J609)

#### ui

- Find terms wording for table scans;.xml in reference library pickers
- Find terms lists no scans only once it has read them

#### views

- A view the reader is served no column of is refused; banksecrecy masks once

## v0.1.0-alpha.499

Released 2026-11-04.

### Changes

#### admin

- Gate the ERD layout routes; drop requirement ids from fetch-paths
- ERD layout reads open to every signed-in role

#### api

- A query node serves no UI or UI backend

#### bench

- plan-cache hit/miss knob and a rows-and-masks governance variant
- The mask share counts the contract's columns, not every deployment column

#### codesource

- Code images carry provisa._encoders from the provisa wheel

#### config-watch

- Stop reading an org reaped during a check

#### conformance

- An overload with no compared answer is not checked, never a pass
- Side effects compared on pg, type and form for values that cannot be
- Every overload is passed, skipped by design or failed
- random()'s form holds for random() alone
- Real arguments for the overloads called with NULL only
- The 2026-11-03 decisions and the catalog's model skipped by design
- Not checked and not reached count as not tested, not failed
- An adapted case is marked with the outcome it counts as

#### cypher

- The maximum depth defaults to 1000
- A walk along a relationship of a table to itself passes the guard with its trail check

#### demo

- A built-in view ending in a comment no longer swallows the script terminator
- A template's build adopts its seed before starting replica convergence
- Drop "landed once when the demo is built" from source descriptions

#### demos

- Carry a demo's scans for terms in its bundle

#### deploy

- Verify sends a page-load request

#### docs

- Count 76 source types after Generic SQL and QuickBooks merged

#### encoders

- JSON surfaces answer from the Rust encoders; Python serializers deleted
- The plan's columns are the statement's first; integration and unit tests on the encoders

#### erd

- A saved layout's time is set by the database on every save
- A failed layout delete frees its confirm; the Layout menu's hinted trigger is listed
- The delete confirm comes before the Save-as dialog, so no save's await sits inside its busy span
- The automatic layout overlaps no two tables of a domain

#### executor

- DuckDB reads hand the terminal Arrow, rows built at the consumer
- DuckDB async rows built off the event loop; DIRECT driver reads Arrow
- Columnar reads answer PostgreSQL's error met mid-stream; 24:00 times

#### experiments

- Pgwire encoder benchmark and results
- Pgwire encoder benchmark and results
- Pgwire encoder PostgreSQL floats, named zones, ns units
- Pgwire encoder writes every type pgwire sends

#### explore

- OData and OpenAPI follow the navbar domain selection; Polly drives OData

#### federation

- Ship each generic engine kind's dialect as a named extra

#### glossary

- Fill the expert picker from a glossary_rw roster, not the team page's
- List only the caller in the shared sandbox's picker roster

#### go

- A Go source's reader and the manifest's Go rules
- Pinned Go toolchain; a stream yields a row and an error
- The Go host, compiled with the code linked in, and its sandbox

#### golden

- The GraphQL front gate's expected answer is the encoder's

#### graph

- A dragged SPARQL node stays pinned and the drawing is kept

#### graphql_remote

- Land connection tables at the page size registration priced

#### grpc

- Write values exactly
- A zoned nanosecond timestamp is floored to the microsecond

#### ir_arrow

- Read an Arrow UTC timestamp as offset zero, not a region

#### jdbc_source

- The attach check reads from the source before it passes
- The JDBC form picks a driver, takes a jar file, names no engine

#### org-registry

- Grant and register the registry view under the hold that rebuilt it

#### pg engine

- ordered-set aggregates, overlaps, character(n), json text, bounded arrays, interval elements
- Overlaps and quoted table functions reach PostgreSQL as written
- Catalog reads in regclass arguments, the catalog's function oids, pg_get_viewdef's size, clock and NULL types
- Amvalidate from PostgreSQL 17's opclasses, database_to_xml without Provisa's domains, decided errors

#### pgwire

- Hashes of time, timestamp, timetz, uuid and pg_lsn, float8 finals of a column
- ClickHouse reads date, time and timestamp literals, refusing only what it cannot read
- A time literal in a ClickHouse statement of these forms is read by time_in
- Zoneinfo timestamptz text, float4out for REAL, UUID bytes
- Delete the Python DataRow writers; every cell is the Rust encoder's
- A schema-named function in FROM is no table; regexp_replace reads its flags beside N
- Sequence functions and six-argument regexp_replace refused by name, skipped by design
- Lastval from the session's own inserts
- A bounded array sent as PostgreSQL sends it; lastval documented
- Inet text is PostgreSQL's whatever Python's ipaddress writes
- Advisory locks show in pg_locks; a lock with constant keys may sit in a larger statement
- set_config keeps a session's setting; current_setting(name, true) of an unknown one is NULL
- A sleep's time may be read from the clock
- A simple query's error ends at its ReadyForQuery
- LISTEN, UNLISTEN, NOTIFY and pg_notify refused by name
- A pytz-zoned value and a UUID's 16 bytes are sent as main's writers sent them
- pg_cursor lists the session's cursors and its open portal; pg_column_size of a computed value; json_object is the engine's
- A zoned nanosecond value is floored to the microsecond, a UUID is written as main's _uuid_text writes it
- Notices from the current lock; no requirement id in fetch-paths' heading
- ReadyForQuery reports 'E' after a failed statement in a transaction
- DuckDB answers System functions as PostgreSQL 17 does
- Answer an engine error met mid-stream, keep the connection
- pg_timezone_names left as it was, pending the maintainer's zone list
- regexp_instr's UDF is DuckDB's alone; the abbreviations' rows name their own columns
- DuckDB PostgreSQL-function leftovers
- pg_timezone_names in FROM is its rows; a table's XML row unpacked
- pg_timezone_names' rows name their own columns
- Timetz text, zone abbreviations and pg_timezone_abbrevs in FROM as PostgreSQL 17
- DECLARE, CLOSE and MOVE over the extended protocol run as the simple Query's
- A regprocedure's argument types compare as text; amvalidate waits on a decision

#### pgwire catalog

- PostgreSQL 17's predefined roles, strict catalog functions and statistics
- Reg types write meta's names; information_schema at PostgreSQL 17's oid
- A predefined role's privileges and acldefault answer as PostgreSQL 17
- Tablespace location, object identity, updatable columns and input checks answer as PostgreSQL 17
- The functions and descriptions PostgreSQL 17 ships are in meta
- pg_get_catalog_foreign_keys and pg_settings_get_flags answer as PostgreSQL 17
- pg_get_viewdef gives a system view's definition as PostgreSQL 17
- The indexes and constraints of PostgreSQL 17's catalogs are in meta
- *_is_visible follows search_path as PostgreSQL does
- A privilege function asked about another model role answers from its grants
- A source's enum types are types of the catalog

#### polly

- Read and operate the screens added since alpha.498

#### profiler

- A rebuild drops superseded result relations after its commit, 50 to a transaction; a sandbox copies only current ones

#### quickbooks

- Live sandbox test passes: quoted numbers, api_sources type check, one page size

#### reference-library

- Read eCFR's XML

#### sandbox

- The VM idle stop counts an open under way and the last sandbox request
- An open times its ask for a newer version and its waits for stores and template
- The VM idle stop counts an open under way and the last sandbox request
- An open times its ask for a newer version and its waits for stores and template
- A template is served as built only when it holds its bundle's profile runs
- A sandbox opens holding its template's Kafka-landed rows, its listener continuing from there
- A dropped open answers starting, and an open builds none of its template's runtimes
- A template's runtime build keeps the profile runs its bundle carries
- A patch keeps demo templates built under the same DDL
- The DDL fingerprint covers every source of an org schema's DDL
- The sandbox VM is not stopped under an open sandbox or another tier's visitor

#### serialize

- Exact JSON values in GraphQL and the shared JSON path
- Exact JSON numbers, json as text, integers by type

#### sources

- Generic SQL source type over any SQLAlchemy URL
- A held org's Generic SQL URL carries no driver options
- Held orgs give only allowed Generic SQL URL options; URL is pinnable
- Generic SQL form and Detect
- A customer JDBC driver behind Generic SQL
- The Generic SQL floor, read by column_value parameters
- A branded source's setup is Source.brand_setup, not a hint
- Read a Shopify source saved with its setup in federation_hints
- Generic SQL lands on Unit against main

#### start

- Build provisa._encoders before a source start runs the API

#### start-ui

- List every query surface in the startup banner

#### table-search

- Find a remote source's tables by description; no stale form problem
- The table named for the word ranks above narrower kinds of it

#### tables

- The table picker lists lookups apart

#### term-finding

- A table of terms and definitions, read with no model

#### tour

- find_terms, scan and library steps for a named demo

#### transpiler

- J455 slope is infinite on a vertical line, doubles compare as numbers
- J455 circle, lseg, path, polygon, line forms and polygon containment
- J455d the geometric forms left and width_bucket, on columns
- J455c2 the geometric forms plan in seconds on Trino and ClickHouse
- J455e Trino defines each geometric helper as a routine of the statement
- J455e a Trino statement's routine head survives what wraps it; floats replay within 1e-14
- J455f geometric bare names are refused rows; main's tests read Trino routines and ClickHouse SETTINGS
- regexp_instr's sqlglot-written forms are the OWN step

#### trino

- A list field's empty default is text like its json_format aggregate again (#286,)

#### tz

- One IANA release (2026f) for zoneinfo, pytz and the Rust zone tables, brought forward from fix/tz-one-release
- The JSON encoders' zone tests and lock at IANA 2026f, from fix/tz-one-release

#### ui

- OData viewer strings in every locale
- OData viewer keeps a query being built open on Escape
- A coordinator-served UI sends its data calls to a chosen data node
- A detail panel's delete works like its save
- A glossary term's Delete works like a save
- Modeling wizards relate each satellite to its hub and each effectivity satellite to its link
- ERD image controls in a hover bar, the open item highlighted, domains packed side by side
- The ERD keeps a domain the domain filter does not offer (ops)
- A table's definition is badged as defined in the table
- Move the ERD's hint off the diagram into the toolbar's (?) help

## v0.1.0-alpha.498

Released 2026-11-02.

### Changes

#### audit

- A governance read on the writer thread runs in the request org

#### bench

- A role chain lists what the role holds

#### demo

- Ground "group of connected clients" in groupexposure

#### notebook

- Read and write build text as UTF-8 on every OS

#### odata

- OData V4 service, first slice
- $filter, $orderby and the odata request timeout
- $expand, nested paging and the e2e test
- Show the endpoint in the startup log and the admin console
- Carry statement warnings in the body as @Provisa.warnings

#### pgwire

- Enums by a table's schema, audit the text sent, casts refused by name
- Timestamptz text, SHOW and ParameterStatus follow the session zone
- Type operators reach Trino and ClickHouse
- A Trino instant reads into UTC, a built-in type is no enum, a timetz keeps its encoder
- float4out takes Trino's digits from text that reads back
- Exact binary numeric past 28 digits, integer interval day split

#### polly

- Add the /odata page to Polly's page table

#### release

- Unblock Build Provisa Packages (guava CVE, arm64 docker save)

#### rights

- Viewer holds no catalog_read; a role map fits its panel on every open
- The Cypher and catalog-fact checks read only what their branch needs

#### startup

- The boot reads a schema's catalog once, not once a table

#### transpiler

- A call by pg_catalog is the call of the function on an engine without that schema
- The round-trip forms in PostgreSQL syntax, a numeric literal keeps its digits
- Numeric forms in PostgreSQL syntax, refused by name where a replay differs
- String and date forms in PostgreSQL syntax, refused by name where a replay differs
- Position edges, first match, and refusals from the replay on real engines
- The second replay on real engines read back into forms and refusals
- The third replay read back: a NULL part, zoned literals, an answer's scale refused
- Nameconcatoid keeps its text type, jsonb_numeric restored
- A large object form reads its bytes as bytea on Trino
- A bytea argument of a server form stays bytes
- A time beside a date stays refused on ClickHouse's server
- A server's state answered, and regexp_replace's Nth match, recorded on postgres:17.11
- regexp_replace's Nth match compiles on ClickHouse, repeat is a text on Trino
- A tid's and an aclitem's forms reach the engine past the held-type refusal
- A source's enum keeps its type on the wire, its functions on every engine
- A captured group reaches the first match on Trino
- Repeat has a form on every dialect, so only the rule's own step goes without
- A positioned regexp_replace reaches its row past the first-match mark
- Repeat of NULL is NULL for any count, N overrides the g flag on DuckDB

#### ui

- A copy button names its hint, the one tooltip
- CopySymbolButton keeps its title

## v0.1.0-alpha.497

Released 2026-11-01.

### Features

#### Business Glossary & Ontology

- A term's lifecycle is one status: draft, live, deprecated or retired.
    - PII on terms is its refusals in every UI locale
    - A term's status -- draft, live, deprecated, retired
    - A term's status -- Draft, Live, Deprecated, Retired -- and Deprecate, with a retired term's record
    - Term status is set by people, grounding is computed; agents see approved grounded vocabulary
    - Term list chips are icons (Box, Tag, Lightbulb, Eye, PencilLine)
- The ontology reports what a curator should look at as findings: GET /admin/glossary/findings (glossary_read, scoped to the caller's domains) returns each term with its findings, each a kind, a message code with its parameters, and a message.
    - Findings -- what a curator should look at, per term
    - To review reads the server's findings; Retire takes a successor and asks about lost tags
    - A product's status -- draft, live, deprecated, retired -- its lifecycle dialogs, findings and withdrawal from catalogs

#### Column Masking

- Every regex a user gives Provisa, a mask's pattern and replacement among them, is written in one universal dialect: the portable subset of literals,., sets [...] with ranges and negation, the greedy quantifiers * + ? {n} {n,} {n,m}, the anchors ^ and $ (the whole value), groups ( ) and (?: ), alternation |, and \d \s \w as their ASCII classes; a replacement is literal text with $1-$9 and $$.
    - One universal regex dialect, refused by name at save and lowered per engine
    - Preset placeholders as {first}/{last}; alternation warnings in patterns with ok true
    - A regex mask fails closed -- an unmatched value is fully masked
    - A null result value arrives unset, not as its type's zero

#### File & Lake Sources

- A files source reads each Excel workbook as the tables it holds.
    - A files source's Excel hints, on its form and in its mapping

### Changes

#### 3d

- A 3D stage draws on demand and nothing while unseen, so an idle page costs no CPU
- A turning stage stops after 10 s with no input on the page, and the core e2e lane runs with reduced motion
- Every network graph opens on its best view, turns about its spread plane's normal, and has a 2D view

#### admin

- The catalog and a table save stay within the acting role's grants
- A column's dependents are answered as their caller may read them
- Refusals name only what their caller may read; new tables answered at once
- The profiler, DQ and findings answer within the caller's grants
- fakes, synthetic data and the glossary within the caller's grants
- profiling, audit text and observability within the caller's grants
- Edits and delegations stay within the caller's reads
- Refusal texts name only what their caller reads
- capgrants10 -- a request's acting role reaches every surface
- capgrants11 -- the workbook answers a table saved since the build
- An OpenAPI source whose document is out of reach fails no Tables listing; its tables say why

#### agentdata

- Ask over two weeks, where customers do order twice

#### aggregates

- An aggregate or group-by with its nodes is one statement

#### analyze

- Cap the drawn plan tree under Mermaid's 500-edge limit

#### api

- The build loads each domain's stored graphql_alias
- Answer a MERGE/form or RETURNING write refusal as a 400 by name
- A client's error never names an internal schema
- An error naming no org word has no internal schema to take out

#### askamerica

- Prepare the adapter's catalog on first use; a key-check timeout is AskAmericaUnavailable

#### athena

- registerTable records the table format; a Hive MERGE is refused as a MERGE

#### audit

- A governance read on the writer thread runs in the request org

#### auth

- The login throttle keeps no failure past its window
- A named role set acts as its meta-role on every route, unsecured
- Unsecured gRPC and Flight bind a derived role's attribute; Bolt databases name derived roles
- A principal's role assignments are read one way on every transport
- HTTP's rules after the read apply on every transport

#### bench

- The lifecycle sizes every device's boot disk with one flag
- A ready device waiting for the others keeps its idle hold; each device's setup log is kept before destroy
- The backends device can be given its own machine type, its stores being sized for a large box
- One service builds the perf Postgres image; the engine runs it, so a parallel build no longer fails on the shared tag
- The backends agent is started when it does not answer, and the serve stop matches no shell of its own
- Seeding is its own job stored as an image; runs boot from it, checkpoint each variant and resume after a preemption
- Soak profile, sampled server tree, leak probe maps and pools
- The features test's first CI run, triaged
- Masks are checked per table, and MCP is pinned every role a features request names
- A local soak validation on the test instance, its contract readable everywhere
- A step's first error names the request it answered
- A sparql transport, its own dialect, rendered from the same contract
- The row-level refusal on gRPC, table TTLs in the apply phase, optimistic cells
- The Artillery ramps check their answers; the Cypher ramp uses live labels
- A saturation ramp's failed expectations do not end the sweep
- Bolt saturation coverage, Cypher cache opt-in, GraphQL ramp, no pg stand-ins
- The three-device server names a public URL for the SPARQL vocabulary
- The governance pass reads only orders, with columns to mask

#### bolt

- One statement per RUN; a transaction's results pulled by qid
- The browser's graph totals are unknown, not 0, when a count fails
- A commit and an auto-commit result end with a bookmark
- Temporal and point values travel as Bolt structures
- Only the parse decides a statement is a write; a write's own error is its answer
- neo4j names the home database
- Summary counters for Cypher writes on both write paths
- A Bolt RUN runs in its principal's graph session
- Answer CREATE/DROP DATABASE and select a created database

#### bolt, cypher

- Bolt and the Cypher route run a write through written()

#### build

- The model stamp is read after the build's own effective-name writes
- A reload writes no relationship name already stored
- A column transform's grants are folded over each role's ancestors

#### calendars

- The saved message names a calendar's version once ('v1', not 'vv1')

#### catalogs

- A Catalogs panel holds each catalog connection once, by domain

#### clickhouse

- A query that matches no row still names its columns
- The engine runtime's query names its columns when ClickHouse sends no block

#### codesource

- No engine attaches a code host; the image's front end serves no reads
- Code sources answer their own statements, direct and attached
- Code rows streamed end to end, a connection per concurrent call
- A code statement is complete only when read direct; a null test names an aggregate's expression
- Credit flow control, and a code source's DuckDB under the operator's bounds
- The read context, (inputs, context) for every table and stream, no parameter-as-filter
- Speed and memory as built, measured
- SQL and GraphQL mutations on a code table, routed to its commands
- A statement that fails stops reading the function's rows
- A worker closes its socket only once its reader has left it
- Connecting a remote host dials it to pair and to check, no third time
- A worker closes a lane's socket only once its reader has left it
- A code host's DuckDB is opened capped, by its source's own bounds
- The image copies core's engine_memory beside its front end; no symlink
- A column transform streams its read through the workers in 1000-row batches
- A column transform in a CTE is a staged, selective step
- An INSERT... SELECT whose CTE holds a column transform is refused saying so
- A staged CTE is typed by the model, its reads take their own parameters, embed() folds with them
- A pulled call keeps the request that asked for it
- A dropped pairing connection is a named refusal

#### commands

- SQL expression functions in SQL statements, acceptance test, locales
- Implicit meta reach for schema build and command admission only; defaults fill without refusing
- APOC path walks either way from a label back to it; docs for defaults
- A function the engine cannot write is refused by name at compile; sources route around; anomalies page generated
- A domain-prefixed command field is registered under the alias the schema names it by
- VOID commands; implicit-argument CALL in Cypher

#### compiler

- A where states a relationship's condition, compiled to EXISTS over its target; ilike matches with case ignored
- A session's temporary table comes ahead of a model table of its name
- Dropping an API table's union branches keeps a recursive CTE valid (#312)
- A relationship target is read under its join alias
- Pg engine reads a key-bounded nested field once

#### config-export

- A contract's created_at is the store's stamp, not written into the config export

#### conformance

- Type the pgwire fixture's columns as registration does
- The pgwire seed types a subtype as registration does, never sampling money
- TCK setups run with their query in one ephemeral session over Bolt
- The TCK's Bolt sessions sign in as a user mapped to tck_empty
- Bolt examples run as written under a role of their own
- TCK session setup ignores post-query steps; compare side effects
- TCK named graphs run their script in a session; test procedures are commands
- Every case is passed, skipped by design or failed
- Client and suite skips are skipped by design
- Cite driver and suite source for client and suite skips
- A TCK procedure's command is assigned to the roles that call it
- A control query on an empty graph reads the empty session
- A Bolt date time at offset zero is written Z, naming no region
- A pg_catalog function not served is failed
- Skip internal and index catalog functions by design
- Hash functions leave the Index functions group
- Form checked, a third status in the functions run
- Catalog function results by engine with rule footnotes

#### contract

- A column is declared, never promised; Promise means a data quality check
- Panels in three tiers on a shared layout

#### contracts

- A contract keeps its versions and names its breaking changes

#### core-lane

- DuckDB databases opened capped; a Kaggle token is its own credential; provision.py argv; tour clickBefore once; a single-file draft table
- Every DuckDB the base opens bare is capped too; OpenRouter passed once; Fuseki's heap sized for the e2e

#### cypher

- A GraphQL query of several root fields is a Cypher statement per root
- A GraphQL root's Cypher means what its SQL means
- A junction root is Cypher only for its declared types; one-table columns and IN lists
- A Cypher box of several statements answers one result per statement, each under its own tab
- A Cypher read answers what the statement says
- A single-hop type alternation over one junction's types
- A filtered root keeps its filter; a junction field or condition is its relationships
- A table semantic SQL names before its physical alias has its label
- $3 is the parameter named "3", not the number 3
- A query's Cypher carries the values its SQL binds
- A read using the engine's functions is answered by the engine
- A list function answers on DuckDB, and a slice is 0-based
- A map's key is read with.key, and a carried variable returns only itself
- A junction field's end node, built as one JSON object, has its Cypher form
- Open as query keeps a to-many field's own order and limit, or refuses
- A WITH right after a WITH reads the rows that WITH carries
- An UNWIND variable is each element, not its UNNEST's whole row
- An unlabelled node read backward is the relationship's target
- A node a property narrows to one type is built from its arm; a property of a node is a value, not the node (#292,)
- DESC puts nulls first; LIKE exported exactly; DuckDB LIKE escapes as PostgreSQL
- =~ matches the whole string; ENDS WITH is literal; Trino LIKE escapes as PostgreSQL
- A read missing a required parameter is a 400 naming it, each parameter once
- Every graph-route error is the app's error body; the frame says the reason and lists each access violation
- A mistake in the user's statement is refused at translation in their own terms
- An unbound name that is a bound variable's property is offered as it
- Every surface offers a bound variable's property for an unbound name
- A returned map literal answers its values, not their JSON encoding
- A property the label has not is null; every node's key is its _id
- Every node object and every walk holds a node's whole key
- What a read cannot answer has a code -- a failed conversion is null, Infinity is a 400, an engine's refusal is a 400 on every engine
- A read refused by name is answered with its own status and code, not a 500
- A refusal by name in a CALL, a write or the Neo4j endpoint is answered as itself
- A MATCH takes comma-separated patterns
- An OPTIONAL MATCH's WHERE is that match's condition and never removes a row
- An OPTIONAL MATCH takes comma-separated patterns and matches whole or not at all
- length(p) of a recursive path is its hop count; an undirected walk recurses both ways
- A statement with no pattern is a SELECT with no FROM
- Map arguments in CALL; number literal forms, ^, RETURN *, WITH DISTINCT, deep literals; parse errors are refusals
- mixed-type list literals, time values, deep-literal and map-temporal refusals by name; write refusals name the forms read
- Unaliased RETURN expressions named as written; sequence() is engine-only
- Relationships written without brackets (--, <--, <-->) are read; a single dash is refused
- A variable naming two things, an aggregate in a list comprehension and length() of a node are refused
- A WITH carries each node it names as that node (#293,)
- date(), datetime(), localdatetime(), time() and localtime() are casts or the engine's current value
- Column name conflicts, UNION column and kind mismatches, integer overflow, unknown string escapes, non-boolean operands, aggregates of rand() and a value matched as a node are refused
- Every unaliased RETURN expression, a property included, is named as written (a.name)
- Durations -- ISO-8601 answers, properties, duration(), between/inMonths/inDays/inSeconds and arithmetic, on the engine's interval
- Temporal values from component maps, Cypher's written forms and other values; answered as Cypher writes them
- date.truncate, datetime.truncate and the rest, with components put in after
- A date's, a time's and a date time's parts read as properties
- A zone the query names is computed with and presented; microsecond precision, nanoseconds as zero
- size() of a list written in the statement is counted there, size(null) is null; tested on DuckDB, PostgreSQL and Trino
- size() of a registered text column is its character count on every engine
- size() of any string -- a string function's value, a concatenation, a variable bound to one -- is its character count
- An edge touching a table SQL alone serves is no relationship of the graph
- A float divided by zero is Infinity or NaN, as openCypher answers; an integer divided by zero stays an error
- A statement that is not Cypher is "Invalid input", as Neo4j says it
- A node matched with no label keeps each property's type, and has labels
- XOR is two booleans differing, written as SQL reads it
- An integer divided by an integer is an integer
- IN, string predicates and IS NULL bind between + and a comparison
- List quantifiers over nulls are three-valued
- A list + an element appends it, an element + a list prepends it
- reverse() of a list reads it last to first on every engine
- keys() of a map answers its keys; m['k'] reads the key's value
- Values of two kinds are never equal and have no order
- A function inside collect() or another renamed one is lowered too
- properties() of a map is the map, of null null
- A CREATE answers its RETURN, and a junction relationship is written between matched nodes
- A string + a value is the two as one string
- time.truncate() of a time or a date time keeps its offset
- A node CREATE without a variable is a write
- duration() reads a computed ISO-8601 string with negative or fractional parts
- collect() skips nulls, and collects nothing as []
- A relationship CREATE reads each matched node apart
- toInteger() cuts toward zero; SPARQL's xsd:integer casts as XPath does
- Values the statement writes wholly are equal, in, and ordered as Cypher says
- A CREATE giving its node no property is refused naming the forms read
- A map a WITH carries keeps keys that differ in case apart
- A list of several types built from lists answers its values
- CASE, string predicates and indexes across kinds; UNWIND null; RETURN * by name
- An item of a list of several types has its size
- A key every unwound map literal gives one type reads as that type
- An item of a list of several types answers its value, in openCypher's order
- toString() of an item of a mixed list, and a key of a nested map literal
- NaN is equal to nothing and has no order, on every engine
- A string's \uXXXX escapes are read; the TCK runner reads cells as Gherkin writes them
- range() with a step of 0 is refused by name
- [*..] is refused as [*] is; unbounded patterns are by design
- A list or map literal of any depth is read; MAX_LITERAL_DEPTH is gone
- range() with a computed step of 0 is refused by the engine
- An OPTIONAL MATCH from a variable bound to null matches nothing
- A deep literal with computed items reaches the engine without its nesting
- A list slice counts a negative bound from the end
- Temporal values beyond the engine's bounds are refused by name
- A computed list index is 0-based, as a written one is
- A key of a map read from a list of several types is read
- A string indexed like a list is refused; a string parameter is a string
- A map or key bound to null indexes to null
- datetime.fromepoch() and datetime.fromepochmillis() are read
- Values the client gives are read by the engine, never written into the SQL
- A collect inside size() collects; an answer of no rows names its columns
- ORDER BY reads ASCENDING/DESCENDING and nested items; a pattern is a predicate
- A collect() after WITH... ORDER BY collects in that order
- One graph session per principal, the same on every client
- Graph session id is hex, grants read through the one rule, locales
- A kept translation is reused only for parameters of the same temporal kind and zone
- A junction CREATE may end on rows the same statement creates
- Governed DETACH DELETE of model nodes and junction-row DELETE
- A MERGE reads unrelated leading MATCHes apart
- REMOVE on model nodes follows Class labels and properties refused by name
- A node of several labels carries the columns its readers use
- An unlabelled match over no node type reads an empty relation
- Row counts of openCypher TCK scenarios over a session's graph
- A graph session walks a path function's unlabelled end
- An empty node union registers its columns like an arm does
- Session caps refused by name; TCK scenarios start empty; duration lists
- An undirected variable-length walk takes only relationships its start can reach (#311)
- A path search needs one end bound or labelled; a pattern no relationship matches is no rows (#313)
- A session path from an end the model places walks the model's relationships (#313)
- An undirected hop reads both ends; an unlabelled match keeps every node
- A path variable read as a value
- Arguments the engine has no overload for
- ORDER BY ranks nodes, relationships and paths in openCypher's order
- A WITH's WHERE reads the variables before the WITH
- A comprehension's bound target is that node; a union node keeps its types
- A list of graph elements and literals is a list of several types
- one-hop pattern comprehensions with unnamed ends, a named relationship or several types
- Ordering comparison of two lists is element by element
- TCK side effects as observed; Bolt session reads keep graph identities
- One command-call runner; a standalone YIELD of a VOID command is refused
- A node only a session holds carries no _id
- SET of maps and session nodes answered with every label
- Nodes a returned map holds get their own Bolt ids
- CALL as openCypher reads it; a Bolt read of no rows names its columns
- MERGE writes ON CREATE / ON MATCH properties of the session's objects
- openCypher value semantics for the TCK expression features
- SKIP/LIMIT expressions, keyword variables, carried unlabelled nodes
- A conversion of a kind it does not take is a TypeError
- keys() and n[key] of a session relationship read with any ends
- A projection is read by what it keeps; a shadowed alias is its new value
- A node a WITH carries is read on as that WITH's node
- Maps a WITH carries; a WITH ordered by nothing
- Lists of union elements; variables a WITH drops; sub-microsecond orderings named
- collect() is the elements, count() counts rows
- A date moves by a duration's whole days of time; a session time keeps its accessors
- A session node's _id is left out of the answer, not its reads
- Session DELETE of any target, REMOVE keys, CREATE {} and graph functions
- A read after a write finds unlabeled session nodes among the session's; DeletedEntityAccess
- A session hop's ends are the session's nodes and the model labels its relationships end at
- Session reads the TCK found wanting: types told apart by case, r:T, deleted type(r), WITH *, map expressions

#### data

- Reading over GraphQL and SQL needs no query_development

#### data-contracts

- The meta goldens, the editor's service levels in form fields, the page's mocks
- A contract's column and type stay on one line in its card

#### data-products

- A product's quality claims on its detail panel, from the meta domain
- The claim field's hint on its FormField within 90 characters, the claims' SQL name built apart, the read view's exemption for the claim label
- The panel's query text has a bounded height, so the sections around it pack
- One Inputs section, and Related lists the directly related tables only
- Edge lists keyed by the edge's id; a source input is named by its address
- Every reference the panel shows is the model's name; cards hold their content; related detail clamps
- Cards keep their content and remember their state; the product graph has the Ontology View's controls
- The Knowledge graph card is compact again, the full explorer in its expanded view; the product's lineage DAG is back across the panel's foot
- Input Ports are one row per upstream table, its columns behind an expand; the lineage DAG names tables as the catalog does, heads its lanes in words and opens legible; no Queries card
- A lineage relation is named by the catalog when it is a registered table, by its relation when it is not; the knowledge graph's outside tables too
- Each Related Tables entry is held to three lines; the Knowledge graph card is a glance with no controls
- The knowledge graph card is drawn from the panel's own meta read
- The panel reads relationships, source types and DQ rules from meta
- A product's lineage is its own endpoint, read by any reader of it
- A product's data quality is its expectations, promises, related and unattached checks
- The data quality section is three rows, Expectations, Promises and Related
- A check's latest run sits beside what it scans, so neither is clipped
- The owner sees the product's own side; any other reader its promises
- Edit follows the right to edit a product, not the owner's view
- A product's lineage names its consumers, one hop downstream
- The owner sees who reads the product, one hop downstream
- data_product_owned_rw edits the products whose owner role the caller holds
- Each output port declares its own versioned ODCS contract; the product's prose SLA moves into it
- ODPS document complete; created_at shown read-only
- Contracts panel as ODCS section rows; derived ODCS 3.1 elements in the exported contract
- Read contracts.json only for a product with a contract
- Contract summaries use i18n plurals; schema properties open to every element
- Contract Quality card spans two grid columns at 3+
- Contract cards flow in columns; Promises is a full-width panel of separate items
- The promises table builds its results name through the shared helper
- A contract's sections are peer cards and its Promises count is its rows
- A contract has no consumers and its Columns runs full width
- How to use replaces a contract's Servers section

#### database

- The LISTEN thread's wake pipe is closed only once the thread has ended

#### demo

- groupexposure's terms step opens the ontology page
- Publish groupexposure, its card from its real answer
- The sandbox tier serves groupexposure, now published
- An open during a template's preparation waits for it, never builds it again
- Insurance and weblogs vocabularies grounded by narrowing and synonym edges
- Raise DEMO_FORMAT to 3 and requires_provisa to a496 for demos using role parents or code inputs
- Refuse a bundle in a newer demo format than this Provisa reads
- Provisioning close step reads true inside its window too

#### demo warm-up

- Each tour statement is sent with the time travel the steps before it set

#### demo-bundles

- A seeding run that times out names each template replica's build state
- A regions demo is set up and seeded on one set of region stores
- A regions demo's bundle carries its bitemporal views' setup history
- A regions demo's seeding nodes run together, each on its region's address
- A seeding run that cannot seed its template ends the build at once, by name
- A seeding run builds each view it keeps that nothing else builds
- A regions demo's setup history is found in its region stores, not its config
- A region's views are seeded after its replicas land; a regions sandbox runs in its region's store

#### demo-stores

- A taken-down version's ES marks are deleted; a missing index is restored

#### demo-templates

- A node without a ready template's folder prepares it again
- The version a template was built from is the control plane's, never a node's file
- A regions tier records its finished template, so an open does not replace it
- One step writes every carried setting a demo declares to its template

#### demos

- Publish the data room demo on the sandbox tier
- first-launch's sandbox tier offers the data room demo too
- Publish the reproduce demo on the sandbox tier
- Publish the opioids demo: its card, the sandbox tier's bundles, the first launch and the live demos page
- Publish the pharma demo: its card, the sandbox tier's bundles, the first launch and the live demos page
- A scaffolded demo's init script is executable; the walk's unpublished example is perf
- groupexposure, a bank's loan book rolled up through Wikidata by LEI
- groupexposure's borrowers are fictional, their owners real
- Publish the retail demo on the regions sandbox tier
- A seeding run that never finished shows its node's log, the tables it re-created and its embedded store file
- A seeding node's whole log is printed into the build's output once it stops
- The regions sandbox tier runs a node per visitor region and serves banking
- A published demo in regions must be one the regions tier serves
- The regions check reads each demo of name=region entries
- "Give an agent your data" named demo on the MCP explorer
- The profiling demo's card is its run's terrain
- A bundle started locally loads the profile runs it carries
- The visitor walk sends agentdata's Connect step, so its bundle can be published
- A live demo comes up from cold with a true wait and no failure on the way
- A source save rebuilds the schemas once, and slow steps are named
- Shared connector servers, a consumer group per listener, public limits
- per-schema bootstrap lock, one commit per seeded table, no template runtime without stores

#### deploy

- The deploy package ships the vendored buenavista with provisa

#### deploy-cloud

- The regions sandbox tier gets the deployed tree and its own config
- Drop each org schema in its own transaction so the reset never runs out of locks
- The sandbox reset drops sandbox schemas in the databases each store holds

#### deps

- Black 26.10.1, graphql-core 3.2.13, setuptools 84.2.1, virtualenv 21.14.13 past their CVEs
- Filelock 4.2.4 and opentelemetry 1.45.1 past their CVEs
- msgpack, dnspython, pymongo and oauthlib past their CVEs
- Pypdf 6.21.4 and pyasn1 0.6.5 past their CVEs

#### discovery

- Registration records the keys the source declares
- FK tracking raises all but a starting server; tests recorded
- A catalog read cancelled while the source prepares its catalog is retried, not left unindexed
- No adapter read is sent while its catalog is being prepared; answered STARTING at once
- A PostgreSQL source's keys are read from pg_catalog by the table's name

#### docker

- The image trusts Microsoft's 2025 signing key, which signs its Debian 13 repository

#### docs

- Fix gen_docs_index.py to rewrite docs/ fragment links
- Conformance overview as overview.md (docs/*/index.md is gitignored), unblocking the site deploy

#### dq

- A checker table's latest run, in the meta domain
- A preflight calls Provisa's services in-process, dq among them; a view may hold on failing checks
- Name tables as the model does, in what dq reads and answers
- A read governance refuses is a 403 naming why
- A checker the role does not reach is left out, not read
- A table with no contract stores dq_rules as SQL NULL
- Each checker run logs its checker, its time and how it ended
- A checker source's connection is what its steward entered; the model never resolves it (#276)

#### dq,types

- A checker's empty password is stored empty; Exasol's character-set spellings are text (#276)

#### dq-claims

- The merged panel, its fixtures and the corpus agree with main

#### duckdb

- A statement's null order is a sort key, never NULLS FIRST/LAST (#294,)
- What the server store's own connection writes is readable through the engine's attach
- PostgreSQL's json_build_object and jsonb_build_object run on DuckDB as json_object
- A division inside another's divisor divides and is guarded too
- A table landed in a server store is seen through the engine attach

#### embedded-pg

- A sign-extended segment key matches the key the system lists
- A segment key with its top bit set is read as the system lists it
- A segment key with its top bit set is found, and so released

#### engine

- A statement the engine answers answers as PostgreSQL does -- division by zero, infinity, a function aliased in FROM
- A function named in pg_catalog is that function
- A UUID read beside a date is the uuid.UUID it is

#### ephemeral

- A session's ephemeral graph store, typed and widening
- The governing rule and label resolution for a CREATE
- An ephemeral CREATE makes its nodes and relationships in the session
- The read overlay, and proof the governed path is unchanged
- A node naming two model tables is the session's, carrying both
- A match of any node reads each node once
- A mixed CREATE splits across the governed and session paths
- Bolt holds a connection's ephemeral graph; SET and REMOVE labels
- A CREATE and a label SET/REMOVE are read from the graph IR
- A session's graph is written in place, its tables indexed on their keys
- MERGE is MATCH, then CREATE under the same rules
- An unlabeled node is every label's, session relationships with an unlabeled end read; several CREATE clauses are one
- store.key_of is public, so a restore indexes a table on its key
- DELETE and DETACH DELETE over the session's graph
- A session relation is one CTE, an instance's own conditions inside it
- A label's resolution lives in the session's lookup tables
- A session graph is indexed where it is looked up, and counted
- A session table not created yet reads as an empty table
- A session write followed by reads is one statement; session property REMOVE and indexes

#### errors

- An engine's error is answered in the model's names
- Every transport answers an engine's error in the model's names
- An error is named only by the org its request bound
- A client's error is named from the model-wide context, not every role's
- A JSON error body stays JSON when its names are the model's

#### events

- A second landing before the rewire runs keeps the first landing's views

#### explore

- A restored result comes back only beside the exact query that produced it

#### explorer

- The Cypher pane prints the read's graph IR in its three projections
- A read's nodes and relationships are its graph pattern; a graph view opens as one

#### export

- Each catalog is published as a role; the workbook is its caller's
- A role's publish keeps every domain the role reaches
- Governance tags name the standard roles too
- The tag roster is every role that reaches a domain

#### fabric

- Wait until Fabric serves a resumed capacity; suspend only from Active
- A resumed capacity's warehouse is waited for by its own answer

#### fakes

- The pg engine's fake functions import with no sqlglot

#### federation

- The DuckDB Snowflake attach creates the secret it names; the Kaggle and warehouse e2e clean up as their own
- The DuckDB snowflake extension is loaded with the ADBC driver Provisa ships
- Apollo subgraph served as the org's declared role
- The subgraph SDL publishes no operation directive
- A store table's time with its offset keeps the offset through the engine's copy
- Unity Catalog 429 is waited out for every REST call
- Send a source hint to Trino only if it is a session property
- The pg engine's ClickHouse attach uses the source's declared port
- Only the @provisa vocabulary reaches an engine session
- Load the crypto extension through the duckdb owner

#### flight

- A worker's Flight servers are held by wait(), never serve()
- Each relayed send is one bounded non-blocking call into room it already has
- A Flight RPC's unexpected failure is logged with its traceback
- Flight SQL statement query and SqlInfo on the Flight endpoint
- Flight SQL prepared statements, bound parameters through DoPut, statement schemas
- Flight SQL catalogs, database schemas, tables, table types and keys, as the role is served
- Flight SQL statement and prepared statement updates through the governed pipeline
- Flight SQL session options: the current catalog and schema, as pgwire answers them
- Flight SQL transaction actions, acknowledged and holding nothing
- Flight SQL sessions: SetSessionOptions, CloseSession, the session's current schema
- Flight SQL bulk ingest into the model's tables, through the governed pipeline
- Flight SQL temporary ingest into the session's own temporary table
- An ingest writes timestamps as their instants, and a missing table does not exist
- A lazy stream is pulled in the caller's Flight session
- A column transform plan streams from Flight's engine route too
- A Flight SQL prepared statement answers its parameter schema
- Flight SQL lists each column's nullability as the model records it
- An ingest writes the model's table by its schema

#### front door

- The waking page's streams are binary, drawn from one glyph sprite

#### glossary

- A class term grounds whole tables and views
- No requirement id inside the class-term view's SQL
- A table grounds its class term, in the model and the admission rule
- A term's list row and detail count the tables it grounds
- A term is a Class or a Property, never both
- Abstract is derived from grounding, the flag retired
- Tables propose their Class; keys are the Class's
- A proposal is a stored sync grounding on an uncurated term, not a name
- RELATED_TO is the last resort; resolving shapes offered
- Choosing RELATED_TO opens the alternatives
- Find terms in a document, with a review queue
- Ontology drift from the model history

#### governance

- A role's row limit bounds every list a read nests
- Cypher's collect() and COLLECT { } lists are bounded by the row limit too
- One governance context per role and model version; catalog views out of the landing list
- Every caller reads the one role governance context
- The kept context is read-only; the scan finds any naming of its builder

#### gql

- A table with no column to identify its rows by is refused, not given "id"
- A WHERE's ISO date-time string compares as a TIMESTAMP again
- A variable-length path keeps its lower bound (#283)
- The graph depth limit is an operator setting, and a result cut there says so
- Path expressions, path modes and label expressions in the graph IR
- RDF terms, typed literals, variable predicates and CONSTRUCT in the graph IR
- A SPARQL term and the depth limit's cut flag pass through the graph rewrite
- A path expression's step relation holds a node's whole key
- A relationship to a node the statement already holds is a condition, not a second join (#303)
- A node or relationship variable is null by its own row, not a column of its name (#304)
- Two node or relationship variables are compared by identity, not by table alias (#305)
- A later MATCH that starts at a node not yet held joins that node's table (#306)
- A stored edge keeps its direction; a read of every relationship types its edges
- Two anonymous nodes of one label are two nodes
- find_paths keys the relationships a path has used by mapping, not type name

#### gql-ir

- Graph writes are clauses of the graph IR

#### grants

- An empty grant is no role on every list; a registration grants its registrant and Viewer
- Listed names, the registration grant on new tables, and every list naming its roles
- Command fields and Flight metrics read the one assignment rule; an empty list names no role
- A command's response column with no grant is the command's own; tests name their roles
- batch-2b integration fallout of empty grant = no role
- A role served no tables is not refused

#### graph

- A label the engine could not count is said, with why; the total is null then
- A refused graph-counts request is shown in the sidebar, not stored as counts
- A refused graph-schema request is shown in the sidebar, not read as an empty schema
- A parameterized table is uncounted in /data/graph-counts, not a 500
- A result frame's query shows Copy and Delete on hover
- An Overview pill picks out its label's nodes, or its type's edges, in its frame
- GraphFrame no longer imports CopySymbolButton, which both its uses moved into FrameParts
- A node's properties are every column under its own name, id included; an OPTIONAL MATCH that matched nothing is null
- A frame of rows counts its rows, never "0 nodes · 0 rels"
- An expansion names only the relationship types the server registers for the role (#307, #308)
- The mouse wheel over any graph zooms it and never scrolls the page
- A label dropped on a frame expands from every variable the query binds
- A comparison of two kinds is one IR operation whose language states it
- A LIMIT needs no full union; graph.union_limit defaults to 256
- A registry entry with no columns says nothing of its key
- Paths skip parameterized tables; a join declared twice is one edge
- ?s ?p ?o stays refused; recursive walks tested where the join guard admits them

#### graph-session

- A cleared session never repeats a plan-cache key

#### graph3d

- One neighbourhood, two hops; a product's counted from its member tables
- Each legend glyph is the shape its nodes are drawn with -- a data product a hexagon
- A summary select's closed text stays on one line, ending in an ellipsis
- The product panel is the Graph panel, with All, Ontology and Products presets and no Lineage preset
- A product's graph draws its lineage from the product lineage endpoint
- A product's graph draws its column lineage from the product lineage endpoint
- The 2D view is a lane diagram
- Every lane node informs and links; 2D shows only 2D controls
- Lane view fixture and fallback use term status, not live
- Lane nodes without a status carry no status attribute

#### graphql

- A nested field's where, order_by, offset and distinct_on hold at every depth
- A nested field is built as one JSON value; a list with no rows is []
- A nested field read through its own join is answered under its alias
- Each nested column of a query's SQL is named by its response path
- GraphQL front end of the graph IR and the Cypher printer
- Aggregate roots lowered to the graph IR; nodes keep a column's alias
- GraphQL over HTTP recommendations on /data/graphql
- A column typed character varying is a String
- Prefix the ontology and ops schemas' SDL names on_ and op_

#### graphql-front

- The fields projection names each flat property itself; tests follow the one naming rule; LangChain reads deptId

#### graphql-http

- GET forwards no time-travel headers, and the test's state has no config file

#### graphql-remote

- A remote table is replicated row by row where its schema fetches rows by keys

#### graphs

- Each graph's detail panel links its item and its connections to their own pages

#### groupexposure

- Owners reach their group by a declared relationship, and Tier 1 is read as a value, not cross-joined

#### grpc

- An aggregate over no rows arrives unset, not as zero
- A row read lowers to GraphQL, and a where compares text as its column's type
- A row read honours the offset on the servicer and the proxy

#### guard

- Branches reading the same instances are one alternative

#### helm

- The chart's analyst role and row rule say what they are for

#### i18n

- Record English sources for translated graph3d, kaggle, serverErrors, sourceDetailPanel and tour keys
- re-record English sources for graph3d and banking tour keys
- The contracts list's strings in every locale

#### import

- A Hasura v2 source keeps its pool's minimum connections

#### install

- banking's regions node, run as its visitor region warehouse
- The regions tier lists banking

#### integrity

- Declare the term-finding foreign keys; a LINK standing for SET NULL

#### introspect

- Redshift lists its tables from pg_catalog; a Synapse pool offers its views

#### json

- The JSON family of catalog functions on DuckDB
- jsonb_concat of an empty value, a NULL key of jsonb_exists_all
- A call is rewritten once, whatever its nesting

#### kafka

- A landing's offsets name the topic's partitions from the metadata fetched for them

#### landing

- A failed landing or an unparsable rewrite fails the read
- Whether a table is landed is read from its store's catalog

#### leak-probe

- Live threads by name, so a rise in threads names its pool
- Thread stacks on request, and a named background thread keeps its name

#### lineage

- Every lineage read is cut to the caller's read rights
- Column lineage is answered only by the lineage reads that cut it
- A native box without its source's details is named by the source and the names it gives the object

#### live teardown

- An external link reuses only a parent location; UC listings wait out 429; Dataplex terms approved

#### llm

- Raise on None message content; give reasoning model enough max_tokens in LLM eval

#### locks

- A CrossLoopLock is never held for a waiter that cannot take it

#### masks

- Common regex masks beside a regex entry, and the server's universal-dialect verdict as it is typed
- A refusal reads under both regex fields; the guards list the regex fields' menu and its not-a-form row

#### materialization

- A nested statement drops none of the outer statement's scratch tables

#### mcp

- A loopback call's statements are audited, as the anonymous user's
- A loopback call naming a derived role acts as its meta-role and binds its attribute
- A local call naming a role set acts as its meta-role, derived roles bound
- Cypher runs in the caller's graph session; clear_graph_session
- Hold the catalog search index per org and scope its roles to the org

#### merge

- Restore main's pipeline lost in the 449e8d99a merge

#### meta

- Product inputs, related tables, derivations and checker states
- A glossary term reaches its edges out and in, and an edge its two terms; an empty _or holds for no row, an empty _and for every row
- A registered table reaches its sensitive columns (sensitiveColumns)
- A column, not its table, reaches its sensitivity (table_columns -> sensitive_coverage by column_key)
- Glossary refs and domain links are junctions; a table's class term is registered_tables.class_term_id
- The semantic-address resolver is the meta domain's resolve
- Register governed metrics as meta.metric_definitions
- A promoted primary key is NOT NULL, meta golden carries the catalog views

#### metadata export

- Provisa assigns its terms to data as each catalog's automated assignment
- Each term's ontology role on every glossary target
- The role property is declared on glossaryTerm; a role not exported fails the publish
- The glossary on Purview's Unified Catalog, Dataplex and DataZone
- A Dataplex definition link waits, bounded, for its table's entry

#### metadata-export

- Views seat in the derived layer's container; OpenMetadata reads the contract team as members; an escaped refusal fails its target by name
- OpenMetadata gets a contract's latency in its own units; the Purview e2e reads its product back by the adapter's id
- OpenMetadata searches its own Elasticsearch 9; Atlas assignment errors carry Atlas's body
- Atlas assignments are ACTIVE; Dataplex term entries by project number; OpenMetadata members through its bulk asset calls
- Dataplex links a term once its catalog entry appears
- A failed pre-write read refuses that asset; every adapter keeps what a steward owns
- Atlan is shown as "Atlan (beta)", from one flag on its adapter
- DataHub owners name their source in OwnershipSource; Atlas finds Provisa's unbound terms
- A Unified Catalog data asset is created with its name and type
- A Unified Catalog data product has a type, a data asset names its Data Map source
- Unified Catalog terms and products go by the ids the service gives them
- Atlas, OpenMetadata and DataHub e2e publish what the real services accept
- OpenMetadata views and contract SLAs import; harness audience is the org's roles
- OpenMetadata data product members through its asset calls; the ODCS read-back asserts what 2.0.5 keeps
- A Unified Catalog data product relates each data asset by the flat relationship body; the e2e expects the status the service stores
- Purview counts its Unified Catalog terms apart from its Data Map terms
- Purview tells its term relationships from a steward's by the record of what it wrote
- A mask tag names only the roles the column is served to
- Name gRPC, JSON:API, OpenAPI and SPARQL as contract servers

#### model

- No table label may equal a domain label

#### mongodb

- The driver reader reads each column at its document path

#### mutations

- An update's or delete's where takes every operator a read's does; a ServiceNow API document is fetched as the instance serves it

#### mv

- A view never answers its own build
- A deleted view leaves no build; one unresolvable view never fails the org's wiring
- A view's build is pruned by the view it was built from, never by its id
- A first build creates its store table keyed as the reconcile keys it
- A materialized view is indexed as a replica is

#### mysql

- A TIMESTAMP is read as its instant in UTC, with its zone

#### naming

- No domain's computed alias is another's; ontology and ops are named apart

#### nl

- non-strict NL is the guard bypass's, and no panel shows a query with an error
- A V002 refusal names the condition as written, and a refused NL query is retried with the registered path between its tables
- non-strict NL's Cypher is refined against the role's label map

#### ontology

- The Ontology View reads one root, its terms with the edges leaving them
- A relationship can say the rows it joins are the same entity
- Mark a relationship same entity in its editor; the gap on the term and the Ontology view
- Data on keeps the graph's spread and the camera frames it all
- Taxonomy draws a tree, its columns under their terms
- The Ontology View's choices as dropdowns; Loose–Tight; Set Defaults; one toolbar order, guarded
- A term is read, or edited as one form: Edit, then Save or Cancel; Claim columns
- No Abstract in the UI: a term is a Concept, a Class or a Property
- A term and the list are read again together; the glossary spec waits a round-trip's time
- A key column follows from its table's class; a property claims attribute columns
- The Ontology View reads its search on the server, two hops deep, within a budget
- The searched view's edge filter compiles in a nested where; the spec reads the view's own query
- One To review bucket in place of Gaps, its findings in the term's panel
- The page reopens as it was left -- its view, search and To review
- A term in a domain drawn is connected, whatever other layers are on
- Step 1 -- the glossary's definitions are the ontology schema's
- Step 3 -- SPARQL serves the ontology schema as RDFS/OWL/SKOS
- -- SPARQL joins the ontology's axioms to instance data
- Each Class term is a table of the ontology schema
- A Class table never takes a model table's bare label
- A Class table is read only where the ontology schema is named
- A bare name a Class shares with a table names the table
- Refuse a Class that takes a definition table's GraphQL name
- No requirement id in the terms view's SQL
- A catalog description names no requirement

#### ontology-view

- The owner-tables layer reads each column's table and the relationships declared from it

#### opioids

- The tour's answers put the counties with a rate first, and show the ratio

#### ops

- Ontology quality standard report

#### orgs

- Serialize registry-view rebuild with org schema drops

#### otel

- Define the native traces view without opening a batch
- The audit writer's own work exports no trace
- A request scope ends with its request span
- A read of the native traces never opens a batch compaction removed

#### packaging

- First launch offers groupexposure, as the sandbox tier's list does

#### perf

- Starting the backends' host agent leaves the ssh session free
- The server's serve stops on SIGINT; a stop that does not end says why
- The checkpoint copy runs in one process; gsutil -m hangs on macOS
- GraphQL audit rows reuse their governance; bench gRPC callers own their connections; the agent's backlog holds the RTT probe

#### pgwire

- A read of ops/meta tables keeps its bound values (#279)
- trust-mode auth reads the deployment org's derived roles
- PostgreSQL wire conformance -- arrays, error fields, extended errors, cancel, transaction status, exact numerics
- COPY on temporary tables, more temporary-table types, cancel without a torn message, length of a bytea on DuckDB, RAISE NOTICE
- A passthrough statement deallocated behind it is prepared again; length() of a list on DuckDB
- A catalog column and a catalog function answer as the type PostgreSQL 17 declares
- A catalog column is stored as the type PostgreSQL 17 declares
- A regproc or regtype catalog column is its name as text and its oid as binary
- oid[], oidvector and int2vector catalog columns are written and sent as PostgreSQL does
- An int2vector or oidvector catalog column is subscripted from 0, as in PostgreSQL
- pgjdbc's getIndexInfo lists an index's columns
- aclitem[], "char"[], inet and pg_lsn catalog columns are sent as PostgreSQL does
- The catalog relations psql, pgAdmin and DBeaver browse with, with PostgreSQL 17's columns
- The statistics relations pgAdmin and DBeaver read, empty, with PostgreSQL 17's columns
- The text search, extension, large object and parameter ACL catalogs, with PostgreSQL 17's columns
- Every remaining PostgreSQL 17 catalog relation, with its columns
- A command on a subtyped model answers its command, not a read's shape
- A catalog function a client calls is answered on its own
- The server functions act on pgwire's own connections
- A server function's pid is evaluated on a capped DuckDB, through its owner
- The catalog functions clients call that had no answer
- record-returning statistics functions and pg_sleep answer as PostgreSQL types them
- pg_sleep opens DuckDB through the capped factory
- Answer has_table_privilege and pg_get_expr from governed grants
- A discovery read is never sent behind another of ours; it is STARTING at once
- Send numeric(p,s) typmods and keep varchar/char native types
- An oid column no longer breaks the catalog
- Serve every catalog relation with PostgreSQL 17's shape
- Catalog functions answer PostgreSQL's type and semantics
- Serve the client-called server functions as PostgreSQL answers them
- Catalog gaps - regclass vs name, typelem, key action codes, masked rolpassword, pg_stat_activity session
- Serve pg_catalog function families as PostgreSQL answers them
- Serve the remaining pg_catalog families as PostgreSQL answers them
- Evaluate only constant arguments outside governance; test every signature
- Answer the server functions as PostgreSQL 17.11 answered them
- Tand is never minus zero; to_regclass gives a catalog relation PostgreSQL's oid
- Serve money through the IR as PostgreSQL answers it
- Serve the xml type, its syntax, xpath, xmltable and the governed SQL/XML mapping
- float8 text as float8out, literals hold no placeholders, xids start at 3
- A mapped document is xml on a PostgreSQL target
- Metadata lives in meta, its functions in the compiler
- The catalog views are listed to no person
- pg_catalog and information_schema as views in meta
- No catalog view in a subscription or a proto message
- Placeholders with no space between them parse
- A catalog route is not kept for its shape; types the wire has no form for
- List a json column as json in the metadata type forms
- Column privileges are the catalog's, xml is the compiler's; a catalog view refused off the admin terminal
- Only named metadata reads the control plane; a statement with no table is the engines
- Held types after functions; provisa_raise does not stop a pg engine; query errors in every locale
- Every client statement on the admin terminal runs as the client role
- A ClickHouse time is a time on the wire

#### pgwire, flight

- A column transform plan streams to the caller

#### pgwire,flight

- Every catalog a client sees is the served database

#### pipeline

- A statement waits only for the servers its engine reads through
- A statement that reads no source is the engine's; the default-source fallback is gone
- A compiled read of a session temporary table goes to the engine
- A compiled plan is kept per temporary-table session

#### polly

- Every Explore page and the ERD, ontology, products read and set by Polly

#### profiler

- A window whose MAD is 0 has no spread to measure a distance in
- Columns classified from their sampled values; a steward accepts or rejects each
- The classification statement's read is recorded as classification_attempts
- No requirement id in the classification_attempts column's description
- A run read as "Role: All" is read as the selected set

#### query

- The GraphQL page's Semantic SQL panel opens its SQL on the SQL page (→)

#### ranges

- Ranges and multiranges on every federation engine
- Multiranges from columns are SQL for each dialect; ranges land on DuckDB
- Forms corrected on real Trino, ClickHouse, MariaDB and SQL Server

#### rebuild

- A role surface is built against the runtime that registered it

#### redis

- A failed connect gives its pool slot back once (#284)

#### reference-library

- Read PDF and Word documents
- Lay the document domains out with the shared form layout
- Declare documents, their domains and passages in the model-store inventory
- re-embed documents of an earlier model from stored passages

#### regions tier

- It names its demos with the sandbox tier's domain prefix

#### relationship-names

- Names a change of naming convention respells are written in a model change

#### replica

- A replica's name is lower case, so Trino reaches it
- A floored MongoDB source's replica is built over its driver

#### replicas

- A table declared again while its replica is dropped is built again
- A replica's build lock is its region's, so each region builds its own copy
- A held build and a waiting template say why
- A reconcile keeps a landed replica whose key is not built yet
- A replica re-created empty is recorded unbuilt and built again
- A DuckDB engine's replicas are identified by the store they are written into
- The landing reconcile leaves a row-level table's row cache alone
- A build claim's locks are free once its close returns
- A row-level replica's first read and first fetch need no schema made before
- The pg engine's store is its own database; row landing runs in sets

#### replication

- Log every replica build's start and end at WARNING

#### report

- The model workbook's Ontology, Data Products and Data Profiling sheets, naming only what the caller is served
- The model workbook's Data Quality sheet, and a product's inputs as its panel finds them
- The model workbook's Data Contracts sheet and each term's axioms

#### residency

- A read waiting on a build of a table with cache_ttl 0 is answered by its landing

#### rights

- A column is read by the roles its grant names; scopes are domain, listed and public
- A right is exercised in the domains of the roles that carry it, for relationships too
- A listed role reads meta and ontology as a "*" role does
- System domains are capabilities, flattened into domain_access

#### roles

- CI fixes for the standard roles
- The sandbox manages no environment; integration suites follow the standard roles

#### routing

- Sources share a direct connection only under the same login
- A statement is landed unless it passes every gate
- The source contract decides trusted_to_answer; Qdrant keeps its exact reads
- A route hint written as a SQL or Cypher comment is applied on every SQL and Cypher transport

#### row-level

- A filter's record is created in its schema when the schema is not there yet
- The key pushdown probe keeps a statement's own LEFT JOIN single

#### row-materialize

- A source type declares whether it fetches rows by keys
- A keyed fetch that lands no row says so in the server log; the flight healthcheck reads each answer until it is fully loaded
- A join-reached row-level replica exists before the key-pushdown probe reads it

#### sandbox

- The sandbox tier merges the traces it lands
- A region template's store is pinned once its model is loaded
- The disk cannot fill and a source error names no address

#### sandboxes

- A demo's visitor carries the attributes its demo.yaml declares

#### scheduler

- A closing holder releases its lock before its session ends

#### schema

- An existing relationships table gains same_entity at startup
- A derived view's columns are the ones it is registered with, not an engine's information_schema
- table_columns.subtype in schema.sql, as schema_org has it
- A per-domain schema offers only the asked domains' root fields; meta filters like any domain

#### scripts

- The startup banner lists the SPARQL endpoint

#### security

- Standard roles composed by union over several parents
- Owned environment management, dq_read for profile reads, tour standard roles
- A role's panel shows its capabilities with the role each comes from
- A capability comes from every branch it enters in; the role lineage reads at body size
- column_served is the only column-visibility rule
- The read_restricted capability is removed
- A role's Data access tab and a table's Access section
- A role's LLM budget: a per-call cap and rolling windows counted in the control plane
- An LLM service call's output is held to its role's allowance, never withheld
- A row rule has a right, and U and D rules hold data and model writes
- A row rule carries a set of rights
- The Owner field gives RW on data products with generated row rules
- A role's refusal names no requirement; tests follow the read signature and the capability refusal

#### server

- The health probe answers fast and says busy; a rebuild compiles with no connection held
- A request still waiting for a thread says what holds them all
- On a timer, what every request awaits and where every thread is

#### servicenow

- Offer only import sets the instance can read; the e2e grants its writes
- A companion's operations are offered once it is saved; the e2e writes name published columns

#### settings

- Every catalog setting is named and explained, in every locale
- Network and TLS opens General and HTTP at first
- Drop the settings text no catalog setting reads

#### site

- Every page's navigation has the home page's "How it works"
- Hero shows one hook pair even with a stale cached stylesheet
- Six problem cards in two rows of three; one-model copy says keep your tools in sync, or use Provisa alone
- Download section: one-line licence pointer; sandbox sentence without the stale hosted-service plan
- Starburst comparison reflects Gravity, data products, MCP; contrasts SQL-analytics centre with one model across tools
- Comparison sources are the verified ones; drop an unverified Denodo claim
- Provisa defines federation; the engine you choose runs it
- Shorter nav labels (Works, Demos) to fit the navbar
- Crawler copy states per-format table detection (confirmed by the maintainer)
- One Download in the navbar (the button)
- Catalogs page states what Collibra Protect and Atlan actually push, with sources
- Compare hub engines row: partial reach, varying governance, data gravity, cloud lock; adds Fabric
- Engines row: pros and cons, use the best one for each job and switch when wrong
- Space between consecutive section paragraphs
- Four language panels across, narrower padding and gap
- Every page carries the home page's footer
- The How it works page's own nav says How too
- Landing pages carry the home nav label and footer
- Consecutive spotlight paragraphs are spaced apart

#### sources

- A source save is one createSource/updateSource carrying every setting
- A deleted source's catalog walk is stopped before its catalog goes
- A deleted source's server is stopped and none outlives its deletion

#### sparql

- Type a table's columns by its bindings' XSD datatypes
- Push a statement's conditions and LIMIT into a SPARQL table's query
- A source's HermiT reasoner serves inferred classes and properties as tables
- Every call to a SPARQL endpoint names Provisa in its User-Agent
- A source's tables are asked for JSON results, and an answer that is not JSON says what it is
- The SPARQL front end, rdflib's algebra lowered to the graph IR
- The SPARQL 1.1 Protocol endpoint, GET and POST /data/sparql
- GROUP BY, HAVING and aggregates
- Results serialize to a buffer, so the writer returns bytes; requirements.md regenerated
- Every SPARQL refusal is the app's error body with its own code
- GET /data/sparql/vocabulary, the role's vocabulary as IRIs
- A negated set of forward and inverse edges, !(a|^b)
- REGEX flags, and REGEX finds its pattern anywhere in the text
- GROUP BY an expression
- Scalar functions -- string, numeric, date parts, NOW and xsd casts
- A group's FILTER and a BIND that reads an OPTIONAL's variable are read after the OPTIONALs (#301)
- An OPTIONAL binds its variables only where it matches as a whole (#302)
- An OPTIONAL nested in an OPTIONAL is lowered, never dropped
- The response-cache opt-in and provisa_stats on /data/sparql; the bench profiles and caches SPARQL
- The SPARQL tab under Explore -- the graph visualizer with SPARQL's vocabulary
- Open as query exports a GraphQL read as SPARQL, exact or refused
- A read with no SPARQL form is answered with why, never a failed compile
- A local install sets server.public_url; the refusal names where and what
- The SPARQL tab exports RDF and SPARQL results, not Neo4j
- Integer and decimal division by zero is an expression error
- A term-bound column is published under the term's property IRI
- The open pattern answers what a role can name, with no self-join
- Selecting a node lists its properties; classes grouped by prefix
- A variable predicate reads as its parts in every position

#### sparql-tab

- The vocabulary is read as main's endpoint answers it, with superclasses; a CONSTRUCT's edges are drawn
- One vocabulary pill per IRI; the e2e CONSTRUCT gives its subject a class
- A SPARQL frame reads as SPARQL and offers no auto-impute

#### sql

- A batch on /sql answers one result per statement, each under its own tab
- A result's columns are keyed by position, so two of one name each keep their value

#### sql-canvas

- Select every column at once; joins built from what SQL allows

#### store

- A session's temporary tables are dropped through the embedded store's broker

#### subscriptions

- A subscription keeps delivering

#### tables

- Registering a checker table asks why the check exists, its quality claim
- A snapshot calendar's version is named once in the picker; its create dialog's close gets the test's budget

#### tags

- Pii on a Property term covers its columns; a move confirms the tags it takes
- A move asks to confirm only a tag the column stops carrying
- Pii terms in environment trees, the REQ, and the rest of the tests
- No requirement id in view SQL; a ref move reports its tag changes

#### term-finding

- A document scan always finishes or stops saying why
- schema.sql carries the scan progress columns
- One dense batch no longer fails a scan

#### time-travel

- Time travel as arguments of the relation
- One versions read, on the governed statement, at each reference's time
- A bound time keeps the relation's name as written; the banking test reads by arguments

#### tour

- A profile graph step stops at once when the table has no run
- A relationship step on the open page searches its own alias
- Demo tours run what they explain and cancel what they show

#### tour,e2e

- The Deep Dives menu reads the cached catalog; two core-lane specs stop paying cold loads they do not test

#### traces

- One process compacts a trace folder at a time, an input at a time, and every test server lands its own

#### transpile

- An instant literal reaches the MySQL family as its UTC wall time
- Snowflake, MySQL and ClickHouse write a null-on-failure cast too; every route transpiles

#### transpiler

- A JSON value read whole and a filtered list survive the semantic SQL's rewrites
- One rule for PostgreSQL functions; shapes, tsvector, inet and money as forms
- time(x) reads the function table on every dialect
- Crypto hashes give PostgreSQL's answer or are refused by name
- operator-named functions as one generated table
- PostgreSQL json functions as a table of forms, replayed on DuckDB, Trino and ClickHouse
- The array functions as forms, replayed on DuckDB, Trino and ClickHouse
- VARIADIC multiranges, multirange_cmp and range_union of a NULL
- The enum functions, a source's enum resolved in its catalog, gate fixes
- No function gives a wrong answer on the replayed engines
- A bound percentile fraction is the engine's to check
- A JSON aggregate's FILTER is its inner aggregate's on DuckDB
- A timestamp in JSON answers the same at any depth on DuckDB
- ts_filter's row has its own name, refusals pinned
- A list of timestamps stays a JSON array on DuckDB
- Trino's regexp_extract is NULL where it finds nothing

#### trino

- A MySQL-family catalog names no database in its URL
- A JDBC catalog sets statistics.enabled only where the connector takes it
- An instant read live through Trino is carried at UTC with its zone
- A ClickHouse source gets a Trino catalog; a JDBC source with no URL is refused by name

#### ttl

- A parameterized table keeps its rows only for a TTL of its own

#### types

- GraphQL and proto map a long-form SQL type as the Arrow catalog does
- IR subtypes recorded at registration, reported by pgwire and its catalog
- A timestamp column keeps its declared precision and is read at its unit
- One subtype per distinct PostgreSQL type
- A source type that fits no IR type registers as text
- Subtypes keep native semantics; land in their own form or not at all
- Trino's inet emulation from the functions Trino 481 has
- An inet or cidr operation on Trino is refused by name
- A time column keeps its declared precision and is read at its unit
- Register ClickHouse Nullable/LowCardinality IPv4/IPv6 as inet; document subtype mappings

#### ui

- A checker table is assigned to a product as any member is
- The Glossary toolbar is search, an Ontology view icon, + Term, one AI menu, then help
- Glossary is renamed Ontology, at /admin/ontology, in the UI, the tours, Polly and the docs
- A SPARQL source names its reasoner and OWL axioms
- The page chunk warm-up starts after the opened route's page, never ahead of it
- Every 3D graph remembers its view settings across reloads, per graph, with a reset
- The page chunk warm-up stops with the app and leaves no import in flight
- The Ontology View's Data layer shows each product's dataset columns; a Tables checkbox draws the tables of the columns drawn
- A table is a cylinder in every graph, a profile result a torus; the Tables checkbox is remembered with the graph's settings
- The legend's cylinder and ring are drawn with radius and border alone, so an exported image paints them
- Every 3D view exports an image or a recorded turn
- The export's scale, length and last formats are remembered, the last formats checked
- The Ontology View opens as its query (→): GraphQL as it runs, SQL and Cypher as it compiles, SPARQL later; its filters are in the query
- Open as query says why a focus leaves it closed
- The product graph is one query with its domain, tag, sensitivity and edge type filters in it, and opens as that query (→)
- A term grounded in tables, a table's rows as instances of a term, and each term's role
- A search focus with Tables stops at each table it reaches
- A hint held open waits for its target; a page that fails says so in place
- The graph sidebar shows the page it can, when a domain deselected shortens its lists
- The app's splash runs the front door's binary streams, from one shared renderer
- Pii on a term or a column, and one tag-loss question for every move a person makes
- A linked item's panel leaves the focus in a dialog open over the page
- Escape in a popover or menu inside a detail panel closes only it
- Every icon-only button is borderless but five drawn filled or bordered on purpose
- The splash's binary streams inline into index.html only, so the build's other HTML entries build again
- The SQL explorer's schema list filters meta and ops by the Domains menu like any domain
- The SQL canvas wires one join per relationship, so removing a join clears its line
- Ids come from crypto.getRandomValues, so pages render outside a secure context
- The GraphQL page never scrolls past GraphiQL
- A glossary term's read view draws its neighbourhood as a layered graph
- The Ontology view names a relationship by its served Cypher type, never its id
- An assembling-cube loader for long waits, on the demo-opening page
- js-yaml is declared for the typecheck
- The listed names use the naming module; tests name the roles their grants and masks are for
- A table's access column picker is a form field, its explanation the hint below it
- The lifecycle status type lives in types/, so types/admin.ts imports no component
- Every read the picker makes acts as the selected roles, "Role: All" included
- A column's subtype beside its base wherever its type is shown
- Layered layout for network graphs, Force/Layered control, lateral arcs
- A layered layout opens face-on and fitted in 3D, refitted when the layout kind changes
- SPARQL page pills by direction, domain selector and per-label colours
- SPARQL answers drawn as the Cypher view draws them
- SPARQL nodes captioned by name or IRI tail, drawn SELECT labelled by class
- SPARQL class nodes captioned by local name, compacted name kept
- A graph caption longer than its node scales down before it truncates, full name on hover
- The literals toggle is a toolbar chip, as the graph explorers' toggles are
- A graph caption stays inside its node or goes beneath it in two lines, no font scaling
- A role's LLM budget on its form, and each window's use on its page
- One caption source for the node canvas; its placement is no longer overridden per node
- The Cypher page lists the graph session's labels and types, dashed and counted, with Clear session
- A table whose source's API document could not be read says so: a mark in its row, the reason beside the endpoint
- The endpoint-error mark uses the shared Tip, not the library Tooltip
- Only the session's language catalog is loaded; English stays bundled
- Ontology term chips show a ground icon in place of the "grounded" text chip
- SPARQL vocabulary terms and concepts follow the checked domains
- Three random demo-sandbox loaders (cube, cardboard box, gift box)
- Explorer groups ontology/ops root fields by SDL prefix alone
- Escape Mermaid chart labels; show an unparsable chart in place
- Graph detail names wrap; crossing minimisation in the layered and lane layouts
- Readable 3D graph labels; the Ontology graph follows the navbar's domains
- 3D graph keeps its layout; crowded pairs are moved apart in 2D only
- Keep every Analyze operator row on screen for a deep plan
- The Ontology view draws only what a shown term reaches
- Plan diagram zooms to the pane width; tall plans scroll
- A product's contracts are a list beneath its lineage (WIP)
- Open in ERD from the Ontology table detail
- The ground symbol shows on Concept terms only
- Explorer clear-query button; SPARQL class/property pills run their own result card
- Contract version types live with the admin types, so the graph renderer build reaches no api code
- Graph labels at half the size they were drawn
- Term review queue meets form and collapsible guards
- The SPARQL explorer as an RDF person expects it
- One ERD view in place on Tables and Relationships, each with its own panel, and a focus that is a link
- A contract shows Versions and changes right after its Details
- Input Ports and Consumers cards always shown
- Show ontology drift with the quality report
- SPARQL endpoint prefixes use the shared collapsible; guard entries for in-place inputs
- The page filter dims what the ERD does not match, and is not in the link
- The explorer fork's content is part of Vite's optimizer hash, so an edit reaches the page
- Meta queries answer under the GraphQL field names
- Meta rows arrive under camelCase keys in any convention
- Graph and panel table labels use catalogTableName
- Open a live demo for every browser, signed in or not
- SPARQL page reads as Cypher: panel prefixes on Run, class prefixes, group union, plain relationship names
- Browser storage cannot crash or stop the app
- List HTTP surfaces in health, multiselect term status
- A pill dropped on a SPARQL frame edits its query
- Read the node under a dragged node before the nudge moves it
- A tour step pending stands alone, a visit opens in no environment, the nav holds one line
- Correct why a visit starts in no environment
- A full browser store gives up other control planes' entries, oldest first

#### ui-dev

- The dev server forwards a product's own reads (/data-products/…) to the backend

#### ui-server

- A regions sandbox or demo whose region no node serves is refused by name

#### warehouse lane

- No Snowflake credit cap; Databricks stop re-sent until taken; Dataplex teardown polls only operations

#### General

- A rewired replica runner stops the one it replaces; schema_gen binds its config's settings
- The vulnerabilities demo grounds CWE in the weakness class; bounded-memory reads are ordered
- A deleted org's entries leave every process cache; one org's row counts are never another's
- A DuckDB order by an output name a source column shares sorts by the output; the pg engine lands into a schema its store does not hold yet
- Team page title keeps a gap above its subtitle (J206)
- Integration fallout -- composites land as JSON, system schemas take no domain's alias, tests pin their state

## v0.1.0-alpha.495

Released 2026-10-22.

### Features

#### Column-Level Lineage Graph

- Lineage reaches below the registered table to the source itself.
    - Native hop beneath each source column, element links
    - A remote GraphQL table's native hop names its required arguments
    - A remote GraphQL table's native hop names its required arguments

#### Data Catalog Integration

- Data products are part of the built-in meta domain.
    - Data products in the meta domain, reached by relationships
    - A checker table reaches the table its contract scans
- The meta domain has a view-only data_product_edges view, related to data_products_meta by product_id.
    - data_product_edges and the build-written lineage edge table
    - data_product_edges names every table as the model does
- The meta domain has a view-only column_lineage_edges view with one row per column-level lineage edge: the source relation and column, the target relation and column, and the view that derives the target.
    - column_lineage_edges in the meta domain
    - The page and its panel's core are read from the meta domain as the user
    - The graph and panel as rendered: readable domains and edges, a smaller halo, the full graph's foot in view, columns named with their table, column lineage once a table is expanded, the panel's queries a selection a line
    - A column lineage edge's ends are source and target, not its column names

#### Derived / MV Processor

- A materialized view's build takes the same route decision a query with its definition takes: a definition one source reads whole runs at that source, on any engine kind, and only its result rows come back; they are staged beside the view's table and every build step reads them there.
    - A view's build takes the query route decision; a single-source build runs at its source and stages only its rows
- A calendar can declare the local time its day closes at, in its time zone (an 18:00 close of business in Europe/London); a day then runs from the previous day's close to its own, every grain's boundary moves with it, and a daily view refreshes at the close.
    - A calendar's day can close at a declared local time instead of midnight
- A config declares its calendars in a calendars: section (name and version required, then base_system, tz, fiscal_anchor_month, fiscal_anchor_day, retail_anchor, week_start, holidays, weekend and day_close), stored before the tables whose views name one and refused for exactly what the createCalendar mutation refuses; the model export writes them back.
    - A calendar is declared in config; refreshMv builds a view sealed at a business day's close
    - banking's setup commits each day before it is sealed; a seal that records nothing is refused

#### Materialization Store

- A table or a view is bitemporal by mapping three values to its columns: business_key (what identifies the same thing across versions), valid_time (the date the business gives the record: when it was agreed, booked or took effect) and recorded_time (when this version was entered or changed).
    - A table or view declares business_key, valid_time and recorded_time in place of the view-level bitemporal mode, key and source time
    - A table whose rows are its versions is read as of valid time and as recorded, on every surface
    - A versioned table's read picks versions by its key and times whatever the role sees, answering only its columns; the compiled stage is tested
    - A view over a versioned table inherits its history; each refresh recomputes only the valid dates recorded since, reads travel on valid time
    - Every table and view setting at creation, the Time Travel section in create and edit, the HISTORY badge, the history note and the bitemporal how-to
    - A table is registered or updated with every setting in one transaction; a refusal leaves nothing applied
    - One save is one transaction; view checks before commit; naming from the server
    - The register form's registration is not a busy flag; the mask-list exemption follows the split
    - A table updated in place keeps its versions in a captured log
    - The build loads what a table maps; a version log's interval and lateness are set on its row
    - The version log's settings follow the form rules; banking's init script is executable
    - reproduce's "as filed" is cut at the report's first build; debug lines for the as-recorded audit
    - A live Kafka table may keep the time Provisa lands each message
- A pgwire session sets its time travel with SET provisa.as_of and SET provisa.as_recorded (RESET either, or set it TO DEFAULT); every statement the session then runs, COPY included, reads as a request carrying the matching X-Provisa-As-Of / X-Provisa-As-Recorded headers does.
    - SET provisa.as_of / provisa.as_recorded is the session's time travel for every statement it runs

#### Source Registration

- A CSV or Parquet source can be given its file by download, a third way beside a path and an upload.
    - A CSV or Parquet source given its file by download, its table set up as a draft
    - The draft table is the Register Table form's default, its snake_case aliases too
    - The download choice reads as a field, its long words behind (?), and only a download source reads its TTL
    - A template another Provisa release built is replaced, not loaded
    - set-up-as-draft no longer reaches through the resolver's None self

### Changes

#### 3d

- The 3D views draw their colours true, on a stage set apart from the page

#### auth

- The right to a named environment is judged by the roles the org assigns
- A role set's meta-role is built in the environment the request names, unsecured and in the default org
- The default org's prod is served unbound, so a meta-role there needs no runtime readied

#### churnprod

- The tour's join step finds its relationship on any page; no refused step

#### code

- @columns batch column transforms for Node and Python sources
- A loader declared on any kind but a table is refused by name

#### code-hosts

- The remote host writes its certificate's serial in its one DER form

#### code-sources

- An uploaded archive keeps its file's name; the read view shows it; demo code pinned so its image can be built
- A code source its config declares is pinned when its model is built; its form lists the code's exports
- The Linux sandbox launcher runs by its file's path, not as a module
- The server directory's long explanation is help behind its (?), not a hint
- Pydantic row types read on purpose; field docs become column descriptions

#### codehost

- The front end speaks pgwire, its catalog its functions

#### codesource

- Pushdown declarations and name tables for code tables
- A name that only looks like a pushdown stays a plain parameter
- A read of one code table goes DIRECT, its residual applied by DuckDB
- One Python front end in every built image, the residual applied on the host
- A lockfile may be given beside any code that carries none; npm-shrinkwrap.json counts as the code's own
- A function's loader takes a join's keys in batches
- Each runtime resolution stages under a name of its own
- An engine reads a host's pinned certificate whoever wrote it
- An engine reads the organisation's client certificate whoever wrote it
- Closing a table's or stream's rows closes its call, not the collector

#### commands

- Host code is off unless the operator allows it

#### config

- The shipped configs' landed tables have a landing TTL, and every shipped config is checked on its engines
- dim_pet and fact_pet_inquiries read pets and inquiries by their names in the model

#### cypher

- An unlabeled relationship's property is read from its own properties, not its JSON
- An untyped relationship from a labeled node reads only that node type's relationships
- A path or an unlabeled relationship never crosses a table's link to its registration

#### data-products

- The data product graph's engine: layers, presets, filters and its 3D scene
- The product graph reads the meta domain as the user, by the names the server gives
- The graph panel reads its product when it comes into view; product links and lineage lanes from data_product_edges
- The graph's legend lists what is drawn, colliding labels yield to the higher-ranked one, and the panel's core leaves checkers to the quality layer

#### demo

- Banking -- end-of-day reporting without copying the ledger
- The profiling drift step shows what each drifting measure relates, the test checks every one involves postal_code
- Publish the banking demo; its tour reaches every step
- Banking is unpublished, like retail
- The demo keeps its own data directory, and its reset takes its environments' model history
- A notice's version time is the newest recorded time the dataset holds; debug lines removed

#### demo-bundles

- The node always pulls a demo's latest published version; <name>/wanted is gone

#### demo-stores

- An ask during a sync is served by that run; shared postgres and mongo healthy only once their real server answers
- The shared stores' health checks use the first address, as the sandbox node gives them two networks
- A Kafka demo's own services join the shared stores' network before they first start
- A superseded version's own Kafka on the shared Kafka's port is taken down before it starts
- A version taken down loses its bundle directory and the images no container still uses
- Recreate a shared store whose network is gone; say a failed start to the visitor

#### demo-tours

- churn's and retail's GraphQL and notebook steps read as the role their words name

#### demos

- Each published demo's video names its tagline, checked by check_demo
- cloud.provisa.dev serves worldcup, cloudpolicy and churnprod; a published demo must be in a tier's list
- Every demo shell script is executable, so a store's init marker is written on Docker Desktop
- The profiling demo shows drift between two runs and a table generated from the profile
- A demo's profile runs travel in its bundle and its template loads them
- A sandbox's tour warm-up sends each step as the role the tour has chosen by then
- Starthere ships supplies.parquet for its org's folder; the tour's live source reads it in place
- The open page waits for a demo still starting and opens it once it is ready
- A demo's stores are taken down sandbox.demo_stores_linger after its last sandbox closes
- A demo whose stores lingered out keeps its images
- A template's jobs wait while its demo's stores are taken down

#### deploy-cloud

- A deploy to the sandbox VM resets the sandbox tier
- Drop each sandbox schema in its own transaction
- A failed sandbox reset never leaves the tier down
- The sandbox reset wakes the coordinator first
- The sandbox-reset arm checks the tier's node first, as every arm

#### deps

- Pillow 13.0.0 and certifi 2026.10.19 for the CVE audit

#### embedded-pg

- PostgreSQL 16.11 via pixeltable-pgserver 0.5.1; pg_duckdb v1.1.1 (DuckDB v1.4.3)
- A killed postmaster's semaphore sets are released with its segment
- System V semaphore sets are macOS's alone

#### engine

- A native terminal's query reissues nothing beside a coordinator of another

#### entitlements

- No feature gate without the commercial plugin

#### environments

- A failed creation takes the branch it started; a branch with no environment is refused by name

#### federation

- The engine attaches a built code host as a Postgres catalog
- A code host is attached only for a built source that asks for it
- Every instance of a code-host connector reads the identity the schema build wrote
- Beside an engine of another user, its secret files are its group's

#### flight

- A read refused by name is answered UNAVAILABLE with its message

#### gcp-saas

- The wildcard certificate is kept in Secret Manager and renewed there

#### glossary

- The Ontology View: the graph engine scoped to the whole glossary

#### governance

- A table read through a physical alias is registered under its schema.table
- A table read through a physical alias is registered under its schema.table

#### graph

- A flat layout (tree, lanes) is seen from the front; shapes carry a little light of their own
- A tree is centred and spread so its names sit side by side; the frontal camera fits the layout to its field of view
- A filter of several values stays one line high; the Ontology View's e2e against the real meta views
- A glossary term's domains and references are null when it has none
- The Ontology View opens on everything, follows the page's search, draws the columns terms ARE, and lays out tighter or looser

#### graph-schema

- Its context and root fields come from one surface, taken once
- Root fields for every table the role queries, junctions included

#### graphql

- A root limit chooses root rows before a lateral join expands them (#278)
- A mutation the role holds no grant for is refused as ungranted, not as one its source cannot take

#### insider

- Match the mail with a code resolver, not host code
- Pair messages and deals through a declared screening scope
- match_deals reads the stored view by its registered name
- match_deals joins only along declared relationships

#### join-guard

- A union's columns are read once per check, not per column

#### kafka

- A landing-time column a store's own pipeline would leave unfilled is refused

#### meta

- A term's domains and its groundedness in the meta domain
- The glossary meta views follow the readable-term rule

#### metadata-export

- Org tier stored with the org; production-path e2e for every target
- Every ODPS field of a data product reaches each target
- Several targets per org; data products as ODPS and ODCS
- OpenMetadata 2.0.5, each member's ODCS contract imported
- A view member publishes to Atlas and Atlan with no source container; e2e harness reads as org_admin
- Google Dataplex data products replace bigquery_dataplex
- Microsoft Purview Unified Catalog data products
- Amazon DataZone data products
- DataZone revises its assets and products by the ids it recorded
- Databricks Unity Catalog data products
- Unity Catalog tags a view's column through ALTER TABLE and reads a share's full names

#### naming

- Store only the preset a convention names

#### nl

- A refused NL question is said by its code in the reader's words, not as its body

#### node

- Bun runs a source's code installing nothing

#### notebook

- matplotlib's font cache is built silently before handed-over cells that draw
- JupyterLab's splash removal no longer throws once the splash is gone
- Networkx ships with the in-browser Python

#### oracle

- A TIMESTAMP WITH TIME ZONE is fetched as a local time zone value, its instant kept
- A TIMESTAMP WITH TIME ZONE is cast to its instant in the database
- A statement is parsed for its zoned columns, then run once

#### orgs

- A destroyed org's jobs stop before its stores are dropped
- A destroyed org's jobs stop after its stores pass the delete's checks, before anything is dropped

#### packaging

- The image carries the regions sandbox tier's config

#### pgwire

- Trust mode asks for no password, so a checker with none connects
- The meta terminal binds the governed statement's parameters
- The meta terminal binds the governed statement's parameters

#### polly

- Every UI action through the admin API, as the chatting user
- admin_request uploads a file as its own bytes, as the app's upload routes take it
- read_screen reads the screen the user is looking at
- read_screen waits for a route's editor still loading, never reads it as absent
- A choice closed without picking is answered as closed, never as an empty message

#### profile

- The profile runs modal's tables sort and group, results expand, tabs down the side; View Profile Runs in the read-only panel
- The profile runs modal's tables filter by column and download as xlsx

#### profiler

- A measure that differs only in floating-point rounding is not drifting

#### replicas

- A pass whose runtime was dropped under it is left to the next runtime

#### sandboxes

- A release change reaps the open visitors' sandboxes at the tier's start
- The demos' embedding models load at boot on a bundled tier
- An open whose visitor left is closing; the front door outlasts the UI proxy
- An open names each stage as it starts and times it as it ends; a store lock wait names the store

#### secrets

- No product-written ${env:}/${secret:} reference without a documented convention

#### sonnets

- A join feeds lines_like its query; link_echoes is a statement

#### sources

- No pgwire write server for a source its config fakes with declared rows
- The Code group is Code Resolvers, "Business logic in Python or Node"; every source group is translated

#### sql

- A refused statement is said by its code in the reader's words, not as its body

#### synthetic

- A synthetic environment generates no profiler's or checker's results

#### telemetry

- Compaction finds a signal table whose bucket holds no metadata file
- The hourly reclaim leaves a table whose bucket holds no metadata file

#### tour

- Core tour steps act, then explain; a step builds a source live
- A sql step is ready on its statement's refusal and shows it
- A step's anchor rendered again is lit again where it now is
- Each demo's steps say only what serves the feature it shows
- The 12 locales say each demo's steps as the English now does
- The agriculture notebook step points at its figure, scrolled into view, and its words carry no results
- The profiling demo shows its run as terrain and postal_code's drift as strata
- A step whose Next picks a role is not the end because the role it leaves may open nothing after it

#### types

- A character type's character set names its base type (Exasol's VARCHAR(64) UTF8)

#### ui

- The splash halo follows the P's loop every frame, so the status note's reflow can't leave it off centre
- A code source's Remote host panel is on the Connection tab alone
- The tour steps import their prerequisites with a JSON import attribute
- A list's row actions are pinned at the row's end; the Materialized Store list's are never cut
- The Materialized Store list fits its pane at 1280 with no sideways scroll
- Backport monaco-editor 0.57.0's catch on the word highlighter's Delayer.trigger calls
- A product's checkers are read through the tables they scan
- An empty one-to-many in a meta read is null; the 3D stage gets WebGL in CI and says when it has none
- The Environments admin page and nav item are named DataOps
- Dialogs that never scroll; one vertical menu; panels and stages fill; terrain column choice; ontology labels are titles
- Every page's search bar reads one way: any word matches, a "quoted phrase" is one item
- A Grid checkbox on every 3D network graph shows or hides its floor grid

#### ui-core

- A checker source loads without its password set; an input-object action argument converts; the files spec waits for its server
- A checker names no password under trust mode; an import naming an unset variable is refused by name

#### views

- A view applying a column transform keeps its reference through governance

## v0.1.0-alpha.494

Released 2026-10-20.

### Features

#### Source Connectors

- Provisa's services to a code source's code are a module always present where the code runs: provisa_services in Python and @provisa/services in Node, Bun and Deno, with the same calls -- secrets.get, settings.get (the source's declared non-secret settings, mapping settings, edited on its form), cache.get/set/delete with a ttl (scoped to the source and shared by its workers, JSON values of at most 1 MB), vectors.embed/upsert/search/delete (the source's own vector collection, embedded through the org's vector models as routes them; never a governed table's data, which reaches code only as parameters), http.get/post (a fetch Provisa makes for the code, held to the egress allow-list the worker's own egress is, through the deployment's outbound proxy and CA bundle, recorded in the org's trail), llm and log and metric (attached to the request the call serves).
    - Provisa's services module in every worker, and code-source telemetry

### Changes

#### auth

- A role set's meta-role is built in the environment the request names
- An environment the request cannot be served by is refused where its meta-role would be built

#### demo-stores

- The sandbox node sets every store's data names before compose reads them
- The shared Kafka starts: its KRaft cluster id is a UUID; a store that exits says why

#### demos

- A sandbox's tour warm-up no longer revives it once its tab is closing
- A failed template is refused as not ready; the walk takes a read-window refusal as its step's answer and keeps the tier's log
- The bundle build dumps a Postgres with pgvector, and the node names its data unsuffixed

#### polly

- Polly operates the screen when asked to show, demo or teach

#### synthetic

- A generated table and a closeness sample land with their org's vault bound

## v0.1.0-alpha.493

Released 2026-10-20.

### Features

#### Demo Provisioning

- A configuration may declare the code its code sources run: code/<name>.tar.gz (or.tgz or.zip) beside its config.yaml, a source naming it as uploaded code by the content hash of the code it unpacks to (code: {kind: upload, upload: <hash>}).
    - A demo's declared code archives are kept as its org's uploads
    - The bundle build's answering config is served beside the demo's declared rows and code

#### Performance

- Request deadlines are watched by one shared watchdog thread per process instead of a threading.Timer per request; a request that passes its deadline is cancelled as before, on every transport that registers a cancel.

#### Relationships

- A relationship may feed its target table's parameters from its source table: its parameters map names each fed parameter and the source column whose value it is given (several parameters, each from its own column).
    - A relationship feeds a code table's parameters from its source rows

#### Source Connectors

- A Node or Python code source declares the names its code may read (secrets in its mapping): a list of names, each the org secret of that name, or a mapping of name to vault reference (${secret:NAME} or ${env:NAME}).
    - A code source's declared secrets, read at use through Provisa's services
    - The egress proxy answers Provisa's services through a CONNECT tunnel
    - A declared secret picked by name stays a name; the product spells no reference
- Provisa's services to a code source's worker include an OpenAI-compatible LLM service at $PROVISA_SERVICES/llm/v1: POST chat/completions and embeddings, so any SDK works with its base URL there and no key, the worker's scoped token being in the address; the egress proxy answers it for a local worker.
    - An OpenAI-compatible LLM service for a code source's worker

#### UI

- The named demo churnprod puts the churn demo's model in production.
    - The churn model as a Python package and its Node twin
    - churnprod, the churn model in production
    - churnprod's store names its data per version; check_demo requires it
- The named demo cloudpolicy reviews a cloud security policy after the fact, read only.
    - The cloud policy's reader and the cloudpolicy demo's data generator
    - cloudpolicy, a cloud security policy reviewed across three clouds
    - cloudpolicy's card, Superset dashboard picture, published
- A named demo, World Cup: public sources about the World Cup whose country names disagree become one governed graph.
    - World Cup, public sources made to agree and queried as one graph

### Changes

#### bench

- Each step reports paging beside its CPU per request
- A masked column is one that is not the primary key; the fake admin answers only what the schema takes
- An MCP transport, run_sql over Streamable HTTP, in the perf contract
- The Postgres-only pass leaves out relationships naming a gone table by alias or via table
- The three-device harness runs a governance pass, its devices sized by one flag

#### cloud

- cloud.provisa.dev's sandboxes run Polly on OpenRouter's Claude Haiku; a tier node without OPENROUTER_API_KEY is refused by name

#### codesource

- Build a code source's image and run it on a remote host

#### cypher

- An inline property map matches as the WHERE it means

#### demo

- The provisioning bundle's setup runs its consumer told its topics' suffix

#### demo-stores

- Shared Qdrant and Kafka, finished: tests to the shared design, no compose default

#### docker

- The image trusts Microsoft's 2025 signing key, which signs its Debian 13 repository

#### environments

- Create with a data mode, not an "Inherit connections" box

#### join guard

- A column a view passes through relates along the view's relationships
- A union's branches fill its columns by position

#### materialization

- A code table kept for good is read from its replica, never run

#### perf

- Each request stage reports its thread CPU; the bench reads it per step

#### tour

- The core tour registers a source and a table; Skip works while a step waits
- Query it everywhere covers nine surfaces: Python and the Notebook
- pollyOpen is an explicit flag on the steps that show Polly's panel; "Just ask" stays shut

#### ui

- The graph renderer type-checks without the app's client: ResultRedirect is its own type
- No domain picker offers meta or ops as the domain to put something into
- A source staged from a Kaggle dataset shows as Kaggle in the Sources list

## v0.1.0-alpha.492

Released 2026-10-19.

### Features

#### Column-Level Masking

- A meta-domain view, sensitive_coverage, lists every sensitive column of the org (any tag with the Sensitive data option, pii included), one row each, read through the same statement that decides a Test (fake) environment's uncovered columns (provisa.security.sensitive.sensitive_assignments): its tags; has_fake and has_synthetic_rule; the fake as declared, its kind, that it is deterministic, whether it is stable across engines and whether it is computed from the real value; the synthetic rule as declared; and a status of covered, no_fake or inadequate with the reason.
    - sensitive_coverage meta view and fake adequacy checks
    - fake_adequacy_checks is classified, inventoried and in schema.sql

#### Demo Provisioning

- A configuration may declare a replica's rows instead of landing them from its source: replica_rows/<source_id>/<schema>.<table>.tsv beside its config.yaml, its first line the table's columns in their order, tab separated, each line after one row (\N is NULL; \t, \n, \r and \\ a tab, newline, carriage return and backslash; an integer, floating or boolean column's cells read as that type, every other as its text).
    - A config's declared replica rows land as its replica; its source is never read
    - A config's declared rows land in its model build, beside the config a test server serves
    - Declared rows land before the schema build publishes its replica routes
    - Hasuramigration and provisioning bundles build

#### MCP & AI Integration

- The MCP server offers five statistics tools over a dataset the caller defines in SQL: describe (per column count, missing, distinct, mean, sd, quantiles and top values), correlate (pearson or spearman matrix and n), regress (linear: coefficients, standard errors, p-values, R²; logistic: the same with pseudo R² and AUC), compare (Welch's t-test for two groups, one-way ANOVA for more, with Cohen's d or eta squared) and forecast (exponential smoothing, ETS, with prediction intervals).
    - describe, correlate, regress, compare and forecast over governed SQL
    - stats.forecast casts its ETS fit to its results, which pyright refused as a union

#### Security

- Central redaction: one list of rules is applied to text before it leaves Provisa.
    - Central redaction of spans, logs, audit text and client errors
    - Redaction rules -- one name column width, monospace values with plain labels
    - Redaction -- a bearer token is 16+ token characters; names resolve through the backend
- Judgments under review (docs/arch/judgment-review-design.md, phases 1-3).
    - Judgments under review -- why, bases, findings, the review and posture
    - Judgment review -- nullable JSON stores SQL NULL; exports compare without the server's stamps
    - A profiler member never run gives no evidence instead of failing the seed
- A named demo declares its secrets in secrets.yaml beside its config.yaml (secrets: a mapping of each name to its value), carried in its bundle with the rest of its directory.
    - A demo seeds its secrets; testdata reads prod as Provisa's own secret

#### Source Connectors

- Package registries reach a proxy such as Artifactory and the Git servers GitLab, Bitbucket Cloud and Bitbucket Data Center as well as GitHub.
    - Package registries reach Artifactory, GitLab and Bitbucket, behind a private CA

### Changes

#### bench

- Governance knobs in the benchmark contract, set up in the deployment for each run

#### bundles

- Concurrent fetches of one connector bundle download it once and each finds it whole

#### codesource

- A host's hello names its protocol and code hash, refused by name otherwise
- A remote host over mutual TLS, paired once, dialled by each Provisa process
- A Python source's rows travel as Arrow IPC batches, protocol 2
- A Node source's rows travel as Arrow IPC batches, protocol 2

#### compiler

- A lowered reference names its own source's table, not another of the same name
- A draft is refused under the catalog-physical name its served table answers to

#### demo

- Cards for provisioning and retail, from their real answers
- Agriculture -- the notebook measures how much of the portfolio's losses the weather explains
- Agriculture -- the 2012-like scenario prices the portfolio's latest book, and each empty step says which
- Agriculture -- the scenario is the data's driest season, priced at each county's latest premium; the answer is captured before the notebook runs
- Agriculture -- a pull of every county season (320 rows) is not cut at 100
- Agriculture -- the card is the notebook's plot, and the tour says what the notebook measured

#### demo bundle

- A build's servers are given the stores' addresses, not the build's whole environment

#### demo-stores

- A demo's stores start at its first open, its data in one shared instance of each store type

#### demos

- opioids' public dashboard is a view that reads no allocation
- Publish provisioning and hasuramigration
- Publish insurance
- Start here, the standard demo's objects with every Deep Dive
- Start here's links to the standard demo's files are tracked
- Publish Start here, listed first
- Live tour steps -- profile runs reach every sandbox, the REST step waits for its docs, a table step opens the panel it describes
- Starthere ships its example query; the card images site/demos.html names are committed
- The data room, a retailer's own systems shown to each bidder with no exports
- Testdata over three environments; a demo's Test (synthetic) environment is generated once and carried to every sandbox

#### docs

- Each locale's search reads only that locale's pages

#### events

- A view over a view not built yet is not probed; it awaits that input's first build

#### install

- A rerun of first launch keeps the node's provisa.env settings it did not generate

#### mcp

- The forecast's ETS fit is typed as its results

#### mv

- A view is materialized in its own org's store schema, not the deployment org's

#### pipeline

- A statement waits for no server of a source read from its landed replicas alone

#### push

- A push listener stops with its runtime and its org's next build wires it again
- A retired runtime's listeners are stopped through a hook the app registers

#### regions tier

- Its auth block is the sandbox tier's

#### runtime

- A background job walks only the org runtimes that are built
- A runtime being built is resolved only by its own build

#### sandbox

- A bundle ready after the tier started has its template built
- A demo sandbox keeps its template's code uploads

#### sandboxes

- Opening a sandbox counts places under the control plane's advisory lock, which holds across request threads
- Two visitors opening one demo while its template is replaced both wait their turn
- The tier builds its demos' templates a few at a time, an opened demo first
- A demo's readiness is asked without opening it
- A restarted sandbox tier serves its unchanged templates as they were built

#### security

- A demo sandbox visitor's token naming a role it does not hold is refused and recorded, not suspended

#### sources

- An engine whose driver library is absent is unavailable, and the Sources page still answers

#### subscriptions

- A sandbox's live subscription reaches the browser frame by frame

#### tour

- An image step's popover is placed again once its picture loads, and the picture fits the window

#### ui

- The splash halo centres on the P's loop, not the logo's box

## v0.1.0-alpha.491

Released 2026-10-18.

### Features

#### Infrastructure

- Trino internal TLS is an operator option, off by default.
    - Name the coordinator Service's HTTP port, so internal TLS's second port is accepted
    - Trino internal TLS uses a chart-generated certificate naming the coordinator Service and the namespace's pods; no address pinned
- Engine catalogs and their credentials live only in the engine's memory.
    - A worker gets no catalog store, which it refuses

#### MCP Authentication

- An MCP agent never acts beyond the roles it was given.
    - A stdio call acts only within the roles the server was pinned to
    - Derived Roles in the Roles list; every role and row rule says what it is for
- Naming a role the caller does not hold is a high-severity security event, detected on every transport (the HTTP API, MCP, pgwire, Bolt, Arrow Flight, the airport Flight service and gRPC).
    - Naming a role the caller does not hold is a high-severity security event, refused, recorded, notified, and suspending the credential where no browser shares it
    - On the HTTP API a refused role is named to every credential but a personal access token

#### Role Assignments

- A role grant Provisa holds (a user_role_assignments row) may be time-limited, and a role may remove its grants once they go unused.
    - A role grant can expire, and a role removes its grants once unused
    - The role form and detail panel carry remove grants unused for N days
    - An org schema made before role grant expiry gets its columns before the org registry view reads them
    - Each org's grant table is reconciled before the view reads its expiry

#### SQL & Multi-Protocol Client Access

- The Python client reads a governed SQL, GraphQL or Cypher statement into a pandas DataFrame with one call, query(text, role=None), the same on a desktop Python and in the browser (Pyodide), with aquery as its awaitable form.
    - The notebook and browser-reads requirement is

#### Security

- A role constant (session_vars) may be a ${env:NAME} or ${secret:NAME} reference, resolved through the same resolver as every other reference (provisa.core.secrets.resolve_secrets), at use: when a request's session variables are formed, when the regional administrator's are, and when a meta-role inlines a member's constant.
    - A role constant may be a ${env:} or ${secret:} reference, resolved at use
    - Saving a role refuses a ${secret:} constant, which takes part in the query and can be logged; the docs and the role editor say so
    - A role constant's ${secret:} reference is saved like any other; its records are covered by central redaction

#### Write Admission

- Per-table write grants.
    - per-table write grants replace column writable_by
    - A meta role's write grants fold as its reads do; presets proved on GraphQL
    - A table's Writes section reads and edits its write grants
    - A table's mutations name its columns as its reads do

### Changes

#### admin

- The admin GraphQL API answers HTTP alone; a request nobody was resolved for is answered no catalog

#### auth

- With no auth provider the admin catalog is the named role's; a demo seeded into an org reaches its own sources
- A first start with no config declares no derived roles

#### bitemporal

- Read a view as recorded at a time, beside as of

#### cdc

- A captured table carries its source commit time, source_committed_at
- An upsert of the row a landed table already holds is no change, and fires no trigger
- Each org environment holds its own logical replication slot

#### client

- query() reads as a DataFrame on desktop and in Pyodide; %%sql/%%graphql/%%cypher magics; connection from env or profile
- The SQLAlchemy dialect reflects the SQL catalog the role is served

#### config

- A relationship the configuration declares is registered or the load fails by its name

#### cypher

- A node's property is its column's published name

#### database

- A pooled connection drops its prepared statements when its org scope changes

#### demo

- Hasuramigration -- a Hasura v2 storefront imported in one step, then joined to Salesforce
- hasuramigration's tour visits Salesforce before it signs in as a role
- Hasuramigration requires 0.1.0a491
- Reproduce -- a regulator's exposure report traced and reproduced as filed
- A sandbox carries the refresh records of the history it was copied from
- reproduce's card, the report as filed, from its real answers
- Churn -- governed, masked features into pandas and a model trained in the Notebook tab; a named demo ships its own notebook

#### demo bundle

- A build's servers are told where DuckDB finds its extensions
- A setup server's store missing where the views are exported from is said with every store the build holds

#### demo bundles

- A build's servers take their own Flight, gRPC, pgwire and Bolt ports

#### demo regions

- A template's replica store is read for the template org, whoever waits for it
- A template's first build lands in its region's store

#### demos

- The agriculture demo, does weather explain crop insurance losses
- The provisioning demo -- datasets told ready on Kafka and pulled over Arrow Flight as of that moment
- main's failing demo and UI guards; the provisioning demo needs 0.1.0a491
- A setup step runs a demo's own client; the provisioning bundle records a pull for each team
- Every demo's stores publish ports no other demo's do
- A sandbox's "tour warmed" line shows at the hosted tier's WARNING level
- The hosted sandbox tier offers the quality demo
- The pharma demo -- which of our products face shortage or recall risk
- A regions sandbox tier, so a demo in regions runs live
- pharma's store publishes 29532 and is healthy only once loaded
- Opioids registers the columns its landing filters name
- The sandbox tier loads the demos' embedding models at startup
- Storefront -- one model serving an app's backend and its BI
- storefront's other locales drop the scaffold's step words English no longer has
- storefront's GraphQL example runs as the customer, as its words say
- provisioning's close joins along its relationships; its feeds ready before Provisa reads them
- opioids' fiscal year term no longer relates to itself
- Opioids reads the two govdata year columns as the text govdata serves
- agriculture's answer relationship names its view by its registered name
- A season with indemnity and none for dry weather has a dry share of 0; the relationship check skips no demo
- Publish vulnerabilities, agriculture, streaming, storefront, hasuramigration and churn

#### deploy

- The overlay publishes a sandbox VM's tier on its VPC address
- A coordinator with a sandbox VM gets no demo stores of its own
- The API push leaves out the checkout's _graph_render symlink, which the image holds as a directory
- Private plugins go to the containers on each node; the sandbox VM's tier gets them there

#### duckdb

- A PostgreSQL store is attached by the URL libpq reads, without its driver

#### embedded pg

- A killed postmaster's shared memory segment is released before its directory goes

#### engine

- Trino keeps catalogs in memory; Provisa reissues them after a coordinator restart
- Kafka client properties are Trino's alone, on a shared tmpfs; stack start and cloud deploy remove the on-disk catalogs
- A Kafka source's SASL settings reach a hosted engine shard through its in-memory Secret; a restored terminal reissues the Kafka catalogs

#### events

- A view over a view not yet built is wired when that view's first build lands
- A view over a replica not yet landed is wired when the replica lands
- Each org's event loop is held by its own runtime

#### explore

- Data Science area, Python tab: Pyodide in a Web Worker over governed data, as the page's user
- The Data Science area fills its space, editor and output split by a draggable rule; no repeated heading
- Data Science area, Jupyter Notebook tab: JupyterLite on the shared Pyodide, reading as the page's user
- Python and Notebook tabs of their own, kept alive between visits; Polly writes into and runs either
- The Python tab holds several scripts as tabs, kept across reloads

#### federation

- A table whose server was starting is attached once the statement has waited for it

#### flight

- A Flight ticket reads bitemporal views as of a time

#### govdata

- Every connection to the connector server signs in with the source's AskAmerica key
- A floored AskAmerica source's replica is built through its server

#### governance

- Faked columns read under every published name; joins compare real keys
- An ORDER BY of an output column orders the rows under every role

#### graphql

- A subscription field takes its table's query arguments
- A table's similar input is built once per schema; integration setups follow the product they test

#### helm

- A change to the Trino config rolls the workers, as it does the coordinator

#### import

- A Hasura v2 import that basically works, with a three-part report
- Hasura session variables are claim-supplied attributes of their own
- Name each environment variable a converted handler URL reads

#### jira

- Jira Cloud is a source type read and written through its Calcite connector

#### jsonapi

- A resource's id is its primary key, and what it includes is linked from it

#### kafka

- A table's first listener reads from the earliest offset, missing nothing published after its landing
- What reads a topic onward starts exactly where the table's landing stopped
- A Kafka source without a schema registry is refused when saved for an org on an engine shard, and never stops the boot

#### launcher

- --list-demos lists the named demos; the README says how to try one

#### lineage

- Refresh lineage records are queryable on DuckDB, under the names Trino gives

#### live

- A live Kafka output resolves its broker's address
- A live Kafka output publishes a row with times and decimals

#### mcp

- describe_role answers the role an agent acts as and the roles it may switch to

#### meta

- A table links to its registration by its domain and its name as queried

#### mv

- Time travel on the source's clock, and over a range
- A view the event loop builds is recorded on its region's build row
- A snapshot view's correction at the same source time is the version in force

#### native engine

- The ops signals are never attached as the provisa-otel source

#### notebook

- Assets rebuild when what they are built from changes; the notebook wears the app's colour scheme
- Embed JupyterLab so documents open inside the tab; dev server redirects directory URLs
- A new notebook opens on the starter cell under JupyterLab
- The notebook takes the app's colour scheme only once JupyterLab is restored and its splash gone

#### ops

- Each org reads its own ops signals

#### orgs

- Each org's views and table settings are held on its own runtime
- What each org's build records about its sources and tables is held on its runtime

#### packaging

- provisa-notebook is part of every install
- The macOS DMG builds retry hdiutil create on the runner's Resource busy, bounded

#### pg engine

- A read reports its columns' types, so a view's output is learned and the view scheduled

#### pgwire

- COPY FROM STDIN refuses a format it does not read
- pg_get_constraintdef answers each constraint's definition as PostgreSQL writes it
- A source's server is never given a port another process listens on
- A replica is landed from its server's registered columns
- A stopped server's port is free while its closed connections sit in TIME_WAIT

#### polly

- Polly writes Python into the Data Science area, runs it and reads what it printed, returned and raised

#### provisioning

- The broker's CLUSTER_ID is a 16-byte base64 UUID
- Version time and margin carry no edge to themselves

#### provisioning demo

- The producer reads the orders topic's partitions once the broker has described them
- Each team pulls the whole dataset, not the row limit's first rows

#### push

- A push listener resolves its source's address; a push-fed table's node asks for no build
- Prod and no environment are one listener and one batch poll

#### quality demo

- The demo ends on a data product of gold, silver and the checks

#### regions

- Eu builds its views from what lands once, its build record outlasts the sweep, and a reader is not held to another region's view's inputs
- A region's node reads the ops views over the record and state it keeps
- Trino reads a region's ops views over the record and state it keeps
- A demo org's region stores are bound before its model is reset

#### relationships

- A relationship a remote source offers is not kept beside the declared one it is

#### replica

- A landing filter's identifiers are quoted in the read that applies it
- Two processes ensuring one foreign table converge on it

#### replicas

- A SQLite file's table is read through its driver by its name alone

#### retail

- eu-shop lands once and is never re-read, so it states cache_ttl -1
- A us node reads eu's sources, a grouped view keys only on what it outputs, a regions demo builds
- Each request edge has its own type, so the US one is registered and subject_access's US join is approved

#### roles

- main's new role fixtures carry descriptions; the last pseudo names go; the grant picker's test reads its open popover

#### row limit

- A stream drained after its request returned is checked in the request's org

#### runtime-deps

- Every pgwire bundle is fetched from engine-v0.118.0

#### salesforce

- The write route reads its result types from a pgwire server

#### sandbox

- A sandbox VM publishes its tier on its VPC address, where the coordinator reaches it
- The sandbox VM starts its demo-stores sync at setup, not at its next boot
- A request that finds the sandbox VM stopping starts it once it is down

#### security

- A role's constant session values
- A request acting as several roles reads and writes each row as the roles whose row filter admitted it
- An approved join reads the real key, and fakes and kept writes are read row by row as the roles that admitted each row

#### sources

- The type list reads its engine reach from the source kinds, not the platform's engine settings
- A Redis source is refused when saved for an org on an engine shard and never stops the boot; no description files for Elasticsearch, which reads none

#### sql

- A table's _name_ and _domain_ read in SQL as GraphQL reads them
- Refuse a statement whose clauses are out of order

#### subscriptions

- A landing reaches a subscription bound to prod

#### telemetry

- Metric points and log records record the org they were written for
- Compaction keeps a metric point's and a log record's org as its tenant
- A signal table whose metadata cannot be read is said and left alone

#### terraform

- A node waking with the startup script it last completed sets nothing up again
- Docker waits for the coordinator's object-store disk

#### tour

- A step groups the graph on screen by a property; the reviews tour reads its graph by degree
- A demo tour step opens a data product on its page; the quality tour ends on its product
- A demo tour step can show a picture
- A role step off the SQL explorer picks the role in the header's picker
- The step counter counts the itinerary the tour started with

#### triggers

- A config file's on: {table, event} trigger loads

#### ui

- A refused page offers the held roles that grant it
- Claim roles saves a typed claim type, says when it saved, and explains itself plainly

#### views

- A user's read of a stored view outside its read window is refused on every call

#### General

- A visitor's first requests record once; __typename is the object's type; walks are per org

## v0.1.0-alpha.490

Released 2026-10-16.

### Features

#### Caching

- The load management window also applies to a materialized view, meaning: outside the window the view may not be read by a user''s workload.
    - A materialized view's load management window says when a user's read may read it

#### Demo Provisioning

- A visitor's demo sandbox is released soon after its tab closes.
    - A visitor's sandbox is released soon after its tab closes

#### Tag Registry

- Tag IDs are emitted into the bracketed comment suffix alongside the modeling role, so a catalog surface shows `[dimension, entity, natural_language]` where it shows `[fact, scd2]` today (append_modeling_tag, provisa/core/modeling_tags.py,) — reaching pg_description, GraphQL introspection and the Flight/MCP catalog description through the one shared formatter.
    - Tag ids ride in the catalog description suffix

#### URI Dereferencing API

- Governed dereference API for semantic data-location URIs: REST and MCP tool `resolve(uri, as_of?)` that takes a Provisa semantic-address URI and returns the governed value(s) it addresses, optionally at a point in time.
    - Dereference a semantic address on GraphQL, REST and MCP
    - Every role's service resolves a semantic address

### Changes

#### api

- A vector model error on GraphQL answers 400 naming the model, as SQL does

#### audit

- A GraphQL request's row records the status its client was answered

#### auth

- A member's attributes -- the org's record over the provider's claims
- pseudo-roles -- a role held for what a member's attributes say about a declared claim type
- A regional node's own work carries its region pseudo-role

#### billing

- The current bill and the next charge are amounts
- A billing date shows its calendar day in every time zone

#### data

- A still-starting source answers 503 on /data/sql and REST; demo tests wait for govdata

#### demos

- A demo with no seeder bundles
- The insider review demo
- Reviews and vulnerabilities name their fields as their sandbox does
- A demo's profiler runs at its template build and its sandboxes carry the runs
- A sandbox's tour is warmed in the background as it opens
- A demo's setup makes an environment, and its tour picks one
- The testdata demo -- realistic test data without touching production
- The sonnets Qdrant store recovers its snapshot at every start
- The sonnets vectors source reads with the store's read-only key
- The local government vertical -- opioid settlement spending against overdose deaths
- A demo store is healthy only once its first-start load has ended
- A bitemporal view's history travels with its demo's bundle
- The data vault demo, Northwind in two sources, its vault declared as views
- The data vault declares its masks as a column's masks list

#### deploy

- Every cloud deploy refreshes the demo-stores sync and its units
- A cloud deploy reaches the sandbox VM too

#### deps

- Mcp 1.30.0, past CVE-2026-59951

#### domains

- A domain tree -- a business unit and the organizations within it
- The domains query reads its rows' steward and parent; no requirement id in a view
- The parent picker's explanation is its field's hint

#### environments

- A whole-model merge request stores its selection as SQL NULL

#### explorer

- Show SQL shows the statement the compiled pipeline runs
- Show SQL is governed by the compiled pipeline's own stage

#### fakes

- A hash of an integer column narrower than BIGINT fits its type (#272)

#### federation

- The attach walk leaves alone a table Provisa reads itself
- A statement on a source whose server is still starting waits, then answers 503 by name
- An incomplete attach walk waits its retry interval, and logs a failure once

#### files

- Connector bundles download off the request path; an unanswered catalog query is retried

#### governance

- A condition on a union's output relates no branch to another (#271)

#### graphql

- A PostgreSQL double precision column maps to Float

#### grpc

- A PostgreSQL double precision column is a proto double

#### install

- The control-plane compose splits into the control plane and the sandbox tier by profile

#### join guard

- A join on a column a view computes relates along the view's relationship (#270)

#### join-guard

- A filter on a value computed over a union view relates nothing

#### kafka

- A Kafka live table lands every message it can read, in every org that declares it
- Every org reads a CDC topic whole, and keeps its own SingleStore pipelines

#### landing

- A pgwire connector table (govdata among them) lands through its landing filter

#### masking

- A regex mask replaces every match on every engine

#### openapi

- A config-declared OpenAPI source states its auth

#### orgs

- Destroying an org stops its connector servers

#### pgwire

- A server bound off loopback is reached where it listens; endpoint fixtures ready the org folder
- A caller that waits has an unanswered first catalog query sent again within its wait

#### profiler

- A configuration names a profile result table by its member and kind

#### replicas

- A build waits for a source server that takes minutes to start
- Each environment has its own build runner; one built after prod no longer replaces prod's (#273)

#### sandbox

- A demo sandbox carries its template's environments, and its visitor switches between them

#### sandbox-tier

- The tier finds the deployment's demo SQLite data

#### sandboxes

- One connector server per demo version, shared by its sandboxes
- A sandbox tier on a VM of its own stops that VM when no sandbox is used

#### security

- Composite grants -- an entry a+b is held by a reader holding all of it
- A column's masking is one ordered mask list, first entry held applies

#### sla

- service-level limits are settings, breaches are stored and listed in ops

#### subscriptions

- A subscription on a push-landed table re-runs when a batch lands

#### tables

- A table may fix the arguments its source takes by name
- A table's landing filter is applied when its replica lands

#### temp-tables

- session_temp_schemas is kept in the region's state store

#### terraform

- The sandbox tier on a VM of its own

#### ui

- A scoped merge's object ticks sit in the form's FormChecks
- The table form sets a table's landing filter and fixed arguments
- The grant picker's combine button takes its hint from Tip

#### ui-server

- A request for the sandbox tier starts its VM when it finds it down

## v0.1.0-alpha.489

Released 2026-10-15.

### Features

#### Change Signals

- A table read where it lies (not replicated) that declares a probing change signal -- probe or ttl_probe, its own else its source's -- is a signal-only node of the event loop: its probe (MAX of its watermark column, a count, or its probe_query) runs on its cache TTL, and a change is posted to the materialized views that read it, which recompute and ripple on to theirs.
    - A live table that declares a probe is a signal-only node for its views
    - The quality demo, data you can trust, driven by landing alone

#### Triggers

- A trigger says when something runs, and what runs is an ordinary command (python or statement), a SQL statement or a webhook.
    - A trigger fires on a table's change or event, and runs a command
    - A table floored by its own replicate builds its replica (#269); a write to a native-feed table fires its triggers from the feed alone
    - The admin Triggers page -- every automatic run in one place, read and edited in its panel

### Changes

#### api-source

- An API-backed table's date and timestamp columns are typed (#267)

#### auth

- Rights follow the roles a request acts as, never every role held
- Selecting an environment is judged by every role held, as it is decided before the acting roles exist

#### demo

- Cap the reviews run-time stores' memory for the cloud node

#### demos

- A bundle build lands a live account's tables with its key, and refuses an empty one
- The insurance vertical demo -- property exposure against hazard risk
- A tour's Polly questions are answered at the bundle build and stored
- A scaffolded demo's example step opens on the GraphQL page
- A scaffolded demo's example step opens the GraphQL page

#### deploy

- The embedding-model hub cache on the host; a sonnets sandbox searches by meaning (CI)

#### duckdb

- A MongoDB column named apart from its field is found (#266)

#### explorers

- A demo visitor's OpenAPI page loads, and GraphQL reopens on its last tab

#### gcp-saas

- The control-plane Postgres runs on the control-plane VM; Cloud SQL removed

#### governance

- A star reads only the columns the role is served; RETURNING is governed

#### jdbc

- Drop the connection mode setting, which had one value and changed nothing

#### mv

- A view the event loop refreshes is marked fresh in the MV registry (#268)

#### replicas

- Replica builds as ops tables, with a build log and failures per source and day

#### roles

- A role's max_rows is set by the nearest role that declares it, as rate_limit is

#### row-level

- A row-level table is read through ANY filter, fetched by that filter; DIRECT reads live

#### sandbox

- cloud.provisa.dev offers weblogs, files, sonnets and reviews
- A demo's own embedding models reach its sandboxes
- A demo sandbox is deleted after an hour without use (was a day)

#### temp-tables

- A session's temporary tables are bounded, and a gone session's are reaped

#### ui

- js-yaml is a dependency of its own, so the live demos page check runs

#### writes

- A source with no direct driver is written through the engine

## v0.1.0-alpha.488

Released 2026-10-15.

### Features

#### Table Registration

- A TTL of -1 means never expires: the table lands once and its replica is never stale after that. -1 can be set on a source, which its tables inherit as they inherit any TTL, or on a table.
    - -1 never expires

### Changes

#### demo

- The reviews named demo -- MongoDB, Elasticsearch and Neo4j joined on the product
- Publish the reviews demo

#### demo-bundles

- MongoDB, Elasticsearch and Neo4j stores are carried in a demo's bundle

#### demos

- No engine-state poll for a demo sandbox or the anonymous demo open
- scripts/new_demo.py scaffolds a named demo, scripts/check_demo.py runs its checks

#### deploy

- Restart the sandbox tier, seed the overlay from the image, name the org in the engine probe

#### deps

- graphql-core stays below 3.3, the version the tests run on

#### duckdb

- A source whose server is down fails no other source's listings (#256)

#### elasticsearch

- A native search keeps each hit's score

#### graphql

- A table's parameters are in the read's WHERE, before ORDER BY and LIMIT

#### image

- Install the locked versions from uv.lock

#### replicas

- The table's read panel shows its replica and indexes, as its form does

#### ui

- The OpenAPI page types a table's parameters into their textarea

## v0.1.0-alpha.487

Released 2026-10-15.

### Changes

#### image

- The app image carries Java 21, so a files source's connector server runs wherever it does

## v0.1.0-alpha.486

Released 2026-10-15.

### Changes

#### boot

- The platform fake key is held before the engine is woken

#### deploy

- The cloud sandbox tier runs the deployed app tree and offers weblogs and files

#### deps

- Bound sqlglot to 30.23, and run on it (scope set_operation_scopes, lineage schema)

#### federation

- An org on its own engine is walked by its own registry, not the deployment's file

#### sandbox

- A sandbox's AI uses the tier's one endpoint and model, its key from the deployment org's vault
- A visitor cannot choose the model the deployment's AI endpoint runs
- The sandbox tier never provisions an engine

## v0.1.0-alpha.485

Released 2026-10-14.

### Changes

#### demo

- Publish the sonnets demo, its card the echo network
- The sonnets run-time stores say where the config reads them
- The sonnets run-time Qdrant is the build's version, so its snapshot restores

#### demos

- A demo's own sources are read live, from stores the sandbox tier's node runs
- Qdrant 1.19.1, the server the 1.19 client supports
- A refusal names no requirement id
- A demo's setup.yaml runs in its bundle build, and Qdrant stores are carried as snapshots
- The node pulls with the package's own module; the sandbox data is a host directory
- The weblogs run-time database publishes on the loopback only
- A bundle in an older demo format is refused by name at load, not per request
- The sonnets run-time stores publish on the loopback only
- A live demo runs as its own visitor, never as the browser's Provisa login
- A live demo is opened anonymously, the browser's login is not sent
- The pull's help text names no requirement id
- The files demo, an instant data lake

#### events

- The event loop types a view's columns from its governed build

#### freshness

- An abandoned logical slot is dropped at start; the kafka signal on a database source is received
- A load-protected table is refreshed only in its off-peak window
- The signal change signal's receiver is a webhook

#### graphql

- A view column named like another type's join is not counted as one (#265)

#### launcher

- Starting a named demo stops every other demo's stores first

#### mcp

- The glossary, data product, metric and proposal tools read the model store

#### mv

- An aggregate is answered from a view that pre-aggregates its table, re-aggregated exactly
- /data/sql is answered from materialized views through the one pipeline

#### polly

- Cap every model call's output, and search the catalog before saying there is no tool
- Claim nothing beside the call that does it, explain a failure only from its error
- Never show the text the model writes beside a tool call
- Rows with every file, an answer from the last round, and a bake-off that resumes
- The last round carries no tools, and the built-in tables say whose record they are
- A blank final reply ends with a note, and a page opens besides the answer
- The last round is told to answer, and neither a late call nor a written one stands

#### search

- Each read of a search table is read under its own arguments

#### site

- Every page carries the home page's navigation, with a test that keeps them in step

#### tour

- A named demo's tour ends on a choice: the Deep Dives, or the demo's own page

#### vector

- A local embedding model is used by one request at a time
- A local model's version is read once the model is fetched

#### views

- A view named in a string literal is not expanded

## v0.1.0-alpha.484

Released 2026-10-14.

### Changes

#### demos

- A demo template is landed when its source tables are, not its views
- A sandbox is shown its own demo's example queries and tour
- A sandbox's visitor sees what the demo shows its admin, and holds the demo's own roles

#### freshness

- A debezium table is kept current by its stream; native is refused where nothing receives it
- A PostgreSQL table on the native signal follows its database's logical replication

#### polly

- Keep narration apart from answers, require graph relationships, confirm only what results show
- Draw graphs in the chat and hand over results as files

#### replica

- A table's preflight check runs in its replica build, over the rows it streams
- A checked build's abort and quarantine are the event loop's own events

## v0.1.0-alpha.483

Released 2026-10-14.

### Changes

#### core

- The host file lock works on Windows

#### cypher

- Two variables' same-named properties are two columns
- Two variables' same-named properties are two columns

#### demo

- The sonnets named demo, and a demo's setup.yaml and extras
- The weblogs columns' descriptions load whole
- The sonnets tour, its integration test and its CI lane
- The sonnets echo network returns its IN edges, so sonnets are drawn joined

#### demos

- Each published demo is a bundle published to GHCR and pulled where it runs
- A bundle build's seeding run reads its demo's logs, and hands back what the stores wrote

#### elasticsearch

- A table registered from a native search

#### graph

- graph-model holds no browser storage, so graph-render builds

#### guard

- A join on a view's constant column relates along the view's relationship
- A constant a view reads from a view it reads is its own
- Mark the views the governed expansion inlines too
- A view's mark reaches every branch of its union

#### mv

- Every view build and a stale view's read go through the one pipeline

#### org-runtime

- A retired org that owns its engine closes it

#### registration

- A table its native query produces is not listed from its source

#### sandbox

- The sandbox tier owns the demo sandboxes' DuckDB files
- The cloud control plane runs the sandbox tier as its own single-worker service
- Demo templates, opening a sandbox from one, its limits, and its reaper
- A template is ready when every table has a landed replica, and ready hooks run then
- Proven on a local test instance; the fixes the proof found
- A signed-in person opens their own named sandbox of a demo
- The ordinary API refuses a sandbox by name; a visitor lands a source of their own
- /demos/<name> opens a demo sandbox, and its welcome names every limit it runs under
- A demo is seeded when the release is built, and a deployment runs none of its sources

#### security

- A sandbox org's sources reach only its demo's own destinations and public addresses
- A sandbox org connects to the address its check resolved; what cannot be pinned is refused

#### sources

- Two creates of one source id at once -- one is created, the other refused by name

#### tour

- Demo tours tell the scenario, how it fits, and one answer across surfaces
- A step's anchor wait notices a mark set on an element already there
- The weblogs payoff is SQL and REST over the demo's views
- The weblogs track's summary names the answer it shows (SQL and REST), not Polly's

#### types

- An instant is timestamptz, carried as UTC with its zone
- An interval is read as the duration it is, its months kept

#### ui

- Register Table offers an Elasticsearch native search, as a MongoDB pipeline
- The IR vocabulary has timestamptz, an instant

## v0.1.0-alpha.482

Released 2026-10-14.

### Features

#### API & Integration

- GraphQL DB-backed fields used as nested paths must expose root-query controls (`limit`, `offset`, `where`, `order_by`, `distinct_on`) and apply them during SQL compilation.

#### Admin Configuration

- Metadata export admin surface: an Admin tab that configures the per-org export target (provider, endpoint, credentials, reconcile schedule), runs a connection health check against the live catalog, triggers an on-demand full reconcile, and shows the last publish outcome including the per-asset errors a partial publish returns.
- Provisa supports configuring custom AI/LLM endpoints reachable over either the OpenAI-compatible or Anthropic-compatible wire protocol.

#### Admin UI

- Hover tooltips on domain groups, table nodes, and column items display their descriptions.
- The ERD modal provides download buttons for exporting the current diagram as SVG, PNG, or JSON.

#### Aggregate & Group-by Queries

- A group-by is ordered by its keys and its aggregates.
    - The weblogs demo opens the GraphQL explorer on its example queries

#### Approvals

- A relationship request is decided by the domains it touches.
- A creation request of any type -- relationship, view, table, source or webhook -- is carried out only through its approvals, and carrying it out creates what it asks for.

#### Authentication

- The break-glass superuser of can sign in from a browser under any auth provider.

#### Authorization

- No organization can be left with zero org_admins by an ordinary administrative act.
- A user may delete their own Provisa account.
- A user can never change their own role in an org.
- An org id is validated on creation and immutable thereafter.

#### Branded API Sources

- A Google Workspace or Microsoft 365 source reads, beside mail, the calendars and To Do / Google Tasks of its accounts, and writes their events, attendees and tasks.

#### Cache

- Per-user-class staleness tolerance as a table attribute.
    - createSource judges the definition first, then the id

#### Change Data Capture

- A Debezium topic encoded in Avro with a schema registry is read as its rows.

#### Client Access

- A role is the one the request runs as, on every data route, and a catalog is listed for the caller it is listed to.

#### Column-Level Masking

- Masking has a consistent form.

#### Commands

- A command can be implemented by a Provisa SQL statement with typed arguments (implementation kind statement): the statement is governed and run through the one pipeline under the caller's rights like any statement, its arguments bound as values, never spliced.

#### Control Plane & Deployment

- Schema clustering (`provisa/schema_clusters.py`): uses networkx Louvain community detection to group registered tables into semantic clusters (l1/l2/l3 cluster labels).

#### Data Catalog Integration

- Premium-gated metadata export: the metadata export connector is an enterprise/premium tier entitlement, extending.
- New DataProduct entity, domain-scoped: id, domain_id (required FK — a data product has exactly one owning domain), name, owner (person accountable for this product, distinct from Domain.steward), description.
    - createDataProduct refuses an existing id; an edit saves through updateDataProduct
- New bigquery_dataplex.py MetadataExport adapter, the BigQuery counterpart to's snowflake_horizon.py: populates BigQuery Dataplex catalog entries and registers each DataProduct as a BigQuery Analytics Hub listing, backed by a dataset containing the product's member tables.
- The Data Product detail panel shows a computed, read-only "Lineage" section rendering the same interactive LineageDag graph visualization used on the Lineage page ("model / lineage"), scoped to a subgraph of the whole federation-wide column lineage graph (GET /admin/lineage/federation, no domains filter, so cross-domain ancestor chains are never severed): [SUPERSEDED by 2026-10-03 -- draws contributors in lanes -1, -2... by longest upstream path, so the subgraph is the full upstream ancestry plus one hop downstream.

#### Data Discovery

- Provisa shall document and expose the HTML crawler capability from the underlying Calcite file adapter (org.apache.calcite.adapter.file.converters.HtmlCrawler) as a first-class, general-purpose source-discovery method for registering sources that expose only HTML index pages with linked data files (CSV, Parquet, etc.).

#### Data Governance

- Tag-scoped RLS rules (follow-on to and existing table/domain-scoped RLS/041/402): an RLS rule may attach to a tag; at compile time it resolves to all tables carrying that tag and its predicate is AND-ed with any table- and domain-scoped predicates (most-restrictive-wins, no precedence tiers; multiple matching tags each contribute AND-ed predicates).
    - A row filter attaches to a tag and applies to every table carrying it
    - The tag rule's table count is its field's hint, as the form rules ask

#### Data Quality Sources

- A DATA PROFILER is a source type, registered and used the way the data-quality checker sources are.
    - A source that owns no replica is never promoted or rebuilt
    - A source that owns no replica is no landed node of the event loop

#### Data Residency

- Data residency (the rule in force is the SIMPLE RULE amendment at the end). [SUPERSEDED by the SIMPLE RULE amendment below, 2026-10-02 -- the maintainer reduced residency to regions, the row and column rules, and a region on a table for whole-table copies.

#### Demo Provisioning

- `start-ui-install.sh --demo` accepts an optional named demo argument: `--demo` alone selects the standard demo (unchanged behavior), and `--demo <name>` (e.g. `--demo perf`) selects a named demo variant with its own data/source setup, spliced into config the same way the existing `--source=<name>` mechanism splices in demo/sources/<name>/fragment.yaml. [SUPERSEDED by 2026-09-24 -- named-demo tooling moved from scripts/bench-data/ to demo/named/perf/, the fixed layout below.
    - The weblogs named demo, a web shop's access and database logs joined to its tables

#### Domains

- A domain is deleted only when nothing refers to it, and the operator is shown everything that does.

#### DuckDB Connectors

- The pg engine should gain a PgDuckdbMotherDuckConnector (Mechanism.ATTACH_RW) using pg_duckdb's own FOREIGN DATA WRAPPER duckdb TYPE 'motherduck' SERVER + USER MAPPING (token) mechanism, confirmed present in pg_duckdb's own source (src/pgduckdb_fdw.cpp's FdwType::MD, test/pycheck/motherduck_test.py) — pg_duckdb can live-attach a MotherDuck-hosted DuckDB database today, [SUPERSEDED by amendment, 2026-10-03 -- PgDuckdbMotherDuckConnector exists and is registered (provisa/federation/connector_duckdb.py:713-772, provisa/federation/engine.py:698).
    - The Postgres engine reads the table pg_duckdb's sync creates, in the schema of its naming
    - Wait for pg_duckdb's sync to settle; both MotherDuck e2es run in the warehouse lane

#### Engine Streaming Terminals

- Warehouse federation runtimes (Snowflake, Databricks, BigQuery, MSSQL, ClickHouse) must implement genuinely streaming `run_sync` terminals using their respective server-side chunk APIs.

#### Enterprise Sources

- Salesforce is a source type.
- Cloud inventory is a source type.
- ServiceNow is a source type.

#### Environments

- An organization runs its governed model in more than one environment -- a dev environment, a test environment, a staging environment, whatever it names -- without becoming more than one organization.
- An environment is physically a schema of its own.
    - A name the organization already has is refused as taken, not as invalid
- Copying an environment carries the governed model and nothing else, and what it carries is stated as an allow-list rather than an exclusion list, so a table added to the org schema later does not travel by default.
- Copying into an environment that already exists is a merge, not a replacement.
- Where an environment points is a per-environment fact that no copy ever supplies.
- Every environment other than production owns stores of its own, because a non-prod environment needs data that is neither a read of production nor absent.
- An environment populates a table from its own model when no source holds one.
- An environment can be protected, and a merge into a protected environment waits for an approval by someone other than the person who requested it. prod is protected when the organization has more than one member; any environment can be protected by an org_admin.
- An environment name is bounded, and so is the number of them. makes an environment a schema of its own, so a free-form name is a schema name and an unbounded count is unbounded schemas: the short-lived per-developer environments an org actually creates -- dev-alice, dev-1482-refund-fix -- accumulate until nothing reaps them.
- Every environment has a repository, and the repository is a PROJECTION of the environment, never an authority over it.
- The exclusion of bindings and secrets from what an environment carries is an exclusion of COLUMNS, and it cannot reach inside one.
- The serialized model is a DIRECTORY OF FILES, one file per entity, and never a single document.
- Authority over a model is scoped to an ENVIRONMENT, and the ordinary way to acquire it is to create one.
- An organization's environments come in TWO KINDS, and the difference is who made them.
    - A capped PostgreSQL source's DuckDB pool holds its share of the cap and waits
- A DEVELOPER IS ALWAYS LIMITED BY DOMAIN MEMBERSHIP.
- EVERY MUTATION THAT NAMES A DOMAIN MUST BE GATED ON IT, AND EVERY MUTATION THAT OUGHT TO NAME ONE MUST NAME ONE. makes a role's domain_access the limit on what a member may change; a limit is only real where it is checked, and today the check runs in two places.
    - Assigning or removing a tag is checked against its target's domains
    - Saving a metric is checked against the domains its expression reads
    - createRole refuses an existing id; a role's edit saves through updateRole
- THE BROWSER MUST BE ABLE TO SAY WHICH ENVIRONMENT IT IS READING, AND EVERY REQUEST IT MAKES MUST SAY THE SAME ONE. makes the environment a request-scoped choice carried in ``x-provisa-env``; until now nothing in the UI set it, so every screen read prod and the branch was reachable only from curl.
- THE ORG'S ENVIRONMENTS MUST BE ADMINISTRABLE FROM THE ADMIN UI, AND ITS REPOSITORY MUST BE READABLE THERE.
- THE CHOICE CALLS BASE-OR-BRANCH MUST BE PRESENTED AS "INHERIT CONNECTIONS", AND MUST DEFAULT TO OFF.
- What a person may do to DATA inside an environment is what their ROLES say, and an environment never overrides it.
- A merge may END the environment it came from.
- Because every model change commits, an environment can be MOVED ALONG ITS OWN HISTORY rather than edited back by hand.
- A BRANCH SAYS WHETHER IT HOLDS WORK THE REMOTE DOES NOT, and an operator can send it or end it.
    - An org's environments are served once the org is ready on this node
    - The org is readied after the guard authorizes, never for a refused caller
- UPDATING LOCAL FROM THE REMOTE IS AN APPLY, not a ref write.
- THERE IS ONE VERB AND IT IS "APPLY A SHA".
- WHEN THE TARGET BRANCH IS GOVERNED BY PULL REQUESTS, REVIEW IS ASKED FOR ON THE HOST.
- A MERGE THAT OVERWRITES SOMEBODY ELSE'S WORK SAYS SO.
- A PULL SAYS WHAT IT OVERWROTE, AND A REFUSED PULL SAYS WHAT COLLIDED.
- A NODE WHOSE PROJECTION DOES NOT HOLD THE COMMIT STILL LISTS ITS ENVIRONMENTS.
- A synthetic dataset is a model object that fills an environment with generated data shaped like the estate it is drawn from, at a chosen scale, so tests run over larger volumes, or smaller ones, with similar processing characteristics.
- Every environment other than production has one data mode, chosen when it is created and changeable afterwards: Inherit, Unbound, Test (fake) or Test (synthetic).
- Changing the domain of a registered table or view requires the caller to hold the registering right in the domain it is in AND in the domain it is going to.

#### Feature

- A Kaggle source's token is resolved via provisa/core/secrets.py resolve_secrets (${env:KAGGLE_API_TOKEN} token pattern), never a raw os.environ read.
- An end-user-facing script (scripts/install-pg-ext.sh or similar) that stages provisa_pg_ext's bundled FDW/extension binaries into an OPERATOR-SUPPLIED, external Postgres instance — the same manual sequence performed live this session (pip install provisa-pg-ext; docker cp the platform-matched lib/*.so + share/extension/* files into the target's pg_config --pkglibdir/--sharedir; ALTER SYSTEM SET shared_preload_libraries for pg_duckdb; restart; CREATE EXTENSION).

#### Federation Engine

- SaaS runs ONE engine architecture on one GKE cluster.
- An isolated engine idles to zero and wakes on traffic, so the org pays for compute it uses rather than 730 node-hours a month.
- The shared engine is one multi-tenant Trino deployment on the GKE cluster, serving every Starter org from a single cluster whose node pool grows as customers sign up.
- The cold-shard wake is reconciled with the executor's retry budget by ORDERING, not by widening the budget.

#### Federation Engine Abstraction

- Pgwire auth must be a pluggable provider interface selected at launch (trust | local | oidc), superseding today's fixed MD5/cleartext wiring while keeping trust/cleartext as the baseline.

#### Federation Engines

- MotherDuck is a federation engine, the production counterpart of the embedded DuckDB engine: an organization that chooses it has its replicas kept in a database of its own MotherDuck account and its governed SQL run there, in the same DuckDB dialect it runs in on the embedded engine, so what was built and checked on local DuckDB in development runs unchanged in production.
    - MotherDuck is an engine -- the DuckDB engine with its store in MotherDuck
    - A MotherDuck store's token reference is resolved at use; complete

#### File & Lake Sources

- File connector sources accept a directory glob pattern to enumerate CSV files.
- The pg engine's snowflake/databricks/bigquery source types should be reachable as a live, zero-copy ATTACH_R via each warehouse's Iceberg REST catalog (Snowflake Iceberg Tables' catalog integration or SYSTEM$GET_ICEBERG_TABLE_INFORMATION, Databricks Unity Catalog's Iceberg REST endpoint / UniForm, BigQuery BigLake Metastore), instead of only Mechanism.DIRECT (native driver, materialize-required).

#### File Sources

- A files source may declare an HTML crawl, and Wikipedia is a source type carried by it.

#### Form Layout

- Every form in the UI is laid out by one shared form layout, and a field is as wide as what it holds, not as wide as the form.
    - A tick with a (?) takes no withAsterisk; the e2e specs add a source through the type picker

#### Governance Column Visibility

- The admin API answers a caller with the catalog that caller may see, as every data surface does.

#### Graph Query

- A junction table is declarable as a first-class Cypher relationship, and its own columns are that relationship's attributes.

#### HTTPS/TLS Configuration

- GCP/Docker cluster deployment must serve all endpoints over HTTPS with TLS encryption.

#### Helm Auth Configuration

- Helm chart deployment MUST NOT require Firebase.

#### Infrastructure

- Helm chart for production Kubernetes: horizontal Trino worker scaling, resource groups, HPA autoscaling.

#### Large Result Redirect & CTAS

- HTTP-addressable local materialization.
    - A large result with no object store lands in the org's folder again, served to its owner
- Per-username access scoping on served redirect files.
- Age-based reaping of local redirect files.
- Extend engine-native ctas_redirect beyond Trino to all object-store-capable engines.
- Sink-tier selection rule. ctas_redirect targets the engine's native object-store sink when a reachable object store is configured (PROVISA_REDIRECT_ENDPOINT + credentials); otherwise it falls back to Provisa's local_dir + HTTP-serve.
- Buffered transports (GraphQL, JSON:API, Bolt) surface materialize/CTAS handles via protocol-native side-channels; streaming transports (pgwire streaming, Flight SQL, airport) opt out (deliver=None).

#### Materialization Store

- Delta fetch for materialization_store REPLICA incremental refresh: an INCREMENTAL RELOAD strategy for datasets whose federation strategy is MATERIALIZED — data is landed/cached, so full re-pull is the cost delta avoids.
- Write-surface isolation.
    - A table its query produces is not listed from its source
    - A csv or parquet source floored to its replica builds it from the file
    - The file reader is a floored file source's only; any other keeps the engine's in-place copy
    - A source with no listing keeps the columns its registration supplies
- A replica is indexed as its table is used: its declared primary key, enforced as the key, and the columns its declared relationships join on -- the foreign key of each relationship whose source is the table, the target column of one whose target it is when that column is not the key, and both foreign keys of a junction table a relationship traverses.
    - A replica carries its key and its join columns' indexes, built after it lands
    - A landing's index plan reads the model through its own store

#### Model Propagation

- A model or governance change reaches every worker and every instance.

#### Multi-Method Authentication

- Login page surfaces multiple simultaneous authentication providers (Google, GitHub, email/password), advertised by the server as a list.

#### Object Deletion

- One rule governs the deletion of every kind of object.

#### OpenTelemetry Instrumentation

- Lean tracing by default, detailed tracing in a debug mode.

#### Operator Settings

- Every operator setting has a UI surface.

#### Org Identity & Subdomain Addressing

- The subdomain `{org}.provisa.dev` is the org identity.
- The subdomain never authorizes — it only names the org.

#### Org Selection

- Under multitenancy a request acts in the org it names, and there is no implied org.

#### Performance Benchmark

- Randomized workload benchmark with tuning knobs.
    - The sizing and tuning guide, workload sizing, and the worker sweep in the report
    - The guide counts its cores in the singular and points at the models below
    - The report reads a replica run's idle.json where the run writes it, and its TTL from the run
    - Read the server's CPU from another host through server_cpu_agent.py
    - The three-device optimistic benchmark harness and terraform/perf
    - cross-source joins under each replication setting as a knob; engine as a sweep dimension
    - The three-device harness ready to run: its contract, device 1's Bolt port, a dry run
    - terraform/perf: Spot by default, idle shutdown, and a startup script that leaves no hand steps
    - The three-device benchmark as one command: apply, wait for ready, run, copy back, destroy

#### Process Roles

- Process roles.

#### Query Cost Control & Monetization

- Hard query-cost caps as a monetization gate: each org tier enforces ceilings on query cost (CPU time, peak memory, bytes scanned, execution time) AND on OUTPUT ROWS returned.

#### Query Governance

- No code path returns query or action-invocation rows without a role bound to them.
- A read that a role's row limit cut short says so.

#### Regions

- Regions -- separate clusters on one shared model.

#### Registration & Governance

- NL-assisted table candidate discovery for registration.

#### Release Integrity

- A release is made only by the Release: cut workflow, run by hand on main with the version.

#### Replication

- Replication is bounded, single and survivable.

#### Requirements Taxonomy

- A feature layer sits above the requirements, because the requirements are too detailed to explain the product. docs/arch/features.yaml lists the customer-facing features, each with a name, its section, a visibility (feature, quality, or internal) and an audience (consumer, modeler, admin or operator; none for an internal feature), told in a few short conversational paragraphs, one concept each.
    - A feature layer above the requirements

#### Result Handling & Streaming

- Engine-agnostic query results implement a ResultStream Protocol (column_names, column_types, batches(), iter_rows(), rows); two implementations separate fully-materialized QueryResult (bounded metadata/catalog paths) from lazy StreamingQueryResult (row batches, once-consumed iterator, stateless for shared-pool SaaS deployment).

#### Row-level materialization

- A registered table may opt in (row_materialize, per-table, never a global engine mode) to a row-level, query-driven cache: an individual row is fetched from the live source and upserted into a landed replica strictly when a query's compiled plan resolves a concrete primary-key equality/IN bound against that table — never eagerly, never a background pre-fetch of a key nothing has queried.

#### SaaS Billing

- Pro is sold as three fixed sizes -- S (4 vCPU / 32GB), M (8/64), L (16/128) -- expressed as the node pool machine type and the pod requests/limits of the org's engine, each a plan-fixed constant rather than a control the org adjusts, since each plan is a fixed setting and orgs do not tune their own entitlements.
- A Starter org signs itself up with a credit card and can answer, without asking anyone, what it owes right now and when the card will be charged.

#### Security

- A SECRETS SERVICE, WITH PROVISA'S OWN STORE AS THE ONE THAT IS ALWAYS THERE. ${provider:reference} already names a provider, and a registry already exists to hold more than one -- [SUPERSEDED by amendment, 2026-10-03 -- Before-state narrative; the secrets registry now registers five backends and ${secret:...} resolves through the configured one.
- ADMIN / SECRETS: NAMES GO IN, VALUES NEVER COME BACK OUT.
- A SECRET BELONGS TO SOMEONE, AND WHO IT BELONGS TO IS PART OF ITS ADDRESS.
- A tag definition carries a Sensitive data option, and a column carrying any tag with that option set is a sensitive column.
- A standard data_steward role is seeded in every organisation: the owner of a domain's governance.

#### Semantic Interchange (Apache Ossie)

- The model export offers a dbt sources file (sources.yml) written by Provisa directly, for dbt projects that do not use the semantic layer and so cannot load the semantic manifest of.

#### Session

- A browser session's stored bearer is cleared only when the identity provider says the credential is dead (signed out, revoked, or a refresh rejected for the credential itself).

#### Source Connectors

- MongoDB sources can optionally use MongoDB's native change streams ($changeStream) to achieve near-real-time freshness for materialized and cached data, instead of relying solely on TTL-based polling refresh.
- A table on a MongoDB source can be registered from an aggregation pipeline instead of a collection.
- Amazon Athena is a source type.
    - Ported onto main: an array parameter's GraphQL argument stays a list; main's later tests take a native array as JSON
- Azure Cosmos DB for NoSQL is a source type (cosmosdb): an account endpoint, a database, and either the account key (a secret reference) or a Microsoft Entra service principal (tenant, client id, client secret as a secret reference), each set on the Sources form.
- Qdrant is a source type.
- Node is a source type.
- A MongoDB source can be reached by a connection string, so a MongoDB Atlas cluster can be registered.
- A query command can run a MongoDB aggregation pipeline whose output has no stable shape (implementation kind source_query).
- Python is a source type, the Python counterpart of the Node connector, on the same language-neutral worker protocol.
- A statement whose tables all belong to one Qdrant source routes DIRECT to Qdrant, as any single-source statement routes to its source: the governed statement is lowered to Qdrant's API.

#### Source Registration

- A file-based source (DuckDB, SQLite, CSV and Parquet: the sources whose path names a file) can be given its file by uploading it.
    - MotherDuck on the Sources form, and the file-source and MotherDuck docs

#### State Store

- The state store.

#### Table Registration

- A table declares its parameters: the values a caller passes to the source to read the table.
    - Ported onto main: an array parameter stays repeated of its element type; the landing fixture's columns carry embedding
    - A parameter column is named _nf_<name>; only the context's parameters are native arguments
    - A refusal names each missing parameter once

#### Tenancy Architecture

- Org is the canonical tenancy subject in Provisa; "tenant" terminology is retired.

#### Testing

- The fabric e2e test (provisa-ui/e2e/source-to-query-cloud-warehouse.spec.ts) was skipped on a "[28000]... system update...

#### UI

- Every results grid -- the SQL explorer's results, the admin reports and the governed table viewer, which share one grid -- filters each column Excel-style, typed by the column's type, beyond today's case-insensitive contains.
- Every admin page that lists items (sources, tables, security roles and rules, relationships, views, commands, metrics, data products, team, requests and the like) presents its list in one style, the style of the Register Tables page -- the same list component, header row, row height, spacing, typography, action placement, selection and expand behaviour, empty state and loading state.
- The product tour is a short core tour followed by a menu of topics.

#### UI & Design Patterns

- On a list page a row's detail opens in a right-hand panel beside the list, not under the row.
- The head of a detail panel is pinned: the item's name, then its actions.
- An item's detail is divided into sections shown as top-level tabs, not as one scrolling form with expanding sections.
- The column editor is four tabs: Naming, Type and keys, Access, Testing.
- Creating an object is short.
- The explorers are outside the form and detail-panel rules: the pages at /query, /graph, /sql, /jsonapi, /openapi, /explore and /lineage are a different experience and keep their own layout.
- The application has one tooltip style: the style of the ERD icon button on the Tables page.

#### Vector Search

- A source's native vector capability is detected when its driver connects, at boot and when the source is registered (executor.pool.SourcePool.add): what its own SQL computes a cosine_similarity search with.
- A `cosine_similarity(column, query)` function is available in Provisa SQL (and so in Cypher, which compiles to it).
- A table served from its replica is the fallback for a vector search: where the engine reads the replica through its store's own SQL, the replica holds an embedding column as a vector with an HNSW index for cosine distance.
    - An embedding column is exempt from the JSON rule end to end
- A replica's vector index is as fresh as the replica: it is built with each replica build and swapped in with it, and the DuckDB engine re-indexes its copy whenever the store changes.
- Embedding columns are subject to the full Provisa governance stack: row filters, domain boundary rules, and sensitivity tiers.
- Query-time vectorization must be supported: when a similarity search is expressed with a text string rather than a raw vector, Provisa calls the declared embedding model to generate the query vector before executing the search.
- Column masking does not apply to embedding columns — a vector cannot be partially masked and remain semantically meaningful.
- embed(model, text) is a function of Provisa SQL that returns the embedding of text by a model from the registry, its dimensions those of the model.

#### Write Admission

- One write admission.

### Changes

#### admin

- A numeric size no numeric can have is refused with a code, naming the column
- A REST role or user create whose id or username is taken is refused by name
- A REST role create finds an existing role as the router's other checks do
- A REST role create judges the definition first, then the id

#### api

- A binary value is written to JSON as \\x and hex

#### askamerica

- Trino reads an AskAmerica source live through its PostgreSQL connector, once proven

#### auth

- A token name one of the owner's live tokens in the org has is refused

#### cache

- The response-cache opt-in in HTTP request headers on every HTTP surface
- A Flight cache hit types each registered column as its miss does
- A plan answered from the cache carries its statement's result shape

#### catalog

- The type a catalog lists for a column is the type a read of it returns

#### commands

- A create on a command or webhook name that exists is refused; an edit saves through its PUT

#### compiler

- Two relationships named for one GraphQL field are refused at the schema build, naming both
- A command named for a GraphQL root field another command or a table already is, is refused at the build
- Two sources' tables of one schema and name each lower to their own on the DIRECT route

#### cypher

- A write on a compiled surface is routed as a write, to its source's driver
- A hot API table reads through Cypher and SQL *

#### demo

- No demo's domain in another demo or org: shelter is the standard demo config's, not a seed

#### discovery

- Foreign keys are read by one PostgreSQL query, for every source that speaks its wire protocol
- A bundle-served source's tables are listed by its server as soon as it listens

#### domains

- createDomain refuses an existing id by name, and the add form says so

#### duckdb

- A deleted source's attaches go with it; a replica copy lists no other catalog

#### federation

- A source registered at runtime carries its live-read cap to the attach

#### glossary

- PostgreSQL admits every glossary edge type, so a config's DERIVED_FROM edge no longer stops boot

#### graph

- The explorer draws the first "max nodes" rows and says so over the canvas
- A drawn read is never redirected and is cut at max nodes counted as distinct nodes
- The page draws a node result up to max nodes; the setting is uncapped, 300 by default
- A redraw lays a collapsed group's neighbours around its supernode where it was dragged
- A drop onto a result keeps the result's own ORDER BY, SKIP and LIMIT

#### graphql

- An aggregate field carries the row type's name for its column
- A group-by is ordered by its keys and its aggregates

#### install

- NixOS hosts are told the settings they need, and the Linux download starts on stock NixOS

#### join-guard

- A scalar subquery over a derived table is a value, not a cross join

#### json

- A read of a natively nested column is the backend's own to-JSON expression
- A replica lands a natively nested column as JSON the source or engine produces
- Registration refuses another type for a nested column; GraphQL lists from the attributes; refusals by code
- The hidden attributes in the authoritative DDL and every locale; exact JSON text in the container tests
- gRPC carries a nested column as a JSON string; decimal list elements are strings; binary elements read as the scalar does
- PostgreSQL hands over finite floats, Trino keeps a timestamp's microseconds

#### materialization

- A TTL of 0 is 0 and reads live; a small answer inlined, a large one in a scratch table
- A gRPC remote query's TTL is the first one set, never 300 by itself

#### metrics

- upsertMetric becomes createMetric and updateMetric; a create refuses an existing name

#### model

- A registration stores a numeric's size in one spelling and refuses an impossible one

#### motherduck

- MotherDuck in place on the DuckDB engine; hybrid through the shared connection
- The tour counts 72 source types with MotherDuck in

#### native

- The native launchers run an embedded PostgreSQL control plane

#### oracle

- A CLOB or BLOB is read as its value

#### polly

- Prompt caching on every model call, a usage event per turn, the price table, and the model bake-off
- A Cypher statement is checked before it reaches the Graph page, and Polly sets the page's view controls

#### reads

- The row stream reads each column as its registered type
- Only a result column that is a registered column is typed by the model
- A value that is not its column's registered type is a read refusal with a code
- Flight's buffered answers read each registered column as its registered type
- An Airport scan reads each registered column as its registered type
- An engine's Arrow stream reads each registered column as its registered type
- An undeclared numeric is cast to double by its source, in the governed statement
- A read's shape types each column on its own
- A decimal with no reported size is floating point; its type depends on no row
- A registered table whose columns are not known leaves its columns underived
- A column the statement states is floating point is typed with or without rows
- A published name differing from its physical column only in case is lowered (issue #140)

#### registration

- A native array, struct or map registers as json with its depth, element type and native type
- A type spelling only its platform has registers as its IR name

#### relationships

- A save ends in success or a refusal by name, never a spinner
- upsertRelationship becomes createRelationship and updateRelationship; ids and GraphQL aliases are refused by name when taken

#### roles

- A held role with no data surface is no member of a meta-role
- One rule for a role with no data surface in a meta-role

#### schema

- Every enum CHECK admits the same values in both schemas and the code

#### server

- /setup/status answers when every data thread is busy; a refusal logs what holds them

#### settings

- Polly's price table is edited as a table

#### site

- A live demos page, one card per published named demo
- The Sources page's spelled-out connector counts come from SOURCE_TYPES
- A Live demos link in every page's navigation

#### sources

- A rename onto another source's id is refused by name; onto its own id it changes nothing
- createSource refuses an existing id; updateSource provisions the source on the bound engine again
- A remote schema's refresh hint stays open while the refresh runs

#### sqlserver

- The listing statements bind their schema; a value with no placeholder is refused

#### synthetic

- A fixed pool holds as many distinct values as it declares, spread over its range

#### tables

- A column alias is unique within its table, and so is each column's GraphQL field

#### tags

- upsertTag becomes createTag and updateTag; a create refuses an existing id

#### tour

- A named demo tells its own story first; the weblogs demo's track
- Deep dives are offered only where the org has what they show; a step's opener waits for what it opens
- A read of what the org has that a store reset cut short is read again; a failed one does not leave the tour preparing

#### types

- A numeric column's precision and scale have one stored spelling, one writer, one reader
- A decimal's precision and scale reach the model from what the engine reports
- Oracle's NUMBER is a numeric, sized or not
- Every Oracle type registers as a type every reader knows

#### ui

- A domain new since the last visit stays checked after a reload
- A numeric column's precision and scale are set beside its type
- Ported onto main: the numeric size inputs sit in main's column type tab; a reusable control under the form layout guard
- Browser state is saved per control plane and org
- A statement with its own LIMIT runs as written; the SQL page hides the sample controls for it
- The graph explorer says when a result went to a file, instead of drawing nothing
- A busy flag set before an await is cleared in a finally; refusals are said, not shown as success
- A deployment started as no named demo has no demo track
- The tour starts when it is started twice at once; a registered table opens by the id it was given
- A table edit saves only the table settings that changed
- The GraphQL explorer keeps its introspected schema in memory, not in sessionStorage
- Schema discovery's columns are clickable in the source's detail panel
- Open in SQL runs and shows the handed statement on a page it opens

#### weblogs

- Customers in four sales regions; short unique customer and product names

#### writes

- An INSERT's target takes no alias, so its column list survives

#### General

- A server's shutdown closes every connection it opened, also after its config was re-applied
- The engine-state poll is answered beside the health probes and never queues behind itself
- The swap lane's exasol case -- an edited source keeps its certificate pin, nvarchar is text, a stored sqlite path is resolved where it is read
- A single aggregate root answers in the data envelope; three tests' fakes and seeds catch up
- A checker's result table registers without a source listing; a held role with no data surface adds nothing

## v0.1.0-alpha.481

Released 2026-10-13.

### Features

#### Source Connectors

- Logs is a source type that turns log files into tables.
    - Shared log-parser library, core formats, multi-line records, header-declared columns
    - Logs source -- files by glob and format, read on across rotations, kept in place
    - The Logs source form, its preview, settings strings, and preset families by module
    - A record of several entries is a row per entry, keyed by _entry
    - Files in UTF-16 by their byte-order mark, a hook for binary formats, python-evtx
    - Source counts with Logs and Qdrant in (69), and the form's long hints as help
    - Amazon log presets
    - Microsoft log presets
    - Google log presets
    - Web server and proxy log presets
    - Database and runtime log presets
    - Windows Event Log (.evtx) preset
    - Container and Linux log presets
    - Network security monitor log presets
    - embed(model, text), evaluated by Provisa; a registered model's version
    - main's form of the evtx record end, for alpha.481's merge

### Changes

#### codesource

- The worker sandbox and egress proxy; Node part 4b
- A lockfile given beside a package reference
- Node and Python sources' @table functions are tables; part 5
- A code table with no parameters is read whole, as a replica reads it
- The Linux sandbox allows socketpair(), which a Python host's event loop needs

#### commands

- A command implemented by a Provisa SQL statement
- A statement command's read panel shows its statement
- A statement command's contract, derived at every build; broken; its write in lineage
- Each statement command run leaves its provenance record

#### compiler

- An array parameter takes a list

#### cosmosdb

- A hierarchical partition key has one parameter per level

#### dq

- A table's Quality tab lists the checkers whose contracts scan it

#### graphql

- similar: {column, text | vector} and _similarity on every table with an embedding column

#### grpc

- An array parameter is a repeated field of {Type}Params

#### image

- Canvas 3.2.3, which publishes a linux-arm64 prebuild

#### limits

- A scheduled trigger's run has its own request timeout

#### openapi

- An operation's JSON body declared without a schema is one untyped `body`
- A GET without a response schema is a table whose columns the steward declares

#### org-files

- One data folder shared by every node
- A node releases its mount of an org folder when it shuts down

#### pgwire

- Each connector server keeps its launcher state in its own run directory

#### pipeline

- An INSERT... SELECT reading another source is read, then written to its target

#### python

- A Python source's functions read and served; part P1
- CPython and uv pinned; PyPI indexes are package registries; part P2a
- A Python source's code fetched and its dependencies installed; part P2b

#### qdrant

- Qdrant as a source -- collections and searches
- A text query is embedded through the vector module as it now stands
- A live-only source type, run in Qdrant and written there
- An INSERT's aliased target names its columns; a search table is the engine's without asking Qdrant

#### replicas

- A Google Workspace source's mail replicas are kept in place, as Microsoft 365's are

#### scheduler

- A scheduled trigger calls one registered command, audited as the trigger

#### servicenow

- A ServiceNow instance is a source type, read through its own server
- A ServiceNow table may be bound to one of the instance's import sets
- The instance's own APIs and their OpenAPI documents are read from it
- A companion OpenAPI source's document is assembled from the instance
- The companion OpenAPI source follows its ServiceNow source
- The ServiceNow source page has an APIs section
- The pgwire-servicenow bundle comes from engine-v0.109.7
- The pgwire-servicenow bundle comes from engine-v0.110.0

#### settings

- Each connector's bundled server folder is an operator setting

#### sources

- Upload a file-based source's file, read every location, refuse locked writes
- Read a table's source path with its type, not from the runtime's map
- File paths are written relative to the org's folder

#### synthetic

- A table with no generated rows is refused as that before the API stage

#### ui

- Register Table lets a steward declare an OpenAPI table's columns
- A source's panel is in sections, and lists its tables
- Deployment settings cards fold as their groups do
- One collapsible, one look, each panel opens as it was left
- The code source form's long explanations are help, behind a (?)

#### vector

- cosine_similarity through the one pipeline: governed, bound, lowered per terminal
- A served table's columns carry their embedding declaration
- A replica's HNSW index is the fallback for a vector search
- A PostgreSQL replica holds an embedding as REAL[], indexed through its vector cast
- Every statement that embedded names its models in its audit row, not only a cut one

## v0.1.0-alpha.480

Released 2026-10-12.

### Features

#### MCP & AI Integration

- The external MCP server reaches the graph surface as the UI does. run_cypher runs Cypher under the caller's role through the pipeline every Cypher surface uses and answers its rows and the graph they hold as Cytoscape elements (nodes and edges with the graph page's ids and only the properties the role is served). render_graph draws those elements as the graph page draws them and answers a PNG as MCP image content -- the page's own Cytoscape stylesheet and its force (fcose) or hierarchy (breadthfirst) layout, or the ERD's ELK layout, on the page's light background by default or its dark one when the caller passes theme=dark.

### Changes

#### admin

- A row rule naming no role or an unknown role is refused with a message
- A table save checks the caller's right in the table's current domain

#### api

- No requirement id in what the API package says to a user or to the assistant
- A request sees one build of a role's surface, never the schema of one and the context of another

#### athena

- Amazon Athena is a source type, reached through its own API

#### audit

- The query audit log names each table a statement read, as it was then

#### codesource

- One worker for every code source; Node part 4

#### compiler

- Govern a view's SQL as part of the one semantic statement

#### compiler,rest,jsonapi

- A parameterized table's aggregate and group-by take its parameters; params are keyed by parameter name

#### core

- No requirement id in what the core package says to a user

#### cosmosdb

- Azure Cosmos DB for NoSQL as a source
- A container table follows its change feed
- Register a Cosmos DB source and its tables in the UI

#### cypher

- An embedded object of an unregistered type is a node property; a registered reference stays an edge
- A declared object column is returned as a map on every engine

#### databricks

- Read a Databricks source in place from Unity Catalog, by the steward's choice

#### dq

- Checker scans accumulate in the control plane, read in place

#### drafts

- A draft's record carries the writes its source takes, so its preview builds

#### duckdb

- A sorted page of a Postgres-attached relation holds its rows, not only the NULL-key ones

#### events

- A table that inherits its source's TTL is polled at that TTL (#209)

#### export

- The governed catalog downloads as a dbt sources file

#### federation

- Changes to several landed tables are applied together
- A group of changes removes rows named by part of their key
- A read gated on freshness waits for a first build that is still filling its replica
- DuckDB reads Fabric Warehouse and Synapse SQL in place over TDS, signed in with Entra

#### freshness

- A probe change signal states the cache TTL its probe is asked on (#212)

#### google-workspace

- One read of a mailbox gives every message table
- A mail table's probe asks Gmail whether the mailbox changed
- A source reads the organisation's mailboxes with its service account
- A recipient's position counts from 1, and an attachment always has an id
- The organisation's key is read from its own vault, whoever calls
- The service account's key is a field that keeps what was typed
- A mailbox's approval is read from the state store, not the source
- A label that vanishes is skipped, and a mailbox is judged unreadable only at its profile
- A read waits out Google's throttle as long as the operator set, and says so
- A Gmail mailbox's mail lands a part at a time and is kept in place

#### graphql_remote

- A column's object type and list flag are stored, so a reload names the same references

#### grpc

- Each organisation is served its own gRPC service, as its model stands
- Reflection describes a caller the service of its role
- A role's service is what it may call
- A role's service calls what its Query message lists
- A Timestamp column is answered with the class of the organisation's own Timestamp
- A table's parameters are a {Type}Params message on its request

#### i18n

- A mail platform's refusals are said in the reader's language
- translation-memory entries written under the wrong key are under the key the tool reads
- Translation memory keys of the scan-interval strings name their locale file

#### install

- The Linux AppImage's first launch finds the payload it carries
- A question the AppImage's first launch asks is not part of its answer
- What an install starts names no path outside the install (#201)

#### mail

- Both mail kinds can be checked for changes, so a probing signal on them is taken
- An organisation that only reads its Google mailboxes enters no OAuth client
- A mail platform's client secret is resolved in its own organisation's vault, whoever calls
- The field-named refusal is its own function, beside the resolver the gate already has
- An owner's approval is sign-in state, kept in the organisation's state store
- A replica's read waits out a throttle as long as the operator allows, and says it is waiting
- A mail table is kept by key and stamps each row with when it landed
- A pass that keeps a mail source's replicas in place, a unit at a time
- A Microsoft 365 source's replicas are kept in place, readable while they fill
- A read in units skips a folder removed mid-read, and cached answers are dropped as parts land
- calendars, events and tasks of Google Workspace and Microsoft 365, read and written

#### mcp

- run_cypher answers a Cypher query's graph as Cytoscape elements; render_graph hands back the UI's layout to draw it
- render_graph draws the graph as the UI's graph page does, as a PNG, with Node in the image

#### microsoft-365

- One listing of a mailbox gives every table that comes from its messages
- A source reads the organisation's mailboxes with the organisation's own credential
- A group's members are listed with the header and count Graph requires
- Everyone in the directory is its members, not its guests
- A refused listing says which permissions the client's token carries
- A mailbox is read as delta rounds, and a completed build keeps where it reached
- The check for changes says unchanged only when Graph ends the round with nothing
- A folder the mailbox does not have is absent, and never makes the mailbox unreadable
- One mailbox never has more than Microsoft's four requests in flight from this process
- A mailbox's messages are read as units that land together
- Only a replica's build stamps its rows; a live fetch gives the reader's columns
- The four-request cap counts by the mailbox a reader reads, not by its address
- A source may hold nothing received before a date, as a Google source may
- With a date, reading past old mail costs a line a message, not the message

#### mongodb

- Reach a MongoDB source by a connection string
- Tables registered from an aggregation pipeline
- Query commands that run an aggregation pipeline
- The change-feed listener connects as every other reach does

#### node

- Package registries are an organisation setting with its own admin page
- A Node source's code is fetched pinned, hashed and installed once, its runtime fetched pinned and checked
- A Node bundle's tables, commands and streams are read from its declarations

#### ossie

- The export and import use the document shape Ossie has now (#205)
- An imported field that is a computation is named, not proposed as a column (#205)

#### otel

- A collector that cannot be reached is one line, and one more when it is back
- Traces and logs that cannot be sent are reported as metrics are, by one shared piece

#### pg-engine

- A materialized view on the Postgres engine has its schema

#### pgwire

- The SQL plane offers only the columns a remote GraphQL table's relation holds

#### profiler

- A profile reads only the columns its table's relation holds
- Read a temporal column as its recorded type (#238)

#### release

- Release notes generated from the range between two tags
- A commit reverted before the release is left out of its notes, with its revert
- A revert must name the commit it undoes; the hand-written pair is excluded by name

#### replicas

- Several replicas can be built from one read of their source
- A runner builds the replicas of one read in one job
- A group table is always built by the group read; a failed read removes every build table
- One reader for a group's tables; a table's own reason survives a failed read
- The wait before a failed build is tried again is at least a second
- A probing table's replica is rebuilt when its probe says so, not every TTL (#210)
- A copy its probe found unchanged is current as of the probe (#211)
- A source that could not keep where its read reached says so on the replica
- A server that read its records before another completed the build does not ask for it again

#### replication

- A build says as many things of its copy as it has to say

#### rest,jsonapi

- A table's parameters are read from ?params=, and filter values travel as variables

#### roles

- A model rebuild does not take a meta-role from under a request acting as it

#### schema

- The build's wait is a column of the replica state in the DDL too

#### secrets

- The Kaggle token and the Sheets credentials are fields that hold what was typed
- A secret of an organisation the platform does not hold is refused as not found

#### seed

- A boot view whose columns moved is rebuilt, not refused

#### shutdown

- A second stop signal cannot deadlock the main thread on the deadline expiry (#237)

#### site

- Privacy statement covers license registration, Resend and email sign-in
- The site's source picker shows AskAmerica's bundled logo, and Google Workspace's mark

#### start

- A native demo names no OTel exporter endpoint
- A demo names no MinIO or OTel receiver, and the Docker-demo lines are gone
- The perf bench names its own OTel receiver; a demo start runs no docker compose down

#### state

- An organisation's API sources and endpoints belong to its runtime

#### synthetic

- Read a temporal column as its recorded type in the closeness sample (#238)

#### tables

- A table's Preview and Profile are read as their caller, and a draft can be previewed by those who release it
- The viewer of a draft filters, sorts, groups and pages -- the server writes each statement
- A draft is not refused its preview for how its source is reached
- A draft's preview lands its data the way any read does
- A preview whose copy is still landing says so, in the role's own time
- A draft view is previewed as a view in service is read
- A draft view is previewed as a view in service is read

#### ui

- The Microsoft 365 form's second shape, the mailboxes a source reads for an organisation
- A mail platform's entry has a switch for reading the organisation's mailboxes
- The Microsoft 365 entry says what the administrator grants for organisation mailboxes
- A column's filter shows one filter icon, and its button takes the text box's background
- A column with a filter applied shows a filled filter icon, not a coloured button
- The Microsoft redirect help says where a localhost address works and that organisation sources use none
- The register form's "+ Table" button is as wide as its label
- The register-table form ends in Save and Cancel
- The source form ends in Save and Cancel, when creating as when editing
- The Replicate option's help says what a Hot entry does
- A Google mail source chooses to check for changes before it is re-read
- Replicate's -1 option reads "Live if possible", and its help says each option once
- A source's Cache TTL is sent with the source's own save
- One shared form layout -- fields flow in columns and identifiers get a section of their own
- One form footer -- actions at the start of the bottom line, as wide as their labels
- The source form flows in columns, with the source's ID and type set apart at the top
- The OpenAPI source fields flow in columns
- The SPARQL source fields flow in columns
- The cloud-ops source fields flow in columns
- The Iceberg catalog fields flow in columns
- The Salesforce source fields flow in columns
- The websocket and RSS source fields flow in columns
- The Wikipedia source fields flow in columns
- The data-profiler source fields flow in columns
- The Kaggle source fields flow in columns
- The register-table form flows in columns, with what names the table set apart at the top
- The Google Workspace source fields flow in columns
- The source's load-management fields flow in columns
- The Microsoft 365 source fields flow in columns
- A table that will be a replica states its Cache TTL when it is registered (#208)
- A refused save shows the reader's wording of the refusal, and a source's Cache TTL is tested at the submit (#208)
- A Google Workspace source may read the organisation's mailboxes
- An explanation sits below its field or behind a (?), never between label and control
- The source form reads as rows of aligned fields, and is never cut off
- An action at the end of a field sits on the line of the field's control
- A results grid's column names and filter row stay at the top while its rows scroll
- A credential field shows again what it holds
- A Draft box among a table's actions, and a draft's Preview that works
- A draft's Preview is the full viewer, read through the admin preview
- A group of fields can take a line to itself, and a section or nested layout takes the full row
- The register-table form reads as rows of aligned fields
- The table edit form and its sections follow the form rules
- One help icon in every form, and the required mark right after the label text
- One Save and one Cancel for every form, with a spinner while saving
- The register-table form shows "Columns" only when there are columns
- "Freshness Query Guarantee", and notes out of labels, in the source and register-table forms
- A mail source for the organization keeps Check at the end of "Which mailboxes"
- A native dropdown in a form looks and sits exactly like the others
- The table edit form reads as rows -- fields, then every tick, then the sections
- Live delivery and incremental reload are ticks with the table's other ticks
- A table that is replicating says so, with a ring that shows how far the build has got
- A field's help is its description, not part of its name
- Admin > Email -- a mail platform is entered in rows of sized fields
- Admin > Email -- the mail Provisa sends is set in rows of sized fields
- A mail source's form offers what the organisation's entry can do, and opens on it
- The replicating ring says when the build is waiting out its source's throttle
- A mail replica says it is partial and how many mailboxes have been read
- The incremental-reload tick reads "Incremental reload"
- Admin > Email -- every scope to authorize is readable, and Port is a short field
- The register-table form keeps its five identity fields together
- The columns table of the register-table form no longer repeats its headers in every row
- Admin > Email -- a mail platform asks first what it is for, and shows only those fields
- The top navigation fits a laptop-width window
- Admin > Deployment settings -- every setting is a sized field with its explanation behind a (?)
- The settings cards of Admin > Federation, Domains, Cache and Maintenance are rows of sized fields
- Admin > Federation -- the engine is chosen and configured in rows of sized fields
- Admin > Security > Posture -- the mode is a sized field and the save is the shared Save
- Admin > Security > Authentication -- the provider is configured in rows of sized fields
- Admin > Maintenance -- the banner form is laid out by the shared form layout
- Admin > Cache -- the storage settings of each tab are rows of sized fields
- Admin > Security > Encryption -- the provider is a sized form with the shared Save
- Admin > Org Engine -- an engine of your own is entered in rows of sized fields
- Admin > Org Secrets -- the Org Key panel uses the shared form layout
- Admin > Org Secrets and Your Secrets -- "+ Add secret" is above the list and the dialog ends Save, Cancel
- Admin > Tags -- "+ Add tag" opens a form that ends Save, Cancel
- Admin > Security > Local Users -- "+ Create user" above the list opens a form that ends Save, Cancel
- A form whose first action is not a save keeps that action first, before the shared Cancel
- Admin > Orgs -- the organization and invite forms open from their button and end with their action and Cancel
- Admin > Scheduler -- "+ Add task" opens a form that starts with Identity and ends Save, Cancel
- Admin > Email -- a browser does not fill a mail platform's client or key
- The source form's cache tick reads "Result Cache Allowed"
- The Uniques bar carries the same (?) as every form
- Admin > Observability -- the tracing settings are rows of sized fields with the shared Save and Cancel
- Admin > Export -- the catalog connection is entered in rows of sized fields
- Admin > Import -- the upload line and the mapping rows use the shared form layout
- Admin > Reports -- the add-report dialog starts with Identity and ends with the shared Save and Cancel
- The replicating ring measures a build that lands a mailbox at a time by its mailboxes
- Admin > AI Models -- keys and model assignments are rows of sized fields with the shared Save
- The replicating ring turns until the first mailbox is read to its end
- The Gmail source form says what a search costs once one is typed
- Admin > Billing -- a plan's button is as wide as its words and the change dialog ends Change plan, Cancel
- Admin > Domains -- "+ Add Domain" above the list opens a labelled form that ends Save, Cancel
- Admin > Cache > Materialized Store -- "+ View" is at the start of its row, above the list
- The platform administrator's welcome dialog ends with its action first, at the start of the row
- Admin > Observability > Debug tracing -- both rows use the shared form layout
- The table form's Column Presets row is named, sized fields with Add at its end
- The shared confirmation dialog ends Confirm, Cancel at the start of its row
- The guided-tour prompt ends Start tour, Maybe later at the start of its row
- The add-relationship form is one layout that starts with Identity and ends Save, Cancel
- The junction-table panel of a relationship is two rows of sized fields
- The data product form's panels hold sized fields and the form ends with the shared Save and Cancel
- A data product's custom properties are rows of key, value and Remove
- Products -- "+ Data Product" hides while its form is open and the delete dialog ends Delete, Cancel
- The command form's fields flow in rows of sized boxes
- Commands -- "+ Command" opens a form that starts with Identity and ends Save, Cancel
- Security -- the role and row-rule forms open from their button and end Save, Cancel
- The guided tour closes the new-role form with the form's Cancel
- Admin asks before it deletes a domain, an organization role or a scheduled task
- A list with a resizable detail panel on its right
- Tables -- the selected table opens in a detail panel on the right
- A role, an RLS rule and a relationship are deleted only on confirm
- The column editor shows a column's attributes on three tabs, with its full definition on the name
- Polly opens narrower, and its resize is one shared mechanism
- Tables -- the detail panel has a pinned action bar, expands, holds Preview, and gives way to nothing but itself
- The detail panel opens at 60% of its row, not of the window
- A source read only on schedule is a Replicate choice, not a tick beside it
- Admin > Email -- Microsoft's "own mailbox" tick is on and fixed while the organization's is on
- Admin > Deployment settings -- a tick that needs a restart says so beside it
- Admin > Federation -- an engine's secret is typed into a masked box
- Tables -- a table's detail shows its columns on the same three tabs as the editor
- Tables -- a create form in the panel is titled for what it is
- A table read only on schedule is a Replicate choice; one off-peak window control
- Admin > Email -- Microsoft's "own mailbox" tick is on and fixed while the organization's is on
- Admin > Deployment settings -- a tick that needs a restart says so beside it
- Admin > Federation -- an engine's secret is typed into a masked box
- Admin > Environments -- the Synthetic data tab offers the environments that exist
- The lineage page and the sandbox sign-in, notice and sign-out are translated
- Relationships -- a relationship opens in the right-hand panel
- The off-peak window's label is a field label like its neighbours'
- Tables -- the new-model form's Dimensions label matches its other labels
- The Sources page shows a source's detail in a panel at the right of the list
- A form open in a detail panel has its Save and Cancel in the panel's head
- Security -- a role or an RLS rule opens in the right-hand panel
- Metrics -- a metric opens in the right-hand panel
- The Commands page shows a command's detail in a panel at the right of its lists
- Relationships -- the list keeps its columns beside the panel
- A new view is created by a short step and opens in edit; its definition is edited in the panel
- "+" asks only for what a relationship, a role or a metric needs to exist
- The profile dialog is on the shared form layout and no longer offers an email preference that nothing honours
- The Maintenance and Billing tabs and the command form's dataset columns are translated
- Billing -- the trial's and data transfer's prices are written the same in every language
- Polly's panel is translated
- Commands is a full-height page, a new command is asked its domain, and the profile's Save stands clear of the table below it
- One tooltip -- the shared Tip, and HelpBubble rebuilt on its surface
- Every form field's (?) help is drawn by the one tooltip
- A table's column list has one tab bar of four, with Testing the fourth
- The Tables page's two confirmations put their action first, and its preview is one component
- The Schema Explorer's graph takes the app's fonts and colours
- A form's Save in a panel's head can name the form it submits
- Relationships, Security, Metrics -- Save and Cancel in the panel head
- Admin -- every tooltip on the admin tabs is the one tooltip
- The shared pieces, the nav bar, Polly and data products use the one tooltip
- The explorers use the one tooltip
- Sources -- the detail panel, the type picker and schema discovery use the one tooltip
- The explorers' last native hover titles use the one tooltip
- A tip inside a menu's or popover's trigger lets the trigger through; four more files converted
- A control's own click runs before its trigger's; the four hinted triggers are click-verified and guarded
- Every list fills the width it has, and three follow-ups
- Relationships and Metrics -- the detail panels' hints use the one tooltip
- Leaving a form in a detail panel with unsaved changes asks first
- Relationships -- a refused save keeps the form open and says why
- Security > RLS -- Save on a rule that lacks a field names what is missing
- A list's columns are capped and give up width before the list passes the window
- A detail panel holds no discard dialog until a leave is attempted
- Text drawn beside a badge or above a dimmed line is held like a cell of text
- A list's text with a space in it wraps at its spaces, however short
- A detail panel's head actions are borderless, one style, after a divider
- Local users -- a long username is cut on its expand button and shown whole in the hint
- A table's detail is six section tabs, the same in its read view and its edit form
- A table's Quality tab shows the Data Profiler, its contract and its uniques open
- The MongoDB host explanation is the field's help
- "+ Table" is a short step: what names the table, then its editor
- Sources -- Refresh Schema is an icon in the panel's head, beside the other actions
- A view's Load tab shows Refresh and Snapshot Schedule open, with no toggle
- Relationships -- the panel shows every value of a relationship, and a junction edge's Cypher type
- Synthetic data with no environment to hold a dataset offers "Create environment"
- Invalidate Cache is a table's head action in its detail panel, not a list column
- Relationships -- the domain filter reads the source and target domains, not an owner nothing sets
- The Sources form's Load Management panel opens flat, with no toggle
- Security › Roles -- the panel shows every value of a role, on the grid every panel uses
- The Commands edit form's lists are laid out as the shared form lays out a list
- Security › RLS Rules -- the panel shows every value of a rule; both Security heads name their actions in the shared hint
- runSql says a result landed in the results store, and fails loud on an answer with no columns
- Metrics -- the panel shows every value of a metric, under its form's labels, on the shared grid
- Commands -- a function's and a webhook's panels show every value, under the form's labels
- Glossary -- a term's panel shows its domains and its states beside what it edits
- Data Products -- a product's detail shows every value of it, its ID among them, under the form's labels
- "What's new" in the user menu shows the running release's notes
- Tables -- every hint on the page is the shared Tip; none is the library's or the browser's
- Amazon Athena in the source picker, with its form
- The form's column metadata type carries a column's path
- A table's Load and timeliness tab reads every setting it stores
- The source picker shows AskAmerica's own logo, bundled, in place of its lettered tile
- Preview, Profile and Policies are icon actions in a table's panel head
- A table's Query tab reads every setting it stores
- A table's Quality tab reads every setting it stores
- A files source's table reads its glob and source-file column on Identity
- Tour counts 66 source types; drop the guard exemption for a label the form no longer has
- A source's read view is its edit form, read
- The JSON:API Explorer takes a table's parameters
- Read views keep their values near their labels
- The JSON:API Explorer lists a table's parameters only under Parameters
- Deployment settings panels fold by their headers
- A grouped column is ordered the way it is sorted (#248)
- The read-policy explanation is the field's hint, per the form rules
- + Source opens the type picker first

#### views

- A view's inputs are in service for its readers
- A draft view keeps its build, and its steward's preview asks for it
- A view over a table its reader may read nothing of is refused naming it
- A materialized draft view's preview builds it on the Postgres engine
- A view stored by an engine with no catalog in its SQL is named without one
- A bitemporal view is read from its log on every read, its definition governed for the reader (#246)

#### General

- A registered parameter records whether its source requires it; Preview and Profile ask first (#204)
- An unrecorded parameter of a remote GraphQL table is required (#204)
- A mail source states its Cache TTL, and a refused table says where it is set (#208)
- A sentinel path is offered only where a source can have one
- A probing change signal on a mail source is refused until its check is wired
- No requirement id in what a user reads -- the catalogs and the direct refusals
- No requirement id in what the remaining packages say to a user; the guard has no list left
- A credential field keeps what was typed -- the product names no secret and writes no vault
- Table parameters, required by the source or a steward
- Profile and preview read as the roles the user acts as; a refusal is a 403

## v0.1.0-alpha.479

Released 2026-10-09.

### Features

#### Read Refusals

- A read that needs a table whose replica could not be built is refused, naming the table and the error the build recorded: HTTP 503 with code query.replica_build_failed and the table and reason as parameters, gRPC UNAVAILABLE, and the same message on the transports that carry only a message.

#### Role Assignments

- A multi-tenant deployment reads role assignments from Provisa, never from sign-in claims: a configuration that sets multitenancy with auth.assignments_source claims, stated or by default, does not load, the deployment does not start on it, and a settings change that would produce it is refused, each naming both settings and the value to use.

### Changes

#### api

- A float subclass in a response body is encoded as its number

#### api-source

- A throttled call waits as long as the remote asks
- An API source may sign in with a refresh token or as a Google service account
- A refresh-token exchange returns the issuer's replacement, and a client may state no secret
- An access token for a source whose refresh token the issuer replaces on use
- A sign-in on a deployment without identities stores its token with no actor

#### auth

- A multi-tenant deployment that reads assignments from sign-in claims does not start

#### catalog

- The catalog types a column by the product's own vocabulary; a nested column is JSON
- The role's catalog is served over HTTP, and the JDBC driver reads it there

#### catalog-cache

- One rule for every source kind -- column names are loaded lazily
- A source registered from a specification is indexed with its fields

#### config

- The default public address is where a local install's UI is served
- An empty public address is not stated, and the shipped configs default to the served one

#### demo

- The demo model lets the org's admin write a prospective adopter

#### deps

- strawberry-graphql 0.327.2 clears CVE-2026-107727 and CVE-2026-107728; feature file regenerated

#### google-workspace

- The settings a Google Workspace source is set up with
- Reading a mailbox through the Gmail API, and a message into the canonical facts
- A Google Workspace source is added from the picker and its mail tables registered
- A source is connected with the organisation's Google client, and its form asks nothing about sign-in

#### governance

- A column's scope is changed only with the right to change who is served it (#194)
- Only widening a column's scope needs the right to grant it (#194)

#### mail-platforms

- An organisation enters a mail platform's client once
- The vault keeps a client secret its platform entry names

#### microsoft-365

- A mailbox read through Microsoft Graph as the six canonical mail tables
- A message whose HTML body Graph will not give keeps its row
- Microsoft 365 is a source type with its six mail tables and its loader
- A Microsoft 365 source is connected with the organisation's client and read

#### openapi

- A success answer declared as 2XX gives the table its columns

#### reads

- A table whose replica cannot be built refuses the read by name, not as a server fault
- The Neo4j endpoint and the table profile answer a refused read as the other surfaces do

#### replication

- A failed replica build is retried with a growing wait, and never given up
- A build carries what its source says of the rows it read
- A completed build's note is recorded on the replica and shown beside its state

#### secrets

- Personal secrets are addressed only within an organisation the caller belongs to
- A central secrets service is read inside the organisation's own prefix
- A refused secret name is answered 400 with its code; the API source auth writer checks it

#### settings

- A retry ceiling below the interval is refused where settings are loaded too

#### source-sign-in

- A source is signed in to its issuer by a person's approval
- An issuer's addresses may depend on the source, and the refresh token is written under the refresh lock

#### sources

- The canonical mail, calendar and task tables as one module with its enum translator

#### sql

- /data/sql takes a statement's values apart from its text, and binds them
- A statement sent without values is governed by the call it always was

#### sql-explorer

- A column of a result that reports no types is typed from its values
- "filters apply to the rows loaded" follows what the server said, not the editor's text
- A value checklist over part of a result says so and takes a value typed by hand

#### ui

- The table editor opens for a registrar who is not shown governance
- The Google Workspace setup, and the page a source sign-in returns to
- The table viewer binds every value and quotes every identifier through one function (#198)
- The source picker finds Google Workspace by gmail, mail and email, and its tile names Gmail
- The Google Workspace setup shows only what it reads
- Admin › Email holds the organisation's mail platforms beside the mail Provisa sends
- Admin › Email names Microsoft 365 and labels its tenant setting

## History

### Phase A: Infrastructure
- Docker Compose setup (PostgreSQL + Trino), dev and prod overlay
- Test infrastructure: conftest.py, fixture factories, sample config
- Dockerfile for stateless Provisa container
- Trino coordinator config, PG connector, demo seed data

### Phase B: Config & Auto-Catalog
- YAML config loader with idempotent PG upsert
- Trino dynamic catalog API (auto-create/delete catalogs on source add/remove)
- Pluggable secrets provider (`${env:VAR}` syntax, extensible to Vault/K8s)
- Pydantic models: Source, Domain, Table, Column, Relationship, Role, RLSRule
- CRUD repositories for all config entities

### Phase C: Schema Generation
- GraphQL SDL generation from registration model + Trino INFORMATION_SCHEMA
- Per-role schema: domain-scoped visibility, column filtering
- Relationship fields (many-to-one as object, one-to-many as list)
- Root query fields with `where`, `order_by`, `limit`, `offset` arguments
- Trino type to GraphQL scalar mapping
- Auto-generated shortest unique names, regex rules, alias override

### Phase D: Query Compilation & Trino Execution
- GraphQL to PG-style SQL compiler (single SQL statement, no N+1)
- SQLGlot transpilation (PG SQL to Trino SQL)
- Nested relationship compilation via LEFT JOIN / subquery
- Parameterized queries (never interpolates values)
- JSON serializer: reconstruct nested GraphQL response from JOIN rows
- FastAPI app factory, `/data/graphql` and `/health` endpoints

### Phase E: Routing & Direct Execution
- Smart routing: single RDBMS source direct, multi-source via Trino
- SQLGlot transpilation to target dialects (PostgreSQL, MySQL, SQL Server, DuckDB, Snowflake, BigQuery)
- Connection pool per registered RDBMS source (configurable min/max)
- Steward route override hint

### Phase F: Security Layers
- RLS WHERE clause injection per role per table
- Schema visibility enforcement (unauthorized tables/columns excluded from SDL)
- Rights model with 8 independent capabilities
- Column stripping for unauthorized columns

### Phase G: Mutations
- INSERT/UPDATE/DELETE via GraphQL (`insert_<table>`, `update_<table>`, `delete_<table>`)
- Mutations always route direct to RDBMS (never Trino)
- RLS injected into UPDATE/DELETE WHERE clauses
- Write permission enforcement per column per role
- NoSQL and cross-source mutations rejected

### Phase H: Persisted Query Registry & Pre-Approval
- Query submission with developer metadata and business purpose
- Stable identifier on approval
- Approval ceiling enforcement (restrict within, reject exceed)
- Governance modes: registry-required vs pre-approved tables
- Deprecation with replacement pointer
- Registration changes flag affected entries for re-review

### Phase I: Output Formats & Arrow Flight
- Content negotiation: JSON, NDJSON, CSV, Parquet, Arrow IPC
- Arrow Flight gRPC endpoint (port 8815) with streaming record batches
- Flight SQL connector modes: `catalog` (metadata discovery), `approved` (persisted queries), default (full execution)
- Zaychik Flight SQL proxy integration for end-to-end Arrow streaming

### Phase J: Large Result Redirect
- S3-compatible blob storage redirect with presigned URLs
- Threshold-based conditional redirect
- Trino CTAS for Parquet/ORC (data never passes through Provisa)
- Multi-root query support (some fields inline, some redirected)
- Pre-approved tables cannot use redirect

### Phase K: Admin API (Strawberry)
- Strawberry GraphQL endpoint at `/admin/graphql`
- CRUD for sources, tables, relationships, roles, RLS rules
- Schema regeneration triggered on config changes
- Config download/upload (`GET/PUT /admin/config`)

### Phase L: Connection Pooling Hardening
- PgBouncer for PostgreSQL sources
- Driver-level pooling for non-PG RDBMS
- Per-source pool sizing configuration

### Phase M: Production Infrastructure
- Helm chart for Kubernetes deployment
- Trino StatefulSet with configurable workers, HPA autoscaling

### Phase N: UI
- React app (Vite + TypeScript) with role-driven rendering
- Capability-driven views: Sources, Tables, Relationships, Security, Query Development, Approval
- GraphiQL query editor with Provisa plugin (submit, compile, redirect controls)
- GraphQL Voyager schema explorer (iframe with CDN bundle)
- Confirmation dialogs for destructive actions
- Approval queue with rejection reasons

### Phase O: Query Result Caching
- Redis-backed query result cache
- Security-partitioned cache keys (role + RLS context)
- Cache invalidation on registration changes and mutations
- `X-Provisa-Cache: HIT|MISS` response headers with age

### Phase P: Materialized View Optimization
- Transparent SQL-level MV rewrite (invisible in GraphQL SDL)
- Join pattern matching with partial match support
- Scheduled background refresh via Trino CTAS
- Stale MV bypass (no silent stale data)
- Optional SDL exposure for MVs with computed semantics
- RLS applied on MV-backed queries

### Phase Q: Column-Level Masking
- Per-column per-role data masking at SQL level
- Mask types: regex (REGEXP_REPLACE), constant (literal/NULL/MAX/MIN), truncate (DATE_TRUNC)
- Type validation (regex only on strings, NULL only on nullable)
- Masking injected into SELECT projection; WHERE uses raw values

### Phase R: LLM Relationship Discovery
- Claude API-powered FK candidate suggestion
- Scope control: per-table, per-domain, cross-domain
- Candidate lifecycle: suggested, accepted, rejected, expired
- Sample data validation for high-confidence candidates
- Admin endpoints for discovery trigger, review, accept/reject

### Phase S: gRPC Query Endpoint
- Auto-generated `.proto` schemas from registration model (per role)
- gRPC server on port 50051 with server reflection
- Streaming queries (one message per row), unary mutations
- Full security pipeline (RLS, masking, sampling, governance)
- Proto files served at `GET /data/proto/{role_id}`

### Phase T: Documentation
- README with quick start, feature overview, supported sources
- Architecture guide with request pipeline and routing decision tree
- Configuration reference (all YAML sections)
- API reference (all HTTP, Flight, gRPC endpoints)
- Security model deep dive
- Source type reference

### Phase U: API Sources (REST, GraphQL, gRPC)
- Register API endpoints as data sources with auto-discovery
- OpenAPI spec parsing, GraphQL introspection, gRPC reflection
- PG cache with TTL (endpoint > source > global)
- Primitive columns native, complex objects as JSONB
- JSONB field promotion via PG generated columns
- Stale-while-revalidate caching strategy

### Phase V: Kafka Sources & Sink
- Kafka topics as read-only tables via Trino Kafka connector
- Schema Registry integration (Avro, Protobuf, JSON Schema)
- Discriminator-based topic splitting (multiple types per physical topic)
- Default time window auto-injection (`default_window`)
- Query result publishing to Kafka topics (sink)

### Phase W: Authentication
- Pluggable auth providers: Firebase, Keycloak, OAuth 2.0/OIDC, simple (username/password)
- Superuser bootstrap access (works with any provider)
- JWT validation with JWKS rotation support
- Role mapping from identity claims to Provisa roles
- Login page with provider-specific UI

### Phase X: JDBC Arrow Flight Transport
- JDBC driver wired to Arrow Flight (`grpc://host:8815`) for streaming results
- Auto-detection with silent fallback to HTTP
- Batch-by-batch streaming (memory bounded to one record batch)
- Both `approved` and `catalog` modes supported

### Phase Y: Admin Page Global Features
- MV manager: list, enable/disable, manual refresh, error display
- Global cache controls: stats, purge all, purge by table
- System health panel: Trino, PG pool, Redis status
- Scheduled task overview with enable/disable toggles

### Phase Z: Per-Source & Per-Table Cache Configuration
- Hierarchical TTL resolution: table > source > global default
- `cache_enabled` toggle per source (disables all child tables)
- UI display of effective (resolved) TTL with inheritance chain
- Admin mutations: `updateSourceCache`, `updateTableCache`

### Phase AA: Quick Wins (AD1-AD2 only)
- **AD1 - Naming Convention**: `none`, `snake_case`, `camelCase`, `PascalCase` at global, source, and table level; explicit alias always wins
- **AD2 - OrderBy Alignment**: `{column: direction}` format with 6-value enum (`asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`); relationship ordering via JOIN
- Upsert mutations (`upsert_<table>`) via `INSERT ... ON CONFLICT DO UPDATE`
- `distinct_on` argument for root query fields
- Column presets: auto-inject values from headers, `now()`, or literals on insert/update
- Inherited roles with `parent_role_id` and capability flattening
- Scheduled triggers with cron expressions (APScheduler)
- Direct-route dialect expansion (ClickHouse, MariaDB, SingleStore, Redshift, Databricks, Hive, Druid, Exasol)
