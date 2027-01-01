# Dimensionierung und Tuning {: #sizing-and-tuning }

Das Dimensionierungswerkzeug misst Ihr eigenes Provisa-Deployment unter Ihrer eigenen Last. Aus diesen Messungen erstellt es einen Leitfaden zur Dimensionierung und zum Tuning: wie viele physische Kerne und Worker-Prozesse die Last braucht und was jede Einstellung bringt. Jede Zahl im Leitfaden stammt aus einer Messung; nach einer Änderung am Deployment oder an der Last führen Sie das Werkzeug daher erneut aus und erzeugen den Leitfaden neu.

Das Werkzeug liegt im Provisa-Repository unter `demo/named/perf/bench/`. Führen Sie jeden der folgenden Befehle aus diesem Verzeichnis mit der Python-Umgebung des Repositorys aus (`../../../../.venv/bin/python3`).

## Was es meldet {: #what-it-reports }

Ein einzelner Dimensionierungslauf besteht aus mehreren Benchmark-Läufen gegen Ihr Deployment. Jeder variiert eine Sache:

| Lauf | Was sich ändert | Was er liefert |
|---|---|---|
| Baseline | Nichts: eine Spalte, eine Zeile, kein Filter, kein Join, ungecacht | Die Grundkosten einer Anfrage |
| Anfrageläufe | Ein Teil der Anfrage nach dem anderen: Felder, Filter, Zeilen, Joins innerhalb einer Quelle, Joins über Quellen hinweg | Die Kosten, die jeder Teil pro Einheit hinzufügt |
| Läufe mit quellenübergreifenden Joins | Die Werte der quellenübergreifenden Joins, einmal mit beiden Enden live gelesen, einmal mit beiden aus Replikaten, einmal mit je einem von beiden | Die Kosten eines quellenübergreifenden Joins je nachdem, wie seine Enden gelesen werden, und der Break-even zwischen Live- und Replikat-Enden |
| Cache-Läufe | Jede Anfrage nimmt am Antwort-Cache teil, dann keine | Die Kosten eines Cache-Treffers und eines Fehlgriffs |
| Replikationsläufe | Eine Quelle live gelesen, dann aus einem Replikat | Die Rate, ab der ein Replikat weniger kostet |
| Worker-Läufe | Worker-Prozesse und laufende Anfragen pro Worker | Worker pro physischem Kern, laufende Anfragen pro Worker, was ein Kern leistet |

Anfrage-, Cache- und Replikationsläufe werden pro Transport und pro Quelle gemacht, sowie einmal pro Föderations-Engine, die Sie nennen. Worker-Läufe werden pro Transport gemacht.

Kosten bedeutet hier die CPU-Zeit von Provisa pro Anfrage, in Millisekunden. Die Anfrageläufe sind ungecacht, daher enthält das, was sie messen, nie die Wirkung des Caches.

Aus den Läufen passt `bench_report.py` pro Engine, Transport und Quelle ein Kostenmodell an: Grundkosten plus Kosten pro Feld, Filter, Zeile und Join, wobei ein quellenübergreifender Join danach bewertet wird, wie seine beiden Enden gelesen werden. Läuft die Engine als eigener Server und wird die CPU ihres Containers gemessen, erhält auch die Engine ein Kostenmodell. `sizing_guide.py` macht aus dem Bericht den Leitfaden. Mit einem Vertrag, der Ihre Last beschreibt, dimensioniert es auch diese Last.

## Einen Setup-Vertrag schreiben {: #write-a-setup-contract }

Der Setup-Vertrag ist eine einzelne YAML-Datei. Er nennt die Endpunkte Ihres Deployments, die Tabellen, die der Benchmark lesen darf, die Form der Anfragen und die Last. Der Benchmark prüft den Vertrag vor dem Lauf gegen das Deployment. Er lehnt eine Tabelle, Spalte oder einen Join ab, den das Deployment nicht bereitstellt.

Tabellen und Spalten werden so benannt, wie Ihr Deployment sie registriert. Wie jeder Transport sie nennt (SQL-Namen, GraphQL-Felder, Cypher-Labels, REST-Pfade, gRPC-Typen), wird beim Start des Laufs vom Deployment abgefragt.

```yaml
version: 1

deployment:
  name: acme-prod
  endpoints:
    http: {base_url: "https://provisa.acme.internal"}
    pgwire: {host: provisa.acme.internal, port: 5439}
    bolt: {host: provisa.acme.internal, port: 7687}
    flight: {host: provisa.acme.internal, port: 8815}
    grpc: {host: provisa.acme.internal, port: 50051}
  # The credential is read from an environment variable; the secret never appears here.
  # kind: password (the variable holds the user's password) or token (a ready bearer token).
  credentials: {mode: env, kind: password, user: bench-user, env: ACME_BENCH_PASSWORD}
  # The roles requests are sent as, with the share of requests each gets.
  roles:
    - {role: analyst, weight: 0.8}
    - {role: regional_manager, weight: 0.2}

sources:
  sales-pg:
    # What this source's reads are measured under: live, or a replica refreshed every ttl_seconds.
    replication: {setting: live, ttl_seconds: 0}
    # Optional: a Docker container whose CPU is sampled as the source's CPU.
    monitor: {container: sales-postgres}
    tables:
      - schema: public
        table: orders
        weight: 1.0              # share of this source's requests that start at this table
        base_column: order_id    # the one column a baseline request selects
        columns:
          # A column with a domain can be filtered on; the filter's value is drawn from it.
          - {name: order_id, domain: {kind: int_range, min: 1, max: 5000000}}
          - {name: region, domain: {kind: set, values: [NA, EMEA, APAC]}}
          - {name: amount}
      - schema: public
        table: order_lines
        weight: 0.0              # reached only through the join below
        base_column: line_id
        columns:
          - {name: line_id}
          - {name: order_id, domain: {kind: int_range, min: 1, max: 5000000}}
    # Joins within the source, by registered table and column. The relationship must be registered.
    joins:
      - {left: "orders.order_id", right: "order_lines.order_id"}

# Joins across sources: "source:table.column".
cross_source_joins: []

# The rows a request returns when the rows knob does not apply.
base: {rows: 1}

# Each knob is the probability it applies to a request and the distribution its value is drawn
# from when it does. Distributions: constant {value}, uniform {min, max}, zipf {exponent, max},
# geometric {p, max}.
knobs:
  fields: {probability: 1, distribution: {kind: uniform, min: 1, max: 3}}
  filters: {probability: 0.5, distribution: {kind: constant, value: 1}}
  rows: {probability: 1, distribution: {kind: zipf, exponent: 1.2, max: 100}}
  joins_same_source: {probability: 0.2, distribution: {kind: constant, value: 1}}
  joins_cross_source: {probability: 0, distribution: {kind: constant, value: 0}}
  # How often a request repeats one sent shortly before it: the value is how many requests back.
  cache_repetition: {probability: 0.3, distribution: {kind: uniform, min: 1, max: 50}}
  # Share of requests that opt into the response cache. REST and JSON:API have no opt-in.
  cache: {probability: 0.6}
  # How a request's cross-source joins are chosen by how their two ends are read: both_live,
  # both_replica, or mixed (one of each), as the sources' replication settings above make them.
  # Probability 0 chooses joins whatever their class.
  join_replication: {probability: 0, weights: {both_live: 1.0}}
  # Share of requests whose table is in each source.
  source_weights: {sales-pg: 1.0}
  # auto lets the deployment choose the route; leave every source on auto to size a workload.
  route:
    sales-pg: {mode: auto, federated_probability: 0}

# The transports the benchmark runs, one after another. A transport's entry overrides any of the
# knobs above for that transport only; {} means no override.
transports:
  graphql: {}
  pgwire:
    knobs:
      rows: {probability: 1, distribution: {kind: uniform, min: 100, max: 1000}}

load:
  mode: closed_loop
  steps: [1, 16, 64, 256]   # concurrent connections, one step after another
  window_s: 30              # seconds per step
  processes: half_cores     # load-generator processes: an integer, or half the client's cores
  profile_requests: 0
  idle_window_s: 0          # seconds of no load after the ramp; see the replication runs below

seed: 0

# The workload to size: its request rate and each transport's share of it. The knobs above
# describe its requests. A benchmark run does not read this section.
workload:
  rate_per_s: 1500
  transport_weights: {graphql: 0.7, pgwire: 0.3}
```

Das Vertragsformat ist in `setup_contract.py` und `contract_parse.py` definiert; ein ungültiger Vertrag wird mit einer Meldung abgelehnt, die das Feld nennt. Die Gewichte von `workload` müssen sich zu 1 summieren, und jeder darin genannte Transport muss einer sein, den der Vertrag ausführt.

Beschreiben Sie die Anfragen so, wie sie wirklich sind. Der Leitfaden dimensioniert genau die Anfragen, die dieser Vertrag erzeugt, denn die Dimensionierung zieht sie aus demselben Generator mit festem Seed, den auch ein Lauf verwendet.

## Ausführen {: #run-it }

### 1. Die Namen einmal auflösen {: #1-resolve-the-names-once }

Führen Sie den Baseline-Vertrag einmal aus. Der Lauf fragt das Deployment, wie jeder Transport Ihre Tabellen nennt, und schreibt `resolved-names.json` neben seine Ergebnisse.

```bash
../../../../.venv/bin/python3 run_benchmark.py --engine pg --optimistic \
  --setup acme.yaml --server-pid "$PROVISA_PID" --output-dir results/first
```

`--engine` nennt die Föderations-Engine, die Ihr Deployment ausführt (`duckdb`, `pg` oder `trino`). `--server-pid` ist die Prozess-ID des Servers; der Lauf liest die CPU-Zeit dieses Prozesses und seiner Kindprozesse (der Worker). Er liest den Prozess direkt und funktioniert daher nur, wenn der Lastgenerator auf dem Host des Servers läuft.

### Die CPU des Servers von einem anderen Host aus messen {: #measuring-the-servers-cpu-from-another-host }

Lassen Sie den Lastgenerator nach Möglichkeit auf einer eigenen Maschine laufen, damit er dem Server keine Kerne wegnimmt. Um die CPU des Servers von dort aus zu messen, starten Sie `server_cpu_agent.py` auf dem Host des Servers und übergeben dem Lauf seine URL anstelle von `--server-pid`:

```bash
# on the server's host, from demo/named/perf/bench
../../../../.venv/bin/python3 server_cpu_agent.py --pid "$PROVISA_PID" --listen 10.0.0.5:9555

# on the load generator's host
../../../../.venv/bin/python3 run_benchmark.py --engine pg --optimistic \
  --setup acme.yaml --server-cpu-url http://10.0.0.5:9555/ --output-dir results/first
```

Der Agent beantwortet genau eine Zahl, dieselbe, die `--server-pid` liest: `GET /` liefert `{"pid": ..., "cpu_seconds": ...}`, die kumulierten CPU-Sekunden des Serverprozesses und seiner Worker. Jeder andere Pfad antwortet mit 404, und jede andere Methode wird abgelehnt. Geben Sie einem Lauf entweder `--server-pid` oder `--server-cpu-url`.

`--listen` ist erforderlich, denn der Agent hat keine Standardadresse. Binden Sie ihn an eine private Adresse, die nur der Lastgenerator erreichen kann, und beenden Sie ihn (Strg+C), wenn die Läufe abgeschlossen sind.

### 2. Die Läufe planen {: #2-plan-the-runs }

```bash
../../../../.venv/bin/python3 sweeps.py plan --setup acme.yaml --out results/sizing \
  --resolved-names results/first/optimistic/resolved-names.json \
  --physical-cores 16 --shared-host yes \
  --workers 8,16,32 --request-threads 1,2,4 \
  --replication live,replica --ttl 300 \
  --engines pg,duckdb --engine-container pg=perf-engine-postgresql-1
```

- `--physical-cores`: die physischen Kerne des Servers. Hardware-Threads zählen nicht. Unter Linux zeigt `lscpu` Kerne pro Sockel und Sockel; multiplizieren Sie beides. Das Werkzeug rät diesen Wert nie.
- `--shared-host`: `yes`, wenn Ihre Quellen oder der Lastgenerator auf dem Host des Servers laufen. Sie konkurrieren dann mit Provisa um dessen Kerne, und der Leitfaden weist darauf hin.
- `--workers` und `--request-threads`: die Worker-Prozesse und die laufenden Anfragen pro Worker, die ausprobiert werden sollen. Geben Sie beide an oder keinen.
- `--replication` und `--ttl`: fügen für jede Quelle die Live- und Replikat-Läufe hinzu, wobei das Replikat alle `--ttl` Sekunden aktualisiert wird. Auch die quellenübergreifenden Join-Läufe, die aus Replikaten lesen, brauchen `--ttl`.
- `--engines`: die Föderations-Engines, die gemessen werden sollen, standardmäßig `pg`. Jeder Anfragelauf wird einmal pro Engine geplant; die Engine wird beim Start des Servers festgelegt, daher muss der Server für die Läufe jeder Engine mit ihr neu gestartet werden.
- `--engine-container`: `ENGINE=CONTAINER` für eine Engine, die als Server in einem eigenen Container läuft und deren CPU jeder Lauf dann meldet. Lassen Sie eine Engine weg, die innerhalb von Provisa läuft (DuckDB).

Der Plan schreibt einen Vertrag pro Lauf und eine `manifest.json`. Ein Lauf, den das Deployment nicht bedienen kann, etwa Joins über gRPC oder eine Tabelle, die ein Transport nicht bereitstellt, wird mit dem Grund im Manifest aufgeführt. Er wird nie stillschweigend verworfen.

Die Replikat-Läufe messen die Aktualisierungskosten des Replikats in einem Zeitfenster ohne Last. Setzen Sie `load.idle_window_s` in Ihrem Vertrag (zum Beispiel `120`), bevor Sie sie planen. Ohne diesen Wert lehnt der Bericht den Break-even mit `no idle.json` ab.

### 3. Jeden geplanten Vertrag ausführen {: #3-run-every-planned-contract }

Jeder Manifest-Eintrag nennt seine Vertragsdatei. Führen Sie jeden in `results/sizing/results/<run name>` aus:

```bash
../../../../.venv/bin/python3 run_benchmark.py --engine pg --optimistic \
  --setup results/sizing/graphql.sales-pg.filters.1.yaml \
  --resolved-names results/first/optimistic/resolved-names.json \
  --server-pid "$PROVISA_PID" --output-dir results/sizing/results/graphql.sales-pg.filters.1
```

Verwenden Sie von einem anderen Host aus `--server-cpu-url` anstelle von `--server-pid`. Ein Worker-Lauf startet den Server neu, daher ändert sich seine Prozess-ID. Starten Sie auch den Agenten mit der neuen `--pid` neu.

Fügen Sie `--apply-replication` zu jedem Lauf hinzu, dessen Manifest-Eintrag `"apply_replication": true` hat (die Replikationsläufe und die quellenübergreifenden Join-Läufe). Es setzt die Replikation, die der Vertrag des Laufs deklariert, und stellt sie danach wieder her.

Jeder Lauf trägt im Manifest ein `server_env`, und der Server muss damit laufen. Bei einem Anfragelauf ist das seine Engine, `{"PROVISA_ENGINE": "duckdb"}`; führen Sie alle Läufe einer Engine aus und starten Sie den Server dann mit der nächsten neu. Bei einem Worker-Lauf kommen seine Worker und die Obergrenze laufender Anfragen hinzu, zum Beispiel `{"PROVISA_WORKERS": "16", "PROVISA_REQUEST_THREADS": "2", "PROVISA_ENGINE": "pg"}`. `PROVISA_WORKERS` ist die Anzahl der Worker-Prozesse, und `PROVISA_REQUEST_THREADS` setzt `concurrency.request_threads`, die laufenden Anfragen, die jeder Worker gleichzeitig bearbeitet. Warten Sie, bis jeder Worker bedient (`/health` meldet `workers.ready` von `workers.expected`), bevor Sie den Lauf starten.

### 4. Den Bericht erstellen {: #4-build-the-report }

```bash
../../../../.venv/bin/python3 bench_report.py --root results/sizing --out results/sizing/report.json
```

`--tolerance` (Standard `0.05`) legt fest, wie nah eine Worker-Einstellung am besten gemessenen Durchsatz liegen muss, um als ausreichend zu gelten.

### 5. Den Leitfaden erzeugen {: #5-generate-the-guide }

```bash
../../../../.venv/bin/python3 sizing_guide.py --report results/sizing/report.json --out guide.md \
  --setup acme.yaml --resolved-names results/first/optimistic/resolved-names.json
```

Ohne `--setup` enthält der Leitfaden nur die Tuning-Abschnitte. Mit `--setup` dimensioniert der Leitfaden die `workload` des Vertrags mit der Engine, die `--engine` nennt (standardmäßig `pg`); eine Engine, die die Läufe nicht gemessen haben, wird abgelehnt.

## Den Leitfaden lesen {: #read-the-guide }

### Diese Last dimensionieren {: #sizing-this-workload }

Der Leitfaden beendet diesen Abschnitt mit einer Zeile, zum Beispiel: **12 physical cores, 24 worker processes, 2 in-flight requests per worker.** Darüber zeigt eine Tabelle jeden Transport und jede Quelle: den Anteil der Anfragen, die mittleren Felder, Filter, Zeilen und Joins, den Anteil der Cache-Treffer und die CPU, die eine Anfrage kostet.

Eine Anfrage kostet bei einem Fehlgriff das Kostenmodell bei den Mittelwerten der Last für Felder, Filter, Zeilen und Joins und bei einem Treffer die gemessenen Trefferkosten. Die Provisa-CPU eines Transports pro Sekunde, geteilt durch das, was ein physischer Kern leistet, ergibt seine physischen Kerne. Der Leitfaden addiert diese über die Transporte und rundet auf. Worker sind die Kerne mal die größte Worker-pro-Kern-Zahl, die einer der Transporte braucht. Die laufenden Anfragen pro Worker sind ebenso das Größte, was einer von ihnen braucht. Eine Einstellung bedient alle.

Das Werkzeug dimensioniert nichts, was es nicht gemessen hat. Ein Teil der Last, für den die Läufe kein Modell haben, stoppt die Dimensionierung mit einer Meldung, die ihn nennt:

- eine Engine, die die Läufe nicht gemessen haben
- ein Transport ohne Worker-Läufe
- eine Quelle ohne Kostenmodell auf diesem Transport
- einen Teil der Anfrage, den die Läufe nicht variiert haben (fügen Sie Läufe hinzu, die ihn variieren, und führen Sie erneut aus)
- ein Routing-Hinweis (`direct` oder `federated`) an einer Quelle
- eine andere Replikationseinstellung oder TTL als die gemessene
- Cache-Treffer, wenn die Läufe keine Cache-Zahlen haben

### Worker-Prozesse und laufende Anfragen {: #worker-processes-and-in-flight-requests }

Für jeden Transport zeigt der Leitfaden die wenigsten Worker, deren Spitzendurchsatz innerhalb der Toleranz des besten liegt. Bei dieser Worker-Zahl wählt er dann die wenigsten laufenden Anfragen pro Worker, die dasselbe leisten. Er zeigt diese Einstellung in zwei Formen: Worker pro physischem Kern und laufende Anfragen pro Worker. Mehr von beidem bringt keinen zusätzlichen Durchsatz. Weniger lässt Kerne ungenutzt. Die Tabelle nennt außerdem die Spitzenzahl an Anfragen pro Sekunde und ihre p99-Latenz. Jeder gemessene Punkt ist darunter aufgeführt.

Der Kapazitätsfaktor sind die Anfragen pro Sekunde, die ein physischer Kern leistet, mal die CPU, die eine Anfrage für sich allein kostet, geteilt durch 1000. Über 1 leistet der Kern mehr als die Anfragen eines Threads, wie es der Fall ist, wenn seine Hardware-Threads beide bedienen.

### Was eine Anfrage kostet {: #what-a-request-costs }

Für jede Engine, jeden Transport und jede Quelle nebeneinander: die Grundkosten einer ungecachten Anfrage, die Kosten, die jedes Feld, jeder Filter, jede Zeile und jeder Join hinzufügt, und wie gut das Modell zu den Messungen passt (R², 1 ist eine perfekte Anpassung). Ein quellenübergreifender Join hat drei Kosten, je nachdem, wie seine beiden Enden gelesen werden: beide live, beide aus Replikaten oder eines von jedem. Ein Strich bedeutet, dass die Läufe diesen Teil nicht variiert haben. Läuft die Engine als eigener Server, gibt eine zweite Tabelle die CPU der Engine auf dieselbe Weise an, sodass eine Anfrage, die die Engine bedient, etwa ein quellenübergreifender Join, dort ihre Engine-Zeit zeigt. Anhand dieser Zahlen sehen Sie, was eine Änderung Ihrer Anfragen kosten würde, bevor Sie sie vornehmen. Zwei Felder mehr in jeder Anfrage fügen zum Beispiel das Doppelte der Kosten pro Feld hinzu.

### Was die Funktionen von Provisa einer Abfrage hinzufügen {: #what-provisas-features-add-to-a-query }

#### Einmal pro Abfrageform bezahlt {: #paid-once-per-query-shape }

Provisa prüft und schreibt eine Anweisung um, bevor eine Quelle sie sieht. Es prüft die Tabellen und Spalten, die die Rolle lesen darf (Domänenreichweite, Scope, `visible_to`), setzt die Zeilenregeln und Maskierungen der Rolle in die Anweisung ein und expandiert Sichten und Metriken. Diese Ergebnisse werden aufbewahrt. Eine Wiederholung derselben Form überspringt die Arbeit.

Die Form ist die Anweisung mit jedem Literal ausgeblendet, sodass zwei Anweisungen, die sich nur in einem Wert unterscheiden, einen Eintrag teilen. Eine vorbereitete Anweisung behält ihre `$1`-Platzhalter und bindet Werte später, sodass jede ihrer Ausführungen den Eintrag wiederverwendet. Dasselbe gilt für das Blättern mit einem neuen Offset-Wert. Der Schlüssel trägt außerdem die Rolle, die Schemaversion und die Boot-Generation des Servers und, für das Validierungsergebnis, die Person. Der gesteuerte Plan, den eine Wiederholung wiederverwendet, ist dagegen nach Anweisungstext und Sitzungsvariablen verschlüsselt, binden Sie Werte also über Platzhalter.

Eine Änderung am Schema, an einer Zeilenregel, einer Maskierung oder einer Rolle verwirft die Einträge. Jede erhöht die Schemaversion. Ein aufbewahrter Plan verfällt außerdem, wenn ein Governance-Objekt ersetzt wird, aus dem er gebaut wurde, und wenn sich das Standard-Zeilenlimit oder der Sicherheitsmodus ändert.

Die Route, die Provisa wählt (direkt Ihre Quelle oder die Federation Engine), wird ebenfalls zwischengespeichert, pro Form, Rolle, Schemaversion, Boot-Generation und Replikatzustand, standardmäßig 60 Sekunden lang. Vier Fälle umgehen diesen Cache und entscheiden bei jedem Aufruf neu:

- die Anfrage trägt einen Routenhinweis;
- die Anweisung nennt eine API-gestützte Tabelle, weil sich der Cache- und Hot-Table-Zustand dieser Tabelle zwischen Aufrufen ändert;
- eine materialisierte Sicht beantwortet die Anweisung;
- die Anweisung liest den Katalog.

Das Abgleichen materialisierter Sichten gehört nicht zur Arbeit pro Form. Es läuft bei jedem Aufruf, weil es davon abhängt, ob die Sicht in diesem Moment aktuell ist.

#### Bei jeder Ausführung bezahlt, von der Datenbank {: #paid-on-every-execution-by-the-database }

Die Zeilenregeln und Maskierungen, die Provisa einsetzt, sind gewöhnliches SQL, das Ihre Quelle oder die Engine bei jeder Ausführung ausführt. Ihre Kosten hängen davon ab, wie die Regel geschrieben ist, was Provisa nicht wissen kann.

#### Sichten {: #views }

Eine Sicht wird während der Arbeit pro Form inline expandiert. Sie kostet etwa so viel wie dasselbe von Hand geschriebene SQL. Manche Datenbanken berechnen eine Sicht vorab; in Provisa ist das eine materialisierte Sicht, siehe unten. Sichere Sichten in manchen Warehouses blockieren Optimierungen am SQL darunter. Die expandierte Form tut das nicht.

#### Ob die Abfrage optimierbar bleibt {: #whether-the-query-stays-optimizable }

Provisa setzt die Zeilenregel der Rolle in das `WHERE` jedes `SELECT`, das die Tabelle liest, angehängt an die eigenen Bedingungen der Abfrage. Beide erreichen die Quelle als einfache Prädikate, sodass Filter so weit nach unten gereicht werden, wie ihr Text es erlaubt. Eine Maskierung ist anders. Provisa ersetzt die maskierte Spalte überall, wo die Anweisung sie nennt, durch den Maskierungsausdruck, auch in `WHERE`, `JOIN ON` und `GROUP BY`. Ein Filter oder Join auf einer maskierten Spalte vergleicht daher den Ausdruck, und ein Index auf der Spalte kann ihn nicht bedienen.

Provisa führt eine Anweisung nur dann direkt auf ihrer Quelle aus, wenn sie jede dieser Prüfungen der Reihe nach besteht. Die erste fehlgeschlagene Prüfung schickt die Anweisung an die Federation Engine, und der Grund der Route nennt sie:

| Prüfung | Schlägt fehl, wenn |
|-------|------------|
| eine Quelle | die Anweisung mehr als eine Quelle liest, außer sie teilen eine Datenbank und eine Anmeldung |
| Dialekt | der Dialekt der Quelle ein Konstrukt der Anweisung nicht schreiben kann, einschließlich JSON-Pfadzugriff und einer SQL-Ausdrucksfunktion, die er nicht schreiben kann |
| Zugriffspfad | der Quellentyp keinen direkten Treiber hat (MongoDB, Cassandra, Redis, Neo4j, JDBC, Lakehouse, Kafka und einige andere) |
| nicht erzwungen | eine Betreiber-Untergrenze eine Tabelle auf ein Replikat legt, die Anweisung gefakte Spalten liest, eine SQLite-Datei entfernt liegt oder die Anweisung anders beantworten würde als die Engine, oder einer der unten genannten Gründe zutrifft |
| vollständiger Datensatz | die Quelle einen Proxy hat und dieser den Lesevorgang nicht als vollständigen Datensatz der Tabelle planen kann |

„Nicht erzwungen“ schlägt auch fehl, wenn eine materialisierte Sicht die Anweisung beantwortet, wenn die Anweisung geladene Zeilen liest und wenn eine Quelle auf dem Knoten, der die Anfrage bedient, keine direkte Verbindung hat. Ein Hinweis `route=engine` schickt sie ohne die Prüfungen an die Engine. Ein Hinweis `route=direct` versucht sie und wird mit Begründung ignoriert, wenn eine fehlschlägt.

Auf der Engine-Route führt die Engine die Anweisung über Zeilen aus, die sie geladen hat oder über einen Connector liest. Die gemessenen Tabellen oben bepreisen einen quellenübergreifenden Join auf diese Weise.

In einem Fall wird abgelehnt, statt eine Quelle ganz zu lesen. Eine reine Live-Quelle (heute Qdrant) hat kein Replikat. Wenn die Engine eine Anweisung über eine solche beantwortet, liest sie den Teil dieser Tabelle live und übergibt die Zeilen. Der Teil besteht aus den Spalten der Tabelle, den Bedingungen, die nur diese Tabelle betreffen (darunter ihre Zeilenregeln), und einer Ähnlichkeitssortierung mit ihrem `LIMIT`, wenn die Tabelle in ihrem `SELECT` allein gelesen wird. Ein Teil ohne Bedingung und ohne Top-k würde die ganze Tabelle lesen, ein Replikat unter anderem Namen. Provisa lehnt ihn ab und nennt die Tabelle. Fügen Sie eine Bedingung auf der Tabelle hinzu oder ein `LIMIT` mit einer Ähnlichkeitssortierung.

#### Materialisierte Sichten {: #materialized-views }

Eine materialisierte Sicht hilft am meisten bei einer einfachen Abfrage über einen teuren Join. Je komplexer die Abfrage von vornherein ist oder je mehr Governance ihr hinzufügt, desto unwahrscheinlicher passt sie zu einer Sicht. Eine Abfrage, die nicht passt, liest die Basistabellen.

Provisa gleicht eine Sicht nach der Governance ab, auf der Anweisung, die bereits die Zeilenregeln und Maskierungen der Rolle trägt. Die eigenen Berechtigungen der Sicht werden nicht herangezogen. Eine Sicht bringt Geschwindigkeit, ohne zu ändern, was eine Rolle sieht.

Bei einer Join-Sicht wird eine Zeilenregel oder Maskierung auf einer Spalte, die die Sicht behält, auf die Spalte der Sicht übertragen. Eine auf einer Spalte, die die Sicht nicht behält, lässt die Anweisung auf den Basistabellen, sodass diese Rolle den vollen Preis zahlt, während eine andere Rolle die Sicht liest. Entwerfen Sie eine Sicht so, dass sie jede Spalte behält, auf die Ihre Zeilenregeln verweisen. Eine Antwort aus einer Sicht nimmt außerdem die Engine-Route, weil die Sicht dort gespeichert ist, wo die Engine sie liest.

Eine Aggregatsicht beantwortet nur eine exakte Neuaggregation. Die Abfrage liest eine Tabelle. Sie gruppiert nach einer Teilmenge der Gruppierungsspalten der Sicht und liest außerhalb ihrer Aggregate nur diese Spalten. Sie fragt nur nach Aggregaten, die die gespeicherten Measures der Sicht neu aggregieren: `SUM`, `COUNT`, `MIN`, `MAX` und `AVG`, wenn die Sicht sowohl die Summe als auch die Anzahl speichert. Eine Abfrage mit `AVG` über einer Sicht ohne gespeicherte Summe und Anzahl, mit `COUNT(DISTINCT ...)` oder mit einem Aggregat eines Aggregats wird aus den Basistabellen beantwortet.

#### Weitere Funktionen {: #other-features }

| Funktion | Was sie hinzufügt | Wo sie läuft | Wirkung auf das Routing |
|---------|--------------|---------------|-------------------|
| Fakes | ein berechneter Wert anstelle der Spalte | die bedienende Engine | erzwingt die Engine-Route |
| SQL-Ausdrucksfunktionen | die Vorlage der Funktion, vor der Governance in die Anweisung eingesetzt | wo immer die Anweisung läuft, sodass sie mit ihr nach unten gereicht wird | Engine-Route nur, wenn der Dialekt der Quelle sie nicht schreiben kann |
| JSON-Pfadspalten | eine Pfadextraktion | wo immer die Anweisung läuft | Engine-Route, wenn der Dialekt der Quelle keinen Pfadzugriff ausführen kann |
| Quellenübergreifende Joins | ein Join zweier Quellen | die Engine | Engine-Route; siehe die gemessenen Join-Tabellen oben |
| Ähnlichkeitssuche auf einer reinen Live-Quelle | eine Sortierung nach `cosine_similarity` mit einem `LIMIT` | die Quelle, für diese Anweisung | nötig, um die Ablehnung des Lesens der ganzen Tabelle zu vermeiden, wenn keine Bedingung greift |
| Antwort-Cache | eine Antwort, aufbewahrt von einer früheren Anfrage, die sich dafür entschieden hat | Provisa | beantwortet, bevor eine Route gewählt wird |
| Zeilenlimit | ein `LIMIT` beim Zeilenlimit der Rolle und eine Obergrenze für jede verschachtelte Liste | die Quelle oder Engine, mit dem Rest der Anweisung | keine |

### Das Opt-in für den Antwort-Cache {: #the-response-cache-opt-in }

Für jeden Transport und jede Quelle: die CPU eines Fehlgriffs, eines Treffers und was ein Treffer spart. Eine Anfrage wird nur dann aus dem Cache beantwortet, wenn sie sich dafür entscheidet und eine frühere Anfrage wiederholt; die Einsparung gilt also für wiederholte Anfragen. Aktivieren Sie das Opt-in für die wiederholten Anfragen.

### Live- oder Replikat-Lesezugriffe und die TTL {: #live-or-replica-reads-and-the-ttl }

Für jede Engine, jeden Transport und jede Quelle mit Replikationsläufen: die Kosten eines Live-Lesezugriffs, eines Replikat-Lesezugriffs, die CPU einer Aktualisierung, die TTL und die Break-even-Rate. Oberhalb der Break-even-Rate kostet ein Replikat weniger CPU als das Lesen live, gerechnet als Provisa, Quelle und Engine zusammen. Darunter lesen Sie live. Eine zweite Tabelle gibt dasselbe für quellenübergreifende Joins an, nach der Zahl der Joins in der Anfrage: beide Enden live gelesen gegenüber beiden Enden aus Replikaten, wobei die Aktualisierung jede Quelle zählt, die der Wechsel auf ein Replikat umgestellt hat.

Der Break-even ist die CPU der Aktualisierung pro Sekunde geteilt durch das, was ein Lesezugriff spart:

```text
break-even req/s = (refresh CPU s × 1000 / TTL s) / (live ms − replica ms)
```

Eine verdoppelte TTL halbiert die Break-even-Rate, und die Daten dürfen bis zu doppelt so alt sein. Wählen Sie die TTL danach, wie veraltet Ihre Benutzer die Daten akzeptieren können, und vergleichen Sie dann Ihre Anfragerate auf dieser Quelle mit dem Break-even bei dieser TTL.

Die Kosten eines Replikat-Lesezugriffs hängen vom Store und von seinen Indizes ab, die kurz nach jedem Landen aufgebaut werden. Messen Sie, nachdem die Indizes vorhanden sind, und führen Sie die Messung nach einem Wechsel des Stores erneut aus. [Replikate](replicas.md) behandelt die Wahl des Stores und die Aktualitätsstrategien.
