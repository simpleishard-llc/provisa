# Régions

Une région est une définition logique et un cluster qui lui est lié. Le cluster a son propre moteur et ses propres magasins ; la définition dit à quoi sert la région.

Sources, tables, relations, rôles, règles de lignes et de colonnes, vues et réglages de fraîcheur sont déclarés une fois et sont les mêmes dans chaque région. Le moteur et les magasins sont propres à chaque région.

Le rattachement à une région affecte une table à un cluster précis. Son réplica y est construit et actualisé, et les lectures depuis d'autres régions passent par ce réplica. Les règles de lignes et de colonnes que vous écrivez décident de ce que les lecteurs des autres régions peuvent voir.

## Une région est un moteur et ses magasins en un lieu {: #a-region-is-an-engine-and-its-stores-in-a-place }

Chaque région conserve ses données dans six rôles de magasin.

| Magasin | Ce qu'il contient |
| --- | --- |
| `engine` | Le moteur de fédération qui exécute les instructions dans cette région |
| `replicas` | Les réplicas des tables rattachées ici, et des tables sans région que cette région copie |
| `views` | Les copies de vues matérialisées de cette région |
| `cache` | Les réponses en cache |
| `state` | L'état de construction et d'actualisation |
| `record` | L'enregistrement de chaque requête servie ici |

Un changement du modèle atteint chaque région par le même tampon. Chaque région converge ensuite vers lui à son propre rythme.

## Déclarer et affecter des régions {: #declaring-and-assigning-regions }

Les **régions de plateforme** sont déclarées sur la page Platform par l'administrateur de la plateforme. Chaque région a un `id`, une `description`, un ou plusieurs `purposes`, et une liste facultative de `data_addresses` pour le sélecteur de nœud de données de l'interface (traité plus bas). L'id est en minuscules et compte au plus 40 caractères. La description et les finalités apparaissent partout où la région est listée, dans l'interface et dans les messages d'erreur.

Cinq finalités décrivent pourquoi une région existe :

| Finalité | Signification |
| --- | --- |
| `residency` | Les données doivent rester dans une juridiction donnée |
| `workload` | Sépare une catégorie de charge de travail des autres |
| `latency` | Placée près des utilisateurs ou des sources pour un temps de réponse plus court |
| `resilience` | Un lieu de basculement ou de reprise |
| `dedicated` | Infrastructure réservée à une organisation, pour sa propre souveraineté |

Utilisez ces valeurs pour décrire à quoi sert chaque région. Les règles de lignes et de colonnes que vous écrivez sont l'endroit où se trouve la distinction ; les régions `residency` et `workload` routent et stockent de façon identique.

Les **régions d'organisation** sont accordées par l'administrateur de la plateforme, également sur la page Platform. L'administrateur de la plateforme accorde une ou plusieurs régions de plateforme à une organisation et définit le magasin de chaque rôle dans chaque région accordée. Chaque nouvelle organisation reçoit un octroi par défaut, de sorte qu'une organisation en libre-service démarre avec une région fonctionnelle sans aucune configuration manuelle.

L'administrateur de l'organisation voit ses régions et leurs magasins en lecture seule sous **Admin > Regions**. Dans ces régions accordées, il peut définir où les tables et les sources sont rattachées, et configurer les octrois `data_residency` sur les rôles ainsi que la région par défaut des objets nouvellement enregistrés.

Un nœud démarre dans une région avec `provisa run --region <id>` et sert cette région pour chaque organisation qui l'utilise. Quand des régions sont déclarées, un nœud démarré sans `--region` refuse de démarrer et affiche les ids de région disponibles.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
    - id: us
      description: "US operations cluster, Virginia"
      purposes: [workload, latency]

stores:
  - { id: eu_engine, url: "${secret:eu-trino-url}", kind: trino }
  - { id: us_engine, url: "${secret:us-trino-url}", kind: trino }
  - { id: eu_data,   url: "${secret:eu-pg-url}" }
  - { id: us_data,   url: "${secret:us-pg-url}" }
  - { id: eu_cache,  url: "${secret:eu-redis-url}" }
  - { id: us_cache,  url: "${secret:us-redis-url}" }

regions:
  - { id: eu, engine: eu_engine, replicas: eu_data, views: eu_data, cache: eu_cache, state: eu_data, record: eu_data }
  - { id: us, engine: us_engine, replicas: us_data, views: us_data, cache: us_cache, state: us_data, record: us_data }
```

Au chargement, la configuration est refusée, en nommant le problème, si les régions ne tiennent pas ensemble. Une région doit nommer un magasin déclaré pour chaque rôle. Ses `replicas` et `views` doivent être le même magasin, et son magasin de moteur doit nommer un `kind` de moteur. Avec plus d'une région de plateforme, un fichier de moteur embarqué est refusé parce que les autres régions ne peuvent pas l'atteindre.

Plusieurs régions peuvent partager la même base de données ou le même stockage objet. Chaque schéma et chaque clé qu'une région conserve porte la région, si bien que les magasins n'entrent pas en collision.

Un déploiement qui ne déclare aucune région a une région implicite et n'affiche les régions nulle part. Aucun champ de région n'apparaît dans l'interface et aucune option `--region` n'est nécessaire. Une configuration qui nomme une région est refusée.

**Dans un sandbox de démonstration**, la page Platform est visible et en lecture seule, avec une note expliquant que les régions ne peuvent pas y être modifiées. Ouvrez-la pour voir comment les régions sont définies avant les requêtes de résidence.

## Admin > Federation {: #admin-federation }

Quand une organisation utilise des régions, **Admin > Federation** affiche un onglet par région. Chaque onglet est le formulaire de configuration du moteur pour le magasin de moteur de cette région. Sans régions, la page n'a pas d'onglets et modifie l'unique moteur comme avant.

## Où l'interface d'administration d'un coordinateur envoie les requêtes de données {: #where-a-coordinators-admin-ui-sends-data-requests }

Un nœud démarré avec `provisa run --mode coordinator` sert l'interface d'administration mais aucune requête de données. Une interface qu'il sert envoie donc chaque requête de données (tout ce qui se trouve sous `/data`) à un nœud de données que vous choisissez, en transmettant votre connexion. Choisissez-le sous **Data node** dans la barre de navigation. Le menu liste les adresses que le coordinateur propose pour la région de l'organisation, et vous pouvez saisir à la place une autre adresse `http` ou `https`. Votre choix est conservé dans ce navigateur pour l'organisation. Une interface servie par un nœud `every`, le mode par défaut, envoie les requêtes de données à sa propre adresse et n'affiche aucun menu **Data node**.

Listez les adresses à proposer pour chaque région de plateforme dans `data_addresses`. Chacune est une URL `http` ou `https` absolue sans chaîne de requête, comme celle d'un répartiteur de charge ou d'un nœud unique.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
      data_addresses:
        - "https://data.eu.provisa.example"
        - "https://eu-node-2.provisa.example:8001"
```

Une région sans adresse déclarée propose à la place ses nœuds `query` et `every` actifs enregistrés. Chaque nœud est listé à son `PROVISA_NODE_URL` ; les nœuds qui n'en ont pas ne sont pas proposés. Dans un déploiement sans région déclarée, le coordinateur propose ses propres nœuds de la même façon.

Les requêtes de données passent alors d'une adresse à une autre. Un nœud de données répond à la pré-requête (preflight) inter-origines du navigateur avant de vérifier la connexion, et ses refus restent lisibles entre origines.

## Rattachement à une région : une table nomme sa région d'origine {: #region-homing-a-table-names-its-home }

Une table peut nommer l'une des régions de son organisation comme région d'origine. Seule la région d'origine construit et actualise le réplica de la table, et seule elle peut garder la table chaude. Depuis toutes les autres régions, les lectures vont au réplica de la région d'origine, à l'adresse de magasin que nomme le modèle. Les règles de lignes et de colonnes du lecteur entrent dans cette instruction ; le filtrage a lieu dans la région d'origine, et seul ce que le lecteur peut voir traverse.

```yaml
tables:
  - source_id: eu-shop
    schema_name: public
    table_name: customers
    region: eu
```

Quelques conséquences en découlent :

- Aucune autre région ne lit la source de la table ; elles ne lisent que le réplica de la région d'origine. Les sources répliquées pour les protéger de la charge restent protégées.
- Quand le réplica n'a pas été construit, ou que la région d'origine est injoignable, la requête est refusée, en nommant la région d'origine. Seul le réplica de la région d'origine peut répondre à la lecture.
- Une table rattachée avec `replicate` Never est lue en direct depuis sa source par chaque région, comme toute table non répliquée.
- Le compteur de chaleur d'une table ne compte que le trafic de sa région d'origine.
- Une vue matérialisée peut aussi nommer une région. Elle n'est alors construite que là, et chaque autre région lit cette copie de la même façon.

Pour lire le réplica d'une autre région, le moteur de la région doit être `duckdb`, `motherduck`, `pg`, `trino` ou `trino-byo`. Le magasin `replicas` de la région d'origine doit être un serveur PostgreSQL. La configuration nomme les deux quand ils ne conviennent pas.

Une source peut porter un nom de région. Cette région préremplit le formulaire quand vous enregistrez une nouvelle table, et c'est tout ce qu'elle fait. La modifier plus tard ne déplace aucune table existante.

## Les tables sans région sont copiées là où elles sont lues {: #unhomed-tables-are-copied-where-they-are-read }

Une table qui ne nomme aucune région peut être copiée dans chaque région. Quand son réglage `replicate` appelle une copie, la région à laquelle le lecteur s'est connecté en construit une dans son propre magasin. Pour les vues matérialisées qui ne nomment aucune région, chaque région construit sa propre copie dans son stockage de vues.

Chaque région construit les vues matérialisées en tant qu'administrateur de l'organisation agissant dans cette région. La copie de chaque région ne contient donc que ce qu'un administrateur de cette région peut voir.

## Pourquoi utiliser des régions {: #why-use-regions }

### Performance

Pour la performance, ne déclarez aucune règle inter-régions. Le modèle est le même que pour une région unique ; le rattachement à une région décide où le travail a lieu.

- **Latence.** Les lecteurs se connectent à la région proche d'eux ; son moteur et ses copies locales répondent vite.
- **Fraîcheur.** Une table rattachée là où elle change est actualisée à cet endroit, près de sa source.
- **Adéquation du moteur.** Chaque région exécute son propre moteur. Adaptez-le à son centre de données et à son profil matériel.
- **Montée en charge.** Deux régions identiques dans des centres de données différents, sans table rattachée, servent chacune les utilisateurs les plus proches et se partagent la charge.

**Exemple : deux régions identiques.** Déclarez `east` dans US-East-1 et `west` dans US-West-2, toutes deux exécutant Trino sur du stockage objet. Chaque région sert les lecteurs qui lui sont les plus proches. Elle construit ses propres copies et met en cache leurs réponses. Il y a un seul calendrier d'actualisation ; les deux régions commencent à actualiser selon lui, mais leurs moteurs peuvent ne pas finir en même temps. À un instant donné, les deux ne sont pas garanties d'être dans le même état ; un lecteur passé d'une région à l'autre peut voir des données d'une fraîcheur différente. Le basculement entre régions relève du répartiteur de charge.

### Coût {: #cost }

Les régions de coût ne portent pas non plus de règles inter-régions. Gardez une région sur site pour les tables et les lecteurs qui s'y trouvent et exécutez-en une autre dans le cloud pour le reste. Ou exécutez un gros moteur dans une région pour les gros travaux occasionnels et un petit dans une autre pour les lectures courantes ; les lecteurs choisissent selon l'adresse de données à laquelle ils se connectent. Rattacher une grande table à une seule région évite de la copier partout. Les lecteurs des autres régions n'obtiennent que leurs lignes filtrées du réplica de la région d'origine.

### Souveraineté {: #sovereignty }

Les régions de souveraineté portent bien des règles inter-régions. Une filiale rattache ses tables à sa propre région, ce qui les fait traiter et stocker sur sa propre infrastructure. Ce que lit le reste du groupe est contrôlé par des règles de lignes et de colonnes ordinaires écrites sur des attributs qui disent où se trouve le lecteur, ou le nœud qui fait le travail.

`current_setting('provisa.region')` est la région du nœud qui répond à la requête, quand la plateforme déclare des régions. Un filtre de lignes écrit dessus garde les lignes d'une région dans cette région.

L'attribut `region` d'un membre lui fait détenir les rôles dérivés `region` et `region__<value>`. Une entrée de masque ou d'octroi peut exiger `analyst+region__eu`. Le travail d'arrière-plan d'un nœud porte sa région de la même façon. Voir [Rôles : accordés, dérivés et méta](security.md#roles-granted-derived-and-meta).

Pour une table rattachée, les données personnelles sont stockées et traitées dans la région d'origine, et un lecteur ailleurs ne reçoit que ce que ses règles permettent, filtré sur place. Pour une vue sans région, la copie de chaque région contient ce qu'un administrateur de cette région peut voir. Les copies peuvent différer. Des données permises dans une juridiction peuvent ne pas pouvoir être détenues dans une autre ; la copie d'une vue d'agrégat dans la région UE peut légitimement renvoyer des chiffres différents de celle de la région US.

## Qui peut rattacher une table {: #who-may-home-a-table }

Changer la région d'origine de tout objet enregistré exige le droit `data_residency`, en plus d'être propriétaire de l'objet par son domaine. L'octroi liste les régions de l'organisation auxquelles il s'applique, et s'il couvre aussi « aucune région ». Un déplacement entre deux régions précises exige un octroi qui couvre les deux, et un enregistrement hors de l'octroi est refusé en nommant la valeur non couverte.

Le droit n'existe que lorsque la plateforme déclare des régions. La propriété du domaine décide toujours qui peut modifier tout le reste de l'objet. Une région ne confère aucun droit propre ; une organisation qui veut que les tables d'une région soient administrées par les personnes de cette région leur donne des domaines à elles.

Vous pouvez aussi mettre une table ou une vue en **brouillon**. Un brouillon est hors service et n'est proposé à aucun lecteur. Une table enregistrée depuis l'administration commence en brouillon. L'aperçu s'exécute dans la région d'origine de la table. Les tables sans région sont prévisualisées là où se trouve le responsable. La copie que dépose cet aperçu reste dans cette région, prête pour la publication de la table. Quand la région d'une table change, toute copie qu'une autre région a construite avant le changement est retirée et supprimée. Le brouillon donne à un déménagement entre régions une coupure nette. Le côté de la première région la met en brouillon. Le détenteur de la seconde région la reprend en définissant sa région, et la table n'est servie nulle part entre les deux.

Voir aussi la [démo à deux régions](regions-demo.md).
