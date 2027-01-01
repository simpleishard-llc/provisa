# Ejemplo práctico: GLEIF y Wikidata {: #worked-example-gleif-and-wikidata }

Su CRM dice "Nike, Inc.". GLEIF, el registro público de Legal Entity Identifiers, dice "NIKE, INC." y sabe qué empresas posee. Wikidata dice "Nike" y conoce su país. Esta página reúne los tres en una sola entidad `company`.

GLEIF y Wikidata no necesitan ninguna instalación especial. Cada uno es un origen registrado con tablas corrientes, gobernadas y refrescadas como el resto de su modelo. Lo que los convierte en datos de referencia es la forma en que ancla sus columnas: un LEI de su CRM y el mismo LEI de GLEIF son una sola empresa.

Añada los bloques siguientes a su `config.yaml`, combinando las entradas de una sección que aparece más de una vez, o tome las mismas decisiones [en la UI](#the-same-setup-in-the-ui). [Resolución de entidades y datos maestros](entity-resolution.md) explica cómo se emparejan los registros y qué tablas construye Provisa. [Ontología](ontology.md#closed-entities-and-canonical-sources) trata cada ajuste.

## Empezar con su propia tabla {: #start-with-your-own-table }

El CRM contiene una fila por cliente, y ventas anotó un LEI para algunos de ellos.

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

## Añadir GLEIF {: #add-gleif }

GLEIF publica su registro como [archivos Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Descargue dos de ellos en CSV. El nivel 1 (registros LEI) dice quién es cada entidad, y el nivel 2 (registros de relaciones) dice quién posee a quién.

Los archivos son anchos y los nombres de sus columnas contienen puntos, así que recórtelos primero. DuckDB lo hace en dos sentencias:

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

Conserve solo las matrices directas. GLEIF también informa de la matriz última de cada entidad, y cargar ambas dibujaría una segunda arista por encima de cada empresa intermedia.

Cada LEI que carga se convierte en una fila de la entidad `company`. El registro entero contiene millones, así que añada un `WHERE` a la primera sentencia si solo necesita algunos países. Un registro de propiedad cuya matriz dejó fuera no dibuja ninguna arista.

Registre la carpeta como un origen `files`, con una tabla por cada archivo:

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

El tipo de la relación importa. `hierarchical` dice que la fila referenciada es el padre, que es lo que después convierte cada registro de propiedad en una arista entre dos empresas.

## Añadir Wikidata {: #add-wikidata }

Wikidata es un origen SPARQL cuyo endpoint es público y no requiere credenciales. Aquí bastan dos tablas: las empresas cotizadas que tienen un LEI, y los países en los que están.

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

En la primera consulta, `P414` es la bolsa de valores, `P1278` el LEI y `P17` el país. La bolsa está ahí para que la consulta sea pequeña: pedir todos los elementos con un LEI supera el límite de 60 segundos del endpoint público. `GROUP BY` devuelve cada empresa una vez, tenga las denominaciones o cotizaciones que tenga.

¿Por qué tomar la propiedad de GLEIF si Wikidata también tiene una propiedad de organización matriz (`P749`)? Porque la editan voluntarios, y algunos elementos se nombran a sí mismos o entre sí como matriz. Provisa rechaza una jerarquía que contiene un bucle, y nombra los registros que lo forman.

## Crear la entidad company {: #make-the-company-entity }

Ahora diga qué significan las columnas. El término `company` lleva la entidad, y los términos propios de las tres tablas son cada uno una clase de empresa.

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

Cada columna LEI es un identificador en el espacio de claves `lei`, así que los LEI iguales se emparejan con exactitud, digan lo que digan los nombres. El id de elemento de Wikidata recibe un espacio de claves propio. Provisa ya sabe cómo normalizar un LEI; una clase que nombre usted necesita sus propias reglas.

La lista canónica decide cómo se llama una empresa. El nombre legal de GLEIF va primero, y después el de Wikidata. Un cliente que ninguno de los dos conoce conserva el nombre que le dio su CRM.

La relación jerárquica de GLEIF, `CHILD_OF`, da a cada empresa una arista hacia su matriz directa. La relación de país de Wikidata, `BASED_IN`, da a cada empresa una arista hacia su país. Las dos aristas de términos dicen lo mismo de los términos; los registros se unen sin ellas.

`parent_lei` no tiene anclaje a propósito. Anclado junto a `child_lei`, diría que una filial y su matriz son la misma empresa.

## Ver el resultado {: #see-the-result }

Provisa construye primero las entidades y después las aristas entre ellas, según su propio calendario. **Refresh** en la página Entities construye una entidad de inmediato. Cuando la construcción haya terminado, pregunte qué clientes reconocieron GLEIF y Wikidata:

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

Nike es una sola fila en los tres. HSBC Bank USA está en GLEIF pero no cotiza por sí misma, así que la tabla de Wikidata no tiene coincidencia. A Fourth Coffee solo la conoce su CRM.

La propiedad es un recorrido hacia arriba por `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Devuelve todas las empresas por encima de HSBC Bank USA, hasta HSBC Holdings plc.

## La misma configuración en la UI {: #the-same-setup-in-the-ui }

Añada la carpeta de GLEIF como origen de archivos en la página **Sources**, y elija después **Wikidata**, que rellena el endpoint y el refresco diario. Registre las tablas en **Tables**, pegando cada consulta de Wikidata como tabla personalizada. Las dos relaciones van en **Relationships**, donde también confirma su tipo.

Los términos se crean en **Ontology**. Dé a `company` y a los términos que están debajo las mismas aristas que en la configuración, elija después **Make an entity** en el panel de `company` y confirme el rol de cada columna. Haga lo mismo con `country`. Abra `company` en la página **Entities** para ordenar sus orígenes canónicos y establecer las reglas de `wikidata_qid`.

## Mantenerlo al día {: #keep-it-current }

Ambos orígenes se sirven desde una réplica que se refresca una vez al día (`replicate: 0`, `cache_ttl: 86400`), y una entidad se reconstruye cuando cambian sus entradas. Wikidata no necesita nada más. Para GLEIF, vuelva a ejecutar las dos sentencias `COPY` con una descarga nueva, desde un trabajo programado si lo quiere a diario.

Otros registros siguen el mismo patrón: ancle el identificador del registro en un espacio de claves que compartan sus datos.
