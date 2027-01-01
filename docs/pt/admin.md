# API de Administração {: #admin-api }

A API de administração é um endpoint GraphQL Strawberry em `POST /admin/graphql`. Ela exige uma função de superusuário ou administrador e é separada do endpoint GraphQL de dados.

## Autenticação {: #authentication }

Passe suas credenciais no cabeçalho `Authorization` usando o provedor de autenticação padrão do Provisa:

```yaml
Authorization: Bearer <token>
```

O acesso administrativo é governado pela capacidade `admin` atribuída a uma função.

### Tokens de acesso pessoal {: #personal-access-tokens }

Um token de acesso pessoal é aceito em qualquer lugar onde um token bearer é aceito, incluindo este endpoint. Você emite e revoga os seus, porque um token é a credencial do próprio titular. Por isso ele fica no seu perfil na UI de administração, ao lado de sair de uma organização e excluir a conta. Um administrador nunca emite um token em nome de outra pessoa.

| Rota | Efeito |
| ------- | -------- |
| `POST /auth/tokens` | Emite um token para quem chama. Corpo: `name`, `scopes` (as funções sob as quais o token pode agir, pelo menos uma), opcionalmente `expires_in_days` (1–366). A resposta é o único lugar em que o segredo aparece |
| `GET /auth/tokens` | Os tokens ativos de quem chama nesta organização: prefixo de exibição, nome, marcações de ciclo de vida e o hash que identifica um token para revogação. Nunca uma credencial funcional |
| `DELETE /auth/tokens/{token_hash}` | Revoga um dos tokens de quem chama. 404 quando o token não é dele ou já foi revogado |

Os `scopes` de um token são nomes de funções. Cada um deve ser uma função que você tem quando emite o token; um escopo que você não tem é recusado e registrado como evento de segurança, e um token sem escopos não é emitido. O token age apenas como um escopo que você ainda tem, em todo protocolo: ele nunca alcança outra das suas funções, e um escopo cuja função você perde deixa de funcionar. A revogação também acontece de forma implícita. Remover a associação de um usuário a uma organização revoga os tokens dele naquela organização. Veja [Modelo de Segurança](security.md#personal-access-tokens) para a credencial em si.

## Capacidades {: #capabilities }

### Gerenciamento de configuração {: #config-management }

Baixe a configuração em execução:

```http
GET /admin/config
```

Retorna o `config.yaml` completo como arquivo YAML. Envie uma nova configuração:

```http
PUT /admin/config
```

O Provisa valida o YAML, recarrega os catálogos e regenera os esquemas. A mudança chega a cada worker de um servidor em execução [dentro do intervalo de propagação](environments.md#changing-the-model-of-a-running-server). Em produção, [implante a mudança e reinicie](environments.md#changing-a-production-model).

### Configurações de runtime {: #runtime-settings }

Leia e grave configurações de plataforma em runtime sem editar o arquivo de configuração:

```http
GET  /admin/settings
PUT  /admin/settings
```

A interface de configurações cobre redirecionamento de resultados grandes, amostragem e limite de linhas padrão, TTL do cache de resposta, convenção de nomenclatura, rastreamento automático de FK de relacionamento, DSN do armazenamento de materialização, memória do motor de federação (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`) e toda a interface de ajuste do pipeline de rastreamento OpenTelemetry. Limites de travessia de GraphQL remoto e configurações de camada morna/cache de leitura também são expostos.

O cartão **Servidores de conectores** nomeia, para cada conector com um servidor incluído (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), uma pasta contendo um pacote de servidor construído para este host (`connectors.<connector>.bundle_dir`, variável de ambiente `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Vazio, o servidor do conector é obtido da versão fixada de `simpleishard-llc/calcite`. Definido, a pasta é usada como está: seu launcher deve estar em `bin/pgwire-<connector>`, e uma pasta sem ele impede o servidor do conector de iniciar com um erro nomeando a configuração; a versão nunca é obtida em seu lugar. A configuração é lida a cada vez que o servidor de um conector inicia.

**Decimais em JSON.** `responses.exact_decimals`, no cartão **Responses** de Admin → Settings, diz como um decimal é escrito em uma resposta JSON. Vem desativado.

| `responses.exact_decimals` | `numeric(10,2)` com 12.5 | O que um cliente faz |
| --- | --- | --- |
| desativado | `12.50` | Lê como número. Um cliente que lê números como doubles, como o JavaScript, arredonda além de cerca de 15 dígitos. |
| ativado | `"12.50"` | Lê os dígitos exatos, e converte a string onde precisa de um número. |

Os dígitos são os mesmos nos dois casos: os que o PostgreSQL escreve, com os zeros da escala da coluna e sem expoente. `NaN` e os infinitos são strings nos dois. A forma vale para GraphQL, `/data/sql`, Cypher sobre HTTP, REST, JSON:API e os fluxos de eventos, no nível superior e dentro de objetos e listas aninhados. O esquema GraphQL e os documentos OpenAPI declaram um decimal como `Float` ou `number` quando a configuração está desativada, e como `String` ou `string` quando está ativada, então clientes gerados a partir deles precisam ser gerados de novo após uma mudança.

Estes mantêm a própria forma:

- OData e RDF escrevem a forma que os seus padrões nomeiam.
- gRPC, Bolt, Arrow Flight e pgwire não respondem em JSON e não mudam.
- O JSON que o seu próprio SQL constrói (`to_json`, `json_build_object`, `json_agg`) é o do PostgreSQL.
- O resultado de uma ferramenta MCP escreve um decimal como o double mais próximo enquanto a configuração está desativada.
- Um nó ou relacionamento que uma consulta Cypher retorna inteiro (`RETURN n`) escreve as suas propriedades como números nos dois casos. `RETURN n.amount` segue a configuração.

Uma mudança vale para a requisição seguinte, e nenhuma resposta guardada em cache com um valor é entregue com o outro. Admin → Settings pede que você a confirme. Onde ninguém faz login (`auth.provider: none`), defina-a no arquivo de configuração ou com `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

A postura de segurança, `security.mode` (`standard` | `high`), é aplicada ao reiniciar:

```http
GET  /admin/security
PUT  /admin/security
```

As atribuições de modelos de IA, o registro de modelos de embedding e vetoriais e o limite de taxa de NL valem a partir da próxima requisição, sem reiniciar:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Endereço do hub Hugging Face.** `embedding.hub_endpoint` nomeia o hub Hugging Face de onde um modelo de embeddings local é baixado. O padrão é `https://huggingface.co`. Atrás de um firewall, defina-o para um espelho dentro da sua rede. Ele fica no cartão Network and TLS de Admin → Settings, e você também pode defini-lo com a variável de ambiente `HF_ENDPOINT` ou em `embedding.hub_endpoint` no arquivo de configuração:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

Um valor salvo em Admin → Settings prevalece sobre `HF_ENDPOINT`, que prevalece sobre o arquivo de configuração. A configuração é lida a cada download de modelo, então uma mudança vale para o próximo sem reiniciar. Um modelo já baixado e carregado não é buscado de novo enquanto o servidor roda.

**Um modelo cuja biblioteca está ausente impede a inicialização.** Toda instalação traz o sentence-transformers, a biblioteca em que roda um modelo de embeddings `huggingface`. Sem ela, um arquivo de configuração que registra um modelo `huggingface` em `vector_models` impede a inicialização, e o erro nomeia o modelo:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Instale o extra que ele nomeia, acrescentando `--extra-index-url https://download.pytorch.org/whl/cpu` no Linux, ou remova o modelo de `vector_models`. A verificação roda quer o modelo esteja habilitado ou não.

A aba de criptografia da administração deriva sua lista de provedores ao vivo do registro de criptografia; provedores indisponíveis aparecem, mas não são selecionáveis.

`GET`/`HEAD /health` e `GET /setup/status` nunca exigem autenticação. Eles pulam a exigência de `Authorization: Bearer` mesmo com um provedor de autenticação configurado.

### Motor de federação {: #federation-engine }

Leia ou altere qual motor a implantação usa:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` retorna a chave do motor ativo e os campos de configuração de que ele precisa. `PUT` aceita um corpo com `engine` (a chave) e quaisquer campos específicos do motor; a seleção é persistida na configuração da plataforma e passa a valer na próxima reinicialização do serviço.

### Editor de relacionamentos {: #relationship-editor }

Liste relacionamentos:

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

Criar um relacionamento. Um id que já existe é recusado; um relacionamento é alterado com `updateRelationship`, que recebe a mesma entrada:

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

Declare um relacionamento apoiado em junção:

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

Você declara uma tabela associativa como aresta; o Provisa nunca descobre uma. `viaTable` nomeia uma tabela registrada. Suas duas colunas-chave carregam a aresta, e cada coluna restante vira um atributo do relacionamento, filtrável como qualquer campo. `viaTypeColumn` / `viaTypeValue` dividem uma tabela de junção em vários tipos de aresta. Por exemplo, linhas de `pet_companions` cujo `companion_type` é `bonded pair`, `littermate` ou `shares enclosure` dão três relacionamentos distintos sobre o mesmo par de tabelas.

`viaLabelSource` indica de onde vem o nome exposto, e o Cypher recebe cada forma em maiúsculas com sublinhados. `column` usa `viaTypeValue` (`BONDED_PAIR`), `table` usa o nome da própria tabela de junção (`PET_COMPANIONS`) e `fixed` usa o `alias` declarado. Uma tabela de junção declarada assim é uma aresta. O Provisa a tira dos rótulos de nó, então ela nunca aparece como pílula de nó na UI do grafo.

Relacione duas tabelas com um resolvedor de código. Um `@query` de código decide quais linhas correspondem (veja [resolvedores de código](code-sources.md#code-resolvers)). O Provisa mantém uma view materializada das correspondências, um relacionamento de junção por ela (a aresta do Cypher) e dois relacionamentos simples de e para ela (os níveis do GraphQL), salvos, alterados e retirados como um só:

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` recebe a mesma entrada e altera o conjunto. `retireCodeResolver(id: "store_regions")` retira a view e os seus três relacionamentos. `codeResolvers` lista os conjuntos em serviço. Cada relacionamento de um conjunto carrega o seu id em `codeResolver`, e `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` e `setTableDraft` recusam um objeto de um conjunto, nomeando-o.

### Descoberta de relacionamentos {: #relationship-discovery }

O diálogo de descoberta na página Relacionamentos encontra candidatos estruturais de junção a partir dos nomes de coluna das suas tabelas e das declarações de chave estrangeira, e então os ordena pela força da evidência. Execute-o sobre um domínio, uma tabela ou todo o patrimônio.

Uma execução percorre todo par de colunas que encontra dentro dos domínios selecionados. Cada par é respondido e pontuado. Os únicos pares deixados de fora são os já registrados como relacionamento e os que uma execução anterior marcou para não recomendar de novo. Nenhuma outra regra tira um par dos resultados.

Cada linha mostra quatro números. Key match é a sobreposição de valores de chave: a parcela dos valores distintos de uma coluna encontrada na outra. Essa medida roda como uma consulta governada por par, pelo pipeline de acesso do Provisa. As regras de linha, as máscaras e a redação do seu papel se aplicam. Só a verificação de que um join segue um relacionamento aprovado é dispensada para essas consultas de candidatos, já que o par candidato ainda não tem relacionamento. Um par cujas tabelas o seu papel não pode ler fica sem pontuação e diz por quê; isso não interrompe o resto da execução.

Confidence é a própria nota do modelo, vazia onde o modelo não nomeou o par. Jev é a nova pontuação do Jev, vazia onde nenhuma chave do Jev está configurada. Score é a média geométrica dos números que um par tem, então um não forte do modelo ou do Jev puxa para baixo um key match forte. Só o Score ordena a lista e decide quais linhas começam marcadas para aceitar. Dois tipos de linha nunca começam marcados: uma pontuada só pelo seu key match, e uma provável coincidência, em que as duas colunas são os ids inteiros das suas próprias tabelas (`id` ou `<table>_id`), todo valor lido é distinto e o modelo não nomeou o par. Duas tabelas cujos ids contam a partir de 1 se sobrepõem assim, sem relacionamento algum entre elas.

O resultado é uma lista padrão. Por padrão ela mostra os pares com Score de 10% ou mais, e cada coluna tem o seu próprio filtro, do score e da cardinalidade aos nomes das colunas correspondentes. Altere o limite de Score ou qualquer outro filtro para refinar a visão. Cada linha mostra o que a evidência encontrou; um steward aceita um candidato para registrá-lo como relacionamento, ou o rejeita para mantê-lo fora das execuções futuras.

**Escopo.** A descoberta trabalha dentro dos domínios selecionados no momento no filtro de domínio. O que ela verifica e o que ela propõe ficam limitados a esses domínios.

**API.** Inicie uma execução:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Aceite um candidato:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Introspecção de esquema {: #schema-introspection }

Navegue pelas tabelas publicadas em todas as fontes:

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### Verificação de dependências de coluna {: #column-dependency-check }

Antes de salvar a edição de uma tabela que renomeia o alias SQL de uma coluna ou remove uma coluna, pergunte o que mais
a referencia:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Renomear um alias quebra todo artefato escrito contra o nome exposto: views, MVs, expressões de métricas, predicados de RLS e contratos de DQ. Remover uma coluna quebra esses também, mais os artefatos que guardam o `column_name` físico, que são relacionamentos, vínculos do glossário e atribuições de tags. `breaksOn` diz qual. A página de tabelas roda essa verificação ao salvar e mostra o resultado num diálogo de aviso. [Lineage](lineage.md) explica o que a consulta cobre e o que não cobre.

### Gerenciamento de exibições {: #view-management }

Registre uma exibição materializada:

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

Dispare uma atualização manual:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Registro de fontes de grafo {: #graph-source-registration }

Registre uma fonte Neo4j ou SPARQL e as suas tabelas com a API GraphQL de administração, como fazem os formulários Sources e Register Table. Cada tabela leva a consulta que produz as suas linhas.

**Neo4j:**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` é a caixa HTTPS do formulário. Se omitido, as requisições e as credenciais que elas levam passam por http sem criptografia. Uma fonte declarada na configuração o recebe em `federation_hints`, ou um endereço `https://` como `base_url`, mas não os dois.

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL:** as mesmas chamadas com `type: "sparql"`, a URL do endpoint como `host`, e uma consulta `SELECT` como o `queryTemplate` da tabela. A pré-visualização é `sparqlPreview(sourceId, query)`.

Um `updateSource` que muda o endereço ou as credenciais move todas as tabelas já registradas na fonte. Nenhuma é registrada de novo.

Uma vez registradas, as tabelas aparecem no esquema GraphQL e são consultáveis como qualquer outra fonte.

### Importação Hasura / DDN {: #hasura-ddn-import }

Converta um projeto Hasura v2 ou Hasura DDN existente em configuração do Provisa pela interface de administração (Admin → Migrações) ou pela API, sem que nada seja aplicado até você aprovar.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**Preview** converte o arquivo enviado e retorna o `config_yaml` proposto, uma lista de avisos e um resumo do que foi encontrado (contagens de fonte, domínio, tabela, coluna, função, relacionamento e RLS). Nada é gravado no banco de dados do inquilino. Corpo da requisição:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` é `"auto"` (detectado pela estrutura do arquivo), `"hasura_v2"` ou `"ddn"`.

**Apply** carrega o YAML que você revisou, e editou se quis, na organização que age. Usa o mesmo caminho de recarga a quente que `PUT /admin/config`. Corpo da requisição: `{"config_yaml": "<yaml string>"}`.

O preview nunca guarda em cache o YAML convertido no servidor; o apply toma o YAML que você fornece, então o que é aplicado é exatamente o que foi revisado.

### Intercâmbio com o Apache Ossie {: #apache-ossie-interchange }

O Provisa interopera com o Apache Ossie (incubating) como fronteira de importação/exportação.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**Exportação** (`GET /admin/ossie`) monta o documento YAML do Ossie a partir do modelo governado ativo a cada requisição. Nada fica em cache, então o documento nunca está desatualizado. A resposta é `text/yaml` com um cabeçalho `Content-Disposition: attachment`. O documento é um modelo com `version`, `name`, `datasets`, `relationships` e `metrics` na raiz. Tabelas viram objetos `dataset`, colunas viram objetos `field`, e relacionamentos correspondem a objetos `relationship` do Ossie. Um modelo sem tabela é recusado com `422`.

**Importação** (`POST /admin/ossie/import`) aceita um documento Ossie em YAML ou JSON e detecta o formato sozinha. Ela analisa o documento e devolve, como objeto JSON, registros propostos de tabelas, relacionamentos e métricas. Nada é registrado. Ela lê só a forma plana do documento, e um documento que envolve seu modelo em `semantic_model` é recusado. Na UI de administração, a tela de revisão deixa você aceitar ou cortar propostas antes que algo mude.

### Armazenamento de objetos {: #object-storage }

Um administrador da organização lê a pegada de armazenamento da organização:

```http
GET  /admin/org-storage
```

`GET` informa quanto da cota de armazenamento da plataforma a organização usa.

Um administrador da plataforma atribui o armazenamento próprio de uma organização:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` registra o DSN de armazenamento da própria organização (criptografado em repouso). O `GET` nunca o retorna. Uma vez definido, as materializações da organização passam a ir para o bucket dela e deixam de contar contra a cota da plataforma. Enviar `storage_url: null` limpa o valor e devolve a organização ao armazenamento da plataforma.

### Criptografia da organização {: #org-encryption }

Defina ou rotacione a chave de criptografia em repouso da organização:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` devolve a impressão digital, o id e a procedência da chave, nunca material de chave. `PUT` define ou rotaciona a chave. Informe `key_b64` (32 bytes brutos, codificados em base64) para trazer sua própria chave, ou omita e o Provisa gera uma. Não há exclusão, porque aposentar a última chave deixaria ilegível cada payload que ela envolveu.

## GraphiQL

A API de administração acompanha o GraphiQL em `GET /admin/graphql` no navegador. Use-o para percorrer o esquema administrativo completo e testar chamadas.

## Painel de administração {: #admin-dashboard }

A primeira página em Admin diz se há algo a corrigir e como o sistema está sendo usado. O seletor no topo define o período para as últimas 24 horas, 7 dias ou 30 dias.

**Needs attention** só aparece quando há algo que exige ação. Avisa que o armazenamento de auditoria não está aceitando registros, que há registros faltando ou ainda aguardando inclusão, ou que a implantação tem um único administrador da plataforma. Cada aviso tem um botão que abre a página onde se corrige o problema.

**System health** tem um bloco para o motor de federação, o banco de metadados, o cache, o loop que atualiza as views materializadas e os protocolos. Se um protocolo parou, o seu bloco o nomeia. Um bloco leva aos seus detalhes, e a tabela completa fica abaixo.

**Model** conta as suas fontes, domínios, tabelas, views, relacionamentos, funções e regras de segurança em nível de linha.

**Use** compara o período com o anterior:

| Cartão | O que mostra |
| --- | --- |
| Consultas | Quantas instruções rodaram, com uma barra por hora |
| Taxa de acerto do cache | A parcela das leituras que podem ir para o cache e que o cache respondeu, e a consulta que mais vezes não foi encontrada nele |
| Tempo de consulta no percentil 95 | O tempo em que 95% das instruções terminaram, e a fonte mais lenta |

Esses números vêm do log de auditoria de consultas. Enquanto esse log está desativado não há nada a contar, e os cartões dizem isso. Lê-los exige o direito `observability`, e programas podem obtê-los em `GET /admin/dashboard/usage?period=7d`.

## Exibições de gerenciamento do domínio ops {: #ops-domain-management-views }

Toda instalação semeia oito views SQL no domínio embutido `ops`. Elas expõem o log de auditoria de consultas como tabelas governadas. Você as consulta por SQL (pgwire), GraphQL e Cypher, sob as mesmas regras de acesso ao domínio, RLS e mascaramento de qualquer tabela de negócio.

`org_admin` é designado como o responsável pelo domínio ops no momento da semeadura, de modo que o domínio nunca apareça como lacuna de governança em `stale_metadata`.

| Exibição | O que ela responde |
| --- | --- |
| `usage_ranking` | Contagem de consultas e usuários distintos por tabela registrada; tabelas sem nenhum acesso surgem como candidatas a descontinuação |
| `deprecated_usage` | Todo acesso a uma tabela ou coluna com a tag `deprecated`, o que mostra os consumidores ativos que bloqueiam uma remoção segura |
| `pii_access` | Todo acesso a uma tabela ou coluna com a tag `pii`: quem consultou, sob qual função, por qual interface |
| `policy_denials` | Todas as tentativas de acesso que a governança rejeitou (HTTP 401/403) |
| `surface_mix` | Contagem diária de consultas e usuários distintos por interface de protocolo (SQL, GraphQL, Cypher, gRPC, etc.) |
| `query_health` | Contagem diária de erros e latência média/máxima por interface |
| `stale_metadata` | Tabelas e colunas sem descrição; domínios sem responsável |
| `join_hotspots` | Pares de tabelas coconsultadas com mais frequência, como candidatas a materialização ou cache |

A granularidade para na tabela. O log de auditoria registra `table_ids`, e as colunas que uma consulta leu não são registradas. O texto das consultas é cifrado e fica fora de todas estas views; só o caminho autorizado de decifração da administração consegue lê-lo.

Uma função precisa de acesso ao domínio `ops` antes que essas exibições fiquem visíveis. Conceda-o do mesmo modo que você concede acesso a qualquer outro domínio.

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

Como as views são tabelas governadas, você pode escrever as mesmas consultas em GraphQL ou Cypher.

## Visualizador de relatórios {: #reports-viewer }

O visualizador de relatórios fica em `/admin/reports`. Funções sem a capacidade `observability` não conseguem alcançá-lo.

O painel esquerdo lista toda tabela registrada no domínio `ops`, ordenada por alias. As oito exibições de gerenciamento semeadas aparecem ali automaticamente. Clique em qualquer relatório para carregá-lo no visualizador de dados governados à direita.

**Adicionar um relatório personalizado.** O botão "Add report" abre um diálogo onde você informa um nome, uma descrição opcional e uma instrução SELECT. Salvar registra a view como tabela derivada governada no domínio `ops`. Ela fica catalogada, com controle de acesso e consultável por qualquer superfície, junto às views semeadas.

**Excluir.** O ícone de lixeira aparece apenas para relatórios personalizados. Exibições de gerenciamento semeadas não podem ser excluídas por esta interface.

### Para que servem as tags {: #what-tags-are-for }

Uma tag é um rótulo nomeado que você aplica a um objeto do modelo: uma fonte, domínio, tabela, coluna, relacionamento, command, coluna de saída de command, produto de dados, termo do glossário, regra de linha, função, métrica ou agente, ou a um documento da biblioteca ou uma de suas seções. Ela registra que obrigação o objeto carrega, quem é responsável por ele e em que estado está. Cada atribuição pode guardar um motivo, uma seção de política citada, uma validade e um parâmetro.

**Fluxos de trabalho ad hoc.** Uma tag de fluxo de trabalho é um conjunto ordenado de etapas, cada uma com um responsável. Atribuir a tag a um objeto coloca o objeto na primeira etapa. O responsável a conclui e o objeto passa para a seguinte. As etapas registram quem agiu, quando e uma nota, então o histórico é a trilha de auditoria do fluxo de trabalho. Exemplo: um fluxo de trabalho `pending-steward-review` com duas etapas, `open` e depois `reviewed`. Aplique-o a toda tabela que não tem um dono de domínio. O relatório de Tags mostra cada tabela na sua etapa atual e sinaliza as atrasadas.

**Rastreabilidade de políticas.** A definição de uma tag pode citar a seção do documento da biblioteca que justifica a existência da tag, e cada atribuição pode citar por que essa tag pertence a um objeto específico. Quando o texto da seção citada muda depois que a citação foi feita, a citação é sinalizada para revisão. Exemplo: uma tag de governança `customer-data` cuja definição cita a seção 2.1 da sua política de classificação de dados. Atribua-a a `customers.email`. Quando a seção 2.1 é revisada, `meta.tag_citations` marca essa citação como `drifted`, e `meta.policy_coverage` lista toda coluna e tabela que cai sob essa cláusula da política.

**Estado de desenvolvimento.** As tags são dados consultáveis. Uma tag de ciclo de vida `needs-docs` em uma coluna cujo termo do glossário está ausente aparece em `tags_report` ao lado de toda outra atribuição de tag. Consulte-a em SQL, pergunte ao Polly ou chegue a ela a partir de uma tabela no explorador Cypher.

**Encontrar tabelas por tag.** Nas páginas Tables e Views, digite `tag:NAME` na caixa de filtro para listar as tabelas que levam uma tag: `tag:fact`, `tag:entity_links`, `tag:pii`. Isso encontra as tags que o Provisa deriva e as que as pessoas atribuem, na tabela ou em qualquer uma das suas colunas. Coloque `-` na frente para deixar essas tabelas de fora, e `or` entre dois itens para aceitar qualquer um deles. O menu de tags ao lado da caixa escreve esse texto para você. Escolha uma tag para acrescentá-la e escolha-a de novo para retirá-la. **Not generated** acrescenta `-tag:entity_links -tag:library`, que deixa de fora as views que o Provisa gera.

### Relatório de tags {: #tags-report }

Use `tags_report` para acompanhar o progresso dos fluxos de trabalho, monitorar o estado de desenvolvimento e encontrar objetos em que faltam tags obrigatórias ou em que as citações divergiram.

`tags_report` tem uma linha para cada tag em cada objeto. Tem também uma linha para cada tag obrigatória que falta em um objeto de um tipo a que a tag se aplica. O Polly e os clientes MCP leem as mesmas linhas da tabela meta `meta.tag_instances`. O relatório cobre as tags que alguém atribuiu, as tags que uma coluna herda do seu termo do glossário, as tags que o Provisa deriva do estado registrado de um objeto e as seções da biblioteca que cada uma delas cita. Atestações, portões e as pessoas por trás de cada tag não estão nele, e ele mostra apenas o estado presente.

Cada linha traz o tipo, o id, o domínio e o dono do objeto. O nome vem da tabela de nomes da última construção do modelo, e fica vazio para os tipos que essa tabela não nomeia, como funções. A linha também traz a definição da tag, se a tag é obrigatória e se as suas atribuições devem citar uma seção da biblioteca. Uma linha atribuída acrescenta o parâmetro, o motivo, a validade, a finalidade, a data de revisão, e quem a atribuiu e quando.

A coluna `via` diz como a tag chegou ao objeto. `assigned` significa que alguém a colocou ali. `inherited` significa que o termo do glossário da coluna a carrega. `derived` significa que o Provisa a calcula a partir do estado registrado do objeto, como faz para `fact`. `missing` marca uma tag obrigatória que o objeto não tem.

O Provisa calcula as colunas de citação e o status cada vez que você lê o relatório e não guarda nenhum deles. `citations_broken` conta as seções citadas que não existem mais. `citations_drifted` conta as seções cujo texto mudou depois de citadas. `citation_missing` é verdadeiro quando a tag exige uma citação e a atribuição não tem nenhuma. `expired` é verdadeiro depois que a data de validade passou. Uma linha com qualquer um destes, uma linha `missing`, ou cuja definição de tag cita uma seção que mudou, tem o status `needs attention`, e `status_reason` lista o motivo. Toda outra linha é `clean`.

Você vê uma linha exatamente quando a administração de tags lhe mostraria essa atribuição. Uma tag em uma tabela, coluna, relacionamento, command, produto de dados ou regra de linha exige todo domínio que o objeto toca. Uma tag em um domínio exige esse domínio. Uma tag em uma fonte exige um dos domínios permitidos da fonte, se ela nomeia algum. Uma tag em um termo do glossário ou em um documento da biblioteca é lida da forma como o termo ou o documento é lido. Uma tag em uma regra de linha também exige o direito `access_config`. Uma tag em uma função exige `user_management`, a menos que a função seja a sua. Uma tag em uma métrica exige que a lista de funções da métrica nomeie a sua função.

Agrupe por `base_tag_id` para ver a qualidade de cada tag, ou por `domain_id` ou `object_key` para ver o que precisa de atenção ali.

### Leitores de um documento da biblioteca {: #readers-of-a-library-document }

Os leitores de um documento são os domínios em que ele é lido. As funções que leem um desses domínios leem o documento e se valem dele. Toda a organização fica sozinha na lista.

Na página de detalhes do documento, o seletor Readers oferece apenas os domínios em que você tem o direito de registrar tabelas. Altere o conjunto ali e salve, e a edição se aplica de imediato.

Precisa de um domínio fora desse conjunto? Escolha **Request a change of readers** e escolha o conjunto completo que o documento deve ter. A solicitação vai para os admins da organização e aparece na página Requests. Quando um admin a aprova, o novo conjunto se aplica ao mesmo documento, que mantém o seu id.

### Tags, seções da biblioteca e objetos {: #tags-library-sections-and-objects }

Consulte estas quatro views para rastrear quais seções de política governam quais objetos, e para encontrar quais citações precisam de atenção depois que um documento é revisado.

Quatro tabelas meta ligam a biblioteca de referência ao modelo. Você as consulta por SQL, GraphQL ou Cypher como qualquer outra tabela meta, e o Polly e os clientes MCP as leem da mesma forma.

`meta.library_documents` tem uma linha por documento da biblioteca: o título, a fonte, o status e os domínios em que ele é lido.

`meta.tag_citations` tem uma linha por citação de um documento ou seção da biblioteca. `citer` é `definition` quando a definição de uma tag cita o local, e `assignment` quando a atribuição da tag a um objeto o cita. A linha de uma atribuição nomeia o objeto como `tag_instances` faz. `state` é `current`, `drifted` quando o texto da seção mudou depois de citada, ou `broken` quando a seção ou o documento não existe mais. `needs_review` é verdadeiro para qualquer estado que não seja `current`.

`meta.section_tags` tem uma linha por tag em um documento ou em uma seção dele. `section_heading` e `section_page` ficam vazios quando a tag está no documento inteiro. A linha traz o motivo, a validade, a finalidade e a data de revisão da atribuição.

`meta.policy_coverage` tem uma linha por caminho de um documento ou seção até um objeto. A coluna `link` diz como o caminho corre:

| `link` | O caminho |
|---|---|
| `shared tag` | A seção carrega uma tag que o objeto também carrega. |
| `tag cites it` | A definição de uma tag que o objeto carrega cita a seção. |
| `assignment cites it` | A atribuição da tag ao objeto cita a seção. |

Cada linha de cobertura nomeia o objeto por tipo, chave, id, nome, domínio e tabela, como `tag_instances` faz, com `via` dizendo como a tag chegou ao objeto. O caminho de uma citação também traz o estado da citação em `citation_state`.

Você vê um documento, e qualquer linha sobre ele, apenas onde lê esse documento. Uma linha que nomeia um objeto também exige que você leia a tag nesse objeto, pela regra que o relatório de tags usa. Uma citação da definição de uma tag precisa apenas do documento.

Para encontrar as colunas relevantes para o documento 12:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

Para encontrar as tags cuja definição cita uma seção que mudou:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

No GraphQL e no Cypher, um documento chega às suas linhas de cobertura, tags de seção e citações, e cada um deles chega de volta ao documento. Uma linha de cobertura e uma citação também chegam à sua linha de `tag_instances`, à sua tag e à tabela e coluna registradas que o objeto é ou a que pertence. Assim você pode ir de um documento à sua cobertura e daí a cada coluna. Uma seção com tag chega aos objetos cobertos a partir dela. Uma tabela, uma coluna e uma instância de tag chegam aos caminhos que as cobrem.

O mesmo percurso em SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Pré-visualização de tabela {: #table-preview }

Expanda qualquer linha de tabela na página Tabelas. A seção **Identidade** mostra um link por superfície de consulta em que a tabela é exposta, com os ícones que você vê na seção Access de um produto de dados e no painel de detalhes do relacionamento. Cada link abre o editor Explore dessa superfície com uma consulta pronta para executar sobre a tabela, com um limite de linhas, usando os nomes que o papel vê. Uma superfície em que a tabela não é exposta não mostra link.

O botão **Pré-visualizar** abre um modal de 90% de largura com os dados governados ao vivo da tabela.

Tabelas apoiadas em APIs com parâmetros de caminho obrigatórios bloqueiam a pré-visualização até que esses valores sejam fornecidos. Um formulário embutido coleta cada parâmetro obrigatório antes da primeira consulta; parâmetros de consulta opcionais aparecem no mesmo formulário.

## Visualizador de dados governados {: #governed-data-viewer }

O mesmo componente de visualização movimenta o modal de pré-visualização e o visualizador de relatórios. Seu comportamento é idêntico nos dois contextos.

**Paginação no servidor.** Cada página é seu próprio `SELECT *` governado com `LIMIT 101 OFFSET n`. 100 linhas aparecem por página; a 101ª sinaliza se há mais. O conjunto de dados completo nunca é carregado no navegador.

**Filtros e ordenações empurrados para baixo.** Cada cabeçalho de coluna tem um campo de filtro. Um termo de filtro vira um predicado `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, e um clique de ordenação produz uma cláusula `ORDER BY`. Os dois rodam no banco de dados. Um filtro numa tabela de um bilhão de linhas varre a fonte, e seu alcance nunca se limita à página de 100 linhas à sua frente.

**Agrupamento em múltiplos níveis.** O ícone de Camadas em qualquer cabeçalho de coluna alterna aquela coluna no agrupamento. Colunas de agrupamento lideram o `ORDER BY` para que os membros de um grupo caiam na mesma página do seu cabeçalho ao cruzar limites de página. Colunas de chave primária são anexadas como critério de desempate estável. Linhas de cabeçalho de grupo são recolhíveis; recolher esconde os membros sem emitir uma nova consulta.

**Escolhas persistentes.** Configurações de filtro, ordenação e agrupamento persistem em `localStorage` sob `provisa.grid.table:<domain>.<table>` e são restauradas na próxima visita.

**Exportação.** Baixe a página atual como CSV ou copie-a para a área de transferência como texto separado por tabulações. A exportação cobre apenas a página visível.
