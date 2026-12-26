# Prise en charge des requêtes Cypher {: #cypher-query-support }

Provisa traduit un sous-ensemble d'openCypher en SQL via le module `provisa/cypher/`. Les requêtes sont analysées par un analyseur syntaxique à descente récursive maison (sans bibliothèque Cypher externe), résolues au niveau du schéma par rapport au modèle, puis émises en SQL avant d'être acheminées vers le moteur d'exécution cible.

## Fonctionnalités implémentées {: #implemented-features }

### Clauses

| Clause | État | Remarques |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Modèles de nœud avec étiquettes, variables, propriétés en ligne |
| `OPTIONAL MATCH` | ✓ | Émet un LEFT JOIN |
| `WHERE` | ✓ | Prise en charge complète des expressions ; appliquée après MATCH |
| `RETURN` | ✓ | Astérisque, accès aux propriétés, expressions, alias |
| `RETURN DISTINCT` | ✓ | Émet un SELECT DISTINCT |
| `WITH` | ✓ | Émet une CTE nommée (`_w0`, `_w1`, …) ; prend en charge `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Correspond à SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | Union récursive entre sous-AST |
| `CALL { … }` | ✓ | Décomposition de sous-requête CALL de premier niveau via `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Sous-requête corrélée → `CROSS JOIN LATERAL` ; voir §CALL corrélé |
| `CALL db.labels()` | ✓ | Renvoie les étiquettes de nœud du modèle ; aucune traduction SQL |
| `CALL db.relationshipTypes()` | ✓ | Renvoie les types de relation du modèle |
| `CALL db.propertyKeys()` | ✓ | Renvoie tous les noms de clés de propriété pour tous les types de nœud |
| `UNWIND` | ✓ | Expansion d'un tableau en lignes ; le premier élément devient le FROM, les suivants deviennent des CROSS JOIN UNNEST |

### Modèles de correspondance {: #match-patterns }

| Modèle | État | Remarques |
| --------- | -------- | ------- |
| `(n)` (nœud sans étiquette) | ✓ | UNION ALL sur tous les types connus |
| `(n:Label)` | ✓ | Correspond à la table enregistrée pour ce type GraphQL |
| `(n:Label {prop: val})` | ✓ | Le filtre de propriété en ligne devient un WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Dirigé, à un seul saut |
| `(a)<-[:TYPE]-(b)` | ✓ | Parcours inverse ; colonnes de jointure inversées |
| `(a)-[]->(b)` | ✓ | Toute relation dirigée a→b ; UNION ALL si plusieurs types correspondent |
| `(a)-[]-(b)` | ✓ | Bidirectionnel ; se transforme en UNION ALL de toutes les relations directes et inverses |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Longueur variable avec borne supérieure ; CTE récursive pour les cas autoréférentiels, JOIN simple sinon |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Longueur variable sans borne supérieure ; parcourt jusqu'à la profondeur maximale (voir ci-dessous) |
| `(a)-[]->(b)-[]->(c)` | ✓ | JOIN chaînés multi-sauts |
| `(n:DomainLabel)` | ✓ | Étiquette de domaine → sous-requête UNION ALL sur tous les types du domaine |
| `(n:A\|B)` | ✓ | Alternance d'étiquettes → domaine ad hoc injecté dans le mappage d'étiquettes ; UNION ALL sur les types correspondants |
| `shortestPath(…)` | ✓ | JOIN simple pour les extrémités hétérogènes ; CTE WITH RECURSIVE pour les cas de même type/autoréférentiels |
| `allShortestPaths(…)` | ✓ | Identique à shortestPath mais sans LIMIT 1 |

### Expressions et prédicats {: #expressions-and-predicates }

| Fonctionnalité | État | Correspondance SQL |
| --------- | -------- | ------------ |
| Accès aux propriétés `n.prop` | ✓ | `n."prop"` |
| Paramètres `$name` | ✓ | Positionnel `$N` |
| Paramètres hérités `{name}` | ✓ | Normalisé en `$name` au moment de l'analyse |
| Comparaison `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Directe |
| `AND`, `OR`, `NOT` | ✓ | Directe |
| `IS NULL` / `IS NOT NULL` | ✓ | Directe |
| `IN [list]` | ✓ | SQL IN ; la syntaxe entre crochets `[...]` de Cypher est réécrite en `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Sous-requête corrélée `EXISTS (SELECT 1 FROM …)` |
| `COUNT { MATCH … }` | ✓ | Sous-requête corrélée `(SELECT count(*) FROM …)` |
| `COLLECT { MATCH … RETURN x }` | ✓ | Sous-requête corrélée `ARRAY(SELECT x FROM …)` |
| `id(n)` | ✓ | L'id entier permanent du nœud : celui que Bolt envoie pour lui et qu'une procédure GDS renvoie comme `nodeId`. Deux nœuds n'ont jamais le même, quels que soient leurs labels. La clé est une propriété (`n._id`). `elementId(n)` est le même id sous forme de texte |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Résolu au moment de la compilation vers le littéral de chaîne `'REL_TYPE'` ; aucune colonne à l'exécution |
| `length(p)` | ✓ | `_t.hops` pour les chemins de CTE récursive ; `1` pour les chemins de JOIN simple |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Directe (formes recherchée et simple) |
| GROUP BY implicite | ✓ | Les éléments RETURN non agrégés deviennent des clés de GROUP BY dès qu'un élément comporte un agrégat |

### Projections de carte (map) {: #map-projections }

| Syntaxe | Correspondance SQL |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, développé à partir du schéma |
| `n { .*, extra: expr }` | Toutes les propriétés du schéma plus la clé nommée ; MAP combinée |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Propriétés objet.** Une colonne contenant un objet déclaré (l'objet imbriqué d'un type GraphQL distant, ou toute colonne enregistrée avec des champs d'objet) est une propriété de type map : `RETURN n.address` la donne comme une map, quelle que soit la forme sous laquelle le moteur la renvoie, et le nœud `n` la porte parmi ses propriétés. Un champ GraphQL distant qui pointe vers un type enregistré, un objet ou une liste, n'est pas une propriété ; on l'atteint par sa relation.

### Fonctions d'agrégation {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | directe |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | directe |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### Fonctions de chaîne {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | directe |
| `replace(x, a, b)` | directe |
| `reverse(x)` | directe |
| `split(x, d)` | directe |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (index 0→1) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Fonctions de conversion de type {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | variantes `TRY_CAST` |

### Fonctions mathématiques {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (logarithme naturel) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | transmises telles quelles |

### Fonctions de liste {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### Compréhensions de liste {: #list-comprehensions }

| Syntaxe | Correspondance SQL |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Compréhensions de modèle {: #pattern-comprehensions }

| Syntaxe | Correspondance SQL |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | type inféré à partir du modèle ; même forme de sous-requête ARRAY |

### Sous-requêtes CALL corrélées {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` se traduit par `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Règles :

- La variable de portée externe (`x`) doit apparaître dans `WITH`
- Plusieurs variables importées (`WITH a, b`) sont prises en charge
- La première relation du MATCH interne dont la source est une variable liée par lateral détermine le `FROM` interne et la condition de jointure
- Les blocs `CALL { ... }` de premier niveau non corrélés (sans `WITH`) sont pris en charge par `cypher_calls_to_sql_list`

---

## Écritures {: #writes }

Cypher prend en charge trois modèles d'écriture via le endpoint `/data/cypher`, exécutés par `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

Les noms de propriété sont mappés aux colonnes par suppression du préfixe de domaine et résolution d'alias ; les valeurs scalaires Cypher sont converties vers le type de colonne cible. Le corps de la réponse contient un compteur `affected_rows`.

La propriété d'un nœud est le nom publié de sa colonne : l'alias de la colonne quand elle en a un, sinon le nom selon la convention de nommage, le nom sous lequel GraphQL et SQL la lisent, dans `MATCH`, `RETURN`, `CREATE`, `SET` et `MERGE` de la même façon.

Un nom qui n'est pas une propriété de l'étiquette est nul partout où il est lu (`WHERE`, `RETURN`, `ORDER BY`, toute expression), comme l'est une propriété absente dans Neo4j. Une colonne que l'étiquette ne publie pas (une colonne d'objet gouvernée) ou que le rôle ne peut pas voir se lit de la même façon, comme nulle sans aucun signe qu'elle existe. Une écriture n'est jamais silencieuse. Un `CREATE` ou un `SET` d'un tel nom est refusé avec `<Label> has no property <name>`.

Chaque nœud a une propriété intégrée, `_id`, qui est sa clé. C'est la valeur de la colonne de clé ou, pour une clé composée, l'identité du nœud, `Label|v1|v2` (chaque colonne de clé dans l'ordre de la clé, un `|` ou un `\` dans une valeur étant échappé par un `\`). `_id` fonctionne dans `WHERE`, `RETURN` et `ORDER BY`, et chaque nœud du modèle renvoyé la porte parmi ses propriétés. Un nœud qu'une session de graphe a créé n'a aucune clé écrite par une instruction. Il est renvoyé avec les propriétés qui lui ont été données (`CREATE (:X {prop: 42})` renvoie `(:X {prop: 42})`), et son `_id` est la prise propre de la session sur lui. Là où la colonne `_id` propre à une source est la clé, comme celle d'une collection MongoDB, la propriété intégrée lit la même valeur.

Règles :

- L'étiquette doit correspondre à exactement une table enregistrée. Les étiquettes ambiguës ou inconnues provoquent des erreurs bloquantes ; aucune correspondance approximative. Aucune nouvelle étiquette ni aucun nouveau type ne peut être créé via Cypher.
- Chaque écriture est conditionnée par les restrictions d'écriture de la table cible : le rôle a besoin du droit `write` et d'une autorisation pour l'opération, et les colonnes écrites doivent figurer dans l'autorisation. Un rôle qui ne les a pas est rejeté au moment de la compilation.
- Le connecteur de la source sous-jacente doit prendre en charge le DML. Les sources en lecture seule (fédérées via Trino, Iceberg sans connecteur Delta) rejettent les écritures au moment de la traduction.
- Une relation adossée à une clé étrangère ou à des colonnes d'une de ses tables d'extrémité est en lecture seule. En écrire une est refusé par son nom.
- Une relation adossée à une table de jonction enregistrée peut être écrite comme arête. `CREATE (a)-[:TYPE]->(b)` insère la ligne de jonction quand les deux extrémités sont déjà trouvées par MATCH dans l'instruction ; `DELETE` d'une telle arête supprime cette ligne ; `SET` de ses propriétés la met à jour. L'écriture est gouvernée exactement comme toute autre écriture sur la table de jonction : restrictions d'écriture, règles de lignes, masques et admission du rôle s'appliquent tous. Un type de relation que le modèle n'enregistre pas, ou enregistré entre d'autres étiquettes que les deux nœuds qu'il relie, est refusé par son nom. Les deux nœuds d'extrémité doivent être trouvés par MATCH dans la même instruction ; une écriture de relation ne crée jamais ses nœuds d'extrémité.
- Les écritures traversent l'intégralité du pipeline d'écriture : injection RLS et hooks post-mutation (invalidation du cache de réponse, marquage des vues matérialisées comme obsolètes, événements de changement Kafka, rechargement des tables actives).
- `MERGE` est réécrit en MATCH puis CREATE sous les mêmes règles d'écriture ci-dessus. C'est une écriture gouvernée du modèle quand l'étiquette du résultat nomme exactement une table du modèle, et éphémère sinon.
- `DETACH DELETE` d'un nœud du modèle est gouverné quand son étiquette nomme exactement une table du modèle et que chaque relation qu'il détache est une ligne de jonction enregistrée. Une relation de clé étrangère ne peut pas être détachée et est refusée par son nom.
- `REMOVE n:Label` retire une étiquette de session d'un nœud. `REMOVE` des propriétés d'un nœud du modèle est refusé.

---

## Accès par protocole {: #protocol-access }

Cypher atteint le même pipeline gouverné via deux transports :

- **HTTP.** `POST /data/cypher` avec un corps JSON (`{"query": "...", "params": {...}}`). Renvoie des lignes typées, ou `affected_rows` pour les écritures. Les variables de graphe de la clause `RETURN` sont sérialisées en JSON : les nœuds portent `id`, `label`, `tableLabel` et `properties` ; les arêtes portent `identity`, `start`, `end`, `type`, `properties`, `startNode` et `endNode` ; les chemins portent `nodes`, `edges` et `length`/`hops`. Les commandes enregistrées sont également appelables ici via `CALL fn(args) YIELD col1, col2`, et les arguments positionnels correspondent aux noms d'arguments déclarés de la commande, dans l'ordre.
- **Bolt.** Un serveur de protocole binaire compatible Neo4j (codec PackStream, découpage en trames) qui permet à Neo4j Browser, Bloom et aux pilotes Bolt d'exécuter des requêtes Cypher sur le graphe fédéré. Il démarre lorsque `PROVISA_BOLT_PORT` est défini avec une valeur non nulle et est désactivé par défaut ; définissez `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` pour le TLS. L'authentification Bolt fait correspondre le principal à un utilisateur et la base de données à un rôle : `SHOW DATABASES` liste une entrée par paire (vue × rôle), nommée `provisa_<role>` (domaines métier) ou `provisa_ops_<role>` (avec les domaines system/meta/ops) ; `:use` sélectionne le rôle et la vue actifs. Les relations reçoivent des ID entiers durables via une table `rel_ids`, sur le modèle de `node_ids`. Les commandes enregistrées sont appelables avec `CALL command(args)`, et les arguments positionnels correspondent aux noms d'arguments déclarés, dans l'ordre ; les procédures `CALL dbms.*` / `CALL db.*` sont prioritaires.

### Analytique de graphe {: #graph-analytics }

Les algorithmes de graphe s'exécutent avec les procédures de la bibliothèque Graph Data Science de Neo4j, appelées avec `CALL` par HTTP ou Bolt sous leurs noms Neo4j. Projetez un graphe nommé, exécutez un algorithme dessus, puis rapprochez la réponse de vos nœuds.

| Procédure | Ce qu'elle fait |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projette un graphe à partir de deux requêtes Cypher : l'une renvoie l'`id` de chaque nœud, l'autre le `source` et le `target` de chaque relation |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projette tous les nœuds des labels que vous nommez et les relations des types que vous nommez entre eux. Écrivez un label avec son domaine, comme dans `'PetStore:Pets'` |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Liste vos graphes projetés |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Supprime un graphe projeté |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Note chaque nœud d'après les relations qui mènent à lui |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank où comptent moins les relations des nœuds qui en ont peu |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Note chaque nœud d'après le nombre de plus courts chemins entre d'autres nœuds qui passent par lui |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Note chaque nœud d'après la proximité des nœuds qui l'atteignent |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Proximité pour un graphe en parties séparées : la moyenne de 1 / distance |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Compte les relations de chaque nœud |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Note chaque nœud d'après les notes des nœuds qui mènent à lui |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Trouve les composantes faiblement connexes : des groupes de nœuds sans relation d'un groupe à l'autre |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Trouve les composantes fortement connexes : des groupes où chaque nœud peut atteindre tous les autres |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Trouve des communautés : des groupes ayant plus de relations internes que n'en donnerait le hasard |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Trouve des communautés comme Louvain, sans en laisser une mal connectée |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Trouve des communautés en donnant à chaque nœud l'étiquette de la plupart de ses voisins |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Compte les triangles dont chaque nœud fait partie |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Donne la part des voisins d'un nœud qui sont voisins entre eux |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Donne à chaque nœud sa valeur de cœur : le plus grand k pour lequel il appartient à un groupe où chaque nœud a k relations |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Trouve les nœuds les plus semblables d'après les nœuds auxquels mènent leurs relations |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Trouve les plus proches voisins de chaque nœud d'après les valeurs des propriétés de nœud que vous nommez |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Trouve le plus court chemin d'un nœud à un ou plusieurs autres |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Donne la distance entre tous les nœuds qu'un chemin relie deux à deux |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Visite les nœuds qu'atteint un nœud source, les plus proches d'abord |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Visite les nœuds qu'atteint un nœud source, en suivant d'abord chaque branche jusqu'au bout |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Trouve un arbre qui relie le nœud source à chaque nœud qu'il atteint |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Donne un chemin vers chaque nœud qu'atteint un nœud de départ, choisi par type de relation, label et profondeur |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Trouve le chemin le moins coûteux entre deux nœuds, d'après une propriété de relation que vous nommez |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Donne tous les chemins entre deux nœuds qui ne visitent aucun nœud deux fois, jusqu'à la longueur que vous nommez |
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Exécute `gds.pageRank` et enregistre le score de chaque nœud comme propriété du nœud, dans votre session de graphe |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Exécute `gds.wcc` et enregistre la composante de chaque nœud comme propriété du nœud, dans votre session de graphe |
| `gds.util.asNode` | Renvoie le nœud que désigne un `nodeId` |
| `gds.util.asNodes` | Renvoie les nœuds que désigne une liste de valeurs `nodeId`, dans l'ordre de la liste |

Chaque algorithme a ces trois modes. `gds.pageRank.stream` renvoie une ligne par nœud, `gds.pageRank.stats` renvoie un résumé de l'exécution et `gds.pageRank.mutate` enregistre le résultat comme propriété dans le graphe projeté. `gds.pageRank` et `gds.wcc` en ont un quatrième : `gds.pageRank.write` et `gds.wcc.write` enregistrent le résultat comme propriété sur les nœuds eux-mêmes, dans votre [session de graphe](#graph-session). `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` et `gds.spanningTree` ne s'exécutent que sur des relations non orientées, comme dans Neo4j : projetez-les avec `gds.graph.project` et `{orientation: 'UNDIRECTED'}`. Une procédure GDS absente du tableau est refusée par son nom.

Les procédures de similarité et de chemins s'en écartent sur quatre points. `gds.shortestPath.dijkstra` et `gds.dfs` n'ont pas de mode `stats`, et `gds.allShortestPaths` n'a que `stream`. Leur `mutate` ajoute des relations au graphe projeté, du type que nomme `mutateRelationshipType`. `gds.knn` compare des propriétés de nœud enregistrées par un `mutate` précédent, car une projection n'en contient pas d'autres. Chaque relation compte pour une distance de 1. Les trois procédures `apoc` n'ont pas besoin de projection : elles suivent les relations que votre rôle peut voir.

Un argument de nœud, comme `sourceNode`, `targetNodes` ou le nœud de départ d'une procédure `apoc`, prend un nœud trouvé par votre instruction ou un identifiant de nœud. Une colonne `path` est un chemin : un pilote Bolt la lit comme tel, la page Graph la dessine, et `nodes(path)`, `relationships(path)` et `length(path)` la lisent.

Cet exemple classe les animaux de la démo d'après leurs compagnons. Envoyez chaque instruction séparément. Projetez d'abord le graphe :

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

La réponse indique 7 nœuds et 6 relations. Lisez les scores :

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` est un entier : le même id que les clients Neo4j reçoivent pour le nœud. Dans les deux requêtes, `id(p)` le désigne. Les scores suivent la formule de Neo4j ; ils ne sont donc pas ramenés à une somme de 1. Passez `nodeId` à `gds.util.asNode` pour lire les animaux eux-mêmes :

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

Pour garder les scores sur les animaux, écrivez-les. `writeProperty` nomme la propriété :

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Chaque instruction suivante de votre session de graphe la lit, par HTTP comme par Bolt :

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

Rien n'est écrit dans la source, et les scores disparaissent à la fin de la session. Le script de la session contient les instructions qui les ont enregistrés. Une `writeProperty` que le modèle utilise déjà pour ces nœuds, comme `name`, est refusée.

Supprimez le graphe quand vous avez terminé :

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

Une projection est lue sous votre rôle : elle ne contient que les nœuds et les relations que vous pouvez voir. Elle n'appartient qu'à vous et dure aussi longtemps que votre [session de graphe](#graph-session). Elle contient la structure du graphe : les poids des relations, les propriétés de départ et les scores personnalisés pour certains nœuds (`sourceNodes`) sont refusés.

---

## Session de graphe {: #graph-session }

Chaque principal a un graphe de session unique, partagé par ses connexions Bolt, ses requêtes Cypher HTTP et ses appels MCP. Dans cette session, vous pouvez créer des nœuds et des relations qui n'existent que dans la session, visibles de ce seul principal, et les lire à côté des données gouvernées du modèle dans la même requête.

### Créer des nœuds éphémères {: #creating-ephemeral-nodes }

Un `CREATE` qui nomme une étiquette que le modèle n'enregistre pas produit un nœud éphémère. Les étiquettes suivent la même convention `Domain:Table` que les nœuds du modèle, avec un domaine réservé, `Session` :

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

La première étiquette libre d'un `CREATE` devient la table de stockage du nœud dans le domaine de session. Chaque étiquette supplémentaire est une balise : elle va dans une table de session `node_labels`, de sorte que `MATCH (n:Tag)` trouve le nœud et que `labels(n)` liste toutes ses étiquettes. Un `CREATE` qui nomme une étiquette de domaine est refusé par son nom ; les nœuds de session ne rejoignent jamais un domaine gouverné.

Un `CREATE` qui nomme exactement une table du modèle et aucune étiquette libre est une écriture gouvernée du modèle, comme auparavant.

### Créer des relations éphémères {: #creating-ephemeral-relationships }

Une relation éphémère peut porter n'importe quel nom de type. Lorsque son nom de type correspond à un type de jonction enregistré et que les deux nœuds d'extrémité sont des nœuds du modèle trouvés par MATCH, c'est une écriture de jonction gouvernée (voir §Écritures). Toute autre relation, dont une extrémité est éphémère ou dont le type n'est pas enregistré par le modèle, est limitée à la session.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

La ligne `Customer` est gouvernée ; `Note` et `HAS_NOTE` n'existent que dans la session.

### Lire les données de session à côté des données gouvernées {: #reading-session-data-beside-governed-data }

Un `MATCH` sur une étiquette qui a des correspondances de session s'étend pour inclure ces correspondances à côté des lignes du modèle, sous la gouvernance du rôle. Les étiquettes sans correspondance de session sont compilées exactement comme avant, et rien ne change pour une session qui ne contient aucun objet éphémère.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Si la session contient des nœuds `Note`, cette requête renvoie des clients du modèle joints à leurs notes de session. Les lignes `Customer` gouvernées sont lues sous les règles de lignes et les masques du rôle, comme toujours.

`labels(n)` sur un nœud du modèle renvoie son `Domain:Table` plus les balises de session que vous avez ajoutées avec `SET n:Tag`. Sur un nœud éphémère, elle renvoie les étiquettes que le `CREATE` lui a données.

### Ajouter et retirer des étiquettes sur des nœuds vivants {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` ajoute une étiquette à tout nœud de la session. Sur un nœud du modèle, il enregistre une balise de session ; le modèle lui-même n'est pas modifié. `REMOVE n:Label` retire une balise de session d'un nœud du modèle, ou toute étiquette d'un nœud éphémère. Les écritures d'étiquettes sur des nœuds du modèle prennent fin avec la session.

### Portée de la session {: #session-scope }

La session appartient au principal sur chaque surface : Bolt, Cypher HTTP et MCP. Elle est stockée par principal et conservée pendant `temp_tables.graph_session_retention_days` après son dernier usage. Elle prend fin quand le principal l'efface, quand les droits du principal changent, ou quand la rétention expire.

Une table temporaire SQL appartient à sa propre connexion et ne fait pas partie de la session de graphe ; seule la session de graphe est partagée entre les connexions d'un principal.

### Effacer la session {: #clearing-the-session }

Effacez la session depuis la page Cypher (`DELETE /data/cypher/session`) ou par l'outil MCP. Bolt n'a aucune procédure pour cela.

---

## Limitations

### Contraintes de conception {: #design-constraints }

1. **Clauses d'écriture prises en charge :**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Chacune s'exécute comme une écriture gouvernée en table. `MERGE` exécute MATCH puis CREATE sous les mêmes règles d'écriture. `DETACH DELETE` est gouverné quand le nœud a une cible exacte dans le modèle et que chaque relation détachée est une jonction enregistrée. `REMOVE n:Label` retire une étiquette de session ; `REMOVE` des propriétés d'un nœud du modèle est refusé. Les procédures APOC ne sont pas prises en charge.

2. **Les propriétés de relation n'existent que sur les arêtes adossées à une jonction.** Une arête déclarée sur une paire de colonnes de clé étrangère n'existe que comme métadonnée de jointure dans le modèle et ne stocke aucun attribut ; `WHERE r.since > 2020` ou `RETURN r.weight` n'a donc aucun sens sur elle. Une arête déclarée sur une table de jonction en porte. Les colonnes restantes de la table associative sont les propriétés de la relation, et `RETURN r` les renvoie. Un `WHERE` sur l'une d'elles est compilé en prédicat sur l'alias de la jonction ; il restreint donc le parcours lui-même au lieu de filtrer des lignes déjà assemblées. La table de jonction est retirée du côté nœuds du schéma du graphe : ici c'est une arête, partout ailleurs une table.

3. **Le parcours bidirectionnel** `(a)-[]-(b)` est réécrit en UNION ALL avant et arrière de chaque relation orientée correspondante du modèle. Chaque relation du modèle a une direction, et la syntaxe bidirectionnelle est un sucre qui se développe dans les deux sens. Les branches supplémentaires sont émises au niveau le plus externe de la requête. Un motif MATCH ultérieur de la même requête n'est pas dupliqué entre les branches, ce qui limite les motifs bidirectionnels dans une requête à plusieurs clauses MATCH.

4. **Un chemin non borné s'arrête à la profondeur maximale.** Un modèle de longueur variable sans borne supérieure (`[*]`, `[*2..]`, ou un `shortestPath` non borné) parcourt jusqu'à la profondeur maximale, 1000 sauts par défaut. Un parcours ne prend jamais deux fois la même relation dans un chemin, de sorte que sur un graphe fini il se termine de lui-même. La limite est un filet de sécurité. Un parcours qui l'atteint et pourrait continuer échoue avec `variable-length path exceeded the maximum depth 1000` ; vous n'obtenez jamais une réponse silencieusement tronquée. Écrivez une borne supérieure (`[*..10]`) quand vous savez jusqu'où vont les données.

   La valeur maximale est le paramètre d'opérateur `server.limits.graph_depth_limit` (variable d'environnement `PROVISA_GRAPH_DEPTH_LIMIT`). Elle prend effet pour la requête suivante, et les chemins de propriétés SPARQL la partagent.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Notes de comportement {: #behaviour-notes }

5. **`shortestPath` sur des chemins non autoréférentiels utilise un JOIN simple, sans tri par nombre de sauts.** Quand les types de départ et d'arrivée diffèrent et que le schéma n'a aucune relation autoréférentielle, le traducteur émet une chaîne de JOIN simple le long du plus court chemin du schéma. Ce chemin de code ne suit pas les sauts, il n'émet donc pas d'`ORDER BY hops`. Le résultat est le chemin de schéma structurellement le plus court. Il peut différer du plus court chemin à travers les données sur plusieurs lignes.

6. **Plusieurs chemins de schéma produisent un `UNION ALL`.** Lorsque deux chemins de schéma comportant le même nombre de sauts relient les mêmes types de départ et d'arrivée (par exemple `Person -[WORKS_AT]-> Company` et `Person -[MANAGES]-> Company`), les deux sont émis sous forme de branches `UNION ALL`. La déduplication des lignes apparaissant dans les deux branches n'est pas effectuée.

7. **Un seul `RelationshipMapping` par combinaison de paire source→cible et de rel\_type.** Si deux champs GraphQL du même type source produisent la même chaîne `rel_type` (après mise en majuscules) vers le même type cible, le second enregistrement écrase le premier dans `CypherLabelMap.relationships`. La clé de la relation inclut les noms des types source et cible ; des paires source/cible distinctes portant le même nom de type obtiennent donc chacune leur propre entrée et ne sont pas affectées.

8. **Les CTE de la clause `WITH` sont nommées `_w0`, `_w1`, …** Les noms sont attribués de manière positionnelle au sein d'un seul appel de traduction. La composition de plusieurs requêtes traduites (par exemple dans un lot) peut produire des collisions de noms de CTE si elles sont concaténées sans précaution.

### Couverture des expressions et des modèles {: #expression-and-pattern-coverage }

Les expressions Cypher sont analysées en un AST puis réduites nœud par nœud en SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). La grammaire suit la tour de précédence `oC_Expression` d'openCypher. Pris en charge : littéraux, paramètres, accès aux propriétés, `n.prop`, index et découpe (slice), arithmétique (`+ - * / % ^`), comparaison, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, booléens `AND` / `OR` / `XOR` / `NOT`, `CASE`, littéraux de liste et de carte, compréhensions de liste et de modèle (y compris la liaison de chemin `p = (…)`), projection de carte, `reduce`, les quantificateurs `all` / `any` / `none` / `single`, les sous-requêtes existentielles et les appels de fonction.

9. **Les étiquettes sont fixes ; il est impossible de créer des types d'objet via Cypher.** Une étiquette se résout en un domaine connu, un type d'objet connu ou un `domain:object_type` qualifié, l'ensemble fermé que définit le schéma enregistré. Cypher n'introduit jamais d'étiquette ni de type nouveau. Vous ne pouvez créer des instances que de types déjà définis dans une source de données accessible en écriture : `CREATE` écrit des lignes dans une telle table (voir §Writes) et ne peut pas définir de nouvelle étiquette ni de nouveau type. Les deux formes d'étiquette sont acceptées et expriment le même test, la forme postfixe `n:Label` et la forme longue `n IS :Label` (avec sa négation `n IS NOT :Label`). Une étiquette qualifiée s'écrit `n:domain:object_type`.

10. **`shortestPath` et `allShortestPaths` ne fonctionnent qu'à l'intérieur de `MATCH`.** Dans un motif (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`), ils se traduisent en CTE `WITH RECURSIVE` et exigent des nœuds source et cible étiquetés. Ils ne sont pas pris en charge en position d'expression, par exemple `RETURN shortestPath((a)-[*]->(b))` ou `WHERE length(shortestPath((a)-[*]->(b))) < 5`. La réécriture récursive part de la clause `MATCH`, et aucune sous-requête corrélée ne peut la porter.

11. **Les compréhensions de liste, `REDUCE` et les quantificateurs opèrent sur des valeurs de liste ; les compréhensions de modèle parcourent le graphe.** `reduce(...)`, `all/any/none/single(...)` et la compréhension de liste `[x IN list | …]` travaillent sur une expression de liste et se ramènent aux fonctions de liste d'ordre supérieur du moteur. Elles ne parcourent pas le graphe elles-mêmes. La compréhension de **modèle** `[(a)-[:R]->(b) WHERE p | e]` parcourt : son motif de graphe est traité comme une sous-requête corrélée, sa source est donc un parcours. Pour alimenter les formes de liste avec des résultats de parcours, utilisez `nodes(p)` / `relationships(p)` / `collect(...)`, ou directement une compréhension de modèle.
