# Compatibilidad con consultas Cypher {: #cypher-query-support }

Provisa traduce un subconjunto de openCypher a SQL mediante el módulo `provisa/cypher/`. Las consultas se analizan con un analizador de descenso recursivo personalizado (sin biblioteca externa de Cypher), se resuelven contra el esquema del modelo y se emiten como SQL, que luego se enruta al motor de ejecución de destino.

## Funcionalidades implementadas {: #implemented-features }

### Cláusulas {: #clauses }

| Cláusula | Estado | Notas |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Patrones de nodo con etiquetas, variables, propiedades en línea |
| `OPTIONAL MATCH` | ✓ | Emite LEFT JOIN |
| `WHERE` | ✓ | Compatibilidad completa de expresiones; se aplica después de MATCH |
| `RETURN` | ✓ | Comodín, acceso a propiedades, expresiones, alias |
| `RETURN DISTINCT` | ✓ | Emite SELECT DISTINCT |
| `WITH` | ✓ | Emite una CTE con nombre (`_w0`, `_w1`, …); admite `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Se asigna a SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | Unión recursiva entre sub-AST |
| `CALL { … }` | ✓ | Descomposición de subconsultas CALL de nivel superior mediante `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Subconsulta correlacionada → `CROSS JOIN LATERAL`; véase §CALL correlacionado |
| `CALL db.labels()` | ✓ | Devuelve las etiquetas de nodo del modelo; sin traducción a SQL |
| `CALL db.relationshipTypes()` | ✓ | Devuelve los tipos de relación del modelo |
| `CALL db.propertyKeys()` | ✓ | Devuelve todos los nombres de claves de propiedad de todos los tipos de nodo |
| `UNWIND` | ✓ | Expansión de arreglo a filas; el primer elemento se convierte en FROM, los siguientes en CROSS JOIN UNNEST |

### Patrones de coincidencia {: #match-patterns }

| Patrón | Estado | Notas |
| --------- | -------- | ------- |
| `(n)` (nodo sin etiqueta) | ✓ | UNION ALL sobre todos los tipos conocidos |
| `(n:Label)` | ✓ | Se asigna a la tabla registrada para ese tipo GraphQL |
| `(n:Label {prop: val})` | ✓ | El filtro de propiedad en línea se convierte en WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Dirigido, un solo salto |
| `(a)<-[:TYPE]-(b)` | ✓ | Recorrido inverso; columnas de unión invertidas |
| `(a)-[]->(b)` | ✓ | Cualquier relación dirigida a→b; UNION ALL si coinciden varios tipos |
| `(a)-[]-(b)` | ✓ | Bidireccional; se expande a UNION ALL de todas las relaciones directas e inversas |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Longitud variable con límite superior; CTE recursiva para casos autorreferenciales, JOIN plano en el resto |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Longitud variable sin límite superior; recorre hasta la profundidad máxima (véase abajo) |
| `(a)-[]->(b)-[]->(c)` | ✓ | JOIN encadenados de múltiples saltos |
| `(n:DomainLabel)` | ✓ | Etiqueta de dominio → subconsulta UNION ALL sobre todos los tipos del dominio |
| `(n:A\|B)` | ✓ | Alternancia de etiquetas → dominio ad hoc inyectado en el mapa de etiquetas; UNION ALL sobre los tipos coincidentes |
| `shortestPath(…)` | ✓ | JOIN plano para extremos heterogéneos; CTE WITH RECURSIVE para casos del mismo tipo/autorreferenciales |
| `allShortestPaths(…)` | ✓ | Igual que shortestPath pero sin LIMIT 1 |

### Expresiones y predicados {: #expressions-and-predicates }

| Funcionalidad | Estado | Asignación SQL |
| --------- | -------- | ------------ |
| Acceso a propiedad `n.prop` | ✓ | `n."prop"` |
| Parámetros `$name` | ✓ | Posicional `$N` |
| Parámetros heredados `{name}` | ✓ | Normalizado a `$name` en el momento del análisis |
| Comparación `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Directa |
| `AND`, `OR`, `NOT` | ✓ | Directa |
| `IS NULL` / `IS NOT NULL` | ✓ | Directa |
| `IN [list]` | ✓ | SQL IN; la sintaxis de corchetes `[...]` de Cypher se reescribe como `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Subconsulta correlacionada `EXISTS (SELECT 1 FROM …)` |
| `COUNT { MATCH … }` | ✓ | Subconsulta correlacionada `(SELECT count(*) FROM …)` |
| `COLLECT { MATCH … RETURN x }` | ✓ | Subconsulta correlacionada `ARRAY(SELECT x FROM …)` |
| `id(n)` | ✓ | El id entero permanente del nodo: el que Bolt envía para él y un procedimiento GDS devuelve como `nodeId`. Dos nodos nunca comparten uno, sean cuales sean sus etiquetas. La clave es una propiedad (`n._id`). `elementId(n)` es el mismo id como texto |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Se resuelve en tiempo de compilación al literal de cadena `'REL_TYPE'`; sin columna en tiempo de ejecución |
| `length(p)` | ✓ | `_t.hops` para rutas de CTE recursiva; `1` para rutas de JOIN plano |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Directa (formas buscada y simple) |
| GROUP BY implícito | ✓ | Los elementos de RETURN no agregados se convierten en claves de GROUP BY cuando algún elemento tiene un agregado |

### Proyecciones de mapa {: #map-projections }

| Sintaxis | Asignación SQL |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, expandido desde el esquema |
| `n { .*, extra: expr }` | Todas las propiedades del esquema más la clave nombrada; MAP combinado |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Propiedades de objeto.** Una columna que contiene un objeto declarado (el objeto incrustado de un tipo GraphQL remoto, o cualquier columna registrada con campos de objeto) es una propiedad de mapa: `RETURN n.address` la devuelve como mapa, sea cual sea la forma en que la devuelva el motor, y el nodo `n` la lleva entre sus propiedades. Un campo GraphQL remoto que apunta a un tipo registrado, un objeto o una lista, no es una propiedad; se alcanza por su relación.

### Funciones de agregación {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | directa |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | directa |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### Funciones de cadena {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | directa |
| `replace(x, a, b)` | directa |
| `reverse(x)` | directa |
| `split(x, d)` | directa |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (índice 0→1) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Funciones de conversión de tipos {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | variantes de `TRY_CAST` |

### Funciones matemáticas {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (logaritmo natural) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | se pasan directamente |

### Funciones de lista {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### Comprensiones de lista {: #list-comprehensions }

| Sintaxis | Asignación SQL |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Comprensiones de patrón {: #pattern-comprehensions }

| Sintaxis | Asignación SQL |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | tipo inferido a partir del modelo; misma forma de subconsulta ARRAY |

### Subconsultas CALL correlacionadas {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` se traduce a `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Reglas:

- La variable de ámbito externo (`x`) debe aparecer en `WITH`
- Se admiten varias variables importadas (`WITH a, b`)
- La primera relación en el MATCH interno cuyo origen es una variable ligada por lateral determina el `FROM` interno y la condición de unión
- Los bloques `CALL { ... }` de nivel superior no correlacionados (sin `WITH`) se gestionan mediante `cypher_calls_to_sql_list`

---

## Escrituras {: #writes }

Cypher admite tres patrones de escritura a través del endpoint `/data/cypher`, ejecutados por `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

Los nombres de propiedad se asignan a columnas mediante la eliminación del prefijo de dominio y la resolución de alias; los valores escalares de Cypher se convierten al tipo de columna de destino. El cuerpo de la respuesta incluye un recuento `affected_rows`.

La propiedad de un nodo es el nombre publicado de su columna: el alias de la columna cuando lo tiene, si no el nombre según la convención de nomenclatura, el nombre con el que la leen GraphQL y SQL, en `MATCH`, `RETURN`, `CREATE`, `SET` y `MERGE` por igual.

Un nombre que no es propiedad de la etiqueta es nulo dondequiera que se lea (`WHERE`, `RETURN`, `ORDER BY`, cualquier expresión), como lo es una propiedad ausente en Neo4j. Una columna que la etiqueta no publica (una columna de objeto gobernada) o que el rol no puede ver se lee igual, como nulo sin ningún indicio de que existe. Una escritura nunca es silenciosa. `CREATE` o `SET` de ese nombre se rechaza con `<Label> has no property <name>`.

Todo nodo tiene una propiedad integrada, `_id`, que es su clave. Es el valor de la columna de clave o, para una clave compuesta, la identidad del nodo, `Label|v1|v2` (cada columna de clave en el orden de la clave, con un `|` o `\` en un valor escapado por un `\`). `_id` funciona en `WHERE`, `RETURN` y `ORDER BY`, y todo nodo del modelo devuelto la lleva entre sus propiedades. Un nodo que creó una sesión de grafo no tiene una clave escrita por una sentencia. Se responde con las propiedades que se le dieron (`CREATE (:X {prop: 42})` devuelve `(:X {prop: 42})`), y su `_id` es el identificador propio de la sesión para él. Donde la clave es la propia columna `_id` de un origen, como la de una colección de MongoDB, la propiedad integrada lee el mismo valor.

Reglas:

- La etiqueta debe resolverse a exactamente una tabla registrada. Las etiquetas ambiguas o desconocidas son errores irrecuperables; no hay coincidencia aproximada. No se pueden crear nuevas etiquetas ni tipos a través de Cypher.
- Cada escritura está condicionada a las restricciones de escritura de la tabla de destino: el rol necesita el derecho `write` y un permiso para la operación, y las columnas escritas deben estar en el permiso. Un rol que no los tiene se rechaza en tiempo de compilación.
- El conector del origen de datos subyacente debe admitir DML. Los orígenes de solo lectura (federados con Trino, Iceberg sin conector Delta) rechazan las escrituras en tiempo de traducción.
- Una relación respaldada por una clave foránea o por columnas de una de sus tablas extremas es de solo lectura. Escribir una se rechaza indicando su nombre.
- Una relación respaldada por una tabla de junction registrada se puede escribir como arista. `CREATE (a)-[:TYPE]->(b)` inserta la fila de junction cuando ambos extremos ya están emparejados en la sentencia; `DELETE` de una arista así elimina esa fila; `SET` de sus propiedades la actualiza. La escritura se gobierna exactamente igual que cualquier otra escritura sobre la tabla de junction: se aplican las restricciones de escritura, las reglas de filas, las máscaras y la admisión del rol. Un tipo de relación que el modelo no registra, o uno registrado entre etiquetas distintas de los dos nodos que une, se rechaza indicando su nombre. Ambos nodos extremos deben emparejarse en la misma sentencia; una escritura de relación nunca crea sus nodos extremos.
- Las escrituras se ejecutan a través del pipeline de escritura completo: inyección de RLS y hooks posteriores a la mutación (invalidación de caché de respuesta, marcado de vista materializada como obsoleta, eventos de cambio de Kafka, recarga de tabla activa).
- `MERGE` se reescribe como MATCH y luego CREATE bajo las mismas reglas de escritura de arriba. Es una escritura gobernada del modelo cuando la etiqueta del resultado nombra exactamente una tabla del modelo, y efímera en caso contrario.
- `DETACH DELETE` de un nodo del modelo está gobernado cuando su etiqueta nombra exactamente una tabla del modelo y cada relación que desvincula es una fila de junction registrada. Una relación de clave foránea no se puede desvincular y se rechaza indicando su nombre.
- `REMOVE n:Label` quita una etiqueta de sesión de un nodo. `REMOVE` de las propiedades de un nodo del modelo se rechaza.

---

## Acceso por protocolo {: #protocol-access }

Cypher llega al mismo pipeline gobernado a través de dos transportes:

- **HTTP.** `POST /data/cypher` con un cuerpo JSON (`{"query": "...", "params": {...}}`). Devuelve filas tipadas, o `affected_rows` para escrituras. Las variables de grafo en la cláusula `RETURN` se serializan como JSON: los nodos llevan `id`, `label`, `tableLabel` y `properties`; las aristas llevan `identity`, `start`, `end`, `type`, `properties`, `startNode` y `endNode`; las rutas llevan `nodes`, `edges` y `length`/`hops`. Los comandos registrados también se pueden invocar aquí mediante `CALL fn(args) YIELD col1, col2`, y los argumentos posicionales se asignan a los nombres de argumento declarados del comando, en orden.
- **Bolt.** Un servidor de protocolo binario compatible con Neo4j (códec PackStream, framing por fragmentos) que permite a Neo4j Browser, Bloom y los controladores Bolt ejecutar Cypher sobre el grafo federado. Se inicia cuando `PROVISA_BOLT_PORT` se establece con un valor distinto de cero y está deshabilitado de forma predeterminada; configure `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` para TLS. La autenticación de Bolt asigna el principal a un usuario y la base de datos a un rol: `SHOW DATABASES` lista una entrada por cada par (vista × rol), nombrada `provisa_<role>` (dominios de negocio) o `provisa_ops_<role>` (con dominios system/meta/ops); `:use` selecciona el rol y la vista activos. Las relaciones reciben ID enteros duraderos mediante una tabla `rel_ids`, siguiendo el diseño de `node_ids`. Los comandos registrados se pueden invocar con `CALL command(args)`, y los argumentos posicionales se asignan a los nombres de argumento declarados, en orden; los procedimientos `CALL dbms.*` / `CALL db.*` tienen prioridad.

### Analítica de grafos {: #graph-analytics }

Los algoritmos de grafos se ejecutan con los procedimientos de la biblioteca Graph Data Science de Neo4j, que se llaman con `CALL` por HTTP o Bolt con sus nombres de Neo4j. Proyecte un grafo con nombre, ejecute un algoritmo sobre él y relacione después la respuesta con sus nodos.

| Procedimiento | Qué hace |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Proyecta un grafo a partir de dos consultas Cypher: una devuelve el `id` de cada nodo y la otra el `source` y el `target` de cada relación |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Proyecta todos los nodos de las etiquetas que indique y las relaciones de los tipos que indique entre ellos. Escriba la etiqueta con su dominio, como en `'PetStore:Pets'` |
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
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Ejecuta `gds.pageRank` y guarda la puntuación de cada nodo como propiedad del nodo, en su sesión de grafo |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Ejecuta `gds.wcc` y guarda el componente de cada nodo como propiedad del nodo, en su sesión de grafo |
| `gds.util.asNode` | Devuelve el nodo que representa un `nodeId` |
| `gds.util.asNodes` | Devuelve los nodos que representa una lista de valores `nodeId`, en el orden de la lista |

Cada algoritmo tiene estos tres modos. `gds.pageRank.stream` devuelve una fila por nodo, `gds.pageRank.stats` devuelve un resumen de la ejecución y `gds.pageRank.mutate` guarda el resultado como propiedad en el grafo proyectado. `gds.pageRank` y `gds.wcc` tienen un cuarto: `gds.pageRank.write` y `gds.wcc.write` guardan el resultado como propiedad en los propios nodos, dentro de su [sesión de grafo](#graph-session). `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` y `gds.spanningTree` funcionan solo con relaciones no dirigidas, como en Neo4j: proyéctelas con `gds.graph.project` y `{orientation: 'UNDIRECTED'}`. Un procedimiento de GDS que no está en la tabla se rechaza por su nombre.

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

## Sesión de grafo {: #graph-session }

Cada principal tiene un grafo de sesión, compartido por sus conexiones Bolt, sus solicitudes Cypher por HTTP y sus llamadas MCP. Dentro de esa sesión puede crear nodos y relaciones que existen solo en la sesión, visibles solo para ese principal, y leerlos junto a los datos de su modelo gobernado en la misma consulta.

### Crear nodos efímeros {: #creating-ephemeral-nodes }

Un `CREATE` que nombra una etiqueta que el modelo no registra produce un nodo efímero. Las etiquetas siguen la misma convención `Domain:Table` que los nodos del modelo, con un dominio reservado, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

La primera etiqueta libre de un `CREATE` se convierte en la tabla de almacenamiento del nodo en el dominio de sesión. Cada etiqueta adicional es una marca: va a una tabla `node_labels` de la sesión para que `MATCH (n:Tag)` encuentre el nodo y `labels(n)` liste todas sus etiquetas. Un `CREATE` que nombra una etiqueta de dominio se rechaza indicando su nombre; los nodos de sesión nunca se unen a un dominio gobernado.

Un `CREATE` que nombra exactamente una tabla del modelo y ninguna etiqueta libre es una escritura gobernada del modelo, como antes.

### Crear relaciones efímeras {: #creating-ephemeral-relationships }

Una relación efímera puede llevar cualquier nombre de tipo. Cuando su nombre de tipo coincide con un tipo de junction registrado y ambos nodos extremos son nodos del modelo ya emparejados, es una escritura gobernada de junction (véase §Escrituras). Toda otra relación, con un extremo efímero o con un tipo que el modelo no registra, tiene ámbito de sesión.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

La fila de `Customer` está gobernada; `Note` y `HAS_NOTE` son solo de sesión.

### Leer datos de sesión junto a datos gobernados {: #reading-session-data-beside-governed-data }

Un `MATCH` sobre una etiqueta con coincidencias de sesión se expande para incluirlas junto a las filas del modelo, bajo el gobierno del rol. Las etiquetas sin coincidencias de sesión se compilan exactamente como antes, y nada cambia para una sesión que no contiene objetos efímeros.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Si la sesión contiene nodos `Note`, esto devuelve clientes del modelo unidos a sus notas de sesión. Las filas gobernadas de `Customer` se leen, como siempre, bajo las reglas de filas y las máscaras del rol.

`labels(n)` sobre un nodo del modelo devuelve su `Domain:Table` más las marcas de sesión que añadió con `SET n:Tag`. Sobre un nodo efímero devuelve las etiquetas que le dio el `CREATE`.

### Añadir y quitar etiquetas en nodos vivos {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` añade una etiqueta a cualquier nodo de la sesión. En un nodo del modelo registra una marca de sesión; el modelo en sí no cambia. `REMOVE n:Label` quita una marca de sesión de un nodo del modelo, o cualquier etiqueta de un nodo efímero. Las escrituras de etiquetas en nodos del modelo terminan con la sesión.

### Ámbito de la sesión {: #session-scope }

La sesión pertenece al principal en todas las superficies: Bolt, Cypher por HTTP y MCP. Se almacena por principal y se conserva durante `temp_tables.graph_session_retention_days` tras su último uso. Termina cuando el principal la borra, cuando cambian los derechos del principal o cuando caduca la retención.

Una tabla temporal de SQL pertenece a su propia conexión y no forma parte de la sesión de grafo; solo la sesión de grafo se comparte entre las conexiones de un principal.

### Borrar la sesión {: #clearing-the-session }

Borre la sesión desde la página Cypher (`DELETE /data/cypher/session`) o mediante la herramienta MCP. Bolt no tiene ningún procedimiento para ello.

---

## Limitaciones {: #limitations }

### Restricciones de diseño {: #design-constraints }

1. **Cláusulas de escritura admitidas:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Cada una se ejecuta como una escritura gobernada de tabla. `MERGE` ejecuta MATCH y luego CREATE bajo las mismas reglas de escritura. `DETACH DELETE` está gobernado cuando el nodo tiene un destino exacto en el modelo y cada relación desvinculada es una junction registrada. `REMOVE n:Label` quita una etiqueta de sesión; `REMOVE` de las propiedades de un nodo del modelo se rechaza. Los procedimientos APOC no son compatibles.

2. **Las propiedades de relación solo existen en aristas respaldadas por una tabla de unión.** Una arista declarada sobre un par de columnas de clave foránea existe solo como metadatos de join en el modelo y no guarda atributos, así que `WHERE r.since > 2020` o `RETURN r.weight` no significan nada sobre ella. Una arista declarada sobre una tabla de unión sí los lleva. Las columnas restantes de la tabla asociativa son las propiedades de la relación, y `RETURN r` las devuelve. Un `WHERE` sobre una de ellas se compila como un predicado sobre el alias de la unión, así que restringe el propio recorrido en lugar de filtrar filas ya ensambladas. La tabla de unión se quita del lado de los nodos del esquema del grafo, porque aquí es una arista y en todo lo demás una tabla.

3. **El recorrido bidireccional** `(a)-[]-(b)` se reescribe como la UNION ALL hacia delante y hacia atrás de cada relación dirigida coincidente del modelo. Toda relación del modelo tiene dirección, y la sintaxis bidireccional es azúcar que se expande a ambas. Las ramas adicionales se emiten en el nivel más externo de la consulta. Un patrón MATCH posterior de la misma consulta no se duplica entre las ramas, lo que limita los patrones bidireccionales en una consulta con varias cláusulas MATCH.

4. **Una ruta sin límite se detiene en la profundidad máxima.** Un patrón de longitud variable sin límite superior (`[*]`, `[*2..]` o un `shortestPath` sin límite) recorre hasta la profundidad máxima, 1000 saltos por defecto. Un recorrido nunca toma la misma relación dos veces en una ruta, así que en un grafo finito termina por sí solo. El límite es una red de seguridad. Un recorrido que lo alcanza y aún podría seguir falla con `variable-length path exceeded the maximum depth 1000`; nunca obtiene una respuesta cortada en silencio. Escriba un límite superior (`[*..10]`) cuando sepa hasta qué profundidad llegan los datos.

   El máximo es el ajuste de operador `server.limits.graph_depth_limit` (variable de entorno `PROVISA_GRAPH_DEPTH_LIMIT`). Tiene efecto en la siguiente consulta, y las rutas de propiedad de SPARQL lo comparten.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Notas de comportamiento {: #behaviour-notes }

5. **`shortestPath` en rutas no autorreferenciales usa un JOIN plano sin orden por saltos.** Cuando los tipos de inicio y fin difieren y el esquema no tiene ninguna relación autorreferencial, el traductor emite una cadena de JOIN plana a lo largo de la ruta de esquema más corta. Esa vía de código no sigue los saltos, así que no emite `ORDER BY hops`. El resultado es la ruta de esquema estructuralmente más corta. Puede diferir de la ruta más corta a través de los datos en varias filas.

6. **Varias rutas de esquema producen `UNION ALL`.** Cuando dos rutas de esquema con el mismo número de saltos conectan los mismos tipos de inicio y fin (por ejemplo, `Person -[WORKS_AT]-> Company` y `Person -[MANAGES]-> Company`), ambas se emiten como ramas `UNION ALL`. No se realiza deduplicación de filas que aparecen en ambas ramas.

7. **Un `RelationshipMapping` por combinación de par origen→destino y rel\_type.** Si dos campos GraphQL en el mismo tipo de origen producen la misma cadena `rel_type` (tras convertirla a mayúsculas) hacia el mismo tipo de destino, el segundo registro sobrescribe al primero en `CypherLabelMap.relationships`. La clave de la relación incluye los nombres de los tipos de origen y destino, por lo que pares origen/destino distintos con el mismo nombre de tipo obtienen cada uno su propia entrada y no se ven afectados.

8. **Las CTE de la cláusula `WITH` se nombran `_w0`, `_w1`, …** Los nombres se asignan posicionalmente dentro de una única llamada de traducción. Componer varias consultas traducidas (por ejemplo, en un lote) puede producir colisiones de nombres de CTE si se concatenan sin cuidado.

### Cobertura de expresiones y patrones {: #expression-and-pattern-coverage }

Las expresiones Cypher se analizan en un AST y se reducen nodo a nodo a SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). La gramática sigue la torre de precedencia `oC_Expression` de openCypher. Compatible: literales, parámetros, acceso a propiedades, `n.prop`, índice y segmento (slice), aritmética (`+ - * / % ^`), comparación, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, booleanos `AND` / `OR` / `XOR` / `NOT`, `CASE`, literales de lista y mapa, comprensiones de lista y patrón (incluyendo el enlace de ruta `p = (…)`), proyección de mapa, `reduce`, los cuantificadores `all` / `any` / `none` / `single`, subconsultas existenciales y llamadas a función.

9. **Las etiquetas son fijas; no se pueden crear tipos de objeto a través de Cypher.** Una etiqueta se resuelve en un dominio conocido, un tipo de objeto conocido o un `domain:object_type` cualificado, que es el conjunto cerrado que define el esquema registrado. Cypher nunca introduce una etiqueta ni un tipo nuevos. Solo puede crear instancias de tipos ya definidos en una fuente de datos con escritura: `CREATE` escribe filas en esa tabla (vea §Writes) y no puede definir una etiqueta ni un tipo nuevos. Se aceptan las dos formas de etiqueta y significan la misma prueba, la postfija `n:Label` y la extensa `n IS :Label` (con su negación `n IS NOT :Label`). Una etiqueta cualificada se escribe `n:domain:object_type`.

10. **`shortestPath` y `allShortestPaths` solo funcionan dentro de `MATCH`.** En un patrón (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) se traducen a una CTE `WITH RECURSIVE` y necesitan nodos de origen y destino con etiqueta. No se admiten en posición de expresión, por ejemplo `RETURN shortestPath((a)-[*]->(b))` o `WHERE length(shortestPath((a)-[*]->(b))) < 5`. La reescritura recursiva parte de la cláusula `MATCH`, y no hay una subconsulta correlacionada que la lleve.

11. **Las comprensiones de lista, `REDUCE` y los cuantificadores operan sobre valores de lista; las comprensiones de patrón recorren el grafo.** `reduce(...)`, `all/any/none/single(...)` y la comprensión de lista `[x IN list | …]` trabajan sobre una expresión de lista y se reducen a las funciones de lista de orden superior del motor. Por sí mismas no recorren el grafo. La comprensión de **patrón** `[(a)-[:R]->(b) WHERE p | e]` sí recorre: su patrón de grafo se trata como una subconsulta correlacionada, así que su origen es un recorrido. Para alimentar las formas de lista con resultados de recorrido, use `nodes(p)` / `relationships(p)` / `collect(...)`, o use directamente una comprensión de patrón.
