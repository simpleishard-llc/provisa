# Durchgearbeitetes Beispiel: GLEIF und Wikidata {: #worked-example-gleif-and-wikidata }

Ihr CRM sagt „Nike, Inc.“. GLEIF, das öffentliche Register der Legal Entity Identifier, sagt „NIKE, INC.“ und weiß, welche Unternehmen ihm gehören. Wikidata sagt „Nike“ und kennt das Land. Diese Seite führt die drei zu einer Entität `company` zusammen.

GLEIF und Wikidata brauchen keine besondere Installation. Jedes ist eine registrierte Quelle mit gewöhnlichen Tabellen, gesteuert und aufgefrischt wie der Rest Ihres Modells. Zu Referenzdaten macht sie die Art, wie Sie ihre Spalten verankern: Eine LEI in Ihrem CRM und dieselbe LEI in GLEIF sind ein Unternehmen.

Fügen Sie die folgenden Blöcke in Ihre `config.yaml` ein und führen Sie die Einträge eines Abschnitts zusammen, der mehr als einmal vorkommt, oder treffen Sie dieselben Festlegungen [in der UI](#the-same-setup-in-the-ui). [Entitätsauflösung und Stammdaten](entity-resolution.md) erklärt, wie Datensätze zugeordnet werden und welche Tabellen Provisa aufbaut. [Ontologie](ontology.md#closed-entities-and-canonical-sources) behandelt jede Einstellung.

## Mit Ihrer eigenen Tabelle beginnen {: #start-with-your-own-table }

Das CRM enthält eine Zeile je Kunde, und der Vertrieb hat für einige eine LEI erfasst.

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

## GLEIF hinzufügen {: #add-gleif }

GLEIF veröffentlicht sein Register als [Golden-Copy-Dateien](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Laden Sie zwei davon als CSV herunter. Level 1 (LEI-Datensätze) sagt, wer jede Entität ist, und Level 2 (Beziehungsdatensätze), wem wer gehört.

Die Dateien sind breit, und ihre Spaltennamen enthalten Punkte, also kürzen Sie sie zuerst. DuckDB erledigt das mit zwei Anweisungen:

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

Behalten Sie nur die direkten Muttergesellschaften. GLEIF meldet auch die oberste Muttergesellschaft jeder Entität, und beide zu laden würde eine zweite Kante an jedem Unternehmen dazwischen vorbei zeichnen.

Jede LEI, die Sie laden, wird zu einer Zeile der Entität `company`. Das ganze Register enthält Millionen, also fügen Sie der ersten Anweisung ein `WHERE` hinzu, wenn Sie nur einige Länder brauchen. Ein Eigentumsdatensatz, dessen Muttergesellschaft Sie ausgelassen haben, zeichnet keine Kante.

Registrieren Sie den Ordner als `files`-Quelle, mit einer Tabelle für jede Datei:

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

Die Art der Beziehung ist wichtig. `hierarchical` sagt, dass die referenzierte Zeile die übergeordnete ist, und genau das macht später aus jedem Eigentumsdatensatz eine Kante zwischen zwei Unternehmen.

## Wikidata hinzufügen {: #add-wikidata }

Wikidata ist eine SPARQL-Quelle, deren Endpunkt öffentlich ist und keine Anmeldedaten verlangt. Zwei Tabellen genügen hier: börsennotierte Unternehmen mit einer LEI und die Länder, in denen sie sitzen.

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

In der ersten Abfrage ist `P414` die Börse, `P1278` die LEI und `P17` das Land. Die Börse steht dort, um die Abfrage klein zu halten: Alle Objekte mit einer LEI abzufragen überschreitet das 60-Sekunden-Limit des öffentlichen Endpunkts. `GROUP BY` liefert jedes Unternehmen einmal, gleich wie viele Labels oder Notierungen es hat.

Warum die Eigentumsverhältnisse aus GLEIF nehmen, wenn auch Wikidata eine Eigenschaft für die Mutterorganisation hat (`P749`)? Weil Freiwillige sie bearbeiten und manche Objekte sich selbst oder einander als übergeordnet nennen. Provisa lehnt eine Hierarchie ab, die eine Schleife enthält, und nennt die Datensätze darin.

## Die Entität company anlegen {: #make-the-company-entity }

Sagen Sie nun, was die Spalten bedeuten. Der Begriff `company` trägt die Entität, und die eigenen Begriffe der drei Tabellen sind jeweils eine Art von Unternehmen.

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

Jede LEI-Spalte ist eine Kennung im Schlüsselraum `lei`, daher werden gleiche LEIs exakt zugeordnet, was auch immer die Namen sagen. Die Wikidata-Objekt-ID bekommt einen eigenen Schlüsselraum. Wie eine LEI normalisiert wird, weiß Provisa bereits; eine Art, die Sie selbst benennen, braucht eigene Regeln.

Die kanonische Liste entscheidet, wie ein Unternehmen heißt. Der juristische Name von GLEIF steht an erster Stelle, dann der von Wikidata. Ein Kunde, den keines von beiden kennt, behält den Namen aus Ihrem CRM.

Die hierarchische Beziehung von GLEIF, `CHILD_OF`, gibt jedem Unternehmen eine Kante zu seiner direkten Muttergesellschaft. Die Länderbeziehung von Wikidata, `BASED_IN`, gibt jedem Unternehmen eine Kante zu seinem Land. Die beiden Begriffskanten sagen dasselbe über die Begriffe; die Datensätze werden auch ohne sie verbunden.

`parent_lei` hat absichtlich keine Verankerung. Neben `child_lei` verankert, würde es sagen, dass eine Tochter und ihre Mutter dasselbe Unternehmen sind.

## Das Ergebnis ansehen {: #see-the-result }

Provisa baut zuerst die Entitäten und dann die Kanten zwischen ihnen, nach seinem eigenen Zeitplan. **Refresh** auf der Seite Entities baut eine Entität sofort. Wenn der Aufbau fertig ist, fragen Sie, welche Kunden GLEIF und Wikidata erkannt haben:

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

Nike ist in allen dreien eine Zeile. HSBC Bank USA steht in GLEIF, ist aber selbst nicht börsennotiert, daher hat die Tabelle von Wikidata keine Entsprechung. Fourth Coffee kennt nur Ihr CRM.

Die Eigentumsverhältnisse sind ein Weg entlang `CHILD_OF` nach oben:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Er liefert jedes Unternehmen über HSBC Bank USA, bis hinauf zu HSBC Holdings plc.

## Dieselbe Einrichtung in der UI {: #the-same-setup-in-the-ui }

Fügen Sie den GLEIF-Ordner auf der Seite **Sources** als Dateiquelle hinzu und wählen Sie dann **Wikidata**; das füllt den Endpunkt und die tägliche Auffrischung aus. Registrieren Sie die Tabellen auf **Tables** und fügen Sie dabei jede Wikidata-Abfrage als eigene Tabelle ein. Die beiden Beziehungen kommen auf **Relationships**, wo Sie auch ihre Art bestätigen.

Die Begriffe entstehen auf **Ontology**. Geben Sie `company` und den Begriffen darunter dieselben Kanten wie in der Konfiguration, wählen Sie dann **Make an entity** im Panel von `company` und bestätigen Sie die Rolle jeder Spalte. Tun Sie dasselbe für `country`. Öffnen Sie `company` auf der Seite **Entities**, um seine kanonischen Quellen zu reihen und die Regeln für `wikidata_qid` festzulegen.

## Aktuell halten {: #keep-it-current }

Beide Quellen werden aus einem Replikat bedient, das sich einmal am Tag auffrischt (`replicate: 0`, `cache_ttl: 86400`), und eine Entität wird neu aufgebaut, wenn sich ihre Eingaben ändern. Wikidata braucht nichts weiter. Für GLEIF führen Sie die beiden `COPY`-Anweisungen mit einem neuen Download erneut aus, aus einem geplanten Job, wenn Sie es täglich wollen.

Andere Register folgen demselben Muster: Verankern Sie die Kennung des Registers in einem Schlüsselraum, den Ihre Daten teilen.
