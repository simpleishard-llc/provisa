# Riferimento CLI {: #cli-reference }

Il comando `provisa` è l'unico punto di ingresso del livello embedded installato con pip. Avvia il runtime, gestisce le licenze, avvia la pubblicazione dei metadati, distribuisce i modelli, interroga l'istanza in uno qualsiasi dei linguaggi che parla e controlla il banner di manutenzione. Non vi servono Docker, Node né servizi esterni.

Provisa è su PyPI. Lo si installa con l'extra `embedded`, che include anche le estensioni DuckDB offline
e il model store PostgreSQL embedded:

```bash
pip install 'provisa[embedded]'
```

Su Linux, aggiungere anche l'indice CPU di PyTorch:

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

Con uv o Poetry, aggiungere `provisa[embedded]` come qualsiasi altro pacchetto PyPI (`uv add 'provisa[embedded]'`,
`poetry add 'provisa[embedded]'`). Su Linux, prendere torch dall'indice CPU di PyTorch. Con uv, aggiungere
anche `torch` come dipendenza diretta, perché uv applica una sorgente solo a una dipendenza diretta:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

L'extra porta la libreria di embedding per il modello di embedding predefinito (sentence-transformers su un PyTorch solo CPU), come fa ogni installer. Il wheel PyTorch per Linux su PyPI è la build CUDA, che trascina circa 2,5 GB di librerie GPU che Provisa non carica mai; l'indice CPU le esclude. I wheel per macOS e Windows su PyPI sono già solo CPU, quindi lì basta il comando semplice.

La libreria di embedding aggiunge circa 700 MB all'installazione, in gran parte PyTorch. Il modello predefinito (circa 180 MB) viene scaricato dall'hub Hugging Face al primo utilizzo. Dietro un firewall, puntare quel download a un mirror con l'impostazione `embedding.hub_endpoint`; vedere [Runtime Settings](admin.md#runtime-settings).

**Requisiti di piattaforma.** `provisa run` richiede Python 3.12 e una piattaforma con una wheel
pgserver: linux x86_64, macOS o Windows x86_64. Linux aarch64 non ha una wheel pgserver né una
distribuzione sorgente, quindi il livello embedded non funziona lì. Usa il livello container su aarch64.

---

## Opzioni condivise {: #shared-options }

Diversi sottocomandi chiamano l'API HTTP di Provisa. Condividono tre flag e due variabili
d'ambiente.

| Flag | Default | Fallback variabile d'ambiente |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _(nessuno)_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300 (30 per `maintenance`) | _(nessuna)_ |

`--api` è l'URL di base di un'istanza Provisa in esecuzione. In multitenancy l'host nomina l'organizzazione, quindi `https://acme.provisa.org` porta al tenant di acme. `--token` è un token Bearer. Se è vuoto non viene inviata alcuna intestazione `Authorization`, ed è ciò che si aspetta un deployment senza autenticazione.

Imposta entrambe le variabili nel tuo ambiente CI per evitare di ripeterle a ogni chiamata:

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

Sottocomandi che accettano questi flag: `api`, `query`, `explain`, `metadata export`, ogni sottocomando `env` (`list`, `show`, `create`, `delete`, `bind`, `diff`, `merge`, `deploy`, `revert`, `redo`, `fetch`, `push`, `pull`), `maintenance on`, `maintenance off`, `maintenance status`.

---

## start-ui-install.sh --faulthandler

`./start-ui-install.sh --faulthandler` esegue il backend con `PYTHONFAULTHANDLER=1` e registra `SIGUSR1` nel processo del backend e nei suoi figli di ricarica. Mentre il backend è bloccato, `kill -USR1 <pid>` scrive lo stack di ogni thread nel log del backend (`backend.log` nella directory dei log) e il processo continua a girare. All'avvio lo script stampa il pid del backend e il comando. Un figlio di ricarica stampa il proprio pid nel log quando parte. Senza il flag non cambia nulla. Si combina con gli altri flag, ad esempio `--demo --faulthandler`.

---

## provisa run

Avvia il sistema Provisa embedded in un unico processo: il server API e il server per i file statici e il proxy della UI. Docker, Node e servizi esterni non sono coinvolti.

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### Flag {: #flags }

| Flag | Default | Note |
| --- | --- | --- |
| `--demo` | disattivato | Carica la demo inclusa, con domini di esempio pet-store e shelter su SQLite embedded |
| `--host` | `127.0.0.1` | Indirizzo di bind per entrambi i server |
| `--api-port` | `8000` | Porta del server API |
| `--ui-port` | `3000` | Porta del server statico/proxy della UI |
| `--no-browser` | disattivato | Salta l'apertura di un browser quando la UI è pronta; stampa comunque l'URL |
| `--reset` | disattivato | Elimina e ricostruisce lo store del control plane embedded prima di avviarsi; usalo dopo un aggiornamento di Provisa se l'avvio segnala una discrepanza di schema |
| `--data-dir` | `~/.provisa/native` | Directory che contiene il cluster PostgreSQL embedded e la cache delle estensioni DuckDB |
| `--mode` | `every` | Modalità di processo: `every` serve richieste ed esegue il lavoro in background; `query` serve solo richieste; `coordinator` esegue solo il lavoro in background. Vedere [Come scalare](how-to-scale.md) |
| `--region` | _(nessuno)_ | La regione della piattaforma che questo nodo serve. Obbligatorio quando la piattaforma dichiara regioni; rifiutato quando non ne dichiara. Si imposta con `PROVISA_REGION` |

### Variabili d'ambiente {: #environment-variables }

`provisa run` legge diverse variabili aggiuntive prima che i server HTTP si avviino.
Impostale per sovrascrivere i default che `load_profile("native", ...)` altrimenti applicherebbe.

| Variabile | Effetto |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | Sostituisce il motore DuckDB embedded con un coordinator Trino fornito dal cliente |
| `PROVISA_ENGINE_URL` | Modo alternativo per puntare a un motore di federazione esterno |
| `PROVISA_CONFIG` | File di configurazione da caricare; `--demo` lo imposta alla configurazione demo inclusa |
| `PROVISA_DEMO` | Impostata a `1` da `--demo`; contrassegna la sessione come esecuzione demo |
| `PROVISA_DEMO_DIR` | Percorso della directory dei dati di esempio della demo; impostata da `--demo` |
| `PROVISA_DUCKDB_EXT_DIR` | Directory delle estensioni DuckDB pre-staged; riempita una volta da `python -m provisa.runtime_deps.stage_assets` al primo avvio; su un checkout dei sorgenti, se assente vale la directory per utente di DuckDB, riempita da `scripts/stage_duckdb_extensions.py`. Nulla viene scaricato a runtime |
| `PROVISA_MODE` | Modalità di processo di questo nodo: `every`, `query` o `coordinator`. Impostata automaticamente da `--mode`; impostatela direttamente per gli avvii di container o VM che aggirano la CLI |
| `PROVISA_REGION` | Regione della piattaforma di questo nodo. Impostata automaticamente da `--region`; rispecchia le stesse regole |

### Sequenza di avvio {: #startup-sequence }

1. Controllo piattaforma: interrompe con un messaggio chiaro su Python non supportato o pgserver mancante.
2. `--reset` (se richiesto): elimina il cluster PostgreSQL embedded; viene ricostruito al passo successivo.
3. Config demo (se `--demo`): imposta `PROVISA_CONFIG` e `PROVISA_DEMO_DIR`.
4. Ambiente embedded: avvia il model store PostgreSQL, risolve il suo URL socket, e
   mette in stage le estensioni DuckDB offline se `provisa-duckdb-ext` è installato.
5. Controllo di drift dello schema: scansiona il model store live per colonne mancanti. Se ne vengono trovate,
   stampa un suggerimento per `--reset` ed esce con codice 1. V1 non ha migrazioni; una colonna aggiunta in una
   release più recente richiede un reset.
6. Entrambi i server si avviano contemporaneamente. Il ready announcer esegue il polling di `GET /ready` (non `/health`, perché l'endpoint `/ready` conferma che lo store è collegato e il motore è pronto) e apre il browser quando restituisce 200.

### Codici di uscita {: #exit-codes }

| Codice | Significato |
| --- | --- |
| 0 | Arresto pulito (Ctrl-C) |
| 1 | Errore di avvio (controllo piattaforma fallito, config demo mancante, drift dello schema rilevato) |

### Esempio {: #example }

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

Verifica e installa un file di licenza offline. Il file è il `license.json` emesso da
provisa.dev.

```
provisa license apply <file>
```

| Argomento | Note |
| --- | --- |
| `file` | Percorso del file di licenza; viene applicata l'espansione `~` |

Il codice di uscita 0 significa che la licenza è valida e installata. Il codice di uscita 1 significa che è stata
rifiutata; il motivo viene stampato su stderr.

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

Mostra l'ID macchina, lo stato del trial, i giorni trascorsi e la validità della licenza.

```
provisa license status
```

Nessun flag. Stampa cinque righe (ID macchina, data di primo rilevamento, giorni trascorsi, stato della prova e stato della licenza) ed esce con 0.

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

Avvia la pubblicazione su richiesta dei metadati del server in esecuzione. Il comando invia a `POST /admin/syncing/publish`, la pubblicazione che esegue **Publish now** della pagina Context Sync, verso ogni voce la cui direzione include Export, quindi entrambi i percorsi inviano lo stesso snapshot completo.

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Default | Note |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`, poi `http://127.0.0.1:8000` | In multitenancy l'host identifica l'org |
| `--token` | `$PROVISA_API_TOKEN` | Token Bearer per un'identità con `org_settings`; ometti su deployment non autenticati |
| `--timeout` | `300` | Secondi prima che la chiamata HTTP venga abbandonata |

| Codice di uscita | Significato |
| --- | --- |
| 0 | Ogni asset pubblicato |
| 1 | Pubblicazione parziale o errore di connessione; gli errori per asset vengono stampati su stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

[Esportazione dei metadati](metadata-export.md#from-the-command-line) contiene il riferimento completo della configurazione, con provider, credenziali, `reconcile_cron` e il contenuto dello snapshot.

---

## provisa api {: #provisa-api }

Chiama qualsiasi endpoint di un'istanza in esecuzione. Un unico comando generico copre ogni route che l'API offre, senza codice per ciascuna funzionalità. Si applicano i controlli del server come a qualsiasi altro chiamante.

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Argomento / flag | Note |
| --- | --- |
| `METHOD` | Uno tra `GET`, `POST`, `PUT`, `PATCH`, `DELETE` |
| `PATH` | Percorso sull'istanza, con l'eventuale query string; l'URL di base dell'istanza viene anteposto |
| `--data` | Corpo della richiesta JSON. Passare direttamente il testo, `@file` per leggere un file, o `@-` per leggere stdin |
| `--api` | Vedere [Opzioni condivise](#shared-options) |
| `--token` | Token bearer; predefinito `$PROVISA_API_TOKEN` |
| `--timeout` | Predefinito 30 s |

Lo stdout è il corpo della risposta, byte per byte, sia in caso di rifiuto sia di successo, così il codice di errore di un rifiuto è lì da leggere. Lo stato HTTP non viene riportato a meno che sia un errore, nel qual caso `HTTP <status>` viene stampato su stderr.

| Codice di uscita | Significato |
| --- | --- |
| 0 | L'istanza ha risposto con uno stato di successo |
| 1 | L'istanza ha risposto con uno stato di errore, o non è stata raggiunta |
| 2 | Errore d'uso; nessuna chiamata è stata fatta |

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

Invia a un'istanza in esecuzione un'istruzione in qualsiasi linguaggio e ne legge la risposta. Passa per lo stesso endpoint che usa un client (SQL su HTTP o pgwire, GraphQL, Cypher su Bolt, SPARQL, Arrow Flight, gRPC, REST o MCP), quindi i diritti del ruolo, le regole di riga, le maschere e i rifiuti sono quelli del server.

Non esiste una modalità interattiva. Usare psql su pgwire per SQL e cypher-shell su Bolt per Cypher.

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| Argomento / flag | Note |
| --- | --- |
| `LANGUAGE` | Uno tra `sql`, `graphql`, `cypher`, `sparql`, `grpc`, `rest`, `mcp` |
| `STATEMENT` | Il testo dell'istruzione (`sql`, `graphql`, `cypher`, `sparql`), il nome del tipo gRPC (`grpc`), il percorso e la query string (`rest`), o il nome dello strumento (`mcp`). Passare `-` per leggere da stdin |
| `--file` | Legge l'istruzione da questo file |
| `--arguments` | Un oggetto JSON: variabili GraphQL, parametri Cypher, il corpo della richiesta gRPC o gli argomenti dello strumento MCP |
| `--role` | Obbligatorio. Il ruolo con cui l'istruzione viene eseguita; imposta `X-Provisa-Role` |
| `--org` | L'organizzazione; imposta `X-Org-Provisa` |
| `--expect-refused CODE` | Esce con 0 solo quando l'istruzione viene rifiutata con esattamente questo codice di errore |
| `--api` | Vedere [Opzioni condivise](#shared-options) |
| `--token` | Token bearer; predefinito `$PROVISA_API_TOKEN` |
| `--mcp-url` | Endpoint MCP; predefinito `$PROVISA_MCP_URL` |
| `--timeout` | Predefinito 300 s |

Lo stdout è un unico documento JSON, con le chiavi ordinate. Lo stderr porta la riga di stato (`refused: <code>: <detail>` o `failed: <code>: <detail>`).

| Codice di uscita | Significato |
| --- | --- |
| 0 | Risposta ottenuta, o rifiutata con il codice che `--expect-refused` nomina |
| 1 | Rifiutata: l'istanza ha respinto l'istruzione (HTTP 4xx) |
| 2 | Errore d'uso |
| 3 | `--expect-refused` non soddisfatto: l'istruzione ha ricevuto risposta, o è stata rifiutata con un altro codice |
| 4 | Fallita: l'istanza non è stata raggiunta, o ha risposto 5xx |

Passare `--expect-refused` con il codice di errore completo. Anche un'istruzione con un refuso viene rifiutata, e un'asserzione generica passerebbe su di essa.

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

Mostra l'SQL che un'istruzione in qualsiasi linguaggio produce. Valgono tutti gli stessi flag di `query`; il server esegue ogni passo di compilazione e di governance, poi restituisce il piano invece di eseguirlo.

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

Il flag `--analyze` esegue l'istruzione e riporta i tempi reali accanto al piano. Senza di esso, non viene eseguito nulla.

Lo stdout è un unico documento JSON con:

| Chiave | Contenuto |
| --- | --- |
| `semantic` | L'istruzione come l'ha analizzata il compilatore, con le viste espanse |
| `governed` | L'istruzione dopo l'applicazione delle regole di governance |
| `optimized` | L'istruzione dopo l'ottimizzatore, con le regole scattate |
| `route` | Quale motore la eseguirà, e perché |
| `native` | L'istruzione nel dialetto SQL del motore di destinazione |
| `engine_plan` | Il piano di query proprio del motore (quando disponibile) |
| `timings` | I tempi di esecuzione reali (solo con `--analyze`) |

Un'istruzione che il ruolo non è autorizzato a eseguire stampa il rifiuto ed esce con 1.

I codici di uscita sono gli stessi di `provisa query`.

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

Esegue il ciclo di vita degli ambienti su un Provisa in esecuzione. Ogni sottocomando è una chiamata
all'API di amministrazione che chiama l'interfaccia; la CLI non decide nulla. L'elenco di ciò che una copia porta, le regole di
merge e di rimozione, il binding, la protezione e i diritti del chiamante appartengono al server, quindi valgono
comunque venga invocata l'operazione.

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### Opzioni accettate da ogni sottocomando {: #flags-every-subcommand-takes }

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--org` | sì | Organizzazione che contiene l'ambiente |
| `--json` | no | Stampa la risposta dell'API come JSON, per uno script |
| `--api` | no | Vedere [Opzioni comuni](#shared-options) |
| `--token` | no | Token bearer di un'identità che può eseguire l'operazione |
| `--timeout` | no | Secondi; predefinito 300 |

I sottocomandi che agiscono su un ambiente accettano anche `--env ENV` (obbligatorio). `list`, `diff`,
`merge` e `fetch` no; `diff` e `merge` nominano i loro ambienti con `--from` e `--into`.

### Codici di uscita {: #exit-codes_1 }

| Codice | Significato |
| --- | --- |
| 0 | Fatto, o una prova che non ha applicato nulla |
| 1 | Rifiutato. Il codice della regola che rifiuta viene stampato su stderr come `refused (<code>): <detail>`; con `--json` è `{"refused": {...}}` su stdout |
| 2 | Proposto, non applicato: l'ambiente di destinazione è protetto e la modifica attende un'approvazione |

Il codice di uscita 2 è voluto. Una pipeline che trattasse un'approvazione in sospeso come un deploy rilasciato
sbaglierebbe.

### provisa env list

Elenca gli ambienti dell'org, con lo stato di ciascuno e la build a cui si trova. Lo stato è `absent`, `present, inert` (il modello c'è e nessuna delle sue origini è associata) o `ready`, con il numero di origini associate. Nessun flag oltre a quelli condivisi.

```
provisa env list --org ORG [--json]
```

### provisa env show

Mostra un ambiente, il suo stato e la sua build attuale. Esce con 1 e `environments.unknown` quando l'ambiente non esiste.

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

Crea un ambiente che contiene il modello di un altro, con i dati scelti alla creazione. L'API
decide quali scelte può fare il chiamante.

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--env` | sì | Nome del nuovo ambiente |
| `--from` | no | Ambiente da cui partire; predefinito `prod` |
| `--data-mode` | sì | `inherit`, `unbound`, `test_fake` o `test_synthetic`: le connessioni dell'ambiente `--from`, copiate così come vi sono scritte, nessuna finché non associa le proprie, o dati di test |
| `--mutation-handling` | no | `refused`, `reversible` o `direct`; predefinito `refused` |
| `--expires-at` | no | Istante ISO-8601 dopo il quale l'ambiente viene eliminato |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

Ritira un ambiente. I suoi branch vengono rimossi solo se nominati.

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| Opzione | Note |
| --- | --- |
| `--delete-branch` | Elimina anche il suo branch |
| `--delete-remote-branch` | Elimina anche il suo branch sul remote |

### provisa env bind

Imposta dove si connette una delle origini di un ambiente. L'associazione si applica subito, e l'identità richiede la capability `environment_data`.

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| Flag | Obbligatorio | Note |
| --- | --- | --- |
| `--env` | sì | Ambiente la cui origine viene associata. `prod` viene rifiutato con `environments.prod_immutable` |
| `--source` | sì | Id dell'origine da associare |
| `--binding` | sì | `own` dà all'ambiente una connessione propria, `copied` copia di nuovo la connessione del padre, e `unbound` lascia l'origine senza connessione |
| `--host` | no | Host della connessione propria dell'ambiente |
| `--port` | no | Porta della connessione propria dell'ambiente, un intero |
| `--database` | no | Database della connessione propria dell'ambiente |
| `--username` | no | Utente della connessione propria dell'ambiente |
| `--path` | no | Percorso del file della connessione propria dell'ambiente, per un'origine di file |
| `--password-env VAR` | no | Nome della variabile d'ambiente che contiene la password |

I flag di connessione e `--password-env` vanno con `--binding own`. Fornite la connessione intera: nulla viene ripreso da quella che l'origine aveva, quindi un flag omesso viene salvato vuoto. Una connessione a cui manca qualcosa che il tipo dell'origine richiede viene rifiutata con `environments.data_refused`, indicando che cosa manca, e l'origine conserva l'associazione che aveva. Un'origine PostgreSQL richiede `--host`, `--port` e `--database`, per esempio. Alcuni tipi richiedono impostazioni che qui non hanno un flag, come il percorso HTTP di un warehouse Databricks o la registrazione di un'API REST. Modificate quelle origini nella pagina Sources dell'ambiente.

Inviare un flag di connessione o `--password-env` con `copied` o `unbound` viene rifiutato con `environments.data_refused`. Poiché `copied` mostra le righe reali del padre, l'identità deve avere anche il diritto di leggerle lì.

Non esiste un flag `--password`, perché ogni processo sull'host può leggere gli argomenti di un comando. Mettete la password in una variabile d'ambiente e passate il nome della variabile. Se quella variabile non è impostata o è vuota, il comando esce con 1 prima di chiamare l'API. Ogni associazione `own` sostituisce la password salvata, quindi passate `--password-env` ogni volta che la connessione ne richiede una; senza, la password salvata è vuota.

| Codice di uscita | Significato |
| --- | --- |
| 0 | Associata |
| 1 | Rifiutata dall'API, oppure la variabile di `--password-env` non è impostata o è vuota |
| 2 | Errore d'uso, come un flag mancante o un `--binding` sconosciuto; non è stata fatta alcuna chiamata |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

Riporta cosa farebbe il merge di un ambiente in un altro. È un GET di `merge-preview`, quindi
non può scrivere; affidatelo a un runner che non deve cambiare nulla.

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--from` | sì | Ambiente da cui si fa il merge |
| `--into` | sì | Ambiente in cui si fa il merge |
| `--removals` | no | Rimuove anche dalla destinazione ciò che la sorgente non ha più |
| `--select PATH` | no | Limita il merge a questo oggetto, tramite il suo percorso nel modello (`metrics/revenue.yaml`); ripetere per altri. Ciò che richiede e che manca alla destinazione viene portato con esso ed elencato |

### provisa env merge

Esegue il merge di un ambiente in un altro, per identità.

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--from` | sì | Ambiente da cui si fa il merge |
| `--into` | sì | Ambiente in cui si fa il merge |
| `--removals` | no | Rimuove anche dalla destinazione ciò che la sorgente non ha più |
| `--select PATH` | no | Limita il merge a questo oggetto, tramite il suo percorso nel modello (`metrics/revenue.yaml`); ripetere per altri. Ciò che richiede e che manca alla destinazione viene portato con esso ed elencato |
| `--dry-run` | no | Stampa il rapporto di merge senza applicare nulla |
| `--message` | no | Cosa fa il merge; obbligatorio per applicare |
| `--retire-source` | no | Elimina la sorgente una volta arrivato il suo lavoro |
| `--retire-remote` | no | Con `--retire-source`, elimina anche il branch della sorgente sul remote |

### provisa env deploy

Distribuisce il modello di una ref git in un ambiente, rendendo quell'albero il modello attuale dell'ambiente
. È il comando che esegue una pipeline di deployment; un deploy è sempre
un'invocazione che porta un'identità verso un control plane nominato.

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--env` | sì | Ambiente che conterrà il modello distribuito |
| `--ref` | sì | Branch o commit del repository dell'organizzazione |
| `--dry-run` | no | Riporta cosa farebbe il deploy; non applica nulla |
| `--message` | no | Nota riportata su una richiesta di approvazione quando la destinazione è protetta |

Un caricamento in un ambiente esistente non applica mai ruoli. Non c'è `--seed`: l'API rifiuta un seed
con `environments.seed_only_at_creation`.

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

Riporta un ambiente a una build precedente. Senza `--to` torna indietro di un commit
nella cronologia propria dell'ambiente. Con `--to` è il normale deploy di quella build.

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| Opzione | Obbligatoria | Note |
| --- | --- | --- |
| `--env` | sì | Ambiente da ripristinare |
| `--to` | no | Build da distribuire; predefinita quella precedente alla build attuale |
| `--message` | no | Nota riportata su una richiesta di approvazione |

### provisa env redo

Va di nuovo avanti verso la build da cui un revert era partito.

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

Recupera i branch remoti dell'organizzazione nel suo repository Provisa. Eseguitelo prima di un deploy
quando volete nominare `origin/<branch>`. Provisa non lo esegue mai a tempo.

```
provisa env fetch --org ORG
```

Stampa una riga per ogni branch recuperato, `origin/<name>  <sha12>`.

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

Invia il branch di un ambiente al remote dell'organizzazione. Stampa `nothing to send` quando
non c'è nulla da inviare.

```
provisa env push --org ORG --env ENV
```

### provisa env pull

Applica ciò che il remote contiene per un ambiente. Stampa
`<env> already holds what the remote does` quando non c'è nulla da applicare. Il codice di uscita 2 vale come
per deploy.

```
provisa env pull --org ORG --env ENV
```

Per la spiegazione completa delle classi di ambiente, delle regole di protezione, dei rapporti di merge e del
ciclo di vita delle approvazioni, vedere [Ambienti](environments.md#the-env-cli-commands).

---

## provisa maintenance on

Mostra il banner di manutenzione programmata sul deployment. Eseguitelo prima di un lavoro pianificato che ferma il data plane. Un esempio è il cambio di `var.engine_cluster_mode`, perché sostituisce il cluster del motore e ogni shard che contiene.

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Note |
| --- | --- |
| `--message` | Sovrascrive il testo standard del deployment; il default è il messaggio standard del server |
| `--ends-at` | Istante ISO-8601 in cui il lavoro dovrebbe terminare, es. `2026-08-14T22:30:00Z`; il default è nessuna stima |
| `--api` | Vedi [Opzioni condivise](#shared-options) |
| `--token` | Token Bearer per un'identità con `platform_settings` |
| `--timeout` | Default 30 s |

Stampa lo stato risultante del banner ed esce con 0. Solleva `SystemExit` in caso di fallimento HTTP o di connessione.

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

Cancella il banner di manutenzione una volta terminato il lavoro.

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Stampa lo stato risultante del banner (active: false) ed esce con 0.

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

Mostra lo stato attuale del banner di manutenzione senza modificarlo.

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Stampa lo stato del banner ed esce con 0.

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## Riferimento rapido {: #quick-reference }

| Comando | Cosa fa |
|---|---|
| `provisa run` | Avvia l'API + UI embedded |
| `provisa run --demo` | Avvia con dati di esempio pet-store / shelter |
| `provisa run --reset` | Ricostruisce il model store prima di avviarsi |
| `provisa run --mode query` | Avvia come nodo di sole query (deployment scalato) |
| `provisa run --mode coordinator` | Avvia come nodo di solo lavoro in background (deployment scalato) |
| `provisa run --mode query --region REGION` | Avvia come nodo query in una regione nominata |
| `provisa license apply <file>` | Installa un file di licenza offline |
| `provisa license status` | Mostra l'ID macchina e lo stato del trial / della licenza |
| `provisa metadata export` | Pubblica lo snapshot dei metadati on demand |
| `provisa api METHOD PATH` | Chiama qualsiasi endpoint di un'istanza in esecuzione |
| `provisa query LANG STATEMENT --role ROLE` | Esegue un'istruzione come farebbe un client |
| `provisa explain LANG STATEMENT --role ROLE` | Mostra l'SQL che un'istruzione produce |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | Mostra il piano e lo misura |
| `provisa env list --org ORG` | Elenca gli ambienti dell'organizzazione e le loro build |
| `provisa env show --org ORG --env ENV` | Mostra un ambiente |
| `provisa env create --org ORG --env ENV --data-mode MODE` | Crea un ambiente da un altro |
| `provisa env delete --org ORG --env ENV` | Ritira un ambiente |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | Associare una delle origini di un ambiente |
| `provisa env diff --org ORG --from A --into B` | Anteprima di un merge (sola lettura) |
| `provisa env merge --org ORG --from A --into B` | Esegue il merge di un ambiente in un altro |
| `provisa env deploy --org ORG --env ENV --ref REF` | Distribuisce una ref in un ambiente |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | Torna indietro di un commit, o distribuisce una build |
| `provisa env redo --org ORG --env ENV` | Va di nuovo avanti |
| `provisa env fetch --org ORG` | Recupera i branch remoti nel repository Provisa |
| `provisa env push --org ORG --env ENV` | Invia il branch di un ambiente al remote |
| `provisa env pull --org ORG --env ENV` | Applica ciò che contiene il remote |
| `provisa maintenance on` | Attiva il banner di manutenzione |
| `provisa maintenance off` | Cancella il banner di manutenzione |
| `provisa maintenance status` | Mostra lo stato attuale del banner |

## Vedi anche {: #see-also }

- [Ambienti](environments.md): modello degli ambienti, ambienti protetti, ciclo di vita di approvazione del deploy
- [Esportazione dei metadati](metadata-export.md): provider del catalogo, configurazione, e cosa contiene lo snapshot
- [Deployment](deployment.md): livello container e deployment cloud
- [Come scalare](how-to-scale.md): modalità di processo, nodi query, coordinatori e regioni
