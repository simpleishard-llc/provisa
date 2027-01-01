# CLI-Referenz {: #cli-reference }

Der Befehl `provisa` ist der einzige Einstiegspunkt der per pip installierten eingebetteten Stufe. Er startet die Laufzeit, verwaltet Lizenzen, stößt die Metadaten-Veröffentlichung an, stellt Modelle bereit, fragt die Instanz in jeder der Sprachen ab, die sie spricht, und steuert das Wartungsbanner. Sie brauchen weder Docker noch Node noch externe Dienste.

Provisa ist auf PyPI verfügbar. Installieren Sie es mit dem Extra `embedded`, das auch die Offline-DuckDB-Erweiterungen
und den eingebetteten PostgreSQL-Modell-Store mitbringt:

```bash
pip install 'provisa[embedded]'
```

Fügen Sie unter Linux zusätzlich den CPU-Index von PyTorch hinzu:

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

Mit uv oder Poetry fügen Sie `provisa[embedded]` wie jedes andere PyPI-Paket hinzu (`uv add 'provisa[embedded]'`,
`poetry add 'provisa[embedded]'`). Beziehen Sie unter Linux torch vom CPU-Index von PyTorch. Fügen Sie bei uv
`torch` zusätzlich als direkte Abhängigkeit hinzu, denn uv wendet eine Quelle nur auf eine direkte Abhängigkeit an:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

Das Extra bringt die Embedding-Bibliothek für das Standard-Embedding-Modell mit (sentence-transformers auf einem
reinen CPU-PyTorch), wie es jeder Installer tut. Das Linux-PyTorch-Wheel von PyPI ist der CUDA-Build, der etwa 2,5 GB
GPU-Bibliotheken nachzieht, die Provisa nie lädt; der CPU-Index hält sie fern. Die macOS- und Windows-Wheels auf
PyPI sind bereits reine CPU-Builds, sodass dort der einfache Befehl genügt.

Die Embedding-Bibliothek fügt der Installation etwa 700 MB hinzu, größtenteils PyTorch. Das Standardmodell selbst
(etwa 180 MB) wird beim ersten Gebrauch vom Hugging-Face-Hub heruntergeladen. Hinter einer Firewall richten Sie
diesen Download mit der Einstellung `embedding.hub_endpoint` auf einen Mirror; siehe
[Runtime Settings](admin.md#runtime-settings).

**Plattformanforderungen.** `provisa run` benötigt Python 3.12 und eine Plattform mit einem pgserver-
Wheel: Linux x86_64, macOS oder Windows x86_64. Für Linux aarch64 gibt es kein pgserver-Wheel und kein Quell-
Distributionspaket, sodass die Embedded-Stufe dort nicht läuft. Verwenden Sie auf aarch64 die Container-Stufe.

---

## Gemeinsame Optionen {: #shared-options }

Mehrere Subcommands rufen die Provisa-HTTP-API auf. Sie teilen sich drei Flags und zwei Umgebungs-
variablen.

| Flag | Standard | Fallback über Umgebungsvariable |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _(keiner)_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300 (30 für `maintenance`) | _(keine)_ |

`--api` ist die Basis-URL einer laufenden Provisa-Instanz. Bei Mandantenfähigkeit nennt der Host die Organisation, also führt `https://acme.provisa.org` zum Mandanten acme. `--token` ist ein Bearer-Token. Ist es leer, wird kein `Authorization`-Header gesendet, und genau das erwartet ein Deployment ohne Authentifizierung.

Setzen Sie beide Variablen in Ihrer CI-Umgebung, um sie nicht bei jedem Aufruf wiederholen zu müssen:

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

Subcommands, die diese Flags akzeptieren: `api`, `query`, `explain`, `metadata export`, jeder `env`-Subcommand (`list`, `show`, `create`, `delete`, `bind`, `diff`, `merge`, `deploy`, `revert`, `redo`, `fetch`, `push`, `pull`), `maintenance on`, `maintenance off`, `maintenance status`.

---

## start-ui-install.sh --faulthandler

`./start-ui-install.sh --faulthandler` startet das Backend mit `PYTHONFAULTHANDLER=1` und registriert `SIGUSR1` im Backend-Prozess und in seinen Reload-Kindprozessen. Solange das Backend hängt, schreibt `kill -USR1 <pid>` den Stack jedes Threads in das Backend-Log (`backend.log` im Log-Verzeichnis), und der Prozess läuft weiter. Beim Start gibt das Skript die Backend-pid und den Befehl aus. Ein Reload-Kindprozess gibt beim Start seine eigene pid ins Log aus. Ohne die Option ändert sich nichts. Sie lässt sich mit den anderen Optionen kombinieren, zum Beispiel `--demo --faulthandler`.

---

## provisa run

Startet das eingebettete Provisa-System in einem einzigen Prozess: den API-Server und den Server für die statischen Dateien und den Proxy der UI. Docker, Node oder externe Dienste sind nicht beteiligt.

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### Flags

| Flag | Standard | Hinweise |
| --- | --- | --- |
| `--demo` | aus | Lädt die mitgelieferte Demo, mit Pet-Store- und Shelter-Beispieldomänen über eingebettetes SQLite |
| `--host` | `127.0.0.1` | Bind-Adresse für beide Server |
| `--api-port` | `8000` | Port des API-Servers |
| `--ui-port` | `3000` | Port des UI-Static-/Proxy-Servers |
| `--no-browser` | aus | Öffnet keinen Browser, wenn die UI bereit ist; gibt die URL dennoch aus |
| `--reset` | aus | Verwirft und baut den eingebetteten Control-Plane-Store vor dem Start neu auf; nach einem Provisa-Upgrade verwenden, wenn der Start eine Schema-Abweichung meldet |
| `--data-dir` | `~/.provisa/native` | Verzeichnis mit dem eingebetteten PostgreSQL-Cluster und dem DuckDB-Erweiterungs-Cache |
| `--mode` | `every` | Prozessmodus: `every` bedient Anfragen und erledigt Hintergrundarbeit; `query` bedient nur Anfragen; `coordinator` erledigt nur Hintergrundarbeit. Siehe [Skalierung](how-to-scale.md) |
| `--region` | _(keine)_ | Die Plattformregion, die dieser Node bedient. Erforderlich, wenn die Plattform Regionen deklariert; abgelehnt, wenn sie keine deklariert. Gesetzt über `PROVISA_REGION` |

### Umgebungsvariablen {: #environment-variables }

`provisa run` liest vor dem Start der HTTP-Server mehrere zusätzliche Variablen.
Setzen Sie sie, um die Standardwerte zu überschreiben, die `load_profile("native", ...)` sonst anwenden würde.

| Variable | Wirkung |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | Ersetzt die eingebettete DuckDB-Engine durch einen vom Kunden bereitgestellten Trino-Koordinator |
| `PROVISA_ENGINE_URL` | Alternative Möglichkeit, auf eine externe Federation-Engine zu verweisen |
| `PROVISA_CONFIG` | Zu ladende Konfigurationsdatei; `--demo` setzt dies auf die mitgelieferte Demo-Konfiguration |
| `PROVISA_DEMO` | Wird von `--demo` auf `1` gesetzt; markiert die Sitzung als Demo-Lauf |
| `PROVISA_DEMO_DIR` | Pfad zum Beispieldaten-Verzeichnis der Demo; von `--demo` gesetzt |
| `PROVISA_DUCKDB_EXT_DIR` | Vorab bereitgestelltes DuckDB-Erweiterungsverzeichnis; beim ersten Start einmal von `python -m provisa.runtime_deps.stage_assets` gefüllt; bei einem Source-Checkout bedeutet fehlend das Verzeichnis pro Benutzer von DuckDB, gefüllt von `scripts/stage_duckdb_extensions.py`. Zur Laufzeit wird nichts heruntergeladen |
| `PROVISA_MODE` | Prozessmodus für diesen Node: `every`, `query` oder `coordinator`. Wird von `--mode` automatisch gesetzt; setzen Sie ihn direkt bei Container- oder VM-Starts, die die CLI umgehen |
| `PROVISA_REGION` | Plattformregion für diesen Node. Wird von `--region` automatisch gesetzt; es gelten dieselben Regeln |

### Startsequenz {: #startup-sequence }

1. Plattformprüfung: bricht mit klarer Meldung bei nicht unterstütztem Python oder fehlendem pgserver ab.
2. `--reset` (falls angefordert): verwirft den eingebetteten PostgreSQL-Cluster; er wird im nächsten Schritt neu aufgebaut.
3. Demo-Konfiguration (falls `--demo`): setzt `PROVISA_CONFIG` und `PROVISA_DEMO_DIR`.
4. Eingebettete Umgebung: startet den PostgreSQL-Modell-Store, löst dessen Socket-URL auf und
   staged Offline-DuckDB-Erweiterungen, sofern `provisa-duckdb-ext` installiert ist.
5. Schema-Drift-Prüfung: durchsucht den laufenden Modell-Store nach fehlenden Spalten. Werden welche gefunden,
   wird ein `--reset`-Hinweis ausgegeben und mit Code 1 beendet. V1 kennt keine Migrationen; eine in einem
   neueren Release hinzugefügte Spalte erfordert einen Reset.
6. Beide Server starten gleichzeitig. Der Ready-Announcer pollt `GET /ready` (nicht `/health`, denn der `/ready`-Endpunkt bestätigt, dass der Store angebunden und die Engine warmgelaufen ist) und öffnet den Browser, sobald 200 zurückkommt.

### Exit-Codes

| Code | Bedeutung |
| --- | --- |
| 0 | Sauberes Herunterfahren (Strg-C) |
| 1 | Startfehler (Plattformprüfung fehlgeschlagen, Demo-Konfiguration fehlt, Schema-Drift erkannt) |

### Beispiel {: #example }

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

Prüft und installiert eine Lizenzdatei offline. Die Datei ist die von
provisa.dev ausgestellte `license.json`.

```
provisa license apply <file>
```

| Argument | Hinweise |
| --- | --- |
| `file` | Pfad zur Lizenzdatei; `~`-Expansion wird angewendet |

Exit-Code 0 bedeutet, dass die Lizenz gültig ist und installiert wurde. Exit-Code 1 bedeutet, dass sie abgelehnt wurde; der
Grund wird nach stderr ausgegeben.

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

Zeigt die Maschinen-ID, den Trial-Status, die vergangenen Tage und die Lizenzgültigkeit.

```
provisa license status
```

Keine Flags. Gibt fünf Zeilen aus (Maschinen-ID, Datum der ersten Sichtung, verstrichene Tage, Testzustand und Lizenzzustand) und endet mit 0.

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

Stößt die bedarfsgesteuerte Metadaten-Veröffentlichung des laufenden Servers an. Der Befehl sendet an `POST /admin/syncing/publish`, die Veröffentlichung, die **Publish now** auf der Seite Context Sync ausführt, an jeden Eintrag, dessen Richtung Export einschließt, also senden beide Wege denselben vollständigen Snapshot.

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Standard | Hinweise |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`, dann `http://127.0.0.1:8000` | Bei Mandantenfähigkeit benennt der Hostname die Organisation |
| `--token` | `$PROVISA_API_TOKEN` | Bearer-Token für eine Identität mit `org_settings`; bei Deployments ohne Authentifizierung weglassen |
| `--timeout` | `300` | Sekunden, bevor der HTTP-Aufruf abgebrochen wird |

| Exit-Code | Bedeutung |
| --- | --- |
| 0 | Jedes Asset veröffentlicht |
| 1 | Teilweise Veröffentlichung oder Verbindungsfehler; Fehler pro Asset werden nach stderr ausgegeben |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

[Metadata Export](metadata-export.md#from-the-command-line) enthält die vollständige Konfigurationsreferenz mit Providern, Anmeldedaten, `reconcile_cron` und dem Inhalt des Snapshots.

---

## provisa api {: #provisa-api }

Rufen Sie jeden Endpunkt einer laufenden Instanz auf. Ein generischer Befehl deckt jede Route ab, die die API bietet, ohne Code pro Funktion. Die Prüfungen des Servers gelten wie für jeden anderen Aufrufer.

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Argument / Flag | Hinweise |
| --- | --- |
| `METHOD` | Eines von `GET`, `POST`, `PUT`, `PATCH`, `DELETE` |
| `PATH` | Pfad auf der Instanz, einschließlich eines Query-Strings; die Basis-URL der Instanz wird vorangestellt |
| `--data` | JSON-Request-Body. Übergeben Sie den Text direkt, `@file`, um eine Datei zu lesen, oder `@-`, um stdin zu lesen |
| `--api` | Siehe [Gemeinsame Optionen](#shared-options) |
| `--token` | Bearer-Token; Standard `$PROVISA_API_TOKEN` |
| `--timeout` | Standard 30 s |

Stdout ist der Antwortrumpf, Byte für Byte, bei einer Ablehnung wie bei Erfolg, sodass der Fehlercode einer Ablehnung dort zu lesen ist. Der HTTP-Status wird nicht ausgegeben, es sei denn, es ist ein Fehler, der `HTTP <status>` auf stderr ausgibt.

| Exit-Code | Bedeutung |
| --- | --- |
| 0 | Die Instanz antwortete mit einem Erfolgsstatus |
| 1 | Die Instanz antwortete mit einem Fehlerstatus oder war nicht erreichbar |
| 2 | Verwendungsfehler; es wurde kein Aufruf gemacht |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query {: #provisa-query }

Senden Sie eine Anweisung in einer beliebigen Sprache an eine laufende Instanz und lesen Sie die Antwort. Sie geht durch denselben Endpunkt, den ein Client nutzt (SQL über HTTP oder pgwire, GraphQL, Cypher über Bolt, SPARQL, Arrow Flight, gRPC, REST oder MCP), sodass die Rechte, Zeilenregeln, Masken und Ablehnungen der Rolle die des Servers sind.

Es gibt keinen interaktiven Modus. Verwenden Sie psql über pgwire für SQL und cypher-shell über Bolt für Cypher.

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| Argument / Flag | Hinweise |
| --- | --- |
| `LANGUAGE` | Eines von `sql`, `graphql`, `cypher`, `sparql`, `grpc`, `rest`, `mcp` |
| `STATEMENT` | Der Anweisungstext (`sql`, `graphql`, `cypher`, `sparql`), der gRPC-Typname (`grpc`), der Pfad und Query-String (`rest`) oder der Tool-Name (`mcp`). Übergeben Sie `-`, um von stdin zu lesen |
| `--file` | Liest die Anweisung stattdessen aus dieser Datei |
| `--arguments` | Ein JSON-Objekt: GraphQL-Variablen, Cypher-Parameter, der gRPC-Request-Body oder MCP-Tool-Argumente |
| `--role` | Erforderlich. Die Rolle, als die die Anweisung läuft; setzt `X-Provisa-Role` |
| `--org` | Die Organisation; setzt `X-Org-Provisa` |
| `--expect-refused CODE` | Beendet mit 0 nur, wenn die Anweisung mit genau diesem Fehlercode abgelehnt wird |
| `--api` | Siehe [Gemeinsame Optionen](#shared-options) |
| `--token` | Bearer-Token; Standard `$PROVISA_API_TOKEN` |
| `--mcp-url` | MCP-Endpunkt; Standard `$PROVISA_MCP_URL` |
| `--timeout` | Standard 300 s |

Stdout ist ein JSON-Dokument mit sortierten Schlüsseln. Stderr trägt die Statuszeile (`refused: <code>: <detail>` oder `failed: <code>: <detail>`).

| Exit-Code | Bedeutung |
| --- | --- |
| 0 | Beantwortet oder mit dem Code abgelehnt, den `--expect-refused` nennt |
| 1 | Abgelehnt: Die Instanz lehnte die Anweisung ab (HTTP 4xx) |
| 2 | Verwendungsfehler |
| 3 | `--expect-refused` wurde nicht erfüllt: Die Anweisung wurde beantwortet oder unter einem anderen Code abgelehnt |
| 4 | Fehlgeschlagen: Die Instanz war nicht erreichbar oder antwortete 5xx |

Übergeben Sie `--expect-refused` mit dem vollständigen Fehlercode. Eine Anweisung mit einem Tippfehler wird ebenfalls abgelehnt, und eine bloße Zusicherung würde darauf bestehen.

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain {: #provisa-explain }

Zeigt das SQL, das eine Anweisung in einer beliebigen Sprache erzeugt. Es gelten alle Flags von `query`; der Server führt jeden Kompilierungs- und Governance-Schritt aus und gibt dann den Plan zurück, statt ihn auszuführen.

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

Das Flag `--analyze` führt die Anweisung aus und meldet neben dem Plan echte Laufzeiten. Ohne es wird nichts ausgeführt.

Stdout ist ein JSON-Dokument mit:

| Schlüssel | Inhalt |
| --- | --- |
| `semantic` | Die Anweisung, wie der Compiler sie geparst hat, mit aufgelösten Sichten |
| `governed` | Die Anweisung nach Anwendung der Governance-Regeln |
| `optimized` | Die Anweisung nach dem Optimizer, mit den ausgelösten Regeln |
| `route` | Welche Engine sie ausführt und warum |
| `native` | Die Anweisung im SQL-Dialekt der Ziel-Engine |
| `engine_plan` | Der eigene Abfrageplan der Engine (falls verfügbar) |
| `timings` | Echte Ausführungszeiten (nur `--analyze`) |

Eine Anweisung, die die Rolle nicht ausführen darf, gibt die Ablehnung aus und beendet mit 1.

Die Exit-Codes sind dieselben wie bei `provisa query`.

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

Führt den Lebenszyklus von Umgebungen gegen ein laufendes Provisa aus. Jeder Subcommand ist ein Aufruf der
Admin-API, die auch die UI aufruft; die CLI entscheidet nichts. Die Positivliste dessen, was eine Kopie mitnimmt, die
Merge- und Entfernungsregeln, Bindung, Schutz und die Rechte des Aufrufers liegen beim Server, sodass sie gelten,
wie auch immer die Operation aufgerufen wird.

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### Flags, die jeder Subcommand nimmt {: #flags-every-subcommand-takes }

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--org` | ja | Organisation, die die Umgebung hält |
| `--json` | nein | Gibt die Antwort der API als JSON aus, für ein Skript |
| `--api` | nein | Siehe [Gemeinsame Optionen](#shared-options) |
| `--token` | nein | Bearer-Token für eine Identität, die die Operation ausführen darf |
| `--timeout` | nein | Sekunden; Standard 300 |

Subcommands, die auf eine Umgebung wirken, nehmen außerdem `--env ENV` (erforderlich). `list`, `diff`,
`merge` und `fetch` nicht; `diff` und `merge` benennen ihre Umgebungen mit `--from` und `--into`.

### Exit-Codes {: #exit-codes_1 }

| Code | Bedeutung |
| --- | --- |
| 0 | Erledigt, oder ein Probelauf, der nichts angewendet hat |
| 1 | Abgelehnt. Der Code der ablehnenden Regel erscheint auf stderr als `refused (<code>): <detail>`; mit `--json` ist es `{"refused": {...}}` auf stdout |
| 2 | Vorgeschlagen, nicht angewendet: Die Zielumgebung ist geschützt, und die Änderung wartet auf eine Genehmigung |

Exit-Code 2 ist beabsichtigt. Eine Pipeline, die eine ausstehende Genehmigung als freigegebenes Deploy behandelte,
läge falsch.

### provisa env list

Listet die Umgebungen der Org auf, jede mit ihrem Status und dem Build, auf dem sie steht. Der Status ist `absent`, `present, inert` (das Modell ist da, und keine seiner Quellen ist gebunden) oder `ready`, mit der Zahl der gebundenen Quellen. Keine Flags außer den gemeinsamen.

```
provisa env list --org ORG [--json]
```

### provisa env show

Zeigt eine Umgebung, ihren Status und ihren aktuellen Build. Endet mit 1 und `environments.unknown`, wenn die Umgebung nicht existiert.

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

Legt eine Umgebung an, die das Modell einer anderen hält, mit bei der Anlage gewählten Daten. Die API
entscheidet, welche Wahl der Aufrufer treffen darf.

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--env` | ja | Name der neuen Umgebung |
| `--from` | nein | Umgebung, von der aus begonnen wird; Standard `prod` |
| `--data-mode` | ja | `inherit`, `unbound`, `test_fake` oder `test_synthetic`: die Verbindungen der `--from`-Umgebung, so kopiert, wie sie dort stehen, keine, bis sie ihre eigenen bindet, oder Testdaten |
| `--mutation-handling` | nein | `refused`, `reversible` oder `direct`; Standard `refused` |
| `--expires-at` | nein | ISO-8601-Zeitpunkt, nach dem die Umgebung gelöscht wird |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

Setzt eine Umgebung außer Betrieb. Ihre Branches verschwinden nur, wenn sie benannt werden.

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| Flag | Hinweise |
| --- | --- |
| `--delete-branch` | Löscht auch ihren Branch |
| `--delete-remote-branch` | Löscht auch ihren Branch auf dem Remote |

### provisa env bind

Legt fest, wohin sich eine der Quellen einer Umgebung verbindet. Die Bindung gilt sofort, und die Identität braucht die Capability `environment_data`.

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--env` | ja | Umgebung, deren Quelle gebunden wird. `prod` wird mit `environments.prod_immutable` abgelehnt |
| `--source` | ja | ID der zu bindenden Quelle |
| `--binding` | ja | `own` gibt der Umgebung eine eigene Verbindung, `copied` kopiert die Verbindung der übergeordneten Umgebung erneut, und `unbound` lässt die Quelle ohne eine |
| `--host` | nein | Host der eigenen Verbindung der Umgebung |
| `--port` | nein | Port der eigenen Verbindung der Umgebung, eine Ganzzahl |
| `--database` | nein | Datenbank der eigenen Verbindung der Umgebung |
| `--username` | nein | Benutzer der eigenen Verbindung der Umgebung |
| `--path` | nein | Dateipfad der eigenen Verbindung der Umgebung, bei einer Dateiquelle |
| `--password-env VAR` | nein | Name der Umgebungsvariable, die das Passwort enthält |

Die Verbindungsflags und `--password-env` gehören zu `--binding own`. Geben Sie die ganze Verbindung an: Aus der bisherigen Verbindung der Quelle wird nichts übernommen, daher wird ein weggelassenes Flag leer gespeichert. Eine Verbindung, der etwas fehlt, das der Typ der Quelle braucht, wird mit `environments.data_refused` abgelehnt, mit Angabe des Fehlenden, und die Quelle behält ihre bisherige Bindung. Eine PostgreSQL-Quelle braucht zum Beispiel `--host`, `--port` und `--database`. Manche Typen brauchen Einstellungen, für die es hier kein Flag gibt, etwa den HTTP-Pfad eines Databricks-Warehouse oder die Registrierung einer REST-API. Bearbeiten Sie solche Quellen auf der Seite Sources der Umgebung.

Ein Verbindungsflag oder `--password-env` zusammen mit `copied` oder `unbound` zu senden, wird mit `environments.data_refused` abgelehnt. Weil `copied` die echten Zeilen der übergeordneten Umgebung zeigt, muss die Identität sie auch dort lesen dürfen.

Es gibt kein Flag `--password`, denn jeder Prozess auf dem Host kann die Argumente eines Befehls lesen. Legen Sie das Passwort in eine Umgebungsvariable und übergeben Sie deren Namen. Ist diese Variable nicht gesetzt oder leer, endet der Befehl mit 1, bevor er die API aufruft. Jede Bindung mit `own` ersetzt das gespeicherte Passwort, also übergeben Sie `--password-env` jedes Mal, wenn die Verbindung eines braucht; ohne das Flag ist das gespeicherte Passwort leer.

| Exit-Code | Bedeutung |
| --- | --- |
| 0 | Gebunden |
| 1 | Von der API abgelehnt, oder die Variable aus `--password-env` ist nicht gesetzt oder leer |
| 2 | Bedienungsfehler, etwa ein fehlendes Flag oder ein unbekanntes `--binding`; es erfolgte kein Aufruf |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

Berichtet, was ein Merge einer Umgebung in eine andere tun würde. Es ist ein GET von `merge-preview` und kann
daher nicht schreiben; geben Sie es einem Runner, der nichts ändern darf.

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--from` | ja | Umgebung, aus der gemergt wird |
| `--into` | ja | Umgebung, in die gemergt wird |
| `--removals` | nein | Entfernt aus dem Ziel auch, was die Quelle nicht mehr hat |
| `--select PATH` | nein | Beschränkt den Merge auf dieses Objekt, über seinen Pfad im Modell (`metrics/revenue.yaml`); für weitere wiederholen. Was es voraussetzt und dem Ziel fehlt, wird mitgenommen und aufgeführt |

### provisa env merge

Mergt eine Umgebung in eine andere, nach Identität.

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--from` | ja | Umgebung, aus der gemergt wird |
| `--into` | ja | Umgebung, in die gemergt wird |
| `--removals` | nein | Entfernt aus dem Ziel auch, was die Quelle nicht mehr hat |
| `--select PATH` | nein | Beschränkt den Merge auf dieses Objekt, über seinen Pfad im Modell (`metrics/revenue.yaml`); für weitere wiederholen. Was es voraussetzt und dem Ziel fehlt, wird mitgenommen und aufgeführt |
| `--dry-run` | nein | Gibt den Merge-Bericht aus und wendet nichts davon an |
| `--message` | nein | Was der Merge tut; zum Anwenden erforderlich |
| `--retire-source` | nein | Löscht die Quelle, sobald ihre Arbeit gelandet ist |
| `--retire-remote` | nein | Löscht mit `--retire-source` auch den Branch der Quelle auf dem Remote |

### provisa env deploy

Deployt das Modell an einer Git-Ref in eine Umgebung und macht diesen Baum zum aktuellen Modell der Umgebung
. Das ist der Befehl, den eine Deployment-Pipeline ausführt; ein Deploy ist immer ein
Aufruf mit einer Identität gegen eine benannte Control Plane.

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--env` | ja | Umgebung, die das deployte Modell halten wird |
| `--ref` | ja | Branch oder Commit im Repository der Org |
| `--dry-run` | nein | Berichtet, was das Deploy tun würde; wendet nichts an |
| `--message` | nein | Notiz, die auf eine Genehmigungsanfrage übertragen wird, wenn das Ziel geschützt ist |

Ein Laden in eine bestehende Umgebung wendet nie Rollen an. Es gibt kein `--seed`: Die API lehnt ein Seed
mit `environments.seed_only_at_creation` ab.

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

Setzt eine Umgebung auf einen früheren Build zurück. Ohne `--to` geht es einen Commit
in der eigenen Historie der Umgebung zurück. Mit `--to` ist es das gewöhnliche Deploy dieses Builds.

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| Flag | Erforderlich | Hinweise |
| --- | --- | --- |
| `--env` | ja | Zurückzusetzende Umgebung |
| `--to` | nein | Zu deployender Build; Standard ist der vor dem aktuellen Build |
| `--message` | nein | Notiz, die auf eine Genehmigungsanfrage übertragen wird |

### provisa env redo

Geht wieder vorwärts in Richtung des Builds, von dem ein Revert ausgegangen ist.

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

Ruft die Remote-Branches der Org in ihr Provisa-Repository ab. Führen Sie dies vor einem Deploy aus,
wenn Sie `origin/<branch>` benennen wollen. Provisa führt es nie zeitgesteuert aus.

```
provisa env fetch --org ORG
```

Gibt eine Zeile pro abgerufenem Branch aus, `origin/<name>  <sha12>`.

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

Sendet den Branch einer Umgebung an das Remote der Org. Gibt `nothing to send` aus, wenn
nichts zu senden ist.

```
provisa env push --org ORG --env ENV
```

### provisa env pull

Wendet an, was das Remote für eine Umgebung hält. Gibt
`<env> already holds what the remote does` aus, wenn nichts anzuwenden ist. Exit-Code 2 gilt wie
beim Deploy.

```
provisa env pull --org ORG --env ENV
```

Die vollständige Erklärung von Umgebungsklassen, Schutzregeln, Merge-Berichten und dem
Genehmigungslebenszyklus finden Sie unter [Environments](environments.md#the-env-cli-commands).

---

## provisa maintenance on

Hebt das Banner für geplante Wartung im Deployment an. Führen Sie das vor geplanten Arbeiten aus, die die Datenebene herunterfahren. Ein Beispiel ist das Umschalten von `var.engine_cluster_mode`, denn es ersetzt den Engine-Cluster und jeden Shard darauf.

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Hinweise |
| --- | --- |
| `--message` | Überschreibt den Standardtext des Deployments; Standard ist die Standardmeldung des Servers |
| `--ends-at` | ISO-8601-Zeitpunkt, zu dem die Arbeiten voraussichtlich enden, z. B. `2026-08-14T22:30:00Z`; Standard ist keine Schätzung |
| `--api` | Siehe [Gemeinsame Optionen](#shared-options) |
| `--token` | Bearer-Token für eine Identität mit `platform_settings` |
| `--timeout` | Standard 30 s |

Gibt den resultierenden Bannerstatus aus und beendet sich mit 0. Löst bei HTTP- oder Verbindungsfehler ein `SystemExit` aus.

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

Löscht das Wartungsbanner, sobald die Arbeiten abgeschlossen sind.

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Gibt den resultierenden Bannerstatus aus (active: false) und beendet sich mit 0.

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

Zeigt den aktuellen Wartungsbannerstatus, ohne ihn zu ändern.

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Gibt den Bannerstatus aus und beendet sich mit 0.

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## Kurzreferenz {: #quick-reference }

| Befehl | Was er tut |
|---|---|
| `provisa run` | Startet die eingebettete API + UI |
| `provisa run --demo` | Startet mit Pet-Store-/Shelter-Beispieldaten |
| `provisa run --reset` | Baut den Modell-Store vor dem Start neu auf |
| `provisa run --mode query` | Startet als reiner Abfrage-Node (skaliertes Deployment) |
| `provisa run --mode coordinator` | Startet als reiner Hintergrundarbeits-Node (skaliertes Deployment) |
| `provisa run --mode query --region REGION` | Startet als Abfrage-Node in einer benannten Region |
| `provisa license apply <file>` | Installiert eine Lizenzdatei offline |
| `provisa license status` | Zeigt Maschinen-ID und Trial-/Lizenzstatus |
| `provisa metadata export` | Veröffentlicht den Metadaten-Snapshot auf Anforderung |
| `provisa api METHOD PATH` | Ruft jeden Endpunkt einer laufenden Instanz auf |
| `provisa query LANG STATEMENT --role ROLE` | Führt eine Anweisung so aus, wie es ein Client täte |
| `provisa explain LANG STATEMENT --role ROLE` | Zeigt das SQL, das eine Anweisung erzeugt |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | Zeigt den Plan und misst ihn |
| `provisa env list --org ORG` | Listet die Umgebungen der Org und ihre Builds |
| `provisa env show --org ORG --env ENV` | Zeigt eine Umgebung |
| `provisa env create --org ORG --env ENV --data-mode MODE` | Legt eine Umgebung aus einer anderen an |
| `provisa env delete --org ORG --env ENV` | Setzt eine Umgebung außer Betrieb |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | Eine der Quellen einer Umgebung binden |
| `provisa env diff --org ORG --from A --into B` | Vorschau eines Merges (nur lesend) |
| `provisa env merge --org ORG --from A --into B` | Mergt eine Umgebung in eine andere |
| `provisa env deploy --org ORG --env ENV --ref REF` | Deployt eine Ref in eine Umgebung |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | Geht einen Commit zurück oder deployt einen Build |
| `provisa env redo --org ORG --env ENV` | Geht wieder vorwärts |
| `provisa env fetch --org ORG` | Ruft Remote-Branches in das Provisa-Repository ab |
| `provisa env push --org ORG --env ENV` | Sendet den Branch einer Umgebung an das Remote |
| `provisa env pull --org ORG --env ENV` | Wendet an, was das Remote hält |
| `provisa maintenance on` | Setzt das Wartungsbanner |
| `provisa maintenance off` | Löscht das Wartungsbanner |
| `provisa maintenance status` | Zeigt den aktuellen Bannerstatus |

## Siehe auch {: #see-also }

- [Environments](environments.md): Umgebungsmodell, geschützte Umgebungen, Deploy-Genehmigungslebenszyklus
- [Metadata Export](metadata-export.md): Katalog-Provider, Konfiguration und Inhalt des Snapshots
- [Deployment](deployment.md): Container-Stufe und Cloud-Deployment
- [Skalierung](how-to-scale.md): Prozessmodi, Query-Nodes, Coordinators und Regionen
