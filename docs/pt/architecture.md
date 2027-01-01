# Arquitetura do Provisa {: #provisa-architecture }

## Visão geral {: #overview }

O Provisa é um plano de controle de dados: um compilador e um runtime que transformam as fontes, os motores e as ferramentas que você já tem em um data fabric governado e neutro em relação a fornecedores, on-premises, na nuvem ou abrangendo ambos sob um único modelo. Federação, métricas, ontologia e governança a partir de um único modelo, para pequenas equipes e grandes empresas. Ele fornece uma API unificada sobre fontes de dados heterogêneas com governança, segurança e otimização de desempenho. Clientes consultam via SQL, GraphQL ou Cypher; as três recebem a mesma governança.

O modelo é o único lugar onde se acrescenta significado. Para ampliá-lo, você registra novas fontes de dados ou agregados na camada de virtualização de dados. Isso mantém uma separação limpa, porque nada pode acrescentar semântica fora da plataforma, e é isso que torna possível uma governança de dados de verdade. Quem impõe é o compilador: o catálogo de relacionamentos aprovados é a fonte da verdade, seja qual for a linguagem de consulta.

Uma única plataforma atende leituras operacionais e analíticas. Uma consulta que toca uma fonte vai direto a essa fonte pelo driver nativo, e costuma voltar em menos de 100 ms, e uma consulta que junta fontes roda no motor de federação escolhido para a escala analítica.

```text
Config YAML → PG Metadata → Federation Catalogs
                               ↓
         Federation engine metadata → Schema Generator → SDL / SQL catalog / Cypher labels / gRPC proto (per role)
                                     ↓
                     Query → Parser → SQL Compiler → Transpiler
                                     ↓
                             Router (Smart Dispatch)
                         /           |            \
                    Federation  Direct PG      Direct MySQL/etc.
                         \           |            /
                              Executor Pool
                                     ↓
                         ┌───── Inline ─────┐     ┌──── Redirect ────┐
                         │  JSON (HTTP)     │     │  CTAS → S3       │
                         │  Arrow (Flight)  │     │  (Parquet, ORC)  │
                         │  Protobuf (gRPC) │     │  Provisa → S3    │
                         └─────────────────-┘     │  (JSON, CSV, …)  │
                                                  └─────────────────-┘
```

## Interfaces de Consulta {: #query-interfaces }

Cada interface é um transporte à parte, e as quatro aplicam o mesmo pipeline de segurança (RLS, mascaramento, amostragem, verificação de papéis). Os clientes nunca falam diretamente com o motor de federação. A linguagem de consulta (SQL, GraphQL ou Cypher) é independente do transporte, e várias linguagens podem chegar pelo mesmo transporte.

| Porta | Transporte | Linguagens de consulta aceitas | Caso de uso |
| ------ | ----------- | -------------------------- | ---------- |
| 8001 | HTTP | GraphQL, SQL, Cypher | Clientes web, ferramentas de BI, curl, consumidores REST |
| 8815 | Arrow Flight (gRPC) | SQL (via Arrow Flight SQL) | Ferramentas de dados (Pandas, DuckDB, Spark, ADBC) |
| 50051 | Protobuf gRPC | RPCs proto gerados por função | Serviço-a-serviço com contratos tipados |
| configurável¹ | Protocolo de fio PostgreSQL (pgwire) | SQL | psql, DBeaver, SQLAlchemy, qualquer cliente compatível com PG |

¹ Defina `PROVISA_PGWIRE_PORT` (ex.: 5433). Desabilitado quando não definido ou `0`.

### HTTP (porta 8001) {: #http-port-8001 }

Múltiplos endpoints sob a mesma porta, distinguidos por caminho:

| Caminho | Linguagem | Notas |
| ------ | ---------- | ------- |
| `POST /data/graphql` | GraphQL | Leituras e mutações; hash APQ aceito via `extensions.persistedQuery` |
| `POST /data/sql` | SQL | Somente leitura; sem gate de capacidade — governado por visibilidade de objeto + RLS + mascaramento |
| `POST /data/query` | Cypher | Somente leitura; função padrão |
| `POST /query/nl` | Linguagem natural | Traduz para SQL/GraphQL/Cypher com base no tipo de fonte |
| `GET /data/subscribe/{table}` | GraphQL | Stream de subscription SSE |
| `POST /db/{database}/query/v2` | Cypher (compat Neo4j) | Shim de compatibilidade com a API HTTP do Neo4j |
| `POST /admin/graphql` | GraphQL | API de administração (função superuser/admin exigida) |

Todos os caminhos retornam JSON por padrão. `Accept: text/csv`, `application/vnd.apache.parquet`, `application/vnd.apache.arrow.stream`, e `application/octet-stream` (binário bruto) são suportados via negociação de conteúdo. Resultados que excedem o limite de tamanho configurado são automaticamente redirecionados para uma URL S3 assinada.

### Arrow Flight (porta 8815) {: #arrow-flight-port-8815 }

Transporte colunar Arrow nativo sobre gRPC. Clientes enviam um ticket JSON:

```json
{"query": "SELECT name, email FROM customers", "role": "analyst"}
```

e recebem RecordBatches Arrow em stream de forma preguiçosa. Quando o proxy Zaychik Flight SQL está disponível, os dados fluem como um stream de record batches Arrow de ponta a ponta:

```text
Client ←(Arrow batches)← Provisa Flight Server ←(Arrow batches)← Zaychik ←(JDBC)← Federation Engine
```

O resultado completo nunca fica na memória do Provisa: os lotes são repassados à medida que chegam. Isso faz do Arrow Flight um caminho sem limite, adequado a resultados de qualquer tamanho.

### Protobuf gRPC (porta 50051) {: #protobuf-grpc-port-50051 }

`.proto` auto-gerado a partir do esquema de dados, gerado por função. Consultas em streaming (uma mensagem por linha), mutações unárias. Reflexão de servidor habilitada. Função via chave de metadados `x-provisa-role`. A reflexão descreve a cada chamador o serviço da sua própria função.

### Protocolo de fio PostgreSQL / pgwire (porta configurável) {: #postgresql-wire-protocol-pgwire-configurable-port }

Implementa o protocolo de fio frontend/backend do PostgreSQL usando a biblioteca `buenavista`. Qualquer cliente compatível com PostgreSQL (`psql`, DBeaver, SQLAlchemy com `psycopg2`, JDBC) pode se conectar sem modificação. Aceita apenas SQL. O pipeline de governança completo (RLS, mascaramento, permissões de domínio) se aplica identicamente às conexões pgwire. Habilitado definindo `PROVISA_PGWIRE_PORT` para uma porta diferente de zero.

## Pipeline de Requisição {: #request-pipeline }

Três linguagens de consulta são aceitas, e as três se encontram na governança depois dos próprios passos de análise e compilação. As três também podem escrever: mutations GraphQL, `INSERT`, `UPDATE`, `DELETE`, `MERGE` e `TRUNCATE` de SQL, e `CREATE`, `SET` e `DELETE` de Cypher viram SQL e passam pela mesma admissão de escritas. Consultar em si não tem barreira de capacidade. Qualquer identidade autenticada pode consultar em qualquer linguagem, e os dados são governados só por visibilidade de objetos, RLS e mascaramento.

| Interface | Leituras | Escritas | Gate de consulta |
| --- | --- | --- | --- |
| GraphQL (`/data/graphql`) | Sim | Sim (mutações) | Nenhum — apenas governança da camada de dados |
| SQL (`/data/sql`) | Sim | Não | Nenhum — apenas governança da camada de dados |
| Cypher (`/data/query`) | Sim | Não | Nenhum — apenas governança da camada de dados |

```mermaid
flowchart TD
    A[GraphQL Request] --> B[Auth / Role Resolution]
    A2[SQL Request] --> B
    A3[Cypher Request] --> B
    B --> E[APQ Hash Check]
    E --> F[Parse & Validate]
    F --> G[Extract Directives / Hints]
    G --> H{Cache Hit?}
    H -- yes --> R
    H -- no --> I{Input Type}
    I -- GraphQL --> I1[Compile → Semantic SQL]
    I -- SQL --> I2[Parse & Validate SQL\nApply Namespace / Source Binding]
    I -- Cypher --> I3[Translate Cypher → SQL\nResolve Node / Rel Mappings]
    I1 --> J[Governance: RLS + Masking + Visibility + Sampling]
    I2 --> J
    I3 --> J
    J --> K[MV Rewrite]
    K --> L{Route}
    L -- Direct --> M[Transpile → Source Dialect\nExecute via Driver]
    L -- Federation --> N[Transpile → Federation SQL\nInject Session Hints\nExecute via Federation Engine / Flight]
    L -- Materialize --> O[Fetch from REST / GraphQL / gRPC\nMaterialize → S3 Parquet\nPost-filter via Federation Engine]
    L -- Mutation --> P[RLS Injection\nTranspile → Source Dialect\nExecute via Driver\nInvalidate Cache + MV\nEmit Change Event]
    M --> Q{Redirect?}
    N --> Q
    O --> Q
    Q -- yes --> S[Upload to S3\nReturn Signed URL]
    Q -- no --> R[Serialize: JSON / CSV / Parquet / Arrow]
    R --> T[Store in Cache]
    T --> U[Return to Client]
    P --> U
```

**Decisões de rota:**

| Rota | Quando |
| --- | --- |
| **Cache** | Hit no cache de resultado — avaliado primeiro, serve o resultado armazenado sem execução |
| **Contagem barata** | Consulta em formato `count(*)` sobre uma fonte não materializada que expõe uma contagem nativa exata — roteada para a chamada de contagem nativa em vez de materializar para contar |
| **Direta** | Fonte única + tem driver nativo + tem conector de federação |
| **Federação** | Federação multi-fonte, ou a fonte tem conector mas não driver |
| **Materializar** | A fonte não tem conector de federação — busca e armazena em cache em S3/PG primeiro |
| **Mutação** | Uma escrita: o driver próprio da fonte quando ela tem um; senão o motor, por meio de um conector que escreve na fonte |

O roteamento consome a saída do estágio de otimização pós-governança. A governança pode ADICIONAR fontes (predicados de subconsulta RLS); o estágio de otimização pode REMOVÊ-las (inlining de VALUES-CTE de hot-table, reescritas de cache de API, poda de ramos de union). Uma consulta federada que colapsa para uma única fonte ao vivo após o inlining é, portanto, reroteada como direta.

### Consultas Multi-Raiz {: #multi-root-queries }

Consultas GraphQL com múltiplos campos raiz (ex.: `{ orders { id } customers { name } }`) são compiladas em consultas SQL separadas e executadas independentemente. Requisições SQL e Cypher são de raiz única por definição. Os resultados são mesclados em uma única resposta:

- Campos abaixo do limite de redirecionamento são retornados inline em `data`
- Campos acima do limite são redirecionados, com entradas por campo em `redirects`
- Formatos binários (Parquet, Arrow) são suportados apenas para consultas de raiz única

## Pipeline de consulta {: #query-pipeline }

Toda leitura passa por cinco etapas. GraphQL, Cypher, SPARQL, gRPC e SQL são pontos de entrada, não etapas — cada um compila ou traduz para SQL semântico antes de a pipeline começar.

```mermaid
flowchart TD
    REST[REST and JSON:API] --> GQL[GraphQL]
    GQL --> SEM[Semantic SQL]
    GRPC[gRPC] --> GQL
    CY[Cypher] --> GP[Graph pattern form]
    SP[SPARQL] --> GP
    GP --> SEM
    SQL[SQL] --> SEM
    SEM --> GOV[Governed SQL]
    GOV --> OPT[Optimized SQL]
    OPT --> ROUTE{Plan and route}
    ROUTE -- "one source, direct driver" --> DIRECT[Native SQL in the source's dialect]
    ROUTE -- "otherwise" --> ENGINE[Native SQL in the engine's dialect]
```

### Front-ends {: #front-ends }

Um front-end analisa uma linguagem e nomeia o que ela lê nos termos do modelo. GraphQL é compilado diretamente para SQL semântico. Os endpoints REST descritos pelo documento OpenAPI, os endpoints JSON:API e o gRPC montam uma consulta GraphQL a partir de cada requisição e a compilam do mesmo jeito. A única exceção é o `page[total]` do JSON:API, o total de linhas, que o próprio transporte JSON:API compõe. Cypher e SPARQL são analisados numa mesma forma de padrão de grafo, compartilhada pelas duas linguagens de grafo, e essa forma é compilada para SQL semântico. O SQL que você escreve sobre as tabelas do modelo já é SQL semântico, então ele entra na etapa seguinte. Nenhum front-end decide quem pode ler o quê.

### SQL semântico {: #semantic-sql }

O SQL semântico lê o modelo. Suas tabelas são qualificadas pelo domínio (`sales.orders`), suas colunas são as que o modelo publica e seus joins são os relacionamentos declarados. Ele não diz nada sobre onde os dados estão.

Uma leitura aninhada é compilada para um único pipeline canônico de CTEs, o mesmo para todos os motores e construído só a partir dos relacionamentos declarados. Uma CTE raiz lê a tabela raiz com seu filtro, sua ordenação, seu limite e seu deslocamento. Cada nível para-muitos é uma CTE própria. Ela junta sua tabela à CTE do pai pelas chaves do relacionamento, pega as primeiras linhas de cada pai com `ROW_NUMBER() OVER (PARTITION BY ...)` e as agrega numa lista JSON por pai. O `SELECT` final lê a CTE raiz e faz um left join de cada nível pela chave do pai. Leituras GraphQL, Cypher e SPARQL que fazem a mesma pergunta são compiladas para a mesma instrução.

O tradutor de Cypher escreve uma CTE por etapa `WITH`; alinhar essas formas com a pipeline canónica é trabalho futuro. Até que esteja concluído, leituras equivalentes em Cypher e GraphQL nem sempre compilam para o mesmo SQL semântico. O compilador GraphQL escreve campos aninhados com argumentos como `LEFT JOIN LATERAL` por pai. Ambas as formas atuais aparecem no exemplo abaixo.

### SQL governado {: #governed-sql }

A governança trabalha sobre a instrução semântica inteira de uma vez. Cada `SELECT` nela recebe as regras de visibilidade, a segurança em nível de linha e as máscaras do papel que lê, de modo que cada nível aninhado é filtrado na sua própria profundidade. Uma regra de linha cuja condição é uma subconsulta lê outra tabela, então a governança pode acrescentar fontes a uma instrução.

### SQL otimizado {: #optimized-sql }

A etapa de otimização reescreve a instrução governada de maneiras que valem em qualquer motor. Ela recoloca as views materializadas onde respondem a parte da instrução, embute como `VALUES` as tabelas pequenas e muito lidas, e remove os ramos de cache de API e de união que a instrução não alcança. Nada aqui sabe qual motor vai executar a instrução. Essas reescritas podem remover fontes. Uma leitura federada cujas demais fontes foram todas embutidas fica com uma única fonte ao vivo.

### Planejar e rotear {: #plan-and-route }

Aterrar no motor de federação é o comportamento predefinido, e o roteamento lê as fontes otimizadas. Uma instrução só corre diretamente na sua fonte quando passa todas as seis portas em ordem. A primeira que falha indica o motivo.

| Porta | O que verifica |
|---|---|
| `one_source` | Lê uma fonte após a otimização, ou fontes que partilham uma base de dados física |
| `dialect_supports` | O dialeto dessa fonte suporta cada construção da instrução |
| `access_path` | Existe um driver direto, um chamador de API ou uma função de código para a fonte |
| `colocated_login` | As fontes contadas como uma única base de dados partilham as mesmas credenciais de acesso |
| `not_forced` | Nenhum piso de operador, coluna falsa ou condição que exija o motor se aplica |
| `trusted_to_answer` | Uma fonte não SQL pode responder ao conjunto de dados completo sem mais filtragem em processo |

Os casos de cache, réplica e steward estão em [Pipeline de Requisição](#request-pipeline).

### SQL nativo {: #native-sql }

A etapa nativa escreve a instrução roteada no dialeto da fonte para uma leitura direta e no do motor para uma federada. Ela escolhe a grafia das funções de agregação e de objeto JSON, escreve a lista vazia para um pai sem linhas, transforma `DISTINCT ON` em `ROW_NUMBER()` onde o dialeto não o tem, e escolhe formas próprias do motor, como um join `LATERAL` por pai ou uma dica de materialização de CTE.

### Um exemplo completo {: #a-worked-example }

Esta leitura GraphQL pede um cliente e os três maiores pedidos dele:

```graphql
{
  customers(where: { name: { eq: "Acme" } }) {
    id
    name
    orders(order_by: { amount: desc }, limit: 3) {
      id
      amount
    }
  }
}
```

Na forma canônica, ela é compilada para este SQL semântico:

```sql
WITH customers AS (
  SELECT c.id, c.name
  FROM sales.customers AS c
  WHERE c.name = 'Acme'
),
customers_orders AS (
  SELECT ranked.customer_id,
         JSON_AGG(JSON_OBJECT('id', ranked.id, 'amount', ranked.amount)
                  ORDER BY ranked.amount DESC, ranked.id) AS orders
  FROM (
    SELECT o.customer_id, o.id, o.amount,
           ROW_NUMBER() OVER (PARTITION BY o.customer_id
                              ORDER BY o.amount DESC, o.id) AS rn
    FROM sales.orders AS o
    JOIN customers AS p ON o.customer_id = p.id
  ) AS ranked
  WHERE ranked.rn <= 3
  GROUP BY ranked.customer_id
)
SELECT customers.id, customers.name, customers_orders.orders
FROM customers
LEFT JOIN customers_orders ON customers_orders.customer_id = customers.id
```

O id do pedido desempata a classificação, então dois pedidos de mesmo valor voltam sempre na mesma ordem. Um cliente sem pedidos não tem linha em `customers_orders`; a etapa nativa escreve a lista vazia para ele.

A mesma leitura em Cypher encontra o cliente e lê os três maiores pedidos numa subconsulta:

```cypher
MATCH (a:Customers)
WHERE a.name = 'Acme'
CALL {
  WITH a
  OPTIONAL MATCH (a)-[:HAS_ORDERS]->(b:Orders)
  RETURN b.id AS id, b.amount AS amount
  ORDER BY b.amount DESC
  LIMIT 3
}
RETURN a.id, a.name, id AS orders__id, amount AS orders__amount
```

Na forma canônica, esta leitura Cypher e a leitura GraphQL são compiladas para a instrução acima. É isso que permite ao Abrir como consulta passar uma leitura GraphQL para a página de Cypher e obter a mesma resposta.

Hoje o compilador GraphQL escreve o nível aninhado como um lateral join por pai:

```sql
SELECT "t0"."id", "t0"."name", "t1"."id" AS "orders__id", "t1"."amount" AS "orders__amount"
FROM (SELECT * FROM "sales"."customers" "t0" WHERE "t0"."name" = $2 LIMIT 100) "t0"
LEFT JOIN LATERAL (
  SELECT * FROM "sales"."orders" WHERE "customer_id" = "t0"."id" ORDER BY "amount" DESC LIMIT $1
) "t1" ON TRUE
```

Você vê o SQL semântico de qualquer leitura GraphQL no painel Provisa da página GraphQL.

## Caminhos de Execução de Federação {: #federation-execution-paths }

| Caminho | Transporte | Via | Quando usado |
| ------ | ----------- | ----- | ----------- |
| REST | cliente do motor de federação (HTTP :8080) | Instrução direta | Provisionamento de catálogo e escritas |
| Flight SQL | `adbc-driver-flightsql` (gRPC :8480) | Proxy Zaychik → protocolo de cliente do Trino | Toda leitura |
| CTAS | cliente do motor de federação (HTTP :8080) | Escrita direta, Iceberg para S3 | Redirecionamento Parquet/ORC |

### Proxy Zaychik Arrow Flight SQL {: #zaychik-arrow-flight-sql-proxy }

O motor de federação não suporta nativamente o protocolo Arrow Flight SQL. O [Zaychik](https://github.com/Raiffeisen-DGTL/zaychik-trino-proxy) é um proxy Java que implementa a interface gRPC Arrow Flight SQL. A imagem do Provisa o modifica para executar cada instrução pelo protocolo de cliente do Trino e fazer streaming dos resultados de volta como record batches Arrow.

```text
ADBC client → gRPC :8480 → Zaychik → Trino client protocol :8080 → Federation Engine → JSON pages → Arrow batches → client
```

O Trino entrega os resultados apenas como JSON, paginado ou em spool. O Zaychik os converte em Arrow uma vez, em Java, de modo que nenhum Python toca nas linhas; essa decodificação é o custo restante de uma leitura do Trino. Toda leitura do Trino no Provisa, de linhas ou Arrow, passa por este caminho.

O servidor Flight do Provisa (porta 8815) se conecta ao Zaychik como um cliente ADBC, de modo que o Arrow trafega de ponta a ponta e os resultados nunca são materializados.

### Catálogo de Resultados Iceberg {: #iceberg-results-catalog }

O redirecionamento CTAS usa um conector Iceberg (catálogo `results`) apoiado por um catálogo JDBC na instância PostgreSQL existente. O Iceberg grava arquivos Parquet/ORC diretamente no MinIO/S3 via o sistema de arquivos S3 nativo (`fs.native-s3.enabled=true`).

## Motores de Federação {: #federation-engines }

O Provisa escolhe o motor de federação na inicialização a partir da variável de ambiente `PROVISA_ENGINE`, da configuração salva na UI de administração ou do padrão. Quando nada está definido, o padrão é o DuckDB, todo dentro do processo e sem serviço externo. Veja como a escolha funciona em [Configuração](configuration.md#federation-engine).

Cada motor é uma instância de `FederationEngine` definida em `provisa/federation/engine.py`. A instância possui uma coleção de conectores que determina quais tipos de fonte o motor pode ler ao vivo (ATTACH) versus quais devem pousar no armazenamento de materialização do motor primeiro.

### Classes de driver {: #driver-classes }

| Classe | Significado | Exemplos |
| ------- | --------- | --------- |
| `BROAD` | Alcança muitos tipos de fonte externa via conectores nativos | Trino |
| `PARTIAL` | Alcança um subconjunto (relacional, arquivos, objeto/lake em nuvem) além de pousar tudo o mais | DuckDB, PostgreSQL, ClickHouse, Databricks, Snowflake, BigQuery, Fabric, Synapse |
| `SELF_ONLY` | Alcança apenas seu próprio armazenamento; toda outra fonte pousa nele | SQLAlchemy |

### Motores disponíveis {: #available-engines }

| Chave do motor | Dialeto | MPP | Mecanismo de link externo | Autenticação |
| ----------- | --------- | ----- | ------------------------ | ------ |
| `trino` / `trino-byo` | Trino SQL | Sim | Catálogos Trino (amplo conjunto de conectores) | Credenciais JDBC |
| `pg` | PostgreSQL | Não | FDW / pg_duckdb | Credenciais PostgreSQL |
| `duckdb` | DuckDB | Não | ATTACH nativo de extensão | Nenhuma (em processo) |
| `clickhouse` / `clickhouse-server` | ClickHouse | Sim (shards) | Motores de tabela S3 / IcebergS3 / DeltaLake | Credenciais ClickHouse |
| `snowflake` | Snowflake | Sim | External stage + tabela externa | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks SQL | Sim | Tabelas externas Unity Catalog via REST | Bearer token (`http_path` em `federation_hints`) |
| `bigquery` | BigQuery | Sim (Dremel) | Tabelas externas BigQuery / BigLake | Chave de service account `GOOGLE_APPLICATION_CREDENTIALS` |
| `fabric` | T-SQL | Sim | Atalhos OneLake → OPENROWSET | Azure AD (`az login` / identidade gerenciada) |
| `synapse` | T-SQL | Sim | ADLS OPENROWSET / tabelas externas | Azure AD |
| `sqlalchemy` | Qualquer dialeto SQLAlchemy | Não | Nenhum (apenas pouso) | Credenciais por dialeto |

### Padrão zero-config: DuckDB {: #zero-config-default-duckdb }

Quando `PROVISA_ENGINE` não está definido, o Provisa usa o motor DuckDB totalmente embutido, em processo. O armazenamento de materialização do DuckDB é um arquivo DuckDB embutido em `$PROVISA_DATA_DIR/materialize.duckdb` (padrão `~/.provisa/materialize.duckdb`). Nenhum banco de dados ou serviço externo é necessário.

O DuckDB permite um único escritor por arquivo, então o `store_connection.py` grava no armazenamento embutido pela própria conexão do motor e nunca abre uma segunda conexão independente. É o único caso em que o motor e o armazenamento de materialização compartilham um handle de arquivo por concepção.

### Transporte de leitura nativo Arrow {: #arrow-native-read-transport }

ClickHouse, DuckDB, Snowflake, Databricks, BigQuery, Fabric, e Synapse todos anunciam `EngineCapability.ARROW` e `EngineCapability.ARROW_STREAM`. Consultas contra esses motores retornam RecordBatches Arrow diretamente; o caminho de serialização por linha é completamente contornado. O servidor Flight faz streaming desses batches para clientes sem materializar o resultado completo na memória do processo do Provisa. Para o Trino, o streaming Arrow depende do proxy Zaychik; para os motores de warehouse, a própria API Arrow-nativa do motor (Cloud Fetch para Databricks, Storage Read API para BigQuery, `fetch_arrow_table` para DuckDB e Snowflake) alimenta o stream Flight.

### Links de dados externos (ATTACH) {: #external-data-links-attach }

Todo motor de warehouse pode escanear dados de objeto/lake em nuvem no lugar, sem pousar uma cópia. Arquivos Parquet, CSV, Iceberg e Delta Lake em S3, GCS, ou OneLake se conectam (attach) diretamente ao motor como se fossem tabelas nativas. A estratégia (ATTACH (escanear no lugar) ou LAND (copiar para o armazenamento)) é determinada pelo `Mechanism` declarado do conector; não existe ramificação específica de motor no planejador. Um conector `Mechanism.ATTACH_R` aciona escaneamento zero-cópia; um conector `Mechanism.DIRECT` ou ausente aciona um pouso.

O attach auto-provisiona todos os pré-requisitos no momento do attach:

| Motor | Formatos objeto/lake | Mecanismo | Auto-provisionamento |
| -------- | ------------------- | ---------- | ---------------------------------- |
| Databricks | parquet, csv, iceberg, delta_lake | Tabela externa UC (`ATTACH_R`) | REST instala credencial de armazenamento Unity Catalog + local externo, depois `CREATE TABLE … USING <format> LOCATION …` — verificado ao vivo sobre Cloudflare R2 |
| BigQuery | parquet, csv, json, iceberg, delta_lake | Tabela externa BigQuery / BigLake (`ATTACH_R`) | `CREATE OR REPLACE EXTERNAL TABLE … OPTIONS(format=…, uris=[…])` — verificado ao vivo |
| ClickHouse | csv, parquet, iceberg, delta_lake | Motor de tabela S3 / IcebergS3 / DeltaLake (`ATTACH_R`) | Sonda de validação executada no momento do attach — verificada ao vivo sobre Cloudflare R2 |
| Fabric | parquet, csv, iceberg, delta_lake | Atalho OneLake → OPENROWSET (`ATTACH_R`) | REST cria uma conexão `AmazonS3Compatible` + lakehouse + atalho; retorna o caminho `BULK` do OneLake — verificado ao vivo lendo R2 através do Fabric |
| Snowflake | parquet, csv, json, iceberg, delta_lake | External stage + tabela externa (`ATTACH_R`) | `CREATE STAGE … URL=… CREDENTIALS=…`, depois `CREATE OR REPLACE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=(TYPE=…)` — implementado; não testado ao vivo (nenhuma conta disponível) |

Credenciais para armazenamento em nuvem viajam em `federation_hints` da fonte (veja [Fontes](sources.md#warehouses-as-named-sources)). Qualquer tipo de fonte que não pode fazer ATTACH pousa primeiro no armazenamento de materialização do motor.

### Escritas de materialização colunar {: #columnar-materialization-writes }

`Connection.bulk_copy` em `provisa/core/database.py` escolhe o caminho de ingestão em massa mais rápido por dialeto de armazenamento: `COPY` binário (`copy_records_to_table` do asyncpg) para armazenamentos PostgreSQL, e uma única declaração preparada `executemany` para todos os outros armazenamentos relacionais. O armazenamento embutido DuckDB pousa através de `land_duckdb_native` em `store_connection.py`: uma única chamada `executemany` para o lote inteiro.

## Redirecionamento de Resultado Grande {: #large-result-redirect }

Resultados que excedem um limite de linhas são redirecionados para armazenamento compatível com S3 (MinIO) em vez de serem retornados inline.

Uma resposta GraphQL em JSON sobre HTTP é a exceção. Ela é transmitida inline em qualquer tamanho e só é redirecionada quando a requisição pede. O Provisa grava a lista de cada campo raiz no Redis à medida que as linhas chegam, e depois transmite o corpo de lá. Veja [Dimensionar o Redis para respostas GraphQL grandes](configuration.md#size-redis-for-large-graphql-answers).

### Modos de Redirecionamento {: #redirect-modes }

| Modo | Como funciona | Os dados tocam o Provisa? |
| ------ | ------------- | ---------------------- |
| **CTAS** (Parquet, ORC) | O motor de federação grava diretamente no S3 via `CREATE TABLE AS SELECT` | Não |
| **Upload Provisa** (JSON, NDJSON, CSV, Arrow IPC) | O Provisa serializa e envia via boto3 | Sim |

Nos formatos nativos de CTAS, o Provisa nunca toca nos dados: o motor de federação grava os arquivos direto no MinIO/S3. É o caminho preferível para exportações analíticas grandes.

### Sem object store {: #with-no-object-store }

Um resultado vai para o object store quando há um configurado (um endpoint, ou credenciais para AWS S3) e o motor grava nele o formato solicitado por conta própria. Caso contrário, ele é gravado em um arquivo na pasta da organização, `<data directory>/orgs/<org>/results/`. Um store configurado no qual o motor grava mas que não consegue alcançar faz a requisição falhar pelo nome. O resultado não é gravado na pasta em seu lugar.

| Motor | Grava o arquivo por conta própria | Formatos |
| ------ | ---------------------- | ------- |
| DuckDB | `COPY (query) TO '<file>'` | parquet, csv, json, ndjson |
| PostgreSQL | `COPY (query) TO STDOUT`, transmitido para o arquivo no host do Provisa | csv |
| Qualquer outro formato ou motor | O Provisa grava a partir das linhas | parquet, orc, csv, arrow, json, ndjson |

O handle tem as mesmas chaves do object store, com `"sink": "local"` e um `redirect_url` igual a `/data/redirect-file/<name>`, um caminho no servidor que respondeu. Só o usuário que pediu o resultado pode buscá-lo. Cada busca compara a identidade própria da requisição com o proprietário registrado ao lado do arquivo, e responde 403 a qualquer outro e 401 a uma requisição sem identidade.

Um arquivo mais antigo que `redirect.ttl` recebe 404 e é excluído. Um temporizador o exclui ao expirar, como são excluídos os resultados do object store. Cada novo resultado também varre a pasta de resultados da organização, removendo arquivos cujo temporizador foi encerrado por um reinício.

### Cabeçalhos de Redirecionamento {: #redirect-headers }

| Cabeçalho | Efeito |
| -------- | -------- |
| `X-Provisa-Redirect-Format: <mime>` | Redireciona neste formato (implica força a menos que um limite seja definido) |
| `X-Provisa-Redirect-Threshold: N` | Redirecionar se o resultado passar de N linhas, senão responder inline; N não pode exceder o limite do operador |
| `X-Provisa-Redirect: true` | Forçar o redirecionamento em qualquer tamanho, no formato padrão a menos que um seja indicado |

Estes cabeçalhos implementam o redirecionamento controlado pelo cliente. Eles se aplicam a `/data/graphql`, `/data/sql`, `/data/rest`, `/data/jsonapi` e `/data/cypher`. Os cabeçalhos de formato e de limite não precisam de nenhum outro cabeçalho. O gRPC recebe os mesmos nomes como metadados da chamada, e o Bolt recebe `provisa_redirect`, `provisa_redirect_format` e `provisa_redirect_threshold` como metadados da transação. No GraphQL, `@redirect(format:, threshold:)` na operação faz o mesmo que os cabeçalhos.

**Resposta:**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://minio:9000/provisa-results/results/abc.parquet?...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

### Configuração do Servidor {: #server-configuration }

| Variável de ambiente | Padrão | Propósito |
| --------- | --------- | --------- |
| `PROVISA_REDIRECT_ENABLED` | `false` | Habilita redirecionamento por limite no lado do servidor |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Limite padrão de contagem de linhas |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Formato de redirecionamento padrão |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | Nome do bucket S3 |
| `PROVISA_REDIRECT_ENDPOINT` | | URL de endpoint compatível com S3 |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL da URL pré-assinada (segundos) |

## Árvore de Decisão de Roteamento {: #routing-decision-tree }

```text
Multi-source query? → Federation engine
NoSQL source (MongoDB, Cassandra)? → Federation engine
Uses path columns on non-PG source? → Federation engine
Single RDBMS with driver? → Direct (sub-100ms target)
Single RDBMS without driver? → Federation engine
Steward hint "federated"? → Federation engine (override)
Steward hint "direct"? → Direct (if possible)
Redirect to Parquet/ORC? → Federation engine (CTAS, regardless of source count)
```

## Otimização de Consulta de Federação {: #federation-query-optimization }

O Provisa prepara automaticamente o otimizador baseado em custo do motor de federação, para que os planos de consultas entre fontes se baseiem na distribuição real dos dados e não em padrões fixos.

### Estatísticas Automáticas (`ANALYZE`) {: #automatic-statistics-analyze }

No registro de uma fonte, o Provisa executa `ANALYZE catalog.schema.table` para cada tabela publicada. Isso coleta:

- Contagem de linhas
- Por coluna: fração de nulos, contagem de valores distintos, mín/máx, histogramas (dependente do conector)

O otimizador usa esses dados para estimar a seletividade de consultas filtradas. Sem estatísticas, ele recorre a padrões fixos (ex.: 10% de seletividade para predicados de igualdade), o que produz planos de join ruins em dados enviesados ou de alta cardinalidade. Com estatísticas, as estimativas são precisas o suficiente para tomar decisões corretas de join broadcast vs. particionado para a maioria das cargas de trabalho.

**Cobertura**: o suporte a estatísticas depende do conector. PostgreSQL, MySQL, Hive, Iceberg e Delta Lake suportam `ANALYZE` por completo; MongoDB e Cassandra em parte ou nada. Um catálogo cujo conector não coleta estatísticas é pulado, e um `ANALYZE` que falha é registrado no log e deixado para trás, então o registro nunca é bloqueado.

**Limites de seletividade**: as estatísticas fornecem estimativas por coluna. Para predicados correlacionados (`WHERE region = 'US' AND city = 'Seattle'`), o otimizador assume independência entre colunas, o que pode subestimar a contagem de linhas. Esta é uma limitação conhecida das estatísticas em nível de coluna em todos os otimizadores baseados em custo.

**Fontes de API**: tabelas `api_cache_{table_name}` no PostgreSQL são analisadas automaticamente após cada ciclo de atualização de cache, para que o otimizador tenha estimativas de linha atuais ao unir fontes apoiadas em API com fontes relacionais.

### Administração: Atualizar Estatísticas {: #admin-refresh-statistics }

Reexecute a coleta de estatísticas sob demanda via a API de administração:

```graphql
mutation {
  refreshSourceStatistics(sourceId: "sales-pg") {
    tablesAnalyzed
    failures { table message }
  }
}
```

Útil quando uma fonte recebeu dados novos significativos desde o registro.

## Views Materializadas {: #materialized-views }

As MVs aceleram consultas custosas calculando seus resultados com antecedência. As consultas passam a usá-las sem nenhuma alteração.

### Relacionamentos como Hints de MV {: #relationships-as-mv-hints }

Uma declaração de relacionamento é um artefato de governança e também a descrição estrutural do formato de um join. Esse formato (as tabelas, as colunas, o tipo de join) é exatamente o que o otimizador de MV precisa, então um relacionamento pode conduzir a materialização diretamente.

Nos **relacionamentos entre fontes** isso acontece automaticamente na inicialização: todo relacionamento com `materialize: true` cujas pernas ficam em mais de uma fonte gera uma MV `JoinPattern` (`auto-mv-<rel_id>`), sem configuração de MV separada. Quando o compilador vê esse join numa consulta, o reescritor coloca no lugar o resultado pré-materializado sem que quem chama perceba. Relacionamentos na mesma fonte não geram nada, porque esses JOINs já são rápidos com execução direta.

Um **relacionamento apoiado em tabela de junção** materializa a travessia inteira. A tabela associativa é uma terceira perna, então o padrão leva o salto de origem, o salto de junção e o discriminador que fixa as linhas a um tipo de aresta, com as colunas próprias da junção caindo na visão ao lado das do destino. Como a junção conta como perna, uma aresta cuja junção fica numa fonte diferente das duas tabelas que liga é entre fontes mesmo quando essas duas compartilham a fonte. O reescritor reconhece os dois saltos como uma cadeia, em que o segundo precisa partir do alias que o primeiro introduziu. Por isso uma consulta que chega às mesmas duas tabelas sem passar pela junção lê as tabelas base, e uma visão construída para um valor do discriminador nunca responde a uma travessia filtrada por outro.

A consequência prática: stewards que aprovam um relacionamento estão implicitamente decidindo se o join é um bom candidato para materialização. O ato de governança e o hint de otimização são a mesma declaração.

### Modos {: #modes }

| Modo | Config | Comportamento |
| ------ | -------- | ---------- |
| **Join-pattern** | `join_pattern` na config de MV | Reescreve JOINs correspondentes para ler da tabela MV |
| **SQL personalizado** | `sql` na config de MV | SELECT arbitrário, opcionalmente exposto no SDL |
| **Relacionamento auto-materializado** | relacionamento entre fontes (automático) | Auto-gera uma MV join-pattern; nenhuma config necessária |
| **Relacionamento materializado pelo steward** | `materialize: true` em relacionamento na mesma fonte | Opt-in explícito para caminhos de join frequentes na mesma fonte |

### Auto-Materialização {: #auto-materialization }

JOINs entre fontes são as consultas mais custosas (sempre federadas). Relacionamentos entre fontes geram automaticamente definições de MV na inicialização:

```yaml
relationships:
  - id: orders-to-reviews
    source_table_id: orders        # sales-pg
    target_table_id: product_reviews  # reviews-mongo
    source_column: product_id
    target_column: product_id
    cardinality: one-to-many
    materialize: true              # auto-create MV
    refresh_interval: 600          # refresh every 10 minutes
```

Apenas relacionamentos entre fontes geram MVs (JOINs na mesma fonte já são rápidos via execução direta). A MV começa com status `STALE` e é atualizada pelo laço de atualização em segundo plano antes de ser usada pelo otimizador de consultas.

### Ciclo de Vida de Atualização {: #refresh-lifecycle }

```text
STALE → (refresh loop picks up) → REFRESHING → FRESH
  ↑                                                |
  └──── mutation hits source table ────────────────┘
```

O laço de atualização roda a cada 30 segundos, verifica `get_due_for_refresh()`, e executa `CREATE TABLE AS SELECT` (primeira execução) ou `DELETE + INSERT` (execuções subsequentes) contra a tabela alvo da MV via o motor de federação.

## Mapa de Módulos {: #module-map }

| Módulo | Propósito |
| -------- | ------------- |
| `api/` | App FastAPI, roteadores, middleware, gerenciamento de lifespan |
| `api/flight/` | Servidor Arrow Flight (gRPC, porta 8815) |
| `api/admin/` | API GraphQL de administração Strawberry — config, descoberta, views |
| `api/rest/` | Endpoints REST auto-gerados a partir de tabelas registradas |
| `api/jsonapi/` | Endpoints JSON:API auto-gerados com paginação e tratamento de erros |
| `api/data/subscribe.py` | Subscriptions SSE — LISTEN/NOTIFY, polling, Debezium CDC |
| `compiler/` | Parsers GraphQL/SQL, gerador de SQL semântico, RLS, mascaramento, amostragem, governança em dois estágios (`stage2.py`) |
| `cypher/` | Tradutor Cypher → SQL, parser, mapa de rótulos, tradutor de escrita para mutações Cypher |
| `pgwire/` | Servidor de protocolo de fio PostgreSQL; `catalog.py` intercepta pg_catalog/information_schema para visibilidade de objeto por função |
| `vector/` | Busca vetorial — registro de modelos, provedores de embedding (openai/ollama/huggingface), tradução de `cosine_similarity()`, índice HNSW na coluna de embedding de uma réplica, geração declarativa de embeddings |
| `compiler/federation.py` | Suporte a subgraph Apollo Federation v2 |
| `transpiler/` | Transpilação de dialeto, lógica de roteamento |
| `executor/` | Execução federada/direta, serialização, formatos de saída |
| `executor/drivers/` | Drivers de fonte diretos (PostgreSQL, MySQL, DuckDB, Snowflake, Databricks, ClickHouse, …) |
| `executor/trino_flight.py` | Cliente ADBC Flight SQL para o motor de federação |
| `executor/ctas_write.py` | Redirecionamento baseado em CTAS (o motor de federação grava no S3) |
| `executor/redirect.py` | Lógica de redirecionamento S3, upload do lado do Provisa |
| `federation/engine.py` | `FederationEngine`, `DriverClass`, `_ENGINE_BUILDERS`, `ENGINE_REGISTRY`, `build_engine` |
| `federation/connector.py` | Abstrações de conector — Trino, ClickHouse; `Mechanism`, `WarehouseNativeConnector` |
| `federation/connector_duckdb.py` | Definições de conector DuckDB e PostgreSQL FDW |
| `federation/snowflake_connectors.py` | Conectores ATTACH de external stage + tabela externa Snowflake |
| `federation/databricks_connectors.py` | Conectores ATTACH de tabela externa UC Databricks |
| `federation/bigquery_connectors.py` | Conectores ATTACH externo BigQuery / BigLake |
| `federation/databricks_uc.py` | Auto-provisionamento de credencial + local externo Unity Catalog |
| `federation/databricks_backend.py` | Backend de execução Databricks SQL warehouse |
| `federation/snowflake_backend.py` | Backend de execução Snowflake |
| `federation/bigquery_backend.py` | Backend de execução BigQuery (transporte Arrow Storage Read API) |
| `federation/mssql_warehouse_backend.py` | Backends de execução Fabric Warehouse + Synapse (T-SQL sobre ODBC) |
| `federation/mssql_warehouse_connectors.py` | Conectores ATTACH OPENROWSET para Fabric / Synapse |
| `federation/fabric_shortcuts.py` | Auto-provisionamento de atalho OneLake (conexão → lakehouse → atalho) |
| `federation/clickhouse_backend.py` | Backend de execução ClickHouse |
| `federation/duckdb_backend.py` | Backend de execução DuckDB em processo |
| `federation/pg_backend.py` | Backend de execução PostgreSQL |
| `federation/store_connection.py` | Face de escrita do armazenamento de materialização DuckDB-nativo |
| `registry/` | Registro de consultas persistidas, governança |
| `security/` | Visibilidade, direitos, mascaramento de coluna |
| `cache/` | Cache de resultado de consulta apoiado em Redis (camada quente) |
| `mv/` | Registro de views materializadas, atualização, reescritor SQL |
| `events/` | Eventos de mudança de dataset e despacho de gatilhos |
| `webhooks/` | Execução de webhook de saída para mutações e eventos |
| `scheduler/` | Gerenciamento de jobs em segundo plano baseado em APScheduler — gatilhos cron e de intervalo que disparam webhooks e mutações, e as consultas das saídas Kafka ao vivo |
| `apq/` | Protocolo de fio Apollo APQ — cache de hash de consulta apoiado em Redis; separado do cache de resultado |
| `compiler/cursor.py` | Paginação por cursor estilo Relay — argumentos `first`/`after`/`last`/`before` e geração de `pageInfo` em todas as consultas de lista |
| `compiler/aggregate_gen.py` | Tipos de consulta `{table}_aggregate` auto-gerados com subcampos `count`, `sum`, `avg`, `min`, `max` e acesso a `nodes` filtrado |
| `compiler/enum_detect.py` | Auto-detecção de tipo enum — tipos enum nativos do PostgreSQL (`pg_enum`) expostos como tipos enum GraphQL em vez de scalars de string |
| `compiler/hints.py` | Hints de desempenho de federação — diretivas de roteamento em nível de consulta embutidas como comentários SQL (`-- @provisa route=federated`) que sobrepõem o roteamento automático |
| `compiler/mutation_gen.py` | Compilador de mutação; presets de coluna — valores estáticos do lado do servidor ou de variável de sessão aplicados em insert/update, não expostos no tipo de entrada da mutação |
| `auth/approval_hook.py` | Hook de aprovação ABAC — autorização externa plugável chamada antes da execução da consulta; transportes webhook, gRPC, e unix_socket; escopo por tabela/fonte/global; política de fallback configurável |
| `subscriptions/` | Estado e entrega de subscription SSE |
| `discovery/` | Descoberta de relacionamento por LLM (API Claude) |
| `grpc/` | Geração de proto, servidor gRPC, reflexão |
| `api_source/` | Fontes de API REST/GraphQL/gRPC com cache PG |
| `kafka/` | Fontes de tópico Kafka, sink, Schema Registry |
| `auth/` | Provedores de autenticação plugáveis, middleware, mapeamento de função |
| `core/` | Config, modelos, BD, repositórios, segredos; o modelo de função suporta `parents` e `flatten_roles()` para herança de função; `standard_roles.yaml` define as funções padrão |
| `hasura_v2/` | Conversor de metadados Hasura v2 → config Provisa |
| `ddn/` | Conversor de supergraph Hasura DDN → config Provisa |
| `mongodb/` | Conector de fonte MongoDB |
| `elasticsearch/` | Conector de fonte Elasticsearch |
| `cassandra/` | Conector de fonte Cassandra |
| `prometheus/` | Conector de fonte de métricas Prometheus |
| `source_adapters/` | Camada de adaptador genérico para conexões de fonte |

## API de Administração {: #admin-api }

A API GraphQL Strawberry de administração é montada em `/admin/graphql` (porta HTTP 8001). É separada do endpoint GraphQL de dados e exige função superuser ou admin.

| Capacidade | Descrição |
| ----------- | ------------- |
| Download/upload de config | Exporta ou substitui a configuração YAML completa do Provisa |
| Editor de relacionamentos | Cria, atualiza, exclui definições de relacionamento |
| Descoberta de FK por IA | Aciona análise de candidatos a FK potencializada por Claude |
| Introspecção de esquema | Navega tabelas, colunas e funções publicadas |
| Gerenciamento de views | Registra e gerencia definições de view materializada |

## Configuração de Modelos de IA {: #ai-models-configuration }

`GET /admin/ai-models` e `PUT /admin/ai-models` configuram o pipeline de LLM para cada organização.

As configurações são **por organização**: as escolhas de cada organização ficam por cima da configuração do deployment e valem a partir da próxima requisição, sem reiniciar.

**Atribuições de modelo por operação.** Oito operações têm cada uma um fornecedor e uma string de modelo configuráveis:

| Operação | O que ela controla |
| --------- | -------------- |
| `table_description` | Descrições de tabela geradas por LLM |
| `column_description` | Descrições de coluna geradas por LLM |
| `relationship_inference` | Descoberta de candidatos a FK |
| `sql_generation` | Geração de NL → SQL |
| `table_selection` | Escolha de quais tabelas incluir no prompt de NL |
| `mcp_chat` | O loop de uso de ferramentas do painel do assistente de chat |
| `glossary_term_finding` | Buscar termos. Não tem padrão: uma varredura é recusada até que um seja escolhido |
| `library_pdf_structure` | Ler um PDF não estruturado ou um documento de texto simples na biblioteca de referência. Não tem padrão: veja [Ler um PDF não estruturado](#reading-an-unstructured-pdf) |

O campo de fornecedor aceita qualquer fornecedor compatível com `aisuite` (`anthropic`, `openai`, `groq`, `mistral`, `cohere`, entre outros) ou um endpoint local (`ollama`, `lmstudio`). Uma string de modelo em branco remove o override da organização e reverte para o padrão da implantação.

**Limite de taxa de NL.** Um limite opcional de requisições por período aplicado por função. Requisições em excesso retornam `429` com `Retry-After`.

**Registro de modelos vetoriais.** Uma lista de modelos de embedding (campos: `id`, `provider`, `dimensions`, opcionais `api_key_env` e `base_url`, flag `enabled`). Substituição de lista completa: toda entrada deve ter `id`, `provider`, e `dimensions`, ou a escrita é rejeitada com `400`.

**Chaves de API.** A chave de API de LLM de cada fornecedor é guardada criptografada via `provisa.core.org_secrets` (veja abaixo). A resposta do `GET` só diz se há chave para cada fornecedor e nunca devolve o valor. Enviar uma string vazia para um fornecedor apaga a chave dele. Em uma instalação de uma organização, as chamadas a esse fornecedor passam então a usar a variável de ambiente do deployment. Em um servidor de várias organizações o fornecedor fica sem chave, e as suas chamadas são recusadas. Veja [De onde vem uma chave de IA](secrets.md#where-an-ai-key-comes-from).


### Ler um PDF não estruturado {: #reading-an-unstructured-pdf }

Esta seção abrange documentos de texto simples (`.txt`) além de PDFs.

Um PDF com marcadores, com números de título em sequência ou com títulos claramente distintos do corpo é lido só pelas regras da biblioteca de referência. Texto simples é lido pelas mesmas regras, com os sinais que pode trazer: uma linha curta isolada, tudo em maiúsculas, uma linha sublinhada por uma fileira de `=` ou `-`, uma linha que termina em dois-pontos acima de um bloco recuado, e linhas em branco entre blocos. Um documento sem nada disso é lido por posição, e as suas seções são suposições. Para um documento assim, o modelo da organização pode decidir como ele é lido.

O modelo recebe uma amostra das linhas do documento e as regras de leitura, e responde com o perfil de leitura do documento:

- onde fica o sumário, ou que não há um;
- onde fica o índice remissivo, ou que não há um;
- o que marca cada nível de título.

Um PDF e um texto simples diferem na forma como o perfil localiza estes elementos:

|  | PDF | Texto simples |
|---|---|---|
| Cada linha da amostra traz | a sua página, texto, estilo (tamanho, negrito, itálico, fonte, maiúsculas), número de título e se está isolada | o seu número de linha, texto, sinais, contagem de palavras, se abre um bloco e número de título |
| Sumário e índice remissivo são localizados por | página | linha |
| Um nível de título é marcado por | tamanho, negrito, itálico, tudo em maiúsculas, número de título, fonte | tudo em maiúsculas, número de título, sublinhado (`=` ou `-`), linha isolada, dois-pontos acima de um bloco recuado, máximo de palavras |

Por exemplo, o nível 1 de um PDF pode ser negrito, 14 pt, tudo em maiúsculas, e o nível 2 numerado 1.2, em negrito. O nível 1 de um texto simples pode ser tudo em maiúsculas e sublinhado com `=`, e o nível 2 numerado 1.2.

As regras aplicam então esse perfil a cada linha. O sumário e o índice remissivo ficam fora das seções e das passagens, como em qualquer outro documento. Um perfil que não se ajusta ao documento não é usado, e as regras leem o documento sozinhas. Um perfil não se ajusta quando:

- um nível de título nomeia um sinal que o formato não traz, como um tamanho de fonte em texto simples;
- localiza o sumário ou o índice remissivo por página em texto simples, ou por linha em um PDF;
- o seu sumário ou índice remissivo passa do fim do documento;
- o seu sumário e o seu índice remissivo se sobrepõem;
- não nomeia sumário, índice remissivo nem nível de título algum;
- deixa de fora todas as páginas ou todas as linhas;
- um nível de título tem o estilo do corpo, sem número de título que o diferencie;
- nenhuma linha do documento tem o estilo de um nível de título;
- transforma em títulos mais de um terço das linhas do corpo.

O perfil é guardado com o documento de acordo com o conteúdo dele, então um arquivo inalterado nunca é enviado de novo e as suas seções permanecem as mesmas entre varreduras. Um steward pode corrigir o perfil no painel de detalhes do documento: a correção de um PDF dá páginas e estilos de letra, a de um texto simples dá linhas e sinais de texto. A correção é verificada da mesma forma e substitui o perfil do modelo até o arquivo mudar.

Duas configurações em **Admin → AI Models** ativam isso:

- um modelo para `library_pdf_structure`, que não tem padrão;
- **Read the structure of unstructured PDFs and plain text with this model** (`library.pdf_structure_by_model` em `PUT /admin/ai-models`), desativado por padrão.

O modelo só é consultado sobre um PDF ou texto simples em que as regras não encontram estrutura, e só enquanto as duas estiverem definidas. Nos demais casos as regras leem o documento sozinhas. Qualquer outro formato é lido só pelas regras. Um modelo nomeado cujo fornecedor não tem chave faz a indexação do documento falhar com o motivo, assim como uma chamada ao modelo que falha: as regras não o leem no lugar dele.

## Segredos Criptografados por Organização {: #per-org-encrypted-secrets }

`provisa/core/org_secrets.py` armazena credenciais que nunca devem aparecer como texto plano no banco de dados. Ele guarda as chaves de API dos fornecedores de IA (`{vendor}_api_key`) e a chave do Jev (`jev_api_key`).

Os valores são criptografados com o `encryption_service` do processo inteiro, de `provisa.encryption.runtime`, o mesmo mecanismo de `api_sources.auth`.

Doze fornecedores compatíveis com `aisuite` são suportados: `anthropic`, `openai`, `cohere`, `groq`, `mistral`, `xai`, `deepseek`, `together`, `fireworks`, `nebius`, `sambanova`, e `inception`. Google, AWS e Azure são excluídos porque exigem configuração além de uma simples chave de API (IDs de projeto, funções IAM, região). Fornecedores de endpoint local (`ollama`, `lmstudio`) não têm chave e são excluídos pelo mesmo motivo.

Passar `value=None` para `write_org_secret` exclui a linha. Chamadores que leem um segredo o consomem imediatamente (ex.: para construir um cliente LLM) e não devem ecoá-lo em nenhuma resposta de API.

## Endpoints REST e JSON:API Auto-Gerados {: #auto-generated-rest-jsonapi-endpoints }

Tabelas registradas são expostas como endpoints REST e JSON:API junto com a interface GraphQL.

| Interface | Caminho de montagem | Especificação |
| ----------- | ----------- | ------ |
| REST | `/rest/<table-id>` | GET/POST simples com parâmetros de consulta |
| JSON:API | `/jsonapi/<table-id>` | Compatível com [jsonapi.org](https://jsonapi.org) — paginação, relacionamentos, objetos de erro |

Esses endpoints aplicam o mesmo pipeline de segurança (RLS, mascaramento, verificações de função) que o endpoint GraphQL.

## Subscriptions

Subscriptions SSE são servidas em `GET /data/subscribe/{table}`. Três modos de entrega:

| Modo | Mecanismo | Quando usado |
| ------ | ----------- | ----------- |
| **LISTEN/NOTIFY** | `LISTEN` do PostgreSQL em um canal | Fontes PG com atividade de mutação |
| **Polling** | Reexecuta a consulta em intervalo | Fontes não-PG, ou quando CDC indisponível |
| **Debezium CDC** | Tópico Kafka do conector Debezium | Streams de mudança de alta frequência |

O cliente recebe `text/event-stream` com um evento JSON por linha alterada ou diff.

## Sistema de Eventos e Webhooks {: #event-webhook-system }

Mutações de banco de dados (INSERT/UPDATE/DELETE) podem acionar eventos de saída via os módulos `events/` e `webhooks/`.

```text
Mutation executed → EventDispatcher → match event trigger rules
                                          ↓
                               WebhookExecutor → HTTP POST to configured URL
```

Gatilhos de evento são definidos na config e correspondidos por tabela, tipo de operação, e filtro de linha opcional. Payloads de webhook incluem o tipo de operação, linha alterada, e contexto de função.

## Serviços em Segundo Plano {: #background-services }

Quatro laços em segundo plano iniciam durante o lifespan da app (`api/app.py`):

| Serviço | Intervalo | Propósito |
| --------- | ---------- | --------- |
| Laço de atualização de MV | 30 s | Consulta `get_due_for_refresh()`, executa CTAS ou DELETE+INSERT em MVs desatualizadas |
| Avaliação da replicação quente | `replication.hot_interval` | Promove uma tabela cuja contagem de instruções passou do seu limite e solicita sua réplica; rebaixa uma que caiu abaixo da metade. Roda no único processo que detém o bloqueio do agendador |
| Atualização das hot tables | `hot_tables.refresh_interval` | Lê de novo, da sua fonte, cada tabela mantida em memória, e descarta as que não consegue ler. Roda em cada worker, sobre as linhas do próprio worker |
| Poller de fonte API | Intervalo por fonte | Rebusca e recacheia fontes remotas REST/GraphQL/gRPC |

### Tabelas quentes e tabelas replicadas sob carga {: #hot-tables-and-replicated-when-busy-tables }

| Camada | Armazenamento | Critério de promoção | Latência de acesso |
| ------ | --------- | ------------------- | ---------------- |
| Quente | Memória em processo | Contagem de linhas < limite, ou é alvo de relacionamento | <1 ms |
| Replicada sob carga | Réplica no store do motor | `replicate` é Default ou Hot-N e as instruções governadas que leem a tabela passaram do seu limite | A leitura própria do motor no seu store |
| Fria | Fonte remota | Padrão | 50–500 ms |

Uma tabela fica em no máximo um dos dois: uma tabela gerida pela camada quente não é replicada por estar sob carga.

Uma tabela pequena que o motor lê é respondida da memória por padrão. A primeira instrução que o motor executa em uma tabela com no máximo `hot_tables.auto_threshold` linhas (1.000 por padrão), ou na tabela de destino igualmente pequena de um relacionamento, por exemplo em um join com uma tabela de outra fonte, a carrega inteira na memória do worker que atendeu a leitura. As instruções seguintes que o motor executa ali são respondidas a partir dessas linhas. Uma instrução que vai direto à própria fonte não carrega nada, e lê as linhas atuais dessa fonte mesmo enquanto a tabela está em memória.

- **Uma gravação feita pelo Provisa** aparece na leitura seguinte em todos os workers. A gravação muda uma marca mantida para a tabela no Redis compartilhado, ou no plano de controle quando a implantação não tem Redis compartilhado ou a plataforma tem várias regiões. Um worker verifica a marca antes de responder da memória, e lê a fonte quando a marca mudou. A verificação é uma ida e volta a esse armazenamento para cada instrução respondida a partir de uma tabela mantida em memória.
- **Uma mudança feita na fonte fora do Provisa** aparece depois do intervalo de atualização, `hot_tables.refresh_interval` (a vida padrão de uma view materializada, 300 segundos, quando não está definido).
- **Para desativar isso em uma tabela**, defina `hot: false` na tabela no arquivo de configuração. `hot: true` carrega a tabela quando o servidor inicia e responde todas as leituras dela da memória. Nenhuma tabela é mantida além de `hot_tables.max_rows` (o limite de tamanho acima quando não está definido) ou `hot_tables.max_bytes`.

## Importação de Metadados (Hasura v2 / DDN) {: #metadata-import-hasura-v2-ddn }

Implantações Hasura existentes podem ser convertidas para config Provisa sem reescrita manual.

| Módulo | Entrada | Saída |
| -------- | ------- | -------- |
| `hasura_v2/` | `metadata.yaml` do Hasura v2 | `config.yaml` do Provisa |
| `ddn/` | JSON de supergraph Hasura DDN | `config.yaml` do Provisa |

Ambos os conversores mapeiam tabelas rastreadas, relacionamentos, permissões, e esquemas remotos. O resultado é uma config Provisa completa pronta para implantação.

## Apollo Federation

`compiler/federation.py` expõe o Provisa como um subgraph Apollo Federation v2. O SDL do subgraph é auto-gerado a partir do esquema publicado com diretivas `@key` em colunas de chave primária e anotações `@external`/`@provides` em relacionamentos entre subgraphs. O Provisa responde a consultas `_entities` e `_service` exigidas pelo gateway de federação.

## Paginação Baseada em Cursor {: #cursor-based-pagination }

Todas as consultas de lista suportam paginação por cursor estilo Relay via `compiler/cursor.py`. Clientes passam argumentos `first`/`after` (para frente) ou `last`/`before` (para trás). O compilador codifica a posição da linha como um cursor base64 opaco e injeta as cláusulas `WHERE`/`LIMIT` apropriadas. Toda consulta de lista retorna um objeto `pageInfo`:

| Campo | Tipo | Descrição |
| ------- | ------ | ------------- |
| `hasNextPage` | Boolean | Verdadeiro se mais resultados existem após esta página |
| `hasPreviousPage` | Boolean | Verdadeiro se resultados existem antes desta página |
| `startCursor` | String | Cursor do primeiro nó nesta página |
| `endCursor` | String | Cursor do último nó nesta página |

## Consultas Agregadas {: #aggregate-queries }

Toda tabela registrada recebe um campo raiz auto-gerado `{table}_aggregate` (`compiler/aggregate_gen.py`). O tipo agregado expõe `count`, `sum`, `avg`, `min`, `max` por coluna numérica, e `nodes` para acesso a linha filtrado com seleção de campo completa (mesmo RLS/mascaramento que a consulta base). Um agregado sobre uma única tabela, de qualquer superfície (SQL ou compilada), é respondido por uma view materializada atualizada que o pré-agrega, sem nada declarado: uma view cujo SQL é um `GROUP BY` de uma única tabela com `SUM`, `COUNT`, `MIN` e `MAX` nomeados atende os agregados que agrupam por um subconjunto das suas colunas de agrupamento e filtram só por elas. Cada agregado é reagregado sobre os armazenados (`COUNT` como a soma das contagens armazenadas, `AVG` a partir de uma soma e uma contagem armazenadas da mesma coluna); o que a view não consegue responder exatamente fica para a tabela. A reescrita roda depois da governança, então um filtro de linha sobre uma das colunas de agrupamento da view é levado para a view, e um filtro de linha sobre qualquer outra coluna, ou uma máscara sobre uma coluna somada, deixa a leitura para a tabela.

## Automatic Persisted Queries (APQ)

`apq/cache.py` implementa o protocolo de fio Apollo APQ. Quando um cliente envia apenas um hash de consulta (`extensions.persistedQuery`), o Provisa o busca no Redis. Em caso de miss, ele retorna um erro `PersistedQueryNotFound`; o cliente tenta novamente com o corpo completo da consulta, que o Provisa armazena. Isso é separado do cache de resultado (`cache/`).

## Funções Herdadas {: #inherited-roles }

Direitos e concessões se resolvem de formas diferentes em tempo de execução.

Uma função nomeia, em ordem, as funções de que herda em `parents`. Na construção em tempo de execução, `security/inheritance.py` percorre os ancestrais de cada função em profundidade, nessa ordem, cada um uma vez, e os incorpora às próprias cópias dos dados carregados da construção, de modo que toda busca posterior permaneça indexada pelo id da função atuante.

**Direitos.** Uma função tem o que lhe é dado, intersectado com a união do que as suas funções pai têm, para capacidades, domínios e regiões igualmente, por `effective_rights`. As capacidades de uma função padrão se somam às dos seus ancestrais em vez de intersectar.

**Concessões.** O `visible_to` de uma coluna, e o `visible_to` de uma métrica, função ou webhook, vale para uma função filha quando qualquer entrada nomeia essa função filha ou qualquer função ancestral na cadeia da filha. `expand_grants` acrescenta a função filha a toda lista de concessões que nomeia um ancestral. A resolução das entradas de máscara é tratada à parte por `security/masking.resolve`, que percorre a mesma cadeia.

**Filtros de linha.** O RLS se resolve por tabela: a regra própria da função filha (sua regra de tabela antes da sua regra de domínio) AND as regras que as suas funções pai resolvem, combinadas com OR. Uma função pai sem regra representa todas as linhas. As restrições de escrita se resolvem por operação do mesmo modo: suas colunas são unidas e suas condições de linha e de verificação combinadas com OR.

**Propriedades.** Uma propriedade (limite de taxa, `max_rows`, um valor de sessão) vem da própria função ou, senão, do primeiro ancestral que a define, buscado em profundidade na ordem declarada dos pais.

Uma função pai deve existir e ser nomeada uma única vez. Uma função não pode ser a própria pai, nem diretamente nem por meio de um ciclo. Uma função da qual outras funções herdam não pode ser excluída até que todas as funções filhas sejam reatribuídas a outro pai.

As funções padrão são definidas em `core/standard_roles.yaml`, escritas em todo esquema de modelo a cada `init_schema` (`db.assert_standard_roles`) e recusadas pelas superfícies de administração e pelo carregador de configuração. Cada uma é um único trabalho: `viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin` e `platform_admin`. Uma requisição age com as funções que nomeia, cada uma verificada como atribuída no ambiente que a atende; várias funções agem como uma única meta-função, a união dos seus direitos (`security/meta_role.py`). Como funções e atribuições são linhas no esquema de cada ambiente, o que uma pessoa pode fazer em um ambiente vem apenas do que está atribuído ali, e nenhum ambiente substitui um direito. A função de sandbox que um visitante de "Try it Out" tem é uma união de funções padrão; o visitante lê as colunas de uma demo copiada pelas concessões que nomeiam `viewer` ou `data_steward`, que o sandbox herda.

## Hook de Aprovação ABAC {: #abac-approval-hook }

`auth/approval_hook.py` é um hook de autorização plugável invocado antes da execução da consulta, após RLS e mascaramento. Ele se integra com motores de política externos (OPA, serviços ABAC personalizados).

| Configuração | Descrição |
| --------- | ------------- |
| Transporte | `webhook` (HTTP POST), `grpc`, ou `unix_socket` |
| Escopo | Por tabela, por fonte, ou global |
| Política de fallback | `allow` ou `deny` quando o endpoint do hook está inacessível |

## Auto-Detecção de Tipo Enum {: #enum-type-auto-detection }

O `compiler/enum_detect.py` examina os tipos enum nativos do PostgreSQL (`pg_enum`) quando o esquema é gerado. Uma coluna de um tipo enum do PostgreSQL definido pelo usuário vira um tipo enum do GraphQL, e os valores dela viram membros do enum em vez de escalares de string.

## Gatilhos Programados {: #scheduled-triggers }

`scheduler/jobs.py` usa o APScheduler para executar jobs em segundo plano definidos como gatilhos cron ou de intervalo. Cada job pode fazer POST para uma URL de webhook ou executar uma mutação contra o endpoint de dados; a saída Kafka ao vivo de uma tabela (`live.outputs`) é consultada no mesmo agendador. Gatilhos são configurados via a API de administração (mutações `scheduledTrigger`) ou a chave `scheduled_triggers` na config YAML.

## Hints de Desempenho de Federação {: #federation-performance-hints }

`compiler/hints.py` analisa hints de steward embutidos em consultas como comentários usando a sintaxe de comentário do Provisa. O formato do hint varia por linguagem de consulta:

```graphql
# @provisa route=federated
{ orders { id amount } }
```

```sql
-- @provisa route=federated
SELECT id, amount FROM orders
```

```cypher
// @provisa route=federated
MATCH (o:Order) RETURN o.id, o.amount
```

| Hint | Efeito |
| ------ | -------- |
| `route=federated` | Força a federação através do motor de federação, contornando o roteamento de driver direto |
| `route=direct` | Força a execução de driver direto |
| `cache=true` | Aderir esta consulta ao cache de respostas (forma de comentário SQL: `-- @provisa cache=true`) |
| `cache_ttl=N` | Aderir e manter o resultado em cache por N segundos (`-- @provisa cache_ttl=N`) |

O cache de respostas é por adesão a cada requisição: GraphQL usa a diretiva `@cached(ttl: Int)`, SQL e Cypher o comentário `cache`/`cache_ttl`, gRPC os metadados de chamada `x-provisa-cache` / `x-provisa-cache-ttl`. A dica vale em todo transporte que carrega a linguagem (Cypher sobre HTTP, Bolt e Arrow Flight; GraphQL sobre HTTP e Arrow Flight). Uma requisição sem dica nunca lê nem grava o cache, e nenhuma forma lê dados mais recentes do que as configurações de fonte e tabela do operador permitem. Veja [Cache](configuration.md#per-request-opt-in).

## Restrições de escrita e presets em mutações {: #write-restrictions-and-presets-in-mutations }

Os `write_grants` de uma tabela indicam, por função e operação, quais colunas uma escrita pode nomear, quais linhas pode tocar e quais valores a própria permissão define. `compiler/write_admission.py` admite cada escrita na etapa de governança, de modo que GraphQL, SQL, Cypher e as demais superfícies recebem a mesma resposta: o direito `write`, a permissão da função para a operação, as colunas, os presets adicionados à instrução, o predicado `rows` combinado com AND no `WHERE` e o `check` avaliado sobre as novas linhas antes de qualquer coisa chegar a uma fonte. Os presets vêm de uma variável de sessão, de um literal ou do momento da escrita. A instrução não pode fornecer uma coluna com preset, então os presets não estão no tipo de entrada de mutação GraphQL gerado.

## Explorador de Esquema GraphQL Voyager {: #graphql-voyager-schema-explorer }

A UI de administração (`provisa-ui/src/pages/SchemaExplorer.tsx`) incorpora o GraphQL Voyager como visualização interativa do esquema. Ele desenha o esquema limitado ao papel como um diagrama entidade-relacionamento que se pode arrastar, ampliar e clicar, com tabelas como nós e relacionamentos como arestas. O esquema mostrado é sempre filtrado pelo papel selecionado no momento.

## Ordem de Aplicação de Segurança {: #security-enforcement-order }

Consultar não tem barreira de capacidade; a governança vem inteiramente de controles na camada de dados. Uma requisição de SQL bruto é recusada (HTTP 403) para qualquer tabela fora do escopo de objetos do papel antes de a governança rodar.

1. **Visibilidade de Objeto**: O esquema por função oculta tabelas/colunas não autorizadas; tabelas fora de escopo em SQL bruto são rejeitadas
2. **Aplicação de relacionamento**: Travessias devem existir no catálogo de relacionamentos aprovado, a menos que a função possua `ignore_relationships`. Entre as funções de sistema pré-carregadas, apenas `modeler` a possui. No modo de alta segurança a capacidade é ignorada e nenhuma travessia escapa do catálogo
3. **RLS**: Injeção de cláusula WHERE por tabela por função
4. **Mascaramento de Coluna**: Transformação de dados por coluna por função
5. **Limite de linhas (LIMIT)**: Limite de contagem de linhas para funções sem `full_results`; amostragem estatística aleatória é um recurso de consulta de usuário separado

Todas as quatro interfaces de consulta (HTTP, Flight, gRPC, pgwire) aplicam o mesmo pipeline de governança de Estágio 2; nenhum caminho de cliente pode contorná-lo sem contornar o servidor.

## Limites de Escalabilidade {: #scalability-limits }

O Provisa é uma camada fina de compilação e roteamento, e acrescenta poucos milissegundos à latência das consultas. Os caminhos em que o Provisa serializa os dados do resultado, porém, são limitados pela memória do processo. Dois caminhos não têm limite nenhum:

| Caminho | Limitado por memória? | Adequado para |
| ------ | -------------- | ------------- |
| JSON inline (HTTP) | Sim | Resultados pequenos-médios |
| **Streaming Arrow Flight (gRPC :8815)** | **Não** | **Ilimitado — streaming via Zaychik ou API Arrow do warehouse** |
| Protobuf gRPC inline (:50051) | Sim | Resultados médios, serviço-a-serviço |
| Redirecionamento: upload Provisa (JSON, CSV, NDJSON, Arrow IPC) | Sim | Resultados médios, download de arquivo |
| **Redirecionamento: CTAS (Parquet, ORC)** | **Não** | **Ilimitado — o motor de federação grava no S3** |

### Sondagem por Limite {: #threshold-probing }

Para redirecionamento baseado em limite, o Provisa injeta `LIMIT threshold + 1` na consulta como sonda. Se o resultado tiver menos linhas, ele retorna inline (resultado completo, sem trabalho desperdiçado). Se o resultado atingir o limite, a sonda é descartada e a consulta completa é reexecutada via CTAS ou upload Provisa. Isso evita `SELECT COUNT(*)` (que algumas fontes não otimizam) e funciona em qualquer fonte.

Para grandes cargas de trabalho analíticas, use:

- **Arrow Flight** (porta 8815) para streaming para ferramentas de dados; os batches fluem pelo Provisa sem materializar
- **Redirecionamento Parquet/ORC** para exportações baseadas em arquivo: o motor de federação grava diretamente no S3, e o Provisa retorna uma URL pré-assinada

## Infraestrutura {: #infrastructure }

| Serviço | Imagem | Porta | Propósito |
| --------- | ------- | ------ | --------- |
| Provisa API | (processo host) | 8001 | Endpoint HTTP/REST |
| Provisa Flight | (processo host) | 8815 | Servidor gRPC Arrow Flight |
| Provisa gRPC | (processo host) | 50051 | Servidor gRPC Protobuf |
| Motor de Federação | `trinodb/trino` (padrão) ou warehouse externo | 8080 / varia | Motor de federação de consulta — Trino para a stack embutida; Snowflake/Databricks/BigQuery/Fabric/Synapse/DuckDB para alvos de warehouse |
| Zaychik | `provisa-zaychik` (construído a partir do código-fonte) | 8480 | Proxy Arrow Flight SQL para Trino; não exigido para motores de warehouse |
| PostgreSQL | `pgvector/pgvector:pg16-trixie` | 5432 | Metadados de config + catálogo Iceberg |
| MongoDB | `mongo:7` | 27017 | Fonte de dados NoSQL de demonstração |
| MinIO | `minio/minio` | 9000/9001 | Armazenamento de objetos compatível com S3 |
| Redis | `redis:7-alpine` | 6379 | Cache de resultado de consulta |
| PgBouncer | `edoburu/pgbouncer` | 6432 | Pooling de conexão para PG |
| Kafka | `confluentinc/cp-kafka:7.6.0` | 9092 | Fontes de dados em streaming |
| Schema Registry | `confluentinc/cp-schema-registry:7.6.0` | 8081 | Gerenciamento de esquema Avro/Protobuf |
