# Admin API

Die Admin API ist ein Strawberry-GraphQL-Endpunkt unter `POST /admin/graphql`. Sie erfordert eine Superuser- oder Admin-Rolle und ist vom Daten-GraphQL-Endpunkt getrennt.

## Authentifizierung {: #authentication }

Übergeben Sie Ihre Anmeldedaten im `Authorization`-Header über den Standard-Auth-Provider von Provisa:

```yaml
Authorization: Bearer <token>
```

Der Admin-Zugriff wird durch die einer Rolle zugewiesene Capability `admin` gesteuert.

### Personal Access Tokens

Ein Personal Access Token wird überall akzeptiert, wo ein Bearer-Token akzeptiert wird, auch an diesem Endpunkt. Sie stellen Ihre eigenen aus und widerrufen sie, denn ein Token ist die eigene Anmeldung seines Inhabers. Deshalb liegt es in Ihrem Profil in der Admin-Oberfläche, neben dem Verlassen einer Organisation und dem Löschen Ihres Kontos. Ein Administrator stellt nie ein Token im Namen eines anderen aus.

| Route | Wirkung |
| ------- | -------- |
| `POST /auth/tokens` | Stellt ein Token für den Aufrufer aus. Body: `name`, `scopes` (die Rollen, als die das Token handeln darf, mindestens eine), optional `expires_in_days` (1–366). Die Antwort ist die einzige Stelle, an der das Geheimnis jemals erscheint |
| `GET /auth/tokens` | Die aktiven Tokens des Aufrufers in dieser Organisation: Anzeigepräfix, Name, Lebenszyklus-Zeitstempel und der Hash, der ein Token für den Widerruf identifiziert. Niemals ein funktionierendes Credential |
| `DELETE /auth/tokens/{token_hash}` | Widerruft eines der Tokens des Aufrufers. 404, wenn es ihm nicht gehört oder bereits widerrufen wurde |

Die `scopes` eines Tokens sind Rollennamen. Jeder muss eine Rolle sein, die Sie beim Ausstellen halten; ein Scope, den Sie nicht halten, wird abgelehnt und als Sicherheitsereignis festgehalten, und ein Token ohne Scopes wird nicht ausgestellt. Das Token handelt auf jedem Protokoll nur als ein Scope, den Sie noch halten: Es erreicht nie eine andere Ihrer Rollen, und ein Scope, dessen Rolle Sie verlieren, funktioniert nicht mehr. Der Widerruf geschieht auch implizit. Wird die Organisationsmitgliedschaft eines Benutzers entfernt, werden seine Tokens für diese Organisation widerrufen. Zum Credential selbst siehe [Sicherheitsmodell](security.md#personal-access-tokens).

## Capabilities

### Konfigurationsverwaltung {: #config-management }

Die aktuell laufende Konfiguration herunterladen:

```http
GET /admin/config
```

Liefert die vollständige `config.yaml` als YAML-Datei. Eine neue Konfiguration hochladen:

```http
PUT /admin/config
```

Provisa validiert das YAML, lädt die Kataloge neu und regeneriert die Schemas. Die Änderung erreicht jeden Worker eines laufenden Servers [innerhalb des Weitergabeintervalls](environments.md#changing-the-model-of-a-running-server). In der Produktion [deployen Sie die Änderung und starten neu](environments.md#changing-a-production-model).

### Laufzeiteinstellungen {: #runtime-settings }

Laufzeit-Plattformeinstellungen lesen und schreiben, ohne die Konfigurationsdatei zu bearbeiten:

```http
GET  /admin/settings
PUT  /admin/settings
```

Die Einstellungsoberfläche umfasst die Umleitung großer Ergebnisse, Standard-Sampling und Zeilenlimit, Response-Cache-TTL, Namenskonvention, automatische FK-Erkennung für Relationships, Materialisierungsspeicher-DSN, Föderations-Engine-Speicher (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`) sowie die gesamte Tuning-Oberfläche der OpenTelemetry-Tracing-Pipeline. Remote-GraphQL-Traversierungslimits sowie Warm-Tier-/Read-Cache-Einstellungen werden ebenfalls exponiert.

Die Karte **Connector-Server** benennt für jeden Connector mit einem mitgelieferten Server (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica) einen Ordner mit einem für diesen Host erstellten Server-Bundle (`connectors.<connector>.bundle_dir`, Umgebungsvariable `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Ist er leer, wird der Server des Connectors aus dem gepinnten `simpleishard-llc/calcite`-Release abgerufen. Ist er gesetzt, wird der Ordner so verwendet, wie er ist: Sein Launcher muss unter `bin/pgwire-<connector>` liegen, und ein Ordner ohne ihn verhindert den Start des Servers dieses Connectors mit einem Fehler, der die Einstellung nennt; das Release wird nie an seiner Stelle abgerufen. Die Einstellung wird bei jedem Start eines Connector-Servers gelesen.

**Dezimalzahlen in JSON.** `responses.exact_decimals`, auf der Karte **Responses** unter Admin → Settings, legt fest, wie eine Dezimalzahl in einer JSON-Antwort geschrieben wird. Ausgeliefert wird es ausgeschaltet.

| `responses.exact_decimals` | `numeric(10,2)` mit 12.5 | Was ein Client tut |
| --- | --- | --- |
| aus | `12.50` | Liest es als Zahl. Ein Client, der Zahlen als Double liest, wie JavaScript, rundet sie jenseits von etwa 15 Stellen. |
| ein | `"12.50"` | Liest die exakten Ziffern und wandelt den String um, wo er eine Zahl braucht. |

Die Ziffern sind in beiden Fällen dieselben: die, die PostgreSQL schreibt, mit den Nullen der Skala der Spalte und ohne Exponent. `NaN` und die Unendlichkeiten sind in beiden Fällen Strings. Die Form gilt für GraphQL, `/data/sql`, Cypher über HTTP, REST, JSON:API und die Ereignisströme, auf oberster Ebene und in verschachtelten Objekten und Listen. Das GraphQL-Schema und die OpenAPI-Dokumente deklarieren eine Dezimalzahl als `Float` oder `number`, wenn die Einstellung aus ist, und als `String` oder `string`, wenn sie ein ist, daher müssen daraus generierte Clients nach einer Änderung neu generiert werden.

Diese behalten ihre eigene Form:

- OData und RDF schreiben die Form, die ihre Standards nennen.
- gRPC, Bolt, Arrow Flight und pgwire antworten nicht in JSON und bleiben unverändert.
- JSON, das Ihr eigenes SQL baut (`to_json`, `json_build_object`, `json_agg`), ist das von PostgreSQL.
- Ein MCP-Tool-Ergebnis schreibt eine Dezimalzahl als nächstliegenden Double, solange die Einstellung aus ist.
- Ein Knoten oder eine Beziehung, die eine Cypher-Abfrage als Ganzes zurückgibt (`RETURN n`), schreibt ihre Eigenschaften in beiden Fällen als Zahlen. `RETURN n.amount` folgt der Einstellung.

Eine Änderung gilt ab der nächsten Anfrage, und keine unter dem einen Wert gecachte Antwort wird unter dem anderen ausgegeben. Admin → Settings lässt Sie sie bestätigen. Wo sich niemand anmeldet (`auth.provider: none`), setzen Sie sie in der Konfigurationsdatei oder mit `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

Die Sicherheitsstufe `security.mode` (`standard` | `high`) wird beim Neustart angewendet:

```http
GET  /admin/security
PUT  /admin/security
```

KI-Modellzuweisungen, die Registry der Embedding- und Vektormodelle und das NL-Ratenlimit wirken ab der nächsten Anfrage, ohne Neustart:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Adresse des Hugging-Face-Hubs.** `embedding.hub_endpoint` benennt den Hugging-Face-Hub, von dem ein lokales Embedding-Modell heruntergeladen wird. Der Standard ist `https://huggingface.co`. Hinter einer Firewall setzen Sie ihn auf einen Mirror innerhalb Ihres Netzes. Er steht auf der Karte Netzwerk und TLS unter Admin → Einstellungen, und Sie können ihn auch mit der Umgebungsvariable `HF_ENDPOINT` oder unter `embedding.hub_endpoint` in der Konfigurationsdatei setzen:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

Ein unter Admin → Einstellungen gespeicherter Wert hat Vorrang vor `HF_ENDPOINT`, das Vorrang vor der Konfigurationsdatei hat. Die Einstellung wird bei jedem Modell-Download gelesen, sodass eine Änderung beim nächsten ohne Neustart gilt. Ein bereits heruntergeladenes und geladenes Modell wird nicht erneut abgerufen, solange der Server läuft.

**Ein Modell, dessen Bibliothek fehlt, verhindert den Start.** Jede Installation enthält sentence-transformers, die Bibliothek, auf der ein `huggingface`-Embedding-Modell läuft. Ohne sie verhindert eine Konfigurationsdatei, die in `vector_models` ein `huggingface`-Modell registriert, den Start, und der Fehler nennt das Modell:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Installieren Sie das Extra, das er nennt, und fügen Sie unter Linux `--extra-index-url https://download.pytorch.org/whl/cpu` hinzu, oder entfernen Sie das Modell aus `vector_models`. Die Prüfung läuft unabhängig davon, ob das Modell aktiviert ist.

Der Admin-Tab für Verschlüsselung leitet seine Anbieterliste live aus der Verschlüsselungs-Registry ab; nicht verfügbare Anbieter erscheinen, sind aber nicht auswählbar.

`GET`/`HEAD /health` und `GET /setup/status` verlangen nie eine Authentifizierung. Sie umgehen die Anforderung `Authorization: Bearer` auch dann, wenn ein Auth-Provider konfiguriert ist.

### Föderations-Engine {: #federation-engine }

Lesen oder ändern Sie, welche Engine das Deployment verwendet:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` liefert den Schlüssel der aktiven Engine und die Konfigurationsfelder, die sie braucht. `PUT` akzeptiert einen Body mit `engine` (dem Schlüssel) und beliebigen engine-spezifischen Feldern; die Auswahl wird in der Plattformkonfiguration gespeichert und bindet beim nächsten Neustart des Dienstes.

### Relationship-Editor

Relationships auflisten:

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

Eine Relationship erstellen. Eine bereits vorhandene ID wird abgelehnt; eine Relationship wird mit `updateRelationship` geändert, das dieselbe Eingabe nimmt:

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

Eine Junction-gestützte Beziehung deklarieren:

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

Eine Assoziationstabelle deklarieren Sie als Kante; Provisa entdeckt nie eine. `viaTable` nennt eine registrierte Tabelle. Ihre zwei Schlüsselspalten tragen die Kante, und jede weitere Spalte wird ein Attribut der Beziehung, filterbar wie jedes Feld. `viaTypeColumn` / `viaTypeValue` teilen eine Verknüpfungstabelle in mehrere Kantentypen. Zum Beispiel ergeben Zeilen von `pet_companions` mit `companion_type` `bonded pair`, `littermate` oder `shares enclosure` drei verschiedene Beziehungen über dasselbe Tabellenpaar.

`viaLabelSource` legt fest, woher der exponierte Name kommt, und Cypher erhält jede Form in Großbuchstaben mit Unterstrichen. `column` nutzt `viaTypeValue` (`BONDED_PAIR`), `table` den eigenen Namen der Verknüpfungstabelle (`PET_COMPANIONS`) und `fixed` den deklarierten `alias`. Eine so deklarierte Verknüpfungstabelle ist eine Kante. Provisa nimmt sie aus den Knotenlabels, sodass sie in der Graph-UI nie als Knoten-Pill erscheint.

Verknüpfen Sie zwei Tabellen mit einem Code-Resolver. Eine Code-`@query` entscheidet, welche Zeilen zusammenpassen (siehe [Code-Resolver](code-sources.md#code-resolvers)). Provisa hält eine materialisierte Sicht der Treffer, eine Junction-Beziehung darüber (die Kante in Cypher) und zwei einfache Beziehungen zu ihr hin und von ihr weg (die Ebenen in GraphQL), gespeichert, geändert und stillgelegt als eine Einheit:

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

`updateCodeResolver` nimmt dieselbe Eingabe und ändert die Menge. `retireCodeResolver(id: "store_regions")` legt die Sicht und ihre drei Beziehungen still. `codeResolvers` listet die Mengen im Einsatz. Jede Beziehung einer Menge trägt ihre ID in `codeResolver`, und `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` und `setTableDraft` lehnen ein Objekt einer Menge ab und nennen sie.

### Relationship-Erkennung {: #relationship-discovery }

Der Erkennungsdialog auf der Seite Beziehungen findet strukturelle Join-Kandidaten aus den Spaltennamen und Fremdschlüssel-Deklarationen Ihrer Tabellen und ordnet sie nach der Stärke der Evidenz. Führen Sie ihn über eine Domäne, eine Tabelle oder die ganze Datenlandschaft aus.

Ein Lauf arbeitet jedes Paar von Spalten ab, das er in den gewählten Domänen findet. Jedes Paar wird beantwortet und bewertet. Ausgelassen werden nur Paare, die bereits als Beziehung registriert sind, und solche, die ein früherer Lauf als nicht wieder zu empfehlen markiert hat. Keine andere Regel nimmt ein Paar aus den Ergebnissen.

Jede Zeile zeigt vier Zahlen. Key match ist die Überlappung der Schlüsselwerte: der Anteil der eindeutigen Werte einer Spalte, der in der anderen gefunden wird. Dieses Maß läuft als eine regulierte Abfrage pro Paar durch die Zugriffspipeline von Provisa. Die Zeilenregeln, Masken und Schwärzung Ihrer Rolle gelten. Nur die Prüfung, dass ein Join einer genehmigten Beziehung folgt, entfällt für diese Kandidatenabfragen, da das Kandidatenpaar noch keine Beziehung hat. Ein Paar, dessen Tabellen Ihre Rolle nicht lesen kann, bleibt unbewertet und nennt den Grund; es hält den Rest des Laufs nicht an.

Confidence ist die eigene Einstufung des Modells, leer dort, wo das Modell das Paar nicht benannt hat. Jev ist die Neubewertung durch Jev, leer dort, wo kein Jev-Schlüssel konfiguriert ist. Score ist das geometrische Mittel der Zahlen, die ein Paar hat, sodass ein deutliches Nein vom Modell oder von Jev einen starken Key match nach unten zieht. Allein der Score ordnet die Liste und entscheidet, welche Zeilen zum Annehmen vorangekreuzt sind. Zwei Arten von Zeilen sind nie vorangekreuzt: eine, die allein nach ihrem Key match bewertet wurde, und ein wahrscheinlicher Zufall, bei dem beide Spalten die ganzzahligen IDs ihrer eigenen Tabellen sind (`id` oder `<table>_id`), jeder gelesene Wert eindeutig ist und das Modell das Paar nicht benannt hat. Zwei Tabellen, deren IDs beide ab 1 hochzählen, überlappen auf diese Weise ohne jede Beziehung zwischen ihnen.

Das Ergebnis ist eine Standardliste. Standardmäßig zeigt sie Paare mit einem Score ab 10 %, und jede Spalte hat ihren eigenen Filter, von Score und Kardinalität bis zu den passenden Spaltennamen. Ändern Sie die Score-Schwelle oder einen anderen Filter, um die Ansicht zu verfeinern. Jede Zeile zeigt, was die Evidenz ergab; ein Steward nimmt einen Kandidaten an, um ihn als Beziehung zu registrieren, oder lehnt ihn ab, um ihn aus künftigen Läufen herauszuhalten.

**Eingrenzung.** Die Erkennung arbeitet innerhalb der Domänen, die im Domänenfilter gerade gewählt sind. Was sie prüft und was sie vorschlägt, ist auf diese Domänen beschränkt.

**API.** Starten Sie einen Lauf:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Einen Kandidaten annehmen:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Schema-Introspektion {: #schema-introspection }

Veröffentlichte Tabellen über alle Quellen hinweg durchsuchen:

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

### Spaltenabhängigkeitsprüfung {: #column-dependency-check }

Bevor Sie eine Tabellenänderung speichern, die den SQL-Alias einer Spalte umbenennt oder eine
Spalte löscht, fragen Sie ab, was noch darauf verweist:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Das Umbenennen eines Alias bricht jedes Artefakt, das gegen den exponierten Namen geschrieben ist: Views, MVs, Metrik-Ausdrücke, RLS-Prädikate und DQ-Verträge. Das Entfernen einer Spalte bricht diese ebenfalls, dazu die Artefakte, die den physischen `column_name` speichern, also Beziehungen, Glossar-Bindungen und Tag-Zuweisungen. `breaksOn` sagt, welche. Die Seite Tabellen führt diese Prüfung beim Speichern aus und zeigt das Ergebnis als Hinweisdialog. [Lineage](lineage.md) erklärt, was die Abfrage abdeckt und was nicht.

### View-Verwaltung {: #view-management }

Eine materialisierte View registrieren:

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

Eine manuelle Aktualisierung auslösen:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Registrierung von Graph-Quellen {: #graph-source-registration }

Registrieren Sie eine Neo4j- oder SPARQL-Quelle und ihre Tabellen mit der Admin-GraphQL-API, wie es die Formulare Sources und Register Table tun. Jede Tabelle trägt die Abfrage, die ihre Zeilen erzeugt.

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

`use_https` ist das HTTPS-Kontrollkästchen des Formulars. Fehlt es, gehen Anfragen und die Anmeldung, die sie tragen, über einfaches http. Eine in der Konfiguration deklarierte Quelle nimmt es unter `federation_hints` entgegen oder eine `https://`-Adresse als ihre `base_url`, aber nicht beides.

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

**SPARQL:** dieselben Aufrufe mit `type: "sparql"`, der Endpunkt-URL als `host` und einer `SELECT`-Abfrage als `queryTemplate` der Tabelle. Die Vorschau dazu ist `sparqlPreview(sourceId, query)`.

Ein `updateSource`, das Adresse oder Anmeldung ändert, zieht jede bereits an der Quelle registrierte Tabelle mit um. Keine wird neu registriert.

Nach der Registrierung erscheinen Tabellen im GraphQL-Schema und sind wie jede andere Quelle abfragbar.

### Hasura-/DDN-Import

Wandeln Sie ein bestehendes Hasura-v2- oder Hasura-DDN-Projekt über die Admin-UI (Admin → Migrationen) oder die API in Provisa-Konfiguration um, ohne dass etwas landet, bevor Sie es freigeben.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**Preview** konvertiert das hochgeladene Archiv und liefert das vorgeschlagene `config_yaml`, eine Liste von Warnungen und eine Zusammenfassung des Gefundenen (Anzahl von Quellen, Domänen, Tabellen, Spalten, Rollen, Relationships und RLS-Regeln). Nichts wird in die Mandantendatenbank geschrieben. Request-Body:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` ist `"auto"` (aus der Archivstruktur erkannt), `"hasura_v2"` oder `"ddn"`.

**Apply** lädt das geprüfte YAML, auf Wunsch bearbeitet, in die handelnde Org. Es nutzt denselben Hot-Reload-Weg wie `PUT /admin/config`. Request-Body: `{"config_yaml": "<yaml string>"}`.

Preview cachet das konvertierte YAML nie serverseitig; Apply nimmt das YAML, das Sie liefern, sodass genau das angewendet wird, was geprüft wurde.

### Apache-Ossie-Austausch {: #apache-ossie-interchange }

Provisa arbeitet mit Apache Ossie (incubating) als Import-/Export-Grenze zusammen.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**Export** (`GET /admin/ossie`) baut das Ossie-YAML-Dokument bei jeder Anfrage aus dem lebenden gesteuerten Modell. Nichts wird zwischengespeichert, also ist das Dokument nie veraltet. Die Antwort ist `text/yaml` mit dem Header `Content-Disposition: attachment`. Das Dokument ist ein Modell mit `version`, `name`, `datasets`, `relationships` und `metrics` an der Wurzel. Tabellen werden zu `dataset`-Objekten, Spalten zu `field`-Objekten, und Beziehungen werden auf Ossie-`relationship`-Objekte abgebildet. Ein Modell ohne Tabelle wird mit `422` abgelehnt.

**Import** (`POST /admin/ossie/import`) nimmt ein Ossie-Dokument in YAML oder JSON an und erkennt das Format selbst. Es parst das Dokument und gibt vorgeschlagene Registrierungen von Tabellen, Beziehungen und Metriken als JSON-Objekt zurück. Registriert wird nichts. Es liest nur die flache Dokumentform, und ein Dokument, das sein Modell in `semantic_model` einhüllt, wird abgelehnt. In der Admin-Oberfläche können Sie im Prüfbildschirm Vorschläge annehmen oder kürzen, bevor sich etwas ändert.

### Objektspeicher {: #object-storage }

Ein Org-Administrator liest den Speicherbedarf der Org:

```http
GET  /admin/org-storage
```

`GET` meldet, wie viel des Plattform-Speicherkontingents die Org nutzt.

Ein Plattform-Administrator weist der Organisation einen eigenen Speicher zu:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` registriert die eigene Speicher-DSN der Org (im Ruhezustand verschlüsselt). `GET` gibt sie nie zurück. Einmal gesetzt, landen die Materialisierungen der Org in ihrem eigenen Bucket und werden nicht mehr auf das Plattformkontingent angerechnet. `storage_url: null` zu senden löscht sie und bewegt die Org zurück zum Plattformspeicher.

### Org-Verschlüsselung {: #org-encryption }

Setzen oder rotieren Sie den Verschlüsselungsschlüssel der Org für ruhende Daten:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` liefert Fingerabdruck, ID und Herkunft des Schlüssels und nie Schlüsselmaterial. `PUT` setzt oder rotiert den Schlüssel. Geben Sie `key_b64` (32 Rohbytes, base64-kodiert) an, um einen eigenen Schlüssel mitzubringen, oder lassen Sie es weg, dann erzeugt Provisa einen. Löschen gibt es nicht, denn das Stilllegen des letzten Schlüssels machte jede von ihm umhüllte Nutzlast unlesbar.

## GraphiQL

Die Admin API wird mit GraphiQL unter `GET /admin/graphql` im Browser ausgeliefert. Damit durchsuchen Sie das vollständige Admin-Schema und probieren Aufrufe aus.

## Admin-Dashboard {: #admin-dashboard }

Die erste Seite unter Admin sagt Ihnen, ob etwas behoben werden muss und wie das System genutzt wird. Der Umschalter oben setzt den Zeitraum auf die letzten 24 Stunden, 7 Tage oder 30 Tage.

**Needs attention** erscheint nur, wenn es etwas zu tun gibt. Es warnt, dass der Audit-Speicher keine Datensätze annimmt, dass Datensätze fehlen oder noch auf den Eintrag warten oder dass das Deployment nur einen einzigen Plattform-Administrator hat. Jede Warnung hat eine Schaltfläche, die die Seite öffnet, auf der Sie sie beheben.

**System health** hat eine Kachel für die Föderations-Engine, die Metadaten-Datenbank, den Cache, die Schleife, die materialisierte Sichten auffrischt, und die Protokolle. Ist ein Protokoll angehalten, nennt seine Kachel es. Eine Kachel verweist auf ihre Details, und die vollständige Tabelle steht darunter.

**Model** zählt Ihre Quellen, Domänen, Tabellen, Sichten, Beziehungen, Rollen und Zeilensicherheitsregeln.

**Use** vergleicht den Zeitraum mit dem davor:

| Karte | Was sie zeigt |
| --- | --- |
| Abfragen | Wie viele Anweisungen gelaufen sind, mit einem Balken je Stunde |
| Cache-Trefferquote | Der Anteil der cachefähigen Lesezugriffe, die der Cache beantwortet hat, und die Abfrage, die ihn am häufigsten verfehlt hat |
| Abfragezeit im 95. Perzentil | Die Zeit, innerhalb derer 95 % der Anweisungen fertig waren, und die langsamste Quelle |

Diese Zahlen stammen aus dem Abfrage-Audit-Log. Solange dieses Log aus ist, gibt es nichts zu zählen, und die Karten sagen das. Das Lesen braucht das Recht `observability`, und Programme erhalten die Zahlen über `GET /admin/dashboard/usage?period=7d`.

## Verwaltungsviews der Ops-Domäne {: #ops-domain-management-views }

Jede Installation legt acht SQL-Views in der eingebauten Domäne `ops` an. Sie stellen das Abfrage-Audit-Log als gesteuerte Tabellen bereit. Sie fragen sie über SQL (pgwire), GraphQL und Cypher ab, unter denselben Regeln für Domänenzugriff, RLS und Maskierung wie jede Geschäftstabelle.

`org_admin` wird zum Zeitpunkt des Seedings als Steward der Ops-Domäne festgelegt, sodass die Domäne nie als Governance-Lücke in `stale_metadata` erscheint.

| View | Was sie beantwortet |
| --- | --- |
| `usage_ranking` | Abfrageanzahl und eindeutige Nutzer pro registrierter Tabelle; Tabellen ohne Treffer erscheinen als Kandidaten für die Entfernung |
| `deprecated_usage` | Jeder Zugriff auf eine Tabelle oder Spalte mit dem Tag `deprecated`, der die aktiven Konsumenten zeigt, die eine gefahrlose Entfernung verhindern |
| `pii_access` | Jeder Zugriff auf eine Tabelle oder Spalte mit dem Tag `pii`: wer hat abgefragt, unter welcher Rolle, über welche Oberfläche |
| `policy_denials` | Alle Zugriffsversuche, die die Governance abgelehnt hat (HTTP 401/403) |
| `surface_mix` | Tägliche Abfrageanzahl und eindeutige Nutzer pro Protokolloberfläche (SQL, GraphQL, Cypher, gRPC usw.) |
| `query_health` | Tägliche Fehleranzahl und durchschnittliche/maximale Latenz pro Oberfläche |
| `stale_metadata` | Tabellen und Spalten ohne Beschreibung; Domänen ohne Steward |
| `join_hotspots` | Am häufigsten gemeinsam abgefragte Tabellenpaare, als Kandidaten für Materialisierung oder Caching |

Die Granularität endet bei der Tabelle. Das Audit-Log zeichnet `table_ids` auf, die einzelnen gelesenen Spalten nicht. Abfragetext ist verschlüsselt und in keiner dieser Views enthalten; nur der autorisierte Admin-Entschlüsselungsweg kann ihn lesen.

Eine Rolle benötigt Zugriff auf die `ops`-Domäne, damit diese Views sichtbar sind. Gewähren Sie ihn genauso wie den Zugriff auf jede andere Domäne.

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

Da die Views gesteuerte Tabellen sind, können Sie dieselben Abfragen in GraphQL oder Cypher schreiben.

## Reports-Viewer

Der Reports-Viewer befindet sich unter `/admin/reports`. Rollen ohne die Capability `observability` können ihn nicht erreichen.

Das linke Panel listet jede registrierte Tabelle in der `ops`-Domäne, sortiert nach Alias. Die acht eingebrachten Verwaltungsviews erscheinen dort automatisch. Klicken Sie auf einen Report, um ihn im governten Datenviewer rechts zu laden.

**Einen benutzerdefinierten Report hinzufügen.** Die Schaltfläche „Add report“ öffnet einen Dialog, in dem Sie einen Namen, eine optionale Beschreibung und eine SELECT-Anweisung angeben. Beim Speichern wird die View als gesteuerte abgeleitete Tabelle in der Domäne `ops` registriert. Sie ist katalogisiert, zugriffsgesteuert und über jede Oberfläche abfragbar, neben den vorinstallierten Views.

**Löschen.** Das Papierkorb-Symbol erscheint nur bei benutzerdefinierten Reports. Eingebrachte Verwaltungsviews können über diese Oberfläche nicht gelöscht werden.

### Wofür Tags da sind {: #what-tags-are-for }

Ein Tag ist ein benanntes Label, das Sie auf ein Objekt des Modells anwenden: eine Quelle, Domäne, Tabelle, Spalte, Beziehung, einen Command, eine Command-Ausgabespalte, ein Datenprodukt, einen Glossarbegriff, eine Zeilenregel, Rolle, Metrik oder einen Agenten, oder auf ein Bibliotheksdokument oder einen seiner Abschnitte. Es hält fest, welche Verpflichtung das Objekt trägt, wer dafür verantwortlich ist und in welchem Zustand es ist. Jede Zuweisung kann eine Begründung, einen zitierten Richtlinienabschnitt, ein Ablaufdatum und einen Parameter tragen.

**Ad-hoc-Workflows.** Ein Workflow-Tag ist eine geordnete Menge von Schritten, jeder mit einem Bearbeiter. Das Zuweisen des Tags an ein Objekt setzt das Objekt auf den ersten Schritt. Der Bearbeiter schließt ihn ab, und das Objekt rückt zum nächsten vor. Schritte halten fest, wer gehandelt hat, wann und mit welcher Notiz, sodass die Historie der Audit-Trail des Workflows ist. Beispiel: ein Workflow `pending-steward-review` mit zwei Schritten, `open` und dann `reviewed`. Wenden Sie ihn auf jede Tabelle ohne Domänen-Eigentümer an. Der Tags-Bericht zeigt jede Tabelle bei ihrem aktuellen Schritt und markiert die überfälligen.

**Richtlinien-Rückverfolgbarkeit.** Die Definition eines Tags kann den Abschnitt eines Bibliotheksdokuments zitieren, der die Existenz des Tags begründet, und jede Zuweisung kann zitieren, warum dieses Tag auf ein bestimmtes Objekt gehört. Ändert sich der Text des zitierten Abschnitts nach dem Zitat, wird das Zitat zur Prüfung markiert. Beispiel: ein Governance-Tag `customer-data`, dessen Definition Abschnitt 2.1 Ihrer Datenklassifizierungsrichtlinie zitiert. Weisen Sie es `customers.email` zu. Wird Abschnitt 2.1 überarbeitet, markiert `meta.tag_citations` dieses Zitat als `drifted`, und `meta.policy_coverage` listet jede Spalte und Tabelle auf, die unter diese Richtlinienklausel fällt.

**Entwicklungsstand.** Tags sind abfragbare Daten. Ein Lifecycle-Tag `needs-docs` auf einer Spalte, deren Glossarbegriff fehlt, erscheint in `tags_report` neben jeder anderen Tag-Zuweisung. Fragen Sie ihn in SQL ab, fragen Sie Polly oder gehen Sie im Cypher-Explorer von einer Tabelle aus dorthin.

**Tabellen nach Tag finden.** Geben Sie auf den Seiten Tables und Views `tag:NAME` in das Filterfeld ein, um die Tabellen mit einem Tag aufzulisten: `tag:fact`, `tag:entity_links`, `tag:pii`. Gefunden werden die Tags, die Provisa ableitet, und die, die Personen zuweisen, an der Tabelle oder an einer ihrer Spalten. Setzen Sie `-` davor, um diese Tabellen auszulassen, und `or` zwischen zwei Angaben, um beide zuzulassen. Das Tag-Menü neben dem Feld schreibt diesen Text für Sie. Wählen Sie ein Tag, um es hinzuzufügen, und wählen Sie es erneut, um es zu entfernen. **Not generated** fügt `-tag:entity_links -tag:library` hinzu und lässt damit die Sichten aus, die Provisa erzeugt.

### Tags-Bericht {: #tags-report }

Verwenden Sie `tags_report`, um den Workflow-Fortschritt zu überwachen, den Entwicklungsstand zu verfolgen und Objekte zu finden, auf denen erforderliche Tags fehlen oder Zitate abgedriftet sind.

`tags_report` hat eine Zeile für jedes Tag auf jedem Objekt. Außerdem hat es eine Zeile für jedes erforderliche Tag, das einem Objekt einer Art fehlt, auf die das Tag zutrifft. Polly und MCP-Clients lesen dieselben Zeilen aus der Meta-Tabelle `meta.tag_instances`. Der Bericht deckt Tags ab, die jemand zugewiesen hat, Tags, die eine Spalte von ihrem Glossarbegriff erbt, Tags, die Provisa aus dem registrierten Zustand eines Objekts ableitet, und die Bibliotheksabschnitte, die jedes davon zitiert. Bestätigungen, Gates und die Personen hinter jedem Tag enthält er nicht, und er zeigt nur den gegenwärtigen Zustand.

Jede Zeile trägt Art, ID, Domäne und Eigentümer des Objekts. Ihr Name stammt aus der Namenstabelle des letzten Modell-Builds und ist leer für Arten, die diese Tabelle nicht benennt, etwa Rollen. Die Zeile trägt außerdem die Definition des Tags, ob das Tag erforderlich ist und ob seine Zuweisungen einen Bibliotheksabschnitt zitieren müssen. Eine zugewiesene Zeile fügt Parameter, Begründung, Ablauf, Zweck, Prüfdatum sowie hinzu, wer sie wann zugewiesen hat.

Die Spalte `via` sagt, wie das Tag auf das Objekt kam. `assigned` bedeutet, jemand hat es dort angebracht. `inherited` bedeutet, der Glossarbegriff der Spalte trägt es. `derived` bedeutet, Provisa berechnet es aus dem registrierten Zustand des Objekts, wie bei `fact`. `missing` markiert ein erforderliches Tag, das dem Objekt fehlt.

Provisa berechnet die Zitatspalten und den Status bei jedem Lesen des Berichts und speichert keine davon. `citations_broken` zählt zitierte Abschnitte, die nicht mehr existieren. `citations_drifted` zählt Abschnitte, deren Text sich nach dem Zitat geändert hat. `citation_missing` ist wahr, wenn das Tag ein Zitat verlangt und die Zuweisung keines hat. `expired` ist wahr, sobald das Ablaufdatum verstrichen ist. Eine Zeile mit einem davon, eine `missing`-Zeile oder eine, deren Tag-Definition einen geänderten Abschnitt zitiert, hat den Status `needs attention`, und `status_reason` listet die Gründe. Jede andere Zeile ist `clean`.

Sie sehen eine Zeile genau dann, wenn die Tag-Administration Ihnen diese Zuweisung zeigen würde. Ein Tag auf einer Tabelle, Spalte, Beziehung, einem Command, Datenprodukt oder einer Zeilenregel braucht jede Domäne, die das Objekt berührt. Ein Tag auf einer Domäne braucht diese Domäne. Ein Tag auf einer Quelle braucht eine der erlaubten Domänen der Quelle, falls sie welche nennt. Ein Tag auf einem Glossarbegriff oder einem Bibliotheksdokument wird so gelesen wie der Begriff oder das Dokument. Ein Tag auf einer Zeilenregel braucht außerdem das Recht `access_config`. Ein Tag auf einer Rolle braucht `user_management`, es sei denn, die Rolle ist Ihre eigene. Ein Tag auf einer Metrik braucht, dass die Rollenliste der Metrik Ihre Rolle nennt.

Gruppieren Sie nach `base_tag_id`, um die Qualität jedes Tags zu sehen, oder nach `domain_id` oder `object_key`, um zu sehen, was dort Aufmerksamkeit braucht.

### Leser eines Bibliotheksdokuments {: #readers-of-a-library-document }

Die Leser eines Dokuments sind die Domänen, in denen es gelesen wird. Rollen, die eine dieser Domänen lesen, lesen das Dokument und greifen darauf zurück. Ganze Organisation steht allein in der Liste.

Auf der Detailseite des Dokuments bietet die Leserauswahl nur die Domänen an, in denen Sie das Recht zum Registrieren von Tabellen halten. Ändern Sie dort die Menge und speichern Sie, und die Änderung gilt sofort.

Brauchen Sie eine Domäne außerhalb dieser Menge? Wählen Sie **Änderung der Leser anfordern** und wählen Sie die vollständige Menge, die das Dokument haben soll. Die Anfrage geht an die Org-Admins und erscheint auf der Seite Anfragen. Genehmigt ein Admin sie, gilt die neue Menge für dasselbe Dokument, das seine ID behält.

### Tags, Bibliotheksabschnitte und Objekte {: #tags-library-sections-and-objects }

Fragen Sie diese vier Sichten ab, um nachzuvollziehen, welche Richtlinienabschnitte welche Objekte regeln, und um zu finden, welche Zitate nach der Überarbeitung eines Dokuments Aufmerksamkeit brauchen.

Vier Meta-Tabellen verbinden die Referenzbibliothek mit dem Modell. Sie fragen sie wie jede andere Meta-Tabelle über SQL, GraphQL oder Cypher ab, und Polly und MCP-Clients lesen sie genauso.

`meta.library_documents` hat eine Zeile pro Bibliotheksdokument: Titel, Quelle, Status und die Domänen, in denen es gelesen wird.

`meta.tag_citations` hat eine Zeile pro Zitat eines Bibliotheksdokuments oder -abschnitts. `citer` ist `definition`, wenn die Definition eines Tags die Stelle zitiert, und `assignment`, wenn die Zuweisung des Tags an ein Objekt sie zitiert. Die Zeile einer Zuweisung benennt das Objekt wie `tag_instances`. `state` ist `current`, `drifted`, wenn sich der Text des Abschnitts nach dem Zitat geändert hat, oder `broken`, wenn der Abschnitt oder das Dokument weg ist. `needs_review` ist wahr für jeden anderen Zustand als `current`.

`meta.section_tags` hat eine Zeile pro Tag auf einem Dokument oder auf einem Abschnitt davon. `section_heading` und `section_page` sind leer, wenn das Tag auf dem ganzen Dokument liegt. Die Zeile trägt Begründung, Ablauf, Zweck und Prüfdatum der Zuweisung.

`meta.policy_coverage` hat eine Zeile pro Pfad von einem Dokument oder Abschnitt zu einem Objekt. Die Spalte `link` sagt, wie der Pfad verläuft:

| `link` | Der Pfad |
|---|---|
| `shared tag` | Der Abschnitt trägt ein Tag, das auch das Objekt trägt. |
| `tag cites it` | Die Definition eines Tags, das das Objekt trägt, zitiert den Abschnitt. |
| `assignment cites it` | Die Zuweisung des Tags am Objekt zitiert den Abschnitt. |

Jede Coverage-Zeile benennt das Objekt nach Art, Schlüssel, ID, Name, Domäne und Tabelle, wie `tag_instances`, wobei `via` sagt, wie das Tag auf das Objekt kam. Der Pfad eines Zitats trägt außerdem den Zustand des Zitats in `citation_state`.

Sie sehen ein Dokument und jede Zeile darüber nur dort, wo Sie dieses Dokument lesen. Eine Zeile, die ein Objekt benennt, verlangt außerdem, dass Sie das Tag auf diesem Objekt lesen, nach der Regel, die der Tags-Bericht verwendet. Ein Zitat der Definition eines Tags braucht nur das Dokument.

So finden Sie die Spalten, die für Dokument 12 relevant sind:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

So finden Sie die Tags, deren Definition einen geänderten Abschnitt zitiert:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

In GraphQL und Cypher erreicht ein Dokument seine Coverage-Zeilen, Abschnitts-Tags und Zitate, und jedes davon erreicht das Dokument zurück. Eine Coverage-Zeile und ein Zitat erreichen außerdem ihre `tag_instances`-Zeile, ihr Tag und die registrierte Tabelle und Spalte, die das Objekt ist oder zu der es gehört. So können Sie von einem Dokument zu seiner Coverage und weiter zu jeder Spalte gehen. Ein getaggter Abschnitt erreicht die Objekte, die von ihm abgedeckt werden. Eine Tabelle, eine Spalte und eine Tag-Instanz erreichen die Pfade, die sie abdecken.

Derselbe Weg in SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Tabellenvorschau {: #table-preview }

Klappen Sie auf der Tables-Seite eine beliebige Tabellenzeile auf. Der Abschnitt **Identity** zeigt einen Link pro Abfrageoberfläche, auf der die Tabelle bereitgestellt wird, mit den Icons, die Sie im Abschnitt Access eines Datenprodukts und im Detailpanel der Beziehung sehen. Jeder Link öffnet den Explore-Editor dieser Oberfläche mit einer fertig ausführbaren Abfrage gegen die Tabelle, mit einem Zeilenlimit, unter Verwendung der Namen, die die Rolle sieht. Eine Oberfläche, auf der die Tabelle nicht bereitgestellt wird, zeigt keinen Link.

Die Schaltfläche **Preview** öffnet ein Modal mit 90 % Breite und den live governten Daten der Tabelle.

Tabellen, die auf APIs mit erforderlichen Pfadparametern basieren, blockieren die Vorschau, bis diese Werte angegeben werden. Ein Inline-Formular sammelt jeden erforderlichen Parameter, bevor die erste Abfrage läuft; optionale Query-Parameter erscheinen im selben Formular.

## Governter Datenviewer {: #governed-data-viewer }

Dieselbe Viewer-Komponente treibt sowohl das Vorschau-Modal als auch den Reports-Viewer an. Ihr Verhalten ist in beiden Kontexten identisch.

**Serverseitiges Paging.** Jede Seite ist ein eigenes governtes `SELECT *` mit `LIMIT 101 OFFSET n`. 100 Zeilen erscheinen pro Seite; die 101. zeigt an, ob weitere existieren. Der vollständige Datensatz wird nie in den Browser geladen.

**Pushed-Down-Filter und -Sortierungen.** Jeder Spaltenkopf hat ein Filterfeld. Ein Filterbegriff wird zum Prädikat `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, und ein Klick zum Sortieren erzeugt eine `ORDER BY`-Klausel. Beides läuft in der Datenbank. Ein Filter auf einer Tabelle mit einer Milliarde Zeilen durchsucht die Quelle und ist nie auf die 100-Zeilen-Seite vor Ihnen beschränkt.

**Mehrstufiges Group-by.** Das Layers-Symbol in jeder Spaltenüberschrift schaltet diese Spalte in die Gruppierung ein. Gruppenspalten führen die `ORDER BY`-Klausel an, sodass Gruppenmitglieder über Seitengrenzen hinweg auf derselben Seite wie ihre Überschrift landen. Primärschlüsselspalten werden als stabiler Tiebreaker angehängt. Gruppenüberschrift-Zeilen sind einklappbar; das Einklappen verbirgt Mitglieder, ohne eine neue Abfrage auszulösen.

**Persistente Auswahl.** Filter-, Sortier- und Group-by-Einstellungen werden unter `provisa.grid.table:<domain>.<table>` im `localStorage` gespeichert und beim nächsten Besuch wiederhergestellt.

**Export.** Laden Sie die aktuelle Seite als CSV herunter oder kopieren Sie sie als tabulatorgetrennten Text in die Zwischenablage. Der Export deckt nur die sichtbare Seite ab.
