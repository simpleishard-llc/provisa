# Início Rápido para Desenvolvedores {: #developer-quick-start }

Para avaliar o Provisa sem compilar a partir do código-fonte, veja o [Início rápido](index.md): baixe o instalador para macOS, Windows ou Linux e rode `provisa start`.

Para experimentar a demo a partir do PyPI, em Python 3.12:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Os extras acrescentam capacidades: `provisa[vector]` acrescenta a biblioteca em que rodam os modelos de embeddings locais (a busca no catálogo, a biblioteca de referência) e `provisa[demo]` o verificador que executa a varredura de qualidade de dados da demo. No Linux, acrescente `--extra-index-url https://download.pytorch.org/whl/cpu` a uma instalação com `vector` para obter o torch somente de CPU. A [referência da CLI](cli.md) trata da instalação com mais detalhes.

Este guia explica como rodar o Provisa **a partir do repositório**, quando você está desenvolvendo, depurando ou contribuindo.

---

## Pré-requisitos {: #prerequisites }

- **Docker Desktop** (em execução)
- **Python 3.12+**
- **Node.js 24.12+**
- **Git**
- **Rust** (`cargo`, do [rustup](https://rustup.rs) ou `brew install rust`). `start-ui.sh` e `start-ui-install.sh` compilam `provisa._encoders`, os codificadores Rust usados por pgwire, gRPC e JSON, com `rust/build-local.sh` quando `provisa/_encoders.so` está ausente ou é mais antigo que seus fontes em `rust/`, e param se o `cargo` estiver ausente ou a compilação falhar.

---

## 1. Clonar e configurar {: #1-clone-and-set-up }

```bash
git clone https://github.com/simpleishard-llc/provisa.git
cd provisa
./setup.sh
```

`setup.sh` verifica uv, Rust, Node.js, Go e Docker em relação às versões fixadas pelo dev container (`.devcontainer/devcontainer.json`) e oferece instalar os que faltam ou estão desatualizados (`./setup.sh --yes` instala sem perguntar; o Docker é opcional e necessário apenas para os testes em contêineres e as pilhas de demonstração). Em seguida sincroniza as dependências Python bloqueadas em `.venv/` (compilando os codificadores Rust), executa `npm ci` em `provisa-ui` e configura os git hooks em `.githooks/`. Pode ser executado novamente sem risco.

---

## 2. Iniciar tudo {: #2-start-everything }

```bash
./start-ui.sh
```

Antes de os serviços Docker iniciarem, o script verifica se o `.venv` está em sincronia com o `uv.lock`. Se não estiver (por exemplo, depois de um `git pull` que alterou uma dependência), ele encerra imediatamente e imprime o comando de correção:

```
.venv is out of step with uv.lock. Run:
  UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --inexact
```

Execute esse comando e depois execute `./start-ui.sh` novamente.

Quando terminar de iniciar, você verá:

```yaml
Provisa running:
  Backend: http://localhost:8001  (logs: .logs/server.log)
  UI:      http://localhost:3000
```

**O que ele inicia:**

- Serviços centrais do Docker Compose (`docker-compose.core.yml`) — PostgreSQL, PgBouncer, Trino, Redis
- Overlay de desenvolvimento do Docker Compose (`docker-compose.dev.yml`) — MinIO, Kafka, MongoDB, Elasticsearch, Neo4j, Fuseki, Debezium, Schema Registry
- API de backend na porta 8001 (hot-reload em mudanças em `provisa/` e `config/`)
- Servidor de desenvolvimento Vite da UI na porta 3000 (HMR)
- Rastreamento OpenTelemetry e Grafana em `http://localhost:3100`. A stack de observabilidade (OTel Collector, Prometheus, Tempo, Grafana) é um perfil docker-compose `observability` opcional, desligado por padrão na plataforma; o `start-ui.sh` a liga por conveniência no desenvolvimento, a menos que você passe `--no-observability`.

**Ctrl+C** para tudo (backend, UI e todos os serviços Docker) e reverte quaisquer patches de configuração.

**Ctrl+R** reinicia apenas o backend (útil após uma mudança de configuração que o hot-reload não capta).

### Opções {: #options }

`--no-observability` — Desabilita o rastreamento distribuído. Por padrão, `start-ui.sh` baixa o agente Java do OpenTelemetry se ainda não estiver presente, aplica patch no `jvm.config` do Trino para carregá-lo, e inicia o coletor OTel, Prometheus, Tempo e Grafana. Passe `--no-observability` para pular tudo isso. O patch do `jvm.config` é revertido no Ctrl+C.

`--seed-data` — Popula o Kafka com dados de demonstração depois que os serviços Docker estão saudáveis. Não executado por padrão.

`--keep-docker` — Deixa os serviços do Docker Compose rodando após o Ctrl+C em vez de chamar `docker compose down`.

`--reset-volumes` — Apaga todos os volumes Docker e reinicia com um estado limpo. Útil para recuperação de falha do Docker.

`--demo` — Inicia fontes de dados de demonstração adicionais (esquema pet-store PostgreSQL, mock OpenAPI petstore, SQLite, e um GraphQL remoto). Popula usuários e pedidos do petstore automaticamente.

`--source=<name>` (somente `start-ui-install.sh`, repetível) — Provisiona uma fonte de dados opcional junto com `--demo`. Cada nome mapeia para `demo/sources/<name>/`. O início chama `demo/sources/provision.py up`, que inicia o `compose.yml` da fonte como seu próprio projeto Docker Compose (`provisa-demo-<name>`), aguarda seu health check, e roda `prime.py` quando a fonte tem um para popular dados. O início então grava uma config wrapper em `${PROVISA_HOME:-~/.provisa}/demo/provisa-with-sources.yaml` que inclui a config base mais o `fragment.yaml` de cada fonte, e inicializa a partir dela.

O mesmo `provision.py` é o que a suíte end-to-end da UI chama para levantar essas fontes (sob o prefixo de projeto `provisa-e2e-<name>` em suas próprias portas), então os dados de seed que uma demo mostra e as linhas que a suíte verifica são definidos uma única vez.

Sob um início via Docker (sem `--demo`/`--native`) o coordenador é um container, então cada fonte é conectada à rede da stack central e registrada como `<name>:<container port>`; sob um início nativo ela é registrada como `localhost:<published port>`. Uma fonte cujo arquivo `demo/sources/<name>/engine` nomeia um motor que o início não executa é recusada.

Fontes incluídas:

| Nome | Porta(s) | Notas |
|------|---------|-------|
| `neo4j` | HTTP 27474, Bolt 27687 | Duas tabelas Cypher (`adopter`, `adopter_referral`); grafo semeado por `seed.cypher`; tabelas registradas a partir do fragment |
| `mongodb` | 27117 | Fonte registrada; coleção `product_reviews` semeada por `db/mongo-init.js`; registre tabelas manualmente através de Register Table |
| `redis` | 26379 | Fonte registrada; hashes `support_agent:*` e `agent_status:*` semeados por `prime.py`; cada prefixo se registra como uma tabela através de Register Table |
| `cassandra` | 29042 | Fonte registrada; `shelter_ops.intake_events` semeada por `prime.py` (requer o extra `cassandra`); o keyspace se registra como um esquema através de Register Table |
| `sparql` | 23030 | Apache Jena Fuseki; fonte e uma tabela apoiada em consulta (`volunteer`) registradas a partir do fragment, grafo semeado por `prime.py`; mais tabelas através de Register Table (query + Preview) |
| `prometheus` | 29090 | Fonte registrada; o servidor faz scrape de si mesmo, então `up` e as métricas `prometheus_*` se registram como tabelas através de Register Table |
| `elasticsearch` | 29200 | Fonte e mapeamento de índice registrados; índice `support_tickets` semeado por `prime.py`; lido via HTTP pelo motor nativo, através do conector no Trino |
| `splunk` | mgmt 8089, HEC 8088 | Fonte registrada com autenticação por token e `disable_ssl_validation` (o certificado do container é autoassinado); um índice, sete eventos shelter-alert e o Data Model `shelter_alerts` semeados por `prime.py`, que também gera o token de API que o fragment lê como `PROVISA_DEMO_SPLUNK_TOKEN`. Data Models se registram como tabelas através de Register Table: no Trino através do catálogo `splunk`, e em todo outro motor através do endpoint pgwire do driver do Splunk, que o motor conecta |
| `chinook` | 25433 | Postgres contendo o subconjunto Chinook em snake_case que a amostra de metadados do Hasura rastreia, semeado por `prime.py` a partir de `tests/fixtures/hasura_v2_t1_seed.sql`; fonte registrada a partir do fragment, e a fonte na qual uma importação Hasura v2 de `tests/fixtures/hasura_v2_t1_metadata.json` pousa |

`--idp=basic|firebase` — Habilita um provedor de identidade para autenticação. Sem essa flag, o backend roda sem provedor de autenticação e todas as requisições são tratadas como `admin`.

---

## 3. Conectar uma fonte de dados {: #3-connect-a-data-source }

O Provisa lê um único arquivo de configuração, o que `PROVISA_CONFIG` nomeia. Adicione a fonte na lista `sources:` de nível superior e cada tabela na lista `tables:` de nível superior. Uma instalação nova roda sem domínios, então toda tabela é salva no domínio padrão, `default`; Admin > Domains ativa os domínios depois:

```yaml
sources:
  - id: my-pg
    type: postgresql
    host: localhost
    port: 5432
    database: mydb
    username: myuser
    password: ${env:MY_DB_PASSWORD}

tables:
  - source_id: my-pg
    domain_id: default
    schema: public
    table: orders
    columns:
      - {name: id, data_type: integer, visible_to: [analyst]}
      - {name: amount, data_type: numeric, visible_to: [analyst]}
      - {name: region, data_type: varchar, visible_to: [analyst]}
      - {name: customer_id, data_type: integer, visible_to: [analyst]}
```

Cada coluna nomeia as funções que podem lê-la (`visible_to`) e declara o seu `data_type`. O carregador não atribui tipos: uma coluna que o arquivo deixa sem tipo é recusada na inicialização. Para que os tipos sejam descobertos a partir da fonte, registre a tabela pela UI.

Defina a variável de ambiente e o backend a captará no próximo reload:

```bash
export MY_DB_PASSWORD=secret
```

Veja [docs/configuration.md](configuration.md) para a referência YAML completa e todos os tipos de fonte suportados.

---

## 4. Execute sua primeira consulta {: #4-run-your-first-query }

```bash
# GraphQL
curl -s -X POST http://localhost:8001/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}' | jq

# SQL — use the /data/sql endpoint
curl -s -X POST http://localhost:8001/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT id, amount, region FROM orders LIMIT 5"}' | jq
```

Nenhuma autenticação é exigida quando não há uma seção `auth` em `config/provisa.yaml` (o padrão em desenvolvimento). A função padrão é `admin`.

---

## 5. Abra a UI {: #5-open-the-ui }

Abra `http://localhost:3000` em um navegador.

A barra de navegação tem quatro menus de nível superior:

- **Explore** — Explorador de Esquema (`/schema`), editor GraphQL (`/query`), editor Cypher (`/graph`), editor SQL (`/sql`)
- **Model** — Views e Commands
- **Security** — Políticas de segurança em nível de linha e mascaramento de coluna
- **Admin** — Visão geral, domínios, cache, tarefas programadas, saúde do sistema, observabilidade, usuários, organizações, funções

A API GraphQL de administração está em `http://localhost:8001/admin/graphql`.

---

## Solução de problemas {: #troubleshooting }

**Backend não inicia** — verifique `.logs/server.log`. A causa mais comum é uma variável de ambiente ausente ou um conflito de porta na 8001.

**Serviços Docker não saudáveis** — execute `docker compose -f docker-compose.core.yml -f docker-compose.dev.yml ps` para ver qual serviço está travado. O motor de federação leva ~30 segundos na primeira inicialização.

**Conflito de porta na 3000 ou 8001** — `start-ui.sh` mata processos obsoletos nessas portas antes de iniciar. Se outra coisa possui a porta, pare-a manualmente primeiro.

**Início limpo** — pare o script, então execute `./start-ui.sh --reset-volumes` para apagar todos os volumes e reiniciar.

---

## Próximos passos {: #next-steps }

| Objetivo | Doc |
| ------ | ----- |
| Referência completa de configuração YAML | [configuration.md](configuration.md) |
| Segurança em nível de linha, mascaramento de coluna, autenticação | [security.md](security.md) |
| Todos os tipos de fonte suportados | [sources.md](sources.md) |
| Subscriptions em tempo real | [subscriptions.md](subscriptions.md) |
| JDBC, ferramentas de BI, Arrow Flight, Apollo Federation | [integrations.md](integrations.md) |
| Cliente Python | [python-client.md](python-client.md) |
| Implantação em produção | [deployment.md](deployment.md) |
