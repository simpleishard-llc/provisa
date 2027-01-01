# Regionen {: #regions }

Eine Region ist eine logische Definition und ein daran gebundener Cluster. Der Cluster hat seine eigene Engine und seine eigenen Speicher; die Definition sagt, wofür die Region da ist.

Quellen, Tabellen, Beziehungen, Rollen, Zeilen- und Spaltenregeln, Views und Aktualitätseinstellungen werden einmal deklariert und sind in jeder Region dieselben. Engine und Speicher gibt es pro Region.

Die Region-Zuordnung weist eine Tabelle einem bestimmten Cluster zu. Ihr Replikat wird dort aufgebaut und aktualisiert, und Lesezugriffe aus anderen Regionen gehen über dieses Replikat. Die Zeilen- und Spaltenregeln, die Sie schreiben, entscheiden, was Lesende in anderen Regionen sehen dürfen.

## Eine Region ist eine Engine mit ihren Speichern an einem Ort {: #a-region-is-an-engine-and-its-stores-in-a-place }

Jede Region bewahrt ihre Daten in sechs Speicherrollen auf.

| Speicher | Was er enthält |
| --- | --- |
| `engine` | Die Föderations-Engine, die in dieser Region Anweisungen ausführt |
| `replicas` | Replikate der hier zugeordneten Tabellen und der nicht zugeordneten Tabellen, die diese Region kopiert |
| `views` | Die Kopien materialisierter Views in dieser Region |
| `cache` | Gecachte Antworten |
| `state` | Build- und Aktualisierungsstatus |
| `record` | Der Datensatz jeder hier bedienten Anfrage |

Eine Änderung am Modell erreicht jede Region über denselben Stempel. Jede Region gleicht sich dann nach ihrem eigenen Zeitplan daran an.

## Regionen deklarieren und zuweisen {: #declaring-and-assigning-regions }

**Plattformregionen** deklariert der Plattform-Admin auf der Seite Platform. Jede Region hat eine `id`, eine `description`, einen oder mehrere `purposes` und optional eine Liste `data_addresses` für die Auswahl des Datenknotens in der UI (siehe unten). Die ID besteht aus Kleinbuchstaben und hat bis zu 40 Zeichen. Beschreibung und Zwecke erscheinen überall, wo die Region aufgeführt wird, in der UI und in Fehlermeldungen.

Fünf Zwecke beschreiben, warum eine Region existiert:

| Zweck | Bedeutung |
| --- | --- |
| `residency` | Daten müssen in einer bestimmten Rechtsordnung bleiben |
| `workload` | Trennt eine Kategorie von Arbeitslast von anderen |
| `latency` | Nahe bei Nutzern oder Quellen platziert, für kürzere Antwortzeiten |
| `resilience` | Ein Ausweich- oder Wiederherstellungsort |
| `dedicated` | Infrastruktur, die einer Organisation für ihre eigene Souveränität vorbehalten ist |

Beschreiben Sie mit diesen Werten, wofür jede Region da ist. Der Unterschied liegt in den Zeilen- und Spaltenregeln, die Sie schreiben; Regionen mit `residency` und `workload` werden identisch geroutet und speichern identisch.

**Org-Regionen** vergibt der Plattform-Admin, ebenfalls auf der Seite Platform. Der Plattform-Admin gewährt einer Organisation eine oder mehrere Plattformregionen und legt für jede Rolle in jeder gewährten Region den Speicher fest. Jede neue Organisation erhält eine Standardzuteilung, sodass eine Self-Service-Organisation ohne manuelle Einrichtung mit einer funktionierenden Region beginnt.

Der Org-Admin sieht seine Regionen und deren Speicher schreibgeschützt unter **Admin > Regions**. Innerhalb dieser gewährten Regionen kann der Org-Admin festlegen, wo Tabellen und Quellen zugeordnet sind, und `data_residency`-Freigaben auf Rollen sowie die Standardregion für neu registrierte Objekte konfigurieren.

Ein Knoten startet in einer Region mit `provisa run --region <id>` und bedient diese Region für jede Organisation, die sie nutzt. Sind Regionen deklariert, verweigert ein ohne `--region` gestarteter Knoten den Start und gibt die verfügbaren Regions-IDs aus.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
    - id: us
      description: "US operations cluster, Virginia"
      purposes: [workload, latency]

stores:
  - { id: eu_engine, url: "${secret:eu-trino-url}", kind: trino }
  - { id: us_engine, url: "${secret:us-trino-url}", kind: trino }
  - { id: eu_data,   url: "${secret:eu-pg-url}" }
  - { id: us_data,   url: "${secret:us-pg-url}" }
  - { id: eu_cache,  url: "${secret:eu-redis-url}" }
  - { id: us_cache,  url: "${secret:us-redis-url}" }

regions:
  - { id: eu, engine: eu_engine, replicas: eu_data, views: eu_data, cache: eu_cache, state: eu_data, record: eu_data }
  - { id: us, engine: us_engine, replicas: us_data, views: us_data, cache: us_cache, state: us_data, record: us_data }
```

Passen die Regionen nicht zusammen, wird die Konfiguration beim Laden abgelehnt und das Problem genannt. Eine Region muss für jede Rolle einen deklarierten Speicher nennen. Ihre `replicas` und `views` müssen derselbe Speicher sein, und ihr Engine-Speicher muss eine Engine-`kind` nennen. Bei mehr als einer Plattformregion wird eine eingebettete ClickHouse-Engine abgelehnt, weil die anderen Regionen sie nicht erreichen können.

Mehrere Regionen können dieselbe Datenbank oder denselben Objektspeicher teilen. Jedes Schema und jeder Schlüssel, den eine Region aufbewahrt, trägt die Region, sodass Speicher nicht kollidieren.

Ein Deployment, das keine Regionen deklariert, hat eine implizite Region und zeigt Regionen nirgends an. In der UI erscheint kein Regionsfeld, und kein `--region`-Flag ist nötig. Eine Konfiguration, die eine Region nennt, wird abgelehnt.

**In einer Demo-Sandbox** ist die Seite Platform sichtbar und schreibgeschützt, mit einem Hinweis, dass Regionen dort nicht geändert werden können. Öffnen Sie sie vor den Residenzabfragen, um zu sehen, wie Regionen definiert sind.

## Admin > Federation {: #admin-federation }

Nutzt eine Organisation Regionen, zeigt **Admin > Federation** einen Reiter pro Region. Jeder Reiter ist das Engine-Konfigurationsformular für den Engine-Speicher dieser Region. Ohne Regionen hat die Seite keine Reiter und bearbeitet wie bisher die eine Engine.

## Wohin die Admin-UI eines Koordinators Datenanfragen sendet {: #where-a-coordinators-admin-ui-sends-data-requests }

Ein mit `provisa run --mode coordinator` gestarteter Knoten liefert die Admin-UI aus, aber keine Datenanfragen. Eine von ihm ausgelieferte UI sendet daher jede Datenanfrage (alles unter `/data`) an einen Datenknoten, den Sie wählen, mit Ihrer Anmeldung. Wählen Sie ihn unter **Data node** in der Navigationsleiste. Das Menü listet die Adressen, die der Koordinator für die Region der Organisation anbietet, und Sie können stattdessen eine andere `http`- oder `https`-Adresse eingeben. Ihre Wahl wird in diesem Browser für die Organisation gespeichert. Eine von einem `every`-Knoten ausgelieferte UI, dem Standardmodus, sendet Datenanfragen an ihre eigene Adresse und zeigt kein Menü **Data node**.

Führen Sie die anzubietenden Adressen an jeder Plattformregion als `data_addresses` auf. Jede ist eine absolute `http`- oder `https`-URL ohne Query-String, etwa ein Load Balancer oder die Adresse eines einzelnen Knotens.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
      data_addresses:
        - "https://data.eu.provisa.example"
        - "https://eu-node-2.provisa.example:8001"
```

Eine Region ohne deklarierte Adressen bietet stattdessen ihre registrierten aktiven `query`- und `every`-Knoten an. Jeder Knoten wird unter seiner `PROVISA_NODE_URL` aufgeführt; Knoten ohne eine solche werden nicht angeboten. In einem Deployment ohne deklarierte Regionen bietet der Koordinator seine eigenen Knoten auf dieselbe Weise an.

Datenanfragen gehen dann von einer Adresse zu einer anderen. Ein Datenknoten beantwortet den Cross-Origin-Preflight des Browsers, bevor er die Anmeldung prüft, und seine Ablehnungen bleiben über Origins hinweg lesbar.

## Region-Zuordnung: eine Tabelle nennt ihre Heimat {: #region-homing-a-table-names-its-home }

Eine Tabelle kann eine der Regionen ihrer Organisation als Heimat nennen. Nur die Heimatregion baut und aktualisiert das Replikat der Tabelle, und nur sie darf die Tabelle hot halten. Aus jeder anderen Region gehen Lesezugriffe an das Replikat der Heimatregion unter der Speicheradresse, die das Modell nennt. Die Zeilen- und Spaltenregeln der Lesenden gehen in diese Anweisung ein; gefiltert wird in der Heimatregion, und nur das, was die Lesenden sehen dürfen, überquert die Grenze.

```yaml
tables:
  - source_id: eu-shop
    schema_name: public
    table_name: customers
    region: eu
```

Daraus folgt einiges:

- Keine andere Region liest die Quelle der Tabelle; sie lesen nur das Replikat der Heimat. Quellen, die repliziert werden, um sie vor Last zu schützen, bleiben geschützt.
- Ist das Replikat nicht aufgebaut oder die Heimatregion nicht erreichbar, wird die Anfrage abgelehnt und die Heimatregion genannt. Nur das Replikat der Heimatregion kann den Lesezugriff beantworten.
- Eine zugeordnete Tabelle mit `replicate` Never wird von jeder Region live aus ihrer Quelle gelesen, wie jede nicht replizierte Tabelle.
- Der Hot-Zähler einer Tabelle ist nur der Verkehr ihrer Heimatregion.
- Auch eine materialisierte View kann eine Region nennen. Sie wird dann nur dort aufgebaut, und jede andere Region liest diese Kopie auf dieselbe Weise.

Um das Replikat einer anderen Region zu lesen, muss die Engine der Region `duckdb`, `motherduck`, `pg`, `trino` oder `trino-byo` sein. Der `replicas`-Speicher der Heimatregion muss ein PostgreSQL-Server sein. Die Konfiguration nennt beides, wenn es nicht passt.

Eine Quelle kann einen Regionsnamen tragen. Diese Region füllt das Formular vor, wenn Sie eine neue Tabelle registrieren, und mehr tut sie nicht. Eine spätere Änderung verschiebt keine bestehende Tabelle.

## Nicht zugeordnete Tabellen werden dort kopiert, wo sie gelesen werden {: #unhomed-tables-are-copied-where-they-are-read }

Eine Tabelle, die keine Region nennt, darf in jede Region kopiert werden. Wenn ihre `replicate`-Einstellung eine Kopie verlangt, baut die Region, mit der sich der Lesende verbunden hat, eine in ihrem eigenen Speicher auf. Für materialisierte Views, die keine Region nennen, baut jede Region ihre eigene Kopie in ihrem View-Speicher auf.

Jede Region baut materialisierte Views als Administrator der Organisation, der in dieser Region handelt. Die Kopie jeder Region enthält also nur, was ein Administrator dort sehen darf.

## Wozu Regionen dienen {: #why-use-regions }

### Leistung {: #performance }

Deklarieren Sie für die Leistung keine regionsübergreifenden Regeln. Das Modell ist dasselbe wie für eine einzige Region; die Region-Zuordnung entscheidet, wo gearbeitet wird.

- **Latenz.** Lesende verbinden sich mit der Region in ihrer Nähe; deren Engine und lokale Kopien antworten schnell.
- **Aktualität.** Eine Tabelle, die dort zugeordnet ist, wo sie sich ändert, wird dort aktualisiert, nahe an ihrer Quelle.
- **Eignung der Engine.** Jede Region betreibt ihre eigene Engine. Passen Sie sie ihrem Rechenzentrum und Hardwareprofil an.
- **Skalierung.** Zwei identische Regionen in verschiedenen Rechenzentren, ohne zugeordnete Tabellen, bedienen jeweils die nächstgelegenen Nutzer und teilen sich die Last.

**Beispiel: zwei identische Regionen.** Deklarieren Sie `east` in US-East-1 und `west` in US-West-2, beide mit Trino über Objektspeicher. Jede Region bedient die Lesenden in ihrer Nähe. Sie baut ihre eigenen Kopien auf und cacht deren Antworten. Es gibt einen Aktualisierungszeitplan; beide Regionen beginnen danach zu aktualisieren, doch ihre Engines werden womöglich nicht gleichzeitig fertig. Zu einem gegebenen Zeitpunkt ist nicht garantiert, dass beide im selben Zustand sind; ein Lesender, der von einer Region in die andere wechselt, kann Daten anderer Aktualität sehen. Das Umschalten zwischen Regionen ist Aufgabe des Load Balancers.

### Kosten {: #cost }

Auch Kostenregionen tragen keine regionsübergreifenden Regeln. Betreiben Sie eine Region vor Ort für die Tabellen und Lesenden, die dort sind, und eine andere in der Cloud für den Rest. Oder betreiben Sie in einer Region eine große Engine für gelegentliche schwere Arbeit und in einer anderen eine kleine für alltägliche Lesezugriffe; Lesende wählen über die Datenadresse, mit der sie sich verbinden. Eine große Tabelle einer Region zuzuordnen, erspart es, sie überallhin zu kopieren. Lesende in anderen Regionen erhalten nur ihre gefilterten Zeilen aus dem Replikat der Heimat.

### Souveränität {: #sovereignty }

Souveränitätsregionen tragen regionsübergreifende Regeln. Eine Tochtergesellschaft ordnet ihre Tabellen ihrer eigenen Region zu und lässt sie auf ihrer eigenen Infrastruktur verarbeiten und speichern. Was der Rest der Gruppe liest, steuern gewöhnliche Zeilen- und Spaltenregeln, geschrieben auf Attribute, die sagen, wo sich der Lesende oder der arbeitende Knoten befindet.

`current_setting('provisa.region')` ist die Region des Knotens, der die Anfrage beantwortet, wenn die Plattform Regionen deklariert. Ein Zeilenfilter darauf hält die Zeilen einer Region in dieser Region.

Das Attribut `region` eines Mitglieds lässt es die abgeleiteten Rollen `region` und `region__<value>` halten. Ein Masken- oder Freigabeeintrag kann `analyst+region__eu` verlangen. Die eigene Hintergrundarbeit eines Knotens trägt seine Region auf dieselbe Weise. Siehe [Rollen: gewährt, abgeleitet und meta](security.md#roles-granted-derived-and-meta).

Bei einer zugeordneten Tabelle werden personenbezogene Daten in der Heimatregion gespeichert und verarbeitet, und ein Lesender anderswo erhält nur, was seine Regeln erlauben, gefiltert in der Heimat. Bei einer nicht zugeordneten View enthält die Kopie jeder Region, was ein Administrator in dieser Region sehen darf. Die Kopien können sich unterscheiden. Daten, die in einer Rechtsordnung erlaubt sind, dürfen in einer anderen womöglich nicht gehalten werden; die Kopie einer Aggregat-View in der EU-Region kann zu Recht andere Zahlen liefern als die der US-Region.

## Wer eine Tabelle zuordnen darf {: #who-may-home-a-table }

Die Heimatregion eines registrierten Objekts zu ändern, erfordert das Recht `data_residency` zusätzlich zum Besitz des Objekts über seine Domäne. Die Freigabe listet die Regionen der Organisation, für die sie gilt, und ob sie auch "keine Region" abdeckt. Ein Umzug zwischen zwei bestimmten Regionen braucht eine Freigabe, die beide abdeckt, und eine Speicherung außerhalb der Freigabe wird abgelehnt und der nicht abgedeckte Wert genannt.

Das Recht existiert nur, wenn die Plattform Regionen deklariert. Wer alles andere am Objekt bearbeiten darf, entscheidet weiterhin der Domänenbesitz. Eine Region verleiht kein eigenes Recht; eine Organisation, die die Tabellen einer Region von deren Leuten verwalten lassen will, gibt ihnen eigene Domänen.

Sie können eine Tabelle oder View auch auf **Entwurf** setzen. Ein Entwurf ist außer Betrieb und wird keinem Leser angeboten. Eine über den Admin registrierte Tabelle beginnt als Entwurf. Die Vorschau läuft in der zugeordneten Region der Tabelle. Tabellen ohne Region werden dort in der Vorschau gezeigt, wo der Steward ist. Die Kopie, die diese Vorschau landet, bleibt in dieser Region, bereit für die Freigabe der Tabelle. Ändert sich die Region einer Tabelle, wird jede Kopie, die eine andere Region vor der Änderung aufgebaut hat, stillgelegt und gelöscht. Der Entwurf gibt einem Umzug zwischen Regionen eine saubere Lücke. Die Seite der ersten Region setzt sie auf Entwurf. Der Halter der zweiten Region übernimmt sie, indem er seine Region setzt, und dazwischen wird die Tabelle nirgends bereitgestellt.

Siehe auch die [Demo mit zwei Regionen](regions-demo.md).
