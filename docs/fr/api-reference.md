# Référence API {: #api-reference }

## Vue d'ensemble {: #overview }

Provisa expose des points de terminaison REST sous deux préfixes : `/data` pour l'exécution de requêtes et l'introspection de schéma, et `/admin` pour la gestion de la configuration. La plupart des points de terminaison de données requièrent un identifiant de rôle. Les opérations de configuration admin utilisent une API GraphQL Strawberry à `/admin/graphql`.

---

## Authentification {: #authentication }

Lorsque `auth.provider` est configuré dans `provisa.yaml`, tous les points de terminaison à l'exception de `/health` et `/setup/status` requièrent un en-tête `Authorization: Bearer <token>`.

Sans authentification configurée, le serveur fonctionne en mode développement. Toute requête est traitée comme l'identité `anonymous`, qui correspond à tous les rôles configurés avec un accès domaine générique.

**Connexion (`POST /auth/login`)** est fournie par le fournisseur d'authentification actif lorsque `provider: basic` est configuré. Le format des identifiants et la réponse dépendent du fournisseur.

**Introspection d'identité :**

```http
GET /auth/me
```

Renvoie l'id, l'e-mail, le nom d'affichage, les appartenances aux organisations et les affectations de rôle de l'utilisateur authentifié. En mode développement, renvoie `dev_mode: true` avec la liste de tous les id de rôle.

```http
GET /auth/provider-type
```

Renvoie `{"provider": "<name>"}` ou `{"provider": null}` lorsque l'authentification n'est pas configurée.

---

## Points de terminaison de données {: #data-endpoints }

### `POST /data/graphql`

Exécute une requête ou une mutation GraphQL.

**Corps de la requête :**

```json
{
  "query": "{ orders(where: {region: {eq: \"us\"}}) { id amount } }",
  "variables": {},
  "role": "org_admin",
  "extensions": {}
}
```

**Filtres.** Le `where` d'un champ prend une condition par colonne, chacune avec ses opérateurs : `eq`, `neq`, `in`, `is_null`, et sur les types ordonnés `gt`, `gte`, `lt`, `lte`, et sur le texte `like` et `ilike` (`like` sans tenir compte de la casse). Les conditions d'un même objet doivent toutes être vraies. `_and` et `_or` prennent une liste d'objets where, dont tous ou l'un au moins doivent être vrais ; `_not` prend un seul objet where, et garde les lignes pour lesquelles il n'est pas vrai. `_not` est le NOT de SQL : une comparaison avec une valeur nulle n'est ni vraie ni fausse, donc `{_not: {name: {eq: "x"}}}` ne garde pas une ligne dont le `name` est nul. Le nom d'une relation prend un objet where pour les lignes liées. Une colonne masquée ne peut pas être filtrée, dans `_not` comme ailleurs.

La requête s'exécute sous son rôle agissant : le rôle de l'utilisateur authentifié ou, en mode développement (sans authentification), l'en-tête `X-Provisa-Role`, `org_admin` en l'absence de l'en-tête. Le champ `role` du corps ne sélectionne pas de rôle. S'il est présent, il doit égaler le rôle agissant ; une valeur différente renvoie `400` avec le code `data.role_mismatch`, en nommant les deux rôles. La même règle s'applique à `POST /data/sql`, `POST /data/query` et `POST /query/nl`.

**GraphQL sur HTTP.** Le point de terminaison suit la spécification GraphQL-over-HTTP. Il répond aussi à `GET /data/graphql`, avec `query`, `operationName`, `variables` et `extensions` encodés dans l'URL (`variables` et `extensions` sous forme de chaînes JSON) ; une mutation envoyée en `GET` renvoie `405`. Une requête dont l'en-tête `Accept` cite `application/graphql-response+json` avant `application/json` reçoit une réponse de ce type de média ; toute autre requête reçoit `application/json`. Une requête qui n'est pas une requête GraphQL renvoie `400` : pas de corps, un corps qui n'est pas un objet JSON, ou un paramètre du mauvais type JSON (`query` et `operationName` sont des chaînes, `variables` et `extensions` des objets). Un document qui ne s'analyse pas ou ne se valide pas, ou dont les variables ne se convertissent pas, reçoit ses `errors` et aucune `data` : statut `200` avec `application/json`, et `400` avec `application/graphql-response+json` ou quand `Accept` demande un format de fichier comme CSV.

Le champ `extensions` prend en charge le protocole Automatic Persisted Query (APQ) :

```json
{
  "extensions": {"persistedQuery": {"sha256Hash": "<sha256-of-query>"}}
}
```

**En-têtes :**

- `X-Provisa-Role` : le rôle sous lequel s'exécuter (mode développement) ; avec l'authentification, une demande de rôle honorée seulement si le rôle est attribué à l'utilisateur
- `Accept` : format de réponse (voir Négociation de contenu)
- `Authorization` : `Bearer <token>` lorsque l'authentification est activée
- `X-Provisa-Redirect-Format` : format du fichier redirigé, par nom ou type MIME ; envoyé sans seuil, il force la redirection quelle que soit la taille
- `X-Provisa-Redirect-Threshold` : nombre de lignes au-delà duquel ce résultat est redirigé ; n'a besoin d'aucun autre en-tête et ne peut pas dépasser le seuil de l'opérateur
- `X-Provisa-Redirect` : `true` pour forcer la redirection sans condition

**Cache de réponses :** activation par requête avec la directive d'opération `@cached` (`query @cached(ttl: 60) { ... }`, `ttl` facultatif) ; la même directive s'applique au GraphQL envoyé via Arrow Flight. Cypher s'active avec une ligne `// @provisa cache=true` ou `// @provisa cache_ttl=N`, SPARQL (`/data/sparql`) avec une ligne `# @provisa cache=true` ou `# @provisa cache_ttl=N`, gRPC avec les métadonnées d'appel `x-provisa-cache: true` ou `x-provisa-cache-ttl: N`. Sans elle, la requête ne lit ni n'écrit le cache de réponses. L'en-tête de réponse `X-Provisa-Cache` indique `HIT` ou `MISS`. Voir [Cache](configuration.md#per-request-opt-in).

#### En-têtes de requête du cache de réponses {: #response-cache-request-headers }

`/data/graphql`, `/data/cypher`, la Neo4j Query API (`/db/{database}/query/v2`), `/data/rest` et `/data/jsonapi` acceptent aussi l'activation sous forme d'en-tête de requête. Chaque forme ci-dessous se comporte comme `@cached(ttl: N)` :

| En-tête | Équivalent à |
| --- | --- |
| `Cache-Control: max-age=N` / `Cache-Control: max-stale=N` | `@cached(ttl: N)` |
| `Cache-Control: max-stale` (sans valeur) | `@cached` (le TTL de l'opérateur) |
| `Cache-Control: no-cache` / `no-store` | pas de cache, comme si rien n'était envoyé |
| `x-provisa-cache: true` | `@cached` |
| `x-provisa-cache-ttl: N` | `@cached(ttl: N)` |

Une requête sans l'un de ces en-têtes et sans indication dans son texte n'est pas mise en cache, alors que les caches HTTP simples le font par défaut. Les paramètres de cache de l'opérateur s'appliquent toujours comme pour `@cached` : un en-tête ne rend jamais une lecture plus récente qu'ils ne le permettent, et n'est jamais refusé parce qu'il demande un `ttl` plus long. Les autres directives `Cache-Control` (`no-transform`, `min-fresh`, ...) sont ignorées, comme la RFC 9111 l'exige d'un cache.

Une requête peut indiquer l'activation plusieurs fois : dans son texte et dans un en-tête, ou dans deux en-têtes. Si elles concordent, la requête est mise en cache une fois comme demandé. Si elles divergent (par exemple `@cached(ttl: 60)` avec `Cache-Control: max-age=5`, ou `x-provisa-cache-ttl: 10` avec `Cache-Control: max-age=20`), la requête échoue avec `400` et le code `data.invalid_cache_control`, en nommant chaque forme envoyée. Une valeur `N` qui n'est pas un nombre entier de secondes échoue de la même façon. Aucune forme n'est préférée à l'autre.

```bash
curl -H 'Cache-Control: max-age=120' -H 'X-Provisa-Role: analyst' \
  'http://localhost:8001/data/rest/sales/orders?limit=10'
```

**Réponse (JSON en ligne) :**

```json
{
  "data": {
    "orders": [
      {"id": 1, "amount": 99.99}
    ]
  }
}
```

**Réponse (redirection) :**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

**Réponse (redirection à racines multiples) :**

```json
{
  "data": {
    "orders": null,
    "customers": null
  },
  "redirects": {
    "orders": {
      "redirect_url": "https://...",
      "row_count": 50000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    },
    "customers": {
      "redirect_url": "https://...",
      "row_count": 10000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    }
  }
}
```

Une réponse à racines multiples est diffusée en ligne quelle que soit la taille de ses champs, sauf si la requête demande une redirection. La clé `redirects` (au pluriel) associe alors les noms de champs aux informations de redirection.

**En-têtes de cache :**

- `X-Provisa-Cache: HIT|MISS`
- `X-Provisa-Cache-Age: <seconds>` (sur HIT)

**Capacités requises.** `QUERY_DEVELOPMENT` pour toutes les requêtes, y compris l'introspection.

---

### Négociation de contenu {: #content-negotiation }

| En-tête Accept | Format |
| --- | --- |
| `application/json` | JSON (par défaut) |
| `application/x-ndjson` | JSON délimité par des retours à la ligne |
| `text/csv` | CSV |
| `application/vnd.apache.parquet` | Parquet |
| `application/vnd.apache.arrow.stream` | Arrow IPC |

---

### Redirection {: #redirect }

Un résultat est écrit sur S3, et une URL pré-signée renvoyée, dans quatre cas :

- il a plus de lignes que le seuil configuré par l'opérateur ;
- il a plus de lignes que le seuil nommé par la requête, avec `X-Provisa-Redirect-Threshold: N` ou la directive GraphQL `@redirect(threshold: N)` ;
- la requête nomme un format et aucun seuil, avec `X-Provisa-Redirect-Format` ou `@redirect(format: ...)`, quelle que soit la taille ;
- la requête envoie `X-Provisa-Redirect: true`, quelle que soit la taille.

Avec un format et un seuil ensemble, le seuil décide et le format indique comment le fichier est écrit. Un résultat qui ne dépasse pas le seuil propre à la requête est renvoyé en ligne. `X-Provisa-Redirect: true` avec un seuil redirige quelle que soit la taille. Un seuil supérieur à celui de l'opérateur est refusé avec HTTP 403.

Le seuil de l'opérateur ne s'applique pas à une réponse JSON GraphQL sur HTTP. Elle est diffusée en ligne quelle que soit la taille, sauf si la requête demande une redirection de l'une des trois autres façons. Voir [Dimensionner Redis pour les grandes réponses GraphQL](configuration.md#size-redis-for-large-graphql-answers).

| Format de redirection | Écrit par | Mémoire |
| --- | --- | --- |
| `application/vnd.apache.parquet` | CTAS fédéré | Aucune ; les données ne transitent jamais par Provisa |
| `application/x-orc` | CTAS fédéré | Aucune ; les données ne transitent jamais par Provisa |
| `application/json` | Provisa | Limité par la mémoire |
| `application/x-ndjson` | Provisa | Limité par la mémoire |
| `text/csv` | Provisa | Limité par la mémoire |
| `application/vnd.apache.arrow.stream` | Provisa | Limité par la mémoire |

Pour les gros exports analytiques, utilisez la redirection Parquet ou ORC. Le moteur de fédération écrit directement dans S3 en parallèle, et aucune donnée ne passe par Provisa.

```yaml
X-Provisa-Redirect-Format: application/vnd.apache.parquet
X-Provisa-Redirect-Threshold: 1000
```

---

### `POST /data/sql`

Exécute du SQL brut à travers le pipeline de gouvernance de l'étape 2.

**Corps de la requête :**

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = 'us'",
  "role": "org_admin"
}
```

`params` (facultatif) porte les valeurs des espaces réservés `$1…$n` de l'instruction, dans l'ordre, séparément de son texte :

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = $1 AND amount > $2",
  "params": ["us", 100]
}
```

Les valeurs sont liées à l'exécution de l'instruction, par le moteur ou par le pilote de la source, et ne sont jamais écrites dans l'instruction ; une valeur ne peut donc pas changer ce qu'est l'instruction. Elles accompagnent exactement une instruction dont les marqueurs les numérotent exactement. Un lot d'instructions, un marqueur sans valeur ou une valeur qu'aucun marqueur ne prend est refusé avec `400` et le code `data.sql_parameters_do_not_fit` avant que l'instruction soit gouvernée ou exécutée. Une instruction sans marqueur est envoyée sans `params`, comme avant.

**Capacités requises :** `QUERY_DEVELOPMENT`.

Les violations de gouvernance sur `POST /data/sql` renvoient un statut HTTP 403.

**Réponse.** Même format que `/data/graphql` (lignes JSON par défaut, négociées via `Accept`).

---

### `POST /data/sql/search_text`

Recherche dans les colonnes de texte que l'appelant peut lire, et donne les résultats de chaque base de données dès qu'elle a terminé. C'est le même appel que `SELECT * FROM provisa.search_text(...)` envoyé à `POST /data/sql`, avec les mêmes droits, masques, règles de lignes, approbation et enregistrement d'audit. Cette autre forme donne une seule réponse finale classée.

**Corps de la requête :**

```json
{
  "question": "late payment",
  "k": 10,
  "domains": "sales,support",
  "tables": "",
  "role": "org_admin"
}
```

Seul `question` est obligatoire. `k` est le nombre de résultats demandés à chaque base de données (10 s'il est omis). `domains` et `tables` sont des noms séparés par des virgules qui restreignent la recherche. L'en-tête `X-Provisa-Role` choisit le rôle comme sur `POST /data/sql`.

**Réponse.** `text/event-stream`, un message JSON sur chaque ligne `data:`. Le champ `type` dit de quel message il s'agit.

| `type` | Quand | Autres champs |
| --- | --- | --- |
| `start` | En premier | `sources` : les bases de données parcourues. `rows` : les colonnes qui ne peuvent pas être parcourues, chacune avec sa raison |
| `source` | Une fois par base de données, dans l'ordre où elles terminent | `source` : la base de données. `rows` : ses meilleurs résultats, puis ses colonnes non parcourues. `remaining` : les bases de données encore en cours de recherche |
| `done` | En dernier, quand la recherche est complète | Aucun |
| `error` | En dernier, quand la recherche échoue après avoir commencé | `detail`, `code` (`null` quand l'erreur n'en a pas) et `params` |

```text
data: {"type":"start","sources":["PostgreSQL 1","PostgreSQL 2",null],"rows":[]}

data: {"type":"source","source":"PostgreSQL 2","rows":[{"domain":"sales","table":"notes","column":"body","row_key":"7","snippet":"Their late payment was waived","score":0.91,"ranked_by":"meaning+keyword","mentions":"[]","not_searched":null}],"remaining":["PostgreSQL 1",null]}

data: {"type":"done"}
```

Une ligne a les colonnes que renvoie `provisa.search_text` ; `mentions` est un tableau JSON sous forme de texte. `not_searched` vaut `null` pour un résultat. Pour une colonne qui n'a pas été parcourue, il contient la raison, et seuls `domain`, `table` et `column` sont remplis à côté.

- **Noms.** Une base de données est nommée par le libellé de son type ou de sa marque dans le sélecteur de sources, comme `PostgreSQL` ou `GitHub`. Quand une recherche en couvre deux semblables, elles sont numérotées, et un nom désigne la même base de données dans tous les messages de cette recherche. `Provisa` désigne les tables et vues propres à Provisa. `null` est la bibliothèque de référence, qui compte comme une base de données. Les identifiants de source ne sont jamais envoyés.
- **Bases de données refusées.** Une base de données dont toutes les lectures sont refusées au rôle n'est pas listée, et la numérotation ne la révèle pas. Une base refusée après le début de la recherche ne reçoit aucun message `source` et disparaît du `remaining` suivant.
- **Bases de données lentes ou en échec.** Ni les unes ni les autres ne font échouer la recherche. Une colonne dont la base de données a répondu par une erreur, ou n'a pas répondu à temps, figure dans les `rows` de cette base avec la raison. La recherche se termine par `error` quand aucune base de données n'a répondu.
- **Mots-clés.** Chaque mot anglais de la question est aussi recherché sous toutes les formes que lui donne le dictionnaire : `deliveries` trouve `delivery`, `paid` trouve `paying`, `went` trouve `goes`. Une ligne est notée selon les mots entiers qu'elle contient et qui sont l'une de ces formes. Les mots ne sont pas réduits à une racine : un nom et un verbe qui sont des mots différents du dictionnaire ne se trouvent donc pas l'un l'autre par mot-clé : `deliveries` ne trouve pas `delivered`. Un mot que le dictionnaire ne liste pas, comme un nom propre, un code ou un mot d'une autre langue, est recherché tel que saisi.
- **Classement.** Les résultats de chaque base de données sont classés entre eux. Ordonnez les résultats de plusieurs bases de données par `score`.
- **Limite de temps.** La recherche s'exécute jusqu'à ce que le délai de sa requête soit presque atteint, puis nomme ce qui n'a pas terminé.
- **Annulation.** Fermez la requête. Les instructions encore en cours sont annulées par leurs pilotes. [Trois pilotes n'ont pas d'annulation](engines.md#statements-that-cannot-be-cancelled).

Un appel refusé avant le premier message est une erreur HTTP ordinaire. Le texte d'un message `error` est expurgé comme celui d'une erreur HTTP.

---

### `POST /data/query`

Un seul point de terminaison pour tous les langages de requête. Il accepte GraphQL, SQL ou Cypher et détecte lequel il a reçu.

Les requêtes Cypher peuvent aussi être soumises au point de terminaison dédié `POST /data/cypher`.

**Corps de la requête :**

```json
{
  "query": "{ orders { id } }",
  "variables": {},
  "role": "org_admin"
}
```

`variables` contient les variables d'une requête GraphQL, ou les paramètres d'une requête Cypher par nom, sans le `$`. `POST /data/cypher` les prend de la même façon. Sur les deux points de terminaison, une requête Cypher qui envoie `params` est refusée avec `400` et le code `cypher.refused`.

Renvoie `{"data": ...}` pour GraphQL, `{"columns": [...], "rows": [...]}` pour SQL et Cypher.

Les en-têtes `X-Provisa-Redirect`, `X-Provisa-Redirect-Format` et `X-Provisa-Redirect-Threshold` s'appliquent aux trois. Voir [Redirection](#redirect).

---

### `POST /data/sql/explain`

Explique ou analyse une instruction SQL à travers le pipeline gouverné.

Le point de terminaison enveloppe le SQL **gouverné** dans la syntaxe EXPLAIN du dialecte, c'est-à-dire l'instruction qui s'exécute sous le rôle de l'appelant après RLS et masquage. Le plan affiché est celui de la version autorisée de la requête. Ce n'est pas le plan de l'entrée brute.

**Corps de la requête :**

```json
{
  "sql": "SELECT id, amount FROM orders",
  "role": "org_admin",
  "analyze": false
}
```

Définissez `analyze: true` pour exécuter EXPLAIN ANALYZE. La requête s'exécute et le plan porte des nombres de lignes et des durées réels. Tous les dialectes ne prennent pas en charge ANALYZE ; voir le tableau dans [Plans de requête et statistiques](engines.md#query-plans-and-statistics).

**Réponse.** `{"plan": "<plan text or JSON>", "dialect": "trino", "analyzed": false}`

`400` lorsque le dialecte ne prend pas en charge EXPLAIN, ou lorsque `analyze: true` est demandé sur un dialecte qui ne le prend pas en charge (p. ex. SQLite).

---

### `GET /data/engine/state`

Renvoie l'état actuel du shard moteur sans le réveiller.

L'interface interroge ce point de terminaison pour afficher une bannière de démarrage pendant le démarrage à froid du moteur. Il ne réveille jamais le moteur ; l'interroger est donc sans risque et ne compte pas comme activité pour l'arrêt sur inactivité.

**Réponse :**

```json
{"state": "ready"}
```

Valeurs possibles :

| État | Signification |
| --- | --- |
| `always-on` | Bureau, auto-hébergé, ou coordinateur apporté par le client ; aucune gestion de cycle de vie |
| `ready` | Le shard est actif et accepte les requêtes |
| `starting` | Démarrage à froid en cours |
| `stopped` | Le shard est réduit à zéro |

---

### `POST /data/engine/prewarm`

Déclenche un réveil du moteur sans exécuter de requête.

Renvoie `202 Accepted` immédiatement, et le réveil se fait en arrière-plan. Utilisez-le quand vous voulez le moteur prêt avant la première requête, par exemple depuis un ordonnanceur qui lance des requêtes quelques minutes plus tard.

**Réponse.** `202 Accepted`, corps `{"started": true}`

---

### `GET /data/rest/{domain_id}/{table_name}`

Point de terminaison REST simple auto-généré pour chaque table enregistrée. La chaîne de requête est mappée aux arguments GraphQL et la requête est compilée et exécutée via le même pipeline (sécurité au niveau des lignes, masquage, routage) que GraphQL.

**Paramètres de requête :**

- `limit` : nombre maximal de lignes (≥ 1)
- `offset` : nombre de lignes à ignorer (≥ 0)
- `fields` : noms de champ séparés par des virgules, tels que les écrit le schéma GraphQL, en camelCase avec la convention de nommage par défaut, par ex. `?fields=orderId,amount` (par défaut, tous les champs scalaires). Les noms de champ de `filter` et `orderBy` suivent la même écriture. JSON:API prend à la place le nom physique de la colonne (`fields[orders]=order_id`).
- `filter` : tableau JSON d'objets de filtre `{"field", "comparator", "value"}`. Une valeur est lue selon le type de sa colonne : `"100"` sur une colonne numérique se compare comme 100 ; une valeur que le type de la colonne ne peut contenir renvoie `400`.
- `where` : une condition entière en un objet JSON, de la même forme que l'argument `where` de GraphQL : `_and`, `_or`, `_not`, tous les opérateurs et la condition propre à une relation, p. ex. `?where={"_or":[{"region":{"eq":"EU"}},{"customer":{"name":{"like":"A%"}}}]}`. Les noms suivent l'orthographe GraphQL. Une requête donne `filter` ou `where` ; les deux ensemble renvoient `400`.
- `orderBy` : tableau JSON d'objets de tri `{"field", "direction"}`. `direction` est l'une des six valeurs du [format `orderBy`](#orderby-argument-format). `field` peut être un chemin à points à travers une relation vers un seul élément (`customer.name`) ; avec `groupBy`, il peut être `aggregate.count` ou `aggregate.<function>.<field>`.
- `fieldArgs` : les arguments des champs lus, en un objet JSON par chemin à points du champ, p. ex. `?fields=id,lines.sku&fieldArgs={"lines":{"order_by":[{"sku":"asc"}],"limit":2}}`. La clé `""` est la table elle-même et prend les arguments sans paramètre propre, comme `distinct_on` ou `having`. Un chemin que la requête ne lit pas renvoie `400`.
- `params` : les paramètres de la table en un objet JSON par nom de paramètre, p. ex. `?params={"region":"EU"}`. Une table enregistrée sur une API, ou une table de requête, a un paramètre pour chaque entrée que prend sa source. Une lecture sans un paramètre obligatoire renvoie `400` en le nommant, de même qu'un nom pour lequel la table n'a pas de paramètre. Chaque valeur est vérifiée selon le type de son paramètre.

Les valeurs de filtre et de paramètre voyagent comme variables à côté du texte GraphQL que construit l'endpoint : une valeur contenant un guillemet est comparée telle qu'écrite.

Le rôle authentifié est requis ; les requêtes non authentifiées renvoient `401`. Une spécification OpenAPI pour ces routes est servie à `GET /data/rest/openapi.json` avec l'interface Swagger UI à `GET /data/rest/docs`.

**Cache de réponses :** activation par un en-tête de requête, `Cache-Control: max-age=N` ou `x-provisa-cache: true` (voir [En-têtes de requête du cache de réponses](#response-cache-request-headers)). Chaque réponse porte `X-Provisa-Cache: HIT|MISS`, et `X-Provisa-Cache-Age` en cas de succès.

#### Explorateur OpenAPI / Swagger UI {: #openapi-swagger-ui-explorer }

La page de l'explorateur OpenAPI (`/app/openapi`) intègre Swagger UI dans une iframe isolée. La spécification est limitée au rôle : seules les tables et colonnes visibles par le rôle courant apparaissent, et le sélecteur de domaine peut la restreindre davantage. L'interface passe d'elle-même du thème clair au thème sombre.

La page charge le HTML de la spécification avec `fetch()` au lieu d'un `src` direct d'iframe. La requête porte ainsi le jeton bearer de la session, et les requêtes relatives de Swagger UI se résolvent sur la même origine.

Ouverte depuis un lien NL « Ouvrir dans OpenAPI », ou depuis « Voir dans OpenAPI » dans le panneau Provisa de la page GraphQL, la page déplie le point de terminaison cible, remplit les paramètres de requête à partir de l'URL qu'elle reçoit (p. ex. `aggregate`, `groupBy`) et clique sur Execute, en interrogeant le DOM pour que chaque étape se termine avant la suivante.

---

### `GET /data/jsonapi/{domain_id}/{table_name}`

Point de terminaison conforme à [JSON:API](https://jsonapi.org) auto-généré pour chaque table enregistrée. Même sécurité au niveau des lignes, masquage et routage que GraphQL.

**En-tête `Accept` :** doit inclure `application/vnd.api+json` (le type MIME JSON:API) sinon la requête renvoie `406`.

**Paramètres de requête :**

- `fields[<type>]` : jeux de champs clairsemés, par ex. `?fields[orders]=amount`. Les noms sont les noms physiques des colonnes, par ex. `fields[orders]=order_id`, comme pour `filter[...]`, `sort` et les clés d'attribut émises. REST prend à la place l'écriture GraphQL (`fields=orderId`).
- `filter[<col>]` / `filter[<col>][<op>]` : p. ex. `?filter[region]=US`, `?filter[amount][gt]=100`. Une valeur est lue selon le type de sa colonne ; une valeur que le type ne peut contenir renvoie `400`.
- `filter` : une condition entière en un objet JSON, comme le `where` du point de terminaison REST, avec les noms physiques : `?filter={"_or":[{"region":{"eq":"EU"}},{"order_total":{"gt":100}}]}`.
- `params` : les paramètres de la table en un objet JSON par nom de paramètre, p. ex. `?params={"region":"EU"}`, comme sur l'endpoint REST. Un paramètre obligatoire manquant renvoie `400` en le nommant ; un nom inconnu ou une valeur de mauvais type renvoie `400` avec `source.parameter` égal à `params`. Les liens de pagination conservent le paramètre.
- `sort` : séparé par des virgules, préfixe `-` pour l'ordre décroissant, p. ex. `?sort=-created_at,amount`. Une clé peut être un chemin à points à travers une relation vers un seul élément (`customer.name`) et peut se terminer par `:nulls_first` ou `:nulls_last`. Avec `groupBy`, elle peut être `aggregate.count` ou `aggregate.<function>.<column>`.
- `page[number]` / `page[size]` : pagination
- `page[offset]` : les lignes sautées avant la première page, pour un début qui n'est pas un multiple de `page[size]`
- `fieldArgs` : les arguments des champs lus, comme sur le point de terminaison REST, avec les noms physiques
- `page[total]` : `true` compte les lignes qui correspondent au filtre et renvoie `meta.total` et `links.last`. Sans lui, la réponse ne porte que `links.self`, `links.first`, `links.prev` et `links.next`, et la base de données n'exécute aucun comptage. Toute valeur autre que `true` ou `false` renvoie `400`. Les liens d'une réponse conservent le paramètre.
- `aggregate` : fonctions d'agrégation séparées par des virgules à exécuter à la place de la récupération de lignes : `count`, `sum`, `avg`, `stddev`, `variance`, `min`, `max`. Utilisez `?aggregate=count,sum` pour demander un sous-ensemble. Les réponses d'agrégation renvoient `data: null` avec les résultats dans `meta.aggregate`.
- `groupBy` : noms de colonnes séparés par des virgules ; utilisé avec `?aggregate=` pour regrouper les résultats. Seules les colonnes dans l'énumération `DistinctOnColumn` de la table sont valides ; le serveur renvoie `400` pour toute colonne que le rôle ne peut pas voir.
- `includeNodes` : `true` pour inclure les colonnes scalaires de la table de base (et les scalaires de dimension jointe nommés dans `include=`) à l'intérieur du tableau `nodes` de chaque ligne de groupe. Requis lorsqu'une requête de regroupement NL demande aussi des détails de dimension.

- `include` — noms de relation séparés par des virgules, en graphie physique, p. ex. `?include=order_items,shipment` : chaque ressource liée est renvoyée une fois dans `included`, et chaque ressource principale relie ce qu'elle inclut sous `relationships.<name>.data` (une liste d'identifiants de ressource pour une relation à plusieurs, un identifiant ou `null` pour une relation à un).

Les réponses sont des objets ressource avec `type`/`id`/`attributes`. Aucune table n'est refusée parce qu'elle ne déclare pas de clé primaire. L'`id` d'une ressource est choisi dans cet ordre :

1. Sa clé primaire déclarée. Pour une clé composée, les valeurs sont jointes par `:` dans l'ordre de la clé (`7:2` pour la ligne 2 de la commande 7). Un `:` ou un `\` dans une valeur est échappé par `\`.
2. La colonne vers laquelle pointe une relation approuvée.
3. Une colonne nommée `id`.
4. La position de la ressource dans la réponse.

Une recherche de ressource unique (`GET /data/jsonapi/{domain_id}/{table_name}/{id}`) n'est proposée que lorsque l'id est un vrai identifiant (l'un des trois premiers). Une table identifiée seulement par position répond aux requêtes de liste et aux inclusions, mais pas aux recherches de ressource unique.

Pour `include`, une ressource atteinte par une relation plusieurs-à-un est identifiée par la colonne vers laquelle cette relation pointe. Une ressource atteinte par une relation un-à-plusieurs est identifiée par sa clé primaire quand il y en a une déclarée, sinon par sa position parmi les ressources incluses de son parent. Chaque ligne enfant reste sa propre ressource.

Les erreurs suivent la forme de l'objet d'erreur JSON:API.

**Cache de réponses :** activation par un en-tête de requête, `Cache-Control: max-age=N` ou `x-provisa-cache: true` (voir [En-têtes de requête du cache de réponses](#response-cache-request-headers)). Chaque réponse porte `X-Provisa-Cache: HIT|MISS`, et `X-Provisa-Cache-Age` en cas de succès. Deux formes divergentes renvoient `400` sous forme d'objet d'erreur JSON:API.

#### Commandes JSON:API {: #jsonapi-commands }

Les commandes attribuées à un rôle sont servies à `/data/jsonapi/<domain>/commands/<name>`.

- Une commande de type requête : `GET /data/jsonapi/<domain>/commands/<name>` avec les mêmes paramètres `filter`, `sort`, `page[number]`, `page[size]` et d'arguments déclarés que prennent les lectures de table. Les lignes sont renvoyées sous `meta.rows` ; une ligne de commande n'est pas une ressource, il n'y a donc pas d'enveloppe `data`.
- Une commande de type mutation : `POST /data/jsonapi/<domain>/commands/<name>`. Le corps est un objet JSON dont le champ `meta` contient les arguments de la commande. La réponse porte la valeur de retour sous `meta`.

Le nom `commands` est réservé : une table nommée `commands` est refusée à l'enregistrement, de sorte que le chemin des commandes ne masque jamais une table.

#### Explorateur JSON:API {: #jsonapi-explorer }

La page de l'explorateur JSON:API (`/app/jsonapi`) est une interface navigateur sur ces points de terminaison. Sélectionnez une table dans la liste groupée par domaine, puis configurez :

- **Champs** — choisissez les colonnes à inclure (jeu de champs partiel) ; ne rien cocher pour demander chaque colonne
- **Relations** — sélectionnez les noms de relation dérivés de clé étrangère à charger via `?include=`
- **Filtre** — champ, opérateur (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `like`) et valeur
- **Tri** — un champ, ascendant ou descendant
- **Agrégation** — choisissez les colonnes de regroupement dans la liste validée par le serveur, puis cochez une ou plusieurs fonctions d'agrégation ; lorsque des colonnes de regroupement sont sélectionnées, une case « Inclure les nœuds » ajoute les colonnes scalaires de la table de base à chaque ligne
- **Taille de page** — ressources par page, avec navigation première/précédente/suivante/dernière

Les résultats s'affichent dans une vue résumée mise en forme (fiches ressources avec ancres de relation cliquables) ou un onglet JSON brut. L'URL de la requête en direct est affichée et peut être copiée. La sélection de table et la taille de page persistent d'une session à l'autre dans `localStorage`.

Lorsqu'elle est atteinte depuis un lien NL « Ouvrir dans JSON:API », l'explorateur présélectionne la table et amorce le sélecteur d'agrégation à partir des paramètres de requête générés par NL, puis exécute automatiquement la requête.

---

### `POST /query/nl`

Soumet une question en langage naturel. Le service démarre une tâche asynchrone et renvoie `202 Accepted` avec un `job_id` immédiatement. Requiert un fournisseur LLM configuré sous la section de configuration `ai_models`.

**Corps de la requête :**

```json
{"q": "How many orders were placed last month?", "role": "org_admin"}
```

`strict` fixe ce que les requêtes générées peuvent utiliser : `"api"` (la valeur par défaut), `"sql_cypher"` ou `"any_join"`. Pour un rôle qui ne peut pas contourner les relations approuvées, la dernière est traitée comme `"sql_cypher"`. `GET /query/nl/mode` liste les choix dont dispose le rôle actif, sous la forme `{"choices": [...]}`. Les anciennes valeurs `true` et `false` fonctionnent toujours, comme `"api"` et `"any_join"`.

Renvoie `{"job_id": "<id>"}`. Dépasser la limite de débit NL par rôle renvoie `429` avec un en-tête `Retry-After`.

**Récupérer le résultat :**

- `GET /query/nl/{job_id}` : interrogation. Renvoie le document de la tâche.
- `GET /query/nl/{job_id}/stream` : SSE. Un événement `branch` par cible de génération à mesure qu'elle se termine, puis un événement `done`.

Trois boucles de génération (Cypher, GraphQL, SQL) s'exécutent en parallèle, chacune validée par le compilateur et affinée en cas d'erreur. L'invite est délimitée au schéma visible du rôle. Le document de résultat classe chaque branche par cible :

```json
{
  "job_id": "<id>",
  "state": "complete",
  "branches": {
    "cypher":  {"query": "MATCH ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "graphql": {"query": "{ ... }",   "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "sql":     {"query": "SELECT ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"}
  }
}
```

`elapsed_ms` est la durée d'exécution de la requête, et `route` la façon dont elle a reçu sa réponse : `direct` (par sa source), `engine` (par le moteur de fédération) ou `cache`. Les deux valent `null` pour une branche sans requête ; `route` vaut aussi `null` pour une lecture de ligne JSON:API ou OpenAPI, à laquelle répond son propre point de terminaison.

Une branche qui épuise ses itérations renvoie `query: null`, `result: null` et une chaîne `error`. Chaque requête générée s'exécute avec les droits du consommateur et la gouvernance de l'étape 2 ; le service ne contourne jamais la gouvernance.

#### La page Ask your data {: #the-ask-your-data-page }

**Ask your data** est un [agent](define-an-agent.md) livré avec Provisa, sur la page Agents. Il travaille dans les domaines et avec le rôle choisis dans la zone de question. Entrée pose la question, et Maj+Entrée ajoute une ligne. La réponse s'ouvre sur un résumé et les lignes, tracées en graphique quand elles s'y prêtent et en tableau sinon. À côté, la page dit comment la question a reçu sa réponse, et en dessous elle montre la requête dans chaque langage. Vous pouvez poser une question complémentaire au bas de la page.

#### Group-By NL avec détails de dimension {: #nl-group-by-with-dimension-details }

Prenez une requête NL avec regroupement qui projette aussi des colonnes d'une table de dimension jointe, comme « nombre de demandes par utilisateur avec nom d'utilisateur et e-mail ». L'exécuteur dérive des chemins pointés par champ (`dim_paths`) des colonnes de dimension du SELECT. Ces chemins remplissent le paramètre `includeNodes=` dans les URL générées pour les panneaux JSON:API et OpenAPI, si bien que ces panneaux demandent les mêmes champs de dimension jointe que ceux résolus par les branches SQL et GraphQL. Sans eux, `includeNodes=true` ne renverrait que les champs scalaires propres de la table d'agrégat de base.

Sur le panneau gRPC, le `{Type}GroupByRequest` généré porte `include_nodes` (booléen) et `include` (chaîne répétée de noms de champs de relation). Le `{Type}GroupByRow` renvoyé inclut un champ `nodes` typé avec les lignes de détail de dimension.

---

### `GET /data/sdl`

Renvoie le SDL GraphQL pour le schéma d'un rôle.

**En-têtes :** `X-Provisa-Role: <role_id>` (requis)

**Paramètres de requête :**

- `domain` : id de domaine séparés par des virgules. Lorsque défini, la réponse est filtrée au(x) domaine(s) nommé(s) et aux tables accessibles depuis eux.

**Réponse :** SDL GraphQL en `text/plain`.

---

### `GET /data/introspection`

Renvoie le JSON d'introspection GraphQL, optionnellement filtré par domaine.

**En-têtes :** `X-Provisa-Role: <role_id>` (requis)

**Paramètres de requête.** `domain` — id de domaine séparés par des virgules.

**Réponse :** résultat d'introspection en `application/json`.

---

### `GET /data/graph-schema`

Renvoie la vue en graphe du schéma du rôle : étiquettes de nœud et leurs types de relation, pour les clients Cypher/graphe. Inclut `pk_columns` par étiquette de nœud afin que les appelants puissent déterminer les colonnes de clé primaire.

**Réponse.** `application/json` avec `node_labels` (chacune portant `pk`/`pk_columns`) et `relationship_types`.

Chaque type de relation porte aussi `junction_table_name` et `properties`. Sur une arête de jonction, le premier nomme la table associative qu'elle traverse, et le second liste ses colonnes, lisibles en `r.attr` et filtrables dans `WHERE`. Sur une arête de clé étrangère, le nom vaut `null` et la liste est vide ; c'est ainsi qu'un client distingue les deux. La table de jonction n'est jamais un label de nœud. C'est l'arête : elle n'a donc ni étiquette dans un client de graphe ni ligne dans `node_labels`.

---

### `GET /data/domains`

Renvoie les id de domaine accessibles au rôle demandeur.

**En-têtes :** `X-Provisa-Role: <role_id>` (requis)

**Réponse :** `["sales", "support", ...]`

---

### `GET /data/schema-version`

Renvoie la chaîne de version de schéma actuelle. Combine un nonce par démarrage avec un compteur de reconstruction. Les clients utilisent ceci pour invalider les caches de schéma après les redémarrages du serveur.

**Réponse :** `{"version": "<boot-id>-<counter>"}`

---

### `GET /data/catalog`

Renvoie le catalogue du rôle sous lequel s'exécute la requête : les tables servies à ce rôle, telles que les donne la liste Arrow Flight.

**Réponse.** `{"tables": [{"path": ["<domain>", "<table>"], "schema": "<base64>"}]}`. `schema` est le schéma Arrow de la table dans l'encodage Arrow IPC : chaque colonne sous le nom par lequel SQL la lit, avec son type enregistré, sa description et ses métadonnées de clé (`primary_key`, `references`) dans les métadonnées du champ. Les commandes et les métriques ne sont pas listées.

Le rôle est celui qu'a établi la couche d'authentification (`X-Provisa-Role` peut demander un rôle détenu, ou un ensemble séparé par des virgules). Un déploiement sans fournisseur d'authentification liste le catalogue entier, comme la liste Flight. Le pilote JDBC lit cette route lorsque le port Flight est injoignable.

---

### `GET /data/proto/{role_id}`

Renvoie le fichier `.proto` auto-généré pour un rôle.

**Réponse :** schéma protobuf en `text/plain`.

`{role_id}` est un rôle détenu par l'appelant, ou un ensemble de rôles détenus séparés par des virgules (`analyst,org_admin`), servi comme le méta-rôle de l'ensemble : l'union de ce qui est accordé à ses membres. Un rôle que l'appelant ne détient pas est refusé avec `403 auth.role_not_assigned`, et un identifiant de méta-rôle nommé directement avec `403 auth.meta_role_named`. `?domains=a,b` restreint le proto à ces domaines ; un domaine que le rôle n'atteint pas est refusé avec `403 data.domain_not_accessible`. Un rôle sans surface de données répond `404 data.no_proto_for_role`, un rôle inconnu `404 data.no_role` et un modèle pas encore construit `503 data.schema_cache_not_ready`.

Chaque table du schéma du rôle produit un `message` proto. Les relations produisent des champs de message imbriqués. Le service ne liste des RPC que pour les tables à la racine du schéma du rôle, les mêmes que celles de son type `Query` GraphQL ; une table liée a son message et s'atteint par sa relation.

Ajoutez `?domains=a,b` pour restreindre le fichier à ces domaines. Le service liste alors des RPC pour les tables propres aux domaines choisis ; les tables qui leur sont liées apparaissent comme messages.

Le fichier suit le modèle. Il est régénéré avec le schéma du rôle chaque fois que le modèle ou le rôle change, y compris pour un méta-rôle. Correspondance des types : `integer → int32`, `bigint → int64`, `varchar → string`, `decimal → double`, `boolean → bool`, `timestamp → google.protobuf.Timestamp`.

---

### `GET /data/subscribe/{table}`

Flux Server-Sent Events pour les notifications de changement en temps réel d'une table.

La livraison des notifications utilise un fournisseur enfichable choisi selon le type de source : les sources PostgreSQL utilisent `LISTEN/NOTIFY` (via asyncpg), les sources MongoDB utilisent Change Streams (`collection.watch()`), et les sources Kafka utilisent des groupes de consommateurs. Chaque fournisseur implémente une interface de surveillance asynchrone commune. Le filtrage par sécurité au niveau des lignes et la validation de schéma s'appliquent quel que soit le fournisseur. Les sources WebSocket et RSS sont également prises en charge.

**En-tête — `X-Provisa-Sink`.** Définissez-la sur une cible Kafka (p. ex. `kafka://broker:9092/topic`) pour rediriger les événements de changement vers un puits Kafka au lieu de la réponse SSE. Le serveur lance un consommateur de puits et renvoie `202 Accepted` plutôt qu'un flux ouvert.

### `POST /data/sources/{source_id}/signal`

Indique à Provisa qu'une source a changé, sans lignes : le récepteur du signal de changement `signal`. Chaque table de la source dont le signal de changement est `signal` (le sien, sinon celui de sa source) est traitée comme écrite, comme pour une écriture via Provisa : ses réponses en cache sont supprimées, les vues matérialisées qui la lisent deviennent périmées et une construction de sa réplique est demandée. La construction d'une table protégée en charge attend sa fenêtre hors pointe. `?table=schema.table` signale une table.

Le rôle de l'appelant a besoin du droit d'écriture et doit atteindre le domaine de chaque table qu'il signale. La réponse est `202 Accepted` avec les tables signalées :

```json
{"signalled": ["public.orders"]}
```

Une source qui n'existe pas, ou une `table` qu'elle n'a pas, répond `404` ; une source sans table sur le signal de changement `signal` répond `409`, car rien ne serait rafraîchi.

---

## Points de terminaison REST admin {: #admin-rest-endpoints }

### Config

#### `GET /admin/config`

Télécharge le `provisa.yaml` actuel en `application/x-yaml` avec un en-tête `Content-Disposition: attachment`.

#### `PUT /admin/config`

Téléverse un YAML de configuration révisé. Le serveur écrit une sauvegarde `.bak`, enregistre le nouveau fichier, recharge à partir de lui les réglages du déploiement et l'applique au magasin du modèle comme un amorçage explicite et unique : ce que déclare le fichier est ajouté ou mis à jour via le magasin du modèle, et rien n'est retiré. Un redémarrage ultérieur lit les réglages du fichier et n'applique plus jamais son modèle ; après le premier démarrage, seul le magasin du modèle possède le modèle.

**Corps de la requête :** contenu YAML brut.

**Réponse :**

```json
{
  "success": true,
  "message": "Config uploaded and applied",
  "text_proposals": [
    {
      "source_id": "pg",
      "schema_name": "public",
      "table_name": "tickets",
      "proposal": {
        "status": "sampled",
        "error": null,
        "columns": [
          {"name": "notes", "prose": true, "ticked": true, "reason": "prose",
           "values": 100, "words": 12.0, "different": 0.97, "found": null}
        ],
        "key": ["id"],
        "suggested_key": null,
        "updates_followed": false,
        "suggested_timestamp": null
      }
    }
  ]
}
```

`text_proposals` est décrit sous [Propositions de texte d'une application](#text-proposals-of-an-apply).

En cas d'échec du rechargement : `{"success": false, "message": "<error>"}`.

#### Propositions de texte d'une application {: #text-proposals-of-an-apply }

`PUT /admin/config` et `POST /admin/import/hasura/apply` répondent `text_proposals` : une entrée pour chaque table que l'application a enregistrée pour la première fois, dans l'ordre où la configuration les déclare. Une table que l'organisation détenait déjà n'a pas d'entrée : appliquer à nouveau le même fichier répond donc une liste vide. Un essai à blanc n'enregistre rien et n'en répond aucune.

Chaque entrée nomme la table (`source_id`, `schema_name`, `table_name`) et contient la `proposal` que le formulaire d'enregistrement montre pour elle, lue sur un échantillon des colonnes de texte de la table :

| Champ | Signification |
|---|---|
| `status` | `sampled` ; `failed` (la table est enregistrée, l'échantillon n'a pas pu être lu, `error` dit pourquoi) ; `not_read` (rien n'échantillonne la source, ou la table est retirée) ; `source_declares` (une source applicative, dont le connecteur étiquette lui-même ses colonnes en langage naturel) |
| `columns` | Une par colonne de texte évaluée : `ticked` est ce que le formulaire cocherait comme `natural_language`, `reason` la raison, avec `values`, `words` (médiane des mots) et `different` (part de valeurs distinctes) |
| `key` | La clé primaire de la table. Vide : rien n'est coché, et `suggested_key` est la colonne que suggère l'échantillon |
| `updates_followed` | Si la source fournit elle-même ses changements ; quand c'est faux, `suggested_timestamp` est la colonne que l'échantillon suggère comme date de dernière modification de la ligne |

Une proposition n'étiquette rien. Ce sont les `tag_assignments` de la configuration qui disent ce qui est étiqueté.

Les échantillons d'une application sont lus ensemble, au plus 8 tables à la fois : la réponse attend donc les échantillons les plus lents et non chacun à son tour. Un échantillon en échec figure à côté des autres dans la réponse, et l'application est maintenue.

`provisa apply` affiche une ligne par proposition après les décomptes ; `--json` affiche la réponse telle quelle.

#### `GET /admin/config/live`

Télécharge le modèle tel qu'il est, écrit sous forme de fichier de configuration. Il contient les réglages du fichier de déploiement, chaque section du modèle étant lue dans le magasin du modèle : magasins, régions, sources, domaines, rôles, produits de données, termes du glossaire, tables et leurs colonnes, relations, métriques, tags et leurs affectations, filtres de lignes, commands, webhooks, déclencheurs planifiés et règles de nommage. Appliqué à un magasin du modèle vide, le fichier construit le même modèle. Ce que le déploiement amorce dans chaque magasin (les sources intégrées et leurs tables, les domaines système, `org_admin` et `platform_admin`) est laissé de côté.

**Paramètre de requête.** `sections` (facultatif) — une liste de sections du modèle séparées par des virgules, par ex. `sources,tables`. Seules ces sections sont écrites ; un nom inconnu répond 400 `settings.export_unknown_section`.

L'endpoint est ouvert dans chaque déploiement à un appelant qui détient le droit sur les réglages du déploiement ; la section Fichier de configuration de la page d'administration le propose sous **Exporter le modèle**.

Renvoie `application/x-yaml` avec `Content-Disposition: attachment; filename=provisa.live.yaml`.

#### `GET /admin/config/diff`

Renvoie les deux côtés du diff de configuration, `original` (la base au démarrage) et `current` (l'état en direct), normalisés de la même façon, si bien que la comparaison ne montre que les vrais changements et ignore les réordonnancements et les modifications de commentaires.

**Réponse :**

```json
{"original": "<yaml>", "current": "<yaml>"}
```

#### `POST /admin/config/patch`

Génère un correctif diff unifié de la référence vers la configuration postée.

Envoyez le YAML révisé comme corps de requête. La réponse est un fichier `text/x-patch` (`provisa.config.patch`) que `git apply` ou `patch` peut appliquer tel quel, pratique pour faire passer par un pipeline CI/CD les changements de configuration faits dans l'interface.

---

### Paramètres {: #settings }

#### `GET /admin/settings`

Renvoie les paramètres de plateforme actuels en JSON.

**Réponse :**

```json
{
  "redirect": {
    "enabled": true,
    "threshold": 10000,
    "default_format": "application/vnd.apache.parquet",
    "ttl": 3600
  },
  "sampling": {
    "default_sample_size": 1000
  },
  "cache": {
    "default_ttl": 300
  },
  "naming": {
    "domain_prefix": false,
    "convention": "apollo_graphql"
  },
  "relationships": {
    "auto_track_fk": true
  },
  "otel": {
    "endpoint": "http://otel-collector:4318",
    "service_name": "provisa",
    "sample_rate": 1.0,
    "support_endpoint": "",
    "support_redact_sql_literals": true,
    "support_redact_attributes": []
  }
}
```

#### `PUT /admin/settings`

Met à jour les paramètres de la plateforme à l'exécution. Chaque champ est facultatif, et seules les clés présentes dans le corps sont modifiées.

**Corps de la requête (exemple partiel) :**

```json
{
  "otel": {
    "support_endpoint": "https://telemetry.vendor.com/v1/traces",
    "support_redact_sql_literals": true,
    "support_redact_attributes": ["db.statement", "user.email"]
  },
  "cache": {"default_ttl": 600}
}
```

Champs modifiables par section :

- `redirect` : `enabled`, `threshold`, `default_format`, `ttl`
- `sampling` : `default_sample_size`
- `cache` : `default_ttl`
- `naming` : `domain_prefix`, `convention` — écrit dans le fichier de configuration et déclenche un rechargement de schéma
- `relationships` : `auto_track_fk` — gouverne uniquement le suivi des clés étrangères. Une relation reposant sur une table de jonction est déclarée à l'enregistrement de la table et n'est jamais inférée, donc ce paramètre ne l'atteint pas.
- `otel` : `endpoint`, `service_name`, `sample_rate`, `support_endpoint`, `support_redact_sql_literals`, `support_redact_attributes`

**Réponse :**

```json
{"success": true, "updated": ["otel.support_endpoint", "cache.default_ttl"]}
```

---

### Modèles IA {: #ai-models }

#### `GET /admin/ai-models`

Renvoie les affectations de modèles IA de l'organisation agissante, le registre des modèles vectoriels, et la limite de débit NL.

**Réponse :**

```json
{
  "ai_models": {
    "relationship_inference": {"vendor": "anthropic", "model": "claude-sonnet-4-5"},
    "sql_generation": "...",
    "...": "..."
  },
  "model_limits": {"anthropic": {"claude-sonnet-4-5": {...}}},
  "vector_models": [...],
  "ai_endpoints": [...],
  "nl": {"rate_limit": 20},
  "api_keys_set": {"anthropic": true, "openai": false, "jev": false},
  "deployment_keys": true,
  "restart_required_note": "AI model settings apply to this org and take effect on the next query."
}
```

`ai_models` a une entrée par rôle : `table_description`, `column_description`, `relationship_inference`, `sql_generation`, `table_selection`, `mcp_chat` et `glossary_term_finding`. Chaque entrée est un nom de modèle, ou un objet avec `vendor`, `model` et un `fallback` facultatif. L'identifiant de modèle de l'exemple est illustratif.

Les clés d'API ne sont jamais renvoyées. `api_keys_set` indique seulement si l'organisation a stocké une clé pour chaque fournisseur et pour Jev. Une clé que fournit l'environnement du déploiement n'est pas comptée. `deployment_keys` vaut `true` sur une installation d'une seule organisation, où un fournisseur sans clé définie se rabat sur la variable d'environnement du déploiement. Sur un serveur de plusieurs organisations, il vaut `false`. Voir [D'où vient une clé d'IA](secrets.md#where-an-ai-key-comes-from). Les changements s'appliquent dès la requête suivante, sans redémarrage.

#### `PUT /admin/ai-models`

Met à jour les affectations de modèles IA de l'organisation, le registre des modèles vectoriels, ou la limite de débit NL. Prend effet à la prochaine requête.

Chaque entrée de `vector_models` peut indiquer comment les embeddings sont demandés à son service :

| Champ | Signification | Valeur par défaut |
|---|---|---|
| `batch_texts` | Le nombre maximal de textes par requête | `null`, la limite propre au fournisseur |
| `batch_tokens` | Le nombre maximal de tokens par requête | `null`, la limite propre au fournisseur |
| `concurrent_requests` | Le nombre de requêtes exécutées à la fois | `4` |
| `price_per_million_tokens` | Ce que facture le service, en USD par million de jetons en entrée. Le formulaire d'enregistrement s'en sert pour chiffrer la première exécution d'embeddings d'une table | `null`, aucun prix et aucun coût affiché |

Une valeur de lot ou de requête qui n'est pas un nombre entier supérieur à zéro est refusée avec un `400`, tout comme un prix inférieur à zéro ou qui n'est pas un nombre.

#### `GET /admin/ai-models/vendors/{vendor}/models`

Renvoie les noms de modèles actuellement servis par un fournisseur, pour le sélecteur de modèle.

La liste est lue en direct depuis l'API de liste de modèles du fournisseur, avec la même clé que celle qu'utilisent les appels de l'organisation vers ce fournisseur ([D'où vient une clé d'IA](secrets.md#where-an-ai-key-comes-from)). Un modèle sorti après cette version est sélectionnable le jour même où le fournisseur commence à le servir.

`{vendor}` peut aussi être l'identifiant de l'un de vos points de terminaison d'IA activés. Ses modèles sont alors lus à l'adresse propre du point de terminaison, avec sa clé.

| Statut | Code | Quand |
|---|---|---|
| `400` | `ai_models.vendor_has_no_model_api` | Le fournisseur ne publie aucune API de liste de modèles et aucun point de terminaison activé n'a cet identifiant. Saisissez le nom du modèle directement |
| `409` | `ai.key_required` | Il n'y a aucune clé à utiliser pour le fournisseur |
| `409` | `ai.endpoint_key_unset` | La clé du point de terminaison ne se résout en rien |
| `409` | `ai.endpoint_key_from_server`, `ai.endpoint_address_from_server` | Sur un serveur de plusieurs organisations, la clé ou l'adresse du point de terminaison vient de l'environnement du serveur |
| `502` | `ai_models.vendor_list_failed` | Le fournisseur a rejeté la liste avec une erreur HTTP |
| `502` | `ai_models.vendor_unreachable` | Le fournisseur est resté injoignable |

---

### Moteur de fédération {: #federation-engine }

#### `GET /admin/federation-engine`

Renvoie la sélection actuelle du moteur de fédération, sa configuration de connexion, et le registre complet des moteurs sélectionnables.

**Réponse :**

```json
{
  "current": "trino",
  "persisted": "trino",
  "registry": [
    {"key": "trino", "label": "Trino (embedded)", "fields": [...]},
    {"key": "duckdb", "label": "DuckDB", "fields": []}
  ],
  "note": "Changing the federation engine takes effect after the service is restarted."
}
```

La clé `current` est le moteur en cours d'exécution en ce moment ; `persisted` est ce qui est écrit dans le fichier de configuration et sera chargé au prochain redémarrage. Elles divergent lorsque la configuration a été changée mais que le service n'a pas encore redémarré.

#### `PUT /admin/federation-engine`

Persiste une sélection de moteur de fédération.

**Corps de la requête :**

```json
{"engine": "trino", "federation_engine_url": "http://trino-coordinator:8080"}
```

La sélection est écrite dans la configuration de la plateforme et prend effet au prochain redémarrage du service, car le moteur est choisi une fois au démarrage.

---

### Politique de domaine {: #domain-policy }

#### `POST /admin/domain-policy`

Change la politique de domaine de l'organisation agissante (`use_domains` / `default_domain`).

Le basculement ne retire rien. Il est refusé avec `409` et le code `settings.domain_policy_catalog_exists` tant que l'organisation agissante a un catalogue : une table enregistrée, une source ou un domaine que le déploiement n'a pas amorcé. Les `params` du refus comptent chaque type (`tables`, `sources`, `domains`). Supprimez d'abord ces objets, chacun par sa propre action, puis basculez. Lorsqu'un fichier de configuration déclare une partie de ce catalogue, le code est `settings.domain_policy_catalog_in_config` : le chargement suivant le restaurerait, la politique se définit donc dans le fichier de configuration.

**Corps de la requête :**

```json
{
  "use_domains": true,
  "default_domain": "default"
}
```

`use_domains: null` efface le remplacement de l'organisation et revient au paramètre au niveau du déploiement. `use_domains: false` requiert `default_domain` (le domaine unique dans lequel toutes les tables atterrissent). La reconstruction du catalogue est synchrone ; la réponse revient une fois les schémas prêts.

---

### Observabilité {: #observability }

#### `GET /admin/traces/recent`

Renvoie jusqu'à N portées récentes complétées depuis le tampon de portées en mémoire.

**Paramètres de requête.** `limit` (par défaut 50, max 200)

**Réponse :** `{"traces": [...]}`

#### `GET /admin/dashboard/usage`

Les chiffres de requêtes derrière le [tableau de bord d'administration](admin.md#admin-dashboard), pour votre organisation. `period` vaut `24h`, `7d` ou `30d`. Demande le droit `observability`, et répond `409` quand le journal des requêtes est désactivé.

#### `POST /admin/query-engine/reload-catalog`

Recharge à chaud un catalogue nommé dans le coordinateur du moteur de fédération via son API REST. Reconnecte la connexion interne de Provisa et réexécute le DDL OTel.

**Paramètres de requête :** `catalog` (par défaut `"otel"`)

**Réponse :**

```json
{"success": true, "errors": []}
```

#### `POST /admin/query-engine/restart`

Redémarre le conteneur du moteur de fédération (développement mono-nœud uniquement).

**Paramètres de requête.** `container` (par défaut la variable d'environnement `QUERY_ENGINE_CONTAINER`, puis `"trino"`)

---

### Découverte {: #discovery }

#### `POST /admin/discover/relationships`

Exécute la découverte de relations pendant que vous attendez. L'exécution est stockée comme une exécution lancée depuis la boîte de dialogue de découverte, et ses propositions sont conservées comme candidates.

**Corps de la requête :**

```json
{
  "scope": "domain",
  "domain_id": "sales",
  "kinds": ["foreign_keys", "semantics"]
}
```

`scope` est l'un de `"table"`, `"domain"` ou `"cross-domain"`. Une portée `"table"` compare les tables du domaine de cette table et exige `table_id` (entier). Une portée `"domain"` exige `domain_id`. Une portée `"cross-domain"` compare les tables de chaque domaine. Pour comparer des domaines ou des tables choisis, lancez une exécution avec `POST /admin/discover/runs`.

L'appelant a besoin de la capacité `create_relationship`.

| Statut | Code | Quand |
|---|---|---|
| `400` | `discovery.table_id_required` | `scope` vaut `"table"` et `table_id` manque |
| `400` | `discovery.domain_id_required` | `scope` vaut `"domain"` et `domain_id` manque |
| `404` | `discovery.table_not_found` | `table_id` ne désigne aucune table enregistrée |
| `422` | — | Le corps contient un champ non nommé ici, ou `kinds` est vide |

`kinds` nomme au moins l'un de `"foreign_keys"` et `"semantics"`. Le type `semantics` interroge le modèle que votre organisation affecte à l'inférence de relations. Quand le fournisseur de ce modèle n'a aucune clé à utiliser, la requête est refusée avec `409` et le code `discovery.semantics_unavailable`.

**Réponse.** L'exécution, le nombre de candidats trouvés, leurs identifiants, et un rapport pour chaque type exécuté :

```json
{"run": {...}, "candidates_found": 12, "stored_ids": [1, 2, 3], "foreign_keys": {...}, "semantics": {...}}
```

Une exécution qui échoue répond `502` avec le code `discovery.run_failed`.

#### Correspondances MDM {: #mdm-mappings }

Une exécution terminée peut aussi proposer des vues qui traduisent le crosswalk d'un MDM externe vers celui de Provisa. [Résolution d'entités](entity-resolution.md) explique la revue. Chaque route demande `create_relationship`.

| Méthode | Chemin | Ce qu'elle fait |
| --- | --- | --- |
| `GET` | `/admin/discover/runs/{run_id}/mdm-mappings` | Les tables qui ressemblent à un crosswalk, chacune avec la vue proposée, ce que donne la vue et les indices. Répond `409` tant que l'exécution est en cours |
| `POST` | `/admin/discover/mdm-mappings/sql` | La vue pour les lectures que vous avez choisies, quand une colonne se lit de plusieurs façons |
| `POST` | `/admin/discover/mdm-mappings/preview` | Ce que donne votre SQL modifié. Corps : `entity`, `sql` |
| `POST` | `/admin/discover/mdm-mappings` | Créer la vue. Corps : `name`, `domain_id`, `sql`. Demande aussi `create_view` |

#### `GET /admin/discover/candidates`

Liste les candidats de relation en attente.

#### `POST /admin/discover/candidates/{candidate_id}/accept`

Accepte un candidat et l'enregistre comme relation.

**Corps de la requête (optionnel) :** `{"name": "custom-relationship-name"}`

#### `POST /admin/discover/candidates/{candidate_id}/reject`

Rejette un candidat.

**Corps de la requête.** `{"reason": "Not a real join"}`

#### `GET /admin/discover/candidates/rejected/count`

Renvoie le nombre de candidats rejetés.

#### `DELETE /admin/discover/candidates/rejected`

Supprime tous les candidats rejetés.

---

### Exploration de source {: #source-crawl }

#### `POST /admin/sources/crawl`

Explore une source de données pour introspecter son schéma et enregistrer des tables.

---

### Recherche de tables de source {: #source-table-search }

#### `GET /admin/sources/{source_id}/tables/search`

Recherche des tables disponibles (pas encore enregistrées) dans une source par nom.

---

### Profilage de tables {: #table-profiling }

#### `POST /admin/tables/{table_id}/profile`

Lance un profil de colonnes sur une table enregistrée : cardinalité, min/max et taux de nulls.

---

### Descriptions de source {: #source-descriptions }

#### `POST /admin/source-meta/db-description`

Génère des descriptions assistées par LLM pour les tables et colonnes d'une source.

---

### Stockage objet {: #object-storage }

#### `GET /admin/org-storage`

Rapporte l'empreinte de stockage de l'organisation agissante par rapport à son allocation de plateforme, et si l'organisation a enregistré son propre magasin.

Lorsque l'organisation a enregistré son propre DSN, ses matérialisations y vont et ne sont plus comptées dans l'allocation. Le DSN lui-même n'est jamais renvoyé.

#### `GET /admin/platform/orgs/{org_id}/storage`

Le même rapport pour une organisation nommée. Exige un administrateur de la plateforme.

#### `PUT /admin/platform/orgs/{org_id}/storage`

Enregistre (ou efface) le magasin de matérialisation propre à une organisation nommée. Exige un administrateur de la plateforme ; une organisation qui n'existe pas donne un 404.

**Corps de la requête :**

```json
{"storage_url": "s3://my-bucket/provisa?region=us-east-1&access_key=..."}
```

Le DSN est vérifié auprès du moteur de fédération avant d'être accepté ; un DSN inutilisable échoue donc à l'enregistrement et non des heures plus tard lors d'un rafraîchissement. La valeur est chiffrée au repos et jamais renvoyée par GET.

Envoyez `storage_url: null` pour effacer le magasin propre de l'organisation et renvoyer ses matérialisations au magasin de plateforme (et à l'allocation). L'exécution de l'organisation est reconstruite dans le même appel, de sorte que le nouveau magasin est effectif immédiatement.

---

### Chiffrement d'organisation {: #org-encryption }

#### `GET /admin/org-encryption`

Renvoie l'état de clé actuel de l'organisation : empreinte, id, et provenance. Ne renvoie jamais le matériel de clé.

Lorsque l'organisation n'a défini aucune clé, renvoie `{"configured": false}`. Chaque organisation démarre dans cet état et hérite de la clé du déploiement.

#### `PUT /admin/org-encryption`

Définit ou fait pivoter la clé de chiffrement au repos de l'organisation.

**Corps de la requête :**

```json
{"key_b64": "<32 raw bytes, base64-encoded>"}
```

Omettez `key_b64` pour que Provisa génère une clé. C'est le choix le plus sûr, car la clé n'apparaît jamais dans un presse-papiers ni dans un journal de requêtes. Fournir `key_b64` apporte votre propre clé.

La rotation ajoute une nouvelle entrée active à l'anneau de clés et conserve l'ancienne, de sorte que les données écrites sous la clé précédente restent lisibles. La rotation n'est pas un rechiffrement. Il n'existe aucun point de terminaison de suppression, car retirer la dernière clé rendrait chaque charge utile enveloppée illisible.

L'anneau en direct est reconstitué dans le même appel, de sorte que la prochaine écriture chiffrée utilise immédiatement la nouvelle clé.

---

### Import Hasura / DDN {: #hasura-ddn-import }

#### `POST /admin/import/hasura/preview`

Convertit une archive de projet Hasura v2 ou DDN en configuration Provisa proposée sans rien écrire.

**Corps de la requête :**

```json
{
  "filename": "my-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` est `"auto"` (détecté depuis la structure de l'archive), `"hasura_v2"`, ou `"ddn"`.

**Réponse :**

```json
{
  "config_yaml": "...",
  "warnings": ["..."],
  "summary": {
    "sources": 1, "domains": 2, "tables": 40,
    "columns": 180, "roles": 3, "relationships": 15, "rls_rules": 6
  }
}
```

Rien n'est persisté. L'aperçu n'est pas mis en cache côté serveur ; `apply` prend le YAML que vous fournissez, de sorte que ce qui s'applique est exactement ce qui a été revu (et optionnellement édité).

#### `POST /admin/import/hasura/apply`

Charge une configuration précédemment prévisualisée dans l'organisation agissante.

**Corps de la requête :**

```json
{"config_yaml": "<yaml string>"}
```

Un import est un amorçage explicite et unique du magasin du modèle de l'organisation agissante, la même application que `PUT /admin/config` : il ajoute et met à jour via le magasin du modèle ce que déclare la configuration importée, avec ses gardes et ses versions, et ne retire rien de ce qu'elle ne mentionne pas. Il n'y a pas de champ `replace`. Les catalogues moteur des sources qu'elle déclare, les pools de l'organisation et ses schémas sont reconstruits avant le retour de la réponse.

**Réponse.** `{"summary": {...}, "text_proposals": [...]}`. `summary` contient les décomptes de ce que déclare la configuration importée. `text_proposals` est décrit sous [Propositions de texte d'une application](#text-proposals-of-an-apply) ; la page d'import les liste après une application.

---

### Échange Apache Ossie {: #apache-ossie-interchange }

#### `GET /admin/ossie`

Exporte le modèle gouverné de l'organisation en tant que document YAML Apache Ossie (incubating).

Le document est construit à partir de l'état en direct à chaque requête et jamais mis en cache ; il ne peut donc pas être périmé. Les tables deviennent des objets `dataset`, les colonnes des objets `field`, et les relations correspondent à des objets `relationship` d'Ossie.

Renvoie `text/yaml` avec `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

#### `GET /admin/dbt/sources`

Télécharge le catalogue gouverné sous forme de `sources.yml` dbt, tel qu'il est servi à un rôle.

**Paramètre de requête.** `role` — un rôle que détient l'appelant, ou n'importe quel rôle pour le détenteur de `access_config`.

Renvoie `text/yaml` avec `Content-Disposition: attachment; filename=provisa.sources.yml`. Un rôle inconnu est un `404` avec le code `dbt_sources.unknown_role`. Voir [intégrations](integrations.md#dbt-sources-file) pour le contenu du fichier.

#### `POST /admin/ossie/import`

Analyse un document Ossie YAML ou JSON et renvoie des propositions d'enregistrement de table et de relation.

**Corps de la requête.** YAML ou JSON Ossie brut. Le format est détecté automatiquement.

**Réponse :**

```json
{
  "proposals": {
    "tables": [...],
    "relationships": [...]
  }
}
```

Rien n'est enregistré. Utilisez l'écran de revue de l'interface admin pour accepter ou retrancher des propositions avant toute mutation.

---

### Actions (fonctions et webhooks) {: #actions-functions-and-webhooks }

Tous les points de terminaison sont sous le préfixe `/admin/actions`.

Chaque invocation, qu'elle vienne de GraphQL, SQL, Cypher, Bolt, Arrow Flight, MCP `run_sql` ou Provisa gRPC, passe par un même exécuteur gouverné. Il applique l'affectation des commands (`visible_to`), le droit `write` pour une mutation et la gouvernance, toujours de la même façon. Voir [docs/integrations.md](integrations.md#invoking-commands-across-protocols) pour la syntaxe d'appel de chaque protocole.

#### `GET /admin/actions`

Renvoie toutes les fonctions DB et webhooks suivis.

**Réponse :**

```json
{
  "functions": [
    {
      "name": "random_grpc_set",
      "implKind": "grpc",
      "binding": {"target": "localhost:50071", "method": "/provisa.demo.RandomData/GetRandomSet"},
      "returns": "",
      "returnSchema": {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}, "region": {"type": "string"}}}
      },
      "arguments": [],
      "visibleTo": ["admin"],
      "domainId": "pet-store",
      "description": "Demo gRPC command returning random rows",
      "kind": "query"
    }
  ],
  "webhooks": [
    {
      "name": "add-pet",
      "url": "https://petstore.example.com/pets",
      "method": "POST",
      "kind": "mutation",
      "approved": true
    }
  ]
}
```

Chaque objet webhook porte un booléen `approved`. Un webhook est approuvé une fois qu'un steward exécute sa demande de création ; les webhooks déclarés en configuration sont auto-approuvés. Un webhook non approuvé est enregistré mais n'est exposé sur aucune surface.

#### `POST /admin/actions/functions`

Enregistre une fonction suivie (commande).

**Champs clés :**

| Champ | Requis | Description |
| --- | --- | --- |
| `name` | Oui | Nom de commande unique |
| `kind` | Oui | `"query"` → champ GraphQL Query ; `"mutation"` → champ Mutation |
| `implKind` | Non | Comment la commande s'exécute — voir le tableau ci-dessous (par défaut `source_procedure`) |
| `binding` | Non | Détails de connexion spécifiques à `implKind` (objet JSON) |
| `returnSchema` | Non | JSON Schema `{type:"array", items:{type:"object", properties:{...}}}` ; rend la commande à ensemble de résultats sur chaque surface |
| `arguments` | Non | Définitions d'arguments `[{name, type}]` ; l'ordre positionnel compte pour les appelants SQL et Bolt |
| `visibleTo` | Non | ID de rôle auxquels la commande est affectée (vide : tous les rôles). Une `mutation` exige en plus le droit `write` |
| `domainId` | Non | Domaine pour le placement GraphQL et le contrôle d'accès |

**Valeurs `implKind` :**

| `implKind` | Ce qui s'exécute | Champs `binding` |
| --- | --- | --- |
| `source_procedure` | Procédure stockée sur une source enregistrée (par défaut) | `sourceId`, `schemaName`, `functionName` |
| `script` | Script côté serveur (code hôte) | `script` |
| `http` | Appel HTTP sortant | `url`, `method` |
| `grpc` | Appel gRPC sortant vers un serveur externe | `target`, `method` |
| `python` | Callable Python hébergé par Provisa (code hôte) | `callable` (p. ex. `"demo.py_functions:random_dataset"`) |

`script` et `python` sont du code hôte. Tant que le paramètre de déploiement `commands.allow_host_code` est désactivé, ce qu'il est par défaut, enregistrer, mettre à jour ou appeler l'un d'eux est refusé avec HTTP 403 et le code `functions.host_code_refused` (voir [Code hôte](commands.md#host-code)).

La commande de démonstration `random_grpc_set` (`implKind: grpc`) illustre en pratique une commande à ensemble de résultats avec `returnSchema` ; elle figure dans `config/provisa-install.yaml`.

#### `PUT /admin/actions/functions/{name}`

Met à jour une fonction suivie par nom.

#### `DELETE /admin/actions/functions/{name}`

Supprime une fonction suivie par nom.

#### `POST /admin/actions/webhooks`

Enregistre un webhook suivi. Enregistrer ou modifier un webhook met en file une demande d'approbation pour l'intendant, et le webhook ne devient actif sur toutes les surfaces qu'une fois approuvé par un intendant. Les webhooks déclarés dans la configuration sont approuvés automatiquement. **Champs du corps de requête :** `name`, `url`, `method`, `timeoutMs`, `returns`, `inlineReturnType`, `arguments`, `visibleTo`, `domainId`, `description`, `kind`.

#### `PUT /admin/actions/webhooks/{name}`

Met à jour un webhook suivi par nom. Toute modification réinitialise l'approbation en attente jusqu'à réapprobation.

#### `DELETE /admin/actions/webhooks/{name}`

Supprime un webhook suivi par nom.

#### `POST /admin/actions/test`

Teste une action (fonction ou webhook) par nom.

---

### Agents

Les [agents](define-an-agent.md) ont deux ensembles de routes. Le premier est pour quiconque a droit à l'agent :

| Méthode | Chemin | Ce qu'elle fait |
|---|---|---|
| `GET` | `/admin/agents` | Les agents que vous pouvez utiliser |
| `GET` | `/admin/agents/{name}` | L'un d'eux |
| `GET` | `/admin/agents/{name}/contract` | Ce que prend un appel et les résultats qu'il renvoie |
| `GET` | `/admin/agents/{name}/page` | La mise en page de la page, et chaque réglage avec votre valeur |
| `PUT` | `/admin/agents/{name}/settings` | Enregistrer vos propres réglages. Un réglage omis revient à sa valeur par défaut |
| `POST` | `/admin/agents/{name}/widgets/{at}/rows` | Les lignes du bloc à cet emplacement de la page, pour les valeurs de page que vous envoyez |

Le second demande `agent_rw` dans le domaine de l'agent :

| Méthode | Chemin | Ce qu'elle fait |
|---|---|---|
| `GET` | `/admin/agent-definitions` | Les définitions complètes dans vos domaines |
| `GET` | `/admin/agent-definitions/{name}` | Une définition |
| `PUT` | `/admin/agent-definitions/{name}` | Créer ou remplacer un agent |
| `DELETE` | `/admin/agent-definitions/{name}` | Le supprimer. Refusé tant qu'un autre agent l'utilise |
| `POST` | `/admin/agent-definitions/{name}/page` | La page que tracerait une définition, sans l'enregistrer |
| `POST` | `/admin/agent-definitions/{name}/pin` | Ajouter à la page une réponse de la conversation |
| `POST` | `/admin/agent-definitions/{name}/plan` | Les étapes d'une conversation sous forme de plan fixe, à lire et à enregistrer |
| `GET` | `/admin/agent-widgets` | Les blocs qu'une page peut contenir, avec leurs paramètres |
| `GET` | `/admin/agent-models` | Les fournisseurs qu'une étape peut nommer. Ajoutez `/{provider}` pour ses modèles |

Pour parler à un agent sur HTTP, voir [le format des requêtes et des événements](embedded-agents.md#the-request-and-event-format).

### Rôles {: #roles }

Tous les points de terminaison sont sous le préfixe `/admin/roles`.

| Méthode | Chemin | Description |
| --- | --- | --- |
| `GET` | `/admin/roles/` | Liste tous les rôles |
| `POST` | `/admin/roles/` | Crée un rôle |
| `PUT` | `/admin/roles/{role_id}` | Met à jour un rôle |
| `DELETE` | `/admin/roles/{role_id}` | Supprime un rôle |

---

### Utilisateurs {: #users }

Tous les points de terminaison sont sous le préfixe `/admin/users`.

| Méthode | Chemin | Description |
| --- | --- | --- |
| `POST` | `/admin/users/` | Crée un utilisateur local |
| `GET` | `/admin/users/` | Liste les utilisateurs locaux |
| `GET` | `/admin/users/{user_id}` | Obtient un utilisateur |
| `PUT` | `/admin/users/{user_id}` | Met à jour un utilisateur |
| `PATCH` | `/admin/users/{user_id}/password` | Change le mot de passe |
| `DELETE` | `/admin/users/{user_id}` | Supprime un utilisateur |
| `GET` | `/admin/users/{user_id}/assignments` | Liste les affectations de rôle |
| `POST` | `/admin/users/{user_id}/assignments` | Ajoute une affectation de rôle |
| `DELETE` | `/admin/users/{user_id}/assignments/{assignment_id}` | Supprime une affectation de rôle |

Chacun peut changer son propre mot de passe. Sinon, créer, modifier ou supprimer un compte demande `user_management` dans `prod`, quel que soit l'environnement qui sert la requête. Les affectations de rôles appartiennent à un seul environnement : elles demandent donc ce droit dans celui-ci.

Sur un déploiement à plusieurs organisations, un administrateur ne voit que les comptes des membres de sa propre organisation. Tout autre compte répond `404`. Un compte qui appartient aussi à une autre organisation, ou qui détient un droit de plateforme que l'administrateur n'a pas, ne peut être modifié que par cette personne ou par un administrateur de plateforme. Toute tentative répond `403` avec le code `users.account_beyond_org`. L'administrateur peut tout de même retirer cette personne de son organisation.

---

### Organisations {: #organizations }

Tous les points de terminaison sont sous `/admin/orgs`.

| Méthode | Chemin | Description |
| --- | --- | --- |
| `GET` | `/admin/orgs/` | Liste les organisations |
| `POST` | `/admin/orgs/` | Crée une organisation |
| `PUT` | `/admin/orgs/{org_id}` | Met à jour une organisation |
| `DELETE` | `/admin/orgs/{org_id}` | Supprime une organisation |
| `GET` | `/admin/orgs/{org_id}/members` | Liste les membres |
| `POST` | `/admin/orgs/{org_id}/members` | Ajoute un membre |
| `DELETE` | `/admin/orgs/{org_id}/members/{user_id}` | Supprime un membre |

L'appartenance et les invitations demandent `user_management` dans le `prod` de l'organisation. Quand un déploiement a plusieurs organisations, l'administrateur d'une organisation ne peut nommer que des personnes déjà membres, et toute autre personne répond `403` avec le code `orgs.member_by_invitation`. Les nouvelles personnes rejoignent par [invitation](#invites). Un administrateur de plateforme peut ajouter n'importe qui.

---

### Invitations {: #invites }

Tous les points de terminaison sont sous `/admin/invites`.

| Méthode | Chemin | Description |
| --- | --- | --- |
| `POST` | `/admin/invites/` | Crée une invitation |
| `GET` | `/admin/invites/` | Liste les invitations en attente |
| `DELETE` | `/admin/invites/{token}` | Révoque une invitation |

---

### GraphQL admin {: #admin-graphql }

#### `POST /admin/graphql`

Point de terminaison GraphQL Strawberry pour toutes les opérations admin : CRUD de source et de table, gestion des relations, configuration de domaine, règles RLS, contrôle du cache, conventions de nommage, gestion des tâches planifiées, et compilation de requêtes.

Pour la référence complète du schéma (chaque champ Query, champ Mutation, et type d'entrée/sortie) voir la [Référence de l'API GraphQL admin](admin-graphql.md).

**Mutations clés :**

```graphql
# Cache
mutation { update_source_cache(source_id: "sales-pg", enabled: true, ttl: 600) { success } }
mutation { update_table_cache(table_id: 1, ttl: 60) { success } }

# Naming conventions
mutation { update_source_naming(source_id: "legacy-db", convention: "camelCase") { success } }
mutation { update_table_naming(table_id: 1, convention: "PascalCase") { success } }

# Scheduled tasks
mutation { toggle_scheduled_task(name: "daily-report", enabled: false) { success } }

# Compile a query (returns enforcement metadata and routed SQL)
mutation {
  compile_query(input: {role: "admin", query: "{ orders { id } }"}) {
    sql semantic_sql trino_sql direct_sql route route_reason sources root_field
    enforcement { rls_filters_applied columns_excluded masking_applied }
  }
}
```

---

### Configuration initiale {: #setup }

#### `GET /setup/status`

Renvoie l'état de configuration au premier lancement. Toujours non authentifié.

#### `POST /setup/`

Termine la configuration au premier lancement.

---

## Vérification de santé {: #health-check }

#### `GET /health` ou `HEAD /health` {: #get-health-or-head-health }

Renvoie `{"status": "ok"}`. Toujours non authentifié.

---

## Réponses d'erreur {: #error-responses }

| Statut | Signification |
| --- | --- |
| 400 | Requête invalide, erreur de validation, ou erreur d'analyse SQL |
| 401 | Jeton d'authentification manquant ou invalide |
| 403 | Capacités insuffisantes ; violation de gouvernance |
| 404 | Rôle, ressource, ou fichier de configuration introuvable |
| 422 | En-tête requis manquant (p. ex. `X-Provisa-Role`) |
| 503 | Base de données ou source non connectée ; dépendance indisponible |
| 504 | Délai de requête dépassé |

Les violations de gouvernance sur `POST /data/sql` renvoient un statut HTTP 403 avec un corps structuré :

```json
{
  "detail": {
    "violations": [
      {"code": "V000", "message": "Table 'orders' is not accessible for role 'analyst'"}
    ]
  }
}
```

Toutes les autres erreurs utilisent : `{"detail": "<message>"}`.

---

## Point de terminaison Arrow Flight {: #arrow-flight-endpoint }

Port `8815`. Transport columnaire Arrow natif sur gRPC.

Les requêtes et la découverte de catalogue sont toutes deux disponibles sur la même connexion. Le pipeline de gouvernance complet (sécurité au niveau des lignes, masquage, échantillonnage) est appliqué à chaque requête.

La découverte du catalogue (`list_flights`, `get_flight_info`, `get_schema` et un ticket sans `query`) liste ce qui est accordé au rôle de l'appelant. Avec l'authentification activée, les trois appels sans ticket prennent l'identifiant dans l'en-tête d'appel `authorization: Bearer` et le rôle dans `x-provisa-role`, et sont refusés sans identifiant ; voir [Intégrations](integrations.md#arrow-flight-clients). Un ticket porte lui-même l'identifiant, dans un champ `token`.

**Format du ticket** (JSON) :

```json
{"query": "{ customers { name email } }", "role": "analyst", "variables": {}}
```

`variables` contient les variables d'une requête GraphQL, ou les paramètres d'une requête Cypher, nommés sans le `$`. Pour Cypher, voir [Exporter de grands résultats Cypher avec Arrow Flight](cypher-over-flight.md#a-raw-flight-ticket).

**Utilisation (Python) :**

```python
import pyarrow.flight as flight

client = flight.FlightClient("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "{ orders { id amount } }", "role": "admin"}')
# Stream batch-by-batch
for batch in client.do_get(ticket):
    process(batch.data)
# Or read all at once
table = client.do_get(ticket).read_all()
```

La plupart des réponses sont diffusées en flux : Provisa envoie chaque lot d'enregistrements au fur et à mesure qu'il le lit. Certaines sont lues en entier avant l'envoi du premier lot, parmi lesquelles une réponse du cache de réponses, le résultat d'une commande, un `SELECT` SPARQL, une requête GraphQL servie directement par une seule source et une lecture depuis une source dont le pilote ne sait pas diffuser en flux.

Quand Trino est le moteur, les résultats de ses requêtes parviennent à Provisa par le proxy Zaychik Flight SQL (`ZAYCHIK_HOST` et `ZAYCHIK_PORT`, 8480 par défaut). Il n'y a pas d'autre voie. Si le proxy est injoignable, Provisa réessaie pendant `PROVISA_RETRY_BUDGET_SECS` au maximum (30 secondes par défaut), puis la requête échoue avec l'erreur de connexion.

**Avertissements.** Ce qu'une réponse dit d'elle-même voyage dans le flux comme `app_metadata` d'un lot sans ligne : `{"provisa_warnings": [{"code", "params", "message"}]}`. Les avertissements connus avant la lecture des lignes arrivent dans un lot sans ligne qui les précède. Un avertissement connu seulement après la lecture des lignes arrive dans un second lot sans ligne, le dernier du flux : `statement.rows_cut` indique que la réponse a été coupée à une limite de lignes et que d'autres lignes correspondent. Lisez `app_metadata` sur chaque lot, le dernier compris.

---

## Point de terminaison gRPC Protobuf {: #protobuf-grpc-endpoint }

Port `50051` (remplacer avec la variable d'environnement `GRPC_PORT` ou la configuration `server.grpc_port`).

Passez le rôle dans la clé de métadonnées gRPC `x-provisa-role`. Si absente, le serveur abandonne avec `UNAUTHENTICATED`.

Téléchargez le proto spécifique au rôle depuis `GET /data/proto/{role_id}`. Seules les tables et colonnes visibles pour ce rôle apparaissent.

```proto
service ProvisaService {
  rpc QueryOrders (QueryOrdersRequest) returns (stream Orders);
  rpc InsertOrders (InsertOrdersRequest) returns (InsertOrdersResponse);
}
```

Chaque table à la racine du schéma du rôle produit une RPC en streaming `Query{TypeName}`. Ce sont les tables que liste le type `Query` GraphQL du rôle. Une table que le rôle n'atteint que par une relation n'a pas de RPC propre, de même qu'elle n'a pas de champ racine dans GraphQL. Les RPC `Insert{TypeName}` existent par symétrie de schéma mais échouent avec `UNIMPLEMENTED`.

**Paramètres.** Une table à paramètres (une table enregistrée sur une API, ou une table de requête) a un message `{TypeName}Params`, un champ optionnel par paramètre, nommé sans son préfixe `_nf_`, et `Query{TypeName}Request` le porte en `params`. Chaque valeur qui y est fixée atteint la source comme le paramètre, liée dans l'instruction ; un nom qui n'est pas un paramètre de la table est refusé avec `INVALID_ARGUMENT`, et une lecture sans un paramètre obligatoire est refusée en le nommant. Le proxy HTTP gRPC prend les mêmes valeurs dans l'objet `params` du corps (HTTP 400, code `data.invalid_parameter`, pour un nom inconnu ou une valeur du mauvais type JSON).

**Conditions, tri et arguments de champ.** `Query{TypeName}Request` prend `filter` pour l'égalité sur des colonnes et `where` pour une condition entière : un `google.protobuf.Struct` de la même forme que l'argument `where` de GraphQL, avec les noms de champ du message. `order_by` est une liste de `{field, direction}` ; `field` peut être un chemin à points à travers une relation vers un seul élément. `field_args` est un `Struct` contenant les arguments des champs lus, par chemin à points, avec `""` pour la table elle-même. Les requêtes d'agrégation et de regroupement prennent aussi `where` et `field_args`, et le proxy HTTP gRPC les prend tous dans son corps JSON.

Une méthode qui ne fait pas partie du service du rôle de l'appelant répond `UNIMPLEMENTED`.

`grpc_reflection.v1alpha` est activé pour la découverte de services sans proto précompilé. La réflexion décrit à chaque appelant le service du rôle sous lequel il agit : le même `.proto` que ce rôle télécharge depuis `GET /data/proto/{role_id}`. Elle liste par leur nom le service Provisa et le service de réflexion, et décrit le fichier du service Provisa.

Un appel de réflexion est identifié comme tout autre appel gRPC. Avec l'authentification activée, le rôle provient des identifiants de l'appelant. Avec l'authentification désactivée, indiquez le rôle dans `x-provisa-role` ; sur un déploiement qui sert plus d'une organisation, indiquez aussi l'organisation dans `x-provisa-org`. Un appel sans ces métadonnées est refusé avec `UNAUTHENTICATED`. Avec l'authentification désactivée, la réflexion reste désactivée tant que `server.grpc_allow_unsecured_reflection` n'est pas défini.

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
grpcurl -plaintext -H 'x-provisa-role: analyst' \
  -d '{}' localhost:50051 provisa.v1.ProvisaService/QueryOrders
```

Le serveur gRPC démarre lorsque le modèle chargé au démarrage définit un service gRPC. Chaque appel est ensuite servi à partir du modèle que détient son worker. Une table enregistrée ou modifiée pendant que le serveur tourne est servie et décrite [dans l'intervalle de propagation](environments.md#changing-the-model-of-a-running-server).

#### RPC d'agrégation et de regroupement {: #aggregate-and-group-by-rpcs }

Lorsqu'une table a `enable_aggregates` défini, le proto généré inclut deux RPC supplémentaires aux côtés de `Query{TypeName}` :

- **`Query{TypeName}Aggregate`** — renvoie des scalaires d'agrégation pour la table (`count` ; `sum`, `avg`, `stddev`, `variance` par colonne numérique ; `min`, `max` par colonne comparable)
- **`Query{TypeName}GroupBy`** — renvoie une ligne par clé de groupe avec des sous-champs d'agrégation et, optionnellement, des scalaires de table de base et des lignes de dimension jointe dans un champ `nodes`

Les deux passent par le même pipeline d'agrégats du compilateur que les champs racine GraphQL `{field}_aggregate` et `{field}_group_by` ; il n'y a donc pas d'implémentation d'agrégats séparée.

**Champ `funcs`.** Le message de requête accepte un champ de chaîne répétée `funcs`. Les valeurs valides sont `count`, `sum`, `avg`, `stddev`, `variance`, `min`, et `max`. Lorsque `funcs` est omis, chaque fonction que le schéma expose pour cette table est demandée. Lorsqu'il est défini, seules les fonctions nommées apparaissent. Si aucune des fonctions nommées ne s'applique aux types de colonnes de la table, la requête se replie sur `count`.

**Champs `include_nodes` et `include`.** Les requêtes `Query{TypeName}GroupBy` peuvent définir `include_nodes: true` pour inclure les colonnes scalaires de la table de base dans le champ `nodes` de chaque ligne. Le champ de chaîne répétée `include` nomme les champs de relation plusieurs-à-un dont les colonnes scalaires sont aussi imbriquées dans `nodes`. Cela correspond au comportement JSON:API `?includeNodes=` / `?include=`.

---

## Pilote JDBC {: #jdbc-driver }

Le pilote JDBC Provisa (`provisa-jdbc-<release>.jar`) expose le catalogue sémantique aux outils BI (Tableau, PowerBI, DBeaver).

**URL de connexion :** `jdbc:provisa://host:port`

Les domaines sont mappés en schémas JDBC. Les tables utilisent leurs alias enregistrés. Les colonnes utilisent des alias et font apparaître les descriptions comme `REMARKS`. Les méthodes de métadonnées standards (`getPrimaryKeys`, `getImportedKeys`, `getExportedKeys`) exposent les relations sémantiques comme métadonnées PK/FK.

**Prise en charge SQL.** `SELECT * FROM <alias> [WHERE col = 'value']`.

Le pilote demande une redirection Arrow IPC par défaut. Les résultats circulent lot par lot via `ArrowStreamReader`, limités à un lot d'enregistrements en mémoire.

---

## Format de l'argument `orderBy` {: #orderby-argument-format }

L'argument `order_by` utilise des objets `{column: direction}` avec une énumération de direction à 6 valeurs :

```json
{
  "query": "{ orders(order_by: [{created_at: desc_nulls_last}]) { id created_at } }",
  "role": "admin"
}
```

Directions prises en charge : `asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`.

---

## Abonnements {: #subscriptions }

Les abonnements SSE sont disponibles à `GET /data/subscribe/{table}`. La livraison des notifications utilise un fournisseur enfichable sélectionné selon le type de source : les sources PostgreSQL utilisent `LISTEN/NOTIFY`, les sources MongoDB utilisent Change Streams, et les sources Kafka utilisent des groupes de consommateurs. Le filtrage par sécurité au niveau des lignes et la validation de schéma s'appliquent quel que soit le fournisseur. Les sources WebSocket et RSS sont également prises en charge via le même point de terminaison.

---

## Glossaire métier {: #business-glossary }

Le glossaire métier fait correspondre les noms physiques des champs, tels qu'ils figurent dans les bases sources, à un vocabulaire humain commun. Chaque colonne enregistrée dans le modèle reçoit automatiquement un terme ; personne n'a donc à saisir quoi que ce soit pour remplir le glossaire. Les curateurs ajoutent définitions, relations et experts à ce que le système dérive.

### Comment les termes sont dérivés {: #how-terms-are-derived }

Lorsque Provisa enregistre ou met à jour les colonnes d'une table, `normalize_term` (`provisa/core/glossary.py`) s'exécute sur chaque nom de colonne et produit une expression canonique.

La normalisation applique cinq règles en séquence :

1. Découper aux frontières camelCase et aux caractères séparateurs (`_`, `-`, `.`, `/`, espace).
2. Mettre le résultat en minuscules.
3. Développer une table d'abréviations fixe (p. ex. `cust` → `customer`, `amt` → `amount`, `dt` → `date`, `id` → `identifier`, `key` → `identifier`, `guid` → `identifier`).
4. Retirer un **jeton de substitution** final (`identifier`, `code`, `index`, ou `reference`). Une colonne nommée d'après sa clé ou son code pointe vers le concept sous-jacent via une valeur de substitution, donc le terme devrait être le concept lui-même. Le dernier jeton restant n'est jamais retiré.
5. Qualifier une **expression trop générique** avec le concept de la table. Lorsque l'expression normalisée complète est un simple mot d'attribut (`name`, `identifier`, `date`, `location`, `message`, `first name`, `last name`, et similaires), le terme devient `<table concept> <phrase>` : `employees.first_name` → `employee first name`, `orders.id` → `order identifier`. Un seul terme `name` partagé entre des tables non liées fusionnerait des significations distinctes ; la qualification relie chaque colonne à son concept englobant à la place. Le concept de table est le nom métier de la table, normalisé avec un nom de tête singulier (`order_lines` → `order line`).

Les pseudo-colonnes de filtre natif (préfixées `_nf_`, ou toute colonne portant `native_filter_type`) sont de la mécanique de paramètres de requête et ne dérivent aucun terme.

Parce que `id`, `key`, `pk`, et `sk` se développent tous en `identifier` avant la vérification du jeton de substitution, trois noms de colonnes physiquement différents aboutissent exactement au même terme :

| Nom physique | Après normalisation |
| --- | --- |
| `cust_id` | `customer` |
| `customerId` | `customer` |
| `CUSTOMER_KEY` | `customer` |
| `txn_amt` | `transaction amount` |

Les trois premiers se réduisent à un seul terme. `transaction amount` garde ses deux jetons, car `amount` n'est pas un substitut. Une colonne `id` seule, sans jeton devant, ne peut pas être raccourcie ; elle est normalisée en `identifier` pour que le terme ne soit pas vide.

Les colonnes de clé ne reçoivent pas de terme normalisé. Chaque colonne d'une clé primaire place sa référence sur le terme Classe de sa table, et chaque colonne d'une clé étrangère déclarée place sa référence sur la Classe de la table cible, quel que soit son nom. Une table à clé sans Classe en propose une en brouillon, nommée d'après son concept. Voir [Ontologie](ontology.md#classes-properties-and-concepts) pour les rôles et la façon dont les clés sont placées.

### Cycle de vie {: #lifecycle }

Les termes sont **dérivés de l'appartenance à la couche sémantique**. Le dépôt des tables est le seul chemin d'écriture : il réconcilie les colonnes d'une table à chaque enregistrement et règle les termes qu'une suppression laisse sans référence.

**Lorsqu'une colonne est ajoutée.** Provisa recherche son terme par nom. Si le terme existe, la colonne obtient une référence vers lui, et un terme déprécié pour avoir perdu sa dernière colonne est réactivé. Si aucun terme n'existe encore, un terme en brouillon est créé.

**Quand une colonne disparaît** (changement de schéma ou retrait d'une table), sa référence est supprimée et le terme est **réglé**. Un terme non curé sans référence restante est supprimé avec ses arêtes. Un terme curé (doté d'une définition, d'une arête, d'un expert, d'une étiquette ou d'un retrait) est déprécié et conservé, de même que tout terme dont la suppression laisserait un Concept sans chemin vers les données.

Chaque terme a un statut : `draft`, `live`, `deprecated` ou `retired`. La liste, le détail et la vue méta le portent. Un curateur ne le change que par les actions de statut ci-dessous ; un `PATCH` qui définit un statut est refusé. Voir [Ontologie](ontology.md#status) pour la signification de chaque statut.

### Points de terminaison de curation {: #curation-endpoints }

Tous les points de terminaison sont sous `/admin/glossary` et nécessitent une organisation configurée. La lecture requiert le droit `glossary_read`, et chaque modification `glossary_rw`, dans les domaines que l'appelant peut atteindre. Chaque modification déclenche une publication de métadonnées.

| Méthode | Chemin | Description |
| --- | --- | --- |
| `GET` | `/admin/glossary/terms` | Liste les termes, chacun avec son `status`, son `grounding`, `agent_visible` et son nombre de `findings`. Paramètres de requête : `q` (recherche nom/définition), `include_deprecated` (par défaut `true`) |
| `GET` | `/admin/glossary/terms/{term_id}` | Obtient le détail du terme : définition, statut, ancrage, références physiques, arêtes typées, experts, étiquettes, et pour un terme `grounded_pending` les brouillons dont l'approbation l'ancre (`pending_on`). `table_relationships` liste les relations auxquelles participent ses tables, chacune avec son nom, ses deux extrémités et la table ou la jonction dont elle provient, pour les tables que l'appelant peut lire |
| `POST` | `/admin/glossary/terms` | Crée un Concept, un terme sans colonnes ni tables |
| `PATCH` | `/admin/glossary/terms/{term_id}` | Renomme, définit la définition, définit les domaines d'un Concept, ou bascule l'exclusion d'export |
| `DELETE` | `/admin/glossary/terms/{term_id}` | Supprime un terme qui ne porte aucune colonne |
| `POST` | `/admin/glossary/refs/move` | Déplace la référence d'une colonne vers un autre terme |
| `GET` | `/admin/glossary/terms/{term_id}/tables` | Liste les tables dans lesquelles une Classe est ancrée |
| `POST` | `/admin/glossary/terms/{term_id}/tables` | Ancre une table dans le terme, qui devient la Classe de la table |
| `DELETE` | `/admin/glossary/terms/{term_id}/tables/{table_id}` | Désancre une table ; ses clés reviennent à sa Classe proposée |
| `POST` | `/admin/glossary/terms/{term_id}/approve` | Approuve un terme brouillon ; il lui faut une définition |
| `GET` | `/admin/glossary/approvable` | Les brouillons définis et ancrés que vous pouvez approuver ensemble |
| `POST` | `/admin/glossary/approve` | Approuve ensemble plusieurs de ces brouillons : `{"term_ids": [...]}`. Un terme qui n'est pas un tel brouillon fait refuser le lot |
| `GET` | `/admin/glossary/terms/{term_id}/impact` | Ce que changerait `action` (`approve`, `retire` avec `successor`, ou `bind` avec `table_id` et `column_name` facultatif), sans rien changer |
| `GET` | `/admin/glossary/stewardship` | Les termes que l'IA peut voir, les termes `grounded_pending` qui attendent chacun une approbation, et les termes approuvés qui n'atteignent aucune donnée |
| `POST` | `/admin/glossary/terms/{term_id}/deprecate` | Déprécie un terme approuvé |
| `POST` | `/admin/glossary/terms/{term_id}/retire` | Retire un terme, en déplaçant ses colonnes ou ses tables vers un successeur |
| `POST` | `/admin/glossary/terms/{term_id}/restore` | Annule un retrait ou la dépréciation d'un curateur |
| `GET` | `/admin/glossary/terms/{term_id}/applied-history` | Les colonnes et tables d'un terme retiré, à l'état du commit précédant son retrait |
| `GET` | `/admin/glossary/findings` | Chaque terme ayant des constats, avec ses constats |
| `POST` | `/admin/glossary/terms/{term_id}/edges` | Ajoute une arête de relation typée entre deux termes |
| `DELETE` | `/admin/glossary/terms/{term_id}/edges` | Supprime une arête (paramètres de requête : `to_term_id`, `rel_type`) |
| `POST` | `/admin/glossary/terms/{term_id}/experts` | Étiquette un utilisateur comme expert ou auteur pour un terme |
| `DELETE` | `/admin/glossary/terms/{term_id}/experts/{user_id}` | Supprime la désignation d'expert/auteur d'un utilisateur |
| `GET` | `/admin/glossary/people` | Les membres de l'organisation qu'un terme peut nommer comme expert ou auteur : `user_id`, `email`, `display_name`. Exige `glossary_rw`, pas `user_management` |
| `POST` | `/admin/glossary/terms/{term_id}/definition/generate` | Rédige une définition pour un terme en utilisant le modèle IA de l'organisation ; renvoie uniquement le texte, et rien n'est persisté avant l'enregistrement |
| `POST` | `/admin/glossary/definitions/generate` | Génère et persiste des définitions pour chaque terme qui n'en a aucune ; n'écrase jamais un texte rédigé par un humain |
| `POST` | `/admin/glossary/relationships/generate` | Propose et persiste des arêtes typées à travers tout le glossaire en utilisant le modèle IA de l'organisation |

Le rôle d'un terme est dérivé de ce qu'il ancre et n'est jamais défini. Un `PATCH` ou une création qui définit `is_abstract` est refusé (`glossary.abstract_is_derived`).

**Corps de `POST /admin/glossary/terms` :**

```json
{"name": "revenue", "definition": "Recognized net revenue after returns and discounts."}
```

**Corps de `POST /admin/glossary/terms/{term_id}/edges` :**

```json
{"to_term_id": 42, "rel_type": "KIND_OF"}
```

Valeurs `rel_type` valides : `KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`.

**Corps de `POST /admin/glossary/terms/{term_id}/experts` :**

```json
{"user_id": "alice@example.com", "kind": "author"}
```

Valeurs `kind` valides : `expert`, `author`.

**Corps de `POST /admin/glossary/refs/move` :**

```json
{"table_id": 7, "column_name": "cust_id", "to_term_id": 12}
```

Déplacer une référence règle le terme qui la perd. Servez-vous-en pour fusionner deux termes que la normalisation a gardés séparés, par exemple quand une source emploie une abréviation non standard que la table d'expansion ne couvre pas.

Un déplacement vers une Classe est refusé (`glossary.term_is_class`), tout comme le déplacement d'une colonne de clé, quelle que soit la cible (`glossary.key_column_derived`, qui nomme la colonne, sa table et sa Classe).

Quand le déplacement retirerait `pii` de la colonne, il est refusé avec `409 tag.move_loses`, qui liste chaque colonne avec les étiquettes qu'elle perd (`loses`) et gagne (`gains`). Renvoyez le déplacement avec `confirm_tag_loss` nommant chaque étiquette perdue, ou avec `carry_tags: true` pour placer les étiquettes perdues sur le terme vers lequel la colonne se déplace :

```json
{"table_id": 7, "column_name": "email", "to_term_id": 12, "confirm_tag_loss": ["pii"]}
```

Le retrait, ainsi que l'enregistrement ou la suppression d'une relation qui reloge des références de clé, acceptent les mêmes deux champs.

Supprimer un terme qui porte encore des colonnes renvoie `400 glossary.invalid`, en nommant les tables. Retirez-le, ou déplacez ses colonnes, d'abord. Supprimer une Classe désancre d'abord ses tables, de sorte que leurs clés reviennent à leurs Classes proposées.

**Corps de `POST /admin/glossary/terms/{term_id}/deprecate` :**

```json
{"reason": "Superseded by net revenue", "retire_on": "2026-12-31"}
```

`reason` est obligatoire. `retire_on` est facultatif et ne peut pas être dans le passé ; à cette date, le planificateur de l'organisation retire le terme. Seul un terme approuvé peut être déprécié.

**Corps de `POST /admin/glossary/terms/{term_id}/retire` :**

```json
{"reason": "Merged into customer", "successor": 12}
```

`successor` est obligatoire quand le terme porte des colonnes ou des tables. Le successeur d'une Propriété doit être une Propriété ou un Concept, celui d'une Classe une Classe ou un Concept. Les colonnes du terme, ou ses tables avec leurs clés, passent au successeur, qui reçoit une arête `REPLACES` vers le terme retiré. La réponse liste les changements d'étiquettes de chaque colonne déplacée. Chaque refus est un `400` qui nomme la règle : `glossary.reason_required`, `glossary.successor_required`, `glossary.successor_is_self`, `glossary.successor_retired` ou `glossary.successor_role`.

**Réponse de `GET /admin/glossary/findings` :**

```json
[
  {
    "term_id": 3,
    "term": "customer",
    "findings": [
      {
        "kind": "unlinked_tables",
        "code": "glossary.finding.unlinked_tables",
        "message": "the class is grounded in tables that same-entity relationships do not all join",
        "params": {"tables": "pg.public.customers, crm.public.contacts"}
      }
    ]
  }
]
```

Les types sont `unlinked_tables`, `class_and_attribute`, `tag_wrong_kind`, `retirement_blocked` et `no_data`. Un terme sans constat est omis, et un simple brouillon n'est pas un constat. Le point de terminaison signale et ne change rien.

**`PATCH /admin/glossary/terms/{term_id}`, champ `export_excluded` :**

```json
{"export_excluded": true}
```

Définir `export_excluded` à `true` retient le terme de tous les instantanés d'export de métadonnées, quels que soient ses références ou son rôle. Le remettre à `false` restaure le terme dans l'instantané à la prochaine publication. Les données de curation (définition, arêtes, experts) ne sont pas affectées.

### Curation assistée par IA {: #ai-assisted-curation }

Le modèle IA configuré de l'organisation peut rédiger des définitions et proposer des arêtes de relation à travers tout le glossaire en une seule opération. Les deux actions groupées requièrent le droit `glossary_rw` et une organisation configurée.

**`POST /admin/glossary/definitions/generate`**

Parcourt chaque terme du glossaire, saute ceux qui ont déjà une définition et demande au modèle d'IA de l'organisation d'en rédiger une pour chacun des autres. Chaque brouillon est enregistré aussitôt, sans étape d'édition, contrairement au point de terminaison de brouillon par terme (`POST /admin/glossary/terms/{term_id}/definition/generate`). Une définition écrite par une personne n'est jamais écrasée, car un terme qui en a une est sauté avant tout appel au modèle. Une seule notification de publication couvre tout le lot.

Réponse :

```json
{"generated": 12}
```

`generated` est le nombre de termes ayant reçu une nouvelle définition. Il est de zéro lorsque chaque terme en a déjà une.

**`POST /admin/glossary/relationships/generate`**

Envoie la liste complète des termes au modèle IA de l'organisation avec une invite qui spécifie les dix types d'arêtes autorisés (`KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`) et demande uniquement des propositions sûres. Le modèle répond avec un tableau JSON ; chaque entrée est validée avant toute écriture. Les noms de termes inconnus, les auto-arêtes, et les types d'arête en dehors de l'énumération fermée sont silencieusement rejetés. Les propositions valides sont insérées de façon idempotente. Réexécuter l'action ne duplique pas les arêtes. Une seule notification de publication couvre le lot. Le point de terminaison renvoie `{"added": 0}` immédiatement lorsque le glossaire contient moins de deux termes non dépréciés.

Réponse :

```json
{"added": 5}
```

`added` est le nombre d'arêtes écrites. Une arête qui existait déjà compte aussi. L'upsert réussit, mais les données de l'arête ne changent pas.

### Outil MCP `search_terms` {: #mcp-search_terms-tool }

```
search_terms(query, role=None, limit=25)
```

Recherche les noms et définitions de termes avec une correspondance de sous-chaîne insensible à la casse, jusqu'à `limit` résultats, parmi les termes approuvés, que des données leur soient liées ou non, et les brouillons définis sur un chemin vers des données qui contient un terme approuvé. Chaque résultat a `name`, `definition`, `status` (`approved` ou `draft`), `grounding` (`grounded`, `grounded_pending`, ou `not_grounded` quand aucune donnée n'est liée au terme, dont les références, `bindings` et `paths` sont alors vides), des références physiques (avec `source_id`, `schema_name`, `table_name`, `column_name`), `bindings`, `experts`, `domains` et `paths`. Chaque chemin va du terme jusqu'au premier terme qui détient un lien. Une étape est un terme nommé, `{term_id, name, status}`, ou un terme non défini sous la forme d'un `{hop}` anonyme, distinct par terme ; l'extrémité côté données liste aussi ses `bindings`.

Utilisez `search_terms` avant d'écrire du SQL pour trouver chaque champ physique qui représente un concept par nom. Par exemple, rechercher `"order date"` renvoie le terme et toutes les colonnes `order_dt`, `orderDate`, `ORDER_DATE` à travers chaque table enregistrée.

### Outils statistiques MCP {: #mcp-statistics-tools }

```
describe(sql, role=None)
correlate(sql, columns, method="pearson", role=None)
regress(sql, target, features, kind="linear", role=None)
compare(sql, value, group, role=None)
forecast(sql, time, value, horizon, seasonal_periods=None, role=None)
```

Chaque outil prend un jeu de données défini par `sql` et l'exécute par le même pipeline gouverné que `run_sql`, sous le rôle de l'appelant : les règles de lignes, le masquage et l'expurgation s'appliquent, un SQL que le pipeline refuse échoue comme pour `run_sql`, et un rôle que l'appelant ne détient pas est refusé. Chacun renvoie des résultats, jamais les lignes, avec la méthode utilisée et le `n` compté.

| Outil | Renvoie |
| --- | --- |
| `describe` | Par colonne : `count`, `missing`, `distinct` ; pour un nombre `mean`, `sd`, `min`, `max` et `quantiles` (p0, p5, p25, p50, p75, p95, p100) ; `top_values` (les cinq plus fréquentes) |
| `correlate` | La `matrix` de corrélation `pearson` ou `spearman` des `columns` numériques, sur les lignes complètes dans toutes, et ce `n` |
| `regress` | `kind="linear"` : `coefficients` des moindres carrés (`estimate`, `se`, `p_value`), `r_squared`, `adj_r_squared`. `kind="logistic"` : une `target` à deux valeurs, `coefficients` du maximum de vraisemblance, `pseudo_r_squared`, `auc` et la `positive_value`. Une variable texte devient un indicateur par valeur sauf la première |
| `compare` | Le `n`, la `mean` et le `sd` de chaque groupe ; pour deux groupes, le test t de Welch (`t`, `df`, `p_value`) et le d de Cohen ; au-delà, l'ANOVA à un facteur (`f`, `df_between`, `df_within`, `p_value`) et l'êta carré |
| `forecast` | `horizon` points après le dernier `time`, chacun avec `value`, `lower` et `upper` (intervalle de prévision à 95 %), par lissage exponentiel (ETS) à erreur additive, avec une tendance additive à partir de 10 points et une saisonnalité additive quand `seasonal_periods` est donné |

Le moteur calcule ce qu'il peut sur chaque ligne que lit le rôle : les comptages, comptages distincts, moyennes, écarts-types, minimums et maximums de `describe`, et le `n`, la moyenne et la variance de chaque groupe pour `compare`. Un modèle ajusté ainsi que les quantiles et valeurs les plus fréquentes de `describe` lisent au plus `mcp.stats_max_rows` lignes (Admin → Settings → Limits ; 100 000 par défaut). Chaque réponse qui lit des lignes donne `rows_read`, `row_cap` et `truncated`, et la limite de lignes propre à un rôle est signalée sous `warnings`, comme pour `run_sql`.

Les outils statistiques ne renvoient que des résultats, donc les lignes derrière une analyse n'entrent jamais dans le contexte du modèle. C'est la minimisation des données par défaut. Le contrôle d'accès est ce qui limite ce que l'IA peut apprendre. Pour garder les identités hors de sa portée, n'accordez au rôle sous lequel elle agit que les colonnes qui n'identifient personne ; un rôle qui peut lire une colonne peut l'agréger, et des agrégats sur de petits groupes peuvent encore identifier des individus. Voir [Sécurité](security.md#statistics-over-mcp).

### Export de métadonnées {: #metadata-export }

Le graphe de termes du glossaire est inclus dans chaque `MetadataSnapshot` construit par `build_snapshot`.

L'export applique les mêmes filtres que le reste de l'instantané :

- Seuls les termes approuvés sont publiés, chacun avec son ancrage (`grounded`, `grounded_pending` ou `not_grounded`), jugé sur les colonnes et tables qui sont publiées.
- Une colonne est publiée quand elle passe à la fois le filtre **Produit de données** (le drapeau `data_product` de la table doit être `true`) et le filtre de colonne **technique** (les colonnes étiquetées `technical` sont retenues). Un terme dont toutes les références sont retenues ainsi est retenu avec elles.
- Un Concept approuvé est publié avec son ancrage, `not_grounded` quand il n'atteint aucun terme publié.
- Un terme marqué `export_excluded` est retenu purement.
- Un terme approuvé qu'un curateur a déprécié depuis est publié avec son `status`, son `status_reason` et son `retire_on`, pour que chaque catalogue l'associe à son propre marqueur de dépréciation.
- Une arête entre deux termes ne publie que lorsque les deux termes aux extrémités publient.

Chaque adaptateur de fournisseur publie le graphe des termes nativement, dans un conteneur de glossaire qui appartient à Provisa et qu'il crée de façon idempotente. Un glossaire de catalogue existant est laissé tel quel :

| Fournisseur | Conteneur | Termes | Relations | Dépréciation |
| --- | --- | --- | --- | --- |
| Apache Atlas | « Provisa Glossary » (API glossaire) | termes de glossaire, définition sur `longDescription` | KIND_OF → `isA`, SYNONYM_OF → `synonyms`, RELATED_TO/PART_OF → `seeAlso` | marqueur shortDescription `[DEPRECATED]` |
| Atlan | Glossaire Provisa par qualifiedName stable | `longDescription` (jamais le `userDescription` édité par l'humain) | même mappage Atlas | `certificateStatus = DEPRECATED` |
| DataHub | `urn:li:glossaryNode:provisa.<org>` | aspect `glossaryTermInfo` par terme | KIND_OF → Inherits, PART_OF → Contains (inversé), RELATED_TO/SYNONYM_OF → termes associés | aspect de dépréciation ; les renommages suivent la succession d'URN |
| OpenMetadata | Glossaire Provisa via `/v1/glossaries` | PUT indexé par fqn, renommages PATCH-rebind par UUID stocké | KIND_OF → hiérarchie parente native, SYNONYM_OF → `synonyms`, autres → `relatedTerms` | `entityStatus` |
| Collibra | Domaine de type glossaire « Provisa Glossary » | Actifs Business Term via l'API Import | types de relation Business Term natifs | statut d'actif |

Ce qui compte, c'est le lien. Un nom identique ne signifie rien. L'id fournisseur de chaque terme publié est enregistré dans `catalog_bindings` sous l'URN du terme (`provisa://<org>/terms/<name>`), et Provisa ne modifie ou ne supprime un élément de glossaire côté fournisseur que s'il détient ce lien, ou si l'élément se trouve dans le conteneur que Provisa a créé. Un élément de glossaire sans lien Provisa vient du système externe et n'est jamais touché. Les mises à jour lisent puis fusionnent, si bien que les champs ajoutés par un intendant aux termes propres de Provisa sont conservés, et rien n'est supprimé quand un terme quitte l'instantané. Chaque terme porte son rôle (classe, propriété ou concept) comme propriété du terme : `provisaRole` dans les propriétés personnalisées de DataHub, une propriété personnalisée dans OpenMetadata, les attributs additionnels du terme dans Atlas, Purview et Atlan, et l'attribut `Provisa Role` dans Collibra. Dans DataHub, le nœud Provisa de l'organisation a un nœud enfant par rôle, nommés Classes, Properties et Concepts. OpenMetadata n'a pas d'autre nœud de glossaire qu'un terme, donc chaque rôle est un terme de groupe qui contient les termes de premier niveau de ce rôle, et un terme qui a un parent `KIND_OF` reste sous ce parent. Provisa affecte aussi chaque terme aux données qu'il désigne. Un terme de classe est affecté aux tables publiées qu'il ancre, un terme de propriété à ses colonnes publiées, et un concept à rien. Chaque affectation est écrite comme l'affectation automatique propre au catalogue et attribuée à Provisa : un libellé `Automated` dans OpenMetadata, une association de terme attribuée à l'acteur de Provisa dans DataHub, une affectation sémantique dont la source est Provisa dans Atlas et Atlan, et une relation créée par l'utilisateur de Provisa dans Collibra. Provisa n'ajoute et ne retire que celles-là, donc une affectation faite par un intendant n'est jamais supprimée ni dupliquée. Une affectation n'est pas retirée parce qu'une requête a échoué. Sur Collibra, les affectations passent par l'API des relations plutôt que par l'API d'import, car l'import remplacerait les relations du même type d'un intendant. Sur Collibra en particulier, l'API d'import remplace ce qu'elle reçoit, et la sécurité repose sur le confinement. La charge utile ne nomme que des actifs du domaine de glossaire Provisa et des relations entre termes Provisa, donc les glossaires des intendants et leurs relations sont hors d'atteinte.

---

## Produits de données {: #data-products }

Un produit de données regroupe des tables publiées ensemble pour la consommation, possédées par exactement un domaine. Les champs suivent le vocabulaire ODPS (Open Data Product Standard) là où Provisa possède déjà la source de vérité. L'interface admin expose les produits de données sous **Admin → Data Products**.

### Capacités {: #capabilities }

| Capacité | Accorde |
| --- | --- |
| `data_product_read` | Accès en lecture au champ de requête `data_products` et à la page admin Produits de données. Semé par défaut à `org_admin`, `analyst`, `developer`, et `modeler`. |
| `data_product_rw` | Mutations de création et de suppression. Active les contrôles Nouveau / Modifier / Supprimer dans l'interface. |

### GraphQL admin {: #admin-graphql_1 }

Toutes les opérations sur les produits de données passent par `POST /admin/graphql`.

**Requête :**

```graphql
query {
  data_products {
    id
    domain_id
    name
    owner_role
    team_role
    purpose
    limitations
    usage
    version
    status
    sla
    support
    custom_properties
  }
}
```

Requiert `data_product_read`.

**Créer ou mettre à jour :**

```graphql
mutation {
  create_data_product(input: {
    id: "customer_360"
    domain_id: "sales"
    name: "Customer 360"
    owner_role: "data-product-owner"
    team_role: "sales-analytics"
    purpose: "Single view of a customer across all touchpoints."
    status: "active"
    version: "1.0.0"
  }) {
    success
    message
  }
}
```

`create_data_product` fait un upsert: l'appeler avec un `id` existant met à jour l'enregistrement. Requiert `data_product_rw`.

**Supprimer :**

```graphql
mutation {
  delete_data_product(id: "customer_360") {
    success
    message
  }
}
```

Supprimer un produit efface `product_id` de chaque table membre, supprimant leur appartenance. Requiert `data_product_rw`.

### Schéma de champs {: #field-schema }

| Champ | Type | Requis | Notes |
| --- | --- | --- | --- |
| `id` | `String` | Oui | Identifiant stable lisible par machine, p. ex. `customer_360` |
| `domain_id` | `String` | Oui | Domaine propriétaire. Les tables membres doivent partager ce `domain_id` ; les incohérences sont rejetées à l'enregistrement |
| `name` | `String` | Oui | Nom d'affichage |
| `owner_role` | `String` | Non | Rôle responsable de ce produit ; distinct du steward de domaine |
| `team_role` | `String` | Non | Rôle dont les titulaires assurent la maintenance quotidienne de ce produit ; résolu en individus |
| `purpose` | `String` | Non | Ce que ce produit publie et pourquoi |
| `limitations` | `String` | Non | Contraintes, mises en garde ou exclusions connues |
| `usage` | `String` | Non | Comment consommer ce produit |
| `version` | `String` | Non | p. ex. `1.2.0` |
| `status` | `String` | Non | p. ex. `proposed`, `active`, `deprecated`, `retired` |
| `sla` | `String` | Non | Engagements de niveau de service sous forme de texte libre, car un produit s'étend sur plusieurs tables et un SLA structuré ne peut nommer sans ambiguïté quel membre il décrit |
| `support` | `String` | Non | Indications de support en texte libre |
| `custom_properties` | `JSON` | Non | Métadonnées clé-valeur arbitraires non couvertes par les champs standards |

Deux autres champs existent dans le modèle mais ne sont pas exposés dans `DataProductType` / `DataProductInput`. Ils sont propres au Snowflake Horizon Catalog :

| Champ | Notes |
| --- | --- |
| `support_contact` | E-mail ou URL ; requis par les manifestes de fiche d'organisation Horizon Catalog |
| `publish` | `true` pour publier immédiatement les fiches Horizon ; les nouvelles fiches sont en DRAFT par défaut |

### Appartenance de table {: #table-membership }

Une table rejoint un produit de données quand son champ `product_id` est renseigné dans le formulaire d'édition de la table. Le sélecteur ne propose que les produits dont le `domain_id` correspond au domaine de la table ; une table du domaine `marketing` ne se voit donc jamais proposer un produit du domaine `sales`.

Les commandes du même domaine peuvent aussi être affectées comme membres.

### Filtre d'export de métadonnées {: #metadata-export-filter }

`build_snapshot` applique `data_products_only=True` pour chaque publication de catalogue. Les tables sans `product_id` sont retenues de l'instantané, ainsi que leurs arêtes de relation, arêtes de traçabilité, et étiquettes de gouvernance. Les sources et domaines sont toujours publiés. Les termes du glossaire ne publient que lorsqu'au moins une de leurs références physiques appartient à une table exportée (membre d'un produit).

Un produit sans membre exporté n'a pas d'entrée dans l'instantané, car une fiche sans membres donnerait au catalogue une image fausse du produit.

### Prise en charge des produits de données par cible de catalogue {: #data-product-support-by-catalog-target }

`MetadataSnapshot.data_products` atteint chaque adaptateur, mais seuls les adaptateurs dont la plateforme a un concept natif de produit de données le publient comme entité à part entière ; les autres publient les tables membres (déjà filtrées ci-dessus) sans regroupement en produit.

| Cible | Représentation du produit de données |
| --- | --- |
| Snowflake Horizon | Chaque produit devient un `SHARE` sur les adresses physiques de ses tables membres, enveloppé dans un `CREATE ORGANIZATION LISTING` interne, un produit de données natif Horizon Catalog. `publish=true` publie la fiche en direct immédiatement ; sinon elle atterrit en DRAFT. |
| BigQuery Dataplex | Chaque produit devient une fiche Analytics Hub via `/v1/dataProducts`. |
| OpenMetadata | Chaque produit devient une entité `DataProduct` native (`/api/v1/dataProducts`), avec une propriété dérivée du domaine. |
| DataHub | Chaque produit devient une entité `dataProduct` native (`urn:li:dataProduct:...`) avec ses propres aspects `dataProductProperties`/propriété. |
| Collibra | Chaque produit devient un actif d'un type de communauté `Data Product`, lié à ses tables membres via une relation `Data Product groups Table`. |
| Atlan | Publié comme une estimation de typedef personnalisé `DataProduct`. Atlan n'a pas de nom de type stable documenté pour ce concept, donc le mappage est au mieux. |
| Apache Atlas | Publié comme un typedef personnalisé `provisa_data_product` avec une relation `provisa_data_product_members`, car Atlas n'a pas de type d'entité de produit de données natif. |
| OpenLineage | Pas d'entité propre ; les tables membres portent une facette personnalisée `provisa_data_product` nommant le produit propriétaire. |
