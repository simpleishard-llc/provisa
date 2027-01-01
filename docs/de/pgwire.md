# Provisa-pgwire-Server

Provisa stellt einen Endpunkt für das PostgreSQL-Wire-Protokoll (pgwire) bereit. Jedes Werkzeug, das das PostgreSQL-Client-Protokoll spricht, etwa psycopg2, asyncpg, DBeaver, Tableau oder JDBC, kann sich verbinden und Provisa-Daten über dieselbe Governance-Pipeline abfragen, die auch die HTTP-API steuert.

Abfragen durchlaufen den vollständigen Governance-Stack: Durchsetzung der Sicherheit auf Zeilenebene, Maskierungsregeln, Beziehungsschutz, Domänenzugriffsprüfungen. Die pgwire-Schnittstelle ist kein Umgehungsweg.

---

## Verbindungsdetails {: #connection-details }

Der Server startet, wenn `PROVISA_PGWIRE_PORT` auf eine Ganzzahl ungleich null gesetzt ist. Standardmäßig ist er deaktiviert.

```yaml
Host: 0.0.0.0  (all interfaces)
Port: $PROVISA_PGWIRE_PORT
```

**TLS.** Setzen Sie `PROVISA_PGWIRE_CERT` und `PROVISA_PGWIRE_KEY` auf die Pfade eines PEM-Zertifikats und -Schlüssels. Sind beide vorhanden, verpackt der Server eingehende Verbindungen in TLS. Fehlen sie, ist TLS deaktiviert, und der Server antwortet auf SSL-Verhandlungsanfragen mit `N`.

**Gemeldete Serverversion.** Clients sehen `14.0.provisa`. Tools, die Funktionen anhand der Versionsnummer freischalten, verhalten sich möglicherweise so, als wären sie mit PostgreSQL 14 verbunden.

---

## Authentifizierung {: #authentication }

Das Startup-Paket führt einen Benutzernamen und ein einzelnes Geheimnisfeld mit, aber kein Schema, das angibt, was dieses Geheimnis ist. Provisa entscheidet anhand des Geheimnisses selbst, sodass ein Client außer `user` und `password` keine weitere Konfiguration benötigt:

| Das Geheimnis ist | Erkannt an | Wird aufgelöst zu |
| --------------- | --------------- | ------------- |
| Ein Personal Access Token | seinem Präfix `provisa_pat_` | Eigentümer und Rolle des Tokens |
| Ein OIDC-/Provider-Bearer-Token | daran, dass der konfigurierte Provider ein Token-Provider ist | die Identität, die das Token behauptet |
| Ein Passwort | allem anderen | das Konto im konfigurierten Provider (`basic` oder `simple`) |

Die Entscheidung fällt einmal. Ein Credential, das der gewählte Validator ablehnt, wird nicht erneut gegen einen anderen geprüft. Eine Ablehnung führt also zu keinem zweiten Versuch.

Der Trust-Modus (`provider: none` oder inaktive Auth-Middleware) ist die Ausnahme. Der Benutzername wird direkt als `role_id` verwendet und das Geheimnis wird ignoriert. Verwenden Sie ihn nicht über eine unverschlüsselte Verbindung.

**SCRAM-SHA-256.** Unter `provider: basic` mit `auth.scram: true` kündigt der Server SASL (Authentifizierungscode 10) mit `SCRAM-SHA-256` an, und das Passwort wird bewiesen statt gesendet. `SCRAM-SHA-256-PLUS` wird nicht angeboten. Einem Benutzer, für den noch kein Verifier geschrieben wurde (Verifier lassen sich nicht aus bcrypt-Hashes ableiten), antwortet der Server mit einem Schein-Austausch, damit auf der Leitung nicht erkennbar wird, wer bereits migriert ist; dieser Benutzer authentifiziert sich per Klartextpasswort über TLS, bis seine nächste Passworteingabe einen Verifier schreibt. Ist `auth.scram` aus, verwendet der Server den PG-Auth-Typ 3 (Klartextpasswort). MD5 wird in keinem der beiden Fälle unterstützt.

**Client-Zertifikate.** Setzen Sie `PROVISA_MTLS_CLIENT_CA`, und der Server prüft während des Handshakes ein Client-Zertifikat, bevor irgendein Credential betrachtet wird. Mit `PROVISA_MTLS_BIND_PRINCIPAL` muss der Common Name des Zertifikats dem `user` entsprechen, als den sich die Verbindung anschließend authentifiziert. Siehe [Konfiguration](configuration.md#mutual-tls).

**Fehlversuche werden gezählt.** Fünf Fehlschläge in fünf Minuten sperren das Konto für fünfzehn Minuten. Der Zähler wird mit HTTP und Bolt geteilt, eine Sperre auf einer Oberfläche gilt also auf allen.

**Auswahl einer Organisation.** In einem Multi-Org-Deployment verbinden Sie sich mit `<org>.<your-domain>`, und pgwire liest die Organisation aus dem Hostnamen im TLS-ClientHello, so wie HTTP sie aus dem `Host`-Header liest. Der Hostname fordert eine Organisation an; er gewährt sie nicht, und ein Principal ohne Mitgliedschaft dort wird abgewiesen. Eine Verbindung über eine IP-Adresse fordert keine Organisation an.

---

## Was funktioniert {: #what-works }

### SELECT

Alle SELECT-Anweisungen durchlaufen die Governance-Pipeline (`_pipeline.py`). Die Pipeline:

1. Schreibt semantisches SQL in physisches SQL um (`rewrite_semantic_to_physical`)
2. Wendet Governance an (Sicherheit auf Zeilenebene, Maskierung, Domänenzugriff)
3. Validiert gegen das registrierte Schema
4. Routet zu Trino oder direkt zum Quellen-Pool

Einfache Abfragen mit mehreren Anweisungen werden unterstützt. Durch Semikolon getrennte Anweisungen werden aufgeteilt und der Reihe nach ausgeführt.

Parametrisierte Abfragen (`$1`, `$2`, ...) werden sowohl im Simple-Query- als auch im Extended-Query-Modus (Bind/Execute) unterstützt. Die Werte bleiben bis zur Engine oder Quelle gebunden (siehe [Einschränkungen](#caveats-and-constraints)).

`SELECT * FROM fn(args)` und `SELECT fn(args)`, wobei `fn` eine registrierte, nachverfolgte Funktion benennt, werden vor der Governance-Pipeline abgefangen und über den einen governance-gesteuerten Executor (`invoke_tracked_function`) geroutet. Das Ergebnis ist eine typisierte Zeilenmenge, identisch zu dem, was jede andere Oberfläche für diesen Befehl liefert. Die Befehlszuweisung (`visible_to`), das Recht `write` für Mutationen und die Governance-Regeln werden innerhalb des Executors durchgesetzt.

### Cursor (DECLARE / FETCH / MOVE / CLOSE) {: #cursors-declare-fetch-move-close }

Provisa verarbeitet textuelle SQL-Cursor-Syntax über das Simple-Query-Protokoll. Clients, die `DECLARE`/`FETCH`/`MOVE`/`CLOSE` als gewöhnliche SQL-Anweisungen senden, bekommen echtes serverseitiges Streaming, ohne Protokollfehler und ohne das ganze Ergebnis im Client-Speicher.

**Das ist etwas anderes als Portal-basiertes Streaming.** Das Extended-Query-Protokoll (Bind/Execute mit einem Zeilenlimit-Feld) ist ein anderer Mechanismus auf dem Wire-Protokoll. asyncpg und die meisten modernen PostgreSQL-Treiber nutzen es automatisch, ganz ohne Cursor-SQL. Wenn Ihr Treiber bereits Portale verwendet, brauchen Sie diese Syntax nicht. `DECLARE CURSOR` ist für Clients gedacht, die Cursor-SQL wörtlich senden: die benannten/serverseitigen Cursor von psycopg2 (`conn.cursor(name="...")`), bestimmte BI-Tools und einige ältere JDBC-Treiber.

**DECLARE**

```sql
DECLARE c1 CURSOR FOR SELECT id, amount FROM orders WHERE region = 'us-west';
DECLARE c2 SCROLL CURSOR FOR SELECT * FROM events ORDER BY ts;
DECLARE "CaseSensitive" NO SCROLL CURSOR FOR SELECT * FROM large_table;
```

Das innere SELECT läuft durch die normale gesteuerte Pipeline von Provisa, mit denselben RLS-Regeln, derselben Maskierung und denselben Domänenzugriffsprüfungen wie jedes eigenständige SELECT. Einen Cursor zu deklarieren, umgeht die Governance nicht.

Das Schlüsselwort `SCROLL` bestimmt sowohl, welche Navigation erlaubt ist, als auch, wie viel Speicher der Cursor belegt:

| Deklaration | Rückwärtsnavigation | Speicherbedarf |
|---|---|---|
| `DECLARE c CURSOR FOR ...` (Standard) | Nicht erlaubt | Begrenzt auf einen FETCH-Batch |
| `DECLARE c NO SCROLL CURSOR FOR ...` | Nicht erlaubt | Begrenzt auf einen FETCH-Batch |
| `DECLARE c SCROLL CURSOR FOR ...` | Erlaubt | Vollständiges Ergebnis im Python-Speicher gepuffert |

Steht weder `SCROLL` noch `NO SCROLL`, ist der Standard `NO SCROLL`, wie PostgreSQLs eigener Standard. Ein `NO SCROLL`-Cursor entfernt verbrauchte Zeilen nach jedem Vorwärtsschritt aus seinem internen Puffer, sodass ein `FETCH FORWARD`-Durchlauf durch ein großes Ergebnis nie mehr als ungefähr einen Batch auf einmal im Python-Speicher hält. Ein `SCROLL`-Cursor behält jede Zeile, die er je geholt hat. Das ist der Preis für `FETCH BACKWARD`, `ABSOLUTE`, `FIRST` und `LAST`. Bevor Sie einen `SCROLL`-Cursor über ein großes Ergebnis deklarieren, planen Sie die volle Ergebnisgröße als Python-Heap ein.

Wird ein bereits offener Cursorname erneut deklariert, wird zuerst der vorherige Cursor geschlossen. `WITH HOLD` und `WITHOUT HOLD` werden in der Syntax akzeptiert; siehe Cursor-Lebensdauer unten.

**FETCH und MOVE**

```sql
FETCH 100 FROM c1            -- next 100 rows
FETCH FORWARD 100 FROM c1    -- same
FETCH ALL FROM c1            -- all remaining rows
FETCH BACKWARD 10 FROM c1    -- previous 10 rows (SCROLL cursors only)
FETCH ABSOLUTE 50 FROM c1    -- the row at absolute position 50 (SCROLL cursors only)
FETCH RELATIVE -5 FROM c1    -- 5 positions back (SCROLL cursors only)
FETCH FIRST FROM c1          -- row 1 (SCROLL cursors only)
FETCH LAST FROM c1           -- the final row (SCROLL cursors only)
MOVE 100 FROM c1             -- advance position without returning rows
```

`FETCH` liefert Zeilen und sendet den Command-Tag `FETCH <n>`, wobei `n` die tatsächlich gelieferte Anzahl ist, die kleiner als angefordert sein kann, wenn der Cursor das Ende erreicht. `MOVE` rückt die Position vor, ohne Zeilen zu liefern, und sendet `MOVE <n>`.

`FROM` und `IN` sind als Einleitung des Cursornamens austauschbar. Cursornamen ohne Anführungszeichen werden in Kleinbuchstaben umgewandelt; Namen in Anführungszeichen (`"CaseSensitive"`) behalten ihre Schreibweise.

Rückwärtsnavigation (`BACKWARD`, `ABSOLUTE`, `FIRST`, `LAST`, negatives `RELATIVE`) auf einem `NO SCROLL`-Cursor liefert SQLSTATE 55000 (`object_not_in_prerequisite_state`), wie die Ablehnung durch echtes PostgreSQL. Ein FETCH oder MOVE auf einen nie deklarierten Cursor liefert SQLSTATE 34000 (`invalid_cursor_name`).

**CLOSE**

```sql
CLOSE c1;    -- release one cursor and free its result stream
CLOSE ALL;   -- release every open cursor on this connection
```

`CLOSE` gibt den zugrunde liegenden Ergebnisstream frei und entfernt den Cursor aus der Sitzung. Die Verbindung ohne `CLOSE` zu trennen ist sicher: `ProvisaSession.close()` gibt beim Trennen alle noch offenen Cursor automatisch frei.

**Lebensdauer eines Cursors.** Der pgwire-Server von Provisa hat keinen Transaktionszustand (`ProvisaSession.in_transaction()` liefert fest `False`). Jeder Cursor verhält sich daher, als wäre er mit `WITH HOLD` deklariert: Er lebt so lange wie die Verbindung, und `COMMIT` beendet ihn nicht. Die Schlüsselwörter `WITH HOLD` und `WITHOUT HOLD` werden angenommen und ignoriert, da es keinen Cursor-Lebenszyklus pro Transaktion gibt.

### Definitionen (CREATE, ALTER, DROP) {: #definitions-create-alter-drop }

Über pgwire wird nichts definiert. Eine Anweisung, die ein Objekt anlegt, ändert oder entfernt (`CREATE TABLE`, `CREATE TABLE … AS SELECT`, `CREATE VIEW`, `ALTER`, `DROP`, ein Index, eine Sequenz oder ein Schema), wird mit SQLSTATE 0A000 abgelehnt, was immer die Rolle besitzt; die Ausnahme ist die eigene temporäre Tabelle einer Sitzung (siehe [Temporäre Tabellen](#temporary-tables)). Eine Tabelle oder View ist ein Modellobjekt: Legen Sie sie im Modell an (Admin-Seiten, Admin-API oder Konfiguration) oder in der Datenquelle und nehmen Sie sie ins Modell auf. `TRUNCATE` ist ein Datenschreibvorgang (siehe [Datenschreibvorgänge](#data-writes-insert-update-delete-merge-copy-from-stdin)) und definiert nichts.

Die Ablehnung erfolgt einmal, in der Pipeline, die jede SQL-Oberfläche durchläuft, sodass SQL über HTTP, Flight und MCP dieselben Anweisungen mit derselben Meldung ablehnen.

### Temporäre Tabellen {: #temporary-tables }

Eine Sitzung kann eigene temporäre Tabellen anlegen, beschreiben, lesen und löschen:

```sql
CREATE TEMP TABLE busy AS SELECT customer_id, COUNT(*) AS n FROM sales.orders GROUP BY customer_id;
INSERT INTO busy VALUES (0, 0);
UPDATE busy SET n = n + 1 WHERE customer_id = 0;
DELETE FROM busy WHERE n < 5;
SELECT c.name, b.n FROM sales.customers c JOIN busy b ON b.customer_id = c.id;
DROP TABLE busy;
```

- **Anlegen** mit `CREATE TEMP TABLE name (column type, ...)` oder `CREATE TEMP TABLE name AS SELECT ...`. Der Name nimmt kein Schema. Ein `SELECT`, aus dem sie angelegt wird, ist ein Lesevorgang wie jeder andere, sodass Zeilenregeln, Masken, Fakes und Zeilenlimit der Rolle für die Zeilen gelten, die er nimmt.
- **Spaltentypen** sind `smallint`, `integer`, `bigint`, `real`, `double precision`, `boolean`, `date`, `timestamp`, `text`, `varchar` und `DECIMAL(precision, scale)`. Ein Dezimalwert behält Genauigkeit und Skala. Jeder andere Typ wird abgelehnt, mit Spalte und Typ, weil ein Wert nie als ein anderer Typ als sein eigener gespeichert wird. Eine aus einem `SELECT` angelegte Spalte nimmt den Typ ihrer Werte an; eine ohne Wert, an dem sich ein Typ erkennen ließe, wird abgelehnt, also wenden Sie im `SELECT` ein `CAST` an.
- **Zeilenlimit.** Die Zeilen, die ein `CREATE ... AS SELECT` oder ein `INSERT ... SELECT` nimmt, werden gelesen, wie die Rolle alles liest, also gilt das Zeilenlimit der Rolle. Eine temporäre Tabelle, die aus einem vom Limit gekürzten Lesevorgang gefüllt wurde, trägt dieselbe Anweisungswarnung wie jeder gekürzte Lesevorgang (`statement.rows_cut`), mit dem Limit.
- **Schreiben** mit `INSERT ... VALUES`, `INSERT ... SELECT`, `UPDATE` und `DELETE`, ohne `RETURNING` und ohne `FROM`. Ein Schreibvorgang in eine temporäre Tabelle ist keine Mutation. Er erreicht keine Quelle und keine Daten der Umgebung, funktioniert also unabhängig vom Mutationsverhalten der Umgebung und braucht kein Schreibrecht.
- **Lesen** über ihren Namen, allein oder mit Tabellen des Modells gejoint. Die Engine berechnet den Lesevorgang.
- **Lebensdauer.** Eine temporäre Tabelle ist kein Modellobjekt, keine andere Sitzung sieht sie, und sie endet mit der Sitzung. Bei pgwire ist eine Sitzung die Verbindung. Auf einer Oberfläche ohne eigene Verbindung (SQL über HTTP, Flight, MCP) ist eine Sitzung eine Anfrage, sodass eine temporäre Tabelle für die gemeinsam in dieser Anfrage gesendeten Anweisungen lebt.
- **Speicherung.** Die Zeilen liegen in einem eigenen Schema der Sitzung im Store der Engine und werden gelöscht, wenn die Sitzung endet. Ein `INSERT`, `UPDATE` oder `DELETE` schreibt die ganze Tabelle über die Engine neu, sodass eine temporäre Tabelle für Arbeitsdaten taugt. Vermeiden Sie sie für eine große, zeilenweise geschriebene Tabelle. Ein Prozess, der anhält, ohne seine Sitzungen zu beenden, lässt deren Schemas im Store zurück; sie werden entfernt, wenn die Umgebung außer Betrieb geht.

Dieselben Anweisungen funktionieren auf jeder SQL-Oberfläche, weil sie in der Pipeline behandelt werden, die alle teilen.

### Datenschreibvorgänge (INSERT, UPDATE, DELETE, MERGE, COPY FROM STDIN) {: #data-writes-insert-update-delete-merge-copy-from-stdin }

Zeilen einer bestehenden registrierten Tabelle werden über pgwire wie auf jeder anderen SQL-Oberfläche geschrieben, über die eine Schreibzulassung (`provisa/compiler/write_admission.py`):

1. **Das Recht.** Die Rolle hält `write`.
2. **Die Berechtigung.** Die Rolle besitzt eine Schreibeinschränkung auf der Tabelle für die Operation: Ein `INSERT` braucht eine `insert`-Berechtigung, ein `UPDATE` eine `update`-Berechtigung, ein `DELETE` eine `delete`-Berechtigung. Ein `MERGE` braucht eine `insert`- und eine `update`-Berechtigung über jede Zeile, ein `INSERT ... ON CONFLICT DO UPDATE` eine `update`-Berechtigung über jede Zeile.
3. **Die Spalten.** Jede Spalte, die die Anweisung schreibt, wird von der Berechtigung benannt. Eine Spalte, die die Berechtigung als Preset setzt, ist Sache der Berechtigung: Die Anweisung darf sie nicht liefern, und der Wert der Berechtigung (eine Sitzungsvariable, ein Literal oder der Zeitpunkt des Schreibvorgangs) wird hinzugefügt.
4. **Die Zeilen, die sie berühren darf.** Das Prädikat `rows` der Berechtigung wird dem `WHERE` eines `UPDATE` oder `DELETE` hinzugefügt. Gibt die Berechtigung keines an, übernimmt sie den Zeilenfilter der Rolle, dasselbe Prädikat, das ihre Lesezugriffe tragen.
5. **Die Zeilen, die sie hinterlässt.** Die Zeilen eines `INSERT` und die neuen Werte eines `UPDATE`, das eine Spalte setzt, die das `check` der Berechtigung liest, werden gegen das `check` geprüft, bevor etwas an die Quelle gesendet wird. Gibt die Berechtigung kein `check` an, übernimmt sie den Zeilenfilter der Rolle.

`TRUNCATE` ist ebenfalls ein Datenschreibvorgang, wird als solcher ausgeführt und nie in ein `DELETE` umgeschrieben. Es braucht das Recht `write`, eine `delete`-Berechtigung über jede Zeile der Tabelle und eine Quelle, die Deletes unterstützt. Es leert jeweils eine Tabelle, und eine Rolle, deren Berechtigung die Zeilen einschränkt (ein Prädikat `rows` oder der Zeilenfilter der Rolle, wo die Berechtigung keines angibt), wird abgelehnt, da ein `TRUNCATE` das Prädikat nicht anwenden kann: Verwenden Sie `DELETE`, das es anwendet.

Was nicht entschieden werden kann, wird abgelehnt statt im Zweifel zugelassen (ein `INSERT … SELECT`, ein Wert, der weder Literal noch gebundener Parameter ist, ein Filter, der eine Spalte liest, die die Anweisung nicht liefert).

### lastval() und Sequenzfunktionen {: #lastval-and-sequence-functions }

`lastval()` antwortet mit dem letzten Identity- oder Serial-Wert, den ein `INSERT` **dieser pgwire-Sitzung** seine Quelle hat erzeugen lassen. Provisa beantwortet es, nicht die Quelle: Eine Quellverbindung wird gepoolt, das eigene `lastval` der Quelle gehörte also zu der Sitzung, die diese Verbindung zuletzt benutzt hat. Vor einem solchen Insert in der Sitzung löst `lastval()` den eigenen Fehler von PostgreSQL aus, SQLSTATE 55000 `lastval is not yet defined in this session`. Der Wert überlebt ein `ROLLBACK`, wie der von PostgreSQL.

Die erzeugten Spalten werden beim Ausführen des Inserts aus dem eigenen Katalog der Quelle gelesen: bei PostgreSQL eine Identity-Spalte, eine Serial-Spalte (`pg_get_serial_sequence`) oder eine, deren Default `nextval` aufruft; bei MySQL eine als `AUTO_INCREMENT` markierte Spalte. Der Insert wird dann so geschrieben, dass er den Wert meldet, und die Zeilen und das Command-Tag des Clients bleiben davon unverändert:

| Quellart | Wie der Wert gemeldet wird | Welcher Wert |
| --- | --- | --- |
| PostgreSQL (und CockroachDB, YugabyteDB, Greenplum: der PostgreSQL-Treiber) | `RETURNING` der erzeugten Spalten wird nach dem eigenen `RETURNING` des Clients ergänzt und aus den zurückgesendeten Zeilen entfernt | Die zuletzt erzeugte Spalte der letzten Zeile, wie bei `lastval()` von PostgreSQL |
| MySQL (und MariaDB, TiDB, SingleStore: der MySQL-Treiber) | `LAST_INSERT_ID()`, gelesen auf der eigenen Verbindung des Schreibvorgangs und unmittelbar davor auf 0 gesetzt, damit nie ein Wert einer anderen Anweisung gelesen wird | Der von MySQL: bei einem Insert mehrerer Zeilen der Wert der **ersten** Zeile |
| Jede andere Quelle und eine Quelle, die über ihren eigenen pgwire-Server geschrieben wird | Keiner | `lastval()` bleibt nach ihren Inserts undefiniert (55000) |

Eine Zeile, die der erzeugten Spalte einen eigenen Wert gibt, erzeugt keinen, und die Sitzung behält den Wert, den sie hatte. Bei PostgreSQL wird ein `INSERT … ON CONFLICT` nicht umgeschrieben: Die Quelle zieht einen Wert für eine Zeile, die sie dann überspringt oder aktualisiert, was nichts von dem zeigt, was sie zurückgibt, also behält die Sitzung den Wert, den sie hatte.

`nextval`, `currval` und `setval` werden bei jeder Quelle abgelehnt (Provisa bildet die Sequenzen einer Quelle nicht ab).

### COPY

`COPY ... TO STDOUT` und `COPY ... FROM STDIN` werden beide unterstützt.

**COPY TO STDOUT.** Exportiert Abfrageergebnisse im PG-COPY-Wire-Format. Zwei Formen funktionieren:

```sql
-- Table reference
COPY my_table TO STDOUT WITH (FORMAT csv)

-- Arbitrary query
COPY (SELECT col1, col2 FROM my_table WHERE ...) TO STDOUT WITH (FORMAT text)
```

Unterstützte Formate: `text` (tabulatorgetrennt, Standard), `csv` und `binary`, das binäre COPY-Format von PostgreSQL, mit dem die postgres-Erweiterung von DuckDB liest.

**COPY FROM STDIN** ist ein Datenschreibvorgang in eine bestehende registrierte Tabelle. Er wird durch dieselbe Schreibzulassung zugelassen wie ein `INSERT` derselben Zeilen, mit der zusätzlichen Bedingung, dass die `insert`-Berechtigung keine Presets hat (siehe [Datenschreibvorgänge](#data-writes-insert-update-delete-merge-copy-from-stdin)). Er liest `text` (Standard) und `csv`. Jedes andere Format wird mit SQLSTATE 0A000 unter Nennung des Formats abgelehnt, bevor Daten gesendet werden.

Die Zeilen werden gesammelt geschrieben, nie mit einer Anweisung je Zeile:

| Quelle | Wie die Zeilen geschrieben werden | Wenn das Laden scheitert |
| --- | --- | --- |
| PostgreSQL, CockroachDB, YugabyteDB, Greenplum | Das eigene `COPY` der Quelle, in einer Transaktion. Eine Sicht, eine Fremdtabelle, eine Tabelle mit Regeln oder Sicherheit auf Zeilenebene und eine Identitätsspalte mit `GENERATED ALWAYS` bekommen stattdessen `INSERT`-Anweisungen mit vielen Zeilen, weil sich ein `COPY` in sie von einem `INSERT` unterscheidet. Ebenso jede Tabelle eines Servers, der älter ist als PostgreSQL 10 (Greenplum 6) | Keine Zeile bleibt zurück |
| MySQL, MariaDB, TiDB, SingleStore | `INSERT`-Anweisungen mit vielen Zeilen, in einer Transaktion | Keine Zeile bleibt zurück. Eine Tabelle, deren Storage-Engine keine Transaktionen kennt (MyISAM), kann Zeilen behalten, und der Fehler sagt das |
| SQL Server, Azure Synapse, Microsoft Fabric, Oracle, Redshift, SAP HANA, Snowflake, BigQuery, Exasol, DuckDB, SQLite | Batches mit vielen Zeilen, in einer Transaktion | Keine Zeile bleibt zurück |
| Eine JDBC-Quelle mit einer `jdbc:`-URL | JDBC-Batches, in einer Transaktion, wo der Treiber meldet, dass die Datenbank sie kennt | Keine Zeile bleibt zurück, wo die Datenbank Transaktionen hat, sonst können Zeilen zurückbleiben |
| Salesforce, SharePoint und jede andere Quelle, in die über ihren eigenen pgwire-Server geschrieben wird; ClickHouse, Databricks, Hive, Athena, Spark, Trino, Qdrant; eine JDBC-Quelle, deren URL eine andere Datenbank nennt | `INSERT`-Anweisungen mit vielen Zeilen, jede beim Ausführen festgeschrieben | **Zeilen können zurückbleiben** |

Wo Zeilen zurückbleiben können, gibt der Fehler die eigene Meldung der Quelle an, gefolgt von `rows written before the failure may remain`. Sehen Sie nach, was die Tabelle enthält, bevor Sie den Ladevorgang erneut senden, sonst werden die verbliebenen Zeilen doppelt geschrieben.

### Transaktionen und Sitzungsbefehle {: #transactions-and-session-commands }

SET, BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE, DISCARD, RESET und DEALLOCATE werden abgefangen und mit einem leeren Erfolg beantwortet. Der Server hält keinen Transaktionszustand, es gibt also keine Transaktionsisolation und kein Rollback.

---

## Polyfills {: #polyfills }

Ein PostgreSQL-Client erwartet die Antworten von PostgreSQL, und die meisten Engines hinter pgwire sind nicht PostgreSQL. Wo einer Engine ein PostgreSQL-Feature fehlt oder sie es anders hält, liefert Provisa es nach: ein Polyfill. Ihr Client sieht das Verhalten von PostgreSQL und schreibt kein engine-spezifisches SQL.

Ein Feature hat ein Lese-Polyfill, ein Schreib-Polyfill oder beides.

- **Lese-Polyfill.** Wie Provisa die Werte und Operationen des Features auf der Engine berechnet und zurückgibt. `array_length` auf DuckDB läuft zum Beispiel als die eigenen Listenfunktionen von DuckDB.
- **Schreib-Polyfill.** Wie die Werte des Features zur Engine gelangen: in Literalen, Parametern, Prädikaten sowie in `INSERT` und `UPDATE`.

Ein Polyfill kann Einschränkungen haben, jede ein ausdrücklich genannter Unterschied zu PostgreSQL. Ein Feature, das Provisa auf einer Engine nicht per Polyfill nachliefern kann, wird abgelehnt, und Ihr Client erhält den SQLSTATE und die Meldung, die das Raster dafür nennt.

Die [Polyfill-Seiten](conformance/polyfill/index.md) enthalten das Raster, eine Seite pro Engine. Jede listet jedes Feature mit einem Polyfill oder einer Einschränkung auf dieser Engine auf, mit seinem Lese-Polyfill, Schreib-Polyfill und deren Einschränkungen. Ein Feature, das eine Engine nativ und ohne Unterschied beherrscht, entfällt und wird oben auf der Seite gezählt. Die Seiten werden aus demselben Raster generiert, das der Übersetzer liest, sodass das, was sie ausgeben, auch das ist, was läuft.

Ein Prädikat, das eine Engine an eine Quelle weiterreicht, und ein direkt gesendeter Lesezugriff auf eine einzelne Quelle werden von dieser Quelle mit ihrer eigenen Semantik ausgewertet. Ein Unterschied, der von der Quelle stammt, ist keine Polyfill-Lücke.

---

## Katalog-Interception {: #catalog-intercept }

Abfragen gegen `information_schema` und `pg_catalog` werden lokal beantwortet, ohne einen Trino-Roundtrip. Die Interception-Schicht baut pro Anfrage eine In-Memory-DuckDB-Datenbank auf, die aus dem Kompilierungskontext der Rolle befüllt wird.

Abgefangene Tabellen:

**information_schema.** `schemata`, `tables`, `columns`, `views`, `table_constraints`, `key_column_usage`, `referential_constraints`

**pg_catalog.** `pg_namespace`, `pg_class`, `pg_attribute`, `pg_type`, `pg_attrdef`, `pg_description`, `pg_index`, `pg_constraint`, `pg_proc`, `pg_roles`, `pg_auth_members`, `pg_database`, `pg_settings`, `pg_tables`, `pg_stat_user_tables`, `pg_statio_user_tables`, `pg_am`, `pg_extension`, `pg_enum`, `pg_stat_activity`

`pg_constraint` wird mit echten PK- und FK-Daten befüllt, die aus den Feldern `pk_columns` und `joins` des Domänenmodells abgeleitet werden. BI-Tools, die Fremdschlüsselbeziehungen untersuchen (Tableau, DBeaver usw.), sehen den Join-Graphen, den Provisa kennt. Eine Beziehung über mehrere Spalten ist eine FK-Zeile mit mehrelementigen `conkey`/`confkey`-Arrays, in der Spaltenreihenfolge der Beziehung. Auch einspaltige Joins zwischen denselben zwei Tabellen werden zu einer solchen Zeile, wenn ihre Zielspalten zusammen den zusammengesetzten Primärschlüssel des Ziels bilden.

Eine Junction-Beziehung erzeugt keine FK-Zeile. Sie ist eine Kante über eine assoziative Tabelle, und `pg_constraint` hat keine Form für zwei Hops, daher lässt das Domänenmodell sie in `joins` weg, und die Junction-Tabelle erscheint als gewöhnliche Tabelle mit eigenen Fremdschlüsseln zu beiden Enden. SQL-Clients erreichen sie, indem sie diese Tabelle joinen; Cypher-Clients traversieren sie als eine Beziehung.

`pg_index` wird mit einer Zeile pro Primärschlüssel- und UNIQUE-Constraint befüllt (`indrelid` = OID der Tabelle, `indkey` = geordnete Schlüssel-Attnums, `indisprimary`/`indisunique` gesetzt). Clients, die Schlüsselspalten über `pg_index.indkey` statt über `pg_constraint` auflösen, zum Beispiel DataGrip, ermitteln die korrekten Spalten über den Standard-Join `pg_index` → `pg_attribute`.

**Funktionen und ihre Beschreibungen.** `pg_proc` listet jede Funktion auf, die PostgreSQL 17 in `pg_catalog` und `information_schema` mitliefert, und `pg_description` enthält die eigene Beschreibung von PostgreSQL für jede. Ein Client, der Funktionen durchsucht oder die Signatur einer Funktion erfragt, erhält die Antwort von PostgreSQL. `pg_get_function_arguments`, `pg_get_function_identity_arguments`, `pg_get_function_result`, `pg_get_function_arg_default`, `pg_get_function_sqlbody` und `pg_get_functiondef` schreiben eine mitgelieferte Funktion so, wie PostgreSQL 17 es tut, und `to_regproc`, `to_regprocedure` und `obj_description` finden sie:

```sql
SELECT pg_get_function_arguments('pg_catalog.lpad(text,integer,text)'::regprocedure),
       obj_description('pg_catalog.lpad(text,integer,text)'::regprocedure, 'pg_proc');
```

**Enum-Typen einer Quelle.** Ein in einer PostgreSQL-Quelle deklarierter Enum-Typ ist ein Typ des Katalogs. Er steht in `pg_type` mit der Kategorie `E`, seine Labels sind Zeilen von `pg_enum` in ihrer deklarierten Reihenfolge, und sein Schema steht in `pg_namespace`. Ein Client, der den Typ einer Spalte über ihre OID auflöst, findet das Enum über seinen Namen. `'mood'::regtype` löst es auf, und `enum_in` liest eines seiner Labels wie PostgreSQL. Enums werden beim Laden des Modells aus jeder PostgreSQL-Quelle gelesen:

```sql
SELECT t.typname, e.enumlabel
FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
WHERE t.typcategory = 'E'
ORDER BY t.typname, e.enumsortorder;
```

Zusätzlich werden folgende skalare Ausdrücke abgefangen:

- `current_user`, `session_user` → die authentifizierte `role_id`
- `current_database()` → `"provisa"`
- `current_schema()` → `"public"`
- `version()` → `"PostgreSQL 14.0 on Provisa"`
- `pg_backend_pid()` → `0`
- `current_setting(...)` → liefert einen Wert aus einer festen Einstellungstabelle
- `SHOW <setting>` → liefert einen Wert aus derselben Einstellungstabelle

---

## Binäre Parameterkodierung {: #binary-parameter-encoding }

Das Extended-Query-Protokoll (Bind/Execute) unterstützt binär kodierte Parameter. Die folgenden Typ-OIDs werden aus dem Binärformat dekodiert:

| OID | PG-Typ | Python-Typ |
| ----- | --------- | ------------- |
| 16 | bool | bool |
| 17 | bytea | bytes |
| 20 | int8 | int |
| 21 | int2 | int |
| 23 | int4 | int |
| 25 | text | str |
| 700 | float4 | float |
| 701 | float8 | float |
| 1043 | varchar | str |
| 1082 | date | datetime.date |
| 1114 | timestamp | datetime.datetime |
| 1184 | timestamptz | datetime.datetime (UTC) |
| 1700 | numeric | decimal.Decimal |
| 2950 | uuid | str |

Jede OID, die nicht in dieser Tabelle steht, löst `"Unsupported binary parameter type: <oid>"` aus.

Ergebnisspalten werden ebenfalls binär gesendet, wenn der Client dies anfordert, für denselben Typsatz plus ARRAY, JSON, INTERVAL und BIGINT.

---

## Treiberempfehlungen {: #driver-recommendations }

**Native Python-Treiber (psycopg2, asyncpg).** Diese handeln standardmäßig das Extended-Query-Protokoll aus und verwenden für die meisten Typen binäre Kodierung. Die Typtreue ist hier am höchsten: `NUMERIC`-Spalten kommen als `Decimal`, `TIMESTAMP` als `datetime` an, und so weiter. Verwenden Sie diese für Python-basierte ETL, Skripte oder direkte Integration.

**JDBC (PostgreSQL-JDBC-Treiber).** Verwenden Sie diesen für Java-Tools: DBeaver, Tableau, Power BI, Metabase, JDBC-Operatoren von Airflow. JDBC verwendet standardmäßig das Simple-Query-Protokoll, was Komplikationen durch Binärkodierung vermeidet. Verbindungszeichenfolge:

```yaml
jdbc:postgresql://<host>:<PROVISA_PGWIRE_PORT>/provisa?user=<role_id>&password=<password>
```

Manche JDBC-basierten BI-Tools senden beim Verbindungsaufbau eine Reihe von Abfragen an `information_schema` und `pg_catalog`, um ihren Schema-Browser zu befüllen. Diese werden alle von der Katalog-Interception-Schicht beantwortet, sodass bei der Schemaprüfung kein Trino-Verkehr entsteht.

**Wann welcher Treiber vorzuziehen ist.** Ist der Client in Python geschrieben, verwenden Sie psycopg2 oder asyncpg für eine bessere Typbehandlung. Ist der Client ein BI-Tool oder eine beliebige JVM-Anwendung, verwenden Sie JDBC. Vermeiden Sie es, binäre und textbasierte Protokollerwartungen in derselben Verbindung zu mischen, wenn Sie überraschende Typkonvertierungen beobachten. Das Textmodus-Verhalten von JDBC ist einfacher nachzuvollziehen.

---

## Einschränkungen und Randbedingungen {: #caveats-and-constraints }

**Nur SQL.** Der pgwire-Listener parst und führt SQL aus; GraphQL- und Cypher-Strings nimmt er nicht an. Schreibvorgänge in bestehende Tabellen werden durch die Rechte der Rolle, ihre Schreibeinschränkungen und ihren Zeilenfilter zugelassen; siehe [Datenschreibvorgänge](#data-writes-insert-update-delete-merge-copy-from-stdin).

**Keine Definitionen.** `CREATE`, `ALTER` und `DROP` werden mit SQLSTATE 0A000 abgelehnt, was immer die Rolle besitzt, außer der eigenen temporären Tabelle einer Sitzung; siehe [Temporäre Tabellen](#temporary-tables). `TRUNCATE` ist ein Datenschreibvorgang.

**Keine echte Transaktionsunterstützung.** BEGIN/COMMIT/ROLLBACK werden akzeptiert und stillschweigend ignoriert. Jede Anweisung wird unabhängig ausgeführt.

**Abfrage-Timeout.** Eine Anweisung darf das eigene Anfrage-Timeout von pgwire nutzen, `limits.request_timeouts.pgwire`, oder das gemeinsame `limits.request_timeout`, wenn jenes nicht gesetzt ist; beide sind Betreibereinstellungen.

**COPY-Eingabe ist text oder csv.** `COPY ... TO STDOUT` schreibt `text`, `csv` und `binary`; `COPY ... FROM STDIN` liest `text` und `csv`.

**Parameter bleiben gebunden.** Werte für `$1`, `$2`, ... werden nie in den Anweisungstext eingefügt. Sie reisen gebunden bis zur Engine oder Quelle, sodass jeder Wert denselben SQL-Text teilt (serverseitige Prepares und am SQL-Text hängende Caches funktionieren weiter) und ein Wert nie die gesteuerte Form ändern kann. Nur die Katalog-Interception, die Abfragen an `information_schema` und `pg_catalog` selbst beantwortet, liest die Werte inline.

**DECLARE SCROLL puffert das vollständige Ergebnis.** Ein `SCROLL`-Cursor sammelt jede Zeile, die er von der Engine holt, im Python-Heap, damit `FETCH BACKWARD`, `ABSOLUTE`, `FIRST` und `LAST` bei Bedarf bedient werden können. Bei einem großen Ergebnis liegt damit das ganze Ergebnis im Speicher, solange der Cursor offen ist. Nutzen Sie den Standard `NO SCROLL` für reines Vorwärts-Streaming.

**`pg_stat_user_tables`, `pg_extension`.** Diese Tabellen existieren in der Katalogschicht, sind aber leere Stubs. Monitoring-Tools, die sie abfragen, erhalten null Zeilen statt Fehler. (`pg_index`, `pg_proc`, `pg_enum`, `pg_attrdef` und `pg_stat_activity` sind befüllt; siehe Katalog-Interception.)
