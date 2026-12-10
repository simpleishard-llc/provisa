=== "Docstring"

    

=== "SDK"

# Resolvers de código

Lógica de negócio em Python, Node, Go ou Rust.

Se você já escreveu um servidor GraphQL, conhece este padrão. Um resolver de código é uma função que responde por um tipo de objeto. No GraphQL, uma função marcada com `@table` *é* o resolver do tipo da sua tabela. O Provisa a chama com os argumentos da consulta e governa o que ela devolve.

O que muda em relação a um resolver escrito à mão:

- **Governado.** Visibilidade, máscaras e regras de linha se aplicam às linhas que sua função devolve, como em qualquer tabela.
- **Em lotes.** Uma função `@loader` recebe todas as chaves de um join em uma única chamada, o padrão DataLoader.
- **Informado do que a leitura pede.** Os filtros, a ordem, o limite e as colunas da leitura chegam à sua função como o seu contexto de leitura, para que ela os use ou os ignore.
- **Servido em todo lugar.** A mesma função responde a GraphQL, SQL (sobre HTTP, pgwire e Arrow Flight), Cypher (sobre HTTP e Bolt), gRPC, REST, JSON:API e MCP.

Os resolvers de código são uma das três formas de escrever lógica de negócio no Provisa. Veja [Lógica de negócio no Provisa](business-logic.md).

## Um primeiro resolver {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

Para servi-lo:

1. Adicione uma fonte `python` e aponte-a para o código: um pacote do PyPI, um commit do Git, um upload ou uma pasta (veja [De onde vem o código](#where-the-code-comes-from)).
2. Salve-a. O Provisa instala o código, lê e oferece `regions` como uma tabela com as colunas `code` e `name`.
3. Um steward registra a tabela em um domínio, aqui `sales`, e a concede como qualquer outra.

Depois leia-a no GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

Ou no SQL:

```sql
SELECT code, name
FROM sales.regions
```

O Node funciona da mesma forma, com tags JSDoc e tipos TypeScript; veja [Node](#node).

Cada exemplo mostra primeiro a tag em um docstring ou JSDoc. A aba **SDK** mostra a mesma função escrita com o SDK opcional do Provisa, `provisa-sdk` para Python, `@provisa/sdk` para TypeScript ou `provisa.dev/sdk/go` para Go, em que cada tag é um decorator, um wrapper ou um registro. O Provisa lê as duas formas como a mesma função. O SDK acrescenta uma coisa: o seu verificador de tipos cobra da função as regras da sua tag enquanto você a escreve, de modo que um `@table` que devolve um único objeto ou um `@loader` sem contexto de leitura falha no seu editor, e não quando o Provisa lê o código. O código que não importa nada do Provisa continua funcionando, e a forma com docstring permanece.

## Construir {: #build }

### No que uma função se torna {: #what-a-function-becomes }

O Provisa lê as próprias declarações do seu código: docstrings e anotações de tipo em Python, tags JSDoc e tipos TypeScript em Node.

| Tag | Torna-se |
|---|---|
| `@table` | Uma tabela. A função devolve uma lista ou um iterável, e cada elemento é uma linha. |
| `@command` | Um comando, executado sob demanda. |
| `@stream` | Uma tabela ao vivo. A função é um gerador, e cada linha é enviada assim que é produzida. |
| `@columns` | Uma transformação de colunas: entra um lote de linhas, sai um resultado por linha. Veja [Transformações de colunas](#column-transforms). |

- Uma função sem tag é ignorada.
- Uma tag que o Provisa não conhece é recusada, assim como um tipo que ele não consegue mapear. A recusa lista todos os problemas de uma vez, para você corrigi-los em uma só passada.

O tipo de linha dá as colunas:

- Texto, números, booleanos, datas e timestamps correspondem aos seus tipos de coluna. Listas continuam listas, e objetos aninhados viram tipos nomeados.
- Em Python, um tipo de linha é uma dataclass, um `TypedDict`, uma `NamedTuple`, um modelo Pydantic ou qualquer classe com campos anotados. As linhas de um modelo Pydantic são enviadas como `model_dump(by_alias=True)` as entrega, então um campo com alias vira uma coluna com o nome do alias.
- Em TypeScript, um tipo de linha é uma interface, um alias de tipo ou uma classe.
- Uma função `@table` também pode devolver ou produzir Arrow em vez de linhas: uma `Table`, `RecordBatch` ou `RecordBatchReader` do pyarrow em Python, ou uma `Table` ou `RecordBatch` do apache-arrow em Node. O Arrow é enviado como está, com suas colunas associadas às do tipo de linha pelo nome, e qualquer coluna que o tipo de linha não declara é descartada. O Python converte cada coluna para o tipo declarado; no Node, cada coluna já precisa tê-lo.
- Uma coluna decimal comporta até 29 dígitos inteiros e 9 casas decimais. Um valor com mais é recusado pelo nome e nunca é arredondado.
- A documentação própria de um campo vira a descrição da sua coluna quando você registra a tabela: um `Field(description=...)` do Pydantic ou um comentário de documentação em uma propriedade TypeScript.
- Um tipo de linha frouxo (`Any` ou um `dict` em Python, `any`, `unknown` ou um `Record` em TypeScript) não tem colunas para ler, então é recusado, nomeando a função. Declare uma linha tipada cujos campos sejam as colunas. Um único campo de uma linha tipada pode ser frouxo; ele vira uma coluna JSON.

### Tags em uma tabela {: #table-tags }

Uma linha `@table` pode levar as tags da tabela: `@table tags=a,b,c`. O Provisa as aplica quando a tabela é registrada pela primeira vez, como tags fornecidas pela sua fonte. A sintaxe é a mesma em toda linguagem. Cada SDK escreve a mesma linha a partir de uma lista de nomes: `@table(tags=["a", "b"])` em Python, `table(fn, { tags: ["a", "b"] })` em TypeScript, `provisa.Tags("a", "b")` passado a `provisa.Table` em Go e `table!(f, tags = ["a", "b"])` em Rust.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- Cada nome é uma tag que já existe, nativa ou criada pela sua organização, e se aplica a uma tabela. O registro recusa qualquer outra tag, nomeando a fonte e a tag.
- Elas são aplicadas uma única vez, no primeiro registro da tabela. Uma sincronização posterior do código não as aplica de novo nem as remove, então uma tag que alguém remove continua removida.
- Escreva `tags=` uma vez por função, com os nomes separados por vírgulas e sem espaços. Um segundo `tags=`, um nome vazio, um nome escrito duas vezes ou outro texto depois de `@table` é recusado, nomeando a função.
- As tags ficam na tabela. Uma coluna não recebe tag dessa forma.

### Parâmetros {: #parameters }

Uma função `@table` ou `@stream` recebe até dois parâmetros, nesta ordem:

- **Suas entradas**: um objeto cujos campos são os parâmetros da tabela. Em Python, isso é uma dataclass, um `TypedDict`, uma `NamedTuple` ou um modelo Pydantic; em TypeScript, uma interface ou um alias de tipo.
- **Seu contexto de leitura**: um `ReadContext`, o que a leitura pede das linhas (veja [O contexto de leitura](#read-context)).

Qualquer um dos dois pode ser omitido. Qualquer outra assinatura é recusada, nomeando a função. Esta pontua uma conta:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

Cada campo do objeto de entradas é um parâmetro. No GraphQL, um parâmetro é um argumento de campo:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

No SQL é uma condição `_nf_`:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Um campo sem padrão é obrigatório. Uma leitura que o omite é recusada antes de o seu código rodar.
- Um campo com padrão é opcional. Deixe-o de fora e o seu padrão se aplica.
- A documentação própria de um campo (um `Field(description=...)` do Pydantic, um comentário de documentação em uma propriedade TypeScript) vira a descrição do seu parâmetro.
- Um steward ainda pode tornar obrigatório um parâmetro opcional.
- Um parâmetro é uma entrada, nunca um filtro. Um campo com nome igual ao de uma coluna de retorno, como `region`, é a entrada `_nf_region`. Uma condição na coluna `region` chega à sua função pelo seu contexto de leitura.

Comandos e funções `@columns` mantêm seus próprios parâmetros, cada um como um argumento próprio.

### O que chega à sua função {: #what-reaches-your-function }

Uma chamada recebe as entradas da leitura e o seu contexto de leitura, e nada mais da requisição. Sua função nunca vê quem está pedindo. A identidade e as funções de quem chama ficam com o Provisa, que governa as linhas que sua função devolve.

### O contexto de leitura {: #read-context }

Uma função que declara um parâmetro `ReadContext` é informada do que a leitura pede das suas linhas:

| Campo | Contém |
|---|---|
| `filters` | Cada condição que a leitura impõe a uma coluna de retorno: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) e `value` |
| `order_by` | As chaves de ordenação da leitura: `column`, `descending`, `nulls_first` |
| `limit` | O máximo de linhas que a leitura mantém, com o seu offset somado; nenhum quando toda linha conta |
| `columns` | As colunas de retorno que a leitura nomeia |
| `keys` | As chaves de join de um `@loader` (veja [Chaves em lotes](#batched-keys)); nenhuma nos demais casos |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

Em TypeScript, `import type { ReadContext } from "@provisa/services"`. Em Go, o parâmetro depois da struct de entradas é um `provisa_services.ReadContext`, com os campos `Filters`, `OrderBy`, `Limit` (nil quando toda linha conta), `Columns` e `Keys`.

Tudo no contexto é uma dica. O Provisa aplica a instrução inteira às linhas que sua função devolve, então uma função pode ignorar qualquer parte dele, ou afrouxar um filtro, e ainda devolver a resposta certa. Uma regra vale para o limite:

- **Se você aplica o limite, aplique antes todos os filtros e a ordem.** Caso contrário, ignore-o. Uma função que corta no limite antes de um filtro deixaria o Provisa com linhas de menos.

O Provisa só entrega um limite quando a leitura limita as linhas da própria tabela: uma leitura só da tabela, sem agrupamento, agregação, janela ou `DISTINCT`, em que toda condição é um dos filtros e toda chave de ordenação é uma coluna. Um filtro é entregue quando compara uma coluna de retorno com um valor, em uma condição ligada às demais por `AND`. Uma condição sob `OR` ou `NOT`, ou sobre uma expressão, não é entregue, e o limite depois dela também não.

O contexto vale para uma leitura que vai direto à sua função e para uma que um motor envia ao host de uma fonte construída. Uma leitura que pousa a sua tabela entrega um contexto vazio, e sua função devolve a tabela inteira para as suas entradas (veja [Ler uma tabela](#reading-a-table)).

### Chaves em lotes: `@loader` {: #batched-keys }

Um join pode alcançar uma tabela de código, com as linhas de outra tabela fornecendo os seus parâmetros: clientes unidos ao seu score de churn, por exemplo. Por padrão, o Provisa chama a função uma vez para cada conjunto distinto de entradas que as linhas do join fornecem, e envia todas essas chamadas ao worker em uma única requisição.

Uma função marcada com `@loader` é chamada uma vez por lote, o padrão que o DataLoader do GraphQL tornou familiar.

- **O que ela recebe.** As chaves do lote chegam no seu contexto de leitura, `context.keys`: um hash, um dict (um objeto em TypeScript) de um hash estável de cada chave para a própria chave. Uma chave é um objeto JSON com os valores das linhas do join para as entradas da função. O próprio objeto de entradas fica nos seus padrões.
- **Sem duplicatas.** Cada combinação distinta de valores aparece uma vez.
- **Esparsa.** Um campo sem valor é deixado fora da chave, de modo que o padrão da própria função se aplica, como em uma chamada única.
- **O que ela devolve.** Um hash de cada chave que recebeu para as linhas dessa chave: linhas comuns da tabela, nenhuma ou várias. O Provisa entrega as linhas de cada chave a toda linha do join que a compartilhou.
- **Associado por hash.** A função preenche com padrões os campos ausentes de uma chave esparsa, então os valores que ela vê diferem dos da linha do join. O Provisa calcula o hash, e a função apenas devolve as chaves que recebeu.
- **Tipada como de costume.** A função ainda declara apenas o seu tipo de linha, uma lista de linhas. O Go não tem uma união de lista e hash, então um loader Go declara `map[string][]T` (veja [Go](#go)).
- **Tamanho do lote.** Limite-o, como faz o `maxBatchSize` do DataLoader, com `@loader 100` no lugar de `@loader`. O Provisa então divide as chaves em lotes desse tamanho e mescla as respostas por hash. Sem um tamanho, um lote contém todas as chaves.
- **Recusado.** Um `@loader` sem parâmetro `ReadContext`, um tamanho que não é um inteiro positivo, dois tamanhos na mesma função e `@loader` em qualquer coisa que não seja um `@table`.

Use `@loader` quando uma chamada sobre muitas chaves rende mais do que muitas chamadas sobre uma:

- Pontuar um modelo sobre um lote inteiro em uma passada vetorizada.
- Agrupar requisições a uma API ou a um modelo de linguagem que aceita muitas entradas de uma vez.
- Preparar algo uma vez por lote, como carregar um modelo ou abrir uma conexão.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` é `@loader 100`.

Unido a uma tabela de clientes, o seu contexto contém chaves como `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. A segunda chave carrega apenas `customer_id`, então seu plano e sua região assumem os padrões. A função devolve `{"9f2c...": [...], "41ab...": [...], ...}`.

### Transformações de colunas: `@columns` {: #column-transforms }

Uma função marcada com `@columns` calcula novas colunas a partir das colunas de linhas que você já tem, como dividir um endereço em suas partes, classificar uma descrição ou enriquecer um nome. Ela recebe um lote de linhas e devolve um resultado por linha, na mesma ordem.

Cada parâmetro é uma coluna de entrada, passada como uma lista dos valores daquele lote na ordem das linhas. A função devolve uma lista com um objeto por linha de entrada, e os campos do objeto são as colunas de saída. Em Python:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

Em TypeScript, declare-a como `clean_address(raw_address: string[]): Promise<Address[]>` com `@columns` no seu JSDoc.

Você a registra como um comando, um de cada vez como qualquer outro. Na página **Commands**, escolha a fonte, e as suas funções `@columns` são oferecidas para escolha. A declaração da função fornece as colunas de entrada e de saída. Registre-a em um domínio com as funções que podem usá-la.

Aplique-a em uma lista de select, e suas colunas de saída tomam o lugar da chamada:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Isto responde `id, street, city, country`. Renomeie as saídas em uma consulta externa se precisar de outros nomes. A chamada precisa ser um item da lista de seleção da própria instrução ou da lista de seleção de uma CTE (veja [Transformações de colunas em CTEs](#column-transforms-in-ctes) abaixo). Uma chamada em um `WHERE`, em um `JOIN`, em um `GROUP BY` ou dentro de outra expressão é recusada, e um alias na chamada também. Cada coluna de saída é uma etapa nomeada da linhagem da projeção.

**Streaming.** As transformações de colunas fazem streaming. A instrução lê a sua entrada como lotes de registros Arrow; cada lote é cortado em 1.000 linhas antes de ser enviado a um worker, e as colunas de saída do worker são repassadas assim que esse lote é respondido. O resultado nunca é materializado por inteiro, então a memória permanece estável seja qual for o número de linhas, e as primeiras linhas chegam a quem chamou antes de as últimas serem lidas. A ordem é mantida.

Os workers executam lotes em paralelo quando você define mais de um no formulário da fonte (`workers` no seu mapping, veja [Modo dev e workers](#workers)); cada worker adicional aumenta a vazão. Uma função que não guarda estado entre chamadas se beneficia mais. Um lote respondido com um número de resultados diferente do número de linhas que recebeu é recusado, nomeando a função.

A função pode chamar os serviços do Provisa, entre eles o serviço de LLM, então uma única chamada de modelo pode limpar, classificar ou enriquecer um lote inteiro. Cada chamada é medida e limitada contra a fonte como qualquer outra chamada dela ([Chamar um modelo](#calling-a-model)).

Uma view que aplica uma transformação de coluna é pousada, quer você a declare ou não uma view materializada. O Provisa a constrói como constrói uma view materializada, chamando a função sobre as linhas da view em lotes e armazenando o resultado, e a view é lida dessa tabela armazenada. Uma instrução pode então filtrar, unir ou agrupar pelas colunas de saída como qualquer outra. As saídas são calculadas de novo a cada atualização da view, conforme a sua declaração de atualidade. Elas não têm agendamento próprio.

#### Transformações de colunas em CTEs {: #column-transforms-in-ctes }

Uma transformação de coluna também pode aparecer em uma common table expression (CTE). A CTE se torna uma etapa preparada. O Provisa a executa primeiro, por conta própria, lendo a sua entrada, enviando as linhas à função em lotes de 1.000 linhas e pousando as linhas enriquecidas em uma tabela temporária de sessão. O resto da instrução roda então contra essa tabela.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

O filtro `WHERE country = 'DE'` não pode ser empurrado para além da transformação (a coluna é calculada), então roda depois que a CTE é preparada. Mas condições sobre colunas de entrada podem descer para a leitura da CTE, e uma chave de join de outra parte da instrução pode restringir as linhas da CTE antes de a função ser chamada, de modo que só as linhas que a instrução de fato usa são enriquecidas.

Duas regras de pushdown se aplicam:

- Uma condição sobre uma coluna de entrada cujo valor é conhecido antes de a instrução rodar (um literal, um parâmetro vinculado, uma variável de sessão) é empurrada para a leitura da CTE imediatamente.
- Quando a CTE é unida por inner join a outra relação sobre as suas colunas de entrada, esse lado roda primeiro e as suas chaves restringem a leitura da CTE.

Cada regra é aplicada apenas onde deixa a resposta inalterada. Uma condição sobre uma coluna de saída calculada, uma condição sob `OR` e um outer join não disparam um pushdown.

As instruções sem transformação de coluna são compiladas e executadas exatamente como sempre foram; a lógica de preparação só é acionada quando uma transformação é chamada.

### Escrevendo em uma tabela: comandos {: #writes }

As escritas SQL e GraphQL em uma tabela de código vão para os comandos da sua fonte. Um `@command` é associado à operação de uma tabela pelo seu tipo de entrada:

| Operação | O comando recebe |
|---|---|
| `INSERT` | `rows`: uma lista do tipo de linha da tabela |
| `UPDATE` | `keys` e `changes`: uma lista de valores da chave primária da tabela, depois um objeto com alguns dos campos do tipo de linha, cada um opcional |
| `DELETE` | `keys` |

Um valor de chave é um objeto com as colunas-chave da tabela, ou o próprio valor quando a chave é uma única coluna. A tabela precisa de uma chave primária para um update ou um delete.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

A escrita funciona como em qualquer tabela:

- Uma escrita é governada como qualquer escrita: a restrição de escrita da função nomeia as colunas que ela pode definir, e as suas regras de linha são adicionadas ao `WHERE` de um update ou de um delete.
- As linhas de um `INSERT` chegam ao comando de insert em lotes.
- Um `UPDATE` ou um `DELETE` primeiro lê as linhas que toca: uma leitura comum das colunas-chave da tabela sobre o próprio `FROM` e `WHERE` da instrução, joins incluídos, roteada como qualquer leitura. O comando é então chamado com essas chaves. Um update cujo `SET` é calculado por linha (`SET total = total * 2`) é chamado uma vez para cada conjunto distinto de mudanças.
- A contagem de afetadas é o número de linhas escritas ou de chaves dadas.
- Uma mutação GraphQL na tabela segue o mesmo caminho.
- A leitura e a chamada não formam uma transação, então uma linha pode mudar entre as duas.

Quando dois comandos servem a uma operação, marque o que ela é com `@insert <table>`, `@update <table>` ou `@delete <table>`, em que `<table>` é a função `@table` da tabela. Dois que servem sem uma tag são recusados quando você registra a tabela, e uma tag em um comando que não serve também. Uma escrita em uma tabela sem comando associado é recusada, nomeando a operação.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` e `@command(delete="orders")` são os outros dois.

### Relacionando duas tabelas: resolvers de código {: #code-resolvers }

Às vezes valores de coluna iguais não dizem quais linhas de duas tabelas pertencem uma à outra. Uma loja fica dentro de uma região, um documento se parece com outro, ou um nome quase coincide. Um resolver de código decide isso com o seu próprio algoritmo. É um `@query` que recebe a tabela de origem e a tabela de destino como seus dois parâmetros de tabela, nessa ordem, e devolve uma linha por correspondência. Cada linha carrega a chave de cada lado e qualquer outra coluna que você calcule, como um score.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

Registre a função como um comando. Depois, na página Relationships, adicione um relacionamento cujo tipo de destino seja **Code resolver**. Escolha a tabela de origem e a sua chave, a tabela de destino e a sua chave, o resolver e as colunas das suas linhas que guardam cada chave. O Provisa guarda a escolha como objetos de tipos que ele já tem:

- uma view materializada sobre a chamada do resolver, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, nomeada pelo id que você dá;
- `<id>`, um relacionamento de junção da tabela de origem para a tabela de destino por essa view. O Cypher o serve como uma aresta nomeada pelo id em maiúsculas, com as outras colunas da correspondência como suas propriedades: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. O GraphQL o serve como um campo nomeado pelo id que alcança as linhas de destino correspondentes: `stores { store_regions { name } }`. O score não é um campo GraphQL; leia-o no Cypher. A view não é um nó Cypher.

- **Pousadas.** As correspondências são mantidas como uma tabela. O Provisa as recalcula quando qualquer das tabelas muda, e no mais tardar após o intervalo de atualização. Uma view sobre uma chamada de comando conta as tabelas dadas à chamada como as suas entradas. As correspondências não podem ser calculadas a cada leitura: o Provisa executa uma chamada de comando antes de expandir as views que uma instrução lê, então uma view mantida só como SQL nunca chamaria o seu resolver.
- **Governadas.** A construção lê as duas tabelas como o administrador da organização, como faz a construção de qualquer view materializada. Uma coluna da view é visível às funções que veem as duas chaves. Seguir `<id>` lê a view e a tabela de destino sob as regras de linha e a visibilidade de colunas do próprio leitor.
- **Recusadas.** Um comando que não é um `@query` de código, não recebe exatamente duas tabelas, recebe qualquer outro argumento, ou cujas linhas não têm alguma das chaves, é recusado quando você salva o relacionamento, com o motivo.
- **Uma coisa só.** A view e o relacionamento carregam o id do conjunto, e você os altera ou aposenta apenas como um conjunto. A página Relationships oferece **Change code resolver** e **Retire code resolver** no relacionamento. Editar ou excluir qualquer um deles na sua própria página é recusado, nomeando o conjunto. Aposentar o conjunto aposenta os dois, e seus nomes continuam ocupados.

#### Mantendo as correspondências de forma incremental: `@change` {: #code-resolver-change }

Por padrão, cada atualização executa o resolver de novo e substitui todas as correspondências. Quando isso custa demais, adicione uma segunda função à mesma fonte, marcada com `@change`. O Provisa então lhe pede apenas as correspondências que mudaram desde a última execução.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

Os próprios `Store` e `Region` da função nomeiam apenas as colunas-chave que ela lê.

As quatro linhas de tag declaram o que só você sabe.

| Linha | Declara |
|---|---|
| `table=` | A tabela pousada que esta função mantém atualizada. Para um resolver de código, é o id que você deu ao conjunto. |
| `key=` | As colunas que identificam uma correspondência, separadas por vírgulas. |
| `removed=` | A coluna que é verdadeira quando uma correspondência deixa de valer. |
| `cursor=` | A coluna cujo valor ordena as mudanças. |

A função recebe as duas tabelas do resolver e mais um parâmetro, o cursor. O Provisa passa o maior valor de cursor que guardou depois da última execução bem-sucedida. Sua função devolve as correspondências que mudaram depois dele. O Provisa faz upsert de cada linha devolvida pela sua chave e exclui a chave de uma linha cuja coluna removed é verdadeira. A função nunca fica sabendo onde as correspondências são guardadas.

Na primeira execução e em toda reconstrução completa, o Provisa não passa cursor, e sua função devolve todas as correspondências. Uma só função atende os dois casos, então escreva o ramo sem cursor para devolver o resultado completo.

Ative-o no formulário do resolver de código na página Relationships. Marque **Keep matches incrementally** e defina **Whole rebuild every (seconds)**. O intervalo é obrigatório. Uma reconstrução completa corrige o que as mudanças deixaram escapar, e o Provisa não salva a configuração sem ele. Uma atualização completa da view feita por um administrador também é uma reconstrução completa.

Uma view que você mesmo define sobre um comando de código tem a mesma configuração na sua aba **Load**, como **Incremental maintenance** com o seu próprio **Whole rebuild every (seconds)**.

- **Indisponível sem `@change`.** Quando a fonte do resolver não declara nenhuma função `@change` para a tabela, a marcação fica desabilitada e o seu ícone de ajuda diz isso. Um salvamento que a liga por outra via, como a API, é recusado com o mesmo motivo.
- **Desligado significa completo.** Com a configuração desligada, cada atualização executa a função do próprio resolver e `@change` nunca é chamada.
- **Resultados recusados.** Uma atualização falha, não aplica nada e mantém o cursor antigo quando uma linha devolvida não tem uma coluna-chave, quando uma chave aparece duas vezes em um resultado ou quando um cursor devolvido é anterior ao guardado. O último erro da view nomeia a função e a falha da linha.

### De onde vem o código {: #where-the-code-comes-from }

- **Um pacote.** Um pacote npm para Node, um pacote PyPI para Python ou um módulo Go para Go, em uma versão exata (a de um módulo Go é `v1.2.0`).
- **Um repositório Git.** Um commit completo de 40 caracteres, com um subdiretório se o código não estiver no topo.
- **Um upload.** Um `.zip`, `.tgz` ou `.tar.gz` do código.
- **Uma pasta na sua máquina.** **Choose folder** compacta a pasta no seu navegador, deixando de fora `node_modules`, `.venv`, `__pycache__` e `.git`, e a envia como o arquivo da fonte. Em um navegador que consegue guardar a pasta (Chrome, Edge), **Save** a compacta e a envia de novo; outro navegador pede a pasta outra vez.
- **Um diretório no servidor.** Em uma instalação de organização única, um diretório dentro dos que o operador permite. Ele é lido onde está, então uma edição é lida pela consulta seguinte. Um servidor de muitas organizações o recusa.

Toda origem, exceto o diretório do servidor, é fixada, então a fonte executa exatamente o que foi salvo.

- **Módulo de entrada.** Quando o código Python tem mais de um módulo de nível superior, nomeie aquele por onde entrar.
- **Pacote.** O código Go é um módulo; suas funções são as de um pacote, o pacote raiz do módulo, a menos que você nomeie outro pelo seu diretório (`feeds`).
- **Abrir no VS Code.** Um diretório do servidor abre no seu VS Code instalado; uma origem Git abre no seu commit no vscode.dev. Um pacote ou um upload não tem esse link.

### Instalar dependências {: #installing-dependencies }

Código com dependências precisa de um lockfile, e cada instalação o segue exatamente. Sem um, um pacote que declara dependências é recusado, e a recusa pede que você adicione um.

| Runtime | Lockfile |
|---|---|
| Node.js | `package-lock.json` ou `npm-shrinkwrap.json` |
| Bun | `bun.lock` ou `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (com o seu `pyproject.toml`), `pylock.toml`, ou um `requirements.txt` com `--hash` em cada linha |
| Go | `go.sum` |

- **Trazido ou fornecido.** O código que traz o próprio lockfile instala a partir dele: um repositório Git, upload ou pasta que tenha um, ou um pacote npm cujo autor publicou `npm-shrinkwrap.json` (o npm nunca publica `package-lock.json`). A maioria dos pacotes npm, e os pacotes Python do PyPI, não traz nenhum, então forneça um lockfile ao lado deles.
- **Por que importa.** Sem um, duas instalações do mesmo código podem diferir, e um teste que passa hoje pode falhar amanhã por causa de uma nova versão de dependência.
- **Uma imagem construída já é fixa.** Depois que você [constrói a imagem da fonte](#running-on-a-remote-host), as suas dependências estão dentro dela. Um lockfile importa para o modo dev e para cada nova construção.
- **Sem scripts de instalação.** O npm instala com `--ignore-scripts`, e o Python instala apenas wheels, nunca construindo a partir de uma distribuição de código-fonte. O Go não executa código ao buscar módulos, e todo módulo é verificado contra o `go.sum` do código; um que ele não cobre é recusado pelo nome.
- **Seus registries.** Os pacotes vêm dos registries npm, índices PyPI, proxies de módulos Go e hosts Git da sua própria organização, informados uma vez em **Admin → Package registries**. O registry público do npm, o PyPI e o proxy público de módulos Go não precisam de entrada. Veja [Registries de pacotes](package-registries.md).
- **Em cache.** Uma instalação é guardada em cache pelo hash do conteúdo do código, então o mesmo código é instalado uma vez.

O formulário da fonte mostra um link para a seção de referência da linguagem que você escolher: Python, Node, Go, Rust ou Spark. O link abre na página Docs do aplicativo, naquela seção.

### Node {: #node }

- O código Node roda em Node.js, Bun ou Deno, o que você escolher.
- As tags ficam no JSDoc, e os tipos vêm do TypeScript.

A conta pontuada em TypeScript:

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    Cada wrapper devolve a função que recebe. O seu tipo carrega a tag, que é tudo o que as declarações guardam dela, por isso a exportação é uma `const`.

O `churnScore` em lotes em TypeScript:

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` é `@loader 100`.

### Go {: #go }

- O código Go roda como um só programa: o Provisa compila o seu pacote no seu host uma vez por versão do código, com o toolchain Go fixado (1.27.3). Um `go.mod` que pede um Go mais novo é recusado.
- As tags vão no comentário de documentação, cada uma em uma linha própria, e os tipos vêm da assinatura da função. Uma função exportada é oferecida; um método ou uma função não exportada não é.
- Uma função recebe primeiro, opcionalmente, um `context.Context`, cancelado quando a leitura termina, depois uma struct com as suas entradas, depois o contexto de leitura, um `provisa_services.ReadContext`. Cada um dos três pode ser omitido. Um campo ponteiro das entradas é uma entrada opcional; qualquer outro campo é obrigatório.
- Um campo é nomeado como o `encoding/json` o nomeia: a sua tag `json`, ou então o seu nome em Go.
- Um `@table` devolve `[]T`, `([]T, error)`, `iter.Seq[T]` ou `iter.Seq2[T, error]`. Um `@stream` devolve `iter.Seq2[T, error]`; uma linha que ele produz com um erro encerra o stream com esse erro.
- Um tipo `string` com constantes próprias é um enum delas; `time.Time` é um timestamp.
- Um `@loader` recebe o contexto de leitura e devolve `map[string][]T`, o hash de cada chave que recebeu para as linhas dessa chave, com ou sem erro. O Go não tem uma união de lista e mapa, então uma leitura que não é a de um join não dá chaves, e as linhas do loader são as de toda chave que ele responde.
- `@discover` não é oferecido para Go: ele é lido apenas de uma fonte de código Python.

A conta pontuada em Go:

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

A aba SDK registra a função com `provisa.dev/sdk/go`, um módulo comum que o seu `go.mod` requer e o `go.sum` fixa. Um registro é um `var _ =` de nível de pacote cujo valor nomeia uma função exportada de nível superior do pacote; o Provisa o lê como as tags que ele representa, seja qual for o nome dado ao import:

| Registro | Tag |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| opção `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| opção de tabela `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| opção de comando `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` é a struct de entradas, `provisa.NoInputs` quando a função não recebe nenhuma, e `R` é a linha. O Go não infere nenhum dos dois pelas restrições do SDK, então você os escreve.
- O compilador verifica a assinatura de uma função `Table`, `Stream`, `OnStart`, `OnStop` ou `Health` contra as regras da sua tag. Uma função de comando, consulta, transformação de coluna ou mudança pode receber quaisquer parâmetros, então o Provisa os verifica quando lê o código.
- Os argumentos de toda opção são constantes. Um registro que nomeia um closure, um método ou uma variável, uma opção que não é constante e uma chamada do SDK fora de um registro de nível de pacote são recusados, nomeando cada um.
- `provisa.TableRef[Row]` é uma tabela que um comando ou uma consulta recebe. Uma fonte com comentários de documentação declara o seu próprio tipo genérico `TableRef`; o Provisa reconhece qualquer um pelo nome.
- Os aliases de coluna `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` e `Json` são os tipos Go que nomeiam.
- `provisa.ReadContext` é o contexto de leitura que uma grafia do SDK recebe, o mesmo que `provisa_services.ReadContext`; o Provisa aceita qualquer um dos dois em uma função.

### Rust {: #rust }

- O código Rust é um crate de biblioteca. O Provisa compila o seu crate no seu host uma vez por versão do código, com o toolchain Rust fixado. Um `rust-version` mais novo que esse toolchain é recusado.
- As tags vão no comentário de documentação `///`, cada uma em uma linha própria, e os tipos vêm da assinatura da função. Um `pub fn` na raiz do crate é oferecido; uma função em um módulo, ou que não é `pub`, não é.
- Uma função `@table` ou `@stream` não recebe nada, ou uma struct com as suas entradas, ou o seu contexto de leitura, ou as suas entradas e depois o seu contexto de leitura. Um campo `Option` é uma entrada opcional; qualquer outro campo é obrigatório. Um comando recebe os seus parâmetros por valor, nunca emprestados.
- O contexto de leitura é uma struct que você declara e chama de `ReadContext`, com os campos do [contexto de leitura](#read-context) que você lê. O Provisa a reconhece pelo nome e lhe entrega o contexto que o serde faz dela.
- Um campo é nomeado como o serde o nomeia: `rename`, `rename_all`, `skip`, `flatten` e `default` são lidos.
- Um `@table` devolve um `Vec<T>` ou um `impl Iterator<Item = T>`. Um `@stream` devolve um iterador; um item que é um `Result` encerra o stream com o seu erro. Um `Result<T, E>` final é a forma de uma função falhar.
- Um enum de variantes unitárias é um enum dos seus nomes. O `DateTime` do chrono é um timestamp, `NaiveDate` uma data, `Decimal` do rust_decimal um numeric e `Value` do serde_json um json.
- Uma função não é `async` nem genérica.
- Um `@loader` devolve um mapa do hash de cada chave para as linhas dessa chave, um `HashMap<String, Vec<T>>` ou um `BTreeMap`. Uma leitura da tabela que não é a de um join não dá chaves, e o Provisa toma as linhas de toda chave que a função responde.
- `@discover` é lido apenas de uma fonte de código Python.

A conta pontuada em Rust:

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

A aba SDK registra a função com o crate `provisa-sdk`, uma dependência comum no seu `Cargo.toml` sem dependências próprias. Um registro é uma macro invocada na raiz do crate, nomeando um `pub fn` na raiz do crate. O Provisa o lê como as tags que ele representa:

| Registro | Tag |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| opção `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| opção de comando `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| opção de tabela `loader = true`, `loader = N` | `@loader`, `@loader N` |

- O Provisa reconhece um registro pelo seu caminho: `provisa_sdk::table!`, o nome que o seu `Cargo.toml` dá à dependência (`p = { package = "provisa-sdk", ... }` o torna `p::table!`), um `use provisa_sdk as p;` na raiz, ou um nome que um `use provisa_sdk::{table}` ou `use provisa_sdk::*` da raiz traz. O `use` de um módulo próprio não é seguido.
- O compilador verifica a assinatura de uma função `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` ou `health!` contra as regras da sua tag, e se cada opção é uma que o seu registro aceita. O seu `ReadContext` é um tipo seu, então o Provisa verifica, quando lê o código, que uma função de leitura o recebe depois das suas entradas. Uma função de comando, consulta ou mudança pode receber quaisquer parâmetros, então o Provisa os verifica quando lê o código.
- O valor de toda opção é um literal. Um registro que nomeia qualquer coisa que não seja uma função pelo seu nome, uma opção que não é um literal e uma macro do SDK invocada dentro de um módulo ou de uma função são recusados, nomeando cada um.
- Os aliases `Rows<T>`, `Batch<T>` e `Results<T>` são `Vec<T>`, e `Stream<T>` é `Box<dyn Iterator<Item = T>>`. Os aliases de coluna `Text`, `BigInt`, `Double` e `Boolean` são `String`, `i64`, `f64` e `bool`.
- O SDK não tem `TableRef` nem `ReadContext`: o host decodifica cada argumento e o contexto de leitura com o serde, e o SDK não depende do serde. Declare o seu próprio tipo genérico `TableRef` e o seu próprio `ReadContext`, como faz uma fonte com comentários de documentação; o Provisa reconhece cada um pelo nome.

## Implantação {: #deployment }

### Modo dev e workers {: #workers }

Por padrão uma fonte roda no servidor Provisa; este é o modo dev.

- O seu código roda em um processo worker próprio, um por fonte e versão do seu código em cada processo do Provisa, iniciado na primeira chamada.
- Um worker que falha derruba as chamadas em andamento, nomeando a fonte e a função. A chamada seguinte inicia um novo.
- Uma chamada é cancelada quando o prazo da sua requisição passa. O worker recebe a ordem de interrompê-la, e a requisição que espera é liberada na hora.

### Ler uma tabela {: #reading-a-table }

Como uma leitura chega à sua função depende do que mais ela lê:

- **Uma leitura apenas das tabelas de uma fonte de código** vai direto à sua função. Nada é pousado. O Provisa a chama com as entradas da leitura e o seu contexto de leitura, e aplica a instrução inteira às linhas que ela devolve.
- **Uma leitura que une outras tabelas** é do motor de federação. A tabela de uma fonte em modo dev é pousada para ele. Sua função recebe as entradas da leitura e um contexto vazio, e devolve a tabela inteira para elas, que é guardada sob essas entradas pelo TTL de cache da tabela.
- **A tabela de uma fonte construída** nesse join é lida ao vivo do seu host remoto, que o motor anexa como um catálogo Postgres. O host entrega à sua função o contexto de leitura da parte da instrução que o motor lhe envia. Ela é pousada em vez disso quando sua fonte é replicada ou com piso, quando a tabela é mantida em definitivo, quando declara um TTL de pouso acima de 0, ou em um motor que não consegue anexar um host.

De qualquer forma, visibilidade, máscaras e regras de linha se aplicam às linhas, como em qualquer tabela. Você passa argumentos como qualquer parâmetro de tabela: condições `_nf_` no SQL, argumentos de campo no GraphQL.

### Executar em um host remoto {: #running-on-a-remote-host }

Quando seu código precisa de uma máquina que não é o servidor, como uma máquina com GPU ou um host dentro de outra rede, construa sua imagem e execute-a lá. A fonte passa então ao modo construído, e suas tabelas, permissões e leitores continuam os mesmos.

**Construir a imagem.**

- Salve primeiro a fonte em modo dev, para que seu código seja lido e fixado.
- Em **Remote host** no formulário, escolha a arquitetura (Linux x86-64 ou ARM64) e para onde vai a imagem: um dos registros de contêiner da sua organização (**Admin → Container registries**), ou um download.
- O Provisa monta a imagem sozinho, sobre uma base mínima, sem daemon Docker: o código no seu hash fixado, suas dependências instaladas para aquela plataforma a partir do seu lockfile pelos seus registros de pacotes, o runtime fixado e o programa de host remoto. Nada na imagem roda enquanto ela é construída.
- A tag da imagem traz o hash do código e a versão do Provisa, e seus labels nomeiam o runtime, o hash do código e as exportações.

**Executá-la.** O formulário mostra um serviço compose para a imagem. Carregue primeiro uma imagem baixada com `docker load -i <file>`. O contêiner escuta em 7443 e guarda sua identidade no seu volume. Você escolhe a porta do host com `PROVISA_HOST_PORT`; o serviço não inicia sem ela.

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

Na primeira inicialização o contêiner imprime no log uma linha começando com `pairing code:`.

**Sua memória e seu disco.** O contêiner responde a cada instrução com um DuckDB embutido, limitado por três configurações: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` e `codesource.duckdb_spill_cap_mb`. O Provisa as entrega ao contêiner quando faz o pareamento e a cada chamada, e o contêiner guarda as últimas no seu volume de estado, de modo que fica limitado de novo após uma reinicialização. Uma instrução que precisa de mais memória faz spill para o volume de spill. O limite só vale quando você dimensiona esse volume com a cota da sua plataforma. Uma instrução que enche o volume é recusada, e a recusa nomeia `codesource.duckdb_spill_cap_mb`. Uma fonte em modo dev executa as suas instruções no próprio DuckDB do Provisa, sob a mesma memória e os mesmos threads, e faz spill no diretório de dados sem limite.

**Conectá-la.**

- No formulário, informe o host em que o Provisa alcança o contêiner, a porta que você publicou e o código de pareamento. Em uma rede Docker compartilhada ou no Kubernetes, informe o nome do contêiner ou do Service e 7443, sem nada publicado.
- O Provisa faz o pareamento com o contêiner por TLS mútuo. O código é usado uma vez; a partir daí, cada lado aceita apenas o outro.
- O Provisa verifica que o contêiner executa o código da fonte e oferece as suas exportações, e então passa a fonte ao modo construído.
- Cada processo do Provisa mantém as suas próprias 8 conexões com o host, uma para cada chamada que executa ao mesmo tempo, e disca de novo se o host deixa de responder. Enquanto ele não responde, as leituras das tabelas da fonte falham e nomeiam o host.

**Se o código mudar.**

- Um contêiner que volta executando outro código é recusado até que um steward revise o código e o fixe de novo pelo formulário.
- Para mudar o próprio código, volte a fonte ao modo dev, salve o código novo e construa de novo.

### Os serviços do Provisa {: #provisas-services }

O seu código pode importar um módulo que o Provisa sempre fornece no servidor: `provisa_services` em Python e Go, `@provisa/services` em Node.js, Bun e Deno. Nada precisa ser instalado, e ele não está em nenhum registry de pacotes. Fora do Provisa ele não existe, então os seus testes o simulam.

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

Em Go, as chamadas têm os mesmos nomes, com inicial maiúscula (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), e cada uma devolve um `error` por último. Toda chamada, exceto `ps.LLM.BaseURL`, recebe primeiro um `context.Context`: dê à sua função um `context.Context` inicial e repasse esse mesmo, porque é ele que liga a chamada à requisição que o seu código atende. O seu `go.mod` não precisa nomear o módulo. Para compilar fora do Provisa, aponte-o para o seu próprio mock com um `replace provisa_services => ./mock`; no servidor, o módulo do Provisa toma o seu lugar.

| Chamada | O que faz |
|---|---|
| `secrets.get(name)` | Um dos segredos declarados da fonte, lido agora do cofre. Veja [Segredos](#secrets). |
| `settings.get(name, default)`, `settings.all()` | As configurações da fonte, de **Settings** no formulário, que um steward pode mudar sem mudar o código. Uma ausente sem valor padrão gera um erro. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | O cache próprio da fonte, compartilhado por todos os seus workers. Um valor é qualquer coisa que o JSON comporte, até 1 MB, guardado por `ttl` segundos ou até ser substituído. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | A coleção de vetores própria da fonte, para seus próprios dados de referência. Um item tem um `id` e um `text` ou um `vector`; um texto é vetorizado por um dos modelos vetoriais da sua organização. Ela não pode buscar nas suas tabelas governadas, cujos dados só chegam ao código como parâmetros. |
| `http.get(url)`, `http.post(url, ...)` | Uma requisição que o Provisa faz pelo código, pelo proxy de saída e pelas autoridades certificadoras da implantação. O host precisa estar na lista de saída permitida, e cada requisição fica registrada na trilha de auditoria. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` em JavaScript) | O serviço de LLM do Provisa. Veja [Chamar um modelo](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | A qualidade de dados de um conjunto de dados (`domain.table` ou o id da sua tabela) ou de um produto de dados, como o metadomínio a mostra ao papel da requisição que seu código atende. Para um conjunto de dados: as tabelas de verificação que o analisam, cada uma com descrição, contrato, produto ao qual está atribuída e última execução (resultado, horário e verificações com falha), e seus perfis com a última execução de cada um. Para um produto: suas promessas, expectativas, verificações de parceiros e órfãs. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Uma linha de log, e um ponto de métrica chamado `code_source.<name>`, anexados à requisição que seu código atende. |

- Uma chamada que o serviço recusa gera um `ServiceError` que nomeia o serviço e diz por quê.
- Os serviços respondem ao código que roda no servidor Provisa. Em um host remoto toda chamada gera um erro.

#### Segredos {: #secrets }

A chave de uma API paga pertence ao cofre da sua organização, não ao código.

- Em **Secrets** no formulário da fonte, escolha os segredos da organização que o código pode ler. Em um arquivo de configuração, liste-os no mapping da fonte:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Um nome sozinho é o segredo da organização com esse nome. Para ler em vez disso uma variável de ambiente da implantação, dê a referência: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- A lista faz referência ao cofre e nunca copia um valor, então uma configuração que nomeia um segredo que ninguém guardou ainda carrega mesmo assim.

Seu código lê um segredo com `secrets.get(name)`, ou direto de `$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` é a única variável de ambiente que seu código recebe. A requisição passa pelo mesmo proxy de saída que o resto do tráfego dele, e o proxy a responde sozinho; nada mais do Provisa é alcançável assim.
- O endereço traz um token que só o worker desta fonte tem. Ele lê só os nomes que a fonte lista, e para de funcionar quando o worker para.
- Cada leitura resolve o segredo no cofre naquele momento, então um segredo rotacionado vale na leitura seguinte.
- Um nome que a fonte não lista é recusado, assim como um segredo que não pode ser resolvido. A recusa nomeia o segredo, nunca seu valor.
- Cada leitura fica registrada na trilha de auditoria da organização com a fonte, o nome e o horário. Nenhum valor é jamais gravado em um log.
- O host da API ainda precisa estar na lista de saída permitida.

#### Chamar um modelo {: #calling-a-model }

Seu código pode chamar um modelo de linguagem pelo Provisa em vez de guardar uma chave de fornecedor. `$PROVISA_SERVICES/llm/v1` é um endpoint compatível com OpenAI, então qualquer SDK da OpenAI funciona com a URL base apontada para lá. O endereço é a credencial, então a chave que o SDK pede pode ser qualquer texto.

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **Por papel.** Nomeie um modelo como `provisa:<role>` e você recebe o modelo que sua organização atribui a esse papel em **Admin → AI Models**; ele acompanha essa escolha quando um administrador a muda. Você também pode nomear um modelo diretamente quando um papel está atribuído a ele.
- **Embeddings.** `$PROVISA_SERVICES/llm/v1/embeddings` aceita qualquer um dos modelos vetoriais da sua organização.
- Qualquer outro modelo é recusado.
- A chamada sai pelos próprios fornecedores, endpoints e chaves da sua organização, e o que ela envia passa antes pelas regras de redação do Provisa.
- Streaming não é oferecido. Envie `stream: false`, que é o padrão.

## Proteções {: #safeguards }

### O sandbox {: #the-sandbox }

- Seu código roda no próprio processo worker, em um sandbox. Ele pode ler o próprio código instalado e nada mais no disco.
- Ele só alcança os hosts da lista de saída permitida da implantação, por um proxy que o Provisa executa, e nunca as portas próprias do Provisa.
- Um host que não consegue oferecer o sandbox não inicia o worker e nomeia o que falta; o código nunca roda sem confinamento. No Windows, as fontes de código são recusadas.
- Em um host remoto, a política de rede do contêiner é o limite de saída do código. A lista de saída permitida do servidor vale para o modo dev.

### Recusas {: #refusals }

Cada um destes casos é recusado, antes de o seu código rodar quando possível:

- Uma tag desconhecida ou um tipo que o Provisa não consegue mapear, com todos os problemas de uma função de uma vez.
- Uma leitura que omite um parâmetro obrigatório.
- Uma função `@table` ou `@stream` cujos parâmetros não são `(inputs, context)`, e uma declaração `@loader` que ela não pode receber.
- Uma escrita em uma tabela de código sem comando associado, um update ou um delete dela sem chave primária e dois comandos que servem a uma operação sem uma tag entre eles.
- Um pacote com dependências e sem lockfile.
- Um diretório de servidor fora dos permitidos, ou em um servidor de muitas organizações.
- Um host remoto que executa outro código que não o fixado para a fonte.
- Um segredo que a fonte não lista, um modelo que não é permitido, uma chamada de serviço que o serviço não atende.

### Medição e limites {: #metering }

- Cada chamada de modelo fica registrada para a fonte, com o modelo, seus tokens e seu custo pela entrada do modelo em **Polly model prices**, e é gravada na trilha de auditoria da organização.
- Para limitar o que uma fonte gasta, defina **LLM monthly cap** no formulário, em USD. Em um arquivo de configuração ele vai no mapping:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Uma fonte com limite só pode chamar modelos que tenham preço ali.
- Quando o gasto do mês (UTC) atinge o limite, suas chamadas são recusadas até o mês virar. Chamadas já em andamento quando o limite é atingido ainda terminam, então o mês pode acabar um pouco acima do limite.

### Governança sobre os resultados {: #governance }

- As linhas da sua função são verificadas contra as colunas da tabela.
- Visibilidade, máscaras e regras de linha então se aplicam a cada leitor, como em qualquer tabela.
- Seu código vê os dados de uma tabela governada só como os parâmetros que uma leitura lhe dá.

### Rastreamento {: #tracing }

- Cada chamada ao seu código é rastreada como parte da requisição que a provocou: a função, o seu tipo, quantos argumentos recebeu (nunca os seus valores), as linhas e os lotes que devolveu, a sua duração e a CPU do worker.
- Cada chamada de serviço é rastreada da mesma forma.
- No detalhe normal de trace, esses fatos ficam no span da requisição; no detalhe debug, cada chamada é um span próprio.
- Se o seu código usa OpenTelemetry, os seus spans se juntam ao mesmo trace.

## Referência de linguagem {: #language-reference }

A referência de cada linguagem lista toda anotação, decorator, macro e tipo que os seus resolvers podem usar, com um exemplo.

### Referência Python {: #python-reference }

Um resolver Python é um módulo cujas funções carregam tags no docstring. Não importe nada do Provisa, a menos que queira o contexto de leitura, `TableRef` ou o SDK opcional.

#### Tags

Escreva cada tag em uma linha própria dentro do docstring da função, ou use o decorator do `provisa_sdk`, que acrescenta a mesma linha ao docstring para você.

**`@table`**

A função devolve as linhas de uma tabela como qualquer iterável: uma lista, um generator ou um iterável assíncrono. As colunas vêm dos campos do tipo de retorno.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

Um `@table` cuja tabela é registrada com as tags `a`, `b` e `c` (veja [Tags em uma tabela](#table-tags)).

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

Marca uma função `@table` como loader em lotes. O Provisa a chama uma vez por lote de chaves de join e passa as chaves no contexto de leitura. Com `@loader N`, cada lote tem no máximo `N` chaves.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

A função é um generator. Cada linha é entregue à medida que é produzida, nas superfícies que servem subscriptions.

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

A função roda como uma mutação.

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Associa um comando a um tipo de escrita SQL em `TABLE`. Use quando dois comandos servem à mesma assinatura de escrita e o Provisa precisa saber qual é qual.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

Um comando cujo tipo é `query`. Usado para resolvers de código e para comandos que devolvem linhas.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

Uma transformação de colunas em lote. Cada parâmetro é uma coluna de entrada (uma lista de valores na ordem das linhas) e a função devolve um objeto de resultado por linha de entrada.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Marca a função que mantém atualizada, de forma incremental, a tabela pousada de um resolver de código. Cada argumento vai na sua própria linha de tag.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

Chamada uma vez quando o código inicia. Não recebe nada, ou um mapeamento dos valores de configuração da fonte.

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

Chamada uma vez quando o código para. Não recebe nada.

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

Devolve o status do código como texto. Chamada periodicamente para verificar o worker.

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

Declara um valor de configuração de que o código precisa. Quem adiciona a fonte o preenche. Empilhe um por valor. Com `:secret`, o valor é tratado como credencial e nunca é mostrado na UI.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

Uma única função cujo valor de retorno (um `provisa_services.Discovered`) gera tabelas, consultas e comandos no momento da leitura. Os itens gerados compartilham uma função de tratamento por tipo.

O SDK não tem decorator `@discover`: escreva-o no docstring. `@discover` está disponível apenas em Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Tipos de parâmetro

| Parâmetro | Tipo | Notas |
|---|---|---|
| Entradas | Dataclass, `TypedDict`, `NamedTuple`, modelo Pydantic ou qualquer classe com campos anotados | Cada campo é um parâmetro da tabela. Um campo sem padrão é obrigatório. |
| Contexto de leitura | `provisa_services.ReadContext` | Carrega `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argumento de tabela | `provisa_services.TableRef[Row]` | Somente para `@command` e `@query`. Os campos do tipo de linha declaram as colunas de entrada. |

#### Tipos de coluna

| Tipo Python | Tipo de coluna |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (somente campo único) | json |

#### Aliases de tipos de resultado

Estes vêm do `provisa_sdk`; cada um é um alias do seu equivalente padrão em Python.

| Alias | Expande para | Uso |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | Tipo de retorno de `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | Tipo de retorno assíncrono de `@table` |
| `Stream[R]` | `Iterator[R]` | Tipo de retorno de `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | Tipo de retorno assíncrono de `@stream` |
| `Batch[T]` | `list[T]` | Tipo de parâmetro de `@columns` |
| `Results[R]` | `list[R]` | Tipo de retorno de `@columns` |

---

### Referência Node {: #node-reference }

Um resolver Node é um bundle TypeScript. As tags vão em comentários JSDoc; os tipos vêm do TypeScript. O pacote opcional `@provisa/sdk` envolve cada função com um tipo marcado, de modo que o seu verificador de tipos possa cobrar dela as regras da sua tag antes de o Provisa ler o código.

#### Tags

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` é `@loader 50`.

**`@stream`**

A função é um generator assíncrono.

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Escreva cada linha no comentário JSDoc. Sem wrapper do SDK.

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

A função não recebe nada, ou recebe os valores de configuração: os valores que as suas tags `@requires` nomeiam.

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

O Node lê toda tag que o Python lê, exceto `@discover`, que é lido apenas de uma fonte de código Python.

#### Tipos de parâmetro

| Parâmetro | Tipo | Notas |
|---|---|---|
| Entradas | Qualquer interface ou alias de tipo TypeScript | Cada propriedade é um parâmetro da tabela. Uma propriedade opcional (`?`) ou com padrão pode ser omitida. |
| Contexto de leitura | `ReadContext` de `@provisa/services` | Carrega `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argumento de tabela | `TableRef<Row>` de `@provisa/services` | Somente para `@command` e `@query`. |

#### Aliases de tipos de coluna

Estes vêm do `@provisa/sdk`; cada um é um alias do seu equivalente em TypeScript.

| Alias | Tipo TypeScript | Tipo de coluna |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Aliases de tipos de resultado

| Alias | Expande para | Uso |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | Tipo de retorno de `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | Tipo de retorno assíncrono de `@table` |
| `Batch<T>` | `T[]` | Tipo de parâmetro de `@columns` |

---

### Referência Go {: #go-reference }

Um resolver Go é um pacote. As tags vão no comentário de documentação; os tipos vêm da assinatura da função. As funções exportadas de nível superior são oferecidas; métodos e funções não exportadas não são. O módulo opcional `provisa.dev/sdk/go` registra as funções com as suas tags para que o compilador possa verificar as assinaturas em tempo de construção.

Uma função que recebe um `provisa_services.ReadContext` (ou o `provisa.ReadContext` do SDK) depois da sua struct de entradas recebe o contexto de leitura. O Go não oferece `@discover`.

#### Tags

**`@table`**

Uma função `@table` recebe primeiro, opcionalmente, um `context.Context`, depois a sua struct de entradas e o seu contexto de leitura, cada um omitido ou não; ela devolve `[]T`, `([]T, error)`, `iter.Seq[T]` ou `iter.Seq2[T, error]`.

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

Um `@table` cuja tabela é registrada com as tags `a`, `b` e `c` (veja [Tags em uma tabela](#table-tags)).

=== "Doc comment"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

Um `@loader` é um `@table` que recebe o contexto de leitura, cujas `Keys` são as chaves do join, o hash de cada chave para as suas entradas. Ele devolve `map[string][]T`, cada hash para as linhas dessa chave. Com `@loader N`, cada lote tem no máximo `N` chaves.

=== "Doc comment"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

Uma função `@stream` devolve `iter.Seq2[T, error]`. Um item produzido com um erro não nulo encerra o stream.

=== "Doc comment"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Doc comment"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` e `@delete` são escritos da mesma forma, com `provisa.Update` e `provisa.Delete`.

=== "Doc comment"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Doc comment"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Doc comment"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Doc comment"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Não oferecido para Go: `@discover` é lido apenas de uma fonte de código Python, e uma função Go marcada com ele é recusada pelo nome.

#### Nomes de campos

Os campos são nomeados como o `encoding/json` os nomeia: a tag de struct `json`, ou o nome do campo Go quando não há nenhuma. Um tipo `string` com constantes nomeadas é um enum desses valores. `time.Time` é um timestamp.

#### Aliases de tipos de coluna

Estes vêm do `provisa.dev/sdk/go`.

| Alias | Tipo Go | Tipo de coluna |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Tipos especiais

`provisa.NoInputs` representa `I` quando uma função `Table` ou `Stream` não recebe struct de entradas. `provisa_services.ReadContext`, ou `provisa.ReadContext` em uma grafia do SDK, é o contexto de leitura. `provisa.TableRef[Row]` é o tipo de um argumento de tabela governada; uma fonte com comentários de documentação declara o seu próprio tipo genérico `TableRef`, que o Provisa também reconhece pelo nome.

---

### Referência Rust {: #rust-reference }

Um resolver Rust é um crate de biblioteca. As tags vão em comentários de documentação `///`; os tipos vêm da assinatura da função. Somente itens `pub fn` na raiz do crate são oferecidos. O crate opcional `provisa-sdk` registra as funções com as suas tags como constantes de tempo de compilação, e o compilador cobra de cada função a forma da sua tag.

As funções Rust não são `async` nem genéricas. O Rust lê toda tag que o Python lê, exceto `@discover`, que é lido apenas de uma fonte de código Python.

#### Tags

Escreva cada tag em uma linha própria do comentário de documentação da função, ou registre a função com uma macro do SDK na raiz do crate.

**`@table`**

A função devolve as linhas de uma tabela: um `Vec<T>`, um `impl Iterator<Item = T>`, ou qualquer um dos dois dentro de um `Result`. Ela não recebe nada, ou a sua struct de entradas, ou o seu contexto de leitura, ou a sua struct de entradas e depois o seu contexto de leitura.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

Marca uma função `@table` como loader em lotes. O Provisa a chama uma vez por lote de chaves de join e passa as chaves em `keys` do contexto de leitura, o hash de cada chave para a chave. Com `@loader N`, cada lote tem no máximo `N` chaves.

Um loader Rust devolve um mapa do hash de cada chave para as linhas dessa chave, um `HashMap<String, Vec<T>>` ou um `BTreeMap`. Uma leitura da tabela que não é a de um join não dá chaves; a função responde às suas próprias entradas sob uma chave qualquer, e o Provisa toma as linhas de toda chave.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

A função devolve um iterador, e cada linha é entregue à medida que é produzida, nas superfícies que servem subscriptions. Um item `Result<T, E>` encerra o stream com o seu erro. Ela recebe o que uma função `@table` recebe.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

Um comando recebe os seus parâmetros por valor, cada um decodificado com o serde. Um `Result` final é a forma de ele falhar.

=== "Doc comment"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Associa um `@command` a uma tabela do código como o insert, update ou delete dessa tabela.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

Um comando cujo tipo é uma consulta. Um parâmetro do tipo `TableRef<Row>` recebe uma tabela governada, com colunas que são os campos de `Row`. Declare `TableRef` no seu crate; o Provisa o reconhece pelo nome.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

Uma transformação de colunas em lote: cada parâmetro são os valores de uma coluna de entrada, um `Vec`, e o resultado contém uma linha por linha de entrada.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

A função que mantém atualizada a tabela pousada `T`, dado o cursor da sua última execução. Cada argumento vai em uma linha `@change` própria.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

Chamada uma vez quando o código inicia, com nada ou com os valores de configuração como um único mapa de nome para valor.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

Chamada uma vez quando o código para. Não recebe nada.

=== "Doc comment"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

Devolve o status do código como texto. `ok` ou `healthy` é saudável; qualquer outro texto diz o que está errado.

=== "Doc comment"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

Declara um valor de configuração de que o código precisa, ou um segredo. No SDK, `requires` e `secret` são opções de qualquer registro, exceto `on_stop!` e `health!`.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### Tipos de parâmetro

| Parâmetro | Tipo | Notas |
|---|---|---|
| Entradas | Uma struct que deriva `Deserialize` | Para `@table` e `@stream`. Cada campo é um parâmetro da tabela; um campo `Option` é opcional. |
| Contexto de leitura | Uma struct que o código declara e chama de `ReadContext` | Para `@table` e `@stream`, depois das entradas. Declare os campos que você lê entre `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argumento de tabela | Uma struct genérica que o código declara e chama de `TableRef<Row>` | Somente para `@command` e `@query`. Os campos do tipo de linha declaram as colunas de entrada. |
| Parâmetro de comando | Qualquer tipo que o serde decodifica, recebido por valor | Nunca emprestado. |

#### Nomes de campos

Os campos são nomeados como o serde os nomeia: `rename`, `rename_all`, `skip`, `flatten` e `default` são todos lidos. Um enum de variantes unitárias vira um enum dos nomes das suas variantes (ou dos seus valores `rename`).

#### Aliases de tipos de coluna

Estes vêm do `provisa-sdk`.

| Alias | Tipo Rust | Tipo de coluna |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Para colunas timestamp, date, numeric e json: use `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` e `serde_json::Value` diretamente.

#### Aliases de tipos de resultado e de stream

| Alias | Expande para | Uso |
|---|---|---|
| `Rows<T>` | `Vec<T>` | Tipo de retorno de `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | Tipo de retorno de `@stream` |
| `Batch<T>` | `Vec<T>` | Tipo de parâmetro de `@columns` |
| `Results<T>` | `Vec<T>` | Tipo de retorno de `@columns` |

O SDK não depende do serde, então não declara `TableRef` nem `ReadContext`. Declare cada um no seu crate; o Provisa os reconhece pelo nome.

---

### Referência Spark {: #spark-reference }

Uma fonte Spark não tem script. É uma conexão com um cluster, e o que o cluster guarda é servido a partir do seu catálogo. A lógica que o cluster não guarda é uma fonte de código Python comum: suas funções abrem a sessão de uma fonte Spark pelo nome da fonte e rodam no cluster dessa fonte.

A fonte de código Python precisa do cliente Spark Connect entre as suas próprias dependências: `pyspark-client`, na versão do Spark do cluster. O PyPI o distribui apenas como sdist, e uma fonte de código instala apenas wheels, então inclua o seu wheel com o código, nomeado por caminho e hash no `requirements.txt` do código, ou sirva o wheel a partir do índice de pacotes da organização. O worker alcança o cluster pelo seu proxy de egresso, então o host do cluster precisa estar na lista de permissões de egresso ([o sandbox](#the-sandbox)), como qualquer endereço que o código chama.

#### Abrindo uma sessão

`provisa_services.spark.session(name)` devolve uma `SparkSession` no cluster da fonte Spark `name`: o cluster próprio da fonte, ou o cluster Spark padrão da organização quando a fonte não nomeia nenhum, com a sua credencial armazenada. O Provisa registra cada sessão aberta na trilha de auditoria da organização.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### Tabelas governadas no cluster

Um `@query` pode receber tabelas governadas do Provisa como parâmetros `TableRef`. `provisa_services.spark.dataframe(session, table)` lê a tabela por Arrow Flight SQL como a função que chama e entrega as suas linhas à sessão como um `DataFrame`, de modo que o cluster vê apenas as linhas e colunas que essa função pode ler.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### Chamadas

| Chamada | O que ela entrega |
|---|---|
| `provisa_services.spark.session(name)` | Uma `SparkSession` no cluster da fonte Spark `name`, com a sua credencial armazenada. |
| `provisa_services.spark.dataframe(session, table)` | Um argumento `TableRef` governado como um `DataFrame` nessa sessão, lido por Arrow Flight SQL como a função que chama. |

#### Tipos de coluna

Aplicam-se os mesmos mapeamentos de tipo do Python que em qualquer resolver Python. Veja a tabela de tipos de coluna da [referência Python](#python-reference).
