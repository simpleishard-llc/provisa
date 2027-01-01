# Exemple détaillé : GLEIF et Wikidata {: #worked-example-gleif-and-wikidata }

Votre CRM dit « Nike, Inc. ». GLEIF, le registre public des Legal Entity Identifiers, dit « NIKE, INC. » et sait quelles sociétés elle possède. Wikidata dit « Nike » et connaît son pays. Cette page réunit les trois en une seule entité `company`.

GLEIF et Wikidata ne demandent aucune installation particulière. Chacun est une source enregistrée avec des tables ordinaires, gouvernées et rafraîchies comme le reste de votre modèle. Ce qui en fait des données de référence, c'est la façon dont vous ancrez leurs colonnes : un LEI dans votre CRM et le même LEI dans GLEIF sont une seule société.

Ajoutez les blocs ci-dessous à votre `config.yaml`, en fusionnant les entrées d'une section qui apparaît plus d'une fois, ou faites les mêmes choix [dans l'UI](#the-same-setup-in-the-ui). [Résolution d'entités et données de référence](entity-resolution.md) explique comment les enregistrements sont rapprochés et quelles tables Provisa construit. [Ontologie](ontology.md#closed-entities-and-canonical-sources) couvre chaque réglage.

## Commencer par votre propre table {: #start-with-your-own-table }

Le CRM contient une ligne par client, et les ventes ont consigné un LEI pour certains d'entre eux.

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

## Ajouter GLEIF {: #add-gleif }

GLEIF publie son registre sous forme de [fichiers Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Téléchargez-en deux au format CSV. Le niveau 1 (enregistrements LEI) dit qui est chaque entité, et le niveau 2 (enregistrements de relations) dit qui possède qui.

Les fichiers sont larges et leurs noms de colonnes contiennent des points : réduisez-les donc d'abord. DuckDB le fait en deux instructions :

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

Ne gardez que les sociétés mères directes. GLEIF indique aussi la société mère ultime de chaque entité, et charger les deux tracerait une seconde arête par-dessus chaque société intermédiaire.

Chaque LEI que vous chargez devient une ligne de l'entité `company`. Le registre entier en contient des millions : ajoutez donc un `WHERE` à la première instruction si vous n'avez besoin que de certains pays. Un enregistrement de détention dont vous avez écarté la société mère ne trace aucune arête.

Enregistrez le dossier comme source `files`, avec une table pour chaque fichier :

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

Le genre de la relation compte. `hierarchical` dit que la ligne référencée est le parent, et c'est ce qui transforme ensuite chaque enregistrement de détention en une arête entre deux sociétés.

## Ajouter Wikidata {: #add-wikidata }

Wikidata est une source SPARQL dont le point de terminaison est public et ne prend aucun identifiant de connexion. Deux tables suffisent ici : les sociétés cotées qui ont un LEI, et les pays où elles se trouvent.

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

Dans la première requête, `P414` est la place boursière, `P1278` le LEI et `P17` le pays. La place boursière est là pour garder la requête petite : demander tous les éléments qui ont un LEI dépasse la limite de 60 secondes du point de terminaison public. `GROUP BY` renvoie chaque société une seule fois, quel que soit son nombre de libellés ou de cotations.

Pourquoi prendre la détention dans GLEIF alors que Wikidata a aussi une propriété d'organisation mère (`P749`) ? Parce que des bénévoles la modifient, et que certains éléments se nomment eux-mêmes ou l'un l'autre comme parent. Provisa refuse une hiérarchie qui contient une boucle, et nomme les enregistrements qui la forment.

## Créer l'entité company {: #make-the-company-entity }

Dites maintenant ce que signifient les colonnes. Le terme `company` porte l'entité, et les termes propres aux trois tables sont chacun un genre de société.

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

Chaque colonne LEI est un identifiant dans l'espace de clés `lei` : des LEI égaux sont donc rapprochés exactement, quoi que disent les noms. L'identifiant d'élément Wikidata reçoit son propre espace de clés. Provisa sait déjà comment normaliser un LEI ; un genre que vous nommez vous-même a besoin de ses propres règles.

La liste canonique décide du nom d'une société. Le nom légal de GLEIF vient en premier, puis celui de Wikidata. Un client que ni l'un ni l'autre ne connaît garde le nom que votre CRM lui a donné.

La relation hiérarchique de GLEIF, `CHILD_OF`, donne à chaque société une arête vers sa société mère directe. La relation de pays de Wikidata, `BASED_IN`, donne à chaque société une arête vers son pays. Les deux arêtes de termes disent la même chose des termes ; les enregistrements sont reliés sans elles.

`parent_lei` n'a volontairement aucun ancrage. Ancré à côté de `child_lei`, il dirait qu'une filiale et sa société mère sont la même société.

## Voir le résultat {: #see-the-result }

Provisa construit d'abord les entités puis les arêtes entre elles, selon son propre calendrier. **Refresh** sur la page Entities construit une entité immédiatement. Quand la construction est terminée, demandez quels clients GLEIF et Wikidata ont reconnus :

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

Nike est une seule ligne dans les trois. HSBC Bank USA est dans GLEIF mais n'est pas elle-même cotée : la table de Wikidata n'a donc pas de correspondance. Fourth Coffee n'est connue que de votre CRM.

La détention se parcourt en remontant `CHILD_OF` :

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Cela renvoie toutes les sociétés au-dessus de HSBC Bank USA, jusqu'à HSBC Holdings plc.

## La même configuration dans l'UI {: #the-same-setup-in-the-ui }

Ajoutez le dossier GLEIF comme source de fichiers sur la page **Sources**, puis choisissez **Wikidata**, ce qui remplit le point de terminaison et le rafraîchissement quotidien. Enregistrez les tables sur **Tables**, en collant chaque requête Wikidata comme table personnalisée. Les deux relations vont sur **Relationships**, où vous confirmez aussi leur genre.

Les termes se créent sur **Ontology**. Donnez à `company` et aux termes en dessous les mêmes arêtes que dans la configuration, puis choisissez **Make an entity** dans le panneau de `company` et confirmez le rôle de chaque colonne. Faites de même pour `country`. Ouvrez `company` sur la page **Entities** pour classer ses sources canoniques et définir les règles de `wikidata_qid`.

## Le garder à jour {: #keep-it-current }

Les deux sources sont servies depuis une réplique qui se rafraîchit une fois par jour (`replicate: 0`, `cache_ttl: 86400`), et une entité est reconstruite quand ses entrées changent. Wikidata n'a besoin de rien de plus. Pour GLEIF, relancez les deux instructions `COPY` sur un nouveau téléchargement, depuis une tâche planifiée si vous le voulez chaque jour.

D'autres registres suivent le même schéma : ancrez l'identifiant du registre dans un espace de clés que vos données partagent.
