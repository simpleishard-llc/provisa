# Cypher sui vostri dati relazionali {: #cypher-over-your-relational-data }

**Le vostre tabelle sono già un grafo.** Una riga è un nodo. Una chiave esterna o una tabella di giunzione è una relazione. Provisa vi permette di interrogarle con Cypher dove si trovano, senza nulla da copiare e nessun database a grafo da caricare.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## Come le tabelle diventano un grafo {: #how-tables-become-a-graph }

| Nel vostro modello | In Cypher |
|---|---|
| Tabella | Label |
| Riga | Nodo |
| Colonna | Proprietà del nodo |
| Chiave esterna valorizzata | Una relazione senza proprietà |
| Riga di giunzione | Una relazione |
| Le altre colonne della giunzione | Proprietà della relazione |
| La colonna di tipo della giunzione, se ne ha una | Il tipo di quella relazione |

Vedete solo ciò che il vostro ruolo può vedere. Regole di riga e maschere si applicano a una query Cypher come all'SQL, e una relazione verso una tabella che il vostro ruolo non può leggere non corrisponde a nulla.

In lettura, una chiave esterna funziona esattamente come una tabella di giunzione. Contiene meno: ogni riga punta al massimo a un'altra riga, e il collegamento non ha proprietà.

## Usate ciò che conoscete {: #use-what-you-know }

Provisa supera 3.570 dei 3.880 casi della suite di test standard di openCypher e non ne fallisce nessuno. Gli altri 310 sono saltati di proposito, e la [pagina di conformità](conformance/cypher.md) dà il motivo di ciascuno.

Neo4j Browser e i driver di Neo4j si connettono [tramite Bolt](#connect). Queste librerie sono comprese:

- **Algoritmi per grafi.** 22 della libreria Graph Data Science di Neo4j si eseguono con i loro nomi Neo4j, tra cui PageRank e Louvain. Vedere [Analisi dei grafi](#graph-analytics).
- **APOC.** Avete le chiamate che si usano comunemente per consultare uno schema, seguire percorsi e lavorare con testo, elenchi e date. [L'insieme APOC fornito da Provisa](commands.md#the-apoc-set-provisa-ships) le nomina una per una.

Alcune cose differiscono da Neo4j. Una label che il modello non ha viene rifiutata, così un errore di battitura non può passare per una risposta vuota. Gli orari sono conservati al microsecondo.

---

## Connettersi {: #connect }

Cypher raggiunge i vostri dati in tre modi, tutti sotto la stessa governance.

**HTTP.** Inviate `POST /data/cypher` con un corpo JSON: `{"query": "...", "variables": {...}}`. Una lettura restituisce righe tipizzate, e una scrittura restituisce `affected_rows` con i conteggi di ciò che ha creato, impostato ed eliminato. Nodi, relazioni e percorsi in un `RETURN` tornano come JSON:

| Valore | Campi |
|---|---|
| Nodo | `id`, `label`, `tableLabel`, `properties` |
| Relazione | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Percorso | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom e i driver Bolt si connettono a Provisa come a un server Neo4j. Impostate `PROVISA_BOLT_PORT` su un valore diverso da zero per avviarlo; è disattivato per impostazione predefinita. Per TLS, impostate `PROVISA_BOLT_CERT` e `PROVISA_BOLT_KEY`.

Connettetevi con `bolt://` o `neo4j://`, oppure con `bolt+s://` o `neo4j+s://` su TLS. Un driver `neo4j://` chiede quali server usare, e Provisa risponde con l'indirizzo a cui il driver si è connesso, quindi funziona un proxy o una porta di container mappata. A un client che non invia alcun indirizzo vengono dati `PROVISA_HOSTNAME` (`server.hostname`) e la porta Bolt. Se non è impostato, la richiesta fallisce e nomina l'impostazione.

Accedete a Bolt con il vostro utente Provisa, e il database che scegliete è il vostro ruolo. `SHOW DATABASES` elenca `provisa_<role>`, che contiene i vostri domini di business, e `provisa_ops_<role>`, che aggiunge i domini di sistema. Passate dall'uno all'altro con `:use`.

**Arrow Flight.** Flight invia il risultato come record batch Arrow. Usatelo per portare un grande risultato in un data frame o in un file. Vedere [Esportare grandi risultati Cypher con Arrow Flight](cypher-over-flight.md).

Su HTTP e Bolt, un comando registrato è una procedura: `CALL command(args) YIELD col1, col2`. Gli argomenti posizionali riempiono in ordine gli argomenti dichiarati del comando. Vedere [Comandi](commands.md).

---

## Leggere {: #read }

### Clausole {: #clauses }

| Clausola | Note |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Pattern di nodi e relazioni con label, variabili e proprietà inline |
| `WHERE` | Dopo `MATCH`, `OPTIONAL MATCH` o `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, proprietà, espressioni e alias |
| `WITH` | Porta valori alla parte successiva della query, con i propri `WHERE`, `ORDER BY`, `SKIP` e `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` o `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Trasforma un elenco in righe |
| `CALL { … }` | Una subquery. Iniziatela con `WITH x` per usare una variabile della query esterna, e viene eseguita una volta per ogni riga |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | Che cosa contiene il grafo del vostro ruolo |

### Pattern {: #patterns }

| Pattern | Corrisponde a |
|---|---|
| `(n)` | Ogni nodo che il vostro ruolo può vedere |
| `(n:Label)`, `(n:Domain:Label)` | Le righe di una tabella. Aggiungete il dominio quando due domini condividono un nome di tabella |
| `(n:Domain)` | Le righe di ogni tabella di un dominio |
| `(n:A\|B)` | I nodi con l'una o l'altra label |
| `(n:Label {prop: value})` | I nodi con quel valore di proprietà |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | Una relazione, nella direzione indicata dalla freccia |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | Una relazione di qualsiasi tipo, in una direzione o in entrambe |
| `(a)-[:TYPE*1..5]->(b)` | Un percorso da una a cinque relazioni |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | Un percorso senza limite superiore, fino alla profondità massima (vedere [Limiti](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | Per ogni coppia di estremi, un percorso più breve, o tutti quelli di quella lunghezza (vedere [Limiti](#limits)). Entrambi gli estremi richiedono una label |

Potete verificare una label in un'espressione con `n:Label` o `n IS :Label`.

### Espressioni {: #expressions }

La grammatica delle espressioni è quella di openCypher. Potete usare parametri (`$name`, e il più vecchio `{name}`), aritmetica, confronti, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` per le espressioni regolari, `IS NULL`, `CASE`, e `AND`, `OR`, `XOR` e `NOT`. Elenchi e mappe si possono scrivere, indicizzare e suddividere in porzioni.

| Forma | Esempio |
|---|---|
| Subquery | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Proiezione di mappa | `n { .name, .* , extra: expr }` |
| Comprensione di lista | `[x IN list WHERE x > 1 \| x * 2]` |
| Comprensione di pattern | `[(a)-[:R]->(b) \| b.name]` |
| Quantificatori | `any`, `all`, `none`, `single`, come in `any(x IN list WHERE x > 1)` |
| Riduzione | `reduce(total = 0, x IN list \| total + x)` |

Un `RETURN` o un `WITH` che contiene un aggregato raggruppa in base agli altri suoi elementi.

### Funzioni {: #functions }

| Genere | Funzioni |
|---|---|
| Aggregato | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Grafo | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| Elenco | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| Stringa | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Conversione | `toString`, `toInteger`, `toFloat`, `toBoolean`, ciascuna con una forma `OrNull`, e `valueType` |
| Matematica | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` e le funzioni trigonometriche |
| Data e ora | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` e le sue affini, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Altre | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` è il logaritmo naturale. `substring` conta da 0. Una funzione che Cypher non ha viene rifiutata, anche quando il motore sottostante ne ha una con quel nome.

### Nomi e chiavi {: #names-and-keys }

La proprietà di un nodo è il nome pubblicato della sua colonna: l'alias quando la colonna ne ha uno, altrimenti il nome con cui la leggono GraphQL e SQL. Lo stesso nome funziona in ogni clausola.

Leggere un nome che non è una proprietà della label dà null, come in Neo4j. Una colonna che il vostro ruolo non può vedere si legge allo stesso modo, senza alcun segno che esista. Scriverne una viene rifiutato con `<Label> has no property <name>`.

Ogni nodo ha una proprietà integrata, `_id`, che è la sua chiave. Per una chiave composta è l'identità del nodo, `Label|v1|v2`, con ogni colonna della chiave nell'ordine della chiave e ogni `|` o `\` in un valore preceduto da un `\`. Potete usare `_id` in `WHERE`, `RETURN` e `ORDER BY`.

`id(n)` è un'altra cosa: un intero permanente che nessun altro nodo condivide, qualunque sia la sua label. Bolt invia lo stesso numero, e un algoritmo per grafi lo risponde come `nodeId`. `elementId(n)` è quell'id come testo.

Una colonna che contiene un oggetto è una mappa, quindi `RETURN n.address` vi dà una mappa. Un campo GraphQL che punta a un tipo registrato è una relazione, e lo si raggiunge seguendola.

### Cercare nel testo {: #search-text }

Si può cercare in una label per testo quando la sua tabella ha colonne taggate `natural_language` che il vostro ruolo legge non mascherate. `SHOW INDEXES` elenca ogni indice per nome. Un indice di nodi è la label con il suo dominio, uniti da `_`, poi `_fulltext`; le relazioni di una giunzione ne hanno uno chiamato `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

La stringa di ricerca si scrive come la scrive Lucene: `+` richiede una parola e `-` ne esclude una. Le righe sono classificate per significato oltre che per parola chiave, le migliori per prime. `db.index.fulltext.queryRelationships` fa lo stesso per le relazioni e produce `relationship` e `score`. Entrambe accettano `skip` e `limit`.

---

## Scrivere {: #write }

Una scrittura Cypher va in uno di due posti. Le modifiche alle righe del vostro modello vengono salvate nell'origine. Tutto il resto è tenuto nella vostra [sessione grafo](#graph-session), dove solo voi lo vedete.

| Scrivete | Dove va |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, una label che nomina una tabella | Una nuova riga nell'origine |
| `CREATE (n:Note {text: 'call back'})`, una label che il modello non ha | La vostra sessione |
| `SET n.name = 'Ada'`, una colonna della tabella del nodo | L'origine |
| `SET n.score = 7`, una proprietà che la tabella non ha | La vostra sessione, tenuta accanto al nodo |
| `SET n:Vip` | La vostra sessione, come tag sul nodo |
| `CREATE (a)-[:TYPE]->(b)`, un tipo memorizzato in una tabella di giunzione, tra due nodi del modello | Una nuova riga di giunzione |
| `CREATE (a)-[:NOTED]->(b)`, un tipo che il modello non ha | La vostra sessione |

Una stessa istruzione può fare entrambe le cose. In `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, il cliente è una riga nell'origine e il resto rimane nella vostra sessione.

### Scrivere nelle vostre tabelle {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

Servono il diritto `write` e un'autorizzazione per l'operazione che copra le colonne che scrivete. Regole di riga e maschere si applicano come a qualsiasi altra scrittura, e l'origine deve accettare scritture: una di sola lettura le rifiuta.

Relazioni ed eliminazioni hanno regole proprie:

- Una relazione memorizzata in una tabella di giunzione può essere creata, modificata ed eliminata. La scrittura va alla riga di giunzione ed è governata come una scrittura in quella tabella.
- Una relazione che viene da una chiave esterna può solo essere letta. Per modificarla, impostate la colonna chiave sul nodo che la contiene.
- `DETACH DELETE` elimina la riga e le righe di giunzione che la collegano ad altre. Viene rifiutato quando il nodo ha una relazione che viene da una chiave esterna, così nessun'altra riga resta a puntare al nulla.
- Il `REMOVE` di una colonna viene rifiutato. Usate `SET n.column = null`.

Una scrittura svuota anche le risposte in cache che rende obsolete, aggiorna le repliche e le hot table che dipendono dalla riga, e invia gli eventi di modifica della tabella.

### MERGE

`MERGE` cerca il pattern e lo crea quando nulla corrisponde. `ON CREATE SET` e `ON MATCH SET` vengono eseguiti nel caso che ciascuno nomina.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

La ricerca e la creazione sono due passi. Se due persone eseguono lo stesso `MERGE` nello stesso momento, entrambe possono non trovare nulla ed entrambe possono creare una riga. Mettete un vincolo di unicità sulla colonna nell'origine quando questo conta.

---

## Sessione grafo {: #graph-session }

Avete una sola sessione grafo, condivisa dalle vostre connessioni Bolt, dalle vostre richieste HTTP e dalle vostre chiamate MCP. Nodi, relazioni, label e proprietà che vi aggiungete sono visibili solo a voi. Li leggete accanto ai dati del vostro modello nella stessa query, e l'origine non li vede mai.

### Creare nodi {: #create-nodes }

Date a un nodo qualsiasi label che il modello non ha, più label o nessuna:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

Anche un nodo con due label del modello è solo vostro, perché nessuna riga può appartenere a due tabelle. Il nome di un dominio non può essere usato da solo come label. I domini sono chiusi, quindi nulla in una sessione può passare per dati governati.

### Creare relazioni {: #create-relationships }

Una relazione nella vostra sessione può avere qualsiasi tipo e può unire due nodi qualsiasi, vostri o del modello:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Poi leggete attraverso entrambi:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Il cliente viene letto con le regole di riga e le maschere del vostro ruolo, come sempre.

### Impostare label e proprietà {: #set-labels-and-properties }

`SET n:Label` aggiunge una label a qualsiasi nodo. Su un nodo del modello è un tag nella vostra sessione, e `labels(n)` la elenca dopo quelle del modello. `REMOVE n:Label` la toglie.

Una proprietà che la tabella non ha è tenuta nella vostra sessione accanto al nodo. Ogni istruzione successiva la legge. Sui vostri nodi e sulle vostre relazioni potete anche sostituire tutte le proprietà con `SET n = {…}` o aggiungerne diverse con `SET n += {…}`.

### Eliminare {: #delete }

`DELETE` rimuove i vostri nodi e le vostre relazioni. Un nodo che ha ancora relazioni viene rifiutato, come in Neo4j; `DETACH DELETE` le rimuove insieme al nodo. Potete eliminare più cose in una volta: `DETACH DELETE n, r`.

Se un'istruzione fallisce, ciò che ha scritto nella vostra sessione viene annullato. Una riga che aveva già salvato in un'origine resta salvata, e l'errore lo dice.

### Indicizzare ciò che aggiungete {: #index-what-you-add }

Una sessione grande si legge più velocemente con un indice:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indicizza una proprietà di relazione. `SHOW INDEXES` elenca gli indici della sessione e `DROP INDEX note_day` ne rimuove uno. Questi indici sono per le vostre label e i vostri tipi. Una label del modello viene rifiutata, perché i suoi indici appartengono all'origine.

### Conservarla, salvarla o svuotarla {: #keep-it-save-it-or-clear-it }

La vostra sessione viene conservata per `temp_tables.graph_session_retention_days` dopo l'ultimo utilizzo. Termina prima se la svuotate o se i vostri diritti cambiano.

Potete salvarla come script Cypher ed eseguirlo in seguito per ricostruirla. La pagina Cypher ha un pulsante per ciascuna operazione, accanto all'elenco di ciò che contiene la sessione. Su HTTP:

| Richiesta | Che cosa fa |
|---|---|
| `GET /data/cypher/session` | Elenca le label e i tipi di relazione che avete, con i loro conteggi |
| `GET /data/cypher/session/script` | Restituisce le istruzioni che hanno costruito la sessione, con i parametri compilati |
| `DELETE /data/cypher/session` | La svuota |

Un client MCP può svuotarla con uno strumento. Bolt non ha una procedura per farlo.

Le tabelle temporanee SQL sono a parte: ciascuna appartiene alla propria connessione.

---

## Analisi dei grafi {: #graph-analytics }

Gli algoritmi sui grafi si eseguono con le procedure della libreria Graph Data Science di Neo4j, chiamate con `CALL` via HTTP o Bolt con i loro nomi Neo4j. Proiettate un grafo con nome, eseguite un algoritmo su di esso e poi ricollegate la risposta ai vostri nodi.

| Procedura | Cosa fa |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Proietta un grafo da due query Cypher: una restituisce l'`id` di ogni nodo, l'altra il `source` e il `target` di ogni relazione |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Proietta tutti i nodi delle label indicate e le relazioni dei tipi indicati tra di essi. Scrivete una label del modello con il suo dominio, come in `'PetStore:Pets'`. Funzionano anche le label e i tipi della vostra sessione grafo, da soli o accanto a quelli del modello, e `'*'` prende tutto |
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
| `gds.<algorithm>.write` | Esegue uno degli algoritmi da `gds.pageRank` a `gds.kcore` e imposta il risultato di ogni nodo come proprietà del nodo, nella vostra sessione grafo. `gds.pageRank.write` e `gds.louvain.write` sono due di essi |
| `gds.util.asNode` | Restituisce il nodo a cui corrisponde un `nodeId` |
| `gds.util.asNodes` | Restituisce i nodi a cui corrisponde una lista di valori `nodeId`, nell'ordine della lista |

Ogni algoritmo ha queste tre modalità. `gds.pageRank.stream` restituisce una riga per nodo, `gds.pageRank.stats` restituisce un riepilogo dell'esecuzione e `gds.pageRank.mutate` imposta il risultato come proprietà nel grafo proiettato. Gli algoritmi da `gds.pageRank` a `gds.kcore`, che restituiscono un valore per ogni nodo, ne hanno una quarta: `write`, come in `gds.pageRank.write`, imposta il risultato come proprietà sui nodi stessi, nella vostra [sessione grafo](#graph-session). Restituisce le colonne di `mutate`, con `writeMillis` al posto di `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` e `gds.spanningTree` funzionano solo su relazioni non orientate, come in Neo4j: proiettatele con `gds.graph.project` e `{orientation: 'UNDIRECTED'}`. Una procedura GDS che non è nella tabella viene rifiutata.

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

## Limiti {: #limits }

**Un percorso illimitato si ferma alla profondità massima.** Un pattern senza limite superiore (`[*]`, `[*2..]` o uno `shortestPath` illimitato) percorre fino a 1.000 relazioni per impostazione predefinita. Nessun percorso usa due volte la stessa relazione, quindi sulla maggior parte dei dati il cammino termina molto prima. Uno che raggiunge il massimo e potrebbe proseguire fallisce con `variable-length path exceeded the maximum depth 1000`; non ricevete mai una risposta tagliata in silenzio. Scrivete un limite superiore, come `[*..10]`, quando sapete quanto sono profondi i vostri dati.

Un operatore imposta il massimo con `server.limits.graph_depth_limit`, o con la variabile d'ambiente `PROVISA_GRAPH_DEPTH_LIMIT`. Ha effetto dalla query successiva, e i percorsi di proprietà SPARQL lo condividono.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**Un percorso più breve è il più breve contenuto nei vostri dati.** Per ogni coppia di estremi, `shortestPath` dà un percorso con il minor numero di relazioni e `allShortestPaths` dà ogni percorso di quella lunghezza. Un limite inferiore (`[*2..5]`) o un `WHERE` sul percorso (`length(p) >= 2`) viene soddisfatto per primo, e la risposta è il percorso più breve che lo soddisfa. Tra due label viene esplorata ogni strada del vostro modello entro il limite di salti, quindi due coppie possono essere unite da tipi di relazione diversi. Due relazioni tra gli stessi nodi sono due percorsi: `allShortestPaths` restituisce una riga per ciascuna.

**La ricerca di un percorso più breve ha un limite di dimensione.** Un'istruzione può contenere 180 letture, e una ricerca tra due label che ne richiede di più arriva solo fino ai salti che queste raggiungono. Se potesse ancora esistere un percorso più lungo, la query fallisce con `variable-length path exceeded the maximum depth N`, dove N è il numero di salti esplorati. Una query che non può segnalarlo, come una con `ORDER BY` o una ricerca dentro `CALL { }`, viene rifiutata prima dell'esecuzione. Scrivete un limite di salti (`[*..4]`) o nominate i tipi di relazione per cercare di meno.

**Un percorso più breve tra due label richiede chiavi non mascherate.** La ricerca unisce ogni salto al successivo tramite le chiavi primarie dei nodi. Un ruolo che legge mascherata una di quelle chiavi viene rifiutato con `V005`, tranne quando il modello ha una sola strada tra le due label e questa dà a ogni coppia al massimo un percorso.

**`shortestPath` va in `MATCH`.** Scrivete `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. Non può essere chiamato dentro `RETURN` o `WHERE`.

**Una relazione da chiave esterna non ha proprietà.** `r.since` su una di esse è null. Registrate una tabella di giunzione quando il collegamento stesso ha qualcosa da dire. Le sue altre colonne diventano le proprietà della relazione, e un `WHERE` su una di esse restringe le relazioni da seguire.

**Label e tipi non possono essere calcolati.** Un pattern come `(n:$label)` viene rifiutato; scrivete la label nella query.
