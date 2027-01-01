# API Admin {: #admin-api }

L'API Admin è un endpoint GraphQL Strawberry esposto su `POST /admin/graphql`. Richiede un ruolo superuser o admin ed è separata dall'endpoint GraphQL dei dati.

## Autenticazione {: #authentication }

Passare le proprie credenziali nell'header `Authorization` usando il provider di autenticazione standard di Provisa:

```yaml
Authorization: Bearer <token>
```

L'accesso admin è governato dalla capability `admin` assegnata a un ruolo.

### Token di accesso personali {: #personal-access-tokens }

Un token di accesso personale è accettato ovunque lo sia un token bearer, questo endpoint compreso. Emettete e revocate i vostri, perché un token è la credenziale del suo titolare. Per questo sta nel vostro profilo nella UI di amministrazione, accanto all'uscita da un'organizzazione e all'eliminazione dell'account. Un amministratore non emette mai un token per conto di un altro.

| Route | Effetto |
| ------- | -------- |
| `POST /auth/tokens` | Conia un token per chi chiama. Corpo: `name`, `scopes` (i ruoli con cui il token può agire, almeno uno), opzionalmente `expires_in_days` (1–366). La risposta è l'unico punto in cui il segreto compare |
| `GET /auth/tokens` | I token attivi di chi chiama in questa organizzazione: prefisso visualizzato, nome, marche temporali del ciclo di vita e l'hash che identifica un token per la revoca. Mai una credenziale funzionante |
| `DELETE /auth/tokens/{token_hash}` | Revoca uno dei token di chi chiama. 404 quando non è suo oppure è già stato revocato |

Gli `scopes` di un token sono nomi di ruolo. Ognuno deve essere un ruolo che detenete quando emettete il token; uno scope che non detenete viene rifiutato e registrato come evento di sicurezza, e un token senza scope non viene emesso. Il token agisce solo come uno scope che detenete ancora, su ogni protocollo: non raggiunge mai un altro dei vostri ruoli, e uno scope il cui ruolo perdete smette di funzionare. La revoca avviene anche implicitamente. Rimuovere l'appartenenza di un utente a un'organizzazione revoca i suoi token per quell'organizzazione. Vedere [Modello di sicurezza](security.md#personal-access-tokens) per la credenziale in sé.

## Capability {: #capabilities }

### Gestione della configurazione {: #config-management }

Scaricare la configurazione attualmente in esecuzione:

```http
GET /admin/config
```

Restituisce il `config.yaml` completo come file YAML. Caricare una nuova configurazione:

```http
PUT /admin/config
```

Provisa valida lo YAML, ricarica i cataloghi e rigenera gli schemi. La modifica raggiunge ogni worker di un server in esecuzione [entro l'intervallo di propagazione](environments.md#changing-the-model-of-a-running-server). In produzione, [distribuite la modifica e riavviate](environments.md#changing-a-production-model).

### Impostazioni di runtime {: #runtime-settings }

Leggere e scrivere le impostazioni di piattaforma a runtime senza modificare il file di configurazione:

```http
GET  /admin/settings
PUT  /admin/settings
```

La superficie delle impostazioni copre il redirect dei risultati voluminosi, il campionamento e il limite di righe predefiniti, il TTL della cache delle risposte, la convenzione di denominazione, il tracciamento automatico delle FK per le relazioni, il DSN dello store di materializzazione, la memoria del motore di federazione (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`) e l'intera superficie di tuning della pipeline di tracing OpenTelemetry. Sono esposti anche i limiti di traversata del GraphQL remoto e le impostazioni del warm tier e della cache di lettura.

La scheda **Server dei connettori** indica, per ogni connettore con un server incluso (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), una cartella contenente un bundle server compilato per questo host (`connectors.<connector>.bundle_dir`, variabile d'ambiente `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Vuota, il server del connettore viene scaricato dalla release fissata di `simpleishard-llc/calcite`. Impostata, la cartella viene usata così com'è: il suo launcher deve trovarsi a `bin/pgwire-<connector>`, e una cartella senza di esso impedisce l'avvio del server del connettore con un errore che nomina l'impostazione; la release non viene mai scaricata al suo posto. L'impostazione viene letta ogni volta che il server di un connettore viene avviato.

**Decimali in JSON.** `responses.exact_decimals`, nella scheda **Responses** di Admin → Settings, dice come viene scritto un decimale in una risposta JSON. Viene fornito disattivato.

| `responses.exact_decimals` | `numeric(10,2)` che contiene 12.5 | Che cosa fa un client |
| --- | --- | --- |
| disattivato | `12.50` | Lo legge come numero. Un client che legge i numeri come double, come fa JavaScript, lo arrotonda oltre circa 15 cifre. |
| attivato | `"12.50"` | Legge le cifre esatte, e converte la stringa dove gli serve un numero. |

Le cifre sono le stesse in entrambi i casi: quelle che scrive PostgreSQL, con gli zeri della scala della colonna e senza esponente. `NaN` e gli infiniti sono stringhe in entrambi. La forma si applica a GraphQL, `/data/sql`, Cypher su HTTP, REST, JSON:API e agli stream di eventi, al primo livello e dentro oggetti ed elenchi annidati. Lo schema GraphQL e i documenti OpenAPI dichiarano un decimale come `Float` o `number` quando l'impostazione è disattivata, e come `String` o `string` quando è attivata, quindi i client generati da essi vanno rigenerati dopo un cambiamento.

Questi mantengono la propria forma:

- OData e RDF scrivono la forma indicata dai loro standard.
- gRPC, Bolt, Arrow Flight e pgwire non rispondono in JSON e restano invariati.
- Il JSON costruito dal vostro SQL (`to_json`, `json_build_object`, `json_agg`) è quello di PostgreSQL.
- Il risultato di uno strumento MCP scrive un decimale come il double più vicino mentre l'impostazione è disattivata.
- Un nodo o una relazione che una query Cypher restituisce per intero (`RETURN n`) scrive le sue proprietà come numeri in entrambi i casi. `RETURN n.amount` segue l'impostazione.

Un cambiamento si applica alla richiesta successiva, e nessuna risposta messa in cache con un valore viene data con l'altro. Admin → Settings vi chiede di confermarlo. Dove nessuno effettua l'accesso (`auth.provider: none`), impostatelo nel file di configurazione o con `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

La postura di sicurezza, `security.mode` (`standard` | `high`), si applica al riavvio:

```http
GET  /admin/security
PUT  /admin/security
```

Le assegnazioni dei modelli di IA, il registro dei modelli di embedding e vettoriali e il limite di frequenza NL hanno effetto dalla richiesta successiva, senza riavvio:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Indirizzo dell'hub Hugging Face.** `embedding.hub_endpoint` nomina l'hub Hugging Face da cui viene scaricato un modello di embedding locale. Il suo valore predefinito è `https://huggingface.co`. Dietro un firewall, impostatelo su un mirror all'interno della vostra rete. Si trova nella scheda Network and TLS di Admin → Settings, e potete impostarlo anche con la variabile d'ambiente `HF_ENDPOINT` o sotto `embedding.hub_endpoint` nel file di configurazione:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

Un valore salvato in Admin → Settings prevale su `HF_ENDPOINT`, che prevale sul file di configurazione. L'impostazione viene letta a ogni download di un modello, quindi una modifica si applica al successivo senza riavvio. Un modello già scaricato e caricato non viene scaricato di nuovo mentre il server gira.

**Un modello la cui libreria manca blocca l'avvio.** Ogni installazione porta sentence-transformers, la libreria su cui gira un modello di embedding `huggingface`. Senza di essa, un file di configurazione che registra un modello `huggingface` in `vector_models` blocca l'avvio, e l'errore nomina il modello:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Installate l'extra che nomina, aggiungendo `--extra-index-url https://download.pytorch.org/whl/cpu` su Linux, oppure rimuovete il modello da `vector_models`. Il controllo gira indipendentemente dal fatto che il modello sia abilitato.

La scheda di crittografia della UI Admin deriva il proprio elenco di provider in tempo reale dal registro di crittografia; i provider non disponibili compaiono ma non sono selezionabili.

`GET`/`HEAD /health` e `GET /setup/status` non richiedono mai l'autenticazione. Saltano il requisito `Authorization: Bearer` anche quando è configurato un provider di autenticazione.

### Motore di federazione {: #federation-engine }

Leggere o cambiare il motore usato dal deployment:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` restituisce la chiave del motore attivo e i campi di configurazione di cui ha bisogno. `PUT` accetta un corpo con `engine` (la chiave) e gli eventuali campi specifici del motore; la scelta viene persistita nella configurazione di piattaforma e si lega al riavvio successivo del servizio.

### Editor delle relazioni {: #relationship-editor }

Elencare le relazioni:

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

Creare una relazione. Un id già esistente viene rifiutato; una relazione si modifica con `updateRelationship`, che accetta lo stesso input:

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

Dichiarare una relazione basata su una tabella di giunzione:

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

Una tabella associativa si dichiara come arco; Provisa non ne scopre mai una. `viaTable` nomina una tabella registrata. Le sue due colonne chiave portano l'arco, e ogni altra colonna diventa un attributo della relazione, filtrabile come qualsiasi campo. `viaTypeColumn` / `viaTypeValue` dividono una tabella ponte in più tipi di arco. Per esempio, le righe di `pet_companions` con `companion_type` pari a `bonded pair`, `littermate` o `shares enclosure` danno tre relazioni distinte sulla stessa coppia di tabelle.

`viaLabelSource` indica da dove viene il nome esposto, e Cypher riceve ogni forma in maiuscolo con trattini bassi. `column` usa `viaTypeValue` (`BONDED_PAIR`), `table` usa il nome della tabella ponte (`PET_COMPANIONS`) e `fixed` usa l'`alias` dichiarato. Una tabella ponte dichiarata così è un arco. Provisa la toglie dalle etichette dei nodi, quindi non compare mai come pillola di nodo nella UI del grafo.

Mettete in relazione due tabelle con un code resolver. Una `@query` di codice decide quali righe corrispondono (vedere i [code resolver](code-sources.md#code-resolvers)). Provisa conserva una vista materializzata delle corrispondenze, una relazione di giunzione attraverso di essa (l'arco di Cypher), e due relazioni semplici verso e da essa (i livelli di GraphQL), salvate, modificate e ritirate come una sola:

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

`updateCodeResolver` accetta lo stesso input e modifica l'insieme. `retireCodeResolver(id: "store_regions")` ritira la vista e le sue tre relazioni. `codeResolvers` elenca gli insiemi in servizio. Ogni relazione di un insieme porta il suo id in `codeResolver`, e `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` e `setTableDraft` rifiutano un oggetto di un insieme, nominandolo.

### Scoperta delle relazioni {: #relationship-discovery }

La finestra di scoperta nella pagina Relationships trova candidati di join strutturali dai nomi delle colonne delle vostre tabelle e dalle dichiarazioni di chiave esterna, poi li ordina per forza delle evidenze. Eseguitela su un dominio, su una tabella o sull'intero patrimonio.

Un'esecuzione passa in rassegna ogni coppia di colonne che trova all'interno dei domini selezionati. Ogni coppia riceve una risposta e un punteggio. Le uniche coppie lasciate fuori sono quelle già registrate come relazione e quelle che un'esecuzione precedente ha contrassegnato come da non raccomandare di nuovo. Nessun'altra regola scarta una coppia dai risultati.

Ogni riga mostra quattro numeri. Key match è la sovrapposizione dei valori di chiave: la quota dei valori distinti di una colonna trovata nell'altra. Questa misura gira come una query governata per coppia attraverso la pipeline di accesso di Provisa. Si applicano le regole di riga, le maschere e l'oscuramento del vostro ruolo. Viene rinunciato solo al controllo che un join segua una relazione approvata per queste query candidate, perché la coppia candidata non ha ancora una relazione. Una coppia le cui tabelle il vostro ruolo non può leggere resta senza punteggio e ne dice il motivo; non ferma il resto dell'esecuzione.

Confidence è la valutazione propria del modello, vuota dove il modello non ha nominato la coppia. Jev è il nuovo punteggio di Jev, vuoto dove non è configurata alcuna chiave Jev. Score è la media geometrica dei numeri che una coppia ha, così un no netto del modello o di Jev abbassa un key match forte. Score da solo ordina l'elenco e decide quali righe partono spuntate per l'accettazione. Due tipi di riga non partono mai spuntati: una con punteggio dato dal solo key match, e una probabile coincidenza, dove entrambe le colonne sono gli id interi delle proprie tabelle (`id` o `<table>_id`), ogni valore letto è distinto, e il modello non ha nominato la coppia. Due tabelle i cui id partono entrambi da 1 si sovrappongono così senza che tra loro esista alcuna relazione.

Il risultato è un elenco standard. Per impostazione predefinita mostra le coppie con Score del 10% o superiore, e ogni colonna ha un proprio filtro, dal punteggio e dalla cardinalità ai nomi delle colonne corrispondenti. Cambiate la soglia di Score o qualsiasi altro filtro per affinare la vista. Ogni riga mostra ciò che le evidenze hanno trovato; uno steward accetta una candidata per registrarla come relazione, o la rifiuta per tenerla fuori dalle esecuzioni future.

**Ambito.** La scoperta lavora entro i domini attualmente selezionati nel filtro dei domini. Ciò che controlla e ciò che propone sono limitati a quei domini.

**API.** Avviare un'esecuzione:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Accettare una candidata:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Introspezione dello schema {: #schema-introspection }

Sfogliare le tabelle pubblicate su tutte le origini:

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

### Verifica delle dipendenze di colonna {: #column-dependency-check }

Prima di salvare una modifica a una tabella che rinomina l'alias SQL di una colonna o elimina una
colonna, chiedere che cos'altro vi fa riferimento:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Rinominare un alias rompe ogni artefatto scritto contro il nome esposto: viste, MV, espressioni di metriche, predicati RLS e contratti DQ. Eliminare una colonna rompe anche quelli, più gli artefatti che salvano il `column_name` fisico, cioè relazioni, associazioni del glossario e assegnazioni di tag. `breaksOn` dice quale. La pagina Tabelle esegue questo controllo al salvataggio e mostra il risultato in una finestra di avviso. [Derivazione](lineage.md) spiega cosa copre la query e cosa no.

### Gestione delle viste {: #view-management }

Registrare una vista materializzata:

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

Avviare un aggiornamento manuale:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Registrazione delle origini a grafo {: #graph-source-registration }

Registrate un'origine Neo4j o SPARQL e le sue tabelle con l'API GraphQL di amministrazione, come fanno i moduli Sources e Register Table. Ogni tabella porta la query che produce le sue righe.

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

`use_https` è la casella HTTPS del modulo. Se omesso, le richieste e le credenziali che portano passano su http semplice. Un'origine dichiarata nella configurazione lo accetta sotto `federation_hints`, oppure un indirizzo `https://` come `base_url`, ma non entrambi.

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

**SPARQL:** le stesse chiamate con `type: "sparql"`, l'URL dell'endpoint come `host`, e una query `SELECT` come `queryTemplate` della tabella. La sua anteprima è `sparqlPreview(sourceId, query)`.

Un `updateSource` che cambia l'indirizzo o le credenziali sposta ogni tabella già registrata sull'origine. Nessuna viene registrata di nuovo.

Una volta registrate, le tabelle compaiono nello schema GraphQL e sono interrogabili come quelle di qualsiasi altra origine.

### Importazione Hasura / DDN {: #hasura-ddn-import }

Converte un progetto Hasura v2 o Hasura DDN esistente in configurazione Provisa attraverso la UI Admin (Admin → Migrazioni) o l'API, senza che nulla venga applicato prima dell'approvazione.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**L'anteprima** converte l'archivio caricato e restituisce il `config_yaml` proposto, un elenco di avvisi e un riepilogo di ciò che è stato trovato (conteggi di origini, domini, tabelle, colonne, ruoli, relazioni e regole RLS). Nulla viene scritto nel database del tenant. Corpo della richiesta:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` è `"auto"` (rilevato dalla struttura dell'archivio), `"hasura_v2"` oppure `"ddn"`.

**L'applicazione** carica lo YAML che avete rivisto, e modificato se lo avete voluto, nell'org che agisce. Usa lo stesso percorso di ricarica a caldo di `PUT /admin/config`. Body della richiesta: `{"config_yaml": "<yaml string>"}`.

L'anteprima non mette mai in cache lato server lo YAML convertito; l'applicazione prende lo YAML fornito, quindi ciò che viene applicato è esattamente ciò che è stato revisionato.

### Interscambio con Apache Ossie {: #apache-ossie-interchange }

Provisa interopera con Apache Ossie (incubating) come confine di importazione ed esportazione.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**Export** (`GET /admin/ossie`) costruisce il documento YAML di Ossie dal modello governato attivo a ogni richiesta. Nulla viene messo in cache, quindi il documento non è mai obsoleto. La risposta è `text/yaml` con un'intestazione `Content-Disposition: attachment`. Il documento è un modello con `version`, `name`, `datasets`, `relationships` e `metrics` alla radice. Le tabelle diventano oggetti `dataset`, le colonne oggetti `field`, e le relazioni corrispondono a oggetti `relationship` di Ossie. Un modello senza tabelle viene rifiutato con un `422`.

**Import** (`POST /admin/ossie/import`) accetta un documento Ossie in YAML o JSON e rileva il formato da solo. Analizza il documento e restituisce come oggetto JSON le registrazioni proposte di tabelle, relazioni e metriche. Non viene registrato nulla. Legge solo la forma piatta del documento, e un documento che avvolge il suo modello in `semantic_model` viene rifiutato. Nella UI di amministrazione, la schermata di revisione vi permette di accettare o ridurre le proposte prima che cambi qualcosa.

### Object storage

Un amministratore dell'organizzazione legge l'impronta di storage dell'organizzazione:

```http
GET  /admin/org-storage
```

`GET` riporta quanta parte della quota di storage di piattaforma l'organizzazione sta usando.

Un amministratore di piattaforma assegna lo store proprio di un'organizzazione:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` registra il DSN di storage dell'organizzazione stessa (cifrato a riposo). `GET` non lo restituisce mai. Una volta impostato, le materializzazioni dell'organizzazione atterrano nel suo bucket e non vengono più conteggiate sulla quota di piattaforma. Inviare `storage_url: null` lo azzera e riporta l'organizzazione sullo store di piattaforma.

### Crittografia dell'organizzazione {: #org-encryption }

Impostare o ruotare la chiave di crittografia a riposo dell'organizzazione:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` restituisce impronta, id e provenienza della chiave, mai materiale della chiave. `PUT` imposta o ruota la chiave. Fornite `key_b64` (32 byte grezzi, codificati in base64) per portare la vostra chiave, oppure omettetelo e Provisa ne genera una. Non esiste l'eliminazione, perché ritirare l'ultima chiave renderebbe illeggibile ogni payload che ha avvolto.

## GraphiQL

L'API Admin include GraphiQL su `GET /admin/graphql` nel browser. Serve a consultare l'intero schema admin e a provare le chiamate.

## Dashboard di amministrazione {: #admin-dashboard }

La prima pagina sotto Admin vi dice se c'è qualcosa da correggere e come viene usato il sistema. Il selettore in alto imposta il periodo sulle ultime 24 ore, 7 giorni o 30 giorni.

**Needs attention** compare solo quando c'è qualcosa su cui intervenire. Avvisa che lo store di audit non sta accettando record, che alcuni record mancano o attendono ancora di essere inseriti, o che il deployment ha un solo amministratore della piattaforma. Ogni avviso ha un pulsante che apre la pagina dove risolverlo.

**System health** ha un riquadro per il motore di federazione, il database dei metadati, la cache, il ciclo che aggiorna le viste materializzate e i protocolli. Se un protocollo si è fermato, il suo riquadro lo nomina. Un riquadro rimanda ai suoi dettagli, e la tabella completa è sotto.

**Model** conta origini, domini, tabelle, viste, relazioni, ruoli e regole di sicurezza a livello di riga.

**Use** confronta il periodo con quello precedente:

| Scheda | Che cosa mostra |
| --- | --- |
| Query | Quante istruzioni sono state eseguite, con una barra per ogni ora |
| Tasso di hit della cache | La quota di letture memorizzabili in cache a cui ha risposto la cache, e la query che più spesso non vi ha trovato risposta |
| Tempo di query al 95º percentile | Il tempo entro cui è terminato il 95% delle istruzioni, e l'origine più lenta |

Queste cifre vengono dal log di audit delle query. Finché quel log è disattivato non c'è nulla da contare, e le schede lo dicono. Leggerle richiede il diritto `observability`, e i programmi possono ottenerle da `GET /admin/dashboard/usage?period=7d`.

## Viste di gestione del dominio ops {: #ops-domain-management-views }

Ogni installazione crea otto viste SQL nel dominio integrato `ops`. Espongono il log di audit delle query come tabelle governate. Le interrogate via SQL (pgwire), GraphQL e Cypher, con le stesse regole di accesso al dominio, RLS e mascheramento di qualsiasi tabella di business.

`org_admin` è designato steward del dominio ops al momento della semina, così il dominio non compare mai come lacuna di governance in `stale_metadata`.

| Vista | A che cosa risponde |
| --- | --- |
| `usage_ranking` | Conteggio delle query e utenti distinti per tabella registrata; le tabelle a zero accessi emergono come candidate alla deprecazione |
| `deprecated_usage` | Ogni accesso a una tabella o colonna che porta il tag `deprecated`, il che mostra i consumatori attivi che bloccano una rimozione sicura |
| `pii_access` | Ogni accesso a una tabella o colonna che porta il tag `pii`: chi l'ha interrogata, sotto quale ruolo, su quale superficie |
| `policy_denials` | Tutti i tentativi di accesso che la governance ha respinto (HTTP 401/403) |
| `surface_mix` | Conteggio giornaliero delle query e utenti distinti per superficie di protocollo (SQL, GraphQL, Cypher, gRPC, ecc.) |
| `query_health` | Conteggio giornaliero degli errori e latenza media/massima per superficie |
| `stale_metadata` | Tabelle e colonne prive di descrizione; domini privi di steward |
| `join_hotspots` | Coppie di tabelle interrogate insieme più spesso, come candidate alla materializzazione o alla cache |

La granularità si ferma alla tabella. Il log di audit registra `table_ids`, non le singole colonne lette da una query. Il testo delle query è cifrato ed escluso da tutte queste viste; solo il percorso autorizzato di decifratura dell'amministrazione può leggerlo.

Un ruolo ha bisogno dell'accesso al dominio `ops` perché queste viste siano visibili. Si concede allo stesso modo dell'accesso a qualsiasi altro dominio.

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

Poiché le viste sono tabelle governate, potete scrivere le stesse query in GraphQL o Cypher.

## Visualizzatore dei report {: #reports-viewer }

Il visualizzatore dei report si trova su `/admin/reports`. I ruoli privi della capability `observability` non possono raggiungerlo.

Il pannello di sinistra elenca ogni tabella registrata nel dominio `ops`, ordinata per alias. Le otto viste di gestione seminate vi compaiono automaticamente. Un clic su un report qualsiasi lo carica nel visualizzatore dei dati governati a destra.

**Aggiungere un report personalizzato.** Il pulsante "Add report" apre una finestra in cui indicate un nome, una descrizione facoltativa e un'istruzione SELECT. Il salvataggio registra la vista come tabella derivata governata nel dominio `ops`. È catalogata, con controllo degli accessi e interrogabile da ogni superficie, accanto alle viste predefinite.

**Eliminare.** L'icona del cestino compare solo per i report personalizzati. Le viste di gestione seminate non possono essere eliminate da questa interfaccia.

### A che cosa servono i tag {: #what-tags-are-for }

Un tag è un'etichetta con nome che applicate a un oggetto del modello: un'origine, un dominio, una tabella, una colonna, una relazione, un comando, una colonna di output di un comando, un data product, un termine di glossario, una regola di riga, un ruolo, una metrica o un agente, oppure un documento della libreria o una delle sue sezioni. Registra quale obbligo l'oggetto porta, chi ne è responsabile e in quale stato si trova. Ogni assegnazione può contenere un motivo, una sezione di policy citata, una scadenza e un parametro.

**Flussi di lavoro ad hoc.** Un tag di flusso di lavoro è un insieme ordinato di passi, ciascuno con un assegnatario. Assegnare il tag a un oggetto mette l'oggetto al primo passo. L'assegnatario lo completa e l'oggetto passa al successivo. I passi registrano chi ha agito, quando e una nota, quindi la cronologia è la traccia di audit del flusso di lavoro. Esempio: un flusso di lavoro `pending-steward-review` con due passi, `open` poi `reviewed`. Applicatelo a ogni tabella priva di un proprietario di dominio. Il report dei tag mostra ogni tabella al suo passo attuale e segnala quelle in ritardo.

**Tracciabilità delle policy.** La definizione di un tag può citare la sezione del documento della libreria che giustifica l'esistenza del tag, e ogni assegnazione può citare perché quel tag appartiene a un oggetto particolare. Quando il testo della sezione citata cambia dopo la citazione, la citazione viene segnalata per revisione. Esempio: un tag di governance `customer-data` la cui definizione cita la sezione 2.1 della vostra policy di classificazione dei dati. Assegnatelo a `customers.email`. Quando la sezione 2.1 viene rivista, `meta.tag_citations` contrassegna quella citazione come `drifted`, e `meta.policy_coverage` elenca ogni colonna e tabella che rientra in quella clausola di policy.

**Stato di sviluppo.** I tag sono dati interrogabili. Un tag di ciclo di vita `needs-docs` su una colonna il cui termine di glossario manca compare in `tags_report` accanto a ogni altra assegnazione di tag. Interrogatelo in SQL, chiedetelo a Polly, o raggiungetelo da una tabella nell'explorer Cypher.

**Trovare tabelle per tag.** Nelle pagine Tables e Views, digitate `tag:NAME` nella casella del filtro per elencare le tabelle che portano un tag: `tag:fact`, `tag:entity_links`, `tag:pii`. Trova i tag che Provisa ricava e quelli che le persone assegnano, sulla tabella o su una qualsiasi delle sue colonne. Mettete `-` davanti per escludere quelle tabelle, e `or` tra due elementi per accettare l'uno o l'altro. Il menu dei tag accanto alla casella scrive questo testo per voi. Scegliete un tag per aggiungerlo e sceglietelo di nuovo per toglierlo. **Not generated** aggiunge `-tag:entity_links -tag:library`, che esclude le viste generate da Provisa.

### Report dei tag {: #tags-report }

Usate `tags_report` per monitorare l'avanzamento dei flussi di lavoro, seguire lo stato di sviluppo e trovare gli oggetti a cui mancano tag richiesti o le cui citazioni sono andate alla deriva.

`tags_report` ha una riga per ogni tag su ogni oggetto. Ha anche una riga per ogni tag richiesto mancante da un oggetto di un tipo a cui il tag si applica. Polly e i client MCP leggono le stesse righe dalla meta tabella `meta.tag_instances`. Il report copre i tag che qualcuno ha assegnato, i tag che una colonna eredita dal suo termine di glossario, i tag che Provisa ricava dallo stato registrato di un oggetto, e le sezioni della libreria che ciascuno cita. Attestazioni, gate e le persone dietro ogni tag non vi compaiono, e mostra solo lo stato presente.

Ogni riga porta il tipo, l'id, il dominio e il proprietario dell'oggetto. Il suo nome viene dalla tabella dei nomi dell'ultima build del modello, ed è vuoto per i tipi che quella tabella non nomina, come i ruoli. La riga porta anche la definizione del tag, se il tag è richiesto, e se le sue assegnazioni devono citare una sezione della libreria. Una riga assegnata aggiunge il parametro, il motivo, la scadenza, lo scopo, la data di revisione, e chi l'ha assegnato e quando.

La colonna `via` dice come il tag è arrivato sull'oggetto. `assigned` significa che qualcuno lo ha messo lì. `inherited` significa che lo porta il termine di glossario della colonna. `derived` significa che Provisa lo calcola dallo stato registrato dell'oggetto, come fa per `fact`. `missing` contrassegna un tag richiesto che manca all'oggetto.

Provisa calcola le colonne delle citazioni e lo stato a ogni lettura del report e non ne conserva nessuna. `citations_broken` conta le sezioni citate che non esistono più. `citations_drifted` conta le sezioni il cui testo è cambiato dopo che sono state citate. `citation_missing` è vero quando il tag richiede una citazione e l'assegnazione non ne ha. `expired` è vero una volta passata la data di scadenza. Una riga con una qualsiasi di queste, una riga `missing`, o la cui definizione di tag cita una sezione cambiata, ha lo stato `needs attention`, e `status_reason` ne elenca i motivi. Ogni altra riga è `clean`.

Vedete una riga esattamente quando l'amministrazione dei tag vi mostrerebbe quell'assegnazione. Un tag su una tabella, colonna, relazione, comando, data product o regola di riga richiede ogni dominio che l'oggetto tocca. Un tag su un dominio richiede quel dominio. Un tag su un'origine richiede uno dei domini consentiti dell'origine, se ne nomina. Un tag su un termine di glossario o su un documento della libreria viene letto come viene letto il termine o il documento. Un tag su una regola di riga richiede anche il diritto `access_config`. Un tag su un ruolo richiede `user_management`, a meno che il ruolo sia il vostro. Un tag su una metrica richiede che l'elenco dei ruoli della metrica nomini il vostro ruolo.

Raggruppate per `base_tag_id` per vedere la qualità di ogni tag, o per `domain_id` o `object_key` per vedere che cosa richiede attenzione lì.

### Lettori di un documento della libreria {: #readers-of-a-library-document }

I lettori di un documento sono i domini in cui viene letto. I ruoli che leggono uno di quei domini leggono il documento e lo usano. Whole organization sta da sola nell'elenco.

Nella pagina di dettaglio del documento, il selettore Readers offre solo i domini in cui detenete il diritto di registrare tabelle. Cambiate l'insieme lì e salvate, e la modifica si applica subito.

Vi serve un dominio fuori da quell'insieme? Scegliete **Request a change of readers** e indicate l'insieme completo che il documento dovrebbe avere. La richiesta va agli amministratori dell'organizzazione e compare nella pagina Requests. Quando un amministratore la approva, il nuovo insieme si applica allo stesso documento, che conserva il suo id.

### Tag, sezioni della libreria e oggetti {: #tags-library-sections-and-objects }

Interrogate queste quattro viste per tracciare quali sezioni di policy governano quali oggetti, e per trovare quali citazioni richiedono attenzione dopo la revisione di un documento.

Quattro meta tabelle collegano la libreria di riferimento al modello. Le interrogate tramite SQL, GraphQL o Cypher come qualsiasi altra meta tabella, e Polly e i client MCP le leggono allo stesso modo.

`meta.library_documents` ha una riga per ogni documento della libreria: il suo titolo, la sorgente, lo stato e i domini in cui viene letto.

`meta.tag_citations` ha una riga per ogni citazione di un documento o di una sezione della libreria. `citer` è `definition` quando la definizione di un tag cita il punto, e `assignment` quando l'assegnazione del tag a un oggetto lo cita. La riga di un'assegnazione nomina l'oggetto come fa `tag_instances`. `state` è `current`, `drifted` quando il testo della sezione è cambiato dopo che è stata citata, o `broken` quando la sezione o il documento non esistono più. `needs_review` è vero per qualsiasi stato diverso da `current`.

`meta.section_tags` ha una riga per ogni tag su un documento o su una sua sezione. `section_heading` e `section_page` sono vuoti quando il tag è sull'intero documento. La riga porta il motivo, la scadenza, lo scopo e la data di revisione dell'assegnazione.

`meta.policy_coverage` ha una riga per ogni percorso da un documento o una sezione a un oggetto. La colonna `link` dice come corre il percorso:

| `link` | Il percorso |
|---|---|
| `shared tag` | La sezione porta un tag che porta anche l'oggetto. |
| `tag cites it` | La definizione di un tag che l'oggetto porta cita la sezione. |
| `assignment cites it` | L'assegnazione del tag dell'oggetto cita la sezione. |

Ogni riga di copertura nomina l'oggetto per tipo, chiave, id, nome, dominio e tabella, come fa `tag_instances`, con `via` che dice come il tag è arrivato sull'oggetto. Il percorso di una citazione porta anche lo stato della citazione in `citation_state`.

Vedete un documento, e qualsiasi riga che lo riguardi, solo dove leggete quel documento. Una riga che nomina un oggetto richiede anche che leggiate il tag su quell'oggetto, con la regola che usa il report dei tag. Una citazione della definizione di un tag richiede il solo documento.

Per trovare le colonne rilevanti per il documento 12:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

Per trovare i tag la cui definizione cita una sezione cambiata:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

In GraphQL e Cypher, un documento raggiunge le sue righe di copertura, i tag di sezione e le citazioni, e ognuno di essi raggiunge di nuovo il documento. Una riga di copertura e una citazione raggiungono anche la propria riga `tag_instances`, il proprio tag, e la tabella e la colonna registrate che l'oggetto è o a cui appartiene. Così potete passare da un documento alla sua copertura e poi a ogni colonna. Una sezione con tag raggiunge gli oggetti coperti da essa. Una tabella, una colonna e un'istanza di tag raggiungono i percorsi che le coprono.

Lo stesso percorso in SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Anteprima delle tabelle {: #table-preview }

Espandere una riga qualsiasi nella pagina Tables. La sezione **Identity** mostra un link per ogni superficie di query su cui la tabella è esposta, con le icone che vedete nella sezione Access di un data product e nel pannello di dettaglio della relazione. Ogni link apre l'editor Explore di quella superficie con una query pronta da eseguire sulla tabella, a un limite di righe, usando i nomi che il ruolo vede. Una superficie su cui la tabella non è esposta non mostra alcun link.

Il pulsante **Preview** apre una finestra modale larga il 90% con i dati governati in tempo reale della tabella.

Le tabelle basate su API con parametri di percorso obbligatori bloccano l'anteprima finché quei valori non vengono forniti. Un modulo inline raccoglie ogni parametro obbligatorio prima che parta la prima query; gli eventuali parametri di query facoltativi compaiono nello stesso modulo.

## Visualizzatore dei dati governati {: #governed-data-viewer }

Lo stesso componente alimenta la finestra di anteprima e il visualizzatore dei report. Il comportamento è identico nei due contesti.

**Paginazione lato server.** Ogni pagina è una `SELECT *` governata a sé con `LIMIT 101 OFFSET n`. Per pagina compaiono 100 righe; la centounesima segnala se ne esistono altre. L'intero dataset non viene mai caricato nel browser.

**Filtri e ordinamenti spinti in basso.** Ogni intestazione di colonna ha un campo filtro. Un termine di filtro diventa un predicato `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, e un clic di ordinamento produce una clausola `ORDER BY`. Entrambi vengono eseguiti nel database. Un filtro su una tabella da un miliardo di righe scandisce la sorgente, e la sua portata non si limita mai alla pagina da 100 righe che avete davanti.

**Raggruppamento a più livelli.** L'icona Layers in una qualsiasi intestazione di colonna include quella colonna nel raggruppamento. Le colonne di raggruppamento aprono l'`ORDER BY`, così i membri di un gruppo atterrano nella stessa pagina della loro intestazione anche a cavallo delle pagine. Le colonne di chiave primaria vengono aggiunte in coda come discriminante stabile. Le righe di intestazione di gruppo sono comprimibili; comprimerle nasconde i membri senza emettere una nuova query.

**Scelte persistenti.** Le impostazioni di filtro, ordinamento e raggruppamento vengono persistite in `localStorage` sotto `provisa.grid.table:<domain>.<table>` e ripristinate alla visita successiva.

**Esportazione.** Scaricare la pagina corrente come CSV, oppure copiarla negli appunti come testo separato da tabulazioni. L'esportazione copre solo la pagina visibile.
