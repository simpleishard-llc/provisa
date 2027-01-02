# Referência de API {: #api-reference }

## Visão geral {: #overview }

O Provisa expõe endpoints REST sob dois prefixos: `/data` para execução de consultas e introspecção de esquema, e `/admin` para gerenciamento de configuração. A maioria dos endpoints de dados exige um identificador de função. Operações de configuração de administração usam uma API GraphQL Strawberry em `/admin/graphql`.

---

## Autenticação {: #authentication }

Quando `auth.provider` está configurado em `provisa.yaml`, todos os endpoints exceto `/health` e `/setup/status` exigem um cabeçalho `Authorization: Bearer <token>`.

Sem autenticação configurada, o servidor roda em modo de desenvolvimento. Toda requisição é tratada como a identidade `anonymous`, que mapeia para todas as funções configuradas com acesso a domínio wildcard.

**Login (`POST /auth/login`)** é fornecido pelo provedor de autenticação ativo quando `provider: basic` está configurado. O formato de credencial e a resposta dependem do provedor.

**Introspecção de identidade:**

```http
GET /auth/me
```

Retorna o id, email, nome de exibição, associações a organizações e atribuições de função do usuário autenticado. Em modo de desenvolvimento retorna `dev_mode: true` com todos os IDs de função listados.

```http
GET /auth/provider-type
```

Retorna `{"provider": "<name>"}` ou `{"provider": null}` quando a autenticação não está configurada.

---

## Endpoints de Dados {: #data-endpoints }

### `POST /data/graphql`

Executa uma consulta ou mutação GraphQL.

**Corpo da requisição:**

```json
{
  "query": "{ orders(where: {region: {eq: \"us\"}}) { id amount } }",
  "variables": {},
  "role": "org_admin",
  "extensions": {}
}
```

**Filtros.** O `where` de um campo recebe uma condição por coluna, cada uma com seus operadores: `eq`, `neq`, `in`, `is_null`, e em tipos ordenados `gt`, `gte`, `lt`, `lte`, e em texto `like` e `ilike` (`like` ignorando maiúsculas e minúsculas). Todas as condições de um mesmo objeto devem valer. `_and` e `_or` recebem uma lista de objetos where, dos quais todos ou algum devem valer; `_not` recebe um objeto where e mantém as linhas para as quais ele não vale. `_not` é o NOT do SQL: uma comparação com valor nulo não é verdadeira nem falsa, então `{_not: {name: {eq: "x"}}}` não mantém uma linha cujo `name` é nulo. O nome de um relacionamento recebe um objeto where para as linhas relacionadas. Uma coluna mascarada não pode ser filtrada, nem dentro de `_not` nem em qualquer outro lugar.

A requisição é executada com sua função atuante: a função do usuário autenticado ou, no modo de desenvolvimento (sem autenticação), o cabeçalho `X-Provisa-Role`, `org_admin` quando o cabeçalho está ausente. O campo `role` no corpo não seleciona uma função. Se estiver presente, deve ser igual à função atuante; um valor diferente retorna `400` com o código `data.role_mismatch`, nomeando as duas funções. A mesma regra vale para `POST /data/sql`, `POST /data/query` e `POST /query/nl`.

**GraphQL sobre HTTP.** O endpoint segue a especificação GraphQL-over-HTTP. Ele também responde a `GET /data/graphql`, com `query`, `operationName`, `variables` e `extensions` codificados na URL (`variables` e `extensions` como strings JSON); uma mutação enviada com `GET` retorna `405`. Uma requisição cujo `Accept` lista `application/graphql-response+json` antes de `application/json` é respondida com esse tipo de mídia; qualquer outra requisição é respondida com `application/json`. Uma requisição que não é uma requisição GraphQL retorna `400`: sem corpo, um corpo que não é um objeto JSON, ou um parâmetro do tipo JSON errado (`query` e `operationName` são strings, `variables` e `extensions` são objetos). Um documento que não é analisado ou validado, ou cujas variáveis não podem ser convertidas, é respondido com seus `errors` e sem `data`: status `200` com `application/json`, e `400` com `application/graphql-response+json` ou quando `Accept` pede um formato de arquivo como CSV.

O campo `extensions` suporta o protocolo Automatic Persisted Query (APQ):

```json
{
  "extensions": {"persistedQuery": {"sha256Hash": "<sha256-of-query>"}}
}
```

**Cabeçalhos:**

- `X-Provisa-Role` — a função com que executar (modo de desenvolvimento); com autenticação, um pedido de função atendido só se ela estiver atribuída ao usuário
- `Accept` — formato de resposta (ver Negociação de Conteúdo)
- `Authorization` — `Bearer <token>` quando a autenticação está habilitada
- `X-Provisa-Redirect-Format` — formato do arquivo redirecionado, por nome ou tipo MIME; enviado sem um limite, força o redirecionamento em qualquer tamanho
- `X-Provisa-Redirect-Threshold` — contagem de linhas acima da qual este resultado é redirecionado; não precisa de outro cabeçalho e não pode ser maior que o limite do operador
- `X-Provisa-Redirect` — `true` para forçar o redirecionamento incondicionalmente

**Cache de respostas:** adesão por requisição com a diretiva de operação `@cached` (`query @cached(ttl: 60) { ... }`, `ttl` opcional); a mesma diretiva vale para GraphQL enviado por Arrow Flight. Cypher adere com uma linha `// @provisa cache=true` ou `// @provisa cache_ttl=N`, SPARQL (`/data/sparql`) com uma linha `# @provisa cache=true` ou `# @provisa cache_ttl=N`, gRPC com os metadados de chamada `x-provisa-cache: true` ou `x-provisa-cache-ttl: N`. Sem ela, a requisição não lê nem grava o cache de respostas. O cabeçalho de resposta `X-Provisa-Cache` informa `HIT` ou `MISS`. Veja [Cache](configuration.md#per-request-opt-in).

#### Cabeçalhos de requisição do cache de respostas {: #response-cache-request-headers }

`/data/graphql`, `/data/cypher`, a Neo4j Query API (`/db/{database}/query/v2`), `/data/rest` e `/data/jsonapi` também aceitam a adesão como cabeçalho de requisição. Cada forma abaixo se comporta como `@cached(ttl: N)`:

| Cabeçalho | Equivale a |
| --- | --- |
| `Cache-Control: max-age=N` / `Cache-Control: max-stale=N` | `@cached(ttl: N)` |
| `Cache-Control: max-stale` (sem valor) | `@cached` (o TTL do operador) |
| `Cache-Control: no-cache` / `no-store` | sem cache, o mesmo que não enviar nada |
| `x-provisa-cache: true` | `@cached` |
| `x-provisa-cache-ttl: N` | `@cached(ttl: N)` |

Uma requisição sem um desses cabeçalhos e sem indicação em seu texto não é armazenada em cache, embora caches HTTP simples armazenem por padrão. As configurações de cache do operador continuam valendo como em `@cached`: um cabeçalho nunca torna uma leitura mais recente do que elas permitem, e nunca é recusado por pedir um `ttl` maior. As demais diretivas de `Cache-Control` (`no-transform`, `min-fresh`, ...) são ignoradas, como a RFC 9111 exige de um cache.

Uma requisição pode indicar a adesão mais de uma vez: no texto e em um cabeçalho, ou em dois cabeçalhos. Se concordam, é armazenada em cache uma vez como pedido. Se divergem (por exemplo `@cached(ttl: 60)` com `Cache-Control: max-age=5`, ou `x-provisa-cache-ttl: 10` com `Cache-Control: max-age=20`), a requisição falha com `400` e o código `data.invalid_cache_control`, nomeando cada forma enviada. Um valor `N` que não seja um número inteiro de segundos falha do mesmo modo. Nenhuma forma é preferida à outra.

```bash
curl -H 'Cache-Control: max-age=120' -H 'X-Provisa-Role: analyst' \
  'http://localhost:8001/data/rest/sales/orders?limit=10'
```

**Resposta (JSON inline):**

```json
{
  "data": {
    "orders": [
      {"id": 1, "amount": 99.99}
    ]
  }
}
```

**Resposta (redirecionamento):**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

**Resposta (redirecionamento multi-raiz):**

```json
{
  "data": {
    "orders": null,
    "customers": null
  },
  "redirects": {
    "orders": {
      "redirect_url": "https://...",
      "row_count": 50000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    },
    "customers": {
      "redirect_url": "https://...",
      "row_count": 10000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    }
  }
}
```

Uma resposta multi-raiz é transmitida inline qualquer que seja o tamanho de seus campos, a menos que a requisição peça um redirecionamento. A chave `redirects` (plural) então mapeia nomes de campo para informações de redirecionamento.

**Cabeçalhos de cache:**

- `X-Provisa-Cache: HIT|MISS`
- `X-Provisa-Cache-Age: <seconds>` (em HIT)

**Capacidades exigidas:** `QUERY_DEVELOPMENT` para todas as requisições, incluindo introspecção.

---

### Negociação de Conteúdo {: #content-negotiation }

| Cabeçalho Accept | Formato |
| --- | --- |
| `application/json` | JSON (padrão) |
| `application/x-ndjson` | JSON delimitado por nova linha |
| `text/csv` | CSV |
| `application/vnd.apache.parquet` | Parquet |
| `application/vnd.apache.arrow.stream` | Arrow IPC |

---

### Redirecionamento {: #redirect }

Um resultado é gravado no S3, e uma URL pré-assinada é retornada, em quatro casos:

- ele tem mais linhas que o limite configurado pelo operador;
- ele tem mais linhas que o limite que a requisição informa, com `X-Provisa-Redirect-Threshold: N` ou a diretiva GraphQL `@redirect(threshold: N)`;
- a requisição informa um formato e nenhum limite, com `X-Provisa-Redirect-Format` ou `@redirect(format: ...)`, qualquer que seja o tamanho;
- a requisição envia `X-Provisa-Redirect: true`, qualquer que seja o tamanho.

Com um formato e um limite juntos, o limite decide e o formato diz como o arquivo é gravado. Um resultado que não ultrapassa o limite da própria requisição é respondido inline. `X-Provisa-Redirect: true` com um limite redireciona em qualquer tamanho. Um limite maior que o do operador é recusado com HTTP 403.

O limite do operador não se aplica a uma resposta JSON de GraphQL por HTTP. Ela é transmitida inline em qualquer tamanho, a menos que a requisição peça um redirecionamento de uma das outras três maneiras. Veja [Dimensionar o Redis para respostas GraphQL grandes](configuration.md#size-redis-for-large-graphql-answers).

| Formato de Redirecionamento | Gravado por | Memória |
| --- | --- | --- |
| `application/vnd.apache.parquet` | CTAS federado | Nenhuma — os dados nunca passam pelo Provisa |
| `application/x-orc` | CTAS federado | Nenhuma — os dados nunca passam pelo Provisa |
| `application/json` | Provisa | Limitado por memória |
| `application/x-ndjson` | Provisa | Limitado por memória |
| `text/csv` | Provisa | Limitado por memória |
| `application/vnd.apache.arrow.stream` | Provisa | Limitado por memória |

Para exportações analíticas grandes, use o redirecionamento para Parquet ou ORC. O motor de federação escreve direto no S3 em paralelo, e nenhum dado passa pelo Provisa.

```yaml
X-Provisa-Redirect-Format: application/vnd.apache.parquet
X-Provisa-Redirect-Threshold: 1000
```

---

### `POST /data/sql`

Executa SQL bruto através do pipeline de governança de Estágio 2.

**Corpo da requisição:**

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = 'us'",
  "role": "org_admin"
}
```

`params` (opcional) traz os valores dos marcadores `$1…$n` da instrução, em ordem, separados do seu texto:

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = $1 AND amount > $2",
  "params": ["us", 100]
}
```

Os valores são vinculados quando a instrução roda, pelo motor ou pelo driver da fonte, e nunca são escritos na instrução, então um valor não pode mudar o que a instrução é. Eles acompanham exatamente uma instrução cujos marcadores os numeram exatamente. Um lote de instruções, um marcador sem valor ou um valor que nenhum marcador recebe é recusado com `400` e o código `data.sql_parameters_do_not_fit` antes de a instrução ser governada ou executada. Uma instrução sem marcadores é enviada sem `params`, como antes.

**Capacidades exigidas:** `QUERY_DEVELOPMENT`.

Violações de governança em `POST /data/sql` retornam HTTP 403.

**Resposta:** Mesmo formato de `/data/graphql` (linhas JSON por padrão, negociado por conteúdo via `Accept`).

---

### `POST /data/sql/search_text`

Pesquisa as colunas de texto que quem chama pode ler, e entrega os resultados de cada banco de dados assim que ele termina. É a mesma chamada que `SELECT * FROM provisa.search_text(...)` enviada a `POST /data/sql`, com os mesmos direitos, máscaras, regras de linha, aprovação e registro de auditoria. Essa forma dá, em vez disso, uma única resposta final classificada.

**Corpo da requisição:**

```json
{
  "question": "late payment",
  "k": 10,
  "domains": "sales,support",
  "tables": "",
  "role": "org_admin"
}
```

Só `question` é obrigatório. `k` é quantos resultados pedir a cada banco de dados (10 quando omitido). `domains` e `tables` são nomes separados por vírgula que restringem a pesquisa. O cabeçalho `X-Provisa-Role` seleciona a função como em `POST /data/sql`.

**Resposta.** `text/event-stream`, uma mensagem JSON em cada linha `data:`. O campo `type` diz qual mensagem é.

| `type` | Quando | Outros campos |
| --- | --- | --- |
| `start` | Primeiro | `sources`: os bancos de dados sendo pesquisados. `rows`: as colunas que não podem ser pesquisadas, cada uma com o motivo |
| `source` | Uma vez para cada banco de dados, na ordem em que terminam | `source`: o banco de dados. `rows`: os seus melhores resultados, depois as suas colunas que não foram pesquisadas. `remaining`: os bancos de dados ainda sendo pesquisados |
| `done` | Por último, quando a pesquisa está completa | Nenhum |
| `error` | Por último, quando a pesquisa falha depois de começar | `detail`, `code` (`null` quando o erro não tem nenhum) e `params` |

```text
data: {"type":"start","sources":["PostgreSQL 1","PostgreSQL 2",null],"rows":[]}

data: {"type":"source","source":"PostgreSQL 2","rows":[{"domain":"sales","table":"notes","column":"body","row_key":"7","snippet":"Their late payment was waived","score":0.91,"ranked_by":"meaning+keyword","mentions":"[]","not_searched":null}],"remaining":["PostgreSQL 1",null]}

data: {"type":"done"}
```

Uma linha tem as colunas que `provisa.search_text` retorna; `mentions` é um array JSON como texto. `not_searched` é `null` em um resultado. Em uma coluna que não foi pesquisada ele contém o motivo, e ao lado só `domain`, `table` e `column` são preenchidos.

- **Nomes.** Um banco de dados é nomeado pelo rótulo do seu tipo ou marca no seletor de fontes, como `PostgreSQL` ou `GitHub`. Quando uma pesquisa abrange dois iguais, eles são numerados, e um nome representa o mesmo banco de dados em todas as mensagens dessa pesquisa. `Provisa` são as tabelas e views do próprio Provisa. `null` é a biblioteca de referência, que conta como um banco de dados. Os ids das fontes nunca são enviados.
- **Bancos de dados recusados.** Um banco de dados cujas leituras são todas recusadas à função não é listado, e a numeração não o revela. Um recusado depois que a pesquisa começou não recebe mensagem `source` e some do `remaining` seguinte.
- **Bancos de dados lentos ou com falha.** Nenhum dos dois faz a pesquisa falhar. Uma coluna cujo banco de dados respondeu com um erro, ou não respondeu a tempo, está nas `rows` desse banco com o motivo. A pesquisa termina em `error` quando nenhum banco de dados respondeu.
- **Palavras-chave.** Cada palavra inglesa da pergunta também é pesquisada em todas as formas que o dicionário lhe dá: `deliveries` encontra `delivery`, `paid` encontra `paying`, `went` encontra `goes`. Uma linha pontua pelas palavras inteiras que contém e que são uma dessas formas. As palavras não são reduzidas a um radical, então um substantivo e um verbo que são palavras separadas do dicionário não se encontram por palavra-chave: `deliveries` não encontra `delivered`. Uma palavra que o dicionário não lista, como um nome, um código ou uma palavra de outro idioma, é pesquisada como foi digitada.
- **Classificação.** Os resultados de cada banco de dados são classificados entre si. Ordene os resultados de vários bancos de dados por `score`.
- **Limite de tempo.** A pesquisa roda até quase atingir o tempo limite da sua requisição, e então nomeia o que não terminou.
- **Cancelamento.** Feche a requisição. As instruções ainda em execução são canceladas pelos seus drivers. [Três drivers não têm cancelamento](engines.md#statements-that-cannot-be-cancelled).

Uma chamada recusada antes da primeira mensagem é um erro HTTP comum. O texto de uma mensagem `error` é ocultado da mesma forma que o de um erro HTTP.

---

### `POST /data/query`

Um único endpoint para toda linguagem de consulta. Ele aceita GraphQL, SQL ou Cypher e detecta qual recebeu.

Consultas Cypher também podem ser enviadas ao endpoint exclusivo Cypher `POST /data/cypher`.

**Corpo da requisição:**

```json
{
  "query": "{ orders { id } }",
  "variables": {},
  "role": "org_admin"
}
```

`variables` contém as variáveis de uma consulta GraphQL, ou os parâmetros de uma consulta Cypher por nome, sem o `$`. `POST /data/cypher` os aceita da mesma forma. Nos dois endpoints, uma requisição Cypher que envia `params` é recusada com `400` e código `cypher.refused`.

Retorna `{"data": ...}` para GraphQL, `{"columns": [...], "rows": [...]}` para SQL e Cypher.

Os cabeçalhos `X-Provisa-Redirect`, `X-Provisa-Redirect-Format` e `X-Provisa-Redirect-Threshold` se aplicam aos três. Veja [Redirecionamento](#redirect).

---

### `POST /data/sql/explain`

Explique ou analise uma instrução SQL pelo pipeline governado.

O endpoint envolve o SQL **governado** na sintaxe EXPLAIN do dialeto: a instrução que realmente roda sob o papel de quem chama, depois de RLS e mascaramento. Então o plano que você vê é o da versão autorizada da consulta, não o da entrada bruta.

**Corpo da requisição:**

```json
{
  "sql": "SELECT id, amount FROM orders",
  "role": "org_admin",
  "analyze": false
}
```

Defina `analyze: true` para executar EXPLAIN ANALYZE. A consulta é executada e o plano traz contagens de linhas e tempos reais. Nem todo dialeto suporta ANALYZE; veja a tabela em [Planos de consulta e estatísticas](engines.md#query-plans-and-statistics).

**Resposta:** `{"plan": "<plan text or JSON>", "dialect": "trino", "analyzed": false}`

`400` quando o dialeto não tem suporte a EXPLAIN, ou quando `analyze: true` é solicitado em um dialeto que não o suporta (por exemplo, SQLite).

---

### `GET /data/engine/state`

Retorna o estado atual do shard do motor sem acordá-lo.

A UI consulta este endpoint para mostrar um aviso de inicialização enquanto o motor faz partida a frio. Ele nunca acorda o motor, então consultá-lo é seguro e não conta como atividade para o desligamento por ociosidade.

**Resposta:**

```json
{"state": "ready"}
```

Valores possíveis:

| Estado | Significado |
| --- | --- |
| `always-on` | Desktop, auto-hospedado ou coordenador próprio — sem gerenciamento de ciclo de vida |
| `ready` | O shard está no ar e aceitando consultas |
| `starting` | Cold start em andamento |
| `stopped` | O shard está escalado a zero |

---

### `POST /data/engine/prewarm`

Dispara um despertar do motor sem executar uma consulta.

Retorna `202 Accepted` na hora, e o despertar roda em segundo plano. Use quando quiser o motor pronto antes de chegar a primeira consulta, por exemplo a partir de um agendador que roda consultas alguns minutos depois.

**Resposta:** `202 Accepted`, corpo `{"started": true}`

---

### `GET /data/rest/{domain_id}/{table_name}`

Endpoint REST simples auto-gerado para cada tabela registrada. A query string mapeia para argumentos GraphQL e a requisição compila e executa através do mesmo pipeline (RLS, mascaramento, roteamento) que o GraphQL.

**Parâmetros de consulta:**

- `limit` — máximo de linhas (≥ 1)
- `offset` — pular linhas (≥ 0)
- `fields` — nomes de campo separados por vírgulas como o esquema GraphQL os escreve, em camelCase na convenção de nomes padrão, por exemplo `?fields=orderId,amount` (padrão: todos os campos escalares). Os nomes de campo de `filter` e `orderBy` seguem a mesma grafia. O JSON:API usa em vez disso o nome físico da coluna (`fields[orders]=order_id`).
- `filter` — array JSON de objetos de filtro `{"field", "comparator", "value"}`. Um valor é lido como o tipo da sua coluna, então `"100"` numa coluna numérica é comparado como 100; um valor que o tipo da coluna não comporta retorna `400`.
- `where` — uma condição inteira como um objeto JSON, com a forma do argumento `where` do GraphQL: `_and`, `_or`, `_not`, todos os operadores e a condição própria de um relacionamento, ex.: `?where={"_or":[{"region":{"eq":"EU"}},{"customer":{"name":{"like":"A%"}}}]}`. Os nomes seguem a grafia do GraphQL. Uma requisição informa `filter` ou `where`; os dois juntos retornam `400`.
- `orderBy` — array JSON de objetos de ordenação `{"field", "direction"}`. `direction` é um dos seis valores do [formato `orderBy`](#orderby-argument-format). `field` pode ser um caminho com pontos através de um relacionamento para um (`customer.name`); com `groupBy` pode ser `aggregate.count` ou `aggregate.<function>.<field>`.
- `fieldArgs` — os argumentos dos campos lidos, como um objeto JSON por caminho com pontos do campo, ex.: `?fields=id,lines.sku&fieldArgs={"lines":{"order_by":[{"sku":"asc"}],"limit":2}}`. A chave `""` é a própria tabela e aceita os argumentos sem parâmetro próprio, como `distinct_on` ou `having`. Um caminho que a requisição não lê retorna `400`.
- `params` — os parâmetros da tabela como um objeto JSON por nome de parâmetro, ex.: `?params={"region":"EU"}`. Uma tabela registrada sobre uma API, ou uma tabela de consulta, tem um parâmetro para cada entrada que sua origem recebe. Uma leitura sem um parâmetro obrigatório retorna `400` nomeando-o, assim como um nome para o qual a tabela não tem parâmetro. Cada valor é verificado contra o tipo do seu parâmetro.

Valores de filtro e de parâmetro seguem como variáveis ao lado do texto GraphQL que o endpoint monta, então um valor com aspas é comparado como foi escrito.

A função autenticada é exigida; requisições não autenticadas retornam `401`. Uma especificação OpenAPI para essas rotas é servida em `GET /data/rest/openapi.json` com Swagger UI em `GET /data/rest/docs`.

**Cache de respostas:** adesão com um cabeçalho de requisição, `Cache-Control: max-age=N` ou `x-provisa-cache: true` (veja [Cabeçalhos de requisição do cache de respostas](#response-cache-request-headers)). Toda resposta traz `X-Provisa-Cache: HIT|MISS`, e `X-Provisa-Cache-Age` em um acerto.

#### Explorador OpenAPI / Swagger UI {: #openapi-swagger-ui-explorer }

A página do explorador OpenAPI (`/app/openapi`) incorpora o Swagger UI num iframe isolado. A especificação é limitada ao papel, então só aparecem as tabelas e colunas que o papel atual pode ver, e o seletor de domínio pode restringi-la ainda mais. A UI alterna sozinha entre os temas claro e escuro.

A página carrega o HTML da especificação com `fetch()` em vez de um `src` direto do iframe. Assim a requisição leva o token bearer da sessão, e as requisições relativas do próprio Swagger UI se resolvem contra a mesma origem.

Aberta a partir de um link NL "Abrir no OpenAPI", ou de "Ver em OpenAPI" no painel Provisa da página GraphQL, a página expande o endpoint de destino, preenche os parâmetros de consulta a partir da URL que recebe (ex. `aggregate`, `groupBy`) e clica em Execute, consultando o DOM para que cada etapa termine antes de a próxima começar.

---

### `GET /data/jsonapi/{domain_id}/{table_name}`

Endpoint compatível com [JSON:API](https://jsonapi.org), auto-gerado para cada tabela registrada. Mesmo RLS, mascaramento e roteamento que o GraphQL.

**Cabeçalho `Accept`:** deve incluir `application/vnd.api+json` (o media type JSON:API) ou a requisição retorna `406`.

**Parâmetros de consulta:**

- `fields[<type>]` — conjuntos esparsos de campos, por exemplo `?fields[orders]=amount`. Os nomes são os nomes físicos das colunas, por exemplo `fields[orders]=order_id`, assim como em `filter[...]`, `sort` e nas chaves dos atributos emitidos. O REST usa em vez disso a grafia do GraphQL (`fields=orderId`).
- `filter[<col>]` / `filter[<col>][<op>]` — ex.: `?filter[region]=US`, `?filter[amount][gt]=100`. Um valor é lido como o tipo da sua coluna; um valor que o tipo não comporta retorna `400`.
- `filter` — uma condição inteira como um objeto JSON, como o `where` do endpoint REST, com nomes físicos: `?filter={"_or":[{"region":{"eq":"EU"}},{"order_total":{"gt":100}}]}`.
- `params` — os parâmetros da tabela como um objeto JSON por nome de parâmetro, ex.: `?params={"region":"EU"}`, como no endpoint REST. Um parâmetro obrigatório ausente retorna `400` nomeando-o; um nome desconhecido ou um valor de tipo errado retorna `400` com `source.parameter` igual a `params`. Os links de paginação mantêm o parâmetro.
- `sort` — separado por vírgula, prefixo `-` para descendente, ex.: `?sort=-created_at,amount`. Uma chave pode ser um caminho com pontos através de um relacionamento para um (`customer.name`) e pode terminar em `:nulls_first` ou `:nulls_last`. Com `groupBy` pode ser `aggregate.count` ou `aggregate.<function>.<column>`.
- `page[number]` / `page[size]` — paginação
- `page[offset]` — as linhas puladas antes da primeira página, para um início que não é múltiplo de `page[size]`
- `fieldArgs` — os argumentos dos campos lidos, como no endpoint REST, com nomes físicos
- `page[total]` — `true` conta as linhas que o filtro encontra e retorna `meta.total` e `links.last`. Sem ele, a resposta traz só `links.self`, `links.first`, `links.prev` e `links.next`, e o banco de dados não executa nenhuma contagem. Qualquer valor diferente de `true` ou `false` retorna `400`. Os links de uma resposta mantêm o parâmetro.
- `aggregate` — funções de agregação separadas por vírgula a executar em vez de recuperação de linhas: `count`, `sum`, `avg`, `stddev`, `variance`, `min`, `max`. Use `?aggregate=count,sum` para solicitar um subconjunto. Respostas de agregação retornam `data: null` com resultados em `meta.aggregate`.
- `groupBy` — nomes de coluna separados por vírgula; usado com `?aggregate=` para agrupar resultados. Apenas colunas no enum `DistinctOnColumn` da tabela são válidas; o servidor retorna `400` para qualquer coluna que a função não possa ver.
- `includeNodes` — `true` para incluir colunas escalares da tabela base (e escalares de dimensão unida nomeados em `include=`) dentro do array `nodes` de cada linha de grupo. Obrigatório quando uma consulta NL de agrupamento também solicita detalhes de dimensão.

- `include` — nomes de relacionamento separados por vírgula, na grafia física, p. ex. `?include=order_items,shipment`: cada recurso relacionado é retornado uma vez em `included`, e cada recurso primário liga o que inclui em `relationships.<name>.data` (uma lista de identificadores de recurso para um relacionamento para-muitos, um identificador ou `null` para um para-um).

As respostas são objetos de recurso com `type`/`id`/`attributes`. Nenhuma tabela é recusada por não declarar chave primária. O `id` de um recurso é escolhido nesta ordem:

1. Sua chave primária declarada. Para uma chave composta, os valores são unidos por `:` na ordem da chave (`7:2` para a linha 2 do pedido 7). Um `:` ou `\` dentro de um valor é escapado com `\`.
2. A coluna para a qual um relacionamento aprovado aponta.
3. Uma coluna chamada `id`.
4. A posição do recurso na resposta.

Uma consulta de recurso único (`GET /data/jsonapi/{domain_id}/{table_name}/{id}`) só é oferecida quando o id é um identificador real, um dos três primeiros. Uma tabela identificada apenas pela posição responde a requisições de lista e a includes, mas não a consultas de recurso único.

Para `include`, um recurso alcançado por um relacionamento muitos-para-um é identificado pela coluna para a qual esse relacionamento aponta. Um recurso alcançado por um relacionamento um-para-muitos é identificado pela sua chave primária quando uma é declarada, e caso contrário pela sua posição entre os recursos incluídos do seu pai. Cada linha filha continua sendo um recurso próprio.

Os erros seguem o formato do objeto de erro JSON:API.

**Cache de respostas:** adesão com um cabeçalho de requisição, `Cache-Control: max-age=N` ou `x-provisa-cache: true` (veja [Cabeçalhos de requisição do cache de respostas](#response-cache-request-headers)). Toda resposta traz `X-Provisa-Cache: HIT|MISS`, e `X-Provisa-Cache-Age` em um acerto. Duas formas divergentes retornam `400` como objeto de erro do JSON:API.

#### Comandos JSON:API {: #jsonapi-commands }

Os comandos atribuídos a uma função são servidos em `/data/jsonapi/<domain>/commands/<name>`.

- Um comando do tipo consulta: `GET /data/jsonapi/<domain>/commands/<name>` com os mesmos parâmetros `filter`, `sort`, `page[number]`, `page[size]` e de argumentos declarados que as leituras de tabela recebem. As linhas são devolvidas em `meta.rows`; uma linha de comando não é um recurso, então não há envelope `data`.
- Um comando do tipo mutação: `POST /data/jsonapi/<domain>/commands/<name>`. O corpo é um objeto JSON cujo campo `meta` contém os argumentos do comando. A resposta traz o valor de retorno em `meta`.

O nome `commands` é reservado: uma tabela chamada `commands` é recusada no registro, de modo que o caminho dos comandos nunca encobre uma tabela.

#### Explorador JSON:API {: #jsonapi-explorer }

A página do explorador JSON:API (`/app/jsonapi`) é uma UI de navegador sobre esses endpoints. Selecione uma tabela na lista agrupada por domínio, então configure:

- **Fields** — escolha quais colunas incluir (sparse fieldset); deixe todas desmarcadas para solicitar todas as colunas
- **Relationships** — selecione nomes de relacionamento derivados de FK para carregar via `?include=`
- **Filter** — campo, operador (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `like`), e valor
- **Sort** — um campo, ascendente ou descendente
- **Aggregate** — escolha colunas de agrupamento na lista validada pelo servidor, então marque uma ou mais funções de agregação; quando colunas de agrupamento são selecionadas, uma caixa de seleção "Include nodes" anexa colunas escalares da tabela base a cada linha
- **Page size** — recursos por página, com navegação primeira/anterior/próxima/última

Os resultados são renderizados em uma visão de resumo formatada (cartões de recurso com âncoras de relacionamento clicáveis) ou em uma aba JSON bruto. A URL de requisição ativa é exibida e pode ser copiada. A seleção de tabela e o tamanho de página persistem entre sessões em `localStorage`.

Quando navegado a partir de um link NL "Open in JSON:API", o explorador pré-seleciona a tabela e popula o seletor de agregação a partir dos parâmetros de consulta gerados por NL, então executa a requisição automaticamente.

---

### `POST /query/nl`

Envia uma pergunta em linguagem natural. O serviço inicia um job assíncrono e retorna `202 Accepted` com um `job_id` imediatamente. Requer um provedor LLM configurado na seção de configuração `ai_models`.

**Corpo da requisição:**

```json
{"q": "How many orders were placed last month?", "role": "org_admin"}
```

`strict` define o que as consultas geradas podem usar: `"api"` (o padrão), `"sql_cypher"` ou `"any_join"`. Para uma função que não pode contornar relacionamentos aprovados, o último é respondido como `"sql_cypher"`. `GET /query/nl/mode` lista as opções que a função ativa tem, como `{"choices": [...]}`. Os valores antigos `true` e `false` ainda funcionam, como `"api"` e `"any_join"`.

Retorna `{"job_id": "<id>"}`. Exceder o limite de taxa de NL por função retorna `429` com um cabeçalho `Retry-After`.

**Recuperar o resultado:**

- `GET /query/nl/{job_id}` — polling. Retorna o documento do job.
- `GET /query/nl/{job_id}/stream` — SSE. Um evento `branch` por alvo de geração conforme completa, seguido de um evento `done`.

Três laços de geração (Cypher, GraphQL, SQL) rodam em paralelo, cada um validado através do compilador e refinado em caso de erro. O prompt é escopado ao esquema visível da função. O documento de resultado chaveia cada ramo por alvo:

```json
{
  "job_id": "<id>",
  "state": "complete",
  "branches": {
    "cypher":  {"query": "MATCH ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "graphql": {"query": "{ ... }",   "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "sql":     {"query": "SELECT ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"}
  }
}
```

`elapsed_ms` é quanto tempo a consulta levou para rodar, e `route` é como ela foi respondida: `direct` (pela sua fonte), `engine` (pelo motor de federação) ou `cache`. Ambos são `null` em um ramo sem consulta; `route` também é `null` em uma leitura de linha de JSON:API ou OpenAPI, que o seu próprio endpoint responde.

Um ramo que esgota suas iterações devolve `query: null`, `result: null` e uma string `error`. Toda consulta gerada roda com os direitos do consumidor e a governança do estágio 2 aplicada; o serviço nunca contorna a governança.

#### A página Ask your data {: #the-ask-your-data-page }

**Ask your data** é um [agente](define-an-agent.md) que acompanha o Provisa, na página Agents. Ele trabalha dentro dos domínios e com a função escolhidos na caixa da pergunta. Enter envia a pergunta, e Shift+Enter acrescenta uma linha. A resposta abre com um resumo e as linhas, desenhadas como gráfico quando um é adequado e como tabela nos demais casos. Ao lado, a página diz como a pergunta foi respondida, e abaixo mostra a consulta em cada linguagem. Você pode fazer uma pergunta de acompanhamento no fim da página.

#### Group-By em NL com detalhes de dimensão {: #nl-group-by-with-dimension-details }

Pense numa consulta NL com group-by que também projeta colunas de uma tabela de dimensão unida, como "contagem de solicitações por usuário com nome de usuário e e-mail". O executor deriva caminhos com pontos por campo (`dim_paths`) das colunas de dimensão do SELECT. Esses caminhos preenchem o parâmetro `includeNodes=` nas URLs geradas para os painéis JSON:API e OpenAPI, para que esses painéis peçam os mesmos campos de dimensão unida que os ramos SQL e GraphQL resolveram. Sem eles, `includeNodes=true` devolveria só os campos escalares da própria tabela agregada base.

No painel gRPC, o `{Type}GroupByRequest` gerado carrega `include_nodes` (bool) e `include` (string repetida de nomes de campo de relacionamento). O `{Type}GroupByRow` retornado inclui um campo `nodes` tipado com as linhas de detalhe de dimensão.

---

### `GET /data/sdl`

Retorna o SDL GraphQL para o esquema de uma função.

**Cabeçalhos:** `X-Provisa-Role: <role_id>` (obrigatório)

**Parâmetros de consulta:**

- `domain` — IDs de domínio separados por vírgula. Quando definido, a resposta é filtrada para o(s) domínio(s) nomeado(s) e tabelas alcançáveis a partir deles.

**Resposta:** SDL GraphQL em `text/plain`.

---

### `GET /data/introspection`

Retorna o JSON de introspecção GraphQL, opcionalmente filtrado por domínio.

**Cabeçalhos:** `X-Provisa-Role: <role_id>` (obrigatório)

**Parâmetros de consulta:** `domain` — IDs de domínio separados por vírgula.

**Resposta:** resultado de introspecção `application/json`.

---

### `GET /data/graph-schema`

Retorna a visão em grafo do esquema da função: rótulos de nó e seus tipos de relacionamento, para clientes Cypher/grafo. Inclui `pk_columns` por rótulo de nó para que os chamadores possam determinar as colunas de chave primária.

**Resposta:** `application/json` com `node_labels` (cada um carregando `pk`/`pk_columns`) e `relationship_types`.

Cada tipo de relacionamento também traz `junction_table_name` e `properties`. Numa aresta de junção, o primeiro nomeia a tabela associativa que ela percorre, e o segundo lista as colunas dessa tabela, legíveis como `r.attr` e filtráveis em `WHERE`. Numa aresta de chave estrangeira o nome é `null` e a lista fica vazia, e é assim que um cliente distingue as duas. A tabela de junção nunca é um rótulo de nó. Ela é a aresta, então não tem etiqueta num cliente de grafos nem linha em `node_labels`.

---

### `GET /data/domains`

Retorna IDs de domínio acessíveis à função requisitante.

**Cabeçalhos:** `X-Provisa-Role: <role_id>` (obrigatório)

**Resposta:** `["sales", "support", ...]`

---

### `GET /data/schema-version`

Retorna a string de versão do esquema atual. Combina um nonce por boot com um contador de reconstrução. Clientes usam isso para invalidar caches de esquema após reinicializações do servidor.

**Resposta:** `{"version": "<boot-id>-<counter>"}`

---

### `GET /data/catalog`

Retorna o catálogo da função com que a requisição é executada: as tabelas servidas a essa função, como a listagem do Arrow Flight as dá.

**Resposta:** `{"tables": [{"path": ["<domain>", "<table>"], "schema": "<base64>"}]}`. `schema` é o esquema Arrow da tabela na codificação Arrow IPC: cada coluna com o nome pelo qual o SQL a lê, com seu tipo registrado, sua descrição e seus metadados de chave (`primary_key`, `references`) nos metadados do campo. Comandos e métricas não são listados.

A função é a que a camada de autenticação estabeleceu (`X-Provisa-Role` pode pedir uma função tida, ou um conjunto separado por vírgulas). Uma implantação sem provedor de autenticação lista o catálogo inteiro, como a listagem do Flight. O driver JDBC lê esta rota quando a porta Flight não está acessível.

---

### `GET /data/proto/{role_id}`

Retorna o arquivo `.proto` auto-gerado para uma função.

**Resposta:** esquema protobuf em `text/plain`.

`{role_id}` é uma função que o chamador possui, ou um conjunto de funções possuídas separadas por vírgulas (`analyst,org_admin`), servido como a metafunção do conjunto: a união do que é concedido aos seus membros. Uma função que o chamador não possui é recusada com `403 auth.role_not_assigned`, e um id de metafunção nomeado diretamente com `403 auth.meta_role_named`. `?domains=a,b` restringe o proto a esses domínios; um domínio que a função não alcança é recusado com `403 data.domain_not_accessible`. Uma função sem superfície de dados responde `404 data.no_proto_for_role`, uma função desconhecida `404 data.no_role` e um modelo ainda não construído `503 data.schema_cache_not_ready`.

Cada tabela no esquema da função produz uma `message` proto. Relacionamentos produzem campos de mensagem aninhados. O serviço lista RPCs apenas para as tabelas na raiz do esquema da função, as mesmas do seu tipo `Query` do GraphQL; uma tabela relacionada tem sua mensagem e é alcançada pelo seu relacionamento.

Adicione `?domains=a,b` para restringir o arquivo a esses domínios. O serviço lista então RPCs para as tabelas próprias dos domínios escolhidos; as tabelas relacionadas a elas aparecem como mensagens.

O arquivo acompanha o modelo. Ele é regenerado com o esquema da função sempre que o modelo ou a função muda, inclusive o de uma metafunção. Mapeamento de tipos: `integer → int32`, `bigint → int64`, `varchar → string`, `decimal → double`, `boolean → bool`, `timestamp → google.protobuf.Timestamp`.

---

### `GET /data/subscribe/{table}`

Stream de Server-Sent Events para notificações de mudança em tempo real a partir de uma tabela.

A entrega de notificações usa um provedor plugável escolhido por tipo de fonte: fontes PostgreSQL usam `LISTEN/NOTIFY` (via asyncpg), fontes MongoDB usam Change Streams (`collection.watch()`), e fontes Kafka usam grupos de consumidores. Cada provedor implementa uma interface comum de observação assíncrona. Filtragem RLS e validação de esquema se aplicam independentemente do provedor. Fontes WebSocket e RSS também são suportadas.

**Cabeçalho — `X-Provisa-Sink`:** Defina para um alvo Kafka (ex.: `kafka://broker:9092/topic`) para redirecionar eventos de mudança para um sink Kafka em vez da resposta SSE. O servidor inicia um consumidor sink e retorna `202 Accepted` em vez de um stream aberto.

### `POST /data/sources/{source_id}/signal`

Informa ao Provisa que uma fonte mudou, sem linhas: o receptor do sinal de mudança `signal`. Cada tabela da fonte cujo sinal de mudança é `signal` (o seu próprio, senão o da sua fonte) é tratada como escrita, como em uma escrita pelo Provisa: suas respostas em cache são descartadas, as views materializadas sobre ela ficam desatualizadas e uma construção da sua réplica é solicitada. A construção de uma tabela protegida contra carga espera sua janela fora de pico. `?table=schema.table` sinaliza uma tabela.

A função do chamador precisa do direito de escrita e deve alcançar o domínio de cada tabela que sinaliza. A resposta é `202 Accepted` com as tabelas sinalizadas:

```json
{"signalled": ["public.orders"]}
```

Uma fonte que não existe, ou uma `table` que ela não tem, responde `404`; uma fonte sem nenhuma tabela no sinal de mudança `signal` responde `409`, porque nada seria atualizado.

---

## Endpoints REST de Administração {: #admin-rest-endpoints }

### Config

#### `GET /admin/config`

Baixa o `provisa.yaml` atual como `application/x-yaml` com um cabeçalho `Content-Disposition: attachment`.

#### `PUT /admin/config`

Envia um YAML de configuração revisado. O servidor grava um backup `.bak`, salva o novo arquivo, recarrega dele as configurações da implantação e o aplica ao model store como um seed explícito e único: o que o arquivo declara é adicionado ou atualizado pelo model store, e nada é removido. Um reinício posterior lê as configurações do arquivo e nunca mais aplica o seu modelo; depois da primeira inicialização, só o model store é dono do modelo.

**Corpo da requisição:** Conteúdo YAML bruto.

**Resposta:**

```json
{
  "success": true,
  "message": "Config uploaded and applied",
  "text_proposals": [
    {
      "source_id": "pg",
      "schema_name": "public",
      "table_name": "tickets",
      "proposal": {
        "status": "sampled",
        "error": null,
        "columns": [
          {"name": "notes", "prose": true, "ticked": true, "reason": "prose",
           "values": 100, "words": 12.0, "different": 0.97, "found": null}
        ],
        "key": ["id"],
        "suggested_key": null,
        "updates_followed": false,
        "suggested_timestamp": null
      }
    }
  ]
}
```

`text_proposals` é descrito em [Propostas de texto de uma aplicação](#text-proposals-of-an-apply).

Em falha de recarregamento: `{"success": false, "message": "<error>"}`.

#### Propostas de texto de uma aplicação {: #text-proposals-of-an-apply }

`PUT /admin/config` e `POST /admin/import/hasura/apply` respondem `text_proposals`: uma entrada para cada tabela que a aplicação registrou pela primeira vez, na ordem em que a configuração as declara. Uma tabela que a organização já tinha não recebe entrada, então aplicar o mesmo arquivo de novo responde uma lista vazia. Uma simulação não registra nada e não responde nenhuma.

Cada entrada nomeia a tabela (`source_id`, `schema_name`, `table_name`) e contém a `proposal` que o formulário de registro mostra para ela, lida de uma amostra das colunas de texto da tabela:

| Campo | Significado |
|---|---|
| `status` | `sampled`; `failed` (a tabela está registrada, a amostra não pôde ser lida, `error` diz por quê); `not_read` (nada tira amostras da fonte, ou a tabela está aposentada); `source_declares` (uma fonte de aplicação, cujo conector marca as próprias colunas de linguagem natural) |
| `columns` | Uma para cada coluna de texto avaliada: `ticked` é o que o formulário marcaria como `natural_language`, `reason` o porquê, com `values`, `words` (mediana de palavras) e `different` (parcela de valores distintos) |
| `key` | A chave primária da tabela. Vazia: nada é marcado, e `suggested_key` é a coluna que a amostra sugere |
| `updates_followed` | Se a fonte fornece as próprias mudanças; quando falso, `suggested_timestamp` é a coluna que a amostra sugere como o momento da última alteração da linha |

Uma proposta não coloca nenhuma tag. Os `tag_assignments` da configuração definem o que recebe tag.

As amostras de uma aplicação são lidas juntas, no máximo 8 tabelas por vez, então a resposta espera pelas amostras mais lentas e não por cada amostra em sequência. Uma amostra que falhou é respondida ao lado das outras e a aplicação permanece.

`provisa apply` imprime uma linha por proposta depois das contagens; `--json` imprime a resposta como está.

#### `GET /admin/config/live`

Baixa o modelo como está, escrito como arquivo de configuração. Ele traz as configurações do arquivo de deployment, com cada seção do modelo lida do model store: stores, regiões, fontes, domínios, papéis, data products, termos do glossário, tabelas e suas colunas, relacionamentos, métricas, tags e suas atribuições, filtros de linha, commands, webhooks, gatilhos agendados e regras de nomes. Aplicado a um model store vazio, o arquivo constrói o mesmo modelo. O que o deployment semeia em todo store (as fontes embutidas e suas tabelas, os domínios de sistema, `org_admin` e `platform_admin`) fica de fora.

**Parâmetro de consulta:** `sections` (opcional) — uma lista de seções do modelo separadas por vírgulas, por exemplo `sources,tables`. Só essas seções são escritas; um nome desconhecido responde 400 `settings.export_unknown_section`.

O endpoint fica aberto em toda implantação para um chamador com o direito sobre as configurações da implantação; a seção Arquivo de configuração da página de administração o oferece como **Exportar modelo**.

Retorna `application/x-yaml` com `Content-Disposition: attachment; filename=provisa.live.yaml`.

#### `GET /admin/config/diff`

Devolve os dois lados do diff de configuração, `original` (a base na inicialização) e `current` (o estado ao vivo), normalizados do mesmo jeito, para que a comparação mostre só mudanças reais e ignore reordenações e alterações de comentários.

**Resposta:**

```json
{"original": "<yaml>", "current": "<yaml>"}
```

#### `POST /admin/config/patch`

Gera um patch em diff unificado da linha de base para a configuração enviada.

Envie o YAML revisado como corpo da requisição. A resposta é um arquivo `text/x-patch` (`provisa.config.patch`) que `git apply` ou `patch` aplicam como está, útil para fazer commit, por um pipeline de CI/CD, de mudanças de configuração feitas na UI.

---

### Settings

#### `GET /admin/settings`

Retorna as configurações atuais da plataforma como JSON.

**Resposta:**

```json
{
  "redirect": {
    "enabled": true,
    "threshold": 10000,
    "default_format": "application/vnd.apache.parquet",
    "ttl": 3600
  },
  "sampling": {
    "default_sample_size": 1000
  },
  "cache": {
    "default_ttl": 300
  },
  "naming": {
    "domain_prefix": false,
    "convention": "apollo_graphql"
  },
  "relationships": {
    "auto_track_fk": true
  },
  "otel": {
    "endpoint": "http://otel-collector:4318",
    "service_name": "provisa",
    "sample_rate": 1.0,
    "support_endpoint": "",
    "support_redact_sql_literals": true,
    "support_redact_attributes": []
  }
}
```

#### `PUT /admin/settings`

Atualiza as configurações da plataforma em tempo de execução. Todo campo é opcional, e só mudam as chaves presentes no corpo.

**Corpo da requisição (exemplo parcial):**

```json
{
  "otel": {
    "support_endpoint": "https://telemetry.vendor.com/v1/traces",
    "support_redact_sql_literals": true,
    "support_redact_attributes": ["db.statement", "user.email"]
  },
  "cache": {"default_ttl": 600}
}
```

Campos atualizáveis por seção:

- `redirect`: `enabled`, `threshold`, `default_format`, `ttl`
- `sampling`: `default_sample_size`
- `cache`: `default_ttl`
- `naming`: `domain_prefix`, `convention` — grava no arquivo de configuração e aciona recarregamento de esquema
- `relationships`: `auto_track_fk` — governa apenas o rastreamento de chaves estrangeiras. Um relacionamento apoiado em junção é declarado no registro da tabela e nunca é inferido, então esta configuração não o alcança.
- `otel`: `endpoint`, `service_name`, `sample_rate`, `support_endpoint`, `support_redact_sql_literals`, `support_redact_attributes`

**Resposta:**

```json
{"success": true, "updated": ["otel.support_endpoint", "cache.default_ttl"]}
```

---

### Modelos de IA {: #ai-models }

#### `GET /admin/ai-models`

Retorna as atribuições de modelo de IA da organização atuante, o registro de modelos de vetor e o limite de taxa de NL.

**Resposta:**

```json
{
  "ai_models": {
    "relationship_inference": {"vendor": "anthropic", "model": "claude-sonnet-4-5"},
    "sql_generation": "...",
    "...": "..."
  },
  "model_limits": {"anthropic": {"claude-sonnet-4-5": {...}}},
  "vector_models": [...],
  "ai_endpoints": [...],
  "nl": {"rate_limit": 20},
  "api_keys_set": {"anthropic": true, "openai": false, "jev": false},
  "deployment_keys": true,
  "restart_required_note": "AI model settings apply to this org and take effect on the next query."
}
```

`ai_models` tem uma entrada por função: `table_description`, `column_description`, `relationship_inference`, `sql_generation`, `table_selection`, `mcp_chat` e `glossary_term_finding`. Cada entrada é um nome de modelo, ou um objeto com `vendor`, `model` e um `fallback` opcional. O id de modelo do exemplo é ilustrativo.

As chaves de API nunca são devolvidas. `api_keys_set` diz apenas se a organização armazenou uma chave para cada fornecedor e para o Jev. Uma chave fornecida pelo ambiente do deployment não é contada. `deployment_keys` é `true` em uma instalação de uma única organização, onde um fornecedor sem chave definida recorre à variável de ambiente do deployment. Em um servidor de várias organizações, é `false`. Veja [De onde vem uma chave de IA](secrets.md#where-an-ai-key-comes-from). As mudanças valem a partir da próxima requisição, sem reiniciar.

#### `PUT /admin/ai-models`

Atualiza as atribuições de modelo de IA da organização, o registro de modelos de vetor ou o limite de taxa de NL. Entra em vigor na próxima requisição.

Cada entrada de `vector_models` pode dizer como os embeddings são pedidos ao seu serviço:

| Campo | Significado | Padrão |
|---|---|---|
| `batch_texts` | O máximo de textos que uma requisição contém | `null`, o limite do próprio provedor |
| `batch_tokens` | O máximo de tokens que uma requisição contém | `null`, o limite do próprio provedor |
| `concurrent_requests` | Quantas requisições rodam ao mesmo tempo | `4` |
| `price_per_million_tokens` | Quanto o serviço cobra, em USD por milhão de tokens de entrada. O formulário de registro calcula com ele o preço da primeira execução de embeddings de uma tabela | `null`, sem preço e sem custo exibido |

Um valor de lote ou de requisição que não é um número inteiro maior que zero é recusado com um `400`, assim como um preço menor que zero ou um que não é um número.

#### `GET /admin/ai-models/vendors/{vendor}/models`

Retorna os nomes de modelo que um fornecedor serve no momento, para o seletor de modelos.

A lista é lida ao vivo da própria API de listagem de modelos do fornecedor, com a mesma chave que as chamadas da organização a esse fornecedor usam ([De onde vem uma chave de IA](secrets.md#where-an-ai-key-comes-from)). Um modelo lançado depois desta build pode ser escolhido no mesmo dia em que o fornecedor começa a servi-lo.

`{vendor}` também pode ser o id de um dos seus endpoints de IA habilitados. Seus modelos são então lidos do endereço do próprio endpoint, com a chave do endpoint.

| Status | Código | Quando |
|---|---|---|
| `400` | `ai_models.vendor_has_no_model_api` | O fornecedor não publica uma API de listagem de modelos e nenhum endpoint habilitado tem esse id. Digite o nome do modelo diretamente |
| `409` | `ai.key_required` | Não há chave a usar para o fornecedor |
| `409` | `ai.endpoint_key_unset` | A chave do endpoint resolve para nada |
| `409` | `ai.endpoint_key_from_server`, `ai.endpoint_address_from_server` | Em um servidor de várias organizações, a chave ou o endereço do endpoint vem do ambiente do servidor |
| `502` | `ai_models.vendor_list_failed` | O fornecedor rejeitou a listagem com um erro HTTP |
| `502` | `ai_models.vendor_unreachable` | Não foi possível alcançar o fornecedor |

---

### Motor de Federação {: #federation-engine }

#### `GET /admin/federation-engine`

Retorna a seleção atual de motor de federação, sua configuração de conexão e o registro completo de motores selecionáveis.

**Resposta:**

```json
{
  "current": "trino",
  "persisted": "trino",
  "registry": [
    {"key": "trino", "label": "Trino (embedded)", "fields": [...]},
    {"key": "duckdb", "label": "DuckDB", "fields": []}
  ],
  "note": "Changing the federation engine takes effect after the service is restarted."
}
```

A chave `current` é o motor em execução neste momento; `persisted` é o que está escrito no arquivo de configuração e será carregado na próxima reinicialização. Elas divergem quando a configuração foi alterada mas o serviço ainda não foi reiniciado.

#### `PUT /admin/federation-engine`

Persiste uma seleção de motor de federação.

**Corpo da requisição:**

```json
{"engine": "trino", "federation_engine_url": "http://trino-coordinator:8080"}
```

A seleção é gravada na configuração da plataforma e vale após o próximo reinício do serviço, porque o motor é escolhido uma vez na inicialização.

---

### Política de Domínio {: #domain-policy }

#### `POST /admin/domain-policy`

Altera a política de domínio da organização atuante (`use_domains` / `default_domain`).

A mudança não remove nada. Ela é recusada com `409` e o código `settings.domain_policy_catalog_exists` enquanto a organização atuante tiver um catálogo: uma tabela registrada, uma fonte ou um domínio que a implantação não semeou. Os `params` da recusa contam cada tipo (`tables`, `sources`, `domains`). Exclua primeiro esses objetos, cada um pela sua própria ação, e depois mude. Quando um arquivo de configuração declara parte desse catálogo, o código é `settings.domain_policy_catalog_in_config`: a próxima carga o restauraria, então a política é definida no arquivo de configuração.

**Corpo da requisição:**

```json
{
  "use_domains": true,
  "default_domain": "default"
}
```

`use_domains: null` limpa a sobreposição da organização e volta à configuração no nível da implantação. `use_domains: false` exige `default_domain` (o único nome de domínio em que todas as tabelas caem). A reconstrução do catálogo é síncrona; a resposta retorna quando os esquemas estão prontos.

---

### Observabilidade {: #observability }

#### `GET /admin/traces/recent`

Retorna até N spans concluídos recentes do buffer de spans em memória.

**Parâmetros de consulta:** `limit` (padrão 50, máximo 200)

**Resposta:** `{"traces": [...]}`

#### `GET /admin/dashboard/usage`

Os números de consultas por trás do [painel de administração](admin.md#admin-dashboard), para a sua organização. `period` é `24h`, `7d` ou `30d`. Precisa do direito `observability`, e responde `409` quando o log de consultas está desativado.

#### `POST /admin/query-engine/reload-catalog`

Recarrega a quente um catálogo nomeado no coordenador do motor de federação via sua API REST. Reconecta a conexão interna do Provisa e reexecuta o DDL do OTel.

**Parâmetros de consulta:** `catalog` (padrão `"otel"`)

**Resposta:**

```json
{"success": true, "errors": []}
```

#### `POST /admin/query-engine/restart`

Reinicia o container do motor de federação (apenas desenvolvimento de nó único).

**Parâmetros de consulta:** `container` (padrão a variável de ambiente `QUERY_ENGINE_CONTAINER`, depois `"trino"`)

---

### Descoberta {: #discovery }

#### `POST /admin/discover/relationships`

Executa a descoberta de relacionamentos enquanto você espera. A execução é armazenada como uma iniciada pelo diálogo de descoberta, e suas propostas são mantidas como candidatos.

**Corpo da requisição:**

```json
{
  "scope": "domain",
  "domain_id": "sales",
  "kinds": ["foreign_keys", "semantics"]
}
```

`scope` é um de `"table"`, `"domain"` ou `"cross-domain"`. Um escopo `"table"` compara as tabelas do domínio dessa tabela e exige `table_id` (inteiro). Um escopo `"domain"` exige `domain_id`. Um escopo `"cross-domain"` compara as tabelas de todos os domínios. Para comparar domínios ou tabelas escolhidos, inicie uma execução com `POST /admin/discover/runs`.

O chamador precisa da capacidade `create_relationship`.

| Status | Código | Quando |
|---|---|---|
| `400` | `discovery.table_id_required` | `scope` é `"table"` e falta `table_id` |
| `400` | `discovery.domain_id_required` | `scope` é `"domain"` e falta `domain_id` |
| `404` | `discovery.table_not_found` | `table_id` não nomeia nenhuma tabela registrada |
| `422` | — | O corpo tem um campo não citado aqui, ou `kinds` está vazio |

`kinds` nomeia pelo menos um entre `"foreign_keys"` e `"semantics"`. O tipo `semantics` consulta o modelo que a sua organização atribui à inferência de relacionamentos. Quando o fornecedor desse modelo não tem chave a usar, a requisição é recusada com `409` e o código `discovery.semantics_unavailable`.

**Resposta.** A execução, o número de candidatos encontrados, seus ids e um relatório de cada tipo executado:

```json
{"run": {...}, "candidates_found": 12, "stored_ids": [1, 2, 3], "foreign_keys": {...}, "semantics": {...}}
```

Uma execução que falha responde `502` com o código `discovery.run_failed`.

#### Mapeamentos de MDM {: #mdm-mappings }

Uma execução concluída também pode propor views que traduzem o crosswalk de um MDM externo para o do Provisa. [Resolução de entidades](entity-resolution.md) explica a revisão. Toda rota precisa de `create_relationship`.

| Método | Caminho | O que faz |
| --- | --- | --- |
| `GET` | `/admin/discover/runs/{run_id}/mdm-mappings` | As tabelas que parecem um crosswalk, cada uma com a view proposta, o que a view dá e a evidência. Responde `409` enquanto a execução está em andamento |
| `POST` | `/admin/discover/mdm-mappings/sql` | A view para as leituras que você escolheu, onde uma coluna pode ser lida de mais de uma forma |
| `POST` | `/admin/discover/mdm-mappings/preview` | O que o seu SQL editado dá. Corpo: `entity`, `sql` |
| `POST` | `/admin/discover/mdm-mappings` | Criar a view. Corpo: `name`, `domain_id`, `sql`. Também precisa de `create_view` |

#### `GET /admin/discover/candidates`

Lista candidatos de relacionamento pendentes.

#### `POST /admin/discover/candidates/{candidate_id}/accept`

Aceita um candidato e o registra como relacionamento.

**Corpo da requisição (opcional):** `{"name": "custom-relationship-name"}`

#### `POST /admin/discover/candidates/{candidate_id}/reject`

Rejeita um candidato.

**Corpo da requisição:** `{"reason": "Not a real join"}`

#### `GET /admin/discover/candidates/rejected/count`

Retorna a contagem de candidatos rejeitados.

#### `DELETE /admin/discover/candidates/rejected`

Exclui todos os candidatos rejeitados.

---

### Crawl de Fonte {: #source-crawl }

#### `POST /admin/sources/crawl`

Percorre uma fonte de dados para introspectar seu esquema e registrar tabelas.

---

### Busca de Tabela na Fonte {: #source-table-search }

#### `GET /admin/sources/{source_id}/tables/search`

Busca tabelas disponíveis (ainda não registradas) em uma fonte por nome.

---

### Perfil de Tabela {: #table-profiling }

#### `POST /admin/tables/{table_id}/profile`

Roda um perfil de colunas numa tabela registrada: cardinalidade, mín/máx e taxas de nulos.

---

### Descrições de Fonte {: #source-descriptions }

#### `POST /admin/source-meta/db-description`

Gera descrições assistidas por LLM para as tabelas e colunas de uma fonte.

---

### Armazenamento de Objetos {: #object-storage }

#### `GET /admin/org-storage`

Informa o consumo de armazenamento da organização atuante frente à sua cota de plataforma, e se a organização registrou o próprio armazenamento.

Quando a organização registrou seu próprio DSN, as materializações dela vão para lá e deixam de contar contra a cota. O DSN em si nunca é devolvido.

#### `GET /admin/platform/orgs/{org_id}/storage`

O mesmo relatório para uma organização indicada. Exige um administrador de plataforma.

#### `PUT /admin/platform/orgs/{org_id}/storage`

Registra (ou limpa) o armazenamento de materialização próprio de uma organização indicada. Exige um administrador de plataforma; uma organização que não existe resulta em 404.

**Corpo da requisição:**

```json
{"storage_url": "s3://my-bucket/provisa?region=us-east-1&access_key=..."}
```

O DSN é verificado contra o motor de federação antes de ser aceito, então um DSN inutilizável falha no registro e não horas depois numa atualização. O valor fica criptografado em repouso e nunca é devolvido pelo GET.

Envie `storage_url: null` para limpar o armazenamento próprio da organização e devolver suas materializações ao armazenamento da plataforma (e à cota). O runtime da organização é reconstruído na mesma chamada, então o novo armazenamento passa a valer imediatamente.

---

### Criptografia da Organização {: #org-encryption }

#### `GET /admin/org-encryption`

Retorna o estado atual da chave da organização: impressão digital, id e procedência. Nunca retorna material de chave.

Quando a organização não definiu chave alguma, retorna `{"configured": false}`. Toda organização começa nesse estado e herda a chave da implantação.

#### `PUT /admin/org-encryption`

Define ou rotaciona a chave de criptografia em repouso da organização.

**Corpo da requisição:**

```json
{"key_b64": "<32 raw bytes, base64-encoded>"}
```

Omita `key_b64` para o Provisa gerar uma chave. É a opção mais segura, porque a chave nunca aparece numa área de transferência nem num log de requisições. Informar `key_b64` traz a sua própria chave.

A rotação adiciona uma nova entrada ativa ao chaveiro e mantém a antiga, de modo que dados escritos sob a chave anterior seguem legíveis. Rotação não é recriptografia. Não há endpoint de exclusão: aposentar a última chave tornaria ilegível todo payload envolvido por ela.

O chaveiro vivo é revinculado na mesma chamada, então a próxima escrita criptografada já usa a nova chave.

---

### Importação Hasura / DDN {: #hasura-ddn-import }

#### `POST /admin/import/hasura/preview`

Converte um arquivo de projeto Hasura v2 ou DDN em configuração proposta do Provisa sem gravar nada.

**Corpo da requisição:**

```json
{
  "filename": "my-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` é `"auto"` (detectado pela estrutura do arquivo), `"hasura_v2"` ou `"ddn"`.

**Resposta:**

```json
{
  "config_yaml": "...",
  "warnings": ["..."],
  "summary": {
    "sources": 1, "domains": 2, "tables": 40,
    "columns": 180, "roles": 3, "relationships": 15, "rls_rules": 6
  }
}
```

Nada é persistido. O preview não é armazenado em cache no servidor; o `apply` toma o YAML que você fornece, então o que é aplicado é exatamente o que foi revisado (e opcionalmente editado).

#### `POST /admin/import/hasura/apply`

Carrega na organização atuante uma configuração previamente pré-visualizada.

**Corpo da requisição:**

```json
{"config_yaml": "<yaml string>"}
```

Uma importação é um seed explícito e único do model store da organização atuante, a mesma aplicação de `PUT /admin/config`: ela adiciona e atualiza pelo model store o que a configuração importada declara, com proteções e versões, e não remove nada que não mencione. Não existe campo `replace`. Os catálogos do motor das fontes que ela declara, os pools da organização e seus esquemas são reconstruídos antes que a resposta volte.

**Resposta.** `{"summary": {...}, "text_proposals": [...]}`. `summary` contém as contagens do que a configuração importada declara. `text_proposals` é descrito em [Propostas de texto de uma aplicação](#text-proposals-of-an-apply); a página de importação as lista depois de uma aplicação.

---

### Intercâmbio com o Apache Ossie {: #apache-ossie-interchange }

#### `GET /admin/ossie`

Exporta o modelo governado da organização como um documento YAML do Apache Ossie (incubating).

O documento é montado a partir do estado ao vivo a cada requisição e nunca vai para cache, então não pode ficar desatualizado. Tabelas viram objetos `dataset`, colunas viram objetos `field`, e relacionamentos são mapeados para objetos `relationship` do Ossie.

Retorna `text/yaml` com `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

#### `GET /admin/dbt/sources`

Baixa o catálogo governado como um `sources.yml` do dbt, como ele é servido a uma função.

**Parâmetro de consulta:** `role` — uma função que o chamador tem, ou qualquer função para o detentor de `access_config`.

Retorna `text/yaml` com `Content-Disposition: attachment; filename=provisa.sources.yml`. Uma função desconhecida é um `404` com o código `dbt_sources.unknown_role`. Veja [integrações](integrations.md#dbt-sources-file) para o que o arquivo contém.

#### `POST /admin/ossie/import`

Analisa um documento YAML ou JSON do Ossie e retorna registros propostos de tabela e relacionamento.

**Corpo da requisição:** YAML ou JSON bruto do Ossie. O formato é detectado automaticamente.

**Resposta:**

```json
{
  "proposals": {
    "tables": [...],
    "relationships": [...]
  }
}
```

Nada é registrado. Use a tela de revisão da interface de administração para aceitar ou reduzir as propostas antes que qualquer mutação dispare.

---

### Actions (Funções e Webhooks) {: #actions-functions-and-webhooks }

Todos os endpoints estão sob o prefixo `/admin/actions`.

Toda chamada, venha de GraphQL, SQL, Cypher, Bolt, Arrow Flight, MCP `run_sql` ou Provisa gRPC, passa por um único executor governado. Ele impõe a atribuição de commands (`visible_to`), o direito `write` para uma mutation e a governança, sempre do mesmo jeito. Veja [docs/integrations.md](integrations.md#invoking-commands-across-protocols) para a sintaxe de chamada de cada protocolo.

#### `GET /admin/actions`

Retorna todas as funções de BD e webhooks rastreados.

**Resposta:**

```json
{
  "functions": [
    {
      "name": "random_grpc_set",
      "implKind": "grpc",
      "binding": {"target": "localhost:50071", "method": "/provisa.demo.RandomData/GetRandomSet"},
      "returns": "",
      "returnSchema": {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}, "region": {"type": "string"}}}
      },
      "arguments": [],
      "visibleTo": ["admin"],
      "domainId": "pet-store",
      "description": "Demo gRPC command returning random rows",
      "kind": "query"
    }
  ],
  "webhooks": [
    {
      "name": "add-pet",
      "url": "https://petstore.example.com/pets",
      "method": "POST",
      "kind": "mutation",
      "approved": true
    }
  ]
}
```

Cada objeto de webhook carrega um booleano `approved`. Um webhook é aprovado assim que um steward executa sua requisição de criação; webhooks declarados em config são auto-aprovados. Um webhook não aprovado é registrado mas não exposto em nenhuma superfície.

#### `POST /admin/actions/functions`

Registra uma função rastreada (comando).

**Campos-chave:**

| Campo | Obrigatório | Descrição |
| --- | --- | --- |
| `name` | Sim | Nome de comando único |
| `kind` | Sim | `"query"` → campo Query GraphQL; `"mutation"` → campo Mutation |
| `implKind` | Não | Como o comando executa — ver tabela abaixo (padrão `source_procedure`) |
| `binding` | Não | Detalhes de conexão específicos de `implKind` (objeto JSON) |
| `returnSchema` | Não | JSON Schema `{type:"array", items:{type:"object", properties:{...}}}` — torna o comando set-returning em toda superfície |
| `arguments` | Não | Definições de argumento `[{name, type}]`; a ordem posicional importa para chamadores SQL e Bolt |
| `visibleTo` | Não | IDs de função às quais o comando está atribuído (vazio: todas as funções). Uma `mutation` exige também o direito `write` |
| `domainId` | Não | Domínio para posicionamento GraphQL e controle de acesso |

**Valores de `implKind`:**

| `implKind` | O que executa | Campos de `binding` |
| --- | --- | --- |
| `source_procedure` | Stored procedure em uma fonte registrada (padrão) | `sourceId`, `schemaName`, `functionName` |
| `script` | Script do lado do servidor (código de host) | `script` |
| `http` | Chamada HTTP de saída | `url`, `method` |
| `grpc` | Chamada gRPC de saída a um servidor externo | `target`, `method` |
| `python` | Callable Python hospedado pelo Provisa (código de host) | `callable` (p. ex. `"demo.py_functions:random_dataset"`) |

`script` e `python` são código de host. Enquanto a configuração de implantação `commands.allow_host_code` estiver desligada, como está por padrão, registrar, atualizar ou chamar um deles é recusado com HTTP 403 e o código `functions.host_code_refused` (veja [Código de host](commands.md#host-code)).

O comando de demonstração `random_grpc_set` (`implKind: grpc`) mostra na prática um comando set-returning com `returnSchema`; ele está em `config/provisa-install.yaml`.

#### `PUT /admin/actions/functions/{name}`

Atualiza uma função rastreada pelo nome.

#### `DELETE /admin/actions/functions/{name}`

Exclui uma função rastreada pelo nome.

#### `POST /admin/actions/webhooks`

Registra um webhook rastreado. Registrar ou atualizar um webhook coloca na fila um pedido de aprovação para o steward, e o webhook só fica ativo em todas as superfícies depois que um steward o aprova. Webhooks declarados na configuração são aprovados automaticamente. **Campos do corpo da requisição:** `name`, `url`, `method`, `timeoutMs`, `returns`, `inlineReturnType`, `arguments`, `visibleTo`, `domainId`, `description`, `kind`.

#### `PUT /admin/actions/webhooks/{name}`

Atualiza um webhook rastreado pelo nome. Qualquer edição redefine a aprovação para pendente até ser reaprovada.

#### `DELETE /admin/actions/webhooks/{name}`

Exclui um webhook rastreado pelo nome.

#### `POST /admin/actions/test`

Testa uma action (função ou webhook) pelo nome.

---

### Agentes {: #agents }

Os [agentes](define-an-agent.md) têm dois conjuntos de rotas. O primeiro é para qualquer pessoa com direito ao agente:

| Método | Caminho | O que faz |
|---|---|---|
| `GET` | `/admin/agents` | Os agentes que você pode usar |
| `GET` | `/admin/agents/{name}` | Um deles |
| `GET` | `/admin/agents/{name}/contract` | O que uma chamada recebe e os resultados que ela retorna |
| `GET` | `/admin/agents/{name}/page` | O layout da página, e cada configuração com o seu valor |
| `PUT` | `/admin/agents/{name}/settings` | Salvar as suas próprias configurações. Uma omitida volta ao seu padrão |
| `POST` | `/admin/agents/{name}/widgets/{at}/rows` | As linhas do bloco nesse lugar da página, para os valores de página que você envia |

O segundo precisa de `agent_rw` no domínio do agente:

| Método | Caminho | O que faz |
|---|---|---|
| `GET` | `/admin/agent-definitions` | As definições completas nos seus domínios |
| `GET` | `/admin/agent-definitions/{name}` | Uma definição |
| `PUT` | `/admin/agent-definitions/{name}` | Criar ou substituir um agente |
| `DELETE` | `/admin/agent-definitions/{name}` | Excluí-lo. Recusado enquanto outro agente o usa |
| `POST` | `/admin/agent-definitions/{name}/page` | A página que uma definição desenharia, sem salvá-la |
| `POST` | `/admin/agent-definitions/{name}/pin` | Acrescentar à página uma resposta da conversa |
| `POST` | `/admin/agent-definitions/{name}/plan` | Os passos de uma conversa como plano fixo, para ler e salvar |
| `GET` | `/admin/agent-widgets` | Os blocos que uma página pode conter, com os seus parâmetros |
| `GET` | `/admin/agent-models` | Os provedores que um passo pode nomear. Acrescente `/{provider}` para ver os modelos dele |

Para conversar com um agente por HTTP, veja [o formato das requisições e dos eventos](embedded-agents.md#the-request-and-event-format).

### Funções {: #roles }

Todos os endpoints estão sob o prefixo `/admin/roles`.

| Método | Caminho | Descrição |
| --- | --- | --- |
| `GET` | `/admin/roles/` | Lista todas as funções |
| `POST` | `/admin/roles/` | Cria uma função |
| `PUT` | `/admin/roles/{role_id}` | Atualiza uma função |
| `DELETE` | `/admin/roles/{role_id}` | Exclui uma função |

---

### Usuários {: #users }

Todos os endpoints estão sob o prefixo `/admin/users`.

| Método | Caminho | Descrição |
| --- | --- | --- |
| `POST` | `/admin/users/` | Cria um usuário local |
| `GET` | `/admin/users/` | Lista usuários locais |
| `GET` | `/admin/users/{user_id}` | Obtém um usuário |
| `PUT` | `/admin/users/{user_id}` | Atualiza um usuário |
| `PATCH` | `/admin/users/{user_id}/password` | Altera a senha |
| `DELETE` | `/admin/users/{user_id}` | Exclui um usuário |
| `GET` | `/admin/users/{user_id}/assignments` | Lista atribuições de função |
| `POST` | `/admin/users/{user_id}/assignments` | Adiciona uma atribuição de função |
| `DELETE` | `/admin/users/{user_id}/assignments/{assignment_id}` | Remove uma atribuição de função |

Qualquer pessoa pode mudar a própria senha. Fora isso, criar, alterar ou excluir uma conta pede `user_management` em `prod`, seja qual for o ambiente que atende a requisição. As atribuições de função pertencem a um ambiente, então pedem o direito nele.

Em uma implantação com várias organizações, um administrador vê apenas as contas dos membros da própria organização. Qualquer outra conta responde `404`. Uma conta que também pertence a outra organização, ou que tem um direito de plataforma que o administrador não tem, só pode ser alterada por essa pessoa ou por um administrador da plataforma. Tentar responde `403` com o código `users.account_beyond_org`. O administrador ainda pode remover essa pessoa da sua organização.

---

### Organizações {: #organizations }

Todos os endpoints estão sob `/admin/orgs`.

| Método | Caminho | Descrição |
| --- | --- | --- |
| `GET` | `/admin/orgs/` | Lista organizações |
| `POST` | `/admin/orgs/` | Cria uma organização |
| `PUT` | `/admin/orgs/{org_id}` | Atualiza uma organização |
| `DELETE` | `/admin/orgs/{org_id}` | Exclui uma organização |
| `GET` | `/admin/orgs/{org_id}/members` | Lista membros |
| `POST` | `/admin/orgs/{org_id}/members` | Adiciona um membro |
| `DELETE` | `/admin/orgs/{org_id}/members/{user_id}` | Remove um membro |

A participação e os convites pedem `user_management` no `prod` da organização. Onde uma implantação tem várias organizações, o administrador de uma organização só pode nomear pessoas que já são membros, e qualquer outra responde `403` com o código `orgs.member_by_invitation`. Pessoas novas entram por [convite](#invites). Um administrador da plataforma pode adicionar qualquer pessoa.

---

### Convites {: #invites }

Todos os endpoints estão sob `/admin/invites`.

| Método | Caminho | Descrição |
| --- | --- | --- |
| `POST` | `/admin/invites/` | Cria um convite |
| `GET` | `/admin/invites/` | Lista convites pendentes |
| `DELETE` | `/admin/invites/{token}` | Revoga um convite |

---

### GraphQL de Administração {: #admin-graphql }

#### `POST /admin/graphql`

Endpoint GraphQL Strawberry para todas as operações de administração: CRUD de fontes e tabelas, gerenciamento de relacionamentos, configuração de domínio, regras RLS, controle de cache, convenções de nomenclatura, gerenciamento de tarefas programadas, e compilação de consultas.

Para a referência completa do esquema (todo campo Query, campo Mutation e tipo de entrada/saída) veja a [Referência da API GraphQL de administração](admin-graphql.md).

**Mutações-chave:**

```graphql
# Cache
mutation { update_source_cache(source_id: "sales-pg", enabled: true, ttl: 600) { success } }
mutation { update_table_cache(table_id: 1, ttl: 60) { success } }

# Naming conventions
mutation { update_source_naming(source_id: "legacy-db", convention: "camelCase") { success } }
mutation { update_table_naming(table_id: 1, convention: "PascalCase") { success } }

# Scheduled tasks
mutation { toggle_scheduled_task(name: "daily-report", enabled: false) { success } }

# Compile a query (returns enforcement metadata and routed SQL)
mutation {
  compile_query(input: {role: "admin", query: "{ orders { id } }"}) {
    sql semantic_sql trino_sql direct_sql route route_reason sources root_field
    enforcement { rls_filters_applied columns_excluded masking_applied }
  }
}
```

---

### Setup

#### `GET /setup/status`

Retorna o status de configuração de primeira execução. Sempre não autenticado.

#### `POST /setup/`

Completa a configuração de primeira execução.

---

## Health Check

#### `GET /health` ou `HEAD /health` {: #get-health-or-head-health }

Retorna `{"status": "ok"}`. Sempre não autenticado.

---

## Respostas de Erro {: #error-responses }

| Status | Significado |
| --- | --- |
| 400 | Consulta inválida, erro de validação, ou erro de parse SQL |
| 401 | Token de autenticação ausente ou inválido |
| 403 | Capacidades insuficientes; violação de governança |
| 404 | Função, recurso, ou arquivo de configuração não encontrado |
| 422 | Cabeçalho obrigatório ausente (ex.: `X-Provisa-Role`) |
| 503 | Banco de dados ou fonte não conectado; dependência indisponível |
| 504 | Requisição expirou |

Violações de governança em `POST /data/sql` retornam HTTP 403 com um corpo estruturado:

```json
{
  "detail": {
    "violations": [
      {"code": "V000", "message": "Table 'orders' is not accessible for role 'analyst'"}
    ]
  }
}
```

Todos os outros erros usam: `{"detail": "<message>"}`.

---

## Endpoint Arrow Flight {: #arrow-flight-endpoint }

Porta `8815`. Transporte colunar Arrow nativo sobre gRPC.

Consultas e descoberta de catálogo estão ambas disponíveis na mesma conexão. O pipeline de governança completo (RLS, mascaramento, amostragem) é aplicado a cada consulta.

A descoberta de catálogo (`list_flights`, `get_flight_info`, `get_schema` e um ticket sem `query`) lista o que está concedido à função do chamador. Com a autenticação ativada, as três chamadas sem ticket tomam a credencial do cabeçalho de chamada `authorization: Bearer` e a função de `x-provisa-role`, e são recusadas sem credencial; veja [Integrações](integrations.md#arrow-flight-clients). Um ticket carrega a própria credencial, em um campo `token`.

**Formato de ticket** (JSON):

```json
{"query": "{ customers { name email } }", "role": "analyst", "variables": {}}
```

`variables` contém as variáveis de uma consulta GraphQL, ou os parâmetros de uma consulta Cypher, identificados pelo nome sem o `$`. Para Cypher, veja [Exportar resultados Cypher grandes com Arrow Flight](cypher-over-flight.md#a-raw-flight-ticket).

**Uso (Python):**

```python
import pyarrow.flight as flight

client = flight.FlightClient("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "{ orders { id amount } }", "role": "admin"}')
# Stream batch-by-batch
for batch in client.do_get(ticket):
    process(batch.data)
# Or read all at once
table = client.do_get(ticket).read_all()
```

A maioria das respostas é transmitida em streaming: o Provisa envia cada record batch à medida que o lê. Algumas são lidas por inteiro antes do envio do primeiro lote, entre elas uma resposta do cache de respostas, o resultado de um comando, um `SELECT` SPARQL, uma consulta GraphQL respondida diretamente por uma única origem e uma leitura de uma origem cujo driver não consegue fazer streaming.

Quando o Trino é o motor, os resultados de suas consultas chegam ao Provisa pelo proxy Zaychik Flight SQL (`ZAYCHIK_HOST` e `ZAYCHIK_PORT`, 8480 por padrão). Não há outro caminho. Se o proxy não puder ser alcançado, o Provisa tenta novamente por até `PROVISA_RETRY_BUDGET_SECS` (30 segundos por padrão), e então a requisição falha com o erro de conexão.

**Avisos.** O que uma resposta diz sobre si mesma viaja no fluxo como `app_metadata` de um lote sem linhas: `{"provisa_warnings": [{"code", "params", "message"}]}`. Avisos conhecidos antes de as linhas serem lidas chegam em um lote sem linhas antes delas. Um aviso conhecido só depois de as linhas serem lidas chega em um segundo lote sem linhas, o último do fluxo: `statement.rows_cut` diz que a resposta foi cortada em um limite de linhas e que mais linhas correspondem. Leia `app_metadata` em todo lote, inclusive o último.

---

## Endpoint Protobuf gRPC {: #protobuf-grpc-endpoint }

Porta `50051` (sobreponha com a variável de ambiente `GRPC_PORT` ou a configuração `server.grpc_port`).

Passe a função na chave de metadados gRPC `x-provisa-role`. Se ausente, o servidor aborta com `UNAUTHENTICATED`.

Baixe o proto específico da função em `GET /data/proto/{role_id}`. Apenas tabelas e colunas visíveis a essa função aparecem.

```proto
service ProvisaService {
  rpc QueryOrders (QueryOrdersRequest) returns (stream Orders);
  rpc InsertOrders (InsertOrdersRequest) returns (InsertOrdersResponse);
}
```

Cada tabela na raiz do esquema da função produz uma RPC de streaming `Query{TypeName}`. São as tabelas que o tipo `Query` do GraphQL da função lista. Uma tabela que a função só alcança através de um relacionamento não tem RPC própria, assim como não tem campo raiz no GraphQL. As RPCs `Insert{TypeName}` existem por simetria de esquema, mas abortam com `UNIMPLEMENTED`.

**Parâmetros.** Uma tabela com parâmetros (uma tabela registrada sobre uma API, ou uma tabela de consulta) tem uma mensagem `{TypeName}Params`, um campo opcional por parâmetro, nomeado sem o prefixo `_nf_`, e `Query{TypeName}Request` a carrega como `params`. Cada valor definido ali chega à origem como o parâmetro, vinculado na instrução; um nome que não é parâmetro da tabela é recusado com `INVALID_ARGUMENT`, e uma leitura sem um parâmetro obrigatório é recusada nomeando-o. O proxy HTTP do gRPC aceita os mesmos valores no objeto `params` do corpo (HTTP 400, código `data.invalid_parameter`, para um nome desconhecido ou um valor de tipo JSON errado).

**Condições, ordenação e argumentos de campo.** `Query{TypeName}Request` aceita `filter` para igualdade em colunas e `where` para uma condição inteira: um `google.protobuf.Struct` com a forma do argumento `where` do GraphQL, com os nomes de campo da mensagem. `order_by` é uma lista de `{field, direction}`; `field` pode ser um caminho com pontos através de um relacionamento para um. `field_args` é um `Struct` com os argumentos dos campos lidos, por caminho com pontos, com `""` para a própria tabela. As requisições de agregação e de agrupamento também aceitam `where` e `field_args`, e o proxy HTTP do gRPC aceita todos em seu corpo JSON.

Um método que não faz parte do serviço da função do chamador responde `UNIMPLEMENTED`.

`grpc_reflection.v1alpha` está habilitado para descoberta de serviços sem um proto pré-compilado. A reflexão descreve a cada chamador o serviço da função com que ele atua: o mesmo `.proto` que essa função baixa de `GET /data/proto/{role_id}`. Ela lista pelo nome o serviço Provisa e o serviço de reflexão, e descreve o arquivo do serviço Provisa.

Uma chamada de reflexão é identificada como qualquer outra chamada gRPC. Com a autenticação ativada, a função vem da credencial do chamador. Com a autenticação desativada, informe a função em `x-provisa-role`; em uma implantação que atende mais de uma organização, informe também a organização em `x-provisa-org`. Uma chamada sem eles é recusada com `UNAUTHENTICATED`. Com a autenticação desativada, a reflexão permanece desabilitada a menos que `server.grpc_allow_unsecured_reflection` esteja definido.

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
grpcurl -plaintext -H 'x-provisa-role: analyst' \
  -d '{}' localhost:50051 provisa.v1.ProvisaService/QueryOrders
```

O servidor gRPC inicia quando o modelo carregado na inicialização define um serviço gRPC. Depois disso, cada chamada é atendida a partir do modelo que seu worker mantém. Uma tabela registrada ou alterada enquanto o servidor está em execução é atendida e descrita [dentro do intervalo de propagação](environments.md#changing-the-model-of-a-running-server).

#### RPCs de Agregação e Agrupamento {: #aggregate-and-group-by-rpcs }

Quando uma tabela tem `enable_aggregates` definido, o proto gerado inclui dois RPCs adicionais além de `Query{TypeName}`:

- **`Query{TypeName}Aggregate`** — retorna escalares de agregação para a tabela (`count`; `sum`, `avg`, `stddev`, `variance` por coluna numérica; `min`, `max` por coluna comparável)
- **`Query{TypeName}GroupBy`** — retorna uma linha por chave de grupo com subcampos de agregação e, opcionalmente, escalares da tabela base e linhas de dimensão unida em um campo `nodes`

Ambos passam pelo mesmo pipeline de agregação do compilador que os campos raiz `{field}_aggregate` e `{field}_group_by` do GraphQL, então não há uma implementação de agregação separada.

**Campo `funcs`.** A mensagem de requisição aceita um campo `funcs` de string repetida. Os valores válidos são `count`, `sum`, `avg`, `stddev`, `variance`, `min`, e `max`. Quando `funcs` é omitido, toda função que o esquema expõe para essa tabela é solicitada. Quando definido, apenas as funções nomeadas aparecem. Se nenhuma das funções nomeadas se aplicar aos tipos de coluna da tabela, a consulta recorre a `count`.

**Campos `include_nodes` e `include`.** Requisições `Query{TypeName}GroupBy` podem definir `include_nodes: true` para incluir colunas escalares da tabela base no campo `nodes` de cada linha. O campo `include` de string repetida nomeia campos de relacionamento muitos-para-um cujas colunas escalares também são aninhadas dentro de `nodes`. Isso corresponde ao comportamento `?includeNodes=` / `?include=` do JSON:API.

---

## Driver JDBC {: #jdbc-driver }

O driver JDBC do Provisa (`provisa-jdbc-<release>.jar`) expõe o catálogo semântico para ferramentas de BI (Tableau, PowerBI, DBeaver).

**URL de conexão:** `jdbc:provisa://host:port`

Domínios mapeiam para esquemas JDBC. Tabelas usam seus aliases registrados. Colunas usam aliases e expõem descrições como `REMARKS`. Métodos de metadados padrão (`getPrimaryKeys`, `getImportedKeys`, `getExportedKeys`) expõem relacionamentos semânticos como metadados PK/FK.

**Suporte SQL:** `SELECT * FROM <alias> [WHERE col = 'value']`.

O driver solicita redirecionamento Arrow IPC por padrão. Resultados fazem streaming batch-by-batch via `ArrowStreamReader`, limitados a um record batch em memória.

---

## Formato do Argumento `orderBy` {: #orderby-argument-format }

O argumento `order_by` usa objetos `{column: direction}` com um enum de direção de 6 valores:

```json
{
  "query": "{ orders(order_by: [{created_at: desc_nulls_last}]) { id created_at } }",
  "role": "admin"
}
```

Direções suportadas: `asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`.

---

## Subscriptions

Subscriptions SSE estão disponíveis em `GET /data/subscribe/{table}`. A entrega de notificações usa um provedor plugável selecionado por tipo de fonte: fontes PostgreSQL usam `LISTEN/NOTIFY`, fontes MongoDB usam Change Streams, e fontes Kafka usam grupos de consumidores. Filtragem RLS e validação de esquema se aplicam independentemente do provedor. Fontes WebSocket e RSS também são suportadas via o mesmo endpoint.

---

## Glossário de Negócios {: #business-glossary }

O glossário de negócios mapeia os nomes físicos dos campos, como aparecem nos bancos de origem, para um vocabulário humano compartilhado. Toda coluna registrada no modelo recebe um termo automaticamente, então ninguém precisa digitar nada para preencher o glossário. Os curadores acrescentam definições, relacionamentos e especialistas sobre o que o sistema deriva.

### Como os Termos São Derivados {: #how-terms-are-derived }

Quando o Provisa registra ou atualiza as colunas de uma tabela, `normalize_term` (`provisa/core/glossary.py`) roda em cada nome de coluna e produz uma frase canônica.

A normalização aplica cinco regras em sequência:

1. Divide em limites de camelCase e caracteres separadores (`_`, `-`, `.`, `/`, espaço em branco).
2. Converte o resultado para minúsculas.
3. Expande uma tabela de abreviações fixa (ex.: `cust` → `customer`, `amt` → `amount`, `dt` → `date`, `id` → `identifier`, `key` → `identifier`, `guid` → `identifier`).
4. Remove um **token proxy** final (`identifier`, `code`, `index`, ou `reference`). Uma coluna nomeada por sua chave ou código está apontando para o conceito subjacente através de um valor substituto, então o termo deve ser o próprio conceito. O último token restante nunca é removido.
5. Qualifica uma **frase genérica demais** com o conceito da tabela. Quando a frase normalizada completa é uma palavra de atributo simples (`name`, `identifier`, `date`, `location`, `message`, `first name`, `last name`, e similares), o termo se torna `<table concept> <phrase>`: `employees.first_name` → `employee first name`, `orders.id` → `order identifier`. Um único termo `name` compartilhado entre tabelas não relacionadas mesclaria significados distintos; a qualificação conecta cada coluna ao seu conceito envolvente em vez disso. O conceito da tabela é o nome de negócio da tabela, normalizado com um substantivo núcleo no singular (`order_lines` → `order line`).

Pseudocolunas de filtro nativo (prefixadas com `_nf_`, ou qualquer coluna que carregue `native_filter_type`) são mecanismo de parâmetro de consulta e não derivam termos.

Como `id`, `key`, `pk`, e `sk` todos se expandem para `identifier` antes da verificação de proxy, três nomes de coluna fisicamente diferentes recaem exatamente no mesmo termo:

| Nome físico | Após normalização |
| --- | --- |
| `cust_id` | `customer` |
| `customerId` | `customer` |
| `CUSTOMER_KEY` | `customer` |
| `txn_amt` | `transaction amount` |

Os três primeiros se reduzem a um único termo. `transaction amount` mantém os dois tokens porque `amount` não é um substituto. Uma coluna `id` sozinha, sem tokens antes, não pode ser cortada, então é normalizada para `identifier` e o termo não fica vazio.

Colunas de chave não recebem um termo normalizado. Cada coluna de uma chave primária coloca sua referência no termo Classe da sua tabela, e cada coluna de uma chave estrangeira declarada coloca sua referência na Classe da tabela de destino, seja qual for o nome dela. Uma tabela com chave sem Classe propõe uma em rascunho, nomeada pelo seu conceito. Veja [Ontologia](ontology.md#classes-properties-and-concepts) para os papéis e como as chaves são colocadas.

### Ciclo de Vida {: #lifecycle }

Os termos são **derivados da participação na camada semântica**. O repositório de tabelas é o único caminho de escrita: ele concilia as colunas de uma tabela a cada salvamento e resolve os termos que uma exclusão deixa sem referências.

**Quando uma coluna é adicionada:** o Provisa procura seu termo pelo nome. Se o termo existe, a coluna ganha uma referência a ele, e um termo obsoleto por ter perdido sua última coluna é reativado. Se ainda não existe nenhum termo, um é criado em rascunho.

**Quando uma coluna sai** (uma mudança de esquema ou a remoção de uma tabela), sua referência é excluída e o termo é **resolvido**. Um termo não curado sem referências restantes é removido com suas arestas. Um termo curado (com uma definição, uma aresta, um especialista, uma tag ou uma retirada) é marcado como obsoleto e mantido, assim como qualquer termo cuja remoção deixaria um Conceito sem caminho até os dados.

Cada termo tem um status: `draft`, `live`, `deprecated` ou `retired`. A lista, o detalhe e a visão meta o trazem. Um curador só o muda pelas ações de status abaixo; um `PATCH` que define um status é recusado. Veja [Ontologia](ontology.md#status) para o significado de cada status.

### Endpoints de Curadoria {: #curation-endpoints }

Todos os endpoints ficam em `/admin/glossary` e precisam de uma organização configurada. A leitura exige o direito `glossary_read`, e toda mudança exige `glossary_rw`, dentro dos domínios que o chamador pode alcançar. Toda mudança dispara uma publicação de metadados.

| Método | Caminho | Descrição |
| --- | --- | --- |
| `GET` | `/admin/glossary/terms` | Lista termos, cada um com seu `status`, seu `grounding`, `agent_visible` e sua contagem de `findings`. Parâmetros de consulta: `q` (busca por nome/definição), `include_deprecated` (padrão `true`) |
| `GET` | `/admin/glossary/terms/{term_id}` | Obtém o detalhe do termo: definição, status, ancoragem, referências físicas, arestas tipadas, especialistas, tags e, para um termo `grounded_pending`, os rascunhos cuja aprovação o ancora (`pending_on`). `table_relationships` lista os relacionamentos de que as suas tabelas participam, cada um com o seu nome, as suas duas pontas e a tabela ou junção de que vem, para as tabelas que quem chama pode ler |
| `POST` | `/admin/glossary/terms` | Cria um Conceito, um termo sem colunas nem tabelas |
| `PATCH` | `/admin/glossary/terms/{term_id}` | Renomeia, define a definição, define os domínios de um Conceito, ou alterna a exclusão de exportação |
| `DELETE` | `/admin/glossary/terms/{term_id}` | Exclui um termo que não tem colunas |
| `POST` | `/admin/glossary/refs/move` | Move a referência de uma coluna para outro termo |
| `GET` | `/admin/glossary/terms/{term_id}/tables` | Lista as tabelas em que uma Classe está ancorada |
| `POST` | `/admin/glossary/terms/{term_id}/tables` | Ancora uma tabela no termo, que passa a ser a Classe da tabela |
| `DELETE` | `/admin/glossary/terms/{term_id}/tables/{table_id}` | Desancora uma tabela; suas chaves voltam para sua Classe proposta |
| `POST` | `/admin/glossary/terms/{term_id}/approve` | Aprova um termo em rascunho; ele precisa de uma definição |
| `GET` | `/admin/glossary/approvable` | Os rascunhos definidos e ancorados que você pode aprovar juntos |
| `POST` | `/admin/glossary/approve` | Aprova vários desses rascunhos juntos: `{"term_ids": [...]}`. Um que não seja um rascunho assim recusa o lote inteiro |
| `GET` | `/admin/glossary/terms/{term_id}/impact` | O que `action` (`approve`, `retire` com `successor`, ou `bind` com `table_id` e `column_name` opcional) mudaria, sem mudar nada |
| `GET` | `/admin/glossary/stewardship` | Os termos que a IA pode ver, os termos `grounded_pending` que aguardam cada um uma única aprovação, e os termos aprovados que não alcançam nenhum dado |
| `POST` | `/admin/glossary/terms/{term_id}/deprecate` | Marca como obsoleto um termo aprovado |
| `POST` | `/admin/glossary/terms/{term_id}/retire` | Retira um termo, movendo suas colunas ou tabelas para um sucessor |
| `POST` | `/admin/glossary/terms/{term_id}/restore` | Desfaz uma retirada ou a obsolescência marcada por um curador |
| `GET` | `/admin/glossary/terms/{term_id}/applied-history` | As colunas e tabelas de um termo retirado no commit anterior à sua retirada |
| `GET` | `/admin/glossary/findings` | Cada termo com constatações, e suas constatações |
| `POST` | `/admin/glossary/terms/{term_id}/edges` | Adiciona uma aresta de relacionamento tipada entre dois termos |
| `DELETE` | `/admin/glossary/terms/{term_id}/edges` | Remove uma aresta (parâmetros de consulta: `to_term_id`, `rel_type`) |
| `POST` | `/admin/glossary/terms/{term_id}/experts` | Marca um usuário como especialista ou autor de um termo |
| `DELETE` | `/admin/glossary/terms/{term_id}/experts/{user_id}` | Remove a designação de especialista/autor de um usuário |
| `GET` | `/admin/glossary/people` | Os membros da organização que um termo pode nomear como especialista ou autor: `user_id`, `email`, `display_name`. Exige `glossary_rw`, não `user_management` |
| `POST` | `/admin/glossary/terms/{term_id}/definition/generate` | Rascunha uma definição para um termo usando o modelo de IA da organização — retorna apenas texto, nada é persistido até ser salvo |
| `POST` | `/admin/glossary/definitions/generate` | Gera e persiste definições para todo termo que não tenha nenhuma — nunca sobrescreve texto de autoria humana |
| `POST` | `/admin/glossary/relationships/generate` | Propõe e persiste arestas tipadas em todo o glossário usando o modelo de IA da organização |

O papel de um termo é derivado daquilo em que ele está ancorado e nunca é definido. Um `PATCH` ou uma criação que define `is_abstract` é recusado (`glossary.abstract_is_derived`).

**Corpo de `POST /admin/glossary/terms`:**

```json
{"name": "revenue", "definition": "Recognized net revenue after returns and discounts."}
```

**Corpo de `POST /admin/glossary/terms/{term_id}/edges`:**

```json
{"to_term_id": 42, "rel_type": "KIND_OF"}
```

Valores válidos de `rel_type`: `KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`.

**Corpo de `POST /admin/glossary/terms/{term_id}/experts`:**

```json
{"user_id": "alice@example.com", "kind": "author"}
```

Valores válidos de `kind`: `expert`, `author`.

**Corpo de `POST /admin/glossary/refs/move`:**

```json
{"table_id": 7, "column_name": "cust_id", "to_term_id": 12}
```

Mover uma referência resolve o termo que a perdeu. Use isso para mesclar dois termos que a normalização manteve separados, por exemplo quando uma fonte usa uma abreviação fora do padrão que a tabela de expansão não cobre.

Uma movimentação para uma Classe é recusada (`glossary.term_is_class`), assim como a movimentação de uma coluna de chave, qualquer que seja o destino (`glossary.key_column_derived`, que nomeia a coluna, sua tabela e sua Classe).

Quando a movimentação tiraria `pii` da coluna, ela é recusada com `409 tag.move_loses`, que lista cada coluna com as tags que ela perde (`loses`) e ganha (`gains`). Envie a movimentação de novo com `confirm_tag_loss` nomeando cada tag perdida, ou com `carry_tags: true` para colocar as tags perdidas no termo para o qual a coluna vai:

```json
{"table_id": 7, "column_name": "email", "to_term_id": 12, "confirm_tag_loss": ["pii"]}
```

A retirada e o salvamento ou exclusão de um relacionamento que realoca referências de chave aceitam os mesmos dois campos.

Excluir um termo que ainda tem colunas retorna `400 glossary.invalid`, nomeando as tabelas. Retire-o, ou mova suas colunas, primeiro. Excluir uma Classe desancora primeiro suas tabelas, de modo que suas chaves voltam para suas Classes propostas.

**Corpo de `POST /admin/glossary/terms/{term_id}/deprecate`:**

```json
{"reason": "Superseded by net revenue", "retire_on": "2026-12-31"}
```

`reason` é obrigatório. `retire_on` é opcional e não pode estar no passado; nessa data o agendador da organização retira o termo. Só um termo ativo pode ser marcado como obsoleto.

**Corpo de `POST /admin/glossary/terms/{term_id}/retire`:**

```json
{"reason": "Merged into customer", "successor": 12}
```

`successor` é obrigatório quando o termo tem colunas ou tabelas. O sucessor de uma Propriedade tem de ser uma Propriedade ou um Conceito, e o de uma Classe, uma Classe ou um Conceito. As colunas do termo, ou suas tabelas com suas chaves, passam para o sucessor, que recebe uma aresta `REPLACES` para o termo retirado. A resposta lista as mudanças de tags de cada coluna movida. Cada recusa é um `400` que nomeia a regra: `glossary.reason_required`, `glossary.successor_required`, `glossary.successor_is_self`, `glossary.successor_retired` ou `glossary.successor_role`.

**Resposta de `GET /admin/glossary/findings`:**

```json
[
  {
    "term_id": 3,
    "term": "customer",
    "findings": [
      {
        "kind": "unlinked_tables",
        "code": "glossary.finding.unlinked_tables",
        "message": "the class is grounded in tables that same-entity relationships do not all join",
        "params": {"tables": "pg.public.customers, crm.public.contacts"}
      }
    ]
  }
]
```

Os tipos são `unlinked_tables`, `class_and_attribute`, `tag_wrong_kind`, `retirement_blocked` e `no_data`. Um termo sem constatações fica de fora, e um simples rascunho não é uma constatação. O endpoint relata e não muda nada.

**`PATCH /admin/glossary/terms/{term_id}` — campo `export_excluded`:**

```json
{"export_excluded": true}
```

Definir `export_excluded` como `true` retém o termo de todos os snapshots de exportação de metadados, sejam quais forem suas referências ou seu papel. Defini-lo de volta como `false` restaura o termo no snapshot na próxima publicação. Os dados de curadoria (definição, arestas, especialistas) não são afetados.

### Curadoria Assistida por IA {: #ai-assisted-curation }

O modelo de IA configurado da organização pode redigir definições e propor arestas de relacionamento em todo o glossário em uma única operação. As duas ações em lote exigem o direito `glossary_rw` e uma organização configurada.

**`POST /admin/glossary/definitions/generate`**

Percorre todos os termos do glossário, pula os que já têm definição e pede ao modelo de IA da organização que redija uma para cada um dos outros. Cada rascunho é salvo na hora, sem etapa de edição, diferente do endpoint de rascunho por termo (`POST /admin/glossary/terms/{term_id}/definition/generate`). Uma definição escrita por uma pessoa nunca é sobrescrita, porque um termo que já tem uma é pulado antes de qualquer chamada ao modelo. Uma única notificação de publicação cobre o lote inteiro.

Resposta:

```json
{"generated": 12}
```

`generated` é a contagem de termos que receberam uma nova definição. É zero quando todo termo já tem uma.

**`POST /admin/glossary/relationships/generate`**

Envia a lista completa de termos ao modelo de IA da organização com um prompt que especifica os dez tipos de aresta permitidos (`KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`) e pede apenas propostas confiáveis. O modelo responde com um array JSON; cada entrada é validada antes de qualquer escrita: nomes de termo desconhecidos, auto-arestas, e tipos de aresta fora do enum fechado são descartados silenciosamente. Propostas válidas são inseridas/atualizadas (upsert) de forma idempotente. Reexecutar a ação não duplica arestas. Uma notificação de publicação cobre o lote. O endpoint retorna `{"added": 0}` imediatamente quando o glossário contém menos de dois termos não depreciados.

Resposta:

```json
{"added": 5}
```

`added` é o número de arestas escritas. Uma aresta que já existia também conta: o upsert dá certo, mas os dados da aresta não mudam.

### Ferramenta MCP `search_terms` {: #mcp-search_terms-tool }

```
search_terms(query, role=None, limit=25)
```

Busca nomes e definições de termos com correspondência de substring sem distinção de maiúsculas/minúsculas, até `limit` resultados, entre os termos aprovados, haja ou não dados vinculados a eles, e os rascunhos definidos em um caminho até os dados que contém um termo aprovado. Cada resultado tem `name`, `definition`, `status` (`approved` ou `draft`), `grounding` (`grounded`, `grounded_pending` ou `not_grounded` quando não há dados vinculados ao termo, cujas referências, `bindings` e `paths` ficam então vazios), referências físicas (com `source_id`, `schema_name`, `table_name`, `column_name`), `bindings`, `experts`, `domains` e `paths`. Cada caminho vai do termo até o primeiro termo que tem um vínculo. Um passo é um termo nomeado, `{term_id, name, status}`, ou um termo não definido como um `{hop}` anônimo, distinto para cada termo; a extremidade dos dados também lista seus `bindings`.

Use `search_terms` antes de escrever SQL para encontrar todo campo físico que representa um conceito por nome. Por exemplo, buscar `"order date"` retorna o termo e todas as colunas `order_dt`, `orderDate`, `ORDER_DATE` em toda tabela registrada.

### Ferramentas de estatística do MCP {: #mcp-statistics-tools }

```
describe(sql, role=None)
correlate(sql, columns, method="pearson", role=None)
regress(sql, target, features, kind="linear", role=None)
compare(sql, value, group, role=None)
forecast(sql, time, value, horizon, seasonal_periods=None, role=None)
```

Cada ferramenta recebe um conjunto de dados definido por `sql` e o executa pelo mesmo pipeline governado que `run_sql`, com o papel de quem chama: aplicam-se as regras de linha, o mascaramento e a ocultação, o SQL que o pipeline recusa falha como em `run_sql`, e um papel que quem chama não detém é recusado. Cada uma devolve resultados, nunca as linhas, com o método usado e o `n` contado.

| Ferramenta | Devolve |
| --- | --- |
| `describe` | Por coluna: `count`, `missing`, `distinct`; para um número `mean`, `sd`, `min`, `max` e `quantiles` (p0, p5, p25, p50, p75, p95, p100); `top_values` (os cinco mais frequentes) |
| `correlate` | A `matrix` de correlação `pearson` ou `spearman` das `columns` numéricas, sobre as linhas completas em todas elas, e esse `n` |
| `regress` | `kind="linear"`: `coefficients` de mínimos quadrados (`estimate`, `se`, `p_value`), `r_squared`, `adj_r_squared`. `kind="logistic"`: um `target` de dois valores, `coefficients` de máxima verossimilhança, `pseudo_r_squared`, `auc` e o `positive_value`. Uma variável de texto vira um indicador por valor, exceto o primeiro |
| `compare` | O `n`, a `mean` e o `sd` de cada grupo; para dois grupos, o teste t de Welch (`t`, `df`, `p_value`) e o d de Cohen; para mais, ANOVA de um fator (`f`, `df_between`, `df_within`, `p_value`) e eta ao quadrado |
| `forecast` | `horizon` pontos após o último `time`, cada um com `value`, `lower` e `upper` (intervalo de predição de 95%), por suavização exponencial (ETS) com erro aditivo, tendência aditiva a partir de 10 pontos e sazonalidade aditiva quando `seasonal_periods` é informado |

O mecanismo calcula o que pode sobre cada linha que o papel lê: as contagens, contagens distintas, médias, desvios-padrão, mínimos e máximos de `describe`, e o `n`, a média e a variância de cada grupo para `compare`. Um modelo ajustado e os quantis e valores mais frequentes de `describe` leem no máximo `mcp.stats_max_rows` linhas (Admin → Settings → Limits; 100.000 por padrão). Toda resposta que lê linhas informa `rows_read`, `row_cap` e `truncated`, e o limite de linhas do próprio papel é relatado em `warnings`, como em `run_sql`.

As ferramentas de estatística devolvem apenas resultados, então as linhas por trás de uma análise nunca entram no contexto do modelo: minimização de dados por padrão. É o controle de acesso que limita o que a IA pode saber. Para manter identidades fora do alcance dela, conceda ao papel com que ela atua apenas as colunas que não identificam ninguém; um papel que pode ler uma coluna pode agregá-la, e agregados sobre grupos pequenos ainda podem identificar pessoas. Veja [Segurança](security.md#statistics-over-mcp).

### Exportação de Metadados {: #metadata-export }

O grafo de termos do glossário é incluído em todo `MetadataSnapshot` construído por `build_snapshot`.

A exportação aplica os mesmos filtros que o restante do snapshot:

- Só termos aprovados são publicados, cada um com sua ancoragem (`grounded`, `grounded_pending` ou `not_grounded`), avaliada nas colunas e tabelas que são publicadas.
- Uma coluna é publicada quando passa tanto pelo filtro de **Produto de Dados** (o sinalizador `data_product` da tabela deve ser `true`) quanto pelo filtro de colunas **técnicas** (colunas com a tag `technical` são retidas). Um termo cujas referências são todas retidas dessa forma é retido com elas.
- Um Conceito aprovado é publicado com sua ancoragem, `not_grounded` quando não alcança nenhum termo publicado.
- Um termo marcado `export_excluded` é retido completamente.
- Um termo aprovado que um curador depois marcou como obsoleto é publicado com seu `status`, `status_reason` e `retire_on`, para que cada catálogo o associe ao seu próprio marcador de obsolescência.
- Uma aresta entre dois termos publica apenas quando ambos os termos das extremidades publicam.

Cada adaptador de fornecedor publica o grafo de termos de forma nativa, num contêiner de glossário que pertence ao Provisa e que ele cria de forma idempotente. Um glossário de catálogo existente não é tocado:

| Provedor | Contêiner | Termos | Relações | Depreciação |
| --- | --- | --- | --- | --- |
| Apache Atlas | "Provisa Glossary" (API de glossário) | termos de glossário, definição em `longDescription` | KIND_OF → `isA`, SYNONYM_OF → `synonyms`, RELATED_TO/PART_OF → `seeAlso` | marcador `[DEPRECATED]` shortDescription |
| Atlan | Glossário Provisa por qualifiedName estável | `longDescription` (nunca o `userDescription` editado por humanos) | mesmo mapeamento Atlas | `certificateStatus = DEPRECATED` |
| DataHub | `urn:li:glossaryNode:provisa.<org>` | aspecto `glossaryTermInfo` por termo | KIND_OF → Inherits, PART_OF → Contains (invertido), RELATED_TO/SYNONYM_OF → termos relacionados | aspecto de depreciação; renomeações seguem sucessão de URN |
| OpenMetadata | Glossário Provisa via `/v1/glossaries` | PUT chaveado por fqn, renomeações PATCH-rebind por UUID armazenado | KIND_OF → hierarquia pai nativa, SYNONYM_OF → `synonyms`, outros → `relatedTerms` | `entityStatus` |
| Collibra | Domínio tipo Glossário "Provisa Glossary" | ativos Business Term via a Import API | tipos de relação Business Term nativos | status do ativo |

O que conta é o vínculo, não o nome. O id de fornecedor de cada termo publicado é registrado em `catalog_bindings` sob o URN do termo (`provisa://<org>/terms/<name>`), e o Provisa só altera ou apaga um item de glossário do lado do fornecedor quando tem esse vínculo, ou quando o item está no contêiner que o Provisa criou. Um item de glossário sem vínculo do Provisa veio do sistema externo e nunca é tocado. As atualizações leem e mesclam, então campos que um steward acrescentou aos termos do próprio Provisa sobrevivem, e nada é apagado quando um termo sai do snapshot. Cada termo carrega seu papel (classe, propriedade ou conceito) como propriedade do termo: `provisaRole` nas propriedades personalizadas do DataHub, uma propriedade personalizada no OpenMetadata, os atributos adicionais do termo no Atlas, no Purview e no Atlan, e o atributo `Provisa Role` no Collibra. No DataHub o nó do Provisa da organização tem um nó filho por papel, chamados Classes, Properties e Concepts. O OpenMetadata não tem outro nó de glossário além de um termo, então cada papel é um termo de grupo que contém os termos de nível superior desse papel, e um termo com um pai `KIND_OF` fica sob esse pai. O Provisa também atribui cada termo aos dados que ele significa. Um termo de classe é atribuído às tabelas publicadas que fundamenta, um termo de propriedade às suas colunas publicadas e um conceito a nada. Cada atribuição é escrita como a atribuição automática do próprio catálogo e atribuída ao Provisa: um rótulo `Automated` no OpenMetadata, uma associação de termo atribuída ao ator do Provisa no DataHub, uma atribuição semântica cuja fonte é o Provisa no Atlas e no Atlan, e uma relação criada pelo usuário do Provisa no Collibra. O Provisa só acrescenta e retira essas, então uma atribuição feita por um steward nunca é removida nem duplicada. Uma atribuição não é retirada porque uma requisição falhou. No Collibra as atribuições passam pela API de relações e não pela Import API, porque a importação substituiria as relações do mesmo tipo de um steward. No Collibra em particular, a Import API substitui o que recebe, e a segurança se apoia na contenção: a carga só nomeia ativos dentro do domínio de glossário do Provisa e relações só entre termos do Provisa, então os glossários dos stewards e suas relações ficam fora de alcance.

---

## Produtos de dados {: #data-products }

Um produto de dados agrupa tabelas publicadas juntas para consumo, possuído por exatamente um domínio. Os campos seguem o vocabulário do ODPS (Open Data Product Standard) onde o Provisa já detém a fonte da verdade. A interface de administração expõe Produtos de Dados em **Admin → Data Products**.

### Capabilities

| Capability | Concede |
| --- | --- |
| `data_product_read` | Acesso de leitura ao campo de consulta `data_products` e à página de administração de Produtos de Dados. Atribuído por padrão a `org_admin`, `analyst`, `developer` e `modeler`. |
| `data_product_rw` | Mutações de criação e exclusão. Habilita os controles Novo / Editar / Excluir na interface. |

### Admin GraphQL {: #admin-graphql_1 }

Todas as operações de produto de dados passam por `POST /admin/graphql`.

**Consulta:**

```graphql
query {
  data_products {
    id
    domain_id
    name
    owner_role
    team_role
    purpose
    limitations
    usage
    version
    status
    sla
    support
    custom_properties
  }
}
```

Exige `data_product_read`.

**Criar ou atualizar:**

```graphql
mutation {
  create_data_product(input: {
    id: "customer_360"
    domain_id: "sales"
    name: "Customer 360"
    owner_role: "data-product-owner"
    team_role: "sales-analytics"
    purpose: "Single view of a customer across all touchpoints."
    status: "active"
    version: "1.0.0"
  }) {
    success
    message
  }
}
```

`create_data_product` faz upsert: chamá-lo com um `id` existente atualiza o registro. Exige `data_product_rw`.

**Excluir:**

```graphql
mutation {
  delete_data_product(id: "customer_360") {
    success
    message
  }
}
```

Excluir um produto limpa `product_id` de toda tabela membro, removendo sua associação. Exige `data_product_rw`.

### Esquema de campos {: #field-schema }

| Campo | Tipo | Obrigatório | Notas |
| --- | --- | --- | --- |
| `id` | `String` | Sim | Identificador estável legível por máquina, ex. `customer_360` |
| `domain_id` | `String` | Sim | Domínio proprietário. Tabelas membro devem compartilhar este `domain_id` — divergências são rejeitadas no salvamento |
| `name` | `String` | Sim | Nome de exibição |
| `owner_role` | `String` | Não | Função responsável por este produto; distinta do steward do domínio |
| `team_role` | `String` | Não | Função cujos membros mantêm este produto no dia a dia; resolve para indivíduos |
| `purpose` | `String` | Não | O que este produto publica e por quê |
| `limitations` | `String` | Não | Restrições, ressalvas ou exclusões conhecidas |
| `usage` | `String` | Não | Como consumir este produto |
| `version` | `String` | Não | ex. `1.2.0` |
| `status` | `String` | Não | ex. `proposed`, `active`, `deprecated`, `retired` |
| `sla` | `String` | Não | Compromissos de nível de serviço; texto — um produto abrange múltiplas tabelas e um SLA estruturado não consegue nomear sem ambiguidade qual membro descreve |
| `support` | `String` | Não | Orientação de suporte em texto livre |
| `custom_properties` | `JSON` | Não | Metadados arbitrários de chave-valor não cobertos pelos campos padrão |

Há mais dois campos no modelo que não são expostos em `DataProductType` / `DataProductInput`. Eles são específicos do Snowflake Horizon Catalog:

| Campo | Notas |
| --- | --- |
| `support_contact` | Email ou URL; exigido pelos manifestos de listagem da organização do Horizon Catalog |
| `publish` | `true` para publicar listagens do Horizon imediatamente; novas listagens padrão como DRAFT |

### Associação de tabelas {: #table-membership }

Uma tabela entra num data product quando o campo `product_id` dela é definido no formulário de edição da tabela. O seletor só oferece produtos cujo `domain_id` corresponde ao domínio da própria tabela, então uma tabela no domínio `marketing` nunca recebe a oferta de um produto do domínio `sales`.

Comandos do mesmo domínio também podem ser atribuídos como membros.

### Filtro de exportação de metadados {: #metadata-export-filter }

`build_snapshot` aplica `data_products_only=True` para toda publicação em catálogo. Tabelas sem `product_id` são retidas do snapshot, juntamente com suas arestas de relacionamento, arestas de linhagem e tags de governança. Fontes e domínios sempre são publicados. Termos do glossário são publicados somente quando pelo menos uma de suas referências físicas pertence a uma tabela exportada (membro de produto).

Um produto sem membros exportados não ganha entrada no snapshot, porque uma listagem sem membros daria ao catálogo uma imagem errada do produto.

### Suporte a produto de dados por destino de catálogo {: #data-product-support-by-catalog-target }

`MetadataSnapshot.data_products` alcança todo adaptador, mas somente adaptadores cuja plataforma tem um conceito nativo de produto de dados o publicam como entidade própria; os demais publicam as tabelas membro (já filtradas acima) sem agrupamento por produto.

| Destino | Representação do produto de dados |
| --- | --- |
| Snowflake Horizon | Cada produto vira um `SHARE` sobre os endereços físicos das tabelas membro, encapsulado em um `CREATE ORGANIZATION LISTING` interno — um Data Product nativo do Horizon Catalog. `publish=true` torna a listagem ativa imediatamente; caso contrário, fica como DRAFT. |
| BigQuery Dataplex | Cada produto vira uma listagem do Analytics Hub via `/v1/dataProducts`. |
| OpenMetadata | Cada produto vira uma entidade nativa `DataProduct` (`/api/v1/dataProducts`), com propriedade derivada do domínio. |
| DataHub | Cada produto vira uma entidade nativa `dataProduct` (`urn:li:dataProduct:...`) com seus próprios aspectos `dataProductProperties`/propriedade. |
| Collibra | Cada produto vira um ativo do tipo de comunidade `Data Product`, relacionado às suas tabelas membro via uma relação `Data Product groups Table`. |
| Atlan | Publicado como suposição de typedef personalizado `DataProduct` — o Atlan não tem nome de tipo documentado e estável para este conceito, portanto o mapeamento é de melhor esforço. |
| Apache Atlas | Publicado como typedef personalizado `provisa_data_product` com uma relação `provisa_data_product_members` — o Atlas não tem tipo de entidade nativo para produto de dados. |
| OpenLineage | Sem entidade própria; tabelas membro carregam uma faceta personalizada `provisa_data_product` nomeando o produto proprietário. |
