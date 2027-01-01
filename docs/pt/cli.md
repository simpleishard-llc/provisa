# Referência da CLI {: #cli-reference }

O comando `provisa` é o único ponto de entrada do nível embarcado instalado via pip. Ele inicia o runtime, gerencia licenças, dispara a publicação de metadados, implanta modelos, consulta a instância em qualquer uma das linguagens que ela fala e controla o banner de manutenção. Você não precisa de Docker, Node nem serviços externos.

O Provisa está no PyPI. Instale-o com o extra `embedded`, que também traz as extensões DuckDB offline
e o model store PostgreSQL embutido:

```bash
pip install 'provisa[embedded]'
```

No Linux, adicione também o índice de CPU do PyTorch:

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

Com uv ou Poetry, adicione `provisa[embedded]` como qualquer outro pacote do PyPI (`uv add 'provisa[embedded]'`,
`poetry add 'provisa[embedded]'`). No Linux, obtenha o torch do índice de CPU do PyTorch. Com uv, adicione
`torch` também como dependência direta, porque o uv aplica uma origem apenas a uma dependência direta:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

O extra traz a biblioteca de embeddings do modelo de embeddings padrão (sentence-transformers sobre um PyTorch somente de CPU), como todo instalador faz. O wheel do PyTorch para Linux no PyPI é o build CUDA, que arrasta cerca de 2,5 GB de bibliotecas de GPU que o Provisa nunca carrega; o índice de CPU as deixa de fora. Os wheels de macOS e Windows no PyPI já são somente de CPU, então o comando simples basta ali.

A biblioteca de embeddings acrescenta cerca de 700 MB à instalação, quase tudo PyTorch. O modelo padrão (cerca de 180 MB) é baixado do hub do Hugging Face na primeira vez que é usado. Atrás de um firewall, aponte esse download para um espelho com a configuração `embedding.hub_endpoint`; veja [Runtime Settings](admin.md#runtime-settings).

**Requisitos de plataforma.** `provisa run` exige Python 3.12 e uma plataforma com wheel do
pgserver: linux x86_64, macOS ou Windows x86_64. Linux aarch64 não tem wheel do pgserver nem
distribuição de código-fonte, então o nível embutido não roda lá. Use o nível de container em
aarch64.

---

## Opções compartilhadas {: #shared-options }

Vários subcomandos chamam a API HTTP do Provisa. Eles compartilham três flags e duas variáveis
de ambiente.

| Flag | Padrão | Fallback de variável de ambiente |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _(nenhum)_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300 (30 para `maintenance`) | _(nenhum)_ |

`--api` é a URL base de uma instância do Provisa em execução. Com multi-inquilino, o host nomeia a organização, então `https://acme.provisa.org` leva ao inquilino acme. `--token` é um token Bearer. Quando vazio, nenhum cabeçalho `Authorization` é enviado, que é o que um deployment sem autenticação espera.

Defina ambas as variáveis no seu ambiente de CI para evitar repeti-las a cada chamada:

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

Subcomandos que aceitam essas flags: `api`, `query`, `explain`, `metadata export`, todo subcomando `env` (`list`, `show`, `create`, `delete`, `bind`, `diff`, `merge`, `deploy`, `revert`, `redo`, `fetch`, `push`, `pull`), `maintenance on`, `maintenance off`, `maintenance status`.

---

## start-ui-install.sh --faulthandler

`./start-ui-install.sh --faulthandler` executa o backend com `PYTHONFAULTHANDLER=1` e registra `SIGUSR1` no processo do backend e em seus filhos de recarga. Enquanto o backend está travado, `kill -USR1 <pid>` grava a pilha de cada thread no log do backend (`backend.log` no diretório de logs) e o processo continua em execução. Na inicialização, o script imprime o pid do backend e o comando. Um filho de recarga imprime seu próprio pid no log quando inicia. Sem a flag nada muda. Ela se combina com as outras flags, por exemplo `--demo --faulthandler`.

---

## provisa run

Inicia o sistema Provisa embarcado num único processo: o servidor da API e o servidor dos arquivos estáticos e do proxy da UI. Docker, Node e serviços externos não participam.

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### Flags

| Flag | Padrão | Notas |
| --- | --- | --- |
| `--demo` | desligado | Carrega a demo empacotada, com domínios de exemplo pet-store e shelter sobre SQLite embutido |
| `--host` | `127.0.0.1` | Endereço de bind para ambos os servidores |
| `--api-port` | `8000` | Porta do servidor de API |
| `--ui-port` | `3000` | Porta do servidor estático/proxy da UI |
| `--no-browser` | desligado | Pula a abertura de um navegador quando a UI estiver pronta; ainda imprime a URL |
| `--reset` | desligado | Descarta e reconstrói o armazenamento do plano de controle embutido antes de iniciar; use após um upgrade do Provisa se a inicialização reportar incompatibilidade de esquema |
| `--data-dir` | `~/.provisa/native` | Diretório que armazena o cluster PostgreSQL embutido e o cache de extensões DuckDB |
| `--mode` | `every` | Modo de processo: `every` atende requisições e executa o trabalho em segundo plano; `query` apenas atende requisições; `coordinator` apenas executa o trabalho em segundo plano. Veja [Como escalar](how-to-scale.md) |
| `--region` | _(nenhuma)_ | A região da plataforma que este nó atende. Obrigatória quando a plataforma declara regiões; recusada quando não declara nenhuma. Definida por `PROVISA_REGION` |

### Variáveis de ambiente {: #environment-variables }

`provisa run` lê várias variáveis adicionais antes de os servidores HTTP iniciarem.
Defina-as para sobrepor os padrões que `load_profile("native", ...)` aplicaria de outra forma.

| Variável | Efeito |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | Substitui o motor DuckDB embutido por um coordenador Trino fornecido pelo cliente |
| `PROVISA_ENGINE_URL` | Forma alternativa de apontar para um motor de federação externo |
| `PROVISA_CONFIG` | Arquivo de config a carregar; `--demo` define isso para a config de demo empacotada |
| `PROVISA_DEMO` | Definida como `1` por `--demo`; marca a sessão como uma execução de demo |
| `PROVISA_DEMO_DIR` | Caminho para o diretório de dados de exemplo da demo; definido por `--demo` |
| `PROVISA_DUCKDB_EXT_DIR` | Diretório de extensões DuckDB pré-preparado; preenchido uma vez por `python -m provisa.runtime_deps.stage_assets` na primeira inicialização; em um checkout de código-fonte, ausente significa o diretório por usuário do DuckDB, preenchido por `scripts/stage_duckdb_extensions.py`. Nada é baixado em tempo de execução |
| `PROVISA_MODE` | Modo de processo deste nó: `every`, `query` ou `coordinator`. Definido automaticamente por `--mode`; defina-o diretamente para lançamentos em contêiner ou VM que contornam a CLI |
| `PROVISA_REGION` | Região da plataforma deste nó. Definida automaticamente por `--region`; espelha as mesmas regras |

### Sequência de inicialização {: #startup-sequence }

1. Verificação de plataforma: aborta com uma mensagem clara em Python não suportado ou pgserver ausente.
2. `--reset` (se solicitado): descarta o cluster PostgreSQL embutido; ele é reconstruído na etapa seguinte.
3. Config de demo (se `--demo`): define `PROVISA_CONFIG` e `PROVISA_DEMO_DIR`.
4. Ambiente embutido: inicia o model store PostgreSQL, resolve sua URL de socket, e
   prepara extensões DuckDB offline se `provisa-duckdb-ext` estiver instalado.
5. Verificação de desvio de esquema: varre o model store ativo em busca de colunas ausentes. Se alguma for
   encontrada, imprime uma dica de `--reset` e sai com código 1. V1 não tem migrações; uma coluna adicionada em uma
   release mais nova exige um reset.
6. Ambos os servidores iniciam concorrentemente. O anunciador de prontidão consulta `GET /ready` (não `/health`, porque o endpoint `/ready` confirma que o armazenamento está conectado e o motor está aquecido) e abre o navegador quando ele retorna 200.

### Códigos de saída {: #exit-codes }

| Código | Significado |
| --- | --- |
| 0 | Encerramento limpo (Ctrl-C) |
| 1 | Erro de inicialização (verificação de plataforma falhou, config de demo ausente, desvio de esquema detectado) |

### Exemplo {: #example }

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

Verifica e instala um arquivo de licença offline. O arquivo é o `license.json` emitido
pela provisa.dev.

```
provisa license apply <file>
```

| Argumento | Notas |
| --- | --- |
| `file` | Caminho para o arquivo de licença; expansão de `~` é aplicada |

Código de saída 0 significa que a licença é válida e foi instalada. Código de saída 1 significa
que foi rejeitada; o motivo é impresso no stderr.

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

Mostra o ID da máquina, o estado do trial, os dias decorridos e a validade da licença.

```
provisa license status
```

Sem flags. Imprime cinco linhas (ID da máquina, data do primeiro registro, dias decorridos, estado do teste e estado da licença) e sai com 0.

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

Dispara a publicação de metadados sob demanda do servidor em execução. O comando envia para `POST /admin/syncing/publish`, a publicação que o **Publish now** da página Context Sync executa, para cada entrada cuja direção inclui Export, então os dois caminhos enviam o mesmo snapshot completo.

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Padrão | Notas |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`, depois `http://127.0.0.1:8000` | Sob multilocação o host nomeia a organização |
| `--token` | `$PROVISA_API_TOKEN` | Token Bearer para uma identidade que detém `org_settings`; omita em implantações não autenticadas |
| `--timeout` | `300` | Segundos antes de a chamada HTTP ser abandonada |

| Código de saída | Significado |
| --- | --- |
| 0 | Todo ativo publicado |
| 1 | Publicação parcial ou falha de conexão; erros por ativo são impressos no stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

[Exportação de Metadados](metadata-export.md#from-the-command-line) traz a referência completa de configuração, com provedores, credenciais, `reconcile_cron` e o conteúdo do snapshot.

---

## provisa api {: #provisa-api }

Chame qualquer endpoint de uma instância em execução. Um único comando genérico cobre toda rota que a API oferece, sem código por recurso. As verificações do servidor se aplicam como a qualquer outro chamador.

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Argumento / Flag | Notas |
| --- | --- |
| `METHOD` | Um entre `GET`, `POST`, `PUT`, `PATCH`, `DELETE` |
| `PATH` | Caminho na instância, incluindo qualquer query string; a URL base da instância é acrescentada na frente |
| `--data` | Corpo da requisição em JSON. Passe o texto diretamente, `@file` para ler um arquivo, ou `@-` para ler da entrada padrão |
| `--api` | Veja [Opções compartilhadas](#shared-options) |
| `--token` | Token bearer; padrão `$PROVISA_API_TOKEN` |
| `--timeout` | Padrão 30 s |

A saída padrão é o corpo da resposta, byte a byte, tanto em caso de recusa quanto de sucesso, de modo que o código de erro de uma recusa fica ali para ser lido. O status HTTP não é ecoado, a menos que seja um erro, que imprime `HTTP <status>` no stderr.

| Código de saída | Significado |
| --- | --- |
| 0 | A instância respondeu com um status de sucesso |
| 1 | A instância respondeu com um status de erro, ou não pôde ser alcançada |
| 2 | Erro de uso; nenhuma chamada foi feita |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query {: #provisa-query }

Envie uma instrução em qualquer linguagem a uma instância em execução e leia a resposta. Ela passa pelo mesmo endpoint que um cliente usa (SQL sobre HTTP ou pgwire, GraphQL, Cypher sobre Bolt, SPARQL, Arrow Flight, gRPC, REST ou MCP), então os direitos, as regras de linha, as máscaras e as recusas do papel são os do servidor.

Não há modo interativo. Use psql pelo pgwire para SQL e cypher-shell pelo Bolt para Cypher.

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| Argumento / Flag | Notas |
| --- | --- |
| `LANGUAGE` | Um entre `sql`, `graphql`, `cypher`, `sparql`, `grpc`, `rest`, `mcp` |
| `STATEMENT` | O texto da instrução (`sql`, `graphql`, `cypher`, `sparql`), o nome do tipo gRPC (`grpc`), o caminho e a query string (`rest`), ou o nome da ferramenta (`mcp`). Passe `-` para ler da entrada padrão |
| `--file` | Lê a instrução deste arquivo em vez disso |
| `--arguments` | Um objeto JSON: variáveis GraphQL, parâmetros Cypher, o corpo da requisição gRPC ou os argumentos da ferramenta MCP |
| `--role` | Obrigatório. O papel sob o qual a instrução roda; define `X-Provisa-Role` |
| `--org` | A organização; define `X-Org-Provisa` |
| `--expect-refused CODE` | Sai com 0 apenas quando a instrução é recusada com exatamente este código de erro |
| `--api` | Veja [Opções compartilhadas](#shared-options) |
| `--token` | Token bearer; padrão `$PROVISA_API_TOKEN` |
| `--mcp-url` | Endpoint MCP; padrão `$PROVISA_MCP_URL` |
| `--timeout` | Padrão 300 s |

A saída padrão é um documento JSON, com as chaves ordenadas. O stderr traz a linha de status (`refused: <code>: <detail>` ou `failed: <code>: <detail>`).

| Código de saída | Significado |
| --- | --- |
| 0 | Respondida, ou recusada com o código que `--expect-refused` nomeia |
| 1 | Recusada: a instância rejeitou a instrução (HTTP 4xx) |
| 2 | Erro de uso |
| 3 | `--expect-refused` não foi atendido: a instrução foi respondida, ou recusada com outro código |
| 4 | Falhou: a instância não pôde ser alcançada, ou respondeu 5xx |

Passe `--expect-refused` com o código de erro completo. Uma instrução com erro de digitação também é recusada, e uma asserção sem código passaria nela.

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain {: #provisa-explain }

Mostre o SQL que uma instrução em qualquer linguagem produz. Valem todas as mesmas flags de `query`; o servidor executa cada etapa de compilação e governança e então devolve o plano em vez de executá-lo.

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

A flag `--analyze` executa a instrução e relata tempos reais junto com o plano. Sem ela, nada é executado.

A saída padrão é um documento JSON com:

| Chave | Conteúdo |
| --- | --- |
| `semantic` | A instrução como o compilador a analisou, com as views expandidas |
| `governed` | A instrução depois de aplicadas as regras de governança |
| `optimized` | A instrução depois do otimizador, com as regras que dispararam |
| `route` | Qual motor a executará, e por quê |
| `native` | A instrução no dialeto SQL do motor de destino |
| `engine_plan` | O plano de consulta do próprio motor (quando disponível) |
| `timings` | Tempos reais de execução (apenas com `--analyze`) |

Uma instrução que o papel não tem permissão de executar imprime a recusa e sai com 1.

Os códigos de saída são os mesmos de `provisa query`.

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

Executa o ciclo de vida dos ambientes contra um Provisa em execução. Cada subcomando é uma chamada à
API de administração que a interface chama; a CLI não decide nada. A lista do que uma cópia leva, as regras de
merge e de remoção, o vínculo, a proteção e os direitos do chamador são do servidor, então valem
seja qual for a forma como a operação é invocada.

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### Flags que todo subcomando aceita {: #flags-every-subcommand-takes }

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--org` | sim | Organização que contém o ambiente |
| `--json` | não | Imprime a resposta da API como JSON, para um script |
| `--api` | não | Veja [Opções compartilhadas](#shared-options) |
| `--token` | não | Token bearer de uma identidade que pode executar a operação |
| `--timeout` | não | Segundos; padrão 300 |

Os subcomandos que agem sobre um ambiente também aceitam `--env ENV` (obrigatório). `list`, `diff`,
`merge` e `fetch` não; `diff` e `merge` nomeiam seus ambientes com `--from` e `--into`.

### Códigos de saída {: #exit-codes_1 }

| Código | Significado |
| --- | --- |
| 0 | Feito, ou um ensaio que não aplicou nada |
| 1 | Recusado. O código da regra que recusa é impresso em stderr como `refused (<code>): <detail>`; com `--json` é `{"refused": {...}}` em stdout |
| 2 | Proposto, não aplicado: o ambiente de destino está protegido e a mudança aguarda uma aprovação |

O código de saída 2 é intencional. Um pipeline que tratasse uma aprovação pendente como um deploy liberado
estaria errado.

### provisa env list

Lista os ambientes da organização, com o estado de cada um e o build em que ele está. O estado é `absent`, `present, inert` (o modelo está ali e nenhuma das suas fontes está vinculada) ou `ready`, com o número de fontes vinculadas. Nenhuma flag além das compartilhadas.

```
provisa env list --org ORG [--json]
```

### provisa env show

Mostra um ambiente, o seu estado e o seu build atual. Sai com 1 e `environments.unknown` quando o ambiente não existe.

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

Cria um ambiente que contém o modelo de outro, com seus dados escolhidos na criação. A API
decide quais escolhas o chamador pode fazer.

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--env` | sim | Nome do novo ambiente |
| `--from` | não | Ambiente de partida; padrão `prod` |
| `--data-mode` | sim | `inherit`, `unbound`, `test_fake` ou `test_synthetic`: as conexões do ambiente `--from`, copiadas tal como estão escritas lá, nenhuma até que vincule as suas, ou dados de teste |
| `--mutation-handling` | não | `refused`, `reversible` ou `direct`; padrão `refused` |
| `--expires-at` | não | Instante ISO-8601 após o qual o ambiente é excluído |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

Aposenta um ambiente. Seus branches só saem quando nomeados.

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| Flag | Notas |
| --- | --- |
| `--delete-branch` | Exclui também seu branch |
| `--delete-remote-branch` | Exclui também seu branch no remoto |

### provisa env bind

Define onde uma das fontes de um ambiente se conecta. A vinculação vale imediatamente, e a identidade precisa da capacidade `environment_data`.

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--env` | sim | Ambiente cuja fonte é vinculada. `prod` é recusado com `environments.prod_immutable` |
| `--source` | sim | Id da fonte a vincular |
| `--binding` | sim | `own` dá ao ambiente uma conexão própria, `copied` copia de novo a conexão do pai, e `unbound` deixa a fonte sem conexão |
| `--host` | não | Host da conexão própria do ambiente |
| `--port` | não | Porta da conexão própria do ambiente, um inteiro |
| `--database` | não | Banco de dados da conexão própria do ambiente |
| `--username` | não | Usuário da conexão própria do ambiente |
| `--path` | não | Caminho de arquivo da conexão própria do ambiente, para uma fonte de arquivos |
| `--password-env VAR` | não | Nome da variável de ambiente que contém a senha |

As flags de conexão e `--password-env` vão com `--binding own`. Dê a conexão inteira: nada é tirado da que a fonte tinha, então uma flag omitida é salva vazia. Uma conexão sem algo de que o tipo da fonte precisa é recusada com `environments.data_refused`, nomeando o que falta, e a fonte mantém a vinculação que tinha. Uma fonte PostgreSQL precisa de `--host`, `--port` e `--database`, por exemplo. Alguns tipos precisam de configurações que não têm flag aqui, como o caminho HTTP de um warehouse do Databricks ou o registro de uma API REST. Edite essas fontes na página Sources do ambiente.

Enviar uma flag de conexão ou `--password-env` com `copied` ou `unbound` é recusado com `environments.data_refused`. Como `copied` mostra as linhas reais do pai, a identidade também precisa ter permissão para lê-las lá.

Não há flag `--password`, porque qualquer processo no host pode ler os argumentos de um comando. Coloque a senha em uma variável de ambiente e passe o nome da variável. Se essa variável não está definida ou está vazia, o comando sai com 1 antes de chamar a API. Cada vinculação `own` substitui a senha armazenada, então passe `--password-env` toda vez que a conexão precisar de uma; sem ela, a senha armazenada fica vazia.

| Código de saída | Significado |
| --- | --- |
| 0 | Vinculada |
| 1 | Recusada pela API, ou a variável de `--password-env` não está definida ou está vazia |
| 2 | Erro de uso, como uma flag ausente ou um `--binding` desconhecido; nenhuma chamada foi feita |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

Informa o que faria o merge de um ambiente em outro. É um GET de `merge-preview`, então
não pode escrever; entregue-o a um runner que não deve mudar nada.

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--from` | sim | Ambiente de onde se faz o merge |
| `--into` | sim | Ambiente para onde se faz o merge |
| `--removals` | não | Remove também do destino o que a fonte não tem mais |
| `--select PATH` | não | Limita o merge a este objeto, pelo seu caminho no modelo (`metrics/revenue.yaml`); repita para mais. O que ele exige e falta ao destino é levado junto e listado |

### provisa env merge

Faz o merge de um ambiente em outro, por identidade.

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--from` | sim | Ambiente de onde se faz o merge |
| `--into` | sim | Ambiente para onde se faz o merge |
| `--removals` | não | Remove também do destino o que a fonte não tem mais |
| `--select PATH` | não | Limita o merge a este objeto, pelo seu caminho no modelo (`metrics/revenue.yaml`); repita para mais. O que ele exige e falta ao destino é levado junto e listado |
| `--dry-run` | não | Imprime o relatório de merge sem aplicar nada |
| `--message` | não | O que o merge faz; obrigatório para aplicar |
| `--retire-source` | não | Exclui a fonte depois que seu trabalho chegar |
| `--retire-remote` | não | Com `--retire-source`, exclui também o branch da fonte no remoto |

### provisa env deploy

Implanta o modelo de uma ref git em um ambiente, tornando essa árvore o modelo atual do ambiente
. É o comando que um pipeline de implantação executa; um deploy é sempre uma
invocação com uma identidade contra um plano de controle nomeado.

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--env` | sim | Ambiente que terá o modelo implantado |
| `--ref` | sim | Branch ou commit do repositório da organização |
| `--dry-run` | não | Informa o que o deploy faria; não aplica nada |
| `--message` | não | Nota levada para uma solicitação de aprovação quando o destino está protegido |

Uma carga em um ambiente existente nunca aplica funções. Não há `--seed`; a API recusa um seed
com `environments.seed_only_at_creation`.

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

Leva um ambiente de volta a um build anterior. Sem `--to`, volta um commit
no histórico próprio do ambiente. Com `--to`, é o deploy comum desse build.

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| Flag | Obrigatória | Notas |
| --- | --- | --- |
| `--env` | sim | Ambiente a reverter |
| `--to` | não | Build a implantar; padrão é o anterior ao build atual |
| `--message` | não | Nota levada para uma solicitação de aprovação |

### provisa env redo

Avança de novo em direção ao build de onde um revert partiu.

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

Busca os branches remotos da organização no seu repositório Provisa. Execute antes de um deploy
quando quiser nomear `origin/<branch>`. O Provisa nunca o executa por temporizador.

```
provisa env fetch --org ORG
```

Imprime uma linha por branch buscado, `origin/<name>  <sha12>`.

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

Envia o branch de um ambiente para o remoto da organização. Imprime `nothing to send` quando
não há nada a enviar.

```
provisa env push --org ORG --env ENV
```

### provisa env pull

Aplica o que o remoto tem para um ambiente. Imprime
`<env> already holds what the remote does` quando não há nada a aplicar. O código de saída 2 vale como
no deploy.

```
provisa env pull --org ORG --env ENV
```

Para a explicação completa das classes de ambiente, das regras de proteção, dos relatórios de merge e do
ciclo de vida das aprovações, veja [Ambientes](environments.md#the-env-cli-commands).

---

## provisa maintenance on

Exibe o banner de manutenção programada no deployment. Rode isto antes de um trabalho planejado que derrube o plano de dados. Trocar `var.engine_cluster_mode` é um exemplo, porque substitui o cluster do motor e cada shard nele.

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Notas |
| --- | --- |
| `--message` | Sobrepõe o texto padrão da implantação; o padrão é a mensagem padrão do servidor |
| `--ends-at` | Instante ISO-8601 em que o trabalho deve terminar, ex. `2026-08-14T22:30:00Z`; o padrão é sem estimativa |
| `--api` | Veja [Opções compartilhadas](#shared-options) |
| `--token` | Token Bearer para uma identidade que detém `platform_settings` |
| `--timeout` | Padrão 30 s |

Imprime o estado resultante do banner e sai com 0. Levanta `SystemExit` em caso de falha de HTTP
ou conexão.

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

Limpa o banner de manutenção assim que o trabalho é concluído.

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Imprime o estado resultante do banner (active: false) e sai com 0.

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

Mostra o estado atual do banner de manutenção sem alterá-lo.

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Imprime o estado do banner e sai com 0.

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## Referência rápida {: #quick-reference }

| Comando | O que faz |
|---|---|
| `provisa run` | Inicia a API + UI embutidas |
| `provisa run --demo` | Inicia com dados de exemplo pet-store / shelter |
| `provisa run --reset` | Reconstrói o model store antes de iniciar |
| `provisa run --mode query` | Inicia como um nó somente de consultas (implantação escalada) |
| `provisa run --mode coordinator` | Inicia como um nó somente de trabalho em segundo plano (implantação escalada) |
| `provisa run --mode query --region REGION` | Inicia como um nó de consultas em uma região nomeada |
| `provisa license apply <file>` | Instala um arquivo de licença offline |
| `provisa license status` | Mostra o ID da máquina e o estado de trial / licença |
| `provisa metadata export` | Publica o snapshot de metadados sob demanda |
| `provisa api METHOD PATH` | Chama qualquer endpoint de uma instância em execução |
| `provisa query LANG STATEMENT --role ROLE` | Executa uma instrução como um cliente faria |
| `provisa explain LANG STATEMENT --role ROLE` | Mostra o SQL que uma instrução produz |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | Mostra o plano e o cronometra |
| `provisa env list --org ORG` | Lista os ambientes da organização e seus builds |
| `provisa env show --org ORG --env ENV` | Mostra um ambiente |
| `provisa env create --org ORG --env ENV --data-mode MODE` | Cria um ambiente a partir de outro |
| `provisa env delete --org ORG --env ENV` | Aposenta um ambiente |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | Vincular uma das fontes de um ambiente |
| `provisa env diff --org ORG --from A --into B` | Prévia de um merge (somente leitura) |
| `provisa env merge --org ORG --from A --into B` | Faz o merge de um ambiente em outro |
| `provisa env deploy --org ORG --env ENV --ref REF` | Implanta uma ref em um ambiente |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | Volta um commit, ou implanta um build |
| `provisa env redo --org ORG --env ENV` | Avança de novo |
| `provisa env fetch --org ORG` | Busca os branches remotos no repositório Provisa |
| `provisa env push --org ORG --env ENV` | Envia o branch de um ambiente ao remoto |
| `provisa env pull --org ORG --env ENV` | Aplica o que o remoto tem |
| `provisa maintenance on` | Ativa o banner de manutenção |
| `provisa maintenance off` | Limpa o banner de manutenção |
| `provisa maintenance status` | Mostra o estado atual do banner |

## Veja também {: #see-also }

- [Environments](environments.md): modelo de ambiente, ambientes protegidos, ciclo de vida de aprovação de deploy
- [Metadata Export](metadata-export.md): provedores de catálogo, configuração, e o que o snapshot contém
- [Deployment](deployment.md): nível de container e implantação em nuvem
- [Como escalar](how-to-scale.md): modos de processo, nós de consulta, coordenadores e regiões
