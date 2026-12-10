=== "Docstring"



=== "SDK"

    # Resolver di codice

Logica di business in Python, Node, Go o Rust.

Se hai già scritto un server GraphQL, conosci questo schema. Un resolver di codice è una funzione che risponde per un tipo di oggetto: in GraphQL, una funzione marcata `@table` *è* il resolver del tipo della sua tabella. Provisa la chiama con gli argomenti della query e governa ciò che restituisce.

Cosa cambia rispetto a un resolver scritto a mano:

- **Governato.** Visibilità, maschere e regole di riga si applicano alle righe che la tua funzione restituisce, come per qualsiasi tabella.
- **A lotti.** Una funzione `@loader` riceve tutte le chiavi di un join in una sola chiamata, lo schema DataLoader.
- **Informato su ciò che la lettura chiede.** Filtri, ordinamento, limite e colonne della lettura arrivano alla tua funzione come contesto di lettura, da usare o ignorare.
- **Servito ovunque.** La stessa funzione risponde a GraphQL, SQL (su HTTP, pgwire e Arrow Flight), Cypher (su HTTP e Bolt), gRPC, REST, JSON:API e MCP.


I resolver di codice sono uno dei tre modi di scrivere la logica di business in Provisa. Vedi [La logica di business in Provisa](business-logic.md).

## Un primo resolver {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

Per servirla:

1. Aggiungi un'origine `python` e puntala al codice: un pacchetto PyPI, un commit Git, un upload o una cartella (vedi [Da dove viene il codice](#where-the-code-comes-from)).
2. Salvala. Provisa installa il codice, lo legge e offre `regions` come tabella con le colonne `code` e `name`.
3. Uno steward registra la tabella in un dominio, qui `sales`, e la concede come qualsiasi altra.

Poi leggila in GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

Oppure in SQL:

```sql
SELECT code, name
FROM sales.regions
```

Node funziona allo stesso modo, con tag JSDoc e tipi TypeScript; vedi [Node](#node).

Ogni esempio mostra prima il tag in una docstring o in JSDoc. La scheda **SDK** mostra la stessa funzione scritta con l'SDK opzionale di Provisa, `provisa-sdk` per Python, `@provisa/sdk` per TypeScript o `provisa.dev/sdk/go` per Go, dove ogni tag è un decorator, un wrapper o una registrazione. Provisa legge le due forme come la stessa funzione. L'SDK aggiunge una cosa sola: il tuo type checker verifica la funzione rispetto alle regole del suo tag mentre la scrivi, così un `@table` che restituisce un solo oggetto o un `@loader` senza contesto di lettura fallisce nell'editor invece che quando Provisa legge il codice. Il codice che non importa nulla di Provisa continua a funzionare, e la forma con docstring resta.

## Costruire {: #build }

### Cosa diventa una funzione {: #what-a-function-becomes }

Provisa legge le dichiarazioni del tuo codice: docstring e type hint in Python, tag JSDoc e tipi TypeScript in Node.

| Tag | Diventa |
|---|---|
| `@table` | Una tabella. La funzione restituisce una lista o un iterabile, e ogni elemento è una riga. |
| `@command` | Un comando, eseguito su richiesta. |
| `@stream` | Una tabella live. La funzione è un generatore, e ogni riga viene inviata appena prodotta. |
| `@columns` | Una trasformazione di colonne: un lotto di righe in ingresso, un risultato per riga in uscita. Vedi [Trasformazioni di colonne](#column-transforms). |

- Una funzione senza tag viene ignorata.
- Un tag che Provisa non conosce viene rifiutato, come un tipo che non sa mappare. Il rifiuto elenca tutti i problemi insieme, così li correggi in un solo passaggio.

Il tipo di riga determina le colonne:

- Testo, numeri, booleani, date e timestamp corrispondono ai rispettivi tipi di colonna. Le liste restano liste, e gli oggetti annidati diventano tipi con nome.
- In Python un tipo di riga è una dataclass, un `TypedDict`, una `NamedTuple`, un modello Pydantic o qualsiasi classe con campi annotati. Le righe di un modello Pydantic vengono inviate come le restituisce `model_dump(by_alias=True)`, quindi un campo con alias diventa una colonna con il nome dell'alias.
- In TypeScript un tipo di riga è un'interfaccia, un alias di tipo o una classe.
- Una funzione `@table` può anche restituire o produrre Arrow invece di righe: una `Table`, un `RecordBatch` o un `RecordBatchReader` di pyarrow in Python, oppure una `Table` o un `RecordBatch` di apache-arrow in Node. Arrow viene inviato così com'è, con le colonne abbinate per nome a quelle del tipo di riga, e ogni colonna che il tipo di riga non dichiara viene scartata. Python converte ogni colonna nel tipo dichiarato; in Node ogni colonna deve già averlo.
- Una colonna decimale contiene fino a 29 cifre intere e 9 decimali. Un valore che ne ha di più viene rifiutato per nome e mai arrotondato.
- La documentazione di un campo diventa la descrizione della sua colonna quando registri la tabella: un `Field(description=...)` di Pydantic, o un commento di documentazione su una proprietà TypeScript.
- Un tipo di riga generico (`Any` o un `dict` in Python, `any`, `unknown` o un `Record` in TypeScript) non ha colonne da leggere, quindi viene rifiutato, citando la funzione. Dichiara una riga tipizzata i cui campi sono le colonne. Un singolo campo di una riga tipizzata può essere generico e diventa una colonna JSON.

### Tag su una tabella {: #table-tags }

Una riga `@table` può portare i tag della tabella: `@table tags=a,b,c`. Provisa li applica quando la tabella viene registrata per la prima volta, come tag forniti dalla sua fonte. La sintassi è la stessa in ogni linguaggio. Ogni SDK scrive la stessa riga a partire da un elenco di nomi: `@table(tags=["a", "b"])` in Python, `table(fn, { tags: ["a", "b"] })` in TypeScript, `provisa.Tags("a", "b")` passato a `provisa.Table` in Go e `table!(f, tags = ["a", "b"])` in Rust.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- Ogni nome è un tag già esistente, predefinito o creato dalla vostra organizzazione, e applicabile a una tabella. La registrazione rifiuta qualsiasi altro tag, indicando la fonte e il tag.
- Vengono applicati una sola volta, alla prima registrazione della tabella. Una sincronizzazione successiva del codice non li applica di nuovo né li rimuove, quindi un tag rimosso da qualcuno resta rimosso.
- Scrivete `tags=` una sola volta per funzione, con i nomi separati da virgole senza spazi. Un secondo `tags=`, un nome vuoto, un nome scritto due volte o altro testo dopo `@table` viene rifiutato, indicando la funzione.
- I tag sono sulla tabella. In questo modo una colonna non riceve alcun tag.

### Parametri {: #parameters }

Una funzione `@table` o `@stream` accetta fino a due parametri, in quest'ordine:

- **I suoi input**: un oggetto i cui campi sono i parametri della tabella. In Python è una dataclass, un `TypedDict`, una `NamedTuple` o un modello Pydantic; in TypeScript, un'interfaccia o un alias di tipo.
- **Il suo contesto di lettura**: un `ReadContext`, ciò che la lettura chiede alle righe (vedi [Il contesto di lettura](#read-context)).

Ciascuno può essere omesso. Qualsiasi altra firma viene rifiutata, citando la funzione. Questa valuta un conto:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

Ogni campo dell'oggetto degli input è un parametro. In GraphQL un parametro è un argomento di campo:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

In SQL è una condizione `_nf_`:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Un campo senza valore predefinito è obbligatorio. Una lettura che lo omette viene rifiutata prima che il tuo codice giri.
- Un campo con un valore predefinito è facoltativo. Se lo ometti si applica il tuo valore predefinito.
- La documentazione di un campo (un `Field(description=...)` di Pydantic, un commento di documentazione su una proprietà TypeScript) diventa la descrizione del suo parametro.
- Uno steward può comunque rendere obbligatorio un parametro facoltativo.
- Un parametro è un input, mai un filtro. Un campo chiamato come una colonna restituita, come `region`, è l'input `_nf_region`. Una condizione sulla colonna `region` arriva alla tua funzione tramite il suo contesto di lettura.

I comandi e le funzioni `@columns` mantengono i propri parametri, ciascuno come argomento a sé.

### Cosa arriva alla tua funzione {: #what-reaches-your-function }

Una chiamata riceve gli input della lettura e il suo contesto di lettura, e nient'altro della richiesta. La tua funzione non vede mai chi chiede. Identità e ruoli del chiamante restano a Provisa, che governa le righe che la tua funzione restituisce.

### Il contesto di lettura {: #read-context }

Una funzione che dichiara un parametro `ReadContext` viene informata su ciò che la lettura chiede alle sue righe:

| Campo | Contiene |
|---|---|
| `filters` | Ogni condizione che la lettura pone su una colonna restituita: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) e `value` |
| `order_by` | Le chiavi di ordinamento della lettura: `column`, `descending`, `nulls_first` |
| `limit` | Il massimo di righe che la lettura conserva, con l'offset già sommato; nessuno quando contano tutte le righe |
| `columns` | Le colonne restituite che la lettura nomina |
| `keys` | Le chiavi di join di un `@loader` (vedi [Chiavi a lotti](#batched-keys)); nessuna altrimenti |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

In TypeScript, `import type { ReadContext } from "@provisa/services"`. In Go, il parametro dopo la struct degli input è un `provisa_services.ReadContext`, con i campi `Filters`, `OrderBy`, `Limit` (nil quando contano tutte le righe), `Columns` e `Keys`.

Tutto ciò che sta nel contesto è un suggerimento. Provisa applica l'intera istruzione alle righe che la tua funzione restituisce, quindi una funzione può ignorarne qualsiasi parte, o allentare un filtro, e restituire comunque la risposta giusta. Per il limite vale una regola:

- **Se applichi il limite, applica prima ogni filtro e l'ordinamento.** Altrimenti ignoralo. Una funzione che taglia al limite prima di un filtro lascerebbe a Provisa troppe poche righe.

Provisa fornisce un limite solo quando la lettura limita le righe della tabella stessa: una lettura della sola tabella, senza raggruppamento, aggregato, finestra o `DISTINCT`, dove ogni condizione è uno dei filtri e ogni chiave di ordinamento è una colonna. Un filtro viene fornito quando confronta una colonna restituita con un valore, in una condizione unita alle altre da `AND`. Una condizione sotto `OR` o `NOT`, o su un'espressione, non viene fornita, e nemmeno un limite che la segue.

Il contesto vale per una lettura che va direttamente alla tua funzione, e per una che un motore invia all'host di un'origine costruita. Una lettura che materializza la tua tabella fornisce un contesto vuoto, e la tua funzione restituisce l'intera tabella per i suoi input (vedi [Leggere una tabella](#reading-a-table)).

### Chiavi a lotti: `@loader` {: #batched-keys }

Un join può raggiungere una tabella di codice, con le righe di un'altra tabella che forniscono i suoi parametri: i clienti uniti al loro punteggio di abbandono, per esempio. Per impostazione predefinita Provisa chiama la funzione una volta per ogni insieme distinto di input forniti dalle righe del join, e invia tutte quelle chiamate al worker in un'unica richiesta.

Una funzione marcata `@loader` viene invece chiamata una volta per lotto, lo schema che il DataLoader di GraphQL ha reso familiare.

- **Cosa riceve.** Le chiavi del lotto arrivano nel suo contesto di lettura, `context.keys`: un hash, un dict (un oggetto in TypeScript) da un hash stabile di ogni chiave alla chiave stessa. Una chiave è un oggetto JSON che contiene i valori delle righe del join per gli input della funzione. L'oggetto degli input resta ai suoi valori predefiniti.
- **Senza duplicati.** Ogni combinazione distinta di valori compare una sola volta.
- **Sparsa.** Un campo senza valore viene omesso dalla chiave, così si applica il valore predefinito della funzione, come in una chiamata singola.
- **Cosa restituisce.** Un hash da ogni chiave ricevuta alle righe di quella chiave: righe ordinarie della tabella, nessuna o molte. Provisa fornisce le righe di ogni chiave a ogni riga del join che la condivideva.
- **Abbinato per hash.** La funzione riempie con valori predefiniti i campi mancanti di una chiave sparsa, quindi i valori che vede differiscono da quelli della riga del join. Provisa calcola l'hash, e la funzione si limita a restituire le chiavi ricevute.
- **Tipizzato come al solito.** La funzione dichiara comunque solo il suo tipo di riga, una lista di righe. Go non ha un'unione di lista e hash, quindi un loader Go dichiara `map[string][]T` (vedi [Go](#go)).
- **Dimensione del lotto.** Puoi limitarla, come fa `maxBatchSize` di DataLoader, con `@loader 100` al posto di `@loader`. Provisa divide allora le chiavi in lotti di quella dimensione e unisce le risposte per hash. Senza dimensione, un lotto contiene tutte le chiavi.
- **Rifiutato.** Un `@loader` senza parametro `ReadContext`, una dimensione che non è un intero positivo, due dimensioni sulla stessa funzione e `@loader` su qualcosa che non sia un `@table`.

Usa `@loader` quando una chiamata su molte chiavi rende meglio di molte chiamate su una:

- Valutare un modello su un intero lotto in un solo passaggio vettorizzato.
- Raggruppare le richieste verso un'API o un modello linguistico che accetta molti input insieme.
- Eseguire la preparazione una volta per lotto, come caricare un modello o aprire una connessione.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` equivale a `@loader 100`.

Unito a una tabella di clienti, il suo contesto contiene chiavi come `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. La seconda chiave porta solo `customer_id`, quindi piano e regione assumono i valori predefiniti. La funzione restituisce `{"9f2c...": [...], "41ab...": [...], ...}`.

### Trasformazioni di colonne: `@columns` {: #column-transforms }

Una funzione marcata `@columns` calcola nuove colonne a partire dalle colonne di righe che hai già, per esempio scomponendo un indirizzo nelle sue parti, classificando una descrizione o arricchendo un nome. Riceve un lotto di righe e restituisce un risultato per riga, nello stesso ordine.

Ogni parametro è una colonna di input, fornita come lista dei valori di quel lotto nell'ordine delle righe. La funzione restituisce una lista con un oggetto per riga di input, e i campi dell'oggetto sono le colonne di output. In Python:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

In TypeScript, dichiarala come `clean_address(raw_address: string[]): Promise<Address[]>` con `@columns` nel suo JSDoc.

La registri come comando, una alla volta come qualsiasi altra. Nella pagina **Comandi** scegli l'origine, e le sue funzioni `@columns` vengono offerte per la scelta. La dichiarazione della funzione fornisce le colonne di input e di output. Registrala in un dominio con i ruoli che possono usarla.

Applicala in una select list, e le sue colonne di output prendono il posto della chiamata:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Questo risponde `id, street, city, country`. Rinomina gli output in una query esterna se ti servono altri nomi. La chiamata deve essere un elemento della select list dell'istruzione o di quella di una CTE (vedi [Trasformazioni di colonne nelle CTE](#column-transforms-in-ctes) più sotto). Una chiamata in un `WHERE`, in un `JOIN`, in un `GROUP BY` o dentro un'altra espressione viene rifiutata, e così un alias sulla chiamata. Ogni colonna di output è un passaggio con nome della derivazione della proiezione.

**Streaming.** Le trasformazioni di colonne vanno in streaming. L'istruzione legge il proprio input come batch di record Arrow; ogni batch viene tagliato a 1.000 righe prima dell'invio a un worker, e le colonne di output del worker vengono passate avanti non appena quel batch ha risposta. Il risultato non viene mai materializzato per intero, quindi la memoria resta stabile qualunque sia il numero di righe, e le prime righe raggiungono il chiamante prima che le ultime siano lette. L'ordine viene mantenuto.

I worker eseguono i batch in parallelo quando ne imposti più di uno nel modulo dell'origine (`workers` nella sua mappatura, vedi [Modalità dev e worker](#workers)); ogni worker aggiunto aumenta la capacità. Ne trae il massimo una funzione che non conserva stato tra le chiamate. Un batch che riceve un numero di risultati diverso dal numero di righe date viene rifiutato, citando la funzione.

La funzione può chiamare i servizi di Provisa, tra cui il servizio LLM, così una sola chiamata al modello può pulire, classificare o arricchire un intero batch. Ogni chiamata viene misurata e limitata sull'origine come le altre sue chiamate ([Chiamare un modello](#calling-a-model)).

Una vista che applica una trasformazione di colonne è materializzata (landed), che tu la dichiari o no una vista materializzata. Provisa la costruisce come costruisce una vista materializzata, chiamando la funzione sulle righe della vista a lotti e memorizzando il risultato, e la vista viene letta da quella tabella memorizzata. Un'istruzione può quindi filtrare, unire o raggruppare sulle colonne di output come su qualsiasi altra. Gli output vengono ricalcolati a ogni aggiornamento della vista, secondo la sua freschezza dichiarata. Non hanno una pianificazione propria.

#### Trasformazioni di colonne nelle CTE {: #column-transforms-in-ctes }

Una trasformazione di colonne può comparire anche in una common table expression (CTE). La CTE diventa un passaggio a stadi. Provisa la esegue per prima, leggendo il suo input, inviando le righe alla funzione in lotti da 1.000 righe e depositando le righe arricchite in una tabella temporanea di sessione. Il resto dell'istruzione viene poi eseguito su quella tabella.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

Il filtro `WHERE country = 'DE'` non può essere delegato oltre la trasformazione (la colonna è calcolata), quindi viene eseguito dopo che la CTE è stata preparata. Le condizioni sulle colonne di input però possono scendere nella lettura della CTE, e una chiave di join di un'altra parte dell'istruzione può restringere le righe della CTE prima che la funzione sia chiamata, così vengono arricchite solo le righe che l'istruzione usa davvero.

Si applicano due regole di delega:

- Una condizione su una colonna di input il cui valore è noto prima dell'esecuzione dell'istruzione (un letterale, un parametro associato, una variabile di sessione) viene delegata subito alla lettura della CTE.
- Quando la CTE è unita in inner join a un'altra relazione sulle sue colonne di input, quel lato viene eseguito per primo e le sue chiavi restringono la lettura della CTE.

Ogni regola viene applicata solo dove lascia invariata la risposta. Una condizione su una colonna di output calcolata, una condizione sotto `OR` e un join esterno non attivano la delega.

Le istruzioni senza trasformazioni di colonne vengono compilate ed eseguite esattamente come prima; la logica a stadi entra in gioco solo quando viene chiamata una trasformazione.

### Scrivere su una tabella: i comandi {: #writes }

Le scritture SQL e GraphQL su una tabella di codice vanno ai comandi della sua origine. Un `@command` è legato a un'operazione della tabella dal suo tipo di input:

| Operazione | Il comando riceve |
|---|---|
| `INSERT` | `rows`: una lista del tipo di riga della tabella |
| `UPDATE` | `keys` e `changes`: una lista dei valori della chiave primaria della tabella, poi un oggetto con alcuni dei campi del tipo di riga, ciascuno facoltativo |
| `DELETE` | `keys` |

Il valore di una chiave è un oggetto con le colonne chiave della tabella, oppure il valore stesso quando la chiave è una sola colonna. La tabella richiede una chiave primaria per un update o un delete.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

La scrittura funziona come per qualsiasi tabella:

- Una scrittura è governata come ogni scrittura: la restrizione di scrittura del ruolo nomina le colonne che può impostare, e le sue regole di riga vengono aggiunte al `WHERE` di un update o di un delete.
- Le righe di un `INSERT` arrivano al comando di insert a lotti.
- Un `UPDATE` o un `DELETE` legge prima le righe che tocca: una lettura ordinaria delle colonne chiave della tabella sui `FROM` e `WHERE` dell'istruzione stessa, join inclusi, instradata come ogni lettura. Il comando viene poi chiamato con quelle chiavi. Un update il cui `SET` è calcolato per riga (`SET total = total * 2`) viene chiamato una volta per ogni insieme distinto di modifiche.
- Il conteggio delle righe interessate è il numero di righe scritte o di chiavi fornite.
- Una mutation GraphQL sulla tabella segue lo stesso percorso.
- La lettura e la chiamata non sono un'unica transazione, quindi una riga può cambiare tra le due.

Quando due comandi si adattano a una sola operazione, marca quello giusto con `@insert <table>`, `@update <table>` o `@delete <table>`, dove `<table>` è la funzione `@table` della tabella. Due che si adattano senza tag vengono rifiutati quando registri la tabella, e così un tag su un comando che non si adatta. Una scrittura su una tabella senza comando legato viene rifiutata, citando l'operazione.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` e `@command(delete="orders")` sono gli altri due.

### Mettere in relazione due tabelle: i resolver di codice {: #code-resolvers }

A volte valori di colonna uguali non dicono quali righe di due tabelle stanno insieme. Un negozio sta dentro una regione, un documento somiglia a un altro, o un nome corrisponde quasi. Un resolver di codice lo decide con il tuo algoritmo. È un `@query` che riceve la tabella di origine e la tabella di destinazione come due parametri di tabella, in quest'ordine, e restituisce una riga per ogni corrispondenza. Ogni riga porta la chiave di ciascun lato e qualsiasi altra colonna calcolata, come un punteggio.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

Registra la funzione come comando. Poi, nella pagina Relazioni, aggiungi una relazione il cui tipo di destinazione è **Resolver di codice**. Scegli la tabella di origine e la sua chiave, la tabella di destinazione e la sua chiave, il resolver e le colonne delle sue righe che contengono ciascuna chiave. Provisa conserva la scelta come oggetti di tipi che già possiede:

- una vista materializzata sulla chiamata del resolver, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, con il nome dell'id che dai;
- `<id>`, una relazione di giunzione dalla tabella di origine alla tabella di destinazione attraverso quella vista. Cypher la serve come un arco con il nome dell'id in maiuscolo, con le altre colonne della corrispondenza come proprietà: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL la serve come un campo con il nome dell'id che raggiunge le righe di destinazione corrispondenti: `stores { store_regions { name } }`. Il punteggio non è un campo GraphQL; leggilo in Cypher. La vista non è un nodo Cypher.

- **Materializzata (landed).** Le corrispondenze sono conservate come tabella. Provisa le ricalcola quando una delle due tabelle cambia, e al più tardi dopo l'intervallo di aggiornamento. Una vista su una chiamata di comando considera come suoi input le tabelle date alla chiamata. Le corrispondenze non possono essere calcolate a ogni lettura: Provisa esegue una chiamata di comando prima di espandere le viste che un'istruzione legge, quindi una vista tenuta solo come SQL non chiamerebbe mai il suo resolver.
- **Governata.** La costruzione legge entrambe le tabelle come amministratore dell'organizzazione, come la costruzione di qualsiasi vista materializzata. Una colonna della vista è visibile ai ruoli che vedono entrambe le chiavi. Seguire `<id>` legge la vista e la tabella di destinazione con le regole di riga e la visibilità delle colonne del lettore.
- **Rifiutata.** Un comando che non è un `@query` di codice, non riceve esattamente due tabelle, riceve qualsiasi altro argomento, o le cui righe non hanno una delle due chiavi, viene rifiutato quando salvi la relazione, con il motivo.
- **Un tutt'uno.** La vista e la relazione portano l'id dell'insieme, e le cambi o le ritiri solo come insieme. La pagina Relazioni offre **Cambia resolver di codice** e **Ritira resolver di codice** sulla relazione. Modificare o eliminare uno dei due nella propria pagina viene rifiutato, citando l'insieme. Ritirare l'insieme ritira entrambi, e i loro nomi restano occupati.

#### Mantenere le corrispondenze in modo incrementale: `@change` {: #code-resolver-change }

Per impostazione predefinita ogni aggiornamento riesegue il resolver e sostituisce tutte le corrispondenze. Quando costa troppo, aggiungi una seconda funzione alla stessa origine, marcata `@change`. Provisa le chiede allora solo le corrispondenze cambiate dall'ultima esecuzione.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

I `Store` e `Region` della funzione nominano solo le colonne chiave che legge.

Le quattro righe di tag dichiarano ciò che sai solo tu.

| Riga | Dichiara |
|---|---|
| `table=` | La tabella materializzata che questa funzione tiene aggiornata. Per un resolver di codice è l'id che hai dato all'insieme. |
| `key=` | Le colonne che identificano una corrispondenza, separate da virgole. |
| `removed=` | La colonna che è vera quando una corrispondenza non vale più. |
| `cursor=` | La colonna il cui valore ordina le modifiche. |

La funzione riceve le due tabelle del resolver e un parametro in più, il cursore. Provisa passa il valore di cursore più grande che ha memorizzato dopo l'ultima esecuzione riuscita. La tua funzione restituisce le corrispondenze cambiate dopo di esso. Provisa esegue l'upsert di ogni riga restituita per la sua chiave ed elimina la chiave di una riga la cui colonna removed è vera. La funzione non sa mai dove sono memorizzate le corrispondenze.

Alla prima esecuzione e a ogni ricostruzione completa Provisa non passa alcun cursore, e la tua funzione restituisce ogni corrispondenza. Una sola funzione serve entrambi i casi, quindi scrivi il ramo senza cursore in modo che restituisca il risultato completo.

Attivalo nel modulo del resolver di codice nella pagina Relazioni. Spunta **Mantieni le corrispondenze in modo incrementale**, poi imposta **Ricostruzione completa ogni (secondi)**. L'intervallo è obbligatorio. Una ricostruzione completa corregge tutto ciò che le modifiche hanno mancato, e Provisa non salva l'impostazione senza. Anche un aggiornamento completo della vista da parte di un amministratore è una ricostruzione completa.

Una vista che definisci tu su un comando di codice ha la stessa impostazione nella scheda **Caricamento**, come **Manutenzione incrementale** con la propria **Ricostruzione completa ogni (secondi)**.

- **Non disponibile senza `@change`.** Quando l'origine del resolver non dichiara alcuna funzione `@change` per la tabella, la casella è disabilitata e la sua icona di aiuto lo dice. Un salvataggio che la attiva per un'altra via, come l'API, viene rifiutato con lo stesso motivo.
- **Disattivato significa completo.** Con l'impostazione disattivata, ogni aggiornamento esegue la funzione del resolver e `@change` non viene mai chiamata.
- **Risultati rifiutati.** Un aggiornamento fallisce, non applica nulla e mantiene il vecchio cursore quando una riga restituita non ha una colonna chiave, quando una chiave compare due volte nello stesso risultato, o quando un cursore restituito precede quello memorizzato. L'ultimo errore della vista nomina la funzione e il difetto della riga.

### Da dove viene il codice {: #where-the-code-comes-from }

- **Un pacchetto.** Un pacchetto npm per Node, un pacchetto PyPI per Python, o un modulo Go per Go, a una versione esatta (quella di un modulo Go è `v1.2.0`).
- **Un repository Git.** Un commit completo di 40 caratteri, con una sottodirectory se il codice non è in cima.
- **Un upload.** Uno `.zip`, `.tgz` o `.tar.gz` del codice.
- **Una cartella sulla tua macchina.** **Scegli cartella** comprime la cartella nel browser, escludendo `node_modules`, `.venv`, `__pycache__` e `.git`, e la carica come archivio dell'origine. In un browser che può mantenere la cartella (Chrome, Edge), **Salva** la comprime e la invia di nuovo; un altro browser ti chiede di nuovo la cartella.
- **Una directory sul server.** In un'installazione a singola organizzazione, una directory tra quelle consentite dall'operatore. Viene letta dov'è, quindi una modifica viene letta dalla query successiva. Un server con molte organizzazioni la rifiuta.

Ogni origine tranne la directory del server è bloccata a una versione, così l'origine esegue esattamente ciò che è stato salvato.

- **Modulo di ingresso.** Quando il codice Python ha più di un modulo di primo livello, indica quello da cui entrare.
- **Pacchetto.** Il codice Go è un modulo; le sue funzioni sono quelle di un pacchetto, il pacchetto radice del modulo a meno che tu ne indichi un altro con la sua directory (`feeds`).
- **Apri in VS Code.** Una directory del server si apre nel tuo VS Code installato; un'origine Git si apre al suo commit su vscode.dev. Un pacchetto o un upload non ha un tale link.

### Installare le dipendenze {: #installing-dependencies }

Il codice con dipendenze richiede un lockfile, e ogni installazione lo segue esattamente. Senza uno, un pacchetto che dichiara dipendenze viene rifiutato, e il rifiuto ti dice di aggiungerne uno.

| Runtime | Lockfile |
|---|---|
| Node.js | `package-lock.json` o `npm-shrinkwrap.json` |
| Bun | `bun.lock` o `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (con il suo `pyproject.toml`), `pylock.toml`, o un `requirements.txt` con `--hash` su ogni riga |
| Go | `go.sum` |

- **Incluso o fornito.** Il codice che porta con sé il proprio lockfile installa da quello: un repository Git, un upload o una cartella che ne ha uno, o un pacchetto npm il cui autore ha pubblicato `npm-shrinkwrap.json` (npm non pubblica mai `package-lock.json`). La maggior parte dei pacchetti npm, e i pacchetti Python da PyPI, non ne portano, quindi fornisci un lockfile accanto a loro.
- **Perché conta.** Senza, due installazioni dello stesso codice possono differire, e un test che oggi passa può fallire domani per una nuova versione di una dipendenza.
- **Un'immagine costruita è già fissata.** Dopo che [costruisci l'immagine dell'origine](#running-on-a-remote-host), le sue dipendenze sono al suo interno. Un lockfile conta per la modalità dev e per ogni nuova costruzione.
- **Nessuno script di installazione.** npm installa con `--ignore-scripts`, e Python installa solo wheel, senza mai costruire da una distribuzione sorgente. Go non esegue codice mentre scarica i moduli, e ogni modulo viene verificato rispetto al `go.sum` del codice; uno che non copre viene rifiutato per nome.
- **I tuoi registry.** I pacchetti vengono dai registry npm, dagli indici PyPI, dai proxy di moduli Go e dagli host Git della tua organizzazione, inseriti una sola volta in **Admin → Registry di pacchetti**. Il registry npm pubblico, PyPI e il proxy pubblico dei moduli Go non richiedono alcuna voce. Vedi [Registry di pacchetti](package-registries.md).
- **In cache.** Un'installazione viene messa in cache in base all'hash del contenuto del codice, quindi lo stesso codice si installa una sola volta.

Il modulo dell'origine mostra un link alla sezione di riferimento per il linguaggio scelto: Python, Node, Go, Rust o Spark. Il link si apre nella pagina Docs dell'app a quella sezione.

### Node {: #node }

- Il codice Node gira su Node.js, Bun o Deno, quello che scegli.
- I tag vanno in JSDoc, e i tipi vengono da TypeScript.

L'account valutato in TypeScript:

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    Ogni wrapper restituisce la funzione che riceve. Il suo tipo porta il tag, che è tutto ciò che le dichiarazioni ne conservano, quindi l'export è una `const`.

Il `churnScore` a lotti in TypeScript:

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` equivale a `@loader 100`.

### Go {: #go }

- Il codice Go gira come un unico programma: Provisa compila il tuo pacchetto nel suo host una volta per versione del codice, con il toolchain Go fissato (1.27.3). Un `go.mod` che chiede un Go più recente viene rifiutato.
- I tag vanno nel commento di documentazione, ciascuno su una riga a sé, e i tipi vengono dalla firma della funzione. Una funzione esportata viene offerta; un metodo o una funzione non esportata no.
- Una funzione riceve per primo un `context.Context` facoltativo, annullato quando la lettura si ferma, poi una struct dei suoi input, poi il contesto di lettura, un `provisa_services.ReadContext`. Ciascuno dei tre può essere omesso. Un campo puntatore degli input è un input facoltativo; ogni altro campo è obbligatorio.
- Un campo prende il nome che gli dà `encoding/json`: il suo tag `json`, altrimenti il suo nome Go.
- Un `@table` restituisce `[]T`, `([]T, error)`, `iter.Seq[T]` o `iter.Seq2[T, error]`. Un `@stream` restituisce `iter.Seq2[T, error]`; una riga prodotta con un errore chiude lo stream con quell'errore.
- Un tipo `string` con costanti proprie è un enum di quelle; `time.Time` è un timestamp.
- Un `@loader` riceve il contesto di lettura e restituisce `map[string][]T`, l'hash da ogni chiave ricevuta alle righe di quella chiave, con o senza errore. Go non ha un'unione di lista e mappa, quindi una lettura che non è di un join non fornisce chiavi, e le righe del loader sono quelle di ogni chiave a cui risponde.
- `@discover` non è offerto per Go: viene letto solo da un'origine di codice Python.

L'account valutato in Go:

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

La scheda SDK registra la funzione con `provisa.dev/sdk/go`, un modulo ordinario che il tuo `go.mod` richiede e che `go.sum` fissa. Una registrazione è un `var _ =` a livello di pacchetto il cui valore nomina una funzione esportata di primo livello del pacchetto; Provisa la legge come i tag che rappresenta, qualunque nome venga dato all'import:

| Registrazione | Tag |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| opzione `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| opzione di tabella `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| opzione di comando `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` è la struct degli input, `provisa.NoInputs` quando la funzione non ne ha, e `R` è la riga. Go non deduce nessuno dei due tramite i vincoli dell'SDK, quindi li scrivi tu.
- Il compilatore verifica la firma di una funzione `Table`, `Stream`, `OnStart`, `OnStop` o `Health` rispetto alle regole del suo tag. Un comando, una query, una trasformazione di colonne o una funzione di modifica può accettare qualsiasi parametro, quindi Provisa li verifica quando legge il codice.
- Gli argomenti di ogni opzione sono costanti. Vengono rifiutati, citando ciascuno, una registrazione che nomina una closure, un metodo o una variabile, un'opzione che non è una costante e una chiamata SDK fuori da una registrazione a livello di pacchetto.
- `provisa.TableRef[Row]` è una tabella che un comando o una query riceve. Un'origine con commenti di documentazione dichiara invece il proprio tipo generico `TableRef`; Provisa riconosce entrambi dal nome.
- Gli alias di colonna `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` e `Json` sono i tipi Go che nominano.
- `provisa.ReadContext` è il contesto di lettura che una forma SDK riceve, identico a `provisa_services.ReadContext`; Provisa accetta l'uno o l'altro.

### Rust {: #rust }

- Il codice Rust è una library crate. Provisa compila la tua crate nel suo host una volta per versione del codice, con il toolchain Rust fissato. Un `rust-version` più recente di quel toolchain viene rifiutato.
- I tag vanno nel commento di documentazione `///`, ciascuno su una riga a sé, e i tipi vengono dalla firma della funzione. Una `pub fn` alla radice della crate viene offerta; una funzione in un modulo, o non `pub`, no.
- Una funzione `@table` o `@stream` non riceve nulla, una struct dei suoi input, il suo contesto di lettura, oppure i suoi input e poi il suo contesto di lettura. Un campo `Option` è un input facoltativo; ogni altro campo è obbligatorio. Un comando riceve i suoi parametri per valore, mai in prestito.
- Il contesto di lettura è una struct che dichiari e chiami `ReadContext`, con i campi del [contesto di lettura](#read-context) che leggi. Provisa lo riconosce dal nome e gli fornisce il contesto che serde ne ricava.
- Un campo prende il nome che gli dà serde: `rename`, `rename_all`, `skip`, `flatten` e `default` vengono letti.
- Un `@table` restituisce un `Vec<T>` o un `impl Iterator<Item = T>`. Un `@stream` restituisce un iteratore; un elemento che è un `Result` chiude lo stream con il suo errore. Un `Result<T, E>` finale è il modo in cui una funzione fallisce.
- Un enum di varianti unitarie è un enum dei loro nomi. `DateTime` di chrono è un timestamp, `NaiveDate` una data, `Decimal` di rust_decimal un numerico e `Value` di serde_json un json.
- Una funzione non è né `async` né generica.
- Un `@loader` restituisce una mappa dall'hash di ogni chiave alle righe di quella chiave, un `HashMap<String, Vec<T>>` o un `BTreeMap`. Una lettura della tabella che non è di un join non fornisce chiavi, e Provisa prende le righe di ogni chiave a cui la funzione risponde.
- `@discover` viene letto solo da un'origine di codice Python.

L'account valutato in Rust:

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

La scheda SDK registra la funzione con la crate `provisa-sdk`, una normale dipendenza nel tuo `Cargo.toml` senza dipendenze proprie. Una registrazione è una macro invocata alla radice della crate, che nomina una `pub fn` alla radice della crate. Provisa la legge come i tag che rappresenta:

| Registrazione | Tag |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| opzione `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| opzione di comando `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| opzione di tabella `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa riconosce una registrazione dal suo percorso: `provisa_sdk::table!`, il nome che il tuo `Cargo.toml` dà alla dipendenza (`p = { package = "provisa-sdk", ... }` lo rende `p::table!`), un `use provisa_sdk as p;` alla radice, o un nome introdotto da un `use provisa_sdk::{table}` o `use provisa_sdk::*` alla radice. Il `use` proprio di un modulo non viene seguito.
- Il compilatore verifica la firma di una funzione `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` o `health!` rispetto alle regole del suo tag, e che ogni opzione sia una di quelle che la sua registrazione accetta. Il tuo `ReadContext` è un tuo tipo, quindi Provisa verifica che una funzione di lettura lo riceva dopo i suoi input quando legge il codice. Un comando, una query o una funzione di modifica può accettare qualsiasi parametro, quindi Provisa li verifica quando legge il codice.
- Il valore di ogni opzione è un letterale. Vengono rifiutati, citando ciascuno, una registrazione che nomina qualcosa di diverso da una funzione per nome, un'opzione che non è un letterale e una macro SDK invocata dentro un modulo o una funzione.
- Gli alias `Rows<T>`, `Batch<T>` e `Results<T>` sono `Vec<T>`, e `Stream<T>` è `Box<dyn Iterator<Item = T>>`. Gli alias di colonna `Text`, `BigInt`, `Double` e `Boolean` sono `String`, `i64`, `f64` e `bool`.
- L'SDK non ha `TableRef` né `ReadContext`: l'host decodifica ogni argomento e il contesto di lettura con serde, e l'SDK non ha dipendenze da serde. Dichiara il tuo tipo generico `TableRef` e il tuo `ReadContext`, come fa un'origine con commenti di documentazione; Provisa riconosce ciascuno dal nome.

## Distribuzione {: #deployment }

### Modalità dev e worker {: #workers }

Un'origine gira per impostazione predefinita sul server Provisa; questa è la modalità dev.

- Il tuo codice gira in un processo worker proprio, uno per origine e versione del suo codice in ogni processo Provisa, avviato alla prima chiamata.
- Un worker che va in crash fa fallire le chiamate in corso, citando l'origine e la funzione. La chiamata successiva ne avvia uno nuovo.
- Una chiamata viene annullata quando scade la scadenza della sua richiesta. Al worker viene detto di fermarla, e la richiesta in attesa viene rilasciata subito.

### Leggere una tabella {: #reading-a-table }

Il modo in cui una lettura raggiunge la tua funzione dipende da cos'altro legge:

- **Una lettura delle sole tabelle di un'origine di codice** va direttamente alla tua funzione. Nulla viene materializzato (landed). Provisa la chiama con gli input della lettura e il suo contesto di lettura, e applica l'intera istruzione alle righe che restituisce.
- **Una lettura che unisce altre tabelle** è del motore di federazione. La tabella di un'origine in modalità dev viene materializzata per esso. La tua funzione riceve gli input della lettura e un contesto vuoto, e restituisce l'intera tabella per quegli input, che viene conservata sotto quegli input per il TTL di cache della tabella.
- **La tabella di un'origine costruita** in un tale join viene letta dal vivo dal suo host remoto, che il motore collega come catalogo Postgres. L'host fornisce alla tua funzione il contesto di lettura della parte dell'istruzione che il motore gli invia. Viene invece materializzata quando la sua origine è replicata o con floor, quando la tabella è conservata in modo permanente, quando dichiara un TTL di landing superiore a 0, o su un motore che non può collegare un host.

In entrambi i casi visibilità, maschere e regole di riga si applicano alle righe, come per qualsiasi tabella. Passi gli argomenti come passi qualsiasi parametro di tabella: condizioni `_nf_` in SQL, argomenti di campo in GraphQL.

### Eseguire su un host remoto {: #running-on-a-remote-host }

Quando il tuo codice ha bisogno di una macchina diversa dal server, come una macchina con GPU o un host dentro un'altra rete, costruisci la sua immagine ed eseguila lì. L'origine gira allora in modalità costruita, e le sue tabelle, concessioni e lettori restano gli stessi.

**Costruisci l'immagine.**

- Salva prima l'origine in modalità dev, così il suo codice viene letto e fissato.
- In **Host remoto** nel suo modulo, scegli l'architettura (Linux x86-64 o ARM64) e la destinazione dell'immagine: uno dei registry di container della tua organizzazione (**Admin → Registry di container**), oppure un download.
- Provisa assembla l'immagine da sé, su una base minima, senza daemon Docker: il codice al suo hash fissato, le sue dipendenze installate per quella piattaforma dal suo lockfile attraverso i tuoi registry di pacchetti, il runtime fissato e il programma dell'host remoto. Nulla nell'immagine viene eseguito durante la costruzione.
- Il tag dell'immagine porta l'hash del codice e la versione di Provisa, e le sue etichette nominano il runtime, l'hash del codice e gli export.

**Eseguila.** Il modulo mostra un servizio compose per l'immagine. Carica prima un'immagine scaricata con `docker load -i <file>`. Il container resta in ascolto sulla 7443 e conserva la propria identità sul suo volume. Scegli la porta dell'host con `PROVISA_HOST_PORT`; il servizio non parte senza.

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

Al primo avvio il container stampa nel suo log una riga che inizia con `pairing code:`.

**Memoria e disco.** Il container risponde a ogni istruzione con un DuckDB incorporato, limitato da tre impostazioni: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` e `codesource.duckdb_spill_cap_mb`. Provisa le passa al container quando si abbina e a ogni chiamata, e il container conserva le ultime sul suo volume di stato, così è di nuovo limitato dopo un riavvio. Un'istruzione che ha bisogno di più memoria scarica sul volume di spill. Il limite regge solo se dimensioni quel volume secondo la quota della tua piattaforma. Un'istruzione che riempie il volume viene rifiutata, e il rifiuto nomina `codesource.duckdb_spill_cap_mb`. Un'origine in modalità dev esegue le sue istruzioni nel DuckDB di Provisa stesso, con la stessa memoria e gli stessi thread, e scarica nella directory dei dati senza limite.

**Collegala.**

- Nel modulo, inserisci l'host a cui Provisa raggiunge il container, la porta che hai pubblicato e il codice di abbinamento. Su una rete Docker condivisa o in Kubernetes, inserisci il nome del container o del Service e 7443, senza pubblicare nulla.
- Provisa si abbina al container tramite TLS reciproco. Il codice si usa una sola volta; da lì in poi ciascun lato accetta solo l'altro.
- Provisa verifica che il container esegua il codice dell'origine e offra i suoi export, poi porta l'origine in modalità costruita.
- Ogni processo Provisa mantiene le proprie 8 connessioni all'host, una per ogni chiamata eseguita contemporaneamente, e ricollega se l'host smette di rispondere. Finché non risponde, le letture delle tabelle dell'origine falliscono e nominano l'host.

**Se il codice cambia.**

- Un container che torna con altro codice viene rifiutato finché uno steward non rivede il codice e lo fissa di nuovo dal modulo.
- Per cambiare il codice stesso, riporta l'origine in dev, salva il nuovo codice e costruisci di nuovo.

### I servizi di Provisa {: #provisas-services }

Il tuo codice può importare un modulo che Provisa fornisce sempre sul server: `provisa_services` in Python e Go, `@provisa/services` in Node.js, Bun e Deno. Non serve installare nulla, e non è su alcun registry di pacchetti. Fuori da Provisa non esiste, quindi i tuoi test lo simulano con un mock.

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

In Go le chiamate hanno gli stessi nomi, con l'iniziale maiuscola (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), e ciascuna restituisce un `error` per ultimo. Ogni chiamata tranne `ps.LLM.BaseURL` riceve per primo un `context.Context`: dai alla tua funzione un `context.Context` iniziale e passalo avanti, perché è ciò che lega la chiamata alla richiesta che il tuo codice sta servendo. Il tuo `go.mod` non deve nominare il modulo. Per compilare fuori da Provisa, puntalo al tuo mock con un `replace provisa_services => ./mock`; sul server il modulo di Provisa prende il suo posto.

| Chiamata | Cosa fa |
|---|---|
| `secrets.get(name)` | Uno dei segreti dichiarati dell'origine, letto ora dal vault. Vedi [Segreti](#secrets). |
| `settings.get(name, default)`, `settings.all()` | Le impostazioni dell'origine, da **Impostazioni** nel suo modulo, che uno steward può cambiare senza cambiare il codice. Una impostazione mancante senza valore predefinito solleva un errore. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | La cache propria dell'origine, condivisa da tutti i suoi worker. Un valore è qualsiasi cosa JSON possa contenere, fino a 1 MB, conservato per `ttl` secondi o finché non viene sostituito. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | La collezione vettoriale propria dell'origine, per i suoi dati di riferimento. Un elemento ha un `id` e un `text` o un `vector`; un testo viene incorporato da uno dei modelli vettoriali della tua organizzazione. Non può cercare nelle tue tabelle governate, i cui dati raggiungono il codice solo come parametri. |
| `http.get(url)`, `http.post(url, ...)` | Un recupero che Provisa esegue per il codice, attraverso il proxy in uscita e le autorità di certificazione del deployment. L'host deve essere nella allow-list di egress, e ogni recupero viene registrato nel log di audit. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` in JavaScript) | Il servizio LLM di Provisa. Vedi [Chiamare un modello](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | La qualità dei dati di un set di dati (`domain.table` o il suo id di tabella) o di un prodotto dati, come la mostra il dominio meta al ruolo della richiesta che il tuo codice sta servendo. Per un set di dati: le tabelle di verifica che lo scandiscono, ciascuna con la sua descrizione, il contratto, il prodotto assegnato e l'ultima esecuzione (esito, ora e verifiche fallite), e i suoi profili con l'ultima esecuzione di ciascuno. Per un prodotto: le sue promesse, aspettative, verifiche dei partner e orfani. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Una riga di log, e un punto metrico chiamato `code_source.<name>`, associati alla richiesta che il tuo codice sta servendo. |

- Una chiamata che il servizio rifiuta solleva un `ServiceError` che nomina il servizio e ne spiega il motivo.
- I servizi rispondono al codice eseguito sul server Provisa. Su un host remoto ogni chiamata solleva un errore.

#### Segreti {: #secrets }

Una chiave per un'API a pagamento appartiene al vault della tua organizzazione, non al codice.

- In **Segreti** nel modulo dell'origine, scegli i segreti dell'organizzazione che il codice può leggere. In un file di configurazione, elencali nella mappatura dell'origine:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Un nome da solo è il segreto dell'organizzazione con quel nome. Per leggere invece una variabile d'ambiente del deployment, indica il riferimento: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- L'elenco rimanda al vault e non copia mai un valore, quindi una configurazione che nomina un segreto che nessuno ha ancora memorizzato si carica comunque.

Il tuo codice legge un segreto con `secrets.get(name)`, oppure direttamente da `$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` è l'unica variabile d'ambiente che il tuo codice riceve. La richiesta passa dallo stesso proxy di egress del resto del suo traffico, e il proxy risponde da sé; nient'altro di Provisa è raggiungibile in quel modo.
- L'indirizzo porta un token che solo il worker di questa origine possiede. Legge solo i nomi che l'origine elenca, e smette di funzionare quando il worker si ferma.
- Ogni lettura risolve il segreto nel vault in quel momento, quindi un segreto ruotato ha effetto alla lettura successiva.
- Un nome che l'origine non elenca viene rifiutato, come un segreto che non può essere risolto. Il rifiuto nomina il segreto, mai il suo valore.
- Ogni lettura viene registrata nel log di audit dell'organizzazione con l'origine, il nome e l'ora. Nessun valore viene mai scritto in un log.
- L'host su cui si trova l'API deve comunque essere nella allow-list di egress.

#### Chiamare un modello {: #calling-a-model }

Il tuo codice può chiamare un modello linguistico tramite Provisa invece di tenere una chiave del fornitore. `$PROVISA_SERVICES/llm/v1` è un endpoint compatibile con OpenAI, quindi funziona qualsiasi SDK OpenAI con l'URL di base puntato lì. L'indirizzo è la credenziale, quindi la chiave che l'SDK chiede può essere un testo qualsiasi.

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **Per ruolo.** Nomina un modello come `provisa:<role>` e ottieni il modello che la tua organizzazione assegna a quel ruolo in **Admin → Modelli AI**; segue quella scelta quando un amministratore la cambia. Puoi anche nominare un modello direttamente quando è assegnato a un ruolo.
- **Embedding.** `$PROVISA_SERVICES/llm/v1/embeddings` accetta qualsiasi modello vettoriale della tua organizzazione.
- Qualsiasi altro modello viene rifiutato.
- La chiamata esce attraverso i fornitori, gli endpoint e le chiavi della tua organizzazione, e ciò che invia passa prima dalle regole di oscuramento di Provisa.
- Lo streaming non è offerto. Invia `stream: false`, che è il valore predefinito.

## Protezioni {: #safeguards }

### Il sandbox {: #the-sandbox }

- Il tuo codice gira nel proprio processo worker, in un sandbox. Può leggere il proprio codice installato e nient'altro sul disco.
- Può raggiungere solo gli host nella allow-list di egress del deployment, attraverso un proxy che Provisa esegue, e mai le porte di Provisa stesso.
- Un host che non può fornire il sandbox rifiuta di avviare il worker e nomina ciò che manca; il codice non gira mai senza confinamento. Su Windows le origini di codice vengono rifiutate.
- Su un host remoto, la policy di rete del container è il confine di egress del codice. La allow-list di egress del server si applica alla modalità dev.

### Rifiuti {: #refusals }

Ciascuno di questi viene rifiutato, prima che il tuo codice giri dove possibile:

- Un tag sconosciuto o un tipo che Provisa non sa mappare, ogni problema di una funzione insieme.
- Una lettura che omette un parametro obbligatorio.
- Una funzione `@table` o `@stream` i cui parametri non sono `(inputs, context)`, e una dichiarazione `@loader` che non può accettare.
- Una scrittura su una tabella di codice senza comando legato, un update o un delete di una tabella senza chiave primaria, e due comandi che si adattano a una sola operazione senza un tag fra loro.
- Un pacchetto con dipendenze e senza lockfile.
- Una directory del server fuori da quelle consentite, o su un server con molte organizzazioni.
- Un host remoto che esegue codice diverso da quello a cui l'origine è fissata.
- Un segreto che l'origine non elenca, un modello non consentito, una chiamata di servizio a cui il servizio non risponde.

### Misurazione e limiti {: #metering }

- Ogni chiamata a un modello viene registrata per l'origine, con il modello, i suoi token e il suo costo alla voce del modello in **Prezzi dei modelli Polly**, e scritta nel log di audit dell'organizzazione.
- Per limitare ciò che un'origine spende, imposta **Limite mensile LLM** nel suo modulo, in USD. In un file di configurazione va nella mappatura:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Un'origine con un limite può chiamare solo modelli che hanno un prezzo lì.
- Quando la sua spesa del mese (UTC) raggiunge il limite, le sue chiamate vengono rifiutate fino al cambio di mese. Le chiamate già in corso quando il limite viene raggiunto terminano comunque, quindi il mese può chiudersi leggermente sopra il limite.

### Governance sui risultati {: #governance }

- Le righe della tua funzione vengono verificate rispetto alle colonne della tabella.
- Visibilità, maschere e regole di riga si applicano poi a esse per ogni lettore, come per qualsiasi tabella.
- Il tuo codice vede i dati di una tabella governata solo come i parametri che una lettura gli fornisce.

### Tracciamento {: #tracing }

- Ogni chiamata al tuo codice viene tracciata come parte della richiesta che l'ha attivata: la funzione, il suo tipo, quanti argomenti ha ricevuto (mai i loro valori), le righe e i batch restituiti, la sua durata e la CPU del worker.
- Ogni chiamata di servizio viene tracciata allo stesso modo.
- Al livello di dettaglio normale queste informazioni sono sullo span della richiesta; al livello debug ogni chiamata è uno span a sé.
- Se il tuo codice usa OpenTelemetry, i suoi span entrano nella stessa traccia.

## Riferimento dei linguaggi {: #language-reference }

Il riferimento di ogni linguaggio elenca ogni annotazione, decorator, macro e tipo che i suoi resolver possono usare, con un esempio.

### Riferimento Python {: #python-reference }

Un resolver Python è un modulo le cui funzioni portano tag nella docstring. Non importare nulla di Provisa, a meno che tu voglia il contesto di lettura, `TableRef` o l'SDK opzionale.

#### Tag {: #tags }

Scrivi ogni tag su una riga a sé dentro la docstring della funzione, oppure usa il decorator di `provisa_sdk`, che aggiunge la stessa riga alla docstring al posto tuo.

**`@table`**

La funzione restituisce le righe di una tabella come qualsiasi iterabile: una lista, un generatore o un iterabile asincrono. Le colonne vengono dai campi del tipo restituito.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

Un `@table` la cui tabella viene registrata con i tag `a`, `b` e `c` (vedi [Tag su una tabella](#table-tags)).

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

Marca una funzione `@table` come loader a lotti. Provisa la chiama una volta per lotto di chiavi di join e passa le chiavi nel contesto di lettura. Con `@loader N`, ogni lotto contiene al massimo `N` chiavi.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

La funzione è un generatore. Ogni riga viene consegnata appena prodotta, sulle superfici che servono sottoscrizioni.

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

La funzione viene eseguita come mutation.

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Lega un comando a un tipo di scrittura SQL su `TABLE`. Usalo quando due comandi si adattano alla stessa firma di scrittura e Provisa deve sapere quale è quale.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

Un comando il cui tipo è `query`. Usato per i resolver di codice e per i comandi che restituiscono righe.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

Una trasformazione di colonne a lotti. Ogni parametro è una colonna di input, una lista di valori nell'ordine delle righe, e la funzione restituisce un oggetto di risultato per riga di input.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Marca la funzione che mantiene aggiornata in modo incrementale la tabella materializzata di un resolver di codice. Ogni argomento va su una propria riga di tag.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

Chiamata una volta quando il codice parte. Non riceve nulla, oppure una mappa dei valori di configurazione dell'origine.

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

Chiamata una volta quando il codice si ferma. Non riceve nulla.

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

Restituisce lo stato del codice come testo. Chiamata periodicamente per controllare il worker.

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

Dichiara un valore di configurazione di cui il codice ha bisogno. Chi aggiunge l'origine lo compila. Impila un tag per ogni valore. Con `:secret`, il valore viene trattato come una credenziale e non viene mai mostrato nell'interfaccia.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

Una singola funzione il cui valore restituito, un `provisa_services.Discovered`, genera tabelle, query e comandi al momento della lettura. Gli elementi generati condividono una funzione gestore per tipo.

L'SDK non ha un decorator `@discover`: scrivilo nella docstring. `@discover` è disponibile solo in Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Tipi dei parametri {: #parameter-types }

| Parametro | Tipo | Note |
|---|---|---|
| Input | Dataclass, `TypedDict`, `NamedTuple`, modello Pydantic o qualsiasi classe con campi annotati | Ogni campo è un parametro della tabella. Un campo senza valore predefinito è obbligatorio. |
| Contesto di lettura | `provisa_services.ReadContext` | Porta `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argomento tabella | `provisa_services.TableRef[Row]` | Solo per `@command` e `@query`. I campi del tipo di riga dichiarano le colonne di input. |

#### Tipi di colonna {: #column-types }

| Tipo Python | Tipo di colonna |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (solo campo singolo) | json |

#### Alias dei tipi di risultato {: #result-type-aliases }

Provengono da `provisa_sdk`; ciascuno è un alias del suo equivalente Python standard.

| Alias | Si espande in | Uso |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | Tipo restituito di `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | Tipo restituito asincrono di `@table` |
| `Stream[R]` | `Iterator[R]` | Tipo restituito di `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | Tipo restituito asincrono di `@stream` |
| `Batch[T]` | `list[T]` | Tipo di parametro di `@columns` |
| `Results[R]` | `list[R]` | Tipo restituito di `@columns` |

---

### Riferimento Node {: #node-reference }

Un resolver Node è un bundle TypeScript. I tag vanno nei commenti JSDoc; i tipi vengono da TypeScript. Il pacchetto opzionale `@provisa/sdk` avvolge ogni funzione con un tipo marcato, così il tuo type checker può verificarla rispetto alle regole del suo tag prima che Provisa legga il codice.

#### Tag {: #tags-1 }

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` equivale a `@loader 50`.

**`@stream`**

La funzione è un generatore asincrono.

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Scrivi ogni riga nel commento JSDoc. Nessun wrapper SDK.

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

La funzione non riceve nulla, oppure i valori di configurazione: i valori che i suoi tag `@requires` nominano.

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

Node legge ogni tag che legge Python tranne `@discover`, che viene letto solo da un'origine di codice Python.

#### Tipi dei parametri {: #parameter-types-1 }

| Parametro | Tipo | Note |
|---|---|---|
| Input | Qualsiasi interfaccia o alias di tipo TypeScript | Ogni proprietà è un parametro della tabella. Una proprietà facoltativa (`?`) o con un valore predefinito può essere omessa. |
| Contesto di lettura | `ReadContext` da `@provisa/services` | Porta `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argomento tabella | `TableRef<Row>` da `@provisa/services` | Solo per `@command` e `@query`. |

#### Alias dei tipi di colonna {: #column-type-aliases }

Provengono da `@provisa/sdk`; ciascuno è un alias del suo equivalente TypeScript.

| Alias | Tipo TypeScript | Tipo di colonna |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Alias dei tipi di risultato {: #result-type-aliases-1 }

| Alias | Si espande in | Uso |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | Tipo restituito di `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | Tipo restituito asincrono di `@table` |
| `Batch<T>` | `T[]` | Tipo di parametro di `@columns` |

---

### Riferimento Go {: #go-reference }

Un resolver Go è un pacchetto. I tag vanno nel commento di documentazione; i tipi vengono dalla firma della funzione. Le funzioni esportate di primo livello vengono offerte; i metodi e le funzioni non esportate no. Il modulo opzionale `provisa.dev/sdk/go` registra le funzioni con i loro tag, così il compilatore può verificare le firme in fase di build.

Una funzione che riceve un `provisa_services.ReadContext` (o il `provisa.ReadContext` dell'SDK) dopo la sua struct degli input riceve il contesto di lettura. Go non offre `@discover`.

#### Tag {: #tags-2 }

**`@table`**

Una funzione `@table` riceve per primo un `context.Context` facoltativo, poi la sua struct degli input e il suo contesto di lettura, ciascuno omesso o no; restituisce `[]T`, `([]T, error)`, `iter.Seq[T]` o `iter.Seq2[T, error]`.

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

Un `@table` la cui tabella viene registrata con i tag `a`, `b` e `c` (vedi [Tag su una tabella](#table-tags)).

=== "Doc comment"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

Un `@loader` è un `@table` che riceve il contesto di lettura, i cui `Keys` sono le chiavi del join, l'hash di ogni chiave verso i suoi input. Restituisce `map[string][]T`, ogni hash verso le righe di quella chiave. Con `@loader N`, ogni lotto contiene al massimo `N` chiavi.

=== "Doc comment"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

Una funzione `@stream` restituisce `iter.Seq2[T, error]`. Un elemento prodotto con un errore non nil chiude lo stream.

=== "Doc comment"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Doc comment"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` e `@delete` si scrivono allo stesso modo, con `provisa.Update` e `provisa.Delete`.

=== "Doc comment"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Doc comment"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Doc comment"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Doc comment"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Non offerto per Go: `@discover` viene letto solo da un'origine di codice Python, e una funzione Go marcata con esso viene rifiutata per nome.

#### Nomi dei campi {: #field-naming }

I campi prendono il nome che dà loro `encoding/json`: il tag di struct `json`, oppure il nome del campo Go quando non c'è. Un tipo `string` con costanti nominate è un enum di quei valori. `time.Time` è un timestamp.

#### Alias dei tipi di colonna {: #column-type-aliases-1 }

Provengono da `provisa.dev/sdk/go`.

| Alias | Tipo Go | Tipo di colonna |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Tipi speciali {: #special-types }

`provisa.NoInputs` sta per `I` quando una funzione `Table` o `Stream` non riceve una struct di input. `provisa_services.ReadContext`, o `provisa.ReadContext` in una forma SDK, è il contesto di lettura. `provisa.TableRef[Row]` è il tipo per un argomento tabella governato; un'origine con commenti di documentazione dichiara invece il proprio tipo generico `TableRef`, che Provisa riconosce anch'esso dal nome.

---

### Riferimento Rust {: #rust-reference }

Un resolver Rust è una library crate. I tag vanno nei commenti di documentazione `///`; i tipi vengono dalla firma della funzione. Vengono offerti solo gli elementi `pub fn` alla radice della crate. La crate opzionale `provisa-sdk` registra le funzioni con i loro tag come costanti in fase di compilazione, e il compilatore verifica che ogni funzione rispetti la forma del suo tag.

Le funzioni Rust non sono né `async` né generiche. Rust legge ogni tag che legge Python tranne `@discover`, che viene letto solo da un'origine di codice Python.

#### Tag {: #tags-3 }

Scrivi ogni tag su una riga a sé del commento di documentazione della funzione, oppure registra la funzione con una macro SDK alla radice della crate.

**`@table`**

La funzione restituisce le righe di una tabella: un `Vec<T>`, un `impl Iterator<Item = T>`, o uno dei due dentro un `Result`. Non riceve nulla, la sua struct degli input, il suo contesto di lettura, oppure la sua struct degli input e poi il suo contesto di lettura.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

Marca una funzione `@table` come loader a lotti. Provisa la chiama una volta per lotto di chiavi di join e passa le chiavi nel campo `keys` del contesto di lettura, l'hash di ogni chiave verso la chiave. Con `@loader N`, ogni lotto contiene al massimo `N` chiavi.

Un loader Rust restituisce una mappa dall'hash di ogni chiave alle righe di quella chiave, un `HashMap<String, Vec<T>>` o un `BTreeMap`. Una lettura della tabella che non è di un join non fornisce chiavi; la funzione risponde ai propri input sotto una chiave qualsiasi, e Provisa prende le righe di ogni chiave.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

La funzione restituisce un iteratore, e ogni riga viene consegnata appena prodotta, sulle superfici che servono sottoscrizioni. Un elemento `Result<T, E>` chiude lo stream con il suo errore. Riceve ciò che riceve una funzione `@table`.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

Un comando riceve i suoi parametri per valore, ciascuno decodificato con serde. Un `Result` finale è il modo in cui fallisce.

=== "Doc comment"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Lega un `@command` a una tabella del codice come insert, update o delete di quella tabella.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

Un comando il cui tipo è una query. Un parametro di tipo `TableRef<Row>` riceve una tabella governata, le cui colonne sono i campi di `Row`. Dichiara `TableRef` nella tua crate; Provisa lo riconosce dal nome.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

Una trasformazione di colonne a lotti: ogni parametro contiene i valori di una colonna di input, un `Vec`, e il risultato contiene una riga per riga di input.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

La funzione che mantiene aggiornata la tabella materializzata `T`, dato il cursore della sua ultima esecuzione. Ogni argomento va su una propria riga `@change`.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

Chiamata una volta quando il codice parte, con nulla oppure con i valori di configurazione come un'unica mappa da nome a valore.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

Chiamata una volta quando il codice si ferma. Non riceve nulla.

=== "Doc comment"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

Restituisce lo stato del codice come testo. `ok` o `healthy` indica integrità; qualsiasi altro testo dice cosa non va.

=== "Doc comment"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

Dichiara un valore di configurazione di cui il codice ha bisogno, o un segreto. Nell'SDK, `requires` e `secret` sono opzioni di qualsiasi registrazione tranne `on_stop!` e `health!`.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### Tipi dei parametri {: #parameter-types-2 }

| Parametro | Tipo | Note |
|---|---|---|
| Input | Una struct che deriva `Deserialize` | Per `@table` e `@stream`. Ogni campo è un parametro della tabella; un campo `Option` è facoltativo. |
| Contesto di lettura | Una struct che il codice dichiara e chiama `ReadContext` | Per `@table` e `@stream`, dopo gli input. Dichiara i campi che leggi tra `filters`, `order_by`, `limit`, `columns` e `keys`. |
| Argomento tabella | Una struct generica che il codice dichiara e chiama `TableRef<Row>` | Solo per `@command` e `@query`. I campi del tipo di riga dichiarano le colonne di input. |
| Parametro di comando | Qualsiasi tipo che serde decodifica, ricevuto per valore | Mai in prestito. |

#### Nomi dei campi {: #field-naming-1 }

I campi prendono il nome che dà loro serde: `rename`, `rename_all`, `skip`, `flatten` e `default` vengono tutti letti. Un enum di varianti unitarie diventa un enum dei nomi delle sue varianti (o dei loro valori `rename`).

#### Alias dei tipi di colonna {: #column-type-aliases-2 }

Provengono da `provisa-sdk`.

| Alias | Tipo Rust | Tipo di colonna |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Per le colonne timestamp, date, numeric e json: usa direttamente `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` e `serde_json::Value`.

#### Alias dei tipi di risultato e di stream {: #result-and-stream-type-aliases }

| Alias | Si espande in | Uso |
|---|---|---|
| `Rows<T>` | `Vec<T>` | Tipo restituito di `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | Tipo restituito di `@stream` |
| `Batch<T>` | `Vec<T>` | Tipo di parametro di `@columns` |
| `Results<T>` | `Vec<T>` | Tipo restituito di `@columns` |

L'SDK non ha dipendenze da serde, quindi non dichiara né `TableRef` né `ReadContext`. Dichiara ciascuno nella tua crate; Provisa li riconosce dal nome.

---

### Riferimento Spark {: #spark-reference }

Un'origine Spark non ha script. È una connessione a un cluster, e ciò che il cluster contiene viene servito dal suo catalogo. La logica che il cluster non contiene è un'ordinaria origine di codice Python: le sue funzioni aprono la sessione di un'origine Spark per nome dell'origine ed eseguono sul cluster di quell'origine.

L'origine di codice Python richiede il client Spark Connect tra le proprie dipendenze: `pyspark-client`, alla versione di Spark del cluster. PyPI lo offre solo come sdist, e un'origine di codice installa solo wheel, quindi distribuisci la sua wheel con il codice, indicata per percorso e hash nel `requirements.txt` del codice, oppure servi la wheel dall'indice di pacchetti dell'organizzazione. Il worker raggiunge il cluster attraverso il suo proxy di egress, quindi l'host del cluster deve essere nella allow-list di egress ([il sandbox](#the-sandbox)), come per qualsiasi indirizzo che il codice chiama.

#### Aprire una sessione {: #opening-a-session }

`provisa_services.spark.session(name)` restituisce una `SparkSession` sul cluster dell'origine Spark `name`: il cluster proprio dell'origine, o il cluster Spark predefinito dell'organizzazione quando l'origine non ne nomina nessuno, con la sua credenziale memorizzata. Provisa registra ogni sessione aperta nel log di audit dell'organizzazione.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### Tabelle governate sul cluster {: #governed-tables-on-the-cluster }

Un `@query` può ricevere tabelle governate di Provisa come parametri `TableRef`. `provisa_services.spark.dataframe(session, table)` legge la tabella tramite Arrow Flight SQL come il ruolo chiamante e passa le sue righe alla sessione come `DataFrame`, così il cluster vede solo le righe e le colonne che quel ruolo può leggere.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### Chiamate {: #calls }

| Chiamata | Cosa ti dà |
|---|---|
| `provisa_services.spark.session(name)` | Una `SparkSession` sul cluster dell'origine Spark `name`, con la sua credenziale memorizzata. |
| `provisa_services.spark.dataframe(session, table)` | Un argomento `TableRef` governato come `DataFrame` su quella sessione, letto tramite Arrow Flight SQL come il ruolo chiamante. |

#### Tipi di colonna {: #column-types-1 }

Si applicano le stesse mappature di tipi Python di qualsiasi resolver Python. Vedi la tabella dei tipi di colonna nel [riferimento Python](#python-reference).

