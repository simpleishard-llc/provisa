<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# Modellazione dei dati (Entities e Facts) {: #data-modeling-entities-facts }

Provisa vi dà due primitive dichiarative, `entity` e `fact`, che coprono i mattoni di cui è fatto ogni schema a stella e ogni Data Vault. Dichiarate la specifica, e Provisa la traduce esattamente nelle definizioni di viste materializzate, bitemporali e di relazioni che altrimenti scrivereste a mano.

## Cosa sono le entity e i fact {: #what-entities-and-facts-are }

Una **entity** è una proiezione con chiave, deduplicata e opzionalmente storicizzata, di una
relazione di origine. Si assegna un nome, la si punta a un'origine, si dichiara la chiave
dell'entity e gli attributi da portare, e si sceglie una modalità di storicizzazione (history).
Provisa scrive l'SQL della vista e registra la MV (vista materializzata). Quando la history è
abilitata, la MV è bitemporale.
Dichiara allora la chiave dell'entity come `business_key` insieme alle colonne di tempo di validità e di registrazione indicate.

Un **fatto** è un join sulle chiavi delle entità, ridotto a una granularità dichiarata, con misure aggregate. Provisa scrive una query di MV aggregata (`GROUP BY` granularità + colonne FK) e registra una relazione per ogni collegamento di dimensione dichiarato. Un fatto senza misure è un puro insieme di chiavi, il pattern link di Data Vault.

Entrambi i costrutti sono IR. Le definizioni generate passano da un motore all'altro senza rimodellare: che siano materializzate in Oracle o Databricks o lasciate virtuali su un motore MPP.

## Modalità di history {: #history-modes }

Su una entity sono disponibili tre modalità:

| Modalità | Significato |
| --- | --- |
| `none` | Solo stato corrente. Nessuna history. |
| `scd2` | Traccia ogni modifica, con chiave sulla chiave dell'entity. |
| `snapshot` | Traccia ogni aggiornamento, con chiave sulla chiave dell'entity. |

`scd2` e `snapshot` conservano entrambe ogni versione, e Provisa sceglie come memorizzarle. Ognuna richiede una colonna di tempo di validità e una di tempo di registrazione (`validTime`, `recordedTime`): la data che l'azienda dà al record, e quando questa versione è stata inserita o modificata. [Viste con cronologia](configuration.md#views-with-history-time-travel) spiega i due tempi.

I fatti non hanno una propria modalità di storico; la loro copertura nel tempo viene dallo storico delle entità sottostanti.

## Misure e aggregazioni {: #measures-and-aggregations }

Le misure si dichiarano come coppie `column:agg`. Aggregazioni supportate:

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

L'aggregazione predefinita è `sum`.

## Esempio pratico: entity Customer + fact Sales {: #worked-example-customer-entity-sales-fact }

### Le tabelle di origine {: #the-source-tables }

- `raw.customers`: id, name, region, tier, effective_date, updated_at
- `raw.orders`: order_id, customer_id, amount, quantity

### Registrare l'entity Customer {: #register-the-customer-entity }

=== "Admin UI"

    1. Aprire **Tables** e fare clic su **+ Model**.
    2. Scegliere **Entity (dimension)**.
    3. Compilare il modulo:
       - **Name:** `Customer`
       - **Source relation:** `raw.customers`
       - **Domain:** *(il proprio dominio)*
       - **Business key:** `id`
       - **Attributes:** `name, region, tier`
       - **Keep history:** `Bitemporal`
       - **Valid time:** `effective_date`
       - **Recorded time:** `updated_at`
    4. Fare clic su **Create**.

=== "GraphQL API"

    ```graphql
    mutation {
      registerEntity(input: {
        name: "Customer"
        source: "raw.customers"
        domainId: "sales"
        key: ["id"]
        attributes: ["name", "region", "tier"]
        history: "scd2"
        validTime: "effective_date"
        recordedTime: "updated_at"
      }) {
        success
        message
      }
    }
    ```

Provisa genera e registra questa MV bitemporale:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### Registrare il fact Sales {: #register-the-sales-fact }

=== "Admin UI"

    1. Fare di nuovo clic su **+ Model**.
    2. Scegliere **Fact**.
    3. Compilare il modulo:
       - **Name:** `Sales`
       - **Source relation:** `raw.orders`
       - **Domain:** *(il proprio dominio)*
       - **Grain:** `order_id`
       - **Measures:** `amount:sum, quantity:sum`
       - **Dimensions:** `Customer:customer_id`
    4. Fare clic su **Create**.

=== "GraphQL API"

    ```graphql
    mutation {
      registerFact(input: {
        name: "Sales"
        source: "raw.orders"
        domainId: "sales"
        grain: ["order_id"]
        measures: [
          { column: "amount", agg: "sum" }
          { column: "quantity", agg: "sum" }
        ]
        dimensions: [
          { entity: "Customer", via: "customer_id" }
        ]
      }) {
        success
        message
      }
    }
    ```

Provisa genera e registra:

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

In più, viene registrata una relazione: `Sales.customer_id → Customer` (cardinalità:
many-to-one).

## Il modulo Model (Admin UI) {: #the-model-form-admin-ui }

Il pulsante **+ Model** compare nella pagina **Tables** (tooltip: "Model an entity or fact
(star schema / Data Vault)"). Fate clic per aprire il modulo entity/fact. La freccia accanto apre un menu
con tre voci:

| Voce di menu | Apre |
| --- | --- |
| **Entity/Fact** | Il modulo entity/fact, lo stesso che si apre facendo clic su **+ Model** |
| **Star Schema** | La [procedura guidata dello star schema](#the-modeling-wizards) |
| **Data Vault** | La [procedura guidata del Data Vault](#the-modeling-wizards) |

Ognuna si apre nel pannello di dettaglio accanto all'elenco delle tabelle.

Un controllo segmentato in cima al modulo entity/fact alterna tra **Entity (dimension)** e
**Fact**.

### Campi Entity {: #entity-fields }

| Campo | Obbligatorio | Note |
| --- | --- | --- |
| Name | sì | Il nome della MV nel catalogo |
| Source relation | sì | Relazione in notazione puntata, es. `raw.customers` |
| Domain | sì | Dominio a cui appartiene la MV |
| Entity key | sì | Colonna/e chiave separate da virgole, es. `id` |
| Attributes | no | Colonne di attributi separate da virgole, es. `name, region, tier` |
| Keep history (Time Travel) | no | `Off` o `Bitemporal`; il valore predefinito è `Off` |
| Valid time | con history | La colonna con la data che l'azienda dà al record |
| Recorded time | con history | La colonna con il momento in cui questa versione è stata inserita o modificata |

### Campi Fact {: #fact-fields }

| Campo | Obbligatorio | Note |
| --- | --- | --- |
| Name | sì | Il nome della MV nel catalogo |
| Source relation | sì | Relazione in notazione puntata, es. `raw.orders` |
| Domain | sì | Dominio a cui appartiene la MV |
| Grain | sì | Colonna/e di grain separate da virgole, es. `order_id` |
| Measures | no | Coppie `col:agg` separate da virgole, es. `amount:sum, quantity:sum` |
| Dimensions | no | Coppie `Entity:fk_column` separate da virgole, es. `Customer:customer_id` |

Quando `agg` viene omesso in una misura (`amount` invece di `amount:sum`), il valore
predefinito è `sum`.

## Le procedure guidate di modellazione {: #the-modeling-wizards }

Se ragionate in star schema o Data Vault, non dovete tradurre voi il vostro progetto in entity
e fact. Le voci **Star Schema** e **Data Vault** del menu **+ Model** aprono ciascuna una
procedura guidata che pone le sue domande con le parole di quel metodo. Poi crea le entity, i fact
e le relazioni che le risposte richiedono. Le procedure guidate creano le tabelle attraverso lo stesso
abbassamento `registerEntity` e `registerFact` del modulo, quindi ciò che producono sono normali entity e fact.

Un passo non completo dice che cosa gli manca ancora. Scegliete il dominio al primo passo.
Ogni tabella che la procedura crea vi viene registrata.

### Procedura guidata dello star schema {: #star-schema-wizard }

| Passo | Che cosa chiede |
| --- | --- |
| Business process | Il processo che il fact registra (nomina la tabella dei fatti), la tabella registrata in cui sono registrati i suoi eventi e il tipo di fact: transazione, snapshot periodico o snapshot cumulativo |
| Grain | Che cosa rappresenta una riga del fact, a parole e come colonna/e che la identificano |
| Dimensions | Per ogni dimensione: il suo nome, la colonna del fact che la richiama, e una dimensione esistente da condividere (una dimensione conforme) oppure la propria tabella, chiave e attributi. Come gestisce il cambiamento: type 1 (sovrascrive), type 2 (conserva ogni versione) o snapshot. Type 2 e snapshot richiedono una colonna di tempo di validità e una di tempo di registrazione |
| Measures | Le colonne numeriche, ciascuna con la sua aggregazione e se è additiva, semi-additiva o non additiva |

Ogni nuova dimensione diventa un'entity con chiave sulla sua business key, con history `scd2` o
`snapshot` per type 2 o snapshot. Il fact diventa un fact al grain dichiarato, con un legame di
dimensione verso ciascuna dimensione.

### Procedura guidata del Data Vault {: #data-vault-wizard }

| Passo | Che cosa chiede |
| --- | --- |
| Hub e business key | Per ogni concetto di business centrale: il suo nome, la sorgente del record da cui viene caricato, la sua business key e una tabella same-as facoltativa che associa una chiave master a un duplicato |
| Link | Per ogni unità di lavoro: la tabella link, i due o più hub che mette in relazione con la colonna chiave di ciascun hub, e se la relazione può terminare |
| Satelliti | Per ogni satellite: l'hub o il link che descrive, la sua tabella, la colonna/e che contengono la chiave di quell'hub o link, i suoi attributi, perché sono raggruppati (sorgente, velocità di cambiamento o sensibilità) e una chiave multi-attiva facoltativa. La profondità della history (ogni versione, o solo i valori correnti) vale per tutti i satelliti |
| Business vault | Regole facoltative che derivano valori dal raw vault, come `lifetime value = sum of order totals` |

In che cosa si trasforma ogni risposta:

| Artefatto Data Vault | Creato come |
| --- | --- |
| Hub | Un'entity con chiave sulla business key, senza history |
| Link same-as | Un fact senza misure, che mette in relazione l'hub con se stesso |
| Link | Un fact senza misure il cui grain sono le chiavi partecipanti, in relazione con ciascun hub |
| Satellite di effettività (un link che può terminare) | Un'entity con chiave sulle chiavi del link, con tempo di validità e di registrazione, in relazione con il suo link |
| Satellite | Un'entity con chiave sulla business key del suo hub (più la sua chiave multi-attiva, se c'è), in relazione con il suo hub |
| Satellite di link | Un'entity con chiave sulle chiavi del link, in relazione con il suo link |
| Regola del business vault | Non creata. Viene scritta nella descrizione della tabella da cui deriva, perché la costruiate come vista |

Ogni satellite e satellite di effettività è in relazione molti-a-uno con il suo hub o link, così una
query può passare da un hub alla sua history descrittiva. Con **Every version** scelto, i satelliti
mantengono la history `scd2` e richiedono colonne di tempo di validità e di registrazione.

### Revisione e creazione {: #review-and-create }

Prima che venga creato qualsiasi cosa, l'ultimo passo mostra in che cosa si trasforma ogni risposta in Provisa. Ogni tabella
è elencata come entity o fact con la sua chiave o il suo grain, la history, le misure, le relazioni e una bozza di
descrizione. Il suo nome è precompilato con la convenzione del metodo, e potete modificarlo lì.

| Metodo | Prefissi |
| --- | --- |
| Star schema | `dim_`, `fact_` |
| Data Vault | `hub_`, `lnk_`, `sat_` |

Per esempio, un hub per il concetto "Customer" viene proposto come `hub_customer`, e un satellite di
effettività di un link "places order" come `sat_places_order_effectivity`. Cancellate il prefisso se
le persone che interrogano le tabelle non devono vederlo.

**Create** registra prima le entity, poi i fact, poi le relazioni. Il primo rifiuto
la ferma. Le tabelle già create restano create, e il risultato elenca ogni tabella come creata, rifiutata
(con il motivo) o non creata.

La procedura guidata si limita a creare. Non modifica né rigenera mai ciò che ha prodotto. Cambiate quelle tabelle in
**Registered Tables** o nel modulo entity/fact, e rivedete lì le loro bozze di descrizione.

## L'API GraphQL {: #the-graphql-api }

Entrambe le mutation risiedono nello schema di amministrazione.

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

Campi di `EntityInput`:

| Campo | Tipo | Predefinito | Descrizione |
| --- | --- | --- | --- |
| `name` | String | — | Nome di catalogo per la MV dell'entity |
| `source` | String | — | Relazione di origine (`schema.table` o tra virgolette) |
| `domainId` | String | — | Id del dominio |
| `key` | [String] | — | Colonna/e chiave dell'entity |
| `attributes` | [String] | `[]` | Colonne di attributi da proiettare |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | Colonna del tempo di validità; obbligatoria quando `history` non è `"none"` |
| `recordedTime` | String | `null` | Colonna del tempo di registrazione; obbligatoria quando `history` non è `"none"` |
| `visibleTo` | [String] | `["public"]` | Elenco di visibilità per ruolo |
| `description` | String | `null` | Descrizione della tabella registrata |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

Campi di `FactInput`:

| Campo | Tipo | Predefinito | Descrizione |
| --- | --- | --- | --- |
| `name` | String | — | Nome di catalogo per la MV del fact |
| `source` | String | — | Relazione di origine |
| `domainId` | String | — | Id del dominio |
| `grain` | [String] | — | Colonna/e di grain per la GROUP BY |
| `measures` | [MeasureInput] | `[]` | Coppie `{ column, agg }` |
| `dimensions` | [DimRefInput] | `[]` | Coppie `{ entity, via }` |
| `visibleTo` | [String] | `["public"]` | Elenco di visibilità per ruolo |
| `description` | String | `null` | Descrizione della tabella registrata |

`MeasureInput`: `{ column: String, agg: String }`; agg è `"sum"` per impostazione predefinita.

`DimRefInput`: `{ entity: String, via: String }`; `entity` è il nome dell'entity referenziata; `via` è la colonna FK sull'origine del fact.

In caso di successo, `registerFact` restituisce un messaggio nella forma:
`Fact 'Sales' registered with 1 dimension link(s)`.

## Star schema di Kimball e Data Vault {: #kimball-star-schema-and-data-vault }

Nessuno dei due pattern richiede strumenti separati. Le stesse due primitive si compongono per
formare entrambi.

Le [procedure guidate di modellazione](#the-modeling-wizards) costruiscono l'uno o l'altro da domande poste nei termini propri del metodo. Gli esempi qui sotto mostrano le primitive sottostanti, scritte a mano.

### Star schema di Kimball {: #kimball-star-schema }

Questo percorso costruisce una stella a tre dimensioni. Due tabelle di origine sono nuove:

- `raw.products`: `product_id`, `name`, `category`, `list_price`
- `raw.date_spine`: `date_key`, `year`, `quarter`, `month`

Anche `raw.orders` acquisisce qui le colonne `product_id` e `order_date`.

#### Scegliere il tipo di SCD {: #choosing-scd-type }

La modalità di history è l'unico parametro che distingue SCD Type 1 da Type 2:

| Tipo SCD | Modalità di history | Effetto |
| --- | --- | --- |
| Type 1 (solo corrente) | `none` | La MV viene ricostruita a ogni aggiornamento; nessuna history delle righe |
| Type 2 (versionato) | `scd2` | MV bitemporale; ogni modifica aggiunge una nuova versione, con chiave sulla chiave dell'entity |

Usate `scd2` quando le query a valle devono unire una dimensione com'era al momento della transazione, come il livello di un cliente al momento dell'acquisto invece di quello attuale. Usate `none` per tabelle di lookup stabili. Un asse delle date non cambia mai, e un catalogo prodotti in cui conta solo il prezzo attuale può essere ricostruito a ogni aggiornamento.

#### Decisione del grain {: #grain-decision }

La granularità è il livello di dettaglio più basso a cui il fatto risponde. `order_id` dà una riga per ordine e conserva la possibilità di contare gli ordini distinti e di unire qualsiasi dimensione a livello di ordine. Una granularità più grossa, per esempio `["customer_id", "order_date"]`, preaggrega tra ordini e perde quel dettaglio per sempre. Dichiarate la granularità più fine che serve al business; le aggregazioni più grossolane sono economiche da ricavare dopo.

#### Registrare le dimensioni {: #register-the-dimensions }

**Customer** (SCD Type 2, perché le modifiche del tier devono essere preservate):

```graphql
mutation {
  registerEntity(input: {
    name: "Customer"
    source: "raw.customers"
    domainId: "sales"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Genera una MV bitemporale con chiave su `id`:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product** (SCD Type 1, perché serve solo il catalogo corrente):

```graphql
mutation {
  registerEntity(input: {
    name: "Product"
    source: "raw.products"
    domainId: "sales"
    key: ["product_id"]
    attributes: ["name", "category", "list_price"]
    history: "none"
  }) { success message }
}
```

Genera una MV ordinaria ricostruita a ogni aggiornamento:

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim** (nessuna history, perché una data è immutabile):

```graphql
mutation {
  registerEntity(input: {
    name: "DateDim"
    source: "raw.date_spine"
    domainId: "sales"
    key: ["date_key"]
    attributes: ["year", "quarter", "month"]
    history: "none"
  }) { success message }
}
```

Genera:

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### Registrare il fact Sales su tre dimensioni {: #register-the-sales-fact-across-three-dimensions }

La granularità è `order_id`, con tre riferimenti di dimensione di una colonna FK ciascuno. Entrambe le misure sono somme additive.

```graphql
mutation {
  registerFact(input: {
    name: "Sales"
    source: "raw.orders"
    domainId: "sales"
    grain: ["order_id"]
    measures: [
      { column: "amount",   agg: "sum" }
      { column: "quantity", agg: "sum" }
    ]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
      { entity: "DateDim",  via: "order_date"  }
    ]
  }) { success message }
}
```

Provisa calcola `group_cols = dedup([grain] + [dim FKs])`
= `["order_id", "customer_id", "product_id", "order_date"]` e genera:

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

Vengono registrate automaticamente tre relazioni:

| Relazione | Cardinalità |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### Dimensioni conformi {: #conformed-dimensions }

Una dimensione conforme viene registrata una sola volta e referenziata per nome da un numero
qualsiasi di fact. Supponiamo che `raw.returns` contenga `return_id`, `customer_id`,
`product_id` e `amount`. Il fact Returns riutilizza Customer e Product senza registrarli di
nuovo:

```graphql
mutation {
  registerFact(input: {
    name: "Returns"
    source: "raw.returns"
    domainId: "sales"
    grain: ["return_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
    ]
  }) { success message }
}
```

Sia `Sales` sia `Returns` puntano alle stesse entity `Customer` e `Product`. I percorsi di join
di Provisa garantiscono che le query attraverso l'uno o l'altro fact attraversino la stessa
definizione di dimensione.

---

### Data Vault

Le stesse primitive si mappano direttamente sul vocabolario Data Vault:

| Artefatto DV | Primitiva | History |
| --- | --- | --- |
| Hub | `entity` | `none` (solo chiavi dell'entity) |
| Satellite | `entity` | `scd2` o `snapshot` (history degli attributi accanto alla chiave dell'hub) |
| Link | `fact` senza misure | — |
| Bridge / link aggregato | `fact` con misure | — |

L'esempio costruisce un vault minimo su `raw.customers` e `raw.orders`.

#### Hub {: #hubs }

Un hub contiene la chiave dell'entity e nient'altro. `attributes: []` con `history: "none"`
produce un insieme di chiavi correnti deduplicato; la history degli attributi vive interamente
nel satellite.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerHub"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Genera:

```sql
SELECT "id" FROM "raw"."customers"
```

```graphql
mutation {
  registerEntity(input: {
    name: "OrderHub"
    source: "raw.orders"
    domainId: "vault"
    key: ["order_id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Genera:

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

Il satellite si colloca accanto alla chiave dell'hub e porta la history completa degli attributi. Usare `scd2` per tracciare ogni modifica, o `snapshot` per tracciare ogni aggiornamento.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerSat"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Genera:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` e `CustomerHub` hanno entrambi chiave su `id`. L'hub è il target di join
stabile; il satellite fornisce accesso agli attributi in un punto nel tempo tramite il livello
bitemporale.

#### Link (fact senza misure) {: #link-measureless-fact }

Un link registra quali chiavi di hub sono comparse insieme. Contiene solo chiavi e nessuna misura, e Provisa omette il `GROUP BY` quando `measures` è vuoto.

```graphql
mutation {
  registerFact(input: {
    name: "OrderCustomerLink"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: []
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`.
Nessuna misura, quindi nessuna `GROUP BY`. Genera:

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

Vengono registrate due relazioni: `OrderCustomerLink.customer_id → CustomerHub` e
`OrderCustomerLink.order_id → OrderHub`, entrambe many-to-one.
.

#### Bridge / link aggregato {: #bridge-aggregate-link }

Aggiungere misure al link e Provisa emette la `GROUP BY`, producendo un bridge preaggregato. Al
grain `order_id` con un cliente per ordine, il risultato è una riga aggregata per ordine:

```graphql
mutation {
  registerFact(input: {
    name: "OrderSummary"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`
(l'`order_id` duplicato dell'elenco delle dimensioni viene scartato da
`_dedup`). Genera:

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

Il modello non decide la metodologia. Grain, conformità, scelta dello SCD e suddivisione
hub/satellite restano decisioni del modellatore. Provisa le esegue.

## Colonne calcolate {: #computed-columns }

Una **colonna calcolata** è un valore ricavato dalle altre colonne della stessa riga, come un nome completo o un importo netto. La scrivete una volta sulla tabella, e ogni query che la legge riceve la stessa definizione.

Aprite la tabella nella pagina Tables, modificatela e scegliete **Computed column** nella sua sezione Columns. Date alla colonna un nome e un'espressione, poi salvate la tabella. In un file di configurazione, elencatela sotto la tabella:

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales
    schema: public
    table: orders
    columns:
      - name: amount
      - name: discount
    computed_columns:
      - name: net_amount
        expression: "amount - coalesce(discount, 0)"
      - name: is_large
        expression: "net_amount > 10000"
```

L'espressione è SQL PostgreSQL, qualunque database contenga la tabella. Può usare un'altra colonna calcolata, come fa qui `is_large`. Aggregati, funzioni finestra, subquery e colonne di altre tabelle vengono rifiutati al salvataggio, e così due colonne che dipendono l'una dall'altra. Un aggregato su molte righe va in una [metrica](#metrics).

Una colonna calcolata si legge in SQL con il suo nome, come una qualsiasi colonna memorizzata: nell'elenco del select, in un filtro, un join, un raggruppamento o un ordinamento. È di sola lettura.

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

Il valore viene calcolato da ciò che il vostro ruolo può leggere. Se una colonna che usa è mascherata per voi, l'espressione vede il valore mascherato. Se quella colonna vi è nascosta, lo è anche quella calcolata. Una regola può anche mascherare o nascondere la colonna calcolata stessa.

Provisa invia l'espressione all'origine quando l'origine può valutarla esattamente. Altrimenti il motore la calcola dalle colonne che legge. `EXPLAIN` dice quale delle due cose è avvenuta per ogni colonna calcolata. Nella [derivazione](lineage.md), la colonna calcolata appare come un passo a sé tra le colonne memorizzate e ciò che la legge, con la sua espressione sulla linea.

## Metriche {: #metrics }

Una **metrica** è una definizione di aggregato con nome e governata, senza una granularità propria. La granularità, cioè le dimensioni secondo cui l'aggregato viene scomposto, la fissa chi interroga al momento della query e non alla definizione. È questo che distingue una metrica da una vista. Una vista fissa la granularità alla creazione, una metrica resta aperta finché non viene interrogata.

### L'oggetto Metric {: #the-metric-object }

| Campo | Obbligatorio | Note |
| --- | --- | --- |
| `name` | sì | snake_case, es. `net_revenue`. Validato: `[a-z][a-z0-9_]*` |
| `expression` | sì | ANSI-SQL aggregato; deve includere almeno una funzione di aggregazione |
| `datatype` | no | Suggerimento del tipo di risultato, es. `number`, `integer` |
| `description` | no | Definizione di business leggibile da un essere umano |
| `ai_context` | no | Testo per i consumatori IA; proiettato su strumenti MCP, pg_description, documentazione GraphQL ed export Ossie |
| `visible_to` | no | Elenco di ruoli; il valore predefinito è `["*"]` (tutti i ruoli) |
| `public` | no | `true` elenca la metrica in ogni dominio anziché solo nei domini a cui appartengono le sue tabelle. Non concede nulla: è sempre `visible_to` a decidere chi la legge. Il valore predefinito è `false` |
| `from_fact` | — | Impostato automaticamente quando la metrica è stata generata da una misura di un fact |

I riferimenti alle colonne nell'espressione devono essere qualificati con la loro tabella (`orders.amount`). Una colonna non qualificata è un errore bloccante quando la metrica viene espansa, e niente la lascia passare con un semplice avviso.

Il repository delle metriche valida l'espressione a ogni scrittura. Un'espressione che non
viene analizzata correttamente o che non contiene alcuna funzione di aggregazione viene
rifiutata; non viene mai memorizzata.

Esempio di voce di configurazione:

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### Interrogare una metrica {: #querying-a-metric }

Il compilatore riserva lo schema `metrics`, e ogni metrica è indirizzabile come relazione virtuale al suo interno. Interrogatela come una tabella, e le colonne selezionate diventano l'insieme delle dimensioni e il GROUP BY:

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

Il compilatore riscrive questo in un vero aggregato raggruppato sulle tabelle semantiche
sottostanti prima che venga eseguita la governance, in modo che RLS e mascheramento si
applichino alle colonne reali.

`SELECT *` su una relazione di metrica viene rifiutato. Nominate esplicitamente le colonne di dimensione e `value`.

Quando l'espressione di una metrica si estende su più tabelle, il compilatore le unisce
attraverso le relazioni registrate. Una dimensione che è una colonna di una tabella
referenziata direttamente si risolve verso quella tabella. Una dimensione a un salto di
relazione di distanza viene unita automaticamente. Due salti o una dimensione ambigua sono un
errore bloccante che nomina il responsabile.

### Metriche da specifiche di fact {: #metrics-from-fact-specs }

Quando si registra un fact, ogni misura dichiarata registra automaticamente un oggetto Metric
corrispondente. Il campo `from_fact` della metrica registra il nome della tabella di fact di
origine, e le dimensioni di raggruppamento valide sono gli attributi dell'entity raggiungibili
attraverso le relazioni FK del fact.

Le metriche registrate automaticamente compaiono nella pagina Metrics con un badge **fact**.
Possono essere modificate come qualsiasi altra metrica.

### Viste composte da metriche (view_metrics) {: #metric-composed-views-view_metrics }

Una vista `view_metrics` fissa il grain di una metrica al momento della definizione.
Dichiarare i nomi delle metriche, le colonne di dimensione e i filtri opzionali; il compilatore
genera il SELECT.

```yaml
tables:
  - source_id: pg1
    domain_id: sales
    schema: public
    table: monthly_revenue
    view_metrics:
      metrics: [net_revenue]
      dimensions: [region, month]
      filters: ["orders.status = 'completed'"]
```

Il compilatore genera (per questo esempio):

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` e `view_sql` si escludono a vicenda sulla stessa tabella.

**Rigenerazione automatica al cambio di una metrica.** Quando l'espressione di una metrica
viene aggiornata, ogni vista `view_metrics` che la referenzia viene ricompilata e il nuovo SQL
viene persistito immediatamente. La vista non può divergere dalla definizione della metrica per
costruzione.

**Chiamate `metric()` inline in SQL di vista scritto a mano.** Un `view_sql` scritto a mano può
anche referenziare metriche tramite `metric('name')`. Il compilatore sostituisce ogni chiamata
con l'espressione della metrica e registra un edge di lineage. Questo dà alle viste scritte a
mano la stessa proprietà di ricompilazione al cambiamento quando referenziano una metrica
invece di copiarne la formula.

Nota: le viste del file di configurazione che usano chiamate `metric()` inline si rigenerano quando la configurazione viene ricaricata, e un upsert della metrica non le rigenera.

### La pagina di amministrazione Metrics {: #the-metrics-admin-page }

Aprire la voce di navigazione **Metrics** per gestire le metriche governate. Fare clic su una
riga per espandere un pannello di dettaglio in sola lettura; fare clic su **Edit** al suo
interno per passare alla modifica inline (nessuna finestra modale). **New Metric** apre una
scheda di creazione inline sopra la tabella. La conferma di eliminazione è l'unica finestra
modale della pagina.

Il modulo di creazione/modifica offre un builder a tre selettori per le metriche originate da fact: scegliere la tabella di fact di origine (filtrata su `modelingRole=fact`), una colonna di misura e una funzione di aggregazione (`SUM`, `AVG`, `COUNT`, `MIN`, `MAX`). Il datatype viene derivato automaticamente: `COUNT → bigint`, `AVG → numeric`, `SUM/MIN/MAX → the measure column's type` (il tipo della colonna di misura). Per qualsiasi altra cosa, digitate voi l'espressione.

## Passare da un motore all'altro {: #moving-between-engines }

Ogni chiamata di registrazione segue lo stesso percorso di una MV scritta a mano. La specifica di entity e fact è una rappresentazione intermedia; non è un template né una macro. Il warehouse di destinazione è una proprietà del deployment, e il modello non lo nomina. Cambiate il motore di destinazione, e le stesse dichiarazioni `entity` / `fact` si materializzano lì, perché l'SQL generato e la history bitemporale è neutrale rispetto al motore per costruzione.
