<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# Modelagem de Dados (Entidades e Fatos) {: #data-modeling-entities-facts }

O Provisa oferece duas primitivas declarativas, `entity` e `fact`, que cobrem os blocos de que todo esquema estrela e todo Data Vault são feitos. Declare a especificação, e o Provisa a converte exatamente nas definições de views materializadas, bitemporais e de relacionamentos que você escreveria à mão.

## O que são entidades e fatos {: #what-entities-and-facts-are }

Uma **entity** é uma projeção com chave, deduplicada, opcionalmente historizada de uma relação de
fonte. Você a nomeia, a aponta para uma fonte, declara a chave da entidade e os atributos que quer
carregar, e escolhe um modo de histórico. O Provisa escreve o SQL da view e registra a MV. Quando o
histórico é habilitado, a MV é bitemporal.
Ela declara então a chave da entity como `business_key` junto com as colunas de tempo válido e de tempo de registro que você indicar.

Um **fato** é um join com chaves de entidade, reduzido a um grão declarado, com medidas agregadas. O Provisa escreve uma consulta de MV agregada (`GROUP BY` grão + colunas FK) e registra um relacionamento para cada vínculo de dimensão declarado. Um fato sem medidas é um conjunto puro de chaves, o padrão link do Data Vault.

As duas construções são IR. As definições geradas passam de um motor a outro sem remodelar, sejam materializadas no Oracle ou no Databricks, sejam deixadas virtuais sobre um motor MPP.

## Modos de histórico {: #history-modes }

Três modos estão disponíveis em uma entity:

| Modo | Significado |
| --- | --- |
| `none` | Somente o estado atual. Sem histórico. |
| `scd2` | Acompanha cada mudança, chaveada na chave da entity. |
| `snapshot` | Acompanha cada atualização, chaveada na chave da entity. |

`scd2` e `snapshot` guardam cada versão, e o Provisa escolhe como armazená-las. Ambos precisam de uma coluna de tempo válido e de uma coluna de tempo de registro (`validTime`, `recordedTime`): a data que o seu negócio dá ao registro e quando esta versão foi inserida ou alterada. [Views com histórico](configuration.md#views-with-history-time-travel) explica os dois tempos.

Fatos não têm modo de histórico próprio; a cobertura deles no tempo vem do histórico das entidades por baixo.

## Medidas e agregações {: #measures-and-aggregations }

Medidas são declaradas como pares `column:agg`. Agregações suportadas:

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

A agregação padrão é `sum`.

## Exemplo trabalhado: Entity Customer + Fact Sales {: #worked-example-customer-entity-sales-fact }

### As tabelas de fonte {: #the-source-tables }

- `raw.customers`: id, name, region, tier, effective_date, updated_at
- `raw.orders`: order_id, customer_id, amount, quantity

### Registre a entity Customer {: #register-the-customer-entity }

=== "UI de Administração"

    1. Abra **Tables** e clique em **+ Model**.
    2. Escolha **Entity (dimension)**.
    3. Preencha o formulário:
       - **Name:** `Customer`
       - **Source relation:** `raw.customers`
       - **Domain:** *(seu domínio)*
       - **Business key:** `id`
       - **Attributes:** `name, region, tier`
       - **Keep history:** `Bitemporal`
       - **Valid time:** `effective_date`
       - **Recorded time:** `updated_at`
    4. Clique em **Create**.

=== "API GraphQL"

    ```graphql
    mutation {
      registerEntity(input: {
        name: "Customer"
        source: "raw.customers"
        domainId: "sales"
        key: ["id"]
        attributes: ["name", "region", "tier"]
        history: "scd2"
        validTime: "effective_date"
        recordedTime: "updated_at"
      }) {
        success
        message
      }
    }
    ```

O Provisa gera e registra esta MV bitemporal:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### Registre o fact Sales {: #register-the-sales-fact }

=== "UI de Administração"

    1. Clique em **+ Model** novamente.
    2. Escolha **Fact**.
    3. Preencha o formulário:
       - **Name:** `Sales`
       - **Source relation:** `raw.orders`
       - **Domain:** *(seu domínio)*
       - **Grain:** `order_id`
       - **Measures:** `amount:sum, quantity:sum`
       - **Dimensions:** `Customer:customer_id`
    4. Clique em **Create**.

=== "API GraphQL"

    ```graphql
    mutation {
      registerFact(input: {
        name: "Sales"
        source: "raw.orders"
        domainId: "sales"
        grain: ["order_id"]
        measures: [
          { column: "amount", agg: "sum" }
          { column: "quantity", agg: "sum" }
        ]
        dimensions: [
          { entity: "Customer", via: "customer_id" }
        ]
      }) {
        success
        message
      }
    }
    ```

O Provisa gera e registra:

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

Mais um relacionamento registrado: `Sales.customer_id → Customer` (cardinalidade: many-to-one).

## O formulário Model (UI de administração) {: #the-model-form-admin-ui }

O botão **+ Model** aparece na página **Tables** (tooltip: "Model an entity or fact (star
schema / Data Vault)"). Clique nele para abrir o formulário de entidade/fato. A seta ao lado dele abre um menu
com três opções:

| Item do menu | Abre |
| --- | --- |
| **Entity/Fact** | O formulário de entidade/fato, o mesmo de clicar em **+ Model** |
| **Star Schema** | O [assistente de star schema](#the-modeling-wizards) |
| **Data Vault** | O [assistente de Data Vault](#the-modeling-wizards) |

Cada um abre no painel de detalhes ao lado da lista de tabelas.

Um controle segmentado no topo do formulário de entidade/fato alterna entre **Entity (dimension)** e **Fact**.

### Campos de Entity {: #entity-fields }

| Campo | Obrigatório | Notas |
| --- | --- | --- |
| Name | sim | O nome da MV no catálogo |
| Source relation | sim | Relação com ponto, ex.: `raw.customers` |
| Domain | sim | Domínio ao qual a MV pertence |
| Business key | sim | Coluna(s) de chave separadas por vírgula, ex.: `id` |
| Attributes | não | Colunas de atributo separadas por vírgula, ex.: `name, region, tier` |
| Keep history (Time Travel) | não | `Off` ou `Bitemporal`; o padrão é `Off` |
| Valid time | com histórico | A coluna com a data que o seu negócio dá ao registro |
| Recorded time | com histórico | A coluna com o momento em que esta versão foi inserida ou alterada |

### Campos de Fact {: #fact-fields }

| Campo | Obrigatório | Notas |
| --- | --- | --- |
| Name | sim | O nome da MV no catálogo |
| Source relation | sim | Relação com ponto, ex.: `raw.orders` |
| Domain | sim | Domínio ao qual a MV pertence |
| Grain | sim | Coluna(s) de grão separadas por vírgula, ex.: `order_id` |
| Measures | não | Pares `col:agg` separados por vírgula, ex.: `amount:sum, quantity:sum` |
| Dimensions | não | Pares `Entity:fk_column` separados por vírgula, ex.: `Customer:customer_id` |

Quando `agg` é omitido em uma measure (`amount` em vez de `amount:sum`), o padrão é `sum`.

## Os assistentes de modelagem {: #the-modeling-wizards }

Se você pensa em star schemas ou em Data Vault, não precisa traduzir o seu desenho em entidades
e fatos por conta própria. Os itens **Star Schema** e **Data Vault** do menu **+ Model** abrem cada um
um assistente que faz as perguntas nas palavras do método. Ele então cria as entidades, os fatos e os
relacionamentos que as respostas pedem. Os assistentes criam tabelas pelo mesmo rebaixamento `registerEntity`
e `registerFact` do formulário, então o que eles criam são entidades e fatos comuns.

Uma etapa incompleta diz o que ainda falta. Escolha o domínio na primeira etapa.
Toda tabela que o assistente cria é registrada nele.

### Assistente de star schema {: #star-schema-wizard }

| Etapa | O que ela pergunta |
| --- | --- |
| Processo de negócio | O processo que o fato registra (ele dá nome à tabela de fatos), a tabela registrada onde seus eventos são gravados e o tipo do fato: transação, snapshot periódico ou snapshot acumulativo |
| Grão | O que uma linha do fato representa, em palavras e como a(s) coluna(s) que a identificam |
| Dimensões | Para cada dimensão: seu nome, a coluna do fato que aponta para ela e uma dimensão existente a compartilhar (uma dimensão conformada) ou a sua própria tabela, chave e atributos. Como ela trata a mudança: tipo 1 (sobrescrever), tipo 2 (guardar toda versão) ou snapshot. Tipo 2 e snapshot precisam de uma coluna de tempo válido e uma de tempo de registro |
| Medidas | As colunas numéricas, cada uma com sua agregação e se é aditiva, semiaditiva ou não aditiva |

Cada dimensão nova vira uma entidade com chave no seu business key, com histórico `scd2` ou `snapshot`
para o tipo 2 ou snapshot. O fato vira um fato no grão declarado, com um vínculo de dimensão
para cada dimensão.

### Assistente de Data Vault {: #data-vault-wizard }

| Etapa | O que ela pergunta |
| --- | --- |
| Hubs e business keys | Para cada conceito central do negócio: seu nome, a fonte de registro de onde é carregado, sua business key e uma tabela same-as opcional que pareia uma chave mestra com uma duplicada |
| Links | Para cada unidade de trabalho: a tabela de link, os dois ou mais hubs que ela relaciona com a coluna de chave de cada hub, e se o relacionamento pode terminar |
| Satélites | Para cada satélite: o hub ou link que ele descreve, sua tabela, a(s) coluna(s) que guardam a chave desse hub ou link, seus atributos, por que estão agrupados (fonte, taxa de mudança ou sensibilidade) e uma chave multiativa opcional. A profundidade do histórico (toda versão, ou só os valores atuais) vale para todos os satélites |
| Business vault | Regras opcionais que derivam valores do raw vault, como `lifetime value = sum of order totals` |

No que cada resposta se transforma:

| Artefato do Data Vault | Criado como |
| --- | --- |
| Hub | Uma entidade com chave na business key, sem histórico |
| Link same-as | Um fato sem medidas, relacionando o hub consigo mesmo |
| Link | Um fato sem medidas cujo grão são as chaves participantes, relacionado a cada hub |
| Satélite de efetividade (um link que pode terminar) | Uma entidade com chave nas chaves do link, com tempo válido e de registro, relacionada ao seu link |
| Satélite | Uma entidade com chave na business key do seu hub (mais a chave multiativa, se houver), relacionada ao seu hub |
| Satélite de link | Uma entidade com chave nas chaves do link, relacionada ao seu link |
| Regra do business vault | Não é criada. É escrita na descrição da tabela da qual deriva, para você construir como uma view |

Cada satélite e satélite de efetividade é relacionado ao seu hub ou link como many-to-one, de modo que uma consulta possa
ir de um hub ao seu histórico descritivo. Com **Every version** escolhido, os satélites mantêm histórico `scd2`
e precisam de colunas de tempo válido e de tempo de registro.

### Revisar e criar {: #review-and-create }

Antes de qualquer coisa ser criada, a última etapa mostra no que cada resposta se transforma no Provisa. Cada tabela é
listada como entidade ou fato com sua chave ou grão, histórico, medidas, relacionamentos e uma descrição
rascunho. O nome vem preenchido com a convenção do método, e você pode editá-lo ali.

| Método | Prefixos |
| --- | --- |
| Star schema | `dim_`, `fact_` |
| Data Vault | `hub_`, `lnk_`, `sat_` |

Por exemplo, um hub para o conceito "Customer" é proposto como `hub_customer`, e um satélite de
efetividade de um link "places order" como `sat_places_order_effectivity`. Apague o prefixo se
quem consulta as tabelas não deve vê-lo.

**Create** registra primeiro as entidades, depois os fatos, depois os relacionamentos. A primeira recusa
o interrompe. As tabelas já criadas continuam criadas, e o resultado lista cada tabela como criada, recusada
(com o motivo) ou não criada.

O assistente apenas cria. Ele nunca edita nem regenera o que fez. Altere essas tabelas em
**Registered Tables** ou no formulário de entidade/fato, e revise ali as descrições rascunho delas.

## A API GraphQL {: #the-graphql-api }

Ambas as mutações vivem no esquema de administração.

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

Campos de `EntityInput`:

| Campo | Tipo | Padrão | Descrição |
| --- | --- | --- | --- |
| `name` | String | — | Nome de catálogo para a MV de entity |
| `source` | String | — | Relação de fonte (`schema.table` ou entre aspas) |
| `domainId` | String | — | Id do domínio |
| `key` | [String] | — | Coluna(s) de chave da entity |
| `attributes` | [String] | `[]` | Colunas de atributo a projetar |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | Coluna de tempo válido; obrigatória quando `history` não é `"none"` |
| `recordedTime` | String | `null` | Coluna de tempo de registro; obrigatória quando `history` não é `"none"` |
| `visibleTo` | [String] | `["public"]` | Lista de visibilidade de função |
| `description` | String | `null` | Descrição da tabela registrada |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

Campos de `FactInput`:

| Campo | Tipo | Padrão | Descrição |
| --- | --- | --- | --- |
| `name` | String | — | Nome de catálogo para a MV de fact |
| `source` | String | — | Relação de fonte |
| `domainId` | String | — | Id do domínio |
| `grain` | [String] | — | Coluna(s) de grão para o GROUP BY |
| `measures` | [MeasureInput] | `[]` | Pares `{ column, agg }` |
| `dimensions` | [DimRefInput] | `[]` | Pares `{ entity, via }` |
| `visibleTo` | [String] | `["public"]` | Lista de visibilidade de função |
| `description` | String | `null` | Descrição da tabela registrada |

`MeasureInput`: `{ column: String, agg: String }`; agg tem `"sum"` como padrão.

`DimRefInput`: `{ entity: String, via: String }`; `entity` é o nome da entity referenciada; `via` é a coluna FK na fonte do fact.

Em caso de sucesso, `registerFact` retorna uma mensagem no formato:
`Fact 'Sales' registered with 1 dimension link(s)`.

## Star schema Kimball e Data Vault {: #kimball-star-schema-and-data-vault }

Nenhum padrão exige ferramentas separadas. As mesmas duas primitivas compõem ambos.

Os [assistentes de modelagem](#the-modeling-wizards) constroem qualquer um deles a partir de perguntas feitas nos termos do próprio método. Os walkthroughs abaixo mostram as primitivas por baixo, escritas à mão.

### Star schema Kimball {: #kimball-star-schema }

Este walkthrough constrói um star de três dimensões. Duas tabelas de fonte são novas:

- `raw.products`: `product_id`, `name`, `category`, `list_price`
- `raw.date_spine`: `date_key`, `year`, `quarter`, `month`

`raw.orders` também ganha colunas `product_id` e `order_date` aqui.

#### Escolhendo o tipo SCD {: #choosing-scd-type }

O modo de histórico é o único controle entre SCD Type 1 e Type 2:

| Tipo SCD | Modo de histórico | Efeito |
| --- | --- | --- |
| Type 1 (somente atual) | `none` | MV reconstruída na atualização; sem histórico de linha |
| Type 2 (versionado) | `scd2` | MV bitemporal; cada mudança adiciona uma nova versão chaveada na chave da entity |

Use `scd2` quando consultas posteriores precisam unir uma dimensão como ela era no momento da transação, como o nível de um cliente na hora da compra em vez do nível atual. Use `none` para tabelas de consulta estáveis. Um eixo de datas nunca muda, e um catálogo de produtos em que só importa o preço atual pode ser reconstruído a cada atualização.

#### Decisão de grão {: #grain-decision }

O grão é o menor nível de detalhe que o fato responde. `order_id` dá uma linha por pedido e preserva a possibilidade de contar pedidos distintos e unir a qualquer dimensão no nível do pedido. Um grão mais grosso, digamos `["customer_id", "order_date"]`, pré-agrega entre pedidos e descarta esse detalhe para sempre. Declare o grão mais fino de que o negócio precisa; agregações mais grossas são baratas de derivar depois.

#### Registre as dimensões {: #register-the-dimensions }

**Customer** (SCD Type 2, porque as mudanças de tier devem ser preservadas):

```graphql
mutation {
  registerEntity(input: {
    name: "Customer"
    source: "raw.customers"
    domainId: "sales"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Gera uma MV bitemporal chaveada em `id`:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product** (SCD Type 1, porque só o catálogo atual é necessário):

```graphql
mutation {
  registerEntity(input: {
    name: "Product"
    source: "raw.products"
    domainId: "sales"
    key: ["product_id"]
    attributes: ["name", "category", "list_price"]
    history: "none"
  }) { success message }
}
```

Gera uma MV comum reconstruída na atualização:

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim** (sem histórico, porque uma data é imutável):

```graphql
mutation {
  registerEntity(input: {
    name: "DateDim"
    source: "raw.date_spine"
    domainId: "sales"
    key: ["date_key"]
    attributes: ["year", "quarter", "month"]
    history: "none"
  }) { success message }
}
```

Gera:

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### Registre o fact Sales através de três dimensões {: #register-the-sales-fact-across-three-dimensions }

O grão é `order_id`, com três referências de dimensão de uma coluna FK cada. As duas medidas são somas aditivas.

```graphql
mutation {
  registerFact(input: {
    name: "Sales"
    source: "raw.orders"
    domainId: "sales"
    grain: ["order_id"]
    measures: [
      { column: "amount",   agg: "sum" }
      { column: "quantity", agg: "sum" }
    ]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
      { entity: "DateDim",  via: "order_date"  }
    ]
  }) { success message }
}
```

O Provisa computa `group_cols = dedup([grain] + [dim FKs])`
= `["order_id", "customer_id", "product_id", "order_date"]` e gera:

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

Três relacionamentos são registrados automaticamente:

| Relacionamento | Cardinalidade |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### Dimensões conformadas {: #conformed-dimensions }

Uma dimensão conformada é registrada uma vez e referenciada por nome por qualquer número de facts.
Suponha que `raw.returns` contenha `return_id`, `customer_id`, `product_id`, e `amount`. O fact
Returns reutiliza Customer e Product sem registrá-los novamente:

```graphql
mutation {
  registerFact(input: {
    name: "Returns"
    source: "raw.returns"
    domainId: "sales"
    grain: ["return_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
    ]
  }) { success message }
}
```

Tanto `Sales` quanto `Returns` apontam para as mesmas entities `Customer` e `Product`. Os caminhos
de join do Provisa garantem que consultas através de qualquer fact percorram a mesma definição de
dimensão.

---

### Data Vault

As mesmas primitivas mapeiam diretamente para o vocabulário do Data Vault:

| Artefato DV | Primitiva | Histórico |
| --- | --- | --- |
| Hub | `entity` | `none` (somente chaves de entity) |
| Satellite | `entity` | `scd2` ou `snapshot` (histórico de atributo ao lado da chave do hub) |
| Link | `fact` sem medidas | — |
| Bridge / aggregate link | `fact` com medidas | — |

O exemplo constrói um vault mínimo sobre `raw.customers` e `raw.orders`.

#### Hubs

Um hub contém a chave da entity e nada mais. `attributes: []` com `history: "none"` produz um
conjunto de chave atual deduplicado; o histórico de atributo vive inteiramente no satellite.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerHub"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Gera:

```sql
SELECT "id" FROM "raw"."customers"
```

```graphql
mutation {
  registerEntity(input: {
    name: "OrderHub"
    source: "raw.orders"
    domainId: "vault"
    key: ["order_id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Gera:

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

O satellite fica ao lado da chave do hub e carrega histórico de atributo completo. Use `scd2` para acompanhar cada mudança, ou `snapshot` para acompanhar cada atualização.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerSat"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Gera:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` e `CustomerHub` ambos chaveiam em `id`. O hub é o alvo de join estável; o satellite
fornece acesso de atributo point-in-time através da camada bitemporal.

#### Link (fact sem medidas) {: #link-measureless-fact }

Um link registra quais chaves de hub apareceram juntas. Ele só guarda chaves, sem medidas, e o Provisa omite o `GROUP BY` quando `measures` está vazio.

```graphql
mutation {
  registerFact(input: {
    name: "OrderCustomerLink"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: []
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`.
Sem medidas, então sem `GROUP BY`. Gera:

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

Dois relacionamentos registrados: `OrderCustomerLink.customer_id → CustomerHub` e
`OrderCustomerLink.order_id → OrderHub`, ambos many-to-one.

#### Bridge / link agregado {: #bridge-aggregate-link }

Adicione medidas ao link e o Provisa emite o `GROUP BY`, produzindo um bridge pré-agregado. No grão
`order_id` com um cliente por pedido, o resultado é uma linha agregada por pedido:

```graphql
mutation {
  registerFact(input: {
    name: "OrderSummary"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`
(o `order_id` duplicado da lista de dimensão é removido por `_dedup`). Gera:

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

O modelo não decide a metodologia. Grão, conformidade, escolha de SCD, e a divisão hub/satellite
permanecem decisões do modelador. O Provisa as executa.

## Colunas calculadas {: #computed-columns }

Uma **coluna calculada** é um valor obtido das outras colunas da mesma linha, como um nome completo ou um valor líquido. Você a escreve uma vez na tabela, e toda consulta que a lê recebe a mesma definição.

Abra a tabela na página Tables, edite-a e escolha **Computed column** na seção Columns. Dê à coluna um nome e uma expressão, e salve a tabela. Em um arquivo de configuração, liste-a sob a tabela:

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales
    schema: public
    table: orders
    columns:
      - name: amount
      - name: discount
    computed_columns:
      - name: net_amount
        expression: "amount - coalesce(discount, 0)"
      - name: is_large
        expression: "net_amount > 10000"
```

A expressão é SQL do PostgreSQL, seja qual for o banco que contém a tabela. Ela pode usar outra coluna calculada, como `is_large` faz aqui. Agregações, funções de janela, subconsultas e colunas de outras tabelas são recusadas ao salvar, assim como duas colunas que dependem uma da outra. Uma agregação sobre muitas linhas vai em uma [métrica](#metrics).

Uma coluna calculada é lida em SQL pelo nome, como qualquer coluna armazenada: na lista do select, em um filtro, um join, um agrupamento ou uma ordenação. É somente leitura.

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

O valor é calculado a partir do que o seu papel pode ler. Se uma coluna que ela usa está mascarada para você, a expressão vê o valor mascarado. Se essa coluna está oculta para você, a calculada também está. Uma regra também pode mascarar ou ocultar a própria coluna calculada.

O Provisa envia a expressão à fonte quando a fonte consegue avaliá-la com exatidão. Senão, o motor a calcula a partir das colunas que lê. `EXPLAIN` diz qual das duas coisas aconteceu para cada coluna calculada. Na [linhagem](lineage.md), a coluna calculada aparece como um passo próprio entre as colunas armazenadas e o que a lê, com a sua expressão na linha.

## Metrics

Uma **métrica** é uma definição de agregado com nome e governada, sem grão próprio. O grão, isto é, as dimensões pelas quais o agregado é detalhado, é fixado por quem consulta na hora da consulta e não na definição. É isso que distingue uma métrica de uma view. Uma view fixa o grão ao ser criada, e uma métrica fica em aberto até ser consultada.

### O objeto Metric {: #the-metric-object }

| Campo | Obrigatório | Notas |
| --- | --- | --- |
| `name` | sim | snake_case, ex.: `net_revenue`. Validado: `[a-z][a-z0-9_]*` |
| `expression` | sim | ANSI-SQL agregado; deve incluir pelo menos uma função de agregação |
| `datatype` | não | Dica de tipo de resultado, ex.: `number`, `integer` |
| `description` | não | Definição de negócio legível por humano |
| `ai_context` | não | Texto para consumidores de IA; projeta para ferramentas MCP, pg_description, docs GraphQL, e exportação Ossie |
| `visible_to` | não | Lista de função; padrão é `["*"]` (todas as funções) |
| `public` | não | `true` lista a métrica em todos os domínios em vez de só nos domínios a que as suas tabelas pertencem. Não concede nada: `visible_to` continua decidindo quem a lê. O padrão é `false` |
| `from_fact` | — | Definido automaticamente quando o metric foi gerado de uma measure de fact |

Referências a colunas dentro da expressão precisam ser qualificadas com a tabela (`orders.amount`). Uma coluna sem qualificação é um erro grave quando a métrica é expandida, e nada a deixa passar com um aviso.

O repositório de metric valida a expressão em toda escrita. Uma expressão que não analisa ou não
contém nenhuma função de agregação é rejeitada; nunca é armazenada.

Exemplo de entrada de config:

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### Consultando um metric {: #querying-a-metric }

O compilador reserva o esquema `metrics`, e toda métrica pode ser endereçada como uma relação virtual dentro dele. Consulte-a como uma tabela, e as colunas que você selecionar viram o conjunto de dimensões e o GROUP BY:

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

O compilador reescreve isso em um agregado agrupado real sobre as tabelas semânticas subjacentes
antes de a governança rodar, para que RLS e mascaramento se apliquem às colunas reais.

`SELECT *` contra uma relação de métrica é recusado. Nomeie explicitamente as colunas de dimensão e `value`.

Quando a expressão de um metric abrange múltiplas tabelas, o compilador as une através de
relacionamentos registrados. Uma dimensão que é uma coluna de uma tabela diretamente referenciada
resolve para aquela tabela. Uma dimensão a um hop de relacionamento de distância é unida
automaticamente. Dois hops ou uma dimensão ambígua é um erro rígido nomeando o infrator.

### Metrics de especificações de fact {: #metrics-from-fact-specs }

Quando você registra um fact, cada measure declarada auto-registra um objeto Metric
correspondente. O campo `from_fact` do metric registra o nome da tabela de fact de fonte, e as
dimensões de agrupamento válidas são os atributos de entity alcançáveis sobre os relacionamentos
FK do fact.

Metrics auto-registrados aparecem na página Metrics com um badge **fact**. Você pode editá-los
como qualquer outro metric.

### Views compostas por metric (view_metrics) {: #metric-composed-views-view_metrics }

Uma view `view_metrics` fecha o grão de um metric no momento da definição. Declare os nomes dos
metrics, colunas de dimensão, e filtros opcionais; o compilador gera o SELECT.

```yaml
tables:
  - source_id: pg1
    domain_id: sales
    schema: public
    table: monthly_revenue
    view_metrics:
      metrics: [net_revenue]
      dimensions: [region, month]
      filters: ["orders.status = 'completed'"]
```

O compilador gera (para este exemplo):

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` e `view_sql` são mutuamente exclusivos na mesma tabela.

**Auto-regeneração na mudança de metric.** Quando a expressão de um metric é atualizada, toda view
`view_metrics` que o referencia recompila e o novo SQL é persistido imediatamente. A view não pode
divergir da definição do metric por construção.

**Chamadas `metric()` inline em SQL de view livre.** `view_sql` escrito manualmente também pode
referenciar metrics via `metric('name')`. O compilador substitui cada chamada pela expressão do
metric e registra uma aresta de lineage. Isso dá a views escritas manualmente a mesma propriedade
de recompilação na mudança quando elas referenciam um metric em vez de copiar sua fórmula.

Observação: views do arquivo de configuração que usam chamadas `metric()` inline são regeneradas quando a configuração é recarregada, e um upsert da métrica não as regenera.

### A página de administração de Metrics {: #the-metrics-admin-page }

Abra o item de navegação **Metrics** para gerenciar metrics governados. Clique em uma linha para
expandir um painel de detalhe somente leitura; clique em **Edit** dentro dele para alternar para
edição inline (sem modal). **New Metric** abre um card de criação inline acima da tabela. A
confirmação de exclusão é o único modal na página.

O formulário de criação/edição oferece um builder de três seletores para metrics originados de fact: escolha a tabela de fact de fonte (filtrada para `modelingRole=fact`), uma coluna de measure, e uma função de agregação (`SUM`, `AVG`, `COUNT`, `MIN`, `MAX`). O datatype é derivado automaticamente: `COUNT → bigint`, `AVG → numeric`, `SUM/MIN/MAX → the measure column's type` (o tipo da coluna de measure). Para qualquer outra coisa, digite você mesmo a expressão.

## Passagem entre motores {: #moving-between-engines }

Toda chamada de registro segue o mesmo caminho de uma MV escrita à mão. A especificação de entity e fact é uma representação intermediária; não é um template nem uma macro. O warehouse de destino é uma propriedade do deployment, e o modelo não o nomeia. Troque o motor de destino, e as mesmas declarações `entity` / `fact` se materializam lá, porque o SQL gerado e o histórico bitemporal é neutro quanto ao motor por concepção.
