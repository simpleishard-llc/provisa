=== "Docstring"

    

=== "SDK"

    # Code-Resolver

Geschäftslogik in Python, Node, Go oder Rust.

Wenn Sie schon einen GraphQL-Server geschrieben haben, kennen Sie dieses Muster. Ein Code-Resolver ist eine Funktion, die für einen Objekttyp antwortet. Über GraphQL *ist* eine mit `@table` markierte Funktion der Resolver für den Typ ihrer Tabelle. Provisa ruft sie mit den Argumenten der Abfrage auf und regelt, was zurückkommt.

Was sich von einem von Hand geschriebenen Resolver unterscheidet:

- **Reguliert.** Sichtbarkeit, Masken und Zeilenregeln gelten für die Zeilen, die Ihre Funktion zurückgibt, wie bei jeder Tabelle.
- **Gebündelt.** Eine `@loader`-Funktion erhält alle Schlüssel eines Joins in einem Aufruf, das DataLoader-Muster.
- **Informiert, was der Lesevorgang verlangt.** Filter, Sortierung, Limit und Spalten des Lesevorgangs erreichen Ihre Funktion als ihr Lesekontext, damit sie ihn nutzt oder ignoriert.
- **Überall bereitgestellt.** Dieselbe Funktion beantwortet GraphQL, SQL (über HTTP, pgwire und Arrow Flight), Cypher (über HTTP und Bolt), gRPC, REST, JSON:API und MCP.


Code-Resolver sind eine von drei Arten, Geschäftslogik in Provisa zu schreiben. Siehe [Geschäftslogik in Provisa](business-logic.md).

## Ein erster Resolver {: #an-example }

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

So stellen Sie sie bereit:

1. Fügen Sie eine `python`-Quelle hinzu und richten Sie sie auf den Code: ein PyPI-Paket, einen Git-Commit, einen Upload oder einen Ordner (siehe [Woher der Code kommt](#where-the-code-comes-from)).
2. Speichern Sie sie. Provisa installiert den Code, liest ihn und bietet `regions` als Tabelle mit den Spalten `code` und `name` an.
3. Ein Steward registriert die Tabelle in einer Domäne, hier `sales`, und erteilt Freigaben wie bei jeder anderen.

Lesen Sie sie dann in GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

Oder in SQL:

```sql
SELECT code, name
FROM sales.regions
```

Node funktioniert genauso, mit JSDoc-Tags und TypeScript-Typen; siehe [Node](#node).

Jedes Beispiel zeigt zuerst das Tag in einem Docstring oder JSDoc. Sein Tab **SDK** zeigt dieselbe Funktion, geschrieben mit dem optionalen SDK von Provisa, `provisa-sdk` für Python, `@provisa/sdk` für TypeScript oder `provisa.dev/sdk/go` für Go, wo jedes Tag ein Decorator, ein Wrapper oder eine Registrierung ist. Provisa liest die beiden als dieselbe Funktion. Das SDK fügt eine Sache hinzu: Ihr Type Checker hält die Funktion beim Schreiben an die Regeln ihres Tags, sodass ein `@table`, das ein Objekt zurückgibt, oder ein `@loader` ohne Lesekontext in Ihrem Editor scheitert statt erst, wenn Provisa den Code liest. Code, der nichts von Provisa importiert, funktioniert weiter, und die Docstring-Form bleibt.

## Build {: #build }

### Was eine Funktion wird {: #what-a-function-becomes }

Provisa liest die eigenen Deklarationen Ihres Codes: Docstrings und Typ-Hinweise in Python, JSDoc-Tags und TypeScript-Typen in Node.

| Tag | Wird zu |
|---|---|
| `@table` | Einer Tabelle. Die Funktion gibt eine Liste oder ein Iterable zurück, und jedes Element ist eine Zeile. |
| `@command` | Einem Command, auf Anforderung ausgeführt. |
| `@stream` | Einer Live-Tabelle. Die Funktion ist ein Generator, und jede Zeile wird gesendet, sobald sie geliefert wird. |
| `@columns` | Einer Spaltentransformation: ein Batch von Zeilen hinein, ein Ergebnis pro Zeile heraus. Siehe [Spaltentransformationen](#column-transforms). |

- Eine Funktion ohne Tag wird ignoriert.
- Ein Tag, das Provisa nicht kennt, wird abgelehnt, ebenso ein Typ, den es nicht abbilden kann. Die Ablehnung listet jedes Problem auf einmal auf, sodass Sie sie in einem Durchgang beheben.

Der Zeilentyp liefert die Spalten:

- Text, Zahlen, Booleans, Datumswerte und Zeitstempel werden auf ihre Spaltentypen abgebildet. Listen bleiben Listen, und verschachtelte Objekte werden zu benannten Typen.
- In Python ist ein Zeilentyp eine Dataclass, ein `TypedDict`, ein `NamedTuple`, ein Pydantic-Modell oder jede Klasse mit annotierten Feldern. Die Zeilen eines Pydantic-Modells werden so gesendet, wie `model_dump(by_alias=True)` sie liefert, sodass ein Feld mit einem Alias zu einer Spalte wird, die nach ihrem Alias benannt ist.
- In TypeScript ist ein Zeilentyp ein Interface, ein Typ-Alias oder eine Klasse.
- Eine `@table`-Funktion kann statt Zeilen auch Arrow zurückgeben oder liefern: in Python eine pyarrow-`Table`, `RecordBatch` oder `RecordBatchReader`, in Node eine apache-arrow-`Table` oder `RecordBatch`. Arrow wird unverändert gesendet, seine Spalten werden nach Namen mit denen des Zeilentyps abgeglichen, und jede Spalte, die der Zeilentyp nicht deklariert, wird verworfen. Python wandelt jede Spalte in ihren deklarierten Typ um; in Node muss jede Spalte ihn schon haben.
- Eine Dezimalspalte hält bis zu 29 ganze Stellen und 9 Nachkommastellen. Ein Wert mit mehr wird namentlich abgelehnt und nie gerundet.
- Die eigene Dokumentation eines Felds wird beim Registrieren der Tabelle zur Beschreibung seiner Spalte: ein Pydantic-`Field(description=...)` oder ein Doc-Kommentar an einer TypeScript-Eigenschaft.
- Ein loser Zeilentyp (`Any` oder ein `dict` in Python, `any`, `unknown` oder ein `Record` in TypeScript) hat keine Spalten zum Lesen und wird daher unter Nennung der Funktion abgelehnt. Deklarieren Sie eine typisierte Zeile, deren Felder die Spalten sind. Ein einzelnes Feld einer typisierten Zeile darf lose sein; es wird zu einer JSON-Spalte.

### Tags an einer Tabelle {: #table-tags }

Eine `@table`-Zeile kann die Tags der Tabelle tragen: `@table tags=a,b,c`. Provisa wendet sie bei der ersten Registrierung der Tabelle an, als Tags, die ihre Quelle geliefert hat. Die Syntax ist in jeder Sprache gleich. Jedes SDK schreibt dieselbe Zeile aus einer Liste von Namen: `@table(tags=["a", "b"])` in Python, `table(fn, { tags: ["a", "b"] })` in TypeScript, `provisa.Tags("a", "b")`, an `provisa.Table` übergeben, in Go und `table!(f, tags = ["a", "b"])` in Rust.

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

- Jeder Name ist ein Tag, das bereits existiert, eingebaut oder von Ihrer Organisation angelegt, und gilt für eine Tabelle. Die Registrierung lehnt jedes andere Tag ab und nennt die Quelle und das Tag.
- Sie werden einmal angewendet, bei der ersten Registrierung der Tabelle. Eine spätere Synchronisierung des Codes wendet sie nicht erneut an und entfernt sie nicht, sodass ein Tag, das jemand entfernt, entfernt bleibt.
- Schreiben Sie `tags=` einmal pro Funktion, die Namen durch Kommas getrennt und ohne Leerzeichen. Ein zweites `tags=`, ein leerer Name, ein doppelt geschriebener Name oder anderer Text nach `@table` wird unter Nennung der Funktion abgelehnt.
- Die Tags liegen an der Tabelle. Eine Spalte nimmt auf diesem Weg kein Tag.

### Parameter {: #parameters }

Eine `@table`- oder `@stream`-Funktion nimmt bis zu zwei Parameter, in dieser Reihenfolge:

- **Ihre Eingaben**: ein Objekt, dessen Felder die Parameter der Tabelle sind. In Python ist das eine Dataclass, ein `TypedDict`, ein `NamedTuple` oder ein Pydantic-Modell; in TypeScript ein Interface oder ein Typ-Alias.
- **Ihr Lesekontext**: ein `ReadContext`, was der Lesevorgang von den Zeilen verlangt (siehe [Der Lesekontext](#read-context)).

Beide können weggelassen werden. Jede andere Signatur wird unter Nennung der Funktion abgelehnt. Diese bewertet ein Konto:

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

Jedes Feld des Eingabeobjekts ist ein Parameter. In GraphQL ist ein Parameter ein Feldargument:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

In SQL ist es eine `_nf_`-Bedingung:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Ein Feld ohne Standardwert ist erforderlich. Ein Lesevorgang, der es weglässt, wird abgelehnt, bevor Ihr Code läuft.
- Ein Feld mit einem Standardwert ist optional. Lassen Sie es weg, gilt Ihr Standardwert.
- Die eigene Dokumentation eines Felds (ein Pydantic-`Field(description=...)`, ein Doc-Kommentar an einer TypeScript-Eigenschaft) wird zur Beschreibung seines Parameters.
- Ein Steward kann einen optionalen weiterhin zur Pflicht machen.
- Ein Parameter ist eine Eingabe, nie ein Filter. Ein Feld, das wie eine Rückgabespalte heißt, etwa `region`, ist die Eingabe `_nf_region`. Eine Bedingung auf der Spalte `region` erreicht Ihre Funktion über ihren Lesekontext.

Commands und `@columns`-Funktionen behalten ihre eigenen Parameter, jeder ein eigenes Argument.

### Was Ihre Funktion erreicht {: #what-reaches-your-function }

Ein Aufruf erhält die Eingaben des Lesevorgangs und seinen Lesekontext, sonst nichts von der Anfrage. Ihre Funktion sieht nie, wer fragt. Die Identität und die Rollen des Aufrufers bleiben bei Provisa, das die Zeilen reguliert, die Ihre Funktion zurückgibt.

### Der Lesekontext {: #read-context }

Eine Funktion, die einen `ReadContext`-Parameter deklariert, erfährt, was der Lesevorgang von ihren Zeilen verlangt:

| Feld | Enthält |
|---|---|
| `filters` | Jede Bedingung, die der Lesevorgang an eine Rückgabespalte stellt: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) und `value` |
| `order_by` | Die Sortierschlüssel des Lesevorgangs: `column`, `descending`, `nulls_first` |
| `limit` | Die meisten Zeilen, die der Lesevorgang behält, sein Offset eingerechnet; keines, wenn jede Zeile zählt |
| `columns` | Die Rückgabespalten, die der Lesevorgang nennt |
| `keys` | Die Join-Schlüssel eines `@loader` (siehe [Gebündelte Schlüssel](#batched-keys)); sonst keine |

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

In TypeScript: `import type { ReadContext } from "@provisa/services"`. In Go ist der Parameter nach der Eingabestruktur ein `provisa_services.ReadContext`, mit den Feldern `Filters`, `OrderBy`, `Limit` (nil, wenn jede Zeile zählt), `Columns` und `Keys`.

Alles im Kontext ist ein Hinweis. Provisa wendet die ganze Anweisung auf die Zeilen an, die Ihre Funktion zurückgibt, sodass eine Funktion jeden Teil davon ignorieren oder einen Filter lockern kann und trotzdem die richtige Antwort liefert. Eine Regel gilt für das Limit:

- **Wenn Sie das Limit anwenden, wenden Sie zuerst jeden Filter und die Sortierung an.** Andernfalls ignorieren Sie es. Eine Funktion, die vor einem Filter auf das Limit kürzt, ließe Provisa zu wenige Zeilen.

Provisa gibt ein Limit nur an, wenn der Lesevorgang die eigenen Zeilen der Tabelle begrenzt: ein Lesevorgang allein auf der Tabelle, ohne Gruppierung, Aggregat, Fenster oder `DISTINCT`, wobei jede Bedingung einer der Filter und jeder Sortierschlüssel eine Spalte ist. Ein Filter wird angegeben, wenn er eine Rückgabespalte mit einem Wert vergleicht, in einer Bedingung, die mit den anderen durch `AND` verbunden ist. Eine Bedingung unter `OR` oder `NOT` oder auf einem Ausdruck wird nicht angegeben, und ein Limit danach ebenso wenig.

Der Kontext gilt für einen Lesevorgang, der direkt an Ihre Funktion geht, und für einen, den eine Engine an den Host einer gebauten Quelle sendet. Ein Lesevorgang, der Ihre Tabelle landet, liefert einen leeren Kontext, und Ihre Funktion gibt für ihre Eingaben die ganze Tabelle zurück (siehe [Eine Tabelle lesen](#reading-a-table)).

### Gebündelte Schlüssel: `@loader` {: #batched-keys }

Ein Join kann eine Code-Tabelle erreichen, wobei die Zeilen einer anderen Tabelle ihre Parameter liefern: etwa Kunden, gejoint mit ihrem Churn-Score. Standardmäßig ruft Provisa die Funktion einmal für jede verschiedene Menge von Eingaben auf, die die joinenden Zeilen liefern, und sendet alle diese Aufrufe in einer Anfrage an den Worker.

Eine mit `@loader` markierte Funktion wird stattdessen einmal pro Batch aufgerufen, das Muster, das der DataLoader von GraphQL bekannt gemacht hat.

- **Was sie erhält.** Die Schlüssel des Batches treffen in ihrem Lesekontext ein, `context.keys`: ein Hash, ein Dict (in TypeScript ein Objekt) von einem stabilen Hash jedes Schlüssels auf den Schlüssel selbst. Ein Schlüssel ist ein JSON-Objekt, das die Werte der joinenden Zeilen für die Eingaben der Funktion enthält. Das Eingabeobjekt selbst bleibt auf seinen Standardwerten.
- **Dedupliziert.** Jede verschiedene Kombination von Werten erscheint einmal.
- **Dünn besetzt.** Ein Feld ohne Wert wird aus dem Schlüssel weggelassen, sodass der eigene Standardwert der Funktion gilt, wie bei einem Einzelaufruf.
- **Was sie zurückgibt.** Einen Hash von jedem Schlüssel, den sie erhalten hat, auf die Zeilen dieses Schlüssels: gewöhnliche Zeilen der Tabelle, keine oder viele. Provisa gibt die Zeilen jedes Schlüssels an jede joinende Zeile, die den Schlüssel teilte.
- **Per Hash abgeglichen.** Die Funktion füllt die fehlenden Felder eines dünn besetzten Schlüssels mit Standardwerten, sodass die Werte, die sie sieht, von denen der joinenden Zeile abweichen. Provisa berechnet den Hash, und die Funktion gibt nur die Schlüssel zurück, die sie erhalten hat.
- **Wie gewohnt typisiert.** Die Funktion deklariert ihren Zeilentyp weiterhin allein, eine Liste von Zeilen. Go hat keine Vereinigung aus einer Liste und einem Hash, daher deklariert ein Go-Loader `map[string][]T` (siehe [Go](#go)).
- **Batchgröße.** Begrenzen Sie sie, wie es `maxBatchSize` von DataLoader tut, mit `@loader 100` anstelle von `@loader`. Provisa teilt die Schlüssel dann in Batches dieser Größe und führt die Antworten per Hash zusammen. Ohne Größe enthält ein Batch jeden Schlüssel.
- **Abgelehnt.** Ein `@loader` ohne `ReadContext`-Parameter, eine Größe, die keine positive Ganzzahl ist, zwei Größen an einer Funktion und `@loader` an etwas anderem als einem `@table`.

Verwenden Sie `@loader`, wenn ein Aufruf über viele Schlüssel besser abschneidet als viele Aufrufe über einen:

- Ein Modell über einen ganzen Batch in einem vektorisierten Durchlauf bewerten.
- Anfragen an eine API oder ein Sprachmodell bündeln, das viele Eingaben auf einmal akzeptiert.
- Einmal pro Batch einrichten, etwa ein Modell laden oder eine Verbindung öffnen.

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

    `@table(loader=100)` ist `@loader 100`.

Gejoint mit einer Kundentabelle enthält sein Kontext Schlüssel wie `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. Der zweite Schlüssel trägt nur `customer_id`, sodass sein Plan und seine Region die Standardwerte nehmen. Die Funktion gibt `{"9f2c...": [...], "41ab...": [...], ...}` zurück.

### Spaltentransformationen: `@columns` {: #column-transforms }

Eine mit `@columns` markierte Funktion berechnet neue Spalten aus den Spalten von Zeilen, die Sie bereits haben, etwa eine Adresse in ihre Teile zerlegen, eine Beschreibung klassifizieren oder einen Namen anreichern. Sie nimmt einen Batch von Zeilen und gibt ein Ergebnis pro Zeile zurück, in derselben Reihenfolge.

Jeder Parameter ist eine Eingabespalte, angegeben als Liste der Werte dieses Batches in Zeilenreihenfolge. Die Funktion gibt eine Liste mit einem Objekt pro Eingabezeile zurück, und die Felder des Objekts sind die Ausgabespalten. In Python:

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

In TypeScript deklarieren Sie sie als `clean_address(raw_address: string[]): Promise<Address[]>` mit `@columns` in ihrem JSDoc.

Sie registrieren sie als Command, einzeln wie jeden anderen. Wählen Sie auf der Seite **Commands** die Quelle, und ihre `@columns`-Funktionen werden zur Auswahl angeboten. Die Deklaration der Funktion liefert die Eingabe- und Ausgabespalten. Registrieren Sie sie in einer Domäne mit den Rollen, die sie nutzen dürfen.

Wenden Sie sie in einer Select-Liste an, und ihre Ausgabespalten treten an die Stelle des Aufrufs:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Das ergibt `id, street, city, country`. Benennen Sie die Ausgaben in einer äußeren Abfrage um, wenn Sie andere Namen brauchen. Der Aufruf muss ein Element der eigenen Select-Liste der Anweisung oder der Select-Liste einer CTE sein (siehe [Spaltentransformationen in CTEs](#column-transforms-in-ctes) unten). Ein Aufruf in einem `WHERE`, einem `JOIN`, einem `GROUP BY` oder innerhalb eines anderen Ausdrucks wird abgelehnt, ebenso ein Alias am Aufruf. Jede Ausgabespalte ist ein benannter Schritt der Lineage der Projektion.

**Streaming.** Spaltentransformationen streamen. Die Anweisung liest ihre Eingabe als Arrow-Record-Batches; jeder Batch wird vor dem Senden an einen Worker auf 1.000 Zeilen gekürzt, und die Ausgabespalten des Workers werden weitergereicht, sobald dieser Batch beantwortet ist. Das Ergebnis wird nie ganz materialisiert, sodass der Speicher bei jeder Zeilenzahl flach bleibt und die ersten Zeilen den Aufrufer erreichen, bevor die letzten Zeilen gelesen sind. Die Reihenfolge bleibt erhalten.

Die Worker führen Batches parallel aus, wenn Sie im Formular der Quelle mehr als einen setzen (`workers` in ihrem Mapping, siehe [Dev-Modus und Worker](#workers)); jeder zusätzliche Worker erhöht den Durchsatz. Eine Funktion, die zwischen Aufrufen keinen Zustand hält, profitiert am meisten. Ein Batch, der mit einer anderen Anzahl von Ergebnissen beantwortet wird, als er Zeilen erhalten hat, wird unter Nennung der Funktion abgelehnt.

Die Funktion kann die Dienste von Provisa aufrufen, darunter den LLM-Dienst, sodass ein Modellaufruf einen ganzen Batch bereinigen, klassifizieren oder anreichern kann. Jeder Aufruf wird gemessen und gegen die Quelle gedeckelt wie jeder ihrer anderen Aufrufe ([Ein Modell aufrufen](#calling-a-model)).

Eine Sicht, die eine Spaltentransformation anwendet, wird gelandet, unabhängig davon, ob Sie sie als materialisierte Sicht deklarieren. Provisa baut sie, wie es eine materialisierte Sicht baut, ruft die Funktion auf den Zeilen der Sicht in Batches auf und speichert das Ergebnis, und die Sicht wird aus dieser gespeicherten Tabelle gelesen. Eine Anweisung kann dann wie bei jeder anderen auf den Ausgabespalten filtern, joinen oder gruppieren. Die Ausgaben werden bei jeder Aktualisierung der Sicht neu berechnet, wie es ihre Aktualität deklariert. Sie haben keinen eigenen Zeitplan.

#### Spaltentransformationen in CTEs {: #column-transforms-in-ctes }

Eine Spaltentransformation kann auch in einem Common Table Expression (CTE) erscheinen. Der CTE wird zu einem gestuften Schritt. Provisa führt ihn zuerst für sich aus, liest seine Eingabe, sendet die Zeilen in Batches zu je 1.000 Zeilen an die Funktion und landet die angereicherten Zeilen in einer temporären Tabelle der Sitzung. Der Rest der Anweisung läuft dann gegen diese Tabelle.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

Der Filter `WHERE country = 'DE'` kann nicht an der Transformation vorbei gepusht werden (die Spalte wird berechnet), sodass er läuft, nachdem der CTE gestuft ist. Aber Bedingungen auf Eingabespalten können in den Lesevorgang des CTE gepusht werden, und ein Join-Schlüssel aus einem anderen Teil der Anweisung kann die Zeilen des CTE einschränken, bevor die Funktion aufgerufen wird, sodass nur die Zeilen angereichert werden, die die Anweisung tatsächlich verwendet.

Zwei Pushdown-Regeln gelten:

- Eine Bedingung auf einer Eingabespalte, deren Wert bekannt ist, bevor die Anweisung läuft (ein Literal, ein gebundener Parameter, eine Sitzungsvariable), wird sofort in den Lesevorgang des CTE gepusht.
- Wird der CTE per Inner Join auf seinen Eingabespalten mit einer anderen Relation gejoint, läuft diese Seite zuerst, und ihre Schlüssel schränken den Lesevorgang des CTE ein.

Jede Regel wird nur dort angewendet, wo sie die Antwort unverändert lässt. Eine Bedingung auf einer berechneten Ausgabespalte, eine Bedingung unter `OR` und ein Outer Join lösen keinen Pushdown aus.

Anweisungen ohne Spaltentransformation werden genauso kompiliert und ausgeführt wie bisher; die Staging-Logik wird nur betreten, wenn eine Transformation aufgerufen wird.

### In eine Tabelle schreiben: Commands {: #writes }

SQL- und GraphQL-Schreibvorgänge auf eine Code-Tabelle gehen an die Commands ihrer Quelle. Ein `@command` wird über seinen Eingabetyp an eine Operation einer Tabelle gebunden:

| Operation | Der Command nimmt |
|---|---|
| `INSERT` | `rows`: eine Liste des Zeilentyps der Tabelle |
| `UPDATE` | `keys` und `changes`: eine Liste der Primärschlüsselwerte der Tabelle, dann ein Objekt mit einigen Feldern des Zeilentyps, jedes optional |
| `DELETE` | `keys` |

Ein Schlüsselwert ist ein Objekt der Schlüsselspalten der Tabelle oder der Wert selbst, wenn der Schlüssel eine Spalte ist. Die Tabelle braucht für ein Update oder Delete einen Primärschlüssel.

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

Das Schreiben funktioniert wie bei jeder Tabelle:

- Ein Schreibvorgang wird reguliert wie jeder: Die Schreibeinschränkung der Rolle nennt die Spalten, die sie setzen darf, und ihre Zeilenregeln werden dem `WHERE` eines Updates oder Deletes hinzugefügt.
- Die Zeilen eines `INSERT` erreichen den Insert-Command in Batches.
- Ein `UPDATE` oder `DELETE` liest zuerst die Zeilen, die es berührt: ein gewöhnlicher Lesevorgang der Schlüsselspalten der Tabelle über das eigene `FROM` und `WHERE` der Anweisung, Joins eingeschlossen, geroutet wie jeder Lesevorgang. Der Command wird dann mit diesen Schlüsseln aufgerufen. Ein Update, dessen `SET` pro Zeile berechnet wird (`SET total = total * 2`), wird einmal für jede verschiedene Menge von Änderungen aufgerufen.
- Die Zahl der betroffenen Zeilen ist die Zahl der geschriebenen Zeilen oder angegebenen Schlüssel.
- Eine GraphQL-Mutation auf der Tabelle geht genauso.
- Der Lesevorgang und der Aufruf sind nicht eine Transaktion, sodass sich eine Zeile zwischen den beiden ändern kann.

Passen zwei Commands zu einer Operation, markieren Sie den richtigen mit `@insert <table>`, `@update <table>` oder `@delete <table>`, wobei `<table>` die `@table`-Funktion der Tabelle ist. Zwei, die ohne Tag passen, werden beim Registrieren der Tabelle abgelehnt, ebenso ein Tag an einem Command, der nicht passt. Ein Schreibvorgang auf eine Tabelle, an die kein Command gebunden ist, wird unter Nennung der Operation abgelehnt.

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

    `@command(update="orders")` und `@command(delete="orders")` sind die anderen beiden.

### Zwei Tabellen verknüpfen: Code-Resolver {: #code-resolvers }

Manchmal sagen gleiche Spaltenwerte nicht, welche Zeilen zweier Tabellen zusammengehören. Ein Geschäft liegt in einer Region, ein Dokument ähnelt einem anderen, oder ein Name passt fast. Ein Code-Resolver entscheidet das mit Ihrem eigenen Algorithmus. Er ist eine `@query`, die die Quelltabelle und die Zieltabelle als ihre beiden Tabellenparameter nimmt, in dieser Reihenfolge, und pro Treffer eine Zeile zurückgibt. Jede Zeile trägt den Schlüssel jeder Seite und jede andere Spalte, die Sie berechnen, etwa einen Score.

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

Registrieren Sie die Funktion als Command. Fügen Sie dann auf der Seite Beziehungen eine Beziehung hinzu, deren Zieltyp **Code resolver** ist. Wählen Sie die Quelltabelle und ihren Schlüssel, die Zieltabelle und ihren Schlüssel, den Resolver und die Spalten seiner Zeilen, die jeden Schlüssel halten. Provisa hält die Wahl als Objekte von Arten, die es bereits hat:

- eine materialisierte Sicht über den Aufruf des Resolvers, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, benannt nach der ID, die Sie vergeben;
- `<id>`, eine Junction-Beziehung von der Quelltabelle zur Zieltabelle über diese Sicht. Cypher stellt sie als eine Kante bereit, benannt nach der ID in Großbuchstaben, mit den anderen Spalten des Treffers als ihren Eigenschaften: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL stellt sie als Feld bereit, benannt nach der ID, das die passenden Zielzeilen erreicht: `stores { store_regions { name } }`. Der Score ist kein GraphQL-Feld; lesen Sie ihn in Cypher. Die Sicht ist kein Cypher-Knoten.

- **Gelandet.** Die Treffer werden als Tabelle gehalten. Provisa berechnet sie neu, wenn sich eine der Tabellen ändert, und spätestens nach dem Aktualisierungsintervall. Eine Sicht über einen Command-Aufruf zählt die Tabellen, die dem Aufruf gegeben werden, als ihre Eingaben. Die Treffer lassen sich nicht bei jedem Lesen berechnen: Provisa führt einen Command-Aufruf aus, bevor es die Sichten expandiert, die eine Anweisung liest, sodass eine nur als SQL gehaltene Sicht ihren Resolver nie aufriefe.
- **Reguliert.** Der Build liest beide Tabellen als Administrator der Organisation, wie der Build jeder materialisierten Sicht. Eine Spalte der Sicht ist für die Rollen sichtbar, die beide Schlüssel sehen. Das Verfolgen von `<id>` liest die Sicht und die Zieltabelle unter den eigenen Zeilenregeln und der Spaltensichtbarkeit des Lesers.
- **Abgelehnt.** Ein Command, der keine Code-`@query` ist, nicht genau zwei Tabellen nimmt, ein anderes Argument nimmt oder dessen Zeilen einen der Schlüssel nicht haben, wird beim Speichern der Beziehung mit Angabe des Grundes abgelehnt.
- **Eine Einheit.** Die Sicht und die Beziehung tragen die ID der Menge, und Sie ändern oder legen sie nur als Menge still. Die Seite Beziehungen bietet an der Beziehung **Change code resolver** und **Retire code resolver** an. Das Bearbeiten oder Löschen einer von beiden auf ihrer eigenen Seite wird unter Nennung der Menge abgelehnt. Das Stilllegen der Menge legt beide still, und ihre Namen bleiben vergeben.

#### Die Treffer inkrementell halten: `@change` {: #code-resolver-change }

Standardmäßig führt jede Aktualisierung den Resolver erneut aus und ersetzt alle Treffer. Wenn das zu viel kostet, fügen Sie derselben Quelle eine zweite Funktion hinzu, markiert mit `@change`. Provisa fragt sie dann nur nach den Treffern, die sich seit dem letzten Lauf geändert haben.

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

Die eigenen `Store` und `Region` der Funktion nennen nur die Schlüsselspalten, die sie liest.

Die vier Tag-Zeilen legen fest, was nur Sie wissen.

| Zeile | Legt fest |
|---|---|
| `table=` | Die gelandete Tabelle, die diese Funktion aktuell hält. Bei einem Code-Resolver ist das die ID, die Sie der Menge gegeben haben. |
| `key=` | Die Spalten, die einen Treffer identifizieren, durch Kommas getrennt. |
| `removed=` | Die Spalte, die wahr ist, wenn ein Treffer nicht mehr gilt. |
| `cursor=` | Die Spalte, deren Wert die Änderungen ordnet. |

Die Funktion nimmt die beiden Tabellen des Resolvers und einen weiteren Parameter, den Cursor. Provisa übergibt den größten Cursor-Wert, den es nach dem letzten erfolgreichen Lauf gespeichert hat. Ihre Funktion gibt die Treffer zurück, die sich danach geändert haben. Provisa führt für jede zurückgegebene Zeile ein Upsert nach ihrem Schlüssel aus und löscht den Schlüssel einer Zeile, deren Removed-Spalte wahr ist. Die Funktion erfährt nie, wo die Treffer gespeichert sind.

Beim ersten Lauf und bei jedem vollständigen Neuaufbau übergibt Provisa keinen Cursor, und Ihre Funktion gibt jeden Treffer zurück. Eine Funktion bedient beide Fälle, schreiben Sie daher den Zweig ohne Cursor so, dass er das vollständige Ergebnis liefert.

Schalten Sie es im Formular des Code-Resolvers auf der Seite Beziehungen ein. Haken Sie **Keep matches incrementally** an und setzen Sie dann **Whole rebuild every (seconds)**. Das Intervall ist erforderlich. Ein vollständiger Neuaufbau korrigiert alles, was die Änderungen verpasst haben, und Provisa speichert die Einstellung nicht ohne eines. Eine vollständige Aktualisierung der Sicht durch einen Administrator ist ebenfalls ein vollständiger Neuaufbau.

Eine Sicht, die Sie selbst über einen Code-Command definieren, hat dieselbe Einstellung auf ihrem Tab **Load**, als **Incremental maintenance** mit eigenem **Whole rebuild every (seconds)**.

- **Ohne `@change` nicht verfügbar.** Deklariert die Quelle des Resolvers keine `@change`-Funktion für die Tabelle, ist das Häkchen deaktiviert, und sein Hilfesymbol sagt es. Ein Speichern, das es auf einem anderen Weg einschaltet, etwa über die API, wird mit demselben Grund abgelehnt.
- **Aus heißt vollständig.** Bei ausgeschalteter Einstellung führt jede Aktualisierung die eigene Funktion des Resolvers aus, und `@change` wird nie aufgerufen.
- **Abgelehnte Ergebnisse.** Eine Aktualisierung scheitert, wendet nichts an und behält den alten Cursor, wenn einer zurückgegebenen Zeile eine Schlüsselspalte fehlt, ein Schlüssel in einem Ergebnis doppelt erscheint oder ein zurückgegebener Cursor vor dem gespeicherten liegt. Der letzte Fehler der Sicht nennt die Funktion und den Fehler der Zeile.

### Woher der Code kommt {: #where-the-code-comes-from }

- **Ein Paket.** Ein npm-Paket für Node, ein PyPI-Paket für Python oder ein Go-Modul für Go, in einer exakten Version (bei einem Go-Modul `v1.2.0`).
- **Ein Git-Repository.** Ein vollständiger Commit mit 40 Zeichen, mit einem Unterverzeichnis, wenn der Code nicht ganz oben liegt.
- **Ein Upload.** Ein `.zip`, `.tgz` oder `.tar.gz` des Codes.
- **Ein Ordner auf Ihrem Rechner.** **Choose folder** zippt den Ordner in Ihrem Browser, lässt `node_modules`, `.venv`, `__pycache__` und `.git` weg und lädt ihn als Archiv der Quelle hoch. In einem Browser, der den Ordner behalten kann (Chrome, Edge), zippt und sendet **Save** ihn erneut; ein anderer Browser fragt Sie erneut nach dem Ordner.
- **Ein Verzeichnis auf dem Server.** Bei einer Installation mit einer Organisation ein Verzeichnis unter denen, die der Betreiber erlaubt. Es wird dort gelesen, wo es liegt, sodass die nächste Abfrage eine Änderung liest. Ein Server mit vielen Organisationen lehnt es ab.

Jeder Ursprung außer dem Serververzeichnis wird festgepinnt, sodass die Quelle genau das ausführt, was gespeichert wurde.

- **Einstiegsmodul.** Hat Python-Code mehr als ein Top-Level-Modul, nennen Sie das, über das eingetreten wird.
- **Paket.** Go-Code ist ein Modul; seine Funktionen sind die eines Pakets, des Root-Pakets des Moduls, sofern Sie nicht per Verzeichnis ein anderes nennen (`feeds`).
- **In VS Code öffnen.** Ein Serververzeichnis öffnet sich in Ihrem installierten VS Code; ein Git-Ursprung öffnet sich bei seinem Commit auf vscode.dev. Ein Paket oder ein Upload hat keinen solchen Link.

### Abhängigkeiten installieren {: #installing-dependencies }

Code mit Abhängigkeiten braucht eine Lockfile, und jede Installation folgt ihr exakt. Ohne eine wird ein Paket, das Abhängigkeiten deklariert, abgelehnt, und die Ablehnung sagt Ihnen, eine hinzuzufügen.

| Laufzeit | Lockfile |
|---|---|
| Node.js | `package-lock.json` oder `npm-shrinkwrap.json` |
| Bun | `bun.lock` oder `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (mit seiner `pyproject.toml`), `pylock.toml` oder eine `requirements.txt` mit `--hash` in jeder Zeile |
| Go | `go.sum` |

- **Mitgebracht oder gegeben.** Code, der eine eigene Lockfile mitbringt, installiert aus ihr: ein Git-Repository, Upload oder Ordner mit einer oder ein npm-Paket, dessen Autor `npm-shrinkwrap.json` veröffentlicht hat (npm veröffentlicht nie `package-lock.json`). Die meisten npm-Pakete und Python-Pakete von PyPI bringen keine mit, geben Sie also eine Lockfile daneben.
- **Warum es zählt.** Ohne eine können sich zwei Installationen desselben Codes unterscheiden, und ein Test, der heute besteht, kann morgen an einer neuen Abhängigkeitsversion scheitern.
- **Ein gebautes Image ist bereits fest.** Sobald Sie [das Image der Quelle bauen](#running-on-a-remote-host), liegen seine Abhängigkeiten darin. Eine Lockfile zählt für den Dev-Modus und für jeden neuen Build.
- **Keine Installationsskripte.** npm installiert mit `--ignore-scripts`, und Python installiert nur Wheels, baut nie aus einer Quelldistribution. Go führt beim Abrufen von Modulen keinen Code aus, und jedes Modul wird gegen die `go.sum` des Codes geprüft; eines, das sie nicht abdeckt, wird namentlich abgelehnt.
- **Ihre Registries.** Pakete kommen aus den eigenen npm-Registries, PyPI-Indizes, Go-Modul-Proxys und Git-Hosts Ihrer Organisation, einmal eingetragen unter **Admin → Package registries**. Die öffentliche npm-Registry, PyPI und der Go-Modul-Proxy brauchen keinen Eintrag. Siehe [Paket-Registries](package-registries.md).
- **Gecacht.** Eine Installation wird nach dem Inhalts-Hash des Codes gecacht, sodass derselbe Code einmal installiert wird.

Das Quellformular zeigt einen Link zum Referenzabschnitt der gewählten Sprache: Python, Node, Go, Rust oder Spark. Der Link öffnet sich auf der Docs-Seite der App an diesem Abschnitt.

### Node {: #node }

- Node-Code läuft auf Node.js, Bun oder Deno, je nachdem, was Sie wählen.
- Tags stehen in JSDoc, und Typen kommen aus TypeScript.

Das bewertete Konto in TypeScript:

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

    Jeder Wrapper gibt die Funktion zurück, die er erhält. Sein Typ trägt das Tag, das alles ist, was die Deklarationen davon behalten, daher ist der Export eine `const`.

Der gebündelte `churnScore` in TypeScript:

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

    `{ loader: 100 }` ist `@loader 100`.

### Go {: #go }

- Go-Code läuft als ein Programm: Provisa kompiliert Ihr Paket einmal pro Version des Codes mit der festgepinnten Go-Toolchain (1.27.3) in seinen Host. Eine `go.mod`, die ein neueres Go verlangt, wird abgelehnt.
- Tags stehen im Doc-Kommentar, jedes in einer eigenen Zeile, und Typen kommen aus der Signatur der Funktion. Eine exportierte Funktion wird angeboten; eine Methode oder eine nicht exportierte Funktion nicht.
- Eine Funktion nimmt zuerst einen optionalen `context.Context`, der abgebrochen wird, wenn der Lesevorgang stoppt, dann eine Struktur ihrer Eingaben, dann den Lesekontext, einen `provisa_services.ReadContext`. Jeder der drei kann weggelassen werden. Ein Zeigerfeld der Eingaben ist eine optionale Eingabe; jedes andere Feld ist erforderlich.
- Ein Feld wird so benannt, wie `encoding/json` es benennt: sein `json`-Tag, sonst sein Go-Name.
- Ein `@table` gibt `[]T`, `([]T, error)`, `iter.Seq[T]` oder `iter.Seq2[T, error]` zurück. Ein `@stream` gibt `iter.Seq2[T, error]` zurück; eine Zeile, die er mit einem Fehler liefert, beendet den Stream mit diesem Fehler.
- Ein `string`-Typ mit eigenen Konstanten ist ein Enum aus ihnen; `time.Time` ist ein Zeitstempel.
- Ein `@loader` nimmt den Lesekontext und gibt `map[string][]T` zurück, den Hash jedes erhaltenen Schlüssels auf die Zeilen dieses Schlüssels, mit oder ohne Fehler. Go hat keine Vereinigung aus einer Liste und einer Map, sodass ein Lesevorgang, der nicht der eines Joins ist, keine Schlüssel liefert, und die Zeilen des Loaders sind die jedes Schlüssels, den er beantwortet.
- `@discover` wird für Go nicht angeboten: Es wird nur aus einer Python-Code-Quelle gelesen.

Das bewertete Konto in Go:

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

Der Tab SDK registriert die Funktion mit `provisa.dev/sdk/go`, einem gewöhnlichen Modul, das Ihre `go.mod` verlangt und Ihre `go.sum` festpinnt. Eine Registrierung ist ein `var _ =` auf Paketebene, dessen Wert eine exportierte Top-Level-Funktion des Pakets nennt; Provisa liest sie als die Tags, für die sie steht, gleich welchen Namen der Import erhält:

| Registrierung | Tag |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| Option `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| Tabellenoption `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| Command-Option `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` ist die Eingabestruktur, `provisa.NoInputs`, wenn die Funktion keine nimmt, und `R` ist die Zeile. Go leitet beides durch die Constraints des SDK nicht ab, sodass Sie sie schreiben.
- Der Compiler prüft die Signatur einer `Table`-, `Stream`-, `OnStart`-, `OnStop`- oder `Health`-Funktion gegen die Regeln ihres Tags. Eine Command-, Query-, Spaltentransformations- oder Change-Funktion kann beliebige Parameter nehmen, daher prüft Provisa diese beim Lesen des Codes.
- Die Argumente jeder Option sind Konstanten. Eine Registrierung, die eine Closure, eine Methode oder eine Variable nennt, eine Option, die keine Konstante ist, und ein SDK-Aufruf außerhalb einer Registrierung auf Paketebene werden abgelehnt, jeweils mit Namen.
- `provisa.TableRef[Row]` ist eine Tabelle, die ein Command oder eine Query nimmt. Eine Doc-Kommentar-Quelle deklariert stattdessen ihren eigenen generischen Typ `TableRef`; Provisa kennt beide an ihrem Namen.
- Die Spaltenaliasse `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` und `Json` sind die Go-Typen, die sie nennen.
- `provisa.ReadContext` ist der Lesekontext, den eine SDK-Schreibweise nimmt, derselbe wie `provisa_services.ReadContext`; Provisa gibt einer Funktion beide.

### Rust {: #rust }

- Rust-Code ist ein Library-Crate. Provisa kompiliert Ihren Crate einmal pro Version des Codes mit der festgepinnten Rust-Toolchain in seinen Host. Eine `rust-version`, die neuer ist als diese Toolchain, wird abgelehnt.
- Tags stehen im `///`-Doc-Kommentar, jedes in einer eigenen Zeile, und Typen kommen aus der Signatur der Funktion. Eine `pub fn` an der Wurzel des Crates wird angeboten; eine Funktion in einem Modul oder eine, die nicht `pub` ist, nicht.
- Eine `@table`- oder `@stream`-Funktion nimmt nichts, eine Struktur ihrer Eingaben, ihren Lesekontext oder ihre Eingaben und dann ihren Lesekontext. Ein `Option`-Feld ist eine optionale Eingabe; jedes andere Feld ist erforderlich. Ein Command nimmt seine Parameter als Wert, nie geliehen.
- Der Lesekontext ist eine Struktur, die Sie deklarieren und `ReadContext` nennen, mit den Feldern des [Lesekontexts](#read-context), die Sie lesen. Provisa kennt sie an ihrem Namen und gibt ihr den Kontext, den serde daraus macht.
- Ein Feld wird so benannt, wie serde es benennt: `rename`, `rename_all`, `skip`, `flatten` und `default` werden gelesen.
- Ein `@table` gibt einen `Vec<T>` oder einen `impl Iterator<Item = T>` zurück. Ein `@stream` gibt einen Iterator zurück; ein Element, das ein `Result` ist, beendet den Stream mit seinem Fehler. Ein abschließendes `Result<T, E>` ist der Weg, wie eine Funktion scheitert.
- Ein Enum aus Unit-Varianten ist ein Enum aus ihren Namen. `DateTime` von chrono ist ein Zeitstempel, `NaiveDate` ein Datum, `Decimal` von rust_decimal ein numeric und `Value` von serde_json json.
- Eine Funktion ist weder `async` noch generisch.
- Ein `@loader` gibt eine Map vom Hash jedes Schlüssels auf die Zeilen dieses Schlüssels zurück, eine `HashMap<String, Vec<T>>` oder eine `BTreeMap`. Ein Lesevorgang der Tabelle, der nicht der eines Joins ist, liefert keine Schlüssel, und Provisa nimmt die Zeilen jedes Schlüssels, den die Funktion beantwortet.
- `@discover` wird nur aus einer Python-Code-Quelle gelesen.

Das bewertete Konto in Rust:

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

Der Tab SDK registriert die Funktion mit dem Crate `provisa-sdk`, einer gewöhnlichen Abhängigkeit in Ihrer `Cargo.toml` ohne eigene Abhängigkeiten. Eine Registrierung ist ein Makro, das an der Wurzel des Crates aufgerufen wird und eine `pub fn` an der Wurzel des Crates nennt. Provisa liest sie als die Tags, für die sie steht:

| Registrierung | Tag |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| Option `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| Command-Option `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| Tabellenoption `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa erkennt eine Registrierung an ihrem Pfad: `provisa_sdk::table!`, der Name, den Ihre `Cargo.toml` der Abhängigkeit gibt (`p = { package = "provisa-sdk", ... }` ergibt `p::table!`), ein `use provisa_sdk as p;` an der Wurzel oder ein Name, den ein `use provisa_sdk::{table}` oder `use provisa_sdk::*` an der Wurzel einbringt. Das eigene `use` eines Moduls wird nicht verfolgt.
- Der Compiler prüft die Signatur einer `table!`-, `stream!`-, `columns!`-, `on_start!`-, `on_stop!`- oder `health!`-Funktion gegen die Regeln ihres Tags und dass jede Option eine ist, die ihre Registrierung nimmt. Ihr `ReadContext` ist Ihr eigener Typ, daher prüft Provisa beim Lesen des Codes, dass eine Lesefunktion ihn nach ihren Eingaben nimmt. Eine Command-, Query- oder Change-Funktion kann beliebige Parameter nehmen, daher prüft Provisa diese beim Lesen des Codes.
- Der Wert jeder Option ist ein Literal. Eine Registrierung, die etwas anderes als eine Funktion bei ihrem Namen nennt, eine Option, die kein Literal ist, und ein SDK-Makro, das innerhalb eines Moduls oder einer Funktion aufgerufen wird, werden abgelehnt, jeweils mit Namen.
- Die Aliasse `Rows<T>`, `Batch<T>` und `Results<T>` sind `Vec<T>`, und `Stream<T>` ist `Box<dyn Iterator<Item = T>>`. Die Spaltenaliasse `Text`, `BigInt`, `Double` und `Boolean` sind `String`, `i64`, `f64` und `bool`.
- Das SDK hat kein `TableRef` oder `ReadContext`: Der Host dekodiert jedes Argument und den Lesekontext mit serde, und das SDK hat keine serde-Abhängigkeit. Deklarieren Sie Ihren eigenen generischen `TableRef`-Typ und Ihren eigenen `ReadContext`, wie es eine Doc-Kommentar-Quelle tut; Provisa kennt jeden an seinem Namen.

## Deployment {: #deployment }

### Dev-Modus und Worker {: #workers }

Eine Quelle läuft standardmäßig auf dem Provisa-Server; das ist der Dev-Modus.

- Ihr Code läuft in einem eigenen Worker-Prozess, einem pro Quelle und Version ihres Codes in jedem Provisa-Prozess, gestartet bei seinem ersten Aufruf.
- Ein Worker, der abstürzt, lässt die laufenden Aufrufe scheitern und nennt die Quelle und die Funktion. Der nächste Aufruf startet einen neuen.
- Ein Aufruf wird abgebrochen, wenn die Deadline seiner Anfrage verstreicht. Der Worker wird angewiesen, ihn zu stoppen, und die wartende Anfrage wird sofort freigegeben.

### Eine Tabelle lesen {: #reading-a-table }

Wie ein Lesevorgang Ihre Funktion erreicht, hängt davon ab, was er sonst noch liest:

- **Ein Lesevorgang allein auf den Tabellen einer Code-Quelle** geht direkt an Ihre Funktion. Nichts wird gelandet. Provisa ruft sie mit den Eingaben des Lesevorgangs und seinem Lesekontext auf und wendet die ganze Anweisung auf die Zeilen an, die sie zurückgibt.
- **Ein Lesevorgang, der andere Tabellen joint,** gehört der Federation-Engine. Die Tabelle einer Dev-Modus-Quelle wird dafür gelandet. Ihre Funktion erhält die Eingaben des Lesevorgangs und einen leeren Kontext und gibt dafür die ganze Tabelle zurück, die unter diesen Eingaben für die Cache-TTL der Tabelle gehalten wird.
- **Die Tabelle einer gebauten Quelle** in einem solchen Join wird live von ihrem entfernten Host gelesen, den die Engine als Postgres-Katalog anbindet. Der Host gibt Ihrer Funktion den Lesekontext des Teils der Anweisung, den die Engine ihm sendet. Sie wird stattdessen gelandet, wenn ihre Quelle repliziert oder mit Untergrenze gelesen wird, wenn die Tabelle dauerhaft gehalten wird, wenn sie eine Landing-TTL über 0 deklariert oder auf einer Engine, die keinen Host anbinden kann.

So oder so gelten Sichtbarkeit, Masken und Zeilenregeln für die Zeilen, wie bei jeder Tabelle. Sie übergeben Argumente so, wie Sie jeden Tabellenparameter übergeben: `_nf_`-Bedingungen in SQL, Feldargumente in GraphQL.

### Auf einem entfernten Host ausführen {: #running-on-a-remote-host }

Braucht Ihr Code eine Maschine, die der Server nicht ist, etwa eine GPU-Box oder einen Host in einem anderen Netz, bauen Sie sein Image und führen es dort aus. Die Quelle läuft dann im Built-Modus, und ihre Tabellen, Freigaben und Leser bleiben gleich.

**Das Image bauen.**

- Speichern Sie die Quelle zuerst im Dev-Modus, damit ihr Code gelesen und festgepinnt wird.
- Wählen Sie unter **Remote host** im Formular die Architektur (Linux x86-64 oder ARM64) und wohin das Image geht: eine der Container-Registries Ihrer Organisation (**Admin → Container registries**) oder ein Download.
- Provisa stellt das Image selbst zusammen, auf einer minimalen Basis, ohne Docker-Daemon: der Code bei seinem festgepinnten Hash, seine für diese Plattform aus seiner Lockfile über Ihre Paket-Registries installierten Abhängigkeiten, die festgepinnte Laufzeit und das Programm des Remote-Hosts. Nichts im Image läuft, während es gebaut wird.
- Das Tag des Images trägt den Code-Hash und die Version von Provisa, und seine Labels nennen die Laufzeit, den Code-Hash und die Exporte.

**Ausführen.** Das Formular zeigt einen Compose-Service für das Image. Laden Sie ein heruntergeladenes Image zuerst mit `docker load -i <file>`. Der Container lauscht auf 7443 und behält seine Identität auf seinem Volume. Den Host-Port wählen Sie mit `PROVISA_HOST_PORT`; der Service startet ohne ihn nicht.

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

Beim ersten Start gibt der Container in seinem Log eine Zeile aus, die mit `pairing code:` beginnt.

**Sein Speicher und sein Datenträger.** Der Container beantwortet jede Anweisung mit einem eingebetteten DuckDB, begrenzt durch drei Einstellungen: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` und `codesource.duckdb_spill_cap_mb`. Provisa gibt sie dem Container beim Pairing und bei jedem Aufruf mit, und der Container behält die letzten auf seinem Zustands-Volume, sodass er nach einem Neustart wieder begrenzt ist. Eine Anweisung, die mehr Speicher braucht, läuft auf das Spill-Volume aus. Die Obergrenze hält nur, wenn Sie dieses Volume mit dem Kontingent Ihrer Plattform darauf bemessen. Eine Anweisung, die das Volume füllt, wird abgelehnt, und die Ablehnung nennt `codesource.duckdb_spill_cap_mb`. Eine Quelle im Dev-Modus führt ihre Anweisungen im eigenen DuckDB von Provisa aus, unter demselben Speicher und denselben Threads, und lagert ohne Grenze in das Datenverzeichnis aus.

**Verbinden.**

- Geben Sie im Formular den Host ein, unter dem Provisa den Container erreicht, den Port, den Sie veröffentlicht haben, und den Pairing-Code. In einem gemeinsamen Docker-Netz oder in Kubernetes geben Sie den Namen des Containers oder Service und 7443 ein, ohne dass etwas veröffentlicht wird.
- Provisa koppelt sich mit dem Container über Mutual TLS. Der Code wird einmal verwendet; danach akzeptiert jede Seite nur noch die andere.
- Provisa prüft, dass der Container den Code der Quelle ausführt und seine Exporte anbietet, und schaltet die Quelle dann in den Built-Modus.
- Jeder Provisa-Prozess hält seine eigenen 8 Verbindungen zum Host, eine für jeden Aufruf, den er gleichzeitig ausführt, und wählt sich neu ein, wenn der Host nicht mehr antwortet. Solange er nicht antwortet, scheitern Lesevorgänge der Tabellen der Quelle und nennen den Host.

**Wenn sich der Code ändert.**

- Ein Container, der mit anderem Code zurückkommt, wird abgelehnt, bis ein Steward den Code prüft und ihn über das Formular neu festpinnt.
- Um den Code selbst zu ändern, schalten Sie die Quelle zurück auf Dev, speichern den neuen Code und bauen erneut.

### Dienste von Provisa {: #provisas-services }

Ihr Code kann ein Modul importieren, das Provisa auf dem Server immer bereitstellt: `provisa_services` in Python und Go, `@provisa/services` in Node.js, Bun und Deno. Nichts muss installiert werden, und es liegt in keiner Paket-Registry. Außerhalb von Provisa existiert es nicht, daher mocken Ihre Tests es.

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

In Go heißen die Aufrufe genauso, großgeschrieben (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), und jeder gibt zuletzt einen `error` zurück. Jeder Aufruf außer `ps.LLM.BaseURL` nimmt zuerst einen `context.Context`: Geben Sie Ihrer Funktion einen führenden `context.Context` und reichen Sie ihn weiter, denn er bindet den Aufruf an die Anfrage, die Ihr Code gerade bedient. Ihre `go.mod` muss das Modul nicht nennen. Um außerhalb von Provisa zu kompilieren, richten Sie es mit einem `replace provisa_services => ./mock` auf Ihren eigenen Mock; auf dem Server tritt das Modul von Provisa an seine Stelle.

| Aufruf | Was er tut |
|---|---|
| `secrets.get(name)` | Eines der deklarierten Secrets der Quelle, jetzt aus dem Vault gelesen. Siehe [Secrets](#secrets). |
| `settings.get(name, default)`, `settings.all()` | Die Einstellungen der Quelle, aus **Settings** in ihrem Formular, die ein Steward ändern kann, ohne den Code zu ändern. Eine fehlende ohne Standardwert löst einen Fehler aus. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | Der eigene Cache der Quelle, von jedem ihrer Worker geteilt. Ein Wert ist alles, was JSON halten kann, bis zu 1 MB, für `ttl` Sekunden oder bis zum Ersetzen gehalten. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | Die eigene Vektorsammlung der Quelle, für ihre eigenen Referenzdaten. Ein Element hat eine `id` und einen `text` oder einen `vector`; ein Text wird von einem der Vektormodelle Ihrer Organisation eingebettet. Sie kann Ihre regulierten Tabellen nicht durchsuchen, deren Daten den Code nur als Parameter erreichen. |
| `http.get(url)`, `http.post(url, ...)` | Ein Abruf, den Provisa für den Code ausführt, über den ausgehenden Proxy und die Zertifizierungsstellen der Bereitstellung. Der Host muss auf der Egress-Allowlist stehen, und jeder Abruf wird im Audit-Trail aufgezeichnet. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` in JavaScript) | Der LLM-Dienst von Provisa. Siehe [Ein Modell aufrufen](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | Die Datenqualität eines Datensatzes (`domain.table` oder seine Tabellen-ID) oder eines Datenprodukts, wie die Meta-Domäne sie der Rolle der Anfrage zeigt, die Ihr Code gerade bedient. Für einen Datensatz: die Checker-Tabellen, die ihn scannen, jeweils mit Beschreibung, Vertrag, zugewiesenem Produkt und letztem Lauf (sein Ergebnis, seine Zeit und die fehlgeschlagenen Prüfungen), und seine Profile mit dem letzten Lauf jedes einzelnen. Für ein Produkt: seine Zusagen, Erwartungen, Partnerprüfungen und Waisen. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Eine Logzeile und ein Metrikpunkt namens `code_source.<name>`, angehängt an die Anfrage, die Ihr Code gerade bedient. |

- Ein Aufruf, den der Dienst ablehnt, löst einen `ServiceError` aus, der den Dienst nennt und den Grund angibt.
- Die Dienste beantworten Code, der auf dem Provisa-Server läuft. Auf einem entfernten Host löst jeder Aufruf einen Fehler aus.

#### Secrets {: #secrets }

Ein Schlüssel für eine kostenpflichtige API gehört in den Vault Ihrer Organisation, nicht in den Code.

- Wählen Sie unter **Secrets** im Formular der Quelle die Organisations-Secrets, die der Code lesen darf. In einer Konfigurationsdatei listen Sie sie im Mapping der Quelle auf:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Ein Name allein ist das Organisations-Secret dieses Namens. Um stattdessen eine Umgebungsvariable der Bereitstellung zu lesen, geben Sie die Referenz an: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- Die Liste verweist auf den Vault und kopiert nie einen Wert, sodass eine Konfiguration, die ein Secret nennt, das noch niemand gespeichert hat, trotzdem lädt.

Ihr Code liest ein Secret mit `secrets.get(name)` oder direkt aus `$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` ist die eine Umgebungsvariable, die Ihr Code erhält. Die Anfrage geht durch denselben Egress-Proxy wie der übrige Datenverkehr, und der Proxy beantwortet sie selbst; nichts anderes von Provisa ist auf diesem Weg erreichbar.
- Die Adresse trägt ein Token, das nur der Worker dieser Quelle hält. Sie liest nur die Namen, die die Quelle auflistet, und hört auf zu funktionieren, wenn der Worker stoppt.
- Jedes Lesen löst das Secret in diesem Moment im Vault auf, sodass ein rotiertes Secret beim nächsten Lesen wirkt.
- Ein Name, den die Quelle nicht auflistet, wird abgelehnt, ebenso ein Secret, das sich nicht auflösen lässt. Die Ablehnung nennt das Secret, nie seinen Wert.
- Jedes Lesen wird im Audit-Trail der Organisation mit Quelle, Name und Zeit aufgezeichnet. Kein Wert wird je in ein Log geschrieben.
- Der Host, auf dem die API liegt, muss weiterhin auf der Egress-Allowlist stehen.

#### Ein Modell aufrufen {: #calling-a-model }

Ihr Code kann über Provisa ein Sprachmodell aufrufen, statt einen Anbieterschlüssel zu halten. `$PROVISA_SERVICES/llm/v1` ist ein OpenAI-kompatibler Endpunkt, sodass jedes OpenAI-SDK funktioniert, wenn seine Basis-URL dorthin zeigt. Die Adresse ist die Zugangsberechtigung, daher kann der Schlüssel, den das SDK verlangt, beliebiger Text sein.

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

- **Nach Rolle.** Nennen Sie ein Modell als `provisa:<role>`, und Sie erhalten das Modell, das Ihre Organisation dieser Rolle unter **Admin → AI Models** zuweist; es folgt dieser Wahl, wenn ein Administrator sie ändert. Sie können ein Modell auch direkt nennen, wenn es einer Rolle zugewiesen ist.
- **Embeddings.** `$PROVISA_SERVICES/llm/v1/embeddings` nimmt jedes Vektormodell Ihrer Organisation.
- Jedes andere Modell wird abgelehnt.
- Der Aufruf geht über die eigenen Anbieter, Endpunkte und Schlüssel Ihrer Organisation hinaus, und was er sendet, durchläuft zuerst die Redaktionsregeln von Provisa.
- Streaming wird nicht angeboten. Senden Sie `stream: false`, was der Standard ist.

## Schutzmaßnahmen {: #safeguards }

### Die Sandbox {: #the-sandbox }

- Ihr Code läuft in einem eigenen Worker-Prozess in einer Sandbox. Er kann seinen eigenen installierten Code lesen und sonst nichts auf dem Datenträger.
- Er erreicht nur die Hosts auf der Egress-Allowlist der Bereitstellung, über einen Proxy, den Provisa betreibt, und nie die eigenen Ports von Provisa.
- Ein Host, der die Sandbox nicht bereitstellen kann, weigert sich, den Worker zu starten, und nennt, was fehlt; Code läuft nie uneingeschränkt. Unter Windows werden Code-Quellen abgelehnt.
- Auf einem entfernten Host ist die Netzwerkrichtlinie des Containers die Egress-Grenze des Codes. Die Egress-Allowlist des Servers gilt für den Dev-Modus.

### Ablehnungen {: #refusals }

Jedes davon wird abgelehnt, wo möglich, bevor Ihr Code läuft:

- Ein unbekanntes Tag oder ein Typ, den Provisa nicht abbilden kann, jedes Problem einer Funktion auf einmal.
- Ein Lesevorgang, der einen erforderlichen Parameter weglässt.
- Eine `@table`- oder `@stream`-Funktion, deren Parameter nicht `(inputs, context)` sind, und eine `@loader`-Deklaration, die sie nicht nehmen kann.
- Ein Schreibvorgang auf eine Code-Tabelle ohne gebundenen Command, ein Update oder Delete einer ohne Primärschlüssel und zwei Commands, die zu einer Operation passen, ohne Tag dazwischen.
- Ein Paket mit Abhängigkeiten und ohne Lockfile.
- Ein Serververzeichnis außerhalb der erlaubten oder auf einem Server mit vielen Organisationen.
- Ein entfernter Host, der anderen Code ausführt, als an den die Quelle festgepinnt ist.
- Ein Secret, das die Quelle nicht auflistet, ein Modell, das nicht erlaubt ist, ein Dienstaufruf, den der Dienst nicht beantwortet.

### Messung und Obergrenzen {: #metering }

- Jeder Modellaufruf wird für die Quelle aufgezeichnet, mit dem Modell, seinen Tokens und seinen Kosten nach dem Eintrag des Modells unter **Polly model prices**, und in den Audit-Trail der Organisation geschrieben.
- Um zu begrenzen, was eine Quelle ausgibt, setzen Sie **LLM monthly cap** in ihrem Formular, in USD. In einer Konfigurationsdatei steht es im Mapping:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Eine Quelle mit Obergrenze kann nur Modelle aufrufen, die dort einen Preis haben.
- Sobald ihre Ausgaben für den Monat (UTC) die Obergrenze erreichen, werden ihre Aufrufe abgelehnt, bis der Monat wechselt. Aufrufe, die beim Erreichen der Obergrenze schon laufen, werden noch beendet, sodass der Monat knapp über der Obergrenze enden kann.

### Governance auf Ergebnissen {: #governance }

- Die Zeilen Ihrer Funktion werden gegen die Spalten der Tabelle geprüft.
- Sichtbarkeit, Masken und Zeilenregeln gelten dann für jeden Leser für sie, wie bei jeder Tabelle.
- Ihr Code sieht die Daten einer regulierten Tabelle nur als die Parameter, die ein Lesevorgang ihm gibt.

### Tracing {: #tracing }

- Jeder Aufruf Ihres Codes wird als Teil der Anfrage getraced, die ihn ausgelöst hat: die Funktion, ihre Art, wie viele Argumente sie erhielt (nie deren Werte), die Zeilen und Batches, die sie zurückgab, ihre Dauer und die CPU des Workers.
- Jeder Dienstaufruf wird genauso getraced.
- Bei normalem Trace-Detail stehen diese Angaben am Span der Anfrage; bei Debug-Detail ist jeder Aufruf ein eigener Span.
- Verwendet Ihr Code OpenTelemetry, treten seine Spans demselben Trace bei.

## Sprachreferenz {: #language-reference }

Die Referenz jeder Sprache listet jede Annotation, jeden Decorator, jedes Makro und jeden Typ auf, die ihre Resolver verwenden können, mit einem Beispiel.

### Python-Referenz {: #python-reference }

Ein Python-Resolver ist ein Modul, dessen Funktionen Docstring-Tags tragen. Importieren Sie nichts von Provisa, es sei denn, Sie wollen den Lesekontext, `TableRef` oder das optionale SDK.

#### Tags

Schreiben Sie jedes Tag in eine eigene Zeile im Docstring der Funktion oder verwenden Sie den Decorator `provisa_sdk`, der dieselbe Zeile für Sie an den Docstring anhängt.

**`@table`**

Die Funktion gibt die Zeilen einer Tabelle als beliebiges Iterable zurück: eine Liste, einen Generator oder ein asynchrones Iterable. Die Spalten stammen aus den Feldern des Rückgabetyps.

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

Ein `@table`, dessen Tabelle mit den Tags `a`, `b` und `c` registriert wird (siehe [Tags an einer Tabelle](#table-tags)).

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

Markiert eine `@table`-Funktion als Batch-Loader. Provisa ruft sie einmal pro Batch von Join-Schlüsseln auf und übergibt die Schlüssel im Lesekontext. Mit `@loader N` umfasst jeder Batch höchstens `N` Schlüssel.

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

Die Funktion ist ein Generator. Jede Zeile wird geliefert, sobald sie yielded wird, auf Oberflächen, die Subscriptions bedienen.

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

Die Funktion läuft als Mutation.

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

Bindet einen Command an eine Art von SQL-Schreibvorgang auf `TABLE`. Verwenden Sie es, wenn zwei Commands zur selben Schreibsignatur passen und Provisa wissen muss, welcher welcher ist.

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

Ein Command, dessen Art `query` ist. Verwendet für Code-Resolver und für Commands, die Zeilen zurückgeben.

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

Eine Batch-Spaltentransformation. Jeder Parameter ist eine Eingabespalte – eine Liste von Werten in Zeilenreihenfolge – und die Funktion gibt pro Eingabezeile ein Ergebnisobjekt zurück.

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

Markiert die Funktion, die die gelandete Tabelle eines Code-Resolvers inkrementell aktuell hält. Jedes Argument steht in einer eigenen Tag-Zeile.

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

Wird einmal aufgerufen, wenn der Code startet. Nimmt nichts oder ein Mapping der Einrichtungswerte der Quelle.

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

Wird einmal aufgerufen, wenn der Code stoppt. Nimmt nichts.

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

Gibt den Status des Codes als Text zurück. Wird periodisch aufgerufen, um den Worker zu prüfen.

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

Deklariert einen Einrichtungswert, den der Code braucht. Wer die Quelle hinzufügt, füllt ihn aus. Stapeln Sie eines pro Wert. Mit `:secret` wird der Wert als Zugangsdatum behandelt und nie in der UI angezeigt.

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

Eine einzelne Funktion, deren Rückgabewert – ein `provisa_services.Discovered` – beim Lesen Tabellen, Queries und Commands erzeugt. Die erzeugten Elemente teilen sich eine Handler-Funktion pro Art.

Das SDK hat keinen `@discover`-Decorator: Schreiben Sie es in den Docstring. `@discover` gibt es nur in Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Parametertypen {: #parameter-types }

| Parameter | Typ | Hinweise |
|---|---|---|
| Eingaben | Dataclass, `TypedDict`, `NamedTuple`, Pydantic-Modell oder jede Klasse mit annotierten Feldern | Jedes Feld ist ein Tabellenparameter. Ein Feld ohne Standardwert ist erforderlich. |
| Lesekontext | `provisa_services.ReadContext` | Trägt `filters`, `order_by`, `limit`, `columns` und `keys`. |
| Tabellenargument | `provisa_services.TableRef[Row]` | Nur für `@command` und `@query`. Die Felder des Zeilentyps deklarieren die Eingabespalten. |

#### Spaltentypen {: #column-types }

| Python-Typ | Spaltentyp |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (nur einzelnes Feld) | json |

#### Ergebnistyp-Aliasse {: #result-type-aliases }

Diese stammen aus `provisa_sdk`; jeder ist ein Alias seines Standard-Python-Äquivalents.

| Alias | Entspricht | Verwendung |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | Rückgabetyp von `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | asynchroner Rückgabetyp von `@table` |
| `Stream[R]` | `Iterator[R]` | Rückgabetyp von `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | asynchroner Rückgabetyp von `@stream` |
| `Batch[T]` | `list[T]` | Parametertyp von `@columns` |
| `Results[R]` | `list[R]` | Rückgabetyp von `@columns` |

---

### Node-Referenz {: #node-reference }

Ein Node-Resolver ist ein TypeScript-Bundle. Tags stehen in JSDoc-Kommentaren; Typen kommen aus TypeScript. Das optionale Paket `@provisa/sdk` umhüllt jede Funktion mit einem Branded Type, sodass Ihr Type Checker sie an die Regeln ihres Tags halten kann, bevor Provisa den Code liest.

#### Tags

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

`{ loader: 50 }` ist `@loader 50`.

**`@stream`**

Die Funktion ist ein asynchroner Generator.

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

Schreiben Sie jede Zeile in den JSDoc-Kommentar. Kein SDK-Wrapper.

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

Die Funktion nimmt nichts oder die Einrichtungswerte: die Werte, die ihre `@requires`-Tags nennen.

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

Node liest jedes Tag, das Python liest, außer `@discover`, das nur aus einer Python-Code-Quelle gelesen wird.

#### Parametertypen {: #parameter-types_1 }

| Parameter | Typ | Hinweise |
|---|---|---|
| Eingaben | Jedes TypeScript-Interface oder jeder Typ-Alias | Jede Eigenschaft ist ein Tabellenparameter. Eine optionale Eigenschaft (`?`) oder eine mit Standardwert darf weggelassen werden. |
| Lesekontext | `ReadContext` aus `@provisa/services` | Trägt `filters`, `order_by`, `limit`, `columns` und `keys`. |
| Tabellenargument | `TableRef<Row>` aus `@provisa/services` | Nur für `@command` und `@query`. |

#### Spaltentyp-Aliasse {: #column-type-aliases }

Diese stammen aus `@provisa/sdk`; jeder ist ein Alias seines TypeScript-Äquivalents.

| Alias | TypeScript-Typ | Spaltentyp |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Ergebnistyp-Aliasse {: #result-type-aliases_1 }

| Alias | Entspricht | Verwendung |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | Rückgabetyp von `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | asynchroner Rückgabetyp von `@table` |
| `Batch<T>` | `T[]` | Parametertyp von `@columns` |

---

### Go-Referenz {: #go-reference }

Ein Go-Resolver ist ein Paket. Tags stehen im Doc-Kommentar; Typen kommen aus der Signatur der Funktion. Exportierte Top-Level-Funktionen werden angeboten; Methoden und nicht exportierte Funktionen nicht. Das optionale Modul `provisa.dev/sdk/go` registriert Funktionen mit ihren Tags, sodass der Compiler Signaturen zur Build-Zeit prüfen kann.

Eine Funktion, die nach ihrer Eingabestruktur einen `provisa_services.ReadContext` (oder den `provisa.ReadContext` des SDK) nimmt, erhält den Lesekontext. Go bietet `@discover` nicht an.

#### Tags

**`@table`**

Eine `@table`-Funktion nimmt zuerst einen optionalen `context.Context`, dann ihre Eingabestruktur und ihren Lesekontext, jeweils weggelassen oder nicht; sie gibt `[]T`, `([]T, error)`, `iter.Seq[T]` oder `iter.Seq2[T, error]` zurück.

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

Ein `@table`, dessen Tabelle mit den Tags `a`, `b` und `c` registriert wird (siehe [Tags an einer Tabelle](#table-tags)).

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

Ein `@loader` ist ein `@table`, das den Lesekontext nimmt, dessen `Keys` die Schlüssel des Joins sind, der Hash jedes Schlüssels auf seine Eingaben. Er gibt `map[string][]T` zurück, jeden Hash auf die Zeilen dieses Schlüssels. Mit `@loader N` umfasst jeder Batch höchstens `N` Schlüssel.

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

Eine `@stream`-Funktion gibt `iter.Seq2[T, error]` zurück. Ein Element, das mit einem Fehler ungleich nil geliefert wird, beendet den Stream.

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

`@update` und `@delete` werden genauso geschrieben, mit `provisa.Update` und `provisa.Delete`.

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

Für Go nicht angeboten: `@discover` wird nur aus einer Python-Code-Quelle gelesen, und eine damit markierte Go-Funktion wird namentlich abgelehnt.

#### Feldbenennung {: #field-naming }

Felder werden so benannt, wie `encoding/json` sie benennt: das Struct-Tag `json` oder der Go-Feldname, wenn es keines gibt. Ein `string`-Typ mit benannten Konstanten ist ein Enum dieser Werte. `time.Time` ist ein Zeitstempel.

#### Spaltentyp-Aliasse {: #column-type-aliases_1 }

Diese stammen aus `provisa.dev/sdk/go`.

| Alias | Go-Typ | Spaltentyp |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Besondere Typen {: #special-types }

`provisa.NoInputs` steht für `I`, wenn eine `Table`- oder `Stream`-Funktion keine Eingabestruktur nimmt. `provisa_services.ReadContext`, in einer SDK-Schreibweise `provisa.ReadContext`, ist der Lesekontext. `provisa.TableRef[Row]` ist der Typ für ein reguliertes Tabellenargument; eine Doc-Kommentar-Quelle deklariert stattdessen ihren eigenen generischen Typ `TableRef`, den Provisa ebenfalls am Namen kennt.

---

### Rust-Referenz {: #rust-reference }

Ein Rust-Resolver ist ein Library-Crate. Tags stehen in `///`-Doc-Kommentaren; Typen kommen aus der Signatur der Funktion. Nur `pub fn`-Elemente an der Wurzel des Crates werden angeboten. Der optionale Crate `provisa-sdk` registriert Funktionen mit ihren Tags als Konstanten zur Compile-Zeit, und der Compiler hält jede Funktion an die Form ihres Tags.

Rust-Funktionen sind weder `async` noch generisch. Rust liest jedes Tag, das Python liest, außer `@discover`, das nur aus einer Python-Code-Quelle gelesen wird.

#### Tags

Schreiben Sie jedes Tag in eine eigene Zeile des Doc-Kommentars der Funktion oder registrieren Sie die Funktion mit einem SDK-Makro an der Wurzel des Crates.

**`@table`**

Die Funktion gibt die Zeilen einer Tabelle zurück: einen `Vec<T>`, einen `impl Iterator<Item = T>` oder eines von beiden in einem `Result`. Sie nimmt nichts, ihre Eingabestruktur, ihren Lesekontext oder ihre Eingabestruktur und dann ihren Lesekontext.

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

Markiert eine `@table`-Funktion als Batch-Loader. Provisa ruft sie einmal pro Batch von Join-Schlüsseln auf und übergibt die Schlüssel in den `keys` des Lesekontexts, den Hash jedes Schlüssels auf den Schlüssel. Mit `@loader N` umfasst jeder Batch höchstens `N` Schlüssel.

Ein Rust-Loader gibt eine Map vom Hash jedes Schlüssels auf die Zeilen dieses Schlüssels zurück, eine `HashMap<String, Vec<T>>` oder eine `BTreeMap`. Ein Lesevorgang der Tabelle, der nicht der eines Joins ist, liefert keine Schlüssel; die Funktion beantwortet ihre eigenen Eingaben unter einem beliebigen Schlüssel, und Provisa nimmt die Zeilen jedes Schlüssels.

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

Die Funktion gibt einen Iterator zurück, und jede Zeile wird geliefert, sobald sie yielded wird, auf Oberflächen, die Subscriptions bedienen. Ein Element vom Typ `Result<T, E>` beendet den Stream mit seinem Fehler. Sie nimmt, was eine `@table`-Funktion nimmt.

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

Ein Command nimmt seine Parameter als Wert, jeden mit serde dekodiert. Ein abschließendes `Result` ist der Weg, wie er scheitert.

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

Bindet einen `@command` an eine Tabelle des Codes als Insert, Update oder Delete dieser Tabelle.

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

Ein Command, dessen Art eine Query ist. Ein Parameter vom Typ `TableRef<Row>` nimmt eine regulierte Tabelle, deren Spalten die Felder von `Row` sind. Deklarieren Sie `TableRef` in Ihrem Crate; Provisa kennt es am Namen.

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

Eine Batch-Spaltentransformation: Jeder Parameter sind die Werte einer Eingabespalte, ein `Vec`, und das Ergebnis enthält pro Eingabezeile eine Zeile.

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

Die Funktion, die die gelandete Tabelle `T` aktuell hält, gegeben der Cursor ihres letzten Laufs. Jedes Argument steht in einer eigenen `@change`-Zeile.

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

Wird einmal aufgerufen, wenn der Code startet, mit nichts oder den Einrichtungswerten als einer Map von Name auf Wert.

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

Wird einmal aufgerufen, wenn der Code stoppt. Sie nimmt nichts.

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

Gibt den Status des Codes als Text zurück. `ok` oder `healthy` ist gesund; jeder andere Text sagt, was nicht stimmt.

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

Deklariert einen Einrichtungswert, den der Code braucht, oder ein Secret. Im SDK sind `requires` und `secret` Optionen jeder Registrierung außer `on_stop!` und `health!`.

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

#### Parametertypen {: #parameter-types_2 }

| Parameter | Typ | Hinweise |
|---|---|---|
| Eingaben | Eine Struktur, die `Deserialize` ableitet | Für `@table` und `@stream`. Jedes Feld ist ein Tabellenparameter; ein `Option`-Feld ist optional. |
| Lesekontext | Eine Struktur, die der Code deklariert und `ReadContext` nennt | Für `@table` und `@stream`, nach den Eingaben. Deklarieren Sie die Felder von `filters`, `order_by`, `limit`, `columns` und `keys`, die Sie lesen. |
| Tabellenargument | Eine generische Struktur, die der Code deklariert und `TableRef<Row>` nennt | Nur für `@command` und `@query`. Die Felder des Zeilentyps deklarieren die Eingabespalten. |
| Command-Parameter | Jeder Typ, den serde dekodiert, als Wert genommen | Nie geliehen. |

#### Feldbenennung {: #field-naming_1 }

Felder werden so benannt, wie serde sie benennt: `rename`, `rename_all`, `skip`, `flatten` und `default` werden alle gelesen. Ein Enum aus Unit-Varianten wird zu einem Enum aus seinen Variantennamen (oder deren `rename`-Werten).

#### Spaltentyp-Aliasse {: #column-type-aliases_2 }

Diese stammen aus `provisa-sdk`.

| Alias | Rust-Typ | Spaltentyp |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Für Spalten vom Typ timestamp, date, numeric und json verwenden Sie `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` und `serde_json::Value` direkt.

#### Ergebnis- und Stream-Typ-Aliasse {: #result-and-stream-type-aliases }

| Alias | Entspricht | Verwendung |
|---|---|---|
| `Rows<T>` | `Vec<T>` | Rückgabetyp von `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | Rückgabetyp von `@stream` |
| `Batch<T>` | `Vec<T>` | Parametertyp von `@columns` |
| `Results<T>` | `Vec<T>` | Rückgabetyp von `@columns` |

Das SDK hat keine serde-Abhängigkeit und deklariert daher weder `TableRef` noch `ReadContext`. Deklarieren Sie beide in Ihrem Crate; Provisa kennt sie am Namen.

---

### Spark-Referenz {: #spark-reference }

Eine Spark-Quelle hat kein Skript. Sie ist eine Verbindung zu einem Cluster, und was der Cluster hält, wird aus seinem Katalog bereitgestellt. Logik, die der Cluster nicht hält, ist eine gewöhnliche Python-Code-Quelle: Ihre Funktionen öffnen die Sitzung einer Spark-Quelle über den Namen der Quelle und laufen auf dem Cluster dieser Quelle.

Die Python-Code-Quelle braucht den Spark-Connect-Client unter ihren eigenen Abhängigkeiten: `pyspark-client`, in der Version des Spark des Clusters. PyPI führt ihn nur als sdist, und eine Code-Quelle installiert nur Wheels, liefern Sie also sein Wheel mit dem Code aus, benannt nach Pfad und Hash in der `requirements.txt` des Codes, oder stellen Sie das Wheel aus dem Paketindex der Organisation bereit. Der Worker erreicht den Cluster über seinen Egress-Proxy, daher muss der Host des Clusters auf der Egress-Allowlist stehen ([die Sandbox](#the-sandbox)), wie bei jeder Adresse, die der Code aufruft.

#### Eine Sitzung öffnen {: #opening-a-session }

`provisa_services.spark.session(name)` gibt eine `SparkSession` auf dem Cluster der Spark-Quelle `name` zurück: dem eigenen Cluster der Quelle oder dem Standard-Spark-Cluster der Organisation, wenn die Quelle keinen nennt, mit seinem gespeicherten Zugangsdatum. Provisa zeichnet jede geöffnete Sitzung im Audit-Trail der Organisation auf.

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

#### Regulierte Tabellen auf dem Cluster {: #governed-tables-on-the-cluster }

Eine `@query` kann regulierte Provisa-Tabellen als `TableRef`-Parameter nehmen. `provisa_services.spark.dataframe(session, table)` liest die Tabelle über Arrow Flight SQL als die aufrufende Rolle und übergibt ihre Zeilen der Sitzung als `DataFrame`, sodass der Cluster nur die Zeilen und Spalten sieht, die diese Rolle lesen darf.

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

#### Aufrufe {: #calls }

| Aufruf | Was er liefert |
|---|---|
| `provisa_services.spark.session(name)` | Eine `SparkSession` auf dem Cluster der Spark-Quelle `name`, mit ihrem gespeicherten Zugangsdatum. |
| `provisa_services.spark.dataframe(session, table)` | Ein reguliertes `TableRef`-Argument als `DataFrame` auf dieser Sitzung, gelesen über Arrow Flight SQL als die aufrufende Rolle. |

#### Spaltentypen {: #column-types_1 }

Es gelten dieselben Python-Typabbildungen wie für jeden Python-Resolver. Siehe die Tabelle der Spaltentypen in der [Python-Referenz](#python-reference).

