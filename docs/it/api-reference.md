# Riferimento API {: #api-reference }

## Panoramica {: #overview }

Provisa espone endpoint REST sotto due prefissi: `/data` per l'esecuzione delle query e l'introspezione dello schema, e `/admin` per la gestione della configurazione. La maggior parte degli endpoint dati richiede un identificatore di ruolo. Le operazioni di configurazione admin usano un'API GraphQL Strawberry su `/admin/graphql`.

---

## Autenticazione {: #authentication }

Quando `auth.provider` è configurato in `provisa.yaml`, tutti gli endpoint tranne `/health` e `/setup/status` richiedono un header `Authorization: Bearer <token>`.

Senza autenticazione configurata, il server viene eseguito in modalità dev. Ogni richiesta è trattata come l'identità `anonymous`, che mappa su tutti i ruoli configurati con accesso a dominio wildcard.

**Login (`POST /auth/login`)** è fornito dal provider di autenticazione attivo quando è configurato `provider: basic`. Il formato delle credenziali e la risposta dipendono dal provider.

**Introspezione dell'identità:**

```http
GET /auth/me
```

Restituisce l'id, l'email, il nome visualizzato, le appartenenze all'org e le assegnazioni di ruolo dell'utente autenticato. In modalità dev restituisce `dev_mode: true` con tutti gli id di ruolo elencati.

```http
GET /auth/provider-type
```

Restituisce `{"provider": "<name>"}` oppure `{"provider": null}` quando l'autenticazione non è configurata.

---

## Endpoint dati {: #data-endpoints }

### `POST /data/graphql`

Esegue una query o mutation GraphQL.

**Corpo della richiesta:**

```json
{
  "query": "{ orders(where: {region: {eq: \"us\"}}) { id amount } }",
  "variables": {},
  "role": "org_admin",
  "extensions": {}
}
```

**Filtri.** Il `where` di un campo accetta una condizione per colonna, ciascuna con i suoi operatori: `eq`, `neq`, `in`, `is_null`, sui tipi ordinati `gt`, `gte`, `lt`, `lte`, e sul testo `like` e `ilike` (`like` senza distinzione tra maiuscole e minuscole). Le condizioni in un solo oggetto devono valere tutte. `_and` e `_or` accettano un elenco di oggetti where, di cui devono valere tutti o almeno uno; `_not` accetta un oggetto where e mantiene le righe per cui esso non vale. `_not` è il NOT di SQL: un confronto con un valore null non è né vero né falso, quindi `{_not: {name: {eq: "x"}}}` non mantiene una riga il cui `name` è null. Il nome di una relazione accetta un oggetto where per le righe correlate. Una colonna mascherata non può essere filtrata, né dentro `_not` né altrove.

La richiesta viene eseguita con il suo ruolo agente: il ruolo dell'utente autenticato o, in modalità di sviluppo (senza autenticazione), l'intestazione `X-Provisa-Role`, `org_admin` quando l'intestazione manca. Il campo `role` nel corpo non seleziona un ruolo. Se è presente deve essere uguale al ruolo agente; un valore diverso restituisce `400` con il codice `data.role_mismatch`, nominando entrambi i ruoli. La stessa regola vale per `POST /data/sql`, `POST /data/query` e `POST /query/nl`.

**GraphQL su HTTP.** L'endpoint segue la specifica GraphQL-over-HTTP. Risponde anche a `GET /data/graphql`, con `query`, `operationName`, `variables` ed `extensions` codificati nell'URL (`variables` ed `extensions` come stringhe JSON); una mutazione inviata con `GET` restituisce `405`. Una richiesta il cui `Accept` elenca `application/graphql-response+json` prima di `application/json` riceve quel tipo di media; ogni altra richiesta riceve `application/json`. Una richiesta che non è una richiesta GraphQL restituisce `400`: nessun corpo, un corpo che non è un oggetto JSON, o un parametro del tipo JSON sbagliato (`query` e `operationName` sono stringhe, `variables` ed `extensions` oggetti). Un documento che non si analizza o non si convalida, o le cui variabili non si convertono, riceve i suoi `errors` e nessun `data`: stato `200` con `application/json`, e `400` con `application/graphql-response+json` o quando `Accept` chiede un formato di file come CSV.

Il campo `extensions` supporta il protocollo Automatic Persisted Query (APQ):

```json
{
  "extensions": {"persistedQuery": {"sha256Hash": "<sha256-of-query>"}}
}
```

**Header:**

- `X-Provisa-Role`: il ruolo con cui eseguire (modalità di sviluppo); con l'autenticazione, una richiesta di ruolo rispettata solo se assegnato all'utente
- `Accept`: formato della risposta (vedi Negoziazione del contenuto)
- `Authorization`: `Bearer <token>` quando l'autenticazione è abilitata
- `X-Provisa-Redirect-Format`: formato del file reindirizzato, per nome o tipo MIME; inviato senza soglia, forza il redirect con qualsiasi dimensione
- `X-Provisa-Redirect-Threshold`: numero di righe sopra il quale questo risultato viene reindirizzato; non richiede altri header e non può superare la soglia dell'operatore
- `X-Provisa-Redirect`: `true` per forzare il redirect incondizionatamente

**Cache delle risposte:** attivazione per richiesta con la direttiva di operazione `@cached` (`query @cached(ttl: 60) { ... }`, `ttl` facoltativo); la stessa direttiva vale per GraphQL inviato tramite Arrow Flight. Cypher si attiva con una riga `// @provisa cache=true` o `// @provisa cache_ttl=N`, SPARQL (`/data/sparql`) con una riga `# @provisa cache=true` o `# @provisa cache_ttl=N`, gRPC con i metadati di chiamata `x-provisa-cache: true` o `x-provisa-cache-ttl: N`. Senza di essa la richiesta non legge né scrive la cache delle risposte. L'intestazione di risposta `X-Provisa-Cache` riporta `HIT` o `MISS`. Vedere [Cache](configuration.md#per-request-opt-in).

#### Intestazioni di richiesta della cache delle risposte {: #response-cache-request-headers }

`/data/graphql`, `/data/cypher`, la Neo4j Query API (`/db/{database}/query/v2`), `/data/rest` e `/data/jsonapi` accettano l'attivazione anche come intestazione di richiesta. Ciascuna forma seguente si comporta come `@cached(ttl: N)`:

| Intestazione | Equivale a |
| --- | --- |
| `Cache-Control: max-age=N` / `Cache-Control: max-stale=N` | `@cached(ttl: N)` |
| `Cache-Control: max-stale` (senza valore) | `@cached` (il TTL dell'operatore) |
| `Cache-Control: no-cache` / `no-store` | nessuna cache, come non inviare nulla |
| `x-provisa-cache: true` | `@cached` |
| `x-provisa-cache-ttl: N` | `@cached(ttl: N)` |

Una richiesta senza una di queste intestazioni e senza indicazione nel suo testo non viene messa in cache, anche se le cache HTTP semplici lo fanno per impostazione predefinita. Le impostazioni di cache dell'operatore valgono comunque come per `@cached`: un'intestazione non rende mai una lettura più recente di quanto consentano, e non viene mai rifiutata perché chiede un `ttl` più lungo. Le altre direttive `Cache-Control` (`no-transform`, `min-fresh`, ...) vengono ignorate, come la RFC 9111 richiede a una cache.

Una richiesta può indicare l'attivazione più di una volta: nel testo e in un'intestazione, o in due intestazioni. Se concordano, viene messa in cache una volta come richiesto. Se discordano (per esempio `@cached(ttl: 60)` con `Cache-Control: max-age=5`, oppure `x-provisa-cache-ttl: 10` con `Cache-Control: max-age=20`), la richiesta fallisce con `400` e codice `data.invalid_cache_control`, nominando ogni forma inviata. Un valore `N` che non è un numero intero di secondi fallisce allo stesso modo. Nessuna forma ha la precedenza sull'altra.

```bash
curl -H 'Cache-Control: max-age=120' -H 'X-Provisa-Role: analyst' \
  'http://localhost:8001/data/rest/sales/orders?limit=10'
```

**Risposta (JSON inline):**

```json
{
  "data": {
    "orders": [
      {"id": 1, "amount": 99.99}
    ]
  }
}
```

**Risposta (redirect):**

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

**Risposta (redirect multi-root):**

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

Una risposta multi-root viene trasmessa inline qualunque sia la dimensione dei suoi campi, a meno che la richiesta chieda un redirect. La chiave `redirects` (plurale) mappa allora i nomi dei campi alle informazioni di redirect.

**Header di cache:**

- `X-Provisa-Cache: HIT|MISS`
- `X-Provisa-Cache-Age: <seconds>` (su HIT)

**Capability richieste.** `QUERY_DEVELOPMENT` per tutte le richieste, incluse quelle di introspezione.

---

### Negoziazione del contenuto {: #content-negotiation }

| Header Accept | Formato |
| --- | --- |
| `application/json` | JSON (predefinito) |
| `application/x-ndjson` | JSON delimitato da newline |
| `text/csv` | CSV |
| `application/vnd.apache.parquet` | Parquet |
| `application/vnd.apache.arrow.stream` | Arrow IPC |

---

### Redirect

Un risultato viene scritto su S3, e viene restituito un URL presigned, in quattro casi:

- ha più righe della soglia configurata dall'operatore;
- ha più righe della soglia indicata dalla richiesta, con `X-Provisa-Redirect-Threshold: N` o la direttiva GraphQL `@redirect(threshold: N)`;
- la richiesta indica un formato e nessuna soglia, con `X-Provisa-Redirect-Format` o `@redirect(format: ...)`, qualunque sia la dimensione;
- la richiesta invia `X-Provisa-Redirect: true`, qualunque sia la dimensione.

Con un formato e una soglia insieme, decide la soglia e il formato dice come viene scritto il file. Un risultato che non supera la soglia propria della richiesta riceve risposta inline. `X-Provisa-Redirect: true` con una soglia reindirizza con qualsiasi dimensione. Una soglia più alta di quella dell'operatore viene rifiutata con HTTP 403.

La soglia dell'operatore non si applica a una risposta JSON GraphQL su HTTP. Viene trasmessa inline con qualsiasi dimensione, a meno che la richiesta chieda un redirect in uno degli altri tre modi. Vedere [Dimensionare Redis per risposte GraphQL grandi](configuration.md#size-redis-for-large-graphql-answers).

| Formato di redirect | Scritto da | Memoria |
| --- | --- | --- |
| `application/vnd.apache.parquet` | CTAS federata | Nessuna; i dati non passano mai attraverso Provisa |
| `application/x-orc` | CTAS federata | Nessuna; i dati non passano mai attraverso Provisa |
| `application/json` | Provisa | Limitata dalla memoria |
| `application/x-ndjson` | Provisa | Limitata dalla memoria |
| `text/csv` | Provisa | Limitata dalla memoria |
| `application/vnd.apache.arrow.stream` | Provisa | Limitata dalla memoria |

Per esportazioni analitiche grandi, usate il redirect Parquet o ORC. Il motore di federazione scrive direttamente su S3 in parallelo e nessun dato passa da Provisa.

```yaml
X-Provisa-Redirect-Format: application/vnd.apache.parquet
X-Provisa-Redirect-Threshold: 1000
```

---

### `POST /data/sql`

Esegue SQL grezzo attraverso la pipeline di governance dello Stage 2.

**Corpo della richiesta:**

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = 'us'",
  "role": "org_admin"
}
```

`params` (facoltativo) porta i valori dei segnaposto `$1…$n` dell'istruzione, in ordine, separatamente dal suo testo:

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = $1 AND amount > $2",
  "params": ["us", 100]
}
```

I valori vengono legati quando l'istruzione viene eseguita, dal motore o dal driver dell'origine, e non vengono mai scritti nell'istruzione, quindi un valore non può cambiare ciò che l'istruzione è. Accompagnano esattamente un'istruzione i cui segnaposto li numerano esattamente. Un batch di istruzioni, un segnaposto senza valore o un valore che nessun segnaposto accoglie viene rifiutato con `400` e il codice `data.sql_parameters_do_not_fit` prima che l'istruzione sia governata o eseguita. Un'istruzione senza segnaposto viene inviata senza `params`, come prima.

**Capability richieste:** `QUERY_DEVELOPMENT`.

Le violazioni di governance su `POST /data/sql` restituiscono HTTP 403.

**Risposta.** Stesso formato di `/data/graphql` (righe JSON per impostazione predefinita, con negoziazione del contenuto tramite `Accept`).

---

### `POST /data/sql/search_text`

Cerca nelle colonne di testo che il chiamante può leggere, e fornisce i risultati di ogni database appena ha finito. È la stessa chiamata di `SELECT * FROM provisa.search_text(...)` inviata a `POST /data/sql`, con gli stessi diritti, maschere, regole di riga, approvazione e record di audit. Quella forma dà invece un'unica risposta finale ordinata per punteggio.

**Corpo della richiesta:**

```json
{
  "question": "late payment",
  "k": 10,
  "domains": "sales,support",
  "tables": "",
  "role": "org_admin"
}
```

Solo `question` è obbligatorio. `k` è il numero di risultati chiesti a ogni database (10 se omesso). `domains` e `tables` sono nomi separati da virgole che restringono la ricerca. L'header `X-Provisa-Role` seleziona il ruolo come su `POST /data/sql`.

**Risposta.** `text/event-stream`, un messaggio JSON su ogni riga `data:`. Il campo `type` dice di quale messaggio si tratta.

| `type` | Quando | Altri campi |
| --- | --- | --- |
| `start` | Per primo | `sources`: i database in cui si cerca. `rows`: le colonne in cui non si può cercare, ciascuna con il motivo |
| `source` | Una volta per ogni database, nell'ordine in cui finiscono | `source`: il database. `rows`: i suoi risultati migliori, poi le sue colonne in cui non si è cercato. `remaining`: i database in cui si sta ancora cercando |
| `done` | Per ultimo, quando la ricerca è completa | Nessuno |
| `error` | Per ultimo, quando la ricerca fallisce dopo essere iniziata | `detail`, `code` (`null` quando l'errore non ne ha uno) e `params` |

```text
data: {"type":"start","sources":["PostgreSQL 1","PostgreSQL 2",null],"rows":[]}

data: {"type":"source","source":"PostgreSQL 2","rows":[{"domain":"sales","table":"notes","column":"body","row_key":"7","snippet":"Their late payment was waived","score":0.91,"ranked_by":"meaning+keyword","mentions":"[]","not_searched":null}],"remaining":["PostgreSQL 1",null]}

data: {"type":"done"}
```

Una riga ha le colonne che restituisce `provisa.search_text`; `mentions` è un array JSON come testo. `not_searched` è `null` su un risultato. Su una colonna in cui non si è cercato contiene il motivo, e accanto sono compilati solo `domain`, `table` e `column`.

- **Nomi.** Un database è indicato con l'etichetta del suo tipo o marchio nel selettore delle origini, come `PostgreSQL` o `GitHub`. Quando una ricerca ne copre due uguali vengono numerati, e un nome indica lo stesso database in ogni messaggio di quella ricerca. `Provisa` indica le tabelle e le viste proprie di Provisa. `null` è la biblioteca di riferimento, che conta come un database. Gli id delle origini non vengono mai inviati.
- **Database rifiutati.** Un database di cui al ruolo è rifiutata ogni lettura non viene elencato, e la numerazione non lo rivela. Uno rifiutato dopo l'inizio della ricerca non riceve alcun messaggio `source` e scompare dal `remaining` successivo.
- **Database lenti o in errore.** Nessuno dei due fa fallire la ricerca. Una colonna il cui database ha risposto con un errore, o non ha risposto in tempo, si trova nelle `rows` di quel database con il motivo. La ricerca termina con `error` quando nessun database ha risposto.
- **Parole chiave.** Ogni parola inglese della domanda viene cercata anche in tutte le forme che le attribuisce il dizionario: `deliveries` trova `delivery`, `paid` trova `paying`, `went` trova `goes`. Una riga ottiene il punteggio in base alle parole intere che contiene e che sono una di quelle forme. Le parole non vengono ridotte a una radice, quindi un sostantivo e un verbo che sono parole diverse del dizionario non si trovano a vicenda per parola chiave: `deliveries` non trova `delivered`. Una parola che il dizionario non elenca, come un nome, un codice o una parola di un'altra lingua, viene cercata così come è stata digitata.
- **Classifica.** I risultati di ogni database sono classificati tra loro. Ordinate i risultati di più database per `score`.
- **Limite di tempo.** La ricerca prosegue finché il timeout della sua richiesta è quasi raggiunto, poi indica ciò che non è terminato.
- **Annullamento.** Chiudete la richiesta. Le istruzioni ancora in esecuzione vengono annullate tramite i loro driver. [Tre driver non prevedono l'annullamento](engines.md#statements-that-cannot-be-cancelled).

Una chiamata rifiutata prima del primo messaggio è un normale errore HTTP. Il testo di un messaggio `error` viene oscurato come quello di un errore HTTP.

---

### `POST /data/query`

Un solo endpoint per ogni linguaggio di query. Accetta GraphQL, SQL o Cypher e riconosce quale ha ricevuto.

Le query Cypher possono anche essere inviate all'endpoint dedicato `POST /data/cypher`.

**Corpo della richiesta:**

```json
{
  "query": "{ orders { id } }",
  "variables": {},
  "role": "org_admin"
}
```

`variables` contiene le variabili di una query GraphQL, o i parametri di una query Cypher per nome, senza il `$`. `POST /data/cypher` li accetta allo stesso modo. Su entrambi gli endpoint, una richiesta Cypher che invia `params` è rifiutata con `400` e codice `cypher.refused`.

Restituisce `{"data": ...}` per GraphQL, `{"columns": [...], "rows": [...]}` per SQL e Cypher.

Gli header `X-Provisa-Redirect`, `X-Provisa-Redirect-Format` e `X-Provisa-Redirect-Threshold` si applicano a tutti e tre. Vedere [Redirect](#redirect).

---

### `POST /data/sql/explain`

Spiega o analizza un'istruzione SQL attraverso la pipeline governata.

L'endpoint avvolge l'SQL **governato** nella sintassi EXPLAIN del dialetto, cioè l'istruzione che gira davvero sotto il ruolo del chiamante dopo RLS e mascheramento. Il piano che vedete riguarda la versione autorizzata della query. Non è il piano dell'input grezzo.

**Corpo della richiesta:**

```json
{
  "sql": "SELECT id, amount FROM orders",
  "role": "org_admin",
  "analyze": false
}
```

Impostare `analyze: true` per eseguire EXPLAIN ANALYZE. La query viene eseguita e il piano riporta conteggi di righe e tempi reali. Non tutti i dialetti supportano ANALYZE; vedi la tabella in [Piani di query e statistiche](engines.md#query-plans-and-statistics).

**Risposta.** `{"plan": "<plan text or JSON>", "dialect": "trino", "analyzed": false}`

`400` quando il dialetto non ha supporto EXPLAIN, o quando viene richiesto `analyze: true` su un dialetto che non lo supporta (es. SQLite).

---

### `GET /data/engine/state`

Restituisce lo stato corrente dello shard del motore senza risvegliarlo.

La UI interroga questo endpoint per mostrare un banner di avvio mentre il motore parte a freddo. Non sveglia mai il motore, quindi interrogarlo è sicuro e non conta come attività per lo spegnimento per inattività.

**Risposta:**

```json
{"state": "ready"}
```

Valori possibili:

| Stato | Significato |
| --- | --- |
| `always-on` | Desktop, self-hosted o coordinator BYO; nessuna gestione del ciclo di vita |
| `ready` | Lo shard è attivo e accetta query |
| `starting` | Cold-start in corso |
| `stopped` | Lo shard è scalato a zero |

---

### `POST /data/engine/prewarm`

Innesca un risveglio del motore senza eseguire una query.

Restituisce subito `202 Accepted`, e il risveglio avviene in background. Usatelo quando volete il motore pronto prima che arrivi la prima query, per esempio da uno scheduler che lancia query qualche minuto dopo.

**Risposta.** `202 Accepted`, corpo `{"started": true}`

---

### `GET /data/rest/{domain_id}/{table_name}`

Endpoint REST semplice auto-generato per ogni tabella registrata. La query string mappa sugli argomenti GraphQL e la richiesta viene compilata ed eseguita attraverso la stessa pipeline (RLS, mascheramento, routing) di GraphQL.

**Parametri di query:**

- `limit`: righe massime (≥ 1)
- `offset`: righe da saltare (≥ 0)
- `fields`: nomi di campo separati da virgole come li scrive lo schema GraphQL, in camelCase con la convenzione di denominazione predefinita, ad es. `?fields=orderId,amount` (predefinito: tutti i campi scalari). I nomi di campo di `filter` e `orderBy` seguono la stessa grafia. JSON:API prende invece il nome fisico della colonna (`fields[orders]=order_id`).
- `filter`: array JSON di oggetti filtro `{"field", "comparator", "value"}`. Un valore è letto come il tipo della sua colonna, quindi `"100"` su una colonna numerica si confronta come 100; un valore che il tipo della colonna non può contenere restituisce `400`.
- `where`: un'intera condizione come un unico oggetto JSON, con la forma dell'argomento `where` di GraphQL: `_and`, `_or`, `_not`, ogni operatore e la condizione propria di una relazione, es. `?where={"_or":[{"region":{"eq":"EU"}},{"customer":{"name":{"like":"A%"}}}]}`. I nomi seguono la grafia GraphQL. Una richiesta indica `filter` o `where`; entrambi insieme restituiscono `400`.
- `orderBy`: array JSON di oggetti di ordinamento `{"field", "direction"}`. `direction` è uno dei sei valori del [formato `orderBy`](#orderby-argument-format). `field` può essere un percorso puntato attraverso una relazione a uno (`customer.name`); con `groupBy` può essere `aggregate.count` o `aggregate.<function>.<field>`.
- `fieldArgs`: gli argomenti dei campi letti, come un unico oggetto JSON per percorso puntato del campo, es. `?fields=id,lines.sku&fieldArgs={"lines":{"order_by":[{"sku":"asc"}],"limit":2}}`. La chiave `""` è la tabella stessa e accetta gli argomenti senza un parametro proprio, come `distinct_on` o `having`. Un percorso che la richiesta non legge restituisce `400`.
- `params`: i parametri della tabella come un unico oggetto JSON per nome di parametro, es. `?params={"region":"EU"}`. Una tabella registrata su un'API, o una tabella di query, ha un parametro per ogni input che la sua sorgente accetta. Una lettura senza un parametro obbligatorio restituisce `400` indicandone il nome, come un nome per cui la tabella non ha parametri. Ogni valore è verificato rispetto al tipo del suo parametro.

I valori di filtro e di parametro viaggiano come variabili accanto al testo GraphQL che l'endpoint costruisce, quindi un valore con virgolette è confrontato così come è scritto.

Il ruolo autenticato è obbligatorio; le richieste non autenticate restituiscono `401`. Una specifica OpenAPI per queste route è servita su `GET /data/rest/openapi.json` con Swagger UI su `GET /data/rest/docs`.

**Cache delle risposte:** attivazione con un'intestazione di richiesta, `Cache-Control: max-age=N` o `x-provisa-cache: true` (vedere [Intestazioni di richiesta della cache delle risposte](#response-cache-request-headers)). Ogni risposta riporta `X-Provisa-Cache: HIT|MISS`, e `X-Provisa-Cache-Age` in caso di hit.

#### Explorer OpenAPI / Swagger UI {: #openapi-swagger-ui-explorer }

La pagina dell'explorer OpenAPI (`/app/openapi`) incorpora Swagger UI in un iframe isolato. La specifica è limitata al ruolo, quindi compaiono solo le tabelle e le colonne che il ruolo corrente può vedere, e il selettore di dominio può restringerla ancora. La UI passa da sola tra tema chiaro e scuro.

La pagina carica l'HTML della specifica con `fetch()` invece che con un `src` diretto dell'iframe. Così la richiesta porta il token bearer della sessione e le richieste relative di Swagger UI si risolvono sulla stessa origine.

Aperta da un link NL "Apri in OpenAPI", o da "Vedi in OpenAPI" nel pannello Provisa della pagina GraphQL, la pagina espande l'endpoint di destinazione, compila i parametri di query dall'URL che riceve (es. `aggregate`, `groupBy`) e fa clic su Execute, interrogando il DOM perché ogni passo finisca prima che parta il successivo.

---

### `GET /data/jsonapi/{domain_id}/{table_name}`

Endpoint conforme a [JSON:API](https://jsonapi.org) auto-generato per ogni tabella registrata. Stessi RLS, mascheramento e routing di GraphQL.

**Header `Accept`:** deve includere `application/vnd.api+json` (il tipo MIME JSON:API) altrimenti la richiesta restituisce `406`.

**Parametri di query:**

- `fields[<type>]`: insiemi di campi sparsi, ad es. `?fields[orders]=amount`. I nomi sono i nomi fisici delle colonne, ad es. `fields[orders]=order_id`, come per `filter[...]`, `sort` e le chiavi degli attributi emessi. REST prende invece la grafia GraphQL (`fields=orderId`).
- `filter[<col>]` / `filter[<col>][<op>]`: es. `?filter[region]=US`, `?filter[amount][gt]=100`. Un valore è letto come il tipo della sua colonna; un valore che il tipo non può contenere restituisce `400`.
- `filter`: un'intera condizione come un unico oggetto JSON, come il `where` dell'endpoint REST, con i nomi fisici: `?filter={"_or":[{"region":{"eq":"EU"}},{"order_total":{"gt":100}}]}`.
- `params`: i parametri della tabella come un unico oggetto JSON per nome di parametro, es. `?params={"region":"EU"}`, come sull'endpoint REST. Un parametro obbligatorio mancante restituisce `400` indicandone il nome; un nome sconosciuto o un valore di tipo errato restituisce `400` con `source.parameter` uguale a `params`. I link di paginazione mantengono il parametro.
- `sort`: separato da virgola, prefisso `-` per ordine decrescente, es. `?sort=-created_at,amount`. Una chiave può essere un percorso puntato attraverso una relazione a uno (`customer.name`) e può terminare con `:nulls_first` o `:nulls_last`. Con `groupBy` può essere `aggregate.count` o `aggregate.<function>.<column>`.
- `page[number]` / `page[size]`: paginazione
- `page[offset]`: le righe saltate prima della prima pagina, per un inizio che non è un multiplo di `page[size]`
- `fieldArgs`: gli argomenti dei campi letti, come sull'endpoint REST, con i nomi fisici
- `page[total]`: `true` conta le righe che corrispondono al filtro e restituisce `meta.total` e `links.last`. Senza di esso la risposta porta solo `links.self`, `links.first`, `links.prev` e `links.next`, e il database non esegue alcun conteggio. Qualsiasi valore diverso da `true` o `false` restituisce `400`. I link di una risposta mantengono il parametro.
- `aggregate`: funzioni di aggregazione separate da virgola da eseguire al posto del recupero righe: `count`, `sum`, `avg`, `stddev`, `variance`, `min`, `max`. Usare `?aggregate=count,sum` per richiedere un sottoinsieme. Le risposte di aggregazione restituiscono `data: null` con i risultati in `meta.aggregate`.
- `groupBy`: nomi di colonna separati da virgola; usato con `?aggregate=` per raggruppare i risultati. Sono valide solo le colonne nell'enum `DistinctOnColumn` della tabella; il server restituisce `400` per qualsiasi colonna che il ruolo non può vedere.
- `includeNodes`: `true` per includere le colonne scalari della tabella base (e gli scalari della dimensione unita nominati in `include=`) all'interno dell'array `nodes` di ogni riga di gruppo. Richiesto quando una query NL group-by richiede anche dettagli di dimensione.

- `include` — nomi di relazione separati da virgole, nella grafia fisica, ad es. `?include=order_items,shipment`. Ogni risorsa correlata è restituita una volta in `included`, e ogni risorsa primaria collega ciò che include sotto `relationships.<name>.data` (un elenco di identificatori di risorsa per una relazione a-molti, un identificatore o `null` per una a-uno).

Le risposte sono oggetti risorsa con `type`/`id`/`attributes`. Nessuna tabella viene rifiutata perché non dichiara una chiave primaria. L'`id` di una risorsa viene scelto in quest'ordine:

1. La sua chiave primaria dichiarata. Per una chiave composta, i valori sono uniti da `:` nell'ordine della chiave (`7:2` per la riga 2 dell'ordine 7). Un `:` o un `\` dentro un valore è preceduto da `\`.
2. La colonna a cui punta una relazione approvata.
3. Una colonna chiamata `id`.
4. La posizione della risorsa nella risposta.

Una ricerca di una singola risorsa (`GET /data/jsonapi/{domain_id}/{table_name}/{id}`) è offerta solo quando l'id è un vero identificatore, uno dei primi tre. Una tabella identificata solo dalla posizione risponde alle richieste di elenco e agli include ma non alle ricerche di una singola risorsa.

Per `include`, una risorsa raggiunta da una relazione molti-a-uno è identificata dalla colonna a cui punta quella relazione. Una risorsa raggiunta da una relazione uno-a-molti è identificata dalla sua chiave primaria quando ne è dichiarata una, altrimenti dalla sua posizione tra le risorse incluse del suo genitore. Ogni riga figlia resta una risorsa a sé.

Gli errori seguono la forma dell'oggetto di errore JSON:API.

**Cache delle risposte:** attivazione con un'intestazione di richiesta, `Cache-Control: max-age=N` o `x-provisa-cache: true` (vedere [Intestazioni di richiesta della cache delle risposte](#response-cache-request-headers)). Ogni risposta riporta `X-Provisa-Cache: HIT|MISS`, e `X-Provisa-Cache-Age` in caso di hit. Due forme discordanti restituiscono `400` come oggetto errore JSON:API.

#### Comandi JSON:API {: #jsonapi-commands }

I comandi assegnati a un ruolo sono serviti a `/data/jsonapi/<domain>/commands/<name>`.

- Un comando di tipo query: `GET /data/jsonapi/<domain>/commands/<name>` con gli stessi parametri `filter`, `sort`, `page[number]`, `page[size]` e degli argomenti dichiarati che leggono le tabelle. Le righe vengono restituite sotto `meta.rows`; una riga di comando non è una risorsa, quindi non c'è alcun involucro `data`.
- Un comando di tipo mutation: `POST /data/jsonapi/<domain>/commands/<name>`. Il corpo è un oggetto JSON il cui campo `meta` contiene gli argomenti del comando. La risposta porta il valore di ritorno sotto `meta`.

Il nome `commands` è riservato: una tabella chiamata `commands` viene rifiutata alla registrazione, così il percorso dei comandi non oscura mai una tabella.

#### Explorer JSON:API {: #jsonapi-explorer }

La pagina explorer JSON:API (`/app/jsonapi`) è una UI browser su questi endpoint. Selezionare una tabella dall'elenco raggruppato per dominio, quindi configurare:

- **Fields.** Scegliere quali colonne includere (sparse fieldset); lasciare tutto deselezionato per richiedere ogni colonna.
- **Relationships.** Selezionare i nomi delle relazioni derivate da FK da caricare tramite `?include=`.
- **Filter.** Campo, operatore (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `like`) e valore.
- **Sort.** Un campo, crescente o decrescente.
- **Aggregate.** Scegliere le colonne di group-by dall'elenco validato dal server, quindi selezionare una o più funzioni di aggregazione; quando sono selezionate colonne di group-by, una checkbox "Include nodes" aggiunge le colonne scalari della tabella base a ogni riga.
- **Page size.** Risorse per pagina, con navigazione primo/precedente/successivo/ultimo.

I risultati vengono renderizzati in una vista di riepilogo formattata (card di risorsa con ancore di relazione cliccabili) o in una scheda JSON grezzo. L'URL della richiesta live viene mostrato e può essere copiato. La selezione della tabella e la page size persistono tra le sessioni in `localStorage`.

Quando si arriva da un link NL "Open in JSON:API", l'explorer preseleziona la tabella e popola il selettore di aggregazione dai parametri di query generati da NL, poi esegue automaticamente la richiesta.

---

### `POST /query/nl`

Invia una domanda in linguaggio naturale. Il servizio avvia un job asincrono e restituisce immediatamente `202 Accepted` con un `job_id`. Richiede un provider LLM configurato nella sezione di configurazione `ai_models`.

**Corpo della richiesta:**

```json
{"q": "How many orders were placed last month?", "role": "org_admin"}
```

`strict` stabilisce che cosa possono usare le query generate: `"api"` (il valore predefinito), `"sql_cypher"` o `"any_join"`. Per un ruolo che non può aggirare le relazioni approvate, all'ultimo si risponde come a `"sql_cypher"`. `GET /query/nl/mode` elenca le scelte di cui dispone il ruolo attivo, come `{"choices": [...]}`. I valori precedenti `true` e `false` funzionano ancora, come `"api"` e `"any_join"`.

Restituisce `{"job_id": "<id>"}`. Il superamento del rate limit NL per ruolo restituisce `429` con un header `Retry-After`.

**Recuperare il risultato:**

- `GET /query/nl/{job_id}`: polling. Restituisce il documento del job.
- `GET /query/nl/{job_id}/stream`: SSE. Un evento `branch` per ogni target di generazione man mano che si completa, poi un evento `done`.

Tre cicli di generazione (Cypher, GraphQL, SQL) vengono eseguiti in parallelo, ciascuno validato attraverso il compilatore e raffinato in caso di errore. Il prompt è scoped allo schema visibile del ruolo. Il documento del risultato chiavizza ogni branch per target:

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

`elapsed_ms` indica quanto tempo ha impiegato la query, e `route` come è stata data la risposta: `direct` (dalla sua origine), `engine` (dal motore di federazione) o `cache`. Entrambi sono `null` per un ramo senza query; `route` è `null` anche per una lettura di riga JSON:API o OpenAPI, a cui risponde il suo endpoint.

Un ramo che esaurisce le iterazioni restituisce `query: null`, `result: null` e una stringa `error`. Ogni query generata gira con i diritti del consumatore e la governance della fase 2 applicata; il servizio non aggira mai la governance.

#### La pagina Ask your data {: #the-ask-your-data-page }

**Ask your data** è un [agente](define-an-agent.md) fornito con Provisa, nella pagina Agents. Lavora entro i domini e con il ruolo scelti nel riquadro della domanda. Invio pone la domanda, e Maiusc+Invio aggiunge una riga. La risposta si apre con un riepilogo e le righe, disegnate come grafico dove è adatto e altrimenti come tabella. Accanto, la pagina dice come è stata data la risposta alla domanda, e sotto mostra la query in ogni linguaggio. Potete porre una domanda di approfondimento in fondo alla pagina.

#### Group-By NL con dettagli di dimensione {: #nl-group-by-with-dimension-details }

Prendete una query NL con group-by che proietta anche colonne da una tabella di dimensione unita, come "numero di richieste per utente con nome utente ed email". Il runner ricava percorsi puntati per campo (`dim_paths`) dalle colonne di dimensione nel SELECT. Quei percorsi riempiono il parametro `includeNodes=` negli URL generati per i pannelli JSON:API e OpenAPI, così quei pannelli chiedono gli stessi campi della dimensione unita che hanno risolto i rami SQL e GraphQL. Senza di essi, `includeNodes=true` restituirebbe solo i campi scalari propri della tabella aggregata di base.

Sul pannello gRPC, il `{Type}GroupByRequest` generato porta `include_nodes` (bool) e `include` (stringa ripetuta di nomi di campo relazione). La `{Type}GroupByRow` restituita include un campo `nodes` tipizzato con le righe di dettaglio della dimensione.

---

### `GET /data/sdl`

Restituisce l'SDL GraphQL per lo schema di un ruolo.

**Header:** `X-Provisa-Role: <role_id>` (obbligatorio)

**Parametri di query:**

- `domain`: id di dominio separati da virgola. Quando impostato, la risposta è filtrata al/ai dominio/i nominato/i e alle tabelle raggiungibili da essi.

**Risposta:** SDL GraphQL `text/plain`.

---

### `GET /data/introspection`

Restituisce il JSON di introspezione GraphQL, opzionalmente filtrato per dominio.

**Header:** `X-Provisa-Role: <role_id>` (obbligatorio)

**Parametri di query.** `domain` accetta id di dominio separati da virgola.

**Risposta:** risultato di introspezione `application/json`.

---

### `GET /data/graph-schema`

Restituisce la vista a grafo dello schema del ruolo: le etichette dei nodi e i loro tipi di relazione, per client Cypher/grafo. Include `pk_columns` per etichetta di nodo così i chiamanti possono determinare le colonne di chiave primaria.

**Risposta.** `application/json` con `node_labels` (ognuna con `pk`/`pk_columns`) e `relationship_types`.

Ogni tipo di relazione porta anche `junction_table_name` e `properties`. Su un arco di giunzione, il primo nomina la tabella associativa che attraversa e il secondo elenca le sue colonne, leggibili come `r.attr` e filtrabili in `WHERE`. Su un arco basato su chiave esterna il nome è `null` e l'elenco è vuoto: così un client distingue i due. La tabella di giunzione non è mai un'etichetta di nodo. È l'arco, quindi non ha un'etichetta in un client di grafi né una riga in `node_labels`.

---

### `GET /data/domains`

Restituisce gli id di dominio accessibili al ruolo richiedente.

**Header:** `X-Provisa-Role: <role_id>` (obbligatorio)

**Risposta:** `["sales", "support", ...]`

---

### `GET /data/schema-version`

Restituisce la stringa della versione corrente dello schema. Combina un nonce per-boot con un contatore di rebuild. I client usano questo valore per invalidare le cache dello schema dopo i riavvii del server.

**Risposta:** `{"version": "<boot-id>-<counter>"}`

---

### `GET /data/catalog`

Restituisce il catalogo del ruolo con cui viene eseguita la richiesta: le tabelle servite a quel ruolo, come le fornisce l'elenco Arrow Flight.

**Risposta.** `{"tables": [{"path": ["<domain>", "<table>"], "schema": "<base64>"}]}`. `schema` è lo schema Arrow della tabella nella codifica Arrow IPC: ogni colonna con il nome con cui SQL la legge, con il suo tipo registrato, la sua descrizione e i suoi metadati di chiave (`primary_key`, `references`) nei metadati del campo. Comandi e metriche non vengono elencati.

Il ruolo è quello stabilito dal livello di autenticazione (`X-Provisa-Role` può richiedere un ruolo detenuto, o un insieme separato da virgole). Un deployment senza provider di autenticazione elenca l'intero catalogo, come l'elenco Flight. Il driver JDBC legge questa route quando la porta Flight non è raggiungibile.

---

### `GET /data/proto/{role_id}`

Restituisce il file `.proto` auto-generato per un ruolo.

**Risposta:** schema protobuf `text/plain`.

`{role_id}` è un ruolo posseduto dal chiamante, oppure un insieme di ruoli posseduti separati da virgole (`analyst,org_admin`), servito come il meta-ruolo dell'insieme: l'unione di quanto concesso ai suoi membri. Un ruolo che il chiamante non possiede viene rifiutato con `403 auth.role_not_assigned`, e un id di meta-ruolo indicato direttamente con `403 auth.meta_role_named`. `?domains=a,b` restringe il proto a quei domini; un dominio che il ruolo non raggiunge viene rifiutato con `403 data.domain_not_accessible`. Un ruolo senza superficie dati risponde `404 data.no_proto_for_role`, un ruolo sconosciuto `404 data.no_role` e un modello non ancora costruito `503 data.schema_cache_not_ready`.

Ogni tabella nello schema del ruolo produce un `message` proto. Le relazioni producono campi di messaggio annidati. Il servizio elenca RPC solo per le tabelle alla radice dello schema del ruolo, le stesse del suo tipo `Query` GraphQL; una tabella correlata ha il suo messaggio e si raggiunge attraverso la sua relazione.

Aggiungere `?domains=a,b` per limitare il file a quei domini. Il servizio elenca allora RPC per le tabelle proprie dei domini scelti; le tabelle a esse correlate compaiono come messaggi.

Il file segue il modello. Viene rigenerato con lo schema del ruolo ogni volta che il modello o il ruolo cambia, anche per un meta-ruolo. Mappatura dei tipi: `integer → int32`, `bigint → int64`, `varchar → string`, `decimal → double`, `boolean → bool`, `timestamp → google.protobuf.Timestamp`.

---

### `GET /data/subscribe/{table}`

Stream Server-Sent Events per notifiche di cambiamento in tempo reale da una tabella.

La consegna delle notifiche usa un provider pluggable scelto per tipo di origine: le origini PostgreSQL usano `LISTEN/NOTIFY` (via asyncpg), le origini MongoDB usano Change Streams (`collection.watch()`), e le origini Kafka usano consumer group. Ogni provider implementa un'interfaccia comune di watch asincrona. Il filtraggio RLS e la validazione dello schema si applicano indipendentemente dal provider. Sono supportate anche origini WebSocket e RSS.

**Intestazione `X-Provisa-Sink`.** Impostarla su un target Kafka (es. `kafka://broker:9092/topic`) per reindirizzare gli eventi di cambiamento verso un sink Kafka invece della risposta SSE. Il server avvia un consumer sink e restituisce `202 Accepted` quindi nessuno stream resta aperto.

### `POST /data/sources/{source_id}/signal`

Comunica a Provisa che una sorgente è cambiata, senza righe: il ricevitore del segnale di modifica `signal`. Ogni tabella della sorgente il cui segnale di modifica è `signal` (il proprio, altrimenti quello della sorgente) viene trattata come scritta, come per una scrittura tramite Provisa: le sue risposte in cache vengono scartate, le viste materializzate su di essa diventano obsolete e viene richiesta una costruzione della sua replica. La costruzione di una tabella protetta dal carico attende la sua finestra fuori picco. `?table=schema.table` segnala una tabella.

Il ruolo del chiamante ha bisogno del diritto di scrittura e deve raggiungere il dominio di ogni tabella che segnala. La risposta è `202 Accepted` con le tabelle segnalate:

```json
{"signalled": ["public.orders"]}
```

Una sorgente inesistente, o una `table` che non ha, risponde `404`; una sorgente senza tabelle sul segnale di modifica `signal` risponde `409`, perché non verrebbe aggiornato nulla.

---

## Endpoint REST Admin {: #admin-rest-endpoints }

### Config

#### `GET /admin/config`

Scarica il `provisa.yaml` corrente come `application/x-yaml` con un header `Content-Disposition: attachment`.

#### `PUT /admin/config`

Carica un YAML di configurazione rivisto. Il server scrive un backup `.bak`, salva il nuovo file, ricarica da esso le impostazioni del deployment e lo applica al model store come seed esplicito e unico: ciò che il file dichiara viene aggiunto o aggiornato tramite il model store, e nulla viene rimosso. Un riavvio successivo legge le impostazioni del file e non applica mai più il suo modello; dopo il primo avvio solo il model store possiede il modello.

**Corpo della richiesta:** Contenuto YAML grezzo.

**Risposta:**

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

`text_proposals` è descritto in [Proposte di testo di un'applicazione](#text-proposals-of-an-apply).

In caso di errore di reload: `{"success": false, "message": "<error>"}`.

#### Proposte di testo di un'applicazione {: #text-proposals-of-an-apply }

`PUT /admin/config` e `POST /admin/import/hasura/apply` rispondono `text_proposals`: una voce per ogni tabella che l'applicazione ha registrato per la prima volta, nell'ordine in cui la configurazione le dichiara. Una tabella che l'org aveva già non ha voce, quindi riapplicare lo stesso file risponde un elenco vuoto. Una prova a vuoto non registra nulla e non ne risponde alcuna.

Ogni voce nomina la tabella (`source_id`, `schema_name`, `table_name`) e contiene la `proposal` che il modulo di registrazione mostra per essa, letta da un campione delle colonne di testo della tabella:

| Campo | Significato |
|---|---|
| `status` | `sampled`; `failed` (la tabella è registrata, non è stato possibile leggere il campione, `error` dice perché); `not_read` (nulla campiona l'origine, oppure la tabella è ritirata); `source_declares` (un'origine applicativa, il cui connettore tagga le proprie colonne in linguaggio naturale) |
| `columns` | Una per ogni colonna di testo valutata: `ticked` è ciò che il modulo spunterebbe come `natural_language`, `reason` il perché, con `values`, `words` (mediana delle parole) e `different` (quota di valori distinti) |
| `key` | La chiave primaria della tabella. Vuota: nulla viene spuntato, e `suggested_key` è la colonna che il campione suggerisce |
| `updates_followed` | Se l'origine fornisce da sé le proprie modifiche; quando è falso, `suggested_timestamp` è la colonna che il campione suggerisce come momento dell'ultima modifica della riga |

Una proposta non tagga nulla. Sono i `tag_assignments` della configurazione a stabilire che cosa è taggato.

I campioni di un'applicazione vengono letti insieme, al massimo 8 tabelle alla volta, quindi la risposta attende i campioni più lenti e non ogni campione a turno. Un campione fallito compare nella risposta accanto agli altri e l'applicazione resta valida.

`provisa apply` stampa una riga per proposta dopo i conteggi; `--json` stampa la risposta così com'è.

#### `GET /admin/config/live`

Scarica il modello così com'è, scritto come file di configurazione. Contiene le impostazioni del file di deployment, con ogni sezione del modello letta dal model store: store, regioni, origini, domini, ruoli, data product, termini del glossario, tabelle e loro colonne, relazioni, metriche, tag e loro assegnazioni, filtri di riga, command, webhook, trigger pianificati e regole di denominazione. Applicato a un model store vuoto, il file costruisce lo stesso modello. Ciò che il deployment inserisce in ogni store (le origini integrate e le loro tabelle, i domini di sistema, `org_admin` e `platform_admin`) resta fuori.

**Parametro di query.** `sections` (facoltativo) è un elenco di sezioni del modello separate da virgole, ad es. `sources,tables`. Vengono scritte solo quelle sezioni; un nome sconosciuto risponde 400 `settings.export_unknown_section`.

L'endpoint è aperto in ogni deployment a un chiamante con il diritto sulle impostazioni del deployment; la sezione File di configurazione della pagina di amministrazione lo offre come **Esporta modello**.

Restituisce `application/x-yaml` con `Content-Disposition: attachment; filename=provisa.live.yaml`.

#### `GET /admin/config/diff`

Restituisce i due lati del diff di configurazione, `original` (la base all'avvio) e `current` (lo stato attuale), normalizzati allo stesso modo, così il confronto mostra solo i cambiamenti reali e ignora riordini e modifiche ai commenti.

**Risposta:**

```json
{"original": "<yaml>", "current": "<yaml>"}
```

#### `POST /admin/config/patch`

Genera una patch in formato diff unificato dalla baseline alla configurazione inviata.

Inviate lo YAML rivisto come corpo della richiesta. La risposta è un file `text/x-patch` (`provisa.config.patch`) che `git apply` o `patch` possono applicare così com'è, comodo per fare il commit, tramite una pipeline CI/CD, delle modifiche di configurazione fatte nella UI.

---

### Settings

#### `GET /admin/settings`

Restituisce le impostazioni della piattaforma correnti in JSON.

**Risposta:**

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

Aggiorna le impostazioni della piattaforma a runtime. Ogni campo è facoltativo, e cambiano solo le chiavi presenti nel corpo.

**Corpo della richiesta (esempio parziale):**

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

Campi aggiornabili per sezione:

- `redirect`: `enabled`, `threshold`, `default_format`, `ttl`
- `sampling`: `default_sample_size`
- `cache`: `default_ttl`
- `naming`: `domain_prefix`, `convention`. Scrive sul file di configurazione e innesca il reload dello schema.
- `relationships`: `auto_track_fk`. Governa solo il tracciamento delle chiavi esterne. Una relazione basata su tabella di giunzione è dichiarata alla registrazione della tabella e non viene mai inferita, quindi questa impostazione non la riguarda.
- `otel`: `endpoint`, `service_name`, `sample_rate`, `support_endpoint`, `support_redact_sql_literals`, `support_redact_attributes`

**Risposta:**

```json
{"success": true, "updated": ["otel.support_endpoint", "cache.default_ttl"]}
```

---

### Modelli IA {: #ai-models }

#### `GET /admin/ai-models`

Restituisce le assegnazioni di modello IA dell'org attiva, il registro dei modelli vettoriali e il rate limit NL.

**Risposta:**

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

`ai_models` ha una voce per ruolo: `table_description`, `column_description`, `relationship_inference`, `sql_generation`, `table_selection`, `mcp_chat` e `glossary_term_finding`. Ogni voce è un nome di modello, o un oggetto con `vendor`, `model` e un `fallback` facoltativo. L'id del modello nell'esempio è illustrativo.

Le chiavi API non vengono mai restituite. `api_keys_set` dice solo se l'organizzazione ha salvato una chiave per ogni fornitore e per Jev. Una chiave fornita dall'ambiente del deployment non viene conteggiata. `deployment_keys` è `true` su un'installazione con una sola organizzazione, dove un fornitore senza chiave impostata ripiega sulla variabile d'ambiente del deployment. Su un server con molte organizzazioni è `false`. Vedere [Da dove viene una chiave AI](secrets.md#where-an-ai-key-comes-from). Le modifiche valgono dalla richiesta successiva, senza riavvio.

#### `PUT /admin/ai-models`

Aggiorna le assegnazioni di modello IA dell'org, il registro dei modelli vettoriali, o il rate limit NL. Ha effetto alla richiesta successiva.

Ogni voce di `vector_models` può indicare come vengono chiesti gli embedding al suo servizio:

| Campo | Significato | Predefinito |
|---|---|---|
| `batch_texts` | Il massimo di testi contenuti in una richiesta | `null`, il limite proprio del fornitore |
| `batch_tokens` | Il massimo di token contenuti in una richiesta | `null`, il limite proprio del fornitore |
| `concurrent_requests` | Quante richieste vengono eseguite alla volta | `4` |
| `price_per_million_tokens` | Quanto fa pagare il servizio, in USD per milione di token di input. Il modulo di registrazione lo usa per calcolare il prezzo della prima esecuzione di embedding di una tabella | `null`, nessun prezzo e nessun costo mostrato |

Un valore di batch o di richiesta che non è un numero intero maggiore di zero viene rifiutato con un `400`, così come un prezzo inferiore a zero o che non è un numero.

#### `GET /admin/ai-models/vendors/{vendor}/models`

Restituisce i nomi dei modelli attualmente serviti da un vendor, per il selettore di modello.

L'elenco viene letto in tempo reale dall'API di elenco modelli del fornitore stesso, con la stessa chiave che usano le chiamate dell'organizzazione a quel fornitore ([Da dove viene una chiave AI](secrets.md#where-an-ai-key-comes-from)). Un modello uscito dopo questa build è selezionabile lo stesso giorno in cui il fornitore inizia a servirlo.

`{vendor}` può anche essere l'id di uno dei vostri endpoint AI abilitati. I suoi modelli vengono allora letti dall'indirizzo proprio dell'endpoint, con la chiave dell'endpoint.

| Stato | Codice | Quando |
|---|---|---|
| `400` | `ai_models.vendor_has_no_model_api` | Il fornitore non pubblica alcuna API list-models e nessun endpoint abilitato ha quell'id. Inserite direttamente il nome del modello |
| `409` | `ai.key_required` | Non c'è alcuna chiave da usare per il fornitore |
| `409` | `ai.endpoint_key_unset` | La chiave dell'endpoint si risolve in nulla |
| `409` | `ai.endpoint_key_from_server`, `ai.endpoint_address_from_server` | Su un server con molte organizzazioni, la chiave o l'indirizzo dell'endpoint viene dall'ambiente del server |
| `502` | `ai_models.vendor_list_failed` | Il fornitore ha rifiutato l'elenco con un errore HTTP |
| `502` | `ai_models.vendor_unreachable` | Il fornitore non è stato raggiungibile |

---

### Motore di federazione {: #federation-engine }

#### `GET /admin/federation-engine`

Restituisce la selezione corrente del motore di federazione, la sua configurazione di connessione e il registro completo dei motori selezionabili.

**Risposta:**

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

La chiave `current` è il motore in esecuzione in questo momento; `persisted` è ciò che è scritto nel file di configurazione e verrà caricato al prossimo riavvio. Divergono quando la configurazione è stata modificata ma il servizio non è ancora stato riavviato.

#### `PUT /admin/federation-engine`

Persiste una selezione del motore di federazione.

**Corpo della richiesta:**

```json
{"engine": "trino", "federation_engine_url": "http://trino-coordinator:8080"}
```

La scelta viene scritta nella configurazione della piattaforma e ha effetto dopo il prossimo riavvio del servizio, perché il motore si sceglie una volta all'avvio.

---

### Politica di dominio {: #domain-policy }

#### `POST /admin/domain-policy`

Modifica la politica di dominio dell'org attiva (`use_domains` / `default_domain`).

Il cambio non rimuove nulla. Viene rifiutato con `409` e il codice `settings.domain_policy_catalog_exists` finché l'organizzazione agente ha un catalogo: una tabella registrata, una sorgente o un dominio che il deployment non ha inserito come seed. I `params` del rifiuto contano ogni tipo (`tables`, `sources`, `domains`). Eliminate prima quegli oggetti, ciascuno con la propria azione, poi effettuate il cambio. Quando un file di configurazione dichiara una parte di quel catalogo, il codice è `settings.domain_policy_catalog_in_config`: il caricamento successivo lo ripristinerebbe, quindi la policy si imposta nel file di configurazione.

**Corpo della richiesta:**

```json
{
  "use_domains": true,
  "default_domain": "default"
}
```

`use_domains: null` cancella l'override dell'org e ritorna all'impostazione a livello di deployment. `use_domains: false` richiede `default_domain` (il singolo nome di dominio in cui atterrano tutte le tabelle). La ricostruzione del catalogo è sincrona; la risposta viene restituita una volta che gli schemi sono pronti.

---

### Osservabilità {: #observability }

#### `GET /admin/traces/recent`

Restituisce fino a N span completati recenti dal buffer di span in memoria.

**Parametri di query.** `limit` (predefinito 50, massimo 200)

**Risposta:** `{"traces": [...]}`

#### `GET /admin/dashboard/usage`

Le cifre sulle query dietro la [dashboard di amministrazione](admin.md#admin-dashboard), per la vostra organizzazione. `period` è `24h`, `7d` o `30d`. Richiede il diritto `observability`, e risponde `409` quando il log delle query è disattivato.

#### `POST /admin/query-engine/reload-catalog`

Ricarica a caldo un catalogo nominato nel coordinator del motore di federazione tramite la sua API REST. Riconnette la connessione interna di Provisa e riesegue il DDL OTel.

**Parametri di query:** `catalog` (predefinito `"otel"`)

**Risposta:**

```json
{"success": true, "errors": []}
```

#### `POST /admin/query-engine/restart`

Riavvia il container del motore di federazione (solo dev single-node).

**Parametri di query.** `container` (predefinito la variabile d'ambiente `QUERY_ENGINE_CONTAINER`, poi `"trino"`)

---

### Discovery

#### `POST /admin/discover/relationships`

Esegue la discovery delle relazioni mentre attendete. L'esecuzione viene memorizzata come una avviata dalla finestra di discovery, e le sue proposte vengono conservate come candidati.

**Corpo della richiesta:**

```json
{
  "scope": "domain",
  "domain_id": "sales",
  "kinds": ["foreign_keys", "semantics"]
}
```

`scope` è uno tra `"table"`, `"domain"` o `"cross-domain"`. Uno scope `"table"` confronta le tabelle del dominio di quella tabella e richiede `table_id` (integer). Uno scope `"domain"` richiede `domain_id`. Uno scope `"cross-domain"` confronta le tabelle di ogni dominio. Per confrontare domini o tabelle scelti, avviate un'esecuzione con `POST /admin/discover/runs`.

Il chiamante deve avere la capability `create_relationship`.

| Stato | Codice | Quando |
|---|---|---|
| `400` | `discovery.table_id_required` | `scope` è `"table"` e `table_id` manca |
| `400` | `discovery.domain_id_required` | `scope` è `"domain"` e `domain_id` manca |
| `404` | `discovery.table_not_found` | `table_id` non nomina alcuna tabella registrata |
| `422` | — | Il corpo ha un campo non nominato qui, oppure `kinds` è vuoto |

`kinds` nomina almeno uno tra `"foreign_keys"` e `"semantics"`. Il tipo `semantics` interroga il modello che la vostra organizzazione assegna all'inferenza delle relazioni. Quando il fornitore di quel modello non ha una chiave da usare, la richiesta viene rifiutata con `409` e codice `discovery.semantics_unavailable`.

**Risposta.** L'esecuzione, il numero di candidati trovati, i loro id e un rapporto per ogni tipo eseguito:

```json
{"run": {...}, "candidates_found": 12, "stored_ids": [1, 2, 3], "foreign_keys": {...}, "semantics": {...}}
```

Un'esecuzione che fallisce risponde `502` con codice `discovery.run_failed`.

#### Mappature MDM {: #mdm-mappings }

Un'esecuzione terminata può anche proporre viste che traducono il crosswalk di un MDM esterno in quello di Provisa. [Risoluzione delle entità](entity-resolution.md) spiega la revisione. Ogni route richiede `create_relationship`.

| Metodo | Percorso | Che cosa fa |
| --- | --- | --- |
| `GET` | `/admin/discover/runs/{run_id}/mdm-mappings` | Le tabelle che sembrano un crosswalk, ciascuna con la vista proposta, ciò che la vista fornisce e le evidenze. Risponde `409` mentre l'esecuzione è in corso |
| `POST` | `/admin/discover/mdm-mappings/sql` | La vista per le letture che avete scelto, dove una colonna si può leggere in più di un modo |
| `POST` | `/admin/discover/mdm-mappings/preview` | Che cosa fornisce il vostro SQL modificato. Corpo: `entity`, `sql` |
| `POST` | `/admin/discover/mdm-mappings` | Creare la vista. Corpo: `name`, `domain_id`, `sql`. Richiede anche `create_view` |

#### `GET /admin/discover/candidates`

Elenca i candidati di relazione in sospeso.

#### `POST /admin/discover/candidates/{candidate_id}/accept`

Accetta un candidato e lo registra come relazione.

**Corpo della richiesta (opzionale):** `{"name": "custom-relationship-name"}`

#### `POST /admin/discover/candidates/{candidate_id}/reject`

Rifiuta un candidato.

**Corpo della richiesta:** `{"reason": "Not a real join"}`

#### `GET /admin/discover/candidates/rejected/count`

Restituisce il conteggio dei candidati rifiutati.

#### `DELETE /admin/discover/candidates/rejected`

Elimina tutti i candidati rifiutati.

---

### Crawl delle origini dati {: #source-crawl }

#### `POST /admin/sources/crawl`

Esegue il crawl di un'origine dati per introspezionarne lo schema e registrare le tabelle.

---

### Ricerca tabelle dell'origine dati {: #source-table-search }

#### `GET /admin/sources/{source_id}/tables/search`

Cerca per nome le tabelle disponibili (non ancora registrate) in un'origine dati.

---

### Profilazione tabelle {: #table-profiling }

#### `POST /admin/tables/{table_id}/profile`

Esegue un profilo delle colonne su una tabella registrata: cardinalità, min/max e tassi di null.

---

### Descrizioni delle origini dati {: #source-descriptions }

#### `POST /admin/source-meta/db-description`

Genera descrizioni assistite da LLM per le tabelle e le colonne di un'origine dati.

---

### Object Storage

#### `GET /admin/org-storage`

Riporta l'ingombro di storage dell'org attiva rispetto alla sua allocazione a livello di piattaforma, e se l'org ha registrato un proprio store.

Quando l'org ha registrato un proprio DSN, le sue materializzazioni vanno lì e non vengono più conteggiate nell'allocazione. Il DSN stesso non viene mai restituito.

#### `GET /admin/platform/orgs/{org_id}/storage`

Lo stesso rapporto per un'organizzazione nominata. Richiede un amministratore di piattaforma.

#### `PUT /admin/platform/orgs/{org_id}/storage`

Registra (o cancella) lo store di materializzazione proprio di un'organizzazione nominata. Richiede un amministratore di piattaforma; un'organizzazione che non esiste è un 404.

**Corpo della richiesta:**

```json
{"storage_url": "s3://my-bucket/provisa?region=us-east-1&access_key=..."}
```

Il DSN viene verificato sul motore di federazione prima di essere accettato, quindi un DSN inutilizzabile fallisce alla registrazione e non ore dopo durante un aggiornamento. Il valore è cifrato a riposo e non viene mai restituito da GET.

Inviare `storage_url: null` per cancellare lo store proprio dell'org e riportare le sue materializzazioni allo store della piattaforma (e alla relativa allocazione). Il runtime dell'org viene ricostruito nella stessa chiamata, così il nuovo store è effettivo immediatamente.

---

### Cifratura dell'org {: #org-encryption }

#### `GET /admin/org-encryption`

Restituisce lo stato della chiave corrente dell'org: fingerprint, id e provenienza. Non restituisce mai il materiale della chiave.

Quando l'org non ha impostato alcuna chiave, restituisce `{"configured": false}`. Ogni org parte in questo stato ed eredita la chiave del deployment.

#### `PUT /admin/org-encryption`

Imposta o ruota la chiave di cifratura at-rest dell'org.

**Corpo della richiesta:**

```json
{"key_b64": "<32 raw bytes, base64-encoded>"}
```

Omettete `key_b64` perché Provisa generi una chiave. È la scelta più sicura, perché la chiave non compare mai in un appunti né in un log delle richieste. Fornire `key_b64` significa portare la vostra chiave.

La rotazione aggiunge una nuova voce attiva al key ring e mantiene quella precedente, così i dati scritti sotto la chiave precedente restano leggibili. La rotazione non è ri-cifratura. Non esiste un endpoint di eliminazione, perché ritirare l'ultima chiave renderebbe illeggibile ogni payload wrapped.

Il ring live viene ricollegato nella stessa chiamata, così la successiva scrittura cifrata usa immediatamente la nuova chiave.

---

### Import Hasura / DDN {: #hasura-ddn-import }

#### `POST /admin/import/hasura/preview`

Converte un archivio progetto Hasura v2 o DDN in una configurazione Provisa proposta senza scrivere nulla.

**Corpo della richiesta:**

```json
{
  "filename": "my-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` è `"auto"` (rilevato dalla struttura dell'archivio), `"hasura_v2"`, o `"ddn"`.

**Risposta:**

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

Non viene persistito nulla. L'anteprima non viene messa in cache lato server; `apply` prende lo YAML fornito, quindi ciò che viene applicato è esattamente ciò che è stato revisionato (ed eventualmente modificato).

#### `POST /admin/import/hasura/apply`

Carica una configurazione precedentemente anteprima nell'org attiva.

**Corpo della richiesta:**

```json
{"config_yaml": "<yaml string>"}
```

Un import è un seed esplicito e unico del model store dell'organizzazione agente, la stessa applicazione di `PUT /admin/config`: aggiunge e aggiorna tramite il model store ciò che la configurazione importata dichiara, con protezioni e versioni, e non rimuove nulla che non menzioni. Non esiste un campo `replace`. I cataloghi del motore delle sorgenti che dichiara, i pool dell'organizzazione e i suoi schemi vengono ricostruiti prima che arrivi la risposta.

**Risposta.** `{"summary": {...}, "text_proposals": [...]}`. `summary` contiene i conteggi di ciò che la configurazione importata dichiara. `text_proposals` è descritto in [Proposte di testo di un'applicazione](#text-proposals-of-an-apply); la pagina di importazione le elenca dopo un'applicazione.

---

### Interscambio Apache Ossie {: #apache-ossie-interchange }

#### `GET /admin/ossie`

Esporta il modello governato dell'org come documento YAML Apache Ossie (incubating).

Il documento viene costruito dallo stato attuale a ogni richiesta e mai messo in cache, quindi non può essere obsoleto. Le tabelle diventano oggetti `dataset`, le colonne oggetti `field` e le relazioni vengono mappate su oggetti `relationship` di Ossie.

Restituisce `text/yaml` con `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

#### `GET /admin/dbt/sources`

Scarica il catalogo governato come `sources.yml` dbt, così come viene servito a un ruolo.

**Parametro di query.** `role` è un ruolo che il chiamante detiene, o qualsiasi ruolo per il titolare di `access_config`.

Restituisce `text/yaml` con `Content-Disposition: attachment; filename=provisa.sources.yml`. Un ruolo sconosciuto è un `404` con il codice `dbt_sources.unknown_role`. Vedere [integrazioni](integrations.md#dbt-sources-file) per ciò che il file contiene.

#### `POST /admin/ossie/import`

Analizza un documento Ossie YAML o JSON e restituisce proposte di registrazione per tabelle e relazioni.

**Corpo della richiesta.** YAML o JSON Ossie grezzo. Il formato viene rilevato automaticamente.

**Risposta:**

```json
{
  "proposals": {
    "tables": [...],
    "relationships": [...]
  }
}
```

Non viene registrato nulla. Usare la schermata di revisione della UI admin per accettare o ridurre le proposte prima che scatti qualsiasi mutazione.

---

### Actions (funzioni e webhook) {: #actions-functions-and-webhooks }

Tutti gli endpoint sono sotto il prefisso `/admin/actions`.

Ogni invocazione, che arrivi da GraphQL, SQL, Cypher, Bolt, Arrow Flight, MCP `run_sql` o Provisa gRPC, passa da un unico esecutore governato. Questo applica l'assegnazione dei command (`visible_to`), il diritto `write` per una mutation e la governance, sempre allo stesso modo. Vedi [docs/integrations.md](integrations.md#invoking-commands-across-protocols) per la sintassi di chiamata di ogni protocollo.

#### `GET /admin/actions`

Restituisce tutte le funzioni DB e i webhook tracciati.

**Risposta:**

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

Ogni oggetto webhook porta un booleano `approved`. Un webhook viene approvato quando uno steward esegue la sua richiesta di creazione; i webhook dichiarati in config sono auto-approvati. Un webhook non approvato è registrato ma non esposto su alcuna superficie.

#### `POST /admin/actions/functions`

Registra una funzione tracciata (comando).

**Campi chiave:**

| Campo | Obbligatorio | Descrizione |
| --- | --- | --- |
| `name` | Sì | Nome comando univoco |
| `kind` | Sì | `"query"` → campo GraphQL Query; `"mutation"` → campo Mutation |
| `implKind` | No | Come viene eseguito il comando (vedi la tabella sotto; predefinito `source_procedure`) |
| `binding` | No | Dettagli di connessione specifici per `implKind` (oggetto JSON) |
| `returnSchema` | No | JSON Schema `{type:"array", items:{type:"object", properties:{...}}}` ; rende il comando set-returning su ogni superficie |
| `arguments` | No | Definizioni argomento `[{name, type}]`; l'ordine posizionale conta per i chiamanti SQL e Bolt |
| `visibleTo` | No | ID di ruolo a cui è assegnato il comando (vuoto: ogni ruolo). Una `mutation` richiede inoltre il diritto `write` |
| `domainId` | No | Dominio per il posizionamento GraphQL e il controllo accessi |

**Valori `implKind`:**

| `implKind` | Cosa viene eseguito | Campi `binding` |
| --- | --- | --- |
| `source_procedure` | Stored procedure su un'origine dati registrata (predefinito) | `sourceId`, `schemaName`, `functionName` |
| `script` | Script lato server (codice host) | `script` |
| `http` | Chiamata HTTP in uscita | `url`, `method` |
| `grpc` | Chiamata gRPC in uscita verso un server esterno | `target`, `method` |
| `python` | Callable Python ospitato da Provisa (codice host) | `callable` (ad es. `"demo.py_functions:random_dataset"`) |

`script` e `python` sono codice host. Finché l'impostazione di deployment `commands.allow_host_code` è disattivata, come lo è per impostazione predefinita, registrarne, aggiornarne o chiamarne uno viene rifiutato con HTTP 403 e il codice `functions.host_code_refused` (vedere [Codice host](commands.md#host-code)).

Il comando demo `random_grpc_set` (`implKind: grpc`) mostra nella pratica un comando set-returning con `returnSchema`; si trova in `config/provisa-install.yaml`.

#### `PUT /admin/actions/functions/{name}`

Aggiorna una funzione tracciata per nome.

#### `DELETE /admin/actions/functions/{name}`

Elimina una funzione tracciata per nome.

#### `POST /admin/actions/webhooks`

Registra un webhook tracciato. Registrare o aggiornare un webhook mette in coda una richiesta di approvazione per lo steward, e il webhook diventa attivo su tutte le superfici solo dopo che uno steward lo approva. I webhook dichiarati nella configurazione vengono approvati automaticamente. **Campi del corpo della richiesta:** `name`, `url`, `method`, `timeoutMs`, `returns`, `inlineReturnType`, `arguments`, `visibleTo`, `domainId`, `description`, `kind`.

#### `PUT /admin/actions/webhooks/{name}`

Aggiorna un webhook tracciato per nome. Qualsiasi modifica riporta l'approvazione a pending finché non viene riapprovato.

#### `DELETE /admin/actions/webhooks/{name}`

Elimina un webhook tracciato per nome.

#### `POST /admin/actions/test`

Testa un'action (funzione o webhook) per nome.

---

### Agenti {: #agents }

Gli [agenti](define-an-agent.md) hanno due insiemi di route. Il primo è per chiunque abbia diritto all'agente:

| Metodo | Percorso | Che cosa fa |
|---|---|---|
| `GET` | `/admin/agents` | Gli agenti che potete usare |
| `GET` | `/admin/agents/{name}` | Uno di essi |
| `GET` | `/admin/agents/{name}/contract` | Che cosa prende una chiamata e i risultati che restituisce |
| `GET` | `/admin/agents/{name}/page` | Il layout della pagina, e ogni impostazione con il vostro valore |
| `PUT` | `/admin/agents/{name}/settings` | Salvare le vostre impostazioni. Una omessa torna al suo valore predefinito |
| `POST` | `/admin/agents/{name}/widgets/{at}/rows` | Le righe del blocco in quel punto della pagina, per i valori di pagina che inviate |

Il secondo richiede `agent_rw` nel dominio dell'agente:

| Metodo | Percorso | Che cosa fa |
|---|---|---|
| `GET` | `/admin/agent-definitions` | Le definizioni complete nei vostri domini |
| `GET` | `/admin/agent-definitions/{name}` | Una definizione |
| `PUT` | `/admin/agent-definitions/{name}` | Creare o sostituire un agente |
| `DELETE` | `/admin/agent-definitions/{name}` | Eliminarlo. Rifiutato finché un altro agente lo usa |
| `POST` | `/admin/agent-definitions/{name}/page` | La pagina che una definizione disegnerebbe, senza salvarla |
| `POST` | `/admin/agent-definitions/{name}/pin` | Aggiungere alla pagina una risposta della conversazione |
| `POST` | `/admin/agent-definitions/{name}/plan` | I passi di una conversazione come piano fisso, da leggere e salvare |
| `GET` | `/admin/agent-widgets` | I blocchi che una pagina può contenere, con i loro parametri |
| `GET` | `/admin/agent-models` | I provider che un passo può nominare. Aggiungete `/{provider}` per i suoi modelli |

Per parlare con un agente su HTTP, vedere [il formato delle richieste e degli eventi](embedded-agents.md#the-request-and-event-format).

### Ruoli {: #roles }

Tutti gli endpoint sono sotto il prefisso `/admin/roles`.

| Metodo | Percorso | Descrizione |
| --- | --- | --- |
| `GET` | `/admin/roles/` | Elenca tutti i ruoli |
| `POST` | `/admin/roles/` | Crea un ruolo |
| `PUT` | `/admin/roles/{role_id}` | Aggiorna un ruolo |
| `DELETE` | `/admin/roles/{role_id}` | Elimina un ruolo |

---

### Utenti {: #users }

Tutti gli endpoint sono sotto il prefisso `/admin/users`.

| Metodo | Percorso | Descrizione |
| --- | --- | --- |
| `POST` | `/admin/users/` | Crea un utente locale |
| `GET` | `/admin/users/` | Elenca gli utenti locali |
| `GET` | `/admin/users/{user_id}` | Ottiene un utente |
| `PUT` | `/admin/users/{user_id}` | Aggiorna un utente |
| `PATCH` | `/admin/users/{user_id}/password` | Cambia la password |
| `DELETE` | `/admin/users/{user_id}` | Elimina un utente |
| `GET` | `/admin/users/{user_id}/assignments` | Elenca le assegnazioni di ruolo |
| `POST` | `/admin/users/{user_id}/assignments` | Aggiunge un'assegnazione di ruolo |
| `DELETE` | `/admin/users/{user_id}/assignments/{assignment_id}` | Rimuove un'assegnazione di ruolo |

Chiunque può cambiare la propria password. Negli altri casi, creare, modificare o eliminare un account richiede `user_management` in `prod`, qualunque ambiente serva la richiesta. Le assegnazioni di ruolo appartengono a un solo ambiente, quindi lo richiedono lì.

Su un deployment con più organizzazioni, un amministratore vede solo gli account dei membri della propria organizzazione. Qualsiasi altro account risponde `404`. Un account che appartiene anche a un'altra organizzazione, o che detiene un diritto di piattaforma che l'amministratore non ha, può essere modificato solo da quella persona o da un amministratore della piattaforma. Il tentativo risponde `403` con il codice `users.account_beyond_org`. L'amministratore può comunque rimuovere quella persona dalla propria organizzazione.

---

### Organizzazioni {: #organizations }

Tutti gli endpoint sono sotto `/admin/orgs`.

| Metodo | Percorso | Descrizione |
| --- | --- | --- |
| `GET` | `/admin/orgs/` | Elenca le org |
| `POST` | `/admin/orgs/` | Crea un'org |
| `PUT` | `/admin/orgs/{org_id}` | Aggiorna un'org |
| `DELETE` | `/admin/orgs/{org_id}` | Elimina un'org |
| `GET` | `/admin/orgs/{org_id}/members` | Elenca i membri |
| `POST` | `/admin/orgs/{org_id}/members` | Aggiunge un membro |
| `DELETE` | `/admin/orgs/{org_id}/members/{user_id}` | Rimuove un membro |

Appartenenza e inviti richiedono `user_management` nel `prod` dell'organizzazione. Dove un deployment ha più organizzazioni, l'amministratore di un'organizzazione può nominare solo persone che ne sono già membri, e chiunque altro risponde `403` con il codice `orgs.member_by_invitation`. Le nuove persone entrano per [invito](#invites). Un amministratore della piattaforma può aggiungere chiunque.

---

### Inviti {: #invites }

Tutti gli endpoint sono sotto `/admin/invites`.

| Metodo | Percorso | Descrizione |
| --- | --- | --- |
| `POST` | `/admin/invites/` | Crea un invito |
| `GET` | `/admin/invites/` | Elenca gli inviti in sospeso |
| `DELETE` | `/admin/invites/{token}` | Revoca un invito |

---

### GraphQL Admin {: #admin-graphql }

#### `POST /admin/graphql`

Endpoint GraphQL Strawberry per tutte le operazioni admin: CRUD di origini dati e tabelle, gestione delle relazioni, configurazione dei domini, regole RLS, controllo cache, convenzioni di denominazione, gestione dei task pianificati e compilazione delle query.

Per il riferimento completo dello schema (ogni campo Query, campo Mutation e tipo di input/output) vedere [Admin GraphQL API Reference](admin-graphql.md).

**Mutation chiave:**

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

Restituisce lo stato del setup al primo avvio. Sempre non autenticato.

#### `POST /setup/`

Completa il setup al primo avvio.

---

## Health Check

#### `GET /health` o `HEAD /health` {: #get-health-or-head-health }

Restituisce `{"status": "ok"}`. Sempre non autenticato.

---

## Risposte di errore {: #error-responses }

| Stato | Significato |
| --- | --- |
| 400 | Query non valida, errore di validazione o errore di parsing SQL |
| 401 | Token di autenticazione mancante o non valido |
| 403 | Capability insufficienti; violazione di governance |
| 404 | Ruolo, risorsa o file di configurazione non trovato |
| 422 | Header obbligatorio mancante (es. `X-Provisa-Role`) |
| 503 | Database o origine dati non connessa; dipendenza non disponibile |
| 504 | Richiesta scaduta per timeout |

Le violazioni di governance su `POST /data/sql` restituiscono HTTP 403 con un corpo strutturato:

```json
{
  "detail": {
    "violations": [
      {"code": "V000", "message": "Table 'orders' is not accessible for role 'analyst'"}
    ]
  }
}
```

Tutti gli altri errori usano: `{"detail": "<message>"}`.

---

## Endpoint Arrow Flight {: #arrow-flight-endpoint }

Porta `8815`. Trasporto columnar Arrow nativo su gRPC.

Query e discovery del catalogo sono entrambe disponibili sulla stessa connessione. L'intera pipeline di governance (RLS, mascheramento, campionamento) viene applicata a ogni query.

La scoperta del catalogo (`list_flights`, `get_flight_info`, `get_schema` e un ticket senza `query`) elenca ciò che è concesso al ruolo del chiamante. Con l'autenticazione attiva, le tre chiamate senza ticket prendono la credenziale dall'intestazione di chiamata `authorization: Bearer` e il ruolo da `x-provisa-role`, e vengono rifiutate senza credenziale; vedere [Integrazioni](integrations.md#arrow-flight-clients). Un ticket porta con sé la credenziale, in un campo `token`.

**Formato ticket** (JSON):

```json
{"query": "{ customers { name email } }", "role": "analyst", "variables": {}}
```

`variables` contiene le variabili di una query GraphQL, o i parametri di una query Cypher, indicati per nome senza il `$`. Per Cypher, vedere [Esportare grandi risultati Cypher con Arrow Flight](cypher-over-flight.md#a-raw-flight-ticket).

**Utilizzo (Python):**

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

La maggior parte delle risposte è trasmessa in streaming: Provisa invia ogni record batch man mano che lo legge. Alcune sono lette per intero prima dell'invio del primo batch, tra cui una risposta dalla cache delle risposte, il risultato di un comando, una `SELECT` SPARQL, una query GraphQL a cui risponde direttamente una sola sorgente e una lettura da una sorgente il cui driver non supporta lo streaming.

Quando il motore è Trino, i risultati delle sue query raggiungono Provisa attraverso il proxy Zaychik Flight SQL (`ZAYCHIK_HOST` e `ZAYCHIK_PORT`, 8480 per impostazione predefinita). Non c'è un'altra via. Se il proxy non è raggiungibile, Provisa riprova per un massimo di `PROVISA_RETRY_BUDGET_SECS` (30 secondi per impostazione predefinita), poi la richiesta fallisce con l'errore di connessione.

**Avvisi.** Ciò che una risposta dice di sé viaggia nel flusso come `app_metadata` di un batch senza righe: `{"provisa_warnings": [{"code", "params", "message"}]}`. Gli avvisi noti prima della lettura delle righe arrivano in un batch senza righe che le precede. Un avviso noto solo dopo la lettura delle righe arriva in un secondo batch senza righe, l'ultimo del flusso: `statement.rows_cut` dice che la risposta è stata troncata a un limite di righe e che altre righe corrispondono. Leggete `app_metadata` su ogni batch, l'ultimo compreso.

---

## Endpoint gRPC Protobuf {: #protobuf-grpc-endpoint }

Porta `50051` (sovrascrivibile con la variabile d'ambiente `GRPC_PORT` o la configurazione `server.grpc_port`).

Passare il ruolo nella chiave dei metadati gRPC `x-provisa-role`. Se assente, il server abortisce con `UNAUTHENTICATED`.

Scaricare il proto specifico per ruolo da `GET /data/proto/{role_id}`. Appaiono solo le tabelle e le colonne visibili a quel ruolo.

```proto
service ProvisaService {
  rpc QueryOrders (QueryOrdersRequest) returns (stream Orders);
  rpc InsertOrders (InsertOrdersRequest) returns (InsertOrdersResponse);
}
```

Ogni tabella alla radice dello schema del ruolo produce una RPC in streaming `Query{TypeName}`. Sono le tabelle elencate dal tipo `Query` GraphQL del ruolo. Una tabella che il ruolo raggiunge solo attraverso una relazione non ha una RPC propria, così come non ha un campo radice in GraphQL. Le RPC `Insert{TypeName}` esistono per simmetria dello schema ma terminano con `UNIMPLEMENTED`.

**Parametri.** Una tabella con parametri (una tabella registrata su un'API, o una tabella di query) ha un messaggio `{TypeName}Params`, un campo opzionale per parametro, chiamato senza il prefisso `_nf_`, e `Query{TypeName}Request` lo porta come `params`. Ogni valore impostato lì raggiunge la sorgente come il parametro, vincolato nell'istruzione; un nome che non è un parametro della tabella è rifiutato con `INVALID_ARGUMENT`, e una lettura senza un parametro obbligatorio è rifiutata indicandolo. Il proxy HTTP gRPC accetta gli stessi valori nell'oggetto `params` del corpo (HTTP 400, codice `data.invalid_parameter`, per un nome sconosciuto o un valore di tipo JSON errato).

**Condizioni, ordinamento e argomenti dei campi.** `Query{TypeName}Request` accetta `filter` per l'uguaglianza sulle colonne e `where` per un'intera condizione: un `google.protobuf.Struct` con la forma dell'argomento `where` di GraphQL, con i nomi dei campi del messaggio. `order_by` è un elenco di `{field, direction}`; `field` può essere un percorso puntato attraverso una relazione a uno. `field_args` è uno `Struct` che contiene gli argomenti dei campi letti, per percorso puntato, con `""` per la tabella stessa. Anche le richieste di aggregazione e di raggruppamento accettano `where` e `field_args`, e il proxy HTTP gRPC li accetta tutti nel suo corpo JSON.

Un metodo che non fa parte del servizio del ruolo del chiamante risponde `UNIMPLEMENTED`.

`grpc_reflection.v1alpha` è abilitato per la scoperta dei servizi senza un proto precompilato. La reflection descrive a ogni chiamante il servizio del ruolo con cui agisce: lo stesso `.proto` che quel ruolo scarica da `GET /data/proto/{role_id}`. Elenca per nome il servizio Provisa e il servizio di reflection, e descrive il file del servizio Provisa.

Una chiamata di reflection è identificata come qualsiasi altra chiamata gRPC. Con l'autenticazione attiva, il ruolo deriva dalla credenziale del chiamante. Con l'autenticazione disattivata, indicare il ruolo in `x-provisa-role`; in un'installazione che serve più di un'organizzazione, indicare anche l'organizzazione in `x-provisa-org`. Una chiamata senza questi metadati viene rifiutata con `UNAUTHENTICATED`. Con l'autenticazione disattivata, la reflection resta disabilitata finché `server.grpc_allow_unsecured_reflection` non è impostato.

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
grpcurl -plaintext -H 'x-provisa-role: analyst' \
  -d '{}' localhost:50051 provisa.v1.ProvisaService/QueryOrders
```

Il server gRPC si avvia quando il modello caricato all'avvio definisce un servizio gRPC. Ogni chiamata è poi servita dal modello che il suo worker detiene. Una tabella registrata o modificata mentre il server è in esecuzione viene servita e descritta [entro l'intervallo di propagazione](environments.md#changing-the-model-of-a-running-server).

#### RPC di aggregazione e group-by {: #aggregate-and-group-by-rpcs }

Quando una tabella ha `enable_aggregates` impostato, il proto generato include due RPC aggiuntivi accanto a `Query{TypeName}`:

- **`Query{TypeName}Aggregate`.** Restituisce scalari di aggregazione per la tabella (`count`; `sum`, `avg`, `stddev`, `variance` per colonna numerica; `min`, `max` per colonna comparabile)
- **`Query{TypeName}GroupBy`.** Restituisce una riga per chiave di gruppo con sotto-campi di aggregazione e, opzionalmente, scalari della tabella base e righe di dimensione unita in un campo `nodes`.

Entrambi passano dalla stessa pipeline di aggregazione del compilatore dei campi radice GraphQL `{field}_aggregate` e `{field}_group_by`, quindi non c'è un'implementazione separata degli aggregati.

**Campo `funcs`.** Il messaggio di richiesta accetta un campo `funcs` di tipo stringa ripetuta. I valori validi sono `count`, `sum`, `avg`, `stddev`, `variance`, `min` e `max`. Quando `funcs` viene omesso, viene richiesta ogni funzione che lo schema espone per quella tabella. Quando è impostato, appaiono solo le funzioni nominate. Se nessuna delle funzioni nominate si applica ai tipi di colonna della tabella, la query ripiega su `count`.

**Campi `include_nodes` e `include`.** Le richieste `Query{TypeName}GroupBy` possono impostare `include_nodes: true` per includere le colonne scalari della tabella base nel campo `nodes` di ogni riga. Il campo stringa ripetuta `include` nomina i campi relazione many-to-one le cui colonne scalari vengono anch'esse annidate dentro `nodes`. Questo corrisponde al comportamento `?includeNodes=` / `?include=` di JSON:API.

---

## Driver JDBC {: #jdbc-driver }

Il driver JDBC Provisa (`provisa-jdbc-<release>.jar`) espone il catalogo semantico agli strumenti BI (Tableau, PowerBI, DBeaver).

**URL di connessione:** `jdbc:provisa://host:port`

I domini mappano su schemi JDBC. Le tabelle usano i propri alias registrati. Le colonne usano alias ed espongono le descrizioni come `REMARKS`. I metodi standard di metadati (`getPrimaryKeys`, `getImportedKeys`, `getExportedKeys`) espongono le relazioni semantiche come metadati PK/FK.

**Supporto SQL.** `SELECT * FROM <alias> [WHERE col = 'value']`.

Il driver richiede il redirect Arrow IPC per impostazione predefinita. I risultati vengono trasmessi in streaming batch-by-batch via `ArrowStreamReader`, limitati a un record batch in memoria.

---

## Formato dell'argomento `orderBy` {: #orderby-argument-format }

L'argomento `order_by` usa oggetti `{column: direction}` con un enum di direzione a 6 valori:

```json
{
  "query": "{ orders(order_by: [{created_at: desc_nulls_last}]) { id created_at } }",
  "role": "admin"
}
```

Direzioni supportate: `asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`.

---

## Subscriptions

Le subscription SSE sono disponibili su `GET /data/subscribe/{table}`. La consegna delle notifiche usa un provider pluggable selezionato per tipo di origine: le origini PostgreSQL usano `LISTEN/NOTIFY`, le origini MongoDB usano Change Streams, e le origini Kafka usano consumer group. Il filtraggio RLS e la validazione dello schema si applicano indipendentemente dal provider. Sono supportate anche origini WebSocket e RSS tramite lo stesso endpoint.

---

## Glossario aziendale {: #business-glossary }

Il glossario aziendale mappa i nomi fisici dei campi, così come compaiono nei database di origine, su un vocabolario umano condiviso. Ogni colonna registrata nel modello riceve automaticamente un termine, quindi nessuno deve inserire nulla per riempire il glossario. I curatori aggiungono definizioni, relazioni ed esperti a ciò che il sistema ricava.

### Come vengono derivati i termini {: #how-terms-are-derived }

Quando Provisa registra o aggiorna le colonne di una tabella, `normalize_term` (`provisa/core/glossary.py`) viene eseguito su ogni nome di colonna e produce una frase canonica.

La normalizzazione applica cinque regole in sequenza:

1. Divide sui confini camelCase e sui caratteri separatori (`_`, `-`, `.`, `/`, spazio).
2. Converte il risultato in minuscolo.
3. Espande una tabella fissa di abbreviazioni (es. `cust` → `customer`, `amt` → `amount`, `dt` → `date`, `id` → `identifier`, `key` → `identifier`, `guid` → `identifier`).
4. Rimuove un **token proxy** finale (`identifier`, `code`, `index`, o `reference`). Una colonna nominata per la sua chiave o codice punta al concetto sottostante attraverso un valore surrogato, quindi il termine dovrebbe essere il concetto stesso. L'ultimo token rimanente non viene mai rimosso.
5. Qualifica una **frase troppo generica** con il concetto della tabella. Quando la frase normalizzata completa è una semplice parola attributo (`name`, `identifier`, `date`, `location`, `message`, `first name`, `last name`, e simili), il termine diventa `<table concept> <phrase>`: `employees.first_name` → `employee first name`, `orders.id` → `order identifier`. Un unico termine condiviso `name` tra tabelle non correlate fonderebbe significati distinti; la qualificazione collega invece ogni colonna al proprio concetto racchiudente. Il concetto della tabella è il nome di business della tabella, normalizzato con un sostantivo testa singolare (`order_lines` → `order line`).

Le pseudo-colonne di filtro nativo (prefisso `_nf_`, o qualsiasi colonna che porta `native_filter_type`) sono meccanismi di parametro di query e non derivano termini.

Poiché `id`, `key`, `pk`, e `sk` si espandono tutti in `identifier` prima del controllo proxy, tre nomi di colonna fisicamente diversi atterrano esattamente sullo stesso termine:

| Nome fisico | Dopo la normalizzazione |
| --- | --- |
| `cust_id` | `customer` |
| `customerId` | `customer` |
| `CUSTOMER_KEY` | `customer` |
| `txn_amt` | `transaction amount` |

I primi tre confluiscono in un solo termine. `transaction amount` conserva entrambi i token perché `amount` non è un sostituto. Una colonna `id` da sola, senza token prima, non si può accorciare, quindi viene normalizzata in `identifier` e il termine non resta vuoto.

Le colonne chiave non ricevono un termine normalizzato. Ogni colonna di una chiave primaria mette il suo riferimento sul termine Classe della sua tabella, e ogni colonna di una chiave esterna dichiarata mette il suo riferimento sulla Classe della tabella di destinazione, comunque si chiami. Una tabella con chiave senza Classe ne propone una in bozza, chiamata come il suo concetto. Vedere [Ontologia](ontology.md#classes-properties-and-concepts) per i ruoli e per come vengono collocate le chiavi.

### Ciclo di vita {: #lifecycle }

I termini sono **derivati dall'appartenenza al livello semantico**. Il repository delle tabelle è l'unico percorso di scrittura: riconcilia le colonne di una tabella a ogni salvataggio e sistema i termini che un'eliminazione lascia senza riferimenti.

**Quando si aggiunge una colonna.** Provisa cerca il suo termine per nome. Se il termine esiste, la colonna ottiene un riferimento a esso, e un termine deprecato per aver perso la sua ultima colonna viene riattivato. Se non esiste ancora alcun termine, ne viene creato uno in bozza.

**Quando una colonna scompare** (una modifica di schema o la rimozione di una tabella), il suo riferimento viene eliminato e il termine viene **sistemato**. Un termine non curato senza riferimenti rimasti viene rimosso con i suoi archi. Un termine curato (con una definizione, un arco, un esperto, un tag o un ritiro) viene deprecato e conservato, così come ogni termine la cui rimozione lascerebbe un Concetto senza percorso verso i dati.

Ogni termine ha uno stato: `draft`, `live`, `deprecated` o `retired`. L'elenco, il dettaglio e la vista meta lo riportano. Un curatore lo cambia solo con le azioni di stato descritte sotto; un `PATCH` che imposta uno stato viene rifiutato. Vedere [Ontologia](ontology.md#status) per il significato di ogni stato.

### Endpoint di curatela {: #curation-endpoints }

Tutti gli endpoint sono sotto `/admin/glossary` e richiedono un'organizzazione configurata. La lettura richiede il diritto `glossary_read`, e ogni modifica `glossary_rw`, entro i domini che il chiamante può raggiungere. Ogni modifica attiva una pubblicazione dei metadati.

| Metodo | Percorso | Descrizione |
| --- | --- | --- |
| `GET` | `/admin/glossary/terms` | Elenca i termini, ciascuno con il suo `status`, il suo `grounding`, `agent_visible` e il numero di `findings`. Parametri di query: `q` (ricerca nome/definizione), `include_deprecated` (predefinito `true`) |
| `GET` | `/admin/glossary/terms/{term_id}` | Ottiene il dettaglio del termine: definizione, stato, ancoraggio, riferimenti fisici, archi tipizzati, esperti, tag e, per un termine `grounded_pending`, le bozze la cui approvazione lo ancora (`pending_on`). `table_relationships` elenca le relazioni a cui partecipano le sue tabelle, ciascuna con il suo nome, i suoi due estremi e la tabella o la giunzione da cui proviene, per le tabelle che il chiamante può leggere |
| `POST` | `/admin/glossary/terms` | Crea un Concetto, un termine senza colonne né tabelle |
| `PATCH` | `/admin/glossary/terms/{term_id}` | Rinomina, imposta la definizione, imposta i domini di un Concetto, o attiva/disattiva l'esclusione dall'esportazione |
| `DELETE` | `/admin/glossary/terms/{term_id}` | Elimina un termine che non ha colonne |
| `POST` | `/admin/glossary/refs/move` | Sposta il riferimento di una colonna a un altro termine |
| `GET` | `/admin/glossary/terms/{term_id}/tables` | Elenca le tabelle in cui è ancorata una Classe |
| `POST` | `/admin/glossary/terms/{term_id}/tables` | Ancora una tabella al termine, che diventa la Classe della tabella |
| `DELETE` | `/admin/glossary/terms/{term_id}/tables/{table_id}` | Rimuove l'ancoraggio di una tabella; le sue chiavi tornano alla sua Classe proposta |
| `POST` | `/admin/glossary/terms/{term_id}/approve` | Approva un termine in bozza; ha bisogno di una definizione |
| `GET` | `/admin/glossary/approvable` | Le bozze definite e ancorate che potete approvare insieme |
| `POST` | `/admin/glossary/approve` | Approva insieme più bozze di questo tipo: `{"term_ids": [...]}`. Una che non è una tale bozza rifiuta l'intero lotto |
| `GET` | `/admin/glossary/terms/{term_id}/impact` | Che cosa cambierebbe `action` (`approve`, `retire` con `successor`, o `bind` con `table_id` e `column_name` facoltativo), senza cambiare nulla |
| `GET` | `/admin/glossary/stewardship` | I termini che l'IA può vedere, i termini `grounded_pending` ciascuno in attesa di un'approvazione, e i termini approvati che non raggiungono alcun dato |
| `POST` | `/admin/glossary/terms/{term_id}/deprecate` | Depreca un termine approvato |
| `POST` | `/admin/glossary/terms/{term_id}/retire` | Ritira un termine, spostando le sue colonne o tabelle su un successore |
| `POST` | `/admin/glossary/terms/{term_id}/restore` | Annulla un ritiro o la deprecazione di un curatore |
| `GET` | `/admin/glossary/terms/{term_id}/applied-history` | Le colonne e le tabelle di un termine ritirato al commit precedente il suo ritiro |
| `GET` | `/admin/glossary/findings` | Ogni termine con rilievi, e i suoi rilievi |
| `POST` | `/admin/glossary/terms/{term_id}/edges` | Aggiunge un arco di relazione tipizzato tra due termini |
| `DELETE` | `/admin/glossary/terms/{term_id}/edges` | Rimuove un arco (parametri di query: `to_term_id`, `rel_type`) |
| `POST` | `/admin/glossary/terms/{term_id}/experts` | Tagga un utente come esperto o autore per un termine |
| `DELETE` | `/admin/glossary/terms/{term_id}/experts/{user_id}` | Rimuove la designazione di esperto/autore di un utente |
| `GET` | `/admin/glossary/people` | I membri dell'org che un termine può nominare come esperto o autore: `user_id`, `email`, `display_name`. Richiede `glossary_rw`, non `user_management` |
| `POST` | `/admin/glossary/terms/{term_id}/definition/generate` | Genera una bozza di definizione per un termine usando il modello IA dell'org; restituisce solo testo, e nulla viene persistito finché non viene salvato |
| `POST` | `/admin/glossary/definitions/generate` | Genera e persiste le definizioni per ogni termine che non ne ha; non sovrascrive mai il testo redatto da un umano |
| `POST` | `/admin/glossary/relationships/generate` | Propone e persiste archi tipizzati sull'intero glossario usando il modello IA dell'org |

Il ruolo di un termine è derivato da ciò in cui è ancorato e non viene mai impostato. Un `PATCH` o una creazione che imposta `is_abstract` viene rifiutato (`glossary.abstract_is_derived`).

**Corpo di `POST /admin/glossary/terms`:**

```json
{"name": "revenue", "definition": "Recognized net revenue after returns and discounts."}
```

**Corpo di `POST /admin/glossary/terms/{term_id}/edges`:**

```json
{"to_term_id": 42, "rel_type": "KIND_OF"}
```

Valori `rel_type` validi: `KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`.

**Corpo di `POST /admin/glossary/terms/{term_id}/experts`:**

```json
{"user_id": "alice@example.com", "kind": "author"}
```

Valori `kind` validi: `expert`, `author`.

**Corpo di `POST /admin/glossary/refs/move`:**

```json
{"table_id": 7, "column_name": "cust_id", "to_term_id": 12}
```

Spostare un riferimento sistema il termine che lo perde. Usarlo per unire due termini che la normalizzazione ha tenuto separati, per esempio quando una sorgente usa un'abbreviazione non standard che la tabella di espansione non copre.

Uno spostamento verso una Classe viene rifiutato (`glossary.term_is_class`), e così lo spostamento di una colonna chiave, qualunque sia la destinazione (`glossary.key_column_derived`, che nomina la colonna, la sua tabella e la sua Classe).

Quando lo spostamento toglierebbe `pii` alla colonna, viene rifiutato con `409 tag.move_loses`, che elenca ogni colonna con i tag che perde (`loses`) e guadagna (`gains`). Inviare di nuovo lo spostamento con `confirm_tag_loss` che nomina ogni tag perso, o con `carry_tags: true` per mettere i tag persi sul termine verso cui va la colonna:

```json
{"table_id": 7, "column_name": "email", "to_term_id": 12, "confirm_tag_loss": ["pii"]}
```

Il ritiro e il salvataggio o l'eliminazione di una relazione che ricolloca i riferimenti delle chiavi accettano gli stessi due campi.

Eliminare un termine che ha ancora colonne restituisce `400 glossary.invalid`, con il nome delle tabelle. Ritirarlo, o spostarne le colonne, prima. Eliminare una Classe rimuove prima l'ancoraggio delle sue tabelle, così le loro chiavi tornano alle loro Classi proposte.

**Corpo di `POST /admin/glossary/terms/{term_id}/deprecate`:**

```json
{"reason": "Superseded by net revenue", "retire_on": "2026-12-31"}
```

`reason` è obbligatorio. `retire_on` è facoltativo e non può essere nel passato; in quella data lo scheduler dell'organizzazione ritira il termine. Solo un termine approvato può essere deprecato.

**Corpo di `POST /admin/glossary/terms/{term_id}/retire`:**

```json
{"reason": "Merged into customer", "successor": 12}
```

`successor` è obbligatorio quando il termine ha colonne o tabelle. Il successore di una Proprietà deve essere una Proprietà o un Concetto, quello di una Classe una Classe o un Concetto. Le colonne del termine, o le sue tabelle con le loro chiavi, passano al successore, che riceve un arco `REPLACES` verso il termine ritirato. La risposta elenca le modifiche ai tag di ogni colonna spostata. Ogni rifiuto è un `400` che nomina la regola: `glossary.reason_required`, `glossary.successor_required`, `glossary.successor_is_self`, `glossary.successor_retired` o `glossary.successor_role`.

**Risposta di `GET /admin/glossary/findings`:**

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

I tipi sono `unlinked_tables`, `class_and_attribute`, `tag_wrong_kind`, `retirement_blocked` e `no_data`. Un termine senza rilievi viene omesso, e una semplice bozza non è un rilievo. L'endpoint segnala e non cambia nulla.

**Campo `export_excluded` di `PATCH /admin/glossary/terms/{term_id}`:**

```json
{"export_excluded": true}
```

Impostare `export_excluded` a `true` trattiene il termine da tutti gli snapshot di esportazione dei metadati, qualunque siano i suoi riferimenti o il suo ruolo. Reimpostarlo a `false` ripristina il termine nello snapshot alla pubblicazione successiva. I dati di curatela (definizione, archi, esperti) non sono interessati.

### Curatela assistita da IA {: #ai-assisted-curation }

Il modello IA configurato dell'organizzazione può redigere definizioni e proporre archi di relazione sull'intero glossario in un'unica operazione. Entrambe le azioni in blocco richiedono il diritto `glossary_rw` e un'organizzazione configurata.

**`POST /admin/glossary/definitions/generate`**

Scorre ogni termine del glossario, salta quelli che hanno già una definizione e chiede al modello di IA dell'organizzazione di redigerne una per ciascuno degli altri. Ogni bozza viene salvata subito, senza passaggio dall'editor, a differenza dell'endpoint di bozza per singolo termine (`POST /admin/glossary/terms/{term_id}/definition/generate`). Una definizione scritta da una persona non viene mai sovrascritta, perché un termine che ne ha una viene saltato prima di qualsiasi chiamata al modello. Una sola notifica di pubblicazione copre l'intero lotto.

Risposta:

```json
{"generated": 12}
```

`generated` è il conteggio dei termini che hanno ricevuto una nuova definizione. È zero quando ogni termine ne ha già una.

**`POST /admin/glossary/relationships/generate`**

Invia l'elenco completo dei termini al modello IA dell'org con un prompt che specifica i dieci tipi di arco consentiti (`KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`) e chiede solo proposte con alta confidenza. Il modello risponde con un array JSON; ogni voce viene validata prima di qualsiasi scrittura. Nomi di termine sconosciuti, auto-archi e tipi di arco fuori dall'enum chiuso vengono scartati silenziosamente. Le proposte valide vengono upsertate in modo idempotente. Rieseguire l'azione non duplica gli archi. Una singola notifica di pubblicazione copre il batch. L'endpoint restituisce `{"added": 0}` immediatamente quando il glossario contiene meno di due termini non deprecati.

Risposta:

```json
{"added": 5}
```

`added` è il numero di archi scritti. Conta anche un arco che esisteva già: l'upsert riesce, ma i dati dell'arco non cambiano.

### Strumento MCP `search_terms` {: #mcp-search_terms-tool }

```
search_terms(query, role=None, limit=25)
```

Cerca nei nomi e nelle definizioni dei termini con una corrispondenza substring case-insensitive, fino a `limit` risultati, tra i termini approvati, che vi siano o meno dati collegati, e le bozze definite su un percorso verso i dati che contiene un termine approvato. Ogni risultato ha `name`, `definition`, `status` (`approved` o `draft`), `grounding` (`grounded`, `grounded_pending` o `not_grounded` quando nessun dato è collegato al termine, i cui riferimenti, `bindings` e `paths` sono allora vuoti), riferimenti fisici (con `source_id`, `schema_name`, `table_name`, `column_name`), `bindings`, `experts`, `domains` e `paths`. Ogni percorso va dal termine fino al primo termine che detiene un legame. Un passo è un termine nominato, `{term_id, name, status}`, o un termine non definito come `{hop}` anonimo, distinto per termine; l'estremo dei dati elenca anche i suoi `bindings`.

Usare `search_terms` prima di scrivere SQL per trovare ogni campo fisico che rappresenta un concetto per nome. Per esempio, cercare `"order date"` restituisce il termine e tutte le colonne `order_dt`, `orderDate`, `ORDER_DATE` in ogni tabella registrata.

### Strumenti statistici MCP {: #mcp-statistics-tools }

```
describe(sql, role=None)
correlate(sql, columns, method="pearson", role=None)
regress(sql, target, features, kind="linear", role=None)
compare(sql, value, group, role=None)
forecast(sql, time, value, horizon, seasonal_periods=None, role=None)
```

Ogni strumento prende un dataset definito da `sql` e lo esegue nella stessa pipeline governata di `run_sql`, con il ruolo del chiamante: si applicano le regole di riga, il mascheramento e l'oscuramento, l'SQL che la pipeline rifiuta fallisce come per `run_sql`, e un ruolo che il chiamante non detiene viene rifiutato. Ognuno restituisce risultati, mai le righe, con il metodo usato e l'`n` contato.

| Strumento | Restituisce |
| --- | --- |
| `describe` | Per colonna: `count`, `missing`, `distinct`; per un numero `mean`, `sd`, `min`, `max` e `quantiles` (p0, p5, p25, p50, p75, p95, p100); `top_values` (i cinque più frequenti) |
| `correlate` | La `matrix` di correlazione `pearson` o `spearman` delle `columns` numeriche, sulle righe complete in tutte, e quell'`n` |
| `regress` | `kind="linear"`: `coefficients` dei minimi quadrati (`estimate`, `se`, `p_value`), `r_squared`, `adj_r_squared`. `kind="logistic"`: un `target` a due valori, `coefficients` di massima verosimiglianza, `pseudo_r_squared`, `auc` e il `positive_value`. Una variabile di testo diventa un indicatore per valore tranne il primo |
| `compare` | `n`, `mean` e `sd` di ogni gruppo; per due gruppi il t-test di Welch (`t`, `df`, `p_value`) e la d di Cohen; per più gruppi l'ANOVA a una via (`f`, `df_between`, `df_within`, `p_value`) e l'eta quadrato |
| `forecast` | `horizon` punti dopo l'ultimo `time`, ognuno con `value`, `lower` e `upper` (intervallo di previsione al 95%), con lisciamento esponenziale (ETS) a errore additivo, trend additivo da 10 punti e stagionalità additiva quando è indicato `seasonal_periods` |

Il motore calcola ciò che può su ogni riga che il ruolo legge: i conteggi, i conteggi distinti, le medie, le deviazioni standard, i minimi e i massimi di `describe`, e l'`n`, la media e la varianza di ogni gruppo per `compare`. Un modello adattato e i quantili e valori più frequenti di `describe` leggono al massimo `mcp.stats_max_rows` righe (Admin → Settings → Limits; 100.000 per impostazione predefinita). Ogni risposta che legge righe indica `rows_read`, `row_cap` e `truncated`, e il limite di righe proprio di un ruolo è riportato in `warnings` come per `run_sql`.

Gli strumenti statistici restituiscono solo risultati, quindi le righe dietro un'analisi non entrano mai nel contesto del modello. È la minimizzazione dei dati per impostazione predefinita. È il controllo degli accessi a limitare ciò che l'IA può apprendere. Per tenere le identità fuori dalla sua portata, concedete al ruolo con cui agisce solo le colonne che non identificano nessuno; un ruolo che può leggere una colonna può aggregarla, e aggregati su gruppi piccoli possono comunque identificare persone. Vedere [Sicurezza](security.md#statistics-over-mcp).

### Export dei metadati {: #metadata-export }

Il grafo dei termini del glossario è incluso in ogni `MetadataSnapshot` costruito da `build_snapshot`.

L'export applica gli stessi filtri del resto dello snapshot:

- Si pubblicano solo i termini approvati, ciascuno con il suo ancoraggio (`grounded`, `grounded_pending` o `not_grounded`), valutato sulle colonne e tabelle che vengono pubblicate.
- Una colonna viene pubblicata quando supera sia il filtro **Data Product** (il flag `data_product` della tabella deve essere `true`) sia il filtro delle colonne **tecniche** (le colonne con tag `technical` vengono trattenute). Un termine i cui riferimenti sono tutti trattenuti in questo modo viene trattenuto con essi.
- Un Concetto approvato viene pubblicato con il suo ancoraggio, `not_grounded` quando non raggiunge alcun termine pubblicato.
- Un termine contrassegnato `export_excluded` viene trattenuto del tutto.
- Un termine approvato che un curatore ha poi deprecato viene pubblicato con il suo `status`, `status_reason` e `retire_on`, perché ogni catalogo lo associ al proprio indicatore di deprecazione.
- Un arco tra due termini viene pubblicato solo quando entrambi i termini endpoint vengono pubblicati.

Ogni adattatore del fornitore pubblica il grafo dei termini in modo nativo, in un contenitore di glossario di proprietà di Provisa che crea in modo idempotente. Un glossario di catalogo esistente non viene toccato:

| Provider | Contenitore | Termini | Relazioni | Deprecazione |
| --- | --- | --- | --- | --- |
| Apache Atlas | "Provisa Glossary" (API glossary) | termini del glossario, definizione su `longDescription` | KIND_OF → `isA`, SYNONYM_OF → `synonyms`, RELATED_TO/PART_OF → `seeAlso` | marcatore `[DEPRECATED]` in shortDescription |
| Atlan | Glossario Provisa per qualifiedName stabile | `longDescription` (mai la `userDescription` modificata dall'uomo) | stesso mapping Atlas | `certificateStatus = DEPRECATED` |
| DataHub | `urn:li:glossaryNode:provisa.<org>` | aspetto `glossaryTermInfo` per termine | KIND_OF → Inherits, PART_OF → Contains (invertito), RELATED_TO/SYNONYM_OF → termini correlati | aspetto di deprecazione; i rename seguono la successione URN |
| OpenMetadata | Glossario Provisa via `/v1/glossaries` | PUT per fqn, i rename fanno PATCH-rebind per UUID memorizzato | KIND_OF → gerarchia genitore nativa, SYNONYM_OF → `synonyms`, altri → `relatedTerms` | `entityStatus` |
| Collibra | Dominio di tipo Glossary "Provisa Glossary" | Asset Business Term via l'Import API | tipi di relazione Business Term nativi | stato dell'asset |

Conta il legame. Un nome uguale non significa nulla. L'id del fornitore di ogni termine pubblicato viene registrato in `catalog_bindings` sotto l'URN del termine (`provisa://<org>/terms/<name>`), e Provisa modifica o cancella una voce di glossario lato fornitore solo quando detiene quel legame, o quando la voce sta nel contenitore creato da Provisa. Una voce di glossario senza legame Provisa viene dal sistema esterno e non viene mai toccata. Gli aggiornamenti leggono e uniscono, così i campi aggiunti da uno steward ai termini di Provisa sopravvivono, e nulla viene cancellato quando un termine esce dallo snapshot. Ogni termine porta il suo ruolo (classe, proprietà o concetto) come proprietà del termine: `provisaRole` nelle proprietà personalizzate di DataHub, una proprietà personalizzata in OpenMetadata, gli attributi aggiuntivi del termine in Atlas, Purview e Atlan, e l'attributo `Provisa Role` in Collibra. In DataHub il nodo Provisa dell'organizzazione ha un nodo figlio per ruolo, chiamati Classes, Properties e Concepts. OpenMetadata non ha altro nodo di glossario che un termine, quindi ogni ruolo è un termine di gruppo che contiene i termini di primo livello di quel ruolo, e un termine con un genitore `KIND_OF` resta sotto quel genitore. Provisa assegna anche ogni termine ai dati che significa. Un termine di classe viene assegnato alle tabelle pubblicate che fonda, un termine di proprietà alle sue colonne pubblicate e un concetto a niente. Ogni assegnazione viene scritta come l'assegnazione automatica propria del catalogo e attribuita a Provisa: un'etichetta `Automated` in OpenMetadata, un'associazione di termine attribuita all'attore di Provisa in DataHub, un'assegnazione semantica la cui fonte è Provisa in Atlas e Atlan, e una relazione creata dall'utente di Provisa in Collibra. Provisa aggiunge e ritira solo quelle, quindi un'assegnazione fatta da uno steward non viene mai rimossa né duplicata. Un'assegnazione non viene ritirata perché una richiesta è fallita. Su Collibra le assegnazioni passano dall'API delle relazioni e non dalla Import API, perché l'importazione sostituirebbe le relazioni dello stesso tipo di uno steward. Su Collibra in particolare, la Import API sostituisce ciò che riceve, e la sicurezza si basa sul contenimento. Il payload nomina solo asset dentro il dominio di glossario Provisa e relazioni solo tra termini Provisa, quindi i glossari degli steward e le loro relazioni restano fuori portata.

---

## Prodotti Dati {: #data-products }

Un prodotto dati raggruppa tabelle pubblicate insieme per il consumo, di proprietà di esattamente un dominio. I campi seguono il vocabolario ODPS (Open Data Product Standard) laddove Provisa possiede già la fonte di verità. La UI admin espone i Data Products sotto **Admin → Data Products**.

### Capability {: #capabilities }

| Capability | Concede |
| --- | --- |
| `data_product_read` | Accesso in lettura al campo di query `data_products` e alla pagina admin Data Products. Assegnata di default a `org_admin`, `analyst`, `developer`, e `modeler`. |
| `data_product_rw` | Mutation di creazione ed eliminazione. Abilita i controlli New / Edit / Delete nella UI. |

### GraphQL Admin {: #admin-graphql_1 }

Tutte le operazioni sui data product passano attraverso `POST /admin/graphql`.

**Query:**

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

Richiede `data_product_read`.

**Crea o aggiorna:**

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

`create_data_product` fa upsert: chiamarla con un `id` esistente aggiorna il record. Richiede `data_product_rw`.

**Elimina:**

```graphql
mutation {
  delete_data_product(id: "customer_360") {
    success
    message
  }
}
```

Eliminare un prodotto cancella `product_id` da ogni tabella membro, rimuovendone l'appartenenza. Richiede `data_product_rw`.

### Schema dei campi {: #field-schema }

| Campo | Tipo | Obbligatorio | Note |
| --- | --- | --- | --- |
| `id` | `String` | Sì | Identificatore stabile leggibile dalla macchina, es. `customer_360` |
| `domain_id` | `String` | Sì | Dominio proprietario. Le tabelle membro devono condividere questo `domain_id`; le discordanze vengono rifiutate al salvataggio |
| `name` | `String` | Sì | Nome visualizzato |
| `owner_role` | `String` | No | Ruolo responsabile di questo prodotto; distinto dallo steward di dominio |
| `team_role` | `String` | No | Ruolo i cui titolari mantengono questo prodotto giorno per giorno; si risolve in individui |
| `purpose` | `String` | No | Cosa pubblica questo prodotto e perché |
| `limitations` | `String` | No | Vincoli, avvertenze o esclusioni noti |
| `usage` | `String` | No | Come consumare questo prodotto |
| `version` | `String` | No | es. `1.2.0` |
| `status` | `String` | No | es. `proposed`, `active`, `deprecated`, `retired` |
| `sla` | `String` | No | Impegni a livello di servizio come prosa, perché un prodotto abbraccia più tabelle e uno SLA strutturato non può nominare senza ambiguità quale membro descrive |
| `support` | `String` | No | Indicazioni di supporto in testo libero |
| `custom_properties` | `JSON` | No | Metadati chiave-valore arbitrari non coperti dai campi standard |

Nel modello esistono altri due campi, non esposti in `DataProductType` / `DataProductInput`. Sono specifici dello Snowflake Horizon Catalog:

| Campo | Note |
| --- | --- |
| `support_contact` | Email o URL; richiesto dai manifest di organization listing di Horizon Catalog |
| `publish` | `true` per pubblicare immediatamente i listing Horizon; i nuovi listing sono DRAFT per impostazione predefinita |

### Appartenenza delle tabelle {: #table-membership }

Una tabella entra in un data product quando il suo campo `product_id` viene impostato nel modulo di modifica della tabella. Il selettore offre solo prodotti il cui `domain_id` corrisponde al dominio della tabella, quindi a una tabella del dominio `marketing` non viene mai offerto un prodotto del dominio `sales`.

Anche i comandi nello stesso dominio possono essere assegnati come membri.

### Filtro di export dei metadati {: #metadata-export-filter }

`build_snapshot` applica `data_products_only=True` per ogni pubblicazione su catalogo. Le tabelle senza un `product_id` vengono trattenute dallo snapshot, insieme ai loro archi di relazione, archi di lineage e tag di governance. Le origini dati e i domini vengono sempre pubblicati. I termini del glossario vengono pubblicati solo quando almeno uno dei loro riferimenti fisici appartiene a una tabella esportata (membro di un prodotto).

Un prodotto senza membri esportati non ottiene una voce nello snapshot, perché un elenco senza membri darebbe al catalogo un'immagine falsa del prodotto.

### Supporto data product per catalogo target {: #data-product-support-by-catalog-target }

`MetadataSnapshot.data_products` raggiunge ogni adapter, ma solo gli adapter la cui piattaforma ha un concetto nativo di data product lo pubblicano come entità a sé; gli altri pubblicano le tabelle membro (già filtrate sopra) senza un raggruppamento di prodotto.

| Target | Rappresentazione del data product |
| --- | --- |
| Snowflake Horizon | Ogni prodotto diventa una `SHARE` sugli indirizzi fisici delle sue tabelle membro, avvolta in una `CREATE ORGANIZATION LISTING` interna, un Data Product nativo di Horizon Catalog. `publish=true` rende il listing live immediatamente; altrimenti atterra come DRAFT. |
| BigQuery Dataplex | Ogni prodotto diventa un listing di Analytics Hub via `/v1/dataProducts`. |
| OpenMetadata | Ogni prodotto diventa un'entità `DataProduct` nativa (`/api/v1/dataProducts`), con proprietà derivata dal dominio. |
| DataHub | Ogni prodotto diventa un'entità `dataProduct` nativa (`urn:li:dataProduct:...`) con propri aspetti `dataProductProperties`/proprietà. |
| Collibra | Ogni prodotto diventa un asset di un community type `Data Product`, correlato alle sue tabelle membro tramite una relazione `Data Product groups Table`. |
| Atlan | Pubblicato come ipotesi di typedef personalizzato `DataProduct`. Atlan non ha un nome di tipo stabile documentato per questo concetto, quindi il mapping è best-effort. |
| Apache Atlas | Pubblicato come typedef personalizzato `provisa_data_product` con una relazione `provisa_data_product_members`, perché Atlas non ha un tipo di entità data product nativo. |
| OpenLineage | Nessuna entità propria; le tabelle membro portano un facet personalizzato `provisa_data_product` che nomina il prodotto proprietario. |
