# Provisa

**Connectez Postgres, Snowflake et Salesforce. Interrogez en SQL, GraphQL ou avec votre agent d'IA. En 5 minutes.**

Gouverné dès la première requête.

---

Provisa est une data fabric neutre vis-à-vis des fournisseurs et native IA, conçue pour des charges de travail mixtes (opérationnelles et analytiques, lectures et écritures). En dessous se trouve un plan de contrôle des données : un compilateur et un environnement d'exécution qui transforment les composants dont vous disposez déjà en cette data fabric, sur site, dans le cloud, ou à cheval sur les deux sous un seul modèle. Vous déclarez un petit ensemble de primitives sémantiques et toute l'API gouvernée en découle.

Il est construit comme on construit un système d'exploitation. Les pilotes de sources, de moteurs et de secrets se branchent et s'échangent sans réinstallation, les liaisons de commandes répondent aux appels des autres outils et les clients se connectent par des protocoles standard.

Les primitives sont les [sources](docs/sources.md), les [tables](docs/configuration.md#tables), les [relations](docs/configuration.md#relationships), les [termes](docs/ontology.md), les [rôles](docs/access-model.md), les [capacités](docs/access-model.md#capabilities), les [droits](docs/access-model.md#grants), la [portée](docs/access-model.md#scope), les [produits](docs/data-products.md) et les contrats.

Chaque langage se compile vers une seule IR. La gouvernance s'y applique et descend jusque dans la requête native que votre moteur exécute.

Provisa compile chaque requête et la confie à votre moteur. Les résultats reviennent en flux. Il évolue horizontalement et verticalement pour soutenir vos charges de travail, et le gros du calcul est délégué à votre moteur.

Quatre choses découlent du modèle unique :

- **Requêtes multi-sources.** Toute base de données SQL, toute API et tout stockage de fichiers peut être une source, y compris Salesforce, ServiceNow et Stripe. Les systèmes SaaS qui font tourner votre activité se lisent comme des tables à côté de vos bases de données, sur place, sans pipeline préalable vers un entrepôt. La fédération se déclare dans le modèle ; le moteur que vous choisissez l'exécute.
- **Métriques.** Une métrique est un agrégat nommé et gouverné. Définissez-la une fois, et chaque outil et chaque langage qui la demande reçoit la même définition.
- **Ontologie.** Le glossaire métier est un graphe de concepts, de leurs définitions et de leurs relations. Provisa le rattache aux tables et aux colonnes qui contiennent les valeurs. Un concept reste un brouillon tant qu'il n'atteint pas les données. Le glossaire dit ce qu'est un concept ; une métrique dit comment un nombre se calcule.
- **Gouvernance.** Six couches de contrôles sont compilées dans chaque plan de requête, dans chaque langage et sur chaque protocole. Chaque requête est consignée de la même façon : qui a interrogé quoi, avec quel rôle, sous quelle politique. Les traces, métriques et journaux sont enregistrés comme tables interrogeables à côté de vos données métier.

Vous pouvez l'utiliser de deux manières, et elles se combinent :

- **Pour moderniser.** Modélisez votre patrimoine, laissez Provisa générer le SQL natif de chaque source, puis reprenez ce SQL dans le système cible. Provisa sert de passerelle pendant la transition, et vous pouvez vous en passer ensuite.
- **Pour gouverner durablement.** Gardez-le comme le chemin que prend chaque requête, pour que définition, application et audit restent ensemble tant que le patrimoine existe.

## Essayer une démo {: #try-a-demo }

Le plus rapide est une démo en direct dans le navigateur, sans rien installer : [provisa.dev/demos](https://provisa.dev/demos). Chacune ouvre un sandbox privé avec une visite guidée.

Depuis une copie de ce dépôt, vous pouvez exécuter n'importe quelle démo sur votre propre machine :

```bash
./start-ui-install.sh --list-demos     # the demos you can run, and which are published
./start-ui-install.sh --demo weblogs   # start one, with its tour
```

Une démo publiée est récupérée sous forme de bundle prêt à l'emploi ; les autres s'exécutent depuis `demo/named/<name>/`. Exécuter depuis une copie du dépôt exige Rust (`cargo`) : avant le démarrage de l'API, le script de démarrage compile `provisa._encoders`, les encodeurs Rust qu'utilisent pgwire, gRPC et JSON, avec `rust/build-local.sh` lorsque `provisa/_encoders.so` est absent ou plus ancien que ses sources sous `rust/`, et s'arrête si `cargo` manque ou si la compilation échoue. Voir [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) pour toutes les options.

## Le modèle {: #the-model }

Quatre idées portent toute la conception. Chaque source est ramenée à des tables. Chaque requête est ramenée à une forme proche de SQL. L'accessibilité décide de ce qui est interrogé en direct et de ce qui est d'abord copié. Et une stratégie de fraîcheur garde chaque copie, et chaque jeu de données dérivé, aussi à jour que nécessaire.

Commençons par les sources. Chacune s'exprime comme un ensemble de tables à deux dimensions sur un système de types commun, et c'est le seul contrat qu'une source doit remplir pour rejoindre le patrimoine. Une table MySQL ou PostgreSQL en est déjà une. Un résultat de requête GraphQL en devient une une fois aplati. Les triplestores SPARQL et Neo4j ne ressemblent en rien à des tables, mais vous fournissez une requête au résultat tabulaire, et la requête devient l'adaptateur. Quelle que soit la source, le patrimoine voit des lignes, des colonnes et des types. Intégrer un nouveau type de source, c'est remplir ce seul contrat, parfois avec un peu d'aide humaine. Personne n'écrit d'intégration sur mesure.

Les requêtes sont traitées de la même façon. SQL, avec tous ses dialectes, est la langue de l'analyse sur des tables, ce qui fait d'une forme proche de SQL la cible commune naturelle. Chaque requête, dans quelque langage qu'elle arrive, est donc d'abord ramenée à cette forme. SQL et GraphQL s'y ramènent facilement. Les chemins et la sémantique de graphe de Cypher demandent un vrai travail, mais ils y arrivent. Comme tout passe par une seule forme avant toute autre chose, la gouvernance s'applique en un seul endroit, quel que soit le langage de la requête.

Avec des sources tabulaires et une seule forme de requête, le modèle couvre à la fois l'interrogation en direct et l'entreposage, c'est-à-dire ce que fait un moteur de requêtes en direct comme Trino plus la matérialisation sur laquelle ces moteurs s'appuient. L'**accessibilité** relie les deux. Pour une source donnée, le moteur peut-il l'interroger là où elle se trouve, ou faut-il d'abord copier ses données vers un endroit interrogeable ? La réponse sépare le parc entre ce qui se lit en direct et ce qui se copie.

La plupart des bases de données ont déjà une forme de lien direct : `ATTACH` dans DuckDB, `postgres_fdw` dans PostgreSQL, les liens externes de Databricks. La plupart peuvent donc servir de moteur de fédération jusqu'à un certain point. Aucune ne couvre tout. Chacune atteint un ensemble précis de sources et copie le reste, et aucune ne dit clairement ce qui relève de quoi. Le modèle rend l'accessibilité explicite, sous la forme d'un ensemble défini de méthodes par source qui disent ce que le moteur atteint en direct et, par élimination, ce qui doit être copié.

Reste la fraîcheur. Pour chaque source que le moteur n'atteint pas, à quel point sa copie doit-elle être à jour ? En pratique, les réponses sont peu nombreuses : à la demande, selon un calendrier, sur un signal de changement (CDC, un filigrane, un instantané) ou figée. En choisir une par source, c'est toute la politique de fraîcheur.

Les jeux de données dérivés entrent dans la même forme : tables dérivées, agrégats, sortie d'une transformation. Ils s'écrivent dans la même forme, si bien que le lignage vient tout seul. Le chemin de chaque système d'origine jusqu'à une sortie finale est la définition qui l'a produite, lisible de bout en bout. Les construire pose la question de la fraîcheur un cran plus loin : le jeu de données se rafraîchit-il selon un calendrier, seulement quand ses préconditions sont remplies, en continu, ou comme un instantané historique figé ? Les choix sont le même petit ensemble que pour la copie d'une source, et la politique de construction d'un jeu dérivé emploie donc le même vocabulaire.

Les modèles dimensionnels en découlent directement. Les faits et les dimensions d'un schéma en étoile sont des jeux de données dérivés comme les autres. Une dimension est une projection conformée et dédupliquée, et une table de faits est une jointure et une agrégation ramenées à un grain, chacune avec sa propre politique de construction et de fraîcheur. Les dimensions à évolution lente n'exigent rien de spécial, puisqu'un instantané épinglé est de l'historique de type 2 et qu'une reconstruction planifiée est de type 1. Comme le schéma est défini dans le modèle et n'est pas lié aux tables d'un entrepôt, les mêmes faits et dimensions peuvent être construits dans Oracle, dans Databricks, ou laissés virtuels au-dessus d'un moteur MPP, sans remodélisation.

Data Vault s'y insère de la même façon, une couche plus tôt. Les hubs sont des jeux de données dédupliqués par clé métier, les liens sont les relations enregistrées entre eux, et les satellites sont des jeux d'attributs en insertion seule, horodatés, qui conservent l'historique. Un satellite est un jeu de données dérivé suivant la stratégie du signal de changement. Sa date de chargement plus son hashdiff est une capture de changements appliquée à des attributs descriptifs, et son historique en insertion seule est la stratégie de l'instantané épinglé. Les tables point-in-time et bridge sont d'autres jeux de données dérivés, construits pour la vitesse d'interrogation. Un raw vault est donc un ensemble de jeux de données dérivés dans le modèle, et un schéma en étoile en est une projection, les deux générés et les deux portables d'un moteur à l'autre. C'est toujours à vous de décider ce qui devient un hub, le grain d'un satellite et la façon de découper. Une fois la décision prise, elle vit dans le modèle, et aucun ETL ne la soude à un seul entrepôt.

Vous déclarez ces deux modèles avec **deux raccourcis** plutôt qu'avec des vues écrites à la main. Ce sont les briques dont sont faits tous les schémas en étoile et tous les Data Vault, et elles ne vous engagent dans aucune des deux méthodes :

- **`entity`** est une projection d'une source, avec clé et dédupliquée, qui peut garder l'historique. Déclarez la clé, les attributs et un mode d'historique, et Provisa construit une vue matérialisée. Si vous demandez de l'historique, il construit à la place une **MV bitemporelle** (`scd2` → delta, `snapshot` → snapshot). Une seule construction vous donne une **dimension** Kimball (SCD1 ou SCD2) ou un **hub avec satellite** Data Vault.
- **`fact`** se joint à des clés d'entité, se ramène à un grain déclaré et agrège des mesures. Provisa construit une MV d'agrégat plus les relations enregistrées vers les entités. Une seule construction vous donne une **table de faits** en étoile ou un **link** Data Vault ; un fait sans mesure est un link d'ensemble de clés pur.

Chaque `entity` ou `fact` devient exactement les vues matérialisées, réglages bitemporels et relations qu'un modélisateur écrirait sinon à la main : l'entrepôt reste dans le modèle et passe d'un moteur à l'autre sans remodélisation. Déclarez-en un dans l'interface d'administration (le formulaire **Model**) ou par l'API d'administration (`registerEntity` / `registerFact`). Le modèle vous génère une étoile Kimball ou un Data Vault ; il n'impose ni l'un ni l'autre.

### Voyage dans le temps {: #time-travel }

Voyager dans le temps, c'est garder chaque version d'une ligne au lieu de l'écraser, pour pouvoir demander ce qu'étaient les données à n'importe quel moment passé. Les moteurs diffèrent beaucoup dans l'efficacité avec laquelle ils le font ; Provisa en fait donc une propriété de la **définition** de la vue matérialisée, quel que soit le moteur de stockage. Déclarez-le une fois et il fonctionne sur tout stockage capable d'héberger une vue matérialisée.

Ce qui le rend portable, c'est qu'il est **en ajout seul**. Une version, une fois écrite, n'est jamais modifiée ni supprimée. L'astuce bitemporelle habituelle, qui ferme une ligne en réécrivant une date « valide jusqu'à », exige un UPDATE, que beaucoup de moteurs ne savent pas faire à bas coût, voire pas du tout, sur un stockage distribué. Chaque rafraîchissement **ajoute** donc, et la version en vigueur à un instant donné se calcule à la lecture à partir du journal. Il y a deux façons d'ajouter :

- **Snapshot** ajoute tout le jeu de données frais, horodaté avec l'heure système du rafraîchissement. Pas de calcul de différences, et c'est correct sur tous les moteurs, mais le stockage grossit d'une copie complète par rafraîchissement.
- **Delta** n'ajoute que ce qui a changé, plus des pierres tombales pour les clés supprimées. Le moteur calcule lui-même le delta, avec des anti-jointures dans un `INSERT … SELECT`. Provisa ne l'assemble jamais ligne par ligne. C'est plus petit, et il faut une clé d'entité.

Provisa gère ainsi le temps système, c'est-à-dire le moment où il a enregistré une version. Le temps de validité, le moment où un fait est vrai pour le métier, vient du SELECT de la vue et est conservé. Les moteurs qui font mieux, comme les instantanés Iceberg natifs ou un MERGE qui touche moins de lignes, peuvent être utilisés derrière la même déclaration ; le chemin en ajout seul est le plancher, correct partout.

La lecture ne demande aucune syntaxe particulière. Une requête simple sur une MV bitemporelle renvoie l'état **actuel**, reconstruit à partir du journal. Pour remonter le temps, envoyez un en-tête `X-Provisa-As-Of: <timestamp>` et toute la requête reçoit la réponse telle qu'était le patrimoine à ce moment-là, de la même façon sur tout stockage. Ajoutez `X-Provisa-As-Recorded` pour lire les données telles que Provisa les avait enregistrées à un instant, afin qu'une correction enregistrée plus tard ne change pas la relecture du passé. Activez-le pour toute vue matérialisée dans l'interface d'administration (la commande **Time Travel** : désactivé, snapshot ou delta, plus une clé d'entité) ou par l'API d'administration.

L'accessibilité et la fraîcheur définissent ensemble ce qui est en direct, ce qui est copié et la fraîcheur de chaque copie, indépendamment de ce qu'un moteur peut atteindre. Le modèle est portable : votre parc n'est donc pas lié à la portée qui, aujourd'hui, couvre par hasard le plus de sources chez tel éditeur.

## Fonctionnalités {: #features }

### Interfaces de requête {: #query-interfaces }

Ce sont les langages et les API structurées dans lesquels vous écrivez des requêtes. Chacun a sa propre syntaxe et sa propre sémantique. La gouvernance (RLS, masquage, visibilité des colonnes, application des relations) s'applique de la même façon à tous, quel que soit le protocole réseau qui les transporte.

- **GraphQL.** Schémas par rôle avec visibilité par champ, filtrage, pagination par curseur et requêtes d'agrégation (`count`, `sum`, `avg`, `min`, `max`). Le schéma n'offre que les relations enregistrées : toute requête est donc structurellement valide par construction, et GraphQL est le chemin le plus rapide vers une requête simple correcte. Apollo APQ est inclus. Les requêtes sont hachées et enregistrées sur le serveur, les appels suivants n'envoient que le hachage par HTTP GET, et les réponses deviennent mises en cache par CDN sans aucun changement côté client. Les tables de référence sous un seuil de lignes configurable apparaissent comme types enum.
- **SQL.** SQL complet sur toutes les sources, sans contrainte et plus expressif que GraphQL. Écrivez du SQL standard, sous-requêtes corrélées comprises, et il s'exécute sur plusieurs sources sans modification. Une requête mono-source est routée directement vers le pilote (moins de 100 ms).
- **Cypher.** Le langage de requête de graphes s'exécute sur le même modèle. Vous pouvez parcourir les relations comme des arêtes de graphe, unir des sources et suivre des chemins de longueur variable. La gouvernance s'applique comme pour GraphQL et SQL.
- **API de modèle gRPC.** Un `.proto` généré à partir du schéma enregistré, avec des RPC typées de requête et d'insertion pour chaque table à la racine du schéma d'un rôle, et des réponses en flux. Comme GraphQL, elle est guidée par le schéma, avec le modèle d'enregistrement pour contrat et protobuf pour encodage réseau. C'est une interface de requête complète par table, là où Arrow Flight est un transport de streaming en colonnes.
- **JSON:API.** Une API de requête structurée à `/data/jsonapi/{table}`, HTTP uniquement par conception. Elle prend en charge JSON:API 1.1 avec jeux de champs partiels (`fields[table]=col1,col2`), expressions de filtre (`filter[field][op]=value`), documents composés (`include=relation`) et tri. Elle interroge une table à la fois avec une syntaxe de filtre standard ; utilisez donc SQL ou GraphQL quand il vous faut un langage de requête généraliste.
- **Explorateur de langages de requête.** Écrivez une requête GraphQL et voyez les traductions en direct en **SQL sémantique** et en **Cypher** dans des panneaux latéraux ; copiez l'une ou l'autre, ou passez directement à l'éditeur SQL ou graphe. Un flux de travail pratique consiste à esquisser des fragments de requête en GraphQL, puis à intégrer le SQL obtenu dans des vues ou des rapports complexes.

L'explorateur montre une requête GraphQL à côté de ses traductions SQL et Cypher en direct :

![Explorateur de langages de requête](docs/images/query-explorer.png)

Le modèle s'affiche aussi sous forme de graphe vivant, avec étiquettes de domaine et de nœud, types de relation et parcours de longueur variable :

![Visualisation du graphe](docs/images/graph-view.png)

### Outils de composition de requêtes {: #query-composition-tools }

Ces outils vous aident à écrire des requêtes dans les langages ci-dessus. Ce ne sont pas eux-mêmes des langages de requête.

- **Requête en langage naturel.** Un pipeline NL→SQL/Cypher/GraphQL qui s'exécute sur Claude. Décrivez ce que vous voulez en langage courant, et le pipeline écrit une requête dans le langage de votre choix, avec une boucle de validation interactive avant que rien ne s'exécute.

![Requête en langage naturel](docs/images/natural-language.png)

### Protocoles de transport {: #wire-protocols }

Voici les protocoles de connexion. SQL, GraphQL et Cypher passent par eux, et le protocole choisi ne change ni l'interface de requête ni le comportement de la gouvernance.

- **pgwire.** N'importe quel client PostgreSQL (psql, DBeaver, DataGrip, asyncpg, SQLAlchemy, pandas `read_sql`) se connecte au port 5439 comme à un serveur Postgres. Il n'accepte que du SQL, et le pipeline de gouvernance complet s'applique. Provisa répond à `pg_catalog` et `information_schema` depuis un catalogue en mémoire, de sorte que les navigateurs de schéma fonctionnent sans aller-retour vers un catalogue. TLS est optionnel.
- **Bolt (Neo4j).** N'importe quel client Neo4j (Neo4j Browser, Bloom, pilotes officiels) se connecte par le protocole Bolt et exécute du Cypher sur le schéma enregistré. Chaque rôle de l'utilisateur apparaît comme une base `provisa_<role>`. La gouvernance est la même que sur tout autre transport, et TLS est optionnel.
- **Arrow Flight.** Streaming en colonnes à haut débit sur gRPC, avec GraphQL ou SQL en entrée de requête. Les jeux de résultats sont sans limite, rien n'est matérialisé sur le serveur et aucune infrastructure séparée n'est nécessaire.
- **JDBC.** Connecte des outils de BI comme Tableau, Power BI et DBeaver.
- **WebSocket / SSE.** Les abonnements livrent des événements de changement quasi temps réel, adossés à PG natif, MongoDB natif, CDC ou sondage. Ils sont aussi exposés sur Kafka.

### Sources de données {: #data-sources }

- **Toute base de données SQL, toute API, tout stockage de fichiers.** Les connecteurs génériques (résolveurs de code, GraphQL, OpenAPI et JDBC) vont bien au-delà de ceux qui sont nommés, tout comme les services PostgreSQL hébergés et les formats de fichier du File Crawler. PostgreSQL, MySQL, MongoDB, Cassandra, Elasticsearch, Neo4j, triplestores SPARQL, Kafka, Google Sheets, Kaggle, Salesforce, ServiceNow, Stripe et les autres se trouvent derrière une seule API. Les sources graphe et RDF sont à égalité avec les sources relationnelles.
- **Routage intelligent.** Une requête mono-source est routée directement vers le pilote (moins de 100 ms). Une requête multi-sources passe par le moteur, sur votre propre cluster ou sur les workers embarqués.
- **Sources API.** Enregistrez des endpoints REST, GraphQL, gRPC, WebSocket ou RSS comme tables interrogeables, avec des aides SPARQL incluses. Les jointures entre sources API et sources relationnelles ne demandent aucune configuration supplémentaire.
- **Introspection de schémas distants.** Pointez vers n'importe quel endpoint GraphQL, OpenAPI ou gRPC, et ses opérations documentées apparaissent comme tables interrogeables, nœuds et arêtes de graphe, avec toute la gouvernance appliquée par-dessus.
- **Sources fichiers.** Les fichiers CSV, Parquet et SQLite deviennent des tables interrogeables, depuis des chemins locaux ou un stockage d'objets distant (`s3://`, `ftp://`, `sftp://`).
- **Jeux de données Kaggle.** Cherchez dans le catalogue public de Kaggle par une recherche en direct authentifiée par jeton et enregistrez un jeu de données sans téléchargement manuel. Il s'enregistre comme une source fichier unique dont les tables sont découvertes automatiquement. Seuls les lots CSV et Parquet sont pris en charge.
- **Intégration Kafka.** Les topics se lisent comme des tables en lecture seule, et les résultats de requête peuvent aller vers des puits Kafka.
- **Déclencheurs planifiés.** Les déclencheurs cron et à intervalle (APScheduler) lancent des webhooks, des mutations ou des publications vers des puits Kafka.
- **Indications de routage des requêtes.** Les commentaires SQL remplacent les décisions de routage automatique.

![Sources de données](docs/images/data-sources.png)

Vous enregistrez sources, fichiers et endpoints distants comme tables gouvernées depuis l'interface :

![Enregistrement de table](docs/images/table-registration.png)

### Sécurité et gouvernance {: #security-governance }

- **Sécurité au niveau des lignes.** Provisa injecte une clause WHERE par table et par rôle.
- **Masquage de colonnes.** Chaque colonne peut être masquée par regex, constante ou troncature, avec contournement par rôle.
- **Valeurs prédéfinies de colonnes.** Le serveur injecte des valeurs statiques ou de variables de session à l'insertion et à la mise à jour. Elles n'apparaissent pas dans les types d'entrée des mutations.
- **Permissions d'écriture.** `writable_by` contrôle l'accès en mutation par colonne.
- **Rôles hérités.** Les rôles héritent récursivement de la RLS, de la visibilité et du masquage d'un rôle parent.
- **Fonctions et webhooks suivis.** Les fonctions de BD et les webhooks sortants sont exposés comme mutations GraphQL avec des formes de retour typées.
- **Point d'ancrage d'approbation ABAC.** Un point d'ancrage autorise les requêtes avant leur exécution. Il fonctionne par transport webhook, gRPC ou unix_socket, à la portée table, source ou globale, avec une politique de repli configurable.
- **Authentification enfichable.** Firebase, Keycloak, OAuth 2.0, ou authentification simple pour les tests.

![Rôles de sécurité](docs/images/security-roles.png)

### Livraison et performance {: #delivery-performance }

- **Vues matérialisées comme transformations enregistrées.** Une MV enregistre sa forme de jointure ou son SQL, les signaux d'entrée par source à partir desquels elle a été construite (instantané Iceberg, filigrane RDB) et un contrôle de déterminisme à l'enregistrement. Comme la transformation est enregistrée, Provisa peut réécrire une requête, ou une partie, vers une MV fraîche sans que vous changiez la requête. La correspondance porte sur des motifs de jointure et accepte les correspondances partielles : une MV qui couvre un sous-ensemble des jointures s'applique donc encore, et les jointures restantes sont conservées.
- **Inlining des tables chaudes.** Les petites tables de référence fréquemment jointes sont incluses comme CTE VALUES dans le plan de requête, ce qui supprime les allers-retours entre sources pour les données de dimension.
- **Cache de requêtes.** Un cache de résultats Redis est partitionné par rôle et par RLS, et un cache de hachages APQ est inclus.
- **L'observabilité comme donnée.** Les traces distribuées, métriques et journaux sont collectés par OpenTelemetry, compactés dans Iceberg sur S3 et enregistrés comme tables interrogeables (`traces`, `metrics`, `logs`, `queries`) dans le schéma. Interrogez-les en SQL, GraphQL ou Cypher à côté de vos données métier. Joignez par exemple une table `customers` à `queries` pour voir qui a exécuté quoi et combien de temps cela a pris.

### Administration et intégration {: #administration-integration }

- **API d'administration.** GraphQL à `/admin/graphql` couvre le téléversement et le téléchargement de configuration, l'édition des relations et l'approbation des requêtes.
- **Visionneuse de rapports.** `/admin/reports` liste les vues de gestion ops intégrées et les rapports personnalisés enregistrés. Elle exige la capacité `observability`.
- **Aperçu de table.** Chaque table enregistrée a une visionneuse de données gouvernée paginée côté serveur, avec filtres poussés vers la source, regroupement multi-niveaux et export CSV.
- **GraphQL Voyager.** Une vue interactive, limitée au rôle, du schéma sous forme de diagramme entité-relation.
- **Découverte de relations par LLM.** Claude suggère des clés étrangères candidates.
- **Client Python.** `pip install provisa-client` vous donne les résultats GraphQL et SQL en DataFrames, les résultats Arrow Flight en tables pyarrow, un dialecte SQLAlchemy et la prise en charge d'ADBC.
- **Ingestion de données.** Des endpoints HTTP acceptent des données d'événements JSON poussées.
- **Import Hasura v2 / DDN.** Convertissez les métadonnées Hasura v2 ou le YAML de supergraphe DDN en configuration Provisa.
- **Apollo Federation.** Exposez Provisa comme sous-graphe Apollo Federation v2.

GraphQL Voyager dessine le schéma d'un rôle sous forme de diagramme entité-relation :

![Voyager du schéma](docs/images/schema-voyager.png)

Les relations sont enregistrées, approuvées et appliquées comme les seuls chemins JOIN légaux :

![Relations](docs/images/relationships.png)

## Modèle de sécurité {: #security-model }

Provisa applique un modèle de sécurité unique, en couches, à chaque langage de requête (GraphQL, SQL, Cypher) et à chaque transport (REST, gRPC, Arrow Flight, JDBC, pgwire, Bolt, WebSocket), et aucun chemin de requête ne le contourne. Personne n'a rien à retenir. Ajoutez une source, une colonne ou une relation, et chaque couche s'y applique aussitôt, sans rien d'autre à enregistrer.

Les couches s'appliquent dans l'ordre, et une requête doit franchir chacune avant que la suivante soit vérifiée.

### Couche 0 — Filtrage de l'introspection {: #layer-0-introspection-filtering }

Le schéma et le catalogue qu'un rôle voit ne contiennent que les tables de sa liste `domain_access` et les colonnes qui passent leurs règles `visible_to`. Ce qui sort de l'accès du rôle ne peut ni être interrogé, ni être complété automatiquement, ni même être deviné. Cela couvre le schéma GraphQL, le catalogue SQL et le navigateur de schéma de l'éditeur de requêtes.

### Couche 1 — Accès public {: #layer-1-public-access }

Les tables des domaines sans restriction `domain_access` sont visibles de toute identité authentifiée, sans rien d'autre à configurer.

### Couche 2 — Accès au domaine {: #layer-2-domain-access }

Chaque rôle porte une liste `domain_access` d'ID de domaines, et une requête qui touche une table hors de ces domaines est refusée avant d'être exécutée. C'est la frontière large de propriété. Un rôle RH ne peut pas atteindre les tables de la finance, quelle que soit la façon d'écrire le SQL.

### Couche 3 — Sécurité au niveau des lignes {: #layer-3-row-level-security }

Une fois l'accès au domaine confirmé, des prédicats `WHERE` par table et par rôle sont ajoutés à chaque `SELECT` à l'exécution, et évalués sur les données brutes. Une responsable régionale qui interroge une table de commandes partagée ne voit que les lignes de sa région, même avec `SELECT *`.

### Couche 4 — Visibilité et masquage des colonnes {: #layer-4-column-visibility-and-masking }

Les colonnes dont la liste `visible_to` exclut le rôle demandeur sont retirées de la sortie. Les colonnes soumises à une règle de masquage voient leurs valeurs remplacées par un caviardage regex, une constante ou une troncature avant que les résultats ne quittent le serveur. Le masquage s'applique dans chaque langage de requête et chaque format de sortie.

### Couche 5 — Garde des prédicats {: #layer-5-predicate-guard }

Les colonnes masquées sont refusées dans les clauses `WHERE` et `HAVING`. Sinon, un appelant pourrait retrouver la vraie valeur par recherche dichotomique dans un filtre, même avec une sortie masquée. Le refus a lieu à l'analyse de la requête, avant toute exécution.

### Gouvernance des relations {: #relationship-governance }

En SQL, une condition JOIN doit correspondre à une relation enregistrée et approuvée entre les tables, et une jointure non approuvée est refusée. Chaque relation porte une raison et une description lisibles, qui expliquent aux personnes et à l'IA pourquoi le chemin existe. C'est une politique de gouvernance. Ce n'est pas une frontière de sécurité stricte. Les couches 2 à 5 tiennent quelle que soit la forme de la jointure : un contournement délibéré n'expose donc rien que le rôle ne puisse atteindre avec deux requêtes séparées, et chaque tentative est journalisée pour l'audit.

Aucune jointure invalide ne s'exécute jamais sur vos données. Les rôles sont gouvernés par défaut, et en sortir veut dire accorder délibérément le droit `ignore_relationships` à un rôle de confiance. Le jeton OAuth d'un client IA correspond à un rôle, donc le client reçoit les mêmes couches qu'une personne. Les catalogues de données dotés d'une couche de contexte disent à l'IA ce qu'elle devrait faire ; Provisa impose ce qu'elle peut faire.

---

Un rôle avec accès aux domaines, RLS et colonnes masquées a toutes les couches actives à la fois, parce que chaque couche est configurée séparément et s'applique à toute requête qui touche un objet gouverné.

## Démarrage rapide {: #quick-start }

### pip (tout système) {: #pip-any-os }

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Provisa fonctionne sous Python 3.12. Les extras ajoutent des capacités : `provisa[vector]` ajoute la bibliothèque sur laquelle tournent les modèles d'embeddings locaux (la recherche dans le catalogue, la bibliothèque de référence), et `provisa[demo]` le vérificateur que lance l'analyse de qualité des données de la démo. Sous Linux, ajoutez `--extra-index-url https://download.pytorch.org/whl/cpu` à une installation avec `vector` pour obtenir torch en version CPU seule. `provisa run --demo` démarre l'API sur le port 8000 et l'UI sur le port 3000, déploie la démo pet-store fournie et ouvre votre navigateur. Lancez-y une première requête :

```bash
curl -X POST http://localhost:8000/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT * FROM pet_store.inquiries LIMIT 5"}'
```

### macOS

1. Téléchargez [Provisa-macOS.dmg](https://provisa.dev/dl/macos) (toujours la dernière version)
2. Faites glisser **Provisa.app** dans `/Applications` et double-cliquez pour lancer
3. Le premier lancement effectue une configuration unique (environ 2 min, sans besoin d'Internet)
4. Ouvrez le Terminal :

```bash
provisa start   # start all services
provisa open    # open the UI in your browser
```

### Linux

1. Téléchargez [Provisa-linux-x86_64.AppImage](https://provisa.dev/dl/linux) (toujours la dernière version)
2. Rendez-le exécutable et lancez-le. Le premier lancement effectue une configuration unique (sans besoin d'Internet) :

```bash
chmod +x Provisa-*-linux-x86_64.AppImage
./Provisa-*-linux-x86_64.AppImage
provisa start && provisa open
```

### Windows

1. Téléchargez [Provisa-windows-x64.exe](https://provisa.dev/dl/windows) (toujours la dernière version)
2. Lancez l'installateur. Il ne demande aucun droit d'administrateur.
3. Ouvrez **Provisa First Launch** depuis le menu Démarrer. Il effectue une configuration unique (environ 5 min, sans besoin d'Internet).
4. Ouvrez un nouveau terminal :

```bash
provisa start
```

### Première requête {: #first-query }

En développement local (`PROVISA_MODE=test`), aucun identifiant n'est requis. En production, vous vous authentifiez avec un jeton Bearer, et Provisa en lit le rôle.

```bash
# Local dev — no auth required, role defaults to admin
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'

# Ad-hoc SQL works the same way
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT id, amount, region FROM orders"}'

# Production — authenticate with a Bearer token; role is derived from the token
curl -X POST https://provisa.example.com/data/graphql \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'
```

### JDBC (Tableau, DBeaver, Power BI)

Téléchargez [provisa-jdbc.jar](https://provisa.dev/dl/jdbc) (toujours la dernière version) et ajoutez-le au chemin des pilotes de votre outil de BI.

```text
# Provisa installed on this machine
jdbc:provisa://localhost:8000?flight_port=8815
# a server with an https address
jdbc:provisa:https://provisa.example.com
```

L'URL indique le port de l'API, où le pilote se connecte. `flight_port` est le port Arrow Flight, d'où les résultats sont diffusés. Avec une adresse https, les deux connexions utilisent TLS.

Authentifiez-vous avec votre nom d'utilisateur et votre mot de passe Provisa, et le serveur vous attribue votre rôle.

Voir [docs/integrations.md](docs/integrations.md) pour les étapes de configuration de Tableau et Power BI.

### Protocole de transport PostgreSQL (pgwire) {: #postgresql-wire-protocol-pgwire }

Provisa parle le protocole réseau de PostgreSQL sur le port 5439. Tout client qui sait se connecter à Postgres se connecte à Provisa sans pilote ni adaptateur et sans changer vos outils existants.

**Le nom d'utilisateur PostgreSQL sélectionne le rôle Provisa.** Avec `provider: none` (mode de confiance), le mot de passe est ignoré et tout nom de rôle configuré est accepté comme nom d'utilisateur. Connectez-vous comme `analyst`, `admin` ou tout autre rôle pour voir la vue gouvernée des données de ce rôle. Avec `provider: simple`, le mot de passe est validé par bcrypt. Les autres fournisseurs (`firebase`, `keycloak`, `oauth`) ne sont pas pris en charge sur pgwire.

```bash
# psql — connect as analyst role
psql -h localhost -p 5439 -U analyst

# psql — connect as admin role
psql -h localhost -p 5439 -U admin

# asyncpg (Python) — role = username, password ignored in trust mode
conn = await asyncpg.connect(host="localhost", port=5439, user="analyst", password="x")
rows = await conn.fetch("SELECT id, amount FROM orders WHERE region = 'west'")

# SQLAlchemy
engine = create_engine("postgresql+psycopg2://analyst:x@localhost:5439/provisa")

# pandas
df = pd.read_sql("SELECT * FROM orders", engine)
```

Chaque requête passe par le pipeline de gouvernance complet : accès aux domaines, RLS, masquage et garde de prédicats s'appliquent exactement comme pour GraphQL et REST. Les navigateurs de schéma (DBeaver, DataGrip, pgAdmin) fonctionnent sans configuration. Provisa répond à leurs requêtes `pg_catalog` et `information_schema` depuis un catalogue en mémoire limité à l'accès aux domaines du rôle ; les utilisateurs ne voient donc que les tables et colonnes qu'ils peuvent interroger.

Ici, DataGrip parcourt le schéma gouverné et son diagramme de clés étrangères sur pgwire, sans pilote ni adaptateur :

![Provisa dans DataGrip via pgwire](docs/images/pgwire-datagrip.png)

Le TLS s'active en définissant `PROVISA_PGWIRE_CERT` et `PROVISA_PGWIRE_KEY`. Le port est configurable via `PROVISA_PGWIRE_PORT` (`5439` par défaut).

### Bolt (protocole de transport Neo4j) {: #bolt-neo4j-wire-protocol }

Provisa parle aussi le protocole **Bolt** de Neo4j : les outils natifs de graphes s'y connectent directement et exécutent du Cypher sur le schéma enregistré. Rien n'est exporté et vous n'avez besoin d'aucune base de graphes séparée. Pointez **Neo4j Browser** ou **Bloom** vers Provisa et parcourez les relations entre sources sous la même gouvernance (accès aux domaines, RLS, masquage).

Ici, Neo4j Browser exécute du Cypher sur Provisa. Ses étiquettes de nœud, types de relation et clés de propriété proviennent tous du schéma enregistré :

![Provisa dans Neo4j Browser via Bolt](docs/images/bolt-neo4j-browser.png)

Activez-le en définissant `PROVISA_BOLT_PORT` (Neo4j utilise `7687` par défaut), et activez TLS avec `PROVISA_BOLT_CERT` et `PROVISA_BOLT_KEY`. Chaque rôle Provisa détenu par l'utilisateur authentifié apparaît comme une base de données sélectionnable `provisa_<role>` (le sélecteur `provisa_admin` ci-dessus). En choisir une restreint la session aux droits de domaine de ce rôle, et l'utilisateur ne peut jamais dépasser les rôles qu'il détient.

### Client Python {: #python-client }

```bash
pip install provisa-client                       # core
pip install "provisa-client[pandas]"             # + DataFrame support
pip install "provisa-client[sqlalchemy]"         # + SQLAlchemy dialect
pip install "provisa-client[adbc]"               # + ADBC over Arrow Flight
```

```python
from provisa_client import ProvisaClient, connect

# GraphQL → DataFrame
client = ProvisaClient("http://localhost:8000", username="alice", password="secret")
df = client.query_df("{ orders { id amount region } }")

# SQL → DataFrame
df = client.query_df("SELECT id, amount, region FROM orders WHERE region = 'west'")

# Arrow Flight → pyarrow Table (high-throughput columnar)
table = client.flight("{ orders { id amount region } }")

# DB-API 2.0 (PEP 249) — GraphQL or SQL, detected automatically
with connect("http://localhost:8000", username="alice", password="secret") as conn:
    cur = conn.cursor()

    # GraphQL
    cur.execute("{ orders { id amount region } }")
    rows = cur.fetchall()

    # SQL (routed through governance engine — RLS and masking applied)
    cur.execute("SELECT id, amount FROM orders WHERE region = %s", ("west",))
    rows = cur.fetchall()

# SQLAlchemy dialect — provisa+http:// or provisa+https://
from sqlalchemy import create_engine, text
import pandas as pd

engine = create_engine("provisa+http://alice:secret@localhost:8000")

# pandas read_sql — GraphQL or SQL
df = pd.read_sql("{ orders { id amount region } }", engine)
df = pd.read_sql("SELECT id, amount, region FROM orders WHERE region = 'west'", engine)

# raw execute
with engine.connect() as conn:
    rows = conn.execute(text("SELECT id, amount FROM orders")).fetchall()

# role URL parameter
engine = create_engine(
    "provisa+http://alice:secret@localhost:8000?role=analyst"
)

# ADBC — Arrow-native streaming via Flight
from provisa_client.adbc import adbc_connect
with adbc_connect("http://localhost:8000", user="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        table = cur.fetch_arrow_table()
```

Voir [docs/python-client.md](docs/python-client.md) pour la référence complète.

## Documentation

| Sujet | Document |
| --- | --- |
| Démarrage rapide développeur (exécution depuis les sources) | [docs/quickstart.md](docs/quickstart.md) |
| Référence complète de la configuration YAML | [docs/configuration.md](docs/configuration.md) |
| Référence des endpoints (GraphQL, REST, Flight, gRPC) | [docs/api-reference.md](docs/api-reference.md) |
| Conception du système et carte des composants | [docs/architecture.md](docs/architecture.md) |
| Modèle de sécurité (RLS, masquage, authentification) | [docs/security.md](docs/security.md) |
| Stockage des secrets et références `${secret:NAME}` | [docs/secrets.md](docs/secrets.md) |
| Glossaire métier et curation des termes | [docs/ontology.md](docs/ontology.md) |
| Environnements (dev / staging / prod) | [docs/environments.md](docs/environments.md) |
| Construire des environnements de test (profilage, données factices, données synthétiques) | [docs/test-data.md](docs/test-data.md) |
| Référence des méthodes de données factices | [docs/fake-methods.md](docs/fake-methods.md) |
| Exécuter et construire des démos sur un portable (ingénieurs avant-vente) | [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) |
| Types de sources pris en charge | [docs/sources.md](docs/sources.md) |
| Abonnements SSE | [docs/subscriptions.md](docs/subscriptions.md) |
| JDBC, outils de BI, clients Arrow Flight, Apollo Federation | [docs/integrations.md](docs/integrations.md) |
| Client Python (`provisa-client`) | [docs/python-client.md](docs/python-client.md) |
| API d'administration | [docs/admin.md](docs/admin.md) |
| Déploiement (Docker Compose, Kubernetes, macOS) | [docs/deployment.md](docs/deployment.md) |
| Import Hasura v2 / DDN | [docs/import.md](docs/import.md) |
| Comment un changement devient une version | [docs/release-process.md](docs/release-process.md) |
| Flux de publication (étiquettes alpha/beta/stable) | [docs/releasing.md](docs/releasing.md) |

## Dimensionnement {: #sizing }

Provisa embarque des workers de requête pour les requêtes multi-sources. Au premier lancement, vous choisissez un budget de RAM ; Provisa en déduit automatiquement le nombre de workers.

| RAM de l'hôte | Workers | Charge de travail typique |
| --- | --- | --- |
| < 24 Go | 0 | Développement, requêtes mono-source, petites équipes |
| 24–47 Go | 1 | Petite équipe, requêtes inter-sources modérées |
| 48–95 Go | 2 | Déploiement départemental, usage mixte BI + carnets |
| 96 Go et plus | 4 | Grand département, charges concurrentes lourdes entre sources |

Le nombre de workers peut être changé à tout moment en modifiant `~/.provisa/config.yaml` (`federation_workers: N`) puis en exécutant `provisa restart`. Mettez-le à `0` pour n'exécuter que la coordination (nœud unique).

### Passer à l'échelle au-delà d'une seule machine {: #scaling-beyond-a-single-box }

**Montée en charge horizontale.** Faites tourner plusieurs instances Provisa derrière un répartiteur de charge. Chaque instance est un système complet. Chacune doit pointer vers la même base de configuration (définissez `CONFIG_DB_HOST` sur les machines secondaires), et elles peuvent partager une instance Redis (`REDIS_URL`) pour un cache unique. La plupart des requêtes se répartissent entre les instances sans changement. Une très grosse jointure entre sources peut dépasser une instance : il faut alors une machine plus grande ou un cluster de moteur externe.

**Redis partagé.** Définissez `REDIS_URL` sur chaque instance pour pointer vers un Redis externe. Les entrées de cache d'une instance sont alors disponibles pour toutes, ce qui améliore les taux de succès sur tout le cluster.

**Apportez votre propre cluster de moteur.** Pointez Provisa vers un cluster de moteur externe existant au lieu des workers embarqués. Nous le recommandons pour les déploiements à grande échelle ou dans le cloud, et [docs/deployment.md](docs/deployment.md) décrit la configuration.

## Contribuer {: #contributing }

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/simpleishard-llc/provisa?quickstart=1)

Ouvrez le dépôt dans le dev container et vous pouvez exécuter les tests sans autre configuration. Dans VS Code, installez l'extension Dev Containers et lancez **Dev Containers: Reopen in Container**. Dans GitHub, choisissez **Code → Codespaces → Create codespace**. Le conteneur apporte les chaînes d'outils épinglées de Python, Rust, Go et Node, et Docker pour les tests qui démarrent leurs propres conteneurs. C'est un seul conteneur : les tests unitaires exécutent PostgreSQL (avec pgvector) embarqué, depuis la roue pgserver. Cette roue n'a pas de build Linux aarch64 ([docs/cli.md](docs/cli.md)) ; dans un conteneur local sur Apple silicon, les tests qui ont besoin de PostgreSQL ne peuvent donc pas le démarrer, alors que Codespaces tourne sur x86_64 et l'a. Le premier build synchronise les dépendances Python, compile les encodeurs Rust et installe les paquets de l'interface.

Une fois terminé, cette commande exécute la suite unitaire :

```bash
pytest tests/unit -n auto
```

Pour les tests unitaires de l'interface, exécutez `npm run test:unit` dans `provisa-ui`.

Pour travailler sur Provisa, clonez `main`. Pour l'exécuter, installez une version. Une fonctionnalité ou un correctif part de `main` et atterrit sur `main`, et [docs/release-process.md](docs/release-process.md) explique comment les versions en sont tirées. Voir [CONTRIBUTING.md](https://github.com/simpleishard-llc/provisa/blob/main/CONTRIBUTING.md) pour la version courte.

## Licence {: #license }

Business Source License 1.1 (non modifiée, selon les engagements du concédant de
MariaDB). Chaque version publiée bascule vers la Change License (GPL v2.0 ou
ultérieure) au 4e anniversaire de sa publication ; le code actuel et récent reste
sous BSL. Un usage en production au-delà des seuils de l'Additional Use Grant
(moins de 100 employés/sous-traitants et moins de 1 M$ de chiffre d'affaires sur
l'année précédente) exige une licence commerciale. Voir [LICENSE](LICENSE).

Le concédant ne consent pas à l'usage de cette œuvre pour l'entraînement d'IA ou
de ML. Voir [NOTICE](NOTICE), [ai.txt](ai.txt) et [robots.txt](robots.txt). Pour
les licences commerciales ou d'entraînement d'IA : <support@provisa.dev>
