# Comandi {: #commands }

Un comando è una funzione registrata e governata che porta il calcolo esterno sotto la governance, l'audit e la derivazione di Provisa. Il motore di federazione gestisce SQL in modo nativo. Un comando copre il calcolo che SQL non può esprimere, come un microservizio di arricchimento, un modello Python, uno script shell o una stored procedure nativa del database. Lo registrate una volta, e ogni superficie client (GraphQL, SQL via pgwire, REST, Arrow Flight, gRPC, Bolt/Cypher) può invocarlo con una governance identica.

I comandi sono uno dei modi di scrivere la logica di business in Provisa. Vedi [La logica di business in Provisa](business-logic.md).

Un comando è un **RPC governato**. I suoi input e output sono dichiarati, tipizzati, validati, tracciati e collegati alla derivazione. Un passo ETL improvvisato, una chiamata curl non governata o un sottoprocesso non hanno nulla di tutto ciò.

Ogni comando restituisce un dataset, cioè un elenco di righe tipizzate. Le righe di una mutazione descrivono ciò che è cambiato. Un comando dichiarato senza colonne di output restituisce un dataset vuoto.

## Tipi di implementazione {: #implementation-kinds }

Questi sono i valori `impl_kind` che registrate più spesso:

| `impl_kind` | Trasporto |
| --- | --- |
| `source_procedure` | Stored procedure nativa su un'origine registrata |
| `source_operation` | Un'operazione di scrittura di un'origine OpenAPI, GraphQL remota o gRPC, passata così com'è (vedi [Operazione di scrittura di un'origine remota](#a-remote-sources-write-operation)) |
| `source_query` | Il linguaggio di query proprio dell'origine: una pipeline di aggregazione MongoDB, o SQL nativo su un'origine relazionale (vedi [SQL nativo su un'origine relazionale](#native-sql-on-a-relational-source)) |
| `script` | Subprocess locale alimentato con JSON su stdin, legge JSON da stdout |
| `http` | Endpoint HTTP/S; corpo richiesta JSON, risposta JSON |
| `grpc` | gRPC unary; bridge JSON senza proto |
| `python` | Callable Python in-process (`module:attr`) |

`script` e `python` sono codice host. Vengono eseguiti sull'host stesso del server, e un deployment li consente solo quando il suo operatore attiva il codice host (vedere [Codice host](#host-code)).

L'indirizzamento (il `name` del catalogo e `function_name`) è disaccoppiato dal `binding` (trasporto
e posizione). Sostituendo il binding, la governance, la derivazione e i contratti verso il chiamante
del comando rimangono invariati.

## Tipi di argomento {: #argument-kinds }

Ogni argomento dichiara un `arg_kind`:

| `arg_kind` | Comportamento |
| --- | --- |
| `column_value` | Scalare; passato direttamente nel payload della richiesta |
| `table_ref` | Lazy; Provisa passa il nome della tabella; il servizio recupera i dati |
| `result_set` | Eager; Provisa legge la relazione e invia le sue righe |

I comandi `http` e `grpc` **devono** dichiarare almeno un argomento `table_ref` o `result_set`.

Un argomento di relazione dato come tabella la indica con il suo nome logico, lo `schema.table` con cui un'istruzione SQL la legge (ad esempio `pet_store.pets`). Una tabella `result_set` viene letta attraverso la pipeline governata come il ruolo chiamante, quindi si applicano i filtri di riga, le maschere e la visibilità delle colonne di quel ruolo, e vengono lette solo le colonne dichiarate dell'argomento. Un riferimento fisico `source.schema.table`, o qualsiasi nome con cui SQL non serve alcuna tabella, viene rifiutato con HTTP 400 indicando la forma attesa. Un `result_set` può anche essere dato come query, eseguita allo stesso modo, o come array JSON di righe.

Il `@command` o il `@query` di una sorgente di codice legge da sé un `table_ref`. Il riferimento che riceve contiene il nome della tabella, le sue colonne dichiarate, `connection` (una connessione PostgreSQL: `host`, `port`, `user`, `password`, `database`, `sslmode`) e `sql`, l'istruzione che legge quelle colonne. La password è un token emesso per questa sola chiamata e legato al ruolo chiamante, quindi la tabella viene letta attraverso la pipeline governata come quel ruolo e una colonna che il ruolo non può vedere non è disponibile. La connessione va al listener dei token emessi, `server.minted_pgwire_port`, che non accetta nient'altro; è l'unica porta di Provisa che la sandbox di una sorgente di codice può raggiungere, e a un host remoto, come un cluster Spark, viene dato l'indirizzo `server.hostname`. Una sorgente Go dichiara questi campi sulla propria struct `TableRef`.
Un comando esterno che riceve solo argomenti scalari verrebbe invocato una volta per riga, il che
vanifica il batching. Il dispatcher rifiuta questa configurazione al momento della chiamata (422).

Un argomento può dichiarare un `default`. Una chiamata su qualsiasi superficie può omettere quell'argomento, che assume il valore predefinito; un argomento senza default è obbligatorio, e una chiamata che lo omette viene rifiutata indicandolo per nome. Il default viene verificato rispetto al tipo dell'argomento quando il comando viene salvato.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

Un comando che restituisce un set (dichiarato tramite `output_columns` e `return_schema`) è una
funzione table-valued. Si usa in una clausola `FROM` o in un `JOIN`.

## Chiamare i comandi {: #calling-commands }

Gli esempi che seguono usano `label_pets` e `random_python_set`, due comandi `python` della demo. `random_python_set` accetta argomenti primitivi e restituisce righe fabbricate. `label_pets` accetta un argomento `result_set` (una relazione di animali) più argomenti scalari facoltativi, e restituisce colonne derivate.

### 1. Solo argomenti primitivi {: #1-primitive-arguments-only }

Passate un letterale SQL dove un comando si aspetta uno scalare. Provisa lo legge come PostgreSQL legge un letterale di tipo sconosciuto: con la funzione di input del parametro dichiarato. `random_python_set('10')` legge `'10'` come intero, la conversione che esegue `SELECT '10'::integer`. Il letterale `'5.5'` passato a un parametro `double` diventa il float `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

Un letterale che non può essere convertito solleva l'errore con il codice di PostgreSQL:

| SQLSTATE | Significato | Esempio |
| --- | --- | --- |
| `22P02` | Sintassi di input non valida per il tipo | `random_python_set('abc')` → non è un intero |
| `22003` | Valore fuori intervallo per il tipo | `random_python_set('99999999999')` → troppo grande per `integer` |
| `22008` | Valore di campo data/ora fuori intervallo | un comando di data chiamato con `'2026-13-01'` |

I valori che non sono letterali, come una stringa Cypher o un `TRUE` SQL, vengono verificati così come sono rispetto al tipo dichiarato.

### 2. Un argomento dataset {: #2-one-dataset-argument }

Un argomento `result_set` accetta tre forme, tutte leggono solo le colonne dichiarate dell'argomento e applicano la sicurezza a livello di riga e le maschere di colonna del ruolo chiamante.

Provisa legge la relazione per intero, fino al limite rigido di righe del chiamante. Per i ruoli con un limite `max_rows` si applica quel limite; per i ruoli che non ne hanno uno si applica il limite predefinito del server. Una relazione che supera il limite viene rifiutata prima dell'esecuzione del comando.

**Nome logico servito.** Il nome deve essere `schema.table`, il nome con cui SQL la legge nel modello servito. I nomi fisici a tre parti (`source.schema.table`) vengono rifiutati.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**Testo di una query.** Funziona qualsiasi espressione `SELECT`, `WITH` o `VALUES`. La query viene eseguita attraverso la stessa pipeline governata, come il ruolo chiamante. Se alla chiamata non è legato alcun ruolo, passare una query fallisce con `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**Righe JSON.** Passate un array JSON di oggetti riga quando i dati sono già in memoria o arrivano da una fonte esterna.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

Le stesse tre forme funzionano su GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight e MCP. Passate il valore come stringa sotto il nome dell'argomento.

Un argomento `table_ref` funziona in modo diverso: accetta solo un nome `schema.table`. Provisa passa quel nome (più un token emesso e i dettagli di connessione) al callable, che recupera i dati da sé. Passare una stringa di query o un array JSON a un argomento `table_ref` fallisce con `functions.table_ref_not_a_table`.

### Comporre una query come argomento dataset {: #composing-a-query-as-a-dataset-argument }

Una chiamata a un comando funziona anche come valore in forma di query di un argomento `result_set`. La query interna viene eseguita per prima; le sue righe vengono passate come `result_set` materializzato al comando esterno.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

Ogni comando passa dal proprio controllo del contratto di I/O. Il risultato della query interna diventa un dict `{"kind": "result_set", "columns": [...], "rows": [...]}` che il comando esterno riceve come argomento `input`.

### 3. Più argomenti dataset {: #3-multiple-dataset-arguments }

Quando un comando dichiara più di un argomento `result_set`, ciascuno arriva nel payload Python sotto il proprio nome. La funzione li legge in modo indipendente e può unirli come le serve.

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

Registrato con due argomenti `result_set`:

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

Chiamatelo con due riferimenti a tabella, uno per argomento:

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

In GraphQL e REST, passate ogni argomento per nome:

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. Un dataset più argomenti primitivi {: #4-a-dataset-plus-primitive-arguments }

Potete mescolare liberamente argomenti `result_set` e `column_value`. Provisa prepara ogni argomento di tipo relazione materializzando o referenziando la tabella indicata, poi passa gli scalari invariati.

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

La chiamata SQL passa la tabella come primo argomento e gli scalari come letterali tipizzati dopo di essa:

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

Omettete gli argomenti che hanno un default e assumono i valori dichiarati:

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. L'argomento di sessione {: #5-the-session-argument }

I comandi Python ricevono un secondo argomento accanto al payload: un oggetto di sessione che porta il contesto dell'invocazione. Usatelo per etichettare le righe di output con l'id di traccia, diramare in base al ruolo chiamante o scrivere informazioni di audit che si ricollegano alla traccia dell'invocazione.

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

L'oggetto di sessione ha quattro campi:

| Campo | Tipo | Descrizione |
| --- | --- | --- |
| `correlation_id` | `str` | L'id di traccia dell'invocazione. Le righe di audit si ricollegano a esso. |
| `identity` | `str` | `"definer"` o `"invoker"`: l'identità con cui viene eseguita la chiamata. |
| `role_id` | `str \| None` | L'id del ruolo chiamante. |
| `token` | `str` | Un token di breve durata per la sessione pgwire emessa. |

La sessione è di sola lettura. Dall'interno del comando non potete cambiarne il ruolo o il token.

## Il contratto del dataset {: #the-dataset-contract }

Ogni argomento `table_ref` o `result_set` può dichiarare un **contratto di colonne di input**: un
elenco ordinato, tipizzato IR, di colonne in `FunctionArgument.columns`. Il comando stesso dichiara
un **contratto di colonne di output** in `Function.output_columns`.

Entrambi i contratti vengono validati fail-loud a ogni invocazione:

- **Input (solo result_set):** dopo la materializzazione, Provisa valida le righe contro le
  colonne dichiarate. Campi extra, campi mancanti e tipi errati sollevano tutti HTTP 422.

- **Output:** le righe restituite dal comando vengono validate contro `output_columns` prima di
  raggiungere il chiamante.
- **Proiezione ristretta:** quando è dichiarato un contratto di input, la lettura di una tabella
  proietta **solo quelle colonne** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`)
  anziché `SELECT *`.

### Il vocabolario di tipi IR {: #the-ir-type-vocabulary }

I tipi di colonna dei contratti usano i nomi di tipo IR canonici:

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

Gli alias più comuni si risolvono automaticamente (`varchar` → `text`, `int4` → `integer`, `jsonb` →
`json`, ecc.).

`return_schema` è la **proiezione GraphQL** di `output_columns`. La fonte di verità è `output_columns`, quindi dichiaratelo per la validazione e la derivazione, e aggiungete `return_schema` per generare i tipi GraphQL.

## Creare un comando {: #authoring-a-command }

### File di config {: #config-file }

Questo esempio è un comando `python`, quindi viene caricato solo dove il codice host è consentito (vedere
[Codice host](#host-code)).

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

La variante gRPC (`enrich_grpc_set`) segue lo stesso schema ma indica `impl_kind: grpc` e un
`binding` con le chiavi `target` e `method` anziché `callable`:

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

### Che cosa dice un comando di sé stesso {: #command-hints }

Un chiamante spesso vuole sapere com'è un comando prima di chiamarlo, soprattutto quando è un modello di IA. Potete dichiarare quattro cose, ciascuna `true` o `false`:

| Indicazione | Significato quando è vera |
|---|---|
| `deterministic` | Lo stesso input dà la stessa risposta |
| `idempotent` | Chiamarlo due volte non fa più di quanto faccia chiamarlo una volta |
| `reversible` | Ciò che modifica si può annullare |
| `reaches_outside` | Chiama un servizio che Provisa non gestisce |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

Un'indicazione omessa si legge come non dichiarata. Le indicazioni informano soltanto il chiamante. Nessun diritto e nessuna approvazione dipende da una di esse. I client MCP ricevono `idempotent`, `reversible` e `reaches_outside` come annotazioni dello strumento. In SQL tutte e quattro sono colonne di `meta.tracked_functions` e `meta.tracked_webhooks`.

Un [agente](define-an-agent.md) chiamato come comando non dichiara mai `deterministic`. Provisa lo ricava dai passi dell'agente.

Provisa aggiunge ciò che può vedere da sé. Sa se il comando scrive e se vi è stato usato un modello, e le chiamate passate danno il tempo e il costo abituali. Vedete i due tipi insieme nella pagina Commands.

### UI Admin {: #admin-ui }

Il modulo del comando in **Impostazioni → Comandi** include un editor delle colonne di input per
dataset (una riga per colonna dichiarata, con un selettore di tipo IR) e un editor delle colonne di
output. Salvando il modulo si registra o si aggiorna il comando senza ricaricare la configurazione.

## Composizione inline {: #inline-composition }

I comandi possono comparire **dentro** un'istruzione SQL più ampia, dove li unite in join, li usate in sottoquery o li proiettate; `SELECT * FROM fn(args)` è solo la forma più semplice. L'eccezione è l'operazione di scrittura di un'origine remota, che si chiama da sola (vedi [Perché non può essere composta](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

Prima che siano eseguite la governance, la validazione o l'instradamento, la pipeline rileva le
chiamate ai comandi registrati, esegue ciascuna attraverso l'esecutore governato condiviso (così il
contratto di I/O e il modello di identità si applicano esattamente come per una chiamata diretta) e
riscrive il punto di chiamata come una relazione locale tipizzata.

La sostituzione si adatta alla dimensione: fino a 1.000 righe il risultato viene inserito inline
come elenco `VALUES` tipizzato; oltre quella soglia viene registrato come relazione locale nominata
nel motore.

Un'istruzione localizzata viene instradata normalmente. Le query su una sola origine restano
sull'origine; solo le query realmente cross-origine passano al motore di federazione.

## Operazione di scrittura di un'origine remota {: #a-remote-sources-write-operation }

Un'origine OpenAPI, GraphQL remota o gRPC offre operazioni di scrittura. Registrarne una come comando la rende richiamabile, governata e sottoposta ad audit da ogni superficie. Aggiungere l'origine non ne registra nessuna; si registrano quelle desiderate, una alla volta, come si registrano le tabelle.

Cosa offre un'origine:

| Tipo di origine | Operazioni offerte | Nome dell'operazione |
| --- | --- | --- |
| `openapi` | Ogni operazione non GET della specifica | L'`operationId` |
| `graphql_remote` | Ogni campo del tipo `Mutation` remoto | Il nome del campo |
| `grpc_remote` | Ogni metodo classificato come mutazione | `Service.Method` |

### Registrarne una {: #register-one }

1. Aprire **Modello → Comandi** e aggiungere un comando.
2. Scegliere l'origine remota. Il modulo passa a un selettore di operazioni che elenca ciò che l'origine offre.
3. Scegliere l'operazione, un dominio e i ruoli che possono chiamarla.
4. Facoltativamente attivare **Richiede approvazione** e scegliere **Scrive nella tabella**.

Tramite l'API GraphQL di amministrazione, `availableFunctions(sourceId, schemaName)` elenca le operazioni. Il nome dello schema è `openapi`, `graphql` o `grpc_remote`, in base al tipo di origine.

Tutto il resto deriva dall'operazione, qualunque cosa invii il modulo. Provisa sovrascrive questi campi:

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

Ogni argomento è tipizzato `json`. Gli argomenti dell'operazione sono i suoi parametri di percorso OpenAPI (più `body` quando l'operazione accetta un corpo della richiesta), i suoi argomenti di mutazione GraphQL o i suoi campi di richiesta gRPC. Un'operazione che l'origine non offre viene rifiutata con 422, `functions.operation_not_offered`.

### Chiamarla {: #calling-it }

Provisa non dà forma, non tipizza e non controlla l'input. Ogni argomento va al servizio remoto invariato, con la credenziale dell'origine, e la risposta del servizio remoto torna invariata. Provisa governa chi può chiamare, in quale dominio, se serve l'approvazione, e registra la chiamata.

Come il servizio remoto riceve gli argomenti:

- **OpenAPI.** I parametri di percorso riempiono il modello del percorso. `body` è il corpo JSON della richiesta. Ogni altro argomento va nella query string.
- **GraphQL.** Gli argomenti vengono inviati come variabili tipizzate, ciascuna dichiarata con il tipo che le assegna lo schema remoto. La mutazione richiede indietro i campi scalari e di enumerazione della risposta, e quelli degli oggetti al suo interno fino a due livelli.
- **gRPC.** Gli argomenti diventano il messaggio di richiesta di `Service.Method`.

La risposta sono le righe del comando: un oggetto è una riga, una lista di oggetti sono le sue righe, qualsiasi altra cosa è una riga `{"result": ...}`.

In GraphQL il comando è un campo di mutazione e la sua risposta è lo scalare JSON.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

Sulle superfici SQL (pgwire e le altre che passano SQL) scrivere ogni argomento come letterale JSON in una stringa. `'{"title": "x"}'` è un oggetto, `'"text"'` una stringa, `'3'` un numero. Un letterale che non è JSON valido fallisce con 422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

In REST, inviare con POST un oggetto JSON di argomenti a `/data/rest/{domain}/commands/{command}`. Un argomento `json` è documentato nella specifica generata come un valore qualsiasi.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### Rifiuti {: #refusals }

Il rifiuto del servizio remoto torna come l'ha formulato il servizio.

| Servizio remoto | Provisa risponde |
| --- | --- |
| Rifiuta la chiamata (HTTP 4xx, `errors` di GraphQL, una chiamata gRPC rifiutata) | 422, `functions.remote_refused`, con `remote_status` e `answer` |
| Fallisce (HTTP 5xx) | 502, `functions.remote_refused` |

Se la credenziale dell'origine possa eseguire l'operazione lo decide il servizio remoto, quando l'operazione viene chiamata. Provisa non può provare una scrittura alla registrazione senza eseguirla.

### Approvazione {: #approval }

Attivando **Richiede approvazione**, ogni chiamata viene sottoposta all'hook di approvazione del deployment prima di essere eseguita. Viene eseguita solo se l'hook approva.

- Nessun hook configurato: 403, `functions.approval_unavailable`.
- L'hook nega: 403, `functions.approval_denied`, con il motivo dell'hook.

L'hook riceve il chiamante, il ruolo, il nome del comando e i suoi argomenti. Vedi [Hook di approvazione ABAC](security.md#abac-approval-hook). Il flag è memorizzato come `Function.requires_approval`, e il controllo si applica a qualsiasi comando che lo imposti.

### Scrive nella tabella {: #writes-table }

Scegliete in **Scrive nella tabella** la tabella in cui scrive l'operazione, come `schema.table`. Deve essere una tabella registrata dell'origine propria del comando, altrimenti il salvataggio viene rifiutato con 422, `actions.written_table_not_registered`. L'impostazione è facoltativa.

Dopo ogni chiamata che il servizio remoto accetta, Provisa la tratta come una scrittura su quella tabella. Scarta le risposte in cache della tabella, segna come obsolete le viste materializzate costruite su di essa, emette l'evento di modifica, esegue i comandi che vengono eseguiti quando cambia e ricarica la tabella quando è tenuta hot.

Quando la tabella viene letta dalla sua replica completa (le impostazioni dell'operatore la collocano lì, o il motore non può leggere la sua sorgente sul posto), dopo la chiamata viene richiesta una costruzione della replica, con il motivo `write`. I lettori mantengono la vecchia replica finché la nuova non la sostituisce. Una tabella replicata riga per riga, o con una colonna parametro, non ha una replica completa da ricostruire.

### Perché non può essere composta {: #why-it-cannot-be-composed }

Un'operazione di scrittura è un'azione. Non trasforma dati, e una vista o vista materializzata che ne contenesse una eseguirebbe la scrittura a ogni lettura o aggiornamento. Per questo la chiamata sta da sola. `SELECT * FROM create_issue(...)` da sola la esegue, e la stessa chiamata dentro un'istruzione più ampia viene rifiutata ovunque si trovi, in un join, in una sottoquery o in una proiezione.

Una vista o vista materializzata la cui definizione ne chiama una viene rifiutata al salvataggio. Anche una definizione che non si riesce a interpretare viene rifiutata finché è registrata una qualsiasi operazione di scrittura, perché non si può dimostrare che non ne chiami nessuna.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

Neanche un'operazione di origine è un nodo di derivazione. La derivazione si legge dall'SQL di viste e query, dove un comando compare come nodo, e nessuna definizione salvata può chiamare un'operazione di origine.

## SQL nativo su un'origine relazionale {: #native-sql-on-a-relational-source }

Un comando `source_query` su un'origine relazionale contiene SQL scritto nel dialetto di quell'origine. Viene eseguito direttamente sull'origine, sulla connessione che Provisa già detiene per essa. Il motore di federazione non vede mai il testo, e nemmeno il livello semantico. Usatelo quando il lavoro appartiene all'SQL proprio dell'origine, come una scrittura in più passi o un'estensione del fornitore.

Il binding contiene il testo come `sql`. Può essere un'istruzione o più istruzioni, separate da punti e virgola:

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

Nella UI di amministrazione, scegliete **SQL nativo (origine relazionale)** come implementazione, poi l'origine e l'SQL.

### Argomenti {: #arguments }

Scrivete un argomento come `{{name}}`, come fanno un comando di pipeline e un comando di istruzione. A ogni chiamata il valore viene convertito nel tipo dichiarato dell'argomento e inviato al database come parametro vincolato. Un valore non viene mai scritto nel testo SQL, quindi `it's; DROP TABLE public.orders; --` viene memorizzato come quella stringa. Potete usare un argomento quante volte volete; ogni occorrenza vincola lo stesso valore.

### Una transazione {: #one-transaction }

Le istruzioni vengono eseguite in ordine, in una transazione sull'origine. Se un'istruzione fallisce, nessuna viene confermata. Quando riescono tutte, vengono confermate tutte. La chiamata risponde con le righe dell'ultima istruzione, verificate rispetto alle colonne di output dichiarate dal comando come per qualsiasi comando. Un comando che non dichiara colonne di output (`output_columns: []`) non risponde nulla.

Il comando apre e conferma la propria transazione. Un `BEGIN` o `COMMIT` che un client invia attorno alla chiamata non ha alcun effetto, come per ogni comando. Una chiamata raggiunge una sola origine.

### Tipo e tabella scritta {: #kind-and-written-table }

Provisa non analizza l'SQL nativo per decidere che cosa fa. Il comando è una query o una mutazione perché lo dichiarate voi, e la tabella in cui scrive è quella che indicate in `writes_table`. Dopo una chiamata a un comando che ne indica una, Provisa tratta la chiamata come una scrittura su quella tabella, come fa per l'[operazione di scrittura di un'origine remota](#writes-table). Le risposte in cache della tabella vengono scartate e le viste materializzate costruite su di essa vengono segnate come obsolete.

### Una query legge e una mutazione scrive {: #a-query-reads-and-a-mutation-writes }

Un comando dichiarato come query viene eseguito in una transazione di sola lettura, quindi è il database stesso a impedirgli di scrivere. Se il suo testo contiene un `INSERT`, un `UPDATE`, un `DELETE` o qualsiasi altra scrittura, PostgreSQL lo rifiuta con `read_only_sql_transaction` (SQLSTATE 25006). La chiamata fallisce con quell'errore e nulla viene confermato. L'impostazione di sola lettura termina con la transazione, quindi la chiamata successiva sulla stessa connessione parte in lettura-scrittura. Un comando dichiarato come mutazione viene eseguito in lettura-scrittura.

### Un comando che scrive si chiama da solo {: #a-writing-command-is-called-on-its-own }

Un comando SQL nativo dichiarato come mutazione non può essere composto in un'istruzione SQL più ampia, come un join o una sottoquery, né nella definizione di una vista o di una vista materializzata. Scriverebbe a ogni lettura dell'istruzione o aggiornamento della vista, quindi Provisa rifiuta l'istruzione o la definizione e nomina il comando. Chiamatelo da solo, come in `SELECT * FROM add_pair(10, 11, 'north')`. Un comando SQL nativo dichiarato come query può ancora essere composto.

### Governance {: #governance }

La chiamata è governata come lo è la chiamata a una stored procedure. Il ruolo deve possedere `command_execution`, avere il comando assegnato e raggiungere il suo dominio. Con **Richiede approvazione** attivo, l'hook di approvazione del deployment decide ogni chiamata. Provisa non controlla le istruzioni una per una.

### Che cosa viene rifiutato al salvataggio {: #what-is-refused-when-you-save-it }

Il testo viene suddiviso in istruzioni dal tokenizzatore proprio del dialetto dell'origine. Un punto e virgola dentro una stringa tra apici, un corpo tra dollari o un commento non termina un'istruzione. Un comando viene rifiutato con 422, `actions.native_sql_invalid`, quando:

| Il testo | Perché |
| --- | --- |
| Nomina `{{x}}` e il comando non dichiara alcun argomento `x` | Ogni nome deve essere un argomento |
| Non nomina mai un argomento dichiarato | Ogni argomento deve essere usato |
| Contiene `{{x}}` dentro una stringa tra apici | Potrebbe essere riempito solo scrivendo il valore nel testo |
| Contiene un parametro del driver come `$1` | Scrivete l'argomento come `{{name}}` |
| Ha un'istruzione che inizia con `BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` o `ABORT` | Il comando esegue la propria transazione |
| Non può essere letto dal tokenizzatore, come una stringa non terminata | Non può essere suddiviso in istruzioni |
| Si trova su un'origine non relazionale | L'SQL nativo viene eseguito su un'origine relazionale |
| Si trova su un tipo di origine relazionale su cui i comandi SQL nativi non vengono ancora eseguiti | Il messaggio nomina il tipo |

I comandi SQL nativi vengono eseguiti su origini PostgreSQL.

## Comandi e derivazione {: #commands-and-lineage }

Poiché ogni comando dichiara le proprie colonne di input e di output, la derivazione a livello di
colonna **si chiude attraverso il confine opaco del comando**. Il motore di derivazione applica una
chiusura per contaminazione: ogni colonna di output dichiarata deriva da ogni colonna di input
dichiarata.

L'ampiezza del vostro contratto di input fissa la precisione di quella chiusura. Un input stretto, con solo le colonne che servono al comando, produce un cono di derivazione compatto e leggibile. Dichiarare ogni colonna della relazione sorgente allarga il ventaglio su ogni output. Resta corretto, perché nessuna derivazione va persa, ma offusca la tracciabilità.

Come regola pratica, passate la proiezione minima che serve al comando e restituite solo colonne derivate. Gli input restituiti invariati allargano il cono di contaminazione, quindi lasciateli fuori.

Vedere [Derivazione](lineage.md) per come i nodi comando appaiono nel DAG e come leggerli.

## Allowlist di egress {: #egress-allowlist }

I comandi `http` e `grpc` chiamano endpoint esterni. Ogni host di destinazione deve comparire nella `udf_egress_allowlist` del deployment. Il loopback (`localhost`, `127.0.0.1`, `::1`) è sempre consentito. Senza allowlist, ogni uscita esterna viene negata con HTTP 403, e non c'è alcun default silenzioso.

## Codice host {: #host-code }

Un comando `python` chiama un `module:attr` dentro il processo del server, e un comando `script` esegue un sottoprocesso sull'host del server. Entrambi girano con tutto ciò che il server può raggiungere: la sua memoria, le sue credenziali, i suoi file e la sua rete. Codice malevolo, difettoso o vorace può leggerne qualsiasi parte, affamare il server o farlo cadere. La voce del comando nel modello contiene solo un riferimento al codice (`module:attr`, o il percorso dello script), quindi il codice stesso non viaggia con il modello quando il modello viene promosso a un altro ambiente.

L'impostazione di deployment `commands.allow_host_code` governa entrambi i tipi. È disattivata per impostazione predefinita. Finché è disattivata:

- registrare un comando di uno dei due tipi viene rifiutato, sia dall'API di amministrazione sia da un file di configurazione;
- aggiornare un comando a uno dei due tipi viene rifiutato;
- chiamare un comando esistente di uno dei due tipi viene rifiutato, con HTTP 403 e il codice
  `functions.host_code_refused`.

Solo l'operatore può impostarlo. Si trova nella pagina Impostazioni di deployment, sotto Sicurezza, e si può impostare anche nel file di configurazione o nell'ambiente:

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

Le [sorgenti di codice](code-sources.md) sono l'alternativa governata: il loro codice gira in una sandbox, è fissato a una versione e viene promosso con il modello.

### Sandbox delle sorgenti di codice e python in-process {: #code-source-sandbox-vs-python-in-process }

Un worker di una sorgente di codice gira nella sandbox di processo del sistema operativo. Su macOS, `sandbox-exec` applica un profilo che nega tutto e consente solo letture dalle directory dichiarate e l'accesso di rete tramite il proxy di egress. Su Linux, Landlock limita l'accesso al filesystem e un filtro seccomp blocca la creazione di nuovi socket tranne TCP. In ogni caso, un worker non può leggere file arbitrari, scrivere sul filesystem o raggiungere un indirizzo fuori dalla allowlist del proxy di egress.

Un comando `python` (`impl_kind: python`) funziona in modo diverso. Gira in-process sul server, senza worker e senza sandbox. Ha lo stesso accesso del processo del server. Usate i comandi `python` solo quando controllate e vi fidate del callable. Le sorgenti di codice sono la scelta giusta per il codice fornito dagli utenti o per qualsiasi codice che volete in sandbox, versionato e promosso con il modello.

## Tracciamento delle invocazioni {: #invocation-tracing }

Ogni invocazione emette una traccia, qualunque sia l'esito. La traccia contiene il nome del comando, il tipo di trasporto, il modello di identità (DEFINER o INVOKER), i riferimenti alle relazioni di input, l'id del ruolo e la cardinalità dell'output. La emette il dispatcher, quindi nessun `impl_kind` può saltarla.

## Apertura negli explorer {: #opening-in-the-explorers }

Quando seguite il link Cypher o SPARQL di un comando dalla pagina Comandi o dall'elenco dei comandi di una tabella, la query viene eseguita subito. Vedete i risultati immediatamente, senza un passo Esegui aggiuntivo.

Un comando di mutazione si apre nell'explorer Cypher senza essere eseguito. L'explorer lo tiene fermo perché eseguirlo subito compirebbe la scrittura. Compilate gli eventuali parametri, poi eseguitelo deliberatamente.

## Dichiarazioni nelle sorgenti di codice {: #code-source-declarations }

Gli export di una sorgente di codice diventano comandi e tabelle tramite tag nei loro commenti di documentazione. Un export con il tag `@command` è una mutazione; `@query` è una lettura.

In Node.js, i tag sono righe di commento JSDoc sopra la funzione:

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

In Python, Go e Rust, i tag sono righe dentro la docstring o il commento di documentazione:

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

Un tag non riconosciuto è un errore al momento della lettura del bundle. La sorgente viene rifiutata e ogni tag sconosciuto è elencato per nome. I tag JSDoc standard (`@param`, `@returns`, ecc.) sono accettati accanto a quelli di Provisa nelle sorgenti Node.js; Python, Go e Rust accettano solo i tag di Provisa.

La descrizione che scrivete nella docstring o nel commento JSDoc diventa la descrizione del comando nella UI e nella documentazione API generata.

## CLI: provisa metadata export {: #cli-provisa-metadata-export }

`provisa metadata export` è un job del livello shell e gira fuori dal percorso RPC governato. Avvia la pubblicazione su richiesta dei metadati del server in esecuzione inviando a `/admin/syncing/publish`, la pubblicazione che esegue **Pubblica ora** nella pagina Context Sync, a ogni voce la cui direzione include Export.

Si usa per pilotare esportazioni programmate da cron o CI quando la pianificazione
`reconcile_cron` configurata non è abbastanza granulare:

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

Uscita 0 = pubblicazione completa. Uscita 1 = pubblicazione parziale o errore di connessione.

Per il riferimento completo dei flag, le opzioni di autenticazione, la denominazione degli host in
multitenancy e un esempio di cron, vedere
[Esportazione dei metadati: dalla riga di comando](metadata-export.md#from-the-command-line).

I comandi compaiono nella proiezione git di ogni ambiente. Vedere [Ambienti](environments.md) per
come un comando e le sue assegnazioni di tag sopravvivono a un merge e a un pull.

## Creare binding di comando per una libreria che già usate {: #creating-command-bindings-for-a-library-you-already-use }

### Che cos'è un binding di comando {: #what-a-command-binding-is }

Un binding di comando è il nome che un comando o una funzione usa in un linguaggio specifico. Ogni comando ottiene un binding predefinito generato in ogni superficie che Provisa espone: SQL, Cypher, GraphQL, REST, MCP, SPARQL e le altre. Rinominare un binding in un linguaggio, o escludere del tutto il comando da un linguaggio, è una dichiarazione esplicita. Omettete un linguaggio dalla dichiarazione e il comando vi compare con il nome generato.

SPARQL chiama un comando tramite una clausola `SERVICE` che nomina il suo binding SPARQL:

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

Ogni tripla dà a un argomento un valore letterale, e un argomento con un valore predefinito può essere omesso. Ogni colonna di output che il comando dichiara associa la variabile del suo nome, e un null lascia quella variabile non associata. Un comando che modifica dati, o che non dichiara colonne di output, viene rifiutato, come qualsiasi altro servizio.

SQL è l'unico linguaggio che non potete escludere. Ogni altra superficie compila in SQL, quindi un comando destinato solo a Cypher ha comunque un binding SQL.

Una variante che restituisce una forma di risultato diversa è un comando a sé. Quando `apoc.text.join` di APOC restituisce una stringa semplice ma il vostro comando generale `text_join` restituisce un set di righe, quelli sono due comandi con due implementazioni. Produrre i risultati nella forma che il chiamante si aspetta è responsabilità dello sviluppatore del comando. Un binding di comando è un nome. Argomenti, governance e permessi sono dichiarati una sola volta sul comando, e ogni binding li condivide.

Un termine da tenere separato: un binding di termine collega un termine dell'ontologia a una colonna, visibile nella scheda **Colonne collegate** della colonna. È un meccanismo diverso. Scrivete sempre "binding di comando" per esteso.

### Un template per il risultato {: #a-template-for-the-result }

Il binding MCP di un comando può nominare un template: un file HTML in cui viene mostrato il risultato del comando, con le colonne di output di cui ha bisogno. Impostatelo nella scheda Bindings del comando, o nel file di configurazione:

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

Il salvataggio viene rifiutato, indicando la colonna, quando il comando non ne restituisce una di cui il template ha bisogno. Una colonna con un alias è richiesta con il suo alias, il nome che portano le righe.

Un client che supporta MCP Apps apre il template con le righe che il chiamante può leggere, e lo stesso fa la chat di Provisa. Ogni client riceve inoltre quelle righe come tabella nella risposta dello strumento. Un comando con un template compare come strumento nell'elenco breve degli strumenti oltre che in quello completo.

Il template mostra ciò che il comando ha restituito. I suoi script e i suoi stili devono stare dentro il file: la pagina è servita con una policy sui contenuti che blocca ogni indirizzo esterno, e una richiesta che fa al client viene rifiutata.

### Quanto lavoro serve? {: #how-much-work-is-it }

Dipende da dove gira la libreria.

| Libreria | Tipo di comando | Impegno |
| --- | --- | --- |
| Un'espressione scalare SQL pura | Template di espressione SQL | Minuti |
| Una libreria Python | Comando `python` | Piccolo |
| Qualsiasi cosa richiamabile dalla riga di comando | Comando `script` | Piccolo |
| Un servizio esistente in un altro linguaggio | Comando `http` o `grpc` | Moderato; il servizio lo gestite voi |
| Un plugin legato a un altro runtime (ad es. un'estensione Neo4j in Java) | Registrate quel sistema come origine Provisa e interrogatelo sul posto | Dipende |

Un esempio svolto per ogni riga.

**Template di espressione SQL.** `apoc.text.join(list, sep)` di APOC unisce una lista in una stringa. L'equivalente SQL è `array_to_string`. Dichiaratelo come funzione con un template di espressione SQL, date al binding di comando Cypher il suo nome APOC e lasciate che il transpiler gestisca il resto:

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

Il transpiler riscrive `{list}` e `{sep}` nel dialetto di ogni motore quando la funzione viene salvata. Un template errato fallisce quando lo salvate.

**Libreria Python.** Supponete di volere `langdetect` accessibile come funzione governata. Puntate un comando `python` a un callable nel vostro codice:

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

I comandi `python` girano in-process sull'host del server. L'operatore deve prima attivare il codice host (vedere [Codice host](#host-code)).

**Comando script.** `pdfinfo` è uno strumento da riga di comando. Un comando `script` lo avvolge:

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

Come `python`, i comandi `script` richiedono l'impostazione `allow_host_code` dell'operatore.

**Servizio HTTP o gRPC.** Un modello di scoring del sentiment sta dietro un endpoint HTTP. Registratelo come comando `http` e aggiungete il suo host alla allowlist di egress:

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

**Un altro runtime.** Quando una procedura è incorporata in un altro sistema, come un attraversamento di grafo scritto come estensione Neo4j in Java, la via più diretta è registrare quel sistema come origine Provisa e interrogarlo sul posto. Provisa federa i risultati con il resto del vostro modello senza copiare dati.

### Governance {: #governance_1 }

Ogni comando viene eseguito con i propri permessi. Il chiamante deve avere i diritti sia sul dominio sia sul comando. Una funzione dichiarata come template di espressione SQL è diversa: viene eseguita dentro la query governata anziché come chiamata separata, con esattamente la stessa sicurezza a livello di riga del resto dell'istruzione. In entrambi i casi, una libreria di terze parti che chiama una funzione emulata non legge mai righe che il ruolo del chiamante non può vedere.

### Il set APOC fornito da Provisa {: #the-apoc-set-provisa-ships }

Gli strumenti Cypher e i framework per agenti chiamano APOC prima di scrivere Cypher. L'integrazione Neo4j di LangChain, per esempio, legge lo schema del grafo con `apoc.meta.data`. Provisa fornisce le chiamate APOC che questi strumenti eseguono come dichiarazioni di comando sullo stesso meccanismo, in `provisa/core/apoc_commands.yaml`. Ognuna è legata in Cypher al suo nome APOC, offerta in SQL con il proprio nome ed esclusa da GraphQL, REST, MCP e SPARQL.

| Tipo | Nomi APOC | Come viene eseguito |
| --- | --- | --- |
| Introspezione | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | Un comando `builtin`, risposto dalla mappa delle etichette del ruolo che agisce |
| Funzioni | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf`; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten`; `apoc.map.fromLists`; `apoc.date.currentTimestamp`; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | Una funzione `sql_expression`, spinta in basso con la query |
| Attraversamento | `apoc.path.expand`, `apoc.path.subgraphNodes` | Compilate nel pattern a lunghezza variabile che percorrono, lo stesso SQL ricorsivo |
| Percorsi | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | Un comando `builtin`, che legge le relazioni un passo alla volta con il ruolo che agisce |
| Nodi e relazioni virtuali | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Parte del linguaggio Cypher, compilata nell'SQL dell'istruzione |

Un comando `builtin` esegue codice fornito con Provisa, nominato nel suo binding:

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

Un argomento può dichiarare un default, così una chiamata può ometterlo: `apoc.meta.data()` senza argomento assume la sua configurazione predefinita, come la chiamano le versioni più vecchie di LangChain.

Un comando chiamato dentro un'istruzione Cypher più ampia nomina le colonne che restituisce, e il resto dell'istruzione le legge. Questa è l'istruzione che invia LangChain:

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

Il filtraggio lo fa il modello di governance. Un ruolo che può leggere `Employees` ma non `Payroll` vede `Employees` e le sue relazioni nel risultato. `Payroll` è assente, e qualsiasi Cypher che LangChain genera dopo non può farvi riferimento. I conteggi nella risposta sono null, perché la lettura di uno schema non scansiona mai i dati.

Le procedure di percorso prendono un nodo di partenza che l'istruzione ha trovato con un'etichetta, un'etichetta alla quale termina l'attraversamento e una profondità limitata. Un tipo di relazione viene percorso in uscita (`TYPE>`), in entrata (`<TYPE`), oppure in entrambe le direzioni quando l'attraversamento termina sull'etichetta del nodo di partenza:

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

Un nodo o una relazione virtuale esiste solo nella risposta dell'istruzione che lo crea. Usatelo per disegnare un percorso come un solo arco:

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

Non viene scritto nulla, né nel modello né nella sessione grafo, quindi l'istruzione non richiede alcun diritto di scrittura. Le proprietà che fornite sono i valori che legge il vostro ruolo, con le maschere applicate. Gli estremi possono essere nodi del modello, nodi della vostra sessione grafo o altri nodi virtuali. La pagina Graph disegna un elemento virtuale come qualsiasi altro, e il suo dettaglio dice che è virtuale.

| Nome | Argomenti | Forme |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | Funzione, e procedura che produce `node` |
| `apoc.create.vNodes` | `labels`, un elenco di `props` | Procedura che produce un `node` per ogni mappa |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | Funzione, e procedura che produce `rel` |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | Funzione: una copia virtuale di un nodo con le proprietà che indicate |
| `apoc.path.elements` | `path` | Funzione: i nodi e le relazioni del percorso in un unico elenco, in ordine |

Ogni elemento virtuale ha un id proprio, un numero negativo che nessun nodo o relazione memorizzati hanno. Due con lo stesso tipo, gli stessi estremi e le stesse proprietà sono lo stesso elemento. In Neo4j ogni chiamata ne crea uno nuovo, e `apoc.create.virtual.fromNode` conserva l'id del nodo che copia.

Una funzione con namespace a cui nessuna funzione è associata, come `apoc.util.sleep`, viene rifiutata. Le procedure che agiscono al di fuori del modello sono elencate nella pagina di conformità Cypher con le loro alternative. Sono il resto di `apoc.create.*`, che imposta label e memorizza nodi, `apoc.periodic.iterate` e `apoc.load.*`.
