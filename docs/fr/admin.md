# API d'administration {: #admin-api }

L'API d'administration est un endpoint GraphQL Strawberry à `POST /admin/graphql`. Elle exige un rôle superuser ou admin et est distincte de l'endpoint GraphQL de données.

## Authentification {: #authentication }

Transmettez vos identifiants dans l'en-tête `Authorization` en utilisant le fournisseur d'authentification Provisa standard :

```yaml
Authorization: Bearer <token>
```

L'accès administrateur est régi par la capacité `admin` affectée à un rôle.

### Jetons d'accès personnels {: #personal-access-tokens }

Un jeton d'accès personnel est accepté partout où un jeton bearer l'est, y compris sur ce point de terminaison. Vous émettez et révoquez les vôtres, car un jeton est l'identifiant propre de son détenteur. C'est pourquoi il se trouve dans votre profil de l'interface d'administration, à côté de quitter une organisation et de supprimer votre compte. Un administrateur n'émet jamais de jeton au nom de quelqu'un d'autre.

| Route | Effet |
| ------- | -------- |
| `POST /auth/tokens` | Frappe un jeton pour l'appelant. Corps : `name`, `scopes` (les rôles sous lesquels le jeton peut agir, au moins un), en option `expires_in_days` (1–366). La réponse est le seul endroit où le secret apparaîtra jamais |
| `GET /auth/tokens` | Les jetons actifs de l'appelant dans cette organisation : préfixe d'affichage, nom, horodatages de cycle de vie et l'empreinte qui identifie un jeton en vue de sa révocation. Jamais un identifiant utilisable |
| `DELETE /auth/tokens/{token_hash}` | Révoque l'un des jetons de l'appelant. 404 lorsqu'il ne lui appartient pas ou a déjà été révoqué |

Les `scopes` d'un jeton sont des noms de rôles. Chacun doit être un rôle que vous détenez au moment où vous émettez le jeton ; un scope que vous ne détenez pas est refusé et consigné comme événement de sécurité, et un jeton sans scope n'est pas émis. Le jeton n'agit que sous un scope que vous détenez encore, sur chaque protocole : il n'atteint jamais un autre de vos rôles, et un scope dont vous perdez le rôle cesse de fonctionner. La révocation a aussi lieu implicitement. Retirer l'appartenance d'un utilisateur à une organisation révoque ses jetons pour celle-ci. Voir [Modèle de sécurité](security.md#personal-access-tokens) pour l'identifiant lui-même.

## Capacités {: #capabilities }

### Gestion de la configuration {: #config-management }

Téléchargez la configuration en cours d'exécution :

```http
GET /admin/config
```

Renvoie le `config.yaml` complet sous forme de fichier YAML. Téléversez une nouvelle configuration :

```http
PUT /admin/config
```

Provisa valide le YAML, recharge les catalogues et régénère les schémas. La modification atteint chaque worker d'un serveur en cours d'exécution [dans l'intervalle de propagation](environments.md#changing-the-model-of-a-running-server). En production, [déployez la modification et redémarrez](environments.md#changing-a-production-model).

### Paramètres d'exécution {: #runtime-settings }

Lisez et écrivez les paramètres de plateforme à l'exécution sans éditer le fichier de configuration :

```http
GET  /admin/settings
PUT  /admin/settings
```

La surface des paramètres couvre la redirection des grands résultats, l'échantillonnage et la limite de lignes par défaut, le TTL du cache de réponses, la convention de nommage, le suivi automatique des clés étrangères de relations, le DSN du magasin de matérialisation, la mémoire du moteur de fédération (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`) ainsi que l'ensemble de la surface de réglage du pipeline de traçage OpenTelemetry. Les limites de traversée GraphQL distante et les paramètres de niveau tiède / cache de lecture sont également exposés.

La carte **Serveurs des connecteurs** nomme, pour chaque connecteur avec un serveur intégré (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), un dossier contenant un paquet de serveur compilé pour cet hôte (`connectors.<connector>.bundle_dir`, variable d'environnement `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Vide, le serveur du connecteur est récupéré depuis la version épinglée de `simpleishard-llc/calcite`. Défini, le dossier est utilisé tel quel : son lanceur doit se trouver à `bin/pgwire-<connector>`, et un dossier sans lui empêche le démarrage du serveur du connecteur avec une erreur nommant le paramètre ; la version n'est jamais récupérée à sa place. Le paramètre est lu à chaque démarrage du serveur d'un connecteur.

**Décimaux en JSON.** `responses.exact_decimals`, sur la carte **Responses** de Admin → Settings, dit comment un décimal est écrit dans une réponse JSON. Il est désactivé à la livraison.

| `responses.exact_decimals` | `numeric(10,2)` contenant 12.5 | Ce que fait un client |
| --- | --- | --- |
| désactivé | `12.50` | Le lit comme un nombre. Un client qui lit les nombres comme des doubles, comme JavaScript, l'arrondit au-delà d'environ 15 chiffres. |
| activé | `"12.50"` | Lit les chiffres exacts, et convertit la chaîne là où il lui faut un nombre. |

Les chiffres sont les mêmes dans les deux cas : ceux qu'écrit PostgreSQL, avec les zéros de l'échelle de la colonne et sans exposant. `NaN` et les infinis sont des chaînes dans les deux cas. La forme s'applique à GraphQL, `/data/sql`, Cypher sur HTTP, REST, JSON:API et aux flux d'événements, au premier niveau comme dans les objets et listes imbriqués. Le schéma GraphQL et les documents OpenAPI déclarent un décimal `Float` ou `number` quand le réglage est désactivé, et `String` ou `string` quand il est activé : les clients générés à partir d'eux doivent donc être régénérés après un changement.

Ceux-ci gardent leur propre forme :

- OData et RDF écrivent la forme que nomment leurs standards.
- gRPC, Bolt, Arrow Flight et pgwire ne répondent pas en JSON et sont inchangés.
- Le JSON que construit votre propre SQL (`to_json`, `json_build_object`, `json_agg`) est celui de PostgreSQL.
- Un résultat d'outil MCP écrit un décimal comme son double le plus proche tant que le réglage est désactivé.
- Un nœud ou une relation qu'une requête Cypher renvoie en entier (`RETURN n`) écrit ses propriétés comme des nombres dans les deux cas. `RETURN n.amount` suit le réglage.

Un changement s'applique à la requête suivante, et aucune réponse mise en cache sous une valeur n'est donnée sous l'autre. Admin → Settings vous demande de le confirmer. Là où personne ne se connecte (`auth.provider: none`), définissez-le dans le fichier de configuration ou avec `PROVISA_EXACT_DECIMALS` :

```yaml
server:
  responses:
    exact_decimals: true
```

La posture de sécurité, `security.mode` (`standard` | `high`), s'applique au redémarrage :

```http
GET  /admin/security
PUT  /admin/security
```

Les affectations de modèles d'IA, le registre des modèles d'embedding et de vecteurs et la limite de débit NL prennent effet à la requête suivante, sans redémarrage :

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Adresse du hub Hugging Face.** `embedding.hub_endpoint` nomme le hub Hugging Face depuis lequel un modèle d'embedding local est téléchargé. Sa valeur par défaut est `https://huggingface.co`. Derrière un pare-feu, définissez-la sur un miroir à l'intérieur de votre réseau. Elle se trouve sur la carte Network and TLS de Admin → Settings, et vous pouvez aussi la définir avec la variable d'environnement `HF_ENDPOINT` ou sous `embedding.hub_endpoint` dans le fichier de configuration :

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

Une valeur enregistrée dans Admin → Settings l'emporte sur `HF_ENDPOINT`, qui l'emporte sur le fichier de configuration. Le paramètre est lu à chaque téléchargement de modèle, de sorte qu'un changement s'applique au suivant sans redémarrage. Un modèle déjà téléchargé et chargé n'est pas récupéré de nouveau tant que le serveur tourne.

**Un modèle dont la bibliothèque est absente arrête le démarrage.** Chaque installation embarque sentence-transformers, la bibliothèque sur laquelle s'exécute un modèle d'embedding `huggingface`. Sans elle, un fichier de configuration qui enregistre un modèle `huggingface` dans `vector_models` arrête le démarrage, et l'erreur nomme le modèle :

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Installez l'extra qu'elle nomme, en ajoutant `--extra-index-url https://download.pytorch.org/whl/cpu` sous Linux, ou retirez le modèle de `vector_models`. La vérification a lieu que le modèle soit activé ou non.

L'onglet de chiffrement de l'administration dérive sa liste de fournisseurs en direct du registre de chiffrement ; les fournisseurs indisponibles y apparaissent mais ne sont pas sélectionnables.

`GET`/`HEAD /health` et `GET /setup/status` n'exigent jamais d'authentification. Ils échappent à l'exigence `Authorization: Bearer` même quand un fournisseur d'authentification est configuré.

### Moteur de fédération {: #federation-engine }

Lisez ou changez le moteur qu'utilise le déploiement :

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` renvoie la clé du moteur actif et les champs de configuration dont il a besoin. `PUT` accepte un corps comportant `engine` (la clé) et tout champ propre au moteur ; la sélection est persistée dans la configuration de la plateforme et prend effet au prochain redémarrage du service.

### Éditeur de relations {: #relationship-editor }

Lister les relations :

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

Créer une relation. Un identifiant qui existe déjà est refusé ; une relation se modifie avec `updateRelationship`, qui prend la même entrée :

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

Déclarer une relation adossée à une jonction :

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

Vous déclarez une table associative comme une arête ; Provisa n'en découvre jamais. `viaTable` nomme une table enregistrée. Ses deux colonnes clés portent l'arête, et chaque autre colonne devient un attribut de la relation, filtrable comme n'importe quel champ. `viaTypeColumn` / `viaTypeValue` découpent une table de jonction en plusieurs types d'arêtes. Par exemple, les lignes de `pet_companions` dont `companion_type` vaut `bonded pair`, `littermate` ou `shares enclosure` donnent trois relations distinctes sur la même paire de tables.

`viaLabelSource` indique d'où vient le nom exposé, et Cypher reçoit chaque forme en majuscules avec tirets bas. `column` utilise `viaTypeValue` (`BONDED_PAIR`), `table` le nom propre de la table de jonction (`PET_COMPANIONS`) et `fixed` l'`alias` déclaré. Une table de jonction déclarée ainsi est une arête. Provisa la retire des étiquettes de nœud ; elle n'apparaît donc jamais comme pastille de nœud dans l'interface du graphe.

Reliez deux tables par un résolveur de code. Un `@query` de code décide quelles lignes correspondent (voir [résolveurs de code](code-sources.md#code-resolvers)). Provisa garde une vue matérialisée des correspondances, une relation de jonction qui passe par elle (l'arête de Cypher) et deux relations simples vers elle et depuis elle (les niveaux de GraphQL), enregistrées, modifiées et retirées ensemble :

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` prend la même entrée et modifie l'ensemble. `retireCodeResolver(id: "store_regions")` retire la vue et ses trois relations. `codeResolvers` liste les ensembles en service. Chaque relation d'un ensemble porte son id dans `codeResolver`, et `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` et `setTableDraft` refusent un objet d'un ensemble, en le nommant.

### Découverte de relations {: #relationship-discovery }

La boîte de dialogue de découverte de la page Relationships trouve des candidats de jointure structurelle à partir des noms de colonnes et des déclarations de clés étrangères de vos tables, puis les classe selon la force des indices. Lancez-la sur un domaine, une table ou l'ensemble du parc.

Une exécution parcourt chaque paire de colonnes qu'elle trouve dans les domaines sélectionnés. Chaque paire reçoit une réponse et un score. Les seules paires écartées sont celles déjà enregistrées comme relation et celles qu'une exécution antérieure a marquées comme à ne plus recommander. Aucune autre règle n'écarte une paire des résultats.

Chaque ligne affiche quatre nombres. La correspondance de clé (Key match) est le recouvrement des valeurs de clé : la part des valeurs distinctes d'une colonne qui se trouvent dans l'autre. Cette mesure s'exécute comme une requête gouvernée par paire, par le pipeline d'accès de Provisa. Les règles de lignes, les masques et l'expurgation de votre rôle s'appliquent. Seule la vérification qu'une jointure suit une relation approuvée est levée pour ces requêtes de candidats, puisque la paire candidate n'a pas encore de relation. Une paire dont votre rôle ne peut pas lire les tables n'est pas scorée et en donne la raison ; elle n'arrête pas le reste de l'exécution.

Confidence (confiance) est la propre note du modèle, vide quand le modèle n'a pas nommé la paire. Jev est la nouvelle note de Jev, vide quand aucune clé Jev n'est configurée. Score est la moyenne géométrique des nombres qu'a une paire, de sorte qu'un non net du modèle ou de Jev tire vers le bas une forte correspondance de clé. Le score seul ordonne la liste et décide quelles lignes sont cochées au départ pour acceptation. Deux sortes de lignes ne sont jamais cochées au départ : celle notée par sa seule correspondance de clé, et une coïncidence probable, où les deux colonnes sont les ids entiers de leurs propres tables (`id` ou `<table>_id`), chaque valeur lue est distincte, et le modèle n'a pas nommé la paire. Deux tables dont les ids partent toutes deux de 1 se recouvrent ainsi sans qu'il y ait de relation entre elles.

Le résultat est une liste standard. Par défaut, elle montre les paires dont le Score est de 10 % ou plus, et chaque colonne a son propre filtre, du score et de la cardinalité aux noms des colonnes correspondantes. Changez le seuil de Score ou tout autre filtre pour affiner la vue. Chaque ligne montre ce que les indices ont trouvé ; un steward accepte un candidat pour l'enregistrer comme relation, ou le rejette pour qu'il ne revienne pas lors des exécutions futures.

**Périmètre.** La découverte travaille dans les domaines actuellement sélectionnés dans le filtre de domaine. Ce qu'elle vérifie et ce qu'elle propose sont limités à ces domaines.

**API.** Lancez une exécution :

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Acceptez un candidat :

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Introspection du schéma {: #schema-introspection }

Parcourez les tables publiées de toutes les sources :

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### Vérification des dépendances de colonnes {: #column-dependency-check }

Avant d'enregistrer une édition de table qui renomme l'alias SQL d'une colonne ou supprime une
colonne, demandez ce qui la référence par ailleurs :

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Renommer un alias casse chaque artefact écrit contre le nom exposé : vues, MV, expressions de métriques, prédicats RLS et contrats DQ. Supprimer une colonne casse aussi ceux-là, plus les artefacts qui stockent le `column_name` physique, c'est-à-dire les relations, les liaisons du glossaire et les affectations de tags. `breaksOn` dit lequel. La page Tables lance ce contrôle à l'enregistrement et affiche le résultat dans une boîte de dialogue d'avertissement. [Traçabilité](lineage.md) explique ce que couvre la requête et ce qu'elle ne peut pas couvrir.

### Gestion des vues {: #view-management }

Enregistrer une vue matérialisée :

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

Déclencher un rafraîchissement manuel :

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Enregistrement de sources graphe {: #graph-source-registration }

Enregistrez une source Neo4j ou SPARQL et ses tables avec l'API GraphQL d'administration, comme le font les formulaires Sources et Register Table. Chaque table porte la requête qui produit ses lignes.

**Neo4j :**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` est la case à cocher HTTPS du formulaire. Si elle est omise, les requêtes et l'identifiant de connexion qu'elles portent passent en http simple. Une source déclarée dans la configuration le prend sous `federation_hints`, ou une adresse `https://` comme `base_url`, mais pas les deux.

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL :** les mêmes appels avec `type: "sparql"`, l'URL du point de terminaison comme `host`, et une requête `SELECT` comme `queryTemplate` de la table. Son aperçu est `sparqlPreview(sourceId, query)`.

Un `updateSource` qui change l'adresse ou la connexion déplace toutes les tables déjà enregistrées sur la source. Aucune n'est enregistrée à nouveau.

Une fois enregistrées, les tables apparaissent dans le schéma GraphQL et sont interrogeables comme n'importe quelle autre source.

### Import Hasura / DDN {: #hasura-ddn-import }

Convertissez un projet Hasura v2 ou Hasura DDN existant en configuration Provisa depuis l'interface d'administration (Admin → Migrations) ou l'API, sans que rien n'atterrisse avant votre approbation.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**L'aperçu** convertit l'archive téléversée et renvoie le `config_yaml` proposé, une liste d'avertissements et un récapitulatif de ce qui a été trouvé (nombres de sources, domaines, tables, colonnes, rôles, relations et règles RLS). Rien n'est écrit dans la base du locataire. Corps de la requête :

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` vaut `"auto"` (détecté d'après la structure de l'archive), `"hasura_v2"` ou `"ddn"`.

**L'application** charge le YAML que vous avez relu, et modifié si vous l'avez voulu, dans l'organisation qui agit. Elle suit le même chemin de rechargement à chaud que `PUT /admin/config`. Corps de la requête : `{"config_yaml": "<yaml string>"}`.

L'aperçu ne met jamais en cache côté serveur le YAML converti ; l'application prend le YAML que vous fournissez, si bien que ce qui est appliqué est exactement ce qui a été revu.

### Échange Apache Ossie {: #apache-ossie-interchange }

Provisa interopère avec Apache Ossie (incubating) comme frontière d'import/export.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**Export** (`GET /admin/ossie`) construit le document YAML Ossie à partir du modèle gouverné vivant à chaque requête. Rien n'est mis en cache, le document n'est donc jamais périmé. La réponse est `text/yaml` avec un en-tête `Content-Disposition: attachment`. Le document est un modèle avec `version`, `name`, `datasets`, `relationships` et `metrics` à sa racine. Les tables deviennent des objets `dataset`, les colonnes des objets `field`, et les relations correspondent à des objets Ossie `relationship`. Un modèle sans table est refusé avec un `422`.

**Import** (`POST /admin/ossie/import`) accepte un document Ossie en YAML ou JSON et détecte le format lui-même. Il analyse le document et renvoie, sous forme d'objet JSON, les enregistrements proposés de tables, de relations et de métriques. Rien n'est enregistré. Il ne lit que la forme plate du document, et un document qui enveloppe son modèle dans `semantic_model` est refusé. Dans l'interface d'administration, l'écran de revue vous permet d'accepter ou d'élaguer les propositions avant tout changement.

### Stockage objet {: #object-storage }

Un administrateur de l'organisation lit l'empreinte de stockage de l'organisation :

```http
GET  /admin/org-storage
```

`GET` indique quelle part de l'allocation de stockage de la plateforme l'organisation consomme.

Un administrateur de la plateforme attribue à une organisation son propre magasin :

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` enregistre le DSN de stockage propre à l'organisation (chiffré au repos). `GET` ne le renvoie jamais. Une fois défini, les matérialisations de l'organisation atterrissent dans son propre bucket et ne sont plus décomptées de l'allocation de la plateforme. Envoyer `storage_url: null` l'efface et ramène l'organisation sur le magasin de la plateforme.

### Chiffrement de l'organisation {: #org-encryption }

Définissez ou faites tourner la clé de chiffrement au repos de l'organisation :

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` renvoie l'empreinte, l'id et la provenance de la clé, jamais le matériel de clé. `PUT` définit ou fait tourner la clé. Fournissez `key_b64` (32 octets bruts, encodés en base64) pour apporter votre propre clé, ou omettez-le et Provisa en génère une. Il n'y a pas de suppression : retirer la dernière clé rendrait illisible chaque charge qu'elle a enveloppée.

## GraphiQL

L'API d'administration embarque GraphiQL à `GET /admin/graphql` dans le navigateur. Utilisez-le pour parcourir l'ensemble du schéma d'administration et essayer des appels.

## Tableau de bord d'administration {: #admin-dashboard }

La première page sous Admin vous dit si quelque chose est à corriger et comment le système est utilisé. Le sélecteur en haut règle la période sur les dernières 24 heures, les 7 derniers jours ou les 30 derniers jours.

**Needs attention** n'apparaît que lorsqu'il y a quelque chose à faire. Cette section avertit que le magasin d'audit ne prend plus d'enregistrements, que des enregistrements manquent ou attendent encore d'être saisis, ou que le déploiement n'a qu'un seul administrateur de plateforme. Chaque avertissement a un bouton qui ouvre la page où vous le corrigez.

**System health** a une tuile pour le moteur de fédération, la base de données de métadonnées, le cache, la boucle qui rafraîchit les vues matérialisées et les protocoles. Si un protocole s'est arrêté, sa tuile le nomme. Une tuile renvoie à ses détails, et le tableau complet est en dessous.

**Model** compte vos sources, domaines, tables, vues, relations, rôles et règles de sécurité des lignes.

**Use** compare la période à la précédente :

| Carte | Ce qu'elle montre |
| --- | --- |
| Requêtes | Combien d'instructions se sont exécutées, avec une barre par heure |
| Taux de succès du cache | La part des lectures pouvant être mises en cache auxquelles le cache a répondu, et la requête qui l'a le plus manqué |
| Temps de requête au 95e centile | Le temps dans lequel 95 % des instructions ont terminé, et la source la plus lente |

Ces chiffres viennent du journal d'audit des requêtes. Tant que ce journal est désactivé, il n'y a rien à compter, et les cartes le disent. Les lire demande le droit `observability`, et les programmes peuvent les obtenir par `GET /admin/dashboard/usage?period=7d`.

## Vues de gestion du domaine ops {: #ops-domain-management-views }

Chaque installation crée huit vues SQL dans le domaine intégré `ops`. Elles exposent le journal d'audit des requêtes sous forme de tables gouvernées. Vous les interrogez en SQL (pgwire), GraphQL et Cypher, avec les mêmes règles d'accès au domaine, de RLS et de masquage que n'importe quelle table métier.

`org_admin` est désigné intendant du domaine ops au moment de l'amorçage, si bien que le domaine n'apparaît jamais comme une lacune de gouvernance dans `stale_metadata`.

| Vue | Ce à quoi elle répond |
| --- | --- |
| `usage_ranking` | Nombre de requêtes et utilisateurs distincts par table enregistrée ; les tables sans le moindre accès ressortent comme candidates à la mise hors service |
| `deprecated_usage` | Chaque accès à une table ou colonne portant l'étiquette `deprecated` — les consommateurs actifs qui bloquent un retrait sûr |
| `pii_access` | Chaque accès à une table ou colonne portant l'étiquette `pii` : qui l'a interrogée, sous quel rôle, sur quelle surface |
| `policy_denials` | Toutes les tentatives d'accès que la gouvernance a rejetées (HTTP 401/403) |
| `surface_mix` | Nombre de requêtes et utilisateurs distincts par jour et par surface de protocole (SQL, GraphQL, Cypher, gRPC, etc.) |
| `query_health` | Nombre d'erreurs par jour et latence moyenne / maximale par surface |
| `stale_metadata` | Tables et colonnes dépourvues de description ; domaines sans intendant |
| `join_hotspots` | Paires de tables les plus souvent co-interrogées — candidates à la matérialisation ou à la mise en cache |

La granularité s'arrête à la table. Le journal d'audit enregistre `table_ids`, pas les colonnes précises qu'une requête a lues. Le texte des requêtes est chiffré et absent de toutes ces vues ; seul le chemin de déchiffrement autorisé de l'administration peut le lire.

Un rôle a besoin de l'accès au domaine `ops` pour que ces vues lui soient visibles. Accordez-le comme vous accordez l'accès à n'importe quel autre domaine.

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

Comme les vues sont des tables gouvernées, vous pouvez écrire les mêmes requêtes en GraphQL ou en Cypher.

## Visionneuse de rapports {: #reports-viewer }

La visionneuse de rapports se trouve à `/admin/reports`. Les rôles dépourvus de la capacité `observability` ne peuvent pas l'atteindre.

Le panneau de gauche liste chaque table enregistrée du domaine `ops`, triée par alias. Les huit vues de gestion amorcées y apparaissent automatiquement. Cliquez sur un rapport pour le charger dans la visionneuse de données gouvernées, à droite.

**Ajouter un rapport personnalisé.** Le bouton « Add report » ouvre une boîte de dialogue où vous donnez un nom, une description facultative et une instruction SELECT. L'enregistrement inscrit la vue comme table dérivée gouvernée dans le domaine `ops`. Elle est cataloguée, soumise au contrôle d'accès et interrogeable depuis chaque surface, à côté des vues prédéfinies.

**Supprimer.** L'icône de corbeille n'apparaît que pour les rapports personnalisés. Les vues de gestion amorcées ne peuvent pas être supprimées depuis cette interface.

### À quoi servent les étiquettes {: #what-tags-are-for }

Une étiquette est un libellé nommé que vous appliquez à un objet du modèle : une source, un domaine, une table, une colonne, une relation, une commande, une colonne de sortie de commande, un produit de données, un terme du glossaire, une règle de lignes, un rôle, une métrique ou un agent, ou encore un document de bibliothèque ou l'une de ses sections. Elle consigne quelle obligation porte l'objet, qui en est responsable et dans quel état il se trouve. Chaque affectation peut contenir une raison, une section de politique citée, une expiration et un paramètre.

**Workflows ad hoc.** Une étiquette de workflow est un ensemble ordonné d'étapes, chacune portant un responsable. Affecter l'étiquette à un objet place l'objet à la première étape. Le responsable la termine et l'objet passe à la suivante. Les étapes consignent qui a agi, quand, et une note, de sorte que l'historique est la piste d'audit du workflow. Exemple : un workflow `pending-steward-review` à deux étapes, `open` puis `reviewed`. Appliquez-le à chaque table qui n'a pas de propriétaire de domaine. Le rapport Tags montre chaque table à son étape actuelle et signale celles qui sont en retard.

**Traçabilité des politiques.** La définition d'une étiquette peut citer la section du document de la bibliothèque qui justifie l'existence de l'étiquette, et chaque affectation peut citer pourquoi cette étiquette a sa place sur un objet particulier. Quand le texte de la section citée change après la citation, la citation est signalée pour examen. Exemple : une étiquette de gouvernance `customer-data` dont la définition cite la section 2.1 de votre politique de classification des données. Affectez-la à `customers.email`. Quand la section 2.1 est révisée, `meta.tag_citations` marque cette citation comme `drifted`, et `meta.policy_coverage` liste chaque colonne et chaque table qui relève de cette clause de politique.

**État de développement.** Les étiquettes sont des données interrogeables. Une étiquette de cycle de vie `needs-docs` sur une colonne dont le terme du glossaire est manquant apparaît dans `tags_report` à côté de toutes les autres affectations d'étiquettes. Interrogez-la en SQL, demandez à Polly, ou rejoignez-la depuis une table dans l'explorateur Cypher.

**Trouver des tables par étiquette.** Sur les pages Tables et Views, saisissez `tag:NAME` dans la zone de filtre pour lister les tables qui portent une étiquette : `tag:fact`, `tag:entity_links`, `tag:pii`. Le filtre trouve les étiquettes que Provisa dérive et celles que des personnes affectent, sur la table ou sur l'une de ses colonnes. Mettez `-` devant pour écarter ces tables, et `or` entre deux éléments pour accepter l'un ou l'autre. Le menu des étiquettes à côté de la zone écrit ce texte pour vous. Choisissez une étiquette pour l'ajouter et choisissez-la à nouveau pour la retirer. **Not generated** ajoute `-tag:entity_links -tag:library`, ce qui écarte les vues que Provisa génère.

### Rapport des étiquettes {: #tags-report }

Utilisez `tags_report` pour suivre l'avancement des workflows, suivre l'état de développement et trouver les objets où des étiquettes requises manquent ou dont les citations ont dérivé.

`tags_report` a une ligne pour chaque étiquette sur chaque objet. Il a aussi une ligne pour chaque étiquette requise manquant à un objet d'un type auquel l'étiquette s'applique. Polly et les clients MCP lisent les mêmes lignes dans la table meta `meta.tag_instances`. Le rapport couvre les étiquettes que quelqu'un a affectées, les étiquettes qu'une colonne hérite de son terme du glossaire, les étiquettes que Provisa dérive de l'état enregistré d'un objet, et les sections de la bibliothèque que chacune cite. Les attestations, les barrières et les personnes derrière chaque étiquette n'y figurent pas, et il ne montre que l'état présent.

Chaque ligne porte le type, l'id, le domaine et le propriétaire de l'objet. Son nom vient de la table des noms de la dernière construction du modèle, et est vide pour les types que cette table ne nomme pas, comme les rôles. La ligne porte aussi la définition de l'étiquette, si l'étiquette est requise, et si ses affectations doivent citer une section de la bibliothèque. Une ligne affectée ajoute le paramètre, la raison, l'expiration, la finalité, la date de revue, et qui l'a affectée et quand.

La colonne `via` dit comment l'étiquette est arrivée sur l'objet. `assigned` signifie que quelqu'un l'y a mise. `inherited` signifie que le terme du glossaire de la colonne la porte. `derived` signifie que Provisa la calcule à partir de l'état enregistré de l'objet, comme pour `fact`. `missing` marque une étiquette requise qui manque à l'objet.

Provisa calcule les colonnes de citation et le statut chaque fois que vous lisez le rapport et n'en stocke aucune. `citations_broken` compte les sections citées qui n'existent plus. `citations_drifted` compte les sections dont le texte a changé après avoir été citées. `citation_missing` est vrai quand l'étiquette exige une citation et que l'affectation n'en a aucune. `expired` est vrai une fois la date d'expiration passée. Une ligne avec l'une de ces valeurs, une ligne `missing`, ou dont la définition d'étiquette cite une section qui a changé, a le statut `needs attention`, et `status_reason` en liste les raisons. Toute autre ligne est `clean`.

Vous voyez une ligne exactement quand l'administration des étiquettes vous montrerait cette affectation. Une étiquette sur une table, une colonne, une relation, une commande, un produit de données ou une règle de lignes demande chaque domaine que l'objet touche. Une étiquette sur un domaine demande ce domaine. Une étiquette sur une source demande l'un des domaines autorisés de la source, si elle en nomme. Une étiquette sur un terme du glossaire ou un document de bibliothèque se lit comme se lit le terme ou le document. Une étiquette sur une règle de lignes demande aussi le droit `access_config`. Une étiquette sur un rôle demande `user_management`, sauf si le rôle est le vôtre. Une étiquette sur une métrique demande que la liste de rôles de la métrique nomme votre rôle.

Regroupez par `base_tag_id` pour voir la qualité de chaque étiquette, ou par `domain_id` ou `object_key` pour voir ce qui demande de l'attention à cet endroit.

### Lecteurs d'un document de bibliothèque {: #readers-of-a-library-document }

Les lecteurs d'un document sont les domaines dans lesquels il est lu. Les rôles qui lisent l'un de ces domaines lisent le document et s'appuient sur lui. Toute l'organisation (Whole organization) figure seule dans la liste.

Sur la page de détail du document, le sélecteur Readers ne propose que les domaines dans lesquels vous détenez le droit d'enregistrer des tables. Changez l'ensemble à cet endroit et enregistrez, et la modification s'applique aussitôt.

Besoin d'un domaine hors de cet ensemble ? Choisissez **Request a change of readers** et choisissez l'ensemble complet que le document doit avoir. La demande part aux administrateurs de l'organisation et apparaît sur la page Requests. Quand un administrateur l'approuve, le nouvel ensemble s'applique au même document, qui garde son id.

### Étiquettes, sections de bibliothèque et objets {: #tags-library-sections-and-objects }

Interrogez ces quatre vues pour tracer quelles sections de politique régissent quels objets, et pour trouver quelles citations demandent de l'attention après la révision d'un document.

Quatre tables meta relient la bibliothèque de référence au modèle. Vous les interrogez par SQL, GraphQL ou Cypher comme toute autre table meta, et Polly et les clients MCP les lisent de la même façon.

`meta.library_documents` a une ligne par document de bibliothèque : son titre, sa source, son statut et les domaines dans lesquels il est lu.

`meta.tag_citations` a une ligne par citation d'un document ou d'une section de bibliothèque. `citer` vaut `definition` quand la définition d'une étiquette cite l'endroit, et `assignment` quand l'affectation de l'étiquette à un objet le cite. La ligne d'une affectation nomme l'objet comme le fait `tag_instances`. `state` vaut `current`, `drifted` quand le texte de la section a changé après avoir été cité, ou `broken` quand la section ou le document a disparu. `needs_review` est vrai pour tout état autre que `current`.

`meta.section_tags` a une ligne par étiquette sur un document ou sur une section de document. `section_heading` et `section_page` sont vides quand l'étiquette est sur le document entier. La ligne porte la raison, l'expiration, la finalité et la date de revue de l'affectation.

`meta.policy_coverage` a une ligne par chemin d'un document ou d'une section vers un objet. La colonne `link` dit comment le chemin passe :

| `link` | Le chemin |
|---|---|
| `shared tag` | La section porte une étiquette que l'objet porte aussi. |
| `tag cites it` | La définition d'une étiquette que l'objet porte cite la section. |
| `assignment cites it` | L'affectation de l'étiquette à l'objet cite la section. |

Chaque ligne de couverture nomme l'objet par type, clé, id, nom, domaine et table, comme le fait `tag_instances`, avec `via` indiquant comment l'étiquette est arrivée sur l'objet. Le chemin d'une citation porte aussi l'état de la citation dans `citation_state`.

Vous voyez un document, et toute ligne qui le concerne, seulement là où vous lisez ce document. Une ligne qui nomme un objet demande aussi que vous lisiez l'étiquette sur cet objet, selon la règle qu'utilise le rapport des étiquettes. Une citation de la définition d'une étiquette demande le document seul.

Pour trouver les colonnes pertinentes pour le document 12 :

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

Pour trouver les étiquettes dont la définition cite une section qui a changé :

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

En GraphQL et en Cypher, un document atteint ses lignes de couverture, ses étiquettes de section et ses citations, et chacune d'elles atteint de nouveau le document. Une ligne de couverture et une citation atteignent aussi leur ligne `tag_instances`, leur étiquette, ainsi que la table et la colonne enregistrées que l'objet est ou auxquelles il appartient. Vous pouvez donc passer d'un document à sa couverture puis à chaque colonne. Une section étiquetée atteint les objets couverts à partir d'elle. Une table, une colonne et une instance d'étiquette atteignent les chemins qui les couvrent.

Le même parcours en SQL :

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Aperçu de table {: #table-preview }

Dépliez n'importe quelle ligne de table sur la page Tables. La section **Identity** montre un lien par surface d'interrogation sur laquelle la table est exposée, avec les icônes que vous voyez dans la section Access d'un produit de données et dans le panneau de détail de relation. Chaque lien ouvre l'éditeur Explore de cette surface avec une requête prête à l'exécution sur la table, à une limite de lignes, avec les noms que voit le rôle. Une surface sur laquelle la table n'est pas exposée n'affiche aucun lien.

Le bouton **Aperçu** ouvre une fenêtre modale de 90 % de largeur avec les données gouvernées en direct de la table.

Les tables adossées à des API comportant des paramètres de chemin obligatoires bloquent l'aperçu tant que ces valeurs ne sont pas fournies. Un formulaire en ligne recueille chaque paramètre obligatoire avant l'exécution de la première requête ; les paramètres de requête facultatifs figurent dans le même formulaire.

## Visionneuse de données gouvernées {: #governed-data-viewer }

Le même composant de visionneuse alimente la fenêtre modale d'aperçu et la visionneuse de rapports. Son comportement est identique dans les deux contextes.

**Pagination côté serveur.** Chaque page est son propre `SELECT *` gouverné assorti de `LIMIT 101 OFFSET n`. Cent lignes apparaissent par page ; la 101ᵉ indique s'il en existe d'autres. Le jeu de données complet n'est jamais chargé dans le navigateur.

**Filtres et tris poussés vers la source.** Chaque en-tête de colonne a un champ de filtre. Un terme de filtre devient un prédicat `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, et un clic de tri produit une clause `ORDER BY`. Les deux s'exécutent dans la base de données. Un filtre sur une table d'un milliard de lignes parcourt la source, et sa portée ne se limite jamais à la page de 100 lignes sous vos yeux.

**Regroupement multiniveau.** L'icône Calques d'un en-tête de colonne bascule cette colonne dans le regroupement. Les colonnes de groupe ouvrent l'`ORDER BY` pour que les membres d'un groupe atterrissent sur la même page que leur en-tête, par-delà les frontières de page. Les colonnes de clé primaire sont ajoutées en fin de liste comme départage stable. Les lignes d'en-tête de groupe sont repliables ; les replier masque les membres sans émettre de nouvelle requête.

**Choix persistants.** Les réglages de filtre, de tri et de regroupement sont persistés dans `localStorage` sous `provisa.grid.table:<domain>.<table>` et restaurés à la visite suivante.

**Export.** Téléchargez la page courante en CSV, ou copiez-la dans le presse-papiers en texte séparé par des tabulations. L'export ne couvre que la page visible.
