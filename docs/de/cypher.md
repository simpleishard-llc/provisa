# Cypher über Ihre relationalen Daten {: #cypher-over-your-relational-data }

**Ihre Tabellen sind bereits ein Graph.** Eine Zeile ist ein Knoten. Ein Fremdschlüssel oder eine Junction-Tabelle ist eine Beziehung. Mit Provisa fragen Sie sie mit Cypher dort ab, wo sie liegen; es gibt nichts zu kopieren und keine Graphdatenbank zu beladen.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## Wie aus Tabellen ein Graph wird {: #how-tables-become-a-graph }

| In Ihrem Modell | In Cypher |
|---|---|
| Tabelle | Label |
| Zeile | Knoten |
| Spalte | Knoteneigenschaft |
| Gesetzter Fremdschlüssel | Eine Beziehung ohne Eigenschaften |
| Junction-Zeile | Eine Beziehung |
| Die übrigen Spalten der Junction | Beziehungseigenschaften |
| Die Typspalte der Junction, falls vorhanden | Der Typ dieser Beziehung |

Sie sehen nur, was Ihre Rolle sehen darf. Zeilenregeln und Masken gelten für eine Cypher-Abfrage wie für SQL, und eine Beziehung zu einer Tabelle, die Ihre Rolle nicht lesen darf, trifft auf nichts zu.

Beim Lesen verhält sich ein Fremdschlüssel genau wie eine Junction-Tabelle. Er enthält weniger: Jede Zeile zeigt auf höchstens eine andere Zeile, und die Verbindung hat keine Eigenschaften.

## Nutzen Sie, was Sie kennen {: #use-what-you-know }

Provisa besteht 3.570 der 3.880 Fälle der Standard-Testsuite von openCypher und scheitert an keinem. Die übrigen 310 werden absichtlich übersprungen, und die [Konformitätsseite](conformance/cypher.md) nennt für jeden den Grund.

Neo4j Browser und die Treiber von Neo4j verbinden sich [über Bolt](#connect). Diese Bibliotheken sind dabei:

- **Graphalgorithmen.** 22 aus der Graph-Data-Science-Bibliothek von Neo4j laufen unter ihren Neo4j-Namen, darunter PageRank und Louvain. Siehe [Graph-Analytics](#graph-analytics).
- **APOC.** Sie haben die Aufrufe, die üblicherweise verwendet werden, um ein Schema nachzuschlagen, Pfaden zu folgen und mit Text, Listen und Datumswerten zu arbeiten. [Der APOC-Umfang, den Provisa mitliefert](commands.md#the-apoc-set-provisa-ships) nennt jeden einzelnen.

Einiges ist anders als in Neo4j. Ein Label, das das Modell nicht hat, wird abgelehnt, damit ein Tippfehler nicht wie eine leere Antwort aussieht. Zeiten werden auf die Mikrosekunde genau gehalten.

---

## Verbinden {: #connect }

Cypher erreicht Ihre Daten auf drei Wegen, alle unter derselben Governance.

**HTTP.** Senden Sie `POST /data/cypher` mit einem JSON-Rumpf: `{"query": "...", "variables": {...}}`. Ein Lesezugriff liefert typisierte Zeilen, ein Schreibvorgang liefert `affected_rows` mit den Zahlen dessen, was er angelegt, gesetzt und gelöscht hat. Knoten, Beziehungen und Pfade in einem `RETURN` kommen als JSON zurück:

| Wert | Felder |
|---|---|
| Knoten | `id`, `label`, `tableLabel`, `properties` |
| Beziehung | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Pfad | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom und die Bolt-Treiber verbinden sich mit Provisa wie mit einem Neo4j-Server. Setzen Sie `PROVISA_BOLT_PORT` auf einen Wert ungleich null, um Bolt zu starten; standardmäßig ist es aus. Für TLS setzen Sie `PROVISA_BOLT_CERT` und `PROVISA_BOLT_KEY`.

Verbinden Sie sich mit `bolt://` oder `neo4j://`, über TLS mit `bolt+s://` oder `neo4j+s://`. Ein `neo4j://`-Treiber fragt, welche Server er nutzen soll, und Provisa antwortet mit der Adresse, zu der sich der Treiber verbunden hat, daher funktioniert ein Proxy oder ein gemappter Container-Port. Ein Client, der keine Adresse sendet, bekommt `PROVISA_HOSTNAME` (`server.hostname`) und den Bolt-Port. Ist das nicht gesetzt, schlägt die Anfrage fehl und nennt die Einstellung.

Sie melden sich an Bolt als Ihr Provisa-Benutzer an, und die gewählte Datenbank ist Ihre Rolle. `SHOW DATABASES` listet `provisa_<role>` mit Ihren Geschäftsdomänen und `provisa_ops_<role>`, das die Systemdomänen hinzunimmt. Wechseln Sie mit `:use`.

**Arrow Flight.** Flight sendet das Ergebnis als Arrow-Record-Batches. Nutzen Sie es, um ein großes Ergebnis in einen Data Frame oder eine Datei zu bringen. Siehe [Große Cypher-Ergebnisse mit Arrow Flight exportieren](cypher-over-flight.md).

Über HTTP und Bolt ist ein registrierter Command eine Prozedur: `CALL command(args) YIELD col1, col2`. Positionsargumente füllen die deklarierten Argumente des Command der Reihe nach. Siehe [Commands](commands.md).

---

## Lesen {: #read }

### Klauseln {: #clauses }

| Klausel | Hinweise |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Knoten- und Beziehungsmuster mit Labels, Variablen und Inline-Eigenschaften |
| `WHERE` | Nach `MATCH`, `OPTIONAL MATCH` oder `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, Eigenschaften, Ausdrücke und Aliasse |
| `WITH` | Trägt Werte in den nächsten Teil der Abfrage, mit eigenem `WHERE`, `ORDER BY`, `SKIP` und `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` oder `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Macht aus einer Liste Zeilen |
| `CALL { … }` | Eine Subquery. Beginnen Sie sie mit `WITH x`, um eine Variable der äußeren Abfrage zu verwenden; sie läuft dann einmal je Zeile |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | Was der Graph Ihrer Rolle enthält |

### Muster {: #patterns }

| Muster | Trifft zu auf |
|---|---|
| `(n)` | Jeden Knoten, den Ihre Rolle sehen darf |
| `(n:Label)`, `(n:Domain:Label)` | Die Zeilen einer Tabelle. Fügen Sie die Domäne hinzu, wenn zwei Domänen denselben Tabellennamen haben |
| `(n:Domain)` | Die Zeilen jeder Tabelle einer Domäne |
| `(n:A\|B)` | Knoten mit einem der beiden Labels |
| `(n:Label {prop: value})` | Knoten mit diesem Eigenschaftswert |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | Eine Beziehung, in der Richtung, in die der Pfeil zeigt |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | Eine Beziehung beliebigen Typs, in einer oder in beiden Richtungen |
| `(a)-[:TYPE*1..5]->(b)` | Einen Pfad aus einer bis fünf Beziehungen |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | Einen Pfad ohne Obergrenze, bis zur maximalen Tiefe (siehe [Grenzen](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | Für jedes Paar von Enden einen kürzesten Pfad oder alle dieser Länge (siehe [Grenzen](#limits)). Beide Enden brauchen ein Label |

Ein Label prüfen Sie in einem Ausdruck mit `n:Label` oder `n IS :Label`.

### Ausdrücke {: #expressions }

Die Ausdrucksgrammatik ist die von openCypher. Sie können Parameter (`$name` und das ältere `{name}`), Arithmetik, Vergleiche, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` für reguläre Ausdrücke, `IS NULL`, `CASE` sowie `AND`, `OR`, `XOR` und `NOT` verwenden. Listen und Maps lassen sich schreiben, indizieren und in Ausschnitte teilen.

| Form | Beispiel |
|---|---|
| Subqueries | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Map-Projektion | `n { .name, .* , extra: expr }` |
| Listen-Comprehension | `[x IN list WHERE x > 1 \| x * 2]` |
| Muster-Comprehension | `[(a)-[:R]->(b) \| b.name]` |
| Quantoren | `any`, `all`, `none`, `single`, wie in `any(x IN list WHERE x > 1)` |
| Faltung | `reduce(total = 0, x IN list \| total + x)` |

Ein `RETURN` oder `WITH`, das ein Aggregat enthält, gruppiert nach seinen übrigen Elementen.

### Funktionen {: #functions }

| Art | Funktionen |
|---|---|
| Aggregat | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Graph | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| Liste | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| String | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Umwandlung | `toString`, `toInteger`, `toFloat`, `toBoolean`, jeweils mit einer Form `OrNull`, und `valueType` |
| Mathematik | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` und die trigonometrischen Funktionen |
| Datum und Zeit | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` und seine Geschwister, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Sonstige | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` ist der natürliche Logarithmus. `substring` zählt ab 0. Eine Funktion, die Cypher nicht hat, wird abgelehnt, auch wenn die Engine darunter eine dieses Namens hat.

### Namen und Schlüssel {: #names-and-keys }

Die Eigenschaft eines Knotens ist der veröffentlichte Name seiner Spalte: der Alias, wenn die Spalte einen hat, sonst der Name, unter dem GraphQL und SQL sie lesen. In jeder Klausel gilt derselbe Name.

Das Lesen eines Namens, der keine Eigenschaft des Labels ist, ergibt null, wie in Neo4j. Eine Spalte, die Ihre Rolle nicht sehen darf, liest sich genauso, ohne Hinweis darauf, dass es sie gibt. Das Schreiben wird mit `<Label> has no property <name>` abgelehnt.

Jeder Knoten hat eine eingebaute Eigenschaft `_id`, seinen Schlüssel. Bei einem zusammengesetzten Schlüssel ist es die Identität des Knotens, `Label|v1|v2`, mit jeder Schlüsselspalte in Schlüsselreihenfolge und jedem `|` oder `\` in einem Wert durch ein `\` maskiert. Sie können `_id` in `WHERE`, `RETURN` und `ORDER BY` verwenden.

`id(n)` ist etwas anderes: eine dauerhafte Ganzzahl, die kein anderer Knoten teilt, gleich welches Label er hat. Bolt sendet dieselbe Zahl, und ein Graphalgorithmus gibt sie als `nodeId` zurück. `elementId(n)` ist diese ID als Text.

Eine Spalte, die ein Objekt enthält, ist eine Map, also ergibt `RETURN n.address` eine Map. Ein GraphQL-Feld, das auf einen registrierten Typ zeigt, ist eine Beziehung, und Sie erreichen ihn, indem Sie ihr folgen.

### Text durchsuchen {: #search-text }

Ein Label lässt sich nach seinem Text durchsuchen, wenn seine Tabelle Spalten mit dem Tag `natural_language` hat, die Ihre Rolle unmaskiert liest. `SHOW INDEXES` führt jeden Index mit Namen auf. Ein Knotenindex ist das Label mit seiner Domäne, verbunden durch `_`, gefolgt von `_fulltext`; die Beziehungen einer Junction haben einen namens `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

Die Suchzeichenfolge wird geschrieben wie bei Lucene: `+` verlangt ein Wort, und `-` schließt eines aus. Zeilen werden nach Bedeutung und nach Schlüsselwort gereiht, die besten zuerst. `db.index.fulltext.queryRelationships` tut dasselbe für Beziehungen und liefert `relationship` und `score`. Beide nehmen `skip` und `limit`.

---

## Schreiben {: #write }

Ein Cypher-Schreibvorgang geht an einen von zwei Orten. Änderungen an Zeilen Ihres Modells werden in der Quelle gespeichert. Alles andere liegt in Ihrer [Graph-Sitzung](#graph-session), wo nur Sie es sehen.

| Sie schreiben | Wohin es geht |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, ein Label, das eine Tabelle benennt | Eine neue Zeile in der Quelle |
| `CREATE (n:Note {text: 'call back'})`, ein Label, das das Modell nicht hat | Ihre Sitzung |
| `SET n.name = 'Ada'`, eine Spalte der Tabelle des Knotens | Die Quelle |
| `SET n.score = 7`, eine Eigenschaft, die die Tabelle nicht hat | Ihre Sitzung, neben dem Knoten gehalten |
| `SET n:Vip` | Ihre Sitzung, als Tag am Knoten |
| `CREATE (a)-[:TYPE]->(b)`, ein in einer Junction-Tabelle gespeicherter Typ, zwischen zwei Modellknoten | Eine neue Junction-Zeile |
| `CREATE (a)-[:NOTED]->(b)`, ein Typ, den das Modell nicht hat | Ihre Sitzung |

Eine Anweisung kann beides tun. In `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})` ist der Kunde eine Zeile in der Quelle, und der Rest bleibt in Ihrer Sitzung.

### In Ihre Tabellen schreiben {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

Sie brauchen das Recht `write` und eine Freigabe für die Operation, die die geschriebenen Spalten abdeckt. Zeilenregeln und Masken gelten wie bei jedem anderen Schreibvorgang, und die Quelle muss Schreibvorgänge annehmen: Eine schreibgeschützte lehnt sie ab.

Für Beziehungen und Löschungen gelten eigene Regeln:

- Eine in einer Junction-Tabelle gespeicherte Beziehung lässt sich anlegen, ändern und löschen. Der Schreibvorgang geht an die Junction-Zeile und wird wie ein Schreibvorgang in diese Tabelle gesteuert.
- Eine Beziehung, die aus einem Fremdschlüssel stammt, lässt sich nur lesen. Um sie zu ändern, setzen Sie die Schlüsselspalte an dem Knoten, der sie enthält.
- `DETACH DELETE` löscht die Zeile und die Junction-Zeilen, die sie mit anderen verbinden. Es wird abgelehnt, wenn der Knoten eine Beziehung hat, die aus einem Fremdschlüssel stammt, damit keine andere Zeile ins Leere zeigt.
- `REMOVE` einer Spalte wird abgelehnt. Verwenden Sie `SET n.column = null`.

Ein Schreibvorgang löscht außerdem die gecachten Antworten, die er veralten lässt, frischt die Replikate und Hot Tables auf, die von der Zeile abhängen, und sendet die Änderungsereignisse der Tabelle.

### MERGE

`MERGE` sucht das Muster und legt es an, wenn nichts zutrifft. `ON CREATE SET` und `ON MATCH SET` laufen in dem Fall, den sie jeweils nennen.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

Suchen und Anlegen sind zwei Schritte. Führen zwei Personen im selben Moment dasselbe `MERGE` aus, können beide nichts finden und beide eine Zeile anlegen. Setzen Sie in der Quelle einen Unique-Constraint auf die Spalte, wenn das eine Rolle spielt.

---

## Graph-Sitzung {: #graph-session }

Sie haben eine Graph-Sitzung, die sich Ihre Bolt-Verbindungen, Ihre HTTP-Anfragen und Ihre MCP-Aufrufe teilen. Knoten, Beziehungen, Labels und Eigenschaften, die Sie dort hinzufügen, sind nur für Sie sichtbar. Sie lesen sie in derselben Abfrage neben den Daten Ihres Modells, und die Quelle sieht sie nie.

### Knoten anlegen {: #create-nodes }

Geben Sie einem Knoten ein beliebiges Label, das das Modell nicht hat, mehrere Labels oder keines:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

Ein Knoten mit zwei Modell-Labels gehört ebenfalls nur Ihnen, denn keine Zeile kann zu zwei Tabellen gehören. Der Name einer Domäne lässt sich nicht allein als Label verwenden. Domänen sind geschlossen, daher kann nichts in einer Sitzung als gesteuerte Daten durchgehen.

### Beziehungen anlegen {: #create-relationships }

Eine Beziehung in Ihrer Sitzung kann jeden Typ haben und zwei beliebige Knoten verbinden, Ihre eigenen oder die des Modells:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Lesen Sie dann über beide hinweg:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Der Kunde wird wie immer unter den Zeilenregeln und Masken Ihrer Rolle gelesen.

### Labels und Eigenschaften setzen {: #set-labels-and-properties }

`SET n:Label` fügt jedem Knoten ein Label hinzu. An einem Modellknoten ist es ein Tag in Ihrer Sitzung, und `labels(n)` führt es nach denen des Modells auf. `REMOVE n:Label` nimmt es wieder weg.

Eine Eigenschaft, die die Tabelle nicht hat, liegt in Ihrer Sitzung neben dem Knoten. Jede spätere Anweisung liest sie. An Ihren eigenen Knoten und Beziehungen können Sie außerdem alle Eigenschaften mit `SET n = {…}` ersetzen oder mehrere mit `SET n += {…}` hinzufügen.

### Löschen {: #delete }

`DELETE` entfernt Ihre eigenen Knoten und Beziehungen. Ein Knoten, der noch Beziehungen hat, wird wie in Neo4j abgelehnt; `DETACH DELETE` entfernt sie mit ihm. Sie können mehreres auf einmal löschen: `DETACH DELETE n, r`.

Scheitert eine Anweisung, wird rückgängig gemacht, was sie in Ihre Sitzung geschrieben hat. Eine Zeile, die sie bereits in einer Quelle gespeichert hatte, bleibt gespeichert, und der Fehler sagt das.

### Indizieren, was Sie hinzufügen {: #index-what-you-add }

Eine große Sitzung liest sich mit einem Index schneller:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indiziert eine Beziehungseigenschaft. `SHOW INDEXES` listet die Indizes der Sitzung, und `DROP INDEX note_day` entfernt einen. Diese Indizes sind für Ihre eigenen Labels und Typen. Ein Modell-Label wird abgelehnt, denn seine Indizes gehören der Quelle.

### Behalten, speichern oder leeren {: #keep-it-save-it-or-clear-it }

Ihre Sitzung bleibt nach der letzten Nutzung `temp_tables.graph_session_retention_days` lang erhalten. Sie endet früher, wenn Sie sie leeren oder sich Ihre Rechte ändern.

Sie können sie als Cypher-Skript speichern und dieses später ausführen, um sie wiederherzustellen. Die Seite Cypher hat für beides eine Schaltfläche, neben der Liste dessen, was Ihre Sitzung enthält. Über HTTP:

| Anfrage | Was sie tut |
|---|---|
| `GET /data/cypher/session` | Listet die Labels und Beziehungstypen, die Sie halten, mit ihren Anzahlen |
| `GET /data/cypher/session/script` | Liefert die Anweisungen, aus denen die Sitzung entstanden ist, mit eingesetzten Parametern |
| `DELETE /data/cypher/session` | Leert sie |

Ein MCP-Client kann sie mit einem Tool leeren. Bolt hat dafür keine Prozedur.

Temporäre SQL-Tabellen sind davon getrennt: Jede gehört zu ihrer eigenen Verbindung.

---

## Graph-Analytics {: #graph-analytics }

Graph-Algorithmen laufen über die Prozeduren der Bibliothek Neo4j Graph Data Science, aufgerufen mit `CALL` über HTTP oder Bolt unter ihren Neo4j-Namen. Projizieren Sie einen benannten Graphen, führen Sie einen Algorithmus darauf aus und ordnen Sie das Ergebnis dann Ihren Knoten zu.

| Prozedur | Was sie tut |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projiziert einen Graphen aus zwei Cypher-Abfragen: eine liefert die `id` jedes Knotens, die andere `source` und `target` jeder Beziehung |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projiziert alle Knoten der genannten Labels und die Beziehungen der genannten Typen zwischen ihnen. Schreiben Sie ein Modell-Label mit seiner Domäne, wie in `'PetStore:Pets'`. Auch Labels und Typen aus Ihrer Graph-Sitzung funktionieren, allein oder neben denen des Modells, und `'*'` nimmt alles |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Listet Ihre projizierten Graphen auf |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Entfernt einen projizierten Graphen |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Bewertet jeden Knoten nach den Beziehungen, die zu ihm führen |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank, bei dem Beziehungen von Knoten mit wenigen Beziehungen weniger zählen |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Bewertet jeden Knoten danach, wie viele kürzeste Pfade zwischen anderen Knoten durch ihn führen |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Bewertet jeden Knoten danach, wie nah die Knoten sind, die ihn erreichen |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Closeness für einen Graphen aus getrennten Teilen: der Durchschnitt von 1 / Entfernung |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Zählt die Beziehungen jedes Knotens |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Bewertet jeden Knoten nach den Werten der Knoten, die zu ihm führen |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Findet die schwach zusammenhängenden Komponenten: Gruppen von Knoten ohne Beziehung zwischen einer Gruppe und einer anderen |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Findet die stark zusammenhängenden Komponenten: Gruppen, in denen jeder Knoten jeden anderen erreicht |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Findet Communitys: Gruppen mit mehr Beziehungen im Inneren, als der Zufall ergäbe |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Findet Communitys wie Louvain, ohne eine schlecht verbundene übrig zu lassen |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Findet Communitys, indem jeder Knoten das Label erhält, das die meisten seiner Nachbarn haben |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Zählt die Dreiecke, zu denen jeder Knoten gehört |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Gibt den Anteil der Nachbarn eines Knotens an, die untereinander benachbart sind |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Gibt jedem Knoten seinen Core-Wert: das größte k, für das er zu einer Gruppe gehört, in der jeder Knoten k Beziehungen hat |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Findet die Knoten, die sich nach den Zielen ihrer Beziehungen am ähnlichsten sind |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Findet die nächsten Nachbarn jedes Knotens nach den Werten der Knoteneigenschaften, die Sie angeben |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Findet den kürzesten Pfad von einem Knoten zu einem oder mehreren anderen |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Gibt die Distanz zwischen je zwei Knoten an, die ein Pfad verbindet |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Besucht die Knoten, die ein Startknoten erreicht, die nächsten zuerst |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Besucht die Knoten, die ein Startknoten erreicht, und folgt jedem Zweig zuerst bis an sein Ende |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Findet einen Baum, der den Startknoten mit jedem Knoten verbindet, den er erreicht |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Gibt einen Pfad zu jedem Knoten, den ein Startknoten erreicht, ausgewählt nach Beziehungstyp, Label und Tiefe |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Findet den günstigsten Pfad zwischen zwei Knoten nach einer Beziehungseigenschaft, die Sie angeben |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Gibt jeden Pfad zwischen zwei Knoten, der keinen Knoten zweimal besucht, bis zu einer Länge, die Sie angeben |
| `gds.<algorithm>.write` | Führt einen der Algorithmen von `gds.pageRank` bis `gds.kcore` aus und setzt das Ergebnis jedes Knotens als Eigenschaft auf den Knoten, in Ihrer Graph-Sitzung. `gds.pageRank.write` und `gds.louvain.write` sind zwei davon |
| `gds.util.asNode` | Gibt den Knoten zurück, für den eine `nodeId` steht |
| `gds.util.asNodes` | Gibt die Knoten zurück, für die eine Liste von `nodeId`-Werten steht, in der Reihenfolge der Liste |

Jeder Algorithmus hat diese drei Modi. `gds.pageRank.stream` liefert eine Zeile pro Knoten, `gds.pageRank.stats` eine Zusammenfassung des Laufs, und `gds.pageRank.mutate` setzt das Ergebnis als Eigenschaft im projizierten Graphen. Die Algorithmen von `gds.pageRank` bis `gds.kcore`, die für jeden Knoten einen Wert liefern, haben einen vierten: `write`, wie in `gds.pageRank.write`, setzt das Ergebnis als Eigenschaft auf die Knoten selbst, gehalten in Ihrer [Graph-Sitzung](#graph-session). Er liefert die Spalten von `mutate`, mit `writeMillis` anstelle von `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` und `gds.spanningTree` laufen wie in Neo4j nur über ungerichtete Beziehungen: Projizieren Sie diese mit `gds.graph.project` und `{orientation: 'UNDIRECTED'}`. Eine GDS-Prozedur, die nicht in der Tabelle steht, wird abgelehnt.

Die Prozeduren für Ähnlichkeit und Pfade weichen davon in vier Punkten ab. `gds.shortestPath.dijkstra` und `gds.dfs` haben keinen `stats`-Modus, und `gds.allShortestPaths` hat nur `stream`. Ihr `mutate` fügt dem projizierten Graphen Beziehungen hinzu, vom Typ, den `mutateRelationshipType` nennt. `gds.knn` vergleicht Knoteneigenschaften, die ein früheres `mutate` gesetzt hat, denn andere enthält eine Projektion nicht. Jede Beziehung zählt als Distanz 1. Die drei `apoc`-Prozeduren brauchen keine Projektion: Sie folgen den Beziehungen, die Ihre Rolle sehen darf.

Ein Knotenargument wie `sourceNode`, `targetNodes` oder der Startknoten einer `apoc`-Prozedur nimmt einen Knoten, den Ihre Anweisung gefunden hat, oder eine Knoten-ID. Eine `path`-Spalte ist ein Pfad: Ein Bolt-Treiber liest sie als Pfad, die Graph-Seite zeichnet sie, und `nodes(path)`, `relationships(path)` und `length(path)` lesen sie.

Dieses Beispiel ordnet die Haustiere der Demo nach ihren Gefährten. Senden Sie jede Anweisung einzeln. Projizieren Sie zuerst den Graphen:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

Die Antwort nennt 7 Knoten und 6 Beziehungen. Rufen Sie die Werte ab:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` ist eine Ganzzahl: dieselbe ID, die Neo4j-Clients für den Knoten erhalten. In den beiden Abfragen steht `id(p)` dafür. Die Werte folgen der Formel von Neo4j und sind daher nicht auf die Summe 1 skaliert. Übergeben Sie `nodeId` an `gds.util.asNode`, um die Haustiere selbst zu lesen:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

Um die Werte an den Haustieren zu behalten, schreiben Sie sie. `writeProperty` benennt die Eigenschaft:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Jede spätere Anweisung in Ihrer Graph-Sitzung liest sie, über HTTP und Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

In die Quelle wird nichts geschrieben, und die Werte verschwinden mit dem Ende der Sitzung. Das Skript der Sitzung enthält die Anweisungen, die sie gesetzt haben. Eine `writeProperty`, die das Modell für diese Knoten bereits verwendet, etwa `name`, wird abgelehnt.

Entfernen Sie den Graphen, wenn Sie fertig sind:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

Eine Projektion wird unter Ihrer Rolle gelesen und enthält daher nur die Knoten und Beziehungen, die Sie sehen dürfen. Sie gehört nur Ihnen und besteht so lange wie Ihre [Graph-Sitzung](#graph-session). Sie enthält die Struktur des Graphen: Beziehungsgewichte, Seed-Eigenschaften und auf einzelne Knoten personalisierte Werte (`sourceNodes`) werden abgelehnt.

---

## Grenzen {: #limits }

**Ein unbegrenzter Pfad endet bei der maximalen Tiefe.** Ein Muster ohne Obergrenze (`[*]`, `[*2..]` oder ein unbegrenztes `shortestPath`) läuft standardmäßig über bis zu 1.000 Beziehungen. Kein Pfad nutzt dieselbe Beziehung zweimal, daher endet der Lauf bei den meisten Daten lange vorher. Erreicht einer das Maximum und könnte weitergehen, scheitert er mit `variable-length path exceeded the maximum depth 1000`; eine stillschweigend gekürzte Antwort bekommen Sie nie. Schreiben Sie eine Obergrenze wie `[*..10]`, wenn Sie wissen, wie tief Ihre Daten reichen.

Ein Betreiber setzt das Maximum mit `server.limits.graph_depth_limit` oder der Umgebungsvariable `PROVISA_GRAPH_DEPTH_LIMIT`. Es wirkt ab der nächsten Abfrage, und SPARQL-Eigenschaftspfade teilen es.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**Ein kürzester Pfad ist der kürzeste, den Ihre Daten enthalten.** Für jedes Paar von Enden liefert `shortestPath` einen Pfad mit den wenigsten Beziehungen und `allShortestPaths` jeden Pfad dieser Länge. Eine Untergrenze (`[*2..5]`) oder ein `WHERE` auf dem Pfad (`length(p) >= 2`) wird zuerst erfüllt, und die Antwort ist der kürzeste Pfad, der sie erfüllt. Zwischen zwei Labels wird jeder Weg Ihres Modells innerhalb der Hop-Grenze durchsucht, sodass zwei Paare über verschiedene Beziehungstypen verbunden sein können. Zwei Beziehungen zwischen denselben Knoten sind zwei Pfade: `allShortestPaths` liefert für jede eine Zeile.

**Die Suche nach einem kürzesten Pfad hat eine Größengrenze.** Eine Anweisung kann 180 Lesevorgänge enthalten, und eine Suche zwischen zwei Labels, die mehr braucht, geht nur so viele Hops weit, wie diese reichen. Könnte es noch einen längeren Pfad geben, schlägt die Abfrage mit `variable-length path exceeded the maximum depth N` fehl, wobei N die Zahl der durchsuchten Hops ist. Eine Abfrage, die das nicht melden kann, etwa eine mit `ORDER BY` oder einer Suche in `CALL { }`, wird vor der Ausführung abgelehnt. Schreiben Sie eine Hop-Grenze (`[*..4]`) oder nennen Sie die Beziehungstypen, um weniger zu durchsuchen.

**Ein kürzester Pfad zwischen zwei Labels braucht unmaskierte Schlüssel.** Die Suche verbindet jeden Hop über die Primärschlüssel der Knoten mit dem nächsten. Eine Rolle, die einen dieser Schlüssel maskiert liest, wird mit `V005` abgelehnt, außer wenn das Modell zwischen den beiden Labels nur einen Weg hat und dieser jedem Paar höchstens einen Pfad gibt.

**`shortestPath` gehört in `MATCH`.** Schreiben Sie `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. In `RETURN` oder `WHERE` lässt es sich nicht aufrufen.

**Eine Fremdschlüsselbeziehung hat keine Eigenschaften.** `r.since` ergibt an einer solchen null. Registrieren Sie eine Junction-Tabelle, wenn die Verbindung selbst etwas auszusagen hat. Deren übrige Spalten werden zu den Eigenschaften der Beziehung, und ein `WHERE` darauf grenzt ein, welchen Beziehungen gefolgt wird.

**Labels und Typen lassen sich nicht berechnen.** Ein Muster wie `(n:$label)` wird abgelehnt; schreiben Sie das Label in die Abfrage.
