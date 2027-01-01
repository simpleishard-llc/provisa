# SQL

Provisa liest das SQL von PostgreSQL, über den Namen Ihres Modells. Diese Seite behandelt die Werkzeuge, um es im Browser zu schreiben, und die beiden Klauseln, die Provisa zu PostgreSQL hinzufügt. Dieselbe Anweisung gibt dieselbe Antwort, gleich welche Engine sie ausführt, und dieselben Rechte gelten, wie auch immer sie geschrieben ist.

## SQL im Browser schreiben {: #writing-sql-in-the-browser }

Die Seite SQL hat einen Editor und einen **Canvas**. Der Canvas zeichnet dieselbe Anweisung als Tabellen und Joins, sodass sich eine Änderung im einen auch im anderen zeigt. Ziehen Sie Tabellen aus der Seitenleiste darauf, um eine Abfrage zu beginnen.

### Herausfinden, wie Tabellen zusammenhängen {: #find-how-tables-connect }

Sie müssen die Joins nicht vorab kennen. Klicken Sie auf dem Canvas mit gedrückter Umschalttaste auf zwei oder mehr Tabellen und wählen Sie **How do these connect?** Provisa listet die kürzesten Wege von der einen zur anderen über genehmigte Beziehungen auf und beschreibt jeden in einem Satz:

> Jede orders-Zeile passt zu einer customers-Zeile.

Zeigen Sie auf einen Weg, um ihn in der Vorschau zu sehen. **Add these tables** nimmt ihn in die Abfrage auf, zusammen mit allen Tabellen, durch die er führt. Eine Tabelle, die mit nichts anderem verbunden ist, ist als **Not connected** markiert, und Sie können dieselbe Frage zu ihr allein stellen.

Joins, die der Canvas hinzufügt, behalten Zeilen ohne Entsprechung. Schalten Sie **Keep only matches** ein, um sie wegzulassen, oder legen Sie den Typ eines einzelnen Joins fest, indem Sie ihn anklicken.

### Polly dort fragen, wo Sie arbeiten {: #ask-polly-where-you-are-working }

Markieren Sie einen Teil einer Anweisung und drücken Sie Strg+' (⌘' auf einem Mac). Unter der Markierung öffnet sich ein kleines Feld, in dem Polly das SQL erklären, korrigieren, optimieren oder tun kann, was Sie eingeben. Dasselbe Feld öffnet sich aus einer Fehlermeldung und aus dem Kopf einer Ergebnisspalte.

Ihre Anweisung bleibt, wie sie ist, bis Sie **Replace selection** oder **Insert below** wählen. Haben Sie den Text in der Zwischenzeit bearbeitet, wird nichts geschrieben, und das Feld sagt, warum. **Continue in Polly** verlegt den Austausch in das Panel von Polly.

Während Sie tippen, schlagen die SQL-Editoren Ihre Domänen, deren Tabellen und Spalten sowie die Schlüsselwörter, Funktionen und Typen vor, die Sie hier verwenden können. Anweisungen, die Provisa nicht ausführt, etwa `COPY`, `GRANT` und `VACUUM`, werden nicht vorgeschlagen. Eine Ausnahme ist ein Command, der natives SQL an eine Quelle sendet: Sein Editor schlägt die eigenen Wörter von PostgreSQL vor.

## PIVOT und UNPIVOT {: #pivot-and-unpivot }

PostgreSQL hat keine der beiden Klauseln. Provisa fügt beide hinzu, in der Form, die T-SQL von SQL Server verwendet, mit doppelten Anführungszeichen um Namen, wo T-SQL eckige Klammern hat. Sie funktionieren im SQL-Explorer, über pgwire und Flight SQL und in der Definition einer Sicht.

Jede steht an einem Element von `FROM`: einer Tabelle, einer Sicht oder einer Subquery.

### PIVOT: Zeilen zu Spalten {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Nehmen Sie eine Tabelle mit einer Zeile für jeden Wert, den ein Kunde hat:

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

Das ergibt eine Zeile für jeden `hub_key`, mit einer Spalte für jeden aufgeführten Namen:

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **Wonach gruppiert wird.** Nach jeder Spalte der Quelle, die die Klausel nicht nennt. Wählen Sie nur die gewünschten in einer Subquery aus, wie oben.
- **Die aufgeführten Namen.** Jeder ist der gesuchte Wert und zugleich der Name der erzeugten Spalte. Er wird in den Typ der Spalte umgewandelt, mit der er verglichen wird, daher funktioniert `FOR year IN ("2024", "2025")` bei einer Ganzzahl. Um einer Spalte einen anderen Namen zu geben, tun Sie das in der `SELECT`-Liste.
- **Die Werte müssen aufgeführt sein.** `FOR key_space IN (ANY)` und eine Subquery werden abgelehnt, denn die Spalten einer Antwort stehen fest, bevor sie läuft.
- **Ein Aggregat**, und der Name nach `AS` ist erforderlich.

### UNPIVOT: Spalten zu Zeilen {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

Das ergibt eine Zeile für jede aufgeführte Spalte jeder Zeile. `value` und `column` sind die Namen der beiden erzeugten Spalten:

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

Eine Spalte, die null ist, ergibt keine Zeile. Die aufgeführten Spalten müssen einen gemeinsamen Typ haben. Wo sie das nicht haben, wandeln Sie sie in einer Subquery in einen um.

### Wofür beide stehen {: #what-each-stands-for }

Beide sind kürzere Schreibweisen für SQL, das Sie von Hand schreiben könnten. Provisa ersetzt sie dadurch, bevor irgendetwas anderes die Anweisung liest, und keiner Engine wird eine der Klauseln gesendet. Das erste Beispiel bedeutet:

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

Rechte gelten also wie bei jener Anweisung. Zeilenregeln und Masken gelten zuerst für die Quelle, und wo `value` für Ihre Rolle maskiert ist, enthalten `email` und `phone` maskierte Werte. Ein PIVOT gruppiert nur nach Spalten, die Ihre Rolle sehen kann, und das Nennen einer, die sie nicht sehen kann, wird abgelehnt.

Eine mit einer der Klauseln gespeicherte Sicht wird als das SQL gespeichert, für das sie steht, und ihre Definition liest sich so, wenn Sie sie wieder öffnen. Ein PIVOT direkt über einer Tabelle gruppiert nach den Spalten, die die Tabelle beim Speichern der Sicht hat. Um nach einer später hinzugefügten zu gruppieren, speichern Sie die Sicht erneut.

Eine Klausel, die Provisa nicht ersetzen kann, wird mit dem Grund abgelehnt und nie aus der Anweisung weggelassen. Drei häufige Gründe:

| Die Meldung sagt | Tun Sie Folgendes |
| --- | --- |
| The columns of the source are not known here | Nennen Sie sie in einer Subquery: `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Lassen Sie die andere Spalte aus der Subquery weg, oder geben Sie ihr dort einen anderen Namen |
| It stands on a join | Setzen Sie den Join in eine Subquery, die ihre Spalten nennt |

## Sterne, die PostgreSQL nicht hat {: #stars-postgresql-doesnt-have }

Manche Engines akzeptieren einen Stern für Spalten, die nach einem Muster gewählt werden, oder einen Stern an Stellen, an denen PostgreSQL keinen hat. Provisa lehnt diese auf jeder Engine ab, in einer Abfrage und beim Speichern einer Sicht:

- `COLUMNS(...)`
- einen Stern mit einem Muster, wie in `* LIKE 'a%'`, oder mit `ILIKE`, `SIMILAR TO` oder `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` und `* AS name`

Die Meldung nennt die Form und bittet Sie, die Spalten zu nennen. Die eigenen Sterne von PostgreSQL funktionieren wie gewohnt, darunter `t.*`, `count(*)` und `ROW(t.*)`.
