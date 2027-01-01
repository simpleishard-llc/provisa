# Architettura di Provisa {: #provisa-architecture }

## Panoramica {: #overview }

Provisa è un control plane dei dati: un compilatore e un runtime che trasformano le fonti, i motori e gli strumenti che avete già in un data fabric governato e neutrale rispetto ai fornitori, on-premise, nel cloud o a cavallo di entrambi sotto un unico modello. Federazione, metriche, ontologia e governance da un unico modello, per piccoli team e grandi aziende. Fornisce un'API unificata su fonti dati eterogenee, con governance, sicurezza e ottimizzazione delle prestazioni integrate. I client interrogano tramite SQL, GraphQL o Cypher; a tutte e tre si applica la stessa governance.

Il modello è l'unico posto in cui si aggiunge significato. Per ampliarlo, registrate nuove origini di dati o aggregati nel livello di virtualizzazione dei dati. Questo mantiene una separazione pulita, perché nulla può aggiungere semantica fuori dalla piattaforma, ed è ciò che rende possibile una vera governance dei dati. Lo impone il compilatore: il catalogo delle relazioni approvate è la fonte di verità, qualunque sia il linguaggio di query.

Un'unica piattaforma serve letture operative e analitiche. Una query che tocca una sola sorgente va diretta a quella sorgente con il suo driver nativo, e di solito torna in meno di 100 ms, mentre una query che unisce sorgenti gira nel motore di federazione scelto per la scala analitica.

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

## Interfacce di query {: #query-interfaces }

Ogni interfaccia è un trasporto a sé, e tutte e quattro applicano la stessa pipeline di sicurezza (RLS, mascheramento, campionamento, controlli di ruolo). I client non parlano mai direttamente con il motore di federazione. Il linguaggio di query (SQL, GraphQL o Cypher) è indipendente dal trasporto, e più linguaggi possono arrivare sullo stesso trasporto.

| Porta | Trasporto | Linguaggi di query accettati | Caso d'uso |
| ------ | ----------- | -------------------------- | ---------- |
| 8001 | HTTP | GraphQL, SQL, Cypher | Client web, strumenti di BI, curl, consumatori REST |
| 8815 | Arrow Flight (gRPC) | SQL (tramite Arrow Flight SQL) | Strumenti per i dati (Pandas, DuckDB, Spark, ADBC) |
| 50051 | Protobuf gRPC | RPC proto generate per ruolo | Da servizio a servizio con contratti tipizzati |
| configurabile¹ | Protocollo di rete PostgreSQL (pgwire) | SQL | psql, DBeaver, SQLAlchemy, qualsiasi client compatibile con PG |

¹ Impostare `PROVISA_PGWIRE_PORT` (es. 5433). Disabilitato se non impostato o `0`.

### HTTP (Port 8001)

Più endpoint sotto la stessa porta, distinti per path:

| Percorso | Linguaggio | Note |
| ------ | ---------- | ------- |
| `POST /data/graphql` | GraphQL | Letture e mutazioni; hash APQ accettato tramite `extensions.persistedQuery` |
| `POST /data/sql` | SQL | Read-only; no capability gate — governed by object visibility + RLS + masking |
| `POST /data/query` | Cypher | Sola lettura; ruolo standard |
| `POST /query/nl` | Linguaggio naturale | Traduce in SQL/GraphQL/Cypher in base al tipo di origine |
| `GET /data/subscribe/{table}` | GraphQL | Flusso di sottoscrizione SSE |
| `POST /db/{database}/query/v2` | Cypher (compatibile con Neo4j) | Livello di compatibilità con l'API HTTP di Neo4j |
| `POST /admin/graphql` | GraphQL | API di amministrazione (richiede il ruolo superuser/admin) |

Tutti i path restituiscono JSON per impostazione predefinita. `Accept: text/csv`, `application/vnd.apache.parquet`, `application/vnd.apache.arrow.stream` e `application/octet-stream` (dati binari grezzi) sono supportati tramite content negotiation. I risultati che superano la soglia di dimensione configurata vengono reindirizzati automaticamente a un URL S3 firmato.

### Arrow Flight (Port 8815)

Trasporto Arrow colonnare nativo su gRPC. I client inviano un ticket JSON:

```json
{"query": "SELECT name, email FROM customers", "role": "analyst"}
```

e ricevono RecordBatch Arrow, trasmessi in streaming in modalità lazy. Quando il proxy Zaychik Arrow Flight SQL è disponibile, i dati fluiscono come un flusso continuo end-to-end di Arrow record batch:

```text
Client ←(Arrow batches)← Provisa Flight Server ←(Arrow batches)← Zaychik ←(JDBC)← Federation Engine
```

Il risultato completo non viene mai tenuto nella memoria di Provisa: i batch vengono inoltrati man mano che arrivano. Questo fa di Arrow Flight un percorso senza limiti, adatto a risultati di qualsiasi dimensione.

### Protobuf gRPC (Port 50051)

File `.proto` generato automaticamente dallo schema dati, per ruolo. Query in streaming (un messaggio per riga), mutazioni unarie. Server reflection abilitata. Ruolo tramite la chiave dei metadati `x-provisa-role`. La reflection descrive a ogni chiamante il servizio del proprio ruolo.

### Protocollo wire PostgreSQL / pgwire (porta configurabile) {: #postgresql-wire-protocol-pgwire-configurable-port }

Implementa il protocollo wire frontend/backend di PostgreSQL usando la libreria `buenavista`. Qualsiasi client compatibile con PostgreSQL (`psql`, DBeaver, SQLAlchemy con `psycopg2`, JDBC) può connettersi senza modifiche. Accetta solo SQL. La pipeline di governance completa (RLS, mascheramento, permessi di dominio) si applica in modo identico alle connessioni pgwire. Abilitato impostando `PROVISA_PGWIRE_PORT` su una porta diversa da zero.

## Pipeline delle richieste {: #request-pipeline }

Sono accettati tre linguaggi di query, e tutti e tre confluiscono nella governance dopo i propri passi di parsing e compilazione. Tutti e tre possono anche scrivere: le mutation GraphQL, gli `INSERT`, `UPDATE`, `DELETE`, `MERGE` e `TRUNCATE` SQL, e i `CREATE`, `SET` e `DELETE` Cypher diventano SQL e passano dalla stessa ammissione delle scritture. L'interrogazione in sé non ha alcun cancello di capacità. Qualsiasi identità autenticata può interrogare in qualsiasi linguaggio, e i dati sono governati solo da visibilità degli oggetti, RLS e mascheramento.

| Interfaccia | Letture | Scritture | Controllo delle query |
| --- | --- | --- | --- |
| GraphQL (`/data/graphql`) | Yes | Yes (mutations) | None — data-layer governance only |
| SQL (`/data/sql`) | Yes | No | None — data-layer governance only |
| Cypher (`/data/query`) | Yes | No | None — data-layer governance only |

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

**Decisioni di routing:**

| Percorso | Quando |
| --- | --- |
| **Cache** | Result cache hit — evaluated first, serves the stored result with no execution |
| **Cheap-count** | `count(*)`-shaped query over an unmaterialized source that exposes an exact native count — routed to the native count call instead of materializing to count |
| **Diretto** | Origine singola + ha un driver nativo + ha un connettore di federazione |
| **Federazione** | Federazione di più origini, oppure l'origine ha un connettore ma nessun driver |
| **Materialize** | Source has no federation connector — fetch and cache to S3/PG first |
| **Mutazione** | Una scrittura: il driver proprio dell'origine quando esiste; altrimenti il motore, tramite un connettore che scrive nell'origine |

Il routing utilizza l'output dello stage di ottimizzazione post-governance. La governance può AGGIUNGERE origini (predicati subquery RLS); lo stage di ottimizzazione può RIMUOVERLE (inlining di CTE VALUES per hot table, riscritture della cache API, pruning dei rami union). Una query federata che, dopo l'inlining, si riduce a un'unica origine attiva viene quindi rieseguita come diretta.

### Query multi-root {: #multi-root-queries }

Le query GraphQL con più campi root (es. `{ orders { id } customers { name } }`) vengono compilate in query SQL separate ed eseguite indipendentemente. Le richieste SQL e Cypher sono per definizione single-root. I risultati vengono uniti in un'unica risposta:

- I campi sotto la soglia di redirect vengono restituiti inline in `data`
- I campi sopra la soglia vengono reindirizzati, con voci per campo in `redirects`
- I formati binari (Parquet, Arrow) sono supportati solo per query single-root

## Pipeline di query {: #query-pipeline }

Ogni lettura attraversa cinque stadi. GraphQL, Cypher, SPARQL, gRPC e SQL sono punti di ingresso, non stadi — ognuno compila o traduce in SQL semantico prima che la pipeline inizi.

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

### Front-end {: #front-ends }

Un front-end analizza un linguaggio e nomina ciò che legge nei termini del modello. GraphQL si compila direttamente in SQL semantico. Gli endpoint REST descritti dal documento OpenAPI, gli endpoint JSON:API e gRPC costruiscono da ogni richiesta una query GraphQL e la compilano allo stesso modo. L'unica eccezione è `page[total]` di JSON:API, il numero totale di righe, che il trasporto JSON:API compone da sé. Cypher e SPARQL vengono analizzati in un'unica forma di pattern di grafo, condivisa dai due linguaggi di grafo, e quella forma si compila in SQL semantico. L'SQL che scrivete sulle tabelle del modello è già SQL semantico, quindi entra allo stadio successivo. Nessun front-end decide chi può leggere cosa.

### SQL semantico {: #semantic-sql }

L'SQL semantico legge il modello. Le sue tabelle sono qualificate per dominio (`sales.orders`), le sue colonne sono quelle che il modello pubblica e i suoi join sono le relazioni dichiarate. Non dice nulla su dove si trovano i dati.

Una lettura annidata si compila in un'unica pipeline canonica di CTE, uguale per ogni motore e costruita solo dalle relazioni dichiarate. Una CTE radice legge la tabella radice con il suo filtro, il suo ordinamento, il suo limite e il suo offset. Ogni livello verso-molti è una CTE a sé. Unisce la sua tabella alla CTE del genitore sulle chiavi della relazione, prende le prime righe di ogni genitore con `ROW_NUMBER() OVER (PARTITION BY ...)` e le aggrega in una lista JSON per genitore. Il `SELECT` finale legge la CTE radice e fa un left join di ogni livello sulla chiave del genitore. Le letture GraphQL, Cypher e SPARQL che pongono la stessa domanda si compilano nella stessa istruzione.

Il traduttore Cypher scrive una CTE per ogni stadio `WITH`; allineare quelle forme alla pipeline canonica è un lavoro futuro. Fino al suo completamento, letture equivalenti in Cypher e GraphQL non sempre compilano nello stesso SQL semantico. Il compilatore GraphQL scrive i campi annidati con argomenti come `LEFT JOIN LATERAL` per genitore. Entrambe le forme attuali compaiono nell'esempio seguente.

### SQL governato {: #governed-sql }

La governance lavora sull'intera istruzione semantica in una volta. Ogni `SELECT` che contiene riceve le regole di visibilità, la sicurezza a livello di riga e le maschere del ruolo che legge, così ogni livello annidato viene filtrato alla propria profondità. Una regola di riga la cui condizione è una sottoquery legge un'altra tabella, quindi la governance può aggiungere sorgenti a un'istruzione.

### SQL ottimizzato {: #optimized-sql }

Lo stadio di ottimizzazione riscrive l'istruzione governata in modi validi su ogni motore. Reinserisce le viste materializzate dove rispondono a una parte dell'istruzione, incorpora come `VALUES` le tabelle piccole e molto lette, ed elimina i rami di cache API e di unione che l'istruzione non può raggiungere. Niente qui sa quale motore eseguirà l'istruzione. Queste riscritture possono rimuovere sorgenti. Una lettura federata le cui altre sorgenti sono tutte incorporate resta con un'unica sorgente live.

### Pianificare e instradare {: #plan-and-route }

Atterrare sul motore di federazione è il comportamento predefinito, e l'instradamento legge le sorgenti ottimizzate. Un'istruzione viene eseguita direttamente sulla propria sorgente solo quando supera tutti e sei i gate in ordine. Il primo che non supera indica il motivo.

| Gate | Cosa verifica |
|---|---|
| `one_source` | Legge una sorgente dopo l'ottimizzazione, o sorgenti che condividono un database fisico |
| `dialect_supports` | Il dialetto di quella sorgente supporta ogni costrutto dell'istruzione |
| `access_path` | Esiste un driver diretto, un chiamante API o una funzione di codice per la sorgente |
| `colocated_login` | Le sorgenti contate come un unico database condividono le stesse credenziali di accesso |
| `not_forced` | Non si applica nessun floor dell'operatore, colonna falsa o condizione che richiede il motore |
| `trusted_to_answer` | Una sorgente non SQL può rispondere all'intero dataset senza ulteriore filtraggio in corso |

I casi di cache, replica e steward sono in [Pipeline delle richieste](#request-pipeline).

### SQL nativo {: #native-sql }

Lo stadio nativo scrive l'istruzione instradata nel dialetto della sorgente per una lettura diretta e in quello del motore per una federata. Sceglie la grafia delle funzioni di aggregazione e di oggetto JSON, scrive la lista vuota per un genitore senza righe, trasforma `DISTINCT ON` in `ROW_NUMBER()` dove il dialetto non lo ha, e sceglie forme specifiche del motore come un join `LATERAL` per genitore o un suggerimento di materializzazione delle CTE.

### Un esempio completo {: #a-worked-example }

Questa lettura GraphQL chiede un cliente e i suoi tre ordini più grandi:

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

Nella forma canonica si compila in questo SQL semantico:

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

L'id dell'ordine risolve i pareggi nella classifica, così due ordini dello stesso importo tornano sempre nello stesso ordine. Un cliente senza ordini non ha righe in `customers_orders`; lo stadio nativo scrive per lui la lista vuota.

La stessa lettura in Cypher trova il cliente e legge i tre ordini più grandi in una sottoquery:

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

Nella forma canonica, questa lettura Cypher e la lettura GraphQL si compilano nell'istruzione qui sopra. È ciò che permette ad Apri come query di passare una lettura GraphQL alla pagina Cypher e ottenere la stessa risposta.

Oggi il compilatore GraphQL scrive invece il livello annidato come un lateral join per genitore:

```sql
SELECT "t0"."id", "t0"."name", "t1"."id" AS "orders__id", "t1"."amount" AS "orders__amount"
FROM (SELECT * FROM "sales"."customers" "t0" WHERE "t0"."name" = $2 LIMIT 100) "t0"
LEFT JOIN LATERAL (
  SELECT * FROM "sales"."orders" WHERE "customer_id" = "t0"."id" ORDER BY "amount" DESC LIMIT $1
) "t1" ON TRUE
```

L'SQL semantico di qualsiasi lettura GraphQL è visibile nel pannello Provisa della pagina GraphQL.

## Percorsi di esecuzione della federazione {: #federation-execution-paths }

| Percorso | Trasporto | Tramite | Quando si usa |
| ------ | ----------- | ----- | ----------- |
| REST | federation engine client (HTTP :8080) | Direct query | Default, always available |
| Flight SQL | `adbc-driver-flightsql` (gRPC :8480) | Zaychik proxy → JDBC | When Zaychik is running |
| CTAS | client del motore di federazione (HTTP :8080) | Scrittura diretta, da Iceberg a S3 | Reindirizzamento Parquet/ORC |

### Proxy Arrow Flight SQL Zaychik {: #zaychik-arrow-flight-sql-proxy }

Il motore di federazione non supporta nativamente il protocollo Arrow Flight SQL. [Zaychik](https://github.com/Raiffeisen-DGTL/zaychik-trino-proxy) è un proxy Java che implementa l'interfaccia gRPC di Arrow Flight SQL. L'immagine di Provisa lo modifica perché esegua ogni istruzione attraverso il protocollo client di Trino e restituisca i risultati in streaming come Arrow record batch.

```text
ADBC client → gRPC :8480 → Zaychik → Trino client protocol :8080 → Federation Engine → JSON pages → Arrow batches → client
```

Trino consegna i risultati solo come JSON, a pagine o in spool. Zaychik li converte in Arrow una sola volta, in Java, così nessun codice Python tocca le righe; quella decodifica è il costo che resta di una lettura Trino. Ogni lettura Trino in Provisa, a righe o Arrow, passa per questo percorso.

Il Provisa Flight Server (porta 8815) si connette a Zaychik come client ADBC, così Arrow scorre end-to-end e i risultati non vengono mai materializzati.

### Catalogo dei risultati Iceberg {: #iceberg-results-catalog }

Il redirect CTAS utilizza un connettore Iceberg (catalogo `results`) basato su un catalogo JDBC sull'istanza PostgreSQL esistente. Iceberg scrive file Parquet/ORC direttamente su MinIO/S3 tramite il file system S3 nativo (`fs.native-s3.enabled=true`).

## Motori di federazione {: #federation-engines }

Provisa sceglie il motore di federazione all'avvio dalla variabile d'ambiente `PROVISA_ENGINE`, dalla configurazione salvata nella UI di amministrazione o dal valore predefinito. Se non è impostato nulla, il predefinito è DuckDB, tutto nel processo e senza servizi esterni. Come funziona la scelta è spiegato in [Configuration](configuration.md#federation-engine).

Ogni motore è un'istanza `FederationEngine`, definita in `provisa/federation/engine.py`. L'istanza possiede una collezione di connettori che determina quali tipi di origine il motore può leggere live (ATTACH) e quali devono prima atterrare nello store di materializzazione del motore.

### Classi di driver {: #driver-classes }

| Classe | Significato | Esempi |
| ------- | --------- | --------- |
| `BROAD` | Raggiunge molti tipi di origine esterni tramite connettori nativi | Trino |
| `PARTIAL` | Raggiunge un sottoinsieme (relazionali, file, oggetti e lake nel cloud) e fa atterrare tutto il resto | DuckDB, PostgreSQL, ClickHouse, Databricks, Snowflake, BigQuery, Fabric, Synapse |
| `SELF_ONLY` | Raggiunge solo il proprio store; ogni altra origine vi atterra | SQLAlchemy |

### Motori disponibili {: #available-engines }

| Chiave del motore | Dialetto | MPP | Meccanismo di collegamento esterno | Autenticazione |
| ----------- | --------- | ----- | ------------------------ | ------ |
| `trino` / `trino-byo` | Trino SQL | Sì | Cataloghi Trino (ampio insieme di connettori) | Credenziali JDBC |
| `pg` | PostgreSQL | No | FDW / pg_duckdb | Credenziali PostgreSQL |
| `duckdb` | DuckDB | No | ATTACH nativo dell'estensione | Nessuna (nel processo) |
| `clickhouse` / `clickhouse-server` | ClickHouse | Sì (shard) | Motori di tabella S3 / IcebergS3 / DeltaLake | Credenziali ClickHouse |
| `snowflake` | Snowflake | Sì | Stage esterno + tabella esterna | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks SQL | Sì | Tabelle esterne di Unity Catalog tramite REST | Token bearer (`http_path` in `federation_hints`) |
| `bigquery` | BigQuery | Sì (Dremel) | Tabelle esterne / BigLake di BigQuery | Chiave dell'account di servizio in `GOOGLE_APPLICATION_CREDENTIALS` |
| `fabric` | T-SQL | Sì | Collegamenti OneLake → OPENROWSET | Azure AD (`az login` / identità gestita) |
| `synapse` | T-SQL | Sì | OPENROWSET su ADLS / tabelle esterne | Azure AD |
| `sqlalchemy` | Qualsiasi dialetto SQLAlchemy | No | Nessuno (solo atterraggio) | Credenziali per dialetto |

### Predefinito senza configurazione: DuckDB {: #zero-config-default-duckdb }

Quando `PROVISA_ENGINE` non è impostata, Provisa usa il motore DuckDB completamente embedded, in-process. Lo store di materializzazione di DuckDB è un file DuckDB embedded in `$PROVISA_DATA_DIR/materialize.duckdb` (predefinito: `~/.provisa/materialize.duckdb`). Non è richiesto alcun database o servizio esterno.

DuckDB consente un solo scrittore per file, quindi `store_connection.py` scrive nello store incorporato tramite la connessione stessa del motore e non apre mai una seconda connessione indipendente. È l'unico caso in cui motore e store di materializzazione condividono un handle di file per progetto.

### Trasporto di lettura Arrow-nativo {: #arrow-native-read-transport }

ClickHouse, DuckDB, Snowflake, Databricks, BigQuery, Fabric e Synapse riportano tutti `EngineCapability.ARROW` e `EngineCapability.ARROW_STREAM`. Le query verso questi motori restituiscono direttamente RecordBatch Arrow; il percorso di serializzazione riga per riga viene completamente bypassato. Il Flight Server trasmette in streaming questi batch ai client senza materializzare il risultato completo nella memoria di processo di Provisa. Per Trino, lo streaming Arrow si appoggia al proxy Zaychik; per i motori warehouse, l'API Arrow-nativa propria di ciascun motore (Cloud Fetch per Databricks, Storage Read API per BigQuery, `fetch_arrow_table` per DuckDB e Snowflake) alimenta lo stream Flight.

### Collegamenti a dati esterni (ATTACH) {: #external-data-links-attach }

Ogni motore warehouse può scansionare dati cloud object/lake sul posto, senza atterrare una copia. File Parquet, CSV, Iceberg e Delta Lake su S3, GCS o OneLake vengono collegati direttamente al motore come se fossero tabelle native. La strategia (ATTACH (scan sul posto) o LAND (copia nello store)) è determinata dal `Mechanism` dichiarato del connettore; non esiste branching specifico per motore nel planner. Un connettore `Mechanism.ATTACH_R` innesca uno scan senza copia; un connettore `Mechanism.DIRECT` o l'assenza di connettore innesca un landing.

Attach provisiona automaticamente tutti i prerequisiti al momento dell'attach:

| Motore | Formati oggetto/lake | Meccanismo | Provisioning automatico |
| -------- | ------------------- | ---------- | ---------------------------------- |
| Databricks | parquet, csv, iceberg, delta_lake | UC external table (`ATTACH_R`) | REST installs Unity Catalog storage credential + external location, then `CREATE TABLE … USING <format> LOCATION …` — live-verified over Cloudflare R2 |
| BigQuery | parquet, csv, json, iceberg, delta_lake | BigQuery external / BigLake table (`ATTACH_R`) | `CREATE OR REPLACE EXTERNAL TABLE … OPTIONS(format=…, uris=[…])` — live-verified |
| ClickHouse | csv, parquet, iceberg, delta_lake | S3 / IcebergS3 / DeltaLake table engine (`ATTACH_R`) | Validation probe executed at attach time — live-verified over Cloudflare R2 |
| Fabric | parquet, csv, iceberg, delta_lake | OneLake shortcut → OPENROWSET (`ATTACH_R`) | REST creates an `AmazonS3Compatible` connection + lakehouse + shortcut; returns the OneLake `BULK` path — live-verified reading R2 through Fabric |
| Snowflake | parquet, csv, json, iceberg, delta_lake | External stage + external table (`ATTACH_R`) | `CREATE STAGE … URL=… CREDENTIALS=…`, then `CREATE OR REPLACE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=(TYPE=…)` — implemented; not live-tested (no account available) |

Le credenziali per lo storage cloud vengono passate in `federation_hints` dell'origine (vedere [Sources](sources.md#warehouses-as-named-sources)). Qualsiasi tipo di origine che non può eseguire ATTACH atterra prima nello store di materializzazione del motore.

### Scritture di materializzazione colonnari {: #columnar-materialization-writes }

`Connection.bulk_copy` in `provisa/core/database.py` seleziona il percorso di bulk ingest più veloce in base al dialetto dello store: `COPY` binario (`copy_records_to_table` di asyncpg) per gli store PostgreSQL, e una singola istruzione `executemany` preparata per tutti gli altri store relazionali. Lo store DuckDB embedded atterra i dati tramite `land_duckdb_native` in `store_connection.py`: una singola chiamata `executemany` per l'intero batch.

## Redirect dei risultati di grandi dimensioni {: #large-result-redirect }

I risultati che superano una soglia di righe vengono reindirizzati, anziché inline, a storage compatibile S3 (MinIO).

Una risposta GraphQL in JSON su HTTP è l'eccezione. Viene trasmessa inline a qualsiasi dimensione ed è reindirizzata solo quando la richiesta lo chiede. Provisa scrive l'elenco di ogni campo radice in Redis man mano che le righe arrivano, poi trasmette il corpo da lì. Vedere [Dimensionare Redis per risposte GraphQL di grandi dimensioni](configuration.md#size-redis-for-large-graphql-answers).

### Modalità di redirect {: #redirect-modes }

| Modalità | Come funziona | I dati passano da Provisa? |
| ------ | ------------- | ---------------------- |
| **CTAS** (Parquet, ORC) | Il motore di federazione scrive direttamente su S3 tramite `CREATE TABLE AS SELECT` | No |
| **Caricamento da Provisa** (JSON, NDJSON, CSV, Arrow IPC) | Provisa serializza e carica tramite boto3 | Sì |

Per i formati nativi CTAS, Provisa non tocca mai i dati: il motore di federazione scrive i file direttamente su MinIO/S3. È il percorso da preferire per le esportazioni analitiche grandi.

### Senza object store {: #with-no-object-store }

Un risultato va nell'object store quando ne è configurato uno (un endpoint, o credenziali per AWS S3) e il motore vi scrive da sé il formato richiesto. Altrimenti viene scritto in un file nella cartella dell'organizzazione, `<data directory>/orgs/<org>/results/`. Uno store configurato su cui il motore scrive ma che non riesce a raggiungere fa fallire la richiesta per nome. Il risultato non viene scritto nella cartella al suo posto.

| Motore | Scrive da sé il file | Formati |
| ------ | ---------------------- | ------- |
| DuckDB | `COPY (query) TO '<file>'` | parquet, csv, json, ndjson |
| PostgreSQL | `COPY (query) TO STDOUT`, trasmesso nel file sull'host di Provisa | csv |
| Qualsiasi altro formato o motore | Provisa lo scrive a partire dalle righe | parquet, orc, csv, arrow, json, ndjson |

L'handle ha le stesse chiavi di quello dell'object store, con `"sink": "local"` e un `redirect_url` pari a `/data/redirect-file/<name>`, un percorso sul server che ha risposto. Solo l'utente che ha chiesto il risultato può recuperarlo. Ogni recupero confronta l'identità propria della richiesta con il proprietario registrato accanto al file, e risponde 403 a chiunque altro e 401 a una richiesta senza identità.

Un file più vecchio di `redirect.ttl` riceve 404 e viene eliminato. Un timer lo elimina alla scadenza, come vengono eliminati i risultati dell'object store. Ogni nuovo risultato ripulisce anche la cartella dei risultati dell'organizzazione, rimuovendo i file il cui timer è stato interrotto da un riavvio.

### Header di redirect {: #redirect-headers }

| Intestazione | Effetto |
| -------- | -------- |
| `X-Provisa-Redirect-Format: <mime>` | Reindirizza in questo formato (implica la forzatura, salvo che sia impostata una soglia) |
| `X-Provisa-Redirect-Threshold: N` | Reindirizzare se il risultato supera N righe, altrimenti rispondere inline; N non può superare la soglia dell'operatore |
| `X-Provisa-Redirect: true` | Forzare il reindirizzamento a qualsiasi dimensione, nel formato predefinito a meno che ne sia indicato uno |

Questi header realizzano il reindirizzamento controllato dal client. Si applicano a `/data/graphql`, `/data/sql`, `/data/rest`, `/data/jsonapi` e `/data/cypher`. Gli header di formato e di soglia non hanno bisogno di altri header. gRPC accetta gli stessi nomi come metadati della chiamata, e Bolt accetta `provisa_redirect`, `provisa_redirect_format` e `provisa_redirect_threshold` come metadati della transazione. In GraphQL, `@redirect(format:, threshold:)` sull'operazione fa la stessa cosa degli header.

**Risposta:**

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

### Configurazione lato server {: #server-configuration }

| Variabile d'ambiente | Predefinito | Scopo |
| --------- | --------- | --------- |
| `PROVISA_REDIRECT_ENABLED` | `false` | Abilita il reindirizzamento a soglia lato server |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Soglia predefinita del numero di righe |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Formato di reindirizzamento predefinito |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | Nome del bucket S3 |
| `PROVISA_REDIRECT_ENDPOINT` |  | URL dell'endpoint compatibile con S3 |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL dell'URL prefirmato (secondi) |

## Albero decisionale di routing {: #routing-decision-tree }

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

## Ottimizzazione delle query di federazione {: #federation-query-optimization }

Provisa prepara automaticamente l'ottimizzatore basato sui costi del motore di federazione, così i piani delle query tra origini si basano sulla distribuzione reale dei dati e non su valori predefiniti fissi.

### Statistiche automatiche (`ANALYZE`) {: #automatic-statistics-analyze }

Alla registrazione di un'origine, Provisa esegue `ANALYZE catalog.schema.table` per ogni tabella pubblicata. Questo cattura:

- Numero di righe
- Per colonna: frazione di NULL, conteggio distinto, min/max, istogrammi (dipendente dal connettore)

L'ottimizzatore usa questi valori per stimare la selettività delle query filtrate. Senza statistiche, ricade su valori predefiniti fissi (es. 10% di selettività per i predicati di uguaglianza), il che porta a piani di join scadenti su dati distorti o ad alta cardinalità. Con le statistiche, le stime sono sufficientemente precise da prendere decisioni corrette tra join broadcast e partizionati per la maggior parte dei workload.

**Copertura**: il supporto per le statistiche dipende dal connettore. PostgreSQL, MySQL, Hive, Iceberg e Delta Lake supportano pienamente `ANALYZE`; MongoDB e Cassandra in parte o per niente. Un catalogo il cui connettore non raccoglie statistiche viene saltato, e un `ANALYZE` che fallisce viene registrato nel log e superato, così la registrazione non viene mai bloccata.

**Limiti della selettività**: le statistiche forniscono stime per colonna. Con predicati correlati (`WHERE region = 'US' AND city = 'Seattle'`), l'ottimizzatore assume l'indipendenza delle colonne, il che può sottostimare il numero di righe. Questa è una limitazione nota delle statistiche per colonna in tutti gli ottimizzatori cost-based.

**Origini API**: le tabelle `api_cache_{table_name}` in PostgreSQL vengono analizzate automaticamente dopo ogni ciclo di refresh della cache, così l'ottimizzatore dispone di stime di riga aggiornate quando unisce origini basate su API con origini relazionali.

### Amministrazione: aggiornamento delle statistiche {: #admin-refresh-statistics }

Rieseguire la raccolta delle statistiche su richiesta tramite l'Admin API:

```graphql
mutation {
  refreshSourceStatistics(sourceId: "sales-pg") {
    tablesAnalyzed
    failures { table message }
  }
}
```

Utile quando un'origine ha ricevuto dati nuovi significativi dopo la registrazione.

## Viste materializzate {: #materialized-views }

Le viste materializzate (MV) accelerano le query costose calcolandone i risultati in anticipo. Le query le usano senza alcuna modifica.

### Relazioni come hint per le MV {: #relationships-as-mv-hints }

Una dichiarazione di relazione è un artefatto di governance e anche la descrizione strutturale della forma di un join. Quella forma (le tabelle, le colonne, il tipo di join) è esattamente ciò che serve all'ottimizzatore di MV, quindi una relazione può guidare direttamente la materializzazione.

Per le **relazioni tra origini diverse** questo avviene automaticamente all'avvio: ogni relazione con `materialize: true` i cui rami stanno in più di un'origine genera una MV `JoinPattern` (`auto-mv-<rel_id>`), senza configurazione di MV a parte. Quando il compilatore vede quel join in una query, il rewriter sostituisce il risultato prematerializzato senza che chi chiama se ne accorga. Le relazioni nella stessa origine non generano nulla, perché quei JOIN sono già veloci con l'esecuzione diretta.

Una **relazione basata su tabella di giunzione** materializza l'intero attraversamento. La tabella associativa è una terza gamba, quindi il pattern porta il salto di origine, il salto di giunzione e il discriminatore che fissa le righe a un tipo di arco, con le colonne proprie della giunzione nella vista accanto a quelle della destinazione. Poiché la giunzione conta come gamba, un arco la cui giunzione sta in un'origine diversa dalle due tabelle che collega è tra origini diverse anche quando quelle due condividono l'origine. Il rewriter riconosce i due salti come una catena, in cui il secondo deve partire dall'alias introdotto dal primo. Così una query che raggiunge le stesse due tabelle senza passare dalla giunzione legge le tabelle di base, e una vista costruita per un valore del discriminatore non risponde mai a un attraversamento filtrato su un altro.

La conseguenza pratica: gli steward che approvano una relazione decidono implicitamente anche se il join è un buon candidato per la materializzazione. L'atto di governance e l'hint di ottimizzazione sono un'unica dichiarazione.

### Modalità {: #modes }

| Modalità | Configurazione | Comportamento |
| ------ | -------- | ---------- |
| **Pattern di join** | `join_pattern` nella configurazione della MV | Riscrive i JOIN corrispondenti per leggere dalla tabella della MV |
| **SQL personalizzato** | `sql` nella configurazione della MV | SELECT arbitraria, esposta facoltativamente nell'SDL |
| **Relazione materializzata automaticamente** | relazione tra origini diverse (automatica) | Genera automaticamente una MV con pattern di join; nessuna configurazione richiesta |
| **Steward-materialized relationship** | `materialize: true` on same-source relationship | Explicit opt-in for hot same-source join paths |

### Materializzazione automatica {: #auto-materialization }

I JOIN cross-source sono le query più costose (sempre federate). Le relazioni cross-source generano automaticamente definizioni MV all'avvio:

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

Solo le relazioni cross-source generano MV (i JOIN all'interno della stessa origine sono già veloci con l'esecuzione diretta). La MV parte nello stato `STALE` e viene aggiornata dal loop di refresh in background prima di essere usata dall'ottimizzatore di query.

### Ciclo di vita del refresh {: #refresh-lifecycle }

```text
STALE → (refresh loop picks up) → REFRESHING → FRESH
  ↑                                                |
  └──── mutation hits source table ────────────────┘
```

Il loop di refresh gira ogni 30 secondi, controlla `get_due_for_refresh()` ed esegue `CREATE TABLE AS SELECT` (prima esecuzione) o `DELETE + INSERT` (esecuzioni successive) sulla tabella target della MV tramite il motore di federazione.

## Mappa dei moduli {: #module-map }

| Modulo | Scopo |
| -------- | --------- |
| `api/` | App FastAPI, router, middleware, gestione del ciclo di vita |
| `api/flight/` | Server Arrow Flight (gRPC, porta 8815) |
| `api/admin/` | Strawberry GraphQL admin API — config, discovery, views |
| `api/rest/` | Endpoint REST generati automaticamente dalle tabelle registrate |
| `api/jsonapi/` | Endpoint JSON:API generati automaticamente, con paginazione e gestione degli errori |
| `api/data/subscribe.py` | SSE subscriptions — LISTEN/NOTIFY, polling, Debezium CDC |
| `compiler/` | Parser GraphQL/SQL, generatore di SQL semantico, RLS, mascheramento, campionamento, governance in due fasi (`stage2.py`) |
| `cypher/` | Traduttore da Cypher a SQL, parser, mappa delle etichette, traduttore di scrittura per le mutazioni Cypher |
| `pgwire/` | Server del protocollo di rete PostgreSQL; `catalog.py` intercetta pg_catalog/information_schema per la visibilità degli oggetti per ruolo |
| `vector/` | Vector search — model registry, embedding providers (openai/ollama/huggingface), `cosine_similarity()` translation, HNSW index on a replica's embedding column, declarative embedding generation |
| `compiler/federation.py` | Supporto dei sottografi Apollo Federation v2 |
| `transpiler/` | Traspilazione dei dialetti, logica di instradamento |
| `executor/` | Esecuzione federata/diretta, serializzazione, formati di output |
| `executor/drivers/` | Driver diretti alle origini (PostgreSQL, MySQL, DuckDB, Snowflake, Databricks, ClickHouse, …) |
| `executor/trino_flight.py` | Client ADBC Flight SQL per il motore di federazione |
| `executor/ctas_write.py` | Reindirizzamento basato su CTAS (il motore di federazione scrive su S3) |
| `executor/redirect.py` | Logica di reindirizzamento S3, caricamento lato Provisa |
| `federation/engine.py` | `FederationEngine`, `DriverClass`, `_ENGINE_BUILDERS`, `ENGINE_REGISTRY`, `build_engine` |
| `federation/connector.py` | Connector abstractions — Trino, ClickHouse; `Mechanism`, `WarehouseNativeConnector` |
| `federation/connector_duckdb.py` | Definizioni dei connettori FDW per DuckDB e PostgreSQL |
| `federation/snowflake_connectors.py` | Connettori ATTACH con stage esterno + tabella esterna di Snowflake |
| `federation/databricks_connectors.py` | Connettori ATTACH per tabelle esterne UC di Databricks |
| `federation/bigquery_connectors.py` | Connettori ATTACH per tabelle esterne / BigLake di BigQuery |
| `federation/databricks_uc.py` | Provisioning automatico di credenziali e posizioni esterne di Unity Catalog |
| `federation/databricks_backend.py` | Backend di esecuzione del SQL warehouse di Databricks |
| `federation/snowflake_backend.py` | Backend di esecuzione di Snowflake |
| `federation/bigquery_backend.py` | Backend di esecuzione di BigQuery (trasporto Arrow della Storage Read API) |
| `federation/mssql_warehouse_backend.py` | Backend di esecuzione di Fabric Warehouse + Synapse (T-SQL su ODBC) |
| `federation/mssql_warehouse_connectors.py` | Connettori ATTACH con OPENROWSET per Fabric / Synapse |
| `federation/fabric_shortcuts.py` | Provisioning automatico dei collegamenti OneLake (connessione → lakehouse → collegamento) |
| `federation/clickhouse_backend.py` | Backend di esecuzione di ClickHouse |
| `federation/duckdb_backend.py` | Backend di esecuzione di DuckDB nel processo |
| `federation/pg_backend.py` | Backend di esecuzione di PostgreSQL |
| `federation/store_connection.py` | Lato di scrittura dello store di materializzazione nativo DuckDB |
| `registry/` | Registro delle query persistite, governance |
| `security/` | Visibilità, diritti, mascheramento delle colonne |
| `cache/` | Cache dei risultati delle query su Redis (livello hot) |
| `mv/` | Registro delle viste materializzate, aggiornamento, riscrittore SQL |
| `events/` | Eventi di modifica dei dataset e invio dei trigger |
| `webhooks/` | Esecuzione dei webhook in uscita per mutazioni ed eventi |
| `scheduler/` | APScheduler-based background job management — cron and interval triggers that fire webhooks and mutations, and the polls of live Kafka outputs |
| `apq/` | Apollo APQ wire protocol — Redis-backed query hash cache; separate from result caching |
| `compiler/cursor.py` | Relay-style cursor pagination — `first`/`after`/`last`/`before` arguments and `pageInfo` generation on all list queries |
| `compiler/aggregate_gen.py` | Tipi di query `{table}_aggregate` generati automaticamente con sottocampi `count`, `sum`, `avg`, `min`, `max` e accesso filtrato a `nodes` |
| `compiler/enum_detect.py` | Enum type auto-detection — PostgreSQL native enum types (`pg_enum`) exposed as GraphQL enum types rather than string scalars |
| `compiler/hints.py` | Federation performance hints — query-level routing directives embedded as SQL comments (`-- @provisa route=federated`) that override automatic routing |
| `compiler/mutation_gen.py` | Mutation compiler; column presets — server-side static or session-variable values applied on insert/update, not exposed in the mutation input type |
| `auth/approval_hook.py` | ABAC approval hook — pluggable external authorization called before query execution; webhook, gRPC, and unix_socket transports; per-table/source/global scope; configurable fallback policy |
| `subscriptions/` | Stato e consegna delle sottoscrizioni SSE |
| `discovery/` | Scoperta delle relazioni tramite LLM (Claude API) |
| `grpc/` | Generazione dei proto, server gRPC, reflection |
| `api_source/` | Origini API REST/GraphQL/gRPC con cache PG |
| `kafka/` | Origini da topic Kafka, sink, Schema Registry |
| `auth/` | Provider di autenticazione collegabili, middleware, mappatura dei ruoli |
| `core/` | Configurazione, modelli, DB, repository, segreti; il modello dei ruoli supporta `parents` e `flatten_roles()` per l'ereditarietà dei ruoli; `standard_roles.yaml` definisce i ruoli standard |
| `hasura_v2/` | Convertitore da metadati Hasura v2 a configurazione Provisa |
| `ddn/` | Convertitore da supergrafo Hasura DDN a configurazione Provisa |
| `mongodb/` | Connettore per origini MongoDB |
| `elasticsearch/` | Connettore per origini Elasticsearch |
| `cassandra/` | Connettore per origini Cassandra |
| `prometheus/` | Connettore per origini di metriche Prometheus |
| `source_adapters/` | Livello di adattatori generico per le connessioni alle origini |

## Admin API

L'Admin API GraphQL Strawberry è montata su `/admin/graphql` (porta HTTP 8001). È separata dall'endpoint dati GraphQL e richiede il ruolo superuser o admin.

| Funzionalità | Descrizione |
| ----------- | ------------- |
| Download/caricamento della configurazione | Esporta o sostituisce l'intera configurazione YAML di Provisa |
| Editor delle relazioni | Crea, aggiorna ed elimina le definizioni delle relazioni |
| Scoperta delle FK con l'IA | Avvia l'analisi dei candidati FK tramite Claude |
| Introspezione dello schema | Sfoglia tabelle, colonne e ruoli pubblicati |
| Gestione delle viste | Registra e gestisce le definizioni delle viste materializzate |

## Configurazione dei modelli AI {: #ai-models-configuration }

`GET /admin/ai-models` e `PUT /admin/ai-models` configurano la pipeline LLM per ciascun org.

Le impostazioni sono **per organizzazione**: le scelte di ogni organizzazione si sovrappongono alla configurazione del deployment e valgono dalla richiesta successiva, senza riavvio.

**Assegnazioni dei modelli per operazione.** Otto operazioni hanno ciascuna un vendor e una stringa modello configurabili:

| Operazione | Che cosa alimenta |
| --------- | -------------- |
| `table_description` | Descrizioni delle tabelle generate da LLM |
| `column_description` | Descrizioni delle colonne generate da LLM |
| `relationship_inference` | Scoperta dei candidati FK |
| `sql_generation` | NL → SQL generation |
| `table_selection` | Scelta delle tabelle da includere nel prompt NL |
| `mcp_chat` | Il ciclo di uso degli strumenti del pannello dell'assistente di chat |
| `glossary_term_finding` | Find terms. Non ha un valore predefinito: una scansione viene rifiutata finché non ne viene scelto uno |
| `library_pdf_structure` | Leggere un PDF non strutturato o un documento di testo semplice nella biblioteca di riferimento. Non ha un valore predefinito: vedere [Leggere un PDF non strutturato](#reading-an-unstructured-pdf) |

Il campo vendor accetta qualsiasi vendor compatibile con `aisuite` (`anthropic`, `openai`, `groq`, `mistral`, `cohere` e altri) o un endpoint locale (`ollama`, `lmstudio`). Una stringa modello vuota rimuove l'override dell'org e ripristina il default del deployment.

**Rate limit NL.** Un limite opzionale di richieste per periodo applicato per ruolo. Le richieste in eccesso restituiscono `429` con `Retry-After`.

**Registro dei modelli vettoriali.** Un elenco di modelli di embedding (campi: `id`, `provider`, `dimensions`, opzionali `api_key_env` e `base_url`, flag `enabled`). Sostituzione dell'intero elenco: ogni voce deve avere `id`, `provider` e `dimensions` altrimenti la scrittura viene rifiutata con `400`.

**Chiavi API.** La chiave API LLM di ogni fornitore viene salvata cifrata tramite `provisa.core.org_secrets` (vedi sotto). La risposta di `GET` dice solo se per ogni fornitore è impostata una chiave e non restituisce mai il valore. Inviare una stringa vuota per un fornitore ne cancella la chiave. Su un'installazione con una sola organizzazione, le chiamate a quel fornitore usano allora la variabile d'ambiente del deployment. Su un server con molte organizzazioni il fornitore non ha chiave, e le sue chiamate vengono rifiutate. Vedere [Da dove viene una chiave AI](secrets.md#where-an-ai-key-comes-from).


### Leggere un PDF non strutturato {: #reading-an-unstructured-pdf }

Questa sezione riguarda i documenti di testo semplice (`.txt`) oltre ai PDF.

Un PDF con segnalibri, con numeri di intestazione in sequenza o con intestazioni nettamente distinte dal corpo del testo viene letto solo con le regole della biblioteca di riferimento. Il testo semplice viene letto con le stesse regole, con gli indizi che può portare: una riga breve isolata, tutto maiuscolo, una riga sottolineata da una fila di `=` o `-`, una riga che termina con i due punti sopra un blocco rientrato, e righe vuote tra i blocchi. Un documento senza nulla di tutto questo viene letto per posizione, e le sue sezioni sono ipotesi. Per un documento simile, il modello dell'org può decidere come leggerlo.

Al modello vengono mostrati un campione delle righe del documento e le regole di lettura, e risponde con il profilo di lettura del documento:

- dove si trova il sommario, o che non c'è;
- dove si trova l'indice analitico, o che non c'è;
- che cosa contrassegna ogni livello di intestazione.

Un PDF e un testo semplice differiscono nel modo in cui il profilo colloca questi elementi:

|  | PDF | Testo semplice |
|---|---|---|
| Ogni riga campionata porta | la sua pagina, il testo, lo stile (dimensione, grassetto, corsivo, font, maiuscole), il numero di intestazione e se è isolata | il suo numero di riga, il testo, gli indizi, il numero di parole, se apre un blocco e il numero di intestazione |
| Sommario e indice analitico sono collocati per | pagina | riga |
| Un livello di intestazione è contrassegnato da | dimensione, grassetto, corsivo, tutto maiuscolo, numero di intestazione, font | tutto maiuscolo, numero di intestazione, sottolineatura (`=` o `-`), riga isolata, due punti sopra un blocco rientrato, numero massimo di parole |

Per esempio, il livello 1 di un PDF può essere in grassetto, 14 pt, tutto maiuscolo, e il livello 2 numerato 1.2, in grassetto. Il livello 1 di un testo semplice può essere tutto maiuscolo e sottolineato con `=`, e il livello 2 numerato 1.2.

Le regole applicano poi quel profilo a ogni riga. Il sommario e l'indice analitico restano fuori dalle sezioni e dai passaggi, come in ogni altro documento. Un profilo che non si adatta al documento non viene usato, e le regole leggono il documento da sole. Un profilo non si adatta quando:

- un livello di intestazione nomina un indizio che il formato non porta, come una dimensione del font nel testo semplice;
- colloca il sommario o l'indice analitico per pagina nel testo semplice, o per riga in un PDF;
- il suo sommario o il suo indice analitico va oltre la fine del documento;
- il suo sommario e il suo indice analitico si sovrappongono;
- non nomina né sommario, né indice analitico, né alcun livello di intestazione;
- esclude ogni pagina o ogni riga;
- un livello di intestazione ha lo stile del corpo del testo, senza un numero di intestazione che lo distingua;
- nessuna riga del documento ha lo stile di un livello di intestazione;
- rende intestazioni più di un terzo delle righe del corpo.

Il profilo viene conservato con il documento in base al suo contenuto, quindi un file invariato non viene mai inviato di nuovo e le sue sezioni restano le stesse tra una scansione e l'altra. Uno steward può correggere il profilo nel pannello di dettaglio del documento: la correzione di un PDF fornisce pagine e stili dei caratteri, quella di un testo semplice fornisce righe e indizi testuali. La correzione viene verificata allo stesso modo e sostituisce il profilo del modello finché il file non cambia.

Due impostazioni in **Admin → AI Models** lo attivano:

- un modello per `library_pdf_structure`, che non ha un valore predefinito;
- **Read the structure of unstructured PDFs and plain text with this model** (`library.pdf_structure_by_model` in `PUT /admin/ai-models`), disattivato per impostazione predefinita.

Il modello viene interrogato solo su un PDF o un testo semplice in cui le regole non trovano struttura, e solo finché entrambe sono impostate. Altrimenti le regole leggono il documento da sole. Ogni altro formato viene letto solo con le regole. Un modello indicato il cui vendor non ha una chiave fa fallire l'indicizzazione del documento con il motivo, e lo stesso fa una chiamata al modello non riuscita: le regole non lo leggono al suo posto.

## Segreti crittografati per organizzazione {: #per-org-encrypted-secrets }

`provisa/core/org_secrets.py` memorizza credenziali che non devono mai comparire in chiaro nel database. Contiene le chiavi API dei fornitori di IA (`{vendor}_api_key`) e la chiave Jev (`jev_api_key`).

I valori sono cifrati con l'`encryption_service` dell'intero processo, da `provisa.encryption.runtime`, lo stesso meccanismo di `api_sources.auth`.

Sono supportati dodici vendor compatibili con `aisuite`: `anthropic`, `openai`, `cohere`, `groq`, `mistral`, `xai`, `deepseek`, `together`, `fireworks`, `nebius`, `sambanova` e `inception`. Google, AWS e Azure sono esclusi perché richiedono una configurazione oltre la semplice chiave API (project ID, ruoli IAM, regione). I vendor con endpoint locale (`ollama`, `lmstudio`) non hanno chiave e sono esclusi per lo stesso motivo.

Passare `value=None` a `write_org_secret` elimina la riga. I chiamanti che leggono un segreto lo consumano immediatamente (ad es. per costruire un client LLM) e non devono mai ripeterlo in nessuna risposta API.

## Endpoint REST e JSON:API generati automaticamente {: #auto-generated-rest-jsonapi-endpoints }

Le tabelle registrate vengono esposte come endpoint REST e JSON:API, in aggiunta all'interfaccia GraphQL.

| Interfaccia | Percorso di mount | Specifica |
| ----------- | ----------- | ------ |
| REST | `/rest/<table-id>` | GET/POST semplici con parametri di query |
| JSON:API | `/jsonapi/<table-id>` | [jsonapi.org](https://jsonapi.org) compliant — pagination, relationships, error objects |

Questi endpoint applicano la stessa pipeline di sicurezza (RLS, mascheramento, controlli sui ruoli) dell'endpoint GraphQL.

## Subscription {: #subscriptions }

Le subscription SSE sono esposte su `GET /data/subscribe/{table}`. Tre modalità di delivery:

| Modalità | Meccanismo | Quando si usa |
| ------ | ----------- | ----------- |
| **LISTEN/NOTIFY** | `LISTEN` di PostgreSQL su un canale | Origini PG con attività di mutazione |
| **Polling** | Riesegue la query a intervalli | Origini non PG, o quando il CDC non è disponibile |
| **Debezium CDC** | Topic Kafka dal connettore Debezium | Flussi di modifiche ad alta frequenza |

Il client riceve `text/event-stream` con un evento JSON per ogni riga o diff modificati.

## Sistema di eventi e webhook {: #event-webhook-system }

Le mutazioni al database (INSERT/UPDATE/DELETE) possono attivare eventi in uscita tramite i moduli `events/` e `webhooks/`.

```text
Mutation executed → EventDispatcher → match event trigger rules
                                          ↓
                               WebhookExecutor → HTTP POST to configured URL
```

I trigger di evento sono definiti nella configurazione e mappati per tabella, tipo di operazione e filtro riga opzionale. I payload dei webhook includono il tipo di operazione, la riga modificata e il contesto del ruolo.

## Servizi in background {: #background-services }

Quattro loop in background si avviano durante la fase lifespan dell'applicazione (`api/app.py`):

| Servizio | Intervallo | Scopo |
| --------- | ---------- | --------- |
| Ciclo di aggiornamento delle MV | 30 s | Interroga `get_due_for_refresh()`, esegue CTAS o DELETE+INSERT sulle MV obsolete |
| Valutazione della replica delle tabelle sotto carico | `replication.hot_interval` | Promuove una tabella il cui numero di istruzioni ha superato la soglia e ne richiede la replica; retrocede una tabella scesa sotto la metà. Viene eseguita nell'unico processo che detiene il lock dello scheduler |
| Aggiornamento delle hot table | `hot_tables.refresh_interval` | Rilegge dalla sua origine ogni tabella tenuta in memoria, e scarta quelle che non può leggere. Gira in ogni worker, sulle righe proprie di quel worker |
| Poller delle origini API | Intervallo per origine | Recupera di nuovo le origini REST/GraphQL/gRPC remote e ne aggiorna la cache |

### Tabelle hot e tabelle replicate sotto carico {: #hot-tables-and-replicated-when-busy-tables }

| Livello | Archiviazione | Criteri di promozione | Latenza di accesso |
| ------ | --------- | ------------------- | ---------------- |
| Hot | Memoria del processo | Numero di righe < soglia, oppure è destinazione di una relazione | <1 ms |
| Replicato sotto carico | Replica nello store del motore | `replicate` è Default o Hot-N e le istruzioni governate che leggono la tabella hanno superato la soglia | La lettura che il motore fa del proprio store |
| Freddo | Origine remota | Predefinito | 50–500 ms |

Una tabella appartiene al massimo a uno dei due: una tabella gestita dal livello hot non viene replicata per il carico.

Una piccola tabella letta dal motore riceve risposta dalla memoria per impostazione predefinita. La prima istruzione che il motore esegue su una tabella con non più di `hot_tables.auto_threshold` righe (1.000 per impostazione predefinita), o sulla tabella di destinazione altrettanto piccola di una relazione, per esempio in join con una tabella di un'altra origine, la carica per intero nella memoria del worker che ha servito la lettura. Le istruzioni successive che il motore vi esegue ricevono risposta da quelle righe. Un'istruzione che va direttamente alla propria origine non carica nulla, e legge le righe attuali da quell'origine anche mentre la tabella è in memoria.

- **Una scrittura tramite Provisa** si vede alla lettura successiva su ogni worker. La scrittura cambia un contrassegno tenuto per la tabella nel Redis condiviso, o nel control plane quando il deployment non ha un Redis condiviso o la piattaforma ha più regioni. Un worker controlla il contrassegno prima di rispondere dalla memoria, e legge l'origine quando il contrassegno è cambiato. Il controllo è un round trip verso quello store per ogni istruzione che riceve risposta da una tabella tenuta in memoria.
- **Una modifica fatta all'origine al di fuori di Provisa** si vede dopo l'intervallo di aggiornamento, `hot_tables.refresh_interval` (la durata predefinita di una vista materializzata, 300 secondi, quando non è impostato).
- **Per disattivarlo per una tabella**, impostate `hot: false` sulla tabella nel file di configurazione. `hot: true` carica la tabella all'avvio del server e risponde a ogni sua lettura dalla memoria. Nessuna tabella viene tenuta oltre `hot_tables.max_rows` (il limite di dimensione indicato sopra quando non è impostato) o `hot_tables.max_bytes`.

## Importazione metadati (Hasura v2 / DDN) {: #metadata-import-hasura-v2-ddn }

I deployment Hasura esistenti possono essere convertiti in una configurazione Provisa senza riscrittura manuale.

| Modulo | Input | Output |
| -------- | ------- | -------- |
| `hasura_v2/` | `metadata.yaml` di Hasura v2 | `config.yaml` di Provisa |
| `ddn/` | JSON del supergrafo Hasura DDN | `config.yaml` di Provisa |

Entrambi i convertitori mappano tabelle tracciate, relazioni, permessi e remote schema. Il risultato è una configurazione Provisa completa e pronta all'uso.

## Apollo Federation

`compiler/federation.py` espone Provisa come subgraph Apollo Federation v2. L'SDL del subgraph viene generato automaticamente dallo schema pubblicato, con direttive `@key` sulle colonne di chiave primaria e annotazioni `@external`/`@provides` sulle relazioni cross-source. Provisa risponde alle query `_entities` e `_service` richieste dal Federation Gateway.

## Paginazione basata su cursore {: #cursor-based-pagination }

Tutte le query lista supportano la paginazione a cursore in stile Relay tramite `compiler/cursor.py`. I client passano gli argomenti `first`/`after` (avanti) o `last`/`before` (indietro). Il compilatore codifica la posizione della riga come cursore Base64 opaco e inserisce le clausole `WHERE`/`LIMIT` corrispondenti. Ogni query lista restituisce un oggetto `pageInfo`:

| Campo | Tipo | Descrizione |
| ------- | ------ | ------------- |
| `hasNextPage` | Boolean | Vero se esistono altri risultati dopo questa pagina |
| `hasPreviousPage` | Boolean | Vero se esistono risultati prima di questa pagina |
| `startCursor` | String | Cursore del primo nodo di questa pagina |
| `endCursor` | String | Cursore dell'ultimo nodo di questa pagina |

## Query di aggregazione {: #aggregate-queries }

Ogni tabella registrata riceve un campo root `{table}_aggregate` generato automaticamente (`compiler/aggregate_gen.py`). Il tipo aggregate espone `count`, `sum`, `avg`, `min`, `max` per ogni colonna numerica, oltre a `nodes` per l'accesso filtrato alle righe con selezione completa dei campi (stesso RLS/mascheramento della query base). Un aggregato su una sola tabella, da qualsiasi superficie (SQL o compilata), riceve risposta da una vista materializzata aggiornata che lo pre-aggrega, senza dichiarare nulla: una vista il cui SQL è un `GROUP BY` su una sola tabella di `SUM`, `COUNT`, `MIN` e `MAX` con nome serve gli aggregati che raggruppano per un sottoinsieme delle sue colonne di raggruppamento e filtrano solo su di esse. Ogni aggregato viene ri-aggregato su quelli memorizzati (`COUNT` come somma dei conteggi memorizzati, `AVG` da una somma e un conteggio memorizzati della stessa colonna); ciò che la vista non può servire esattamente viene lasciato alla tabella. La riscrittura avviene dopo la governance, quindi un filtro di riga su una delle colonne di raggruppamento della vista viene riportato sulla vista, e un filtro di riga su qualsiasi altra colonna, o una maschera su una colonna sommata, lascia la lettura alla tabella.

## Automatic Persisted Queries (APQ)

`apq/cache.py` implementa il protocollo wire APQ di Apollo. Quando un client invia solo un hash di query (`extensions.persistedQuery`), Provisa lo cerca in Redis. In caso di mancata corrispondenza, restituisce un errore `PersistedQueryNotFound`; il client ripete la richiesta con il testo completo della query, che Provisa memorizza. Questo è indipendente dal caching dei risultati (`cache/`).

## Ruoli ereditati {: #inherited-roles }

Diritti ed elenchi di ruoli si risolvono in modo diverso a runtime.

Un ruolo nomina in `parents`, in ordine, i ruoli da cui eredita. Al build a runtime, `security/inheritance.py` percorre in profondità gli antenati di ogni ruolo in quell'ordine, ciascuno una volta, e li ripiega nelle copie proprie del build dei dati caricati, cosicché ogni ricerca successiva rimane indicizzata dall'id del ruolo agente.

**Diritti.** Un ruolo detiene ciò che gli viene dato, intersecato con l'unione di ciò che detengono i suoi ruoli padre, per capability, domini e regioni allo stesso modo, tramite `effective_rights`. Le capability di un ruolo standard si aggiungono a quelle dei suoi antenati invece di intersecarsi.

**Elenchi di ruoli.** Il `visible_to` di una colonna, di una metrica, di una funzione o di un webhook vale per un ruolo figlio quando una voce nomina quel ruolo figlio o un qualsiasi ruolo antenato nella catena del figlio. `expand_grants` aggiunge il ruolo figlio a ogni elenco che nomina un antenato. La risoluzione delle voci di maschera è gestita a parte da `security/masking.resolve`, che percorre la stessa catena.

**Filtri di riga.** L'RLS si risolve per tabella: la regola propria del ruolo figlio (la sua regola di tabella prima della sua regola di dominio) AND le regole che i suoi ruoli padre risolvono, combinate con OR. Un ruolo padre senza regola vale per ogni riga. Le restrizioni di scrittura si risolvono per operazione allo stesso modo: le loro colonne sono unite e le loro condizioni di riga e di check combinate con OR.

**Proprietà.** Una proprietà (limite di frequenza, `max_rows`, un valore di sessione) viene dal ruolo stesso, oppure dal primo antenato che la imposta, cercato in profondità nell'ordine dei padri dichiarato.

Un ruolo padre deve esistere ed essere nominato una sola volta. Un ruolo non può essere il proprio padre, né direttamente né tramite un ciclo. Un ruolo da cui altri ruoli ereditano non può essere eliminato finché tutti i ruoli figli non sono stati assegnati a un nuovo padre.

I ruoli standard sono definiti in `core/standard_roles.yaml`, scritti in ogni schema del modello a ogni `init_schema` (`db.assert_standard_roles`) e rifiutati dalle superfici di amministrazione e dal caricatore di configurazione. Ciascuno svolge un solo compito: `viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin` e `platform_admin`. Una richiesta agisce con i ruoli che nomina, ciascuno verificato come assegnato nell'ambiente da cui viene servita; più ruoli agiscono come un meta-ruolo, l'unione dei loro diritti (`security/meta_role.py`). Poiché ruoli e assegnazioni sono righe nello schema di ogni ambiente, ciò che una persona può fare in un ambiente deriva solo da ciò che le è assegnato lì, e nessun ambiente sostituisce un diritto. Il ruolo sandbox che detiene un visitatore di «Try it Out» è un'unione di ruoli standard; il visitatore legge le colonne di una demo copiata attraverso le restrizioni che nominano `viewer` o `data_steward`, che la sandbox eredita.

## Hook di approvazione ABAC {: #abac-approval-hook }

`auth/approval_hook.py` è un hook di autorizzazione collegabile, chiamato prima dell'esecuzione della query, dopo RLS e mascheramento. Si integra con motori di policy esterni (OPA, servizi ABAC personalizzati).

| Impostazione | Descrizione |
| --------- | ------------- |
| Transport | `webhook` (HTTP POST), `grpc`, or `unix_socket` |
| Ambito | Per tabella, per origine o globale |
| Criterio di ripiego | `allow` o `deny` quando l'endpoint dell'hook non è raggiungibile |

## Rilevamento automatico dei tipi enum {: #enum-type-auto-detection }

`compiler/enum_detect.py` esamina i tipi enum nativi di PostgreSQL (`pg_enum`) quando viene generato lo schema. Una colonna di un tipo enum PostgreSQL definito dall'utente diventa un tipo enum GraphQL, e i suoi valori diventano membri dell'enum invece di scalari stringa.

## Trigger pianificati {: #scheduled-triggers }

`scheduler/jobs.py` usa APScheduler per eseguire job in background definiti come trigger cron o a intervallo. Ogni job può inviare una POST a un URL webhook o eseguire una mutazione contro l'endpoint dati; l'output Kafka in tempo reale di una tabella (`live.outputs`) viene interrogato sullo stesso scheduler. I trigger vengono configurati tramite l'Admin API (mutazioni `scheduledTrigger`) o la chiave `scheduled_triggers` nella configurazione YAML.

## Hint di performance per la federazione {: #federation-performance-hints }

`compiler/hints.py` analizza gli hint degli steward incorporati nelle query come commenti con la sintassi di commento di Provisa. Il formato dell'hint varia in base al linguaggio di query:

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

| Suggerimento | Effetto |
| ------ | -------- |
| `route=federated` | Forza la federazione tramite il motore di federazione, aggirando l'instradamento con driver diretto |
| `route=direct` | Forza l'esecuzione con driver diretto |
| `cache=true` | Attivare la cache delle risposte per questa query (forma di commento SQL: `-- @provisa cache=true`) |
| `cache_ttl=N` | Attivarla e conservare il risultato in cache per N secondi (`-- @provisa cache_ttl=N`) |

La cache delle risposte si attiva per richiesta: GraphQL usa la direttiva `@cached(ttl: Int)`, SQL e Cypher il commento `cache`/`cache_ttl`, gRPC i metadati di chiamata `x-provisa-cache` / `x-provisa-cache-ttl`. L'indicazione vale su ogni trasporto che porta il linguaggio (Cypher su HTTP, Bolt e Arrow Flight; GraphQL su HTTP e Arrow Flight). Una richiesta senza indicazione non legge né scrive mai la cache, e nessuna forma legge dati più recenti di quanto consentano le impostazioni di origine e tabella dell'operatore. Vedere [Cache](configuration.md#per-request-opt-in).

## Restrizioni di scrittura e preset nelle mutazioni {: #write-restrictions-and-presets-in-mutations }

I `write_grants` di una tabella indicano, per ruolo e operazione, quali colonne una scrittura può nominare, quali righe può toccare e quali valori imposta l'autorizzazione stessa. `compiler/write_admission.py` ammette ogni scrittura nella fase di governance, così GraphQL, SQL, Cypher e le altre superfici ottengono la stessa risposta: il diritto `write`, l'autorizzazione del ruolo per l'operazione, le colonne, i preset aggiunti all'istruzione, il predicato `rows` combinato con AND nel `WHERE` e il `check` valutato sulle nuove righe prima che qualcosa raggiunga una sorgente. I preset provengono da una variabile di sessione, da un letterale o dal momento della scrittura. L'istruzione non può fornire una colonna con preset, quindi i preset non compaiono nel tipo di input di mutazione GraphQL generato.

## Esploratore di schema GraphQL Voyager {: #graphql-voyager-schema-explorer }

La UI di amministrazione (`provisa-ui/src/pages/SchemaExplorer.tsx`) incorpora GraphQL Voyager come visualizzazione interattiva dello schema. Disegna lo schema limitato al ruolo come un diagramma entità-relazione che si può spostare, ingrandire e cliccare, con le tabelle come nodi e le relazioni come archi. Lo schema mostrato è sempre filtrato sul ruolo selezionato in quel momento.

## Ordine di applicazione della sicurezza {: #security-enforcement-order }

Interrogare non ha cancelli di capacità; la governance viene interamente da controlli a livello di dati. Una richiesta di SQL grezzo viene rifiutata (HTTP 403) per qualsiasi tabella fuori dall'ambito di oggetti del ruolo, prima che la governance giri.

1. **Visibilità degli oggetti**: lo schema specifico per ruolo nasconde tabelle/colonne non autorizzate; le tabelle fuori ambito in SQL grezzo vengono rifiutate
2. **Applicazione delle relazioni**: gli attraversamenti devono esistere nel catalogo delle relazioni approvate, a meno che il ruolo non abbia `ignore_relationships`. Fra i ruoli di sistema precaricati solo `modeler` la possiede. In modalità alta sicurezza la capacità viene ignorata e nessun attraversamento sfugge al catalogo
3. **RLS**: iniezione di clausole WHERE per tabella e ruolo
4. **Mascheramento delle colonne**: trasformazione dei dati per colonna e ruolo
5. **Limite di righe (LIMIT)**: tetto sul numero di righe per i ruoli senza `full_results`; il sampling statistico casuale è una funzione separata di query utente

Tutte e quattro le interfacce di query (HTTP, Flight, gRPC, pgwire) applicano la stessa pipeline di governance stage-2; nessun percorso client può bypassarla senza bypassare il server.

## Limiti di scalabilità {: #scalability-limits }

Provisa è un sottile livello di compilazione e instradamento, e aggiunge pochi millisecondi alla latenza delle query. I percorsi in cui Provisa serializza i dati del risultato sono però limitati dalla memoria del processo. Due percorsi non hanno alcun limite:

| Percorso | Limitato dalla memoria? | Adatto a |
| ------ | -------------- | ------------- |
| JSON in linea (HTTP) | Sì | Risultati piccoli e medi |
| **Arrow Flight streaming (gRPC :8815)** | **No** | **Unbounded — streaming via Zaychik or warehouse Arrow API** |
| Protobuf gRPC in linea (:50051) | Sì | Risultati medi, da servizio a servizio |
| Reindirizzamento: caricamento da Provisa (JSON, CSV, NDJSON, Arrow IPC) | Sì | Risultati medi, download di file |
| **Redirect: CTAS (Parquet, ORC)** | **No** | **Unbounded — federation engine writes to S3** |

### Sondaggio di soglia (threshold probing) {: #threshold-probing }

Per il redirect basato su soglia, Provisa inserisce `LIMIT threshold + 1` come sonda nella query. Se il risultato ha meno righe, viene restituito inline (risultato completo, nessun lavoro sprecato). Se il risultato raggiunge il limite, la sonda viene scartata e la query completa viene rieseguita tramite CTAS o upload Provisa. Questo evita `SELECT COUNT(*)` (che alcune origini non ottimizzano) e funziona con qualsiasi origine.

Per grandi workload analitici, usare una delle seguenti opzioni:

- **Arrow Flight** (porta 8815) per lo streaming verso strumenti dati; i batch attraversano Provisa senza essere materializzati
- **Redirect Parquet/ORC** per gli export basati su file: il motore di federazione scrive direttamente su S3, e Provisa restituisce un URL presigned

## Infrastruttura {: #infrastructure }

| Servizio | Immagine | Porta | Scopo |
| --------- | ------- | ------ | --------- |
| API di Provisa | (processo host) | 8001 | Endpoint HTTP/REST |
| Provisa Flight | (processo host) | 8815 | Server gRPC Arrow Flight |
| Provisa gRPC | (processo host) | 50051 | Server gRPC Protobuf |
| Federation Engine | `trinodb/trino` (default) or external warehouse | 8080 / varies | Query federation engine — Trino for the embedded stack; Snowflake/Databricks/BigQuery/Fabric/Synapse/DuckDB for warehouse targets |
| Zaychik | `provisa-zaychik` (compilato dai sorgenti) | 8480 | Proxy Arrow Flight SQL per Trino; non richiesto con i motori di data warehouse |
| PostgreSQL | `pgvector/pgvector:pg16-trixie` | 5432 | Metadati di configurazione + catalogo Iceberg |
| MongoDB | `mongo:7` | 27017 | Origine dati NoSQL dimostrativa |
| MinIO | `minio/minio` | 9000/9001 | Object storage compatibile con S3 |
| Redis | `redis:7-alpine` | 6379 | Cache dei risultati delle query |
| PgBouncer | `edoburu/pgbouncer` | 6432 | Pool di connessioni per PG |
| Kafka | `confluentinc/cp-kafka:7.6.0` | 9092 | Origini di dati in streaming |
| Schema Registry | `confluentinc/cp-schema-registry:7.6.0` | 8081 | Gestione degli schemi Avro/Protobuf |
