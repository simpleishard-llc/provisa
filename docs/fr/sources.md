# Types de sources {: #source-types }

## Modèle d'exécution {: #execution-model }

Toute requête finit par passer par le moteur de fédération, et c'est lui qui permet de joindre n'importe quelle source à n'importe quelle autre. La façon dont une source y arrive dépend de la manière dont Provisa l'atteint, ce qui range chaque source dans l'un de six groupes.

| Catégorie | Pilote direct | Connecteur fédéré | Exemples |
| --- | --- | --- | --- |
| **Capable en direct** | Oui | Oui | PostgreSQL, MySQL, MariaDB, SingleStore, SQL Server, Oracle, DuckDB |
| **Fédération seule** | Non | Oui | Redshift, Exasol, Hive, Iceberg, Delta Lake, Hive (adossé à S3) |
| **Lecture directe (réplica)** | Oui | Oui | Snowflake, Databricks, ClickHouse. Le pilote lit les données et dépose un réplica ; les requêtes s'exécutent contre le réplica dans le moteur actif |
| **Direct (sans connecteur inter-sources)** | Oui | Non | Athena. Les instructions mono-source s'exécutent entièrement dans Athena ; les jointures inter-sources déposent un réplica complet |
| **Lue en direct par Provisa** | Non | Un lecteur exécuté par Provisa | REST/OpenAPI, GraphQL distant, OData, Power BI, Trino, Elasticsearch, Druid, Azure Cosmos DB, SharePoint, Salesforce, ServiceNow, Jira, inventaire cloud, Splunk, GovData |
| **Matérialisation → fédération** | Non | Non | gRPC, Cypher Neo4j, SPARQL, WebSocket, RSS, CSV, SQLite, Parquet, Ingest (récepteur push), Logs, Google Workspace, Microsoft 365, QuickBooks Online |

Les sources **capables en direct** répondent à une requête qui ne touche qu'elles par leur propre pilote, en moins de 100 ms, sans passer par le moteur de fédération. Elles gardent leur connecteur complet, donc elles se joignent toujours à d'autres sources par le moteur.

Les sources en **fédération seule** n'ont pas de pilote direct. Toute requête les atteint par la couche de fédération.

Les sources en **lecture directe (réplica)** disposent d'un DirectDriver qui lit depuis l'entrepôt nativement (nativement Arrow quand c'est possible) et dépose un réplica dans le magasin de matérialisation du moteur actif. Les requêtes s'exécutent ensuite contre ce réplica. Voir [Entrepôts de données comme sources nommées](#warehouses-as-named-sources).

Les sources **directes (sans connecteur inter-sources)** disposent d'un DirectDriver qui exécute une instruction mono-source entièrement dans la source, chaque filtre, colonne et limite y étant poussé. Il n'existe pas de connecteur Trino pour elles : quand une instruction en joint une à une autre source, le pilote lit les données et dépose un réplica, et la jointure s'exécute contre ce réplica dans le moteur actif.

Les sources **lues en direct par Provisa** passent par un lecteur que Provisa exécute pour elles. Le lecteur parle PostgreSQL : les moteurs DuckDB, PostgreSQL et ClickHouse l'attachent donc comme une base PostgreSQL, et rien n'est copié au préalable. Il envoie à la source chaque filtre, colonne et limite qu'elle peut appliquer exactement. Le moteur applique le reste. Sur le moteur Trino, une source pour laquelle Trino a son propre connecteur, comme Elasticsearch ou Druid, est lue par ce connecteur. Un moteur qui ne peut pas attacher le lecteur dépose un réplica.

Les sources à **matérialisation** n'ont pas non plus de connecteur fédéré. Provisa récupère leurs données, au démarrage ou au moment de la requête, et les met en cache en Parquet sur S3 ou dans PostgreSQL. De là, le moteur de fédération les atteint pour les requêtes inter-sources.

---

## Toutes les sources {: #all-sources }

Provisa enregistre **87** types de sources, ceux que propose le formulaire Sources. Les tableaux ci-dessous les couvrent tous les 87 ; l'index correspond au décompte.

| # | Groupe | Types de sources |
| --- | --- | --- |
| 1–16 | [SGBDR](#rdbms) | `postgresql`, `mysql`, `mariadb`, `singlestore`, `sqlserver`, `oracle`, `duckdb`, `cockroachdb`, `yugabytedb`, `greenplum`, `tidb`, `firebird`, `airport`, `saphana`, `hiveserver2`, `jdbc` |
| 17–25 | [Entrepôts de données cloud](#cloud-data-warehouses) | `snowflake`, `bigquery`, `databricks`, `redshift`, `athena`, `fabric`, `synapse`, `trino`, [`motherduck`](#motherduck) |
| 26–30 | [Analytique / OLAP](#analytics-olap) | `clickhouse`, `druid`, `exasol`, `elasticsearch`, `pinot` |
| 31–34 | [Lac de données / formats de tables ouverts](#data-lake-open-table-formats) | `iceberg`, `delta_lake`, `hive`, `hive_s3` |
| 35–39 | [NoSQL](#nosql) | `mongodb`, `cosmosdb`, `qdrant`, `cassandra`, `redis` |
| 40–44 | [Sources de code](code-sources.md) | `node`, `python`, `go`, `rust`, `spark` |
| 45–47 | [Flux (streaming)](#streaming) | `kafka`, `websocket`, `rss` |
| 48 | [Récepteur push](#push-receiver) | `ingest` |
| 49–51 | [Graphe et sémantique](#graph-semantic) | `neo4j`, `sparql`, Wikidata |
| 52–56 | [Fondées sur des fichiers](#file-based) | `sqlite`, `csv`, `parquet`, `files`, `logs` |
| 57–58 | [Observabilité et autres](#observability-other) | `google_sheets`, `prometheus` |
| 59–67 | [SaaS d'entreprise](#enterprise-saas-connectors) | `sharepoint`, `salesforce`, `servicenow`, `jira`, `cloudops`, `splunk`, `google_workspace`, `microsoft_365`, [`quickbooks`](#quickbooks) |
| 68–81 | [Sources API](#api-sources) | `openapi`, `odata`, [`powerbi`](#power-bi), [`dbt`](#dbt), `graphql_remote`, `grpc_remote`, GitHub, GitLab, Shopify, Stripe, OpenMetadata, DataHub, Looker (voir [Looker](#looker)), SAP |
| 82 | [GovData](#govdata) | `govdata` |
| 83–84 | [Vérificateurs de qualité des données](#data-quality-checkers) | `soda`, `great_expectations` |
| 85 | [Profileur de données](#data-profiler) | `data_profiler` |
| 86 | [Jeux de données Kaggle](#kaggle-datasets) | Kaggle (mis en scène via le formulaire Sources ; s'enregistre comme source `files` — voir [Jeux de données Kaggle](#kaggle-datasets)) |
| 87 | [Wikipedia](#wikipedia) | Wikipedia (s'enregistre comme source `files` qui parcourt les pages nommées — voir [Wikipedia](#wikipedia)) |

Référence de chaque type de source pris en charge par Provisa. « Pilote direct » signifie que les requêtes mono-source s'exécutent nativement contre la source (moins de 100 ms). Le « nom du connecteur » est le connecteur fédéré employé lorsque la source participe à des JOIN multi-sources.

### SGBDR {: #rdbms }

| Type de source | Pilote direct | Nom du connecteur | Dialecte | Mutations |
| ------------ | -------------- | ----------------- | ----------------- | ----------- |
| `postgresql` | asyncpg | postgresql | postgres | Oui |
| `mysql` | aiomysql | mysql | mysql | Oui |
| `mariadb` | aiomysql | mariadb | mysql | Oui |
| `singlestore` | — | singlestore | singlestore | Fédérées |
| `sqlserver` | aioodbc | sqlserver | tsql | Oui |
| `oracle` | oracledb | oracle | oracle | Oui |
| `duckdb` | duckdb | memory | duckdb | Oui |
| `cockroachdb` | asyncpg (protocole pg) | postgresql | postgres | Oui |
| `yugabytedb` | asyncpg (protocole pg) | postgresql | postgres | Oui |
| `greenplum` | asyncpg (protocole pg) | postgresql | postgres | Oui |
| `tidb` | aiomysql (protocole mysql) | mysql | mysql | Oui |
| `firebird` | — | — (extension DuckDB) | — | Non |
| `airport` | — | — (extension DuckDB) | — | Non |
| `saphana` | SQLAlchemy (`hana+hdbcli`) | — | — | Non |
| `hiveserver2` | impyla (HiveServer2 sur Thrift) | — | hive | Non |
| `jdbc` | SQLAlchemy, à l'URL propre de la source | — | choisi par source | Non |

Les bases compatibles au niveau du protocole réutilisent le pilote JDBC, le pilote asynchrone natif et le dialecte d'un protocole de base. CockroachDB, YugabyteDB et Greenplum passent par le protocole PostgreSQL, et TiDB par celui de MySQL. Il leur suffit d'entrées de registre, sans nouveau code de connecteur.

`firebird` (Firebird 3/4/5) et `airport` (serveur Arrow Flight) sont des types de source enregistrés que les extensions communautaires de DuckDB atteignent sur place quand DuckDB est le moteur actif. Ils n'ont ni pilote direct ni connecteur fédéré.

#### `oracle`

Les résultats Oracle sont lus en Arrow par python-oracledb (la version 26.1 ou plus récente est requise). Les types de colonne pour lesquels python-oracledb n'a pas de forme Arrow sont convertis dans la base : `ROWID` et `UROWID` sont lus comme du texte, `JSON` comme du json, et `XMLTYPE` comme du texte. Les colonnes de type objet, BFILE et curseur imbriqué sont refusées par leur nom. Pour lire une colonne refusée, sélectionnez-la convertie vers un type que la lecture accepte (par exemple son texte).

#### `saphana`

SAP HANA est lu par son propre pilote et répliqué dans le magasin du moteur actif ; il est donc atteignable sur tous les moteurs. Le formulaire demande l'hôte, le port (39015 par défaut), le nom d'utilisateur, le mot de passe et la base ; sur un système multi-tenant, la base désigne le tenant. Register Table liste les schémas que l'utilisateur peut lire, les schémas système de HANA étant exclus.

#### `hiveserver2`

Un point de terminaison HiveServer2 lu directement sur Thrift, pour un déploiement Hive où ce point de terminaison est la seule chose atteignable. Il se distingue de `hive` et de `hive_s3`, qui lisent les fichiers et le métastore de l'entrepôt sans jamais passer par HiveServer2. Les lignes sont lues à travers le point de terminaison et répliquées dans le magasin du moteur actif. Le formulaire demande l'hôte, le port (10000 par défaut), le nom d'utilisateur, le mot de passe et la base ; `federation_hints.auth_mechanism` choisit l'authentification (`PLAIN` par défaut, par exemple `GSSAPI` pour Kerberos).

#### `jdbc`

Une base de données sans type de source nommé, atteinte par n'importe quel dialecte SQLAlchemy que Provisa livre. La source prend trois réglages, conservés dans `federation_hints` :

- `url` : l'URL de connexion. Son schéma nomme le dialecte et le pilote SQLAlchemy, comme dans `postgresql+psycopg2://db.example.com:5432/sales` ou `mssql+pyodbc://host:1433/db?driver=ODBC+Driver+18+for+SQL+Server`. L'URL ne porte pas de mot de passe. Le nom d'utilisateur et le mot de passe vont dans les champs propres de la source, où une référence `${secret:NAME}` fonctionne comme pour toute source. Un schéma dont le paquet n'est pas installé fait échouer la connexion et nomme le paquet manquant.
- `sql_dialect` : la variante de SQL que Provisa écrit pour la source. C'est l'un des dialectes de SQLGlot, ou `ansi` pour le SQL générique de SQLGlot. Il est indépendant de l'URL, de sorte qu'une base proche de Postgres peut s'écrire `postgres` derrière n'importe quel pilote.
- `capabilities.<engine>` : les capacités activées pour la source sur ce moteur, sous forme de liste séparée par des virgules parmi `attach`, `predicate`, `join`, `aggregate` et `key_range`. Chacune est désactivée tant qu'elle n'est pas définie, et chacune est conservée par moteur. Après un changement de moteur, rien n'est activé pour le nouveau moteur tant que ce n'est pas défini là. Le pushdown de fonctions n'est pas proposé. `attach` vaut pour une URL dont le schéma nomme un type de source intégré (`postgresql`, `mysql`, `mariadb`, `mssql`, `oracle`, `sqlite`, `duckdb`, `clickhouse`, `snowflake` et les autres types intégrés avec un schéma SQLAlchemy). Activé, il attache la source comme ce type intégré le fait sur le moteur actif, par l'attachement propre à ce type, à l'hôte, au port, à la base et à l'utilisateur que nomme l'URL. Si le moteur actif n'a pas d'attachement pour ce type, les lignes de la source sont plutôt répliquées dans son magasin. Le contrôle d'attachement de Detect indique lequel s'applique.

Un fichier SQLite ou DuckDB est nommé par son chemin, écrit avec les jetons de l'organisation : `sqlite:///{files}/shop.db` ou `duckdb:///{org}/shop.duckdb`. Le fichier est ouvert là où le jeton se résout, et un chemin qui sort du dossier de l'organisation est refusé, en nommant le chemin. Sur un serveur de plusieurs organisations, c'est la seule URL de fichier permise. Une URL qui nomme un autre fichier est refusée, et un fichier DuckDB est ouvert avec l'accès externe de DuckDB désactivé.

Provisa n'envoie jamais une instruction entière à une source JDBC. Ses tables sont lues à leur plancher, et le moteur exécute le reste de l'instruction. Une petite table peut plutôt être répliquée en entier par son réglage de réplication, et elle se joint alors comme toute autre table déposée. Register Table propose chaque colonne comme paramètre facultatif de type `column_value`, nommé `_nf_<column>` : une valeur pour une colonne réelle, donnée par égalité, qui restreint la lecture aux lignes portant cette valeur. Un steward peut rendre un paramètre obligatoire. Une requête qui omet un paramètre obligatoire est refusée, en nommant la table et le paramètre, avant que rien ne soit envoyé à la source. En SQL, une requête donne un paramètre comme condition WHERE sur `_nf_<column>`, et en GraphQL comme argument. Le plancher lit la table par un seul SELECT de ses colonnes, avec un filtre d'égalité pour chaque paramètre donné. Il est écrit dans le dialecte SQL de la source, et les valeurs sont liées plutôt qu'écrites dans le texte. Les lignes sont déposées pour cet ensemble d'arguments. Quand l'instruction seule fixe une limite de lignes, la lecture tire le curseur par lots et s'arrête une fois qu'elle a assez de lignes.

Une source JDBC peut aussi exécuter le pilote JDBC propre à un client. Donnez une URL `jdbc:` plus deux réglages : `jdbc_driver_jar`, le fichier jar du pilote (un chemin `{files}/...` convient), et `jdbc_driver_class`, le nom de classe du pilote. Provisa ouvre ce pilote directement dans sa propre JVM par JPype, sans Calcite. Le dialecte SQL, les réglages de capacités et Detect fonctionnent comme pour une URL SQLAlchemy. Une URL `jdbc:` n'a pas d'attachement au moteur, donc le formulaire n'en propose pas. Le jar d'un client s'exécute comme du code dans la JVM de Provisa, donc cette option est réservée aux installations auto-hébergées. Un serveur de plusieurs organisations la refuse en nommant la raison, et une organisation bac à sable aussi.

**Dans le formulaire Sources.** Le premier champ d'une source JDBC est **Driver**. Choisissez l'un des pilotes standard que Provisa livre, chacun nommé par sa base de données, ou **Your own JDBC driver (jar)**. Un pilote standard demande l'hôte, le port et la base, ou un fichier de base pour SQLite et DuckDB (écrit `{files}/…` pour un fichier de l'espace de fichiers de l'organisation). Le formulaire construit l'URL à partir de ces valeurs. Votre propre pilote demande la **JDBC URL** (sans mot de passe), la **Driver class** et le **JDBC driver jar**, que vous téléversez depuis votre machine dans l'espace de fichiers de l'organisation. Un serveur qui n'exécute aucun pilote client refuse le jar en le nommant. Choisissez ensuite le **SQL dialect** et appuyez sur **Detect** une fois les champs du pilote remplis. Les cases de capacités (**Live attach**, **Filter pushdown**, **Join pushdown**, **Aggregate pushdown**, **Key-range pushdown**) valent pour le moteur actif, que le formulaire ne vous demande pas de nommer. **Live attach** n'apparaît que si le moteur actif peut attacher le type de base de ce pilote.

Pour une organisation dont les sources sont tenues à des adresses publiques (un bac à sable, ou toute organisation autre que celle du déploiement sur un serveur de plusieurs organisations), l'URL ne peut porter que ces options de pilote :

| Dialecte | Options permises |
| ------- | --------------- |
| `postgresql` | `sslmode`, `connect_timeout`, `application_name`, `target_session_attrs` |
| `mysql` | `ssl_mode`, `connect_timeout`, `charset` |
| `mssql` | `driver`, `Encrypt`, `TrustServerCertificate` |

Toute autre option est refusée par son nom. Cela couvre les options qui nomment un autre hôte, un fichier, un service, une commande d'initialisation ou un chargement de fichier local. Un serveur auto-hébergé et l'organisation propre au déploiement peuvent passer toute option que leur pilote accepte.

Detect est un bouton du formulaire. Il exécute des contrôles en lecture seule contre la connexion que décrit le formulaire, sur le moteur actif, écrits dans le dialecte SQL de la source sur des lignes que l'instruction fabrique elle-même. Il coche les capacités qui ont réussi et affiche l'erreur propre de la source pour celles qui ont échoué. Rien n'est enregistré avant le formulaire. Après avoir changé l'URL ou le dialecte, appuyez de nouveau sur Detect.

L'hôte d'une URL réseau est vérifié comme celui de toute autre source (règles de sortie du bac à sable et du multi-organisation), et la connexion se fait à l'adresse qui a été vérifiée, y compris pour un bac à sable. Rien n'est vérifié contre la base à la connexion. Register Table liste les schémas, tables et colonnes que rapporte le dialecte SQLAlchemy propre à la source.

### Entrepôts de données cloud {: #cloud-data-warehouses }

| Type de source | Pilote direct | Nom du connecteur | Dialecte | Mutations | Remarques |
| ------------ | -------------- | ----------------- | ----------------- | ----------- | ------- |
| `snowflake` | SnowflakeDriver | snowflake | snowflake | Fédérées | Lit via snowflake-connector-python ; dépose un réplica ; `account`/`warehouse`/`role` dans `federation_hints` |
| `bigquery` | — | bigquery | bigquery | Fédérées | Aucun DirectDriver ; atteint via le moteur de fédération ou l'ATTACH du moteur BigQuery |
| `databricks` | DatabricksDriver | delta_lake | databricks | Fédérées | Lit via databricks-sql-connector (Cloud Fetch, Arrow) ; dépose un réplica ; `http_path` requis dans `federation_hints` |
| `redshift` | — | redshift | redshift | Fédérées | — |
| `athena` | AthenaDriver | — | athena | Partiel (INSERT toujours ; UPDATE/DELETE/MERGE sur Iceberg uniquement) | Requête serverless sur S3 ; les instructions mono-source s'exécutent entièrement dans Athena ; les jointures inter-sources atterrissent un réplica ; `region` requise dans `federation_hints` |
| `fabric` | MssqlWarehouseDriver | — | tsql | Fédérées | Microsoft Fabric Warehouse ; T-SQL sur TDS, authentification Azure AD ; dépose un réplica |
| `synapse` | MssqlWarehouseDriver | — | tsql | Fédérées | Azure Synapse SQL ; T-SQL sur TDS, authentification Azure AD ; dépose un réplica |
| `trino` | SQLAlchemyDriver | — | — | Fédérées | Un coordinateur Trino ou Presto distant, lu en direct. `database` vaut `catalog` ou `catalog/schema`. Le port 443 utilise HTTPS. Le mot de passe est une référence au coffre ou à l'environnement |

#### `athena`

Amazon Athena est un service de requêtes serverless sur des données S3, facturé à l'octet scanné. Une instruction sur les seules tables d'Athena va directement à Athena, filtres, listes de colonnes et `LIMIT` compris, si bien qu'Athena ne scanne et ne facture que les octets dont cette instruction a besoin. Une instruction qui joint une table Athena à une autre source dépose d'abord un réplica complet depuis Athena. Cela lit toute la table, et Athena la facture ; la jointure s'exécute ensuite contre le réplica. Les réglages Replicate et de protection de charge de la source décident de la fréquence des dépôts, et cette note est le seul avertissement sur ce coût.

**Découverte.** Register Table appelle l'API de métadonnées d'Athena : `ListDatabases`, `ListTableMetadata` et `GetTableMetadata`. Ces appels n'exécutent aucune requête, donc lister bases et tables et lire les colonnes d'une table ne coûte rien à l'octet. Les colonnes d'une table ne sont récupérées que lorsque vous sélectionnez cette table, les clés de partition venant après les colonnes ordinaires. `array<…>`, `map<…>` et `struct<…>` deviennent `text`, et un type inconnu est refusé en le nommant.

**Champs de la source.**

| Champ | Où | Requis | Par défaut | Notes |
| --- | --- | --- | --- | --- |
| `database` | source | Oui | — | La base de données Glue interrogée par défaut |
| `username` | source | Non | — | ID de clé d'accès AWS ; peut être `${secret:…}` ou `${env:…}` |
| `password` | source | Non | — | Clé d'accès secrète AWS ; peut être `${secret:…}` ou `${env:…}` |
| `region` | `federation_hints` | Oui | — | Région AWS, p. ex. `us-east-1` |
| `workgroup` | `federation_hints` | Non | `primary` | Groupe de travail Athena |
| `s3_staging_dir` | `federation_hints` | Non | défaut du groupe | Où Athena écrit les résultats ; requis si le groupe de travail n'en définit pas |
| `catalog` | `federation_hints` | Non | `AwsDataCatalog` | Catalogue de données Athena |
| `role_arn` | `federation_hints` | Non | — | ARN du rôle IAM assumé pour chaque appel |

`username` et `password` tous deux vides signifie que la chaîne de credentials boto3 est utilisée : rôle d'instance, variables d'environnement (`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`) ou un profil nommé. L'un sans l'autre est refusé.

**Écritures.** Toute table enregistrée accepte `INSERT`. `UPDATE`, `DELETE` et `MERGE` ne fonctionnent que sur une table Iceberg, et le format est noté à l'enregistrement (`registered_tables.table_format`). Sur une table Hive, une écriture qui demande `UPDATE`, `DELETE` ou `MERGE` est refusée en nommant la table et l'opération. Athena ne renvoie aucune ligne écrite, donc une clause `RETURNING` est refusée et GraphQL n'offre aucun champ de mutation pour ces tables. Les chemins d'écriture sont `INSERT`, `UPDATE`, `DELETE` et `COPY`. `INSERT … ON CONFLICT`, `UPDATE … FROM`, `DELETE … USING` et `TRUNCATE` sont refusés en nommant la forme.

```yaml
- id: analytics-athena
  type: athena
  database: my_glue_database
  username: ${env:ATHENA_ACCESS_KEY_ID}
  password: ${env:ATHENA_SECRET_ACCESS_KEY}
  federation_hints:
    region: us-east-1
    workgroup: primary
    s3_staging_dir: s3://my-bucket/athena-results/
```

Avec un rôle assumé par appel (chaîne de credentials pour la session de base) :

```yaml
- id: analytics-athena
  type: athena
  database: my_glue_database
  federation_hints:
    region: us-east-1
    role_arn: arn:aws:iam::123456789012:role/AthenaQueryRole
    s3_staging_dir: s3://my-bucket/athena-results/
```

### MotherDuck

`motherduck` est une base de données DuckDB hébergée par MotherDuck. Sur le moteur DuckDB, elle est attachée sur place ; sur le moteur Postgres, elle reste le connecteur du foreign data wrapper `pg_duckdb`.

**Connexion.** `database` nomme la base de données MotherDuck, ou un partage par son adresse de partage. `password` est le jeton MotherDuck, résolu comme tout secret de source.

```yaml
- id: reference
  type: motherduck
  database: analytics            # attached as md:analytics
  password: ${secret:<name>}     # the MotherDuck token, or a reference to it
```

Le moteur DuckDB émet `ATTACH 'md:<database>'` ; pour un partage, `database` est l'adresse du partage (`_share/...`), l'attachement est donc `md:_share/...`.

- **Gestion du jeton.** Le moteur se connecte avec `SET GLOBAL motherduck_token = ?`, le jeton étant passé comme valeur liée. Il ne figure dans le texte d'aucune instruction, donc aucun log, aucune trace ni aucune erreur ne le contient.
- **Pas de jeton.** Une source sans `password` est refusée nommément avant que quoi que ce soit ne soit attaché (`a MotherDuck source signs in with its token (the password field); none is set`). Sans cette vérification, l'extension lancerait une connexion interactive et attendrait environ une minute. Une source sans `database` est également refusée.
- **Un compte par moteur.** Un moteur se connecte à un seul compte MotherDuck. Une seconde source MotherDuck avec un jeton différent est refusée nommément : "one DuckDB engine reads one MotherDuck account".
- **Les écritures** passent par le moteur, comme sur le moteur Postgres.

**L'exécution hybride (duale)** ne demande aucun réglage. Sur le moteur DuckDB, toutes les sources sont attachées sur une même connexion, donc une instruction qui joint une table d'une source fichier DuckDB à une table MotherDuck s'exécute comme une seule instruction DuckDB, et MotherDuck décide où s'exécute chaque partie.

> **Déplacement des données.** En exécution duale, MotherDuck peut déplacer des lignes locales de son côté pour les parties qu'il exécute. Une telle instruction peut donc envoyer des données du fichier local vers le compte MotherDuck de l'organisation. Ne joignez pas un fichier contenant des données qui doivent rester sur le nœud à une source MotherDuck, sauf s'il est acceptable de les envoyer à ce compte.

Une source MotherDuck n'est servie que par les moteurs DuckDB et Postgres. Aucun autre moteur n'a de connecteur pour elle, et rien n'y dépose ses tables comme réplicas.

### Analytique / OLAP {: #analytics-olap }

| Type de source | Pilote direct | Nom du connecteur | Dialecte | Mutations | Remarques |
| ------------ | -------------- | ----------------- | ----------------- | ----------- | ------- |
| `clickhouse` | ClickHouseDriver | clickhouse | clickhouse | Fédérées | Lit via clickhouse-connect (HTTP) ; `secure: "true"` dans `federation_hints` pour le TLS ; `native_port` pour l'attachement binaire du moteur PostgreSQL |
| `druid` | — | druid (Trino) | druid | Non | Lu en direct auprès du broker, à `host` et `port`. Sur le moteur Trino, le connecteur de Trino le lit |
| `exasol` | — | exasol | exasol | Non | — |
| `elasticsearch` | — | elasticsearch (Trino) | — | Non | Lu en direct. Ses tables sont les index du cluster, leurs alias et celles que vous définissez dans `mapping.tables`, avec les colonnes du mapping de l'index. Sur le moteur Trino, le connecteur de Trino le lit, ses propriétés provenant du DSL de mapping du type |
| `pinot` | — | pinot | — | Non | Connecteur Trino `pinot` ; `pinot.controller-urls` = host:port du contrôleur Pinot |

### Lac de données / formats de tables ouverts {: #data-lake-open-table-formats }

Ces types de sources relèvent de la fédération seule. Ils n'ont ni pilote direct ni dialecte.

| Type de source | Nom du connecteur | Voyage dans le temps | Remarques |
| ------------ | ----------------- | ------------- | ------- |
| `iceberg` | iceberg | Oui (argument `as_of`) | — |
| `delta_lake` | delta_lake | Oui (argument `as_of`) | — |
| `hive` | hive | Non | — |
| `hive_s3` | hive | Non | Hive adossé à S3 |

### NoSQL

`mongodb`, `cassandra` et `redis` disposent de connecteurs Trino (`redis` construit ses propriétés à partir du DSL de mapping du type).

| Type de source | Nom du connecteur | Mutations | Remarques |
| ------------ | ----------------- | ----------- | --- |
| `mongodb` | mongodb (Trino) | Non | Sur le moteur DuckDB, les collections sont lues depuis un réplica. Définissez `cache_ttl` sur la source ou la table, ou utilisez `change_signal: native` ; sans l'un d'eux, les lectures sont refusées |
| `cosmosdb` | — | Non | Lu en direct. `host` est le point de terminaison du compte. Connectez-vous avec la clé du compte ou avec un principal de service Microsoft Entra : mettez `federation_hints.auth` à `entra`, avec `federation_hints.tenant_id` et `federation_hints.client_id`. Cosmos DB n'a pas de schéma, une table a donc les colonnes que vous enregistrez |
| `cassandra` | cassandra (Trino) ; lecture CQL via cassandra-driver sur tout autre moteur | Non | Les keyspaces sont des schémas ; Register Table liste les tables d'un keyspace et type les colonnes à partir des métadonnées de schéma du cluster (clés de partition comme clés primaires) ; l'extra `cassandra` installe le pilote |
| `redis` | redis (Trino) ; lecture redis-py sans HTTP sur tout autre moteur | Non | Un préfixe de clé `<table>:*` est une table et un hachage est une ligne ; Register Table liste les préfixes présents et type les colonnes d'un préfixe à partir de ses hachages (une entrée `mapping.tables` surcharge le motif, la colonne de clé, le type de valeur et les colonnes) |

**Redis sur les moteurs hébergés.** Redis n'est pas disponible quand le moteur de l'organisation est l'un des moteurs provisionnés de la plateforme hébergée. Trino lit les tables d'un catalogue Redis à partir de fichiers de description dans un répertoire propre au catalogue, et un moteur hébergé ne peut pas en recevoir un pendant qu'il tourne. Enregistrer ou appliquer une source Redis y est refusé nommément (HTTP 422, `sources.redis_needs_engine_files`) ; un déploiement auto-hébergé lit Redis comme décrit ci-dessus.

### Qdrant

`qdrant` est lu et écrit par le client propre de Qdrant, `qdrant-client`. Qdrant est **live uniquement**. C'est une propriété du type de source, donc aucun réglage ne la change. Il répond avec son index vectoriel et sa Query API, qu'aucun réplica ne peut reproduire ; ses tables ne sont donc jamais répliquées. Il n'y a pas de choix Replicate pour une source Qdrant ni pour ses tables ; une valeur `replicate` ou `row_materialize` sur l'une d'elles est refusée.

**Connexion.** `host` est l'URL de l'instance avec son port (`https://<cluster>.cloud.qdrant.io:6333`, ou un `http://qdrant:6333` auto-hébergé) ; `password` est sa clé d'API, une référence de secret résolue à la lecture de la source, vide pour une instance sans clé. `federation_hints.prefer_grpc: true` lit par le port gRPC de Qdrant plutôt que par REST. La source a un schéma, `default`.

**Tables de collection.** Une collection est une table. Register Table propose les colonnes de la collection : `id` (l'identifiant du point, sa clé, chemin `@id`), les champs du payload (un champ indexé typé d'après son index, tout autre d'après ce que suggèrent les points échantillonnés ; les champs imbriqués aplatis avec leur chemin) et une colonne `json` par vecteur (chemin `@vector`, ou `@vector.<name>` pour un vecteur nommé), proposée non sélectionnée. Une colonne de vecteur nomme le modèle d'embedding enregistré dont elle contient les embeddings, choisi parmi les modèles dont les dimensions sont la taille du vecteur (dans Register Table et dans l'onglet Type et clés de l'éditeur) ; choisir un modèle enregistre le vecteur.

**Instructions sur une source Qdrant.** Une instruction qui ne lit qu'une collection s'exécute dans Qdrant lorsque l'API de Qdrant l'exprime exactement :

- les conditions sur le payload deviennent un filtre Qdrant (`=`, `<>`, `IN`, intervalles sur nombres et dates, `IS NULL`, `AND`, `OR`, `NOT`) ; la sémantique de NULL de SQL est conservée, de sorte que `lang <> 'en'` ignore les points sans `lang` ;
- une condition sur `id` seul (`=` ou `IN`) est un `retrieve` ; toute autre lecture est un `scroll` filtré ;
- `ORDER BY cosine_similarity(<vector>, <query>) DESC LIMIT k` est un `query_points` sur un vecteur dont la distance est Cosine, le filtre étant appliqué avant le top-k. Un texte de requête est vectorisé par le modèle du vecteur. La réponse porte un avertissement indiquant que le top-k est approximatif, choisi via l'index de Qdrant.

Tout le reste (un agrégat, un `GROUP BY`, une colonne calculée ou masquée, un tri autre que le plus similaire d'abord) est traité par le moteur, comme ci-dessous.

**Instructions traitées par le moteur.** Lorsqu'une instruction joint une collection à une autre source, ou calcule sur ses colonnes, la part de la collection est lue en direct depuis Qdrant pour cette instruction et remise au moteur sous forme de lignes. Cette part comprend les colonnes de la collection, les conditions de l'instruction portant sur la collection seule (dont ses règles de ligne) et, lorsque la collection est lue seule dans son `SELECT`, le tri par similarité et le `LIMIT` de ce `SELECT`. Une part que Qdrant ne peut pas exprimer exactement est refusée, en nommant la table et la raison. Une part sans condition, sans clé et sans top-k lirait toute la collection et est également refusée. Une condition sur un paramètre (`$1`) est laissée au moteur.

**Écritures.** `INSERT`, `UPDATE` et `DELETE` sur une collection s'exécutent dans Qdrant :

- `INSERT … VALUES` nomme la colonne `id` et écrit de nouveaux points. Un `id` que la collection contient déjà est refusé, par son nom. La vérification lit d'abord les identifiants ; elle n'est donc pas atomique avec l'écriture.
- `INSERT … ON CONFLICT (id) DO UPDATE SET c = EXCLUDED.c, …` est un upsert. Les colonnes que l'instruction ne définit pas conservent leurs valeurs.
- `UPDATE` et `DELETE` agissent sur les points que leur `WHERE` sélectionne, sous forme de filtre Qdrant ; une condition sans forme de filtre est refusée.
- Un texte écrit dans une colonne de vecteur est vectorisé par le modèle de la colonne. Un vecteur qui y est écrit doit avoir les dimensions du modèle.

**Tables de recherche.** La recherche vectorielle est une table de recherche : son `query_template` contient une requête de la Query API.

```json
{"collection": "docs", "query": "@query_vector", "using": "text",
 "filter": {"must": [{"key": "lang", "match": {"value": "@lang"}}]},
 "limit": "@k", "score_threshold": 0.5, "model": "text-embedding-3-small"}
```

- `query` est toujours un argument ; `using`, `filter`, `limit`, `score_threshold` et `model` sont optionnels. Toute valeur de `using`, `filter`, `limit` ou `score_threshold` qui vaut exactement `"@name"` est aussi un argument.
- Chaque argument est un paramètre de la table (`query_arg`), converti strictement vers son type déclaré et placé dans la requête comme valeur JSON, jamais dans son texte. L'argument de la requête est `array(double)` et obligatoire.
- Un appelant passe les arguments comme n'importe quel paramètre : `SELECT id, score, title FROM docs_search WHERE _nf_query_vector = '[0.1, 0.2, …]' AND _nf_lang = 'en'` en SQL, arguments de champ en GraphQL.
- Un argument optionnel non donné ne filtre rien : sa condition est omise du filtre. Sans `limit`, une recherche renvoie la valeur par défaut de Qdrant, 10 points.
- Le filtre est appliqué par Qdrant avant le choix de ses points les plus proches ; il est donc exact. Toute autre condition de l'instruction restreint ensuite les points renvoyés par la recherche ; elle n'en récupère pas davantage.
- `score` est la métrique propre de la collection pour le vecteur recherché : pour une collection Cosine, la similarité cosinus. Register Table liste les vecteurs de la collection avec leur taille et leur distance.
- `model` nomme un modèle d'embedding enregistré (`vector_models`, admin → AI Models). Un texte donné pour la requête est alors encodé par ce modèle, et un vecteur donné doit avoir les dimensions de ce modèle. Sans `model`, la requête doit être un vecteur.

Une recherche est lue par instruction sous ses arguments, ses lignes conservées sous ces arguments pendant le TTL de la table. Une table de recherche est en lecture seule.

**Une recherche alimentée par une jointure.** Une relation peut alimenter les arguments d'une recherche à partir des colonnes d'une autre table, comme elle alimente ceux d'une table de code : sa table `parameters` nomme chaque argument et la colonne source qui lui est fournie. Une instruction qui joint la recherche à cette table exécute alors une requête Qdrant pour chaque ensemble distinct de valeurs de la source, telles que le rôle de l'instruction les lit, avec les propres arguments de l'instruction pour ceux que la relation n'alimente pas. Les points d'une recherche ne gardent rien de la requête qui les a trouvés, donc la relation joint sur la colonne de paramètre de la requête : chaque point porte, dans cette colonne, la valeur pour laquelle il a été recherché.

```yaml
relationships:
- {id: line-searches, cardinality: one-to-many, source_table_id: line, source_column: text,
   target_table_id: lines_like, target_column: _nf_query,
   parameters: {query: text, sonnet: sonnet_number}}
```

```sql
SELECT l.id, s.id AS near_id, s.score
FROM line AS l JOIN lines_like AS s ON s._nf_query = l.text
WHERE s._nf_k = 3
```

Les mots de chaque vers sont recherchés, les points de son propre sonnet étant exclus par le filtre `"@sonnet"` de la recherche, et chaque vers reçoit les trois points trouvés pour lui. Une instruction qui fournit elle-même l'un des arguments alimentés, comme `WHERE s._nf_query = 'the ravages of time'`, lit la recherche avec ses propres arguments et n'est pas alimentée.

### Flux (streaming) {: #streaming }

| Type de source | Mécanisme | Mutations |
| ------------ | ----------- | ----------- |
| `kafka` | Connecteur Kafka fédéré ; schéma via Confluent Schema Registry (Avro, Protobuf, JSON Schema), définition manuelle ou inférence sur échantillon | Non ; la sortie en direct d'une table publie vers Kafka |
| `websocket` | Flux WebSocket externe : connexion, abonnement, réception d'événements ; résultats matérialisés | Non |
| `rss` | Flux RSS 2.0 / Atom : interrogation, filigrane par pubDate/updated ; résultats matérialisés | Non |

**Kafka sur les moteurs hébergés.** Sur les moteurs provisionnés de la plateforme hébergée, une source Kafka doit nommer un registre de schémas (`schema_registry_url`). Une source dont seules les déclarations du modèle donnent les colonnes des topics est refusée nommément à l'enregistrement ou à l'application (HTTP 422, `sources.kafka_needs_schema_registry`), car ses descriptions de tables exigeraient un répertoire qu'on ne peut pas donner au moteur en cours d'exécution. Les identifiants SASL parviennent à ces moteurs en mémoire (voir [Sécurité](security.md#the-federation-engine-trino)).

### Récepteur push {: #push-receiver }

| Type de source | Mécanisme | Mutations |
| ------------ | ----------- | ----------- |
| `ingest` | Des services externes POSTent des événements JSON ; résultats matérialisés | Non |

Une requête à `POST /data/ingest/{source_id}/{table}` porte un objet JSON ou un tableau de tels objets. Ses événements sont enregistrés tous ou aucun : ils sont écrits dans une transaction, donc quand l'un ne peut pas être enregistré, aucun ne l'est, et l'expéditeur reçoit l'erreur et peut renvoyer la requête. Un élément qui n'est pas un objet JSON fait échouer la requête avec le statut 400 et une erreur qui nomme sa position, comptée à partir de 1. Les événements de requêtes distinctes ne sont jamais réunis en une seule écriture.

### Graphe et sémantique {: #graph-semantic }

| Type de source | Mécanisme | Mutations |
| ------------ | ----------- | ----------- |
| `neo4j` | Cypher via API HTTP, résultats mis en cache dans PostgreSQL | Non |
| `sparql` | SPARQL 1.1 en POST, résultats mis en cache dans PostgreSQL | Non |

### Fondées sur des fichiers {: #file-based }

Trois mécanismes couvrent les fichiers. Les sources à fichier unique et le robot d'exploration de fichiers emploient le champ `path` au lieu de `host`/`port`. Le troisième, [Logs](#logs), désigne ses fichiers par un glob dans son `mapping` et ne lit que des fichiers du serveur Provisa.

**Sources base de données fichier et à fichier unique.** Une source `sqlite`, `duckdb`, `csv` ou `parquet` fait pointer `path` vers un seul fichier. (Une source `duckdb` garde son emplacement dans le champ `database` du formulaire.)

| Type de source | Emplacements | Mutations |
| --- | --- | --- |
| `sqlite` | chemin local, `https://`, `s3://`, `gs://`, `az://` | Oui sur un fichier local ; aucune sur un fichier distant |
| `duckdb` | chemin local, `https://`, `s3://`, `gs://`, `az://` | Oui sur un fichier local ; aucune sur un fichier distant |
| `csv` | chemin local, `https://`, `s3://`, `gs://`, `az://` (moteur DuckDB) | Non |
| `parquet` | chemin local, `https://`, `s3://`, `gs://`, `az://` (moteur DuckDB) | Non |

Un chemin avec un autre schéma (`ftp://`, par exemple) est refusé : "DuckDB reads no file at a `ftp://` location".

**Identifiants pour un emplacement distant.** Placez-les dans les `federation_hints` de la source. Chacun est limité au bucket ou au conteneur du chemin lui-même, donc les identifiants d'une source ne servent jamais pour l'emplacement d'une autre source. Une source qui n'en donne aucun est lue comme un emplacement public.

| Emplacement | Clés `federation_hints` |
| --- | --- |
| `s3://` | `access_key_id`, `secret_access_key` ; facultatifs `region`, `endpoint` (un stockage compatible S3 comme R2 ou MinIO) |
| `gs://` | `gcs_access_id`, `gcs_secret_key` (une clé HMAC) |
| `az://` | `azure_account_name`, `azure_account_key` |

**Les fichiers SQLite et DuckDB distants sont en lecture seule.** Le moteur DuckDB les attache sur place avec `READ_ONLY`, et une table sur l'un d'eux n'offre ni insert, ni update, ni delete. Sur un moteur qui n'attache pas SQLite, un fichier SQLite distant est lu par une connexion DuckDB temporaire qui l'attache en lecture seule, et ses lignes sont déposées comme d'habitude.

**Téléverser un fichier.** Dans le formulaire d'une source `sqlite`, `duckdb`, `csv` ou `parquet`, téléversez le fichier au lieu de saisir un chemin. Le fichier est écrit en flux sur le disque, jamais gardé en mémoire, dans le dossier de l'organisation sous `files/<source id>/<file name>`, et le chemin de la source pointe vers lui.

- **Remplacer.** Un nouveau téléversement prend la place du fichier précédent, quel que soit son nom, et la source est provisionnée à nouveau pour que la lecture suivante voie le nouveau fichier.
- **Supprimer.** Supprimer la source supprime son fichier téléversé. Rien d'autre ne le supprime.
- **Qui.** Seuls les rôles dotés de la capacité `source_registration` peuvent téléverser.
- **Taille maximale.** Le réglage `sources.max_upload_bytes` (environnement `PROVISA_SOURCES_MAX_UPLOAD_BYTES`) plafonne le fichier, 1 Gio (1073741824 octets) par défaut, minimum 1, lu au début d'un téléversement. Un fichier plus grand est refusé avec HTTP 413 en nommant la limite, et rien n'en est conservé.
- **Chemin.** Tant que le chemin est le fichier téléversé de la source, le champ de chemin du formulaire est en lecture seule.
- **Noms.** L'id de la source et le nom du fichier ne peuvent contenir que des lettres, des chiffres, `.`, `_` et `-`.
- **Stockage.** Un fichier téléversé est stocké comme tout fichier de l'organisation : dans le dossier de l'organisation, chiffré quand ce dossier l'est, et visible par chaque nœud sur un montage partagé.

**Télécharger un fichier.** Une source `csv` ou `parquet` peut plutôt recevoir son fichier par téléchargement. Choisissez **Download a copy** dans le formulaire de la source et nommez un fichier : un chemin sur le serveur, une adresse `https://` ou une adresse `s3://` lue avec les identifiants que le formulaire conserve pour le stockage. Provisa diffuse le fichier par le chemin de téléversement vers `files/<source id>/<file name>` dans le dossier de l'organisation, avec la même limite de taille, le même stockage et le même remplacement qu'un téléversement, et la source lit cette copie.

- **Quand il est récupéré à nouveau.** Le TTL de cache de la source en décide. Une table construite à partir de la source récupère d'abord le fichier à nouveau dès que son TTL est écoulé depuis la copie. Avec un TTL de -1, le fichier est récupéré une fois et conservé.
- **Chemins sur le serveur.** Un chemin du serveur doit être un fichier sous un répertoire listé dans le paramètre `sources.download_roots` (environnement `PROVISA_SOURCES_DOWNLOAD_ROOTS`), une fois ses liens symboliques suivis. Aucun n'est listé par défaut. Un chemin hors de ces répertoires est refusé en le nommant, et rien n'est copié.
- **Plusieurs organisations.** Sur un serveur de plusieurs organisations (`multitenancy: true`), un chemin du serveur est refusé en le nommant quel que soit le paramètre, et seuls `https://` et `s3://` sont proposés. Une adresse dont l'hôte se résout dans le propre réseau du serveur (privé, loopback ou link-local) est refusée en la nommant aussi, à chaque redirection.
- **Sa table, en brouillon.** À la création de la source, le formulaire propose de créer sa table aussitôt, en brouillon, dans le domaine de votre choix. La table prend le nom de la source et est typée d'après le fichier comme Register Table le proposerait, et elle reste hors service jusqu'à ce qu'un steward la sorte du brouillon. L'option est activée par défaut.
- **Par Polly.** Donnez à Polly un chemin entièrement résolu vers un seul fichier CSV ou Parquet : elle propose la source avec son téléchargement et sa table en brouillon, et la crée une fois que vous confirmez. Un répertoire, un glob ou plusieurs fichiers deviennent plutôt une source de fichiers.

**Écritures dans un fichier SQLite ou DuckDB local, et verrous.** Une écriture prend le verrou du fichier et ne l'attend jamais. Quand un autre processus ou nœud détient le fichier, l'écriture est refusée, en nommant la source et en indiquant que son fichier est verrouillé.

- **SQLite.** L'écriture définit `PRAGMA busy_timeout = 0`, donc un fichier verrouillé échoue immédiatement.
- **DuckDB.** DuckDB ne partage un fichier qu'entre des ouvertures en lecture seule. L'attachement du moteur et la connexion propre de la source tiennent donc le fichier en lecture seule, et chaque nœud le lit en même temps. Une écriture met en pause les détenteurs de ce processus, ouvre le fichier en lecture-écriture pour cette seule instruction, puis le ferme. Si l'ouverture ne peut pas prendre le verrou, l'écriture est refusée.

**Montages partagés.** Dans un dossier d'organisation chiffré dont le montage est partagé par plusieurs nœuds (réglage `org_files.shared_mount`), une écriture dans un fichier SQLite ou DuckDB de ce dossier est refusée d'emblée, en nommant la source. La couche de chiffrement des dossiers (gocryptfs) ne transmet pas les verrous de fichiers aux autres nœuds, donc rien n'empêcherait deux nœuds d'écrire en même temps. Les lectures fonctionnent toujours.

Un dossier partagé sans chiffrement doit être monté avec des verrous qui atteignent chaque nœud : un montage NFS avec le verrouillage activé, ni `nolock` ni `local_lock`. Aucune sonde ne le vérifie ; c'est une exigence de déploiement.

**Robot d'exploration de fichiers (source `files`).** Il fait pointer `path` vers un motif glob, le parcourt récursivement et enregistre le répertoire comme catalogue fédéré de tables. Il lit de nombreux formats sur de nombreux transports :

| Formats | Transports |
| --- | --- |
| CSV, TSV, JSON, YAML, Excel (XLS/XLSX), Parquet, Arrow, et documents convertis en tables (HTML, Markdown, DOCX, PPTX) | Système de fichiers local, HTTP(S), `s3://`, `hdfs://`, `ftp://`/`ftps://`, `sftp://`, `iceberg://`, SharePoint (REST et Microsoft Graph) |

```yaml
- id: sales_files
  type: files
  path: s3://bucket/sales/**/*.csv   # glob; local and http(s):// also supported
```

Une source `files` ne lit que ce qui se trouve sous son chemin :

- **Un chemin qui nomme un fichier** ne contient que ce fichier. Pour lire les fichiers voisins, donnez le dossier.
- **Le motif de fichiers d'une table** est relatif au dossier de la source. Un motif qui sort du dossier, nomme un emplacement à lui ou contient `${` est refusé.
- **Un lien qui mène hors du dossier** n'est pas suivi. Une table atteinte par un tel lien est refusée, et le message nomme le lien. Les autres tables de la source restent lisibles.

Toute source `files` peut aussi déclarer un `crawl` dans son mapping, avec les mêmes réglages que ceux listés sous [Wikipedia](#wikipedia). La source lit alors d'abord des pages web et dépose chaque tableau de données HTML et chaque fichier CSV, TSV, Excel, JSON, DOCX ou PPTX lié dans son répertoire sous forme de table. Un crawl ne dépose pas de fichiers Parquet. Téléchargez le fichier et enregistrez-le comme source `parquet`.

Une source `files` ne lit pas un fichier Parquet dont une colonne est compressée avec Brotli, pas plus que les sources `files` et `parquet` du moteur Trino. La source est refusée en nommant le fichier et la colonne, et l'est aussi celle dont Provisa ne peut pas ouvrir les fichiers Parquet pour les vérifier. Écrivez le fichier avec zstd ou snappy, ou enregistrez-le comme source `parquet` sur le moteur DuckDB.

#### Classeurs Excel {: #excel-workbooks }

Une feuille peut contenir plusieurs tables. Le lecteur prend d'abord les propres tables Excel du classeur (**Format as Table**) et ses plages nommées. Il cherche ensuite dans le reste de chaque feuille des blocs de cellules : deux lignes vides terminent une table, et deux colonnes vides séparent des tables côte à côte. Dans chaque bloc, il trouve une ligne de titre, des lignes d'en-tête et des lignes de données. Une table est nommée `<file>__<sheet>`, suivi de `_<title>` quand une ligne de titre la surmonte.

Quand un classeur est mal lu, donnez des indications à la source sous **Excel tables** dans son formulaire. Chaque indication affiche Auto-detect tant que vous ne donnez pas de nombre.

| Indication | Ce qu'elle fixe | Auto |
| --- | --- | --- |
| Header rows | Le nombre exact de lignes d'en-tête | détecté |
| Most header rows | Le plus grand nombre de lignes lues comme en-têtes | 3 |
| Blank rows between tables | Combien de lignes vides de suite terminent une table | 2 |
| Blank columns between tables | Combien de colonnes vides de suite séparent des tables | 2 |
| Fewest columns | Le plus petit nombre de colonnes d'une table | 2 |
| Fewest data rows | Le plus petit nombre de lignes de données d'une table | 1 |
| Range | Les cellules exactes d'une table, comme `Sheet1!A3:F200` | aucune |

Une indication placée en haut s'applique à chaque classeur de la source. Sous **For one workbook or table**, vous pouvez en définir une pour un seul classeur par son nom de fichier, ou pour une seule table par son nom ; cette indication l'emporte sur celle du dessus. Les indications de lignes vides et de colonnes vides s'appliquent à un classeur, et une plage s'applique à une table, qui prend le nom que vous lui donnez. Dans la configuration, les indications sont le `mapping.excel_hints` de la source :

```yaml
- id: books
  type: files
  path: /data/books/**
  mapping:
    excel_hints:
      max_header_rows: 1
      workbooks:
        watch_list.xlsx: {column_gap: 1}
      tables:
        report__totals: {range: "summary!H3:K20", header_rows: 2}
```

Une indication que le lecteur ne prend pas est refusée à l'enregistrement de la source, et le message la nomme.

Sur le moteur DuckDB, `files` est lu nativement, avec une vue de scan `read_csv_auto` par `<table>.csv` sous le répertoire résolu. Sur un moteur sans connecteur `files` propre, les lignes atterrissent via le même serveur pgwire Calcite livré avec le connecteur (`pgwire-file`) qu'utilisent sharepoint et splunk. Voir [Connecteurs SaaS d'entreprise](#enterprise-saas-connectors) ci-dessous.

#### Logs {: #logs }

Un journal est lu dans une table, une ligne par enregistrement. Il y a deux endroits où en configurer un :

- **Le journal d'une source enregistrée** est activé sur cette source, et c'est une table de plus parmi les siennes. Les sources PostgreSQL et Snowflake ont l'interrupteur.
- **Une source `logs`** lit un journal à partir de fichiers du serveur Provisa. Utilisez-la pour un journal qui n'appartient à aucune source enregistrée : celui d'une application, d'un serveur web ou d'un système.

**Le journal d'une source enregistrée.** Dans le formulaire Sources, ouvrez l'onglet Settings de la source et activez **Read this source's statement log**. L'onglet montre alors la table du journal, combien de lignes elle a, quand elle a été lue pour la dernière fois et, si la dernière lecture a échoué, pourquoi. Dans un fichier de configuration, le journal se trouve sous `log` dans le `mapping` de la source :

```yaml
sources:
  - id: orders-pg
    type: postgresql
    # host, port, database, username, password
    mapping:
      log:
        query:
          on: true
          glob: /var/log/postgresql/*.csv   # the files the server writes its log to
  - id: warehouse
    type: snowflake
    # host, database, username, password, federation_hints
    mapping:
      log:
        query:
          on: true
          credential:                       # optional: a login for this log only
            username: LOG_READER
            password: ${secret:SF_LOGS}
            role: AUDITOR
```

| Source | Lit | Accepte |
| --- | --- | --- |
| `postgresql` | Les propres fichiers de journal de PostgreSQL : `.csv`, `.json` ou `.log` simple, reconnus au nom de fichier du glob, ou par `format` | `glob`, `format`, `line_prefix` |
| `snowflake` | `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY` | `credential` |

La table est enregistrée dans le domaine `ops` sous le nom `<source>_query_log`, les tirets de l'id de la source étant écrits en tirets bas : `orders-pg` donne `orders_pg_query_log`. Elle décrit sa source sans qu'on ait à le lui dire. Ses fichiers ou son historique sont vérifiés pour de nouveaux enregistrements toutes les 5 minutes pour PostgreSQL et toutes les heures pour Snowflake ; réglez le Cache TTL de la table pour changer cela. Ce que vous réglez sur la table reste quand les paramètres du journal changent.

Désactivé, le journal n'est pas lu, et la table garde les lignes qu'elle a. Réactivé, il est lu à partir de là où il s'était arrêté. La table ne peut pas être supprimée seule ; elle disparaît quand sa source est supprimée.

`line_prefix` est le `log_line_prefix` du serveur, pour ses fichiers de journal simples ; le formulaire ne le demande que lorsque les fichiers sont simples, d'après le format choisi ou leur nom. Chaque partie du préfixe qui nomme quelque chose, comme `%u` pour l'utilisateur, devient une colonne. Omettez-le quand le serveur utilise la valeur par défaut de PostgreSQL, `%m [%p] `.

L'historique de Snowflake est lu par la propre connexion de la source, avec l'identifiant de la source. Cet identifiant doit avoir accès au schéma `ACCOUNT_USAGE` de la base `SNOWFLAKE`. Un `credential` donne au journal son propre identifiant, avec son propre `warehouse` et son propre `role` si vous les nommez. Il sert à lire ce journal et à rien d'autre, de sorte que l'identifiant de la source peut se passer du privilège. Le mot de passe doit être une référence à un secret.

Une actualisation de l'historique de Snowflake reprend à partir du dernier `END_TIME` qu'elle a lu, moins 45 minutes, car Snowflake peut ajouter une instruction à la vue jusqu'à ce délai après sa fin. Une instruction lue deux fois forme une seule ligne, d'après son `QUERY_ID`. S'il manque à la vue une colonne que Provisa lit, l'actualisation échoue et nomme la colonne.

L'enregistrement de la source essaie une fois l'historique de Snowflake. La source est enregistrée même quand son journal ne peut pas être lu, et un message en donne la raison. Vous recevez aussi un message quand le journal correspond à un fichier qu'un autre journal lit.

**Un journal lu à partir de fichiers.** Une source `logs` désigne les fichiers par un chemin complet ou un glob, et le format dans lequel ses enregistrements sont écrits. Un enregistrement que le format ne sait pas lire est conservé, avec son texte brut et la raison, et n'est jamais écarté.

```yaml
sources:
  - id: mac-install-log
    type: logs
    mapping:
      glob: /var/log/install.log*   # the live file and its rotated, compressed copies
      format: macos_install
```

Un journal de fichiers accepte `glob` et `format`, ainsi que `pattern` et `record_start`, que seul le format `regex` accepte. Une clé que le mapping ne connaît pas est refusée nommément.

```yaml
    mapping:
      glob: /var/log/myapp/*.log
      format: regex
      pattern: '(?P<ts>\S+ \S+) (?P<level>[A-Z]+) (?P<message>.*)'
      record_start: '\d{4}-\d{2}-\d{2} '   # a stack trace joins the line it follows
```

Une source `logs` contient un seul journal. Une liste de journaux (`logs`) et un journal lu par l'intermédiaire d'une autre source (`via`) sont refusés nommément, avec un renvoi vers la source qui contient le journal.

**Le journal d'une base de données non enregistrée.** Cela se configure uniquement dans un fichier de configuration. Mettez `preset: postgresql` à la place d'un format, et nommez la base de données dans `describes`. Le preset indique quelles colonnes contiennent l'instruction, quand elle s'est exécutée et qui l'a exécutée. Il accepte `format` et `line_prefix` comme ci-dessus.

```yaml
    mapping:
      preset: postgresql
      glob: /var/log/billing/*.csv
      describes: billing        # the id the database would be registered under
```

Dans le formulaire Sources, une telle source montre son journal, la base de données qu'il décrit et son préfixe de ligne, et les enregistre sans les modifier ; ses fichiers et son format peuvent y être modifiés. Quand une source est enregistrée sous cet id, son panneau propose, au-dessus de ses onglets, d'attacher le journal. **Attach the log** en fait le journal propre de cette source : la table garde son nom, ses paramètres et ses lignes, le journal est lu à partir de là où il en était, et la source `logs` est supprimée.

**Un journal qui se trouve déjà dans une table.** `kind`, `describes` et le mappage des colonnes appartiennent à la table, si bien qu'une table de n'importe quelle source peut les porter, sous `log` dans le fichier de configuration :

```yaml
tables:
  - source_id: ops-pg
    table: statement_history
    log:
      kind: query
      describes: orders-pg
      mapping:
        statement_text: sql_text
        executed_at: ran_at
```

Dans le formulaire Sources, une source Logs apparaît comme « Log files » sous File. Le formulaire demande les fichiers et leur format, et renvoie vers chaque source PostgreSQL ou Snowflake enregistrée, où le journal propre de cette source s'active. Si vous choisissez un format PostgreSQL, le formulaire indique qu'il s'agit du journal d'une base de données, et renvoie vers les sources PostgreSQL enregistrées et vers une nouvelle. Vous pouvez quand même l'enregistrer : le journal est alors une simple table de ses enregistrements, qui ne décrit aucune base de données.

Le bouton **Preview** montre, avant tout enregistrement, les fichiers auxquels correspond le glob, les colonnes que donne le format et les 20 premières lignes du fichier le plus récent. Le journal d'une source PostgreSQL a le même bouton.

**Le glob.** Il doit être un chemin complet ; `~` est développé, et un chemin relatif est refusé (« name the files by their full path »). Il est évalué avec `glob` de Python en mode non récursif : `**` se comporte donc comme `*` et correspond à l'intérieur d'un seul niveau de répertoire. Seuls les fichiers ordinaires sont retenus, dans l'ordre des noms. Un fichier vide est ignoré tant qu'il n'a pas d'octets. Le glob peut nommer une variable d'environnement, comme dans `${env:LOG_DIR}/*.log`. La source garde la référence telle qu'elle est écrite et la résout à chaque lecture des fichiers ; une variable non définie est refusée par son nom.

**Les colonnes propres à chaque ligne.** Dans un journal de fichiers, elles précèdent les colonnes du format :

| Colonne | Type | Contient |
| --- | --- | --- |
| `_file_id` | text | L'identité du fichier : une somme de contrôle de ses 4096 premiers octets, décompressés |
| `_file_name` | text | Le chemin sous lequel l'enregistrement a été lu |
| `_line_offset` | bigint | Décalage en octets de la première ligne de l'enregistrement dans le texte décompressé |
| `_entry` | bigint | Quelle entrée de l'enregistrement est la ligne : 0, sauf pour un enregistrement par lot comme le `Records` d'un fichier CloudTrail |
| `_raw` | text | L'enregistrement tel qu'il a été écrit |
| `_parse_error` | text | Pourquoi l'enregistrement, ou l'une de ses valeurs, n'a pas pu être lu ; NULL quand il l'a été |
| `_landed_at` | timestamp | Quand la ligne est arrivée |

`_file_id`, `_line_offset` et `_entry` forment la clé de la ligne : un enregistrement lu deux fois reste une seule ligne.

**Formats et préréglages.** La liste des formats les regroupe par famille ; le dernier choix, `regex`, est votre propre motif.

| Famille (libellé du formulaire) | Noms de formats |
| --- | --- |
| Common formats | `rfc3164`, `rfc5424`, `macos_install`, `clf`, `combined`, `jsonl`, `logfmt`, `w3c`, `cef`, `gelf` |
| Amazon Web Services | `aws_alb`, `aws_nlb`, `aws_elb`, `aws_cloudfront`, `aws_s3_access`, `aws_cloudtrail`, `aws_vpc_flow`, `aws_waf`, `aws_route53_resolver` |
| Databases and runtimes | `postgresql_stderr`, `postgresql_csvlog`, `postgresql_jsonlog`, `mysql_error`, `mysql_slow`, `mongodb`, `redis`, `log4j2_default`, `logback_default`, `python_logging` |
| Google | `gcp_cloud_logging`, `android_logcat`, `chrome_net_export` |
| Containers and Linux | `kubernetes_cri`, `journald_json`, `linux_auditd`, `linux_dmesg` |
| Microsoft | `ms_iis`, `ms_windows_firewall`, `ms_dns_debug`, `ms_dhcp_audit`, `ms_exchange_tracking`, `ms_sqlserver_errorlog`, `azure_storage_analytics`, `azure_monitor`, `windows_evtx` |
| Network security monitoring | `zeek_tsv`, `zeek_json`, `suricata_eve`, `snort_fast` |
| Web servers and proxies | `nginx_error`, `apache_error`, `haproxy_http`, `squid_access`, `envoy_access`, `caddy_access`, `traefik_access` |
| Your own | `regex` |

Cela fait 56 formats intégrés et `regex`.

**Comment un format obtient ses colonnes.** Les formats obtiennent leurs colonnes de quatre façons.

- **Colonnes fixes.** La plupart des formats énoncent leurs colonnes et leurs types. `rfc3164`, par exemple, donne `timestamp`, `facility`, `severity`, `host`, `process`, `pid` et `message` ; `facility` et `severity` sont calculés à partir de la valeur `<PRI>`. Une ligne syslog BSD ne porte pas d'année : l'année est donc celle de la dernière écriture du fichier, ou l'année précédente quand le mois de la ligne est postérieur à celui de cette écriture.
- **Champs nommés par l'enregistrement.** `jsonl` et `logfmt` tirent leurs colonnes des champs vus dans les premières lignes des fichiers (paramètre `logs.preview_lines`, 1000 par défaut). Chaque colonne reçoit le type le plus étroit où tiennent toutes les valeurs vues : boolean, puis integer, float, timestamp et json, sinon text. Un champ que porte un enregistrement ultérieur et qu'aucune colonne n'a va dans une colonne json `extra`.
- **Champs nommés par un en-tête.** `w3c` et les préréglages bâtis dessus lisent la ligne `#Fields:` de chaque fichier ; `date` et `time` sont réunis en une seule colonne `timestamp`. `aws_cloudfront`, `ms_iis`, `ms_windows_firewall`, `ms_exchange_tracking` et `zeek_tsv` lisent de la même façon les lignes d'en-tête `#`, et `aws_vpc_flow` lit une ligne d'en-tête qui commence par `version`. L'endroit où une ligne d'en-tête a été lue reste attaché au fichier : un fichier lu plus loin plus tard conserve donc ses champs.
- **`regex`.** Chaque groupe nommé, tel que `(?P<level>…)`, est une colonne de type text.

L'écran Register Table liste ces colonnes avec leurs types et marque la clé. Quand les lignes sont lues, chaque valeur est convertie vers le type que sa colonne a dans la table enregistrée : un type modifié à cet endroit est donc celui qui s'applique. Une valeur que sa colonne ne peut pas contenir devient NULL, et sa raison va dans `_parse_error`.

Un enregistrement plus long que `logs.max_line_bytes` (65536 par défaut) garde ses premiers octets dans `_raw` et n'est pas analysé ; `_parse_error` donne sa longueur. Un fichier qui commence par une marque d'ordre des octets UTF-8 ou UTF-16 est lu dans cet encodage, et tout autre fichier en UTF-8.

**Enregistrements sur plusieurs lignes.** Un format doté d'un motif de début d'enregistrement fait un enregistrement d'une ligne qui y correspond plus toutes les lignes suivantes qui n'y correspondent pas. Une stack trace reste avec son exception, et une entrée de requête lente reste entière. Les lignes avant la première correspondance forment un enregistrement à part ; le format le refuse en général, et la ligne est conservée. Les formats intégrés dotés d'un début d'enregistrement sont `rfc3164`, `macos_install`, `aws_cloudtrail`, `postgresql_stderr`, `postgresql_csvlog`, `mysql_error`, `mysql_slow`, `log4j2_default`, `logback_default`, `python_logging`, `chrome_net_export`, `ms_sqlserver_errorlog` et `azure_monitor`. Avec `regex`, définissez `record_start` vous-même.

Deux formats lisent eux-mêmes leurs enregistrements au lieu de les lire ligne par ligne. `kubernetes_cri` réunit en un seul enregistrement les lignes partielles (`P`) que le runtime a découpées, et `windows_evtx` lit le fichier binaire `.evtx`.

Un fichier encore en cours d'écriture est lu jusqu'à sa dernière ligne complète. Pour un format multiligne, il est lu jusqu'au début de son dernier enregistrement, que la ligne suivante peut prolonger. Une fois que le fichier a passé 2 secondes sans écriture, ce dernier enregistrement est tenu pour complet.

**Rotation.** Un fichier est reconnu à une somme de contrôle de ses 4096 premiers octets, décompressés, et non à son nom. Quand `system.log` passe en rotation vers `system.log.0` puis est compressé en `system.log.0.gz`, chaque copie est le même fichier. La lecture reprend à l'octet qu'a atteint la dernière lecture : aucune ligne n'est donc lue deux fois.

- La compression est reconnue aux premiers octets du fichier, jamais à son nom : gzip et bzip2. Un fichier compressé est traité comme complet.
- Une copie en rotation et sa jumelle compressée, toutes deux désignées par le glob, sont lues une fois, depuis la compressée.
- Un fichier trouvé plus court que le décalage déjà lu a été tronqué : c'est un nouveau fichier, lu depuis son début. Les lignes de l'ancien restent.
- Les fichiers de moins de 4096 octets qui commencent de la même façon se distinguent par l'inode : ils restent donc deux fichiers.
- Un fichier que le glob ne désigne plus est oublié ; ses lignes restent comme historique.

**Rafraîchissement et livraison en direct.** Une table Logs est une réplique. Rien ne surveille les fichiers. À la place, quand le signal de changement de la source est `probe` ou `ttl_probe`, sa sonde calcule un condensat du chemin, de l'inode, de la taille et de la dernière écriture de chaque fichier désigné ; quand le condensat diffère, un rafraîchissement est demandé. Les types de sonde qu'accepte une source Logs sont `hash` et `none`.

Un rafraîchissement ne lit que ce qui est nouveau. Chaque fichier est lu à partir de là où s'est arrêté le dernier passage, et les lignes sont écrites par leur clé, 5000 à la fois, avant que la nouvelle position soit conservée. Un passage qui s'arrête entre les deux étapes relit ces enregistrements, ce qui laisse les mêmes lignes. Chaque passage estampille ses lignes dans `_landed_at`, la colonne que la livraison en direct utilise comme filigrane. Une définition de table modifiée entraîne une reconstruction complète, qui lit chaque fichier depuis son début.

**Racines autorisées.** Le paramètre d'opérateur `logs.allowed_roots` liste les répertoires dans lesquels un glob peut se résoudre. Sa valeur par défaut est `["/var/log"]` ; c'est une liste de la carte Security d'Admin → Paramètres, qui se règle aussi par `PROVISA_LOGS_ALLOWED_ROOTS`, et toute modification demande confirmation. Chaque racine est résolue après développement de `~` et suivi des liens symboliques.

Deux contrôles s'appliquent. La partie fixe du glob, jusqu'à son premier caractère générique, doit se résoudre dans une racine ; cela est vérifié à l'enregistrement de la source, puis à chaque aperçu et à chaque lecture. Chaque fichier désigné doit aussi se résoudre dans une racine une fois ses liens symboliques suivis : un lien symbolique qui sort de `/var/log` est donc refusé. Le refus nomme le chemin, ce vers quoi il s'est résolu et les racines autorisées :

```text
/home/me/app.log resolves to /home/me/app.log, outside the directories log files may be read from: /var/log
```

À l'enregistrement, le code est `schema.logs_path_refused`, ou `schema.log_path_refused` pour le journal d'une source enregistrée ; à l'aperçu, c'est un 403 avec `logs.path_refused`.

**Refus en mode hébergé (SaaS).** Un déploiement qui héberge plusieurs organisations ne lit aucun fichier de journal qui lui soit propre. Chaque contrôle de chemin refuse en premier, à l'enregistrement, à l'aperçu et à la lecture, avec « `<path>`: a server that holds many organizations reads no log file of its own ». Les fichiers appartiennent au serveur, non à une organisation en particulier : aucun locataire ne peut donc les lire. Le déploiement sait s'il héberge plusieurs organisations d'après son état de multilocation.

#### Jeux de données Kaggle {: #kaggle-datasets }

Kaggle est un site de téléchargement de fichiers de données. Un jeu de données Kaggle que vous ajoutez s'enregistre comme source `files`, et vous l'interrogez comme n'importe quelle autre source `files`.

**Ajouter un jeu de données.** Ouvrez Sources → Abonnements → Kaggle. Le formulaire fonctionne en deux étapes, car la recherche de jeux de données de Kaggle exige un jeton : le sélecteur n'apparaît qu'une fois le vôtre validé.

1. **Jeton.** Saisissez un jeton d'API Kaggle et cliquez sur « Valider ». La validation appelle `POST https://www.kaggle.com/api/v1/datasets/create/new` avec un corps vide. Un `401` signifie que le jeton n'est pas valide, toute autre réponse qu'il l'est. Kaggle vérifie le corps vide avant de créer quoi que ce soit, donc rien n'est enregistré.
2. **Sélecteur.** Un champ de recherche interroge `GET /api/v1/datasets/list` pendant la saisie, et chaque résultat montre le titre et la description du jeu de données. Choisissez-en un, puis cliquez sur « Add Dataset ».

« Add Dataset » télécharge le paquet depuis `GET /api/v1/datasets/download/{owner}/{ref}`, décompresse ses fichiers CSV et Parquet dans `<PROVISA_DATA_DIR>/kaggle/<owner>/<ref>/<file-stem>/<file-name>` et crée **une** source `files` dont le `path` est ce répertoire racine. Le serveur ne stocke jamais le jeton.

Enregistrez ensuite les tables voulues sur l'écran Register Table habituel. Chaque fichier y figure comme sa propre table, comme pour toute autre source `files`.

**CSV et Parquet seulement.** Un paquet qui contient un fichier `.sqlite` ou `.db` est refusé avec une erreur qui le dit. Seuls les fichiers CSV et Parquet sont préparés.

**Rafraîchir.** Quand Kaggle publie une nouvelle version d'un jeu de données, appelez la mutation GraphQL `refreshKaggleSource` avec l'ID de la source et un jeton valide. Elle prépare de nouveau les fichiers sur place et vide le cache du point de terminaison de fichiers, afin que la requête suivante prenne en compte tout changement de schéma. `kaggle_owner` et `kaggle_ref`, conservés dans `federation_hints` à la création de la source, indiquent quel jeu de données récupérer.

**Pas de YAML propre.** Une source Kaggle ne se crée que par le formulaire des sources. Exportée en YAML, elle apparaît comme `type: files` avec `kaggle_owner` et `kaggle_ref` dans `federation_hints`. Pour la récupérer à nouveau depuis Kaggle, il faut le rafraîchissement dans l'interface ou la mutation `refreshKaggleSource`. Dans un environnement isolé, faites pointer le `path` du YAML vers un répertoire que vous avez préparé vous-même.

#### Wikipedia {: #wikipedia }

Wikipedia parcourt les pages que vous nommez. Chaque tableau de données d'une page, et chaque fichier CSV, TSV, Excel ou JSON lié, devient une table de la source. Comme Kaggle, elle s'enregistre comme source `files` avec un `crawl` dans son mapping. L'ajouter n'enregistre rien. Un steward enregistre les tables voulues via l'écran normal Register Table.

**Champs de configuration.**

| Champ | Par défaut | Signification |
| --- | --- | --- |
| Pages to start from | aucun (obligatoire) | Une par ligne : un titre de page, ou l'adresse d'une page de l'édition choisie |
| Language edition | `en` | Le code de l'édition, par exemple `en`, `de` ou `ja` |
| Link depth | `1` | À combien de liens d'une page de départ on lit ; `0` ne lit que les pages de départ |
| Page limit | `25` | Le plus grand nombre de pages qu'un parcours lit |
| Contact | vide | Envoyé avec chaque requête pour que Wikipedia puisse vous joindre, comme l'exige sa politique |
| Follow "See also" links | désactivé | Désactivé, cette section est exclue de l'article |
| What this edition calls its "See also" section | vide | Demandé seulement quand la case ci-dessus est désactivée et que Provisa ne peut pas nommer la section pour l'édition choisie. Le titre de la section tel qu'une page l'affiche, par exemple `Voir aussi` |
| Directory for the crawl's files | vide | Où les tables et les fichiers de données sont écrits. Vide : `<PROVISA_DATA_DIR>/crawl/<source id>` |

Provisa connaît l'intitulé « See also » de ces éditions : `en`, `de`, `es`, `it`, `pt`, `nl`, `pl`, `sv`, `ja`, `zh`, `ru`. Pour toute autre édition avec « See also » désactivé, le formulaire demande comment l'édition nomme cette section ; saisissez son titre tel qu'une page l'affiche (par exemple `Voir aussi`). Une source enregistrée sans lui est refusée (`wikipedia.see_also_heading_needed`).

**Quels liens sont suivis.** Un lien est retenu d'après ce que le balisage de la page dit de lui, jamais d'après un nom dans son adresse, car de tels noms diffèrent dans chaque édition linguistique et figurent aussi dans des titres ordinaires.

- Suivis : les liens vers d'autres articles situés dans le texte, les listes et les tableaux de données de l'article. La marque du balisage est `a[rel='mw:WikiLink']`.
- Non suivis : les pages pas encore écrites, la page elle-même, les recherches de sources d'ouvrages, les pages de fichiers, les autres wikis et les sites externes.
- Pas lus du tout (retirés avant que les liens et les tableaux soient collectés) : les boîtes de navigation, les infobox, les notes et références, les catégories, la table des matières, les images et les messages de maintenance.
- Pas lus sauf si vous activez l'option : la section « See also ».

Seuls les tableaux que les éditeurs marquent comme tableaux de données (`table.wikitable`) deviennent des tables, et un tableau de moins de 2 lignes n'est pas proposé.

**Réglages avancés du parcours.** Le formulaire les garde réduits sous « Crawl settings » et affiche chacun avec sa valeur par défaut ; laissez un champ vide pour la conserver. Dans un mapping `files`, les mêmes noms vont sous `crawl:`, et un nom hors de cette liste est refusé.

| Réglage | Valeur par défaut pour Wikipedia | Signification |
| --- | --- | --- |
| `start_urls` | les pages que vous avez nommées | Pages d'où part le parcours |
| `max_depth` | `1` | Profondeur de liens |
| `max_pages` | `25` | Limite de pages |
| `request_delay` | `1 seconds` | Délai entre les requêtes |
| `user_agent` | `Provisa/<version> (+https://provisa.dev) file-crawler`, avec votre contact ajouté | Le nom que le parcours se donne |
| `content_selector` | `#mw-content-text .mw-parser-output` | Sélecteur CSS : les liens et les tableaux ne sont lus qu'à l'intérieur |
| `remove_selectors` | la liste des parties décrites plus haut | Sélecteurs CSS des parties exclues. L'indiquer remplace toute la liste, y compris la règle « See also » |
| `link_selector` | `a[rel='mw:WikiLink']` avec exclusions | Sélecteur CSS auquel un lien doit correspondre pour être suivi |
| `link_exclude_patterns` | vide | Expressions régulières ; un lien dont l'adresse en contient une n'est pas suivi |
| `follow_external_links` | `false` | Suivre les liens vers d'autres sites |
| `allowed_domains` | non défini | Domaines que le parcours peut visiter |
| `table_selector` | `table.wikitable` | Sélecteur CSS auquel un tableau doit correspondre |
| `generate_tables_from_html` | non défini | Si les tableaux HTML deviennent des tables |
| `html_table_min_rows` | `2` | Nombre minimal de lignes d'un tableau |
| `html_table_max_rows` | non défini | Nombre maximal de lignes d'un tableau |
| `allowed_file_extensions` | `csv`, `tsv`, `xlsx`, `xls`, `json` | Types de fichiers liés qui deviennent des tables |
| `html_cache_ttl` | `1 days` | Durée de conservation d'un parcours |
| `max_html_size` | non défini | Plus grande page lue, par exemple `10MB` |
| `max_data_file_size` | non défini | Plus grand fichier de données lu, par exemple `100MB` |

**Nommage des tables.** Une table explorée s'appelle `<page>__<name>`. Le nom est la légende (caption) de la table ou, à défaut, le dernier titre au-dessus d'elle ; une table sans l'un ni l'autre devient `table_1`, `table_2`, etc. Les deux parties passent en minuscules, et chaque suite d'autres caractères devient `_`. Par exemple, une table sous le titre « Tallest buildings » de la page `List_of_tallest_buildings` devient `list_of_tallest_buildings__tallest_buildings`. Un fichier de données lié garde son propre nom.

**Rafraîchissement.** Un parcours est conservé pendant la période de cache, `1 days` par défaut (`html_cache_ttl`). Les pages ne sont récupérées de nouveau qu'une fois ce délai écoulé.

### Observabilité et autres {: #observability-other }

`prometheus` dispose d'un connecteur Trino (propriétés construites à partir du DSL de mapping du type). `google_sheets` est un type de source enregistré sans connecteur Trino, qui se matérialise via le pipeline de cache d'API.

| Type de source | Nom du connecteur | Mutations |
| ------------ | ----------------- | ----------- |
| `google_sheets` | — (matérialisé) | Non |
| `prometheus` | prometheus | Non | Une métrique est une table et un échantillon est une ligne (`timestamp`, `value`, une colonne par étiquette) ; sur tout moteur sans connecteur en direct, Provisa lit l'API HTTP, avec les noms de métriques et étiquettes pour Register Table, `query_range` sur la plage de la table pour l'atterrissage

### Connecteurs SaaS d'entreprise {: #enterprise-saas-connectors }

Google Workspace et Microsoft 365 sont lus par des chargeurs qui leur sont propres ; voir [Google Workspace et Microsoft 365](#google-workspace-and-microsoft-365). SharePoint, Salesforce, ServiceNow, Jira, l'inventaire cloud et Splunk sont lus par des pilotes qui tournent dans leur propre processus et parlent le protocole PostgreSQL (`pgwire-sharepoint`, `pgwire-salesforce`, `pgwire-servicenow`, `pgwire-jira`, `pgwire-cloudops`, `pgwire-splunk`) ; aucun n'a donc de pilote direct. Sur les moteurs DuckDB, PostgreSQL et ClickHouse, le point de terminaison du pilote est attaché en direct comme un serveur PostgreSQL : Register Table liste les tables du connecteur depuis le catalogue attaché, les requêtes lisent le connecteur sur place, et filtres et projections lui sont poussés. Tous les autres moteurs déposent les lignes dans le magasin de matérialisation pour la fédération. Les paquets de pilotes sont récupérés par système et architecture depuis une version épinglée (`pgwire-<connector>-<version>-<os>-<arch>.tar.gz` ; macOS arm64, Linux x86_64, Windows x86_64). Un exploitant peut à la place indiquer, par connecteur, un dossier de paquet compilé pour cet hôte dans Admin → Paramètres → Serveurs des connecteurs (`connectors.<connector>.bundle_dir`) ; voir [Admin](admin.md). Les cinq connecteurs Trino (Jira n'en a pas) comparent toujours les noms sans tenir compte de la casse, comme chaque produit lui-même.

#### `sharepoint`

Les listes SharePoint sont énumérées comme des schémas et exposées comme des tables interrogeables. Deux méthodes d'authentification : `CLIENT_CREDENTIALS` (par défaut) et par certificat via un certificat PFX. Les valeurs secrètes de `mapping` sont résolues par le moteur de secrets avant d'atteindre le connecteur.

| Champ de la source | Propriété du connecteur | Remarques |
| --- | --- | --- |
| `base_url` ou `host` | `site-url` | URL du site SharePoint |
| `username` | `client-id` | Identifiant client de l'application Azure |
| `password` | `client-secret` | Secret client de l'application Azure |
| `database` | `tenant-id` | UUID du locataire Azure |
| `mapping.auth_type` | `auth-type` | `CLIENT_CREDENTIALS` (par défaut) ou `CERTIFICATE` |
| `mapping.certificate_path` | `certificate-path` | Chemin du PFX quand `auth_type: CERTIFICATE` ; doit être ABSOLU |
| `mapping.certificate_password` | `certificate-password` | Mot de passe du PFX ; la clé doit être présente, chaîne vide pour un PFX sans mot de passe |

L'authentification par certificat sur les moteurs autres que Trino porte deux règles supplémentaires, toutes deux appliquées lors de la construction de l'opérande `model.json` du serveur pgwire Calcite. `certificate_path` doit être absolu : le serveur s'exécute avec son répertoire de paquet comme répertoire de travail, donc un chemin relatif se résout à l'intérieur du cache runtime-deps et le PFX n'est pas trouvé. `certificate_password` doit être présent dans `mapping` même quand le PFX n'a pas de mot de passe, auquel cas c'est la chaîne vide. L'adaptateur Calcite rejette d'emblée un mot de passe nul, et une clé absente est traitée comme une erreur de configuration plutôt que silencieusement lue comme un mot de passe vide. Une valeur manquante ou relative lève `MissingConnectorConfig` en nommant le champ.

Lorsque le connecteur n'expose pas `information_schema.columns`, enregistrez la table avec des définitions de colonnes explicites (obtenues depuis l'API Microsoft Graph) via la mutation `registerTable`.

```yaml
- id: hr-sharepoint
  type: sharepoint
  base_url: https://kenstott.sharepoint.com
  username: ${env:SP_CLIENT_ID}
  password: ${env:SP_CLIENT_SECRET}
  database: ${env:SP_TENANT_ID}
  mapping:
    auth_type: CLIENT_CREDENTIALS
```

Authentification par certificat, avec le chemin absolu et le mot de passe toujours présent :

```yaml
- id: hr-sharepoint
  type: sharepoint
  base_url: https://kenstott.sharepoint.com
  username: ${env:SP_CLIENT_ID}
  database: ${env:SP_TENANT_ID}
  mapping:
    auth_type: CERTIFICATE
    certificate_path: /etc/provisa/certs/sharepoint.pfx
    certificate_password: ${env:SP_CERT_PASSWORD}
```

#### `salesforce`

Chaque sObject que les identifiants peuvent interroger est une table que le steward peut enregistrer (`Account`, `Opportunity`, objets personnalisés `*__c`) ; rien n'est enregistré automatiquement. Les colonnes et les types proviennent du describe du sObject. Les filtres, projections, tris et limites sont délégués à Salesforce sous forme de SOQL.

Une source Salesforce indique l'URL de connexion Mon domaine de l'organisation et un jeu d'identifiants complet, choisi par `mapping.auth_type`. L'URL de connexion est l'URL `https://…` complète (par exemple `https://acme.my.salesforce.com`) ; un hôte nu ou tout autre schéma est refusé, en nommant le champ. Un jeu incomplet est refusé à l'utilisation de la source, en nommant la valeur manquante. Chaque secret peut être une référence `${secret:…}` ou `${env:…}`. Un secret saisi en clair est stocké dans le coffre-fort de l'organisation, et la source conserve sa référence.

| Champ de la source | Propriété du connecteur | Remarques |
| --- | --- | --- |
| `base_url` ou `host` | `login-url` | L'URL Mon domaine de l'organisation (Configuration, puis Mon domaine). `login.salesforce.com` ne fonctionne pas avec le flux d'identifiants client |
| `username` | `client-id` | Clé client de l'application connectée |
| `password` | `client-secret` | Secret client de l'application connectée |
| `mapping.auth_type` | — | `CLIENT_CREDENTIALS` (par défaut), `USERNAME_PASSWORD` ou `ACCESS_TOKEN` |
| `mapping.sf_username`, `mapping.sf_password` | `username`, `password` | `USERNAME_PASSWORD` uniquement, avec la clé et le secret client |
| `mapping.security_token` | `security-token` | `USERNAME_PASSWORD` uniquement ; facultatif |
| `mapping.access_token`, `mapping.instance_url` | `access-token`, `instance-url` | `ACCESS_TOKEN` uniquement ; ni clé ni secret client |
| `mapping.api_version` | `api-version` | Facultatif, par exemple `v61.0` |

Pour `CLIENT_CREDENTIALS`, l'application connectée doit avoir *Enable Client Credentials Flow* et un utilisateur *Run As* ; chaque lecture et chaque écriture s'exécute avec les autorisations de cet utilisateur. Les organisations créées depuis Summer '23 bloquent par défaut le flux nom d'utilisateur et mot de passe.

**Lectures.** Sur Trino, la source est lue via le catalogue `salesforce`, qui ne fait que lire. Sur tout autre moteur, le moteur attache le serveur pgwire de la source et la lit sur place.

**Écritures.** `INSERT`, `UPDATE` et `DELETE` sur un sObject enregistré sont des mutations : gouvernées, auditées et traitées par environnement comme toute autre mutation. Sur tous les moteurs, Trino compris, une écriture s'exécute sur le serveur pgwire de la source ; sur Trino, ce serveur ne tourne que pour les écritures. Chaque instruction est envoyée à Salesforce et validée à son exécution : elle ne peut donc pas être annulée. Le serveur ne renvoie pas les lignes qu'il écrit, donc une instruction avec une clause `RETURNING` est refusée, et GraphQL n'offre aucun champ de mutation pour ces tables ; `INSERT`, `UPDATE`, `DELETE` et `COPY` en SQL sont les chemins d'écriture. Une écriture est une seule instruction simple sur une seule table : `INSERT … ON CONFLICT`, `UPDATE … FROM`, `DELETE … USING`, `MERGE` et `TRUNCATE` sont refusés, en nommant la forme. Une source SharePoint s'écrit de la même façon.

**Démarrage.** Avant d'accepter des connexions, le serveur de la source lit les colonnes de chaque sObject, environ quatre minutes pour une organisation qui en compte 1 200. Ce coût est payé une fois : les résultats de describe sont conservés dans le répertoire d'état propre à la source, sous le répertoire de données de l'instance. Le serveur est lancé quand la source est enregistrée ou chargée. Sur Trino, le catalogue `salesforce` garde ses propres résultats de describe, un répertoire par source sous `/data/trino/cache/salesforce-describe` dans le coordinateur ; le coût n'y est donc payé qu'une fois lui aussi, lorsque ce chemin est un volume qui survit au conteneur : le volume `trino_cache` de la pile compose, ou le volume de cache du coordinateur du chart Helm (`trino.coordinator.cache.persistence`). Tant qu'il n'accepte pas de connexions, Register Table affiche le connecteur comme en cours de démarrage, et une écriture reçoit le même message au lieu d'attendre.

```yaml
- id: sales-salesforce
  type: salesforce
  base_url: https://acme.my.salesforce.com
  username: ${env:SF_CONSUMER_KEY}
  password: ${env:SF_CONSUMER_SECRET}
  mapping:
    api_version: v61.0
```

Flux nom d'utilisateur et mot de passe :

```yaml
- id: sales-salesforce
  type: salesforce
  base_url: https://acme.my.salesforce.com
  username: ${env:SF_CONSUMER_KEY}
  password: ${env:SF_CONSUMER_SECRET}
  mapping:
    auth_type: USERNAME_PASSWORD
    sf_username: ops@acme.com
    sf_password: ${env:SF_PASSWORD}
    security_token: ${env:SF_SECURITY_TOKEN}
```

#### `servicenow`

Toutes les tables de l'instance peuvent être enregistrées, et rien ne l'est automatiquement. Une instance très utilisée compte des milliers de tables, donc Register Table les regroupe par thème. Chaque thème est le nom d'affichage d'un paquet ServiceNow, ou « (no package) » pour une table qui n'appartient à aucun. Chaque table est listée sous la forme `name — label`. Sélectionner une table lit ses colonnes depuis l'instance ; lister les tables ne le fait pas.

Une source ServiceNow indique l'URL complète `https://…` de l'instance ainsi qu'un nom d'utilisateur et un mot de passe. L'URL est prise depuis `base_url` ou `host` ; un hôte nu ou tout autre schéma est refusé, en nommant le champ (`instanceUrl`). Un nom d'utilisateur ou un mot de passe absent est refusé, en nommant le champ. Chaque valeur peut être une référence `${secret:…}` ou `${env:…}`. Un secret saisi en clair est stocké dans le coffre-fort de l'organisation, et la source conserve sa référence.

| Champ source | Propriété de l'adaptateur | Notes |
| --- | --- | --- |
| `base_url` ou `host` | `instanceUrl` | URL complète `https://…` de l'instance (par exemple `https://acme.service-now.com`). Un hôte nu ou un autre schéma est refusé |
| `username` | `username` | Nom d'utilisateur pour l'authentification de base |
| `password` | `password` | Mot de passe pour l'authentification de base |

**Lectures.** Sur Trino, la source est lue via le catalogue `servicenow`, qui ne fait que lire. Sur tout autre moteur, le moteur rattache le serveur pgwire de la source et la lit sur place. Seules les colonnes sélectionnées sont demandées à l'instance (`sysparm_fields`). Un filtre est envoyé à l'instance (`sysparm_query`) uniquement sous une forme que l'adaptateur a vérifiée contre une instance réelle ; tout autre filtre, ainsi que chaque tri et limite, est appliqué aux lignes lues.

Un champ de référence apparaît sous forme de deux colonnes : `<field>` contient le sys_id de l'enregistrement référencé et `<field>__display` contient la valeur d'affichage. Un champ vide est NULL. Un champ dont le type ne peut pas être mappé par l'adaptateur provoque une erreur nommant la table, le champ et le type.

La recherche de tables (langage naturel) correspond au nom, au libellé et au thème de chaque table. Une fois une table enregistrée, ses colonnes rejoignent la recherche.

**Cycle de vie du serveur.** Le serveur ne sert que les tables enregistrées depuis lui. Enregistrer ou supprimer une table redémarre le serveur et réapprovisionne la source sur le moteur ; une instruction arrivant pendant ce redémarrage échoue.

**Écritures.** `INSERT`, `UPDATE` et `DELETE` sur une table enregistrée sont des mutations : gouvernées, auditées et traitées par environnement comme toute autre mutation. Sur tous les moteurs, Trino compris, une écriture s'exécute sur le serveur pgwire de la source. Le serveur renvoie la ligne que l'instance détient après chaque écriture ; une clause `RETURNING` est donc acceptée et GraphQL propose des champs de mutation pour ces tables. Une écriture est une seule instruction sur une table : `INSERT … ON CONFLICT`, `UPDATE … FROM`, `DELETE … USING`, `MERGE` et `TRUNCATE` sont refusés, en nommant la forme.

**Import sets.** Quand une table possède un transform map actif vers elle, Register Table propose ses import sets, et le steward peut lier la table à l'un d'eux (une table avec plusieurs maps nomme chacun). Les insertions sur une table liée passent par l'Import Set API de l'instance et la transformation de ce map ; les insertions sur une table non liée, ainsi que chaque mise à jour et suppression, sont écrites directement dans la table. Une ligne que la transformation refuse est rejetée, en la nommant ; les lignes déjà écrites restent écrites. La liaison est vérifiée à l'enregistrement de la table : elle doit être l'import set d'un transform map actif vers la table, sur une source ServiceNow.

```yaml
- id: helpdesk-sn
  type: servicenow
  base_url: https://acme.service-now.com
  username: ${env:SN_USERNAME}
  password: ${env:SN_PASSWORD}
```

#### `jira`

Un site Jira Cloud est lu et écrit par son propre adaptateur Calcite. Une table d'une source Jira est un **formulaire** : un projet et un type de ticket, et les champs que lisent ses colonnes. Register Table liste chaque formulaire dont le compte peut créer un ticket, regroupés par projet ; sélectionner un formulaire lit ses champs depuis Jira, lister les formulaires ne le fait pas. Chaque formulaire a les colonnes `key` (sa clé primaire), `id`, `summary`, `status`, `created` et `updated`, puis une colonne par champ choisi, nommée comme l'adaptateur la nomme : le nom du champ en snake case (`Story Points` devient `story_points`). Un champ dont le nom est déjà celui d'une colonne est nommé par son identifiant de champ (`customfield_10099`), si bien que tout champ peut être choisi. Un champ utilisateur contient l'identifiant du compte ; son nom d'affichage est un champ à part (`assignee.displayName`, colonne `assignee_name`). Les colonnes que Jira écrit lui-même sont en lecture seule : `key`, `id`, `created`, `updated`, le nom d'affichage d'un champ utilisateur, et un champ d'une forme que l'adaptateur ne connaît pas, qu'il sert sous forme de texte JSON. L'enregistrer la marque « Read only: Jira sets it » dans sa description lorsqu'elle n'en a pas, et une écriture qui la définit est refusée par le serveur, en la nommant.

La table d'un formulaire nomme son projet et son type de ticket dans ses `arguments` (`project`, `issue_type`), et chaque colonne lit le champ que nomme son `path` (un identifiant de champ ou le nom d'un champ), ou le champ de son propre nom. Une table enregistrée depuis l'admin obtient les deux de Jira ; une configuration les indique. Une table Jira qui fixe autre chose, ou à laquelle l'un des deux manque, est refusée, en la nommant.

| Champ source | Propriété de l'adaptateur | Notes |
| --- | --- | --- |
| `base_url` ou `host` | `baseUrl` | Adresse complète `https://…` du site (par exemple `https://acme.atlassian.net`). Un hôte nu ou un autre schéma est refusé |
| `username` | `email` | E-mail du compte Atlassian |
| `password` | `apiToken` | Un jeton d'API de ce compte, créé sur id.atlassian.com sous Security, API tokens |

**Liens.** La table `issue_links` de la source contient les liens entre les tickets de ses formulaires : `link_id`, `link_type`, `outward_key` et `inward_key`, chaque lien une seule fois. Une relation entre deux formulaires y est déclarée comme une junction, son `link_type` servant de discriminant, si bien que GraphQL et Cypher passent d'un ticket au ticket lié selon le type de lien.

**Lectures.** Une recherche par clé (`key =`, `key IN`) est récupérée par clé, si bien qu'une clé qui ne nomme aucun ticket ne donne aucune ligne. Une comparaison de date ou de nombre est envoyée à Jira en JQL. Tout autre filtre, et tout tri, est appliqué aux lignes lues. Une égalité sur un texte, une option, un statut ou un utilisateur n'est pas envoyée, car JQL refuse une valeur qui ne désigne rien là où SQL ne renvoie aucune ligne. Un champ à valeurs multiples (étiquettes, sélection multiple, composants, versions) est un texte contenant un tableau JSON, et s'écrit de la même façon.

Sur DuckDB, PostgreSQL et ClickHouse, le moteur rattache le serveur pgwire de la source et la lit sur place. Sur Trino, la source n'a pas de catalogue propre et est chargée via son serveur.

**Cycle de vie du serveur.** Le serveur ne sert que les formulaires enregistrés depuis lui, ainsi que sa liste de formulaires, sa liste de champs et les liens. Enregistrer, modifier ou supprimer un formulaire redémarre le serveur et réapprovisionne la source sur le moteur.

**Écritures.** `INSERT`, `UPDATE` et `DELETE` sur un formulaire sont des mutations, écrites sur le serveur pgwire de la source sur tous les moteurs. Les lignes sont insérées par lots de 50 ; une mise à jour ou une suppression se fait ticket par ticket, par clé. Définir `status` effectue la transition de workflow vers ce statut, et est refusé, en nommant les statuts atteignables, lorsque le workflow du ticket n'en a aucun. Un ticket ayant des sous-tâches n'est pas supprimé. Le serveur renvoie chaque ligne écrite par sa clé ; `RETURNING` est donc accepté et GraphQL propose des champs de mutation. Sur `issue_links`, `INSERT` crée un lien et `DELETE` en supprime un ; `UPDATE` est refusé.

```yaml
- id: support-jira
  type: jira
  base_url: https://acme.atlassian.net
  username: ${env:JIRA_EMAIL}
  password: ${env:JIRA_API_TOKEN}
tables:
- source_id: support-jira
  table: incident
  arguments: {project: KAN, issue_type: Incident}
  columns:
  - {name: key, data_type: varchar, is_primary_key: true}
  - {name: summary, data_type: varchar}
  - {name: status, data_type: varchar}
  - {name: priority, data_type: varchar}
  - {name: flagged, data_type: varchar, path: customfield_10021}
```

#### `cloudops`

L'inventaire cloud présente les ressources d'Azure, d'AWS et de GCP sous la forme d'un seul jeu de tables : `compute_resources`, `storage_resources`, `kubernetes_clusters`, `database_resources`, `network_resources`, `iam_resources`, `container_registries` et `compute_security_groups`, qui relie une ressource de calcul à ses groupes de sécurité. Chaque table a un seul jeu de colonnes pour les trois clouds, et sa colonne `cloud_provider` nomme le cloud d'où provient une ligne. La source est en lecture seule, et ses tables sont enregistrées par un steward comme toute autre.

Une source désigne un ou plusieurs clouds. Chaque cloud est tout ou rien. Un cloud dont seules certaines valeurs obligatoires sont renseignées est refusé, en nommant ce qui manque, de même qu'une source qui ne désigne aucun cloud. La source lit exactement les clouds qu'elle désigne. Toutes les valeurs se trouvent dans `mapping`, et chaque secret peut être une référence `${secret:…}` ou `${env:…}`. Un secret saisi en clair est stocké dans le coffre-fort de l'organisation, et la source conserve sa référence.

| Cloud | Clé de `mapping` | Propriété du connecteur | Remarques |
| --- | --- | --- | --- |
| Azure | `azure_tenant_id` | `azure.tenant-id` | Obligatoire |
| Azure | `azure_client_id` | `azure.client-id` | Obligatoire ; l'identifiant client de l'enregistrement d'application |
| Azure | `azure_client_secret` | `azure.client-secret` | Obligatoire ; secret |
| Azure | `azure_subscription_ids` | `azure.subscription-ids` | Obligatoire ; séparés par des virgules |
| AWS | `aws_access_key_id` | `aws.access-key-id` | Obligatoire |
| AWS | `aws_secret_access_key` | `aws.secret-access-key` | Obligatoire ; secret |
| AWS | `aws_region` | `aws.region` | Obligatoire, par exemple `us-east-1` |
| AWS | `aws_account_ids` | `aws.account-ids` | Obligatoire ; séparés par des virgules |
| AWS | `aws_role_arn` | `aws.role-arn` | Facultatif ; un rôle à assumer pour l'accès inter-comptes |
| GCP | `gcp_credentials_path` | `gcp.credentials-path` | Obligatoire ; chemin ABSOLU vers un fichier de clé JSON de compte de service |
| GCP | `gcp_project_ids` | `gcp.project-ids` | Obligatoire ; séparés par des virgules |
| — | `cache_ttl_minutes` | `cache.ttl-minutes` | Facultatif ; durée de réutilisation d'un résultat avant d'interroger de nouveau les clouds (valeur par défaut de l'adaptateur : 5) |

Le fichier de clé GCP est ouvert par ce qui lit la source. Sur Trino, c'est le serveur Trino : le chemin doit donc y exister. Sur tout autre moteur, c'est le serveur pgwire de la source sur l'hôte Provisa, dont le répertoire de travail est son propre répertoire d'état ; un chemin relatif est donc refusé.

Sur Trino, la source est lue via le catalogue `cloudops`. Sur tout autre moteur, le moteur attache le serveur pgwire de la source et la lit sur place, comme une source SharePoint.

```yaml
- id: cloud-estate
  type: cloudops
  mapping:
    aws_access_key_id: ${env:CLOUDOPS_AWS_ACCESS_KEY_ID}
    aws_secret_access_key: ${env:CLOUDOPS_AWS_SECRET_ACCESS_KEY}
    aws_region: us-east-1
    aws_account_ids: "111111111111,222222222222"
    azure_tenant_id: ${env:CLOUDOPS_AZURE_TENANT_ID}
    azure_client_id: ${env:CLOUDOPS_AZURE_CLIENT_ID}
    azure_client_secret: ${env:CLOUDOPS_AZURE_CLIENT_SECRET}
    azure_subscription_ids: "sub-1,sub-2"
```

#### `splunk`

Les résultats de recherche Splunk sont interrogeables comme des tables (par exemple `internal_server`). L'URL du connecteur provient de `base_url`, ou est construite comme `https://{host}:{port}` avec un port par défaut de `8089`. Authentification : quand `mapping.use_token` vaut `true` (le défaut), `password` est transmis comme jeton d'API ; quand il vaut `false`, `username` et `password` sont transmis comme identifiants distincts.

| Champ de la source | Propriété du connecteur | Remarques |
| --- | --- | --- |
| `base_url` / `host` + `port` | `url` | `base_url`, sinon `https://host:port` (port 8089 par défaut) |
| `password` | `token` ou `password` | jeton quand `use_token: true` |
| `username` | `user` | uniquement quand `use_token: false` |
| `database` | `app` | restreindre à une application Splunk |
| `mapping.datamodel_filter` | `datamodel-filter` | filtrer sur un modèle de données |
| `mapping.disable_ssl_validation` | `disable-ssl-validation` | pour les certificats autosignés |

Sur le chemin de réplica pgwire (tous les moteurs sauf Trino), les mêmes quatre réglages facultatifs deviennent les clés d'opérande Calcite `model.json` `app`, `token`/`username`+`password`, `datamodelFilter` et `disableSslValidation`. Les deux dernières prennent les types vers lesquels `SplunkSchemaFactory` les convertit : une chaîne et un booléen.

```yaml
- id: ops-splunk
  type: splunk
  host: splunk
  port: 8089
  password: ${env:SPLUNK_TOKEN}
  mapping:
    use_token: true
    disable_ssl_validation: true
```

#### Google Workspace et Microsoft 365 {: #google-workspace-and-microsoft-365 }

`google_workspace` et `microsoft_365` lisent le courrier, les agendas et les tâches des comptes qu'une source désigne, et les déposent comme répliques. Ce ne sont pas des connecteurs Calcite : chacun a son propre chargeur, qui appelle l'API du fournisseur, Gmail, Google Calendar et Google Tasks d'un côté, Microsoft Graph de l'autre. Le formulaire les liste sous Enterprise comme « Google Workspace (Gmail) » et « Microsoft 365 (Outlook, Exchange) ».

**Tables.** Les deux types produisent les mêmes tables canoniques : mêmes noms, mêmes types de colonnes, même ordre. Une union des deux n'exige ni conversion ni renommage ; une colonne pour laquelle un fournisseur n'a pas de valeur est NULL. Les tables sont listées sous le schéma `default`, et chaque ligne commence par le compte dont elle a été lue. Une source offre les tables des ressources qu'elle lit :

| Ressource | Tables | Écrites par des instructions |
| --- | --- | --- |
| `mail` | `messages`, `message_recipients`, `folders`, `message_folders`, `threads`, `attachments` | Non |
| `calendar` | `calendars`, `events`, `event_attendees` | `events`, `event_attendees` |
| `tasks` | `task_lists`, `tasks` | `tasks` |

Les colonnes sont listées dans [le schéma canonique du courrier](arch/canonical-mail-schema.md). `events` contient des événements uniques, des maîtres de série avec leur récurrence sous forme de lignes RFC 5545, et des exceptions ; elle ne contient jamais les occurrences développées d'une série.

**Enregistrement.** L'administrateur d'une organisation saisit d'abord le client de l'organisation pour la plateforme sous Admin → Email : un ID client et un secret, plus l'ID de l'annuaire (tenant) ou le domaine pour Microsoft 365. Personne qui ajoute une source ne le voit ni ne le saisit. Une source prend alors l'une de deux formes :

- **Une boîte aux lettres.** La source désigne une adresse dans `accounts`. Son titulaire clique sur **Connect** dans le formulaire et approuve le client de l'organisation. L'approbation obtenue est conservée dans le magasin d'état de l'organisation, non dans les paramètres de la source. Sur Google Workspace, cette forme énonce aussi `sign_in: google_account`.
- **Les boîtes aux lettres de l'organisation.** La source énonce `mailboxes` comme exactement l'un de `everyone: true`, `group: <address or id>` ou `list: [addresses]`. Elle ne détient aucun identifiant et personne ne la connecte. L'organisation lit avec son propre accès, et seulement une fois que l'administrateur a activé « Read the organization's mailboxes ». Sur Google, cet accès est une clé de compte de service avec délégation à l'échelle du domaine, plus une adresse d'administrateur pour les appels à l'annuaire. Sur Microsoft, c'est l'octroi par identifiants client de l'enregistrement d'application.

Avec la seconde forme, une seule table contient les lignes de toutes les boîtes aux lettres. Un rôle qui peut lire la table lit chaque boîte, sauf si une règle de ligne sur la colonne `account` le limite.

```yaml
sources:
  - id: team-mail
    type: microsoft_365
    mapping:
      resources: [mail, calendar, tasks]
      mailboxes:
        group: support@acme.com
      mail_since: "2026-01-01"
      calendar_check_days: 30        # required when calendar is read
      calendar_send_updates: false
```

**Paramètres.** Chaque module refuse en la nommant une clé qu'il ne lit pas.

| Clé de `mapping` | Type | Signification |
| --- | --- | --- |
| `resources` | les deux | Lesquelles de `mail`, `calendar`, `tasks` la source lit ; au moins une |
| `accounts` | les deux | L'adresse de la boîte unique (forme à une boîte) |
| `mailboxes` | les deux | `everyone`, `group` ou `list` (forme organisation) |
| `sign_in` | `google_workspace` | `google_account` (forme à une boîte) |
| `mail_since` | les deux | `YYYY-MM-DD` ; rien de reçu avant n'est conservé |
| `mail_content` | `google_workspace` | `full`, ou `headers` pour les seuls en-têtes et libellés (la portée `gmail.metadata` de Gmail). Obligatoire quand le courrier est lu |
| `mail_search` | `google_workspace` | Une recherche telle qu'on la saisit dans la zone de recherche de Gmail |
| `mail_labels` | `google_workspace` | Noms de libellés ; seul le courrier qui les porte tous est lu |
| `mail_include_spam_trash` | `google_workspace` | `false` par défaut |
| `calendar_send_updates` | les deux | Si une écriture prévient les participants d'un événement ; désactivé par défaut |
| `calendar_check_days` | `microsoft_365` | Nombre de jours de part et d'autre d'aujourd'hui que regarde le contrôle des changements ; un entier, 1 ou plus, obligatoire quand l'agenda est lu |

Google refuse une recherche sous `gmail.metadata` : `mail_content: headers` avec `mail_search` ou `mail_since` est donc refusé.

**Portées.** Une connexion ne demande que les portées des ressources cochées :

| Ressource | Google Workspace | Microsoft 365 (délégué) |
| --- | --- | --- |
| `mail` | `gmail.readonly`, ou `gmail.metadata` pour les seuls en-têtes | `Mail.Read` |
| `calendar` | `calendar.calendarlist.readonly`, `calendar.events` | `Calendars.ReadWrite` |
| `tasks` | `tasks` | `Tasks.ReadWrite` |
| toute source | `userinfo.email` | `offline_access`, `User.Read` |

Pour la forme organisation, Microsoft exige les autorisations d'application `Mail.Read` et `User.Read.All`, plus `Calendars.ReadWrite` et `Tasks.ReadWrite.All` pour les agendas et les tâches.

Pour Google, un super-administrateur autorise l'ID client du compte de service dans la console d'administration, sous Sécurité → Accès et contrôle des données → Commandes des API → Gérer la délégation au niveau du domaine. Saisissez les portées qu'utilisent les sources de l'organisation, séparées par des virgules :

| Utilisé pour | Portée à autoriser |
| --- | --- |
| Courrier, `mail_content: full` | `https://www.googleapis.com/auth/gmail.readonly` |
| Courrier, `mail_content: headers` | `https://www.googleapis.com/auth/gmail.metadata` |
| Agenda | `https://www.googleapis.com/auth/calendar.calendarlist.readonly` et `https://www.googleapis.com/auth/calendar.events` |
| Tâches | `https://www.googleapis.com/auth/tasks` |
| `mailboxes: everyone` | `https://www.googleapis.com/auth/admin.directory.user.readonly` |
| `mailboxes: group` | `https://www.googleapis.com/auth/admin.directory.group.member.readonly` |
| Une source de fichiers qui lit le Google Drive d'un utilisateur (`gdrive_subject`) avec le même compte de service | `https://www.googleapis.com/auth/drive.readonly` |

Google compare chaque portée exactement. Une portée plus large ne couvre pas une portée plus étroite : avec seulement `https://www.googleapis.com/auth/drive` autorisée, une source qui demande `drive.readonly` est refusée. Une nouvelle autorisation peut mettre jusqu'à 24 heures à s'appliquer.

**Rafraîchissement et fraîcheur.** Les types de sonde que prennent ces sources sont `hash` et `none`, et leur chargeur fournit le jeton de changement :

- **Gmail :** un condensat de l'history id courant de chaque boîte, un appel à `users.getProfile` par boîte.
- **Courrier Microsoft :** chaque lien delta conservé, suivi pour un élément.
- **Agendas et tâches Google :** l'étiquette et l'heure de dernière modification de chaque agenda ; l'étiquette de chaque liste de tâches, ainsi que l'id et l'heure de mise à jour de chaque tâche.
- **Agendas et tâches Microsoft :** les lignes de changement de chaque boîte, sur `calendar_check_days` jours de part et d'autre d'aujourd'hui.

Un contrôle qui ne peut pas être fait demande une lecture ; il ne rapporte jamais « inchangé ». Les tables d'agenda et de tâches sont lues en entier à chaque rafraîchissement. Les répliques de courrier d'une source Microsoft 365 ou Google Workspace sont conservées sur place : chaque partie d'une boîte est écrite à mesure qu'elle arrive et peut être interrogée aussitôt. Une source Google Workspace qui restreint par `mail_search` est relue en entier à chaque rafraîchissement, car seul Google peut dire ce qu'une recherche retient.

**Écritures.** `INSERT`, `UPDATE` et `DELETE` sur `events`, `event_attendees` et `tasks` vont au fournisseur par un chemin d'écriture unique pour les deux types. Un `UPDATE` ou un `DELETE` désigne ses lignes par `provider`, `account` et `id` ; un participant est désigné par `event_id` et `address`. Une occurrence d'une série est désignée par `series_id` et `original_start_at`. Google donne à une occurrence d'une série sur la journée entière un jour et aucune heure : elle est donc désignée par `series_id` et `original_start_date`. Microsoft donne à chaque occurrence un `original_start_at`, y compris sur la journée entière, et refuse `original_start_date` en le nommant. Une écriture qui fixe une colonne hors de l'ensemble inscriptible de la table est refusée en la nommant. Google écrit avec `sendUpdates=all` quand `calendar_send_updates` est activé et `sendUpdates=none` quand il est désactivé. Microsoft Graph ne peut pas faire un tel changement en silence : une modification des participants d'une réunion est donc refusée, en nommant le paramètre.

**Exclusions.** Le courrier est en lecture seule ; aucune instruction ne modifie une boîte. `calendars`, `task_lists` et toutes les tables de courrier n'acceptent aucune écriture. Le Spam et la Corbeille de Gmail sont laissés de côté sauf si `mail_include_spam_trash` est activé. L'API Tasks de Google ne conserve que le jour d'échéance d'une tâche et n'a pas de rappel.

La table `tasks` de Google contient, outre les tâches propres au compte, celles qui lui sont attribuées depuis Google Docs ou Google Chat. `assignment_info` indique d'où vient une tâche attribuée.

#### QuickBooks Online {: #quickbooks }

Une source QuickBooks Online lit l'API Accounting d'une entreprise : ses clients, fournisseurs, factures, factures fournisseurs, paiements, comptes, articles, employés, écritures de journal, devis et le reste des entités que sert le point de terminaison de requête de l'API (30 au total, de `account` à `vendor_credit`). Register Table les liste, une table par entité, nommée en snake case (`JournalEntry` devient `journal_entry`).

**Mise en place.** Créez une application sur developer.intuit.com avec le périmètre Accounting (`com.intuit.quickbooks.accounting`). Le formulaire de la source demande :

| Champ du formulaire | Champ de la source | Remarques |
| --- | --- | --- |
| Company ID (`realmId`) | `database` | Le numéro de l'entreprise. Intuit l'affiche quand l'application est connectée, et dans les paramètres du compte de l'entreprise. |
| Sandbox or production | `mapping.environment` | `sandbox` (par défaut) lit `sandbox-quickbooks.api.intuit.com` ; `production` lit `quickbooks.api.intuit.com`. |
| Client ID | `username` | Depuis la page Keys and credentials de l'application. |
| Client secret | `password` | Depuis la même page. |
| Refresh token | `mapping.refresh_token` | L'autorisation qui permet à Provisa de lire l'entreprise. Obtenez-en une dans l'OAuth 2.0 Playground d'Intuit avec le périmètre Accounting. |

Chacun peut être une référence `${secret:…}` ou `${env:…}`. Le TTL de cache de la source est obligatoire, comme pour toute source dont les tables sont déposées.

**Le refresh token.** Intuit répond à chaque rafraîchissement par le refresh token à envoyer la fois suivante, et celui qu'il remplace cesse de fonctionner. Le jeton saisi dans le formulaire est utilisé une fois, à la première lecture. Ensuite, le plus récent est conservé dans le magasin d'état de l'organisation, sous le `realmId` de l'entreprise, là où est conservée l'autorisation d'une source Microsoft 365. Un seul rafraîchissement d'une source s'exécute à la fois, dans tous les processus, et le remplaçant est stocké avant que le jeton d'accès soit utilisé. Un jeton saisi n'est jamais relu une fois qu'un jeton est conservé, donc un jeton saisi après la première lecture ne remplace pas celui qui est conservé. Un jeton qu'Intuit refuse (`invalid_grant`) fait échouer la lecture et nomme la raison d'Intuit, jamais le jeton. Quand QuickBooks refuse un jeton d'accès, il est abandonné et la lecture en demande un nouveau, une seule fois.

**Colonnes.** Chaque champ d'une entité est une colonne, nommée en snake case (`TotalAmt` devient `total_amt`). Une référence donne deux colonnes, son id et son nom : `CustomerRef` donne `customer_ref_value` et `customer_ref_name`. `MetaData` donne `meta_create_time` et `meta_last_updated_time`. Tout autre objet ou liste est une colonne JSON : une adresse (`bill_addr`), et les lignes d'une transaction (`line`), comme la source API générique conserve une valeur imbriquée. `id` est la clé primaire.

**Lectures.** Une table est lue par le point de terminaison de requête de l'entreprise, `SELECT * FROM <Entity>`, une page à la fois avec `STARTPOSITION` et `MAXRESULTS`. Une page contient 1 000 lignes (le maximum que QuickBooks renvoie), et une lecture prend au plus 100 pages sauf si la pagination de la table dit autre chose. Une lecture arrêtée à sa dernière page alors qu'il reste à lire est coupée, et l'instruction porte l'avertissement `api.answer_cut`. Une entité avec un drapeau `Active` (clients, fournisseurs, comptes, articles, employés et les autres listes) est lue avec ses enregistrements inactifs aussi, sauf si l'instruction nomme `active`.

**Ce qui est poussé.** Les conditions d'une instruction qui lit une seule table QuickBooks sont envoyées dans sa requête quand QuickBooks peut les prendre :

| Champ | Opérateurs envoyés |
| --- | --- |
| Un nombre, une date ou une heure (`MetaData`) | `=`, `<`, `>`, `<=`, `>=`, `IN` |
| Du texte, et l'id d'une référence (`customer_ref_value`) | `=`, `IN` |
| Un nom que QuickBooks apparie par motif (`display_name`, `name`, `company_name`, …) | aussi `LIKE`, avec `%` pour seul joker |
| Un booléen | `=` |

Seuls les champs que QuickBooks filtre sont envoyés, comme `balance`, `total_amt`, `txn_date`, `due_date`, `doc_number` et `customer_ref_value` d'une facture. QuickBooks n'a ni `OR`, ni `NOT`, ni `!=`. Une condition qui en utilise un, ou qui porte sur un autre champ, est appliquée par le moteur aux lignes lues. Chaque condition est aussi appliquée de nouveau aux lignes, donc une condition poussée ne fait que restreindre ce qui est récupéré. Le `LIMIT` de l'instruction est envoyé aussi quand chaque condition l'a été et que l'instruction ne groupe, n'agrège, ne dédoublonne, ne trie ni ne saute de lignes. Par exemple, `SELECT * FROM invoice WHERE balance > 0` lit `SELECT * FROM Invoice WHERE Balance > '0' STARTPOSITION 1 MAXRESULTS 1000` (QuickBooks prend un nombre entre guillemets). La réponse à une requête restreinte est mise en cache sous son propre nom et n'est jamais conservée comme la table entière.

La source ne fait que lire ; elle n'écrit rien dans QuickBooks.

### Sources API {: #api-sources }

Enregistrez n'importe quel endpoint HTTP comme table interrogeable.

| Type d'API | Découverte | Inférence des colonnes |
| --------- | ----------- | ----------------- |
| `openapi` | Analyse de la spécification OpenAPI | Primitifs → natifs, objets → JSONB |
| `graphql_remote` | Introspection du schéma | Primitifs → natifs, objets → JSONB |
| `grpc_remote` | Réflexion serveur | Primitifs → natifs, objets → JSONB |

Les réponses d'API sont récupérées, mises en cache dans PostgreSQL (TTL configurable) et exposées comme types GraphQL. Les tables mises en cache participent aux requêtes fédérées comme n'importe quelle autre source.

**Règles JSONB.** Les colonnes complexes (objets, tableaux) stockées en JSONB ne sont pas filtrables. L'accès aux sous-champs passe par l'extraction `->>` en SQL. Les relations sont déclarées entre tables à l'aide de colonnes de clé étrangère scalaires. Les colonnes JSONB brutes ne sont pas des cibles de jointure. Utilisez la promotion JSONB pour convertir des champs imbriqués en colonnes scalaires natives lorsqu'il faut filtrer ou joindre dessus.

#### GitHub et GitLab {: #github-and-gitlab }

GitHub et GitLab sont des sources de marque portées par `graphql_remote` : chacune apparaît dans le formulaire Sources sous son propre nom et s'enregistre comme source GraphQL distante qui consigne sa marque. Le formulaire demande un jeton d'accès personnel et rien d'autre. Le point de terminaison (`https://api.github.com/graphql`, `https://gitlab.com/api/graphql`) et le schéma sont livrés avec Provisa ; le schéma n'est donc pas introspecté à l'enregistrement. Le jeton est vérifié à l'ajout de la source. Ajouter la source n'enregistre aucune table : chaque table qu'offre le schéma est disponible sous l'espace de noms de la source (`gh`, `gl`), et le steward enregistre celles qu'il veut. Un champ que le jeton n'a pas le droit de lire est omis d'une table au moment de son enregistrement.

#### Shopify {: #shopify }

Shopify est une source de marque portée par `graphql_remote`, sur l'API GraphQL Admin d'une boutique. Le formulaire demande le nom de la boutique (la partie de son adresse d'administration avant `.myshopify.com`), la version de l'API (préremplie avec `2026-10`, la version stable la plus récente quand le schéma livré a été pris) et un jeton d'accès à l'API Admin, envoyé dans l'en-tête `X-Shopify-Access-Token`. Le point de terminaison est `https://<store>.myshopify.com/admin/api/<version>/graphql.json`. Ajouter la source vérifie le jeton et n'enregistre aucune table ; ses tables sont proposées sous l'espace de noms `shopify`. Shopify tarife chaque requête et en refuse une au-delà de 1 000 points, donc une table est tarifée avec les colonnes choisies à son enregistrement et refusée avec les chiffres de Shopify quand elle dépasse ; une lecture limitée attend aussi longtemps que Shopify dit que son seau en a besoin. Voir [Schémas distants : Shopify](remote-schemas.md#shopify).

#### Stripe {: #stripe }

Stripe est une source de marque portée par `openapi`, bâtie comme GitHub et GitLab le sont sur `graphql_remote`. Elle apparaît dans le formulaire Sources sous le nom Stripe, sous Enterprise. Elle s'enregistre comme source OpenAPI dont la ligne conserve la marque dans `federation_hints` et dont le chemin de spécification est `brand:stripe`.

**Ce qu'elle atteint.** L'API REST de Stripe, par la spécification OpenAPI que Stripe publie (`stripe/openapi`, `spec3.json`). La spécification est livrée avec Provisa, épinglée et compressée en gzip, et n'est pas récupérée à l'enregistrement. Celle qui est livrée correspond à la version d'API `2026-09-30.endive`, avec 425 chemins. Chaque appel porte `Stripe-Version` fixé à cette version : chaque réponse a donc la forme que décrit la spécification, quelle que soit la version par défaut du compte. Les champs que Stripe renvoie mais que la spécification omet sont ajoutés depuis `stripe.additions.json`.

Comme pour toute source OpenAPI, chaque opération `GET` est une table proposée et chaque autre opération est une commande proposée. Ajouter la source n'en enregistre aucune : le steward enregistre celles qu'il veut.

**Authentification.** Le formulaire ne demande qu'une chose, un jeton d'accès (`BRAND_AUTH` : `token`). Utilisez une clé d'API Stripe secrète ou restreinte. Le jeton est envoyé comme jeton bearer, et vérifié une fois par `GET /v1/balance` avant l'ajout de la source. Un jeton rejeté fait échouer l'enregistrement avec `openapi.credential_rejected` ; un jeton absent, avec `openapi.credential_required`.

**Rafraîchissement et fraîcheur.** Une table Stripe est une réplique, comme toute table OpenAPI. Ses réponses en cache durent le `cache_ttl` de la source, qu'une requête d'enregistrement fixe à 300 secondes sauf indication contraire. Les types de sonde OpenAPI s'appliquent. Un préréglage peut nommer le paramètre qu'un rafraîchissement utilise pour ne récupérer que ce qui a changé. La marque Stripe n'en nomme aucun : chaque rafraîchissement lit donc ses tables en entier.

**Exclusions.** L'intégration de paiement dépréciée de Stripe, les jetons et Sources, est laissée hors de la spécification livrée. La liste se trouve sous [Exclusions sur une source construite à partir d'une spécification](#exclusions-on-a-specification-built-source). Les `exclusions` propres à un opérateur s'ajoutent à celles de la marque.

#### Catalogues de gouvernance : OpenMetadata et DataHub {: #governance-catalogs }

OpenMetadata et DataHub sont des sources de marque portées par `openapi`. Chacune apparaît dans le formulaire Sources sous son propre nom, sous Enterprise. Vous lisez le catalogue en direct, donc ses tables, étiquettes, propriétaires, domaines et termes de glossaire peuvent être joints à toute autre donnée dans Provisa. Rien ne se synchronise dans un sens ni dans l'autre. Quand le catalogue et votre modèle Provisa divergent, vous le savez par une requête.

Chaque client exploite ces catalogues à sa propre adresse. Le formulaire demande cette adresse comme **Base URL** (une adresse `http` ou `https` sans barre oblique finale) et un jeton. Provisa lit la spécification OpenAPI depuis votre instance en marche quand vous ajoutez la source et de nouveau à chaque rafraîchissement, car elle change d'une version à l'autre. Aucune n'est livrée avec Provisa.

| | OpenMetadata | DataHub |
|---|---|---|
| Base URL | L'adresse à laquelle vous ouvrez OpenMetadata, comme `https://openmetadata.example.com`, sans `/api` | L'adresse du service de métadonnées (GMS), comme `https://datahub.example.com/gms` |
| API appelée à | `<base URL>/api` | Le serveur que nomme sa spécification, sur l'hôte GMS. Chaque liste d'entités est à `<base URL>/openapi/v3/entity/<entity>` |
| Spécification lue depuis | `<base URL>/swagger.json` | `<base URL>/openapi/v3/api-docs/10-openapi-v3` |
| Jeton | Un jeton JWT de bot, depuis **Settings > Bots** | Un jeton d'accès personnel ou le jeton d'un compte de service, depuis **Settings > Access Tokens** |
| Jeton vérifié avec | `GET /v1/users/loggedInUser` | `GET /openapi/v3/entity/corpuser?count=1` |

Le jeton est envoyé comme jeton bearer et vérifié une fois avant l'ajout de la source. Un jeton rejeté fait échouer l'enregistrement avec `openapi.credential_rejected`. Un jeton ou une base URL manquant échoue avant tout appel, en nommant le champ.

**Ce que vous enregistrez.** Ajouter la source n'enregistre aucune table. Chaque liste que propose la spécification est une table que vous pouvez enregistrer :

- OpenMetadata : `/v1/tables` (chaque table avec ses colonnes et leurs étiquettes, propriétaires, domaines et certification), `/v1/glossaryTerms`, `/v1/domains`, `/v1/dataProducts`, `/v1/classifications`, `/v1/tags`, `/v1/users`, `/v1/teams`, `/v1/dataQuality/testCases` et les résultats des cas de test.
- DataHub : une liste par entité, dont `dataset`, `glossaryterm`, `domain`, `dataproduct`, `tag`, `corpuser` et `corpgroup`. Chaque ligne porte les aspects que vous demandez dans l'argument `aspects` de la table, par exemple `schemaMetadata`, `globalTags`, `ownership`, `glossaryTerms` et `domains`.

OpenMetadata ne renvoie que les champs que vous demandez dans son paramètre `fields`. Définissez-le comme argument fixe de la table, par exemple `columns,tags,owners,domains,certification`.

**Pagination.** Les deux catalogues répondent à une liste une page à la fois, avec un curseur pour la page suivante. OpenMetadata répond `{data, paging: {after}, errors, warnings}`, et DataHub répond `{scrollId, entities}`. La pagination que Provisa propose quand vous enregistrez une table lit les lignes depuis `data` ou `entities` et suit `paging.after` ou `scrollId` jusqu'à ce qu'une page revienne sans curseur. Un curseur peut être un chemin pointé dans la réponse, de sorte qu'une source OpenAPI ordinaire de même forme se pagine de la même façon.

**Trouver les divergences.** Les tables du catalogue se joignent aux tables `meta` qui contiennent votre modèle Provisa. Avec une table OpenMetadata enregistrée comme `catalog.list_tables`, cette requête liste les colonnes que le catalogue classe comme données personnelles et que Provisa ne masque pas :

```sql
SELECT r.table_name, c.column_name
FROM meta.registered_tables r
JOIN meta.table_columns c ON c.table_id = r.id
JOIN catalog.list_tables t ON t.name = r.table_name
WHERE t.columns @> jsonb_build_array(
    jsonb_build_object('name', c.column_name, 'tags', '[{"tagFQN": "PII.Sensitive"}]'::jsonb)
  )
  AND NOT c.masks @> '[{"mask": {}}]'::jsonb;
```

Le même motif trouve les propriétaires qui diffèrent entre le catalogue et vos domaines, et les tables certifiées dans l'un et absentes de l'autre.

Tant qu'aucune marque n'existe pour un autre catalogue, vous pouvez l'ajouter comme source OpenAPI ordinaire avec sa propre base URL et l'URL de sa spécification.

#### Looker {: #looker }

Looker est une source de marque portée par `openapi`. Elle apparaît dans le formulaire Sources comme Looker, sous Enterprise. Vous lisez ce que Looker détient sur vos données : ses modèles LookML et ses explores, avec leurs champs et leurs jointures, ainsi que ses looks et ses tableaux de bord.

| Paramètre | Valeur |
|---|---|
| URL de base | L'adresse de votre instance Looker, comme `https://example.cloud.looker.com`, sans barre oblique finale |
| API appelée à | `<base URL>/api/4.0` |
| Identifiant | Une paire de clés d'API : le client id et le client secret d'un utilisateur Looker |
| Identifiant vérifié avec | `GET /api/4.0/user` |

Provisa échange la paire de clés contre un jeton d'accès à `<base URL>/api/4.0/login` et envoie ce jeton à chaque appel. La spécification est celle que Looker publie pour l'API 4.0. Elle est livrée avec Provisa et n'est pas téléchargée quand vous ajoutez la source.

Ajouter la source n'enregistre aucune table. Comme pour toute source OpenAPI, chaque opération `GET` est une table proposée et chaque autre opération une commande proposée, et vous enregistrez celles que vous voulez.

Looker répond avec ce que l'utilisateur de la paire de clés a le droit de voir. Pour lire le SQL derrière les champs d'un explore, donnez à cet utilisateur un rôle avec l'autorisation `see_lookml` sur le modèle.

#### Power BI {: #power-bi }

Une source `powerbi` lit ce que Power BI détient sur vos données : ses espaces de travail, ses modèles sémantiques avec leurs tables, colonnes, mesures et relations, ses rapports et tableaux de bord, et son journal d'activité. Elle apparaît dans le formulaire Sources comme Power BI, sous API. C'est une [source de code](code-sources.md) intégrée. Provisa écrit son code quand vous enregistrez la source, et ce code est celui de Provisa.

| Paramètre | Valeur |
|---|---|
| `path` | La racine de l'API REST Power BI, `https://api.powerbi.com/v1.0/myorg` |
| `fabric_url` | La racine de l'API REST Fabric, `https://api.fabric.microsoft.com/v1` |
| `auth` | Le principal de service : `type: oauth2_client_credentials`, `token_url` (`https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`), `client_id` et `client_secret` |
| `workspaces` | Les ids des espaces de travail lus |
| `activity_days` | Combien de jours du journal d'activité sont lus, de 1 à 28 |

Le client secret doit être une référence `${secret:NAME}`. Une source qui donne le secret comme valeur est refusée à l'enregistrement, et le secret n'est jamais écrit dans le code de la source. Une source sans espaces de travail, ou avec `activity_days` hors de 1 à 28, est refusée nommément. Power BI conserve 28 jours d'activité.

**Ce qu'elle appelle.** Le principal de service se connecte deux fois avec l'octroi par identifiants client, une fois pour l'API REST Power BI et une fois pour l'API REST Fabric. Ensuite la source appelle :

- le scanner d'administration, jusqu'à 100 espaces de travail par appel : `POST admin/workspaces/getInfo`, puis `scanStatus` jusqu'à ce que l'analyse ait réussi, puis `scanResult`. Cela lit les espaces de travail, leurs modèles sémantiques avec tables, colonnes, mesures (leur DAX) et expressions sources, leurs rapports et tableaux de bord ;
- la définition de chaque modèle sémantique en TMSL, par `getDefinition?format=TMSL` de Fabric. Cela lit ses relations, ainsi que la description et la colonne source de chaque colonne ;
- le journal d'activité, `GET admin/activityevents`, un jour UTC à la fois sur les `activity_days` derniers jours.

Un appel qui échoue, ou une analyse qui n'est pas terminée après 60 vérifications, est refusé avec l'adresse et la réponse de Power BI. Une lecture des API répond à la lecture de chaque table pendant cinq minutes.

**Ses tables.** Chaque table est chargée depuis les API quand elle est lue.

| Table | Clé | Contient |
|---|---|---|
| `workspaces` | `id` | Chaque espace de travail, avec son type, son état, sa description et sa capacité |
| `semantic_models` | `id` | Chaque modèle sémantique, avec son espace de travail, qui l'a configuré, son mode de stockage et quand il a été créé |
| `model_tables` | `semantic_model_id`, `name` | Chaque table du modèle, avec son expression source et la table de base de données derrière elle (`backing_server`, `backing_database`, `backing_schema`, `backing_table`), ou `unresolved` qui dit pourquoi il n'y en a pas |
| `model_columns` | `semantic_model_id`, `table_name`, `name` | Chaque colonne, avec son type de données, sa description et sa colonne source |
| `measures` | `semantic_model_id`, `table_name`, `name` | Chaque mesure, avec son DAX dans `expression` |
| `relationships` | `semantic_model_id`, `name` | Chaque relation, avec ses deux extrémités, sa cardinalité, son filtrage croisé et si elle est active |
| `reports` | `id` | Chaque rapport, avec son espace de travail, son modèle sémantique, son type, et quand et par qui il a été modifié pour la dernière fois |
| `dashboards` | `id` | Chaque tableau de bord, avec son espace de travail et s'il est en lecture seule |
| `activity_events` | `id` | Chaque événement du journal d'activité : quand, l'opération, l'utilisateur Power BI (`user_id`), l'élément et s'il a réussi |

Chaque table qui a un `workspace_id` est reliée à `workspaces`, et chaque table qui a un `semantic_model_id` à `semantic_models` ; la source déclare elle-même ces relations. Les colonnes de description sont étiquetées comme prose.

Provisa trouve la table sous-jacente d'une table du modèle dans son expression M Power Query. Il cherche un appel `Sql.Database`, `PostgreSQL.Database`, `MySQL.Database` ou `Oracle.Database` qui nomme un serveur et une base de données, et l'étape de navigation qui nomme le schéma et l'élément. Une étape qui renvoie à une expression partagée du modèle est lue à travers elle. Une requête native, un fichier, un appel web ou toute autre chose laisse la table non résolue, avec la raison dans `unresolved`.

**Découverte.** `POST /admin/discover/bi/{source_id}` lit les modèles sémantiques de la source et conserve ce qu'ils proposent, chaque proposition devant être acceptée ou rejetée par une personne :

- chaque table du modèle propose la table de base de données derrière elle, sur la source enregistrée qui atteint cette base de données. Son acceptation est refusée tant que la table n'est pas enregistrée ;
- chaque relation dont les deux extrémités sont des tables enregistrées propose une relation entre elles, listée avec les autres candidats de relation ;
- chaque mesure propose une métrique. Une mesure qui est un seul `SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNT`, `COUNTA` ou `DISTINCTCOUNT` d'une colonne, ou un `COUNTROWS` d'une table, est traduite en son agrégat SQL sur la table enregistrée derrière elle. L'accepter enregistre la métrique, avec le DAX conservé comme sa définition. Toute autre mesure est conservée avec son DAX et la raison pour laquelle elle n'a pas été traduite, et ne peut pas être acceptée ;
- chaque description propose un terme de glossaire, à l'état de brouillon.

`GET /admin/discover/bi/proposals` liste les propositions de tables sous-jacentes et de métriques avec leurs décisions. `POST /admin/discover/bi/proposals/{id}/accept` et `.../reject` en tranchent une. Relire la source met à jour les propositions encore en attente, et une proposition tranchée garde sa décision.

#### Exclusions sur une source construite à partir d'une spécification {: #exclusions-on-a-specification-built-source }

Une spécification OpenAPI publiée décrit tout ce que l'API distante accepte, y compris ce que son éditeur a déprécié et ce qu'un déploiement ne doit jamais envoyer. Une source OpenAPI peut porter des exclusions : des éléments de la spécification que la source n'offre pas.

| Exclu | Désigné par | Effet |
|---|---|---|
| Une opération | `method` et `path` | Non listée pour l'enregistrement comme table ou comme commande |
| Un argument de requête | `name`, sur une opération (`method` et `path`) ou, sans ni l'un ni l'autre, sur toute opération qui le possède | Absent des arguments de l'opération, non affiché, jamais envoyé |

Les exclusions se définissent sous `exclusions` dans le `mapping` de la source :

```yaml
sources:
  - id: shop-api
    type: openapi
    path: https://shop.example.com/openapi.json
    mapping:
      exclusions:
        operations:
          - {method: POST, path: /v1/tokens}
        arguments:
          - {name: source, method: POST, path: /v1/customers}
          - {name: legacy_token}          # on every operation that has it
```

Elles sont appliquées à la spécification au moment de son chargement : la liste d'enregistrement, les commandes générées et la requête envoyée voient donc toutes une spécification dans laquelle les éléments exclus n'existent pas. Une propriété du corps et un paramètre de requête, d'en-tête ou de cookie peuvent être exclus ; un paramètre de chemin ne le peut pas, car il fait partie de l'adresse de l'opération.

Une exclusion qui nomme une opération ou un argument que la spécification n'a pas fait échouer le chargement de la spécification de cette source et nomme chaque entrée périmée : une liste qui ne correspond plus à une spécification plus récente ne passe donc pas inaperçue.

Une source de marque livre ses propres exclusions dans le cadre de sa curation, et celles d'un opérateur s'y ajoutent. La source Stripe exclut l'intégration de paiement dépréciée de Stripe fondée sur les jetons et les sources : créer un débit, les API Tokens et Sources, ajouter une carte ou un compte bancaire à un client à partir d'un jeton, ainsi que les arguments `source`, `card`, `bank_account` et `default_card` des écritures de clients et de paiements de factures. Les paiements passent par les Payment Intents, les Payment Methods et les Setup Intents, que la source offre. La lecture et la suppression des sources de paiement qu'un compte possède déjà restent proposées.

### dbt

Une source dbt laisse votre projet dbt où il est, et dbt continue de le construire. Provisa lit le `manifest.json` du projet pour ses définitions et ne copie jamais ni ligne ni projet.

| Le manifeste vient | Défini sur la source |
| --- | --- |
| D'une URL ou d'un emplacement d'artefact | `location` |
| D'un téléversement | `content` |
| De l'API de dbt Cloud | `host`, `account_id`, `job_id` et un jeton d'API, conservé comme l'identifiant de toute source |

Chaque modèle est proposé comme table, et l'ajout de la source n'enregistre rien. Lorsqu'un intendant enregistre un modèle, celui-ci est lu via la source d'entrepôt correspondant à l'adaptateur du manifeste et à la base de données du modèle. Le manifeste ne contient aucun identifiant et le fichier de profils de dbt n'est pas lu ; si aucune source enregistrée ne correspond, le formulaire de configuration propose d'en créer une. La traçabilité d'un modèle provient de son SQL compilé.

**Commandes.** Chaque modèle, test, snapshot et seed est proposé comme commande de mutation, de même que `build`, `source freshness` et chaque macro du projet et de ses paquets installés via `run-operation`. Une commande ne s'exécute que lorsqu'un appel, un déclencheur ou une planification l'exécute. Elle s'exécute là où dbt s'exécute déjà :

| Cible | Mode d'exécution | Défini sur la source |
| --- | --- | --- |
| dbt Cloud | Exécute la tâche via l'API des tâches, avec la commande pour unique étape | `spec: cloud` |
| Un script | Exécute `dbt` sur une ligne de commande que Provisa peut atteindre | `command_line` |
| Un connecteur exploité par l'opérateur | Appelle un `@command` d'une [source de code](code-sources.md), avec l'invocation de dbt comme argument fixe qu'un appelant ne peut pas modifier | `connector_source`, `connector_command`, `connector_invocation_argument` (par défaut `invocation`) |

**Fraîcheur.** Le `run_results.json` de dbt indique quand chaque modèle a été construit pour la dernière fois. Fournissez-le via `run_results`, faites pointer `run_results_location` vers son lieu de publication, ou laissez une source dbt Cloud le lire depuis la dernière exécution réussie de la tâche. Actualiser la source le relit, et un téléversement peut apporter des résultats d'exécution sans nouveau manifeste. Pour l'utiliser, configurez la table du modèle avec le signal de changement `probe` ou `ttl_probe` et `probe_type: hash`. La table devient obsolète dès que dbt a reconstruit le modèle. Un modèle dont la dernière exécution a échoué ou a été ignorée a une fraîcheur inconnue et n'est jamais considéré comme frais.

**Un nouveau manifeste** met à jour les commandes proposées, la traçabilité et les descriptions des modèles enregistrés. Une description modifiée par un intendant reste telle que l'intendant l'a laissée, champ par champ.

### GovData

GovData sert les données ouvertes du gouvernement américain, avec un accès partitionné par regroupement thématique.

Une source reçoit un ou plusieurs thèmes, et chaque thème apporte les schémas d'adaptateur listés ci-dessous. Un schéma peut appartenir à plusieurs thèmes (`census`). Les schémas `ref` et `geo` sont des schémas de liaison : données de référence et géographie par lesquelles les tables de chaque thème se joignent ; toute source les sert donc, quels que soient les thèmes qu'elle reçoit. La liste est énoncée une seule fois sur le serveur, et un test la maintient égale aux schémas que sert le bundle d'adaptateur épinglé.

| Thème | Schémas exposés |
| --------- | ----------------- |
| `COMMERCE` | `sec`, `patents`, `cftc` |
| `ECONOMY` | `econ`, `econ_reference`, `ag`, `banking`, `fiscal`, `housing`, `transport` |
| `EDUCATION` | `census`, `edu`, `research` |
| `HEALTH` | `health` |
| `CYBER` | `cyber_threat`, `cyber_vuln` |
| `PUBLIC_SAFETY` | `crime`, `disasters` |
| `ENVIRONMENT` | `lands`, `environment` |
| `WEATHER` | `weather` |
| `ENERGY` | `energy` |
| `GOVERNMENT` | `fedregister`, `fec`, `officials`, `law` |
| `DEMOGRAPHICS` | `census` |
| toute source | `ref`, `geo` |

`ALL` est le raccourci d'un abonnement pour tous les thèmes ; ce n'est pas un choix du formulaire Sources.

```yaml
sources:

  - id: federal-commerce
    type: govdata
    subject: COMMERCE
    domain_id: federal-analytics
    description: U.S. commerce and securities data
```

| Champ | Requis | Par défaut | Description |
| ------- | ---------- | --------- | ------------- |
| `id` | Oui | — | Identifiant unique |
| `subject` | Oui | — | L'une des valeurs de thème ci-dessus |
| `domain_id` | Oui | — | Domaine auquel appartient cette source |
| `description` | Non | `""` | Description lisible |

Une source AskAmerica créée dans l'administration prend un seul identifiant, la clé d'API. Provisa présente la clé à l'API d'AskAmerica et reçoit les identifiants de stockage éphémères, en lecture seule, avec lesquels les données sont lues ; la clé y est refusée par son nom si elle est inconnue ou révoquée.

La source est alors une source à protocole Postgres, comme celles de SharePoint, Salesforce et de l'inventaire cloud : Provisa lance pour elle le serveur `pgwire-govdata` fourni, avec la clé et ces identifiants dans l'environnement du serveur, et chaque moteur atteint ce serveur comme il atteint celui d'une source sœur. DuckDB, Postgres et ClickHouse l'attachent et lisent ses tables sur place ; une table AskAmerica se joint donc aux tables d'autres sources, se place sous des vues et est livrée comme n'importe quelle autre. Trino n'a pas de connecteur pour elle et lit un réplica déposé à travers le serveur : une copie de la table conservée dans le magasin de matérialisation, aussi fraîche que son dernier rafraîchissement selon les réglages de cache et de réplication de la table, et non lue au moment de la requête. Une table est lue depuis le schéma d'adaptateur qu'elle nomme (`sec`, `econ`, etc.).

Le serveur monte ses schémas depuis le stockage d'objets avant d'accepter une connexion, ce qui prend des minutes au premier démarrage. Il est lancé quand la source est enregistrée ; tant qu'il n'est pas prêt, le formulaire Register Table indique que la source démarre encore.

### Où vit le mot de passe d'une source {: #where-a-sources-password-lives }

Le mot de passe d'une source n'est jamais stocké à côté du reste de ses paramètres de
connexion. La ligne `sources` du plan de contrôle porte une colonne `password_ref` qui contient ce qui
a été saisi pour le mot de passe : la valeur elle-même, ou une référence telle que `${env:PG_PASSWORD}`
ou `${secret:SNOWFLAKE_KEY}`. Elle est résolue au moment où la source est composée, à l'intérieur de
l'organisation pour le compte de laquelle s'exécute la requête.

Une valeur sans `${…}` est utilisée telle quelle. `${env:VAR}` lit l'environnement de processus du
déploiement et ne nécessite aucune liaison. `${secret:NAME}` nomme un secret possédé par une
organisation, donc il ne se résout qu'à l'intérieur des propres opérations de cette organisation. Les
points d'entrée d'introspection d'administration et le terminal de requête que chaque surface atteint
établissent cette liaison.

Le champ contient ce que vous y saisissez, quelle que soit la façon dont la source a été enregistrée :

- **Depuis la configuration.** Le fichier fait foi : Provisa copie la valeur ou la référence dans
  `password_ref` telle quelle.
- **Depuis le formulaire Sources.** Ce qui est saisi dans le champ mot de passe est stocké tel quel,
  valeur ou référence. Provisa n'écrit rien dans le coffre-fort de l'organisation à ce titre et
  n'invente aucun nom de secret. Pour garder un identifiant hors de la ligne du plan de contrôle,
  créez vous-même le secret (voir [Secrets](secrets.md)) et saisissez `${secret:NAME}` dans le champ.

Une valeur saisie comme valeur est stockée telle quelle dans la base du plan de contrôle. Ressaisir le
mot de passe remplace le texte du champ. Supprimer la source retire sa ligne et rien du coffre-fort, car un
secret que vous avez créé vous appartient.

`password_ref` ne voyage pas entre environnements. Une branche ou un environnement
copié fournit ses propres valeurs de connexion, et le coffre-fort que nomme une référence appartient à
l'environnement qui l'a fournie.

### Profileur de données {: #data-profiler }

Un profileur de données est une source qui détient un nom, un calendrier et des valeurs par défaut d'exécution, et rien d'autre. Il n'est jamais introspecté. Des tables d'autres sources lui sont ajoutées, et chaque exécution les mesure et écrit ses lignes dans le magasin de modèles de l'organisation, où elles se lisent comme les tables de n'importe quelle autre source. Pour créer un profileur et lui ajouter des tables, voir [Données de test](test-data.md).

### Vérificateurs de qualité des données {: #data-quality-checkers }

Un vérificateur de qualité des données est un type de source comme un autre. Ce qu'il produit en scannant, ce sont des données. Chaque résultat de contrôle est une observation, déposée par le chemin ordinaire des sources, et elle reçoit ce que reçoit toute autre source, de la cadence, la fraîcheur, les événements et la traçabilité jusqu'à la gouvernance, la RLS, la grille et l'export.

Deux vérificateurs sont pris en charge, et choisir entre eux relève autant de la licence que des fonctionnalités.

| Type de source | Dialecte de contrat | Extra | Licence | Plan cloud hébergé |
| ------------ | ----------------- | ------- | --------- | -------------------- |
| `soda` | YAML de contrat Soda | `pip install .[soda]` (`soda-postgres`) | Elastic License 2.0 | Refusé ; voir ci-dessous |
| `great_expectations` | JSON de suite d'attentes | `pip install .[gx]` (`great-expectations[postgresql]`) | Apache 2.0 | Autorisé |

L'Elastic License 2.0 interdit de fournir le logiciel à des tiers comme service hébergé ou géré, et exécuter Soda dans le plan SaaS pour le compte d'un locataire serait exactement cela. `config/capabilities.yaml` le note par `cloud_eligible: false` sur l'option `soda`, et le plan hébergé lit cet indicateur. Un déploiement hébergé qui veut Soda pointe vers un endpoint Soda que l'exploitant fait tourner lui-même.

Provisa n'embarque et ne lie rien. Le scan tourne dans un interpréteur enfant (`python -m provisa.dq.worker`), le seul endroit où `soda_core` ou `great_expectations` est importé. Un vérificateur à source disponible n'atteint donc jamais le processus serveur, et si un vérificateur plante, il emporte un sous-processus et laisse la boucle d'événements tranquille.

**La source pointe vers l'endpoint pgwire de Provisa lui-même.** C'est ce qui permet à un seul pilote postgres de contrôler une table adossée à Snowflake ou à Iceberg : le vérificateur scanne la vue fédérée, jamais le système en dessous. La politique s'applique à cette connexion, donc vous déclarez explicitement l'identité du scan. Si elle était héritée, un ensemble de lignes filtré pourrait faire passer un contrôle sans que personne ne s'en aperçoive.

```yaml
sources:

  - id: dq
    type: soda
    domain_id: sales-analytics
    description: Soda contract scans over the governed estate
    mapping:
      host: localhost
      port: 5439          # Provisa's pgwire endpoint
      database: provisa
      user: dq_scanner    # the scan identity, declared explicitly
      password: ${env:PROVISA_DQ_PASSWORD}
```

**Une table de résultats par contrat, et le contrat est tout l'enregistrement.** La table porte `dq_contract`, le texte du contrat mot pour mot, et rien d'autre sur sa forme. Les colonnes, le filigrane et les promotions en sont tous dérivés.

```yaml
tables:

  - source_id: dq
    schema_name: quality
    table_name: orders_scan
    domain_id: sales-analytics
    change_signal: ttl_probe
    cache_ttl: 3600
    columns:
      - name: scan_id          # declared only to carry visible_to; replaced at parse
        visible_to: [analyst, admin]
    dq_contract: |
      dataset: provisa/sales/orders
      columns:
        - name: customer_id
          checks:
            - missing:
                threshold:
                  metric: percent
                  must_be_less_than: 1
      checks:
        - row_count:
            must_be_greater_than: 0
```

L'enregistrement tire quatre choses de ce texte :

- **Traçabilité.** Le contrat nomme déjà son jeu de données cible, donc l'enregistrement l'analyse comme `extract_inputs` analyse le SQL et le résout vers la table gouvernée. Il y a une seule définition et aucune seconde copie qui pourrait diverger. Un contrat qui nomme un jeu de données non gouverné échoue bruyamment à l'enregistrement, et ne dépose donc jamais de lignes que personne n'a demandées.
- **Colonnes.** L'enveloppe de résultat appartient au vérificateur : 16 colonnes fournies, de `scan_id` à `diagnostics`. Les colonnes déclarées ne sont lues que pour leur `visible_to`, qui doit être identique sur toutes, puis remplacées.
- **Filigrane.** `scan_time` devient le filigrane, ce qui fait du dépôt un ajout. L'historique des scans s'accumule sans sous-système d'historique.
- **Promotions.** `freshness_max_timestamp` et `dataset_rows_tested` sont promus hors du jsonb `diagnostics` en colonnes typées. Vous pouvez en ajouter d'autres comme sur n'importe quelle colonne jsonb.

Le rythme ne demande aucun nouveau champ. `change_signal` plus `cache_ttl` fixent la fréquence d'interrogation, `mv_debounce_quiet` et `mv_debounce_max_delay` regroupent une rafale de changements en amont en un seul scan, un grain calendaire le rend périodique, et `expected_events` retient le scan jusqu'à ce que ses entrées soient fraîches sur toute la fenêtre. La boucle d'interrogation est l'ordonnanceur des scans.

`outcome` vaut `pass`, `fail`, `warn`, `error` ou `skipped`. Aucune de ces valeurs n'impose quoi que ce soit à elle seule. Si vous voulez imposer, déclarez-le à part : un preflight, ou une MV sur les résultats déposés. Une observation déposée n'a pas à être déterministe, donc des contrôles qui ne pourraient jamais commander un preflight ont leur place ici, comme un score d'anomalie, une variation sur une fenêtre glissante ou une fraîcheur mesurée par rapport à maintenant.

Une vue matérialisée peut faire respecter les contrôles de ses entrées avec **Suspendre si des contrôles échouent**, sur sa page de modification à côté de son contrôle préalable. Une actualisation est alors annulée, et la vue garde sa copie précédente, quand la dernière exécution d'une table de contrôle qui analyse l'une des entrées physiques les plus proches de la vue a échoué. Chaque table de contrôle sur une entrée compte, quel que soit le produit de données auquel elle est affectée. L'annulation nomme chaque table de contrôle en échec et l'entrée qu'elle analyse, et se propage en aval comme toute annulation d'un contrôle préalable. L'option est un code de contrôle préalable ordinaire qui appelle `provisa_services.dq` ; **Afficher son code** l'affiche, et vous pouvez le copier dans le contrôle préalable de la vue pour le modifier. Quand la vue a aussi son propre contrôle préalable, l'actualisation n'est enregistrée que si les deux continuent.

Vous rédigez le contrat dans l'interface, dans le panneau qualité des données de la page d'édition de la table, et le texte brut du contrat qui s'y trouve fait toujours foi. Une exécution à blanc applique le contrat à la table en direct et montre les résultats sans les déposer. Servez-vous-en pour repérer un contrat dont le nom de jeu de données s'est résolu à un endroit inattendu et qui, sinon, ne déposerait que des lignes réussies.

---

## Connecteurs personnalisés {: #custom-connectors }

Un exploitant peut donner aux moteurs de fédération natifs (Postgres, DuckDB et ClickHouse) l'accès à un nouveau type de source en déclarant un connecteur pour lui dans `config/custom_connectors.yaml`. Aucun code n'est nécessaire.

Les moteurs natifs, qui tournent sans cluster, obtiennent ainsi la même extensibilité par configuration que le moteur Trino possède à son propre niveau. Là, un connecteur JDBC générique est paramétré par type de source, chaque type reçoit un corps `.properties` de catalogue, et Provisa ajoute ses propres plugins de connecteur Trino (Splunk, SharePoint, Calcite).

Le fichier est livré vide. Les connecteurs intégrés couvrent les sources qui fonctionnent sans configuration supplémentaire, et tout ce qui se trouve dans ce fichier est écrit par l'exploitant. Pour utiliser un autre chemin, par exemple dans les tests, définissez `PROVISA_CUSTOM_CONNECTORS`.

### Genres de descripteurs {: #descriptor-kinds }

| Moteur | Genre | Mécanisme | Ce que fournit le descripteur |
| --- | --- | --- | --- |
| `postgres` | `pg_fdw` | SQL/MED (norme ISO) | `extension`, `server_options`, `user_mapping`, `supports_import`, `table_options`, `remote_schema` |
| `duckdb` | `duckdb_attach` | INSTALL/LOAD + ATTACH | `extension`, `probe_symbol`, `attach_template`, `remote_schema` |
| `duckdb` | `duckdb_scan` | INSTALL/LOAD + vue de scanner | `extension`, `probe_symbol`, `scan_template` |
| `clickhouse` | `clickhouse_database` | `CREATE DATABASE ENGINE=…` (expose automatiquement toutes les tables distantes) | `ch_engine`, `engine_template` |
| `clickhouse` | `clickhouse_table` | `CREATE TABLE ENGINE=…` par table (colonnes issues du registre) | `ch_engine`, `engine_template` (peut porter `{table}`) |
| `clickhouse` | `clickhouse_scan` | `CREATE TABLE ENGINE=…`, ClickHouse infère le schéma | `ch_engine`, `engine_template` |

**Postgres est générique.** SQL/MED est une norme ISO, si bien que tout FDW conforme partage la même forme de DDL : `CREATE SERVER … FOREIGN DATA WRAPPER <fdw> OPTIONS(…)`, un `CREATE USER MAPPING` facultatif, puis soit `IMPORT FOREIGN SCHEMA` (quand `supports_import: true`), soit un `CREATE FOREIGN TABLE` explicite par table (quand `false`). Un descripteur `pg_fdw` ne fournit que la variance propre à chaque FDW: nom d'extension, clés d'options du serveur, clés du mappage utilisateur, drapeau d'import, options de table. Tout FDW conforme à la norme est donc pilotable depuis la seule configuration.

**DuckDB prend en charge deux mécanismes.** Une extension exposant un catalogue via ATTACH utilise `duckdb_attach` ; une extension exposant une fonction de table en lecture utilise `duckdb_scan`. Une extension ne correspondant à aucun de ces schémas n'est pas prise en charge.

**ClickHouse prend en charge trois mécanismes**, un par forme de moteur d'intégration : un moteur DATABASE relationnel qui expose automatiquement toutes les tables distantes (`clickhouse_database`, par exemple Redis/MySQL), un moteur par table dont le registre fournit les colonnes (`clickhouse_table`, par exemple le pont JDBC/ODBC; le `engine_template` peut porter un caractère de remplacement `{table}` que le runtime lie), et un moteur fichier/lac/URL dont ClickHouse infère le schéma (`clickhouse_scan`, par exemple HDFS/URL). SQLite (moteur DATABASE, fichier, sans serveur) et Hudi (lakehouse, sans copie) sont livrés d'origine.

Une valeur `kind` inconnue échoue bruyamment au démarrage, si bien qu'une coquille dans un descripteur ne laisse jamais un type de source inaccessible en silence.

### Contrôle par sondage {: #probe-gating }

La disponibilité est vérifiée au moment de l'attachement contre le catalogue de découverte standard de chaque moteur :

- **Postgres.** Vérifie `pg_extension`, puis `pg_available_extensions`.
- **DuckDB.** Exécute `INSTALL`/`LOAD` et vérifie `duckdb_functions()` pour le `probe_symbol` déclaré.
- **ClickHouse.** Vérifie `system.table_engines` pour le `ch_engine` déclaré ; son absence de la build échoue bruyamment.

Une extension déclarée mais non installable échoue bruyamment, sans saut silencieux ni repli. Un connecteur dont le sondage échoue n'est pas actif pour ce déploiement.

### Variables de gabarit {: #template-variables }

Chaque valeur de `server_options`, `user_mapping` et `table_options`, ainsi que chaque `remote_schema`, `attach_template`, `scan_template` et `engine_template`, peut employer des caractères de remplacement `{field}`. Champs disponibles :

`{id}`, `{host}`, `{port}`, `{database}`, `{username}`, `{password}`, `{path}`, `{schema_name}`, `{table_name}`, plus toute clé de `federation_hints`. Les modèles d'attach DuckDB reçoivent aussi `{alias}`, l'alias de catalogue interne que Provisa donne à la base attachée.

Un gabarit prend des valeurs brutes et ne met jamais un caractère de remplacement entre guillemets. Provisa écrit chaque valeur avec les règles de guillemetage du moteur, de sorte qu'une valeur contenant un guillemet, un point-virgule, une barre oblique inverse ou un saut de ligne reste à l'intérieur de son littéral ou de son nom :

- Une valeur d'option `pg_fdw` est du texte. La valeur remplie est écrite comme un seul littéral de chaîne : `address: "{host}"` devient `address 'db.example'`. `remote_schema` est écrit comme un seul identifiant.
- `attach_template`, `scan_template` et `engine_template` sont du SQL. `{field}` est écrit comme un littéral de chaîne, `{field:ident}` comme un identifiant et `{field:int}` comme un entier (une valeur qui n'est pas un entier échoue). Pour joindre une valeur à d'autre texte, joignez-la en SQL : `'ducklake:' || {path}` dans DuckDB, `concat({host}, ':', {port})` dans ClickHouse.
- Un caractère de remplacement entre guillemets dans un gabarit SQL (`read_xlsx('{path}')`) échoue à la lecture du descripteur.

Un gabarit référençant un champ inconnu échoue bruyamment au moment de l'attachement, faisant apparaître une discordance descripteur/source avant qu'un DDL cassé n'atteigne le moteur.

### Exemples {: #examples }

**Postgres : MongoDB via `mongo_fdw` (sans import de schéma ; colonnes fournies par table)**

```yaml
# config/custom_connectors.yaml
connectors:
  - engine: postgres
    source_type: mongodb
    kind: pg_fdw
    extension: mongo_fdw
    mechanism: attach_r
    server_options:
      address: "{host}"
      port: "{port}"
    user_mapping:
      username: "{username}"
      password: "{password}"
    supports_import: false
    table_options:
      database: "{database}"
      collection: "{table_name}"
```

**DuckDB : fichiers Excel via `read_xlsx` (fonction de table de balayage)**

```yaml
  - engine: duckdb
    source_type: xlsx
    kind: duckdb_scan
    extension: excel
    install_from_community: false
    probe_symbol: read_xlsx
    scan_template: "read_xlsx({path})"
```

Avec l'un ou l'autre descripteur en place, l'enregistrement d'une source portant le `source_type` déclaré passe par le connecteur personnalisé, sous réserve d'un sondage réussi. Aucun autre changement de configuration n'est nécessaire.

---

## Entrepôts de données comme sources nommées {: #warehouses-as-named-sources }

Snowflake, Databricks et ClickHouse peuvent être enregistrés comme sources nommées indépendamment du moteur de fédération actif.

Une fois enregistré, l'entrepôt est lu par le DirectDriver de la source, qui dépose un réplica dans le magasin de matérialisation du moteur actif, et la requête s'exécute contre ce réplica. Sur le chemin direct habituel (asyncpg, aiomysql), le moteur est entièrement contourné. Ici, le moteur exécute toujours la requête, mais contre un réplica local au lieu de passer par le réseau jusqu'à l'entrepôt à chaque requête.

Les lectures sont nativement Arrow lorsque l'entrepôt le permet : Databricks utilise Cloud Fetch, Snowflake utilise `fetch_arrow_table`, et ClickHouse lit par son interface Arrow native. ClickHouse serveur 26 ou plus récent est requis ; un serveur plus ancien refuse les colonnes UUID dans la sortie Arrow et est refusé à la connexion.

Les paramètres de connexion étendus que les champs standards `host`/`port`/`username`/`password` ne peuvent pas porter vont dans `federation_hints` :

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required — the SQL Warehouse connection detail

  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    federation_hints:
      account: myorg-myaccount    # required — Snowflake account identifier
      warehouse: COMPUTE_WH       # optional — virtual warehouse to use
      role: PROVISA_ROLE          # optional — Snowflake role

  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    port: 8123
    database: analytics
    username: default
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"              # optional — enables TLS on the HTTP interface
      native_port: "9440"         # optional — ClickHouse's native protocol port (9000, 9440 with TLS)
```

`port` est toujours le port HTTP de ClickHouse. Le moteur PostgreSQL lit une source ClickHouse sur place via pg_clickhouse. Avec `native_port` déclaré, il s'attache avec le pilote binaire de pg_clickhouse à ce port, qui garde ses connexions ouvertes. Sans lui, l'attachement utilise le pilote http sur `port`, qui ouvre une nouvelle connexion pour chaque instruction qu'il envoie à ClickHouse. Une sous-requête exécutée une fois par ligne externe envoie une instruction par ligne. Sous concurrence, les connexions fermées peuvent épuiser les ports locaux de l'hôte du moteur à environ 470 nouvelles connexions par seconde vers une même adresse ClickHouse, après quoi les lectures de la source échouent avec `Connection reset by peer`. Déclarez `native_port` pour une source ClickHouse lue sur le moteur PostgreSQL. Une valeur qui n'est pas un port de 1 à 65535 est refusée à l'enregistrement de la source, de même que `native_port` sur tout autre type de source.

L'enregistrement comme source nommée est indépendant du choix du même entrepôt comme moteur de fédération. Une source Snowflake sur un moteur DuckDB dépose un réplica dans DuckDB, non dans Snowflake.

Les données objet et lac dans le cloud (fichiers parquet, csv, iceberg et delta_lake sur S3, GCS ou R2) forment un type de source distinct. Elles s'attachent sur place quand le moteur actif a un connecteur ATTACH pour ce type ; aucun réplica n'est donc déposé et le moteur scanne directement le stockage objet. Les identifiants de ces sources vont aussi dans `federation_hints` :

```yaml
sources:
  - id: r2-events
    type: parquet
    path: s3://my-bucket/events/2026/*.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}     # Cloudflare R2 account (S3-compatible)
```

---

## Champs de configuration des sources {: #source-configuration-fields }

Toutes les sources partagent un jeu commun de champs.

| Champ | Requis | Par défaut | Description |
| ------- | ---------- | --------- | ------------- |
| `id` | Oui | — | Identifiant unique ; alphanumérique avec tirets/soulignés |
| `type` | Oui | — | Type de source (voir les tableaux ci-dessus) |
| `host` | Non | `""` | Nom d'hôte ou IP |
| `port` | Non | `0` | Numéro de port |
| `database` | Non | `""` | Nom de la base |
| `username` | Non | `""` | Nom d'utilisateur |
| `password` | Non | `""` | Mot de passe ; utilisez `${env:VAR}` ou `${secret:NAME}` plutôt qu'un littéral (voir ci-dessous) |
| `path` | Non | `null` | Chemin de fichier ou URI cloud pour les sources fondées sur des fichiers et les sources objet/lac |
| `base_url` | Non | `null` | URL de base pour les sources OpenAPI |
| `pool_min` | Non | `1` | Minimum de connexions que chaque processus worker garde ouvertes vers cette source |
| `pool_max` | Non | `10` | Maximum de connexions que chaque processus worker ouvre vers cette source ; voir [Connexions à une source](how-to-scale.md#connections-to-a-source) |
| `use_pgbouncer` | Non | `false` | Router les connexions à travers PgBouncer |
| `pgbouncer_port` | Non | `6432` | Port PgBouncer |
| `cache_enabled` | Non | `true` | Activer la mise en cache des réponses d'API |
| `cache_ttl` | Non | `null` | TTL du cache en secondes ; hérite du défaut global s'il vaut null |
| `cache_catalog` | Non | `null` | Catalogue fédéré pour le cache d'API ; par défaut, le catalogue propre à la source |
| `cache_schema` | Non | `api_cache` | Schéma au sein du catalogue de cache |
| `naming_convention` | Non | `null` | Surcharger la convention de nommage globale pour cette source |
| `federation_hints` | Non | `{}` | Propriétés de session transmises au moteur de fédération, et paramètres de connexion étendus pour les sources d'entrepôt |
| `mapping` | Non | `{}` | Réglages de connecteur propres au type pour les sources NoSQL et SaaS (par exemple `auth_type` SharePoint, `auth_type` Salesforce, `use_token` Splunk) |
| `allowed_domains` | Non | `[]` | Restreindre la source à des domaines précis ; vide = sans restriction |
| `description` | Non | `""` | Description lisible |

---

## Sources Kafka {: #kafka-sources }

Les topics Kafka se configurent séparément sous `kafka_sources`, indexés par l'`id` de source d'une source `kafka` enregistrée.

```yaml
kafka_sources:

  - id: kafka-support
    topics:

      - id: tickets
        topic: support.tickets
        domain_id: sales-analytics
        description: "Inbound support tickets"
        default_window: 1h
        columns:

          - name: id
          - name: subject
          - name: status
          - name: created_at
```

| Champ | Description |
| ------- | ------------- |
| `id` | Doit correspondre à l'`id` d'une source de `type: kafka` |
| `topics[].id` | Nom logique de ce topic au sein de Provisa |
| `topics[].topic` | Nom du topic Kafka |
| `topics[].domain_id` | Domaine auquel appartient ce topic |
| `topics[].description` | Description lisible |
| `topics[].default_window` | Fenêtre temporelle par défaut pour les requêtes fenêtrées (par exemple `1h`) |
| `topics[].columns` | Définitions de colonnes pour le schéma du topic |

---

## Sous-types de colonne {: #column-subtypes }

Certains types de colonne portent un sens supplémentaire qui intéresse les surfaces. Provisa les représente comme des **sous-types** : chaque sous-type a un type de base canonique (text, bigint ou numeric) pour les moteurs et les opérations qui n'ont besoin que d'un type simple, et son propre nom pour les surfaces qui peuvent employer la forme plus riche.

L'enregistrement note le sous-type chaque fois que le type natif de la source correspond à l'un d'eux. Une colonne Postgres `inet` s'enregistre comme le sous-type `inet` ; une colonne Trino `ipaddress` s'enregistre de la même façon. Dès lors, chaque surface décide indépendamment :

- **pgwire** rapporte l'OID de type Postgres du sous-type (`inet` → 869, `cidr` → 650, `macaddr` → 829, `xml` → 142, `point` → 600, `oid` → 26, `money` → 790) et envoie les valeurs au format texte de Postgres.
- **GraphQL** nomme le scalaire du sous-type (`IPAddress`, `CIDR`, `MACAddress`, `XML`, `Point`, `OID`, `Money`), sérialisé comme son type de base.
- **Arrow Flight** porte le sous-type comme un type d'extension Arrow.
- Les **moteurs** qui ont le type natif l'utilisent ; les autres utilisent le type de base canonique avec la sémantique correcte (ordre et égalité normalisés pour `inet` ; arithmétique numérique pour `money`).

| Sous-type | Type de base | Sémantique |
|---|---|---|
| `inet` | `text` | Ordre et égalité d'adresses IP ; 10.0.0.1 égale 10.0.0.1/32 |
| `cidr` | `text` | Réseau CIDR ; ordre et égalité comme adresse de réseau |
| `macaddr` | `text` | Adresse MAC ; comparaison de texte |
| `xml` | `text` | Document XML ; comparaison de texte |
| `point` | `text` | Point 2D `(x,y)` ; comparaison de texte |
| `oid` | `bigint` | Identifiant d'objet Postgres ; arithmétique et ordre entiers |
| `money` | `numeric` | Devise à décimale fixe ; arithmétique et ordre numériques |

Les pilotes de source font correspondre leurs types natifs aux sous-types à l'enregistrement. Quand le type natif équivaut à un sous-type, il y correspond :

| Sous-type | Types natifs qui s'enregistrent comme lui |
|---|---|
| `inet` | Postgres, CockroachDB et YugabyteDB `inet` ; Trino `ipaddress` ; ClickHouse `IPv4` et `IPv6` (aussi dans `Nullable` ou `LowCardinality`) ; Elasticsearch `ip` ; Cassandra `inet` ; DuckDB `INET` |
| `cidr` | Postgres, CockroachDB et YugabyteDB `cidr` (son propre sous-type, puisque Postgres a un type `cidr` distinct) |
| `money` | Postgres `money` ; SQL Server `money` et `smallmoney` |
| `xml` | Postgres et SQL Server `xml` ; Oracle `XMLTYPE` |
| `geometry` | MySQL, MariaDB, TiDB et SingleStore `point`, `linestring`, `polygon` et les autres types spatiaux ; SQL Server `geometry` ; Elasticsearch `point` et `shape` |
| `geography` | SQL Server `geography` ; Elasticsearch `geo_point` et `geo_shape` |
| `point` | Postgres `point` |

Un type absent de ce tableau s'enregistre comme son type de base le plus proche. Les tables du modèle ne changent jamais après l'enregistrement ; réenregistrer une source ne change pas le sous-type noté d'une colonne.

---

## Visibilité des colonnes {: #column-visibility }

Le champ `visible_to` de chaque colonne est une liste d'identifiants de rôles pouvant voir cette colonne.

```yaml
columns:

  - name: email
    visible_to: [admin]        # only admin role sees this column

  - name: region
    visible_to: [admin, analyst]  # both roles see this column
```

Les colonnes absentes de la liste `visible_to` d'un rôle n'apparaissent pas dans le schéma GraphQL de ce rôle et ne peuvent être ni interrogées ni référencées dans des filtres.

---

## Relations {: #relationships }

Les relations connectent deux tables enregistrées et apparaissent comme des champs imbriqués en GraphQL.

```yaml
relationships:

  - id: orders-to-customers
    source_table_id: orders
    target_table_id: customers
    source_column: customer_id
    target_column: id
    cardinality: many-to-one
```

| Champ | Requis | Description |
| ------- | ---------- | ------------- |
| `id` | Oui | Identifiant unique de cette relation |
| `source_table_id` | Oui | Table qui porte la clé étrangère |
| `target_table_id` | Oui | Table référencée ; vide pour les relations calculées |
| `source_column` | Oui | Colonne de la table source |
| `target_column` | Oui | Colonne de la table cible ; vide pour les relations calculées |
| `cardinality` | Oui | `many-to-one` ou `one-to-many` |
| `materialize` | Non | Créer automatiquement une vue matérialisée pour les jointures inter-sources. Sur une arête adossée à une jonction, la vue couvre le parcours à deux sauts, non une jointure directe |
| `refresh_interval` | Non | Intervalle de rafraîchissement de la MV en secondes (par défaut : 300) |
| `target_function_name` | Non | Nom de la fonction de base de données pour les relations calculées |
| `function_arg` | Non | Quel argument de la fonction reçoit la valeur de la colonne source |
| `alias` | Non | Type de relation lisible (par exemple `WORKS_FOR`) |
| `graphql_alias` | Non | Nomme le champ SDL que cette relation expose sur le type parent. En son absence, le nom est dérivé du `field_name` de la table cible et de la cardinalité de la relation. |
| `disable_cypher` | Non | Quand `true`, exclure cette relation des arêtes du graphe Cypher |
| `source_json_key` | Non | Extraire cette clé de la colonne source comme objet JSON avant le JOIN |
| `via_table` | Non | Nom de table enregistrée de la jonction que traverse cette arête. La renseigner rend l'arête adossée à une jonction ; la laisser vide en fait une arête de clé étrangère |
| `via_source_column` | Non | Colonne de jonction appariée à `source_column`. Séparée par des virgules et positionnelle pour une clé composite |
| `via_target_column` | Non | Colonne de jonction appariée à `target_column` |
| `via_type_column` | Non | Colonne discriminante, quand une même jonction porte plusieurs types de relation |
| `via_type_value` | Non | La valeur de discriminant à laquelle cette arête est fixée |
| `via_label_source` | Non | Quelle désignation nomme le type Cypher : `column` (la valeur du discriminant), `table` (le nom de la table de jonction) ou `fixed` (l'alias déclaré). Toutes sont mises en UPPER_SNAKE_CASE |

### Relations adossées à une jonction {: #junction-backed-relationships }

Vous pouvez déclarer une table associative comme relation Cypher à part entière, au lieu d'un nœud. Ses colonnes deviennent alors les attributs de la relation :

```yaml
relationships:

  - id: pets-bonded-pair
    source_table_id: pets
    target_table_id: pets
    source_column: id
    target_column: id
    cardinality: one-to-many
    via_table: pet_companions
    via_source_column: pet_id
    via_target_column: companion_pet_id
    via_type_column: relation_type
    via_type_value: bonded pair
    via_label_source: column
```

La jonction est une table enregistrée comme une autre, et elle doit l'être avant qu'une relation puisse la nommer. Déclarez une relation par valeur de discriminant. Trois lignes sur `pet_companions` donnent `BONDED_PAIR`, `LITTERMATE` et `SHARES_ENCLOSURE` comme trois types Cypher distincts, chacun portant les autres colonnes de la ligne de jonction comme propriétés d'arête. La configuration de démo livrée déclare exactement cela.

Une arête de jonction n'existe que dans Cypher. L'émetteur de jointures GraphQL construit sa clause `ON` pour une seule paire de colonnes et n'a pas de place pour le second saut, donc les arêtes de jonction sont absentes du SDL généré et de `pg_constraint`. La table de jonction elle-même reste interrogeable comme son propre champ racine. Elle est retirée du côté nœuds du schéma du graphe Cypher, si bien qu'elle n'apparaît jamais comme label de nœud.

`materialize: true` fonctionne aussi sur une arête de jonction. Ce qui est matérialisé, c'est tout le parcours : la vue contient le saut source, le saut de jonction, le discriminant et les colonnes propres de la jonction à côté de celles de la cible. La jonction est une troisième patte de la jointure, donc le fait que l'arête franchisse des sources se juge sur les trois tables. Une jonction placée dans une autre source que les deux tables qu'elle relie est matérialisée même quand ces deux-là partagent une source. Chaque déclaration matérialise un type d'arête, donc une vue construite pour `bonded pair` ne répond jamais à un parcours `littermate`.

Valeurs de cardinalité :

- `many-to-one` : chaque ligne source correspond à une ligne cible (clé étrangère vers clé primaire)
- `one-to-many` : chaque ligne source correspond à plusieurs lignes cibles (l'inverse)

---

## Règles de sécurité au niveau des lignes {: #row-level-security-rules }

Les règles RLS injectent des clauses `WHERE` au moment de la requête, dans la portée d'un rôle et facultativement d'une table ou d'un domaine.

```yaml
rls_rules:

  - table_id: orders          # applies to orders table only
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.

  - domain_id: sales-analytics  # applies to every table in domain
    role_id: analyst
    filter: "tenant_id = current_setting('provisa.tenant_id')"
    description: Analysts read only their own tenant's rows.
```

Lorsqu'une règle au niveau du domaine et une règle au niveau de la table coexistent pour le même rôle, la règle au niveau de la table l'emporte.

| Champ | Requis | Description |
| ------- | ---------- | ------------- |
| `table_id` | Conditionnel | Table à laquelle appliquer la règle ; mutuellement exclusif avec `domain_id` |
| `domain_id` | Conditionnel | Domaine auquel appliquer la règle ; s'applique à toutes les tables du domaine |
| `role_id` | Oui | Rôle auquel s'applique cette règle |
| `filter` | Oui | Prédicat SQL injecté dans le `WHERE` ; peut référencer des variables de session |
| `description` | Oui | À quoi sert la règle, telle qu'une revue d'accès la lit |

---

## Fonctions et webhooks {: #functions-and-webhooks }

### Fonctions de base de données {: #db-functions }

Suivez une fonction de base de données et exposez-la comme requête ou mutation GraphQL.

Les sources de type base de données peuvent aussi découvrir automatiquement leurs procédures stockées et leurs fonctions depuis le catalogue du fournisseur (`pg_proc`, `information_schema.routines`, ou les équivalents du fournisseur), évitant d'avoir à enregistrer chacune à la main. La découverte lit `prokind` et `provolatile` : les fonctions immuables ou stables s'enregistrent comme relations paramétrées (les arguments de la procédure deviennent des paramètres de requête, sur la même forme que les tables GET d'OpenAPI), et les procédures volatiles s'enregistrent comme mutations ou fonctions suivies. Les routines découvertes traversent la gouvernance d'étape 2 exactement comme celles enregistrées à la main.

```yaml
functions:

  - name: get_customers_by_region
    source_id: sales-pg
    schema: public
    function_name: get_customers_by_region
    returns: customers
    domain_id: sales-analytics
    description: "Returns customers filtered by region"
    visible_to: [admin, analyst]
    kind: query
    arguments:

      - name: p_region
        type: String
```

| Champ | Requis | Par défaut | Description |
| ------- | ---------- | --------- | ------------- |
| `name` | Oui | — | Nom du champ GraphQL |
| `source_id` | Oui | — | Source contenant la fonction |
| `schema` | Non | `public` | Schéma de la base |
| `function_name` | Oui | — | Nom réel de la fonction dans la base |
| `returns` | Oui | — | Identifiant de la table enregistrée que la fonction retourne |
| `arguments` | Non | `[]` | Liste de définitions d'arguments `{name, type}` |
| `visible_to` | Non | `[]` | Rôles auxquels la fonction est affectée (vide : tous les rôles). Une `mutation` exige en plus le droit `write` |
| `domain_id` | Non | `""` | Domaine auquel appartient cette fonction |
| `description` | Non | `null` | Description du champ GraphQL |
| `kind` | Non | `mutation` | `"query"` ou `"mutation"` |

### Webhooks

Exposez un endpoint HTTP externe comme requête ou mutation GraphQL.

```yaml
webhooks:

  - name: notify_support
    url: http://localhost:9999/notify
    method: POST
    timeout_ms: 3000
    domain_id: sales-analytics
    description: "Send a support notification"
    visible_to: [admin]
    kind: mutation
    arguments:

      - name: message
        type: String
```

| Champ | Requis | Par défaut | Description |
| ------- | ---------- | --------- | ------------- |
| `name` | Oui | — | Nom du champ GraphQL |
| `url` | Oui | — | URL de l'endpoint du webhook |
| `method` | Non | `POST` | Méthode HTTP |
| `timeout_ms` | Non | `5000` | Délai d'attente de la requête en millisecondes |
| `returns` | Non | `null` | Identifiant de table enregistrée, ou null pour un type en ligne |
| `inline_return_type` | Non | `[]` | Liste de champs `{name, type}` pour des formes de retour personnalisées |
| `arguments` | Non | `[]` | Liste de définitions d'arguments `{name, type}` |
| `visible_to` | Non | `[]` | Rôles pouvant appeler ce webhook |
| `domain_id` | Non | `""` | Domaine auquel appartient ce webhook |
| `description` | Non | `null` | Description du champ GraphQL |
| `kind` | Non | `mutation` | `"query"` ou `"mutation"` |

---

## Authentification {: #authentication }

L'authentification se configure sous la clé `auth`.

| Fournisseur | Description |
| ---------- | ------------- |
| `none` | Aucune authentification ; toutes les requêtes traitées comme le `default_role` |
| `firebase` | Firebase Authentication ; exige `project_id` et `service_account_key` |
| `keycloak` | Keycloak OIDC |
| `oauth` | OAuth 2.0 générique |
| `simple` | Nom d'utilisateur et mot de passe sans fournisseur externe |

```yaml
auth:
  provider: firebase
  assignments_source: provisa   # "claims" or "provisa"
  default_role: analyst
  default_assignments:

    - role_id: analyst
      domain_id: "*"
  firebase:
    project_id: ${env:FIREBASE_PROJECT_ID}
    service_account_key: ${env:FIREBASE_SERVICE_ACCOUNT_KEY}
```

`assignments_source: claims` lit les attributions de rôles depuis les revendications du JWT. `assignments_source: provisa` les lit depuis le magasin d'attributions propre à Provisa.

Avec plusieurs organisations, laissez `default_assignments` vide. Le rôle de chaque personne vient de son invitation ou de son administrateur.

Avec `firebase`, placez tout ce que Provisa lit sur une personne dans les revendications personnalisées du compte, définies avec `set_custom_user_claims` de l'Admin SDK : `roles`, les listes de droits et les attributs que comparent les règles de ligne. Provisa relit le compte tant qu'une connexion pgwire ou Bolt est ouverte, et tant qu'un abonnement s'exécute si ses rôles viennent des revendications (`assignments_source: claims`) ou si `auth.directory` est défini. Une revendication qui ne figure que dans le jeton, comme une revendication passée à `create_custom_token` ou ajoutée par une fonction de blocage, n'est pas sur le compte. La connexion ou l'abonnement prend alors fin et demande à la personne de se reconnecter. Il en va de même quand une revendication est modifiée sur le compte ou en est retirée.

---

## Routage d'exécution {: #execution-routing }

**Exécution directe.** Une requête qui ne touche qu'une source relationnelle va directement au pilote propre de cette source, en moins de 100 ms. Un type de source emprunte ce chemin quand Provisa connaît à la fois son dialecte SQL et son connecteur.

**Exécution fédérée.** Une requête sur plusieurs sources, ou sur une source sans pilote direct, passe par le moteur de fédération. Provisa en fournit un embarqué ; pour les grands déploiements, faites-le pointer vers votre propre cluster compatible.

**Statistiques.** Quand une table est enregistrée, Provisa exécute `ANALYZE` sur chaque table publiée afin que l'optimiseur fondé sur les coûts dispose des nombres de lignes, des proportions de nulls, des valeurs distinctes et des min/max. En cas d'échec, l'échec est journalisé et l'enregistrement continue.

---

## Sources graphe et sémantiques {: #graph-semantic-sources }

### Neo4j

Enregistrez une base de données graphe Neo4j comme source interrogeable. Les intendants rédigent des requêtes Cypher qui projettent des valeurs scalaires ; Provisa met les résultats en cache et les expose comme types GraphQL.

Les requêtes Cypher doivent utiliser des accès aux propriétés dans la clause `RETURN` (`RETURN n.id AS id, n.name AS name`). L'enregistrement refuse une requête qui renvoie des objets nœuds.

#### Enregistrement par fichier de configuration {: #config-file-registration }

Déclarez une source `neo4j` et ses tables en YAML. Chaque table exige un `query_template` (le Cypher qui produit ses lignes) et des colonnes typées. La clé `query_template` est invalide pour tout autre type de source.

Une source exige `host`, `port` et `database`. Définissez `federation_hints: {use_https: "true"}` pour la joindre en HTTPS ; sans ce réglage, les requêtes et les identifiants qu'elles portent passent en http non chiffré. Les lignes sont récupérées en envoyant `{"statements": [{"statement": <cypher>}]}` en POST à `/db/<database>/tx/commit` (l'API de transaction HTTP de Neo4j). Une réponse avec une liste `errors` non vide est traitée comme une requête échouée, pas comme un résultat vide.

Chaque colonne exige `data_type`. Le chargeur fait correspondre les types de configuration au type de colonne d'API utilisé au moment de la requête :

| `data_type` de configuration | Type d'API |
|---|---|
| `varchar`, `text`, `string`, `char` | string |
| `integer`, `int`, `bigint`, `smallint` | integer |
| `float`, `double`, `real`, `decimal`, `numeric`, `number` | number |
| `boolean`, `bool` | boolean |
| `json`, `jsonb` | jsonb |

`varchar(N)` et `decimal(10,2)` sont acceptés, et c'est le type de base avant la parenthèse qui est utilisé.

L'enregistrement persiste une ligne `api_sources` et une ligne `api_endpoints` par table, de sorte que les tables survivent à un redémarrage sans relire le fichier. Les points d'entrée REST d'administration sous `/admin/sources/neo4j` écrivent les mêmes lignes.

```yaml
sources:
  - id: graph
    type: neo4j
    host: neo4j
    port: 7474
    database: neo4j
    cache_ttl: 300

tables:
  - source_id: graph
    schema: neo4j
    table: person_skills
    query_template: >-
      MATCH (p:Person)-[:HAS_SKILL]->(s:Skill)
      RETURN p.name AS name, s.skill AS skill, p.experience AS years
    columns:
      - name: name
        data_type: varchar
      - name: skill
        data_type: varchar
      - name: years
        data_type: integer
```

#### Register Table dans l'interface {: #register-table-in-the-ui }

Une source neo4j n'a pas de tables à lister, donc le formulaire Register Table demande la table au lieu d'en proposer une.

1. Choisissez la source neo4j et un domaine. Les sélecteurs de schéma et de table, la case à cocher de découverte et le sélecteur de filigrane n'apparaissent pas ; la source n'est jamais introspectée.
2. Saisissez un nom de table et le Cypher. Le Cypher doit projeter des scalaires (`RETURN a.name AS name`) ; une projection qui retourne un nœud ou une liste est signalée comme une erreur.
3. Appuyez sur Aperçu. Le formulaire exécute le Cypher avec `LIMIT 5` via la requête GraphQL `neo4jPreview` et remplit la liste des colonnes à partir des lignes retournées, typées comme `text`, `integer`, `double`, `boolean` ou `json`. Un aperçu échoué conserve le Cypher dans l'éditeur et affiche le message.
4. Ajustez la visibilité, les alias ou le masquage comme pour toute table, puis enregistrez. Le formulaire refuse de soumettre tant qu'un aperçu n'a pas typé les colonnes, et le serveur refuse une table neo4j qui ne porte aucun Cypher (`schema.neo4j_query_required`).

Le Cypher est stocké avec la table comme `queryTemplate`, s'affiche sur la vue de lecture de la table, et persiste exactement comme le fait un enregistrement par fichier de configuration : une ligne `api_sources` et une ligne `api_endpoints` que le prochain démarrage hydrate. Modifier la table repersiste un Cypher modifié.

#### Enregistrement API d'administration {: #admin-rest-registration }

```graphql
# POST /admin/graphql
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7474
    database: "neo4j"
    cacheTtl: 300
  }) {
    success
    message
  }
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "person_skills"
    queryTemplate: "MATCH (p:Person)-[:HAS_SKILL]->(s:Skill) RETURN p.name AS name, s.skill AS skill, p.experience AS years"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "skill", dataType: "text", visibleTo: ["analyst"] }
      { name: "years", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

Le point d'entrée d'aperçu (`POST /admin/sources/neo4j/{id}/preview`) retourne des lignes d'exemple et bloque l'enregistrement si le Cypher retourne des objets nœuds.

### SPARQL

Enregistrez n'importe quel triplestore conforme à SPARQL 1.1 (Apache Jena Fuseki, Virtuoso, Stardog, etc.) comme source interrogeable.

Les requêtes doivent être des requêtes `SELECT`. Les noms de variables de la clause `SELECT` deviennent automatiquement des noms de colonnes.

```graphql
# POST /admin/graphql
mutation {
  createSource(input: {
    id: "knowledge-graph"
    type: "sparql"
    host: "http://fuseki:3030/ds/sparql"
    federationHintsJson: "{\"default_graph_uri\": \"http://example.org/graph\"}"
    cacheTtl: 600
  }) {
    success
    message
  }
  registerTable(input: {
    sourceId: "knowledge-graph"
    domainId: "catalog"
    schemaName: "sparql"
    tableName: "product_categories"
    queryTemplate: "SELECT ?product ?label ?category WHERE { ?product a :Product ; rdfs:label ?label ; :hasCategory ?category . }"
    cacheTtl: 600
    columns: [
      { name: "product", dataType: "text", visibleTo: ["analyst"] }
      { name: "label", dataType: "text", visibleTo: ["analyst"] }
      { name: "category", dataType: "text", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

Les deux connecteurs utilisent le pipeline de cache des sources d'API. Les résultats sont stockés dans PostgreSQL avec un TTL configurable, ce qui les rend disponibles pour des JOIN fédérés inter-sources.

---

#### Enregistrement par fichier de configuration et par l'interface {: #config-file-and-ui-registration }

Le `host` d'une source `sparql` est l'URL de son point de terminaison SPARQL (le formulaire Sources le stocke de la même manière). Chaque table sous elle porte `query_template`, un SELECT dont les variables sont les colonnes. L'aperçu type chaque colonne d'après le type de données XSD que partagent ses liaisons : les types entiers en `integer`, `xsd:decimal`, `xsd:double` et `xsd:float` en `double`, `xsd:boolean` en `boolean`, `xsd:date` en `date` et `xsd:dateTime` en `timestamp`. Une IRI, un nœud anonyme, une chaîne simple ou étiquetée par une langue, ou une variable dont les liaisons diffèrent de type, est `text`.

```yaml
sources:
- id: sparql-demo
  type: sparql
  host: http://localhost:23030/provisa/query
tables:
- source_id: sparql-demo
  domain_id: shelter
  schema: sparql
  table: volunteer
  query_template: >-
    PREFIX s: <http://provisa.dev/shelter#>
    SELECT ?volunteer_id ?name WHERE { ?v a s:Volunteer ; s:id ?volunteer_id ; s:name ?name }
  columns:
  - { name: volunteer_id, data_type: text, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
```

Register Table fonctionne de la même manière que pour Neo4j : choisissez la source, saisissez un nom de table et le SELECT, appuyez sur Aperçu (la requête `sparqlPreview` l'exécute avec `LIMIT 5` et remplit la liste des colonnes), puis enregistrez. L'enregistrement persiste une ligne `api_sources` et une ligne `api_endpoints` (POST encodé en formulaire vers le chemin du point de terminaison, normaliseur `sparql_bindings`), les mêmes lignes qu'écrit un enregistrement par fichier de configuration, et le moteur natif atterrit les lignes via la même chaîne de récupération que Neo4j.

**Pushdown.** Quand une instruction lit une table SPARQL seule (sans jointure), ses conditions sur les colonnes de la table passent dans la requête envoyée au point de terminaison. Le SELECT enregistré devient une sous-requête, `SELECT * WHERE { { <the SELECT> } FILTER(...) }`, ses lignes `PREFIX` et `BASE` restant devant.
- Poussées : l'égalité et `IN` sur une colonne `text` (comparées comme `STR(?var)`, de sorte qu'une IRI correspond à son texte) ; toute comparaison sur une colonne `integer` ou `double` ; l'égalité sur un `boolean`.
- Non poussées : les autres conditions, comme une comparaison d'ordre sur du texte, une date, une fonction d'une colonne ou un paramètre lié. Elles sont appliquées aux lignes que Provisa reçoit.
- Chaque condition est appliquée de nouveau aux lignes, donc en pousser une ne fait que réduire ce qui est récupéré.
- Le `LIMIT` de l'instruction n'est poussé que si toutes les conditions l'ont été et que l'instruction ne groupe pas, n'agrège pas et n'utilise ni `DISTINCT`, ni `ORDER BY`, ni `OFFSET`.
- Une réponse réduite est mise en cache sous sa propre requête, séparément de celle de la table entière.

#### Raisonneur {: #reasoner }

Une source `sparql` peut nommer un raisonneur et un document d'axiomes OWL. Une table dont la requête est une seule IRI entre chevrons sert alors cette classe ou cette propriété telle que les axiomes l'infèrent :
- une classe : une colonne, ses membres ;
- une propriété d'objet ou de données : deux colonnes, chaque sujet et sa valeur.

```yaml
sources:
- id: kyc-graph
  type: sparql
  host: http://localhost:23030/kyc/query
  cache_ttl: 3600
  mapping:
    reasoner: hermit
    axioms: |
      @prefix : <http://example.org/kyc#> .
      @prefix owl: <http://www.w3.org/2002/07/owl#> .
      :controls a owl:ObjectProperty, owl:TransitiveProperty .
      :SanctionedParty a owl:Class .
      :SanctionsExposed owl:equivalentClass [ a owl:Restriction ;
        owl:onProperty [ owl:inverseOf :controls ] ; owl:someValuesFrom :SanctionedParty ] .
tables:
- source_id: kyc-graph
  domain_id: kyc
  schema: kyc
  table: sanctions_exposed
  query_template: <http://example.org/kyc#SanctionsExposed>
  columns:
  - { name: party, data_type: text, visible_to: [compliance] }
- source_id: kyc-graph
  domain_id: kyc
  schema: kyc
  table: controls
  query_template: <http://example.org/kyc#controls>
  columns:
  - { name: controller, data_type: text, visible_to: [compliance] }
  - { name: controlled, data_type: text, visible_to: [compliance] }
```

Les axiomes peuvent être écrits dans toute syntaxe que lit l'OWL API : Turtle, RDF/XML, syntaxe fonctionnelle OWL ou syntaxe Manchester. HermiT est le seul raisonneur.

Quand une table inférée est lue, le raisonneur :
1. lit les classes et propriétés que nomment les axiomes ;
2. envoie au point de terminaison un `CONSTRUCT` pour chaque triplet de ces propriétés et chaque appartenance à ces classes, en demandant du N-Triples ;
3. classe cette tranche selon les axiomes ;
4. renvoie les faits qui en découlent.

Toutes les tables inférées d'une source partagent une classification, réutilisée pendant le TTL de cache de la table. La déclaration de fraîcheur de la source fixe donc la fréquence à laquelle elle raisonne : `cache_ttl` pour une table en direct, le rafraîchissement du réplica pour un réplica, et une seule fois pour un TTL de `-1`. Ce que sert une table inférée est gouverné pour chaque lecteur comme toute autre table.

HermiT s'exécute comme un programme séparé, jamais dans le serveur. Il tourne sur un JDK 21 Eclipse Temurin figé, avec HermiT, l'OWL API et leurs bibliothèques dans son class path. Chaque élément est téléchargé à la première utilisation, vérifié contre le SHA-256 que fige Provisa et mis en cache sous la racine du cache des dépendances d'exécution (`$PROVISA_RUNTIME_DEPS_CACHE`, par défaut `~/.cache/provisa/runtime_deps`). Un téléchargement qui échoue, ou un fichier dont la somme diffère de celle figée, fait échouer la lecture en le nommant.

### Wikidata

Wikidata est une source SPARQL de marque : son point de terminaison est préréglé sur le Wikidata Query Service et ne demande aucun identifiant. Tout le reste est la source SPARQL générique : le même en-tête User-Agent, la même gestion du format de résultat et les mêmes règles de pushdown s'appliquent. Les tables se définissent par des requêtes SPARQL SELECT, comme sur toute source SPARQL.

**Tables de départ.** La source Wikidata livre un ensemble de tables de référence que votre organisation est susceptible de joindre à ses propres données :

- Les pays avec leurs codes ISO, leur capitale et leur population
- Les devises
- Les langues
- Les régions administratives
- Les organisations avec des identifiants comme LEI, ticker et ISIN

Chacune est une requête bornée exposée comme table typée. Enregistrez celles dont vous avez besoin ; aucune n'est enregistrée automatiquement.

**Tables à partir de n'importe quelle classe.** Au-delà des tables de départ, la source Wikidata vous laisse construire une table à partir des instances de n'importe quelle classe. Cherchez une classe par son nom, ou parcourez depuis une classe large vers ses classes plus étroites (sous-classe de). Une fois la classe choisie, la source propose ses propriétés les plus utilisées comme colonnes et affiche le nombre d'instances de la classe. Pour les grandes classes, un filtre est demandé avant l'enregistrement de la table, afin que la requête reste dans la limite de temps du point de terminaison Wikidata.

**Réplication.** Les tables Wikidata se répliquent par défaut selon un calendrier plutôt que d'être lues en direct, car le point de terminaison public a des limites de débit et les données changent lentement.

**Ancrage du glossaire.** Les termes du glossaire peuvent être ancrés à des éléments Wikidata, de sorte qu'un terme se lie à la fois à une colonne de vos données et au concept que cet élément représente.

```yaml
sources:
- id: wikidata
  type: sparql
  host: https://query.wikidata.org/sparql
  federation_hints: { brand: wikidata }
  replicate: 0
  cache_ttl: 86400
```

Dans un fichier de configuration, vous indiquez vous-même le point de terminaison et l'actualisation quotidienne. Dans le formulaire Sources, choisir Wikidata remplit les deux. Pour une configuration complète, jointe à GLEIF et à vos propres clients, voir l'[exemple détaillé](entities-gleif-wikidata.md).

## Exemples de connexion {: #connection-examples }

### PostgreSQL

```yaml
- id: sales-pg
  type: postgresql
  host: postgres
  port: 5432
  database: provisa
  username: provisa
  password: ${env:PG_PASSWORD}
```

### Snowflake

```yaml
- id: analytics-sf
  type: snowflake
  host: org.snowflakecomputing.com
  port: 443
  database: ANALYTICS
  username: svc_provisa
  password: ${env:SNOWFLAKE_PASSWORD}
  federation_hints:
    account: myorg-myaccount
    warehouse: COMPUTE_WH
```

### Databricks

```yaml
- id: lakehouse-db
  type: databricks
  host: my-workspace.azuredatabricks.net
  password: ${env:DATABRICKS_TOKEN}
  federation_hints:
    http_path: /sql/1.0/warehouses/xxxx
```

### MongoDB

```yaml
- id: reviews-mongo
  type: mongodb
  host: mongodb
  port: 27017
  database: provisa
  username: ""
  password: ""
  cache_ttl: 300
```

### Requête inter-sources {: #cross-source-query }

```graphql
{
  orders(where: {region: {eq: "us"}}) {
    id
    amount
    customers {       # PostgreSQL
      name
      email
    }
    productReviews {  # MongoDB (federated)
      rating
      comment
    }
  }
}
```

Les portions mono-source sont routées directement. Les JOIN inter-sources se fédèrent avec coercition de types automatique.
