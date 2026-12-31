# Provisa-Architektur {: #provisa-architecture }

## Überblick {: #overview }

Provisa ist eine Data Control Plane: ein Compiler und eine Laufzeitumgebung, die die Quellen, Engines und Werkzeuge, die Sie bereits haben, in eine governte, herstellerneutrale Data Fabric verwandeln, on-premises, in der Cloud oder über beide hinweg unter einem Modell. Kleine Teams und große Unternehmen erhalten gleichermaßen Föderation, Metriken, Ontologie und Governance aus einem einzigen Modell. Sie legt eine einzige API über heterogene Datenquellen, mit Governance, Sicherheit und Performance-Optimierung. Clients fragen über SQL, GraphQL oder Cypher ab, und für alle drei gilt dieselbe Governance.

Das Modell ist der einzige Ort, an dem Bedeutung hinzukommt. Um es zu erweitern, registrieren Sie neue Datenquellen oder Aggregate in der Datenvirtualisierungsschicht. Nichts außerhalb der Plattform kann Semantik hinzufügen, und diese Trennung macht Data Governance erst möglich. Der Compiler setzt sie durch, wobei der Katalog genehmigter Beziehungen die maßgebliche Quelle ist, gleich in welcher Abfragesprache.

Eine Plattform bedient operative und analytische Lesezugriffe. Eine Abfrage auf eine einzige Quelle geht über deren nativen Treiber direkt zu dieser Quelle und ist meist in unter 100 ms zurück, und eine Abfrage, die Quellen verknüpft, läuft in der Federation-Engine, die Sie für analytische Last gewählt haben.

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

## Abfrageschnittstellen {: #query-interfaces }

Jede Schnittstelle ist ein eigener Transport, und alle vier wenden dieselbe Sicherheits-Pipeline an (RLS, Maskierung, Stichproben, Rollenprüfungen). Clients sprechen nie direkt mit der Federation-Engine. Die Abfragesprache (SQL, GraphQL oder Cypher) ist vom Transport unabhängig, und mehrere Sprachen können über denselben Transport kommen.

| Port | Transport | Akzeptierte Abfragesprachen | Anwendungsfall |
| ------ | ----------- | -------------------------- | ---------- |
| 8001 | HTTP | GraphQL, SQL, Cypher | Web-Clients, BI-Tools, curl, REST-Konsumenten |
| 8815 | Arrow Flight (gRPC) | SQL (über Arrow Flight SQL) | Daten-Tools (Pandas, DuckDB, Spark, ADBC) |
| 50051 | Protobuf gRPC | Pro Rolle generierte Proto-RPCs | Service-zu-Service mit typisierten Verträgen |
| konfigurierbar¹ | PostgreSQL-Wire-Protokoll (pgwire) | SQL | psql, DBeaver, SQLAlchemy, jeder PG-kompatible Client |

¹ Setzen Sie `PROVISA_PGWIRE_PORT` (z. B. 5433). Deaktiviert, wenn nicht gesetzt oder `0`.

### HTTP (Port 8001)

Mehrere Endpunkte unter demselben Port, unterschieden nach Pfad:

| Pfad | Sprache | Hinweise |
| ------ | ---------- | ------- |
| `POST /data/graphql` | GraphQL | Reads und Mutations; APQ-Hash wird über `extensions.persistedQuery` akzeptiert |
| `POST /data/sql` | SQL | Nur lesend; kein Capability-Gate, geregelt durch Objektsichtbarkeit + RLS + Maskierung |
| `POST /data/query` | Cypher | Nur lesend; Standardrolle |
| `POST /query/nl` | Natürliche Sprache | Übersetzt basierend auf dem Quelltyp in SQL/GraphQL/Cypher |
| `GET /data/subscribe/{table}` | GraphQL | SSE-Subscription-Stream |
| `POST /db/{database}/query/v2` | Cypher (Neo4j-kompatibel) | Neo4j-HTTP-API-Kompatibilitäts-Shim |
| `POST /admin/graphql` | GraphQL | Admin-API (Superuser-/Admin-Rolle erforderlich) |

Alle Pfade geben standardmäßig JSON zurück. `Accept: text/csv`, `application/vnd.apache.parquet`, `application/vnd.apache.arrow.stream` und `application/octet-stream` (Rohbinär) werden per Content Negotiation unterstützt. Ergebnisse, die den konfigurierten Größenschwellenwert überschreiten, werden automatisch zu einer signierten S3-URL umgeleitet.

### Arrow Flight (Port 8815)

Natives Arrow-Columnar-Transport über gRPC. Clients senden ein JSON-Ticket:

```json
{"query": "SELECT name, email FROM customers", "role": "analyst"}
```

und empfangen Arrow-RecordBatches als Lazy-Stream. Wenn der Zaychik-Flight-SQL-Proxy verfügbar ist, fließen Daten End-to-End als Strom von Arrow-Record-Batches:

```text
Client ←(Arrow batches)← Provisa Flight Server ←(Arrow batches)← Zaychik ←(JDBC)← Federation Engine
```

Das vollständige Ergebnis wird nie im Speicher von Provisa gehalten, weil Batches weitergereicht werden, sobald sie ankommen. Damit ist Arrow Flight ein unbegrenzter Weg, geeignet für Ergebnisse beliebiger Größe.

### Protobuf gRPC (Port 50051)

Provisa generiert aus dem Datenschema für jede Rolle eine `.proto`-Datei. Abfragen streamen eine Nachricht pro Zeile, Mutationen sind unär. Server Reflection ist aktiviert und beschreibt jedem Aufrufer den Service seiner eigenen Rolle. Die Rolle kommt aus dem Metadaten-Key `x-provisa-role`.

### PostgreSQL-Wire-Protokoll / pgwire (konfigurierbarer Port) {: #postgresql-wire-protocol-pgwire-configurable-port }

Provisa implementiert das PostgreSQL-Frontend-/Backend-Wire-Protokoll über die `buenavista`-Bibliothek. Jeder PostgreSQL-kompatible Client (`psql`, DBeaver, SQLAlchemy mit `psycopg2`, JDBC) kann sich ohne Änderung verbinden. Es akzeptiert nur SQL. Die vollständige Governance-Pipeline (RLS, Maskierung, Domänenberechtigungen) gilt identisch für pgwire-Verbindungen. Aktiviert durch Setzen von `PROVISA_PGWIRE_PORT` auf einen Port ungleich null.

## Anfrage-Pipeline {: #request-pipeline }

Drei Abfragesprachen werden angenommen, und alle drei treffen nach ihren eigenen Parse- und Compile-Schritten bei der Governance zusammen. Alle drei können auch schreiben: GraphQL-Mutationen, SQL `INSERT`, `UPDATE`, `DELETE`, `MERGE` und `TRUNCATE` sowie Cypher `CREATE`, `SET` und `DELETE` werden zu SQL und durchlaufen dieselbe Schreibzulassung. Für das Abfragen selbst gibt es keine Fähigkeitsschranke. Jede authentifizierte Identität darf in jeder Sprache abfragen, und die Daten werden allein durch Objektsichtbarkeit, RLS und Maskierung gesteuert.

| Schnittstelle | Reads | Writes | Abfrage-Gate |
| --- | --- | --- | --- |
| GraphQL (`/data/graphql`) | Ja | Ja (Mutations) | Keines; nur Governance auf Datenebene |
| SQL (`/data/sql`) | Ja | Nein | Keines; nur Governance auf Datenebene |
| Cypher (`/data/query`) | Ja | Nein | Keines; nur Governance auf Datenebene |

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

**Routing-Entscheidungen:**

| Route | Wann |
| --- | --- |
| **Cache** | Result-Cache-Treffer; wird zuerst ausgewertet, liefert das gespeicherte Ergebnis ohne Ausführung |
| **Cheap-Count** | `count(*)`-förmige Abfrage über einer nicht materialisierten Quelle, die einen exakten nativen Zähler anbietet; wird zum nativen Count-Aufruf geroutet, statt zum Zählen zu materialisieren |
| **Direct** | Einzelne Quelle + hat nativen Treiber + hat Federation-Connector |
| **Federation** | Mehrquellen-Federation, oder Quelle hat Connector, aber keinen Treiber |
| **Materialize** | Quelle hat keinen Federation-Connector; zuerst nach S3/PG abrufen und cachen |
| **Mutation** | Ein Schreibvorgang: der eigene Treiber der Quelle, wenn sie einen hat; sonst die Engine, über einen Connector, der die Quelle schreibt |

Das Routing verbraucht die Ausgabe der Post-Governance-Optimierungsstufe. Governance kann Quellen HINZUFÜGEN (RLS-Subquery-Prädikate); die Optimierungsstufe kann sie ENTFERNEN (Hot-Table-VALUES-CTE-Inlining, API-Cache-Rewrites, Union-Branch-Pruning). Eine föderierte Abfrage, die nach dem Inlining zu einer einzigen Live-Quelle kollabiert, wird daher als direkt neu geroutet.

### Multi-Root-Abfragen {: #multi-root-queries }

GraphQL-Abfragen mit mehreren Root-Feldern (z. B. `{ orders { id } customers { name } }`) werden zu separaten SQL-Abfragen kompiliert und unabhängig ausgeführt. SQL- und Cypher-Anfragen sind per Definition Single-Root. Ergebnisse werden zu einer einzigen Antwort zusammengeführt:

- Felder unterhalb des Redirect-Schwellenwerts werden inline in `data` zurückgegeben
- Felder oberhalb des Schwellenwerts werden umgeleitet, mit Einträgen pro Feld in `redirects`
- Binärformate (Parquet, Arrow) werden nur für Single-Root-Abfragen unterstützt

## Abfrage-Pipeline {: #query-pipeline }

Jeder Lesezugriff durchläuft fünf Stufen. GraphQL, Cypher, SPARQL, gRPC und SQL sind Einstiegspunkte außerhalb dieser Stufen, und jeder kompiliert oder wird in semantisches SQL übersetzt, bevor die Pipeline beginnt.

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

### Front-Ends {: #front-ends }

Ein Front-End parst eine Sprache und benennt, was sie liest, in den Begriffen des Modells. GraphQL wird direkt zu semantischem SQL kompiliert. Die REST-Endpunkte, die das OpenAPI-Dokument beschreibt, die JSON:API-Endpunkte und gRPC bauen aus jeder Anfrage eine GraphQL-Abfrage und kompilieren sie auf dieselbe Weise. Die einzige Ausnahme ist `page[total]` von JSON:API, die Gesamtzahl der Zeilen, die der JSON:API-Transport selbst zusammensetzt. Cypher und SPARQL werden in eine gemeinsame Graphmuster-Form geparst, die beide Graphsprachen teilen, und diese Form wird zu semantischem SQL kompiliert. SQL, das Sie gegen die Tabellen des Modells schreiben, ist bereits semantisches SQL und steigt deshalb in der nächsten Stufe ein. Kein Front-End entscheidet, wer was lesen darf.

### Semantisches SQL {: #semantic-sql }

Semantisches SQL liest das Modell. Seine Tabellen sind mit der Domäne qualifiziert (`sales.orders`), seine Spalten sind die, die das Modell veröffentlicht, und seine Joins sind die deklarierten Beziehungen. Wo die Daten liegen, steht darin nicht.

Ein verschachtelter Lesezugriff wird zu einer kanonischen CTE-Pipeline kompiliert, die für jede Engine gleich ist und allein aus den deklarierten Beziehungen entsteht. Eine Wurzel-CTE liest die Wurzeltabelle mit ihrem Filter, ihrer Sortierung, ihrem Limit und ihrem Offset. Jede To-many-Ebene ist eine eigene CTE. Sie verbindet ihre Tabelle über die Schlüssel der Beziehung mit der CTE des Elternteils, nimmt mit `ROW_NUMBER() OVER (PARTITION BY ...)` die ersten Zeilen jedes Elternteils und fasst sie pro Elternteil zu einer JSON-Liste zusammen. Das abschließende `SELECT` liest die Wurzel-CTE und verbindet jede Ebene per Left Join über den Elternschlüssel. GraphQL-, Cypher- und SPARQL-Lesezugriffe, die dieselbe Frage stellen, ergeben dieselbe Anweisung.

Der Cypher-Übersetzer schreibt eine CTE pro `WITH`-Stufe; die Anpassung dieser Formen an die kanonische Pipeline ist noch ausstehende Arbeit. Bis sie abgeschlossen ist, kompilieren äquivalente Cypher- und GraphQL-Lesezugriffe nicht immer zu demselben semantischen SQL. Der GraphQL-Compiler schreibt verschachtelte Felder mit Argumenten als `LEFT JOIN LATERAL`-Joins pro Elternteil. Beide aktuellen Formen sind im folgenden Beispiel zu sehen.

### Geregeltes SQL {: #governed-sql }

Die Governance arbeitet auf der ganzen semantischen Anweisung auf einmal. Jedes `SELECT` darin erhält die Sichtbarkeitsregeln, die Row-Level-Security und die Masken der lesenden Rolle, sodass jede verschachtelte Ebene in ihrer eigenen Tiefe gefiltert wird. Eine Zeilenregel, deren Bedingung eine Unterabfrage ist, liest eine weitere Tabelle; die Governance kann einer Anweisung also Quellen hinzufügen.

### Optimiertes SQL {: #optimized-sql }

Die Optimierungsstufe schreibt die geregelte Anweisung so um, dass es auf jeder Engine gilt. Sie setzt materialisierte Views wieder ein, wo sie einen Teil der Anweisung beantworten, bettet kleine, häufig gelesene Tabellen als `VALUES` ein und entfernt API-Cache- und Union-Zweige, die die Anweisung nicht erreichen kann. Nichts hier weiß, welche Engine die Anweisung ausführt. Diese Umschreibungen können Quellen entfernen. Ein föderierter Lesezugriff, dessen übrige Quellen alle eingebettet sind, behält eine einzige Live-Quelle.

### Planen und routen {: #plan-and-route }

Die Federation-Engine ist das Standardziel, und das Routing liest die optimierten Quellen. Eine Anweisung läuft nur dann direkt auf ihrer Quelle, wenn sie alle sechs Gatter der Reihe nach besteht. Das erste Gatter, das sie nicht besteht, benennt den Grund.

| Gatter | Was wird geprüft |
|---|---|
| `one_source` | Liest nach der Optimierung eine Quelle oder Quellen, die eine gemeinsame physische Datenbank teilen |
| `dialect_supports` | Der Dialekt dieser Quelle unterstützt jedes Konstrukt der Anweisung |
| `access_path` | Ein direkter Treiber, ein API-Aufrufer oder eine Code-Funktion ist für die Quelle vorhanden |
| `colocated_login` | Als eine Datenbank gezählte Quellen teilen dieselben Anmeldedaten |
| `not_forced` | Kein Operator-Floor, keine gefälschte Spalte oder engine-erzwingende Bedingung liegt vor |
| `trusted_to_answer` | Eine Nicht-SQL-Quelle kann das vollständige Dataset ohne weitere In-Process-Filterung liefern |

Die Fälle für Cache, Replikat und Steward finden Sie unter [Anfrage-Pipeline](#request-pipeline).

### Natives SQL {: #native-sql }

Die native Stufe schreibt die geroutete Anweisung im Dialekt der Quelle für einen direkten Lesezugriff und im Dialekt der Engine für einen föderierten. Sie wählt die Schreibweise der JSON-Aggregat- und Objektfunktionen, schreibt die leere Liste für ein Elternteil ohne Zeilen, wandelt `DISTINCT ON` in `ROW_NUMBER()` um, wo der Dialekt es nicht kennt, und wählt engine-spezifische Formen wie ein `LATERAL`-Join pro Elternteil oder einen Hinweis zur CTE-Materialisierung.

### Ein durchgerechnetes Beispiel {: #a-worked-example }

Dieser GraphQL-Lesezugriff fragt nach einem Kunden und dessen drei größten Bestellungen:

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

In der kanonischen Form wird er zu diesem semantischen SQL kompiliert:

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

Die ID der Bestellung entscheidet bei Gleichstand in der Rangfolge, sodass zwei Bestellungen mit gleichem Betrag immer in derselben Reihenfolge zurückkommen. Ein Kunde ohne Bestellungen hat keine Zeile in `customers_orders`; die native Stufe schreibt für ihn die leere Liste.

Derselbe Lesezugriff in Cypher findet den Kunden und liest die drei größten Bestellungen in einer Unterabfrage:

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

In der kanonischen Form ergeben dieser Cypher-Lesezugriff und der GraphQL-Lesezugriff die Anweisung oben. Darauf beruht „Als Abfrage öffnen“: Ein GraphQL-Lesezugriff geht an die Cypher-Seite und liefert dieselbe Antwort.

Heute schreibt der GraphQL-Compiler die verschachtelte Ebene stattdessen als Lateral Join pro Elternteil:

```sql
SELECT "t0"."id", "t0"."name", "t1"."id" AS "orders__id", "t1"."amount" AS "orders__amount"
FROM (SELECT * FROM "sales"."customers" "t0" WHERE "t0"."name" = $2 LIMIT 100) "t0"
LEFT JOIN LATERAL (
  SELECT * FROM "sales"."orders" WHERE "customer_id" = "t0"."id" ORDER BY "amount" DESC LIMIT $1
) "t1" ON TRUE
```

Das semantische SQL jedes GraphQL-Lesezugriffs sehen Sie im Provisa-Panel der GraphQL-Seite.

## Federation-Ausführungspfade {: #federation-execution-paths }

| Pfad | Transport | Über | Wann verwendet |
| ------ | ----------- | ----- | ----------- |
| REST | Federation-Engine-Client (HTTP :8080) | Direkte Anweisung | Katalog-Bereitstellung und Schreibzugriffe |
| Flight SQL | `adbc-driver-flightsql` (gRPC :8480) | Zaychik-Proxy → Trino-Client-Protokoll | Jeder Lesezugriff |
| CTAS | Federation-Engine-Client (HTTP :8080) | Direktes Schreiben, Iceberg nach S3 | Parquet-/ORC-Redirect |

### Zaychik-Arrow-Flight-SQL-Proxy

Die Federation-Engine unterstützt das Arrow-Flight-SQL-Protokoll nicht nativ. [Zaychik](https://github.com/Raiffeisen-DGTL/zaychik-trino-proxy) ist ein Java-Proxy, der die Arrow-Flight-SQL-gRPC-Schnittstelle implementiert. Das Image von Provisa patcht ihn so, dass er jede Anweisung über das Client-Protokoll von Trino ausführt und die Ergebnisse als Arrow-Record-Batches zurückstreamt.

```text
ADBC client → gRPC :8480 → Zaychik → Trino client protocol :8080 → Federation Engine → JSON pages → Arrow batches → client
```

Trino liefert Ergebnisse nur als JSON, seitenweise oder gespoolt. Zaychik wandelt sie einmal in Java in Arrow um, sodass kein Python die Zeilen berührt; diese Dekodierung sind die verbleibenden Kosten eines Trino-Lesezugriffs. Jeder Trino-Lesezugriff in Provisa, ob zeilenweise oder als Arrow, läuft über diesen Weg.

Der Provisa-Flight-Server (Port 8815) verbindet sich als ADBC-Client mit Zaychik sodass Arrow durchgehend gestreamt und kein Ergebnis materialisiert wird.

### Iceberg-Ergebniskatalog {: #iceberg-results-catalog }

Der CTAS-Redirect verwendet einen Iceberg-Connector (Katalog `results`), unterstützt durch einen JDBC-Katalog auf der bestehenden PostgreSQL-Instanz. Iceberg schreibt Parquet-/ORC-Dateien direkt über das native S3-Dateisystem (`fs.native-s3.enabled=true`) nach MinIO/S3.

## Federation-Engines

Provisa wählt die Federation-Engine beim Start aus der Umgebungsvariablen `PROVISA_ENGINE`, der in der Admin-UI gespeicherten Konfiguration oder dem Standard. Ist nichts gesetzt, ist DuckDB der Standard, vollständig im Prozess und ohne externen Dienst. Wie die Auswahl funktioniert, steht unter [Konfiguration](configuration.md#federation-engine).

Jede Engine ist eine `FederationEngine`-Instanz, definiert in `provisa/federation/engine.py`. Die Instanz besitzt eine Connector-Sammlung, die bestimmt, welche Quelltypen die Engine live lesen kann (ATTACH) versus welche zuerst in den Materialisierungs-Store der Engine landen müssen.

### Treiberklassen {: #driver-classes }

| Klasse | Bedeutung | Beispiele |
| ------- | --------- | --------- |
| `BROAD` | Erreicht viele externe Quelltypen über native Connectors | Trino |
| `PARTIAL` | Erreicht eine Teilmenge (relational, Dateien, Cloud-Objekt/-Lake) und landet alles andere | DuckDB, PostgreSQL, ClickHouse, Databricks, Snowflake, BigQuery, Fabric, Synapse |
| `SELF_ONLY` | Erreicht nur seinen eigenen Store; jede andere Quelle landet dort | SQLAlchemy |

### Verfügbare Engines {: #available-engines }

| Engine-Key | Dialekt | MPP | Externer-Link-Mechanismus | Auth |
| ----------- | --------- | ----- | ------------------------ | ------ |
| `trino` / `trino-byo` | Trino SQL | Ja | Trino-Kataloge (breite Connector-Menge) | JDBC-Zugangsdaten |
| `pg` | PostgreSQL | Nein | FDW / pg_duckdb | PostgreSQL-Zugangsdaten |
| `duckdb` | DuckDB | Nein | Extension-natives ATTACH | Keine (in-process) |
| `clickhouse` / `clickhouse-server` | ClickHouse | Ja (Shards) | S3-/IcebergS3-/DeltaLake-Table-Engines | ClickHouse-Zugangsdaten |
| `snowflake` | Snowflake | Ja | External Stage + External Table | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks SQL | Ja | Unity-Catalog-External-Tables über REST | Bearer-Token (`http_path` in `federation_hints`) |
| `bigquery` | BigQuery | Ja (Dremel) | BigQuery External / BigLake Tables | `GOOGLE_APPLICATION_CREDENTIALS`-Service-Account-Key |
| `fabric` | T-SQL | Ja | OneLake-Shortcuts → OPENROWSET | Azure AD (`az login` / Managed Identity) |
| `synapse` | T-SQL | Ja | ADLS OPENROWSET / External Tables | Azure AD |
| `sqlalchemy` | Beliebiger SQLAlchemy-Dialekt | Nein | Keiner (nur Landen) | Zugangsdaten pro Dialekt |

### Zero-Config-Standard: DuckDB {: #zero-config-default-duckdb }

Ist `PROVISA_ENGINE` nicht gesetzt, verwendet Provisa die vollständig eingebettete In-Process-DuckDB-Engine. Der Materialisierungs-Store von DuckDB ist eine eingebettete DuckDB-Datei unter `$PROVISA_DATA_DIR/materialize.duckdb` (Standard `~/.provisa/materialize.duckdb`). Keine externe Datenbank oder Dienst erforderlich.

DuckDB erlaubt pro Datei nur einen Schreiber, daher schreibt `store_connection.py` über die eigene Verbindung der Engine in den eingebetteten Store und öffnet nie eine zweite, unabhängige. Das ist der einzige Fall, in dem Engine und Materialisierungs-Store bewusst ein Datei-Handle teilen.

### Arrow-natives Lese-Transport {: #arrow-native-read-transport }

ClickHouse, DuckDB, Snowflake, Databricks, BigQuery, Fabric und Synapse bewerben alle `EngineCapability.ARROW` und `EngineCapability.ARROW_STREAM`. Abfragen gegen diese Engines geben Arrow-RecordBatches direkt zurück; der Zeilen-Serialisierungspfad wird vollständig umgangen. Der Flight-Server streamt diese Batches an Clients, ohne das vollständige Ergebnis im Prozessspeicher von Provisa zu materialisieren. Für Trino stützt sich Arrow-Streaming auf den Zaychik-Proxy; für die Warehouse-Engines speist die eigene Arrow-native API der Engine (Cloud Fetch für Databricks, Storage Read API für BigQuery, `fetch_arrow_table` für DuckDB und Snowflake) den Flight-Stream.

### Externe Datenverknüpfungen (ATTACH) {: #external-data-links-attach }

Jede Warehouse-Engine kann Cloud-Objekt-/Lake-Daten vor Ort scannen, ohne eine Kopie zu landen. Parquet-, CSV-, Iceberg- und Delta-Lake-Dateien auf S3, GCS oder OneLake werden der Engine direkt angehängt, als wären sie native Tabellen. Die Strategie (ATTACH (vor Ort scannen) oder LAND (in den Store kopieren)) wird durch den deklarierten `Mechanism` des Connectors bestimmt; im Planner existiert kein Engine-spezifisches Branching. Ein `Mechanism.ATTACH_R`-Connector löst einen Zero-Copy-Scan aus; ein `Mechanism.DIRECT`- oder fehlender Connector löst ein Landen aus.

Attach stellt alle Voraussetzungen zur Attach-Zeit automatisch bereit:

| Engine | Objekt-/Lake-Formate | Mechanismus | Auto-Provisioning |
| -------- | ------------------- | ---------- | ---------------------------------- |
| Databricks | parquet, csv, iceberg, delta_lake | UC External Table (`ATTACH_R`) | REST installiert Unity-Catalog-Storage-Credential + External Location, dann `CREATE TABLE … USING <format> LOCATION …`. Live-verifiziert über Cloudflare R2 |
| BigQuery | parquet, csv, json, iceberg, delta_lake | BigQuery External / BigLake Table (`ATTACH_R`) | `CREATE OR REPLACE EXTERNAL TABLE … OPTIONS(format=…, uris=[…])`. Live-verifiziert |
| ClickHouse | csv, parquet, iceberg, delta_lake | S3-/IcebergS3-/DeltaLake-Table-Engine (`ATTACH_R`) | Validierungssonde bei der Attach-Zeit ausgeführt. Live-verifiziert über Cloudflare R2 |
| Fabric | parquet, csv, iceberg, delta_lake | OneLake-Shortcut → OPENROWSET (`ATTACH_R`) | REST erstellt eine `AmazonS3Compatible`-Verbindung + Lakehouse + Shortcut; gibt den OneLake-`BULK`-Pfad zurück. Live-verifiziert beim Lesen von R2 über Fabric |
| Snowflake | parquet, csv, json, iceberg, delta_lake | External Stage + External Table (`ATTACH_R`) | `CREATE STAGE … URL=… CREDENTIALS=…`, dann `CREATE OR REPLACE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=(TYPE=…)`. Implementiert; nicht live getestet (kein Konto verfügbar) |

Zugangsdaten für Cloud-Storage reisen in den `federation_hints` der Quelle (siehe [Sources](sources.md#warehouses-as-named-sources)). Jeder Quelltyp, der nicht ATTACH kann, landet zuerst im Materialisierungs-Store der Engine.

### Columnar-Materialisierungs-Writes {: #columnar-materialization-writes }

`Connection.bulk_copy` in `provisa/core/database.py` wählt den schnellsten Bulk-Ingest-Pfad pro Store-Dialekt: binäres `COPY` (asyncpg `copy_records_to_table`) für PostgreSQL-Stores und ein einzelnes vorbereitetes `executemany`-Statement für alle anderen relationalen Stores. Der eingebettete DuckDB-Store landet über `land_duckdb_native` in `store_connection.py`: ein `executemany`-Aufruf für den gesamten Batch.

## Große-Ergebnis-Umleitung {: #large-result-redirect }

Ergebnisse, die einen Zeilenschwellenwert überschreiten, werden statt inline zurückgegeben zu S3-kompatiblem Storage (MinIO) umgeleitet.

Eine GraphQL-Antwort in JSON über HTTP ist die Ausnahme. Sie wird in jeder Größe inline gestreamt und nur umgeleitet, wenn die Anfrage es verlangt. Provisa schreibt die Liste jedes Root-Felds nach Redis, während die Zeilen eintreffen, und streamt den Rumpf dann von dort. Siehe [Redis für große GraphQL-Antworten dimensionieren](configuration.md#size-redis-for-large-graphql-answers).

### Redirect-Modi {: #redirect-modes }

| Modus | Funktionsweise | Berühren Daten Provisa? |
| ------ | ------------- | ---------------------- |
| **CTAS** (Parquet, ORC) | Federation-Engine schreibt direkt über `CREATE TABLE AS SELECT` nach S3 | Nein |
| **Provisa-Upload** (JSON, NDJSON, CSV, Arrow IPC) | Provisa serialisiert und lädt via boto3 hoch | Ja |

Bei CTAS-nativen Formaten berührt Provisa die Daten nie, weil die Federation-Engine Dateien direkt nach MinIO/S3 schreibt. Das ist der bevorzugte Weg für große analytische Exporte.

### Ohne Objektspeicher {: #with-no-object-store }

Ein Ergebnis geht in den Objektspeicher, wenn einer konfiguriert ist (ein Endpunkt oder Anmeldedaten für AWS S3) und die Engine das angeforderte Format selbst dorthin schreibt. Andernfalls wird es in eine Datei im Ordner der Org geschrieben, `<data directory>/orgs/<org>/results/`. Ein konfigurierter Speicher, in den die Engine schreibt, den sie aber nicht erreicht, lässt die Anfrage namentlich fehlschlagen. Das Ergebnis wird dann nicht stattdessen in den Ordner geschrieben.

| Engine | Schreibt die Datei selbst | Formate |
| ------ | ---------------------- | ------- |
| DuckDB | `COPY (query) TO '<file>'` | parquet, csv, json, ndjson |
| PostgreSQL | `COPY (query) TO STDOUT`, in die Datei auf dem Host von Provisa gestreamt | csv |
| Jedes andere Format oder jede andere Engine | Provisa schreibt sie aus den Zeilen | parquet, orc, csv, arrow, json, ndjson |

Das Handle hat dieselben Schlüssel wie das des Objektspeichers, mit `"sink": "local"` und einer `redirect_url` von `/data/redirect-file/<name>`, einem Pfad auf dem Server, der geantwortet hat. Nur der Benutzer, der das Ergebnis angefordert hat, darf es abrufen. Jeder Abruf vergleicht die eigene Identität der Anfrage mit dem neben der Datei vermerkten Eigentümer und antwortet jedem anderen mit 403 und einer Anfrage ohne Identität mit 401.

Eine Datei, die älter als `redirect.ttl` ist, wird mit 404 beantwortet und gelöscht. Ein Timer löscht sie bei ihrem Ablauf, so wie die Ergebnisse des Objektspeichers gelöscht werden. Jedes neue Ergebnis räumt außerdem den Ergebnisordner der Org auf, wodurch Dateien entfernt werden, deren Timer durch einen Neustart beendet wurde.

### Redirect-Header {: #redirect-headers }

| Header | Effekt |
| -------- | -------- |
| `X-Provisa-Redirect-Format: <mime>` | Umleitung in diesem Format (impliziert Erzwingung, sofern kein Schwellenwert gesetzt) |
| `X-Provisa-Redirect-Threshold: N` | Umleiten, wenn das Ergebnis mehr als N Zeilen hat, sonst inline antworten; N darf die Schwelle des Betreibers nicht überschreiten |
| `X-Provisa-Redirect: true` | Umleitung bei jeder Größe erzwingen, im Standardformat, sofern keines genannt ist |

Diese Header setzen die vom Client gesteuerte Umleitung um. Sie gelten für `/data/graphql`, `/data/sql`, `/data/rest`, `/data/jsonapi` und `/data/cypher`. Die Header für Format und Schwelle brauchen keinen weiteren Header. gRPC nimmt dieselben Namen als Aufruf-Metadaten, und Bolt nimmt `provisa_redirect`, `provisa_redirect_format` und `provisa_redirect_threshold` als Transaktions-Metadaten. In GraphQL bewirkt `@redirect(format:, threshold:)` an der Operation dasselbe wie die Header.

**Antwort:**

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

### Serverkonfiguration {: #server-configuration }

| Env-Var | Standard | Zweck |
| --------- | --------- | --------- |
| `PROVISA_REDIRECT_ENABLED` | `false` | Serverseitige Schwellenwert-Umleitung aktivieren |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Standard-Zeilenanzahl-Schwellenwert |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Standard-Redirect-Format |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | S3-Bucket-Name |
| `PROVISA_REDIRECT_ENDPOINT` | | S3-kompatible Endpunkt-URL |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL der signierten URL (Sekunden) |

## Routing-Entscheidungsbaum {: #routing-decision-tree }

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

## Federation-Abfrageoptimierung {: #federation-query-optimization }

Provisa versorgt den kostenbasierten Optimierer der Federation-Engine automatisch mit Daten, sodass quellenübergreifende Abfragepläne auf der tatsächlichen Verteilung der Daten beruhen und nicht auf fest eingebauten Standardwerten.

### Automatische Statistiken (`ANALYZE`) {: #automatic-statistics-analyze }

Bei der Quellenregistrierung führt Provisa für jede veröffentlichte Tabelle `ANALYZE catalog.schema.table` aus. Dies erfasst:

- Zeilenanzahl
- Pro Spalte: Null-Anteil, Anzahl eindeutiger Werte, Min/Max, Histogramme (connectorabhängig)

Der Optimizer nutzt diese, um die Selektivität für gefilterte Abfragen zu schätzen. Ohne Statistiken greift er auf feste Standardwerte zurück (z. B. 10 % Selektivität für Gleichheitsprädikate), was bei schiefen oder hochkardinalen Daten schlechte Join-Pläne erzeugt. Mit Statistiken sind die Schätzungen genau genug, um für die meisten Workloads korrekte Broadcast- vs. Partitioned-Join-Entscheidungen zu treffen.

**Abdeckung.** Die Unterstützung für Statistiken hängt vom Connector ab. PostgreSQL, MySQL, Hive, Iceberg und Delta Lake unterstützen `ANALYZE` vollständig; MongoDB und Cassandra teilweise oder gar nicht. Ein Katalog, dessen Connector keine Statistiken sammelt, wird übersprungen, und ein fehlschlagendes `ANALYZE` wird protokolliert und übergangen, sodass die Registrierung nie blockiert wird.

**Selektivitätsgrenzen.** Statistiken liefern Schätzungen pro Spalte. Bei korrelierten Prädikaten (`WHERE region = 'US' AND city = 'Seattle'`) nimmt der Optimizer Spaltenunabhängigkeit an, was Zeilenanzahlen unterschätzen kann. Das ist eine bekannte Einschränkung spaltenbasierter Statistiken in allen kostenbasierten Optimizern.

**API-Quellen**: `api_cache_{table_name}`-Tabellen in PostgreSQL werden nach jedem Cache-Refresh-Zyklus automatisch analysiert, sodass der Optimizer aktuelle Zeilenschätzungen hat, wenn API-gestützte Quellen mit relationalen Quellen gejoint werden.

### Admin: Statistiken aktualisieren {: #admin-refresh-statistics }

Statistikerfassung bei Bedarf über die Admin-API erneut ausführen:

```graphql
mutation {
  refreshSourceStatistics(sourceId: "sales-pg") {
    tablesAnalyzed
    failures { table message }
  }
}
```

Nutzen Sie es, wenn eine Quelle seit der Registrierung erhebliche neue Daten erhalten hat.

## Materialisierte Sichten {: #materialized-views }

Materialisierte Sichten beschleunigen teure Abfragen, indem sie deren Ergebnisse vorab berechnen. Abfragen nutzen sie, ohne geändert zu werden.

### Beziehungen als Hinweise für materialisierte Sichten {: #relationships-as-mv-hints }

Eine Beziehungsdeklaration ist ein Governance-Artefakt und zugleich die strukturelle Beschreibung einer Join-Form. Genau diese Form (die Tabellen, die Spalten, der Join-Typ) braucht der MV-Optimierer, also kann eine Beziehung die Materialisierung direkt steuern.

Bei **quellenübergreifenden Beziehungen** geschieht das automatisch beim Start: Jede Beziehung mit `materialize: true`, deren Beine in mehr als einer Quelle liegen, erzeugt eine `JoinPattern`-MV (`auto-mv-<rel_id>`), ohne eigene MV-Konfiguration. Sieht der Compiler diesen Join in einer Abfrage, setzt der Rewriter das vormaterialisierte Ergebnis ein, ohne dass der Aufrufer es merkt. Beziehungen innerhalb einer Quelle erzeugen nichts, weil diese JOINs durch direkte Ausführung schon schnell sind.

Eine **Junction-Beziehung** materialisiert ihre ganze Traversierung. Die assoziative Tabelle ist ein drittes Bein, daher trägt das Muster den Quell-Hop, den Junction-Hop und den Diskriminator, der die Zeilen auf einen Kantentyp festlegt, wobei die eigenen Spalten der Junction neben denen des Ziels in der Sicht landen. Weil die Junction als Bein zählt, ist eine Kante, deren Junction in einer anderen Quelle liegt als die beiden verbundenen Tabellen, quellenübergreifend, auch wenn diese beiden in derselben Quelle liegen. Der Rewriter erkennt die beiden Hops als Kette, bei der der zweite vom Alias ausgehen muss, den der erste eingeführt hat. Eine Abfrage, die dieselben beiden Tabellen ohne die Junction erreicht, liest also die Basistabellen, und eine Sicht für einen Diskriminatorwert beantwortet nie eine Traversierung, die auf einen anderen gefiltert ist.

In der Praxis entscheiden Stewards, die eine Beziehung genehmigen, damit auch, ob der Join ein guter Kandidat für die Materialisierung ist.

### Modi {: #modes }

| Modus | Konfiguration | Verhalten |
| ------ | -------- | ---------- |
| **Join-Pattern** | `join_pattern` in der MV-Konfiguration | Schreibt passende JOINs so um, dass sie aus der MV-Tabelle lesen |
| **Custom SQL** | `sql` in der MV-Konfiguration | Beliebiges SELECT, optional in der SDL offengelegt |
| **Automatisch materialisierte Beziehung** | quellenübergreifende Beziehung (automatisch) | Generiert automatisch eine Join-Pattern-MV; keine Konfiguration erforderlich |
| **Junction-gestützte Beziehung** | `materialize: true` auf einer Junction-Beziehung | Materialisiert die Zwei-Hop-Traversierung, Diskriminator und Kantenattribute inklusive |

### Auto-Materialisierung {: #auto-materialization }

Quellenübergreifende JOINs sind die teuersten Abfragen (immer föderiert). Quellenübergreifende Beziehungen generieren beim Start automatisch MV-Definitionen:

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

Nur quellenübergreifende Beziehungen erzeugen materialisierte Sichten (JOINs innerhalb derselben Quelle sind über direkte Ausführung bereits schnell). Die materialisierte Sicht startet im Status `STALE` und wird von der Hintergrund-Refresh-Schleife aktualisiert, bevor sie vom Abfrage-Optimizer verwendet wird.

### Refresh-Lebenszyklus {: #refresh-lifecycle }

```text
STALE → (refresh loop picks up) → REFRESHING → FRESH
  ↑                                                |
  └──── mutation hits source table ────────────────┘
```

Die Refresh-Schleife läuft alle 30 Sekunden, prüft `get_due_for_refresh()` und führt `CREATE TABLE AS SELECT` (erster Lauf) oder `DELETE + INSERT` (nachfolgend) gegen die MV-Zieltabelle über die Federation-Engine aus.

## Modulübersicht {: #module-map }

| Modul | Zweck |
| -------- | --------- |
| `api/` | FastAPI-App, Router, Middleware, Lifespan-Management |
| `api/flight/` | Arrow-Flight-Server (gRPC, Port 8815) |
| `api/admin/` | Strawberry-GraphQL-Admin-API: Konfiguration, Discovery, Views |
| `api/rest/` | Automatisch generierte REST-Endpunkte aus registrierten Tabellen |
| `api/jsonapi/` | Automatisch generierte JSON:API-Endpunkte mit Paginierung und Fehlerbehandlung |
| `api/data/subscribe.py` | SSE-Subscriptions: LISTEN/NOTIFY, Polling, Debezium-CDC |
| `compiler/` | GraphQL-/SQL-Parser, Semantic-SQL-Generator, RLS, Maskierung, Sampling, zweistufige Governance (`stage2.py`) |
| `cypher/` | Cypher-→-SQL-Übersetzer, Parser, Label-Map, Write-Übersetzer für Cypher-Mutations |
| `pgwire/` | PostgreSQL-Wire-Protokoll-Server; `catalog.py` fängt pg_catalog/information_schema für die Objektsichtbarkeit pro Rolle ab |
| `vector/` | Vektorsuche: Modellregistry, Embedding-Provider (openai/ollama/huggingface), `cosine_similarity()`-Übersetzung, HNSW-Index auf der Embedding-Spalte eines Replikats, deklarative Embedding-Generierung |
| `compiler/federation.py` | Unterstützung für Apollo-Federation-v2-Subgraph |
| `transpiler/` | Dialekt-Transpilation, Routing-Logik |
| `executor/` | Föderierte/direkte Ausführung, Serialisierung, Ausgabeformate |
| `executor/drivers/` | Direkte Quelltreiber (PostgreSQL, MySQL, DuckDB, Snowflake, Databricks, ClickHouse, …) |
| `executor/trino_flight.py` | ADBC-Flight-SQL-Client für die Federation-Engine |
| `executor/ctas_write.py` | CTAS-basierter Redirect (Federation-Engine schreibt nach S3) |
| `executor/redirect.py` | S3-Redirect-Logik, Provisa-seitiger Upload |
| `federation/engine.py` | `FederationEngine`, `DriverClass`, `_ENGINE_BUILDERS`, `ENGINE_REGISTRY`, `build_engine` |
| `federation/connector.py` | Connector-Abstraktionen: Trino, ClickHouse; `Mechanism`, `WarehouseNativeConnector` |
| `federation/connector_duckdb.py` | DuckDB- und PostgreSQL-FDW-Connector-Definitionen |
| `federation/snowflake_connectors.py` | Snowflake-External-Stage-+-External-Table-ATTACH-Connectors |
| `federation/databricks_connectors.py` | Databricks-UC-External-Table-ATTACH-Connectors |
| `federation/bigquery_connectors.py` | BigQuery-External-/BigLake-ATTACH-Connectors |
| `federation/databricks_uc.py` | Auto-Provisioning von Unity-Catalog-Credential + External Location |
| `federation/databricks_backend.py` | Databricks-SQL-Warehouse-Ausführungs-Backend |
| `federation/snowflake_backend.py` | Snowflake-Ausführungs-Backend |
| `federation/bigquery_backend.py` | BigQuery-Ausführungs-Backend (Storage-Read-API-Arrow-Transport) |
| `federation/mssql_warehouse_backend.py` | Fabric-Warehouse- + Synapse-Ausführungs-Backends (T-SQL über ODBC) |
| `federation/mssql_warehouse_connectors.py` | OPENROWSET-ATTACH-Connectors für Fabric / Synapse |
| `federation/fabric_shortcuts.py` | Auto-Provisioning von OneLake-Shortcuts (Verbindung → Lakehouse → Shortcut) |
| `federation/clickhouse_backend.py` | ClickHouse-Ausführungs-Backend |
| `federation/duckdb_backend.py` | DuckDB-In-Process-Ausführungs-Backend |
| `federation/pg_backend.py` | PostgreSQL-Ausführungs-Backend |
| `federation/store_connection.py` | DuckDB-natives Materialisierungs-Store-Write-Interface |
| `registry/` | Persistierte Query-Registry, Governance |
| `security/` | Sichtbarkeit, Rechte, Spaltenmaskierung |
| `cache/` | Redis-gestütztes Query-Result-Caching (Hot-Tier) |
| `mv/` | Registry, Refresh und SQL-Rewriter für materialisierte Sichten |
| `events/` | Dataset-Change-Events und Trigger-Dispatch |
| `webhooks/` | Ausgehende Webhook-Ausführung für Mutations und Events |
| `scheduler/` | APScheduler-basiertes Hintergrund-Job-Management: Cron- und Intervall-Trigger, die Webhooks und Mutations auslösen, und die Abfragen der Live-Kafka-Ausgaben |
| `apq/` | Apollo-APQ-Wire-Protokoll: Redis-gestützter Query-Hash-Cache; getrennt vom Result-Caching |
| `compiler/cursor.py` | Relay-artige Cursor-Paginierung: `first`/`after`/`last`/`before`-Argumente und `pageInfo`-Generierung für alle Listenabfragen |
| `compiler/aggregate_gen.py` | Automatisch generierte `{table}_aggregate`-Query-Typen mit `count`, `sum`, `avg`, `min`, `max`-Unterfeldern und gefiltertem `nodes`-Zugriff |
| `compiler/enum_detect.py` | Automatische Enum-Typ-Erkennung: native PostgreSQL-Enum-Typen (`pg_enum`) als GraphQL-Enum-Typen statt String-Skalare offengelegt |
| `compiler/hints.py` | Federation-Performance-Hinweise: abfrageweite Routing-Direktiven, als SQL-Kommentare eingebettet (`-- @provisa route=federated`), die automatisches Routing überschreiben |
| `compiler/mutation_gen.py` | Mutation-Compiler; Column Presets: serverseitig statische oder Session-Variable-Werte, angewendet bei Insert/Update, nicht im Mutation-Input-Typ offengelegt |
| `auth/approval_hook.py` | ABAC-Genehmigungs-Hook: pluggable externe Autorisierung, vor der Abfrageausführung aufgerufen; Webhook-, gRPC- und unix_socket-Transporte; Scope pro Tabelle/Quelle/global; konfigurierbare Fallback-Richtlinie |
| `subscriptions/` | SSE-Subscription-Zustand und -Zustellung |
| `discovery/` | LLM-Beziehungserkennung (Claude-API) |
| `grpc/` | Proto-Generierung, gRPC-Server, Reflection |
| `api_source/` | REST-/GraphQL-/gRPC-API-Quellen mit PG-Cache |
| `kafka/` | Kafka-Topic-Quellen, Sink, Schema Registry |
| `auth/` | Pluggable Auth-Provider, Middleware, Rollenzuordnung |
| `core/` | Konfiguration, Modelle, DB, Repositories, Secrets; das Rollenmodell unterstützt `parents` und `flatten_roles()` für die Rollenvererbung; `standard_roles.yaml` definiert die Standardrollen |
| `hasura_v2/` | Hasura-v2-Metadaten-→-Provisa-Konfigurationskonverter |
| `ddn/` | Hasura-DDN-Supergraph-→-Provisa-Konfigurationskonverter |
| `mongodb/` | MongoDB-Quell-Connector |
| `elasticsearch/` | Elasticsearch-Quell-Connector |
| `cassandra/` | Cassandra-Quell-Connector |
| `prometheus/` | Prometheus-Metriken-Quell-Connector |
| `source_adapters/` | Generische Adapterschicht für Quellverbindungen |

## Admin-API

Die Admin-Strawberry-GraphQL-API ist unter `/admin/graphql` (HTTP-Port 8001) eingehängt. Sie ist vom Daten-GraphQL-Endpunkt getrennt und erfordert die Rolle Superuser oder Admin.

| Capability | Beschreibung |
| ----------- | ------------- |
| Konfigurations-Download/-Upload | Vollständige Provisa-YAML-Konfiguration exportieren oder ersetzen |
| Beziehungs-Editor | Beziehungsdefinitionen erstellen, aktualisieren, löschen |
| KI-FK-Erkennung | Von Claude angetriebene FK-Kandidatenanalyse auslösen |
| Schema-Introspektion | Veröffentlichte Tabellen, Spalten und Rollen durchsuchen |
| View-Management | Definitionen materialisierter Sichten registrieren und verwalten |

## KI-Modell-Konfiguration {: #ai-models-configuration }

`GET /admin/ai-models` und `PUT /admin/ai-models` konfigurieren die LLM-Pipeline für jede Organisation.

Die Einstellungen gelten **pro Organisation**: Die Wahl jeder Organisation liegt über der Deployment-Konfiguration und gilt ab der nächsten Anfrage, ohne Neustart.

**Modellzuweisungen pro Operation.** Acht Operationen haben jeweils einen konfigurierbaren Vendor und Model-String:

| Operation | Was sie antreibt |
| --------- | -------------- |
| `table_description` | LLM-generierte Tabellenbeschreibungen |
| `column_description` | LLM-generierte Spaltenbeschreibungen |
| `relationship_inference` | FK-Kandidatenerkennung |
| `sql_generation` | NL-→-SQL-Generierung |
| `table_selection` | Auswahl der Tabellen für den NL-Prompt |
| `mcp_chat` | Die Tool-Use-Schleife des Chat-Assistenten-Panels |
| `glossary_term_finding` | Begriffe finden. Es hat keinen Standard: Ein Scan wird abgelehnt, bis eines gewählt ist |
| `library_pdf_structure` | Das Lesen eines unstrukturierten PDF- oder Klartextdokuments in der Referenzbibliothek. Es hat keinen Standard: siehe [Ein unstrukturiertes PDF lesen](#reading-an-unstructured-pdf) |

Das Vendor-Feld akzeptiert jeden `aisuite`-kompatiblen Vendor (`anthropic`, `openai`, `groq`, `mistral`, `cohere` und andere) oder einen lokalen Endpunkt (`ollama`, `lmstudio`). Ein leerer Model-String entfernt den Override der Organisation und kehrt zum Deployment-Standard zurück.

**NL-Rate-Limit.** Eine optionale Obergrenze für Anfragen pro Zeitraum, angewendet pro Rolle. Überschüssige Anfragen geben `429` mit `Retry-After` zurück.

**Vektormodell-Registry.** Eine Liste von Embedding-Modellen (Felder: `id`, `provider`, `dimensions`, optional `api_key_env` und `base_url`, Flag `enabled`). Vollständiger Listenersatz: Jeder Eintrag muss `id`, `provider` und `dimensions` haben, sonst wird der Schreibvorgang mit `400` abgelehnt.

**API-Schlüssel.** Der LLM-API-Schlüssel jedes Anbieters wird verschlüsselt über `provisa.core.org_secrets` gespeichert (siehe unten). Die Antwort auf `GET` sagt nur, ob für jeden Anbieter ein Schlüssel gesetzt ist, und gibt den Wert nie zurück. Ein leerer String für einen Anbieter löscht seinen Schlüssel. Bei einer Installation mit einer Organisation nutzen Aufrufe dieses Anbieters dann die Umgebungsvariable des Deployments. Auf einem Server mit vielen Organisationen hat der Anbieter keinen Schlüssel, und seine Aufrufe werden abgelehnt. Siehe [Woher ein KI-Schlüssel kommt](secrets.md#where-an-ai-key-comes-from).


### Ein unstrukturiertes PDF lesen {: #reading-an-unstructured-pdf }

Dieser Abschnitt behandelt neben PDFs auch Klartextdokumente (`.txt`).

Ein PDF mit Lesezeichen, fortlaufenden Überschriftsnummern oder Überschriften, die sich deutlich vom Fließtext abheben, wird allein nach den Regeln der Referenzbibliothek gelesen. Klartext wird nach denselben Regeln gelesen, mit den Merkmalen, die er tragen kann: eine kurze, allein stehende Zeile, durchgehende Großbuchstaben, eine durch eine Reihe von `=` oder `-` unterstrichene Zeile, eine mit Doppelpunkt endende Zeile über einem eingerückten Block und Leerzeilen zwischen Blöcken. Ein Dokument ohne all das wird nach Position gelesen, und seine Abschnitte sind Schätzungen. Bei einem solchen Dokument kann das Modell der Org entscheiden, wie es gelesen wird.

Dem Modell werden eine Auswahl der Zeilen des Dokuments und die Leseregeln gezeigt, und es antwortet mit dem Leseprofil des Dokuments:

- wo das Inhaltsverzeichnis verläuft, oder dass es keines gibt;
- wo das Register verläuft, oder dass es keines gibt;
- was jede Überschriftsebene kennzeichnet.

PDF und Klartext unterscheiden sich darin, wie das Profil diese Angaben verortet:

|  | PDF | Klartext |
|---|---|---|
| Jede Beispielzeile trägt | ihre Seite, Text, Stil (Größe, fett, kursiv, Schriftart, Großbuchstaben), Überschriftsnummer und ob sie allein steht | ihre Zeilennummer, Text, Merkmale, Wortzahl, ob sie einen Block eröffnet, und Überschriftsnummer |
| Inhaltsverzeichnis und Register werden verortet nach | Seite | Zeile |
| Eine Überschriftsebene wird gekennzeichnet durch | Größe, fett, kursiv, durchgehende Großbuchstaben, Überschriftsnummer, Schriftart | durchgehende Großbuchstaben, Überschriftsnummer, Unterstreichung (`=` oder `-`), Alleinstehen, Doppelpunkt über einem eingerückten Block, Höchstzahl an Wörtern |

Ebene 1 eines PDFs kann zum Beispiel fett, 14 pt und in Großbuchstaben sein und Ebene 2 mit 1.2 nummeriert und fett. Ebene 1 eines Klartexts kann in Großbuchstaben stehen und mit `=` unterstrichen sein und Ebene 2 mit 1.2 nummeriert.

Die Regeln wenden dieses Profil dann auf jede Zeile an. Inhaltsverzeichnis und Register bleiben wie in jedem anderen Dokument aus den Abschnitten und Passagen heraus. Ein Profil, das nicht zum Dokument passt, wird nicht verwendet, und die Regeln lesen das Dokument allein. Ein Profil passt nicht, wenn:

- eine Überschriftsebene ein Merkmal nennt, das das Format nicht trägt, etwa eine Schriftgröße im Klartext;
- es sein Inhaltsverzeichnis oder Register im Klartext nach Seite oder in einem PDF nach Zeile verortet;
- sein Inhaltsverzeichnis oder Register über das Ende des Dokuments hinausläuft;
- sich sein Inhaltsverzeichnis und sein Register überschneiden;
- es weder Inhaltsverzeichnis noch Register noch eine Überschriftsebene nennt;
- es jede Seite oder Zeile auslässt;
- eine Überschriftsebene den Stil des Fließtexts hat, ohne eine Überschriftsnummer, die sie unterscheidet;
- keine Zeile des Dokuments den Stil einer Überschriftsebene hat;
- es mehr als ein Drittel der Textzeilen zu Überschriften macht.

Das Profil wird mit dem Dokument nach dessen Inhalt gespeichert, daher wird eine unveränderte Datei nie erneut gesendet, und ihre Abschnitte bleiben über erneute Scans hinweg gleich. Ein Steward kann das Profil im Detailpanel des Dokuments korrigieren: Die Korrektur eines PDFs gibt Seiten und Schriftstile an, die eines Klartexts Zeilen und Textmerkmale. Die Korrektur wird auf dieselbe Weise geprüft und ersetzt das Profil des Modells, bis sich die Datei ändert.

Zwei Einstellungen unter **Admin → AI Models** schalten es ein:

- ein Modell für `library_pdf_structure`, das keinen Standard hat;
- **Read the structure of unstructured PDFs and plain text with this model** (`library.pdf_structure_by_model` in `PUT /admin/ai-models`), standardmäßig aus.

Das Modell wird nur zu einem PDF oder Klartext gefragt, in dem die Regeln keine Struktur finden, und nur, solange beides gesetzt ist. Sonst lesen die Regeln das Dokument allein. Jedes andere Format wird allein nach den Regeln gelesen. Ein benanntes Modell, dessen Anbieter keinen Schlüssel hat, lässt die Indexierung des Dokuments mit dem Grund scheitern, ebenso ein fehlgeschlagener Modellaufruf: Die Regeln springen dann nicht ein.

## Verschlüsselte Secrets pro Organisation {: #per-org-encrypted-secrets }

`provisa/core/org_secrets.py` speichert Zugangsdaten, die niemals im Klartext in der Datenbank erscheinen dürfen. Er enthält die API-Keys der KI-Anbieter (`{vendor}_api_key`) und den Jev-Key (`jev_api_key`).

Werte werden mit dem prozessweiten `encryption_service` aus `provisa.encryption.runtime` verschlüsselt, demselben Mechanismus wie bei `api_sources.auth`.

Zwölf `aisuite`-kompatible Vendors werden unterstützt: `anthropic`, `openai`, `cohere`, `groq`, `mistral`, `xai`, `deepseek`, `together`, `fireworks`, `nebius`, `sambanova` und `inception`. Google, AWS und Azure sind ausgeschlossen, da sie Konfiguration über einen reinen API-Key hinaus erfordern (Projekt-IDs, IAM-Rollen, Region). Vendors mit lokalem Endpunkt (`ollama`, `lmstudio`) haben keinen Key und sind aus demselben Grund ausgeschlossen.

Die Übergabe von `value=None` an `write_org_secret` löscht die Zeile. Aufrufer, die ein Secret lesen, verbrauchen es sofort (z. B. um einen LLM-Client zu erstellen) und dürfen es in keiner API-Antwort widerspiegeln.

## Automatisch generierte REST- & JSON:API-Endpunkte {: #auto-generated-rest-jsonapi-endpoints }

Registrierte Tabellen werden neben der GraphQL-Schnittstelle als REST- und JSON:API-Endpunkte offengelegt.

| Schnittstelle | Mount-Pfad | Spezifikation |
| ----------- | ----------- | ------ |
| REST | `/rest/<table-id>` | Einfaches GET/POST mit Query-Parametern |
| JSON:API | `/jsonapi/<table-id>` | konform mit [jsonapi.org](https://jsonapi.org): Paginierung, Beziehungen, Fehlerobjekte |

Diese Endpunkte wenden dieselbe Sicherheits-Pipeline (RLS, Maskierung, Rollenprüfungen) an wie der GraphQL-Endpunkt.

## Subscriptions

SSE-Subscriptions werden unter `GET /data/subscribe/{table}` bereitgestellt. Drei Zustellungsmodi:

| Modus | Mechanismus | Wann verwendet |
| ------ | ----------- | ----------- |
| **LISTEN/NOTIFY** | PostgreSQL-`LISTEN` auf einem Kanal | PG-Quellen mit Mutationsaktivität |
| **Polling** | Abfrage im Intervall erneut ausführen | Nicht-PG-Quellen, oder wenn CDC nicht verfügbar ist |
| **Debezium-CDC** | Kafka-Topic von Debezium-Connector | Hochfrequente Change-Streams |

Der Client empfängt `text/event-stream` mit einem JSON-Event pro geänderter Zeile oder Diff.

## Event- & Webhook-System

Datenbankmutationen (INSERT/UPDATE/DELETE) können über die Module `events/` und `webhooks/` ausgehende Events auslösen.

```text
Mutation executed → EventDispatcher → match event trigger rules
                                          ↓
                               WebhookExecutor → HTTP POST to configured URL
```

Event-Trigger werden in der Konfiguration definiert und nach Tabelle, Operationstyp und optionalem Zeilenfilter gematcht. Webhook-Payloads enthalten den Operationstyp, die geänderte Zeile und den Rollenkontext.

## Hintergrunddienste {: #background-services }

Vier Hintergrundschleifen starten während der App-Lifespan (`api/app.py`):

| Dienst | Intervall | Zweck |
| --------- | ---------- | --------- |
| MV-Refresh-Schleife | 30 s | Pollt `get_due_for_refresh()`, führt CTAS oder DELETE+INSERT auf veralteten materialisierten Sichten aus |
| Hot-Replikations-Auswertung | `replication.hot_interval` | Befördert eine Tabelle, deren Anweisungszahl ihren Schwellenwert überschritten hat, und fordert ihr Replikat an; stuft eine herab, die unter die Hälfte gefallen ist. Läuft in dem einen Prozess, der die Scheduler-Sperre hält |
| Hot-Table-Auffrischung | `hot_tables.refresh_interval` | Liest jede im Speicher gehaltene Tabelle erneut aus ihrer Quelle und verwirft jede, die sich nicht lesen lässt. Läuft in jedem Worker, über dessen eigene Zeilen |
| API-Source-Poller | Intervall pro Quelle | Ruft entfernte REST-/GraphQL-/gRPC-Quellen erneut ab und cacht sie neu |

### Hot-Tabellen und bei Last replizierte Tabellen {: #hot-tables-and-replicated-when-busy-tables }

| Stufe | Storage | Beförderungskriterium | Zugriffslatenz |
| ------ | --------- | ------------------- | ---------------- |
| Hot | In-Process-Speicher | Zeilenanzahl < Schwellenwert, oder ist Beziehungsziel | <1 ms |
| Bei Last repliziert | Replikat im Store der Engine | `replicate` ist Default oder Hot-N und die regulierten Anweisungen, die die Tabelle lesen, haben ihren Schwellenwert überschritten | Der eigene Lesezugriff der Engine auf ihren Store |
| Cold | Entfernte Quelle | Standard | 50–500 ms |

Eine Tabelle liegt in höchstens einer der beiden: Eine Tabelle, die die Hot-Stufe verwaltet, wird nicht wegen Last repliziert.

Eine kleine Tabelle, die die Engine liest, wird standardmäßig aus dem Speicher beantwortet. Die erste Anweisung, die die Engine über eine Tabelle mit höchstens `hot_tables.auto_threshold` Zeilen (standardmäßig 1.000) ausführt, oder über die ebenso kleine Zieltabelle einer Beziehung, etwa in einem Join mit der Tabelle einer anderen Quelle, lädt sie ganz in den Speicher des Workers, der den Lesezugriff bedient hat. Spätere Anweisungen, die die Engine dort ausführt, werden aus diesen Zeilen beantwortet. Eine Anweisung, die direkt an ihre eigene Quelle geht, lädt nichts und liest die aktuellen Zeilen aus dieser Quelle, auch während die Tabelle im Speicher liegt.

- **Ein Schreibvorgang über Provisa** zeigt sich beim nächsten Lesezugriff auf jedem Worker. Der Schreibvorgang ändert eine Marke, die für die Tabelle im gemeinsamen Redis geführt wird, oder in der Control Plane, wenn das Deployment kein gemeinsames Redis oder die Plattform mehrere Regionen hat. Ein Worker prüft die Marke, bevor er aus dem Speicher antwortet, und liest die Quelle, wenn sie sich geändert hat. Die Prüfung ist ein Roundtrip zu diesem Store für jede Anweisung, die aus einer im Speicher gehaltenen Tabelle beantwortet wird.
- **Eine Änderung an der Quelle außerhalb von Provisa** zeigt sich nach dem Auffrischungsintervall, `hot_tables.refresh_interval` (wenn nicht gesetzt, die Standardlebensdauer einer materialisierten Sicht, 300 Sekunden).
- **Um es für eine Tabelle auszuschalten**, setzen Sie `hot: false` an der Tabelle in der Konfigurationsdatei. `hot: true` lädt die Tabelle beim Serverstart und beantwortet jeden Lesezugriff auf sie aus dem Speicher. Keine Tabelle wird über `hot_tables.max_rows` (wenn nicht gesetzt, die obige Größengrenze) oder `hot_tables.max_bytes` hinaus gehalten.

## Metadaten-Import (Hasura v2 / DDN) {: #metadata-import-hasura-v2-ddn }

Bestehende Hasura-Deployments können ohne manuelles Umschreiben in eine Provisa-Konfiguration konvertiert werden.

| Modul | Eingabe | Ausgabe |
| -------- | ------- | -------- |
| `hasura_v2/` | Hasura-v2-`metadata.yaml` | Provisa-`config.yaml` |
| `ddn/` | Hasura-DDN-Supergraph-JSON | Provisa-`config.yaml` |

Beide Konverter bilden getrackte Tabellen, Beziehungen, Berechtigungen und Remote-Schemas ab. Das Ergebnis ist eine vollständige Provisa-Konfiguration, bereit für das Deployment.

## Apollo Federation

`compiler/federation.py` legt Provisa als Apollo-Federation-v2-Subgraph offen. Die Subgraph-SDL wird automatisch aus dem veröffentlichten Schema generiert, mit `@key`-Direktiven auf Primärschlüsselspalten und `@external`-/`@provides`-Annotationen auf quellenübergreifenden Beziehungen. Provisa beantwortet die vom Federation-Gateway benötigten `_entities`- und `_service`-Abfragen.

## Cursor-basierte Paginierung {: #cursor-based-pagination }

Alle Listenabfragen unterstützen Relay-artige Cursor-Paginierung über `compiler/cursor.py`. Clients übergeben `first`/`after` (vorwärts) oder `last`/`before` (rückwärts). Der Compiler kodiert die Zeilenposition als opaken Base64-Cursor und injiziert die passenden `WHERE`-/`LIMIT`-Klauseln. Jede Listenabfrage gibt ein `pageInfo`-Objekt zurück:

| Feld | Typ | Beschreibung |
| ------- | ------ | ------------- |
| `hasNextPage` | Boolean | Wahr, wenn nach dieser Seite weitere Ergebnisse existieren |
| `hasPreviousPage` | Boolean | Wahr, wenn vor dieser Seite Ergebnisse existieren |
| `startCursor` | String | Cursor des ersten Knotens auf dieser Seite |
| `endCursor` | String | Cursor des letzten Knotens auf dieser Seite |

## Aggregatabfragen {: #aggregate-queries }

Jede registrierte Tabelle erhält ein automatisch generiertes `{table}_aggregate`-Root-Feld (`compiler/aggregate_gen.py`). Der Aggregat-Typ legt `count`, `sum`, `avg`, `min`, `max` pro numerischer Spalte offen sowie `nodes` für gefilterten Zeilenzugriff mit voller Feldauswahl (dieselbe RLS/Maskierung wie die Basisabfrage). Ein Aggregat über eine Tabelle, von jeder Oberfläche (SQL oder kompiliert), wird ohne jede Deklaration aus einer frischen materialisierten Sicht beantwortet, die es vorab aggregiert. Eine Sicht, deren SQL ein `GROUP BY` über eine Tabelle mit benannten `SUM`, `COUNT`, `MIN` und `MAX` ist, bedient die Aggregate, die nach einer Teilmenge ihrer Gruppierungsspalten gruppieren und nur auf ihnen filtern. Jedes Aggregat wird über die gespeicherten neu aggregiert (`COUNT` als Summe der gespeicherten Zählungen, `AVG` aus einer gespeicherten Summe und Zählung derselben Spalte); was die Sicht nicht exakt beantworten kann, bleibt der Tabelle überlassen. Die Umschreibung läuft nach der Governance, sodass ein Zeilenfilter auf einer der Gruppierungsspalten der Sicht auf die Sicht übertragen wird, und ein Zeilenfilter auf einer anderen Spalte oder eine Maske über einer summierten Spalte überlässt das Lesen der Tabelle.

## Automatic Persisted Queries (APQ)

`apq/cache.py` implementiert das Apollo-APQ-Wire-Protokoll. Sendet ein Client nur einen Abfrage-Hash (`extensions.persistedQuery`), schlägt Provisa ihn in Redis nach. Bei einem Miss gibt es einen `PersistedQueryNotFound`-Fehler zurück; der Client wiederholt mit dem vollständigen Abfragetext, den Provisa speichert. Das ist getrennt vom Result-Caching (`cache/`).

## Vererbte Rollen {: #inherited-roles }

Rechte und Berechtigungen werden zur Laufzeit unterschiedlich aufgelöst.

Eine Rolle benennt die Rollen, von denen sie erbt, der Reihe nach in `parents`. Beim Runtime-Build durchläuft `security/inheritance.py` die Vorfahren jeder Rolle in dieser Reihenfolge per Tiefensuche, jeden einmal, und faltet sie in die eigenen Kopien der geladenen Daten des Builds, sodass jeder spätere Lookup weiterhin nach der handelnden Rollen-ID indiziert bleibt.

**Rechte.** Eine Rolle hält, was ihr gegeben wird, geschnitten mit der Vereinigung dessen, was ihre übergeordneten Rollen halten, für Capabilities, Domänen und Regionen gleichermaßen, über `effective_rights`. Die Capabilities einer Standardrolle kommen zu denen ihrer Vorfahren hinzu, statt sie zu schneiden.

**Berechtigungen.** Das `visible_to` einer Spalte, einer Metrik, einer Funktion oder eines Webhooks gilt für eine Kindrolle, wenn ein Eintrag diese Kindrolle oder eine Vorfahrenrolle in der Kette des Kindes nennt. `expand_grants` hängt die Kindrolle an jede Berechtigungsliste an, die einen Vorfahren nennt. Die Auflösung der Maskeneinträge übernimmt separat `security/masking.resolve`, das dieselbe Kette durchläuft.

**Zeilenfilter.** RLS wird pro Tabelle aufgelöst: die eigene Regel der Kindrolle (ihre Tabellenregel vor ihrer Domänenregel) UND die Regeln, die ihre übergeordneten Rollen auflösen, mit OR kombiniert. Eine übergeordnete Rolle ohne Regel steht für jede Zeile. Schreibeinschränkungen werden je Operation auf dieselbe Weise aufgelöst: Ihre Spalten werden vereinigt, ihre Zeilen- und Prüfbedingungen mit OR kombiniert.

**Eigenschaften.** Eine Eigenschaft (Rate-Limit, `max_rows`, ein Sitzungswert) stammt von der Rolle selbst, sonst vom ersten Vorfahren, der sie setzt, gesucht per Tiefensuche in der deklarierten Reihenfolge der übergeordneten Rollen.

Eine übergeordnete Rolle muss existieren und genau einmal genannt sein. Eine Rolle kann weder direkt noch über einen Zyklus ihre eigene übergeordnete Rolle sein. Eine Rolle, von der andere Rollen erben, kann nicht gelöscht werden, bis alle Kindrollen umgehängt wurden.

Die Standardrollen sind in `core/standard_roles.yaml` definiert, werden bei jedem `init_schema` in jedes Modellschema geschrieben (`db.assert_standard_roles`) und von den Admin-Oberflächen und dem Config-Loader abgelehnt. Jede ist eine Aufgabe: `viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin` und `platform_admin`. Eine Anfrage handelt mit den Rollen, die sie nennt, jede geprüft als in der Umgebung zugewiesen, in der sie bedient wird; mehrere Rollen handeln als eine Meta-Rolle, die Vereinigung ihrer Rechte (`security/meta_role.py`). Weil Rollen und Zuweisungen Zeilen im Schema jeder Umgebung sind, ergibt sich, was eine Person in einer Umgebung darf, nur aus dem, was dort zugewiesen ist, und keine Umgebung überschreibt ein Recht. Die Sandbox-Rolle, die ein „Try it Out"-Besucher hält, ist eine Vereinigung von Standardrollen; der Besucher liest die Spalten einer kopierten Demo über die Berechtigungen, die `viewer` oder `data_steward` nennen, die die Sandbox erbt.

## ABAC-Genehmigungs-Hook {: #abac-approval-hook }

`auth/approval_hook.py` ist ein pluggable Autorisierungs-Hook, der vor der Abfrageausführung, nach RLS und Maskierung, aufgerufen wird. Er integriert sich mit externen Policy Engines (OPA, benutzerdefinierte ABAC-Dienste).

| Einstellung | Beschreibung |
| --------- | ------------- |
| Transport | `webhook` (HTTP POST), `grpc` oder `unix_socket` |
| Scope | Pro Tabelle, pro Quelle oder global |
| Fallback-Richtlinie | `allow` oder `deny`, wenn der Hook-Endpunkt nicht erreichbar ist |

## Automatische Enum-Typ-Erkennung {: #enum-type-auto-detection }

`compiler/enum_detect.py` untersucht beim Erzeugen des Schemas die nativen Enum-Typen von PostgreSQL (`pg_enum`). Eine Spalte mit einem benutzerdefinierten PostgreSQL-Enum-Typ wird zu einem GraphQL-Enum-Typ, und ihre Werte werden zu Enum-Mitgliedern statt String-Skalaren.

## Geplante Trigger {: #scheduled-triggers }

`scheduler/jobs.py` verwendet APScheduler, um Hintergrund-Jobs auszuführen, die als Cron- oder Intervall-Trigger definiert sind. Jeder Job kann an eine Webhook-URL POSTen oder eine Mutation gegen den Daten-Endpunkt ausführen; die Live-Kafka-Ausgabe einer Tabelle (`live.outputs`) wird auf demselben Scheduler abgefragt. Trigger werden über die Admin-API (`scheduledTrigger`-Mutations) oder den Schlüssel `scheduled_triggers` in der YAML-Konfiguration konfiguriert.

## Federation-Performance-Hinweise {: #federation-performance-hints }

`compiler/hints.py` parst Steward-Hinweise, die als Kommentare in Abfragen eingebettet sind, mit Provisas Kommentarsyntax. Das Hinweisformat variiert je nach Abfragesprache:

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

| Hinweis | Effekt |
| ------ | -------- |
| `route=federated` | Federation über die Federation-Engine erzwingen, direktes Treiber-Routing umgehen |
| `route=direct` | Direkte Treiberausführung erzwingen |
| `cache=true` | Diese Abfrage für den Antwort-Cache anmelden (SQL-Kommentarform: `-- @provisa cache=true`) |
| `cache_ttl=N` | Anmelden und das gecachte Ergebnis N Sekunden behalten (`-- @provisa cache_ttl=N`) |

Der Antwort-Cache ist pro Anfrage opt-in: GraphQL nutzt die Direktive `@cached(ttl: Int)`, SQL und Cypher den Kommentar `cache`/`cache_ttl`, gRPC die Aufruf-Metadaten `x-provisa-cache` / `x-provisa-cache-ttl`. Der Hinweis gilt auf jedem Transport, der die Sprache trägt (Cypher über HTTP, Bolt und Arrow Flight; GraphQL über HTTP und Arrow Flight). Eine Anfrage ohne Hinweis liest und schreibt den Cache nie, und keine Form liest aktuellere Daten, als die Quellen- und Tabelleneinstellungen des Betreibers erlauben. Siehe [Cache](configuration.md#per-request-opt-in).

## Schreibeinschränkungen und Presets in Mutationen {: #write-restrictions-and-presets-in-mutations }

Die `write_grants` einer Tabelle legen je Rolle und Operation fest, welche Spalten ein Schreibvorgang nennen darf, welche Zeilen er berühren darf und welche Werte die Berechtigung selbst setzt. `compiler/write_admission.py` lässt jeden Schreibvorgang in der Governance-Stufe zu, sodass GraphQL, SQL, Cypher und die übrigen Oberflächen dieselbe Antwort erhalten: das Recht `write`, die Berechtigung der Rolle für die Operation, die Spalten, die der Anweisung hinzugefügten Presets, das per AND in das `WHERE` aufgenommene Prädikat `rows` und das auf die neuen Zeilen ausgewertete `check`, bevor etwas eine Quelle erreicht. Presets stammen aus einer Sitzungsvariable, einem Literal oder dem Zeitpunkt des Schreibvorgangs. Die Anweisung darf eine Preset-Spalte nicht liefern, daher stehen Presets nicht im generierten GraphQL-Mutations-Eingabetyp.

## GraphQL-Voyager-Schema-Explorer

Die Admin-UI (`provisa-ui/src/pages/SchemaExplorer.tsx`) bettet GraphQL Voyager als interaktive Schema-Visualisierung ein. Es zeichnet das rollenbezogene Schema als Entity-Relationship-Diagramm, das sich verschieben, zoomen und anklicken lässt, mit Tabellen als Knoten und Beziehungen als Kanten. Das gezeigte Schema ist immer auf die gerade gewählte Rolle gefiltert.

## Reihenfolge der Sicherheitsdurchsetzung {: #security-enforcement-order }

Für das Abfragen gibt es keine Fähigkeitsschranke; die Governance kommt ganz aus Kontrollen auf der Datenebene. Eine Raw-SQL-Anfrage wird für jede Tabelle außerhalb des Objektbereichs der Rolle abgelehnt (HTTP 403), bevor die Governance läuft.

1. **Objektsichtbarkeit**: Rollenspezifisches Schema verbirgt nicht autorisierte Tabellen/Spalten; Tabellen außerhalb des Scopes in Raw-SQL werden abgelehnt
2. **Beziehungsdurchsetzung**: Traversierungen müssen im genehmigten Beziehungskatalog existieren, sofern die Rolle nicht `ignore_relationships` hält. Unter den vordefinierten Systemrollen hält nur `modeler` es. Im Hochsicherheitsmodus wird die Capability ignoriert, und keine Traversierung entkommt dem Katalog
3. **RLS**: WHERE-Klausel-Injektion pro Tabelle, pro Rolle
4. **Spaltenmaskierung**: Datentransformation pro Spalte, pro Rolle
5. **Zeilenobergrenze (LIMIT)**: Zeilenanzahl-Obergrenze für Rollen ohne `full_results`; zufälliges statistisches Sampling ist ein separates Nutzer-Abfrage-Feature

Alle vier Abfrageschnittstellen (HTTP, Flight, gRPC, pgwire) setzen dieselbe Stage-2-Governance-Pipeline durch; kein Client-Pfad kann sie umgehen, ohne den Server zu umgehen.

## Skalierbarkeitsgrenzen {: #scalability-limits }

Provisa ist eine dünne Schicht zum Kompilieren und Routen und fügt der Abfragelatenz einstellige Millisekunden hinzu. Wege, auf denen Provisa die Ergebnisdaten serialisiert, sind allerdings durch den Prozessspeicher begrenzt. Zwei Wege haben gar keine Grenze:

| Pfad | Speicherbegrenzt? | Geeignet für |
| ------ | -------------- | ------------- |
| JSON inline (HTTP) | Ja | Kleine bis mittlere Ergebnisse |
| **Arrow-Flight-Streaming (gRPC :8815)** | **Nein** | **Unbegrenzt; Streaming über Zaychik oder Warehouse-Arrow-API** |
| Protobuf gRPC inline (:50051) | Ja | Mittlere Ergebnisse, Service-zu-Service |
| Redirect: Provisa-Upload (JSON, CSV, NDJSON, Arrow IPC) | Ja | Mittlere Ergebnisse, Datei-Download |
| **Redirect: CTAS (Parquet, ORC)** | **Nein** | **Unbegrenzt; Federation-Engine schreibt nach S3** |

### Schwellenwert-Sondierung {: #threshold-probing }

Für schwellenwertbasierten Redirect injiziert Provisa `LIMIT threshold + 1` als Sonde in die Abfrage. Hat das Ergebnis weniger Zeilen, wird es inline zurückgegeben (vollständiges Ergebnis, keine verschwendete Arbeit). Erreicht das Ergebnis das Limit, wird die Sonde verworfen und die vollständige Abfrage über CTAS oder Provisa-Upload erneut ausgeführt. Das vermeidet `SELECT COUNT(*)` (das manche Quellen nicht optimieren) und funktioniert bei jeder Quelle.

Für große analytische Workloads verwenden Sie entweder:

- **Arrow Flight** (Port 8815) für Streaming zu Daten-Tools; Batches fließen durch Provisa, ohne materialisiert zu werden
- **Parquet-/ORC-Redirect** für dateibasierte Exporte: Die Federation-Engine schreibt direkt nach S3, und Provisa gibt eine signierte URL zurück

## Infrastruktur {: #infrastructure }

| Dienst | Image | Port | Zweck |
| --------- | ------- | ------ | --------- |
| Provisa API | (Host-Prozess) | 8001 | HTTP-/REST-Endpunkt |
| Provisa Flight | (Host-Prozess) | 8815 | Arrow-Flight-gRPC-Server |
| Provisa gRPC | (Host-Prozess) | 50051 | Protobuf-gRPC-Server |
| Federation Engine | `trinodb/trino` (Standard) oder externes Warehouse | 8080 / variiert | Query-Federation-Engine: Trino für den eingebetteten Stack; Snowflake/Databricks/BigQuery/Fabric/Synapse/DuckDB für Warehouse-Ziele |
| Zaychik | `provisa-zaychik` (aus dem Quellcode gebaut) | 8480 | Arrow-Flight-SQL-Proxy für Trino; für Warehouse-Engines nicht erforderlich |
| PostgreSQL | `pgvector/pgvector:pg16-trixie` | 5432 | Konfigurationsmetadaten + Iceberg-Katalog |
| MongoDB | `mongo:7` | 27017 | Demo-NoSQL-Datenquelle |
| MinIO | `minio/minio` | 9000/9001 | S3-kompatibler Objektspeicher |
| Redis | `redis:7-alpine` | 6379 | Query-Result-Cache |
| PgBouncer | `edoburu/pgbouncer` | 6432 | Connection Pooling für PG |
| Kafka | `confluentinc/cp-kafka:7.6.0` | 9092 | Streaming-Datenquellen |
| Schema Registry | `confluentinc/cp-schema-registry:7.6.0` | 8081 | Avro-/Protobuf-Schema-Management |
