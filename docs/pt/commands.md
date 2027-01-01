# Commands

Um comando é uma função registrada e governada que coloca a computação externa sob a governança, a auditoria e a linhagem do Provisa. O motor de federação trata SQL nativamente. Um comando cobre a computação que SQL não consegue expressar, como um microsserviço de enriquecimento, um modelo Python, um script shell ou uma stored procedure nativa do banco. Você o registra uma vez, e toda superfície de cliente (GraphQL, SQL via pgwire, REST, Arrow Flight, gRPC, Bolt/Cypher) pode invocá-lo com governança idêntica.

Os comandos são uma das formas de escrever lógica de negócio no Provisa. Veja [Lógica de negócio no Provisa](business-logic.md).

Um comando é um **RPC governado**. Suas entradas e saídas são declaradas, tipadas, validadas, rastreadas e ligadas à linhagem. Um passo de ETL improvisado, uma chamada curl sem governança ou um subprocesso não têm nada disso.

Todo comando devolve um conjunto de dados: uma lista de linhas tipadas. As linhas de uma mutação descrevem o que mudou. Um comando declarado sem colunas de saída devolve um conjunto de dados vazio.

## Tipos de implementação {: #implementation-kinds }

Estes são os valores de `impl_kind` que você registra com mais frequência:

| `impl_kind` | Transporte |
| --- | --- |
| `source_procedure` | Procedimento armazenado nativo em uma fonte registrada |
| `source_operation` | Uma operação de escrita de uma fonte OpenAPI, GraphQL remota ou gRPC, repassada como está (veja [Operação de escrita de uma fonte remota](#a-remote-sources-write-operation)) |
| `source_query` | A linguagem de consulta própria da fonte: um pipeline de agregação do MongoDB, ou SQL nativo em uma fonte relacional (veja [SQL nativo em uma fonte relacional](#native-sql-on-a-relational-source)) |
| `script` | Subprocesso local alimentado com JSON no stdin, lê JSON do stdout |
| `http` | Endpoint HTTP/S; corpo de requisição JSON, resposta JSON |
| `grpc` | gRPC unário; ponte JSON sem proto |
| `python` | Callable Python em processo (`module:attr`) |

`script` e `python` são código de host. Rodam no próprio host do servidor, e uma implantação só os permite quando seu operador liga o código de host (veja [Código de host](#host-code)).

O endereçamento (o `name` no catálogo e o `function_name`) é desacoplado do `binding` (transporte e localização). Troque o binding e a governança, a linhagem e os contratos com quem chama o comando permanecem inalterados.

## Tipos de argumento {: #argument-kinds }

Cada argumento declara um `arg_kind`:

| `arg_kind` | Comportamento |
| --- | --- |
| `column_value` | Escalar; passado diretamente no payload da requisição |
| `table_ref` | Preguiçoso; o Provisa passa o nome da tabela; o serviço busca os dados |
| `result_set` | Ansioso; o Provisa lê a relação e envia suas linhas |

Comandos `http` e `grpc` **devem** declarar ao menos um argumento `table_ref` ou `result_set`.

Um argumento de relação dado como tabela a nomeia pelo seu nome lógico, o `schema.table` pelo qual uma instrução SQL a lê (por exemplo `pet_store.pets`). Uma tabela `result_set` é lida pelo pipeline governado como a função que faz a chamada, de modo que os filtros de linha, as máscaras e a visibilidade de colunas dessa função se aplicam, e somente as colunas declaradas do argumento são lidas. Uma referência física `source.schema.table`, ou qualquer nome pelo qual o SQL não serve nenhuma tabela, é recusada com HTTP 400 indicando a forma esperada. Um `result_set` também pode ser dado como uma consulta, executada da mesma forma, ou como um array JSON de linhas.

O `@command` ou `@query` de uma fonte de código lê um `table_ref` por conta própria. A referência que ele recebe contém o nome da tabela, suas colunas declaradas, `connection` (uma conexão PostgreSQL: `host`, `port`, `user`, `password`, `database`, `sslmode`) e `sql`, a instrução que lê essas colunas. A senha é um token emitido para esta única chamada e vinculado à função que chama, de modo que a tabela é lida pelo pipeline governado como essa função e uma coluna que a função não pode ver não está disponível. A conexão vai para o listener de tokens emitidos, `server.minted_pgwire_port`, que não aceita mais nada; é a única porta do Provisa que o sandbox de uma fonte de código pode alcançar, e a um host remoto, como um cluster Spark, é dado o endereço `server.hostname`. Uma fonte Go declara esses campos na sua própria struct `TableRef`.
Um comando externo que recebesse apenas argumentos escalares seria invocado uma vez por linha, o que derrota o batching. O dispatcher rejeita esta configuração no momento da chamada (422).

Um argumento pode declarar um `default`. Uma chamada em qualquer superfície pode deixar esse argumento de fora, e ele assume o padrão; um argumento sem padrão é obrigatório, e uma chamada que o omite é recusada, nomeando-o. O padrão é verificado contra o tipo do argumento quando o comando é salvo.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

Um comando que retorna um conjunto (declarado via `output_columns` e `return_schema`) é uma função com valor de tabela. Use-o em uma cláusula `FROM` ou em um `JOIN`.

## Chamando comandos {: #calling-commands }

Os exemplos abaixo usam `label_pets` e `random_python_set`, dois comandos `python` da demo. `random_python_set` recebe argumentos primitivos e devolve linhas fabricadas. `label_pets` recebe um argumento `result_set` (uma relação de pets) mais argumentos escalares opcionais, e devolve colunas derivadas.

### 1. Somente argumentos primitivos {: #1-primitive-arguments-only }

Passe um literal SQL onde um comando espera um escalar. O Provisa o lê como o PostgreSQL lê um literal de tipo desconhecido: pela função de entrada do próprio parâmetro declarado. `random_python_set('10')` lê `'10'` como um inteiro, a conversão que `SELECT '10'::integer` faz. O literal `'5.5'` passado a um parâmetro `double` vira o float `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

Um literal que não pode ser convertido levanta um erro com o código de erro do PostgreSQL:

| SQLSTATE | Significado | Exemplo |
| --- | --- | --- |
| `22P02` | Sintaxe de entrada inválida para o tipo | `random_python_set('abc')` → não é um inteiro |
| `22003` | Valor fora do intervalo do tipo | `random_python_set('99999999999')` → grande demais para `integer` |
| `22008` | Valor de campo de data/hora fora do intervalo | um comando de data chamado com `'2026-13-01'` |

Valores que não são literais, como uma string Cypher ou um `TRUE` do SQL, são verificados como estão contra o tipo declarado.

### 2. Um argumento de conjunto de dados {: #2-one-dataset-argument }

Um argumento `result_set` aceita três formas, e todas elas leem apenas as colunas declaradas do argumento e aplicam a segurança em nível de linha e as máscaras de coluna da função que chama.

O Provisa lê a relação inteira, até o limite rígido de linhas de quem chama. Para funções com um limite `max_rows`, esse limite se aplica; para funções sem um, aplica-se o limite padrão do servidor. Uma relação que excede o limite é recusada antes de o comando rodar.

**Nome lógico servido.** O nome deve ser `schema.table`, o nome pelo qual o SQL a lê no modelo servido. Nomes físicos de três partes (`source.schema.table`) são recusados.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**Texto de consulta.** Qualquer expressão `SELECT`, `WITH` ou `VALUES` funciona. A consulta roda pelo mesmo pipeline governado, como a função que chama. Se nenhuma função está vinculada à chamada, passar uma consulta falha com `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**Linhas JSON.** Passe um array JSON de objetos de linha quando os dados já estão em memória ou chegam de uma fonte externa.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

As mesmas três formas funcionam em GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight e MCP. Passe o valor como string sob o nome do argumento.

Um argumento `table_ref` funciona de outro modo: aceita apenas um nome `schema.table`. O Provisa passa esse nome (mais um token emitido e os detalhes de conexão) ao callable, que busca os dados por conta própria. Passar uma string de consulta ou um array JSON a um argumento `table_ref` falha com `functions.table_ref_not_a_table`.

### Compondo uma consulta como argumento de conjunto de dados {: #composing-a-query-as-a-dataset-argument }

Uma chamada de comando também funciona como o valor em forma de consulta de um argumento `result_set`. A consulta interna roda primeiro; suas linhas são passadas como um `result_set` materializado ao comando externo.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

Cada comando passa pela sua própria verificação do contrato de E/S. O resultado da consulta interna vira um dict `{"kind": "result_set", "columns": [...], "rows": [...]}` que o comando externo recebe como seu argumento `input`.

### 3. Vários argumentos de conjunto de dados {: #3-multiple-dataset-arguments }

Quando um comando declara mais de um argumento `result_set`, cada um chega no payload Python sob o seu próprio nome. A função os lê de forma independente e pode uni-los ou mesclá-los como precisar.

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

Registrado com dois argumentos `result_set`:

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

Chame-o com duas referências de tabela, uma por argumento:

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

No GraphQL e no REST, passe cada argumento pelo nome:

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. Um conjunto de dados mais argumentos primitivos {: #4-a-dataset-plus-primitive-arguments }

Misture argumentos `result_set` e `column_value` livremente. O Provisa prepara cada argumento do tipo relação materializando ou referenciando a tabela nomeada, e depois passa os escalares sem alteração.

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

A chamada SQL passa a tabela como primeiro argumento e os escalares como literais tipados depois dela:

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

Deixe de fora os argumentos que têm padrão e eles assumem seus valores declarados:

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. O argumento de sessão {: #5-the-session-argument }

Comandos Python recebem um segundo argumento junto com o payload: um objeto de sessão que carrega o contexto da invocação. Use-o para marcar as linhas de saída com o id de trace, ramificar conforme a função que chama, ou gravar informações de auditoria que se ligam de volta ao trace da invocação.

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

O objeto de sessão tem quatro campos:

| Campo | Tipo | Descrição |
| --- | --- | --- |
| `correlation_id` | `str` | O id de trace da invocação. As linhas de auditoria se ligam de volta a ele. |
| `identity` | `str` | `"definer"` ou `"invoker"`: sob qual identidade a chamada roda. |
| `role_id` | `str \| None` | O id da função que chama. |
| `token` | `str` | Um token de vida curta para a sessão pgwire emitida. |

A sessão é somente leitura. Você não pode alterar a sua função nem o seu token de dentro do comando.

## O contrato de conjunto de dados {: #the-dataset-contract }

Cada argumento `table_ref` ou `result_set` pode declarar um **contrato de colunas de entrada**: uma lista ordenada e tipada em IR de colunas em `FunctionArgument.columns`. O próprio comando declara um **contrato de colunas de saída** em `Function.output_columns`.

Ambos os contratos são validados de forma fail-loud em toda invocação:

- **Entrada (somente result_set):** após a materialização, o Provisa valida as linhas contra as colunas declaradas. Campos extras, campos faltantes e tipos errados levantam todos HTTP 422.

- **Saída:** as linhas retornadas pelo comando são validadas contra `output_columns` antes de chegarem a quem chamou.
- **Projeção estreita:** quando um contrato de entrada é declarado, a leitura de uma tabela projeta **somente essas colunas** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`) em vez de `SELECT *`.

### O vocabulário de tipos IR {: #the-ir-type-vocabulary }

Os tipos de coluna dos contratos usam os nomes de tipo IR canônicos:

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

Aliases comuns são resolvidos automaticamente (`varchar` → `text`, `int4` → `integer`, `jsonb` → `json`, etc.).

`return_schema` é a **projeção GraphQL** de `output_columns`. A fonte da verdade é `output_columns`, então declare-o para validação e linhagem, e acrescente `return_schema` para gerar os tipos GraphQL.

## Escrevendo um comando {: #authoring-a-command }

### Arquivo de configuração {: #config-file }

Este exemplo é um comando `python`, então só carrega onde o código de host é permitido (veja [Código de host](#host-code)).

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

A variante gRPC (`enrich_grpc_set`) segue o mesmo padrão, mas especifica `impl_kind: grpc` e um `binding` com as chaves `target` e `method` em vez de `callable`:

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### O que um comando diz de si mesmo {: #command-hints }

Quem chama muitas vezes quer saber como é um comando antes de chamá-lo, sobretudo quando é um modelo de IA. Você pode declarar quatro coisas, cada uma `true` ou `false`:

| Indicação | Significado quando verdadeira |
|---|---|
| `deterministic` | A mesma entrada dá a mesma resposta |
| `idempotent` | Chamá-lo duas vezes não faz mais do que chamá-lo uma vez |
| `reversible` | O que ele muda pode ser desfeito |
| `reaches_outside` | Ele chama um serviço que o Provisa não opera |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

Uma indicação omitida é lida como não declarada. As indicações só informam quem chama. Nenhum direito ou aprovação depende de uma. Clientes MCP recebem `idempotent`, `reversible` e `reaches_outside` como anotações de ferramenta. No SQL, as quatro são colunas de `meta.tracked_functions` e `meta.tracked_webhooks`.

Um [agente](define-an-agent.md) chamado como comando nunca declara `deterministic`. O Provisa deduz isso dos passos do agente.

O Provisa acrescenta o que consegue ver por si. Ele sabe se o comando grava e se um modelo foi usado nele, e as chamadas anteriores dão o tempo e o custo habituais. Você vê os dois tipos juntos na página Commands.

### UI de administração {: #admin-ui }

O formulário de comando em **Settings → Commands** inclui um editor de colunas de entrada por conjunto de dados (uma linha por coluna declarada, com um seletor de tipo IR) e um editor de colunas de saída. Salve o formulário para registrar ou atualizar o comando sem recarregar a configuração.

## Composição inline {: #inline-composition }

Os comandos podem aparecer **dentro** de uma instrução SQL maior, onde você os une, usa em subconsultas ou projeta; `SELECT * FROM fn(args)` é apenas a forma mais simples. A operação de escrita de uma fonte remota é a exceção, porque é chamada sozinha (veja [Por que não pode ser composta](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

Antes de a governança, a validação ou o roteamento rodarem, o pipeline detecta as chamadas de comandos registrados, executa cada uma pelo executor governado compartilhado (de modo que o contrato de E/S e o modelo de identidade se apliquem exatamente como em uma chamada direta) e reescreve o ponto da chamada como uma relação local tipada.

A substituição se adapta ao tamanho: até 1.000 linhas, o resultado entra inline como uma lista `VALUES` tipada; acima desse limite, ele é registrado como uma relação local nomeada no motor.

Uma instrução localizada é roteada normalmente. Consultas de fonte única ficam na fonte; apenas as consultas realmente entre fontes vão para o motor de federação.

## Operação de escrita de uma fonte remota {: #a-remote-sources-write-operation }

Uma fonte OpenAPI, GraphQL remota ou gRPC oferece operações de escrita. Registrar uma como comando a torna chamável, governada e auditada a partir de toda superfície. Adicionar a fonte não registra nenhuma delas; você registra as que quiser, uma de cada vez, como registra tabelas.

O que uma fonte oferece:

| Tipo de fonte | Operações oferecidas | Nome da operação |
| --- | --- | --- |
| `openapi` | Toda operação que não seja GET na especificação | O `operationId` |
| `graphql_remote` | Todo campo do tipo `Mutation` remoto | O nome do campo |
| `grpc_remote` | Todo método classificado como mutação | `Service.Method` |

### Registrar uma {: #register-one }

1. Abra **Model → Commands** e adicione um comando.
2. Escolha a fonte remota. O formulário passa a um seletor de operação, que lista o que a fonte oferece.
3. Escolha a operação, um domínio e as funções que podem chamá-la.
4. Opcionalmente, ative **Requires approval** e escolha a **Writes table**.

Pela API GraphQL de administração, `availableFunctions(sourceId, schemaName)` lista as operações. O nome do esquema é `openapi`, `graphql` ou `grpc_remote`, conforme o tipo da fonte.

Todo o resto decorre da operação, seja o que for que o formulário envie. O Provisa sobrescreve estes campos:

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

Todo argumento é tipado como `json`. Os argumentos da operação são os seus parâmetros de caminho OpenAPI (mais `body` quando a operação recebe um corpo de requisição), os argumentos da sua mutação GraphQL ou os campos da sua requisição gRPC. Uma operação que a fonte não oferece é recusada com 422, `functions.operation_not_offered`.

### Chamando {: #calling-it }

O Provisa não molda, não tipa nem verifica a entrada. Cada argumento vai ao remoto sem alteração, com a credencial da fonte, e a resposta do remoto volta sem alteração. O Provisa governa quem pode chamar, em qual domínio, se é necessária aprovação, e registra a chamada.

Como o remoto recebe os argumentos:

- **OpenAPI.** Os parâmetros de caminho preenchem o template do caminho. `body` é o corpo JSON da requisição. Todo outro argumento vai na query string.
- **GraphQL.** Os argumentos são enviados como variáveis tipadas, cada uma declarada com o tipo que o esquema remoto lhe dá. A mutação pede de volta os campos escalares e enum da resposta, e os dos objetos dentro dela até dois níveis.
- **gRPC.** Os argumentos viram a mensagem de requisição do `Service.Method`.

A resposta são as linhas do comando: um objeto é uma linha, uma lista de objetos são as suas linhas, qualquer outra coisa é uma linha `{"result": ...}`.

No GraphQL, o comando é um campo de mutação e sua resposta é o escalar JSON.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

Nas superfícies SQL (pgwire e as outras que passam SQL), escreva cada argumento como um literal JSON em uma string. `'{"title": "x"}'` é um objeto, `'"text"'` uma string, `'3'` um número. Um literal que não é JSON válido falha com 422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

No REST, envie por POST um objeto JSON de argumentos para `/data/rest/{domain}/commands/{command}`. Um argumento `json` é documentado na especificação gerada como qualquer valor.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### Recusas {: #refusals }

A recusa do remoto volta como o remoto a declarou.

| Remoto | O Provisa responde |
| --- | --- |
| Recusa a chamada (HTTP 4xx, `errors` do GraphQL, uma chamada gRPC recusada) | 422, `functions.remote_refused`, com `remote_status` e `answer` |
| Falha (HTTP 5xx) | 502, `functions.remote_refused` |

Se a credencial da fonte pode executar a operação é algo que o remoto decide, quando a operação é chamada. O Provisa não consegue testar uma escrita no registro sem executá-la.

### Aprovação {: #approval }

Ative **Requires approval** e cada chamada é submetida ao hook de aprovação da implantação antes de rodar. Ela só roda quando o hook aprova.

- Nenhum hook configurado: 403, `functions.approval_unavailable`.
- O hook nega: 403, `functions.approval_denied`, com o motivo do hook.

O hook recebe quem chama, a função, o nome do comando e seus argumentos. Veja [Hook de aprovação ABAC](security.md#abac-approval-hook). O indicador é armazenado como `Function.requires_approval`, e a verificação se aplica a qualquer comando que o defina.

### Escreve na tabela {: #writes-table }

Escolha em **Writes table** a tabela em que a operação escreve, como `schema.table`. Ela precisa ser uma tabela registrada da própria fonte do comando, ou o salvamento é recusado com 422, `actions.written_table_not_registered`. A configuração é opcional.

Depois de cada chamada que o remoto aceita, o Provisa a trata como uma escrita nessa tabela. Ele descarta as respostas em cache da tabela, marca como desatualizadas as views materializadas sobre ela, emite o evento de mudança, executa os comandos que rodam quando ela muda e recarrega a tabela quando ela é mantida quente.

Quando a tabela é lida a partir da sua réplica de tabela inteira (as configurações do operador a colocam lá, ou o motor não consegue ler a fonte no lugar), uma construção da réplica é solicitada depois da chamada, com o motivo `write`. Os leitores mantêm a réplica antiga até que a nova a substitua. Uma tabela replicada linha a linha, ou com uma coluna de parâmetro, não tem réplica inteira para reconstruir.

### Por que não pode ser composta {: #why-it-cannot-be-composed }

Uma operação de escrita é uma ação. Ela não transforma dados, e uma view ou view materializada que a contivesse executaria a escrita toda vez que fosse lida ou atualizada. Por isso a chamada é feita sozinha. `SELECT * FROM create_issue(...)` sozinho a executa, e a mesma chamada dentro de uma instrução maior é recusada onde quer que esteja, seja em um join, uma subconsulta ou uma projeção.

Uma view ou view materializada cuja definição chama uma delas é recusada quando é salva. Uma definição que não pode ser analisada também é recusada enquanto qualquer operação de escrita estiver registrada, já que não se pode mostrar que ela não chama nenhuma.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

Uma operação de fonte também não é um nó de linhagem. A linhagem é lida do SQL das views e das consultas, onde um comando aparece como nó, e nenhuma definição salva pode chamar uma operação de fonte.

## SQL nativo em uma fonte relacional {: #native-sql-on-a-relational-source }

Um comando `source_query` em uma fonte relacional contém SQL escrito no dialeto da própria fonte. Ele roda diretamente na fonte, pela conexão que o Provisa já mantém para ela. O motor de federação nunca vê o texto, nem a camada semântica. Use-o quando o trabalho pertence ao SQL da própria fonte, como uma escrita em várias etapas ou uma extensão do fornecedor.

O binding guarda o texto como `sql`. Pode ser uma instrução ou várias, separadas por ponto e vírgula:

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

Na UI de administração, escolha **Native SQL (relational source)** como implementação, depois a fonte e o SQL.

### Argumentos {: #arguments }

Escreva um argumento como `{{name}}`, como em um comando de pipeline e em um comando de instrução. Cada chamada converte o valor para o tipo declarado do argumento e o envia ao banco de dados como parâmetro vinculado. Um valor nunca é escrito no texto SQL, então `it's; DROP TABLE public.orders; --` é armazenado como essa string. Você pode usar um argumento quantas vezes quiser; toda ocorrência vincula o mesmo valor.

### Uma transação {: #one-transaction }

As instruções rodam em ordem, em uma transação na fonte. Se qualquer instrução falha, nenhuma é confirmada. Quando todas têm sucesso, todas são confirmadas. A chamada responde as linhas da última instrução, verificadas contra as colunas de saída declaradas do comando como as de qualquer comando. Um comando que não declara colunas de saída (`output_columns: []`) não responde nada.

O comando abre e confirma a própria transação. Um `BEGIN` ou `COMMIT` que um cliente envia em volta da chamada não faz nada, como acontece com todo comando. Uma chamada alcança uma fonte.

### Tipo e tabela escrita {: #kind-and-written-table }

O Provisa não analisa o SQL nativo para decidir o que ele faz. O comando é uma consulta ou uma mutação porque você o declara assim, e a tabela que ele escreve é a que você nomeia em `writes_table`. Depois de uma chamada a um comando que nomeia uma, o Provisa trata a chamada como uma escrita nessa tabela, como faz com a [operação de escrita de uma fonte remota](#writes-table). As respostas em cache da tabela são descartadas e as views materializadas sobre ela são marcadas como desatualizadas.

### Uma consulta lê e uma mutação escreve {: #a-query-reads-and-a-mutation-writes }

Um comando declarado como consulta roda em uma transação somente leitura, de modo que o próprio banco de dados o impede de escrever. Se o seu texto contém um `INSERT`, `UPDATE`, `DELETE` ou qualquer outra escrita, o PostgreSQL o recusa com `read_only_sql_transaction` (SQLSTATE 25006). A chamada falha com esse erro e nada é confirmado. A configuração somente leitura termina com a transação, então a chamada seguinte na mesma conexão começa em leitura e escrita. Um comando declarado como mutação roda em leitura e escrita.

### Um comando que escreve é chamado sozinho {: #a-writing-command-is-called-on-its-own }

Um comando SQL nativo declarado como mutação não pode ser composto em uma instrução SQL maior, como um join ou uma subconsulta, nem na definição de uma view ou de uma view materializada. Ele escreveria toda vez que a instrução fosse lida ou a view fosse atualizada, então o Provisa recusa a instrução ou a definição e nomeia o comando. Chame-o sozinho, como em `SELECT * FROM add_pair(10, 11, 'north')`. Um comando SQL nativo declarado como consulta ainda pode ser composto.

### Governança {: #governance }

A chamada é governada como a de uma stored procedure. A função precisa ter `command_execution`, ter o comando atribuído e alcançar o seu domínio. Com **Requires approval** ativado, o hook de aprovação da implantação decide cada chamada. O Provisa não verifica as instruções uma a uma.

### O que é recusado ao salvar {: #what-is-refused-when-you-save-it }

O texto é dividido em instruções pelo tokenizador do próprio dialeto da fonte. Um ponto e vírgula dentro de uma string entre aspas, de um corpo entre dólares ou de um comentário não encerra uma instrução. Um comando é recusado com 422, `actions.native_sql_invalid`, quando:

| O texto | Por quê |
| --- | --- |
| Nomeia `{{x}}` e o comando não declara nenhum argumento `x` | Todo nome precisa ser um argumento |
| Nunca nomeia um argumento declarado | Todo argumento precisa ser usado |
| Contém `{{x}}` dentro de uma string entre aspas | Só poderia ser preenchido escrevendo o valor no texto |
| Contém um parâmetro de driver como `$1` | Escreva o argumento como `{{name}}` |
| Tem uma instrução que começa com `BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` ou `ABORT` | O comando roda a própria transação |
| Não pode ser lido pelo tokenizador, como uma string sem fechamento | Não pode ser dividido em instruções |
| Está em uma fonte que não é relacional | O SQL nativo roda em uma fonte relacional |
| Está em um tipo de fonte relacional em que os comandos SQL nativos ainda não rodam | A mensagem nomeia o tipo |

Os comandos SQL nativos rodam em fontes PostgreSQL.

## Commands e linhagem {: #commands-and-lineage }

Como todo comando declara suas colunas de entrada e de saída, a linhagem em nível de coluna **se fecha através da fronteira opaca do comando**. O motor de linhagem aplica um fechamento de contaminação: cada coluna de saída declarada deriva de toda coluna de entrada declarada.

A largura do seu contrato de entrada define a precisão desse fechamento. Uma entrada estreita, com apenas as colunas de que o comando precisa, produz um cone de linhagem apertado e legível. Declarar toda coluna da relação de origem abre um leque amplo sobre toda saída. Isso continua correto, já que nenhuma linhagem se perde, mas desfoca a rastreabilidade.

Como regra prática, passe a projeção mínima de que o comando precisa e devolva apenas colunas derivadas. Entradas devolvidas sem alteração alargam o cone de contaminação, então deixe-as de fora.

Veja [Linhagem](lineage.md) para saber como os nós de comando aparecem no DAG e como lê-los.

## Lista de permissões de egresso {: #egress-allowlist }

Comandos `http` e `grpc` chamam endpoints externos. Todo host de destino precisa constar em `udf_egress_allowlist` da implantação. O loopback (`localhost`, `127.0.0.1`, `::1`) é sempre permitido. Sem uma lista de permissões, todo egresso externo é negado com HTTP 403, e não há padrão silencioso.

## Código de host {: #host-code }

Um comando `python` chama um `module:attr` dentro do processo do servidor, e um comando `script` executa um subprocesso no host do servidor. Qualquer um dos dois roda com tudo o que o servidor alcança: sua memória, suas credenciais, seus arquivos e sua rede. Um código malicioso, com defeito ou voraz pode ler qualquer um deles, esgotar o servidor ou derrubá-lo. A entrada do comando no modelo guarda apenas uma referência ao código (`module:attr`, ou o caminho do script), então o próprio código não viaja com o modelo quando este é promovido a outro ambiente.

A configuração de implantação `commands.allow_host_code` governa os dois tipos. Ela vem desligada por padrão. Enquanto está desligada:

- registrar um comando de qualquer dos tipos é recusado, seja pela API de administração ou por um arquivo de configuração;
- atualizar um comando para qualquer dos tipos é recusado;
- chamar um comando existente de qualquer dos tipos é recusado, com HTTP 403 e o código `functions.host_code_refused`.

Só o operador pode definir isso. A configuração fica na página de configurações da implantação, em Security, e também pode ser definida no arquivo de configuração ou no ambiente:

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

As [fontes de código](code-sources.md) são a alternativa governada: seu código roda em um sandbox, é fixado em uma versão e é promovido com o modelo.

### Sandbox de fonte de código versus python em processo {: #code-source-sandbox-vs-python-in-process }

Um worker de fonte de código roda sob o sandbox de processo do sistema operacional. No macOS, `sandbox-exec` aplica um perfil de negação total que permite apenas leituras de diretórios declarados e acesso de rede pelo proxy de egresso. No Linux, o Landlock restringe o acesso ao sistema de arquivos e um filtro seccomp bloqueia a criação de novos sockets, exceto TCP. Seja como for, um worker não pode ler arquivos arbitrários, escrever no sistema de arquivos nem discar para um endereço fora da lista de permissões do proxy de egresso.

Um comando `python` (`impl_kind: python`) funciona de outro modo. Ele roda em processo no servidor, sem worker e sem sandbox. Tem o mesmo acesso que o próprio processo do servidor. Use comandos `python` apenas quando você controla e confia no callable. As fontes de código são a escolha certa para código fornecido por usuários ou qualquer código que você queira em sandbox, versionado e promovido com o modelo.

## Rastreamento de invocação {: #invocation-tracing }

Toda invocação emite um trace, seja qual for o resultado. O trace contém o nome do comando, o tipo de transporte, o modelo de identidade (DEFINER ou INVOKER), as referências das relações de entrada, o id da função e a cardinalidade da saída. O dispatcher o emite, então nenhum `impl_kind` pode ignorá-lo.

## Abrindo nos exploradores {: #opening-in-the-explorers }

Quando você segue o link Cypher ou SPARQL de um comando, a partir da página Commands ou da lista de comandos de uma tabela, a consulta roda na hora. Você vê os resultados imediatamente, sem um passo Run extra.

Um comando de mutação abre no explorador Cypher sem rodar. O explorador o mantém sem executar porque executá-lo imediatamente faria a escrita. Preencha os parâmetros e depois execute-o deliberadamente.

## Declarações de fonte de código {: #code-source-declarations }

As exportações de uma fonte de código viram comandos e tabelas por meio de tags nos seus comentários de documentação. Uma exportação com a tag `@command` é uma mutação; `@query` é uma leitura.

No Node.js, as tags são linhas de comentário JSDoc acima da função:

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

Em Python, Go e Rust, as tags são linhas dentro do docstring ou do comentário de documentação:

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

Uma tag não reconhecida é um erro no momento da leitura do bundle. A fonte é recusada e toda tag desconhecida é listada pelo nome. As tags JSDoc padrão (`@param`, `@returns` etc.) são aceitas junto com as do Provisa em fontes Node.js; Python, Go e Rust aceitam apenas as tags do Provisa.

A descrição que você escreve no docstring ou no comentário JSDoc vira a descrição do comando na UI e na documentação gerada da API.

## CLI: provisa metadata export {: #cli-provisa-metadata-export }

`provisa metadata export` é uma tarefa de camada shell e roda fora do caminho RPC governado. Ele aciona a publicação de metadados sob demanda do servidor em execução, enviando por POST para `/admin/syncing/publish`, a publicação que o **Publish now** da página Context Sync executa, para toda entrada cuja direção inclua Export.

Use-o para conduzir exportações temporizadas a partir do cron ou do CI quando o agendamento `reconcile_cron` configurado não é granular o bastante:

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

Exit 0 = publicação completa. Exit 1 = publicação parcial ou falha de conexão.

Para a referência completa de flags, as opções de autenticação, a nomenclatura de hosts em multitenancy e um exemplo de cron, veja [Metadata Export: pela linha de comando](metadata-export.md#from-the-command-line).

Os comandos aparecem na projeção git de cada ambiente. Veja [Ambientes](environments.md) para saber como um comando e suas atribuições de tag sobrevivem a merge e pull.

## Criando command bindings para uma biblioteca que você já usa {: #creating-command-bindings-for-a-library-you-already-use }

### O que é um command binding {: #what-a-command-binding-is }

Um command binding é o nome que um comando ou função usa em uma linguagem específica. Todo comando recebe um binding padrão gerado em cada superfície que o Provisa expõe: SQL, Cypher, GraphQL, REST, MCP, SPARQL e as demais. Renomear um binding em uma linguagem, ou excluir o comando de uma linguagem por completo, é fazer uma declaração explícita. Omita uma linguagem da declaração, e o comando aparece ali sob o seu nome gerado.

O SPARQL chama um comando por meio de uma cláusula `SERVICE` que nomeia a sua vinculação SPARQL:

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

Cada tripla dá a um argumento um valor literal, e um argumento com valor padrão pode ser omitido. Cada coluna de saída que o comando declara vincula a variável do seu nome, e um null deixa essa variável sem vínculo. Um comando que muda dados, ou que não declara colunas de saída, é recusado, assim como qualquer outro serviço.

SQL é a única linguagem que você não pode excluir. Toda outra superfície compila para SQL, então um comando destinado apenas ao Cypher ainda tem um binding SQL.

Uma variante que devolve um formato de resultado diferente é um comando próprio. Quando o `apoc.text.join` do APOC devolve uma string simples mas o seu comando geral `text_join` devolve um conjunto de linhas, são dois comandos com duas implementações. Produzir resultados no formato que quem chama espera é responsabilidade de quem desenvolve o comando. Um command binding é um nome. Argumentos, governança e concessões são declarados uma vez no comando, e todo binding os compartilha.

Um termo a manter separado: um term binding associa um termo de ontologia a uma coluna, visível na aba **Bound columns** da coluna. É outro mecanismo. Escreva sempre "command binding" por extenso.

### Um modelo para o resultado {: #a-template-for-the-result }

A vinculação MCP de um comando pode nomear um modelo: um arquivo HTML em que o resultado do comando é mostrado, com as colunas de saída de que precisa. Defina-o na aba Bindings do comando, ou no arquivo de configuração:

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

O salvamento é recusado, nomeando a coluna, quando o comando não retorna uma de que o modelo precisa. Uma coluna com alias é pedida pelo alias, o nome que as linhas levam.

Um cliente que suporta MCP Apps abre o modelo com as linhas que quem chama pode ler, e o chat do Provisa também. Todo cliente também recebe essas linhas como tabela na resposta da ferramenta. Um comando com um modelo aparece como ferramenta na lista curta de ferramentas e na completa.

O modelo mostra o que o comando retornou. Os seus scripts e estilos precisam estar dentro do arquivo: a página é servida com uma política de conteúdo que bloqueia todo endereço externo, e uma requisição que ela faz ao cliente é recusada.

### Quanto trabalho dá? {: #how-much-work-is-it }

Depende de onde a biblioteca roda.

| Biblioteca | Tipo de comando | Esforço |
| --- | --- | --- |
| Uma expressão escalar SQL pura | Template de expressão SQL | Minutos |
| Uma biblioteca Python | Comando `python` | Pequeno |
| Qualquer coisa chamável pela linha de comando | Comando `script` | Pequeno |
| Um serviço existente em outra linguagem | Comando `http` ou `grpc` | Moderado; você executa o serviço |
| Um plugin preso a outro runtime (p. ex., uma extensão do Neo4j em Java) | Registre esse sistema como fonte do Provisa e consulte-o no lugar | Depende |

Um exemplo prático por linha.

**Template de expressão SQL.** O `apoc.text.join(list, sep)` do APOC une uma lista em uma string. O equivalente em SQL é `array_to_string`. Declare-o como uma função com um template de expressão SQL, dê ao command binding Cypher o seu nome APOC e deixe o transpilador cuidar do resto:

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

O transpilador reescreve `{list}` e `{sep}` para o dialeto de cada motor quando a função é salva. Um template quebrado falha quando você a salva.

**Biblioteca Python.** Suponha que você queira o `langdetect` acessível como função governada. Aponte um comando `python` para um callable da sua base de código:

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

Os comandos `python` rodam em processo no host do servidor. O operador precisa ligar primeiro o código de host (veja [Código de host](#host-code)).

**Comando script.** `pdfinfo` é uma ferramenta de linha de comando. Um comando `script` a envolve:

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

Como o `python`, os comandos `script` exigem a configuração `allow_host_code` do operador.

**Serviço HTTP ou gRPC.** Um modelo de pontuação de sentimento fica atrás de um endpoint HTTP. Registre-o como um comando `http` e acrescente o seu host à lista de permissões de egresso:

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**Outro runtime.** Quando um procedimento está embutido em outro sistema, como uma travessia de grafo escrita como extensão do Neo4j em Java, o caminho direto é registrar esse sistema como fonte do Provisa e consultá-lo no lugar. O Provisa federa os resultados com o resto do seu modelo sem copiar dados.

### Governança {: #governance_1 }

Todo comando roda sob as próprias concessões. Quem chama precisa ter direitos tanto sobre o domínio quanto sobre o comando. Uma função declarada como template de expressão SQL é diferente: ela roda dentro da consulta governada, e não como uma chamada separada, levando exatamente a mesma segurança em nível de linha do resto da instrução. De um jeito ou de outro, uma biblioteca de terceiros que chama uma função emulada nunca lê linhas que a função de quem chama não pode ver.

### O conjunto APOC que o Provisa distribui {: #the-apoc-set-provisa-ships }

Ferramentas Cypher e frameworks de agentes chamam o APOC antes de escrever Cypher. A integração do LangChain com o Neo4j, por exemplo, lê o esquema do grafo com `apoc.meta.data`. O Provisa distribui as chamadas APOC que essas ferramentas fazem como declarações de comandos sobre este mesmo mecanismo, em `provisa/core/apoc_commands.yaml`. Cada uma é vinculada no Cypher ao seu nome APOC, oferecida no SQL sob o seu próprio nome e excluída do GraphQL, do REST, do MCP e do SPARQL.

| Tipo | Nomes APOC | Como roda |
| --- | --- | --- |
| Introspecção | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | Um comando `builtin`, respondido a partir do mapa de rótulos da função atuante |
| Funções | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf`; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten`; `apoc.map.fromLists`; `apoc.date.currentTimestamp`; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | Uma função `sql_expression`, empurrada para a fonte junto com a consulta |
| Travessia | `apoc.path.expand`, `apoc.path.subgraphNodes` | Compilada no padrão de comprimento variável que elas percorrem, o mesmo SQL recursivo |
| Caminhos | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | Um comando `builtin`, que lê os relacionamentos um passo por vez com o papel que atua |
| Nós e relacionamentos virtuais | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Parte da linguagem Cypher, compilada no SQL da instrução |

Um comando `builtin` executa código que acompanha o Provisa, nomeado no seu binding:

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

Um argumento pode declarar um padrão, de modo que uma chamada possa omiti-lo: `apoc.meta.data()` sem argumento assume a sua configuração padrão, como versões mais antigas do LangChain a chamam.

Um comando chamado dentro de uma instrução Cypher maior nomeia as colunas que produz, e o resto da instrução as lê. Esta é a instrução que o LangChain envia:

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

O modelo de governança faz a filtragem. Uma função que pode ler `Employees` mas não `Payroll` vê `Employees` e seus relacionamentos no resultado. `Payroll` está ausente, e nenhum Cypher que o LangChain gerar em seguida pode referenciá-lo. As contagens na resposta são nulas, porque uma leitura de esquema nunca varre os dados.

Os procedimentos de caminho recebem um nó inicial que a instrução casou com um rótulo, um rótulo em que a caminhada termina e uma profundidade limitada. Um tipo de relacionamento é percorrido para fora (`TYPE>`), para dentro (`<TYPE`), ou nos dois sentidos quando a caminhada termina no próprio rótulo do início:

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

Um nó ou relacionamento virtual existe só na resposta da instrução que o cria. Use-o para desenhar um caminho como uma só aresta:

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

Nada é gravado, nem no modelo nem na sessão de grafo, então a instrução não precisa de direito de gravação. As propriedades que você dá são os valores que o seu papel lê, com as máscaras aplicadas. As pontas podem ser nós do modelo, nós da sua sessão de grafo ou outros nós virtuais. A página Graph desenha um elemento virtual como qualquer outro, e o detalhe dele diz que é virtual.

| Nome | Argumentos | Formas |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | Função, e procedimento que produz `node` |
| `apoc.create.vNodes` | `labels`, uma lista de `props` | Procedimento que produz um `node` para cada mapa |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | Função, e procedimento que produz `rel` |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | Função: uma cópia virtual de um nó com as propriedades que você nomeia |
| `apoc.path.elements` | `path` | Função: os nós e relacionamentos do caminho em uma só lista, em ordem |

Cada elemento virtual tem um id próprio, um número negativo que nenhum nó ou relacionamento armazenado tem. Dois com o mesmo tipo, as mesmas pontas e as mesmas propriedades são o mesmo elemento. No Neo4j cada chamada cria um novo, e `apoc.create.virtual.fromNode` mantém o id do nó que copia.

Uma função com namespace à qual nenhuma função está vinculada, como `apoc.util.sleep`, é recusada. Os procedimentos que agem fora do modelo estão listados na página de conformidade do Cypher com as suas alternativas. São o restante de `apoc.create.*`, que define rótulos e armazena nós, `apoc.periodic.iterate` e `apoc.load.*`.
