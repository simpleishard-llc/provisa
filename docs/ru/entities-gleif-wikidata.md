# Разобранный пример: GLEIF и Wikidata {: #worked-example-gleif-and-wikidata }

В вашей CRM записано "Nike, Inc.". GLEIF, публичный реестр идентификаторов юридических лиц (LEI), пишет "NIKE, INC." и знает, какими компаниями она владеет. Wikidata пишет "Nike" и знает её страну. Эта страница собирает все три в одну сущность `company`.

GLEIF и Wikidata не требуют особой установки. Каждый — это зарегистрированный источник с обычными таблицами, которые управляются и обновляются как остальная модель. Справочными данными их делает то, как вы привязываете их столбцы: LEI в вашей CRM и тот же LEI в GLEIF — одна компания.

Добавьте блоки ниже в свой `config.yaml`, объединяя записи раздела, который встречается более одного раза, или сделайте тот же выбор [в интерфейсе](#the-same-setup-in-the-ui). [Разрешение сущностей и мастер-данные](entity-resolution.md) объясняет, как сопоставляются записи и какие таблицы строит Provisa. [Онтология](ontology.md#closed-entities-and-canonical-sources) описывает каждую настройку.

## Начните со своей таблицы {: #start-with-your-own-table }

В CRM одна строка на клиента, и для некоторых отдел продаж записал LEI.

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

## Добавьте GLEIF {: #add-gleif }

GLEIF публикует свой реестр как [файлы Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Скачайте два из них в CSV. Уровень 1 (записи LEI) говорит, кто каждое лицо, а уровень 2 (записи о связях) — кто кем владеет.

Файлы широкие, а имена их столбцов содержат точки, поэтому сначала сократите их. DuckDB делает это двумя инструкциями:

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

Оставьте только прямых родителей. GLEIF сообщает и о конечном родителе каждого лица, и загрузка обоих нарисовала бы второе ребро в обход каждой промежуточной компании.

Каждый загруженный LEI становится строкой сущности `company`. Во всём реестре их миллионы, поэтому добавьте `WHERE` в первую инструкцию, если вам нужны только некоторые страны. Запись о владении, родителя которой вы исключили, ребра не рисует.

Зарегистрируйте папку как источник `files`, с таблицей для каждого файла:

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

Вид связи важен. `hierarchical` говорит, что строка, на которую ссылаются, — родитель; именно это позже превращает каждую запись о владении в ребро между двумя компаниями.

## Добавьте Wikidata {: #add-wikidata }

Wikidata — это источник SPARQL с публичной конечной точкой, которой не нужны учётные данные. Здесь хватает двух таблиц: публичные компании, у которых есть LEI, и страны, в которых они находятся.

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

В первом запросе `P414` — фондовая биржа, `P1278` — LEI, а `P17` — страна. Биржа нужна, чтобы запрос оставался небольшим: запрос всех элементов с LEI выходит за 60-секундный предел публичной конечной точки. `GROUP BY` возвращает каждую компанию один раз, сколько бы меток или листингов у неё ни было.

Зачем брать владение из GLEIF, если у Wikidata тоже есть свойство головной организации (`P749`)? Его редактируют добровольцы, и некоторые элементы называют родителем самих себя или друг друга. Provisa отклоняет иерархию, содержащую цикл, и называет записи, входящие в него.

## Сделайте сущность company {: #make-the-company-entity }

Теперь укажите, что означают столбцы. Термин `company` несёт сущность, а собственные термины трёх таблиц — каждый вид компании.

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

Каждый столбец LEI — идентификатор в пространстве ключей `lei`, поэтому равные LEI сопоставляются точно, что бы ни говорили имена. Идентификатор элемента Wikidata получает собственное пространство ключей. Provisa уже знает, как нормализовать LEI; виду, который вы называете сами, нужны собственные правила.

Канонический список решает, как называется компания. Первым идёт юридическое имя из GLEIF, затем имя из Wikidata. Клиент, которого не знает ни один из них, сохраняет имя, данное вашей CRM.

Иерархическая связь GLEIF, `CHILD_OF`, даёт каждой компании ребро к её прямому родителю. Связь страны из Wikidata, `BASED_IN`, даёт каждой компании ребро к её стране. Два ребра терминов говорят то же о терминах; записи соединяются и без них.

`parent_lei` намеренно оставлен без привязки. Привязанный рядом с `child_lei`, он говорил бы, что дочерняя компания и её родитель — одна и та же компания.

## Посмотрите на результат {: #see-the-result }

Provisa сначала строит сущности, а затем рёбра между ними, по собственному расписанию. **Refresh** на странице Entities строит сущность сразу. Когда построение закончится, спросите, каких клиентов узнали GLEIF и Wikidata:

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

Nike — одна строка во всех трёх. HSBC Bank USA есть в GLEIF, но сам не котируется на бирже, поэтому у таблицы Wikidata совпадения нет. Fourth Coffee знает только ваша CRM.

Владение — это обход вверх по `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Он возвращает каждую компанию выше HSBC Bank USA, вплоть до HSBC Holdings plc.

## Та же настройка в интерфейсе {: #the-same-setup-in-the-ui }

Добавьте папку GLEIF как источник файлов на странице **Sources**, затем выберите **Wikidata**: конечная точка и ежедневное обновление заполнятся сами. Зарегистрируйте таблицы в **Tables**, вставив каждый запрос Wikidata как пользовательскую таблицу. Две связи задаются в **Relationships**, где вы также подтверждаете их вид.

Термины создаются в **Ontology**. Дайте `company` и терминам под ним те же рёбра, что в конфигурации, затем выберите **Make an entity** на панели `company` и подтвердите роль каждого столбца. Сделайте то же для `country`. Откройте `company` на странице **Entities**, чтобы упорядочить её канонические источники и задать правила для `wikidata_qid`.

## Поддержание в актуальном состоянии {: #keep-it-current }

Оба источника обслуживаются из реплики, которая обновляется раз в день (`replicate: 0`, `cache_ttl: 86400`), а сущность перестраивается, когда меняются её входные данные. Wikidata больше ничего не нужно. Для GLEIF снова выполните две инструкции `COPY` над новой загрузкой — из запланированного задания, если это нужно ежедневно.

Другие реестры следуют тому же образцу: привяжите идентификатор реестра в пространстве ключей, общем с вашими данными.
