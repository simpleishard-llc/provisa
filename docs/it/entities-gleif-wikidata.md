# Esempio svolto: GLEIF e Wikidata {: #worked-example-gleif-and-wikidata }

Il vostro CRM dice "Nike, Inc.". GLEIF, il registro pubblico dei Legal Entity Identifier, dice "NIKE, INC." e sa quali società possiede. Wikidata dice "Nike" e ne conosce il paese. Questa pagina riunisce i tre in un'unica entità `company`.

GLEIF e Wikidata non richiedono un'installazione particolare. Ciascuno è un'origine registrata con tabelle ordinarie, governate e aggiornate come il resto del vostro modello. A renderli dati di riferimento è il modo in cui ancorate le loro colonne: un LEI nel vostro CRM e lo stesso LEI in GLEIF sono una sola società.

Aggiungete i blocchi qui sotto al vostro `config.yaml`, unendo le voci di una sezione che compare più di una volta, o fate le stesse scelte [nella UI](#the-same-setup-in-the-ui). [Risoluzione delle entità e dati master](entity-resolution.md) spiega come vengono abbinati i record e quali tabelle costruisce Provisa. [Ontologia](ontology.md#closed-entities-and-canonical-sources) descrive ogni impostazione.

## Partire dalla propria tabella {: #start-with-your-own-table }

Il CRM contiene una riga per cliente, e le vendite hanno registrato un LEI per alcuni di essi.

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

## Aggiungere GLEIF {: #add-gleif }

GLEIF pubblica il suo registro come [file Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Scaricatene due in CSV. Il livello 1 (record LEI) dice chi è ogni entità, e il livello 2 (record di relazione) dice chi possiede chi.

I file sono larghi e i nomi delle loro colonne contengono punti, quindi riduceteli prima. DuckDB lo fa in due istruzioni:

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

Tenete solo le controllanti dirette. GLEIF riporta anche la controllante ultima di ogni entità, e caricarle entrambe disegnerebbe un secondo arco che scavalca ogni società intermedia.

Ogni LEI che caricate diventa una riga dell'entità `company`. L'intero registro ne contiene milioni, quindi aggiungete un `WHERE` alla prima istruzione se vi servono solo alcuni paesi. Un record di proprietà di cui avete escluso la controllante non disegna alcun arco.

Registrate la cartella come origine `files`, con una tabella per ogni file:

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

Il genere della relazione conta. `hierarchical` dice che la riga referenziata è il padre, ed è ciò che in seguito trasforma ogni record di proprietà in un arco tra due società.

## Aggiungere Wikidata {: #add-wikidata }

Wikidata è un'origine SPARQL il cui endpoint è pubblico e non richiede credenziali. Qui bastano due tabelle: le società quotate che hanno un LEI, e i paesi in cui si trovano.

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

Nella prima query, `P414` è la borsa valori, `P1278` il LEI e `P17` il paese. La borsa serve a tenere piccola la query: chiedere ogni elemento con un LEI supera il limite di 60 secondi dell'endpoint pubblico. `GROUP BY` restituisce ogni società una sola volta, per quante etichette o quotazioni abbia.

Perché prendere la proprietà da GLEIF se anche Wikidata ha una proprietà per l'organizzazione madre (`P749`)? Perché la modificano dei volontari, e alcuni elementi indicano sé stessi o l'un l'altro come controllante. Provisa rifiuta una gerarchia che contiene un ciclo, e nomina i record che ne fanno parte.

## Creare l'entità company {: #make-the-company-entity }

Ora dite che cosa significano le colonne. Il termine `company` porta l'entità, e i termini propri delle tre tabelle sono ciascuno un genere di società.

```yaml
glossary_terms:
- name: company
  definition: A legal entity, whichever system records it.
  domains: [crm, reference]
  approve: true
  edges:
  - { to: company, rel_type: PART_OF }
  - { to: country, rel_type: RELATED_TO }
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

Ogni colonna LEI è un identificatore nello spazio di chiavi `lei`, quindi LEI uguali vengono abbinati esattamente, qualunque cosa dicano i nomi. L'id dell'elemento Wikidata riceve uno spazio di chiavi proprio. Provisa sa già come normalizzare un LEI; un genere che nominate voi ha bisogno di regole proprie.

L'elenco canonico decide come si chiama una società. Il nome legale di GLEIF viene per primo, poi quello di Wikidata. Un cliente che nessuno dei due conosce conserva il nome che gli ha dato il vostro CRM.

La relazione gerarchica di GLEIF, `CHILD_OF`, dà a ogni società un arco verso la sua controllante diretta. La relazione di paese di Wikidata, `BASED_IN`, dà a ogni società un arco verso il suo paese. I due archi tra termini dicono lo stesso dei termini; i record sono uniti anche senza di essi.

`parent_lei` è senza ancoraggio di proposito. Ancorato accanto a `child_lei`, direbbe che una controllata e la sua controllante sono la stessa società.

## Vedere il risultato {: #see-the-result }

Provisa costruisce prima le entità e poi gli archi tra di esse, secondo la propria pianificazione. **Refresh** nella pagina Entities costruisce subito un'entità. Quando la costruzione è finita, chiedete quali clienti sono stati riconosciuti da GLEIF e Wikidata:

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

Nike è una sola riga in tutti e tre. HSBC Bank USA è in GLEIF ma non è quotata essa stessa, quindi la tabella di Wikidata non ha corrispondenza. Fourth Coffee è nota solo al vostro CRM.

La proprietà è una risalita lungo `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Restituisce ogni società al di sopra di HSBC Bank USA, fino a HSBC Holdings plc.

## La stessa configurazione nella UI {: #the-same-setup-in-the-ui }

Aggiungete la cartella GLEIF come origine di file nella pagina **Sources**, poi scegliete **Wikidata**, che compila l'endpoint e l'aggiornamento giornaliero. Registrate le tabelle in **Tables**, incollando ogni query Wikidata come tabella personalizzata. Le due relazioni vanno in **Relationships**, dove ne confermate anche il genere.

I termini si creano in **Ontology**. Date a `company` e ai termini sotto di esso gli stessi archi della configurazione, poi scegliete **Make an entity** nel pannello di `company` e confermate il ruolo di ogni colonna. Fate lo stesso per `country`. Aprite `company` nella pagina **Entities** per ordinare le sue origini canoniche e impostare le regole di `wikidata_qid`.

## Tenerlo aggiornato {: #keep-it-current }

Entrambe le origini sono servite da una replica che si aggiorna una volta al giorno (`replicate: 0`, `cache_ttl: 86400`), e un'entità viene ricostruita quando cambiano i suoi input. Wikidata non richiede altro. Per GLEIF, rieseguite le due istruzioni `COPY` su un nuovo download, da un job pianificato se lo volete ogni giorno.

Altri registri seguono lo stesso schema: ancorate l'identificatore del registro in uno spazio di chiavi che i vostri dati condividono.
