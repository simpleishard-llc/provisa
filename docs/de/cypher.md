# Cypher-Abfrageunterstützung {: #cypher-query-support }

Provisa übersetzt eine Teilmenge von openCypher nach SQL über das Modul `provisa/cypher/`. Abfragen werden von einem eigenen rekursiven Abstiegs-Parser geparst (keine externe Cypher-Bibliothek), gegen das Modell schema-aufgelöst und als SQL emittiert, dann zur Ziel-Ausführungs-Engine geroutet.

## Implementierte Funktionen {: #implemented-features }

### Klauseln {: #clauses }

| Klausel | Status | Hinweise |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Knotenmuster mit Labels, Variablen, Inline-Eigenschaften |
| `OPTIONAL MATCH` | ✓ | Emittiert LEFT JOIN |
| `WHERE` | ✓ | Vollständige Ausdrucksunterstützung; nach MATCH angewendet |
| `RETURN` | ✓ | Stern, Eigenschaftszugriff, Ausdrücke, Aliase |
| `RETURN DISTINCT` | ✓ | Emittiert SELECT DISTINCT |
| `WITH` | ✓ | Emittiert eine benannte CTE (`_w0`, `_w1`, …); unterstützt `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Bildet auf SQL OFFSET / LIMIT ab |
| `UNION` / `UNION ALL` | ✓ | Rekursive Union über Sub-ASTs |
| `CALL { … }` | ✓ | Top-Level-Call-Subquery-Zerlegung über `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Korrelierte Subquery → `CROSS JOIN LATERAL`; siehe §Korrelierte CALL |
| `CALL db.labels()` | ✓ | Gibt Knoten-Labels aus dem Modell zurück; keine SQL-Übersetzung |
| `CALL db.relationshipTypes()` | ✓ | Gibt Beziehungstypen aus dem Modell zurück |
| `CALL db.propertyKeys()` | ✓ | Gibt alle Eigenschaftsschlüssel-Namen über alle Knotentypen hinweg zurück |
| `UNWIND` | ✓ | Array-zu-Zeilen-Expansion; erstes Element wird zu FROM, weitere zu CROSS JOIN UNNEST |

### Match-Muster {: #match-patterns }

| Muster | Status | Hinweise |
| --------- | -------- | ------- |
| `(n)` (unbeschrifteter Knoten) | ✓ | UNION ALL über alle bekannten Typen |
| `(n:Label)` | ✓ | Bildet auf die registrierte Tabelle für diesen GraphQL-Typ ab |
| `(n:Label {prop: val})` | ✓ | Inline-Eigenschaftsfilter wird zu WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Gerichtet, ein Hop |
| `(a)<-[:TYPE]-(b)` | ✓ | Rückwärts-Traversierung; Join-Spalten vertauscht |
| `(a)-[]->(b)` | ✓ | Beliebige gerichtete Beziehung a→b; UNION ALL bei mehreren passenden Typen |
| `(a)-[]-(b)` | ✓ | Bidirektional; expandiert zu UNION ALL aller Vorwärts- und Rückwärtsbeziehungen |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Variable Länge mit Obergrenze; rekursive CTE bei Selbstreferenz, sonst flacher JOIN |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Variable Länge ohne Obergrenze; läuft bis zur maximalen Tiefe (siehe unten) |
| `(a)-[]->(b)-[]->(c)` | ✓ | Mehrstufige verkettete JOINs |
| `(n:DomainLabel)` | ✓ | Domänen-Label → UNION-ALL-Subquery über alle Typen in der Domäne |
| `(n:A\|B)` | ✓ | Label-Alternation → Ad-hoc-Domäne in die Label-Map injiziert; UNION ALL über passende Typen |
| `shortestPath(…)` | ✓ | Flacher JOIN bei heterogenen Endpunkten; WITH-RECURSIVE-CTE bei gleichem Typ/Selbstreferenz |
| `allShortestPaths(…)` | ✓ | Wie shortestPath, aber ohne LIMIT 1 |

### Ausdrücke und Prädikate {: #expressions-and-predicates }

| Funktion | Status | SQL-Abbildung |
| --------- | -------- | ------------ |
| Eigenschaftszugriff `n.prop` | ✓ | `n."prop"` |
| Parameter `$name` | ✓ | Positional `$N` |
| Legacy-Parameter `{name}` | ✓ | Zur Parse-Zeit auf `$name` normalisiert |
| Vergleich `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Direkt |
| `AND`, `OR`, `NOT` | ✓ | Direkt |
| `IS NULL` / `IS NOT NULL` | ✓ | Direkt |
| `IN [list]` | ✓ | SQL IN; Cypher-`[...]`-Klammersyntax zu `(...)` umgeschrieben |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` Regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Korrelierte `EXISTS (SELECT 1 FROM …)`-Subquery |
| `COUNT { MATCH … }` | ✓ | Korrelierte `(SELECT count(*) FROM …)`-Subquery |
| `COLLECT { MATCH … RETURN x }` | ✓ | Korrelierte `ARRAY(SELECT x FROM …)`-Subquery |
| `id(n)` | ✓ | Die dauerhafte ganzzahlige ID des Knotens: dieselbe, die Bolt für ihn sendet und eine GDS-Prozedur als `nodeId` liefert. Keine zwei Knoten teilen sich eine, gleich welches Label sie haben. Der Schlüssel ist eine Eigenschaft (`n._id`). `elementId(n)` ist dieselbe ID als Text |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Zur Kompilierzeit zum String-Literal `'REL_TYPE'` aufgelöst; keine Laufzeitspalte |
| `length(p)` | ✓ | `_t.hops` bei rekursiven CTE-Pfaden; `1` bei flachen JOIN-Pfaden |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Direkt (gesuchte und einfache Formen) |
| Implizites GROUP BY | ✓ | Nicht aggregierte RETURN-Elemente werden zu GROUP-BY-Schlüsseln, wenn ein Element ein Aggregat enthält |

### Map-Projektionen {: #map-projections }

| Syntax | SQL-Abbildung |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, aus dem Schema expandiert |
| `n { .*, extra: expr }` | Alle Schema-Eigenschaften plus benannter Schlüssel; kombinierte MAP |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Objekteigenschaften.** Eine Spalte mit einem deklarierten Objekt (dem eingebetteten Objekt eines Remote-GraphQL-Typs oder jeder mit Objektfeldern registrierten Spalte) ist eine Map-Eigenschaft: `RETURN n.address` liefert sie als Map, in welcher Form die Engine sie auch zurückgibt, und der Knoten `n` trägt sie unter seinen Eigenschaften. Ein Remote-GraphQL-Feld, das auf einen registrierten Typ zeigt, ein Objekt oder eine Liste, ist keine Eigenschaft; es wird über seine Beziehung erreicht.

### Aggregationsfunktionen {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | direkt |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | direkt |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### String-Funktionen {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | direkt |
| `replace(x, a, b)` | direkt |
| `reverse(x)` | direkt |
| `split(x, d)` | direkt |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (0→1-Index) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Typkonvertierungsfunktionen {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | `TRY_CAST`-Varianten |

### Mathematikfunktionen {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (natürlicher Logarithmus) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | unverändert durchgereicht |

### Listenfunktionen {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### Listen-Comprehensions {: #list-comprehensions }

| Syntax | SQL-Abbildung |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Muster-Comprehensions {: #pattern-comprehensions }

| Syntax | SQL-Abbildung |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | Typ aus dem Modell abgeleitet; gleiche ARRAY-Subquery-Form |

### Korrelierte CALL-Subqueries {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` übersetzt sich zu `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Regeln:

- Die Variable aus dem äußeren Gültigkeitsbereich (`x`) muss in `WITH` erscheinen
- Mehrere importierte Variablen (`WITH a, b`) werden unterstützt
- Die erste Beziehung im inneren MATCH, deren Quelle eine lateral gebundene Variable ist, bestimmt das innere `FROM` und die Join-Bedingung
- Nicht korrelierte Top-Level-`CALL { ... }`-Blöcke (ohne `WITH`) werden von `cypher_calls_to_sql_list` behandelt

---

## Writes

Cypher unterstützt drei Schreibmuster über den `/data/cypher`-Endpunkt, ausgeführt von `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

Eigenschaftsnamen werden über Domänenpräfix-Entfernung und Alias-Auflösung auf Spalten abgebildet; Cypher-Skalarwerte werden auf den Zielspaltentyp konvertiert. Der Antwortkörper enthält eine `affected_rows`-Zählung.

Die Eigenschaft eines Knotens ist der veröffentlichte Name seiner Spalte: der Alias der Spalte, wenn sie einen hat, sonst der Name nach der Namenskonvention, der Name, unter dem GraphQL und SQL sie lesen, in `MATCH`, `RETURN`, `CREATE`, `SET` und `MERGE` gleichermaßen.

Ein Name, der keine Eigenschaft des Labels ist, ist überall dort null, wo er gelesen wird (`WHERE`, `RETURN`, `ORDER BY`, jeder Ausdruck), so wie eine fehlende Eigenschaft in Neo4j. Eine Spalte, die das Label nicht veröffentlicht (eine gesteuerte Objektspalte) oder die die Rolle nicht sehen darf, liest sich genauso, als null ohne Hinweis darauf, dass sie existiert. Ein Write ist nie stillschweigend. `CREATE` oder `SET` eines solchen Namens wird mit `<Label> has no property <name>` abgelehnt.

Jeder Knoten hat eine eingebaute Eigenschaft, `_id`, die sein Schlüssel ist. Sie ist der Wert der Schlüsselspalte oder bei einem zusammengesetzten Schlüssel die Identität des Knotens, `Label|v1|v2` (jede Schlüsselspalte in Schlüsselreihenfolge, ein `|` oder `\` in einem Wert durch ein `\` maskiert). `_id` funktioniert in `WHERE`, `RETURN` und `ORDER BY`, und jeder zurückgegebene Modellknoten trägt sie unter seinen Eigenschaften. Ein Knoten, den eine Graph-Sitzung angelegt hat, hat keinen Schlüssel, den eine Anweisung geschrieben hat. Er wird mit den Eigenschaften beantwortet, die er erhalten hat (`CREATE (:X {prop: 42})` gibt `(:X {prop: 42})` zurück), und seine `_id` ist das eigene Handle der Sitzung darauf. Wo die eigene Spalte `_id` einer Quelle der Schlüssel ist, wie bei einer MongoDB-Collection, liest die eingebaute Eigenschaft denselben Wert.

Regeln:

- Das Label muss auf genau eine registrierte Tabelle aufgelöst werden. Mehrdeutige oder unbekannte Labels sind harte Fehler; kein Fuzzy-Matching. Neue Labels oder Typen können nicht über Cypher erstellt werden.
- Jeder Write ist an die Schreibbeschränkungen der Zieltabelle gebunden: Die Rolle braucht das Recht `write` und eine Berechtigung für die Operation, und die geschriebenen Spalten müssen in der Berechtigung stehen. Eine Rolle ohne diese wird zur Kompilierzeit abgelehnt.
- Der zugrunde liegende Quellconnector muss DML unterstützen. Nur-Lese-Quellen (Trino-föderiert, Iceberg ohne Delta-Connector) lehnen Writes zur Übersetzungszeit ab.
- Eine Beziehung, die auf einem Fremdschlüssel oder auf Spalten einer ihrer Endtabellen beruht, ist schreibgeschützt. Ein Write darauf wird mit Namen abgelehnt.
- Eine Beziehung, die auf einer registrierten Junction-Tabelle beruht, ist als Kante beschreibbar. `CREATE (a)-[:TYPE]->(b)` fügt die Junction-Zeile ein, wenn beide Enden in der Anweisung bereits gematcht sind; `DELETE` einer solchen Kante löscht diese Zeile; `SET` ihrer Eigenschaften aktualisiert sie. Der Write wird genau wie jeder andere Write auf der Junction-Tabelle gesteuert: Schreibbeschränkungen, Zeilenregeln, Maskierungen und die Zulassung der Rolle gelten alle. Ein Beziehungstyp, den das Modell nicht registriert, oder einer, der zwischen anderen Labels als den beiden verbundenen Knoten registriert ist, wird mit Namen abgelehnt. Beide Endknoten müssen in derselben Anweisung gematcht sein; ein Beziehungs-Write legt seine Endknoten nie an.
- Writes durchlaufen die vollständige Write-Pipeline: RLS-Injektion und Post-Mutation-Hooks (Response-Cache-Invalidierung, Markierung materialisierter Sichten als veraltet, Kafka-Change-Events, Hot-Table-Reload).
- `MERGE` wird zu MATCH und dann CREATE umgeschrieben, unter denselben Write-Regeln wie oben. Es ist ein gesteuerter Modell-Write, wenn das Ergebnis-Label genau eine Modelltabelle nennt, und sonst flüchtig.
- `DETACH DELETE` eines Modellknotens wird gesteuert, wenn sein Label genau eine Modelltabelle nennt und jede abgelöste Beziehung eine registrierte Junction-Zeile ist. Eine Fremdschlüssel-Beziehung kann nicht abgelöst werden und wird mit Namen abgelehnt.
- `REMOVE n:Label` nimmt einem Knoten ein Sitzungs-Label. `REMOVE` von Eigenschaften eines Modellknotens wird abgelehnt.

---

## Protokollzugriff {: #protocol-access }

Cypher erreicht dieselbe geregelte Pipeline über zwei Transporte:

- **HTTP.** `POST /data/cypher` mit einem JSON-Body (`{"query": "...", "params": {...}}`). Gibt typisierte Zeilen zurück, oder `affected_rows` bei Writes. Graph-Variablen in der `RETURN`-Klausel serialisieren als JSON: Knoten tragen `id`, `label`, `tableLabel` und `properties`; Kanten tragen `identity`, `start`, `end`, `type`, `properties`, `startNode` und `endNode`; Pfade tragen `nodes`, `edges` und `length`/`hops`. Registrierte Commands sind hier ebenfalls aufrufbar über `CALL fn(args) YIELD col1, col2`, und positionale Argumente werden der Reihe nach auf die deklarierten Argumentnamen des Commands abgebildet.
- **Bolt.** Ein Neo4j-kompatibler Binärprotokoll-Server (PackStream-Codec, Chunked Framing), der es Neo4j Browser, Bloom und Bolt-Treibern ermöglicht, Cypher über den föderierten Graphen auszuführen. Er startet, wenn `PROVISA_BOLT_PORT` auf einen von null verschiedenen Wert gesetzt ist, und ist standardmäßig deaktiviert; setzen Sie `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` für TLS. Bolt-Auth bildet Principal auf Benutzer und Datenbank auf Rolle ab: `SHOW DATABASES` listet einen Eintrag pro (Sicht × Rolle)-Paar auf, benannt `provisa_<role>` (Geschäftsdomänen) oder `provisa_ops_<role>` (mit System-/Meta-/Ops-Domänen); `:use` wählt die aktive Rolle und Sicht aus. Beziehungen erhalten dauerhafte Integer-IDs über eine `rel_ids`-Tabelle, die das `node_ids`-Design widerspiegelt. Registrierte Commands sind mit `CALL command(args)` aufrufbar, und positionale Argumente werden der Reihe nach auf deklarierte Argumentnamen abgebildet; `CALL dbms.*` / `CALL db.*`-Prozeduren haben Vorrang.

### Graph-Analytics {: #graph-analytics }

Graph-Algorithmen laufen über die Prozeduren der Bibliothek Neo4j Graph Data Science, aufgerufen mit `CALL` über HTTP oder Bolt unter ihren Neo4j-Namen. Projizieren Sie einen benannten Graphen, führen Sie einen Algorithmus darauf aus und ordnen Sie das Ergebnis dann Ihren Knoten zu.

| Prozedur | Was sie tut |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projiziert einen Graphen aus zwei Cypher-Abfragen: eine liefert die `id` jedes Knotens, die andere `source` und `target` jeder Beziehung |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projiziert alle Knoten der genannten Labels und die Beziehungen der genannten Typen zwischen ihnen. Schreiben Sie ein Label mit seiner Domain, wie in `'PetStore:Pets'` |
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
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Führt `gds.pageRank` aus und setzt den Wert jedes Knotens als Eigenschaft auf den Knoten, in Ihrer Graph-Sitzung |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Führt `gds.wcc` aus und setzt die Komponente jedes Knotens als Eigenschaft auf den Knoten, in Ihrer Graph-Sitzung |
| `gds.util.asNode` | Gibt den Knoten zurück, für den eine `nodeId` steht |
| `gds.util.asNodes` | Gibt die Knoten zurück, für die eine Liste von `nodeId`-Werten steht, in der Reihenfolge der Liste |

Jeder Algorithmus hat diese drei Modi. `gds.pageRank.stream` liefert eine Zeile pro Knoten, `gds.pageRank.stats` eine Zusammenfassung des Laufs, und `gds.pageRank.mutate` setzt das Ergebnis als Eigenschaft im projizierten Graphen. `gds.pageRank` und `gds.wcc` haben einen vierten: `gds.pageRank.write` und `gds.wcc.write` setzen das Ergebnis als Eigenschaft auf den Knoten selbst, gehalten in Ihrer [Graph-Sitzung](#graph-session). `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` und `gds.spanningTree` laufen wie in Neo4j nur über ungerichtete Beziehungen: Projizieren Sie diese mit `gds.graph.project` und `{orientation: 'UNDIRECTED'}`. Eine GDS-Prozedur, die nicht in der Tabelle steht, wird namentlich abgelehnt.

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

## Graph-Sitzung {: #graph-session }

Jeder Principal hat einen Sitzungsgraphen, den seine Bolt-Verbindungen, HTTP-Cypher-Anfragen und MCP-Aufrufe teilen. In dieser Sitzung können Sie Knoten und Beziehungen anlegen, die nur in der Sitzung existieren, nur für diesen Principal sichtbar sind, und sie in derselben Abfrage neben Ihren gesteuerten Modelldaten lesen.

### Flüchtige Knoten anlegen {: #creating-ephemeral-nodes }

Ein `CREATE`, das ein Label nennt, das das Modell nicht registriert, erzeugt einen flüchtigen Knoten. Labels folgen derselben Konvention `Domain:Table` wie Modellknoten, mit einer reservierten Domäne, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

Das erste freie Label in einem `CREATE` wird zur Speichertabelle des Knotens in der Sitzungsdomäne. Jedes weitere Label ist ein Tag: Es kommt in eine Sitzungstabelle `node_labels`, sodass `MATCH (n:Tag)` den Knoten findet und `labels(n)` alle seine Labels auflistet. Ein `CREATE`, das ein Domänen-Label nennt, wird mit Namen abgelehnt; Sitzungsknoten treten nie einer gesteuerten Domäne bei.

Ein `CREATE`, das genau eine Modelltabelle und keine freien Labels nennt, ist wie bisher ein gesteuerter Modell-Write.

### Flüchtige Beziehungen anlegen {: #creating-ephemeral-relationships }

Eine flüchtige Beziehung kann jeden Typnamen tragen. Wenn ihr Typname einem registrierten Junction-Typ entspricht und beide Endknoten gematchte Modellknoten sind, ist sie ein gesteuerter Junction-Write (siehe §Writes). Jede andere Beziehung, mit einem flüchtigen Ende oder einem Typ, den das Modell nicht registriert, gilt nur für die Sitzung.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

Die Zeile `Customer` wird gesteuert; `Note` und `HAS_NOTE` gibt es nur in der Sitzung.

### Sitzungsdaten neben gesteuerten Daten lesen {: #reading-session-data-beside-governed-data }

Ein `MATCH` auf einem Label mit Sitzungstreffern wird so erweitert, dass es diese Treffer neben den Zeilen des Modells einschließt, unter der Governance der Rolle. Labels ohne Sitzungstreffer werden genau wie bisher kompiliert, und für eine Sitzung ohne flüchtige Objekte ändert sich nichts.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Enthält die Sitzung `Note`-Knoten, gibt dies Modellkunden zurück, verbunden mit ihren Sitzungsnotizen. Die gesteuerten `Customer`-Zeilen werden wie immer unter den Zeilenregeln und Maskierungen der Rolle gelesen.

`labels(n)` gibt bei einem Modellknoten sein `Domain:Table` zurück und dazu alle Sitzungs-Tags, die Sie mit `SET n:Tag` hinzugefügt haben. Bei einem flüchtigen Knoten gibt es die Labels zurück, die das `CREATE` ihm gegeben hat.

### Labels auf lebenden Knoten hinzufügen und entfernen {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` fügt jedem Knoten in der Sitzung ein Label hinzu. Bei einem Modellknoten hält es ein Sitzungs-Tag fest; das Modell selbst ändert sich nicht. `REMOVE n:Label` entfernt ein Sitzungs-Tag von einem Modellknoten oder ein beliebiges Label von einem flüchtigen Knoten. Label-Writes auf Modellknoten enden mit der Sitzung.

### Reichweite der Sitzung {: #session-scope }

Die Sitzung gehört dem Principal auf jeder Oberfläche: Bolt, HTTP-Cypher und MCP. Sie wird pro Principal gespeichert und nach ihrer letzten Nutzung `temp_tables.graph_session_retention_days` lang aufbewahrt. Sie endet, wenn der Principal sie leert, wenn sich die Rechte des Principals ändern oder wenn die Aufbewahrung abläuft.

Eine temporäre SQL-Tabelle gehört zu ihrer eigenen Verbindung und ist nicht Teil der Graph-Sitzung; nur die Graph-Sitzung wird über die Verbindungen eines Principals geteilt.

### Die Sitzung leeren {: #clearing-the-session }

Leeren Sie die Sitzung auf der Cypher-Seite (`DELETE /data/cypher/session`) oder über das MCP-Tool. Bolt hat dafür keine Prozedur.

---

## Einschränkungen {: #limitations }

### Designbeschränkungen {: #design-constraints }

1. **Unterstützte Write-Klauseln:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Jede wird als gesteuerter Tabellen-Write ausgeführt. `MERGE` führt MATCH und dann CREATE unter denselben Write-Regeln aus. `DETACH DELETE` wird gesteuert, wenn der Knoten ein exaktes Modellziel hat und jede abgelöste Beziehung eine registrierte Junction ist. `REMOVE n:Label` entfernt ein Sitzungs-Label; `REMOVE` von Eigenschaften eines Modellknotens wird abgelehnt. APOC-Prozeduren werden nicht unterstützt.

2. **Beziehungseigenschaften gibt es nur auf Junction-gestützten Kanten.** Eine über ein Fremdschlüssel-Spaltenpaar deklarierte Kante existiert nur als Join-Metadaten im Modell und speichert keine Attribute, also bedeutet `WHERE r.since > 2020` oder `RETURN r.weight` auf ihr nichts. Eine über eine Verknüpfungstabelle deklarierte Kante trägt sie dagegen. Die übrigen Spalten der Assoziationstabelle sind die Eigenschaften der Beziehung, und `RETURN r` gibt sie zurück. Ein `WHERE` auf einer davon wird zu einem Prädikat auf dem Junction-Alias kompiliert und schränkt damit die Traversierung selbst ein, statt Zeilen nach dem Zusammenbau zu filtern. Die Verknüpfungstabelle fällt aus der Knotenseite des Graphschemas, denn hier ist sie eine Kante und überall sonst eine Tabelle.

3. **Bidirektionale Traversierung** `(a)-[]-(b)` wird zum UNION ALL aus Vorwärts- und Rückwärtsrichtung jeder passenden gerichteten Beziehung im Modell umgeschrieben. Jede Beziehung im Modell hat eine Richtung, und die bidirektionale Syntax ist Zucker, der zu beiden aufgelöst wird. Die zusätzlichen Zweige entstehen auf der äußersten Abfrageebene. Ein späteres MATCH-Muster derselben Abfrage wird nicht über die Zweige dupliziert, was bidirektionale Muster in einer Abfrage mit mehreren MATCH-Klauseln einschränkt.

4. **Ein unbegrenzter Pfad stoppt bei der maximalen Tiefe.** Ein Muster variabler Länge ohne Obergrenze (`[*]`, `[*2..]` oder ein unbegrenzter `shortestPath`) läuft bis zur maximalen Tiefe, standardmäßig 1000 Hops. Ein Lauf nimmt dieselbe Beziehung in einem Pfad nie zweimal, sodass er auf einem endlichen Graphen von selbst endet. Die Grenze ist ein Sicherheitsnetz. Ein Lauf, der sie erreicht und noch weitergehen könnte, schlägt mit `variable-length path exceeded the maximum depth 1000` fehl; Sie erhalten nie eine stillschweigend abgeschnittene Antwort. Schreiben Sie eine Obergrenze (`[*..10]`), wenn Sie wissen, wie tief die Daten reichen.

   Das Maximum ist die Betreibereinstellung `server.limits.graph_depth_limit` (Umgebungsvariable `PROVISA_GRAPH_DEPTH_LIMIT`). Sie wirkt ab der nächsten Abfrage, und SPARQL-Eigenschaftspfade teilen sie.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Verhaltenshinweise {: #behaviour-notes }

5. **`shortestPath` bei nicht selbstreferentiellen Pfaden verwendet einen flachen JOIN ohne Hops-Sortierung.** Unterscheiden sich Start- und Endtyp und hat das Schema keine selbstreferentielle Beziehung, erzeugt der Übersetzer eine flache JOIN-Kette entlang des kürzesten Schemapfads. Dieser Codepfad verfolgt keine Hops, also erzeugt er kein `ORDER BY hops`. Das Ergebnis ist der strukturell kürzeste Schemapfad. Er kann vom kürzesten Pfad durch die Daten über mehrere Zeilen abweichen.

6. **Mehrere Schemapfade erzeugen `UNION ALL`.** Wenn zwei Schemapfade gleicher Hop-Anzahl denselben Start- und Endtyp verbinden (z. B. `Person -[WORKS_AT]-> Company` und `Person -[MANAGES]-> Company`), werden beide als `UNION ALL`-Zweige emittiert. Eine Deduplizierung von Zeilen, die in beiden Zweigen erscheinen, erfolgt nicht.

7. **Ein `RelationshipMapping` pro Quelle→Ziel-Paar und rel_type-Kombination.** Wenn zwei GraphQL-Felder auf demselben Quelltyp denselben `rel_type`-String (nach Großschreibung) zum selben Zieltyp erzeugen, überschreibt die zweite Registrierung die erste in `CypherLabelMap.relationships`. Der Beziehungsschlüssel enthält Quell- und Zieltyp-Namen, daher erhalten unterschiedliche Quelle/Ziel-Paare mit demselben Typnamen jeweils einen eigenen Eintrag und sind nicht betroffen.

8. **`WITH`-Klausel-CTEs werden `_w0`, `_w1`, … benannt.** Namen werden positional innerhalb eines einzelnen Übersetzungsaufrufs vergeben. Das Zusammensetzen mehrerer übersetzter Abfragen (z. B. in einem Batch) kann bei naiver Verkettung zu kollidierenden CTE-Namen führen.

### Ausdrucks- und Musterabdeckung {: #expression-and-pattern-coverage }

Cypher-Ausdrücke werden in einen AST geparst und Knoten für Knoten zu SQL abgesenkt (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). Die Grammatik folgt dem Präzedenzturm `oC_Expression` von openCypher. Unterstützt: Literale, Parameter, Eigenschaftszugriff, `n.prop`, Index und Slice, Arithmetik (`+ - * / % ^`), Vergleich, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, boolesches `AND` / `OR` / `XOR` / `NOT`, `CASE`, Listen- und Map-Literale, Listen- und Muster-Comprehensions (einschließlich der `p = (…)`-Pfadbindung), Map-Projektion, `reduce`, die Quantoren `all` / `any` / `none` / `single`, existenzielle Subqueries und Funktionsaufrufe.

9. **Labels sind fest; Sie können keine Objekttypen über Cypher erstellen.** Ein Label wird zu einer bekannten Domäne, einem bekannten Objekttyp oder einem qualifizierten `domain:object_type` aufgelöst, der geschlossenen Menge, die das registrierte Schema definiert. Cypher führt nie ein neues Label oder einen neuen Typ ein. Instanzen können Sie nur von Typen anlegen, die in einer beschreibbaren Datenquelle bereits definiert sind: `CREATE` schreibt Zeilen in eine solche Tabelle (siehe §Writes) und kann kein neues Label und keinen neuen Typ definieren. Beide Label-Formen werden akzeptiert und bedeuten denselben Test, das Postfix `n:Label` und das ausführliche `n IS :Label` (mit der Verneinung `n IS NOT :Label`). Ein qualifiziertes Label schreibt man `n:domain:object_type`.

10. **`shortestPath` und `allShortestPaths` funktionieren nur innerhalb von `MATCH`.** In einem Muster (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) werden sie zu einer `WITH RECURSIVE`-CTE übersetzt und brauchen gelabelte Start- und Zielknoten. In Ausdrucksposition werden sie nicht unterstützt, zum Beispiel `RETURN shortestPath((a)-[*]->(b))` oder `WHERE length(shortestPath((a)-[*]->(b))) < 5`. Die rekursive Umschreibung geht von der `MATCH`-Klausel aus, und es gibt keine korrelierte Unterabfrage, die sie tragen könnte.

11. **Listen-Comprehensions, `REDUCE` und Quantoren arbeiten mit Listenwerten; Muster-Comprehensions traversieren.** `reduce(...)`, `all/any/none/single(...)` und die Listen-Comprehension `[x IN list | …]` arbeiten über einem Listenausdruck und werden auf die Listenfunktionen höherer Ordnung der Engine abgesenkt. Selbst durchlaufen sie den Graphen nicht. Die **Muster**-Comprehension `[(a)-[:R]->(b) WHERE p | e]` traversiert dagegen: Ihr Graphmuster wird als korrelierte Unterabfrage angesprochen, also ist ihre Quelle eine Traversierung. Um Traversierungsergebnisse in die Listenformen zu speisen, nutzen Sie `nodes(p)` / `relationships(p)` / `collect(...)` oder direkt eine Muster-Comprehension.
