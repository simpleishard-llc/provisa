# Ontology

The ontology is a living vocabulary over your data model. Every physical column resolves to a term, and columns that carry the same meaning share one term, however differently they spell it. Each term can hold a definition, typed relationships to other terms, a list of subject-matter experts, and tags such as `pii` that every column with that meaning carries.

It is a graph of concepts, their definitions and the relationships between them. Provisa maps it to the tables and columns that hold the values, which is what lets it answer questions about your data. A term is a draft until a steward approves it, and whether it reaches data is worked out from the graph. The ontology is separate from the metrics. A term says what a concept is, and a metric says how a number is computed.

That shared vocabulary connects business language to physical data. An AI client that knows "customer" names every column carrying a customer identifier doesn't have to guess which of `cust_id`, `customerId` and `CUSTOMER_KEY` is the right one. They all resolve to the same term, and the term carries the definition.

## Classes, properties and concepts

Every term has exactly one role, derived from what it grounds. You never set it.

| Role | Grounded in | Example |
| --- | --- | --- |
| **Class** | One or more tables or views. Its instances are their rows. | `customer`, grounding `customers` and `crm_contacts` |
| **Property** | Columns that are not keys. | `customer email`, holding `customers.email` |
| **Concept** | Nothing directly. It reaches data through its relationships. | `revenue`, with `PART_OF` edges from `order amount` and `refund amount` |

A term is one or the other. Provisa refuses to ground a table on a term that holds non-key columns, and refuses to move a non-key column onto a term grounded in tables. Each refusal names the term and what it already holds.

### Every keyed table proposes a Class

When a table with a primary key is saved, Provisa grounds it in a draft Class term named for the table's concept: `orders` proposes `order`, `order_lines` proposes `order line`. Tables of the same concept share one Class. A table without a primary key can't be a Class, and grounding one is refused, naming the table.

A grounding you make yourself, in the UI, in configuration or through Polly, is curated. Sync never moves it, and grounding a table on a curated term replaces its draft proposal. When a concept is already a Property with non-key columns, its tables get no proposal; the ontology lists them under **To review** instead.

### Keys belong to the Class

A primary key has no term of its own. Each of its columns, the parts of a composite key included, puts its reference on its table's Class.

A foreign key works the same way. Every column of a declared relationship's many side puts its reference on the target table's Class, whatever the column is called. `manager_id` on `employees`, pointing back at `employees`, lands on `employee`; the role "manager" lives on the relationship's name. A column with no declared relationship is a Property, even when its name matches a Class.

Provisa places key references by derivation alone, whenever a table syncs, a relationship changes, or a table's Class changes. You can't move a key column by hand, and the refusal names the column, its table and its Class. Ground a table on another term and its keys follow at once.

### Identifier columns a Class claims

A column with the identifier tag names an instance without being a declared key. `pets.name` is one: a pet's name identifies a pet, though two pets may share it. When a tagged column is neither a key nor a foreign key, any Class may claim it, from any table.

Where it lands decides what it is. In one of the Class's own tables, the claimed column is an identifier of the Class. In any other table it is a ref to the Class: `visits.pet_name`, claimed by `pet`, says which pet a visit is about. The edit form labels each one **Identifier** or **Identifier ref**.

To claim one, open the Class in the edit form and pick it under **Claim identifier columns**, which offers identifier-tagged columns only. **Move to term** beside an identifier column offers only Classes. Moving an untagged value column onto a Class is refused, naming the Class and its tables.

Remove the identifier tag and the column leaves the Class. A Property can then hold it.

### The same entity in several tables

Instances from different tables are distinct by default. Provisa derives same entity automatically for any relationship that is one-to-one, direct, identity kind, grounded on the same Class at both ends, and joined on a key of each table. You confirm the kind; the same-entity fact follows.

The Relationships detail shows same entity as a read-only derived property. It names the condition that is not met when a one-to-one relationship does not qualify, such as a different Class on one end or a kind other than identity.

A Class grounded in several tables where same-entity relationships don't connect them all is flagged under **To review** as *unlinked tables*.

### Closed entities and canonical sources

[Entity Resolution and Master Data](entity-resolution.md) explains what an entity is, the tables Provisa builds for it, how records match and how an external MDM fits in. The sections from here to [Golden records](#golden-records) are the reference for its settings.

An entity's hub row gathers the rows that describe one thing across its tables. A canonical source is a name or identifier grounding that you rank. The first ranked grounding linked to a hub row gives the row its display name and reference identifiers. With none ranked, the display name follows the entity's survivorship rule.

A role is shown a hub row's name only when it reads the source the name came from. Each build records that source. A hub built by an earlier version of Provisa keeps the sources that version recorded until the entity's next refresh, and upgrading does not start one. Refresh the entity after an upgrade to apply the current rules to its names.

An entity is **open** by default: any source's rows can mint a hub row. Switch on **Closed** and only the canonical sources mint hub rows. Every other source's rows link to a hub row from a canonical source, or are listed as unmatched.

[GLEIF and Wikidata](entities-gleif-wikidata.md) shows both registers set up as canonical sources of a company entity. An MDM's master table is set up [the same way](entity-resolution.md#use-the-mdms-names), and its crosswalk is translated into the [canonical MDM crosswalk table](entity-resolution.md#the-canonical-mdm-crosswalk-table).

### Identifier kinds and foreign keys

A grounding takes a role: name, identifier, alias or authoritative key. Any other column of a table the entity's Class grounds is an **Attribute**: its value is kept in the golden record and nothing is matched by it. **Leave out** does neither. Choosing Attribute again brings back a column that was left out. An identifier grounding also takes a kind, such as `lei` or `email_address`. Values of one kind match exactly across sources. Pick a known kind, or type a new one to create it. An integer column takes only a numeric code kind.

A column that is a foreign key to the entity's own hub row takes no role. The entity page lists it as a reference, through the relationship that carries the key.

### Alias columns

An alias grounding holds other names of the name in the same row. Each alias is normalized by the entity's name rules and matched like a name.

- A column of text arrays is read as a list: each element is one alias.
- A text column takes an optional separator. Each value is split on that exact text, each piece is trimmed, and empty pieces are dropped. With no separator, each value is one alias.

When a separate table pairs each alias with the name it stands for, use **Add alias list** in the entity's edit form instead. Pick the canonical column and the alias column, and optionally a score column with a cutoff. Its rows give aliases only and are never records of the entity.

### Alias suggestions

The **Alias review** tab of the Entities page lists names that may be other names of an entity, best score first. Provisa suggests them and applies none. They come from three places:

- a source row's name that fuzzy matching scored against another record's name;
- a name text scanning found that is close to a record's name, where its type [resolves against](#resolve-against) the entity;
- an alias the entity's alias columns map to two different names.

The score is the geometric mean of the signals behind the suggestion, so one weak signal pulls it down. Point at the score to see them.

**Accept** makes the name an alias of the canonical name you pick, as if you had typed it. The text scanner then looks for it too. **Decline** asks for a reason and makes it a name that never matches the entity anywhere, so it is not suggested again. To undo either, remove the name under the entity's aliases.

The stewards of the Entities domain decide the suggestions. A name seen only in domains you cannot read is counted and not shown.

### Entity settings

An entity is not a separate object. It is a term marked as an entity. Any term can be one, whether a Class, a Property or a Concept.

The term's entity settings hold the entity's kind, grounding roles, authoritative source, aliases and negative aliases, normalization rules, thresholds, and closed setting. They are stored and versioned with the term, exported with it, and carried with it into environment branches and demo bundles. In `config.yaml` they sit under the term's `entity:` key. Retiring or deleting a term takes its entity settings with it.

#### Resolved and keyed entities

A term becomes an entity once it has at least one name or identifier grounding. That is a **resolved** entity: Provisa matches records across sources on those values, one hub row per distinct real-world thing.

A **keyed** entity has no identifier. The steward names one source authoritative; its primary key becomes the entity's identity, one hub row per authoritative-source row, with no matching step across sources. Another source joins a keyed entity only through an identity relationship to the authoritative table, or through a name or identifier equal to one of its rows'. Keyed entities get entity edges from table relationships like any resolved entity.

Context Health counts keyed entities separately and never flags them as unresolved or suspicious.

### Golden records

Each entity has a golden record, `<entity>__golden`, in the Entities domain. It is a view of the hub and the values table, so it stores nothing and always shows their current rows. An attribute added to the entity becomes a column at the next refresh. If two of an entity's values would take the same column name, the entity gets no golden record until one of them is renamed, and the server log names the entity and the column.

Each source table of the entity has a relationship to the golden record through its domain's link table, and the hub has one on `hub_key`. Each is named for the view, such as `IS_COMPANY_GOLDEN`, and has a reverse. [Relationships to the golden record](entity-resolution.md#relationships-to-the-golden-record) shows them in a query.

A domain adopts an entity's records as golden records by materializing them as a view it owns. Open the entity, choose **Adopt as golden records** under **Golden records**, and give the adopting domain, the view's name and its refresh interval in seconds. Star schemas, products and reports in that domain use the view. Nothing is written back to the sources.

Both views have one row per entity record in service. Excluded and retired records are left out. Their columns are:

- `hub_key`, the record's key and the view's primary key;
- `display_name`;
- `aliases`, the normalized names its sources carry, joined by `; `;
- `sources`, the tables with a row matched to it, joined by `, `;
- one column per identifier kind, such as `lei`;
- one column per attribute, holding its surviving value;
- `authoritative_key`, for a keyed entity.

Every column is text. The columns of an adopted view are fixed when it is made, so an attribute added to the entity later is added to the view by editing it.

Adopting also relates the view to the entity's source tables and hub, both ways. The relationships are named for the view, with the domain's name in front when an entity or its golden record already uses the name. The entity's page lists the ones you can read.

The view records the choice: the entity it was made from, who made it and when, beside its refresh interval. The entity's page lists every view made from it and counts those in domains you cannot read. Editing the view keeps this record for as long as it stays materialized. In `config.yaml` it is the table's `golden_record:` key.

You need access to the Entities domain and the right to create a view in the adopting domain. The entity must have been refreshed at least once. A name already in use is refused.

### Text scanning

Provisa reads prose for entities. A statistical language model (spaCy) finds the names of people, organizations, places and other things in text, and each name becomes a row of a built-in entity such as **Person (from text)**. There is nothing to create first. You choose what happens to each type, and where the model runs.

Only tagged columns are read. Put the `natural_language` tag on a text column, or let the system do it for the `body` column of a library document table. A bare tag searches the column for every entity, glossary term and registered table and column name. `natural_language:customer,vendor` narrows it to the entities and terms you name.

#### Identifiers in text

If a record holds an identifier, such as an LEI, a CIK, a tax ID or a stock ticker, the scan links a text containing that identifier to the record. The text does not have to name the record. This needs no language model. It reads the columns you confirmed as identifiers of an entity.

Case, spaces and punctuation are ignored, so `94-2404110` and `942404110` are the same identifier. A CIK also matches without its leading zeros.

| Identifier | Matches |
| --- | --- |
| An email address, or eight or more characters mixing letters and digits, such as an LEI or a VAT number | Anywhere in the text |
| Digits alone, or a short code | Right after its kind: `CIK 320193`, `EIN: 94-2404110`, `DUNS 060704780` |
| A ticker, in capitals | Right after the word "ticker", an exchange or a dollar sign: `NASDAQ: AAPL`, `$AAPL` |

Provisa knows the usual names of the common kinds. A kind you name yourself goes by that name: a value of `supplier_code` matches after "supplier code".

An identifier that no record holds links to nothing and creates no record.

#### Keeping the text searchable

The same tag makes a column searchable by meaning. Provisa embeds its text in the background, starting when you put the tag on, and you can keep working while it runs. The table needs a primary key.

Every 15 minutes Provisa reads the rows that are new or changed. How it finds an edited row depends on what the table tells it:

| What the table has | Which edits are found |
| --- | --- |
| Change events that carry the row (Kafka, Debezium) | Each row the events name |
| A column tagged `nl_timestamp` | Each row with a later time in that column than the last one read |
| A watermark column and no `nl_timestamp` tag | Each row with a later time in the watermark column |
| None of these | None until a full check. New rows are still found, by their keys |

Put `nl_timestamp` on the column that says when a row's text last changed. It takes a date and time column (`timestamp` or `timestamptz`), and a table has at most one. Your application has to set the column at every edit: a text edited without a new time is found only by a full check. The tag affects embedding alone. The table's copy still refreshes by its watermark column.

A tagged column can be given another type later, by you or by its source. The tag stays, but the column no longer says when a text changed, so edits wait for a full check and the column's embedding status names the column. Give it a date and time type again, or move the tag.

A full check reads every text in the table and embeds what differs. Run it with the `provisa.check_embeddings` command and the table's id. To check a table regularly, create a trigger that calls the same command on the schedule you want.

Deleted rows are cleaned up separately, once a day, by comparing keys. A deleted row can therefore stay in the embeddings for up to a day. The same comparison finds any new row an earlier refresh missed. If the table cannot be read, or returns no text at all, nothing is removed and the column's status gives the reason. A row that your soft-delete column marks deleted loses its embedding sooner, at the first refresh that reads the change.

The settings are on the Entities page under **Text scanning**. Everyone who can reach the Entities domain can read them, and the organization's administrators save them.

#### Handling

Each type has a handling.

| Handling | What happens to a name the model finds |
| --- | --- |
| **Add** | It is added at once, marked as found by the model, and its mention links with the model's confidence. A name that could be one of several of your entities waits on the **Found names** tab instead. |
| **Review** | It waits on the **Found names** tab of the Entities page, with the expected choice suggested. |
| **Ignore** | No mention is kept. |

The handling applies to a name that matches nothing. A name that matches a row or an alias links to it without review.

Organization, person, place and product start on Add. Nationality or group, event, work of art, law and language start on Ignore. Dates, amounts and other numbers are never offered. A tag narrowed to some entities uses only the types whose text entity, or resolve-against entity, it names.

#### Resolve against

A type can also resolve against your table-based entities, listed in order. Organization against `company` is the usual case. A name that matches a value or alias of a listed entity links to its row. One name can be a row of several entities, such as a vet who is also a customer, and it links to each.

What happens to a name that matches none depends on the list:

| The list | Add | Review |
| --- | --- | --- |
| One entity, open | The name becomes a row of that entity | Waits, with that entity suggested |
| Several entities, at least one open | Waits, with no suggestion | Waits, with no suggestion |
| Empty, or every entity closed | The name becomes a row of the text entity | Waits, with the text entity suggested |

The order decides which entity is offered first in review. A type set to Ignore has nothing to resolve.

When you change a type to **Add**, or change its list, the next scan applies this table to the names no steward has decided, both those waiting and those added earlier. A change to **Review** sends back only the names that were added to the text entity and are now expected in another, or could be in several. A name a steward decided stays as decided.

#### Found names

The **Found names** tab lists every name found, those waiting first. A steward of the Entities domain selects names and chooses one of these:

| Choice | What the name becomes |
| --- | --- |
| **Accept suggestions** | What the **Resolves to** column suggests |
| **Add to…** | A row of each open entity you pick |
| **Alias of…** | Another name of an existing row, in a listed entity, open or closed, or in the text entity itself |
| **Keep as its type** | A row of the text entity |
| **Reject** | Nothing. It is not added again |

The decision holds for later documents: the next scan links the name's mentions, and so does every scan after it. A name already decided can be decided again. Making names of the text entity aliases of one another collapses the spellings of one person into one row.

A name added to an entity is shown only to readers who can read the text columns it came from.

#### Mentions

A row whose text was scanned is related to every entity record the text names. The row does not have to be an entity record itself: an inquiry whose message names a pet reaches that pet. The relationship goes through the domain's entity links table and appears on the Relationships page, marked generated. In Cypher it is `MENTIONS` from the row to the record, and `MENTIONED_IN` from the record back to every row that names it. When a domain has adopted the entity's golden records, the row reaches the adopted record the same way, so the domain sees its mentions without the Entities domain. The `score` of the match is a property of it.

When the rows are themselves records of an entity, such as documents, each mention also links the two records. That link is an entity edge of type `MENTIONS`, from the document to the record it names. It is served like the other entity edges: in SQL and GraphQL, in Cypher, and in the records graph. It carries where in the text the name is (`span`), how it is written there (`spelling`) and the `score` of the match.

`MENTIONS` is reserved. It comes from no table relationship and no term edge, and a mention never proposes a term edge.

#### Placement and budget

**Placement** says where the model runs. **Provisa server** runs it in the Provisa process. **Paired remote worker** places it on a worker.

**Budget** is the number of texts the scanner reads afresh in one cycle, a whole number of at least 1. Each cycle rotates through the tagged columns, so a large corpus is covered over several cycles. The budget starts at 200 for the server and 5000 for the remote worker.

**Minutes between scans** is how often a cycle starts, a whole number from 1 to 525600 (a year). It starts at 5. A new value takes effect when you save it, and changing it never causes text to be scanned again. The **Triggers** page lists the scan with its interval, when it last ran and how that ended, and when it runs next. It's read-only there: you change the interval here.

**Scan now**, on the Entities page, scans every tagged item at once, outside the budget. The status line beside it reports the scanner's progress.

A setting that names a value type, an unknown type, handling or placement, an entity that is not table-based, a budget below 1, or an interval outside its range is refused with the reason.

### Relationship kinds

Every registered relationship has a kind. Provisa suggests one from the relationship's cardinality. A steward confirms or changes it with the same right as the relationship itself.

| Kind | What it says | Inference |
| --- | --- | --- |
| **Identity** | The referencing column names the same thing as the referenced column. A crosswalk, an is-equal mapping, or a foreign key where the referencing row _is_ that entity. | Equivalence — symmetric and transitive. A chain of identity relationships names one thing. Query planning and natural language treat the join as one subject. |
| **Lookup** | Many-to-one onto the referenced table's key; the referenced row describes a value of the referencing row. A status-code table, a country reference table. | The referenced row's columns become attributes of the referencing entity; the join never multiplies rows. |
| **Hierarchical** | The one side is the parent and the many side is the child, whichever way the foreign key is declared. Many-to-many hierarchies are junction-backed. Every hierarchy is transitive and acyclic; many-to-one hierarchies are also single-parent. | Ancestors and descendants at any depth. A one-to-one relationship cannot be hierarchical and is refused. |
| **Related** | Two different things, with no structural implication beyond the edge. | Nothing beyond the join itself. |

Cardinality tells Provisa which kind to suggest. A one-to-one referencing column proposes identity, since the rows describe the same thing in two places. A many-to-one column, a self-join, and every junction or shared-dimension proposal suggest related or hierarchical. Discovery always proposes a kind; every existing relationship without one is given its suggested kind at startup, unconfirmed.

The kind checks run when you open Context Health and on a schedule. They look for relationships whose kind conflicts with the data: a lookup key that repeats or is missing, a hierarchy with cycles or a child with two parents in a many-to-one hierarchy, and table relationships named identically that disagree on kind. Each finding names the relationship.

#### Term edges proposed from relationship kinds

A hierarchical or lookup table relationship between two grounded tables proposes a glossary edge between their terms. The kind decides the type:

| Kind | Proposed edge |
| --- | --- |
| Hierarchical | `PART_OF` — the one-side term is the whole |
| Lookup | `VALID_VALUE_OF` |
| Related | None. The term's page lists the relationship itself |
| Identity | None — it resolves to one subject |

However many table relationships state the same pairing, the two terms share one edge of a type. A steward confirms or rejects the proposal on the term edge list; confirming records who decided and when. A steward never picks a term edge type for an individual table relationship. The kind does that.

`RELATED_TO` is for a person to state, or for an import to bring in. No table relationship proposes it.

#### Table relationships on a term's page

A term's **Relationships** section also lists the relationships its tables take part in, marked **From the data**. Each one shows its own name and the table or junction it comes from: `pet TREATED_BY vet, from pet_visits`. There is nothing to approve. You see a relationship when you may read every table behind it, the junction included.

#### Entity map

The entity map is the ERD in its **Entities** view. **View ERD** on the Entities page opens it, narrowed to an entity if one is open. The ERD on Tables, Relationships and Schema has the same **Tables** and **Entities** switch, and each page remembers its own choice.

Each entity is one box for all the tables whose rows are that entity, whatever source or domain they come from. The button on the box expands it to its tables and collapses it again. A table that only refers to an entity, such as an order holding a customer's key, stays a table, outlined and joined to the box by a dashed line. A table that belongs to no entity is drawn as usual.

Lines are the table relationships, drawn from the box and named as the relationship is. Several of one name between the same two boxes are one line with a count. A junction table is folded into its line, and choosing the line shows the junction and its columns. A term edge alone draws no line. You see only the tables you may read.

The map is the entity schema. To see one record, choose an entity and use **Find a record** in its panel, as [Find and check a record](entity-resolution.md#find-and-check-a-record) describes.

## How terms are derived

Provisa creates a draft term from every column name automatically, using a deterministic normalization rule: case folding, separator and camelCase tokenization, abbreviation expansion, and stripping of trailing proxy tokens.

**Abbreviation expansion** maps common enterprise shorthands to their full forms: `cust` → `customer`, `txn` → `transaction`, `qty` → `quantity` and so on. Both `id` and `key` expand to `identifier`. The table is fixed and cautious. Ambiguous shorthands like `st`, `min` and `no` stay as written, so nothing is guessed wrong.

**Proxy-token stripping** removes a trailing `identifier`, `code`, `index`, or `reference` token. A column named `cust_id` doesn't name the identifier itself; it names a customer through a surrogate value. Stripping the proxy lands both `cust_id` and `customerId` on the term `customer`. Only trailing tokens strip, and never the last remaining token, so a bare `id` column expands to `identifier` and stays there.

**Deduplication** is the point. The rule is deterministic, so `cust_id`, `customerId` and `CUSTOMER_KEY` all produce `customer`. Each column gets a reference on that one term, and curation has a single place to add the definition instead of three.

Key columns skip this rule. Their references go to a Class, as described above.

### Generic phrases

Some normalized phrases are too generic to be a concept on their own. A bare `name`, `date` or `identifier` column names an attribute of its table's concept, which doesn't exist apart from that table. Employees have names, and products have names, but they aren't the same thing.

When a phrase falls in the generic set and a table context is available, the term qualifies to `<table concept> <phrase>`: `employees.first_name` normalizes to `employee first name`.

The generic set covers attribute nouns (`name`, `date`, `status`, `type`, `amount`, `quantity`), audit-trail phrases (`created_at`, `modified_by`, `submitted_timestamp`), and a handful of others that appear on nearly every table.

### Terms follow the business name

A derived term follows the column's **business name**: its alias when the modeler set one, and its physical name otherwise. When `usr_nm` is aliased to `user name`, the derived term is `user name`, where expanding `usr_nm` might have given `user number`.

Aliasing a column is the stronger correction. An alias travels to every surface that reads the column (SQL, GraphQL, AI clients, the catalog), so the model describes itself correctly everywhere. Renaming the term fixes one catalog entry and leaves the column reading `usr_nm` for the next reader. Alias the column first, and rename the term only when the column name is right and the vocabulary isn't.

Re-aliasing a column re-derives its draft term, so the ontology follows the model and never asks for the same correction twice. Once a curator has added a definition, a relationship, an expert or a tag to a term, an alias edit leaves the column where it is, because that work is the curator's and it stays.

### Access-path table names

Some table names describe an access path instead of a concept: `user_by_name` is a user reached through a name lookup, and no separate kind of entity. When Provisa derives a table's concept, it cuts the name at the connective, so `user_by_name` becomes `user` and `orders_by_customer` becomes `order`.

Without the cut, `user_by_name` would propose a Class `user name` that collides with the real `users.name` attribute. The cut applies to table concepts only. In a column name, `by` is part of the compound noun, so `pet_by_name` and `pet_name` normalize to the same term, `pet name`.

## Why approval and grounding matter

AI and other automation find the data they operate on through the ontology, and they cite it. AI starts from a term a person approved. It follows a route down to data whose trust it can see, grounded or still waiting on an approval. It arrives at tables and columns it reads under its role's grants, row rules and masks. Every step of that route has a name AI can put in a citation.

So two facts about a term decide what AI can do with it. People set its **status**. Provisa computes its **grounding**. The page shows them as two separate chips, and you filter on each.

## Status

A person sets a term's status. It has one at a time.

| Status | Meaning | How it gets there |
| --- | --- | --- |
| **Draft** | Not yet approved. | Every derived term starts here, and so does every term you create. |
| **Approved** | A steward's choice: this is vocabulary to work with. | A steward approves it. Approval needs a definition. |
| **Deprecated** | On its way out. | A curator deprecates an approved term, or a curated term loses its last column. |
| **Retired** | Out of service, kept as a record. | A curator retires it and names a successor. |

A definition alone approves nothing. Approve a term once its definition says what the business means by it.

## Grounding

Grounding says whether a term reaches data. Nobody sets it. Provisa works it out from the term's relationships each time the graph changes.

A term's grounding looks down its own paths to data. A path runs from the term, over its relationships, to the first term that holds a column or a table, the term at the data end, which holds the binding. Only the terms strictly between the two ends count. The term itself never counts against its own grounding, and neither does anything above it.

| Grounding | Mark | Meaning |
| --- | --- | --- |
| **Grounded** | green ⏚ icon | Some path down has no draft term between the term and the data end. |
| **Grounded · via a draft** | muted ⏚ icon | Every path down has a draft term in between. Hover the icon: it reads "Reaches data, but only through terms not yet approved". |
| **Not grounded** | none | No path reaches data. |

The icon is the electrical-ground symbol. It sits beside **Grounding** in a term's panel, before the term's name in the graphs, and in the graph legend. While a term is open, the narrowed term list shows it after each Concept's name. A Class or Property holds data of its own, so the list leaves the icon off those. With no term open, the list's **Grounded to** column says it in words. A grounded term's hover text says how far it reaches, for example "Grounded: reaches data in 3 columns"; a screen reader reads the same words.

Some cases follow directly from the rule:

- A draft Concept you are drafting above an approved chain is grounded. Its status chip still says Draft, and the terms below it don't change.
- A term derived from a column is a draft at the data end. It never makes the chain above it pending.
- A draft term in the middle of the only path makes every term above it muted ⏚. Approving that one draft grounds them.
- A second path that is clean is enough. A draft beside it changes nothing.
- Deprecated and retired terms break the chain. A term whose only path ran through one stops being grounded, and its chips and filters say so.

## What AI sees {: #what-an-agent-sees }

The MCP term search, SPARQL's vocabulary and every other surface for AI show it the same slice of the ontology:

- an approved term on a path to data;
- a defined draft term on a path to data that holds at least one approved term, marked draft;
- an undefined term on such a path only as an anonymous hop, with no name or definition. Each hop stays distinct, so the shape of the route is unchanged.

Nothing else reaches AI. A chain with no approved term on it stays hidden, and so do terms that reach no data and deprecated or retired terms. People see every term on the Ontology page, with its status and its grounding.

Each search result carries the term's status and grounding, its columns and tables, its experts and its paths down to data. Every step on a path is a named term or an anonymous hop, and the data end lists what it is bound to. That route is what AI follows and cites.

### Deprecating a term

Deprecate an approved term when it is on its way out. You give a reason, which is required, and optionally a planned retirement date, today or later. On that date the scheduler retires it. A deprecated term breaks the chain through it from the moment you deprecate it, so the impact preview is worth reading first.

A term due for retirement that still holds columns or tables can't be retired by date, because only a successor can take them. It waits, and **To review** lists it as *retirement blocked* until you retire it with a successor.

A curated term that loses its last column is deprecated automatically and kept. It goes out of service, keeps the content its editors supplied, and comes back if the same column reappears. An uncurated term with no columns left is removed.

### Retiring a term

Retiring a term moves everything attached to it to a **successor**, then takes it out of service.

- A Property's columns move to the successor. It must be a Property or a Concept.
- A Class's tables move to the successor, and their keys follow them. It must be a Class or a Concept.
- A Concept holds nothing, so its successor is optional.

The retirement needs a reason, and it writes a `REPLACES` edge from the successor to the retired term. The retired term stays as an inert record: its definition, tags, relationships, experts and the reason. It conducts nothing. The successor keeps its own status; a retirement never approves it.

Because its columns now belong to the successor, a retired term's panel shows what it **last applied to**: its columns and tables as the model held them in the commit before the retirement. Its panel also links to the term that replaces it.

### Restoring a term

**Restore** undoes what a curator asserted. A deprecated term is approved again. A retired term comes back as an empty Concept and a draft, since its columns went to its successor, and its `REPLACES` edge is removed.

### What makes a term curated

A term born from column normalization starts out blank. It becomes curated when it has any of these:

- a saved definition
- a relationship edge
- an assigned subject-matter expert
- a tag, such as `pii`
- a retirement

Curated terms are kept when their columns leave. Sync never re-derives a curated term's columns elsewhere.

## Re-syncing from tables

Every time a table is saved or reloaded, Provisa reconciles that table's columns against the ontology. New columns create or link terms, departed columns drop their references, and any term left with no references is removed or deprecated by the rule above. Key columns go to their Class, and a keyed table without a Class proposes one.

Only uncurated terms are re-derived. If you alias a column and its draft term changes, the column moves to the new term. If the term is curated, the column stays, because an alias edit doesn't override a curator's choice.

When removing a term would leave a Concept with no path to data, Provisa deprecates that term instead, so the structure you built survives until you rewire it.

## Relationships

Terms relate to other terms through typed edges.

| Type | Meaning |
| --- | --- |
| `KIND_OF` | The source term is a kind of the target term. |
| `PART_OF` | The source term is a component of the target term. |
| `SYNONYM_OF` | The two terms are interchangeable in this domain. |
| `RELATED_TO` | Two distinct topics that go together, when no other type fits. It holds a place and does not ground. |
| `VALID_VALUE_OF` | The source is an allowed value of the target enumeration or domain. |
| `DERIVED_FROM` | The source is computed or sourced from the target. |
| `REPLACES` | The source supersedes the target. Retiring a term writes one from its successor. |
| `PREFERRED_TERM_FOR` | The source is the preferred term over the discouraged target. |
| `TRANSLATION_OF` | The source is a locale or language translation of the target. |
| `ANTONYM_OF` | The source is the semantic opposite of the target. |

Relationships are directional. The UI shows both outgoing edges (this term → another) and incoming edges (another term → this term), labeling each direction with its own plain-language phrase.

The edges live in an associative table declared as a junction relationship. Its relationship-type column is the discriminator, so each type above is a separate Cypher relationship type between two term nodes. Nothing about it is ontology-specific: it is declared the way you would declare a junction over your own tables, and the same code reads it.

## Building a glossary that grounds

A term helps AI only when it is grounded, meaning some path of relationships leads from it to a column or a table. AI sees only the terms on such paths, as [What AI sees](#what-an-agent-sees) describes. A grounded term tells you where its data lives. An ungrounded one names an idea and leaves you to find the data yourself.

The relationship types you choose decide whether that path exists. Grounding runs from a broader term down to a narrower one. `revenue` reaches data because `order amount` is part of it and `order amount` holds a column. It never runs the other way, so `order amount` gains nothing from being part of `revenue`.

### Test each type before you pick it

Read an edge with X as the term it starts from and Y as the term it points to. Then apply the tests in this order and take the first one that passes.

| Type | Test | Example | What it grounds |
| --- | --- | --- | --- |
| **Kind of** | Every X is a Y. | Every enterprise customer is a customer. | Y reaches X's data. |
| **Part of** | A Y has an X. | An order has an order amount. | Y reaches X's data. |
| **Valid value of** | X is one of Y's allowed values. | Platinum is a customer tier. | Y reaches X's data. |
| **Synonym of** | X and Y mean the same thing. | Client and customer. | Each reaches the other's data. |
| **Related to** | X and Y are distinct topics that go together, and neither is a kind, a part or a value of the other. | Cake and candles. | Nothing. |

Derived from, Replaces, Preferred term for, Translation of and Antonym of each record a fact about two terms. None of them grounds.

A property that describes a concept is part of it. Shift start describes a shift, so it is **Part of** shift coverage. It is never merely related to it.

When you add or retype a relationship, the type picker lists Kind of, Part of and Valid value of first, each with its test underneath. Related to comes last, with its test and the reminder that it does not ground. The **Choosing a relationship that grounds** link under the picker opens this section.

### Related to holds a place

Related to is the last resort. Since it doesn't ground, a term whose only links are Related to reaches no data, however many of them it has. Treat each one as a placeholder for a pair you haven't resolved yet.

To work through the placeholders, tick **Related to** above the term list, beside **Grounding** and **Visible to AI**. The list narrows to terms with at least one Related to link, at either end. The book icon beside the box opens this section.

A term that reaches no data and has only Related to links shows a note on its page. The note says the pair may lack a term in between and names the shapes that would resolve it. It is guidance only. Nothing about the term is blocked.

### Resolve a pair with one new term

Most Related to pairs lack a term in between. One new term turns the placeholder into two edges that ground, and five shapes do it. Here they are for cake and candles, tightest first:

| Shape | New term | Edges |
| --- | --- | --- |
| **Component type** | cake decoration | candles Kind of cake decoration; cake decoration Part of cake |
| **Specialisation** | birthday cake | candles Part of birthday cake; birthday cake Kind of cake |
| **Common whole** | party | cake Part of party; candles Part of party |
| **Common genus** | party supplies | cake Kind of party supplies; candles Kind of party supplies |
| **Common enumeration** | party item type | cake Valid value of party item type; candles Valid value of party item type |

Follow the grounding down each row. In the first two shapes, cake reaches the data of candles through the new term. In the last three, the new term is the broader end of both edges, so it reaches the data of both. Neither cake nor candles reaches the other's.

Sometimes the term in between already exists, and you only need to retype the links. The shipped shelter demo has a Concept, `shift coverage`, defined as the window and place a staff member is scheduled to work. Its parts `shift start`, `shift end` and `schedule location` each hold a column. Linked to them by Related to, shift coverage reached no data. With each of the three linked as Part of shift coverage, it is grounded through all three columns. That is a common whole, which was there all along.

### Prefer the tightest shape

The broader the new term, the less its grounding tells a reader. Party connects cake and candles as surely as cake decoration does. But a hub that broad also sits above the guest list, the venue and the music, so its grounding no longer says which data answers a question about candles. Cake decoration gives AI a short path to the right columns. Party gives it a long path to many.

Start with component type and move down the list only when a tighter shape doesn't fit. Use a common genus or a common enumeration when the pair shares nothing narrower.

### When you choose Related to

Choosing **Related to** for a link you are adding opens a dialog, for example "Link candles and cake with Related to?". Retyping an existing link to Related to opens it too. The interruption is deliberate, because this is the cheapest moment to fix the link.

The dialog first explains why Related to is the least useful edge. It doesn't ground, so the term still can't reach data through it. Below that it draws the five shapes for your two terms, tightest first. Each shape shows a name for the new term, suggested by your organization's AI model, for example candles → cake decoration → cake. If the model suggests no names, the dialog says why, and you type the name yourself.

You then pick one of three actions.

- **Start** beside a shape opens the new-term form. The suggested name is filled in, and **Edges added with it** lists both edges. Rename the term, add a definition and its domains, then click **Create**. Create adds the term. The edge that touches the term you are editing joins your form and is saved with it. The other edge is written at once.
- **Add Related to anyway** adds the link in one click. It joins the placeholders the **Related to** filter lists.
- **Cancel** changes nothing.

### How the relationship assistant chooses

**Relationships** in the ✨ menu asks your organization's AI model for relationships across every term in your domains. The model's instructions carry the same tests. It prefers Kind of, Part of and Valid value of wherever one fits, and links a property to the concept it describes with Part of. It proposes Related to only when two terms clearly go together and no other type fits.

The assistant links terms that already exist, and it never adds a term. For every Related to it adds, it names candidate terms for each shape that fits. When it finishes, **Related to links to review** lists each of those pairs with its shapes, tightest first, and the candidates for each. Click either term to open it. Whether a pair needs a new term, and what to call it, is your decision.

### Measure the glossary

The **Ontology quality** report measures the glossary from the model, by domain and by steward. Open it in the [Reports viewer](admin.md#reports-viewer). It reports:

- the share of in-service terms that are grounded, with fully grounded terms and those pending approval counted apart;
- the share that are approved and grounded, which are the terms AI may use;
- unresolved placeholders, meaning Related to links and the terms whose only links are Related to;
- grounding precision, as the hops from each term to data and the number of paths that pass through a broad hub term;
- terms grounded only through drafts, each with the term whose approval would ground it fully;
- undefined terms on paths to data;
- drift, the terms that lost or gained grounding since the previous period.

Each row links to its term, and each placeholder row links to that term's Related to links for review. Like every report, it reads through the governed pipeline under your role, and you can export it.

Drift is shown below the report and is computed from the model's version history rather than read from a view, so it is not exported with the report's rows. The previous period is the last full calendar month: the baseline is the latest commit on the environment's branch at or before the first of last month (UTC), and it is compared with the current model. A term present at the baseline that moved between grounded, grounded with its path pending approval, and not grounded shows as lost or gained, and a term that did not exist then shows as new. Terms are matched by name, so a rename shows as one lost and one new. If the branch has no commit that old, drift shows as no history, not as zero. Only terms you can read are listed, and a term that has since been deleted is listed only if your access has no domain limit.

## Concepts

A Concept has no columns or tables of its own. Use one for a business idea that spans several concrete terms, then wire it to the terms that do hold data. `revenue`, for example, might be a Concept, with `PART_OF` edges from `order amount`, `adjustment amount` and `refund amount`.

A Concept that can't reach any column or table through the relationship graph names no data. It doesn't appear in AI term search or in metadata export, and **To review** lists it as *no data*. Domains apply to a Concept only. Every other term takes its domains from the tables it grounds or the columns it holds.

## PII on meanings

PII is a property of what a column means, so Provisa lets you mark it once, on the term, and covers every column with that meaning, including columns registered later.

The `pii` tag goes on a column or on a Property term, never on a source, a table, a Class or a Concept. A term must be defined and not retired to take it. Marking a draft term is refused with "Define *term* to mark it", and you can't clear the definition of a tagged term until you unmark it.

Every column of a tagged term carries `pii`, and `sensitive` with it, wherever tags are read: governance, masking, sensitivity, export and the tag views. Nothing is copied to the columns. A column moved onto the term carries the tag at once, and a column moved off no longer does. Each column says where its tag comes from: set on the column, with its reason, or through a term, naming it.

When you mark a column whose term is a Property, the UI asks whether to mark the other columns that mean the same thing.

- **Yes** puts the tag on the term.
- **Just this one** marks the column alone, and asks why.

A column that is PII through its term can't be unmarked on its own. Unmark the term, or move the column to the term that matches what it holds.

### Moves that lose tags

Moving a column to another term can take a tag off it. Moving `customers.email` from `customer email` (tagged `pii`) to an untagged term would leave the email column unprotected. Every move a person makes is checked first. That covers claiming or moving a column, retiring a term, and saving or deleting a relationship that re-homes key columns.

When a column would stop carrying `pii` altogether, the move is refused until you decide. The UI shows one summary of what each moved column loses and gains, losses first.

- **Move** goes ahead, with each lost tag confirmed.
- **Move and mark** carries the lost tags to the term the columns move to, in the same change.
- **Cancel** moves nothing.

A column that keeps the tag through its own mark needs no confirmation. Moves the model makes itself, such as re-deriving a draft's columns, never change an inherited tag.

## To review

The ontology reports what needs your attention as findings. A term with any finding is **To review**, and the term list filters on it. A plain draft isn't a finding; drafts are the ontology's ordinary state. A term that reaches data only through drafts is one, because one approval would put it in front of AI.

| Finding | What it means | The fix |
| --- | --- | --- |
| Unlinked tables | A Class grounds several tables that same-entity relationships don't all join. | Mark same-entity relationships between them. |
| Class and attribute | A Class holds columns that aren't its keys, or a keyed table has no Class because its concept is a Property. | Move the columns to a Property, or reground the table. |
| Tag on wrong kind | A term that isn't a Property carries a tag only a Property passes to columns. | Unmark the tag. |
| Retirement blocked | A deprecated term is past its planned retirement but still holds columns or tables. | Retire it with a successor. |
| No data | A draft Concept reaches no data. | Relate it to a term that holds data. |
| Approved, not grounded | An approved term reaches no data, so AI does not see it. | Relate it to a term that holds data. |
| Grounded · path pending approval | Every path down to data runs through a draft. The finding names the draft whose approval grounds the term. | Open that term and approve it. |

Findings report; they change nothing until you act.

## Metadata export

The ontology publishes to external data catalogs as part of metadata export. Approved terms publish, each with its grounding: `grounded`, `grounded_pending` or `not_grounded`. A draft never leaves Provisa. Grounding for export is judged on the columns and tables that actually publish. A term whose columns are all withheld from export, because their tables aren't data products or because technical filters exclude them, is withheld with them.

An approved term a curator deprecated since publishes with its status, its reason and its planned retirement date, so each catalog can map it to its own deprecation marker.

Relationship edges publish only when both endpoint terms publish. Column assets export independently, so excluding a term doesn't hide the underlying data.

### Excluding a term from export

Some columns carry pipeline bookkeeping, such as ETL batch identifiers, row versions and ingestion timestamps. A term derived from such a column may have an accurate definition and still not be business vocabulary. The **Exclude from metadata export** control withholds the term, and any relationship edges ending on it, from the catalogs Provisa publishes to. The columns themselves still export as assets.

What counts is whether the business uses the word. An ETL batch identifier has a clear meaning that belongs in the ontology for engineers, but it doesn't belong in a business catalog next to `customer` and `revenue`.

## Working with the ontology

Open **Context** in the navigation bar, then **Ontology**. With no term open, the term list takes the full width of the page:

| Column | What it shows |
| --- | --- |
| **Term** | The icon of the term's role and its name, with an eye icon when the term is To review. |
| **Definition** | The first line of the definition. |
| **Status** | Draft, Approved, Deprecated or Retired. |
| **Grounded to** | The table or column the term is grounded to, as a link, and how many more there are, for example `+2`. A term with no table or column of its own shows its grounding instead: Grounded, Grounded · via a draft or Not grounded. |
| **Relationships** | How many relationships the term has. |

When the page is too narrow for every column, **Definition** is hidden first, then **Relationships**.

These controls narrow the list, and they combine:

- **Search** matches any text a row shows, and the whole definition.
- The status pills beside the search box count the terms in each status. Click one to list only that status.
- The **To review** pill, after the status pills, narrows the list to terms with findings. It appears only when there are some, or while it is on.
- **Grounding** narrows the list to one grounding.
- **Visible to AI** narrows it to the terms AI can see.
- **Related to** narrows it to terms with a Related to link.

Click a term to open its panel on the right. The list narrows to the names, and a deprecated or retired term keeps its status beside its name. Click another name to switch terms. Close the panel, or click the open term again, and the full list comes back with the same page, sort and filters.

Click a related term in the panel to open it there. **Back to** and the previous term's name, at the top of the panel, returns you to the term you came from. The page address always names the open term, so you can copy it as a link. If you have unsaved edits, Provisa asks before leaving the term.

The panel shows the term's role, its status and its grounding. For a Property, the PII button at the top of the panel shows whether the term is marked, and its tooltip gives the number of columns the mark covers. A muted ⏚ term names the drafts whose approval would ground it. A deprecated or retired term shows who changed its status and why. A term with findings opens with a **To review** section: click a finding to see what was found and the action that fixes it.

### Stewardship summary

The stewardship summary is at the top of **Context**, then **Context Health**. It has three lists: the terms AI can see, the muted ⏚ terms each waiting on one approval with the term to approve, and the approved terms that reach no data. Each list has its own filter, and each term links to its panel on the Ontology page.

**Approve defined, grounded drafts** lists every draft that has a definition and is grounded; untick any whose definition isn't right, and approve the rest together. You need the `glossary_rw` capability to see the button.

### Seeing the impact first

Approving, retiring and binding a term each change what reaches data. Before any of them, the page shows what the action would change: how many terms become grounded, muted ⏚ or not grounded, and how many tables AI gains or loses a path to. For example, "Approving region makes 3 terms grounded and gives AI a path to 2 more tables". **Approve** opens the preview with its confirm button, **Retire** shows it under the successor you pick, and grounding a table in the edit form shows it under the table before you save.

**Edit** opens the whole term as one form. Save applies every change together.

- **Rename** the term to change its wording without moving its columns. A term's name must be unique within each of its domains; creating or renaming a term is refused only when another term with the same name already belongs to one of its domains. Two terms may carry the same name when they belong to different domains.
- **Add a definition** by typing one, or click the AI draft button to generate a starting point. The assistant is given each bound column's description and type, its table's name and description, and a few sample values read as you through the governed path, with masks and redaction applied and none for a sensitive column. It is also given the definitions of related terms that have one. The draft defines the business concept, not the column, and it isn't saved until you save the form. Where a bound column's table cannot be read for samples—its source is unreachable, or your role cannot read it—the assistant drafts without that table's samples and names the tables that gave none.
- **Claim columns** to move columns from other terms onto this one, or pick **Move to term** beside one of its own columns. Each column belongs to one term. Key columns follow their Class and can't be moved. A Class claims identifier-tagged columns instead, under **Claim identifier columns**, as [Identifier columns a Class claims](#identifier-columns-a-class-claims) describes.
- **Ground tables** on a Class, or remove them.
- **Mark PII** on a Property.
- **Add a relationship**, choosing its type. Retype an existing edge in place instead of deleting and re-adding it.
- **Assign experts** by user ID, as `expert` or `author`.

Beside Edit, the panel offers the status actions the term allows: **Approve** a defined draft, **Deprecate** an approved term, **Retire** any term in service, and **Restore** a deprecated or retired one.

From the ✨ menu, **Definitions** fills every blank definition in one pass and never overwrites a person's text. **Relationships** adds typed edges across the term list; proposals naming unknown terms, the same term twice or an unrecognized type are dropped. Each Related to it adds is listed for review, as [How the relationship assistant chooses](#how-the-relationship-assistant-chooses) describes. Both assistants work within the domains currently selected in the domain filter: what they read, propose and write is limited to those domains.

Hover the **Draft** status in a term's panel to see whether the term still needs a definition (alias the column or add one) or only your approval. When a draft or approved term reaches no data, a note under **Grounding** says so. Relate the term to one that has data.

### Finding terms in documents and tables

**Find terms**, on the ✨ menu, proposes new terms from a source your organization already writes its definitions in. Every proposal lands in a review queue as a draft, with the passages it came from. Nothing joins the ontology until you accept it. You need the right to curate the glossary.

Pick where the terms come from, then the domains you are working in. The new terms are placed in those domains.

| Source | What is read | AI model |
| --- | --- | --- |
| **A document**, from the reference library | A document already in the library | Yes |
| **A document**, as a new file | PDF, Word (`.docx`), Markdown, HTML, plain text or eCFR XML. It joins the reference library as proposed | Yes |
| **A document**, as a URL | A page or file served over `http` or `https`, fetched once. It joins the reference library as proposed | Yes |
| **A table**, Terms and definitions | One row per term: a term column and a definition column | No |
| **A table**, Text to read | One passage per row: an ID column and a text column | Yes |

**Documents.** The AI model reads the document's passages for the concepts it defines and uses, such as business concepts, roles, policies and regulations. It never proposes a named person or company. Variants of one concept become synonyms of one candidate. A candidate's definition is badged **Defined in the document** when a passage defines it outright, or **Synthesized** when it is drawn from several passages. A regulation published on eCFR can be read straight from its XML API, cited by section and by each defined term:

```text
https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311
```

**A table of terms and definitions.** Use this for a data dictionary, a business glossary kept as rows, or any registered table that already pairs a term with its definition. Pick its domain, the table, the term column and the definition column. No model is asked, so none needs to be set and nothing counts against your role's AI budget. Each row is offered as a term whose definition is badged **Defined in the table**. Rows naming the same term become one candidate: the first row's definition is its definition, and the others are kept as supporting passages. The scan finishes as soon as you start it.

**A table of text.** Use this for documentation kept as rows, such as policy text or knowledge-base articles. Pick the domain, the table, an ID column and a text column. The model reads each row as one passage, and every proposal cites the rows it came from by their ID. Leave transactional text such as support tickets out. It rarely defines a term.

Either way a table is read as your acting role reads it, so its row rules and masks apply, and no text you can't read reaches the model. A table scan adds nothing to the reference library. If a row limit cuts the read short, the scan is refused and names the limit, because a scan of part of a table would leave rows out without saying so.

**The model and its budget.** A scan that reads text uses the AI model your organization chose for **Find terms** under **Admin → AI Models**. Until one is chosen, the scan is refused and the message says where to set it. A scan of text counts against your role's AI budget, and a table whose rows would not fit in the budget is refused before the scan starts. A running scan shows its model and its progress, and **Cancel scan** stops it.

**Reviewing.** Each scan's review queue lists every candidate as a new term, a duplicate of an existing term, or another name for one. **Accept** adds a new term, **Merge** folds a candidate into the term it matches, and **Reject** drops it. **Accept selected** decides many at once, as each proposes. **Propose relationships** then runs the relationship assistant over the ontology, including the terms you just accepted. **Scan again** rereads the document or the table. Earlier decisions stand, and the new scan shows only what the ontology doesn't hold yet and what matches its terms.

## Querying the ontology

The ontology is a schema you can query, named `ontology`, beside the `meta` schema that describes the model's structure. Its tables start with an underscore, so a Class's own table never shares a name with one of them.

| Table | One row per |
|---|---|
| `_terms` | Term, with its status, its grounding, its definition and whether it is a Class, a Property or both |
| `_term_refs` | Binding of a Property to a column, with the column's table and domain |
| `_term_edges` | Relationship between two terms, with its type |
| `_domains` | Domain a term belongs to |
| `_experts` | Expert or author assigned to a term |
| `_axioms` | Statement of the ontology in RDFS, OWL and SKOS |
| `_closure` | Term paired with each term it is a kind of, at any depth, and with itself |

A binding links a term to a column in the `meta` schema, so you can join `ontology._term_refs` to `meta.table_columns` and `meta.registered_tables`. The ontology's tables are read-only. They change as you curate terms.

You read a term only when you reach one of its domains. A term with no domain is visible to everyone, and an enterprise term (`*`) is too. A relationship or an axiom is visible when both of its terms are.

### The ontology in SPARQL

SPARQL answers the ontology in the standard vocabularies, so an RDF tool reads it as it reads any OWL ontology:

- a Class is an `owl:Class`, and a kind-of relationship between Classes is `rdfs:subClassOf`;
- a Property is an `owl:DatatypeProperty`, or an `owl:ObjectProperty` when every column it binds is a key to a table with a Class;
- a Property's `rdfs:domain` is the Class of each table it binds a column of, and its `rdfs:range` is the Class its keys lead to or the XML Schema type of its columns;
- a kind-of relationship between Properties is `rdfs:subPropertyOf`;
- every term has its name as `skos:prefLabel` and its definition as `skos:definition`.

A term is named by its vocabulary IRI, `<your Provisa address>/vocab/term/<name>`, the IRI that types the rows of the tables it grounds. A retired term is no longer a class or a property there. It keeps its label and definition. It also states `owl:deprecated` as `true` and points to its successor with `dcterms:isReplacedBy` when a curator named one.

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>

SELECT ?class ?parent ?label WHERE {
  ?class a owl:Class ; rdfs:subClassOf ?parent .
  ?parent skos:prefLabel ?label .
}
```

A query can join the ontology to the rows you read. The instances of a Class include those of every Class that is a kind of it, at any depth:

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX term: <https://your-provisa/vocab/term/>

SELECT ?party ?class WHERE {
  ?party a ?class .
  ?class rdfs:subClassOf* term:Party .
}
```

A Property works the same way: `?x ?p ?v . ?p rdfs:subPropertyOf* term:amount` reads the values of every Property that is a kind of `amount`. You get the instances of the tables you read, so a Class whose tables you can't read adds none.

The same statements are rows of `ontology._axioms` in SQL, and the kind-of pairs, closed over every depth, are rows of `ontology._closure`. GraphQL, Cypher and the other query languages don't offer these two tables.

### Domain filter and wildcards

The domain filter, in the top bar of every query surface, selects the domains a session works in. It has two distinct effects depending on how you reference objects.

A wildcard reaches only the objects in your selected domains (system domains included). Whatever your role may read in other domains stays out of scope. Wildcards are a Cypher node or relationship pattern with no label or type, a variable-length path (`[*]` or `[*1..n]`), a SPARQL triple with an unbound predicate or class, a search, and a schema or catalog listing.

An explicit reference (a named label, relationship type, table, column, class or predicate) reaches whatever your role may read, regardless of which domains are selected. The filter never widens access; it only narrows what wildcards reach.

A query the product generates contains no wildcards. When you open a view as a query, or when Polly or the natural-language surface writes one, every label, relationship type, table and predicate is expanded from the view or the filter at generation time. The query returns the same result for anyone whose role can read those names, whatever their domain filter is set to.

## See also

- [Entity Resolution and Master Data](entity-resolution.md) covers entities, golden records and external MDM systems.
- [Metadata Export](metadata-export.md) covers how terms and relationships publish to external data catalogs.
- [Column-Level Lineage](lineage.md) covers the lineage explorer and how a physical column reports the terms bound to it.

## The ontology schema

The `ontology` system schema makes the vocabulary queryable from SQL, GraphQL, Cypher, REST and MCP, the same surfaces you use for your own data. It sits alongside `meta`, which holds the model's structure; `ontology` holds its meaning.

Two parts make up the schema: definition views and class tables.

### Definition views

Five views expose the glossary's contents:

| View | Contents |
| --- | --- |
| `_terms` | Every term: its name, role (Class, Property, Concept), definition, status and grounding. |
| `_term_refs` | Every term-to-column binding: the term name, the source, the table, and the column. |
| `_term_edges` | Every relationship edge: source term, edge type and target term. |
| `_domains` | Domain membership: the term name and each domain it belongs to. |
| `_experts` | Expert assignments: the term name, user ID, and role (`expert` or `author`). |

A sixth view, `_axioms`, holds every RDFS/OWL/SKOS triple the schema can express, one row per triple, with columns `subject`, `predicate`, `object`, `object_iri` and `object_literal`. `object` names the object when it is a term; `object_iri` holds it when it is an IRI, and `object_literal` when it is a literal. One of the three holds the value on each row. Tools that prefer triples over tabular rows read from here.

A **term binding**, a term bound to a column and recorded in `_term_refs`, is different from a command binding. A term binding says what a column means; a command binding wires a function into the query pipeline.

### Class tables

Each Class term that is not retired becomes a view in the `ontology` schema named for that term, with spaces replaced by underscores. A Class grounded in one table yields one view; a Class grounded in several tables yields the union of those tables.

A table that requires a parameter is left out of the view, because it can't be read without a value. You can still query it by its own name. A table whose parameters are all optional is included. A Class grounded only in tables that require a parameter has no view; `GET /admin/glossary/terms` returns the reason in the term's `class_refused` field.

In a union view, the rows of every included table appear. The column `_source_table` identifies which table each row came from by holding the table's qualified name, `domain.table`. A Property column that one source table does not bind is `NULL` for its rows. A Property bound to several columns of one table becomes an array column.

Every column in a Class view corresponds to a bound Property. The view is governed through the same pipeline as any other read.

**Example.** A `customer` Class grounded in `sales.customers` and `crm.contacts`, with a `name` Property bound to `customers.name` and `contacts.full_name`, and a `segment` Property bound only to `customers.segment`:

```sql
-- rows from both tables; segment is NULL for crm.contacts rows
SELECT _source_table, name, segment
FROM ontology.customer
WHERE segment = 'enterprise';
```

### Read rights

The same governance rules that apply to your own tables apply here.

A term appears in the definition views only if you reach at least one of its domains. A term with no domain is visible to everyone. A binding row appears only when its column is served to you. An edge appears only when both its terms are visible to you. A Property column in a Class view appears only when its underlying columns are served.

No special access is needed. If you can query a table, you can query the Class terms that include it, in every query language. The `glossary_read` capability opens the definition views, not the Class tables.

### SPARQL

The SPARQL endpoint serves the `ontology` schema as a standard RDFS/OWL/SKOS ontology. Every Class term becomes an `owl:Class`, every kind-of edge becomes `rdfs:subClassOf`, every Property term becomes `owl:DatatypeProperty` or `owl:ObjectProperty` with `rdfs:domain` and `rdfs:range`, sub-property edges become `rdfs:subPropertyOf`, names become `skos:prefLabel`, and definitions become `skos:definition`. The same read rights apply.

The base IRI for all terms is derived from the `server.public_url` setting, under the `/vocab/term/` path. A Class term named `customer` has the IRI `{public_url}/vocab/term/customer`.

Three queries an ontologist would write:

**Find all subtypes of Party, at any depth:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?c WHERE {
  ?c rdfs:subClassOf* :Party .
}
```

**Find customers with a segment value, using the term IRI:**

```sparql
PREFIX : <{public_url}/vocab/term/>

SELECT ?x ?s WHERE {
  ?x a :Customer ;
     :segment ?s .
}
```

**List all properties declared on Customer with their ranges:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?p ?range WHERE {
  ?p rdfs:domain :Customer ;
     rdfs:range ?range .
}
```

Replace `{public_url}` with your deployment's public address as configured in `server.public_url`.
