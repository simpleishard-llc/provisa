# Supporto query Cypher {: #cypher-query-support }

Provisa traduce un sottoinsieme di openCypher in SQL tramite il modulo `provisa/cypher/`. Le query vengono analizzate da un parser custom recursive-descent (nessuna libreria Cypher esterna), risolte contro il modello, ed emesse come SQL, poi instradate al motore di esecuzione target.

## Funzionalità implementate {: #implemented-features }

### Clausole {: #clauses }

| Clausola | Stato | Note |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Pattern nodo con etichette, variabili, proprietà inline |
| `OPTIONAL MATCH` | ✓ | Emette LEFT JOIN |
| `WHERE` | ✓ | Supporto completo di espressioni; applicato dopo MATCH |
| `RETURN` | ✓ | Star, accesso proprietà, espressioni, alias |
| `RETURN DISTINCT` | ✓ | Emette SELECT DISTINCT |
| `WITH` | ✓ | Emette una CTE nominata (`_w0`, `_w1`, …); supporta `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Mappa a SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | Union ricorsiva tra sotto-AST |
| `CALL { … }` | ✓ | Decomposizione della subquery call top-level via `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Subquery correlata → `CROSS JOIN LATERAL`; vedi §CALL correlata |
| `CALL db.labels()` | ✓ | Restituisce le etichette dei nodi dal modello; nessuna traduzione SQL |
| `CALL db.relationshipTypes()` | ✓ | Restituisce i tipi di relazione dal modello |
| `CALL db.propertyKeys()` | ✓ | Restituisce tutti i nomi delle chiavi di proprietà su tutti i tipi nodo |
| `UNWIND` | ✓ | Espansione array-a-righe; il primo elemento diventa FROM, i successivi diventano CROSS JOIN UNNEST |

### Pattern Match {: #match-patterns }

| Pattern | Stato | Note |
| --------- | -------- | ------- |
| `(n)` (nodo senza etichetta) | ✓ | UNION ALL su tutti i tipi conosciuti |
| `(n:Label)` | ✓ | Mappa alla tabella registrata per quel tipo GraphQL |
| `(n:Label {prop: val})` | ✓ | Filtro proprietà inline diventa WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Diretto, singolo hop |
| `(a)<-[:TYPE]-(b)` | ✓ | Attraversamento all'indietro; colonne di join invertite |
| `(a)-[]->(b)` | ✓ | Qualsiasi relazione diretta a→b; UNION ALL se più tipi corrispondono |
| `(a)-[]-(b)` | ✓ | Bidirezionale; si espande a UNION ALL di tutte le relazioni forward e backward |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Lunghezza variabile con limite superiore; CTE ricorsiva per self-referenziale, JOIN piatto altrimenti |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Lunghezza variabile senza limite superiore; percorre fino alla profondità massima (vedi sotto) |
| `(a)-[]->(b)-[]->(c)` | ✓ | JOIN concatenati multi-hop |
| `(n:DomainLabel)` | ✓ | Etichetta di dominio → subquery UNION ALL su tutti i tipi nel dominio |
| `(n:A\|B)` | ✓ | Alternanza di etichette → dominio ad-hoc iniettato nella mappa etichette; UNION ALL sui tipi corrispondenti |
| `shortestPath(…)` | ✓ | JOIN piatto per endpoint eterogenei; CTE WITH RECURSIVE per stesso-tipo/self-referenziale |
| `allShortestPaths(…)` | ✓ | Come shortestPath senza LIMIT 1 |

### Espressioni e predicati {: #expressions-and-predicates }

| Funzionalità | Stato | Mapping SQL |
| --------- | -------- | ------------ |
| Accesso proprietà `n.prop` | ✓ | `n."prop"` |
| Parametri `$name` | ✓ | Posizionale `$N` |
| Parametri legacy `{name}` | ✓ | Normalizzato a `$name` al momento del parsing |
| Confronto `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Diretto |
| `AND`, `OR`, `NOT` | ✓ | Diretto |
| `IS NULL` / `IS NOT NULL` | ✓ | Diretto |
| `IN [list]` | ✓ | SQL IN; sintassi a parentesi quadre `[...]` di Cypher riscritta come `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Subquery correlata `EXISTS (SELECT 1 FROM …)` |
| `COUNT { MATCH … }` | ✓ | Subquery correlata `(SELECT count(*) FROM …)` |
| `COLLECT { MATCH … RETURN x }` | ✓ | Subquery correlata `ARRAY(SELECT x FROM …)` |
| `id(n)` | ✓ | L'id intero permanente del nodo: quello che Bolt invia per esso e che una procedura GDS restituisce come `nodeId`. Due nodi non hanno mai lo stesso, qualunque sia la loro etichetta. La chiave è una proprietà (`n._id`). `elementId(n)` è lo stesso id come testo |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Risolto a tempo di compilazione a un literal stringa `'REL_TYPE'`; nessuna colonna runtime |
| `length(p)` | ✓ | `_t.hops` per path CTE ricorsivi; `1` per path JOIN piatto |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Diretto (forme searched e simple) |
| GROUP BY implicito | ✓ | Gli elementi RETURN non aggregati diventano chiavi GROUP BY quando un elemento qualsiasi ha un aggregato |

### Proiezioni map {: #map-projections }

| Sintassi | Mapping SQL |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, espanso dallo schema |
| `n { .*, extra: expr }` | Tutte le proprietà dello schema più chiave nominata; MAP combinata |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Proprietà oggetto.** Una colonna che contiene un oggetto dichiarato (l'oggetto incorporato di un tipo GraphQL remoto, o qualsiasi colonna registrata con campi oggetto) è una proprietà mappa: `RETURN n.address` la restituisce come mappa, in qualunque forma la restituisca il motore, e il nodo `n` la porta tra le sue proprietà. Un campo GraphQL remoto che punta a un tipo registrato, un oggetto o una lista, non è una proprietà; si raggiunge attraverso la sua relazione.

### Funzioni di aggregazione {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | diretto |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | diretto |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### Funzioni stringa {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | diretto |
| `replace(x, a, b)` | diretto |
| `reverse(x)` | diretto |
| `split(x, d)` | diretto |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (indice 0→1) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Funzioni di conversione tipo {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | varianti `TRY_CAST` |

### Funzioni matematiche {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (logaritmo naturale) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | passate direttamente |

### Funzioni lista {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### List Comprehension {: #list-comprehensions }

| Sintassi | Mapping SQL |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Pattern Comprehension {: #pattern-comprehensions }

| Sintassi | Mapping SQL |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | tipo inferito dal modello; stessa forma subquery ARRAY |

### Subquery CALL correlate {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` si traduce in `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Regole:

- La variabile di scope esterno (`x`) deve comparire in `WITH`
- Sono supportate più variabili importate (`WITH a, b`)
- La prima relazione nel MATCH interno la cui sorgente è una variabile lateral-bound determina il `FROM` interno e la condizione di join
- I blocchi `CALL { ... }` top-level non correlati (senza `WITH`) sono gestiti da `cypher_calls_to_sql_list`

---

## Scritture {: #writes }

Cypher supporta tre pattern di scrittura tramite l'endpoint `/data/cypher`, eseguiti da `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

I nomi delle proprietà mappano a colonne tramite lo strip del prefisso di dominio e la risoluzione degli alias; i valori scalari Cypher vengono convertiti al tipo della colonna target. Il corpo della risposta porta un conteggio `affected_rows`.

La proprietà di un nodo è il nome pubblicato della sua colonna: l'alias della colonna quando ne ha uno, altrimenti il nome secondo la convenzione di denominazione, il nome con cui la leggono GraphQL e SQL, in `MATCH`, `RETURN`, `CREATE`, `SET` e `MERGE` allo stesso modo.

Un nome che non è proprietà dell'etichetta è null ovunque venga letto (`WHERE`, `RETURN`, `ORDER BY`, qualsiasi espressione), come lo è una proprietà mancante in Neo4j. Una colonna che l'etichetta non pubblica (una colonna oggetto governata) o che il ruolo non può vedere si legge allo stesso modo, come null senza alcun segno che esista. Una scrittura non è mai silenziosa. `CREATE` o `SET` di un tale nome viene rifiutato con `<Label> has no property <name>`.

Ogni nodo ha una proprietà predefinita, `_id`, che è la sua chiave. È il valore della colonna chiave, oppure, per una chiave composta, l'identità del nodo, `Label|v1|v2` (ogni colonna chiave nell'ordine della chiave, con un `|` o `\` in un valore preceduto da un `\`). `_id` funziona in `WHERE`, `RETURN` e `ORDER BY`, e ogni nodo del modello restituito lo porta tra le sue proprietà. Un nodo creato da una sessione grafo non ha una chiave scritta da un'istruzione. Viene restituito con le proprietà che gli sono state date (`CREATE (:X {prop: 42})` restituisce `(:X {prop: 42})`), e il suo `_id` è l'handle proprio della sessione su di esso. Dove la colonna `_id` di una sorgente è la chiave, come lo è per una collection MongoDB, la proprietà predefinita legge lo stesso valore.

Regole:

- L'etichetta deve risolvere esattamente a una tabella registrata. Etichette ambigue o sconosciute sono errori bloccanti; nessun matching fuzzy. Non è possibile creare nuove etichette o tipi tramite Cypher.
- Ogni scrittura è vincolata alle restrizioni di scrittura della tabella target: il ruolo ha bisogno del diritto `write` e di un'autorizzazione per l'operazione, e le colonne scritte devono essere nell'autorizzazione. Un ruolo che non le ha viene rifiutato a tempo di compilazione.
- Il connettore dell'origine sottostante deve supportare DML. Le origini di sola lettura (federate via Trino, Iceberg senza connettore Delta) rifiutano le scritture a tempo di traduzione.
- Una relazione basata su una chiave esterna o su colonne di una delle sue tabelle terminali è in sola lettura. Scriverne una viene rifiutato indicandola per nome.
- Una relazione basata su una tabella di giunzione registrata è scrivibile come arco. `CREATE (a)-[:TYPE]->(b)` inserisce la riga di giunzione quando entrambe le estremità sono già associate nell'istruzione; `DELETE` di un tale arco elimina quella riga; `SET` delle sue proprietà la aggiorna. La scrittura è governata esattamente come qualsiasi altra scrittura sulla tabella di giunzione: si applicano restrizioni di scrittura, regole di riga, maschere e l'ammissione del ruolo. Un tipo di relazione che il modello non registra, o registrato tra etichette diverse dai due nodi che unisce, viene rifiutato per nome. Entrambi i nodi terminali devono essere associati nella stessa istruzione; la scrittura di una relazione non crea mai i suoi nodi terminali.
- Le scritture passano attraverso l'intera pipeline di scrittura: iniezione RLS e hook post-mutation (invalidazione della cache di risposta, marcatura stale delle viste materializzate, eventi di modifica Kafka, ricarica hot-table).
- `MERGE` viene riscritto in MATCH poi CREATE con le stesse regole di scrittura sopra. È una scrittura governata del modello quando l'etichetta del risultato nomina esattamente una tabella del modello, ed effimera altrimenti.
- `DETACH DELETE` di un nodo del modello è governato quando la sua etichetta nomina esattamente una tabella del modello e ogni relazione che stacca è una riga di giunzione registrata. Una relazione a chiave esterna non può essere staccata e viene rifiutata per nome.
- `REMOVE n:Label` toglie un'etichetta di sessione da un nodo. `REMOVE` delle proprietà di un nodo del modello viene rifiutato.

---

## Accesso al protocollo {: #protocol-access }

Cypher raggiunge la stessa pipeline governata su due trasporti:

- **HTTP.** `POST /data/cypher` con un corpo JSON (`{"query": "...", "params": {...}}`). Restituisce righe tipizzate, o `affected_rows` per le scritture. Le variabili grafo nella clausola `RETURN` vengono serializzate come JSON: i nodi portano `id`, `label`, `tableLabel`, e `properties`; gli archi portano `identity`, `start`, `end`, `type`, `properties`, `startNode`, e `endNode`; i path portano `nodes`, `edges`, e `length`/`hops`. I comandi registrati sono anche invocabili qui via `CALL fn(args) YIELD col1, col2`, e gli argomenti posizionali mappano ai nomi degli argomenti dichiarati del comando in ordine.
- **Bolt.** Un server protocollo binario compatibile Neo4j (codec PackStream, framing chunked) che permette a Neo4j Browser, Bloom, e driver Bolt di eseguire Cypher sul grafo federato. Si avvia quando `PROVISA_BOLT_PORT` è impostato a un valore diverso da zero ed è disabilitato per default; imposta `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` per TLS. L'autenticazione Bolt mappa il principal a un utente e il database a un ruolo: `SHOW DATABASES` elenca una voce per ogni coppia (vista × ruolo), nominata `provisa_<role>` (domini business) o `provisa_ops_<role>` (con domini system/meta/ops); `:use` seleziona il ruolo e la vista attivi. Le relazioni ricevono ID interi durevoli tramite una tabella `rel_ids`, rispecchiando il design di `node_ids`. I comandi registrati sono invocabili con `CALL command(args)`, e gli argomenti posizionali mappano ai nomi degli argomenti dichiarati in ordine; le procedure `CALL dbms.*` / `CALL db.*` hanno la precedenza.

### Graph Analytics {: #graph-analytics }

Gli algoritmi sui grafi si eseguono con le procedure della libreria Graph Data Science di Neo4j, chiamate con `CALL` via HTTP o Bolt con i loro nomi Neo4j. Proiettate un grafo con nome, eseguite un algoritmo su di esso e poi ricollegate la risposta ai vostri nodi.

| Procedura | Cosa fa |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Proietta un grafo da due query Cypher: una restituisce l'`id` di ogni nodo, l'altra il `source` e il `target` di ogni relazione |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Proietta tutti i nodi delle label indicate e le relazioni dei tipi indicati tra di essi. Scrivete la label con il suo dominio, come in `'PetStore:Pets'` |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Elenca i vostri grafi proiettati |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Rimuove un grafo proiettato |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Assegna a ogni nodo un punteggio in base alle relazioni che portano a esso |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank in cui contano meno le relazioni dei nodi che ne hanno poche |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Assegna a ogni nodo un punteggio in base a quanti cammini minimi tra altri nodi passano per esso |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Assegna a ogni nodo un punteggio in base a quanto sono vicini i nodi che lo raggiungono |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Closeness per un grafo in parti separate: la media di 1 / distanza |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Conta le relazioni di ogni nodo |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Assegna a ogni nodo un punteggio in base ai punteggi dei nodi che portano a esso |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Trova le componenti debolmente connesse: gruppi di nodi senza relazioni tra un gruppo e l'altro |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Trova le componenti fortemente connesse: gruppi in cui ogni nodo può raggiungere tutti gli altri |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Trova comunità: gruppi con più relazioni interne di quante ne darebbe il caso |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Trova comunità come Louvain, senza lasciarne una mal connessa |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Trova comunità dando a ogni nodo l'etichetta che ha la maggior parte dei suoi vicini |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Conta i triangoli di cui fa parte ogni nodo |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Dà la quota dei vicini di un nodo che sono vicini tra loro |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Dà a ogni nodo il suo valore di core: il k più grande per cui appartiene a un gruppo in cui ogni nodo ha k relazioni |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Trova i nodi più simili in base ai nodi a cui portano le loro relazioni |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Trova i vicini più prossimi di ogni nodo in base ai valori delle proprietà di nodo indicate |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Trova il percorso più breve da un nodo a uno o più altri |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Dà la distanza tra ogni coppia di nodi uniti da un percorso |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Visita i nodi che un nodo sorgente raggiunge, prima i più vicini |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Visita i nodi che un nodo sorgente raggiunge, seguendo prima ogni ramo fino alla fine |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Trova un albero che unisce il nodo sorgente a ogni nodo che raggiunge |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Dà un percorso verso ogni nodo che un nodo iniziale raggiunge, scelto per tipo di relazione, etichetta e profondità |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Trova il percorso meno costoso tra due nodi, in base a una proprietà di relazione indicata |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Dà ogni percorso tra due nodi che non visita alcun nodo due volte, fino alla lunghezza indicata |
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Esegue `gds.pageRank` e imposta il punteggio di ogni nodo come proprietà del nodo, nella vostra sessione grafo |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Esegue `gds.wcc` e imposta la componente di ogni nodo come proprietà del nodo, nella vostra sessione grafo |
| `gds.util.asNode` | Restituisce il nodo a cui corrisponde un `nodeId` |
| `gds.util.asNodes` | Restituisce i nodi a cui corrisponde una lista di valori `nodeId`, nell'ordine della lista |

Ogni algoritmo ha queste tre modalità. `gds.pageRank.stream` restituisce una riga per nodo, `gds.pageRank.stats` restituisce un riepilogo dell'esecuzione e `gds.pageRank.mutate` imposta il risultato come proprietà nel grafo proiettato. `gds.pageRank` e `gds.wcc` ne hanno una quarta: `gds.pageRank.write` e `gds.wcc.write` impostano il risultato come proprietà sui nodi stessi, nella vostra [sessione grafo](#graph-session). `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` e `gds.spanningTree` funzionano solo su relazioni non orientate, come in Neo4j: proiettatele con `gds.graph.project` e `{orientation: 'UNDIRECTED'}`. Una procedura GDS che non è nella tabella viene rifiutata per nome.

Le procedure di similarità e di percorso se ne discostano in quattro punti. `gds.shortestPath.dijkstra` e `gds.dfs` non hanno la modalità `stats`, e `gds.allShortestPaths` ha solo `stream`. Il loro `mutate` aggiunge relazioni al grafo proiettato, del tipo indicato da `mutateRelationshipType`. `gds.knn` confronta proprietà di nodo impostate da un `mutate` precedente, perché una proiezione non ne contiene altre. Ogni relazione conta come una distanza di 1. Le tre procedure `apoc` non hanno bisogno di una proiezione: seguono le relazioni che il vostro ruolo può vedere.

Un argomento di nodo, come `sourceNode`, `targetNodes` o il nodo iniziale di una procedura `apoc`, accetta un nodo trovato dalla vostra istruzione o un id di nodo. Una colonna `path` è un percorso: un driver Bolt la legge come tale, la pagina Graph la disegna, e `nodes(path)`, `relationships(path)` e `length(path)` la leggono.

Questo esempio classifica gli animali della demo in base ai loro compagni. Inviate ogni istruzione da sola. Per prima cosa proiettate il grafo:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

La risposta indica 7 nodi e 6 relazioni. Leggete i punteggi:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` è un intero: lo stesso id che i client Neo4j ricevono per il nodo. Nelle due query lo rappresenta `id(p)`. I punteggi seguono la formula di Neo4j, quindi non sono scalati per dare somma 1. Passate `nodeId` a `gds.util.asNode` per leggere gli animali stessi:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

Per conservare i punteggi sugli animali, scriveteli. `writeProperty` dà il nome alla proprietà:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Ogni istruzione successiva della vostra sessione grafo la legge, via HTTP e via Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

Nella sorgente non viene scritto nulla e i punteggi scompaiono al termine della sessione. Lo script della sessione contiene le istruzioni che li hanno impostati. Una `writeProperty` che il modello usa già per quei nodi, come `name`, viene rifiutata.

Rimuovete il grafo quando avete finito:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

Una proiezione viene letta con il vostro ruolo, quindi contiene solo i nodi e le relazioni che potete vedere. Appartiene solo a voi e dura quanto la vostra [sessione grafo](#graph-session). Contiene la struttura del grafo: i pesi delle relazioni, le proprietà seed e i punteggi personalizzati per alcuni nodi (`sourceNodes`) vengono rifiutati.

---

## Sessione grafo {: #graph-session }

Ogni principal ha una sessione grafo, condivisa dalle sue connessioni Bolt, dalle richieste Cypher HTTP e dalle chiamate MCP. All'interno di quella sessione potete creare nodi e relazioni che esistono solo nella sessione, visibili solo a quel principal, e leggerli accanto ai dati governati del modello nella stessa query.

### Creare nodi effimeri {: #creating-ephemeral-nodes }

Un `CREATE` che nomina un'etichetta che il modello non registra produce un nodo effimero. Le etichette seguono la stessa convenzione `Domain:Table` dei nodi del modello, con un dominio riservato, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

La prima etichetta libera in un `CREATE` diventa la tabella di archiviazione del nodo nel dominio di sessione. Ogni ulteriore etichetta è un tag: va in una tabella di sessione `node_labels` così che `MATCH (n:Tag)` trovi il nodo e `labels(n)` ne elenchi tutte le etichette. Un `CREATE` che nomina un'etichetta di dominio viene rifiutato per nome; i nodi di sessione non entrano mai in un dominio governato.

Un `CREATE` che nomina esattamente una tabella del modello e nessuna etichetta libera è una scrittura governata del modello, come prima.

### Creare relazioni effimere {: #creating-ephemeral-relationships }

Una relazione effimera può portare qualsiasi nome di tipo. Quando il suo nome di tipo corrisponde a un tipo di giunzione registrato ed entrambi i nodi terminali sono nodi del modello associati, è una scrittura governata sulla giunzione (vedi §Scritture). Ogni altra relazione, con un'estremità effimera o un tipo che il modello non registra, ha ambito di sessione.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

La riga `Customer` è governata; `Note` e `HAS_NOTE` sono solo di sessione.

### Leggere i dati di sessione accanto a quelli governati {: #reading-session-data-beside-governed-data }

Un `MATCH` su un'etichetta con corrispondenze di sessione si espande per includerle accanto alle righe del modello, sotto la governance del ruolo. Le etichette senza corrispondenze di sessione vengono compilate esattamente come prima, e nulla cambia per una sessione che non contiene oggetti effimeri.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Se la sessione contiene nodi `Note`, questo restituisce i clienti del modello uniti alle loro note di sessione. Le righe governate `Customer` vengono lette sotto le regole di riga e le maschere del ruolo come sempre.

`labels(n)` su un nodo del modello restituisce il suo `Domain:Table` più gli eventuali tag di sessione aggiunti con `SET n:Tag`. Su un nodo effimero restituisce le etichette che gli ha dato il `CREATE`.

### Aggiungere e rimuovere etichette su nodi esistenti {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` aggiunge un'etichetta a qualsiasi nodo della sessione. Su un nodo del modello registra un tag di sessione; il modello stesso non cambia. `REMOVE n:Label` rimuove un tag di sessione da un nodo del modello, o qualsiasi etichetta da un nodo effimero. Le scritture di etichette sui nodi del modello terminano con la sessione.

### Ambito della sessione {: #session-scope }

La sessione appartiene al principal su ogni superficie: Bolt, Cypher HTTP e MCP. Viene memorizzata per principal e conservata per `temp_tables.graph_session_retention_days` dopo l'ultimo uso. Termina quando il principal la cancella, quando i diritti del principal cambiano, o quando la conservazione scade.

Una tabella temporanea SQL appartiene alla propria connessione e non fa parte della sessione grafo; solo la sessione grafo è condivisa tra le connessioni di un principal.

### Cancellare la sessione {: #clearing-the-session }

Cancellate la sessione dalla pagina Cypher (`DELETE /data/cypher/session`) o tramite lo strumento MCP. Bolt non ha una procedura per farlo.

---

## Limitazioni {: #limitations }

### Vincoli di design {: #design-constraints }

1. **Clausole di scrittura supportate:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Ciascuna viene eseguita come scrittura governata su tabella. `MERGE` esegue MATCH poi CREATE con le stesse regole di scrittura. `DETACH DELETE` è governato quando il nodo ha un target esatto nel modello e ogni relazione staccata è una giunzione registrata. `REMOVE n:Label` rimuove un'etichetta di sessione; `REMOVE` delle proprietà di un nodo del modello viene rifiutato. Le procedure APOC non sono supportate.

2. **Le proprietà di relazione esistono solo sugli archi basati su una giunzione.** Un arco dichiarato su una coppia di colonne di chiave esterna esiste solo come metadato di join nel modello e non memorizza attributi, quindi `WHERE r.since > 2020` o `RETURN r.weight` non hanno senso su di esso. Un arco dichiarato su una tabella ponte invece li porta. Le colonne restanti della tabella associativa sono le proprietà della relazione, e `RETURN r` le restituisce. Un `WHERE` su una di esse viene compilato come predicato sull'alias della giunzione, quindi restringe l'attraversamento stesso invece di filtrare righe già assemblate. La tabella ponte viene tolta dal lato nodi dello schema del grafo, perché qui è un arco e ovunque altrove una tabella.

3. **L'attraversamento bidirezionale** `(a)-[]-(b)` viene riscritto come UNION ALL in avanti e all'indietro di ogni relazione orientata corrispondente nel modello. Ogni relazione del modello ha una direzione, e la sintassi bidirezionale è zucchero che si espande in entrambe. I rami aggiuntivi vengono emessi al livello più esterno della query. Un pattern MATCH successivo nella stessa query non viene duplicato tra i rami, il che limita i pattern bidirezionali in una query con più clausole MATCH.

4. **Un percorso senza limite si ferma alla profondità massima.** Un pattern a lunghezza variabile senza limite superiore (`[*]`, `[*2..]`, o uno `shortestPath` illimitato) percorre fino alla profondità massima, 1000 hop per impostazione predefinita. Un percorso non prende mai la stessa relazione due volte, quindi su un grafo finito termina da solo. Il limite è una rete di sicurezza. Un percorso che lo raggiunge e potrebbe proseguire fallisce con `variable-length path exceeded the maximum depth 1000`; non ottenete mai una risposta troncata in silenzio. Scrivete un limite superiore (`[*..10]`) quando sapete quanto è profondo il dato.

   Il massimo è l'impostazione dell'operatore `server.limits.graph_depth_limit` (variabile d'ambiente `PROVISA_GRAPH_DEPTH_LIMIT`). Ha effetto dalla query successiva, e i property path di SPARQL la condividono.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Note sul comportamento {: #behaviour-notes }

5. **`shortestPath` su path non self-referenziali usa un JOIN piatto senza ordinamento per hop.** Quando i tipi di partenza e di arrivo differiscono e lo schema non ha relazioni self-referenziali, il traduttore emette una catena di JOIN piatta lungo il path di schema più breve. Quel percorso di codice non traccia gli hop, quindi non emette `ORDER BY hops`. Il risultato è il path di schema strutturalmente più breve. Può differire dal path più breve attraverso i dati su più righe.

6. **Path schema multipli producono `UNION ALL`.** Quando due path schema con lo stesso numero di hop collegano gli stessi tipi di inizio e fine (es. `Person -[WORKS_AT]-> Company` e `Person -[MANAGES]-> Company`), entrambi vengono emessi come rami `UNION ALL`. La deduplicazione delle righe che compaiono in entrambi i rami non viene eseguita.

7. **Un `RelationshipMapping` per ogni combinazione coppia sorgente→target e rel\_type.** Se due campi GraphQL sullo stesso tipo sorgente producono la stessa stringa `rel_type` (dopo l'uppercasing) verso lo stesso tipo target, la seconda registrazione sovrascrive la prima in `CypherLabelMap.relationships`. La chiave di relazione include i nomi dei tipi sorgente e target, quindi coppie sorgente/target distinte con lo stesso nome di tipo ottengono ciascuna la propria voce e non ne sono influenzate.

8. **Le CTE della clausola `WITH` sono nominate `_w0`, `_w1`, …** I nomi vengono assegnati posizionalmente all'interno di una singola chiamata di traduzione. Comporre più query tradotte (es. in un batch) può produrre nomi CTE in collisione se vengono concatenate in modo ingenuo.

### Copertura di espressioni e pattern {: #expression-and-pattern-coverage }

Le espressioni Cypher vengono analizzate in un AST e abbassate nodo-a-nodo a SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). La grammatica segue la torre di precedenza `oC_Expression` di openCypher. Supportati: literal, parametri, accesso proprietà, `n.prop`, indice e slice, aritmetica (`+ - * / % ^`), confronto, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, booleani `AND` / `OR` / `XOR` / `NOT`, `CASE`, literal lista e map, list e pattern comprehension (incluso il binding di path `p = (…)`), proiezione map, `reduce`, i quantificatori `all` / `any` / `none` / `single`, subquery esistenziali, e chiamate a funzione.

9. **Le etichette sono fisse; non è possibile creare tipi oggetto tramite Cypher.** Un'etichetta si risolve in un dominio noto, un tipo oggetto noto o un `domain:object_type` qualificato, l'insieme chiuso definito dallo schema registrato. Cypher non introduce mai una nuova etichetta o un nuovo tipo. Potete creare istanze solo di tipi già definiti in una sorgente dati scrivibile: `CREATE` scrive righe in una tale tabella (vedi §Writes) e non può definire una nuova etichetta o un nuovo tipo. Entrambe le forme di etichetta sono accettate e indicano lo stesso test, la postfissa `n:Label` e la estesa `n IS :Label` (con la negazione `n IS NOT :Label`). Un'etichetta qualificata si scrive `n:domain:object_type`.

10. **`shortestPath` e `allShortestPaths` funzionano solo dentro `MATCH`.** In un pattern (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) si traducono in una CTE `WITH RECURSIVE` e richiedono nodi sorgente e destinazione con etichetta. Non sono supportati in posizione di espressione, per esempio `RETURN shortestPath((a)-[*]->(b))` o `WHERE length(shortestPath((a)-[*]->(b))) < 5`. La riscrittura ricorsiva parte dalla clausola `MATCH`, e non c'è una sottoquery correlata che possa portarla.

11. **List comprehension, `REDUCE`, e quantificatori operano su valori lista; le pattern comprehension attraversano.** `reduce(...)`, `all/any/none/single(...)` e la list comprehension `[x IN list | …]` lavorano su un'espressione lista e si riducono alle funzioni lista di ordine superiore del motore. Da sole non percorrono il grafo. La **pattern** comprehension `[(a)-[:R]->(b) WHERE p | e]` invece attraversa: il suo pattern di grafo viene trattato come sottoquery correlata, quindi la sua sorgente è un attraversamento. Per alimentare le forme lista con risultati di attraversamento, usate `nodes(p)` / `relationships(p)` / `collect(...)`, oppure direttamente una pattern comprehension.
