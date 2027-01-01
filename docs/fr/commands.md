# Commandes {: #commands }

Une commande est une fonction enregistrée et gouvernée qui place un calcul extérieur sous la gouvernance, l'audit et la traçabilité de Provisa. Le moteur de fédération gère nativement le SQL. Une commande couvre le calcul que le SQL ne sait pas exprimer, comme un microservice d'enrichissement, un modèle Python, un script shell ou une procédure stockée native d'une base. Vous l'enregistrez une fois, et chaque surface cliente (GraphQL, SQL pgwire, REST, Arrow Flight, gRPC, Bolt/Cypher) peut l'appeler sous une gouvernance identique.

Les commandes sont l'une des façons d'écrire de la logique métier dans Provisa. Voir [La logique métier dans Provisa](business-logic.md).

Une commande est un **RPC gouverné**. Ses entrées et ses sorties sont déclarées, typées, validées, tracées et reliées à la traçabilité. Une étape ETL ad hoc, un appel curl non gouverné ou un sous-processus n'ont rien de tout cela.

Toute commande renvoie un jeu de données : une liste de lignes typées. Les lignes d'une mutation décrivent ce qui a changé. Une commande déclarée sans colonne de sortie renvoie un jeu de données vide.

## Genres d'implémentation {: #implementation-kinds }

Voici les valeurs d'`impl_kind` que vous enregistrez le plus souvent :

| `impl_kind` | Transport |
| --- | --- |
| `source_procedure` | Procédure stockée native d'une source enregistrée |
| `source_operation` | Une opération d'écriture d'une source OpenAPI, GraphQL distante ou gRPC, transmise telle quelle (voir [Opération d'écriture d'une source distante](#a-remote-sources-write-operation)) |
| `source_query` | Le langage de requête propre à la source : un pipeline d'agrégation MongoDB, ou du SQL natif sur une source relationnelle (voir [SQL natif sur une source relationnelle](#native-sql-on-a-relational-source)) |
| `script` | Sous-processus local alimenté en JSON sur stdin, qui lit du JSON sur stdout |
| `http` | Point de terminaison HTTP/S ; corps de requête JSON, réponse JSON |
| `grpc` | gRPC unaire ; pont JSON sans proto |
| `python` | Appelable Python en processus (`module:attr`) |

`script` et `python` sont du code hôte. Ils s'exécutent sur l'hôte propre du serveur, et un déploiement ne les autorise que lorsque son opérateur active le code hôte (voir [Code hôte](#host-code)).

L'adressage (le `name` du catalogue et `function_name`) est découplé de `binding` (transport et emplacement). Changez le binding, et la gouvernance, la traçabilité et les contrats d'appel de la commande restent inchangés.

## Genres d'arguments {: #argument-kinds }

Chaque argument déclare un `arg_kind` :

| `arg_kind` | Comportement |
| --- | --- |
| `column_value` | Scalaire ; passé directement dans la charge utile de la requête |
| `table_ref` | Paresseux ; Provisa passe le nom de la table ; le service va chercher les données |
| `result_set` | Impatient ; Provisa lit la relation et envoie ses lignes |

Les commandes `http` et `grpc` **doivent** déclarer au moins un argument `table_ref` ou `result_set`.

Un argument de relation donné comme table la nomme par son nom logique, le `schema.table` par lequel une instruction SQL la lit (par exemple `pet_store.pets`). Une table `result_set` est lue par le pipeline gouverné sous le rôle appelant, de sorte que les filtres de lignes, les masques et la visibilité des colonnes de ce rôle s'appliquent, et seules les colonnes déclarées de l'argument sont lues. Une référence physique `source.schema.table`, ou tout nom par lequel le SQL ne sert aucune table, est refusée avec un HTTP 400 qui nomme la forme attendue. Un `result_set` peut aussi être donné comme requête, qui s'exécute de la même façon, ou comme tableau JSON de lignes.

Le `@command` ou `@query` d'une source de code lit lui-même un `table_ref`. La référence qu'il reçoit contient le nom de la table, ses colonnes déclarées, `connection` (une connexion PostgreSQL : `host`, `port`, `user`, `password`, `database`, `sslmode`) et `sql`, l'instruction qui lit ces colonnes. Le mot de passe est un jeton émis pour cet unique appel et lié au rôle appelant, de sorte que la table est lue par le pipeline gouverné sous ce rôle et qu'une colonne que le rôle ne peut pas voir n'est pas disponible. La connexion va à l'écouteur de jetons émis, `server.minted_pgwire_port`, qui n'accepte rien d'autre ; c'est l'unique port de Provisa qu'un bac à sable de source de code peut atteindre, et un hôte distant, comme un cluster Spark, reçoit l'adresse `server.hostname`. Une source Go déclare ces champs sur sa propre structure `TableRef`.
Une commande externe qui ne reçoit que des arguments scalaires serait invoquée une fois par ligne, ce qui annule le traitement par lots. Le répartiteur rejette cette configuration à l'appel (422).

Un argument peut déclarer un `default`. Un appel sur n'importe quelle surface peut omettre cet argument, qui prend alors la valeur par défaut ; un argument sans valeur par défaut est obligatoire, et un appel qui l'omet est refusé en le nommant. La valeur par défaut est vérifiée contre le type de l'argument à l'enregistrement de la commande.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

Une commande qui renvoie un ensemble (déclaré via `output_columns` et `return_schema`) est une fonction à valeur de table. Utilisez-la dans une clause `FROM` ou un `JOIN`.

## Appeler des commandes {: #calling-commands }

Les exemples ci-dessous utilisent `label_pets` et `random_python_set`, deux commandes `python` de la démo. `random_python_set` prend des arguments primitifs et renvoie des lignes fabriquées. `label_pets` prend un argument `result_set` (une relation d'animaux) plus des arguments scalaires facultatifs, et renvoie des colonnes dérivées.

### 1. Arguments primitifs seulement {: #1-primitive-arguments-only }

Passez un littéral SQL là où une commande attend un scalaire. Provisa le lit comme PostgreSQL lit un littéral de type inconnu : par la fonction d'entrée propre au paramètre déclaré. `random_python_set('10')` lit `'10'` comme un entier, la conversion que fait `SELECT '10'::integer`. Le littéral `'5.5'` passé à un paramètre `double` devient le flottant `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

Un littéral qui ne peut pas être converti lève une erreur avec le code d'erreur de PostgreSQL :

| SQLSTATE | Signification | Exemple |
| --- | --- | --- |
| `22P02` | Syntaxe d'entrée invalide pour le type | `random_python_set('abc')` : pas un entier |
| `22003` | Valeur hors plage pour le type | `random_python_set('99999999999')` : trop grand pour `integer` |
| `22008` | Valeur de champ date/heure hors plage | une commande de date appelée avec `'2026-13-01'` |

Les valeurs qui ne sont pas des littéraux, comme une chaîne Cypher ou un `TRUE` SQL, sont vérifiées telles quelles par rapport au type déclaré.

### 2. Un argument de jeu de données {: #2-one-dataset-argument }

Un argument `result_set` accepte trois formes, qui ne lisent toutes que les colonnes déclarées de l'argument et appliquent la sécurité au niveau des lignes et les masques de colonnes du rôle appelant.

Provisa lit la relation en entier, jusqu'au plafond de lignes strict de l'appelant. Pour les rôles qui ont une limite `max_rows`, ce plafond s'applique ; pour les rôles qui n'en ont pas, la limite par défaut du serveur s'applique. Une relation qui dépasse le plafond est refusée avant l'exécution de la commande.

**Nom logique servi.** Le nom doit être `schema.table`, le nom par lequel le SQL la lit dans le modèle servi. Les noms physiques à trois parties (`source.schema.table`) sont refusés.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**Texte de requête.** Toute expression `SELECT`, `WITH` ou `VALUES` convient. La requête s'exécute par le même pipeline gouverné, sous le rôle appelant. Si aucun rôle n'est lié à l'appel, passer une requête échoue avec `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**Lignes JSON.** Passez un tableau JSON d'objets de ligne quand les données sont déjà en mémoire ou arrivent d'une source externe.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

Les trois mêmes formes fonctionnent sur GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight et MCP. Passez la valeur comme chaîne sous le nom de l'argument.

Un argument `table_ref` fonctionne différemment : il n'accepte qu'un nom `schema.table`. Provisa passe ce nom (plus un jeton émis et les détails de connexion) à l'appelable, qui va chercher lui-même les données. Passer une chaîne de requête ou un tableau JSON à un argument `table_ref` échoue avec `functions.table_ref_not_a_table`.

### Composer une requête comme argument de jeu de données {: #composing-a-query-as-a-dataset-argument }

Un appel de commande fonctionne aussi comme valeur sous forme de requête d'un argument `result_set`. La requête interne s'exécute d'abord ; ses lignes sont passées comme `result_set` matérialisé à la commande externe.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

Chaque commande passe par sa propre vérification de contrat d'E/S. Le résultat de la requête interne devient un dictionnaire `{"kind": "result_set", "columns": [...], "rows": [...]}` que la commande externe reçoit comme argument `input`.

### 3. Plusieurs arguments de jeu de données {: #3-multiple-dataset-arguments }

Quand une commande déclare plus d'un argument `result_set`, chacun arrive dans la charge utile Python sous son propre nom. La fonction les lit indépendamment et peut les joindre ou les fusionner comme elle le veut.

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

Enregistrée avec deux arguments `result_set` :

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

Appelez-la avec deux références de table, une par argument :

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

Sur GraphQL et REST, passez chaque argument par son nom :

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. Un jeu de données plus des arguments primitifs {: #4-a-dataset-plus-primitive-arguments }

Mélangez librement des arguments `result_set` et `column_value`. Provisa prépare chaque argument de genre relation en matérialisant ou en référençant la table nommée, puis passe les scalaires inchangés.

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

L'appel SQL passe la table comme premier argument et les scalaires comme littéraux typés ensuite :

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

Omettez les arguments qui ont des valeurs par défaut, et ils prennent leurs valeurs déclarées :

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. L'argument de session {: #5-the-session-argument }

Les commandes Python reçoivent un second argument à côté de la charge utile : un objet de session qui porte le contexte d'invocation. Servez-vous-en pour étiqueter les lignes de sortie avec l'identifiant de trace, vous brancher selon le rôle appelant, ou écrire des informations d'audit qui se rattachent à la trace d'invocation.

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

L'objet de session a quatre champs :

| Champ | Type | Description |
| --- | --- | --- |
| `correlation_id` | `str` | L'identifiant de trace de l'invocation. Les lignes d'audit s'y rattachent. |
| `identity` | `str` | `"definer"` ou `"invoker"` : l'identité sous laquelle s'exécute l'appel. |
| `role_id` | `str \| None` | L'identifiant du rôle appelant. |
| `token` | `str` | Un jeton de courte durée pour la session pgwire émise. |

La session est en lecture seule. Vous ne pouvez pas changer son rôle ni son jeton depuis la commande.

## Le contrat de jeu de données {: #the-dataset-contract }

Chaque argument `table_ref` ou `result_set` peut déclarer un **contrat de colonnes d'entrée** : une liste ordonnée de colonnes typées en IR dans `FunctionArgument.columns`. La commande elle-même déclare un **contrat de colonnes de sortie** dans `Function.output_columns`.

Les deux contrats sont validés de façon bruyante à chaque invocation :

- **Entrée (result_set seulement) :** après la matérialisation, Provisa valide les lignes contre les colonnes déclarées. Les champs en trop, les champs manquants et les mauvais types lèvent tous un HTTP 422.

- **Sortie :** les lignes renvoyées par la commande sont validées contre `output_columns` avant d'atteindre l'appelant.
- **Projection étroite :** quand un contrat d'entrée est déclaré, la lecture d'une table projette **uniquement ces colonnes** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`) plutôt que `SELECT *`.

### Le vocabulaire de types de l'IR {: #the-ir-type-vocabulary }

Les types des colonnes de contrat emploient les noms de types canoniques de l'IR :

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

Les alias courants se résolvent automatiquement (`varchar` → `text`, `int4` → `integer`, `jsonb` → `json`, etc.).

`return_schema` est la **projection GraphQL** de `output_columns`. La source de vérité est `output_columns` ; déclarez-la donc pour la validation et la traçabilité, et ajoutez `return_schema` pour la génération des types GraphQL.

## Écrire une commande {: #authoring-a-command }

### Fichier de configuration {: #config-file }

Cet exemple est une commande `python` ; elle ne se charge donc que là où le code hôte est autorisé (voir [Code hôte](#host-code)).

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

La variante gRPC (`enrich_grpc_set`) suit le même modèle mais précise `impl_kind: grpc` et un `binding` avec les clés `target` et `method` au lieu de `callable` :

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### Ce qu'une commande dit d'elle-même {: #command-hints }

Un appelant veut souvent savoir à quoi ressemble une commande avant de l'appeler, surtout quand cet appelant est un modèle d'IA. Vous pouvez déclarer quatre choses, chacune `true` ou `false` :

| Indication | Signification quand elle est vraie |
|---|---|
| `deterministic` | La même entrée donne la même réponse |
| `idempotent` | L'appeler deux fois ne fait rien de plus que l'appeler une fois |
| `reversible` | Ce qu'elle change peut être annulé |
| `reaches_outside` | Elle appelle un service que Provisa n'exploite pas |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

Une indication omise se lit comme non déclarée. Les indications ne font qu'informer l'appelant. Aucun droit ni aucune approbation n'en dépend. Les clients MCP reçoivent `idempotent`, `reversible` et `reaches_outside` comme annotations d'outil. En SQL, les quatre sont des colonnes de `meta.tracked_functions` et de `meta.tracked_webhooks`.

Un [agent](define-an-agent.md) appelé comme commande ne déclare jamais `deterministic`. Provisa le déduit des étapes de l'agent.

Provisa ajoute ce qu'il peut voir par lui-même. Il sait si la commande écrit et si un modèle y a été utilisé, et les appels passés donnent la durée et le coût habituels. Vous voyez les deux ensemble sur la page Commands.

### Interface d'administration {: #admin-ui }

Le formulaire de commande sous **Settings → Commands** comprend un éditeur de colonnes d'entrée par jeu de données (une ligne par colonne déclarée, avec un sélecteur de type IR) et un éditeur de colonnes de sortie. Enregistrez le formulaire pour inscrire ou mettre à jour la commande sans recharger la configuration.

## Composition en ligne {: #inline-composition }

Les commandes peuvent apparaître **à l'intérieur** d'une instruction SQL plus large, où vous les joignez, les mettez en sous-requête ou les projetez ; `SELECT * FROM fn(args)` n'en est que la forme la plus simple. L'opération d'écriture d'une source distante fait exception, car elle s'appelle seule (voir [Pourquoi elle ne peut pas être composée](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

Avant que la gouvernance, la validation ou le routage ne s'exécutent, le pipeline détecte les appels de commandes enregistrées, exécute chacun par l'exécuteur gouverné partagé (le contrat d'E/S et le modèle d'identité s'appliquent donc exactement comme pour un appel direct), et réécrit le site d'appel en une relation locale typée.

La substitution s'adapte à la taille : jusqu'à 1 000 lignes, le résultat est inséré comme liste `VALUES` typée ; au-delà de ce seuil, il est enregistré comme relation locale nommée dans le moteur.

Une instruction localisée est routée normalement. Les requêtes mono-source restent sur la source ; seules les requêtes réellement inter-sources vont au moteur de fédération.

## Opération d'écriture d'une source distante {: #a-remote-sources-write-operation }

Une source OpenAPI, GraphQL distante ou gRPC offre des opérations d'écriture. L'enregistrer comme commande la rend appelable, gouvernée et auditée depuis chaque surface. Ajouter la source n'en enregistre aucune ; vous enregistrez celles que vous voulez, une à une, comme vous enregistrez des tables.

Ce qu'une source offre :

| Type de source | Opérations offertes | Nom de l'opération |
| --- | --- | --- |
| `openapi` | Chaque opération non GET de la spécification | L'`operationId` |
| `graphql_remote` | Chaque champ du type `Mutation` distant | Le nom du champ |
| `grpc_remote` | Chaque méthode classée comme mutation | `Service.Method` |

### En enregistrer une {: #register-one }

1. Ouvrez **Model → Commands** et ajoutez une commande.
2. Choisissez la source distante. Le formulaire passe à un sélecteur d'opération, qui liste ce que la source offre.
3. Choisissez l'opération, un domaine et les rôles qui peuvent l'appeler.
4. Activez si vous le voulez **Requires approval** et choisissez la **Writes table**.

Par l'API GraphQL d'administration, `availableFunctions(sourceId, schemaName)` liste les opérations. Le nom de schéma est `openapi`, `graphql` ou `grpc_remote`, selon le type de source.

Tout le reste découle de l'opération, quoi que le formulaire envoie. Provisa écrase ces champs :

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

Chaque argument est typé `json`. Les arguments de l'opération sont ses paramètres de chemin OpenAPI (plus `body` quand l'opération prend un corps de requête), ses arguments de mutation GraphQL, ou ses champs de requête gRPC. Une opération que la source n'offre pas est refusée avec 422, `functions.operation_not_offered`.

### L'appeler {: #calling-it }

Provisa ne met pas en forme, ne type pas et ne vérifie pas l'entrée. Chaque argument va au distant tel quel, avec l'identifiant de la source, et la réponse du distant revient telle quelle. Provisa gouverne qui peut appeler, dans quel domaine, si une approbation est nécessaire, et enregistre l'appel.

Comment le distant reçoit les arguments :

- **OpenAPI.** Les paramètres de chemin remplissent le gabarit de chemin. `body` est le corps de requête JSON. Tout autre argument va dans la chaîne de requête.
- **GraphQL.** Les arguments sont envoyés comme variables typées, chacune déclarée avec le type que lui donne le schéma distant. La mutation redemande les champs scalaires et énumérés de la réponse, et ceux des objets qu'elle contient jusqu'à deux niveaux.
- **gRPC.** Les arguments deviennent le message de requête du `Service.Method`.

La réponse constitue les lignes de la commande : un objet est une ligne, une liste d'objets est ses lignes, tout le reste est une ligne `{"result": ...}`.

Sur GraphQL, la commande est un champ de mutation et sa réponse est le scalaire JSON.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

Sur les surfaces SQL (pgwire et les autres qui passent du SQL), écrivez chaque argument comme littéral JSON dans une chaîne. `'{"title": "x"}'` est un objet, `'"text"'` une chaîne, `'3'` un nombre. Un littéral qui n'est pas du JSON valide échoue avec 422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

Sur REST, envoyez en POST un objet JSON d'arguments à `/data/rest/{domain}/commands/{command}`. Un argument `json` est documenté dans la spécification générée comme n'importe quelle valeur.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### Refus {: #refusals }

Le refus du distant revient tel que le distant l'a énoncé.

| Distant | Réponse de Provisa |
| --- | --- |
| Refuse l'appel (HTTP 4xx, `errors` GraphQL, appel gRPC refusé) | 422, `functions.remote_refused`, avec `remote_status` et `answer` |
| Échoue (HTTP 5xx) | 502, `functions.remote_refused` |

Savoir si l'identifiant de la source peut effectuer l'opération revient au distant, quand l'opération est appelée. Provisa ne peut pas essayer une écriture à l'enregistrement sans l'effectuer.

### Approbation {: #approval }

Activez **Requires approval** et chaque appel est soumis au crochet d'approbation du déploiement avant de s'exécuter. Il ne s'exécute que si le crochet approuve.

- Aucun crochet configuré : 403, `functions.approval_unavailable`.
- Le crochet refuse : 403, `functions.approval_denied`, avec la raison du crochet.

Le crochet reçoit l'appelant, le rôle, le nom de la commande et ses arguments. Voir [Crochet d'approbation ABAC](security.md#abac-approval-hook). Le drapeau est stocké comme `Function.requires_approval`, et la vérification s'applique à toute commande qui le définit.

### Écrit dans la table {: #writes-table }

Choisissez dans **Writes table** la table que l'opération écrit, sous la forme `schema.table`. Ce doit être une table enregistrée de la source propre à la commande, sinon l'enregistrement est refusé avec 422, `actions.written_table_not_registered`. Le réglage est facultatif.

Après chaque appel que le distant accepte, Provisa le traite comme une écriture dans cette table. Il abandonne les réponses en cache de la table, marque périmées les vues matérialisées qui la recouvrent, émet l'événement de changement, exécute les commandes qui s'exécutent quand elle change, et recharge la table quand elle est tenue à chaud.

Quand la table est lue depuis son réplica de table entière (les réglages de l'opérateur l'y mettent, ou le moteur ne peut pas lire sa source sur place), une reconstruction du réplica est demandée après l'appel, avec la raison `write`. Les lecteurs gardent l'ancien réplica jusqu'à ce que le nouveau le remplace. Une table répliquée ligne par ligne, ou une table avec une colonne de paramètre, n'a aucun réplica entier à reconstruire.

### Pourquoi elle ne peut pas être composée {: #why-it-cannot-be-composed }

Une opération d'écriture est une action. Elle ne transforme pas de données, et une vue ou une vue matérialisée qui en contiendrait une effectuerait l'écriture à chaque lecture ou rafraîchissement. L'appel reste donc seul. `SELECT * FROM create_issue(...)` seul l'exécute, et le même appel à l'intérieur d'une instruction plus large est refusé où qu'il se trouve, que ce soit dans une jointure, une sous-requête ou une projection.

Une vue ou une vue matérialisée dont la définition en appelle une est refusée à l'enregistrement. Une définition qui ne s'analyse pas est refusée aussi tant qu'une opération d'écriture est enregistrée, puisqu'on ne peut pas montrer qu'elle n'en appelle aucune.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

Une opération de source n'est pas non plus un nœud de traçabilité. La traçabilité se lit dans le SQL des vues et des requêtes, où une commande apparaît comme un nœud, et aucune définition enregistrée ne peut appeler une opération de source.

## SQL natif sur une source relationnelle {: #native-sql-on-a-relational-source }

Une commande `source_query` sur une source relationnelle contient du SQL écrit dans le dialecte propre à cette source. Elle s'exécute directement sur la source, par la connexion que Provisa détient déjà pour elle. Le moteur de fédération ne voit jamais le texte, ni la couche sémantique. Utilisez-la quand le travail relève du SQL propre à la source, comme une écriture en plusieurs étapes ou une extension de fournisseur.

Le binding contient le texte sous `sql`. Il peut s'agir d'une instruction ou de plusieurs, séparées par des points-virgules :

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

Dans l'interface d'administration, choisissez **Native SQL (relational source)** comme implémentation, puis la source et le SQL.

### Arguments {: #arguments }

Écrivez un argument sous la forme `{{name}}`, comme le font une commande de pipeline et une commande d'instruction. Chaque appel convertit la valeur vers le type déclaré de l'argument et l'envoie à la base comme paramètre lié. Une valeur n'est jamais écrite dans le texte SQL, si bien que `it's; DROP TABLE public.orders; --` est stocké comme cette chaîne. Vous pouvez employer un argument autant de fois que vous voulez ; chaque occurrence lie la même valeur.

### Une transaction {: #one-transaction }

Les instructions s'exécutent dans l'ordre, dans une transaction sur la source. Si une instruction échoue, aucune n'est validée. Quand toutes réussissent, toutes sont validées. L'appel répond avec les lignes de la dernière instruction, vérifiées contre les colonnes de sortie déclarées de la commande comme pour toute commande. Une commande qui ne déclare aucune colonne de sortie (`output_columns: []`) ne répond rien.

La commande ouvre et valide sa propre transaction. Un `BEGIN` ou un `COMMIT` qu'un client envoie autour de l'appel ne fait rien, comme pour toute commande. Un appel atteint une seule source.

### Genre et table écrite {: #kind-and-written-table }

Provisa n'analyse pas le SQL natif pour décider de ce qu'il fait. La commande est une requête ou une mutation parce que vous la déclarez ainsi, et la table qu'elle écrit est celle que vous nommez dans `writes_table`. Après un appel à une commande qui en nomme une, Provisa traite l'appel comme une écriture dans cette table, comme il le fait pour l'[opération d'écriture d'une source distante](#writes-table). Les réponses en cache de la table sont abandonnées et les vues matérialisées qui la recouvrent sont marquées périmées.

### Une requête lit et une mutation écrit {: #a-query-reads-and-a-mutation-writes }

Une commande déclarée comme requête s'exécute dans une transaction en lecture seule, de sorte que la base elle-même l'empêche d'écrire. Si son texte contient un `INSERT`, un `UPDATE`, un `DELETE` ou toute autre écriture, PostgreSQL la refuse avec `read_only_sql_transaction` (SQLSTATE 25006). L'appel échoue avec cette erreur et rien n'est validé. Le réglage en lecture seule prend fin avec la transaction, donc l'appel suivant sur la même connexion démarre en lecture-écriture. Une commande déclarée comme mutation s'exécute en lecture-écriture.

### Une commande qui écrit s'appelle seule {: #a-writing-command-is-called-on-its-own }

Une commande SQL native déclarée comme mutation ne peut pas être composée dans une instruction SQL plus large, comme une jointure ou une sous-requête, ni dans la définition d'une vue ou d'une vue matérialisée. Elle écrirait chaque fois que l'instruction est lue ou que la vue est rafraîchie ; Provisa refuse donc l'instruction ou la définition et nomme la commande. Appelez-la seule, comme dans `SELECT * FROM add_pair(10, 11, 'north')`. Une commande SQL native déclarée comme requête peut toujours être composée.

### Gouvernance {: #governance }

L'appel est gouverné comme l'est l'appel d'une procédure stockée. Le rôle doit détenir `command_execution`, se voir attribuer la commande et atteindre son domaine. Avec **Requires approval** activé, le crochet d'approbation du déploiement décide de chaque appel. Provisa ne vérifie pas les instructions une à une.

### Ce qui est refusé à l'enregistrement {: #what-is-refused-when-you-save-it }

Le texte est découpé en instructions par le tokenizer propre au dialecte de la source. Un point-virgule dans une chaîne entre guillemets, un corps entre dollars ou un commentaire ne termine pas une instruction. Une commande est refusée avec 422, `actions.native_sql_invalid`, quand :

| Le texte | Pourquoi |
| --- | --- |
| Nomme `{{x}}` alors que la commande ne déclare aucun argument `x` | Chaque nom doit être un argument |
| Ne nomme jamais un argument déclaré | Chaque argument doit être utilisé |
| Contient `{{x}}` dans une chaîne entre guillemets | Il ne pourrait être rempli qu'en écrivant la valeur dans le texte |
| Contient un paramètre de pilote tel que `$1` | Écrivez l'argument sous la forme `{{name}}` |
| A une instruction qui commence par `BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` ou `ABORT` | La commande exécute sa propre transaction |
| Ne peut pas être lu par le tokenizer, comme une chaîne non terminée | Il ne peut pas être découpé en instructions |
| Est sur une source qui n'est pas relationnelle | Le SQL natif s'exécute sur une source relationnelle |
| Est sur un type de source relationnelle sur lequel les commandes SQL natives ne s'exécutent pas encore | Le message nomme le type |

Les commandes SQL natives s'exécutent sur les sources PostgreSQL.

## Commandes et traçabilité {: #commands-and-lineage }

Comme chaque commande déclare ses colonnes d'entrée et de sortie, la traçabilité au niveau des colonnes **se referme à travers la frontière opaque de la commande**. Le moteur de traçabilité applique une fermeture par contamination : chaque colonne de sortie déclarée dérive de chaque colonne d'entrée déclarée.

La largeur de votre contrat d'entrée fixe la précision de cette fermeture. Une entrée étroite, qui ne contient que les colonnes dont la commande a besoin, produit un cône de traçabilité serré et lisible. Déclarer chaque colonne de la relation source fait converger largement vers chaque sortie. C'est toujours correct, puisqu'aucune traçabilité n'est perdue, mais cela brouille la traçabilité.

En règle générale, passez la projection minimale dont la commande a besoin, et ne renvoyez que des colonnes dérivées. Les entrées renvoyées telles quelles élargissent le cône de contamination ; laissez-les de côté.

Voir [Traçabilité](lineage.md) pour la façon dont les nœuds de commande apparaissent dans le DAG et pour les lire.

## Liste d'autorisation de sortie {: #egress-allowlist }

Les commandes `http` et `grpc` appellent des points de terminaison externes. Chaque hôte cible doit figurer dans le `udf_egress_allowlist` du déploiement. Le bouclage (`localhost`, `127.0.0.1`, `::1`) est toujours permis. Sans liste d'autorisation, toute sortie externe est refusée avec un HTTP 403, sans valeur par défaut silencieuse.

## Code hôte {: #host-code }

Une commande `python` appelle un `module:attr` dans le processus du serveur, et une commande `script` exécute un sous-processus sur l'hôte du serveur. L'une comme l'autre s'exécute avec tout ce que le serveur peut atteindre : sa mémoire, ses identifiants, ses fichiers et son réseau. Un code malveillant, bogué ou glouton peut tout lire, affamer le serveur ou le faire tomber. L'entrée de modèle de la commande ne contient qu'une référence au code (`module:attr`, ou le chemin du script), de sorte que le code lui-même ne voyage pas avec le modèle quand celui-ci est promu vers un autre environnement.

Le réglage de déploiement `commands.allow_host_code` régit les deux genres. Il est désactivé par défaut. Tant qu'il l'est :

- enregistrer une commande de l'un ou l'autre genre est refusé, que ce soit depuis l'API d'administration ou depuis un fichier de configuration ;
- mettre à jour une commande vers l'un ou l'autre genre est refusé ;
- appeler une commande existante de l'un ou l'autre genre est refusé, avec un HTTP 403 et le code `functions.host_code_refused`.

Seul l'opérateur peut le définir. Il se trouve sur la page des paramètres de déploiement sous Security, et peut aussi être défini dans le fichier de configuration ou l'environnement :

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

Les [sources de code](code-sources.md) sont l'alternative gouvernée : leur code s'exécute dans un bac à sable, est épinglé à une version et est promu avec le modèle.

### Bac à sable d'une source de code et python en processus {: #code-source-sandbox-vs-python-in-process }

Un worker de source de code s'exécute sous le bac à sable de processus du système d'exploitation. Sous macOS, `sandbox-exec` applique un profil qui refuse tout et ne permet que les lectures depuis des répertoires déclarés et l'accès réseau par le proxy de sortie. Sous Linux, Landlock restreint l'accès au système de fichiers et un filtre seccomp bloque la création de nouveaux sockets sauf TCP. Dans les deux cas, un worker ne peut pas lire de fichiers arbitraires, écrire dans le système de fichiers, ni joindre une adresse en dehors de la liste d'autorisation du proxy de sortie.

Une commande `python` (`impl_kind: python`) fonctionne différemment. Elle s'exécute en processus sur le serveur, sans worker ni bac à sable. Elle a le même accès que le processus du serveur lui-même. N'employez des commandes `python` que si vous contrôlez l'appelable et lui faites confiance. Les sources de code sont le bon choix pour du code fourni par un utilisateur ou tout code que vous voulez mettre en bac à sable, versionner et promouvoir avec le modèle.

## Traçage des invocations {: #invocation-tracing }

Chaque invocation émet une trace, quel que soit le résultat. La trace contient le nom de la commande, le genre de transport, le modèle d'identité (DEFINER ou INVOKER), les références de relation d'entrée, l'identifiant de rôle et la cardinalité de sortie. Le répartiteur l'émet, donc aucun `impl_kind` ne peut s'y soustraire.

## Ouverture dans les explorateurs {: #opening-in-the-explorers }

Quand vous suivez le lien Cypher ou SPARQL d'une commande depuis la page Commands ou depuis la liste de commandes d'une table, la requête s'exécute aussitôt. Vous voyez les résultats immédiatement, sans étape Run supplémentaire.

Une commande de mutation s'ouvre dans l'explorateur Cypher sans s'exécuter. L'explorateur la garde non exécutée parce que l'exécuter immédiatement effectuerait l'écriture. Renseignez les paramètres éventuels, puis exécutez-la délibérément.

## Déclarations de source de code {: #code-source-declarations }

Les exports d'une source de code deviennent des commandes et des tables par des balises dans leurs commentaires de documentation. Un export balisé `@command` est une mutation ; `@query` est une lecture.

En Node.js, les balises sont des lignes de commentaire JSDoc au-dessus de la fonction :

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

En Python, Go et Rust, les balises sont des lignes à l'intérieur de la docstring ou du commentaire de documentation :

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

Une balise non reconnue est une erreur à la lecture du bundle. La source est refusée et chaque balise inconnue est listée par son nom. Les balises JSDoc standard (`@param`, `@returns`, etc.) sont acceptées à côté de celles de Provisa dans les sources Node.js ; Python, Go et Rust n'acceptent que celles de Provisa.

La description que vous écrivez dans la docstring ou le commentaire JSDoc devient la description de la commande dans l'interface et dans la documentation d'API générée.

## CLI : provisa metadata export {: #cli-provisa-metadata-export }

`provisa metadata export` est une tâche de niveau shell qui s'exécute hors du chemin RPC gouverné. Elle déclenche la publication de métadonnées à la demande du serveur en marche en envoyant un POST à `/admin/syncing/publish`, la publication qu'exécute **Publish now** sur la page Context Sync, vers chaque entrée dont la direction comprend Export.

Servez-vous-en pour piloter des exports planifiés depuis cron ou la CI quand la planification `reconcile_cron` configurée n'est pas assez fine :

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

Sortie 0 = publication complète. Sortie 1 = publication partielle ou échec de connexion.

Pour la référence complète des options, les modes d'authentification, le nommage d'hôte multi-locataire et un exemple cron, voir [Export de métadonnées : depuis la ligne de commande](metadata-export.md#from-the-command-line).

Les commandes apparaissent dans la projection git de chaque environnement. Voir [Environnements](environments.md) pour la façon dont une commande et ses affectations de balises survivent à la fusion et au pull.

## Créer des liaisons de commande pour une bibliothèque que vous utilisez déjà {: #creating-command-bindings-for-a-library-you-already-use }

### Ce qu'est une liaison de commande {: #what-a-command-binding-is }

Une liaison de commande est le nom qu'une commande ou une fonction emploie dans un langage donné. Chaque commande reçoit une liaison par défaut générée dans chaque surface que Provisa expose : SQL, Cypher, GraphQL, REST, MCP, SPARQL et les autres. Renommez une liaison dans un langage, ou excluez entièrement la commande d'un langage, et vous faites une déclaration explicite. Omettez un langage de la déclaration, et la commande y apparaît sous son nom généré.

SPARQL appelle une commande par une clause `SERVICE` qui nomme sa liaison SPARQL :

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

Chaque triplet donne à un argument une valeur littérale, et un argument qui a une valeur par défaut peut être omis. Chaque colonne de sortie que la commande déclare lie la variable de son nom, et un null laisse cette variable non liée. Une commande qui modifie des données, ou qui ne déclare aucune colonne de sortie, est refusée, tout comme n'importe quel autre service.

SQL est le seul langage que vous ne pouvez pas exclure. Toutes les autres surfaces se compilent en SQL, donc une commande ciblée uniquement vers Cypher a quand même une liaison SQL.

Une variante qui renvoie une forme de résultat différente est sa propre commande. Quand `apoc.text.join` d'APOC renvoie une simple chaîne alors que votre commande générale `text_join` renvoie un ensemble de lignes, ce sont deux commandes avec deux implémentations. Produire des résultats dans la forme qu'attend l'appelant relève du développeur de la commande. Une liaison de commande est un nom. Les arguments, la gouvernance et les droits sont déclarés une fois sur la commande, et chaque liaison les partage.

Un terme à ne pas confondre : une liaison de terme rattache un terme d'ontologie à une colonne, visible dans l'onglet **Bound columns** de la colonne. C'est un autre mécanisme. Écrivez toujours « liaison de commande » en entier.

### Un gabarit pour le résultat {: #a-template-for-the-result }

La liaison MCP d'une commande peut nommer un gabarit : un fichier HTML dans lequel le résultat de la commande est affiché, avec les colonnes de sortie dont il a besoin. Définissez-le dans l'onglet Bindings de la commande, ou dans le fichier de configuration :

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

L'enregistrement est refusé, en nommant la colonne, quand la commande ne renvoie pas une colonne dont le gabarit a besoin. Une colonne qui a un alias est demandée par son alias, le nom que portent les lignes.

Un client qui prend en charge MCP Apps ouvre le gabarit avec les lignes que l'appelant peut lire, et le chat de Provisa aussi. Chaque client reçoit également ces lignes sous forme de tableau dans la réponse de l'outil. Une commande avec un gabarit figure comme outil dans la liste courte des outils aussi bien que dans la liste complète.

Le gabarit montre ce que la commande a renvoyé. Ses scripts et ses styles doivent se trouver dans le fichier : la page est servie avec une politique de contenu qui bloque toute adresse extérieure, et une requête qu'elle adresse au client est refusée.

### Quel travail cela représente-t-il ? {: #how-much-work-is-it }

Cela dépend de l'endroit où la bibliothèque s'exécute.

| Bibliothèque | Genre de commande | Effort |
| --- | --- | --- |
| Une expression scalaire SQL pure | Gabarit d'expression SQL | Quelques minutes |
| Une bibliothèque Python | Commande `python` | Faible |
| Tout ce qui s'appelle en ligne de commande | Commande `script` | Faible |
| Un service existant dans un autre langage | Commande `http` ou `grpc` | Modéré ; vous exploitez le service |
| Un plugin lié à un autre environnement d'exécution (p. ex. une extension Neo4j en Java) | Enregistrez ce système comme source Provisa et interrogez-le sur place | Variable |

Un exemple détaillé par ligne.

**Gabarit d'expression SQL.** `apoc.text.join(list, sep)` d'APOC joint une liste en chaîne. L'équivalent SQL est `array_to_string`. Déclarez-le comme fonction avec un gabarit d'expression SQL, donnez à la liaison de commande Cypher son nom APOC, et laissez le transpileur faire le reste :

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

Le transpileur réécrit `{list}` et `{sep}` dans le dialecte de chaque moteur à l'enregistrement de la fonction. Un gabarit cassé échoue quand vous l'enregistrez.

**Bibliothèque Python.** Supposons que vous vouliez rendre `langdetect` accessible comme fonction gouvernée. Pointez une commande `python` vers un appelable de votre base de code :

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

Les commandes `python` s'exécutent en processus sur l'hôte du serveur. L'opérateur doit d'abord activer le code hôte (voir [Code hôte](#host-code)).

**Commande script.** `pdfinfo` est un outil en ligne de commande. Une commande `script` l'enveloppe :

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

Comme `python`, les commandes `script` exigent le réglage `allow_host_code` de l'opérateur.

**Service HTTP ou gRPC.** Un modèle de score de sentiment se trouve derrière un point de terminaison HTTP. Enregistrez-le comme commande `http` et ajoutez son hôte à la liste d'autorisation de sortie :

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**Un autre environnement d'exécution.** Quand une procédure est embarquée dans un autre système, comme un parcours de graphe écrit en extension Neo4j en Java, le chemin direct consiste à enregistrer ce système comme source Provisa et à l'interroger sur place. Provisa fédère les résultats avec le reste de votre modèle sans copier de données.

### Gouvernance {: #governance_1 }

Chaque commande s'exécute sous ses propres droits. L'appelant doit détenir des droits sur le domaine et sur la commande. Une fonction déclarée comme gabarit d'expression SQL est différente : elle s'exécute à l'intérieur de la requête gouvernée plutôt que comme appel séparé, et porte exactement la même sécurité au niveau des lignes que le reste de l'instruction. Dans les deux cas, une bibliothèque tierce qui appelle une fonction émulée ne lit jamais de lignes que le rôle de l'appelant ne peut pas voir.

### L'ensemble APOC que Provisa livre {: #the-apoc-set-provisa-ships }

Les outils Cypher et les cadres d'agents appellent APOC avant d'écrire du Cypher. L'intégration Neo4j de LangChain, par exemple, lit le schéma du graphe avec `apoc.meta.data`. Provisa livre les appels APOC que ces outils font comme déclarations de commande sur ce même mécanisme, dans `provisa/core/apoc_commands.yaml`. Chacun est lié en Cypher à son nom APOC, offert en SQL sous son propre nom, et exclu de GraphQL, REST, MCP et SPARQL.

| Genre | Noms APOC | Comment il s'exécute |
| --- | --- | --- |
| Introspection | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | Une commande `builtin`, répondue depuis la carte des étiquettes du rôle agissant |
| Fonctions | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf` ; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten` ; `apoc.map.fromLists` ; `apoc.date.currentTimestamp` ; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | Une fonction `sql_expression`, poussée vers la source avec la requête |
| Parcours | `apoc.path.expand`, `apoc.path.subgraphNodes` | Compilés vers le motif de longueur variable qu'ils parcourent, le même SQL récursif |
| Chemins | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | Une commande `builtin`, qui lit les relations une étape à la fois sous le rôle agissant |
| Nœuds et relations virtuels | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Partie du langage Cypher, compilée dans le SQL de l'instruction |

Une commande `builtin` exécute du code livré avec Provisa, nommé dans son binding :

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

Un argument peut déclarer une valeur par défaut, de sorte qu'un appel peut l'omettre : `apoc.meta.data()` sans argument prend sa configuration par défaut, comme l'appellent les anciennes versions de LangChain.

Une commande appelée à l'intérieur d'une instruction Cypher plus large nomme les colonnes qu'elle produit, et le reste de l'instruction les lit. Voici l'instruction que LangChain envoie :

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

C'est le modèle de gouvernance qui filtre. Un rôle qui peut lire `Employees` mais pas `Payroll` voit `Employees` et ses relations dans le résultat. `Payroll` est absent, et le Cypher que LangChain génère ensuite ne peut pas le référencer. Les décomptes de la réponse sont nuls, car une lecture de schéma ne balaie jamais les données.

Les procédures de chemin prennent un nœud de départ que l'instruction a apparié avec une étiquette, une étiquette où le parcours se termine et une profondeur bornée. Un type de relation est parcouru vers l'avant (`TYPE>`), vers l'arrière (`<TYPE`), ou dans les deux sens quand le parcours se termine sur l'étiquette propre au départ :

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

Un nœud ou une relation virtuels n'existent que dans la réponse de l'instruction qui les crée. Servez-vous-en pour tracer un chemin comme une seule arête :

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

Rien n'est écrit, ni dans le modèle ni dans la session de graphe : l'instruction n'a donc besoin d'aucun droit d'écriture. Les propriétés que vous donnez sont les valeurs que lit votre rôle, masques appliqués. Les extrémités peuvent être des nœuds du modèle, des nœuds de votre session de graphe ou d'autres nœuds virtuels. La page Graph trace un élément virtuel comme n'importe quel autre, et son détail dit qu'il est virtuel.

| Nom | Arguments | Formes |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | Fonction, et procédure qui produit `node` |
| `apoc.create.vNodes` | `labels`, une liste de `props` | Procédure qui produit un `node` pour chaque map |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | Fonction, et procédure qui produit `rel` |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | Fonction : une copie virtuelle d'un nœud avec les propriétés que vous nommez |
| `apoc.path.elements` | `path` | Fonction : les nœuds et les relations du chemin dans une seule liste, dans l'ordre |

Chaque élément virtuel a son propre identifiant, un nombre négatif qu'aucun nœud ni aucune relation stockés ne portent. Deux éléments de même type, mêmes extrémités et mêmes propriétés sont le même élément. Dans Neo4j, chaque appel en crée un nouveau, et `apoc.create.virtual.fromNode` garde l'identifiant du nœud qu'il copie.

Une fonction à espace de noms à laquelle aucune fonction n'est liée, comme `apoc.util.sleep`, est refusée. Les procédures qui agissent en dehors du modèle sont listées sur la page de conformité Cypher avec leurs solutions de rechange. Ce sont le reste de `apoc.create.*`, qui pose des labels et stocke des nœuds, `apoc.periodic.iterate` et `apoc.load.*`.
