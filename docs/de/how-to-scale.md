# Provisa skalieren {: #how-to-scale-provisa }

Die Provisa-Konfiguration ist eine einzige Deklaration des Datenbestands im Unternehmen, und alle Provisa-Instanzen stimmen sich über sie ab. Jeder Prozess liest dasselbe Modell aus derselben Control Plane.

Um das Modell in der Produktion zu ändern, [deployen Sie die Änderung und starten](environments.md#changing-a-production-model) jeden Knoten neu, auch die Coordinators. Eine Änderung, die bei laufenden Knoten vorgenommen wird, [erreicht jeden von ihnen innerhalb des Weitergabeintervalls](environments.md#changing-the-model-of-a-running-server).

---

## Prozessmodi {: #process-modes }

Jeder Provisa-Prozess startet in einem von drei Modi. Der Modus wird beim Start gesetzt und gilt für die gesamte Laufzeit des Prozesses.

### `every` (der Standard) {: #every-the-default }

Ein Prozess im Modus `every` bedient Datenanfragen, erledigt Hintergrundarbeit und stellt die Admin-Oberfläche bereit. Ein Deployment mit einem einzigen Knoten führt einen `every`-Prozess aus.

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

Ein `query`-Prozess bedient Datenanfragen und stellt die Admin-Oberfläche bereit. Er erledigt keine Hintergrundarbeit.

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

Ein `coordinator`-Prozess erledigt Hintergrundarbeit und stellt die Admin-Oberfläche bereit. Datenanfragen, die unter `/data` oder über Arrow Flight eintreffen, werden mit HTTP 503 abgelehnt, bevor sie eine Route erreichen; die Ablehnung nennt den Transport und fordert den Aufrufer auf, einen `query`- oder `every`-Knoten zu verwenden.

```bash
provisa run --mode coordinator
```

---

## Skalierte Topologie {: #scaled-topology }

Beginnen Sie mit einem `every`-Prozess. Wenn die Abfragelast wächst, teilen Sie die Rollen auf.

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**Coordinator-Knoten.** Der Coordinator betreibt die Admin-Oberfläche, den Scheduler und die gesamte Hintergrundarbeit. Skalieren Sie ihn zuerst vertikal. Mit mehr CPU und Arbeitsspeicher bewältigt er mehr gleichzeitige Hintergrundjobs, bevor sich ein zweiter Knoten lohnt.

Hintergrundarbeit wird Job für Job beansprucht. Der Aufbau von Replikaten verwendet Advisory Locks auf Sitzungsebene in der Control Plane, begrenzt auf einen Aufbau pro Replikat und Region, mit Slot-Limits für Engine und Host. Die Aktualisierung von Sichten nimmt über ein atomares bedingtes UPDATE einen Lease pro Sicht. Da keiner der beiden Mechanismen einen globalen Leader braucht, beanspruchen weitere Coordinator-Knoten ohne zusätzliche Konfiguration parallel verschiedene Jobs. Wenn die Hintergrundlast für einen Coordinator zu groß wird, fügen Sie weitere hinzu.

**Query-Knoten.** Query-Knoten sind durch die CPU begrenzt. Jeder Knoten wendet die Governance auf eine Anfrage an und routet sie, kompiliert sie und kodiert Ergebniszeilen in Batches, während die Engine sie streamt. Bei großen Ergebnismengen verlagert die Kodierung die Kosten auf das Netzwerk. Der Arbeitsspeicher pro Anfrage bleibt begrenzt, weil Ergebnisse immer gestreamt werden. Skalieren Sie Query-Knoten über ihre Anzahl.

**Redis.** Alle Knoten einer Region teilen sich ein Redis. Jede über HTTP gesendete GraphQL-Liste läuft auf dem Weg zum Client hindurch, und gecachte Antworten bleiben darin, bis ihre TTL endet. Bemessen Sie seinen Arbeitsspeicher nach den größten Antworten, die Sie cachen möchten, und denen, die gleichzeitig gesendet werden. Skalieren Sie es vertikal, indem Sie auf einen größeren Knoten wechseln. Die Berechnung steht unter [Redis für große GraphQL-Antworten dimensionieren](configuration.md#size-redis-for-large-graphql-answers).

---

## Ein beschäftigter Worker-Prozess {: #a-busy-worker-process }

Ein Knoten kann mehrere Worker-Prozesse auf denselben Ports ausführen. Ein Supervisor fragt jeden etwa zweimal pro Sekunde, ob er antwortet. Einen Worker, der nicht rechtzeitig antwortet, beendet und ersetzt er, und alle Verbindungen dieses Workers gehen verloren.

Provisas eigene Starts warten 120 Sekunden: der Container aus `docker-compose.app.yml` und `start-ui-install.sh` mit gesetztem `PROVISA_WORKERS`. Der uvicorn-Standard von 5 Sekunden ist zu kurz, weil ein Worker nicht antworten kann, solange ein einzelner langer Schritt den Python-Interpreter belegt. Mit einer Graphprojektion von 3.000.000 Beziehungen im Speicher dauerte eine Garbage Collection 5,2 Sekunden.

Wenn Sie uvicorn selbst mit `--workers` starten, geben Sie dasselbe Limit an:

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

Ein hängender Worker wird weiterhin ersetzt, nach 120 Sekunden. Bis dahin warten seine Clients, und der Supervisor prüft keinen anderen Worker.

---

## Verbindungen zu einer Quelle {: #connections-to-a-source }

Jeder Worker-Prozess hält für jede Quelle einen eigenen Connection-Pool. Ein Pool öffnet höchstens `pool_max` Verbindungen, standardmäßig 10. Sind alle belegt, wartet die nächste Anfrage auf eine freie.

Eine Quelle kann also bis zu Worker-Prozesse × `pool_max` Verbindungen erhalten, gezählt über alle Knoten, die Datenanfragen bedienen. PostgreSQL nimmt standardmäßig 100 an und hält 3 davon für Superuser zurück. Bei der Standard-Poolgröße passen neun Worker-Prozesse (90 Verbindungen) unter dieses Limit, zehn nicht.

Diese Zählung gilt für eine Quelle. Zwei Quellen auf demselben Datenbankserver haben jeweils eigene Pools, und auch die eigenen Verbindungen der Föderations-Engine und jeder andere Client des Servers zählen gegen dasselbe Limit.

Bei mehr Workern tun Sie eines davon:

- **Senken Sie `pool_max` an der Quelle.** Teilen Sie die Verbindungen, die Sie Provisa geben können, durch die Anzahl der Worker-Prozesse. Bei 16 Workern und 80 verfügbaren Verbindungen setzen Sie `pool_max: 5`. Mehr Worker mit kleineren Pools können die Datenbank ebenso auslasten wie weniger Worker mit größeren.
- **Erhöhen Sie `max_connections` auf dem PostgreSQL-Server.** Das erfordert einen Neustart des Servers, und jede Verbindung belegt dort Arbeitsspeicher.
- **Schalten Sie PgBouncer vor die Quelle.** Setzen Sie `use_pgbouncer: true` und `pgbouncer_port`. Die Pools von Provisa verbinden sich dann mit PgBouncer, das eine kleinere Zahl von Serververbindungen unter ihnen aufteilt.

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

Eine Größe, die Sie an einer Quelle setzen, bleibt so, wie Sie sie gesetzt haben.

---

## Adressierung der Clients {: #client-addressing }

Im einfachsten Aufbau stehen die Query-Knoten hinter einem Load Balancer unter einer Adresse. Alle Clients verwenden sie.

Ein Knoten oder Pool mit eigener Adresse funktioniert neben dem gemeinsamen Pool. Geben Sie ihm einen DNS-Namen und richten Sie bestimmte Clients direkt darauf. Auch mehrere Pools mit jeweils eigener Adresse sind möglich. Weitere Pools bringen mehr Kapazität und mehr Flexibilität bei der Adressierung. Die Trennung von Workloads ist Aufgabe der Regionen, die als Nächstes beschrieben werden.

Der Coordinator antwortet auf HTTP unter seiner eigenen Adresse. Richten Sie den Verkehr der Admin-Oberfläche dorthin, um ihn vom Query-Pool fernzuhalten.

---

## Trennung von Workloads: Regionen {: #workload-separation-regions }

Eine Region ist eine Instanz von Provisa mit einer eigenen Engine und einer eigenen Adresse, die dasselbe Modell und dieselbe Control Plane nutzt wie jede andere Region.

Deklarieren Sie eine Region `provisioning`, um den Aufbau von Replikaten und die Aktualisierung von Sichten zu isolieren. Geben Sie ihr eine große Engine und eine eigene Adresse. Die Bereitstellungsarbeit läuft als Hintergrundarbeit der Coordinators in dieser Region; andere Knoten in dieser Region beanspruchen Aufbauten und Aktualisierungen unabhängig voneinander.

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

Die Konfiguration der Organisation wählt ihre Regionen aus und weist jeder eine Store-Konfiguration zu: Engine, Replikatspeicher, Cache, State Store und Anfrageprotokoll. Eine Tabelle kann an eine Region gebunden werden; eine Tabelle ohne Bindung kann in jeder Region repliziert werden.

Aus Sicht der Benutzer ist `provisioning.provisa.example.com` nur eine Adresse. Das Deployment benennt sie so, wie es zur Sprache des Teams passt; es könnte auch `refresh.internal` oder `etl.provisa.example.com` sein.

Für die Isolation innerhalb der Engine gelten, wenn Trino die Engine ist, die Ressourcengruppen von Trino pro Organisation. Die Konfiguration steht unter [Deployment](deployment.md#kubernetes-helm).

---

## Zusammenfassung der Dimensionierung {: #sizing-summary }

| Knotentyp | Skalieren über | Dimensionieren nach |
|---|---|---|
| Query-Knoten | Anzahl | CPU (Netzwerk bei großen Ergebnissen) |
| Föderations-Engine | — | Arbeitsspeicher |
| Quelldatenbank | `pool_max` pro Quelle | Worker-Prozesse × `pool_max`, unter dem Verbindungslimit des Servers |
| Redis | Größerer Knoten | Arbeitsspeicher (gecachte GraphQL-Antworten plus die gerade gesendeten) |
| Coordinator-Knoten | Anzahl (Jobs werden einzeln beansprucht) | Umfang der Hintergrundjobs |
