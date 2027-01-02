# Produits de données {: #data-products }

Un produit de données est un ensemble nommé et possédé de tables publiées ensemble pour la consommation. C'est l'unité que le catalogue expose aux consommateurs : un ensemble sélectionné de tables qu'un domaine a déclaré prêt. Les champs suivent le vocabulaire ODPS (Open Data Product Standard) là où Provisa possède déjà la source de vérité.

## Règle de propriété du domaine {: #domain-ownership-rule }

Chaque produit de données appartient à exactement un domaine (`domain_id` est un champ requis). Une table ne peut rejoindre un produit de données que si les deux partagent le même `domain_id`. L'interface restreint le sélecteur de tables au domaine du produit ; le backend refuse un membre dont le domaine ne correspond pas à celui du produit lorsque les membres du produit sont enregistrés.

Un produit qui a besoin de données d'un autre domaine doit d'abord faire entrer ces données sous forme de vue de domaine, puis inclure la vue comme membre.

## Ports de sortie {: #output-ports }

Les tables et commandes membres d'un produit de données constituent ses **ports de sortie**, la surface interrogeable que voient les consommateurs. L'appartenance est plusieurs-à-plusieurs : une table, une vue ou une commande peut appartenir à un nombre quelconque de produits de son domaine, et un produit à un nombre quelconque de membres. Les membres s'ajoutent et se retirent sur le produit seul : la mutation `setDataProductMembers` (ou les listes `tables` et `commands` du produit dans la configuration). La page d'une table liste, en lecture seule, les produits auxquels elle appartient.

## Offres {: #offers }

L'accès à un produit de données se fait par des offres. Un produit démarre avec une offre, `default` : le rôle `viewer`, les données complètes, avec les résultats de qualité des données et sans profils. Elle n'est pas marquée comme ouverte. Toute autre offre est à ajouter par le propriétaire.

Chaque offre comporte :

| Champ | Notes |
| --- | --- |
| `name` | Unique au sein du produit |
| `role_id` | Le rôle que l'acceptation de l'offre accorde. Ce doit être un rôle que le propriétaire peut accorder : un rôle que sa liste de droits `roles` atteint, par un rôle dans lequel il agit et qui détient `assign_entitlements` ou `user_management`. Enregistrer tout autre rôle est refusé |
| `data_level` | `full` (les jeux de données du produit), `sample` (une ou plusieurs vues existantes sur les jeux de données, nommées dans `sample_views`, qui ensemble lisent chaque jeu de données et rien d'autre) ou `synthetic` (chaque jeu de données doit avoir un profileur) |
| `dq_results` | Si les résultats de qualité des données du produit sont inclus |
| `profiles` | Si les profils des jeux de données sont inclus. Une offre synthétique n'en a pas |
| `open` | Autorisé seulement quand les données sont déjà publiques : le rôle est un rôle dont hérite chaque rôle de l'organisation, il lit chaque jeu de données, et aucun octroi de ce rôle n'exclut un jeu de données. Marquer une offre comme ouverte dans un autre cas est refusé, avec ce qui n'est pas public. Une offre ouverte n'est pas une demande : l'API signale `query_now` pour elle |
| `duration_days` | La durée de ce que l'acceptation accorde ; aucune signifie sans fin |

Les jeux de données d'un produit sont ses tables et vues membres. Une table de vérification que possède le produit contient ses résultats de qualité des données et n'est pas un jeu de données.

### Bids {: #bids }

Un demandeur connecté soumet un bid pour une offre et indique une finalité. Provisa ne décide pas du bid : le bid déclenche le hook de demande sortant, et ce qui le reçoit décide. Si l'offre change après le bid, l'acceptation est refusée et le demandeur soumet un nouveau bid. Un refus indique une raison. Un demandeur peut retirer un bid en attente ou annuler un bid accepté ; l'un et l'autre sont une annulation, envoyée par le même hook.

### Hooks de demande {: #request-hooks }

Le hook de demande de l'organisation est une URL et un secret, définis à `PUT /admin/data-products/request-hook`. Le secret est stocké tel que vous le saisissez, soit une valeur, soit une référence comme `${secret:NAME}`, et est résolu quand il est utilisé, comme tout autre identifiant. Une réponse indique seulement si le secret est défini ; elle ne renvoie jamais le secret. Chaque demande lui est envoyée en JSON, signée dans `X-Provisa-Signature` (`sha256=` suivi de l'HMAC-SHA256 hexadécimal du corps sous le secret), avec son id comme `Idempotency-Key` :

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

Une annulation porte les termes et le `purpose` du bid, `"kind": "cancel"`, son propre `reason` et l'id de la demande qu'elle annule dans `cancels`.

Sans hook configuré et sans fournisseur d'identité qui détienne l'accès, une demande arrive dans la file propre au produit : le rôle propriétaire l'accepte ou la refuse là, et une annulation est appliquée aussitôt. Là où le fournisseur d'identité détient l'accès (`auth.assignments_source: claims`), une demande sans hook configuré est refusée.

La décision revient par `POST /admin/data-products/decisions` : `request_id`, `outcome` (`accepted` ou `declined`), `decider`, `decided_at` et, pour un refus, `reason`. L'appelant est connecté et décide en son nom propre, comme rôle propriétaire du produit. Une décision est refusée quand elle ne correspond à aucune demande en attente ou quand l'auteur de la décision ne peut pas accorder le rôle de l'offre. La même décision renvoyée reçoit comme réponse la demande dans son état actuel.

Là où Provisa détient l'accès, un bid accepté est un octroi d'administration ordinaire de exactement ce qui a été soumis, attribué à l'auteur de la décision. Il affecte le rôle, ou accorde de nouveau un rôle que le demandeur détient déjà, et ajoute des entrées à la liste de droits `tables` du demandeur pour ce rôle : les jeux de données (ou, pour un échantillon, les vues seules, jamais les tables sous-jacentes), plus les résultats de qualité des données et les profils lorsque l'offre les inclut. Un demandeur qui ne détenait pas le rôle le reçoit restreint à ces entrées.

Avec une durée, les entrées prennent fin après elle, tout comme un octroi de rôle que l'acceptation a fait. Un rôle accordé de nouveau se termine au plus tard des expirations qui l'ont accordé, et aucune fin n'est postérieure à une date quelconque. Le résumé d'une offre indique toute extension que l'accepter apporterait, par exemple « extends your viewer role from 21 Nov 2026 to no end date ».

Une annulation acceptée retire ce que l'octroi du bid a seul ajouté : ses entrées, avec leur expiration, et le rôle si l'octroi l'a créé. Elle ne rétablit pas une date prolongée. Là où le fournisseur d'identité détient l'accès, une décision ne met à jour que le statut de la demande.

Une offre ouverte dont les données cessent d'être publiques est listée pour examen (`review`). Accepter une offre synthétique est refusé pour l'instant, car aucune lecture ne sert encore à un rôle les données synthétiques du produit.

### Demandes de rôles et de colonnes {: #role-and-column-requests }

Sous **Admin > Requests**, **Request access** demande un nouveau rôle, la lecture de colonnes, ou les deux dans un même formulaire. Les colonnes qu'un demandeur peut nommer sont celles que le catalogue lui liste.

- Une demande de nouveau rôle va aux titulaires de `user_management`. L'accepter crée le rôle et l'affecte au demandeur. Le rôle ne lit rien tant que des colonnes ne lui sont pas accordées.
- Une demande de colonnes va aux data stewards du domaine des colonnes, une demande par domaine. L'accepter ajoute le rôle aux lecteurs de ces colonnes. Un domaine sans data steward est refusé.
- Les demandes de colonnes envoyées avec un nouveau rôle sont retenues jusqu'à ce que ce rôle soit accepté. Refuser ou retirer la demande de rôle y met fin.

Avec un hook de demande configuré, les deux lui sont envoyées comme `"kind": "role"` et `"kind": "columns"`, et leurs décisions reviennent par le même point de terminaison de décision. Une demande retenue est envoyée quand elle est libérée.

La personne qui tranche une demande de colonnes ou une offre d'achat voit jusqu'où porte le rôle concerné : les personnes qui le détiennent et les règles qui l'affectent. Elle peut refuser parce que le rôle est trop large. Le demandeur se voit alors proposer une demande de rôle préremplie avec les mêmes colonnes.

## Contrats {: #contracts }

Les contrats sont dérivés des offres. Pour chaque offre, chaque jeu de données a un contrat ODCS, les termes de l'offre appliqués à ce jeu de données :

- son schéma est celui des colonnes du jeu de données telles que le rôle de l'offre les lit : une colonne que le rôle ne lit pas est omise, et une colonne masquée est indiquée comme masquée ;
- ses règles de lignes sont énoncées en mots (la description de chaque règle) ;
- son niveau de données : le jeu de données complet, les vues d'échantillon de l'offre sur celui-ci, ou synthétique ;
- les promesses de qualité des données du produit sont toujours énoncées, et l'offre dit si leurs résultats peuvent être lus ;
- les tables de profil du jeu de données sont listées lorsque l'offre inclut les profils.

Ce que partagent tous les contrats d'un produit est écrit une seule fois sur le produit : son propriétaire, sa description (`purpose`, `usage`, `limitations`), `freshness` (les secondes de retard qu'une lecture peut avoir sur sa source ; sans elle, la fraîcheur de cache propre à chaque jeu de données s'applique) et le support.

Les contrats d'une offre sont dérivés de nouveau chaque fois que l'offre est enregistrée. Un contrat dont les termes ont changé prend sa version suivante : un changement incompatible (une colonne retirée ou masquée, une règle de lignes ajoutée, moins de données, des résultats de qualité des données ou des profils retirés, une durée plus courte, une limite modifiée) prend la version majeure suivante, et tout autre changement la version mineure suivante. Chaque version est conservée avec ses différences par rapport à la précédente.

Les contrats d'offre remplacent les contrats par table écrits à la main.

L'export ODPS écrit un port de sortie par offre et par jeu de données, versionné par le contrat de cette offre et le nommant, et liste les offres sous `customProperties` (`offers`). Chaque contrat est servi à `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml`, et ses versions à `.../versions.json`. Chaque champ d'un contrat nomme son terme ancré, et les termes que le produit atteint sont servis comme une ontologie Apache Ossie à `/data-products/{id}/ontology.ossie.yaml` (voir [Termes ancrés](metadata-export.md#grounded-terms)).

## API des offres {: #offers-api }

| Méthode et chemin | Qui | Quoi |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | Les offres, chacune avec ses contrats et le résumé d'extension de l'appelant |
| `GET /admin/data-products/{id}/grantable-roles` | `data_product_rw` dans le domaine | Les rôles que l'appelant peut mettre dans une offre |
| `POST /admin/data-products/{id}/offers`, `PUT .../offers/{offer_id}`, `DELETE .../offers/{offer_id}` | `data_product_rw` dans le domaine, et les règles de lignes du produit | Ajouter, modifier ou retirer une offre. En retirer une refuse ses bids en attente |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | un demandeur connecté | Soumettre un bid, en indiquant `purpose` ; déclenche le hook de demande. Refusé pour une offre ouverte (`query_now`) |
| `GET /admin/data-products/{id}/bids` | le rôle propriétaire voit chaque bid, tout autre les siens | Les bids, du plus récent au plus ancien |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`, `.../decline` (avec `reason`) | `data_product_read` et le rôle propriétaire du produit | Décider d'un bid dans la file locale, par le hook de décision |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`, `.../cancel` (avec `reason`) | `data_product_read`, comme demandeur | Annuler un bid en attente ou accepté |
| `POST /admin/data-products/decisions` | `data_product_read` et le rôle propriétaire du produit | Le hook de décision |
| `GET`, `PUT /admin/data-products/request-hook` | paramètres de l'organisation | Le hook de demande de l'organisation |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | Le dernier profil de chaque jeu de données, assaini pour le rôle de l'appelant : une colonne masquée ou étiquetée PII montre son type, son taux de nuls et son nombre de valeurs distinctes, et aucune valeur |

## Sections du panneau de détail {: #detail-panel-sections }

Ouvrir un produit de données dans l'interface d'administration affiche les panneaux suivants :

| Panneau | Ce qu'il affiche |
| --- | --- |
| Ports de sortie | Tables membres et leurs colonnes ; commandes membres ; exemples de requêtes (GraphQL, SQL, Cypher, gRPC, JSON:API, REST) |
| Contrats | Les offres du produit, chacune s'ouvrant sur le contrat qu'elle donne pour chaque jeu de données |
| Termes associés | Termes du glossaire liés aux tables membres du produit |
| Tables associées | Tables accessibles depuis les tables membres via des relations approuvées mais ne faisant pas encore partie du produit |
| Relations | Relations approuvées entre les tables membres de ce produit |
| Traçabilité | Graphe de traçabilité des colonnes montrant les tables membres comme point final publié plus chaque table en amont. Requiert la capacité `view_governance` |
| Ports d'entrée | Entrées à un saut → transformation → sorties dérivées de la traçabilité. Requiert `view_governance` |
| Qualité des données | Tables de vérification dont les contrats analysent les ports de sortie de ce produit ; une ligne par vérification et par exécution. Comprend une fenêtre modale de règles et un affichage des étiquettes DCP |

## Export de métadonnées {: #metadata-export }

Seules les tables affectées à un produit sont publiées vers les catalogues externes par défaut. `build_snapshot` applique un filtre `data_products_only`, qui retient les tables non affectées, ainsi que leurs arêtes de relation, arêtes de traçabilité et étiquettes de gouvernance. Les sources et les domaines sont toujours publiés, quel que soit ce filtre.

Un produit sans membre exporté ne publie pas. Une fiche vide laisserait croire qu'un produit existe sans rien derrière.

Seuls les catalogues disposant d'un concept natif de produit de données le publient comme entité à part entière ; les autres publient les tables membres (déjà filtrées ci-dessus) sans regroupement en produit :

| Catalogue | Publié comme |
| --- | --- |
| Snowflake Horizon | SHARE + fiche d'organisation (produit de données natif) ; `publish=false` la maintient en DRAFT, `publish=true` la publie en direct. Le dictionnaire de données de la fiche couvre chaque membre et chaque colonne ; les cinq premiers membres sont mis en avant et les colonnes masquées sont masquées dans l'aperçu |
| BigQuery Analytics Hub | Fiche Analytics Hub (native) |
| OpenMetadata | Entité `DataProduct` (native) |
| DataHub | Entité URN `dataProduct` native avec ses propres aspects de propriétés/propriété |
| Collibra | Actif d'un type de communauté `Data Product`, lié aux tables membres |
| Apache Atlas | Typedef personnalisé `provisa_data_product` au mieux, car Atlas n'a pas de type natif de produit de données |
| Atlan | Estimation de typedef personnalisé `DataProduct` au mieux, car Atlan n'a pas de type stable documenté pour cela |
| OpenLineage | Pas une fiche. Les tables membres portent une facette personnalisée `provisa_data_product` nommant le produit |

## Champs {: #fields }

| Champ | Requis | Notes |
| --- | --- | --- |
| `id` | Oui | Identifiant stable lisible par machine, p. ex. `customer_360` |
| `domain_id` | Oui | Domaine propriétaire ; la règle d'appartenance est appliquée contre celui-ci |
| `name` | Oui | Nom d'affichage |
| `owner_role` | Non | Rôle responsable de ce produit ; distinct du steward de domaine. Nommer un rôle ici lui permet de modifier les produits qui le nomment (voir [règles de lignes](security.md#a-rules-rights)) |
| `team_role` | Non | Rôle dont les titulaires forment l'équipe de travail au quotidien ; résolu en individus |
| `purpose` | Non | Ce que ce produit publie et pourquoi |
| `limitations` | Non | Contraintes, mises en garde ou exclusions connues |
| `usage` | Non | Comment consommer ce produit |
| `version` | Non | p. ex. `1.2.0` |
| `status` | Non | `draft`, `live`, `deprecated` ou `retired` ; `draft` par défaut |
| `support` | Non | Indications de support en texte libre |
| `support_contact` | Non | E-mail ou URL ; requis par les manifestes de fiche d'organisation de Snowflake Horizon Catalog |
| `publish` | Non | `true` pour publier immédiatement les fiches Horizon Catalog ; les nouvelles fiches sont en DRAFT par défaut |
| `custom_properties` | Non | Métadonnées clé-valeur arbitraires non couvertes par les champs standards |
| `freshness` | Non | Secondes de retard qu'une lecture peut avoir sur sa source, promises par chaque contrat du produit |
