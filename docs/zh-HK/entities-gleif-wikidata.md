# 實例演練：GLEIF 和 Wikidata {: #worked-example-gleif-and-wikidata }

你的 CRM 寫的是「Nike, Inc.」。法律實體識別編碼（LEI）的公共登記機構 GLEIF 寫的是「NIKE, INC.」，並且知道它擁有哪些公司。Wikidata 寫的是「Nike」，並且知道它所在的國家／地區。本頁把三者合為一個 `company` 實體。

GLEIF 和 Wikidata 不需要特別安裝。每個都是已註冊的數據來源，帶有普通的資料表，與模型的其餘部分一樣受到治理和重新整理。使它們成為參考數據的，是你為其欄位接地的方式：CRM 中的 LEI 與 GLEIF 中相同的 LEI 就是同一間公司。

把下面的區塊加到你的 `config.yaml`，合併多次出現的部分中的項目，或者[在 UI 中](#the-same-setup-in-the-ui)作出同樣的選擇。[實體解析與主數據](entity-resolution.md)說明記錄如何配對，以及 Provisa 會建構哪些資料表。[本體](ontology.md#closed-entities-and-canonical-sources)介紹了每項設定。

## 從你自己的資料表開始 {: #start-with-your-own-table }

CRM 每個客戶一行，銷售部門為其中一些客戶記錄了 LEI。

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

## 加入 GLEIF {: #add-gleif }

GLEIF 以 [Golden Copy 檔案](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy)的形式發佈其登記數據。以 CSV 下載其中兩個。第 1 級（LEI 記錄）說明每個實體是誰，第 2 級（關係記錄）說明誰擁有誰。

這些檔案很闊，欄位名稱中還帶有點號，因此請先精簡它們。DuckDB 用兩條陳述式即可完成：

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

只保留直接母公司。GLEIF 還會報告每個實體的最終母公司，兩者都載入會畫出第二條邊，繞過中間的每一間公司。

你載入的每個 LEI 都會成為 `company` 實體的一行。完整的登記數據有數百萬筆，因此如果只需要部分國家／地區，請在第一條陳述式中加上 `WHERE`。母公司被你排除的擁有權記錄不會畫出邊。

把該資料夾註冊為 `files` 數據來源，每個檔案一張資料表：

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

關係的種類很重要。`hierarchical` 說明所參照的行是父級，之後正是它把每筆擁有權記錄變成兩間公司之間的一條邊。

## 加入 Wikidata {: #add-wikidata }

Wikidata 是一個 SPARQL 數據來源，其端點是公開的，不需要憑證。這裡兩張資料表就足夠：擁有 LEI 的上市公司，以及它們所在的國家／地區。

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

在第一個查詢中，`P414` 是證券交易所，`P1278` 是 LEI，`P17` 是國家／地區。加上交易所是為了讓查詢保持較小：要求每個帶有 LEI 的項目會超出公共端點的 60 秒限制。`GROUP BY` 讓每間公司只傳回一次，無論它有多少標籤或上市記錄。

既然 Wikidata 也有母組織屬性（`P749`），為甚麼要從 GLEIF 取得擁有權？它由志願者編輯，有些項目把自己或彼此列為母組織。Provisa 會拒絕含有迴圈的階層，並指明其中的記錄。

## 建立公司實體 {: #make-the-company-entity }

現在說明各欄位的含義。`company` 術語承載該實體，三張資料表自己的術語各是一種公司。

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

每個 LEI 欄位都是鍵空間 `lei` 中的識別碼，因此相等的 LEI 會精確配對，無論名稱怎樣寫。Wikidata 的項目 id 有自己的鍵空間。Provisa 已經知道如何正規化 LEI；你自己命名的種類需要自己的規則。

規範清單決定公司叫甚麼。GLEIF 的法定名稱排在第一，然後是 Wikidata 的名稱。兩者都不認識的客戶保留你的 CRM 給它的名稱。

GLEIF 的階層關係 `CHILD_OF` 為每間公司給出一條指向其直接母公司的邊。Wikidata 的國家／地區關係 `BASED_IN` 為每間公司給出一條指向其國家／地區的邊。兩條術語邊對術語表達同樣的意思；沒有它們，記錄也會連接起來。

`parent_lei` 有意不接地。如果把它與 `child_lei` 一起接地，就等於說子公司和它的母公司是同一間公司。

## 查看結果 {: #see-the-result }

Provisa 按自己的時間表先建構實體，再建構實體之間的邊。Entities 頁面上的 **Refresh** 會立即建構一個實體。建構完成後，查詢 GLEIF 和 Wikidata 識別出了哪些客戶：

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

Nike 在三者之間是同一行。HSBC Bank USA 在 GLEIF 中，但它本身沒有上市，因此 Wikidata 的資料表沒有相符的行。Fourth Coffee 只有你的 CRM 知道。

擁有權就是沿 `CHILD_OF` 向上走：

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

它傳回 HSBC Bank USA 之上的每間公司，直到 HSBC Holdings plc。

## 在 UI 中進行同樣的設定 {: #the-same-setup-in-the-ui }

在 **Sources** 頁面把 GLEIF 資料夾加入為檔案數據來源，然後選擇 **Wikidata**，它會填好端點和每日重新整理。在 **Tables** 中註冊各資料表，把每個 Wikidata 查詢貼上為自訂資料表。兩個關係放在 **Relationships** 中，你也在那裡確認它們的種類。

術語在 **Ontology** 中建立。給 `company` 及其下的術語設定與設定檔中相同的邊，然後在 `company` 的面板上選擇 **Make an entity**，並確認每個欄位的作用。對 `country` 做同樣的操作。在 **Entities** 頁面開啟 `company`，為其規範來源排序，並設定 `wikidata_qid` 的規則。

## 保持最新 {: #keep-it-current }

兩個數據來源都由每天重新整理一次的複本提供服務（`replicate: 0`、`cache_ttl: 86400`），實體在其輸入有變更時重建。Wikidata 不需要其他操作。對於 GLEIF，請對新下載的檔案再次執行那兩條 `COPY` 陳述式；如果想每天進行，可以放在排程工作中。

其他登記機構遵循同樣的模式：在與你的數據共用的鍵空間中，為該登記機構的識別碼接地。
