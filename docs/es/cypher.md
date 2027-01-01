# Cypher sobre sus datos relacionales {: #cypher-over-your-relational-data }

**Sus tablas ya son un grafo.** Una fila es un nodo. Una clave foránea o una tabla de unión es una relación. Provisa le permite consultarlas con Cypher donde están, sin nada que copiar y sin base de datos de grafos que cargar.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## Cómo las tablas se convierten en un grafo {: #how-tables-become-a-graph }

| En su modelo | En Cypher |
|---|---|
| Tabla | Etiqueta |
| Fila | Nodo |
| Columna | Propiedad de nodo |
| Clave foránea con valor | Una relación sin propiedades |
| Fila de unión | Una relación |
| Las demás columnas de la tabla de unión | Propiedades de la relación |
| La columna de tipo de la tabla de unión, si la tiene | El tipo de esa relación |

Solo ve lo que su rol puede ver. Las reglas de filas y las máscaras se aplican a una consulta Cypher igual que a SQL, y una relación hacia una tabla que su rol no puede leer no coincide con nada.

Al leer, una clave foránea funciona igual que una tabla de unión. Contiene menos: cada fila apunta como máximo a otra fila, y el vínculo no tiene propiedades.

## Use lo que ya conoce {: #use-what-you-know }

Provisa supera 3.570 de los 3.880 casos del conjunto de pruebas estándar de openCypher y no falla ninguno. Los otros 310 se omiten a propósito, y la [página de conformidad](conformance/cypher.md) da el motivo de cada uno.

Neo4j Browser y los drivers de Neo4j se conectan [por Bolt](#connect). Estas bibliotecas vienen incluidas:

- **Algoritmos de grafos.** 22 de la biblioteca Graph Data Science de Neo4j se ejecutan con sus nombres de Neo4j, entre ellos PageRank y Louvain. Consulte [Analítica de grafos](#graph-analytics).
- **APOC.** Dispone de las llamadas que se usan habitualmente para consultar un esquema, seguir rutas y trabajar con texto, listas y fechas. [El conjunto APOC que incluye Provisa](commands.md#the-apoc-set-provisa-ships) las nombra una a una.

Algunas cosas difieren de Neo4j. Una etiqueta que el modelo no tiene se rechaza, para que un error de escritura no pase por una respuesta vacía. Las horas se guardan con precisión de microsegundos.

---

## Conectarse {: #connect }

Cypher llega a sus datos por tres vías, todas con el mismo gobierno.

**HTTP.** Envíe `POST /data/cypher` con un cuerpo JSON: `{"query": "...", "variables": {...}}`. Una lectura devuelve filas tipadas, y una escritura devuelve `affected_rows` con los recuentos de lo que creó, estableció y eliminó. Los nodos, relaciones y rutas de un `RETURN` vuelven como JSON:

| Valor | Campos |
|---|---|
| Nodo | `id`, `label`, `tableLabel`, `properties` |
| Relación | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Ruta | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom y los drivers de Bolt se conectan a Provisa como a un servidor Neo4j. Dé a `PROVISA_BOLT_PORT` un valor distinto de cero para iniciarlo; está desactivado por defecto. Para TLS, establezca `PROVISA_BOLT_CERT` y `PROVISA_BOLT_KEY`.

Conéctese con `bolt://` o `neo4j://`, o con `bolt+s://` o `neo4j+s://` sobre TLS. Un driver `neo4j://` pregunta qué servidores usar, y Provisa responde con la dirección a la que se conectó el driver, así que funciona un proxy o un puerto de contenedor mapeado. A un cliente que no envía dirección se le da `PROVISA_HOSTNAME` (`server.hostname`) y el puerto de Bolt. Si eso no está establecido, la petición falla y nombra el ajuste.

En Bolt inicia sesión con su usuario de Provisa, y la base de datos que elige es su rol. `SHOW DATABASES` lista `provisa_<role>`, que contiene sus dominios de negocio, y `provisa_ops_<role>`, que añade los dominios del sistema. Cambie con `:use`.

**Arrow Flight.** Flight envía el resultado como lotes de registros Arrow. Úselo para llevar un resultado grande a un data frame o a un archivo. Consulte [Exportar resultados Cypher grandes con Arrow Flight](cypher-over-flight.md).

Sobre HTTP y Bolt, un comando registrado es un procedimiento: `CALL command(args) YIELD col1, col2`. Los argumentos posicionales rellenan en orden los argumentos declarados del comando. Consulte [Comandos](commands.md).

---

## Leer {: #read }

### Cláusulas {: #clauses }

| Cláusula | Notas |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Patrones de nodos y relaciones con etiquetas, variables y propiedades en línea |
| `WHERE` | Después de `MATCH`, `OPTIONAL MATCH` o `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, propiedades, expresiones y alias |
| `WITH` | Lleva valores a la siguiente parte de la consulta, con sus propios `WHERE`, `ORDER BY`, `SKIP` y `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` o `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Convierte una lista en filas |
| `CALL { … }` | Una subconsulta. Empiécela con `WITH x` para usar una variable de la consulta externa, y se ejecuta una vez por cada fila |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | Lo que contiene el grafo de su rol |

### Patrones {: #patterns }

| Patrón | Coincide con |
|---|---|
| `(n)` | Todos los nodos que su rol puede ver |
| `(n:Label)`, `(n:Domain:Label)` | Las filas de una tabla. Añada el dominio cuando dos dominios comparten un nombre de tabla |
| `(n:Domain)` | Las filas de todas las tablas de un dominio |
| `(n:A\|B)` | Nodos con cualquiera de las dos etiquetas |
| `(n:Label {prop: value})` | Nodos con ese valor de propiedad |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | Una relación, en la dirección a la que apunta la flecha |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | Una relación de cualquier tipo, en una dirección o en cualquiera |
| `(a)-[:TYPE*1..5]->(b)` | Una ruta de una a cinco relaciones |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | Una ruta sin límite superior, hasta la profundidad máxima (consulte [Límites](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | Para cada par de extremos, una ruta más corta, o todas las de esa longitud (consulte [Límites](#limits)). Ambos extremos necesitan una etiqueta |

Puede comprobar una etiqueta en una expresión con `n:Label` o `n IS :Label`.

### Expresiones {: #expressions }

La gramática de expresiones es la de openCypher. Puede usar parámetros (`$name`, y el más antiguo `{name}`), aritmética, comparación, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` para expresiones regulares, `IS NULL`, `CASE`, y `AND`, `OR`, `XOR` y `NOT`. Las listas y los mapas se pueden escribir, indexar y segmentar.

| Forma | Ejemplo |
|---|---|
| Subconsultas | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Proyección de mapa | `n { .name, .* , extra: expr }` |
| Comprensión de lista | `[x IN list WHERE x > 1 \| x * 2]` |
| Comprensión de patrón | `[(a)-[:R]->(b) \| b.name]` |
| Cuantificadores | `any`, `all`, `none`, `single`, como en `any(x IN list WHERE x > 1)` |
| Reducción | `reduce(total = 0, x IN list \| total + x)` |

Un `RETURN` o un `WITH` que contiene un agregado agrupa por sus demás elementos.

### Funciones {: #functions }

| Clase | Funciones |
|---|---|
| Agregado | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Grafo | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| Lista | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| Cadena | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Conversión | `toString`, `toInteger`, `toFloat`, `toBoolean`, cada una con una forma `OrNull`, y `valueType` |
| Matemáticas | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` y las funciones trigonométricas |
| Fecha y hora | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` y sus hermanas, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Otras | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` es el logaritmo natural. `substring` cuenta desde 0. Una función que Cypher no tiene se rechaza, incluso cuando el motor subyacente tiene una con ese nombre.

### Nombres y claves {: #names-and-keys }

La propiedad de un nodo es el nombre publicado de su columna: el alias cuando la columna tiene uno, y si no el nombre con el que la leen GraphQL y SQL. El mismo nombre funciona en todas las cláusulas.

Leer un nombre que no es una propiedad de la etiqueta da null, como en Neo4j. Una columna que su rol no puede ver se lee igual, sin señal alguna de que existe. Escribir una se rechaza con `<Label> has no property <name>`.

Todo nodo tiene una propiedad integrada, `_id`, que es su clave. Para una clave compuesta es la identidad del nodo, `Label|v1|v2`, con cada columna de clave en el orden de la clave y todo `|` o `\` de un valor escapado con un `\`. Puede usar `_id` en `WHERE`, `RETURN` y `ORDER BY`.

`id(n)` es otra cosa: un entero permanente que no comparte ningún otro nodo, sea cual sea su etiqueta. Bolt envía el mismo número, y un algoritmo de grafos lo responde como `nodeId`. `elementId(n)` es ese id como texto.

Una columna que contiene un objeto es un mapa, así que `RETURN n.address` le da un mapa. Un campo GraphQL que apunta a un tipo registrado es una relación, y se llega a él siguiéndola.

### Buscar texto {: #search-text }

Se puede buscar en una etiqueta por su texto cuando su tabla tiene columnas etiquetadas `natural_language` que su rol lee sin máscara. `SHOW INDEXES` lista cada índice por su nombre. Un índice de nodos es la etiqueta con su dominio, unidos por `_`, y después `_fulltext`; las relaciones de una tabla de unión tienen uno llamado `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

La cadena de búsqueda se escribe como la escribe Lucene: `+` exige una palabra y `-` descarta una. Las filas se clasifican por significado además de por palabra clave, las mejores primero. `db.index.fulltext.queryRelationships` hace lo mismo con las relaciones y produce `relationship` y `score`. Ambos aceptan `skip` y `limit`.

---

## Escribir {: #write }

Una escritura Cypher va a uno de dos sitios. Los cambios en las filas de su modelo se guardan en el origen. Todo lo demás se conserva en su [sesión de grafo](#graph-session), donde solo usted lo ve.

| Usted escribe | A dónde va |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, una etiqueta que nombra una tabla | Una fila nueva en el origen |
| `CREATE (n:Note {text: 'call back'})`, una etiqueta que el modelo no tiene | Su sesión |
| `SET n.name = 'Ada'`, una columna de la tabla del nodo | El origen |
| `SET n.score = 7`, una propiedad que la tabla no tiene | Su sesión, conservada junto al nodo |
| `SET n:Vip` | Su sesión, como marca en el nodo |
| `CREATE (a)-[:TYPE]->(b)`, un tipo almacenado en una tabla de unión, entre dos nodos del modelo | Una fila de unión nueva |
| `CREATE (a)-[:NOTED]->(b)`, un tipo que el modelo no tiene | Su sesión |

Una sola sentencia puede hacer ambas cosas. En `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, el cliente es una fila del origen y el resto se queda en su sesión.

### Escribir en sus tablas {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

Necesita el derecho `write` y una concesión para la operación que cubra las columnas que escribe. Las reglas de filas y las máscaras se aplican como a cualquier otra escritura, y el origen tiene que aceptar escrituras: uno de solo lectura las rechaza.

Las relaciones y las eliminaciones tienen reglas propias:

- Una relación almacenada en una tabla de unión se puede crear, cambiar y eliminar. La escritura va a la fila de unión y se gobierna como una escritura en esa tabla.
- Una relación que procede de una clave foránea solo se puede leer. Para cambiarla, establezca la columna de clave en el nodo que la contiene.
- `DETACH DELETE` elimina la fila y las filas de unión que la enlazan con otras. Se rechaza cuando el nodo tiene una relación que procede de una clave foránea, para que ninguna otra fila quede apuntando a nada.
- El `REMOVE` de una columna se rechaza. Use `SET n.column = null`.

Una escritura también borra las respuestas en caché que deja obsoletas, refresca las réplicas y las tablas activas que dependen de la fila, y envía los eventos de cambio de la tabla.

### MERGE

`MERGE` busca el patrón y lo crea cuando nada coincide. `ON CREATE SET` y `ON MATCH SET` se ejecutan en el caso que nombra cada uno.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

La búsqueda y la creación son dos pasos. Si dos personas ejecutan el mismo `MERGE` en el mismo momento, ambas pueden no encontrar nada y ambas pueden crear una fila. Ponga una restricción de unicidad en la columna del origen cuando eso importe.

---

## Sesión de grafo {: #graph-session }

Tiene una sesión de grafo, compartida por sus conexiones Bolt, sus peticiones HTTP y sus llamadas MCP. Los nodos, relaciones, etiquetas y propiedades que añade allí solo los ve usted. Los lee junto a los datos de su modelo en la misma consulta, y el origen nunca los ve.

### Crear nodos {: #create-nodes }

Dé a un nodo cualquier etiqueta que el modelo no tenga, varias etiquetas o ninguna:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

Un nodo con dos etiquetas del modelo también es solo suyo, porque ninguna fila puede pertenecer a dos tablas. El nombre de un dominio no se puede usar por sí solo como etiqueta. Los dominios están cerrados, así que nada de una sesión puede pasar por datos gobernados.

### Crear relaciones {: #create-relationships }

Una relación de su sesión puede tener cualquier tipo y puede unir dos nodos cualesquiera, suyos o del modelo:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Lea después a través de ambos:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

El cliente se lee con las reglas de filas y las máscaras de su rol, como siempre.

### Establecer etiquetas y propiedades {: #set-labels-and-properties }

`SET n:Label` añade una etiqueta a cualquier nodo. En un nodo del modelo es una marca en su sesión, y `labels(n)` la lista después de las del modelo. `REMOVE n:Label` la quita.

Una propiedad que la tabla no tiene se conserva en su sesión junto al nodo. Todas las sentencias posteriores la leen. En sus propios nodos y relaciones también puede reemplazar todas las propiedades con `SET n = {…}` o añadir varias con `SET n += {…}`.

### Eliminar {: #delete }

`DELETE` quita sus propios nodos y relaciones. Un nodo que aún tiene relaciones se rechaza, como en Neo4j; `DETACH DELETE` las quita con él. Puede eliminar varias cosas a la vez: `DETACH DELETE n, r`.

Si una sentencia falla, se deshace lo que escribió en su sesión. Una fila que ya había guardado en un origen sigue guardada, y el error lo dice.

### Indexar lo que añade {: #index-what-you-add }

Una sesión grande se lee más rápido con un índice:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indexa una propiedad de relación. `SHOW INDEXES` lista los índices de la sesión y `DROP INDEX note_day` quita uno. Estos índices son para sus propias etiquetas y tipos. Una etiqueta del modelo se rechaza, porque sus índices pertenecen al origen.

### Conservarla, guardarla o vaciarla {: #keep-it-save-it-or-clear-it }

Su sesión se conserva durante `temp_tables.graph_session_retention_days` desde la última vez que la usa. Termina antes si la vacía o si cambian sus derechos.

Puede guardarla como script de Cypher y ejecutarlo más tarde para reconstruirla. La página Cypher tiene un botón para cada cosa, junto a la lista de lo que contiene su sesión. Por HTTP:

| Petición | Qué hace |
|---|---|
| `GET /data/cypher/session` | Lista las etiquetas y los tipos de relación que tiene, con sus recuentos |
| `GET /data/cypher/session/script` | Devuelve las sentencias que construyeron la sesión, con sus parámetros rellenos |
| `DELETE /data/cypher/session` | La vacía |

Un cliente MCP puede vaciarla con una herramienta. Bolt no tiene ningún procedimiento para ello.

Las tablas temporales de SQL van aparte: cada una pertenece a su propia conexión.

---

## Analítica de grafos {: #graph-analytics }

Los algoritmos de grafos se ejecutan con los procedimientos de la biblioteca Graph Data Science de Neo4j, que se llaman con `CALL` por HTTP o Bolt con sus nombres de Neo4j. Proyecte un grafo con nombre, ejecute un algoritmo sobre él y relacione después la respuesta con sus nodos.

| Procedimiento | Qué hace |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Proyecta un grafo a partir de dos consultas Cypher: una devuelve el `id` de cada nodo y la otra el `source` y el `target` de cada relación |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Proyecta todos los nodos de las etiquetas que indique y las relaciones de los tipos que indique entre ellos. Escriba una etiqueta del modelo con su dominio, como en `'PetStore:Pets'`. Las etiquetas y los tipos de su sesión de grafo también funcionan, solos o junto a los del modelo, y `'*'` lo toma todo |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Lista sus grafos proyectados |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Elimina un grafo proyectado |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Puntúa cada nodo según las relaciones que llegan a él |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank en el que cuentan menos las relaciones de los nodos que tienen pocas |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Puntúa cada nodo según cuántos caminos más cortos entre otros nodos pasan por él |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Puntúa cada nodo según lo cerca que están los nodos que llegan a él |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Cercanía para un grafo en partes separadas: el promedio de 1 / distancia |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Cuenta las relaciones de cada nodo |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Puntúa cada nodo según las puntuaciones de los nodos que llevan a él |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Encuentra los componentes débilmente conexos: grupos de nodos sin ninguna relación entre un grupo y otro |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Encuentra los componentes fuertemente conexos: grupos en los que cada nodo puede llegar a todos los demás |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Encuentra comunidades: grupos con más relaciones internas de las que daría el azar |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Encuentra comunidades como Louvain, sin dejar ninguna mal conectada |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Encuentra comunidades dando a cada nodo la etiqueta que tiene la mayoría de sus vecinos |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Cuenta los triángulos de los que forma parte cada nodo |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Da la proporción de los vecinos de un nodo que son vecinos entre sí |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Da a cada nodo su valor de núcleo: el mayor k para el que pertenece a un grupo donde cada nodo tiene k relaciones |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Encuentra los nodos más parecidos según los nodos a los que llevan sus relaciones |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Encuentra los vecinos más cercanos de cada nodo según los valores de las propiedades de nodo que indique |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Encuentra el camino más corto de un nodo a uno o varios otros |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Da la distancia entre cada dos nodos unidos por un camino |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Visita los nodos que alcanza un nodo de origen, primero los más cercanos |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Visita los nodos que alcanza un nodo de origen, siguiendo primero cada rama hasta su final |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Encuentra un árbol que une el nodo de origen con cada nodo que alcanza |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Da un camino a cada nodo que alcanza un nodo inicial, elegido por tipo de relación, etiqueta y profundidad |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Encuentra el camino más barato entre dos nodos, según una propiedad de relación que indique |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Da todos los caminos entre dos nodos que no visitan ningún nodo dos veces, hasta la longitud que indique |
| `gds.<algorithm>.write` | Ejecuta uno de los algoritmos desde `gds.pageRank` hasta `gds.kcore` y guarda el resultado de cada nodo como propiedad del nodo, en su sesión de grafo. `gds.pageRank.write` y `gds.louvain.write` son dos de ellos |
| `gds.util.asNode` | Devuelve el nodo que representa un `nodeId` |
| `gds.util.asNodes` | Devuelve los nodos que representa una lista de valores `nodeId`, en el orden de la lista |

Cada algoritmo tiene estos tres modos. `gds.pageRank.stream` devuelve una fila por nodo, `gds.pageRank.stats` devuelve un resumen de la ejecución y `gds.pageRank.mutate` guarda el resultado como propiedad en el grafo proyectado. Los algoritmos desde `gds.pageRank` hasta `gds.kcore`, que devuelven un valor por cada nodo, tienen un cuarto: `write`, como en `gds.pageRank.write`, guarda el resultado como propiedad en los propios nodos, dentro de su [sesión de grafo](#graph-session). Devuelve las columnas de `mutate`, con `writeMillis` en lugar de `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` y `gds.spanningTree` funcionan solo con relaciones no dirigidas, como en Neo4j: proyéctelas con `gds.graph.project` y `{orientation: 'UNDIRECTED'}`. Un procedimiento de GDS que no está en la tabla se rechaza.

Los procedimientos de similitud y de caminos se diferencian en cuatro puntos. `gds.shortestPath.dijkstra` y `gds.dfs` no tienen modo `stats`, y `gds.allShortestPaths` solo tiene `stream`. Su `mutate` añade relaciones al grafo proyectado, del tipo que indica `mutateRelationshipType`. `gds.knn` compara propiedades de nodo que guardó un `mutate` anterior, porque una proyección no contiene otras. Cada relación cuenta como una distancia de 1. Los tres procedimientos `apoc` no necesitan proyección: siguen las relaciones que su rol puede ver.

Un argumento de nodo, como `sourceNode`, `targetNodes` o el nodo inicial de un procedimiento `apoc`, acepta un nodo que su instrucción encontró o un id de nodo. Una columna `path` es un camino: un controlador Bolt la lee como tal, la página Graph la dibuja, y `nodes(path)`, `relationships(path)` y `length(path)` la leen.

Este ejemplo ordena las mascotas de la demo según sus compañeros. Envíe cada instrucción por separado. Primero, proyecte el grafo:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

Responde 7 nodos y 6 relaciones. Obtenga las puntuaciones:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` es un entero: el mismo id que los clientes de Neo4j reciben para el nodo. En las dos consultas, `id(p)` lo representa. Las puntuaciones siguen la fórmula de Neo4j, por lo que no se escalan para sumar 1. Pase `nodeId` a `gds.util.asNode` para leer las propias mascotas:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

Para conservar las puntuaciones en las mascotas, escríbalas. `writeProperty` da nombre a la propiedad:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Cada instrucción posterior de su sesión de grafo la lee, por HTTP y por Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

No se escribe nada en el origen, y las puntuaciones desaparecen cuando termina la sesión. El script de la sesión incluye las instrucciones que las guardaron. Una `writeProperty` que el modelo ya usa para esos nodos, como `name`, se rechaza.

Elimine el grafo cuando termine:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

Una proyección se lee con su rol, así que contiene solo los nodos y las relaciones que usted puede ver. Es solo suya y dura lo mismo que su [sesión de grafo](#graph-session). Contiene la estructura del grafo: los pesos de las relaciones, las propiedades semilla y las puntuaciones personalizadas para algunos nodos (`sourceNodes`) se rechazan.

---

## Límites {: #limits }

**Una ruta sin límite se detiene en la profundidad máxima.** Un patrón sin límite superior (`[*]`, `[*2..]` o un `shortestPath` sin límite) recorre hasta 1.000 relaciones por defecto. Ninguna ruta usa dos veces la misma relación, así que con la mayoría de los datos el recorrido termina mucho antes. Una que alcanza el máximo y podría seguir falla con `variable-length path exceeded the maximum depth 1000`; nunca recibe una respuesta recortada en silencio. Escriba un límite superior, como `[*..10]`, cuando sepa qué profundidad tienen sus datos.

Un operador fija el máximo con `server.limits.graph_depth_limit`, o con la variable de entorno `PROVISA_GRAPH_DEPTH_LIMIT`. Surte efecto en la siguiente consulta, y las rutas de propiedades de SPARQL lo comparten.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**Una ruta más corta es la más corta que contienen sus datos.** Para cada par de extremos, `shortestPath` da una ruta con el menor número de relaciones y `allShortestPaths` da todas las rutas de esa longitud. Un límite inferior (`[*2..5]`) o un `WHERE` sobre la ruta (`length(p) >= 2`) se cumple primero, y la respuesta es la ruta más corta que lo cumple. Entre dos etiquetas se busca por todos los caminos de su modelo dentro del límite de saltos, así que dos pares pueden estar unidos por tipos de relación distintos. Dos relaciones entre los mismos nodos son dos rutas: `allShortestPaths` devuelve una fila por cada una.

**La búsqueda de una ruta más corta tiene un límite de tamaño.** Una sentencia puede contener 180 lecturas, y una búsqueda entre dos etiquetas que necesita más solo avanza los saltos que estas alcanzan. Si aún pudiera existir una ruta más larga, la consulta falla con `variable-length path exceeded the maximum depth N`, donde N son los saltos en los que buscó. Una consulta que no puede informar de ello, como una con `ORDER BY` o una búsqueda dentro de `CALL { }`, se rechaza antes de ejecutarse. Escriba un límite de saltos (`[*..4]`) o nombre los tipos de relación para buscar menos.

**Una ruta más corta entre dos etiquetas necesita sus claves sin enmascarar.** La búsqueda une cada salto con el siguiente por las claves primarias de los nodos. Un rol que lee enmascarada una de esas claves se rechaza con `V005`, salvo cuando el modelo tiene un solo camino entre las dos etiquetas y este da a cada par como máximo una ruta.

**`shortestPath` va en `MATCH`.** Escriba `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. No se puede llamar dentro de `RETURN` ni de `WHERE`.

**Una relación de clave foránea no tiene propiedades.** `r.since` en una es null. Registre una tabla de unión cuando el propio vínculo tenga algo que decir. Sus demás columnas se convierten en las propiedades de la relación, y un `WHERE` sobre una acota qué relaciones se siguen.

**Las etiquetas y los tipos no se pueden calcular.** Un patrón como `(n:$label)` se rechaza; escriba la etiqueta en la consulta.
