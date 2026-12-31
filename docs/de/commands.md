# Commands

Ein Befehl ist eine registrierte, gesteuerte Funktion, die externe Berechnung unter die Governance, das Audit und die Lineage von Provisa bringt. Die Federation-Engine verarbeitet SQL nativ. Ein Befehl deckt die Berechnung ab, die SQL nicht ausdrücken kann, etwa einen Anreicherungs-Microservice, ein Python-Modell, ein Shell-Skript oder eine native gespeicherte Prozedur der Datenbank. Sie registrieren ihn einmal, und jede Client-Oberfläche (GraphQL, pgwire-SQL, REST, Arrow Flight, gRPC, Bolt/Cypher) kann ihn unter identischer Governance aufrufen.

Befehle sind eine der Arten, Geschäftslogik in Provisa zu schreiben. Siehe [Geschäftslogik in Provisa](business-logic.md).

Ein Befehl ist ein **geregeltes RPC**. Seine Ein- und Ausgaben sind deklariert, typisiert, validiert, verfolgt und in die Lineage eingebunden. Ein Ad-hoc-ETL-Schritt, ein ungesteuerter curl-Aufruf oder ein Subprozess hat nichts davon.

Jeder Command gibt ein Dataset zurück, eine Liste typisierter Zeilen. Die Zeilen einer Mutation beschreiben, was sich geändert hat. Ein Command, der ohne Ausgabespalten deklariert ist, gibt ein leeres Dataset zurück.

## Implementierungsarten {: #implementation-kinds }

Dies sind die `impl_kind`-Werte, die Sie am häufigsten registrieren:

| `impl_kind` | Transport |
| --- | --- |
| `source_procedure` | Native Stored Procedure auf einer registrierten Quelle |
| `source_operation` | Eine Schreiboperation einer OpenAPI-, externen GraphQL- oder gRPC-Quelle, unverändert durchgereicht (siehe [Schreiboperation einer externen Quelle](#a-remote-sources-write-operation)) |
| `source_query` | Die eigene Abfragesprache der Quelle: eine MongoDB-Aggregationspipeline oder natives SQL auf einer relationalen Quelle (siehe [Natives SQL auf einer relationalen Quelle](#native-sql-on-a-relational-source)) |
| `script` | Lokaler Subprozess, dem JSON über stdin zugeführt wird, liest JSON von stdout |
| `http` | HTTP/S-Endpunkt; JSON-Request-Body, JSON-Antwort |
| `grpc` | gRPC unary; proto-lose JSON-Brücke |
| `python` | In-Process-Python-Callable (`module:attr`) |

`script` und `python` sind Host-Code: Sie laufen auf dem eigenen Host des Servers, und ein Deployment erlaubt sie nur, wenn sein Betreiber Host-Code einschaltet (siehe [Host-Code](#host-code)).

Adressierung (der Katalog-`name` und `function_name`) ist entkoppelt von `binding` (Transport und
Ort). Tauschen Sie das Binding aus, und die Governance, Lineage und Aufrufer-Verträge des Commands bleiben
unverändert.

## Argumentarten {: #argument-kinds }

Jedes Argument deklariert eine `arg_kind`:

| `arg_kind` | Verhalten |
| --- | --- |
| `column_value` | Skalar; direkt im Request-Payload übergeben |
| `table_ref` | Lazy; Provisa übergibt den Namen der Tabelle; der Dienst ruft die Daten ab |
| `result_set` | Eager; Provisa liest die Relation und sendet ihre Zeilen |

`http`- und `grpc`-Commands **müssen** mindestens ein `table_ref`- oder `result_set`-Argument deklarieren.

Ein Relationsargument, das als Tabelle angegeben wird, nennt sie mit ihrem logischen Namen, dem `schema.table`, unter dem eine SQL-Anweisung sie liest (zum Beispiel `pet_store.pets`). Eine `result_set`-Tabelle wird über die regulierte Pipeline als die aufrufende Rolle gelesen, sodass die Zeilenfilter, Masken und Spaltensichtbarkeit dieser Rolle gelten und nur die deklarierten Spalten des Arguments gelesen werden. Eine physische Referenz `source.schema.table` oder jeder Name, unter dem SQL keine Tabelle bereitstellt, wird mit HTTP 400 abgelehnt, unter Nennung der Form, die gilt. Ein `result_set` kann auch als Abfrage angegeben werden, die auf dieselbe Weise läuft, oder als JSON-Array von Zeilen.

Ein `@command` oder `@query` einer Code-Quelle liest ein `table_ref` selbst. Die Referenz, die er erhält, enthält den Namen der Tabelle, ihre deklarierten Spalten, `connection` (eine PostgreSQL-Verbindung: `host`, `port`, `user`, `password`, `database`, `sslmode`) und `sql`, die Anweisung, die diese Spalten liest. Das Passwort ist ein Token, das für genau diesen Aufruf ausgestellt und an die aufrufende Rolle gebunden wird, sodass die Tabelle über die regulierte Pipeline als diese Rolle gelesen wird und eine Spalte, die die Rolle nicht sehen kann, nicht verfügbar ist. Die Verbindung geht an den Listener für ausgestellte Tokens, `server.minted_pgwire_port`, der nichts anderes akzeptiert; es ist der eine Port von Provisa, den die Sandbox einer Code-Quelle erreichen darf, und einem entfernten Host, etwa einem Spark-Cluster, wird die Adresse `server.hostname` gegeben. Eine Go-Quelle deklariert diese Felder in ihrer eigenen `TableRef`-Struktur. Ein externer Command, der nur skalare Argumente erhält, würde einmal pro Zeile aufgerufen, was Batching zunichtemacht. Der Dispatcher weist diese Konfiguration zum Aufrufzeitpunkt zurück (422).

Ein Argument kann einen `default` deklarieren. Ein Aufruf auf jeder Oberfläche kann dieses Argument weglassen, und es nimmt den Standardwert; ein Argument ohne einen ist erforderlich, und ein Aufruf, dem es fehlt, wird unter Nennung des Arguments abgelehnt. Der Standardwert wird beim Speichern des Commands gegen den Typ des Arguments geprüft.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

Ein Command, der eine Menge zurückgibt (deklariert über `output_columns` und `return_schema`), ist eine tabellenwertige Funktion. Verwenden Sie ihn in einer `FROM`-Klausel oder einem `JOIN`.

## Commands aufrufen {: #calling-commands }

Die folgenden Beispiele verwenden `label_pets` und `random_python_set`, zwei `python`-Commands aus der Demo. `random_python_set` nimmt primitive Argumente und gibt erfundene Zeilen zurück. `label_pets` nimmt ein `result_set`-Argument (eine Pet-Relation) plus optionale skalare Argumente und gibt abgeleitete Spalten zurück.

### 1. Nur primitive Argumente {: #1-primitive-arguments-only }

Übergeben Sie ein SQL-Literal, wo ein Command einen Skalar erwartet. Provisa liest es so, wie PostgreSQL ein Literal unbekannten Typs liest: mit der eigenen Eingabefunktion des deklarierten Parameters. `random_python_set('10')` liest `'10'` als Ganzzahl, die Umwandlung, die `SELECT '10'::integer` ausführt. Das Literal `'5.5'`, an einen `double`-Parameter übergeben, wird zur Gleitkommazahl `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

Ein Literal, das sich nicht umwandeln lässt, löst mit dem Fehlercode von PostgreSQL aus:

| SQLSTATE | Bedeutung | Beispiel |
| --- | --- | --- |
| `22P02` | Ungültige Eingabesyntax für den Typ | `random_python_set('abc')` → keine Ganzzahl |
| `22003` | Wert außerhalb des Bereichs des Typs | `random_python_set('99999999999')` → zu groß für `integer` |
| `22008` | Wert des Datums-/Zeitfelds außerhalb des Bereichs | ein Datums-Command, aufgerufen mit `'2026-13-01'` |

Werte, die keine Literale sind, etwa ein Cypher-String oder ein SQL-`TRUE`, werden unverändert gegen den deklarierten Typ geprüft.

### 2. Ein Dataset-Argument {: #2-one-dataset-argument }

Ein `result_set`-Argument akzeptiert drei Formen, die alle nur die deklarierten Spalten des Arguments lesen und die Sicherheit auf Zeilenebene und die Spaltenmasken der aufrufenden Rolle anwenden.

Provisa liest die Relation ganz, bis zur harten Zeilengrenze des Aufrufers. Für Rollen mit einem `max_rows`-Limit gilt diese Grenze; für Rollen ohne eines gilt das Standardlimit des Servers. Eine Relation, die die Grenze überschreitet, wird abgelehnt, bevor der Command läuft.

**Logischer bereitgestellter Name.** Der Name muss `schema.table` sein, der Name, unter dem SQL sie im bereitgestellten Modell liest. Physische dreiteilige Namen (`source.schema.table`) werden abgelehnt.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**Abfragetext.** Jeder `SELECT`-, `WITH`- oder `VALUES`-Ausdruck funktioniert. Die Abfrage läuft über dieselbe regulierte Pipeline, als die aufrufende Rolle. Ist dem Aufruf keine Rolle zugeordnet, scheitert die Übergabe einer Abfrage mit `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**JSON-Zeilen.** Übergeben Sie ein JSON-Array von Zeilenobjekten, wenn die Daten bereits im Speicher liegen oder aus einer externen Quelle kommen.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

Die gleichen drei Formen funktionieren über GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight und MCP. Übergeben Sie den Wert als String unter dem Namen des Arguments.

Ein `table_ref`-Argument funktioniert anders: Es akzeptiert nur einen Namen `schema.table`. Provisa übergibt diesen Namen (plus ein ausgestelltes Token und Verbindungsdetails) an den Callable, der die Daten selbst abruft. Die Übergabe eines Abfrage-Strings oder eines JSON-Arrays an ein `table_ref`-Argument scheitert mit `functions.table_ref_not_a_table`.

### Eine Abfrage als Dataset-Argument komponieren {: #composing-a-query-as-a-dataset-argument }

Ein Command-Aufruf funktioniert auch als Abfrageform-Wert eines `result_set`-Arguments. Die innere Abfrage läuft zuerst; ihre Zeilen werden als materialisiertes `result_set` an den äußeren Command übergeben.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

Jeder Command läuft durch seine eigene Prüfung des I/O-Vertrags. Das Ergebnis der inneren Abfrage wird zu einem Dict `{"kind": "result_set", "columns": [...], "rows": [...]}`, das der äußere Command als sein Argument `input` erhält.

### 3. Mehrere Dataset-Argumente {: #3-multiple-dataset-arguments }

Deklariert ein Command mehr als ein `result_set`-Argument, trifft jedes in der Python-Payload unter seinem eigenen Namen ein. Die Funktion liest sie unabhängig voneinander und kann sie joinen oder zusammenführen, wie sie es braucht.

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

Registriert mit zwei `result_set`-Argumenten:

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

Rufen Sie ihn mit zwei Tabellenreferenzen auf, eine pro Argument:

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

Übergeben Sie in GraphQL und REST jedes Argument nach Namen:

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. Ein Dataset plus primitive Argumente {: #4-a-dataset-plus-primitive-arguments }

Mischen Sie `result_set`- und `column_value`-Argumente frei. Provisa bereitet jedes Argument der Relationsart vor, indem es die genannte Tabelle materialisiert oder referenziert, und reicht dann Skalare unverändert durch.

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

Der SQL-Aufruf übergibt die Tabelle als erstes Argument und Skalare als typisierte Literale danach:

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

Lassen Sie Argumente mit Standardwerten weg, nehmen sie ihre deklarierten Werte:

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. Das Session-Argument {: #5-the-session-argument }

Python-Commands erhalten neben der Payload ein zweites Argument: ein Session-Objekt, das den Aufrufkontext trägt. Nutzen Sie es, um Ausgabezeilen mit der Trace-ID zu markieren, nach der aufrufenden Rolle zu verzweigen oder Audit-Informationen zu schreiben, die sich mit dem Aufruf-Trace verbinden lassen.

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

Das Session-Objekt hat vier Felder:

| Feld | Typ | Beschreibung |
| --- | --- | --- |
| `correlation_id` | `str` | Die Trace-ID des Aufrufs. Audit-Zeilen joinen darauf zurück. |
| `identity` | `str` | `"definer"` oder `"invoker"`: unter welcher Identität der Aufruf läuft. |
| `role_id` | `str \| None` | Die ID der aufrufenden Rolle. |
| `token` | `str` | Ein kurzlebiges Token für die ausgestellte pgwire-Sitzung. |

Die Session ist schreibgeschützt. Sie können ihre Rolle oder ihr Token nicht aus dem Command heraus ändern.

## Der Dataset-Vertrag {: #the-dataset-contract }

Jedes `table_ref`- oder `result_set`-Argument kann einen **Eingabe-Spaltenvertrag** deklarieren: eine geordnete,
IR-typisierte Liste von Spalten in `FunctionArgument.columns`. Der Command selbst deklariert einen
**Ausgabe-Spaltenvertrag** in `Function.output_columns`.

Beide Verträge werden bei jedem Aufruf laut fehlschlagend validiert:

- **Eingabe (nur result_set):** Nach der Materialisierung validiert Provisa die Zeilen gegen die
  deklarierten Spalten. Zusätzliche Felder, fehlende Felder und falsche Typen lösen alle HTTP 422 aus.

- **Ausgabe:** Vom Command zurückgegebene Zeilen werden gegen `output_columns` validiert, bevor sie
  den Aufrufer erreichen.
- **Enge Projektion:** Wenn ein Eingabevertrag deklariert ist, projiziert das Lesen einer Tabelle
  **nur diese Spalten** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`) statt `SELECT *`.

### Das IR-Typvokabular {: #the-ir-type-vocabulary }

Spaltentypen in Verträgen verwenden die kanonischen IR-Typnamen:

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

Gängige Aliase werden automatisch aufgelöst (`varchar` → `text`, `int4` → `integer`, `jsonb` → `json`,
usw.).

`return_schema` ist die **GraphQL-Projektion** von `output_columns`. Maßgeblich ist `output_columns`, also deklarieren Sie es für Validierung und Lineage und ergänzen `return_schema` für die Erzeugung der GraphQL-Typen.

## Einen Command verfassen {: #authoring-a-command }

### Konfigurationsdatei {: #config-file }

Dieses Beispiel ist ein `python`-Befehl, er wird also nur geladen, wo Host-Code erlaubt ist (siehe [Host-Code](#host-code)).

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

Die gRPC-Variante (`enrich_grpc_set`) folgt demselben Muster, gibt aber `impl_kind: grpc` an und ein `binding` mit den Schlüsseln `target` und `method` statt `callable`:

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

### Was ein Command über sich aussagt {: #command-hints }

Ein Aufrufer will oft wissen, wie sich ein Command verhält, bevor er es aufruft, besonders wenn der Aufrufer ein KI-Modell ist. Sie können vier Dinge deklarieren, jedes `true` oder `false`:

| Hinweis | Bedeutung bei true |
|---|---|
| `deterministic` | Dieselbe Eingabe ergibt dieselbe Antwort |
| `idempotent` | Zweimal aufzurufen bewirkt nicht mehr als einmal |
| `reversible` | Was es ändert, lässt sich rückgängig machen |
| `reaches_outside` | Es ruft einen Dienst auf, den Provisa nicht betreibt |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

Ein weggelassener Hinweis gilt als nicht deklariert. Hinweise informieren nur den Aufrufer. Kein Recht und keine Genehmigung hängt von einem ab. MCP-Clients erhalten `idempotent`, `reversible` und `reaches_outside` als Tool-Annotationen. In SQL sind alle vier Spalten von `meta.tracked_functions` und `meta.tracked_webhooks`.

Ein [Agent](define-an-agent.md), der als Command aufgerufen wird, deklariert `deterministic` nie. Provisa ermittelt es aus den Schritten des Agenten.

Provisa ergänzt, was es selbst sehen kann. Es weiß, ob der Command schreibt und ob darin ein Modell verwendet wurde, und frühere Aufrufe liefern die übliche Dauer und die üblichen Kosten. Auf der Seite Commands sehen Sie beides zusammen.

### Admin-UI {: #admin-ui }

Das Command-Formular unter **Einstellungen → Commands** enthält einen Pro-Dataset-Eingabespalten-Editor (eine Zeile
pro deklarierter Spalte, mit einem IR-Typ-Selektor) und einen Ausgabespalten-Editor. Speichern Sie das Formular, um
den Command ohne Konfigurations-Neuladen zu registrieren oder zu aktualisieren.

## Inline-Komposition {: #inline-composition }

Befehle können **innerhalb** einer größeren SQL-Anweisung stehen, wo Sie sie joinen, in Unterabfragen nutzen oder projizieren; `SELECT * FROM fn(args)` ist nur die einfachste Form. Die Ausnahme ist die Schreiboperation einer Remote-Quelle, denn sie wird für sich allein aufgerufen (siehe [Warum er nicht komponierbar ist](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

Bevor Governance, Validierung oder Routing läuft, erkennt die Pipeline registrierte Command-Aufrufe,
führt jeden über den gemeinsamen geregelten Executor aus (sodass der I/O-Vertrag und das Identitätsmodell exakt
wie bei einem direkten Aufruf gelten), und schreibt die Aufrufstelle in eine typisierte lokale Relation um.

Die Substitution ist größenadaptiv: bis zu 1.000 Zeilen wird das Ergebnis als typisierte `VALUES`-Liste inline eingefügt;
darüber wird es als benannte lokale Relation in der Engine registriert.

Eine lokalisierte Anweisung routet normal. Einzelquellen-Abfragen bleiben auf der Quelle; nur echt
quellenübergreifende Abfragen gehen zur Föderations-Engine.

## Schreiboperation einer externen Quelle {: #a-remote-sources-write-operation }

Eine OpenAPI-, externe GraphQL- oder gRPC-Quelle bietet Schreiboperationen an. Wird eine davon als Command registriert, ist sie von jeder Oberfläche aus aufrufbar, geregelt und auditiert. Das Hinzufügen der Quelle registriert keine davon; Sie registrieren die gewünschten einzeln, so wie Sie Tabellen registrieren.

Was eine Quelle anbietet:

| Quellentyp | Angebotene Operationen | Operationsname |
| --- | --- | --- |
| `openapi` | Jede Nicht-GET-Operation in der Spezifikation | Die `operationId` |
| `graphql_remote` | Jedes Feld des externen Typs `Mutation` | Der Feldname |
| `grpc_remote` | Jede als Mutation klassifizierte Methode | `Service.Method` |

### Eines registrieren {: #register-one }

1. Öffnen Sie **Modell → Befehle** und fügen Sie einen Command hinzu.
2. Wählen Sie die externe Quelle. Das Formular wechselt zu einer Operationsauswahl, die auflistet, was die Quelle anbietet.
3. Wählen Sie die Operation, eine Domäne und die Rollen, die sie aufrufen dürfen.
4. Schalten Sie optional **Erfordert Genehmigung** ein und füllen Sie das Feld **Schreibt Tabelle**.

Über die Admin-GraphQL-API listet `availableFunctions(sourceId, schemaName)` die Operationen auf. Der Schemaname ist je nach Quellentyp `openapi`, `graphql` oder `grpc_remote`.

Alles Weitere ergibt sich aus der Operation, was immer das Formular sendet. Provisa überschreibt diese Felder:

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

Jedes Argument ist als `json` typisiert. Die Argumente der Operation sind ihre OpenAPI-Pfadparameter (plus `body`, wenn die Operation einen Request-Body entgegennimmt), ihre GraphQL-Mutationsargumente oder ihre gRPC-Anfragefelder. Eine Operation, die die Quelle nicht anbietet, wird mit 422, `functions.operation_not_offered`, abgelehnt.

### Aufruf {: #calling-it }

Provisa formt, typisiert oder prüft die Eingabe nicht. Jedes Argument geht unverändert und mit der Zugangsberechtigung der Quelle an den externen Dienst, und dessen Antwort kommt unverändert zurück. Provisa regelt, wer aufrufen darf, in welcher Domäne, ob eine Genehmigung nötig ist, und protokolliert den Aufruf.

So erhält der externe Dienst die Argumente:

- **OpenAPI.** Pfadparameter füllen die Pfadvorlage. `body` ist der JSON-Request-Body. Jedes andere Argument kommt in den Query-String.
- **GraphQL.** Argumente werden als typisierte Variablen gesendet, jeweils mit dem Typ deklariert, den das externe Schema vorgibt. Die Mutation fragt die skalaren und Enum-Felder der Antwort zurück, ebenso die der darin enthaltenen Objekte bis zu zwei Ebenen tief.
- **gRPC.** Die Argumente werden zur Anfragemeldung der `Service.Method`.

Die Antwort sind die Zeilen des Commands: ein Objekt ist eine Zeile, eine Liste von Objekten sind ihre Zeilen, alles andere ist eine Zeile `{"result": ...}`.

Bei GraphQL ist der Command ein Mutation-Feld und seine Antwort der JSON-Skalar.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

Auf den SQL-Oberflächen (pgwire und die übrigen, die SQL durchreichen) schreiben Sie jedes Argument als JSON-Literal in einer Zeichenkette. `'{"title": "x"}'` ist ein Objekt, `'"text"'` eine Zeichenkette, `'3'` eine Zahl. Ein Literal, das kein gültiges JSON ist, scheitert mit 422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

Senden Sie bei REST per POST ein JSON-Objekt mit Argumenten an `/data/rest/{domain}/commands/{command}`. Ein `json`-Argument wird in der erzeugten Spezifikation als beliebiger Wert dokumentiert.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### Ablehnungen {: #refusals }

Die Ablehnung des externen Dienstes kommt so zurück, wie er sie formuliert hat.

| Externer Dienst | Provisa antwortet |
| --- | --- |
| Lehnt den Aufruf ab (HTTP 4xx, GraphQL-`errors`, ein abgelehnter gRPC-Aufruf) | 422, `functions.remote_refused`, mit `remote_status` und `answer` |
| Schlägt fehl (HTTP 5xx) | 502, `functions.remote_refused` |

Ob die Zugangsberechtigung der Quelle die Operation ausführen darf, entscheidet der externe Dienst beim Aufruf der Operation. Provisa kann bei der Registrierung keinen Schreibvorgang ausprobieren, ohne ihn auszuführen.

### Genehmigung {: #approval }

Schalten Sie **Erfordert Genehmigung** ein, und jeder Aufruf wird dem Genehmigungs-Hook der Bereitstellung vorgelegt, bevor er läuft. Er läuft nur, wenn der Hook genehmigt.

- Kein Hook konfiguriert: 403, `functions.approval_unavailable`.
- Der Hook lehnt ab: 403, `functions.approval_denied`, mit der Begründung des Hooks.

Der Hook erhält den Aufrufer, die Rolle, den Namen des Commands und seine Argumente. Siehe [ABAC-Genehmigungs-Hook](security.md#abac-approval-hook). Das Flag wird als `Function.requires_approval` gespeichert, und die Prüfung gilt für jeden Command, der es setzt.

### Schreibt Tabelle {: #writes-table }

Tragen Sie im Feld **Schreibt Tabelle** die Tabelle ein, in die die Operation schreibt, als `schema.table`. Es muss eine registrierte Tabelle der eigenen Quelle des Commands sein, sonst wird das Speichern mit 422, `actions.written_table_not_registered`, abgelehnt. Die Einstellung ist optional.

Nach jedem Aufruf, den der externe Dienst annimmt, behandelt Provisa ihn als Schreibvorgang auf diese Tabelle. Es verwirft die zwischengespeicherten Antworten der Tabelle, markiert die materialisierten Sichten darauf als veraltet, sendet das Änderungsereignis, führt die Commands aus, die bei ihrer Änderung laufen, und lädt die Tabelle neu, wenn sie im Hot-Bestand gehalten wird.

Wird die Tabelle aus ihrem Replikat der ganzen Tabelle gelesen (die Einstellungen des Betreibers legen sie dorthin, oder die Engine kann ihre Quelle nicht direkt lesen), wird nach dem Aufruf ein Aufbau des Replikats angefordert, mit dem Grund `write`. Leser behalten das alte Replikat, bis das neue an seine Stelle tritt. Eine zeilenweise replizierte Tabelle oder eine mit einer Parameterspalte hat kein ganzes Replikat, das neu aufzubauen wäre.

### Warum er nicht komponierbar ist {: #why-it-cannot-be-composed }

Eine Schreiboperation ist eine Aktion. Sie transformiert keine Daten, und eine View oder materialisierte View, die eine enthielte, führte den Schreibvorgang bei jedem Lesen oder Aktualisieren aus. Deshalb steht der Aufruf allein. `SELECT * FROM create_issue(...)` für sich allein führt ihn aus, und derselbe Aufruf innerhalb einer größeren Anweisung wird abgelehnt, wo immer er steht, ob in einem Join, einer Unterabfrage oder einer Projektion.

Eine View oder materialisierte View, deren Definition eine aufruft, wird beim Speichern abgelehnt. Eine Definition, die sich nicht parsen lässt, wird ebenfalls abgelehnt, solange irgendeine Schreiboperation registriert ist, da sich nicht zeigen lässt, dass sie keine aufruft.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

Eine Quelloperation ist auch kein Lineage-Knoten. Lineage wird aus dem SQL von Views und Abfragen gelesen, wo ein Befehl als Knoten erscheint, und keine gespeicherte Definition kann eine Quelloperation aufrufen.

## Natives SQL auf einer relationalen Quelle {: #native-sql-on-a-relational-source }

Ein `source_query`-Command auf einer relationalen Quelle hält SQL, geschrieben im eigenen Dialekt dieser Quelle. Er läuft direkt auf der Quelle, über die Verbindung, die Provisa bereits für sie hält. Die Federation-Engine sieht den Text nie, und die semantische Schicht ebenso wenig. Nutzen Sie ihn, wenn die Arbeit ins eigene SQL der Quelle gehört, etwa ein mehrstufiger Schreibvorgang oder eine herstellerspezifische Erweiterung.

Das Binding hält den Text als `sql`. Es kann eine Anweisung oder mehrere sein, getrennt durch Semikola:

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

Wählen Sie in der Admin-UI **Native SQL (relational source)** als Implementierung, dann die Quelle und das SQL.

### Argumente {: #arguments }

Schreiben Sie ein Argument als `{{name}}`, wie bei einem Pipeline-Command und einem Statement-Command. Jeder Aufruf wandelt den Wert in den deklarierten Typ des Arguments um und sendet ihn als gebundenen Parameter an die Datenbank. Ein Wert wird nie in den SQL-Text geschrieben, sodass `it's; DROP TABLE public.orders; --` als dieser String gespeichert wird. Sie können ein Argument beliebig oft verwenden; jedes Vorkommen bindet denselben Wert.

### Eine Transaktion {: #one-transaction }

Die Anweisungen laufen der Reihe nach, in einer Transaktion auf der Quelle. Scheitert eine Anweisung, wird keine festgeschrieben. Gelingen alle, werden alle festgeschrieben. Der Aufruf beantwortet die Zeilen der letzten Anweisung, geprüft gegen die deklarierten Ausgabespalten des Commands wie bei jedem Command. Ein Command, der keine Ausgabespalten deklariert (`output_columns: []`), beantwortet nichts.

Der Command öffnet und schreibt seine eigene Transaktion fest. Ein `BEGIN` oder `COMMIT`, das ein Client um den Aufruf sendet, bewirkt nichts, wie bei jedem Command. Ein Aufruf erreicht eine Quelle.

### Art und geschriebene Tabelle {: #kind-and-written-table }

Provisa parst natives SQL nicht, um zu entscheiden, was es tut. Der Command ist eine Query oder eine Mutation, weil Sie ihn so deklarieren, und die Tabelle, die er schreibt, ist die, die Sie in `writes_table` nennen. Nach einem Aufruf eines Commands, der eine nennt, behandelt Provisa den Aufruf als Schreibvorgang auf dieser Tabelle, so wie bei der [Schreiboperation einer externen Quelle](#writes-table). Die gecachten Antworten der Tabelle werden verworfen, und die materialisierten Sichten darüber werden als veraltet markiert.

### Eine Query liest, eine Mutation schreibt {: #a-query-reads-and-a-mutation-writes }

Ein als Query deklarierter Command läuft in einer schreibgeschützten Transaktion, sodass die Datenbank selbst ihn am Schreiben hindert. Enthält sein Text ein `INSERT`, `UPDATE`, `DELETE` oder einen anderen Schreibvorgang, lehnt PostgreSQL ihn mit `read_only_sql_transaction` (SQLSTATE 25006) ab. Der Aufruf scheitert mit diesem Fehler, und nichts wird festgeschrieben. Die Schreibschutz-Einstellung endet mit der Transaktion, sodass der nächste Aufruf auf derselben Verbindung lesend und schreibend beginnt. Ein als Mutation deklarierter Command läuft lesend und schreibend.

### Ein schreibender Command wird für sich aufgerufen {: #a-writing-command-is-called-on-its-own }

Ein als Mutation deklarierter nativer SQL-Command kann nicht in einer größeren SQL-Anweisung komponiert werden, etwa einem Join oder einer Unterabfrage, und auch nicht in der Definition einer Sicht oder einer materialisierten Sicht. Er würde bei jedem Lesen der Anweisung oder jeder Aktualisierung der Sicht schreiben, sodass Provisa die Anweisung oder die Definition ablehnt und den Command nennt. Rufen Sie ihn für sich auf, wie in `SELECT * FROM add_pair(10, 11, 'north')`. Ein als Query deklarierter nativer SQL-Command kann weiterhin komponiert werden.

### Governance {: #governance }

Der Aufruf wird so reguliert wie der Aufruf einer Stored Procedure. Die Rolle muss `command_execution` halten, dem Command zugewiesen sein und seine Domäne erreichen. Bei eingeschaltetem **Requires approval** entscheidet der Freigabe-Hook des Deployments über jeden Aufruf. Provisa prüft die Anweisungen nicht einzeln.

### Was beim Speichern abgelehnt wird {: #what-is-refused-when-you-save-it }

Der Text wird vom eigenen Tokenizer des Quelldialekts in Anweisungen zerlegt. Ein Semikolon in einem String in Anführungszeichen, einem Dollar-Quoted-Body oder einem Kommentar beendet keine Anweisung. Ein Command wird mit 422, `actions.native_sql_invalid`, abgelehnt, wenn der Text:

| Der Text | Warum |
| --- | --- |
| `{{x}}` nennt und der Command kein Argument `x` deklariert | Jeder Name muss ein Argument sein |
| Nie ein deklariertes Argument nennt | Jedes Argument muss verwendet werden |
| `{{x}}` in einem String in Anführungszeichen enthält | Es ließe sich nur füllen, indem der Wert in den Text geschrieben wird |
| Einen Treiberparameter wie `$1` enthält | Schreiben Sie das Argument als `{{name}}` |
| Eine Anweisung hat, die mit `BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` oder `ABORT` beginnt | Der Command führt seine eigene Transaktion aus |
| Vom Tokenizer nicht gelesen werden kann, etwa ein nicht abgeschlossener String | Er lässt sich nicht in Anweisungen zerlegen |
| Auf einer nicht relationalen Quelle liegt | Natives SQL läuft auf einer relationalen Quelle |
| Auf einem relationalen Quelltyp liegt, auf dem native SQL-Commands noch nicht laufen | Die Meldung nennt den Typ |

Native SQL-Commands laufen auf PostgreSQL-Quellen.

## Commands und Lineage {: #commands-and-lineage }

Weil jeder Command seine Eingabe- und Ausgabespalten deklariert, schließt sich die Spaltenebene-Lineage **über
die undurchsichtige Command-Grenze hinweg**. Die Lineage-Engine wendet einen Taint-Closure an: jede deklarierte Ausgabe-
spalte leitet sich von jeder deklarierten Eingabespalte ab.

Die Breite Ihres Eingabevertrags bestimmt die Präzision dieses Abschlusses. Eine schmale Eingabe, die nur die Spalten enthält, die der Command braucht, ergibt einen engen, lesbaren Lineage-Kegel. Wer jede Spalte der Quellrelation deklariert, fächert breit über jede Ausgabe auf. Das bleibt korrekt, denn keine Lineage geht verloren, verwischt aber die Nachvollziehbarkeit.

Als Faustregel gilt: Übergeben Sie die kleinste Projektion, die der Command braucht, und geben Sie nur abgeleitete Spalten zurück. Unverändert durchgereichte Eingaben weiten den Taint-Kegel, also lassen Sie sie weg.

Siehe [Lineage](lineage.md), um zu erfahren, wie Command-Knoten im DAG erscheinen und wie man sie liest.

## Egress-Allowlist

Befehle vom Typ `http` und `grpc` rufen externe Endpunkte auf. Jeder Zielhost muss auf der `udf_egress_allowlist` des Deployments stehen. Loopback (`localhost`, `127.0.0.1`, `::1`) ist immer erlaubt. Ohne Allowlist wird jeder externe Ausgang mit HTTP 403 verweigert, und es gibt keinen stillen Standardwert.

## Host-Code {: #host-code }

Ein `python`-Befehl ruft ein `module:attr` im Prozess des Servers auf, und ein `script`-Befehl startet einen Unterprozess auf dem Host des Servers. Beide laufen mit allem, was der Server erreichen kann: seinem Speicher, seinen Zugangsdaten, seinen Dateien und seinem Netzwerk. Bösartiger, fehlerhafter oder gieriger Code kann all das lesen, den Server aushungern oder ihn zum Absturz bringen. Der Modelleintrag des Befehls enthält nur einen Verweis auf den Code (`module:attr` oder den Pfad des Skripts), daher reist der Code selbst nicht mit dem Modell, wenn das Modell in eine andere Umgebung befördert wird.

Die Deployment-Einstellung `commands.allow_host_code` regelt beide Arten. Sie ist standardmäßig aus. Solange sie aus ist:

- wird das Registrieren eines Befehls beider Arten abgelehnt, ob über die Admin-API oder aus einer Konfigurationsdatei;
- wird das Ändern eines Befehls auf eine der beiden Arten abgelehnt;
- wird der Aufruf eines bestehenden Befehls beider Arten abgelehnt, mit HTTP 403 und dem Code
  `functions.host_code_refused`.

Nur der Betreiber kann sie setzen. Sie steht auf der Seite Deployment-Einstellungen unter Sicherheit und kann auch in der Konfigurationsdatei oder der Umgebung gesetzt werden:

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

[Code-Quellen](code-sources.md) sind die geregelte Alternative: Ihr Code läuft in einer Sandbox, ist auf eine Version festgelegt und wird mit dem Modell befördert.

### Sandbox der Code-Quelle vs. python im Prozess {: #code-source-sandbox-vs-python-in-process }

Ein Worker einer Code-Quelle läuft unter der Prozess-Sandbox des Betriebssystems. Unter macOS wendet `sandbox-exec` ein Deny-all-Profil an, das nur Lesezugriffe auf deklarierte Verzeichnisse und Netzwerkzugriff über den Egress-Proxy erlaubt. Unter Linux beschränkt Landlock den Dateisystemzugriff, und ein seccomp-Filter blockiert die Erzeugung neuer Sockets außer TCP. In beiden Fällen kann ein Worker keine beliebigen Dateien lesen, nicht ins Dateisystem schreiben und keine Adresse außerhalb der Allowlist des Egress-Proxys anwählen.

Ein `python`-Command (`impl_kind: python`) funktioniert anders. Er läuft im Prozess auf dem Server, ohne Worker und ohne Sandbox. Er hat denselben Zugriff wie der Serverprozess selbst. Nutzen Sie `python`-Commands nur, wenn Sie den Callable kontrollieren und ihm vertrauen. Code-Quellen sind die richtige Wahl für vom Benutzer gelieferten Code oder jeden Code, den Sie sandboxen, versionieren und mit dem Modell befördern wollen.

## Aufruf-Tracing {: #invocation-tracing }

Jeder Aufruf erzeugt einen Trace, unabhängig vom Ergebnis. Der Trace enthält Befehlsname, Transportart, Identitätsmodell (DEFINER oder INVOKER), Referenzen auf Eingaberelationen, Rollen-ID und Ausgabekardinalität. Der Dispatcher erzeugt ihn, also kann kein `impl_kind` ihn umgehen.

## In den Explorern öffnen {: #opening-in-the-explorers }

Folgen Sie dem Cypher- oder SPARQL-Link eines Commands von der Seite Commands oder aus der Command-Liste einer Tabelle, läuft die Abfrage sofort. Sie sehen die Ergebnisse unmittelbar, ohne einen zusätzlichen Run-Schritt.

Ein Mutations-Command öffnet sich im Cypher-Explorer ohne zu laufen. Der Explorer hält ihn unausgeführt, weil seine sofortige Ausführung den Schreibvorgang durchführen würde. Füllen Sie etwaige Parameter aus und führen Sie ihn dann bewusst aus.

## Deklarationen von Code-Quellen {: #code-source-declarations }

Die Exporte einer Code-Quelle werden über Tags in ihren Dokumentationskommentaren zu Commands und Tabellen. Ein mit `@command` markierter Export ist eine Mutation; `@query` ist ein Lesevorgang.

In Node.js sind die Tags JSDoc-Kommentarzeilen über der Funktion:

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

In Python, Go und Rust sind die Tags Zeilen im Docstring oder Doc-Kommentar:

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

Ein nicht erkanntes Tag ist ein Fehler beim Lesen des Bundles. Die Quelle wird abgelehnt, und jedes unbekannte Tag wird namentlich aufgelistet. Standard-JSDoc-Tags (`@param`, `@returns` usw.) werden in Node.js-Quellen neben denen von Provisa akzeptiert; Python, Go und Rust akzeptieren nur die Tags von Provisa.

Die Beschreibung, die Sie im Docstring oder JSDoc-Kommentar schreiben, wird zur Beschreibung des Commands in der UI und in der erzeugten API-Dokumentation.

## CLI: provisa metadata export

`provisa metadata export` ist ein Job der Shell-Ebene und läuft außerhalb des geregelten RPC-Wegs. Er stößt die bedarfsgesteuerte Metadaten-Veröffentlichung des laufenden Servers an, indem er an `/admin/syncing/publish` sendet, die Veröffentlichung, die **Publish now** auf der Seite Context Sync ausführt, an jeden Eintrag, dessen Richtung Export einschließt.

Nutzen Sie ihn für zeitgesteuerte Exporte aus cron oder CI, wenn der konfigurierte Zeitplan
`reconcile_cron` nicht feingranular genug ist:

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

Exit 0 = vollständige Veröffentlichung. Exit 1 = teilweise Veröffentlichung oder Verbindungsfehler.

Die vollständige Flag-Referenz, Auth-Optionen, Hostbenennung bei Mandantenfähigkeit und ein
cron-Beispiel finden sich unter [Metadatenexport: Von der Kommandozeile](metadata-export.md#from-the-command-line).

Commands erscheinen in der Git-Projektion jeder Umgebung. Unter [Umgebungen](environments.md) steht, wie ein Command und seine Tag-Zuweisungen Merge und Pull überstehen.

## Command-Bindings für eine Bibliothek anlegen, die Sie schon nutzen {: #creating-command-bindings-for-a-library-you-already-use }

### Was ein Command-Binding ist {: #what-a-command-binding-is }

Ein Command-Binding ist der Name, den ein Command oder eine Funktion in einer bestimmten Sprache verwendet. Jeder Command erhält auf jeder Oberfläche, die Provisa bereitstellt, ein erzeugtes Standard-Binding: SQL, Cypher, GraphQL, REST, MCP, SPARQL und die anderen. Benennen Sie ein Binding in einer Sprache um oder schließen Sie den Command ganz aus einer Sprache aus, geben Sie eine ausdrückliche Deklaration ab. Lassen Sie eine Sprache in der Deklaration weg, erscheint der Command dort unter seinem erzeugten Namen.

SPARQL ruft einen Command über eine `SERVICE`-Klausel auf, die seine SPARQL-Bindung nennt:

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

Jedes Tripel gibt einem Argument einen Literalwert, und ein Argument mit Standardwert darf fehlen. Jede Ausgabespalte, die der Command deklariert, bindet die Variable ihres Namens, und ein Null lässt diese Variable ungebunden. Ein Command, der Daten ändert oder keine Ausgabespalten deklariert, wird abgelehnt, ebenso jeder andere Dienst.

SQL ist die eine Sprache, die Sie nicht ausschließen können. Jede andere Oberfläche kompiliert zu SQL, sodass ein Command, der nur auf Cypher ausgerichtet ist, trotzdem ein SQL-Binding hat.

Eine Variante, die eine andere Ergebnisform zurückgibt, ist ein eigener Command. Gibt `apoc.text.join` von APOC einen einfachen String zurück, Ihr allgemeiner Command `text_join` aber eine Zeilenmenge, sind das zwei Commands mit zwei Implementierungen. Ergebnisse in der Form zu liefern, die der Aufrufer erwartet, ist die Verantwortung des Command-Entwicklers. Ein Command-Binding ist ein Name. Argumente, Governance und Freigaben werden einmal am Command deklariert, und jedes Binding teilt sie.

Ein Begriff, den man getrennt halten sollte: Ein Term-Binding hängt einen Ontologiebegriff an eine Spalte und ist auf dem Tab **Bound columns** der Spalte sichtbar. Das ist ein anderer Mechanismus. Schreiben Sie immer „Command-Binding“ voll aus.

### Eine Vorlage für das Ergebnis {: #a-template-for-the-result }

Die MCP-Bindung eines Command kann eine Vorlage nennen: eine HTML-Datei, in der das Ergebnis des Command gezeigt wird, mit den Ausgabespalten, die sie braucht. Setzen Sie sie im Tab Bindings des Command oder in der Konfigurationsdatei:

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

Das Speichern wird unter Nennung der Spalte abgelehnt, wenn der Command eine Spalte nicht zurückgibt, die die Vorlage braucht. Eine Spalte mit Alias wird unter ihrem Alias gebraucht, dem Namen, den die Zeilen tragen.

Ein Client, der MCP Apps unterstützt, öffnet die Vorlage mit den Zeilen, die der Aufrufer lesen darf, und der Chat von Provisa tut das auch. Jeder Client erhält diese Zeilen außerdem als Tabelle in der Antwort des Tools. Ein Command mit Vorlage steht als Tool in der kurzen Tool-Liste ebenso wie in der vollständigen.

Die Vorlage zeigt, was der Command zurückgegeben hat. Ihre Skripte und Stile müssen in der Datei stehen: Die Seite wird mit einer Content-Policy ausgeliefert, die jede äußere Adresse blockiert, und eine Anfrage, die sie an den Client stellt, wird abgelehnt.

### Wie viel Arbeit ist das? {: #how-much-work-is-it }

Das hängt davon ab, wo die Bibliothek läuft.

| Bibliothek | Command-Art | Aufwand |
| --- | --- | --- |
| Ein reiner SQL-Skalarausdruck | SQL-Ausdrucksvorlage | Minuten |
| Eine Python-Bibliothek | `python`-Command | Klein |
| Alles, was von der Kommandozeile aufrufbar ist | `script`-Command | Klein |
| Ein vorhandener Dienst in einer anderen Sprache | `http`- oder `grpc`-Command | Mäßig; Sie betreiben den Dienst |
| Ein Plugin, das an eine andere Laufzeit gebunden ist (z. B. eine Neo4j-Erweiterung in Java) | Registrieren Sie dieses System als Provisa-Quelle und fragen Sie es an Ort und Stelle ab | Kommt darauf an |

Ein ausgearbeitetes Beispiel pro Zeile.

**SQL-Ausdrucksvorlage.** `apoc.text.join(list, sep)` von APOC verbindet eine Liste zu einem String. Das SQL-Äquivalent ist `array_to_string`. Deklarieren Sie es als Funktion mit einer SQL-Ausdrucksvorlage, geben Sie dem Cypher-Command-Binding seinen APOC-Namen und lassen Sie den Transpiler den Rest erledigen:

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

Der Transpiler schreibt `{list}` und `{sep}` beim Speichern der Funktion in den Dialekt jeder Engine um. Eine fehlerhafte Vorlage scheitert, wenn Sie sie speichern.

**Python-Bibliothek.** Angenommen, Sie wollen `langdetect` als regulierte Funktion zugänglich machen. Richten Sie einen `python`-Command auf einen Callable in Ihrer Codebasis:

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

`python`-Commands laufen im Prozess auf dem Serverhost. Der Betreiber muss Host-Code zuerst einschalten (siehe [Host-Code](#host-code)).

**Script-Command.** `pdfinfo` ist ein CLI-Werkzeug. Ein `script`-Command umhüllt es:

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

Wie `python` erfordern `script`-Commands die Einstellung `allow_host_code` des Betreibers.

**HTTP- oder gRPC-Dienst.** Ein Sentiment-Scoring-Modell steht hinter einem HTTP-Endpunkt. Registrieren Sie es als `http`-Command und fügen Sie seinen Host der Egress-Allowlist hinzu:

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

**Eine andere Laufzeit.** Ist eine Prozedur in ein anderes System eingebettet, etwa eine Graph-Traversierung, die als Neo4j-Erweiterung in Java geschrieben ist, besteht der direkte Weg darin, dieses System als Provisa-Quelle zu registrieren und es an Ort und Stelle abzufragen. Provisa föderiert die Ergebnisse mit dem Rest Ihres Modells, ohne Daten zu kopieren.

### Governance {: #governance_1 }

Jeder Command läuft unter seinen eigenen Freigaben. Der Aufrufer muss Rechte sowohl an der Domäne als auch am Command halten. Eine Funktion, die als SQL-Ausdrucksvorlage deklariert ist, ist anders: Sie läuft innerhalb der regulierten Abfrage statt als separater Aufruf und trägt genau dieselbe Sicherheit auf Zeilenebene wie der Rest der Anweisung. So oder so liest eine Bibliothek eines Drittanbieters, die eine emulierte Funktion aufruft, nie Zeilen, die die Rolle des Aufrufers nicht sehen kann.

### Das APOC-Set, das Provisa mitliefert {: #the-apoc-set-provisa-ships }

Cypher-Werkzeuge und Agent-Frameworks rufen APOC auf, bevor sie Cypher schreiben. Die Neo4j-Integration von LangChain liest zum Beispiel das Schema des Graphen mit `apoc.meta.data`. Provisa liefert die APOC-Aufrufe, die diese Werkzeuge machen, als Command-Deklarationen auf demselben Mechanismus mit, in `provisa/core/apoc_commands.yaml`. Jeder ist in Cypher an seinen APOC-Namen gebunden, in SQL unter seinem eigenen Namen angeboten und aus GraphQL, REST, MCP und SPARQL ausgeschlossen.

| Art | APOC-Namen | Wie er läuft |
| --- | --- | --- |
| Introspektion | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | Ein `builtin`-Command, beantwortet aus der Label-Map der handelnden Rolle |
| Funktionen | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf`; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten`; `apoc.map.fromLists`; `apoc.date.currentTimestamp`; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | Eine `sql_expression`-Funktion, mit der Abfrage gepusht |
| Traversierung | `apoc.path.expand`, `apoc.path.subgraphNodes` | Kompiliert zu dem Muster variabler Länge, das sie ablaufen, demselben rekursiven SQL |
| Pfade | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | Ein `builtin`-Command, der die Beziehungen Schritt für Schritt unter der handelnden Rolle liest |
| Virtuelle Knoten und Beziehungen | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Teil der Cypher-Sprache, in das SQL der Anweisung kompiliert |

Ein `builtin`-Command führt Code aus, der mit Provisa ausgeliefert wird und in seinem Binding genannt ist:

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

Ein Argument kann einen Standardwert deklarieren, sodass ein Aufruf es weglassen kann: `apoc.meta.data()` ohne Argument nimmt seine Standardkonfiguration, wie ältere LangChain-Versionen es aufrufen.

Ein Command, der innerhalb einer größeren Cypher-Anweisung aufgerufen wird, nennt die Spalten, die er liefert, und der Rest der Anweisung liest sie. Das ist die Anweisung, die LangChain sendet:

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

Das Governance-Modell übernimmt das Filtern. Eine Rolle, die `Employees` lesen kann, aber nicht `Payroll`, sieht `Employees` und seine Beziehungen im Ergebnis. `Payroll` fehlt, und kein Cypher, das LangChain als Nächstes erzeugt, kann darauf verweisen. Zählungen in der Antwort sind null, weil ein Schema-Lesevorgang die Daten nie scannt.

Die Pfadprozeduren nehmen einen Startknoten, den die Anweisung mit einem Label gematcht hat, ein Label, an dem der Lauf endet, und eine begrenzte Tiefe. Ein Beziehungstyp wird hinaus (`TYPE>`), hinein (`<TYPE`) oder in beide Richtungen durchlaufen, wenn der Lauf am eigenen Label des Starts endet:

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

Ein virtueller Knoten oder eine virtuelle Beziehung existiert nur in der Antwort der Anweisung, die sie erzeugt. Damit zeichnen Sie zum Beispiel einen Pfad als einzelne Kante:

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

Es wird nichts geschrieben, weder im Modell noch in der Graph-Sitzung, daher braucht die Anweisung kein Schreibrecht. Die angegebenen Eigenschaften sind die Werte, die Ihre Rolle liest, mit angewendeten Masken. Die Enden können Knoten des Modells, Knoten Ihrer Graph-Sitzung oder andere virtuelle Knoten sein. Die Seite Graph zeichnet ein virtuelles Element wie jedes andere, und sein Detail sagt, dass es virtuell ist.

| Name | Argumente | Formen |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | Funktion, und Prozedur, die `node` liefert |
| `apoc.create.vNodes` | `labels`, eine Liste von `props` | Prozedur, die für jede Map einen `node` liefert |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | Funktion, und Prozedur, die `rel` liefert |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | Funktion: eine virtuelle Kopie eines Knotens mit den von Ihnen genannten Eigenschaften |
| `apoc.path.elements` | `path` | Funktion: die Knoten und Beziehungen des Pfads in einer Liste, der Reihe nach |

Jedes virtuelle Element hat eine eigene ID, eine negative Zahl, die kein gespeicherter Knoten und keine gespeicherte Beziehung hat. Zwei mit demselben Typ, denselben Enden und Eigenschaften sind dasselbe Element. In Neo4j erzeugt jeder Aufruf ein neues, und `apoc.create.virtual.fromNode` behält die ID des kopierten Knotens.

Eine Funktion mit Namensraum, an die keine Funktion gebunden ist, etwa `apoc.util.sleep`, wird abgelehnt. Die Prozeduren, die außerhalb des Modells wirken, stehen mit ihren Ausweichlösungen auf der Seite zur Cypher-Konformität. Es sind der Rest von `apoc.create.*`, der Labels setzt und Knoten speichert, `apoc.periodic.iterate` und `apoc.load.*`.
