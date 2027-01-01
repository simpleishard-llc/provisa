# Entity Resolution and Master Data

Salesforce calls a company Acme Corp. Your ERP calls it ACME Holdings. Entity resolution decides that they are one company and gives both records one key, so a query can go from either system to the other.

Provisa includes rule-based entity resolution with limited steward controls. It is complete on its own: you need no external master data management (MDM) system to resolve entities, query them or publish golden records. If you already run one, you translate its decisions into [one table](#the-canonical-mdm-crosswalk-table) and Provisa uses them first.

You make an entity from a glossary term. The [Ontology](ontology.md#entity-settings) page is the reference for its settings, and [GLEIF and Wikidata](entities-gleif-wikidata.md) builds one from public registers.

## The tables Provisa builds

Take an entity named `company`, fed by an `accounts` table in the `crm` domain and a `vendors` table in the `erp` domain. The `sales` domain has adopted its golden records.

![Entity model: the accounts and vendors tables each feed their domain's link table, both link tables join the company hub on hub_key, the values table joins the hub on hub_key, and the link tables join the golden record and the view adopted from it by the same hub_key. A key map joins the two link tables on hub_key and relates the accounts and vendors tables. An optional canonical MDM crosswalk table, drawn dashed, fills the link tables](images/entity-model.svg)

| Table | Name | What it holds |
| --- | --- | --- |
| Source tables | Their own | Your records. Provisa reads them and changes nothing in them. |
| Link table, one per domain | `<domain>_entity_links`, in that domain | A row for each name, identifier or key a source record is matched on, with the `hub_key` of its record |
| Hub, one per entity | The entity's name, in the Entities domain | One row and one `hub_key` per real thing |
| Values table, one per entity | `<entity>__values`, in the Entities domain | The names, identifiers and attribute values kept for each hub row, and the source tables with a row matched to it |
| Golden record, one per entity | `<entity>__golden`, in the Entities domain | One row per record in service, with its sources and a column for each identifier kind and attribute. It is a view of the hub and the values table and stores nothing |
| Key map, one per two domains that ground the same entity | `<domain>__<domain>__entity_pairs`, in the first of the two by name | One row per pair of matched source values, with their `hub_key`. The relationships between the two domains' tables go through it. It is a view of the two link tables and stores nothing. Only readers of both link tables can see it |
| Adopted golden records | The name you give them, in the domain that adopts them | The same rows, stored in a materialized view the domain owns |
| Canonical MDM crosswalk table, only with an external MDM | Your view or table, in your domain | The MDM's decisions: which source records are the same thing |

The hub and the golden record are different things. The hub has one row per real thing and says that it exists. The golden record is the values chosen for that thing.

A domain whose [relationships](ontology.md#relationship-kinds) connect one entity's records to another's also gets `<domain>_entity_edges`. Each of its rows joins two hub keys.

The link table is the join between your records and everything else. Its `hub_key` reaches the hub, and the same key reaches the golden record:

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` names the column a link was read from. The `match` condition keeps the links that made a record part of the entity, because the table also lists near matches that did not.

The join is by value. If two accounts share a name but belong to different records, a join on the name returns both records for each account. Where a table has an identifier column that feeds the entity, join on that column instead, as Provisa's own relationship from the table to the hub does.

All of these are ordinary governed tables. They follow your domain and table rights, and a value read from a source you may not see in full is withheld from you.

### Relationships to the golden record

Provisa relates each source table to the hub and to the golden record through the link table, and relates the hub to the golden record. Each relationship has its reverse. GraphQL, Cypher and SPARQL follow them like any other:

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

The SQL query opened from a source table's relationship to the hub or the golden record names its columns:

- the source row's columns;
- `rung`, `match`, `score` and `seen_at` from the link table, which say how the row matched;
- the golden record's columns, each with the prefix `golden_`, such as `golden_email`;
- `first_seen`, `last_seen` and `retired` from the hub.

The golden columns are empty for a row whose record is retired or excluded. The hub's columns still show its dates and whether it is retired.

The golden record's `sources` column lists the tables that have a row matched to the record, such as `accounts, vendors`. A table is listed even when none of its values was chosen. A document that only mentions the entity is not listed. In `<entity>__golden` each reader sees only the tables they can read a linked column of. An adopted view stores the full list, so its owner decides who may read that column.

A role sees a relationship only when it can read both ends and the link table, and it reads through the golden record only the names and values it can read in the hub and the values table.

## How records match

Provisa tries the strongest evidence first. A later step can add an unmatched record to a group, but it never joins two groups that an earlier step formed.

1. **Identity relationships.** Two rows joined by a confirmed [identity relationship](ontology.md#relationship-kinds) are one record. The rows of a [canonical MDM crosswalk table](#the-canonical-mdm-crosswalk-table) apply here too.
2. **Identifiers.** Equal values of one kind, such as an LEI or an email address, match exactly.
3. **Names and aliases.** Names are compared after case, punctuation, accents and legal suffixes are removed. "Acme Corp" and "ACME, Inc." both become `acme`. An alias is matched as the name it stands for.

Some evidence is too weak to merge on. Set a fuzzy-match threshold and similar names are scored and listed; set a common-name threshold and a name shared by too many rows is listed as well. An identity relationship nobody has confirmed also produces only scored candidates. None of these is ever merged. Stewards see similar names on the **Alias review** tab, and accepting one makes it an alias.

Different identifiers keep records apart. When two records of one domain hold different values of the same identifier kind, they stay separate whatever else they share, a master id included. **Context Health** lists each pair under **Identifier conflicts**.

Two kinds of merge wait for a steward. One would make a record of more rows than the entity's **Merge size limit**, which is 1,000 rows unless you change it. The other would gather different identifiers of one kind from one domain, more than any single row there holds. The rows stay apart, and **Context Health** lists the merge under **Merges held for review**. **Release** merges the rows at the next refresh, and **Keep apart** leaves them separate. The choice holds at every refresh, and you can change it. A release never joins two rows listed under **Identifier conflicts**.

Each link keeps the evidence that placed it, in its `rung` column:

| `rung` | The link was placed by |
| --- | --- |
| `locator` | An identity relationship or the canonical MDM crosswalk table |
| `identifier` | An equal identifier |
| `key` | The authoritative key of a [keyed entity](ontology.md#resolved-and-keyed-entities) |
| `name` | A name or alias |
| `probabilistic` | A score only. The link is a candidate and nothing was merged |
| `unresolved` | Nothing. The record stands alone, or is unmatched in a closed entity |

## What a steward controls

Provisa's governance of entities is limited. It covers the rules that decide a match, and it is short of what an MDM is expected to do.

| A steward can | Effect |
| --- | --- |
| Confirm which columns are names and [identifiers](ontology.md#identifier-kinds-and-foreign-keys) | Only confirmed columns are matched |
| Confirm [identity relationships](ontology.md#relationship-kinds) | The rows they join become one record |
| Rank [canonical sources](ontology.md#closed-entities-and-canonical-sources) | The highest-ranked source linked to a record gives its name |
| Close an entity | Only canonical sources create records. Other rows link to one or stay unmatched |
| Add [aliases](ontology.md#alias-columns), and names that never match | The next refresh applies them |
| Release a held merge, or keep its rows apart | The next refresh applies it, and so does every one after |
| Exclude a link or a whole record | It stays out on every refresh until the exclusion is reversed |

The entity's **Matching** tab lists its exclusions and reverses them. You create one through the admin API, or by approving a request an AI client made over MCP.

**Upgrading from 0.1.0-alpha.521 or earlier.** Those releases made `hub_key` from the record's own value. Keys are random now, so a decision saved against an old key matches no record, and Provisa deletes it when it first starts after the upgrade. You lose excluded links and records, excluded relationships between records, and decisions about where a text mentions a record. What you had excluded comes back at the next refresh. Before you upgrade, write down the exclusions on each entity's **Matching** tab, then create them again afterwards.

Some things you may expect from an MDM are absent:

- Matches are not approved one by one. The rules apply to every record at each refresh.
- Nobody writes a master record by hand. Every golden value is read from a source and chosen by a rule.
- `hub_key` is not a master id with a merge history. It is a random value that Provisa makes for the record and keeps across refreshes. A record can still get a different key when it merges with another or gains a value. Join on it, but don't store it in another system as a permanent id. When two records become one, the hub row that is no longer used is marked `retired`.
- Nothing is written back to your source systems.

If you need those, run an MDM and let Provisa read it.

## With an external MDM

Integrating an external MDM means translating its crosswalk tables into Provisa's canonical crosswalk table. Provisa uses that to build the link tables, which connect each source record to its hub record. That gives you one linked model across your sources. Provisa can help write the translation, but not always.

Register the MDM's database as a source like any other. Provisa reads it and never writes to it.

### The canonical MDM crosswalk table

The canonical MDM crosswalk table has one row for each source record the MDM knows. Rows with the same `entity` and `master_id` are one record.

| Column | What it holds |
| --- | --- |
| `entity` | The entity's name, such as `company` |
| `master_id` | The MDM's id for the real thing |
| `source` | The id of the source the record is in, or `__derived__` for a record of a view |
| `table` | The table's name, as you write it in SQL |
| `columns` | The columns that identify the row, as a JSON array of names |
| `keys` | Their values in the same order, as a JSON array |

You usually write it as a view over the MDM's own crosswalk. On the **Tables** page, open the view, edit it, and switch on **MDM mapping** in its **API** section. In `config.yaml`, set `mdm_mapping: true` on the view. Provisa checks the columns when you save, and names any that are missing.

You can mark more than one table, for example one per MDM. Nothing is declared on the entity: each marked table is read for every entity its rows name.

`columns` can name any columns that identify one row, not only the table's key. Each key is compared as its column's type, so `1007` and `"1007"` find the same row of an integer column. A key that is `null` matches nothing.

Write text keys with the characters themselves. Inside a string, only `\"`, `\\` and `\/` are read as escapes, and a row that uses `\n` or `\u00e9` is not applied.

### Let discovery write the view

First make the entity, with two or more tables that feed it, and register the MDM's crosswalk table. Then open **Relationships**, press **Discover**, and run it over the domains that hold them.

Above the run's suggestions, Provisa names each table that looks like the crosswalk table of an external MDM. It goes by the keys in the table, not by its name. Three things must hold:

- its keys belong to at least two tables that feed the entity
- each key appears about once
- the records it pairs agree on a name or an identifier

A list of orders, or of companies and their parents, does not pass. Neither does a table whose keys are hashed or random, because they match no record.

Press **Review the view** to see:

- how each system's keys read, with an example. Provisa handles leading zeros, a fixed text in front, several key columns in one text, and the system's name written into the key
- the SQL, which you can edit
- how many rows find their record, and samples of those that do not
- the systems in the MDM that are mapped to no table of the entity

If a system's keys fit two tables equally well, Provisa shows both and you choose. If you edit the SQL, press **Count again** before you create the view. **Create view** saves it in the MDM table's domain with **MDM mapping** switched on. The entity's next build reads it.

### Rows that are not applied

Provisa never guesses. **Context Health** lists each row it could not apply under **MDM crosswalk rows not applied**, with one of these reasons:

| Reason | What to fix |
| --- | --- |
| Names no entity in service | `entity` is empty, or names no entity in service, for example because it is misspelled |
| No master id | `master_id` is empty |
| No such table feeds the entity | No table of that name in that source feeds the entity |
| No such columns in the table | `columns` is not an array of the table's column names |
| Its keys cannot be read | `keys` is not an array with one value for each column |
| No row has these keys | The table holds no such record |
| Several rows have these keys | The columns do not identify one row |
| MDMs disagree about this record | Two marked tables both know two records, and only one of them says they are the same. Neither is applied to those records |

A row belongs to the entity it names. If `entity` is empty or misspelled, the row belongs to none and is not applied. It is listed once, under the entity it names, or under **No entity** when `entity` is empty. A row is listed only after an entity's refresh, so with no entity in service nothing is listed.

### A worked example

Salesforce holds account 1007, Acme Corp. NetSuite holds US vendor 88, ACME Holdings. They are the sources `crm` and `erp`. Their names normalize to `acme` and `acme holdings`, so no rule joins them. Both systems also hold Globex, which matches by name.

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

The MDM knows better. Its own crosswalk, `mdm.customer_xref`, gives the two Acme records one master id. It writes a vendor's two key columns as one text with `|` between them:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### An encoded key

This view splits the text and names the columns:

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

It gives the canonical MDM crosswalk table:

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### A hashed key

Some MDMs store a hash of the key, here in `mdm.customer_xref_hashed`:

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

A hash cannot be turned back into the key. If you know how the MDM makes it, make the same hash from your own rows and match on it. First add a view, `vendor_hashes`, in the `erp` domain:

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Then register a relationship from `customer_xref_hashed.record_hash` to `vendor_hashes.record_hash`, because Provisa joins tables only along [registered relationships](admin.md#relationship-editor). The view you mark reads each key from `vendor_hashes`:

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

If you do not know how the hash is made, the MDM has to supply the keys. This is a case where Provisa cannot help write the translation.

#### What changes

This query lists each source record with its key, shortened here to eight characters. Hub keys are random, so the ones shown below are examples and yours will differ:

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

Before the view is marked, the two Acme records have a hub row each:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

After it, they share one:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Two hub rows became one. The row for `acme holdings` is still in the hub, marked `retired`, and the golden record view leaves it out. Salesforce is the canonical source, so the record is named Acme Corp.

What did not change matters as much:

- `accounts` and `vendors` hold what they held before.
- The model has the same kinds of table. The `mdm` domain gets a link table like any domain that feeds an entity, and it stays empty because a crosswalk row is evidence about other records.
- `M-1` is not the `hub_key`. It only says which records belong together.
- Globex is not in the crosswalk and still matches by name.

### Use the MDM's names

The MDM's master table holds the names its stewards chose. To put them on your golden records, make the master table a source of the entity too:

1. Ground its name column to the entity, and rank it first among the [canonical sources](ontology.md#closed-entities-and-canonical-sources).
2. Add one row to the canonical MDM crosswalk table for each master record, with the MDM as its `source`, the master table as its `table` and the master id as both `master_id` and the key.

The master record is then tied to the same hub record as the records it stands for, and gives them its name. Its [alias columns](ontology.md#alias-columns) work as they do on any other source.

## Find and check a record

Open **Context**, then **Entities**, and choose an entity. Its panel opens on **Records**, which counts the entity's records and the source rows behind them. A steward also sees how many aliases wait for review. **Find a record** searches by name, alias or identifier.

The record view reads from the top:

- **Golden record** shows each kept value, the column it came from and the rule that kept it.
- **Source records** shows every row matched to it, with its system, table and key and the evidence that matched it. A match by the canonical MDM crosswalk table shows the master id and the keys.
- **Lineage** draws the path from those rows through the hub to each golden record view.
- **Related records** draws the records of other entities it is connected to.

You see only the rows and columns your role may read. Each record has its own address, so you can send someone a link to it.

### Adopt golden records

The hub belongs to the Entities domain. To report on its records, a domain adopts them with **Adopt as golden records**, and Provisa builds a materialized view that the domain owns. It also relates the view to the entity's source tables and hub, both ways, and the entity's page names those relationships. They go when the view is removed or is no longer materialized. The view's columns and the rights you need are under [Golden records](ontology.md#golden-records).

### The entity map

**View ERD** on the Entities page draws your entities and the relationships that connect them. Each entity is one box for the tables that feed it, and the button on the box expands it to them. A table that only refers to an entity, such as an order holding a customer's key, stays outside the box, outlined and joined by a dashed line. Choose an entity to open its records and sources beside the diagram. See [Entity map](ontology.md#entity-map).

### Entity tools for AI clients

AI clients reach entities through the [MCP server](integrations.md#mcp-ai-agents), under the caller's own role.

| Tool | What it does |
| --- | --- |
| `list_entities` | Lists the entities, with their sources and rules |
| `describe_entity` | Gives one entity's definition, sources, aliases and exclusions |
| `resolve_entity` | Finds the hub keys a name or identifier resolves to, with scores and reasons |
| `entity_references` | Lists every source value and text mention behind a hub key |
| `entity_neighbors` | Walks to connected records, with a confidence for each |
| `request_entity_exclusion` | Asks the entity's stewards to exclude a link or a record |
| `request_entity_grounding` | Asks a column's stewards to make it a source of the entity |

An AI client cannot change an entity. The last two tools raise requests, and a steward decides them.
