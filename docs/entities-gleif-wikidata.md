# Worked Example: GLEIF and Wikidata

Your CRM says "Nike, Inc.". GLEIF, the public register of Legal Entity Identifiers, says "NIKE, INC." and knows which companies it owns. Wikidata says "Nike" and knows its country. This page joins the three into one `company` entity.

GLEIF and Wikidata need no special install. Each is a registered source with ordinary tables, governed and refreshed like the rest of your model. What makes them reference data is the way you ground their columns: an LEI in your CRM and the same LEI in GLEIF are one company.

Add the blocks below to your `config.yaml`, merging the entries of a section that appears more than once, or make the same choices [in the UI](#the-same-setup-in-the-ui). [Entity Resolution and Master Data](entity-resolution.md) explains how records match and which tables Provisa builds. [Ontology](ontology.md#closed-entities-and-canonical-sources) covers each setting.

## Start with your own table

The CRM holds one row per customer, and sales recorded an LEI for some of them.

```yaml
naming:
  use_domains: true
domains:
- id: crm
- id: reference
  description: Reference data from outside the company
sources:
- id: crm
  type: postgresql
  host: crm-db.example.com
  port: 5432
  database: crm
  username: provisa_reader
  password: ${env:CRM_PASSWORD}
tables:
- source_id: crm
  domain_id: crm
  schema: public
  table: customers
  class_term: customer
  columns:
  - { name: customer_id, data_type: integer, is_primary_key: true, visible_to: [org_admin] }
  - { name: customer_name, data_type: varchar, visible_to: [org_admin] }
  - { name: lei, data_type: varchar, visible_to: [org_admin] }
```

## Add GLEIF

GLEIF publishes its register as [Golden Copy files](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Download two of them as CSV. Level 1 (LEI records) says who each entity is, and level 2 (relationship records) says who owns whom.

The files are wide and their column names contain dots, so cut them down first. DuckDB does it in two statements:

```sql
COPY (
  SELECT "LEI" AS lei,
         "Entity.LegalName" AS legal_name,
         "Entity.HeadquartersAddress.Country" AS headquarters_country,
         "Entity.EntityStatus" AS entity_status
  FROM read_csv('lei2-golden-copy.csv', all_varchar = true)
) TO '/data/gleif/gleif_entities.csv' (HEADER);

COPY (
  SELECT "Relationship.StartNode.NodeID" AS child_lei,
         "Relationship.EndNode.NodeID" AS parent_lei
  FROM read_csv('rr-golden-copy.csv', all_varchar = true)
  WHERE "Relationship.RelationshipType" = 'IS_DIRECTLY_CONSOLIDATED_BY'
    AND "Relationship.RelationshipStatus" = 'ACTIVE'
) TO '/data/gleif/gleif_parents.csv' (HEADER);
```

Keep only the direct parents. GLEIF also reports each entity's ultimate parent, and loading both would draw a second edge past every company in between.

Every LEI you load becomes a row of the `company` entity. The whole register holds millions, so add a `WHERE` to the first statement if you only need some countries. An ownership record whose parent you left out draws no edge.

Register the folder as a `files` source, with a table for each file:

```yaml
sources:
- id: gleif
  type: files
  path: /data/gleif
  replicate: 0
  cache_ttl: 86400
tables:
- source_id: gleif
  domain_id: reference
  schema: gleif
  table: gleif_entities
  class_term: gleif entity
  columns:
  - { name: lei, data_type: varchar, is_primary_key: true, visible_to: [org_admin] }
  - { name: legal_name, data_type: varchar, visible_to: [org_admin] }
  - { name: headquarters_country, data_type: varchar, visible_to: [org_admin] }
  - { name: entity_status, data_type: varchar, visible_to: [org_admin] }
- source_id: gleif
  domain_id: reference
  schema: gleif
  table: gleif_parents
  class_term: gleif parent
  columns:
  - { name: child_lei, data_type: varchar, is_primary_key: true, visible_to: [org_admin] }
  - { name: parent_lei, data_type: varchar, visible_to: [org_admin] }
relationships:
- id: gleif-parent
  alias: CHILD_OF
  relation_kind: hierarchical
  relation_kind_confirmed: true
  cardinality: many-to-one
  source_table_id: gleif_parents
  source_column: parent_lei
  target_table_id: gleif_entities
  target_column: lei
```

The relationship's kind matters. `hierarchical` says the referenced row is the parent, which is what later turns each ownership record into an edge between two companies.

## Add Wikidata

Wikidata is a SPARQL source whose endpoint is public and takes no credential. Two tables are enough here: listed companies that have an LEI, and the countries they are in.

```yaml
sources:
- id: wikidata
  type: sparql
  host: https://query.wikidata.org/sparql
  federation_hints: { brand: wikidata }
  replicate: 0
  cache_ttl: 86400
tables:
- source_id: wikidata
  domain_id: reference
  schema: sparql
  table: wikidata_companies
  class_term: wikidata company
  query_template: |
    PREFIX wdt: <http://www.wikidata.org/prop/direct/>
    PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
    SELECT (STRAFTER(STR(?c), "/entity/") AS ?qid) (MIN(?label) AS ?name)
           (MIN(?code) AS ?lei) (MIN(?in) AS ?country_qid)
    WHERE {
      ?c wdt:P414 ?exchange ; wdt:P1278 ?code ; wdt:P17 ?country ; rdfs:label ?label .
      FILTER(LANG(?label) IN ("en", "mul"))
      BIND(STRAFTER(STR(?country), "/entity/") AS ?in)
    }
    GROUP BY ?c
  columns:
  - { name: qid, data_type: text, is_primary_key: true, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
  - { name: lei, data_type: text, visible_to: [org_admin] }
  - { name: country_qid, data_type: text, visible_to: [org_admin] }
- source_id: wikidata
  domain_id: reference
  schema: sparql
  table: wikidata_countries
  class_term: country
  query_template: |
    PREFIX wdt: <http://www.wikidata.org/prop/direct/>
    PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
    SELECT (STRAFTER(STR(?c), "/entity/") AS ?qid) (MIN(?label) AS ?name)
           (MIN(?code) AS ?iso_alpha2)
    WHERE {
      ?c wdt:P297 ?code ; rdfs:label ?label .
      FILTER(LANG(?label) IN ("en", "mul"))
    }
    GROUP BY ?c
  columns:
  - { name: qid, data_type: text, is_primary_key: true, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
  - { name: iso_alpha2, data_type: text, visible_to: [org_admin] }
relationships:
- id: wikidata-company-country
  alias: BASED_IN
  relation_kind: related
  relation_kind_confirmed: true
  cardinality: many-to-one
  source_table_id: wikidata_companies
  source_column: country_qid
  target_table_id: wikidata_countries
  target_column: qid
```

In the first query, `P414` is the stock exchange, `P1278` the LEI and `P17` the country. The exchange is there to keep the query small: asking for every item with an LEI runs past the public endpoint's 60-second limit. `GROUP BY` returns each company once, however many labels or listings it has.

Why take ownership from GLEIF when Wikidata also has a parent organization property (`P749`)? Because volunteers edit it, and some items name themselves or each other as parent. Provisa refuses a hierarchy that contains a loop, and names the records in it.

## Make the company entity

Now say what the columns mean. The `company` term carries the entity, and the three tables' own terms are each a kind of company.

```yaml
glossary_terms:
- name: company
  definition: A legal entity, whichever system records it.
  domains: [crm, reference]
  approve: true
  edges:
  - { to: company, rel_type: PART_OF, alias: CHILD_OF }
  - { to: country, rel_type: RELATED_TO, alias: BASED_IN }
  entity:
    groundings:
    - { table: customers, column: customer_name, role: name, term: customer }
    - { table: customers, column: lei, role: identifier, key_space: lei, term: customer lei }
    - { table: gleif_entities, column: lei, role: identifier, key_space: lei, term: gleif entity }
    - { table: gleif_entities, column: legal_name, role: name, term: gleif entity }
    - { table: gleif_parents, column: child_lei, role: identifier, key_space: lei, term: gleif parent }
    - { table: wikidata_companies, column: qid, role: identifier, key_space: wikidata_qid, term: wikidata company }
    - { table: wikidata_companies, column: lei, role: identifier, key_space: lei, term: wikidata company lei }
    - { table: wikidata_companies, column: name, role: name, term: wikidata company }
    canonical:
    - { table: gleif_entities, column: legal_name }
    - { table: wikidata_companies, column: name }
    normalization:
      identifier:
        wikidata_qid: [trim, uppercase]
- name: country
  definition: A country or territory with an ISO 3166-1 code.
  domains: [reference]
  approve: true
  entity:
    groundings:
    - { table: wikidata_countries, column: qid, role: identifier, key_space: wikidata_qid }
    - { table: wikidata_countries, column: name, role: name }
    normalization:
      identifier:
        wikidata_qid: [trim, uppercase]
- name: customer
  definition: A company that buys from us.
  domains: [crm]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: customer lei
  definition: The Legal Entity Identifier sales recorded for a customer.
  domains: [crm]
  approve: true
- name: gleif entity
  definition: A legal entity as GLEIF registers it.
  domains: [reference]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: gleif parent
  definition: A legal entity that GLEIF records as consolidated by a direct parent.
  domains: [reference]
  approve: true
- name: wikidata company
  definition: A listed company as Wikidata describes it.
  domains: [reference]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: wikidata company lei
  definition: The Legal Entity Identifier Wikidata holds for a company.
  domains: [reference]
  approve: true
```

Every LEI column is an identifier in the `lei` key space, so equal LEIs match exactly, whatever the names say. The Wikidata item id gets a key space of its own. Provisa already knows how to normalize an LEI; a kind you name yourself needs its own rules.

The canonical list decides what a company is called. GLEIF's legal name ranks first, then Wikidata's. A customer that neither one knows keeps the name your CRM gave it.

GLEIF's hierarchical relationship, `CHILD_OF`, gives each company an edge to its direct parent. Wikidata's country relationship, `BASED_IN`, gives each company an edge to its country. The two term edges say the same of the terms; the records are joined without them.

`parent_lei` has no grounding on purpose. Grounded beside `child_lei`, it would say that a child and its parent are the same company.

## See the result

Provisa builds the entities first and then the edges between them, on its own schedule. **Refresh** on the Entities page builds one entity at once. When the build is done, ask which customers GLEIF and Wikidata recognized:

```sql
SELECT c.customer_name, h.display_name, g.raw_value AS gleif_lei, w.raw_value AS wikidata_item
FROM "crm"."customers" AS c
JOIN "crm"."crm_entity_links" AS l
  ON l.raw_value = c.customer_name AND l.source_ref = 'customers.customer_name'
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
LEFT JOIN "reference"."reference_entity_links" AS g
  ON g.hub_key = h.hub_key AND g.source_ref = 'gleif_entities.lei'
LEFT JOIN "reference"."reference_entity_links" AS w
  ON w.hub_key = h.hub_key AND w.source_ref = 'wikidata_companies.qid'
ORDER BY c.customer_name
```

| customer_name | display_name | gleif_lei | wikidata_item |
| --- | --- | --- | --- |
| Fourth Coffee | Fourth Coffee | | |
| HSBC Bank USA, N.A. | HSBC BANK USA, NATIONAL ASSOCIATION | 1IE8VN30JCEQV1H4R804 | |
| Nike, Inc. | NIKE, INC. | 787RXPR0UX0O0XUXPZ81 | Q483915 |

Nike is one row in all three. HSBC Bank USA is in GLEIF but is not listed itself, so Wikidata's table has no match. Fourth Coffee is known only to your CRM.

Ownership is a walk up `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

It returns every company above HSBC Bank USA, up to HSBC Holdings plc.

## The same setup in the UI

Add the GLEIF folder as a files source on the **Sources** page, then pick **Wikidata**, which fills in the endpoint and the daily refresh. Register the tables on **Tables**, pasting each Wikidata query as a custom table. The two relationships go on **Relationships**, where you also confirm their kinds.

The terms are made on **Ontology**. Give `company` and the terms below it the same edges as in the configuration, then choose **Make an entity** in the panel of `company` and confirm the role of each column. Do the same for `country`. Open `company` on the **Entities** page to rank its canonical sources and to set the rules for `wikidata_qid`.

## Keep it current

Both sources are served from a replica that refreshes once a day (`replicate: 0`, `cache_ttl: 86400`), and an entity rebuilds when its inputs change. Wikidata needs nothing more. For GLEIF, rerun the two `COPY` statements on a new download, from a scheduled job if you want it daily.

Other registers follow the same pattern: ground the register's identifier in a key space your data shares.
