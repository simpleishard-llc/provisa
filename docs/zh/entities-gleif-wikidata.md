# 实例演练：GLEIF 和 Wikidata {: #worked-example-gleif-and-wikidata }

您的 CRM 写的是“Nike, Inc.”。法人机构识别编码（LEI）的公共登记机构 GLEIF 写的是“NIKE, INC.”，并且知道它拥有哪些公司。Wikidata 写的是“Nike”，并且知道它所在的国家/地区。本页把三者合为一个 `company` 实体。

GLEIF 和 Wikidata 不需要特别安装。每个都是已注册的数据源，带有普通的表，与模型的其余部分一样受到治理和刷新。使它们成为参考数据的，是您锚定其列的方式：CRM 中的 LEI 与 GLEIF 中相同的 LEI 就是同一家公司。

把下面的代码块加到您的 `config.yaml`，合并多次出现的部分中的条目，或者[在 UI 中](#the-same-setup-in-the-ui)做出同样的选择。[实体解析与主数据](entity-resolution.md)说明记录如何匹配，以及 Provisa 会构建哪些表。[本体](ontology.md#closed-entities-and-canonical-sources)介绍了每个设置。

## 从您自己的表开始 {: #start-with-your-own-table }

CRM 每个客户一行，销售部门为其中一些客户记录了 LEI。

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

## 添加 GLEIF {: #add-gleif }

GLEIF 以 [Golden Copy 文件](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy)的形式发布其登记数据。以 CSV 下载其中两个。第 1 级（LEI 记录）说明每个实体是谁，第 2 级（关系记录）说明谁拥有谁。

这些文件很宽，列名中还带有点号，因此请先精简它们。DuckDB 用两条语句即可完成：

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

只保留直接母公司。GLEIF 还会报告每个实体的最终母公司，两者都加载会画出第二条边，绕过中间的每一家公司。

您加载的每个 LEI 都会成为 `company` 实体的一行。完整的登记数据有数百万条，因此如果只需要部分国家/地区，请在第一条语句中加上 `WHERE`。母公司被您排除的所有权记录不会画出边。

把该文件夹注册为 `files` 数据源，每个文件一张表：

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

关系的种类很重要。`hierarchical` 说明所引用的行是父级，之后正是它把每条所有权记录变成两家公司之间的一条边。

## 添加 Wikidata {: #add-wikidata }

Wikidata 是一个 SPARQL 数据源，其终结点是公开的，不需要凭据。这里两张表就够了：拥有 LEI 的上市公司，以及它们所在的国家/地区。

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

在第一个查询中，`P414` 是证券交易所，`P1278` 是 LEI，`P17` 是国家/地区。加上交易所是为了让查询保持较小：请求每个带有 LEI 的条目会超出公共终结点的 60 秒限制。`GROUP BY` 让每家公司只返回一次，无论它有多少标签或上市记录。

既然 Wikidata 也有母组织属性（`P749`），为什么要从 GLEIF 获取所有权？它由志愿者编辑，有些条目把自己或彼此列为母组织。Provisa 会拒绝含有循环的层次结构，并指明其中的记录。

## 建立公司实体 {: #make-the-company-entity }

现在说明各列的含义。`company` 术语承载该实体，三张表自己的术语各是一种公司。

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

每个 LEI 列都是键空间 `lei` 中的标识符，因此相等的 LEI 会精确匹配，无论名称怎么写。Wikidata 的条目 id 有自己的键空间。Provisa 已经知道如何规范化 LEI；您自己命名的种类需要自己的规则。

规范列表决定公司叫什么。GLEIF 的法定名称排在第一，然后是 Wikidata 的名称。两者都不认识的客户保留您的 CRM 给它的名称。

GLEIF 的层次关系 `CHILD_OF` 为每家公司给出一条指向其直接母公司的边。Wikidata 的国家/地区关系 `BASED_IN` 为每家公司给出一条指向其国家/地区的边。两条术语边对术语表达同样的意思；没有它们，记录也会连接起来。

`parent_lei` 有意不做锚定。如果把它与 `child_lei` 一起锚定，就等于说子公司和它的母公司是同一家公司。

## 查看结果 {: #see-the-result }

Provisa 按自己的计划先构建实体，再构建实体之间的边。Entities 页面上的 **Refresh** 会立即构建一个实体。构建完成后，询问 GLEIF 和 Wikidata 识别出了哪些客户：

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

Nike 在三者之间是同一行。HSBC Bank USA 在 GLEIF 中，但它本身没有上市，因此 Wikidata 的表没有匹配。Fourth Coffee 只有您的 CRM 知道。

所有权就是沿 `CHILD_OF` 向上走：

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

它返回 HSBC Bank USA 之上的每家公司，直到 HSBC Holdings plc。

## 在 UI 中进行同样的设置 {: #the-same-setup-in-the-ui }

在 **Sources** 页面把 GLEIF 文件夹添加为文件数据源，然后选择 **Wikidata**，它会填好终结点和每日刷新。在 **Tables** 中注册各表，把每个 Wikidata 查询粘贴为自定义表。两个关系放在 **Relationships** 中，您也在那里确认它们的种类。

术语在 **Ontology** 中创建。给 `company` 及其下的术语设置与配置中相同的边，然后在 `company` 的面板上选择 **Make an entity**，并确认每列的作用。对 `country` 做同样的操作。在 **Entities** 页面打开 `company`，为其规范来源排序，并设置 `wikidata_qid` 的规则。

## 保持最新 {: #keep-it-current }

两个数据源都由每天刷新一次的副本提供服务（`replicate: 0`、`cache_ttl: 86400`），实体在其输入发生变化时重建。Wikidata 不需要其他操作。对于 GLEIF，请对新下载的文件再次运行那两条 `COPY` 语句；如果想每天进行，可以放在计划任务中。

其他登记机构遵循同样的模式：在与您的数据共用的键空间中锚定该登记机构的标识符。
