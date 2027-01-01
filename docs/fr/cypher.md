# Cypher sur vos données relationnelles {: #cypher-over-your-relational-data }

**Vos tables sont déjà un graphe.** Une ligne est un nœud. Une clé étrangère ou une table de jonction est une relation. Provisa vous permet de les interroger en Cypher là où elles se trouvent, sans rien copier ni charger de base de données de graphe.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## Comment les tables deviennent un graphe {: #how-tables-become-a-graph }

| Dans votre modèle | En Cypher |
|---|---|
| Table | Label |
| Ligne | Nœud |
| Colonne | Propriété de nœud |
| Clé étrangère renseignée | Une relation sans propriétés |
| Ligne de jonction | Une relation |
| Les autres colonnes de la jonction | Propriétés de la relation |
| La colonne de type de la jonction, si elle en a une | Le type de cette relation |

Vous ne voyez que ce que votre rôle peut voir. Les règles de lignes et les masques s'appliquent à une requête Cypher comme au SQL, et une relation vers une table que votre rôle ne peut pas lire ne correspond à rien.

En lecture, une clé étrangère fonctionne exactement comme une table de jonction. Elle contient moins : chaque ligne pointe vers une autre ligne au plus, et le lien n'a pas de propriétés.

## Utilisez ce que vous connaissez {: #use-what-you-know }

Provisa réussit 3 570 des 3 880 cas de la suite de tests standard d'openCypher et n'en échoue aucun. Les 310 autres sont sautés à dessein, et la [page de conformité](conformance/cypher.md) donne la raison de chacun.

Neo4j Browser et les pilotes de Neo4j se connectent [par Bolt](#connect). Ces bibliothèques l'accompagnent :

- **Algorithmes de graphe.** 22 algorithmes de la bibliothèque Graph Data Science de Neo4j s'exécutent sous leurs noms Neo4j, dont PageRank et Louvain. Voir [Analytique de graphe](#graph-analytics).
- **APOC.** Vous disposez des appels couramment utilisés pour consulter un schéma, suivre des chemins et travailler avec du texte, des listes et des dates. [L'ensemble APOC livré avec Provisa](commands.md#the-apoc-set-provisa-ships) les nomme tous.

Certaines choses diffèrent de Neo4j. Un label que le modèle n'a pas est refusé : une faute de frappe ne peut donc pas passer pour une réponse vide. Les heures sont conservées à la microseconde.

---

## Se connecter {: #connect }

Cypher atteint vos données de trois façons, toutes sous la même gouvernance.

**HTTP.** Envoyez `POST /data/cypher` avec un corps JSON : `{"query": "...", "variables": {...}}`. Une lecture renvoie des lignes typées, et une écriture renvoie `affected_rows` avec le décompte de ce qu'elle a créé, défini et supprimé. Les nœuds, relations et chemins d'un `RETURN` reviennent en JSON :

| Valeur | Champs |
|---|---|
| Nœud | `id`, `label`, `tableLabel`, `properties` |
| Relation | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Chemin | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom et les pilotes Bolt se connectent à Provisa comme à un serveur Neo4j. Donnez à `PROVISA_BOLT_PORT` une valeur non nulle pour le démarrer ; il est désactivé par défaut. Pour TLS, définissez `PROVISA_BOLT_CERT` et `PROVISA_BOLT_KEY`.

Connectez-vous avec `bolt://` ou `neo4j://`, ou avec `bolt+s://` ou `neo4j+s://` sur TLS. Un pilote `neo4j://` demande quels serveurs utiliser, et Provisa répond avec l'adresse à laquelle le pilote s'est connecté : un proxy ou un port de conteneur mappé fonctionne donc. Un client qui n'envoie aucune adresse reçoit `PROVISA_HOSTNAME` (`server.hostname`) et le port Bolt. Si ce réglage n'est pas défini, la requête échoue et le nomme.

Vous vous connectez à Bolt avec votre utilisateur Provisa, et la base de données que vous choisissez est votre rôle. `SHOW DATABASES` liste `provisa_<role>`, qui contient vos domaines métier, et `provisa_ops_<role>`, qui y ajoute les domaines système. Changez avec `:use`.

**Arrow Flight.** Flight envoie le résultat sous forme de lots d'enregistrements Arrow. Utilisez-le pour amener un grand résultat dans un data frame ou un fichier. Voir [Exporter de grands résultats Cypher avec Arrow Flight](cypher-over-flight.md).

Sur HTTP et Bolt, une commande enregistrée est une procédure : `CALL command(args) YIELD col1, col2`. Les arguments positionnels remplissent dans l'ordre les arguments déclarés de la commande. Voir [Commandes](commands.md).

---

## Lire {: #read }

### Clauses

| Clause | Remarques |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Motifs de nœuds et de relations avec labels, variables et propriétés en ligne |
| `WHERE` | Après `MATCH`, `OPTIONAL MATCH` ou `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, propriétés, expressions et alias |
| `WITH` | Transmet des valeurs à la partie suivante de la requête, avec ses propres `WHERE`, `ORDER BY`, `SKIP` et `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` ou `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Transforme une liste en lignes |
| `CALL { … }` | Une sous-requête. Commencez-la par `WITH x` pour utiliser une variable de la requête externe, et elle s'exécute une fois par ligne |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | Ce que contient le graphe de votre rôle |

### Motifs {: #patterns }

| Motif | Correspond à |
|---|---|
| `(n)` | Tous les nœuds que votre rôle peut voir |
| `(n:Label)`, `(n:Domain:Label)` | Les lignes d'une table. Ajoutez le domaine quand deux domaines partagent un nom de table |
| `(n:Domain)` | Les lignes de toutes les tables d'un domaine |
| `(n:A\|B)` | Les nœuds qui ont l'un ou l'autre label |
| `(n:Label {prop: value})` | Les nœuds qui ont cette valeur de propriété |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | Une relation, dans le sens de la flèche |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | Une relation de n'importe quel type, dans un sens ou dans les deux |
| `(a)-[:TYPE*1..5]->(b)` | Un chemin d'une à cinq relations |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | Un chemin sans borne supérieure, jusqu'à la profondeur maximale (voir [Limites](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | Pour chaque paire d'extrémités, un chemin le plus court, ou tous ceux de cette longueur (voir [Limites](#limits)). Les deux extrémités ont besoin d'un label |

Vous pouvez tester un label dans une expression avec `n:Label` ou `n IS :Label`.

### Expressions

La grammaire des expressions est celle d'openCypher. Vous pouvez utiliser des paramètres (`$name`, et l'ancien `{name}`), l'arithmétique, les comparaisons, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` pour les expressions régulières, `IS NULL`, `CASE`, ainsi que `AND`, `OR`, `XOR` et `NOT`. Les listes et les maps peuvent être écrites, indexées et découpées.

| Forme | Exemple |
|---|---|
| Sous-requêtes | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Projection de map | `n { .name, .* , extra: expr }` |
| Compréhension de liste | `[x IN list WHERE x > 1 \| x * 2]` |
| Compréhension de motif | `[(a)-[:R]->(b) \| b.name]` |
| Quantificateurs | `any`, `all`, `none`, `single`, comme dans `any(x IN list WHERE x > 1)` |
| Réduction | `reduce(total = 0, x IN list \| total + x)` |

Un `RETURN` ou un `WITH` qui contient un agrégat regroupe selon ses autres éléments.

### Fonctions {: #functions }

| Genre | Fonctions |
|---|---|
| Agrégat | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Graphe | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| Liste | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| Chaîne | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Conversion | `toString`, `toInteger`, `toFloat`, `toBoolean`, chacune avec une forme `OrNull`, et `valueType` |
| Mathématiques | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` et les fonctions trigonométriques |
| Date et heure | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` et ses semblables, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Autres | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` est le logarithme naturel. `substring` compte à partir de 0. Une fonction que Cypher n'a pas est refusée, même quand le moteur sous-jacent en a une de ce nom.

### Noms et clés {: #names-and-keys }

La propriété d'un nœud est le nom publié de sa colonne : l'alias quand la colonne en a un, sinon le nom par lequel GraphQL et SQL la lisent. Le même nom fonctionne dans toutes les clauses.

Lire un nom qui n'est pas une propriété du label donne null, comme dans Neo4j. Une colonne que votre rôle ne peut pas voir se lit de la même façon, sans signe qu'elle existe. En écrire une est refusé avec `<Label> has no property <name>`.

Chaque nœud a une propriété intégrée, `_id`, qui est sa clé. Pour une clé composée, c'est l'identité du nœud, `Label|v1|v2`, avec chaque colonne de clé dans l'ordre de la clé et tout `|` ou `\` d'une valeur échappé par un `\`. Vous pouvez utiliser `_id` dans `WHERE`, `RETURN` et `ORDER BY`.

`id(n)` est autre chose : un entier permanent qu'aucun autre nœud ne partage, quel que soit son label. Bolt envoie le même nombre, et un algorithme de graphe le renvoie comme `nodeId`. `elementId(n)` est cet identifiant sous forme de texte.

Une colonne qui contient un objet est une map : `RETURN n.address` vous donne donc une map. Un champ GraphQL qui pointe vers un type enregistré est une relation, et vous l'atteignez en la suivant.

### Rechercher du texte {: #search-text }

Un label peut être recherché par son texte quand sa table a des colonnes étiquetées `natural_language` que votre rôle lit sans masque. `SHOW INDEXES` liste chaque index par son nom. Un index de nœuds est le label avec son domaine, reliés par `_`, puis `_fulltext` ; les relations d'une jonction en ont un nommé `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

La chaîne de recherche s'écrit comme dans Lucene : `+` exige un mot et `-` en exclut un. Les lignes sont classées par le sens autant que par mot-clé, les meilleures d'abord. `db.index.fulltext.queryRelationships` fait la même chose pour les relations et produit `relationship` et `score`. Les deux prennent `skip` et `limit`.

---

## Écrire {: #write }

Une écriture Cypher va à l'un de deux endroits. Les changements apportés aux lignes de votre modèle sont enregistrés dans la source. Tout le reste est conservé dans votre [session de graphe](#graph-session), où vous seul le voyez.

| Vous écrivez | Où cela va |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, un label qui nomme une table | Une nouvelle ligne dans la source |
| `CREATE (n:Note {text: 'call back'})`, un label que le modèle n'a pas | Votre session |
| `SET n.name = 'Ada'`, une colonne de la table du nœud | La source |
| `SET n.score = 7`, une propriété que la table n'a pas | Votre session, conservée à côté du nœud |
| `SET n:Vip` | Votre session, comme étiquette sur le nœud |
| `CREATE (a)-[:TYPE]->(b)`, un type stocké dans une table de jonction, entre deux nœuds du modèle | Une nouvelle ligne de jonction |
| `CREATE (a)-[:NOTED]->(b)`, un type que le modèle n'a pas | Votre session |

Une même instruction peut faire les deux. Dans `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, le client est une ligne dans la source et le reste demeure dans votre session.

### Écrire dans vos tables {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

Il vous faut le droit `write` et une autorisation pour l'opération qui couvre les colonnes que vous écrivez. Les règles de lignes et les masques s'appliquent comme à toute autre écriture, et la source doit accepter les écritures : une source en lecture seule les refuse.

Les relations et les suppressions ont leurs propres règles :

- Une relation stockée dans une table de jonction peut être créée, modifiée et supprimée. L'écriture va à la ligne de jonction et est gouvernée comme une écriture dans cette table.
- Une relation qui vient d'une clé étrangère ne peut qu'être lue. Pour la modifier, définissez la colonne de clé sur le nœud qui la porte.
- `DETACH DELETE` supprime la ligne et les lignes de jonction qui la relient à d'autres. L'opération est refusée quand le nœud a une relation qui vient d'une clé étrangère : aucune autre ligne ne se retrouve donc à pointer vers rien.
- Le `REMOVE` d'une colonne est refusé. Utilisez `SET n.column = null`.

Une écriture vide aussi les réponses en cache qu'elle périme, rafraîchit les répliques et les tables chaudes qui dépendent de la ligne, et envoie les événements de changement de la table.

### MERGE

`MERGE` cherche le motif et le crée quand rien ne correspond. `ON CREATE SET` et `ON MATCH SET` s'exécutent dans le cas que chacun nomme.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

La recherche et la création sont deux étapes. Si deux personnes exécutent le même `MERGE` au même moment, toutes deux peuvent ne rien trouver et toutes deux peuvent créer une ligne. Mettez une contrainte d'unicité sur la colonne dans la source quand cela compte.

---

## Session de graphe {: #graph-session }

Vous avez une seule session de graphe, partagée par vos connexions Bolt, vos requêtes HTTP et vos appels MCP. Les nœuds, relations, labels et propriétés que vous y ajoutez ne sont visibles que de vous. Vous les lisez à côté des données de votre modèle dans la même requête, et la source ne les voit jamais.

### Créer des nœuds {: #create-nodes }

Donnez à un nœud n'importe quel label que le modèle n'a pas, plusieurs labels, ou aucun :

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

Un nœud qui porte deux labels du modèle est lui aussi à vous seul, car aucune ligne ne peut appartenir à deux tables. Le nom d'un domaine ne peut pas servir seul de label. Les domaines sont fermés : rien dans une session ne peut donc passer pour des données gouvernées.

### Créer des relations {: #create-relationships }

Une relation de votre session peut avoir n'importe quel type et relier deux nœuds quelconques, les vôtres ou ceux du modèle :

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Lisez ensuite à travers les deux :

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Le client est lu sous les règles de lignes et les masques de votre rôle, comme toujours.

### Définir des labels et des propriétés {: #set-labels-and-properties }

`SET n:Label` ajoute un label à n'importe quel nœud. Sur un nœud du modèle, c'est une étiquette dans votre session, et `labels(n)` la liste après ceux du modèle. `REMOVE n:Label` la retire.

Une propriété que la table n'a pas est conservée dans votre session à côté du nœud. Chaque instruction suivante la lit. Sur vos propres nœuds et relations, vous pouvez aussi remplacer toutes les propriétés avec `SET n = {…}` ou en ajouter plusieurs avec `SET n += {…}`.

### Supprimer {: #delete }

`DELETE` retire vos propres nœuds et relations. Un nœud qui a encore des relations est refusé, comme dans Neo4j ; `DETACH DELETE` les retire avec lui. Vous pouvez supprimer plusieurs choses à la fois : `DETACH DELETE n, r`.

Si une instruction échoue, ce qu'elle a écrit dans votre session est annulé. Une ligne qu'elle avait déjà enregistrée dans une source reste enregistrée, et l'erreur le dit.

### Indexer ce que vous ajoutez {: #index-what-you-add }

Une grande session se lit plus vite avec un index :

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indexe une propriété de relation. `SHOW INDEXES` liste les index de la session et `DROP INDEX note_day` en retire un. Ces index sont destinés à vos propres labels et types. Un label du modèle est refusé, car ses index appartiennent à la source.

### La garder, l'enregistrer ou la vider {: #keep-it-save-it-or-clear-it }

Votre session est conservée pendant `temp_tables.graph_session_retention_days` après votre dernière utilisation. Elle se termine plus tôt si vous la videz ou si vos droits changent.

Vous pouvez l'enregistrer comme script Cypher et l'exécuter plus tard pour la reconstruire. La page Cypher a un bouton pour chaque action, à côté de la liste de ce que contient votre session. Sur HTTP :

| Requête | Ce qu'elle fait |
|---|---|
| `GET /data/cypher/session` | Liste les labels et les types de relation que vous détenez, avec leurs décomptes |
| `GET /data/cypher/session/script` | Renvoie les instructions qui ont construit la session, paramètres remplis |
| `DELETE /data/cypher/session` | La vide |

Un client MCP peut la vider avec un outil. Bolt n'a pas de procédure pour cela.

Les tables temporaires SQL sont à part : chacune appartient à sa propre connexion.

---

## Analytique de graphe {: #graph-analytics }

Les algorithmes de graphe s'exécutent avec les procédures de la bibliothèque Graph Data Science de Neo4j, appelées avec `CALL` par HTTP ou Bolt sous leurs noms Neo4j. Projetez un graphe nommé, exécutez un algorithme dessus, puis rapprochez la réponse de vos nœuds.

| Procédure | Ce qu'elle fait |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projette un graphe à partir de deux requêtes Cypher : l'une renvoie l'`id` de chaque nœud, l'autre le `source` et le `target` de chaque relation |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projette tous les nœuds des labels que vous nommez et les relations des types que vous nommez entre eux. Écrivez un label du modèle avec son domaine, comme dans `'PetStore:Pets'`. Les labels et les types de votre session de graphe fonctionnent aussi, seuls ou à côté de ceux du modèle, et `'*'` prend tout |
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
| `gds.<algorithm>.write` | Exécute l'un des algorithmes de `gds.pageRank` à `gds.kcore` et enregistre le résultat de chaque nœud comme propriété du nœud, dans votre session de graphe. `gds.pageRank.write` et `gds.louvain.write` en sont deux |
| `gds.util.asNode` | Renvoie le nœud que désigne un `nodeId` |
| `gds.util.asNodes` | Renvoie les nœuds que désigne une liste de valeurs `nodeId`, dans l'ordre de la liste |

Chaque algorithme a ces trois modes. `gds.pageRank.stream` renvoie une ligne par nœud, `gds.pageRank.stats` renvoie un résumé de l'exécution et `gds.pageRank.mutate` enregistre le résultat comme propriété dans le graphe projeté. Les algorithmes de `gds.pageRank` à `gds.kcore`, qui renvoient une valeur pour chaque nœud, en ont un quatrième : `write`, comme dans `gds.pageRank.write`, enregistre le résultat comme propriété sur les nœuds eux-mêmes, dans votre [session de graphe](#graph-session). Il renvoie les colonnes de `mutate`, avec `writeMillis` à la place de `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` et `gds.spanningTree` ne s'exécutent que sur des relations non orientées, comme dans Neo4j : projetez-les avec `gds.graph.project` et `{orientation: 'UNDIRECTED'}`. Une procédure GDS absente du tableau est refusée.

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

## Limites {: #limits }

**Un chemin non borné s'arrête à la profondeur maximale.** Un motif sans borne supérieure (`[*]`, `[*2..]` ou un `shortestPath` non borné) parcourt jusqu'à 1 000 relations par défaut. Aucun chemin n'utilise deux fois la même relation : sur la plupart des données, le parcours se termine donc bien avant. Un chemin qui atteint le maximum et pourrait continuer échoue avec `variable-length path exceeded the maximum depth 1000` ; vous ne recevez jamais une réponse tronquée en silence. Écrivez une borne supérieure, comme `[*..10]`, quand vous connaissez la profondeur de vos données.

Un opérateur fixe le maximum avec `server.limits.graph_depth_limit`, ou la variable d'environnement `PROVISA_GRAPH_DEPTH_LIMIT`. Il prend effet dès la requête suivante, et les chemins de propriétés SPARQL le partagent.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**Un chemin le plus court est le plus court que contiennent vos données.** Pour chaque paire d'extrémités, `shortestPath` donne un chemin comptant le moins de relations et `allShortestPaths` donne tous les chemins de cette longueur. Une borne inférieure (`[*2..5]`) ou un `WHERE` sur le chemin (`length(p) >= 2`) est satisfait d'abord, et la réponse est le chemin le plus court qui le satisfait. Entre deux labels, toutes les routes de votre modèle dans la limite de sauts sont explorées, de sorte que deux paires peuvent être reliées par des types de relation différents. Deux relations entre les mêmes nœuds sont deux chemins : `allShortestPaths` renvoie une ligne pour chacune.

**La recherche d'un chemin le plus court a une limite de taille.** Une instruction peut contenir 180 lectures, et une recherche entre deux labels qui en demande davantage ne va qu'aussi loin, en sauts, que ces lectures le permettent. Si un chemin plus long pouvait encore exister, la requête échoue avec `variable-length path exceeded the maximum depth N`, où N est le nombre de sauts explorés. Une requête qui ne peut pas le signaler, comme une requête avec `ORDER BY` ou une recherche dans `CALL { }`, est refusée avant son exécution. Écrivez une limite de sauts (`[*..4]`) ou nommez les types de relation pour chercher moins.

**Un chemin le plus court entre deux labels a besoin de clés non masquées.** La recherche joint chaque saut au suivant par les clés primaires des nœuds. Un rôle qui lit l'une de ces clés masquée est refusé avec `V005`, sauf quand le modèle n'a qu'une route entre les deux labels et qu'elle donne à chaque paire au plus un chemin.

**`shortestPath` a sa place dans `MATCH`.** Écrivez `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. Il ne peut pas être appelé dans `RETURN` ni dans `WHERE`.

**Une relation de clé étrangère n'a pas de propriétés.** `r.since` y vaut null. Enregistrez une table de jonction quand le lien lui-même a quelque chose à dire. Ses autres colonnes deviennent les propriétés de la relation, et un `WHERE` sur l'une d'elles restreint les relations suivies.

**Les labels et les types ne peuvent pas être calculés.** Un motif comme `(n:$label)` est refusé ; écrivez le label dans la requête.
