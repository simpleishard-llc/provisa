# Provisa

**Verbinden Sie Postgres, Snowflake und Salesforce. Fragen Sie ab mit SQL, GraphQL oder Ihrem KI-Agenten. In 5 Minuten.**

Von der ersten Abfrage an gesteuert.

---

Provisa ist eine herstellerneutrale, KI-native Data Fabric für gemischte Workloads (operativ und analytisch, Lesen und Schreiben). Darunter liegt eine Data Control Plane: ein Compiler und eine Laufzeitumgebung, die die Komponenten, die Sie bereits haben, in diese Fabric verwandeln, on-premises, in der Cloud oder über beide hinweg unter einem Modell. Deklarieren Sie eine kleine Menge semantischer Primitive, und die ganze gesteuerte API ergibt sich daraus.

Es ist so gebaut, wie ein Betriebssystem gebaut wird. Quelltreiber, Engine-Treiber und Secrets-Treiber werden eingesteckt und ausgetauscht, ohne neu zu installieren, Befehlsbindungen beantworten die Aufrufe anderer Werkzeuge, und Clients verbinden sich über Standardprotokolle.

Die Primitive sind [Quellen](docs/sources.md), [Tabellen](docs/configuration.md#tables), [Beziehungen](docs/configuration.md#relationships), [Begriffe](docs/ontology.md), [Rollen](docs/access-model.md), [Capabilities](docs/access-model.md#capabilities), [Berechtigungen](docs/access-model.md#grants), [Geltungsbereich](docs/access-model.md#scope), [Produkte](docs/data-products.md) und Verträge.

Jede Sprache wird zu einer einzigen IR kompiliert. Die Governance wird dort angewendet und in die native Abfrage hinuntergereicht, die Ihre Engine ausführt.

Provisa kompiliert jede Anfrage und übergibt sie Ihrer Engine. Ergebnisse streamen zurück. Es skaliert horizontal und vertikal, um Ihre Workloads zu bedienen, und die schwere Rechenarbeit wird an Ihre Engine ausgelagert.

Aus dem einen Modell folgen vier Dinge:

- **Quellenübergreifende Abfragen.** Jede SQL-Datenbank, jede API und jeder Dateispeicher kann eine Quelle sein, auch Salesforce, ServiceNow und Stripe. Die SaaS-Systeme, auf denen Ihr Geschäft läuft, lesen sich als Tabellen neben Ihren Datenbanken, an Ort und Stelle, ohne vorherige Pipeline in ein Warehouse. Die Föderation wird im Modell deklariert; die Engine, die Sie wählen, führt sie aus.
- **Metriken.** Eine Metrik ist ein benanntes, reguliertes Aggregat. Definieren Sie sie einmal, und jedes Werkzeug und jede Sprache, die danach fragt, bekommt dieselbe Definition.
- **Ontologie.** Das Business-Glossar ist ein Graph aus Begriffen, ihren Definitionen und ihren Beziehungen. Provisa bildet ihn auf die Tabellen und Spalten ab, die die Werte halten. Ein Begriff bleibt ein Entwurf, bis er Daten erreicht. Das Glossar sagt, was ein Begriff ist; eine Metrik sagt, wie eine Zahl berechnet wird.
- **Governance.** Sechs Prüfebenen werden in jeden Abfrageplan kompiliert, in jeder Sprache und über jedes Protokoll. Jede Anfrage wird gleich festgehalten: wer was abgefragt hat, als welche Rolle, unter welcher Richtlinie. Traces, Metriken und Logs sind als abfragbare Tabellen neben Ihren Geschäftsdaten registriert.

Sie können es auf zwei Arten nutzen, und beide lassen sich kombinieren:

- **Zum Modernisieren.** Modellieren Sie Ihre Landschaft, lassen Sie Provisa das native SQL für jede Quelle erzeugen, und übernehmen Sie dieses SQL dann im Zielsystem. Provisa ist die Brücke für den Übergang, und Sie können es danach weglassen.
- **Für dauerhafte Governance.** Behalten Sie es als den Weg, den jede Abfrage nimmt, damit Definition, Durchsetzung und Audit zusammenbleiben, solange die Landschaft existiert.

## Eine Demo ausprobieren {: #try-a-demo }

Am schnellsten geht es mit einer Live-Demo im Browser, ohne Installation: [provisa.dev/demos](https://provisa.dev/demos). Jede öffnet eine private Sandbox mit einer geführten Tour.

In einem Checkout dieses Repositorys können Sie jede Demo auf Ihrem eigenen Rechner ausführen:

```bash
./start-ui-install.sh --list-demos     # the demos you can run, and which are published
./start-ui-install.sh --demo weblogs   # start one, with its tour
```

Eine veröffentlichte Demo wird als fertiges Bundle geladen; die anderen laufen aus `demo/named/<name>/`. Der Lauf aus einem Checkout braucht Rust (`cargo`): Bevor die API startet, baut das Startskript mit `rust/build-local.sh` `provisa._encoders`, die Rust-Encoder, die pgwire, gRPC und JSON verwenden, wenn `provisa/_encoders.so` fehlt oder älter ist als seine Quellen unter `rust/`, und bricht ab, wenn `cargo` fehlt oder der Build fehlschlägt. Alle Optionen finden Sie in [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md).

## Das Modell {: #the-model }

Vier Ideen tragen das ganze Design. Jede Quelle wird auf Tabellen zurückgeführt. Jede Abfrage wird auf eine SQL-ähnliche Form zurückgeführt. Die Erreichbarkeit entscheidet, was live abgefragt und was zuerst kopiert wird. Und eine Aktualitätsstrategie hält jede Kopie und jeden abgeleiteten Datensatz so aktuell, wie es nötig ist.

Beginnen wir mit den Quellen. Jede wird als Menge zweidimensionaler Tabellen über einem gemeinsamen Typsystem ausgedrückt, und das ist der einzige Vertrag, den eine Quelle erfüllen muss, um zur Datenlandschaft zu gehören. Eine MySQL- oder PostgreSQL-Tabelle ist schon eine. Ein GraphQL-Abfrageergebnis wird eine, sobald es abgeflacht ist. SPARQL-Triplestores und Neo4j sehen überhaupt nicht wie Tabellen aus, aber Sie liefern eine Abfrage mit tabellarischem Ergebnis, und die Abfrage wird zum Adapter. Gleich welche Quelle: Die Landschaft sieht Zeilen, Spalten und Typen. Eine neue Art von Quelle anzubinden heißt, diesen einen Vertrag zu erfüllen, manchmal mit etwas menschlicher Hilfe. Niemand schreibt eine Spezialintegration.

Abfragen werden genauso behandelt. SQL ist bei allen Dialekten die Sprache der Analyse über Tabellen, und das macht eine SQL-ähnliche Form zum natürlichen gemeinsamen Ziel. Also wird jede Anfrage, in welcher Sprache sie auch kommt, zuerst auf diese Form abgesenkt. SQL und GraphQL lassen sich leicht absenken. Die Pfade und die Graph-Semantik von Cypher kosten echte Arbeit, aber sie kommen an. Weil alles durch eine Form läuft, bevor irgendetwas anderes passiert, greift die Governance an einer Stelle, gleich in welcher Sprache die Anfrage kam.

Mit tabellarischen Quellen und einer Abfrageform deckt das Modell beides ab, Live-Abfragen und Warehousing, also das, was eine Live-Query-Engine wie Trino tut, plus die Materialisierung, auf die solche Engines angewiesen sind. Die **Erreichbarkeit** verbindet beides. Kann die Engine eine Quelle dort abfragen, wo sie ist, oder müssen ihre Daten zuerst an einen abfragbaren Ort kopiert werden? Die Antwort teilt die Landschaft in das, was live gelesen, und das, was kopiert wird.

Die meisten Datenbanken haben schon eine Art Live-Verbindung: `ATTACH` in DuckDB, `postgres_fdw` in PostgreSQL, externe Links in Databricks. Daher können die meisten Datenbanken bis zu einem gewissen Grad als Föderations-Engine dienen. Keine deckt alles ab. Jede erreicht eine bestimmte Menge von Quellen und kopiert den Rest, und keine sagt klar, was was ist. Das Modell macht die Erreichbarkeit ausdrücklich, als festgelegte Menge von Methoden pro Quelle, die sagen, was die Engine live erreicht und, im Umkehrschluss, was kopiert werden muss.

Bleibt die Aktualität. Wie aktuell muss die Kopie jeder Quelle sein, die die Engine nicht erreicht? In der Praxis gibt es nur wenige Antworten: auf Abruf, nach Zeitplan, auf ein Änderungssignal (CDC, ein Wasserzeichen, ein Snapshot) oder fixiert. Eine pro Quelle zu wählen, ist die ganze Aktualitätsrichtlinie.

Abgeleitete Datensätze passen in dieselbe Form: abgeleitete Tabellen, Aggregate, die Ausgabe einer Transformation. Sie werden in derselben Form geschrieben, also bekommen Sie die Lineage umsonst. Der Weg von jedem Ursprungssystem bis zur Endausgabe ist die Definition, die sie erzeugt hat, von Anfang bis Ende lesbar. Beim Aufbau stellt sich die Aktualitätsfrage einen Schritt weiter: Wird der Datensatz nach Zeitplan aktualisiert, erst wenn seine Vorbedingungen erfüllt sind, fortlaufend oder als fixierter historischer Snapshot? Die Möglichkeiten sind dieselbe kleine Menge wie bei einer Quellkopie, also nutzt die Aufbaurichtlinie eines abgeleiteten Datensatzes dasselbe Vokabular.

Dimensionale Modelle folgen direkt daraus. Fakten und Dimensionen eines Sternschemas sind abgeleitete Datensätze wie alle anderen. Eine Dimension ist eine abgestimmte, deduplizierte Projektion, eine Faktentabelle ein auf eine Granularität reduzierter Join mit Aggregat, jede mit eigener Aufbau- und Aktualitätsrichtlinie. Slowly Changing Dimensions brauchen nichts Besonderes, denn ein fixierter Snapshot ist Typ-2-Historie und ein geplanter Neuaufbau Typ 1. Weil das Schema im Modell definiert und an die Tabellen keines einzelnen Warehouse gebunden ist, lassen sich dieselben Fakten und Dimensionen in Oracle oder Databricks aufbauen oder virtuell über einer MPP-Engine belassen, ohne Neumodellierung.

Data Vault passt genauso, eine Schicht früher. Hubs sind deduplizierte Datensätze aus Geschäftsschlüsseln, Links die registrierten Beziehungen zwischen ihnen, und Satelliten sind nur anhängende, zeitgestempelte Attributdatensätze, die die Historie halten. Ein Satellit ist ein abgeleiteter Datensatz mit der Änderungssignal-Strategie. Sein Ladedatum plus Hashdiff ist Änderungserfassung auf beschreibenden Attributen, und seine rein anhängende Historie ist die Strategie des fixierten Snapshots. Point-in-Time- und Bridge-Tabellen sind weitere abgeleitete Datensätze, gebaut für Abfragegeschwindigkeit. Ein Raw Vault ist also eine Menge abgeleiteter Datensätze im Modell und ein Sternschema eine Projektion daraus, beide erzeugt und beide zwischen Engines übertragbar. Sie entscheiden weiterhin, was ein Hub wird, die Granularität eines Satelliten und wie aufgeteilt wird. Ist das entschieden, lebt die Entscheidung im Modell, und kein ETL schweißt sie an ein Warehouse.

Beide Muster deklarieren Sie mit **zwei Abkürzungen** statt handgeschriebener Views. Sie sind die Bausteine, aus denen jedes Sternschema und jeder Data Vault besteht, und legen Sie auf keine der beiden Methoden fest:

- **`entity`** ist eine geschlüsselte, deduplizierte Projektion einer Quelle, die Historie halten kann. Deklarieren Sie den Schlüssel, die Attribute und einen Historienmodus, und Provisa baut eine Materialized View. Verlangen Sie Historie, baut es stattdessen eine **bitemporale MV** (`scd2` → delta, `snapshot` → snapshot). Ein Konstrukt liefert eine Kimball-**Dimension** (SCD1 oder SCD2) oder einen Data-Vault-**Hub mit Satellit**.
- **`fact`** verknüpft mit Entitätsschlüsseln, reduziert auf eine deklarierte Granularität und aggregiert Kennzahlen. Provisa baut eine Aggregat-MV plus die registrierten Beziehungen zu den Entitäten. Ein Konstrukt liefert eine Stern-**Faktentabelle** oder einen Data-Vault-**Link**; ein Fakt ohne Kennzahlen ist ein reiner Schlüsselmengen-Link.

Jede `entity` und jeder `fact` wird genau zu den Materialized Views, bitemporalen Einstellungen und Beziehungen, die ein Modellierer sonst von Hand schreiben würde, sodass das Warehouse im Modell bleibt und ohne Neumodellierung zwischen Engines wechselt. Deklarieren Sie eines in der Admin-Oberfläche (das Formular **Model**) oder über die Admin-API (`registerEntity` / `registerFact`). Das Modell erzeugt einen Kimball-Stern oder einen Data Vault für Sie; es zwingt keines von beiden auf.

### Time Travel

Time Travel heißt, jede Version einer Zeile zu behalten, statt sie zu überschreiben, damit Sie fragen können, wie die Daten zu einem früheren Zeitpunkt waren. Engines unterscheiden sich stark darin, wie effizient sie das können, deshalb macht Provisa es zum Teil der **Definition** der Materialized View, gleich welche Speicher-Engine darunter liegt. Einmal deklariert, funktioniert es auf jedem Speicher, der eine Materialized View halten kann.

Übertragbar bleibt es, weil es **nur anhängend** ist. Eine einmal geschriebene Version wird nie geändert oder gelöscht. Der übliche bitemporale Trick, eine Zeile durch Zurückschreiben eines „gültig bis“-Datums zu schließen, braucht ein UPDATE, das viele Engines über einen verteilten Speicher nicht günstig oder gar nicht können. Also **hängt** jede Aktualisierung stattdessen an, und welche Version zu einem Zeitpunkt galt, wird beim Lesen aus dem Log ermittelt. Es gibt zwei Arten anzuhängen:

- **Snapshot** hängt den ganzen frischen Datensatz an, gestempelt mit der Systemzeit der Aktualisierung. Es gibt kein Diffing, und es ist auf jeder Engine korrekt, aber der Speicher wächst um eine volle Kopie pro Aktualisierung.
- **Delta** hängt nur an, was sich geändert hat, plus Grabsteine für entfernte Schlüssel. Die Engine ermittelt das Delta selbst, mit Anti-Joins in einem `INSERT … SELECT`. Provisa führt es nie Zeile für Zeile zusammen. Es ist kleiner und braucht einen Entitätsschlüssel.

Die Systemzeit, also wann Provisa eine Version aufgezeichnet hat, verwaltet Provisa auf diese Weise. Die gültige Zeit, wann ein Sachverhalt im Geschäft zutrifft, kommt aus dem eigenen SELECT der View und bleibt erhalten. Engines, die mehr können, etwa native Iceberg-Snapshots oder ein MERGE, das weniger Zeilen berührt, lassen sich hinter derselben Deklaration nutzen; der rein anhängende Weg ist die Untergrenze, die überall korrekt ist.

Das Lesen braucht keine besondere Syntax. Eine einfache Abfrage auf eine bitemporale MV liefert den **aktuellen** Zustand, aus dem Log wiederhergestellt. Um in der Zeit zurückzugehen, senden Sie einen Header `X-Provisa-As-Of: <timestamp>`, und die ganze Abfrage wird so beantwortet, wie die Landschaft damals aussah, auf jedem Speicher gleich. Fügen Sie `X-Provisa-As-Recorded` hinzu, um die Daten so zu lesen, wie Provisa sie zu einem Zeitpunkt aufgezeichnet hatte, damit eine später erfasste Korrektur eine Wiedergabe der Vergangenheit nicht ändert. Schalten Sie es für jede Materialized View in der Admin-Oberfläche ein (das Steuerelement **Time Travel**: aus, Snapshot oder Delta, plus ein Entitätsschlüssel) oder über die Admin-API.

Erreichbarkeit und Aktualität zusammen definieren, was live ist, was kopiert wird und wie aktuell jede Kopie bleibt, unabhängig davon, was eine einzelne Engine erreicht. Das Modell ist übertragbar, also ist Ihre Datenlandschaft nicht an den Anbieter gebunden, dessen Reichweite heute zufällig die meisten Quellen abdeckt.

## Funktionen {: #features }

### Abfrageschnittstellen {: #query-interfaces }

Dies sind die Sprachen und strukturierten APIs, in denen Sie Abfragen schreiben. Jede hat ihre eigene Syntax und Semantik. Governance (RLS, Maskierung, Spaltensichtbarkeit, Beziehungsdurchsetzung) gilt für alle auf dieselbe Weise, welches Wire-Protokoll sie auch liefert.

- **GraphQL.** Schemas pro Rolle mit Sichtbarkeit auf Feldebene, Filterung, Cursor-Paginierung und Aggregatabfragen (`count`, `sum`, `avg`, `min`, `max`). Das Schema bietet nur registrierte Beziehungen an, also ist jede Abfrage durch Konstruktion strukturell gültig, und GraphQL ist der schnellste Weg zu einer korrekten einfachen Abfrage. Apollo APQ ist enthalten. Abfragen werden gehasht und auf dem Server registriert, spätere Aufrufe senden nur den Hash per HTTP GET, und Antworten werden ohne Client-Änderung CDN-cachebar. Nachschlagetabellen unter einer konfigurierbaren Zeilenschwelle erscheinen als Enum-Typen.
- **SQL.** Vollständiges SQL über alle Quellen, uneingeschränkt und ausdrucksstärker als GraphQL. Schreiben Sie Standard-SQL, korrelierte Unterabfragen eingeschlossen, und es läuft unverändert über Quellen hinweg. Eine Abfrage auf nur einer Quelle geht direkt an den Treiber (unter 100 ms).
- **Cypher.** Die Graph-Abfragesprache läuft über demselben Modell. Sie können Beziehungen als Graph-Kanten traversieren, Quellen vereinigen und Pfaden variabler Länge folgen. Die Governance gilt wie bei GraphQL und SQL.
- **gRPC-Model-API.** Ein aus dem registrierten Schema erzeugtes `.proto` mit typisierten Query- und Insert-RPCs für jede Tabelle an der Wurzel des Schemas einer Rolle und gestreamten Antworten. Wie GraphQL ist es schemagetrieben, mit dem Registrierungsmodell als Vertrag und Protobuf als Wire-Kodierung. Es ist eine vollständige Abfrageschnittstelle pro Tabelle, während Arrow Flight ein spaltenorientierter Streaming-Transport ist.
- **JSON:API.** Eine strukturierte Abfrage-API unter `/data/jsonapi/{table}`, per Design nur über HTTP. Sie unterstützt JSON:API 1.1 mit Sparse Fieldsets (`fields[table]=col1,col2`), Filterausdrücken (`filter[field][op]=value`), zusammengesetzten Dokumenten (`include=relation`) und Sortierung. Sie fragt eine Tabelle nach der anderen mit einer standardisierten Filtersyntax ab, also nutzen Sie SQL oder GraphQL, wenn Sie eine Allzweck-Abfragesprache brauchen.
- **Query Language Explorer.** Schreiben Sie eine GraphQL-Abfrage und sehen Sie live **Semantic-SQL**- und **Cypher**-Übersetzungen in Seitenpanels; kopieren Sie eine davon oder springen Sie direkt in den SQL- oder Graph-Editor. Ein praktischer Workflow ist, Abfragefragmente in GraphQL zu skizzieren und dann das resultierende SQL in komplexe Views oder Reports einzufügen.

Der Explorer zeigt eine GraphQL-Abfrage neben ihren live SQL- und Cypher-Übersetzungen:

![Query Language Explorer](docs/images/query-explorer.png)

Das Modell erscheint auch als lebender Graph, mit Domänen- und Knotenlabels, Beziehungstypen und Traversierungen variabler Länge:

![Graph Visualization](docs/images/graph-view.png)

### Werkzeuge zur Abfragekomposition {: #query-composition-tools }

Diese Werkzeuge helfen Ihnen, Abfragen in den obigen Sprachen zu schreiben. Selbst sind sie keine Abfragesprachen.

- **Natural-Language-Abfrage.** Eine NL→SQL/Cypher/GraphQL-Pipeline, die auf Claude läuft. Beschreiben Sie in einfacher Sprache, was Sie wollen, und die Pipeline schreibt eine Abfrage in der gewählten Sprache, mit einer interaktiven Validierungsschleife, bevor etwas ausgeführt wird.

![Natural Language Query](docs/images/natural-language.png)

### Wire-Protokolle {: #wire-protocols }

Das sind die Verbindungsprotokolle. SQL, GraphQL und Cypher laufen über sie, und das gewählte Protokoll ändert weder die Abfrageschnittstelle noch das Verhalten der Governance.

- **pgwire.** Jeder PostgreSQL-Client (psql, DBeaver, DataGrip, asyncpg, SQLAlchemy, pandas `read_sql`) verbindet sich auf Port 5439, als wäre es ein Postgres-Server. Er akzeptiert nur SQL, und die volle Governance-Pipeline gilt. Provisa beantwortet `pg_catalog` und `information_schema` aus einem In-Memory-Katalog, sodass Schema-Browser ohne Katalog-Roundtrip funktionieren. TLS ist optional.
- **Bolt (Neo4j).** Jeder Neo4j-Client (Neo4j Browser, Bloom, offizielle Treiber) verbindet sich über das Bolt-Protokoll und führt Cypher über das registrierte Schema aus. Jede Rolle, die der Nutzer hält, erscheint als `provisa_<role>`-Datenbank. Die Governance ist dieselbe wie bei jedem anderen Transport, und TLS ist optional.
- **Arrow Flight.** Durchsatzstarkes Columnar-Streaming über gRPC, mit GraphQL oder SQL als Abfrageeingabe. Ergebnismengen sind unbegrenzt, auf dem Server wird nichts materialisiert, und Sie brauchen keine separate Infrastruktur.
- **JDBC.** Bindet BI-Tools wie Tableau, Power BI und DBeaver an.
- **WebSocket / SSE.** Subscriptions liefern Near-Real-Time-Änderungsereignisse, gestützt auf PG nativ, MongoDB nativ, CDC oder Polling. Sie werden auch über Kafka bereitgestellt.

### Datenquellen {: #data-sources }

- **Jede SQL-Datenbank, jede API, jeder Dateispeicher.** Die generischen Konnektoren (Code-Resolver, GraphQL, OpenAPI und JDBC) reichen weit über die benannten hinaus, ebenso die gehosteten PostgreSQL-Dienste und die Dateiformate des File Crawlers. PostgreSQL, MySQL, MongoDB, Cassandra, Elasticsearch, Neo4j, SPARQL-Triplestores, Kafka, Google Sheets, Kaggle, Salesforce, ServiceNow, Stripe und die übrigen liegen hinter einer einzigen API. Graph- und RDF-Quellen stehen gleichberechtigt neben relationalen.
- **Smartes Routing.** Eine Abfrage auf nur einer Quelle geht direkt an den Treiber (unter 100 ms). Eine Abfrage über mehrere Quellen läuft über die Engine, auf Ihrem eigenen Cluster oder auf den eingebetteten Workern.
- **API-Quellen.** Registrieren Sie REST-, GraphQL-, gRPC-, WebSocket- oder RSS-Endpunkte als abfragbare Tabellen, SPARQL-Helfer inklusive. Quellenübergreifende Joins zwischen API-Quellen und relationalen Quellen brauchen keine zusätzliche Einrichtung.
- **Remote-Schema-Introspektion.** Zeigen Sie auf einen beliebigen GraphQL-, OpenAPI- oder gRPC-Endpunkt, und seine dokumentierten Operationen werden als abfragbare Tabellen, Graph-Knoten und -Kanten bereitgestellt, mit voller Governance obendrauf.
- **Dateiquellen.** CSV-, Parquet- und SQLite-Dateien werden zu abfragbaren Tabellen, aus lokalen Pfaden oder Remote-Objektspeicher (`s3://`, `ftp://`, `sftp://`).
- **Kaggle-Datasets.** Durchsuchen Sie den öffentlichen Katalog von Kaggle per tokenauthentifizierter Live-Suche und registrieren Sie ein Dataset ohne manuellen Download. Es wird als eine einzelne Dateiquelle registriert, deren Tabellen automatisch erkannt werden. Unterstützt werden nur CSV- und Parquet-Bundles.
- **Kafka-Integration.** Topics lesen sich als schreibgeschützte Tabellen, und Abfrageergebnisse können an Kafka-Sinks gehen.
- **Geplante Trigger.** Cron- und Interval-Trigger (APScheduler) lösen Webhooks, Mutationen oder Kafka-Sink-Publishes aus.
- **Routing-Hinweise für Abfragen.** SQL-Kommentare überschreiben automatische Routing-Entscheidungen.

![Data Sources](docs/images/data-sources.png)

Sie registrieren Quellen, Dateien und Remote-Endpunkte als regulierte Tabellen aus der UI:

![Table Registration](docs/images/table-registration.png)

### Sicherheit & Governance {: #security-governance }

- **Sicherheit auf Zeilenebene.** Provisa injiziert pro Tabelle und pro Rolle eine WHERE-Klausel.
- **Spaltenmaskierung.** Jede Spalte kann per Regex, Konstante oder Trunkierung maskiert werden, mit Bypass pro Rolle.
- **Spalten-Presets.** Der Server injiziert bei Insert und Update statische oder sitzungsvariablenbasierte Werte. Sie erscheinen nicht in Mutation-Input-Typen.
- **Schreibberechtigungen.** `writable_by` steuert den Mutationszugriff pro Spalte.
- **Vererbte Rollen.** Rollen erben RLS, Sichtbarkeit und Maskierung rekursiv von einer übergeordneten Rolle.
- **Getrackte Funktionen & Webhooks.** DB-Funktionen und ausgehende Webhooks werden als GraphQL-Mutationen mit typisierten Rückgabeformen bereitgestellt.
- **ABAC-Genehmigungs-Hook.** Ein Hook autorisiert Anfragen vor der Ausführung. Er läuft über Webhook-, gRPC- oder unix_socket-Transport, mit Umfang pro Tabelle, pro Quelle oder global und einer konfigurierbaren Fallback-Richtlinie.
- **Steckbare Authentifizierung.** Firebase, Keycloak, OAuth 2.0 oder einfache Authentifizierung für Tests.

![Security Roles](docs/images/security-roles.png)

### Delivery & Performance

- **Materialisierte Sichten als aufgezeichnete Transforms.** Eine MV zeichnet ihre Join-Form oder ihr SQL auf, die Eingangssignale pro Quelle, aus denen sie gebaut wurde (Iceberg-Snapshot, RDB-Watermark), und eine Determinismusprüfung bei der Registrierung. Weil die Transformation aufgezeichnet ist, kann Provisa eine Abfrage oder einen Teil davon auf eine frische MV umschreiben, ohne dass Sie die Abfrage ändern. Der Abgleich arbeitet auf Join-Mustern und akzeptiert Teiltreffer, also greift auch eine MV, die nur einen Teil der Joins abdeckt, und die übrigen Joins bleiben erhalten.
- **Hot-Table-Inlining.** Kleine, häufig gejointe Lookup-Tabellen werden als VALUES-CTEs in den Abfrageplan eingebettet, was quellübergreifende Roundtrips für Dimensionsdaten entfernt.
- **Query-Caching.** Ein Redis-Ergebniscache ist nach Rolle und RLS partitioniert, und ein APQ-Hash-Cache ist inklusive.
- **Observability als Daten.** Verteilte Traces, Metriken und Logs werden über OpenTelemetry gesammelt, in Iceberg auf S3 verdichtet und als abfragbare Tabellen (`traces`, `metrics`, `logs`, `queries`) im Schema registriert. Fragen Sie sie mit SQL, GraphQL oder Cypher neben Ihren Geschäftsdaten ab. Verknüpfen Sie etwa eine Tabelle `customers` mit `queries`, um zu sehen, wer was ausgeführt hat und wie lange es dauerte.

### Administration & Integration

- **Admin-API.** GraphQL unter `/admin/graphql` deckt Konfigurations-Upload und -Download, Beziehungsbearbeitung und Abfragegenehmigung ab.
- **Reports-Viewer.** `/admin/reports` listet die eingebauten Ops-Domain-Management-Views und jeden registrierten benutzerdefinierten Report auf. Er erfordert die Capability `observability`.
- **Table Preview.** Jede registrierte Tabelle hat einen serverseitig paginierten regulierten Datenviewer mit pushed-down Filtern, mehrstufigem Group-by und CSV-Export.
- **GraphQL Voyager.** Eine interaktive, rollenspezifische Ansicht des Schemas als Entity-Relationship-Diagramm.
- **LLM-Beziehungserkennung.** Claude schlägt Fremdschlüsselkandidaten vor.
- **Python-Client.** `pip install provisa-client` liefert GraphQL- und SQL-Ergebnisse als DataFrames, Arrow-Flight-Ergebnisse als pyarrow Tables, einen SQLAlchemy-Dialekt und ADBC-Unterstützung.
- **Datenaufnahme.** HTTP-Endpunkte nehmen eingespeiste JSON-Ereignisdaten an.
- **Hasura v2 / DDN Import.** Wandeln Sie Hasura-v2-Metadaten oder DDN-Supergraph-YAML in Provisa-Konfiguration um.
- **Apollo Federation.** Stellen Sie Provisa als Apollo-Federation-v2-Subgraph bereit.

GraphQL Voyager zeichnet das Schema einer Rolle als Entity-Relationship-Diagramm:

![Schema Voyager](docs/images/schema-voyager.png)

Beziehungen werden als die einzigen legalen JOIN-Pfade registriert, genehmigt und durchgesetzt:

![Relationships](docs/images/relationships.png)

## Sicherheitsmodell {: #security-model }

Provisa wendet ein geschichtetes Sicherheitsmodell auf jede Abfragesprache (GraphQL, SQL, Cypher) und jeden Transport (REST, gRPC, Arrow Flight, JDBC, pgwire, Bolt, WebSocket) an, und kein Abfrageweg führt daran vorbei. Niemand muss an etwas denken. Fügen Sie eine Quelle, eine Spalte oder eine Beziehung hinzu, und jede Schicht gilt sofort dafür, ohne dass etwas zusätzlich zu registrieren wäre.

Die Schichten greifen der Reihe nach, und eine Anfrage muss jede bestehen, bevor die nächste geprüft wird.

### Schicht 0 — Introspektionsfilterung {: #layer-0-introspection-filtering }

Schema und Katalog, die eine Rolle sieht, enthalten nur die Tabellen ihrer `domain_access`-Liste und die Spalten, die ihre `visible_to`-Regeln bestehen. Alles außerhalb des Zugriffs der Rolle lässt sich weder abfragen noch automatisch vervollständigen, und nicht einmal seine Existenz lässt sich erschließen. Das gilt für das GraphQL-Schema, den SQL-Katalog und den Schema-Browser des Abfrage-Editors.

### Schicht 1 — Öffentlicher Zugriff {: #layer-1-public-access }

Tabellen in Domänen ohne `domain_access`-Einschränkung sind für jede authentifizierte Identität sichtbar, ohne weitere Konfiguration.

### Schicht 2 — Domänenzugriff {: #layer-2-domain-access }

Jede Rolle trägt eine `domain_access`-Liste von Domänen-IDs, und eine Abfrage, die eine Tabelle außerhalb dieser Domänen berührt, wird vor der Ausführung abgelehnt. Das ist die grobe Eigentumsgrenze. Eine HR-Rolle erreicht keine Finanztabellen, wie auch immer das SQL geschrieben ist.

### Schicht 3 — Sicherheit auf Zeilenebene {: #layer-3-row-level-security }

Ist der Domänenzugriff bestätigt, werden tabellen- und rollenbezogene `WHERE`-Prädikate zur Ausführungszeit in jedes `SELECT` eingefügt und gegen die Rohdaten ausgewertet. Eine regionale Managerin, die eine gemeinsame Auftragstabelle abfragt, sieht nur die Zeilen ihrer Region, auch bei `SELECT *`.

### Schicht 4 — Spaltensichtbarkeit und Maskierung {: #layer-4-column-visibility-and-masking }

Spalten, deren `visible_to`-Liste die anfragende Rolle nicht enthält, werden aus der Ausgabe entfernt. Spalten mit einer Maskierungsregel bekommen ihre Werte durch Regex-Schwärzung, eine Konstante oder Kürzung ersetzt, bevor die Ergebnisse den Server verlassen. Die Maskierung gilt in jeder Abfragesprache und jedem Ausgabeformat.

### Schicht 5 — Prädikat-Guard {: #layer-5-predicate-guard }

Maskierte Spalten werden in `WHERE`- und `HAVING`-Klauseln abgelehnt. Sonst könnte ein Aufrufer den echten Wert per Binärsuche in einem Filter herausfinden, obwohl die Ausgabe maskiert ist. Die Ablehnung geschieht beim Parsen der Abfrage, bevor etwas läuft.

### Beziehungs-Governance {: #relationship-governance }

In SQL muss eine JOIN-Bedingung zu einer registrierten, genehmigten Beziehung zwischen den Tabellen passen, und ein nicht genehmigter Join wird abgelehnt. Jede Beziehung trägt einen lesbaren Grund und eine Beschreibung, die Menschen und KI sagen, warum es diesen Pfad gibt. Das ist Governance-Policy. Es ist keine harte Sicherheitsgrenze. Die Schichten 2 bis 5 halten, wie auch immer der Join aussieht, sodass eine absichtliche Umgehung nichts preisgibt, was die Rolle nicht auch mit zwei getrennten Abfragen erreichen könnte, und jeder Versuch wird für das Audit protokolliert.

Kein ungültiger Join läuft je auf Ihren Daten. Rollen sind standardmäßig gesteuert; wer davon abweichen will, vergibt bewusst das Recht `ignore_relationships` an eine Rolle, der er vertraut. Das OAuth-Token eines KI-Clients wird auf eine Rolle abgebildet, also bekommt der Client dieselben Schichten wie ein Mensch. Datenkataloge mit einer Kontextschicht sagen der KI, was sie tun sollte; Provisa setzt durch, was sie tun kann.

---

Eine Rolle mit Domänenzugriff, RLS und maskierten Spalten hat alle Schichten zugleich aktiv, denn jede Schicht wird für sich konfiguriert und gilt für jede Abfrage, die ein gesteuertes Objekt berührt.

## Schnellstart {: #quick-start }

### pip (jedes Betriebssystem) {: #pip-any-os }

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Provisa läuft auf Python 3.12. Extras fügen Fähigkeiten hinzu: `provisa[vector]` bringt die Bibliothek, auf der lokale Embedding-Modelle laufen (Katalogsuche, die Referenzbibliothek), und `provisa[demo]` den Prüfer, den der Datenqualitäts-Scan der Demo ausführt. Fügen Sie unter Linux einer Installation mit `vector` `--extra-index-url https://download.pytorch.org/whl/cpu` hinzu, um das reine CPU-Torch zu erhalten. `provisa run --demo` startet die API auf Port 8000 und die UI auf Port 3000, stellt die mitgelieferte Pet-Store-Demo bereit und öffnet Ihren Browser. Führen Sie eine erste Abfrage dagegen aus:

```bash
curl -X POST http://localhost:8000/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT * FROM pet_store.inquiries LIMIT 5"}'
```

### macOS

1. [Provisa-macOS.dmg](https://provisa.dev/dl/macos) herunterladen (immer die neueste Version)
2. **Provisa.app** in `/Applications` ziehen und zum Starten doppelklicken
3. Der erste Start schließt eine einmalige Einrichtung ab (~2 Min., keine Internetverbindung erforderlich)
4. Terminal öffnen:

```bash
provisa start   # start all services
provisa open    # open the UI in your browser
```

### Linux

1. [Provisa-linux-x86_64.AppImage](https://provisa.dev/dl/linux) herunterladen (immer die neueste Version)
2. Ausführbar machen und starten. Der erste Start schließt eine einmalige Einrichtung ab (keine Internetverbindung erforderlich):

```bash
chmod +x Provisa-*-linux-x86_64.AppImage
./Provisa-*-linux-x86_64.AppImage
provisa start && provisa open
```

### Windows

1. [Provisa-windows-x64.exe](https://provisa.dev/dl/windows) herunterladen (immer die neueste Version)
2. Den Installer ausführen. Er braucht keine Administratorrechte.
3. **Provisa First Launch** aus dem Startmenü öffnen. Es schließt eine einmalige Einrichtung ab (~5 Min., keine Internetverbindung erforderlich).
4. Ein neues Terminal öffnen:

```bash
provisa start
```

### Erste Abfrage {: #first-query }

In der lokalen Entwicklung (`PROVISA_MODE=test`) sind keine Anmeldedaten nötig. In der Produktion authentifizieren Sie sich mit einem Bearer-Token, und Provisa liest die Rolle daraus.

```bash
# Local dev — no auth required, role defaults to admin
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'

# Ad-hoc SQL works the same way
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT id, amount, region FROM orders"}'

# Production — authenticate with a Bearer token; role is derived from the token
curl -X POST https://provisa.example.com/data/graphql \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'
```

### JDBC (Tableau, DBeaver, Power BI)

[provisa-jdbc.jar](https://provisa.dev/dl/jdbc) herunterladen (immer die neueste Version) und dem Treiberpfad Ihres BI-Tools hinzufügen.

```text
# Provisa installed on this machine
jdbc:provisa://localhost:8000?flight_port=8815
# a server with an https address
jdbc:provisa:https://provisa.example.com
```

Die URL nennt den Port der API, an dem sich der Treiber anmeldet. `flight_port` ist der Arrow-Flight-Port, von dem die Ergebnisse gestreamt werden. Bei einer https-Adresse nutzen beide Verbindungen TLS.

Authentifizieren Sie sich mit Ihrem Provisa-Benutzernamen und Passwort, und der Server weist Ihnen Ihre Rolle zu.

Siehe [docs/integrations.md](docs/integrations.md) für Tableau- und Power-BI-Einrichtungsschritte.

### PostgreSQL Wire Protocol (pgwire)

Provisa spricht das PostgreSQL-Wire-Protokoll auf Port 5439. Jeder Client, der sich mit Postgres verbinden kann, verbindet sich mit Provisa, ohne Treiber oder Adapter und ohne Änderung an Ihren vorhandenen Werkzeugen.

**Der PostgreSQL-Benutzername wählt die Provisa-Rolle.** Mit `provider: none` (Trust-Modus) wird das Passwort ignoriert, und jeder konfigurierte Rollenname wird als Benutzername akzeptiert. Verbinden Sie sich als `analyst`, `admin` oder jede andere Rolle, um die regulierte Sicht dieser Rolle auf die Daten zu sehen. Mit `provider: simple` wird das Passwort bcrypt-validiert. Andere Provider (`firebase`, `keycloak`, `oauth`) werden über pgwire nicht unterstützt.

```bash
# psql — connect as analyst role
psql -h localhost -p 5439 -U analyst

# psql — connect as admin role
psql -h localhost -p 5439 -U admin

# asyncpg (Python) — role = username, password ignored in trust mode
conn = await asyncpg.connect(host="localhost", port=5439, user="analyst", password="x")
rows = await conn.fetch("SELECT id, amount FROM orders WHERE region = 'west'")

# SQLAlchemy
engine = create_engine("postgresql+psycopg2://analyst:x@localhost:5439/provisa")

# pandas
df = pd.read_sql("SELECT * FROM orders", engine)
```

Jede Abfrage durchläuft die vollständige Governance-Pipeline, also gelten Domänenzugriff, RLS, Maskierung und Prädikatschutz genau wie bei GraphQL und REST. Schema-Browser (DBeaver, DataGrip, pgAdmin) funktionieren ohne Einrichtung. Provisa beantwortet ihre Abfragen auf `pg_catalog` und `information_schema` aus einem In-Memory-Katalog, der auf den Domänenzugriff der Rolle beschränkt ist, sodass Benutzer nur die Tabellen und Spalten sehen, die sie abfragen dürfen.

Hier durchsucht DataGrip das gesteuerte Schema und sein Fremdschlüsseldiagramm über pgwire, ohne Treiber oder Adapter:

![Provisa in DataGrip over pgwire](docs/images/pgwire-datagrip.png)

TLS wird durch Setzen von `PROVISA_PGWIRE_CERT` und `PROVISA_PGWIRE_KEY` aktiviert. Der Port ist über `PROVISA_PGWIRE_PORT` konfigurierbar (Standard `5439`).

### Bolt (Neo4j Wire Protocol)

Provisa spricht auch das Neo4j-Protokoll **Bolt**, also verbinden sich graphnative Werkzeuge direkt und führen Cypher über das registrierte Schema aus. Nichts wird exportiert, und Sie brauchen keine separate Graphdatenbank. Richten Sie **Neo4j Browser** oder **Bloom** auf Provisa und traversieren Sie Beziehungen über Quellen hinweg unter derselben Governance (Domänenzugriff, RLS, Maskierung).

Hier führt Neo4j Browser Cypher gegen Provisa aus. Knotenlabels, Beziehungstypen und Property-Keys stammen alle aus dem registrierten Schema:

![Provisa in Neo4j Browser over Bolt](docs/images/bolt-neo4j-browser.png)

Aktivieren Sie es, indem Sie `PROVISA_BOLT_PORT` setzen (der Standard von Neo4j ist `7687`), und schalten Sie TLS mit `PROVISA_BOLT_CERT` und `PROVISA_BOLT_KEY` ein. Jede Provisa-Rolle des authentifizierten Benutzers erscheint als auswählbare Datenbank `provisa_<role>` (der Selektor `provisa_admin` oben). Die Auswahl einer davon beschränkt die Sitzung auf die Domänenrechte dieser Rolle, und der Benutzer kann nie über seine Rollen hinausgehen.

### Python-Client

```bash
pip install provisa-client                       # core
pip install "provisa-client[pandas]"             # + DataFrame support
pip install "provisa-client[sqlalchemy]"         # + SQLAlchemy dialect
pip install "provisa-client[adbc]"               # + ADBC over Arrow Flight
```

```python
from provisa_client import ProvisaClient, connect

# GraphQL → DataFrame
client = ProvisaClient("http://localhost:8000", username="alice", password="secret")
df = client.query_df("{ orders { id amount region } }")

# SQL → DataFrame
df = client.query_df("SELECT id, amount, region FROM orders WHERE region = 'west'")

# Arrow Flight → pyarrow Table (high-throughput columnar)
table = client.flight("{ orders { id amount region } }")

# DB-API 2.0 (PEP 249) — GraphQL or SQL, detected automatically
with connect("http://localhost:8000", username="alice", password="secret") as conn:
    cur = conn.cursor()

    # GraphQL
    cur.execute("{ orders { id amount region } }")
    rows = cur.fetchall()

    # SQL (routed through governance engine — RLS and masking applied)
    cur.execute("SELECT id, amount FROM orders WHERE region = %s", ("west",))
    rows = cur.fetchall()

# SQLAlchemy dialect — provisa+http:// or provisa+https://
from sqlalchemy import create_engine, text
import pandas as pd

engine = create_engine("provisa+http://alice:secret@localhost:8000")

# pandas read_sql — GraphQL or SQL
df = pd.read_sql("{ orders { id amount region } }", engine)
df = pd.read_sql("SELECT id, amount, region FROM orders WHERE region = 'west'", engine)

# raw execute
with engine.connect() as conn:
    rows = conn.execute(text("SELECT id, amount FROM orders")).fetchall()

# role URL parameter
engine = create_engine(
    "provisa+http://alice:secret@localhost:8000?role=analyst"
)

# ADBC — Arrow-native streaming via Flight
from provisa_client.adbc import adbc_connect
with adbc_connect("http://localhost:8000", user="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        table = cur.fetch_arrow_table()
```

Siehe [docs/python-client.md](docs/python-client.md) für die vollständige Referenz.

## Dokumentation {: #documentation }

| Thema | Doc |
| --- | --- |
| Entwickler-Schnellstart (aus dem Quellcode ausführen) | [docs/quickstart.md](docs/quickstart.md) |
| Vollständige YAML-Konfigurationsreferenz | [docs/configuration.md](docs/configuration.md) |
| Endpunktreferenz (GraphQL, REST, Flight, gRPC) | [docs/api-reference.md](docs/api-reference.md) |
| Systemdesign und Komponentenübersicht | [docs/architecture.md](docs/architecture.md) |
| Sicherheitsmodell (RLS, Maskierung, Auth) | [docs/security.md](docs/security.md) |
| Secret-Speicherung und `${secret:NAME}`-Referenzen | [docs/secrets.md](docs/secrets.md) |
| Business-Glossar und Begriffskuratierung | [docs/ontology.md](docs/ontology.md) |
| Umgebungen (dev / staging / prod) | [docs/environments.md](docs/environments.md) |
| Testumgebungen aufbauen (Profiling, Fakes, synthetische Daten) | [docs/test-data.md](docs/test-data.md) |
| Referenz der Fake-Methoden | [docs/fake-methods.md](docs/fake-methods.md) |
| Demos auf einem Laptop ausführen und bauen (Sales Engineers) | [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) |
| Unterstützte Quelltypen | [docs/sources.md](docs/sources.md) |
| SSE-Subscriptions | [docs/subscriptions.md](docs/subscriptions.md) |
| JDBC, BI-Tools, Arrow-Flight-Clients, Apollo Federation | [docs/integrations.md](docs/integrations.md) |
| Python-Client (`provisa-client`) | [docs/python-client.md](docs/python-client.md) |
| Admin-API | [docs/admin.md](docs/admin.md) |
| Deployment (Docker Compose, Kubernetes, macOS) | [docs/deployment.md](docs/deployment.md) |
| Hasura v2 / DDN Import | [docs/import.md](docs/import.md) |
| Wie eine Änderung zu einem Release wird | [docs/release-process.md](docs/release-process.md) |
| Release-Workflow (Alpha/Beta/Stable-Tags) | [docs/releasing.md](docs/releasing.md) |

## Sizing

Provisa enthält eingebettete Query-Worker für Abfragen über mehrere Quellen. Beim ersten Start wählen Sie ein RAM-Budget; Provisa leitet die Anzahl der Worker automatisch ab.

| Host-RAM | Worker | Typische Arbeitslast |
| --- | --- | --- |
| < 24 GB | 0 | Entwicklung, Einzelquellen-Abfragen, kleine Teams |
| 24–47 GB | 1 | Kleines Team, moderate quellübergreifende Abfragen |
| 48–95 GB | 2 | Abteilungsweites Deployment, gemischte BI- + Notebook-Nutzung |
| 96 GB+ | 4 | Große Abteilung, starke gleichzeitige quellenübergreifende Workloads |

Die Worker-Anzahl kann jederzeit durch Bearbeiten von `~/.provisa/config.yaml` (`federation_workers: N`) und Ausführen von `provisa restart` geändert werden. Auf `0` setzen für reinen Koordinationsbetrieb (Single-Node).

### Über eine einzelne Box hinaus skalieren {: #scaling-beyond-a-single-box }

**Horizontale Skalierung.** Betreiben Sie mehrere Provisa-Instanzen hinter einem Load Balancer. Jede Instanz ist ein vollständiges System. Alle Instanzen müssen auf dieselbe Konfigurationsdatenbank zeigen (setzen Sie `CONFIG_DB_HOST` auf den sekundären Rechnern) und können sich eine Redis-Instanz (`REDIS_URL`) für einen gemeinsamen Cache teilen. Die meisten Abfragen verteilen sich ohne Änderung. Ein sehr großer quellenübergreifender Join kann eine Instanz übersteigen, und dann brauchen Sie einen größeren Rechner oder einen externen Engine-Cluster.

**Gemeinsam genutztes Redis.** Setzen Sie `REDIS_URL` auf jeder Instanz, um auf ein externes Redis zu zeigen. Cache-Einträge einer Instanz sind dann für alle verfügbar, was die Trefferquote clusterweit verbessert.

**Eigenen Engine-Cluster mitbringen.** Richten Sie Provisa auf einen bestehenden externen Engine-Cluster statt auf die eingebetteten Worker. Wir empfehlen dies für großskalige oder Cloud-Deployments, und [docs/deployment.md](docs/deployment.md) behandelt die Konfiguration.

## Mitwirken {: #contributing }

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/simpleishard-llc/provisa?quickstart=1)

Öffnen Sie das Repository im Dev-Container, und Sie können die Tests ohne weitere Einrichtung ausführen. Installieren Sie in VS Code die Erweiterung Dev Containers und führen Sie **Dev Containers: Reopen in Container** aus. Wählen Sie in GitHub **Code → Codespaces → Create codespace**. Der Container bringt die festgelegten Toolchains für Python, Rust, Go und Node sowie Docker für die Tests mit, die ihre eigenen Container starten. Es ist ein einziger Container: Die Unit-Tests führen PostgreSQL (mit pgvector) eingebettet aus dem pgserver-Wheel aus. Dieses Wheel hat keinen Linux-aarch64-Build ([docs/cli.md](docs/cli.md)), sodass in einem lokalen Container auf Apple Silicon die Tests, die PostgreSQL brauchen, es nicht starten können; Codespaces läuft auf x86_64 und hat es. Der erste Build synchronisiert die Python-Abhängigkeiten, kompiliert die Rust-Encoder und installiert die Pakete der UI.

Wenn er fertig ist, führt dieser Befehl die Unit-Suite aus:

```bash
pytest tests/unit -n auto
```

Für die UI-Unit-Tests führen Sie `npm run test:unit` in `provisa-ui` aus.

Um an Provisa zu arbeiten, klonen Sie `main`. Um es zu betreiben, installieren Sie ein Release. Ein Feature oder Fix beginnt bei `main` und landet auf `main`, und [docs/release-process.md](docs/release-process.md) erklärt, wie daraus Releases geschnitten werden. Die Kurzfassung finden Sie in [CONTRIBUTING.md](https://github.com/simpleishard-llc/provisa/blob/main/CONTRIBUTING.md).

## Lizenz {: #license }

Business Source License 1.1 (unverändert, gemäß den Licensor-Covenants von MariaDB). Jede
veröffentlichte Version konvertiert am 4. Jahrestag ihrer öffentlichen Veröffentlichung zur
Change License (GPL v2.0 oder später); aktueller und neuerer Code bleibt unter BSL.
Produktiver Einsatz oberhalb der Additional-Use-Grant-Schwellenwerte (weniger als 100
Mitarbeiter/Auftragnehmer und unter 1 Mio. USD Vorjahresumsatz) erfordert eine kommerzielle
Lizenz. Siehe [LICENSE](LICENSE).

Der Licensor stimmt der Nutzung dieses Werks für KI-/ML-Training nicht zu. Siehe
[NOTICE](NOTICE), [ai.txt](ai.txt) und [robots.txt](robots.txt). Für kommerzielle
oder KI-Trainingslizenzen: <support@provisa.dev>
