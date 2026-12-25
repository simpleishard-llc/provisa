# Entity Resolution and Master Data

Salesforce calls a company Acme Corp. Your ERP calls it ACME Holdings. Entity resolution decides that they are one company and gives both records one key, so a query can go from either system to the other.

Provisa includes rule-based entity resolution with limited steward controls. It is complete on its own: you need no external master data management (MDM) system to resolve entities, query them or publish golden records. If you already run one, Provisa reads its decisions and uses them first.

You make an entity from a glossary term. The [Ontology](ontology.md#entity-settings) page is the reference for its settings, and [GLEIF and Wikidata](entities-gleif-wikidata.md) builds one from public registers.

## The tables Provisa builds

Take an entity named `company`, fed by an `accounts` table in the `crm` domain and a `vendors` table in the `erp` domain. The `sales` domain has adopted its golden records.

![Entity model: the accounts and vendors tables each feed their domain's link table, both link tables join the company hub on hub_key, the values table joins the hub on hub_key, and the link tables join the golden record view by the same hub_key](images/entity-model.svg)

| Table | Name | What it holds |
| --- | --- | --- |
| Source tables | Their own | Your records. Provisa reads them and changes nothing in them. |
| Link table, one per domain | `<domain>_entity_links`, in that domain | A row for each name, identifier or key a source record is matched on, with the `hub_key` of its record |
| Hub, one per entity | The entity's name, in the Entities domain | One row and one `hub_key` per real thing |
| Values table, one per entity | `<entity>__values`, in the Entities domain | The names, identifiers and attribute values kept for each hub row |
| Golden record view | The name you give it, in the domain that adopts it | One row per record in service, with a column for each identifier kind and attribute |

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
JOIN "sales"."company_golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` names the column a link was read from. The `match` condition keeps the links that made a record part of the entity, because the table also lists near matches that did not.

The join is by value. If two accounts share a name but belong to different records, a join on the name returns both records for each account. Where a table has an identifier column that feeds the entity, join on that column instead, as Provisa's own relationship from the table to the hub does.

All of these are ordinary governed tables. They follow your domain and table rights, and a value read from a source you may not see in full is withheld from you.

## How records match

Provisa tries the strongest evidence first. A later step can add an unmatched record to a group, but it never joins two groups that an earlier step formed.

1. **Identity relationships.** Two rows joined by a confirmed [identity relationship](ontology.md#relationship-kinds) are one record. Cross-reference tables from an MDM apply here too.
2. **Identifiers.** Equal values of one kind, such as an LEI or an email address, match exactly.
3. **Names and aliases.** Names are compared after case, punctuation, accents and legal suffixes are removed. "Acme Corp" and "ACME, Inc." both become `acme`. An alias is matched as the name it stands for.

Some evidence is too weak to merge on. Set a fuzzy-match threshold and similar names are scored and listed; set a common-name threshold and a name shared by too many rows is listed as well. An identity relationship nobody has confirmed also produces only scored candidates. None of these is ever merged. Stewards see similar names on the **Alias review** tab, and accepting one makes it an alias.

Different identifiers keep records apart. When two records of one domain hold different values of the same identifier kind, they stay separate whatever else they share, a cross-reference row included. **Context Health** lists each pair under **Identifier conflicts**.

Each link keeps the evidence that placed it, in its `rung` column:

| `rung` | The link was placed by |
| --- | --- |
| `locator` | An identity relationship or a cross-reference table |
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
| Exclude a link or a whole record | It stays out on every refresh until the exclusion is reversed |

The entity's **Matching** tab lists its exclusions and reverses them. You create one through the admin API, or by approving a request an agent made over MCP.

Some things you may expect from an MDM are absent:

- Matches are not approved one by one. The rules apply to every record at each refresh.
- Nobody writes a master record by hand. Every golden value is read from a source and chosen by a rule.
- `hub_key` is not a master id with a merge history. It is a random value that Provisa makes for the record and keeps across refreshes. A record can still get a different key when it merges with another or gains a value. Join on it, but don't store it in another system as a permanent id. When two records become one, the hub row that is no longer used is marked `retired`.
- Nothing is written back to your source systems.

If you need those, run an MDM and let Provisa read it.

## With an external MDM

An MDM gives Provisa two inputs, and you can use either alone. Register its database as a source like any other.

| Input | How Provisa uses it | How it matches |
| --- | --- | --- |
| Its master table | A [canonical source](ontology.md#closed-entities-and-canonical-sources) of names, with its [aliases](ontology.md#alias-columns) | By name |
| Its crosswalk | A cross-reference table on the entity | By each system's own key, before anything else is tried |

Provisa reads the MDM and never writes to it.

### Declare a cross-reference table

An entity's edit form has a **Cross-reference tables** section, and `config.yaml` has a `crosswalks:` key. You name the columns that hold the golden id, the source system and the record's key, then map each system to a registered table. A key made of several columns also needs their order and the separator between them. **Context Health** lists each row Provisa cannot use, with the reason.

### A worked example

Salesforce holds account 1007, Acme Corp. NetSuite holds US vendor 88, ACME Holdings. Their names normalize to `acme` and `acme holdings`, so no rule joins them. Both systems also hold Globex, which matches by name.

The MDM knows better. Its crosswalk, `mdm.customer_xref`, gives the two Acme records one master id:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

Declare it on the entity:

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
    crosswalks:
    - table: mdm.customer_xref
      golden_column: master_id
      system_column: system
      key_column: record_key
      mappings:
      - { system: salesforce, table: crm.accounts }
      - system: netsuite
        table: erp.vendors
        separator: "|"
        columns: [country, vendor_no]
```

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

Before the crosswalk, the two Acme records have a hub row each:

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

## Find and check a record

Open **Context**, then **Entities**, and choose an entity. Its panel opens on **Records**, which counts the entity's records and the source rows behind them. A steward also sees how many aliases wait for review. **Find a record** searches by name, alias or identifier.

The record view reads from the top:

- **Golden record** shows each kept value, the column it came from and the rule that kept it.
- **Source records** shows every row matched to it, with its system, table and key and the evidence that matched it. A cross-reference match shows the golden id.
- **Lineage** draws the path from those rows through the hub to each golden record view.
- **Related records** draws the records of other entities it is connected to.

You see only the rows and columns your role may read. Each record has its own address, so you can send someone a link to it.

### Adopt golden records

The hub belongs to the Entities domain. To report on its records, a domain adopts them with **Adopt as golden records**, and Provisa builds a materialized view that the domain owns. The view's columns and the rights you need are under [Golden records](ontology.md#golden-records).

### The entity map

The **Map** tab draws your entities and the table relationships that connect them, each under its own name. Choose an entity to see the terms, columns and tables behind it. Tables that feed the entity come first, drawn solid under **Sources**. A table that only refers to it, such as an order holding a customer's key, comes after, outlined and joined by a dashed line.

### Entity tools for agents

Agents reach entities through the [MCP server](integrations.md#mcp-ai-agents), under the caller's own role.

| Tool | What it does |
| --- | --- |
| `list_entities` | Lists the entities, with their sources and rules |
| `describe_entity` | Gives one entity's definition, sources, aliases and exclusions |
| `resolve_entity` | Finds the hub keys a name or identifier resolves to, with scores and reasons |
| `entity_references` | Lists every source value and text mention behind a hub key |
| `entity_neighbors` | Walks to connected records, with a confidence for each |
| `request_entity_exclusion` | Asks the entity's stewards to exclude a link or a record |
| `request_entity_grounding` | Asks a column's stewards to make it a source of the entity |

An agent cannot change an entity. The last two tools raise requests, and a steward decides them.
