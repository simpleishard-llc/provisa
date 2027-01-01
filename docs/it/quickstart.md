# Guida rapida per sviluppatori {: #developer-quick-start }

Per provare Provisa senza compilare dai sorgenti, vedi l'[Avvio rapido](index.md): scaricate il programma di installazione per macOS, Windows o Linux ed eseguite `provisa start`.

Per provare invece la demo da PyPI, su Python 3.12:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Gli extra aggiungono funzionalità: `provisa[vector]` aggiunge la libreria su cui girano i modelli di embedding locali (la ricerca nel catalogo, la biblioteca di riferimento) e `provisa[demo]` il controllore che esegue la scansione di qualità dei dati della demo. Su Linux, aggiungete `--extra-index-url https://download.pytorch.org/whl/cpu` a un'installazione con `vector` per ottenere torch solo CPU. Il [riferimento della CLI](cli.md) descrive l'installazione più in dettaglio.

Questa guida spiega come eseguire Provisa **dal repository**, quando sviluppate, fate debug o contribuite.

---

## Prerequisiti {: #prerequisites }

- **Docker Desktop** (in esecuzione)
- **Python 3.12+**
- **Node.js 24.12+**
- **Git**
- **Rust** (`cargo`, da [rustup](https://rustup.rs) o `brew install rust`). `start-ui.sh` e `start-ui-install.sh` compilano `provisa._encoders`, gli encoder Rust usati da pgwire, gRPC e JSON, con `rust/build-local.sh` quando `provisa/_encoders.so` manca o è più vecchio dei sorgenti in `rust/`, e si fermano se `cargo` manca o la compilazione fallisce.

---

## 1. Clonare e configurare {: #1-clone-and-set-up }

```bash
git clone https://github.com/simpleishard-llc/provisa.git
cd provisa
./setup.sh
```

`setup.sh` verifica uv, Rust, Node.js, Go e Docker rispetto alle versioni fissate dal dev container (`.devcontainer/devcontainer.json`) e propone di installare quelli mancanti o troppo vecchi (`./setup.sh --yes` installa senza chiedere; Docker è facoltativo e serve solo per i test in container e gli stack demo). Poi sincronizza le dipendenze Python bloccate in `.venv/` (compilando gli encoder Rust), esegue `npm ci` in `provisa-ui` e configura i git hook in `.githooks/`. Si può rieseguire senza rischi.

---

## 2. Avviare tutto {: #2-start-everything }

```bash
./start-ui.sh
```

Prima dell'avvio dei servizi Docker, lo script verifica che `.venv` sia allineato a `uv.lock`. Se non lo è, per esempio dopo un `git pull` che ha modificato una dipendenza, termina subito e stampa il comando di correzione:

```
.venv is out of step with uv.lock. Run:
  UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --inexact
```

Eseguite quel comando, poi rilanciate `./start-ui.sh`.

Al termine dell'avvio verrà visualizzato:

```yaml
Provisa running:
  Backend: http://localhost:8001  (logs: .logs/server.log)
  UI:      http://localhost:3000
```

**Cosa viene avviato:**

- Servizi principali Docker Compose (`docker-compose.core.yml`) — PostgreSQL, PgBouncer, Trino, Redis
- Overlay di sviluppo Docker Compose (`docker-compose.dev.yml`) — MinIO, Kafka, MongoDB, Elasticsearch, Neo4j, Fuseki, Debezium, Schema Registry
- API backend sulla porta 8001 (hot-reload alle modifiche di `provisa/` e `config/`)
- Server di sviluppo Vite dell'UI sulla porta 3000 (HMR)
- Tracciamento OpenTelemetry e Grafana su `http://localhost:3100`. Lo stack di osservabilità (OTel Collector, Prometheus, Tempo, Grafana) è un profilo docker-compose opzionale `observability`, spento per impostazione predefinita sulla piattaforma; `start-ui.sh` lo accende per comodità in sviluppo, a meno che non passiate `--no-observability`.

**Ctrl+C** arresta tutto (backend, UI e tutti i servizi Docker) e annulla eventuali patch di configurazione.

**Ctrl+R** riavvia solo il backend (utile dopo una modifica di configurazione non rilevata dall'hot-reload).

### Opzioni {: #options }

`--no-observability` — Disabilita il tracciamento distribuito. Per impostazione predefinita, `start-ui.sh` scarica l'agente Java OpenTelemetry se non già presente, applica una patch al `jvm.config` di Trino per caricarlo e avvia l'OTel collector, Prometheus, Tempo e Grafana. Passare `--no-observability` per ignorare tutto ciò. La patch a `jvm.config` viene ripristinata con Ctrl+C.

`--seed-data` — Popola Kafka con dati demo dopo che i servizi Docker sono in stato integro. Non eseguito per impostazione predefinita.

`--keep-docker` — Lascia i servizi Docker Compose in esecuzione dopo Ctrl+C invece di chiamare `docker compose down`.

`--reset-volumes` — Cancella tutti i volumi Docker e riavvia con uno stato pulito. Utile per il ripristino da un crash di Docker.

`--demo` — Avvia origini dati demo aggiuntive (schema PostgreSQL pet-store, mock OpenAPI petstore, SQLite e un GraphQL remoto). Popola automaticamente utenti e ordini petstore.

`--source=<name>` (solo `start-ui-install.sh`, ripetibile) — Effettua il provisioning di un'origine dati opzionale insieme a `--demo`. Ogni nome corrisponde a `demo/sources/<name>/`. L'avvio chiama `demo/sources/provision.py up`, che avvia il `compose.yml` dell'origine come proprio progetto Docker Compose (`provisa-demo-<name>`), attende il suo health check ed esegue `prime.py` quando l'origine ne ha uno, per popolare i dati. L'avvio scrive poi una configurazione wrapper in `${PROVISA_HOME:-~/.provisa}/demo/provisa-with-sources.yaml` che include la configurazione di base più il `fragment.yaml` di ciascuna origine, ed effettua il boot da essa.

Lo stesso `provision.py` è quello che la suite end-to-end dell'UI chiama per avviare queste origini (sotto il prefisso di progetto `provisa-e2e-<name>` su porte proprie), cosicché i dati demo mostrati e le righe verificate dalla suite sono definiti una sola volta.

Con un avvio Docker (senza `--demo`/`--native`) il coordinator è un container, quindi ogni origine viene collegata alla rete dello stack principale e registrata come `<name>:<container port>`; con un avvio nativo viene registrata come `localhost:<published port>`. Un'origine il cui file `demo/sources/<name>/engine` indica un motore non eseguito dall'avvio viene rifiutata.

Origini fornite:

| Nome | Porte | Note |
|------|---------|-------|
| `neo4j` | HTTP 27474, Bolt 27687 | Due tabelle Cypher (`adopter`, `adopter_referral`); grafo popolato da `seed.cypher`; tabelle registrate dal fragment |
| `mongodb` | 27117 | Origine registrata; collezione `product_reviews` popolata da `db/mongo-init.js`; registrare le tabelle manualmente tramite Registra tabella |
| `redis` | 26379 | Origine registrata; hash `support_agent:*` e `agent_status:*` popolati da `prime.py`; ogni prefisso si registra come tabella tramite Registra tabella |
| `cassandra` | 29042 | Origine registrata; `shelter_ops.intake_events` popolato da `prime.py` (richiede l'extra `cassandra`); il keyspace si registra come schema tramite Registra tabella |
| `sparql` | 23030 | Apache Jena Fuseki; origine e una tabella basata su query (`volunteer`) registrate dal fragment, grafo popolato da `prime.py`; altre tabelle tramite Registra tabella (query + Anteprima) |
| `prometheus` | 29090 | Origine registrata; il server esegue lo scraping di se stesso, quindi `up` e le metriche `prometheus_*` si registrano come tabelle tramite Registra tabella |
| `elasticsearch` | 29200 | Origine e mapping dell'indice registrati; indice `support_tickets` popolato da `prime.py`; letto via HTTP dal motore nativo, tramite il connettore su Trino |
| `splunk` | mgmt 8089, HEC 8088 | Origine registrata con autenticazione a token e `disable_ssl_validation` (il certificato del container è autofirmato); un indice, sette eventi shelter-alert e il Data Model `shelter_alerts` popolati da `prime.py`, che genera anche il token API letto dal fragment come `PROVISA_DEMO_SPLUNK_TOKEN`. I Data Model si registrano come tabelle tramite Registra tabella: su Trino tramite il catalogo `splunk`, e su ogni altro motore tramite l'endpoint pgwire del driver Splunk, a cui il motore si collega |
| `chinook` | 25433 | Postgres contenente il sottoinsieme Chinook in snake_case tracciato dal metadata sample di Hasura, popolato da `prime.py` da `tests/fixtures/hasura_v2_t1_seed.sql`; origine registrata dal fragment, e origine su cui atterra un import Hasura v2 di `tests/fixtures/hasura_v2_t1_metadata.json` |

`--idp=basic|firebase` — Abilita un provider di identità per l'autenticazione. Senza questo flag, il backend viene eseguito senza provider di autenticazione e tutte le richieste vengono trattate come `admin`.

---

## 3. Connettere un'origine dati {: #3-connect-a-data-source }

Provisa legge un solo file di configurazione, quello indicato da `PROVISA_CONFIG`. Aggiungete l'origine sotto il suo elenco `sources:` di primo livello e ogni tabella sotto l'elenco `tables:` di primo livello. Un'installazione nuova gira senza domini, quindi ogni tabella viene salvata sotto il dominio predefinito, `default`; Admin > Domains attiva i domini in seguito:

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

Ogni colonna nomina i ruoli che possono leggerla (`visible_to`) e dichiara il suo `data_type`. Il caricatore non assegna tipi: una colonna che il file lascia senza tipo viene rifiutata all'avvio. Per far individuare i tipi dall'origine, registrate invece la tabella dalla UI.

Impostare la variabile d'ambiente e il backend la rileverà al successivo reload:

```bash
export MY_DB_PASSWORD=secret
```

Per il riferimento YAML completo e tutti i tipi di origine supportati, vedere [docs/configuration.md](configuration.md).

---

## 4. Eseguire la prima query {: #4-run-your-first-query }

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

Non è richiesta alcuna autenticazione quando non è presente una sezione `auth` in `config/provisa.yaml` (impostazione predefinita in sviluppo). Il ruolo predefinito è `admin`.

---

## 5. Aprire l'UI {: #5-open-the-ui }

Aprire `http://localhost:3000` in un browser.

La barra di navigazione ha quattro menu di primo livello:

- **Explore** — Schema Explorer (`/schema`), editor GraphQL (`/query`), editor Cypher (`/graph`), editor SQL (`/sql`)
- **Model** — Viste e Command
- **Security** — Sicurezza a livello di riga e criteri di mascheramento delle colonne
- **Admin** — Panoramica, domini, cache, attività pianificate, stato del sistema, osservabilità, utenti, organizzazioni, ruoli

L'API GraphQL di amministrazione si trova su `http://localhost:8001/admin/graphql`.

---

## Risoluzione dei problemi {: #troubleshooting }

**Il backend non si avvia** — controllare `.logs/server.log`. La causa più comune è una variabile d'ambiente mancante o un conflitto di porta sulla 8001.

**Servizi Docker non integri** — eseguire `docker compose -f docker-compose.core.yml -f docker-compose.dev.yml ps` per vedere quale servizio è bloccato. Il motore di federazione impiega circa 30 secondi al primo avvio.

**Conflitto di porta sulla 3000 o sulla 8001** — `start-ui.sh` termina i processi obsoleti su quelle porte prima dell'avvio. Se qualcos'altro occupa la porta, arrestarlo manualmente prima.

**Avvio pulito** — arrestare lo script, quindi eseguire `./start-ui.sh --reset-volumes` per cancellare tutti i volumi e riavviare.

---

## Prossimi passi {: #next-steps }

| Obiettivo | Documento |
| ------ | ----- |
| Riferimento completo alla configurazione YAML | [configuration.md](configuration.md) |
| Sicurezza a livello di riga, mascheramento delle colonne, autenticazione | [security.md](security.md) |
| Tutti i tipi di origine supportati | [sources.md](sources.md) |
| Sottoscrizioni in tempo reale | [subscriptions.md](subscriptions.md) |
| JDBC, strumenti BI, Arrow Flight, Apollo Federation | [integrations.md](integrations.md) |
| Client Python | [python-client.md](python-client.md) |
| Distribuzione in produzione | [deployment.md](deployment.md) |
