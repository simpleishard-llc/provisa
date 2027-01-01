# Exemplo prático: GLEIF e Wikidata {: #worked-example-gleif-and-wikidata }

O seu CRM diz "Nike, Inc.". O GLEIF, o registro público de Legal Entity Identifiers, diz "NIKE, INC." e sabe quais empresas ela possui. O Wikidata diz "Nike" e sabe o país. Esta página reúne os três em uma única entidade `company`.

GLEIF e Wikidata não precisam de instalação especial. Cada um é uma fonte registrada com tabelas comuns, governadas e atualizadas como o resto do seu modelo. O que os torna dados de referência é como você ancora as colunas deles: um LEI no seu CRM e o mesmo LEI no GLEIF são uma só empresa.

Acrescente os blocos abaixo ao seu `config.yaml`, mesclando as entradas de uma seção que aparece mais de uma vez, ou faça as mesmas escolhas [na UI](#the-same-setup-in-the-ui). [Resolução de entidades e dados mestres](entity-resolution.md) explica como os registros são correspondidos e quais tabelas o Provisa constrói. [Ontologia](ontology.md#closed-entities-and-canonical-sources) trata de cada configuração.

## Começar com a sua própria tabela {: #start-with-your-own-table }

O CRM tem uma linha por cliente, e vendas registrou um LEI para alguns deles.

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

## Acrescentar o GLEIF {: #add-gleif }

O GLEIF publica o seu registro como [arquivos Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). Baixe dois deles em CSV. O nível 1 (registros LEI) diz quem é cada entidade, e o nível 2 (registros de relacionamento) diz quem possui quem.

Os arquivos são largos e os nomes das suas colunas contêm pontos, então reduza-os primeiro. O DuckDB faz isso em duas instruções:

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

Mantenha só as controladoras diretas. O GLEIF também informa a controladora final de cada entidade, e carregar as duas desenharia uma segunda aresta passando por cima de cada empresa intermediária.

Cada LEI que você carrega vira uma linha da entidade `company`. O registro inteiro contém milhões, então acrescente um `WHERE` à primeira instrução se precisar só de alguns países. Um registro de propriedade cuja controladora você deixou de fora não desenha aresta.

Registre a pasta como uma fonte `files`, com uma tabela para cada arquivo:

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

O tipo do relacionamento importa. `hierarchical` diz que a linha referenciada é o pai, e é isso que depois transforma cada registro de propriedade em uma aresta entre duas empresas.

## Acrescentar o Wikidata {: #add-wikidata }

O Wikidata é uma fonte SPARQL cujo endpoint é público e não exige credenciais. Duas tabelas bastam aqui: as empresas listadas em bolsa que têm um LEI, e os países em que elas estão.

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

Na primeira consulta, `P414` é a bolsa de valores, `P1278` o LEI e `P17` o país. A bolsa está ali para manter a consulta pequena: pedir todo item com um LEI passa do limite de 60 segundos do endpoint público. `GROUP BY` retorna cada empresa uma vez, não importa quantos rótulos ou listagens ela tenha.

Por que tirar a propriedade do GLEIF, se o Wikidata também tem uma propriedade de organização controladora (`P749`)? Porque voluntários a editam, e alguns itens nomeiam a si mesmos ou uns aos outros como controladora. O Provisa recusa uma hierarquia que contém um ciclo, e nomeia os registros que estão nele.

## Criar a entidade company {: #make-the-company-entity }

Agora diga o que as colunas significam. O termo `company` leva a entidade, e os termos próprios das três tabelas são cada um um tipo de empresa.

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

Cada coluna de LEI é um identificador no espaço de chaves `lei`, então LEIs iguais correspondem com exatidão, digam o que disserem os nomes. O id de item do Wikidata recebe um espaço de chaves próprio. O Provisa já sabe normalizar um LEI; um tipo que você mesmo nomeia precisa das próprias regras.

A lista canônica decide como uma empresa se chama. O nome legal do GLEIF vem primeiro, depois o do Wikidata. Um cliente que nenhum dos dois conhece mantém o nome que o seu CRM lhe deu.

O relacionamento hierárquico do GLEIF, `CHILD_OF`, dá a cada empresa uma aresta para a sua controladora direta. O relacionamento de país do Wikidata, `BASED_IN`, dá a cada empresa uma aresta para o seu país. As duas arestas de termos dizem o mesmo sobre os termos; os registros são ligados sem elas.

`parent_lei` fica sem âncora de propósito. Ancorado ao lado de `child_lei`, ele diria que uma subsidiária e a sua controladora são a mesma empresa.

## Ver o resultado {: #see-the-result }

O Provisa constrói primeiro as entidades e depois as arestas entre elas, no próprio agendamento. **Refresh** na página Entities constrói uma entidade imediatamente. Quando a construção terminar, pergunte quais clientes o GLEIF e o Wikidata reconheceram:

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

A Nike é uma só linha nos três. O HSBC Bank USA está no GLEIF, mas não é listado em bolsa por si, então a tabela do Wikidata não tem correspondência. A Fourth Coffee só é conhecida pelo seu CRM.

A propriedade é um percurso para cima por `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

Isso retorna todas as empresas acima do HSBC Bank USA, até a HSBC Holdings plc.

## A mesma configuração na UI {: #the-same-setup-in-the-ui }

Acrescente a pasta do GLEIF como fonte de arquivos na página **Sources**, e depois escolha **Wikidata**, que preenche o endpoint e a atualização diária. Registre as tabelas em **Tables**, colando cada consulta do Wikidata como tabela personalizada. Os dois relacionamentos vão em **Relationships**, onde você também confirma o tipo deles.

Os termos são criados em **Ontology**. Dê a `company` e aos termos abaixo dele as mesmas arestas da configuração, depois escolha **Make an entity** no painel de `company` e confirme o papel de cada coluna. Faça o mesmo com `country`. Abra `company` na página **Entities** para ordenar as suas fontes canônicas e definir as regras de `wikidata_qid`.

## Mantê-lo atualizado {: #keep-it-current }

As duas fontes são servidas de uma réplica que se atualiza uma vez por dia (`replicate: 0`, `cache_ttl: 86400`), e uma entidade é reconstruída quando as suas entradas mudam. O Wikidata não precisa de mais nada. Para o GLEIF, execute de novo as duas instruções `COPY` sobre um download novo, a partir de um job agendado se quiser isso diariamente.

Outros registros seguem o mesmo padrão: ancore o identificador do registro em um espaço de chaves que os seus dados compartilhem.
