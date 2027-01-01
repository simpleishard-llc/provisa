# Serveur pgwire de Provisa {: #provisa-pgwire-server }

Provisa expose un point de terminaison du protocole filaire PostgreSQL (pgwire). Tout outil qui parle le protocole client PostgreSQL, comme psycopg2, asyncpg, DBeaver, Tableau ou JDBC, peut se connecter et interroger les données Provisa par le même pipeline de gouvernance que celui de l'API HTTP.

Les requêtes traversent l'ensemble du pipeline de gouvernance : application de la sécurité au niveau des lignes, règles de masquage, garde-fous de relation, vérifications d'accès au domaine. L'interface pgwire n'est pas un moyen de contournement.

---

## Détails de connexion {: #connection-details }

Le serveur démarre lorsque `PROVISA_PGWIRE_PORT` est défini avec un entier non nul. Il est désactivé par défaut.

```yaml
Host: 0.0.0.0  (all interfaces)
Port: $PROVISA_PGWIRE_PORT
```

**TLS.** Définissez `PROVISA_PGWIRE_CERT` et `PROVISA_PGWIRE_KEY` avec les chemins d'un certificat et d'une clé PEM. Lorsque les deux sont présents, le serveur enveloppe les connexions entrantes dans TLS. En leur absence, TLS est désactivé et le serveur répond `N` aux demandes de négociation SSL.

**Version de serveur signalée.** Les clients voient `14.0.provisa`. Les outils qui conditionnent des fonctionnalités au numéro de version peuvent se comporter comme s'ils étaient connectés à PostgreSQL 14.

---

## Authentification {: #authentication }

Le paquet de démarrage transporte un nom d'utilisateur et un unique champ secret, sans aucun schéma indiquant ce qu'est ce secret. Provisa tranche à partir du secret lui-même : un client n'a donc besoin d'aucune configuration au-delà de `user` et `password` :

| Le secret est | Reconnu à | Se résout en |
| --------------- | --------------- | ------------- |
| Un jeton d'accès personnel | son préfixe `provisa_pat_` | le propriétaire et le rôle du jeton |
| Un jeton bearer OIDC / du fournisseur | au fait que le fournisseur configuré est un fournisseur de jetons | l'identité affirmée par le jeton |
| Un mot de passe | tout le reste | le compte dans le fournisseur configuré (`basic` ou `simple`) |

La décision est prise une seule fois. Une credential refusée par le validateur retenu n'est pas réessayée auprès d'un autre : un refus ne devient donc pas une seconde tentative.

Le mode trust (`provider: none`, ou middleware d'authentification inactif) fait exception : le nom d'utilisateur sert directement de `role_id` et le secret est ignoré. Ne l'utilisez pas sur une connexion non chiffrée.

**SCRAM-SHA-256.** Avec `provider: basic` et `auth.scram: true`, le serveur annonce SASL (code d'authentification 10) avec `SCRAM-SHA-256`, et le mot de passe est prouvé plutôt qu'envoyé. `SCRAM-SHA-256-PLUS` n'est pas proposé. Un utilisateur dont le vérificateur n'a pas encore été écrit — les vérificateurs ne peuvent pas être dérivés d'empreintes bcrypt — reçoit un échange factice, afin que le réseau ne révèle pas qui a migré ; cet utilisateur s'authentifie par mot de passe en clair sur TLS jusqu'à ce que sa prochaine saisie de mot de passe en écrive un. Avec `auth.scram` désactivé, le serveur utilise le type d'authentification PG 3 (mot de passe en texte clair). MD5 n'est pris en charge dans aucun des deux cas.

**Certificats client.** Définissez `PROVISA_MTLS_CLIENT_CA` et le serveur vérifie un certificat client pendant le handshake, avant d'examiner la moindre credential. Avec `PROVISA_MTLS_BIND_PRINCIPAL`, le common name du certificat doit être égal au `user` sous lequel la connexion s'authentifie ensuite. Voir [Configuration](configuration.md#mutual-tls).

**Les tentatives échouées sont comptées.** Cinq échecs en cinq minutes verrouillent le compte pendant quinze minutes. Le compteur est partagé avec HTTP et Bolt : un verrouillage obtenu sur une surface vaut sur toutes.

**Choisir une organisation.** Sur un déploiement multi-organisations, connectez-vous à `<org>.<your-domain>` et pgwire lit l'organisation depuis le nom d'hôte du ClientHello TLS, comme HTTP la lit depuis l'en-tête `Host`. Le nom d'hôte demande une organisation ; il ne l'accorde pas, et un principal qui n'y est pas membre est refusé. Une connexion par adresse IP ne demande aucune organisation.

---

## Ce qui fonctionne {: #what-works }

### SELECT

Toutes les instructions SELECT traversent le pipeline de gouvernance (`_pipeline.py`). Le pipeline :

1. Réécrit le SQL sémantique en SQL physique (`rewrite_semantic_to_physical`)
2. Applique la gouvernance (sécurité au niveau des lignes, masquage, accès au domaine)
3. Valide par rapport au schéma enregistré
4. Route vers Trino ou vers le pool direct de la source

Les requêtes simples multi-instructions sont prises en charge. Les instructions séparées par des points-virgules sont découpées et exécutées dans l'ordre.

Les requêtes paramétrées (`$1`, `$2`, ...) sont prises en charge à la fois en mode requête simple et en mode requête étendue (Bind/Execute). Les valeurs restent liées jusqu'au moteur ou à la source (voir [Mises en garde et contraintes](#caveats-and-constraints)).

`SELECT * FROM fn(args)` et `SELECT fn(args)` — où `fn` désigne une fonction suivie et enregistrée — sont interceptés avant le pipeline de gouvernance et routés via l'unique exécuteur gouverné (`invoke_tracked_function`). Le résultat est un ensemble de lignes typé identique à celui que renvoie toute autre surface pour cette commande. L'affectation de la commande (`visible_to`), le droit `write` pour une mutation et les règles de gouvernance sont appliqués à l'intérieur de l'exécuteur.

### Curseurs (DECLARE / FETCH / MOVE / CLOSE) {: #cursors-declare-fetch-move-close }

Provisa gère la syntaxe textuelle des curseurs SQL sur le protocole de requête simple. Les clients qui envoient `DECLARE`/`FETCH`/`MOVE`/`CLOSE` comme de simples instructions SQL obtiennent un vrai streaming côté serveur, sans erreur de protocole ni résultat complet mis en mémoire côté client.

**C'est distinct du streaming par portails.** Le protocole de requête étendue — Bind/Execute avec un champ de limite de lignes — est un mécanisme différent du protocole filaire. asyncpg et la plupart des pilotes PostgreSQL modernes l'utilisent automatiquement, sans SQL de curseur. Si votre pilote utilise déjà des portails, vous n'avez pas besoin de cette syntaxe. `DECLARE CURSOR` sert aux clients qui envoient littéralement du SQL de curseur : les curseurs nommés/côté serveur de psycopg2 (`conn.cursor(name="...")`), certains outils BI et quelques anciens pilotes JDBC.

**DECLARE**

```sql
DECLARE c1 CURSOR FOR SELECT id, amount FROM orders WHERE region = 'us-west';
DECLARE c2 SCROLL CURSOR FOR SELECT * FROM events ORDER BY ts;
DECLARE "CaseSensitive" NO SCROLL CURSOR FOR SELECT * FROM large_table;
```

Le SELECT interne passe par le pipeline gouverné normal de Provisa, avec la même application de la RLS, le même masquage et les mêmes contrôles d'accès par domaine que tout SELECT autonome. Déclarer un curseur ne contourne pas la gouvernance.

Le mot-clé `SCROLL` contrôle à la fois la navigation autorisée et la mémoire qu'utilise le curseur :

| Déclaration | Navigation arrière | Coût mémoire |
|---|---|---|
| `DECLARE c CURSOR FOR ...` (par défaut) | Non autorisée | Limité à un lot de FETCH |
| `DECLARE c NO SCROLL CURSOR FOR ...` | Non autorisée | Limité à un lot de FETCH |
| `DECLARE c SCROLL CURSOR FOR ...` | Autorisée | Résultat complet mis en tampon dans la mémoire Python |

Lorsque ni `SCROLL` ni `NO SCROLL` n'est écrit, la valeur par défaut est `NO SCROLL`, comme la valeur par défaut de PostgreSQL. Un curseur `NO SCROLL` retire de son tampon interne les lignes consommées après chaque pas en avant, de sorte qu'un parcours `FETCH FORWARD` d'un grand résultat ne garde jamais plus d'environ un lot en mémoire Python à la fois. Un curseur `SCROLL` conserve chaque ligne qu'il a jamais récupérée. C'est le prix de la prise en charge de `FETCH BACKWARD`, `ABSOLUTE`, `FIRST` et `LAST`. Avant de déclarer un curseur `SCROLL` sur un grand résultat, prévoyez la taille complète du résultat en tas Python.

Redéclarer un nom de curseur déjà ouvert ferme d'abord le curseur précédent. `WITH HOLD` et `WITHOUT HOLD` sont acceptés dans la syntaxe ; voir la durée de vie du curseur ci-dessous.

**FETCH et MOVE**

```sql
FETCH 100 FROM c1            -- next 100 rows
FETCH FORWARD 100 FROM c1    -- same
FETCH ALL FROM c1            -- all remaining rows
FETCH BACKWARD 10 FROM c1    -- previous 10 rows (SCROLL cursors only)
FETCH ABSOLUTE 50 FROM c1    -- the row at absolute position 50 (SCROLL cursors only)
FETCH RELATIVE -5 FROM c1    -- 5 positions back (SCROLL cursors only)
FETCH FIRST FROM c1          -- row 1 (SCROLL cursors only)
FETCH LAST FROM c1           -- the final row (SCROLL cursors only)
MOVE 100 FROM c1             -- advance position without returning rows
```

`FETCH` renvoie des lignes et envoie l'étiquette de commande `FETCH <n>`, où `n` est le nombre réellement renvoyé, qui peut être inférieur à celui demandé quand le curseur atteint la fin. `MOVE` avance la position sans renvoyer de lignes et envoie `MOVE <n>`.

`FROM` et `IN` sont interchangeables pour introduire le nom du curseur. Les noms de curseur sans guillemets sont mis en minuscules ; les noms entre guillemets (`"CaseSensitive"`) conservent leur casse.

La navigation arrière (`BACKWARD`, `ABSOLUTE`, `FIRST`, `LAST`, `RELATIVE` négatif) sur un curseur `NO SCROLL` renvoie SQLSTATE 55000 (`object_not_in_prerequisite_state`), comme le refus de PostgreSQL lui-même. Un FETCH ou MOVE nommant un curseur jamais déclaré renvoie SQLSTATE 34000 (`invalid_cursor_name`).

**CLOSE**

```sql
CLOSE c1;    -- release one cursor and free its result stream
CLOSE ALL;   -- release every open cursor on this connection
```

`CLOSE` libère le flux de résultats sous-jacent et retire le curseur de la session. Se déconnecter sans émettre `CLOSE` est sûr : `ProvisaSession.close()` libère automatiquement tous les curseurs encore ouverts à la déconnexion.

**Durée de vie d'un curseur.** Le serveur pgwire de Provisa n'a pas de machine à états de transaction (`ProvisaSession.in_transaction()` renvoie toujours `False`). Chaque curseur se comporte donc comme s'il était déclaré `WITH HOLD` : il vit autant que la connexion, et `COMMIT` ne le termine pas. Les mots-clés `WITH HOLD` et `WITHOUT HOLD` sont acceptés et ignorés, puisqu'il n'y a pas de cycle de vie de curseur par transaction à appliquer.

### Définitions (CREATE, ALTER, DROP) {: #definitions-create-alter-drop }

Rien n'est défini via pgwire. Une instruction qui crée, modifie ou supprime un objet (`CREATE TABLE`, `CREATE TABLE … AS SELECT`, `CREATE VIEW`, `ALTER`, `DROP`, un index, une séquence ou un schéma) est refusée avec SQLSTATE 0A000, quoi que détienne le rôle ; l'exception est la table temporaire propre à une session (voir [Tables temporaires](#temporary-tables)). Une table ou une vue est un objet du modèle : créez-la dans le modèle (pages d'administration, API d'administration ou configuration), ou créez-la dans la source de données et admettez-la dans le modèle. `TRUNCATE` ne définit rien : c'est une écriture de données (voir [Écritures de données](#data-writes-insert-update-delete-merge-copy-from-stdin)).

Le refus est fait une fois, dans le pipeline que traverse chaque surface SQL, de sorte que SQL sur HTTP, Flight et MCP refusent les mêmes instructions avec le même message.

### Tables temporaires {: #temporary-tables }

Une session peut créer, écrire, lire et supprimer ses propres tables temporaires :

```sql
CREATE TEMP TABLE busy AS SELECT customer_id, COUNT(*) AS n FROM sales.orders GROUP BY customer_id;
INSERT INTO busy VALUES (0, 0);
UPDATE busy SET n = n + 1 WHERE customer_id = 0;
DELETE FROM busy WHERE n < 5;
SELECT c.name, b.n FROM sales.customers c JOIN busy b ON b.customer_id = c.id;
DROP TABLE busy;
```

- **Créer** avec `CREATE TEMP TABLE name (column type, ...)` ou `CREATE TEMP TABLE name AS SELECT ...`. Le nom ne prend pas de schéma. Un `SELECT` à partir duquel elle est créée est une lecture comme une autre : les règles de lignes, les masques, les données factices et la limite de lignes du rôle s'appliquent aux lignes qu'il prend.
- **Types de colonnes** : `smallint`, `integer`, `bigint`, `real`, `double precision`, `boolean`, `date`, `timestamp`, `text`, `varchar` et `DECIMAL(precision, scale)`. Un décimal conserve sa précision et son échelle. Tout autre type est refusé, en nommant la colonne et le type : une valeur n'est jamais stockée sous un autre type que le sien. Une colonne créée à partir d'un `SELECT` prend le type de ses valeurs ; une colonne sans valeur permettant d'en déduire le type est refusée, appliquez donc un `CAST` dans le `SELECT`.
- **Limite de lignes.** Les lignes que prend un `CREATE ... AS SELECT` ou un `INSERT ... SELECT` sont lues comme le rôle lit toute chose, donc la limite de lignes du rôle s'applique. Une table temporaire remplie à partir d'une lecture que la limite a tronquée porte le même avertissement d'instruction que toute lecture tronquée (`statement.rows_cut`), avec la limite.
- **Écrire** avec `INSERT ... VALUES`, `INSERT ... SELECT`, `UPDATE` et `DELETE`, sans `RETURNING` et sans `FROM`. Une écriture dans une table temporaire n'est pas une mutation : elle n'atteint aucune source ni aucune donnée de l'environnement, elle fonctionne donc quel que soit le traitement des mutations de l'environnement et n'a besoin d'aucun droit d'écriture.
- **Lire** par son nom, seule ou jointe à des tables du modèle. Le moteur calcule la lecture.
- **Durée de vie.** Une table temporaire n'est pas un objet du modèle, aucune autre session ne la voit, et elle se termine avec la session. Sur pgwire, une session est la connexion. Sur une surface sans connexion propre (SQL sur HTTP, Flight, MCP), une session est une requête, donc une table temporaire vit pour les instructions envoyées ensemble dans cette requête.
- **Stockage.** Les lignes sont conservées dans un schéma propre à la session dans le magasin du moteur et supprimées à la fin de la session. Un `INSERT`, `UPDATE` ou `DELETE` réécrit toute la table via le moteur, donc une table temporaire convient aux données de travail. Évitez-la pour une grande table écrite ligne par ligne. Un processus qui s'arrête sans terminer ses sessions laisse leurs schémas dans le magasin ; ils sont supprimés lorsque l'environnement est retiré.

Les mêmes instructions fonctionnent sur chaque surface SQL : elles sont traitées dans le pipeline que toutes partagent.

### Écritures de données (INSERT, UPDATE, DELETE, MERGE, COPY FROM STDIN) {: #data-writes-insert-update-delete-merge-copy-from-stdin }

Les lignes d'une table enregistrée existante s'écrivent par pgwire comme sur toute autre surface SQL, via l'unique admission des écritures (`provisa/compiler/write_admission.py`) :

1. **Le droit.** Le rôle détient `write`.
2. **L'autorisation.** Le rôle détient une restriction d'écriture sur la table pour l'opération : un `INSERT` demande une autorisation `insert`, un `UPDATE` une autorisation `update`, un `DELETE` une autorisation `delete`. Un `MERGE` demande une autorisation `insert` et une autorisation `update` sur toutes les lignes, et un `INSERT ... ON CONFLICT DO UPDATE` une autorisation `update` sur toutes les lignes.
3. **Les colonnes.** Chaque colonne qu'écrit l'instruction est une colonne que l'autorisation nomme. Une colonne que l'autorisation prédéfinit revient à l'autorisation : l'instruction ne peut pas la fournir, et la valeur de l'autorisation (une variable de session, un littéral ou l'instant de l'écriture) est ajoutée.
4. **Les lignes qu'elle peut toucher.** Le prédicat `rows` de l'autorisation est ajouté au `WHERE` d'un `UPDATE` ou d'un `DELETE`. Une autorisation qui n'en indique pas prend le filtre de lignes du rôle, le même prédicat que portent ses lectures.
5. **Les lignes qu'elle laisse.** Les lignes d'un `INSERT`, et les nouvelles valeurs d'un `UPDATE` qui définit une colonne que lit le `check` de l'autorisation, sont vérifiées par rapport au `check` avant que quoi que ce soit soit envoyé à la source. Une autorisation qui n'indique pas de `check` prend le filtre de lignes du rôle.

`TRUNCATE` est aussi une écriture de données, exécutée comme telle et jamais réécrite en `DELETE`. Il demande le droit `write`, une autorisation `delete` sur toutes les lignes de la table et une source qui accepte les suppressions. Il vide une table à la fois, et un rôle dont l'autorisation limite les lignes (un prédicat `rows`, ou le filtre de lignes du rôle lorsque l'autorisation n'en indique pas) est refusé, car un `TRUNCATE` ne peut pas appliquer le prédicat : utilisez `DELETE`, qui l'applique.

Ce qui ne peut pas être décidé est refusé plutôt qu'admis dans le doute (un `INSERT … SELECT`, une valeur qui n'est ni un littéral ni un paramètre lié, un filtre qui lit une colonne que l'instruction ne fournit pas).

### lastval() et fonctions de séquence {: #lastval-and-sequence-functions }

`lastval()` répond la dernière valeur d'identité ou de série qu'un `INSERT` de **cette session pgwire** a fait générer à sa source. C'est Provisa qui répond, et non la source : une connexion de source est mise en pool, de sorte que le `lastval` propre à la source appartiendrait à la dernière session qui a utilisé cette connexion. Avant tout insert de ce genre dans la session, `lastval()` lève l'erreur propre à PostgreSQL, SQLSTATE 55000 `lastval is not yet defined in this session`. La valeur survit à un `ROLLBACK`, comme celle de PostgreSQL.

Les colonnes générées sont lues dans le catalogue propre à la source au moment de l'insert : sur PostgreSQL, une colonne d'identité, une colonne serial (`pg_get_serial_sequence`) ou une colonne dont la valeur par défaut appelle `nextval` ; sur MySQL, une colonne marquée `AUTO_INCREMENT`. L'insert est ensuite écrit pour rapporter la valeur, et les lignes et l'étiquette de commande du client n'en sont pas modifiées :

| Type de source | Comment la valeur est rapportée | Quelle valeur |
| --- | --- | --- |
| PostgreSQL (et CockroachDB, YugabyteDB, Greenplum : le pilote PostgreSQL) | `RETURNING` des colonnes générées est ajouté après le `RETURNING` propre au client, et retiré des lignes renvoyées | La dernière colonne générée de la dernière ligne, comme le `lastval()` de PostgreSQL |
| MySQL (et MariaDB, TiDB, SingleStore : le pilote MySQL) | `LAST_INSERT_ID()` lu sur la connexion propre à l'écriture, mis à 0 juste avant pour qu'une valeur laissée par une autre instruction ne soit jamais lue | Celle de MySQL : pour un insert de plusieurs lignes, la valeur de la **première** ligne |
| Toute autre source, et une source écrite par son propre serveur pgwire | Aucune | `lastval()` reste indéfini après ses inserts (55000) |

Une ligne qui donne sa propre valeur à la colonne générée n'en génère aucune, et la session garde la valeur qu'elle avait. Sur PostgreSQL, un `INSERT … ON CONFLICT` n'est pas réécrit : la source tire une valeur pour une ligne qu'elle ignore ou met ensuite à jour, ce que rien de ce qu'elle renvoie ne montre, de sorte que la session garde la valeur qu'elle avait.

`nextval`, `currval` et `setval` sont refusés sur toutes les sources (Provisa ne modélise pas les séquences d'une source).

### COPY

`COPY ... TO STDOUT` et `COPY ... FROM STDIN` sont tous deux pris en charge.

**COPY TO STDOUT** — exporte les résultats de requête au format filaire COPY de PG. Deux formes fonctionnent :

```sql
-- Table reference
COPY my_table TO STDOUT WITH (FORMAT csv)

-- Arbitrary query
COPY (SELECT col1, col2 FROM my_table WHERE ...) TO STDOUT WITH (FORMAT text)
```

Formats pris en charge : `text` (séparé par tabulations, par défaut), `csv` et `binary`, le format COPY binaire de PostgreSQL, que l'extension postgres de DuckDB utilise pour lire.

**COPY FROM STDIN** est une écriture de données dans une table enregistrée existante : elle est admise par la même admission d'écriture qu'un `INSERT` des mêmes lignes, avec la condition supplémentaire que l'autorisation `insert` n'ait pas de presets (voir [Écritures de données](#data-writes-insert-update-delete-merge-copy-from-stdin)). Elle lit `text` (par défaut) et `csv`. Tout autre format est refusé avec le SQLSTATE 0A000, en le nommant, avant l'envoi de toute donnée.

Les lignes sont écrites en masse, jamais une instruction par ligne :

| Source | Comment les lignes sont écrites | Quand le chargement échoue |
| --- | --- | --- |
| PostgreSQL, CockroachDB, YugabyteDB, Greenplum | Le `COPY` propre à la source, en une transaction. Une vue, une table étrangère, une table avec des règles ou une sécurité au niveau des lignes, et une colonne d'identité `GENERATED ALWAYS` prennent à la place des instructions `INSERT` de nombreuses lignes, car un `COPY` vers elles diffère d'un `INSERT`. Il en va de même pour toute table d'un serveur antérieur à PostgreSQL 10 (Greenplum 6) | Aucune ligne ne reste |
| MySQL, MariaDB, TiDB, SingleStore | Des instructions `INSERT` de nombreuses lignes, en une transaction | Aucune ligne ne reste. Une table dont le moteur de stockage n'a pas de transactions (MyISAM) peut garder des lignes, et l'erreur le dit |
| SQL Server, Azure Synapse, Microsoft Fabric, Oracle, Redshift, SAP HANA, Snowflake, BigQuery, Exasol, DuckDB, SQLite | Des lots de nombreuses lignes, en une transaction | Aucune ligne ne reste |
| Une source JDBC avec une URL `jdbc:` | Des lots JDBC, en une transaction quand le pilote indique que la base de données en a | Aucune ligne ne reste quand la base de données a des transactions, sinon des lignes peuvent rester |
| Salesforce, SharePoint et toute autre source écrite par son propre serveur pgwire ; ClickHouse, Databricks, Hive, Athena, Spark, Trino, Qdrant ; une source JDBC dont l'URL nomme toute autre base de données | Des instructions `INSERT` de nombreuses lignes, chacune validée à son exécution | **Des lignes peuvent rester** |

Quand des lignes peuvent rester, l'erreur donne le message propre à la source suivi de `rows written before the failure may remain`. Regardez ce que contient la table avant de renvoyer le chargement, sinon les lignes qu'elle a gardées sont écrites deux fois.

### Transactions et commandes de session {: #transactions-and-session-commands }

SET, BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE, DISCARD, RESET et DEALLOCATE sont interceptés et reçoivent une réponse de succès vide. Le serveur ne garde aucun état de transaction : il n'y a donc ni isolation des transactions ni rollback.

---

## Polyfills {: #polyfills }

Un client PostgreSQL attend les réponses de PostgreSQL, et la plupart des moteurs derrière pgwire ne sont pas PostgreSQL. Lorsqu'un moteur n'a pas une fonctionnalité de PostgreSQL ou la tient différemment, Provisa la fournit : c'est un polyfill. Votre client voit le comportement de PostgreSQL et n'écrit aucun SQL propre au moteur.

Une fonctionnalité a un polyfill de lecture, un polyfill d'écriture, ou les deux.

- **Polyfill de lecture.** La façon dont Provisa calcule les valeurs et les opérations de la fonctionnalité sur le moteur et les renvoie. `array_length` sur DuckDB, par exemple, s'exécute avec les fonctions de liste propres à DuckDB.
- **Polyfill d'écriture.** La façon dont les valeurs de la fonctionnalité parviennent au moteur : dans les littéraux, les paramètres, les prédicats, et dans `INSERT` et `UPDATE`.

Un polyfill peut avoir des limitations, chacune étant une différence déclarée par rapport à PostgreSQL. Une fonctionnalité que Provisa ne peut pas polyfiller sur un moteur est refusée, et votre client reçoit le SQLSTATE et le message que la grille énonce pour elle.

Les [pages de polyfills](conformance/polyfill/index.md) contiennent la grille, une page par moteur. Chacune liste chaque fonctionnalité qui a un polyfill ou une limitation sur ce moteur, avec son polyfill de lecture, son polyfill d'écriture et leurs limitations. Une fonctionnalité qu'un moteur fait nativement, sans différence, est omise et comptée en haut de la page. Les pages sont générées à partir de la même grille que lit le traducteur, de sorte que ce qu'elles impriment est ce qui s'exécute.

Un prédicat qu'un moteur pousse vers une source, et une lecture à source unique envoyée directement, sont évalués par cette source avec sa propre sémantique. Une différence qui vient de la source n'est pas une lacune de polyfill.

---

## Interception de catalogue {: #catalog-intercept }

Les requêtes sur `information_schema` et `pg_catalog` sont traitées localement sans aller-retour vers Trino. La couche d'interception construit une base de données DuckDB en mémoire par requête, alimentée à partir du contexte de compilation du rôle.

Tables interceptées :

**information_schema :** `schemata`, `tables`, `columns`, `views`, `table_constraints`, `key_column_usage`, `referential_constraints`

**pg_catalog :** `pg_namespace`, `pg_class`, `pg_attribute`, `pg_type`, `pg_attrdef`, `pg_description`, `pg_index`, `pg_constraint`, `pg_proc`, `pg_roles`, `pg_auth_members`, `pg_database`, `pg_settings`, `pg_tables`, `pg_stat_user_tables`, `pg_statio_user_tables`, `pg_am`, `pg_extension`, `pg_enum`, `pg_stat_activity`

`pg_constraint` est alimentée avec des données réelles de clé primaire et de clé étrangère dérivées des champs `pk_columns` et `joins` du modèle de domaine. Les outils de BI qui inspectent les relations de clé étrangère (Tableau, DBeaver, etc.) verront le graphe de jointures que Provisa connaît. Une relation sur plusieurs colonnes est une seule ligne de clé étrangère avec des tableaux `conkey`/`confkey` à plusieurs éléments, dans l'ordre des colonnes de la relation. Les jointures à colonne unique entre les deux mêmes tables deviennent aussi une telle ligne, quand leurs colonnes cibles forment ensemble la clé primaire composite de la cible.

Une relation adossée à une jonction ne produit pas de ligne FK. C'est une arête passant par une table associative, et `pg_constraint` n'a pas de forme pour deux sauts ; le modèle de domaine la laisse donc hors de `joins`, et la table de jonction apparaît comme une table ordinaire avec ses propres clés étrangères vers chaque extrémité. Les clients SQL l'atteignent en joignant cette table ; les clients Cypher la parcourent comme une seule relation.

`pg_index` est alimentée avec une ligne par contrainte de clé primaire et UNIQUE (`indrelid` = oid de la table, `indkey` = attnums de clé ordonnés, `indisprimary`/`indisunique` définis). Les clients qui résolvent les colonnes clés via `pg_index.indkey` plutôt que via `pg_constraint` — DataGrip, par exemple — découvrent les bonnes colonnes via la jointure standard `pg_index` → `pg_attribute`.

**Fonctions et leurs descriptions.** `pg_proc` liste chaque fonction que PostgreSQL 17 livre dans `pg_catalog` et `information_schema`, et `pg_description` contient la description propre à PostgreSQL de chacune. Un client qui parcourt les fonctions, ou demande la signature de l'une d'elles, obtient la réponse de PostgreSQL. `pg_get_function_arguments`, `pg_get_function_identity_arguments`, `pg_get_function_result`, `pg_get_function_arg_default`, `pg_get_function_sqlbody` et `pg_get_functiondef` écrivent une fonction livrée comme le fait PostgreSQL 17, et `to_regproc`, `to_regprocedure` et `obj_description` la retrouvent :

```sql
SELECT pg_get_function_arguments('pg_catalog.lpad(text,integer,text)'::regprocedure),
       obj_description('pg_catalog.lpad(text,integer,text)'::regprocedure, 'pg_proc');
```

**Les types enum d'une source.** Un type enum déclaré dans une source PostgreSQL est un type du catalogue. Il est listé dans `pg_type` avec la catégorie `E`, ses étiquettes sont des lignes de `pg_enum` dans leur ordre déclaré, et son schéma est dans `pg_namespace`. Un client qui résout le type d'une colonne par son oid trouve l'enum par son nom. `'mood'::regtype` le résout, et `enum_in` lit l'une de ses étiquettes comme le fait PostgreSQL. Les enums sont lus dans chaque source PostgreSQL au chargement du modèle :

```sql
SELECT t.typname, e.enumlabel
FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
WHERE t.typcategory = 'E'
ORDER BY t.typname, e.enumsortorder;
```

Les expressions scalaires suivantes sont également interceptées :

- `current_user`, `session_user` → le `role_id` authentifié
- `current_database()` → `"provisa"`
- `current_schema()` → `"public"`
- `version()` → `"PostgreSQL 14.0 on Provisa"`
- `pg_backend_pid()` → `0`
- `current_setting(...)` → renvoie une valeur d'une table de paramètres fixe
- `SHOW <setting>` → renvoie une valeur de la même table de paramètres

---

## Encodage binaire des paramètres {: #binary-parameter-encoding }

Le protocole de requête étendue (Bind/Execute) prend en charge les paramètres encodés en binaire. Les OID de type suivants sont décodés depuis le binaire :

| OID | Type PG | Type Python |
| ----- | --------- | ------------- |
| 16 | bool | bool |
| 17 | bytea | bytes |
| 20 | int8 | int |
| 21 | int2 | int |
| 23 | int4 | int |
| 25 | text | str |
| 700 | float4 | float |
| 701 | float8 | float |
| 1043 | varchar | str |
| 1082 | date | datetime.date |
| 1114 | timestamp | datetime.datetime |
| 1184 | timestamptz | datetime.datetime (UTC) |
| 1700 | numeric | decimal.Decimal |
| 2950 | uuid | str |

Tout OID absent de cette table déclenche `"Unsupported binary parameter type: <oid>"`.

Les colonnes de résultat sont également envoyées en binaire lorsque le client le demande, pour le même ensemble de types plus ARRAY, JSON, INTERVAL et BIGINT.

---

## Recommandations de pilote {: #driver-recommendations }

**Pilotes Python natifs (psycopg2, asyncpg).** Ceux-ci négocient le protocole de requête étendue par défaut et utilisent l'encodage binaire pour la plupart des types. La fidélité des types est maximale ici : les colonnes `NUMERIC` arrivent en tant que `Decimal`, `TIMESTAMP` en tant que `datetime`, et ainsi de suite. Utilisez-les pour l'ETL basé sur Python, les scripts ou l'intégration directe.

**JDBC (pilote JDBC PostgreSQL).** Utilisez-le pour les outils Java : DBeaver, Tableau, Power BI, Metabase, opérateurs JDBC d'Airflow. JDBC utilise par défaut le protocole de requête simple, ce qui évite les complications liées à l'encodage binaire. Chaîne de connexion :

```yaml
jdbc:postgresql://<host>:<PROVISA_PGWIRE_PORT>/provisa?user=<role_id>&password=<password>
```

Certains outils de BI basés sur JDBC envoient, à la connexion, une rafale de requêtes vers `information_schema` et `pg_catalog` pour alimenter leur explorateur de schéma. Toutes sont traitées par la couche d'interception de catalogue, si bien qu'aucun trafic vers Trino n'est généré lors de l'inspection du schéma.

**Quand préférer l'un à l'autre.** Si le client est en Python, utilisez psycopg2 ou asyncpg pour une meilleure gestion des types. Si le client est un outil de BI ou toute application JVM, utilisez JDBC. Évitez de mélanger les attentes de protocole binaire et texte sur la même connexion si vous observez des anomalies de conversion de type. Le comportement en mode texte de JDBC est plus simple à raisonner.

---

## Mises en garde et contraintes {: #caveats-and-constraints }

**SQL uniquement.** L'écouteur pgwire analyse et exécute du SQL ; il n'accepte pas de chaînes GraphQL ou Cypher. Les écritures de données dans des tables existantes sont admises par les droits du rôle, ses restrictions d'écriture et son filtre de lignes ; voir [Écritures de données](#data-writes-insert-update-delete-merge-copy-from-stdin).

**Aucune définition.** `CREATE`, `ALTER` et `DROP` sont refusés avec SQLSTATE 0A000 quoi que détienne le rôle, sauf la table temporaire propre à une session ; voir [Tables temporaires](#temporary-tables). `TRUNCATE` est une écriture de données.

**Pas de véritable prise en charge des transactions.** BEGIN/COMMIT/ROLLBACK sont acceptés et ignorés silencieusement. Chaque instruction s'exécute de manière indépendante.

**Délai de requête.** Une instruction peut prendre le délai de requête propre à pgwire, `limits.request_timeouts.pgwire`, ou le délai commun `limits.request_timeout` lorsque le premier n'est pas défini ; les deux sont des réglages de l'opérateur.

**L'entrée COPY est text ou csv.** `COPY ... TO STDOUT` écrit `text`, `csv` et `binary` ; `COPY ... FROM STDIN` lit `text` et `csv`.

**Les paramètres restent liés.** Les valeurs de `$1`, `$2`, ... ne sont jamais insérées dans le texte de l'instruction : elles voyagent liées jusqu'au moteur ou à la source, si bien que toutes les valeurs partagent un même texte SQL (les préparations côté serveur et les caches indexés sur le texte SQL continuent de fonctionner) et qu'une valeur ne peut jamais changer la forme gouvernée. Seule l'interception du catalogue, qui répond elle-même aux requêtes sur `information_schema` et `pg_catalog`, lit les valeurs en ligne.

**DECLARE SCROLL met en tampon le résultat complet.** Un curseur `SCROLL` accumule dans le tas Python chaque ligne qu'il récupère du moteur afin de pouvoir servir `FETCH BACKWARD`, `ABSOLUTE`, `FIRST` et `LAST` à la demande. Sur un grand résultat, le résultat entier vit en mémoire tant que le curseur est ouvert. Utilisez la valeur par défaut `NO SCROLL` pour un streaming uniquement vers l'avant.

**`pg_stat_user_tables`, `pg_extension`.** Ces tables existent dans la couche de catalogue mais sont des stubs vides. Les outils de surveillance qui les interrogent recevront zéro ligne plutôt que des erreurs. (`pg_index`, `pg_proc`, `pg_enum`, `pg_attrdef` et `pg_stat_activity` sont alimentées ; voir Interception de catalogue.)
